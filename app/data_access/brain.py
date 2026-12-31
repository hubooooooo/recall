"""Second-brain content store: items, contents, insights, chunks, links, jobs.

Every table is a private, owner-scoped store (see session._PRIVATE_TABLES): the
ScopedSession filters reads and rejects forged owners on writes. All functions
here act for current_user() and must run inside user_scope(owner).

There are deliberately no database-level foreign keys between brain tables: the
generic isolation tests insert rows independently, and cascades are handled
explicitly in delete_item(). Vector BLOBs use the base 1024 x float32 encoding
(app.gateway.embeddings.vector_blob).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import (Float, Integer, LargeBinary, String, Text, UniqueConstraint, delete, func, or_,
                        select, update)
from sqlalchemy import DateTime as _DateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.data_access import IdentityRequired, current_user
from app.data_access.session import memory_session, write_session
from app.db import Base

CATEGORIES = (  # requirements §5.3: four top-level categories; the owner may rename them
    ("ai", "AI 与技术", 1),
    ("life", "人生观点与思维", 2),
    ("growth", "商业与个人成长", 3),
    ("edu", "教育与内容创作", 4),
)
CATEGORY_CODES = tuple(code for code, _, _ in CATEGORIES)
# Phase 1 shipped other codes and names; ensure_categories() moves them over.
LEGACY_CATEGORY_CODES = {"work": "growth", "other": "life"}
LEGACY_CATEGORY_NAMES = {"life": "人生观与思考"}
STAGES = ("queued", "fetching", "transcribing", "understanding", "embedding", "linking", "done", "failed", "coarse")
DEPTHS = ("deep", "coarse")  # coarse: imported old favourite, searchable by its metadata only (design §13.5)
RELATIONS = ("same_concept", "supports", "contradicts", "extends", "updates")
LANES = ("realtime", "backlog")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def DateTime():  # noqa: N802 - column type factory
    return _DateTime(timezone=True)


def _utc(value):
    """SQLite drops tzinfo on read; brain timestamps are always stored as UTC."""
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _owner() -> str:
    uid = current_user()
    if uid is None:
        raise IdentityRequired("Second-brain stores require a user scope")
    return uid


class BrainItem(Base):
    __tablename__ = "brain_items"
    __table_args__ = (UniqueConstraint("user_id", "platform", "external_id", name="brain_item_identity"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(256))
    canonical_url: Mapped[str] = mapped_column(Text, default="")
    origin: Mapped[str] = mapped_column(String(16), default="collected")  # collected / my_view
    via: Mapped[str] = mapped_column(String(32), default="share")  # share / sync / import
    title: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[str] = mapped_column(String(256), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    collected_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, index=True)
    lang: Mapped[str] = mapped_column(String(16), default="")
    duration_s: Mapped[float | None] = mapped_column(Float, default=None)
    cover_url: Mapped[str] = mapped_column(Text, default="")
    stage: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    category_code: Mapped[str] = mapped_column(String(16), default="")
    outdated_status: Mapped[str] = mapped_column(String(32), default="")  # "" / suspect / outdated
    outdated_reason: Mapped[str] = mapped_column(Text, default="")
    outdated_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    superseded_by: Mapped[int | None] = mapped_column(Integer, default=None)  # the newer item
    depth: Mapped[str] = mapped_column(String(16), default="deep")  # deep / coarse
    priority: Mapped[int] = mapped_column(Integer, default=0)
    # 1: a coarse item the daily batch looked at and left, because only a transcription gives its words
    needs_transcript: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, onupdate=_now)


class BrainContent(Base):
    """Body text or transcript, kept apart so item lists never load large fields."""
    __tablename__ = "brain_contents"
    __table_args__ = (UniqueConstraint("user_id", "item_id", name="brain_content_item"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    body_text: Mapped[str] = mapped_column(Text, default="")
    transcript_json: Mapped[str] = mapped_column(Text, default="[]")  # [{start, end, text}]
    transcript_source: Mapped[str] = mapped_column(String(32), default="none")  # platform_subtitle / asr / none
    raw_meta_json: Mapped[str] = mapped_column(Text, default="{}")


class BrainInsight(Base):
    __tablename__ = "brain_insights"
    __table_args__ = (UniqueConstraint("user_id", "item_id", name="brain_insight_item"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    summary_zh: Mapped[str] = mapped_column(Text, default="")
    points_json: Mapped[str] = mapped_column(Text, default="[]")
    quotes_json: Mapped[str] = mapped_column(Text, default="[]")
    concepts_json: Mapped[str] = mapped_column(Text, default="[]")
    actions_json: Mapped[str] = mapped_column(Text, default="[]")
    recall_note_zh: Mapped[str] = mapped_column(Text, default="")  # "you saw this before in …"
    injection_seen: Mapped[int] = mapped_column(Integer, default=0)
    timeliness: Mapped[str] = mapped_column(String(16), default="evergreen")  # evergreen / time_sensitive
    review_after: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    model: Mapped[str] = mapped_column(String(64), default="")
    prompt_version: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)


class BrainChunk(Base):
    __tablename__ = "brain_chunks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text, default="")
    t_start: Mapped[float | None] = mapped_column(Float, default=None)
    t_end: Mapped[float | None] = mapped_column(Float, default=None)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)


class BrainItemVector(Base):
    """Item-level vector (summary + points), used to find related items."""
    __tablename__ = "brain_item_vectors"
    __table_args__ = (UniqueConstraint("user_id", "item_id", name="brain_item_vector_item"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)


class BrainCategory(Base):
    __tablename__ = "brain_categories"
    __table_args__ = (UniqueConstraint("user_id", "code", name="brain_category_code"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(64), default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)


class BrainTopic(Base):
    __tablename__ = "brain_topics"
    __table_args__ = (UniqueConstraint("user_id", "name", name="brain_topic_name"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    category_code: Mapped[str] = mapped_column(String(16), default="")
    name: Mapped[str] = mapped_column(String(128), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    page_md: Mapped[str] = mapped_column(Text, default="")  # unused since phase 2 (page_json)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)  # "name：description"
    page_json: Mapped[str] = mapped_column(Text, default="")  # structured topic page (design §13.3-5)
    page_updated_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    page_full_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    page_item_count: Mapped[int] = mapped_column(Integer, default=0)  # items when the page was last written
    page_stale: Mapped[int] = mapped_column(Integer, default=0)
    last_item_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)


class BrainItemTopic(Base):
    __tablename__ = "brain_item_topics"
    __table_args__ = (UniqueConstraint("user_id", "item_id", "topic_id", name="brain_item_topic_pair"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    topic_id: Mapped[int] = mapped_column(Integer, index=True)
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(), default=_now)


class BrainConcept(Base):
    """A key concept (e.g. RAG, 复利): the third level of the knowledge map."""

    __tablename__ = "brain_concepts"
    __table_args__ = (UniqueConstraint("user_id", "norm", name="uq_brain_concept"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    norm: Mapped[str] = mapped_column(String(128), default="")  # normalised name, see normalise_concept()
    aliases_json: Mapped[str] = mapped_column(Text, default="[]")  # normalised aliases
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)


class BrainItemConcept(Base):
    __tablename__ = "brain_item_concepts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    concept_id: Mapped[int] = mapped_column(Integer, index=True)


class BrainSchedule(Base):
    """Last run of each periodic task (app.brain.scheduler)."""

    __tablename__ = "brain_schedule"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_brain_schedule"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)


class BrainLink(Base):
    __tablename__ = "brain_links"
    __table_args__ = (UniqueConstraint("user_id", "src_item_id", "dst_item_id", name="brain_link_pair"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    src_item_id: Mapped[int] = mapped_column(Integer, index=True)  # the newer item
    dst_item_id: Mapped[int] = mapped_column(Integer, index=True)  # the older, related item
    relation: Mapped[str] = mapped_column(String(16), default="same_concept")
    strength: Mapped[float] = mapped_column(Float, default=0.0)
    rationale_zh: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    digested_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)


class BrainJob(Base):
    __tablename__ = "brain_jobs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int | None] = mapped_column(Integer, default=None, index=True)
    kind: Mapped[str] = mapped_column(String(32))
    lane: Mapped[str] = mapped_column(String(16), default="realtime")
    priority: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued/running/done/failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    last_error: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, onupdate=_now)


class BrainSource(Base):
    """One collection location, e.g. Bilibili favourites or X own posts (design §5, §13.4)."""

    __tablename__ = "brain_sources"
    __table_args__ = (UniqueConstraint("user_id", "platform", "kind", name="uq_brain_source"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))  # favorites / likes / own_posts
    config_json: Mapped[str] = mapped_column(Text, default="{}")  # e.g. Bilibili folders on/off
    cursor_json: Mapped[str] = mapped_column(Text, default="{}")
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    interval_s: Mapped[int] = mapped_column(Integer, default=5400)
    status: Mapped[str] = mapped_column(String(32), default="new")  # new / ok / needs_login / failing / backoff
    ever_ok: Mapped[int] = mapped_column(Integer, default=0)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    last_error: Mapped[str] = mapped_column(Text, default="")
    fail_kind: Mapped[str] = mapped_column(String(32), default="")
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    failing_since: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    notified_kind: Mapped[str] = mapped_column(String(32), default="")  # one push per failure episode
    import_status: Mapped[str] = mapped_column(String(32), default="")  # "" / running / paused / done
    import_cursor_json: Mapped[str] = mapped_column(Text, default="{}")
    imported: Mapped[int] = mapped_column(Integer, default=0)
    import_started_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    import_done_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)


class BrainRun(Base):
    """One sync attempt of a source."""

    __tablename__ = "brain_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    source_id: Mapped[int] = mapped_column(Integer, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    ok: Mapped[int] = mapped_column(Integer, default=0)
    found: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    error_kind: Mapped[str] = mapped_column(String(32), default="")
    error_detail: Mapped[str] = mapped_column(Text, default="")
    sample_json: Mapped[str] = mapped_column(Text, default="")  # response structure only, no values
    diagnosis_json: Mapped[str] = mapped_column(Text, default="")


class BrainNotification(Base):
    """Every push the brain sends (also the in-app notification history)."""

    __tablename__ = "brain_notifications"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), default="")  # source_failure / test / …
    title: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(Text, default="")
    delivered: Mapped[int] = mapped_column(Integer, default=0)  # subscriptions that accepted it
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, index=True)


class BrainQuestion(Base):
    """Recent questions, to read related old favourites first (requirements §4.5)."""

    __tablename__ = "brain_questions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, index=True)


class BrainAction(Base):
    """To-dos the owner added from an item's suggestions (requirements §8, design §13.6-6)."""

    __tablename__ = "brain_actions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open / done / dropped
    remind_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None, index=True)
    reminded: Mapped[int] = mapped_column(Integer, default=0)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)


