"""Phase 5 stores: settings, actions, digests, topic proposals, and the queries the
daily digest and weekly summary read (requirements §8, design §13.6).

Acts for current_user(); call inside user_scope(owner).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import delete, func, select, update

from app.data_access.brain import (BrainAction, BrainDigest, BrainInsight, BrainItem, BrainItemTopic, BrainLink,
                                   BrainProposal, BrainSetting, BrainTopic, _dumps, _now, _owner, _row, _utc)
from app.data_access.session import memory_session, write_session

ACTION_STATUSES = ("open", "done", "dropped")
MAX_REMINDERS = 2


def _as_utc(value: datetime | None) -> datetime | None:
    return value.astimezone(timezone.utc) if isinstance(value, datetime) and value.tzinfo else value


# ---------------------------------------------------------------- settings

def get_setting(key: str, default: Any = None) -> Any:
    _owner()
    with memory_session() as session:
        row = session.scalar(select(BrainSetting).where(BrainSetting.key == key))
        if row is None:
            return default
        try:
            value = json.loads(row.value_json)
        except json.JSONDecodeError:
            return default
        return default if value is None else value


def claim_once(key: str, nonce: str, expires_at: int, *, now: int) -> bool:
    """Record nonce under setting `key` unless it is already there; True the first time only.
    Check and record are one write transaction; expired entries are dropped on the way."""
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainSetting).where(BrainSetting.key == key))
        try:
            used = json.loads(row.value_json) if row is not None else {}
        except json.JSONDecodeError:
            used = {}
        used = {n: e for n, e in (used if isinstance(used, dict) else {}).items() if int(e) >= now}
        if nonce in used:
            return False
        used[nonce] = int(expires_at)
        if row is None:
            session.add(BrainSetting(user_id=uid, key=key, value_json=_dumps(used)))
        else:
            row.value_json = _dumps(used)
        return True


def set_setting(key: str, value: Any) -> None:
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainSetting).where(BrainSetting.key == key))
        if row is None:
            session.add(BrainSetting(user_id=uid, key=key, value_json=_dumps(value)))
        else:
            row.value_json = _dumps(value)


# ---------------------------------------------------------------- actions

def sync_actions(item_id: int, texts: Iterable[str], *, remind_at: datetime | None) -> int:
    """Make the item's actions match its insight. Actions whose text is unchanged keep their
    status; open ones that disappeared are removed. Returns how many were added."""
    uid = _owner()
    wanted = list(dict.fromkeys(t.strip() for t in texts if t and t.strip()))
    added = 0
    with write_session() as session:
        rows = session.scalars(select(BrainAction).where(BrainAction.item_id == item_id)).all()
        have = {r.text: r for r in rows}
        for row in rows:
            if row.text not in wanted and row.status == "open":
                session.delete(row)
        for text in wanted:
            if text not in have:
                session.add(BrainAction(user_id=uid, item_id=item_id, text=text[:500], remind_at=_as_utc(remind_at)))
                added += 1
    return added


def _with_items(session, rows) -> list[dict]:
    ids = {r.item_id for r in rows}
    items = {i.id: i for i in session.scalars(select(BrainItem).where(BrainItem.id.in_(ids or [0])))}
    out = []
    for r in rows:
        item = items.get(r.item_id)
        out.append({**_row(r), "item": {"id": item.id, "title": item.title, "platform": item.platform,
                                        "outdated": bool(item.outdated_status)} if item else None})
    return out


def list_actions(status: str = "open", *, limit: int = 50, offset: int = 0) -> list[dict]:
    """Actions newest item first (open), or most recently decided first (done / dropped)."""
    _owner()
    with memory_session() as session:
        query = select(BrainAction).join(BrainItem, BrainItem.id == BrainAction.item_id).where(BrainAction.status == status)
        if status == "open":
            query = query.order_by(BrainItem.collected_at.desc(), BrainAction.id)
        else:
            query = query.order_by(BrainAction.done_at.desc(), BrainAction.id.desc())
        return _with_items(session, session.scalars(query.offset(offset).limit(limit)).all())


def set_action_status(action_id: int, status: str, *, now: datetime | None = None) -> dict | None:
    if status not in ACTION_STATUSES:
        raise ValueError(status)
    _owner()
    now = now or _now()
    with write_session() as session:
        row = session.get(BrainAction, action_id)
        if row is None:
            return None
        row.status = status
        row.done_at = None if status == "open" else now
        if status != "open":
            row.remind_at = None
        session.flush()
        return _row(row)


def snooze_action(action_id: int, *, until: datetime) -> dict | None:
    """「稍后」: remind once more at ``until`` (even after the usual two reminders)."""
    _owner()
    with write_session() as session:
        row = session.get(BrainAction, action_id)
        if row is None:
            return None
        row.status, row.remind_at, row.done_at = "open", _as_utc(until), None
        row.reminded = min(row.reminded, MAX_REMINDERS - 1)
        session.flush()
        return _row(row)


def due_actions(*, now: datetime | None = None, limit: int = 3) -> list[dict]:
    """Open actions whose reminder is due, newest saved item first; outdated items are skipped."""
    _owner()
    now = now or _now()
    with memory_session() as session:
        rows = session.scalars(
            select(BrainAction).join(BrainItem, BrainItem.id == BrainAction.item_id)
            .where(BrainAction.status == "open", BrainAction.remind_at.is_not(None),
                   BrainAction.remind_at <= _as_utc(now), BrainAction.reminded < MAX_REMINDERS,
                   BrainItem.outdated_status == "")
            .order_by(BrainItem.collected_at.desc(), BrainAction.id).limit(limit)).all()
        return _with_items(session, rows)


def mark_reminded(action_ids: Iterable[int], *, next_at: datetime) -> None:
    ids = list(action_ids)
    if not ids:
        return
    _owner()
    with write_session() as session:
        for row in session.scalars(select(BrainAction).where(BrainAction.id.in_(ids))):
            row.reminded += 1
            row.remind_at = _as_utc(next_at) if row.reminded < MAX_REMINDERS else None


def action_counts(*, since: datetime | None = None) -> dict[str, int]:
    """Open actions now, and those done / dropped / created since ``since``."""
    _owner()
    since = _as_utc(since) if since else None
    with memory_session() as session:
        out = {"open": session.scalar(select(func.count(BrainAction.id)).where(BrainAction.status == "open")) or 0}
        if since is not None:
            for status in ("done", "dropped"):
                out[status] = session.scalar(select(func.count(BrainAction.id)).where(
                    BrainAction.status == status, BrainAction.done_at >= since)) or 0
            out["created"] = session.scalar(select(func.count(BrainAction.id)).where(
                BrainAction.created_at >= since)) or 0
        return out


def insights_without_actions(limit: int = 500) -> list[dict]:
    """Insights that list actions but have no action rows yet (start-up backfill)."""
    _owner()
    with memory_session() as session:
        have = select(BrainAction.item_id)
        rows = session.execute(select(BrainInsight.item_id, BrainInsight.actions_json)
                               .where(BrainInsight.actions_json.not_in(("", "[]")), BrainInsight.item_id.not_in(have))
                               .limit(limit)).all()
    out = []
    for item_id, raw in rows:
        try:
            actions = json.loads(raw or "[]")
        except json.JSONDecodeError:
            continue
        if actions:
            out.append({"item_id": item_id, "actions": [str(a) for a in actions]})
    return out


# ---------------------------------------------------------------- digests

def save_digest(kind: str, period_key: str, title: str, payload: dict) -> dict:
    """One digest per kind and period; generating again replaces it."""
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainDigest).where(BrainDigest.kind == kind, BrainDigest.period_key == period_key))
        if row is None:
            row = BrainDigest(user_id=uid, kind=kind, period_key=period_key)
            session.add(row)
        row.title, row.payload_json, row.created_at = title[:300], _dumps(payload), _now()
        session.flush()
        return _row(row)


def get_digest(digest_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainDigest, digest_id))


def list_digests(kind: str | None = None, *, limit: int = 30) -> list[dict]:
    _owner()
    with memory_session() as session:
        query = select(BrainDigest).order_by(BrainDigest.created_at.desc(), BrainDigest.id.desc()).limit(limit)
        if kind:
            query = query.where(BrainDigest.kind == kind)
        return [_row(r) for r in session.scalars(query)]


# ---------------------------------------------------------------- links for the digests

def undigested_links(*, since: datetime) -> list[dict]:
    """Links created since ``since`` that no daily digest has shown, both ends fully read."""
    _owner()
    with memory_session() as session:
        done = select(BrainItem.id).where(BrainItem.stage == "done")
        rows = session.scalars(select(BrainLink).where(
            BrainLink.digested_at.is_(None), BrainLink.created_at >= _as_utc(since),
            BrainLink.src_item_id.in_(done), BrainLink.dst_item_id.in_(done)).order_by(BrainLink.id)).all()
        return [_row(r) for r in rows]


def mark_links_digested(link_ids: Iterable[int], *, when: datetime | None = None) -> None:
    ids = list(link_ids)
    if not ids:
        return
    _owner()
    with write_session() as session:
        session.execute(update(BrainLink).where(BrainLink.id.in_(ids)).values(digested_at=_as_utc(when or _now())))


def links_between(since: datetime, until: datetime, *, relations: Iterable[str] | None = None) -> list[dict]:
    _owner()
    with memory_session() as session:
        query = select(BrainLink).where(BrainLink.created_at >= _as_utc(since), BrainLink.created_at < _as_utc(until))
        if relations:
            query = query.where(BrainLink.relation.in_(list(relations)))
        return [_row(r) for r in session.scalars(query.order_by(BrainLink.strength.desc()))]


# ---------------------------------------------------------------- weekly statistics

def items_read_between(since: datetime, until: datetime, *, limit: int = 200) -> list[dict]:
    """Items whose AI understanding was written in the window (new saves and deep-read imports),
    newest saved first."""
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainItem).join(BrainInsight, BrainInsight.item_id == BrainItem.id).where(
            BrainItem.stage == "done", BrainInsight.created_at >= _as_utc(since), BrainInsight.created_at < _as_utc(until))
            .order_by(BrainItem.collected_at.desc(), BrainItem.id.desc()).limit(limit)).all()
        return [_row(r) for r in rows]


def items_saved_between(since: datetime, until: datetime) -> list[dict]:
    """Items the owner saved, shared or posted in the window (old imports excluded)."""
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainItem).where(
            BrainItem.collected_at >= _as_utc(since), BrainItem.collected_at < _as_utc(until), BrainItem.via != "import")
            .order_by(BrainItem.collected_at.desc())).all()
        return [_row(r) for r in rows]


def outdated_between(since: datetime, until: datetime) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainItem).where(
            BrainItem.outdated_at >= _as_utc(since), BrainItem.outdated_at < _as_utc(until),
            BrainItem.outdated_status != "")).all()
        return [_row(r) for r in rows]


def items_in_period(since: datetime | None, *, topic_id: int | None = None, limit: int = 400) -> list[dict]:
    """Fully read items saved since ``since`` (all when None), oldest first; optionally one topic's."""
    _owner()
    with memory_session() as session:
        query = select(BrainItem).where(BrainItem.stage == "done")
        if since is not None:
            query = query.where(BrainItem.collected_at >= _as_utc(since))
        if topic_id is not None:
            query = query.where(BrainItem.id.in_(select(BrainItemTopic.item_id).where(BrainItemTopic.topic_id == topic_id)))
        rows = session.scalars(query.order_by(BrainItem.collected_at.desc(), BrainItem.id.desc()).limit(limit)).all()
        return [_row(r) for r in reversed(rows)]


