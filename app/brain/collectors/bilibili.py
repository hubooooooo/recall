"""Bilibili favourites (design §5.3, §13.4).

The logged-in collection browser opens the owner's own favourites page; the page
loads the folder list and folder contents from Bilibili's web API without any
request signature (checked 2026-11-30), and the collector requests further pages
of the same endpoint from inside that page, with the page's own cookies, the way
the page itself does. Nothing is forged and nothing is written: only read
endpoints appear in this module.

Contents come newest favourite first (order=mtime); reading stops at the newest
favourite time seen last run, or at the first-sync window.
"""
from __future__ import annotations

import json
import random
from datetime import datetime
from typing import Any, Callable, Optional
from urllib.parse import urlencode

from app.brain.collectors import browser
from app.brain.collectors.base import CollectorError, FetchResult, RawItem, from_timestamp, register, shape

API = "https://api.bilibili.com"
PAGE_SIZE = 20
MAX_PAGES = 5  # per folder and run: 100 favourites
WEB_LOCATION = "333.1387"
RATE_LIMIT_CODES = {-352, -412, -509, -799}
VIDEO, AUDIO = 2, 12

# Runs inside the page: the same GET the favourites page makes, with the page's cookies.
_GET_JSON = """async (url) => {
  try {
    const r = await fetch(url, {credentials: 'include'});
    return {status: r.status, text: await r.text()};
  } catch (e) { return {status: 0, text: String(e)}; }
}"""

Call = Callable[[str, dict], Any]


def check(status: int, text: str) -> Any:
    """Turn one API answer into its data, or a CollectorError of the right kind."""
    if status == 0:
        raise CollectorError("network", f"请求失败：{text[:200]}")
    if status in (412, 429):
        raise CollectorError("rate_limited", f"HTTP {status}")
    if status >= 500:
        raise CollectorError("network", f"HTTP {status}")
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        raise CollectorError("schema_changed", f"HTTP {status}，返回的不是 JSON") from None
    code = body.get("code")
    if code == -101:
        raise CollectorError("auth_expired", "B 站登录已失效")
    if code in RATE_LIMIT_CODES:
        raise CollectorError("rate_limited", f"B 站返回 {code}：{body.get('message', '')}")
    if code != 0:
        raise CollectorError("schema_changed", f"B 站返回 {code}：{body.get('message', '')}", sample=shape(body))
    return body.get("data")


def parse_media(m: dict, folder: str) -> Optional[RawItem]:
    """One favourite → RawItem; None for removed videos and types we do not process."""
    if not isinstance(m, dict) or "fav_time" not in m or "type" not in m:
        raise CollectorError("schema_changed", "收藏内容缺少 fav_time / type 字段", sample=shape(m))
    if m.get("title") == "已失效视频" or (m.get("attr") or 0) & 1:
        return None  # removed by its uploader
    kind = m.get("type")
    author = (m.get("upper") or {}).get("name") or ""
    common = dict(title=m.get("title") or "", author=author, published_at=from_timestamp(m.get("pubtime")),
                  collected_at=from_timestamp(m.get("fav_time")), cover_url=m.get("cover") or "",
                  text=m.get("intro") or "", duration_s=float(m["duration"]) if m.get("duration") else None,
                  raw={"folder": folder})
    if kind == VIDEO and m.get("bvid"):
        return RawItem("bilibili", m["bvid"], f"https://www.bilibili.com/video/{m['bvid']}", **common)
    if kind == AUDIO and m.get("id"):
        return RawItem("bilibili", f"au{m['id']}", f"https://www.bilibili.com/audio/au{m['id']}", media="audio",
                       **common)
    return None  # e.g. collections of other kinds


def _folders(call: Call, mid: str, source: dict) -> tuple[list[dict], dict, dict, Any]:
    """The owner's folders, and the source config with new folders switched on."""
    data = call("/x/v3/fav/folder/created/list-all", {"up_mid": mid, "web_location": WEB_LOCATION}) or {}
    folders = data.get("list") or []
    config = dict(source.get("config") or {})
    known = dict(config.get("folders") or {})
    for f in folders:
        entry = known.get(str(f.get("id")), {"enabled": True})  # new folders are on by default
        known[str(f.get("id"))] = {**entry, "title": f.get("title") or "", "count": f.get("media_count") or 0}
    config["folders"] = known
    return folders, config, known, data


def _page(call: Call, fid: str, pn: int) -> dict:
    return call("/x/v3/fav/resource/list", {
        "media_id": fid, "pn": pn, "ps": PAGE_SIZE, "keyword": "", "order": "mtime", "type": 0, "tid": 0,
        "platform": "web", "web_location": WEB_LOCATION}) or {}


