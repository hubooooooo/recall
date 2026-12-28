"""Old favourites: import batches, coarse indexing, daily deep reading (design §13.5)."""
import json
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import db
from app.brain import backlog, config, knowledge, llm, notify, retrieval
from app.brain.collectors import base, bilibili, ego, x, youtube
from app.brain.pipeline import stages
from app.brain.worker import Worker
from app.data_access import brain, brain_backlog, brain_search, brain_sync, current_user, user_scope
from app.gateway.embeddings import vector_blob
from tests.test_brain_collectors import NOW, media, timeline, tweet
from tests.test_brain_pipeline import fake_vector


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    monkeypatch.setattr(knowledge, "embed", lambda text: vector_blob(fake_vector(text)))
    monkeypatch.setattr(notify, "send", lambda *a, **k: {"delivered": 0, "error": ""})
    with user_scope("u-" + uuid.uuid4().hex):
        brain.ensure_categories()
        yield


def raw(ext, days, text="简介文字"):
    return base.RawItem("bilibili", ext, f"https://www.bilibili.com/video/{ext}", title=f"旧视频 {ext}",
                        author="UP", collected_at=NOW - timedelta(days=days), text=text)


def run(kinds=("import", "coarse")):
    Worker(current_user(), kinds=kinds).drain()


def test_import_batches_store_coarse_items_that_are_searchable(owner, monkeypatch):
    batches = [base.FetchResult(items=[raw("BV1", 400, "讲 量化 投资 的 入门"), raw("BV2", 30)], cursor={"pn": 2}),
               base.FetchResult(items=[raw("BV3", 900), raw("BV1", 400)], cursor={"finished": ["1"]}, done=True)]

    class Fake:
        platform, kind, name, import_pace_s = "bilibili", "favorites", "B 站收藏夹", 0

        def backfill(self, source, cursor):
            return batches.pop(0)
    monkeypatch.setattr(base, "collectors", lambda: {("bilibili", "favorites"): Fake()})
    shared, _ = brain.upsert_item(platform="bilibili", external_id="BV2", canonical_url="u", via="share")
    source = brain_sync.ensure_source("bilibili", "favorites")
    backlog.start_import(source["id"])
    run()
    source = brain_sync.get_source(source["id"])
    assert (source["import_status"], source["imported"], source["import_cursor"]) == ("done", 2, {"finished": ["1"]})
    items = {i["external_id"]: i for i in brain.list_items()}
    assert (items["BV1"]["depth"], items["BV1"]["stage"], items["BV1"]["via"]) == ("coarse", "coarse", "import")
    assert items["BV2"]["depth"] == "deep" and items["BV2"]["via"] == "share"  # already there: untouched
    assert brain_search.search_text("量化 投资")[0]["item_id"] == items["BV1"]["id"]
    assert len(brain.item_chunks(items["BV1"]["id"])) == 1 and brain.get_item_vector(items["BV1"]["id"])
    assert brain.job_counts().get("fetch") is None  # coarse only: no download, no model call
    assert brain_backlog.depth_counts()["bilibili"] == {"deep": 0, "coarse": 2, "to_transcribe": 0, "reading": 0, "failed": 0}


def test_pausing_stops_the_import(owner, monkeypatch):
    class Fake:
        platform, kind, name, import_pace_s = "bilibili", "favorites", "B 站收藏夹", 3600
        calls = 0

        def backfill(self, source, cursor):
            Fake.calls += 1
            return base.FetchResult(items=[raw(f"BV{Fake.calls}", 10)], cursor={"pn": Fake.calls + 1})
    monkeypatch.setattr(base, "collectors", lambda: {("bilibili", "favorites"): Fake()})
    source = brain_sync.ensure_source("bilibili", "favorites")
    backlog.start_import(source["id"])
    run()
    assert Fake.calls == 1  # the next batch waits an hour
    backlog.pause_import(source["id"])
    from sqlalchemy import update

    from app.data_access.brain import BrainJob
    from app.data_access.session import write_session
    with write_session() as session:  # make the waiting batch due now
        session.execute(update(BrainJob).where(BrainJob.kind == "import").values(run_after=NOW - timedelta(days=1)))
    run()
    assert Fake.calls == 1 and brain_sync.get_source(source["id"])["import_status"] == "paused"
    backlog.start_import(source["id"])  # resume
    run()
    assert Fake.calls == 2 and brain_sync.get_source(source["id"])["imported"] == 2


