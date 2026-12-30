"""Topic and concept resolution with local vectors (design §7.1, §13.3-3).

A topic name proposed by the model joins an existing topic when the name is the
same (spaces, case and full/half width aside; in any category), or when its
"name：description" vector is close to a topic in the same category; otherwise it
becomes a new topic. Concepts are matched by normalised
name or alias first, then by vector, so 「检索增强生成」 and 「RAG」 end up as one
concept. Embeddings come from the configured brain_embed model (relay API or the
local bge-m3; no chat-model quota is used).
"""
from __future__ import annotations

import logging
import random
from typing import Iterable

from app.brain import config
from app.brain.jobs import LIMITED_DELAY_S, Deferred, Permanent, handler
from app.data_access import brain, brain_knowledge as knowledge, brain_search
from app.gateway import embeddings, providers

log = logging.getLogger("app.brain.knowledge")
BACKFILL_BATCH = 50
# What the model is shown of the existing topics when it reads an item (topics_to_offer).
COMMON_TOPICS = 120
RELATED_TOPICS = 40
NEAR_ITEMS = 30
NEAR_TOPICS = 50


def embed(text: str) -> bytes:
    try:
        return embeddings.vector_blob(embeddings.embed_for_task(text[:4000], "brain_embed").vector)
    except providers.ProviderError as exc:
        if exc.kind == "no_key":
            raise Permanent("向量模型没有配置：在模型配置文件里指定 brain_embed（见 docs/llm-gateway.md），"
                            "或设置 SILICONFLOW_API_KEY") from None
        if exc.kind in ("connect", "timeout"):
            # The embedding service is down or briefly overloaded (relay unreachable, Ollama not up
            # yet after a restart): wait instead of spending the job's attempts, which would fail
            # whole import batches within minutes.
            raise Deferred(300, "向量服务暂时连不上，稍后自动继续") from None
        if exc.kind == "rate_limited":
            if exc.status == 429:  # too many requests at once: over in minutes, unless the service says otherwise
                wait = min(max(300, exc.retry_after or 0), LIMITED_DELAY_S[1])
                raise Deferred(wait, "向量服务请求太频繁，稍后自动继续") from None
            # The relay account is out of balance: as long a wait as for the chat models (jobs.run_job).
            raise Deferred(random.randint(*LIMITED_DELAY_S), "中转站余额不足，充值后会自动继续") from None
        raise


def topic_text(name: str, description: str = "") -> str:
    return f"{name}：{description}" if description else name


def _related_topics(item_id: int, text: str) -> list[dict]:
    """Topics of the read items nearest to this one, and topics near it themselves, best first.

    An old favourite has a vector from its coarse read; a new one is embedded here once. When
    that fails there are none: the reading goes on with the most used topics alone."""
    blob = brain_search.item_vectors([item_id]).get(item_id)
    if blob is None:
        try:
            blob = embed(text[:2000])
        except (Deferred, Permanent, providers.ProviderError) as exc:
            log.warning("item %s: no related topics to offer (%s)", item_id, exc)
            return []
    near = [n["item_id"] for n in brain_search.nearest_at_stage(blob, stage="done", k=NEAR_ITEMS,
                                                               exclude_item_id=item_id)]
    of_items = brain.item_topics(near)
    ranked = [[(t["id"], t) for t in of_items[i]] for i in near]
    direct = [[(t["topic_id"], t)] for t in brain_search.knn_topics(blob, k=NEAR_TOPICS)]
    topics: dict[int, dict] = {}
    score: dict[int, float] = {}
    for ranking in (ranked, direct):
        for rank, group in enumerate(ranking, 1):
            for tid, topic in group:
                topics.setdefault(tid, topic)
                score[tid] = score.get(tid, 0.0) + 1 / (60 + rank)
    return [{"id": tid, "name": topics[tid]["name"], "category_code": topics[tid]["category_code"]}
            for tid in sorted(score, key=lambda t: (-score[t], t))[:RELATED_TOPICS]]


