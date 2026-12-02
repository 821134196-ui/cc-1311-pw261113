"""Rollback drill: deploy mixed routing -> roll back -> verify results and stats.

For each strategy the drill:

1. starts from the all-v1 baseline config (last-known-good);
2. applies the shipped mixed config (pin or capability) and replays the fixed
   paired stream in ``phase=mixed``;
3. calls the publisher's rollback (config history pointer back to baseline);
4. replays the identical stream in ``phase=post_rollback``;
5. verifies **results**: every post-rollback response is byte-semantically equal
   to a direct ``v1`` model inference on the same text in frozen v1 order;
6. verifies **statistics caliber**: the event log passes :func:`reconcile`,
   counts close, and the group-caliber series stays continuous across the
   rollback window while the naive raw-label series shows the expected cliff.

Outputs ``reports/rollback_verification.json`` / ``.md`` and per-strategy
event logs under ``reports/drill/<strategy>/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .labels import V1_LABELS
from .metrics import group_caliber_table, naive_raw_label_table, reconcile
from .publisher import Publisher
from .registry import default_registry
from .scenario import (
    REPORTS_DIR,
    baseline_config,
    build_stream,
    load_config,
    load_corpus,
)


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def run_drill(strategy: str, reports_dir: str | Path | None = None) -> dict[str, Any]:
    reports_dir = Path(reports_dir) if reports_dir else REPORTS_DIR
    drill_dir = reports_dir / "drill" / strategy
    drill_dir.mkdir(parents=True, exist_ok=True)

    registry = default_registry()
    corpus = load_corpus()
    baseline = baseline_config(strategy)
    mixed_config = load_config(strategy)

    publisher = Publisher(registry=registry, config=baseline)
    v1_model = registry.get("v1").model

    # ---- Phase 1: mixed deployment ----------------------------------------
    publisher.apply_config(mixed_config, note=f"drill[{strategy}]: deploy mixed routing")
    mixed_stream = build_stream(corpus, phase="mixed", id_prefix=f"mix-{strategy}")
    mixed_responses = [publisher.predict(r).to_dict() for r in mixed_stream]

    # ---- Rollback ----------------------------------------------------------
    rollback_record = publisher.rollback(reason=f"drill[{strategy}]: rollback to baseline v1")

    # ---- Phase 2: replay after rollback -----------------------------------
    post_stream = build_stream(corpus, phase="post_rollback", id_prefix=f"post-{strategy}")
    post_responses = [publisher.predict(r).to_dict() for r in post_stream]

    events = publisher.metrics.events
    events_path = publisher.metrics.write_jsonl(drill_dir / "events.jsonl")
    mixed_events = publisher.metrics.by_phase("mixed")
    post_events = publisher.metrics.by_phase("post_rollback")

    checks: list[dict[str, Any]] = []

    # C1: mixed window actually carried v2 traffic.
    mixed_v2 = [e for e in mixed_events if e["route"]["model_version"] == "v2"]
    checks.append(
        _check(
            "mixed_window_has_v2_traffic",
            len(mixed_v2) > 0,
            f"mixed phase: {len(mixed_events)} events, {len(mixed_v2)} routed to v2",
        )
    )

    # C2: rollback restored the baseline config and recorded the action.
    cfg = publisher.config
    rb_ok = (
        cfg.config_version == baseline.config_version
        and tuple(cfg.enabled_versions) == ("v1",)
        and bool(publisher.config_store.rollbacks)
    )
    checks.append(
        _check(
            "rollback_restored_baseline_config",
            rb_ok,
            f"current config={cfg.config_version} enabled={list(cfg.enabled_versions)}; "
            f"rollback records={len(publisher.config_store.rollbacks)}",
        )
    )

    # C3: every post-rollback request routed to v1 with v1 schema/converter.
    post_bad_route = [
        e["request_id"]
        for e in post_events
        if e["route"]["model_version"] != "v1"
        or e["route"]["schema_version"] != "labels.v1"
        or e["route"]["converter_id"] != "identity:labels.v1"
    ]
    checks.append(
        _check(
            "post_rollback_routes_all_v1_bound_bundle",
            not post_bad_route,
            f"{len(post_events)} post events all on the v1 bundle"
            if not post_bad_route
            else f"bad routes: {post_bad_route[:5]}",
        )
    )

    # C4: result correctness — post-rollback responses equal direct v1 inference.
    mismatches: list[dict[str, Any]] = []
    for req, resp in zip(post_stream, post_responses):
        expected = v1_model.predict(req.text)
        result = resp["result"]
        if result.get("label_order") != list(V1_LABELS):
            mismatches.append({"request_id": req.request_id, "problem": "label order is not frozen v1"})
            continue
        for i, label in enumerate(V1_LABELS):
            got = result["probabilities"][i]
            exp = expected.probs[label]
            if got is None or abs(float(got) - exp) > 1e-12:
                mismatches.append(
                    {
                        "request_id": req.request_id,
                        "label": label,
                        "got": got,
                        "expected": exp,
                    }
                )
                break
    checks.append(
        _check(
            "post_rollback_results_match_direct_v1",
            not mismatches,
            f"compared {len(post_responses)} responses x {len(V1_LABELS)} positions against direct v1; "
            f"mismatches={len(mismatches)}"
            if not mismatches
            else f"first mismatches: {mismatches[:3]}",
        )
    )

    # C5: end-to-end binding for the mixed window — every logged native output
    # equals the direct prediction of the bundle the route named.
    binding_mismatches = []
    for e in mixed_events + post_events:
        bundle = registry.get(e["route"]["model_version"])
        direct = bundle.model.predict(e["text"])
        for label, p in direct.probs.items():
            logged = e["native"]["probs"].get(label)
            if logged is None or abs(logged - p) > 1e-12:
                binding_mismatches.append(e["request_id"])
                break
    checks.append(
        _check(
            "all_events_native_outputs_match_routed_model",
            not binding_mismatches,
            f"{len(events)} events reproduce the exact output of their routed bundle"
            if not binding_mismatches
            else f"mismatched events: {binding_mismatches[:5]}",
        )
    )

    # C6: metrics reconciliation (binding, probability integrity, partition,
    # count identity, no-split/no-zero-fill, post-v1 hygiene).
    reconciliation = reconcile(publisher.metrics, registry)
    failed = [c["name"] for c in reconciliation["checks"] if not c["ok"]]
    checks.append(
        _check(
            "metrics_reconcile_all_checks",
            reconciliation["ok"],
            "all reconcile checks passed" if reconciliation["ok"] else f"failed: {failed}",
        )
    )

    # C7: counts close across windows.
    phase_counts = reconciliation["by_phase"]
    count_ok = (
        phase_counts.get("mixed") == len(mixed_stream)
        and phase_counts.get("post_rollback") == len(post_stream)
        and reconciliation["total_events"] == len(mixed_stream) + len(post_stream)
    )
    checks.append(
        _check(
            "window_counts_reconcile",
            count_ok,
            f"mixed={phase_counts.get('mixed')} (expect {len(mixed_stream)}), "
            f"post={phase_counts.get('post_rollback')} (expect {len(post_stream)})",
        )
    )

    # C8: group-caliber continuity for the merged category across windows.
    group_table = group_caliber_table(events)
    mh_counts = {phase: group_table["winner_counts"].get(phase, {}).get("g:medical_health", 0) for phase in ("mixed", "post_rollback")}
    continuity_ok = mh_counts["mixed"] > 0 and mh_counts["post_rollback"] > 0
    checks.append(
        _check(
            "merged_group_series_continuous_across_rollback",
            continuity_ok,
            f"g:medical_health winner counts by phase: {mh_counts} "
            f"(v1 children summed at group caliber; v2 merge used directly)",
        )
    )

    # C9: the naive raw-label view shows the caliber cliff (trap visible).
    raw_table = naive_raw_label_table(events)
    raw_v1 = raw_table.get("v1", {})
    raw_v2 = raw_table.get("v2", {})
    cliff_ok = (
        ("medical" in raw_v1 or "wellness" in raw_v1)
        and "medical_health" in raw_v2
        and "weather" in raw_v1
        and "tech" in raw_v1
        and "weather" not in raw_v2
        and "tech" not in raw_v2
    )
    checks.append(
        _check(
            "naive_raw_label_cliff_visible",
            cliff_ok,
            "raw series split medical/wellness (v1) vs medical_health (v2); "
            "weather/tech exist only as v1 series — pooling raw labels would fake a collapse",
        )
    )

    # C10: response-level no-split/no-zero-fill on every projected response.
    projection_bad = []
    for resp in mixed_responses:
        r = resp["result"]
        if r.get("contract") == "legacy-v1-order" and resp["routing"]["model_version"] == "v2":
            order = r["label_order"]
            vec = r["probabilities"]
            for child in ("medical", "wellness", "weather", "tech"):
                if vec[order.index(child)] is not None:
                    projection_bad.append(resp["request_id"])
            mh = r.get("groups", {}).get("medical_health", {})
            if mh.get("splittable") is not False or not isinstance(mh.get("prob"), float):
                projection_bad.append(resp["request_id"])
    checks.append(
        _check(
            "projected_responses_have_null_slots_and_unsplit_group",
            not projection_bad,
            "all v2->legacy responses keep merged/retired slots null and carry splittable=false group"
            if not projection_bad
            else f"bad responses: {projection_bad[:5]}",
        )
    )

    ok = all(c["ok"] for c in checks)
    phase_model_counts: dict[str, dict[str, int]] = {}
    for phase in ("mixed", "post_rollback"):
        phase_events = publisher.metrics.by_phase(phase)
        phase_model_counts[phase] = {
            mv: sum(1 for e in phase_events if e["route"]["model_version"] == mv)
            for mv in ("v1", "v2")
        }
    drill_result = {
        "strategy": strategy,
        "ok": ok,
        "baseline_config_version": baseline.config_version,
        "mixed_config_version": mixed_config.config_version,
        "rollback_record": publisher.config_store.rollbacks[-1] if publisher.config_store.rollbacks else None,
        "stream_size": len(mixed_stream),
        "event_log": str(events_path),
        "checks": checks,
        "mismatches": mismatches[:10],
        "caliber": {
            "group_winner_counts_by_phase": group_table["winner_counts"],
            "group_mean_prob_by_phase": group_table["mean_prob"],
            "group_observed_by_phase": group_table["observed"],
            "naive_raw_winner_counts": raw_table,
            "route_counts_by_model": reconciliation["by_model_version"],
            "phase_counts": phase_counts,
            "phase_model_counts": phase_model_counts,
        },
        "reconcile": reconciliation,
    }
    (drill_dir / "drill_result.json").write_text(
        json.dumps(drill_result, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return drill_result


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(out)


def render_verification_markdown(results: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    lines.append("# 回滚演练与结果 / 统计口径核对报告")
    lines.append("")
    lines.append("> 由 `python -m publisher verify` 生成。流程：基线 v1 配置 → 下发混跑配置 → 混跑流量 → 回滚到基线 → 同流量重放 → 逐项核对。")
    lines.append("")
    all_ok = all(r["ok"] for r in results)
    lines.append(f"**总体结论：{'✅ 全部检查通过' if all_ok else '❌ 存在失败检查'}**")
    lines.append("")
    for r in results:
        lines.append(f"## 策略：{r['strategy']}")
        lines.append("")
        lines.append(
            f"- 基线配置 `{r['baseline_config_version']}` → 混跑配置 `{r['mixed_config_version']}` → "
            f"回滚至 `{r['rollback_record']['to_config_version'] if r['rollback_record'] else '-'}`"
        )
        lines.append(f"- 每窗口请求数：{r['stream_size']}；事件日志：`{r['event_log']}`")
        lines.append("")
        lines.append(_md_table(
            ["检查项", "结果", "明细"],
            [[c["name"], "PASS" if c["ok"] else "FAIL", c["detail"]] for c in r["checks"]],
        ))
        lines.append("")
        cal = r["caliber"]
        pmc = cal.get("phase_model_counts", {})
        lines.append("### 统计口径：路由版本 × 窗口")
        lines.append("")
        lines.append(_md_table(
            ["窗口", "v1 事件", "v2 事件", "合计"],
            [
                ["mixed", pmc.get("mixed", {}).get("v1", 0), pmc.get("mixed", {}).get("v2", 0), cal["phase_counts"].get("mixed", 0)],
                ["post_rollback", pmc.get("post_rollback", {}).get("v1", 0), pmc.get("post_rollback", {}).get("v2", 0), cal["phase_counts"].get("post_rollback", 0)],
            ],
        ))
        lines.append("")
        lines.append("### 口径陷阱：按原始标签字符串直接汇总（错误口径）")
        lines.append("")
        raw_rows = []
        for mv in ("v1", "v2"):
            for label, cnt in sorted(cal["naive_raw_winner_counts"].get(mv, {}).items()):
                raw_rows.append([mv, label, cnt])
        lines.append(_md_table(["模型版本", "原始标签", "赢家计数（全窗口）"], raw_rows))
        lines.append("")
        lines.append("> `medical`/`wellness` 只出现在 v1 序列，`medical_health` 只出现在 v2 序列；"
                     "若按标签名拼跨版本统计，合并类会在切换点假性归零/断崖，退役标签也会被误读为需求消失。")
        lines.append("")
        lines.append("### 正确口径：组对账序列（赢家计数，按窗口）")
        lines.append("")
        groups = r["reconcile"]["group_caliber"]["groups"]
        wc = cal["group_winner_counts_by_phase"]
        rows = []
        for g in groups:
            gid = g["group_id"]
            rows.append([
                gid,
                g["note"],
                wc.get("mixed", {}).get(gid, 0),
                wc.get("post_rollback", {}).get(gid, 0),
            ])
        lines.append(_md_table(["口径组", "说明", "mixed", "post_rollback"], rows))
        lines.append("")
    lines.append("## 核对方法学")
    lines.append("")
    lines.append("1. **结果核对**：回滚后同一语料重放，发布器返回的九位置向量与直接调用 `local-topic-cls-v1` 的 softmax 输出逐标签比对（容差 1e-12）。")
    lines.append("2. **绑定核对**：每条事件记录路由版本、bundle 的 schema 版本与 converter id；`reconcile` 断言三者与注册表中的同一 `VersionBundle` 一致。")
    lines.append("3. **口径核对**：指标只从模型原生输出聚合；跨版本统一到组本体（合并对求和、1:1 直连、退役标签独立成组）；缺失观测不计零。")
    lines.append("4. **回滚语义**：回滚是配置历史指针回到 last-known-good 快照并记录 rollback 事件；v2 被停用后，能力规则命中 v2 也会回退默认 v1。")
    lines.append("")
    return "\n".join(lines) + "\n"


def run_rollback_verification(reports_dir: str | Path | None = None) -> dict[str, Any]:
    reports_dir = Path(reports_dir) if reports_dir else REPORTS_DIR
    reports_dir.mkdir(parents=True, exist_ok=True)
    results = [run_drill(s, reports_dir) for s in ("tenant_pin", "capability")]
    payload = {
        "generated_by": "publisher.rollback_drill",
        "all_ok": all(r["ok"] for r in results),
        "results": results,
    }
    (reports_dir / "rollback_verification.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (reports_dir / "rollback_verification.md").write_text(
        render_verification_markdown(results), encoding="utf-8"
    )
    return payload
