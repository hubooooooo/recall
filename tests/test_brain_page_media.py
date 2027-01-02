"""Audio through the collection browser: track choice, ranged in-page download, pipeline routing."""
import base64

import pytest

from app.brain.collectors import page_media


def test_picks_the_smallest_audio_track_with_backups():
    info = {"data": {"dash": {"audio": [
        {"id": 30280, "bandwidth": 132000, "baseUrl": "https://cdn/hi.m4s"},
        {"id": 30216, "bandwidth": 66000, "baseUrl": "https://cdn/lo.m4s", "backupUrl": ["https://bak/lo.m4s"]}]}}}
    assert page_media.pick_bilibili_audio(info) == ["https://cdn/lo.m4s", "https://bak/lo.m4s"]
    assert page_media.pick_bilibili_audio({"data": {}}) == []
    assert page_media.preview_seconds(info) is None


def test_a_members_video_gives_its_preview():
    """The page plays everybody else the first minutes, as one file (nine videos, 2027-01-01)."""
    file = {"url": "https://cdn/p.mp4", "backup_url": ["https://bak/p.mp4"], "length": 275000}
    info = {"data": {"timelength": 3079133, "durl": [file]}}
    assert page_media.pick_bilibili_audio(info) == ["https://cdn/p.mp4", "https://bak/p.mp4"]
    assert page_media.preview_seconds(info) == 275
    whole = {"data": {"timelength": 275000, "durl": [{**file, "backup_url": None}]}}
    assert page_media.pick_bilibili_audio(whole) == ["https://cdn/p.mp4"] and page_media.preview_seconds(whole) is None
    assert page_media.pick_bilibili_audio({"data": {"durl": [file, file]}}) == []  # one of several parts


class FakePage:
    """Serves `blob` in ranges for good URLs, 403 for bad ones."""

    def __init__(self, blob, bad=()):
        self.blob, self.bad, self.calls = blob, set(bad), []

    def evaluate(self, script, args):
        url, start, end = args
        self.calls.append((url, start))
        if url in self.bad:
            return {"status": 403}
        part = self.blob[start:end + 1]
        return {"status": 206, "range": f"bytes {start}-{start + len(part) - 1}/{len(self.blob)}",
                "b64": base64.b64encode(part).decode()}


def test_ranged_download_reassembles_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(page_media, "CHUNK", 10)
    blob = bytes(range(256)) * 3
    page = FakePage(blob, bad={"https://cdn/main"})
    dest = tmp_path / "a.m4a"
    page_media._download_in_page(page, ["https://cdn/main", "https://cdn/backup"], dest)
    assert dest.read_bytes() == blob
    assert page.calls[0] == ("https://cdn/main", 0) and page.calls[1] == ("https://cdn/backup", 0)


@pytest.mark.parametrize("says_size", [True, False])
@pytest.mark.parametrize("answer", [{"status": 206, "b64": ""}, {"status": 200, "b64": ""},
                                    {"status": 200, "b64": base64.b64encode(b"the whole file again").decode()}])
def test_a_download_that_breaks_off_is_not_taken_for_the_whole_audio(tmp_path, monkeypatch, answer, says_size):
    """Only the first 4 MB arrived, and 8 of 84 minutes passed for the whole recording (2027-01-01)."""
    monkeypatch.setattr(page_media, "CHUNK", 10)
    blob = bytes(range(25))

    class BreaksOff(FakePage):
        def evaluate(self, script, args):
            got = super().evaluate(script, args)
            if not says_size:
                got.pop("range", None)
            return {**got, **answer} if args[0] == "cut" and args[1] else got
    dest = tmp_path / "a.m4a"
    page_media._download_in_page(BreaksOff(blob), ["cut", "https://cdn/backup"], dest)
    assert dest.read_bytes() == blob  # from the backup address
    with pytest.raises(page_media.PageMediaError, match="没有下载完整"):
        page_media._download_in_page(BreaksOff(blob), ["cut"], dest)
    assert not dest.exists()


def test_all_urls_refused_is_a_clear_error(tmp_path):
    page = FakePage(b"x", bad={"u1", "u2"})
    dest = tmp_path / "a.m4a"
    with pytest.raises(page_media.PageMediaError, match="403"):
        page_media._download_in_page(page, ["u1", "u2"], dest)
    assert not dest.exists()


