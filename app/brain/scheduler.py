"""Periodic brain tasks, run from the worker loop (design §13.3-9).

Each task has a local wall-clock slot (daily or weekly). On every check the most
recent slot at or before now is computed; if the task's last run (brain_schedule)
is older than that slot, the task runs once and records now. A Mac that slept
through a slot therefore catches up once when it wakes, never several times.
Tasks only enqueue jobs; the work itself runs in the worker's pools.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

from app.brain import config
from app.data_access import brain, brain_knowledge as knowledge

log = logging.getLogger("app.brain.scheduler")


@dataclass(frozen=True)
class Task:
    key: str
    hour: int
    run: Callable[[], int]
    weekday: Optional[int] = None  # Monday = 0; None = every day

    def last_slot(self, now_local: datetime) -> datetime:
        slot = now_local.replace(hour=self.hour, minute=0, second=0, microsecond=0)
        if self.weekday is None:
            return slot if slot <= now_local else slot - timedelta(days=1)
        slot -= timedelta(days=(slot.weekday() - self.weekday) % 7)
        return slot if slot <= now_local else slot - timedelta(days=7)


def queue_topic_pages() -> int:
    stale = knowledge.stale_topics(limit=config.topic_pages_per_night())
    for topic in stale:
        brain.enqueue_job("topic_page", lane="backlog", payload={"topic_id": topic["id"]})
    return len(stale)


def queue_reviews() -> int:
    due = knowledge.due_reviews(limit=30)
    for item_id in due:
        brain.enqueue_job("review", lane="backlog", payload={"item_id": item_id})
    return len(due)


TASKS = (
    Task("topic_pages", hour=3, run=queue_topic_pages),             # every night at 03:00
    Task("outdated_review", hour=4, weekday=6, run=queue_reviews),  # Sundays at 04:00
)


def tick(now: Optional[datetime] = None, tasks: tuple[Task, ...] = TASKS) -> list[str]:
    """Run every task whose slot has passed since its last run. Call inside the owner's scope."""
    now_local = (now or datetime.now()).astimezone()
    ran = []
    for task in tasks:
        last = knowledge.last_run(task.key)
        if last is not None and last >= task.last_slot(now_local):
            continue
        count = task.run()
        knowledge.set_last_run(task.key, now_local)
        log.info("scheduled %s: queued %d job(s)", task.key, count)
        ran.append(task.key)
    return ran
