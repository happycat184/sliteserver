"""Encode one overworld chunk column from a :class:`~world.FlatWorld` (no player overrides in subprocess).

Shared by :class:`SLiteServer` and the four-process world worker. Uses the same section format as
``SLiteServer._materialize_chunk_column_unlocked`` (factored out).

When no block overrides intersect the column, encoding uses a **fast path**: per-XZ cached surface
height, biome, and stone/deepslate blend (plus hoisted 4×4 biome palette), matching the slow path
output for the same seed and matching our simplified vertical biome model (deep_dark only below Y=0).
"""

from __future__ import annotations

import math
import struct
from typing import TYPE_CHECKING

from .biome_constants import BIOME_ID_MAX, BIOME_ID_MIN
from .protocol.codec import PacketCodec

if TYPE_CHECKING:
    from .world import FlatWorld


def assert_biome_id_range(biome_ids: list[int]) -> None:
    for biome_id in biome_ids:
        if biome_id < BIOME_ID_MIN or biome_id > BIOME_ID_MAX:
            raise ValueError(f"Biome id {biome_id} out of range [{BIOME_ID_MIN}, {BIOME_ID_MAX}]")


def unsigned_bits_to_signed_long(u: int) -> int:
    u &= 0xFFFFFFFFFFFFFFFF
    if u >= 0x8000000000000000:
        return int(u - 0x10000000000000000)
    return int(u)


def pack_data_array(indices: list[int], bits_per_entry: int) -> list[int]:
    total_bits = len(indices) * bits_per_entry
    long_count = (total_bits + 63) // 64
    mask = (1 << bits_per_entry) - 1
    longs = [0] * long_count
    for i, value in enumerate(indices):
        v = value & mask
        bit_pos = i * bits_per_entry
        lo = bit_pos & 63
        wi = bit_pos >> 6
        longs[wi] |= v << lo
        if lo + bits_per_entry > 64:
            longs[wi + 1] |= v >> (64 - lo)
    return [unsigned_bits_to_signed_long(x) for x in longs]


def build_palette_and_indices(values: list[int]) -> tuple[list[int], list[int]]:
    palette: list[int] = []
    index_of: dict[int, int] = {}
    indices: list[int] = []
    for value in values:
        if value not in index_of:
            index_of[value] = len(palette)
            palette.append(value)
        indices.append(index_of[value])
    return palette, indices


def encode_paletted_container(
    indices: list[int],
    palette: list[int],
    min_bits_per_entry: int,
) -> bytes:
    bits_for_palette = max(1, math.ceil(math.log2(max(1, len(palette)))))
    bits_per_entry = max(min_bits_per_entry, bits_for_palette)
    out = bytearray()
    out += struct.pack(">B", bits_per_entry)
    out += PacketCodec.write_varint(len(palette))
    for value in palette:
        out += PacketCodec.write_varint(value)

    data_longs = pack_data_array(indices, bits_per_entry)
    out += PacketCodec.write_varint(len(data_longs))
    for value in data_longs:
        out += struct.pack(">q", value)
    return bytes(out)