def test_resuming_soon_after_a_pause_keeps_one_import_chain(owner, monkeypatch):
    """Pause and start again while the next batch still waits: no second chain runs alongside."""
    class Fake:
        platform, kind, name, import_pace_s = "bilibili", "favorites", "B 站收藏夹", 3600
        calls = 0

        def backfill(self, source, cursor):
            Fake.calls += 1
            return base.FetchResult(items=[raw(f"BW{Fake.calls}", 10)], cursor={"pn": Fake.calls + 1})
    monkeypatch.setattr(base, "collectors", lambda: {("bilibili", "favorites"): Fake()})
    source = brain_sync.ensure_source("bilibili", "favorites")
    backlog.start_import(source["id"])
    run()
    backlog.pause_import(source["id"])
    backlog.start_import(source["id"])  # resumed within the hour
    backlog.start_import(source["id"])  # and pressed twice
    run()
    assert Fake.calls == 2  # the waiting batch ran at once, exactly once
    counts = brain.job_counts().get("import", {})
    assert counts.get("queued", 0) == 1, counts


def test_daily_deep_reads_follow_the_priority_order(owner, monkeypatch):
    monkeypatch.setattr(config, "deep_reads_per_day", lambda: 3)
    ids = {}
    for ext, days in (("old_a", 800), ("old_b", 700), ("recent", 10), ("asked", 600)):
        item, _ = brain.upsert_item(platform="bilibili", external_id=ext, canonical_url=f"u/{ext}", depth="coarse",
                                    collected_at=NOW - timedelta(days=days), title=ext)
        brain.update_item(item["id"], stage="coarse")
        text = "量子 计算 入门" if ext == "asked" else f"无关 内容 {ext}"
        brain.set_item_vector(item["id"], vector_blob(fake_vector(text)))
        ids[ext] = item["id"]
    brain_backlog.record_question("量子 计算 入门", vector_blob(fake_vector("量子 计算 入门")))
    assert brain_backlog.pick_for_deep_reading(3, question_distance=0.45, now=NOW) == [ids["recent"], ids["asked"], ids["old_b"]]
    assert backlog.queue_deep_reads(now=NOW) == 3
    assert backlog.queue_deep_reads(now=NOW) == 0  # today's number is used up
    assert {j["kind"] for j in brain.item_jobs(ids["recent"])} == {"fetch"}
    assert brain.item_jobs(ids["recent"])[0]["lane"] == "backlog" and brain.get_item(ids["recent"])["stage"] == "queued"
    assert brain_backlog.deep_reads_in_progress() == 3
    assert not backlog.promote(ids["recent"], lane="realtime")  # already picked
    assert backlog.promote(ids["old_a"], lane="realtime")  # a question cites it: read now, outside the count
    assert brain.item_jobs(ids["old_a"])[0]["lane"] == "realtime"


def test_finished_deep_reads_still_count_against_today(owner, monkeypatch):
    """Finishing a deep read makes the item "deep"; it must still use up today's number."""
    from app.brain import jobs

    monkeypatch.setattr(config, "deep_reads_per_day", lambda: 2)
    for n in range(5):
        item, _ = brain.upsert_item(platform="bilibili", external_id=f"c{n}", canonical_url=f"u/c{n}",
                                    depth="coarse", collected_at=NOW - timedelta(days=n), title=f"c{n}")
        brain.update_item(item["id"], stage="coarse")
    assert backlog.queue_deep_reads(now=NOW) == 2
    monkeypatch.setitem(jobs._HANDLERS, "fetch", lambda job: None)
    Worker(current_user(), kinds=("fetch",)).drain()
    assert brain_backlog.deep_reads_in_progress() == 0
    assert backlog.queue_deep_reads(now=NOW) == 0  # two read today, finished or not


