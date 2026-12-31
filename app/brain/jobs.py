"""Job kinds, the stage pipeline, and how a job outcome updates its item.

Each pipeline stage is one job kind; a handler returns the next kind to queue
(or None when the item is finished). Handlers signal special outcomes with:

* Deferred(seconds)  — try again later without spending an attempt (quota, busy tool);
  with last=True behind everything else that waits in its lane;
* Permanent(message) — retrying cannot help (unsupported link, content removed).
A model that is busy (every slot taken) or out of today's quota defers the same way.
Any other exception is retried with backoff until max_attempts, then the item fails.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta
from typing import Callable, Optional

from app.brain import config
from app.data_access import brain

log = logging.getLogger("app.brain.jobs")

# Stage order and the item stage shown while each job runs.
PIPELINE = ("fetch", "transcribe", "understand", "embed", "link")
# Jobs outside the per-item pipeline: topic pages, outdated reviews, phase-2 backfill,
# source sync and failure diagnosis (phase 3), old-favourite import and coarse indexing (phase 4),
# digests, action reminders, topic clean-up and drafts (phase 5), and the nightly backup.
MAINTENANCE = ("topic_page", "review", "backfill", "sync", "diagnose", "import", "coarse",
               "digest", "remind", "organize", "output", "backup")
ALL_KINDS = PIPELINE + MAINTENANCE
BUSY_DELAY_S = (180, 300)  # every model slot taken: try again in 3-5 minutes, spread out
BROWSER_BUSY_DELAY_S = (120, 240)  # another task holds the collection browser / ego lite
LIMITED_DELAY_S = (1800, 2400)  # usage limit, or no balance at the relay: try again in 30-40 minutes
RUNNING_STAGE = {"fetch": "fetching", "transcribe": "transcribing", "understand": "understanding",
                 "embed": "embedding", "link": "linking", "coarse": "embedding"}


class Deferred(Exception):
    def __init__(self, seconds: int, reason: str = "", *, last: bool = False):
        super().__init__(reason or f"deferred {seconds}s")
        self.seconds = int(seconds)
        self.last = last


class Permanent(Exception):
    pass


Handler = Callable[[dict], Optional[str]]
_REGISTRY: dict[str, Handler] = {}  # filled by @handler when a module is imported
_HANDLERS: dict[str, Handler] = {}  # overrides on top of the registry (tests stub stages here)


def handler(kind: str):
    def register(fn: Handler) -> Handler:
        _REGISTRY[kind] = fn
        return fn
    return register


def handlers() -> dict[str, Handler]:
    # Importing the modules registers their handlers. Always import all of them: one
    # module may already be loaded (e.g. knowledge, for the start-up backfill) while
    # the others are not.
    from app.brain import (actions, backlog, backup, diagnose, digest, knowledge, organize, outputs,  # noqa: F401
                           sync, topics)
    from app.brain.pipeline import stages  # noqa: F401
    return {**_REGISTRY, **_HANDLERS}


def seconds_until_tomorrow() -> int:
    now = datetime.now().astimezone()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return int((tomorrow - now).total_seconds())


def run_job(job: dict) -> str:
    """Run one leased job inside the owner's scope; returns its outcome for logging."""
    from app.brain.collectors.browser import BrowserBusy
    from app.brain.llm import BrainLLMError

    kind, item_id = job["kind"], job.get("item_id")
    fn = handlers().get(kind)
    if fn is None:
        brain.fail_job(job["id"], f"unknown job kind {kind}", permanent=True)
        return "unknown"
    if item_id is not None:
        item = brain.get_item(item_id)
        if item is None:  # deleted while queued
            brain.finish_job(job["id"])
            return "gone"
        brain.update_item(item_id, stage=RUNNING_STAGE.get(kind, item["stage"]))
    try:
        next_kind = fn(job)
    except Deferred as exc:
        brain.defer_job(job["id"], exc.seconds, str(exc), last=exc.last)
        if item_id is not None:
            brain.update_item(item_id, stage="queued", error=str(exc)[:500])
        return "deferred"
    except BrainLLMError as exc:
        if exc.kind == "quota":
            brain.defer_job(job["id"], seconds_until_tomorrow(), str(exc))
            if item_id is not None:
                brain.update_item(item_id, stage="queued", error="今天的模型额度用完了，明天继续")
            return "deferred"
        if exc.kind == "busy":
            brain.defer_job(job["id"], random.randint(*BUSY_DELAY_S), str(exc))
            if item_id is not None:
                brain.update_item(item_id, stage="queued", error="")
            return "deferred"
        if exc.kind == "limited":
            brain.defer_job(job["id"], random.randint(*LIMITED_DELAY_S), str(exc))
            if item_id is not None:
                brain.update_item(item_id, stage="queued", error="模型额度暂时用完了（订阅限流或中转站余额不足），稍后自动继续")
            return "deferred"
        return _failed(job, exc, permanent=not exc.retryable)
    except Permanent as exc:
        return _failed(job, exc, permanent=True)
    except BrowserBusy as exc:
        # The collection browser or ego lite is held by a long sync/import: wait, don't spend attempts.
        brain.defer_job(job["id"], random.randint(*BROWSER_BUSY_DELAY_S), str(exc))
        if item_id is not None:
            brain.update_item(item_id, stage="queued", error="")
        return "deferred"
    except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
        log.warning("brain job %s (%s) failed: %s", job["id"], kind, type(exc).__name__)
        return _failed(job, exc, permanent=False)
    brain.finish_job(job["id"])
    if item_id is not None and brain.get_item(item_id) is None:
        # Deleted while this job ran (a model call takes a while): drop what the job just wrote
        # (insight, topics, chunks, vectors…) and queue nothing more.
        brain.purge_orphan_rows(item_id)
        return "gone"
    if item_id is not None:
        if (next_kind == "transcribe" and job["lane"] == "backlog" and item["depth"] == "coarse"
                and not config.batch_transcribes((brain.get_item(item_id) or {}).get("duration_s"))):
            # The daily batch leaves transcriptions for later: still searchable, and still readable on request.
            brain.update_item(item_id, stage="coarse", needs_transcript=1, error="")
        elif next_kind:
            # max: a stage that had to wait behind the others (Deferred.last) does not hold back the next one
            brain.enqueue_job(next_kind, item_id=item_id, lane=job["lane"], priority=max(0, job["priority"]))
            brain.update_item(item_id, stage="queued", error="")
        elif kind == "coarse":  # an old favourite: searchable by its metadata, waiting for deep reading
            brain.update_item(item_id, stage="coarse", error="")
        else:
            brain.update_item(item_id, stage="done", depth="deep", error="")
    return "done"


def _failed(job: dict, exc: Exception, *, permanent: bool) -> str:
    message = f"{type(exc).__name__}: {exc}"[:2000]
    updated = brain.fail_job(job["id"], message, permanent=permanent)
    if job.get("item_id") is not None and updated and updated["status"] == "failed":
        brain.update_item(job["item_id"], stage="failed", error=f"{job['kind']}：{str(exc)[:400]}")
        return "failed"
    return "retry"
