"""Topic pages and the weekly outdated review (design §7.3, §7.4, §13.3-5/7).

A topic page is structured JSON (one-liner, consensus, disputes, timeline, my views,
outdated), every point citing items by number; numbers that are not in the input are
dropped before the page is stored, so every citation on the page is checkable.
Pages are rewritten in full every 30 days or after 20 new items, and otherwise
updated incrementally from the current page plus the new items. Both jobs use the
backlog lane's quota, so they never hold up newly shared content.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.brain import llm
from app.brain.jobs import handler
from app.brain.schemas import Review, TopicPage
from app.data_access import brain, brain_knowledge as knowledge, brain_search, current_user
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.topics")

PAGE_PROMPT = ("brain.topic_page", "v2")
REVIEW_PROMPT = ("brain.review", "v1")
FULL_EVERY = timedelta(days=30)
FULL_AFTER_NEW = 20
# A full rewrite reads the newest items by their points, the next ones by their summary and a few more by
# one line. Points and summary say much the same, so no item gets both: that was 80% of the input.
FULL_POINTS, FULL_SUMMARY, FULL_BRIEF = 20, 40, 20
UPDATE_LIMIT = 40        # new items in an incremental update, by their points
UPDATE_BRIEF_LIMIT = 80  # items the current page cites, by title and one line
SECTIONS = ("consensus", "disputes", "timeline", "my_views", "outdated")
PLATFORMS = {"youtube": "YouTube", "bilibili": "B 站", "douyin": "抖音", "xiaoyuzhou": "小宇宙", "x": "X", "web": "网页"}
UNKNOWN_RECHECK = timedelta(days=90)
DEFAULT_REVIEW_INTERVAL = timedelta(days=180)


def _date(value) -> str:
    return f"{value:%Y-%m-%d}" if isinstance(value, datetime) else ""


def _label(item: dict) -> str:
    parts = [PLATFORMS.get(item.get("platform"), item.get("platform") or "")]
    if item.get("collected_at"):
        parts.append(f"收藏于 {_date(item['collected_at'])}")
    if item.get("published_at"):
        parts.append(f"发布于 {_date(item['published_at'])}")
    if item.get("origin") == "my_view":
        parts.append("我的观点")
    if item.get("outdated_status"):
        parts.append(f"可能已过时：{item.get('outdated_reason') or '有更新的内容'}")
    return "，".join(p for p in parts if p)


def _source_block(n: int, item: dict, insight: dict, *, detailed: bool, only: str = "") -> str:
    """One numbered source: summary and points, just one of them (only="points" / "summary"), or one line."""
    head = f"[{n}] 《{item.get('title') or item.get('canonical_url')}》（{_label(item)}）"
    if not detailed:
        return f"{head}\n摘要：{(insight.get('summary_zh') or '')[:80]}"
    points = "；".join(insight.get("points") or [])
    if only == "summary" or (only == "points" and not points):
        return f"{head}\n摘要：{insight.get('summary_zh', '')}"
    if only == "points":
        return f"{head}\n观点：{points}"
    return f"{head}\n摘要：{insight.get('summary_zh', '')}\n观点：{points}"


def _render_current(page: dict, number_of: dict[int, int]) -> str:
    """The stored page as text, its item citations renumbered for this run."""
    lines = [f"一句话：{page.get('one_liner', '')}"]
    titles = {"consensus": "共识", "disputes": "分歧", "timeline": "时间线", "my_views": "我的观点", "outdated": "可能已过时"}
    for section in SECTIONS:
        points = page.get(section) or []
        if not points:
            continue
        lines.append(f"【{titles[section]}】")
        for p in points:
            refs = "".join(f"[{number_of[i]}]" for i in p.get("items", []) if i in number_of)
            when = f"{p['when']} " if p.get("when") else ""
            lines.append(f"- {when}{p.get('text', '')}{refs}")
    return "\n".join(lines)


def _needs_full(topic: dict, page: dict | None, item_count: int, now: datetime) -> bool:
    if not page or not topic.get("page_full_at"):
        return True
    return now - topic["page_full_at"] >= FULL_EVERY or item_count - (topic.get("page_item_count") or 0) >= FULL_AFTER_NEW


def build_page_request(topic: dict, items: list[dict], insights: dict[int, dict], *, full: bool) -> tuple[str, list[int]]:
    """The model input and the item id behind each source number."""
    page = topic.get("page") or {}
    if full:
        rest = items[FULL_POINTS + FULL_SUMMARY:]
        rest = sorted(rest, key=lambda i: not i.get("outdated_status"))[:FULL_BRIEF]  # the page lists outdated ones
        groups = [(items[:FULL_POINTS], {"detailed": True, "only": "points"}),
                  (items[FULL_POINTS:FULL_POINTS + FULL_SUMMARY], {"detailed": True, "only": "summary"}),
                  (rest, {"detailed": False})]
    else:
        since = topic.get("page_updated_at")
        cited = {i for section in SECTIONS for p in page.get(section) or [] for i in p.get("items", [])}
        # An outdated item the page already cites needs no more than its label, which gives the reason.
        new = [i for i in items if (since and i.get("joined_at") and i["joined_at"] > since)
               or (i.get("outdated_status") and i["id"] not in cited)][:UPDATE_LIMIT]
        chosen = {i["id"] for i in new}
        known = [i for i in items if i["id"] in cited and i["id"] not in chosen][:UPDATE_BRIEF_LIMIT]
        groups = [(new, {"detailed": True, "only": "points"}), (known, {"detailed": False})]
    order = [i["id"] for group, _ in groups for i in group]
    number_of = {item_id: n for n, item_id in enumerate(order, 1)}
    blocks = [_source_block(number_of[i["id"]], i, insights.get(i["id"]) or {}, **how)
              for group, how in groups for i in group]
    parts = ["<topic>", f"主题：{topic['name']}", f"说明：{topic.get('description') or ''}", "</topic>"]
    if not full and page:
        parts += ["<current_page>", _render_current(page, number_of), "</current_page>"]
    parts += ["<source>", "\n\n".join(blocks), "</source>"]
    return "\n".join(parts), order


def validate_page(result: TopicPage, order: list[int], *, user_id: str) -> dict:
    """Map source numbers to item ids, drop points without a valid source, leak-guard the text."""
    from app.agent.harness.guardrails import guard_text

    def items_of(numbers: list[int]) -> list[int]:
        return list(dict.fromkeys(order[n - 1] for n in numbers if 1 <= n <= len(order)))

    page: dict = {"one_liner": guard_text(result.one_liner, user_id=user_id, where="brain_topic_page")}
    for section in SECTIONS:
        out = []
        for point in getattr(result, section):
            ids = items_of(point.sources)
            if not ids:
                continue
            entry = {"text": guard_text(point.text, user_id=user_id, where="brain_topic_page"), "items": ids}
            if getattr(point, "when", None):
                entry["when"] = point.when
            out.append(entry)
        page[section] = out
    return page


@handler("topic_page")
def topic_page(job: dict):
    topic_id = int((job.get("payload") or {}).get("topic_id") or 0)
    topic = knowledge.get_topic(topic_id)
    if topic is None:
        return None
    items = [i for i in knowledge.topic_items(topic_id) if i.get("stage") == "done"]
    if len(items) < 2:  # a one-item topic shows that item's summary; no model call
        knowledge.clear_topic_stale(topic_id)
        return None
    insights = brain.get_insights(i["id"] for i in items)
    now = datetime.now(timezone.utc)
    full = bool((job.get("payload") or {}).get("full")) or _needs_full(topic, topic.get("page"), len(items), now)
    request, order = build_page_request(topic, items, insights, full=full)
    if not order:  # nothing new to add (e.g. stale only because of a removed item)
        knowledge.clear_topic_stale(topic_id)
        return None
    system = load_prompt(*PAGE_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    result = llm.run("brain_topic_page", system, request, TopicPage, lane=job.get("lane") or "backlog")
    page = validate_page(result.value, order, user_id=current_user())
    page.update(model=result.model, prompt_version="/".join(PAGE_PROMPT), full=full)
    knowledge.save_topic_page(topic_id, page, item_count=len(items), full=full)
    log.info("topic page %s (%s) %s from %d sources", topic_id, topic["name"], "rewritten" if full else "updated",
             len(order))
    return None


# ---------------------------------------------------------------- outdated review

def review_interval(insight: dict) -> timedelta:
    """The item's own review interval (review date minus when it was understood), at least a week."""
    after, created = insight.get("review_after"), insight.get("created_at")
    if after and created and after > created:
        return max(timedelta(days=7), after - created)
    return DEFAULT_REVIEW_INTERVAL


