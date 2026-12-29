"""Knowledge structure over the brain store: topics, concepts, topic pages, outdated marks,
the knowledge map and the scheduler's bookkeeping (design §7, §13.3).

Tables live in app.data_access.brain (so registration and isolation tests stay in one
place); this module holds the phase-2 operations on them. Like brain.py, everything
acts for current_user() and must run inside user_scope(owner).
"""
from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import delete, func, or_, select, update

from app.data_access.brain import (BrainCategory, BrainConcept, BrainInsight, BrainItem, BrainItemConcept,
                                   BrainItemTopic, BrainJob, BrainLink, BrainSchedule, BrainTopic, _dumps, _now, _owner,
                                   _row, _utc)
from app.data_access.session import memory_session, write_session



# ---------------------------------------------------------------- concepts

def normalise_concept(name: str) -> str:
    """Comparable form of a concept name: NFKC, lower case, letters and digits only (plus + and #, for C++ / C#)."""
    text = unicodedata.normalize("NFKC", name or "").lower()
    return "".join(ch for ch in text if ch.isalnum() or ch in "+#")[:128]


def find_concept(name: str) -> dict | None:
    """A concept whose normalised name or one of its aliases equals this name's."""
    norm = normalise_concept(name)
    if not norm:
        return None
    _owner()
    with memory_session() as session:
        row = session.scalar(select(BrainConcept).where(BrainConcept.norm == norm))
        if row is None:
            pattern = '%"' + norm.replace("%", "").replace("_", "") + '"%'
            for candidate in session.scalars(select(BrainConcept).where(BrainConcept.aliases_json.like(pattern))):
                if norm in json.loads(candidate.aliases_json or "[]"):
                    row = candidate
                    break
        return _row(row)


def create_concept(name: str, *, aliases: Iterable[str] = (), embedding: bytes | None = None) -> dict:
    uid = _owner()
    norm = normalise_concept(name)
    with write_session() as session:
        row = session.scalar(select(BrainConcept).where(BrainConcept.norm == norm))
        if row is None:
            row = BrainConcept(user_id=uid, name=name.strip()[:128], norm=norm, embedding=embedding,
                               aliases_json=_dumps(sorted({normalise_concept(a) for a in aliases} - {norm, ""})))
            session.add(row)
            session.flush()
        return _row(row)


def add_concept_aliases(concept_id: int, aliases: Iterable[str]) -> None:
    _owner()
    with write_session() as session:
        row = session.get(BrainConcept, concept_id)
        if row is None:
            return
        have = set(json.loads(row.aliases_json or "[]"))
        new = {normalise_concept(a) for a in aliases} - {row.norm, ""}
        if not new <= have:
            row.aliases_json = _dumps(sorted(have | new))


def set_item_concepts(item_id: int, concept_ids: Iterable[int]) -> None:
    """Replace an item's concepts and refresh the affected concepts' item counts."""
    uid = _owner()
    ids = list(dict.fromkeys(int(c) for c in concept_ids))
    with write_session() as session:
        before = set(session.scalars(select(BrainItemConcept.concept_id).where(BrainItemConcept.item_id == item_id)))
        session.execute(delete(BrainItemConcept).where(BrainItemConcept.item_id == item_id))
        session.add_all(BrainItemConcept(user_id=uid, item_id=item_id, concept_id=c) for c in ids)
        session.flush()
        for cid in before | set(ids):
            count = session.scalar(select(func.count(BrainItemConcept.id)).where(BrainItemConcept.concept_id == cid))
            session.execute(update(BrainConcept).where(BrainConcept.id == cid).values(item_count=count or 0))


def item_concepts(item_ids: Iterable[int]) -> dict[int, list[dict]]:
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    _owner()
    out: dict[int, list[dict]] = {i: [] for i in ids}
    with memory_session() as session:
        rows = session.execute(select(BrainItemConcept.item_id, BrainConcept)
                               .join(BrainConcept, BrainConcept.id == BrainItemConcept.concept_id)
                               .where(BrainItemConcept.item_id.in_(ids)).order_by(BrainItemConcept.id)).all()
        for item_id, concept in rows:
            out[item_id].append({"id": concept.id, "name": concept.name, "item_count": concept.item_count})
    return out


def items_sharing_concepts(item_id: int, k: int = 10) -> list[tuple[int, int]]:
    """Other items with the most concepts in common: [(item_id, shared)], most shared first."""
    _owner()
    with memory_session() as session:
        mine = select(BrainItemConcept.concept_id).where(BrainItemConcept.item_id == item_id)
        shared = func.count(BrainItemConcept.concept_id).label("shared")
        rows = session.execute(select(BrainItemConcept.item_id, shared)
                               .where(BrainItemConcept.concept_id.in_(mine), BrainItemConcept.item_id != item_id)
                               .group_by(BrainItemConcept.item_id)
                               .order_by(shared.desc(), BrainItemConcept.item_id.desc()).limit(k)).all()
        return [(int(i), int(n)) for i, n in rows]


