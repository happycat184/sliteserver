from __future__ import annotations

import io
import socket


def encode_varint(value: int) -> bytes:
    value &= 0xFFFFFFFF
    out = bytearray()
    while True:
        temp = value & 0x7F
        value >>= 7
        if value != 0:
            temp |= 0x80
        out.append(temp)
        if value == 0:
            break
    return bytes(out)


def decode_varint_from_stream(stream: io.BytesIO) -> int:
    num_read = 0
    result = 0
    while True:
        raw = stream.read(1)
        if not raw:
            raise EOFError("Unexpected EOF while decoding VarInt")
        byte = raw[0]
        result |= (byte & 0x7F) << (7 * num_read)
        num_read += 1
        if num_read > 5:
            raise ValueError("VarInt too big")
        if (byte & 0x80) == 0:
            break
    return result


def decode_varint(sock: socket.socket) -> int:
    num_read = 0
    result = 0
    while True:
        raw = sock.recv(1)
        if not raw:
            raise ConnectionError("Peer closed connection while reading packet length (VarInt)")
        byte = raw[0]
        result |= (byte & 0x7F) << (7 * num_read)
        num_read += 1
        if num_read > 5:
            raise ValueError("VarInt too big")
        if (byte & 0x80) == 0:
            break
    return result
