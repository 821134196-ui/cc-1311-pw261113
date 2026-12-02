"""Tests for routing strategies and the route<->conversion version binding."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.publisher import Publisher  # noqa: E402
from publisher.routing import (  # noqa: E402
    CAP_GROUP_SIDECAR,
    CAP_LEGACY_ORDER,
    CAP_V2_NATIVE,
    ConfigError,
    PredictRequest,
    RoutingConfig,
    TenantPinRouter,
    CapabilityRouter,
)
from publisher.registry import default_registry  # noqa: E402
from publisher.scenario import CALLERS, load_config  # noqa: E402


class TestConfigAndHistory(unittest.TestCase):
    def test_shipped_configs_validate(self):
        reg = default_registry()
        for stem in ("routing_pin", "routing_capability", "baseline_v1"):
            cfg = load_config(stem)
            cfg.validate(reg)  # raises on invalid

    def test_invalid_config_rejected(self):
        reg = default_registry()
        with self.assertRaises(ConfigError):
            RoutingConfig(config_version="bad", strategy="tenant_pin",
                          default_version="v9").validate(reg)
        with self.assertRaises(ConfigError):
            RoutingConfig(config_version="bad", strategy="tenant_pin",
                          tenant_pins={"t": "v9"}).validate(reg)

    def test_rollback_restores_previous_snapshot(self):
        reg = default_registry()
        baseline = load_config("baseline_v1")
        pub = Publisher(registry=reg, config=baseline)
        mixed = load_config("routing_pin")
        pub.apply_config(mixed)
        self.assertEqual(pub.config.config_version, mixed.config_version)
        restored = pub.rollback(reason="test")
        self.assertEqual(restored.config_version, baseline.config_version)
        self.assertEqual(pub.config_store.current_index, 0)
        self.assertEqual(len(pub.config_store.rollbacks), 1)
        self.assertEqual(pub.config_store.rollbacks[0]["to_config_version"], baseline.config_version)


class TestTenantPinRouter(unittest.TestCase):
    def setUp(self):
        self.reg = default_registry()
        self.cfg = load_config("routing_pin")
        self.router = TenantPinRouter()

    def route(self, tenant, caller="c", caps=(), contract=None, text="x"):
        req = PredictRequest(text=text, tenant_id=tenant, caller_id=caller,
                             capabilities=caps, contract=contract)
        return self.router.route(req, self.cfg, self.reg)

    def test_pins_follow_tenant(self):
        d = self.route("acme-bank", caps=(CAP_LEGACY_ORDER,))
        self.assertEqual(d.version_id, "v1")
        self.assertEqual(d.wire_contract, "legacy-v1-order")
        self.assertIn("acme-bank->v1", d.reason)

        d = self.route("healthline", caps=(CAP_LEGACY_ORDER,))
        self.assertEqual(d.version_id, "v2")
        self.assertEqual(d.wire_contract, "legacy-v1-order")

    def test_capability_changes_view_not_version_under_pin(self):
        # A v2-native caller in a v1-pinned tenant still gets v1 (pin binds).
        d = self.route("weathertech", caps=(CAP_V2_NATIVE,))
        self.assertEqual(d.version_id, "v1")
        self.assertEqual(d.wire_contract, "native")

        # A v2-native caller in a v2-pinned tenant gets v2 native.
        d = self.route("globemedia", caps=(CAP_V2_NATIVE,))
        self.assertEqual((d.version_id, d.wire_contract), ("v2", "native"))

    def test_unknown_tenant_uses_default(self):
        d = self.route("brand-new-tenant", caps=(CAP_LEGACY_ORDER,))
        self.assertEqual(d.version_id, "v1")
        self.assertIn("unpinned", d.reason)

    def test_explicit_contract_override(self):
        d = self.route("healthline", caps=(CAP_LEGACY_ORDER,), contract="native")
        self.assertEqual(d.version_id, "v2")  # version still pinned
        self.assertEqual(d.wire_contract, "native")  # view overridden

    def test_disabled_pin_falls_back_to_default(self):
        cfg = RoutingConfig(
            config_version="cfg-test-disabled", strategy="tenant_pin",
            default_version="v1", enabled_versions=("v1",),
            tenant_pins={"healthline": "v2"},
        )
        d = self.router.route(
            PredictRequest(text="x", tenant_id="healthline", capabilities=(CAP_LEGACY_ORDER,)),
            cfg, self.reg,
        )
        self.assertEqual(d.version_id, "v1")
        self.assertTrue(d.fallback)


class TestCapabilityRouter(unittest.TestCase):
    def setUp(self):
        self.reg = default_registry()
        self.cfg = load_config("routing_capability")
        self.router = CapabilityRouter()

    def route(self, caps, tenant="t"):
        req = PredictRequest(text="医院手术治疗", tenant_id=tenant, caller_id="c", capabilities=caps)
        return self.router.route(req, self.cfg, self.reg)

    def test_v2_native_capability_routes_v2_native(self):
        d = self.route((CAP_V2_NATIVE,))
        self.assertEqual((d.version_id, d.wire_contract), ("v2", "native"))
        self.assertIn("v2-native-callers", d.reason)

    def test_legacy_order_only_routes_v1_legacy(self):
        d = self.route((CAP_LEGACY_ORDER,))
        self.assertEqual((d.version_id, d.wire_contract), ("v1", "legacy-v1-order"))

    def test_sidecar_aware_legacy_routes_v2_projection(self):
        d = self.route((CAP_LEGACY_ORDER, CAP_GROUP_SIDECAR))
        self.assertEqual((d.version_id, d.wire_contract), ("v2", "legacy-v1-order"))

    def test_rule_order_prefers_specific_rule(self):
        # A caller with all three caps matches the sidecar rule (second),
        # because the v2-native rule matches on ANY cap and is listed first!
        # This documents actual precedence: rule order wins.  Our shipped
        # config deliberately lists v2-native first, so a caller declaring
        # both v2-native and sidecar is treated as v2-native.
        d = self.route((CAP_V2_NATIVE, CAP_LEGACY_ORDER, CAP_GROUP_SIDECAR))
        self.assertEqual(d.version_id, "v2")
        self.assertEqual(d.wire_contract, "native")

    def test_disabled_v2_rule_falls_back_after_rollback(self):
        cfg = RoutingConfig(
            config_version="cfg-baseline-cap-v1", strategy="capability",
            default_version="v1", enabled_versions=("v1",),
            capability_rules=load_config("routing_capability").capability_rules,
        )
        d = self.router.route(
            PredictRequest(text="x", capabilities=(CAP_V2_NATIVE,)), cfg, self.reg,
        )
        self.assertEqual(d.version_id, "v1")
        self.assertTrue(d.fallback)


class TestBindingEndToEnd(unittest.TestCase):
    """The central invariant: route version and conversion version never split."""

    def test_every_caller_profile_binds_schema_and_converter(self):
        reg = default_registry()
        for strategy, config_name in (("tenant_pin", "routing_pin"),
                                      ("capability", "routing_capability")):
            pub = Publisher(registry=reg, config=load_config(config_name))
            for caller in CALLERS:
                resp = pub.predict({
                    "text": "医院医生手术治疗癌症疫苗",
                    "tenant_id": caller.tenant_id,
                    "caller_id": caller.caller_id,
                    "capabilities": list(caller.capabilities),
                }).to_dict()
                route = resp["routing"]
                bundle = reg.get(route["model_version"])
                self.assertEqual(route["schema_version"], bundle.schema.schema_id)
                self.assertEqual(route["converter_id"], bundle.converter_id)
                # The rendered result's source schema must be the bundle schema.
                result = resp["result"]
                self.assertEqual(result["schema_version"],
                                 "labels.v1" if result["contract"] == "legacy-v1-order"
                                 else bundle.schema.schema_id)
                if route["model_version"] == "v2" and result["contract"] == "legacy-v1-order":
                    self.assertEqual(result["source_schema_version"], "labels.v2")

    def test_config_change_and_rollback_move_conversion_together(self):
        reg = default_registry()
        pub = Publisher(registry=reg, config=load_config("baseline_v1"))
        payload = {"text": "医院手术治疗", "tenant_id": "healthline", "caller_id": "partner-feed",
                   "capabilities": [CAP_LEGACY_ORDER]}

        r0 = pub.predict(payload).to_dict()
        self.assertEqual(r0["routing"]["model_version"], "v1")
        self.assertEqual(r0["routing"]["converter_id"], "identity:labels.v1")
        self.assertEqual(len(r0["result"]["label_order"]), 9)
        self.assertNotIn(None, r0["result"]["probabilities"])

        pub.apply_config(load_config("routing_pin"))
        r1 = pub.predict(payload).to_dict()
        self.assertEqual(r1["routing"]["model_version"], "v2")
        self.assertEqual(r1["routing"]["schema_version"], "labels.v2")
        self.assertIn("migration", r1["routing"]["converter_id"])
        self.assertIsNone(r1["result"]["probabilities"][3])  # medical merged child

        pub.rollback(reason="test")
        r2 = pub.predict(payload).to_dict()
        self.assertEqual(r2["routing"]["model_version"], "v1")
        self.assertEqual(r2["routing"]["converter_id"], "identity:labels.v1")
        self.assertNotIn(None, r2["result"]["probabilities"])
        # Rolled-back result equals direct v1 inference.
        direct = reg.get("v1").model.predict(payload["text"])
        for label, p in zip(r2["result"]["label_order"], r2["result"]["probabilities"]):
            self.assertAlmostEqual(p, direct.probs[label], places=12)

    def test_request_validation(self):
        with self.assertRaises(ValueError):
            PredictRequest(text="   ")
        with self.assertRaises(ValueError):
            PredictRequest(text="x", contract="bogus")


if __name__ == "__main__":
    unittest.main(verbosity=2)
