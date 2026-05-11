"""Persist per-player state under ``world/playerdata/<UUID>.dat`` (gzip + NBT).

Mirrors Java Edition layout partially (``Pos``, ``Rotation``, ``Health``, hunger, XP,
``Inventory`` hotbar slots). Extra SLite fields use a ``Lite`` prefix for forward compatibility.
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

log = logging.getLogger("sliteserver.playerdata")

_ITEMS_JSON_REL = (
    Path(__file__).resolve().parent.parent.parent
    / "node_modules"
    / "minecraft-data"
    / "minecraft-data"
    / "data"
    / "pc"
    / "1.21.4"
    / "items.json"
)

_item_id_to_name: dict[int, str] | None = None
_item_name_to_id: dict[str, int] | None = None


def _load_item_maps() -> tuple[dict[int, str], dict[str, int]]:
    global _item_id_to_name, _item_name_to_id
    if _item_id_to_name is not None and _item_name_to_id is not None:
        return _item_id_to_name, _item_name_to_id
    id_to: dict[int, str] = {}
    name_to: dict[str, int] = {}
    path = _ITEMS_JSON_REL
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

        inv = root.get("Inventory")
        ids: list[int | None] = [None] * 9
        cnts = [0] * 9
        if isinstance(inv, List):
            for tag in inv:
                if not isinstance(tag, Compound):
                    continue
                try:
                    slot = int(tag.get("Slot", -1))
                except (TypeError, ValueError):
                    continue
                if not (0 <= slot <= 8):
                    continue
                raw_id = tag.get("id")
                item_name = str(raw_id) if raw_id is not None else ""
                cnt_raw = tag.get("Count", tag.get("count"))
                try:
                    cnt = int(cnt_raw)
                except (TypeError, ValueError):
                    cnt = 0
                iid = item_id_for_registry_name(item_name)
                if iid is None or cnt <= 0:
                    ids[slot] = None
                    cnts[slot] = 0
                else:
                    ids[slot] = iid
                    cnts[slot] = min(cnt, 127)
        if any(i is not None for i in ids):
            out["hotbar_item_id"] = ids
            out["hotbar_item_count"] = cnts

        return out if out else None
    except Exception as exc:
        log.warning("Could not load playerdata %s: %s", path, exc)
        return None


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

    items: list[Compound] = []
    hid = player_state.get("hotbar_item_id") or [None] * 9
    hcnt = player_state.get("hotbar_item_count") or [0] * 9
    for i in range(9):
        iid = hid[i] if i < len(hid) else None
        cnt = int(hcnt[i]) if i < len(hcnt) else 0
        if iid is None or cnt <= 0:
            continue
        nm = item_registry_name(int(iid))
        if nm is None:
            nm = f"unknown_item_{int(iid)}"
        if ":" not in nm:
            nm = "minecraft:" + nm
        items.append(
            Compound(
                {
                    "Slot": Byte(i),
                    "id": String(nm),
                    "Count": Byte(max(1, min(127, cnt))),
                }
            )
        )

    gm = str(player_state.get("gamemode", "survival")).lower()
    player_game_type = {"survival": 0, "creative": 1, "adventure": 2, "spectator": 3}.get(gm, 0)

    root = Compound(
        {
            "SLiteDataVersion": Int(1),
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
            "LiteAbilityFlags": Int(int(player_state.get("ability_flags", 0))),
            # Vanilla-shaped empty armor slots (boots → helmet).
            "ArmorItems": List[Compound]([Compound({}) for _ in range(4)]),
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
