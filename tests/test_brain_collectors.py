"""Collector parsers on recorded response shapes, and the read-only rule (design §5, §13.4)."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.brain.collectors import base, bilibili, x, youtube

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
ts = lambda days: int((NOW - timedelta(days=days)).timestamp())  # noqa: E731


def media(bvid, days, **extra):
    return {"id": 1, "type": 2, "title": f"视频{bvid}", "cover": "c", "intro": "简介", "duration": 600, "attr": 0,
            "upper": {"name": "UP 主"}, "pubtime": ts(days + 30), "fav_time": ts(days), "bvid": bvid, **extra}


def fake_call(pages):
    calls = []

    def call(path, params):
        calls.append((path, dict(params)))
        if path.endswith("list-all"):
            return {"count": 2, "list": [{"id": 11, "title": "默认收藏夹", "media_count": 3},
                                          {"id": 22, "title": "ComfyUI", "media_count": 1}]}
        return pages[(params["media_id"], params["pn"])]
    return call, calls


def test_bilibili_first_sync_window_cursor_and_folders():
    pages = {("11", 1): {"medias": [media("BV1new", 1), media("BV1gone", 2, title="已失效视频"),
                                    {**media("BV1aud", 3), "type": 12, "id": 99}], "has_more": True},
             ("11", 2): {"medias": [media("BV1old", 9)], "has_more": False},
             ("22", 1): {"medias": [media("BV1new", 1)], "has_more": False}}
    call, calls = fake_call(pages)
    result = bilibili.collect(call, "42", {}, since=NOW - timedelta(days=7))
    assert [i.external_id for i in result.items] == ["BV1new", "au99"]
    assert result.items[0].url == "https://www.bilibili.com/video/BV1new" and result.items[0].author == "UP 主"
    assert result.items[0].collected_at == NOW - timedelta(days=1) and result.items[1].media == "audio"
    assert result.cursor == {"folders": {"11": ts(1), "22": ts(1)}}
    assert result.config["folders"]["22"] == {"enabled": True, "title": "ComfyUI", "count": 1}
    assert all("w_rid" not in p and "wts" not in p for _, p in calls)  # no forged signature

    # next run: only what is newer than the cursor; a folder switched off is not read
    pages[("11", 1)] = {"medias": [media("BV1newer", 0), media("BV1new", 1)], "has_more": True}
    call, calls = fake_call(pages)
    config = {"folders": {"11": {"enabled": True}, "22": {"enabled": False}}}
    again = bilibili.collect(call, "42", {"cursor": result.cursor, "config": config}, since=NOW - timedelta(days=7))
    assert [i.external_id for i in again.items] == ["BV1newer"]
    assert not any(p.get("media_id") == "22" for _, p in calls) and again.config["folders"]["22"]["enabled"] is False


def test_bilibili_folder_with_more_than_one_run_of_news_is_read_to_the_end():
    """Over MAX_PAGES new favourites in one folder: the next run continues; nothing is skipped."""
    per, pages_n = bilibili.PAGE_SIZE, bilibili.MAX_PAGES + 2
    fresh = [media(f"BV{n:03d}", 0.001 * (n + 1)) for n in range(per * pages_n)]  # newest first
    pages = {("11", pn): {"medias": fresh[(pn - 1) * per: pn * per], "has_more": pn < pages_n}
             for pn in range(1, pages_n + 1)}
    pages[("22", 1)] = {"medias": [], "has_more": False}
    old_cursor = {"folders": {"11": ts(30), "22": ts(30)}}
    call, _ = fake_call(pages)
    first = bilibili.collect(call, "42", {"cursor": old_cursor}, since=NOW - timedelta(days=7))
    assert len(first.items) == per * bilibili.MAX_PAGES
    assert first.cursor["folders"]["11"] == ts(30)  # not moved past what is still unread
    assert first.cursor["pending"]["11"]["pn"] == bilibili.MAX_PAGES + 1
    call, _ = fake_call(pages)
    second = bilibili.collect(call, "42", {"cursor": first.cursor}, since=NOW - timedelta(days=7))
    seen = {i.external_id for i in first.items} | {i.external_id for i in second.items}
    assert seen == {m["bvid"] for m in fresh}
    assert second.cursor == {"folders": {"11": fresh[0]["fav_time"], "22": ts(30)}}


def test_bilibili_reads_favourites_while_the_pages_scripts_do_not_load(monkeypatch):
    """Only the page itself has to arrive: its scripts come from another server, which was down."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    answers = {"/x/web-interface/nav": {"isLogin": True},
               "/x/v3/fav/folder/created/list-all": {"list": [{"id": 11, "title": "默认收藏夹", "media_count": 1}]},
               "/x/v3/fav/resource/list": {"medias": [media("BV1", 1)], "has_more": False}}

    class Page:
        def goto(self, url, *, wait_until, timeout):
            assert url == "https://space.bilibili.com/42/favlist"
            if wait_until != "commit":
                raise TimeoutError("the scripts never load")

        def evaluate(self, script, url):
            path = url.removeprefix(bilibili.API).split("?")[0]
            return {"status": 200, "text": json.dumps({"code": 0, "data": answers[path]})}

    @contextmanager
    def session():
        yield SimpleNamespace(new_page=Page, cookies=lambda: [
            {"name": "DedeUserID", "value": "42", "domain": ".bilibili.com"}])
    monkeypatch.setattr(bilibili.browser, "session", session)
    result = bilibili.BilibiliFavorites().fetch({}, since=NOW - timedelta(days=7))
    assert [i.external_id for i in result.items] == ["BV1"]


