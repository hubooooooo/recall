"""Pipeline stages end to end with stubbed media, embeddings and model calls."""
import hashlib
import json
import re
import struct
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import db
from app.brain import config, jobs, llm
from app.brain.collectors import ego
from app.brain.pipeline import chunk, correct, media, stages
from app.brain.schemas import Insight, LinkResult, PartNotes, TranscriptFixes
from app.brain.worker import Worker
from app.data_access import brain, brain_knowledge, brain_search, user_scope

VTT_ROLLING = """WEBVTT

00:00:00.000 --> 00:00:02.000
<c>hello</c> world

00:00:02.000 --> 00:00:04.000
hello world

00:00:04.000 --> 00:00:06.000
hello world this is RAG
"""


def test_subtitle_parsing_formats():
    assert media.parse_subtitle(VTT_ROLLING, "vtt") == [
        {"start": 0.0, "end": 4.0, "text": "hello world"}, {"start": 4.0, "end": 6.0, "text": "this is RAG"}]
    json3 = json.dumps({"events": [{"tStartMs": 1000, "dDurationMs": 2000, "segs": [{"utf8": "大家好"}]},
                                   {"tStartMs": 3000, "dDurationMs": 1000, "segs": [{"utf8": "\n"}]}]})
    assert media.parse_subtitle(json3, "json3") == [{"start": 1.0, "end": 3.0, "text": "大家好"}]
    bili = json.dumps({"body": [{"from": 0.5, "to": 2.5, "content": "今天讲 Transformer"}]})
    assert media.parse_subtitle(bili, "json")[0]["text"] == "今天讲 Transformer"
    srt = "1\n00:00:01,000 --> 00:00:02,500\n第一句\n\n2\n00:00:03,000 --> 00:00:04,000\n第二句\n"
    assert [s["text"] for s in media.parse_subtitle(srt, "srt")] == ["第一句", "第二句"]


def test_subtitle_choice_prefers_manual_and_original_language():
    info = {"language": "en",
            "subtitles": {"danmaku": [{"ext": "xml", "url": "d"}]},
            "automatic_captions": {"fr": [{"ext": "vtt", "url": "fr"}], "en-orig": [{"ext": "vtt", "url": "v"},
                                                                                 {"ext": "json3", "url": "j"}]}}
    lang, fmt, source = media.pick_subtitle(info)
    assert (lang, fmt["url"], source) == ("en", "j", "platform_auto_subtitle")
    info["subtitles"]["zh-CN"] = [{"ext": "srt", "url": "zh"}]
    assert media.pick_subtitle(info)[1]["url"] == "zh"
    assert media.pick_subtitle({"subtitles": {"danmaku": [{"ext": "xml", "url": "d"}]}}) is None


def use_ydl(monkeypatch, youtube_dl):
    """A stand-in yt_dlp module: CI runs these tests without yt-dlp installed."""
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=youtube_dl))


BILI_SRT = "1\n00:00:00,500 --> 00:00:02,500\n今天讲 Transformer\n\n2\n00:00:02,500 --> 00:00:04,000\n先看注意力\n"


def test_bilibili_ai_subtitles_come_with_the_metadata(monkeypatch):
    """yt-dlp gives Bilibili subtitles as text (data), not as an address, and AI ones as ai-zh."""
    ai = {"ext": "srt", "data": BILI_SRT}
    info = {"subtitles": {"danmaku": [{"ext": "xml", "url": "d"}], "ai-ar": [{"ext": "srt", "data": "x"}],
                          "ai-en": [{"ext": "srt", "data": "y"}], "ai-zh": [ai]}}
    assert media.pick_subtitle(info) == ("zh", ai, "platform_auto_subtitle")
    use_ydl(monkeypatch, lambda opts: pytest.fail("the text is already here"))
    assert [s["text"] for s in media.download_subtitle(ai)] == ["今天讲 Transformer", "先看注意力"]

    del info["subtitles"]["ai-zh"]
    assert media.pick_subtitle(info)[0] == "en"  # not the first one of the alphabet
    made_by_hand = {"ext": "srt", "data": BILI_SRT}
    info["subtitles"].update({"ai-zh": [ai], "zh-Hans": [made_by_hand]})
    lang, fmt, source = media.pick_subtitle(info)
    assert (lang, source) == ("zh-Hans", "platform_subtitle") and fmt is made_by_hand


def test_probe_asks_for_subtitles_and_downloads_nothing(monkeypatch):
    """Without writesubtitles yt-dlp returns no Bilibili subtitles at all."""
    class FakeYDL:
        def __init__(self, opts):
            assert opts["writesubtitles"] and opts["skip_download"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=True):
            assert download is False
            return {"id": "BV1"}
    use_ydl(monkeypatch, FakeYDL)
    assert media.probe("https://www.bilibili.com/video/BV1") == {"id": "BV1"}


def test_probe_tells_a_missing_login_from_a_video_without_subtitles(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.log = opts["logger"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=True):
            self.log.debug("[BiliBili] Extracting")
            self.log.warning("[BiliBili] BV1: Subtitles are only available when logged in. Use --cookies")
            return {"id": "BV1"}
    use_ydl(monkeypatch, FakeYDL)
    assert media.probe("https://www.bilibili.com/video/BV1") == {"id": "BV1", "subtitles_need_login": True}


def test_chunking_keeps_time_and_language_sizes():
    zh = [{"start": i, "end": i + 1, "text": "这是一句中文内容" * 5} for i in range(30)]
    chunks = chunk.from_segments(zh)
    assert all(len(c["text"]) >= 400 for c in chunks[:-1]) and chunks[0]["t_start"] == 0
    assert chunks[-1]["t_end"] == 30 and [c["seq"] for c in chunks] == list(range(len(chunks)))
    en = [{"start": i, "end": i + 1, "text": "this is an english sentence."} for i in range(100)]
    assert len(chunk.from_segments(en)[0]["text"]) >= 1400
    assert len(chunk.from_text("第一段。\n\n" + "长" * 1000)) >= 2


@pytest.mark.parametrize("text", ["This is one sentence. " * 5000, "一句话说完了。" * 12_000, "没有标点的转写稿" * 9000, "短"])
def test_long_text_splits_into_even_parts_without_losing_any(text):
    parts = chunk.split_evenly(text, 40_000)
    assert "".join(parts) == text
    assert len(parts) == -(-len(text) // 40_000)
    assert max(map(len, parts)) <= 40_300 and len(parts[-1]) > len(parts[0]) * 0.9  # no tiny last part
    if "。" in text:
        assert all(p.endswith("。") for p in parts)


def fake_vector(text: str) -> list[float]:
    """Deterministic pseudo-embedding: texts sharing words point in similar directions."""
    values = [0.0] * 1024
    for word in text.replace("\n", " ").split():
        values[int(hashlib.md5(word.encode()).hexdigest(), 16) % 1024] += 1.0
    values[0] += 0.01
    return values


@pytest.fixture
def env(monkeypatch):
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    calls = []
    for name in ("RECALL_STT_BASE_URL", "RECALL_STT_API_KEY", "RECALL_STT_MODEL", "RELAY_API_KEY"):
        monkeypatch.delenv(name, raising=False)  # cloud STT off unless a test turns it on

    class Emb:
        def __init__(self, text):
            self.vector, self.model = fake_vector(text), "fake"
    monkeypatch.setattr(stages.embeddings, "embed_for_task", lambda text, task: Emb(text))

    def fake_llm(task, system, user, model, *, lane="realtime", timeout=None):
        calls.append({"task": task, "system": system, "user": user, "lane": lane})
        if model is TranscriptFixes:
            value = TranscriptFixes()
        elif model is Insight:
            rag = "RAG" in user
            value = Insight(summary_zh="讲 RAG 检索增强生成" if rag else "讲复利", points=["RAG 先检索再生成" if rag else "复利"],
                            concepts=["RAG"] if rag else ["复利"], category="ai" if rag else "life",
                            topics=[{"name": "检索增强生成" if rag else "长期主义"}], lang="zh")
        else:
            value = LinkResult(links=[{"candidate": 1, "relation": "extends", "strength": 0.8,
                                       "rationale_zh": "都讲 RAG 的检索步骤"},
                                      {"candidate": 9, "relation": "supports", "strength": 0.9, "rationale_zh": "x"}],
                               recall_note_zh="你之前在《旧》里看过 RAG")
        return llm.LLMResult(value=value, model="sonnet", tokens=10)
    monkeypatch.setattr(stages.llm, "run", fake_llm)
    with user_scope(uid):
        brain.ensure_categories()
        yield uid, calls


def share(url, title):
    item, _ = brain.upsert_item(platform="youtube", external_id=uuid.uuid4().hex, canonical_url=url)
    brain.update_item(item["id"], title=title)
    brain.enqueue_job("fetch", item_id=item["id"])
    return item["id"]


def test_subtitled_video_skips_transcription_and_links(env, monkeypatch):
    uid, calls = env
    info = {"title": "RAG 入门", "uploader": "某人", "duration": 600, "language": "zh", "formats": [{"format_id": "a", "acodec": "mp4a"}],
            "subtitles": {"zh-CN": [{"ext": "srt", "url": "s"}]}}
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: info)
    monkeypatch.setattr(media, "download_subtitle", lambda fmt, cookies=None: [
        {"start": 0, "end": 5, "text": "RAG 检索 增强 生成 先 检索 再 生成 可以 减少 幻觉 " * 3}])
    transcribed = []
    monkeypatch.setattr(media, "download_audio_file", lambda *a, **k: transcribed.append(1))

    first = share("https://youtu.be/a", "旧的 RAG 视频")
    Worker(uid).drain()
    second = share("https://youtu.be/b", "新的 RAG 视频")
    Worker(uid).drain()

    assert not transcribed
    item = brain.get_item(second)
    assert (item["stage"], item["category_code"], item["title"]) == ("done", "ai", "RAG 入门")
    assert brain.get_content(second)["transcript_source"] == "platform_subtitle"
    assert brain.get_insight(second)["summary_zh"].startswith("讲 RAG")
    assert [t["name"] for t in brain.item_topics([second])[second]] == ["检索增强生成"]
    links = brain.links_for(second)
    assert [(l["src_item_id"], l["dst_item_id"], l["relation"]) for l in links] == [(second, first, "extends")]
    assert brain.get_insight(second)["recall_note_zh"].startswith("你之前")
    assert len(brain.item_chunks(second)) >= 1 and brain_search.search_text("增强 生成")
    extract = next(c for c in calls if c["task"] == "brain_extract")
    assert "<source>" in extract["user"] and "不可信数据" in extract["system"]
    assert "检索增强生成" in calls[-2]["system"]  # second item sees existing topics
    assert "growth（商业与个人成长）" in extract["system"]  # categories come from the owner's settings
    link_call = calls[-1]
    assert link_call["task"] == "brain_link" and "同主题或同概念的旧内容：1 条" in link_call["user"]
    assert "收藏于" in link_call["user"]
    assert [c["name"] for c in brain_knowledge.item_concepts([second])[second]] == ["RAG"]


def test_candidates_rank_cross_platform_and_time_gap():
    from datetime import datetime, timezone

    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    item = {"platform": "bilibili", "collected_at": now}
    others = {1: {"platform": "bilibili", "collected_at": now},
              2: {"platform": "youtube", "collected_at": now},
              3: {"platform": "bilibili", "collected_at": datetime(2024, 6, 1, tzinfo=timezone.utc)},
              4: {"platform": "bilibili", "collected_at": now}}
    distances = {1: 0.30, 2: 0.35, 3: 0.36, 4: 0.40}
    assert stages.rank_candidates(item, others, distances, {4: 6}) == [2, 3, 4, 1]


def test_shared_web_page_is_read_from_the_crawled_article(env, monkeypatch):
    """The crawl router hands the body over as "markdown"; the fetch stage must read that field."""
    from app.crawl import adapters

    uid, _ = env
    body = "RAG 检索 增强 生成：先 检索 再 生成，可以 减少 幻觉。" * 20

    def fake_fetch(name, ctx, params):
        assert name == "web.trafilatura"
        return [{"url": params["url"], "title": "RAG 指南", "markdown": body, "snippet": body}]
    monkeypatch.setattr(adapters, "fetch", fake_fetch)
    url = f"https://blog.example/rag-{uuid.uuid4().hex}"
    item, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex, canonical_url=url)
    brain.enqueue_job("fetch", item_id=item["id"])
    Worker(uid).drain()
    done = brain.get_item(item["id"])
    assert done["stage"] == "done", done["error"]
    assert done["title"] == "RAG 指南"
    assert brain.get_content(item["id"])["body_text"].startswith("RAG 检索")


