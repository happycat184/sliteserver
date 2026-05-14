from __future__ import annotations

import concurrent.futures
import itertools
import io
import hashlib
import json
import logging
import random
import re
import math
import queue
import socket
import struct
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from nbtlib import Byte, Compound, File, Float, Int, LongArray, String

from .block_entity_nbt_util import append_audit_jsonl, json_to_compound, nbt_tag_to_jsonable
from .config import ServerConfig
from .redstone import (
    all_neighbors,
    notify_block_neighbors,
    redstone_can_ignite_tnt_at,
    refresh_redstone_network,
)
from . import commands
from .block_drops import drop_item_ids_for_block_state
from .block_placement import (
    meta_for_global_state,
    resolve_placement_state_id,
    toggle_open_interaction_updates,
)
from .menu_registry import (
    MENU_GENERIC_9X3,
    menu_spec_for_block_name,
    persists_container_items,
)
from .fluids import fluid_kind, refill_neighbors_after_air, spread_from_cell
from .redstone import build_wire_state_for_cell
from .entity_registry import entity_type_registry_entries
from .player_data_storage import list_saved_player_positions, load_player_dat, save_player_dat
from .world_storage import (
    block_overrides_path,
    invalidate_chunk_column_files,
    load_block_overrides,
    load_chunk_column_from_disk,
    save_block_overrides,
    save_chunk_column,
)
from .declare_commands import build_declare_commands
from .mc_resources import mc_data_dir
from .recipe_sync import login_recipe_sync_packets
from .plugins.api import player_from_state
from .plugins.events import (
    BlockBreakEvent,
    BlockPlaceEvent,
    PlayerChatEvent,
    PlayerCommandEvent,
    PlayerJoinEvent,
    PlayerQuitEvent,
    PlayerTickEvent,
    ServerStartedEvent,
    ServerStoppingEvent,
)
from .plugins.manager import PluginManager
from .plugins.slp_loader import load_slp_plugins
from .inventory_slots import (
    PLAYER_INV_ARMOR_BOOTS,
    PLAYER_INV_ARMOR_CHEST,
    PLAYER_INV_ARMOR_HELMET,
    PLAYER_INV_ARMOR_LEGGINGS,
    PLAYER_INV_HOTBAR_FIRST,
    PLAYER_INV_HOTBAR_LAST,
    PLAYER_INV_OFFHAND,
    PLAYER_INV_SLOT_COUNT,
    PLAYER_INV_STORAGE_FIRST,
    PLAYER_INV_STORAGE_LAST,
    encode_slot_bytes,
    hotbar_network_slot_index,
    item_max_stack,
    try_merge_into_hotbar,
    try_merge_into_storage,
)
from .inventory_click import (
    CHEST_GUI_SLOT_COUNT,
    apply_player_inventory_click,
    chest_gui_slot_to_player_protocol_slot,
    parse_click_container_header,
)
from .mob_loot import drop_items_for_mob, mob_default_health
from .protocol.codec import PacketCodec
from .protocol.packet_ids import (
    CONFIG_CB_FEATURE_FLAGS,
    CONFIG_CB_FINISH,
    CONFIG_CB_KNOWN_PACKS,
    CONFIG_CB_PLUGIN_MESSAGE,
    CONFIG_CB_REGISTRY_DATA,
    CONFIG_CB_UPDATE_TAGS,
    CONFIG_SB_KNOWN_PACKS,
    CONFIG_SB_FINISH_ACK,
    LOGIN_CB_LOGIN_SUCCESS,
    LOGIN_SB_LOGIN_ACKNOWLEDGED,
    LOGIN_SB_LOGIN_START,
    PLAY_CB_CHUNK_BATCH_FINISHED,
    PLAY_CB_CHUNK_BATCH_START,
    PLAY_CB_ENTITY_METADATA,
    PLAY_CB_EXPERIENCE,
    PLAY_CB_HURT_ANIMATION,
    PLAY_CB_REL_ENTITY_MOVE,
    PLAY_CB_ENTITY_DESTROY,
    PLAY_CB_DECLARE_COMMANDS,
    PLAY_CB_COLLECT,
    PLAY_CB_GAME_EVENT,
    PLAY_CB_KEEP_ALIVE,
    PLAY_CB_LOGIN,
    PLAY_CB_MAP_CHUNK,
    PLAY_CB_PING_RESPONSE,
    PLAY_CB_PLAYER_ABILITIES,
    PLAY_CB_SPAWN_ENTITY,
    PLAY_CB_POSITION,
    PLAY_CB_RESPAWN,
    PLAY_CB_SPAWN_POSITION,
    PLAY_CB_UPDATE_TIME,
    PLAY_CB_UPDATE_HEALTH,
    PLAY_CB_UPDATE_VIEW_DISTANCE,
    PLAY_CB_UPDATE_VIEW_POSITION,
    PLAY_CB_WORLD_PARTICLES,
    PLAY_SB_KEEP_ALIVE,
    PLAY_SB_CHUNK_BATCH_RECEIVED,
    PLAY_SB_CLIENT_COMMAND,
    PLAY_SB_BLOCK_DIG,
    PLAY_SB_USE_ENTITY,
    PLAY_SB_PING_REQUEST,
    PLAY_SB_ABILITIES,
    PLAY_SB_PLAYER_INPUT,
    PLAY_SB_PLAYER_LOADED,
    PLAY_SB_BLOCK_PLACE,
    PLAY_SB_HELD_ITEM_SLOT,
    PLAY_SB_SET_CREATIVE_SLOT,
    PLAY_SB_CLOSE_WINDOW,
    PLAY_CB_ACKNOWLEDGE_PLAYER_DIGGING,
    PLAY_CB_BLOCK_CHANGE,
    PLAY_CB_OPEN_WINDOW,
    PLAY_CB_UNLOAD_CHUNK,
    PLAY_CB_WINDOW_ITEMS,
    PLAY_CB_SET_SLOT,
    PLAY_SB_FLYING,
    PLAY_SB_LOOK,
    PLAY_SB_POSITION,
    PLAY_SB_POSITION_LOOK,
    PLAY_SB_CHAT_COMMAND,
    PLAY_SB_CHAT_COMMAND_SIGNED,
    PLAY_SB_CHAT_MESSAGE,
    PLAY_SB_TELEPORT_CONFIRM,
    PLAY_SB_TICK_END,
    PLAY_SB_WINDOW_CLICK,
    PLAY_CB_SYSTEM_CHAT,
)
from .biome_constants import (
    BIOME_ID_MAX,
    BIOME_ID_MIN,
    BIOME_NAME_TO_ID,
    CHUNK_BIOME_NAME,
    FULL_BIOME_ENTRIES_1214,
)
from .multiprocess_runtime import MPRuntime
from .pristine_chunk import materialize_chunk_column, pack_data_array
from .world import (
    AIR_STATE,
    FlatWorld,
    GRASS_BLOCK_STATE,
)
from .world_physics import (
    explosion_drop_rng,
    explosion_ray_destroyed_blocks,
    is_explosion_proof,
    is_gravity_block,
    is_tnt_block,
    lowest_unsupported_gravity,
    reachable_tnt_from_blast_seeds,
)

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s %(message)s",
)

_PLAY_SB_PACKET_NAMES = {
    PLAY_SB_TELEPORT_CONFIRM: "teleport_confirm",
    PLAY_SB_CHUNK_BATCH_RECEIVED: "chunk_batch_received",
    PLAY_SB_TICK_END: "tick_end",
    PLAY_SB_CHAT_COMMAND: "chat_command",
    PLAY_SB_CHAT_COMMAND_SIGNED: "chat_command_signed",
    PLAY_SB_CHAT_MESSAGE: "chat_message",
    PLAY_SB_CLIENT_COMMAND: "client_command",
    PLAY_SB_KEEP_ALIVE: "keep_alive",
    PLAY_SB_POSITION: "position",
    PLAY_SB_POSITION_LOOK: "position_look",
    PLAY_SB_LOOK: "look",
    PLAY_SB_FLYING: "flying",
    PLAY_SB_WINDOW_CLICK: "window_click",
    PLAY_SB_CLOSE_WINDOW: "close_window",
    PLAY_SB_BLOCK_DIG: "block_dig",
    PLAY_SB_USE_ENTITY: "use_entity",
    PLAY_SB_PING_REQUEST: "ping_request",
    PLAY_SB_ABILITIES: "abilities",
    PLAY_SB_PLAYER_INPUT: "player_input",
    PLAY_SB_PLAYER_LOADED: "player_loaded",
    PLAY_SB_BLOCK_PLACE: "block_place",
    PLAY_SB_HELD_ITEM_SLOT: "held_item_slot",
    PLAY_SB_SET_CREATIVE_SLOT: "set_creative_slot",
}

# Not a real protocol id; recv thread enqueues this when the socket closes.
_PLAY_RECV_CLOSED = -1


def _coalesce_movement_packets(batch: list[tuple[int, bytes]]) -> list[tuple[int, bytes]]:
    """Collapse consecutive movement SB packets to the last one (same semantics as vanilla prediction)."""
    merged: list[tuple[int, bytes]] = []
    for pid, pl in batch:
        if pid == _PLAY_RECV_CLOSED:
            merged.append((pid, pl))
            break
        if pid in _PLAY_MOVEMENT_IDS:
            if merged and merged[-1][0] in _PLAY_MOVEMENT_IDS:
                merged[-1] = (pid, pl)
            else:
                merged.append((pid, pl))
        else:
            merged.append((pid, pl))
    return merged


def _trim_movement_burst_run(
    merged: list[tuple[int, bytes]],
    *,
    window_sec: float,
    max_per_window: int,
    keep_tail: int,
    player_state: dict,
    now_mono: float,
) -> tuple[list[tuple[int, bytes]], bool]:
    """When sliding-window movement count would exceed ``max_per_window``, keep only last ``keep_tail`` per consecutive run."""
    ws = max(0.05, float(window_sec))
    km = max(1, int(max_per_window))
    kt = max(1, int(keep_tail))

    start = float(player_state.setdefault("_mv_burst_win_start", now_mono))
    cnt = int(player_state.get("_mv_burst_win_count", 0))
    if now_mono - start >= ws:
        start = now_mono
        cnt = 0
        player_state["_mv_burst_win_start"] = start

    out: list[tuple[int, bytes]] = []
    trimmed = False
    i = 0
    while i < len(merged):
        pid, pl = merged[i]
        if pid == _PLAY_RECV_CLOSED:
            out.append((pid, pl))
            break
        if pid not in _PLAY_MOVEMENT_IDS:
            out.append((pid, pl))
            i += 1
            continue
        run_start = i
        while i < len(merged) and merged[i][0] in _PLAY_MOVEMENT_IDS:
            i += 1
        run = merged[run_start:i]
        ln = len(run)
        if cnt + ln > km:
            new_run = run[-kt:] if ln > kt else run
            if len(new_run) < ln:
                trimmed = True
            cnt += len(new_run)
            out.extend(new_run)
        else:
            cnt += ln
            out.extend(run)

    player_state["_mv_burst_win_count"] = cnt
    return out, trimmed


# Ability flags (clientbound/serverbound); matches wiki.vg Player Abilities.
_AB_INVULNERABLE = 1 << 0
_AB_FLYING = 1 << 1
_AB_ALLOW_FLYING = 1 << 2
_AB_INSTANT_BREAK = 1 << 3
# Creative spawn: invulnerable + allow flying + instant mine; flying toggled by client via SB abilities.
ABILITY_FLAGS_CREATIVE_DEFAULT = _AB_INVULNERABLE | _AB_ALLOW_FLYING | _AB_INSTANT_BREAK

# Login / player list gamemode id (0..3) — must match client.
_GAMEMODE_TO_BYTE = {"survival": 0, "creative": 1, "adventure": 2, "spectator": 3}

# packet_player_input bitflags order (minecraft-data 1.21.4)
_INPUT_FORWARD = 1 << 0
_INPUT_BACKWARD = 1 << 1
_INPUT_LEFT = 1 << 2
_INPUT_RIGHT = 1 << 3
_INPUT_JUMP = 1 << 4
_INPUT_SHIFT = 1 << 5
_INPUT_SPRINT = 1 << 6

# Rough survival melee reach (blocks²); vanilla ``entityInteractionRange`` is ~3 for survival.
_ENTITY_ATTACK_REACH_SQ = 4.75 * 4.75
_MOB_MELEE_DAMAGE = 3.0

_PLAY_CHAT_PACKET_IDS = frozenset(
    {
        PLAY_SB_CHAT_COMMAND,
        PLAY_SB_CHAT_COMMAND_SIGNED,
        PLAY_SB_CHAT_MESSAGE,
    }
)

# Handled on a dedicated thread so ping/keep-alive are not queued behind chunk sync or physics.
_PLAY_FAST_PATH_IDS = frozenset(
    {
        PLAY_SB_KEEP_ALIVE,
        PLAY_SB_PING_REQUEST,
        PLAY_SB_TICK_END,
        PLAY_SB_CHUNK_BATCH_RECEIVED,
    }
)

# Coalesced in the game loop: only the latest tick matters for state (client sends 20–100+ / s).
_PLAY_MOVEMENT_IDS = frozenset(
    {
        PLAY_SB_POSITION,
        PLAY_SB_POSITION_LOOK,
        PLAY_SB_LOOK,
        PLAY_SB_FLYING,
    }
)
# Only these change (x, z) used for chunk column checks.
_PLAY_CHUNKXZ_SYNC_IDS = frozenset(
    {
        PLAY_SB_POSITION,
        PLAY_SB_POSITION_LOOK,
    }
)

# Inbound game PriorityQueue ordering (lower int = processed first): movement > block dig/place > other.
_PLAY_PRIORITY_MOVEMENT_IDS = _PLAY_MOVEMENT_IDS | frozenset(
    {
        PLAY_SB_PLAYER_INPUT,
        PLAY_SB_ABILITIES,
        PLAY_SB_TELEPORT_CONFIRM,
        PLAY_SB_PLAYER_LOADED,
    }
)
_PLAY_PRIORITY_BLOCK_IDS = frozenset(
    {
        PLAY_SB_BLOCK_DIG,
        PLAY_SB_BLOCK_PLACE,
        PLAY_SB_CLIENT_COMMAND,
        PLAY_SB_USE_ENTITY,
    }
)


def _game_packet_priority(packet_id: int) -> int:
    if packet_id in _PLAY_PRIORITY_MOVEMENT_IDS:
        return 0
    if packet_id in _PLAY_PRIORITY_BLOCK_IDS:
        return 1
    return 2


# Pull up to this many game packets per loop turn so one slow handler does not block 1000 cheap ones.
_MAX_GAME_BATCH_DRAIN = 2048
# Backpressure: when full, recv thread blocks on put() so the client’s TCP window applies backpressure.
_GAME_INBOUND_MAXSIZE = 8192
# Pristine-heightmap chunk columns (no setblock/dig) — key (chunk_x, chunk_z).
_MAX_CHUNK_COLUMN_CACHE = 512
# Dedicated workers for spawn chunk generate/load (and future parallel encode paths).
_CHUNK_WORKER_THREADS = 8
# Concurrent client connection handlers (handshake + login + play; one job per TCP connection).
_NETWORK_WORKER_THREADS = 4

# Face indices match vanilla BlockFace order used by block_place / digging (wiki.vg).
_FACE_DELTAS = (
    (0, -1, 0),
    (0, 1, 0),
    (0, 0, -1),
    (0, 0, 1),
    (-1, 0, 0),
    (1, 0, 0),
)

_FALLBACK_BLOCK_DEFAULT_STATE = {
    "minecraft:air": 0,
    "minecraft:stone": 1,
    "minecraft:grass_block": 9,
    "minecraft:chest": 3010,
}

_BLOCK_DEFAULT_STATE_CACHE: dict[str, int] | None = None


def _block_default_state_lookup(name: str) -> int | None:
    global _BLOCK_DEFAULT_STATE_CACHE
    if _BLOCK_DEFAULT_STATE_CACHE is None:
        merged: dict[str, int] = dict(_FALLBACK_BLOCK_DEFAULT_STATE)
        bp = mc_data_dir() / "blocks.json"
        if bp.is_file():
            try:
                for b in json.loads(bp.read_text(encoding="utf-8")):
                    n = str(b["name"])
                    ds = int(b["defaultState"])
                    merged[n] = ds
                    merged["minecraft:" + n] = ds
            except (OSError, ValueError, KeyError, TypeError):
                pass
        _BLOCK_DEFAULT_STATE_CACHE = merged
    key = name.strip()
    if key in _BLOCK_DEFAULT_STATE_CACHE:
        return _BLOCK_DEFAULT_STATE_CACHE[key]
    if not key.startswith("minecraft:"):
        alt = "minecraft:" + key
        if alt in _BLOCK_DEFAULT_STATE_CACHE:
            return _BLOCK_DEFAULT_STATE_CACHE[alt]
    return None


_ITEM_ID_TO_NAME: dict[int, str] | None = None