def test_bilibili_error_codes():
    assert bilibili.check(200, json.dumps({"code": 0, "data": {"x": 1}})) == {"x": 1}
    kinds = {code: None for code in (-101, -412, -352, -404)}
    for code in kinds:
        with pytest.raises(base.CollectorError) as exc:
            bilibili.check(200, json.dumps({"code": code, "message": "m"}))
        kinds[code] = exc.value.kind
    assert kinds == {-101: "auth_expired", -412: "rate_limited", -352: "rate_limited", -404: "schema_changed"}
    for status, text, kind in ((0, "TypeError", "network"), (412, "", "rate_limited"), (502, "", "network"),
                               (200, "<html>", "schema_changed")):
        with pytest.raises(base.CollectorError) as exc:
            bilibili.check(status, text)
        assert exc.value.kind == kind
    with pytest.raises(base.CollectorError) as exc:
        bilibili.parse_media({"title": "x"}, "f")
    assert exc.value.kind == "schema_changed" and exc.value.sample == {"title": "str"}


def test_youtube_likes_first_sync_then_new_ones():
    info = {"entries": [{"id": f"v{i}", "title": f"t{i}", "channel": "c", "duration": 60} for i in range(3)]}
    first = youtube.collect(info, {}, now=NOW)
    assert first.items == [] and first.cursor["seen"] == ["v0", "v1", "v2"]
    info = {"entries": [{"id": "new2", "title": "a"}, {"id": "p", "title": "[Private video]"}, {"id": "new1",
            "title": "b", "thumbnails": [{"url": "s"}, {"url": "big"}]}] + info["entries"]}
    later = youtube.collect(info, {"cursor": first.cursor}, now=NOW)
    assert [i.external_id for i in later.items] == ["new2", "new1"]
    assert later.items[1].cover_url == "big" and later.items[0].url == "https://www.youtube.com/watch?v=new2"
    assert later.cursor["seen"][:3] == ["new2", "p", "new1"]
    with pytest.raises(base.CollectorError):
        youtube.collect({"title": "LL"}, {"cursor": first.cursor}, now=NOW)
    assert youtube.classify("Sign in to confirm you're not a bot").kind == "auth_expired"
    assert youtube.classify("HTTP Error 429: Too Many Requests").kind == "rate_limited"
    assert youtube.classify("Read timed out").kind == "network"


