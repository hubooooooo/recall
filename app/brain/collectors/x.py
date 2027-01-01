"""X: the owner's own posts and reposts (requirements §4.1, design §5.3, §13.4).

The owner's browser (ego lite by default, where X is signed in; or the collection
browser) opens the owner's own profile, first the posts tab, then the reposts tab,
and reads the timeline data each tab itself loads, reaching the end of the list
slowly (a few seconds between loads, at most 10 per tab) until the posts are older
than the cursor. The cursor moves only when both tabs got that far; otherwise the next
sync reads down to the same place again, with more patience. Nothing is requested on
the side and nothing is written.

Rules: the owner's own posts are "my view"; plain reposts are favourites of the
original post; quote posts and replies to other people are out of scope; a thread
of the owner replying to themself becomes one item. Text posts are understood
from their text directly; posts with video are transcribed like any video.
"""
from __future__ import annotations

import logging
import random
import re
from datetime import datetime, timezone
from typing import Any, Iterator, Optional
from urllib.parse import unquote

from app.brain.collectors import browser, ego
from app.brain.collectors.base import CollectorError, FetchResult, RawItem, register, shape

log = logging.getLogger("app.brain.collectors.x")

# The profile tabs' own timeline requests. In 2026 X renamed the posts tab's request
# UserOriginalsTimeline and moved reposts to their own tab (UserRepostsTimeline).
TIMELINE = re.compile(r"/i/api/graphql/[^/]+/(UserTweets|UserOriginalsTimeline|UserRepostsTimeline)\b")
TABS = ("", "/reposts")
MAX_SCREENS = 10
CATCH_UP_SCREENS, CATCH_UP_MINUTES = 100, 15  # after a sync that stopped short: waits for X's allowance
MIN_TEXT = 15  # text posts shorter than this (links aside) have nothing to understand


def _substance(text: str) -> int:
    return len(re.sub(r"https?://\S+", "", text or "").strip())


def _unwrap(result: Optional[dict]) -> Optional[dict]:
    if not isinstance(result, dict):
        return None
    if result.get("__typename") == "TweetWithVisibilityResults":
        result = result.get("tweet")
    return result if isinstance(result, dict) and result.get("legacy") else None


def _screen_name(tweet: dict) -> str:
    user = ((tweet.get("core") or {}).get("user_results") or {}).get("result") or {}
    return (user.get("core") or {}).get("screen_name") or (user.get("legacy") or {}).get("screen_name") or ""


