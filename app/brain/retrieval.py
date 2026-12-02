"""Hybrid retrieval for questions (design §9.1).

Vector search over chunks and FTS5 over items are fused per item with
reciprocal-rank fusion. The answer context for each chosen item is its AI
summary plus its best-matching chunks, so citations can point at both the
gist and the exact passage (with timestamps for audio and video).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from app.data_access import brain, brain_knowledge, brain_search
from app.gateway import embeddings, providers

RRF_K = 60
# A question this close to a topic vector pulls in that topic's items. Calibrated 2026-11-30:
# questions about a topic measure 0.30–0.37, unrelated topics 0.42 and more.
TOPIC_MATCH_DISTANCE = 0.40
# "我对 X 知道些什么", "我收藏过哪些讲 X 的", "我了解多少" … (design §13.3-8)
RECALL_QUESTION = re.compile(r"我.{0,8}(知道|了解|收藏|看过|学过|记得|积累)")
# A follow-up question (design §13.8): what the conversation was already about counts at half
# weight, so a question that stands on its own still ranks its own matches first.
FOLLOW_UP_WEIGHT = 0.5
FOLLOW_UP_KEEP = 4  # items of the last reply that stay in the running
FAR = 0.75  # a chunk this far from the question is noise, not evidence


@dataclass
class Passage:
    item_id: int
    kind: str  # summary / chunk
    text: str
    t_start: float | None = None
    chunk_id: int | None = None


@dataclass
class Retrieved:
    items: dict[int, dict]
    passages: list[Passage] = field(default_factory=list)
    used_vector: bool = True
    topics: list[dict] = field(default_factory=list)  # topics the question matched
    query_vector: bytes | None = None


def _query_vector(query: str) -> bytes | None:
    try:
        return embeddings.vector_blob(embeddings.embed_for_task(query, "brain_embed").vector)
    except (providers.ProviderError, ValueError):
        return None  # embeddings unavailable: full-text search still works


def is_recall_question(query: str) -> bool:
    return bool(RECALL_QUESTION.search(query or ""))


def _topic_boost(blob: bytes, scores: dict[int, float]) -> list[dict]:
    """Items of the topics the question is about join the ranking (newest first)."""
    matched = []
    for hit in brain_search.knn_topics(blob, k=2):
        if hit["distance"] > TOPIC_MATCH_DISTANCE:
            continue
        topic = brain_knowledge.get_topic(hit["topic_id"])
        if topic is None:
            continue
        matched.append(topic)
        done = [i for i in brain_knowledge.topic_items(topic["id"]) if i.get("stage") == "done"]
        for rank, item in enumerate(done[:12]):
            scores[item["id"]] = scores.get(item["id"], 0.0) + 1.0 / (RRF_K + rank)
    return matched


def _carry_over(query: str, earlier: str, keep_items: list[int], scores: dict[int, float],
                best_chunks: dict[int, list[int]]) -> None:
    """A follow-up ("第二点展开讲讲", "那它的缺点呢") often names nothing to search for. Rank a second
    list from the question before it together with this one, and keep the items the last reply
    cited in the running."""
    if earlier:
        blob = _query_vector(f"{earlier}\n{query}")
        best: dict[int, float] = {}
        for rank, hit in enumerate(brain_search.knn_chunks(blob, k=40) if blob else []):
            if hit["distance"] > FAR:
                continue
            best[hit["item_id"]] = max(best.get(hit["item_id"], 0.0), FOLLOW_UP_WEIGHT / (RRF_K + rank))
            chunks = best_chunks.setdefault(hit["item_id"], [])
            if hit["chunk_id"] not in chunks:
                chunks.append(hit["chunk_id"])
        for iid, score in best.items():
            scores[iid] = scores.get(iid, 0.0) + score
        for rank, hit in enumerate(brain_search.search_text(earlier, k=30)):
            scores[hit["item_id"]] = scores.get(hit["item_id"], 0.0) + FOLLOW_UP_WEIGHT / (RRF_K + rank)
    kept = brain.get_items(keep_items[:FOLLOW_UP_KEEP])  # a cited item may have been deleted since
    for rank, iid in enumerate(i for i in keep_items[:FOLLOW_UP_KEEP] if i in kept):
        scores[iid] = scores.get(iid, 0.0) + FOLLOW_UP_WEIGHT / (RRF_K + rank)


def search(query: str, *, item_id: int | None = None, max_items: int = 6, chunks_per_item: int = 2,
           survey: bool = True, earlier: str = "", keep_items: Iterable[int] = ()) -> Retrieved:
    """survey=False keeps the caller's sizes (the search page) even for "what do I know about X".
    earlier (the question before this one) and keep_items (what the last reply cited) make a
    follow-up question findable; they are ignored when the question is about one item."""
    recall = item_id is None and is_recall_question(query)
    if recall and survey:  # a survey of what the owner knows: more items, fewer passages each
        max_items, chunks_per_item = 10, 1
    keep = list(dict.fromkeys(int(i) for i in keep_items))
    follow_up = item_id is None and bool(earlier.strip() or keep)
    if follow_up:
        max_items += 2  # room for what the conversation was about and for what this turn adds
    blob = _query_vector(query)
    chunk_hits = brain_search.knn_chunks(blob, k=40 if item_id is None else 8, item_id=item_id) if blob else []
    scores: dict[int, float] = {}
    best_chunks: dict[int, list[int]] = {}
    for rank, hit in enumerate(chunk_hits):
        if hit["distance"] > FAR and item_id is None:
            continue
        scores[hit["item_id"]] = max(scores.get(hit["item_id"], 0.0), 1.0 / (RRF_K + rank))
        best_chunks.setdefault(hit["item_id"], []).append(hit["chunk_id"])
    matched: list[dict] = []
    if item_id is None:
        for rank, hit in enumerate(brain_search.search_text(query, k=30)):
            scores[hit["item_id"]] = scores.get(hit["item_id"], 0.0) + 1.0 / (RRF_K + rank)
        if blob:
            matched = _topic_boost(blob, scores)
        if follow_up:
            _carry_over(query, earlier.strip(), keep, scores, best_chunks)
    else:
        scores[item_id] = scores.get(item_id, 1.0)
    ranked = sorted(scores, key=lambda i: -scores[i])[:max_items]
    items = brain.get_items(ranked)
    insights = brain.get_insights(ranked)
    passages: list[Passage] = []
    for iid in ranked:
        if iid not in items:
            continue
        insight = insights.get(iid) or {}
        if insight.get("summary_zh"):
            points = "；".join(insight.get("points") or [])
            passages.append(Passage(iid, "summary", f"摘要：{insight['summary_zh']}\n观点：{points}"))
        chunk_ids = best_chunks.get(iid, [])[:chunks_per_item]
        chunks = brain.get_chunks(chunk_ids) if chunk_ids else brain.item_chunks(iid)[:chunks_per_item]
        order = {cid: n for n, cid in enumerate(chunk_ids)}
        for c in sorted(chunks, key=lambda c: order.get(c["id"], c["seq"])):
            passages.append(Passage(iid, "chunk", c["text"], c.get("t_start"), c["id"]))
    return Retrieved(items=items, passages=passages, used_vector=blob is not None, topics=matched, query_vector=blob)
