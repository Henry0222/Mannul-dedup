"""Offline, source-backed validation without writing an existing workspace."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .address_fields import institution_address_terms, record_address_terms
from .basic_export import export_basic_records
from .bibliometrics import terms_for_record
from .dedupe_review import apply_review, auto_review_run, new_run
from .institution_fields import institution_terms
from .project_workspace import active_records, record_from_json, record_key
from .source_import import import_one
from .vocabulary import _compile, _key, merge_vocabulary
from .vos_network import build_vos_network
from .wos import parse_wos_file


def _write_json(path: Path, data) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def run_integrity_validation(project_path: str | Path, output_dir: str | Path) -> dict:
    project_path, output_dir = Path(project_path).resolve(), Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise FileExistsError("验证目录必须为空；保留既有结果并另选目录。")
    project_bytes = project_path.read_bytes()
    project = json.loads(project_bytes.decode("utf-8-sig"))
    untouched_project = copy.deepcopy(project)
    protected_paths = {project_path, *(Path(path) for path in project["files"] if Path(path).is_file())}
    protected = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in protected_paths}
    original_records = [record_from_json(row) for row in project["records"]]
    normalized, report = merge_vocabulary(original_records, {
        **project["vocabulary_spec"], "autoKeywordVariants": project.get("auto_keyword", True)})
    retained = active_records(project, normalized)
    assert len(original_records) == 737 and len(retained) == 504

    converted_path = next(Path(path) for path in project["files"] if Path(path).name == "download_scopus_437_citespace.txt")
    csv_path = next(Path(path) for path in project["files"] if Path(path).suffix.casefold() == ".csv")
    converted, converted_summary, _ = import_one(converted_path)
    csv_records, csv_summary, _ = import_one(csv_path)
    assert len(converted) == len(csv_records) == 437
    assert converted_summary.source == csv_summary.source == "scopus"
    clean = lambda values: [re.sub(r"\s+", " ", value).strip() for value in values]
    address_matches = 0
    for converted_row, csv_row in zip(converted, csv_records):
        assert clean([converted_row.title]) == clean([csv_row.title])
        if clean(record_address_terms(converted_row)) == clean(record_address_terms(csv_row)):
            address_matches += 1
    assert address_matches == 437, address_matches
    assert all(len(row.values(tag)) <= 1 for row in converted for tag in ("DI", "EP"))
    assert all(not any(value.startswith("URL ") for value in row.values(tag))
               for row in original_records for tag in ("DI", "EP", "PM", "OA"))

    explicit_organizations = _compile(project["vocabulary_spec"]).get("organizations", ({}, set()))[0]
    checked_organization_variants = 0
    for before, after in zip(original_records, normalized):
        before_terms = [*institution_terms(before), *institution_address_terms(before)]
        after_terms = {_key(value) for value in [*institution_terms(after), *institution_address_terms(after)]}
        for term in before_terms:
            if _key(term) in explicit_organizations:
                assert _key(explicit_organizations[_key(term)]) in after_terms, (before.source_index, term)
                checked_organization_variants += 1
    author = next(row for row in normalized if row.source_kind == "wos" and row.source_index == 183)
    assert record_key(author) not in set(project["excluded_keys"])
    assert "Xiang, Y" in author.values("AU") and "Xiang, Yang" in author.values("AF")
    assert "Xian, GY" not in author.values("AU")

    outcomes = {}
    def validate_export(name: str, rows):
        destination = output_dir / f"{name}.txt"
        assert not destination.exists()
        export_basic_records(destination, rows, "")
        reparsed = parse_wos_file(destination).records
        assert len(reparsed) == len(rows)
        assert len({row.text("UT") for row in reparsed}) == len(rows)
        for block in destination.read_text(encoding="utf-8").split("\nER\n")[:-1]:
            for tag in ("DI", "EP", "C1", "C3"):
                assert sum(line.startswith(tag + " ") for line in block.splitlines()) <= 1
        for before, after in zip(rows, reparsed):
            for tag in ("DI", "EP", "AU", "AF"):
                assert before.values(tag) == after.values(tag), (name, tag, before.source_index)
            assert before.source_kind == after.source_kind
            for dimension in ("countries", "institutions"):
                assert set(terms_for_record(before, dimension)) == set(terms_for_record(after, dimension))
        graphs = {}
        for kind in ("countries", "institutions"):
            graph = build_vos_network(rows, kind, min_occurrences=2, max_items=300)
            roundtrip = build_vos_network(reparsed, kind, min_occurrences=2, max_items=300)
            assert graph["network"] == roundtrip["network"], (name, kind)
            _write_json(output_dir / f"{name}_{kind}.json", graph)
            network = graph["network"]
            graphs[kind] = {"nodes": len(network["items"]), "links": len(network["links"]),
                "documents_with_multiple_terms": sum(len(terms_for_record(row, kind)) > 1 for row in rows),
                "missing_documents": sum(not terms_for_record(row, kind) for row in rows),
                "roundtrip_network_equal": True}
        outcomes[name] = {"records": len(rows), "graphs": graphs,
            "multiple_DI": sum(len(row.values("DI")) > 1 for row in reparsed),
            "multiple_EP": sum(len(row.values("EP")) > 1 for row in reparsed)}

    validate_export("fixed_current_504", retained)
    copied_project = copy.deepcopy(project)
    extra_review = new_run(retained, "quick")
    added, conflicts = auto_review_run(extra_review, retained)
    assert added == 6 and conflicts == 0
    apply_review(copied_project, extra_review)
    copied_project["runs"].append(extra_review)
    deduplicated_copy = active_records(copied_project, normalized)
    assert len(deduplicated_copy) == 498
    validate_export("fixed_deduplicated_copy_498", deduplicated_copy)
    _write_json(output_dir / "duplicate_copy_review.json", extra_review)
    _write_json(output_dir / "blocked_author_rules.json", report["rejected_author_pairs"])
    _write_json(output_dir / "affiliation_provenance.json", {
        record_key(row): {"title": row.title, "fields": row.field_provenance}
        for row in deduplicated_copy if row.field_provenance})
    assert project == untouched_project
    assert project_path.read_bytes() == project_bytes
    for filename, original_sha in protected.items():
        assert hashlib.sha256(Path(filename).read_bytes()).hexdigest() == original_sha
    result = {"timestamp": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "project": project["name"], "project_path": str(project_path),
        "original_records": len(original_records), "original_review_retained": len(retained),
        "source_kinds": dict(Counter(row.source_kind for row in original_records)),
        "CSV_conversion_address_matches": address_matches,
        "Scopus_cross_country_documents": sum(len(terms_for_record(row, "countries")) > 1 for row in converted),
        "CSV_direct_import_records": len(csv_records), "blocked_author_pairs": len(report["rejected_author_pairs"]),
        "checked_explicit_organization_occurrences": checked_organization_variants,
        "author_surname_preserved": True, "copy_extra_duplicates": added,
        "network_parameters": {"min_occurrences": 2, "max_items": 300},
        "exports": outcomes, "original_project_and_files_unchanged": True,
        "protected_sha256": protected,
        "scope": "Actual source-backed local import/merge/export/network validation; external desktop UI excluded"}
    _write_json(output_dir / "validation.json", result)
    _write_json(output_dir / "manifest.json", {path.name: {"bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in output_dir.iterdir() if path.is_file()})
    return result