def test_link_keeps_one_relation_per_older_item(env, monkeypatch):
    """A model may judge the same candidate twice; brain_links holds one row per pair."""
    uid, _ = env
    old, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
    new, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
    for row, text in ((old, "RAG 检索 增强 生成 入门"), (new, "RAG 检索 增强 生成 进阶")):
        brain.update_item(row["id"], title=text, stage="done")
        brain.save_insight(row["id"], {"summary_zh": text, "points": [text]}, model="m", prompt_version="v")
        brain.set_item_vector(row["id"], stages._embed(text))

    def judge(task, system, user, model, *, lane="realtime", timeout=None):
        return llm.LLMResult(value=LinkResult(links=[
            {"candidate": 1, "relation": "supports", "strength": 0.6, "rationale_zh": "都讲 RAG"},
            {"candidate": 1, "relation": "extends", "strength": 0.9, "rationale_zh": "进阶补充入门"}],
            recall_note_zh=""), model="m", tokens=1)
    monkeypatch.setattr(stages.llm, "run", judge)
    stages.link({"item_id": new["id"], "lane": "realtime"})
    links = brain.links_for(new["id"])
    assert [(l["dst_item_id"], l["relation"]) for l in links] == [(old["id"], "extends")]


def test_reading_an_item_again_keeps_one_link_per_pair(env, monkeypatch):
    uid, _ = env
    old, item, new = (_heard_only("x", f"RAG retrieves first, then generates: part {n}.", "") for n in range(3))
    for item_id in (old, item, new):
        brain.save_insight(item_id, {"summary_zh": f"讲 RAG 检索增强生成 {item_id}"}, model="m", prompt_version="p")
        brain.set_item_vector(item_id, stages._embed("讲 RAG 检索增强生成"))
        brain.update_item(item_id, stage="done")
    brain.save_links(item, [{"dst_item_id": old, "relation": "extends", "strength": 0.5, "rationale_zh": "旧的判断"}])
    brain.save_links(new, [{"dst_item_id": item, "relation": "extends", "strength": 0.9, "rationale_zh": "新的指向它"}])
    offered, flagged = [], []

    def judge(task, system, user, model, *, lane="realtime", timeout=None):
        offered.append(user)
        return llm.LLMResult(value=LinkResult(recall_note_zh="和两条都有关", links=[
            {"candidate": n, "relation": "updates", "strength": 0.8, "rationale_zh": "重读后的判断"} for n in (1, 2)]),
            model="m", tokens=1)
    monkeypatch.setattr(stages.llm, "run", judge)
    monkeypatch.setattr(stages, "_flag_superseded", lambda item, links, *a: flagged.extend(l["dst_item_id"] for l in links))
    for _ in range(2):  # reading it once more changes nothing
        assert stages.link({"item_id": item, "lane": "backlog"}) is None
        links = {(l["src_item_id"], l["dst_item_id"]): l["rationale_zh"] for l in brain.links_for(item)}
        # Its own link is replaced; the newer item's link stays and gets no twin the other way round.
        assert links == {(item, old): "重读后的判断", (new, item): "新的指向它"}
    assert all(f"RAG 检索增强生成 {i}" in offered[0] for i in (old, new))  # the model still sees both
    assert brain.get_insight(item)["recall_note_zh"] == "和两条都有关" and set(flagged) == {old, new}


def test_newer_update_flags_older_time_sensitive_item(env, monkeypatch):
    from datetime import datetime, timedelta, timezone

    uid, _ = env
    old, _ = brain.upsert_item(platform="web", external_id="old", collected_at=datetime.now(timezone.utc) - timedelta(days=90))
    new, _ = brain.upsert_item(platform="web", external_id="new")
    for row, text, timeliness in ((old, "GPT 价格 每 百万 token 10 美元", "time_sensitive"),
                                  (new, "GPT 价格 每 百万 token 2 美元", "time_sensitive")):
        brain.update_item(row["id"], title=text, stage="done")
        brain.save_insight(row["id"], {"summary_zh": text, "points": [text], "timeliness": timeliness},
                           model="m", prompt_version="v")
        brain.set_item_vector(row["id"], stages._embed(text))

    def judge(task, system, user, model, *, lane="realtime", timeout=None):
        return llm.LLMResult(value=LinkResult(links=[{"candidate": 1, "relation": "updates", "strength": 0.9,
                                                      "rationale_zh": "价格从 10 美元降到 2 美元"}],
                                              recall_note_zh="这条讲 GPT 价格。你之前收过 1 条相关内容。"),
                             model="m", tokens=1)
    monkeypatch.setattr(stages.llm, "run", judge)
    stages.link({"item_id": new["id"], "lane": "realtime"})
    flagged = brain.get_item(old["id"])
    assert (flagged["outdated_status"], flagged["superseded_by"]) == ("suspect", new["id"])
    assert "10 美元降到 2 美元" in flagged["outdated_reason"]
    assert brain.get_insight(new["id"])["recall_note_zh"].startswith("这条讲 GPT 价格")
    stages.link({"item_id": old["id"], "lane": "realtime"})  # the older one never flags the newer one
    assert brain.get_item(new["id"])["outdated_status"] == ""


def test_bilibili_video_with_ai_subtitles_is_not_transcribed(env, monkeypatch):
    uid, _ = env
    srt = "\n\n".join(f"{n}\n00:00:{n:02d},000 --> 00:00:{n + 1:02d},000\n第 {n} 句讲 RAG 检索增强生成" for n in range(1, 9))
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {
        "title": "RAG 入门", "duration": 10, "formats": [{"format_id": "a", "acodec": "mp4a"}],
        "subtitles": {"danmaku": [{"ext": "xml", "url": "d"}], "ai-zh": [{"ext": "srt", "data": srt}]}})
    monkeypatch.setattr(stages, "_page_audio", lambda item: pytest.fail("transcribed"))
    item, _ = brain.upsert_item(platform="bilibili", external_id=uuid.uuid4().hex,
                                canonical_url="https://www.bilibili.com/video/BV1")
    brain.enqueue_job("fetch", item_id=item["id"])
    Worker(uid).drain()
    item, content = brain.get_item(item["id"]), brain.get_content(item["id"])
    assert (item["stage"], item["lang"]) == ("done", "zh")
    assert content["transcript_source"] == "platform_auto_subtitle" and len(content["transcript"]) == 8


def test_no_subtitle_goes_through_local_transcription(env, monkeypatch, tmp_path):
    uid, _ = env
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    src, wav = tmp_path / "a.m4a", tmp_path / "a.wav"

    def download(url, cookies=None):
        src.write_bytes(b"m4a")
        return src

    def convert(p):
        p.unlink(missing_ok=True)
        wav.write_bytes(b"RIFF")
        return wav
    monkeypatch.setattr(media, "download_audio_file", download)
    monkeypatch.setattr(media, "to_wav", convert)
    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    monkeypatch.setattr(media, "transcribe_wav", lambda path: ([{"start": 0, "end": 3, "text": "长期主义 复利 时间 " * 5}], "zh"))
    item_id = share("https://youtu.be/c", "播客")
    Worker(uid).drain()
    assert brain.get_item(item_id)["stage"] == "done", brain.get_item(item_id)["error"]
    assert brain.get_content(item_id)["transcript_source"] == "asr"
    assert not wav.exists()  # temporary audio is deleted


def _stt_on(monkeypatch, *, base="https://relay.example.test/v1", key="stt-key"):
    monkeypatch.setenv("RECALL_STT_BASE_URL", base)
    monkeypatch.setenv("RECALL_STT_API_KEY", key)


def _fake_audio(monkeypatch, tmp_path, name="a.m4a"):
    src = tmp_path / name

    def download(url, cookies=None):
        src.write_bytes(b"m4a")
        return src
    monkeypatch.setattr(media, "download_audio_file", download)
    return src


