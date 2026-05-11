"""Brigadier ``declare_commands`` graph for client chat tab-completion (JE 1.21.4)."""

from __future__ import annotations

import struct

from .protocol.codec import PacketCodec


def _write_varint(v: int) -> bytes:
    return PacketCodec.write_varint(v)


def _pack_flags(
    *,
    custom_suggestions: bool = False,
    redirect: bool = False,
    executable: bool = False,
    node_type: int = 0,
) -> int:
    """Match wiki.vg Command_Data / vanilla JE (not the prismarine bit order).

    Bits: 0–1 node type (root / literal / argument), 0x04 executable, 0x08 redirect,
    0x10 custom suggestions (argument nodes only).
    """
    return (
        (node_type & 3)
        | (0x04 if executable else 0)
        | (0x08 if redirect else 0)
        | (0x10 if custom_suggestions else 0)
    ) & 0xFF


def _serialize_node(
    flags_byte: int,
    children: list[int],
    redirect_idx: int | None,
    extra: bytes,
) -> bytes:
    out = bytearray()
    out.append(flags_byte & 0xFF)
    out += _write_varint(len(children))
    for c in children:
        out += _write_varint(int(c))
    if redirect_idx is not None:
        out += _write_varint(int(redirect_idx))
    out += extra
    return bytes(out)


# Parser ids — protocol.json mapper (1.21.4).
PARSER_DOUBLE = 2
PARSER_INTEGER = 3
PARSER_STRING = 5
PARSER_BLOCK_STATE = 12
PARSER_RESOURCE_LOCATION = 35
PARSER_GAMEMODE = 41
PARSER_TIME = 42


def _props_integer() -> bytes:
    return bytes([0])


def _props_double() -> bytes:
    return bytes([0])


def _props_string(mode: int) -> bytes:
    return _write_varint(mode)


def _props_time_min(min_ticks: int = 0) -> bytes:
    return struct.pack(">i", int(min_ticks))