def monthly_topic_counts(since: datetime | None, *, per_month: int = 5) -> list[dict]:
    """For each month (by save time): the topics that gained the most fully read items."""
    _owner()
    with memory_session() as session:
        query = (select(BrainItem.collected_at, BrainTopic.name)
                 .join(BrainItemTopic, BrainItemTopic.item_id == BrainItem.id)
                 .join(BrainTopic, BrainTopic.id == BrainItemTopic.topic_id)
                 .where(BrainItem.stage == "done"))
        if since is not None:
            query = query.where(BrainItem.collected_at >= _as_utc(since))
        rows = session.execute(query).all()
    months: dict[str, dict[str, int]] = {}
    for collected, name in rows:
        collected = _utc(collected)
        if collected is None:
            continue
        key = f"{collected.astimezone():%Y-%m}"
        months.setdefault(key, {})
        months[key][name] = months[key].get(name, 0) + 1
    return [{"month": m, "topics": sorted(counts.items(), key=lambda p: (-p[1], p[0]))[:per_month]}
            for m, counts in sorted(months.items())]


# ---------------------------------------------------------------- topic proposals

def add_proposal(kind: str, category_code: str, payload: dict, reason: str) -> dict:
    uid = _owner()
    with write_session() as session:
        row = BrainProposal(user_id=uid, kind=kind, category_code=category_code, payload_json=_dumps(payload),
                            reason=(reason or "")[:500])
        session.add(row)
        session.flush()
        return _row(row)


def list_proposals(status: str = "pending", *, limit: int = 100) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainProposal).where(BrainProposal.status == status)
                               .order_by(BrainProposal.id).limit(limit)).all()
        return [_row(r) for r in rows]


def get_proposal(proposal_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainProposal, proposal_id))


def decide_proposal(proposal_id: int, status: str) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainProposal).where(BrainProposal.id == proposal_id)
                        .values(status=status, decided_at=_now()))


def drop_pending_proposals(category_code: str) -> None:
    """Replace a category's open suggestions with this week's."""
    _owner()
    with write_session() as session:
        session.execute(delete(BrainProposal).where(BrainProposal.category_code == category_code,
                                                    BrainProposal.status == "pending"))


def void_proposals_for_topic(topic_id: int) -> None:
    """A merged-away topic: pending suggestions that name it can no longer apply."""
    _owner()
    with write_session() as session:
        for row in session.scalars(select(BrainProposal).where(BrainProposal.status == "pending")):
            payload = json.loads(row.payload_json or "{}")
            if topic_id in (payload.get("from"), payload.get("into"), payload.get("topic")):
                row.status, row.decided_at = "void", _now()


