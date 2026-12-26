from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from wos_filter.bibliography_fields import ORIGINAL_KEY, original_bibliography_provenance, prepare_bibliography_records
from wos_filter.models import WosRecord
from wos_filter.vocabulary import merge_vocabulary
from wos_filter.wos import build_citespace_text, parse_wos_file


def record(identifier="WOS:1", journal="Original Journal", **fields):
    values = {"PT": ["J"], "UT": [identifier], "TI": ["An original study"],
              "DI": ["10.1234/example"], "PY": ["2024"], "SO": [journal]}
    values.update(fields)
    return WosRecord(values, "", "unavailable-original.txt", 1,
                     source_kind="scopus" if identifier.startswith("SCOPUS:") else "wos")


class BibliographyFieldsTests(unittest.TestCase):
    def test_vocabulary_view_cannot_replace_native_journal_fields_on_export(self):
        original = record(J9=["ORIG J"], JI=["Orig. J."], NR=["307"],
                          CR=["Li A, 2020, TEST J, V1, P1"])
        before = deepcopy(original)
        spec = {"journals": [{"target": "A unified journal", "variants": ["Original Journal", "ORIG J", "Orig. J."]}],
                "autoKeywordVariants": False}
        edited = merge_vocabulary([original], spec)[0]
        self.assertNotEqual(edited[0].text("SO"), original.text("SO"))
        self.assertIn(ORIGINAL_KEY, edited[0].field_provenance)
        audit = {}
        text = build_citespace_text("", edited, audit=audit)
        self.assertIn("SO Original Journal\n", text)
        self.assertIn("J9 ORIG J\n", text)
        self.assertIn("JI Orig. J.\n", text)
        self.assertIn("NR 307\n", text)
        self.assertIn("CR Li A, 2020, TEST J, V1, P1\n", text)
        self.assertEqual(original, before)
        self.assertEqual(audit["records"][0]["NR_status"], "preserved_source_value")

    def test_missing_original_tags_are_preserved_and_snapshot_is_idempotent(self):
        source = record()
        source.field_provenance = original_bibliography_provenance(source)
        snapshot = deepcopy(source.field_provenance)
        source.fields["J9"] = ["Invented abbreviation"]
        source.fields["NR"] = ["999"]
        self.assertEqual(original_bibliography_provenance(source), snapshot)
        prepared, _ = prepare_bibliography_records([source])
        self.assertFalse(prepared[0].values("J9"))
        self.assertEqual(prepared[0].values("NR"), ["0"])
        prepared[0].field_provenance[ORIGINAL_KEY][0]["fields"]["SO"].append("changed")
        self.assertEqual(source.field_provenance, snapshot)

    def test_explicit_native_inputs_restore_only_matching_record_identities(self):
        native = record(J9=["NATIVE J"], NR=["17"], CR=["Reference one"])
        edited = record(journal="Modified journal", J9=["WRONG"], NR=["0"], CR=["wrong"])
        before = deepcopy(edited)
        prepared, audit = prepare_bibliography_records([edited], originals=[native])
        self.assertEqual(prepared[0].text("SO"), native.text("SO"))
        self.assertEqual(prepared[0].values("CR"), native.values("CR"))
        self.assertEqual(prepared[0].text("NR"), "17")
        self.assertEqual(edited, before)
        self.assertEqual(audit["records"][0]["matched_source"]["identity"]["UT"], "WOS:1")
        for tag, replacement in (("DI", "10.1234/conflict"), ("TI", "A different study")):
            conflict = deepcopy(native)
            conflict.fields[tag] = [replacement]
            retained, report = prepare_bibliography_records([edited], originals=[conflict])
            self.assertEqual(retained[0].text("SO"), "Modified journal")
            self.assertTrue(report["records"][0]["warnings"])

    def test_conflicting_duplicate_source_ids_are_not_arbitrarily_selected(self):
        one, two = record(J9=["FIRST"]), record(J9=["SECOND"])
        edited = record(J9=["CURRENT"])
        prepared, report = prepare_bibliography_records([edited], originals=[one, two])
        self.assertEqual(prepared[0].text("J9"), "CURRENT")
        self.assertTrue(report["records"][0]["warnings"])

    def test_original_without_ut_matches_only_unique_doi_and_title(self):
        native = record(identifier="", J9=["NATIVE"], NR=["17"], CR=["Original reference"])
        edited = record(identifier="", J9=["BROKEN"], NR=["0"], CR=["broken"])
        prepared, _ = prepare_bibliography_records([edited], originals=[native])
        self.assertEqual(prepared[0].text("J9"), "NATIVE")
        self.assertEqual(prepared[0].text("NR"), "17")
        self.assertEqual(prepared[0].values("CR"), ["Original reference"])
        native.fields["TI"] = ["Unrelated article with the same DOI"]
        retained, report = prepare_bibliography_records([edited], originals=[native])
        self.assertEqual(retained[0].text("J9"), "BROKEN")
        self.assertTrue(report["records"][0]["warnings"])

    def test_prepared_scopus_subset_keeps_validated_journal_receipt_idempotently(self):
        native = record(J9=["ORIG J"], JI=["Orig. J."])
        scopus = record("SCOPUS:2-s2.0-8", CR=["An uncertain original reference"])
        first, _ = prepare_bibliography_records([native, scopus])
        second, _ = prepare_bibliography_records([first[1]])
        third, _ = prepare_bibliography_records(second)
        for tag in ("J9", "JI", "NR"):
            self.assertEqual(first[1].values(tag), second[0].values(tag))
            self.assertEqual(second[0].values(tag), third[0].values(tag))
            self.assertEqual(first[1].field_provenance[tag], second[0].field_provenance[tag])
            self.assertEqual(second[0].field_provenance[tag], third[0].field_provenance[tag])

    def test_old_record_recovers_from_identity_checked_original_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "native.txt"
            path.write_text("FN Clarivate Web of Science\nVR 1.0\nPT J\nTI An original study\n"
                            "SO Native Journal\nJ9 NATIVE J\nPY 2024\nDI 10.1234/example\n"
                            "NR 91\nCR Original reference\nUT WOS:1\nER\nEF\n", encoding="utf-8")
            before = path.read_bytes()
            edited = record(journal="Modified Journal", NR=["0"], CR=["wrong"])
            edited.source_file = str(path)
            # A snapshot newly captured from a saved legacy project is not a
            # substitute for the actual linked native file.
            edited.field_provenance = original_bibliography_provenance(edited)
            prepared, report = prepare_bibliography_records([edited])
            self.assertEqual(prepared[0].text("SO"), "Native Journal")
            self.assertEqual(prepared[0].text("NR"), "91")
            self.assertEqual(prepared[0].values("CR"), ["Original reference"])
            self.assertIn(str(path.resolve()), report["source_sha256"])
            self.assertEqual(path.read_bytes(), before)

    def test_legacy_scopus_snapshot_recovers_reference_boundaries_from_linked_csv(self):
        import csv
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "original.csv"
            raw = "Smith A.; Doe B., A title, Original Journal, 12, pp. 1-8, (2020)"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=["Title", "Authors", "EID", "DOI", "Source title", "Abbreviated Source Title", "References"])
                writer.writeheader()
                writer.writerow({"Title": "An original study", "Authors": "Li A.",
                                 "EID": "2-s2.0-7", "DOI": "10.1234/example",
                                 "Source title": "Original Journal", "Abbreviated Source Title": "Orig. J.",
                                 "References": raw})
            legacy = record("SCOPUS:2-s2.0-7", journal="A normalized journal",
                            J9=["BROKEN"], CR=raw.split(";"), NR=["999"])
            legacy.source_file = str(path)
            legacy.field_provenance = original_bibliography_provenance(legacy)
            before = deepcopy(legacy)
            prepared, _ = prepare_bibliography_records([legacy])
            self.assertEqual(prepared[0].text("SO"), "Original Journal")
            self.assertEqual(prepared[0].text("J9"), "Orig. J.")
            self.assertEqual(prepared[0].values("CR"), ["Smith A, 2020, Original Journal, V12, P1"])
            self.assertEqual(prepared[0].text("NR"), "1")
            self.assertEqual(prepared[0].field_provenance["SCOPUS_REFERENCES"][0]["value"], raw)
            self.assertEqual(legacy, before)

    def test_scopus_count_follows_retained_cr_and_unique_same_journal_fields_only(self):
        native = record(J9=["ORIG J"], JI=["Orig. J."])
        scopus = record("SCOPUS:2-s2.0-1", journal="original journal", NR=["999"],
                        CR=["Li A, 2020, TEST J, V1, P1", "Uncertain original reference"])
        prepared, report = prepare_bibliography_records([native, scopus])
        self.assertEqual(prepared[1].text("NR"), "2")
        self.assertEqual(prepared[1].text("J9"), "ORIG J")
        self.assertEqual(prepared[1].text("JI"), "Orig. J.")
        self.assertEqual(prepared[1].values("CR"), scopus.values("CR"))
        self.assertEqual(report["records"][1]["NR_status"], "derived_exported_CR_count")
        conflict = record("WOS:2", J9=["OTHER J"], JI=["Other J."])
        retained, audit = prepare_bibliography_records([native, conflict, scopus])
        self.assertFalse(retained[2].values("J9"))
        self.assertTrue(audit["records"][2]["warnings"])
        scopus.fields["J9"] = ["Original Scopus Abbrev."]
        self.assertEqual(prepare_bibliography_records([native, scopus])[0][1].text("J9"), "Original Scopus Abbrev.")

    def test_similar_journal_names_do_not_imply_identity(self):
        native = record(journal="A-B Journal", J9=["A-B J"])
        scopus = record("SCOPUS:2-s2.0-2", journal="AB Journal")
        prepared, _ = prepare_bibliography_records([native, scopus])
        self.assertFalse(prepared[1].values("J9"))

    def test_empty_so_boundary_is_not_an_invented_journal_and_roundtrip_is_stable(self):
        source = record()
        source.fields.pop("SO")
        source.fields["DT"] = ["Dissertation"]
        first = build_citespace_text("", [source])
        self.assertIn("TI An original study\nSO \nDT Dissertation\n", first)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "export.txt"
            path.write_text(first, encoding="utf-8")
            parsed = parse_wos_file(path)
            self.assertFalse(parsed.records[0].values("SO"))
            self.assertEqual(build_citespace_text(parsed.header, parsed.records), first)

    def test_duplicate_journal_abbreviation_values_converge_but_conflicts_fail(self):
        self.assertEqual(build_citespace_text("", [record(J9=["ORIG J", "ORIG J"])]).count("\nJ9 "), 1)
        with self.assertRaises(ValueError):
            build_citespace_text("", [record(J9=["FIRST", "SECOND"])])


if __name__ == "__main__":
    unittest.main()
