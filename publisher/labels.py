"""Versioned label schemas and the v1 <-> v2 migration contract.

The label ontology is the single source of truth for *what a probability means*.

Evolution story (this package's worked example)
-----------------------------------------------
``labels.v1`` — the frozen legacy positional contract, 9 labels in a fixed
order that old callers index by position::

    0 news  1 sports  2 finance  3 medical  4 wellness
    5 education  6 entertainment  7 weather  8 tech

``labels.v2`` — the retrained model ships 6 labels:

* ``medical`` + ``wellness`` are **merged** into one class ``medical_health``
  (one probability for the whole group; the model never emits the split).
* ``weather`` and ``tech`` are **retired** (the new model has no such output).

Hard rules enforced here
------------------------
1. A merged group probability is an *aggregate*.  It is never split back into
   the legacy children — :meth:`MigrationMap.project_to_legacy` puts ``None``
   in the child slots and carries the aggregate in ``groups`` with
   ``splittable=False``.  There is deliberately no split API.
2. A label the model did not return is represented as ``None`` / ``missing``,
   never as ``0.0``.  ``0.0`` is a real emitted probability and is distinct.
3. Every projection is tied to a concrete pair of schema versions and is
   reached through a :class:`~publisher.registry.VersionBundle`, so routing
   version and conversion version cannot diverge.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

# ---------------------------------------------------------------------------
# Canonical schema ids and the frozen legacy order
# ---------------------------------------------------------------------------

SCHEMA_V1 = "labels.v1"
SCHEMA_V2 = "labels.v2"

#: The immutable positional order legacy callers depend on.  Do not reorder.
V1_LABELS: tuple[str, ...] = (
    "news",
    "sports",
    "finance",
    "medical",
    "wellness",
    "education",
    "entertainment",
    "weather",
    "tech",
)

V1_LABEL_ZH: dict[str, str] = {
    "news": "新闻资讯",
    "sports": "体育赛事",
    "finance": "财经金融",
    "medical": "医疗",
    "wellness": "健康养生",
    "education": "教育学习",
    "entertainment": "娱乐影视",
    "weather": "天气气象",
    "tech": "科技",
}

#: The new model's native output order.
V2_LABELS: tuple[str, ...] = (
    "news",
    "sports",
    "finance",
    "medical_health",
    "education",
    "entertainment",
)

V2_LABEL_ZH: dict[str, str] = {
    "news": "新闻资讯",
    "sports": "体育赛事",
    "finance": "财经金融",
    "medical_health": "医疗健康（medical + wellness 合并）",
    "education": "教育学习",
    "entertainment": "娱乐影视",
}

LEGACY_CONTRACT = "legacy-v1-order"
NATIVE_CONTRACT = "native"


class LabelContractError(ValueError):
    """Raised when a label contract / projection request is invalid."""


class UnsplitableGroupError(LabelContractError):
    """Raised if anyone tries to fabricate per-child probabilities for a merge."""


@dataclass(frozen=True)
class LabelSchema:
    """An ordered, versioned label set.

    ``labels`` is the canonical positional order of the schema — the order a
    model emits and a native caller indexes.
    """

    schema_id: str
    schema_version: str
    labels: tuple[str, ...]
    display_zh: Mapping[str, str] = field(default_factory=dict)
    description: str = ""

    def __post_init__(self) -> None:
        if len(set(self.labels)) != len(self.labels):
            raise LabelContractError(f"duplicate labels in {self.schema_id}: {self.labels}")

    def index(self, label: str) -> int:
        return self.labels.index(label)

    def __contains__(self, label: object) -> bool:
        return label in self.labels

    def zh(self, label: str) -> str:
        return dict(self.display_zh).get(label, label)

    def to_dict(self) -> dict:
        return {
            "schema_id": self.schema_id,
            "schema_version": self.schema_version,
            "label_order": list(self.labels),
            "display_zh": dict(self.display_zh),
            "description": self.description,
        }


V1_SCHEMA = LabelSchema(
    schema_id=SCHEMA_V1,
    schema_version="1.0.0",
    labels=V1_LABELS,
    display_zh=V1_LABEL_ZH,
    description="Legacy 9-label positional contract (frozen).",
)

V2_SCHEMA = LabelSchema(
    schema_id=SCHEMA_V2,
    schema_version="2.0.0",
    labels=V2_LABELS,
    display_zh=V2_LABEL_ZH,
    description="New 6-label schema; medical+wellness merged; weather/tech retired.",
)


@dataclass(frozen=True)
class MergeGroup:
    """A many-to-one label merge that exists in v2."""

    group_id: str
    new_label: str
    legacy_labels: tuple[str, ...]
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "group_id": self.group_id,
            "source_label": self.new_label,
            "legacy_members": list(self.legacy_labels),
            "splittable": False,
            "note": self.note,
        }


@dataclass(frozen=True)
class MigrationMap:
    """Bidirectional, loss-aware mapping between two label schemas.

    Only *aggregation* is ever performed across a merge (several old labels →
    one new label, probabilities summed).  The inverse expansion does not
    exist because the merged model has no information about the split.
    """

    from_schema: str
    to_schema: str
    one_to_one: Mapping[str, str]  # legacy label -> new label (shared semantics)
    merges: tuple[MergeGroup, ...]
    retired_legacy: tuple[str, ...]  # legacy labels with no successor in `to_schema`
    created_new: tuple[str, ...] = ()  # new labels with no legacy predecessor

    # -- construction helpers -------------------------------------------------

    @classmethod
    def v1_v2(cls) -> "MigrationMap":
        return cls(
            from_schema=SCHEMA_V1,
            to_schema=SCHEMA_V2,
            one_to_one={
                "news": "news",
                "sports": "sports",
                "finance": "finance",
                "education": "education",
                "entertainment": "entertainment",
            },
            merges=(
                MergeGroup(
                    group_id="medical_health",
                    new_label="medical_health",
                    legacy_labels=("medical", "wellness"),
                    note="v2 merges the medical and wellness classes into one output.",
                ),
            ),
            retired_legacy=("weather", "tech"),
            created_new=(),
        )

    def validate_against(self, old_schema: LabelSchema, new_schema: LabelSchema) -> None:
        old_labels = set(old_schema.labels)
        new_labels = set(new_schema.labels)
        mapped_old = set(self.one_to_one)
        merge_children = {m for g in self.merges for m in g.legacy_labels}
        if mapped_old | merge_children | set(self.retired_legacy) != old_labels:
            missing = old_labels - (mapped_old | merge_children | set(self.retired_legacy))
            extra = (mapped_old | merge_children | set(self.retired_legacy)) - old_labels
            raise LabelContractError(
                f"{self.from_schema}->{self.to_schema} does not partition old labels; "
                f"missing={sorted(missing)} extra={sorted(extra)}"
            )
        mapped_new = set(self.one_to_one.values()) | {g.new_label for g in self.merges} | set(self.created_new)
        if mapped_new != new_labels:
            raise LabelContractError(
                f"{self.from_schema}->{self.to_schema} does not cover new labels; "
                f"missing={sorted(new_labels - mapped_new)} extra={sorted(mapped_new - new_labels)}"
            )
        for g in self.merges:
            if g.new_label not in new_labels:
                raise LabelContractError(f"merge target {g.new_label!r} not in {self.to_schema}")
            for child in g.legacy_labels:
                if child not in old_labels:
                    raise LabelContractError(f"merge child {child!r} not in {self.from_schema}")

    # -- lookups --------------------------------------------------------------

    @property
    def merge_by_legacy_child(self) -> dict[str, MergeGroup]:
        return {child: g for g in self.merges for child in g.legacy_labels}

    @property
    def merge_by_new_label(self) -> dict[str, MergeGroup]:
        return {g.new_label: g for g in self.merges}

    def inverse_one_to_one(self) -> dict[str, str]:
        return {new: old for old, new in self.one_to_one.items()}

    # ------------------------------------------------------------------
    # Projection direction: NEW (v2) native output -> FROZEN LEGACY order
    # ------------------------------------------------------------------

    def project_to_legacy(
        self,
        probs: Mapping[str, float],
        *,
        returned: Optional[Sequence[str]] = None,
    ) -> "LegacyView":
        """Project a new-schema sparse/full output onto the frozen v1 order.

        ``probs`` maps *returned* new labels to their probabilities.  Labels
        absent from ``probs`` are treated as **not returned** (``None``),
        never zero.  Merge children always stay ``None``; the aggregate lives
        in ``groups``.
        """
        inv_direct = self.inverse_one_to_one()
        returned_set = set(returned) if returned is not None else set(probs)

        slots: list[LegacySlot] = []
        probabilities: list[Optional[float]] = []
        warnings: list[str] = []
        group_views: dict[str, dict] = {}
        resolved_mass = 0.0

        for index, legacy_label in enumerate(V1_LABELS):
            group = self.merge_by_legacy_child.get(legacy_label)
            if group is not None:
                slots.append(
                    LegacySlot(
                        index=index,
                        label=legacy_label,
                        prob=None,
                        status=SLOT_MERGED_CHILD,
                        group_id=group.group_id,
                    )
                )
                probabilities.append(None)
                continue

            if legacy_label in self.retired_legacy:
                slots.append(
                    LegacySlot(
                        index=index,
                        label=legacy_label,
                        prob=None,
                        status=SLOT_RETIRED,
                        group_id=None,
                    )
                )
                probabilities.append(None)
                continue

            new_label = self.one_to_one.get(legacy_label)
            if new_label is None:  # pragma: no cover - validated partition
                raise LabelContractError(f"legacy label {legacy_label!r} has no mapping")
            if new_label in probs and new_label in returned_set:
                p = float(probs[new_label])
                slots.append(LegacySlot(index, legacy_label, p, SLOT_DIRECT, None))
                probabilities.append(p)
                resolved_mass += p
            else:
                slots.append(
                    LegacySlot(index, legacy_label, None, SLOT_MISSING, None)
                )
                probabilities.append(None)
                warnings.append(
                    f"label {legacy_label!r} (via {new_label!r}) was not returned by "
                    f"{self.to_schema}; emitted null, not 0.0"
                )

        for group in self.merges:
            if group.new_label in probs and group.new_label in returned_set:
                gp = float(probs[group.new_label])
                group_views[group.group_id] = {
                    **group.to_dict(),
                    "prob": gp,
                    "returned": True,
                }
                resolved_mass += gp
                warnings.append(
                    f"merged group {group.group_id!r} carries aggregate probability {gp:.6f} "
                    f"over {list(group.legacy_labels)}; it must NOT be split into those labels."
                )
            else:
                group_views[group.group_id] = {
                    **group.to_dict(),
                    "prob": None,
                    "returned": False,
                }
                warnings.append(
                    f"merged group {group.group_id!r} was not returned; group probability "
                    f"is unknown (null), not 0.0"
                )

        retired_present = [l for l in self.retired_legacy if l in probs]
        if retired_present:  # pragma: no cover - v2 schema never emits retired ids
            warnings.append(
                f"unexpected retired labels in {self.to_schema} output: {retired_present}"
            )

        if any(s.status == SLOT_RETIRED for s in slots):
            warnings.append(
                f"retired legacy labels {list(self.retired_legacy)} have no counterpart in "
                f"{self.to_schema}; their positions are null (model version does not emit them)."
            )

        return LegacyView(
            contract=LEGACY_CONTRACT,
            contract_schema=SCHEMA_V1,
            source_schema=self.to_schema,
            label_order=list(V1_LABELS),
            probabilities=probabilities,
            slots=slots,
            groups=group_views,
            warnings=warnings,
            resolved_mass=round(resolved_mass, 12),
            returned_labels=list(returned_set),
        )

    # ------------------------------------------------------------------
    # Projection direction: LEGACY (v1) output -> NEW (v2) contract
    # ------------------------------------------------------------------

    def project_legacy_to_new(
        self,
        probs: Mapping[str, float],
        *,
        returned: Optional[Sequence[str]] = None,
    ) -> "NewProjection":
        """Aggregate a full/partial v1 output onto the v2 contract.

        The merge direction is well-defined (sum the children).  Retired
        labels are preserved in ``retired_sidecar`` rather than dropped.
        If a merge member was not returned, the group probability is ``None``
        (partial aggregation would be misleading).
        """
        returned_set = set(returned) if returned is not None else set(probs)
        out_probs: dict[str, Optional[float]] = {}
        statuses: dict[str, str] = {}
        sidecar_retired: list[dict] = []
        warnings: list[str] = []
        mapped_mass = 0.0

        for new_label in V2_LABELS:
            group = self.merge_by_new_label.get(new_label)
            if group is not None:
                member_vals = []
                missing = []
                for child in group.legacy_labels:
                    if child in probs and child in returned_set:
                        member_vals.append(float(probs[child]))
                    else:
                        missing.append(child)
                if missing:
                    out_probs[new_label] = None
                    statuses[new_label] = "partial_merge"
                    warnings.append(
                        f"merge group {new_label!r} missing members {missing}; "
                        f"group probability emitted as null rather than partial sum"
                    )
                else:
                    agg = sum(member_vals)
                    out_probs[new_label] = agg
                    statuses[new_label] = "merged_aggregate"
                    mapped_mass += agg
                continue

            old_label = self._old_for_new(new_label)
            if old_label is None:  # created_new case
                out_probs[new_label] = None
                statuses[new_label] = "created"
                continue
            if old_label in probs and old_label in returned_set:
                p = float(probs[old_label])
                out_probs[new_label] = p
                statuses[new_label] = "direct"
                mapped_mass += p
            else:
                out_probs[new_label] = None
                statuses[new_label] = "missing"
                warnings.append(f"legacy label {old_label!r} not returned; null not 0")

        unmapped_mass = 0.0
        for retired in self.retired_legacy:
            if retired in probs and retired in returned_set:
                p = float(probs[retired])
                unmapped_mass += p
                sidecar_retired.append(
                    {"label": retired, "prob": p, "status": "retired_in_v2"}
                )
            else:
                sidecar_retired.append(
                    {"label": retired, "prob": None, "status": "not_returned"}
                )

        return NewProjection(
            contract=NATIVE_CONTRACT,
            contract_schema=SCHEMA_V2,
            source_schema=self.from_schema,
            label_order=list(V2_LABELS),
            probabilities=[out_probs[label] for label in V2_LABELS],
            scores={k: v for k, v in out_probs.items() if v is not None},
            statuses=statuses,
            retired_sidecar=sidecar_retired,
            warnings=warnings,
            mapped_mass=round(mapped_mass, 12),
            unmapped_retired_mass=round(unmapped_mass, 12),
            returned_labels=list(returned_set),
        )

    def _old_for_new(self, new_label: str) -> Optional[str]:
        for old, new in self.one_to_one.items():
            if new == new_label:
                return old
        return None

    def split_merge(self, group_id: str, **_kwargs: Any) -> None:
        """Explicitly refuse to split a merged group back into legacy labels.

        There is no information in the merged model output about the
        child-level split, so any such split would be fabricated.  Callers
        must use the group aggregate (``groups[group_id].prob``).
        """
        raise UnsplitableGroupError(
            f"merge group {group_id!r} is a single model output; its probability "
            f"cannot be split into legacy children without fabricating data. "
            f"Consume the group aggregate instead (splittable=false)."
        )


SLOT_DIRECT = "direct"
SLOT_MERGED_CHILD = "merged_child"
SLOT_RETIRED = "retired"
SLOT_MISSING = "missing"


@dataclass(frozen=True)
class LegacySlot:
    index: int
    label: str
    prob: Optional[float]
    status: str
    group_id: Optional[str]


@dataclass
class LegacyView:
    """The honest legacy-order projection of a (possibly newer) model output."""

    contract: str
    contract_schema: str
    source_schema: str
    label_order: list[str]
    probabilities: list[Optional[float]]
    slots: list[LegacySlot]
    groups: dict[str, dict]
    warnings: list[str]
    resolved_mass: float
    returned_labels: list[str]

    def prob_of(self, label: str) -> Optional[float]:
        try:
            return self.probabilities[self.label_order.index(label)]
        except ValueError:
            return None

    def top_atom(self) -> Optional[dict]:
        """Best *resolvable atom*: a direct legacy label or an un-split group.

        A merged group is returned as a group atom (its children are not
        individually rankable).  Never invents a split winner.
        """
        best: Optional[dict] = None
        for slot in self.slots:
            if slot.status == SLOT_DIRECT and slot.prob is not None:
                cand = {"kind": "label", "id": slot.label, "prob": slot.prob}
                if best is None or cand["prob"] > best["prob"]:
                    best = cand
        for gid, g in self.groups.items():
            if g.get("prob") is not None:
                cand = {"kind": "group", "id": gid, "prob": g["prob"]}
                if best is None or cand["prob"] > best["prob"]:
                    best = cand
        return best

    def to_result_dict(self) -> dict:
        atom = self.top_atom()
        return {
            "contract": self.contract,
            "schema_version": self.contract_schema,
            "source_schema_version": self.source_schema,
            "label_order": list(self.label_order),
            "probabilities": list(self.probabilities),
            "label_status": [
                {
                    "index": s.index,
                    "label": s.label,
                    "status": s.status,
                    "group_id": s.group_id,
                    "probability": s.prob,
                }
                for s in self.slots
            ],
            "groups": self.groups,
            "warnings": self.warnings,
            "resolved_mass": self.resolved_mass,
            "returned_labels": self.returned_labels,
            "top_atom": atom,
            # Convenience for positional readers: only set when the best
            # resolvable atom is a single legacy label; when a merged group is
            # the top atom there is no valid single legacy-label winner.
            "top_label": atom["id"] if atom and atom["kind"] == "label" else None,
        }


@dataclass
class NewProjection:
    contract: str
    contract_schema: str
    source_schema: str
    label_order: list[str]
    probabilities: list[Optional[float]]
    scores: dict[str, float]
    statuses: dict[str, str]
    retired_sidecar: list[dict]
    warnings: list[str]
    mapped_mass: float
    unmapped_retired_mass: float
    returned_labels: list[str]

    def to_result_dict(self) -> dict:
        return {
            "contract": self.contract,
            "schema_version": self.contract_schema,
            "source_schema_version": self.source_schema,
            "label_order": list(self.label_order),
            "probabilities": list(self.probabilities),
            "scores": dict(self.scores),
            "label_status": [
                {"label": label, "status": self.statuses.get(label, "unknown")}
                for label in self.label_order
            ],
            "retired_sidecar": self.retired_sidecar,
            "warnings": self.warnings,
            "mapped_mass": self.mapped_mass,
            "unmapped_retired_mass": self.unmapped_retired_mass,
            "returned_labels": self.returned_labels,
            "top_label": max(self.scores, key=self.scores.get) if self.scores else None,
        }


#: The validated singleton migration map.
MIGRATION_V1_V2 = MigrationMap.v1_v2()
MIGRATION_V1_V2.validate_against(V1_SCHEMA, V2_SCHEMA)


# ---------------------------------------------------------------------------
# Cross-version statistics caliber (group ontology)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CaliberGroup:
    group_id: str
    members: tuple[tuple[str, str], ...]  # (schema_id, label) pairs
    note: str = ""


def build_group_caliber(migration: MigrationMap = MIGRATION_V1_V2) -> dict[str, CaliberGroup]:
    """Build the reconciliation ontology shared by both schema versions.

    Every native label of every deployed schema belongs to exactly one
    caliber group.  The merged pair and the v2 merge target share
    ``g:medical_health``; retired v1-only labels get their own group that is
    only observable under ``labels.v1``.
    """
    groups: dict[str, list[tuple[str, str]]] = {}
    notes: dict[str, str] = {}

    for old, new in migration.one_to_one.items():
        gid = f"g:{old}"
        groups.setdefault(gid, []).append((SCHEMA_V1, old))
        groups[gid].append((SCHEMA_V2, new))
        notes[gid] = "1:1 shared label"

    for g in migration.merges:
        gid = f"g:{g.group_id}"
        for child in g.legacy_labels:
            groups.setdefault(gid, []).append((SCHEMA_V1, child))
        groups[gid].append((SCHEMA_V2, g.new_label))
        notes[gid] = "merged across versions — aggregate at group caliber"

    for retired in migration.retired_legacy:
        gid = f"g:{retired}"
        groups.setdefault(gid, []).append((SCHEMA_V1, retired))
        notes[gid] = "v1-only retired label; no v2 counterpart"

    return {
        gid: CaliberGroup(group_id=gid, members=tuple(members), note=notes[gid])
        for gid, members in groups.items()
    }


GROUP_CALIBER = build_group_caliber()


def group_probabilities(
    schema_id: str,
    probs: Mapping[str, float],
    caliber: Mapping[str, CaliberGroup] = GROUP_CALIBER,
) -> dict[str, Optional[float]]:
    """Aggregate a *native* model output onto group caliber.

    Merge members are summed (legitimate aggregation of real model outputs).
    A group with no returned member is ``None`` — never zero.
    """
    out: dict[str, Optional[float]] = {}
    for gid, group in caliber.items():
        member_labels = [label for sch, label in group.members if sch == schema_id]
        vals = [float(probs[label]) for label in member_labels if label in probs]
        if not vals:
            out[gid] = None
        elif len(vals) < len(member_labels):
            # Sparse output covering only some members: do not pretend.
            out[gid] = None
        else:
            out[gid] = sum(vals)
    return out


def group_winner(
    schema_id: str,
    probs: Mapping[str, float],
    caliber: Mapping[str, CaliberGroup] = GROUP_CALIBER,
) -> Optional[str]:
    gp = group_probabilities(schema_id, probs, caliber)
    present = {g: p for g, p in gp.items() if p is not None}
    if not present:
        return None
    return max(present, key=lambda g: present[g])
