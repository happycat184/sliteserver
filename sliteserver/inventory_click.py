"""Server-authoritative inventory clicks (Java 1.21.x ``Click Container``).

Parses only the packet header (window id, state id, slot, button, mode) and applies
vanilla-like rules using internal stacks — trailing ``changedSlots`` / ``Slot`` payloads
are ignored (not trusted). Cursor state lives on ``player_state`` as ``inv_cursor_*``.
"""

from __future__ import annotations

import io
import struct
from .inventory_slots import (
    PLAYER_INV_HOTBAR_FIRST,
    PLAYER_INV_HOTBAR_LAST,
    PLAYER_INV_OFFHAND,
    PLAYER_INV_SLOT_COUNT,
    PLAYER_INV_STORAGE_FIRST,
    PLAYER_INV_STORAGE_LAST,
    item_max_stack,
)
from .protocol.codec import PacketCodec

# ServerboundContainerClickPacket ``mode`` (ClickType / ContainerClickAction).
CLICK_PICKUP = 0
CLICK_QUICK_MOVE = 1
CLICK_SWAP = 2
CLICK_CLONE = 3
CLICK_THROW = 4
CLICK_QUICK_CRAFT = 5
CLICK_PICKUP_ALL = 6

# Chest ``minecraft:generic_9x3`` + player inventory (wiki.vg slot indices).
CHEST_CONTAINER_LAST = 26
CHEST_STORAGE_FIRST = 27
CHEST_STORAGE_LAST = 53
CHEST_HOTBAR_FIRST = 54
CHEST_HOTBAR_LAST = 62
# Chest GUI: 27 container + 27 player storage rows + 9 hotbar (wiki.vg).
CHEST_GUI_SLOT_COUNT = 63


def parse_click_container_header(payload: bytes) -> tuple[int, int, int, int, int]:
    """Return ``(window_id, state_id, slot, button, mode)``. Slot is signed i16 (-1 for none)."""
    stream = io.BytesIO(payload)
    window_id = PacketCodec.read_varint(stream)
    state_id = PacketCodec.read_varint(stream)
    raw = stream.read(2)
    if len(raw) != 2:
        raise EOFError("slot")
    slot = struct.unpack(">h", raw)[0]
    bt = stream.read(1)
    if len(bt) != 1:
        raise EOFError("button")
    button = bt[0]
    mode = PacketCodec.read_varint(stream)
    return window_id, state_id, slot, button, mode


def _get_player_slot(
    ps: dict, protocol_slot: int
) -> tuple[int | None, int]:
    """Read stack at player inventory window slot (0–45)."""
    if protocol_slot <= 4:
        return None, 0
    if protocol_slot == 5:
        i = 0
    elif protocol_slot == 6:
        i = 1
    elif protocol_slot == 7:
        i = 2
    elif protocol_slot == 8:
        i = 3
    else:
        i = -1
    if 0 <= i <= 3:
        aids = ps.get("armor_item_id") or [None] * 4
        ac = ps.get("armor_item_count") or [0] * 4
        hid = aids[i] if i < len(aids) else None
        cnt = int(ac[i]) if i < len(ac) else 0
        if hid is None or cnt <= 0:
            return None, 0
        return int(hid), cnt
    if PLAYER_INV_STORAGE_FIRST <= protocol_slot <= PLAYER_INV_STORAGE_LAST:
        idx = protocol_slot - PLAYER_INV_STORAGE_FIRST
        sids = ps.get("storage_item_id") or [None] * 27
        sc = ps.get("storage_item_count") or [0] * 27
        hid = sids[idx] if idx < len(sids) else None
        cnt = int(sc[idx]) if idx < len(sc) else 0
        if hid is None or cnt <= 0:
            return None, 0
        return int(hid), cnt
    if PLAYER_INV_HOTBAR_FIRST <= protocol_slot <= PLAYER_INV_HOTBAR_LAST:
        hi = protocol_slot - PLAYER_INV_HOTBAR_FIRST
        hids = ps.get("hotbar_item_id") or [None] * 9
        hc = ps.get("hotbar_item_count") or [0] * 9
        hid = hids[hi] if hi < len(hids) else None
        cnt = int(hc[hi]) if hi < len(hc) else 0
        if hid is None or cnt <= 0:
            return None, 0
        return int(hid), cnt
    if protocol_slot == PLAYER_INV_OFFHAND:
        oid = ps.get("offhand_item_id")
        oc = int(ps.get("offhand_item_count", 0))
        if oid is None or oc <= 0:
            return None, 0
        return int(oid), oc
    return None, 0


