"""Vanilla-style slash-command dispatcher (quoted tokens, aliases, /help).

Executed from chat SB packets; mirrors common survival-server commands only.
Clients receive a Brigadier graph via ``declare_commands`` for tab completion.
"""

from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING, Callable

from .inventory_slots import item_max_stack
from .mc_resources import mc_data_dir
from .protocol.packet_ids import PLAY_CB_GAME_EVENT

if TYPE_CHECKING:
    from .server import SLiteServer

# Mirrors ``ABILITY_FLAGS_CREATIVE_DEFAULT`` in ``server.py``.
_AB_INVULNERABLE = 1 << 0
_AB_ALLOW_FLYING = 1 << 2
_AB_INSTANT_BREAK = 1 << 3
ABILITY_CREATIVE = _AB_INVULNERABLE | _AB_ALLOW_FLYING | _AB_INSTANT_BREAK

_GAMEMODE_BYTE = {"survival": 0, "creative": 1, "adventure": 2, "spectator": 3}

_GAMEMODE_PARSE = {
    "0": "survival",
    "s": "survival",
    "survival": "survival",
    "1": "creative",
    "c": "creative",
    "creative": "creative",
    "2": "adventure",
    "a": "adventure",
    "adventure": "adventure",
    "3": "spectator",
    "sp": "spectator",
    "spectator": "spectator",
}

_ITEM_NAME_TO_ID: dict[str, int] | None = None

_ALIAS_PRIMARY: dict[str, str] = {
    "teleport": "tp",
    "?": "help",
    "gm": "gamemode",
}

Handlers = Callable[..., None]

_REGISTRY: dict[str, Handlers] = {}

# Primary command name -> (one-line usage, description)
_COMMAND_META: dict[str, tuple[str, str]] = {
    "help": ("/help [<command>]", "Lists commands or explains one command."),
    "gamemode": ("/gamemode <game_mode>", "Sets your game mode (survival/creative/adventure/spectator)."),
    "tp": ("/tp <x> <y> <z>", "Teleports you (~ offsets supported)."),
    "setblock": ("/setblock <x> <y> <z> <block>", "Places a block at integer coordinates."),
    "blocknbt": (
        "/blocknbt merge <x> <y> <z> <json> | clear | get",
        "Reads or merges block-entity NBT at a position.",
    ),
    "give": ("/give <item> [<count>]", "Puts an item in your selected hotbar slot (network id / name)."),
    "time": ("/time set <value>", "Sets world time (day/night/noon/midnight or 0–24000 ticks)."),
    "seed": ("/seed", "Shows the level seed string."),
    "clear": ("/clear", "Clears hotbar, storage, armor, and offhand."),
    "kill": ("/kill", "Kills you (sets health to 0)."),
    "weather": ("/weather <clear|rain|thunder>", "Advises the client (world weather not fully simulated)."),
    "gamerule": ("/gamerule <name> [<value>]", "Stub — reports unsupported for most rules."),
}


