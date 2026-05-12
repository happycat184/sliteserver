"""SLiteServer plugin API: event-driven extensions loaded from ``*.slp`` ZIP packs."""

from __future__ import annotations

from .api import Player, Plugin, PluginPack, ServerAPI, listen, player_from_state
from .game_api import GameAPI
from .events import (
    BlockBreakEvent,
    BlockPlaceEvent,
    PlayerChatEvent,
    PlayerCommandEvent,
    PlayerJoinEvent,
    PlayerQuitEvent,
    PlayerTickEvent,
    ServerStartedEvent,
    ServerStoppingEvent,
    offline_uuid,
)
from .manager import EventBus, PluginManager

__all__ = [
    "BlockBreakEvent",
    "BlockPlaceEvent",
    "EventBus",
    "GameAPI",
    "Player",
    "PlayerChatEvent",
    "PlayerCommandEvent",
    "PlayerJoinEvent",
    "PlayerQuitEvent",
    "PlayerTickEvent",
    "Plugin",
    "PluginManager",
    "PluginPack",
    "ServerAPI",
    "ServerStartedEvent",
    "ServerStoppingEvent",
    "listen",
    "offline_uuid",
    "player_from_state",
]