def _set_player_slot(ps: dict, protocol_slot: int, item_id: int | None, count: int) -> None:
    cnt = max(0, int(count))
    if item_id is None or cnt <= 0:
        item_id, cnt = None, 0
    if protocol_slot <= 4:
        return
    if protocol_slot == 5:
        i = 0
    elif protocol_slot == 6:
        i = 1
    elif protocol_slot == 7:
        i = 2
    elif protocol_slot == 8:
        i = 3
    else:
        i = -1
    if 0 <= i <= 3:
        aids = ps.setdefault("armor_item_id", [None] * 4)
        ac = ps.setdefault("armor_item_count", [0] * 4)
        aids[i] = item_id
        ac[i] = cnt
        return
    if PLAYER_INV_STORAGE_FIRST <= protocol_slot <= PLAYER_INV_STORAGE_LAST:
        idx = protocol_slot - PLAYER_INV_STORAGE_FIRST
        sids = ps.setdefault("storage_item_id", [None] * 27)
        sc = ps.setdefault("storage_item_count", [0] * 27)
        sids[idx] = item_id
        sc[idx] = cnt
        return
    if PLAYER_INV_HOTBAR_FIRST <= protocol_slot <= PLAYER_INV_HOTBAR_LAST:
        hi = protocol_slot - PLAYER_INV_HOTBAR_FIRST
        hids = ps.setdefault("hotbar_item_id", [None] * 9)
        hc = ps.setdefault("hotbar_item_count", [0] * 9)
        hids[hi] = item_id
        hc[hi] = cnt
        return
    if protocol_slot == PLAYER_INV_OFFHAND:
        ps["offhand_item_id"] = item_id
        ps["offhand_item_count"] = cnt


def _cursor_get(ps: dict) -> tuple[int | None, int]:
    return ps.get("inv_cursor_item_id"), int(ps.get("inv_cursor_item_count", 0))


def _cursor_set(ps: dict, item_id: int | None, count: int) -> None:
    cnt = max(0, int(count))
    if item_id is None or cnt <= 0:
        ps["inv_cursor_item_id"] = None
        ps["inv_cursor_item_count"] = 0
    else:
        ps["inv_cursor_item_id"] = int(item_id)
        ps["inv_cursor_item_count"] = cnt


def _pickup_merge_stacks(iid_a: int, ca: int, iid_b: int, cb: int) -> tuple[int | None, int, int | None, int]:
    """Merge stack b into a where same id; returns new (a_id, a_cnt, b_id, b_cnt)."""
    if iid_a == iid_b:
        max_s = item_max_stack(iid_a)
        room = max_s - ca
        take = min(room, cb)
        ca += take
        cb -= take
        if cb <= 0:
            return iid_a, ca, None, 0
        return iid_a, ca, iid_b, cb
    return iid_a, ca, iid_b, cb