class BrainDigest(Base):
    """Daily new-link digests and weekly summaries (design §13.6-3/4)."""

    __tablename__ = "brain_digests"
    __table_args__ = (UniqueConstraint("user_id", "kind", "period_key", name="brain_digest_period"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="daily")  # daily / weekly
    period_key: Mapped[str] = mapped_column(String(16), default="")  # 2026-11-30 / 2026-W48
    title: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, index=True)


class BrainOutput(Base):
    """Drafts written from the owner's collection (requirements §7.2, design §13.6-7)."""

    __tablename__ = "brain_outputs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="write")  # write / course / think / review
    form: Mapped[str] = mapped_column(String(32), default="")
    topic_id: Mapped[int | None] = mapped_column(Integer, default=None)
    request: Mapped[str] = mapped_column(Text, default="")
    period_days: Mapped[int | None] = mapped_column(Integer, default=None)
    status: Mapped[str] = mapped_column(String(16), default="generating")  # generating / draft / final / failed
    title: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    sources_json: Mapped[str] = mapped_column(Text, default="[]")  # item ids in source-number order
    feedback_json: Mapped[str] = mapped_column(Text, default="[]")
    error: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(64), default="")
    prompt_version: Mapped[str] = mapped_column(String(48), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, onupdate=_now)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)


