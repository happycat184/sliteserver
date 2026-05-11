"""
Overworld terrain for Java 1.21.x (SLiteServer).

Block ids come from ``minecraft-data`` ``pc/1.21.4/blocks.json``.

Height uses **smooth interpolated value noise** (bilinear + smootherstep on a lattice hash),
stacked in octaves — continuous across chunk/XZ boundaries. Biome fields sample the same style
noise at coarse scales so borders are less “checkerboard” than integer ``x//k`` quantization.

This is **not** Mojang’s internal multi-noise / density-function pipeline (1.18+); matching
that exactly would require reimplementing vanilla’s noise graphs and seed pipeline.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import FrozenSet

_BLOCKS_JSON_CACHE: dict[str, int] | None = None


def _blocks_json_path() -> Path:
    return (
        Path(__file__).resolve().parent.parent.parent
        / "node_modules"
        / "minecraft-data"
        / "minecraft-data"
        / "data"
        / "pc"
        / "1.21.4"
        / "blocks.json"
    )


def _load_block_defaults() -> dict[str, int]:
    global _BLOCKS_JSON_CACHE
    if _BLOCKS_JSON_CACHE is not None:
        return _BLOCKS_JSON_CACHE
    merged: dict[str, int] = {}
    path = _blocks_json_path()
    if path.is_file():
        try:
            for b in json.loads(path.read_text(encoding="utf-8")):
                n = str(b["name"])
                ds = int(b["defaultState"])
                merged[n] = ds
                merged["minecraft:" + n] = ds
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _BLOCKS_JSON_CACHE = merged
    return merged


def _bid(cache: dict[str, int], name: str, fallback: int = 0) -> int:
    if name in cache:
        return cache[name]
    short = name.split(":", 1)[-1]
    return cache.get(short, fallback)


def _noise(seed: int, x: int, z: int, salt: int) -> float:
    """Deterministic [-1, 1] hash at integer lattice point (used as value-noise corners)."""
    v = (x * 341873128712 + z * 132897987541 + seed + salt * 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    v ^= v >> 33
    v = (v * 0xFF51AFD7ED558CCD) & 0xFFFFFFFFFFFFFFFF
    v ^= v >> 33
    v = (v * 0xC4CEB9FE1A85EC53) & 0xFFFFFFFFFFFFFFFF
    v ^= v >> 33
    return (v / float(0xFFFFFFFFFFFFFFFF)) * 2.0 - 1.0


def _fade(t: float) -> float:
    """Perlin-style smootherstep for C²-ish interpolation across cells."""
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def smooth_noise_2d(seed: int, x: float, z: float, salt: int) -> float:
    """
    Bilinearly interpolated value noise on integer corners → continuous field in XZ.
    Same lattice hashes as ``_noise``; avoids seams from ``x // k`` quantization.
    """
    x0 = math.floor(x)
    z0 = math.floor(z)
    fx = x - x0
    fz = z - z0
    u = _fade(fx)
    v = _fade(fz)
    xi = int(x0)
    zi = int(z0)
    n00 = _noise(seed, xi, zi, salt)
    n10 = _noise(seed, xi + 1, zi, salt)
    n01 = _noise(seed, xi, zi + 1, salt)
    n11 = _noise(seed, xi + 1, zi + 1, salt)
    nx0 = n00 + u * (n10 - n00)
    nx1 = n01 + u * (n11 - n01)
    return nx0 + v * (nx1 - nx0)


def _noise3(seed: int, x: int, y: int, z: int, salt: int) -> float:
    v = (
        x * 3129871 ^ z * 116129371 ^ y * 67209809 ^ seed ^ salt * 0x9E3779B97F4A7C15
    ) & 0xFFFFFFFFFFFFFFFF
    v ^= v >> 33
    v = (v * 0xFF51AFD7ED558CCD) & 0xFFFFFFFFFFFFFFFF
    v ^= v >> 33
    return (v / float(0xFFFFFFFFFFFFFFFF)) * 2.0 - 1.0


# No surface trees (approximate).
_NO_TREE_BIOMES: FrozenSet[str] = frozenset(
    {
        "minecraft:desert",
        "minecraft:badlands",
        "minecraft:eroded_badlands",
        "minecraft:wooded_badlands",
        "minecraft:snowy_beach",
        "minecraft:beach",
        "minecraft:river",
        "minecraft:frozen_river",
        "minecraft:mushroom_fields",
        "minecraft:windswept_gravelly_hills",
    }
)

OCEAN_BIOMES: FrozenSet[str] = frozenset(
    {
        "minecraft:ocean",
        "minecraft:cold_ocean",
        "minecraft:frozen_ocean",
        "minecraft:lukewarm_ocean",
        "minecraft:warm_ocean",
        "minecraft:deep_ocean",
        "minecraft:deep_cold_ocean",
        "minecraft:deep_frozen_ocean",
        "minecraft:deep_lukewarm_ocean",
        "minecraft:deep_warm_ocean",
    }
)


def _terrain_height_offset(seed: int, x: int, z: int) -> float:
    """
    Multi-octave smooth height contribution (float). Mirrors vanilla *ideas*
    (continental → hills → detail) without matching Mojang's exact noise graphs.
    """
    xf = float(x)
    zf = float(z)
    s = seed
    # Large continents / shelves (low frequency, smooth).
    n_cont = smooth_noise_2d(s, xf / 260.0, zf / 260.0, 31)
    n_reg = smooth_noise_2d(s, xf / 110.0, zf / 110.0, 36)
    # Hills and valleys.
    n_hill = smooth_noise_2d(s, xf / 52.0, zf / 52.0, 32)
    n_det = smooth_noise_2d(s, xf / 18.0, zf / 18.0, 33)
    n_fine = smooth_noise_2d(s, xf / 6.5, zf / 6.5, 34)
    micro = smooth_noise_2d(s, xf / 2.8, zf / 2.8, 37) * 0.55

    acc = (
        n_cont * 30.0
        + n_reg * 14.0
        + n_hill * 20.0
        + n_det * 11.0
        + n_fine * 5.5
        + micro
    )
    # Ocean / deep basin shelf (single extra smooth low mode).
    shelf = smooth_noise_2d(s, xf / 340.0, zf / 340.0, 35)
    if shelf < -0.26:
        acc -= (-shelf - 0.26) * 88.0
    return acc


@lru_cache(maxsize=524288)
def _surface_height_cached(seed: int, sea_level: int, min_y: int, max_y: int, x: int, z: int) -> int:
    off = _terrain_height_offset(seed, x, z)
    h = sea_level + int(math.floor(off))
    return max(min_y + 6, min(max_y - 6, h))


@dataclass
class TerrainGenerator:
    seed: int
    sea_level: int = 63
    min_y: int = -64
    max_y: int = 319

    @cached_property
    def _b(self) -> dict[str, int]:
        return _load_block_defaults()

    def block(self, name: str, fallback: int = 0) -> int:
        return _bid(self._b, name, fallback)

    @property
    def air(self) -> int:
        return self.block("minecraft:air", 0)

    def surface_height(self, x: int, z: int) -> int:
        return _surface_height_cached(self.seed, self.sea_level, self.min_y, self.max_y, x, z)

    def biome_at(self, x: int, y: int, z: int) -> str:
        if y < 0:
            return "minecraft:deep_dark"
        surf = self.surface_height(x, z)
        if surf < self.sea_level - 2:
            return self._ocean_biome(x, z)
        return self._land_biome(x, z, surf)

    def biome_for_column(self, x: int, z: int) -> str:
        return self.biome_for_column_with_surf(x, z, self.surface_height(x, z))

    def biome_for_column_with_surf(self, x: int, z: int, surf: int) -> str:
        """Like :meth:`biome_for_column` but reuses a precomputed surface height (hot path for chunk encoding)."""
        if surf < self.sea_level - 2:
            return self._ocean_biome(x, z)
        return self._land_biome(x, z, surf)

    def _ocean_biome(self, x: int, z: int) -> str:
        s = self.seed
        xf, zf = float(x), float(z)
        cold = smooth_noise_2d(s, xf / 58.0, zf / 58.0, 50)
        depth = smooth_noise_2d(s, xf / 38.0, zf / 38.0, 51)
        if cold > 0.35:
            return "minecraft:frozen_ocean" if depth > 0 else "minecraft:deep_frozen_ocean"
        if cold < -0.25:
            return "minecraft:warm_ocean" if depth > 0 else "minecraft:lukewarm_ocean"
        return "minecraft:ocean" if depth > 0 else "minecraft:deep_ocean"

    def _land_biome(self, x: int, z: int, surf: int) -> str:
        # Narrow beach band near sea level (vanilla-ish shoreline).
        if self.sea_level - 1 <= surf <= self.sea_level + 3:
            belt = smooth_noise_2d(self.seed, float(x) / 28.0, float(z) / 28.0, 55)
            if belt > 0.15:
                return "minecraft:beach"

        s = self.seed
        xf, zf = float(x), float(z)
        temp = smooth_noise_2d(s, xf / 168.0, zf / 168.0, 40) * 0.62 + smooth_noise_2d(
            s, xf / 54.0, zf / 54.0, 41
        ) * 0.38
        humid = smooth_noise_2d(s, (xf + 600.0) / 170.0, (zf + 900.0) / 170.0, 42) * 0.58
        humid += smooth_noise_2d(s, xf / 46.0, zf / 46.0, 43) * 0.42
        elev = smooth_noise_2d(s, xf / 210.0, zf / 210.0, 44)

        if elev > 0.55 and temp < 0.4:
            return "minecraft:windswept_hills"
        if elev > 0.62:
            return "minecraft:stony_peaks"

        if temp < -0.15:
            if humid > 0.25:
                return "minecraft:snowy_taiga"
            if humid < -0.2:
                return "minecraft:snowy_plains"
            return "minecraft:taiga"

        if temp > 0.38:
            if humid < -0.15:
                return "minecraft:desert"
            if humid > 0.35:
                return "minecraft:jungle"
            return "minecraft:savanna"

        if humid > 0.35:
            if temp > 0.15:
                return "minecraft:dark_forest"
            return "minecraft:forest"
        if humid < -0.28:
            return "minecraft:plains"

        if humid > 0.15:
            return "minecraft:birch_forest"
        return "minecraft:flower_forest"

    def _bedrock(self, x: int, y: int, z: int) -> bool:
        if y > self.min_y + 5:
            return False
        if y <= self.min_y:
            return True
        n = _noise3(self.seed, x, y, z, 99)
        threshold = (y - self.min_y) / 6.0 - 0.35
        return n < threshold

    def stone_blend_norm(self, x: int, z: int) -> float:
        """[0,1] horizontal blend for stone/deepslate transition (constant along Y at fixed XZ)."""
        return (smooth_noise_2d(self.seed, float(x) / 4.0, float(z) / 4.0, 77) + 1.0) * 0.5

    def _stone_or_deepslate(self, x: int, y: int, z: int, blend_norm: float | None = None) -> int:
        stone = self.block("minecraft:stone", 1)
        deep = self.block("minecraft:deepslate", stone)
        if y < -8:
            return deep
        if y > 0:
            return stone
        if blend_norm is None:
            blend_norm = self.stone_blend_norm(x, z)
        cutoff = (-y) / 8.0
        return deep if blend_norm < cutoff else stone

    def natural_block(self, x: int, y: int, z: int) -> int:
        air = self.air
        if y < self.min_y or y > self.max_y:
            return air
        if self._bedrock(x, y, z):
            return self.block("minecraft:bedrock", 1)

        surf = self.surface_height(x, z)
        biome = self.biome_for_column_with_surf(x, z, surf)
        return self.natural_block_fast(x, y, z, surf, biome)

    def natural_block_fast(
        self,
        x: int,
        y: int,
        z: int,
        surf: int,
        biome: str,
        *,
        stone_blend_norm: float | None = None,
    ) -> int:
        """Terrain column fill using precomputed surface height + column biome (see chunk encoder fast path)."""
        air = self.air
        if y < self.min_y or y > self.max_y:
            return air
        if self._bedrock(x, y, z):
            return self.block("minecraft:bedrock", 1)

        water = self.block("minecraft:water", 0)

        if y > surf and y <= self.sea_level:
            if biome in OCEAN_BIOMES:
                return water
            return air

        if y > surf:
            tree_state = self._decoration_tree_block(x, y, z, column_surf=surf)
            if tree_state is not None:
                return tree_state
            return air

        depth_from_top = surf - y

        if biome in OCEAN_BIOMES:
            cold = biome in (
                "minecraft:cold_ocean",
                "minecraft:deep_cold_ocean",
                "minecraft:frozen_ocean",
                "minecraft:deep_frozen_ocean",
            )
            floor_top = surf
            if y == floor_top:
                return self.block("minecraft:gravel") if cold else self.block("minecraft:sand")
            if depth_from_top <= 4:
                return self.block("minecraft:stone") if cold else self.block("minecraft:sand")
            return self._stone_or_deepslate(x, y, z, stone_blend_norm)

        if depth_from_top == 0:
            return self._surface_top(biome, x, z, surf)

        sub_depth = self._subsurface_depth(biome)
        if depth_from_top <= sub_depth:
            return self._subsurface_fill(biome, depth_from_top)

        return self._stone_or_deepslate(x, y, z, stone_blend_norm)

    def _subsurface_depth(self, biome: str) -> int:
        if biome == "minecraft:desert":
            return 5
        if biome in ("minecraft:beach", "minecraft:snowy_beach"):
            return 4
        return 4

    def _subsurface_fill(self, biome: str, depth_from_top: int) -> int:
        if biome == "minecraft:desert":
            if depth_from_top >= 4:
                return self.block("minecraft:sandstone")
            return self.block("minecraft:sand")
        if biome in ("minecraft:beach", "minecraft:snowy_beach"):
            return self.block("minecraft:sand")
        if biome in ("minecraft:badlands", "minecraft:eroded_badlands", "minecraft:wooded_badlands"):
            return self.block("minecraft:red_sand")
        if biome in ("minecraft:windswept_hills", "minecraft:stony_peaks"):
            return self.block("minecraft:stone")
        return self.block("minecraft:dirt")

    def _surface_top(self, biome: str, x: int, z: int, surf: int) -> int:
        if biome == "minecraft:desert":
            return self.block("minecraft:sand")
        if biome in ("minecraft:snowy_plains", "minecraft:snowy_taiga", "minecraft:ice_spikes"):
            if surf > self.sea_level + 55:
                return self.block("minecraft:snow_block")
            return self.block("minecraft:grass_block")
        if biome == "minecraft:jungle":
            return self.block("minecraft:grass_block")
        if biome in ("minecraft:badlands", "minecraft:eroded_badlands", "minecraft:wooded_badlands"):
            return self.block("minecraft:red_sand")
        if biome in ("minecraft:windswept_hills", "minecraft:stony_peaks"):
            return self.block("minecraft:stone")
        if biome == "minecraft:beach":
            return self.block("minecraft:sand")
        if surf <= self.sea_level + 2:
            n = smooth_noise_2d(self.seed, float(x) / 9.0, float(z) / 9.0, 120)
            if n > 0.15:
                return self.block("minecraft:sand")
        return self.block("minecraft:grass_block")

    def _tree_profile(self, biome: str) -> tuple[str, str] | None:
        """Return ``(log_base_name, leaves_base_name)`` without ``minecraft:`` prefix."""
        if biome in OCEAN_BIOMES or biome in _NO_TREE_BIOMES:
            return None
        if biome in ("minecraft:birch_forest", "minecraft:old_growth_birch_forest"):
            return ("birch_log", "birch_leaves")
        if biome in (
            "minecraft:taiga",
            "minecraft:snowy_taiga",
            "minecraft:old_growth_pine_taiga",
            "minecraft:old_growth_spruce_taiga",
            "minecraft:grove",
        ):
            return ("spruce_log", "spruce_leaves")
        return ("oak_log", "oak_leaves")

    def _decoration_tree_block(
        self, x: int, y: int, z: int, *, column_surf: int | None = None
    ) -> int | None:
        """Sparse trees above grass — trunk anchored per stride×stride horizontal cell."""
        # Vanilla-sized decorations cannot appear far above this column's surface.
        if column_surf is not None and y > column_surf + 34:
            return None
        stride = 11
        ci = int(math.floor(x / stride))
        cj = int(math.floor(z / stride))
        tx = ci * stride + stride // 2
        tz = cj * stride + stride // 2
        surf_t = self.surface_height(tx, tz)
        biome_t = self.biome_for_column_with_surf(tx, tz, surf_t)
        prof = self._tree_profile(biome_t)
        if prof is None:
            return None
        log_nm, leaf_nm = prof
        top_id = self._surface_top(biome_t, tx, tz, surf_t)
        grass = self.block("minecraft:grass_block", 9)
        if top_id != grass:
            return None
        if smooth_noise_2d(self.seed, float(tx) / 19.0, float(tz) / 19.0, 200) < 0.72:
            return None
        base_y = surf_t + 1
        th = 5 + (((tx * 31 + tz * 17) ^ self.seed) & 1)
        dx = x - tx
        dz = z - tz
        dy = y - base_y
        log_id = self.block(f"minecraft:{log_nm}")
        leaf_id = self.block(f"minecraft:{leaf_nm}")
        if dx == 0 and dz == 0 and 0 <= dy < th:
            return log_id
        canopy_lo = th - 2
        canopy_hi = th + 2
        if canopy_lo <= dy <= canopy_hi:
            manhattan = abs(dx) + abs(dz)
            vert = max(0, dy - canopy_lo)
            if manhattan + vert <= 4 and not (dx == 0 and dz == 0 and dy < th):
                return leaf_id
        return None


def natural_block_state(
    seed: int,
    sea_level: int,
    min_y: int,
    max_y: int,
    x: int,
    y: int,
    z: int,
) -> int:
    return TerrainGenerator(seed, sea_level, min_y, max_y).natural_block(x, y, z)
