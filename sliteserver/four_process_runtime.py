"""Four-process architecture: optional network child | world | entity | scheduler (main).

By default (**four_process_network_subprocess=False**), TCP **listen/accept runs in the main
process** (same as normal ``serve_forever``), avoiding QueueSocket / multiprocessing-queue stalls
during Login Success / registry bursts (common hang at “Login Start” on Windows).

Set **four_process_network_subprocess=True** to move TCP to a child process (experimental IPC).

- **World process**: tick pulses + pristine chunk column encode jobs.
- **Entity process**: tick pulses + cadence snapshot for future mob AI hooks.

**No backlog**: world/entity tick queues keep only the latest tick id (older slices discarded).
"""

from __future__ import annotations

import itertools
import logging
import multiprocessing
import queue
import signal
import socket
import threading
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from .server import SLiteServer

from .scheduler_process import scheduler_main_entry
from .world_storage import chunk_column_exists_on_disk

log = logging.getLogger("sliteserver.fourproc")

TICK_HZ = 20
TICK_INTERVAL_S = 1.0 / TICK_HZ

# Login/configuration send bursts must not drop bytes or disconnect clients.
# maxsize<=0 => unbounded (multiprocessing.Queue); avoids corrupt framing / stuck "Joining world".
NET_INGRESS_MAX = 0
SCHED_OUT_MAX = 0
WORLD_JOB_QUEUE_MAX = 24
WORLD_RESULT_QUEUE_MAX = 12
WORLD_JOB_BUDGET_PER_WAKE = 8


def _ignore_sigint_in_worker() -> None:
    """Console Ctrl+C should stop the parent only; children exit via ``stop`` event (avoids stuck/tracebacks)."""
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (ValueError, OSError):
        pass


def _emit_latest_tick(q: multiprocessing.Queue, tick_id: int) -> None:
    """Replace queue contents with a single tick id — no piled tick messages."""
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass
    try:
        q.put_nowait(tick_id)
    except Exception:
        pass


def _world_process_main(
    tick_q: multiprocessing.Queue,
    job_q: multiprocessing.Queue,
    result_q: multiprocessing.Queue,
    shared: Any,
    stop: multiprocessing.Event,
) -> None:
    """World slice: latest-only global tick + pristine chunk encodes (see ``pristine_chunk``)."""
    _ignore_sigint_in_worker()
    from sliteserver.biome_constants import BIOME_NAME_TO_ID
    from sliteserver.pristine_chunk import materialize_chunk_column
    from sliteserver.world import FlatWorld

    shared["world_worker_pid"] = multiprocessing.current_process().pid
    fw = FlatWorld()

    while not stop.is_set():
        for _ in range(WORLD_JOB_BUDGET_PER_WAKE):
            try:
                job = job_q.get_nowait()
            except queue.Empty:
                break
            if not isinstance(job, tuple) or len(job) < 7 or job[0] != "col":
                continue
            _, seq, cx, cz, wmin, wh, cbio = job[:7]
            try:
                raw, ws = materialize_chunk_column(fw, int(cx), int(cz), int(wmin), int(wh), int(cbio), BIOME_NAME_TO_ID)
                try:
                    result_q.put_nowait(("col", int(seq), int(cx), int(cz), raw, ws))
                except queue.Full:
                    try:
                        shared["drops_world_result"] = int(shared.get("drops_world_result", 0)) + 1
                    except Exception:
                        pass
            except Exception as exc:
                log.warning("World worker encode failed (%s,%s): %s", cx, cz, exc)

        try:
            tick_id = tick_q.get(timeout=0.12)
        except queue.Empty:
            continue
        except KeyboardInterrupt:
            break
        while True:
            try:
                tick_id = tick_q.get_nowait()
            except queue.Empty:
                break
        try:
            shared["world_last_tick"] = int(tick_id)
            shared["world_ticks_applied"] = int(shared.get("world_ticks_applied", 0)) + 1
        except Exception:
            pass


