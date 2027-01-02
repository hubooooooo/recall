"""Media access: yt-dlp metadata, platform subtitles, audio download, whisper.cpp.

Subtitles come first (design §6.3): a manual or platform AI subtitle skips
transcription. Without one, audio is downloaded in its original container and
transcribed by the cloud STT endpoint (app.brain.pipeline.stt) or, when that is
unavailable, by whisper.cpp after a 16 kHz mono WAV conversion (V2 winner);
temporary files are always deleted.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import uuid
import wave
from array import array
from pathlib import Path
from typing import Any, Optional

from app.brain import config

log = logging.getLogger("app.brain.media")

SUB_EXT_ORDER = ("json3", "srv3", "vtt", "srt", "json")
PREFERRED_LANGS = ("zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "ai-zh", "en", "en-US", "en-GB", "ai-en", "ja")
# X keeps sound in many small pieces: one by one, 2 MB took 65 s, four at a time 27 s (2026-12-29).
FRAGMENTS_AT_ONCE = 4
# One whisper at a time however many transcribe jobs run: the others fetch their audio meanwhile, and
# the Mac carries the same load as with one job (whisper takes the GPU and about 0.9 GB).
_WHISPER = threading.Lock()
SILENT = 100  # of 32768: a second whose loudest sample stays below this (-50 dB) is silence
SILENT_END_S = 30
PLACES = 5  # where a recording is sampled for its language
# Different lines a minute: speech has 30 (the lowest of 1186 recordings about 6), street noise and songs
# up to 4 (2027-01-02).
SPEECH_LINES_A_MINUTE = 5
STUCK_LINES = 10  # the same line this many times in a row (real speech stayed below 6 in 18 recordings, 2026-12-28)


class MediaError(RuntimeError):
    def __init__(self, message: str, *, permanent: bool = False, needs_login: bool = False, no_audio: bool = False,
                 missing_tool: bool = False, no_video: bool = False):
        super().__init__(message)
        self.permanent = permanent
        self.needs_login = needs_login
        self.no_audio = no_audio  # nothing to listen to: no sound track, only silence, or nobody speaks
        self.missing_tool = missing_tool  # ffmpeg / whisper.cpp not installed: wait until it is
        self.no_video = no_video  # the page answers, but names no video


def _ydl_opts(cookies: Optional[str]) -> dict[str, Any]:
    # playlist_items: for a post on X with a video and a link, yt-dlp takes the link's preview card for a
    # second video, finds no file for it and gives up on both (7 posts, 2026-12-29 to 2027-01-01).
    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
                            "playlist_items": "1", "socket_timeout": 30, "retries": 3}
    if cookies:
        opts["cookiefile"] = cookies
    return opts


def _classify(exc: Exception) -> MediaError:
    text = str(exc)
    lowered = text.lower()
    if "not a bot" in lowered:  # YouTube bot check: a login helps, and it often clears later
        return MediaError("平台要求验证不是机器人：建议运行 python scripts/recall_login.py 登录后重试")
    if "cookies" in lowered or "login" in lowered or "sign in" in lowered or "http error 567" in lowered:
        return MediaError("需要登录态：请运行 python scripts/recall_login.py 登录该平台", needs_login=True)
    if any(k in lowered for k in ("private video", "video unavailable", "has been removed", "not available",
                                  "unsupported url", "http error 404")):  # a bare 404 also stands in ids
        return MediaError(f"内容不可用：{text[:200]}", permanent=True)
    if "no video could be found" in lowered or "no video formats found" in lowered:
        return MediaError("页面里没有找到视频（可能已删除，或平台暂时没有给出）", no_video=True)
    return MediaError(text[:300])


class _Warnings:
    """yt-dlp's messages; its warnings are kept because one of them tells a missing login apart
    from a video that has no subtitles."""
    def __init__(self):
        self.seen: list[str] = []

    def debug(self, message):
        pass

    info = error = debug

    def warning(self, message, *args, **kwargs):
        self.seen.append(str(message))


def probe(url: str, *, cookies: Optional[str] = None) -> dict[str, Any]:
    """The page's metadata. ``subtitles_need_login`` is set when it has subtitles that only a login shows."""
    import yt_dlp

    # writesubtitles: without it yt-dlp leaves Bilibili's subtitles out of the answer altogether and
    # every video went to transcription. Nothing is written: this call only reads the metadata.
    said = _Warnings()
    try:
        with yt_dlp.YoutubeDL({**_ydl_opts(cookies), "skip_download": True, "writesubtitles": True,
                               "logger": said}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # yt-dlp raises DownloadError/ExtractorError with readable text
        raise _classify(exc) from None
    if info.get("_type") == "playlist" and info.get("entries"):
        info = next(e for e in info["entries"] if e)
    if any("subtitles are only available when logged in" in w.lower() for w in said.seen):
        info["subtitles_need_login"] = True
    return info


def metadata(info: dict[str, Any]) -> dict[str, Any]:
    from datetime import datetime, timezone

    published = None
    if info.get("timestamp"):
        published = datetime.fromtimestamp(int(info["timestamp"]), tz=timezone.utc)
    elif re.fullmatch(r"\d{8}", str(info.get("upload_date") or "")):
        published = datetime.strptime(info["upload_date"], "%Y%m%d").replace(tzinfo=timezone.utc)
    return {
        "title": (info.get("title") or "")[:500],
        "author": (info.get("uploader") or info.get("channel") or info.get("creator") or "")[:256],
        "duration_s": float(info["duration"]) if info.get("duration") else None,
        "published_at": published,
        "cover_url": info.get("thumbnail") or "",
        "description": (info.get("description") or "")[:5000],
        "lang": (info.get("language") or "")[:16],
    }


def pick_subtitle(info: dict[str, Any]) -> Optional[tuple[str, dict[str, Any], str]]:
    """Best subtitle track: (lang, format, source) or None. Manual tracks beat automatic ones.

    A format names its address (url) or carries the text itself (data, as yt-dlp does for Bilibili).
    Bilibili lists its AI subtitles (ai-zh, ai-en …) among the manual ones."""
    original = (info.get("language") or "").split("-")[0]

    def choose(tracks: dict[str, list], automatic: bool):
        tracks = {k: v for k, v in (tracks or {}).items() if k != "danmaku" and v}
        if automatic:  # YouTube lists machine translations of every language; keep the original only
            tracks = {k: v for k, v in tracks.items() if k.endswith("-orig") or (original and k.split("-")[0] == original)}
        order = sorted(tracks, key=lambda k: (PREFERRED_LANGS.index(k) if k in PREFERRED_LANGS else 99, k))
        for lang in order:
            formats = sorted(tracks[lang], key=lambda f: SUB_EXT_ORDER.index(f.get("ext"))
                             if f.get("ext") in SUB_EXT_ORDER else 99)
            if formats and formats[0].get("ext") in SUB_EXT_ORDER and (formats[0].get("url") or formats[0].get("data")):
                return lang.replace("-orig", ""), formats[0]
        return None

    manual = choose(info.get("subtitles"), automatic=False)
    if manual:
        lang, fmt = manual
        source = "platform_auto_subtitle" if lang.startswith("ai-") else "platform_subtitle"
        return lang.removeprefix("ai-"), fmt, source
    auto = choose(info.get("automatic_captions"), automatic=True)
    if auto:
        return auto[0], auto[1], "platform_auto_subtitle"
    return None


def _ts(value: str) -> float:
    h, m, s = ([0] + value.replace(",", ".").split(":"))[-3:]
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_subtitle(text: str, ext: str) -> list[dict]:
    """vtt / srt / json3 / bilibili json -> [{start, end, text}], deduplicating rolling captions."""
    segments: list[dict] = []
    if ext in ("json3", "srv3", "json"):
        data = json.loads(text)
        if "events" in data:  # YouTube json3
            for ev in data["events"]:
                line = "".join(s.get("utf8", "") for s in ev.get("segs") or []).strip()
                if line and line != "\n":
                    start = ev.get("tStartMs", 0) / 1000
                    segments.append({"start": start, "end": start + ev.get("dDurationMs", 0) / 1000, "text": line})
        elif "body" in data:  # Bilibili {"body": [{from, to, content}]}
            segments = [{"start": float(b["from"]), "end": float(b["to"]), "text": b["content"].strip()}
                        for b in data["body"] if b.get("content")]
    else:
        blocks = re.split(r"\n\s*\n", text.replace("\r", ""))
        for block in blocks:
            m = re.search(r"(\d{1,2}:?\d{2}:\d{2}[.,]\d{3}|\d{2}:\d{2}[.,]\d{3}) --> "
                          r"(\d{1,2}:?\d{2}:\d{2}[.,]\d{3}|\d{2}:\d{2}[.,]\d{3})", block)
            if not m:
                continue
            body = block[m.end():].strip()
            line = re.sub(r"<[^>]+>", "", " ".join(l.strip() for l in body.split("\n") if l.strip())).strip()
            if line:
                segments.append({"start": _ts(m.group(1)), "end": _ts(m.group(2)), "text": line})
    out: list[dict] = []
    for seg in segments:  # auto captions repeat the previous line while scrolling
        if out and (seg["text"] == out[-1]["text"] or out[-1]["text"].endswith(seg["text"])):
            out[-1]["end"] = max(out[-1]["end"], seg["end"])
            continue
        if out and seg["text"].startswith(out[-1]["text"]):
            seg = {**seg, "text": seg["text"][len(out[-1]["text"]):].strip()} if len(seg["text"]) > len(out[-1]["text"]) else seg
            if not seg["text"]:
                continue
        out.append({"start": round(seg["start"], 2), "end": round(seg["end"], 2), "text": seg["text"]})
    return out


def download_subtitle(fmt: dict[str, Any], *, cookies: Optional[str] = None) -> list[dict]:
    if fmt.get("data"):  # came with the metadata (Bilibili)
        return parse_subtitle(fmt["data"], fmt.get("ext", "vtt"))
    import yt_dlp

    with yt_dlp.YoutubeDL(_ydl_opts(cookies)) as ydl:
        raw = ydl.urlopen(fmt["url"]).read().decode("utf-8", errors="replace")
    return parse_subtitle(raw, fmt.get("ext", "vtt"))


def download_audio_file(url: str, *, cookies: Optional[str] = None) -> Path:
    """Best audio track in its original container in the temp dir. Caller deletes it."""
    import yt_dlp

    base = config.tmp_dir() / f"audio_{uuid.uuid4().hex}"
    opts = {**_ydl_opts(cookies), "format": "bestaudio/best", "outtmpl": str(base) + ".%(ext)s",
            "concurrent_fragment_downloads": FRAGMENTS_AT_ONCE}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except Exception as exc:
        for leftover in base.parent.glob(base.name + ".*"):
            leftover.unlink(missing_ok=True)
        raise _classify(exc) from None
    sources = [p for p in base.parent.glob(base.name + ".*") if p.suffix not in (".wav", ".part")]
    if not sources:
        raise MediaError("音频下载后找不到文件")
    for extra in sources[1:]:
        extra.unlink(missing_ok=True)
    return sources[0]


def download_audio_wav(url: str, *, cookies: Optional[str] = None) -> Path:
    """Best audio as 16 kHz mono WAV in the temp dir. Caller deletes it."""
    return to_wav(download_audio_file(url, cookies=cookies))


def to_wav(src: Path) -> Path:
    """Convert any audio/video file to 16 kHz mono WAV for whisper.cpp; deletes the source."""
    wav = src.with_suffix(".wav")
    try:
        subprocess.run([config.bin_path("ffmpeg"), "-y", "-loglevel", "error", "-i", str(src),
                        "-ar", "16000", "-ac", "1", str(wav)], check=True, capture_output=True, timeout=1800)
    except subprocess.CalledProcessError as exc:
        wav.unlink(missing_ok=True)
        stderr = (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        if "does not contain any stream" in stderr or "matches no streams" in stderr:
            raise MediaError("这段视频没有声音", no_audio=True) from None
        raise MediaError(f"ffmpeg 转码失败：{stderr.strip()[-200:] or 'CalledProcessError'}") from None
    except FileNotFoundError:
        wav.unlink(missing_ok=True)
        raise MediaError("本地没有 ffmpeg：运行 scripts/recall_setup.sh 安装", missing_tool=True) from None
    except subprocess.TimeoutExpired as exc:
        wav.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg 转码失败：{type(exc).__name__}") from None
    finally:
        src.unlink(missing_ok=True)
    return wav


def whisper_installed() -> bool:
    """whisper.cpp and its model are on this Mac (scripts/recall_setup.sh --with-local-whisper)."""
    cli = config.bin_path("whisper-cli")
    return config.whisper_model().exists() and bool(shutil.which(cli) or Path(cli).exists())


def _cut_silent_end(wav: Path) -> None:
    """Shorten a recording that ends in more than half a minute of silence.

    A talk of 32 seconds came with 470 silent ones (2026-12-30): the language was sampled in the
    silence, and whisper filled it with one sentence over and over."""
    shorter = wav.with_name(f"{wav.stem}_cut.wav")
    try:
        with wave.open(str(wav)) as src:
            rate, total = src.getframerate(), src.getnframes()
            end = total
            while end > 0:
                start = max(0, end - rate)
                src.setpos(start)
                second = array("h", src.readframes(end - start))
                if max(second) >= SILENT or min(second) <= -SILENT:
                    break
                end = start
            if total and not end:
                raise MediaError("这段视频没有声音", no_audio=True)
            if total - end <= SILENT_END_S * rate:
                return
            src.setpos(0)
            with wave.open(str(shorter), "wb") as out:
                out.setparams(src.getparams())
                while src.tell() < end:
                    out.writeframes(src.readframes(min(60 * rate, end - src.tell())))
        shorter.replace(wav)
        log.info("%s: %d silent seconds at the end left out", wav.name, (total - end) // rate)
    except (wave.Error, EOFError, OSError, ValueError) as exc:
        log.warning("silence at the end of %s not checked: %s", wav.name, type(exc).__name__)
    finally:
        shorter.unlink(missing_ok=True)


def _spoken_language(wav: Path) -> str:
    """The language heard in most places across the recording, or "auto" when that gives no answer.

    whisper itself only listens to the first 30 seconds: a Chinese documentary that opens with some
    Japanese came out as 19 minutes of one repeated Japanese sentence (2026-12-28). Each place has a
    vote of its own: in a Chinese talk that shows English clips, three places of ten seconds heard
    as one came out as English, and the talk was lost (2027-01-02)."""
    samples: list[Path] = []
    try:
        with wave.open(str(wav)) as src:
            total, rate = src.getnframes(), src.getframerate()
            if total <= 30 * rate:
                return "auto"
            part = min(30 * rate, total // PLACES)
            for place in range(PLACES):
                samples.append(wav.with_name(f"{wav.stem}_sample{place}.wav"))
                with wave.open(str(samples[-1]), "wb") as out:
                    out.setparams(src.getparams())
                    src.setpos(int((place + 0.5) * total / PLACES - part / 2))
                    out.writeframes(src.readframes(part))
        files = [arg for sample in samples for arg in ("-f", str(sample))]
        proc = subprocess.run([config.bin_path("whisper-cli"), "-m", str(config.whisper_model()), *files, "-dl"],
                              capture_output=True, text=True, errors="replace", timeout=300)
    except (wave.Error, EOFError, OSError, subprocess.SubprocessError):
        return "auto"
    finally:
        for sample in samples:
            sample.unlink(missing_ok=True)
    votes: dict[str, float] = {}
    for language, sure in re.findall(r"auto-detected language: (\w+) \(p = ([\d.]+)\)", proc.stderr + proc.stdout):
        votes[language] = votes.get(language, 0.0) + float(sure)  # music is anything, with little certainty
    return max(votes, key=votes.__getitem__) if votes else "auto"


def _stuck(segments: list[dict]) -> bool:
    """whisper lost the thread and wrote one line over and over: not a transcript."""
    run = 1
    for before, after in zip(segments, segments[1:]):
        run = run + 1 if after["text"] == before["text"] else 1
        if run >= STUCK_LINES:
            return True
    return False


def _without_repeats(segments: list[dict]) -> list[dict]:
    """A transcript with stuck places in it, each of those once; [] when that leaves hardly anything,
    as it does for music."""
    kept = [s for i, s in enumerate(segments) if not i or s["text"] != segments[i - 1]["text"]]
    spoken = len({s["text"] for s in kept}) >= SPEECH_LINES_A_MINUTE * segments[-1]["end"] / 60
    return kept if spoken and len(kept) >= len(segments) / 2 else []


def transcribe_wav(wav: Path) -> tuple[list[dict], str]:
    """whisper.cpp large-v3-turbo (Metal). Returns (segments, detected language)."""
    if not whisper_installed():
        raise MediaError("本地转写没有安装：需要 ~/RecallData/bin/whisper-cli 和 whisper 模型", missing_tool=True)
    _cut_silent_end(wav)
    with _WHISPER:
        language = _spoken_language(wav)
        segments, heard = _run_whisper(wav, ["-l", language])
        if _stuck(segments):
            # Not carrying the previous lines over breaks the loop; not the default, because it also
            # mixes traditional characters into Chinese.
            log.warning("local whisper repeated itself on %s, once more without context", wav.name)
            segments, heard = _run_whisper(wav, ["-l", language, "-mc", "0"])
            if _stuck(segments):
                # Music, a workout, an animation: each of the four such videos had hardly a spoken word,
                # and nine to twelve more tries never helped (2026-12-28 to 2027-01-01). But hours of
                # talks with music in the break are not to be lost for the music.
                segments = _without_repeats(segments)
                if not segments:
                    raise MediaError("这段视频里听不出有人说话", no_audio=True)
    return segments, heard


def _run_whisper(wav: Path, options: list[str]) -> tuple[list[dict], str]:
    out_base = wav.with_suffix("")
    try:
        subprocess.run([config.bin_path("whisper-cli"), "-m", str(config.whisper_model()), "-f", str(wav), *options,
                        "-oj", "-of", str(out_base), "-np"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=4 * 3600)
        data = json.loads(out_base.with_suffix(".json").read_text(encoding="utf-8", errors="replace"))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, json.JSONDecodeError) as exc:
        raise MediaError(f"转写失败：{type(exc).__name__}") from None
    finally:
        out_base.with_suffix(".json").unlink(missing_ok=True)
    segments = [{"start": round(s["offsets"]["from"] / 1000, 2), "end": round(s["offsets"]["to"] / 1000, 2),
                 "text": s["text"].strip()} for s in data.get("transcription", []) if s.get("text", "").strip()]
    return segments, str((data.get("result") or {}).get("language") or "")