def related_item_count(item_id: int) -> int:
    """How many other items share a topic or a concept with this one (for the recall note)."""
    _owner()
    with memory_session() as session:
        my_topics = select(BrainItemTopic.topic_id).where(BrainItemTopic.item_id == item_id)
        my_concepts = select(BrainItemConcept.concept_id).where(BrainItemConcept.item_id == item_id)
        by_topic = set(session.scalars(select(BrainItemTopic.item_id).where(BrainItemTopic.topic_id.in_(my_topics))))
        by_concept = set(session.scalars(select(BrainItemConcept.item_id)
                                         .where(BrainItemConcept.concept_id.in_(my_concepts))))
        return len((by_topic | by_concept) - {item_id})


def items_without_concepts(limit: int = 200) -> list[int]:
    """Items that have an insight with concepts but no concept links yet (phase-1 data)."""
    _owner()
    with memory_session() as session:
        linked = select(BrainItemConcept.item_id)
        rows = session.scalars(select(BrainInsight.item_id).where(BrainInsight.concepts_json != "[]",
                                                                  BrainInsight.item_id.not_in(linked))
                               .order_by(BrainInsight.item_id).limit(limit)).all()
        return [int(r) for r in rows]


# ---------------------------------------------------------------- topics

def normalise_topic(name: str) -> str:
    """Comparable form of a topic name: spaces, letter case and full/half width do not count."""
    return "".join(unicodedata.normalize("NFKC", name or "").lower().split())


def _topic_named(session, name: str, category_code: str | None = None) -> BrainTopic | None:
    """The topic with exactly this name, else the biggest one whose normalised name is the same."""
    clean = name.strip()[:128]
    scope = (BrainTopic.category_code == category_code,) if category_code else ()
    row = session.scalar(select(BrainTopic).where(BrainTopic.name == clean, *scope))
    if row is not None or not clean:
        return row
    norm = normalise_topic(clean)
    names = session.execute(select(BrainTopic.id, BrainTopic.name).where(*scope)
                            .order_by(BrainTopic.item_count.desc(), BrainTopic.id)).all()
    same = next((tid for tid, other in names if normalise_topic(other) == norm), None)
    return session.get(BrainTopic, same) if same is not None else None


def find_topic(name: str, category_code: str | None = None) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(_topic_named(session, name, category_code))


def create_topic(name: str, category_code: str, *, description: str = "", embedding: bytes | None = None) -> dict:
    """Create a topic, or return the one with this name: two items understood at the same time
    may propose the same new name (brain_topic_name is unique per owner)."""
    uid = _owner()
    clean = name.strip()[:128]
    with write_session() as session:  # BEGIN IMMEDIATE: the check and the insert are one step
        row = _topic_named(session, clean)
        if row is None:
            row = BrainTopic(user_id=uid, name=clean, category_code=category_code,
                             description=(description or "")[:500], embedding=embedding)
            session.add(row)
            session.flush()
        return _row(row)


def set_topic_embedding(topic_id: int, blob: bytes) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainTopic).where(BrainTopic.id == topic_id).values(embedding=blob))


def topics_without_embedding(limit: int = 500) -> list[dict]:
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainTopic).where(BrainTopic.embedding.is_(None))
                               .order_by(BrainTopic.id).limit(limit)).all()
        return [_row(r) for r in rows]


def set_item_topics(item_id: int, topic_ids: Iterable[int]) -> list[dict]:
    """Replace an item's topics; refresh counts and mark every affected topic page stale."""
    uid = _owner()
    ids = list(dict.fromkeys(int(t) for t in topic_ids))
    now = _now()
    with write_session() as session:
        before = {r.topic_id: r for r in session.scalars(select(BrainItemTopic).where(BrainItemTopic.item_id == item_id))}
        for tid, row in before.items():
            if tid not in ids:
                session.delete(row)
        for tid in ids:
            if tid not in before:
                session.add(BrainItemTopic(user_id=uid, item_id=item_id, topic_id=tid, created_at=now))
        session.flush()
        out = []
        for tid in set(before) | set(ids):
            topic = session.get(BrainTopic, tid)
            if topic is None:
                continue
            topic.item_count = session.scalar(select(func.count(BrainItemTopic.id))
                                              .where(BrainItemTopic.topic_id == tid)) or 0
            topic.page_stale = 1
            if tid in ids and tid not in before:
                topic.last_item_at = now
            if tid in ids:
                out.append(topic)
        session.flush()
        order = {tid: n for n, tid in enumerate(ids)}
        return [_row(t) for t in sorted(out, key=lambda t: order[t.id])]


