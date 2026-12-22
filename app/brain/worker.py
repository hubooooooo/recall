"""Background worker: python -m app.brain.worker

Claims jobs from brain_jobs and runs them in per-stage thread pools, always in
the owner's user_scope. It talks to the web process only through the database.
Leases are renewed while jobs run, so a crashed worker's jobs are picked up
again after the lease expires. SIGTERM / SIGINT stop claiming and let running
jobs finish.
"""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from contextlib import contextmanager
from concurrent.futures import Future, ThreadPoolExecutor

from app import db
from app.brain import config, jobs
from app.data_access import brain, user_scope

log = logging.getLogger("app.brain.worker")
LEASE_S = 900
SCHEDULE_EVERY_S = 60


class Worker:
    def __init__(self, owner: str, *, kinds: tuple[str, ...] = jobs.ALL_KINDS):
        self.owner = owner
        self.kinds = kinds
        self.stop = threading.Event()
        self.pools = {k: ThreadPoolExecutor(max_workers=max(1, config.concurrency(k)), thread_name_prefix=f"brain-{k}")
                      for k in kinds}
        self.running: dict[int, tuple[str, Future]] = {}
        self.lock = threading.Lock()

    def _run(self, job: dict) -> None:
        try:
            with user_scope(self.owner):
                outcome = jobs.run_job(job)
            log.info("job %s %s item=%s -> %s", job["id"], job["kind"], job.get("item_id"), outcome)
        except Exception:  # noqa: BLE001 - keep the pool alive; the lease will expire and retry
            log.exception("job %s crashed outside its handler", job["id"])
        finally:
            with self.lock:
                self.running.pop(job["id"], None)

    def free_slots(self, kind: str) -> int:
        with self.lock:
            busy = sum(1 for k, _ in self.running.values() if k == kind)
        return max(0, config.concurrency(kind) - busy)

    def tick(self) -> int:
        """Claim and start as many jobs as there are free slots. Returns how many started."""
        started = 0
        with user_scope(self.owner):
            for kind in self.kinds:
                slots = self.free_slots(kind)
                if not slots:
                    continue
                for job in brain.claim_jobs([kind], limit=slots, lease_s=LEASE_S):
                    with self.lock:
                        self.running[job["id"]] = (kind, self.pools[kind].submit(self._run, job))
                    started += 1
        return started

    def renew_leases(self) -> None:
        with self.lock:
            ids = list(self.running)
        with user_scope(self.owner):
            for job_id in ids:
                brain.extend_lease(job_id, LEASE_S)

    def prepare(self) -> None:
        """Start-up housekeeping: categories, and the phase-2 backfill when old data needs it."""
        from app.brain import actions, knowledge, sync

        with user_scope(self.owner):
            brain.ensure_categories()
            sync.ensure_sources()
            if knowledge.backfill_needed():
                brain.enqueue_job("backfill", lane="backlog")
            actions.backfill()  # phase 5: actions of insights written before brain_actions existed

    def schedule(self) -> None:
        from app.brain import backlog, scheduler, sync

        # Each step on its own: a failing periodic task must not stop source syncs or deep reads.
        for step in (scheduler.tick, sync.queue_due, backlog.queue_deep_reads):
            try:
                with user_scope(self.owner):
                    step()
            except Exception:  # noqa: BLE001 - logged; the next round tries again
                log.exception("scheduling step %s failed", step.__qualname__)

    def run_forever(self) -> None:
        self.prepare()
        last_renew = last_schedule = 0.0
        log.info("brain worker started for owner %s…", self.owner[:10])
        while not self.stop.is_set():
            try:
                if time.monotonic() - last_schedule > SCHEDULE_EVERY_S:
                    last_schedule = time.monotonic()
                    self.schedule()
                started = self.tick()
                if time.monotonic() - last_renew > LEASE_S / 3:
                    self.renew_leases()
                    last_renew = time.monotonic()
            except Exception:  # noqa: BLE001 - e.g. database briefly locked; try again next tick
                log.exception("worker tick failed")
                started = 0
            self.stop.wait(0.2 if started else config.worker_poll_s())
        log.info("stopping: waiting for %d running job(s)", len(self.running))
        # Keep the leases fresh while running jobs finish, so a slow shutdown does not let
        # another claimer (or the next start) take them over and spend an extra attempt.
        last_renew = time.monotonic()
        while True:
            with self.lock:
                if not self.running:
                    break
            if time.monotonic() - last_renew > 30:
                try:
                    self.renew_leases()
                except Exception:  # noqa: BLE001
                    log.exception("renewing leases while stopping failed")
                last_renew = time.monotonic()
            time.sleep(0.5)
        for pool in self.pools.values():
            pool.shutdown(wait=True)

    def drain(self, timeout_s: float = 60.0) -> None:
        """Run until no job is runnable or running (tests and one-off imports)."""
        deadline = time.monotonic() + timeout_s
        idle = 0
        while time.monotonic() < deadline:
            started = self.tick()
            with self.lock:
                busy = bool(self.running)
            # A job may finish (and queue its follow-up) between tick() and the busy check:
            # only stop after two idle rounds in a row, so that follow-up is claimed too.
            idle = idle + 1 if not started and not busy else 0
            if idle >= 2:
                return
            time.sleep(0.05)
        raise TimeoutError("brain jobs did not finish in time")


@contextmanager
def _prevent_idle_sleep():
    """Windows equivalent of `caffeinate -i`: keep the system awake while the worker runs."""
    if sys.platform != "win32" or os.getenv("RECALL_PREVENT_SLEEP", "1") == "0":
        yield
        return
    import ctypes

    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:  # noqa: BLE001
        yield
        return
    try:
        yield
    finally:
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    owner = config.owner_id()
    if not owner:
        log.error("RECALL_OWNER_USER_ID is not set; run python scripts/recall_pair.py --init")
        return 2
    db.init_db()
    worker = Worker(owner)
    signals = [signal.SIGTERM, signal.SIGINT]
    if hasattr(signal, "SIGBREAK"):
        signals.append(signal.SIGBREAK)
    for sig in signals:
        signal.signal(sig, lambda *_: worker.stop.set())
    with _prevent_idle_sleep():
        worker.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