def materialize_chunk_column(
    world: FlatWorld,
    chunk_x: int,
    chunk_z: int,
    world_min_y: int,
    world_height: int,
    chunk_biome_id: int,
    biome_name_to_id: dict[str, int],
) -> tuple[bytes, list[int]]:
    """Return ``(chunkData bytes, world_surface heightmap 256 ints)`` for one column."""
    sections = world_height // 16
    assert_biome_id_range([chunk_biome_id])
    terrain = world._terrain
    fast_terrain = not world.overrides_affect_chunk(chunk_x, chunk_z)
    surf_grid: list[list[int]] | None = None
    biome_grid: list[list[str]] | None = None
    blend_grid: list[list[float]] | None = None
    if fast_terrain:
        surf_grid = [[0] * 16 for _ in range(16)]
        biome_grid = [[""] * 16 for _ in range(16)]
        blend_grid = [[0.0] * 16 for _ in range(16)]
        bx0 = chunk_x << 4
        bz0 = chunk_z << 4
        for zl in range(16):
            for xl in range(16):
                wx = bx0 + xl
                wz = bz0 + zl
                s = terrain.surface_height(wx, wz)
                surf_grid[zl][xl] = s
                biome_grid[zl][xl] = terrain.biome_for_column_with_surf(wx, wz, s)
                blend_grid[zl][xl] = terrain.stone_blend_norm(wx, wz)

    deep_dark_id = biome_name_to_id.get("minecraft:deep_dark", chunk_biome_id)

    biome_corner_id_chunk: list[list[int]] | None = None
    if fast_terrain:
        biome_corner_id_chunk = [[chunk_biome_id] * 4 for _ in range(4)]
        bx0 = chunk_x << 4
        bz0 = chunk_z << 4
        for bz_i in range(4):
            for bx_i in range(4):
                wx_c = bx0 + bx_i * 4
                wz_c = bz0 + bz_i * 4
                surf_c = terrain.surface_height(wx_c, wz_c)
                nm = terrain.biome_for_column_with_surf(wx_c, wz_c, surf_c)
                biome_corner_id_chunk[bz_i][bx_i] = biome_name_to_id.get(nm, chunk_biome_id)

    out = bytearray()
    world_surface = [world_min_y] * 256
    for section_index in range(sections):
        section_y = world_min_y + section_index * 16
        block_values: list[int] = []
        non_air = 0
        for y_local in range(16):
            world_y = section_y + y_local
            for z_local in range(16):
                world_z = chunk_z * 16 + z_local
                for x_local in range(16):
                    world_x = chunk_x * 16 + x_local
                    if (
                        fast_terrain
                        and surf_grid is not None
                        and biome_grid is not None
                        and blend_grid is not None
                    ):
                        surf = surf_grid[z_local][x_local]
                        biome = biome_grid[z_local][x_local]
                        bn = blend_grid[z_local][x_local]
                        state_id = terrain.natural_block_fast(
                            world_x, world_y, world_z, surf, biome, stone_blend_norm=bn
                        )
                    else:
                        state_id = world.block_state_at(world_x, world_y, world_z)
                    block_values.append(state_id)
                    if state_id != 0:
                        non_air += 1
                        idx = z_local * 16 + x_local
                        if world_y > world_surface[idx]:
                            world_surface[idx] = world_y

        palette, indices = build_palette_and_indices(block_values)
        if biome_corner_id_chunk is not None:
            corner_tab = biome_corner_id_chunk
        else:
            corner_tab = [[chunk_biome_id] * 4 for _ in range(4)]
            for bz_i in range(4):
                for bx_i in range(4):
                    wx_c = chunk_x * 16 + bx_i * 4
                    wz_c = chunk_z * 16 + bz_i * 4
                    surf_c = terrain.surface_height(wx_c, wz_c)
                    nm = terrain.biome_for_column_with_surf(wx_c, wz_c, surf_c)
                    corner_tab[bz_i][bx_i] = biome_name_to_id.get(nm, chunk_biome_id)

        biome_values: list[int] = []
        for by in range(4):
            sample_y = section_y + by * 4
            for bz_i in range(4):
                for bx_i in range(4):
                    if sample_y < 0:
                        biome_values.append(deep_dark_id)
                    else:
                        biome_values.append(corner_tab[bz_i][bx_i])
        biome_palette, biome_indices = build_palette_and_indices(biome_values)

        out += struct.pack(">h", non_air)
        out += encode_paletted_container(indices, palette, min_bits_per_entry=4)
        out += encode_paletted_container(biome_indices, biome_palette, min_bits_per_entry=1)
    return bytes(out), world_surface


def materialize_air_placeholder_chunk_column(
    chunk_x: int,
    chunk_z: int,
    world_min_y: int,
    world_height: int,
    chunk_biome_id: int,
    biome_name_to_id: dict[str, int],
) -> tuple[bytes, list[int]]:
    """All-air column + flat surface heightmap — valid ``chunkData`` for a MAP_CHUNK placeholder."""
    sections = world_height // 16
    assert_biome_id_range([chunk_biome_id])
    deep_dark_id = biome_name_to_id.get("minecraft:deep_dark", chunk_biome_id)
    world_surface = [world_min_y] * 256
    out = bytearray()
    for section_index in range(sections):
        section_y = world_min_y + section_index * 16
        block_values = [0] * 4096
        palette, indices = build_palette_and_indices(block_values)
        biome_values: list[int] = []
        for by in range(4):
            sample_y = section_y + by * 4
            for _bz_i in range(4):
                for _bx_i in range(4):
                    if sample_y < 0:
                        biome_values.append(deep_dark_id)
                    else:
                        biome_values.append(chunk_biome_id)
        biome_palette, biome_indices = build_palette_and_indices(biome_values)
        out += struct.pack(">h", 0)
        out += encode_paletted_container(indices, palette, min_bits_per_entry=4)
        out += encode_paletted_container(biome_indices, biome_palette, min_bits_per_entry=1)
    return bytes(out), world_surface
