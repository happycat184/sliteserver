"""Approximate mob death drops (protocol item ids) for natural-spawn types."""

from __future__ import annotations

import json
from pathlib import Path

_NAME_TO_ITEM_ID: dict[str, int] | None = None

# Short registry name (no ``minecraft:``) -> list of (item_short_name, count).
_MOB_DROPS: dict[str, list[tuple[str, int]]] = {
    "pig": [("porkchop", 1)],
    "cow": [("beef", 1), ("leather", 1)],
    "chicken": [("chicken", 1), ("feather", 1)],
    "sheep": [("mutton", 1), ("white_wool", 1)],
    "zombie": [("rotten_flesh", 1)],
    "husk": [("rotten_flesh", 1)],
    "skeleton": [("bone", 1), ("arrow", 1)],
    "creeper": [("gunpowder", 1)],
    "spider": [("string", 1)],
    "enderman": [("ender_pearl", 1)],
}


def _load_item_ids() -> dict[str, int]:
    global _NAME_TO_ITEM_ID
    if _NAME_TO_ITEM_ID is not None:
        return _NAME_TO_ITEM_ID
    out: dict[str, int] = {}
    path = (
        Path(__file__).resolve().parent.parent.parent
        / "node_modules"
        / "minecraft-data"
        / "minecraft-data"
        / "data"
        / "pc"
        / "1.21.4"
        / "items.json"
    )
    if path.is_file():
        try:
            for it in json.loads(path.read_text(encoding="utf-8")):
                nm = str(it["name"]).lower()
                out[nm] = int(it["id"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _NAME_TO_ITEM_ID = out
    return _NAME_TO_ITEM_ID


def mob_default_health(short_name: str) -> float:
    """Rough max health by kind (wiki-style); unknown passive defaults to 10."""
    n = short_name.replace("minecraft:", "").strip().lower()
    if n in ("cow", "pig", "sheep", "zombie", "skeleton", "creeper", "spider", "husk"):
        return 10.0
    if n == "chicken":
        return 4.0
    if n == "enderman":
        return 40.0
    return 10.0


def drop_items_for_mob(short_name: str) -> list[tuple[int, int]]:
    """Return ``(item_network_id, count)`` pairs for death loot."""
    n = short_name.replace("minecraft:", "").strip().lower()
    table = _MOB_DROPS.get(n)
    if not table:
        return []
    ids = _load_item_ids()
    out: list[tuple[int, int]] = []
    for item_nm, cnt in table:
        iid = ids.get(item_nm.lower())
        if iid is not None:
            out.append((iid, max(1, int(cnt))))
    return out