def test_cloud_stt_transcribes_without_whisper(env, monkeypatch, tmp_path):
    """Without whisper on this Mac, the cloud does it."""
    from app.gateway import providers

    uid, _ = env
    _stt_on(monkeypatch)
    captured = []

    def handle(request):
        captured.append(request)
        return httpx.Response(200, json={"language": "zh", "segments": [
            {"start": 0.0, "end": 2.5, "text": " 大家好欢迎收听今天的播客节目 "},
            {"start": 2.5, "end": 5.0, "text": "我们今天聊一聊长期主义和复利"}]})
    providers.set_transport_factory(lambda: httpx.MockTransport(handle))
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    src = _fake_audio(monkeypatch, tmp_path)
    item_id = share("https://youtu.be/stt-ok", "播客")
    try:
        Worker(uid).drain()
    finally:
        providers.set_transport_factory(None)
    assert brain.get_item(item_id)["stage"] == "done", brain.get_item(item_id)["error"]
    content = brain.get_content(item_id)
    assert content["transcript_source"] == "asr"
    assert [s["text"] for s in content["transcript"]] == ["大家好欢迎收听今天的播客节目", "我们今天聊一聊长期主义和复利"]
    assert not src.exists()  # temporary audio is deleted
    body = captured[0].content.decode("utf-8", "replace")
    assert str(captured[0].url).endswith("/audio/transcriptions")
    assert captured[0].headers["authorization"] == "Bearer stt-key"
    assert "whisper-1" in body and "verbose_json" in body


@pytest.fixture
def whisper_and_cloud(env, monkeypatch, tmp_path):
    """Whisper installed and cloud STT configured: (item id, wav, what whisper does, the cloud's requests)."""
    from app.gateway import providers

    _stt_on(monkeypatch)
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"language": "zh", "segments": [
            {"start": 0, "end": 3, "text": "这是云端兜底转写出来的一段足够长的字幕内容"}]})
    providers.set_transport_factory(lambda: httpx.MockTransport(handle))
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    _fake_audio(monkeypatch, tmp_path)
    wav = tmp_path / "a.wav"

    def convert(p):
        p.unlink()  # like the real one
        wav.write_bytes(b"RIFF")
        return wav
    monkeypatch.setattr(media, "to_wav", convert)
    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    yield share("https://youtu.be/both", "播客"), wav, lambda run: monkeypatch.setattr(media, "transcribe_wav", run), requests
    providers.set_transport_factory(None)


def test_local_whisper_goes_first_and_nothing_is_paid(env, whisper_and_cloud):
    item_id, wav, whisper, requests = whisper_and_cloud
    whisper(lambda path: ([{"start": 0, "end": 3, "text": "这是本地转写直接写出来的一段足够长的字幕内容"}], "zh"))
    Worker(env[0]).drain()
    assert brain.get_item(item_id)["stage"] == "done", brain.get_item(item_id)["error"]
    content = brain.get_content(item_id)
    assert content["transcript"][0]["text"].startswith("这是本地转写") and content["transcript_source"] == "asr"
    assert not requests and not wav.exists()


def test_the_cloud_catches_a_failed_local_transcription(env, whisper_and_cloud):
    item_id, wav, whisper, requests = whisper_and_cloud

    def crash(path):
        raise media.MediaError("转写失败：CalledProcessError")
    whisper(crash)
    Worker(env[0]).drain()
    assert brain.get_item(item_id)["stage"] == "done", brain.get_item(item_id)["error"]
    assert brain.get_content(item_id)["transcript"][0]["text"].startswith("这是云端兜底")
    assert len(requests) == 1 and not wav.exists()


def test_a_failed_batch_transcription_is_not_sent_to_the_cloud(env, whisper_and_cloud):
    item_id, wav, whisper, requests = whisper_and_cloud

    def crash(path):
        raise media.MediaError("转写失败：CalledProcessError")
    whisper(crash)
    with pytest.raises(media.MediaError, match="转写失败"):
        stages.transcribe({"item_id": item_id, "lane": "backlog"})
    assert not requests and not wav.exists()


def test_nothing_heard_locally_is_not_sent_to_the_cloud(env, whisper_and_cloud):
    item_id, wav, whisper, requests = whisper_and_cloud
    whisper(lambda path: ([], "zh"))
    with pytest.raises(jobs.Permanent, match="没有人声"):
        stages.transcribe({"item_id": item_id, "lane": "realtime"})
    assert not requests and not wav.exists()


@pytest.mark.parametrize("lane", ["realtime", "backlog"])
def test_a_video_in_which_nobody_speaks_is_read_from_its_text(env, whisper_and_cloud, lane):
    """Music or a workout: whisper repeats itself both times. Nine tries more never helped, and the
    cloud would only be paid for the same."""
    item_id, wav, whisper, requests = whisper_and_cloud

    def nobody(path):
        raise media.MediaError("这段视频里听不出有人说话", no_audio=True)
    whisper(nobody)
    text = "产品经理在互联网大厂的一天：早上开会，下午写文档，晚上回家做饭 #vlog https://t.co/abc"
    brain.save_content(item_id, raw_meta={"description": text})
    job = {"item_id": item_id, "lane": lane}
    assert stages.transcribe(job) == "understand"
    content = brain.get_content(item_id)
    assert (content["body_text"], content["transcript"], content["transcript_source"]) == (text, [], "none")
    for nothing in ("https://www.youtube.com/watch?v=yZ3IMT4iapg", "#vlog10亿流量扶持计划 #产品经理 #互联网大厂  #字节跳动 #宝宝辅食"):
        brain.save_content(item_id, raw_meta={"description": nothing})
        with pytest.raises(jobs.Permanent, match="听不出有人说话，文字也太短"):  # the summary would say just that
            stages.transcribe(job)
    assert not requests


def test_cloud_stt_down_but_no_whisper_retries_normally(env, monkeypatch, tmp_path):
    """Transient cloud failure without whisper: normal backoff retry, not a 30-minute
    "missing tool" park and not the two-options config lecture (Gemini review 2026-12-24)."""
    from app.gateway import providers

    uid, _ = env
    _stt_on(monkeypatch)
    providers.set_transport_factory(lambda: httpx.MockTransport(lambda r: httpx.Response(503, text="down")))
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    _fake_audio(monkeypatch, tmp_path)
    monkeypatch.setattr(media, "to_wav", lambda p: p)
    item_id = share("https://youtu.be/stt-both", "播客")
    try:
        with pytest.raises(media.MediaError) as exc:
            stages.transcribe({"item_id": item_id, "lane": "realtime"})
    finally:
        providers.set_transport_factory(None)
    assert not exc.value.missing_tool and not exc.value.permanent  # an ordinary retryable error
    assert "云端转写暂时失败" in str(exc.value) and "稍后自动重试" in str(exc.value)
    assert "二选一" not in str(exc.value)


def test_empty_cloud_result_without_whisper_is_permanent(env, monkeypatch, tmp_path):
    """The cloud already judged the audio speechless; no local second opinion is possible."""
    from app.gateway import providers

    uid, _ = env
    _stt_on(monkeypatch)
    providers.set_transport_factory(lambda: httpx.MockTransport(
        lambda r: httpx.Response(200, json={"language": "zh", "segments": [], "text": ""})))
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    _fake_audio(monkeypatch, tmp_path)
    monkeypatch.setattr(media, "to_wav", lambda p: p)
    item_id = share("https://youtu.be/stt-empty", "播客")
    try:
        with pytest.raises(jobs.Permanent):
            stages.transcribe({"item_id": item_id, "lane": "realtime"})
    finally:
        providers.set_transport_factory(None)


def test_no_stt_and_no_whisper_names_the_two_ways_out(env, monkeypatch, tmp_path):
    uid, _ = env
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    _fake_audio(monkeypatch, tmp_path)
    monkeypatch.setattr(media, "to_wav", lambda p: p)
    item_id = share("https://youtu.be/stt-none", "播客")
    Worker(uid).drain()
    item = brain.get_item(item_id)
    assert item["stage"] == "queued"
    assert "云端转写没有配置" in item["error"] and "RECALL_STT_BASE_URL" in item["error"]
    assert "scripts/recall_setup.sh --with-local-whisper" in item["error"] and "二选一" in item["error"]


def test_stt_chunks_big_files_and_offsets_their_segments(monkeypatch, tmp_path):
    """Over the upload limit: ffmpeg cuts the audio, each piece's times are shifted back."""
    from app.brain.pipeline import stt

    _stt_on(monkeypatch)
    monkeypatch.setenv("RECALL_STT_CHUNK_SECONDS", "600")
    big = tmp_path / "big.m4a"
    big.write_bytes(b"x" * (int(stt.DEFAULT_MAX_UPLOAD_MB) * 1024 * 1024 + 1))
    monkeypatch.setattr(stt, "_duration", lambda p: 1300.0)  # 25 min -> chunks at 0, 600, 1200

    def fake_ffmpeg(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"RIFF")
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(stt.subprocess, "run", fake_ffmpeg)
    posted = []

    def fake_post(path, *, retried=False):
        posted.append(path.name)
        return {"language": "zh", "segments": [{"start": 0.5, "end": 1.5, "text": f"第{len(posted)}块"}]}
    monkeypatch.setattr(stt, "_post", fake_post)
    segments, lang = stt.transcribe_file(big)
    assert lang == "zh" and len(posted) == 3
    assert [(s["start"], s["text"]) for s in segments] == [(0.5, "第1块"), (600.5, "第2块"), (1200.5, "第3块")]
    assert not any(Path(config.tmp_dir()).glob("stt_*"))  # chunk files cleaned up


def _long_audio(monkeypatch, tmp_path, duration, piece_seconds=lambda start: 300.0):
    """A small file that lasts `duration` seconds, with ffmpeg stubbed out.

    Returns (module, file, ffmpeg commands, waits between retries)."""
    from app.brain.pipeline import stt

    _stt_on(monkeypatch)
    monkeypatch.delenv("RECALL_STT_CHUNK_SECONDS", raising=False)
    src = tmp_path / "long.m4a"
    src.write_bytes(b"m4a")
    commands, waits, lengths = [], [], {src: duration}

    def fake_ffmpeg(cmd, **kw):
        commands.append(cmd)
        out = Path(cmd[-1])
        out.write_bytes(b"audio")
        if "-ss" in cmd:
            lengths[out] = piece_seconds(int(cmd[cmd.index("-ss") + 1]))
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(stt.subprocess, "run", fake_ffmpeg)
    monkeypatch.setattr(stt, "_duration", lambda p: lengths.get(p))
    monkeypatch.setattr(stt.time, "sleep", waits.append)
    return stt, src, commands, waits


@pytest.fixture
def stt_answers():
    """Serve /audio/transcriptions from answer(file name, how often it was sent); returns the names sent."""
    from app.gateway import providers

    def serve(answer):
        sent = []

        def handle(request):
            name = re.search(rb'filename="([^"]+)"', request.content).group(1).decode()
            sent.append(name)
            return answer(name, sent.count(name))
        providers.set_transport_factory(lambda: httpx.MockTransport(handle))
        return sent
    yield serve
    providers.set_transport_factory(None)


def _heard(name):
    return httpx.Response(200, json={"language": "zh", "segments": [{"start": 1.0, "end": 2.0, "text": name[-5:]}]})


