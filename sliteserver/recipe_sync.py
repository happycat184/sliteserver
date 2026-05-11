"""Load Prismarine ``recipes.json`` and emit ``recipe_book_add`` batches (shaped + shapeless only)."""

from __future__ import annotations

import json
from pathlib import Path

from .protocol.packet_ids import (
    PLAY_CB_DECLARE_RECIPES,
    PLAY_CB_RECIPE_BOOK_ADD,
    PLAY_CB_RECIPE_BOOK_SETTINGS,
)
from .recipe_wire import (
    build_declare_recipes_empty,
    build_recipe_book_add_packet,
    build_recipe_book_settings_default,
    encode_recipe_book_entry,
    recipe_display_shaped,
    recipe_display_shapeless,
)

_BATCH = 56


def _recipes_path() -> Path:
    return (
        Path(__file__).resolve().parent.parent.parent
        / "node_modules"
        / "minecraft-data"
        / "minecraft-data"
        / "data"
        / "pc"
        / "1.21.4"
        / "recipes.json"
    )


def _normalize_shaped(in_shape: list) -> tuple[int, int, list[int | None]]:
    rows: list[list] = [list(r) for r in in_shape]
    h = len(rows)
    w = max((len(r) for r in rows), default=0)
    flat: list[int | None] = []
    for row in rows:
        for ci in range(w):
            if ci < len(row):
                c = row[ci]
                flat.append(None if c is None else int(c))
            else:
                flat.append(None)
    return w, h, flat


def iter_recipe_book_entries() -> list[bytes]:
    path = _recipes_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []

    out: list[bytes] = []
    disp = 0
    for _rk, variants in data.items():
        if not isinstance(variants, list):
            continue
        for rec in variants:
            if not isinstance(rec, dict):
                continue
            try:
                res = rec.get("result")
                if not isinstance(res, dict) or "id" not in res:
                    continue
                rid = int(res["id"])
                if rid <= 0:
                    continue
                rc = max(1, int(res.get("count", 1)))
                if "inShape" in rec:
                    shape = rec["inShape"]
                    if not isinstance(shape, list) or not shape:
                        continue
                    w, h, flat = _normalize_shaped(shape)
                    if w * h != len(flat):
                        continue
                    if any(c is not None and int(c) <= 0 for c in flat):
                        continue
                    rd = recipe_display_shaped(w, h, flat, rid, rc)
                elif "ingredients" in rec:
                    ing = rec["ingredients"]
                    if not isinstance(ing, list) or not ing:
                        continue
                    if not all(isinstance(x, int) for x in ing):
                        continue
                    ids = [int(x) for x in ing]
                    if any(i <= 0 for i in ids):
                        continue
                    rd = recipe_display_shapeless(ids, rid, rc)
                else:
                    continue
                out.append(encode_recipe_book_entry(disp, rd))
                disp += 1
            except (TypeError, ValueError, KeyError):
                continue
    return out


def iter_recipe_book_batches():
    """Yield payload bytes for each ``recipe_book_add`` chunk."""
    entries = iter_recipe_book_entries()
    for i in range(0, len(entries), _BATCH):
        chunk = entries[i : i + _BATCH]
        yield build_recipe_book_add_packet(chunk, replace=(i == 0))


def login_recipe_sync_packets() -> list[tuple[int, bytes]]:
    """(packet_id, payload) sequence for play-state login."""
    seq: list[tuple[int, bytes]] = [(PLAY_CB_DECLARE_RECIPES, build_declare_recipes_empty())]
    for pl in iter_recipe_book_batches():
        seq.append((PLAY_CB_RECIPE_BOOK_ADD, pl))
    seq.append((PLAY_CB_RECIPE_BOOK_SETTINGS, build_recipe_book_settings_default()))
    return seq
