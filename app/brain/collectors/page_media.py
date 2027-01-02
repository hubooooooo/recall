"""Audio through the collection browser itself (design §5.2, owner-approved 2026-11-29).

Some platforms refuse downloads from tools even with the owner's login (Bilibili's
CDN answers yt-dlp with 403). Here the owner's logged-in collection browser does
what its own player does: open the video page, read the playback information
the page itself loads (``window.__playinfo__`` or the playurl response it
requests), and fetch the audio stream with in-page range requests, exactly like
the site's player. Nothing is spoofed: no forged cookies or device ids, no
fingerprint emulation, no reverse-engineered signatures. The page decides what
it may load; when it gets no audio, the item fails with a clear message.
"""
from __future__ import annotations

import base64
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from app.brain import config
from app.brain.collectors import browser

CHUNK = 4 * 1024 * 1024
MAX_BYTES = 400 * 1024 * 1024  # ~10 hours of speech-quality audio
PLAYURL = re.compile(r"/x/player/(?:wbi/)?playurl")

# Runs inside the page: one ranged request, returned as base64.
_FETCH_RANGE = """async ([url, start, end]) => {
  const r = await fetch(url, {headers: {Range: `bytes=${start}-${end}`}});
  if (!r.ok) return {status: r.status};
  const buf = new Uint8Array(await r.arrayBuffer());
  let s = '';
  for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  return {status: r.status, range: r.headers.get('content-range'), b64: btoa(s)};
}"""


class PageMediaError(RuntimeError):
    def __init__(self, message: str, *, needs_login: bool = False):
        super().__init__(message)
        self.needs_login = needs_login


def _play_data(playinfo: dict[str, Any]) -> dict[str, Any]:
    data = playinfo.get("data") or playinfo.get("result") or {}
    return data.get("video_info") or data  # bangumi pages (documentaries, series) keep it one level down


def pick_bilibili_audio(playinfo: dict[str, Any]) -> list[str]:
    """Candidate URLs of the smallest speech-adequate audio track (base first, then backups). For a
    members' video the page plays everybody else a preview: one file, with picture and sound."""
    data = _play_data(playinfo)
    tracks = ((data.get("dash") or {}).get("audio") or [])
    files = data.get("durl") or []
    if tracks:
        track = min(tracks, key=lambda t: t.get("bandwidth") or t.get("id") or 0)
    elif len(files) == 1:
        track = {**files[0], "baseUrl": files[0].get("url")}
    else:
        return []
    urls = [track.get("baseUrl") or track.get("base_url")]
    urls += list(track.get("backupUrl") or track.get("backup_url") or [])
    return [u for u in urls if u]


def preview_seconds(playinfo: dict[str, Any]) -> Optional[float]:
    """How much of the video its single file holds, when that is not all of it."""
    data = _play_data(playinfo)
    files, whole = data.get("durl") or [], data.get("timelength") or 0
    if (data.get("dash") or {}).get("audio") or len(files) != 1:
        return None
    length = files[0].get("length") or 0
    return length / 1000 if 0 < length < whole - 5000 else None


def _total(content_range: Optional[str]) -> Optional[int]:
    m = re.search(r"/(\d+)$", content_range or "")
    return int(m.group(1)) if m else None


def _download_in_page(page, urls: list[str], dest: Path) -> None:
    last = ""
    for url in urls:
        written, total = 0, None
        try:
            with dest.open("wb") as fh:
                while total is None or written < total:
                    got = page.evaluate(_FETCH_RANGE, [url, written, written + CHUNK - 1])
                    if got.get("status") not in (200, 206):
                        raise PageMediaError(f"音频请求被拒绝（HTTP {got.get('status')}）")
                    chunk = base64.b64decode(got["b64"])
                    # An empty answer, or the whole file again in the middle, is a broken download and not
                    # its end: 8 of 84 minutes once passed for the whole recording (2027-01-01).
                    if not chunk or (got["status"] == 200 and written):
                        raise PageMediaError("音频没有下载完整")
                    fh.write(chunk)
                    written += len(chunk)
                    total = total or _total(got.get("range"))
                    if got["status"] == 200 or (total is None and len(chunk) < CHUNK):
                        break  # whole file in one answer, or the server did not say the size
                    if written > MAX_BYTES:
                        raise PageMediaError("音频太大（超过 400 MB）")
            return
        except PageMediaError as exc:
            last = str(exc)
        except Exception as exc:  # noqa: BLE001 - try the backup URL
            last = f"{type(exc).__name__}"
    dest.unlink(missing_ok=True)
    raise PageMediaError(last or "页面没有给出可用的音频")


def bilibili_audio(url: str, *, timeout_s: float = 30.0) -> tuple[Path, Optional[float]]:
    """Download a Bilibili video's audio through the logged-in collection browser. Returns the file
    and, when the page gave only a preview, how many seconds that has."""
    if not browser.available():
        raise PageMediaError("采集浏览器还没有登录 B 站：运行 python scripts/recall_login.py bilibili", needs_login=True)
    from playwright.sync_api import Error as PageError

    dest = config.tmp_dir() / f"page_{uuid.uuid4().hex}.m4a"
    with browser.session() as context:
        captured: dict[str, Any] = {}

        def on_response(response):
            if PLAYURL.search(response.url) and "playurl" not in captured:
                try:
                    captured["playurl"] = response.json()
                except Exception:  # noqa: BLE001 - not JSON, ignore
                    pass

        page = context.new_page()
        page.on("response", on_response)
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
        urls: list[str] = []
        for _ in range(int(timeout_s * 2)):
            try:
                info = page.evaluate("() => window.__playinfo__ || null") or captured.get("playurl")
            except PageError:  # the page is moving on (a documentary opens its bangumi page): look again there
                info = None
            urls = pick_bilibili_audio(info) if info else []
            if urls:
                break
            page.wait_for_timeout(500)
        if not urls:
            raise PageMediaError("页面没有给出音频（可能需要登录、是付费内容或已下架）")
        _download_in_page(page, urls, dest)
    return dest, preview_seconds(info)
