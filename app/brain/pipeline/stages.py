"""Stage handlers: fetch → transcribe → understand → embed → link (design §6.3).

Each handler runs inside the owner's user_scope (see app.brain.worker) and
returns the next job kind, or None when the item is finished.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.brain import knowledge, llm
from app.brain.collectors import browser, ego
from app.brain.jobs import Deferred, Permanent, handler
from app.brain.pipeline import chunk, correct, media, stt
from app.brain.schemas import Insight, LinkResult, PartNotes
from app.data_access import brain, brain_knowledge, brain_search
from app.gateway import embeddings  # noqa: F401 - tests patch stages.embeddings
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.stages")
MIN_UNDERSTAND_CHARS = 20  # less says nothing about the item
MAX_UNDERSTAND_CHARS = 60_000  # read in one go; anything longer is read in parts
PART_CHARS = 40_000
MAX_PARTS = 12  # about 8 hours of English talk, more than a day of Chinese
EXTRACT_PROMPT = ("brain.extract", "v2")
PART_PROMPT = ("brain.extract_part", "v1")
LINK_PROMPT = ("brain.link", "v2")


def _item(job: dict) -> dict:
    item = brain.get_item(job["item_id"])
    if item is None:
        raise Permanent("条目已删除")
    return item


def _media_error(exc: media.MediaError):
    if exc.permanent or exc.needs_login:
        return Permanent(str(exc))
    if exc.missing_tool:  # installing it is the fix; until then wait, every item would fail alike
        return Deferred(TOOL_MISSING_WAIT_S, str(exc))
    return exc


def _ego_error(exc, *, last: bool = False) -> Exception:
    """ego lite unavailable: wait (it is a desktop app the owner may have quit); a page-level
    failure is retried with backoff like any other."""
    if getattr(exc, "unavailable", False):
        return Deferred(EGO_UNAVAILABLE_WAIT_S, f"ego lite 暂时用不了，稍后自动继续：{exc}", last=last)
    return RuntimeError(f"ego lite：{exc}")


TOOL_MISSING_WAIT_S = 1800
EGO_UNAVAILABLE_WAIT_S = 600
LOGIN_WAIT_S = 3600
DOUYIN_WAIT_S = 1800
DOUYIN_TRIES = 3
DOUYIN_NEXT_VISIT_S = 300
DOUYIN_STALLS = 3  # visits in a row that hardly added to an unfinished download


def _merge_meta(item_id: int, extra: dict) -> None:
    brain.save_content(item_id, raw_meta=extra)  # merged with what is stored, in one transaction


# ------------------------------------------------------------------ fetch

def has_audio(info: dict) -> bool:
    """Generic extractors (e.g. podcast pages) leave acodec unknown: only an explicit "none" means silent."""
    formats = info.get("formats") or ([info] if info.get("url") else [])
    return any(f.get("acodec") != "none" and (f.get("url") or f.get("format_id")) for f in formats)

def _fetch_article(item: dict) -> str:
    from app.crawl import router as crawl_router

    out = crawl_router.route("web", url=item["canonical_url"])
    items = out.get("items") or []
    if out.get("status") != "ok" or not items:
        raise RuntimeError(f"网页抓取失败：{out.get('status')} {'; '.join(map(str, out.get('errors') or []))[:200]}")
    page = items[0]
    # CrawlRouter.normalize() hands the article body over as "markdown" (snippet is its first 2000 chars).
    text = str(page.get("markdown") or page.get("snippet") or "").strip()
    if len(text) < 50:
        raise Permanent("网页正文太短或无法提取")
    brain.update_item(item["id"], title=str(page.get("title") or item["title"] or "")[:500],
                      author=str(page.get("author") or page.get("source") or "")[:256])
    brain.save_content(item["id"], body_text=text, transcript_source="none")
    return "understand"


def _fetch_youtube_page(item: dict):
    """YouTube through the owner's ego lite: metadata and the captions the page's player loads
    (design §13.4). Without captions the description is understood; YouTube's own checks are
    never run by Recall."""
    from datetime import datetime, timezone

    try:
        page = ego.youtube_captions(item["external_id"])
    except ego.EgoError as exc:
        raise _ego_error(exc) from None
    if page.get("status") not in ("", "OK"):
        raise Permanent(f"YouTube 不让播放这个视频：{page.get('reason') or page.get('status')}")
    fields = {k: v for k, v in dict(title=(page.get("title") or "")[:500], author=(page.get("author") or "")[:256],
                                     duration_s=float(page["seconds"]) if page.get("seconds") else None,
                                     cover_url=page.get("thumb") or "").items() if v}
    if page.get("published"):
        try:
            fields["published_at"] = datetime.fromisoformat(page["published"][:10]).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    if fields:
        brain.update_item(item["id"], **fields)
    chosen = page.get("chosen") or {}
    _merge_meta(item["id"], {"description": (page.get("description") or "")[:5000], "extractor": "ego_youtube",
                             "caption_track": chosen})
    segments = media.parse_subtitle(page["body"], "json3") if page.get("body") else []
    if sum(len(s["text"]) for s in segments) >= 50:
        source = "platform_auto_subtitle" if chosen.get("kind") == "asr" else "platform_subtitle"
        brain.save_content(item["id"], transcript=segments, transcript_source=source)
        if chosen.get("lang"):
            brain.update_item(item["id"], lang=chosen["lang"].split("-")[0])
        return "understand"
    if len((page.get("description") or "").strip()) >= 50:
        brain.save_content(item["id"], body_text=page["description"], transcript_source="none")
        return "understand"
    raise Permanent("这个 YouTube 视频没有字幕，简介也太短，暂时没法理解")


@handler("fetch")
def fetch(job: dict):
    item = _item(job)
    if item["platform"] == "web":
        return _fetch_article(item)
    if item["platform"] == "youtube" and ego.enabled_for("youtube"):
        return _fetch_youtube_page(item)
    if item["platform"] == "douyin" and ego.enabled_for("douyin"):
        synced = (brain.get_content(item["id"]) or {}).get("raw_meta") or {}
        if synced.get("prefetched_text"):  # an image post: its text is what there is
            brain.save_content(item["id"], body_text=synced["prefetched_text"], transcript_source="none")
            return "understand"
        return "transcribe"  # the video page gives metadata and audio together (ego lite)
    synced = (brain.get_content(item["id"]) or {}).get("raw_meta") or {}
    if synced.get("prefetched_text"):  # a text post read by a collector (e.g. X): nothing to download
        brain.save_content(item["id"], body_text=synced["prefetched_text"], transcript_source="none")
        return "understand"
    try:
        with browser.cookies_file(item["platform"]) as cookies:
            info = media.probe(item["canonical_url"], cookies=cookies)
            meta = media.metadata(info)
            fields = {k: meta[k] for k in ("title", "author", "duration_s", "published_at", "cover_url") if meta[k]}
            if meta["lang"]:
                fields["lang"] = meta["lang"]
            brain.update_item(item["id"], **fields)
            _merge_meta(item["id"], {"description": meta["description"], "extractor": info.get("extractor_key"),
                                     "webpage_url": info.get("webpage_url")})
            picked = media.pick_subtitle(info)
            if picked:
                lang, fmt, source = picked
                try:
                    segments = media.download_subtitle(fmt, cookies=cookies)
                except Exception as exc:  # noqa: BLE001 - fall back to transcription
                    if job["lane"] == "backlog":  # nobody is waiting: try again before calling it unsubtitled
                        raise
                    log.info("subtitle download failed for item %s: %s", item["id"], type(exc).__name__)
                    segments = []
                if sum(len(s["text"]) for s in segments) >= 50:
                    brain.save_content(item["id"], transcript=segments, transcript_source=source)
                    brain.update_item(item["id"], lang=lang.split("-")[0])
                    return "understand"
    except media.MediaError as exc:
        if _post_without_video(exc, item, job):
            return _understand_text_instead(item, str(exc))
        raise _media_error(exc) from None
    if not has_audio(info):
        if len(meta["description"]) >= 50:  # e.g. a text post: understand its text directly
            brain.save_content(item["id"], body_text=meta["description"], transcript_source="none")
            return "understand"
        raise Permanent("这条内容没有音频，也没有可用的文字")
    if info.get("subtitles_need_login") and job["lane"] == "backlog":
        raise Deferred(LOGIN_WAIT_S, "这个视频有字幕，但登录后才能读：请重新登录该平台，之后会自动继续")
    return "transcribe"


# ------------------------------------------------------------------ transcribe

# Platforms whose audio comes through the collection browser's own player requests
# (Bilibili's CDN refuses tool downloads even with the owner's login, 2026-11-29).
PAGE_AUDIO = {"bilibili"}


def _page_audio(item: dict):
    from app.brain.collectors import page_media

    try:
        src, preview_s = page_media.bilibili_audio(item["canonical_url"])
    except page_media.PageMediaError as exc:
        raise (Permanent(str(exc)) if exc.needs_login else media.MediaError(str(exc))) from None
    _only_read(item, f"试看的前 {_length(preview_s)}" + (f"，全长 {_length(item['duration_s'])}" if item.get("duration_s") else "")
               if preview_s else "")
    return src


def _length(seconds: float) -> str:
    return f"{round(seconds / 60)} 分钟" if seconds >= 90 else f"{round(seconds)} 秒"


def _only_read(item: dict, part: str) -> None:
    """Remember that only this part of a paid item can be read, so its summary says so ("" = all of it)."""
    if part or ((brain.get_content(item["id"]) or {}).get("raw_meta") or {}).get("only_read"):
        _merge_meta(item["id"], {"only_read": part})


def _douyin_audio(item: dict, job: dict):
    """Audio of a Douyin video through the owner's ego lite (design §13.5); None if none."""
    import uuid

    from app.brain import config

    dest = config.tmp_dir() / f"douyin_{uuid.uuid4().hex}.mp4"
    try:
        got = ego.douyin_audio(item["external_id"], str(dest))
    except ego.EgoError as exc:
        dest.unlink(missing_ok=True)
        raise _ego_error(exc, last=exc.timed_out) from None  # it held ego lite all that time: others first
    if not got.get("found"):
        dest.unlink(missing_ok=True)
        # Also what a page says that gives nothing for a while: 102 videos in a row on 2026-12-29, all
        # there the next day. Only a video still missing half an hour later, twice, counts as gone.
        missing = int((job.get("payload") or {}).get("douyin_missing") or 0) + 1
        if missing < DOUYIN_TRIES:
            brain.update_job_payload(job["id"], douyin_missing=missing)
            raise Deferred(DOUYIN_WAIT_S, "抖音暂时没有给出这条内容，半小时后自动再试")
        ego.drop_douyin_parts(dest.parent, item["external_id"])
        raise Permanent("抖音视频页没有给出这条内容（可能已删除或设为私密）")
    fields = {}
    if got.get("desc") and not item.get("title"):
        fields["title"] = got["desc"].split("\n")[0][:80]
    if got.get("duration") and not item.get("duration_s"):
        fields["duration_s"] = float(got["duration"]) / 1000
    if fields:
        brain.update_item(item["id"], **fields)
    known = ((brain.get_content(item["id"]) or {}).get("raw_meta") or {}).get("description") or ""
    if len(got.get("desc") or "") > len(known):  # keep the fuller text
        _merge_meta(item["id"], {"description": got["desc"][:5000]})
    if got.get("encrypted"):
        dest.unlink(missing_ok=True)
        ego.drop_douyin_parts(dest.parent, item["external_id"])
        _only_read(item, "简介，视频是加密的付费内容")
        raise media.MediaError("这是加密的付费视频，读不到声音", no_audio=True)
    if got.get("unfinished"):
        dest.unlink(missing_ok=True)
        raise _douyin_unfinished(item, job, got, dest.parent)
    if not got.get("saved") or not dest.exists():
        dest.unlink(missing_ok=True)
        return None
    return dest


