"""Persist per-player state under ``world/playerdata/<UUID>.dat`` (gzip + NBT).

Uses vanilla-shaped tags: ``Pos``, ``Rotation``, ``Health``, hunger, XP, ``Inventory`` (slots 0–35),
``ArmorItems`` (boots→helmet), ``HandItems`` (main hand, offhand). ``LiteAbilityFlags`` for abilities.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from nbtlib import Byte, Compound, Double, File, Float, Int, List, String

from .mc_resources import mc_data_dir

log = logging.getLogger("sliteserver.playerdata")

_item_id_to_name: dict[int, str] | None = None
_item_name_to_id: dict[str, int] | None = None

# Legacy Inventory slot ids when armor lived in ``Inventory`` (still seen in old worlds).
_LEGACY_ARMOR_BOOTS = 100
_LEGACY_ARMOR_LEGGINGS = 101
_LEGACY_ARMOR_CHEST = 102
_LEGACY_ARMOR_HELMET = 103


def _load_item_maps() -> tuple[dict[int, str], dict[str, int]]:
    global _item_id_to_name, _item_name_to_id
    if _item_id_to_name is not None and _item_name_to_id is not None:
        return _item_id_to_name, _item_name_to_id
    id_to: dict[int, str] = {}
    name_to: dict[str, int] = {}
    path = mc_data_dir() / "items.json"
    if path.is_file():
        try:
            for it in json.loads(path.read_text(encoding="utf-8")):
                iid = int(it["id"])
                nm = str(it["name"]).strip()
                id_to[iid] = nm
                name_to[nm] = iid
                name_to["minecraft:" + nm] = iid
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _item_id_to_name = id_to
    _item_name_to_id = name_to
    return id_to, name_to


def item_registry_name(item_id: int) -> str | None:
    id_to, _ = _load_item_maps()
    return id_to.get(item_id)


def item_id_for_registry_name(name: str) -> int | None:
    _, name_to = _load_item_maps()
    key = name.strip()
    if key in name_to:
        return name_to[key]
    if not key.startswith("minecraft:"):
        return name_to.get("minecraft:" + key)
    short = key.split(":", 1)[-1]
    return name_to.get(short)


def _norm_registry_item_name(nm: str) -> str:
    n = nm.strip()
    if not n:
        return ""
    if ":" not in n:
        return "minecraft:" + n
    return n


def _item_compound(slot: int, item_id: int, count: int) -> Compound:
    nm = item_registry_name(int(item_id))
    if nm is None:
        nm = f"unknown_item_{int(item_id)}"
    nm = _norm_registry_item_name(nm)
    return Compound(
        {
            "Slot": Byte(int(slot)),
            "id": String(nm),
            "Count": Byte(max(1, min(127, int(count)))),
        }
    )


def _parse_item_stack(tag: Compound) -> tuple[int | None, int]:
    raw_id = tag.get("id")
    item_name = str(raw_id) if raw_id is not None else ""
    cnt_raw = tag.get("Count", tag.get("count"))
    try:
        cnt = int(cnt_raw)
    except (TypeError, ValueError):
        cnt = 0
    iid = item_id_for_registry_name(item_name)
    if iid is None or cnt <= 0:
        return None, 0
    return iid, min(cnt, 127)


def player_dat_path(world_dir: Path, uid: uuid.UUID) -> Path:
    """Vanilla-style dashed UUID filename."""
    return world_dir / "playerdata" / f"{uid}.dat"


def load_player_dat(world_dir: Path, uid: uuid.UUID) -> dict[str, Any] | None:
    """Return a plain dict for merging into ``player_state``, or ``None`` if missing/unreadable."""
    path = player_dat_path(world_dir, uid)
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rb") as gz:
            raw = gz.read()
        root_file = File.parse(io.BytesIO(raw))
        root = dict(root_file)
        out: dict[str, Any] = {}

        pos = root.get("Pos")
        if isinstance(pos, List) and len(pos) >= 3:
            out["x"] = float(pos[0])
            out["y"] = float(pos[1])
            out["z"] = float(pos[2])

        rot = root.get("Rotation")
        if isinstance(rot, List) and len(rot) >= 2:
            out["yaw"] = float(rot[0])
            out["pitch"] = float(rot[1])

        if "Health" in root:
            try:
                out["health"] = float(root["Health"])
            except (TypeError, ValueError):
                pass
        if "foodLevel" in root:
            try:
                out["food"] = int(root["foodLevel"])
            except (TypeError, ValueError):
                pass
        if "foodSaturationLevel" in root:
            try:
                out["saturation"] = float(root["foodSaturationLevel"])
            except (TypeError, ValueError):
                pass
        if "foodExhaustionLevel" in root:
            try:
                out["exhaustion"] = float(root["foodExhaustionLevel"])
            except (TypeError, ValueError):
                pass
        if "XpLevel" in root:
            try:
                out["xp_level"] = int(root["XpLevel"])
            except (TypeError, ValueError):
                pass
        if "XpTotal" in root:
            try:
                out["total_xp"] = int(root["XpTotal"])
            except (TypeError, ValueError):
                pass
        if "XpP" in root:
            try:
                out["experience_bar"] = float(root["XpP"])
            except (TypeError, ValueError):
                pass
        if "SelectedItemSlot" in root:
            try:
                out["selected_hotbar"] = int(root["SelectedItemSlot"]) % 9
            except (TypeError, ValueError):
                pass
        if "playerGameType" in root:
            try:
                gt = int(root["playerGameType"])
                gm = {0: "survival", 1: "creative", 2: "adventure", 3: "spectator"}.get(gt)
                if gm:
                    out["gamemode"] = gm
            except (TypeError, ValueError):
                pass

        la = root.get("LiteAbilityFlags")
        if la is not None:
            try:
                out["ability_flags"] = int(la)
            except (TypeError, ValueError):
                pass

        hid = [None] * 9
        hc = [0] * 9
        sid = [None] * 27
        sc = [0] * 27
        aid = [None] * 4
        ac = [0] * 4

        arm = root.get("ArmorItems")
        if isinstance(arm, List) and len(arm) >= 4:
            for i in range(4):
                el = arm[i]
                if isinstance(el, Compound) and el:
                    ii, cc = _parse_item_stack(el)
                    aid[i] = ii
                    ac[i] = cc if ii is not None else 0

        inv = root.get("Inventory")
        if isinstance(inv, List):
            for tag in inv:
                if not isinstance(tag, Compound):
                    continue
                try:
                    slot = int(tag.get("Slot", -1))
                except (TypeError, ValueError):
                    continue
                ii, cc = _parse_item_stack(tag)
                if 0 <= slot <= 8:
                    hid[slot] = ii
                    hc[slot] = cc if ii is not None else 0
                elif 9 <= slot <= 35:
                    idx = slot - 9
                    if idx < 27:
                        sid[idx] = ii
                        sc[idx] = cc if ii is not None else 0

        if isinstance(inv, List):
            legacy_map = (
                (_LEGACY_ARMOR_BOOTS, 0),
                (_LEGACY_ARMOR_LEGGINGS, 1),
                (_LEGACY_ARMOR_CHEST, 2),
                (_LEGACY_ARMOR_HELMET, 3),
            )
            for tag in inv:
                if not isinstance(tag, Compound):
                    continue
                try:
                    slot = int(tag.get("Slot", -1))
                except (TypeError, ValueError):
                    continue
                for legacy_slot, aidx in legacy_map:
                    if slot != legacy_slot:
                        continue
                    if aid[aidx] is not None:
                        continue
                    ii, cc = _parse_item_stack(tag)
                    aid[aidx] = ii
                    ac[aidx] = cc if ii is not None else 0

        hands = root.get("HandItems")
        oid: int | None = None
        oc = 0
        if isinstance(hands, List) and len(hands) >= 2:
            off = hands[1]
            if isinstance(off, Compound) and off:
                oid, oc = _parse_item_stack(off)

        out["hotbar_item_id"] = hid
        out["hotbar_item_count"] = hc
        out["storage_item_id"] = sid
        out["storage_item_count"] = sc
        out["armor_item_id"] = aid
        out["armor_item_count"] = ac
        out["offhand_item_id"] = oid
        out["offhand_item_count"] = oc if oid is not None else 0

        return out if out else None
    except Exception as exc:
        log.warning("Could not load playerdata %s: %s", path, exc)
        return None


def list_saved_player_positions(world_dir: Path) -> list[tuple[float, float, float]]:
    """Scan ``playerdata/*.dat`` for ``Pos`` entries (startup chunk warmup)."""
    pd = world_dir / "playerdata"
    if not pd.is_dir():
        return []
    out: list[tuple[float, float, float]] = []
    for path in sorted(pd.glob("*.dat")):
        try:
            uid = uuid.UUID(path.stem)
        except ValueError:
            continue
        data = load_player_dat(world_dir, uid)
        if not data:
            continue
        if "x" not in data or "z" not in data:
            continue
        out.append((float(data["x"]), float(data.get("y", 64.0)), float(data["z"])))
    return out


def save_player_dat(world_dir: Path, player_state: dict[str, Any]) -> None:
    """Write gzip+NBT for ``player_state`` (expects ``player_uuid`` key)."""
    uid = player_state.get("player_uuid")
    if uid is None:
        return
    if not isinstance(uid, uuid.UUID):
        try:
            uid = uuid.UUID(str(uid))
        except ValueError:
            return

    hid = player_state.get("hotbar_item_id") or [None] * 9
    hcnt = player_state.get("hotbar_item_count") or [0] * 9
    sid = player_state.get("storage_item_id") or [None] * 27
    scnt = player_state.get("storage_item_count") or [0] * 27
    aid = player_state.get("armor_item_id") or [None] * 4
    acnt = player_state.get("armor_item_count") or [0] * 4

    items: list[Compound] = []
    for i in range(9):
        iid = hid[i] if i < len(hid) else None
        cnt = int(hcnt[i]) if i < len(hcnt) else 0
        if iid is None or cnt <= 0:
            continue
        items.append(_item_compound(i, int(iid), cnt))
    for i in range(27):
        iid = sid[i] if i < len(sid) else None
        cnt = int(scnt[i]) if i < len(scnt) else 0
        if iid is None or cnt <= 0:
            continue
        items.append(_item_compound(9 + i, int(iid), cnt))

    armor_nbt: list[Compound] = []
    for i in range(4):
        iid = aid[i] if i < len(aid) else None
        cnt = int(acnt[i]) if i < len(acnt) else 0
        if iid is None or cnt <= 0:
            armor_nbt.append(Compound({}))
        else:
            nm = item_registry_name(int(iid))
            if nm is None:
                nm = f"unknown_item_{int(iid)}"
            nm = _norm_registry_item_name(nm)
            armor_nbt.append(
                Compound(
                    {
                        "id": String(nm),
                        "Count": Byte(max(1, min(127, cnt))),
                    }
                )
            )

    oh_id = player_state.get("offhand_item_id")
    oh_c = int(player_state.get("offhand_item_count", 0))
    if oh_id is None or oh_c <= 0:
        off_comp = Compound({})
    else:
        nm = item_registry_name(int(oh_id))
        if nm is None:
            nm = f"unknown_item_{int(oh_id)}"
        nm = _norm_registry_item_name(nm)
        off_comp = Compound(
            {"id": String(nm), "Count": Byte(max(1, min(127, oh_c)))}
        )

    gm = str(player_state.get("gamemode", "survival")).lower()
    player_game_type = {"survival": 0, "creative": 1, "adventure": 2, "spectator": 3}.get(gm, 0)

    root = Compound(
        {
            "SLiteDataVersion": Int(2),
            "Pos": List[Double](
                [
                    Double(float(player_state.get("x", 0.0))),
                    Double(float(player_state.get("y", 64.0))),
                    Double(float(player_state.get("z", 0.0))),
                ]
            ),
            "Rotation": List[Float](
                [
                    Float(float(player_state.get("yaw", 0.0))),
                    Float(float(player_state.get("pitch", 0.0))),
                ]
            ),
            "Dimension": String("minecraft:overworld"),
            "Health": Float(float(player_state.get("health", 20.0))),
            "foodLevel": Int(int(player_state.get("food", 20))),
            "foodSaturationLevel": Float(float(player_state.get("saturation", 5.0))),
            "foodExhaustionLevel": Float(float(player_state.get("exhaustion", 0.0))),
            "XpLevel": Int(int(player_state.get("xp_level", 0))),
            "XpP": Float(float(player_state.get("experience_bar", 0.0))),
            "XpTotal": Int(int(player_state.get("total_xp", 0))),
            "SelectedItemSlot": Int(int(player_state.get("selected_hotbar", 0)) % 9),
            "playerGameType": Int(player_game_type),
            "Inventory": List[Compound](items),
            "ArmorItems": List[Compound](armor_nbt),
            "HandItems": List[Compound]([Compound({}), off_comp]),
            "LiteAbilityFlags": Int(int(player_state.get("ability_flags", 0))),
        }
    )

    path = player_dat_path(world_dir, uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    File(root).write(buf, byteorder="big")
    tmp = path.with_suffix(".dat.tmp")
    try:
        with gzip.open(tmp, "wb", compresslevel=6) as gz:
            gz.write(buf.getvalue())
        tmp.replace(path)
    except OSError as exc:
        log.warning("Could not save playerdata %s: %s", path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
