"""Trails (design §13.9): saved items in the order the world produced them, with the links
between them, so that a new item shows what it continues.

Nothing here calls a model. A link is judged once, when an item is read (pipeline.stages.link),
and stored as "the item read later → an item read earlier". Old favourites are read in no
particular order, so that direction says nothing about which of the two came first; a trail
orders both ends by when they were published (else saved) instead, and the stored reason, which
speaks of 新内容 and 旧内容, is reworded to match.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone

from app.brain import config
from app.data_access import brain, brain_knowledge as knowledge, brain_search

EARLIER, LATER = "较早那条", "较晚那条"
FEED_LINKS = 4  # links shown per side for one item of the "recently read" list

# Items that were not deep-read have no topic and no link, only a vector of their title and
# description. They hang on a trail by cosine distance to its deep-read items (bge-m3).
# Calibrated on the library of 2026-12-02 (4016 such items against 466 deep-read ones): within
# 0.30 of one item the pair is about the same thing; between 0.30 and 0.35 it is only when a
# second item of the topic is within 0.40 too, since one near item alone is often a weekly news
# round-up that sits close to everything. This hangs about one item in six. The three distances
# are settings, since another embedding model needs others: config.trail_distances.
LOOSE_PER_TOPIC = 40  # shown on one trail, the closest first
PROBE_MAX = 96        # deep-read items of a topic the others are measured against (the latest)
SIMILAR_SCAN, SIMILAR_SHOWN, TRAILS_SHOWN = 60, 6, 6

# What link reasons call the two items (brain.link/v1, v2): 新内容 is the link's src, 旧内容 its dst.
# 最新内容, 新条件 and the like are ordinary words and stay.
_KINDS = r"(?:内容|条目|视频|帖子|帖|条(?![件款例约理]))"
_NEW = re.compile(r"(?<![最全更创崭])新" + _KINDS)
_OLD = re.compile(r"(?<![陈老破怀])旧" + _KINDS)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def when(item: dict) -> datetime | None:
    """When the content appeared: its publication date, else when it was saved."""
    return item.get("published_at") or item.get("collected_at")


def _key(item: dict) -> tuple[datetime, int]:
    return (when(item) or _EPOCH, int(item["id"]))


def is_earlier(a: dict, b: dict) -> bool:
    return _key(a) < _key(b)


def plain_rationale(text: str, *, src_is_later: bool) -> str:
    """The stored reason with 新内容 / 旧内容 replaced by which item is earlier and which later."""
    new, old = (LATER, EARLIER) if src_is_later else (EARLIER, LATER)
    return _OLD.sub(old, _NEW.sub(new, text or ""))


def _view(item: dict) -> dict:
    return {**item, "when": when(item)}


def seen_from(item: dict, link: dict, other: dict) -> dict:
    """A link as one of its ends sees it: is the other end earlier, and the reason in plain words."""
    src_is_later = is_earlier(other, item) if link["src_item_id"] == item["id"] else is_earlier(item, other)
    return {"earlier": is_earlier(other, item),
            "rationale_zh": plain_rationale(link.get("rationale_zh", ""), src_is_later=src_is_later)}


def topic_trail(topic_id: int) -> list[dict]:
    """A topic's items, earliest first. Each carries ``prev`` (the earlier items of the topic it is
    linked to, strongest first) and ``outside`` (how many of its links leave the topic)."""
    items = sorted(knowledge.topic_items(topic_id), key=_key)
    by_id = {i["id"]: i for i in items}
    insights = brain.get_insights(by_id)
    prev: dict[int, list[dict]] = {i: [] for i in by_id}
    outside: Counter[int] = Counter()
    for link in knowledge.links_touching(by_id):
        src, dst = by_id.get(link["src_item_id"]), by_id.get(link["dst_item_id"])
        if src is None or dst is None:
            outside[(src or dst)["id"]] += 1
            continue
        src_is_later = is_earlier(dst, src)
        earlier, later = (dst, src) if src_is_later else (src, dst)
        prev[later["id"]].append({"link_id": link["id"], "item_id": earlier["id"], "relation": link["relation"],
                                  "strength": link["strength"],
                                  "rationale_zh": plain_rationale(link.get("rationale_zh", ""), src_is_later=src_is_later)})
    return [{**_view(item), "summary_zh": (insights.get(item["id"]) or {}).get("summary_zh", ""),
             "prev": prev[item["id"]], "outside": outside[item["id"]]} for item in items]


# ---------------------------------------------------------------- items not read yet

def hangs_on(distances) -> bool:
    """Does an item that was not deep-read belong on a topic's trail, going by its cosine distances
    to that topic's deep-read items? Very close to one of them, or close to two (see above)."""
    nearest = sorted(distances)[:2]
    if not nearest:
        return False
    alone, pair_near, pair_second = config.trail_distances()
    return nearest[0] <= alone or (len(nearest) > 1 and nearest[0] <= pair_near and nearest[1] <= pair_second)


