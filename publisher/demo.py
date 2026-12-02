"""Narrated end-to-end demo of the publisher's compatibility semantics.

Run: ``python -m publisher demo``
"""

from __future__ import annotations

import json
from typing import Any

from .labels import MIGRATION_V1_V2, UnsplitableGroupError
from .publisher import Publisher
from .scenario import load_config, projected_hazard


def _print_title(text: str) -> None:
    print("\n" + "=" * 78)
    print(text)
    print("=" * 78)


def _short(resp: dict[str, Any], *, keys: tuple[str, ...] = ("routing", "result")) -> None:
    print(json.dumps({k: resp[k] for k in keys}, ensure_ascii=False, indent=2))


def run_demo() -> int:
    pin_config = load_config("routing_pin")
    cap_config = load_config("routing_capability")

    # ------------------------------------------------------------------
    _print_title("场景 0：本地双版本模型已注册（版本束 = 模型 + Schema + 转换器）")
    pub = Publisher(config=pin_config)
    for bundle in pub.registry.bundles():
        desc = bundle.describe()
        print(f"- version={desc['version_id']} model={desc['model']['model_id']} "
              f"schema={desc['schema']['schema_id']} labels={desc['schema']['label_order']}")
        print(f"  converter={desc['converter_id']}")
        migration = desc.get("migration") or {}
        if migration.get("merges"):
            for m in migration["merges"]:
                print(f"  merge: {m['source_label']} <- {m['legacy_members']} "
                      f"(splittable={m['splittable']})")
        if migration.get("retired_legacy"):
            print(f"  retired in new schema: {migration['retired_legacy']}")

    medical_text = "医院医生为患者实施手术，术后诊断显示药物治疗有效，癌症疫苗临床进展顺利。"
    wellness_text = "每天坚持瑜伽和冥想，保证充足睡眠，配合营养饮食与健身锻炼，有助于养生保健。"
    weather_text = "气象台预报暴雨和台风来袭，气温骤降，雷阵雨伴随高湿度，沿海注意防范寒潮。"
    finance_text = "央行宣布降息，股市大盘涨停，股票基金营收增长，债券利率与汇率波动影响投资信心。"

    # ------------------------------------------------------------------
    _print_title("场景 1：旧顺序调用方 + 租户锁 v1（acme-bank/batch-etl，财经文本）")
    resp = pub.predict_dict({
        "text": finance_text,
        "tenant_id": "acme-bank",
        "caller_id": "batch-etl",
        "capabilities": ["schema:labels.v1-order"],
    })
    print("路由：", json.dumps(resp["routing"], ensure_ascii=False))
    r = resp["result"]
    print("旧顺序向量（9 个位置，与 v1 固定顺序一一对应）：")
    for i, (label, p) in enumerate(zip(r["label_order"], r["probabilities"])):
        print(f"  [{i}] {label:<13} {p:.6f}")
    print(f"  top_label={r['top_label']}")

    # ------------------------------------------------------------------
    _print_title("场景 2：v2 原生调用方 + 租户锁 v2（healthline/api-v2，医疗文本）")
    resp2 = pub.predict_dict({
        "text": medical_text,
        "tenant_id": "healthline",
        "caller_id": "api-v2",
        "capabilities": ["schema:labels.v2"],
    })
    _short(resp2)
    print("=> v2 原生只有 6 个标签；medical 与 wellness 已合并为 medical_health。")

    # ------------------------------------------------------------------
    _print_title("场景 3（核心）：旧顺序调用方读到 v2 结果 —— 合并概率不硬拆、缺失不为 0")
    resp3 = pub.predict_dict({
        "text": medical_text,
        "tenant_id": "healthline",
        "caller_id": "partner-feed",
        "capabilities": ["schema:labels.v1-order"],  # 该调用方只认旧九位顺序
    })
    r3 = resp3["result"]
    print("路由：", json.dumps(resp3["routing"], ensure_ascii=False))
    print("\n旧顺序投影向量（null = 该位置无对应概率，不是 0）：")
    for status in r3["label_status"]:
        p = status["probability"]
        p_txt = "null" if p is None else f"{p:.6f}"
        print(f"  [{status['index']}] {status['label']:<13} prob={p_txt:<10} "
              f"status={status['status']:<13} group={status.get('group_id')}")
    print("\n合并组侧车（聚合概率原样保留，splittable=false）：")
    print(json.dumps(r3["groups"], ensure_ascii=False, indent=2))
    print("\n发布器告警：")
    for w in r3["warnings"]:
        print(f"  ! {w}")
    print(f"\n诚实读法 top_atom = {json.dumps(r3['top_atom'], ensure_ascii=False)}")
    hazard = projected_hazard(r3)
    print(f"朴素零填充读法 top_label = {hazard['naive']['top_label']} "
          f"(向量质量和仅 {hazard['naive']['vector_mass']:.4f}) -> 危害演示 corrupted={hazard['corrupted']}")
    try:
        MIGRATION_V1_V2.split_merge("medical_health")
    except UnsplitableGroupError as exc:
        print(f"显式拆分被拒绝：{exc}")

    # ------------------------------------------------------------------
    _print_title("场景 4：退役标签 weather 的旧顺序位置同样是 null")
    resp4 = pub.predict_dict({
        "text": weather_text,
        "tenant_id": "globemedia",
        "caller_id": "cms-importer",
        "capabilities": ["schema:labels.v1-order"],
    })
    r4 = resp4["result"]
    print("路由模型：", resp4["routing"]["model_version"], " 合同：", r4["contract"])
    for status in r4["label_status"]:
        if status["label"] in ("weather", "tech", "medical", "wellness"):
            print(f"  {status['label']:<13} prob={status['probability']} status={status['status']}")
    print("top_atom:", json.dumps(r4["top_atom"], ensure_ascii=False))

    # ------------------------------------------------------------------
    _print_title("场景 5：切换到「按调用方能力」策略 —— 同一医疗文本的三种调用方")
    pub_cap = Publisher(config=cap_config)
    for tenant, caller, caps in (
        ("healthline", "api-v2", ["schema:labels.v2"]),
        ("healthline", "partner-feed", ["schema:labels.v1-order", "view:group-sidecar"]),
        ("globemedia", "cms-importer", ["schema:labels.v1-order"]),
    ):
        resp = pub_cap.predict_dict({"text": medical_text, "tenant_id": tenant,
                                     "caller_id": caller, "capabilities": caps})
        print(f"\n- {tenant}/{caller} caps={caps}")
        print(f"  route: {resp['routing']['model_version']} + {resp['routing']['wire_contract']} "
              f"({resp['routing']['decision_reason']})")
        res = resp["result"]
        if res["contract"] == "native":
            print(f"  native top={res['top_label']} probs={ {k: round(v,4) for k,v in res['scores'].items()} }")
        else:
            print(f"  legacy vector={[None if p is None else round(p,4) for p in res['probabilities']]}")
            print(f"  groups={ {gid: (None if g.get('prob') is None else round(g['prob'],4)) for gid,g in res['groups'].items()} }")

    # ------------------------------------------------------------------
    _print_title("场景 6：回滚 —— 把 pin 配置回退到基线 v1 后，同文本结果回到直接 v1")
    from .scenario import baseline_config
    pub2 = Publisher(config=baseline_config("tenant_pin"))
    pub2.apply_config(pin_config, note="demo deploy mixed")
    before = pub2.predict_dict({"text": medical_text, "tenant_id": "healthline",
                                "caller_id": "partner-feed",
                                "capabilities": ["schema:labels.v1-order"]})
    print(f"回滚前（混跑）: model={before['routing']['model_version']} "
          f"medical 槽={before['result']['probabilities'][3]} wellness 槽={before['result']['probabilities'][4]}")
    restored = pub2.rollback(reason="demo rollback")
    after = pub2.predict_dict({"text": medical_text, "tenant_id": "healthline",
                               "caller_id": "partner-feed",
                               "capabilities": ["schema:labels.v1-order"]})
    print(f"回滚配置: {restored.config_version} enabled={list(restored.enabled_versions)}")
    print(f"回滚后: model={after['routing']['model_version']} "
          f"向量={[round(p,4) for p in after['result']['probabilities']]}")
    print("回滚后与 v1 直接推理一致（由 `python -m publisher verify` 逐标签 1e-12 核对）。")

    print("\n演示完成。下一步：`python -m publisher compare` 生成策略对比报告；"
          "`python -m publisher verify` 运行完整回滚核对；`python -m publisher serve` 启动 HTTP 服务。")
    return 0
