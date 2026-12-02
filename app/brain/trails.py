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

from app.data_access import brain, brain_knowledge as knowledge

EARLIER, LATER = "较早那条", "较晚那条"
FEED_LINKS = 4  # links shown per side for one item of the "recently read" list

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