class BrainProposal(Base):
    """Topic clean-up suggestions that wait for the owner's decision (design §13.6-5)."""

    __tablename__ = "brain_proposals"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="merge")  # merge / rename
    category_code: Mapped[str] = mapped_column(String(16), default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending / applied / dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)


class BrainSetting(Base):
    """Owner preferences the web page can change (push times and switches)."""

    __tablename__ = "brain_settings"
    __table_args__ = (UniqueConstraint("user_id", "key", name="brain_setting_key"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64))
    value_json: Mapped[str] = mapped_column(Text, default="null")


class BrainThread(Base):
    """A conversation with the second brain, kept here so every device shows the same history."""

    __tablename__ = "brain_threads"
    __table_args__ = (UniqueConstraint("user_id", "key", name="brain_thread_key"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64))  # the client's conversation id (AG-UI threadId)
    title: Mapped[str] = mapped_column(Text, default="")
    about_item_id: Mapped[int | None] = mapped_column(Integer, default=None)  # "只问这一条" as last asked
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), default=_now, index=True)


class BrainThreadMessage(Base):
    """One question or reply of a conversation. Replies keep their validated citations in meta."""

    __tablename__ = "brain_thread_messages"
    __table_args__ = (UniqueConstraint("user_id", "thread_id", "key", name="brain_thread_message_key"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    thread_id: Mapped[int] = mapped_column(Integer, index=True)
    key: Mapped[str] = mapped_column(String(64))  # message id: the client's for questions, ours for replies
    role: Mapped[str] = mapped_column(String(16), default="user")  # user / assistant
    kind: Mapped[str] = mapped_column(String(16), default="text")  # text / error / stopped
    content: Mapped[str] = mapped_column(Text, default="")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)


class BrainDeviceToken(Base):
    """iPhone Shortcut tokens; only the SHA-256 of the token is stored."""
    __tablename__ = "brain_device_tokens"
    __table_args__ = (UniqueConstraint("token_hash", name="brain_device_token_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    device_name: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(), default=None)


class BrainPushSubscription(Base):
    __tablename__ = "brain_push_subscriptions"
    __table_args__ = (UniqueConstraint("user_id", "endpoint", name="brain_push_endpoint"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(Text)
    keys_json: Mapped[str] = mapped_column(Text, default="{}")
    device_name: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now)


class BrainUsage(Base):
    __tablename__ = "brain_usage"
    __table_args__ = (UniqueConstraint("user_id", "day", "lane", "task", name="brain_usage_key"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    day: Mapped[str] = mapped_column(String(10))
    lane: Mapped[str] = mapped_column(String(16), default="realtime")
    task: Mapped[str] = mapped_column(String(32), default="")
    calls: Mapped[int] = mapped_column(Integer, default=0)
    est_tokens: Mapped[int] = mapped_column(Integer, default=0)


# ---------------------------------------------------------------- helpers

def _row(row) -> dict[str, Any] | None:
    if row is None:
        return None
    data = {c.name: _utc(getattr(row, c.name)) for c in row.__table__.columns}
    for key in [k for k in data if k.endswith("_json")]:
        try:
            data[key[:-5]] = json.loads(data.pop(key) or "null")
        except json.JSONDecodeError:
            data[key[:-5]] = None
    data.pop("embedding", None)
    return data


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------- categories

def ensure_categories() -> None:
    """Create the four categories; move phase-1 codes and default names to the requirement's set."""
    uid = _owner()
    with write_session() as session:
        rows = {r.code: r for r in session.scalars(select(BrainCategory)).all()}
        for legacy, target in LEGACY_CATEGORY_CODES.items():
            if legacy not in rows:
                continue
            for model in (BrainItem, BrainTopic):
                session.execute(update(model).where(model.category_code == legacy).values(category_code=target))
            session.delete(rows.pop(legacy))
        defaults = {code: name for code, name, _ in CATEGORIES}
        for code, old_name in LEGACY_CATEGORY_NAMES.items():
            if code in rows and rows[code].name == old_name:  # never overwrite a name the owner chose
                rows[code].name = defaults[code]
        for code, name, sort in CATEGORIES:
            if code not in rows:
                session.add(BrainCategory(user_id=uid, code=code, name=name, sort=sort))


def rename_category(code: str, name: str) -> dict | None:
    _owner()
    name = (name or "").strip()[:64]
    if code not in CATEGORY_CODES or not name:
        return None
    with write_session() as session:
        row = session.scalar(select(BrainCategory).where(BrainCategory.code == code))
        if row is None:
            return None
        row.name = name
        session.flush()
        return _row(row)


def list_categories() -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainCategory).order_by(BrainCategory.sort)).all()
        return [_row(r) for r in rows]


# ---------------------------------------------------------------- items

def upsert_item(*, platform: str, external_id: str, canonical_url: str = "", via: str = "share",
                origin: str = "collected", **fields) -> tuple[dict, bool]:
    """Insert a new item, or return the existing one. Returns (item, created)."""
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainItem).where(BrainItem.platform == platform,
                                                     BrainItem.external_id == external_id))
        if row is not None:
            return _row(row), False
        row = BrainItem(user_id=uid, platform=platform, external_id=external_id,
                        canonical_url=canonical_url, via=via, origin=origin, **fields)
        session.add(row)
        session.flush()
        return _row(row), True


def get_item(item_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainItem, item_id))


def get_items(item_ids: Iterable[int]) -> dict[int, dict]:
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainItem).where(BrainItem.id.in_(ids))).all()
        return {r.id: _row(r) for r in rows}