def get_topic(topic_id: int) -> dict | None:
    _owner()
    with memory_session() as session:
        return _row(session.get(BrainTopic, topic_id))


def topics_in_category(category_code: str) -> list[dict]:
    """A category's topics that hold items, biggest first."""
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainTopic).where(BrainTopic.category_code == category_code,
                                                        BrainTopic.item_count > 0)
                               .order_by(BrainTopic.item_count.desc(), BrainTopic.id)).all()
        return [_row(r) for r in rows]


def merge_topics(source_id: int, target_id: int) -> bool:
    """Move every item of ``source`` into ``target`` and delete ``source`` (owner-approved clean-up)."""
    uid = _owner()
    if source_id == target_id:
        return False
    with write_session() as session:
        source, target = session.get(BrainTopic, source_id), session.get(BrainTopic, target_id)
        if source is None or target is None:
            return False
        in_target = set(session.scalars(select(BrainItemTopic.item_id).where(BrainItemTopic.topic_id == target_id)))
        now = _now()
        for row in session.scalars(select(BrainItemTopic).where(BrainItemTopic.topic_id == source_id)).all():
            if row.item_id not in in_target:
                session.add(BrainItemTopic(user_id=uid, item_id=row.item_id, topic_id=target_id,
                                           created_at=row.created_at or now))
            session.delete(row)
        session.flush()
        target.item_count = session.scalar(select(func.count(BrainItemTopic.id))
                                           .where(BrainItemTopic.topic_id == target_id)) or 0
        target.page_stale = 1
        target.page_full_at = None  # the next page is a full rewrite with the merged items
        if source.last_item_at and (target.last_item_at is None or _utc(source.last_item_at) > _utc(target.last_item_at)):
            target.last_item_at = source.last_item_at
        session.delete(source)
        return True


def rename_topic(topic_id: int, name: str, description: str | None = None, *, embedding: bytes | None = None) -> dict | None:
    _owner()
    name = name.strip()[:128]
    with write_session() as session:
        row = session.get(BrainTopic, topic_id)
        if row is None or not name:
            return None
        clash = session.scalar(select(BrainTopic.id).where(BrainTopic.name == name, BrainTopic.id != topic_id))
        if clash is not None:
            raise ValueError(f"已经有叫「{name}」的主题了")
        row.name = name
        if description is not None:
            row.description = description[:500]
        if embedding is not None:
            row.embedding = embedding
        row.page_stale = 1
        session.flush()
        return _row(row)


def topic_items(topic_id: int) -> list[dict]:
    """Items in a topic with when they joined it, newest first."""
    _owner()
    with memory_session() as session:
        rows = session.execute(select(BrainItem, BrainItemTopic.created_at)
                               .join(BrainItemTopic, BrainItemTopic.item_id == BrainItem.id)
                               .where(BrainItemTopic.topic_id == topic_id)
                               .order_by(BrainItem.collected_at.desc(), BrainItem.id.desc())).all()
        return [{**_row(item), "joined_at": _utc(joined)} for item, joined in rows]


def stale_topics(limit: int = 40, *, min_items: int = 2) -> list[dict]:
    """Topics whose page needs writing (stale, or never written), most new items since the last page first."""
    _owner()
    with memory_session() as session:
        needs_page = (BrainTopic.page_stale == 1) | (BrainTopic.page_json == "") | BrainTopic.page_json.is_(None)
        rows = session.scalars(select(BrainTopic).where(needs_page, BrainTopic.item_count >= min_items)
                               .order_by((BrainTopic.item_count - BrainTopic.page_item_count).desc(), BrainTopic.id)
                               .limit(limit)).all()
        return [_row(r) for r in rows]


def save_topic_page(topic_id: int, page: dict, *, item_count: int, full: bool) -> None:
    _owner()
    now = _now()
    values = {"page_json": _dumps(page), "page_updated_at": now, "page_item_count": item_count, "page_stale": 0}
    if full:
        values["page_full_at"] = now
    with write_session() as session:
        session.execute(update(BrainTopic).where(BrainTopic.id == topic_id).values(**values))


