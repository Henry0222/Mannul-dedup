import json
import unittest

from wos_filter.keyword_auto_merge import automatic_merge
from wos_filter.models import WosRecord
from wos_filter.vocabulary import merge_vocabulary


def record(i, word):
    return WosRecord({"TI": [f"Study {i}"], "DE": [word]}, "", "source.txt", i)


class KeywordAutoMergeTests(unittest.TestCase):
    def test_complete_synonym_group_saves_the_returned_full_form(self):
        records = [record(i, word) for i, word in enumerate(
            ["LPBF", "Laser Powder Bed Fusion", "laser-powder bed fusion"], 1)]

        class Client:
            def request_json(self, messages):
                [item] = json.loads(messages[-1]["content"])
                return {"items": [{"id": item["id"], "groups": [
                    {"canonical": item["terms"].index("Laser Powder Bed Fusion"),
                     "members": list(range(len(item["terms"])))}
                ], "uncertain": []}]}

        draft, count, stats = automatic_merge(records, {}, Client(), auto_keyword=False)
        self.assertEqual(count, 2)
        self.assertEqual(stats["pending"], 0)
        normalized, _ = merge_vocabulary(records, {**draft, "autoKeywordVariants": False})
        self.assertEqual([item.text("DE") for item in normalized], ["Laser Powder Bed Fusion"] * 3)
        self.assertEqual([item.text("DE") for item in records],
                         ["LPBF", "Laser Powder Bed Fusion", "laser-powder bed fusion"])
        self.assertEqual(automatic_merge(records, draft, object(), auto_keyword=False)[1], 0)

    def test_assignments_must_cover_every_word_and_keep_ambiguous_terms(self):
        records = [record(1, "PBF"), record(2, "Powder Bed Fusion")]

        class Client:
            def request_json(self, _messages):
                return {"items": [{"id": 0, "groups": [{"canonical": 1, "members": [1]}],
                                   "uncertain": [0]}]}

        draft, count, stats = automatic_merge(records, {}, Client())
        self.assertEqual((draft, count, stats["pending"], stats["failed"]), ({}, 0, 1, 0))

        class Invalid:
            def request_json(self, _messages):
                return {"items": [{"id": 0, "groups": [{"canonical": 1, "members": [1]}],
                                   "uncertain": []}]}

        draft, count, stats = automatic_merge(records, {}, Invalid())
        self.assertEqual((draft, count, stats["pending"], stats["failed"]), ({}, 0, 2, 1))

    def test_distinct_meanings_are_saved_and_excluded_from_future_requests(self):
        records = [record(1, "PBF"), record(2, "Powder Bed Fusion")]

        class Client:
            def request_json(self, _messages):
                return {"items": [{"id": 0, "groups": [
                    {"canonical": 0, "members": [0]},
                    {"canonical": 1, "members": [1]}
                ], "uncertain": []}]}

        draft, count, stats = automatic_merge(records, {}, Client())
        self.assertEqual(count, 0)
        self.assertEqual(stats["separate"], 1)
        self.assertEqual(draft["keywordSeparatePairs"], [["pbf", "powder bed fusion"]])
        self.assertEqual(automatic_merge(records, draft, object())[2]["batches"], 0)

    def test_api_cannot_change_a_preexisting_canonical_assignment(self):
        records = [record(1, "LPBF"), record(2, "Laser Powder Bed Fusion")]
        spec = {"keywords": [{"target": "LPBF", "variants": ["L-PBF"]}]}

        class Client:
            def request_json(self, _messages):
                return {"items": [{"id": 0, "groups": [{"canonical": 0, "members": [0, 1]}],
                                   "uncertain": []}]}

        draft, count, stats = automatic_merge(records, spec, Client())
        self.assertEqual(draft, spec)
        self.assertEqual(count, 0)
        self.assertEqual(stats["failed"], 1)