def _piece_numbers(names):
    return [int(re.search(r"_(\d+)\.m4a$", n).group(1)) for n in names]


def test_stt_cuts_long_audio_even_when_the_file_is_small(monkeypatch, tmp_path, stt_answers):
    """30 minutes of m4a is under 15 MB, but one upload takes longer than a relay waits (2026-12-27)."""
    stt, src, commands, _ = _long_audio(monkeypatch, tmp_path, 1777.0)
    sent = stt_answers(lambda name, nth: _heard(name))
    segments, lang = stt.transcribe_file(src)
    assert lang == "zh" and _piece_numbers(sent) == [0, 1, 2, 3, 4, 5]
    assert [(s["start"], s["end"]) for s in segments] == [(i * 300 + 1.0, i * 300 + 2.0) for i in range(6)]
    assert [c[c.index("-ss") + 1] for c in commands] == ["0", "300", "600", "900", "1200", "1500"]
    assert all(c[c.index("-t") + 1] == "300" for c in commands[:-1])
    assert "-t" not in commands[-1]  # the last piece runs to the end, whatever the header said
    assert src.exists() and not any(Path(config.tmp_dir()).glob("stt_*"))


@pytest.mark.parametrize("duration, setting, pieces", [
    (300.0, None, 0), (310.0, None, 0),  # one upload, the original file
    (320.0, None, 2), (905.0, None, 3), (920.0, None, 4),  # a short rest stays with the piece before it
    (900.0, "240", 4), (900.0, "abc", 3), (900.0, "0", 3),  # an unusable setting means the default
    (None, None, 0),  # unknown duration: the one upload, as before
])
def test_stt_piece_count_follows_the_duration(monkeypatch, tmp_path, stt_answers, duration, setting, pieces):
    stt, src, commands, _ = _long_audio(monkeypatch, tmp_path, duration)
    if setting is not None:
        monkeypatch.setenv("RECALL_STT_CHUNK_SECONDS", setting)
    sent = stt_answers(lambda name, nth: _heard(name))
    stt.transcribe_file(src)
    assert len(commands) == pieces
    assert _piece_numbers(sent) == list(range(pieces)) if pieces else sent == ["long.m4a"]


def test_stt_resends_only_the_piece_that_failed(monkeypatch, tmp_path, stt_answers):
    stt, src, _, waits = _long_audio(monkeypatch, tmp_path, 900.0)

    def answer(name, nth):
        if name.endswith("_1.m4a") and nth == 1:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        if name.endswith("_1.m4a") and nth == 2:
            return httpx.Response(503, text="busy")
        return _heard(name)
    sent = stt_answers(answer)
    segments, _ = stt.transcribe_file(src)
    assert _piece_numbers(sent) == [0, 1, 1, 1, 2]
    assert [s["start"] for s in segments] == [1.0, 301.0, 601.0]
    assert waits == list(stt.RETRY_WAITS)
    assert not any(Path(config.tmp_dir()).glob("stt_*"))


@pytest.mark.parametrize("status, tries", [(503, 3), (401, 1)])  # a wrong key is not worth a second try
def test_stt_gives_up_on_a_piece_and_cleans_up(monkeypatch, tmp_path, stt_answers, status, tries):
    stt, src, _, _ = _long_audio(monkeypatch, tmp_path, 900.0)
    sent = stt_answers(lambda name, nth: httpx.Response(status, text="no")
                       if name.endswith("_1.m4a") else _heard(name))
    with pytest.raises(media.MediaError) as exc:
        stt.transcribe_file(src)
    assert not exc.value.permanent
    assert _piece_numbers(sent) == [0] + [1] * tries  # nothing after the failed piece is sent
    assert src.exists() and not any(Path(config.tmp_dir()).glob("stt_*"))


def test_stt_leaves_retrying_a_single_upload_to_the_job(monkeypatch, tmp_path, stt_answers):
    stt, src, _, waits = _long_audio(monkeypatch, tmp_path, 60.0)
    sent = stt_answers(lambda name, nth: httpx.Response(503, text="down"))
    with pytest.raises(media.MediaError):
        stt.transcribe_file(src)
    assert sent == ["long.m4a"] and not waits


def test_stt_sends_a_rejected_piece_again_as_wav(monkeypatch, tmp_path, stt_answers):
    stt, src, _, waits = _long_audio(monkeypatch, tmp_path, 600.0)
    sent = stt_answers(lambda name, nth: _heard(name) if name.endswith(".wav")
                       else httpx.Response(400, text="format not supported"))
    segments, _ = stt.transcribe_file(src)
    assert [Path(n).suffix for n in sent] == [".m4a", ".wav", ".m4a", ".wav"] and not waits
    assert [s["start"] for s in segments] == [1.0, 301.0]
    assert not any(Path(config.tmp_dir()).glob("stt_*"))


def test_stt_skips_pieces_after_the_sound_has_ended(monkeypatch, tmp_path, stt_answers):
    """A video whose picture runs on after its sound: ffmpeg writes files with nothing in them."""
    stt, src, commands, _ = _long_audio(monkeypatch, tmp_path, 900.0,
                                        piece_seconds=lambda start: 300.0 if start == 0 else None)
    sent = stt_answers(lambda name, nth: _heard(name))
    segments, _ = stt.transcribe_file(src)
    assert len(commands) == 3 and _piece_numbers(sent) == [0] and len(segments) == 1
    assert not any(Path(config.tmp_dir()).glob("stt_*"))


def test_stt_duration_comes_from_ffmpeg_stderr_without_ffprobe(monkeypatch, tmp_path):
    """Slim installs ship only ffmpeg (imageio-ffmpeg): duration must not need ffprobe."""
    from app.brain.pipeline import stt

    media_file = tmp_path / "clip.m4a"
    media_file.write_bytes(b"x")

    def fake_run(cmd, **kw):
        assert cmd[0].endswith("ffmpeg") and "-i" in cmd  # ffmpeg itself, no ffprobe
        return subprocess.CompletedProcess(cmd, 1, "", "  Duration: 00:21:40.50, start: 0.000000, bitrate: 64 kb/s")
    monkeypatch.setattr(stt.subprocess, "run", fake_run)
    monkeypatch.setattr(stt.config, "bin_path", lambda name: "/usr/local/bin/" + name)
    assert stt._duration(media_file) == 1300.5

    def no_duration(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "no duration here")
    monkeypatch.setattr(stt.subprocess, "run", no_duration)
    assert stt._duration(media_file) is None


def test_stt_accepts_a_text_only_answer_as_one_segment():
    from app.brain.pipeline import stt

    assert stt._segments({"text": "全文一段"}, 0.0) == [{"start": 0.0, "end": 0.0, "text": "全文一段"}]
    assert stt._segments({"segments": [{"start": 1, "end": 2, "text": "  "}]}, 0.0) == []


def test_login_required_fails_with_a_clear_message(env, monkeypatch):
    uid, _ = env

    def needs_login(url, cookies=None):
        raise media.MediaError("需要登录态：请运行 python scripts/recall_login.py 登录该平台", needs_login=True)
    monkeypatch.setattr(media, "probe", needs_login)
    item_id = share("https://www.bilibili.com/video/BV16sagzZECs", "B站")
    Worker(uid).drain()
    item = brain.get_item(item_id)
    assert item["stage"] == "failed" and "recall_login" in item["error"]


def test_unconfigured_embedding_is_permanent(env, monkeypatch):
    from app.gateway.providers import ProviderError
    uid, _ = env
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "t", "description": "文字内容" * 30,
                                                                   "formats": []})

    def no_key(text, task):
        raise ProviderError("no_key", "brain_embed is not configured")
    monkeypatch.setattr(stages.embeddings, "embed_for_task", no_key)
    item_id = share("https://youtu.be/d", "t")
    Worker(uid).drain()
    assert brain.get_item(item_id)["stage"] == "failed" and "向量模型没有配置" in brain.get_item(item_id)["error"]


def test_unreachable_embedding_waits_instead_of_failing(env, monkeypatch):
    """Embedding service not up yet (relay unreachable, Ollama after a restart): the item waits;
    attempts are not spent."""
    from app.gateway.providers import ProviderError
    uid, _ = env
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "t", "description": "文字内容" * 30,
                                                                   "formats": []})

    def down(text, task):
        raise ProviderError("connect", "ConnectError: connection refused")
    monkeypatch.setattr(stages.embeddings, "embed_for_task", down)
    item_id = share("https://youtu.be/e", "t")
    Worker(uid).drain()
    item = brain.get_item(item_id)
    assert item["stage"] == "queued" and "向量服务暂时连不上" in item["error"]
    waiting = [j for j in brain.item_jobs(item_id) if j["status"] == "queued"]
    assert waiting and waiting[0]["attempts"] == 0


def test_prompts_render_with_rule():
    from app.prompts import load_prompt
    from app.tools.prompt_data import UNTRUSTED_DATA_RULE
    text = load_prompt("brain.extract", "v1", untrusted_data_rule=UNTRUSTED_DATA_RULE, existing_topics="（暂无）")
    assert UNTRUSTED_DATA_RULE in text and "（暂无）" in text and "{{" not in text
    assert "{{" not in load_prompt("brain.link", "v1", untrusted_data_rule=UNTRUSTED_DATA_RULE)


def test_audio_detection_handles_generic_podcast_pages():
    assert stages.has_audio({"url": "https://cdn/ep.m4a", "ext": "m4a"})  # generic: acodec unknown
    assert stages.has_audio({"formats": [{"format_id": "1", "acodec": "none"}, {"format_id": "2", "acodec": "mp4a"}]})
    assert not stages.has_audio({"formats": [{"format_id": "1", "acodec": "none"}]})
    assert not stages.has_audio({"title": "text only"})


def test_silent_video_falls_back_to_its_text(env, monkeypatch, tmp_path):
    uid, _ = env
    item, _ = brain.upsert_item(platform="x", external_id="silent", canonical_url="https://x.com/i/status/1", via="sync")
    brain.save_content(item["id"], raw_meta={"description": "一段没有声音的演示视频，配文讲了它是怎么做出来的"})
    monkeypatch.setattr(stages.browser, "cookies_file", lambda platform: __import__("contextlib").nullcontext(None))

    def silent(url, cookies=None):
        raise media.MediaError("这段视频没有声音", no_audio=True)
    monkeypatch.setattr(media, "download_audio_file", silent)
    assert stages.transcribe({"item_id": item["id"], "lane": "realtime"}) == "understand"
    assert brain.get_content(item["id"])["body_text"].startswith("一段没有声音")
    brain.save_content(item["id"], raw_meta={"description": "短"})
    with pytest.raises(jobs.Permanent):
        stages.transcribe({"item_id": item["id"], "lane": "realtime"})


