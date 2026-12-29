"""Action reminders (requirements §8, design §13.6-6).

Every understood item lists up to three things the owner could do. They are only
shown with the item; one becomes a to-do (a row in brain_actions) when the owner
adds it, whatever way the item was saved. Reading items never adds, changes or
removes to-dos. Reminders ask about at most three due to-dos at a time, latest
added first, each at most twice, a week apart. No model calls.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.brain import notify
from app.brain.jobs import handler
from app.data_access import brain, brain_wake as wake

log = logging.getLogger("app.brain.actions")

FIRST_REMINDER = timedelta(days=3)
NEXT_REMINDER = timedelta(days=7)
SNOOZE = timedelta(days=7)
PER_PUSH = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def for_item(item_id: int, texts: list[str]) -> list[dict]:
    """The item's suggestions in order, each with its to-do's status ("" when it was never added)."""
    rows = {row["text"]: row for row in wake.item_actions(item_id)}
    return [{"text": text, "status": rows.get(wake.action_text(text), {}).get("status", "")} for text in texts]


def add(item_id: int, text: str, *, now: datetime | None = None) -> dict | None:
    """「加入待办」: one of the item's suggestions becomes a to-do. None when the item does not suggest it."""
    insight = brain.get_insight(item_id) or {}
    if not text.strip() or text not in insight.get("actions", []):
        return None
    now = now or _now()
    return wake.add_action(item_id, text, remind_at=now + FIRST_REMINDER, now=now)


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
