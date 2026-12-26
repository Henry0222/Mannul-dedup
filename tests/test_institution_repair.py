from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.repair_bibliometrix_institutions import repair
from wos_filter.institution_fields import institution_terms
from wos_filter.wos import parse_wos_file


def tiny_record(*, ending: str = "\n", c3: str | None = None) -> bytes:
    lines = ["FN Clarivate Analytics Web of Science", "VR 1.0", "PT J",
             "AU Smith, A", "TI 文献 with an unchanged title", "PY 2024",
             "C1 [Smith, A] Department of Cardiology, Alpha University, London, UK."]
    if c3 is not None:
        lines.extend(c3.splitlines())
    lines.extend(["DI 10.1000/repair", "EP 23", "CR Smith A, 2020, EXAMPLE, DOI 10.1000/ref",
                  "   Jones B, 2021, EXAMPLE", "UT WOS:REPAIR1", "ER", "EF"])
    return (ending.join(lines) + ending).encode("utf-8")


class InstitutionRepairTests(unittest.TestCase):
    def test_utf8_bom_crlf_and_source_bytes_are_preserved(self) -> None:
        original = b"\xef\xbb\xbf" + tiny_record(
            ending="\r\n", c3="C3 Department of Cardiology; Alpha University")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.txt"
            destination = Path(directory) / "repaired.txt"
            source.write_bytes(original)
            result = repair(source, destination)
            actual = destination.read_bytes()
            expected = original.replace(
                b"C3 Department of Cardiology; Alpha University\r\n",
                b"C3 Alpha University\r\n")
            self.assertEqual(actual, expected)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(result["source_sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(result["output_sha256"], hashlib.sha256(actual).hexdigest())
            self.assertTrue(result["original_unchanged"])
            self.assertTrue(result["non_C3_lines_byte_identical"])
            self.assertEqual(actual.count(b"\xef\xbb\xbf"), 1)
            self.assertNotIn(b"\n", actual.replace(b"\r\n", b""))

    def test_complete_wrapped_c3_is_replaced_without_touching_other_continuations(self) -> None:
        old_c3 = b"C3 Department of Cardiology; Alpha\n   University\n"
        original = tiny_record(c3=old_c3.decode("ascii").rstrip("\n"))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.txt"
            destination = Path(directory) / "repaired.txt"
            source.write_bytes(original)
            result = repair(source, destination)
            self.assertEqual(destination.read_bytes(), original.replace(old_c3, b"C3 Alpha University\n"))
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(result["changed_records"], 1)
            self.assertEqual(institution_terms(parse_wos_file(destination).records[0]), ["Alpha University"])
            self.assertIn(b"CR Smith A, 2020, EXAMPLE, DOI 10.1000/ref\n   Jones B, 2021, EXAMPLE\n",
                          destination.read_bytes())

    def test_missing_c3_is_inserted_while_c1_di_ep_and_every_other_byte_stay_exact(self) -> None:
        original = tiny_record()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.txt"
            destination = Path(directory) / "repaired.txt"
            source.write_bytes(original)
            result = repair(source, destination)
            actual = destination.read_bytes()
            self.assertEqual(actual, original.replace(b"ER\n", b"C3 Alpha University\nER\n"))
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(result["records"], 1)
            self.assertEqual(result["original_C3_records"], 0)
            self.assertEqual(result["repaired_C3_records"], 1)
            for tag in (b"C1 ", b"DI ", b"EP "):
                self.assertEqual([line for line in actual.splitlines(keepends=True) if line.startswith(tag)],
                                 [line for line in original.splitlines(keepends=True) if line.startswith(tag)])

    def test_existing_destination_is_rejected_without_overwrite_or_audit_artifacts(self) -> None:
        original = tiny_record()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.txt"
            destination = Path(directory) / "existing.txt"
            source.write_bytes(original)
            destination.write_bytes(b"existing result must survive\r\n")
            with self.assertRaises(FileExistsError):
                repair(source, destination)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(destination.read_bytes(), b"existing result must survive\r\n")
            self.assertFalse(destination.with_suffix(".audit.json").exists())
            self.assertFalse(destination.with_suffix(".changes.csv").exists())


if __name__ == "__main__":
    unittest.main()