def _text(tweet: dict) -> str:
    note = (((tweet.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}).get("text")
    return note or (tweet.get("legacy") or {}).get("full_text") or ""


def _with_quote(tweet: dict) -> str:
    """A post's text and that of the post it quotes: "2,000+ and counting" says nothing without it."""
    quoted = _unwrap((tweet.get("quoted_status_result") or {}).get("result"))
    return f"{_text(tweet)}\n\n引用 @{_screen_name(quoted)}：{_text(quoted)}" if quoted else _text(tweet)


def _created(tweet: dict) -> Optional[datetime]:
    try:
        return datetime.strptime((tweet.get("legacy") or {}).get("created_at", ""), "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        return None


def _media(tweet: dict) -> str:
    media = ((tweet.get("legacy") or {}).get("extended_entities") or {}).get("media") or []
    return "video" if any(m.get("type") in ("video", "animated_gif") for m in media) else "text"


def timeline_tweets(payload: dict, *, pinned: bool = True) -> Iterator[dict]:
    """Every tweet result in one UserTweets response, in timeline order (a pinned post, of any age, first)."""
    user = (((payload.get("data") or {}).get("user") or {}).get("result") or {})
    timeline = (user.get("timeline_v2") or user.get("timeline") or {}).get("timeline")
    if not isinstance(timeline, dict) or "instructions" not in timeline:
        raise CollectorError("schema_changed", "时间线数据里没有 instructions", sample=shape(payload))
    for instruction in timeline["instructions"]:
        entries = instruction.get("entries") or ([instruction["entry"]] if pinned and instruction.get("entry") else [])
        for entry in entries:
            content = entry.get("content") or {}
            contents = [content.get("itemContent")] + [((i.get("item") or {}).get("itemContent"))
                                                       for i in content.get("items") or []]
            for item in contents:
                tweet = _unwrap(((item or {}).get("tweet_results") or {}).get("result"))
                if tweet:
                    yield tweet


def to_items(tweets: list[dict], owner_id: str) -> list[RawItem]:
    """Apply the §4.1 rules; merge the owner's self-reply threads into their first post."""
    items: dict[str, RawItem] = {}
    threads: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for tweet in tweets:
        if tweet.get("rest_id") in seen:
            continue  # pinned posts and conversation modules can repeat a post
        seen.add(tweet.get("rest_id"))
        legacy = tweet["legacy"]
        retweeted = _unwrap((legacy.get("retweeted_status_result") or {}).get("result"))
        if retweeted:
            rid = retweeted.get("rest_id") or retweeted["legacy"].get("id_str")
            if rid and rid not in items:
                items[rid] = RawItem("x", rid, f"https://x.com/i/status/{rid}", title=_text(retweeted)[:80],
                                     author=_screen_name(retweeted), published_at=_created(retweeted),
                                     collected_at=_created(tweet), text=_with_quote(retweeted), media=_media(retweeted),
                                     origin="collected", raw={"kind": "repost"})
            continue
        if legacy.get("user_id_str") != owner_id or legacy.get("is_quote_status"):
            continue  # someone else's post in a conversation module, or a quote post
        reply_to = legacy.get("in_reply_to_user_id_str")
        if reply_to and reply_to != owner_id:
            continue  # a reply to someone else
        threads.setdefault(legacy.get("conversation_id_str") or tweet["rest_id"], []).append(tweet)
    for conversation, posts in threads.items():
        posts.sort(key=lambda t: int(t["rest_id"]))
        first = posts[0]
        tid = first["rest_id"]
        text = "\n\n".join(_text(p) for p in posts)
        items[tid] = RawItem("x", tid, f"https://x.com/i/status/{tid}", title=_text(first)[:80],
                             author=_screen_name(first), published_at=_created(first), collected_at=_created(first),
                             text=text, media="video" if any(_media(p) == "video" for p in posts) else "text",
                             origin="my_view", raw={"kind": "thread" if len(posts) > 1 else "post",
                                                    "posts": [p["rest_id"] for p in posts]})
    kept = [i for i in items.values() if i.media != "text" or _substance(i.text) >= MIN_TEXT]
    return sorted(kept, key=lambda i: i.collected_at.timestamp() if i.collected_at else 0, reverse=True)


def _floor(source: dict, since: datetime) -> datetime:
    last = (source.get("cursor") or {}).get("last_at")
    return datetime.fromisoformat(last) if last else since


def select_new(items: list[RawItem], source: dict, *, since: datetime, short: bool = False
               ) -> tuple[list[RawItem], dict]:
    """Keep items newer than the cursor (or the first-sync window) and move the cursor forward.
    When the reading stopped short of it, older posts are still missing: the cursor stays."""
    floor = _floor(source, since)
    fresh = [i for i in items if i.collected_at and i.collected_at > floor]
    if short:
        return fresh, {"last_at": floor.isoformat(), "short": True}
    newest = max([i.collected_at for i in fresh] + [floor])
    return fresh, {"last_at": newest.isoformat()}


def owner_from_payloads(payloads: list) -> str:
    """The profile owner's id: the timeline response names its user."""
    for payload in payloads:
        user = (((payload or {}).get("data") or {}).get("user") or {}).get("result") or {}
        if user.get("rest_id"):
            return str(user["rest_id"])
        for tweet in timeline_tweets(payload):  # own posts outnumber reposts' originals
            if not (tweet.get("legacy") or {}).get("retweeted_status_result"):
                return tweet["legacy"].get("user_id_str") or ""
    return ""


def owner_id_from(cookies: list[dict]) -> Optional[str]:
    twid = next((c["value"] for c in cookies if c["name"] == "twid"), "")
    m = re.search(r"u=(\d+)", unquote(twid))
    return m.group(1) if m else None


def from_payloads(payloads: list, source: dict, *, since: datetime, owner: str, note: str = "") -> FetchResult:
    """`note`: why the reading stopped short of the cursor ("" when it got there)."""
    if not payloads:
        raise CollectorError("schema_changed", "X 主页没有加载时间线数据（UserTweets / UserOriginalsTimeline）")
    tweets = [t for p in payloads for t in timeline_tweets(p)]
    items, cursor = select_new(to_items(tweets, owner), source, since=since, short=bool(note))
    return FetchResult(items=items, cursor=cursor, found=len(tweets), sample={"timeline": shape(payloads[0])}, note=note)


def _check_ego(data: dict) -> None:
    """What ego lite saw on X's own pages: signed out (sent to the login flow), or signed in
    but without the side-bar link to the owner's profile (X changed its page)."""
    if data.get("profileMissing"):
        raise CollectorError("schema_changed", "X 首页上没有找到「个人资料」链接，X 可能改版了")
    if not data.get("signedIn") or "/login" in (data.get("url") or ""):
        raise CollectorError("auth_expired", "ego lite 里没有登录 X，或 X 登录已失效")


IMPORT_MINUTES = 45  # the import's first try at one tab; every further try gets as much again
IMPORT_SCREENS = 1000  # only against a page that never ends: the minutes are what limits a try
IMPORT_TRIES = 3  # then the import waits for the owner, who can continue it on the sources page
STOPS = {"rate_limited": "X 限流（429）", "stalled": "页面不再加载", "lost": "中间有几页没读出来",
         "time": "到了单次时间上限", "screens": "到了翻屏上限", "nothing": "没有加载时间线"}


def _short(stops: dict[str, str]) -> str:
    """Why the tabs did not all get to the cursor or the end of their list, for the log; "" when they did."""
    return "；".join(f"「{'转帖' if tab else '帖子'}」页{STOPS.get(stops.get(tab, ''), '没有读')}" for tab in TABS
                     if stops.get(tab) not in ("reached", "end"))


EPOCH = datetime(2006, 1, 1, tzinfo=timezone.utc)


class XOwnPosts:
    platform, kind, name = "x", "own_posts", "X 我的发帖和转推"
    import_pace_s = 3600

    def backfill(self, source: dict, cursor: dict) -> FetchResult:
        """One profile tab per batch, slowly, as far back as the page goes (the posts and reposts
        tabs go an hour apart). A tab is done only when X's list ended; cut short, it is read
        again an hour later. The page can only start from the newest post, so each new try gets
        more time, and what is already stored is skipped. Older history can come from X's own
        archive (scripts/recall_import_x_archive.py)."""
        if not ego.enabled_for("x"):
            result = self.fetch({}, since=EPOCH)
            return FetchResult(items=result.items, cursor={}, found=result.found, done=True)
        done_tabs = list(cursor.get("tabs_done") or [])
        tab = next((t for t in ("", "/reposts") if t not in done_tabs), None)
        if tab is None:
            return FetchResult(items=[], cursor=cursor, done=True)
        tries = int(cursor.get("tries") or 0) + 1
        try:
            data = ego.x_timeline(EPOCH.isoformat(), TIMELINE.pattern, IMPORT_SCREENS, tabs=(tab,),
                                  minutes=IMPORT_MINUTES * tries)
        except ego.EgoError as exc:
            raise CollectorError("network", f"{exc}（ego lite 需要在这台 Mac 上运行）") from None
        _check_ego(data)
        payloads = data.get("appended") or []
        if not payloads:
            if data.get("rateLimited"):
                raise CollectorError("rate_limited", "X 暂时限制了访问（429），稍后继续导入")
            raise CollectorError("schema_changed", "X 主页没有加载时间线数据")
        owner = str(data.get("uid") or "") or owner_from_payloads(payloads)
        tweets = [t for p in payloads for t in timeline_tweets(p)]
        read = (data.get("read") or {}).get(tab) or {}
        stop = read.get("stop") or ("rate_limited" if data.get("rateLimited") else "stalled")
        oldest = datetime.fromtimestamp(read["oldest"] / 1000, tz=timezone.utc).date().isoformat() if read.get("oldest") else ""
        name = "转帖" if tab else "帖子"
        log.info("X import %s: %d screens, %d posts, oldest %s, rate limited: %s, stopped: %s (try %d)",
                 tab or "/posts", read.get("screens") or 0, len(tweets), oldest or "?",
                 "yes" if data.get("rateLimited") else "no", stop, tries)
        reads = {**(cursor.get("reads") or {}), tab: {"screens": read.get("screens") or 0, "posts": len(tweets),
                                                      "oldest": oldest, "stop": stop}}
        result = FetchResult(items=to_items(tweets, owner), cursor={"tabs_done": done_tabs, "reads": reads},
                             found=len(tweets), sample={"rate_limited": bool(data.get("rateLimited"))})
        if stop == "end":
            done_tabs.append(tab)
            result.done = len(done_tabs) == 2
            result.note = f"「{name}」页最早到 {oldest}。" if oldest else ""
        else:
            result.cursor["tries"] = tries
            result.stopped = tries >= IMPORT_TRIES
            result.note = f"「{name}」页还没读到底，最早读到 {oldest or '未知'}，停下的原因：{STOPS.get(stop, stop)}"
        return result

    def reopen(self, cursor: dict) -> Optional[dict]:
        """Imports before 2026-12-29 called a tab done wherever it stopped (40 screens or a 429) and
        kept no record of it: read the reposts, by far the longer tab, again."""
        return None if cursor.get("reads") else {"tabs_done": [""]}

    def fetch(self, source: dict, *, since: datetime) -> FetchResult:
        floor = _floor(source, since)
        behind = bool((source.get("cursor") or {}).get("short"))  # the last sync stopped short of the floor
        screens = CATCH_UP_SCREENS if behind else MAX_SCREENS
        if ego.enabled_for("x"):  # signed in in the owner's ego lite
            try:
                data = ego.x_timeline(floor.isoformat(), TIMELINE.pattern, screens,
                                      minutes=CATCH_UP_MINUTES if behind else 0)
            except ego.EgoError as exc:
                raise CollectorError("network", f"{exc}（ego lite 需要在这台 Mac 上运行）") from None
            _check_ego(data)
            owner = str(data.get("uid") or "") or owner_from_payloads(data.get("appended") or [])
            stops = {tab: read.get("stop") or "" for tab, read in (data.get("read") or {}).items()}
            return from_payloads(data.get("appended") or [], source, since=since, owner=owner, note=_short(stops))
        with browser.session() as context:
            cookies = [c for c in context.cookies() if c["domain"].endswith(("x.com", "twitter.com"))]
            owner = owner_id_from(cookies)
            if not owner or not any(c["name"] == "auth_token" for c in cookies):
                raise CollectorError("auth_expired", "采集浏览器里没有登录 X")
            payloads: list[Any] = []

            def on_response(response):
                if TIMELINE.search(response.url):
                    try:
                        payloads.append(response.json())
                    except Exception:  # noqa: BLE001 - not JSON
                        pass

            page = context.new_page()
            page.on("response", on_response)
            try:
                page.goto(f"https://x.com/i/user/{owner}", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)
            except Exception as exc:  # noqa: BLE001 - Playwright timeouts and connection errors
                raise CollectorError("network", f"打不开 X 主页：{type(exc).__name__}") from None
            if "/login" in page.url or "/i/flow/login" in page.url:
                raise CollectorError("auth_expired", "X 登录已失效")
            profile = page.url.split("?")[0].rstrip("/")
            stops = {}
            for tab in TABS:  # posts, then reposts (their own tab since 2026)
                start = len(payloads)
                if tab:
                    page.goto(profile + tab, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(4000)
                stops[tab] = "screens"
                for _ in range(screens):
                    dated = [d for d in (_created(t) for p in payloads[start:] for t in timeline_tweets(p, pinned=False)) if d]
                    if dated and min(dated) <= floor:
                        stops[tab] = "reached"  # what we already have
                        break
                    count = len(payloads)
                    page.evaluate("() => window.scrollTo(0, document.scrollingElement.scrollHeight)")
                    page.wait_for_timeout(random.randint(2000, 4000))
                    if len(payloads) == count:  # nothing more: the end only after an answer without posts
                        ended = count > start and not any(timeline_tweets(payloads[-1], pinned=False))
                        stops[tab] = "end" if ended else "stalled"
                        break
        return from_payloads(payloads, source, since=since, owner=owner, note=_short(stops))


register(XOwnPosts())
