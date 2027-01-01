"""Audio arrives fast enough to read a large import: ranges for Douyin, fragments for X, one whisper."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from app.brain.collectors import ego
from app.brain.pipeline import media

# Enough of ego-browser's API to run the script: a page whose video has 5 MB of sound. Without separate
# sound ("silent" modes) that is the size of its smallest version. "slow": the time is up after 3 ranges.
_STUB = """
import { writeFileSync } from "node:fs";
const SOUND = Buffer.alloc(5 * 1024 * 1024 + 7, 0).map((_, i) => i % 251);
const OTHER = Buffer.alloc(6 * 1024 * 1024, 255);  // the same video in another version
const calls = [];
let busy = 0, most = 0;
const URLS = { main_url: "https://cdn/a", backup_url: "https://cdn/b", fallback_url: "https://dy/aweme/v1/play/?x" };
const detail = { desc: "d", duration: 61000, video: { play_addr: { url_list: ["https://cdn/v"], data_size: 9 },
  bit_rate_audio: [{ audio_meta: { size: SOUND.length, url_list: URLS } }] } };
const video = (letter, data_size, format) => ({ format, play_addr: { data_size, file_hash: letter + HASH, url_list: ["https://cdn/" + letter] } });
if (MODE.startsWith("silent")) detail.video = { duration: 61000, play_addr: { data_size: 900 * 1024 * 1024, url_list: ["https://cdn/v"] },
  bit_rate: [video("big", 800 * 1024 * 1024, "mp4"), video("small", SOUND.length, "mp4"), video("mute", 1000, "dash")] };
