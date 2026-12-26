import copy
import unittest

from wos_filter.models import WosRecord
from wos_filter.vos_settings import prepare_vos_settings


class VOSSettingsCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.saved = [{"source_kind": "wos"}, {"source_kind": "wos"}, {"source_kind": "pubmed"}]
        self.recovered = [WosRecord({}, "", "a", 1, source_kind="wos"),
                          WosRecord({}, "", "b", 1, source_kind="scopus"),
                          WosRecord({}, "", "c", 1, source_kind="pubmed")]

    def test_null_is_automatic_selection_not_explicit_empty(self):
        settings = prepare_vos_settings({"databases": None}, self.saved, self.recovered)
        self.assertIsNone(settings["databases"])

    def test_missing_keeps_automatic_default_and_global_preference_fallback(self):
        self.assertNotIn("databases", prepare_vos_settings({}, self.saved, self.recovered))

    def test_explicit_empty_does_not_grow_or_become_default_selection(self):
        self.assertEqual(prepare_vos_settings({"databases": []}, self.saved, self.recovered)["databases"], [])

    def test_explicit_selected_source_retains_recovered_database_members(self):
        self.assertEqual(prepare_vos_settings({"databases": ["wos"]}, self.saved, self.recovered)["databases"],
                         ["scopus", "wos"])
        self.assertEqual(prepare_vos_settings({"databases": ["pubmed"]}, self.saved, self.recovered)["databases"],
                         ["pubmed"])

    def test_invalid_database_values_do_not_form_character_or_unhashable_sets(self):
        for value in ("wos", 1, False, {}, [{}], [None], ["wos", None], [""]):
            with self.subTest(value=value):
                self.assertIsNone(prepare_vos_settings({"databases": value})["databases"])

    def test_null_or_non_dictionary_settings_restore_defaults(self):
        for value in (None, [], "wos", 0):
            self.assertEqual(prepare_vos_settings(value), {})

    def test_null_excluded_labels_and_invalid_nested_values_are_safe(self):
        self.assertEqual(prepare_vos_settings({"excluded_labels": None})["excluded_labels"], {})
        self.assertEqual(prepare_vos_settings({"excluded_labels": {
            "countries": ["taiwan", None, {}], "authors": None,
        }})["excluded_labels"], {"countries": ["taiwan"], "authors": []})

    def test_source_project_settings_and_record_identity_are_unchanged(self):
        settings = {"databases": ["wos"], "excluded_labels": {"countries": ["taiwan"]}}
        before = copy.deepcopy(settings)
        result = prepare_vos_settings(settings, self.saved, self.recovered)
        result["excluded_labels"]["countries"].append("other")
        self.assertEqual(settings, before)

    def test_unknown_future_sources_and_other_preferences_survive(self):
        settings = {"databases": ["new-source"], "kind": "国家合作", "min": "50"}
        self.assertEqual(prepare_vos_settings(settings), settings)


if __name__ == "__main__":
    unittest.main()
