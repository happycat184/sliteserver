from __future__ import annotations

import json
from collections import deque
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from .block_placement import (
    BlockTypeMeta,
    decode_offset_to_props,
    load_block_types,
    state_data_from_props,
)
from .mc_resources import mc_data_dir
from .world import FlatWorld

_CONN_STR: tuple[str, str, str] = ("up", "side", "none")

# Horizontal facing → unit step (repeater/comparator/torch output).
_FLAT_STEP = {
    "north": (0, 0, -1),
    "south": (0, 0, 1),
    "west": (-1, 0, 0),
    "east": (1, 0, 0),
}

# Dust visually connects to these block ids (plus other redstone_wire).
_WIRE_SIDE_CONNECT_NAMES = frozenset(
    {
        "redstone_block",
        "repeater",
        "comparator",
        "redstone_torch",
        "redstone_wall_torch",
        "lever",
        "tripwire_hook",
        "daylight_detector",
    }
)

_PALETTE_RANGES: list[tuple[int, int, BlockTypeMeta]] | None = None

# Enum order in minecraft-data / vanilla for redstone_wire (east,north,power,south,west).
_CONN_UP = 0
_CONN_SIDE = 1
_CONN_NONE = 2

_POS = Tuple[int, int, int]

# One block change must not walk unbounded redstone graph or relax forever.
MAX_REDSTONE_WIRE_GRAPH_NODES = 2048
MAX_REDSTONE_WIRE_GRAPH_DEPTH = 128
MAX_REDSTONE_RELAX_ITERATIONS = 48

_WIRE_MIN: Optional[int] = None
_WIRE_MAX: Optional[int] = None
_REDSTONE_BLOCK_STATE: Optional[int] = None


def _load_block_bounds() -> None:
    global _WIRE_MIN, _WIRE_MAX, _REDSTONE_BLOCK_STATE
    if _WIRE_MIN is not None:
        return
    path = mc_data_dir() / "blocks.json"
    _WIRE_MIN, _WIRE_MAX = 3033, 4328
    _REDSTONE_BLOCK_STATE = 10022
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for b in data:
            name = str(b.get("name", ""))
            if name == "redstone_wire":
                _WIRE_MIN = int(b["minStateId"])
                _WIRE_MAX = int(b["maxStateId"])
            elif name == "redstone_block":
                _REDSTONE_BLOCK_STATE = int(b["defaultState"])
    except (OSError, ValueError, KeyError, TypeError):
        pass


def redstone_wire_bounds() -> tuple[int, int]:
    _load_block_bounds()
    assert _WIRE_MIN is not None and _WIRE_MAX is not None
    return _WIRE_MIN, _WIRE_MAX


def redstone_block_state_id() -> int:
    _load_block_bounds()
    assert _REDSTONE_BLOCK_STATE is not None
    return _REDSTONE_BLOCK_STATE


def _palette_ranges() -> list[tuple[int, int, BlockTypeMeta]]:
    """Sorted non-overlapping (min,max,meta) rows from minecraft-data blocks."""
    global _PALETTE_RANGES
    if _PALETTE_RANGES is None:
        reg = load_block_types()
        seen: set[int] = set()
        rows: list[tuple[int, int, BlockTypeMeta]] = []
        for m in reg.values():
            uid = id(m)
            if uid in seen:
                continue
            seen.add(uid)
            rows.append((m.min_state_id, m.max_state_id, m))
        rows.sort(key=lambda t: t[0])
        _PALETTE_RANGES = rows
    return _PALETTE_RANGES


def find_meta(state_id: int) -> Optional[BlockTypeMeta]:
    if state_id < 0:
        return None
    for lo, hi, m in _palette_ranges():
        if lo <= state_id <= hi:
            return m
    return None


def decode_block_props(state_id: int) -> tuple[Optional[str], dict[str, Any]]:
    meta = find_meta(state_id)
    if meta is None:
        return None, {}
    off = state_id - meta.min_state_id
    return meta.name, decode_offset_to_props(meta.states, off)


