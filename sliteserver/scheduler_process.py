"""Dedicated **scheduler** OS process (logger ``scheduler.main``).

When ``four_process_mode`` + ``scheduler_main_process`` are enabled, this replaces the
in-process 20 Hz tick thread: pulses world/entity tick queues and manages a **dynamic pool**
of chunk-encode worker processes (minimum ``scheduler_min_encode_workers``, default 5).

Chunk sync pipeline (``scheduler_chunk_placeholder_pipeline``): for each requested column
the scheduler emits an all-air placeholder encode first, then a real ``materialize_chunk_column``
result once a worker finishes — the main process turns those into MAP_CHUNK packets.
"""

from __future__ import annotations

import logging
import multiprocessing
import queue
import signal
import time
from typing import Any

log = logging.getLogger("scheduler.main")

TICK_HZ = 20
TICK_INTERVAL_S = 1.0 / TICK_HZ


def _ignore_sigint_in_worker() -> None:
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (ValueError, OSError):
        pass


def _emit_latest_tick(q: multiprocessing.Queue, tick_id: int) -> None:
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass
    try:
        q.put_nowait(tick_id)
    except Exception:
        pass


def _pool_worker_main(
    job_q: multiprocessing.Queue,
    result_q: multiprocessing.Queue,
    stop: multiprocessing.Event,
    world_min_y: int,
    world_height: int,
    chunk_biome_id: int,
) -> None:
    _ignore_sigint_in_worker()
    from sliteserver.biome_constants import BIOME_NAME_TO_ID
    from sliteserver.pristine_chunk import materialize_chunk_column
    from sliteserver.world import FlatWorld

    fw = FlatWorld()
    while not stop.is_set():
        try:
            job = job_q.get(timeout=0.25)
        except queue.Empty:
            continue
        except (EOFError, OSError):
            break
        if not isinstance(job, tuple) or len(job) < 4 or job[0] != "encode":
            continue
        _, batch_id, cx, cz = job[:4]
        try:
            raw, ws = materialize_chunk_column(
                fw,
                int(cx),
                int(cz),
                int(world_min_y),
                int(world_height),
                int(chunk_biome_id),
                BIOME_NAME_TO_ID,
            )
            result_q.put(("encode_res", int(batch_id), int(cx), int(cz), bytes(raw), tuple(int(x) for x in ws)))
        except Exception as exc:
            log.warning("encode worker failed (%s,%s): %s", cx, cz, exc)


