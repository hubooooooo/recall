"""Drafts from the owner's collection, and the phase-5 endpoints (design §13.6-7/8)."""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.brain import knowledge, llm, outputs, retrieval
from app.brain.schemas import Draft
from app.brain.worker import Worker
from app.data_access import brain, brain_knowledge as kn, brain_output as store, brain_search, current_user, user_scope
from app.gateway.embeddings import vector_blob

NOW = datetime.now(timezone.utc)


def distinct(text):
    out = [0.0] * 1024
    out[int(hashlib.md5(text.encode()).hexdigest(), 16) % 1024] = 1.0
    return vector_blob(out)


@pytest.fixture
def model(monkeypatch):
    calls, answers = [], {}

    def fake(task, system, user, response_model, *, lane="realtime", timeout=None):
        calls.append({"task": task, "system": system, "user": user, "lane": lane, "timeout": timeout})
        if "brain_output" not in answers:
            raise llm.BrainLLMError("quota")
        return llm.LLMResult(value=answers["brain_output"](user), model="sonnet", tokens=1)

    monkeypatch.setattr(outputs.llm, "run", fake)
    monkeypatch.setattr(knowledge, "embed", distinct)
    monkeypatch.setattr(retrieval, "_query_vector", lambda q: None)  # full-text search only
    return calls, answers


@pytest.fixture
def owner(model):
    db.init_db()
    with user_scope("u-" + uuid.uuid4().hex):
        brain.ensure_categories()
        yield model


def add(title, *, days_ago=0, origin="collected", topic="写作", depth="deep"):
    row, _ = brain.upsert_item(platform="bilibili", external_id=uuid.uuid4().hex,
                               canonical_url=f"https://www.bilibili.com/video/{uuid.uuid4().hex[:8]}",
                               collected_at=NOW - timedelta(days=days_ago))
    if depth == "coarse":
        brain.update_item(row["id"], title=title, stage="coarse", depth="coarse")
        brain_search.index_item(row["id"], title, "")
        brain.replace_chunks(row["id"], [{"seq": 0, "text": f"{title}：只有简介", "t_start": None, "t_end": None,
                                          "embedding": None}])
        return row["id"]
    brain.update_item(row["id"], title=title, stage="done", origin=origin, category_code="edu")
    brain.save_insight(row["id"], {"summary_zh": f"{title} 的摘要", "points": [f"{title} 的观点"]},
                       model="m", prompt_version="v")
    brain_search.index_item(row["id"], title, f"{title} 的摘要")
    tid = knowledge.resolve_topics("edu", [{"name": topic}])
    kn.set_item_topics(row["id"], tid)
    return row["id"]


def drain():
    Worker(current_user(), kinds=("output",)).drain()


def test_requests_are_checked_before_anything_runs(owner):
    for bad in (dict(kind="poem"), dict(kind="write"), dict(kind="write", form="诗歌", request="x"),
                dict(kind="think", topic_id=None), dict(kind="review", period_days=30),
                dict(kind="course", topic_id=999999)):
        with pytest.raises(outputs.OutputError):
            outputs.start(**bad)
    assert brain.job_counts() == {}


def test_topic_article_with_checked_citations(owner):
    calls, answers = owner
    a, b = add("如何每天写作", days_ago=10), add("写作的复利", days_ago=5)
    add("我的写作心得", origin="my_view")
    topic = kn.find_topic("写作")
    kn.save_topic_page(topic["id"], {"one_liner": "写作是复利", "consensus": [{"text": "每天写", "items": [a]}]},
                       item_count=3, full=True)
    answers["brain_output"] = lambda user: Draft(title="每天写作的复利", body_md="## 为什么\n写作有复利 [2]，要每天写 [1][7]。")
    out = outputs.start(kind="write", form="公众号文章", topic_id=topic["id"])
    assert out["status"] == "generating"
    drain()
    call = calls[0]
    assert call["task"] == "brain_output" and call["lane"] == "realtime" and call["timeout"] == outputs.TIMEOUT_S
    assert "公众号文章" in call["system"] and "形式：公众号文章" in call["user"] and "主题：写作" in call["user"]
    assert "<topic_page>" in call["user"] and "我的观点" in call["user"]
    done = store.get_output(out["id"])
    assert done["status"] == "draft" and done["title"] == "每天写作的复利"
    assert done["body"] == "## 为什么\n写作有复利 [2]，要每天写 [1]。"  # [7] is not a source
    assert len(done["sources"]) == 3 and done["prompt_version"] == "brain.output_write/v1"
    view = outputs.view(done)
    assert [c["n"] for c in view["citations"]] == [1, 2]
    assert view["citations"][0]["url"].startswith("https://www.bilibili.com/video/")


