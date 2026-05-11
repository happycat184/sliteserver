"""Entity type identifiers for registry sync / spawn packets (Java 1.21.4).

Network type ids equal the index of ``minecraft:<name>`` in the **minecraft:entity_type**
registry — same order as vanilla ``BuiltInRegistries.ENTITY_TYPE`` / ``entities.json`` array
order in minecraft-data **(not** lexicographic). Sorting identifiers would shift ids (e.g.
``minecraft:item`` vs ``minecraft:item_display``) and break spawn metadata on the client.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path


def _entities_json_path() -> Path:
    return (
        Path(__file__).resolve().parents[2]
        / "node_modules"
        / "minecraft-data"
        / "minecraft-data"
        / "data"
        / "pc"
        / "1.21.4"
        / "entities.json"
    )


@lru_cache(maxsize=1)
def entity_type_registry_entries() -> tuple[str, ...]:
    """Return ``minecraft:entity_type`` entry ids in vanilla registration order (registry sync listing)."""
    path = _entities_json_path()
    if not path.is_file():
        return ()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ids = tuple(f"minecraft:{e['name']}" for e in data)
        return ids
    except (OSError, ValueError, KeyError, TypeError):
        return ()


def entity_type_network_id(short_name: str) -> int:
    """Network varint for spawn_entity ``type`` from basename ``pig``, ``zombie``, …."""
    key = short_name if short_name.startswith("minecraft:") else f"minecraft:{short_name}"
    entries = entity_type_registry_entries()
    if not entries:
        return 0
    try:
        return entries.index(key)
    except ValueError:
        return 0