def _douyin_unfinished(item: dict, job: dict, got: dict, folder) -> Exception:
    """A large video that needs another visit: after the others, and only while it gets anywhere
    (a twentieth of the file per visit; a file that changed starts over and counts as standing still)."""
    payload = job.get("payload") or {}
    have, size = int(got.get("have") or 0), int(got.get("size") or 0)
    best, stalls = int(payload.get("douyin_have") or 0), int(payload.get("douyin_stalls") or 0)
    stalls = 0 if have > best and have - best >= size / 20 else stalls + 1
    done = f"已下 {have / 1e6:.0f} MB" + (f"，共 {size / 1e6:.0f} MB" if size else "")
    if stalls >= DOUYIN_STALLS:
        ego.drop_douyin_parts(folder, item["external_id"])
        return Permanent(f"抖音视频下不完：连续 {stalls} 次几乎没有进展（{done}），已停止；点重试会从头再下")
    brain.update_job_payload(job["id"], douyin_have=max(have, best), douyin_stalls=stalls)
    return Deferred(DOUYIN_WAIT_S if stalls else DOUYIN_NEXT_VISIT_S, f"抖音视频较大，还没下完（{done}），稍后接着下",
                    last=True)


def _post_without_video(exc: media.MediaError, item: dict, job: dict) -> bool:
    """A post on X whose video stays away: its text is worth reading by itself. At once when X shows
    the video only to people signed in; otherwise on the last attempt, because X sometimes names no
    video for a post that has one."""
    return item["platform"] == "x" and (exc.needs_login or exc.no_video and job["attempts"] >= job["max_attempts"])


