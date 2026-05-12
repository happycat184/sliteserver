# SLiteServer

面向 **Java Edition 1.21.4**（协议 **769**）的轻量 Minecraft 兼容服务端，用 **Python** 实现登录、游戏阶段、区块同步、基础世界与玩法逻辑。目标是在依赖可控的前提下提供可跑、可改、可扩展的实验性服务器，而非完整复刻原版行为。

## 功能概览

- **协议与资源**：登录、注册表、配方同步、基础 Play 数据包；区块编码与 `minecraft-data` 风格资源配合使用。
- **世界**：程序化地形与柱缓存、磁盘列存储、方块覆盖与部分红石/流体逻辑。
- **玩法**：生存相关（饥饿、伤害等可配置）、方块放置/破坏、物品与容器、演示实体与自然生成（简化规则）、TNT/爆炸与重力方块（含 `falling_block` 实体路径）。
- **插件**：可选 `.slp` 插件包与事件 API（见 `sliteserver/plugins/`）。
- **多进程（可选）**：`four_process_mode` 下将世界/实体等切片到子进程；可配合独立 **调度进程**（`scheduler.main` 日志）与占位柱 → 真实柱的异步区块管线（见 `scheduler_process.py`、`four_process_runtime.py`）。

## 运行要求

- **Python 3.8+**（开发与测试常用 3.8/3.10+）
- 安装项目所需第三方库（例如 `nbtlib`；具体以你环境中的 `pip` 安装为准）

## 快速开始

1. 进入本目录（含 `run.py` 与 `server.json` 的目录）。
2. 安装依赖后启动：

```bash
python run.py
```

3. 默认从 **`server.json`** 读取配置（主机、端口、世界目录、`four_process_mode` 等）。与 `run.py` 同级的 `server.json` 可被 `SLiteServer.from_default_config()` 加载。

修改监听地址、视距、是否启用四进程/调度器占位区块等，直接编辑 **`server.json`** 即可。

配置由 `sliteserver/config.py` 的 `ServerConfig.load()` 解析：**未出现的键**使用下列「默认值」列中的内置默认；类型以 JSON 为准（布尔、整数、浮点、字符串、数组、`null`）。

### 网络与协议展示

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `host` | string | `"0.0.0.0"` | 监听地址。 |
| `port` | int | `25565` | 监听端口。 |
| `motd` | string | `"SLiteServer"` | 列表 MOTD（展示用）。 |
| `max_players` | int | `20` | 最大玩家数（握手阶段展示）。 |
| `online_mode` | bool | `false` | 是否在线验证（当前实现多为展示/占位）。 |
| `compression_threshold` | int | `256` | 网络包压缩阈值（字节）；小于等于 0 可关闭压缩（视实现而定）。 |
| `version_name` | string | `"1.21.4"` | 协议展示用版本名。 |
| `protocol_version` | int | `769` | 协议版本号（Java 1.21.4）。 |
| `favicon` | string | `""` | 服务器图标路径或数据（空则不发）。 |