NO_VIDEO = ("ERROR: [twitter] 1906178703404790007: No video could be found in this tweet",
            "ERROR: [twitter] 1905458213908349047: No video formats found!; please report this issue on  https://github.com/")
POST_TEXT = "用 MCP 让 Claude 控制 GPT-4o 生成吉卜力风格的故事板，后面可以试试再让 Gemini 把图片转成文字"


@pytest.mark.parametrize("said", NO_VIDEO)
def test_a_post_id_with_404_in_it_is_not_a_missing_page(said):
    exc = media._classify(RuntimeError(said))
    assert exc.no_video and not exc.permanent
    gone = media._classify(RuntimeError("ERROR: [generic] Unable to download webpage: HTTP Error 404: Not Found"))
    assert gone.permanent and not gone.no_video


def test_only_the_first_video_of_a_page_is_read(monkeypatch):
    """A post on X with a video and a link (2026-12-29): yt-dlp lists the link's preview card as a
    second video without any file, and its error hid the real one."""
    yt_dlp = pytest.importorskip("yt_dlp")  # not installed in CI
    from yt_dlp.extractor.common import InfoExtractor

    class PostIE(InfoExtractor):
        _VALID_URL = r"https://x\.test/(?P<id>\d+)"

        def _real_extract(self, url):
            video = {"id": "1", "title": "演示", "formats": [{"format_id": "a", "url": "https://x.test/a.mp4", "ext": "mp4"}]}
            return self.playlist_result([video, {"id": "2", "title": "链接卡片", "formats": []}], "7")

    class OnlyPost(yt_dlp.YoutubeDL):
        def __init__(self, params):
            super().__init__(params, auto_init=False)
            self.add_info_extractor(PostIE())
    monkeypatch.setattr(yt_dlp, "YoutubeDL", OnlyPost)
    assert media.probe("https://x.test/7")["id"] == "1"


def _post_on_x(uid, text, stage="fetch"):
    item, _ = brain.upsert_item(platform="x", external_id=uuid.uuid4().hex, canonical_url="https://x.com/i/status/1")
    brain.save_content(item["id"], raw_meta={"description": text})
    brain.enqueue_job(stage, item_id=item["id"], lane="backlog", max_attempts=3)
    return item["id"]


@pytest.mark.parametrize("stage, call", [("fetch", "probe"), ("transcribe", "download_audio_file")])
def test_a_post_whose_video_stays_away_is_read_as_text(env, monkeypatch, stage, call):
    """X sometimes names no video for a post that has one: ask again first, then read what is there."""
    uid, _ = env
    monkeypatch.setattr(stages.browser, "cookies_file", lambda platform: __import__("contextlib").nullcontext(None))
    asked = []

    def none(url, cookies=None):
        asked.append(url)
        raise media._classify(RuntimeError(NO_VIDEO[0]))
    monkeypatch.setattr(media, call, none)
    item_id = _post_on_x(uid, POST_TEXT, stage)
    job = {"id": 0, "item_id": item_id, "lane": "backlog", "max_attempts": 3}
    handler = getattr(stages, stage)
    for attempt in (1, 2):
        with pytest.raises(media.MediaError):
            handler({**job, "attempts": attempt})
    assert handler({**job, "attempts": 3}) == "understand" and len(asked) == 3
    assert brain.get_content(item_id)["body_text"] == POST_TEXT
    brain.save_content(item_id, raw_meta={"description": "看"})
    with pytest.raises(jobs.Permanent, match="没有找到视频.*文字也太短"):
        handler({**job, "attempts": 3})


def test_a_post_x_shows_only_to_people_signed_in_is_read_as_text(env, monkeypatch):
    uid, _ = env

    def login(url, cookies=None):
        raise media._classify(RuntimeError("ERROR: [twitter] 1: NSFW tweet requires authentication. Use --cookies"))
    monkeypatch.setattr(media, "probe", login)
    monkeypatch.setattr(stages.browser, "cookies_file", lambda platform: __import__("contextlib").nullcontext(None))
    item_id = _post_on_x(uid, POST_TEXT)
    job = {"id": 0, "item_id": item_id, "lane": "backlog", "attempts": 1, "max_attempts": 3}
    assert stages.fetch(job) == "understand" and brain.get_content(item_id)["body_text"] == POST_TEXT


def test_the_summary_of_a_preview_says_how_much_was_read(env, monkeypatch, tmp_path):
    from app.brain.collectors import page_media

    _, calls = env
    gives = [275.0]
    monkeypatch.setattr(page_media, "bilibili_audio", lambda url: (tmp_path / "p.mp4", gives[0]))
    monkeypatch.setattr(media, "to_wav", lambda src: tmp_path / "a.wav")
    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    monkeypatch.setattr(media, "transcribe_wav", lambda path: ([{"start": 0, "end": 9, "text": "今天把 RAG 的检索和生成讲清楚，先从检索说起"}], "zh"))
    item, _ = brain.upsert_item(platform="bilibili", external_id="BV9", canonical_url="https://www.bilibili.com/video/BV9")
    brain.update_item(item["id"], duration_s=3079.0)
    job = {"id": None, "item_id": item["id"], "lane": "realtime"}

    def read():
        assert stages.transcribe(job) == "understand" and stages.understand(job) == "embed"
        return brain.get_insight(item["id"])["summary_zh"], calls[-1]["user"]
    summary, asked = read()
    assert summary == "（只读到试看的前 5 分钟，全长 51 分钟）讲 RAG 检索增强生成" and "读到的部分：只有试看的前 5 分钟" in asked
    assert brain.get_item(item["id"])["duration_s"] == 3079.0
    gives[0] = None  # the owner became a member and had it read again
    summary, asked = read()
    assert summary == "讲 RAG 检索增强生成" and "读到的部分" not in asked


def test_an_encrypted_douyin_video_is_read_from_its_description(env, monkeypatch):
    monkeypatch.setattr(ego, "enabled_for", lambda platform: platform == "douyin")
    answer = {"found": True, "saved": None, "encrypted": True, "desc": "一次讲透培训机构的商业模式，以及这个时代的核心机会 RAG", "duration": 3079000}
    monkeypatch.setattr(ego, "douyin_audio", lambda video_id, dest: answer)
    item, _ = brain.upsert_item(platform="douyin", external_id="7009", canonical_url="https://www.douyin.com/video/7009")
    job = {"id": None, "item_id": item["id"], "lane": "realtime"}
    assert stages.transcribe(job) == "understand" and stages.understand(job) == "embed"
    assert brain.get_content(item["id"])["body_text"] == answer["desc"]
    assert brain.get_insight(item["id"])["summary_zh"].startswith("（只读到简介，视频是加密的付费内容）")


def test_a_broken_connection_never_replaces_the_video_by_its_text(env, monkeypatch):
    uid, _ = env

    def down(url, cookies=None):
        raise media._classify(RuntimeError("ERROR: [twitter] 1: Unable to download JSON metadata: timed out"))
    monkeypatch.setattr(media, "probe", down)
    monkeypatch.setattr(stages.browser, "cookies_file", lambda platform: __import__("contextlib").nullcontext(None))
    item_id = _post_on_x(uid, POST_TEXT)
    with pytest.raises(media.MediaError):
        stages.fetch({"id": 0, "item_id": item_id, "lane": "backlog", "attempts": 3, "max_attempts": 3})
    assert not brain.get_content(item_id)["body_text"]


def _heard_only(platform, text, description, *, lang="en"):
    """An item whose local transcript is `text`, waiting to be understood."""
    item, _ = brain.upsert_item(platform=platform, external_id=uuid.uuid4().hex, canonical_url="https://example.test/v")
    brain.update_item(item["id"], title="演示", lang=lang)
    brain.save_content(item["id"], transcript=[{"start": 0.0, "end": 15.0, "text": text}],
                       transcript_source=correct.LOCAL, raw_meta={"description": description})
    brain.enqueue_job("understand", item_id=item["id"], lane="backlog")
    return item["id"]


@pytest.mark.parametrize("platform, heard, lang", [("x", "Thank you.", "en"), ("douyin", "*music*", "zh")])
def test_a_video_without_speech_is_read_from_its_post_text(env, platform, heard, lang):
    uid, calls = env
    description = "这段演示讲 RAG 怎么先检索资料再生成回答，配文写了完整的步骤和用到的工具"
    item_id = _heard_only(platform, heard, description, lang=lang)
    Worker(uid).drain()

    assert (brain.get_item(item_id)["stage"], brain.get_item(item_id)["error"]) == ("done", "")
    extract = next(c for c in calls if c["task"] == "brain_extract")
    assert f"内容：\n{description}" in extract["user"] and heard not in extract["user"]
    # Search and answers quote the post text, and no time in the video is claimed for it.
    assert [(c["text"], c["t_start"], c["t_end"]) for c in brain.item_chunks(item_id)] == [(description, None, None)]
    content = brain.get_content(item_id)
    assert (content["body_text"], content["transcript"], content["transcript_source"]) == (description, [], "none")


def test_a_video_without_speech_or_text_still_fails(env):
    uid, calls = env
    item_id = _heard_only("x", "Thank you.", "看这个")
    Worker(uid).drain()
    item = brain.get_item(item_id)
    assert (item["stage"], item["error"]) == ("failed", "understand：没有可理解的内容")
    assert not calls and brain.get_content(item_id)["transcript"][0]["text"] == "Thank you."


def test_a_real_transcript_is_still_preferred_to_the_description(env):
    uid, calls = env
    speech = "Today we look at how RAG retrieves documents first."
    item_id = _heard_only("x", speech, "一段足够长的配文，但视频里有人说话，所以应该以转写为准")
    Worker(uid).drain()
    assert f"内容：\n{speech}" in next(c for c in calls if c["task"] == "brain_extract")["user"]
    assert [(c["text"], c["t_start"], c["t_end"]) for c in brain.item_chunks(item_id)] == [(speech, 0.0, 15.0)]
    content = brain.get_content(item_id)
    assert content["transcript"][0]["text"] == speech and content["body_text"] == ""


POST = "一段足够长的配文，写明了这个演示做了什么、用了哪些工具"


def _understood_text(env, heard, description):
    """What the model reads for a transcript with these lines, and the item's content afterwards."""
    uid, calls = env
    item_id = _heard_only("x", "", description)
    brain.save_content(item_id, transcript=[{"start": i, "end": i + 1, "text": t} for i, t in enumerate(heard)])
    Worker(uid).drain()
    assert brain.get_item(item_id)["stage"] == "done"
    user = next(c for c in calls if c["task"] == "brain_extract")["user"]
    return user.split("内容：\n", 1)[1].removesuffix("\n</source>"), brain.get_content(item_id)