def _item_registry_name(item_id: int) -> str | None:
    """Resolve registry item id from mc-data ``items.json`` (matches Slot.itemId)."""
    global _ITEM_ID_TO_NAME
    if _ITEM_ID_TO_NAME is None:
        merged: dict[int, str] = {}
        path = mc_data_dir() / "items.json"
        if path.is_file():
            try:
                for it in json.loads(path.read_text(encoding="utf-8")):
                    merged[int(it["id"])] = str(it["name"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        _ITEM_ID_TO_NAME = merged
    return _ITEM_ID_TO_NAME.get(item_id)


def _hotbar_index_from_creative_slot(slot: int) -> int | None:
    """Survival-style creative packet uses 0–8 for hotbar; some flows use 36–44."""
    if 0 <= slot <= 8:
        return slot
    if 36 <= slot <= 44:
        return slot - 36
    return None


class _LockedSendCodec:
    """Serialize ``send_packet`` when multiple threads share one connection (main + chat)."""

    __slots__ = ("_inner", "_lock")

    def __init__(self, inner: PacketCodec, lock: threading.Lock):
        self._inner = inner
        self._lock = lock

    def send_packet(self, packet_id: int, body: bytes = b"") -> None:
        with self._lock:
            self._inner.send_packet(packet_id, body)

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


class SLiteServer:
    def __init__(self, config: ServerConfig):
        self.config = config
        self._server_socket: socket.socket | None = None
        self._online_players = 0
        self._stop_event = threading.Event()
        self._shutdown_complete = False
        self._world = FlatWorld()
        self._world_lock = threading.RLock()
        self._world_min_y = -64
        self._world_height = 384
        # Keep chunk streaming behind config switch until encoder is fully validated.
        self._enable_chunk_packet = bool(config.enable_chunk_packets)
        self._chunk_biome_id = 0
        # Fully procedural chunks with no overrides in column — reuse encoded bytes + heightmap.
        self._chunk_column_cache: dict[tuple[int, int], tuple[bytes, tuple[int, ...]]] = {}
        # Spawn-area columns preloaded at startup (disk or generated); kept out of LRU eviction.
        # Other columns persist under world_dir/chunks and load via disk on cache miss.
        self._spawn_chunk_persistent: dict[tuple[int, int], tuple[bytes, tuple[int, ...]]] = {}
        # Chunk columns edited since startup — rewritten or invalidated on graceful shutdown only.
        self._dirty_chunk_columns: set[tuple[int, int]] = set()
        self._chunk_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=_CHUNK_WORKER_THREADS,
            thread_name_prefix="sliteserver-chunk",
        )
        self._client_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=_NETWORK_WORKER_THREADS,
            thread_name_prefix="sliteserver-client",
        )
        self._level_world_age = 0
        self._level_day_time = 1000
        self._last_broadcast_day_time: int | None = None
        self._world_clock_lock = threading.Lock()
        self._world_clock_last_mono: float | None = None
        self._mp_runtime: MPRuntime | None = None
        self._play_sessions = 0
        self._play_sessions_lock = threading.Lock()
        # Play-phase ``player_state`` dicts (for SIGINT shutdown flush before sockets tear down).
        self._active_play_states: list[dict] = []
        self._active_play_lock = threading.Lock()
        self.plugin_manager: PluginManager | None = (
            PluginManager(self) if config.enable_plugins else None
        )
        # MAP_CHUNK suffix: sky/block masks + full sky arrays (identical for every column at fixed world height).
        self._map_chunk_light_tail_cache: bytes | None = None
        # Global falling_block entities (avoid colliding with per-player mob eid counters).
        self._falling_block_entities: list[dict] = []
        self._next_falling_entity_id = itertools.count(10_000_000)
        self._primed_tnt_entities: list[dict] = []
        self._next_primed_tnt_eid = itertools.count(20_000_000)
        self._sched_batch_seq = itertools.count(1)
        self._sched_pending_batches: dict[int, tuple[PacketCodec, dict, int]] = {}
        self._sched_chunk_drainer_started = False

    @classmethod
    def from_default_config(cls) -> "SLiteServer":
        root = Path(__file__).resolve().parent.parent
        config_path = root / "server.json"
        return cls(ServerConfig.load(config_path))

    def serve_forever(self) -> None:
        root_log = logging.getLogger()
        lvl = getattr(logging, self.config.log_level.upper(), logging.INFO)
        root_log.setLevel(lvl)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            self._server_socket = server
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.settimeout(1.0)
            server.bind((self.config.host, self.config.port))
            server.listen()
            logging.info("SLiteServer listening on %s:%s", self.config.host, self.config.port)
            logging.info(
                "Client handler threads: %d | Chunk worker threads: %d",
                _NETWORK_WORKER_THREADS,
                _CHUNK_WORKER_THREADS,
            )
            logging.info("Chunk packet streaming enabled: %s", self._enable_chunk_packet)
            if self.config.enable_multiprocessing:
                self._mp_runtime = MPRuntime(self)
                self._mp_runtime.start()
            if self.config.pregenerate_spawn:
                self._prepare_spawn_chunks()
            if self.config.preload_saved_player_chunks:
                self._preload_saved_player_vicinity_chunks()

            if self.plugin_manager is not None:
                n = load_slp_plugins(self.plugin_manager, self.plugins_directory())
                if n:
                    logging.info("Registered %d plugin pack(s)", n)
                self.plugin_manager.enable_all()
                self.plugin_manager.dispatch(ServerStartedEvent(server=self))

            self._tcp_accept_loop()

    def _tcp_accept_loop(self) -> None:
        """Accept connections until :attr:`_stop_event` (listening socket must already be bound)."""
        server = self._server_socket
        if server is None:
            return
        while not self._stop_event.is_set():
            try:
                conn, addr = server.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop_event.is_set():
                    break
                raise
            self._client_executor.submit(self._handle_client, conn, addr)

    def shutdown(self) -> None:
        """Idempotent: safe from SIGINT handler and ``run.py`` ``finally`` (duplicate calls no-op)."""
        if self._shutdown_complete:
            return

        # Immediate feedback — disk flush used to run first and could block minutes with no output (Ctrl+C looked stuck).
        print("Stopping SLiteServer...", flush=True)
        logging.getLogger("sliteserver").info("Stopping server...")
        try:
            for h in logging.root.handlers:
                h.flush()
        except Exception:
            pass

        pm = self.plugin_manager
        if pm is not None:
            try:
                pm.dispatch(ServerStoppingEvent(server=self))
            finally:
                pm.disable_all()

        self._stop_event.set()

        fc = getattr(self, "_four_cluster", None)
        if fc is not None:
            try:
                fc.shutdown()
            except Exception:
                pass
            setattr(self, "_four_cluster", None)

        sock = self._server_socket
        if sock is not None:
            self._server_socket = None
            try:
                sock.close()
            except OSError:
                pass

        if self._mp_runtime is not None:
            try:
                self._mp_runtime.stop()
            except Exception:
                pass
            self._mp_runtime = None

        try:
            try:
                self._flush_world_buffers_on_shutdown()
            except Exception:
                logging.getLogger("sliteserver.shutdown").exception("Shutdown world/player flush failed")
            try:
                self._client_executor.shutdown(wait=True, cancel_futures=False)
            except Exception:
                pass
            try:
                self._chunk_executor.shutdown(wait=True, cancel_futures=False)
            except Exception:
                pass
        finally:
            self._shutdown_complete = True

    def _flush_world_buffers_on_shutdown(self) -> None:
        """Write overrides + players; flush dirty chunk columns (or drop stale bins) in one pass."""
        log = logging.getLogger("sliteserver.shutdown")

        def _shutdown_progress(label: str, cur: int, total: int, *, bucket_pct: int = 5) -> None:
            """Print + log at ~bucket_pct%% steps (always first and last item)."""
            if total <= 0:
                return
            pct = (100 * cur) // total
            bucket = pct // bucket_pct
            prev_pct = (100 * (cur - 1)) // total if cur > 1 else -1
            prev_bucket = prev_pct // bucket_pct if cur > 1 else -1
            if cur == total or cur == 1 or bucket != prev_bucket:
                line = f"  {label}: {cur}/{total} ({pct}%)"
                print(line, flush=True)
                log.info(line)

        wd = self.world_directory()
        with self._active_play_lock:
            players = list(self._active_play_states)

        print("Saving world data...", flush=True)
        log.info("Shutdown: saving world data...")

        save_players = [ps for ps in players if self.config.persist_player_data]
        n_players_saved = 0
        if not self.config.persist_player_data:
            sk = "  Player data: skipped (persist_player_data=false)"
            print(sk, flush=True)
            log.info(sk.strip())
        elif not save_players:
            sk = "  Player data: 0/0 (no online players)"
            print(sk, flush=True)
            log.info(sk.strip())
        for i, ps in enumerate(save_players, start=1):
            try:
                save_player_dat(wd, ps)
                n_players_saved += 1
            except Exception as exc:
                log.warning("Shutdown: player dat save failed: %s", exc)
            _shutdown_progress("Player data", i, len(save_players))

        n_chunks = 0
        n_invalidated = 0
        with self._world_lock:
            ov = self._world.export_block_overrides()
            try:
                save_block_overrides(wd, ov, fsync=True)
            except OSError as exc:
                log.warning("Shutdown: block overrides save failed: %s", exc)
            po = f"  Block overrides: {len(ov)} entries"
            print(po, flush=True)
            log.info(po.strip())

            pending = sorted(self._dirty_chunk_columns)
            phase_chunk = "Chunk columns (write)" if self.config.persist_generated_chunks else "Chunk columns (invalidate)"
            if not pending:
                empty_chunks = "  Chunk columns: 0/0 (nothing dirty)"
                print(empty_chunks, flush=True)
                log.info(empty_chunks.strip())
            if self.config.persist_generated_chunks:
                total_ch = len(pending)
                for i, (cx, cz) in enumerate(pending, start=1):
                    try:
                        raw, ws = self._materialize_chunk_column_unlocked(cx, cz)
                        save_chunk_column(wd, cx, cz, raw, tuple(ws), fsync=True)
                        self._dirty_chunk_columns.discard((cx, cz))
                        n_chunks += 1
                    except Exception as exc:
                        log.warning("Shutdown: chunk (%d,%d) save failed: %s", cx, cz, exc)
                    _shutdown_progress(phase_chunk, i, total_ch)
            else:
                total_ch = len(pending)
                for i, (cx, cz) in enumerate(pending, start=1):
                    try:
                        invalidate_chunk_column_files(wd, cx, cz)
                        self._dirty_chunk_columns.discard((cx, cz))
                        n_invalidated += 1
                    except OSError as exc:
                        log.warning("Shutdown: invalidate chunk (%d,%d) failed: %s", cx, cz, exc)
                    _shutdown_progress(phase_chunk, i, total_ch)

        done = "World save complete."
        print(done, flush=True)
        log.info(done)
        log.info(
            "Shutdown flush: block overrides=%d entries, chunk columns written=%d, "
            "chunk columns invalidated=%d, online snapshots=%d, playerdata files=%d",
            len(ov),
            n_chunks,
            n_invalidated,
            len(players),
            n_players_saved,
        )

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        conn.settimeout(15)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        codec = PacketCodec(conn)
        try:
            packet_id, payload = codec.recv_packet()
            if packet_id != 0x00:
                return

            stream = io.BytesIO(payload)
            client_protocol = codec.read_varint(stream)
            server_address = codec.read_string(stream)
            server_port = codec.read_ushort(stream)
            next_state = codec.read_varint(stream)

            logging.info(
                "Handshake from %s protocol=%s host=%s port=%s state=%s",
                addr,
                client_protocol,
                server_address,
                server_port,
                next_state,
            )

            if next_state == 1:
                self._handle_status(codec)
            elif next_state == 2:
                self._handle_login_phase2(codec)
        except (ConnectionError, EOFError, OSError, ValueError) as exc:
            logging.warning("Client %s disconnected (%s)", addr, exc)
        finally:
            conn.close()

    def _handle_status(self, codec: PacketCodec) -> None:
        packet_id, _ = codec.recv_packet()
        if packet_id != 0x00:
            return

        status = {
            "version": {
                "name": self.config.version_name,
                "protocol": self.config.protocol_version,
            },
            "players": {
                "max": self.config.max_players,
                "online": self._online_players,
                "sample": [],
            },
            "description": {"text": self.config.motd},
        }
        if self.config.favicon:
            status["favicon"] = self.config.favicon

        codec.send_packet(0x00, codec.write_json(status))

        ping_packet_id, ping_payload = codec.recv_packet()
        if ping_packet_id != 0x01:
            return
        ping_stream = io.BytesIO(ping_payload)
        ping_value = codec.read_long(ping_stream)
        codec.send_packet(0x01, codec.write_long(ping_value))

    def _handle_login_phase2(self, codec: PacketCodec) -> None:
        packet_id, payload = codec.recv_packet()
        if packet_id != LOGIN_SB_LOGIN_START:
            return

        stream = io.BytesIO(payload)
        player_name = codec.read_string(stream)

        player_uuid: uuid.UUID
        remaining = len(payload) - stream.tell()
        if remaining == 16:
            # Some versions send UUID directly after player name.
            player_uuid = codec.read_uuid(stream)
        elif remaining >= 17:
            # Some versions use optional UUID: bool + UUID.
            has_uuid = codec.read_bool(stream)
            if has_uuid and (len(payload) - stream.tell()) >= 16:
                player_uuid = codec.read_uuid(stream)
            else:
                player_uuid = self._offline_uuid(player_name)
        else:
            player_uuid = self._offline_uuid(player_name)

        logging.info("Login Start name=%s uuid=%s", player_name, player_uuid)

        # Offline-mode path: no encryption, direct Login Success.
        login_success_body = codec.write_uuid(player_uuid) + codec.write_string(player_name) + b"\x00"
        codec.send_packet(LOGIN_CB_LOGIN_SUCCESS, login_success_body)
        logging.info("Login Success sent to %s (waiting for Login Acknowledged)", player_name)

        ack_id, _ = codec.recv_packet()
        if ack_id != LOGIN_SB_LOGIN_ACKNOWLEDGED:
            return

        if self._handle_configuration_phase2(codec, player_name):
            self._handle_play_phase3_minimal(codec, player_name, player_uuid)

    def _handle_configuration_phase2(self, codec: PacketCodec, player_name: str) -> bool:
        # Minimal configuration placeholders for current phase.
        self._send_config_brand(codec)
        self._send_feature_flags(codec)
        self._send_known_packs(codec)

        # Try to receive a few client packets (known packs/client info), but never block long.
        self._drain_configuration_packets(codec, player_name, limit=4, timeout_s=0.2)

        # Send the minimal registry listing required for vanilla clients to accept Login(play).
        self._send_minimal_registry_data(codec)
        self._send_empty_update_tags(codec)

        codec.send_packet(CONFIG_CB_FINISH, b"")

        # Client may send packets in different order; consume a few and
        # wait for finish ack.
        for _ in range(16):
            packet_id, payload = codec.recv_packet()
            logging.info("CFG recv from %s: packet_id=0x%02X len=%d", player_name, packet_id, len(payload))
            if packet_id == CONFIG_SB_FINISH_ACK:
                logging.info("Configuration ack received from %s", player_name)
                return True

        logging.info("Configuration not finished by %s (phase 2 placeholder)", player_name)
        return False

    def _play_network_recv_loop(
        self,
        codec: PacketCodec,
        inbound_fast: queue.Queue,
        inbound_priority: queue.PriorityQueue,
        chat_queue: queue.Queue,
        stop_recv: threading.Event,
        player_name: str,
        player_state: dict,
    ) -> None:
        """Blocking recv; chat / fast path / gameplay by priority (movement before blocks before misc)."""
        seq_it = player_state["_pq_seq"]
        try:
            while not stop_recv.is_set():
                packet_id, payload = codec.recv_packet()
                if packet_id in _PLAY_CHAT_PACKET_IDS:
                    chat_queue.put((packet_id, payload))
                elif packet_id in _PLAY_FAST_PATH_IDS:
                    inbound_fast.put((packet_id, payload))
                else:
                    pr = _game_packet_priority(packet_id)
                    inbound_priority.put((pr, next(seq_it), (packet_id, payload)))
        except (ConnectionError, EOFError, OSError, ValueError) as exc:
            if isinstance(exc, ConnectionError):
                logging.info("Play network recv ended (%s): client disconnected (%s)", player_name, exc)
            else:
                logging.info("Play network recv ended (%s): %s", player_name, exc)
        finally:
            stop_recv.set()
            for qname, q in (
                ("fast", inbound_fast),
                ("priority_game", inbound_priority),
                ("chat", chat_queue),
            ):
                try:
                    if isinstance(q, queue.PriorityQueue):
                        q.put((-1, next(seq_it), (_PLAY_RECV_CLOSED, b"")), timeout=5.0)
                    else:
                        q.put((_PLAY_RECV_CLOSED, b""), timeout=5.0)
                except queue.Full:
                    logging.warning("Play queue %s stuck full for %s", qname, player_name)

    def _play_chat_loop(
        self,
        codec: PacketCodec,
        player_name: str,
        player_state: dict,
        chat_queue: queue.Queue,
        stop_recv: threading.Event,
    ) -> None:
        sess = player_state["_session_lock"]
        while True:
            try:
                packet_id, payload = chat_queue.get(timeout=0.5)
            except queue.Empty:
                if stop_recv.is_set():
                    break
                continue

            if packet_id == _PLAY_RECV_CLOSED:
                break

            if self.config.log_play_packets:
                pname = _PLAY_SB_PACKET_NAMES.get(packet_id, f"unknown_0x{packet_id:02x}")
                logging.getLogger("sliteserver.play").debug(
                    "CHAT SB %s id=0x%02x len=%d",
                    pname,
                    packet_id,
                    len(payload),
                )

            with sess:
                if packet_id == PLAY_SB_CHAT_COMMAND:
                    self._handle_chat_command(codec, payload, player_state, player_name)
                elif packet_id == PLAY_SB_CHAT_COMMAND_SIGNED:
                    self._handle_chat_command_signed(codec, payload, player_state, player_name)
                elif packet_id == PLAY_SB_CHAT_MESSAGE:
                    self._handle_chat_message(codec, payload, player_state, player_name)

    def _play_fast_loop(
        self,
        codec: PacketCodec,
        player_name: str,
        player_state: dict,
        inbound_fast: queue.Queue,
        stop_recv: threading.Event,
    ) -> None:
        """Ping / keep-alive / tick_end / chunk_batch: never wait behind chunk encode or session work."""
        ka = player_state["_keepalive_emit"]
        while True:
            try:
                packet_id, payload = inbound_fast.get(timeout=0.2)
            except queue.Empty:
                now = time.time()
                if now - ka["last"] >= 10.0:
                    codec.send_packet(PLAY_CB_KEEP_ALIVE, struct.pack(">q", ka["next_id"]))
                    ka["next_id"] += 1
                    ka["last"] = now
                if stop_recv.is_set():
                    break
                continue

            if packet_id == _PLAY_RECV_CLOSED:
                break

            if self.config.log_play_packets:
                pname = _PLAY_SB_PACKET_NAMES.get(packet_id, f"unknown_0x{packet_id:02x}")
                logging.getLogger("sliteserver.play").debug(
                    "FAST SB %s id=0x%02x len=%d",
                    pname,
                    packet_id,
                    len(payload),
                )

            if packet_id == PLAY_SB_KEEP_ALIVE and len(payload) == 8:
                codec.send_packet(PLAY_CB_KEEP_ALIVE, payload)
            elif packet_id == PLAY_SB_PING_REQUEST and len(payload) >= 8:
                codec.send_packet(PLAY_CB_PING_RESPONSE, payload[:8])
            elif packet_id == PLAY_SB_TICK_END:
                pass
            elif packet_id == PLAY_SB_CHUNK_BATCH_RECEIVED:
                pass

            now = time.time()
            if now - ka["last"] >= 10.0:
                codec.send_packet(PLAY_CB_KEEP_ALIVE, struct.pack(">q", ka["next_id"]))
                ka["next_id"] += 1
                ka["last"] = now

    def _take_priority_game_batch(
        self, inbound_priority: queue.PriorityQueue, stop_recv: threading.Event
    ) -> list[tuple[int, bytes]] | None:
        """Drain lowest-priority-number packets first (movement < block interact < other)."""
        try:
            _pr, _seq, first_item = inbound_priority.get(timeout=0.25)
        except queue.Empty:
            if stop_recv.is_set():
                return None
            return []
        batch = [first_item]
        for _ in range(_MAX_GAME_BATCH_DRAIN - 1):
            try:
                _p, _s, item = inbound_priority.get_nowait()
                batch.append(item)
            except queue.Empty:
                break
        return batch

    def _play_game_loop(
        self,
        codec: PacketCodec,
        player_name: str,
        player_state: dict,
        inbound_priority: queue.PriorityQueue,
        stop_recv: threading.Event,
    ) -> None:
        sess = player_state["_session_lock"]
        log_play = logging.getLogger("sliteserver.play")
        log_tick = logging.getLogger("sliteserver.tick")
        pq_seq = player_state["_pq_seq"]
        while True:
            batch = self._take_priority_game_batch(inbound_priority, stop_recv)
            if batch is None:
                break

            if batch:
                merged = _coalesce_movement_packets(batch)
                burst_trimmed = False
                if self.config.movement_burst_enabled:
                    merged, burst_trimmed = _trim_movement_burst_run(
                        merged,
                        window_sec=self.config.movement_burst_window_sec,
                        max_per_window=self.config.movement_burst_max_per_window,
                        keep_tail=self.config.movement_burst_keep_tail,
                        player_state=player_state,
                        now_mono=time.monotonic(),
                    )
                max_per = max(1, self.config.max_game_packets_per_tick)
                has_closed = any(pid == _PLAY_RECV_CLOSED for pid, _ in merged)
                if has_closed:
                    to_process = merged
                elif len(merged) > max_per:
                    to_process = merged[:max_per]
                    for pid, pl in merged[max_per:]:
                        inbound_priority.put((_game_packet_priority(pid), next(pq_seq), (pid, pl)))
                else:
                    to_process = merged

                tick_start = time.perf_counter()
                need_chunk_sync = False
                for packet_id, payload in to_process:
                    if packet_id == _PLAY_RECV_CLOSED:
                        return

                    if self.config.log_play_packets:
                        pname = _PLAY_SB_PACKET_NAMES.get(packet_id, f"unknown_0x{packet_id:02x}")
                        log_play.debug(
                            "GAME SB %s id=0x%02x len=%d",
                            pname,
                            packet_id,
                            len(payload),
                        )
                    with sess:
                        if packet_id == PLAY_SB_POSITION:
                            self._apply_serverbound_position(payload, player_state)
                        elif packet_id == PLAY_SB_POSITION_LOOK:
                            self._apply_serverbound_position_look(payload, player_state)
                        elif packet_id == PLAY_SB_LOOK:
                            self._apply_serverbound_look(payload, player_state)
                        elif packet_id == PLAY_SB_FLYING:
                            self._apply_serverbound_flying(payload, player_state)
                        elif packet_id == PLAY_SB_TELEPORT_CONFIRM:
                            self._handle_teleport_confirm(payload, player_state)
                        elif packet_id == PLAY_SB_CLIENT_COMMAND:
                            self._handle_client_command(codec, payload, player_state)
                        elif packet_id == PLAY_SB_ABILITIES:
                            self._handle_serverbound_abilities(codec, payload, player_state)
                        elif packet_id == PLAY_SB_PLAYER_INPUT:
                            self._handle_serverbound_player_input(payload, player_state)
                        elif packet_id == PLAY_SB_PLAYER_LOADED:
                            pass
                        elif packet_id == PLAY_SB_BLOCK_DIG:
                            self._handle_block_dig(codec, payload, player_state)
                        elif packet_id == PLAY_SB_USE_ENTITY:
                            self._handle_use_entity(codec, payload, player_state)
                        elif packet_id == PLAY_SB_SET_CREATIVE_SLOT:
                            self._handle_set_creative_slot(codec, payload, player_state)
                        elif packet_id == PLAY_SB_HELD_ITEM_SLOT:
                            self._handle_held_item_slot(payload, player_state)
                        elif packet_id == PLAY_SB_BLOCK_PLACE:
                            self._handle_block_place(codec, payload, player_state)
                        elif packet_id == PLAY_SB_CLOSE_WINDOW:
                            self._handle_close_window(codec, payload, player_state)
                        elif packet_id == PLAY_SB_WINDOW_CLICK:
                            self._handle_window_click(codec, payload, player_state)
                        else:
                            log_play.debug(
                                "unhandled SB from %s: packet_id=0x%02X len=%d",
                                player_name,
                                packet_id,
                                len(payload),
                            )
                        if packet_id in _PLAY_CHUNKXZ_SYNC_IDS:
                            need_chunk_sync = True

                if need_chunk_sync:
                    player_state["_chunk_sync_deferred"] = True

                if burst_trimmed and self.config.movement_burst_sync_client:
                    with sess:
                        self._maybe_send_burst_position_sync(codec, player_state)

                elapsed_ms = (time.perf_counter() - tick_start) * 1000.0
                target_ms = float(max(1, self.config.tick_time_ms))
                if elapsed_ms > target_ms:
                    now = time.time()
                    last_log = player_state.setdefault("_last_cant_keep_up_log", 0.0)
                    cooldown = max(0.1, self.config.cant_keep_up_log_cooldown_sec)
                    if now - last_log >= cooldown:
                        player_state["_last_cant_keep_up_log"] = now
                        behind = elapsed_ms - target_ms
                        ticks_equiv = behind / target_ms
                        qsz = inbound_priority.qsize()
                        log_tick.warning(
                            "Can't keep up! Is the server overloaded? "
                            "Running %.1fms behind (~%.2f× target tick); "
                            "handled %d packets; priority_game queue=%d; player=%s",
                            behind,
                            ticks_equiv,
                            len(to_process),
                            qsz,
                            player_name,
                        )

                if self._mp_runtime is not None:
                    self._mp_runtime.notify_tick_ms(elapsed_ms)

            if player_state.get("_chunk_sync_deferred") and inbound_priority.empty():
                self._sync_chunks_if_chunk_column_changed(codec, player_state)
                player_state["_chunk_sync_deferred"] = False

            now_sim = time.monotonic()
            last_sim = player_state.get("_last_sim_time")
            if last_sim is None:
                player_state["_last_sim_time"] = now_sim
                sim_dt = 0.0
            else:
                sim_dt = min(1.0, now_sim - last_sim)
                player_state["_last_sim_time"] = now_sim
            self._world_sim_tick(codec, player_state, sim_dt)
            if self.plugin_manager is not None:
                self.plugin_manager.dispatch(
                    PlayerTickEvent(
                        server=self,
                        player=self._plugin_player(player_name, player_state),
                        sim_dt=sim_dt,
                    )
                )

    def _apply_loaded_player_state(self, player_state: dict, loaded: dict) -> None:
        """Overlay keys from ``player_data_storage.load_player_dat`` onto fresh defaults."""
        for key in (
            "x",
            "y",
            "z",
            "yaw",
            "pitch",
            "health",
            "food",
            "saturation",
            "exhaustion",
            "xp_level",
            "total_xp",
            "experience_bar",
            "selected_hotbar",
        ):
            if key in loaded:
                player_state[key] = loaded[key]
        if "gamemode" in loaded:
            g = str(loaded["gamemode"]).lower()
            if g in _GAMEMODE_TO_BYTE:
                player_state["gamemode"] = g
        if "ability_flags" in loaded:
            player_state["ability_flags"] = int(loaded["ability_flags"])
        elif player_state.get("gamemode") == "creative":
            player_state["ability_flags"] = ABILITY_FLAGS_CREATIVE_DEFAULT
        else:
            player_state["ability_flags"] = 0
        if "hotbar_item_id" in loaded and "hotbar_item_count" in loaded:
            ids = loaded["hotbar_item_id"]
            cnts = loaded["hotbar_item_count"]
            player_state["hotbar_item_id"] = [ids[i] if i < len(ids) else None for i in range(9)]
            player_state["hotbar_item_count"] = [
                int(cnts[i]) if i < len(cnts) else 0 for i in range(9)
            ]
        if "storage_item_id" in loaded and "storage_item_count" in loaded:
            ids = loaded["storage_item_id"]
            cnts = loaded["storage_item_count"]
            player_state["storage_item_id"] = [ids[i] if i < len(ids) else None for i in range(27)]
            player_state["storage_item_count"] = [
                int(cnts[i]) if i < len(cnts) else 0 for i in range(27)
            ]
        if "armor_item_id" in loaded and "armor_item_count" in loaded:
            ids = loaded["armor_item_id"]
            cnts = loaded["armor_item_count"]
            player_state["armor_item_id"] = [ids[i] if i < len(ids) else None for i in range(4)]
            player_state["armor_item_count"] = [
                int(cnts[i]) if i < len(cnts) else 0 for i in range(4)
            ]
        if "offhand_item_id" in loaded:
            player_state["offhand_item_id"] = loaded.get("offhand_item_id")
            player_state["offhand_item_count"] = int(loaded.get("offhand_item_count", 0))
        player_state.setdefault("_chunks_real_ready", set())

    def _handle_play_phase3_minimal(
        self, codec: PacketCodec, player_name: str, player_uuid: uuid.UUID
    ) -> None:
        vd = max(2, min(32, self.config.view_distance))
        player_state = {
            "x": 0.0,
            "y": float(self._world.height_at(0, 0) + 2),
            "z": 0.0,
            "yaw": 0.0,
            "pitch": 0.0,
            "on_ground": False,
            "last_chunk_x": -999999,
            "last_chunk_z": -999999,
            "view_distance": vd,
            "loaded_chunks": set(),
            "next_window_id": 1,
            "inventory_state_id": 1,
            "inv_last_sent_container_state_id": None,
            "open_window_id": None,
            "open_window_slots": None,
            "open_chest_pos": None,
            "teleport_id": 2,
            "gamemode": self.config.default_gamemode,
            "ability_flags": ABILITY_FLAGS_CREATIVE_DEFAULT
            if self.config.default_gamemode == "creative"
            else 0,
            "health": 20.0,
            "food": 20,
            "saturation": 5.0,
            "xp_level": 0,
            "total_xp": 0,
            "experience_bar": 0.0,
            "exhaustion": 0.0,
            "_iframes_until": 0.0,
            "_starvation_accum": 0.0,
            "_next_entity_id": 2,
            "_world_entities": [],
            "_mob_rng": random.Random((hash(player_name) ^ (self._world.seed * 1315423911)) & 0xFFFFFFFF),
            "_spawn_accum_creature": 0.0,
            "_spawn_accum_monster": 0.0,
            "_last_sim_time": None,
            "input_bits": 0,
            "sneaking": False,
            "sprinting_input": False,
            "_session_lock": threading.RLock(),
            "_chunk_sync_lock": threading.Lock(),
            "_keepalive_emit": {"last": time.time(), "next_id": 1},
            "hotbar_item_id": [None] * 9,
            "hotbar_item_count": [0] * 9,
            "storage_item_id": [None] * 27,
            "storage_item_count": [0] * 27,
            "armor_item_id": [None] * 4,
            "armor_item_count": [0] * 4,
            "offhand_item_id": None,
            "offhand_item_count": 0,
            "inv_cursor_item_id": None,
            "inv_cursor_item_count": 0,
            "selected_hotbar": 0,
            "_pq_seq": itertools.count(),
            "_chunk_sync_deferred": False,
            "player_uuid": player_uuid,
            "player_name": player_name,
            # Chunk columns for which this client has received real MAP_CHUNK (placeholder pipeline only).
            "_chunks_real_ready": set(),
        }

        saved: dict | None = None
        if self.config.persist_player_data:
            saved = load_player_dat(self.world_directory(), player_uuid)
        if saved:
            self._apply_loaded_player_state(player_state, saved)

        self._send_play_login(codec, player_state)
        bx = int(math.floor(float(player_state["x"])))
        by = int(math.floor(float(player_state["y"])))
        bz = int(math.floor(float(player_state["z"])))
        self._send_spawn_position(codec, bx, by, bz)
        join_cx = bx // 16
        join_cz = bz // 16
        self._send_update_view_position(codec, join_cx, join_cz)
        self._send_update_view_distance(codec, vd)
        self._send_update_time(
            codec,
            world_age=self._level_world_age,
            day_time=self._level_day_time,
        )
        self._send_initial_position(
            codec,
            player_state,
            float(player_state["x"]),
            float(player_state["y"]),
            float(player_state["z"]),
            float(player_state.get("yaw", 0.0)),
            float(player_state.get("pitch", 0.0)),
        )
        self._send_player_abilities(codec, player_state)
        self._send_health_and_experience(codec, player_state)

        # Avoid handshake/login timeout while idle in play; recv blocks until client sends data.
        codec.sock.settimeout(None)

        send_lock = threading.Lock()
        play_codec = _LockedSendCodec(codec, send_lock)
        player_state["_codec"] = play_codec
        # Fast queue bounded so ping/KA drain without backlog; gameplay uses PriorityQueue
        # (movement before block dig/place before inventory/misc; chunk sync deferred until backlog drains).
        inbound_fast: queue.Queue = queue.Queue(4096)
        inbound_priority: queue.PriorityQueue = queue.PriorityQueue(_GAME_INBOUND_MAXSIZE)
        chat_queue: queue.Queue = queue.Queue(0)
        stop_recv = threading.Event()
        chat_thread = threading.Thread(
            target=self._play_chat_loop,
            args=(play_codec, player_name, player_state, chat_queue, stop_recv),
            name=f"chat-{player_name}",
            daemon=True,
        )
        fast_thread = threading.Thread(
            target=self._play_fast_loop,
            args=(play_codec, player_name, player_state, inbound_fast, stop_recv),
            name=f"fast-{player_name}",
            daemon=True,
        )
        recv_thread = threading.Thread(
            target=self._play_network_recv_loop,
            args=(codec, inbound_fast, inbound_priority, chat_queue, stop_recv, player_name, player_state),
            name=f"net-{player_name}",
            daemon=True,
        )
        chat_thread.start()
        fast_thread.start()
        recv_thread.start()

        # Client shows "loading terrain" after START_WAITING_FOR_CHUNKS; if we send inventory/recipes
        # first, the chunk bootstrap thread had not even started yet, so no MAP_CHUNK for a long time.
        self._send_start_waiting_chunks_event(play_codec)
        if self._enable_chunk_packet:

            def bootstrap_initial_chunks() -> None:
                try:
                    self._sync_player_chunks(play_codec, player_state)
                except Exception as exc:
                    logging.exception("Initial chunk sync failed for %s: %s", player_name, exc)

            threading.Thread(
                target=bootstrap_initial_chunks,
                name=f"chunks-{player_name}",
                daemon=True,
            ).start()

        self._sync_player_inventory_full(play_codec, player_state)
        self._send_declare_commands(play_codec)
        if self.config.sync_recipes:
            for pid, payload in login_recipe_sync_packets():
                play_codec.send_packet(pid, payload)
        if self.config.demo_spawn_entity:
            self._spawn_demo_entities(play_codec, player_state)

        try:
            with self._active_play_lock:
                self._active_play_states.append(player_state)
            with self._play_sessions_lock:
                self._play_sessions += 1
                self._online_players = self._play_sessions
            if self._mp_runtime is not None:
                self._mp_runtime.set_players(self._play_sessions)
            logging.info("Entered play for %s (view_distance=%s)", player_name, vd)
            if self.plugin_manager is not None:
                self.plugin_manager.dispatch(
                    PlayerJoinEvent(
                        server=self,
                        player=self._plugin_player(player_name, player_state),
                    )
                )
            self._play_game_loop(play_codec, player_name, player_state, inbound_priority, stop_recv)
        except Exception:
            logging.getLogger("sliteserver.play").exception(
                "===============================================================",
                "=    The server has been crashed. please report to SlitServer =",
                "===============================================================",
                "=    Player: ", player_name,
                "=    Player UUID: ", player_state["player_uuid"],
                "=    Player IP: ", player_state["player_ip"],
                "=    Player Port: ", player_state["player_port"],
                "=    Player Version: ", player_state["player_version"],
                "=    Player Protocol: ", player_state["player_protocol"],
                "=    Player Language: ", player_state["player_language"],
                "=    Player View Distance: ", player_state["player_view_distance"],
                "=    Player Simulation Distance: ", player_state["player_simulation_distance"],
                
            )
        finally:
            if self.plugin_manager is not None:
                try:
                    self.plugin_manager.dispatch(
                        PlayerQuitEvent(
                            server=self,
                            player=self._plugin_player(player_name, player_state),
                        )
                    )
                except Exception:
                    logging.getLogger("sliteserver.plugins").exception("PlayerQuitEvent dispatch failed")
            with self._active_play_lock:
                try:
                    self._active_play_states.remove(player_state)
                except ValueError:
                    pass
            self._sched_drop_pending_for_player(player_state)
            with self._play_sessions_lock:
                self._play_sessions -= 1
                self._online_players = self._play_sessions
            if self._mp_runtime is not None:
                self._mp_runtime.set_players(self._play_sessions)
            stop_recv.set()
            try:
                codec.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            chat_thread.join(timeout=5.0)
            fast_thread.join(timeout=5.0)
            recv_thread.join(timeout=5.0)
            if self.config.persist_player_data:
                try:
                    save_player_dat(self.world_directory(), player_state)
                except Exception as exc:
                    logging.getLogger("sliteserver.playerdata").warning(
                        "Persist player failed for %s: %s", player_name, exc
                    )

    def _send_play_login(self, codec: PacketCodec, player_state: dict) -> None:
        body = bytearray()
        body += struct.pack(">i", 1)  # entityId
        body += codec.write_bool(bool(self.config.hardcore))
        body += codec.write_varint(1) + codec.write_identifier("minecraft:overworld")  # worldNames
        body += codec.write_varint(self.config.max_players)
        vd = max(2, min(32, self.config.view_distance))
        body += codec.write_varint(vd)  # viewDistance
        body += codec.write_varint(vd)  # simulationDistance
        body += codec.write_bool(False)  # reducedDebugInfo
        body += codec.write_bool(True)  # enableRespawnScreen
        body += codec.write_bool(False)  # doLimitedCrafting
        body += self._encode_play_spawn_info(codec, player_state)
        body += codec.write_bool(False)  # enforcesSecureChat
        codec.send_packet(PLAY_CB_LOGIN, bytes(body))

    def _encode_play_spawn_info(self, codec: PacketCodec, player_state: dict) -> bytes:
        """SpawnInfo section shared by login and respawn (dimension … seaLevel)."""
        body = bytearray()
        body += codec.write_varint(0)  # dimension id in dimension_type registry
        body += codec.write_identifier("minecraft:overworld")
        body += struct.pack(">q", 0)  # hashedSeed
        gm_raw = str(player_state.get("gamemode", self.config.default_gamemode)).lower()
        gm = gm_raw if gm_raw in _GAMEMODE_TO_BYTE else self.config.default_gamemode
        body += struct.pack(">b", _GAMEMODE_TO_BYTE.get(str(gm).lower(), 0))
        body += struct.pack(">B", 0xFF)  # previousGamemode undefined
        body += codec.write_bool(False)  # isDebug
        body += codec.write_bool(True)  # isFlat
        body += codec.write_bool(False)  # death optional absent
        body += codec.write_varint(0)  # portalCooldown
        body += codec.write_varint(63)  # seaLevel
        return bytes(body)

    def _handle_client_command(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        """``client_command``: action 0 = perform respawn (1.21.4)."""
        try:
            stream = io.BytesIO(payload)
            action = PacketCodec.read_varint(stream)
        except Exception:
            return
        if action != 0:
            return
        self._apply_player_respawn(codec, player_state)

    def _apply_player_respawn(self, codec: PacketCodec, player_state: dict) -> None:
        """Respawn at default world spawn (matches fresh join); closes client death screen."""
        if bool(self.config.hardcore):
            return
        with self._world_lock:
            sx = 0.0
            sz = 0.0
            sy = float(self._world.height_at(0, 0) + 2)
        player_state["x"] = sx
        player_state["y"] = sy
        player_state["z"] = sz
        player_state["on_ground"] = False
        player_state["health"] = 20.0
        player_state["food"] = 20
        player_state["saturation"] = 5.0
        player_state["exhaustion"] = 0.0
        player_state["_starvation_accum"] = 0.0
        player_state["_iframes_until"] = 0.0
        player_state["last_chunk_x"] = -999999
        player_state["last_chunk_z"] = -999999
        player_state["_chunk_sync_deferred"] = True

        rb = bytearray(self._encode_play_spawn_info(codec, player_state))
        rb.append(0)  # copyMetadata (u8)
        codec.send_packet(PLAY_CB_RESPAWN, bytes(rb))

        bx = int(math.floor(sx))
        byi = int(math.floor(sy))
        bz = int(math.floor(sz))
        self._send_spawn_position(codec, bx, byi, bz)
        self._send_update_view_position(codec, bx // 16, bz // 16)
        self._send_initial_position(
            codec,
            player_state,
            sx,
            sy,
            sz,
            float(player_state.get("yaw", 0.0)),
            float(player_state.get("pitch", 0.0)),
        )
        self._send_player_abilities(codec, player_state)
        self._send_health_and_experience(codec, player_state)

    def _send_start_waiting_chunks_event(self, codec: PacketCodec) -> None:
        body = struct.pack(">Bf", 13, 0.0)
        codec.send_packet(PLAY_CB_GAME_EVENT, body)

    def _send_initial_position(
        self,
        codec: PacketCodec,
        player_state: dict,
        x: float,
        y: float,
        z: float,
        yaw: float = 0.0,
        pitch: float = 0.0,
    ) -> None:
        tid = int(player_state.get("teleport_id", 1))
        player_state["_teleport_pending_id"] = tid
        body = bytearray()
        body += codec.write_varint(tid)
        body += struct.pack(">d", x)  # x
        body += struct.pack(">d", y)  # y
        body += struct.pack(">d", z)  # z
        body += struct.pack(">d", 0.0)  # dx
        body += struct.pack(">d", 0.0)  # dy
        body += struct.pack(">d", 0.0)  # dz
        body += struct.pack(">f", yaw)
        body += struct.pack(">f", pitch)
        body += struct.pack(">I", 0)  # flags bitset
        codec.send_packet(PLAY_CB_POSITION, bytes(body))
        player_state["teleport_id"] = tid + 1

    def _handle_teleport_confirm(self, payload: bytes, player_state: dict) -> None:
        """Clear teleport gate so client movement packets cannot overwrite position before sync."""
        try:
            stream = io.BytesIO(payload)
            tid = PacketCodec.read_varint(stream)
        except Exception:
            return
        pending = player_state.get("_teleport_pending_id")
        if pending is not None and int(tid) == int(pending):
            player_state["_teleport_pending_id"] = None

    def _send_player_abilities(self, codec: PacketCodec, player_state: dict) -> None:
        """Clientbound Player Abilities: flags i8, flyingSpeed f32, walkingSpeed f32 (protocol 769)."""
        flags = int(player_state.get("ability_flags", ABILITY_FLAGS_CREATIVE_DEFAULT))
        flags = max(-128, min(127, flags))
        flying_speed = 0.05
        walking_speed = 0.1
        body = struct.pack(">bff", flags, flying_speed, walking_speed)
        codec.send_packet(PLAY_CB_PLAYER_ABILITIES, body)

    def _send_health_and_experience(self, codec: PacketCodec, player_state: dict) -> None:
        """Survival HUD: health / hunger / saturation + XP bar (protocol update_health / experience)."""
        hp = struct.pack(
            ">f",
            float(player_state.get("health", 20.0)),
        )
        hp += PacketCodec.write_varint(int(player_state.get("food", 20)))
        hp += struct.pack(">f", float(player_state.get("saturation", 5.0)))
        codec.send_packet(PLAY_CB_UPDATE_HEALTH, hp)
        bar = float(player_state.get("experience_bar", 0.0))
        lvl = int(player_state.get("xp_level", 0))
        total = int(player_state.get("total_xp", 0))
        xp = struct.pack(">f", bar) + PacketCodec.write_varint(lvl) + PacketCodec.write_varint(total)
        codec.send_packet(PLAY_CB_EXPERIENCE, xp)

    def _sync_player_hotbar(self, codec: PacketCodec, player_state: dict) -> None:
        for i in range(9):
            self._send_hotbar_set_slot(codec, player_state, i)

    def _item_stack_at_protocol_slot(
        self, player_state: dict, protocol_slot: int
    ) -> tuple[int | None, int]:
        """Return ``(item_id, count)`` for player inventory window slot index (0–45)."""
        if protocol_slot <= 4:
            return None, 0
        if protocol_slot == PLAYER_INV_ARMOR_BOOTS:
            i = 0
        elif protocol_slot == PLAYER_INV_ARMOR_LEGGINGS:
            i = 1
        elif protocol_slot == PLAYER_INV_ARMOR_CHEST:
            i = 2
        elif protocol_slot == PLAYER_INV_ARMOR_HELMET:
            i = 3
        else:
            i = -1
        if 0 <= i <= 3:
            aids = player_state.get("armor_item_id") or [None] * 4
            acnts = player_state.get("armor_item_count") or [0] * 4
            hid = aids[i] if i < len(aids) else None
            cnt = int(acnts[i]) if i < len(acnts) else 0
            if hid is None or cnt <= 0:
                return None, 0
            return int(hid), cnt
        if PLAYER_INV_STORAGE_FIRST <= protocol_slot <= PLAYER_INV_STORAGE_LAST:
            idx = protocol_slot - PLAYER_INV_STORAGE_FIRST
            sids = player_state.get("storage_item_id") or [None] * 27
            scnts = player_state.get("storage_item_count") or [0] * 27
            hid = sids[idx] if idx < len(sids) else None
            cnt = int(scnts[idx]) if idx < len(scnts) else 0
            if hid is None or cnt <= 0:
                return None, 0
            return int(hid), cnt
        if PLAYER_INV_HOTBAR_FIRST <= protocol_slot <= PLAYER_INV_HOTBAR_LAST:
            hi = protocol_slot - PLAYER_INV_HOTBAR_FIRST
            hids = player_state.get("hotbar_item_id") or [None] * 9
            hcnts = player_state.get("hotbar_item_count") or [0] * 9
            hid = hids[hi] if hi < len(hids) else None
            cnt = int(hcnts[hi]) if hi < len(hcnts) else 0
            if hid is None or cnt <= 0:
                return None, 0
            return int(hid), cnt
        if protocol_slot == PLAYER_INV_OFFHAND:
            oid = player_state.get("offhand_item_id")
            oc = int(player_state.get("offhand_item_count", 0))
            if oid is None or oc <= 0:
                return None, 0
            return int(oid), oc
        return None, 0

    def _encode_carried_slot(self, player_state: dict) -> bytes:
        """Trailing ``Slot`` for ``ClientboundContainerSetContentPacket`` (cursor / carried item)."""
        cid = player_state.get("inv_cursor_item_id")
        cc = int(player_state.get("inv_cursor_item_count", 0))
        if cid is None or cc <= 0:
            return encode_slot_bytes(None, 0)
        return encode_slot_bytes(int(cid), cc)

    def _send_player_protocol_slot(
        self, codec: PacketCodec, player_state: dict, protocol_slot: int
    ) -> None:
        st = int(player_state["inventory_state_id"])
        player_state["inventory_state_id"] = st + 1
        hid, cnt = self._item_stack_at_protocol_slot(player_state, protocol_slot)
        if hid is None or cnt <= 0:
            slot_b = encode_slot_bytes(None, 0)
        else:
            slot_b = encode_slot_bytes(int(hid), cnt)
        body = (
            PacketCodec.write_varint(0)
            + PacketCodec.write_varint(st)
            + struct.pack(">h", protocol_slot)
            + slot_b
        )
        codec.send_packet(PLAY_CB_SET_SLOT, bytes(body))
        self._record_container_state_sent(player_state, st)

    def _sync_player_inventory_full(self, codec: PacketCodec, player_state: dict) -> None:
        """Single WINDOW_ITEMS for survival inventory (crafting + armor + main + hotbar + offhand)."""
        st = int(player_state["inventory_state_id"])
        player_state["inventory_state_id"] = st + 1
        body = bytearray()
        body += PacketCodec.write_varint(0)
        body += PacketCodec.write_varint(st)
        body += PacketCodec.write_varint(PLAYER_INV_SLOT_COUNT)
        for slot in range(PLAYER_INV_SLOT_COUNT):
            hid, cnt = self._item_stack_at_protocol_slot(player_state, slot)
            if hid is None or cnt <= 0:
                body += encode_slot_bytes(None, 0)
            else:
                body += encode_slot_bytes(int(hid), cnt)
        body += self._encode_carried_slot(player_state)
        codec.send_packet(PLAY_CB_WINDOW_ITEMS, bytes(body))
        self._record_container_state_sent(player_state, st)

    def _send_declare_commands(self, codec: PacketCodec) -> None:
        if not self.config.enable_commands:
            return
        codec.send_packet(PLAY_CB_DECLARE_COMMANDS, build_declare_commands())

    def _spawn_mob_death_loot(self, codec: PacketCodec, player_state: dict, ent: dict) -> None:
        if not self.config.mob_death_drops:
            return
        drops = drop_items_for_mob(str(ent.get("short_name", "")))
        if not drops:
            return
        bx = float(ent["x"])
        by = float(ent["y"])
        bz = float(ent["z"])
        n = len(drops)
        for i, (iid, cnt) in enumerate(drops):
            j = float(i) - 0.5 * float(n - 1)
            wx = bx + 0.18 * j
            wy = by + 0.15
            wz = bz + 0.18 * j
            self._spawn_item_drop_entity(codec, player_state, wx, wy, wz, iid, stack_count=cnt)

    def _send_hotbar_set_slot(self, codec: PacketCodec, player_state: dict, hotbar_index: int) -> None:
        self._send_player_protocol_slot(
            codec, player_state, hotbar_network_slot_index(hotbar_index)
        )

    def _pickup_nearby_item_entities(self, codec: PacketCodec, player_state: dict) -> None:
        if player_state.get("gamemode") == "spectator":
            return
        px = float(player_state["x"])
        py = float(player_state["y"])
        pz = float(player_state["z"])
        r_pick = 1.35
        r2 = r_pick * r_pick
        ids = player_state["hotbar_item_id"]
        cnts = player_state["hotbar_item_count"]
        s_ids = player_state["storage_item_id"]
        s_cnts = player_state["storage_item_count"]
        new_list: list[dict] = []
        inv_dirty = False
        for ent in player_state.get("_world_entities") or []:
            if ent.get("kind") != "item":
                new_list.append(ent)
                continue
            dx = float(ent["x"]) - px
            dy = float(ent["y"]) - py
            dz = float(ent["z"]) - pz
            if dx * dx + dy * dy + dz * dz > r2:
                new_list.append(ent)
                continue
            item_id = int(ent["item_id"])
            stack_sz = max(1, int(ent.get("count", 1)))
            updates, leftover = try_merge_into_hotbar(ids, cnts, item_id, stack_sz)
            updates_st: list[tuple[int, int]] = []
            if leftover > 0:
                updates_st, leftover = try_merge_into_storage(s_ids, s_cnts, item_id, leftover)
            picked = stack_sz - leftover
            if picked <= 0:
                new_list.append(ent)
                continue
            cb = (
                PacketCodec.write_varint(int(ent["eid"]))
                + PacketCodec.write_varint(1)
                + PacketCodec.write_varint(picked)
            )
            codec.send_packet(PLAY_CB_COLLECT, cb)
            inv_dirty = True
            if leftover > 0:
                ent["count"] = leftover
                meta = self._encode_item_entity_metadata(item_id, leftover)
                codec.send_packet(PLAY_CB_ENTITY_METADATA, PacketCodec.write_varint(int(ent["eid"])) + meta)
                new_list.append(ent)
            else:
                dbuf = PacketCodec.write_varint(1) + PacketCodec.write_varint(int(ent["eid"]))
                codec.send_packet(PLAY_CB_ENTITY_DESTROY, dbuf)
        player_state["_world_entities"] = new_list
        # One WINDOW_ITEMS avoids stacking many SET_SLOT revisions (client click stateId lag vs. pickup).
        if inv_dirty and player_state.get("open_window_id") is None:
            self._sync_player_inventory_full(codec, player_state)
        elif inv_dirty:
            ow = int(player_state["open_window_id"])
            self._send_chest_9x3_combined_window_items(codec, player_state, ow)

    def _spawn_tracked_mob(
        self,
        codec: PacketCodec,
        player_state: dict,
        x: float,
        y: float,
        z: float,
        short_name: str,
        *,
        spawn_cat: str | None = None,
    ) -> bool:
        """Spawn any mob type + metadata end marker; optional spawn category for caps/despawn."""
        entries = entity_type_registry_entries()
        if not entries:
            return False
        short = short_name.replace("minecraft:", "").strip().lower()
        key = f"minecraft:{short}"
        if key not in entries:
            return False
        tid = entries.index(key)
        eid = int(player_state["_next_entity_id"])
        player_state["_next_entity_id"] = eid + 1
        body = bytearray()
        body += PacketCodec.write_varint(eid)
        body += PacketCodec.write_uuid(uuid.uuid4())
        body += PacketCodec.write_varint(tid)
        body += struct.pack(">ddd", x, y, z)
        body += struct.pack(">bbb", 0, 0, 0)
        body += PacketCodec.write_varint(0)
        body += struct.pack(">hhh", 0, 0, 0)
        codec.send_packet(PLAY_CB_SPAWN_ENTITY, bytes(body))
        codec.send_packet(PLAY_CB_ENTITY_METADATA, PacketCodec.write_varint(eid) + b"\xff")
        ent: dict = {
            "eid": eid,
            "kind": "mob",
            "tid": tid,
            "short_name": short,
            "health": mob_default_health(short),
            "x": x,
            "y": y,
            "z": z,
            "ai_phase": random.uniform(0.0, 2.0 * math.pi),
        }
        if spawn_cat:
            ent["spawn_cat"] = spawn_cat
        player_state["_world_entities"].append(ent)
        return True

    def _demo_spawn_type_names(self) -> list[str]:
        if self.config.demo_entity_types:
            return [str(x) for x in self.config.demo_entity_types]
        short = self.config.demo_entity_type.replace("minecraft:", "").strip()
        return [short if short else "pig"]

    def _spawn_demo_entities(self, codec: PacketCodec, player_state: dict) -> None:
        """Spawn passive mobs around the player; tracked for minimal wander AI."""
        names = self._demo_spawn_type_names()
        n = max(len(names), 1)
        base_x = float(player_state["x"])
        base_y = float(player_state["y"])
        base_z = float(player_state["z"])
        radius = 3.0
        for i, short in enumerate(names):
            ang = (2.0 * math.pi * i) / n
            x = base_x + radius * math.cos(ang)
            z = base_z + radius * math.sin(ang)
            self._spawn_tracked_mob(codec, player_state, x, base_y, z, short, spawn_cat=None)

    @staticmethod
    def _encode_item_entity_metadata(item_network_id: int, count: int = 1) -> bytes:
        """Entity metadata index 8 ``item`` field — ``item_stack`` wire type (protocol 769)."""
        buf = bytearray()
        buf.append(8)
        buf.extend(PacketCodec.write_varint(7))
        buf.extend(PacketCodec.write_varint(count))
        buf.extend(PacketCodec.write_varint(item_network_id))
        buf.extend(PacketCodec.write_varint(0))
        buf.extend(PacketCodec.write_varint(0))
        buf.append(255)
        return bytes(buf)

    def _spawn_item_drop_entity(
        self,
        codec: PacketCodec,
        player_state: dict,
        wx: float,
        wy: float,
        wz: float,
        item_network_id: int,
        *,
        stack_count: int = 1,
    ) -> None:
        entries = entity_type_registry_entries()
        if not entries or "minecraft:item" not in entries:
            return
        tid = entries.index("minecraft:item")
        eid = int(player_state["_next_entity_id"])
        player_state["_next_entity_id"] = eid + 1
        body = bytearray()
        body += PacketCodec.write_varint(eid)
        body += PacketCodec.write_uuid(uuid.uuid4())
        body += PacketCodec.write_varint(tid)
        body += struct.pack(">ddd", wx, wy, wz)
        body += struct.pack(">bbb", 0, 0, 0)
        body += PacketCodec.write_varint(0)
        body += struct.pack(">hhh", 0, 0, 0)
        codec.send_packet(PLAY_CB_SPAWN_ENTITY, bytes(body))
        cnt = max(1, min(item_max_stack(item_network_id), int(stack_count)))
        meta = self._encode_item_entity_metadata(item_network_id, cnt)
        codec.send_packet(PLAY_CB_ENTITY_METADATA, PacketCodec.write_varint(eid) + meta)
        player_state["_world_entities"].append(
            {
                "eid": eid,
                "kind": "item",
                "tid": tid,
                "x": wx,
                "y": wy,
                "z": wz,
                "item_id": item_network_id,
                "count": cnt,
            }
        )

    def _spawn_block_drop_items(
        self,
        codec: PacketCodec,
        player_state: dict,
        bx: int,
        by: int,
        bz: int,
        broken_state_id: int,
    ) -> None:
        drops = drop_item_ids_for_block_state(broken_state_id)
        if not drops:
            return
        n = len(drops)
        for i, item_id in enumerate(drops):
            j = float(i) - 0.5 * float(n - 1)
            wx = bx + 0.5 + 0.12 * j
            wy = by + 0.35
            wz = bz + 0.5
            self._spawn_item_drop_entity(codec, player_state, wx, wy, wz, item_id)

    def _damage_player(self, codec: PacketCodec, player_state: dict, amount: float, yaw_degrees: float) -> None:
        """Apply survival-style damage with invulnerability frames; hurt_animation toward entity id 1 (player)."""
        gm = player_state.get("gamemode")
        if gm in ("creative", "spectator"):
            return
        now = time.monotonic()
        if now < float(player_state.get("_iframes_until", 0.0)):
            return
        player_state["_iframes_until"] = now + float(self.config.invulnerability_seconds)
        hp = max(0.0, float(player_state.get("health", 20.0)) - amount)
        player_state["health"] = hp
        self._send_health_and_experience(codec, player_state)
        yaw_rad = math.radians(yaw_degrees % 360.0)
        hb = PacketCodec.write_varint(1) + struct.pack(">f", yaw_rad)
        codec.send_packet(PLAY_CB_HURT_ANIMATION, bytes(hb))

    def _tick_mob_entities(self, codec: PacketCodec, player_state: dict, dt: float) -> None:
        """Random wander using relative moves (1/4096 block units)."""
        if dt <= 0:
            return
        speed = max(0.0, float(self.config.mob_wander_speed))
        if speed <= 0:
            return
        scale = 4096
        for ent in player_state.get("_world_entities") or []:
            if ent.get("kind") != "mob":
                continue
            phase = float(ent.get("ai_phase", 0.0))
            phase += random.uniform(-1.6, 1.6) * dt
            ent["ai_phase"] = phase
            dx = math.cos(phase) * speed * dt
            dz = math.sin(phase) * speed * dt
            ox = float(ent["x"])
            oy = float(ent["y"])
            oz = float(ent["z"])
            ent["x"] = ox + dx
            ent["y"] = oy
            ent["z"] = oz + dz
            oxi = int(round(ox * scale))
            oyi = int(round(oy * scale))
            ozi = int(round(oz * scale))
            nxi = int(round(ent["x"] * scale))
            nyi = int(round(ent["y"] * scale))
            nzi = int(round(ent["z"] * scale))
            dxi = nxi - oxi
            dyi = nyi - oyi
            dzi = nzi - ozi
            if dxi == 0 and dyi == 0 and dzi == 0:
                continue
            if abs(dxi) > 32767 or abs(dyi) > 32767 or abs(dzi) > 32767:
                continue
            pkt = (
                PacketCodec.write_varint(int(ent["eid"]))
                + struct.pack(">hhh", dxi, dyi, dzi)
                + PacketCodec.write_bool(True)
            )
            codec.send_packet(PLAY_CB_REL_ENTITY_MOVE, pkt)

    def _advance_world_clock(self) -> None:
        """Single global day/night clock (wall monotonic) — avoids double-speed with multiple play threads."""
        if not self.config.natural_day_cycle:
            return
        with self._world_clock_lock:
            now = time.monotonic()
            last = self._world_clock_last_mono
            if last is None:
                self._world_clock_last_mono = now
                return
            elapsed = min(2.0, now - last)
            self._world_clock_last_mono = now
            ticks = int(elapsed * 20)
            if ticks < 1:
                return
            self._level_world_age += ticks
            self._level_day_time = (self._level_day_time + ticks) % 24000

    def _maybe_push_daylight(self, codec: PacketCodec) -> None:
        if not self.config.natural_day_cycle:
            return
        if self._last_broadcast_day_time == self._level_day_time:
            return
        self._last_broadcast_day_time = self._level_day_time
        self._send_update_time(codec, world_age=self._level_world_age, day_time=self._level_day_time)

    def _despawn_distant_mobs(self, codec: PacketCodec, player_state: dict, horiz: float = 128.0) -> None:
        """Wiki JE: natural mobs beyond player horizontal range — instant despawn for simplicity."""
        px = float(player_state["x"])
        pz = float(player_state["z"])
        r2 = horiz * horiz
        kept: list[dict] = []
        kill: list[int] = []
        for ent in player_state.get("_world_entities") or []:
            if ent.get("kind") != "mob":
                kept.append(ent)
                continue
            dx = float(ent["x"]) - px
            dz = float(ent["z"]) - pz
            if dx * dx + dz * dz > r2:
                kill.append(int(ent["eid"]))
            else:
                kept.append(ent)
        if kill:
            buf = bytearray()
            buf.extend(PacketCodec.write_varint(len(kill)))
            for kid in kill:
                buf.extend(PacketCodec.write_varint(kid))
            codec.send_packet(PLAY_CB_ENTITY_DESTROY, bytes(buf))
        player_state["_world_entities"] = kept

    def _natural_mob_spawn_tick(self, codec: PacketCodec, player_state: dict, dt: float) -> None:
        """Biome + rough light checks (``mob_spawn``) — not full mob caps / pack spawning."""
        if not self.config.natural_mob_spawning or dt <= 0:
            return
        from .mob_spawn import count_spawn_cat, find_creature_spawn, find_monster_spawn

        self._despawn_distant_mobs(codec, player_state)
        rng = player_state["_mob_rng"]
        cfg = self.config
        player_state["_spawn_accum_creature"] = float(player_state.get("_spawn_accum_creature", 0.0)) + dt
        player_state["_spawn_accum_monster"] = float(player_state.get("_spawn_accum_monster", 0.0)) + dt
        day = self._level_day_time
        px, pz = float(player_state["x"]), float(player_state["z"])

        if player_state["_spawn_accum_creature"] >= cfg.mob_spawn_creature_interval_sec:
            player_state["_spawn_accum_creature"] -= cfg.mob_spawn_creature_interval_sec
            ents = player_state.get("_world_entities") or []
            if count_spawn_cat(ents, "creature") < cfg.mob_cap_creature:
                with self._world_lock:
                    hit = find_creature_spawn(
                        self._world,
                        self._world._terrain,
                        px,
                        pz,
                        day,
                        rng,
                    )
                if hit:
                    x, y, z, name = hit
                    self._spawn_tracked_mob(codec, player_state, x, y, z, name, spawn_cat="creature")

        if cfg.difficulty != "peaceful" and player_state["_spawn_accum_monster"] >= cfg.mob_spawn_monster_interval_sec:
            player_state["_spawn_accum_monster"] -= cfg.mob_spawn_monster_interval_sec
            ents = player_state.get("_world_entities") or []
            if count_spawn_cat(ents, "monster") < cfg.mob_cap_monster:
                with self._world_lock:
                    hit = find_monster_spawn(
                        self._world,
                        self._world._terrain,
                        px,
                        pz,
                        day,
                        rng,
                    )
                if hit:
                    x, y, z, name = hit
                    self._spawn_tracked_mob(codec, player_state, x, y, z, name, spawn_cat="monster")

    def _world_sim_tick(self, codec: PacketCodec, player_state: dict, dt: float) -> None:
        """World clock, natural spawning, mob AI, hunger / exhaustion."""
        if dt <= 0:
            return
        if self._sched_placeholder_chunk_pipeline_active():
            if not self._chunk_column_ready_for_serverbound_move(
                player_state, float(player_state["x"]), float(player_state["z"])
            ):
                self._maybe_send_chunk_gate_position_resync(player_state)
        self._advance_world_clock()
        self._maybe_tick_falling_blocks(codec, player_state, dt)
        self._maybe_push_daylight(codec)
        self._natural_mob_spawn_tick(codec, player_state, dt)
        self._tick_physics_entities(codec, player_state, dt)
        self._tick_mob_entities(codec, player_state, dt)
        self._pickup_nearby_item_entities(codec, player_state)
        if not self.config.survival_mechanics:
            return
        gm = player_state.get("gamemode")
        if gm not in ("survival", "adventure"):
            return

        prev_food = int(player_state.get("food", 20))
        prev_sat = float(player_state.get("saturation", 5.0))

        ex = float(player_state.get("exhaustion", 0.0))
        ex += float(self.config.exhaustion_passive_per_sec) * dt
        if player_state.get("sprinting_input"):
            ex += float(self.config.exhaustion_sprint_per_sec) * dt

        food = int(player_state.get("food", 20))
        sat = float(player_state.get("saturation", 5.0))

        while ex >= 4.0:
            ex -= 4.0
            if sat > 1e-6:
                sat = max(0.0, sat - 1.0)
            elif food > 0:
                food -= 1
            else:
                break

        player_state["exhaustion"] = ex
        player_state["food"] = food
        player_state["saturation"] = min(sat, float(food))

        if prev_food != int(player_state["food"]) or abs(prev_sat - float(player_state["saturation"])) > 1e-6:
            self._send_health_and_experience(codec, player_state)

        food_i = int(player_state.get("food", 20))
        if food_i <= 0:
            acc = float(player_state.get("_starvation_accum", 0.0)) + dt
            if acc >= 4.0:
                acc -= 4.0
                self._damage_player(codec, player_state, 1.0, float(player_state.get("yaw", 0.0)))
            player_state["_starvation_accum"] = acc
        else:
            player_state["_starvation_accum"] = 0.0

    def _handle_serverbound_abilities(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        """Serverbound abilities (e.g. creative flight toggle). Ack with clientbound abilities like vanilla."""
        if len(payload) < 1:
            return
        raw = int(struct.unpack_from(">b", payload, 0)[0])
        if player_state.get("gamemode") == "creative":
            flags = raw | ABILITY_FLAGS_CREATIVE_DEFAULT
        else:
            flags = raw & 0xFF
        flags = max(-128, min(127, flags))
        player_state["ability_flags"] = flags
        self._send_player_abilities(codec, player_state)

    def _handle_serverbound_player_input(self, payload: bytes, player_state: dict) -> None:
        """Bitflags: forward, back, left, right, jump, shift, sprint — matches minecraft-data order."""
        if len(payload) < 1:
            return
        bits = payload[0]
        player_state["input_bits"] = bits
        player_state["sneaking"] = bool(bits & _INPUT_SHIFT)
        player_state["sprinting_input"] = bool(bits & _INPUT_SPRINT)

    def _send_spawn_position(self, codec: PacketCodec, x: int, y: int, z: int) -> None:
        body = self._encode_position(x, y, z) + struct.pack(">f", 0.0)
        codec.send_packet(PLAY_CB_SPAWN_POSITION, body)

    def _send_update_view_position(self, codec: PacketCodec, chunk_x: int, chunk_z: int) -> None:
        codec.send_packet(
            PLAY_CB_UPDATE_VIEW_POSITION,
            codec.write_varint(chunk_x) + codec.write_varint(chunk_z),
        )

    def _send_update_view_distance(self, codec: PacketCodec, view_distance: int) -> None:
        codec.send_packet(PLAY_CB_UPDATE_VIEW_DISTANCE, codec.write_varint(view_distance))

    def _sched_drop_pending_for_player(self, player_state: dict) -> None:
        """Forget in-flight scheduler chunk batches for a disconnecting session."""
        pend = getattr(self, "_sched_pending_batches", None)
        if not pend:
            return
        drop = [bid for bid, (_, ps, _) in pend.items() if ps is player_state]
        for bid in drop:
            pend.pop(bid, None)

    def _ensure_scheduler_chunk_out_drainer(self) -> None:
        if getattr(self, "_sched_chunk_drainer_started", False):
            return
        cl = getattr(self, "_four_cluster", None)
        if cl is None or getattr(cl, "_sched_out_q", None) is None:
            return
        self._sched_chunk_drainer_started = True
        t = threading.Thread(
            target=self._scheduler_chunk_out_drainer_loop,
            name="sliteserver-sched-chunk-out",
            daemon=True,
        )
        t.start()
        self._sched_chunk_drainer_thread = t

    def _scheduler_chunk_out_drainer_loop(self) -> None:
        """Apply MAP_CHUNK batches produced by the scheduler process (placeholder then real)."""
        slog = logging.getLogger("sliteserver.sched_out")
        while not self._stop_event.is_set():
            cl = getattr(self, "_four_cluster", None)
            oq = getattr(cl, "_sched_out_q", None) if cl is not None else None
            if oq is None:
                time.sleep(0.2)
                continue
            try:
                msg = oq.get(timeout=0.25)
            except (queue.Empty, EOFError, OSError):
                continue
            if not isinstance(msg, tuple) or not msg:
                continue
            kind = msg[0]
            if kind == "ph" and len(msg) >= 6:
                _, batch_id, cx, cz, raw, ws = msg
                row = self._sched_pending_batches.get(int(batch_id))
                if row is None:
                    continue
                codec, ps, _n = row
                lock = ps.get("_session_lock")
                try:
                    wire = self._compose_map_chunk_wire(codec, int(cx), int(cz), bytes(raw), list(ws))
                    if lock is not None:
                        with lock:
                            codec.send_packet(PLAY_CB_MAP_CHUNK, wire)
                    else:
                        codec.send_packet(PLAY_CB_MAP_CHUNK, wire)
                except OSError as exc:
                    slog.debug("ph MAP_CHUNK send failed: %s", exc)
            elif kind == "ph_batch_done" and len(msg) >= 3:
                _, batch_id, n = msg
                row = self._sched_pending_batches.get(int(batch_id))
                if row is None:
                    continue
                codec, ps, _n2 = row
                lock = ps.get("_session_lock")
                try:
                    if lock is not None:
                        with lock:
                            codec.send_packet(PLAY_CB_CHUNK_BATCH_FINISHED, codec.write_varint(int(n)))
                            codec.send_packet(PLAY_CB_CHUNK_BATCH_START, b"")
                    else:
                        codec.send_packet(PLAY_CB_CHUNK_BATCH_FINISHED, codec.write_varint(int(n)))
                        codec.send_packet(PLAY_CB_CHUNK_BATCH_START, b"")
                except OSError as exc:
                    slog.debug("ph batch end send failed: %s", exc)
            elif kind == "real" and len(msg) >= 6:
                _, batch_id, cx, cz, raw, ws = msg
                row = self._sched_pending_batches.get(int(batch_id))
                if row is None:
                    continue
                codec, ps, _n = row
                lock = ps.get("_session_lock")
                try:
                    with self._world_lock:
                        if not self._world.overrides_affect_chunk(int(cx), int(cz)):
                            self._cache_pristine_column(
                                int(cx), int(cz), bytes(raw), tuple(int(x) for x in ws), write_disk=True
                            )
                    wire = self._compose_map_chunk_wire(codec, int(cx), int(cz), bytes(raw), list(ws))
                    if lock is not None:
                        with lock:
                            codec.send_packet(PLAY_CB_MAP_CHUNK, wire)
                            ps.setdefault("_chunks_real_ready", set()).add((int(cx), int(cz)))
                    else:
                        codec.send_packet(PLAY_CB_MAP_CHUNK, wire)
                        ps.setdefault("_chunks_real_ready", set()).add((int(cx), int(cz)))
                except OSError as exc:
                    slog.debug("real MAP_CHUNK send failed: %s", exc)
            elif kind == "real_batch_done" and len(msg) >= 3:
                _, batch_id, n = msg
                bid = int(batch_id)
                row = self._sched_pending_batches.pop(bid, None)
                if row is None:
                    continue
                codec, ps, _n2 = row
                lock = ps.get("_session_lock")
                try:
                    if lock is not None:
                        with lock:
                            codec.send_packet(PLAY_CB_CHUNK_BATCH_FINISHED, codec.write_varint(int(n)))
                    else:
                        codec.send_packet(PLAY_CB_CHUNK_BATCH_FINISHED, codec.write_varint(int(n)))
                except OSError as exc:
                    slog.debug("real batch end send failed: %s", exc)

    def _compose_map_chunk_wire(
        self, codec: PacketCodec, chunk_x: int, chunk_z: int, chunk_data: bytes, world_surface: list[int]
    ) -> bytes:
        """Single MAP_CHUNK payload (chunk X/Z + heightmaps + chunkData + empty block entities + light tail)."""
        body = bytearray()
        body += struct.pack(">ii", chunk_x, chunk_z)
        body += self._encode_heightmaps_nbt(world_surface)
        body += codec.write_varint(len(chunk_data))
        body += chunk_data
        body += codec.write_varint(0)
        body += self._map_chunk_light_tail_payload()
        return bytes(body)

    def _send_update_time(self, codec: PacketCodec, world_age: int, day_time: int) -> None:
        body = struct.pack(">q", world_age) + struct.pack(">q", day_time) + codec.write_bool(True)
        codec.send_packet(PLAY_CB_UPDATE_TIME, body)

    def _send_minimal_chunk(self, codec: PacketCodec, chunk_x: int, chunk_z: int) -> None:
        # Hold ``_world_lock`` until MAP_CHUNK is queued so no ``_commit_world_block_change`` can
        # run between building chunkData and sending it (otherwise Block Change can precede MAP_CHUNK
        # on the wire but the client applies MAP_CHUNK last and restores broken blocks).
        with self._world_lock:
            chunk_data, world_surface = self._build_chunk_data_unlocked(chunk_x, chunk_z)
            if self.config.validate_chunk_encoding:
                self._validate_chunk_data(chunk_data, chunk_x, chunk_z)
            wire = self._compose_map_chunk_wire(codec, chunk_x, chunk_z, chunk_data, world_surface)
            codec.send_packet(PLAY_CB_MAP_CHUNK, wire)

    def _sync_chunks_if_chunk_column_changed(self, codec: PacketCodec, player_state: dict) -> None:
        """Only load/unload chunks when the player crosses a chunk X/Z boundary (not every move packet)."""
        if not self._enable_chunk_packet:
            return
        with player_state["_session_lock"]:
            cx = int(math.floor(player_state["x"])) // 16
            cz = int(math.floor(player_state["z"])) // 16
            if cx != player_state["last_chunk_x"] or cz != player_state["last_chunk_z"]:
                self._sync_player_chunks(codec, player_state)

    def _sync_player_chunks(self, codec: PacketCodec, player_state: dict) -> None:
        if not self._enable_chunk_packet:
            return
        with player_state["_chunk_sync_lock"]:
            cx = int(math.floor(player_state["x"])) // 16
            cz = int(math.floor(player_state["z"])) // 16
            vd = int(player_state["view_distance"])
            desired = {(cx + dx, cz + dz) for dx in range(-vd, vd + 1) for dz in range(-vd, vd + 1)}
            loaded: set = player_state["loaded_chunks"]

            if cx != player_state["last_chunk_x"] or cz != player_state["last_chunk_z"]:
                self._send_update_view_position(codec, cx, cz)
                player_state["last_chunk_x"] = cx
                player_state["last_chunk_z"] = cz

            to_load = sorted(
                desired - loaded,
                key=lambda k: abs(k[0] - cx) + abs(k[1] - cz),
            )
            cl = getattr(self, "_four_cluster", None)
            use_sched = (
                cl is not None
                and getattr(cl, "_sched_cmd_q", None) is not None
                and bool(self.config.four_process_mode)
                and bool(getattr(self.config, "scheduler_main_process", False))
                and bool(getattr(self.config, "scheduler_chunk_placeholder_pipeline", False))
                and bool(to_load)
            )
            if use_sched:
                batch_id = next(self._sched_batch_seq)
                self._sched_pending_batches[int(batch_id)] = (codec, player_state, len(to_load))
                codec.send_packet(PLAY_CB_CHUNK_BATCH_START, b"")
                cl.submit_chunk_sync_batch(int(batch_id), list(to_load))
                loaded.update(to_load)
            elif to_load:
                codec.send_packet(PLAY_CB_CHUNK_BATCH_START, b"")
                for key in to_load:
                    self._send_minimal_chunk(codec, key[0], key[1])
                    loaded.add(key)
                codec.send_packet(
                    PLAY_CB_CHUNK_BATCH_FINISHED,
                    codec.write_varint(len(to_load)),
                )
                player_state.setdefault("_chunks_real_ready", set()).update(to_load)
            for key in loaded - desired:
                self._send_unload_chunk(codec, key[0], key[1])
                loaded.discard(key)
                rdy = player_state.get("_chunks_real_ready")
                if isinstance(rdy, set):
                    rdy.discard(key)

    def _send_unload_chunk(self, codec: PacketCodec, chunk_x: int, chunk_z: int) -> None:
        body = struct.pack(">i", chunk_z) + struct.pack(">i", chunk_x)
        codec.send_packet(PLAY_CB_UNLOAD_CHUNK, body)

    def _send_acknowledge_digging(self, codec: PacketCodec, sequence_id: int) -> None:
        codec.send_packet(PLAY_CB_ACKNOWLEDGE_PLAYER_DIGGING, PacketCodec.write_varint(sequence_id))

    def _flush_chunk_columns_after_edit(self, wd: Path, chunk_keys: set[tuple[int, int]]) -> None:
        """Drop RAM chunk caches after edits; mark columns dirty. All disk writes run on shutdown only."""
        del wd  # Kept for call-site compatibility; persistence is deferred.
        for cx, cz in chunk_keys:
            key = (cx, cz)
            self._chunk_column_cache.pop(key, None)
            self._spawn_chunk_persistent.pop(key, None)
            self._dirty_chunk_columns.add(key)

    def _record_container_state_sent(self, player_state: dict, sent_state_id: int) -> None:
        """Client echoes this ``stateId`` on the next ``Click Container`` (must match last outbound packet)."""
        player_state["inv_last_sent_container_state_id"] = int(sent_state_id)

    def _send_block_change(self, codec: PacketCodec, x: int, y: int, z: int, block_state_id: int) -> None:
        body = self._encode_position(x, y, z) + PacketCodec.write_varint(block_state_id)
        codec.send_packet(PLAY_CB_BLOCK_CHANGE, body)

    def _send_block_change_all_players(self, x: int, y: int, z: int, block_state_id: int) -> None:
        """Send block update to every play-mode connection (plugin / console setblock)."""
        log_bc = logging.getLogger("sliteserver.block")
        with self._active_play_lock:
            states = list(self._active_play_states)
        for ps in states:
            codec = ps.get("_codec")
            if codec is None:
                continue
            lock = ps.get("_session_lock")
            try:
                if lock is not None:
                    with lock:
                        self._send_block_change(codec, x, y, z, block_state_id)
                else:
                    self._send_block_change(codec, x, y, z, block_state_id)
            except Exception:
                log_bc.exception("block change broadcast failed for a session")

    def _broadcast_update_time_all_players(self) -> None:
        with self._active_play_lock:
            states = list(self._active_play_states)
        for ps in states:
            codec = ps.get("_codec")
            if codec is None:
                continue
            lock = ps.get("_session_lock")
            try:
                if lock is not None:
                    with lock:
                        self._send_update_time(
                            codec,
                            world_age=self._level_world_age,
                            day_time=self._level_day_time,
                        )
                else:
                    self._send_update_time(
                        codec,
                        world_age=self._level_world_age,
                        day_time=self._level_day_time,
                    )
            except Exception:
                logging.getLogger("sliteserver").exception("broadcast_update_time failed for a session")

    def get_day_time_ticks(self) -> int:
        """Level day time 0–23999 (plugin API)."""
        return int(self._level_day_time)

    def set_day_time_ticks(self, ticks: int) -> None:
        """Set day time and notify all online players."""
        self._level_day_time = int(ticks) % 24000
        self._last_broadcast_day_time = self._level_day_time
        self._broadcast_update_time_all_players()

    def get_world_age_ticks(self) -> int:
        return int(self._level_world_age)

    def resolve_block_state_id(self, block: str | int) -> int | None:
        """Resolve palette id from numeric id or registry name (``stone``, ``minecraft:stone``)."""
        if isinstance(block, int):
            return block
        return _block_default_state_lookup(str(block))

    def resolve_item_network_id(self, item: str | int) -> int | None:
        """Resolve item stack network id from id or registry name."""
        if isinstance(item, int):
            return item
        name = str(item).strip().lower().replace("minecraft:", "")
        table = commands._items_name_to_id()
        return table.get(name) or table.get("minecraft:" + name)

    def apply_block_change(
        self,
        x: int,
        y: int,
        z: int,
        new_state: int,
        *,
        reason: str = "plugin",
    ) -> None:
        """Change block state, persistence, redstone/fluid hooks, and notify **all** online players."""
        self._commit_world_block_change(
            None,
            x,
            y,
            z,
            new_state,
            reason,
            player_state=None,
            broadcast_all=True,
        )

    def _commit_world_block_change(
        self,
        codec: PacketCodec | None,
        x: int,
        y: int,
        z: int,
        new_state: int,
        reason: str,
        *,
        player_state: dict | None = None,
        broadcast_all: bool = False,
        skip_gravity: bool = False,
    ) -> None:
        if not broadcast_all and codec is None:
            raise ValueError("codec is required unless broadcast_all=True")
        drop_prev: int | None = None
        with self._world_lock:
            prev = self._world.block_state_at(x, y, z)
            self._world.set_block_state(x, y, z, new_state)
            if broadcast_all:
                self._send_block_change_all_players(x, y, z, new_state)
            else:
                assert codec is not None
                self._send_block_change(codec, x, y, z, new_state)
            if self.config.log_block_updates and (prev != new_state or reason != "dig"):
                logging.getLogger("sliteserver.block").info(
                    "%s (%d,%d,%d) state %d -> %d",
                    reason,
                    x,
                    y,
                    z,
                    prev,
                    new_state,
                )
            rs_chunks = self._after_block_change(
                codec, x, y, z, broadcast_all=broadcast_all, player_state=player_state
            )
            wd = self.world_directory()
            affected: set[tuple[int, int]] = {(x // 16, z // 16)} | set(rs_chunks)
            affected |= self._fluid_side_effects(
                codec, x, y, z, prev, new_state, broadcast_all=broadcast_all
            )
            self._flush_chunk_columns_after_edit(wd, affected)
            if reason == "dig" and prev != AIR_STATE and new_state == AIR_STATE:
                drop_prev = prev
            if prev != AIR_STATE and new_state == AIR_STATE and not skip_gravity:
                self._enqueue_falling_column_after_air_unlocked(
                    codec, x, z, broadcast_all=broadcast_all, player_state=player_state
                )
        if (
            player_state is not None
            and drop_prev is not None
            and self.config.block_item_drops
        ):
            drop_codec = player_state.get("_codec") if broadcast_all else codec
            if drop_codec is not None:
                self._spawn_block_drop_items(drop_codec, player_state, x, y, z, drop_prev)

    def _broadcast_play_packet(self, packet_id: int, body: bytes) -> None:
        """Send a play-phase packet to every connected play client (best-effort)."""
        log_bc = logging.getLogger("sliteserver.block")
        with self._active_play_lock:
            states = list(self._active_play_states)
        for ps in states:
            c = ps.get("_codec")
            if c is None:
                continue
            lock = ps.get("_session_lock")
            try:
                if lock is not None:
                    with lock:
                        c.send_packet(packet_id, body)
                else:
                    c.send_packet(packet_id, body)
            except Exception:
                log_bc.exception("broadcast play packet failed for a session")

    def _send_play_packet_targeted(
        self,
        codec: PacketCodec | None,
        broadcast_all: bool,
        player_state: dict | None,
        packet_id: int,
        body: bytes,
    ) -> None:
        if broadcast_all:
            self._broadcast_play_packet(packet_id, body)
            return
        if codec is None:
            return
        lock = player_state.get("_session_lock") if player_state else None
        try:
            if lock is not None:
                with lock:
                    codec.send_packet(packet_id, body)
            else:
                codec.send_packet(packet_id, body)
        except OSError:
            pass

    @staticmethod
    def _encode_falling_block_metadata(spawn_bx: int, spawn_by: int, spawn_bz: int) -> bytes:
        """Entity metadata index 8: spawn block position (protocol type ``block_pos`` = 10)."""
        buf = bytearray()
        buf.append(8)
        buf.extend(PacketCodec.write_varint(10))
        buf.extend(SLiteServer._encode_position(spawn_bx, spawn_by, spawn_bz))
        buf.append(255)
        return bytes(buf)

    def _spawn_falling_block_entity_unlocked(
        self,
        bx: int,
        by: int,
        bz: int,
        block_state_id: int,
        codec: PacketCodec | None,
        broadcast_all: bool,
        player_state: dict | None,
    ) -> None:
        """Spawn ``minecraft:falling_block`` at block column (bx,bz); caller holds ``_world_lock``."""
        entries = entity_type_registry_entries()
        if not entries or "minecraft:falling_block" not in entries:
            return
        tid = entries.index("minecraft:falling_block")
        eid = next(self._next_falling_entity_id)
        ex = float(bx) + 0.5
        ey = float(by) + 0.5
        ez = float(bz) + 0.5
        body = bytearray()
        body += PacketCodec.write_varint(eid)
        body += PacketCodec.write_uuid(uuid.uuid4())
        body += PacketCodec.write_varint(tid)
        body += struct.pack(">ddd", ex, ey, ez)
        body += struct.pack(">bbb", 0, 0, 0)
        body += PacketCodec.write_varint(int(block_state_id))
        body += struct.pack(">hhh", 0, 0, 0)
        spawn_pkt = bytes(body)
        meta = self._encode_falling_block_metadata(bx, by, bz)
        meta_pkt = PacketCodec.write_varint(eid) + meta
        self._send_play_packet_targeted(
            codec, broadcast_all, player_state, PLAY_CB_SPAWN_ENTITY, spawn_pkt
        )
        self._send_play_packet_targeted(
            codec, broadcast_all, player_state, PLAY_CB_ENTITY_METADATA, meta_pkt
        )
        self._falling_block_entities.append(
            {
                "eid": eid,
                "x": ex,
                "y": ey,
                "z": ez,
                "vy": 0.0,
                "block_state": int(block_state_id),
                "broadcast_all": broadcast_all,
                "codec": codec,
                "player_state": player_state,
            }
        )

    def _enqueue_falling_column_after_air_unlocked(
        self,
        codec: PacketCodec | None,
        col_x: int,
        col_z: int,
        *,
        broadcast_all: bool,
        player_state: dict | None,
    ) -> None:
        """Turn lowest unsupported gravity blocks in this column into ``falling_block`` entities."""
        wd = self.world_directory()
        while True:
            hit = lowest_unsupported_gravity(
                self._world, col_x, col_z, self._world_min_y, self._world.max_y
            )
            if hit is None:
                break
            bx, by, bz, sid = hit
            prev = sid
            self._world.set_block_state(bx, by, bz, AIR_STATE)
            if broadcast_all:
                self._send_block_change_all_players(bx, by, bz, AIR_STATE)
            else:
                assert codec is not None
                self._send_block_change(codec, bx, by, bz, AIR_STATE)
            touched: set[tuple[int, int]] = {(bx // 16, bz // 16)}
            rs_chunks = self._after_block_change(
                codec, bx, by, bz, broadcast_all=broadcast_all, player_state=player_state
            )
            touched.update(rs_chunks)
            touched |= self._fluid_side_effects(
                codec, bx, by, bz, prev, AIR_STATE, broadcast_all=broadcast_all
            )
            self._flush_chunk_columns_after_edit(wd, touched)
            self._spawn_falling_block_entity_unlocked(
                bx, by, bz, sid, codec, broadcast_all, player_state
            )

    def _codec_for_falling_drops(self, ent: dict) -> tuple[PacketCodec | None, dict | None]:
        ps = ent.get("player_state")
        if isinstance(ps, dict) and ps.get("_codec") is not None:
            return ps.get("_codec"), ps
        with self._active_play_lock:
            for s in self._active_play_states:
                c = s.get("_codec")
                if c is not None:
                    return c, s
        return None, None

    def _resolve_falling_block_place_y(self, cx: int, cz: int, by_cell: int) -> int | None:
        """Air cell above collision row with solid below; tolerates float error and thin gaps."""
        preferred = by_cell + 1
        scan_order = (
            preferred,
            preferred + 1,
            preferred - 1,
            preferred + 2,
            preferred - 2,
        )
        for y in scan_order:
            if y < self._world_min_y or y > self._world.max_y:
                continue
            if self._world.block_state_at(cx, y, cz) != AIR_STATE:
                continue
            below = self._world.block_state_at(cx, y - 1, cz)
            if y == self._world_min_y:
                if below != AIR_STATE:
                    return y
                continue
            if below != AIR_STATE:
                return y
        y0 = max(self._world_min_y + 1, min(preferred, self._world.max_y))
        for y in range(y0, min(self._world.max_y, y0 + 8) + 1):
            if self._world.block_state_at(cx, y, cz) != AIR_STATE:
                continue
            if self._world.block_state_at(cx, y - 1, cz) != AIR_STATE:
                return y
        for y in range(y0 - 1, max(self._world_min_y + 1, y0 - 8) - 1, -1):
            if y < self._world_min_y or y > self._world.max_y:
                continue
            if self._world.block_state_at(cx, y, cz) != AIR_STATE:
                continue
            if y <= self._world_min_y:
                continue
            if self._world.block_state_at(cx, y - 1, cz) != AIR_STATE:
                return y
        return None

    def _land_falling_block_ent(self, ent: dict, cx: int, by_cell: int, cz: int, wd: Path) -> None:
        """Destroy entity packet, place block or drop items, then settle column again."""
        eid = int(ent["eid"])
        sid = int(ent["block_state"])
        bc = bool(ent.get("broadcast_all"))
        codec = ent.get("codec")
        ps = ent.get("player_state")
        dbuf = PacketCodec.write_varint(1) + PacketCodec.write_varint(eid)
        self._send_play_packet_targeted(codec, bc, ps, PLAY_CB_ENTITY_DESTROY, dbuf)
        place_y = self._resolve_falling_block_place_y(cx, cz, by_cell)
        if place_y is not None:
            self._world.set_block_state(cx, place_y, cz, sid)
            if bc:
                self._send_block_change_all_players(cx, place_y, cz, sid)
            else:
                if codec is not None:
                    self._send_block_change(codec, cx, place_y, cz, sid)
            touched: set[tuple[int, int]] = {(cx // 16, cz // 16)}
            rs_chunks = self._after_block_change(codec, cx, place_y, cz, broadcast_all=bc, player_state=ps)
            touched.update(rs_chunks)
            touched |= self._fluid_side_effects(
                codec, cx, place_y, cz, AIR_STATE, sid, broadcast_all=bc
            )
            self._flush_chunk_columns_after_edit(wd, touched)
        elif self.config.block_item_drops:
            dcodec, dps = self._codec_for_falling_drops(ent)
            if dcodec is not None and dps is not None:
                dy = max(self._world_min_y, min(self._world.max_y, by_cell + 1))
                self._spawn_block_drop_items(dcodec, dps, cx, dy, cz, sid)
        self._enqueue_falling_column_after_air_unlocked(
            codec, cx, cz, broadcast_all=bc, player_state=ps
        )

    def _tick_falling_blocks(self, dt: float) -> None:
        """Integrate vertical motion for global falling_block entities (caller not holding ``_world_lock``)."""
        if dt <= 0:
            return
        g = 32.0
        scale = 4096
        max_sub = 0.04
        wd = self.world_directory()
        with self._world_lock:
            if not self._falling_block_entities:
                return
            pending = self._falling_block_entities
            self._falling_block_entities = []
            for ent in pending:
                t_rem = float(dt)
                landed = False
                void_drop = False
                oy0 = float(ent["y"])
                while t_rem > 1e-9:
                    sub = min(t_rem, max_sub)
                    t_rem -= sub
                    vy = float(ent["vy"]) - g * sub
                    ent["vy"] = vy
                    ny = float(ent["y"]) + vy * sub
                    nx_f = float(ent["x"])
                    nz_f = float(ent["z"])
                    cx = int(math.floor(nx_f))
                    cz = int(math.floor(nz_f))
                    if ny < float(self._world_min_y) - 8.0:
                        eid = int(ent["eid"])
                        dbuf = PacketCodec.write_varint(1) + PacketCodec.write_varint(eid)
                        self._send_play_packet_targeted(
                            ent.get("codec"),
                            bool(ent.get("broadcast_all")),
                            ent.get("player_state"),
                            PLAY_CB_ENTITY_DESTROY,
                            dbuf,
                        )
                        if self.config.block_item_drops:
                            dcodec, dps = self._codec_for_falling_drops(ent)
                            if dcodec is not None and dps is not None:
                                self._spawn_block_drop_items(
                                    dcodec,
                                    dps,
                                    cx,
                                    max(self._world_min_y, int(ent["y"])),
                                    cz,
                                    int(ent["block_state"]),
                                )
                        self._enqueue_falling_column_after_air_unlocked(
                            ent.get("codec"),
                            cx,
                            cz,
                            broadcast_all=bool(ent.get("broadcast_all")),
                            player_state=ent.get("player_state"),
                        )
                        void_drop = True
                        break
                    by_cell = int(math.floor(ny - 0.5))
                    rest_ey: float | None = None
                    if self._world_min_y <= by_cell <= self._world.max_y:
                        st = self._world.block_state_at(cx, by_cell, cz)
                        if st != AIR_STATE:
                            rest_ey = float(by_cell) + 1.5
                    if rest_ey is not None and ny <= rest_ey + 1e-3:
                        self._land_falling_block_ent(ent, cx, by_cell, cz, wd)
                        landed = True
                        break
                    ent["y"] = ny
                if void_drop or landed:
                    continue
                oy = oy0
                ent_y = float(ent["y"])
                oyi = int(round(oy * scale))
                nyi = int(round(ent_y * scale))
                dyi = nyi - oyi
                if dyi != 0 and abs(dyi) <= 32767:
                    pkt = (
                        PacketCodec.write_varint(int(ent["eid"]))
                        + struct.pack(">hhh", 0, dyi, 0)
                        + PacketCodec.write_bool(True)
                    )
                    self._send_play_packet_targeted(
                        ent.get("codec"),
                        bool(ent.get("broadcast_all")),
                        ent.get("player_state"),
                        PLAY_CB_REL_ENTITY_MOVE,
                        pkt,
                    )
                self._falling_block_entities.append(ent)

    def _maybe_tick_falling_blocks(self, codec: PacketCodec, player_state: dict, dt: float) -> None:
        """Run falling_block physics once per tick (lexicographically first online player only)."""
        if dt <= 0:
            return
        with self._active_play_lock:
            names = sorted(str(s.get("player_name") or "") for s in self._active_play_states)
        mine = str(player_state.get("player_name") or "")
        if not names or mine != names[0]:
            return
        self._tick_falling_blocks(dt)
        self._tick_primed_tnt_entities(dt)

    def _integrate_primed_tnt_motion_unlocked(self, ent: dict, dt: float) -> None:
        """Gravity + floor collision for primed TNT; updates ``x,y,z`` (caller holds ``_world_lock``)."""
        if dt <= 0:
            return
        g = 32.0
        scale = 4096
        max_sub = 0.04
        ox0 = float(ent["x"])
        oy0 = float(ent["y"])
        oz0 = float(ent["z"])
        t_rem = float(dt)
        while t_rem > 1e-9:
            sub = min(t_rem, max_sub)
            t_rem -= sub
            vx = float(ent.get("vx", 0.0))
            vy = float(ent.get("vy", 0.0)) - g * sub
            vz = float(ent.get("vz", 0.0))
            nx = float(ent["x"]) + vx * sub
            ny = float(ent["y"]) + vy * sub
            nz = float(ent["z"]) + vz * sub
            cx = int(math.floor(nx))
            cz = int(math.floor(nz))
            by_cell = int(math.floor(ny - 0.5))
            rest_ey: float | None = None
            if self._world_min_y <= by_cell <= self._world.max_y:
                st = self._world.block_state_at(cx, by_cell, cz)
                if st != AIR_STATE:
                    rest_ey = float(by_cell) + 1.5
            if rest_ey is not None and ny <= rest_ey + 1e-3:
                ny = rest_ey + 1e-3
                vy = 0.0
                vx *= 0.65
                vz *= 0.65
            if ny < float(self._world_min_y) - 8.0:
                ny = float(self._world_min_y) - 7.9
                vy = 0.0
            ent["x"], ent["y"], ent["z"] = nx, ny, nz
            ent["vx"], ent["vy"], ent["vz"] = vx, vy, vz

        if not ent.get("spawned"):
            return
        dxi = int(round((float(ent["x"]) - ox0) * scale))
        dyi = int(round((float(ent["y"]) - oy0) * scale))
        dzi = int(round((float(ent["z"]) - oz0) * scale))
        if dxi == 0 and dyi == 0 and dzi == 0:
            return
        if max(abs(dxi), abs(dyi), abs(dzi)) > 32767:
            return
        eid = int(ent["eid"])
        pkt = (
            PacketCodec.write_varint(eid)
            + struct.pack(">hhh", dxi, dyi, dzi)
            + PacketCodec.write_bool(True)
        )
        self._send_play_packet_targeted(
            ent.get("codec"),
            bool(ent.get("broadcast_all")),
            ent.get("player_state"),
            PLAY_CB_REL_ENTITY_MOVE,
            pkt,
        )

    def _tick_primed_tnt_entities(self, dt: float) -> None:
        """Fuse + motion for global ``minecraft:tnt``; explode at current entity position."""
        if dt <= 0:
            return
        to_explode: list[dict] = []
        with self._world_lock:
            if not self._primed_tnt_entities:
                return
            pending = self._primed_tnt_entities
            self._primed_tnt_entities = []
            for ent in pending:
                self._integrate_primed_tnt_motion_unlocked(ent, dt)
                ent["fuse"] = float(ent.get("fuse", 4.0)) - dt
                if ent["fuse"] > 0:
                    self._primed_tnt_entities.append(ent)
                else:
                    to_explode.append(ent)
        for ent in to_explode:
            if ent.get("spawned"):
                eid = int(ent["eid"])
                dbuf = PacketCodec.write_varint(1) + PacketCodec.write_varint(eid)
                self._send_play_packet_targeted(
                    ent.get("codec"),
                    bool(ent.get("broadcast_all")),
                    ent.get("player_state"),
                    PLAY_CB_ENTITY_DESTROY,
                    dbuf,
                )
            dps = ent.get("drop_player_state")
            self._explosion_at(
                (float(ent["x"]), float(ent["y"]), float(ent["z"])),
                4.0,
                drop_player_state=dps if isinstance(dps, dict) else None,
                drop_decay=0.0,
            )

    def _append_primed_tnt_entity(
        self,
        tx: int,
        ty: int,
        tz: int,
        *,
        codec: PacketCodec | None,
        broadcast_all: bool,
        player_state: dict | None,
        drop_player_state: dict | None,
    ) -> None:
        eid = next(self._next_primed_tnt_eid)
        ex = float(tx) + 0.5
        ey = float(ty) + 0.5
        ez = float(tz) + 0.5
        entries = entity_type_registry_entries()
        spawned = False
        if entries and "minecraft:tnt" in entries:
            tid = entries.index("minecraft:tnt")
            body = bytearray()
            body += PacketCodec.write_varint(eid)
            body += PacketCodec.write_uuid(uuid.uuid4())
            body += PacketCodec.write_varint(tid)
            body += struct.pack(">ddd", ex, ey, ez)
            body += struct.pack(">bbb", 0, 0, 0)
            body += PacketCodec.write_varint(0)
            body += struct.pack(">hhh", 0, 0, 0)
            self._send_play_packet_targeted(
                codec, broadcast_all, player_state, PLAY_CB_SPAWN_ENTITY, bytes(body)
            )
            meta = PacketCodec.write_varint(eid) + b"\xff"
            self._send_play_packet_targeted(
                codec, broadcast_all, player_state, PLAY_CB_ENTITY_METADATA, meta
            )
            spawned = True
        dps = drop_player_state if drop_player_state is not None else player_state
        rec = {
            "eid": eid,
            "spawned": spawned,
            "x": ex,
            "y": ey,
            "z": ez,
            "vx": (random.random() - 0.5) * 0.08,
            "vy": random.random() * 0.1 + 0.02,
            "vz": (random.random() - 0.5) * 0.08,
            "fuse": 4.0,
            "broadcast_all": broadcast_all,
            "codec": codec,
            "player_state": player_state,
            "drop_player_state": dps,
        }
        with self._world_lock:
            self._primed_tnt_entities.append(rec)

    def _prime_tnt_at_block(
        self,
        tx: int,
        ty: int,
        tz: int,
        *,
        codec: PacketCodec | None,
        broadcast_all: bool,
        player_state: dict | None,
        drop_player_state: dict | None,
        consume_flint_hotbar: bool = False,
    ) -> None:
        """Remove TNT block, spawn primed entity for all viewers, start fuse (global tick)."""
        with self._world_lock:
            if not is_tnt_block(self._world.block_state_at(tx, ty, tz)):
                return
        self._commit_world_block_change(
            codec,
            tx,
            ty,
            tz,
            AIR_STATE,
            "prime_tnt",
            player_state=player_state,
            broadcast_all=broadcast_all,
            skip_gravity=True,
        )
        self._append_primed_tnt_entity(
            tx,
            ty,
            tz,
            codec=codec,
            broadcast_all=broadcast_all,
            player_state=player_state,
            drop_player_state=drop_player_state,
        )
        if consume_flint_hotbar and player_state is not None and codec is not None:
            gm = player_state.get("gamemode")
            if gm in ("survival", "adventure"):
                sel = int(player_state["selected_hotbar"]) % 9
                hid = player_state["hotbar_item_id"][sel]
                if hid is not None:
                    cnt = int(player_state["hotbar_item_count"][sel])
                    if cnt <= 1:
                        player_state["hotbar_item_id"][sel] = None
                        player_state["hotbar_item_count"][sel] = 0
                    else:
                        player_state["hotbar_item_count"][sel] = cnt - 1
                    self._send_hotbar_set_slot(codec, player_state, sel)

    def _try_redstone_ignite_adjacent_tnt(
        self,
        codec: PacketCodec | None,
        broadcast_all: bool,
        player_state: dict | None,
        origin: tuple[int, int, int],
        wire_changed: frozenset[tuple[int, int, int]],
    ) -> None:
        ox, oy, oz = origin
        seeds: set[tuple[int, int, int]] = {(ox, oy, oz)} | set(wire_changed)
        scan: set[tuple[int, int, int]] = set()
        for p in seeds:
            scan.add(p)
            px, py, pz = p
            for n in all_neighbors(px, py, pz):
                scan.add(n)
        targets: list[tuple[int, int, int]] = []
        with self._world_lock:
            for tx, ty, tz in scan:
                if not is_tnt_block(self._world.block_state_at(tx, ty, tz)):
                    continue
                if redstone_can_ignite_tnt_at(self._world, tx, ty, tz):
                    targets.append((tx, ty, tz))
        dps = player_state if isinstance(player_state, dict) else None
        for tx, ty, tz in sorted(targets):
            self._prime_tnt_at_block(
                tx,
                ty,
                tz,
                codec=codec,
                broadcast_all=broadcast_all,
                player_state=player_state,
                drop_player_state=dps,
            )

    def _broadcast_explosion_particles(self, x: float, y: float, z: float) -> None:
        """Best-effort explosion particle burst to every play connection."""
        body = bytearray()
        body += PacketCodec.write_bool(False)  # longDistance
        body += PacketCodec.write_bool(True)  # alwaysShow
        body += struct.pack(">ddd", x, y, z)
        body += struct.pack(">fff", 1.5, 1.0, 1.5)
        body += struct.pack(">f", 0.25)
        body += struct.pack(">i", 32)
        body += PacketCodec.write_varint(22)  # Particle type: explosion
        pkt = bytes(body)
        with self._active_play_lock:
            states = list(self._active_play_states)
        for ps in states:
            c = ps.get("_codec")
            if c is None:
                continue
            lock = ps.get("_session_lock")
            try:
                if lock is not None:
                    with lock:
                        c.send_packet(PLAY_CB_WORLD_PARTICLES, pkt)
                else:
                    c.send_packet(PLAY_CB_WORLD_PARTICLES, pkt)
            except OSError:
                pass

    def _explosion_at(
        self,
        centre: tuple[float, float, float],
        blast_radius: float,
        *,
        drop_player_state: dict | None,
        drop_decay: float = 0.0,
    ) -> None:
        """Ray-sampled explosion, chain-prime TNT, drops, gravity settle, particles + player damage."""
        cx = int(math.floor(centre[0]))
        cy = int(math.floor(centre[1]))
        cz = int(math.floor(centre[2]))
        rng = random.Random((self._world.seed ^ cx * 715827883 ^ cz * 12207081 ^ cy) & 0xFFFFFFFF)
        columns: set[tuple[int, int]] = set()
        to_break: list[tuple[int, int, int, int]] = []
        wd = self.world_directory()
        power = max(1.0, float(blast_radius))
        with self._world_lock:
            hits = explosion_ray_destroyed_blocks(
                self._world,
                cx,
                cy,
                cz,
                power,
                rng,
                self._world_min_y,
                self._world.max_y,
            )
            seed_cells = {(bx, by, bz) for bx, by, bz, _ in hits}
            tnt_cells = reachable_tnt_from_blast_seeds(
                self._world, seed_cells, self._world_min_y, self._world.max_y
            )
            for tx, ty, tz in sorted(tnt_cells):
                self._prime_tnt_at_block(
                    tx,
                    ty,
                    tz,
                    codec=None,
                    broadcast_all=True,
                    player_state=None,
                    drop_player_state=drop_player_state,
                )
            for bx, by, bz, _sid in hits:
                if (bx, by, bz) in tnt_cells:
                    continue
                sid = self._world.block_state_at(bx, by, bz)
                if sid == AIR_STATE or is_explosion_proof(sid):
                    continue
                self._world.set_block_state(bx, by, bz, AIR_STATE)
                self._send_block_change_all_players(bx, by, bz, AIR_STATE)
                rs_chunks = self._after_block_change(
                    None, bx, by, bz, broadcast_all=True, player_state=None
                )
                touched: set[tuple[int, int]] = {(bx // 16, bz // 16)} | set(rs_chunks)
                touched |= self._fluid_side_effects(None, bx, by, bz, sid, AIR_STATE, broadcast_all=True)
                self._flush_chunk_columns_after_edit(wd, touched)
                columns.add((bx, bz))
                to_break.append((bx, by, bz, sid))
            for col_x, col_z in columns:
                self._enqueue_falling_column_after_air_unlocked(
                    None, col_x, col_z, broadcast_all=True, player_state=None
                )

        self._broadcast_explosion_particles(float(cx) + 0.5, float(cy) + 0.5, float(cz) + 0.5)

        if self.config.block_item_drops and drop_player_state is not None:
            drop_codec = drop_player_state.get("_codec")
            if drop_codec is not None:
                random.shuffle(to_break)
                for bx, by, bz, sid in to_break:
                    if not explosion_drop_rng(rng, drop_decay):
                        continue
                    self._spawn_block_drop_items(drop_codec, drop_player_state, bx, by, bz, sid)

        max_dmg = 12.0 * (1.0 - min(1.0, 3.0 / max(0.25, blast_radius)))
        with self._active_play_lock:
            states = list(self._active_play_states)
        for ps in states:
            c = ps.get("_codec")
            if c is None:
                continue
            px = float(ps.get("x", 0.0))
            py = float(ps.get("y", 0.0))
            pz = float(ps.get("z", 0.0))
            dist = math.sqrt((px - centre[0]) ** 2 + (py - centre[1]) ** 2 + (pz - centre[2]) ** 2)
            if dist > blast_radius + 2.5:
                continue
            dmg = max_dmg * max(0.0, 1.0 - dist / (blast_radius + 2.5))
            if dmg < 0.25:
                continue
            yaw = math.degrees(math.atan2(px - centre[0], pz - centre[2]))
            lock = ps.get("_session_lock")
            try:
                if lock is not None:
                    with lock:
                        self._damage_player(c, ps, dmg, yaw)
                else:
                    self._damage_player(c, ps, dmg, yaw)
            except OSError:
                pass

    def _prime_tnt(
        self,
        codec: PacketCodec,
        player_state: dict,
        tx: int,
        ty: int,
        tz: int,
    ) -> None:
        """Flint / fire-charge: remove TNT block, spawn primed entity, consume durability stack."""
        self._prime_tnt_at_block(
            tx,
            ty,
            tz,
            codec=codec,
            broadcast_all=False,
            player_state=player_state,
            drop_player_state=player_state,
            consume_flint_hotbar=True,
        )

    def _tick_physics_entities(
        self, _codec: PacketCodec, _player_state: dict, dt: float
    ) -> None:
        """Primed TNT is simulated globally (see ``_tick_primed_tnt_entities``)."""
        if dt <= 0:
            return

    def _fluid_side_effects(
        self,
        codec: PacketCodec | None,
        x: int,
        y: int,
        z: int,
        prev: int,
        new_state: int,
        *,
        broadcast_all: bool = False,
    ) -> set[tuple[int, int]]:
        if not self.config.fluid_flow:
            return set()

        touched: set[tuple[int, int]] = set()

        def apply(ix: int, iy: int, iz: int, sid: int) -> None:
            self._world.set_block_state(ix, iy, iz, sid)
            if broadcast_all:
                self._send_block_change_all_players(ix, iy, iz, sid)
            else:
                assert codec is not None
                self._send_block_change(codec, ix, iy, iz, sid)
            touched.add((ix // 16, iz // 16))

        if new_state == AIR_STATE:
            refill_neighbors_after_air(
                world=self._world,
                apply_fn=apply,
                x=x,
                y=y,
                z=z,
                min_y=self._world_min_y,
                max_y=self._world.max_y,
            )
            return touched
        fk = fluid_kind(new_state)
        if fk:
            spread_from_cell(
                world=self._world,
                apply_fn=apply,
                sx=x,
                sy=y,
                sz=z,
                fluid=fk,
                min_y=self._world_min_y,
                max_y=self._world.max_y,
            )
        return touched

    def _after_block_change(
        self,
        codec: PacketCodec | None,
        x: int,
        y: int,
        z: int,
        *,
        broadcast_all: bool = False,
        player_state: dict | None = None,
    ) -> frozenset[tuple[int, int]]:
        log_rs = logging.getLogger("sliteserver.redstone")
        detail_fn = log_rs.debug if self.config.log_redstone_detail else None
        if self.config.log_neighbor_notifies:
            notify_block_neighbors(
                (x, y, z),
                logging.getLogger("sliteserver.neighbor").debug,
                label="neighbor_notify",
            )

        def send_wire(px: int, py: int, pz: int, sid: int) -> None:
            if broadcast_all:
                self._send_block_change_all_players(px, py, pz, sid)
            else:
                assert codec is not None
                self._send_block_change(codec, px, py, pz, sid)

        n, rs_chunks, wire_changed = refresh_redstone_network(self._world, (x, y, z), send_wire, detail_fn)
        if n > 0:
            log_rs.info("Redstone: %d dust cell(s) refreshed after change at (%d,%d,%d)", n, x, y, z)
        self._try_redstone_ignite_adjacent_tnt(
            codec, broadcast_all, player_state, (x, y, z), wire_changed
        )
        return rs_chunks

    @staticmethod
    def _decode_position_packed(raw: bytes, offset: int = 0) -> tuple[int, int, int]:
        val = struct.unpack_from(">q", raw, offset)[0]
        x = (val >> 38) & 0x3FFFFFF
        if x >= 1 << 25:
            x -= 1 << 26
        z = (val >> 12) & 0x3FFFFFF
        if z >= 1 << 25:
            z -= 1 << 26
        y = val & 0xFFF
        if y >= 1 << 11:
            y -= 1 << 12
        return x, y, z

    def _handle_block_dig(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        try:
            stream = io.BytesIO(payload)
            status = PacketCodec.read_varint(stream)
            pos_raw = stream.read(8)
            if len(pos_raw) != 8:
                return
            face = stream.read(1)
            if len(face) != 1:
                return
            sequence = PacketCodec.read_varint(stream)
        except Exception:
            return
        self._send_acknowledge_digging(codec, sequence)
        # wiki.vg: 0=start, 1=cancel, 2=finished (broken). Survival sends 2 after mining time.
        # Creative instant-break often sends only 0 (start) and never 2 — commit when instabuild is on.
        flags = int(player_state.get("ability_flags", 0))
        instant_break = bool(flags & _AB_INSTANT_BREAK)
        if status != 2 and not (status == 0 and instant_break):
            return
        x, y, z = self._decode_position_packed(pos_raw)
        pm = self.plugin_manager
        if pm is not None:
            pname = str(player_state.get("player_name", ""))
            ev = BlockBreakEvent(
                server=self,
                player=self._plugin_player(pname, player_state),
                x=x,
                y=y,
                z=z,
            )
            pm.dispatch(ev)
            if ev.cancelled:
                return
        with self._world_lock:
            if self._world.block_state_at(x, y, z) == AIR_STATE:
                return
        self._commit_world_block_change(codec, x, y, z, 0, "dig", player_state=player_state)

    def _handle_block_place(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        try:
            stream = io.BytesIO(payload)
            _hand = PacketCodec.read_varint(stream)
            pos_raw = stream.read(8)
            if len(pos_raw) != 8:
                return
            direction = PacketCodec.read_varint(stream)
            _cx = stream.read(4)
            _cy = stream.read(4)
            _cz = stream.read(4)
            _inside = stream.read(1)
            _wb = stream.read(1)
            sequence = PacketCodec.read_varint(stream)
        except Exception:
            return

        self._send_acknowledge_digging(codec, sequence)

        rx, ry, rz = self._decode_position_packed(pos_raw)
        if direction < 0 or direction > 5:
            return
        dx, dy, dz = _FACE_DELTAS[direction]
        nx, ny, nz = rx + dx, ry + dy, rz + dz
        if ny < self._world_min_y or ny > self._world.max_y:
            return

        with self._world_lock:
            ref_state = self._world.block_state_at(rx, ry, rz)
            if is_tnt_block(ref_state):
                sel = int(player_state["selected_hotbar"]) % 9
                held_id = player_state["hotbar_item_id"][sel]
                if held_id is not None:
                    inm = _item_registry_name(held_id)
                    if inm in ("flint_and_steel", "fire_charge"):
                        self._prime_tnt(codec, player_state, rx, ry, rz)
                        return
            if FlatWorld.is_chest_state(ref_state):
                self._open_chest_window(codec, player_state, rx, ry, rz)
                return

            meta = meta_for_global_state(ref_state)
            if meta:
                spec = menu_spec_for_block_name(meta.name)
                if spec:
                    mt_id, slot_cnt, title_key = spec
                    self._open_menu_window(
                        codec,
                        player_state,
                        rx,
                        ry,
                        rz,
                        mt_id,
                        slot_cnt,
                        title_key,
                        meta.name,
                    )
                    return

            use_updates = toggle_open_interaction_updates(
                lambda ix, iy, iz: self._world.block_state_at(ix, iy, iz),
                rx,
                ry,
                rz,
            )
            if use_updates:
                for ux, uy, uz, new_st in use_updates:
                    self._commit_world_block_change(
                        codec,
                        ux,
                        uy,
                        uz,
                        new_st,
                        "use",
                        player_state=player_state,
                    )
                return

            sel = int(player_state["selected_hotbar"]) % 9
            held_id = player_state["hotbar_item_id"][sel]
            if held_id is None:
                return
            item_nm = _item_registry_name(held_id)
            if not item_nm:
                return
            # Redstone dust: shape comes from neighbors (palette encoding via build_wire_state_for_cell).
            if item_nm == "redstone":
                place_state = build_wire_state_for_cell(self._world, nx, ny, nz, 0)
            else:
                place_state = resolve_placement_state_id(
                    item_nm,
                    player_state,
                    direction,
                    (rx, ry, rz),
                    (nx, ny, nz),
                )
            if place_state is None:
                return
            pm = self.plugin_manager
            if pm is not None:
                pname = str(player_state.get("player_name", ""))
                ev = BlockPlaceEvent(
                    server=self,
                    player=self._plugin_player(pname, player_state),
                    x=nx,
                    y=ny,
                    z=nz,
                    block_state_id=place_state,
                )
                pm.dispatch(ev)
                if ev.cancelled:
                    return
            if is_gravity_block(place_state) and self._world.block_state_at(nx, ny - 1, nz) == AIR_STATE:
                self._spawn_falling_block_entity_unlocked(
                    nx,
                    ny,
                    nz,
                    place_state,
                    codec,
                    broadcast_all=False,
                    player_state=player_state,
                )
                gm = player_state.get("gamemode")
                if gm in ("survival", "adventure") and place_state != AIR_STATE:
                    sel = int(player_state["selected_hotbar"]) % 9
                    hid = player_state["hotbar_item_id"][sel]
                    if hid is not None:
                        cnt = int(player_state["hotbar_item_count"][sel])
                        if cnt <= 1:
                            player_state["hotbar_item_id"][sel] = None
                            player_state["hotbar_item_count"][sel] = 0
                        else:
                            player_state["hotbar_item_count"][sel] = cnt - 1
                        self._send_hotbar_set_slot(codec, player_state, sel)
                return
            self._commit_world_block_change(codec, nx, ny, nz, place_state, "place")
            gm = player_state.get("gamemode")
            if gm in ("survival", "adventure") and place_state != AIR_STATE:
                sel = int(player_state["selected_hotbar"]) % 9
                hid = player_state["hotbar_item_id"][sel]
                if hid is not None:
                    cnt = int(player_state["hotbar_item_count"][sel])
                    if cnt <= 1:
                        player_state["hotbar_item_id"][sel] = None
                        player_state["hotbar_item_count"][sel] = 0
                    else:
                        player_state["hotbar_item_count"][sel] = cnt - 1
                    self._send_hotbar_set_slot(codec, player_state, sel)

    def _handle_set_creative_slot(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        try:
            stream = io.BytesIO(payload)
            slot_raw = stream.read(2)
            if len(slot_raw) != 2:
                return
            slot = struct.unpack(">h", slot_raw)[0]
            item_count = PacketCodec.read_varint(stream)
            if item_count == 0:
                item_id: int | None = None
            else:
                item_id = PacketCodec.read_varint(stream)
                stream.read()
            hb = _hotbar_index_from_creative_slot(slot)
            if hb is None:
                return
            player_state["hotbar_item_id"][hb] = item_id
            if item_id is None or item_count <= 0:
                player_state["hotbar_item_count"][hb] = 0
            else:
                player_state["hotbar_item_count"][hb] = min(
                    item_max_stack(item_id),
                    max(1, int(item_count)),
                )
            self._send_hotbar_set_slot(codec, player_state, hb)
        except Exception:
            return

    def _handle_held_item_slot(self, payload: bytes, player_state: dict) -> None:
        try:
            if len(payload) < 2:
                return
            slot = struct.unpack(">h", payload[:2])[0]
            if 0 <= slot <= 8:
                player_state["selected_hotbar"] = slot
            elif 36 <= slot <= 44:
                player_state["selected_hotbar"] = slot - 36
        except Exception:
            return

    def _handle_use_entity(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        """Melee attacks on tracked mobs (``Use Entity``, mouse type ``ATTACK``)."""
        try:
            stream = io.BytesIO(payload)
            target = PacketCodec.read_varint(stream)
            mouse = PacketCodec.read_varint(stream)
            if mouse == 2:
                stream.read(12)
            if mouse in (0, 2):
                PacketCodec.read_varint(stream)
            PacketCodec.read_bool(stream)
        except Exception:
            return
        if player_state.get("gamemode") == "spectator":
            return
        if mouse != 1:
            return
        ents = player_state.get("_world_entities") or []
        hit: dict | None = None
        for ent in ents:
            if ent.get("kind") != "mob":
                continue
            if int(ent["eid"]) != int(target):
                continue
            hit = ent
            break
        if hit is None:
            return
        px = float(player_state["x"])
        py = float(player_state["y"])
        pz = float(player_state["z"])
        ex = float(hit["x"])
        ey = float(hit["y"])
        ez = float(hit["z"])
        dx = ex - px
        dy = ey - py
        dz = ez - pz
        if dx * dx + dy * dy + dz * dz > _ENTITY_ATTACK_REACH_SQ:
            return
        dmg = float(_MOB_MELEE_DAMAGE)
        hp = float(hit.get("health", mob_default_health(str(hit.get("short_name", "pig"))))) - dmg
        dxp = px - ex
        dzp = pz - ez
        yaw_rad = math.atan2(-dxp, dzp)
        codec.send_packet(
            PLAY_CB_HURT_ANIMATION,
            PacketCodec.write_varint(int(hit["eid"])) + struct.pack(">f", yaw_rad),
        )
        if hp <= 1e-6:
            self._spawn_mob_death_loot(codec, player_state, hit)
            dbuf = PacketCodec.write_varint(1) + PacketCodec.write_varint(int(hit["eid"]))
            codec.send_packet(PLAY_CB_ENTITY_DESTROY, dbuf)
            player_state["_world_entities"] = [e for e in ents if int(e.get("eid", -1)) != int(target)]
        else:
            hit["health"] = hp

    def _open_menu_window(
        self,
        codec: PacketCodec,
        player_state: dict,
        bx: int,
        by: int,
        bz: int,
        menu_type_id: int,
        container_slot_count: int,
        title_translate_key: str,
        block_registry_name: str,
    ) -> None:
        pos = (bx, by, bz)
        if persists_container_items(block_registry_name):
            self._world.ensure_chest_storage(pos)
            player_state["open_chest_pos"] = pos
        else:
            player_state["open_chest_pos"] = None

        wid = player_state["next_window_id"]
        player_state["next_window_id"] = wid + 1
        player_state["open_window_id"] = wid
        player_state["open_window_slots"] = container_slot_count

        title_root = Compound({"translate": String(title_translate_key)})
        title_bytes = self._nbt_to_bytes(title_root)

        body = (
            PacketCodec.write_varint(wid)
            + PacketCodec.write_varint(menu_type_id)
            + title_bytes
        )
        codec.send_packet(PLAY_CB_OPEN_WINDOW, body)
        if menu_type_id == MENU_GENERIC_9X3 and container_slot_count == 27:
            player_state["open_window_slots"] = CHEST_GUI_SLOT_COUNT
            self._send_chest_9x3_combined_window_items(codec, player_state, wid)
        else:
            self._send_container_window_items(codec, player_state, wid, container_slot_count)

    def _open_chest_window(self, codec: PacketCodec, player_state: dict, bx: int, by: int, bz: int) -> None:
        self._open_menu_window(
            codec,
            player_state,
            bx,
            by,
            bz,
            MENU_GENERIC_9X3,
            27,
            "container.chest",
            "minecraft:chest",
        )

    def _send_container_window_items(
        self,
        codec: PacketCodec,
        player_state: dict,
        window_id: int,
        slot_count: int,
    ) -> None:
        st = int(player_state["inventory_state_id"])
        player_state["inventory_state_id"] = st + 1
        body = bytearray()
        body += PacketCodec.write_varint(window_id)
        body += PacketCodec.write_varint(st)
        body += PacketCodec.write_varint(slot_count)
        for _ in range(slot_count):
            body += PacketCodec.write_varint(0)
        body += self._encode_carried_slot(player_state)
        codec.send_packet(PLAY_CB_WINDOW_ITEMS, bytes(body))
        self._record_container_state_sent(player_state, st)

    def _send_chest_9x3_combined_window_items(
        self, codec: PacketCodec, player_state: dict, window_id: int
    ) -> None:
        """27 chest + 27 player main + 9 hotbar (slots 0–62); chest slots empty for now."""
        st = int(player_state["inventory_state_id"])
        player_state["inventory_state_id"] = st + 1
        body = bytearray()
        body += PacketCodec.write_varint(window_id)
        body += PacketCodec.write_varint(st)
        body += PacketCodec.write_varint(CHEST_GUI_SLOT_COUNT)
        for chest_slot in range(CHEST_GUI_SLOT_COUNT):
            if chest_slot <= 26:
                body += encode_slot_bytes(None, 0)
            elif 27 <= chest_slot <= 53:
                ps_slot = PLAYER_INV_STORAGE_FIRST + (chest_slot - 27)
                hid, cnt = self._item_stack_at_protocol_slot(player_state, ps_slot)
                body += encode_slot_bytes(hid, cnt)
            else:
                ps_slot = PLAYER_INV_HOTBAR_FIRST + (chest_slot - 54)
                hid, cnt = self._item_stack_at_protocol_slot(player_state, ps_slot)
                body += encode_slot_bytes(hid, cnt)
        body += self._encode_carried_slot(player_state)
        codec.send_packet(PLAY_CB_WINDOW_ITEMS, bytes(body))
        self._record_container_state_sent(player_state, st)

    def _handle_close_window(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        try:
            stream = io.BytesIO(payload)
            _wid = PacketCodec.read_varint(stream)
        except Exception:
            return
        had_container = player_state.get("open_window_id") is not None
        player_state["open_window_id"] = None
        player_state["open_chest_pos"] = None
        player_state["open_window_slots"] = None
        player_state["inv_cursor_item_id"] = None
        player_state["inv_cursor_item_count"] = 0
        # Chest/other menus use their own ``stateId``; closing must refresh player inventory revision.
        if had_container:
            self._sync_player_inventory_full(codec, player_state)

    def _handle_window_click(self, codec: PacketCodec, payload: bytes, player_state: dict) -> None:
        try:
            window_id, state_id, slot, button, mode = parse_click_container_header(payload)
        except Exception:
            return
        expected = player_state.get("inv_last_sent_container_state_id")
        if expected is None:
            self._sync_player_inventory_full(codec, player_state)
            return
        if state_id != expected:
            if player_state.get("open_window_id") is None:
                self._sync_player_inventory_full(codec, player_state)
            else:
                ow = int(player_state["open_window_id"])
                self._send_chest_9x3_combined_window_items(codec, player_state, ow)
            return

        changed = False
        if window_id == 0:
            changed = apply_player_inventory_click(player_state, slot, button, mode)
        elif window_id == player_state.get("open_window_id"):
            mapped = chest_gui_slot_to_player_protocol_slot(slot)
            if mapped is not None:
                changed = apply_player_inventory_click(player_state, mapped, button, mode)
            else:
                ow = int(player_state["open_window_id"])
                self._send_chest_9x3_combined_window_items(codec, player_state, ow)
                return
        else:
            return

        if not changed:
            return
        if player_state.get("open_window_id") is None:
            self._sync_player_inventory_full(codec, player_state)
        else:
            ow = int(player_state["open_window_id"])
            self._send_chest_9x3_combined_window_items(codec, player_state, ow)

    def _apply_serverbound_look(self, payload: bytes, player_state: dict) -> None:
        if player_state.get("_teleport_pending_id") is not None:
            return
        if len(payload) < 9:
            return
        player_state["yaw"] = struct.unpack(">f", payload[0:4])[0]
        player_state["pitch"] = struct.unpack(">f", payload[4:8])[0]
        flags = payload[8]
        player_state["on_ground"] = (flags & 1) != 0

    def _apply_serverbound_flying(self, payload: bytes, player_state: dict) -> None:
        if len(payload) < 1:
            return
        player_state["on_ground"] = (payload[0] & 1) != 0

    def _send_system_chat(self, codec: PacketCodec, message: str) -> None:
        root = Compound({"text": String(message)})
        body = self._nbt_to_bytes(root) + PacketCodec.write_bool(False)
        codec.send_packet(PLAY_CB_SYSTEM_CHAT, body)

    def _handle_chat_command(self, codec: PacketCodec, payload: bytes, player_state: dict, player_name: str) -> None:
        try:
            stream = io.BytesIO(payload)
            command_line = PacketCodec.read_string(stream)
        except Exception:
            return
        command_line = command_line.strip()
        if command_line.startswith("/"):
            command_line = command_line[1:]
        self._dispatch_chat_line(codec, command_line, player_state, player_name)

    def _handle_chat_command_signed(self, codec: PacketCodec, payload: bytes, player_state: dict, player_name: str) -> None:
        try:
            stream = io.BytesIO(payload)
            command_line = PacketCodec.read_string(stream)
            PacketCodec.read_long(stream)
            PacketCodec.read_long(stream)
            n = PacketCodec.read_varint(stream)
            for _ in range(n):
                PacketCodec.read_string(stream)
                sig = stream.read(256)
                if len(sig) != 256:
                    return
            PacketCodec.read_varint(stream)
            ack = stream.read(3)
            if len(ack) != 3:
                return
        except Exception:
            return
        command_line = command_line.strip()
        if command_line.startswith("/"):
            command_line = command_line[1:]
        self._dispatch_chat_line(codec, command_line, player_state, player_name)

    def _handle_chat_message(self, codec: PacketCodec, payload: bytes, player_state: dict, player_name: str) -> None:
        try:
            stream = io.BytesIO(payload)
            message = PacketCodec.read_string(stream)
            PacketCodec.read_long(stream)
            PacketCodec.read_long(stream)
            if PacketCodec.read_bool(stream):
                sig = stream.read(256)
                if len(sig) != 256:
                    return
            PacketCodec.read_varint(stream)
            ack = stream.read(3)
            if len(ack) != 3:
                return
        except Exception:
            return
        text = message.strip()
        if text.startswith("/"):
            inner = text[1:].strip()
            self._dispatch_chat_line(codec, inner, player_state, player_name)
        else:
            pm = self.plugin_manager
            if pm is not None:
                ev = PlayerChatEvent(
                    server=self,
                    player=self._plugin_player(player_name, player_state),
                    message=text,
                )
                pm.dispatch(ev)
                if ev.cancelled:
                    return
            self._send_system_chat(codec, f"<{player_name}> {text}")

    def _dispatch_chat_line(self, codec: PacketCodec, line: str, player_state: dict, player_name: str) -> None:
        pm = self.plugin_manager
        if pm is not None:
            ev = PlayerCommandEvent(
                server=self,
                player=self._plugin_player(player_name, player_state),
                line=line.strip(),
            )
            pm.dispatch(ev)
            if ev.cancelled:
                return
        commands.dispatch_command(self, codec, player_state, player_name, line)

    def _sched_placeholder_chunk_pipeline_active(self) -> bool:
        """True when join uses async placeholder MAP_CHUNK + real follow-up (see ``scheduler_process``)."""
        if not self._enable_chunk_packet:
            return False
        cl = getattr(self, "_four_cluster", None)
        return (
            cl is not None
            and getattr(cl, "_sched_cmd_q", None) is not None
            and self.config.four_process_mode
            and getattr(self.config, "scheduler_main_process", False)
            and getattr(self.config, "scheduler_chunk_placeholder_pipeline", False)
        )

    def _maybe_send_chunk_gate_position_resync(self, player_state: dict) -> None:
        """Keep sending authoritative ``PLAY_CB_POSITION`` so the client rubber-bands until real chunks arrive."""
        if not self._sched_placeholder_chunk_pipeline_active():
            return
        if player_state.get("_teleport_pending_id") is not None:
            return
        codec = player_state.get("_codec")
        if codec is None:
            return
        now = time.time()
        cd = max(0.05, float(self.config.movement_burst_sync_cooldown_sec))
        last = float(player_state.get("_chunk_gate_last_cb_sync", 0.0))
        if now - last < cd:
            return
        player_state["_chunk_gate_last_cb_sync"] = now
        tid = int(player_state.get("teleport_id", 1)) + 1
        player_state["teleport_id"] = tid
        self._send_teleport(
            codec,
            player_state,
            float(player_state["x"]),
            float(player_state["y"]),
            float(player_state["z"]),
            tid,
        )

    def _maybe_send_burst_position_sync(self, codec: PacketCodec, player_state: dict) -> None:
        """After dropping excess movement, sync authoritative position/yaw to the client (rate-limited)."""
        now = time.time()
        cd = max(0.05, float(self.config.movement_burst_sync_cooldown_sec))
        last = float(player_state.get("_mv_burst_last_cb_sync", 0.0))
        if now - last < cd:
            return
        player_state["_mv_burst_last_cb_sync"] = now
        tid = int(player_state.get("teleport_id", 1)) + 1
        player_state["teleport_id"] = tid
        self._send_teleport(
            codec,
            player_state,
            float(player_state["x"]),
            float(player_state["y"]),
            float(player_state["z"]),
            tid,
        )

    def _send_teleport(self, codec: PacketCodec, player_state: dict, x: float, y: float, z: float, teleport_id: int) -> None:
        player_state["_teleport_pending_id"] = int(teleport_id)
        body = bytearray()
        body += codec.write_varint(teleport_id)
        body += struct.pack(">d", x)
        body += struct.pack(">d", y)
        body += struct.pack(">d", z)
        body += struct.pack(">d", 0.0)
        body += struct.pack(">d", 0.0)
        body += struct.pack(">d", 0.0)
        body += struct.pack(">f", float(player_state["yaw"]))
        body += struct.pack(">f", float(player_state["pitch"]))
        body += struct.pack(">I", 0)
        codec.send_packet(PLAY_CB_POSITION, bytes(body))

    def _audit_block_entity(
        self,
        action: str,
        x: int,
        y: int,
        z: int,
        *,
        state_id: int,
        nbt_json: object | None,
        extra: dict[str, object] | None = None,
    ) -> None:
        if not self.config.record_block_entity_nbt:
            return
        path = self.world_directory() / self.config.block_entity_audit_file
        log_be = logging.getLogger("sliteserver.block_entity_nbt")
        rec: dict[str, object] = {
            "ts": time.time(),
            "action": action,
            "x": x,
            "y": y,
            "z": z,
            "state_id": state_id,
            "nbt": nbt_json,
        }
        if extra:
            rec.update(extra)
        try:
            append_audit_jsonl(path, rec)
        except OSError as exc:
            log_be.warning("block entity audit append failed: %s", exc)

    def _cmd_blocknbt(self, codec: PacketCodec, line: str, player_state: dict) -> None:
        """Merge JSON-shaped NBT onto block entity storage; audit to JSONL."""
        log_be = logging.getLogger("sliteserver.block_entity_nbt")
        raw = line.strip()
        if not raw.startswith("/"):
            raw = "/" + raw
        m_clear_get = re.match(
            r"(?i)/blocknbt\s+(clear|get)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s*$",
            raw,
        )
        if m_clear_get:
            sub = m_clear_get.group(1).lower()
            x, y, z = int(m_clear_get.group(2)), int(m_clear_get.group(3)), int(m_clear_get.group(4))
            if y < self._world_min_y or y > self._world.max_y:
                self._send_system_chat(codec, "Y out of world bounds")
                return
            with self._world_lock:
                if sub == "clear":
                    had = self._world.block_entity_nbt_at(x, y, z) is not None
                    self._world.clear_block_entity_nbt(x, y, z)
                    sid = self._world.block_state_at(x, y, z)
                    snap = None
                else:
                    root = self._world.block_entity_nbt_at(x, y, z)
                    sid = self._world.block_state_at(x, y, z)
                    snap = nbt_tag_to_jsonable(root) if root is not None else None
            if sub == "clear":
                self._audit_block_entity(
                    "clear", x, y, z, state_id=sid, nbt_json=snap, extra={"had_data": had}
                )
                log_be.info("block entity NBT cleared at (%d,%d,%d)", x, y, z)
                self._send_system_chat(codec, "Cleared block entity NBT at that position.")
                return
            # get
            if snap is None:
                self._send_system_chat(codec, "No block entity NBT stored at that position.")
                return
            blob = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
            preview = blob[:277] + "..." if len(blob) > 280 else blob
            self._send_system_chat(codec, f"Block entity NBT: {preview}")
            self._audit_block_entity(
                "get",
                x,
                y,
                z,
                state_id=sid,
                nbt_json=snap,
                extra={"preview_chars": len(blob)},
            )
            return

        m_merge = re.match(
            r"(?i)/blocknbt\s+merge\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(.*)$",
            raw,
        )
        if not m_merge:
            self._send_system_chat(
                codec,
                "Usage: /blocknbt merge <x> <y> <z> <JSON> | /blocknbt clear <x> <y> <z> | "
                "/blocknbt get <x> <y> <z>",
            )
            return
        x, y, z = int(m_merge.group(1)), int(m_merge.group(2)), int(m_merge.group(3))
        payload = m_merge.group(4).strip()
        if not payload:
            self._send_system_chat(codec, "Usage: /blocknbt merge <x> <y> <z> <JSON object>")
            return
        if y < self._world_min_y or y > self._world.max_y:
            self._send_system_chat(codec, "Y out of world bounds")
            return
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError as exc:
            self._send_system_chat(codec, f"Invalid JSON: {exc}")
            return
        try:
            merge = json_to_compound(obj)
        except (TypeError, ValueError) as exc:
            self._send_system_chat(codec, f"Invalid NBT mapping: {exc}")
            return
        with self._world_lock:
            self._world.merge_block_entity_nbt(x, y, z, merge)
            sid = self._world.block_state_at(x, y, z)
            merged_root = self._world.block_entity_nbt_at(x, y, z)
            merged_snap = nbt_tag_to_jsonable(merged_root) if merged_root is not None else None
        self._audit_block_entity(
            "merge",
            x,
            y,
            z,
            state_id=sid,
            nbt_json=merged_snap,
            extra={"merged_keys": list(merge.keys())},
        )
        log_be.info(
            "merged block entity NBT at (%d,%d,%d) state_id=%s keys=%s",
            x,
            y,
            z,
            sid,
            list(merge.keys()),
        )
        self._send_system_chat(codec, "Merged block entity NBT (see audit JSONL if enabled).")

    def _build_chunk_data(self, chunk_x: int, chunk_z: int) -> tuple[bytes, list[int]]:
        with self._world_lock:
            return self._build_chunk_data_unlocked(chunk_x, chunk_z)

    def world_directory(self) -> Path:
        root = Path(__file__).resolve().parent.parent
        wd = Path(self.config.world_dir)
        return wd if wd.is_absolute() else (root / wd)

    def plugins_directory(self) -> Path:
        root = Path(__file__).resolve().parent.parent
        pd = Path(self.config.plugins_dir)
        return pd if pd.is_absolute() else (root / pd)

    def broadcast_system_chat(self, message: str) -> None:
        log_pl = logging.getLogger("sliteserver.plugins")
        with self._active_play_lock:
            states = list(self._active_play_states)
        for ps in states:
            codec = ps.get("_codec")
            if codec is None:
                continue
            lock = ps.get("_session_lock")
            try:
                if lock is not None:
                    with lock:
                        self._send_system_chat(codec, message)
                else:
                    self._send_system_chat(codec, message)
            except Exception:
                log_pl.exception("broadcast_system_chat failed for a session")

    def _plugin_player(self, player_name: str, player_state: dict):
        return player_from_state(
            self,
            player_name,
            player_state.get("player_uuid"),
            player_state,
        )

    def _drain_spawn_prepare_futures(
        self,
        futures: list[concurrent.futures.Future],
        total_chunks: int,
        progress_prefix: str,
    ) -> tuple[int, int]:
        """Merge ``_spawn_prepare_one`` results into spawn cache / LRU (same rules as spawn prep)."""
        loaded = 0
        generated = 0
        if not futures:
            return loaded, generated
        last_pct = 0
        done = 0
        logging.info("%s: 0 %%", progress_prefix)
        for fut in concurrent.futures.as_completed(futures):
            row = fut.result()
            if row[0] == "disk":
                _, cx, cz, disk = row
                with self._world_lock:
                    self._spawn_chunk_persistent[(cx, cz)] = disk
                loaded += 1
            else:
                _, cx, cz, raw, ws = row
                tup = (raw, tuple(ws))
                with self._world_lock:
                    self._spawn_chunk_persistent[(cx, cz)] = tup
                    key = (cx, cz)
                    if (
                        len(self._chunk_column_cache) >= _MAX_CHUNK_COLUMN_CACHE
                        and key not in self._chunk_column_cache
                    ):
                        self._chunk_column_cache.pop(next(iter(self._chunk_column_cache)))
                    self._chunk_column_cache[key] = tup
                generated += 1
            done += 1
            pct = (100 * done) // total_chunks if total_chunks else 100
            if pct != last_pct:
                last_pct = pct
                logging.info("%s: %d %%", progress_prefix, pct)
        return loaded, generated

    def _prepare_spawn_chunks(self) -> None:
        """Load or generate spawn columns once; payloads live under world_dir/chunks (same as runtime saves)."""
        r = self.config.spawn_radius_chunks
        if r is None:
            r = max(1, self.config.view_distance)
        world_dir = self.world_directory()
        span = 2 * r + 1
        total_chunks = span * span
        bo = load_block_overrides(world_dir)
        if bo:
            self._world.import_block_overrides(bo)
            logging.info(
                "Loaded %d block overrides from %s",
                len(bo),
                block_overrides_path(world_dir),
            )

        futures = [
            self._chunk_executor.submit(self._spawn_prepare_one, world_dir, cx, cz)
            for cx in range(-r, r + 1)
            for cz in range(-r, r + 1)
        ]
        loaded, generated = self._drain_spawn_prepare_futures(
            futures, total_chunks, "Preparing spawn level"
        )
        logging.info(
            "Spawn chunks (radius %d): %d loaded from disk, %d generated into %s",
            r,
            loaded,
            generated,
            world_dir / "chunks",
        )

    def _preload_saved_player_vicinity_chunks(self) -> None:
        """Warm ``_spawn_chunk_persistent`` / LRU around each ``playerdata`` ``Pos`` (same footprint as login chunks)."""
        if not self.config.preload_saved_player_chunks:
            return
        world_dir = self.world_directory()
        positions = list_saved_player_positions(world_dir)
        if not positions:
            logging.info("Saved-player chunk preload: no playerdata positions found")
            return
        vd = max(0, int(self.config.view_distance))
        persistent_set = set(self._spawn_chunk_persistent.keys())
        all_keys: set[tuple[int, int]] = set()
        for x, _y, z in positions:
            cx = int(math.floor(x)) // 16
            cz = int(math.floor(z)) // 16
            for dx in range(-vd, vd + 1):
                for dz in range(-vd, vd + 1):
                    all_keys.add((cx + dx, cz + dz))
        overlap = sum(1 for k in all_keys if k in persistent_set)
        to_prep = [k for k in all_keys if k not in persistent_set]
        total = len(to_prep)
        logging.info(
            "Saved-player chunk preload: %d saved position(s), %d unique chunk columns "
            "(%d already in spawn cache), preparing %d",
            len(positions),
            len(all_keys),
            overlap,
            total,
        )
        if not to_prep:
            return
        bo = load_block_overrides(world_dir)
        if bo:
            self._world.import_block_overrides(bo)
            if not self.config.pregenerate_spawn:
                logging.info(
                    "Loaded %d block overrides from %s",
                    len(bo),
                    block_overrides_path(world_dir),
                )
        futures = [
            self._chunk_executor.submit(self._spawn_prepare_one, world_dir, cx, cz)
            for cx, cz in to_prep
        ]
        loaded, generated = self._drain_spawn_prepare_futures(
            futures, total, "Preparing saved-player vicinity"
        )
        logging.info(
            "Saved-player vicinity (view_distance=%d): %d loaded from disk, %d generated into %s",
            vd,
            loaded,
            generated,
            world_dir / "chunks",
        )

    def _spawn_prepare_one(
        self, world_dir: Path, cx: int, cz: int
    ) -> (
        tuple[str, int, int, tuple[bytes, tuple[int, ...]]]
        | tuple[str, int, int, bytes, list[int]]
    ):
        """Load one column from disk or materialize + save (runs on chunk worker threads)."""
        disk = load_chunk_column_from_disk(world_dir, cx, cz)
        if disk is not None:
            return ("disk", cx, cz, disk)
        raw, ws = self._materialize_chunk_column_unlocked(cx, cz)
        if self.config.persist_generated_chunks:
            save_chunk_column(world_dir, cx, cz, raw, tuple(ws))
        return ("gen", cx, cz, raw, ws)

    def _materialize_chunk_column_unlocked(self, chunk_x: int, chunk_z: int) -> tuple[bytes, list[int]]:
        """Encode one chunk column from world; does not consult or update chunk caches."""
        return materialize_chunk_column(
            self._world,
            chunk_x,
            chunk_z,
            self._world_min_y,
            self._world_height,
            self._chunk_biome_id,
            BIOME_NAME_TO_ID,
        )

    def _cache_pristine_column(
        self,
        chunk_x: int,
        chunk_z: int,
        chunk_data: bytes,
        world_surface: tuple[int, ...],
        *,
        write_disk: bool,
    ) -> None:
        """LRU insert into ``_chunk_column_cache``; optionally persist under ``world_dir/chunks``."""
        key = (chunk_x, chunk_z)
        if self._world.overrides_affect_chunk(chunk_x, chunk_z):
            return
        if (
            len(self._chunk_column_cache) >= _MAX_CHUNK_COLUMN_CACHE
            and key not in self._chunk_column_cache
        ):
            self._chunk_column_cache.pop(next(iter(self._chunk_column_cache)))
        self._chunk_column_cache[key] = (chunk_data, world_surface)
        if write_disk and self.config.persist_generated_chunks:
            try:
                save_chunk_column(self.world_directory(), chunk_x, chunk_z, chunk_data, world_surface)
            except OSError as exc:
                logging.getLogger("sliteserver.world").warning(
                    "Could not persist chunk column (%d,%d): %s",
                    chunk_x,
                    chunk_z,
                    exc,
                )

    def _build_chunk_data_unlocked(self, chunk_x: int, chunk_z: int) -> tuple[bytes, list[int]]:
        key = (chunk_x, chunk_z)
        world_dir = self.world_directory()
        if not self._world.overrides_affect_chunk(chunk_x, chunk_z):
            hit = self._chunk_column_cache.get(key)
            if hit is not None:
                chunk_data, ws_t = hit
                return chunk_data, list(ws_t)
            hit = self._spawn_chunk_persistent.get(key)
            if hit is not None:
                chunk_data, ws_t = hit
                # Persistent spawn/saved-vicinity columns: avoid LRU insert on every MAP_CHUNK
                # (join can touch 100+ columns; LRU churn evicts useful columns and adds overhead).
                return chunk_data, list(ws_t)
            disk = load_chunk_column_from_disk(world_dir, chunk_x, chunk_z)
            if disk is not None:
                chunk_data, ws_t = disk
                self._cache_pristine_column(chunk_x, chunk_z, chunk_data, ws_t, write_disk=False)
                return chunk_data, list(ws_t)

        raw, world_surface = self._materialize_chunk_column_unlocked(chunk_x, chunk_z)
        if not self._world.overrides_affect_chunk(chunk_x, chunk_z):
            self._cache_pristine_column(chunk_x, chunk_z, raw, tuple(world_surface), write_disk=True)
        cl = getattr(self, "_four_cluster", None)
        if cl is not None and not self._world.overrides_affect_chunk(chunk_x, chunk_z):
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                cl.submit_chunk_prefetch(chunk_x + dx, chunk_z + dz)
        return raw, world_surface

    def _validate_chunk_data(self, chunk_data: bytes, chunk_x: int, chunk_z: int) -> None:
        if not chunk_data:
            raise ValueError("chunkData is empty")
        with self._world_lock:
            rebuilt, _ = self._build_chunk_data_unlocked(chunk_x, chunk_z)
        if chunk_data != rebuilt:
            raise ValueError("chunkData validation mismatch")

    @staticmethod
    def _encode_bitset(longs: list[int]) -> bytes:
        out = bytearray()
        out += PacketCodec.write_varint(len(longs))
        for value in longs:
            out += struct.pack(">q", value)
        return bytes(out)

    @staticmethod
    def _encode_position(x: int, y: int, z: int) -> bytes:
        # 64-bit packed block pos; high bit set is valid as Java signed long.
        u = ((x & 0x3FFFFFF) << 38) | ((z & 0x3FFFFFF) << 12) | (y & 0xFFF)
        u &= 0xFFFFFFFFFFFFFFFF
        s = u if u < 0x8000000000000000 else u - 0x10000000000000000
        return struct.pack(">q", s)

    def _map_chunk_light_tail_payload(self) -> bytes:
        """Bitmasks + full-sky section payloads (constant for a fixed ``_world_height``)."""
        if self._map_chunk_light_tail_cache is not None:
            return self._map_chunk_light_tail_cache
        light_sections = (self._world_height // 16) + 2
        sky_mask = (1 << light_sections) - 1
        body = bytearray()
        body += self._encode_bitset([sky_mask])  # skyLightMask
        body += self._encode_bitset([0])  # blockLightMask
        body += self._encode_bitset([0])  # emptySkyLightMask
        body += self._encode_bitset([sky_mask])  # emptyBlockLightMask
        body += PacketCodec.write_varint(light_sections)  # skyLight arrays
        full_sky = b"\xFF" * 2048
        for _ in range(light_sections):
            body += PacketCodec.write_varint(len(full_sky))
            body += full_sky
        body += PacketCodec.write_varint(0)  # blockLight arrays
        self._map_chunk_light_tail_cache = bytes(body)
        return self._map_chunk_light_tail_cache

    def _encode_heightmaps_nbt(self, world_surface: Sequence[int]) -> bytes:
        # NBT root compound with MOTION_BLOCKING and WORLD_SURFACE long arrays.
        packed = self._pack_heightmap(world_surface)
        root = Compound(
            {
                "MOTION_BLOCKING": LongArray(packed),
                "WORLD_SURFACE": LongArray(packed),
            }
        )
        return self._nbt_to_bytes(root)

    def _pack_heightmap(self, world_surface: Sequence[int]) -> list[int]:
        # For world min_y=-64, heightmaps store (highest_y + 1 - min_y) in 9 bits.
        values = [max(0, min(511, (y + 1) - self._world_min_y)) for y in world_surface]
        return pack_data_array(values, 9)

    def _chunk_column_ready_for_serverbound_move(self, player_state: dict, x: float, z: float) -> bool:
        """When async placeholder chunks are in use, reject moves into columns that have not received real MAP_CHUNK."""
        if not self._sched_placeholder_chunk_pipeline_active():
            return True
        cx = int(math.floor(float(x))) // 16
        cz = int(math.floor(float(z))) // 16
        rdy = player_state.get("_chunks_real_ready")
        if not isinstance(rdy, set):
            return False
        return (cx, cz) in rdy

    def _apply_serverbound_position(self, payload: bytes, player_state: dict) -> None:
        if player_state.get("_teleport_pending_id") is not None:
            return
        if len(payload) < 25:
            return
        nx = struct.unpack(">d", payload[0:8])[0]
        ny = struct.unpack(">d", payload[8:16])[0]
        nz = struct.unpack(">d", payload[16:24])[0]
        if not self._chunk_column_ready_for_serverbound_move(player_state, nx, nz):
            self._maybe_send_chunk_gate_position_resync(player_state)
            return
        player_state["x"] = nx
        player_state["y"] = ny
        player_state["z"] = nz
        player_state["on_ground"] = (payload[24] & 1) != 0

    def _apply_serverbound_position_look(self, payload: bytes, player_state: dict) -> None:
        if player_state.get("_teleport_pending_id") is not None:
            return
        if len(payload) < 33:
            return
        nx = struct.unpack(">d", payload[0:8])[0]
        ny = struct.unpack(">d", payload[8:16])[0]
        nz = struct.unpack(">d", payload[16:24])[0]
        if not self._chunk_column_ready_for_serverbound_move(player_state, nx, nz):
            self._maybe_send_chunk_gate_position_resync(player_state)
        else:
            player_state["x"] = nx
            player_state["y"] = ny
            player_state["z"] = nz
        player_state["yaw"] = struct.unpack(">f", payload[24:28])[0]
        player_state["pitch"] = struct.unpack(">f", payload[28:32])[0]
        player_state["on_ground"] = (payload[32] & 1) != 0

    def _send_config_brand(self, codec: PacketCodec) -> None:
        channel = codec.write_string("minecraft:brand")
        value = codec.write_string("SLiteServer")
        codec.send_packet(CONFIG_CB_PLUGIN_MESSAGE, channel + value)

    def _send_known_packs(self, codec: PacketCodec) -> None:
        # Known packs negotiation (see Registries page). Vanilla typically recognizes minecraft:core.
        packs = [
            ("minecraft", "core", "1.21.4"),
        ]
        body = bytearray()
        body += codec.write_varint(len(packs))
        for namespace, pack_id, version in packs:
            body += codec.write_string(namespace)
            body += codec.write_string(pack_id)
            body += codec.write_string(version)
        codec.send_packet(CONFIG_CB_KNOWN_PACKS, bytes(body))

    def _send_feature_flags(self, codec: PacketCodec) -> None:
        body = codec.write_varint(1) + codec.write_identifier("minecraft:vanilla")
        codec.send_packet(CONFIG_CB_FEATURE_FLAGS, body)

    def _send_minimal_registry_data(self, codec: PacketCodec) -> None:
        # Registry Data: Prefixed Optional NBT per entry (wiki: Java Edition protocol / Registries).
        # If omitted (false), data is sourced from mutually-known packs (we negotiate minecraft:core).
        # Inline NBT only where we provide entry_nbt — biomes need full compounds on the wire.
        self._send_registry_listing(
            codec,
            registry_id="minecraft:damage_type",
            entries=[
                "minecraft:cactus",
                "minecraft:campfire",
                "minecraft:cramming",
                "minecraft:dragon_breath",
                "minecraft:drown",
                "minecraft:dry_out",
                "minecraft:ender_pearl",
                "minecraft:fall",
                "minecraft:fly_into_wall",
                "minecraft:freeze",
                "minecraft:generic",
                "minecraft:generic_kill",
                "minecraft:hot_floor",
                "minecraft:in_fire",
                "minecraft:in_wall",
                "minecraft:lava",
                "minecraft:lightning_bolt",
                "minecraft:magic",
                "minecraft:on_fire",
                "minecraft:out_of_world",
                "minecraft:outside_border",
                "minecraft:stalagmite",
                "minecraft:starve",
                "minecraft:sweet_berry_bush",
                "minecraft:wither",
            ],
        )

        biome_entries = list(FULL_BIOME_ENTRIES_1214)
        if len(biome_entries) - 1 > BIOME_ID_MAX:
            raise ValueError(
                "Biome registry would assign IDs outside allowed range "
                f"[{BIOME_ID_MIN}, {BIOME_ID_MAX}]"
            )
        self._chunk_biome_id = biome_entries.index(CHUNK_BIOME_NAME)
        biome_nbt = {name: self._build_biome_registry_nbt(name) for name in biome_entries}
        self._send_registry_listing(
            codec,
            registry_id="minecraft:worldgen/biome",
            entries=biome_entries,
            entry_nbt=biome_nbt,
        )

        self._send_registry_listing(
            codec,
            registry_id="minecraft:dimension_type",
            entries=["minecraft:overworld"],
        )

        # Required by 1.21.4 client to avoid "Registry must be non-empty".
        self._send_registry_listing(
            codec,
            registry_id="minecraft:painting_variant",
            entries=["minecraft:kebab"],
        )
        self._send_registry_listing(
            codec,
            registry_id="minecraft:wolf_variant",
            entries=["minecraft:pale"],
        )

        et_list = entity_type_registry_entries()
        if et_list:
            self._send_registry_listing(
                codec,
                registry_id="minecraft:entity_type",
                entries=list(et_list),
            )

    def _send_registry_listing(
        self,
        codec: PacketCodec,
        registry_id: str,
        entries: list[str],
        entry_nbt: dict[str, bytes] | None = None,
    ) -> None:
        body = bytearray()
        body += codec.write_identifier(registry_id)
        body += codec.write_varint(len(entries))
        for entry_id in entries:
            body += codec.write_identifier(entry_id)
            if entry_nbt and entry_id in entry_nbt:
                body += codec.write_bool(True)
                body += entry_nbt[entry_id]
            else:
                body += codec.write_bool(False)
        codec.send_packet(CONFIG_CB_REGISTRY_DATA, bytes(body))

    def _build_biome_registry_nbt(self, biome_name: str) -> bytes:
        precip = "nether" not in biome_name and biome_name not in {
            "minecraft:the_end",
            "minecraft:the_void",
        }
        has_precipitation = Byte(1 if precip else 0)
        root = Compound(
            {
                "has_precipitation": has_precipitation,
                "temperature": Float(0.8),
                "downfall": Float(0.4 if precip else 0.0),
                "effects": Compound(
                    {
                        "fog_color": Int(12638463),
                        "water_color": Int(4159204),
                        "water_fog_color": Int(329011),
                        "sky_color": Int(8103167),
                    }
                ),
            }
        )
        return self._nbt_to_bytes(root)

    @staticmethod
    def _nbt_to_bytes(root: Compound) -> bytes:
        out = io.BytesIO()
        File(root).write(out, byteorder="big")
        raw = out.getvalue()
        # nbtlib writes file-style NBT: TAG_Compound + rootNameLen(2) + payload.
        # Network NBT for protocol packets uses unnamed root compound.
        if len(raw) >= 3 and raw[0] == 0x0A and raw[1] == 0x00 and raw[2] == 0x00:
            return raw[:1] + raw[3:]
        return raw

    def _send_empty_update_tags(self, codec: PacketCodec) -> None:
        # Best-effort: send 0 registries. If the client requires tags for full vanilla,
        # we'll expand this in later phases.
        codec.send_packet(CONFIG_CB_UPDATE_TAGS, codec.write_varint(0))

    def _drain_configuration_packets(
        self, codec: PacketCodec, player_name: str, limit: int, timeout_s: float
    ) -> None:
        old_timeout = codec.sock.gettimeout()
        codec.sock.settimeout(timeout_s)
        for _ in range(limit):
            try:
                packet_id, payload = codec.recv_packet()
            except Exception:
                break
            logging.info("CFG pre recv from %s: packet_id=0x%02X len=%d", player_name, packet_id, len(payload))
            if packet_id == CONFIG_SB_KNOWN_PACKS:
                self._log_client_known_packs(player_name, payload)
        codec.sock.settimeout(old_timeout)

    def _log_client_known_packs(self, player_name: str, payload: bytes) -> None:
        try:
            stream = io.BytesIO(payload)
            count = PacketCodec.read_varint(stream)
            packs = []
            for _ in range(count):
                ns = PacketCodec.read_string(stream)
                pack_id = PacketCodec.read_string(stream)
                version = PacketCodec.read_string(stream)
                packs.append((ns, pack_id, version))
            logging.info("CFG known packs from %s: %s", player_name, packs)
        except Exception as exc:
            logging.warning("Failed to decode known packs from %s (%s)", player_name, exc)

    @staticmethod
    def _offline_uuid(player_name: str) -> uuid.UUID:
        raw = ("OfflinePlayer:" + player_name).encode("utf-8")
        digest = bytearray(hashlib.md5(raw).digest())
        digest[6] = (digest[6] & 0x0F) | 0x30
        digest[8] = (digest[8] & 0x3F) | 0x80
        return uuid.UUID(bytes=bytes(digest))

    def dump_runtime_config(self) -> dict:
        return asdict(self.config)
