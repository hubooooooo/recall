"""Action reminders (requirements §8, design §13.6-6).

Every understood item lists up to three things the owner could do. They become
rows in brain_actions; reminders ask about at most three due actions at a time,
newest saves first, each action at most twice, a week apart. Old favourites
imported in bulk and actions found by the start-up backfill are listed on the
actions page but never pushed, so hundreds of old to-dos do not arrive at once.
No model calls.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.brain import notify
from app.brain.jobs import handler
from app.data_access import brain_wake as wake

log = logging.getLogger("app.brain.actions")

FIRST_REMINDER = timedelta(days=3)
NEXT_REMINDER = timedelta(days=7)
SNOOZE = timedelta(days=7)
PER_PUSH = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def sync_item(item: dict, actions: list[str], *, now: datetime | None = None) -> int:
    """After an item is understood: its actions, with a first reminder unless it is a bulk import."""
    remind = None if item.get("via") == "import" else (now or _now()) + FIRST_REMINDER
    return wake.sync_actions(item["id"], actions, remind_at=remind)


def backfill() -> int:
    """Actions of insights written before phase 5: listed, not reminded."""
    added = 0
    for row in wake.insights_without_actions():
        added += wake.sync_actions(row["item_id"], row["actions"], remind_at=None)
    if added:
        log.info("action backfill: %d action(s) from earlier insights", added)
    return added


def remind(*, now: datetime | None = None) -> int:
    now = now or _now()
    due = wake.due_actions(now=now, limit=PER_PUSH)
    if not due:
        return 0
    texts = [a["text"] for a in due]
    body = "；".join(t[:60] for t in texts)
    notify.send("actions", f"这{'几' if len(due) > 1 else ''}件事做了吗？", body, url="/brain#/actions")
    wake.mark_reminded([a["id"] for a in due], next_at=now + NEXT_REMINDER)
    return len(due)


def decide(action_id: int, decision: str, *, now: datetime | None = None) -> dict | None:
    """「完成」「不做了」「稍后」 (and back to open)."""
    now = now or _now()
    if decision == "later":
        return wake.snooze_action(action_id, until=now + SNOOZE)
    return wake.set_action_status(action_id, decision, now=now)


@handler("remind")
def remind_job(job: dict):
    sent = remind()
    log.info("action reminder: %d action(s)", sent)
    return None
