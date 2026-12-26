"""Offline source and serialization checks for mixed bibliography exports."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import traceback

from .basic_export import export_basic_records
from .bibliography_fields import (exported_field_digest, is_scopus, prepare_bibliography_records,
                                  sha256_file, WOS_FIELDS)
from .source_import import import_one
from .wos import parse_wos_file


def run_bibliography_self_test(output_dir: str | Path, input_paths,
                               original_paths=()) -> dict:
    """Keep all input records and write a fresh TXT plus an inspectable audit.

    Original database exports can be supplied separately to restore a prior
    interchange file by UT/EID with DOI/title checks. No source is rewritten,
    and this function launches neither an external application nor a network call.
    """
    destination = Path(output_dir).expanduser().resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise FileExistsError("题录导出自检目录必须为空。")
    destination.mkdir(parents=True, exist_ok=True)
    try:
        if isinstance(input_paths, (str, Path)):
            input_paths = [input_paths]
        if isinstance(original_paths, (str, Path)):
            original_paths = [original_paths]
        inputs = [Path(path).expanduser().resolve(strict=True) for path in input_paths]
        originals_files = [Path(path).expanduser().resolve(strict=True) for path in original_paths]
        if not inputs:
            raise ValueError("至少需要一个待检查的题录文件。")
        hashes = {str(path): sha256_file(path) for path in [*inputs, *originals_files]}
        records = []
        originals = []
        imports = []
        for role, paths, collection in (("input", inputs, records),
                                         ("original", originals_files, originals)):
            for path in paths:
                rows, summary, notes = import_one(path)
                collection.extend(rows)
                imports.append({"role": role, "path": str(path), "source": summary.source,
                                "format": summary.format, "records": len(rows), "warnings": notes})
        before = deepcopy(records)
        originals_before = deepcopy(originals)
        expected, _ = prepare_bibliography_records(records, originals=originals or None)
        output = export_basic_records(destination / "download_bibliography.txt", records, "",
                                      originals=originals or None)
        exported = parse_wos_file(output).records
        audit_path = output.with_name(output.name + ".audit.json")
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        if len(exported) != len(records):
            raise RuntimeError("导出后的题录数量发生变化。")
        checked_wos = 0
        checked_scopus = 0
        source_count_mismatches = []
        for index, (source, row) in enumerate(zip(expected, exported), 1):
            if source.text("UT") and source.text("UT") != row.text("UT"):
                raise RuntimeError(f"第 {index} 条题录标识或顺序发生变化。")
            if is_scopus(source):
                checked_scopus += 1
                if row.text("NR") != str(len(row.values("CR"))):
                    raise RuntimeError(f"第 {index} 条 Scopus 题录的派生 NR 不正确。")
            elif source.source_kind == "wos":
                checked_wos += 1
                for tag in WOS_FIELDS:
                    if exported_field_digest(tag, source.values(tag)) != exported_field_digest(tag, row.values(tag)):
                        raise RuntimeError(f"第 {index} 条 WoS 题录的 {tag} 与来源基线不同。")
                if source.text("NR") != str(len(source.values("CR"))):
                    source_count_mismatches.append({"index": index, "UT": source.text("UT"),
                                                    "NR": source.text("NR"),
                                                    "CR_entries": len(source.values("CR"))})
        if records != before or originals != originals_before:
            raise RuntimeError("自检改变了原始题录对象。")
        after_hashes = {path: sha256_file(Path(path)) for path in hashes}
        if hashes != after_hashes:
            raise RuntimeError("自检改变了原始文件。")
        result = {
            "validation": "PASS", "input_files": imports, "records": len(records),
            "output_records": len(exported), "output_path": str(output),
            "audit_path": str(audit_path), "output_sha256": sha256_file(output),
            "source_sha256_before": hashes, "source_sha256_after": after_hashes,
            "source_files_unchanged": True, "source_objects_unchanged": True,
            "existing_UT_order_preserved": audit["existing_UT_order_preserved"],
            "output_UT_unique": audit["output_UT_unique"],
            "duplicate_UT_policy": audit["duplicate_UT_policy"],
            "wos_protected_field_records_checked": checked_wos,
            "scopus_NR_CR_records_checked": checked_scopus,
            "preserved_wos_NR_CR_mismatches": source_count_mismatches,
            "field_comparison": "Logical imported field values; original source bytes checked separately by SHA-256.",
            "warnings": audit.get("warnings", []), "external_software_launched": False,
            "external_software_validation": "NOT_RUN",
        }
        with (destination / "BIBLIOGRAPHY_EXPORT_OK.json").open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        return result
    except Exception:
        with (destination / "BIBLIOGRAPHY_EXPORT_FAILED.txt").open("x", encoding="utf-8") as handle:
            handle.write(traceback.format_exc())
        raise