def build_declare_commands() -> bytes:
    """Full packet payload: ``nodes`` array + ``rootIndex`` (matches ``packet_declare_commands``)."""
    blobs: list[bytes] = []

    def emit(flags: int, children: list[int], redirect: int | None, extra: bytes) -> int:
        idx = len(blobs)
        blobs.append(_serialize_node(flags, children, redirect, extra))
        return idx

    # --- Leaf / inner chains (children referenced forward in array — add deepest first). ---
    # kill
    n_kill = emit(_pack_flags(executable=True, node_type=1), [], None, PacketCodec.write_string("kill"))

    # seed
    n_seed = emit(_pack_flags(executable=True, node_type=1), [], None, PacketCodec.write_string("seed"))

    # clear
    n_clear = emit(_pack_flags(executable=True, node_type=1), [], None, PacketCodec.write_string("clear"))

    # gamemode <gamemode>
    n_gm_arg = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("gamemode")
        + _write_varint(PARSER_GAMEMODE)
        + b"",  # minecraft:gamemode properties void
    )
    n_gm_lit = emit(_pack_flags(node_type=1), [n_gm_arg], None, PacketCodec.write_string("gamemode"))
    n_gm_alias = emit(_pack_flags(node_type=1), [n_gm_arg], None, PacketCodec.write_string("gm"))

    # tp <x> <y> <z>
    n_tp_z = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("z") + _write_varint(PARSER_DOUBLE) + _props_double(),
    )
    n_tp_y = emit(
        _pack_flags(node_type=2),
        [n_tp_z],
        None,
        PacketCodec.write_string("y") + _write_varint(PARSER_DOUBLE) + _props_double(),
    )
    n_tp_x = emit(
        _pack_flags(node_type=2),
        [n_tp_y],
        None,
        PacketCodec.write_string("x") + _write_varint(PARSER_DOUBLE) + _props_double(),
    )
    n_tp = emit(_pack_flags(node_type=1), [n_tp_x], None, PacketCodec.write_string("tp"))
    n_teleport = emit(_pack_flags(node_type=1), [n_tp_x], None, PacketCodec.write_string("teleport"))

    # setblock <x> <y> <z> <block>
    n_sb_block = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("block") + _write_varint(PARSER_BLOCK_STATE) + b"",
    )
    n_sb_z = emit(
        _pack_flags(node_type=2),
        [n_sb_block],
        None,
        PacketCodec.write_string("z") + _write_varint(PARSER_INTEGER) + _props_integer(),
    )
    n_sb_y = emit(
        _pack_flags(node_type=2),
        [n_sb_z],
        None,
        PacketCodec.write_string("y") + _write_varint(PARSER_INTEGER) + _props_integer(),
    )
    n_sb_x = emit(
        _pack_flags(node_type=2),
        [n_sb_y],
        None,
        PacketCodec.write_string("x") + _write_varint(PARSER_INTEGER) + _props_integer(),
    )
    n_setblock = emit(_pack_flags(node_type=1), [n_sb_x], None, PacketCodec.write_string("setblock"))

    # give <item>
    n_give_item = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("item") + _write_varint(PARSER_RESOURCE_LOCATION) + b"",
    )
    n_give = emit(_pack_flags(node_type=1), [n_give_item], None, PacketCodec.write_string("give"))

    # time set <time>
    n_time_arg = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("time") + _write_varint(PARSER_TIME) + _props_time_min(0),
    )
    n_time_set = emit(_pack_flags(node_type=1), [n_time_arg], None, PacketCodec.write_string("set"))
    n_time = emit(_pack_flags(node_type=1), [n_time_set], None, PacketCodec.write_string("time"))

    # weather <clear|rain|thunder>
    n_w_thunder = emit(_pack_flags(executable=True, node_type=1), [], None, PacketCodec.write_string("thunder"))
    n_w_rain = emit(_pack_flags(executable=True, node_type=1), [], None, PacketCodec.write_string("rain"))
    n_w_clear = emit(_pack_flags(executable=True, node_type=1), [], None, PacketCodec.write_string("clear"))
    n_weather = emit(
        _pack_flags(node_type=1),
        [n_w_clear, n_w_rain, n_w_thunder],
        None,
        PacketCodec.write_string("weather"),
    )

    # help [optional greedy tail — matches ``/help`` and ``/help give`` style input]
    n_help_tail = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("command") + _write_varint(PARSER_STRING) + _props_string(2),
    )
    n_help = emit(
        _pack_flags(executable=True, node_type=1),
        [n_help_tail],
        None,
        PacketCodec.write_string("help"),
    )
    n_q = emit(
        _pack_flags(executable=True, node_type=1),
        [n_help_tail],
        None,
        PacketCodec.write_string("?"),
    )

    # blocknbt <greedy command line>
    n_bn_tail = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("args") + _write_varint(PARSER_STRING) + _props_string(2),
    )
    n_blocknbt = emit(_pack_flags(node_type=1), [n_bn_tail], None, PacketCodec.write_string("blocknbt"))

    # gamerule <greedy>
    n_gr_tail = emit(
        _pack_flags(executable=True, node_type=2),
        [],
        None,
        PacketCodec.write_string("rule") + _write_varint(PARSER_STRING) + _props_string(2),
    )
    n_gamerule = emit(_pack_flags(node_type=1), [n_gr_tail], None, PacketCodec.write_string("gamerule"))

    root_children = [
        n_help,
        n_q,
        n_gm_lit,
        n_gm_alias,
        n_tp,
        n_teleport,
        n_setblock,
        n_blocknbt,
        n_give,
        n_time,
        n_seed,
        n_clear,
        n_kill,
        n_weather,
        n_gamerule,
    ]
    n_root = emit(_pack_flags(node_type=0), root_children, None, b"")

    body = _write_varint(len(blobs))
    for b in blobs:
        body += b
    body += _write_varint(n_root)
    return body