def _block_connects_redstone_wire_visual(name: str) -> bool:
    if name in _WIRE_SIDE_CONNECT_NAMES:
        return True
    if name.endswith("_button"):
        return True
    if "pressure_plate" in name:
        return True
    return False


def emitter_power_from_neighbor(
    world: FlatWorld, bx: int, by: int, bz: int, wx: int, wy: int, wz: int
) -> int:
    """Strength (0–15) a component at ``(bx,by,bz)`` delivers to adjacent dust ``(wx,wy,wz)``."""
    dx, dy, dz = wx - bx, wy - by, wz - bz
    if abs(dx) + abs(dy) + abs(dz) != 1:
        return 0
    sid = world.block_state_at(bx, by, bz)
    name, props = decode_block_props(sid)
    if not name:
        return 0

    if name == "redstone_block":
        return 15

    if name == "repeater":
        if not props.get("powered"):
            return 0
        fac = str(props.get("facing", "north"))
        fx, fy, fz = _FLAT_STEP.get(fac, (0, 0, -1))
        if bx + fx == wx and by + fy == wy and bz + fz == wz:
            return 15
        return 0

    if name == "comparator":
        if not props.get("powered"):
            return 0
        fac = str(props.get("facing", "north"))
        fx, fy, fz = _FLAT_STEP.get(fac, (0, 0, -1))
        if bx + fx == wx and by + fy == wy and bz + fz == wz:
            return 15
        return 0

    if name in ("redstone_torch", "redstone_wall_torch"):
        if not props.get("lit", True):
            return 0
        if dy == 0 and abs(dx) + abs(dz) == 1:
            return 15
        return 0

    if name == "lever":
        if props.get("powered"):
            return 15
        return 0

    if name.endswith("_button"):
        if props.get("powered"):
            return 15
        return 0

    if "pressure_plate" in name:
        p = int(props.get("power", 0))
        if p > 0:
            return min(15, p)
        return 0

    if name == "tripwire_hook":
        if props.get("powered"):
            return 15
        return 0

    if name == "daylight_detector":
        p = int(props.get("power", 0))
        if p > 0:
            return min(15, p)
        return 0

    return 0


def is_redstone_wire(state_id: int) -> bool:
    lo, hi = redstone_wire_bounds()
    return lo <= state_id <= hi


def wire_index_to_state_id(idx: int) -> int:
    lo, _ = redstone_wire_bounds()
    return lo + idx


def wire_state_to_index(state_id: int) -> int:
    lo, hi = redstone_wire_bounds()
    if not (lo <= state_id <= hi):
        return 0
    return state_id - lo


def _wire_meta():
    reg = load_block_types()
    return reg.get("redstone_wire")


def decode_wire_layout(idx: int) -> tuple[int, int, int, int, int]:
    """Return east, north, power, south, west enum indices (0..2 for dirs, 0..15 power)."""
    meta = _wire_meta()
    if meta is None:
        east = idx % 3
        idx //= 3
        north = idx % 3
        idx //= 3
        power = idx % 16
        idx //= 16
        south = idx % 3
        idx //= 3
        west = idx % 3
        return east, north, power, south, west
    props = decode_offset_to_props(meta.states, idx)

    def ci(key: str) -> int:
        return _CONN_STR.index(str(props[key]))

    return ci("east"), ci("north"), int(props["power"]), ci("south"), ci("west")


def encode_wire_layout(east: int, north: int, power: int, south: int, west: int) -> int:
    """Palette offset for ``minStateId + offset`` (matches global block-state palette encoding)."""
    meta = _wire_meta()
    if meta is None:
        return east + 3 * (north + 3 * (power + 16 * (south + 3 * west)))
    props = {
        "east": _CONN_STR[east],
        "north": _CONN_STR[north],
        "power": str(power),
        "south": _CONN_STR[south],
        "west": _CONN_STR[west],
    }
    return state_data_from_props(meta.states, props)