def _understand_text_instead(item: dict, why: str):
    text = ((brain.get_content(item["id"]) or {}).get("raw_meta") or {}).get("description") or ""
    if len(re.sub(r"https?://\S+|#\S+", "", text).strip()) >= 20:  # links and hashtags alone say nothing
        brain.save_content(item["id"], body_text=text, transcript_source="none")
        return "understand"
    raise Permanent(f"{why}，文字也太短") from None


def _transcribe_unavailable():
    """Neither cloud STT nor local whisper is set up: spell out both ways out."""
    return media.MediaError(
        "转写不可用：云端转写没有配置（RECALL_STT_BASE_URL 和 RECALL_STT_API_KEY，中转站模式下填同一地址和 RELAY_API_KEY）。"
        "二选一：配置云端转写，或运行 scripts/recall_setup.sh --with-local-whisper 安装本地 whisper",
        missing_tool=True)


@handler("transcribe")
def transcribe(job: dict):
    """Platform subtitles already skipped this; now local whisper first (free), cloud STT as fallback."""
    item = _item(job)
    src = wav = None
    stt_error: Optional[Exception] = None
    try:
        if item["platform"] == "douyin" and ego.enabled_for("douyin"):
            src = _douyin_audio(item, job)
            if src is None:
                return _understand_text_instead(item, "抖音没有给出这个视频的音频")
        elif item["platform"] in PAGE_AUDIO and "/audio/" not in item["canonical_url"]:  # those download as usual
            src = _page_audio(item)
        else:
            with browser.cookies_file(item["platform"]) as cookies:
                src = media.download_audio_file(item["canonical_url"], cookies=cookies)
        segments, lang, source = [], "", "asr"
        if media.whisper_installed():
            wav = media.to_wav(src)
            src = None
            try:
                segments, lang = media.transcribe_wav(wav)  # nothing heard: not worth paying for a second opinion
                source = correct.LOCAL
            except media.MediaError as exc:
                if exc.no_audio or not stt.configured() or job.get("lane") == "backlog":
                    raise  # the daily batch never turns to the paid cloud by itself
                log.warning("local whisper failed for item %s, trying the cloud: %s", item["id"], exc)
                segments, lang = stt.transcribe_file(wav)
        else:
            stt_ran = stt.configured()
            if stt_ran:
                try:
                    segments, lang = stt.transcribe_file(src)
                except media.MediaError as exc:
                    stt_error = exc
                    log.warning("cloud STT failed for item %s: %s", item["id"], exc)
            if not segments:
                # Converting to wav finds a silent track, which feeds the text fallback below.
                wav = media.to_wav(src)
                src = None
                if stt_error is not None:
                    # Cloud STT is configured and only failed transiently (429/503/timeout):
                    # retry with the normal backoff, not the half-hour "missing tool" wait.
                    raise media.MediaError(f"云端转写暂时失败（{stt_error}），本地 whisper 也未安装：稍后自动重试")
                if not stt_ran:
                    raise _transcribe_unavailable()
    except media.MediaError as exc:
        if exc.no_audio or _post_without_video(exc, item, job):
            return _understand_text_instead(item, str(exc))
        raise _media_error(exc) from None
    finally:
        if src is not None:
            src.unlink(missing_ok=True)
        if wav is not None:
            wav.unlink(missing_ok=True)
    if not segments:
        raise Permanent("转写结果为空（可能是纯音乐或没有人声）")
    brain.save_content(item["id"], transcript=segments, transcript_source=source)
    fields = {"lang": lang} if lang else {}
    if not (brain.get_item(item["id"]) or {}).get("duration_s"):  # re-read: the audio step may have set it
        fields["duration_s"] = segments[-1]["end"]
    if fields:
        brain.update_item(item["id"], **fields)
    return "understand"


