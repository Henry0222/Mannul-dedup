from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from wos_filter.models import WosRecord
from wos_filter.wos import build_citespace_text, parse_wos_file


def citespace_visible_years(text: str) -> list[str]:
    """Model the observed DE/C3 boundary contract in CiteSpace 6.4.R1.

    Its main reader consumes DE or C3 until a field-specific list of tags or EOF;
    PY and record delimiters do not stop either loop. This deliberately differs
    from our format-aware importer, which can read the malformed legacy output.
    """
    lines = text.splitlines()
    years: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        boundaries = None
        if line.startswith("DE "):
            boundaries = ("ID ", "AB ", "C1 ", "RP ", "EM ", "FU ", "CR ",
                          "NR ", "TC ", "Z5 ", "Y5 ", "ZK ")
        elif line.startswith("C3 "):
            boundaries = ("RP ", "EM ", "RI ", "OI ", "CR ", "NR ", "TC ", "Z9 ")
        if boundaries:
            index += 1
            while index < len(lines) and not lines[index].startswith(boundaries):
                index += 1
            continue
        if line.startswith("PY "):
            years.append(line[3:])
        index += 1
    return years


def record(index: int = 1, **extra: list[str]) -> WosRecord:
    fields = {"PT": ["J"], "AU": ["张三"], "TI": [f"中文研究{index}"],
              "DE": ["补阳还五汤; 动脉粥样硬化"], "C3": ["示例大学"],
              "PY": [str(2020 + index)], "UT": [f"LOCAL:example-{index}"]}
    fields.update(extra)
    return WosRecord(fields, "", "cnki.txt", index, source_kind="cnki")


class CiteSpaceBoundaryTests(unittest.TestCase):
    def test_no_references_c3_cannot_consume_years_and_later_records(self) -> None:
        # AB ends DE before the reader reaches the separate C3 loop.
        records = [record(1, AB=["示例摘要"]), record(2, AB=["示例摘要"])]
        before = copy.deepcopy(records)
        for target in ("interchange", "vosviewer"):
            with self.subTest(target=target):
                text = build_citespace_text("", records, target=target)
                # Demonstrate the externally observed failure on legacy output.
                self.assertEqual(citespace_visible_years(text.replace("NR 0\n", "")), [])
                self.assertEqual(citespace_visible_years(text), ["2021", "2022"])
                self.assertEqual(text.count("\nNR 0\n"), 2)
                self.assertEqual(text.count("\nER\n"), 2)
                self.assertNotIn("\nCR ", text)
                self.assertIn("DE 补阳还五汤; 动脉粥样硬化\n", text)
        self.assertEqual(records, before)

    def test_existing_boundaries_and_reference_counts_are_preserved(self) -> None:
        for boundary, values in {
            "NR": ["27"], "CR": ["Li A, 2020, TEST JOURNAL, V1, P1"],
            "TC": ["0"], "RP": ["Corresponding author"], "EM": ["test@example.invalid"],
            "Z9": ["0"],
        }.items():
            with self.subTest(boundary=boundary):
                text = build_citespace_text("", [record(**{boundary: values})])
                self.assertEqual(citespace_visible_years(text), ["2021"])
                self.assertIn(f"{boundary} {values[0]}\n", text)
                self.assertEqual(text.count("\nNR "), 1)
                if boundary == "CR":
                    self.assertIn("\nNR 1\n", text)
                self.assertLess(text.index(f"\n{boundary} "), text.index("\nPY "))

    def test_blank_nr_and_late_identifiers_do_not_count_as_boundaries(self) -> None:
        for extra in ({"NR": [" "]}, {"RI": ["Zhang, San/A-1"]}, {"OI": ["0000-0000-0000-0000"]}):
            with self.subTest(extra=extra):
                text = build_citespace_text("", [record(**extra)])
                self.assertEqual(citespace_visible_years(text), ["2021"])
                self.assertEqual(text.count("\nNR 0\n"), 1)
                self.assertLess(text.index("\nNR "), text.index("\nPY "))

    def test_record_without_multiline_fields_gets_zero_exported_references(self) -> None:
        text = build_citespace_text("", [record(C3=[], DE=[])])
        self.assertIn("\nNR 0\n", text)
        self.assertEqual(citespace_visible_years(text), ["2021"])

    def test_de_only_records_cannot_consume_years_or_next_record(self) -> None:
        records = [record(1, AU=[], C3=[]), record(2, C3=[])]
        before = copy.deepcopy(records)
        for target in ("interchange", "vosviewer"):
            with self.subTest(target=target):
                text = build_citespace_text("", records, target=target)
                self.assertNotIn("\nAB ", text)
                self.assertNotIn("\nC1 ", text)
                self.assertNotIn("\nC3 ", text)
                self.assertEqual(citespace_visible_years(text.replace("NR 0\n", "")), [])
                self.assertEqual(citespace_visible_years(text), ["2021", "2022"])
                self.assertEqual(text.count("\nNR 0\n"), 2)
                self.assertEqual(text.count("\nER\n"), 2)
                self.assertEqual(text.count("\nAU "), 1)
                self.assertNotIn("\nCR ", text)
        self.assertEqual(records, before)

    def test_reexport_is_stable_and_does_not_duplicate_nr(self) -> None:
        text = build_citespace_text("", [record()])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "download.txt"
            path.write_text(text, encoding="utf-8")
            parsed = parse_wos_file(path)
        self.assertEqual(text, build_citespace_text(parsed.header, parsed.records))
        self.assertEqual(text.count("\nNR "), 1)


if __name__ == "__main__":
    unittest.main()
