"""Tests for the two-strategy comparison lab."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.strategy_lab import run_comparison, run_strategy  # noqa: E402


class TestStrategyLab(unittest.TestCase):
    def test_run_single_strategy_pin_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = run_strategy("tenant_pin", Path(tmp))
            self.assertEqual(rep["total_requests"], 208)
            self.assertTrue(rep["reconcile_ok"])
            # Pin: each tenant touches exactly one model version.
            self.assertEqual(rep["multi_version_tenants"], {})
            self.assertEqual(
                rep["within_tenant_group_winner_disagreements"], 0,
            )
            # The v2-pinned legacy callers produce projections with hazards.
            self.assertGreater(rep["naive_zero_fill_hazard"]["projected_responses"], 0)
            self.assertGreater(rep["naive_zero_fill_hazard"]["corrupted_argmax"], 0)
            # Bucket counts partition all requests.
            self.assertEqual(sum(rep["bucket_counts"].values()), rep["total_requests"])

    def test_run_single_strategy_capability_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = run_strategy("capability", Path(tmp))
            self.assertTrue(rep["reconcile_ok"])
            # Capability routing spans two versions inside two tenants.
            self.assertEqual(set(rep["multi_version_tenants"]), {"globemedia", "weathertech"})
            self.assertGreater(rep["within_tenant_group_winner_disagreements"], 0)
            # Every v2-native caller gets native v2; legacy-only gets v1.
            fit = rep["capability_fit"]
            self.assertEqual(fit["v2_capable_served_v1"], 0)
            self.assertEqual(fit["legacy_order_on_v2_projection"], 0)
            self.assertEqual(fit["projection_aware_match"], 26)

    def test_full_comparison_writes_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = run_comparison(tmp)
            self.assertEqual({r["strategy"] for r in payload["strategies"]},
                             {"tenant_pin", "capability"})
            self.assertTrue((Path(tmp) / "strategy_comparison.json").exists())
            md = (Path(tmp) / "strategy_comparison.md").read_text(encoding="utf-8")
            self.assertIn("逐租户锁版本", md)
            self.assertIn("按调用方能力切换", md)
            data = json.loads((Path(tmp) / "strategy_comparison.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data["strategies"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