# ------------------------------------------------------------------ understand

def source_text(item_id: int) -> str:
    content = brain.get_content(item_id) or {}
    transcript = content.get("transcript") or []
    if transcript:
        sep = "" if chunk._target("".join(s["text"] for s in transcript[:50])) == 400 else " "
        return sep.join(s["text"] for s in transcript)
    return content.get("body_text") or ((content.get("raw_meta") or {}).get("description") or "")


# Sentences whisper writes when nobody speaks (all seen in the library), without case and punctuation.
NOT_SPEECH = re.compile("|".join((
    r"thank(s| you)( (so|very) much)?( for (watching|listening|joining us))?",
    r"we ll be right back|(i|we) ll see you next (time|week)|bye|you",
    r"i m going to go to the next (one|video)",
    r"(\w+ )?music( playing)?|applause|музыкальная заставка",
    r"(?P<sound>\w+)( (?P=sound))+",  # oh oh oh
    r"this video is .*\bu s|department of education\b.*",  # split at "U.S."
    r"transcription by castingwords|for more information visit www fema (org|gov)",
    r"субтитры (сделал|добавил) dimatorzok|редактор субтитров .{1,20} корректор .{1,20}",
    r"suscríbete al canal|terima kasih telah menonton|hãy subscribe cho kênh ghiền mì gõ.*",
    r"ご視聴ありがとうございました|チャンネル登録をお願いいたします",
    r"请不吝点赞 订阅 转发 打赏支持明镜与点点栏目|优优独播剧场 yoyo television series exclusive")))
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])|[*\[\]♪\n]")