def test_revision_keeps_the_same_sources_and_numbers(owner):
    calls, answers = owner
    add("课程素材一")
    add("课程素材二")
    topic = kn.find_topic("写作")
    answers["brain_output"] = lambda user: Draft(title="课件", body_md="第一页 [1]")
    out = outputs.start(kind="course", form="课件提纲", topic_id=topic["id"])
    drain()
    first = store.get_output(out["id"])
    add("后来加的素材")  # a new item must not shift the numbers of a revision
    outputs.revise(out["id"], "多举例子")
    drain()
    call = calls[-1]["user"]
    assert "<current_draft>" in call and "第一页 [1]" in call and "- 多举例子" in call
    assert "后来加的素材" not in call
    again = store.get_output(out["id"])
    assert again["sources"] == first["sources"] and again["feedback"] == ["多举例子"]


def test_think_lists_tensions_and_searches_the_question(owner):
    calls, answers = owner
    a, b = add("全职创业的好处"), add("全职创业的风险")
    brain.save_links(a, [{"dst_item_id": b, "relation": "contradicts", "strength": 0.9, "rationale_zh": "结论相反"}])
    answers["brain_output"] = lambda user: Draft(title="要不要全职创业", body_md="## 矛盾\n[1] 和 [2] 说法相反")
    outputs.start(kind="think", form="决策讨论", request="全职创业")
    drain()
    user = calls[0]["user"]
    assert "<tensions>" in user and "和它观点矛盾" in user and "结论相反" in user


def test_review_is_time_ordered_with_monthly_stats(owner):
    calls, answers = owner
    add("去年的看法", days_ago=300, origin="my_view")
    add("上个月的收藏", days_ago=40, topic="智能体")
    add("这周的收藏", days_ago=1, topic="智能体")
    add("太久以前", days_ago=500)
    answers["brain_output"] = lambda user: Draft(title="一年复盘", body_md="从写作转向智能体 [1][3]")
    outputs.start(kind="review", period_days=365)
    drain()
    user = calls[0]["user"]
    assert "<stats>" in user and "智能体" in user and "太久以前" not in user
    assert user.index("去年的看法") < user.index("上个月的收藏") < user.index("这周的收藏")


def test_coarse_items_are_labelled_unread(owner):
    calls, answers = owner
    add("精读过的写作方法")
    add("没精读的写作课", depth="coarse")
    answers["brain_output"] = lambda user: Draft(title="t", body_md="b [1]")
    outputs.start(kind="write", request="写作")
    drain()
    assert "只有标题和简介，还没精读" in calls[0]["user"]


def test_failures_end_the_wait_with_a_message(owner):
    calls, answers = owner
    add("素材")
    out = outputs.start(kind="write", topic_id=kn.find_topic("写作")["id"])
    drain()  # no answer configured: the fake raises a quota error
    failed = store.get_output(out["id"])
    assert failed["status"] == "failed" and "额度" in failed["error"]
    empty = outputs.start(kind="write", request="完全不相关的东西 zzz")
    drain()
    assert "素材" in store.get_output(empty["id"])["error"]


# ---------------------------------------------------------------- endpoints

@pytest.fixture
def api_owner(monkeypatch, auth, model):
    db.init_db()
    uid = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", uid)
    with user_scope(uid):
        brain.ensure_categories()
    return uid


def test_output_endpoints(client, auth, api_owner, model):
    calls, answers = model
    headers = auth(api_owner)
    with user_scope(api_owner):
        add("素材一")
        topic_id = kn.find_topic("写作")["id"]
    options = client.get("/api/brain/outputs/options", headers=headers).json()["data"]
    assert [k["code"] for k in options["kinds"]] == ["write", "course", "think", "review"]
    assert options["topics"][0]["id"] == topic_id
    bad = client.post("/api/brain/outputs", json={"kind": "think"}, headers=headers)
    assert bad.status_code == 400 and bad.json()["detail"]["message"] == "写下你要想的问题"
    created = client.post("/api/brain/outputs", json={"kind": "write", "form": "小红书笔记", "topic_id": topic_id},
                          headers=headers).json()["data"]
    out_id = created["id"]
    assert created["status"] == "generating" and created["kind_name"] == "写内容"
    assert client.post(f"/api/brain/outputs/{out_id}/final", headers=headers).status_code == 409
    answers["brain_output"] = lambda user: Draft(title="笔记", body_md="内容 [1]")
    with user_scope(api_owner):
        drain()
    detail = client.get(f"/api/brain/outputs/{out_id}", headers=headers).json()["data"]
    assert detail["status"] == "draft" and detail["citations"][0]["title"] == "素材一"
    edited = client.patch(f"/api/brain/outputs/{out_id}", json={"body": "改过的 [1]"}, headers=headers).json()["data"]
    assert edited["body"] == "改过的 [1]"
    final = client.post(f"/api/brain/outputs/{out_id}/final", headers=headers).json()["data"]
    assert final["status"] == "final" and final["finalized_at"]
    listed = client.get("/api/brain/outputs", headers=headers).json()["data"]
    assert listed[0]["id"] == out_id and "body" not in listed[0]
    assert client.delete(f"/api/brain/outputs/{out_id}", headers=headers).json()["data"] == {"deleted": True}
    assert client.get(f"/api/brain/outputs/{out_id}", headers=headers).status_code == 404
    assert client.get("/api/brain/outputs", headers=auth("someone-else")).status_code == 403


