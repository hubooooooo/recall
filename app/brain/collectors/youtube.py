"""YouTube liked videos (design §5.3, §13.4).

yt-dlp reads the owner's "Liked videos" playlist (list=LL) with the collection
browser's cookies, as a flat list: no video is downloaded here. The list is ordered
by when each video was liked but carries no like time, so the cursor is the list of
ids seen last time: new likes are the entries above the first known one. The first
sync only records the current list (older likes are imported in phase 4).
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.brain.collectors import browser
from app.brain.collectors.base import CollectorError, FetchResult, RawItem, register, shape

LIKES_URL = "https://www.youtube.com/playlist?list=LL"
WINDOW = 50  # entries read per run
REMEMBER = 200  # ids kept in the cursor


def classify(message: str) -> CollectorError:
    text = message.lower()
    if any(k in text for k in ("sign in", "login", "cookies", "private", "members-only", "401", "403")):
        return CollectorError("auth_expired", "YouTube 登录已失效，或采集浏览器里没有登录 YouTube")
    if "not a bot" in text or "429" in text or "too many requests" in text:
        return CollectorError("rate_limited", "YouTube 要求验证不是机器人，或请求太频繁")
    if any(k in text for k in ("timed out", "timeout", "connection", "network", "name resolution", "ssl")):
        return CollectorError("network", message[:200])
    return CollectorError("schema_changed", message[:300])


def read_likes(cookies: str) -> dict:
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "playlistend": WINDOW,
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
    ids = [e.get("id") for e in entries if e.get("id")]
    seen = list((source.get("cursor") or {}).get("seen") or [])
    cursor = {"seen": list(dict.fromkeys(ids + seen))[:REMEMBER]}
    if not seen:  # first sync: remember where the list stands, import nothing
        return FetchResult(items=[], cursor=cursor, found=len(entries), sample={"likes": shape(info)})
    known = set(seen)
    items = []
    for e in entries:
        if e.get("id") in known:
            break
        if not e.get("id") or e.get("title") in ("[Private video]", "[Deleted video]"):
            continue
        thumbs = e.get("thumbnails") or []
        items.append(RawItem("youtube", e["id"], f"https://www.youtube.com/watch?v={e['id']}",
                             title=e.get("title") or "", author=e.get("channel") or e.get("uploader") or "",
                             collected_at=now, cover_url=(thumbs[-1].get("url") if thumbs else "") or "",
                             duration_s=float(e["duration"]) if e.get("duration") else None))
    return FetchResult(items=items, cursor=cursor, found=len(entries), sample={"likes": shape(info)})


class YouTubeLikes:
    platform, kind, name = "youtube", "likes", "YouTube 赞过的视频"

    def fetch(self, source: dict, *, since: datetime) -> FetchResult:
        with browser.cookies_file("youtube") as cookies:
            if not cookies:
                raise CollectorError("auth_expired", "采集浏览器里没有登录 YouTube")
            info = read_likes(cookies)
        return collect(info, source, now=datetime.now(timezone.utc))


register(YouTubeLikes())
