"""Audio arrives fast enough to read a large import: ranges for Douyin, fragments for X, one whisper."""
from __future__ import annotations

import json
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

# Enough of ego-browser's API to run the script: a page whose video has 5 MB of sound.
_STUB = """
import { writeFileSync } from "node:fs";
const SOUND = Buffer.alloc(5 * 1024 * 1024 + 7, 0).map((_, i) => i % 251);
const OTHER = Buffer.alloc(6 * 1024 * 1024, 255);  // the same video in another version
const calls = [];
let busy = 0, most = 0;
const URLS = { main_url: "https://cdn/a", backup_url: "https://cdn/b", fallback_url: "https://dy/aweme/v1/play/?x" };
const detail = { desc: "d", duration: 61000, video: { play_addr: { url_list: ["https://cdn/v"], data_size: 9 },
  bit_rate_audio: [{ audio_meta: { size: SOUND.length, url_list: URLS } }] } };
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
    if (MODE === "flaky" && url === "https://cdn/a") throw new Error("timed out");
    if (range && MODE === "refused") return { ok: false, status: 403 };
    const file = MODE === "other version" && url === "https://cdn/a" ? OTHER : SOUND;
    writeFileSync(o.saveAs, range ? file.subarray(+range[1], +range[2] + 1) : file);
    if (!range) return { ok: true, status: 200, headers: {} };
    const headers = MODE === "no header" ? {} : { "content-range": `bytes ${range[1]}-${range[2]}/${file.length}` };
    return { ok: true, status: 206, headers };
  },
};
const taskSpace = async () => ({ page: () => page, finish: async () => {} });
const save = async (value) => writeFileSync(OUT, JSON.stringify({ ...value, calls, most }));
"""


def _node() -> str | None:
    try:
        import playwright
    except ImportError:
        return shutil.which("node")
    bundled = Path(playwright.__file__).parent / "driver" / "node"
    return str(bundled) if bundled.exists() else shutil.which("node")


@pytest.mark.parametrize("mode", ["ok", "flaky", "other version", "refused", "no header"])
def test_douyin_sound_is_put_together_from_ranges(tmp_path, monkeypatch, mode):
    node = _node()
    if not node:
        pytest.skip("no node")
    out, dest = tmp_path / "out.json", tmp_path / "a.mp4"

    def run(script, *, timeout):
        source = f"const MODE = {json.dumps(mode)}, OUT = {json.dumps(str(out))};\n{_STUB}\n{script}"
        (tmp_path / "s.mjs").write_text(source.replace("__NETWORK_BUFFERS__", "{}"), encoding="utf-8")
        subprocess.run([node, str(tmp_path / "s.mjs")], check=True, timeout=60)
        return json.loads(out.read_text())

    monkeypatch.setattr(ego, "run", run)
    got = ego.douyin_audio("7001", str(dest))
    size = 5 * 1024 * 1024 + 7
    assert got["saved"] == "audio"
    assert dest.read_bytes() == bytes(i % 251 for i in range(size))
    assert not list(tmp_path.glob("*.part*"))
    ranged = [url for url, is_range in got["calls"] if is_range]
    assert got["most"] <= 3 and not any("/play/" in url for url in ranged)
    if mode == "ok":
        assert len(got["calls"]) == len(ranged) == 6  # 5 MB and a bit, nothing fetched twice
    if mode == "other version":  # every range came from the address that has the file of this size
        assert ranged.count("https://cdn/b") == 6 and len(got["calls"]) == len(ranged)
    if mode in ("refused", "no header"):
        assert got["calls"][-1] == ["https://cdn/a", False]  # then the whole file, as before


def test_a_long_douyin_video_gets_more_time_and_leaves_no_pieces(tmp_path, monkeypatch):
    limits = []

    def run(script, *, timeout):
        limits.append(timeout)
        (tmp_path / "a.mp4.part3").write_bytes(b"x")
        raise ego.EgoError("ego lite 没有及时响应", unavailable=True)

    monkeypatch.setattr(ego, "run", run)
    for seconds in (None, 60, 4500):
        with pytest.raises(ego.EgoError):
            ego.douyin_audio("7001", str(tmp_path / "a.mp4"), seconds)
    assert limits == [240, 255, 1365]
    assert not list(tmp_path.iterdir())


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