def _entity_process_main(
    tick_q: multiprocessing.Queue,
    shared: Any,
    stop: multiprocessing.Event,
) -> None:
    """Entity slice: cadence + counters for future mob AI / spawn / collision offload."""
    _ignore_sigint_in_worker()
    shared["entity_worker_pid"] = multiprocessing.current_process().pid
    while not stop.is_set():
        try:
            tick_id = tick_q.get(timeout=0.25)
        except queue.Empty:
            continue
        except KeyboardInterrupt:
            break
        while True:
            try:
                tick_id = tick_q.get_nowait()
            except queue.Empty:
                break
        try:
            tid = int(tick_id)
            shared["entity_last_tick"] = tid
            shared["entity_tick_phase"] = tid % 20
            shared["entity_ticks_applied"] = int(shared.get("entity_ticks_applied", 0)) + 1
        except Exception:
            pass


def _network_process_main(
    cfg_host: str,
    cfg_port: int,
    net_to_sched: multiprocessing.Queue,
    sched_to_net: multiprocessing.Queue,
    shared: Any,
    stop: multiprocessing.Event,
) -> None:
    """Owns the listening socket; forwards raw TCP bytes to the scheduler process."""
    _ignore_sigint_in_worker()
    shared["network_worker_pid"] = multiprocessing.current_process().pid
    clients: dict[int, socket.socket] = {}
    next_cid = 1
    lock = threading.Lock()

    def recv_loop(cid: int, conn: socket.socket) -> None:
        try:
            while not stop.is_set():
                try:
                    chunk = conn.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                try:
                    net_to_sched.put_nowait(("data", cid, chunk))
                except queue.Full:
                    try:
                        shared["drops_net_in"] = int(shared.get("drops_net_in", 0)) + 1
                    except Exception:
                        pass
        finally:
            try:
                net_to_sched.put_nowait(("close", cid))
            except queue.Full:
                pass
            with lock:
                clients.pop(cid, None)
            try:
                conn.close()
            except OSError:
                pass

    def outbound_loop() -> None:
        while not stop.is_set():
            try:
                item = sched_to_net.get(timeout=0.2)
            except queue.Empty:
                continue
            while True:
                if not isinstance(item, tuple) or len(item) != 2:
                    break
                cid, payload = item
                if isinstance(payload, (bytes, bytearray)):
                    with lock:
                        s = clients.get(cid)
                    if s is not None:
                        try:
                            s.sendall(payload)
                        except OSError:
                            pass
                try:
                    item = sched_to_net.get_nowait()
                except queue.Empty:
                    break

    threading.Thread(target=outbound_loop, name="net-out", daemon=True).start()

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.settimeout(1.0)
    try:
        listener.bind((cfg_host, cfg_port))
        listener.listen()
    except OSError as exc:
        log.error("Network process bind failed: %s", exc)
        return

    log.info("Four-process network bind %s:%s (pid=%s)", cfg_host, cfg_port, shared.get("network_worker_pid"))

    while not stop.is_set():
        try:
            conn, addr = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        cid = next_cid
        next_cid += 1
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        with lock:
            clients[cid] = conn
        try:
            net_to_sched.put_nowait(("open", cid, addr))
        except queue.Full:
            try:
                shared["drops_net_open"] = int(shared.get("drops_net_open", 0)) + 1
            except Exception:
                pass
            try:
                conn.close()
            except OSError:
                pass
            continue
        threading.Thread(
            target=recv_loop,
            args=(cid, conn),
            name=f"net-in-{cid}",
            daemon=True,
        ).start()

    try:
        listener.close()
    except OSError:
        pass
    with lock:
        for s in list(clients.values()):
            try:
                s.close()
            except OSError:
                pass
        clients.clear()


