"""Source-backed bibliography fields for interchange exports.

Analysis vocabulary is a view. Native journal names, abbreviations and WoS
reference lists remain tied to the imported record, independently of that view.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from .models import WosRecord, copy_metadata


ORIGINAL_KEY = "bibliography_original"
WOS_FIELDS = ("SO", "J9", "JI", "CR", "NR")
SCOPUS_FIELDS = ("SO", "J9", "JI", "CR")


def is_scopus(record: WosRecord) -> bool:
    accession = record.text("UT").casefold()
    return (record.source_kind == "scopus" or accession.startswith("scopus:")
            or accession.startswith("2-s2.0-") or record.text("DB").casefold() == "scopus")


def _identity(record: WosRecord) -> dict[str, str]:
    return {tag: record.text(tag) for tag in ("UT", "DI", "TI")}


def _ut(value: str) -> str:
    return re.sub(r"^(?:scopus:)+", "", value.strip(), flags=re.I).casefold()


def _title(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def _doi(value: str) -> str:
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", value.strip(), flags=re.I).casefold().rstrip(".")


def identities_agree(left: WosRecord, right: WosRecord) -> bool:
    a, b = _identity(left), _identity(right)
    if a["UT"] and b["UT"]:
        if _ut(a["UT"]) != _ut(b["UT"]):
            return False
    elif not (a["DI"] and b["DI"] and a["TI"] and b["TI"]):
        return False
    if a["DI"] and b["DI"] and _doi(a["DI"]) != _doi(b["DI"]):
        return False
    if a["TI"] and b["TI"] and _title(a["TI"]) != _title(b["TI"]):
        return False
    return True


def original_bibliography_provenance(record: WosRecord) -> dict:
    """Capture once, before vocabulary edits, including originally absent tags."""
    provenance = copy_metadata(record.field_provenance)
    if ORIGINAL_KEY not in provenance and (record.source_kind == "wos" or is_scopus(record)):
        tags = SCOPUS_FIELDS if is_scopus(record) else WOS_FIELDS
        provenance[ORIGINAL_KEY] = [{
            "kind": "imported_bibliography_snapshot", "identity": _identity(record),
            "source_file": record.source_file, "source_index": record.source_index,
            "source_format": record.source_format,
            "fields": {tag: list(record.values(tag)) for tag in tags},
        }]
    return provenance


def _journal_key(value: str) -> str:
    # Deliberately retain punctuation: similar names do not establish one journal.
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _append_provenance(record: WosRecord, tag: str, event: dict) -> None:
    entries = record.field_provenance.setdefault(tag, [])
    if event not in entries:
        entries.append(event)


def _validated_journal_value(record: WosRecord, tag: str, source_values: list[str]) -> list[str]:
    """Keep an earlier unique-journal receipt when exporting a selected subset."""
    if len(record.values(tag)) != 1 or len(source_values) != 1:
        return []
    for receipt in record.field_provenance.get(tag, []):
        if (receipt.get("kind") == "same_journal_native_wos" and receipt.get("source_UT")
                and receipt.get("value") == record.text(tag)
                and _journal_key(receipt.get("source_SO", "")) == _journal_key(source_values[0])):
            return record.values(tag)
    return []


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def exported_field_digest(tag: str, values: list[str]) -> str:
    """Digest logical values after the writer's physical-line sanitization."""
    clean = [value.strip().replace("\r", " ").replace("\n", " ")
             for value in values if value.strip()]
    if tag in {"NR", "J9", "JI"}:
        clean = list(dict.fromkeys(clean))
    return hashlib.sha256(json.dumps(clean, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def prepare_bibliography_records(records: list[WosRecord], *,
                                 originals: list[WosRecord] | None = None) -> tuple[list[WosRecord], dict]:
    """Restore only identity-checked fields on copies; never merge/drop records."""
    output = deepcopy(records)
    report = {"schema": 1, "records": [], "warnings": [], "source_sha256": {},
              "NR_definition": "Derived NR counts CR entries retained in this export; existing official WoS NR is preserved, including NR/CR mismatches.",
              "external_software_validation": "NOT_RUN"}
    explicit = defaultdict(list)
    explicit_dois = defaultdict(list)
    for record in originals or []:
        explicit[_ut(record.text("UT"))].append(record)
        if record.text("DI"):
            explicit_dois[_doi(record.text("DI"))].append(record)
    source_cache: dict[str, list[WosRecord]] = {}
    for source_text in dict.fromkeys(record.source_file for record in [*records, *(originals or [])]):
        source_path = Path(source_text)
        if source_path.is_file():
            try:
                report["source_sha256"][str(source_path.resolve())] = sha256_file(source_path)
            except OSError as error:
                report["warnings"].append({"source_file": source_text, "reason": str(error)})

    def load_source(path_text: str) -> list[WosRecord]:
        if path_text in source_cache:
            return source_cache[path_text]
        source_cache[path_text] = []
        path = Path(path_text)
        if not path.is_file():
            return []
        try:
            from .source_import import import_one
            report["source_sha256"][str(path.resolve())] = sha256_file(path)
            source_cache[path_text] = import_one(path)[0]
        except (OSError, ValueError) as error:
            report["warnings"].append({"source_file": path_text, "reason": str(error)})
        return source_cache[path_text]

    for index, record in enumerate(output, 1):
        event = {"index": index, "UT": record.text("UT"), "source_kind": record.source_kind,
                 "restored_fields": [], "derived_fields": [], "warnings": []}
        tags = SCOPUS_FIELDS if is_scopus(record) else WOS_FIELDS
        snapshot = record.field_provenance.get(ORIGINAL_KEY, [])
        authoritative = None
        candidates = explicit.get(_ut(record.text("UT")), []) if record.text("UT") else []
        if not candidates and record.text("DI") and record.title:
            candidates = explicit_dois.get(_doi(record.text("DI")), [])
        # Old project snapshots may themselves contain legacy split citations or
        # normalized journal names. Prefer the identity-checked linked original
        # whenever it is available; the per-export cache reads each file once.
        if not candidates and (record.source_kind == "wos" or is_scopus(record)):
            candidates = load_source(record.source_file)
        group = "scopus" if is_scopus(record) else record.source_kind
        matches = [candidate for candidate in candidates if identities_agree(record, candidate)
                   and group == ("scopus" if is_scopus(candidate) else candidate.source_kind)]
        if matches:
            signatures = {tuple((tag, tuple(candidate.values(tag))) for tag in tags) for candidate in matches}
            if len(signatures) == 1:
                authoritative = matches[0]
            else:
                event["warnings"].append("Source identity has conflicting bibliography fields; retained current values.")
        elif candidates:
            event["warnings"].append("No unique source record passed UT/EID, DOI and title checks; retained current values.")
        baseline = None
        if authoritative is not None:
            baseline = {tag: authoritative.values(tag) for tag in tags}
            source_provenance = original_bibliography_provenance(authoritative)
            # Keep unrelated review/affiliation lineage from the selected record.
            record.field_provenance = deepcopy(records[index - 1].field_provenance)
            for tag in (*tags, ORIGINAL_KEY, "SCOPUS_REFERENCES"):
                if tag in source_provenance:
                    record.field_provenance[tag] = deepcopy(source_provenance[tag])
            event["matched_source"] = {"source_file": authoritative.source_file,
                                       "source_index": authoritative.source_index,
                                       "identity": _identity(authoritative)}
        elif snapshot:
            saved = snapshot[0]
            identity = saved.get("identity", {})
            check = WosRecord({tag: [value] for tag, value in identity.items() if value}, "", "snapshot", 0)
            if identities_agree(record, check):
                baseline = saved.get("fields", {})
            else:
                event["warnings"].append("Saved source snapshot identity differs; retained current values.")
        if baseline is not None:
            for tag in tags:
                values = list(baseline.get(tag, []))
                if is_scopus(record) and tag in {"J9", "JI"} and not values:
                    values = _validated_journal_value(record, tag, baseline.get("SO", []))
                if record.values(tag) != values:
                    event["restored_fields"].append(tag)
                if values:
                    record.fields[tag] = values
                else:
                    record.fields.pop(tag, None)
        if is_scopus(record) and not record.field_provenance.get("SCOPUS_REFERENCES"):
            event["warnings"].append("Original Scopus References cell is unavailable; retained CR entry boundaries without guessing.")
        if is_scopus(record):
            reference_lineage = record.field_provenance.get("CR", [])
            event["reference_conversion"] = dict(Counter(item.get("conversion_status", "untracked")
                                                         for item in reference_lineage))
            event["raw_retention_reasons"] = dict(Counter(item.get("reason", "unspecified")
                for item in reference_lineage if item.get("conversion_status") == "raw"))
            event["Scopus_reference_source"] = deepcopy(record.field_provenance.get("SCOPUS_REFERENCES", []))
            event["reference_provenance"] = deepcopy(reference_lineage)
        record.field_provenance = original_bibliography_provenance(record)
        report["records"].append(event)

    journals = defaultdict(list)
    for record in output:
        if record.source_kind == "wos" and not is_scopus(record):
            for source in record.values("SO"):
                journals[_journal_key(source)].append(record)
    for record, event in zip(output, report["records"]):
        if is_scopus(record):
            donors = journals.get(_journal_key(record.text("SO")), [])
            for tag in ("J9", "JI"):
                if record.values(tag):
                    continue
                alternatives = defaultdict(list)
                for donor in donors:
                    if len(donor.values(tag)) == 1:
                        alternatives[_journal_key(donor.text(tag))].append(donor)
                if len(alternatives) == 1:
                    donor = next(iter(alternatives.values()))[0]
                    record.fields[tag] = [donor.text(tag)]
                    event["derived_fields"].append(tag)
                    _append_provenance(record, tag, {
                        "kind": "same_journal_native_wos", "source_file": donor.source_file,
                        "source_UT": donor.text("UT"), "source_DOI": donor.text("DI"),
                        "source_title": donor.title, "source_SO": donor.text("SO"),
                        "source_sha256": report["source_sha256"].get(str(Path(donor.source_file).resolve())),
                        "value": donor.text(tag),
                    })
                elif len(alternatives) > 1:
                    event["warnings"].append(f"Conflicting same-journal WoS {tag}; left missing.")
        references = record.values("CR")
        if is_scopus(record) or not record.values("NR"):
            old = record.values("NR")
            record.fields["NR"] = [str(len(references))]
            event["NR_status"] = "derived_exported_CR_count"
            if old != record.values("NR"):
                event["derived_fields"].append("NR")
            _append_provenance(record, "NR", {
                "kind": "derived_exported_CR_count", "value": len(references),
                "official_database_count": False,
            })
        else:
            event["NR_status"] = "preserved_source_value"
        event["NR"] = record.text("NR")
        event["CR_entries"] = len(references)
        event["export_field_sha256"] = {tag: exported_field_digest(tag, record.values(tag))
                                        for tag in WOS_FIELDS}
        if not record.values("SO"):
            event["warnings"].append("Source journal missing; only an empty SO boundary is exported.")
        if not record.values("PY"):
            event["warnings"].append("Publication year missing; no year invented.")
    report["input_records"] = len(records)
    report["output_records"] = len(output)
    report["missing_year"] = sum(not record.values("PY") for record in output)
    report["missing_source_journal"] = sum(not record.values("SO") for record in output)
    report["source_counts"] = dict(Counter(record.source_kind for record in output))
    report["warning_counts"] = dict(Counter(reason for event in report["records"]
                                            for reason in event["warnings"]))
    report["warnings"].extend({"record_index": event["index"], "UT": event["UT"], "reason": reason}
                              for event in report["records"] for reason in event["warnings"])
    return output, report