def newer_related(item: dict, *, limit: int = 5) -> list[dict]:
    """Items saved after this one that link to it or sit close to it."""
    from app.brain.pipeline.stages import link_threshold

    ids = [l["src_item_id"] for l in brain.links_for(item["id"]) if l["dst_item_id"] == item["id"]]
    vector = brain.get_item_vector(item["id"])
    if vector is not None:
        ids += [n["item_id"] for n in brain_search.knn_items(vector, k=15, exclude_item_id=item["id"])
                if n["distance"] <= link_threshold()]
    rows = brain.get_items(dict.fromkeys(ids))
    mine = item.get("collected_at")
    newer = [rows[i] for i in dict.fromkeys(ids) if i in rows and rows[i].get("stage") == "done"
             and mine and rows[i].get("collected_at") and rows[i]["collected_at"] > mine]
    return newer[:limit]


@handler("review")
def review(job: dict):
    item_id = int((job.get("payload") or {}).get("item_id") or 0)
    item, insight = brain.get_item(item_id), brain.get_insight(item_id) or {}
    if item is None or item.get("outdated_status") or insight.get("timeliness") != "time_sensitive":
        return None
    now = datetime.now(timezone.utc)
    newer = newer_related(item)
    if not newer:  # nothing in the library to judge by: look again later, no model call
        knowledge.set_review_after(item_id, now + UNKNOWN_RECHECK)
        return None
    insights = brain.get_insights(n["id"] for n in newer)
    lines = ["<source>", "【旧内容】", _source_block(0, item, insight, detailed=True).replace("[0] ", ""), "",
             "【较新内容】"]
    lines += [_source_block(n, other, insights.get(other["id"]) or {}, detailed=True) for n, other in enumerate(newer, 1)]
    lines.append("</source>")
    system = load_prompt(*REVIEW_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    verdict: Review = llm.run("brain_review", system, "\n".join(lines), Review,
                              lane=job.get("lane") or "backlog").value
    if verdict.verdict == "suspect":
        by = newer[verdict.newer - 1]["id"] if verdict.newer and 1 <= verdict.newer <= len(newer) else None
        knowledge.mark_outdated(item_id, verdict.reason_zh or "有更新的内容", superseded_by=by)
    elif verdict.verdict == "valid":
        knowledge.set_review_after(item_id, now + review_interval(insight))
    else:
        knowledge.set_review_after(item_id, now + UNKNOWN_RECHECK)
    return None


def still_valid(item_id: int) -> None:
    """The owner overrules an outdated mark: clear it and look again after the usual interval."""
    knowledge.clear_outdated(item_id)
    insight = brain.get_insight(item_id) or {}
    if insight.get("timeliness") == "time_sensitive":
        knowledge.set_review_after(item_id, datetime.now(timezone.utc) + review_interval(insight))