def apply_player_inventory_pickup(
    ps: dict, protocol_slot: int, button: int
) -> bool:
    """
    ``CLICK_PICKUP`` for player inventory window (slots 0–45; -999 outside).
    Left/right click pickup/place/swap. Returns True if state changed.
    """
    # Outside inventory: drop cursor (no item entity yet).
    if protocol_slot == -999:
        cid, cc = _cursor_get(ps)
        if cid is None or cc <= 0:
            return False
        _cursor_set(ps, None, 0)
        return True

    if not (0 <= protocol_slot < PLAYER_INV_SLOT_COUNT):
        return False

    cid, cc = _cursor_get(ps)
    sid, sc = _get_player_slot(ps, protocol_slot)

    left = button == 0
    right = button == 1
    if not left and not right:
        return False

    changed = False

    if cid is None or cc <= 0:
        # Empty cursor — pick from slot
        if sid is None or sc <= 0:
            return False
        if left:
            _set_player_slot(ps, protocol_slot, None, 0)
            _cursor_set(ps, sid, sc)
            changed = True
        else:
            half = max(1, (sc + 1) // 2)
            leave = sc - half
            if leave <= 0:
                _set_player_slot(ps, protocol_slot, None, 0)
            else:
                _set_player_slot(ps, protocol_slot, sid, leave)
            _cursor_set(ps, sid, half)
            changed = True
        return changed

    # Cursor has items
    if sid is None or sc <= 0:
        if left:
            _set_player_slot(ps, protocol_slot, cid, cc)
            _cursor_set(ps, None, 0)
            changed = True
        else:
            _set_player_slot(ps, protocol_slot, cid, 1)
            if cc <= 1:
                _cursor_set(ps, None, 0)
            else:
                _cursor_set(ps, cid, cc - 1)
            changed = True
        return changed

    # Both non-empty
    if sid == cid:
        na, nc_a, nb, nc_b = _pickup_merge_stacks(cid, cc, sid, sc)
        _cursor_set(ps, na, nc_a)
        _set_player_slot(ps, protocol_slot, nb, nc_b)
        changed = True
        return changed

    # Swap
    _set_player_slot(ps, protocol_slot, cid, cc)
    _cursor_set(ps, sid, sc)
    return True


def _distribute_to_hotbar(ps: dict, item_id: int, remaining: int) -> int:
    max_s = item_max_stack(item_id)
    ps.setdefault("hotbar_item_id", [None] * 9)
    ps.setdefault("hotbar_item_count", [0] * 9)
    r = remaining
    for hi in range(9):
        if r <= 0:
            break
        hh = ps["hotbar_item_id"][hi]
        hc = int(ps["hotbar_item_count"][hi])
        if hh == item_id:
            room = max_s - hc
            if room <= 0:
                continue
            take = min(room, r)
            ps["hotbar_item_count"][hi] = hc + take
            r -= take
        elif hh is None:
            take = min(max_s, r)
            ps["hotbar_item_id"][hi] = item_id
            ps["hotbar_item_count"][hi] = take
            r -= take
    return r


def _distribute_to_storage(ps: dict, item_id: int, remaining: int) -> int:
    max_s = item_max_stack(item_id)
    ps.setdefault("storage_item_id", [None] * 27)
    ps.setdefault("storage_item_count", [0] * 27)
    r = remaining
    for si in range(27):
        if r <= 0:
            break
        hh = ps["storage_item_id"][si]
        hc = int(ps["storage_item_count"][si])
        if hh == item_id:
            room = max_s - hc
            if room <= 0:
                continue
            take = min(room, r)
            ps["storage_item_count"][si] = hc + take
            r -= take
        elif hh is None:
            take = min(max_s, r)
            ps["storage_item_id"][si] = item_id
            ps["storage_item_count"][si] = take
            r -= take
    return r


def _quick_move_stack(ps: dict, from_slot: int, item_id: int, count: int) -> bool:
    """Shift-click: move entire stack toward hotbar (from storage) or storage (from hotbar)."""
    if item_id is None or count <= 0:
        return False
    max_s = item_max_stack(item_id)
    remaining = count

    if PLAYER_INV_STORAGE_FIRST <= from_slot <= PLAYER_INV_STORAGE_LAST:
        idx0 = from_slot - PLAYER_INV_STORAGE_FIRST
        ps.setdefault("storage_item_id", [None] * 27)
        ps.setdefault("storage_item_count", [0] * 27)
        ps["storage_item_id"][idx0] = None
        ps["storage_item_count"][idx0] = 0
        remaining = _distribute_to_hotbar(ps, item_id, remaining)
        if remaining > 0:
            remaining = _distribute_to_storage(ps, item_id, remaining)
        if remaining > 0:
            ps["storage_item_id"][idx0] = item_id
            ps["storage_item_count"][idx0] = remaining
        return True

    if PLAYER_INV_HOTBAR_FIRST <= from_slot <= PLAYER_INV_HOTBAR_LAST:
        hi0 = from_slot - PLAYER_INV_HOTBAR_FIRST
        ps.setdefault("hotbar_item_id", [None] * 9)
        ps.setdefault("hotbar_item_count", [0] * 9)
        ps["hotbar_item_id"][hi0] = None
        ps["hotbar_item_count"][hi0] = 0
        remaining = _distribute_to_storage(ps, item_id, remaining)
        if remaining > 0:
            ps["hotbar_item_id"][hi0] = item_id
            ps["hotbar_item_count"][hi0] = remaining
        return True

    oid, oc = _get_player_slot(ps, from_slot)
    if oid is None or oc <= 0:
        return False
    ii = int(oid)
    _set_player_slot(ps, from_slot, None, 0)
    r = _distribute_to_storage(ps, ii, oc)
    if r > 0:
        r = _distribute_to_hotbar(ps, ii, r)
    if r > 0:
        _set_player_slot(ps, from_slot, ii, r)
        return False
    return True


def apply_player_inventory_click(ps: dict, protocol_slot: int, button: int, mode: int) -> bool:
    """Apply one click to player-only inventory (window 0). Returns True if mutated."""
    if mode == CLICK_PICKUP:
        return apply_player_inventory_pickup(ps, protocol_slot, button)
    if mode == CLICK_QUICK_MOVE:
        if protocol_slot == -999:
            return False
        if not (0 <= protocol_slot < PLAYER_INV_SLOT_COUNT):
            return False
        oid, oc = _get_player_slot(ps, protocol_slot)
        if oid is None or oc <= 0:
            return False
        return _quick_move_stack(ps, protocol_slot, oid, oc)
    if mode == CLICK_SWAP:
        # Button 0–8 = hotbar swap target
        hb = int(button) % 9
        if protocol_slot == -999 or not (0 <= protocol_slot < PLAYER_INV_SLOT_COUNT):
            return False
        ph = PLAYER_INV_HOTBAR_FIRST + hb
        a_id, a_c = _get_player_slot(ps, protocol_slot)
        b_id, b_c = _get_player_slot(ps, ph)
        _set_player_slot(ps, protocol_slot, b_id, b_c)
        _set_player_slot(ps, ph, a_id, a_c)
        return True
    if mode == CLICK_THROW:
        # Drop single / stack from slot (button 0 = all, 1 = single) — cursor empty
        if protocol_slot == -999:
            return False
        cid, cc = _cursor_get(ps)
        if cid is not None and cc > 0:
            return False
        if not (0 <= protocol_slot < PLAYER_INV_SLOT_COUNT):
            return False
        oid, oc = _get_player_slot(ps, protocol_slot)
        if oid is None or oc <= 0:
            return False
        if button == 0:
            _set_player_slot(ps, protocol_slot, None, 0)
            return True
        if button == 1:
            if oc <= 1:
                _set_player_slot(ps, protocol_slot, None, 0)
            else:
                _set_player_slot(ps, protocol_slot, oid, oc - 1)
            return True
        return False
    if mode in (CLICK_QUICK_CRAFT, CLICK_PICKUP_ALL, CLICK_CLONE):
        return False
    return False


def chest_gui_slot_to_player_protocol_slot(slot: int) -> int | None:
    """
    Map chest ``generic_9x3`` GUI index to standalone player inventory protocol slot.
    Returns None for chest/container slots 0–26.
    """
    if CHEST_STORAGE_FIRST <= slot <= CHEST_STORAGE_LAST:
        return PLAYER_INV_STORAGE_FIRST + (slot - CHEST_STORAGE_FIRST)
    if CHEST_HOTBAR_FIRST <= slot <= CHEST_HOTBAR_LAST:
        return PLAYER_INV_HOTBAR_FIRST + (slot - CHEST_HOTBAR_FIRST)
    return None
