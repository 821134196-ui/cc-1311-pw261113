"""Prediction event log and caliber-aware statistics / reconciliation.

Statistics must respect the label-caliber change just as the response layer
does:

* **Native caliber** — aggregate each model version's own labels only within
  that version.  Never pool raw label strings across ``labels.v1`` and
  ``labels.v2`` (``medical`` and ``medical_health`` are different series).
* **Group caliber** — the :data:`~publisher.labels.GROUP_CALIBER` ontology
  maps every label of both versions to a common group, so the merged category
  has one continuous series (v1 sums ``medical``+``wellness``; v2 uses
  ``medical_health`` directly).
* Absent labels stay absent: aggregation skips missing observations and reports
  ``observed`` counts instead of zero-filling.

:func:`reconcile` runs the invariant checks used by the rollback drill.
"""

from __future__ import annotations

import json
import math
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

from .labels import (
    GROUP_CALIBER,
    SCHEMA_V1,
    SCHEMA_V2,
    group_probabilities,
    group_winner,
)
from .registry import Registry


class MetricsStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._events: list[dict[str, Any]] = []

    def add(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._events.append(event)

    def extend(self, events: list[dict[str, Any]]) -> None:
        with self._lock:
            self._events.extend(events)

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)

    def by_phase(self, phase: Optional[str]) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("phase") == phase]

    def write_jsonl(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for event in self.events:
                fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        return path

    @classmethod
    def load_jsonl(cls, path: str | Path) -> "MetricsStore":
        store = cls()
        with Path(path).open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    store.add(json.loads(line))
        return store


# ---------------------------------------------------------------------------
# Aggregations
# ---------------------------------------------------------------------------

def counts_by(events: list[dict], key_fn) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for e in events:
        out[key_fn(e)] += 1
    return dict(out)


def native_winner_counts(events: list[dict]) -> dict[str, dict[str, int]]:
    """Winner counts per (model_version, native label)."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in events:
        native = e["native"]
        probs = native["probs"]
        if not probs:
            continue
        winner = max(probs, key=lambda k: probs[k])
        out[e["route"]["model_version"]][winner] += 1
    return {v: dict(labels) for v, labels in out.items()}


def native_prob_means(events: list[dict]) -> dict[str, dict[str, float]]:
    sums: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in events:
        mv = e["route"]["model_version"]
        for label, p in e["native"]["probs"].items():
            sums[mv][label] += float(p)
            counts[mv][label] += 1
    return {
        mv: {label: sums[mv][label] / counts[mv][label] for label in sums[mv]}
        for mv in sums
    }


def group_caliber_table(
    events: list[dict],
    *,
    by_phase: bool = True,
) -> dict[str, Any]:
    """Group-caliber winner counts and mean group probabilities.

    Returns ``counts[phase][group_id]`` and ``mean_prob[phase][group_id]`` plus
    ``observed[phase][group_id]`` (number of events with the group observable).
    """
    phases = sorted({e.get("phase") or "_unphased" for e in events}) if by_phase else ["_all"]
    selected = events if not by_phase else None

    counts: dict[str, dict[str, int]] = {}
    mean_sums: dict[str, dict[str, float]] = {}
    observed: dict[str, dict[str, int]] = {}

    for phase in phases:
        phase_events = events if not by_phase else [e for e in events if (e.get("phase") or "_unphased") == phase]
        c: dict[str, int] = defaultdict(int)
        s: dict[str, float] = defaultdict(float)
        o: dict[str, int] = defaultdict(int)
        for e in phase_events:
            native = e["native"]
            gp = group_probabilities(native["schema_id"], native["probs"])
            winner = group_winner(native["schema_id"], native["probs"])
            if winner is not None:
                c[winner] += 1
            for gid, p in gp.items():
                if p is not None:
                    s[gid] += p
                    o[gid] += 1
        counts[phase] = dict(c)
        observed[phase] = dict(o)
        mean_sums[phase] = {g: (s[g] / o[g] if o[g] else None) for g in s}

    return {
        "caliber": "group:ontology-g1",
        "groups": [
            {"group_id": gid, "note": g.note, "members": [list(m) for m in g.members]}
            for gid, g in GROUP_CALIBER.items()
        ],
        "winner_counts": counts,
        "observed": observed,
        "mean_prob": mean_sums,
    }


def naive_raw_label_table(events: list[dict]) -> dict[str, dict[str, int]]:
    """The *unsafe* cross-version raw-label winner table.

    Deliberately provided so the rollback report can show the caliber cliff
    (``medical``/``wellness`` vs ``medical_health`` as disjoint series).
    """
    return native_winner_counts(events)


# ---------------------------------------------------------------------------
# Reconciliation / invariant checks
# ---------------------------------------------------------------------------

def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def reconcile(store: MetricsStore, registry: Registry) -> dict[str, Any]:
    """Run all caliber/binding/integrity checks over an event store."""
    events = store.events
    checks: list[dict[str, Any]] = []
    n = len(events)

    checks.append(_check("event_count_nonempty", n > 0, f"{n} events"))

    # 1. Version<->schema<->converter binding provenance.
    binding_bad = []
    for e in events:
        route = e.get("route", {})
        mv = route.get("model_version")
        if mv not in registry:
            binding_bad.append(f"{e.get('request_id')}: unknown model {mv}")
            continue
        bundle = registry.get(mv)
        if route.get("schema_version") != bundle.schema.schema_id:
            binding_bad.append(
                f"{e.get('request_id')}: route schema {route.get('schema_version')} "
                f"!= bundle schema {bundle.schema.schema_id}"
            )
        if route.get("converter_id") != bundle.converter_id:
            binding_bad.append(
                f"{e.get('request_id')}: converter {route.get('converter_id')} "
                f"!= bundle converter {bundle.converter_id}"
            )
        if e["native"].get("schema_id") != bundle.schema.schema_id:
            binding_bad.append(f"{e.get('request_id')}: native schema mismatch")
    checks.append(
        _check(
            "route_conversion_bound_to_same_version",
            not binding_bad,
            f"all {n} events carry matching model/schema/converter"
            if not binding_bad
            else "; ".join(binding_bad[:5]),
        )
    )

    # 2. Native probability integrity.
    prob_bad = []
    for e in events:
        mv = e["route"]["model_version"]
        bundle = registry.get(mv)
        probs = e["native"]["probs"]
        for label, p in probs.items():
            if label not in bundle.schema.labels:
                prob_bad.append(f"{e['request_id']}: foreign label {label}")
            if not isinstance(p, (int, float)) or not math.isfinite(p) or p < 0 or p > 1:
                prob_bad.append(f"{e['request_id']}: bad prob {label}={p}")
        if set(probs) == set(bundle.schema.labels):
            total = sum(probs.values())
            if abs(total - 1.0) > 1e-6:
                prob_bad.append(f"{e['request_id']}: full softmax sums to {total:.6f}")
    checks.append(_check("native_probabilities_valid", not prob_bad, "values in [0,1], schema-bound, sums ~1" if not prob_bad else "; ".join(prob_bad[:5])))

    # 3. Group-caliber partition closes (group probs sum to ~1 per event).
    partition_bad = []
    for e in events:
        gp = group_probabilities(e["native"]["schema_id"], e["native"]["probs"])
        vals = [p for p in gp.values() if p is not None]
        # Every schema label has a group; full native output => all groups observed.
        if len(vals) != len([g for g in GROUP_CALIBER.values() if any(s == e["native"]["schema_id"] for s, _ in g.members)]):
            partition_bad.append(f"{e['request_id']}: not all caliber groups observable")
            continue
        total = sum(vals)
        if abs(total - 1.0) > 1e-6:
            partition_bad.append(f"{e['request_id']}: group caliber sums to {total:.6f}")
    checks.append(_check("group_caliber_partition_closes", not partition_bad, "groups partition each schema and sum to 1" if not partition_bad else "; ".join(partition_bad[:5])))

    # 4. Count identities.
    by_model = counts_by(events, lambda e: e["route"]["model_version"])
    by_phase = counts_by(events, lambda e: e.get("phase") or "_unphased")
    count_ok = sum(by_model.values()) == n and sum(by_phase.values()) == n
    checks.append(_check("count_identity", count_ok, f"by_model={by_model} by_phase={by_phase}"))

    # 5. No zero-fill in legacy projections: v2->legacy null slots stay null.
    zerofill_bad = []
    for e in events:
        view = e.get("view") or {}
        if view.get("contract") == "legacy-v1-order" and e["route"]["model_version"] == "v2":
            order = view.get("label_order", [])
            probs_list = view.get("probabilities", [])
            statuses = {s["label"]: s["status"] for s in view.get("label_status", [])}
            for child in ("medical", "wellness"):
                i = order.index(child)
                if probs_list[i] is not None:
                    zerofill_bad.append(f"{e['request_id']}: merged child {child} got a split value {probs_list[i]}")
                if statuses.get(child) != "merged_child":
                    zerofill_bad.append(f"{e['request_id']}: {child} status {statuses.get(child)}")
            for retired in ("weather", "tech"):
                i = order.index(retired)
                if probs_list[i] is not None:
                    zerofill_bad.append(f"{e['request_id']}: retired label {retired} zero/filled with {probs_list[i]}")
                if statuses.get(retired) != "retired":
                    zerofill_bad.append(f"{e['request_id']}: {retired} status {statuses.get(retired)}")
            groups = view.get("groups", {})
            mh = groups.get("medical_health")
            if not mh or mh.get("splittable") is not False or mh.get("prob") is None:
                zerofill_bad.append(f"{e['request_id']}: merge group sidecar missing/unsplit-flag wrong")
    checks.append(_check("legacy_projection_no_split_no_zerofill", not zerofill_bad, "merged children/retired slots are null with correct status; group aggregate carried unsplit" if not zerofill_bad else "; ".join(zerofill_bad[:5])))

    # 6. Rollback window hygiene (caller may assert stronger things separately).
    post = store.by_phase("post_rollback")
    if post:
        bad_route = [e["request_id"] for e in post if e["route"]["model_version"] != "v1"]
        checks.append(_check("post_rollback_all_v1", not bad_route, f"{len(post)} post-rollback events all served by v1" if not bad_route else f"non-v1 post events: {bad_route[:5]}"))

    ok = all(c["ok"] for c in checks)
    return {
        "ok": ok,
        "total_events": n,
        "by_model_version": by_model,
        "by_phase": by_phase,
        "native_winner_counts": native_winner_counts(events),
        "group_caliber": group_caliber_table(events),
        "checks": checks,
    }
