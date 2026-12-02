"""Tests for the local dual-version models and their artifacts."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.labels import V1_LABELS, V2_LABELS  # noqa: E402
from publisher.models import softmax  # noqa: E402
from publisher.registry import default_registry  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestLocalModels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = default_registry()
        cls.v1 = cls.registry.get("v1").model
        cls.v2 = cls.registry.get("v2").model

    def test_registry_has_both_versions_bound_to_schemas(self):
        self.assertEqual(self.registry.versions(), ["v1", "v2"])
        self.assertEqual(self.v1.schema_id, "labels.v1")
        self.assertEqual(self.v2.schema_id, "labels.v2")
        self.assertEqual(self.v1.labels, V1_LABELS)
        self.assertEqual(self.v2.labels, V2_LABELS)

    def test_output_is_full_softmax_and_deterministic(self):
        text = "医院医生为患者手术，癌症疫苗临床治疗有效。"
        out1 = self.v1.predict(text)
        out2 = self.v1.predict(text)
        self.assertEqual(out1.probs, out2.probs)
        self.assertEqual(set(out1.probs), set(V1_LABELS))
        self.assertAlmostEqual(sum(out1.probs.values()), 1.0, places=9)
        for p in out1.probs.values():
            self.assertGreaterEqual(p, 0.0)
            self.assertLessEqual(p, 1.0)

        out_v2 = self.v2.predict(text)
        self.assertEqual(set(out_v2.probs), set(V2_LABELS))
        self.assertAlmostEqual(sum(out_v2.probs.values()), 1.0, places=9)

    def test_topic_sanity_v1_keeps_all_old_labels(self):
        cases = {
            "sports": "足球联赛进球夺冠，球员裁判比分",
            "weather": "气象台暴雨台风预报，气温降温湿度",
            "tech": "人工智能大模型芯片算法云计算机器人",
            "finance": "央行降息股市涨停基金债券利率",
            "education": "大学考试学校老师课程学生招生",
        }
        for expected, text in cases.items():
            out = self.v1.predict(text)
            winner = max(out.probs, key=out.probs.get)
            self.assertEqual(winner, expected, msg=f"text={text!r} winner={winner}")

    def test_topic_sanity_v2_merges_medical_and_wellness(self):
        out = self.v2.predict("医院医生手术药物治疗癌症疫苗临床诊断")
        self.assertEqual(max(out.probs, key=out.probs.get), "medical_health")
        out2 = self.v2.predict("瑜伽冥想睡眠营养健身养生保健")
        self.assertEqual(max(out2.probs, key=out2.probs.get), "medical_health")
        # v2 has no weather/tech keys at all.
        self.assertNotIn("weather", out.probs)
        self.assertNotIn("tech", out.probs)

    def test_softmax_basic(self):
        p = softmax({"a": 0.0, "b": 0.0})
        self.assertAlmostEqual(p["a"], 0.5)
        self.assertAlmostEqual(sum(p.values()), 1.0)
        with self.assertRaises(ValueError):
            softmax({"a": 1.0}, temperature=0)

    def test_artifact_files_match_loaded_models(self):
        for version, model in (("v1", self.v1), ("v2", self.v2)):
            artifact = REPO_ROOT / "models" / version / "weights.json"
            self.assertTrue(artifact.exists(), f"missing artifact {artifact}")
            data = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_id"], model.schema_id)
            self.assertEqual(tuple(data["labels"]), model.labels)
            # Spot-check that artifact weights drove the loaded model.
            label = model.labels[0]
            kw, w = next(iter(data["weights"][label].items()))
            self.assertEqual(model.weights[label][kw], float(w))
            self.assertAlmostEqual(model.temperature, float(data["temperature"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
