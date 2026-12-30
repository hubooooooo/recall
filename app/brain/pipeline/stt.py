"""Cloud speech-to-text for audio without platform subtitles (OpenAI-compatible API).

Transcription order: platform subtitles → local whisper.cpp when it is installed (free)
→ cloud STT (this module). The endpoint is the usual
``/audio/transcriptions`` with ``response_format=verbose_json``, so the same relay
that serves chat and embeddings can serve it: ``RECALL_STT_BASE_URL`` plus
``RECALL_STT_API_KEY`` (falls back to ``RELAY_API_KEY``).

Short audio is uploaded in its original container. Audio longer than one chunk
(``RECALL_STT_CHUNK_SECONDS``), or over the upload limit, is cut by ffmpeg into small
compressed pieces whose times are shifted back; a piece that fails is retried on its
own first. A piece the API rejects is converted to wav once and retried. Failures are
classified MediaError and are never permanent: auth, rate limit, timeout and outage
all just retry. An account without balance is Deferred: the job waits for the top-up.
"""
from __future__ import annotations

import logging
import math
import os
import random
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from app.brain import config
from app.brain.jobs import LIMITED_DELAY_S, Deferred
from app.brain.pipeline.media import MediaError

log = logging.getLogger("app.brain.stt")

DEFAULT_MAX_UPLOAD_MB = 24.0  # OpenAI-compatible endpoints commonly reject larger uploads
# A relay drops a request that stays unanswered for too long. Measured 2026-12-27 (whisper-1):
# 300 s of audio came back in 23 s, 600 s was cut off after 42 s.
DEFAULT_CHUNK_SECONDS = 300
MIN_TAIL_SECONDS = 15  # a shorter rest stays with the piece before it (APIs reject near-empty audio)
RETRY_WAITS = (3.0, 10.0)  # seconds before a failed piece is sent again


class _Retryable(MediaError):
    """The endpoint may well answer the same upload a moment later."""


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


def _chunk_seconds() -> int:
    try:
        value = int((os.getenv("RECALL_STT_CHUNK_SECONDS") or "").strip() or DEFAULT_CHUNK_SECONDS)
    except ValueError:
        return DEFAULT_CHUNK_SECONDS
    return value if value > 0 else DEFAULT_CHUNK_SECONDS


def configured() -> bool:
    """Cloud STT is worth trying whenever an endpoint and a key are set."""
    return bool(_base() and _api_key())


def describe() -> str:
    """What the self-check shows: which endpoint is in use."""
    return f"{_model()}（{_base()}）" if configured() else ""


def transcribe_file(path: Path) -> tuple[list[dict], str]:
    """(segments [{start, end, text}], detected language) for one audio file.

    Raises MediaError on every failure (Deferred when the account has no balance); nothing here is permanent.
    """
    parts = _split_if_long(path)
    segments: list[dict] = []
    language = ""
    try:
        for part, offset in parts:
            # One upload has nothing paid before it: the job's own retry handles it.
            data = _post_piece(part) if len(parts) > 1 else _post(part)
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


def _post_piece(path: Path) -> dict[str, Any]:
    """One piece of a longer audio: retried here, so the pieces before it are not paid for again."""
    for wait in RETRY_WAITS:
        try:
            return _post(path)
        except _Retryable as exc:
            log.warning("cloud STT piece %s failed, retrying in %.0f s: %s", path.name, wait, exc)
            time.sleep(wait)
    return _post(path)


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
        raise _Retryable(f"云端转写超时（{timeout:.0f} 秒）：稍后自动重试") from exc
    except httpx.TransportError as exc:
        raise _Retryable(f"云端转写连不上：{type(exc).__name__}") from exc
    status = resp.status_code
    body = (resp.text or "")[:200]
    if providers.out_of_balance(resp):
        raise Deferred(random.randint(*LIMITED_DELAY_S), "中转站余额不足，充值后会自动继续")
    if status in (401, 403):
        raise MediaError("云端转写鉴权失败：检查 RECALL_STT_API_KEY（或 RELAY_API_KEY）是否正确")
    if status == 429:
        raise _Retryable("云端转写被限流：稍后自动重试")
    if status >= 500 or status in (408, 529):
        raise _Retryable("云端转写服务暂时不可用：稍后自动重试")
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
        raise _Retryable("云端转写返回了无法解析的内容") from exc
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
    slim install; without a duration the chunking would silently give up.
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


def _split_if_long(path: Path) -> list[tuple[Path, float]]:
    """[(file, time offset)]: the file itself when it fits one upload, else pieces of one chunk each."""
    small = path.stat().st_size <= _max_upload_mb() * 1024 * 1024
    duration = _duration(path)
    if not duration:
        return [(path, 0.0)]  # unknown timeline: try the one upload and let the API decide
    step = _chunk_seconds()
    count = max(1, math.ceil((duration - MIN_TAIL_SECONDS) / step))
    if small and count == 1:
        return [(path, 0.0)]
    parts: list[tuple[Path, float]] = []
    try:
        for i in range(count):
            start = i * step
            out = config.tmp_dir() / f"stt_{uuid.uuid4().hex}_{i}.m4a"
            length = ["-t", str(step)] if i < count - 1 else []  # the last piece runs to the end
            try:
                # 16 kHz mono is what whisper listens to; 48 kbit/s keeps 5 minutes under 2 MB.
                subprocess.run([config.bin_path("ffmpeg"), "-y", "-loglevel", "error", "-ss", str(start),
                                "-i", str(path), *length, "-vn", "-ar", "16000", "-ac", "1",
                                "-c:a", "aac", "-b:a", "48k", str(out)],
                               check=True, capture_output=True, timeout=1800)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
                out.unlink(missing_ok=True)
                raise MediaError(f"云端转写切块失败：{type(exc).__name__}") from exc
            if (_duration(out) or 0.0) >= 0.5:
                parts.append((out, float(start)))
            else:  # no sound in it: the picture of a video can run on after its sound has ended
                out.unlink(missing_ok=True)
    except Exception:
        for part, _ in parts:
            part.unlink(missing_ok=True)
        raise
    return parts or [(path, 0.0)]
