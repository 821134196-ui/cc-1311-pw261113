"""Deployment routing: versioned config, config history/rollback, two strategies.

The router decides **which bound version bundle** serves a request and which
**wire contract** to render.  It never touches label mappings itself — the
bundle resolved from the registry does conversion (see :mod:`publisher.registry`).
That is the structural binding of label conversion and deployment routing to
the same version.

Two strategies are implemented for the comparison:

* :class:`TenantPinRouter` — 逐租户锁版本.  A tenant's pinned version is the
  single routing key; caller capabilities only choose the output view.
* :class:`CapabilityRouter` — 按调用方能力切换.  The caller's declared schema
  capabilities select the version whose native contract matches (with ordered
  rules and an enabled-version fallback used by rollback).
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from .labels import LEGACY_CONTRACT, NATIVE_CONTRACT
from .registry import Registry

CAP_LEGACY_ORDER = "schema:labels.v1-order"
CAP_V2_NATIVE = "schema:labels.v2"
CAP_GROUP_SIDECAR = "view:group-sidecar"

STRATEGY_PIN = "tenant_pin"
STRATEGY_CAPABILITY = "capability"
KNOWN_STRATEGIES = (STRATEGY_PIN, STRATEGY_CAPABILITY)

VALID_CONTRACTS = (NATIVE_CONTRACT, LEGACY_CONTRACT)


class ConfigError(ValueError):
    pass


@dataclass
class PredictRequest:
    text: str
    tenant_id: str = "default-tenant"
    caller_id: str = "default-caller"
    capabilities: tuple[str, ...] = ()
    contract: Optional[str] = None  # explicit wire-contract override
    request_id: Optional[str] = None
    phase: Optional[str] = None  # harness/drill tagging (e.g. mixed/post_rollback)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("request.text must be a non-empty string")
        if isinstance(self.capabilities, str):
            self.capabilities = (self.capabilities,)
        self.capabilities = tuple(self.capabilities)
        if self.contract is not None and self.contract not in VALID_CONTRACTS:
            raise ValueError(
                f"contract must be one of {VALID_CONTRACTS}, got {self.contract!r}"
            )
        if not self.request_id:
            self.request_id = f"req-{uuid.uuid4().hex[:12]}"

    @classmethod
    def from_dict(cls, data: dict) -> "PredictRequest":
        caps = data.get("capabilities", ())
        if isinstance(caps, str):
            caps = [caps]
        return cls(
            text=data["text"],
            tenant_id=data.get("tenant_id", "default-tenant"),
            caller_id=data.get("caller_id", "default-caller"),
            capabilities=tuple(caps or ()),
            contract=data.get("contract"),
            request_id=data.get("request_id"),
            phase=data.get("phase"),
        )


@dataclass(frozen=True)
class CapabilityRule:
    name: str
    version: str
    wire: str = NATIVE_CONTRACT
    any_capabilities: tuple[str, ...] = ()
    all_capabilities: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, d: dict) -> "CapabilityRule":
        def tupled(key: str) -> tuple[str, ...]:
            v = d.get(key, ())
            return tuple([v] if isinstance(v, str) else (v or ()))

        wire = d.get("wire", NATIVE_CONTRACT)
        if wire not in VALID_CONTRACTS:
            raise ConfigError(f"rule {d.get('name')!r}: invalid wire {wire!r}")
        return cls(
            name=d["name"],
            version=d["version"],
            wire=wire,
            any_capabilities=tupled("any_capabilities"),
            all_capabilities=tupled("all_capabilities"),
        )

    def matches(self, caps: tuple[str, ...]) -> bool:
        caps_set = set(caps)
        if self.all_capabilities and not all(c in caps_set for c in self.all_capabilities):
            return False
        if self.any_capabilities and not any(c in caps_set for c in self.any_capabilities):
            return False
        return True

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "wire": self.wire,
            "any_capabilities": list(self.any_capabilities),
            "all_capabilities": list(self.all_capabilities),
        }


@dataclass
class RoutingConfig:
    config_version: str
    strategy: str = STRATEGY_PIN
    default_version: str = "v1"
    enabled_versions: tuple[str, ...] = ("v1", "v2")
    tenant_pins: dict[str, str] = field(default_factory=dict)
    capability_rules: tuple[CapabilityRule, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if self.strategy not in KNOWN_STRATEGIES:
            raise ConfigError(f"unknown strategy {self.strategy!r}")
        if isinstance(self.enabled_versions, list):
            self.enabled_versions = tuple(self.enabled_versions)
        if isinstance(self.capability_rules, list):
            self.capability_rules = tuple(
                r if isinstance(r, CapabilityRule) else CapabilityRule.from_dict(r)
                for r in self.capability_rules
            )

    @classmethod
    def from_dict(cls, d: dict) -> "RoutingConfig":
        return cls(
            config_version=d["config_version"],
            strategy=d.get("strategy", STRATEGY_PIN),
            default_version=d.get("default_version", "v1"),
            enabled_versions=d.get("enabled_versions", ["v1", "v2"]),
            tenant_pins=dict(d.get("tenant_pins", {})),
            capability_rules=[CapabilityRule.from_dict(r) for r in d.get("capability_rules", [])],
            note=d.get("note", ""),
        )

    def to_dict(self) -> dict:
        return {
            "config_version": self.config_version,
            "strategy": self.strategy,
            "default_version": self.default_version,
            "enabled_versions": list(self.enabled_versions),
            "tenant_pins": dict(self.tenant_pins),
            "capability_rules": [r.to_dict() for r in self.capability_rules],
            "note": self.note,
        }

    def validate(self, registry: Registry) -> None:
        versions = set(registry.versions())
        if self.default_version not in versions:
            raise ConfigError(f"default_version {self.default_version!r} not in registry {sorted(versions)}")
        if self.default_version not in self.enabled_versions:
            raise ConfigError("default_version must be enabled")
        for v in self.enabled_versions:
            if v not in versions:
                raise ConfigError(f"enabled_versions contains unknown {v!r}")
        for tenant, v in self.tenant_pins.items():
            if v not in versions:
                raise ConfigError(f"tenant_pin for {tenant!r} references unknown version {v!r}")
        for rule in self.capability_rules:
            if rule.version not in versions:
                raise ConfigError(f"capability rule {rule.name!r} references unknown version {rule.version!r}")
            if rule.wire not in VALID_CONTRACTS:
                raise ConfigError(f"capability rule {rule.name!r} has invalid wire {rule.wire!r}")


@dataclass(frozen=True)
class RouteDecision:
    strategy: str
    config_version: str
    version_id: str
    wire_contract: str
    reason: str
    fallback: bool = False

    def to_dict(self) -> dict:
        return {
            "strategy": self.strategy,
            "config_version": self.config_version,
            "model_version": self.version_id,
            "wire_contract": self.wire_contract,
            "decision_reason": self.reason,
            "fallback": self.fallback,
        }


def default_wire_for_caps(caps: tuple[str, ...]) -> str:
    """Negotiate the output view when no explicit rule/override decides."""
    if CAP_LEGACY_ORDER in caps:
        return LEGACY_CONTRACT
    if CAP_V2_NATIVE in caps:
        return NATIVE_CONTRACT
    # Unknown callers are treated as legacy-order consumers: the publisher's
    # whole purpose is safe coexistence with old positional readers.
    return LEGACY_CONTRACT


class ConfigStore:
    """Append-only config history with rollback.

    ``snapshots`` is the applied-config sequence (index 0 is the initial
    baseline).  Rollback moves the current pointer to a previous snapshot and
    records a rollback event; it never mutates history.
    """

    def __init__(self, initial: RoutingConfig, registry: Registry):
        initial.validate(registry)
        self._registry = registry
        self._lock = threading.RLock()
        self.snapshots: list[RoutingConfig] = [initial]
        self.applied_at: list[str] = [_now_iso()]
        self.notes: list[str] = [initial.note]
        self.current_index = 0
        self.rollbacks: list[dict] = []

    @property
    def current(self) -> RoutingConfig:
        with self._lock:
            return self.snapshots[self.current_index]

    def apply(self, config: RoutingConfig, note: str = "") -> RoutingConfig:
        with self._lock:
            config.validate(self._registry)
            self.snapshots.append(config)
            self.applied_at.append(_now_iso())
            self.notes.append(note or config.note)
            self.current_index = len(self.snapshots) - 1
            return config

    def rollback(self, to_index: Optional[int] = None, reason: str = "") -> RoutingConfig:
        with self._lock:
            if to_index is None:
                if self.current_index == 0:
                    raise ConfigError("already at the oldest config; nothing to roll back to")
                target = self.current_index - 1
            else:
                if not (0 <= to_index < len(self.snapshots)):
                    raise ConfigError(f"rollback target index {to_index} out of range")
                target = to_index
            previous = self.snapshots[self.current_index]
            restored = self.snapshots[target]
            self.current_index = target
            self.rollbacks.append(
                {
                    "at": _now_iso(),
                    "reason": reason,
                    "from_config_version": previous.config_version,
                    "to_config_version": restored.config_version,
                    "to_index": target,
                }
            )
            return restored

    def history_dict(self) -> dict:
        with self._lock:
            return {
                "current_index": self.current_index,
                "current_config": self.current.to_dict(),
                "applied": [
                    {
                        "seq": i,
                        "applied_at": self.applied_at[i],
                        "note": self.notes[i],
                        "config": self.snapshots[i].to_dict(),
                    }
                    for i in range(len(self.snapshots))
                ],
                "rollbacks": list(self.rollbacks),
            }


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"


class TenantPinRouter:
    """逐租户锁版本: tenant pin is authoritative; caps choose the view."""

    name = STRATEGY_PIN

    def route(self, req: PredictRequest, config: RoutingConfig, registry: Registry) -> RouteDecision:
        pin = config.tenant_pins.get(req.tenant_id, config.default_version)
        fallback = False
        if pin not in config.enabled_versions:
            target = config.default_version
            fallback = True
            reason = f"tenant_pin:{req.tenant_id}->{pin} disabled; fallback default->{target}"
        else:
            target = pin
            if req.tenant_id in config.tenant_pins:
                reason = f"tenant_pin:{req.tenant_id}->{target}"
            else:
                reason = f"tenant_pin:{req.tenant_id} unpinned; default->{target}"

        wire = req.contract or default_wire_for_caps(req.capabilities)
        return RouteDecision(
            strategy=self.name,
            config_version=config.config_version,
            version_id=target,
            wire_contract=wire,
            reason=reason,
            fallback=fallback,
        )


class CapabilityRouter:
    """按调用方能力切换: ordered capability rules select version + view."""

    name = STRATEGY_CAPABILITY

    def route(self, req: PredictRequest, config: RoutingConfig, registry: Registry) -> RouteDecision:
        matched: Optional[CapabilityRule] = None
        for rule in config.capability_rules:
            if rule.matches(req.capabilities):
                matched = rule
                break

        if matched is not None:
            target = matched.version
            wire = req.contract or matched.wire
            reason = f"capability_rule:{matched.name}->{target}/{matched.wire}"
        else:
            target = config.default_version
            wire = req.contract or default_wire_for_caps(req.capabilities)
            reason = f"capability:no-rule-matched->{target}/{wire}"

        fallback = False
        if target not in config.enabled_versions:
            if config.default_version in config.enabled_versions:
                reason += f"; version {target} disabled -> fallback {config.default_version}"
                target = config.default_version
                wire = req.contract or default_wire_for_caps(req.capabilities)
                fallback = True
            else:  # pragma: no cover - validated config prevents this
                raise ConfigError("no enabled version available for routing")

        return RouteDecision(
            strategy=self.name,
            config_version=config.config_version,
            version_id=target,
            wire_contract=wire,
            reason=reason,
            fallback=fallback,
        )


def build_router(strategy: str):
    if strategy == STRATEGY_PIN:
        return TenantPinRouter()
    if strategy == STRATEGY_CAPABILITY:
        return CapabilityRouter()
    raise ConfigError(f"unknown strategy {strategy!r}")