def loose_items(trail: list[dict], limit: int = LOOSE_PER_TOPIC) -> tuple[list[dict], int]:
    """The items that were not deep-read yet and hang on this trail by similarity alone: no topic
    was ever given to them and no link was judged. Each names the deep-read items of the trail it
    is nearest to (``near``). Returns (the closest ``limit`` of them, how many there are)."""
    read = sorted((i for i in trail if i.get("stage") == "done"), key=_key, reverse=True)[:PROBE_MAX]
    probes = brain_search.item_vectors(i["id"] for i in read)
    members = {i["id"] for i in trail}
    ranked = []
    widest = max(config.trail_distances())
    for item_id, by_probe in brain_search.distances_at_stage(probes, stage="coarse", max_distance=widest).items():
        near = sorted(by_probe.items(), key=lambda pair: (pair[1], pair[0]))
        if item_id not in members and hangs_on(d for _, d in near):
            ranked.append((near[0][1], near[1][1] if len(near) > 1 else 1.0, item_id, near[:2]))
    ranked.sort()
    shown = ranked[:max(0, limit)]
    rows = brain.get_items(r[2] for r in shown)
    return [{**_view(rows[item_id]), "summary_zh": "", "prev": [], "outside": 0, "loose": True,
             "near": [{"item_id": other, "distance": round(d, 3)} for other, d in near]}
            for _, _, item_id, near in shown if item_id in rows], len(ranked)


def in_order(items: list[dict]) -> list[dict]:
    return sorted(items, key=_key)


def similar_read(item: dict) -> dict:
    """For an item that was not deep-read: the deep-read items it sits closest to (``similar``) and
    the topics whose trail it hangs on (``trails``), by the same rule as loose_items."""
    vector = brain.get_item_vector(item["id"])
    if vector is None:
        return {"similar": [], "trails": []}
    limits = config.trail_distances()
    near = brain_search.nearest_at_stage(vector, stage="done", k=SIMILAR_SCAN, max_distance=max(limits),
                                         exclude_item_id=item["id"])
    others = brain.get_items(n["item_id"] for n in near)
    topics_of = brain.item_topics(others)
    by_topic: dict[int, list[float]] = {}
    names: dict[int, str] = {}
    for n in near:
        for topic in topics_of.get(n["item_id"], []):
            by_topic.setdefault(topic["id"], []).append(n["distance"])
            names[topic["id"]] = topic["name"]
    trails = sorted((min(ds), tid) for tid, ds in by_topic.items() if hangs_on(ds))
    shown = [n for n in near if n["item_id"] in others and n["distance"] <= limits[1]][:SIMILAR_SHOWN]
    insights = brain.get_insights(n["item_id"] for n in shown)
    return {"similar": [{"other": {**_view(others[n["item_id"]]),
                                   "summary_zh": (insights.get(n["item_id"]) or {}).get("summary_zh", "")},
                         "distance": round(n["distance"], 3), "earlier": is_earlier(others[n["item_id"]], item)}
                        for n in shown],
            "trails": [{"id": tid, "name": names[tid]} for _, tid in trails[:TRAILS_SHOWN]]}


def _trail_topic(topics: list[dict], linked: list[int], topics_of: dict[int, list[dict]]) -> dict | None:
    """Of an item's topics, the one most of its linked items sit in: where its trail is best read."""
    if not topics:
        return None
    shared = Counter(t["id"] for other in linked for t in topics_of.get(other, []))
    best = max(topics, key=lambda t: shared[t["id"]])  # max keeps the first on a tie
    return {"id": best["id"], "name": best["name"]}


def recent(limit: int = 20, offset: int = 0, *, new_only: bool = True) -> tuple[list[dict], bool]:
    """The items read last, each with what it continues (``prev``: linked items that came earlier)
    and what continues it (``next``). Returns (items, whether there are more)."""
    rows = knowledge.recently_read(limit + 1, offset, new_only=new_only)
    more, rows = len(rows) > limit, rows[:limit]
    by_id = {r["id"]: r for r in rows}
    links = knowledge.links_touching(by_id)
    ends = {end for link in links for end in (link["src_item_id"], link["dst_item_id"])}
    others = {**brain.get_items(ends - set(by_id)), **by_id}
    insights, topics_of = brain.get_insights(by_id), brain.item_topics(ends | set(by_id))
    out = []
    for item in rows:
        sides: dict[str, list[dict]] = {"prev": [], "next": []}
        for link in links:  # strongest first
            if item["id"] not in (link["src_item_id"], link["dst_item_id"]):
                continue
            other = others.get(link["dst_item_id"] if link["src_item_id"] == item["id"] else link["src_item_id"])
            if other is None:
                continue
            seen = seen_from(item, link, other)
            sides["prev" if seen["earlier"] else "next"].append(
                {"link_id": link["id"], "item": _view(other), "relation": link["relation"],
                 "strength": link["strength"], "rationale_zh": seen["rationale_zh"]})
        insight = insights.get(item["id"]) or {}
        topics = topics_of.get(item["id"], [])
        linked = [entry["item"]["id"] for side in sides.values() for entry in side]
        out.append({**_view(item), "summary_zh": insight.get("summary_zh", ""),
                    "recall_note_zh": insight.get("recall_note_zh", ""), "topics": topics,
                    "prev": sides["prev"][:FEED_LINKS], "next": sides["next"][:FEED_LINKS],
                    "prev_count": len(sides["prev"]), "next_count": len(sides["next"]),
                    "trail_topic": _trail_topic(topics, linked, topics_of)})
    return out, more
