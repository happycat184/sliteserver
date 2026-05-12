from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

_VALID_GAMEMODES = frozenset({"survival", "creative", "adventure", "spectator"})

_VALID_DIFFICULTY = frozenset({"peaceful", "easy", "normal", "hard"})


def _norm_gamemode(raw: str) -> str:
    g = raw.strip().lower()
    return g if g in _VALID_GAMEMODES else "survival"


def _norm_difficulty(raw: str) -> str:
    d = raw.strip().lower()
    return d if d in _VALID_DIFFICULTY else "normal"


@dataclass
class ServerConfig:
    host: str
    port: int
    motd: str
    max_players: int
    online_mode: bool
    compression_threshold: int
    version_name: str
    protocol_version: int
    favicon: str
    enable_chunk_packets: bool
    view_distance: int
    log_level: str
    log_block_updates: bool
    log_play_packets: bool
    log_redstone_detail: bool
    log_neighbor_notifies: bool
    # When True, each chunk is encoded twice per send (debug); keep False for low latency.
    validate_chunk_encoding: bool
    # Directory for spawn chunk cache (relative to server.json parent unless absolute).
    world_dir: str
    # On startup, fill spawn_chunks/ for [-r..r]² around origin; join uses cache first.
    pregenerate_spawn: bool
    # After spawn prep (if any), preload columns around each saved login position (playerdata Pos).
    preload_saved_player_chunks: bool
    # Chunk radius from (0,0); None means use view_distance.
    spawn_radius_chunks: int | None
    # Target tick length for MSPT warnings (play game loop iteration vs processing time).
    tick_time_ms: int
    # Cap merged SB packets handled per game-loop iteration (rest deferred with stash).
    max_game_packets_per_tick: int
    # Sliding window: if movement SB packets in window exceed max, keep only last ``movement_burst_keep_tail`` per run.
    movement_burst_enabled: bool
    movement_burst_window_sec: float
    movement_burst_max_per_window: int
    movement_burst_keep_tail: int
    movement_burst_sync_client: bool
    movement_burst_sync_cooldown_sec: float
    # Minimum seconds between repeated Can't keep up logs per player.
    cant_keep_up_log_cooldown_sec: float
    # Append block-entity NBT changes to world_dir / block_entity_audit_file (JSONL).
    record_block_entity_nbt: bool
    # JSONL file name (under world_dir) for /blocknbt merge|clear|get audit records.
    block_entity_audit_file: str
    # When True, pristine columns are written to world_dir/chunks after generation (not only spawn).
    persist_generated_chunks: bool
    # When True, player inventory / stats / pose persist under world_dir/playerdata/<uuid>.dat (gzip NBT).
    persist_player_data: bool
    # Simple distance-limited water/lava spread after place/dig (not full vanilla physics).
    fluid_flow: bool
    # Join game mode: survival | creative | adventure | spectator (login packet gamemode byte).
    default_gamemode: str
    # Hardcore (single-life): login packet flag; does not add vanilla hardcore mechanics alone.
    hardcore: bool
    # After login, spawn one passive mob for smoke-testing spawn_entity + registry (not vanilla AI).
    demo_spawn_entity: bool
    # Short entity id from minecraft-data ``entities.json`` (e.g. ``pig``).
    demo_entity_type: str
    # Login demo spawns: overrides ``demo_entity_type`` when non-empty (same offsets / AI).
    demo_entity_types: tuple[str, ...]
    # Survival-like hunger / exhaustion (survival + adventure); spectator/creative skip hunger drain.
    survival_mechanics: bool
    # Seconds after taking damage before damage applies again (survival-like i-frames).
    invulnerability_seconds: float
    # Exhaustion accumulation per second (idle); sprint adds ``exhaustion_sprint_per_sec``.
    exhaustion_passive_per_sec: float
    exhaustion_sprint_per_sec: float
    # True: breaking a block (dig) spawns ``minecraft:item`` entities for mc-data ``drops``.
    block_item_drops: bool
    # True: killing a tracked mob spawns approximate loot (see ``mob_loot.py``).
    mob_death_drops: bool
    # Minimal wander speed for demo mobs (blocks per second).
    mob_wander_speed: float
    # Slash-command parsing and dispatch (``/help``, ``/tp``, …).
    enable_commands: bool
    # Send Prismarine ``recipes.json`` to the client as ``recipe_book_add`` (+ empty ``declare_recipes``).
    sync_recipes: bool
    # Shown by ``/seed``; informational only (world gen may not use this value yet).
    level_seed: str
    # World difficulty (peaceful suppresses hostile natural spawns; mirrors vanilla rule of thumb).
    difficulty: str
    # Advance ``day_time`` / ``world_age`` from real time (~20 ticks/s) so day/night affects spawns.
    natural_day_cycle: bool
    # Wiki-inspired passive / hostile spawn attempts (approximate light & biome tables).
    natural_mob_spawning: bool
    mob_spawn_creature_interval_sec: float
    mob_spawn_monster_interval_sec: float
    mob_cap_creature: int
    mob_cap_monster: int
    # Queue + Pipe + Manager workers for cross-process metrics (see multiprocess_runtime).
    enable_multiprocessing: bool
    # Network | world | entity | scheduler split (see four_process_runtime).
    four_process_mode: bool
    # When four_process_mode: run 20 Hz tick + optional chunk pipeline in a **separate scheduler process**
    # (logger ``scheduler.main``) instead of a daemon thread on the main process.
    scheduler_main_process: bool
    # When True with scheduler_main_process: MAP_CHUNK sends all-air placeholders first, then real columns.
    scheduler_chunk_placeholder_pipeline: bool
    # Minimum / maximum chunk-encode worker processes owned by the scheduler process (default min 5).
    scheduler_min_encode_workers: int
    scheduler_max_encode_workers: int
    # When four_process_mode: if True, run TCP in a child process (QueueSocket IPC; can deadlock on Windows).
    # Default False: listen/accept in the main process (recommended); world+entity stay subprocesses.
    four_process_network_subprocess: bool
    # Load ``*.slp`` ZIP packs from plugins_dir (relative to server.json parent unless absolute).
    enable_plugins: bool
    plugins_dir: str

    @classmethod
    def load(cls, path: Path) -> "ServerConfig":
        data = json.loads(path.read_text(encoding="utf-8"))
        sr = data.get("spawn_radius_chunks")
        demo_types_raw = data.get("demo_entity_types")
        if demo_types_raw is not None and isinstance(demo_types_raw, list):
            demo_entity_types = tuple(
                str(x).strip().lower().replace("minecraft:", "") for x in demo_types_raw if str(x).strip()
            )
        else:
            demo_entity_types = ()
        return cls(
            host=data.get("host", "0.0.0.0"),
            port=int(data.get("port", 25565)),
            motd=str(data.get("motd", "SLiteServer")),
            max_players=int(data.get("max_players", 20)),
            online_mode=bool(data.get("online_mode", False)),
            compression_threshold=int(data.get("compression_threshold", 256)),
            version_name=str(data.get("version_name", "1.21.4")),
            protocol_version=int(data.get("protocol_version", 769)),
            favicon=str(data.get("favicon", "")),
            enable_chunk_packets=bool(data.get("enable_chunk_packets", False)),
            view_distance=int(data.get("view_distance", 6)),
            log_level=str(data.get("log_level", "INFO")),
            log_block_updates=bool(data.get("log_block_updates", True)),
            log_play_packets=bool(data.get("log_play_packets", False)),
            log_redstone_detail=bool(data.get("log_redstone_detail", False)),
            log_neighbor_notifies=bool(data.get("log_neighbor_notifies", False)),
            validate_chunk_encoding=bool(data.get("validate_chunk_encoding", False)),
            world_dir=str(data.get("world_dir", "world")),
            pregenerate_spawn=bool(data.get("pregenerate_spawn", True)),
            preload_saved_player_chunks=bool(data.get("preload_saved_player_chunks", True)),
            spawn_radius_chunks=int(sr) if sr is not None else None,
            tick_time_ms=int(data.get("tick_time_ms", 50)),
            max_game_packets_per_tick=int(data.get("max_game_packets_per_tick", 128)),
            movement_burst_enabled=bool(data.get("movement_burst_enabled", True)),
            movement_burst_window_sec=float(data.get("movement_burst_window_sec", 1.0)),
            movement_burst_max_per_window=int(data.get("movement_burst_max_per_window", 120)),
            movement_burst_keep_tail=int(data.get("movement_burst_keep_tail", 4)),
            movement_burst_sync_client=bool(data.get("movement_burst_sync_client", True)),
            movement_burst_sync_cooldown_sec=float(data.get("movement_burst_sync_cooldown_sec", 0.15)),
            cant_keep_up_log_cooldown_sec=float(data.get("cant_keep_up_log_cooldown_sec", 5.0)),
            record_block_entity_nbt=bool(data.get("record_block_entity_nbt", True)),
            block_entity_audit_file=str(data.get("block_entity_audit_file", "block_entity_audit.jsonl")),
            persist_generated_chunks=bool(data.get("persist_generated_chunks", True)),
            persist_player_data=bool(data.get("persist_player_data", True)),
            fluid_flow=bool(data.get("fluid_flow", True)),
            default_gamemode=_norm_gamemode(str(data.get("default_gamemode", "survival"))),
            hardcore=bool(data.get("hardcore", False)),
            demo_spawn_entity=bool(data.get("demo_spawn_entity", False)),
            demo_entity_type=str(data.get("demo_entity_type", "pig")).strip().lower(),
            demo_entity_types=demo_entity_types,
            survival_mechanics=bool(data.get("survival_mechanics", True)),
            invulnerability_seconds=float(data.get("invulnerability_seconds", 0.5)),
            exhaustion_passive_per_sec=float(data.get("exhaustion_passive_per_sec", 0.05)),
            exhaustion_sprint_per_sec=float(data.get("exhaustion_sprint_per_sec", 0.6)),
            block_item_drops=bool(data.get("block_item_drops", True)),
            mob_death_drops=bool(data.get("mob_death_drops", True)),
            mob_wander_speed=float(data.get("mob_wander_speed", 0.35)),
            enable_commands=bool(data.get("enable_commands", True)),
            sync_recipes=bool(data.get("sync_recipes", True)),
            level_seed=str(data.get("level_seed", "0")),
            difficulty=_norm_difficulty(str(data.get("difficulty", "normal"))),
            natural_day_cycle=bool(data.get("natural_day_cycle", True)),
            natural_mob_spawning=bool(data.get("natural_mob_spawning", True)),
            mob_spawn_creature_interval_sec=float(data.get("mob_spawn_creature_interval_sec", 20.0)),
            mob_spawn_monster_interval_sec=float(data.get("mob_spawn_monster_interval_sec", 2.5)),
            mob_cap_creature=int(data.get("mob_cap_creature", 10)),
            mob_cap_monster=int(data.get("mob_cap_monster", 28)),
            enable_multiprocessing=bool(data.get("enable_multiprocessing", False)),
            four_process_mode=bool(data.get("four_process_mode", False)),
            scheduler_main_process=bool(data.get("scheduler_main_process", False)),
            scheduler_chunk_placeholder_pipeline=bool(data.get("scheduler_chunk_placeholder_pipeline", False)),
            scheduler_min_encode_workers=int(data.get("scheduler_min_encode_workers", 5)),
            scheduler_max_encode_workers=int(data.get("scheduler_max_encode_workers", 12)),
            four_process_network_subprocess=bool(data.get("four_process_network_subprocess", False)),
            enable_plugins=bool(data.get("enable_plugins", False)),
            plugins_dir=str(data.get("plugins_dir", "plugins")),
        )
