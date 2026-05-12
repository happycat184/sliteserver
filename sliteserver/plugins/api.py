"""Plugin base class, players, and ``@listen`` decorator."""

from __future__ import annotations

import inspect
import logging
import struct
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, TypeVar, cast

from ..inventory_slots import item_max_stack
from ..protocol.packet_ids import PLAY_CB_GAME_EVENT

from .events import Event

if TYPE_CHECKING:
    from .manager import PluginManager
    from ..server import SLiteServer

E = TypeVar("E", bound="Event")
log = logging.getLogger("sliteserver.plugins")

_GM_PARSE = {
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
_GM_BYTE = {"survival": 0, "creative": 1, "adventure": 2, "spectator": 3}
_CREATIVE_ABILITIES = (1 << 0) | (1 << 2) | (1 << 3)


@dataclass
class Player:
    """Thin handle to an online player (do not retain across ticks unless documented)."""

    server: "SLiteServer"
    name: str
    uuid: uuid.UUID | None
    _state: dict[str, Any]

    def send_message(self, text: str) -> None:
        """Send a plain system-chat message to this player."""
        codec = self._state.get("_codec")
        if codec is None:
            log.warning("send_message ignored — no codec for player %s", self.name)
            return
        lock = self._state.get("_session_lock")
        if lock is not None:
            with lock:
                self.server._send_system_chat(codec, text)
        else:
            self.server._send_system_chat(codec, text)

    @property
    def position(self) -> tuple[float, float, float]:
        return (
            float(self._state.get("x", 0.0)),
            float(self._state.get("y", 0.0)),
            float(self._state.get("z", 0.0)),
        )

    @property
    def gamemode(self) -> str:
        return str(self._state.get("gamemode", "survival"))

    def _codec_and_lock(
        self,
    ) -> tuple[Any, Any] | tuple[None, None]:
        codec = self._state.get("_codec")
        if codec is None:
            return None, None
        return codec, self._state.get("_session_lock")

    def teleport(self, x: float, y: float, z: float) -> None:
        """Teleport this player (absolute coordinates; same as ``/tp``)."""
        codec, lock = self._codec_and_lock()
        if codec is None:
            log.warning("teleport ignored — no codec for player %s", self.name)
            return
        tid = int(self._state.get("teleport_id", 1))
        self._state["teleport_id"] = tid + 1
        self._state["x"] = float(x)
        self._state["y"] = float(y)
        self._state["z"] = float(z)

        def _go() -> None:
            self.server._send_teleport(codec, self._state, float(x), float(y), float(z), tid)
            self.server._sync_player_chunks(codec, self._state)

        if lock is not None:
            with lock:
                _go()
        else:
            _go()

    def set_gamemode(self, mode: str) -> bool:
        """Set gamemode (``survival`` / ``creative`` / ``adventure`` / ``spectator``)."""
        gm = _GM_PARSE.get(mode.strip().lower())
        if gm is None:
            return False
        codec, lock = self._codec_and_lock()
        if codec is None:
            return False

        def _go() -> None:
            self._state["gamemode"] = gm
            self._state["ability_flags"] = _CREATIVE_ABILITIES if gm == "creative" else 0
            self.server._send_player_abilities(codec, self._state)
            self.server._send_health_and_experience(codec, self._state)
            self.server._sync_player_inventory_full(codec, self._state)
            body = struct.pack(">Bf", 3, float(_GM_BYTE[gm]))
            codec.send_packet(PLAY_CB_GAME_EVENT, body)

        if lock is not None:
            with lock:
                _go()
        else:
            _go()
        return True

    def give_item(self, item: str | int, count: int = 1, *, hotbar_slot: int | None = None) -> bool:
        """Put items in the selected hotbar slot (or given index 0–8)."""
        iid = self.server.resolve_item_network_id(item)
        if iid is None:
            return False
        codec, lock = self._codec_and_lock()
        if codec is None:
            return False
        sel = int(hotbar_slot) % 9 if hotbar_slot is not None else int(self._state.get("selected_hotbar", 0)) % 9
        cnt = max(1, min(item_max_stack(iid), int(count)))
        self._state["hotbar_item_id"][sel] = iid
        self._state["hotbar_item_count"][sel] = cnt

        def _go() -> None:
            self.server._send_hotbar_set_slot(codec, self._state, sel)

        if lock is not None:
            with lock:
                _go()
        else:
            _go()
        return True

    def clear_inventory(self) -> None:
        """Clear survival-style inventory (same idea as ``/clear``)."""
        codec, lock = self._codec_and_lock()
        if codec is None:
            return
        for i in range(9):
            self._state["hotbar_item_id"][i] = None
            self._state["hotbar_item_count"][i] = 0
        for i in range(27):
            self._state["storage_item_id"][i] = None
            self._state["storage_item_count"][i] = 0
        for i in range(4):
            self._state["armor_item_id"][i] = None
            self._state["armor_item_count"][i] = 0
        self._state["offhand_item_id"] = None
        self._state["offhand_item_count"] = 0

        def _go() -> None:
            self.server._sync_player_inventory_full(codec, self._state)

        if lock is not None:
            with lock:
                _go()
        else:
            _go()

    def set_health(self, health: float) -> None:
        codec, lock = self._codec_and_lock()
        if codec is None:
            return
        self._state["health"] = float(health)

        def _go() -> None:
            self.server._send_health_and_experience(codec, self._state)

        if lock is not None:
            with lock:
                _go()
        else:
            _go()

    def kill(self) -> None:
        """Set health to zero (like ``/kill``)."""
        self.set_health(0.0)

    def spawn_mob(self, entity_type: str, x: float, y: float, z: float) -> bool:
        """Spawn a tracked mob for this player's session (demo-style AI)."""
        codec, lock = self._codec_and_lock()
        if codec is None:
            return False

        def _go() -> bool:
            return bool(
                self.server._spawn_tracked_mob(
                    codec,
                    self._state,
                    float(x),
                    float(y),
                    float(z),
                    entity_type,
                    spawn_cat=None,
                )
            )

        if lock is not None:
            with lock:
                return _go()
        return _go()

    def drop_item(self, item: str | int, x: float, y: float, z: float, count: int = 1) -> bool:
        """Spawn an item entity at world coordinates."""
        iid = self.server.resolve_item_network_id(item)
        if iid is None:
            return False
        codec, lock = self._codec_and_lock()
        if codec is None:
            return False

        def _go() -> None:
            self.server._spawn_item_drop_entity(
                codec,
                self._state,
                float(x),
                float(y),
                float(z),
                iid,
                stack_count=int(count),
            )

        if lock is not None:
            with lock:
                _go()
        else:
            _go()
        return True


def listen(event_cls: type[E], *, priority: int = 0) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a method as an event listener when the plugin is enabled.

    Higher ``priority`` runs earlier among handlers for the same event type.
    """

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        fn._sl_plugin_listen = (event_cls, priority)  # type: ignore[attr-defined]
        return fn

    return deco


class PluginPack:
    """Read-only access to files under ``resources/`` inside an ``.slp`` ZIP."""

    __slots__ = ("_path",)

    def __init__(self, slp_path: Path | str) -> None:
        self._path = Path(slp_path)

    @property
    def path(self) -> Path:
        return self._path

    def read_bytes(self, rel: str) -> bytes:
        """Return raw bytes for ``resources/<rel>`` (forward slashes)."""
        key = "resources/" + rel.replace("\\", "/").lstrip("/")
        with zipfile.ZipFile(self._path, "r") as zf:
            return zf.read(key)

    def exists(self, rel: str) -> bool:
        key = "resources/" + rel.replace("\\", "/").lstrip("/")
        with zipfile.ZipFile(self._path, "r") as zf:
            try:
                zf.getinfo(key)
                return True
            except KeyError:
                return False


class Plugin:
    """Subclass this; ship as ``*.slp`` with ``plugin.json``, ``scripts/``, ``resources/``."""

    #: Metadata — override in subclasses or ``plugin.json``.
    id: str = "unnamed"
    version: str = "0.0.0"
    description: str = ""
    #: Set by the loader — use :meth:`read_resource` / :meth:`resource_exists`.
    pack: PluginPack | None = None

    def read_resource(self, rel: str) -> bytes:
        """Read a file from the pack's ``resources/`` directory."""
        if self.pack is None:
            raise RuntimeError("Plugin pack is not bound")
        return self.pack.read_bytes(rel)

    def resource_exists(self, rel: str) -> bool:
        if self.pack is None:
            return False
        return self.pack.exists(rel)

    def on_enable(self, manager: "PluginManager") -> None:
        """Called once after the plugin module is loaded and listeners are registered."""

    def on_disable(self, manager: "PluginManager") -> None:
        """Called on server shutdown (after :class:`~sliteserver.plugins.events.ServerStoppingEvent`)."""

    @classmethod
    def collect_listeners(cls) -> list[tuple[type[Event], int, Callable[..., Any]]]:
        out: list[tuple[type[Event], int, Callable[..., Any]]] = []
        for _name, method in inspect.getmembers(cls, inspect.isfunction):
            info = getattr(method, "_sl_plugin_listen", None)
            if info is None:
                continue
            ev_cls, prio = cast(tuple[type[Event], int], info)
            # Bind unbound function for registration
            out.append((ev_cls, prio, method))
        return out


def player_from_state(server: "SLiteServer", name: str, uid: uuid.UUID | None, state: dict[str, Any]) -> Player:
    return Player(server=server, name=name, uuid=uid, _state=state)


class ServerAPI:
    """Application-level surface for plugins (prefer this over raw ``PluginManager.server`` where possible)."""

    __slots__ = ("_game", "_server")

    def __init__(self, server: "SLiteServer") -> None:
        self._server = server
        self._game: Any = None

    def broadcast(self, text: str) -> None:
        """Send a system chat line to every player in play."""
        self._server.broadcast_system_chat(text)

    def world_directory(self) -> Path:
        """Resolved world folder (same as ``world_dir`` in ``server.json``)."""
        return self._server.world_directory()

    @property
    def game(self) -> "GameAPI":
        """World blocks, time, and registry resolution (:class:`~sliteserver.plugins.game_api.GameAPI`)."""
        if self._game is None:
            from .game_api import GameAPI

            self._game = GameAPI(self._server)
        return self._game

    @property
    def motd(self) -> str:
        return str(self._server.config.motd)

    @property
    def online_players(self) -> int:
        return int(self._server._online_players)
