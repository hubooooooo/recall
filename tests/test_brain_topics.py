"""Topic pages, the outdated review and the scheduler (design §13.3-5/7/9)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.brain import knowledge, llm, scheduler, topics
from app.brain.schemas import Review, TopicPage
from app.brain.worker import Worker
from app.data_access import brain, brain_knowledge as kn, current_user, user_scope
from app.gateway.embeddings import vector_blob

NOW = datetime.now(timezone.utc)


def vec(*w):
    return vector_blob(list(w) + [0.0] * (1024 - len(w)))


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    monkeypatch.setattr(knowledge, "embed", lambda text: vec(1, 0.1))
    calls = []

    def fake(task, system, user, model, *, lane="realtime", timeout=None):
        calls.append({"task": task, "user": user, "lane": lane})
        return llm.LLMResult(value=answers[task](user), model="sonnet", tokens=1)
    answers = {}
    monkeypatch.setattr(topics.llm, "run", fake)
    with user_scope("u-" + uuid.uuid4().hex):
        brain.ensure_categories()
        yield calls, answers


def add(title, *, days_ago=0, topic="智能体", timeliness="evergreen", review_in=None, platform="web"):
    row, _ = brain.upsert_item(platform=platform, external_id=uuid.uuid4().hex,
                               collected_at=NOW - timedelta(days=days_ago))
    brain.update_item(row["id"], title=title, stage="done")
    insight = {"summary_zh": f"{title} 的摘要", "points": [f"{title} 的观点"], "timeliness": timeliness}
    if review_in is not None:
        insight["review_after"] = NOW + timedelta(days=review_in)
    brain.save_insight(row["id"], insight, model="m", prompt_version="v")
    brain.set_item_vector(row["id"], vec(1, 0.1))
    tid = knowledge.resolve_topics("ai", [{"name": topic}])
    existing = [t["id"] for t in brain.item_topics([row["id"]])[row["id"]]]
    kn.set_item_topics(row["id"], existing + tid)
    return row["id"]


def run_all():
    Worker(current_user(), kinds=("topic_page", "review")).drain()


def test_topic_page_full_then_incremental(owner):
    calls, answers = owner
    a, b = add("Agent 入门", days_ago=60), add("Agent 框架对比", days_ago=30)
    topic = kn.find_topic("智能体")
    answers["brain_topic_page"] = lambda user: TopicPage(
        one_liner="智能体是能自己调用工具的大模型应用",
        consensus=[{"text": "智能体需要工具调用", "sources": [1, 2, 9]}, {"text": "无出处", "sources": [7]}],
        timeline=[{"when": "2026-10", "text": "开始关注框架", "sources": [1]}])
    assert scheduler.queue_topic_pages() == 1
    run_all()
    page = kn.get_topic(topic["id"])
    assert page["page_stale"] == 0 and page["page_item_count"] == 2 and page["page_full_at"]
    stored = page["page"]
    assert stored["full"] and stored["consensus"] == [{"text": "智能体需要工具调用", "items": [b, a]}]
    assert stored["timeline"][0] == {"text": "开始关注框架", "items": [b], "when": "2026-10"}
    first = calls[-1]
    assert first["lane"] == "realtime" and "收藏于" in first["user"] and "<current_page>" not in first["user"]

    c = add("Agent 记忆机制")  # a third item joins: incremental update
    answers["brain_topic_page"] = lambda user: TopicPage(one_liner="更新后", consensus=[
        {"text": "记忆是智能体的关键", "sources": [1]}])
    scheduler.queue_topic_pages()
    run_all()
    second = calls[-1]["user"]
    assert "<current_page>" in second and "智能体需要工具调用" in second
    assert second.index("Agent 记忆机制") < second.index("Agent 框架对比")  # new item in detail first, cited ones brief
    assert kn.get_topic(topic["id"])["page"]["consensus"][0]["items"] == [c]
    assert kn.get_topic(topic["id"])["page"]["full"] is False


def test_topic_pages_use_the_realtime_quota_and_pick_up_stuck_jobs(owner):
    """Pages queued in the backlog lane kept losing its quota to deep reading: the nightly run
    moves them to the realtime lane and makes them due now."""
    from datetime import datetime, timedelta

    add("Agent 入门"), add("Agent 框架对比")
    tid = kn.find_topic("智能体")["id"]
    stuck = brain.enqueue_job("topic_page", lane="backlog", payload={"topic_id": tid},
                              run_after=datetime.utcnow() + timedelta(hours=20))
    assert scheduler.queue_topic_pages() == 1
    from app.data_access.brain import BrainJob
    from app.data_access.session import memory_session
    from sqlalchemy import select
    with memory_session() as session:
        rows = session.scalars(select(BrainJob).where(BrainJob.kind == "topic_page")).all()
        assert [(r.id, r.lane, r.priority) for r in rows] == [(stuck["id"], "realtime", -1)]  # moved, not duplicated
        assert rows[0].run_after <= datetime.utcnow() + timedelta(seconds=5)


def test_one_item_topic_gets_no_model_call(owner):
    calls, _ = owner
    lonely = add("孤单的一条", topic="冷门主题")
    tid = kn.find_topic("冷门主题")["id"]
    brain.enqueue_job("topic_page", lane="backlog", payload={"topic_id": tid})
    run_all()
    assert calls == [] and kn.get_topic(tid)["page_stale"] == 0 and lonely


def test_review_verdicts(owner):
    calls, answers = owner
    old = add("旧价格", days_ago=200, timeliness="time_sensitive", review_in=-1)
    new = add("新价格", days_ago=1)
    answers["brain_review"] = lambda user: Review(verdict="suspect", reason_zh="价格降了", newer=1)
    assert scheduler.queue_reviews() == 1
    run_all()
    row = brain.get_item(old)
    assert (row["outdated_status"], row["superseded_by"], row["outdated_reason"]) == ("suspect", new, "价格降了")
    assert "【较新内容】" in calls[-1]["user"] and "新价格" in calls[-1]["user"]

    topics.still_valid(old)  # the owner overrules it
    assert brain.get_item(old)["outdated_status"] == ""
    assert brain.get_insight(old)["review_after"] > NOW + timedelta(days=6)

    kn.set_review_after(old, NOW - timedelta(days=1))
    answers["brain_review"] = lambda user: Review(verdict="valid", reason_zh="没变")
    scheduler.queue_reviews()
    run_all()
    assert brain.get_item(old)["outdated_status"] == "" and brain.get_insight(old)["review_after"] > NOW


def test_review_without_newer_items_skips_the_model(owner):
    calls, _ = owner
    lone = add("没有后续", timeliness="time_sensitive", review_in=-1, topic="别的")
    scheduler.queue_reviews()
    run_all()
    assert calls == [] and brain.get_insight(lone)["review_after"] > NOW + timedelta(days=80)


def test_scheduler_runs_once_per_slot_and_catches_up(owner):
    ran = []
    task = scheduler.Task("nightly", hour=3, run=lambda: ran.append(1) or 1)
    weekly = scheduler.Task("weekly", hour=4, weekday=6, run=lambda: ran.append(7) or 1)
    tz = datetime.now().astimezone().tzinfo
    monday_2am = datetime(2026, 11, 30, 2, 0, tzinfo=tz)  # a Monday
    assert scheduler.tick(monday_2am, (task, weekly)) == ["nightly", "weekly"]  # first start: both run once
    assert scheduler.tick(monday_2am + timedelta(minutes=30), (task, weekly)) == []
    assert scheduler.tick(monday_2am + timedelta(hours=1, minutes=1), (task, weekly)) == ["nightly"]  # 03:01
    assert scheduler.tick(monday_2am + timedelta(hours=5), (task, weekly)) == []
    # asleep until Wednesday noon: one catch-up run, not two
    assert scheduler.tick(monday_2am + timedelta(days=2, hours=10), (task, weekly)) == ["nightly"]
    assert scheduler.tick(monday_2am + timedelta(days=6, hours=3), (task, weekly)) == ["nightly", "weekly"]  # Sun 05:00
    assert ran == [1, 7, 1, 1, 1, 7]


def test_a_page_with_too_many_entries_is_trimmed_not_rejected():
    # 2026-12-29: a timeline of 19 months for 12, twice in a row, paid for four times over
    point = {"text": "观点", "sources": list(range(1, 12))}
    page = TopicPage.model_validate({
        "one_liner": "x", "consensus": [point] * 11, "disputes": [point] * 7, "my_views": [point] * 7,
        "outdated": [point] * 9,
        "timeline": [{"when": f"2025-{m:02d}", "text": "变化", "sources": list(range(1, 12))} for m in range(1, 13)]
        + [{"when": f"2026-{m:02d}", "text": "变化", "sources": [1]} for m in range(1, 8)]})
    assert [len(getattr(page, s)) for s in topics.SECTIONS] == [10, 6, 12, 6, 6]
    assert page.consensus[0].sources == page.timeline[0].sources == [1, 2, 3, 4, 5, 6, 7, 8]
    assert (page.timeline[0].when, page.timeline[-1].when) == ("2025-08", "2026-07")  # the latest months stay


def _items(n, **extra):
    items = [{"id": i, "title": f"标题{i}", "stage": "done", **extra} for i in range(1, n + 1)]
    return items, {i["id"]: {"summary_zh": f"摘要{i['id']}。" + "长" * 100, "points": [f"观点{i['id']}。"]} for i in items}


def test_a_full_rewrite_gives_points_or_summary_never_both():
    items, insights = _items(100)
    items[90]["outdated_status"] = "suspect"
    insights[3]["points"] = []
    text, order = topics.build_page_request({"name": "主题"}, items, insights, full=True)
    blocks = text.split("<source>\n")[1].split("\n\n")
    assert len(order) == len(blocks) == topics.FULL_POINTS + topics.FULL_SUMMARY + topics.FULL_BRIEF
    assert "观点1。" in blocks[0] and "摘要1。" not in blocks[0]
    assert "摘要3。" in blocks[2]  # no points: its summary instead
    assert "长" * 100 in blocks[20] and "观点21。" not in blocks[20]
    assert "长" * 100 not in blocks[60]
    assert order[60] == 91 and "可能已过时" in blocks[60]  # an old outdated item goes before other old ones


def test_an_update_gives_a_cited_outdated_item_in_one_line():
    items, insights = _items(3, outdated_status="suspect", outdated_reason="有新版本")
    page = {"one_liner": "x", "outdated": [{"text": "旧", "items": [2]}]}
    text, order = topics.build_page_request({"name": "主题", "page": page}, items, insights, full=False)
    assert order == [1, 3, 2]  # 1 and 3 are not on the page yet
    last = text.split("\n\n")[-1]
    assert "有新版本" in last and "观点2。" not in last
