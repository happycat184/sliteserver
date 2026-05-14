"""Gravity-related block checks, explosion helpers, and sphere iteration."""

from __future__ import annotations

import math
import random
from collections import deque
from typing import Iterable

from .mob_spawn import block_name_for_state
from .world import AIR_STATE, FlatWorld


def is_gravity_block(state_id: int) -> bool:
    nm = block_name_for_state(int(state_id))
    if nm is None:
        return False
    if nm in ("sand", "red_sand", "gravel", "anvil", "chipped_anvil", "damaged_anvil"):
        return True
    if nm.endswith("_concrete_powder"):
        return True
    return False


def is_tnt_block(state_id: int) -> bool:
    return block_name_for_state(int(state_id)) == "tnt"


def is_explosion_proof(state_id: int) -> bool:
    nm = block_name_for_state(int(state_id))
    if nm is None:
        return False
    return nm in (
        "bedrock",
        "barrier",
        "reinforced_deepslate",
        "end_portal",
        "end_gateway",
        "end_portal_frame",
        "command_block",
        "chain_command_block",
        "repeating_command_block",
        "structure_block",
        "jigsaw",
    )


def iter_sphere_blocks(cx: int, cy: int, cz: int, radius: float) -> Iterable[tuple[int, int, int]]:
    """Integer block positions with Euclidean distance <= radius (inclusive)."""
    r = int(math.ceil(radius)) + 1
    r2 = radius * radius
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            for dz in range(-r, r + 1):
                if dx * dx + dy * dy + dz * dz > r2:
                    continue
                yield cx + dx, cy + dy, cz + dz


def lowest_unsupported_gravity(
    world: FlatWorld, col_x: int, col_z: int, min_y: int, max_y: int
) -> tuple[int, int, int, int] | None:
    """Lowest Y in column where a gravity block has air directly below; else None."""
    for y in range(min_y + 1, max_y + 1):
        sid = world.block_state_at(col_x, y, col_z)
        if sid == AIR_STATE or not is_gravity_block(sid):
            continue
        below = world.block_state_at(col_x, y - 1, col_z)
        if below == AIR_STATE:
            return (col_x, y, col_z, sid)
    return None


def explosion_drop_rng(rng: random.Random, drop_decay: float) -> bool:
    """If drop_decay in [0,1], skip drop with that probability (rough TNT gamerule feel)."""
    if drop_decay <= 0:
        return True
    return rng.random() >= drop_decay


def _random_unit_sphere(rng: random.Random) -> tuple[float, float, float]:
    while True:
        x = rng.gauss(0.0, 1.0)
        y = rng.gauss(0.0, 1.0)
        z = rng.gauss(0.0, 1.0)
        s = math.sqrt(x * x + y * y + z * z)
        if s > 1e-8:
            return x / s, y / s, z / s


def blast_resistance_for_state(state_id: int) -> float:
    """Approximate vanilla blast resistance (used along explosion rays)."""
    nm = block_name_for_state(int(state_id))
    if nm is None or nm == "air":
        return 0.0
    if nm in (
        "bedrock",
        "barrier",
        "reinforced_deepslate",
        "end_portal",
        "end_gateway",
        "end_portal_frame",
        "command_block",
        "chain_command_block",
        "repeating_command_block",
        "structure_block",
        "jigsaw",
    ):
        return 3_600_000.0
    exact: dict[str, float] = {
        "obsidian": 1200.0,
        "crying_obsidian": 1200.0,
        "respawn_anchor": 1200.0,
        "water": 100.0,
        "lava": 100.0,
        "tnt": 0.0,
        "sand": 0.2,
        "red_sand": 0.2,
        "gravel": 0.6,
        "dirt": 0.5,
        "grass_block": 0.6,
        "mud": 0.5,
        "clay": 0.6,
        "glass": 0.3,
        "glass_pane": 0.3,
        "ice": 0.5,
        "packed_ice": 0.5,
        "blue_ice": 2.8,
        "snow_block": 0.2,
        "snow": 0.1,
    }
    if nm in exact:
        return exact[nm]
    if "obsidian" in nm:
        return 1200.0
    if nm == "ancient_debris":
        return 1200.0
    if "deepslate" in nm or nm.endswith("_ore") or "_ore" in nm:
        return 6.0
    if "stone" in nm or "cobblestone" in nm or "brick" in nm or "basalt" in nm:
        return 6.0
    if "planks" in nm or "log" in nm or "stem" in nm or "hyphae" in nm:
        return 3.0
    if "wool" in nm or "carpet" in nm:
        return 0.8
    if "glass" in nm:
        return 0.3
    if "concrete_powder" in nm:
        return 0.5
    if "concrete" in nm:
        return 1.8
    if "leaves" in nm:
        return 0.2
    return 3.0


