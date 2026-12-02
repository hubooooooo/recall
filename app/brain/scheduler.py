"""Periodic brain tasks, run from the worker loop (design §13.3-9).

Each task has a local wall-clock slot (daily or weekly). On every check the most
recent slot at or before now is computed; if the task's last run (brain_schedule)
is older than that slot, the task runs once and records now. A Mac that slept
through a slot therefore catches up once when it wakes, never several times.
Tasks only enqueue jobs; the work itself runs in the worker's pools.

Phase-5 pushes (design §13.6-2) read their time and switch from the owner's settings
on every check, and never catch up on their very first check: a new deployment
starts counting from now instead of pushing the whole history at once.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional, Union

from app.brain import config
from app.data_access import brain, brain_knowledge as knowledge

log = logging.getLogger("app.brain.scheduler")


Days = Optional[tuple[int, ...]]


@dataclass(frozen=True)
class Task:
    key: str
    hour: Union[int, Callable[[], int]]
    run: Callable[[], int]
    weekday: Optional[int] = None  # Monday = 0; None = every day
    weekdays: Union[Days, Callable[[], Days]] = None  # several days (overrides weekday)
    enabled: Optional[Callable[[], bool]] = None
    catch_up_first: bool = True  # False: a task that never ran starts counting from now

    def days(self) -> Days:
        days = self.weekdays() if callable(self.weekdays) else self.weekdays
        if days:
            return tuple(days)
        return None if self.weekday is None else (self.weekday,)

    def last_slot(self, now_local: datetime) -> datetime:
        hour = self.hour() if callable(self.hour) else self.hour
        slot = now_local.replace(hour=hour, minute=0, second=0, microsecond=0)
        days = self.days()
        for back in range(8):
            candidate = slot - timedelta(days=back)
            if candidate <= now_local and (days is None or candidate.weekday() in days):
                return candidate
        return slot - timedelta(days=7)


TOPIC_PAGE_LANE, TOPIC_PAGE_PRIORITY = "realtime", -1


def queue_topic_pages(limit: int | None = None) -> int:
    """Topic pages are what the owner reads on the knowledge graph, so they use the realtime lane's daily
    quota (new shares use a small part of it) instead of losing the backlog quota to deep reading
    every night (2026-12-01: 1 page written for 130 topics)."""
    brain.move_queued_jobs("topic_page", lane=TOPIC_PAGE_LANE, priority=TOPIC_PAGE_PRIORITY)
    stale = knowledge.stale_topics(limit=limit or config.topic_pages_per_night())
    for topic in stale:
        brain.enqueue_job("topic_page", lane=TOPIC_PAGE_LANE, priority=TOPIC_PAGE_PRIORITY,
                          payload={"topic_id": topic["id"]})
    return len(stale)


def queue_reviews() -> int:
    due = knowledge.due_reviews(limit=30)
    for item_id in due:
        brain.enqueue_job("review", lane="backlog", payload={"item_id": item_id})
    return len(due)


def _local_period(kind: str, now_local: datetime) -> str:
    if kind == "weekly":
        year, week, _ = now_local.isocalendar()
        return f"{year}-W{week:02d}"
    return f"{now_local:%Y-%m-%d}"


def queue_digest(kind: str) -> int:
    from app.brain.digest import MAX_ATTEMPTS

    brain.enqueue_job("digest", lane="realtime", payload={"kind": kind, "period": _local_period(kind, datetime.now().astimezone())},
                      max_attempts=MAX_ATTEMPTS)
    return 1


AUTO_RETRIES = 3  # per item and stage: a problem still there after three days needs the owner


def queue_failed_retries(now: Optional[datetime] = None) -> int:
    """Give items that failed for a passing reason (network, a site answering badly, an
    interrupted job) another go, once a day, up to AUTO_RETRIES times; permanent failures
    (removed content, a login needed, nothing to understand) wait for the owner's retry."""
    from datetime import timezone

    before = (now or datetime.now(timezone.utc)) - timedelta(hours=1)
    count = 0
    for row in brain.retryable_failed_items(failed_before=before, max_auto=AUTO_RETRIES):
        brain.update_item(row["item_id"], stage="queued", error="")
        brain.enqueue_job(row["kind"], item_id=row["item_id"], lane=row["lane"], priority=row["priority"],
                          payload={"auto_retry": row["auto_retry"] + 1})
        count += 1
    return count


def queue_backup() -> int:
    brain.enqueue_job("backup", lane="realtime", payload={}, max_attempts=3)
    return 1


def queue_action_reminders() -> int:
    brain.enqueue_job("remind", lane="realtime", payload={})
    return 1


def _push(name: str, key: str):
    def read():
        from app.brain import prefs
        return prefs.push()[name][key]
    return read


TASKS = (
    Task("topic_pages", hour=3, run=queue_topic_pages),             # every night at 03:00
    Task("outdated_review", hour=4, weekday=6, run=queue_reviews),  # Sundays at 04:00
    Task("backup", hour=2, run=queue_backup),  # every night at 02:00 (design §12.2); runs once right after deploy
    Task("retry_failed", hour=5, run=queue_failed_retries),  # every morning at 05:00
    # Phase 5 pushes: time and switch come from the settings page.
    Task("daily_digest", hour=_push("daily", "hour"), run=lambda: queue_digest("daily"),
         enabled=_push("daily", "enabled"), catch_up_first=False),
    Task("weekly_digest", hour=_push("weekly", "hour"), weekdays=lambda: (_push("weekly", "weekday")(),),
         run=lambda: queue_digest("weekly"), enabled=_push("weekly", "enabled"), catch_up_first=False),
    Task("action_reminders", hour=_push("actions", "hour"), weekdays=_push("actions", "weekdays"),
         run=queue_action_reminders, enabled=_push("actions", "enabled"), catch_up_first=False),
)


def tick(now: Optional[datetime] = None, tasks: tuple[Task, ...] = TASKS) -> list[str]:
    """Run every task whose slot has passed since its last run. Call inside the owner's scope."""
    now_local = (now or datetime.now()).astimezone()
    ran = []
    for task in tasks:
        if task.enabled is not None and not task.enabled():
            continue
        last = knowledge.last_run(task.key)
        if last is None and not task.catch_up_first:
            knowledge.set_last_run(task.key, now_local)
            continue
        if last is not None and last >= task.last_slot(now_local):
            continue
        try:
            count = task.run()
        except Exception:  # noqa: BLE001 - one broken task must not hold up the others
            log.exception("scheduled %s failed; trying again next round", task.key)
            continue
        knowledge.set_last_run(task.key, now_local)
        log.info("scheduled %s: queued %d job(s)", task.key, count)
        ran.append(task.key)
    return ran
