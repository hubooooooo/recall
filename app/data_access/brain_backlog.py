"""Old favourites: coarse items, the daily deep-reading pick, and recent questions
(requirements §4.5, design §13.5). Acts for current_user(); call inside user_scope(owner).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, or_, select

from app.data_access.brain import BrainItem, BrainItemVector, BrainJob, BrainQuestion, _now, _owner
from app.data_access.brain_search import _knn
from app.data_access.session import memory_session, write_session

RECENT_DAYS = 90       # tier 1: saved in the last 90 days
QUESTION_DAYS = 30     # tier 2: close to a question asked in the last 30 days
IN_PROGRESS = ("queued", "fetching", "transcribing", "understanding", "embedding", "linking")


def record_question(text: str, blob: bytes | None) -> None:
    uid = _owner()
    with write_session() as session:
        session.add(BrainQuestion(user_id=uid, text=(text or "")[:1000], embedding=blob))


def recent_question_vectors(*, days: int = QUESTION_DAYS, limit: int = 30, now: datetime | None = None) -> list[bytes]:
    _owner()
    since = (now or _now()) - timedelta(days=days)
    with memory_session() as session:
        rows = session.scalars(select(BrainQuestion.embedding).where(
            BrainQuestion.created_at >= since, BrainQuestion.embedding.is_not(None))
            .order_by(BrainQuestion.id.desc()).limit(limit)).all()
        return [r for r in rows if r]


def _waiting(transcribe: bool, max_s: int | None = None):
    """Coarse items not yet picked for deep reading; those that need a transcription only when asked
    for, and then only up to ``max_s`` long (unknown lengths included)."""
    waiting = (BrainItem.depth == "coarse") & (BrainItem.stage == "coarse")
    if not transcribe:
        return waiting & (BrainItem.needs_transcript == 0)
    if max_s is None:
        return waiting
    return waiting & or_(BrainItem.needs_transcript == 0, func.coalesce(BrainItem.duration_s, 0) <= max_s)


def pick_for_deep_reading(limit: int, *, question_distance: float, now: datetime | None = None,
                          transcribe: bool = False, transcribe_max_s: int | None = None) -> list[int]:
    """Today's deep reads, in the requirement's order: recent saves → related to recent
    questions (within ``question_distance`` of one) → the rest, newest first."""
    _owner()
    if limit <= 0:
        return []
    now = now or _now()
    questions = recent_question_vectors(now=now)
    is_waiting = _waiting(transcribe, transcribe_max_s)
    picked: list[int] = []
    with memory_session() as session:
        recent = session.scalars(select(BrainItem.id).where(is_waiting, BrainItem.collected_at >= now - timedelta(days=RECENT_DAYS))
                                 .order_by(BrainItem.collected_at.desc(), BrainItem.id.desc()).limit(limit)).all()
        picked += list(recent)
        if len(picked) < limit:
            waiting = select(BrainItem.id).where(is_waiting)
            scores: dict[int, float] = {}
            for blob in questions:
                for row, distance in _knn(session, BrainItemVector, blob, 40, (BrainItemVector.item_id.in_(waiting),)):
                    if distance <= question_distance and row.item_id not in picked:
                        scores[row.item_id] = min(scores.get(row.item_id, 1.0), float(distance))
            picked += [i for i, _ in sorted(scores.items(), key=lambda p: (p[1], -p[0]))][: limit - len(picked)]
        if len(picked) < limit:
            rest = session.scalars(select(BrainItem.id).where(is_waiting, BrainItem.id.not_in(picked or [0]))
                                   .order_by(BrainItem.collected_at.desc(), BrainItem.id.desc())
                                   .limit(limit - len(picked))).all()
            picked += list(rest)
    return picked[:limit]


def deep_reads_in_progress() -> int:
    """Coarse items already picked for deep reading and not finished yet."""
    _owner()
    with memory_session() as session:
        return session.scalar(select(func.count(BrainItem.id)).where(
            BrainItem.depth == "coarse", BrainItem.stage.in_(IN_PROGRESS))) or 0


def depth_counts() -> dict[str, dict[str, int]]:
    """Per platform: deep items done, coarse items waiting, waiting for a transcription, being read."""
    _owner()
    out: dict[str, dict[str, int]] = {}
    with memory_session() as session:
        rows = session.execute(select(BrainItem.platform, BrainItem.depth, BrainItem.stage, BrainItem.needs_transcript,
                                      func.count(BrainItem.id))
                               .group_by(BrainItem.platform, BrainItem.depth, BrainItem.stage,
                                         BrainItem.needs_transcript)).all()
    for platform, depth, stage, needs_transcript, count in rows:
        bucket = out.setdefault(platform, {"deep": 0, "coarse": 0, "to_transcribe": 0, "reading": 0, "failed": 0})
        if stage == "failed":
            bucket["failed"] += count
        elif depth == "coarse":
            bucket["reading" if stage in IN_PROGRESS else "to_transcribe" if needs_transcript else "coarse"] += count
        elif stage == "done":
            bucket["deep"] += count
    return out


def deep_reads_started_since(since: datetime) -> int:
    """Daily deep reads already started: backlog-lane fetch jobs queued since `since`.

    Only queue_deep_reads() puts fetch jobs on the backlog lane (a retry or "read now" uses
    the realtime lane). Finished reads count too: the item turns "deep" when its pipeline
    ends, so filtering on depth would let the daily number refill all day. Items left for a
    transcription were not read, so another one takes their place.
    """
    _owner()
    left = select(BrainItem.id).where(BrainItem.needs_transcript == 1)
    with memory_session() as session:
        return session.scalar(select(func.count(BrainJob.id)).where(
            BrainJob.kind == "fetch", BrainJob.lane == "backlog", BrainJob.created_at >= since,
            BrainJob.item_id.not_in(left))) or 0
