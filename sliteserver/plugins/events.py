"""Event types for the SLiteServer plugin API (见 ``docs/plugin-development.html``)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .api import Player
    from .manager import PluginManager

    from ..server import SLiteServer


@dataclass
class Event:
    """Base class for all server events."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)


@dataclass
class CancellableEvent(Event):
    """Event that handlers may mark as cancelled to skip default server behaviour."""

    cancelled: bool = field(default=False, repr=False)

    def cancel(self) -> None:
        self.cancelled = True


# --- Server lifecycle ---


@dataclass
class ServerStartedEvent(Event):
    """Fired once after the listen socket is bound, spawn pregen (if any) has run, and plugins are enabled."""

    server: "SLiteServer"


@dataclass
class ServerStoppingEvent(Event):
    """Fired when ``shutdown()`` begins, before plugins are disabled."""

    server: "SLiteServer"


# --- Players ---


@dataclass
class PlayerJoinEvent(Event):
    """Player entered play state (login packets sent, game loop about to run)."""

    server: "SLiteServer"
    player: "Player"


@dataclass
class PlayerQuitEvent(Event):
    """Play session ended (disconnect)."""

    server: "SLiteServer"
    player: "Player"


@dataclass
class PlayerTickEvent(Event):
    """Each world simulation step for one connection (after inbound packets for that batch and ``_world_sim_tick``)."""

    server: "SLiteServer"
    player: "Player"
    sim_dt: float


@dataclass
class PlayerChatEvent(CancellableEvent):
    """Non-slash chat message (shown as ``<name> message``). Cancel to suppress."""

    server: "SLiteServer"
    player: "Player"
    message: str


@dataclass
class PlayerCommandEvent(CancellableEvent):
    """Slash command line without the leading ``/`` (same string passed to the vanilla dispatcher). Cancel to skip."""

    server: "SLiteServer"
    player: "Player"
    line: str


@dataclass
class BlockBreakEvent(CancellableEvent):
    """Survival/creative block break committed (after dig acknowledgement). Cancel to skip world change."""

    server: "SLiteServer"
    player: "Player"
    x: int
    y: int
    z: int


@dataclass
class BlockPlaceEvent(CancellableEvent):
    """Block placement committed at neighbour cell. Cancel to skip."""

    server: "SLiteServer"
    player: "Player"
    x: int
    y: int
    z: int
    block_state_id: int


# --- Plugin lifecycle (optional hooks) ---


@dataclass
class PluginEnabledEvent(Event):
    """Fired on a plugin instance immediately after ``on_enable`` returns."""

    manager: "PluginManager"
    plugin_id: str


@dataclass
class PluginDisabledEvent(Event):
    """Fired immediately before ``on_disable`` is called."""

    manager: "PluginManager"
    plugin_id: str


def offline_uuid(name: str) -> uuid.UUID:
    """Deterministic offline UUID (same scheme as vanilla offline-mode nick UUID)."""
    import hashlib

    b = hashlib.md5(("OfflinePlayer:" + name).encode("utf-8")).digest()
    uid = bytearray(b)
    uid[6] &= 0x0F
    uid[6] |= 0x30
    uid[8] &= 0x3F
    uid[8] |= 0x80
    return uuid.UUID(bytes=bytes(uid))
