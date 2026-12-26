from __future__ import annotations

import copy
import hashlib
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from wos_filter.basic_export import export_basic_records
from wos_filter.bibliometrics import terms_for_record
from wos_filter.models import WosRecord
from wos_filter.vos_desktop import launch_vosviewer_with_bibliography
from wos_filter.vos_network import build_vos_network
from wos_filter.vos_bibliography_validation import run_vos_export_self_test
from wos_filter.wos import build_citespace_text, build_vosviewer_text, parse_wos_file


def record(addresses: list[str]) -> WosRecord:
    return WosRecord({"TI": ["International collaboration"], "PY": ["2024"],
                      "UT": ["WOS:1"], "C1": addresses,
                      "DI": ["10.1000/example"], "EP": ["12"]},
                     "", "source.txt", 1)


def address_rows(text: str) -> list[str]:
    rows = []
    active = False
    for line in text.splitlines():
        if line.startswith("C1 "):
            active = True
            rows.append(line[3:])
        elif active and line.startswith("   "):
            rows.append(line[3:])
        else:
            active = False
    return rows


class VOSBibliographyTests(unittest.TestCase):
    def test_native_address_rows_have_only_period_terminators_for_china_in_each_position(self) -> None:
        for addresses in (
            ["Alpha University, Beijing, China", "Beta University, Boston, USA", "Gamma University, London, UK"],
            ["Beta University, Boston, USA", "Alpha University, Beijing, China", "Gamma University, London, UK"],
            ["Beta University, Boston, USA", "Gamma University, London, UK", "Alpha University, Beijing, China"],
        ):
            with self.subTest(addresses=addresses):
                text = build_vosviewer_text("", [record(addresses)])
                self.assertEqual(address_rows(text), [value + "." for value in addresses])
                self.assertNotIn(".;", text)
                self.assertEqual(sum(line.startswith("C1 ") for line in text.splitlines()), 1)

    def test_state_postal_country_gets_its_own_comma_segment(self) -> None:
        examples = {
            "Alpha University, Boston, MA02115 United States": "Alpha University, Boston, MA02115, United States.",
            "Alpha University, Boston, MA 02115 United States.": "Alpha University, Boston, MA 02115, United States.",
            "Alpha University, Boston, MA 02115 USA.": "Alpha University, Boston, MA 02115, USA.",
            "Alpha University, Los Angeles, CA USA": "Alpha University, Los Angeles, CA, USA.",
            "Alpha University, Boston, MA 02115, USA.": "Alpha University, Boston, MA 02115, USA.",
            "Alpha University, Toronto, ON M5G 2M9 Canada": "Alpha University, Toronto, ON M5G 2M9, Canada.",
        }
        for source, expected in examples.items():
            with self.subTest(source=source):
                self.assertEqual(address_rows(build_vosviewer_text("", [record([source])])), [expected])

    def test_bracket_author_semicolons_survive_while_inline_addresses_are_separated(self) -> None:
        source = ("[Li, A; Wang, B] Alpha University, Beijing, China.; "
                  "[Smith, C] Beta University, Boston, MA 02115 United States.")
        rows = address_rows(build_vosviewer_text("", [record([source])]))
        self.assertEqual(rows, ["[Li, A; Wang, B] Alpha University, Beijing, China.",
                                "[Smith, C] Beta University, Boston, MA 02115, United States."])
        self.assertEqual(rows[0].count(";"), 1)

    def test_missing_country_and_unknown_tail_stay_separate_physical_rows_without_invention(self) -> None:
        values = ["Alpha University, Austin", "Beta University, Boston, MA02115 United States",
                  "Gamma University, Custom Country", "Department, University of South Africa"]
        source = record(values)
        before = copy.deepcopy(source)
        rows = address_rows(build_vosviewer_text("", [source]))
        self.assertEqual(rows, ["Alpha University, Austin.",
                                "Beta University, Boston, MA02115, United States.",
                                "Gamma University, Custom Country.",
                                "Department, University of South Africa."])
        self.assertEqual(source, before)
        self.assertTrue(all(not row.endswith(";") for row in rows))

    def test_complete_address_roundtrip_retains_countries_and_edges_without_mutating_source(self) -> None:
        source = record(["[Li, A; Wang, B] Alpha University, Beijing, China",
                         "[Smith, C] Beta University, Boston, MA 02115 United States"])
        source.field_provenance = {"C1": [{"source_field": "C1", "source_file": "donor.csv"}]}
        before = copy.deepcopy(source)
        with tempfile.TemporaryDirectory() as directory:
            output = export_basic_records(Path(directory) / "vos.txt", [source], "", target="vosviewer")
            parsed = parse_wos_file(output).records
            self.assertEqual(output.read_text(encoding="utf-8"), build_vosviewer_text("", [source]))
        self.assertEqual(source, before)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(set(terms_for_record(parsed[0], "countries")), {"China", "USA"})
        self.assertEqual(terms_for_record(parsed[0], "institutions"), ["Alpha University", "Beta University"])
        for kind in ("countries", "institutions"):
            self.assertEqual(build_vos_network([source], kind, min_occurrences=1)["network"],
                             build_vos_network(parsed, kind, min_occurrences=1)["network"])

    def test_default_interchange_target_uses_same_native_format_as_vos(self) -> None:
        source = record(["Alpha University, Beijing, China", "Beta University, Boston, MA 02115 United States"])
        default = build_citespace_text("", [source])
        self.assertEqual(default, build_citespace_text("", [source], target="interchange"))
        self.assertNotIn(".;", default)
        self.assertIn("MA 02115, United States.", default)
        self.assertEqual(default, build_vosviewer_text("", [source]))
        with self.assertRaisesRegex(ValueError, "导出目标"):
            build_citespace_text("", [source], target="unknown")

    def test_desktop_bibliography_path_uses_vos_target_and_preserves_records(self) -> None:
        source = record(["Alpha University, Beijing, China", "Beta University, Boston, MA02115 United States"])
        before = copy.deepcopy(source)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            executable = folder / "VOSviewer.exe"
            executable.touch()
            destination = folder / "download_VOS.txt"
            with patch("wos_filter.vos_desktop.subprocess.Popen") as launch:
                actual = launch_vosviewer_with_bibliography(executable, destination, [source], "")
            self.assertEqual(actual, destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), build_vosviewer_text("", [source]))
            self.assertNotIn(".;", destination.read_text(encoding="utf-8"))
            launch.assert_called_once_with([str(executable.resolve())], cwd=str(folder))
        self.assertEqual(source, before)

    def test_cli_uses_real_export_without_launch_and_audits_unchanged_input(self) -> None:
        source_record = record(["Alpha University, Beijing, China", "Beta University, Boston, MA02115 United States"])
        script = Path(__file__).resolve().parents[1] / "main.py"
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "input.txt"
            # Reproduce the ordinary-save output generated by 1.26.3 rather
            # than feeding the already-normalized new writer back to itself.
            source.write_text(
                "FN Clarivate Web of Science\nVR 1.0\nPT J\nTI International collaboration\n"
                "PY 2024\nUT WOS:1\nDI 10.1000/example\nEP 12\n"
                "C1 Alpha University, Beijing, China.;\n"
                "   Beta University, Boston, MA02115 United States.\n"
                "C3 Alpha University; Beta University\nER\nEF\n", encoding="utf-8")
            before = source.read_bytes()
            output = folder / "cli"
            gui = ModuleType("wos_filter.gui")
            gui.run_app = Mock()
            gui.create_root = Mock()
            with patch("sys.argv", [str(script), "--self-test-vos-export", str(output), str(source)]), \
                    patch.dict(sys.modules, {"wos_filter.gui": gui}), \
                    patch("wos_filter.vos_desktop.subprocess.Popen") as launch:
                with self.assertRaises(SystemExit) as exited:
                    runpy.run_path(str(script), run_name="__main__")
            self.assertEqual(exited.exception.code, 0)
            gui.run_app.assert_not_called()
            gui.create_root.assert_not_called()
            launch.assert_not_called()
            result = json.loads((output / "VOS_EXPORT_OK.json").read_text(encoding="utf-8"))
            self.assertEqual(result["records"], 1)
            self.assertEqual(result["input_addresses"], 2)
            self.assertEqual(result["output_addresses"], 2)
            self.assertEqual(result["changed_fields"], ["C1", "NR"])
            self.assertFalse(result["only_c1_normalization_changed"])
            self.assertEqual(result["source_non_c1_preparation_changes"],
                             [{"record_index": 1, "fields": ["NR"]}])
            self.assertTrue(result["source_objects_unchanged"])
            self.assertEqual(result["source_sha256_before"], hashlib.sha256(before).hexdigest())
            self.assertEqual(result["source_sha256_after"], result["source_sha256_before"])
            self.assertEqual(result["output_sha256"], hashlib.sha256((output / "download_VOS.txt").read_bytes()).hexdigest())
            self.assertEqual(source.read_bytes(), before)

    def test_cli_failure_is_nonzero_and_records_a_failure_marker(self) -> None:
        script = Path(__file__).resolve().parents[1] / "main.py"
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "invalid.txt"
            source.write_text("Not a bibliographic record", encoding="utf-8")
            output = folder / "cli"
            gui = ModuleType("wos_filter.gui")
            gui.run_app = Mock()
            gui.create_root = Mock()
            with patch("sys.argv", [str(script), "--self-test-vos-export", str(output), str(source)]), \
                    patch.dict(sys.modules, {"wos_filter.gui": gui}), \
                    patch("wos_filter.vos_desktop.subprocess.Popen") as launch:
                with self.assertRaises(SystemExit) as exited:
                    runpy.run_path(str(script), run_name="__main__")
            self.assertNotEqual(exited.exception.code, 0)
            self.assertTrue((output / "VOS_EXPORT_FAILED.txt").is_file())
            self.assertFalse((output / "VOS_EXPORT_OK.json").exists())
            gui.run_app.assert_not_called()
            gui.create_root.assert_not_called()
            launch.assert_not_called()

    def test_selftest_rejects_non_c1_changes_and_refuses_to_overwrite_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "no_id.txt"
            source.write_text("FN Clarivate Web of Science\nVR 1.0\nPT J\nTI No ID\nC1 Alpha University, China\nER\nEF\n", encoding="utf-8")
            output = folder / "cli"
            with self.assertRaisesRegex(RuntimeError, "C1 以外"):
                run_vos_export_self_test(output, source)
            self.assertTrue((output / "VOS_EXPORT_FAILED.txt").is_file())
            existing = (output / "download_VOS.txt").read_bytes()
            with self.assertRaises(FileExistsError):
                run_vos_export_self_test(output, source)
            self.assertEqual((output / "download_VOS.txt").read_bytes(), existing)


if __name__ == "__main__":
    unittest.main()
