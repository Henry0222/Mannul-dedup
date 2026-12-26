from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from wos_filter.ai_vocabulary import Suggestion, collect_inventory, stage_suggestions
from wos_filter.bibliometrics import terms_for_record
from wos_filter.models import WosRecord
from wos_filter.shared_vocabulary import SharedVocabularyStore
from wos_filter.vocabulary import _compile, merge_vocabulary
from wos_filter.vocabulary_review import (export_pairs_txt, import_pairs_txt,
                                         list_merge_pairs, upsert_pair)


def record(fields: dict, *, raw: str = "", index: int = 1) -> WosRecord:
    return WosRecord(fields, raw, "integrity.txt", index)


class VocabularyIntegrityTests(unittest.TestCase):
    def test_automatic_author_keys_preserve_family_and_given_boundaries(self):
        records = [record({"AU": [name]}, index=index) for index, name in enumerate(
            ("Xiang, Y", "Xian, GY", "Li, An", "Lian"), 1)]
        normalized, report = merge_vocabulary(records)
        self.assertEqual([item.values("AU") for item in normalized],
                         [["Xiang, Y"], ["Xian, GY"], ["Li, An"], ["Lian"]])
        self.assertFalse(report["automatic_groups"]["authors"])

    def test_equivalent_author_punctuation_and_initial_order_still_merge(self):
        original = record({"AU": ["Smith, J.", "Smith J", "J. Smith"],
                           "AF": ["Maure Blesa, Lucia", "Maure-Blesa, Lucia"]})
        normalized, _ = merge_vocabulary([original])
        self.assertEqual(len(normalized[0].values("AU")), 1)
        self.assertEqual(len(normalized[0].values("AF")), 1)

    def test_saved_cross_surname_rule_is_blocked_without_editing_saved_spec(self):
        # The Xiang abbreviation/full-name combination is the real failure
        # pattern observed in project 1018, represented here without its files.
        original = record({"AU": ["Yang, C", "Xiang, Y"],
                           "AF": ["Yang, Cui", "Xiang, Yang"]})
        spec = {"authors": [{"target": "Xian, GY", "variants": ["Xiang, Y"]}]}
        snapshot = deepcopy(spec)
        normalized, report = merge_vocabulary([original], spec)
        self.assertEqual(normalized[0].values("AU"), original.values("AU"))
        self.assertEqual(normalized[0].values("AF"), original.values("AF"))
        self.assertEqual(spec, snapshot)
        rejected = report["rejected_author_pairs"]
        self.assertEqual([(row["target"], row["variant"]) for row in rejected],
                         [("Xian, GY", "Xiang, Y")])
        preview = list_merge_pairs([original], spec, report, "authors")
        self.assertTrue(preview[0]["blocked"])
        self.assertEqual(preview[0]["occurrences"], 1)

    def test_explicit_reordered_and_full_name_author_rules_remain_available(self):
        spec = upsert_pair({}, "authors", "Smith, John", "J. Smith")
        spec = upsert_pair(spec, "authors", "Smith, John", "Smith, J")
        normalized, report = merge_vocabulary([record({"AU": ["J. Smith", "Smith, J"]})], spec)
        self.assertEqual(normalized[0].values("AU"), ["Smith, John"])
        self.assertFalse(report["rejected_author_pairs"])

    def test_manual_and_ai_author_collision_rules_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "姓名边界"):
            upsert_pair({}, "authors", "Xian, GY", "Xiang, Y")
        draft, accepted, rejected = stage_suggestions({}, [], [
            Suggestion("authors", "Xian, GY", "Xiang, Y", "punctuation"),
            Suggestion("authors", "Lian", "Li, An", "punctuation")])
        self.assertFalse(accepted)
        self.assertEqual(rejected, 2)
        self.assertFalse(draft.get("authors"))

    def test_blocked_author_pairs_are_not_exported_or_added_to_shared_catalog(self):
        spec = {"authors": [{"target": "Xian, GY", "variants": ["Xiang, Y"]}]}
        _, report = merge_vocabulary([], spec)
        pairs = list_merge_pairs([], spec, report, "authors")
        with tempfile.TemporaryDirectory() as directory:
            destination = export_pairs_txt(Path(directory) / "authors.txt", pairs)
            self.assertEqual(destination.read_text(encoding="utf-8"), "")
            store = SharedVocabularyStore(Path(directory) / "shared.json")
            store.remember([], {"authors": pairs})
            self.assertFalse(store.load()["authors"])

    def test_case_only_canonical_rename_updates_all_group_members(self):
        spec = upsert_pair({}, "keywords", "water waste", "water-waste")
        spec = upsert_pair(spec, "keywords", "water waste", "waterwaste")
        spec = upsert_pair(spec, "keywords", "Water Waste", "water-waste")
        normalized, _ = merge_vocabulary([record({"DE": ["water waste; water-waste; waterwaste"]})], spec)
        self.assertEqual(normalized[0].values("DE"), ["Water Waste"])
        self.assertTrue(all(row["target"] == "Water Waste" for row in spec["keywords"]))

    def test_merging_an_existing_canonical_moves_its_complete_group(self):
        spec = upsert_pair({}, "keywords", "alpha", "alias")
        spec = upsert_pair(spec, "keywords", "final", "alpha")
        normalized, _ = merge_vocabulary([record({"DE": ["alias; alpha; final"]})],
                                         {**spec, "autoKeywordVariants": False})
        self.assertEqual(normalized[0].values("DE"), ["final"])
        self.assertEqual(len(spec["keywords"]), 1)

    def test_merging_two_existing_groups_keeps_all_aliases(self):
        spec = upsert_pair({}, "journals", "Journal A", "A abbreviation")
        spec = upsert_pair(spec, "journals", "Journal B", "B abbreviation")
        spec = upsert_pair(spec, "journals", "Journal B", "Journal A")
        mapping = _compile(spec)["journals"][0]
        self.assertEqual({mapping[key] for key in ("journal a", "a abbreviation",
                                                  "journal b", "b abbreviation")}, {"Journal B"})

    def test_moving_one_alias_keeps_the_other_source_aliases(self):
        spec = upsert_pair({}, "journals", "Journal A", "Alias One")
        spec = upsert_pair(spec, "journals", "Journal A", "Alias Two")
        spec = upsert_pair(spec, "journals", "Journal B", "Alias One")
        mapping = _compile(spec)["journals"][0]
        self.assertEqual(mapping["alias one"], "Journal B")
        self.assertEqual(mapping["alias two"], "Journal A")

    def test_promoting_an_alias_changes_canonical_without_creating_a_cycle(self):
        spec = upsert_pair({}, "journals", "Journal A", "Journal B")
        spec = upsert_pair(spec, "journals", "Journal B", "Journal A")
        self.assertEqual(set(_compile(spec)["journals"][0].values()), {"Journal B"})

    def test_imported_chains_have_identical_preview_application_and_roundtrip(self):
        spec = {"journals": [{"target": "Middle", "variants": ["Original"]},
                             {"target": "Final", "variants": ["Middle"]}]}
        original = record({"SO": ["Original"]})
        normalized, report = merge_vocabulary([original], spec)
        self.assertEqual(normalized[0].values("SO"), ["Final"])
        pairs = list_merge_pairs([original], spec, report, "journals")
        self.assertEqual({row["target"] for row in pairs}, {"Final"})
        with tempfile.TemporaryDirectory() as directory:
            path = export_pairs_txt(Path(directory) / "journals.txt", pairs)
            imported, _ = import_pairs_txt({}, "journals", path, [original])
            self.assertEqual(merge_vocabulary([original], imported)[0][0].values("SO"), ["Final"])

    def test_imported_cycles_and_conflicting_assignments_fail_atomically(self):
        for rules, message in (([{"target": "Alpha", "variants": ["Beta"]},
                                 {"target": "Beta", "variants": ["Alpha"]}], "环"),
                                ([{"target": "Alpha", "variants": ["Alias"]},
                                  {"target": "Beta", "variants": ["Alias"]}], "不同规范词")):
            spec = {"journals": rules}
            snapshot = deepcopy(spec)
            with self.assertRaisesRegex(ValueError, message):
                merge_vocabulary([], spec)
            self.assertEqual(spec, snapshot)

    def test_single_project_upgrade_preserves_both_legacy_exclusion_formats(self):
        original = record({"DE": ["noise; topic"], "AU": ["Smith, J."]})
        for exclusion in ("exclude", "exclusionKeys"):
            with self.subTest(exclusion=exclusion):
                spec = {"objectType": "keywords", "rules": [], exclusion: ["noise"],
                        "autoKeywordVariants": False}
                spec = upsert_pair(spec, "authors", "Smith, J", "Smith, J.")
                normalized, _ = merge_vocabulary([original], spec)
                self.assertEqual(normalized[0].values("DE"), ["topic"])
                self.assertEqual(spec["projects"][0][exclusion], ["noise"])

    def test_shared_catalog_cannot_demote_project_canonical(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SharedVocabularyStore(Path(directory) / "shared.json")
            store.remember([], {"countries": [{"target": "United States", "variant": "USA"}]})
            spec = upsert_pair({}, "countries", "USA", "US")
            inherited = store.overlay(spec)
            self.assertEqual(_compile(inherited)["countries"][0], {"usa": "USA", "us": "USA"})
            self.assertEqual(spec["countries"], [{"target": "USA", "variants": ["US"]}])

    def test_shared_target_alias_respects_project_spelling(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SharedVocabularyStore(Path(directory) / "shared.json")
            store.remember([], {"organizations": [{"target": "Univ A", "variant": "Old Name"}]})
            spec = upsert_pair({}, "organizations", "University A", "Univ A")
            mapping = _compile(store.overlay(spec))["organizations"][0]
            self.assertEqual(mapping["old name"], "University A")

    def test_shared_conflicting_rows_and_old_unsafe_author_pair_are_skipped(self):
        store = SharedVocabularyStore("unused-memory-path")
        store.load = lambda: {"countries": [], "journals": [],
                              "authors": [{"target": "Xian, GY", "variant": "Xiang, Y"}],
                              "organizations": [{"target": "A", "variant": "Alias"},
                                                {"target": "B", "variant": "Alias"}]}
        inherited = store.overlay({})
        self.assertFalse(_compile(inherited)["authors"][0])
        self.assertFalse(_compile(inherited)["organizations"][0])

    def test_organization_inventory_preview_and_nodes_include_every_c1_group(self):
        original = record({"C1": ["[Smith, A] First University, London, UK. "
                                  "[Li, B] Second University, Beijing, China."]})
        inventory = collect_inventory([original], "organizations")
        self.assertEqual({item["term"] for item in inventory}, {"First University", "Second University"})
        spec = upsert_pair({}, "organizations", "Second Institute", "Second University")
        normalized, report = merge_vocabulary([original], spec)
        pairs = list_merge_pairs([original], spec, report, "organizations")
        self.assertEqual(next(row["occurrences"] for row in pairs
                              if row["variant"] == "Second University"), 1)
        self.assertEqual(set(terms_for_record(normalized[0], "institutions")),
                         {"First University", "Second Institute"})

    def test_country_tail_rule_preserves_state_postcode_and_counts_country_alias(self):
        original = record({"C1": ["[Smith, A] State Univ, Boston, MA 02115 USA."]})
        spec = upsert_pair({}, "countries", "United States", "USA")
        normalized, report = merge_vocabulary([original], spec)
        self.assertEqual(normalized[0].values("C1"),
                         ["[Smith, A] State Univ, Boston, MA 02115 United States."])
        pairs = list_merge_pairs([original], spec, report, "countries")
        self.assertEqual(next(row["occurrences"] for row in pairs if row["variant"] == "USA"), 1)
        self.assertEqual(collect_inventory([original], "countries")[0]["term"], "USA")

    def test_legacy_address_boundaries_recover_before_serialization(self):
        raw = "PT J\nC1 First University, London, UK.\n   Second University, Beijing, China.\nER"
        original = record({"C1": ["First University, London, UK. Second University, Beijing, China."]}, raw=raw)
        normalized, _ = merge_vocabulary([original], {"autoKeywordVariants": False})
        self.assertEqual(len(normalized[0].values("C1")), 2)
        self.assertEqual(normalized[0].raw_block.count("C1 "), 2)
        self.assertEqual(len(original.values("C1")), 1)

    def test_normalized_copy_preserves_internal_record_identity(self):
        original = record({"DE": ["water-waste; water waste"]})
        original.internal_id = "stable-source-record-key"
        original.field_provenance = {"C1": [{"source_file": "donor.txt", "source_index": 2}]}
        normalized, _ = merge_vocabulary([original])
        self.assertEqual(normalized[0].record_id, original.record_id)
        self.assertEqual(normalized[0].field_provenance["C1"], original.field_provenance["C1"])
        self.assertNotIn("bibliography_original", original.field_provenance)
        self.assertEqual(normalized[0].field_provenance["bibliography_original"][0]["fields"]["SO"],
                         original.values("SO"))
        normalized[0].field_provenance["C1"][0]["source_index"] = 3
        self.assertEqual(original.field_provenance["C1"][0]["source_index"], 2)


if __name__ == "__main__":
    unittest.main()
