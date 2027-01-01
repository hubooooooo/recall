"""YouTube liked videos (design §5.3, §13.4).

yt-dlp reads the owner's "Liked videos" playlist (list=LL) with the collection
browser's cookies, as a flat list: no video is downloaded here. The list is ordered
by when each video was liked but carries no like time, so the cursor is the list of
ids seen last time: new likes are the entries above the known ones, however many there
are (base.newer). The first sync only records the current list (older likes are imported
in phase 4).

Google will not sign in inside the automated collection browser, so by default the
list is read in the owner's own ego lite browser, where YouTube is already signed in
(app.brain.collectors.ego); yt-dlp with the collection browser's cookies remains the
path when ego lite is not used.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.brain.collectors import browser, ego
from app.brain.collectors.base import CATCH_UP, CollectorError, FetchResult, RawItem, newer, register, shape

LIKES_URL = "https://www.youtube.com/playlist?list=LL"
WINDOW = 50  # entries read per run; more only when none of them was seen before


def classify(message: str) -> CollectorError:
    text = message.lower()
    if any(k in text for k in ("sign in", "login", "cookies", "private", "members-only", "401", "403")):
        return CollectorError("auth_expired", "YouTube 登录已失效，或采集浏览器里没有登录 YouTube")
    if "not a bot" in text or "429" in text or "too many requests" in text:
        return CollectorError("rate_limited", "YouTube 要求验证不是机器人，或请求太频繁")
    if any(k in text for k in ("timed out", "timeout", "connection", "network", "name resolution", "ssl")):
        return CollectorError("network", message[:200])
    return CollectorError("schema_changed", message[:300])


def read_likes(cookies: str, limit: int = WINDOW) -> dict:
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "playlistend": limit,
            "socket_timeout": 30, "cookiefile": cookies, "skip_download": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(LIKES_URL, download=False) or {}
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises DownloadError / ExtractorError
        raise classify(str(exc)) from None


def collect(info: dict, source: dict, *, now: datetime) -> FetchResult:
    entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
    if info and "entries" not in info:
        raise CollectorError("schema_changed", "点赞列表里没有 entries", sample=shape(info))
    seen = list((source.get("cursor") or {}).get("seen") or [])
    fresh, cursor, note = newer([e for e in entries if e.get("id")], seen, window=WINDOW,
                                last=not seen or bool(info.get("last")), lost=bool(info.get("lost")))
    if not seen:  # first sync: remember where the list stands, import nothing
        return FetchResult(items=[], cursor=cursor, found=len(entries), sample={"likes": shape(info)})
    items = []
    for e in fresh:
        if e.get("title") in ("[Private video]", "[Deleted video]"):
            continue
        thumbs = e.get("thumbnails") or []
        items.append(RawItem("youtube", e["id"], f"https://www.youtube.com/watch?v={e['id']}",
                             title=e.get("title") or "", author=e.get("channel") or e.get("uploader") or "",
                             collected_at=now, cover_url=(thumbs[-1].get("url") if thumbs else "") or "",
                             duration_s=float(e["duration"]) if e.get("duration") else None))
    return FetchResult(items=items, cursor=cursor, found=len(entries), sample={"likes": shape(info)}, note=note)


def seconds(clock: str) -> float | None:
    try:
        parts = [int(p) for p in clock.split(":")]
    except ValueError:
        return None
    total = 0
    for part in parts:
        total = total * 60 + part
    return float(total) if parts else None


def from_ego(data: dict) -> dict:
    """ego lite's reading of the likes page → the yt-dlp-like shape collect() takes."""
    if not data.get("signedIn"):
        raise CollectorError("auth_expired", "ego lite 里没有登录 YouTube")
    if data.get("error") or not isinstance(data.get("items"), list):
        raise CollectorError("schema_changed", "点赞页里没找到视频列表", sample=shape(data))
    entries = []
    for item in data["items"]:
        if not item.get("id") or (item.get("type") and item["type"] != "LOCKUP_CONTENT_TYPE_VIDEO"):
            continue
        entries.append({"id": item["id"], "title": item.get("title") or "", "channel": item.get("channel") or "",
                        "duration": seconds(item.get("duration") or ""),
                        "thumbnails": [{"url": item["thumb"]}] if item.get("thumb") else []})
    return {"entries": entries, "_shape": {"keys": data.get("keys")}, "lost": bool(data.get("lost")),
            "last": bool(data.get("complete")) or len(data["items"]) >= CATCH_UP}


def backfill_items(data: dict, *, now: datetime) -> FetchResult:
    """The whole likes list as one import batch (the list carries no like times). A list that was
    not read to its end is stored too, and read again by the next batch."""
    info = from_ego(data)
    items = []
    for e in info["entries"]:
        if not e.get("id") or e.get("title") in ("[Private video]", "[Deleted video]"):
            continue
        thumbs = e.get("thumbnails") or []
        items.append(RawItem("youtube", e["id"], f"https://www.youtube.com/watch?v={e['id']}", title=e.get("title") or "",
                             author=e.get("channel") or "", cover_url=(thumbs[-1].get("url") if thumbs else "") or "",
                             duration_s=e.get("duration")))
    # Newest like first: give each an ordering time just below the import time, so recent likes
    # are read first by the daily deep reading (requirements §4.5).
    for rank, item in enumerate(items):
        item.collected_at = now - timedelta(minutes=rank)
    complete = bool(data.get("complete"))
    return FetchResult(items=items, cursor={"complete": complete}, found=len(items), done=complete)


class YouTubeLikes:
    platform, kind, name = "youtube", "likes", "YouTube 赞过的视频"
    import_pace_s = 3600

    def backfill(self, source: dict, cursor: dict) -> FetchResult:
        if not ego.enabled_for("youtube"):
            raise CollectorError("auth_expired", "导入 YouTube 点赞需要 ego lite（Google 不允许在采集浏览器里登录）")
        try:
            data = ego.youtube_all_likes()
        except ego.EgoError as exc:
            raise CollectorError("network", f"{exc}（ego lite 需要在这台 Mac 上运行）") from None
        return backfill_items(data, now=datetime.now(timezone.utc))

    def fetch(self, source: dict, *, since: datetime) -> FetchResult:
        seen = list((source.get("cursor") or {}).get("seen") or [])

        def short(info: dict) -> bool:  # more new likes than one window: read on, down to the known ones
            return bool(seen) and not {e.get("id") for e in info.get("entries") or [] if e}.intersection(seen)

        if ego.enabled_for("youtube"):
            try:
                info = from_ego(ego.youtube_likes(WINDOW))
                if short(info):
                    info = from_ego(ego.youtube_all_likes(known=seen, most=CATCH_UP))
            except ego.EgoError as exc:
                raise CollectorError("network", f"{exc}（ego lite 需要在这台 Mac 上运行）") from None
            return collect(info, source, now=datetime.now(timezone.utc))
        with browser.cookies_file("youtube") as cookies:
            if not cookies:
                raise CollectorError("auth_expired", "采集浏览器里没有登录 YouTube")
            info = read_likes(cookies)
            if short(info):  # yt-dlp reads the whole list or up to the limit, or it fails
                info = {**read_likes(cookies, CATCH_UP), "last": True}
        return collect(info, source, now=datetime.now(timezone.utc))


register(YouTubeLikes())
