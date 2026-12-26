"""Offline validation of the VOSviewer bibliography export path."""

from __future__ import annotations

import hashlib
import json
import re
import traceback
from copy import deepcopy
from pathlib import Path

from .address_fields import _country_span, raw_field_groups, record_address_terms, split_address_values
from .basic_export import export_basic_records
from .bibliography_fields import prepare_bibliography_records
from .wos import parse_wos_file


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _non_address_fields(record) -> dict[str, list[str]]:
    """Compare logical WoS values independently of list-line serialization."""
    fields = {}
    for tag in record.fields:
        if tag == "C1":
            continue
        values = record.values(tag)
        if tag in {"DE", "ID", "WC", "SC", "C3", "CO"}:
            values = [part.strip() for value in values for part in re.split(r"[;；]", value)
                      if part.strip()]
        if values:
            fields[tag] = values
    return fields


def _address_signature(value: str) -> tuple[str, str]:
    """Allow only terminal punctuation and the comma before a known country."""
    address = value.strip().rstrip(";； .。")
    span = _country_span(address, known_only=True)
    if span is None:
        return address, ""
    start, end = span
    return address[:start].rstrip(" ,"), address[start:end]


def run_vos_export_self_test(output_root: str | Path, input_txt: str | Path) -> dict:
    """Write a bibliography and audit without opening VOSviewer or a GUI.

    The source file is read only. The destination must be empty, and result
    markers use exclusive creation so a previous validation is never replaced.
    """
    destination = Path(output_root).expanduser().resolve()
    try:
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise FileExistsError("VOS 导出自检目录必须为空。")
        destination.mkdir(parents=True, exist_ok=True)
        source = Path(input_txt).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError("VOS 导出自检输入必须是题录 TXT 文件。")
        source_before = _sha256(source)
        parsed = parse_wos_file(source)
        untouched = deepcopy(parsed.records)
        prepared, preparation = prepare_bibliography_records(parsed.records)
        source_addresses = [record_address_terms(record) for record in parsed.records]
        output = export_basic_records(destination / "download_VOS.txt", parsed.records,
                                      parsed.header, target="vosviewer")
        exported = parse_wos_file(output).records
        if len(parsed.records) != len(exported):
            raise RuntimeError("VOS 专用导出改变了题录数量。")

        changed_records = 0
        outside_c1 = []
        output_addresses = []
        source_non_address_changes = []
        for index, (before, after) in enumerate(zip(prepared, exported), 1):
            # The dedicated writer emits one independent physical row per C1
            # address. An incomplete country tail is intentionally not guessed.
            rows = [value for group in raw_field_groups(after.raw_block, "C1") for value in group]
            output_addresses.append(rows)
            if len(source_addresses[index - 1]) != len(rows):
                raise RuntimeError(f"第 {index} 条题录的 C1 独立地址数量发生变化。")
            for original, emitted in zip(source_addresses[index - 1], rows):
                if (not emitted.endswith(".") or len(split_address_values([emitted])) != 1
                        or _address_signature(original) != _address_signature(emitted)):
                    raise RuntimeError(f"第 {index} 条题录出现 C1 规范化范围之外的地址差异。")
            if source_addresses[index - 1] != rows:
                changed_records += 1
            left, right = _non_address_fields(before), _non_address_fields(after)
            changed_tags = sorted(tag for tag in set(left) | set(right)
                                  if left.get(tag, []) != right.get(tag, []))
            if changed_tags:
                outside_c1.append({"record_index": index, "fields": changed_tags})
            original_fields = _non_address_fields(parsed.records[index - 1])
            prepared_fields = _non_address_fields(before)
            prepared_tags = sorted(tag for tag in set(original_fields) | set(prepared_fields)
                                   if original_fields.get(tag, []) != prepared_fields.get(tag, []))
            if prepared_tags:
                source_non_address_changes.append({"record_index": index, "fields": prepared_tags})
        if outside_c1:
            raise RuntimeError("VOS 专用导出出现 C1 以外的字段差异：" +
                               json.dumps(outside_c1, ensure_ascii=False))
        source_after = _sha256(source)
        if source_before != source_after:
            raise RuntimeError("VOS 导出自检期间原输入文件发生变化。")
        if parsed.records != untouched:
            raise RuntimeError("VOS 导出自检改变了原始题录对象。")
        changed_fields = sorted({tag for row in source_non_address_changes for tag in row["fields"]}
                                | ({"C1"} if changed_records else set()))
        result = {
            "target": "vosviewer", "input_path": str(source), "output_path": str(output),
            "records": len(parsed.records), "output_records": len(exported),
            "input_addresses": sum(map(len, source_addresses)),
            "output_addresses": sum(map(len, output_addresses)),
            "source_sha256_before": source_before, "source_sha256_after": source_after,
            "input_unchanged": True, "output_sha256": _sha256(output),
            "changed_fields": changed_fields,
            "c1_changed_records": changed_records,
            "only_c1_normalization_changed": not source_non_address_changes,
            "non_c1_field_differences": [],
            "source_non_c1_preparation_changes": source_non_address_changes,
            "bibliography_preparation": preparation,
            "source_objects_unchanged": True,
            "field_comparison": "Prepared source-backed bibliography fields; C1 addresses checked independently; derived NR changes are reported separately.",
            "external_software_launched": False,
        }
        with (destination / "VOS_EXPORT_OK.json").open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        return result
    except Exception:
        details = traceback.format_exc()
        try:
            destination.mkdir(parents=True, exist_ok=True)
            with (destination / "VOS_EXPORT_FAILED.txt").open("x", encoding="utf-8") as handle:
                handle.write(details)
        except OSError:
            pass
        raise