def _says_enough(item_id: int) -> bool:
    """False for a transcript that has less than MIN_UNDERSTAND_CHARS once repeated sentences count
    once and NOT_SPEECH does not count: "We'll be right back." nine times over says nothing."""
    transcript = (brain.get_content(item_id) or {}).get("transcript") or []
    said: dict[str, str] = {}
    for sentence in SENTENCE_END.split("\n".join(s["text"] for s in transcript)):
        words = re.sub(r"[\W_]+", " ", sentence.lower()).strip()
        if words and not NOT_SPEECH.fullmatch(words):
            said.setdefault(words, sentence.strip())
    return not transcript or len(" ".join(said.values())) >= MIN_UNDERSTAND_CHARS


def _use_written_text(item_id: int) -> str:
    """For a video nobody speaks in, whisper writes only "Thank you." or "*music*": what the item is
    about is in its post text or description. That text then replaces the transcript, so search,
    answers and the page use it too, without times. "" when it is too short as well."""
    content = brain.get_content(item_id) or {}
    for text in (content.get("body_text") or "", (content.get("raw_meta") or {}).get("description") or ""):
        if len(text.strip()) >= MIN_UNDERSTAND_CHARS:
            brain.save_content(item_id, body_text=text, transcript=[], transcript_source="none")
            return text
    return ""


