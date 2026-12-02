"""Tests for the versioned label contract and projection semantics."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.labels import (  # noqa: E402
    GROUP_CALIBER,
    MIGRATION_V1_V2,
    V1_LABELS,
    V2_LABELS,
    UnsplitableGroupError,
    group_probabilities,
    group_winner,
)


class TestFrozenContract(unittest.TestCase):
    def test_v1_order_is_frozen_nine_positions(self):
        self.assertEqual(
            V1_LABELS,
            ("news", "sports", "finance", "medical", "wellness",
             "education", "entertainment", "weather", "tech"),
        )
        self.assertEqual(len(V1_LABELS), 9)

    def test_v2_schema_is_six_labels_with_merged_group(self):
        self.assertEqual(
            V2_LABELS,
            ("news", "sports", "finance", "medical_health", "education", "entertainment"),
        )

    def test_migration_partitions_both_schemas(self):
        # Construction-time validation runs at import; assert the partition
        # explicitly here as well.
        mapped_old = set(MIGRATION_V1_V2.one_to_one)
        children = {m for g in MIGRATION_V1_V2.merges for m in g.legacy_labels}
        self.assertEqual(
            mapped_old | children | set(MIGRATION_V1_V2.retired_legacy),
            set(V1_LABELS),
        )
        mapped_new = set(MIGRATION_V1_V2.one_to_one.values()) | {
            g.new_label for g in MIGRATION_V1_V2.merges
        }
        self.assertEqual(mapped_new, set(V2_LABELS))


class TestV2ToLegacyProjection(unittest.TestCase):
    def setUp(self):
        # A complete, valid v2 softmax output.
        self.probs = {
            "news": 0.10,
            "sports": 0.10,
            "finance": 0.10,
            "medical_health": 0.50,
            "education": 0.10,
            "entertainment": 0.10,
        }
        self.view = MIGRATION_V1_V2.project_to_legacy(self.probs)

    def test_positional_vector_has_nine_slots(self):
        self.assertEqual(len(self.view.probabilities), 9)
        self.assertEqual(self.view.label_order, list(V1_LABELS))

    def test_shared_labels_copied_directly(self):
        for legacy, new in MIGRATION_V1_V2.one_to_one.items():
            i = V1_LABELS.index(legacy)
            self.assertAlmostEqual(self.view.probabilities[i], self.probs[new])
            self.assertEqual(self.view.slots[i].status, "direct")

    def test_merged_children_are_null_never_split(self):
        for child in ("medical", "wellness"):
            i = V1_LABELS.index(child)
            self.assertIsNone(self.view.probabilities[i])
            self.assertEqual(self.view.slots[i].status, "merged_child")
            self.assertEqual(self.view.slots[i].group_id, "medical_health")
            self.assertIsNone(self.view.prob_of(child))

    def test_retired_labels_are_null_not_zero(self):
        for retired in ("weather", "tech"):
            i = V1_LABELS.index(retired)
            self.assertIsNone(self.view.probabilities[i])
            self.assertEqual(self.view.slots[i].status, "retired")

    def test_group_sidecar_carries_aggregate_with_split_flag(self):
        group = self.view.groups["medical_health"]
        self.assertAlmostEqual(group["prob"], 0.50)
        self.assertFalse(group["splittable"])
        self.assertEqual(group["legacy_members"], ["medical", "wellness"])
        self.assertTrue(group["returned"])

    def test_resolved_mass_accounts_direct_plus_group(self):
        # 5 direct * 0.1 + group 0.5 == 1.0 (full v2 output).
        self.assertAlmostEqual(self.view.resolved_mass, 1.0, places=9)

    def test_top_atom_is_the_group_not_a_fabricated_child(self):
        atom = self.view.top_atom()
        self.assertEqual(atom["kind"], "group")
        self.assertEqual(atom["id"], "medical_health")
        self.assertAlmostEqual(atom["prob"], 0.50)
        self.assertIsNone(self.view.to_result_dict()["top_label"])

    def test_split_is_explicitly_refused(self):
        with self.assertRaises(UnsplitableGroupError):
            MIGRATION_V1_V2.split_merge("medical_health")

    def test_warnings_explain_no_split_and_retirement(self):
        joined = " | ".join(self.view.warnings)
        self.assertIn("medical_health", joined)
        self.assertIn("NOT be split", joined)
        self.assertIn("weather", joined)


class TestAbsentVsZero(unittest.TestCase):
    def test_missing_returned_label_is_none_missing_status(self):
        # Sparse v2 output: education is simply not returned.
        sparse = {
            "news": 0.2,
            "sports": 0.2,
            "finance": 0.2,
            "medical_health": 0.4,
            "entertainment": 0.0,  # explicitly emitted zero
        }
        view = MIGRATION_V1_V2.project_to_legacy(sparse)
        edu_i = V1_LABELS.index("education")
        self.assertIsNone(view.probabilities[edu_i])
        self.assertEqual(view.slots[edu_i].status, "missing")

        ent_i = V1_LABELS.index("entertainment")
        self.assertEqual(view.probabilities[ent_i], 0.0)  # real zero stays zero
        self.assertEqual(view.slots[ent_i].status, "direct")

    def test_group_missing_is_null_not_zero(self):
        sparse = {"news": 1.0}
        view = MIGRATION_V1_V2.project_to_legacy(sparse)
        self.assertIsNone(view.groups["medical_health"]["prob"])
        self.assertFalse(view.groups["medical_health"]["returned"])
        self.assertTrue(any("not returned" in w for w in view.warnings))


class TestLegacyToNewProjection(unittest.TestCase):
    def test_merge_is_aggregated_by_sum(self):
        v1_probs = {label: 0.0 for label in V1_LABELS}
        v1_probs["medical"] = 0.20
        v1_probs["wellness"] = 0.30
        for label in ("news", "sports", "finance", "education", "entertainment"):
            v1_probs[label] = 0.08
        v1_probs["weather"] = 0.05
        v1_probs["tech"] = 0.05
        # total: merge 0.50 + five direct 0.40 + retired 0.10 = 1.00
        proj = MIGRATION_V1_V2.project_legacy_to_new(v1_probs)
        i = V2_LABELS.index("medical_health")
        self.assertAlmostEqual(proj.probabilities[i], 0.50)
        self.assertEqual(proj.statuses["medical_health"], "merged_aggregate")
        # Retired mass preserved in sidecar, not silently dropped.
        retired = {item["label"]: item["prob"] for item in proj.retired_sidecar}
        self.assertAlmostEqual(retired["weather"], 0.05)
        self.assertAlmostEqual(retired["tech"], 0.05)
        self.assertAlmostEqual(proj.unmapped_retired_mass, 0.10)
        self.assertAlmostEqual(proj.mapped_mass, 0.90)

    def test_partial_merge_member_is_null_not_partial_sum(self):
        v1_probs = {"medical": 0.4}  # wellness not returned
        proj = MIGRATION_V1_V2.project_legacy_to_new(v1_probs, returned=["medical"])
        self.assertIsNone(proj.scores.get("medical_health"))
        self.assertEqual(proj.statuses["medical_health"], "partial_merge")


class TestGroupCaliber(unittest.TestCase):
    def test_every_schema_label_belongs_to_one_group(self):
        members_v1 = [label for g in GROUP_CALIBER.values() for sch, label in g.members if sch == "labels.v1"]
        members_v2 = [label for g in GROUP_CALIBER.values() for sch, label in g.members if sch == "labels.v2"]
        self.assertEqual(sorted(members_v1), sorted(V1_LABELS))
        self.assertEqual(sorted(members_v2), sorted(V2_LABELS))

    def test_group_prob_merges_pair_by_sum(self):
        v1 = {label: 0.0 for label in V1_LABELS}
        v1["medical"] = 0.3
        v1["wellness"] = 0.2
        gp = group_probabilities("labels.v1", v1)
        self.assertAlmostEqual(gp["g:medical_health"], 0.5)
        self.assertEqual(group_winner("labels.v1", v1), "g:medical_health")

    def test_v2_group_prob_uses_merged_label_directly(self):
        v2 = {label: 0.0 for label in V2_LABELS}
        v2["medical_health"] = 0.7
        gp = group_probabilities("labels.v2", v2)
        self.assertAlmostEqual(gp["g:medical_health"], 0.7)
        self.assertEqual(group_winner("labels.v2", v2), "g:medical_health")


if __name__ == "__main__":
    unittest.main(verbosity=2)