def topics_to_offer(item_id: int, text: str) -> list[dict]:
    """Existing topics to show the model so that it reuses them: those related to the item, whatever
    their size or category, then the most used, in no more characters than the COMMON_TOPICS most
    used alone would take."""
    common = brain.list_topics(limit=COMMON_TOPICS)
    if len(common) < COMMON_TOPICS:
        return common  # every topic is shown anyway
    room = sum(len(t["name"]) + 1 for t in common)
    labelled = {t["category_code"] for t in common}
    offered: dict[int, dict] = {}
    for t in [*_related_topics(item_id, text), *common]:
        if t["id"] in offered:
            continue
        room -= len(t["name"]) + 1 + (0 if t["category_code"] in labelled else 10)  # 10: a category's label
        if room < 0:
            break
        labelled.add(t["category_code"])
        offered[t["id"]] = t
    return list(offered.values())


def resolve_topics(category_code: str, topics: Iterable[dict]) -> list[int]:
    """[{name, description}] → topic ids, reusing exact or near-synonym topics."""
    ids: list[int] = []
    for t in list(topics)[:3]:
        name = (t.get("name") or "").strip()[:128]
        if not name:
            continue
        description = (t.get("description") or "").strip()
        found = knowledge.find_topic(name)
        if found is None:
            blob = embed(topic_text(name, description))
            near = brain_search.knn_topics(blob, k=1, category_code=category_code)
            if near and near[0]["distance"] <= config.topic_merge_distance():
                found = knowledge.get_topic(near[0]["topic_id"])
                log.info("topic %r joins %r (distance %.3f)", name, found and found["name"], near[0]["distance"])
            if found is None:
                found = knowledge.create_topic(name, category_code, description=description, embedding=blob)
        if found["id"] not in ids:
            ids.append(found["id"])
    return ids


def resolve_concepts(concepts: Iterable[dict]) -> list[int]:
    """[{name, aliases}] → concept ids: same name or alias, then a close vector, else new."""
    ids: list[int] = []
    for c in list(concepts)[:8]:
        name = (c.get("name") or "").strip()
        aliases = [a for a in (c.get("aliases") or []) if a and a.strip()]
        if not knowledge.normalise_concept(name):
            continue
        found = knowledge.find_concept(name) or next(
            (hit for hit in (knowledge.find_concept(a) for a in aliases) if hit), None)
        if found is not None:
            knowledge.add_concept_aliases(found["id"], [name, *aliases])
        else:
            blob = embed(name)
            near = brain_search.knn_concepts(blob, k=1)
            if near and near[0]["distance"] <= config.concept_merge_distance():
                found = {"id": near[0]["concept_id"]}
                knowledge.add_concept_aliases(found["id"], [name, *aliases])
            else:
                found = knowledge.create_concept(name, aliases=aliases, embedding=blob)
        if found["id"] not in ids:
            ids.append(found["id"])
    return ids


def organise(item_id: int, category_code: str, topics: Iterable[dict], concepts: Iterable[dict]) -> None:
    """Attach an item to its resolved topics and concepts."""
    knowledge.set_item_topics(item_id, resolve_topics(category_code, topics))
    knowledge.set_item_concepts(item_id, resolve_concepts(concepts))


def backfill_needed() -> bool:
    return bool(knowledge.topics_without_embedding(limit=1) or knowledge.items_without_concepts(limit=1))


@handler("backfill")
def backfill(job: dict):
    """Give phase-1 data what phase 2 expects: topic vectors and concept links. No model calls."""
    for topic in knowledge.topics_without_embedding(limit=BACKFILL_BATCH):
        knowledge.set_topic_embedding(topic["id"], embed(topic_text(topic["name"], topic.get("description") or "")))
    topics_full = len(knowledge.topics_without_embedding(limit=BACKFILL_BATCH)) >= BACKFILL_BATCH
    items = knowledge.items_without_concepts(limit=BACKFILL_BATCH)
    insights = brain.get_insights(items)
    for item_id in items:
        names = (insights.get(item_id) or {}).get("concepts") or []
        concepts = [{"name": n} if isinstance(n, str) else n for n in names]
        knowledge.set_item_concepts(item_id, resolve_concepts(concepts))
    if topics_full or len(items) >= BACKFILL_BATCH:  # more left; items whose names all normalise away stay put
        brain.enqueue_job("backfill", lane="backlog", payload={"round": int(job.get("id") or 0)})
    return None