### 区块与视距

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enable_chunk_packets` | bool | `false` | 是否向客户端发送 `MAP_CHUNK` 等区块流。 |
| `view_distance` | int | `6` | 玩家视距（区块半径，会参与同步范围）。 |

### 日志与调试

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `log_level` | string | `"INFO"` | 根日志级别（如 `DEBUG` / `INFO` / `WARNING`）。 |
| `log_block_updates` | bool | `true` | 是否记录方块变更日志。 |
| `log_play_packets` | bool | `false` | 是否记录 Play 阶段 SB 包调试日志。 |
| `log_redstone_detail` | bool | `false` | 红石相关详细日志。 |
| `log_neighbor_notifies` | bool | `false` | 邻居通知类详细日志。 |
| `validate_chunk_encoding` | bool | `false` | 为 `true` 时对每次发送的区块数据做二次编码校验（调试，开销大）。 |

### 世界目录与预生成

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `world_dir` | string | `"world"` | 世界数据目录（相对 `server.json` 所在目录，除非写绝对路径）。 |
| `pregenerate_spawn` | bool | `true` | 启动时预生成原点周围出生区柱并缓存/落盘。 |
| `preload_saved_player_chunks` | bool | `true` | 根据 `playerdata` 中保存位置预加载附近柱。 |
| `spawn_radius_chunks` | int \| null | `null` | 预生成半径（以区块为单位）；`null` 表示使用 `view_distance`。 |

### 主循环与移动限流

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `tick_time_ms` | int | `50` | 目标 tick 时长参考，用于「跟不上」类日志等。 |
| `max_game_packets_per_tick` | int | `128` | 每轮游戏循环最多处理的合并后 SB 包数量，超出部分延后。 |
| `movement_burst_enabled` | bool | `true` | 是否启用移动包滑动窗口限流。 |
| `movement_burst_window_sec` | float | `1.0` | 滑动窗口长度（秒）。 |
| `movement_burst_max_per_window` | int | `120` | 窗口内允许的最大移动类包数量。 |
| `movement_burst_keep_tail` | int | `4` | 超限后每段连续移动爆发保留的尾部包数量。 |
| `movement_burst_sync_client` | bool | `true` | 丢弃爆发包后是否向客户端同步权威位置。 |
| `movement_burst_sync_cooldown_sec` | float | `0.15` | 客户端位置同步最小间隔（秒）。 |
| `cant_keep_up_log_cooldown_sec` | float | `5.0` | 同一玩家「跟不上」日志最小间隔（秒）。 |

### 方块实体与持久化

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `record_block_entity_nbt` | bool | `true` | 是否将方块实体 NBT 变更记入审计 JSONL。 |
| `block_entity_audit_file` | string | `"block_entity_audit.jsonl"` | 审计文件名（位于 `world_dir` 下）。 |
| `persist_generated_chunks` | bool | `true` | 是否将新生成的程序化柱写入 `world_dir/chunks`。 |
| `persist_player_data` | bool | `true` | 是否在 `world_dir/playerdata/<uuid>.dat` 持久化玩家数据。 |

### 流体与游戏模式

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `fluid_flow` | bool | `true` | 是否在挖/放方块后做简化水/岩浆蔓延（非完整流体物理）。 |
| `default_gamemode` | string | `"survival"` | 进服默认模式：`survival` / `creative` / `adventure` / `spectator`（非法值会回落为 `survival`）。 |
| `hardcore` | bool | `false` | 登录包中的硬核标志（不等同于完整硬核规则）。 |

### 演示实体

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `demo_spawn_entity` | bool | `false` | 进服是否在玩家附近生成演示生物。 |
| `demo_entity_type` | string | `"pig"` | 演示用实体短名（如 `pig`，对应 `minecraft:pig`）。 |
| `demo_entity_types` | string[] | `[]` | 非空时覆盖 `demo_entity_type`，按列表生成多种演示实体。 |

### 生存机制与掉落

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `survival_mechanics` | bool | `true` | 生存/冒险下是否启用饥饿与消耗等（创造/旁观跳过饥饿）。 |
| `invulnerability_seconds` | float | `0.5` | 受伤后无敌帧时长（秒）。 |
| `exhaustion_passive_per_sec` | float | `0.05` | 每秒被动消耗积累。 |
| `exhaustion_sprint_per_sec` | float | `0.6` | 冲刺时每秒额外消耗积累。 |
| `block_item_drops` | bool | `true` | 挖方块是否按数据生成物品掉落。 |
| `mob_death_drops` | bool | `true` | 击杀服务端跟踪的生物是否掉落战利品（简化）。 |
| `mob_wander_speed` | float | `0.35` | 演示生物游走速度（方块/秒）。 |

### 命令、种子与难度

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enable_commands` | bool | `true` | 是否启用斜杠命令（如 `/help`、`/tp`）。 |
| `sync_recipes` | bool | `true` | 是否向客户端同步配方书数据。 |
| `level_seed` | string | `"0"` | `/seed` 等展示用种子字符串（世界生成未必完全绑定该值）。 |
| `difficulty` | string | `"normal"` | 难度：`peaceful` / `easy` / `normal` / `hard`（非法值会规范为 `normal`）。 |