def tweet(tid, text, *, user="1", days=0, conv=None, reply_to=None, quote=False, retweet=None, video=False,
          screen="me", quoted=None):
    legacy = {"id_str": tid, "full_text": text, "user_id_str": user, "conversation_id_str": conv or tid,
              "created_at": (NOW - timedelta(days=days)).strftime("%a %b %d %H:%M:%S %z %Y"), "is_quote_status": quote}
    if reply_to:
        legacy["in_reply_to_user_id_str"] = reply_to
    if retweet:
        legacy["retweeted_status_result"] = {"result": retweet}
    if video:
        legacy["extended_entities"] = {"media": [{"type": "video"}]}
    return {"__typename": "Tweet", "rest_id": tid, "legacy": legacy, **({"quoted_status_result": {"result": quoted}} if quoted else {}),
            "core": {"user_results": {"result": {"core": {"screen_name": screen}}}}}


def timeline(*tweets):
    entries = [{"content": {"itemContent": {"tweet_results": {"result": t}}}} for t in tweets]
    return {"data": {"user": {"result": {"timeline": {"timeline": {"instructions": [
        {"type": "TimelineAddEntries", "entries": entries}]}}}}}}


def test_a_repost_brings_the_post_it_quotes():
    """"2,000+ and counting" was all that was kept of a repost; what it was about stood in the quoted post."""
    about = tweet("800", "over 2,000 submissions in just a few days since launch", user="8", screen="maker")
    short = tweet("900", "2,000+ and counting", user="7", quote=True, quoted=about, screen="someone")
    gone = tweet("901", "被引用的帖子已经删掉了，只剩下这段话", user="7", quote=True, quoted={"__typename": "TweetTombstone"})
    items = x.to_items([tweet("120", "RT", retweet=short), tweet("121", "RT", retweet=gone)], "1")
    by_id = {i.external_id: i for i in items}
    assert by_id["900"].text == "2,000+ and counting\n\n引用 @maker：over 2,000 submissions in just a few days since launch"
    assert by_id["900"].title == "2,000+ and counting" and by_id["901"].text == "被引用的帖子已经删掉了，只剩下这段话"


def test_x_rules_threads_reposts_quotes_and_replies():
    original = tweet("900", "别人写的一段关于 Agent 的长文，值得收藏起来慢慢看", user="7", days=20, screen="someone")
    payload = timeline(
        tweet("110", "我对 RAG 的看法：检索质量决定上限，生成只是锦上添花", days=1),
        tweet("111", "补充一点：评估集比模型选择更重要，这是串推的第二条", days=1, conv="110", reply_to="1"),
        tweet("120", "转推", days=2, retweet={"__typename": "TweetWithVisibilityResults", "tweet": original}),
        tweet("130", "引用别人的帖子并评论几句，这个不收进来", days=2, quote=True),
        tweet("140", "@someone 回复别人的帖子也不收进来，按需求文档的规则", days=3, reply_to="7"),
        tweet("150", "哈哈", days=3),
        tweet("160", "一段视频", days=4, video=True))
    tweets = list(x.timeline_tweets(payload))
    items = x.to_items(tweets + tweets[:1], "1")  # repeated posts are ignored
    by_id = {i.external_id: i for i in items}
    assert set(by_id) == {"110", "900", "160"}
    assert by_id["110"].origin == "my_view" and "评估集" in by_id["110"].text and by_id["110"].raw["kind"] == "thread"
    assert by_id["900"].origin == "collected" and by_id["900"].author == "someone"
    assert by_id["900"].collected_at == NOW - timedelta(days=2) and by_id["900"].url == "https://x.com/i/status/900"
    assert by_id["160"].media == "video"
    fresh, cursor = x.select_new(items, {}, since=NOW - timedelta(days=3))
    assert [i.external_id for i in fresh] == ["110", "900"]
    again, _ = x.select_new(items, {"cursor": cursor}, since=NOW - timedelta(days=3))
    assert again == []
    with pytest.raises(base.CollectorError) as exc:
        list(x.timeline_tweets({"data": {"user": {"result": {}}}}))
    assert exc.value.kind == "schema_changed"
    assert x.owner_id_from([{"name": "twid", "value": "u%3D12345"}]) == "12345"


