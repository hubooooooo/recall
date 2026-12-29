"""Full-text (FTS5 trigram) and vector search over the owner's brain content.

The FTS table is a raw SQLite virtual table, so the ScopedSession cannot add
owner predicates to it: every statement here binds user_id = current_user()
explicitly. Vector search uses sqlite-vec when loadable (exact cosine) and
falls back to Python cosine.
SQLite only; the Postgres RLS deployment does not cover the second brain.
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
import struct
import threading

from sqlalchemy import func, select, text

from app.data_access import IdentityRequired, current_user
from app.data_access.brain import BrainChunk, BrainConcept, BrainItem, BrainItemVector, BrainTopic
from app.data_access.session import memory_session

log = logging.getLogger(__name__)
_fallback_lock = threading.Lock()
_fallback_logged = False

FTS_DDL = ("CREATE VIRTUAL TABLE IF NOT EXISTS brain_fts USING fts5("
           "title, body, user_id UNINDEXED, item_id UNINDEXED, tokenize='trigram')")


def _load_sqlite_vec(connection) -> None:
    import sqlite_vec

    try:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
    finally:
        connection.enable_load_extension(False)


def _has_sqlite_vec(session) -> bool:
    """Load sqlite-vec once per connection; remember when it cannot load."""
    global _fallback_logged
    connection = session.connection()
    if "memory_sqlite_vec" not in connection.info:
        try:
            _load_sqlite_vec(connection.connection.driver_connection)
        except (ImportError, AttributeError, OSError, sqlite3.Error):
            connection.info["memory_sqlite_vec"] = False
            with _fallback_lock:
                if not _fallback_logged:
                    log.warning("sqlite-vec unavailable; brain search uses user-scoped Python cosine")
                    _fallback_logged = True
        else:
            connection.info["memory_sqlite_vec"] = True
    return connection.info["memory_sqlite_vec"]


def _owner() -> str:
    uid = current_user()
    if uid is None:
        raise IdentityRequired("Brain search requires a user scope")
    return uid


def _ensure(session) -> None:
    connection = session.connection()
    if not connection.info.get("brain_fts_ready"):
        session.execute(text(FTS_DDL))
        connection.info["brain_fts_ready"] = True


def index_item(item_id: int, title: str, body: str) -> None:
    """(Re)index one item: title plus summary/points/transcript text."""
    uid = _owner()
    with memory_session() as session:
        _ensure(session)
        session.execute(text("DELETE FROM brain_fts WHERE user_id = :u AND item_id = :i"),
                        {"u": uid, "i": item_id})
        session.execute(text("INSERT INTO brain_fts (title, body, user_id, item_id) VALUES (:t, :b, :u, :i)"),
                        {"t": title or "", "b": body or "", "u": uid, "i": item_id})


def remove_item(item_id: int, *, session=None) -> None:
    uid = _owner()
    if session is not None:
        _ensure(session)
        session.execute(text("DELETE FROM brain_fts WHERE user_id = :u AND item_id = :i"), {"u": uid, "i": item_id})
        return
    with memory_session() as own:
        remove_item(item_id, session=own)


def _fts_query(query: str) -> tuple[str, list[str]]:
    """Split into phrases: >=3 chars go to MATCH (trigram); shorter ones to LIKE."""
    terms = [t for t in re.findall(r"[\w㐀-鿿]+", query.lower()) if t]
    long_terms = [t for t in terms if len(t) >= 3]
    short_terms = [t for t in terms if len(t) < 3]
    match = " OR ".join('"' + t.replace('"', '""') + '"' for t in long_terms[:16])
    return match, short_terms[:8]


def search_text(query: str, k: int = 20) -> list[dict]:
    """Return [{item_id, score, snippet}] best first. Score is a positive relevance."""
    uid = _owner()
    match, short = _fts_query(query)
    if (not match and not short) or k <= 0:
        return []
    with memory_session() as session:
        _ensure(session)
        if match:
            rows = session.execute(text(
                "SELECT item_id, -bm25(brain_fts) AS score, snippet(brain_fts, -1, '[', ']', '…', 24) "
                "FROM brain_fts WHERE brain_fts MATCH :q AND user_id = :u ORDER BY bm25(brain_fts) LIMIT :k"),
                {"q": match, "u": uid, "k": k}).all()
        else:
            like = " AND ".join(f"(title LIKE :p{i} OR body LIKE :p{i})" for i in range(len(short)))
            params = {f"p{i}": f"%{t}%" for i, t in enumerate(short)}
            rows = session.execute(text(
                f"SELECT item_id, 1.0, substr(body, 1, 80) FROM brain_fts WHERE user_id = :u AND {like} "
                "ORDER BY rowid DESC LIMIT :k"), {"u": uid, "k": k, **params}).all()
        return [{"item_id": int(i), "score": float(s), "snippet": snip} for i, s, snip in rows]


def _cos_dist(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a) * sum(y * y for y in b)) or 1.0
    return 1.0 - max(-1.0, min(1.0, dot / norm))


def _knn(session, model, blob: bytes, k: int, extra=()):
    predicates = (model.embedding.is_not(None), *extra)
    if _has_sqlite_vec(session):
        distance = func.vec_distance_cosine(model.embedding, blob).label("distance")
        return session.execute(select(model, distance).where(*predicates)
                               .order_by(distance, model.id).limit(k)).all()
    query = struct.unpack("<1024f", blob)
    rows = session.scalars(select(model).where(*predicates)).all()
    scored = [(r, _cos_dist(query, struct.unpack("<1024f", r.embedding))) for r in rows]
    return sorted(scored, key=lambda p: (p[1], p[0].id))[:k]


def knn_chunks(blob: bytes, k: int = 20, *, item_id: int | None = None) -> list[dict]:
    """Nearest chunks: [{chunk_id, item_id, distance}] (scoped by ScopedSession)."""
    _owner()
    extra = (BrainChunk.item_id == item_id,) if item_id is not None else ()
    with memory_session() as session:
        rows = _knn(session, BrainChunk, blob, k, extra)
        return [{"chunk_id": r.id, "item_id": r.item_id, "distance": float(d)} for r, d in rows]


def knn_items(blob: bytes, k: int = 20, *, exclude_item_id: int | None = None) -> list[dict]:
    """Nearest items by item vector: [{item_id, distance}]."""
    _owner()
    extra = (BrainItemVector.item_id != exclude_item_id,) if exclude_item_id else ()
    with memory_session() as session:
        rows = _knn(session, BrainItemVector, blob, k, extra)
        return [{"item_id": r.item_id, "distance": float(d)} for r, d in rows]


def knn_topics(blob: bytes, k: int = 5, *, category_code: str | None = None) -> list[dict]:
    """Nearest topics by their "name：description" vector: [{topic_id, name, category_code, distance}]."""
    _owner()
    extra = (BrainTopic.category_code == category_code,) if category_code else ()
    with memory_session() as session:
        rows = _knn(session, BrainTopic, blob, k, extra)
        return [{"topic_id": r.id, "name": r.name, "category_code": r.category_code, "distance": float(d)}
                for r, d in rows]


def knn_concepts(blob: bytes, k: int = 5) -> list[dict]:
    """Nearest concepts by name vector: [{concept_id, distance}]."""
    _owner()
    with memory_session() as session:
        rows = _knn(session, BrainConcept, blob, k)
        return [{"concept_id": r.id, "distance": float(d)} for r, d in rows]


def item_vectors(item_ids) -> dict[int, bytes]:
    """The stored vector of each listed item (items without one are left out)."""
    _owner()
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    with memory_session() as session:
        rows = session.execute(select(BrainItemVector.item_id, BrainItemVector.embedding)
                               .where(BrainItemVector.item_id.in_(ids), BrainItemVector.embedding.is_not(None))).all()
        return {int(item_id): blob for item_id, blob in rows}


PROBES_PER_SCAN = 32


def distances_at_stage(probes: dict[int, bytes], *, stage: str, max_distance: float) -> dict[int, dict[int, float]]:
    """Every item at ``stage`` against a set of vectors: {item_id: {probe key: cosine distance}},
    keeping only distances within max_distance (items with none are left out).

    One scan of the item vectors per PROBES_PER_SCAN probes; a join of the vector table with
    itself is not possible here (the data layer does not scope aliases of a private table)."""
    _owner()
    keys = list(probes)
    out: dict[int, dict[int, float]] = {}
    if not keys:
        return out
    with memory_session() as session:
        staged = (BrainItemVector.embedding.is_not(None), BrainItem.stage == stage)
        if _has_sqlite_vec(session):
            for start in range(0, len(keys), PROBES_PER_SCAN):
                batch = keys[start:start + PROBES_PER_SCAN]
                columns = [func.vec_distance_cosine(BrainItemVector.embedding, probes[key]).label(f"d{n}")
                           for n, key in enumerate(batch)]
                rows = session.execute(select(BrainItemVector.item_id, *columns)
                                       .join(BrainItem, BrainItem.id == BrainItemVector.item_id).where(*staged)).all()
                for row in rows:
                    for key, distance in zip(batch, row[1:]):
                        if distance is not None and distance <= max_distance:
                            out.setdefault(int(row[0]), {})[key] = float(distance)
            return out
        unpacked = {key: struct.unpack("<1024f", blob) for key, blob in probes.items()}
        rows = session.execute(select(BrainItemVector.item_id, BrainItemVector.embedding)
                               .join(BrainItem, BrainItem.id == BrainItemVector.item_id).where(*staged)).all()
        for item_id, blob in rows:
            vector = struct.unpack("<1024f", blob)
            for key, probe in unpacked.items():
                distance = _cos_dist(probe, vector)
                if distance <= max_distance:
                    out.setdefault(int(item_id), {})[key] = distance
        return out


def nearest_at_stage(blob: bytes, *, stage: str, k: int = 20, max_distance: float | None = None,
                     exclude_item_id: int | None = None) -> list[dict]:
    """Nearest items at ``stage`` by item vector: [{item_id, distance}], nearest first."""
    _owner()
    predicates = [BrainItemVector.embedding.is_not(None), BrainItem.stage == stage]
    if exclude_item_id:
        predicates.append(BrainItemVector.item_id != exclude_item_id)
    with memory_session() as session:
        if _has_sqlite_vec(session):
            distance = func.vec_distance_cosine(BrainItemVector.embedding, blob).label("distance")
            rows = session.execute(select(BrainItemVector.item_id, distance)
                                   .join(BrainItem, BrainItem.id == BrainItemVector.item_id).where(*predicates)
                                   .order_by(distance, BrainItemVector.item_id).limit(k)).all()
            found = [(int(i), float(d)) for i, d in rows]
        else:
            query = struct.unpack("<1024f", blob)
            rows = session.execute(select(BrainItemVector.item_id, BrainItemVector.embedding)
                                   .join(BrainItem, BrainItem.id == BrainItemVector.item_id).where(*predicates)).all()
            found = sorted(((int(i), _cos_dist(query, struct.unpack("<1024f", b))) for i, b in rows),
                           key=lambda p: (p[1], p[0]))[:k]
    return [{"item_id": i, "distance": d} for i, d in found if max_distance is None or d <= max_distance]


def item_distances(blob: bytes, item_ids) -> dict[int, float]:
    """Cosine distance from blob to each listed item's vector (items without one are left out)."""
    _owner()
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    with memory_session() as session:
        rows = _knn(session, BrainItemVector, blob, len(ids), (BrainItemVector.item_id.in_(ids),))
        return {r.item_id: float(d) for r, d in rows}