def topic_page_pending(topic_id: int) -> bool:
    """Whether a topic_page job for this topic is queued or running."""
    _owner()
    head = f'{{"topic_id": {int(topic_id)}'
    with memory_session() as session:
        return bool(session.scalar(select(func.count(BrainJob.id)).where(
            BrainJob.kind == "topic_page", BrainJob.status.in_(("queued", "running")),
            (BrainJob.payload_json == head + "}") | BrainJob.payload_json.like(head + ",%"))))


def clear_topic_stale(topic_id: int) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainTopic).where(BrainTopic.id == topic_id).values(page_stale=0))


# ---------------------------------------------------------------- outdated

def mark_outdated(item_id: int, reason: str, *, superseded_by: int | None = None, status: str = "suspect") -> bool:
    """Flag an item as possibly outdated. Returns False when it was already flagged."""
    _owner()
    with write_session() as session:
        row = session.get(BrainItem, item_id)
        if row is None or row.outdated_status:
            return False
        row.outdated_status, row.outdated_reason = status, (reason or "")[:500]
        row.superseded_by, row.outdated_at = superseded_by, _now()
        topic_ids = session.scalars(select(BrainItemTopic.topic_id).where(BrainItemTopic.item_id == item_id)).all()
        if topic_ids:
            session.execute(update(BrainTopic).where(BrainTopic.id.in_(topic_ids)).values(page_stale=1))
        return True


def clear_outdated(item_id: int) -> None:
    _owner()
    with write_session() as session:
        row = session.get(BrainItem, item_id)
        if row is None:
            return
        row.outdated_status, row.outdated_reason, row.superseded_by, row.outdated_at = "", "", None, None
        topic_ids = session.scalars(select(BrainItemTopic.topic_id).where(BrainItemTopic.item_id == item_id)).all()
        if topic_ids:
            session.execute(update(BrainTopic).where(BrainTopic.id.in_(topic_ids)).values(page_stale=1))


def set_review_after(item_id: int, when: datetime | None) -> None:
    _owner()
    with write_session() as session:
        session.execute(update(BrainInsight).where(BrainInsight.item_id == item_id).values(review_after=when))


def due_reviews(limit: int = 30, *, now: datetime | None = None) -> list[int]:
    """Done, time-sensitive, not yet flagged items whose review date has come, oldest date first."""
    _owner()
    now = now or _now()
    with memory_session() as session:
        rows = session.scalars(
            select(BrainInsight.item_id).join(BrainItem, BrainItem.id == BrainInsight.item_id)
            .where(BrainInsight.timeliness == "time_sensitive", BrainInsight.review_after.is_not(None),
                   BrainInsight.review_after <= now, BrainItem.stage == "done", BrainItem.outdated_status == "")
            .order_by(BrainInsight.review_after).limit(limit)).all()
        return [int(r) for r in rows]


# ---------------------------------------------------------------- scheduler bookkeeping

def last_run(key: str) -> datetime | None:
    _owner()
    with memory_session() as session:
        return _utc(session.scalar(select(BrainSchedule.last_run_at).where(BrainSchedule.key == key)))


def set_last_run(key: str, when: datetime) -> None:
    uid = _owner()
    when = when.astimezone(timezone.utc)  # SQLite keeps no offset; brain times are stored as UTC
    with write_session() as session:
        row = session.scalar(select(BrainSchedule).where(BrainSchedule.key == key))
        if row is None:
            session.add(BrainSchedule(user_id=uid, key=key, last_run_at=when))
        else:
            row.last_run_at = when


# ---------------------------------------------------------------- knowledge map