def test_collectors_are_read_only():
    """No collector may like, favourite, follow, post or click: only reading is allowed."""
    forbidden = [r"/fav/resource/(deal|batch-deal|clean|copy|move)", r"archive/like", r"(Create|Delete)(Tweet|Retweet)",
                 r"FavoriteTweet", r"/relation/modify", r"friendships/create", r"/(un)?follow\b", r"\.click\(", r"\.fill\(", r"\.type\(",
                 r"method:\s*['\"](POST|PUT|PATCH|DELETE)"]
    folder = Path(base.__file__).parent
    for path in folder.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            assert not re.search(pattern, text), f"{path.name}: {pattern}"
    assert sorted(base.collectors()) == [("bilibili", "favorites"), ("douyin", "favorites"), ("x", "own_posts"),
                                         ("youtube", "likes")]


def test_response_shapes_keep_no_values():
    sample = base.shape({"token": "secret", "list": [{"title": "私人标题", "n": 1}], "ok": True})
    assert sample == {"token": "str", "list": [{"title": "str", "n": "int"}], "ok": "bool"}
    assert "secret" not in json.dumps(sample, ensure_ascii=False)


def test_youtube_likes_read_in_ego_lite():
    data = {"signedIn": True, "keys": ["lockupViewModel"], "items": [
        {"id": "abc", "type": "LOCKUP_CONTENT_TYPE_VIDEO", "title": "t", "channel": "c", "duration": "1:02:03",
         "thumb": "https://i.ytimg.com/x.jpg"},
        {"id": "pl", "type": "LOCKUP_CONTENT_TYPE_PLAYLIST", "title": "not a video"}]}
    info = youtube.from_ego(data)
    assert info["entries"] == [{"id": "abc", "title": "t", "channel": "c", "duration": 3723.0,
                                "thumbnails": [{"url": "https://i.ytimg.com/x.jpg"}]}]
    assert youtube.seconds("44:31") == 2671.0 and youtube.seconds("") is None
    with pytest.raises(base.CollectorError) as exc:
        youtube.from_ego({"signedIn": False})
    assert exc.value.kind == "auth_expired"
    with pytest.raises(base.CollectorError) as exc:
        youtube.from_ego({"signedIn": True, "error": "no_list"})
    assert exc.value.kind == "schema_changed"


def test_ego_is_opt_out_and_scripts_close_their_space(monkeypatch):
    from app.brain.collectors import ego

    monkeypatch.setattr(ego, "binary", lambda: "/usr/local/bin/ego-browser")
    monkeypatch.delenv("RECALL_EGO_PLATFORMS", raising=False)  # the default, not the test suite's ""
    assert ego.enabled_for("youtube") and ego.enabled_for("x") and ego.enabled_for("douyin")
    assert not ego.enabled_for("bilibili")
    monkeypatch.setenv("RECALL_EGO_PLATFORMS", "")
    assert not ego.enabled_for("youtube")
    monkeypatch.setattr(ego, "binary", lambda: None)
    monkeypatch.setenv("RECALL_EGO_PLATFORMS", "youtube,x")
    assert not ego.enabled_for("x")  # ego lite not installed
    for script in (ego._LIKES, ego._LIKES_ALL, ego._X_TIMELINE, ego._YT_CAPTIONS, ego._DY_FAVS,
                   ego._DY_AUDIO):
        assert "finish({ keep: [] })" in script and "click(" not in script and "fill(" not in script


