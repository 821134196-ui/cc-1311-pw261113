"""Version bundle registry — the binding point between routing and conversion.

A :class:`VersionBundle` is the *only* thing a request touches after routing.
It ties together, for one deployed version:

* the local model (native outputs in the model's own label order);
* the frozen :class:`~publisher.labels.LabelSchema` of that version;
* the migration map used to render the legacy positional contract;
* the converter id used in response/metrics provenance.

The router returns a version id; the publisher resolves the *bundle* and all
conversion happens inside it.  There is no global "latest mapping" a request
could accidentally use with the wrong model version.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .labels import (
    LEGACY_CONTRACT,
    MIGRATION_V1_V2,
    NATIVE_CONTRACT,
    SLOT_DIRECT,
    V1_SCHEMA,
    V2_SCHEMA,
    LabelSchema,
    LegacySlot,
    LegacyView,
    MigrationMap,
)
from .models import LocalKeywordModel, Model, ModelOutput


@dataclass
class VersionBundle:
    version_id: str  # routing key, e.g. "v1" / "v2"
    model: Model
    schema: LabelSchema
    migration: Optional[MigrationMap]
    converter_id: str
    deployed: bool = True

    @property
    def model_version_id(self) -> str:
        return self.model.version_id

    def render(self, output: ModelOutput, wire_contract: str) -> dict:
        """Render a native model output into the requested wire contract.

        ``native`` returns the bundle's own schema order.
        ``legacy-v1-order`` projects through the migration bound to *this*
        bundle (only the v2 bundle needs the non-identity projection; the v1
        bundle's legacy contract is its native order).
        """
        if wire_contract == NATIVE_CONTRACT:
            return self._render_native(output)
        if wire_contract == LEGACY_CONTRACT:
            return self._render_legacy(output)
        raise ValueError(f"unknown wire contract {wire_contract!r}")

    def _render_native(self, output: ModelOutput) -> dict:
        probs = output.probs
        ordered = [probs.get(label) for label in self.schema.labels]
        # A native schema must not silently contain None for a full-softmax
        # local model; for sparse models keep nulls honest.
        top = max(
            ((label, probs[label]) for label in self.schema.labels if label in probs),
            key=lambda kv: kv[1],
            default=(None, None),
        )
        return {
            "contract": NATIVE_CONTRACT,
            "schema_version": self.schema.schema_id,
            "label_order": list(self.schema.labels),
            "probabilities": ordered,
            "scores": {k: probs[k] for k in self.schema.labels if k in probs},
            "label_status": [
                {"label": label, "status": "returned" if label in probs else "not_returned"}
                for label in self.schema.labels
            ],
            "warnings": []
            if all(label in probs for label in self.schema.labels)
            else ["some native labels were not returned; represented as null"],
            "returned_labels": [label for label in self.schema.labels if label in probs],
            "top_label": top[0],
        }

    def _render_legacy(self, output: ModelOutput) -> dict:
        if self.schema.schema_id == V1_SCHEMA.schema_id:
            # v1 native order IS the frozen legacy positional contract.
            slots = [
                LegacySlot(i, label, output.probs.get(label), SLOT_DIRECT, None)
                for i, label in enumerate(V1_SCHEMA.labels)
            ]
            legacy = LegacyView(
                contract=LEGACY_CONTRACT,
                contract_schema=V1_SCHEMA.schema_id,
                source_schema=V1_SCHEMA.schema_id,
                label_order=list(V1_SCHEMA.labels),
                probabilities=[output.probs.get(label) for label in V1_SCHEMA.labels],
                slots=slots,
                groups={},
                warnings=[],
                resolved_mass=round(sum(output.probs.get(l, 0.0) for l in V1_SCHEMA.labels), 12),
                returned_labels=list(output.returned),
            )
            return legacy.to_result_dict()

        if self.schema.schema_id == V2_SCHEMA.schema_id:
            # The v2 bundle owns the v1<->v2 map; the projection is bound here.
            view = (self.migration or MIGRATION_V1_V2).project_to_legacy(
                output.probs, returned=output.returned
            )
            return view.to_result_dict()

        raise ValueError(f"no legacy projection for schema {self.schema.schema_id!r}")

    def describe(self) -> dict:
        if self.migration is not None:
            migration_info = {
                "kind": "v1->v2",
                "from": self.migration.from_schema,
                "to": self.migration.to_schema,
                "one_to_one": dict(self.migration.one_to_one),
                "merges": [g.to_dict() for g in self.migration.merges],
                "retired_legacy": list(self.migration.retired_legacy),
            }
        else:
            # The v1 bundle's legacy contract is its native order: identity.
            migration_info = {
                "kind": "identity",
                "from": self.schema.schema_id,
                "to": self.schema.schema_id,
                "one_to_one": {label: label for label in self.schema.labels},
                "merges": [],
                "retired_legacy": [],
            }
        return {
            "version_id": self.version_id,
            "model": {
                "model_id": self.model.model_id,
                "version_id": self.model.version_id,
                "schema_id": self.model.schema_id,
                "labels": list(self.model.labels),
            },
            "schema": self.schema.to_dict(),
            "converter_id": self.converter_id,
            "migration": migration_info,
            "deployed": self.deployed,
        }


class Registry:
    """Immutable-ish lookup of version id -> bound bundle."""

    def __init__(self, bundles: list[VersionBundle]):
        self._bundles = {b.version_id: b for b in bundles}
        if len(self._bundles) != len(bundles):
            raise ValueError("duplicate version ids in registry")

    def get(self, version_id: str) -> VersionBundle:
        if version_id not in self._bundles:
            raise KeyError(f"unknown model version {version_id!r}; known={sorted(self._bundles)}")
        return self._bundles[version_id]

    def __contains__(self, version_id: object) -> bool:
        return version_id in self._bundles

    def versions(self) -> list[str]:
        return sorted(self._bundles)

    def bundles(self) -> list[VersionBundle]:
        return [self._bundles[v] for v in self.versions()]

    def describe(self) -> list[dict]:
        return [b.describe() for b in self.bundles()]


def default_registry(models_dir: str | Path | None = None) -> Registry:
    """Build the local dual-version registry.

    Loads weight artifacts from ``<repo>/models/<v>/weights.json`` when
    available; otherwise builds the equivalent in-memory models from the
    lexicon factory (keeps tests/hermetic runs working before artifacts are
    generated).
    """
    from .model_factory import build_v1_weights, build_v2_weights

    repo_root = Path(__file__).resolve().parent.parent
    base = Path(models_dir) if models_dir else repo_root / "models"

    bundles: list[VersionBundle] = []
    for version_id, schema, artifact_name in (
        ("v1", V1_SCHEMA, "v1/weights.json"),
        ("v2", V2_SCHEMA, "v2/weights.json"),
    ):
        artifact = base / artifact_name
        if artifact.exists():
            model = LocalKeywordModel.from_artifact(artifact)
        else:
            weights = build_v1_weights() if version_id == "v1" else build_v2_weights()
            labels = V1_LABELS if version_id == "v1" else V2_LABELS
            model = LocalKeywordModel(
                model_id=f"local-topic-cls-{version_id}",
                version_id=version_id,
                model_version="1.0.0" if version_id == "v1" else "2.0.0",
                schema_id=schema.schema_id,
                labels=labels,
                weights=weights,
                temperature=2.5,
                weight_scale=0.5,
            )
        migration = MIGRATION_V1_V2 if version_id == "v2" else None
        converter_id = (
            "identity:labels.v1"
            if version_id == "v1"
            else "migration:labels.v1->labels.v2/project_legacy_v1"
        )
        bundles.append(
            VersionBundle(
                version_id=version_id,
                model=model,
                schema=schema,
                migration=migration,
                converter_id=converter_id,
            )
        )
    return Registry(bundles)
