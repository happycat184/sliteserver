"""Helpers for block-associated NBT (merge from JSON, audit JSONL, JSON projection)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from nbtlib import (
    Byte,
    ByteArray,
    Compound,
    Double,
    Float,
    Int,
    IntArray,
    List,
    Long,
    LongArray,
    String,
)


_audit_lock = threading.Lock()


def json_to_compound(obj: Any) -> Compound:
    """Build an NBT compound tree from JSON (dict/list/primitives)."""

    def conv(o: Any):
        if isinstance(o, dict):
            return Compound({str(k): conv(v) for k, v in o.items()})
        if isinstance(o, list):
            inner = [conv(x) for x in o]
            if not inner:
                return List[Int]([])
            return List(inner)
        if isinstance(o, bool):
            return Byte(1 if o else 0)
        if isinstance(o, int):
            if -(2**31) <= o < 2**31:
                return Int(o)
            return Long(o)
        if isinstance(o, float):
            return Double(o)
        if isinstance(o, str):
            return String(o)
        raise TypeError(f"unsupported JSON type {type(o)!r}")

    if not isinstance(obj, dict):
        raise ValueError("root must be a JSON object")
    return conv(obj)


def nbt_tag_to_jsonable(tag: Any) -> Any:
    """Serialize nbtlib tags to JSON-safe structures."""
    if isinstance(tag, Compound):
        return {str(k): nbt_tag_to_jsonable(tag[k]) for k in tag.keys()}
    if isinstance(tag, List):
        return [nbt_tag_to_jsonable(x) for x in tag]
    if isinstance(tag, (ByteArray, IntArray, LongArray)):
        return list(tag)
    if hasattr(tag, "value"):
        return tag.value
    return repr(tag)


def append_audit_jsonl(path: Path, record: dict[str, Any]) -> None:
    """Thread-safe append one JSON object per line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _audit_lock:
        path.open("a", encoding="utf-8").write(line)
