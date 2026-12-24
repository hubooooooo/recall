"""Cloud speech-to-text for audio without platform subtitles (OpenAI-compatible API).

Transcription order since the lightweight rework: platform subtitles → cloud STT
(this module) → local whisper.cpp. The endpoint is the usual
``/audio/transcriptions`` with ``response_format=verbose_json``, so the same relay
that serves chat and embeddings can serve it: ``RECALL_STT_BASE_URL`` plus
``RECALL_STT_API_KEY`` (falls back to ``RELAY_API_KEY``).

The original container is uploaded as-is; ffmpeg only steps in when the file
exceeds the upload limit (chunked, with time offsets) or the API rejects the
format (converted once and retried). Failures are classified MediaError and are
never permanent: auth, rate limit, timeout and outage all just retry or fall
back to local whisper.
"""
from __future__ import annotations

import logging
import math
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, Optional

from app.brain import config
from app.brain.pipeline.media import MediaError

log = logging.getLogger("app.brain.stt")

DEFAULT_MAX_UPLOAD_MB = 24.0  # OpenAI-compatible endpoints commonly reject larger uploads
CHUNK_SECONDS = 600  # 10 minutes of 16 kHz mono wav ≈ 19 MB, under the default limit


def _base() -> str:
    return (os.getenv("RECALL_STT_BASE_URL") or "").strip().rstrip("/")


def _api_key() -> str:
    return (os.getenv("RECALL_STT_API_KEY") or os.getenv("RELAY_API_KEY") or "").strip()


def _model() -> str:
    return (os.getenv("RECALL_STT_MODEL") or "whisper-1").strip()


def _timeout() -> float:
    try:
        return float((os.getenv("RECALL_STT_TIMEOUT") or "").strip() or 600)
    except ValueError:
        return 600.0


def _max_upload_mb() -> float:
    try:
        return float((os.getenv("RECALL_STT_MAX_FILE_MB") or "").strip() or DEFAULT_MAX_UPLOAD_MB)
    except ValueError:
        return DEFAULT_MAX_UPLOAD_MB


def configured() -> bool:
    """Cloud STT is worth trying whenever an endpoint and a key are set."""
    return bool(_base() and _api_key())


def describe() -> str:
    """What the self-check shows: which endpoint is in use."""
    return f"{_model()}（{_base()}）" if configured() else ""


def transcribe_file(path: Path) -> tuple[list[dict], str]:
    """(segments [{start, end, text}], detected language) for one audio file.

    Raises MediaError on every failure; nothing here is permanent.
    """
    parts = _split_if_big(path)
    segments: list[dict] = []
    language = ""
    try:
        for part, offset in parts:
            data = _post(part)
            language = language or str(data.get("language") or "")
            segments.extend(_segments(data, offset))
    finally:
        for part, _ in parts:
            if part != path:
                part.unlink(missing_ok=True)
    return segments, language


def _segments(data: dict[str, Any], offset: float) -> list[dict]:
    """verbose_json segments → the pipeline's [{start, end, text}], shifted by a chunk offset."""
    out: list[dict] = []
    for seg in data.get("segments") or []:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        out.append({"start": round(float(seg.get("start") or 0.0) + offset, 2),
                    "end": round(float(seg.get("end") or 0.0) + offset, 2), "text": text})
    if not out:
        text = str(data.get("text") or "").strip()
        if text:  # an endpoint that ignored response_format and answered with plain text
            out = [{"start": round(offset, 2), "end": round(offset, 2), "text": text}]
    return out


def _post(path: Path, *, retried: bool = False) -> dict[str, Any]:
    import httpx

    from app.gateway import providers

    base, key = _base(), _api_key()
    timeout = _timeout()
    client = providers._client(base, key)
    try:
        with path.open("rb") as fh:
            resp = client.post(
                base + "/audio/transcriptions",
                headers={"Authorization": f"Bearer {key}"},
                files={"file": (path.name or "audio.wav", fh)},
                data={"model": _model(), "response_format": "verbose_json"},
                timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            )
    except httpx.TimeoutException as exc:
        raise MediaError(f"云端转写超时（{timeout:.0f} 秒）：稍后自动重试") from exc
    except httpx.TransportError as exc:
        raise MediaError(f"云端转写连不上：{type(exc).__name__}") from exc
    status = resp.status_code
    body = (resp.text or "")[:200]
    if status in (401, 403):
        raise MediaError("云端转写鉴权失败：检查 RECALL_STT_API_KEY（或 RELAY_API_KEY）是否正确")
    if status == 429:
        raise MediaError("云端转写被限流：稍后自动重试")
    if status >= 500 or status in (408, 529):
        raise MediaError("云端转写服务暂时不可用：稍后自动重试")
    if status >= 400:
        if not retried:  # e.g. "format not supported": convert once and try again
            converted = _to_upload_wav(path)
            try:
                return _post(converted, retried=True)
            finally:
                converted.unlink(missing_ok=True)
        raise MediaError(f"云端转写拒绝了这段音频：{body or f'HTTP {status}'}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise MediaError("云端转写返回了无法解析的内容") from exc
    return data if isinstance(data, dict) else {}


def _to_upload_wav(path: Path) -> Path:
    """ffmpeg fallback upload: 16 kHz mono WAV, the most universally accepted format."""
    out = config.tmp_dir() / f"stt_{uuid.uuid4().hex}.wav"
    try:
        subprocess.run([config.bin_path("ffmpeg"), "-y", "-loglevel", "error", "-i", str(path),
                        "-ar", "16000", "-ac", "1", str(out)], check=True, capture_output=True, timeout=1800)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        out.unlink(missing_ok=True)
        raise MediaError(f"云端转写格式转换失败：{type(exc).__name__}") from exc
    return out


def _duration(path: Path) -> Optional[float]:
    """Media duration read from ffmpeg's own stderr ("Duration: HH:MM:SS.xx").

    imageio-ffmpeg ships only the ffmpeg binary, so ffprobe cannot be assumed on a
    slim install; without a duration the big-file chunking would silently give up.
    """
    try:
        proc = subprocess.run([config.bin_path("ffmpeg"), "-hide_banner", "-i", str(path)],
                              capture_output=True, text=True, timeout=120)
    except (subprocess.SubprocessError, OSError):
        return None
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _split_if_big(path: Path) -> list[tuple[Path, float]]:
    """Small files upload as one; big ones are cut into CHUNK_SECONDS wav pieces with offsets."""
    limit = _max_upload_mb() * 1024 * 1024
    if path.stat().st_size <= limit:
        return [(path, 0.0)]
    duration = _duration(path)
    if not duration:
        return [(path, 0.0)]  # unknown timeline: try the one upload and let the API decide
    count = max(1, math.ceil(duration / CHUNK_SECONDS))
    parts: list[tuple[Path, float]] = []
    try:
        for i in range(count):
            start = i * CHUNK_SECONDS
            out = config.tmp_dir() / f"stt_{uuid.uuid4().hex}_{i}.wav"
            try:
                subprocess.run([config.bin_path("ffmpeg"), "-y", "-loglevel", "error", "-i", str(path),
                                "-ss", str(start), "-t", str(CHUNK_SECONDS), "-ar", "16000", "-ac", "1", str(out)],
                               check=True, capture_output=True, timeout=1800)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
                out.unlink(missing_ok=True)
                raise MediaError(f"云端转写切块失败：{type(exc).__name__}") from exc
            if out.exists() and out.stat().st_size > 0:
                parts.append((out, float(start)))
    except Exception:
        for part, _ in parts:
            part.unlink(missing_ok=True)
        raise
    return parts or [(path, 0.0)]
