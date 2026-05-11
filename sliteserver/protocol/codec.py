from __future__ import annotations

import io
import json
import socket
import struct
import uuid
from dataclasses import dataclass

from .varint import decode_varint, decode_varint_from_stream, encode_varint


@dataclass
class PacketCodec:
    sock: socket.socket

    def recv_packet(self) -> tuple[int, bytes]:
        length = decode_varint(self.sock)
        payload = self._recv_exact(length)
        stream = io.BytesIO(payload)
        packet_id = decode_varint_from_stream(stream)
        data = stream.read()
        return packet_id, data

    def send_packet(self, packet_id: int, body: bytes = b"") -> None:
        packet = encode_varint(packet_id) + body
        framed = encode_varint(len(packet)) + packet
        self.sock.sendall(framed)

    @staticmethod
    def read_varint(data: io.BytesIO) -> int:
        return decode_varint_from_stream(data)

    @staticmethod
    def read_string(data: io.BytesIO) -> str:
        size = decode_varint_from_stream(data)
        raw = data.read(size)
        return raw.decode("utf-8")

    @staticmethod
    def write_string(value: str) -> bytes:
        encoded = value.encode("utf-8")
        return encode_varint(len(encoded)) + encoded

    @staticmethod
    def write_varint(value: int) -> bytes:
        return encode_varint(value)

    @staticmethod
    def write_identifier(value: str) -> bytes:
        return PacketCodec.write_string(value)

    @staticmethod
    def read_ushort(data: io.BytesIO) -> int:
        raw = data.read(2)
        if len(raw) != 2:
            raise EOFError("Unexpected EOF while reading unsigned short")
        return struct.unpack(">H", raw)[0]

    @staticmethod
    def read_long(data: io.BytesIO) -> int:
        raw = data.read(8)
        if len(raw) != 8:
            raise EOFError("Unexpected EOF while reading long")
        return struct.unpack(">q", raw)[0]

    @staticmethod
    def write_long(value: int) -> bytes:
        return struct.pack(">q", value)

    @staticmethod
    def write_json(payload: dict) -> bytes:
        return PacketCodec.write_string(json.dumps(payload, ensure_ascii=False))

    @staticmethod
    def read_bool(data: io.BytesIO) -> bool:
        raw = data.read(1)
        if len(raw) != 1:
            raise EOFError("Unexpected EOF while reading bool")
        return raw != b"\x00"

    @staticmethod
    def write_bool(value: bool) -> bytes:
        return b"\x01" if value else b"\x00"

    @staticmethod
    def read_uuid(data: io.BytesIO) -> uuid.UUID:
        raw = data.read(16)
        if len(raw) != 16:
            raise EOFError("Unexpected EOF while reading uuid")
        return uuid.UUID(bytes=raw)

    @staticmethod
    def write_uuid(value: uuid.UUID) -> bytes:
        return value.bytes

    def _recv_exact(self, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            part = self.sock.recv(size - len(chunks))
            if not part:
                raise ConnectionError("Socket closed while receiving packet")
            chunks.extend(part)
        return bytes(chunks)