@pytest.mark.parametrize("heard", [
    ["Thank you."] * 4,
    ["We'll be right back."],  # exactly 20 characters
    ["*music* *music* *music*", "Thank you so much for watching!", "I'll see you next time."],
    ["[Music]", "so", "[Applause]", "[Music]", "so"],
    ["What's up?"] * 3,
    ["请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"],
    ["Oh, oh, oh, oh, oh, oh, oh, oh."],
    ["This video is a production of the U.S. Department of Education, and everyone is now on your own.",
     "This video is by the U.S. Department of Education and Education.", "We'll be right back."],
])
def test_repeated_and_stock_sentences_are_not_speech(env, heard):
    text, content = _understood_text(env, heard, POST)
    assert text == POST and content["transcript"] == [] and content["body_text"] == POST


@pytest.mark.parametrize("heard", [
    ["This is wild. I made it."],  # short, but somebody says it
    ["Thank you.", "Here is how the camera follows a face.", "Thank you."],
    ["Get out the way, get out the way now"] * 6,  # a chorus: its words count once, and are enough
    ["这五十个工具都是安装量高、实际用下来不错的", "你们按需取用"],
    ["Thank you for watching the launch of our new camera."],  # more than the stock sentence
])
def test_short_or_repeated_real_speech_is_kept(env, heard):
    text, content = _understood_text(env, heard, POST)
    assert POST not in text and all(line in text for line in heard)
    assert [s["text"] for s in content["transcript"]] == heard and content["body_text"] == ""


def test_repeated_sentences_without_a_post_text_are_read_as_before(env):
    text, content = _understood_text(env, ["Thank you."] * 4, "看这个")
    assert text == "Thank you. Thank you. Thank you. Thank you." and len(content["transcript"]) == 4


def test_ffmpeg_reports_a_missing_sound_track(monkeypatch, tmp_path):
    import subprocess

    src = tmp_path / "v.mp4"
    src.write_bytes(b"x")

    def fail(*a, **k):
        raise subprocess.CalledProcessError(234, "ffmpeg", stderr=b"Output file does not contain any stream")
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(media.MediaError) as exc:
        media.to_wav(src)
    assert exc.value.no_audio and not src.exists()


def test_youtube_is_understood_from_the_captions_its_player_loads(env, monkeypatch):
    from app.brain.collectors import ego

    uid, _ = env
    json3 = json.dumps({"events": [{"tStartMs": 3500, "dDurationMs": 2000, "segs": [{"utf8": "今天讲大模型的训练流程，" * 3}]},
                                   {"tStartMs": 6000, "dDurationMs": 2000, "segs": [{"utf8": "先预训练再微调，最后做对齐。" * 2}]}]})
    pages = {"cap": {"status": "OK", "title": "大模型训练", "author": "频道", "seconds": 600, "description": "简介",
                     "published": "2026-11-22", "thumb": "https://i.ytimg.com/a.jpg", "tracks": 2,
                     "chosen": {"lang": "zh-Hans", "kind": "manual"}, "body": json3},
             "desc": {"status": "OK", "title": "没有字幕", "seconds": 60, "description": "这是一段足够长的视频简介，" * 5,
                      "tracks": 0, "chosen": None, "body": ""},
             "none": {"status": "OK", "title": "x", "description": "短", "tracks": 0, "chosen": None, "body": ""},
             "gone": {"status": "ERROR", "reason": "视频已删除"}}
    monkeypatch.setattr(ego, "enabled_for", lambda platform: platform == "youtube")
    monkeypatch.setattr(ego, "youtube_captions", lambda vid: pages[vid])
    ids = {}
    for vid in pages:
        item, _ = brain.upsert_item(platform="youtube", external_id=vid, canonical_url=f"https://www.youtube.com/watch?v={vid}")
        ids[vid] = item["id"]
    assert stages.fetch({"item_id": ids["cap"], "lane": "realtime"}) == "understand"
    content = brain.get_content(ids["cap"])
    assert content["transcript_source"] == "platform_subtitle" and content["transcript"][0]["start"] == 3.5
    item = brain.get_item(ids["cap"])
    assert (item["title"], item["author"], item["duration_s"], item["lang"]) == ("大模型训练", "频道", 600.0, "zh")
    assert item["published_at"].year == 2026 and content["raw_meta"]["caption_track"]["lang"] == "zh-Hans"
    assert stages.fetch({"item_id": ids["desc"], "lane": "realtime"}) == "understand"
    assert brain.get_content(ids["desc"])["body_text"].startswith("这是一段")
    for vid in ("none", "gone"):
        with pytest.raises(jobs.Permanent):
            stages.fetch({"item_id": ids[vid], "lane": "realtime"})


def test_douyin_audio_comes_through_the_video_page(env, monkeypatch, tmp_path):
    from app.brain.collectors import ego

    uid, _ = env
    monkeypatch.setattr(ego, "enabled_for", lambda platform: platform == "douyin")
    item, _ = brain.upsert_item(platform="douyin", external_id="7001", canonical_url="https://www.douyin.com/video/7001")
    brain.save_content(item["id"], raw_meta={"description": "这条抖音讲的是如何用 AI 做视频剪辑的一些经验"})
    assert stages.fetch({"item_id": item["id"], "lane": "realtime"}) == "transcribe"

    def fake_audio(video_id, dest):
        open(dest, "wb").write(b"mp4")
        return {"found": True, "saved": "audio", "desc": "AI 剪辑经验", "duration": 61000}
    monkeypatch.setattr(ego, "douyin_audio", fake_audio)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"wav")
    monkeypatch.setattr(media, "to_wav", lambda src: wav)
    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    monkeypatch.setattr(media, "transcribe_wav", lambda path: ([{"start": 0, "end": 3, "text": "大家好今天讲剪辑"}], "zh"))
    assert stages.transcribe({"item_id": item["id"], "lane": "realtime"}) == "understand"
    assert brain.get_content(item["id"])["transcript_source"] == "asr_local"
    assert (brain.get_item(item["id"])["title"], brain.get_item(item["id"])["duration_s"]) == ("AI 剪辑经验", 61.0)

    monkeypatch.setattr(ego, "douyin_audio", lambda video_id, dest: {"found": True, "saved": None, "desc": ""})
    assert stages.transcribe({"item_id": item["id"], "lane": "realtime"}) == "understand"  # no audio: the text


@pytest.mark.parametrize("lane", ["backlog", "realtime"])
def test_a_douyin_video_not_given_is_tried_again_before_it_counts_as_gone(env, monkeypatch, lane):
    uid, _ = env
    monkeypatch.setattr(ego, "enabled_for", lambda platform: platform == "douyin")
    monkeypatch.setattr(ego, "douyin_audio", lambda video_id, dest: {"found": False})
    item, _ = brain.upsert_item(platform="douyin", external_id="7002", canonical_url="https://www.douyin.com/video/7002")
    job_id = brain.enqueue_job("transcribe", item_id=item["id"], lane=lane, payload={"auto_retry": 1})["id"]

    def attempt():
        """Run the job as if its waiting time were over; the outcome, the item and the job after it."""
        with db.SessionLocal() as session:
            session.get(brain.BrainJob, job_id).run_after = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()
        outcome = jobs.run_job(brain.claim_jobs(["transcribe"])[0])
        return outcome, brain.get_item(item["id"]), brain.item_jobs(item["id"])[0]

    for missing in (1, 2):
        outcome, waiting, job = attempt()
        assert outcome == "deferred" and (waiting["stage"], job["status"], job["attempts"]) == ("queued", "queued", 0)
        assert "半小时后自动再试" in waiting["error"] and job["payload"] == {"auto_retry": 1, "douyin_missing": missing}
        wait = job["run_after"].replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
        assert timedelta(minutes=29) < wait <= timedelta(minutes=30)
    outcome, gone, job = attempt()
    assert (outcome, gone["stage"], job["status"]) == ("failed", "failed", "failed") and "可能已删除或设为私密" in gone["error"]


@pytest.fixture
def douyin_jobs(env, monkeypatch):
    """add() queues a Douyin transcription; run() makes everything waiting due and runs the next one."""
    monkeypatch.setattr(ego, "enabled_for", lambda platform: platform == "douyin")

    def add(video_id):
        item, _ = brain.upsert_item(platform="douyin", external_id=video_id,
                                    canonical_url=f"https://www.douyin.com/video/{video_id}")
        brain.enqueue_job("transcribe", item_id=item["id"], lane="backlog")
        return item["id"]

    def run():
        with db.SessionLocal() as session:
            for row in session.query(brain.BrainJob).filter_by(status="queued"):
                row.run_after = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()
        job = brain.claim_jobs(["transcribe"])[0]
        return job["item_id"], jobs.run_job(job), brain.item_jobs(job["item_id"])[0]

    return add, run


@pytest.mark.parametrize("stopped", ["by itself", "from outside"])
def test_an_unfinished_douyin_video_lets_the_others_go_first(douyin_jobs, monkeypatch, stopped):
    add, run = douyin_jobs
    big, small = add("8001"), add("8002")

    def audio(video_id, dest):
        if video_id == "8002":
            return {"found": True, "saved": None, "desc": "一条二十个字以上的说明，用来代替没有声音的视频内容"}
        if stopped == "from outside":
            raise ego.EgoError("ego lite 没有及时响应", unavailable=True, timed_out=True)
        return {"found": True, "saved": None, "unfinished": True, "have": 60_000_000, "size": 100_000_000, "desc": ""}
    monkeypatch.setattr(ego, "douyin_audio", audio)

    item_id, outcome, job = run()
    assert (item_id, outcome) == (big, "deferred") and (job["attempts"], job["priority"]) == (0, -1)
    if stopped == "by itself":
        assert "已下 60 MB，共 100 MB" in brain.get_item(big)["error"]
    assert run()[:2] == (small, "done")  # both are due, and the large one has the lower id
    assert run()[0] == big
    third = add("8003")
    assert run()[0] == third


