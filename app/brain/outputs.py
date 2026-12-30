"""Drafts from the owner's own collection: writing, courses, thinking a question
through, and a growth review (requirements §7.2, design §13.6-7).

Sources are numbered items. Their order is stored with the draft, so a revision
keeps the same numbers. [n] markers outside the sources are removed, the text is
leak-guarded, and nothing is ever sent anywhere: the owner edits, revises and
marks the draft final on the page (the base's draft-confirm idea, without chat).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from app.brain import llm, retrieval
from app.brain.jobs import handler
from app.brain.schemas import Draft
from app.brain.topics import _render_current, _source_block
from app.data_access import brain, brain_knowledge as knowledge, brain_output as store, brain_wake as wake, current_user
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.outputs")

FORMS = {
    "write": ("公众号文章", "小红书笔记", "视频脚本"),
    "course": ("教案", "课件提纲", "分享稿"),
    "think": ("决策讨论", "理思路"),
    "review": ("成长复盘",),
}
KIND_NAMES = {"write": "写内容", "course": "做课程", "think": "帮我想问题", "review": "个人成长复盘"}
PERIODS = (90, 180, 365)  # review windows in days; None = everything
PROMPTS = {kind: (f"brain.output_{kind}", "v1") for kind in FORMS}
MAX_SOURCES = 30
MAX_REVIEW_SOURCES = 40
MAX_MY_VIEWS = 15
DETAILED = 25
TIMEOUT_S = 300.0
MAX_ATTEMPTS = 6  # a busy model is retried with backoff before the draft is marked failed
CITE = re.compile(r"\[(\d+)\]")


class OutputError(ValueError):
    pass


def start(*, kind: str, form: str = "", topic_id: int | None = None, request: str = "",
          period_days: int | None = None) -> dict:
    """Validate a request, store it as generating, and queue the job."""
    if kind not in FORMS:
        raise OutputError("不支持的输出类型")
    form = form or FORMS[kind][0]
    if form not in FORMS[kind]:
        raise OutputError(f"{KIND_NAMES[kind]}支持的形式：{'、'.join(FORMS[kind])}")
    request = (request or "").strip()
    if topic_id is not None and knowledge.get_topic(topic_id) is None:
        raise OutputError("没有这个主题")
    if kind == "think" and not request:
        raise OutputError("写下你要想的问题")
    if kind in ("write", "course") and topic_id is None and not request:
        raise OutputError("选一个主题，或写下你的要求")
    if kind == "review":
        if period_days is not None and period_days not in PERIODS:
            raise OutputError("复盘的时间范围只能是 3 个月、半年、一年或全部")
    else:
        period_days = None
    row = store.create_output(kind=kind, form=form, topic_id=topic_id, request=request, period_days=period_days)
    brain.enqueue_job("output", lane="realtime", payload={"output_id": row["id"]}, max_attempts=MAX_ATTEMPTS)
    return row


def revise(output_id: int, feedback: str = "") -> dict:
    out = store.get_output(output_id)
    if out is None:
        raise OutputError("没有这份草稿")
    if out["status"] == "generating":
        raise OutputError("还在生成，等一下")
    notes = list(out.get("feedback") or [])
    if feedback.strip():
        notes.append(feedback.strip()[:1000])
    row = store.update_output(output_id, status="generating", feedback=notes, error="")
    brain.enqueue_job("output", lane="realtime", payload={"output_id": output_id}, max_attempts=MAX_ATTEMPTS)
    return row


# ---------------------------------------------------------------- sources

def _coarse_block(n: int, item: dict) -> str:
    chunks = brain.item_chunks(item["id"])
    text = chunks[0]["text"][:300] if chunks else ""
    return f"[{n}] 《{item.get('title') or item.get('canonical_url')}》（{item.get('platform')}，只有标题和简介，还没精读）\n{text}"


def _blocks(items: list[dict]) -> str:
    insights = brain.get_insights(i["id"] for i in items)
    out = []
    for n, item in enumerate(items, 1):
        if item.get("depth") == "coarse" or item["id"] not in insights:
            out.append(_coarse_block(n, item))
        else:
            out.append(_source_block(n, item, insights[item["id"]], detailed=n <= DETAILED))
    return "\n\n".join(out)


def _searched(query: str, exclude: set[int], limit: int) -> list[dict]:
    if not query or limit <= 0:
        return []
    found = retrieval.search(query)
    ids = [p.item_id for p in found.passages if p.item_id not in exclude]
    return [found.items[i] for i in dict.fromkeys(ids) if i in found.items][:limit]


def _spread(items: list[dict], limit: int) -> list[dict]:
    """``limit`` items evenly spaced over a time-ordered list."""
    if len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(n * step)] for n in range(limit)]


def choose_sources(out: dict, *, now: datetime | None = None) -> list[dict]:
    """The items a draft is written from, in source-number order."""
    kind, topic_id, request = out["kind"], out.get("topic_id"), out.get("request") or ""
    if kind == "review":
        since = (now or datetime.now(timezone.utc)) - timedelta(days=out["period_days"]) if out.get("period_days") else None
        items = wake.items_in_period(since, topic_id=topic_id)  # oldest first
        mine = [i for i in items if i.get("origin") == "my_view"][-MAX_MY_VIEWS:]
        rest = _spread([i for i in items if i.get("origin") != "my_view"], MAX_REVIEW_SOURCES - len(mine))
        keep = {i["id"] for i in mine + rest}
        return [i for i in items if i["id"] in keep]
    chosen: list[dict] = []
    if topic_id is not None:
        chosen = [i for i in knowledge.topic_items(topic_id) if i.get("stage") == "done"][:MAX_SOURCES]
    query = request or ((knowledge.get_topic(topic_id) or {}).get("name") if topic_id and not chosen else "")
    chosen += _searched(query, {i["id"] for i in chosen}, MAX_SOURCES - len(chosen))
    return chosen


def _tensions(order: list[int]) -> str:
    number_of = {item_id: n for n, item_id in enumerate(order, 1)}
    lines, seen = [], set()
    for item_id in order:
        for link in brain.links_for(item_id):
            a, b = link["src_item_id"], link["dst_item_id"]
            if link["relation"] not in ("contradicts", "updates") or a not in number_of or b not in number_of:
                continue
            if link["id"] in seen:
                continue
            seen.add(link["id"])
            verb = "和它观点矛盾" if link["relation"] == "contradicts" else "更新了它"
            lines.append(f"[{number_of[a]}] {verb} [{number_of[b]}]：{link.get('rationale_zh') or ''}")
    return "\n".join(lines) or "（没有发现）"


def build_request(out: dict, items: list[dict]) -> str:
    order = [i["id"] for i in items]
    number_of = {item_id: n for n, item_id in enumerate(order, 1)}
    topic = knowledge.get_topic(out["topic_id"]) if out.get("topic_id") else None
    task = [f"类型：{KIND_NAMES[out['kind']]}", f"形式：{out.get('form') or ''}"]
    if topic:
        task.append(f"主题：{topic['name']}（{topic.get('description') or ''}）")
    if out["kind"] == "review":
        task.append("时间范围：" + (f"最近 {out['period_days']} 天" if out.get("period_days") else "全部"))
    if out.get("request"):
        task.append(f"要求：{out['request']}")
    parts = ["<task>", *task, "</task>"]
    if topic and topic.get("page") and out["kind"] != "review":
        parts += ["<topic_page>", _render_current(topic["page"], number_of), "</topic_page>"]
    if out["kind"] == "review":
        since = None
        if out.get("period_days"):
            since = datetime.now(timezone.utc) - timedelta(days=out["period_days"])
        months = wake.monthly_topic_counts(since)
        parts += ["<stats>", *(f"{m['month']}：" + "、".join(f"{name} {count}" for name, count in m["topics"])
                               for m in months), "</stats>"]
    parts += ["<source>", _blocks(items), "</source>"]
    if out["kind"] == "think":
        parts += ["<tensions>", _tensions(order), "</tensions>"]
    if out.get("body") and out.get("feedback"):
        parts += ["<current_draft>", f"# {out.get('title') or ''}", out["body"], "</current_draft>",
                  "<feedback>", "\n".join(f"- {f}" for f in out["feedback"]), "</feedback>"]
    elif out.get("body"):
        parts += ["<current_draft>", f"# {out.get('title') or ''}", out["body"], "</current_draft>",
                  "<feedback>", "- 重新写一版，换一种组织方式", "</feedback>"]
    return "\n".join(parts)


def clean_citations(body: str, total: int) -> str:
    """Drop [n] markers that point outside the sources."""
    return CITE.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= total else "", body)


def cited_numbers(body: str, total: int) -> list[int]:
    return sorted({int(n) for n in CITE.findall(body) if 1 <= int(n) <= total})


def generate(output_id: int) -> dict | None:
    out = store.get_output(output_id)
    if out is None:
        return None
    if out.get("sources"):  # a revision: the same items, the same numbers
        rows = brain.get_items(out["sources"])
        items = [rows[i] for i in out["sources"] if i in rows]
    else:
        items = choose_sources(out)
    if not items:
        return store.update_output(output_id, status="failed",
                                   error="你的收藏里还没有能用的素材：换个主题，或把要求写得更具体一些")
    system = load_prompt(*PROMPTS[out["kind"]], untrusted_data_rule=UNTRUSTED_DATA_RULE)
    result = llm.run("brain_output", system, build_request(out, items), Draft, lane="realtime", timeout=TIMEOUT_S)
    draft: Draft = result.value
    from app.agent.harness.guardrails import guard_text

    uid = current_user()
    body = clean_citations(guard_text(draft.body_md, user_id=uid, where="brain_output"), len(items))
    title = guard_text(draft.title, user_id=uid, where="brain_output")
    return store.update_output(output_id, status="draft", title=title, body=body, sources=[i["id"] for i in items],
                               model=result.model, prompt_version="/".join(PROMPTS[out["kind"]]), error="")


@handler("output")
def output_job(job: dict):
    output_id = int((job.get("payload") or {}).get("output_id") or 0)
    last = int(job.get("attempts") or 1) >= int(job.get("max_attempts") or 1)
    try:
        generate(output_id)
    except llm.BrainLLMError as exc:  # the page is waiting: say why instead of retrying tomorrow
        if exc.kind == "busy" or (exc.kind == "failed" and not last):
            raise  # passing: a busy model defers the job, another failure is retried with backoff
        message = {"quota": "今天的模型额度用完了，明天再试",
                   "limited": "模型额度暂时用完了（订阅限流或中转站余额不足），过半小时左右再试"}.get(exc.kind, f"生成失败：{exc}")
        store.update_output(output_id, status="failed", error=message[:500])
    except Exception as exc:  # noqa: BLE001 - any failure ends the wait with a message
        log.warning("output %s failed: %s", output_id, type(exc).__name__)
        store.update_output(output_id, status="failed", error=f"生成失败：{type(exc).__name__}")
    return None


def view(out: dict) -> dict:
    """A draft with the items its citations point at."""
    sources = out.get("sources") or []
    rows = brain.get_items(sources)
    cited = set(cited_numbers(out.get("body") or "", len(sources)))
    from app.brain.answer import deep_link

    listed = []
    for n, item_id in enumerate(sources, 1):
        item = rows.get(item_id)
        if item is None or n not in cited:
            continue
        listed.append({"n": n, "item_id": item_id, "title": item.get("title") or item.get("canonical_url"),
                       "platform": item.get("platform"), "author": item.get("author"), "url": deep_link(item, None),
                       "outdated": bool(item.get("outdated_status")), "coarse": item.get("depth") == "coarse"})
    topic = knowledge.get_topic(out["topic_id"]) if out.get("topic_id") else None
    return {**out, "citations": listed, "topic": {"id": topic["id"], "name": topic["name"]} if topic else None,
            "kind_name": KIND_NAMES.get(out["kind"], out["kind"])}