def update_item(item_id: int, **fields) -> dict | None:
    _owner()
    fields.pop("user_id", None)
    with write_session() as session:
        row = session.get(BrainItem, item_id)
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        session.flush()
        return _row(row)


def list_items(*, limit: int = 30, before_id: int | None = None, stage: str | None = None,
               category: str | None = None, platform: str | None = None, depth: str | None = None,
               topic_id: int | None = None) -> list[dict]:
    _owner()
    query = select(BrainItem)
    if before_id:
        query = query.where(BrainItem.id < before_id)
    if stage == "processing":  # any stage still on its way to done (the library's 处理中 filter)
        query = query.where(BrainItem.stage.in_(STAGES[:6]))
    elif stage in ("coarse", "to_transcribe"):  # waiting to be read / waiting for a transcription
        query = query.where(BrainItem.stage == "coarse", BrainItem.needs_transcript == int(stage == "to_transcribe"))
    elif stage:
        query = query.where(BrainItem.stage == stage)
    if category:
        query = query.where(BrainItem.category_code == category)
    if platform:
        query = query.where(BrainItem.platform == platform)
    if depth:
        query = query.where(BrainItem.depth == depth)
    if topic_id is not None:
        query = query.where(BrainItem.id.in_(select(BrainItemTopic.item_id).where(BrainItemTopic.topic_id == topic_id)))
    with memory_session() as session:
        rows = session.scalars(query.order_by(BrainItem.id.desc()).limit(max(1, min(limit, 200)))).all()
        return [_row(r) for r in rows]


def stage_counts() -> dict[str, int]:
    _owner()
    with memory_session() as session:
        rows = session.execute(select(BrainItem.stage, func.count(BrainItem.id)).group_by(BrainItem.stage)).all()
        return {stage: count for stage, count in rows}


def delete_item(item_id: int) -> bool:
    """Delete an item and everything derived from it (no DB-level cascades)."""
    _owner()
    from app.data_access import brain_search

    with write_session() as session:
        if session.get(BrainItem, item_id) is None:
            return False
        _purge_item_rows(session, item_id)
        session.execute(delete(BrainJob).where(BrainJob.item_id == item_id))
        session.execute(delete(BrainItem).where(BrainItem.id == item_id))
        brain_search.remove_item(item_id, session=session)
        return True


def purge_orphan_rows(item_id: int) -> None:
    """Remove what a job wrote for an item that was deleted while the job ran."""
    _owner()
    from app.data_access import brain_search

    with write_session() as session:
        if session.get(BrainItem, item_id) is not None:
            return
        _purge_item_rows(session, item_id)
        brain_search.remove_item(item_id, session=session)


def _purge_item_rows(session, item_id: int) -> None:
    """Delete an item's dependent rows; topics and concepts it belonged to get fresh counts."""
    topic_ids = set(session.scalars(select(BrainItemTopic.topic_id).where(BrainItemTopic.item_id == item_id)))
    concept_ids = set(session.scalars(select(BrainItemConcept.concept_id).where(BrainItemConcept.item_id == item_id)))
    for model in (BrainContent, BrainInsight, BrainChunk, BrainItemVector, BrainItemTopic, BrainItemConcept,
                  BrainAction):
        session.execute(delete(model).where(model.item_id == item_id))
    session.execute(delete(BrainLink).where(or_(BrainLink.src_item_id == item_id,
                                                BrainLink.dst_item_id == item_id)))
    session.flush()
    for tid in topic_ids:
        count = session.scalar(select(func.count(BrainItemTopic.id)).where(BrainItemTopic.topic_id == tid)) or 0
        session.execute(update(BrainTopic).where(BrainTopic.id == tid).values(item_count=count, page_stale=1))
    for cid in concept_ids:
        count = session.scalar(select(func.count(BrainItemConcept.id)).where(BrainItemConcept.concept_id == cid)) or 0
        session.execute(update(BrainConcept).where(BrainConcept.id == cid).values(item_count=count))


# ---------------------------------------------------------------- content & insight