def test_finishing_the_pipeline_makes_an_item_deep(owner, monkeypatch):
    from app.brain import jobs

    item, _ = brain.upsert_item(platform="bilibili", external_id="d", canonical_url="u", depth="coarse")
    brain.update_item(item["id"], stage="coarse")
    backlog.promote(item["id"], lane="backlog")
    monkeypatch.setitem(jobs._HANDLERS, "fetch", lambda job: None)
    Worker(current_user(), kinds=("fetch",)).drain()
    assert (brain.get_item(item["id"])["stage"], brain.get_item(item["id"])["depth"]) == ("done", "deep")


@pytest.fixture
def old_videos(owner, monkeypatch):
    """Two old favourites: one with subtitles, one that only a transcription can turn into words."""
    ids = {}
    for days, ext in enumerate(("silent", "subtitled"), 1):
        item, _ = brain.upsert_item(platform="bilibili", external_id=ext, canonical_url=f"u/{ext}", depth="coarse",
                                    via="import", collected_at=NOW - timedelta(days=days), title=ext)
        brain.update_item(item["id"], stage="coarse")
        ids[ext] = item["id"]
    monkeypatch.setattr(stages.browser, "available", lambda: False)  # no cookies to read
    heard = [{"start": 0, "end": 5, "text": "这一句字幕写得足够长，" * 8}]
    monkeypatch.setattr(stages.media, "probe", lambda url, cookies=None: {
        "title": url, "formats": [{"format_id": "a", "acodec": "mp4a"}],
        "subtitles": {"ai-zh": [{"ext": "srt", "data": "x"}]} if url == "u/subtitled" else {}})
    monkeypatch.setattr(stages.media, "download_subtitle", lambda fmt, cookies=None: heard)
    yield ids


def test_the_daily_batch_leaves_transcriptions_for_later(old_videos, monkeypatch):
    monkeypatch.setattr(config, "deep_reads_per_day", lambda: 1)
    silent, subtitled = old_videos["silent"], old_videos["subtitled"]
    assert backlog.queue_deep_reads(now=NOW) == 1  # the newest one, which has no subtitles
    run(("fetch",))
    item = brain.get_item(silent)
    assert (item["stage"], item["depth"], item["needs_transcript"], item["error"]) == ("coarse", "coarse", 1, "")
    assert brain.job_counts().get("transcribe") is None  # nothing sent, nothing paid
    assert backlog.queue_deep_reads(now=NOW) == 1  # it was not read, so another one takes its place
    run(("fetch",))
    assert brain.get_item(subtitled)["needs_transcript"] == 0
    assert [j["kind"] for j in brain.item_jobs(subtitled) if j["status"] == "queued"] == ["understand"]
    assert backlog.queue_deep_reads(now=NOW) == 0  # today's one is being read, and the marked one is not picked again
    monkeypatch.setattr(config, "deep_reads_per_day", lambda: 9)
    assert backlog.queue_deep_reads(now=NOW) == 0
    assert brain_backlog.depth_counts()["bilibili"] == {"deep": 0, "coarse": 0, "to_transcribe": 1, "reading": 1, "failed": 0}
    assert [i["id"] for i in brain.list_items(stage="to_transcribe")] == [silent] and brain.list_items(stage="coarse") == []


def test_a_marked_video_is_transcribed_when_it_is_asked_for(old_videos):
    silent = old_videos["silent"]
    backlog.promote(silent, lane="backlog")
    run(("fetch",))
    assert brain.get_item(silent)["needs_transcript"] == 1
    assert backlog.promote(silent, lane="realtime")  # an answer cites it, or the owner presses 现在精读
    run(("fetch",))
    [job] = [j for j in brain.item_jobs(silent) if j["status"] == "queued"]
    assert (job["kind"], job["lane"]) == ("transcribe", "realtime")
    assert brain.get_item(silent)["needs_transcript"] == 0


