from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from wos_filter.address_fields import record_address_terms
from wos_filter.basic_export import export_basic_records
from wos_filter.institution_fields import (
    address_organization_terms,
    institution_terms,
    organization_terms,
)
from wos_filter.models import WosRecord
from wos_filter.wos import parse_wos_file


def institution_record(addresses: list[str], institutions: list[str] | None = None,
                       index: int = 1) -> WosRecord:
    fields = {
        "PT": ["J"], "TI": [f"Institution export {index}"], "AU": ["Smith, A"],
        "PY": ["2024"], "UT": [f"WOS:ORG{index}"], "DI": [f"10.1000/org{index}"],
        "BP": ["12"], "EP": ["23"], "C1": addresses,
    }
    if institutions is not None:
        fields["C3"] = institutions
    return WosRecord(fields, "", "source.txt", index)


class InstitutionExportTests(unittest.TestCase):
    def test_department_first_address_selects_explicit_parent(self) -> None:
        address = "Department of Cardiology, Alpha University, London, UK"
        self.assertEqual(address_organization_terms(address), ["Alpha University"])

    def test_named_and_non_english_parents_are_read_without_inventing_mother_university(self) -> None:
        names = ['Università degli Studi di Enna “Kore”', 'Ospedale Umberto I',
                 'NYU Grossman School of Medicine', 'Yong Loo Lin School of Medicine',
                 'Weill Cornell Medicine', 'Karolinska Institutet']
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(address_organization_terms(
                    f'Department of Cardiology, {name}, City, Country'), [name])

    def test_role_text_is_not_an_institution_when_a_university_is_explicit(self) -> None:
        self.assertEqual(address_organization_terms(
            'Research & Discovery Tech, Research Computing Specialist, Principal, University of Arizona, USA'),
            ['University of Arizona'])

    def test_generic_program_and_faculty_are_not_promoted_to_institution(self) -> None:
        for unit in ('Interdisciplinary Program for Bioengineering',
                     'Nanomedicine translational research programme', 'Faculty of General Medicine'):
            with self.subTest(unit=unit):
                self.assertEqual(organization_terms(institution_record(
                    [f'{unit}, Alpha University, London, UK'], [unit])), ['Alpha University'])

    def test_mechanical_aliases_resolve_to_existing_c3_without_merging_hospital_and_university(self) -> None:
        source = institution_record([
            "Dept of Cardiology, The Alpha Univ, Brigham and Women's Hospital, Boston, USA"],
            ["Department of Cardiology; Alpha University; Brigham & Women's Hospital"])
        self.assertEqual(organization_terms(source), ["Alpha University", "Brigham & Women's Hospital"])

    def test_department_anywhere_in_address_recovers_missing_parent(self) -> None:
        source = institution_record(["Alpha University, Department of Cardiology, London, UK"],
                                    ["Department of Cardiology; Beta University"])
        self.assertEqual(organization_terms(source), ["Beta University", "Alpha University"])

    def test_missing_c3_uses_explicit_parents_from_each_address(self) -> None:
        source = institution_record([
            "[Smith, A] Department of Cardiology, Alpha University, London, UK",
            "[Li, B] Division of Medicine, Beta Hospital, Boston, USA",
        ])
        self.assertEqual(organization_terms(source), ["Alpha University", "Beta Hospital"])
        self.assertEqual(institution_terms(source), [])

    def test_department_c3_is_removed_without_duplicating_existing_parent(self) -> None:
        source = institution_record(
            ["Department of Cardiology, Alpha University, London, UK"],
            ["Department of Cardiology; Alpha University"],
        )
        self.assertEqual(organization_terms(source), ["Alpha University"])
        self.assertEqual(institution_terms(source), ["Department of Cardiology", "Alpha University"])

    def test_removed_department_supplies_parent_without_losing_other_valid_c3(self) -> None:
        source = institution_record(
            ["Department of Cardiology, Alpha University, London, UK",
             "Beta Institute, Boston, USA"],
            ["Department of Cardiology; Beta Institute"],
        )
        self.assertEqual(set(organization_terms(source)), {"Alpha University", "Beta Institute"})

    def test_department_and_division_abbreviations_match_the_same_address_unit(self) -> None:
        for saved, leading in (
            ("Department of Cardiology", "Dept of Cardiology"),
            ("Dept. of Cardiology", "Department of Cardiology"),
            ("Division of Medicine", "Div of Medicine"),
            ("Div. of Medicine", "Division of Medicine"),
        ):
            with self.subTest(saved=saved, leading=leading):
                source = institution_record(
                    [f"{leading}, Alpha University, London, UK"], [saved])
                self.assertEqual(organization_terms(source), ["Alpha University"])

    def test_missing_parent_is_not_guessed_from_city_or_country(self) -> None:
        for institutions in (None, ["Department of Cardiology"]):
            with self.subTest(institutions=institutions):
                source = institution_record(
                    ["Department of Cardiology, London, UK"], institutions)
                self.assertEqual(organization_terms(source), [])

    def test_generic_school_with_explicit_university_resolves_to_parent(self) -> None:
        source = institution_record(
            ["School of Medicine, Alpha University, London, UK"],
            ["School of Medicine; Alpha University"],
        )
        self.assertEqual(organization_terms(source), ["Alpha University"])

    def test_named_medical_school_and_government_department_are_retained(self) -> None:
        names = ["Harvard Medical School", "US Department of Veterans Affairs",
                 "University College London", "Fred Hutchinson Cancer Center",
                 "College of William and Mary", "School of Oriental and African Studies"]
        source = institution_record(
            [f"{name}, Boston, USA" for name in names], names)
        self.assertEqual(organization_terms(source), names)

    def test_named_state_government_and_veterans_medical_center_are_retained(self) -> None:
        names = ["Massachusetts Department of Public Health",
                 "Department of Veterans Affairs Medical Center"]
        for name in names:
            with self.subTest(name=name):
                source = institution_record([f"{name}, Boston, USA"], [name])
                self.assertEqual(organization_terms(source), [name])
                self.assertEqual(address_organization_terms(f"{name}, Boston, USA"), [name])

    def test_only_generic_units_without_address_cannot_supply_a_parent(self) -> None:
        source = institution_record([], ["Department of Cardiology; School of Medicine"])
        self.assertEqual(organization_terms(source), [])
        self.assertEqual(institution_terms(source), ["Department of Cardiology", "School of Medicine"])

    def test_existing_opaque_canonical_name_is_preserved_without_alias_expansion(self) -> None:
        source = institution_record(
            ["Dept of Cardiology, Alpha Univ, London, UK"],
            ["Canonical Alpha Organization"],
        )
        self.assertEqual(organization_terms(source), ["Canonical Alpha Organization"])

    def test_export_cleans_c3_preserves_full_addresses_identifiers_and_source(self) -> None:
        sources = [
            institution_record(
                ["[Smith, A] Department of Cardiology, Alpha University, London, UK"],
                ["Department of Cardiology; Alpha University"]),
            institution_record(
                ["[Li, B] Division of Medicine, Beta Hospital, Boston, USA"], None, 2),
        ]
        sources[0].field_provenance = {"C3": [{"source_field": "C1", "source_file": "donor.csv"}]}
        before = copy.deepcopy(sources)
        for target in ("interchange", "vosviewer"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                path = export_basic_records(Path(directory) / "library.txt", sources, "", target=target)
                text = path.read_text(encoding="utf-8")
                parsed = parse_wos_file(path).records
                self.assertEqual(len(parsed), len(sources))
                self.assertEqual(text.count("\nDI "), 2)
                self.assertEqual(text.count("\nEP "), 2)
                for original, exported in zip(sources, parsed):
                    for tag in ("TI", "UT", "DI", "BP", "EP", "AU", "PY"):
                        self.assertEqual(exported.values(tag), original.values(tag), tag)
                    self.assertEqual(
                        [value.rstrip(" .;") for value in record_address_terms(exported)],
                        [value.rstrip(" .;") for value in record_address_terms(original)],
                    )
                self.assertEqual(institution_terms(parsed[0]), ["Alpha University"])
                self.assertEqual(institution_terms(parsed[1]), ["Beta Hospital"])
                self.assertIn("Department of Cardiology", text)
                self.assertIn("Division of Medicine", text)
                self.assertEqual(sources, before)


if __name__ == "__main__":
    unittest.main()
