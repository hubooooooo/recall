"""Douyin favourites (requirements §4.1, design §13.5).

Read in the owner's own ego lite browser, where Douyin is signed in: the favourites tab
of the owner's profile, and the list data that page loads itself. Those requests carry
Douyin's own signatures (a_bogus, msToken …), which Recall never computes or sends on
its own: it only reaches the end of the list, slowly and at random intervals, so the
page loads its next part. The list carries no favourite time, so like YouTube likes
the cursor is the ids seen last time, and the first sync only records where the list
stands. A sync reads on until it meets one of them (base.newer). The import reads deeper
each batch, four batches a day (requirements §4.2).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.brain.collectors import ego
from app.brain.collectors.base import CATCH_UP, CollectorError, FetchResult, RawItem, from_timestamp, newer, register

SYNC_WINDOW = 50      # the newest favourites: read by the first sync, or taken when none was seen before
IMPORT_STEP = 300     # each import batch reads this many further down


def to_raw(item: dict, collected_at: datetime) -> RawItem:
    desc = (item.get("desc") or "").strip()
    images = int(item.get("images") or 0)
    duration = float(item["duration"]) / 1000 if item.get("duration") else None
    return RawItem("douyin", str(item["id"]), f"https://www.douyin.com/video/{item['id']}",
                   title=desc.split("\n")[0][:80] or "抖音视频", author=item.get("author") or "",
                   published_at=from_timestamp(item.get("created")), collected_at=collected_at,
                   cover_url=item.get("cover") or "", text=desc, duration_s=duration,
                   media="text" if images else "video", raw={"images": images, "type": item.get("type")})


def _read(known: list[str], want: int) -> dict:
    if not ego.enabled_for("douyin"):
        raise CollectorError("auth_expired", "读取抖音收藏需要 ego lite，并在 ego lite 里登录抖音")
    try:
        data = ego.douyin_favorites(known, want)
    except ego.EgoError as exc:
        raise CollectorError("network", f"{exc}（ego lite 需要在这台 Mac 上运行）") from None
    if not data.get("signedIn"):
        raise CollectorError("auth_expired", "ego lite 里没有登录抖音")
    if not data.get("items") and data.get("rateLimited"):
        raise CollectorError("rate_limited", "抖音暂时限制了访问，稍后再试")
    if not isinstance(data.get("items"), list):
        if data.get("seen"):  # the list was loaded, but the browser no longer had its answers
            raise CollectorError("network", f"收藏页加载了 {data['seen']} 次收藏列表，但一次也没读到内容，下次同步再试")
        raise CollectorError("schema_changed", "收藏页没有加载收藏列表")
    return data


def collect(data: dict, source: dict, *, now: datetime) -> FetchResult:
    seen = list((source.get("cursor") or {}).get("seen") or [])
    items = [i for i in data["items"] if i.get("id")]
    fresh, cursor, note = newer(items, seen, window=SYNC_WINDOW, lost=bool(seen and data.get("lost")),
                                last=not seen or not data.get("hasMore") or len(items) >= CATCH_UP)
    if not seen:  # first sync: no favourite times, so only remember where the list stands
        return FetchResult(items=[], cursor=cursor, found=len(items))
    return FetchResult(items=[to_raw(i, now) for i in fresh], cursor=cursor, found=len(items), note=note)


def backfill_batch(data: dict, cursor: dict, *, now: datetime) -> FetchResult:
    items = [i for i in data["items"] if i.get("id")]
    depth = int(cursor.get("depth") or 0)
    # Newest favourite first: an ordering time just below now, so recent ones are read first.
    raws = [to_raw(item, now - timedelta(minutes=rank)) for rank, item in enumerate(items)]
    return FetchResult(items=raws[depth:], cursor={"depth": len(items)}, found=len(items),
                       done=not data.get("hasMore") or len(items) <= depth)


class DouyinFavorites:
    platform, kind, name = "douyin", "favorites", "抖音收藏"
    import_pace_s = 6 * 3600  # four batches a day

    def fetch(self, source: dict, *, since: datetime) -> FetchResult:
        seen = list((source.get("cursor") or {}).get("seen") or [])
        data = _read(seen, CATCH_UP if seen else SYNC_WINDOW)  # stops at the first part with a known one
        return collect(data, source, now=datetime.now(timezone.utc))

    def backfill(self, source: dict, cursor: dict) -> FetchResult:
        depth = int(cursor.get("depth") or 0)
        data = _read([], depth + IMPORT_STEP)
        return backfill_batch(data, cursor, now=datetime.now(timezone.utc))


register(DouyinFavorites())