### 昼夜与自然生成

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `natural_day_cycle` | bool | `true` | 是否按真实时间推进 `day_time` / `world_age`（约 20 tick/s）。 |
| `natural_mob_spawning` | bool | `true` | 是否尝试简化的自然刷怪（生物上限与间隔见下）。 |
| `mob_spawn_creature_interval_sec` | float | `20.0` | 友好生物刷怪尝试间隔（秒）。 |
| `mob_spawn_monster_interval_sec` | float | `2.5` | 敌对生物刷怪尝试间隔（秒）。 |
| `mob_cap_creature` | int | `10` | 每玩家附近友好生物上限（简化）。 |
| `mob_cap_monster` | int | `28` | 每玩家附近敌对生物上限（简化）。 |

### 多进程与调度器

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enable_multiprocessing` | bool | `false` | 是否启用可选的多进程指标/演示 IPC（见 `multiprocess_runtime.py`）。 |
| `four_process_mode` | bool | `false` | 为 `true` 时由 `run.py` 走 `run_four_process_server`：世界/实体等子进程 + 主进程 TCP（默认）。 |
| `four_process_network_subprocess` | bool | `false` | 为 `true` 时把监听套接字放到子进程（实验性，Windows 上易与队列 IPC 产生问题；默认建议 `false`）。 |
| `scheduler_main_process` | bool | `false` | 在 `four_process_mode` 下为 `true` 时，用**独立进程**跑 20 Hz tick（日志名 `scheduler.main`），并可承载区块编码 worker；**不能**与「调度进程为 daemon」的旧假设混用（见实现）。 |
| `scheduler_chunk_placeholder_pipeline` | bool | `false` | 为 `true` 且调度器启用时：先对未就绪柱发全空气占位 `MAP_CHUNK`，异步完成后再发真实柱；并配合服务端对玩家位置的门控与拉回。 |
| `scheduler_min_encode_workers` | int | `5` | 调度进程内最少常驻的区块编码子进程数量。 |
| `scheduler_max_encode_workers` | int | `12` | 调度进程内区块编码子进程数量上限（负载高时扩容）。 |

### 插件

| 键 | 类型 | 默认值 | 说明 |
|----|------|--------|------|
| `enable_plugins` | bool | `false` | 是否从 `plugins_dir` 加载 `.slp` 插件包。 |
| `plugins_dir` | string | `"plugins"` | 插件目录（相对 `server.json` 所在目录，除非写绝对路径）。 |

以上默认值与 `ServerConfig.load()` 中 `data.get(..., 默认)` 一致；仓库内自带的 `server.json` 可能覆盖其中一部分以便本地开发。

## 目录结构（摘要）

| 路径 | 说明 |
|------|------|
| `run.py` | 入口：根据配置选择单进程 `serve_forever` 或 `run_four_process_server` |
| `server.json` | 服务端主配置 |
| `sliteserver/server.py` | 核心服务器、会话、区块与游戏循环 |
| `sliteserver/config.py` | 配置模型与加载 |
| `sliteserver/world.py` / `terrain_gen.py` | 世界与地形 |
| `sliteserver/pristine_chunk.py` | 区块列编码（含空气占位柱等） |
| `sliteserver/four_process_runtime.py` | 四进程/网络子进程与集群生命周期 |
| `sliteserver/scheduler_process.py` | 独立调度进程（tick + 可选编码 worker 池） |
| `sliteserver/plugins/` | 插件管理器、事件与游戏 API |
| `world/` | 默认世界数据目录（可由 `server.json` 的 `world_dir` 指定） |

## 说明与边界

- 行为与性能与 **原版服务端** 不对标；适合联机原型、协议学习、插件与管线实验。
- 在线验证、完整反作弊、全量游戏规则等未作为目标实现。
- Windows 下多进程使用 `spawn` 上下文；调整子进程数量时请留意机器资源与队列背压。

## 许可证

见仓库内 `LICENSE`（若根目录与 `sliteserver` 包内均有，以实际分发为准）。
