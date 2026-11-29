"""Turn a shared link into an item and queue its processing (runs in the owner's scope)."""
from __future__ import annotations

from app.brain.collectors.share import NotALink, parse_share
from app.data_access import brain

__all__ = ["submit", "NotALink"]


def submit(text: str, *, via: str = "share", lane: str = "realtime", note: str = "") -> tuple[dict, bool]:
    """Returns (item, created). A known item is not reprocessed unless it failed before."""
    link = parse_share(text)
    item, created = brain.upsert_item(platform=link.platform, external_id=link.external_id,
                                      canonical_url=link.canonical_url, via=via,
                                      origin="my_view" if via == "my_post" else "collected")
    if note:
        brain.save_content(item["id"], raw_meta={"note": note[:2000]})
    if created or item["stage"] == "failed":
        item = brain.update_item(item["id"], stage="queued", error="")
        brain.enqueue_job("fetch", item_id=item["id"], lane=lane, priority=10 if lane == "realtime" else 0)
    return item, created