if (MODE === "encrypted") detail.ent_video_detail = { is_ent_encrypt_video: true };
const now = Date.now;
let late = 0;
Date.now = () => now() + late;
const page = {
  goto: async () => {}, evaluate: async () => {}, waitForTimeout: async () => {},
  events: async () => [{ method: "Network.responseReceived",
    params: { requestId: "1", response: { url: "https://dy/aweme/v1/web/aweme/detail/" } } }],
  cdp: async () => ({ body: JSON.stringify({ aweme_detail: detail }) }),
  fetch: async (url, o) => {
    busy++; most = Math.max(most, busy);
    await new Promise((done) => setTimeout(done, 5));
    busy--;
    const range = /bytes=(\\d+)-(\\d+)/.exec(o.headers?.Range || "");
    calls.push([url, !!range]);
    if (MODE.endsWith("slow") && calls.length >= 3) late = 1e9;
    if (MODE.endsWith("stuck") && calls.length > 3) throw new Error("timed out");
    if (MODE === "slow line" && o.timeout < 30000) throw new Error("timed out");
    if (MODE === "flaky" && url === "https://cdn/a") throw new Error("timed out");
    if (range && MODE === "refused") return { ok: false, status: 403 };
    const file = MODE === "other version" && url === "https://cdn/a" ? OTHER : SOUND;
    writeFileSync(o.saveAs, range ? file.subarray(+range[1], +range[2] + 1) : file);
    if (!range) return { ok: true, status: 200, headers: {} };
    const headers = MODE === "no header" ? {} : { "content-range": `bytes ${range[1]}-${range[2]}/${file.length}` };
    return { ok: true, status: 206, headers };
  },
};
const taskSpace = async () => ({ page: () => page, finish: async () => { writeFileSync(OUT + ".closed", ""); } });
const save = async (value) => writeFileSync(OUT, JSON.stringify({ ...value, calls, most }));
"""


def _node() -> str | None:
    try:
        import playwright
    except ImportError:
        return shutil.which("node")
    bundled = Path(playwright.__file__).parent / "driver" / "node"
    return str(bundled) if bundled.exists() else shutil.which("node")


SIZE = 5 * 1024 * 1024 + 7
SOUND = bytes(i % 251 for i in range(SIZE))


@pytest.fixture
def visit(tmp_path, monkeypatch):
    """One visit to the video page, as visit(mode, hash of the file); the sound goes to a.mp4."""
    node = _node()
    if not node:
        pytest.skip("no node")
    out = tmp_path / "out.json"
    folder = tmp_path / "tmp"
    folder.mkdir()

    def go(mode, version="1"):
        def run(script, *, timeout):
            source = (f"const MODE = {json.dumps(mode)}, HASH = {json.dumps(version)}, OUT = {json.dumps(str(out))};\n"
                      f"{_STUB}\n{script}")
            (tmp_path / "s.mjs").write_text(source.replace("__NETWORK_BUFFERS__", "{}"), encoding="utf-8")
            subprocess.run([node, str(tmp_path / "s.mjs")], check=True, timeout=60)
            closed = Path(str(out) + ".closed")
            assert closed.exists()  # the page is closed however the visit ended
            closed.unlink()
            return json.loads(out.read_text())

        monkeypatch.setattr(ego, "run", run)
        return ego.douyin_audio("7001", str(folder / "a.mp4"))

    go.folder = folder
    return go


@pytest.mark.parametrize("mode", ["ok", "flaky", "slow line", "other version", "refused", "no header"])
def test_douyin_sound_is_put_together_from_ranges(visit, mode):
    got = visit(mode)
    assert got["saved"] == "audio" and not got["unfinished"]
    assert (visit.folder / "a.mp4").read_bytes() == SOUND
    assert [p.name for p in visit.folder.iterdir()] == ["a.mp4"]
    ranged = [url for url, is_range in got["calls"] if is_range]
    assert got["most"] <= 3 and not any("/play/" in url for url in ranged)
    if mode == "ok":
        assert len(got["calls"]) == len(ranged) == 6  # 5 MB and a bit, nothing fetched twice
    if mode == "slow line":  # each range came at its second, longer try
        assert len(got["calls"]) == len(ranged) == 12
    if mode == "other version":  # every range came from the address that has the file of this size
        assert ranged.count("https://cdn/b") == 6 and len(got["calls"]) == len(ranged)
    if mode in ("refused", "no header"):
        assert got["calls"][-1] == ["https://cdn/a", False]  # then the whole file, as before


def test_an_encrypted_video_is_not_downloaded(visit):
    """A paid video of 254 MB came four times before ffmpeg could not read its sound (2026-12-31)."""
    got = visit("encrypted")
    assert got["found"] and got["encrypted"] and got["desc"] == "d" and got["calls"] == []
    assert list(visit.folder.iterdir()) == []


def test_a_video_without_separate_sound_comes_in_its_smallest_version(visit):
    got = visit("silent")
    assert (got["saved"], got["size"]) == ("video", SIZE)
    assert {url for url, _ in got["calls"]} == {"https://cdn/small"}  # nor the one that has no sound in it
    assert (visit.folder / "a.mp4").read_bytes() == SOUND


@pytest.mark.parametrize("mode", ["slow", "silent slow"])
def test_an_unfinished_download_goes_on_where_it_stopped(visit, mode):
    first = visit(mode)
    assert (first["saved"], first["unfinished"], first["size"]) == (None, True, SIZE)
    kept = [p for p in visit.folder.iterdir() if ".part" in p.name and p.suffix != ".new"]
    assert 0 < len(kept) < 6 and first["have"] == sum(p.stat().st_size for p in kept)
    second = visit(mode.replace("slow", "").strip() or "ok")
    assert second["saved"] and len(second["calls"]) == 6 - len(kept)  # only what was missing
    assert (visit.folder / "a.mp4").read_bytes() == SOUND
    assert [p.name for p in visit.folder.iterdir()] == ["a.mp4"]


def test_ranges_of_another_version_are_not_mixed_in(visit):
    visit("silent slow", "1")
    cut = next(p for p in visit.folder.iterdir() if ".part" in p.name)
    got = visit("silent", "2")  # same size, another file
    assert got["saved"] and len(got["calls"]) == 6 and not cut.exists()
    visit("silent slow", "2")
    cut = next(p for p in visit.folder.iterdir() if ".part" in p.name and p.suffix != ".new")
    cut.write_bytes(b"half")  # a range that was not written completely is fetched again
    assert visit("silent", "2")["saved"] and (visit.folder / "a.mp4").read_bytes() == SOUND


def test_a_small_file_whose_ranges_stop_coming_is_tried_whole(visit):
    got = visit("silent stuck")
    assert got["saved"] is None and got["unfinished"] and 0 < got["have"] < SIZE  # nothing answers: go on later
    assert any(not is_range for _, is_range in got["calls"])


def test_a_visit_stopped_from_outside_keeps_what_it_got(tmp_path, monkeypatch):
    part = tmp_path / "douyin_7001.99-x.part3"

    def run(script, *, timeout):
        assert timeout > ego.DOUYIN_VISIT_S  # the script has time to stop by itself
        if new:
            part.write_bytes(b"xyz")
        raise ego.EgoError("ego lite 没有及时响应", unavailable=True, timed_out=True)

    monkeypatch.setattr(ego, "run", run)
    new = True
    assert ego.douyin_audio("7001", str(tmp_path / "a.mp4")) == {
        "found": True, "saved": None, "unfinished": True, "have": 3}
    new = False
    with pytest.raises(ego.EgoError):  # nothing came at all: ego lite is the problem, not the video
        ego.douyin_audio("7001", str(tmp_path / "a.mp4"))
    assert part.exists()


def test_forgotten_douyin_pieces_are_deleted(tmp_path):
    names = ["douyin_7001.9-a.part0", "douyin_7002.9-b.part0", "douyin_7002.9-b.part1.new", "douyin_ab.mp4", "audio_1.m4a"]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    old = time.time() - (ego.DOUYIN_PARTS_DAYS + 1) * 86400
    for name in names[1:]:
        os.utime(tmp_path / name, (old, old))
    ego.drop_douyin_parts(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["audio_1.m4a", "douyin_7001.9-a.part0", "douyin_ab.mp4"]
    ego.drop_douyin_parts(tmp_path, "7001")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["audio_1.m4a", "douyin_ab.mp4"]


def test_fragments_are_fetched_side_by_side(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    seen = {}

    class YoutubeDL:
        def __init__(self, opts):
            seen.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def download(self, urls):
            Path(seen["outtmpl"].replace("%(ext)s", "mp4")).write_bytes(b"x")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=YoutubeDL))
    media.download_audio_file("https://x.com/i/status/1").unlink()
    assert seen["concurrent_fragment_downloads"] == media.FRAGMENTS_AT_ONCE > 1
    assert seen["format"] == "bestaudio/best"


def test_only_one_whisper_runs_at_a_time(tmp_path, monkeypatch):
    busy, most = [], []

    def whisper(wav, options):
        busy.append(1)
        most.append(len(busy))
        time.sleep(0.02)
        busy.pop()
        return [{"start": 0, "end": 1, "text": "大家好"}], "zh"

    monkeypatch.setattr(media, "whisper_installed", lambda: True)
    monkeypatch.setattr(media, "_spoken_language", lambda wav: "zh")
    monkeypatch.setattr(media, "_run_whisper", whisper)
    threads = [threading.Thread(target=media.transcribe_wav, args=(tmp_path / f"{n}.wav",)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(most) == 4 and max(most) == 1
