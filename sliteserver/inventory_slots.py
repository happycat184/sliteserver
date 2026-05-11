"""Hotbar Slot encoding (protocol 769 ``Slot``) + stack sizes from mc-data ``items.json``."""

from __future__ import annotations

import json
from .mc_resources import mc_data_dir
from .protocol.codec import PacketCodec

_ITEM_MAX_STACK: dict[int, int] | None = None


def _load_max_stacks() -> dict[int, int]:
    global _ITEM_MAX_STACK
    if _ITEM_MAX_STACK is not None:
        return _ITEM_MAX_STACK
    out: dict[int, int] = {}
    path = mc_data_dir() / "items.json"
    if path.is_file():
        try:
            for it in json.loads(path.read_text(encoding="utf-8")):
                out[int(it["id"])] = max(1, int(it.get("stackSize", 64)))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _ITEM_MAX_STACK = out
    return _ITEM_MAX_STACK


def item_max_stack(item_id: int) -> int:
    return _load_max_stacks().get(item_id, 64)


def encode_slot_bytes(item_id: int | None, count: int) -> bytes:
    """Encode single Slot for set_slot / window_items."""
    if item_id is None or count <= 0:
        return PacketCodec.write_varint(0)
    return (
        PacketCodec.write_varint(count)
        + PacketCodec.write_varint(item_id)
        + PacketCodec.write_varint(0)
        + PacketCodec.write_varint(0)
    )


def hotbar_network_slot_index(hotbar_index: int) -> int:
    """Player inventory window 0: hotbar uses slots 36–44 (JE wiki)."""
    return 36 + int(hotbar_index) % 9


# --- Player inventory window id 0 (protocol slot indices for Set Slot / Window Items) ---
PLAYER_INV_SLOT_COUNT = 46
# 0 crafting result; 1–4 crafting grid (ignored by SLite persistence)
PLAYER_INV_ARMOR_BOOTS = 5
PLAYER_INV_ARMOR_LEGGINGS = 6
PLAYER_INV_ARMOR_CHEST = 7
PLAYER_INV_ARMOR_HELMET = 8
PLAYER_INV_STORAGE_FIRST = 9
PLAYER_INV_STORAGE_LAST = 35
PLAYER_INV_HOTBAR_FIRST = 36
PLAYER_INV_HOTBAR_LAST = 44
PLAYER_INV_OFFHAND = 45


def try_merge_into_hotbar(
    hotbar_item_id: list[int | None],
    hotbar_item_count: list[int],
    item_id: int,
    count: int,
) -> tuple[list[tuple[int, int]], int]:
    """
    Merge ``count`` of ``item_id`` into hotbar stacks (same id stacks first, then empty slots).
    Returns (list of (slot_index, new_count_in_slot), leftover_not_added).
    """
    max_s = item_max_stack(item_id)
    remaining = int(count)
    updates: list[tuple[int, int]] = []
    if remaining <= 0:
        return [], 0

    for i in range(9):
        if remaining <= 0:
            break
        if hotbar_item_id[i] == item_id:
            cur = int(hotbar_item_count[i])
            room = max_s - cur
            if room <= 0:
                continue
            take = min(room, remaining)
            hotbar_item_count[i] = cur + take
            remaining -= take
            updates.append((i, hotbar_item_count[i]))

    for i in range(9):
        if remaining <= 0:
            break
        if hotbar_item_id[i] is None:
            take = min(max_s, remaining)
            hotbar_item_id[i] = item_id
            hotbar_item_count[i] = take
            remaining -= take
            updates.append((i, hotbar_item_count[i]))

    return updates, remaining


def try_merge_into_storage(
    storage_item_id: list[int | None],
    storage_item_count: list[int],
    item_id: int,
    count: int,
) -> tuple[list[tuple[int, int]], int]:
    """
    Merge into main inventory (27 slots), same semantics as hotbar.
    Returns (list of (storage_index 0..26, new_count), leftover).
    """
    max_s = item_max_stack(item_id)
    remaining = int(count)
    updates: list[tuple[int, int]] = []
    if remaining <= 0:
        return [], 0

    n = min(27, len(storage_item_id), len(storage_item_count))
    for i in range(n):
        if remaining <= 0:
            break
        if storage_item_id[i] == item_id:
            cur = int(storage_item_count[i])
            room = max_s - cur
            if room <= 0:
                continue
            take = min(room, remaining)
            storage_item_count[i] = cur + take
            remaining -= take
            updates.append((i, storage_item_count[i]))

    for i in range(n):
        if remaining <= 0:
            break
        if storage_item_id[i] is None:
            take = min(max_s, remaining)
            storage_item_id[i] = item_id
            storage_item_count[i] = take
            remaining -= take
            updates.append((i, storage_item_count[i]))

    return updates, remaining
