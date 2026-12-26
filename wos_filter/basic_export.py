"""Export the manually or automatically deduplicated library before AI screening."""

from __future__ import annotations

import os
import json
import re
import tempfile
from copy import deepcopy
from collections import Counter
from datetime import datetime
from pathlib import Path

from .bibliography_fields import exported_field_digest, is_scopus, sha256_file
from .models import WosRecord
from .wos import build_citespace_text, parse_wos_file


def default_export_name(now: datetime | None = None) -> str:
    return "download_" + (now or datetime.now()).strftime("%y%m%d%H%M") + ".txt"


def default_output_dir(app_dir: str | Path, now: datetime | None = None) -> Path:
    return Path(app_dir) / "output" / (now or datetime.now()).strftime("%y%m%d%H%M")


def preferred_export_dir(app_dir: str | Path, saved: str | None = None,
                         now: datetime | None = None) -> Path:
    """Keep custom destinations; replace old project-ID output folders with timestamps."""
    destination = default_output_dir(app_dir, now)
    if not saved:
        return destination
    custom = Path(saved)
    if custom.resolve().is_relative_to((Path(app_dir) / "output").resolve()):
        return destination
    return custom


def export_basic_records(path: str | Path, records: list[WosRecord], header: str, *,
                          target: str = "interchange", originals: list[WosRecord] | None = None,
                          allow_empty: bool = False) -> Path:
    if not records and not allow_empty:
        raise ValueError("当前年份范围内没有可导出的题录。")
    destination = Path(path).expanduser().resolve()
    audit_path = destination.with_name(destination.name + ".audit.json")
    sources = {Path(row.source_file).expanduser().resolve()
               for row in [*records, *(originals or [])] if row.source_file}
    for output in (destination, audit_path):
        if output in sources or any(output.exists() and source.is_file()
                                    and os.path.samefile(output, source) for source in sources):
            raise ValueError("导出结果不能覆盖原始题录文件，请选择新的文件名。")
    source_hashes = {str(source): sha256_file(source) for source in sources if source.is_file()}
    before = deepcopy(records)
    original_before = deepcopy(originals)
    audit: dict = {}
    text = build_citespace_text(header, records, target=target, audit=audit, originals=originals)
    if records != before or originals != original_before:
        raise RuntimeError("导出准备修改了原始题录对象，已停止写入。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    audit_temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         prefix="." + destination.name + ".", suffix=".tmp",
                                         dir=destination.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        _validate_export(temporary, records, audit)
        for source_text, expected in source_hashes.items():
            if sha256_file(Path(source_text)) != expected:
                raise RuntimeError("导出期间原始题录文件发生变化，已停止发布结果。")
        for source_text, expected in audit.get("source_sha256", {}).items():
            if sha256_file(Path(source_text)) != expected:
                raise RuntimeError("导出期间恢复字段所用原始文件发生变化。")
        audit.update({"output_path": str(destination), "output_sha256": sha256_file(temporary),
                      "source_sha256_before": source_hashes,
                      "source_sha256_after": dict(source_hashes), "source_files_unchanged": True,
                      "source_objects_unchanged": True, "validation": "PASS",
                      "target": target})
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         prefix="." + audit_path.name + ".", suffix=".tmp",
                                         dir=destination.parent, delete=False) as handle:
            audit_temporary = Path(handle.name)
            json.dump(audit, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, destination)
        os.replace(audit_temporary, audit_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if audit_temporary is not None:
            audit_temporary.unlink(missing_ok=True)
    return destination


def _validate_export(path: Path, records: list[WosRecord], audit: dict) -> None:
    """Check the serialized file, independently of the writer's in-memory rows."""
    text = path.read_text(encoding="utf-8")
    if not records:
        if re.search(r"(?m)^PT ", text) or not text.rstrip().endswith("EF"):
            raise RuntimeError("空题录导出的文件结构不正确。")
        audit["serialized_records"] = 0
        return
    parsed = parse_wos_file(path).records
    if len(parsed) != len(records):
        raise RuntimeError("导出改变了题录数量。")
    identifiers = [row.text("UT") for row in parsed]
    if identifiers != audit.get("output_UT_order"):
        raise RuntimeError("导出文件的 UT 顺序与准备结果不同。")
    if any(before.text("UT") and before.text("UT") != after.text("UT")
           for before, after in zip(records, parsed)):
        raise RuntimeError("导出改变了已有题录标识或其顺序。")
    for index, (row, event) in enumerate(zip(parsed, audit.get("records", [])), 1):
        for tag in ("NR", "J9", "JI", "DI"):
            if len(re.findall(rf"(?m)^{tag}(?: |$)", row.raw_block)) > 1:
                raise RuntimeError(f"第 {index} 条题录含重复 {tag} 标签。")
        if len(row.values("CR")) != event.get("CR_entries"):
            raise RuntimeError(f"第 {index} 条题录的 CR 条目在写出时丢失或增加。")
        for tag in ("SO", "J9", "JI", "CR", "NR"):
            expected_digest = event.get("export_field_sha256", {}).get(tag)
            if not expected_digest or exported_field_digest(tag, row.values(tag)) != expected_digest:
                raise RuntimeError(f"第 {index} 条题录的 {tag} 内容与来源准备结果不同。")
        if "DOI_repair" in event:
            if exported_field_digest("DI", row.values("DI")) != event["export_field_sha256"]["DI"]:
                raise RuntimeError(f"第 {index} 条题录的 DI 内容与来源准备结果不同。")
        if is_scopus(row) and row.text("NR") != str(len(row.values("CR"))):
            raise RuntimeError(f"第 {index} 条 Scopus 题录的 NR 与保留 CR 条目数不同。")
    if len(audit.get("records", [])) != len(parsed):
        raise RuntimeError("导出审计记录数量不完整。")
    duplicate_ids = sorted(identifier for identifier, count in Counter(identifiers).items() if count > 1)
    if duplicate_ids:
        audit.setdefault("warnings", []).append({
            "reason": "Existing duplicate UT values retained; format conversion does not deduplicate.",
            "UT": duplicate_ids,
        })
    audit["serialized_records"] = len(parsed)
    audit["serialized_UT_order_preserved"] = True
    audit["serialized_NR_J9_JI_single_tags"] = True
    audit["serialized_scopus_NR_matches_CR"] = True