def test_bilibili_transcription_uses_the_collection_browser(monkeypatch, tmp_path):
    import uuid

    from app import db
    from app.brain import jobs
    from app.brain.pipeline import media, stages
    from app.data_access import brain, user_scope

    db.init_db()
    src = tmp_path / "page.m4a"
    monkeypatch.setattr(page_media, "bilibili_audio", lambda url: (src.write_bytes(b"x"), (src, None))[1])
    monkeypatch.setattr(media, "to_wav", lambda path: (path.unlink(), tmp_path / "a.wav")[1])
    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    monkeypatch.setattr(media, "transcribe_wav", lambda wav: ([{"start": 0, "end": 2, "text": "大家好，今天讲大模型"}], "zh"))
    monkeypatch.setattr(media, "download_audio_wav", lambda *a, **k: pytest.fail("yt-dlp must not be used for Bilibili audio"))
    with user_scope("u-" + uuid.uuid4().hex):
        item, _ = brain.upsert_item(platform="bilibili", external_id="BV1", canonical_url="https://www.bilibili.com/video/BV1")
        assert stages.transcribe({"item_id": item["id"]}) == "understand"
        assert brain.get_content(item["id"])["transcript_source"] == "asr_local" and not src.exists()

        def needs_login(url):
            raise page_media.PageMediaError("采集浏览器还没有登录 B 站", needs_login=True)
        monkeypatch.setattr(page_media, "bilibili_audio", needs_login)
        with pytest.raises(jobs.Permanent, match="登录"):
            stages.transcribe({"item_id": item["id"]})


def test_a_video_page_that_moves_on_to_another_page_still_gives_its_audio(monkeypatch, tmp_path):
    """A documentary's video page opens its bangumi page after about two seconds (2026-12-28)."""
    import contextlib

    errors = pytest.importorskip("playwright.sync_api")
    answers = [None, errors.Error("Page.evaluate: Execution context was destroyed, most likely because of a navigation"),
               None, {"result": {"video_info": {"dash": {"audio": [{"id": 1, "baseUrl": "https://cdn/a.m4s"}]}}}}]

    class Page:
        on = goto = wait_for_timeout = lambda self, *args, **kwargs: None

        def evaluate(self, script):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    class Context:
        new_page = staticmethod(Page)
    monkeypatch.setattr(page_media.browser, "available", lambda: True)
    monkeypatch.setattr(page_media.browser, "session", lambda: contextlib.nullcontext(Context()))
    monkeypatch.setattr(page_media.config, "tmp_dir", lambda: tmp_path)
    monkeypatch.setattr(page_media, "_download_in_page", lambda page, urls, dest: dest.write_text(urls[0]))
    src, preview = page_media.bilibili_audio("https://www.bilibili.com/video/BV1")
    assert src.read_text() == "https://cdn/a.m4s" and preview is None


def test_an_audio_page_is_downloaded_as_usual(monkeypatch, tmp_path):
    """bilibili.com/audio/… has no video player to take the sound from (2026-12-28)."""
    import uuid

    from app import db
    from app.brain.pipeline import media, stages
    from app.data_access import brain, user_scope

    db.init_db()
    asked = []
    monkeypatch.setattr(page_media, "bilibili_audio", lambda url: pytest.fail("no video page"))
    monkeypatch.setattr(stages.browser, "cookies_file", lambda platform: __import__("contextlib").nullcontext(None))
    monkeypatch.setattr(media, "download_audio_file", lambda url, cookies=None: (asked.append(url), tmp_path / "a.m4a")[1])
    monkeypatch.setattr(media, "to_wav", lambda path: tmp_path / "a.wav")
    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    monkeypatch.setattr(media, "transcribe_wav", lambda wav: ([{"start": 0, "end": 2, "text": "大家好，欢迎回到播客"}], "zh"))
    with user_scope("u-" + uuid.uuid4().hex):
        url = "https://www.bilibili.com/audio/au1"
        item, _ = brain.upsert_item(platform="bilibili", external_id="au1", canonical_url=url)
        assert stages.transcribe({"item_id": item["id"]}) == "understand" and asked == [url]