def test_transcriptions_can_be_switched_on_for_the_daily_batch(old_videos, monkeypatch):
    silent = old_videos["silent"]
    backlog.promote(silent, lane="backlog")
    run(("fetch",))
    monkeypatch.setenv("RECALL_DEEP_TRANSCRIBE", "1")
    assert backlog.queue_deep_reads(now=NOW) == 2  # the marked one is picked again
    run(("fetch",))
    [job] = [j for j in brain.item_jobs(silent) if j["status"] == "queued"]
    assert (job["kind"], job["lane"]) == ("transcribe", "backlog")


def test_the_daily_batch_leaves_long_recordings_waiting(old_videos, monkeypatch):
    silent = old_videos["silent"]
    monkeypatch.setenv("RECALL_DEEP_TRANSCRIBE", "1")
    brain.update_item(silent, duration_s=3601)
    assert backlog.queue_deep_reads(now=NOW) == 2  # only the page tells that this one has no subtitles
    run(("fetch",))
    item = brain.get_item(silent)
    assert (item["stage"], item["needs_transcript"]) == ("coarse", 1)
    assert brain.job_counts().get("transcribe") is None
    assert backlog.queue_deep_reads(now=NOW) == 0  # marked and too long: not picked again
    monkeypatch.setenv("RECALL_DEEP_TRANSCRIBE_MAX_MINUTES", "61")
    assert backlog.queue_deep_reads(now=NOW) == 1
    run(("fetch",))
    [job] = [j for j in brain.item_jobs(silent) if j["status"] == "queued"]
    assert (job["kind"], job["lane"]) == ("transcribe", "backlog")


@pytest.mark.parametrize("on, minutes, duration, transcribes", [
    ("0", "60", 60, False), ("1", "60", 3600, True), ("1", "60", 3601, False),
    ("1", "60", None, True), ("1", "0", 36_000, True), ("1", "", 3601, False)])
def test_which_recordings_the_batch_transcribes(monkeypatch, on, minutes, duration, transcribes):
    monkeypatch.setenv("RECALL_DEEP_TRANSCRIBE", on)
    monkeypatch.setenv("RECALL_DEEP_TRANSCRIBE_MAX_MINUTES", minutes)
    assert config.batch_transcribes(duration) is transcribes


def test_a_lost_login_or_a_failed_download_is_not_taken_for_no_subtitles(old_videos, monkeypatch):
    silent, subtitled = old_videos["silent"], old_videos["subtitled"]
    without = stages.media.probe
    monkeypatch.setattr(stages.media, "probe", lambda url, cookies=None: {
        **without(url), **({"subtitles_need_login": True} if url == "u/silent" else {})})

    def broken(fmt, cookies=None):
        raise OSError("connection reset")
    monkeypatch.setattr(stages.media, "download_subtitle", broken)
    for item_id in (silent, subtitled):
        backlog.promote(item_id, lane="backlog")
    run(("fetch",))
    waiting, failing = brain.get_item(silent), brain.get_item(subtitled)
    assert (waiting["stage"], waiting["needs_transcript"]) == ("queued", 0) and "重新登录" in waiting["error"]
    assert failing["needs_transcript"] == 0 and brain.job_counts().get("transcribe") is None
    assert "connection reset" in brain.item_jobs(subtitled)[-1]["last_error"]


def test_new_saves_are_transcribed_as_before(old_videos):
    item, _ = brain.upsert_item(platform="bilibili", external_id="new", canonical_url="u/new", via="share")
    brain.enqueue_job("fetch", item_id=item["id"], lane="backlog")
    run(("fetch",))
    assert "transcribe" in [j["kind"] for j in brain.item_jobs(item["id"])]


