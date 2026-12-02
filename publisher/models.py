"""Local, deterministic dual-version models.

These are **stand-in models** for the two deployed classifier versions.  They
are intentionally dependency-free (pure Python stdlib) so the whole publisher
runs offline in a bare environment, but they implement the same narrow
interface a real serving model would:

* ``version_id`` / ``schema_id`` identify the model and its label contract;
* :meth:`Model.predict` returns a :class:`ModelOutput` with native label
  probabilities over the model's own ordered schema.

The weight tables are real artifacts under ``models/<version>/weights.json``
(see :mod:`publisher.model_factory` and ``scripts/build_model_artifacts.py``).
Swap :class:`LocalKeywordModel` for an HTTP/gRPC/ONNX client behind the same
interface without touching routing or conversion.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol, runtime_checkable

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class ModelOutput:
    """Native model output.

    ``probs`` is keyed by the model's own schema labels and normally covers
    every label.  The conversion layer must nevertheless treat a missing key
    as *not returned* (unknown), never as zero.
    """

    model_id: str
    version_id: str
    schema_id: str
    labels: tuple[str, ...]
    scores: dict[str, float]
    probs: dict[str, float]
    returned: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "version_id": self.version_id,
            "schema_id": self.schema_id,
            "label_order": list(self.labels),
            "scores": dict(self.scores),
            "probabilities": dict(self.probs),
            "returned_labels": list(self.returned),
        }


@runtime_checkable
class Model(Protocol):
    model_id: str
    version_id: str
    schema_id: str
    labels: tuple[str, ...]

    def predict(self, text: str) -> ModelOutput: ...


def softmax(scores: Mapping[str, float], temperature: float = 1.0) -> dict[str, float]:
    """Stable softmax over label scores; returns probabilities summing to 1."""
    if temperature <= 0:
        raise ValueError("temperature must be positive")
    scaled = {k: v / temperature for k, v in scores.items()}
    peak = max(scaled.values())
    exps = {k: math.exp(v - peak) for k, v in scaled.items()}
    total = sum(exps.values())
    return {k: v / total for k, v in exps.items()}


def _keyword_occurrences(normalized_text: str, tokens: list[str], keyword: str) -> int:
    """Count how many times ``keyword`` occurs in the normalized text.

    * CJK keywords are matched as substrings (Chinese has no whitespace).
    * Single ASCII words match whole tokens (so ``ai`` does not match ``said``).
    * ASCII phrases (e.g. ``box office``) match as substrings.
    """
    kw = keyword.lower()
    if re.search(r"[一-鿿]", kw):
        return normalized_text.count(kw)
    if " " in kw:
        return normalized_text.count(kw)
    return sum(1 for tok in tokens if tok == kw)


@dataclass
class LocalKeywordModel:
    """A deterministic bag-of-keywords linear classifier with softmax."""

    model_id: str
    version_id: str
    model_version: str
    schema_id: str
    labels: tuple[str, ...]
    weights: dict[str, dict[str, float]]  # label -> keyword -> weight
    temperature: float = 2.5
    weight_scale: float = 0.5
    bias: dict[str, float] = field(default_factory=dict)
    artifact_path: str | None = None

    @classmethod
    def from_artifact(cls, path: str | Path) -> "LocalKeywordModel":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        labels = tuple(data["labels"])
        weights = {label: {kw: float(w) for kw, w in kws.items()} for label, kws in data["weights"].items()}
        # Keep only weights for labels this schema actually emits.
        weights = {label: weights.get(label, {}) for label in labels}
        return cls(
            model_id=data["model_id"],
            version_id=data["version_id"],
            model_version=data.get("model_version", data["version_id"]),
            schema_id=data["schema_id"],
            labels=labels,
            weights=weights,
            temperature=float(data.get("temperature", 2.5)),
            weight_scale=float(data.get("weight_scale", 0.5)),
            bias={k: float(v) for k, v in data.get("bias", {}).items()},
            artifact_path=str(path),
        )

    def score(self, text: str) -> dict[str, float]:
        normalized = text.lower()
        tokens = _TOKEN_RE.findall(normalized)
        scores: dict[str, float] = {}
        for label in self.labels:
            total = float(self.bias.get(label, 0.0))
            for keyword, weight in self.weights.get(label, {}).items():
                hits = _keyword_occurrences(normalized, tokens, keyword)
                if hits:
                    total += hits * weight * self.weight_scale
            scores[label] = total
        return scores

    def predict(self, text: str) -> ModelOutput:
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        scores = self.score(text)
        probs = softmax(scores, temperature=self.temperature)
        return ModelOutput(
            model_id=self.model_id,
            version_id=self.version_id,
            schema_id=self.schema_id,
            labels=self.labels,
            scores=scores,
            probs=probs,
            returned=self.labels,  # full softmax: every native label returned
        )

    def artifact_metadata(self) -> dict:
        return {
            "model_id": self.model_id,
            "version_id": self.version_id,
            "model_version": self.model_version,
            "schema_id": self.schema_id,
            "labels": list(self.labels),
            "temperature": self.temperature,
            "artifact_path": self.artifact_path,
            "keyword_counts": {label: len(kws) for label, kws in self.weights.items()},
        }