def test_ego_scripts_never_read_cookies_and_open_pages_without_the_load_event():
    """ego lite 0.6.4 refuses cookie reads (2026-12-01), and Recall does not go around it
    through document.cookie; its goto() waits for the full load unless told otherwise."""
    from app.brain.collectors import ego

    scripts = [v for k, v in vars(ego).items() if k.startswith("_") and k.isupper() and isinstance(v, str)
               and "taskSpace" in v]
    assert len(scripts) >= 6 and not hasattr(ego, "cookies")
    for script in scripts:
        assert "Cookies" not in script and "document.cookie" not in script
        assert 'Network.enable", {})' not in script  # every network log keeps large answers
        for goto in re.findall(r"page\.goto\([^;]*\);", script):
            assert 'waitUntil: "domcontentloaded"' in goto, goto


def test_x_sign_in_and_owner_come_from_the_pages(monkeypatch):
    from app.brain.collectors import ego

    monkeypatch.setattr(ego, "enabled_for", lambda platform: True)
    answers = {}
    monkeypatch.setattr(ego, "x_timeline", lambda *a, **k: answers)
    collector = x.XOwnPosts()
    for data, kind in (({"signedIn": False, "url": "https://x.com/i/flow/login"}, "auth_expired"),
                       ({"signedIn": True, "profileMissing": True, "url": "https://x.com/home"}, "schema_changed")):
        answers.clear()
        answers.update(data)
        with pytest.raises(base.CollectorError) as exc:
            collector.fetch({}, since=NOW - timedelta(days=7))
        assert exc.value.kind == kind
    # No uid from UserByScreenName: the timeline names the owner, whose own post is "my view".
    answers.clear()
    answers.update({"signedIn": True, "uid": None, "url": "https://x.com/me",
                    "appended": [timeline(tweet("110", "我对 RAG 的看法：检索质量决定上限，生成只是锦上添花", days=1))]})
    result = collector.fetch({}, since=NOW - timedelta(days=7))
    assert [(i.external_id, i.origin) for i in result.items] == [("110", "my_view")]


def test_douyin_sign_in_comes_from_the_favourites_list(monkeypatch):
    from app.brain.collectors import douyin, ego

    monkeypatch.setattr(ego, "enabled_for", lambda platform: True)
    for data, kind in (({"signedIn": False, "statusCode": 8}, "auth_expired"),                  # list refused
                       ({"signedIn": False, "items": None, "url": "https://www.douyin.com/user/self"}, "auth_expired"),
                       ({"signedIn": True, "items": None, "rateLimited": True}, "rate_limited"),
                       ({"signedIn": True, "items": None, "seen": 3, "unreadable": 3}, "network"),  # answers dropped
                       ({"signedIn": True, "items": None}, "schema_changed")):                  # list never loaded
        monkeypatch.setattr(ego, "douyin_favorites", lambda known, want, data=data: data)
        with pytest.raises(base.CollectorError) as exc:
            douyin._read([], 10)
        assert exc.value.kind == kind, data
    monkeypatch.setattr(ego, "douyin_favorites", lambda known, want: {"signedIn": True, "items": [], "hasMore": False})
    assert douyin._read([], 10)["items"] == []  # signed in with no favourites is not an error


def test_x_reposts_tab_and_posts_tab_together():
    original = tweet("900", "别人写的一段关于 Agent 的长文，值得收藏起来慢慢看", user="7", days=20, screen="someone")
    posts = timeline(tweet("110", "我对 RAG 的看法：检索质量决定上限，生成只是锦上添花", days=1))
    reposts = timeline(tweet("120", "RT", days=2, retweet=original))
    result = x.from_payloads([posts, reposts], {}, since=NOW - timedelta(days=7), owner="1")
    assert [(i.external_id, i.origin) for i in result.items] == [("110", "my_view"), ("900", "collected")]
    assert result.found == 2 and result.cursor["last_at"].startswith((NOW - timedelta(days=1)).date().isoformat())
    assert x.TIMELINE.search("https://x.com/i/api/graphql/abc/UserRepostsTimeline?variables=1")
    assert x.TIMELINE.search("https://x.com/i/api/graphql/abc/UserOriginalsTimeline?variables=1")
    with pytest.raises(base.CollectorError) as exc:
        x.from_payloads([], {}, since=NOW, owner="1")
    assert exc.value.kind == "schema_changed"


