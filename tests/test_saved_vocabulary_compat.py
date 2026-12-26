from __future__ import annotations

import copy
import unittest

from wos_filter.models import WosRecord
from wos_filter.vocabulary import _compile, merge_vocabulary, normalize_saved_vocabulary
from wos_filter.vocabulary_review import upsert_pair


class SavedVocabularyCompatTests(unittest.TestCase):
    def test_real_legacy_organization_rule_loads_without_changing_saved_input(self) -> None:
        organization = "首都医科大学康复医学院中国康复研究中心北京博爱医院肾内科"
        spec = {"organizations": [{"target": organization + ";", "variants": [organization + ";"]}],
                "autoKeywordVariants": False}
        before = copy.deepcopy(spec)
        with self.assertRaisesRegex(ValueError, "target"):
            _compile(spec)
        normalized, changes = normalize_saved_vocabulary(spec)
        self.assertEqual(spec, before)
        self.assertIsNot(normalized, spec)
        self.assertEqual(normalized["organizations"], [{"target": organization, "variants": [organization]}])
        self.assertEqual(len(changes), 2)
        self.assertEqual({change["field"] for change in changes}, {"target", "variants"})
        self.assertTrue(all(change["kind"] == "organizations" for change in changes))
        self.assertEqual(changes[0]["path"], "organizations[0].target")
        self.assertEqual(changes[1]["path"], "organizations[0].variants[0]")
        self.assertEqual(changes[0]["before"], organization + ";")
        self.assertEqual(changes[0]["after"], organization)
        self.assertEqual(_compile(normalized)["organizations"][0][organization], organization)
        record = WosRecord({"TI": ["Legacy organization"], "C3": [organization]}, "", "sample.txt", 1)
        updated, _ = merge_vocabulary([record], normalized)
        self.assertEqual(updated[0].values("C3"), [organization])

    def test_projects_format_cleans_all_supported_name_fields_and_preserves_metadata(self) -> None:
        spec = {"projects": [{"objectType": "journals", "rules": [{
            "primaryOutputText": "  Journal of Tests； ; \t", "primaryKey": " J Tests; ",
            "secondaryKeys": ["JT；", "Journal  Tests ; ", "Unchanged"],
            "reason": "keep metadata;", "target": " Journal of Tests; ",
            "variants": ["J Tests； "]}], "exclude": ["keep exclusion;"]}],
            "customMetadata": {"text": " preserve; "}}
        before = copy.deepcopy(spec)
        normalized, changes = normalize_saved_vocabulary(spec)
        self.assertEqual(spec, before)
        rule = normalized["projects"][0]["rules"][0]
        self.assertEqual(rule["target"], "Journal of Tests")
        self.assertEqual(rule["primaryOutputText"], "Journal of Tests")
        self.assertEqual(rule["primaryKey"], "J Tests")
        self.assertEqual(rule["secondaryKeys"], ["JT", "Journal  Tests", "Unchanged"])
        self.assertEqual(rule["variants"], ["J Tests"])
        self.assertEqual(rule["reason"], "keep metadata;")
        self.assertEqual(normalized["customMetadata"], spec["customMetadata"])
        self.assertEqual(normalized["projects"][0]["exclude"], ["keep exclusion;"])
        self.assertTrue(all(change["path"].startswith("projects[0].rules[0].") for change in changes))
        self.assertEqual(_compile(normalized)["journals"][0]["j tests"], "Journal of Tests")

    def test_single_object_format_legacy_keys_remain_usable(self) -> None:
        spec = {"objectType": "countries", "rules": [{
            "primaryOutputText": " United States； ", "primaryKey": " USA; ",
            "secondaryKeys": [" US；", "United States of America; "]}]}
        normalized, changes = normalize_saved_vocabulary(spec)
        self.assertEqual(len(changes), 4)
        self.assertEqual(_compile(normalized)["countries"][0]["usa"], "United States")
        self.assertEqual(_compile(normalized)["countries"][0]["us"], "United States")
        self.assertEqual(changes[0]["path"], "rules[0].primaryOutputText")

    def test_interior_delimiters_and_empty_targets_still_fail_strict_validation(self) -> None:
        for target, expected in (("Alpha; Beta; ", "Alpha; Beta"),
                                 ("Alpha；Beta；", "Alpha；Beta"),
                                 (" ;； ", ""), (";Alpha;", ";Alpha")):
            with self.subTest(target=target):
                normalized, _ = normalize_saved_vocabulary({"organizations": [{
                    "target": target, "variants": ["Alias;"]}]})
                self.assertEqual(normalized["organizations"][0]["target"], expected)
                with self.assertRaisesRegex(ValueError, "target"):
                    _compile(normalized)

    def test_bad_structures_are_not_silently_repaired_and_normalization_is_idempotent(self) -> None:
        spec = {"organizations": [{"target": "Good;", "variants": ["Alias;", None]}]}
        normalized, first_changes = normalize_saved_vocabulary(spec)
        self.assertIsNone(normalized["organizations"][0]["variants"][1])
        with self.assertRaisesRegex(ValueError, "variants"):
            _compile(normalized)
        second, changes = normalize_saved_vocabulary(normalized)
        self.assertEqual(second, normalized)
        self.assertTrue(first_changes)
        self.assertEqual(changes, [])

    def test_new_manual_rules_and_direct_compile_still_reject_trailing_separators(self) -> None:
        with self.assertRaisesRegex(ValueError, "分号"):
            upsert_pair({}, "organizations", "New Organization;", "Alias")
        with self.assertRaisesRegex(ValueError, "target"):
            _compile({"organizations": [{"target": "New Organization;", "variants": ["Alias"]}]})
        malformed = {"organizations": [{"target": "Organization", "variants": " Alias; "}]}
        normalized, changes = normalize_saved_vocabulary(malformed)
        self.assertEqual(normalized, malformed)
        self.assertEqual(changes, [])
        with self.assertRaisesRegex(ValueError, "variants"):
            _compile(normalized)

    def test_valid_rules_have_no_audit_changes_and_do_not_alias_the_input(self) -> None:
        spec = {"keywords": [{"target": "Sleep apnea", "variants": ["OSA", "Sleep apnea"]}]}
        normalized, changes = normalize_saved_vocabulary(spec)
        self.assertEqual(normalized, spec)
        self.assertEqual(changes, [])
        normalized["keywords"][0]["variants"].append("New alias")
        self.assertEqual(spec["keywords"][0]["variants"], ["OSA", "Sleep apnea"])


if __name__ == "__main__":
    unittest.main()