def wire_power_from_state(state_id: int) -> int:
    _, _, power, _, _ = decode_wire_layout(wire_state_to_index(state_id))
    return power


def horizontal_wire_neighbors(x: int, y: int, z: int) -> List[_POS]:
    return [(x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)]


def all_neighbors(x: int, y: int, z: int) -> List[_POS]:
    return [
        (x + 1, y, z),
        (x - 1, y, z),
        (x, y + 1, z),
        (x, y - 1, z),
        (x, y, z + 1),
        (x, y, z - 1),
    ]


def _connection_to_neighbor(
    world: FlatWorld, x: int, y: int, z: int, nx: int, ny: int, nz: int
) -> int:
    sid = world.block_state_at(nx, ny, nz)
    if is_redstone_wire(sid):
        return _CONN_SIDE
    meta = find_meta(sid)
    if meta is not None and _block_connects_redstone_wire_visual(meta.name):
        return _CONN_SIDE
    return _CONN_NONE


def build_wire_state_for_cell(world: FlatWorld, x: int, y: int, z: int, power: int) -> int:
    """Pick redstone_wire block state with given power and horizontal links to adjacent dust."""
    power = max(0, min(15, int(power)))
    east = _connection_to_neighbor(world, x, y, z, x + 1, y, z)
    west = _connection_to_neighbor(world, x, y, z, x - 1, y, z)
    south = _connection_to_neighbor(world, x, y, z, x, y, z + 1)
    north = _connection_to_neighbor(world, x, y, z, x, y, z - 1)
    idx = encode_wire_layout(east, north, power, south, west)
    return wire_index_to_state_id(idx)


def collect_wire_component(
    world: FlatWorld,
    seeds: Iterable[_POS],
    max_nodes: int = MAX_REDSTONE_WIRE_GRAPH_NODES,
    max_graph_depth: int = MAX_REDSTONE_WIRE_GRAPH_DEPTH,
) -> Set[_POS]:
    """Flood-fill through redstone_wire blocks starting from seeds.

    Bounded by ``max_nodes`` (cells) and ``max_graph_depth`` (shortest-path hops from any seed).
    """
    seen: Set[_POS] = set()
    q: deque = deque()
    for p in seeds:
        if p in seen:
            continue
        if not is_redstone_wire(world.block_state_at(*p)):
            continue
        seen.add(p)
        q.append((p, 0))
    while q and len(seen) < max_nodes:
        (x, y, z), depth = q.popleft()
        for nx, ny, nz in horizontal_wire_neighbors(x, y, z):
            np = (nx, ny, nz)
            if np in seen:
                continue
            if not is_redstone_wire(world.block_state_at(nx, ny, nz)):
                continue
            nd = depth + 1
            if nd > max_graph_depth:
                continue
            seen.add(np)
            q.append((np, nd))
            if len(seen) >= max_nodes:
                break
    return seen


def seeds_near_change(cx: int, cy: int, cz: int, radius: int = 5) -> List[_POS]:
    out: List[_POS] = []
    for dx in range(-radius, radius + 1):
        for dy in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                out.append((cx + dx, cy + dy, cz + dz))
    return out


def relax_wire_powers(
    world: FlatWorld,
    wires: Set[_POS],
    iterations: int = MAX_REDSTONE_RELAX_ITERATIONS,
) -> Dict[_POS, int]:
    """Jacobi relaxation: dust loses 1 strength per horizontal hop; adjacent sources cap at 15.

    Sources include redstone blocks, powered repeaters/comparators (output face), torches,
    levers, buttons, pressure plates, tripwire hooks, daylight detectors, etc.
    """
    positions = list(wires)
    old = {p: wire_power_from_state(world.block_state_at(*p)) for p in positions}
    new = dict(old)
    for _ in range(iterations):
        changed = False
        for p in positions:
            wx, wy, wz = p
            m = 0
            for bx, by, bz in all_neighbors(wx, wy, wz):
                m = max(m, emitter_power_from_neighbor(world, bx, by, bz, wx, wy, wz))
            for nx, ny, nz in horizontal_wire_neighbors(wx, wy, wz):
                np = (nx, ny, nz)
                if np in old:
                    m = max(m, max(0, old[np] - 1))
            pv = max(0, min(15, m))
            if new[p] != pv:
                changed = True
            new[p] = pv
        old = dict(new)
        if not changed:
            break
    return new