def test_douyin_favourites_sync_and_import():
    from app.brain.collectors import douyin

    def fav(i, images=0):
        return {"id": f"7{i:03d}", "desc": f"第一行标题{i}\n#话题", "created": 1790000000, "author": "作者",
                "duration": 61000, "cover": "c", "images": images, "type": 0}
    data = {"signedIn": True, "hasMore": True, "items": [fav(i) for i in range(5)] + [fav(9, images=3)]}
    first = douyin.collect(data, {}, now=NOW)
    assert first.items == [] and first.cursor["seen"][:2] == ["7000", "7001"]  # no favourite times: baseline
    later = douyin.collect({**data, "items": [fav(100), fav(101)] + data["items"]}, {"cursor": first.cursor}, now=NOW)
    assert [i.external_id for i in later.items] == ["7100", "7101"]
    item = later.items[0]
    assert (item.title, item.duration_s, item.media, item.url) == ("第一行标题100", 61.0, "video",
                                                                     "https://www.douyin.com/video/7100")
    batch = douyin.backfill_batch(data, {"depth": 2}, now=NOW)
    assert [i.external_id for i in batch.items] == ["7002", "7003", "7004", "7009"] and not batch.done
    assert batch.items[-1].media == "text" and batch.cursor == {"depth": 6}
    assert batch.items[0].collected_at > batch.items[1].collected_at
    assert douyin.backfill_batch({**data, "hasMore": False}, {"depth": 0}, now=NOW).done


# ---- more new items than one sync reads, or a page that stops half-way: nothing may be skipped

class SavedList:
    """A list ordered by when things were saved, newest first, as the page shows it: parts of `part`
    entries, read until a known one, `most` entries, the end, or the part where the page stops."""

    def __init__(self, ids, part):
        self.ids, self.part, self.stops_after, self.calls = list(ids), part, None, 0

    def read(self, known, most):
        self.calls += 1
        got, parts = [], 0
        while len(got) < len(self.ids) and len(got) < most and not set(got) & set(known) and parts != self.stops_after:
            got += self.ids[len(got):len(got) + self.part]
            parts += 1
        return got, len(got) >= len(self.ids)


@pytest.fixture(params=["youtube", "douyin"])
def saved(request, monkeypatch):
    """(the list, a sync of it): the real collector on a stand-in for what ego lite reads."""
    from app.brain.collectors import douyin, ego

    page = SavedList([f"old{n}" for n in range(400)], part=100 if request.param == "youtube" else 10)
    entry = lambda i: {"id": i, "title": i, "desc": i}  # noqa: E731

    def likes(known=(), most=10**6):
        got, end = page.read(known, most)
        return {"signedIn": True, "items": [entry(i) for i in got], "complete": end, "lost": False}

    def favourites(known, want):
        got, end = page.read(known, want)
        return {"signedIn": True, "items": [entry(i) for i in got], "hasMore": not end, "lost": False}
    monkeypatch.setattr(ego, "enabled_for", lambda platform: True)
    monkeypatch.setattr(ego, "youtube_likes", lambda limit: {"signedIn": True, "items": [entry(i) for i in page.ids[:limit]]})
    monkeypatch.setattr(ego, "youtube_all_likes", likes)
    monkeypatch.setattr(ego, "douyin_favorites", favourites)
    collector = youtube.YouTubeLikes() if request.param == "youtube" else douyin.DouyinFavorites()
    source = {"cursor": {}}

    def sync():
        result = collector.fetch(source, since=NOW)
        source["cursor"] = result.cursor
        return [i.external_id for i in result.items], result.note
    assert sync() == ([], "")  # the first sync only records where the list stands
    return page, sync


