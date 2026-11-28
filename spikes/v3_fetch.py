"""V3 spike: can yt-dlp get metadata, subtitles and audio for each platform?

Run with the project venv (needs ffmpeg on PATH for the wav conversion):
  .venv/bin/python spikes/v3_fetch.py <url> [<url> ...]

For each URL prints one JSON line: platform/extractor, title, uploader, duration,
available subtitle languages, audio download time and size, and the 16 kHz mono
wav path for V2. Audio goes to ~/RecallData/tmp/ and should be deleted after the
spike. Optional cookies: set YTDLP_COOKIES=/path/to/cookies.txt. Not production code.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yt_dlp

TMP = Path.home() / "RecallData" / "tmp"


def probe(url: str) -> dict:
    TMP.mkdir(parents=True, exist_ok=True)
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "noprogress": True}
    if os.getenv("YTDLP_COOKIES"):
        opts["cookiefile"] = os.environ["YTDLP_COOKIES"]
    row: dict = {"url": url}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        row.update({
            "extractor": info.get("extractor_key"), "id": info.get("id"), "title": info.get("title"),
            "uploader": info.get("uploader") or info.get("channel"), "duration_s": info.get("duration"),
            "subtitles": sorted((info.get("subtitles") or {}).keys()),
            "auto_subtitles": sorted((info.get("automatic_captions") or {}).keys())[:8],
        })
    except Exception as exc:  # report, keep going
        row["meta_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        return row

    out = TMP / f"v3_{row['extractor']}_{row['id']}"
    dl = {**opts, "skip_download": False, "format": "bestaudio/best", "outtmpl": str(out) + ".%(ext)s"}
    t0 = time.perf_counter()
    try:
        with yt_dlp.YoutubeDL(dl) as ydl:
            ydl.download([url])
        files = [p for p in TMP.glob(out.name + ".*") if p.suffix != ".wav"]
        src = files[0]
        row.update({"download_s": round(time.perf_counter() - t0, 1), "audio_file": src.name,
                    "audio_mb": round(src.stat().st_size / 1e6, 1)})
    except Exception as exc:
        row["download_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        return row

    if shutil.which("ffmpeg"):
        wav = out.with_suffix(".wav")
        t1 = time.perf_counter()
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)],
                       check=True)
        row.update({"wav": str(wav), "convert_s": round(time.perf_counter() - t1, 1)})
    else:
        row["wav"] = "skipped: ffmpeg not on PATH"
    return row


if __name__ == "__main__":
    for u in sys.argv[1:]:
        print(json.dumps(probe(u), ensure_ascii=False), flush=True)