def scheduler_main_entry(
    world_tick_q: multiprocessing.Queue,
    entity_tick_q: multiprocessing.Queue,
    shared: Any,
    stop: multiprocessing.Event,
    cmd_q: multiprocessing.Queue,
    out_q: multiprocessing.Queue,
    world_min_y: int,
    world_height: int,
    chunk_biome_id: int,
    min_workers: int,
    max_workers: int,
    log_level: str,
) -> None:
    _ignore_sigint_in_worker()
    lvl = getattr(logging, str(log_level).upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=lvl, format="%(asctime)s [%(levelname)s] %(name)s %(message)s")
    log.setLevel(lvl)

    ctx = multiprocessing.get_context("spawn")
    internal_job_q: multiprocessing.Queue = ctx.Queue(maxsize=0)
    internal_res_q: multiprocessing.Queue = ctx.Queue(maxsize=0)
    workers: list[multiprocessing.Process] = []

    def spawn_worker() -> None:
        p = ctx.Process(
            target=_pool_worker_main,
            args=(internal_job_q, internal_res_q, stop, world_min_y, world_height, chunk_biome_id),
            name="sliteserver-sched-chunk",
            daemon=True,
        )
        p.start()
        workers.append(p)
        log.info("spawned encode worker pid=%s (pool=%d)", p.pid, len(workers))

    def trim_workers_if_idle() -> None:
        if len(workers) <= min_workers:
            return
        if internal_job_q.qsize() != 0 or internal_res_q.qsize() != 0:
            return
        p = workers.pop()
        if p.is_alive():
            p.terminate()
            p.join(timeout=1.5)
        log.info("terminated encode worker (pool=%d)", len(workers))

    def ensure_alive_workers() -> None:
        dead = [p for p in workers if not p.is_alive()]
        for p in dead:
            workers.remove(p)
            try:
                p.join(timeout=0.1)
            except Exception:
                pass
        while len(workers) < min_workers and not stop.is_set():
            spawn_worker()

    for _ in range(max(1, min_workers)):
        spawn_worker()

    try:
        shared["scheduler_process_pid"] = multiprocessing.current_process().pid
    except Exception:
        pass

    next_tick = time.perf_counter()
    tick_id = int(shared.get("global_tick", 0)) if shared is not None else 0
    last_trim = time.perf_counter()
    pending_encode_remaining: dict[int, int] = {}
    pending_encode_total: dict[int, int] = {}

    log.info(
        "scheduler.main up: tick=%s Hz encode_workers min=%d max=%d world_y=%d..",
        TICK_HZ,
        min_workers,
        max_workers,
        world_min_y,
    )

    while not stop.is_set():
        now = time.perf_counter()

        # --- tick slice (same contract as former tick_scheduler_loop thread) ---
        if now >= next_tick:
            tick_id += 1
            wall = time.time()
            try:
                if shared is not None:
                    shared["global_tick"] = tick_id
                    shared["last_tick_wall"] = wall
                    skew_ms = max(0.0, (now - next_tick) * 1000.0)
                    shared["scheduler_skew_ms"] = round(skew_ms, 3)
            except Exception:
                pass
            _emit_latest_tick(world_tick_q, tick_id)
            _emit_latest_tick(entity_tick_q, tick_id)
            next_tick += TICK_INTERVAL_S
            if now > next_tick:
                next_tick = now + TICK_INTERVAL_S

        # --- inbound commands from main (chunk sync batches) ---
        drained = 0
        while drained < 64:
            try:
                msg = cmd_q.get_nowait()
            except queue.Empty:
                break
            drained += 1
            if not isinstance(msg, tuple) or not msg:
                continue
            kind = msg[0]
            if kind == "shutdown":
                stop.set()
                break
            if kind == "chunk_sync" and len(msg) >= 3:
                _, batch_id, keys = msg[0], int(msg[1]), msg[2]
                if not isinstance(keys, list) or not keys:
                    continue
                from sliteserver.biome_constants import BIOME_NAME_TO_ID
                from sliteserver.pristine_chunk import materialize_air_placeholder_chunk_column

                n = len(keys)
                pending_encode_total[batch_id] = n
                pending_encode_remaining[batch_id] = n
                for cx, cz in keys:
                    try:
                        ph_raw, ph_ws = materialize_air_placeholder_chunk_column(
                            int(cx),
                            int(cz),
                            world_min_y,
                            world_height,
                            chunk_biome_id,
                            BIOME_NAME_TO_ID,
                        )
                        out_q.put(("ph", batch_id, int(cx), int(cz), ph_raw, tuple(int(x) for x in ph_ws)))
                    except Exception as exc:
                        log.warning("placeholder encode failed (%s,%s): %s", cx, cz, exc)
                out_q.put(("ph_batch_done", batch_id, n))
                for cx, cz in keys:
                    try:
                        internal_job_q.put_nowait(("encode", batch_id, int(cx), int(cz)))
                    except Exception as exc:
                        log.warning("enqueue real encode failed (%s,%s): %s", cx, cz, exc)

        # --- worker results ---
        while True:
            try:
                res = internal_res_q.get_nowait()
            except queue.Empty:
                break
            if not isinstance(res, tuple) or len(res) < 6 or res[0] != "encode_res":
                continue
            _, batch_id, cx, cz, raw, ws = res[:6]
            bid = int(batch_id)
            out_q.put(("real", bid, int(cx), int(cz), bytes(raw), tuple(ws)))
            left = int(pending_encode_remaining.get(bid, 0)) - 1
            if left <= 0:
                pending_encode_remaining.pop(bid, None)
                tot = int(pending_encode_total.pop(bid, 0))
                out_q.put(("real_batch_done", bid, tot))
            else:
                pending_encode_remaining[bid] = left

        # --- pool sizing ---
        ensure_alive_workers()
        qsz = internal_job_q.qsize()
        if qsz > 8 * max(1, len(workers)) and len(workers) < max_workers:
            spawn_worker()
        if now - last_trim > 12.0:
            last_trim = now
            if qsz == 0 and internal_res_q.qsize() == 0:
                trim_workers_if_idle()

        time.sleep(0.001)

    log.info("scheduler.main stopping: terminating %d encode worker(s)", len(workers))
    for p in list(workers):
        if p.is_alive():
            p.terminate()
            p.join(timeout=2.0)
    workers.clear()
