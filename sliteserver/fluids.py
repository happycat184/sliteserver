"""Simplified water/lava spreading (distance-limited BFS), Java 1.21.4 palette ids."""

from __future__ import annotations

from collections import deque

from .world import AIR_STATE

# minecraft-data 1.21.4 — level offset within fluid block type (0 = source / strongest).
_WATER_BASE = 86
_LAVA_BASE = 102
_MAX_WATER_FLOW = 7
_MAX_LAVA_FLOW = 3

_NEIGHBOR_ORDER = (
    (0, -1, 0),
    (0, 0, -1),
    (0, 0, 1),
    (-1, 0, 0),
    (1, 0, 0),
    (0, 1, 0),
)


def fluid_kind(state_id: int) -> str | None:
    if _WATER_BASE <= state_id <= _WATER_BASE + 15:
        return "water"
    if _LAVA_BASE <= state_id <= _LAVA_BASE + 15:
        return "lava"
    return None


def fluid_level(state_id: int) -> int | None:
    k = fluid_kind(state_id)
    if k == "water":
        return state_id - _WATER_BASE
    if k == "lava":
        return state_id - _LAVA_BASE
    return None


def source_state(fluid: str) -> int:
    return _WATER_BASE if fluid == "water" else _LAVA_BASE


def _max_dist(fluid: str) -> int:
    return _MAX_LAVA_FLOW if fluid == "lava" else _MAX_WATER_FLOW


def spread_from_cell(
    *,
    world,
    apply_fn,
    sx: int,
    sy: int,
    sz: int,
    fluid: str,
    min_y: int,
    max_y: int,
) -> None:
    """
    Expand from ``(sx,sy,sz)`` which must hold ``fluid``. Uses existing fluid level there as start distance.
    ``apply_fn(x,y,z,state_id)`` updates one cell.
    """
    base = source_state(fluid)
    max_dist = _max_dist(fluid)
    start_lv = fluid_level(world.block_state_at(sx, sy, sz))
    if start_lv is None:
        return

    q: deque[tuple[int, int, int, int]] = deque()
    q.append((sx, sy, sz, start_lv))

    while q:
        x, y, z, lv = q.popleft()
        if lv >= max_dist:
            continue
        nd = lv + 1
        if nd > max_dist:
            continue
        for dx, dy, dz in _NEIGHBOR_ORDER:
            nx, ny, nz = x + dx, y + dy, z + dz
            if ny < min_y or ny > max_y:
                continue
            cur = world.block_state_at(nx, ny, nz)
            new_sid = base + nd
            if cur == AIR_STATE:
                apply_fn(nx, ny, nz, new_sid)
                q.append((nx, ny, nz, nd))
            elif fluid_kind(cur) == fluid:
                olv = fluid_level(cur)
                if olv is not None and nd < olv:
                    apply_fn(nx, ny, nz, new_sid)
                    q.append((nx, ny, nz, nd))


def refill_neighbors_after_air(
    *,
    world,
    apply_fn,
    x: int,
    y: int,
    z: int,
    min_y: int,
    max_y: int,
) -> None:
    """After ``(x,y,z)`` becomes air, extend fluids from orthogonal neighbors."""
    seen: set[tuple[int, int, int]] = set()
    for dx, dy, dz in _NEIGHBOR_ORDER:
        nx, ny, nz = x + dx, y + dy, z + dz
        if ny < min_y or ny > max_y:
            continue
        sid = world.block_state_at(nx, ny, nz)
        fk = fluid_kind(sid)
        if fk and (nx, ny, nz) not in seen:
            seen.add((nx, ny, nz))
            spread_from_cell(
                world=world,
                apply_fn=apply_fn,
                sx=nx,
                sy=ny,
                sz=nz,
                fluid=fk,
                min_y=min_y,
                max_y=max_y,
            )
