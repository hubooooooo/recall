"""Drafts written from the owner's collection (requirements §7.2, design §13.6-7).

Acts for current_user(); call inside user_scope(owner).
"""
from __future__ import annotations

from sqlalchemy import delete, select

from app.data_access.brain import BrainOutput, _dumps, _now, _owner, _row
from app.data_access.session import memory_session, write_session

KINDS = ("write", "course", "think", "review")
STATUSES = ("generating", "draft", "final", "failed")
_JSON = ("sources", "feedback")


def create_output(*, kind: str, form: str = "", topic_id: int | None = None, request: str = "",
                  period_days: int | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(kind)
    uid = _owner()
    with write_session() as session:
        row = BrainOutput(user_id=uid, kind=kind, form=form[:32], topic_id=topic_id, request=(request or "")[:2000],
                          period_days=period_days, status="generating")
        session.add(row)
        session.flush()
        return _row(row)


def get_output(output_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainOutput, output_id))


def list_outputs(*, limit: int = 50) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainOutput).order_by(BrainOutput.id.desc()).limit(limit)).all()
        return [{k: v for k, v in _row(r).items() if k not in ("body", "sources", "feedback")} for r in rows]


def update_output(output_id: int, **fields) -> dict | None:
    _owner()
    fields.pop("user_id", None)
    if fields.get("status") == "final":
        fields.setdefault("finalized_at", _now())
    with write_session() as session:
        row = session.get(BrainOutput, output_id)
        if row is None:
            return None
        for key, value in fields.items():
            if key in _JSON:
                setattr(row, f"{key}_json", _dumps(value))
            else:
                setattr(row, key, value)
        session.flush()
        return _row(row)


def delete_output(output_id: int) -> bool:
    _owner()
    with write_session() as session:
        return bool(session.execute(delete(BrainOutput).where(BrainOutput.id == output_id)).rowcount)
