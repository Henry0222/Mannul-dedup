from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from .models import DuplicateEntry, ParsedWos, WosRecord, copy_metadata
from .institution_fields import organization_terms
from .address_fields import (_country_span, join_address_continuations,
                             record_address_terms, raw_field_groups)
from .bibliography_fields import (exported_field_digest, original_bibliography_provenance,
                                  prepare_bibliography_records)


FIELD_RE = re.compile(r"^([A-Z0-9]{2})(?: |$)(.*)$")
EXTENDED_FIELD_RE = re.compile(r"^([A-Z][A-Z0-9]{2,})(?: |$)(.*)$")


class WosParseError(ValueError):
    pass


def read_text_safely(path: str | Path) -> str:
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    candidates = ("utf-8-sig", "gb18030", "cp1252")
    for encoding in candidates:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_wos_file(path: str | Path) -> ParsedWos:
    source = str(Path(path).resolve())
    text = read_text_safely(source).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    records: list[WosRecord] = []
    warnings: list[str] = []
    header_lines: list[str] = []
    block: list[str] = []
    in_record = False
    first_record_seen = False

    for line_no, line in enumerate(lines, start=1):
        if not in_record and line.startswith("PT "):
            in_record = True
            first_record_seen = True
            block = [line]
            continue

        if in_record:
            block.append(line)
            if line == "ER" or line.startswith("ER "):
                record = _parse_record_block(block, source, len(records) + 1)
                records.append(record)
                block = []
                in_record = False
            continue

        if not first_record_seen and not line.startswith("EF"):
            header_lines.append(line)

    if block:
        warnings.append(f"{Path(source).name}：最后一条记录缺少 ER，已按现有内容读取。")
        records.append(_parse_record_block(block, source, len(records) + 1))

    if not records:
        raise WosParseError(f"{Path(source).name} 中没有找到以 PT 开始的 WOS 记录。")

    if not any(record.text("CR") for record in records):
        warnings.append(f"{Path(source).name}：没有检测到 CR 引用字段，CiteSpace 引用分析会受限。")
    missing_titles = sum(not record.title for record in records)
    if missing_titles:
        warnings.append(f"{Path(source).name}：有 {missing_titles} 条记录缺少题名 TI。")

    header = "\n".join(header_lines).strip()
    return ParsedWos(records=records, header=header, warnings=warnings)


def parse_many(paths: list[str]) -> ParsedWos:
    all_records: list[WosRecord] = []
    warnings: list[str] = []
    header = ""
    for path in paths:
        parsed = parse_wos_file(path)
        if not header and parsed.header:
            header = parsed.header
        all_records.extend(parsed.records)
        warnings.extend(parsed.warnings)
    if not header:
        header = "FN Clarivate Web of Science\nVR 1.0"
    return ParsedWos(records=all_records, header=header, warnings=warnings)


def _parse_record_block(lines: list[str], source_file: str, index: int) -> WosRecord:
    fields: dict[str, list[str]] = {}
    current_tag = ""
    for line in lines:
        extension = EXTENDED_FIELD_RE.match(line)
        if extension:
            name, value = extension.groups()
            tag = "UR" if name == "URL" else "N1"
            fields.setdefault(tag, []).append(value.strip() if name == "URL" else line.strip())
            current_tag = ""
            continue
        match = FIELD_RE.match(line)
        if match:
            tag, value = match.groups()
            if tag in {"ER", "EF"}:
                current_tag = ""
                continue
            fields.setdefault(tag, []).append(value.strip())
            current_tag = tag
        elif line.startswith("   ") and current_tag:
            continuation = line[3:].strip()
            if current_tag in {"TI", "SO", "AB", "C3", "RP", "FX", "FU"} and fields[current_tag]:
                fields[current_tag][-1] = (fields[current_tag][-1] + " " + continuation).strip()
            else:
                fields[current_tag].append(continuation)
        elif line.strip() and current_tag:
            if current_tag in {"TI", "SO", "AB", "C1", "C3", "RP", "FX", "FU", "CR"}:
                fields[current_tag].append(line.strip())
            else:
                fields.setdefault("N1", []).append(line.strip())
                current_tag = ""
    raw_block = "\n".join(lines).strip("\n")
    if not raw_block.rstrip().endswith("ER"):
        raw_block = raw_block.rstrip() + "\nER"
    if fields.get("C1"):
        independent = (" ".join(fields.get("DB", [])).strip().casefold() == "scopus"
                       or " ".join(fields.get("UT", [])).upper().startswith("SCOPUS:"))
        fields["C1"] = [address for group in raw_field_groups(raw_block, "C1")
                        for address in join_address_continuations(group, independent_lines=independent)]
    record = WosRecord(fields=fields, raw_block=raw_block, source_file=source_file, source_index=index)
    record = repair_interchange_record(record)
    record.field_provenance = original_bibliography_provenance(record)
    return record


