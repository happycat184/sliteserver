"""
Natural mob spawning inspired by https://minecraft.wiki/w/Mob_spawning (Java Edition).

This is **not** a full reimplementation of pack spawning, mob caps per chunk, or the
light engine — we approximate sky/block light using day time and depth relative to
surface so overworld animals and monsters can appear without a lighting simulator.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

from .terrain_gen import OCEAN_BIOMES, TerrainGenerator

# Biomes with no "creature" category pack spawns (chunk generation section + rivers).
_NO_CREATURE_BIOMES = frozenset(
    OCEAN_BIOMES
    | {
        "minecraft:river",
        "minecraft:frozen_river",
        "minecraft:snowy_beach",
        "minecraft:stony_shore",
        "minecraft:pale_garden",
        "minecraft:deep_dark",
        "minecraft:dripstone_caves",
        "minecraft:lush_caves",
        "minecraft:the_void",
        "minecraft:the_end",
        "minecraft:end_highlands",
        "minecraft:end_midlands",
        "minecraft:end_barrens",
        "minecraft:small_end_islands",
    }
)

_DESERTLIKE = frozenset({"minecraft:desert"})

# Wiki: creature spawn probability before chunk mob loop (table excerpt).
_CREATURE_PROB = {
    "minecraft:badlands": 0.03,
    "minecraft:wooded_badlands": 0.04,
    "minecraft:eroded_badlands": 0.03,
    "minecraft:ice_spikes": 0.07,
    "minecraft:snowy_plains": 0.07,
}

_DEFAULT_CREATURE_PROB = 0.10

# Weighted picks (short registry names). Jungle favors chickens (JE note on wiki).
_CREATURE_WEIGHTS: dict[str, list[tuple[str, float]]] = {
    "minecraft:jungle": [("chicken", 5.0), ("pig", 2.0), ("sheep", 1.5), ("cow", 1.0)],
}

_DEFAULT_CREATURES = [
    ("sheep", 5.0),
    ("pig", 5.0),
    ("cow", 5.0),
    ("chicken", 4.0),
]

_MONSTER_OVERWORLD = [
    ("zombie", 10.0),
    ("skeleton", 10.0),
    ("creeper", 7.0),
    ("spider", 8.0),
    ("enderman", 2.0),
]

_DESERT_MONSTERS = [
    ("husk", 12.0),
    ("skeleton", 5.0),
    ("creeper", 5.0),
    ("spider", 6.0),
]

_STATE_TO_BLOCK_NAME: dict[int, str] | None = None


def _block_state_to_name() -> dict[int, str]:
    global _STATE_TO_BLOCK_NAME
    if _STATE_TO_BLOCK_NAME is not None:
        return _STATE_TO_BLOCK_NAME
    out: dict[int, str] = {}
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
    if path.is_file():
        try:
            for b in json.loads(path.read_text(encoding="utf-8")):
                lo = int(b["minStateId"])
                hi = int(b["maxStateId"])
                nm = str(b["name"])
                for sid in range(lo, hi + 1):
                    out[sid] = nm
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _STATE_TO_BLOCK_NAME = out
    return _STATE_TO_BLOCK_NAME


def block_name_for_state(state_id: int) -> str | None:
    return _block_state_to_name().get(state_id)


def creature_spawn_probability(biome: str) -> float:
    return _CREATURE_PROB.get(biome, _DEFAULT_CREATURE_PROB)


def weighted_choice(rng: random.Random, pairs: list[tuple[str, float]]) -> str | None:
    total = sum(w for _, w in pairs)
    if total <= 0:
        return None
    t = rng.random() * total
    acc = 0.0
    for name, w in pairs:
        acc += w
        if t <= acc:
            return name
    return pairs[-1][0]


def pick_creature_type(biome: str, rng: random.Random) -> str | None:
    pairs = _CREATURE_WEIGHTS.get(biome)
    if pairs is None:
        pairs = _DEFAULT_CREATURES
    return weighted_choice(rng, pairs)


def pick_monster_type(biome: str, rng: random.Random) -> str | None:
    pairs = _DESERT_MONSTERS if biome in _DESERTLIKE else _MONSTER_OVERWORLD
    return weighted_choice(rng, pairs)


def _night_factor(day_time: int) -> float:
    """Rough fraction of monster-friendly skylight on surface (wiki daylight cycle)."""
    # Hostile surface spawns mainly dusk–dawn; approximate with night curve.
    t = day_time % 24000
    # 13000–23000 dark chunk of cycle + deeper dusk
    if 12500 <= t <= 23500:
        return 1.0
    if 12000 <= t < 12500:
        return (t - 12000) / 500.0
    if 23500 < t <= 24000:
        return (24000 - t) / 500.0
    return 0.0


def passive_light_ok_feet(
    feet_y: int, surface_h: int, day_time: int, rng: random.Random
) -> bool:
    """Wiki: passive non-aquatic — spawn block light ≥ 9 (we approximate from sky + depth)."""
    if feet_y > surface_h + 2:
        return False
    if feet_y >= surface_h - 1:
        # Surface / shallow: bright enough during day; at night moonlight still weak — wiki wants ≥9.
        t = day_time % 24000
        if 0 <= t < 12000 or t > 23600:
            return True
        # Deep night: fail most passive attempts on surface (moon ~4–8 depending)
        return rng.random() < 0.12
    # Rare shallow cave openings — usually too dark for passive spawns
    return False


def monster_spawn_allowed(
    feet_y: int,
    surface_h: int,
    day_time: int,
    rng: random.Random,
) -> bool:
    """
    Wiki JE: overworld monsters need low light; combined rule simplified:
    underground (below surface column) treated as skylight 0 / block 0;
    surface uses night curve × random 0–7 style gate.
    """
    if feet_y < surface_h - 2:
        # Cave / underground — wiki internal skylight ≤7 in caves.
        return rng.random() < 0.45
    # Surface — night
    nf = _night_factor(day_time)
    if nf <= 0:
        return False
    # Wiki random gate: succeed more often deeper into night
    return rng.random() < 0.22 * nf


def creature_floor_ok(biome: str, floor_block: str | None) -> bool:
    if not floor_block:
        return False
    if floor_block == "grass_block":
        return biome not in _DESERTLIKE
    if floor_block in ("sand", "red_sand"):
        return biome in _DESERTLIKE or biome == "minecraft:beach"
    if floor_block == "snow_block" or floor_block == "powder_snow":
        return biome in ("minecraft:snowy_plains", "minecraft:snowy_taiga", "minecraft:ice_spikes")
    return floor_block in ("grass_block", "podzol", "mycelium", "moss_block")


def spawn_feet_clear(world, ix: int, feet_y: int, iz: int) -> bool:
    """Feet block (mob position block) and head space — air-like."""
    for dy in (0, 1):
        sid = world.block_state_at(ix, feet_y + dy, iz)
        nm = block_name_for_state(sid)
        if nm is None or nm != "air":
            return False
    return True


def find_creature_spawn(
    world: object,
    terrain: TerrainGenerator,
    px: float,
    pz: float,
    day_time: int,
    rng: random.Random,
    horiz_radius: int = 72,
) -> tuple[float, float, float, str] | None:
    """Returns (x,y,z, mob_short) or None."""
    for _ in range(24):
        ix = int(math.floor(px)) + rng.randint(-horiz_radius, horiz_radius)
        iz = int(math.floor(pz)) + rng.randint(-horiz_radius, horiz_radius)
        biome = terrain.biome_for_column(ix, iz)
        if biome in _NO_CREATURE_BIOMES:
            continue
        if rng.random() > creature_spawn_probability(biome):
            continue
        surf = terrain.surface_height(ix, iz)
        feet_y = surf + 1
        if not passive_light_ok_feet(feet_y, surf, day_time, rng):
            continue
        floor_sid = world.block_state_at(ix, surf, iz)
        floor_nm = block_name_for_state(floor_sid)
        if not creature_floor_ok(biome, floor_nm):
            continue
        if not spawn_feet_clear(world, ix, feet_y, iz):
            continue
        mob = pick_creature_type(biome, rng)
        if mob is None:
            continue
        return (ix + 0.5, float(feet_y), iz + 0.5, mob)
    return None


def find_monster_spawn(
    world: object,
    terrain: TerrainGenerator,
    px: float,
    pz: float,
    day_time: int,
    rng: random.Random,
    horiz_radius: int = 72,
) -> tuple[float, float, float, str] | None:
    for _ in range(36):
        ix = int(math.floor(px)) + rng.randint(-horiz_radius, horiz_radius)
        iz = int(math.floor(pz)) + rng.randint(-horiz_radius, horiz_radius)
        biome = terrain.biome_for_column(ix, iz)
        surf = terrain.surface_height(ix, iz)
        # Random Y between underground and slightly above surface (wiki pack Y randomization).
        ymin = max(world.min_y + 2, surf - 48)
        ymax = min(world.max_y - 3, surf + 8)
        if ymax <= ymin:
            continue
        feet_y = rng.randint(ymin, ymax)
        if not monster_spawn_allowed(feet_y, surf, day_time, rng):
            continue
        # Standing on solid block with feet in air cells — floor is feet_y - 1
        floor_sid = world.block_state_at(ix, feet_y - 1, iz)
        floor_nm = block_name_for_state(floor_sid)
        if not floor_nm or floor_nm in ("air", "water", "lava", "cave_air", "void_air"):
            continue
        # Skip transparent floors without collision — approximate
        if floor_nm in ("glass", "ice"):
            continue
        if not spawn_feet_clear(world, ix, feet_y, iz):
            continue
        mob = pick_monster_type(biome, rng)
        if mob is None:
            continue
        return (ix + 0.5, float(feet_y), iz + 0.5, mob)
    return None


def count_spawn_cat(entities: list[dict], cat: str) -> int:
    return sum(1 for e in entities if e.get("kind") == "mob" and e.get("spawn_cat") == cat)
