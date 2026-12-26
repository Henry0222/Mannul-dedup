"""Normalize persisted VOS choices without changing a saved project."""
from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import WosRecord


def prepare_vos_settings(value: object, saved_records: list[dict] | None = None,
                         recovered_records: list[WosRecord] | None = None) -> dict:
    """None/missing selects available databases by default; [] selects none.

    Database identity migration applies only to explicit valid selections.
    Unknown source names remain valid for future importers.
    """
    settings = deepcopy(value) if isinstance(value, dict) else {}
    if "databases" in settings:
        selected = settings["databases"]
        if isinstance(selected, list) and all(isinstance(item, str) and item.strip() for item in selected):
            selected = {item.strip() for item in selected}
            original_selection = frozenset(selected)
            for saved, recovered in zip(saved_records or [], recovered_records or []):
                if isinstance(saved, dict) and saved.get("source_kind", "wos") in original_selection:
                    selected.add(recovered.source_kind)
            settings["databases"] = sorted(selected)
        else:
            settings["databases"] = None
    if "excluded_labels" in settings:
        labels = settings["excluded_labels"]
        settings["excluded_labels"] = {
            kind: [label for label in values if isinstance(label, str)] if isinstance(values, list) else []
            for kind, values in labels.items() if isinstance(kind, str)
        } if isinstance(labels, dict) else {}
    return settings
