"""Plugin base class, players, and ``@listen`` decorator."""

from __future__ import annotations

import inspect
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, TypeVar, cast

if TYPE_CHECKING:
    from .events import Event
    from .manager import PluginManager
    from ..server import SLiteServer

E = TypeVar("E", bound="Event")
log = logging.getLogger("sliteserver.plugins")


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


def listen(event_cls: type[E], *, priority: int = 0) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a method as an event listener when the plugin is enabled.

    Higher ``priority`` runs earlier among handlers for the same event type.
    """

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        fn._sl_plugin_listen = (event_cls, priority)  # type: ignore[attr-defined]
        return fn

    return deco


class Plugin:
    """Subclass this, put ``plugin.py`` under the plugins directory, and list it in ``manifest.json``."""

    #: Metadata — override in subclasses.
    id: str = "unnamed"
    version: str = "0.0.0"
    description: str = ""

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
