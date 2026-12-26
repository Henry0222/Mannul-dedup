"""Repair only C3 in a WoS text copy, leaving all other source lines intact."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wos_filter.address_fields import record_address_terms
from wos_filter.institution_fields import (
    address_organization_terms, institution_terms, is_organization_subunit,
    organization_terms,
)
from wos_filter.wos import parse_wos_file


def without_c3(lines: list[str]) -> list[str]:
    output = []
    in_c3 = False
    for line in lines:
        if line.startswith("C3 "):
            in_c3 = True
            continue
        if in_c3 and line.startswith("   "):
            continue
        in_c3 = False
        output.append(line)
    return output


def repair(source: Path, destination: Path, conflicts: Path | None = None) -> dict:
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite {destination}")
    for companion in (destination.with_suffix(".audit.json"), destination.with_suffix(".changes.csv")):
        if companion.exists():
            raise FileExistsError(companion)
    raw = source.read_bytes()
    # Bibliographic TXT output is UTF-8. Refuse unexpected encoding rather than
    # recode unrelated fields in a C3-only repair.
    text = raw.decode("utf-8-sig")
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    parsed = parse_wos_file(source)
    lines = text.splitlines(keepends=True)
    ending = "\r\n" if "\r\n" in text else "\n"
    output: list[str] = []
    record_number = 0
    current = None
    emitted = False
    last_tag = ""
    changes = []
    unresolved = []
    for line in lines:
        if line.startswith("PT "):
            current = parsed.records[record_number]
            record_number += 1
            emitted = False
        if current is not None and line.startswith("C3 "):
            last_tag = "C3"
            if not emitted:
                terms = organization_terms(current)
                if terms:
                    output.append("C3 " + "; ".join(terms) + ending)
                emitted = True
            # Skip existing C3 and its physical continuation lines below.
            continue
        if current is not None and line.startswith("   ") and emitted and last_tag == "C3":
            continue
        if re.match(r"^[A-Z0-9]{2}(?: |\r?$)", line.rstrip("\n")):
            last_tag = line[:2]
        if current is not None and line.rstrip("\r\n") == "ER":
            terms = organization_terms(current)
            if not emitted and terms:
                output.append("C3 " + "; ".join(terms) + ending)
            old = institution_terms(current)
            if old != terms:
                changes.append({"record": record_number, "UT": current.text("UT"),
                                "DI": current.text("DI"), "before": old, "after": terms,
                                "removed_units": [t for t in old if is_organization_subunit(t)]})
            for address in record_address_terms(current):
                leading = re.sub(r"^\s*\[[^\]]+\]\s*", "", address).split(",", 1)[0]
                if is_organization_subunit(leading) and not address_organization_terms(address):
                    unresolved.append({"record": record_number, "DI": current.text("DI"),
                                       "address": address})
            current = None
        output.append(line)
    assert record_number == len(parsed.records)
    assert without_c3(lines) == without_c3(output), "A non-C3 source line changed"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(bom + "".join(output).encode("utf-8"))
    repaired = parse_wos_file(destination)
    assert len(repaired.records) == len(parsed.records)
    for before, after in zip(parsed.records, repaired.records):
        assert {k: v for k, v in before.fields.items() if k != "C3"} == {
            k: v for k, v in after.fields.items() if k != "C3"}
        assert institution_terms(after) == organization_terms(before)
        assert not any(is_organization_subunit(t) for t in institution_terms(after))
    listed = []
    if conflicts:
        listed = [x.strip() for x in conflicts.read_text(encoding="utf-8-sig").split("\t") if x.strip()]
    final_terms = {t.casefold() for row in repaired.records for t in institution_terms(row)}
    assert not (set(x.casefold() for x in listed) & final_terms)
    assert source.read_bytes() == raw, "Source changed during repair"
    report = {"source": str(source), "output": str(destination),
              "source_sha256": hashlib.sha256(raw).hexdigest(),
              "output_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
              "records": len(parsed.records), "changed_records": len(changes),
              "original_C3_records": sum(bool(institution_terms(r)) for r in parsed.records),
              "repaired_C3_records": sum(bool(institution_terms(r)) for r in repaired.records),
              "removed_unit_occurrences": sum(len(c["removed_units"]) for c in changes),
              "listed_departments_checked": len(listed), "listed_departments_remaining": 0,
              "non_C3_lines_byte_identical": True, "original_unchanged": True,
              "unresolved_addresses": unresolved, "changes": changes,
              "validation": "Offline field/line checks and automated tests; desktop import left to user"}
    report_path = destination.with_suffix(".audit.json")
    if report_path.exists():
        raise FileExistsError(report_path)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with destination.with_suffix(".changes.csv").open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["record", "UT", "DOI", "原C3", "修正C3", "移除的下属单位"])
        for row in changes:
            writer.writerow([row["record"], row["UT"], row["DI"], "; ".join(row["before"]),
                             "; ".join(row["after"]), "; ".join(row["removed_units"])])
    return {key: value for key, value in report.items() if key not in {"changes", "unresolved_addresses"}} | {
        "unresolved_address_count": len(unresolved)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--conflicts", type=Path)
    args = parser.parse_args()
    print(json.dumps(repair(args.source, args.destination, args.conflicts), ensure_ascii=False, indent=2))