def save_content(item_id: int, *, body_text: str | None = None, transcript: list | None = None,
                 transcript_source: str | None = None, raw_meta: dict | None = None) -> None:
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainContent).where(BrainContent.item_id == item_id))
        if row is None:
            row = BrainContent(user_id=uid, item_id=item_id)
            session.add(row)
        if body_text is not None:
            row.body_text = body_text
        if transcript is not None:
            row.transcript_json = _dumps(transcript)
        if transcript_source is not None:
            row.transcript_source = transcript_source
        if raw_meta is not None:
            # Merged in the same transaction: a note shared again must not wipe what a sync stored
            # (prefetched text, description), and the worker must not drop a note written meanwhile.
            try:
                current = json.loads(row.raw_meta_json or "{}")
            except ValueError:
                current = {}
            row.raw_meta_json = _dumps({**(current if isinstance(current, dict) else {}), **raw_meta})


def get_content(item_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.scalar(select(BrainContent).where(BrainContent.item_id == item_id)))


def save_insight(item_id: int, insight: dict, *, model: str, prompt_version: str) -> dict:
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainInsight).where(BrainInsight.item_id == item_id))
        if row is None:
            row = BrainInsight(user_id=uid, item_id=item_id)
            session.add(row)
        row.summary_zh = insight.get("summary_zh", "")
        row.points_json = _dumps(insight.get("points", []))
        row.quotes_json = _dumps(insight.get("quotes", []))
        row.concepts_json = _dumps(insight.get("concepts", []))
        row.actions_json = _dumps(insight.get("actions", []))
        row.injection_seen = int(bool(insight.get("injection_seen")))
        row.timeliness = insight.get("timeliness", "evergreen")
        row.review_after = insight.get("review_after")
        row.model, row.prompt_version, row.created_at = model, prompt_version, _now()
        session.flush()
        return _row(row)


def set_recall_note(item_id: int, note: str) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainInsight).where(BrainInsight.item_id == item_id)
                        .values(recall_note_zh=(note or "")[:500]))


def get_insight(item_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.scalar(select(BrainInsight).where(BrainInsight.item_id == item_id)))


def get_insights(item_ids: Iterable[int]) -> dict[int, dict]:
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainInsight).where(BrainInsight.item_id.in_(ids))).all()
        return {r.item_id: _row(r) for r in rows}


# ---------------------------------------------------------------- chunks & vectors

def replace_chunks(item_id: int, chunks: list[dict]) -> list[int]:
    """chunks: [{seq, text, t_start, t_end, embedding(bytes|None)}]"""
    uid = _owner()
    with write_session() as session:
        session.execute(delete(BrainChunk).where(BrainChunk.item_id == item_id))
        rows = [BrainChunk(user_id=uid, item_id=item_id, seq=c.get("seq", i), text=c["text"],
                           t_start=c.get("t_start"), t_end=c.get("t_end"), embedding=c.get("embedding"))
                for i, c in enumerate(chunks)]
        session.add_all(rows)
        session.flush()
        return [r.id for r in rows]


def get_chunks(chunk_ids: Iterable[int]) -> list[dict]:
    ids = sorted({int(i) for i in chunk_ids})
    if not ids:
        return []
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainChunk).where(BrainChunk.id.in_(ids))).all()
        return [_row(r) for r in rows]


def item_chunks(item_id: int) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainChunk).where(BrainChunk.item_id == item_id)
                               .order_by(BrainChunk.seq)).all()
        return [_row(r) for r in rows]


def set_item_vector(item_id: int, blob: bytes) -> None:
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainItemVector).where(BrainItemVector.item_id == item_id))
        if row is None:
            session.add(BrainItemVector(user_id=uid, item_id=item_id, embedding=blob))
        else:
            row.embedding = blob


def get_item_vector(item_id: int) -> bytes | None:
    _owner()
    with memory_session() as session:
        return session.scalar(select(BrainItemVector.embedding).where(BrainItemVector.item_id == item_id))


# ---------------------------------------------------------------- topics

def assign_topics(item_id: int, category_code: str, topics: list[dict]) -> list[dict]:
    """topics: [{name, description}] matched by exact name (or created), then linked to the item.

    The pipeline resolves near-synonyms with topic vectors first (app.brain.knowledge);
    this exact-name path is for callers without embeddings.
    """
    from app.data_access import brain_knowledge as knowledge

    ids = []
    for t in topics[:3]:
        name = (t.get("name") or "").strip()[:128]
        if not name:
            continue
        found = knowledge.find_topic(name) or knowledge.create_topic(name, category_code,
                                                                     description=t.get("description") or "")
        ids.append(found["id"])
    return knowledge.set_item_topics(item_id, ids)


def list_topics(*, limit: int = 200) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainTopic).order_by(BrainTopic.item_count.desc(), BrainTopic.id)
                               .limit(limit)).all()
        return [_row(r) for r in rows]


def item_topics(item_ids: Iterable[int]) -> dict[int, list[dict]]:
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    _owner()
    out: dict[int, list[dict]] = {i: [] for i in ids}
    with memory_session() as session:
        rows = session.execute(select(BrainItemTopic.item_id, BrainTopic)
                               .join(BrainTopic, BrainTopic.id == BrainItemTopic.topic_id)
                               .where(BrainItemTopic.item_id.in_(ids))).all()
        for item_id, topic in rows:
            out[item_id].append({"id": topic.id, "name": topic.name, "category_code": topic.category_code})
    return out


# ---------------------------------------------------------------- links