class QueueSocket:
    """Socket-like byte stream backed by queues (scheduler-side); ``PacketCodec`` compatible."""

    __slots__ = ("_cid", "_out_q", "_in_q", "_buf", "_closed", "_timeout")

    def __init__(self, cid: int, outbound: multiprocessing.Queue) -> None:
        self._cid = cid
        self._out_q = outbound
        self._in_q: queue.Queue = queue.Queue()
        self._buf = bytearray()
        self._closed = False
        self._timeout: float | None = None

    def setsockopt(self, *_args: Any, **_kwargs: Any) -> None:
        return

    def settimeout(self, value: float | None) -> None:
        self._timeout = value

    def feed(self, data: bytes) -> None:
        if data and not self._closed:
            self._in_q.put(data)

    def recv(self, n: int) -> bytes:
        while len(self._buf) < n:
            if self._closed:
                raise ConnectionError("Connection closed")
            try:
                chunk = self._in_q.get(timeout=0.2 if self._timeout else 30.0)
            except queue.Empty:
                continue
            if chunk is None:
                self._closed = True
                raise ConnectionError("Connection closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def sendall(self, data: bytes) -> None:
        if self._closed:
            raise BrokenPipeError()
        try:
            self._out_q.put_nowait((self._cid, bytes(data)))
        except queue.Full:
            raise BrokenPipeError("scheduler outbound queue full (drop policy: disconnect)") from None

    def shutdown(self, _how: int = 0) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        try:
            self._in_q.put_nowait(None)
        except queue.Full:
            pass


class FourProcessCluster:
    """Starts network / world / entity children; router thread + strict 20 Hz tick in the main process."""

    def __init__(self, config: Any) -> None:
        self._config = config
        self._ctx = multiprocessing.get_context("spawn")
        self._stop = self._ctx.Event()
        self._manager: Optional[multiprocessing.managers.SyncManager] = None
        self._shared: Any = None
        self._net_to_sched: Optional[multiprocessing.Queue] = None
        self._sched_to_net: Optional[multiprocessing.Queue] = None
        self._world_tick_q: Optional[multiprocessing.Queue] = None
        self._entity_tick_q: Optional[multiprocessing.Queue] = None
        self._net_proc: Optional[multiprocessing.Process] = None
        self._world_proc: Optional[multiprocessing.Process] = None
        self._entity_proc: Optional[multiprocessing.Process] = None
        self._router_thread: Optional[threading.Thread] = None
        self._server: Optional[SLiteServer] = None
        self._pending: dict[int, deque[bytes]] = defaultdict(lambda: deque(maxlen=512))
        self._feeders: dict[int, QueueSocket] = {}
        self._pending_lock = threading.Lock()
        self._gone = False
        self._tick_thread: Optional[threading.Thread] = None
        self._world_job_q: Optional[multiprocessing.Queue] = None
        self._world_result_q: Optional[multiprocessing.Queue] = None
        self._merger_thread: Optional[threading.Thread] = None
        self._prefetch_lock = threading.Lock()
        self._prefetch_pending: set[tuple[int, int]] = set()
        self._job_seq = itertools.count(1)
        self._network_subprocess = False
        self._sched_cmd_q: Optional[multiprocessing.Queue] = None
        self._sched_out_q: Optional[multiprocessing.Queue] = None
        self._sched_proc: Optional[multiprocessing.Process] = None

    def attach_server(self, server: SLiteServer) -> None:
        self._server = server

    def start(self, *, network_subprocess: bool = False) -> None:
        cfg = self._config
        self._network_subprocess = network_subprocess
        self._manager = self._ctx.Manager()
        self._shared = self._manager.dict()
        self._shared.update(
            {
                "global_tick": 0,
                "scheduler_pid": None,
                "network_worker_pid": None,
                "world_worker_pid": None,
                "entity_worker_pid": None,
                "drops_net_in": 0,
                "drops_net_open": 0,
                "world_last_tick": 0,
                "entity_last_tick": 0,
                "world_ticks_applied": 0,
                "entity_ticks_applied": 0,
                "scheduler_skew_ms": 0.0,
                "last_tick_wall": 0.0,
                "drops_world_job": 0,
                "drops_world_result": 0,
                "world_chunks_encoded": 0,
                "entity_tick_phase": 0,
            }
        )

        if network_subprocess:
            self._net_to_sched = self._ctx.Queue(maxsize=NET_INGRESS_MAX)
            self._sched_to_net = self._ctx.Queue(maxsize=SCHED_OUT_MAX)
        else:
            self._net_to_sched = None
            self._sched_to_net = None
        self._world_tick_q = self._ctx.Queue(maxsize=1)
        self._entity_tick_q = self._ctx.Queue(maxsize=1)
        self._world_job_q = self._ctx.Queue(maxsize=WORLD_JOB_QUEUE_MAX)
        self._world_result_q = self._ctx.Queue(maxsize=WORLD_RESULT_QUEUE_MAX)

        self._stop.clear()

        self._world_proc = self._ctx.Process(
            target=_world_process_main,
            args=(self._world_tick_q, self._world_job_q, self._world_result_q, self._shared, self._stop),
            name="sliteserver-world",
            daemon=True,
        )
        self._entity_proc = self._ctx.Process(
            target=_entity_process_main,
            args=(self._entity_tick_q, self._shared, self._stop),
            name="sliteserver-entity",
            daemon=True,
        )
        if network_subprocess:
            self._net_proc = self._ctx.Process(
                target=_network_process_main,
                args=(cfg.host, cfg.port, self._net_to_sched, self._sched_to_net, self._shared, self._stop),
                name="sliteserver-network",
                daemon=True,
            )
        else:
            self._net_proc = None

        self._world_proc.start()
        self._entity_proc.start()
        if self._net_proc is not None:
            self._net_proc.start()

        srv = self._server
        use_sched = bool(srv is not None and getattr(srv.config, "scheduler_main_process", False))
        if use_sched:
            self._sched_cmd_q = self._ctx.Queue(maxsize=0)
            self._sched_out_q = self._ctx.Queue(maxsize=0)
            self._sched_proc = self._ctx.Process(
                target=scheduler_main_entry,
                args=(
                    self._world_tick_q,
                    self._entity_tick_q,
                    self._shared,
                    self._stop,
                    self._sched_cmd_q,
                    self._sched_out_q,
                    int(srv._world_min_y),
                    int(srv._world_height),
                    int(srv._chunk_biome_id),
                    max(1, int(getattr(srv.config, "scheduler_min_encode_workers", 5))),
                    max(1, int(getattr(srv.config, "scheduler_max_encode_workers", 12))),
                    str(getattr(srv.config, "log_level", "INFO")),
                ),
                name="sliteserver-scheduler-main",
                # Must not be daemon: daemon processes cannot spawn chunk-encode worker children (Python 3.8+).
                daemon=False,
            )
            self._sched_proc.start()
            log.info("Scheduler process started pid=%s (logger scheduler.main)", self._sched_proc.pid)
        else:
            self._sched_cmd_q = None
            self._sched_out_q = None
            self._sched_proc = None

        if network_subprocess:
            self._router_thread = threading.Thread(target=self._router_loop, name="sliteserver-ipc-router", daemon=True)
            self._router_thread.start()
        else:
            self._router_thread = None
            try:
                self._shared["network_worker_pid"] = "main"
            except Exception:
                pass

        self._merger_thread = threading.Thread(target=self._world_merger_loop, name="sliteserver-world-merge", daemon=True)
        self._merger_thread.start()

        try:
            self._shared["scheduler_pid"] = multiprocessing.current_process().pid
        except Exception:
            pass

        log.info(
            "Four-process cluster up: tcp=%s world pid=%s entity pid=%s scheduler=%s",
            ("subprocess:%s" % self._net_proc.pid) if self._net_proc is not None else "main",
            self._world_proc.pid,
            self._entity_proc.pid,
            ("pid=%s" % self._sched_proc.pid) if self._sched_proc is not None else "thread",
        )

    def _router_loop(self) -> None:
        assert self._net_to_sched is not None
        assert self._sched_to_net is not None
        q_in = self._net_to_sched
        while not self._stop.is_set():
            try:
                msg = q_in.get(timeout=0.25)
            except queue.Empty:
                continue
            if not isinstance(msg, tuple) or not msg:
                continue
            kind = msg[0]
            if kind == "open":
                self._on_open(int(msg[1]), msg[2])
            elif kind == "data":
                self._on_data(int(msg[1]), msg[2])
            elif kind == "close":
                self._on_close(int(msg[1]))

    def _on_open(self, cid: int, addr: Any) -> None:
        server = self._server
        out_q = self._sched_to_net
        if server is None or out_q is None:
            return
        qs = QueueSocket(cid, out_q)
        self._feeders[cid] = qs
        with self._pending_lock:
            pend = self._pending.pop(cid, None)
        if pend:
            for chunk in pend:
                qs.feed(chunk)
        server._client_executor.submit(server._handle_client, qs, addr)

    def _on_data(self, cid: int, chunk: bytes) -> None:
        if cid in self._feeders:
            self._feeders[cid].feed(chunk)
        else:
            with self._pending_lock:
                self._pending[cid].append(chunk)

    def _on_close(self, cid: int) -> None:
        self._feeders.pop(cid, None)
        with self._pending_lock:
            self._pending.pop(cid, None)

    def _world_merger_loop(self) -> None:
        rq = self._world_result_q
        if rq is None:
            return
        while not self._stop.is_set():
            try:
                msg = rq.get(timeout=0.35)
            except queue.Empty:
                continue
            if not isinstance(msg, tuple) or len(msg) < 6 or msg[0] != "col":
                continue
            _, _seq, cx, cz, raw, ws = msg[:6]
            srv = self._server
            key = (int(cx), int(cz))
            if srv is None:
                continue
            try:
                tup_ws = tuple(int(x) for x in ws)
            except Exception:
                tup_ws = tuple(ws) if isinstance(ws, tuple) else tuple(ws)
            with srv._world_lock:
                if srv._world.overrides_affect_chunk(key[0], key[1]):
                    pass
                else:
                    srv._cache_pristine_column(
                        key[0], key[1], bytes(raw), tup_ws, write_disk=True
                    )
            with self._prefetch_lock:
                self._prefetch_pending.discard(key)
            try:
                self._shared["world_chunks_encoded"] = int(self._shared.get("world_chunks_encoded", 0)) + 1
            except Exception:
                pass

    def submit_chunk_sync_batch(self, batch_id: int, keys: list[tuple[int, int]]) -> None:
        """Request placeholder + real encodes for ``keys``; results arrive on ``_sched_out_q``."""
        cq = self._sched_cmd_q
        if cq is None or not keys:
            return
        try:
            cq.put_nowait(("chunk_sync", int(batch_id), list(keys)))
        except Exception as exc:
            log.warning("submit_chunk_sync_batch failed: %s", exc)

    def submit_chunk_prefetch(self, cx: int, cz: int) -> None:
        srv = self._server
        jq = self._world_job_q
        if srv is None or jq is None:
            return
        key = (cx, cz)
        if srv._world.overrides_affect_chunk(cx, cz):
            return
        with srv._world_lock:
            if key in srv._chunk_column_cache:
                return
        if chunk_column_exists_on_disk(srv.world_directory(), cx, cz):
            return
        with self._prefetch_lock:
            if key in self._prefetch_pending:
                return
            self._prefetch_pending.add(key)
        seq = next(self._job_seq)
        try:
            jq.put_nowait(
                (
                    "col",
                    seq,
                    cx,
                    cz,
                    srv._world_min_y,
                    srv._world_height,
                    srv._chunk_biome_id,
                )
            )
        except queue.Full:
            with self._prefetch_lock:
                self._prefetch_pending.discard(key)
            try:
                self._shared["drops_world_job"] = int(self._shared.get("drops_world_job", 0)) + 1
            except Exception:
                pass

    def shutdown(self) -> None:
        if self._gone:
            return
        self._gone = True
        self._stop.set()
        cq = self._sched_cmd_q
        if cq is not None:
            try:
                cq.put_nowait(("shutdown",))
            except Exception:
                pass
        sp = self._sched_proc
        if sp is not None:
            sp.join(timeout=6.0)
            if sp.is_alive():
                sp.terminate()
                sp.join(timeout=2.0)
            self._sched_proc = None
        self._sched_cmd_q = None
        self._sched_out_q = None
        tt = self._tick_thread
        if tt is not None:
            tt.join(timeout=6.0)
            self._tick_thread = None
        if self._router_thread is not None:
            self._router_thread.join(timeout=3.0)
            self._router_thread = None
        if self._merger_thread is not None:
            self._merger_thread.join(timeout=4.0)
            self._merger_thread = None
        for p in (self._net_proc, self._world_proc, self._entity_proc):
            if p is not None:
                p.join(timeout=5.0)
                if p.is_alive():
                    p.terminate()
                    p.join(timeout=2.0)
        self._net_proc = None
        self._world_proc = None
        self._entity_proc = None
        if self._manager is not None:
            try:
                self._manager.shutdown()
            except Exception as exc:
                log.debug("manager shutdown: %s", exc)
            self._manager = None
        self._shared = None
        log.info("Four-process cluster stopped")

    def tick_scheduler_loop(self) -> None:
        """Run on main thread: strict 20 Hz ``global_tick``, pulse world/entity (latest-only)."""
        server = self._server
        shared = self._shared
        wtq = self._world_tick_q
        etq = self._entity_tick_q
        if server is None or shared is None or wtq is None or etq is None:
            return

        next_fire = time.perf_counter()
        tick_id = int(shared.get("global_tick", 0))

        while not server._stop_event.is_set() and not self._stop.is_set():
            now = time.perf_counter()
            if now >= next_fire:
                tick_id += 1
                wall = time.time()
                try:
                    shared["global_tick"] = tick_id
                    shared["last_tick_wall"] = wall
                    skew_ms = max(0.0, (now - next_fire) * 1000.0)
                    shared["scheduler_skew_ms"] = round(skew_ms, 3)
                except Exception:
                    pass

                _emit_latest_tick(wtq, tick_id)
                _emit_latest_tick(etq, tick_id)

                # Catch up without emitting stacked ticks: snap schedule to “next slice from now”.
                next_fire += TICK_INTERVAL_S
                if now > next_fire:
                    next_fire = now + TICK_INTERVAL_S
            else:
                time.sleep(min(0.001, next_fire - now))


def run_four_process_server(server: SLiteServer) -> None:
    """Entry from ``run.py``: world/entity subprocesses + scheduler; TCP usually on main thread."""
    root_log = logging.getLogger()
    lvl = getattr(logging, server.config.log_level.upper(), logging.INFO)
    root_log.setLevel(lvl)

    cluster = FourProcessCluster(server.config)
    cluster.attach_server(server)
    use_net_sub = bool(getattr(server.config, "four_process_network_subprocess", False))
    cluster.start(network_subprocess=use_net_sub)

    setattr(server, "_four_cluster", cluster)

    if not bool(getattr(server.config, "scheduler_main_process", False)):
        sched_thread = threading.Thread(
            target=cluster.tick_scheduler_loop, name="sliteserver-20hz", daemon=True
        )
        cluster._tick_thread = sched_thread
        sched_thread.start()
    else:
        cluster._tick_thread = None

    server._ensure_scheduler_chunk_out_drainer()

    try:
        if not use_net_sub:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                server._server_socket = sock
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.settimeout(1.0)
                sock.bind((server.config.host, server.config.port))
                sock.listen()
                log.info(
                    "Four-process: TCP on main — listening %s:%s | chunk streaming=%s",
                    server.config.host,
                    server.config.port,
                    server._enable_chunk_packet,
                )
                if server.config.pregenerate_spawn:
                    server._prepare_spawn_chunks()
                if server.config.preload_saved_player_chunks:
                    server._preload_saved_player_vicinity_chunks()
                if server.plugin_manager is not None:
                    from sliteserver.plugins.events import ServerStartedEvent
                    from sliteserver.plugins.slp_loader import load_slp_plugins

                    n = load_slp_plugins(server.plugin_manager, server.plugins_directory())
                    if n:
                        log.info("Four-process: registered %d plugin pack(s)", n)
                    server.plugin_manager.enable_all()
                    server.plugin_manager.dispatch(ServerStartedEvent(server=server))
                server._tcp_accept_loop()
        else:
            if server.config.pregenerate_spawn:
                server._prepare_spawn_chunks()
            if server.config.preload_saved_player_chunks:
                server._preload_saved_player_vicinity_chunks()
            if server.plugin_manager is not None:
                from sliteserver.plugins.events import ServerStartedEvent
                from sliteserver.plugins.slp_loader import load_slp_plugins

                n = load_slp_plugins(server.plugin_manager, server.plugins_directory())
                if n:
                    log.info("Four-process: registered %d plugin pack(s)", n)
                server.plugin_manager.enable_all()
                server.plugin_manager.dispatch(ServerStartedEvent(server=server))
            while not server._stop_event.is_set():
                time.sleep(0.5)
    finally:
        cluster.shutdown()
        setattr(server, "_four_cluster", None)
