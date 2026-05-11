"""Resolve mc-data block break drops from palette state id (1.21.4 ``blocks.json``)."""

from __future__ import annotations

import json
from pathlib import Path

_ranges: list[tuple[int, int, list[int]]] | None = None


def _ensure_loaded() -> None:
    global _ranges
    if _ranges is not None:
        return
    _ranges = []
    path = (
        Path(__file__).resolve().parent.parent.parent
        / "node_modules"
        / "minecraft-data"
        / "minecraft-data"
        / "data"
        / "pc"
        / "1.21.4"
        / "blocks.json"
    )
    if not path.is_file():
        return
    try:
        for b in json.loads(path.read_text(encoding="utf-8")):
            drops = b.get("drops") or []
            if not drops:
                continue
            lo = int(b["minStateId"])
            hi = int(b["maxStateId"])
            ids = [int(x) for x in drops]
            _ranges.append((lo, hi, ids))
    except (OSError, ValueError, KeyError, TypeError):
        pass


def drop_item_ids_for_block_state(state_id: int) -> list[int]:
    """Return protocol item ids (``Slot.itemId`` / ``items.json`` id) produced when this block breaks."""
    _ensure_loaded()
    if not _ranges:
        return []
    for lo, hi, ids in _ranges:
        if lo <= state_id <= hi:
            return list(ids)
    return []