def save_links(src_item_id: int, links: list[dict]) -> int:
    """links: [{dst_item_id, relation, strength, rationale_zh}]; replaces src's outgoing links.

    One row per (src, dst) pair: when a model judges the same older item twice, the
    strongest judgement is kept (brain_link_pair would reject the second row).
    """
    uid = _owner()
    best: dict[int, dict] = {}
    for link in links:
        dst = int(link["dst_item_id"])
        if dst == src_item_id or link.get("relation") not in RELATIONS:
            continue
        if dst not in best or float(link.get("strength", 0)) > float(best[dst].get("strength", 0)):
            best[dst] = link
    with write_session() as session:
        session.execute(delete(BrainLink).where(BrainLink.src_item_id == src_item_id))
        for dst, link in best.items():
            session.add(BrainLink(user_id=uid, src_item_id=src_item_id, dst_item_id=dst,
                                  relation=link["relation"], strength=float(link.get("strength", 0)),
                                  rationale_zh=(link.get("rationale_zh") or "")[:500]))
        return len(best)


def links_for(item_id: int) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainLink).where(or_(BrainLink.src_item_id == item_id,
                                                           BrainLink.dst_item_id == item_id))
                               .order_by(BrainLink.strength.desc())).all()
        return [_row(r) for r in rows]


# ---------------------------------------------------------------- jobs

def enqueue_job(kind: str, *, item_id: int | None = None, lane: str = "realtime", priority: int = 0,
                payload: dict | None = None, run_after: datetime | None = None,
                max_attempts: int = 3) -> dict:
    """Queue a job unless the same one is already queued or running.

    "The same" is (kind, item) for item jobs and (kind, payload) for item-less jobs,
    e.g. one topic_page job per topic.
    """
    uid = _owner()
    same = (BrainJob.item_id == item_id) if item_id is not None else (
        BrainJob.item_id.is_(None) & (BrainJob.payload_json == _dumps(payload or {})))
    with write_session() as session:
        existing = session.scalar(select(BrainJob).where(BrainJob.kind == kind, same,
                                                         BrainJob.status.in_(("queued", "running"))))
        if existing is not None:
            return _row(existing)
        row = BrainJob(user_id=uid, item_id=item_id, kind=kind, lane=lane, priority=priority,
                       payload_json=_dumps(payload or {}), run_after=run_after or _now(),
                       max_attempts=max_attempts)
        session.add(row)
        session.flush()
        return _row(row)


def claim_jobs(kinds: Iterable[str], *, limit: int = 1, lease_s: int = 600,
               lanes: Iterable[str] = LANES) -> list[dict]:
    """Atomically lease runnable jobs: queued and due, or running with an expired lease."""
    _owner()
    now = _now()
    kinds, lanes = list(kinds), list(lanes)
    if not kinds or limit <= 0:
        return []
    with write_session() as session:  # BEGIN IMMEDIATE: one claimer at a time across processes
        # A job whose lease ran out was interrupted (the worker was killed or crashed while running
        # it). Once that has used up its attempts it fails instead of looping every lease period.
        stuck = session.scalars(select(BrainJob).where(
            BrainJob.kind.in_(kinds), BrainJob.lane.in_(lanes), BrainJob.status == "running",
            BrainJob.lease_until < now, BrainJob.attempts >= BrainJob.max_attempts)).all()
        for row in stuck:
            row.status, row.lease_until = "failed", None
            row.last_error = (f"任务运行中被中断 {row.attempts} 次，已停止重试；"
                              f"{row.last_error}")[:2000]
            if row.item_id is not None:
                item = session.get(BrainItem, row.item_id)
                if item is not None:
                    item.stage, item.error = "failed", f"{row.kind}：任务运行中被中断，点重试再来一次"
        session.flush()  # the claim below must not pick these up again
        rows = session.scalars(
            select(BrainJob).where(
                BrainJob.kind.in_(kinds), BrainJob.lane.in_(lanes),
                or_((BrainJob.status == "queued") & (BrainJob.run_after <= now),
                    (BrainJob.status == "running") & (BrainJob.lease_until < now)))
            .order_by((BrainJob.lane == "realtime").desc(), BrainJob.priority.desc(), BrainJob.id)
            .limit(limit)).all()
        for row in rows:
            row.status, row.attempts, row.lease_until = "running", row.attempts + 1, now + timedelta(seconds=lease_s)
        session.flush()
        return [_row(r) for r in rows]


def extend_lease(job_id: int, lease_s: int = 600) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainJob).where(BrainJob.id == job_id, BrainJob.status == "running")
                        .values(lease_until=_now() + timedelta(seconds=lease_s)))


def finish_job(job_id: int) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainJob).where(BrainJob.id == job_id)
                        .values(status="done", lease_until=None, last_error=""))


def fail_job(job_id: int, error: str, *, retry_in_s: int = 60, permanent: bool = False) -> dict | None:
    """Retry with backoff until max_attempts; returns the updated job."""
    _owner()
    with write_session() as session:
        row = session.get(BrainJob, job_id)
        if row is None:
            return None
        row.last_error, row.lease_until = error[:2000], None
        if permanent or row.attempts >= row.max_attempts:
            row.status = "failed"
        else:
            row.status = "queued"
            row.run_after = _now() + timedelta(seconds=retry_in_s * (2 ** max(0, row.attempts - 1)))
        session.flush()
        return _row(row)