def test_more_new_saves_than_one_window_are_all_read(saved):
    page, sync = saved
    new = [f"new{n}" for n in range(230)]
    page.ids[:0] = new
    assert sync() == (new, "")
    assert sync() == ([], "")
    page.ids[:0] = ["newest"]
    assert sync() == (["newest"], "")


def test_a_list_that_stops_half_way_is_read_on_by_the_next_sync(saved):
    page, sync = saved
    new = [f"new{n}" for n in range(230)]
    page.ids[:0] = new
    page.stops_after = 1
    first, note = sync()
    assert first == new[:len(first)] and 0 < len(first) <= 50 and "还没读到" in note
    page.ids[:0] = ["newer"]  # and the owner goes on saving
    page.stops_after = None
    assert sync() == (["newer", *new], "")  # what was stored before is skipped when it is stored
    assert sync() == ([], "")


def test_a_list_without_anything_seen_before_does_not_import_old_saves(saved, caplog):
    """Another account, or everything seen last time was removed: new and old cannot be told apart."""
    page, sync = saved
    page.ids = [f"other{n}" for n in range(3000)]
    got, note = sync()
    assert got == page.ids[:50] and note == "" and "any more" in caplog.text
    assert sync() == ([], "")


def test_something_saved_again_does_not_hide_the_new_saves_below_it(saved):
    page, sync = saved
    page.ids.remove("old3")
    page.ids[:0] = ["old3", "new1", "new2"]
    assert sync() == (["new1", "new2"], "")


def test_a_part_that_could_not_be_read_keeps_the_cursor():
    from app.brain.collectors import douyin

    seen = {"cursor": {"seen": ["k1", "k2"]}}
    data = {"items": [{"id": "n1"}, {"id": "n9"}, {"id": "k1"}], "hasMore": True, "lost": True}
    result = douyin.collect(data, seen, now=NOW)
    assert [i.external_id for i in result.items] == ["n1", "n9"] and result.cursor == seen["cursor"] and result.note
    info = youtube.from_ego({"signedIn": True, "items": [{"id": "n1"}, {"id": "k1"}], "complete": False, "lost": True})
    assert youtube.collect(info, seen, now=NOW).cursor == seen["cursor"]


def x_reads(monkeypatch, **stops):
    """x_timeline on 30 posts and 30 reposts, one a day: each tab gives as many as `stops` says."""
    from app.brain.collectors import ego

    calls = []
    text = "别人写的一段足够长的文字，值得留下来慢慢看"

    def fake(floor, pattern, screens, minutes=0):
        calls.append((floor[:10], screens, minutes))
        days = (NOW - datetime.fromisoformat(floor)).days
        read, bodies = {}, []
        for tab, name in (("", "posts"), ("/reposts", "reposts")):
            count, stop = stops.get(name, (days, "reached"))
            if stop is None:
                continue  # X said 429 on the tab before: this one is not opened
            read[tab] = {"stop": stop}
            bodies.append(timeline(*[tweet(f"5{d:02d}", "RT", days=d, retweet=tweet(f"9{d:02d}", text, user="7", days=d))
                                     if tab else tweet(f"1{d:02d}", f"我自己写的一段比较长的观点，编号 {d}", days=d)
                                     for d in range(count)]))
        return {"signedIn": True, "uid": "1", "appended": bodies, "read": read}
    monkeypatch.setattr(ego, "enabled_for", lambda platform: True)
    monkeypatch.setattr(ego, "x_timeline", fake)
    return calls, stops


