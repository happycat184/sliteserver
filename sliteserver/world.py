from __future__ import annotations

import copy
import math
from typing import Dict, List, Optional, Tuple

from nbtlib import Compound

from .terrain_gen import TerrainGenerator

# Vanilla 1.21.4 global block state IDs (see minecraft-data pc/1.21.4/blocks.json)
AIR_STATE = 0
STONE_STATE = 1
GRASS_BLOCK_STATE = 9
CHEST_DEFAULT_STATE = 3010
CHEST_MIN_STATE = 3009
CHEST_MAX_STATE = 3032


class FlatWorld:
    """Sparse overrides on top of vanilla-inspired procedural terrain (see ``terrain_gen``)."""

    def __init__(self, sea_level: int = 63, min_y: int = -64, max_y: int = 319, seed: int = 114514):
        self.sea_level = sea_level
        self.min_y = min_y
        self.max_y = max_y
        self.seed = seed
        self._terrain = TerrainGenerator(seed, sea_level, min_y, max_y)
        self._block_overrides: Dict[Tuple[int, int, int], int] = {}
        self._chest_slots: Dict[Tuple[int, int, int], List[Optional[Tuple[int, int]]]] = {}
        # Block-entity / component NBT merged via /blocknbt (orthogonal to palette state id).
        self._block_entity_nbt: Dict[Tuple[int, int, int], Compound] = {}

    def export_block_overrides(self) -> Dict[Tuple[int, int, int], int]:
        return dict(self._block_overrides)

    def import_block_overrides(self, overrides: Dict[Tuple[int, int, int], int]) -> None:
        self._block_overrides.clear()
        self._block_overrides.update(overrides)

    def height_at(self, _x: float, _z: float) -> int:
        x = int(math.floor(_x))
        z = int(math.floor(_z))
        return self._terrain.surface_height(x, z)

    def _natural_block_state_at(self, x: int, y: int, z: int) -> int:
        """Terrain-only block (ignores placed/broken overrides)."""
        return self._terrain.natural_block(x, y, z)

    def block_state_at(self, x: int, y: int, z: int) -> int:
        key = (x, y, z)
        if key in self._block_overrides:
            return self._block_overrides[key]
        return self._natural_block_state_at(x, y, z)

    def set_block_state(self, x: int, y: int, z: int, state_id: int) -> None:
        key = (x, y, z)
        if state_id == AIR_STATE:
            self._chest_slots.pop(key, None)
            self._block_entity_nbt.pop(key, None)
            natural = self._natural_block_state_at(x, y, z)
            if natural == AIR_STATE:
                self._block_overrides.pop(key, None)
            else:
                self._block_overrides[key] = AIR_STATE
        else:
            prev = self.block_state_at(x, y, z)
            self._block_overrides[key] = state_id
            if prev != state_id:
                self._block_entity_nbt.pop(key, None)
            if CHEST_MIN_STATE <= state_id <= CHEST_MAX_STATE:
                self.ensure_chest_storage(key)

    def block_entity_nbt_at(self, x: int, y: int, z: int) -> Optional[Compound]:
        return self._block_entity_nbt.get((x, y, z))

    @staticmethod
    def _deep_merge_compound(dst: Compound, src: Compound) -> None:
        for name in src.keys():
            sv = src[name]
            if name in dst and isinstance(dst[name], Compound) and isinstance(sv, Compound):
                FlatWorld._deep_merge_compound(dst[name], sv)
            else:
                dst[name] = sv

    def merge_block_entity_nbt(self, x: int, y: int, z: int, merge: Compound) -> None:
        """Deep-merge ``merge`` into stored block-entity data at this position."""
        key = (x, y, z)
        cur = self._block_entity_nbt.get(key)
        if cur is None:
            self._block_entity_nbt[key] = copy.deepcopy(merge)
        else:
            self._deep_merge_compound(cur, merge)

    def clear_block_entity_nbt(self, x: int, y: int, z: int) -> None:
        self._block_entity_nbt.pop((x, y, z), None)

    def block_entity_data_affects_chunk(self, chunk_x: int, chunk_z: int) -> bool:
        """True if any stored block-entity NBT intersects this chunk column."""
        x0, x1 = chunk_x << 4, (chunk_x << 4) + 15
        z0, z1 = chunk_z << 4, (chunk_z << 4) + 15
        for bx, _, bz in self._block_entity_nbt:
            if x0 <= bx <= x1 and z0 <= bz <= z1:
                return True
        return False

    def ensure_chest_storage(self, pos: Tuple[int, int, int]) -> None:
        if pos not in self._chest_slots:
            self._chest_slots[pos] = [None] * 27

    def chest_slots(self, pos: Tuple[int, int, int]) -> Optional[List[Optional[Tuple[int, int]]]]:
        return self._chest_slots.get(pos)

    @staticmethod
    def is_chest_state(state_id: int) -> bool:
        return CHEST_MIN_STATE <= state_id <= CHEST_MAX_STATE

    def biome_name_at(self, x: int, y: int, z: int) -> str:
        return self._terrain.biome_at(x, y, z)

    def _terrain_height(self, x: int, z: int) -> int:
        return self._terrain.surface_height(x, z)

    def overrides_affect_chunk(self, chunk_x: int, chunk_z: int) -> bool:
        """True if any block override intersects this horizontal chunk column."""
        x0, x1 = chunk_x << 4, (chunk_x << 4) + 15
        z0, z1 = chunk_z << 4, (chunk_z << 4) + 15
        for bx, _, bz in self._block_overrides:
            if x0 <= bx <= x1 and z0 <= bz <= z1:
                return True
        return False
