from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wos_filter.basic_export import export_basic_records
from wos_filter.bibliography_validation import run_bibliography_self_test
from wos_filter.models import WosRecord
from wos_filter.wos import build_citespace_text, parse_wos_file


WOS = ("FN Clarivate Analytics Web of Science\nVR 1.0\nPT J\nAU Smith, A\n"
       "TI Native article\nSO JOURNAL OF TESTS\nJ9 J TESTS\nJI J. Tests\n"
       "CR Li A, 2020, JOURNAL ONE, V1, P2\nNR 7\nPY 2024\n"
       "DI 10.1000/native\nUT WOS:ONE\nER\nEF\n")


class BibliographyValidationTests(unittest.TestCase):
    def test_export_refuses_to_replace_any_original_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.txt"
            source.write_text(WOS, encoding="utf-8")
            before = source.read_bytes()
            records = parse_wos_file(source).records
            with self.assertRaisesRegex(ValueError, "不能覆盖"):
                export_basic_records(source, records, "")
            # Original donors receive the same protection as input records.
            with self.assertRaisesRegex(ValueError, "不能覆盖"):
                export_basic_records(source, [WosRecord({"TI": ["Other"]}, "", "other.txt", 1)],
                                     "", originals=records)
            self.assertEqual(source.read_bytes(), before)
            self.assertFalse(source.with_name(source.name + ".audit.json").exists())

    def test_sidecar_verifies_order_hash_and_derived_scopus_count(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "input.txt"
            source.write_text(WOS, encoding="utf-8")
            records = parse_wos_file(source).records
            records.append(WosRecord({"TI": ["Scopus article"], "SO": ["Journal of Tests"],
                                       "UT": ["SCOPUS:2-s2.0-123"], "PY": ["2025"],
                                       "NR": ["999"], "CR": ["First unchanged raw reference",
                                                                 "Second unchanged raw reference"]},
                                      "", str(folder / "missing.csv"), 1, source_kind="scopus"))
            before = deepcopy(records)
            raw = source.read_bytes()
            output = export_basic_records(folder / "result.txt", records, "")
            after = parse_wos_file(output).records
            audit = json.loads(output.with_name(output.name + ".audit.json").read_text(encoding="utf-8"))
            self.assertEqual([row.text("UT") for row in after], ["WOS:ONE", "SCOPUS:2-s2.0-123"])
            self.assertEqual(after[0].text("NR"), "7")
            self.assertEqual(after[0].values("CR"), before[0].values("CR"))
            self.assertEqual(after[1].text("NR"), "2")
            self.assertEqual(after[1].values("CR"), before[1].values("CR"))
            self.assertEqual(after[1].text("J9"), "J TESTS")
            self.assertEqual(audit["validation"], "PASS")
            self.assertTrue(audit["serialized_scopus_NR_matches_CR"])
            self.assertTrue(audit["source_objects_unchanged"])
            self.assertEqual(audit["source_sha256_before"][str(source.resolve())],
                             hashlib.sha256(raw).hexdigest())
            self.assertEqual(audit["source_sha256_before"], audit["source_sha256_after"])
            self.assertEqual(records, before)
            self.assertEqual(source.read_bytes(), raw)

    def test_existing_duplicate_ids_are_reported_without_deleting_records(self):
        records = [WosRecord({"TI": ["One"], "UT": ["WOS:DUP"]}, "", "missing.txt", 1),
                   WosRecord({"TI": ["Two"], "UT": ["WOS:DUP"]}, "", "missing.txt", 2)]
        with tempfile.TemporaryDirectory() as directory:
            output = export_basic_records(Path(directory) / "result.txt", records, "")
            audit = json.loads(output.with_name(output.name + ".audit.json").read_text(encoding="utf-8"))
            self.assertEqual(len(parse_wos_file(output).records), 2)
            self.assertFalse(audit["output_UT_unique"])
            self.assertTrue(any(item.get("UT") == ["WOS:DUP"] for item in audit["warnings"]))

    def test_offline_selftest_restores_native_fields_and_preserves_official_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            native = folder / "native.txt"
            merged = folder / "merged.txt"
            native.write_text(WOS, encoding="utf-8")
            merged.write_text(WOS.replace("SO JOURNAL OF TESTS", "SO Journal Of Tests")
                              .replace("J9 J TESTS", "J9 Journal Of Tests")
                              .replace("JI J. Tests", "JI JOURNAL OF TESTS"), encoding="utf-8")
            before = (native.read_bytes(), merged.read_bytes())
            result = run_bibliography_self_test(folder / "check", [merged], [native])
            self.assertEqual(result["validation"], "PASS")
            self.assertEqual(result["wos_protected_field_records_checked"], 1)
            self.assertEqual(result["preserved_wos_NR_CR_mismatches"],
                             [{"index": 1, "UT": "WOS:ONE", "NR": "7", "CR_entries": 1}])
            row = parse_wos_file(result["output_path"]).records[0]
            self.assertEqual(row.text("SO"), "JOURNAL OF TESTS")
            self.assertEqual(row.text("J9"), "J TESTS")
            self.assertEqual(row.text("JI"), "J. Tests")
            self.assertFalse(result["external_software_launched"])
            self.assertEqual((native.read_bytes(), merged.read_bytes()), before)
            with self.assertRaises(FileExistsError):
                run_bibliography_self_test(folder / "check", [merged], [native])

    def test_empty_ai_export_still_has_audit_without_fabricating_records(self):
        with tempfile.TemporaryDirectory() as directory:
            output = export_basic_records(Path(directory) / "empty.txt", [], "", allow_empty=True)
            text = output.read_text(encoding="utf-8")
            audit = json.loads(output.with_name(output.name + ".audit.json").read_text(encoding="utf-8"))
            self.assertNotIn("\nPT ", text)
            self.assertTrue(text.rstrip().endswith("EF"))
            self.assertEqual(audit["serialized_records"], 0)

    def test_serialized_duplicate_nr_fails_before_replacing_a_prior_result(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "input.txt"
            source.write_text(WOS, encoding="utf-8")
            output = folder / "result.txt"
            output.write_bytes(b"previous result")
            records = parse_wos_file(source).records
            before = source.read_bytes()

            def malformed(*args, **kwargs):
                return build_citespace_text(*args, **kwargs).replace("NR 7\n", "NR 7\nNR 7\n")

            with patch("wos_filter.basic_export.build_citespace_text", side_effect=malformed):
                with self.assertRaisesRegex(RuntimeError, "重复 NR"):
                    export_basic_records(output, records, "")
            self.assertEqual(output.read_bytes(), b"previous result")
            self.assertEqual(source.read_bytes(), before)
            self.assertFalse(output.with_name(output.name + ".audit.json").exists())

    def test_changed_reference_text_with_unchanged_count_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "input.txt"
            source.write_text(WOS, encoding="utf-8")
            output = folder / "result.txt"
            records = parse_wos_file(source).records
            before = source.read_bytes()

            def corrupted(*args, **kwargs):
                text = build_citespace_text(*args, **kwargs)
                return text.replace("CR Li A, 2020, JOURNAL ONE, V1, P2",
                                    "CR Li A, 2020, WRONG JOURNAL, V1, P2")

            with patch("wos_filter.basic_export.build_citespace_text", side_effect=corrupted):
                with self.assertRaisesRegex(RuntimeError, "CR 内容"):
                    export_basic_records(output, records, "")
            self.assertEqual(source.read_bytes(), before)
            self.assertFalse(output.exists())
            self.assertFalse(output.with_name(output.name + ".audit.json").exists())


if __name__ == "__main__":
    unittest.main()
