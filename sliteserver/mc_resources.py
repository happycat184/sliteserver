"""Bundled Minecraft Java edition data files (Prismarine ``minecraft-data`` layout, no ``node_modules``)."""

from __future__ import annotations

from pathlib import Path

_MC_VERSION = "1.21.4"


def mc_data_dir(version: str | None = None) -> Path:
    """
    Directory containing ``blocks.json``, ``items.json``, ``recipes.json``, ``entities.json``, …

    Resolved relative to this package: ``<sliteserver project>/resources/<version>/``.
    """
    v = version if version is not None else _MC_VERSION
    return Path(__file__).resolve().parent.parent / "resources" / v