def test_answers_mark_coarse_sources_and_read_them_at_once(owner, monkeypatch):
    from app.brain import answer
    from app.brain.schemas import Answer

    class Emb:
        def __init__(self, text):
            self.vector, self.model = fake_vector(text), "fake"
    monkeypatch.setattr(retrieval.embeddings, "embed_for_task", lambda text, task: Emb(text))
    monkeypatch.setattr(llm, "configured", lambda task: True)
    seen = {}

    def fake_run(task, system, user, model, *, lane="realtime", timeout=None):
        seen["user"] = user
        return llm.LLMResult(value=Answer(answer_zh="有一条讲量化 [1]", citations=[{"source": 1}]), model="m", tokens=1)
    monkeypatch.setattr(answer.llm, "run", fake_run)
    backlog.ingest_coarse([raw("BVq", 500, "量化 投资 入门 讲解")])
    run(("coarse",))
    final = answer.ask("量化 投资 入门", user_id=current_user())
    assert "只有标题和简介，还没精读" in seen["user"]
    assert final["citations"][0]["coarse"] is True
    cited = brain.get_item(final["citations"][0]["item_id"])
    assert cited["stage"] == "queued" and brain.item_jobs(cited["id"])[-1]["lane"] == "realtime"
    assert brain_backlog.recent_question_vectors()  # the question is remembered for prioritising


def test_bilibili_backfill_continues_page_by_page():
    pages = {("11", n): {"medias": [media(f"BV{n}{i}", 100 * n + i) for i in range(2)], "has_more": n < 3}
             for n in (1, 2, 3)}
    pages[("22", 1)] = {"medias": [media("BVc", 5)], "has_more": False}

    def call(path, params):
        if path.endswith("list-all"):
            return {"list": [{"id": 11, "title": "默认", "media_count": 6}, {"id": 22, "title": "C", "media_count": 1}]}
        return pages[(params["media_id"], params["pn"])]
    first = bilibili.backfill(call, "42", {}, {}, pages=2)
    assert [i.external_id for i in first.items] == ["BV10", "BV11", "BV20", "BV21"] and not first.done
    assert first.cursor == {"folder": "11", "pn": 3, "finished": []}
    second = bilibili.backfill(call, "42", {"config": first.config}, first.cursor, pages=2)
    assert [i.external_id for i in second.items] == ["BV30", "BV31", "BVc"] and second.done
    assert second.cursor == {"finished": ["11", "22"]}


def test_youtube_backfill_orders_likes_newest_first():
    data = {"signedIn": True, "complete": True, "items": [{"id": "new", "title": "a"}, {"id": "old", "title": "b"},
                                                          {"id": "p", "title": "[Private video]"}]}
    result = youtube.backfill_items(data, now=NOW)
    assert [i.external_id for i in result.items] == ["new", "old"] and result.done
    assert result.items[0].collected_at > result.items[1].collected_at


# A stand-in for the likes page: 3 parts of 2 videos, the next one loaded by reaching the end of
# the list. DEAF scrolls do nothing, like those made before the page is ready for them.
_FAKE_LIKES_PAGE = """
const video = (n) => ({ playlistVideoRenderer: { videoId: "v" + n } });
const part = (n) => [video(2 * n), video(2 * n + 1), ...(n < 2 ? [{ continuationItemViewModel: {} }] : [])];
let deaf = __DEAF__, loaded = 0, events = [];
const contents = [{ itemSectionRenderer: { contents: part(0) } }];
globalThis.ytcfg = { get: () => true };
globalThis.document = { scrollingElement: { scrollHeight: 1 } };
globalThis.window = { ytcfg, scrollTo: () => {
  if (deaf-- > 0 || loaded >= 2) return;
  loaded += 1;
  events.push({ method: "Network.responseReceived", params: { requestId: String(loaded), response: { url: "/youtubei/v1/browse" } } });
}, ytInitialData: { contents: { twoColumnBrowseResultsRenderer: { tabs: [{ tabRenderer: { content: { sectionListRenderer: { contents } } } }] } } } };
const page = {
  goto: async () => {}, waitForFunction: async () => {}, waitForTimeout: async () => {},
  evaluate: async (fn) => fn(), events: async () => events.splice(0),
  cdp: async (method, params) => method === "Network.getResponseBody" ? { body: JSON.stringify({ onResponseReceivedActions: [
    { appendContinuationItemsAction: { continuationItems: part(Number(params.requestId)) } }] }) } : {},
};
const taskSpace = async () => ({ page: () => page, finish: async () => {} });
const save = async (value) => console.log(JSON.stringify(value));
"""


