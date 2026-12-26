"""Match bibliographic records and preserve the evidence behind exclusions."""

from __future__ import annotations

import unicodedata
import uuid
from collections import defaultdict
from datetime import datetime

from .models import WosRecord
from .project_workspace import record_key
from .wos import normalize_doi


PRESET_FIELDS = {
    "quick": ("identifiers",),
    "journal": ("title", "year", "authors", "source"),
    "strict": ("title", "year", "authors", "abstract"),
    "loose": ("title", "year"),
}
PRESET_LABELS = {"quick": "快速", "journal": "期刊", "strict": "严格", "loose": "宽松"}
AUTOMATIC_PRESETS = ("strict", "journal", "loose", "quick")


def run_presets(run: dict) -> tuple[str, ...]:
    return AUTOMATIC_PRESETS if run["preset"] == "auto" else (run["preset"],)


def _normal(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return "".join(char for char in value if char.isalnum())


def _identifiers(record: WosRecord) -> set[str]:
    keys: set[str] = set()
    doi = normalize_doi(record.text("DI"))
    if doi:
        keys.add("doi:" + doi)
    ut = record.text("UT").strip().casefold()
    if ut:
        keys.add("ut:" + ut)
    return keys


def _compound_key(record: WosRecord, preset: str) -> tuple[str, ...] | None:
    fields = {
        "title": record.title, "year": record.text("PY"),
        "authors": record.text("AU") or record.text("AF"),
        "source": record.text("SO"), "abstract": record.abstract,
    }
    values = tuple(_normal(fields[field]) for field in PRESET_FIELDS[preset])
    # Do not let missing fields turn a strict preset into an implicit loose one.
    return values if all(values) else None


def dedupe_match_key(record: WosRecord, preset: str) -> tuple[str, ...] | None:
    """Return the exact record key used by a deduplication preset."""
    if preset not in PRESET_FIELDS:
        raise ValueError(f"未知去重模式：{preset}")
    return tuple(sorted(_identifiers(record))) if preset == "quick" else _compound_key(record, preset)


def preferred_record(records: list[WosRecord]) -> WosRecord:
    """Prefer a WoS export, then the most complete record within that source."""
    return min(records, key=lambda record: (
        record.source_kind.casefold() != "wos", -record.completeness_score(),
        record.title.casefold(), record_key(record),
    ))


def find_candidates(records: list[WosRecord], preset: str, *,
                    identifiers: dict[str, set[str]] | None = None) -> list[dict]:
    if preset not in PRESET_FIELDS:
        raise ValueError(f"未知去重模式：{preset}")
    if preset == "quick":
        parent = list(range(len(records)))

        def root(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        alias: dict[str, int] = {}
        for index, record in enumerate(records):
            keys = _identifiers(record) if identifiers is None else identifiers.get(record_key(record), ())
            for identifier in keys:
                if identifier in alias:
                    parent[root(index)] = root(alias[identifier])
                else:
                    alias[identifier] = index
        buckets: dict[int, list[WosRecord]] = defaultdict(list)
        for index, record in enumerate(records):
            buckets[root(index)].append(record)
        matches = [items for items in buckets.values() if len(items) > 1]
    else:
        buckets: dict[tuple[str, ...], list[WosRecord]] = defaultdict(list)
        for record in records:
            key = _compound_key(record, preset)
            if key:
                buckets[key].append(record)
        matches = [items for items in buckets.values() if len(items) > 1]

    titles = {record_key(record): record.title.casefold() for record in records}
    groups = []
    for items in matches:
        items.sort(key=lambda record: (
            record.source_kind.casefold() != "wos", -record.completeness_score(),
            record.title.casefold(), record_key(record),
        ))
        dois = {normalize_doi(record.text("DI")) for record in items if record.text("DI")}
        groups.append({
            "id": str(uuid.uuid4()), "record_keys": [record_key(record) for record in items],
            "primary": record_key(items[0]), "status": "pending",
            "doi_conflict": len(dois) > 1,
        })
    groups.sort(key=lambda group: (titles[group["primary"]], group["primary"]))
    return groups


def new_run(records: list[WosRecord], preset: str) -> dict:
    return _make_run(preset, find_candidates(records, preset))


def _make_run(preset: str, groups: list[dict]) -> dict:
    return {
        "id": str(uuid.uuid4()), "preset": preset, "groups": groups,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "candidate_groups": len(groups),
        "candidate_duplicates": sum(len(group["record_keys"]) - 1 for group in groups),
        "applied": False,
    }


def new_automatic_run(records: list[WosRecord], *, history: list[dict],
                      source_records: list[WosRecord], progress=None) -> dict:
    """Apply each matching rule to survivors and record all decisions in one run."""
    identifiers = {record_key(record): _identifiers(record) for record in source_records}
    for record in records:
        identifiers.setdefault(record_key(record), _identifiers(record))
    reviewed_as_distinct: dict[str, set[str]] = defaultdict(set)
    # An earlier match may have kept a record without its duplicate's DOI.
    # Carry that DOI forward when weaker rules compare the surviving record.
    for run in history:
        for group in run["groups"]:
            if (run["preset"] != "auto" and group["status"] == "ignored"
                    and (group.get("reviewed_by") == "human" or not group["doi_conflict"])):
                for key in group["record_keys"]:
                    reviewed_as_distinct[key].add(group["id"])
            if run["applied"] and group["status"] == "deduped":
                primary = group["primary"]
                identifiers[primary] = set().union(
                    *(identifiers.get(key, ()) for key in group["record_keys"]))
                reviewed_as_distinct[primary] = set().union(
                    *(reviewed_as_distinct[key] for key in group["record_keys"]))

    remaining = {record_key(record): record for record in records}
    held = set()
    strong_holds = set()
    groups = []
    seen = set()
    # Look up identifier-linked DOI evidence before excluding anything. Only the
    # final pass may exclude records on the strength of an identifier match.
    dois = {key: {value for value in keys if value.startswith("doi:")}
            for key, keys in identifiers.items()}
    for linked in find_candidates(records, "quick", identifiers=identifiers):
        evidence = set().union(*(dois[key] for key in linked["record_keys"]))
        for key in linked["record_keys"]:
            dois[key] = evidence
    stages = []
    for preset in AUTOMATIC_PRESETS:
        if progress:
            progress(preset, len(remaining))
        removed = 0
        for group in find_candidates(list(remaining.values()), preset, identifiers=identifiers):
            members = frozenset(group["record_keys"])
            if members in seen:
                continue
            group["preset"] = preset
            evidence = set().union(*(dois.get(key, ()) for key in members))
            group["doi_conflict"] = len(evidence) > 1
            reviews = set().union(*(reviewed_as_distinct[key] for key in members))
            has_manual_veto = len(reviews) < sum(len(reviewed_as_distinct[key]) for key in members)
            veto = group["doi_conflict"] or has_manual_veto
            blocked = strong_holds if preset == "quick" else held
            if veto or blocked.intersection(members):
                group["status"] = "ignored"
                if group["doi_conflict"]:
                    held.update(members)
                    if preset in ("strict", "journal"):
                        strong_holds.update(members)
            else:
                group["status"] = "deduped"
                primary = group["primary"]
                dois[primary] = evidence
                identifiers[primary] = set().union(*(identifiers[key] for key in members))
                reviewed_as_distinct[primary] = reviews
                for key in members - {primary}:
                    del remaining[key]
                    removed += 1
            if veto or group["status"] == "deduped":
                seen.add(members)
            groups.append(group)
        stages.append({"preset": preset, "removed": removed, "retained": len(remaining)})
    run = _make_run("auto", groups)
    run["automatic"] = True
    run["stages"] = stages
    run["auto_ignored_conflicts"] = sum(group["doi_conflict"] for group in groups)
    return run


def auto_review_run(run: dict, records: list[WosRecord]) -> tuple[int, int]:
    """Decide pending groups only; conflicting DOI groups remain in the library."""
    if run["applied"]:
        raise ValueError("本次去重已经应用。")
    by_key = {record_key(record): record for record in records}
    accepted = skipped_conflicts = 0
    for group in run["groups"]:
        if group["status"] != "pending":
            continue
        if group["doi_conflict"]:
            group["status"] = "ignored"
            skipped_conflicts += 1
            continue
        members = [by_key[key] for key in group["record_keys"] if key in by_key]
        if len(members) != len(group["record_keys"]):
            raise ValueError("重复组的题录已变化，请重新查找重复。")
        group["primary"] = record_key(preferred_record(members))
        group["status"] = "deduped"
        accepted += len(members) - 1
    run["auto_ignored_conflicts"] = skipped_conflicts
    return accepted, skipped_conflicts


def apply_review(project: dict, run: dict) -> int:
    if any(group["status"] == "pending" for group in run["groups"]):
        raise ValueError("还有重复组未经核查，请逐组确认或标记非重复。")
    if run["applied"]:
        raise ValueError("本次去重已经应用。")
    excluded = set(project.get("excluded_keys", []))
    before = len(excluded)
    for group in run["groups"]:
        if group["status"] == "deduped":
            if group["primary"] not in group["record_keys"]:
                raise ValueError("保留记录不在重复组内。")
            excluded.update(key for key in group["record_keys"] if key != group["primary"])
    project["excluded_keys"] = sorted(excluded)
    run["applied"] = True
    run["removed_count"] = len(excluded) - before
    return run["removed_count"]
