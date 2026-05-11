"""Persist pristine chunk column payloads (encoded chunkData + heightmap) under world_dir."""

from __future__ import annotations

import os
import pickle
from pathlib import Path

_CHUNK_FORMAT_VERSION = 1
_BLOCK_OVERRIDES_VERSION = 1


def _atomic_write_bytes(path: Path, data: bytes, *, fsync: bool = True) -> None:
    """Write via temp + replace; fsync temp before replace so data survives unexpected shutdown."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        if fsync:
            os.fsync(f.fileno())
    tmp.replace(path)


def chunk_column_exists_on_disk(world_dir: Path, chunk_x: int, chunk_z: int) -> bool:
    """Fast check without unpickling — used to skip redundant prefetch/encode jobs."""
    return chunk_column_path(world_dir, chunk_x, chunk_z).is_file() or legacy_spawn_chunk_path(
        world_dir, chunk_x, chunk_z
    ).is_file()


def chunk_column_path(world_dir: Path, chunk_x: int, chunk_z: int) -> Path:
    """Primary location for saved columns (all explored/generated pristine terrain)."""
    return world_dir / "chunks" / f"c.{chunk_x}.{chunk_z}.bin"


def legacy_spawn_chunk_path(world_dir: Path, chunk_x: int, chunk_z: int) -> Path:
    """Older layout used only for loading migration."""
    return world_dir / "spawn_chunks" / f"c.{chunk_x}.{chunk_z}.bin"


def load_chunk_file(path: Path) -> tuple[bytes, tuple[int, ...]] | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        obj = pickle.loads(raw)
        if not isinstance(obj, dict) or obj.get("v") != _CHUNK_FORMAT_VERSION:
            return None
        data = obj.get("data")
        surface = obj.get("surface")
        if not isinstance(data, (bytes, bytearray)):
            return None
        if not isinstance(surface, tuple) or len(surface) != 256:
            return None
        return bytes(data), surface
    except (OSError, pickle.UnpicklingError, TypeError, KeyError):
        return None


def load_chunk_column_from_disk(world_dir: Path, chunk_x: int, chunk_z: int) -> tuple[bytes, tuple[int, ...]] | None:
    """Try ``chunks/`` then legacy ``spawn_chunks/``."""
    hit = load_chunk_file(chunk_column_path(world_dir, chunk_x, chunk_z))
    if hit is not None:
        return hit
    return load_chunk_file(legacy_spawn_chunk_path(world_dir, chunk_x, chunk_z))


def save_chunk_column(
    world_dir: Path,
    chunk_x: int,
    chunk_z: int,
    chunk_data: bytes,
    world_surface: tuple[int, ...],
    *,
    fsync: bool = True,
) -> None:
    """Write under ``world_dir/chunks/`` only (new canonical layout)."""
    world_dir.mkdir(parents=True, exist_ok=True)
    path = chunk_column_path(world_dir, chunk_x, chunk_z)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "v": _CHUNK_FORMAT_VERSION,
        "data": chunk_data,
        "surface": world_surface,
    }
    _atomic_write_bytes(path, pickle.dumps(payload, protocol=4), fsync=fsync)


def block_overrides_path(world_dir: Path) -> Path:
    """Sparse placed/broken block deltas (authoritative with ``FlatWorld._block_overrides``)."""
    return world_dir / "slite_block_overrides.pkl"


def save_block_overrides(
    world_dir: Path,
    overrides: dict[tuple[int, int, int], int],
    *,
    fsync: bool = True,
) -> None:
    """Persist override map so restarts restore dig/place without relying on chunk pickles alone."""
    world_dir.mkdir(parents=True, exist_ok=True)
    path = block_overrides_path(world_dir)
    payload = {
        "v": _BLOCK_OVERRIDES_VERSION,
        "pairs": [(tuple(k), int(v)) for k, v in overrides.items()],
    }
    _atomic_write_bytes(path, pickle.dumps(payload, protocol=4), fsync=fsync)


def load_block_overrides(world_dir: Path) -> dict[tuple[int, int, int], int]:
    path = block_overrides_path(world_dir)
    if not path.is_file():
        return {}
    try:
        raw = pickle.loads(path.read_bytes())
        if not isinstance(raw, dict) or raw.get("v") != _BLOCK_OVERRIDES_VERSION:
            return {}
        pairs = raw.get("pairs")
        if not isinstance(pairs, list):
            return {}
        out: dict[tuple[int, int, int], int] = {}
        for row in pairs:
            if (
                isinstance(row, (list, tuple))
                and len(row) == 2
                and isinstance(row[0], tuple)
                and len(row[0]) == 3
            ):
                x, y, z = int(row[0][0]), int(row[0][1]), int(row[0][2])
                out[(x, y, z)] = int(row[1])
        return out
    except (OSError, pickle.UnpicklingError, TypeError, ValueError, KeyError):
        return {}


def invalidate_chunk_column_files(world_dir: Path, chunk_x: int, chunk_z: int) -> None:
    """Remove saved pristine payload when the column is modified (overrides / redstone)."""
    for path in (
        chunk_column_path(world_dir, chunk_x, chunk_z),
        legacy_spawn_chunk_path(world_dir, chunk_x, chunk_z),
    ):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
