"""Plugin registry, event bus, and lifecycle."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any, Callable

from .api import Plugin, ServerAPI, listen  # noqa: F401 — re-export for plugins
from .events import Event, PluginDisabledEvent, PluginEnabledEvent

if TYPE_CHECKING:
    from ..server import SLiteServer

log = logging.getLogger("sliteserver.plugins")


class EventBus:
    """Thread-safe pub/sub. Handlers are invoked in priority order (higher first)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # event_type -> list of (neg_priority, order, handler)
        self._subs: dict[type[Event], list[tuple[int, int, Callable[[Event], Any]]]] = {}
        self._seq = 0

    def subscribe(self, event_type: type[Event], handler: Callable[[Event], Any], *, priority: int = 0) -> None:
        with self._lock:
            self._seq += 1
            bucket = self._subs.setdefault(event_type, [])
            bucket.append((-priority, self._seq, handler))
            bucket.sort(key=lambda t: (t[0], t[1]))

    def unsubscribe_all(self, handlers: list[Callable[[Event], Any]]) -> None:
        hs = set(handlers)
        with self._lock:
            for et in list(self._subs):
                self._subs[et] = [e for e in self._subs[et] if e[2] not in hs]
                if not self._subs[et]:
                    del self._subs[et]

    def publish(self, event: Event) -> Event:
        chain: list[Callable[[Event], Any]] = []
        with self._lock:
            for cls in type(event).mro():
                if not issubclass(cls, Event):
                    continue
                if cls is Event:
                    break
                for entry in self._subs.get(cls, ()):  # type: ignore[arg-type]
                    chain.append(entry[2])
        for h in chain:
            try:
                h(event)
            except Exception:
                log.exception("Plugin event handler failed: %s on %s", h, type(event).__name__)
        return event


class PluginManager:
    def __init__(self, server: "SLiteServer") -> None:
        self.server = server
        self.app = ServerAPI(server)
        self.bus = EventBus()
        self._plugins: list[Plugin] = []
        self._registered_handlers: dict[Plugin, list[Callable[[Event], Any]]] = {}

    def register_listener(
        self,
        event_type: type[Event],
        handler: Callable[[Event], Any],
        *,
        priority: int = 0,
    ) -> None:
        self.bus.subscribe(event_type, handler, priority=priority)

    def dispatch(self, event: Event) -> Event:
        return self.bus.publish(event)

    def add_plugin(self, plugin: Plugin) -> None:
        self._plugins.append(plugin)

    def enable_all(self) -> None:
        for plugin in self._plugins:
            handlers: list[Callable[[Event], Any]] = []
            pid = getattr(plugin, "id", type(plugin).__name__)
            try:
                for ev_cls, prio, method in type(plugin).collect_listeners():

                    def _make_bound(m: Callable[..., Any], pl: Plugin) -> Callable[[Event], Any]:
                        def _bound(ev: Event) -> None:
                            m(pl, ev)

                        return _bound

                    bound = _make_bound(method, plugin)
                    self.bus.subscribe(ev_cls, bound, priority=prio)
                    handlers.append(bound)
                self._registered_handlers[plugin] = handlers
                plugin.on_enable(self)
                self.bus.publish(PluginEnabledEvent(manager=self, plugin_id=pid))
            except Exception:
                log.exception("Failed to enable plugin %s", pid)

    def disable_all(self) -> None:
        for plugin in reversed(self._plugins):
            pid = getattr(plugin, "id", type(plugin).__name__)
            try:
                self.bus.publish(PluginDisabledEvent(manager=self, plugin_id=pid))
                plugin.on_disable(self)
            except Exception:
                log.exception("Failed to disable plugin %s", pid)
            hs = self._registered_handlers.pop(plugin, [])
            self.bus.unsubscribe_all(hs)