def defer_job(job_id: int, seconds: int, reason: str = "", *, last: bool = False) -> None:
    """Requeue without spending an attempt (e.g. the daily model quota is used up); ``last`` puts it
    behind the other jobs of its lane, further back each time."""
    _owner()
    with write_session() as session:
        row = session.get(BrainJob, job_id)
        if row is not None:
            row.status, row.lease_until = "queued", None
            row.attempts = max(0, row.attempts - 1)
            row.run_after = _now() + timedelta(seconds=max(1, seconds))
            row.last_error = reason[:2000]
            if last:
                row.priority = min(0, row.priority) - 1


def update_job_payload(job_id: int, **fields) -> None:
    """Merge fields into a job's payload; it survives the job's own retries (same row)."""
    _owner()
    with write_session() as session:
        row = session.get(BrainJob, job_id)
        if row is None:
            return
        try:
            payload = json.loads(row.payload_json or "{}")
        except ValueError:
            payload = {}
        row.payload_json = _dumps({**(payload if isinstance(payload, dict) else {}), **fields})


AUTO_RETRY_SKIP = ("Permanent:", "unknown job kind", "BrainLLMError: not_configured")


def retryable_failed_items(*, failed_before: datetime, max_auto: int, limit: int = 50) -> list[dict]:
    """Failed items whose last job used up its attempts on a passing problem (a network blip, a
    site that answered badly, a crash) rather than a permanent one, and that were automatically
    retried fewer than max_auto times: [{item_id, kind, lane, priority, auto_retry}]."""
    _owner()

    def utc(value: datetime) -> datetime:  # SQLite hands back naive UTC; compare like with like
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    cutoff = utc(failed_before)
    out: list[dict] = []
    seen: set[int] = set()
    with memory_session() as session:
        rows = session.execute(
            select(BrainJob).join(BrainItem, BrainItem.id == BrainJob.item_id)
            .where(BrainItem.stage == "failed", BrainJob.item_id.is_not(None))
            .order_by(BrainJob.item_id, BrainJob.id.desc())).scalars().all()
        for job in rows:
            if job.item_id in seen:
                continue
            seen.add(job.item_id)  # only the item's latest job tells why it stopped
            if job.status != "failed" or job.updated_at is None or utc(job.updated_at) >= cutoff:
                continue
            if (job.last_error or "").startswith(AUTO_RETRY_SKIP):
                continue
            try:
                done = int(json.loads(job.payload_json or "{}").get("auto_retry") or 0)
            except (ValueError, AttributeError):
                done = 0
            if done >= max_auto:
                continue
            out.append({"item_id": job.item_id, "kind": job.kind, "lane": job.lane, "priority": job.priority,
                        "auto_retry": done})
            if len(out) >= limit:
                break
    return out


def wake_pending_job(kind: str, **payload_match) -> bool:
    """If an item-less job of this kind whose payload contains payload_match is queued or running,
    make a queued one due now and return True (e.g. resuming an import must not start a second chain)."""
    _owner()
    with write_session() as session:
        rows = session.scalars(select(BrainJob).where(BrainJob.kind == kind, BrainJob.item_id.is_(None),
                                                      BrainJob.status.in_(("queued", "running")))).all()
        for row in rows:
            try:
                payload = json.loads(row.payload_json or "{}")
            except ValueError:
                continue
            if all(payload.get(k) == v for k, v in payload_match.items()):
                if row.status == "queued":
                    row.run_after = _now()
                return True
        return False


def move_queued_jobs(kind: str, *, lane: str, priority: int = 0) -> int:
    """Move queued jobs of one kind to another lane and make them due now (e.g. topic pages that
    kept losing the backlog quota to deep reading). Running jobs are left alone."""
    _owner()
    with write_session() as session:
        rows = session.scalars(select(BrainJob).where(BrainJob.kind == kind, BrainJob.status == "queued",
                                                      BrainJob.lane != lane)).all()
        for row in rows:
            row.lane, row.priority, row.run_after = lane, priority, _now()
        return len(rows)


def job_counts() -> dict[str, dict[str, int]]:
    _owner()
    with memory_session() as session:
        rows = session.execute(select(BrainJob.kind, BrainJob.status, func.count(BrainJob.id))
                               .group_by(BrainJob.kind, BrainJob.status)).all()
    out: dict[str, dict[str, int]] = {}
    for kind, status, count in rows:
        out.setdefault(kind, {})[status] = count
    return out


def item_jobs(item_id: int) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainJob).where(BrainJob.item_id == item_id).order_by(BrainJob.id)).all()
        return [_row(r) for r in rows]


# ---------------------------------------------------------------- device tokens

def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def add_device_token(token: str, device_name: str) -> dict:
    uid = _owner()
    with write_session() as session:
        row = BrainDeviceToken(user_id=uid, token_hash=token_hash(token), device_name=device_name[:64])
        session.add(row)
        session.flush()
        return _row(row)


def list_device_tokens() -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainDeviceToken).order_by(BrainDeviceToken.id)).all()
        return [{k: v for k, v in _row(r).items() if k != "token_hash"} for r in rows]


def revoke_device_token(token_id: int) -> bool:
    _owner()
    with write_session() as session:
        return bool(session.execute(delete(BrainDeviceToken).where(BrainDeviceToken.id == token_id)).rowcount)


def device_token_owner(token: str) -> str | None:
    """Resolve a device token to its owner. Runs in system_scope (before identity is known)."""
    if current_user() is not None:
        raise PermissionError("Token lookup must run before a user identity is installed")
    digest = token_hash(token)
    with memory_session() as session:
        row = session.scalar(select(BrainDeviceToken).where(BrainDeviceToken.token_hash == digest))
        if row is None:
            return None
        row.last_used_at = _now()
        return row.user_id