def test_digest_action_and_settings_endpoints(client, auth, api_owner):
    from app.data_access import brain_wake as wake

    headers = auth(api_owner)
    with user_scope(api_owner):
        item = add("有行动的")
        brain.save_insight(item, {"summary_zh": "摘要", "actions": ["写一篇总结", "再想想"]}, model="m", prompt_version="v")
        daily = wake.save_digest("daily", "2026-11-30", "今天的标题", {"headline": "今天的标题", "picks": []})
        weekly = wake.save_digest("weekly", "2026-W48", "本周", {"headline": "本周", "gains": []})
        wake.add_proposal("rename", "edu", {"topic": 1, "old_name": "a", "name": "b"}, "理由")
    listing = client.get("/api/brain/digests", headers=headers).json()["data"]
    assert {d["id"] for d in listing} == {daily["id"], weekly["id"]} and all("payload" not in d for d in listing)
    detail = client.get(f"/api/brain/digests/{weekly['id']}", headers=headers).json()["data"]
    assert detail["headline"] == "本周" and detail["proposals"][0]["category"] == "教育与内容创作"
    queued = client.post("/api/brain/digests", json={"kind": "daily"}, headers=headers).json()["data"]
    assert queued["queued"] is True

    assert client.get("/api/brain/actions", headers=headers).json()["data"] == {"actions": [], "counts": {"open": 0}}
    for _ in range(2):  # a double click adds one
        added = client.post(f"/api/brain/items/{item}/actions", json={"text": "写一篇总结"}, headers=headers)
        assert added.status_code == 200 and added.json()["data"]["status"] == "open"
    assert client.get(f"/api/brain/items/{item}", headers=headers).json()["data"]["actions"] == [
        {"text": "写一篇总结", "status": "open"}, {"text": "再想想", "status": ""}]
    for path, text, code in ((item, "收藏里没有的事", 404), (10 ** 9, "写一篇总结", 404), (item, "", 422)):
        assert client.post(f"/api/brain/items/{path}/actions", json={"text": text}, headers=headers).status_code == code
    assert client.post(f"/api/brain/items/{item}/actions", json={"text": "再想想"},
                       headers=auth("someone-else")).status_code == 403
    data = client.get("/api/brain/actions", headers=headers).json()["data"]
    [action] = data["actions"]
    assert action["text"] == "写一篇总结" and action["item"]["title"] == "有行动的" and data["counts"]["open"] == 1
    done = client.post(f"/api/brain/actions/{action['id']}", json={"decision": "done"}, headers=headers).json()["data"]
    assert done["status"] == "done"
    assert client.get("/api/brain/actions?status=done", headers=headers).json()["data"]["actions"][0]["id"] == action["id"]
    assert client.post(f"/api/brain/actions/{action['id']}", json={"decision": "maybe"}, headers=headers).status_code == 422

    settings = client.get("/api/brain/settings/push", headers=headers).json()["data"]
    assert settings["weekly"] == {"enabled": True, "weekday": 6, "hour": 20}
    changed = client.patch("/api/brain/settings/push", json={"weekly": {"hour": 9}}, headers=headers).json()["data"]
    assert changed["weekly"]["hour"] == 9
    bad = client.patch("/api/brain/settings/push", json={"weekly": {"hour": 30}}, headers=headers)
    assert bad.status_code == 400 and "0–23" in bad.json()["detail"]["message"]

    [proposal] = client.get("/api/brain/proposals", headers=headers).json()["data"]
    gone = client.post(f"/api/brain/proposals/{proposal['id']}", json={"decision": "apply"}, headers=headers)
    assert gone.status_code == 409 and gone.json()["detail"]["message"] == "主题已经不存在了"


def test_a_busy_model_keeps_the_draft_waiting_until_the_last_attempt(owner, monkeypatch):
    calls, answers = owner
    add("素材")
    out = outputs.start(kind="write", topic_id=kn.find_topic("写作")["id"])

    def busy(*a, **k):
        raise llm.BrainLLMError("failed", "busy")
    monkeypatch.setattr(outputs.llm, "run", busy)
    with pytest.raises(llm.BrainLLMError):
        outputs.output_job({"payload": {"output_id": out["id"]}, "attempts": 1, "max_attempts": 6})
    assert store.get_output(out["id"])["status"] == "generating"
    outputs.output_job({"payload": {"output_id": out["id"]}, "attempts": 6, "max_attempts": 6})
    assert store.get_output(out["id"])["status"] == "failed"
    assert brain.job_counts()["output"]["queued"] == 1 and outputs.MAX_ATTEMPTS == 6

    def all_slots_taken(*a, **k):
        raise llm.BrainLLMError("busy", "claude-cli-sonnet:busy: concurrency")
    monkeypatch.setattr(outputs.llm, "run", all_slots_taken)
    again = outputs.start(kind="write", topic_id=kn.find_topic("写作")["id"])
    with pytest.raises(llm.BrainLLMError):  # even on the last attempt: busy is waited for, not a failure
        outputs.output_job({"payload": {"output_id": again["id"]}, "attempts": 6, "max_attempts": 6})
    assert store.get_output(again["id"])["status"] == "generating"
