from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from wos_filter.scopus_references import normalize_scopus_reference, parse_scopus_references
from wos_filter.source_import import _table_record, _WOS_XLS_MAP, import_one


FIRST = "Smith A.; Doe B., A useful title, Journal of Tests, 12, pp. 45-56, (2020)"
SECOND = "Brown C.; Green D., Another title, Other Journal, 5, pp. 1-8, (2021)"


class ScopusReferenceTests(unittest.TestCase):
    def test_old_format_keeps_authors_with_their_reference(self):
        raw = FIRST + "; " + SECOND
        parsed = parse_scopus_references(raw)
        self.assertEqual(parsed.raw, raw)
        self.assertEqual([entry.raw for entry in parsed.entries], [FIRST, SECOND])
        self.assertEqual([entry.value for entry in parsed.entries], [
            "Smith A, 2020, Journal of Tests, V12, P45",
            "Brown C, 2021, Other Journal, V5, P1"])
        for entry in parsed.entries:
            self.assertEqual(raw[entry.start:entry.end], entry.raw)

    def test_author_parenthesized_year_format_with_doi(self):
        raw = ("Smith, A.; Doe, B. (2020). A useful title. Journal of Tests, 12(2), 45–56, "
               "DOI 10.1000/example(test); Brown C. (2021) Another title, Nature, 8, pp. 12-20")
        values = [entry.value for entry in parse_scopus_references(raw).entries]
        self.assertEqual(values, [
            "Smith A, 2020, Journal of Tests, V12, P45, DOI 10.1000/example(test)",
            "Brown C, 2021, Nature, V8, P12"])

    def test_ambiguous_semicolons_remain_one_complete_raw_value(self):
        raw = "Unspecified citation; title fragment; no year or source"
        parsed = parse_scopus_references(raw)
        self.assertEqual(len(parsed.entries), 1)
        self.assertEqual((parsed.entries[0].value, parsed.entries[0].status), (raw, "raw"))

    def test_incomplete_author_tail_is_grouped_and_not_discarded(self):
        raw = FIRST + "; Orphan C.; Young D."
        entries = parse_scopus_references(raw).entries
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[-1].raw, "Orphan C.; Young D.")
        self.assertEqual(entries[-1].status, "raw")

    def test_missing_author_payload_is_retained_without_stealing_next_author(self):
        no_author = "Global burden review, Lancet, 403, pp. 2100-2132, (2024)"
        entries = parse_scopus_references(no_author + "; " + FIRST).entries
        self.assertEqual(len(entries), 2)
        self.assertEqual((entries[0].value, entries[0].status), (no_author, "raw"))
        self.assertEqual(entries[1].metadata["first_author"], "Smith A")

    def test_year_like_volume_and_truncated_source_are_not_guessed(self):
        for raw in ("Smith A., Title, European Heart Journal, 2020, 41, pp. 1-8, (2019)",
                    "Smith A., Title, Arteriosclerosis, Thrombosis, and Vascular Biology, 36, pp. 598-608, (2016)",
                    "Smith A. (2020). Title. J. Clin. Med Res, 36, pp. 598-608"):
            with self.subTest(raw=raw):
                result = normalize_scopus_reference(raw)
                self.assertEqual((result.status, result.value), ("raw", raw))

    def test_existing_wos_cr_is_not_reinterpreted(self):
        raw = "Smith AB, 2020, J TEST, V12, P45, DOI 10.1000/test"
        result = normalize_scopus_reference(raw)
        self.assertEqual((result.status, result.value), ("already_wos", raw))

    def test_commas_inside_title_or_source_are_not_assigned_to_a_guessed_source(self):
        for raw in ("Smith A., Title, Journal of X, Y Studies, 12, pp. 1-2, (2020)",
                    "Smith A., Title, with a subtitle, Journal of Tests, 12, pp. 1-2, (2020)"):
            with self.subTest(raw=raw):
                result = normalize_scopus_reference(raw)
                self.assertEqual((result.status, result.value), ("raw", raw))
                self.assertEqual(result.reason, "title_source_comma_boundary_ambiguous")

    def test_empty_reference_list_has_no_candidates(self):
        self.assertEqual(parse_scopus_references(" \n").entries, ())


