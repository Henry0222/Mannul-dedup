from __future__ import annotations

import copy
import csv
import io
import tempfile
import unittest
from pathlib import Path

from wos_filter.basic_export import export_basic_records
from wos_filter.exporter import record_to_row
from wos_filter.models import Classification, WosRecord
from wos_filter.source_import import import_one
from wos_filter.project_workspace import active_records, record_from_json, record_key, record_to_json, resolved_file_results
from wos_filter.wos import WosParseError, _parse_record_block, build_citespace_text, parse_wos_file
from wos_filter.bibliometrics import terms_for_record


class InterchangeIntegrityTests(unittest.TestCase):
    def roundtrip(self, records):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "download.txt"
            text = build_citespace_text("", records)
            path.write_text(text, encoding="utf-8")
            return text, parse_wos_file(path).records

    def test_url_extension_is_separate_from_doi_and_end_page(self):
        for tag, value in (("DI", "10.1000/a"), ("EP", "295"), ("PM", "123"), ("OA", "Open Access")):
            record = _parse_record_block(["PT J", "TI Example", f"{tag} {value}",
                "URL https://www.scopus.com/item/123", "DB Scopus", "ER"], "scopus.txt", 1)
            self.assertEqual(record.values(tag), [value])
            self.assertEqual(record.values("UR"), ["https://www.scopus.com/item/123"])
            self.assertEqual(record.source_kind, "scopus")
            text, _ = self.roundtrip([record])
            self.assertEqual(sum(s.startswith(tag + " ") for s in text.splitlines()), 1)

    def test_unknown_extended_tag_and_unindented_text_do_not_pollute_scalar(self):
        record = _parse_record_block(["PT J", "TI Example", "DI 10.1000/a",
            "EXTRA preserved extension", "EP 295", "unrecognized metadata", "ER"], "x", 1)
        self.assertEqual(record.values("DI"), ["10.1000/a"])
        self.assertEqual(record.values("EP"), ["295"])
        self.assertIn("EXTRA preserved extension", record.values("N1"))
        self.assertIn("unrecognized metadata", record.values("N1"))

    def test_scalar_identical_values_collapse_but_conflicts_refuse_export(self):
        record = WosRecord({"DI": ["10.1000/a", "https://doi.org/10.1000/A"],
                            "EP": ["295", "295"]}, "", "x", 1)
        text, _ = self.roundtrip([record])
        self.assertEqual(text.count("\nDI "), 1)
        self.assertEqual(text.count("\nEP "), 1)
        for tag in ("DI", "EP"):
            record.fields[tag] = ["10.1000/a", "10.1000/b"] if tag == "DI" else ["295", "296"]
            with self.assertRaisesRegex(WosParseError, tag):
                build_citespace_text("", [record])
            record.fields[tag] = ["10.1000/a"] if tag == "DI" else ["295"]

    def test_plos_article_and_peer_review_dois_export_article_doi_with_audit(self):
        article = "10.1371/journal.pmed.1003374"
        source_dois = [f"{article}; {article}.r001;", f"{article}.r002; {article}.r003;",
                       f"{article}.r004; {article}.r005"]
        record = WosRecord({"TI": ["PLOS paper"], "DI": source_dois}, "", "savedrecs.txt", 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "download.txt"
            export_basic_records(path, [record], "")
            self.assertEqual(parse_wos_file(path).records[0].values("DI"), [article])
        audit = {}
        build_citespace_text("", [record], audit=audit)
        self.assertEqual(audit["records"][0]["DOI_repair"]["source_DI"], source_dois)
        self.assertEqual(audit["records"][0]["DOI_repair"]["exported_DI"], article)
        self.assertEqual(record.values("DI"), source_dois)
        result = Classification(record.record_id, "relevant", 1., "")
        self.assertEqual(record_to_row(record, result)["DOI"], article)

        record.fields["DI"] = [f"{article}.r001"]
        self.assertEqual(self.roundtrip([record])[1][0].values("DI"), [f"{article}.r001"])
        record.fields["DI"] = [article, "10.1371/journal.pmed.1000001.r001"]
        with self.assertRaisesRegex(WosParseError, "DI"):
            build_citespace_text("", [record])

    def test_legacy_project_repaired_on_copy_without_source_access(self):
        raw = ("PT J\nTI Example\nC1 Alpha University, Beijing, China\n"
               "   Beta University, London, UK\nDI 10.1000/a\nURL https://example.org/item\nDB Scopus\nER")
        legacy = {"fields": {"TI": ["Example"], "C1": ["Alpha University, Beijing, China Beta University, London, UK"],
                  "DI": ["10.1000/a", "URL https://example.org/item"], "DB": ["Scopus"]},
                  "raw_block": raw, "source_file": "missing-source.txt", "source_index": 1}
        before = copy.deepcopy(legacy)
        record = record_from_json(legacy)
        self.assertEqual(legacy, before)
        self.assertEqual(record.values("DI"), ["10.1000/a"])
        self.assertEqual(len(record.values("C1")), 2)
        self.assertEqual(set(terms_for_record(record, "countries")), {"China", "United Kingdom"})
        self.assertEqual(record.source_kind, "scopus")

    def test_export_legacy_contamination_repairs_copy_and_preserves_url(self):
        record = WosRecord({"TI": ["Example"], "EP": ["295", "URL https://example.org/item"]}, "", "x", 1)
        before = copy.deepcopy(record)
        text, rows = self.roundtrip([record])
        self.assertEqual(record, before)
        self.assertEqual(rows[0].values("EP"), ["295"])
        self.assertEqual(rows[0].values("UR"), ["https://example.org/item"])
        self.assertNotIn("EP URL", text)

    def test_c1_and_c3_single_tag_export_preserves_cooccurrence(self):
        record = WosRecord({"C1": ["Alpha University, Beijing, China", "Beta University, London, UK"],
            "C3": ["Alpha University", "Beta University"]}, "", "x", 1)
        text, rows = self.roundtrip([record])
        self.assertEqual(sum(s.startswith("C1 ") for s in text.splitlines()), 1)
        self.assertEqual(sum(s.startswith("C3 ") for s in text.splitlines()), 1)
        for dimension in ("countries", "institutions"):
            self.assertEqual(set(terms_for_record(record, dimension)), set(terms_for_record(rows[0], dimension)))
        # bibliometrix isi2df flattens C1 and supplies its own separator after
        # periods. Appending ';' here corrupts VOSviewer's country labels.
        c1_lines = [line[3:] for line in text.splitlines() if line.startswith("C1 ")
                    or line.startswith("   Alpha University") or line.startswith("   Beta University")]
        self.assertIn("China. Beta University", " ".join(c1_lines))
        self.assertNotIn(".;", " ".join(c1_lines))

    def test_scopus_physical_addresses_without_country_are_retained(self):
        record = _parse_record_block(["PT J", "TI Example", "C1 Alpha University, Beijing, China",
            "   Department of Psychology, Maryland", "   Beta University, London, UK",
            "DB Scopus", "ER"], "x", 1)
        self.assertEqual(len(record.values("C1")), 3)
        self.assertNotIn("Maryland", terms_for_record(record, "countries"))

    def import_csv(self, values):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scopus.csv"
            handle = io.StringIO()
            writer = csv.DictWriter(handle, fieldnames=list(values))
            writer.writeheader()
            writer.writerow(values)
            path.write_text(handle.getvalue(), encoding="utf-8")
            return import_one(path)[0][0]

    def test_scopus_large_references_and_affiliations_columns(self):
        row = self.import_csv({"Title": "Example", "Authors": "Li, A; Smith, B",
            "Affiliations": "Alpha University, Beijing, China; Beta University, London, UK",
            "Authors with affiliations": "Wrong, X., Incorrect institution, London, UK",
            "References": "R" * 160000, "Page end": "295"})
        self.assertEqual(len(row.text("CR")), 160000)
        self.assertEqual(set(terms_for_record(row, "institutions")), {"Alpha University", "Beta University"})
        self.assertEqual(row.values("EP"), ["295"])

    def test_scopus_author_affiliation_fallback_removes_name_prefix(self):
        row = self.import_csv({"Title": "Example", "Authors": "Li, A; Smith, B",
            "Authors with affiliations": "Li, A., Alpha University, Beijing, China; Smith, B., Beta University, London, UK"})
        self.assertEqual(set(terms_for_record(row, "institutions")), {"Alpha University", "Beta University"})
        row = self.import_csv({"Title": "Example", "Authors": "Li, A.; Smith, B.",
            "Authors with affiliations": "Li A., Alpha University, Beijing, China; Smith B., Beta University, London, UK"})
        self.assertEqual(set(terms_for_record(row, "institutions")), {"Alpha University", "Beta University"})
        self.assertIn("C1 Alpha University", row.raw_block)

    def test_database_identity_roundtrip_without_accession(self):
        for source, accession in (("pubmed", "PUBMED:123"), ("scopus", ""), ("cnki", "")):
            row = WosRecord({"TI": ["Example"], "DI": ["10.1000/a"]}, "", "x", 1, source_kind=source)
            if accession:
                row.fields["UT"] = [accession]
            _, rows = self.roundtrip([row])
            self.assertEqual(rows[0].source_kind, source)

    def test_database_identity_in_converted_tagged_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "converted.txt"
            path.write_text("FN Clarivate Web of Science\nVR 1.0\nPT J\nTI Example\nDB Scopus\nER\nEF\n", encoding="utf-8")
            records, summary, _ = import_one(path)
        self.assertEqual((records[0].source_kind, summary.source), ("scopus", "scopus"))

    def test_recovered_source_summary_does_not_rewrite_project_metadata(self):
        project = {"file_results": [{"path": "converted.txt", "source": "wos", "success": 1}]}
        before = copy.deepcopy(project)
        rows = [WosRecord({}, "", "converted.txt", 1, source_kind="scopus")]
        self.assertEqual(resolved_file_results(project, rows)[0]["source"], "scopus")
        self.assertEqual(project, before)

    def test_approved_duplicate_addresses_are_enriched_without_mutation(self):
        rows = [WosRecord({"TI": ["Same"], "C1": ["Alpha University, Beijing, China"],
                           "C3": ["Alpha University"]}, "", "wos.txt", 1),
                WosRecord({"TI": ["Same"], "C1": ["Beta University, London, UK"]}, "", "scopus.csv", 1, source_kind="scopus")]
        keys = [record_key(row) for row in rows]
        project = {"excluded_keys": [keys[1]], "runs": [{"applied": True, "groups": [
            {"status": "deduped", "primary": keys[0], "record_keys": keys}]}]}
        original = copy.deepcopy((project, rows))
        retained = active_records(project, rows)
        self.assertEqual((project, rows), original)
        self.assertEqual(set(terms_for_record(retained[0], "countries")), {"China", "United Kingdom"})
        self.assertEqual(set(terms_for_record(retained[0], "institutions")), {"Alpha University", "Beta University"})
        provenance = retained[0].field_provenance["C3"][0]
        self.assertEqual(provenance["source_field"], "C1")
        self.assertEqual(provenance["source_file"], "scopus.csv")
        self.assertEqual(record_from_json(record_to_json(retained[0])).field_provenance, retained[0].field_provenance)

    def test_unreviewed_and_ignored_duplicates_do_not_enrich(self):
        rows = [WosRecord({"C1": ["Alpha University, Beijing, China"]}, "", "a", 1),
                WosRecord({"C1": ["Beta University, London, UK"]}, "", "b", 1)]
        keys = [record_key(row) for row in rows]
        for applied, status in ((False, "deduped"), (True, "ignored")):
            project = {"excluded_keys": [keys[1]], "runs": [{"applied": applied, "groups": [
                {"status": status, "primary": keys[0], "record_keys": keys}]}]}
            self.assertEqual(active_records(project, rows)[0].values("C1"), rows[0].values("C1"))

    def test_enrichment_does_not_shadow_primary_institution_or_country(self):
        for primary_co, donor_co in ((["China"], []), ([], ["USA"]), ([], [])):
            rows = [WosRecord({"C1": ["Alpha University, Beijing, China"], "CO": primary_co}, "", "a", 1),
                    WosRecord({"C1": ["Beta University, Boston, USA"], "CO": donor_co}, "", "b", 1)]
            keys = [record_key(row) for row in rows]
            project = {"excluded_keys": [keys[1]], "runs": [{"applied": True, "groups": [
                {"status": "deduped", "primary": keys[0], "record_keys": keys}]}]}
            result = active_records(project, rows)[0]
            self.assertEqual(set(terms_for_record(result, "institutions")), {"Alpha University", "Beta University"})
            self.assertEqual(set(terms_for_record(result, "countries")), {"China", "USA"})

    def test_incomplete_first_address_survives_export_roundtrip(self):
        row = WosRecord({"UT": ["WOS:1"], "C1": ["Alpha University, Austin", "Beta University, Boston, USA"]}, "", "x", 1)
        text, parsed = self.roundtrip([row])
        self.assertEqual([value.rstrip(" .") for value in parsed[0].values("C1")], row.values("C1"))


if __name__ == "__main__":
    unittest.main()