def repair_interchange_record(record: WosRecord) -> WosRecord:
    """Repair legacy interchange artifacts on a copy, retaining source identity.

    Project JSON and raw source files remain untouched. Only recognized URL
    contamination and recoverable address boundaries are changed.
    """
    fields = {tag: list(values) for tag, values in record.fields.items()}
    urls = fields.pop("URL", [])
    for tag in ("DI", "EP", "PM", "OA", "BP", "UT"):
        values = fields.get(tag, [])
        clean = []
        for value in values:
            if value.strip().startswith("URL "):
                urls.append(value.strip()[4:].strip())
            else:
                clean.append(value)
        if values:
            fields[tag] = clean
    if urls:
        fields["UR"] = list(dict.fromkeys([*fields.get("UR", []), *urls]))
    addresses = record_address_terms(record)
    if addresses:
        fields["C1"] = addresses
    source = record.source_kind
    database = " ".join(fields.get("DB", [])).casefold()
    accession = " ".join(fields.get("UT", [])).casefold()
    source_aliases = {name: name for name in ("scopus", "pubmed", "cnki", "wanfang", "cqvip", "yiigle",
                                               "ris", "bibtex", "refworks", "sciencedirect")}
    if source == "wos":
        source = source_aliases.get(database.strip(), source)
        if accession.startswith("scopus:"):
            source = "scopus"
        elif accession.startswith("pubmed:"):
            source = "pubmed"
    return WosRecord(fields, record.raw_block, record.source_file, record.source_index,
                     source_kind=source, source_format=record.source_format, internal_id=record.internal_id,
                     field_provenance=copy_metadata(record.field_provenance))


def normalize_doi(value: str) -> str:
    doi = value.strip().casefold()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "doi "):
        if doi.startswith(prefix):
            doi = doi[len(prefix):]
    return doi.strip().rstrip(".")


_PLOS_DOI_RE = re.compile(r"(10\.1371/journal\.[a-z]+\.\d+)(\.r\d{3})?")


def plos_article_doi(values: list[str]) -> str | None:
    """Select the explicitly listed article DOI from a PLOS peer-review bundle."""
    if len(values) == 1 and ";" not in values[0] and "；" not in values[0]:
        return None
    dois = {normalize_doi(part) for value in values for part in re.split(r"[;；]", value)
            if part.strip()}
    if len(dois) < 2:
        return None
    matches = [_PLOS_DOI_RE.fullmatch(doi) for doi in dois]
    if not all(matches):
        return None
    bases = {match[1] for match in matches}
    if len(bases) == 1:
        base = bases.pop()
        if base in dois:
            return base
    return None