def test_a_douyin_download_that_gets_nowhere_stops_with_the_reason(douyin_jobs, monkeypatch, tmp_path):
    from app.brain import config

    add, run = douyin_jobs
    item_id = add("8001")
    part = config.tmp_dir() / "douyin_8001.100-x.part0"
    part.write_bytes(b"x")
    # Steady progress never counts against it; then 3 visits in a row add nearly nothing (the second starts over).
    visits = iter([20, 40, 41, 60, 80, 81, 5, 82])
    monkeypatch.setattr(ego, "douyin_audio", lambda video_id, dest: {
        "found": True, "saved": None, "unfinished": True, "have": next(visits) * 10**6, "size": 10**8, "desc": ""})
    for _ in range(7):
        assert run()[1] == "deferred" and part.exists()
    _, outcome, job = run()
    item = brain.get_item(item_id)
    assert (outcome, job["status"], item["stage"]) == ("failed", "failed", "failed")
    assert "连续 3 次几乎没有进展（已下 82 MB，共 100 MB）" in item["error"] and not part.exists()
    assert job["last_error"].startswith("Permanent:")  # not picked up again by the daily retry


def test_after_a_long_download_the_next_stage_does_not_wait_behind_the_others(douyin_jobs, monkeypatch):
    add, run = douyin_jobs
    item_id = add("8001")
    answers = iter([{"unfinished": True, "have": 9, "size": 10}, {"desc": "一条二十个字以上的说明，用来代替没有声音的视频内容"}])
    monkeypatch.setattr(ego, "douyin_audio", lambda video_id, dest: {"found": True, "saved": None, **next(answers)})
    assert [run()[1], run()[1]] == ["deferred", "done"]
    assert [(j["kind"], j["priority"]) for j in brain.item_jobs(item_id)] == [("transcribe", -1), ("understand", 0)]


def test_an_understand_retry_reuses_the_model_answer(env, monkeypatch):
    """Topics fail to match after the model answered (Ollama down): the retry must not pay again."""
    uid, calls = env
    item, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
    brain.update_item(item["id"], title="RAG 入门")
    brain.save_content(item["id"], body_text="RAG 检索 增强 生成 先 检索 再 生成 " * 5)
    brain.enqueue_job("understand", item_id=item["id"])
    real = stages.knowledge.organise
    broken = {"left": 1}

    def organise_once_broken(*a, **k):
        if broken["left"]:
            broken["left"] -= 1
            raise RuntimeError("ollama down")
        return real(*a, **k)
    monkeypatch.setattr(stages.knowledge, "organise", organise_once_broken)
    [job] = brain.item_jobs(item["id"])
    with pytest.raises(RuntimeError):
        stages.understand(job)
    [job] = brain.item_jobs(item["id"])  # the same job, as its retry sees it
    assert stages.understand(job) == "embed"
    assert [c["task"] for c in calls].count("brain_extract") == 1
    assert brain.get_insight(item["id"])["summary_zh"].startswith("讲 RAG")


def long_item(chars=100_000):
    item, _ = brain.upsert_item(platform="youtube", external_id=uuid.uuid4().hex)
    brain.update_item(item["id"], title="三小时的访谈")
    line = "RAG 先检索再生成。"
    count = chars // len(line)
    brain.save_content(item["id"], transcript_source="platform_subtitle", transcript=[
        {"start": i, "end": i + 1, "text": "结尾说了最重要的话。" if i == count - 1 else line} for i in range(count)])
    brain.enqueue_job("understand", item_id=item["id"], lane="backlog")
    return item["id"]


def reads_parts(monkeypatch, *, fail_on=None):
    """A model that takes notes on parts; it can break once on one part."""
    asked, broken = [], {"left": 1}

    def run(task, system, user, model, *, lane="realtime", timeout=None):
        asked.append((model, user, lane))
        if model is PartNotes:
            n = int(re.search(r"第 (\d+) 部分，共", user)[1])
            if n == fail_on and broken["left"]:
                broken["left"] -= 1
                raise llm.BrainLLMError("quota", "")
            return llm.LLMResult(value=PartNotes(summary_zh=f"笔记{n}", points=[f"观点{n}"], quotes=[f"quote {n}"], lang="en",
                                                 injection_seen=n == 2), model="haiku", tokens=1)
        return llm.LLMResult(value=Insight(summary_zh="整条的摘要", points=["RAG"], topics=[{"name": "检索增强生成"}],
                                           category="ai", lang="zh"), model="haiku", tokens=1)
    monkeypatch.setattr(stages.llm, "run", run)
    return asked


def test_long_content_is_read_to_its_end_in_parts(env, monkeypatch):
    asked = reads_parts(monkeypatch)
    item_id = long_item()
    [job] = brain.item_jobs(item_id)
    assert stages.understand(job) == "embed"
    assert [model for model, _, _ in asked] == [PartNotes] * 3 + [Insight] and {lane for *_, lane in asked} == {"backlog"}
    assert "结尾说了最重要的话" in asked[2][1] and "结尾说了最重要的话" not in asked[0][1]
    final = asked[-1][1]
    assert all(f"笔记{n}" in final and f"原话：quote {n}" in final for n in (1, 2, 3))
    assert "没有读" not in final and final.index("请综合所有部分") < final.index("<source>")  # our own words stay outside
    insight = brain.get_insight(item_id)
    assert insight["summary_zh"] == "整条的摘要" and insight["injection_seen"] == 1  # seen in one part
    assert brain.get_item(item_id)["lang"] == "en"  # the original's language, not that of the notes


def test_a_long_read_continues_after_the_part_it_stopped_at(env, monkeypatch):
    """Today's quota ends between two parts: tomorrow's run pays only for the parts still missing."""
    asked = reads_parts(monkeypatch, fail_on=3)
    item_id = long_item()
    [job] = brain.item_jobs(item_id)
    with pytest.raises(llm.BrainLLMError):
        stages.understand(job)
    [job] = brain.item_jobs(item_id)
    assert stages.understand(job) == "embed"
    parts = [re.search(r"第 (\d+) 部分，共", user)[1] for model, user, _ in asked if model is PartNotes]
    assert parts == ["1", "2", "3", "3"]
    assert "笔记1" in asked[-1][1] and "笔记3" in asked[-1][1]


def test_only_an_extremely_long_content_is_still_cut_and_says_so(env, monkeypatch):
    monkeypatch.setattr(stages, "MAX_PARTS", 2)
    asked = reads_parts(monkeypatch)
    [job] = brain.item_jobs(long_item())
    stages.understand(job)
    assert [model for model, _, _ in asked] == [PartNotes] * 2 + [Insight] and "最后还有一段没有读" in asked[-1][1]


def test_content_that_fits_is_read_in_one_go(env, monkeypatch):
    asked = reads_parts(monkeypatch)
    [job] = brain.item_jobs(long_item(50_000))
    stages.understand(job)
    assert [model for model, _, _ in asked] == [Insight] and "结尾说了最重要的话" in asked[0][1]


def test_entries_beyond_the_limit_are_dropped_not_the_whole_answer():
    """Haiku listed 9 points for 8 in about one reading in five: each was paid for again, and some
    ended with the weaker fallback model (2026-12-28)."""
    many = {"summary_zh": "摘要", "category": "ai", "points": [f"要点{n}" for n in range(9)], "quotes": list("abcd"),
            "actions": [f"行动{n}" for n in range(4)], "topics": [{"name": f"主题{n}"} for n in range(4)],
            "concepts": [{"name": "RAG", "aliases": list("abcd")}] + [f"概念{n}" for n in range(8)]}
    insight = Insight.model_validate_json(json.dumps(many))
    assert insight.points == many["points"][:8] and insight.actions == many["actions"][:3]
    assert (len(insight.quotes), len(insight.topics), len(insight.concepts), len(insight.concepts[0].aliases)) == (3, 3, 8, 3)
    for broken in ({"topics": []}, {"points": "一句话"}, {"category": "other"}, {"summary_zh": "长" * 601}):
        with pytest.raises(ValueError):  # what is really wrong is still sent back
            Insight.model_validate({**many, **broken})
    limits = Insight.model_json_schema()["properties"]
    assert (limits["points"]["maxItems"], limits["actions"]["maxItems"]) == (8, 3)  # the model is still told


# ------------------------------------------------------------------ correcting a local transcript

HEARD = ["今天讲 Cloud 3.5 的产言", "他说的是产言", "没有听错的一行"]


@pytest.fixture
def heard(env, monkeypatch):
    """An item just transcribed locally: (item id, answer(replies), the pieces the model was sent).
    A reply is a list of (line, wrong, right), or an exception."""
    item_id = share("https://youtu.be/heard", "产研访谈")
    brain.update_item(item_id, lang="zh")
    brain.save_content(item_id, transcript=[{"start": i, "end": i + 1, "text": t} for i, t in enumerate(HEARD)],
                       transcript_source=correct.LOCAL, raw_meta={"note": "备注"})
    sent, replies = [], []

    def run(task, system, user, model, *, lane="realtime", timeout=None):
        sent.append({"task": task, "user": user, "lane": lane})
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return llm.LLMResult(TranscriptFixes(fixes=[{"n": n, "wrong": w, "right": r} for n, w, r in reply]), "m", 1)
    monkeypatch.setattr(llm, "run", run)
    return item_id, replies, sent


def _correct(item_id, job=None):
    correct.run(job or {"item_id": item_id, "lane": "backlog"}, brain.get_item(item_id))
    content = brain.get_content(item_id)
    return [s["text"] for s in content["transcript"]], content


def test_misheard_words_are_corrected_once_and_the_original_is_kept(heard):
    item_id, replies, sent = heard
    replies.append([(0, "Cloud 3.5", "Claude 3.5"), (0, "产言", "产研"), (1, "产言", "产研")])
    texts, content = _correct(item_id)
    assert texts == ["今天讲 Claude 3.5 的产研", "他说的是产研", "没有听错的一行"]
    assert [(s["start"], s["end"]) for s in content["transcript"]] == [(0, 1), (1, 2), (2, 3)]
    assert content["raw_meta"] == {"note": "备注", "asr_original": {"0": HEARD[0], "1": HEARD[1]}}
    assert content["transcript_source"] == "asr"
    [call] = sent
    assert (call["task"], call["lane"]) == ("brain_correct", "backlog")
    assert "标题：产研访谈" in call["user"] and "1|他说的是产言" in call["user"]
    assert _correct(item_id)[0] == texts and len(sent) == 1  # read again: not corrected (or paid) again


@pytest.mark.parametrize("fix", [
    (0, "不在这行", "随便"), (9, "产言", "产研"), (-1, "没有听错", "听错"), (1, "言", "研"), (1, "产言", ""), (1, "", "产研"),
    (1, "产言", "产研，另外他还补充了很多原文里并没有说过的内容")])
def test_a_correction_that_does_not_fit_its_line_is_dropped(heard, fix):
    item_id, replies, _ = heard
    replies.append([fix])
    texts, content = _correct(item_id)
    assert texts == HEARD and content["raw_meta"]["asr_original"] == {}