def knowledge_map(*, now: datetime | None = None, concepts_per_topic: int = 5) -> list[dict]:
    """Categories → topics → top concepts, with growth counts (design §13.3-6). No model calls."""
    _owner()
    now = now or _now()
    d7, d14, d30 = now - timedelta(days=7), now - timedelta(days=14), now - timedelta(days=30)
    with memory_session() as session:
        categories = [_row(c) for c in session.scalars(select(BrainCategory).order_by(BrainCategory.sort))]
        topics = [_row(t) for t in session.scalars(select(BrainTopic).where(BrainTopic.item_count > 0))]
        joined = session.execute(select(BrainItemTopic.topic_id, BrainItem.collected_at)
                                 .join(BrainItem, BrainItem.id == BrainItemTopic.item_id)).all()
        concept_rows = session.execute(
            select(BrainItemTopic.topic_id, BrainConcept.id, BrainConcept.name, func.count(BrainItemConcept.id))
            .join(BrainItemConcept, BrainItemConcept.item_id == BrainItemTopic.item_id)
            .join(BrainConcept, BrainConcept.id == BrainItemConcept.concept_id)
            .group_by(BrainItemTopic.topic_id, BrainConcept.id, BrainConcept.name)).all()
    growth: dict[int, list[int]] = {}
    for topic_id, collected in joined:
        collected = _utc(collected)
        g = growth.setdefault(topic_id, [0, 0, 0])
        if collected and collected >= d7:
            g[0] += 1
        elif collected and collected >= d14:
            g[1] += 1
        if collected and collected >= d30:
            g[2] += 1
    concepts: dict[int, list[tuple[int, int, str]]] = {}
    for topic_id, cid, name, count in concept_rows:
        concepts.setdefault(topic_id, []).append((-int(count), cid, name))
    out = []
    for category in categories:
        rows = []
        for t in topics:
            if t["category_code"] != category["code"]:
                continue
            new7, prev7, new30 = growth.get(t["id"], [0, 0, 0])
            top = sorted(concepts.get(t["id"], []))[:concepts_per_topic]
            rows.append({"id": t["id"], "name": t["name"], "description": t["description"],
                         "item_count": t["item_count"], "new_7d": new7, "new_30d": new30,
                         # heating up: an established topic growing faster than the week before
                         "hot": new7 >= 2 and new7 > prev7 and t["item_count"] > new7,
                         "new": bool(t["created_at"] and t["created_at"] >= d7), "last_item_at": t["last_item_at"],
                         "has_page": bool(t.get("page")),
                         "concepts": [{"id": cid, "name": name, "item_count": -neg} for neg, cid, name in top]})
        rows.sort(key=lambda r: (-r["new_7d"], -r["item_count"], r["name"]))
        out.append({"code": category["code"], "name": category["name"],
                    "item_count": sum(r["item_count"] for r in rows), "topics": rows})
    return out


def topic_links(limit: int = 2000) -> list[dict]:
    """How strongly topics are connected, for the knowledge graph: every link between two items of
    different topics counts once, and so does every item that belongs to both topics.
    Returns [{"a", "b", "weight"}] with a < b, strongest first. No model calls."""
    _owner()
    with memory_session() as session:
        memberships = session.execute(select(BrainItemTopic.item_id, BrainItemTopic.topic_id)).all()
        links = session.execute(select(BrainLink.src_item_id, BrainLink.dst_item_id)).all()
    topics_of: dict[int, set[int]] = {}
    for item_id, topic_id in memberships:
        topics_of.setdefault(item_id, set()).add(topic_id)
    weights: dict[tuple[int, int], int] = {}

    def add(a: int, b: int) -> None:
        if a != b:
            key = (min(a, b), max(a, b))
            weights[key] = weights.get(key, 0) + 1
    for src, dst in links:
        for a in topics_of.get(src, ()):
            for b in topics_of.get(dst, ()):
                add(a, b)
    for topics in topics_of.values():
        ordered = sorted(topics)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                add(a, b)
    rows = [{"a": a, "b": b, "weight": w} for (a, b), w in weights.items()]
    return sorted(rows, key=lambda r: (-r["weight"], r["a"], r["b"]))[:limit]


def hot_topics(limit: int = 6, *, now: datetime | None = None) -> list[dict]:
    """Topics with the most new items in the last 7 days (for the dashboard)."""
    rows = [dict(t, category=c["name"]) for c in knowledge_map(now=now) for t in c["topics"] if t["new_7d"]]
    return sorted(rows, key=lambda t: (-t["new_7d"], -t["item_count"]))[:limit]


# ---------------------------------------------------------------- trails (design §13.9)

def links_touching(item_ids: Iterable[int]) -> list[dict]:
    """Every link with an end among item_ids, strongest first. No model calls."""
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return []
    _owner()
    with memory_session() as session:
        rows = session.scalars(select(BrainLink)
                               .where(or_(BrainLink.src_item_id.in_(ids), BrainLink.dst_item_id.in_(ids)))
                               .order_by(BrainLink.strength.desc(), BrainLink.id)).all()
        return [_row(r) for r in rows]


def recently_read(limit: int = 20, offset: int = 0, *, new_only: bool = False) -> list[dict]:
    """Deep-read items, the one understood last first: [{**item, "read_at"}].
    new_only leaves out the old favourites that came in through an import."""
    _owner()
    with memory_session() as session:
        query = (select(BrainItem, BrainInsight.created_at)
                 .join(BrainInsight, BrainInsight.item_id == BrainItem.id)
                 .where(BrainItem.stage == "done"))
        if new_only:
            query = query.where(BrainItem.via != "import")
        rows = session.execute(query.order_by(BrainInsight.created_at.desc(), BrainItem.id.desc())
                               .limit(max(1, limit)).offset(max(0, offset))).all()
        return [{**_row(item), "read_at": _utc(read_at)} for item, read_at in rows]