class ScopusImportTests(unittest.TestCase):
    def _csv(self, root: Path, *, references: str = "", **extra):
        row = {"Title": "A containing article", "Authors": "First A.; Second B.", "Year": "2025",
               "EID": "2-s2.0-123", "DOI": "10.1000/containing", "References": references,
               "Source title": "Journal of Containing Articles", "Abbreviated Source Title": "J. Contain. Art."}
        row.update(extra)
        path = root / "scopus.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(row))
            writer.writeheader()
            writer.writerow(row)
        return path

    def test_csv_references_identity_original_abbreviation_and_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._csv(Path(directory), references=FIRST + "; " + SECOND)
            before = path.read_bytes()
            records, _, _ = import_one(path)
            record = records[0]
            self.assertEqual(path.read_bytes(), before)
        self.assertEqual((record.text("UT"), record.text("DI")),
                         ("SCOPUS:2-s2.0-123", "10.1000/containing"))
        self.assertEqual(record.text("J9"), "J. Contain. Art.")
        self.assertEqual(record.text("NR"), "2")
        self.assertEqual(len(record.values("CR")), 2)
        self.assertEqual(record.field_provenance["SCOPUS_REFERENCES"][0]["value"], FIRST + "; " + SECOND)
        self.assertEqual(record.field_provenance["CR"][0]["original_reference"], FIRST)
        self.assertEqual(record.field_provenance["UT"][0]["original_value"], "2-s2.0-123")
        self.assertEqual(record.field_provenance["J9"][0]["source_field"], "Abbreviated Source Title")

    def test_empty_csv_references_and_prefixed_eid(self):
        with tempfile.TemporaryDirectory() as directory:
            records, _, _ = import_one(self._csv(Path(directory), EID="SCOPUS:2-s2.0-123"))
        self.assertEqual(records[0].values("CR"), [])
        self.assertEqual(records[0].text("NR"), "0")
        self.assertEqual(records[0].text("UT"), "SCOPUS:2-s2.0-123")

    def test_large_csv_does_not_truncate_or_split_unstructured_text(self):
        raw = "R" * 160000
        with tempfile.TemporaryDirectory() as directory:
            records, _, _ = import_one(self._csv(Path(directory), references=raw))
        self.assertEqual(records[0].values("CR"), [raw])
        self.assertEqual(records[0].text("NR"), "1")
        self.assertEqual(records[0].field_provenance["SCOPUS_REFERENCES"][0]["value"], raw)

    def test_many_complete_references_in_one_long_csv(self):
        raw = "; ".join(FIRST for _ in range(2000))
        with tempfile.TemporaryDirectory() as directory:
            records, _, _ = import_one(self._csv(Path(directory), references=raw))
        self.assertEqual(len(records[0].values("CR")), 2000)
        self.assertEqual(records[0].text("NR"), "2000")
        self.assertEqual(records[0].field_provenance["SCOPUS_REFERENCES"][0]["value"], raw)

    def test_scopus_ris_explicit_references_and_abbreviation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scopus.ris"
            path.write_text("TY  - JOUR\nTI  - A study\nDB  - Scopus\nAN  - 2-s2.0-456\n"
                            "JA  - J. Original.\nCR  - " + FIRST + "\n"
                            "CR  - Brown C, 2021, OTHER J, V5, P1\nER  -\n", encoding="utf-8")
            records, summary, _ = import_one(path)
        self.assertEqual(summary.source, "scopus")
        self.assertEqual(records[0].text("UT"), "SCOPUS:2-s2.0-456")
        self.assertEqual(records[0].text("J9"), "J. Original.")
        self.assertEqual(records[0].text("NR"), "2")
        self.assertEqual(records[0].values("CR")[-1], "Brown C, 2021, OTHER J, V5, P1")

    def test_scopus_bibtex_reference_and_identity_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scopus.bib"
            path.write_text("@article{key,\ntitle={A study},\nsource={Scopus},\n"
                            "Unique-ID={SCOPUS:2-s2.0-789},\njournal-iso={J. Original.},\n"
                            "references={" + FIRST + "}\n}\n", encoding="utf-8")
            records, summary, _ = import_one(path)
        self.assertEqual(summary.source, "scopus")
        self.assertEqual(records[0].text("UT"), "SCOPUS:2-s2.0-789")
        self.assertEqual(records[0].text("J9"), "J. Original.")
        self.assertEqual(records[0].text("NR"), "1")

    def test_scopus_plain_explicit_multiline_references(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scopus.txt"
            path.write_text("Scopus\nEXPORT DATE: 5 November 2026\n\nFirst A.\nA study\n"
                            "(2025) Original Journal, 5\nABBREVIATED SOURCE TITLE: Orig. J.\n"
                            "REFERENCES: " + FIRST + ";\n" + SECOND + "\n"
                            "SOURCE: Scopus\nEID: 2-s2.0-101\n", encoding="utf-8")
            records, _, _ = import_one(path)
        self.assertEqual(records[0].text("NR"), "2")
        self.assertEqual(records[0].text("J9"), "Orig. J.")
        self.assertEqual(records[0].text("UT"), "SCOPUS:2-s2.0-101")

    def test_wos_tsv_and_xls_mapping_retain_original_journal_abbreviations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wos.txt"
            path.write_text("PT\tTI\tUT\tJ9\tJI\nJ\tA study\tWOS:1\tJ ORIGINAL\tJ. Original\n", encoding="utf-8")
            records, _, _ = import_one(path)
            self.assertEqual((records[0].text("J9"), records[0].text("JI")), ("J ORIGINAL", "J. Original"))
            xls = _table_record({"Article Title": "A study", "UT (Unique WOS ID)": "WOS:2",
                                 "Journal Abbreviation": "J ORIGINAL", "Journal ISO Abbreviation": "J. Original"},
                                Path(directory) / "wos.xls", 1, "wos", "wos_xls", _WOS_XLS_MAP)
        self.assertEqual((xls.text("J9"), xls.text("JI")), ("J ORIGINAL", "J. Original"))

    def test_wos_bibtex_retains_explicit_abbreviations_and_official_reference_fields(self):
        reference = "Smith AB, 2020, J ORIGINAL, V12, P45, DOI 10.1000/reference"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wos.bib"
            path.write_text("@article{WOS:123,\nTitle={A study},\nUnique-ID={WOS:123},\n"
                            "Journal={Journal of Original Studies},\nJournal-Abbreviation={J ORIGINAL},\n"
                            "Journal-ISO={J. Original Stud.},\nNumber-of-Cited-References={12},\n"
                            "Cited-References={" + reference + "}\n}\n", encoding="utf-8")
            records, summary, _ = import_one(path)
        self.assertEqual(summary.source, "wos")
        self.assertEqual(records[0].text("UT"), "WOS:123")
        self.assertEqual((records[0].text("J9"), records[0].text("JI")),
                         ("J ORIGINAL", "J. Original Stud."))
        self.assertEqual(records[0].text("NR"), "12")
        self.assertEqual(records[0].values("CR"), [reference])


if __name__ == "__main__":
    unittest.main()
