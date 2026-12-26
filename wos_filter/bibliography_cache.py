"""Restorable 1.x bibliography cache. Project JSON remains the source of truth."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import zlib

from .bibliography_fields import original_bibliography_provenance
from .models import WosRecord, copy_metadata
from .project_workspace import record_key
from .vocabulary import _serialize

try:
    import orjson
except ImportError:
    orjson = None


# Bump when bibliography preparation changes so interface-only updates keep the cache.
_NORMALIZATION_VERSION = "1.26.7"


def signature(revision: tuple[int, ...], rules: dict) -> str:
    seed = json.dumps([_NORMALIZATION_VERSION, 4, revision, rules], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(seed.encode("ascii")).hexdigest()


def _delta(before, after):
    changes = {key: value for key, value in after.items() if before.get(key) != value}
    changes.update({key: None for key in before if key not in after})
    return changes


def _apply(before, changes):
    merged = {**before, **changes}
    return {key: value for key, value in merged.items() if value is not None}


def _patch(before, record: WosRecord) -> list:
    old_fields, old_block, old_kind, old_provenance = before
    return [_delta(old_fields, record.fields), record.raw_block if old_block != record.raw_block else None,
            record.source_kind if old_kind != record.source_kind else None,
            _delta(old_provenance, record.field_provenance)]


def _values(item):
    return item["fields"], item["raw_block"], item.get("source_kind", "wos"), item.get("field_provenance", {})


def _record_values(row):
    return row.fields, row.raw_block, row.source_kind, row.field_provenance


def _from_patch(item, base, patch) -> WosRecord:
    fields, raw_block, kind, provenance = base
    changes, changed_block, changed_kind, changed_provenance = patch
    return WosRecord(
        {tag: list(values) for tag, values in _apply(fields, changes).items()},
        raw_block if changed_block is None else changed_block,
        str(item["source_file"]), int(item["source_index"]),
        kind if changed_kind is None else changed_kind,
        str(item.get("source_format", "wos_tagged")),
        field_provenance=copy_metadata(_apply(provenance, changed_provenance)),
    )


def read_cache(path: Path, stamp: str, items: list[dict]):
    try:
        with path.open("rb") as stream:
            if stream.read(65) != stamp.encode("ascii") + b"\n":
                return None
            body = zlib.decompress(stream.read())
        if orjson is not None:
            try:
                content = orjson.loads(body)
            except orjson.JSONDecodeError:
                content = json.loads(body)
        else:
            content = json.loads(body)
        saved_stamp, patches, kept, report, conflicts = content
        if saved_stamp != stamp or len(items) != len(patches):
            return None
        raw, normalized = [], []
        for item, (raw_patch, normalized_patch) in zip(items, patches, strict=True):
            source = _from_patch(item, _values(item), raw_patch)
            fields, rewritten, kind = normalized_patch
            cleaned = _from_patch(item, (source.fields, source.raw_block, source.source_kind, {}),
                                  (fields, None, kind, {}))
            cleaned.field_provenance = original_bibliography_provenance(source)
            if rewritten:
                cleaned.raw_block = _serialize(cleaned)
            cleaned.internal_id = record_key(cleaned)
            raw.append(source)
            normalized.append(cleaned)
        retained = []
        for index, patch in kept:
            cleaned = normalized[index]
            row = cleaned if patch is None else _from_patch(items[index], _record_values(cleaned), patch)
            row.internal_id = cleaned.internal_id
            retained.append(row)
        return raw, normalized, retained, report, conflicts
    except (OSError, ValueError, TypeError, KeyError, IndexError, zlib.error):
        return None


def write_cache(path: Path, stamp: str, items: list[dict], raw, normalized, retained, report, conflicts) -> None:
    temp = None
    try:
        patches = []
        for item, source, cleaned in zip(items, raw, normalized, strict=True):
            clean_patch = [_delta(source.fields, cleaned.fields), cleaned.raw_block != source.raw_block,
                           cleaned.source_kind if cleaned.source_kind != source.source_kind else None]
            patches.append([_patch(_values(item), source), clean_patch])
        indices = {row.internal_id: index for index, row in enumerate(normalized)}
        if len(indices) != len(normalized):
            return
        kept = []
        for row in retained:
            index = indices[row.internal_id]
            cleaned = normalized[index]
            kept.append([index, None if cleaned is row else _patch(_record_values(cleaned), row)])
        content = [stamp, patches, kept, report, conflicts]
        if orjson is not None:
            try:
                body = orjson.dumps(content)
            except TypeError:
                body = json.dumps(content, ensure_ascii=True).encode("ascii")
        else:
            body = json.dumps(content, ensure_ascii=True).encode("ascii")
        with tempfile.NamedTemporaryFile(prefix="bibliography-1x-", suffix=".tmp",
                                         dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(stamp.encode("ascii") + b"\n")
            stream.write(zlib.compress(body, level=1))
        os.replace(temp, path)
    except (OSError, TypeError, ValueError, KeyError):
        pass
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
