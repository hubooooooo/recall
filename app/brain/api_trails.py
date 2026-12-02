"""Trails (design §13.9): read-only views of how saved items follow one another. No model calls.

* GET /api/brain/topics/{id}/trail — a topic's items in the order they appeared, each with the
  earlier items it is linked to.
* GET /api/brain/trails/recent     — the items read last and what each one continues.

Registered on the same owner-only router as app.brain.api.
"""
from __future__ import annotations

from fastapi import HTTPException

from app.brain import owner as owner_mod, trails
from app.brain.api import ok, router
from app.data_access import brain, brain_knowledge as knowledge

MAX_OFFSET = 100_000


@router.get("/trails/recent")
def recent_trails(limit: int = 20, offset: int = 0, scope: str = "new"):
    """scope=new: what was shared or synced; scope=all: also the old favourites as they are read."""
    owner_mod.require_owner()
    if scope not in ("new", "all"):
        raise HTTPException(400, detail={"code": "bad_scope", "message": "scope 只能是 new 或 all"})
    limit, offset = max(1, min(limit, 50)), max(0, min(offset, MAX_OFFSET))
    items, more = trails.recent(limit, offset, new_only=scope == "new")
    return ok({"items": items, "next_offset": offset + limit if more else None})


@router.get("/topics/{topic_id}/trail")
def topic_trail(topic_id: int):
    owner_mod.require_owner()
    topic = knowledge.get_topic(topic_id)
    if topic is None:
        raise HTTPException(404, "没有这个主题")
    items = trails.topic_trail(topic_id)
    category = next((c for c in brain.list_categories() if c["code"] == topic.get("category_code")), None)
    return ok({"topic": {k: v for k, v in topic.items() if k != "page"}, "category": category, "items": items,
               "links": sum(len(i["prev"]) for i in items)})