def explosion_ray_destroyed_blocks(
    world: FlatWorld,
    ox: int,
    oy: int,
    oz: int,
    power: float,
    rng: random.Random,
    min_y: int,
    max_y: int,
    *,
    n_rays: int = 160,
    step: float = 0.3,
) -> list[tuple[int, int, int, int]]:
    """
    Ray-march from explosion centre (Minecraft-style decay along random directions).

    Returns unique ``(bx, by, bz, state_id)`` blocks chosen for destruction (non-air, non-proof).
    """
    seen: set[tuple[int, int, int]] = set()
    out: list[tuple[int, int, int, int]] = []
    p = max(0.5, float(power))
    max_dist = min(2.0 * p + 2.0, 18.0)
    max_steps = int(max_dist / step) + 16
    cx = float(ox) + 0.5
    cy = float(oy) + 0.5
    cz = float(oz) + 0.5
    for _ in range(n_rays):
        dx, dy, dz = _random_unit_sphere(rng)
        intensity = p * (0.55 + 0.9 * rng.random())
        x, y, z = cx, cy, cz
        for _s in range(max_steps):
            bx = int(math.floor(x))
            by = int(math.floor(y))
            bz = int(math.floor(z))
            if by < min_y or by > max_y:
                break
            sid = world.block_state_at(bx, by, bz)
            if sid == AIR_STATE:
                x += dx * step
                y += dy * step
                z += dz * step
                continue
            if is_explosion_proof(sid):
                break
            br = blast_resistance_for_state(sid)
            intensity -= (br + 0.3) * 0.3
            if intensity <= 0:
                break
            if rng.random() < min(1.0, intensity / max(0.35, p * 1.25)):
                k = (bx, by, bz)
                if k not in seen:
                    seen.add(k)
                    out.append((bx, by, bz, sid))
            x += dx * step
            y += dy * step
            z += dz * step
    return out


def reachable_tnt_from_blast_seeds(
    world: FlatWorld,
    seeds: Iterable[tuple[int, int, int]],
    min_y: int,
    max_y: int,
) -> set[tuple[int, int, int]]:
    """All ``tnt`` blocks connected by 6-neighbor paths to any integer cell in ``seeds``."""
    seen_tnt: set[tuple[int, int, int]] = set()
    q: deque[tuple[int, int, int]] = deque()

    def try_add(nx: int, ny: int, nz: int) -> None:
        if ny < min_y or ny > max_y:
            return
        if not is_tnt_block(world.block_state_at(nx, ny, nz)):
            return
        if (nx, ny, nz) in seen_tnt:
            return
        seen_tnt.add((nx, ny, nz))
        q.append((nx, ny, nz))

    for px, py, pz in seeds:
        for nx, ny, nz in (
            (px + 1, py, pz),
            (px - 1, py, pz),
            (px, py + 1, pz),
            (px, py - 1, pz),
            (px, py, pz + 1),
            (px, py, pz - 1),
        ):
            try_add(nx, ny, nz)

    while q:
        px, py, pz = q.popleft()
        for nx, ny, nz in (
            (px + 1, py, pz),
            (px - 1, py, pz),
            (px, py + 1, pz),
            (px, py - 1, pz),
            (px, py, pz + 1),
            (px, py, pz - 1),
        ):
            try_add(nx, ny, nz)
    return seen_tnt
