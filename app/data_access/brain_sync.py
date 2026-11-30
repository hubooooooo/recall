"""Collection sources, their sync runs, and the notification log (design §5, §13.4).

Tables live in app.data_access.brain; this module holds the phase-3 operations on
them. Everything acts for current_user() and must run inside user_scope(owner).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update

from app.data_access.brain import BrainNotification, BrainRun, BrainSource, _dumps, _now, _owner, _row
from app.data_access.session import memory_session, write_session

_JSON_FIELDS = ("config", "cursor", "sample", "diagnosis", "import_cursor")


def _utc(value):
    return value.astimezone(timezone.utc) if isinstance(value, datetime) and value.tzinfo else value


def _encode(fields: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for key, value in fields.items():
        if key in _JSON_FIELDS:
            out[f"{key}_json"] = _dumps(value)
        else:
            out[key] = _utc(value)  # SQLite keeps no offset: store UTC
    return out


# ---------------------------------------------------------------- sources

def ensure_source(platform: str, kind: str, *, interval_s: int = 5400) -> dict:
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainSource).where(BrainSource.platform == platform, BrainSource.kind == kind))
        if row is None:
            row = BrainSource(user_id=uid, platform=platform, kind=kind, interval_s=interval_s)
            session.add(row)
            session.flush()
        return _row(row)


def get_source(source_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainSource, source_id))


def list_sources() -> list[dict]:
    _owner()
    with memory_session() as session:
        return [_row(r) for r in session.scalars(select(BrainSource).order_by(BrainSource.id))]


def update_source(source_id: int, **fields) -> dict | None:
    _owner()
    fields.pop("user_id", None)
    with write_session() as session:
        row = session.get(BrainSource, source_id)
        if row is None:
            return None
        for key, value in _encode(fields).items():
            setattr(row, key, value)
        session.flush()
        return _row(row)


def due_sources(now: datetime | None = None) -> list[dict]:
    """Enabled sources whose next run time has come (or that never ran)."""
    _owner()
    now = _utc(now or _now())
    with memory_session() as session:
        rows = session.scalars(select(BrainSource).where(
            BrainSource.enabled == 1,
            BrainSource.next_run_at.is_(None) | (BrainSource.next_run_at <= now)).order_by(BrainSource.id)).all()
        return [_row(r) for r in rows]


# ---------------------------------------------------------------- runs

def start_run(source_id: int) -> int:
    uid = _owner()
    with write_session() as session:
        row = BrainRun(user_id=uid, source_id=source_id)
        session.add(row)
        session.flush()
        return row.id


def finish_run(run_id: int, *, ok: bool, found: int = 0, new: int = 0, error_kind: str = "",
               error_detail: str = "", sample: Any = None) -> None:
    _owner()
    values = {"finished_at": _now(), "ok": int(ok), "found": found, "new": new, "error_kind": error_kind,
              "error_detail": (error_detail or "")[:4000]}
    if sample is not None:
        values["sample_json"] = _dumps(sample)[:20000]
    with write_session() as session:
        session.execute(update(BrainRun).where(BrainRun.id == run_id).values(**values))


def set_run_diagnosis(run_id: int, diagnosis: dict) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainRun).where(BrainRun.id == run_id).values(diagnosis_json=_dumps(diagnosis)))


def get_run(run_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainRun, run_id))


def recent_runs(source_id: int, limit: int = 10) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainRun).where(BrainRun.source_id == source_id)
                               .order_by(BrainRun.id.desc()).limit(limit)).all()
        return [_row(r) for r in rows]


def last_ok_run(source_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.scalars(select(BrainRun).where(BrainRun.source_id == source_id, BrainRun.ok == 1)
                                    .order_by(BrainRun.id.desc())).first())


# ---------------------------------------------------------------- notifications

def add_notification(kind: str, title: str, body: str = "", url: str = "") -> dict:
    uid = _owner()
    with write_session() as session:
        row = BrainNotification(user_id=uid, kind=kind, title=title[:200], body=body[:2000], url=url)
        session.add(row)
        session.flush()
        return _row(row)


def mark_notification(notification_id: int, *, delivered: int, error: str = "") -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainNotification).where(BrainNotification.id == notification_id)
                        .values(delivered=delivered, error=(error or "")[:1000]))


def list_notifications(limit: int = 30) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainNotification).order_by(BrainNotification.id.desc()).limit(limit)).all()
        return [_row(r) for r in rows]
