"""Deterministic traffic scenario: tenants, callers, corpus, hazard model.

The same request stream (same tenant/caller/text triples) is replayed under
both routing strategies so the comparison is paired.  Caller profiles encode
the real-world compatibility split:

* ``legacy-pos``            — parser hard-wired to the frozen v1 9-position order;
* ``new-native``            — understands the v2 6-label native contract;
* ``legacy-proj-aware``     — keeps the v1 order but reads null slots + groups.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .routing import (
    CAP_GROUP_SIDECAR,
    CAP_LEGACY_ORDER,
    CAP_V2_NATIVE,
    PredictRequest,
    RoutingConfig,
    STRATEGY_CAPABILITY,
    STRATEGY_PIN,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CORPUS_PATH = REPO_ROOT / "data" / "corpus.json"
CONFIG_DIR = REPO_ROOT / "config"
REPORTS_DIR = REPO_ROOT / "reports"


@dataclass(frozen=True)
class CallerSpec:
    tenant_id: str
    caller_id: str
    kind: str
    capabilities: tuple[str, ...]
    description: str


CALLERS: tuple[CallerSpec, ...] = (
    CallerSpec("acme-bank", "batch-etl", "legacy-pos", (CAP_LEGACY_ORDER,),
               "银行离线 ETL，按 v1 位置下标读标签"),
    CallerSpec("acme-bank", "risk-console", "legacy-pos", (CAP_LEGACY_ORDER,),
               "风控控制台旧前端，硬编码 v1 九标签顺序"),
    CallerSpec("globemedia", "mobile-app", "new-native", (CAP_V2_NATIVE,),
               "新媒体 App，原生消费 v2 六标签"),
    CallerSpec("globemedia", "cms-importer", "legacy-pos", (CAP_LEGACY_ORDER,),
               "CMS 导入管道仍依赖旧标签顺序"),
    CallerSpec("healthline", "api-v2", "new-native", (CAP_V2_NATIVE,),
               "健康业务新 API，原生 v2（含合并类）"),
    CallerSpec("healthline", "partner-feed", "legacy-proj-aware",
               (CAP_LEGACY_ORDER, CAP_GROUP_SIDECAR),
               "合作方推送，旧顺序 + 已适配组侧车与 null 语义"),
    CallerSpec("weathertech", "legacy-www", "legacy-pos", (CAP_LEGACY_ORDER,),
               "天气科技门户旧站点，依赖 v1 顺序（含 weather/tech）"),
    CallerSpec("weathertech", "research-lab", "new-native", (CAP_V2_NATIVE,),
               "研究院实验台，已切换 v2 原生契约"),
)

TENANTS = ("acme-bank", "globemedia", "healthline", "weathertech")


def load_corpus(path: str | Path | None = None) -> list[dict[str, Any]]:
    path = Path(path) if path else CORPUS_PATH
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    corpus = data["corpus"] if isinstance(data, dict) and "corpus" in data else data
    if not corpus:
        raise ValueError("empty corpus")
    return corpus


def config_stem(strategy: str) -> str:
    """Map a routing strategy id to its shipped config file stem."""
    return {
        STRATEGY_PIN: "routing_pin",
        STRATEGY_CAPABILITY: "routing_capability",
    }.get(strategy, f"routing_{strategy}")


def load_config(name: str, config_dir: str | Path | None = None) -> RoutingConfig:
    """Load one of the shipped configs by stem, e.g. ``routing_pin``.

    Also accepts a strategy id (``tenant_pin`` / ``capability``).
    """
    if name in ("tenant_pin", "capability"):
        name = config_stem(name)
    path = Path(config_dir) if config_dir else CONFIG_DIR
    path = path / f"{name}.json"
    return RoutingConfig.from_dict(json.loads(path.read_text(encoding="utf-8")))


def baseline_config(strategy: str) -> RoutingConfig:
    """The rollback target: same strategy family, all traffic forced to v1."""
    if strategy == STRATEGY_PIN:
        return RoutingConfig(
            config_version="cfg-baseline-pin-v1",
            strategy=STRATEGY_PIN,
            default_version="v1",
            enabled_versions=("v1",),
            tenant_pins={t: "v1" for t in TENANTS},
            note="rollback baseline: every tenant pinned to v1, v2 disabled",
        )
    if strategy == STRATEGY_CAPABILITY:
        return RoutingConfig(
            config_version="cfg-baseline-cap-v1",
            strategy=STRATEGY_CAPABILITY,
            default_version="v1",
            enabled_versions=("v1",),
            capability_rules=(),
            note="rollback baseline: no capability rules; default v1 only, v2 disabled",
        )
    raise ValueError(f"unknown strategy {strategy!r}")


def build_stream(
    corpus: list[dict[str, Any]],
    callers: tuple[CallerSpec, ...] = CALLERS,
    *,
    phase: Optional[str] = None,
    id_prefix: str = "stream",
) -> list[PredictRequest]:
    """Every caller classifies every corpus text once (paired across runs)."""
    stream: list[PredictRequest] = []
    seq = 0
    for caller in callers:
        for item in corpus:
            seq += 1
            stream.append(
                PredictRequest(
                    text=item["text"],
                    tenant_id=caller.tenant_id,
                    caller_id=caller.caller_id,
                    capabilities=caller.capabilities,
                    request_id=f"{id_prefix}-{seq:04d}",
                    phase=phase,
                )
            )
    return stream


def tag_phase(stream: list[PredictRequest], phase: str) -> list[PredictRequest]:
    for req in stream:
        req.phase = phase
    return stream


# ---------------------------------------------------------------------------
# Naive legacy-consumer hazard analysis (offline simulation of the unsafe read)
# ---------------------------------------------------------------------------

def naive_zero_fill_read(result: dict[str, Any]) -> dict[str, Any]:
    """Simulate a legacy caller that turns ``null`` into ``0.0`` and argmaxes.

    This is exactly the unsafe behavior the publisher contract is designed to
    prevent.  It is used only to quantify the hazard, never by the publisher.
    """
    order = result["label_order"]
    vec = [0.0 if p is None else float(p) for p in result["probabilities"]]
    best_i = max(range(len(vec)), key=lambda i: vec[i])
    return {
        "reader": "naive_zero_fill_argmax",
        "top_index": best_i,
        "top_label": order[best_i],
        "top_prob": vec[best_i],
        "vector_mass": round(sum(vec), 12),
    }


def honest_group_aware_read(result: dict[str, Any]) -> dict[str, Any]:
    """The contract-correct read: rank direct labels and un-split groups."""
    return {"reader": "honest_group_aware", "top_atom": result.get("top_atom")}


def projected_hazard(result: dict[str, Any]) -> dict[str, Any]:
    """Compare the naive zero-fill read with the honest atom read.

    Returns ``corrupted=True`` when the naive argmax misses the true top atom
    (typically because the winning merged group's two child slots are null and
    got zero-filled, making the group invisible to a positional argmax).
    """
    naive = naive_zero_fill_read(result)
    honest = honest_group_aware_read(result)
    atom = honest["top_atom"] or {}
    honest_id = atom.get("id")
    honest_kind = atom.get("kind")
    if honest_kind == "group":
        # A positional vector over legacy slots cannot name the group at all;
        # the naive winner is necessarily a different (shared) slot.
        corrupted = naive["top_label"] != honest_id
        reason = f"merged group {honest_id!r} is the top atom ({atom.get('prob'):.3f}); " \
                 f"zero-filling its child slots makes naive argmax pick {naive['top_label']!r}"
    else:
        corrupted = naive["top_label"] != honest_id
        reason = "naive positional argmax disagrees with the honest direct-label top"
    return {
        "corrupted": corrupted,
        "reason": reason if corrupted else "naive read happens to agree",
        "naive": naive,
        "honest_top_atom": atom,
    }