def _node():
    bundled = list(Path(sys.prefix).glob("lib/python*/site-packages/playwright/driver/node"))
    return shutil.which("node") or (str(bundled[0]) if bundled else None)


@pytest.mark.skipif(_node() is None, reason="needs Node.js")
@pytest.mark.parametrize("deaf, videos, complete", [(0, 6, True), (9, 6, True), (10**6, 2, False)])
def test_youtube_import_does_not_take_a_stalled_page_for_the_end_of_the_list(monkeypatch, deaf, videos, complete):
    # Seen 2026-12-28: the first scroll came too early, only the first part was read and the import was called done.
    def run_in_node(script, timeout):
        source = _FAKE_LIKES_PAGE.replace("__DEAF__", str(deaf)) + script.replace("__NETWORK_BUFFERS__", "{}")
        done = subprocess.run([_node(), "--input-type=module"], input=source, capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    monkeypatch.setattr(ego, "run", run_in_node)
    monkeypatch.setattr(ego, "enabled_for", lambda platform: True)
    result = youtube.YouTubeLikes().backfill({}, {})
    assert [i.external_id for i in result.items] == [f"v{n}" for n in range(videos)]
    assert result.done is complete and result.cursor == {"complete": complete}


def test_x_backfill_reads_one_tab_per_batch(monkeypatch):
    calls = []

    def fake_timeline(floor, pattern, screens, tabs):
        calls.append(tabs)
        if tabs == ("/reposts",) and len(calls) == 2:
            return {"signedIn": True, "uid": "1", "appended": [], "rateLimited": True}
        body = timeline(tweet("110", "我自己写的一段比较长的观点，讲 RAG 的检索质量", days=400))
        return {"signedIn": True, "uid": "1", "appended": [body], "rateLimited": False}
    monkeypatch.setattr(ego, "enabled_for", lambda platform: True)
    monkeypatch.setattr(ego, "x_timeline", fake_timeline)
    collector = x.XOwnPosts()
    first = collector.backfill({}, {})
    assert calls[-1] == ("",) and first.cursor == {"tabs_done": [""]} and not first.done and len(first.items) == 1
    with pytest.raises(base.CollectorError) as exc:  # reposts tab rate-limited: try again later
        collector.backfill({}, first.cursor)
    assert exc.value.kind == "rate_limited"
    last = collector.backfill({}, first.cursor)
    assert calls[-1] == ("/reposts",) and last.done and last.cursor == {"tabs_done": ["", "/reposts"]}


def test_x_archive_keeps_own_posts_and_merges_threads(tmp_path):
    import zipfile

    from app.brain.collectors import x_archive

    def t(tid, text, reply_to=None, parent=None, urls=()):
        out = {"id_str": tid, "full_text": text, "created_at": "Mon Jan 17 10:00:00 +0000 2022",
               "entities": {"urls": [{"expanded_url": u} for u in urls]}}
        if reply_to:
            out.update(in_reply_to_user_id_str=reply_to, in_reply_to_status_id_str=parent)
        return {"tweet": out}
    tweets = [t("1", "我的观点：做产品要先想清楚用户"), t("2", "接着说第二点", reply_to="9", parent="1"),
              t("3", "第三点", reply_to="9", parent="2"), t("4", "RT @a: 别人的帖"),
              t("5", "回复别人", reply_to="7", parent="99"), t("6", "引用", urls=["https://twitter.com/a/status/5"])]
    archive = tmp_path / "x.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("data/account.js", "window.YTD.account.part0 = " + json.dumps([{"account": {"accountId": "9"}}]))
        z.writestr("data/tweets.js", "window.YTD.tweets.part0 = " + json.dumps(tweets))
    owner, read = x_archive.read_archive(archive)
    items = x_archive.to_items(owner, read)
    assert owner == "9" and [i.external_id for i in items] == ["1"]
    assert items[0].text.count("\n\n") == 2 and items[0].raw["kind"] == "thread" and items[0].origin == "my_view"
