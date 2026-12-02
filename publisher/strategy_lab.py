"""Compare 逐租户锁版本 vs 按调用方能力切换 on one paired traffic scenario.

Produces ``reports/strategy_comparison.json`` and
``reports/strategy_comparison.md`` with measured numbers (no hand-waving):

* route/contract buckets for the fixed 8-caller x 26-text stream;
* how many callers receive a schema that exactly matches their capability;
* the naive zero-fill corruption hazard on projected responses;
* per-tenant cross-caller result stability at group caliber;
* direct v1-vs-v2 corpus agreement (native and group caliber);
* metrics reconciliation status.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .labels import SCHEMA_V1, SCHEMA_V2, V2_LABELS, group_winner
from .metrics import MetricsStore, reconcile
from .publisher import Publisher
from .registry import default_registry
from .scenario import (
    CALLERS,
    REPORTS_DIR,
    build_stream,
    load_config,
    load_corpus,
    projected_hazard,
)

STRATEGIES = ("tenant_pin", "capability")
STRATEGY_TITLES = {
    "tenant_pin": "逐租户锁版本 (tenant pin)",
    "capability": "按调用方能力切换 (capability)",
}


def _bucket(resp: dict) -> str:
    route = resp["routing"]
    result = resp["result"]
    mv = route["model_version"]
    wire = result["contract"]
    if mv == "v1" and wire == "legacy-v1-order":
        return "v1_legacy_native"
    if mv == "v2" and wire == "native":
        return "v2_native"
    if mv == "v2" and wire == "legacy-v1-order":
        return "v2_legacy_projection"
    if mv == "v1" and wire == "native":
        return "v1_native"
    return f"other:{mv}/{wire}"


def run_strategy(strategy: str, reports_dir: Path) -> dict[str, Any]:
    config = load_config(strategy)
    registry = default_registry()
    publisher = Publisher(registry=registry, config=config)
    corpus = load_corpus()
    stream = build_stream(corpus, phase="mixed")

    responses = [publisher.predict(r).to_dict() for r in stream]
    store: MetricsStore = publisher.metrics
    run_dir = reports_dir / "runs" / strategy
    events_path = store.write_jsonl(run_dir / "events.jsonl")

    kind_by_caller = {c.caller_id: c.kind for c in CALLERS}
    desc_by_caller = {c.caller_id: c.description for c in CALLERS}

    bucket_counts: dict[str, int] = defaultdict(int)
    kind_bucket: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    route_version_counts: dict[str, int] = defaultdict(int)
    wire_counts: dict[str, int] = defaultdict(int)

    hazard_total = 0
    hazard_corrupt = 0
    hazard_examples: list[dict] = []

    # Capability-fit accounting.
    fit_exact = 0          # caller receives exactly the contract its caps ask for
    fit_projected = 0      # legacy-order caller receives the honest v2 projection
    fit_older_schema = 0   # v2-capable caller is served v1 because of pin
    fit_legacy_on_v2 = 0   # legacy-order caller projected onto v2

    tenant_versions: dict[str, set[str]] = defaultdict(set)
    # (tenant, text) -> set of group winners across that tenant's callers
    tenant_text_winners: dict[tuple[str, str], set[str]] = defaultdict(set)
    text_by_req = {r.request_id: r.text for r in stream}

    for req, resp in zip(stream, responses):
        bucket = _bucket(resp)
        bucket_counts[bucket] += 1
        kind = kind_by_caller[req.caller_id]
        kind_bucket[kind][bucket] += 1
        route_version_counts[resp["routing"]["model_version"]] += 1
        wire_counts[resp["result"]["contract"]] += 1
        tenant_versions[req.tenant_id].add(resp["routing"]["model_version"])

        event = next(e for e in store.events if e["request_id"] == req.request_id)
        gw = group_winner(event["native"]["schema_id"], event["native"]["probs"])
        tenant_text_winners[(req.tenant_id, req.text)].add(gw or "unknown")

        caps = set(req.capabilities)
        if kind == "new-native":
            if bucket == "v2_native":
                fit_exact += 1
            elif bucket == "v1_native":
                fit_older_schema += 1
        elif kind == "legacy-pos":
            if bucket == "v1_legacy_native":
                fit_exact += 1
            elif bucket == "v2_legacy_projection":
                fit_legacy_on_v2 += 1
        elif kind == "legacy-proj-aware":
            if bucket == "v2_legacy_projection":
                fit_projected += 1

        if bucket == "v2_legacy_projection":
            h = projected_hazard(resp["result"])
            hazard_total += 1
            if h["corrupted"]:
                hazard_corrupt += 1
                if len(hazard_examples) < 3:
                    hazard_examples.append(
                        {
                            "tenant": req.tenant_id,
                            "caller": req.caller_id,
                            "text": req.text,
                            "naive_top": h["naive"]["top_label"],
                            "naive_vector_mass": h["naive"]["vector_mass"],
                            "honest_top_atom": h["honest_top_atom"],
                            "reason": h["reason"],
                        }
                    )

    tenant_disagreements = sum(1 for winners in tenant_text_winners.values() if len(winners) > 1)
    tenant_text_pairs = len(tenant_text_winners)
    multi_version_tenants = {t: sorted(vs) for t, vs in tenant_versions.items() if len(vs) > 1}

    reconciliation = reconcile(store, registry)

    # Direct cross-model agreement on the fixed corpus.
    v1_model = registry.get("v1").model
    v2_model = registry.get("v2").model
    group_agree = 0
    shared_native_agree = 0
    group_pairs: list[dict] = []
    for item in corpus:
        o1 = v1_model.predict(item["text"])
        o2 = v2_model.predict(item["text"])
        g1 = group_winner(SCHEMA_V1, o1.probs)
        g2 = group_winner(SCHEMA_V2, o2.probs)
        group_agree += int(g1 == g2)
        t1 = max(o1.probs, key=lambda k: o1.probs[k])
        t2 = max(o2.probs, key=lambda k: o2.probs[k])
        shared_top_same = t1 == t2 and t1 in V2_LABELS
        shared_native_agree += int(shared_top_same)
        group_pairs.append(
            {
                "id": item["id"],
                "expected_group": item["expected_group"],
                "v1_native_top": t1,
                "v2_native_top": t2,
                "v1_group_top": g1,
                "v2_group_top": g2,
                "group_agree": g1 == g2,
            }
        )

    total = len(stream)
    report = {
        "strategy": strategy,
        "title": STRATEGY_TITLES[strategy],
        "config_version": config.config_version,
        "config": config.to_dict(),
        "events_path": str(events_path.relative_to(REPORTS_DIR.parent)) if str(events_path).startswith(str(REPORTS_DIR)) else str(events_path),
        "total_requests": total,
        "route_version_counts": dict(route_version_counts),
        "wire_contract_counts": dict(wire_counts),
        "bucket_counts": dict(bucket_counts),
        "kind_bucket_counts": {k: dict(v) for k, v in kind_bucket.items()},
        "caller_descriptions": desc_by_caller,
        "capability_fit": {
            "exact_native_or_legacy_match": fit_exact,
            "projection_aware_match": fit_projected,
            "legacy_order_on_v2_projection": fit_legacy_on_v2,
            "v2_capable_served_v1": fit_older_schema,
        },
        "v2_share": round(route_version_counts.get("v2", 0) / total, 4),
        "tenant_versions": {t: sorted(vs) for t, vs in tenant_versions.items()},
        "multi_version_tenants": multi_version_tenants,
        "within_tenant_text_pairs": tenant_text_pairs,
        "within_tenant_group_winner_disagreements": tenant_disagreements,
        "naive_zero_fill_hazard": {
            "projected_responses": hazard_total,
            "corrupted_argmax": hazard_corrupt,
            "corruption_rate": round(hazard_corrupt / hazard_total, 4) if hazard_total else 0.0,
            "examples": hazard_examples,
        },
        "cross_model_corpus_agreement": {
            "corpus_size": len(corpus),
            "group_caliber_agree": group_agree,
            "group_caliber_agree_rate": round(group_agree / len(corpus), 4),
            "shared_native_top_agree": shared_native_agree,
            "shared_native_top_agree_rate": round(shared_native_agree / len(corpus), 4),
            "pairs": group_pairs,
        },
        "reconcile_ok": reconciliation["ok"],
        "reconcile_checks": reconciliation["checks"],
        "group_caliber_table": reconciliation["group_caliber"],
        "native_winner_counts": reconciliation["native_winner_counts"],
    }
    return report


def render_comparison_markdown(reports: list[dict[str, Any]]) -> str:
    pin = next(r for r in reports if r["strategy"] == "tenant_pin")
    cap = next(r for r in reports if r["strategy"] == "capability")
    lines: list[str] = []
    lines.append("# 路由策略对比：逐租户锁版本 vs 按调用方能力切换")
    lines.append("")
    lines.append("> 由 `python -m publisher compare` 基于固定语料与固定调用方流量（8 个调用方 × 26 条文本 = 208 请求/策略）"
                 "在本地双版本模型上实测生成。所有数字来自 `reports/strategy_comparison.json` 与事件日志。")
    lines.append("")
    lines.append("## 1. 场景与标签变更")
    lines.append("")
    lines.append("- 旧契约 `labels.v1`：9 个固定位置标签 `news, sports, finance, medical, wellness, education, entertainment, weather, tech`。")
    lines.append("- 新模型 `labels.v2`：6 个标签；`medical`+`wellness` 合并为 `medical_health`（概率为整组聚合，禁止拆回）；`weather`、`tech` 退役（不返回，投影为 `null` 而非 0）。")
    lines.append("- 4 个租户、8 个调用方：4 个纯旧顺序调用方、3 个 v2 原生调用方、1 个已适配组侧车的旧顺序调用方。")
    lines.append("")
    lines.append("## 2. 总览指标")
    lines.append("")
    lines.append("| 指标 | 逐租户锁版本 | 按调用方能力切换 |")
    lines.append("|---|---:|---:|")

    def row(name: str, a: Any, b: Any) -> None:
        lines.append(f"| {name} | {a} | {b} |")

    row("配置版本", pin["config_version"], cap["config_version"])
    row("总请求数", pin["total_requests"], cap["total_requests"])
    row("v2 承载请求数", pin["route_version_counts"].get("v2", 0), cap["route_version_counts"].get("v2", 0))
    row("v2 流量占比", f"{pin['v2_share']:.1%}", f"{cap['v2_share']:.1%}")
    row("v1 旧顺序原生（无 null 槽）", pin["bucket_counts"].get("v1_legacy_native", 0), cap["bucket_counts"].get("v1_legacy_native", 0))
    row("v2 原生契约", pin["bucket_counts"].get("v2_native", 0), cap["bucket_counts"].get("v2_native", 0))
    row("v2→旧顺序诚实投影（含 null/组）", pin["bucket_counts"].get("v2_legacy_projection", 0), cap["bucket_counts"].get("v2_legacy_projection", 0))
    row("v1 原生视图（v2 能力调用方被锁旧版）", pin["bucket_counts"].get("v1_native", 0), cap["bucket_counts"].get("v1_native", 0))
    row("能力完全匹配的调用方请求", pin["capability_fit"]["exact_native_or_legacy_match"] + pin["capability_fit"]["projection_aware_match"],
        cap["capability_fit"]["exact_native_or_legacy_match"] + cap["capability_fit"]["projection_aware_match"])
    row("旧顺序调用方落在 v2 投影（需 null 感知）", pin["capability_fit"]["legacy_order_on_v2_projection"], cap["capability_fit"]["legacy_order_on_v2_projection"])
    row("v2 能力调用方被服务于 v1", pin["capability_fit"]["v2_capable_served_v1"], cap["capability_fit"]["v2_capable_served_v1"])
    row("跨版本租户数量", len(pin["multi_version_tenants"]), len(cap["multi_version_tenants"]))
    row("租户内同文本组口径赢家分歧", f"{pin['within_tenant_group_winner_disagreements']}/{pin['within_tenant_text_pairs']}",
        f"{cap['within_tenant_group_winner_disagreements']}/{cap['within_tenant_text_pairs']}")
    hz_p = pin["naive_zero_fill_hazard"]
    hz_c = cap["naive_zero_fill_hazard"]
    row("朴素零填充导致 argmax 错误（投影响应中）",
        f"{hz_p['corrupted_argmax']}/{hz_p['projected_responses']}（{hz_p['corruption_rate']:.1%}）",
        f"{hz_c['corrupted_argmax']}/{hz_c['projected_responses']}（{hz_c['corruption_rate']:.1%}）")
    row("指标对账 reconcile", "PASS" if pin["reconcile_ok"] else "FAIL", "PASS" if cap["reconcile_ok"] else "FAIL")
    lines.append("")

    lines.append("## 3. 分调用方类型的落点")
    lines.append("")
    lines.append("| 调用方类型 | 策略 | v1旧顺序原生 | v2原生 | v2旧顺序投影 | v1原生视图 |")
    lines.append("|---|---|---:|---:|---:|---:|")
    for strategy, rep in (("tenant_pin", pin), ("capability", cap)):
        for kind in ("legacy-pos", "new-native", "legacy-proj-aware"):
            b = rep["kind_bucket_counts"].get(kind, {})
            lines.append(
                f"| {kind} | {strategy} | {b.get('v1_legacy_native', 0)} | "
                f"{b.get('v2_native', 0)} | {b.get('v2_legacy_projection', 0)} | {b.get('v1_native', 0)} |"
            )
    lines.append("")

    lines.append("## 4. 为什么不能零填充：实测危害样例")
    lines.append("")
    for rep in (pin, cap):
        examples = rep["naive_zero_fill_hazard"]["examples"]
        if not examples:
            continue
        lines.append(f"**{rep['title']}**")
        lines.append("")
        for ex in examples[:2]:
            atom = ex["honest_top_atom"] or {}
            lines.append(
                f"- 租户 `{ex['tenant']}` / 调用方 `{ex['caller']}`：文本「{ex['text'][:34]}…」"
                f"诚实读首原子 = `{atom.get('kind')}:{atom.get('id')}`（p={atom.get('prob'):.3f}）；"
                f"朴素零填充 argmax 误判为 `{ex['naive_top']}`（向量质量和仅 {ex['naive_vector_mass']:.2f}）。"
            )
        lines.append("")

    lines.append("## 5. 两个模型本身的口径差异（与路由策略无关）")
    lines.append("")
    ca = pin["cross_model_corpus_agreement"]
    lines.append(f"- 组口径（合并组归一后）赢家一致：**{ca['group_caliber_agree']}/{ca['corpus_size']} "
                 f"= {ca['group_caliber_agree_rate']:.0%}**。")
    lines.append(f"- 共享标签原生首位完全一致：**{ca['shared_native_top_agree']}/{ca['corpus_size']} "
                 f"= {ca['shared_native_top_agree_rate']:.0%}**（weather/tech 文本在 v2 中被强制归入其余类，属预期口径差异）。")
    lines.append("")
    lines.append("## 6. 结论与建议")
    lines.append("")
    lines.append("**逐租户锁版本**的优势是治理与统计口径简单：一个租户的全部流量永远落在同一个版本束，"
                 "同文本结果可复现、租户级看板口径连续、回滚单位清晰（改一个 pin 即整租户回退）。"
                 "代价是能力错配：v2 已就绪的调用方会被旧 pin 挡在 v1 之外（本场景 "
                 f"{pin['capability_fit']['v2_capable_served_v1']} 次），而 v2 租户里的纯旧顺序调用方必须消费带 null 与组侧车的投影"
                 f"（{pin['capability_fit']['legacy_order_on_v2_projection']} 次），对读取方有契约要求。")
    lines.append("")
    lines.append("**按调用方能力切换**让每个调用方拿到与其契约匹配的版本：纯旧顺序调用方继续由在役 v1 输出完整九标签向量，"
                 "v2 原生调用方直接消费新 schema，只有显式声明组侧车能力的迁移中调用方走 v2 诚实投影。"
                 "代价是同一租户流量可能跨两个版本（本场景 "
                 f"{len(cap['multi_version_tenants'])} 个租户跨版本，租户内同文本组赢家分歧 "
                 f"{cap['within_tenant_group_winner_disagreements']} 对），统计必须按版本/组口径分层，回滚需要能力规则的停用回退。")
    lines.append("")
    lines.append("**推荐落地形态（混合）**：以**租户锁版本作为发布与回滚的最小单位**（配置版本、快照、回滚都按租户 pin 生效），"
                 "在锁版本束内用调用方能力选择**输出视图**（原生 / 旧顺序诚实投影）；"
                 "对已完成契约升级的调用方，通过能力规则把其路由到同租户允许的新版本，"
                 "并把 `labels.v1` 旧模型保留为回滚兜底。无论哪种策略，转换都从路由解析出的同一个 `VersionBundle` 取得，"
                 "统计一律走原生版本口径 + 组对账口径，禁止跨版本直接拼原始标签序列。")
    lines.append("")
    return "\n".join(lines) + "\n"


def run_comparison(reports_dir: str | Path | None = None) -> dict[str, Any]:
    reports_dir = Path(reports_dir) if reports_dir else REPORTS_DIR
    reports_dir.mkdir(parents=True, exist_ok=True)
    reports = [run_strategy(s, reports_dir) for s in STRATEGIES]
    payload = {
        "generated_by": "publisher.strategy_lab",
        "scenario": {
            "callers": [c.__dict__ for c in CALLERS],
            "corpus_size": len(load_corpus()),
            "requests_per_strategy": len(CALLERS) * len(load_corpus()),
        },
        "strategies": reports,
    }
    (reports_dir / "strategy_comparison.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (reports_dir / "strategy_comparison.md").write_text(
        render_comparison_markdown(reports), encoding="utf-8"
    )
    return payload
