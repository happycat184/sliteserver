"""Resolve placed block state ids using minecraft-data (1.21.4) + Prismarine-style property encoding."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Registry (blocks.json)
# ---------------------------------------------------------------------------

_MC_VERSION = "1.21.4"


@dataclass(frozen=True)
class BlockTypeMeta:
    name: str
    min_state_id: int
    max_state_id: int
    default_state: int
    states: list[dict[str, Any]]


_BLOCK_TYPES: dict[str, BlockTypeMeta] | None = None

# Items whose placed block name differs from item basename.
_ITEM_TO_BLOCK: dict[str, str] = {
    "water_bucket": "water",
    "lava_bucket": "lava",
    # Item id != block id (blocks.json name)
    "redstone": "redstone_wire",
}


def _blocks_json_path(repo_root: Path | None = None) -> Path:
    base = repo_root or Path(__file__).resolve().parents[2]
    return (
        base
        / "node_modules"
        / "minecraft-data"
        / "minecraft-data"
        / "data"
        / "pc"
        / _MC_VERSION
        / "blocks.json"
    )


def load_block_types(repo_root: Path | None = None) -> dict[str, BlockTypeMeta]:
    global _BLOCK_TYPES
    if _BLOCK_TYPES is not None:
        return _BLOCK_TYPES
    out: dict[str, BlockTypeMeta] = {}
    path = _blocks_json_path(repo_root)
    if path.is_file():
        try:
            for b in json.loads(path.read_text(encoding="utf-8")):
                name = str(b["name"])
                meta = BlockTypeMeta(
                    name=name,
                    min_state_id=int(b["minStateId"]),
                    max_state_id=int(b["maxStateId"]),
                    default_state=int(b["defaultState"]),
                    states=list(b.get("states") or []),
                )
                out[name] = meta
                out["minecraft:" + name] = meta
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _BLOCK_TYPES = out
    return out


def item_block_name(item_registry_name: str) -> str:
    """Registry item name (no minecraft: prefix) -> block base name."""
    return _ITEM_TO_BLOCK.get(item_registry_name, item_registry_name)


# ---------------------------------------------------------------------------
# Encode/decode (mirror prismarine-block getStateValue / parseValue)
# ---------------------------------------------------------------------------


def _parse_value(state: dict[str, Any], value: Any) -> int:
    t = state.get("type")
    vals = state.get("values")
    if t == "enum" or vals:
        return vals.index(str(value))
    if t == "bool":
        if value is True or value == "true":
            return 0
        return 1
    if t == "int":
        return int(value)
    if vals:
        return vals.index(str(value))
    return int(value)


def _get_state_value(states: list[dict[str, Any]], name: str, value: Any) -> int:
    offset = 1
    for i in range(len(states) - 1, -1, -1):
        st = states[i]
        if st["name"] == name:
            return offset * _parse_value(st, value)
        offset *= int(st["num_values"])
    return 0


def state_data_from_props(states: list[dict[str, Any]], props: dict[str, Any]) -> int:
    data = 0
    for key, val in props.items():
        data += _get_state_value(states, key, val)
    return data


def _index_to_prop_value(state: dict[str, Any], idx: int) -> Any:
    t = state.get("type")
    vals = state.get("values")
    if t == "bool":
        return idx == 0
    if t == "enum" or vals:
        return vals[idx]
    if t == "int":
        return str(idx)
    return str(idx)


def decode_offset_to_props(states: list[dict[str, Any]], offset: int) -> dict[str, Any]:
    """Invert packed offset (stateId - minStateId) into property dict."""
    props: dict[str, Any] = {}
    remaining = offset
    for i in range(len(states) - 1, -1, -1):
        st = states[i]
        nv = int(st["num_values"])
        idx = remaining % nv
        remaining //= nv
        props[st["name"]] = _index_to_prop_value(st, idx)
    return props


def default_props(meta: BlockTypeMeta) -> dict[str, Any]:
    off = meta.default_state - meta.min_state_id
    return decode_offset_to_props(meta.states, off)


def facing_enum_size(states: list[dict[str, Any]]) -> int:
    for st in states:
        if st["name"] == "facing":
            return int(st["num_values"])
    return 0


def horizontal_facing_toward_player(px: float, pz: float, nx: int, nz: int) -> str:
    """Chest/furnace-style: front faces the player (XZ)."""
    dx = px - (nx + 0.5)
    dz = pz - (nz + 0.5)
    if abs(dx) > abs(dz):
        return "east" if dx > 0 else "west"
    return "south" if dz > 0 else "north"


def vector_to_facing_6(dx: int, dy: int, dz: int) -> str:
    """Observer/piston-style: face toward adjacent solid (direction ref -> new cell)."""
    ax, ay, az = abs(dx), abs(dy), abs(dz)
    if ay >= ax and ay >= az:
        return "up" if dy > 0 else "down"
    if ax >= az:
        return "east" if dx > 0 else "west"
    return "south" if dz > 0 else "north"


def log_axis_from_click(direction_idx: int) -> str:
    """Oak-log axis from clicked face (wiki.vg BlockFace order)."""
    if direction_idx in (0, 1):
        return "y"
    if direction_idx in (2, 3):
        return "z"
    return "x"


def orientation_props(
    meta: BlockTypeMeta,
    player_state: dict[str, Any],
    direction_idx: int,
    rx: int,
    ry: int,
    rz: int,
    nx: int,
    ny: int,
    nz: int,
) -> dict[str, Any]:
    """Placement overrides merged onto defaults — only keys we handle."""
    states = meta.states
    names = {s["name"] for s in states}
    out: dict[str, Any] = {}
    px = float(player_state["x"])
    pz = float(player_state["z"])

    fs = facing_enum_size(states)
    if "facing" in names and fs == 6:
        dx = rx - nx
        dy = ry - ny
        dz = rz - nz
        out["facing"] = vector_to_facing_6(dx, dy, dz)
    elif "facing" in names and fs == 5:
        # Hopper: opening faces down when placed on top of a block (click top face → delta up).
        if direction_idx == 1:
            out["facing"] = "down"
        else:
            out["facing"] = horizontal_facing_toward_player(px, pz, nx, nz)
    elif "facing" in names and fs == 4:
        out["facing"] = horizontal_facing_toward_player(px, pz, nx, nz)

    if "axis" in names:
        out["axis"] = log_axis_from_click(direction_idx)

    if "half" in names and "shape" in names:
        if direction_idx == 1:
            out["half"] = "bottom"
        elif direction_idx == 0:
            out["half"] = "top"
        else:
            out["half"] = "bottom"
        out["shape"] = "straight"

    return out


def _distinct_metas() -> list[BlockTypeMeta]:
    load_block_types()
    seen: set[int] = set()
    out: list[BlockTypeMeta] = []
    for m in _BLOCK_TYPES.values():
        i = id(m)
        if i not in seen:
            seen.add(i)
            out.append(m)
    return out


def meta_for_global_state(state_id: int) -> BlockTypeMeta | None:
    """Which block type owns this global palette id (if any)."""
    for m in _distinct_metas():
        if m.min_state_id <= state_id <= m.max_state_id:
            return m
    return None


def toggle_open_interaction_updates(
    get_block: Callable[[int, int, int], int],
    x: int,
    y: int,
    z: int,
) -> list[tuple[int, int, int, int]] | None:
    """
    If the clicked block has an ``open`` property (door, fence gate, trapdoor, etc.),
    return one or two ``(x,y,z,new_state_id)`` updates (double doors sync upper/lower).

    Returns ``None`` if this block is not openable that way.
    """
    sid = int(get_block(x, y, z))
    meta = meta_for_global_state(sid)
    if meta is None:
        return None
    names = {s["name"] for s in meta.states}
    if "open" not in names:
        return None
    off = sid - meta.min_state_id
    props = decode_offset_to_props(meta.states, off)
    if "open" not in props:
        return None
    new_open = not bool(props["open"])
    p2 = dict(props)
    p2["open"] = new_open
    data2 = state_data_from_props(meta.states, p2)
    nid = meta.min_state_id + data2
    if nid < meta.min_state_id or nid > meta.max_state_id:
        return None
    changes: list[tuple[int, int, int, int]] = [(x, y, z, nid)]
    half = props.get("half")
    is_tall_door = (
        half in ("upper", "lower")
        and "trapdoor" not in meta.name
        and meta.name.endswith("door")
    )
    if is_tall_door:
        oy = y + 1 if half == "lower" else y - 1
        osid = int(get_block(x, oy, z))
        if meta.min_state_id <= osid <= meta.max_state_id:
            ooff = osid - meta.min_state_id
            op = decode_offset_to_props(meta.states, ooff)
            oh = op.get("half")
            if (half == "lower" and oh == "upper") or (half == "upper" and oh == "lower"):
                if "open" in op:
                    op["open"] = new_open
                    od = state_data_from_props(meta.states, op)
                    oid = meta.min_state_id + od
                    if meta.min_state_id <= oid <= meta.max_state_id:
                        changes.append((x, oy, z, oid))
    return changes


def resolve_placement_state_id(
    item_registry_name: str | None,
    player_state: dict[str, Any],
    direction_idx: int,
    ref_pos: tuple[int, int, int],
    new_pos: tuple[int, int, int],
    repo_root: Path | None = None,
) -> int | None:
    """
    Map creative hotbar item name to global palette state id with orientation.
    ``item_registry_name`` is from items.json without ``minecraft:`` prefix.

    Returns ``None`` when there is no item or the item cannot be mapped to a block
    (caller must not place — avoids treating ``None`` as grass).
    """
    load_block_types(repo_root)
    if not item_registry_name:
        return None

    block_base = item_block_name(item_registry_name)
    meta = _BLOCK_TYPES.get(block_base) or _BLOCK_TYPES.get(f"minecraft:{block_base}")
    if meta is None:
        return None

    props = default_props(meta)
    rx, ry, rz = ref_pos
    nx, ny, nz = new_pos
    props.update(orientation_props(meta, player_state, direction_idx, rx, ry, rz, nx, ny, nz))

    # Bucket fluids: force source level (defaults may differ).
    if block_base == "water":
        props["level"] = "0"
    elif block_base == "lava":
        props["level"] = "0"

    data = state_data_from_props(meta.states, props)
    sid = meta.min_state_id + data
    if sid < meta.min_state_id or sid > meta.max_state_id:
        return meta.default_state
    return sid
