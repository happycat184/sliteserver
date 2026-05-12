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