def _items_name_to_id() -> dict[str, int]:
    global _ITEM_NAME_TO_ID
    if _ITEM_NAME_TO_ID is not None:
        return _ITEM_NAME_TO_ID
    out: dict[str, int] = {}
    path = mc_data_dir() / "items.json"
    if path.is_file():
        try:
            for it in json.loads(path.read_text(encoding="utf-8")):
                nm = str(it["name"]).lower()
                out[nm] = int(it["id"])
                out["minecraft:" + nm] = int(it["id"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _ITEM_NAME_TO_ID = out
    return out


def split_command_arguments(text: str) -> list[str]:
    """Brigadier-like tokenization: split on spaces, respect single/double quotes and backslash escapes."""
    s = text.strip()
    if not s:
        return []
    out: list[str] = []
    cur: list[str] = []
    i = 0
    quote: str | None = None
    n = len(s)
    while i < n:
        c = s[i]
        if quote:
            if c == "\\" and i + 1 < n:
                cur.append(s[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
                i += 1
                continue
            cur.append(c)
            i += 1
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        if c.isspace():
            if cur:
                out.append("".join(cur))
                cur = []
            i += 1
            continue
        cur.append(c)
        i += 1
    if cur:
        out.append("".join(cur))
    return out


def _normalize_command(name: str) -> str:
    k = name.lower()
    return _ALIAS_PRIMARY.get(k, k)


def _register(names: tuple[str, ...], fn: Handlers) -> None:
    for n in names:
        _REGISTRY[n.lower()] = fn


def dispatch_command(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    line: str,
) -> None:
    if not server.config.enable_commands:
        server._send_system_chat(codec, "Commands are disabled on this server.")
        return
    raw = line.strip()
    if not raw:
        return
    argv = split_command_arguments(raw)
    if not argv:
        return
    primary = _normalize_command(argv[0])
    fn = _REGISTRY.get(primary)
    if fn is None:
        server._send_system_chat(
            codec,
            f'Unknown or incomplete command; type "/help" for a list of commands: "{argv[0]}"',
        )
        return
    fn(server, codec, player_state, player_name, argv, raw)


def _send_usage(server: SLiteServer, codec, cmd: str) -> None:
    meta = _COMMAND_META.get(cmd)
    if meta:
        server._send_system_chat(codec, f"Usage: {meta[0]}")
    else:
        server._send_system_chat(codec, f"Usage: /{cmd} …")


def handle_help(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 2:
        names = sorted(set(_COMMAND_META.keys()))
        server._send_system_chat(codec, "Commands: " + ", ".join(names))
        server._send_system_chat(codec, 'Type "/help <command>" for usage.')
        return
    sub = _normalize_command(argv[1])
    meta = _COMMAND_META.get(sub)
    if not meta:
        server._send_system_chat(codec, f"Unknown command {argv[1]}")
        return
    server._send_system_chat(codec, f"{meta[1]} Usage: {meta[0]}")


def handle_gamemode(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 2:
        _send_usage(server, codec, "gamemode")
        return
    tok = argv[1].strip().lower().replace("minecraft:", "")
    gm = _GAMEMODE_PARSE.get(tok)
    if gm is None:
        server._send_system_chat(codec, f"Unknown game mode: {argv[1]}")
        return
    player_state["gamemode"] = gm
    player_state["ability_flags"] = ABILITY_CREATIVE if gm == "creative" else 0
    server._send_player_abilities(codec, player_state)
    server._send_health_and_experience(codec, player_state)
    server._sync_player_inventory_full(codec, player_state)
    body = struct.pack(">Bf", 3, float(_GAMEMODE_BYTE[gm]))
    codec.send_packet(PLAY_CB_GAME_EVENT, body)
    pretty = gm.title()
    server._send_system_chat(codec, f"Set own game mode to {pretty} Mode")


def handle_tp(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 4:
        _send_usage(server, codec, "tp")
        return

    def _coord(tok: str, base: float) -> float:
        tok = tok.strip()
        if tok == "~":
            return base
        if tok.startswith("~"):
            rest = tok[1:]
            return base + (0.0 if rest == "" else float(rest))
        return float(tok)

    try:
        nx = _coord(argv[1], float(player_state["x"]))
        ny = _coord(argv[2], float(player_state["y"]))
        nz = _coord(argv[3], float(player_state["z"]))
    except ValueError:
        server._send_system_chat(codec, "Invalid number in /tp")
        return
    tid = int(player_state["teleport_id"])
    player_state["teleport_id"] = tid + 1
    player_state["x"] = nx
    player_state["y"] = ny
    player_state["z"] = nz
    server._send_teleport(codec, player_state, nx, ny, nz, tid)
    server._sync_player_chunks(codec, player_state)


def handle_setblock(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 5:
        _send_usage(server, codec, "setblock")
        return
    try:
        bx = int(float(argv[1]))
        by = int(float(argv[2]))
        bz = int(float(argv[3]))
    except ValueError:
        server._send_system_chat(codec, "Invalid coordinates")
        return
    from .server import _block_default_state_lookup

    block_arg = argv[4]
    sid = None
    if block_arg.isdigit() or (block_arg.startswith("-") and block_arg[1:].isdigit()):
        sid = int(block_arg)
    else:
        sid = _block_default_state_lookup(block_arg)
    if sid is None:
        server._send_system_chat(codec, f"Unknown block: {block_arg}")
        return
    if by < server._world_min_y or by > server._world.max_y:
        server._send_system_chat(codec, "Y out of world bounds")
        return
    server._commit_world_block_change(codec, bx, by, bz, sid, "setblock")


def handle_blocknbt(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    cmd_line = "/" + raw.strip() if not raw.strip().startswith("/") else raw.strip()
    server._cmd_blocknbt(codec, cmd_line, player_state)


def handle_give(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 2:
        _send_usage(server, codec, "give")
        return
    name = argv[1].strip().lower().replace("minecraft:", "")
    table = _items_name_to_id()
    iid = None
    if name.isdigit() or (name.startswith("-") and name[1:].isdigit()):
        iid = int(name)
    else:
        iid = table.get(name) or table.get("minecraft:" + name)
    if iid is None:
        server._send_system_chat(codec, f"Unknown item: {argv[1]}")
        return
    count = 1
    if len(argv) >= 3:
        try:
            count = int(argv[2])
        except ValueError:
            server._send_system_chat(codec, "Invalid count")
            return
    max_c = item_max_stack(iid)
    count = max(1, min(max_c, count))
    sel = int(player_state["selected_hotbar"]) % 9
    player_state["hotbar_item_id"][sel] = iid
    player_state["hotbar_item_count"][sel] = count
    server._send_hotbar_set_slot(codec, player_state, sel)
    disp = name if name else str(iid)
    server._send_system_chat(codec, f"Gave {count} [{disp}] to {player_name}")


def handle_time(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 3 or argv[1].lower() != "set":
        _send_usage(server, codec, "time")
        return
    key = argv[2].lower()
    presets = {
        "day": 1000,
        "night": 13000,
        "noon": 6000,
        "midnight": 18000,
    }
    if key in presets:
        ticks = presets[key]
    else:
        try:
            ticks = int(float(argv[2])) % 24000
        except ValueError:
            server._send_system_chat(codec, "Expected ticks or day/night/noon/midnight")
            return
    server._level_day_time = ticks
    server._last_broadcast_day_time = ticks
    server._send_update_time(codec, world_age=server._level_world_age, day_time=ticks)
    server._send_system_chat(codec, f"Set the time to {ticks}")


def handle_seed(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    seed = server.config.level_seed
    server._send_system_chat(codec, f"Seed: [{seed}]")


def handle_clear(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    for i in range(9):
        player_state["hotbar_item_id"][i] = None
        player_state["hotbar_item_count"][i] = 0
    for i in range(27):
        player_state["storage_item_id"][i] = None
        player_state["storage_item_count"][i] = 0
    for i in range(4):
        player_state["armor_item_id"][i] = None
        player_state["armor_item_count"][i] = 0
    player_state["offhand_item_id"] = None
    player_state["offhand_item_count"] = 0
    server._sync_player_inventory_full(codec, player_state)
    server._send_system_chat(codec, "Cleared inventory.")


def handle_kill(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    player_state["health"] = 0.0
    server._send_health_and_experience(codec, player_state)
    server._send_system_chat(codec, f"{player_name} was killed")


def handle_weather(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    if len(argv) < 2:
        _send_usage(server, codec, "weather")
        return
    w = argv[1].lower()
    if w not in ("clear", "rain", "thunder"):
        server._send_system_chat(codec, "Usage: /weather <clear|rain|thunder>")
        return
    server._send_system_chat(
        codec,
        "Weather is client/visual only here — use vanilla singleplayer or a full server for synced weather.",
    )


def handle_gamerule(
    server: SLiteServer,
    codec,
    player_state: dict,
    player_name: str,
    argv: list[str],
    raw: str,
) -> None:
    server._send_system_chat(
        codec,
        "Game rules are not persisted on SLiteServer yet. Try /time, /gamemode, or /setblock instead.",
    )


def _install() -> None:
    _register(("help",), handle_help)
    _register(("gamemode",), handle_gamemode)
    _register(("tp", "teleport"), handle_tp)
    _register(("setblock",), handle_setblock)
    _register(("blocknbt",), handle_blocknbt)
    _register(("give",), handle_give)
    _register(("time",), handle_time)
    _register(("seed",), handle_seed)
    _register(("clear",), handle_clear)
    _register(("kill",), handle_kill)
    _register(("weather",), handle_weather)
    _register(("gamerule",), handle_gamerule)


_install()
