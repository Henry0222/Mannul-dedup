from __future__ import annotations

import copy
import unittest

from wos_filter.address_fields import (
    country_address_terms, country_from_address, institution_address_terms,
    join_address_continuations, record_address_terms, replace_country_suffix,
    split_address_groups, split_address_values,
)
from wos_filter.bibliometrics import terms_for_record
from wos_filter.institution_fields import institution_terms
from wos_filter.models import WosRecord
from wos_filter.vos_network import build_vos_network


def address_record(fields: dict[str, list[str]], raw: str = "") -> WosRecord:
    return WosRecord({"TI": ["Address integrity"], "PY": ["2024"], **fields},
                     raw, "sample.txt", 1)


class AddressIntegrityTests(unittest.TestCase):
    def test_native_period_row_with_missing_country_keeps_following_institution_separate(self) -> None:
        for following in ('Beta University, Boston, USA.', 'Chester, NJ 07930, 2A North Rd., USA.'):
            with self.subTest(following=following):
                self.assertEqual(join_address_continuations(['Alpha University, Austin.', following]),
                                 ['Alpha University, Austin.', following])

    def test_period_in_wrapped_department_does_not_split_a_noninstitution_fragment(self) -> None:
        self.assertEqual(join_address_continuations([
            '[Smith, A] Alpha University, Dept.', 'Medicine, London, UK.']),
            ['[Smith, A] Alpha University, Dept. Medicine, London, UK.'])

    def test_scopus_physical_addresses_and_wos_wrapping_have_different_boundaries(self) -> None:
        self.assertEqual(join_address_continuations([
            "Alpha University, Beijing, China", "Beta University, Boston, MA 02115 USA",
        ]), ["Alpha University, Beijing, China", "Beta University, Boston, MA 02115 USA"])
        self.assertEqual(join_address_continuations([
            "[Li, A; Wang, B] Alpha University, Department of", "Computer Science, Beijing, China.",
            "[Smith, C] Beta University, Boston, USA.",
        ]), ["[Li, A; Wang, B] Alpha University, Department of Computer Science, Beijing, China.",
             "[Smith, C] Beta University, Boston, USA."])

    def test_wrapped_institution_containing_country_name_is_not_an_address_end(self) -> None:
        self.assertEqual(join_address_continuations([
            "[Smith, A] University of South Africa", "Pretoria, South Africa.",
        ]), ["[Smith, A] University of South Africa Pretoria, South Africa."])
        self.assertEqual(join_address_continuations([
            "[Smith, A] Department of Medicine, University of South Africa", "Pretoria, South Africa.",
        ]), ["[Smith, A] Department of Medicine, University of South Africa Pretoria, South Africa."])

    def test_explicit_scopus_rows_preserve_addresses_without_country_or_location(self) -> None:
        parts = ["Department of Psychology, University of Texas at Austin",
                 "VA Healthcare System, CA, United States", "and",
                 "Department of Neurology, Mount Sinai, New York, New York"]
        self.assertEqual(join_address_continuations(parts, independent_lines=True), parts)
        raw = "PT J\nC1 " + "\n   ".join(parts) + "\nER"
        for identity in ({"UT": ["SCOPUS:1"]}, {"DB": ["Scopus"]}):
            with self.subTest(identity=identity):
                record = address_record({"C1": [" ".join(parts)], **identity}, raw)
                before = copy.deepcopy(record)
                self.assertEqual(record_address_terms(record), [part for part in parts if part != "and"])
                self.assertNotIn("and", institution_address_terms(record))
                self.assertEqual(record, before)

    def test_inline_groups_keep_author_lists_and_separator_text(self) -> None:
        address = ("[Li, A; Wang, B] Alpha University, Beijing, China.;  "
                   "[Smith, C] Beta University, Boston, USA.  "
                   "[Lee, D] Gamma University, London, UK.")
        groups = split_address_groups(address)
        self.assertEqual("".join(groups), address)
        self.assertEqual(len(split_address_values([address])), 3)
        self.assertEqual(country_address_terms(address), ["China", "USA", "UK"])
        record = address_record({"C1": [address]})
        self.assertEqual(institution_address_terms(record),
                         ["Alpha University", "Beta University", "Gamma University"])

    def test_legacy_flattened_c1_recovers_country_and_institution_edges_without_mutation(self) -> None:
        addresses = ["Alpha University, Beijing, China", "Beta University, Boston, USA"]
        raw = "PT J\nC1 " + addresses[0] + "\n   " + addresses[1] + "\nER"
        record = address_record({"C1": [" ".join(addresses)]}, raw)
        before = copy.deepcopy(record)
        self.assertEqual(record_address_terms(record), addresses)
        self.assertEqual(terms_for_record(record, "countries"), ["China", "USA"])
        self.assertEqual(terms_for_record(record, "institutions"),
                         ["Alpha University", "Beta University"])
        for kind in ("countries", "institutions"):
            data = build_vos_network([record], kind, min_occurrences=1)
            self.assertEqual(len(data["network"]["items"]), 2)
            self.assertEqual(len(data["network"]["links"]), 1)
        self.assertEqual(record, before)

    def test_legacy_wrapped_c1_does_not_create_institution_fragments(self) -> None:
        physical = ["[Li, A] Alpha University, Department of", "Medicine, Beijing, China.",
                    "[Smith, B] Beta University, Boston, USA."]
        raw = "PT J\nC1 " + "\n   ".join(physical) + "\nER"
        record = address_record({"C1": physical}, raw)
        self.assertEqual(institution_address_terms(record), ["Alpha University", "Beta University"])

    def test_c1_edits_and_explicit_removal_are_authoritative_over_old_raw(self) -> None:
        raw = "PT J\nC1 [Li, A] Old University, Beijing, China.\nER"
        record = address_record({"C1": ["[Li, A] New University, Beijing, China."]}, raw)
        self.assertEqual(institution_address_terms(record), ["New University"])
        record.fields["C1"] = ["[Li, A] OLD UNIVERSITY, Beijing, China."]
        self.assertEqual(institution_address_terms(record), ["OLD UNIVERSITY"])
        record.fields["C1"] = []
        self.assertEqual(record_address_terms(record), [])

    def test_country_suffix_ignores_state_postal_text_and_preserves_it_when_replaced(self) -> None:
        addresses = ["State University, Boston, MA 02115 USA.",
                     "State University, Los Angeles, CA USA.",
                     "State University, Boston, MA 02115, USA."]
        for address in addresses:
            with self.subTest(address=address):
                self.assertEqual(country_from_address(address), "USA")
                self.assertEqual(replace_country_suffix(address, {"usa": "United States"}),
                                 address.replace("USA", "United States"))
        self.assertEqual(country_from_address("Alpha University, Toronto, ON M5G 2M9, Canada."), "Canada")
        self.assertEqual(country_from_address("Queens University, Belfast, North Ireland."), "North Ireland")
        self.assertEqual(country_from_address("University, Abidjan, Cote Ivoire."), "Cote Ivoire")
        self.assertEqual(country_from_address("Alpha University, Boston, United  States."), "United  States")
        self.assertEqual(country_from_address("Alpha University, Cambridge, U.K."), "U.K")
        self.assertEqual(country_from_address("Alpha University, State, someone@example.org"), "")
        self.assertEqual(replace_country_suffix("Alpha University, Boston, MA 02115 USA.",
                                               {"ma 02115 usa": "United States"}),
                         "Alpha University, Boston, MA 02115 United States.")

    def test_state_only_tails_are_missing_countries_and_do_not_create_geographic_nodes(self) -> None:
        for suffix in ("Maryland", "New York", "Massachusetts", "MA", "CA", "MD", "NY"):
            with self.subTest(suffix=suffix):
                address = "Department of Neurology, State University, " + suffix
                self.assertEqual(country_from_address(address), "")
                self.assertEqual(terms_for_record(address_record({"C1": [address]}), "countries"), [])
        for suffix, expected in (("MA USA", "USA"), ("NY, China", "China"),
                                 ("MD 12345 United States", "United States")):
            with self.subTest(suffix=suffix):
                self.assertEqual(country_from_address("Alpha University, " + suffix), expected)
        # Unknown user canonical names remain supported without a global allowlist.
        self.assertEqual(country_from_address("Alpha University, Custom Country"), "Custom Country")

    def test_country_suffix_supports_punctuated_rules_and_does_not_replace_institution_text(self) -> None:
        address = "China University, Boston, MA 02115 USA. "
        self.assertEqual(replace_country_suffix(address, {"china": "Other"}), address)
        self.assertEqual(replace_country_suffix("Alpha Univ, Beijing, Peoples R China.",
                                               {"peoples r china.": "China"}),
                         "Alpha Univ, Beijing, China.")

    def test_c3_legacy_wrapping_is_recovered_but_normalized_fields_are_kept(self) -> None:
        raw = "PT J\nC3 Alpha University; University of\n   North Carolina; Old Univ\nER"
        legacy = address_record({"C3": ["Alpha University; University of", "North Carolina; Old Univ"]}, raw)
        self.assertEqual(institution_terms(legacy),
                         ["Alpha University", "University of North Carolina", "Old Univ"])
        edited = address_record({"C3": ["Alpha University", "University of North Carolina", "New University"]}, raw)
        self.assertEqual(institution_terms(edited),
                         ["Alpha University", "University of North Carolina", "New University"])

    def test_author_brackets_semicolon_addresses_and_c3_keep_full_count_once_per_paper(self) -> None:
        record = address_record({"C1": [
            "[Li, A; Wang, B] Alpha University, Beijing, China; "
            "[Smith, C] Beta University, Boston, USA; "
            "[Chen, D] Alpha University, Beijing, China"],
            "C3": ["Canonical Alpha; Canonical Beta; Canonical Alpha"]})
        self.assertEqual(terms_for_record(record, "countries"), ["China", "USA"])
        self.assertEqual(terms_for_record(record, "institutions"), ["Canonical Alpha", "Canonical Beta"])


if __name__ == "__main__":
    unittest.main()