@pytest.mark.parametrize("posts, reposts, note", [
    ((4, "rate_limited"), (0, None), "「帖子」页X 限流（429）；「转帖」页没有读"),
    ((20, "reached"), (5, "stalled"), "「转帖」页页面不再加载"),
    ((20, "reached"), (19, "lost"), "「转帖」页中间有几页没读出来"),
])
def test_x_reads_on_after_a_sync_that_stopped_short(monkeypatch, posts, reposts, note):
    calls, stops = x_reads(monkeypatch, posts=posts, reposts=reposts)
    last = (NOW - timedelta(days=20)).isoformat()
    first = x.XOwnPosts().fetch({"cursor": {"last_at": last}}, since=NOW)
    assert len(first.items) == posts[0] + reposts[0] and first.note == note
    assert first.cursor == {"last_at": last, "short": True}  # not at the newest post: older ones are missing
    stops.clear()
    second = x.XOwnPosts().fetch({"cursor": first.cursor}, since=NOW)
    assert len(second.items) == 40 and second.note == "" and second.cursor == {"last_at": NOW.isoformat()}
    assert calls == [(last[:10], x.MAX_SCREENS, 0), (last[:10], x.CATCH_UP_SCREENS, x.CATCH_UP_MINUTES)]


def test_an_x_first_sync_that_stops_short_keeps_its_window(monkeypatch):
    _, stops = x_reads(monkeypatch, posts=(2, "rate_limited"), reposts=(0, None))
    since = NOW - timedelta(days=7)
    first = x.XOwnPosts().fetch({}, since=since)
    assert first.cursor == {"last_at": since.isoformat(), "short": True}


def test_x_in_the_collection_browser_says_how_far_each_tab_got(monkeypatch):
    """The other way to read X: a pinned old post is not "what we already have"."""
    from contextlib import contextmanager

    from app.brain.collectors import browser, ego

    def body(days):
        made = timeline(*[tweet(f"1{d:02d}", f"我自己写的一段比较长的观点，编号 {d}", days=d) for d in days])
        pin = {"content": {"itemContent": {"tweet_results": {"result": tweet("7", "置顶的一段很久以前的观点，写得很长", days=900)}}}}
        made["data"]["user"]["result"]["timeline"]["timeline"]["instructions"].insert(0, {"type": "TimelinePinEntry", "entry": pin})
        return made

    class Page:
        """Each tab loads its next answer when it is opened and whenever its end is reached."""
        url = "https://x.com/me"

        def __init__(self, tabs):
            self.tabs, self.left = tabs, []

        def on(self, event, handler):
            self.answer = handler

        def load(self):
            if self.left:
                days = self.left.pop(0)
                response = type("R", (), {"url": "https://x.com/i/api/graphql/a/UserTweets", "json": lambda s: body(days)})
                self.answer(response())

        def goto(self, url, **kwargs):
            self.left = list(self.tabs["/reposts" if url.endswith("/reposts") else ""])
            self.load()

        def evaluate(self, script):
            self.load()

        def wait_for_timeout(self, ms):
            pass

    def read(tabs):
        cookies = [{"domain": ".x.com", "name": "auth_token", "value": "t"}, {"domain": ".x.com", "name": "twid", "value": "u=1"}]

        @contextmanager
        def session():
            yield type("C", (), {"cookies": lambda s: cookies, "new_page": lambda s: Page(tabs)})()
        monkeypatch.setattr(browser, "session", session)
        return x.XOwnPosts().fetch({"cursor": {"last_at": (NOW - timedelta(days=5)).isoformat()}}, since=NOW)
    monkeypatch.setattr(ego, "enabled_for", lambda platform: False)
    done = read({"": [[0, 1], [2, 3], [4, 5]], "/reposts": [[0], []]})  # down to the cursor; to the end
    assert len(done.items) == 5 and done.note == "" and done.cursor == {"last_at": NOW.isoformat()}
    cut = read({"": [[0, 1], [2, 3]], "/reposts": [[0], []]})  # the page stops loading before the cursor
    assert len(cut.items) == 4 and cut.note == "「帖子」页页面不再加载" and cut.cursor["short"]