def collect(call: Call, mid: str, source: dict, *, since: datetime, pause: Callable[[], None] = lambda: None
            ) -> FetchResult:
    """Read the owner's enabled folders newest first, down to each folder's cursor."""
    folders, config, known, data = _folders(call, mid, source)
    stored = source.get("cursor") or {}
    cursor = dict(stored.get("folders") or {})
    # A folder with more new favourites than one run reads (MAX_PAGES) keeps its old cursor and
    # continues from the next page on the following run, until it reaches that cursor; only then
    # does the cursor move to the newest favourite seen. (Moving it at once would skip the rest.)
    pending = {k: dict(v) for k, v in (stored.get("pending") or {}).items()}
    floor = int(since.timestamp())
    items: dict[str, RawItem] = {}
    found = 0
    for f in folders:
        fid = str(f.get("id"))
        if not known[fid].get("enabled", True):
            continue
        last = int(cursor.get(fid) or floor)
        resume = pending.pop(fid, None)
        start = int(resume["pn"]) if resume else 1
        newest = max(last, int(resume["newest"])) if resume else last
        complete = False
        for pn in range(start, start + MAX_PAGES):
            page = _page(call, fid, pn)
            medias = page.get("medias") or []
            reached = False
            for m in medias:
                found += 1
                fav_time = int((m or {}).get("fav_time") or 0)
                if fav_time <= last:
                    reached = True
                    break
                newest = max(newest, fav_time)
                item = parse_media(m, known[fid]["title"])
                if item and item.external_id not in items:
                    items[item.external_id] = item
            if reached or not page.get("has_more"):
                complete = True
                break
            pause()
        if complete:
            cursor[fid] = newest
        else:
            pending[fid] = {"pn": start + MAX_PAGES, "newest": newest}
    ordered = sorted(items.values(), key=lambda i: i.collected_at or since, reverse=True)
    out_cursor: dict = {"folders": cursor}
    if pending:
        out_cursor["pending"] = pending
    return FetchResult(items=ordered, cursor=out_cursor, found=found, config=config,
                       sample={"folders": shape(data), "contents": "ok"})


IMPORT_PAGES = 10  # per import batch: 200 favourites


def backfill(call: Call, mid: str, source: dict, cursor: dict, *, pages: int = IMPORT_PAGES,
             pause: Callable[[], None] = lambda: None) -> FetchResult:
    """One import batch: continue through the enabled folders, page by page, oldest last."""
    folders, config, known, data = _folders(call, mid, source)
    finished = list(cursor.get("finished") or [])
    items: dict[str, RawItem] = {}
    found = used = 0
    for f in folders:
        fid = str(f.get("id"))
        if fid in finished or not known[fid].get("enabled", True):
            continue
        pn = int(cursor.get("pn") or 1) if cursor.get("folder") == fid else 1
        while True:
            if used >= pages:
                return FetchResult(items=list(items.values()), cursor={"folder": fid, "pn": pn, "finished": finished},
                                   found=found, config=config)
            page = _page(call, fid, pn)
            used += 1
            for m in page.get("medias") or []:
                found += 1
                item = parse_media(m, known[fid]["title"])
                if item and item.external_id not in items:
                    items[item.external_id] = item
            if not page.get("has_more"):
                finished.append(fid)
                break
            pn += 1
            pause()
    return FetchResult(items=list(items.values()), cursor={"finished": finished}, found=found, config=config, done=True)


class BilibiliFavorites:
    platform, kind, name = "bilibili", "favorites", "B 站收藏夹"
    import_pace_s = 1800

    def _open(self, context):
        mid = next((c["value"] for c in context.cookies() if c["name"] == "DedeUserID"
                    and c["domain"].endswith("bilibili.com")), None)
        if not mid:
            raise CollectorError("auth_expired", "采集浏览器里没有登录 B 站")
        page = context.new_page()
        # "commit": the page only has to be there for the requests below. Waiting for its scripts made
        # every sync fail while Bilibili's static file server did not answer (2026-12-27).
        try:
            page.goto(f"https://space.bilibili.com/{mid}/favlist", wait_until="commit", timeout=30000)
        except Exception as exc:  # noqa: BLE001 - Playwright timeouts and connection errors
            raise CollectorError("network", f"打不开收藏夹页面：{type(exc).__name__}") from None

        def call(path: str, params: dict) -> Any:
            got = page.evaluate(_GET_JSON, f"{API}{path}?{urlencode(params)}")
            return check(int(got.get("status") or 0), got.get("text") or "")

        nav = call("/x/web-interface/nav", {}) or {}
        if not nav.get("isLogin"):
            raise CollectorError("auth_expired", "B 站登录已失效")
        return mid, call, lambda: page.wait_for_timeout(random.randint(1000, 2000))

    def backfill(self, source: dict, cursor: dict) -> FetchResult:
        with browser.session() as context:
            mid, call, pause = self._open(context)
            return backfill(call, mid, source, cursor, pause=pause)

    def fetch(self, source: dict, *, since: datetime) -> FetchResult:
        with browser.session() as context:
            mid, call, pause = self._open(context)
            return collect(call, mid, source, since=since, pause=pause)


register(BilibiliFavorites())
