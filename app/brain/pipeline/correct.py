"""Correct the words local whisper misheard, before the item is understood (design §6.3).

Whisper writes many Chinese homophones and product names wrong ("scaling low", 产言 for 产研), and
those are the words that search and topics depend on. The cheap reader model gets the transcript in
short pieces and answers with single words to replace, never with rewritten lines: the answer stays
short and a line can only change where the model names a word that is really in it. Times are untouched,
and the original of every changed line is kept in raw_meta["asr_original"].

A piece the model fails on keeps its original text; the item never fails because of a correction.
"""
from __future__ import annotations

import logging

from app.brain import llm
from app.brain.schemas import TranscriptFixes
from app.data_access import brain
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.correct")
PROMPT = ("brain.correct", "v1")
LOCAL = "asr_local"  # transcript_source of a local transcript that is not corrected yet
DONE = "asr"
LANGS = ("zh", "yue")  # homophones are a Chinese problem; English came out as well as from the cloud
# One request must be answered within 30 seconds: the connection to the relay is cut then
# (2026-12-28: 90 of 98 calls that reached 30 s failed, 69 of 2344 shorter ones).
PIECE_CHARS = 800


def run(job: dict, item: dict) -> None:
    """Correct the stored transcript once. Raises only what should make the job wait (quota, busy)."""
    content = brain.get_content(item["id"]) or {}
    lines = content.get("transcript") or []
    if content.get("transcript_source") != LOCAL or item.get("lang") not in LANGS or not lines:
        return
    meta = content.get("raw_meta") or {}
    head = f"标题：{item['title']}\n作者：{item['author']}\n简介：{(meta.get('description') or '')[:300]}\n"
    fixes = _ask(job, head, [line["text"] for line in lines])
    corrected, original = apply(lines, fixes)
    brain.save_content(item["id"], transcript=corrected, transcript_source=DONE,
                       raw_meta={"asr_original": original})
    log.info("item %s: %d of %d transcript lines corrected", item["id"], len(original), len(lines))


def _ask(job: dict, head: str, texts: list[str]) -> list[dict]:
    """The model's fixes for every piece. Finished pieces are kept on the job, so a retry
    (tomorrow, when today's quota is used up) only pays for the pieces it still lacks."""
    pieces = _pieces(texts)
    stamp = {"prompt": "/".join(PROMPT), "chars": sum(map(len, texts)), "of": len(pieces)}
    kept = (job.get("payload") or {}).get("corrected") or {}
    done: list[list[dict]] = list(kept.get("fixes") or []) if {k: kept.get(k) for k in stamp} == stamp else []
    system = load_prompt(*PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    for piece in pieces[len(done):]:
        user = f"<source>\n{head}\n" + "\n".join(f"{n}|{texts[n]}" for n in piece) + "\n</source>"
        try:
            answer = llm.run("brain_correct", system, user, TranscriptFixes, lane=job["lane"]).value
            done.append([fix.model_dump() for fix in answer.fixes if fix.n in piece])
        except llm.BrainLLMError as exc:
            if exc.kind not in ("failed", "schema"):
                raise
            log.warning("item %s: lines %d-%d stay uncorrected: %s", job.get("item_id"), piece[0], piece[-1], exc)
            done.append([])
        if job.get("id") is not None:
            brain.update_job_payload(job["id"], corrected={**stamp, "fixes": done})
    return [fix for fixes in done for fix in fixes]


def _pieces(texts: list[str]) -> list[range]:
    """Consecutive line numbers, about PIECE_CHARS of text each."""
    out, start, size = [], 0, 0
    for n, text in enumerate(texts):
        size += len(text)
        if size >= PIECE_CHARS:
            out.append(range(start, n + 1))
            start, size = n + 1, 0
    if start < len(texts):
        out.append(range(start, len(texts)))
    return out


def apply(lines: list[dict], fixes: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """(corrected lines, {line number: original text}). A fix is dropped when its word is not in the
    line, is a single character (it could hit the wrong place), or grows into something else."""
    out, original = [dict(line) for line in lines], {}
    for fix in fixes:
        n, wrong, right = fix["n"], fix["wrong"].strip(), fix["right"].strip()
        if not (0 <= n < len(out)) or len(wrong) < 2 or not right or wrong == right:
            continue
        if len(right) > 2 * len(wrong) + 10 or wrong not in out[n]["text"]:
            continue
        original.setdefault(str(n), out[n]["text"])
        out[n]["text"] = out[n]["text"].replace(wrong, right)
    return out, original
