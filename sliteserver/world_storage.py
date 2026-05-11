"""Persist pristine chunk column payloads (encoded chunkData + heightmap) under world_dir."""

from __future__ import annotations

import pickle
from pathlib import Path

_CHUNK_FORMAT_VERSION = 1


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
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(pickle.dumps(payload, protocol=4))
    tmp.replace(path)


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
