"""The inference publisher core.

``Publisher`` is the framework-agnostic serving core used by the HTTP server,
the CLI demos, the strategy comparison lab and the rollback drill.  It is
deliberately small:

    request -> router (version + wire contract)
            -> VersionBundle (bound model + schema + converter)
            -> model.predict (native output)
            -> bundle.render (honest view for the wire contract)
            -> response + caliber-safe metrics event

There is exactly one conversion path per resolved version bundle, so the
version used for routing and the version used for label conversion are
always the same.
"""

from __future__ import annotations

import json
import time
import uuid
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .metrics import MetricsStore
from .registry import Registry, default_registry
from .routing import (
    RoutingConfig,
    ConfigStore,
    PredictRequest,
    build_router,
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"


@dataclass
class PredictResponse:
    request_id: str
    routing: dict[str, Any]
    result: dict[str, Any]
    timing_ms: float
    served_at: str = field(default_factory=_now_iso)
    ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "ok": self.ok,
            "served_at": self.served_at,
            "timing_ms": round(self.timing_ms, 4),
            "routing": self.routing,
            "result": self.result,
        }


class Publisher:
    def __init__(
        self,
        registry: Optional[Registry] = None,
        config: Optional[RoutingConfig] = None,
        metrics: Optional[MetricsStore] = None,
        events_log: Optional[str | Path] = None,
    ) -> None:
        self.registry = registry or default_registry()
        if config is None:
            config = RoutingConfig(
                config_version="cfg-default-v1",
                strategy="tenant_pin",
                default_version="v1",
                enabled_versions=("v1", "v2"),
                tenant_pins={},
                note="Default publisher config: all tenants default to v1.",
            )
        self.config_store = ConfigStore(config, self.registry)
        self.metrics = metrics or MetricsStore()
        self.events_log = Path(events_log) if events_log else None
        self._log_lock = threading.Lock()
        self._routers = {
            "tenant_pin": build_router("tenant_pin"),
            "capability": build_router("capability"),
        }

    # -- configuration / rollback -------------------------------------------

    @property
    def config(self) -> RoutingConfig:
        return self.config_store.current

    def apply_config(self, config: RoutingConfig | dict, note: str = "") -> RoutingConfig:
        if isinstance(config, dict):
            config = RoutingConfig.from_dict(config)
        applied = self.config_store.apply(config, note=note)
        return applied

    def rollback(self, to_index: Optional[int] = None, reason: str = "") -> RoutingConfig:
        return self.config_store.rollback(to_index=to_index, reason=reason)

    def config_history(self) -> dict:
        return self.config_store.history_dict()

    # -- serving --------------------------------------------------------------

    def predict(self, request: PredictRequest | dict) -> PredictResponse:
        if isinstance(request, dict):
            request = PredictRequest.from_dict(request)

        started = time.perf_counter()
        config = self.config_store.current
        router = self._routers[config.strategy]
        decision = router.route(request, config, self.registry)

        # The bundle is the single binding of model version <-> label schema
        # <-> converter.  Everything below renders through it.
        bundle = self.registry.get(decision.version_id)
        output = bundle.model.predict(request.text)
        result = bundle.render(output, decision.wire_contract)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        route = decision.to_dict()
        route.update(
            {
                "model_id": bundle.model.model_id,
                "schema_version": bundle.schema.schema_id,
                "converter_id": bundle.converter_id,
            }
        )

        response = PredictResponse(
            request_id=request.request_id or f"req-{uuid.uuid4().hex[:12]}",
            routing=route,
            result=result,
            timing_ms=elapsed_ms,
        )

        event = self._build_event(request, response, output.probs, output.schema_id)
        self.metrics.add(event)
        self._append_event_log(event)
        return response

    def predict_dict(self, payload: dict) -> dict:
        return self.predict(PredictRequest.from_dict(payload)).to_dict()

    def predict_batch(self, requests: list[PredictRequest | dict]) -> list[PredictResponse]:
        return [self.predict(r) for r in requests]

    def flush_events(self, path: Optional[str | Path] = None) -> Path:
        target = Path(path) if path else self.events_log
        if target is None:
            raise ValueError("no events log path configured")
        return self.metrics.write_jsonl(target)

    def _append_event_log(self, event: dict[str, Any]) -> None:
        """Append one event as JSONL immediately (durable across SIGTERM)."""
        if self.events_log is None:
            return
        line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
        with self._log_lock:
            self.events_log.parent.mkdir(parents=True, exist_ok=True)
            with self.events_log.open("a", encoding="utf-8") as fh:
                fh.write(line)

    # -- introspection --------------------------------------------------------

    def health(self) -> dict:
        cfg = self.config
        return {
            "status": "ok",
            "service": "inference-publisher",
            "config_version": cfg.config_version,
            "strategy": cfg.strategy,
            "current_index": self.config_store.current_index,
            "enabled_versions": list(cfg.enabled_versions),
            "versions": self.registry.versions(),
            "events": len(self.metrics),
            "rollbacks": len(self.config_store.rollbacks),
        }

    def versions(self) -> list[dict]:
        return self.registry.describe()

    # -- internals ------------------------------------------------------------

    @staticmethod
    def _build_event(request: PredictRequest, response: PredictResponse,
                    native_probs: dict[str, float], native_schema_id: str) -> dict[str, Any]:
        result = response.result
        view = {
            key: result[key]
            for key in (
                "contract",
                "schema_version",
                "source_schema_version",
                "label_order",
                "probabilities",
                "label_status",
                "groups",
            )
            if key in result
        }
        return {
            "event_id": f"evt-{uuid.uuid4().hex[:16]}",
            "ts": response.served_at,
            "phase": request.phase,
            "request_id": response.request_id,
            "tenant_id": request.tenant_id,
            "caller_id": request.caller_id,
            "capabilities": list(request.capabilities),
            "text": request.text,
            "strategy": response.routing["strategy"],
            "route": response.routing,
            "native": {
                "schema_id": native_schema_id,
                "label_order": _schema_order(native_schema_id),
                "probs": dict(native_probs),
            },
            "view": view,
            "timing_ms": response.timing_ms,
        }


def _schema_order(schema_id: str) -> list[str]:
    from .labels import V1_LABELS, V2_LABELS, SCHEMA_V1

    return list(V1_LABELS if schema_id == SCHEMA_V1 else V2_LABELS)
