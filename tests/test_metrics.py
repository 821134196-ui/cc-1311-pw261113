"""Tests for metrics aggregation and reconciliation caliber."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.labels import GROUP_CALIBER, group_probabilities  # noqa: E402
from publisher.metrics import (  # noqa: E402
    MetricsStore,
    group_caliber_table,
    native_winner_counts,
    reconcile,
)
from publisher.publisher import Publisher  # noqa: E402
from publisher.scenario import build_stream, load_config, load_corpus  # noqa: E402


class TestMetricsCaliber(unittest.TestCase):
    def test_sparse_group_prob_never_zero_fills_missing_member(self):
        # A v1 output that only returned medical (wellness absent).
        gp = group_probabilities("labels.v1", {"medical": 0.4})
        self.assertIsNone(gp["g:medical_health"])
        # A group with no returned member at all is None.
        gp2 = group_probabilities("labels.v2", {})
        self.assertIsNone(gp2["g:medical_health"])
        # Fully observed merge still aggregates by sum.
        gp3 = group_probabilities("labels.v1", {"medical": 0.2, "wellness": 0.3})
        self.assertAlmostEqual(gp3["g:medical_health"], 0.5)

    def test_reconcile_passes_on_real_mixed_stream(self):
        pub = Publisher(config=load_config("routing_pin"))
        stream = build_stream(load_corpus())
        for req in stream:
            req.phase = "mixed"
            pub.predict(req)
        report = reconcile(pub.metrics, pub.registry)
        self.assertTrue(report["ok"], msg=[c for c in report["checks"] if not c["ok"]])
        self.assertEqual(report["total_events"], len(stream))
        # Every event is counted exactly once by model version.
        self.assertEqual(sum(report["by_model_version"].values()), len(stream))

    def test_native_winner_and_group_tables(self):
        pub = Publisher(config=load_config("routing_capability"))
        for req in build_stream(load_corpus(), phase="mixed"):
            pub.predict(req)
        events = pub.metrics.events
        raw = native_winner_counts(events)
        self.assertIn("v1", raw)
        self.assertIn("v2", raw)
        # Raw tables keep the merged label separate from the legacy children.
        self.assertIn("medical_health", raw["v2"])
        self.assertNotIn("medical_health", raw["v1"])
        self.assertIn("medical", raw["v1"])
        table = group_caliber_table(events)
        mh = table["winner_counts"]["mixed"].get("g:medical_health", 0)
        self.assertGreater(mh, 0)
        # Caliber groups cover the union of both schemas.
        self.assertEqual(len(table["groups"]), len(GROUP_CALIBER))

    def test_jsonl_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "e.jsonl"
            store = MetricsStore()
            store.add({"a": 1})
            store.write_jsonl(path)
            loaded = MetricsStore.load_jsonl(path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded.events[0]["a"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
