"""Tests for the rollback drill and its result/statistics verification."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.rollback_drill import run_drill, run_rollback_verification  # noqa: E402


class TestRollbackDrill(unittest.TestCase):
    def test_drill_pin_all_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_drill("tenant_pin", Path(tmp))
            self.assertTrue(result["ok"], msg=[c for c in result["checks"] if not c["ok"]])
            failed = [c["name"] for c in result["checks"] if not c["ok"]]
            self.assertEqual(failed, [])
            self.assertEqual(result["mismatches"], [])
            # 10 named checks, including the headline ones.
            names = {c["name"] for c in result["checks"]}
            self.assertIn("post_rollback_results_match_direct_v1", names)
            self.assertIn("metrics_reconcile_all_checks", names)
            self.assertIn("merged_group_series_continuous_across_rollback", names)
            self.assertIn("projected_responses_have_null_slots_and_unsplit_group", names)
            self.assertTrue((Path(tmp) / "drill" / "tenant_pin" / "drill_result.json").exists())
            self.assertTrue((Path(tmp) / "drill" / "tenant_pin" / "events.jsonl").exists())

    def test_drill_capability_all_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_drill("capability", Path(tmp))
            self.assertTrue(result["ok"], msg=[c for c in result["checks"] if not c["ok"]])
            pmc = result["caliber"]["phase_model_counts"]
            self.assertEqual(pmc["post_rollback"], {"v1": 208, "v2": 0})
            self.assertGreater(pmc["mixed"]["v2"], 0)

    def test_combined_verification_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = run_rollback_verification(Path(tmp))
            self.assertTrue(payload["all_ok"])
            self.assertEqual(len(payload["results"]), 2)
            self.assertTrue((Path(tmp) / "rollback_verification.json").exists())
            md = (Path(tmp) / "rollback_verification.md").read_text(encoding="utf-8")
            self.assertIn("全部检查通过", md)
            self.assertIn("组对账序列", md)
            json.loads((Path(tmp) / "rollback_verification.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