def redstone_can_ignite_tnt_at(world: FlatWorld, tx: int, ty: int, tz: int) -> bool:
    """True if any 6-neighbor delivers non-zero redstone signal into the TNT cell (simplified)."""
    for nx, ny, nz in all_neighbors(tx, ty, tz):
        sid = world.block_state_at(nx, ny, nz)
        if is_redstone_wire(sid) and wire_power_from_state(sid) > 0:
            return True
        if emitter_power_from_neighbor(world, nx, ny, nz, tx, ty, tz) > 0:
            return True
    return False


def refresh_redstone_network(
    world: FlatWorld,
    origin: _POS,
    send_change: Callable[[int, int, int, int], None],
    log_detail: Optional[Callable[..., None]] = None,
) -> tuple[int, frozenset[tuple[int, int]], frozenset[tuple[int, int, int]]]:
    """
    After any block change at ``origin``, recompute connected redstone dust networks nearby.

    Propagation is capped by ``collect_wire_component`` (graph size / depth) and
    ``relax_wire_powers`` (iteration count). Calls ``send_change(x,y,z,new_state_id)`` for each
    wire cell whose state id changed.
    Returns (wire cells updated, chunk columns (cx,cz) that received ``set_block_state``,
    wire cell positions whose **state id** changed).
    """
    seed_positions = seeds_near_change(*origin, radius=2)
    wire_seeds = [p for p in seed_positions if is_redstone_wire(world.block_state_at(*p))]
    if not wire_seeds:
        return 0, frozenset(), frozenset()

    components: List[Set[_POS]] = []
    pending = set(wire_seeds)
    while pending:
        start = next(iter(pending))
        comp = collect_wire_component(
            world,
            [start],
            max_nodes=MAX_REDSTONE_WIRE_GRAPH_NODES,
            max_graph_depth=MAX_REDSTONE_WIRE_GRAPH_DEPTH,
        )
        if not comp:
            pending.discard(start)
            continue
        components.append(comp)
        pending -= comp

    updates = 0
    chunk_cols: set[tuple[int, int]] = set()
    wire_cells_changed: set[tuple[int, int, int]] = set()
    for comp in components:
        if log_detail:
            log_detail("redstone: component size=%d (event=%s)", len(comp), origin)
        target_powers = relax_wire_powers(world, comp)
        for p in sorted(comp):
            x, y, z = p
            tp = target_powers[p]
            new_sid = build_wire_state_for_cell(world, x, y, z, tp)
            cur = world.block_state_at(x, y, z)
            if cur != new_sid:
                world.set_block_state(x, y, z, new_sid)
                chunk_cols.add((x >> 4, z >> 4))
                wire_cells_changed.add((x, y, z))
                send_change(x, y, z, new_sid)
                updates += 1
                if log_detail:
                    log_detail(
                        "redstone: wire update (%d,%d,%d) %d -> %d (power=%d)",
                        x,
                        y,
                        z,
                        cur,
                        new_sid,
                        tp,
                    )
    return updates, frozenset(chunk_cols), frozenset(wire_cells_changed)


def notify_block_neighbors(
    origin: _POS,
    log_detail: Optional[Callable[..., None]] = None,
    label: str = "block_update",
) -> None:
    """Log vanilla-style neighbor notifications (6 axes)."""
    if not log_detail:
        return
    x, y, z = origin
    for nx, ny, nz in all_neighbors(x, y, z):
        log_detail("%s neighbor_notify (%d,%d,%d) -> (%d,%d,%d)", label, x, y, z, nx, ny, nz)