def normalize_title(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(ch for ch in normalized if ch.isalnum())


def deduplicate(records: list[WosRecord]) -> tuple[list[WosRecord], list[DuplicateEntry]]:
    unique: list[WosRecord] = []
    logs: list[DuplicateEntry] = []
    aliases: dict[tuple[str, str], int] = {}

    for record in records:
        keys = _record_keys(record)
        matched_index = None
        matched_keys: list[tuple[str, str]] = []
        for key in keys:
            if key not in aliases:
                continue
            candidate = unique[aliases[key]]
            if key[0] == "TI+PY":
                candidate_doi = normalize_doi(candidate.text("DI"))
                incoming_doi = normalize_doi(record.text("DI"))
                if candidate_doi and incoming_doi and candidate_doi != incoming_doi:
                    continue
                first_a = _first_author(candidate)
                first_b = _first_author(record)
                if first_a and first_b and first_a != first_b:
                    continue
            matched_index = aliases[key]
            matched_keys.append(key)
            break
        if matched_index is None:
            matched_index = len(unique)
            unique.append(record)
            for key in keys:
                aliases.setdefault(key, matched_index)
            continue

        existing = unique[matched_index]
        reasons = [kind for kind, _ in matched_keys]
        reason = "+".join(dict.fromkeys(reasons)) or "标识符重复"
        if record.completeness_score() > existing.completeness_score():
            unique[matched_index] = record
            logs.append(DuplicateEntry(
                duplicate_record_id=existing.record_id,
                kept_record_id=record.record_id,
                reason=reason,
                duplicate_source=existing.source_file,
                kept_source=record.source_file,
            ))
            for key in _record_keys(existing) + keys:
                aliases.setdefault(key, matched_index)
        else:
            logs.append(DuplicateEntry(
                duplicate_record_id=record.record_id,
                kept_record_id=existing.record_id,
                reason=reason,
                duplicate_source=record.source_file,
                kept_source=existing.source_file,
            ))
            for key in keys:
                aliases.setdefault(key, matched_index)
    return unique, logs


def _record_keys(record: WosRecord) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    ut = record.text("UT").strip().upper()
    doi = normalize_doi(record.text("DI"))
    title = normalize_title(record.title)
    year = record.text("PY").strip()
    if ut:
        keys.append(("UT", ut))
    if doi:
        keys.append(("DOI", doi))
    if title and year:
        keys.append(("TI+PY", f"{title}|{year}"))
    return keys


def _first_author(record: WosRecord) -> str:
    author = next(iter(record.values("AU")), "")
    surname = author.split(",", 1)[0].split(" ", 1)[0]
    return normalize_title(surname)


def find_doi_conflicts(records: list[WosRecord]) -> list[dict[str, object]]:
    """Report same-title/year candidates with different DOIs; never remove them."""
    by_title_year: dict[tuple[str, str], list[WosRecord]] = defaultdict(list)
    for record in records:
        title = normalize_title(record.title)
        year = record.text("PY").strip()
        if title and year and normalize_doi(record.text("DI")):
            by_title_year[(title, year)].append(record)
    return [
        {"title": items[0].title, "year": year,
         "record_ids": [item.record_id for item in items],
         "dois": sorted({normalize_doi(item.text("DI")) for item in items})}
        for (_, year), items in by_title_year.items()
        if len({normalize_doi(item.text("DI")) for item in items}) > 1
    ]


def build_citespace_text(header: str, records: list[WosRecord], *,
                         target: str = "interchange", audit: dict | None = None,
                         originals: list[WosRecord] | None = None) -> str:
    """Write a consistent Web of Science plain-text interchange file.

    Imported formats and edited records have different raw blocks; fields are
    the authoritative values.  WoS list fields use a tagged first item and
    three-space continuations, as in a native full-record export. Records without
    a database ID receive a local export ID: bibliometrix requires a nonempty UT
    for every record when its default duplicate removal is enabled. Records
    without CR or NR receive a zero exported-reference count to terminate
    CiteSpace's multiline fields before publication metadata.
    """
    if target not in {"interchange", "vosviewer"}:
        raise ValueError(f"不支持的题录导出目标：{target}")
    lines = ["FN Clarivate Analytics Web of Science", "VR 1.0"]
    original_ids = [record.text("UT") for record in records]
    records = [repair_interchange_record(record) for record in records]
    records, report = prepare_bibliography_records(records, originals=originals)
    output_ids = []
    for record, event in zip(records, report["records"]):
        doi_values = record.values("DI")
        if doi_values and (article_doi := plos_article_doi(doi_values)):
            record.fields["DI"] = [article_doi]
            event["DOI_repair"] = {"kind": "plos_article_and_peer_review_dois",
                                   "source_DI": doi_values, "exported_DI": article_doi}
            event["export_field_sha256"]["DI"] = exported_field_digest("DI", record.values("DI"))
        organizations = organization_terms(record)
        if organizations:
            record.fields["C3"] = organizations
        else:
            record.fields.pop("C3", None)
        if record.source_kind != "wos" and not record.values("DB"):
            record.fields["DB"] = [record.source_kind]
    used_ids = {record.text("UT") for record in records if record.text("UT")}
    for record in records:
        identifier = record.text("UT")
        if not identifier:
            base = _local_export_identifier(record)
            identifier = base
            occurrence = 1
            while identifier in used_ids:
                occurrence += 1
                identifier = f"{base}-{occurrence}"
            used_ids.add(identifier)
        output_ids.append(identifier)
        lines.extend(_export_record_lines(record, identifier, target=target))
        lines.append("")
    lines.append("EF")
    report.update({"input_UT_order": original_ids, "output_UT_order": output_ids,
                   "existing_UT_order_preserved": all(not before or before == after
                       for before, after in zip(original_ids, output_ids)),
                   "output_UT_unique": len(set(output_ids)) == len(output_ids),
                   "duplicate_UT_policy": "Existing duplicate IDs are reported and retained; format conversion does not delete records."})
    if audit is not None:
        audit.update(report)
    return "\n".join(lines) + "\n"


def build_vosviewer_text(header: str, records: list[WosRecord]) -> str:
    """Write native C1 address rows for VOSviewer's bibliography reader."""
    return build_citespace_text(header, records, target="vosviewer")


def _native_address(value: str) -> str:
    """Use native WoS punctuation for every TXT export destination.

    VOSviewer reads trailing address semicolons as country text. Bibliometrix
    already splits native period-ended addresses, so no added semicolon is
    needed when its importer flattens physical continuations.
    """
    address = value.strip().rstrip(";； .。")
    span = _country_span(address, known_only=True)
    if span is not None:
        start, end = span
        prefix = address[:start].rstrip()
        tail = prefix.rsplit(",", 1)[-1].strip()
        # Postal prefixes contain a digit; a bare two-letter region is also
        # unambiguous here. Do not rewrite an arbitrary city or institution.
        region_only = re.fullmatch(r"[A-Z]{2}", tail)
        postal = re.fullmatch(r"(?=.*\d)[A-Z0-9][A-Z0-9 -]*", tail)
        if prefix and not prefix.endswith(",") and (region_only or postal):
            address = prefix + ", " + address[start:end]
    return address + "."


_EXPORT_ORDER = (
    "PT", "AU", "AF", "TI", "SO", "LA", "DT", "DE", "ID", "AB",
    "C1", "C3", "RP", "EM", "CR", "NR", "TC", "Z9", "U1", "U2",
    "PU", "PI", "PA", "SN", "EI", "J9", "JI", "PD", "PY", "VL",
    "IS", "BP", "EP", "AR", "DI", "UT", "WC", "SC", "CO",
)
_CONTINUATION_TAGS = {"AU", "AF", "BA", "BE", "BF", "CA", "GP", "CR", "RI", "OI", "C1"}
_SEMICOLON_TAGS = {"DE", "ID", "WC", "SC", "C3", "CO"}
_SINGLE_VALUE_TAGS = {"DI", "EP", "BP", "PY", "UT", "PT", "TC", "NR", "VL", "IS", "AR", "J9", "JI"}


def _local_export_identifier(record: WosRecord) -> str:
    """A content-based local ID, explicitly distinct from a real WoS accession.

    Ignore empty tags, field insertion order and source paths so exporting a
    moved source file yields the same ID. Repeated identical records are given
    occurrence suffixes by the writer so a format-only merge retains its rows.
    """
    content = {tag: record.values(tag) for tag in sorted(record.fields)
               if tag not in {"UT", "ER", "EF"} and record.values(tag)}
    payload = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "LOCAL:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _export_record_lines(record: WosRecord, identifier: str, *,
                          target: str = "interchange") -> list[str]:
    fields = record.fields if record.text("UT") else {**record.fields, "UT": [identifier]}
    if not record.values("NR") and not record.values("CR"):
        # CiteSpace 6.4.R1 does not stop DE/C3 at PY, UT, ER or PT. An NR before
        # PY terminates both loops even if AB/addresses are missing. No CR rows
        # are exported here: this is a derived export count, not an official
        # database reference count or an invented CR.
        fields = {**fields, "NR": ["0"]}
    if record.title and not record.values("SO"):
        # CiteSpace's TI loop ends at the SO tag, even when its value is empty.
        # Keep a missing journal missing, while preventing cross-record reads.
        fields = {**fields, "SO": [""]}
    ordered = [tag for tag in _EXPORT_ORDER if tag in fields]
    ordered.extend(tag for tag in fields if tag not in ordered and tag not in {"ER", "EF"})
    if "PT" not in fields:
        ordered.insert(0, "PT")
    lines: list[str] = []
    for tag in ordered:
        values = fields.get(tag, []) if tag != "PT" else (record.values("PT") or ["J"])
        if tag == "SO" and not any(value.strip() for value in values):
            lines.append("SO ")
            continue
        values = [value.strip().replace("\r", " ").replace("\n", " ") for value in values if value.strip()]
        if not values:
            continue
        if tag in _SINGLE_VALUE_TAGS:
            distinct = {}
            for value in values:
                key = normalize_doi(value) if tag == "DI" else value
                distinct.setdefault(key, value)
            if len(distinct) > 1:
                raise WosParseError(f"{record.title or record.record_id}: {tag} 含多个不同值，请核查来源后导出。")
            values = list(distinct.values())
        if tag in _SEMICOLON_TAGS:
            lines.append(f"{tag} {'; '.join(value.rstrip('; ') for value in values)}")
        elif tag == "C1":
            # Ordinary saves, format-only merges, deduplicated/AI exports and
            # the VOS shortcut share the same bibliography format.
            addresses = [_native_address(value) for value in values]
            lines.append(f"C1 {addresses[0]}")
            lines.extend(f"   {value}" for value in addresses[1:])
        elif tag in _CONTINUATION_TAGS:
            lines.append(f"{tag} {values[0]}")
            lines.extend(f"   {value}" for value in values[1:])
        else:
            lines.extend(f"{tag} {value}" for value in values)
    lines.append("ER")
    return lines
