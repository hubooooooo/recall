"""Question answering over the owner's saved content (design §9.2).

retrieve → answer with numbered sources → validate citations → leak guard.
Citations that point at a missing source are dropped, quotes that are not
verbatim in their source are cleared, and [n] markers without a valid source
are removed from the text, so every remaining citation is checkable.

A follow-up question is read against the conversation before it (design §13.8):
the earlier turns steer the search and tell the model what "它" or "第二点" means,
but the reply is still written from this turn's sources only.
"""
from __future__ import annotations

import re
from typing import Iterator

from app.brain import backlog, llm, retrieval
from app.brain.schemas import Answer
from app.data_access import brain_backlog
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE, data_block

ANSWER_PROMPT = ("brain.answer", "v4")
NO_SOURCES = "你的收藏里还没有和这个问题相关的内容。"
HISTORY_TURNS = 3  # questions (with their replies) a follow-up is read against
HISTORY_QUESTION_CHARS = 300
HISTORY_REPLY_CHARS = 500  # older replies: the gist is enough
HISTORY_LAST_REPLY_CHARS = 2400  # the latest one nearly whole: "第三点" must still be in it


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def deep_link(item: dict, t_start: float | None) -> str:
    url = item.get("canonical_url") or ""
    if t_start is None or not url:
        return url
    t = int(t_start)
    if item.get("platform") == "youtube":
        return f"{url}&t={t}s"
    if item.get("platform") == "bilibili":
        return f"{url}{'&' if '?' in url else '?'}t={t}"
    return url


def _norm(text: str) -> str:
    return re.sub(r"[\s，。,.!！?？、；;:：\"'“”‘’()（）\[\]]+", "", text).lower()


def build_context(found: retrieval.Retrieved) -> str:
    count = len({p.item_id for p in found.passages})
    lines = [f"<source>\n（以下 {len(found.passages)} 段资料来自 {count} 条收藏）"]
    for n, p in enumerate(found.passages, 1):
        item = found.items[p.item_id]
        where = f"，{_clock(p.t_start)}" if p.t_start is not None else ""
        label = "AI 摘要" if p.kind == "summary" else "原文片段"
        saved = f"，收藏于 {item['collected_at']:%Y-%m-%d}" if item.get("collected_at") else ""
        stale = f"，可能已过时：{item.get('outdated_reason') or '有更新的内容'}" if item.get("outdated_status") else ""
        if item.get("depth") == "coarse":
            label = "只有标题和简介，还没精读"
        lines.append(f"[{n}] 《{item['title'] or item['canonical_url']}》（{item['platform']}，{item['author'] or '未知作者'}"
                     f"{saved}{where}，{label}{stale}）\n{p.text}")
    lines.append("</source>")
    return "\n\n".join(lines)


def build_history(history: list[dict]) -> str:
    """Earlier turns as a <memory> block, oldest first; "" when there are none. Source markers
    are removed: those numbers belonged to that turn's sources, not to this one's."""
    turns = [t for t in history if (t.get("content") or "").strip()]
    last_reply = max((n for n, t in enumerate(turns) if t["role"] == "assistant"), default=-1)
    lines = []
    for n, turn in enumerate(turns):
        text = turn["content"].strip()
        if turn["role"] == "assistant":
            text = re.sub(r"\[\d+\]", "", text)
            lines.append("答：" + text[:HISTORY_LAST_REPLY_CHARS if n == last_reply else HISTORY_REPLY_CHARS])
        else:
            lines.append("问：" + text[:HISTORY_QUESTION_CHARS])
    return data_block("memory", "（这次对话里之前的问答，旧的在前）\n" + "\n".join(lines)) if lines else ""


def validate(answer: Answer, found: retrieval.Retrieved) -> dict:
    total = len(found.passages)
    citations, seen = [], set()
    for c in answer.citations:
        if not 1 <= c.source <= total or c.source in seen:
            continue
        seen.add(c.source)
        p = found.passages[c.source - 1]
        quote = c.quote if c.quote and _norm(c.quote) in _norm(p.text) else ""
        item = found.items[p.item_id]
        citations.append({"n": c.source, "item_id": p.item_id, "title": item["title"], "platform": item["platform"],
                          "author": item["author"], "kind": p.kind, "t_start": p.t_start, "clock": _clock(p.t_start),
                          "url": deep_link(item, p.t_start), "quote": quote,
                          "outdated": bool(item.get("outdated_status")), "outdated_reason": item.get("outdated_reason") or ""})
    text = re.sub(r"\[(\d+)\]", lambda m: m.group(0) if int(m.group(1)) in seen else "", answer.answer_zh)
    return {"answer_zh": text.strip(), "citations": sorted(citations, key=lambda c: c["n"]),
            "insufficient": answer.insufficient or not citations}


def ask_events(question: str, *, user_id: str, item_id: int | None = None,
               history: list[dict] | None = None) -> Iterator[dict]:
    """Yield progress events, ending with {"type": "answer", ...}. Runs in the owner's scope.
    history: the conversation so far, oldest first, as {role, content, items} (items: what a
    reply cited); see brain_threads.history."""
    from app.agent.harness.guardrails import guard_text

    history = (history or [])[-HISTORY_TURNS * 2:]
    earlier = next((t["content"] for t in reversed(history) if t["role"] == "user"), "")
    cited = next((t.get("items") or [] for t in reversed(history) if t["role"] == "assistant"), [])
    yield {"type": "status", "message": "正在你的收藏里查找…"}
    found = retrieval.search(question, item_id=item_id, earlier=earlier, keep_items=cited)
    if item_id is None:
        brain_backlog.record_question(question, found.query_vector)  # read related old favourites first
    if not found.passages:
        yield {"type": "answer", "answer_zh": NO_SOURCES, "citations": [], "insufficient": True, "sources": 0}
        return
    titles = list(dict.fromkeys(found.items[p.item_id]["title"] for p in found.passages))
    yield {"type": "sources", "count": len(found.passages), "titles": titles[:6],
           "topics": [t["name"] for t in found.topics]}
    about = f"（主题：{'、'.join(t['name'] for t in found.topics)}）" if found.topics else ""
    yield {"type": "status", "message": f"找到 {len(titles)} 条相关收藏{about}，正在整理回答…"}
    system = load_prompt(*ANSWER_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    memory = build_history(history)
    user = "\n\n".join(part for part in (build_context(found), memory, f"<request>{question}</request>") if part)
    result = llm.run("brain_answer", system, user, Answer, lane="realtime")
    checked = validate(result.value, found)
    checked["answer_zh"] = guard_text(checked["answer_zh"], user_id=user_id, inputs=(question,), where="brain_answer")
    for c in checked["citations"]:
        c["quote"] = guard_text(c["quote"], user_id=user_id, where="brain_answer") if c["quote"] else ""
        c["coarse"] = found.items[c["item_id"]].get("depth") == "coarse"
        if c["coarse"]:  # cited before it was read: read it now, outside the daily number
            backlog.promote(c["item_id"], lane="realtime", priority=8)
    yield {"type": "answer", **checked, "sources": len(found.passages), "model": result.model}


def ask(question: str, *, user_id: str, item_id: int | None = None, history: list[dict] | None = None) -> dict:
    final = {}
    for event in ask_events(question, user_id=user_id, item_id=item_id, history=history):
        final = event
    return final