# ---------------------------------------------------------------- push subscriptions

def save_push_subscription(endpoint: str, keys: dict, device_name: str = "") -> dict:
    uid = _owner()
    with write_session() as session:
        row = session.scalar(select(BrainPushSubscription).where(BrainPushSubscription.endpoint == endpoint))
        if row is None:
            row = BrainPushSubscription(user_id=uid, endpoint=endpoint)
            session.add(row)
        row.keys_json, row.device_name = _dumps(keys), device_name[:64]
        session.flush()
        return _row(row)


def list_push_subscriptions() -> list[dict]:
    _owner()
    with memory_session() as session:
        return [_row(r) for r in session.scalars(select(BrainPushSubscription)).all()]


def delete_push_subscription(endpoint: str) -> bool:
    _owner()
    with write_session() as session:
        return bool(session.execute(delete(BrainPushSubscription)
                                    .where(BrainPushSubscription.endpoint == endpoint)).rowcount)


# ---------------------------------------------------------------- usage

def record_usage(task: str, *, lane: str = "realtime", est_tokens: int = 0, day: str | None = None,
                 calls: int = 1) -> None:
    uid = _owner()
    day = day or _now().astimezone().strftime("%Y-%m-%d")
    with write_session() as session:
        row = session.scalar(select(BrainUsage).where(BrainUsage.day == day, BrainUsage.lane == lane,
                                                      BrainUsage.task == task))
        if row is None:
            row = BrainUsage(user_id=uid, day=day, lane=lane, task=task)
            session.add(row)
        row.calls = max(0, (row.calls or 0) + int(calls))
        row.est_tokens = (row.est_tokens or 0) + int(est_tokens)


def reserve_usage(task: str, *, lane: str, quota: int, day: str | None = None) -> bool:
    """Count one call against the lane's daily quota if any is left; False when it is used up.
    Check and count are one write transaction (BEGIN IMMEDIATE), so the web service and the
    worker cannot both take the last call."""
    uid = _owner()
    day = day or _now().astimezone().strftime("%Y-%m-%d")
    with write_session() as session:
        used = session.scalar(select(func.sum(BrainUsage.calls)).where(BrainUsage.day == day,
                                                                       BrainUsage.lane == lane)) or 0
        if used >= quota:
            return False
        row = session.scalar(select(BrainUsage).where(BrainUsage.day == day, BrainUsage.lane == lane,
                                                      BrainUsage.task == task))
        if row is None:
            row = BrainUsage(user_id=uid, day=day, lane=lane, task=task, calls=0, est_tokens=0)
            session.add(row)
        row.calls = (row.calls or 0) + 1
        return True


def insight_stats(*, months: int = 12, days: int = 14, now: datetime | None = None) -> dict:
    """Counts for the insights page, no model call: items saved per month and platform, items per
    category (deep-read or not), links per relation, model calls per day and lane."""
    _owner()
    now = now or _now()
    local = now.astimezone()
    first_month = (local.year * 12 + local.month - 1) - (months - 1)
    month_keys = [f"{(first_month + i) // 12}-{(first_month + i) % 12 + 1:02d}" for i in range(months)]
    day_keys = [(local - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d") for i in range(days)]
    with memory_session() as session:
        items = session.execute(select(BrainItem.platform, BrainItem.collected_at, BrainItem.category_code,
                                       BrainItem.depth, BrainItem.stage)).all()
        relations = session.execute(select(BrainLink.relation, func.count(BrainLink.id)).group_by(BrainLink.relation)).all()
        usage = session.execute(select(BrainUsage.day, BrainUsage.lane, func.sum(BrainUsage.calls))
                                .where(BrainUsage.day >= day_keys[0]).group_by(BrainUsage.day, BrainUsage.lane)).all()
    monthly = {k: {} for k in month_keys}
    categories: dict[str, dict[str, int]] = {}
    for platform, collected, category, depth, stage in items:
        when = _utc(collected)
        if when is not None:
            key = when.astimezone().strftime("%Y-%m")
            if key in monthly:
                monthly[key][platform] = monthly[key].get(platform, 0) + 1
        if category:
            c = categories.setdefault(category, {"items": 0, "deep": 0})
            c["items"] += 1
            c["deep"] += 1 if depth == "deep" and stage == "done" else 0
    per_day = {k: {"realtime": 0, "backlog": 0} for k in day_keys}
    for day, lane, calls in usage:
        if day in per_day:
            per_day[day][lane] = per_day[day].get(lane, 0) + int(calls or 0)
    return {"monthly": [{"month": k, **v} for k, v in monthly.items()],
            "categories": categories,
            "relations": {r: int(n) for r, n in relations},
            "usage": [{"day": k, **v} for k, v in per_day.items()],
            "total": len(items)}


def usage_for_day(day: str | None = None) -> dict[str, int]:
    """Calls per lane for a local day."""
    _owner()
    day = day or _now().astimezone().strftime("%Y-%m-%d")
    with memory_session() as session:
        rows = session.execute(select(BrainUsage.lane, func.sum(BrainUsage.calls))
                               .where(BrainUsage.day == day).group_by(BrainUsage.lane)).all()
        return {lane: int(calls) for lane, calls in rows if calls}  # a refunded reservation leaves 0
