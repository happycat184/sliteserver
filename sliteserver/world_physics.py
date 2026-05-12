"""Gravity-related block checks, explosion helpers, and sphere iteration."""

from __future__ import annotations

import math
import random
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
