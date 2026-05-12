"""High-level world / registry helpers for plugins (blocks, time, IDs).

Player-specific actions live on :class:`~sliteserver.plugins.api.Player`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..server import SLiteServer


class GameAPI:
    """World queries and mutations that are not tied to a single connection."""

    __slots__ = ("_server",)

    def __init__(self, server: "SLiteServer") -> None:
        self._server = server

    @property
    def seed(self) -> str:
        """Configured level seed string (``server.json`` ``level_seed``)."""
        return str(self._server.config.level_seed)

    @property
    def world_min_y(self) -> int:
        return int(self._server._world_min_y)

    @property
    def world_max_y(self) -> int:
        return int(self._server._world.max_y)

    def block_state(self, x: int, y: int, z: int) -> int:
        """Global palette state id at block coordinates."""
        with self._server._world_lock:
            return self._server._world.block_state_at(x, y, z)

    def surface_height(self, x: float, z: float) -> int:
        """Approximate surface height (terrain + overrides) at column."""
        with self._server._world_lock:
            return self._server._world.height_at(x, z)

    def set_block(
        self,
        x: int,
        y: int,
        z: int,
        block: str | int,
        *,
        reason: str = "plugin",
    ) -> bool:
        """Set block by numeric state id or registry name (``stone``, ``minecraft:stone``).

        Persists like ``/setblock`` and notifies **all** online players.
        """
        sid = self._server.resolve_block_state_id(block) if not isinstance(block, int) else int(block)
        if sid is None:
            return False
        if y < self._server._world_min_y or y > self._server._world.max_y:
            return False
        self._server.apply_block_change(x, y, z, sid, reason=reason)
        return True

    def resolve_block(self, block: str | int) -> int | None:
        """Palette id for a registry name or pass-through int."""
        return self._server.resolve_block_state_id(block)

    def resolve_item(self, item: str | int) -> int | None:
        """Item network id from registry name or pass-through int."""
        return self._server.resolve_item_network_id(item)

    @property
    def day_time(self) -> int:
        """Day time in ticks (0–23999)."""
        return self._server.get_day_time_ticks()

    @day_time.setter
    def day_time(self, ticks: int) -> None:
        self._server.set_day_time_ticks(int(ticks))

    @property
    def world_age(self) -> int:
        """Monotonic world age ticks (see server simulation)."""
        return self._server.get_world_age_ticks()