def _read_in_parts(job: dict, head: str, text: str) -> tuple[list[PartNotes], bool]:
    """Notes on every part of a long text, in order, and whether its end was still left out.
    Finished notes are kept on the job, so a retry only pays for the parts it still lacks."""
    parts = chunk.split_evenly(text[:PART_CHARS * MAX_PARTS], PART_CHARS)
    stamp = {"prompt": "/".join(PART_PROMPT), "chars": len(text), "of": len(parts)}
    kept = (job.get("payload") or {}).get("parts") or {}
    notes: list[PartNotes] = []
    if {k: kept.get(k) for k in stamp} == stamp:
        try:
            notes = [PartNotes.model_validate(n) for n in kept.get("notes") or []]
        except ValueError:
            pass  # stored notes that no longer fit the schema: read again
    system = load_prompt(*PART_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    for n in range(len(notes), len(parts)):
        user = f"<source>\n{head}第 {n + 1} 部分，共 {len(parts)} 部分：\n{parts[n]}\n</source>"
        notes.append(llm.run("brain_extract", system, user, PartNotes, lane=job["lane"]).value)
        if job.get("id") is not None:
            brain.update_job_payload(job["id"], parts={**stamp, "notes": [p.model_dump(mode="json") for p in notes]})
    return notes, len(text) > PART_CHARS * MAX_PARTS


def _material(job: dict, head: str, text: str) -> tuple[str, dict]:
    """What the model reads to understand an item, and the fields that only the original text can tell."""
    if len(text) <= MAX_UNDERSTAND_CHARS:
        return f"<source>\n{head}内容：\n{text}\n</source>", {}
    notes, cut = _read_in_parts(job, head, text)
    guide = (f"这条内容很长，下面给出的是从头到尾分 {len(notes)} 部分读出来的笔记{'（最后还有一段没有读）' if cut else ''}。"
             "请综合所有部分来整理，前后各部分同样重要；quotes 只能从笔记里的「原话」中挑选。")
    lines = []
    for n, part in enumerate(notes, 1):
        lines += [f"【第 {n} 部分】{part.summary_zh}", *(f"- {p}" for p in part.points), *(f"原话：{q}" for q in part.quotes), ""]
    known = {"lang": notes[0].lang} if notes[0].lang else {}  # the notes are Chinese whatever the original is
    if any(part.injection_seen for part in notes):
        known["injection_seen"] = True
    return f"{guide}\n<source>\n{head}" + "\n".join(lines) + "</source>", known


def _understood(job: dict, system: str, head: str, text: str) -> tuple[Insight, str]:
    """The model's reading of the item. It is kept on the job first: when a later step of this
    stage fails (e.g. Ollama is down while topics are matched), the job's retry reuses it instead
    of paying for the same model call again. A new understand job (a retry from the page) asks anew."""
    prompt = "/".join(EXTRACT_PROMPT)
    kept = (job.get("payload") or {}).get("understood") or {}
    if kept.get("prompt") == prompt and kept.get("value"):
        try:
            return Insight.model_validate(kept["value"]), str(kept.get("model") or "")
        except ValueError:
            pass  # a stored answer that no longer fits the schema: ask again
    user, known = _material(job, head, text)
    result = llm.run("brain_extract", system, user, Insight, lane=job["lane"])
    insight = result.value.model_copy(update=known)
    if job.get("id") is not None:
        brain.update_job_payload(job["id"], understood={"prompt": prompt, "model": result.model,
                                                        "value": insight.model_dump(mode="json")})
    return insight, result.model


@handler("understand")
def understand(job: dict):
    item = _item(job)
    correct.run(job, item)
    text = source_text(item["id"])
    long_enough = len(text.strip()) >= MIN_UNDERSTAND_CHARS
    if not long_enough or not _says_enough(item["id"]):
        text = _use_written_text(item["id"]) or (text if long_enough else "")
    if not text:
        raise Permanent("没有可理解的内容")
    meta = (brain.get_content(item["id"]) or {}).get("raw_meta") or {}
    categories = brain.list_categories()
    names = {c["code"]: c["name"] for c in categories}
    by_category: dict[str, list[str]] = {}
    for t in knowledge.topics_to_offer(item["id"], f"{item['title']}\n{item['author']}\n{text}"):
        by_category.setdefault(t["category_code"], []).append(t["name"])
    existing = "；".join(f"{names.get(code, code)}：{'、'.join(ts)}" for code, ts in by_category.items())
    system = load_prompt(*EXTRACT_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE,
                         categories="、".join(f"{c['code']}（{c['name']}）" for c in categories),
                         existing_topics=existing or "（暂无）")
    head = (f"平台：{item['platform']}\n标题：{item['title']}\n作者：{item['author']}\n"
            + (f"用户备注：{meta['note']}\n" if meta.get("note") else "")
            + (f"读到的部分：只有{meta['only_read']}\n" if meta.get("only_read") else "")
            + (f"简介：{meta['description'][:1000]}\n" if meta.get("description") else ""))
    insight, model = _understood(job, system, head, text)
    data = insight.model_dump()
    if meta.get("only_read"):
        data["summary_zh"] = f"（只读到{meta['only_read']}）{data['summary_zh']}"
    data["topics"] = [t["name"] for t in data["topics"]]
    data["concepts"] = [c["name"] for c in data["concepts"]]
    if insight.timeliness == "time_sensitive":
        data["review_after"] = datetime.now(timezone.utc) + timedelta(days=insight.review_after_days or 180)
    brain.save_insight(item["id"], data, model=model, prompt_version="/".join(EXTRACT_PROMPT))
    knowledge.organise(item["id"], insight.category, [t.model_dump() for t in insight.topics],
                       [c.model_dump() for c in insight.concepts])
    brain.update_item(item["id"], category_code=insight.category, **({"lang": insight.lang} if insight.lang else {}))
    return "embed"


# ------------------------------------------------------------------ embed

_embed = knowledge.embed


@handler("embed")
def embed(job: dict):
    item = _item(job)
    content = brain.get_content(item["id"]) or {}
    insight = brain.get_insight(item["id"]) or {}
    transcript = content.get("transcript") or []
    pieces = chunk.from_segments(transcript) if transcript else chunk.from_text(source_text(item["id"]))
    for piece in pieces:
        piece["embedding"] = _embed(f"{item['title']}\n{piece['text']}")
    summary = "\n".join([item["title"], insight.get("summary_zh", ""), *insight.get("points", [])])
    brain.replace_chunks(item["id"], pieces)
    brain.set_item_vector(item["id"], _embed(summary))
    body = "\n".join([insight.get("summary_zh", ""), *insight.get("points", []), *insight.get("concepts", []),
                      source_text(item["id"])])
    brain_search.index_item(item["id"], item["title"], body)
    return "link"


# ------------------------------------------------------------------ link

def link_threshold() -> float:
    """Max cosine distance for a link candidate (bge-m3: related ≈ 0.3–0.4, unrelated ≈ 0.6)."""
    return float(os.getenv("RECALL_LINK_MAX_DISTANCE") or 0.5)


MAX_CANDIDATES = 10
PLATFORM_NAMES = {"youtube": "YouTube", "bilibili": "B 站", "douyin": "抖音", "xiaoyuzhou": "小宇宙", "x": "X",
                  "web": "网页"}


def _when(item: dict):
    return item.get("published_at") or item.get("collected_at")


def rank_candidates(item: dict, others: dict[int, dict], distances: dict[int, float],
                    shared: dict[int, int]) -> list[int]:
    """Design §7.2: similarity, plus a bonus for another platform and for a long time gap."""
    mine = _when(item)

    def score(oid: int) -> float:
        other = others[oid]
        value = 1.0 - distances.get(oid, 0.6) + 0.02 * shared.get(oid, 0)
        if other.get("platform") != item.get("platform"):
            value += 0.1
        theirs = _when(other)
        if mine and theirs:
            value += min(0.1, abs((mine - theirs).days) / 730 * 0.1)
        return value
    return sorted(others, key=lambda oid: (-score(oid), -oid))[:MAX_CANDIDATES]


def _is_older(a: dict, b: dict) -> bool:
    wa, wb = _when(a), _when(b)
    return bool(wa and wb and wa < wb)


@handler("link")
def link(job: dict):
    item = _item(job)
    vector = brain.get_item_vector(item["id"])
    if vector is None:
        return "embed"
    near = [n for n in brain_search.knn_items(vector, k=20, exclude_item_id=item["id"])
            if n["distance"] <= link_threshold()]
    shared = dict(brain_knowledge.items_sharing_concepts(item["id"], k=10))
    distances = {n["item_id"]: n["distance"] for n in near}
    missing = [i for i in shared if i not in distances]
    distances.update(brain_search.item_distances(vector, missing) if missing else {})
    ids = list(dict.fromkeys([*distances, *shared]))
    insights = brain.get_insights(ids)
    others = {i: o for i, o in brain.get_items(ids).items() if i in insights and o.get("stage") == "done"}
    candidates = [others[i] for i in rank_candidates(item, others, distances, shared)]
    if not candidates:
        brain.save_links(item["id"], [])
        brain.set_recall_note(item["id"], "")
        return None
    mine = brain.get_insight(item["id"]) or {}
    related = brain_knowledge.related_item_count(item["id"])
    lines = ["<stats>", f"库里和新内容同主题或同概念的旧内容：{related} 条", "</stats>", "<source>", "【新内容】",
             f"标题：{item['title']}", f"摘要：{mine.get('summary_zh', '')}",
             "观点：" + "；".join(mine.get("points", [])), "", "【旧内容】"]
    for i, other in enumerate(candidates, 1):
        o = insights[other["id"]]
        when = other.get("collected_at")
        lines += [f"{i}. 标题：{other['title']}（{PLATFORM_NAMES.get(other['platform'], other['platform'])}，"
                  f"收藏于 {when:%Y-%m-%d}）" if when else f"{i}. 标题：{other['title']}",
                  f"   摘要：{o.get('summary_zh', '')}", "   观点：" + "；".join(o.get("points", [])[:4])]
    lines.append("</source>")
    system = load_prompt(*LINK_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    result = llm.run("brain_link", system, "\n".join(lines), LinkResult, lane=job["lane"])
    judged: LinkResult = result.value
    strongest: dict[int, dict] = {}  # the model may judge one candidate twice: keep its strongest relation
    for j in judged.links:
        if not (1 <= j.candidate <= len(candidates) and j.strength >= 0.4):
            continue
        dst = candidates[j.candidate - 1]["id"]
        if dst not in strongest or j.strength > strongest[dst]["strength"]:
            strongest[dst] = {"dst_item_id": dst, "relation": j.relation, "strength": j.strength,
                              "rationale_zh": j.rationale_zh}
    links = list(strongest.values())
    # An item read again also meets newer ones that already link to it: one link per pair is enough.
    linked_here = {l["src_item_id"] for l in brain.links_for(item["id"]) if l["dst_item_id"] == item["id"]}
    brain.save_links(item["id"], [l for l in links if l["dst_item_id"] not in linked_here])
    brain.set_recall_note(item["id"], judged.recall_note_zh)
    _flag_superseded(item, links, insights, others)
    return None


def _flag_superseded(item: dict, links: list[dict], insights: dict[int, dict], others: dict[int, dict]) -> None:
    """Design §7.4 trigger one: a newer item updates or contradicts an older, time-sensitive one."""
    for link in links:
        if link["relation"] not in ("updates", "contradicts"):
            continue
        other = others.get(link["dst_item_id"])
        if other and (insights.get(other["id"]) or {}).get("timeliness") == "time_sensitive" and _is_older(other, item):
            brain_knowledge.mark_outdated(other["id"], link["rationale_zh"], superseded_by=item["id"])


__all__ = ["fetch", "transcribe", "understand", "embed", "link", "Deferred"]
