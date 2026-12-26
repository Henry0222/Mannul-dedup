from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from wos_filter.basic_export import export_basic_records
from wos_filter.models import WosRecord
from wos_filter.wos import build_citespace_text, parse_wos_file


class WosExportTests(unittest.TestCase):
    def test_missing_ids_are_filled_without_changing_metadata_or_project_records(self) -> None:
        records = [
            WosRecord({"TI": [" 中文题名 "], "AU": ["张三", "李四"], "PY": ["2026"]},
                      "PT J\nER", "cnki.txt", 1),
            WosRecord({"TI": ["Another article"], "UT": [""], "TC": ["0"]},
                      "PT J\nER", "other.ris", 1),
            WosRecord({"TI": ["Native article"], "UT": ["WOS:000123"],
                       "CR": ["Smith J, 2020, TEST J, V1, P1"], "TC": ["12"]},
                      "PT J\nER", "wos.txt", 1),
        ]
        before = copy.deepcopy(records)
        with tempfile.TemporaryDirectory() as directory:
            output = export_basic_records(Path(directory) / "download.txt", records, "")
            parsed = parse_wos_file(output).records
        self.assertEqual(records, before)
        self.assertEqual(len(parsed), 3)
        self.assertTrue(all(row.text("UT") for row in parsed))
        self.assertTrue(parsed[0].text("UT").startswith("LOCAL:"))
        self.assertTrue(parsed[1].text("UT").startswith("LOCAL:"))
        self.assertEqual(parsed[2].text("UT"), "WOS:000123")
        for original, exported in zip(records, parsed):
            for tag in set(original.fields) | set(exported.fields):
                if tag == "NR" and not original.values("NR"):
                    self.assertEqual(exported.values("NR"), [str(len(original.values("CR")))])
                    continue
                if tag not in {"UT", "PT"}:
                    self.assertEqual(original.values(tag), exported.values(tag), tag)
        self.assertEqual(parsed[0].values("AU"), ["张三", "李四"])
        self.assertFalse(parsed[0].text("TC"))
        self.assertFalse(parsed[0].text("CR"))
        self.assertFalse(parsed[0].text("RP"))
        self.assertEqual(parsed[1].text("TC"), "0")

    def test_partial_ids_and_identical_rows_do_not_collapse_in_bibliometrix(self) -> None:
        first = WosRecord({"TI": ["Same title"], "AU": ["Li, A"]}, "", "a.txt", 1)
        native = WosRecord({"TI": ["Native"], "UT": ["WOS:1"]}, "", "b.txt", 1)
        text = build_citespace_text("", [first, first, native])
        ids = [line[3:] for line in text.splitlines() if line.startswith("UT ")]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[-1], "WOS:1")
        # Mirror the importer's duplicated(M["UT"]): no missing or colliding local IDs.
        self.assertTrue(all(ids))
        self.assertEqual(text.count("\nER\n"), 3)

    def test_local_ids_are_stable_after_source_move_and_export_roundtrip(self) -> None:
        first = WosRecord({"TI": ["Article"], "AU": ["Li, A"], "PY": ["2024"]},
                          "", "old/source.ris", 1)
        moved = WosRecord({"PY": ["2024"], "AU": ["Li, A"], "TI": ["Article"], "UT": []},
                          "", "new/source.ris", 99)
        text = build_citespace_text("", [first])
        self.assertEqual(text, build_citespace_text("", [moved]))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "download.txt"
            output.write_text(text, encoding="utf-8")
            parsed = parse_wos_file(output)
        self.assertEqual(text, build_citespace_text(parsed.header, parsed.records))

    def test_existing_local_id_is_reserved_before_assigning_generated_ids(self) -> None:
        first = WosRecord({"TI": ["Article"]}, "", "a.ris", 1)
        local_id = next(line[3:] for line in build_citespace_text("", [first]).splitlines()
                        if line.startswith("UT "))
        existing = WosRecord({"TI": ["Existing"], "UT": [local_id]}, "", "b.txt", 1)
        text = build_citespace_text("", [first, existing])
        ids = [line[3:] for line in text.splitlines() if line.startswith("UT ")]
        self.assertEqual(ids, [local_id + "-2", local_id])


if __name__ == "__main__":
    unittest.main()
