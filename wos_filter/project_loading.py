"""Read and prepare an existing project without touching any Tk widgets."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .bibliography_cache import read_cache, signature, write_cache
from .citation_backfill import backfill_citation_fields
from .merge_scope import historical_snapshot
from .models import DuplicateEntry, WosRecord
from .project_workspace import active_records, duplicate_entries, record_from_json, record_key, record_to_json
from .vocabulary import merge_vocabulary, normalize_saved_vocabulary
from .wos import find_doi_conflicts


@dataclass
class PreparedProject:
    project: dict
    raw: list[WosRecord]
    normalized: list[WosRecord]
    retained: list[WosRecord]
    duplicates: list[DuplicateEntry]
    report: dict
    conflicts: list[dict]
    format_changes: list
    messages: list[str]


def normalize_records(records: list[WosRecord], spec: dict, format_changes: list):
    normalized, report = merge_vocabulary(records, spec)
    report["saved_rule_format_changes"] = format_changes
    for record in normalized:
        record.internal_id = record_key(record)
    return normalized, report, find_doi_conflicts(normalized)


def _revision(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def prepare_project(store, shared_vocabulary, project_id: str, *, loaded=None, progress=None,
                    on_ready=None) -> PreparedProject:
    path = store.root / project_id / "project.json"
    revision = _revision(path) if loaded is None else None
    project = store.load(project_id) if loaded is None else loaded
    items = project["records"]
    saved_spec, changes = normalize_saved_vocabulary(project.get("vocabulary_spec", {}))
    messages = []
    dirty = False
    if "historical_merge_pairs" not in project:
        try:
            project["historical_merge_pairs"] = historical_snapshot(shared_vocabulary.load())
        except (OSError, ValueError, KeyError):
            project["historical_merge_pairs"] = {}
        dirty = True
    if not project.get("runs") and not project.get("ai_results"):
        try:
            saved_spec = shared_vocabulary.overlay(saved_spec)
        except (OSError, ValueError, KeyError) as exc:
            messages.append(f"共享合并目录读取失败，已保留项目规则：{exc}")
    effective = {**saved_spec, "autoKeywordVariants": project.get("auto_keyword", True)}
    if progress:
        progress(f"正在整理 {len(items):,} 条题录…")
    cache_path = path.with_name("bibliography-1x.zlib")
    can_cache = revision is not None and len(items) >= 500
    stamp = signature(revision, effective) if can_cache and project.get("citation_backfill_version", 0) >= 1 else None
    cached = read_cache(cache_path, stamp, items) if stamp is not None else None
    if cached is not None:
        raw, normalized, retained, report, conflicts = cached
        report["saved_rule_format_changes"] = changes
    else:
        raw = [record_from_json(item) for item in items]
        if project.get("citation_backfill_version", 0) < 1:
            recovered, failures = backfill_citation_fields(raw)
            if recovered:
                project["records"] = items = [record_to_json(record) for record in raw]
                messages.append(f"已从原始导出文件补回 {recovered} 条题录的被引次数。")
                dirty = True
            if failures:
                messages.append(f"{len(failures)} 个原始文件暂不可读取，相关被引次数未补全。")
            else:
                project["citation_backfill_version"] = 1
                dirty = True
        normalized, report, conflicts = normalize_records(raw, effective, changes) if raw else ([], {}, [])
        retained = active_records(project, normalized)

    if revision is not None and _revision(path) != revision:
        raise OSError("读取期间项目文件已更新，请重新打开项目。")
    if dirty:
        store.save(project)
    project["vocabulary_spec"] = saved_spec
    write_stamp = (signature(_revision(path), effective)
                   if cached is None and can_cache and project.get("citation_backfill_version", 0) >= 1 else None)
    prepared = PreparedProject(project, raw, normalized, retained, duplicate_entries(project, normalized),
                               report, conflicts, changes, messages)
    cache_input = tuple(raw) if write_stamp else ()
    if on_ready:
        on_ready(prepared)
    if write_stamp:
        write_cache(cache_path, write_stamp, items, cache_input, normalized, retained, report, conflicts)
    return prepared
