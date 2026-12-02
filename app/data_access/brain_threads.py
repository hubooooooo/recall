"""Conversations kept on the server (design §13.8): every device shows the same history,
and a follow-up question can be read against the turns before it.

A thread is named by the id its client made up (the AG-UI ``threadId``); messages carry the
client's id for questions and a server-made one for replies, so sending one twice stores it once.
Acts for current_user(); call inside user_scope(owner).
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import delete, select

from app.data_access.brain import BrainThread, BrainThreadMessage, _dumps, _now, _owner, _row
from app.data_access.session import memory_session, write_session

_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
ROLES = ("user", "assistant")
KINDS = ("text", "error", "stopped")  # stopped: the owner pressed stop or left before the reply
TITLE_CHARS = 60
MAX_CONTENT = 20_000


def valid_key(key: Any) -> bool:
    return isinstance(key, str) and bool(_KEY.fullmatch(key))


def _find(session, key: str) -> BrainThread | None:
    return session.scalar(select(BrainThread).where(BrainThread.key == key))


def _title(text: str) -> str:
    return " ".join((text or "").split())[:TITLE_CHARS]


def get_thread(key: str) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(_find(session, key))


def list_threads(*, limit: int = 100) -> list[dict]:
    """Latest conversation first."""
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainThread).order_by(BrainThread.updated_at.desc(), BrainThread.id.desc())
                               .limit(limit)).all()
        return [_row(r) for r in rows]


def open_thread(key: str, *, about_item_id: int | None = None) -> dict:
    """The thread for this id, created on first use. about_item_id follows the latest question."""
    if not valid_key(key):
        raise ValueError(key)
    uid = _owner()
    with write_session() as session:
        row = _find(session, key)
        if row is None:
            row = BrainThread(user_id=uid, key=key, about_item_id=about_item_id)
            session.add(row)
        else:
            row.about_item_id = about_item_id
        session.flush()
        return _row(row)


def add_message(thread_key: str, *, key: str, role: str, content: str, kind: str = "text",
                meta: dict | None = None, created_at: datetime | None = None) -> dict | None:
    """Append one message; None when the thread is gone. A key already in the thread is kept as it is."""
    if role not in ROLES or kind not in KINDS or not valid_key(key):
        raise ValueError((role, kind, key))
    uid = _owner()
    with write_session() as session:
        thread = _find(session, thread_key)
        if thread is None:
            return None
        row = session.scalar(select(BrainThreadMessage).where(BrainThreadMessage.thread_id == thread.id,
                                                              BrainThreadMessage.key == key))
        if row is not None:
            return _row(row)
        row = BrainThreadMessage(user_id=uid, thread_id=thread.id, key=key, role=role, kind=kind,
                                 content=(content or "")[:MAX_CONTENT], meta_json=_dumps(meta or {}),
                                 created_at=created_at or _now())
        session.add(row)
        if not thread.title and role == "user":
            thread.title = _title(content)
        thread.updated_at = _now()
        session.flush()
        return _row(row)


def thread_messages(key: str, *, limit: int = 400) -> list[dict]:
    """The thread's latest messages, oldest first."""
    _owner()
    with memory_session() as session:
        thread = _find(session, key)
        if thread is None:
            return []
        rows = session.scalars(select(BrainThreadMessage).where(BrainThreadMessage.thread_id == thread.id)
                               .order_by(BrainThreadMessage.id.desc()).limit(limit)).all()
        return [_row(r) for r in reversed(rows)]


def history(key: str, *, turns: int = 3) -> list[dict]:
    """The last few questions and replies, oldest first, for reading a follow-up question.
    Each is {role, content, items}: items are the saved items a reply cited. Errors and stopped
    replies are left out."""
    recent = [m for m in thread_messages(key, limit=turns * 4) if m["kind"] == "text" and m["content"]]
    out = []
    for m in recent[-turns * 2:]:
        cited = (m.get("meta") or {}).get("citations") or []
        items = list(dict.fromkeys(int(c["item_id"]) for c in cited if isinstance(c, dict) and c.get("item_id")))
        out.append({"role": m["role"], "content": m["content"], "items": items})
    return out


def delete_thread(key: str) -> bool:
    _owner()
    with write_session() as session:
        thread = _find(session, key)
        if thread is None:
            return False
        session.execute(delete(BrainThreadMessage).where(BrainThreadMessage.thread_id == thread.id))
        session.delete(thread)
        return True


def import_thread(key: str, *, title: str = "", about_item_id: int | None = None,
                  updated_at: datetime | None = None, messages: Iterable[dict] = ()) -> bool:
    """Store a conversation a browser kept before the server did (or one being restored after a
    delete). False when a thread with this id already exists: nothing is merged or overwritten."""
    if not valid_key(key):
        raise ValueError(key)
    uid = _owner()
    with write_session() as session:
        if _find(session, key) is not None:
            return False
        stamp = updated_at or _now()
        thread = BrainThread(user_id=uid, key=key, title=_title(title), about_item_id=about_item_id,
                             created_at=stamp, updated_at=stamp)
        session.add(thread)
        session.flush()
        seen: set[str] = set()
        for m in messages:
            if m["role"] not in ROLES or m.get("kind", "text") not in KINDS or not valid_key(m["key"]) or m["key"] in seen:
                continue
            seen.add(m["key"])
            session.add(BrainThreadMessage(user_id=uid, thread_id=thread.id, key=m["key"], role=m["role"],
                                           kind=m.get("kind", "text"), content=(m.get("content") or "")[:MAX_CONTENT],
                                           meta_json=_dumps(m.get("meta") or {}), created_at=stamp))
            if not thread.title and m["role"] == "user":
                thread.title = _title(m.get("content") or "")
        return True