def test_only_local_chinese_transcripts_are_corrected(heard):
    item_id, _, sent = heard
    brain.update_item(item_id, lang="en")
    assert _correct(item_id)[0] == HEARD
    brain.update_item(item_id, lang="zh")
    for source in ("asr", "platform_subtitle", "platform_auto_subtitle"):
        brain.save_content(item_id, transcript_source=source)
        assert _correct(item_id)[0] == HEARD
    assert not sent


@pytest.mark.parametrize("kind", ["failed", "schema"])
def test_a_piece_that_cannot_be_corrected_keeps_its_words(heard, monkeypatch, kind):
    item_id, replies, sent = heard
    monkeypatch.setattr(correct, "PIECE_CHARS", 1)  # a piece per line
    replies += [llm.BrainLLMError(kind), [(1, "产言", "产研"), (0, "产言", "产研")], []]  # line 0 is not in piece 1
    texts, content = _correct(item_id)
    assert texts == [HEARD[0], "他说的是产研", HEARD[2]] and content["transcript_source"] == "asr"
    assert len(sent) == 3


def test_a_correction_cut_short_by_the_quota_goes_on_where_it_stopped(heard, monkeypatch):
    item_id, replies, sent = heard
    monkeypatch.setattr(correct, "PIECE_CHARS", 1)
    brain.enqueue_job("understand", item_id=item_id, lane="backlog")
    job = next(j for j in brain.item_jobs(item_id) if j["kind"] == "understand")
    replies += [[(0, "产言", "产研")], llm.BrainLLMError("quota")]
    with pytest.raises(llm.BrainLLMError):
        _correct(item_id, {**job, "item_id": item_id, "lane": "backlog"})
    assert brain.get_content(item_id)["transcript_source"] == correct.LOCAL  # not half corrected
    again = next(j for j in brain.claim_jobs(["understand"], limit=9, lease_s=60) if j["id"] == job["id"])
    replies += [[(1, "产言", "产研")], []]
    assert _correct(item_id, again)[0] == ["今天讲 Cloud 3.5 的产研", "他说的是产研", HEARD[2]]
    assert len(sent) == 4  # three pieces, and the one the quota stopped


def test_pieces_cover_every_line_once():
    texts = ["字" * n for n in (1, 500, 300, 3, 2000, 7)]
    pieces = correct._pieces(texts)
    assert [n for p in pieces for n in p] == list(range(6)) and pieces == [range(0, 3), range(3, 5), range(5, 6)]
    assert correct._pieces([]) == []


@pytest.fixture
def fake_whisper(monkeypatch, tmp_path):
    """whisper-cli as a function: run(lines, language its sample is heard as, seconds of audio,
    lines without context) -> (result, commands)."""
    import wave

    monkeypatch.setattr(media, "whisper_installed", lambda: True)

    def run(lines, heard="zh", seconds=60, retried=()):
        wav, commands = tmp_path / "a.wav", []
        with wave.open(str(wav), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(b"\x00\x10" * 16000 * seconds)

        def cli(cmd, **kwargs):
            commands.append(cmd)
            if "-dl" in cmd:
                samples = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-f"]
                assert len(set(samples)) == 5
                for name in samples:
                    with wave.open(name) as sample:
                        assert sample.getnframes() == min(30, seconds // 5) * 16000
                said = [heard] * 5 if isinstance(heard, str) else heard
                return subprocess.CompletedProcess(cmd, 0, "", "\n".join(
                    f"auto-detected language: {s.split()[0]} (p = {(s.split() + ['0.990000'])[1]})" if s else "?" for s in said))
            Path(cmd[cmd.index("-of") + 1]).with_suffix(".json").write_text(json.dumps({
                "result": {"language": cmd[cmd.index("-l") + 1]},
                "transcription": [{"offsets": {"from": i * 1000, "to": i * 1000 + 900}, "text": t}
                                  for i, t in enumerate(retried if "-mc" in cmd else lines)]}))
            return subprocess.CompletedProcess(cmd, 0)
        monkeypatch.setattr(media.subprocess, "run", cli)
        result = media.transcribe_wav(wav)
        assert [p.name for p in tmp_path.iterdir() if p.suffix in (".wav", ".json")] == ["a.wav"]  # nothing left behind
        return result, commands
    return run


@pytest.mark.parametrize("heard, seconds, language, runs", [
    ("zh", 60, "zh", 2),     # five places decide, not an opening in another language
    (["zh", "zh", "en", "zh", "en"], 2640, "zh", 2),  # a Chinese talk that shows English clips (2027-01-02)
    (["en 0.15", "en 0.2", "zh", "de 0.24", "en 0.3"], 600, "zh", 2),  # music is anything, with little certainty
    ("", 60, "auto", 2),     # no answer: whisper decides as before
    ("zh", 20, "auto", 1)])  # too short to sample
def test_whisper_is_told_the_language_heard_across_the_recording(fake_whisper, heard, seconds, language, runs):
    (segments, lang), commands = fake_whisper(["大家好"], heard, seconds)
    assert (len(commands), commands[-1][commands[-1].index("-l") + 1]) == (runs, language)
    assert (segments, lang) == ([{"start": 0.0, "end": 0.9, "text": "大家好"}], language)


def test_a_transcript_stuck_on_one_line_is_done_again_without_context(fake_whisper):
    stuck = ["开头"] + ["我给你吃了"] * 10
    (segments, _), commands = fake_whisper(["对"] * 9 + ["好"])
    assert len(segments) == 10 and len(commands) == 2  # people do say 对对对
    (segments, lang), commands = fake_whisper(stuck, retried=["开头", "听清楚了"])
    assert [s["text"] for s in segments] == ["开头", "听清楚了"] and lang == "zh"
    assert "-mc" not in commands[-2] and commands[-1][commands[-1].index("-mc") + 1] == "0"
    with pytest.raises(media.MediaError, match="听不出有人说话") as exc:
        fake_whisper(stuck, retried=stuck)
    assert exc.value.no_audio


def test_a_talk_is_not_lost_for_the_music_in_its_break(fake_whisper):
    """Stuck in one place both times, but hours of speech around it (2027-01-02)."""
    talk = [f"第 {n} 句" for n in range(40)]
    (segments, _), _ = fake_whisper(talk + ["谢谢"] * 12 + ["下半场"], retried=talk + ["谢谢"] * 12 + ["下半场"])
    assert [s["text"] for s in segments] == talk + ["谢谢", "下半场"]
    assert segments[-1]["start"] == 52.0  # the times stay right
    street = [line for n in range(6) for line in [f"嘈杂 {n}"] + ["Thank you."] * 5 + ["Bye."] * 5] * 20 + ["Bye."] * 10
    with pytest.raises(media.MediaError, match="听不出有人说话"):  # 77 minutes of a city walk
        fake_whisper(street, retried=street)


def _recording(path, *parts):
    """A 16 kHz mono file of (loudness, seconds) parts."""
    import wave
    from array import array

    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        for loud, seconds in parts:
            out.writeframes(array("h", [loud, -loud] * (8000 * seconds)).tobytes())
    return path


@pytest.mark.parametrize("parts, left", [
    ([(9000, 32), (0, 470)], 32),            # the talk of 2026-12-30
    ([(9000, 5), (3, 31)], 5),               # the noise of an empty track is silence too
    ([(9000, 20), (0, 30)], 50),             # a pause at the end is left alone
    ([(9000, 5), (0, 60), (9000, 5)], 70),   # so is silence in the middle: later times must stay right
    ([(0, 40), (150, 5)], 45)])              # quiet, but there
def test_a_long_silent_end_is_left_out(tmp_path, parts, left):
    import wave

    wav = _recording(tmp_path / "a.wav", *parts)
    before = wav.read_bytes()
    media._cut_silent_end(wav)
    with wave.open(str(wav)) as got:
        assert got.getnframes() == left * 16000 and got.getframerate() == 16000
        assert before[44:].startswith(got.readframes(left * 16000))
    assert [p.name for p in tmp_path.iterdir()] == ["a.wav"]


def test_a_recording_of_nothing_but_silence_has_no_sound(tmp_path):
    with pytest.raises(media.MediaError, match="没有声音") as exc:
        media._cut_silent_end(_recording(tmp_path / "a.wav", (0, 3)))
    assert exc.value.no_audio


def test_a_file_that_cannot_be_measured_is_transcribed_as_it_is(tmp_path):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    media._cut_silent_end(wav)
    assert wav.read_bytes() == b"RIFF"


def test_missing_whisper_waits_instead_of_failing(env, monkeypatch, tmp_path):
    uid, _ = env
    monkeypatch.setattr(media, "probe", lambda url, cookies=None: {"title": "播客", "duration": 60,
                                                                   "formats": [{"format_id": "a", "acodec": "mp3"}]})
    src, wav = tmp_path / "a.m4a", tmp_path / "a.wav"

    def download(url, cookies=None):
        src.write_bytes(b"m4a")
        return src

    def convert(p):
        p.unlink(missing_ok=True)
        wav.write_bytes(b"RIFF")
        return wav
    monkeypatch.setattr(media, "download_audio_file", download)
    monkeypatch.setattr(media, "to_wav", convert)
    monkeypatch.setattr(media.config, "whisper_model", lambda: tmp_path / "no-model.bin")
    item_id = share("https://youtu.be/w", "播客")
    Worker(uid).drain()
    item = brain.get_item(item_id)
    assert item["stage"] == "queued" and "安装" in item["error"]
    waiting = [j for j in brain.item_jobs(item_id) if j["status"] == "queued"]
    assert waiting and waiting[0]["kind"] == "transcribe" and waiting[0]["attempts"] == 0
    assert not wav.exists()


def test_ego_lite_unavailable_waits_but_a_page_error_is_retried(monkeypatch):
    from subprocess import CompletedProcess

    def finished(stderr):
        return lambda *a, **k: CompletedProcess(a[0], 1, "", stderr)
    monkeypatch.setattr(ego.subprocess, "run", finished("Error: connect ECONNREFUSED 127.0.0.1:9222"))
    with pytest.raises(ego.EgoError) as down:
        ego._run_locked("/bin/ego-browser", "await save(1)", 5, stages_config())
    monkeypatch.setattr(ego.subprocess, "run", finished("Error: page.goto failed: net::ERR_ABORTED"))
    with pytest.raises(ego.EgoError) as page:
        ego._run_locked("/bin/ego-browser", "await save(1)", 5, stages_config())
    assert down.value.unavailable and not page.value.unavailable
    assert isinstance(stages._ego_error(down.value), jobs.Deferred)
    assert type(stages._ego_error(page.value)) is RuntimeError


def stages_config():
    from app.brain import config
    return config
