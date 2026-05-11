"""Optional multi-process helpers: Queue, Pipe, and Manager-based shared state.

Main process owns the Minecraft server; child processes handle IPC demos / aggregation.
Uses ``spawn`` so workers behave consistently on Windows.

- ``multiprocessing.Manager().dict()`` — shared metrics visible from all processes.
- ``multiprocessing.Queue`` — main pushes tick samples / notes; queue worker aggregates.
- ``multiprocessing.Pipe`` — duplex ping/pong between main (bridge thread) and pipe worker.
"""

from __future__ import annotations

import logging
import multiprocessing
import threading
import time
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from .server import SLiteServer

log = logging.getLogger("sliteserver.mp")


def _queue_ipc_worker(
    q: multiprocessing.Queue,
    shared: Any,
    stop: multiprocessing.Event,
) -> None:
    """Drain ``Queue`` messages and mirror aggregates into the Manager ``shared`` dict."""
    shared["queue_worker_pid"] = multiprocessing.current_process().pid
    while True:
        try:
            item = q.get(timeout=0.25)
        except Exception:
            if stop.is_set():
                break
            continue
        if item is None:
            break
        if not isinstance(item, tuple) or not item:
            continue
        kind = item[0]
        if kind == "shutdown":
            break
        if kind == "tick_ms" and len(item) >= 2:
            ms = float(item[1])
            shared["last_tick_ms_queue"] = ms
            n = int(shared.get("queue_tick_events", 0))
            shared["queue_tick_events"] = n + 1
        elif kind == "note" and len(item) >= 2:
            shared["queue_last_note"] = str(item[1])


def _pipe_ipc_worker(
    conn: Any,
    shared: Any,
    stop: multiprocessing.Event,
) -> None:
    """Respond to duplex ``Pipe`` RPCs and expose ``pipe_worker_pid`` via Manager dict."""
    shared["pipe_worker_pid"] = multiprocessing.current_process().pid
    while not stop.is_set():
        if conn.poll(0.3):
            try:
                msg = conn.recv()
            except EOFError:
                break
            if msg == "shutdown":
                break
            if isinstance(msg, tuple) and msg and msg[0] == "ping":
                t0 = float(msg[1]) if len(msg) > 1 else time.monotonic()
                players = int(shared.get("players_in_play", 0))
                try:
                    conn.send(("pong", time.monotonic(), t0, players))
                except BrokenPipeError:
                    break
        elif stop.is_set():
            break
    try:
        conn.close()
    except Exception:
        pass


class MPRuntime:
    """Starts Manager + Queue worker process + Pipe worker process; bridge thread pings Pipe."""

    def __init__(self, server: SLiteServer) -> None:
        self._server = server
        self._ctx = multiprocessing.get_context("spawn")
        self._manager: Optional[multiprocessing.managers.SyncManager] = None
        self._shared: Any = None
        self._queue: Optional[multiprocessing.Queue] = None
        self._pipe_parent: Any = None
        self._pipe_child: Any = None
        self._stop = self._ctx.Event()
        self._q_proc: Optional[multiprocessing.Process] = None
        self._p_proc: Optional[multiprocessing.Process] = None
        self._bridge: Optional[threading.Thread] = None

    def start(self) -> None:
        cfg = self._server.config
        self._manager = self._ctx.Manager()
        self._shared = self._manager.dict()
        self._shared.update(
            {
                "host": cfg.host,
                "port": cfg.port,
                "players_in_play": 0,
                "queue_tick_events": 0,
                "last_tick_ms_queue": 0.0,
                "last_tick_ms_main": 0.0,
                "queue_worker_pid": None,
                "pipe_worker_pid": None,
                "last_pipe_rtt_ms": 0.0,
                "queue_last_note": "",
            }
        )
        self._queue = self._ctx.Queue()
        self._pipe_parent, self._pipe_child = self._ctx.Pipe(duplex=True)
        self._stop.clear()

        self._q_proc = self._ctx.Process(
            target=_queue_ipc_worker,
            args=(self._queue, self._shared, self._stop),
            name="sliteserver-queue-ipc",
            daemon=True,
        )
        self._p_proc = self._ctx.Process(
            target=_pipe_ipc_worker,
            args=(self._pipe_child, self._shared, self._stop),
            name="sliteserver-pipe-ipc",
            daemon=True,
        )
        self._q_proc.start()
        self._p_proc.start()

        self._bridge = threading.Thread(target=self._pipe_bridge_loop, name="sliteserver-mp-pipe-bridge", daemon=True)
        self._bridge.start()
        log.info(
            "Multiprocessing IPC: Manager dict | Queue worker pid=%s | Pipe worker pid=%s",
            self._q_proc.pid,
            self._p_proc.pid,
        )

    def _pipe_bridge_loop(self) -> None:
        parent = self._pipe_parent
        if parent is None:
            return
        while not self._stop.is_set():
            time.sleep(1.0)
            if self._stop.is_set():
                break
            try:
                t_send = time.monotonic()
                parent.send(("ping", t_send))
                if parent.poll(0.5):
                    resp = parent.recv()
                    if isinstance(resp, tuple) and resp and resp[0] == "pong":
                        _t1, _t0, _players = resp[1], resp[2], resp[3]
                        rtt_ms = (time.monotonic() - t_send) * 1000.0
                        if self._shared is not None:
                            self._shared["last_pipe_rtt_ms"] = round(rtt_ms, 3)
            except (BrokenPipeError, EOFError, OSError):
                break
            except Exception as exc:
                log.debug("pipe bridge: %s", exc)

    def set_players(self, n: int) -> None:
        if self._shared is not None:
            self._shared["players_in_play"] = int(n)

    def notify_tick_ms(self, elapsed_ms: float) -> None:
        if self._shared is not None:
            self._shared["last_tick_ms_main"] = round(float(elapsed_ms), 3)
        q = self._queue
        if q is not None:
            try:
                q.put(("tick_ms", elapsed_ms))
            except Exception:
                pass

    def shared_snapshot(self) -> dict[str, Any]:
        if self._shared is None:
            return {}
        return dict(self._shared)

    def stop(self) -> None:
        self._stop.set()
        if self._bridge is not None and self._bridge.is_alive():
            self._bridge.join(timeout=2.0)
        parent = self._pipe_parent
        if parent is not None:
            try:
                parent.send("shutdown")
            except Exception:
                pass
            try:
                parent.close()
            except Exception:
                pass
        self._pipe_parent = None
        q = self._queue
        if q is not None:
            try:
                q.put(None)
            except Exception:
                pass
        if self._q_proc is not None:
            self._q_proc.join(timeout=4.0)
            if self._q_proc.is_alive():
                self._q_proc.terminate()
                self._q_proc.join(timeout=2.0)
            self._q_proc = None
        if self._p_proc is not None:
            self._p_proc.join(timeout=4.0)
            if self._p_proc.is_alive():
                self._p_proc.terminate()
                self._p_proc.join(timeout=2.0)
            self._p_proc = None
        if self._manager is not None:
            try:
                self._manager.shutdown()
            except Exception as exc:
                log.debug("manager shutdown: %s", exc)
            self._manager = None
        self._shared = None
        self._queue = None
        log.info("Multiprocessing IPC stopped")
