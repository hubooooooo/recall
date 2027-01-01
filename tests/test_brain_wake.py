"""Phase 5 pushes: daily digest, weekly summary, action reminders, topic clean-up and
the push schedule (design §13.6-2…6)."""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.brain import actions, digest, knowledge, llm, notify, organize, prefs, scheduler
from app.brain.schemas import DailyDigest, DailyPick, PagePoint, TopicCleanup, TopicMerge, TopicRename, WeeklySummary
from app.brain.worker import Worker
from app.data_access import brain, brain_knowledge as kn, brain_wake as wake, current_user, user_scope
from app.gateway.embeddings import vector_blob

NOW = datetime.now(timezone.utc)


def vec(*w):
    return vector_blob(list(w) + [0.0] * (1024 - len(w)))


def distinct(text):
    """A different direction for every text, so topics never merge by accident."""
    out = [0.0] * 1024
    out[int(hashlib.md5(text.encode()).hexdigest(), 16) % 1024] = 1.0
    return vector_blob(out)


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    monkeypatch.setattr(knowledge, "embed", distinct)
    calls, answers, sent = [], {}, []

    def fake(task, system, user, model, *, lane="realtime", timeout=None):
        calls.append({"task": task, "user": user, "lane": lane})
        if task not in answers:
            raise llm.BrainLLMError("not_configured")
        return llm.LLMResult(value=answers[task](user), model="sonnet", tokens=1)

    for module in (digest, organize):
        monkeypatch.setattr(module.llm, "run", fake)
    monkeypatch.setattr(notify, "send", lambda kind, title, body="", url="": sent.append(
        {"kind": kind, "title": title, "body": body, "url": url}) or {"delivered": 1, "error": ""})
    with user_scope("u-" + uuid.uuid4().hex):
        brain.ensure_categories()
        yield calls, answers, sent


def add(title, *, days_ago=0, platform="web", origin="collected", via="share", topic=None, actions_=None):
    row, _ = brain.upsert_item(platform=platform, external_id=uuid.uuid4().hex, via=via,
                               collected_at=NOW - timedelta(days=days_ago))
    brain.update_item(row["id"], title=title, stage="done", origin=origin, category_code="ai")
    brain.save_insight(row["id"], {"summary_zh": f"{title} 的摘要", "points": [f"{title} 的观点"],
                                   "actions": actions_ or []}, model="m", prompt_version="v")
    if topic:
        tid = knowledge.resolve_topics("ai", [{"name": topic}])
        kn.set_item_topics(row["id"], tid)
    return row["id"]


def link(src, dst, relation="supports", strength=0.5, rationale="理由"):
    brain.save_links(src, [*[{"dst_item_id": l["dst_item_id"], "relation": l["relation"], "strength": l["strength"],
                              "rationale_zh": l["rationale_zh"]} for l in brain.links_for(src) if l["src_item_id"] == src],
                           {"dst_item_id": dst, "relation": relation, "strength": strength, "rationale_zh": rationale}])


def run_all(kinds=("digest", "remind", "organize")):
    Worker(current_user(), kinds=kinds).drain()


# ---------------------------------------------------------------- daily digest

def test_scores_prefer_contradictions_across_platforms_and_time(owner):
    old_bili = add("旧 B 站视频", days_ago=200, platform="bilibili")
    new_x = add("新推文", platform="x")
    same_a, same_b = add("A", platform="web"), add("B", platform="web")
    items = brain.get_items([old_bili, new_x, same_a, same_b])
    high = digest.score({"relation": "contradicts", "strength": 0.8}, items[new_x], items[old_bili])
    low = digest.score({"relation": "same_concept", "strength": 0.8}, items[same_a], items[same_b])
    assert high == pytest.approx(1.0 * 0.6 + 0.8 * 0.4 + 0.15 + 0.1)
    assert low == pytest.approx(0.4 * 0.6 + 0.8 * 0.4)


def test_daily_digest_uses_the_models_picks_and_marks_every_link(owner):
    calls, answers, sent = owner
    a, b, c, d = add("新观点"), add("旧观点", days_ago=100, platform="bilibili"), add("同概念 1"), add("同概念 2")
    link(a, b, "contradicts", 0.9, "新内容反驳了旧说法")
    link(c, d, "same_concept", 0.3)
    answers["brain_digest"] = lambda user: DailyDigest(headline="关于 X 你的看法被挑战了", picks=[
        DailyPick(candidate=1, note_zh="半年前的结论被推翻"), DailyPick(candidate=9, note_zh="不存在的编号")])
    brain.enqueue_job("digest", payload={"kind": "daily", "period": "2026-11-30"})
    run_all()
    assert "[1] 观点矛盾" in calls[0]["user"] and calls[0]["lane"] == "realtime"
    [daily] = wake.list_digests("daily")
    full = wake.get_digest(daily["id"])["payload"]
    assert full["headline"] == "关于 X 你的看法被挑战了"
    assert [(p["src"]["id"], p["dst"]["id"], p["note"]) for p in full["picks"]] == [(a, b, "半年前的结论被推翻")]
    assert full["candidates"] == 2
    assert sent[0]["kind"] == "daily_digest" and sent[0]["title"] == "今日新关联：关于 X 你的看法被挑战了"
    assert sent[0]["url"] == f"/brain#/digest/{daily['id']}"
    assert wake.undigested_links(since=NOW - timedelta(days=3)) == []  # nothing shown twice


def test_daily_digest_without_a_model_sends_the_best_scored_links(owner):
    calls, answers, sent = owner
    ids = [add(f"内容 {n}") for n in range(5)]
    link(ids[0], ids[1], "contradicts", 0.9, "矛盾的理由")
    link(ids[2], ids[3], "same_concept", 0.2)
    link(ids[3], ids[4], "supports", 0.5)
    payload = digest.build_daily()
    assert [p["relation"] for p in payload["picks"]] == ["contradicts", "supports", "same_concept"]
    assert payload["picks"][0]["note"] == "矛盾的理由" and payload["headline"] == "今天发现 3 条新关联"


def test_digest_items_carry_the_outdated_mark(owner):
    old, new = add("旧结论", days_ago=100, platform="bilibili"), add("新结论")
    link(new, old, "updates", 0.9, "新版本推翻了旧结论")
    brain.update_item(old, outdated_status="suspected", outdated_reason="有更新的版本")
    pick = digest.build_daily()["picks"][0]
    assert pick["dst"]["outdated"] is True and pick["src"]["outdated"] is False


def test_no_new_links_no_daily_push_but_a_manual_digest_says_so(owner):
    calls, answers, sent = owner
    add("孤立的内容")
    assert digest.daily(period="2026-11-30", push=True) is None and sent == [] and calls == []
    manual = digest.daily(period="2026-11-30", push=False)
    assert manual["title"] == "今天还没有新关联" and sent == []


def test_links_older_than_three_days_or_to_unfinished_items_are_skipped(owner):
    a, b, c = add("A"), add("B"), add("C")
    link(a, b)
    link(a, c)
    brain.update_item(c, stage="linking")
    assert [l["dst_item_id"] for l in wake.undigested_links(since=NOW - timedelta(days=3))] == [b]
    later = datetime.now(timezone.utc) + timedelta(minutes=1)  # NOW is when the suite began, minutes ago on CI
    assert wake.undigested_links(since=later) == []


# ---------------------------------------------------------------- weekly summary

def test_weekly_summary_validates_sources_and_queues_topic_cleanup(owner):
    calls, answers, sent = owner
    mine = add("我的帖子", origin="my_view", platform="x", topic="智能体")
    saved = add("本周收藏", topic="智能体")
    imported = add("旧收藏精读", via="import", days_ago=400, topic="提示词")
    add("第三个主题", topic="向量检索")
    link(saved, imported, "updates", 0.8, "新版本出来了")
    action = wake.list_actions()  # no actions yet
    assert action == []

    def answer(user):
        assert "<changes>" in user and "更新了旧内容" in user
        return WeeklySummary(headline="这周主要在看智能体", gains=[
            PagePoint(text="智能体要从小任务做起", sources=[1, 2]), PagePoint(text="没有出处", sources=[99])],
            changes=[PagePoint(text="旧做法过时了", sources=[3])], next_week=["试一个小智能体"])
    answers["brain_weekly"] = answer
    brain.enqueue_job("digest", payload={"kind": "weekly", "period": "2026-W48"})
    run_all(kinds=("digest",))
    [weekly] = wake.list_digests("weekly")
    payload = wake.get_digest(weekly["id"])["payload"]
    assert payload["headline"] == "这周主要在看智能体"
    assert [p["text"] for p in payload["gains"]] == ["智能体要从小任务做起"]
    assert payload["changes"][0]["text"] == "旧做法过时了"
    assert payload["next_week"] == ["试一个小智能体"]
    stats = payload["stats"]
    assert stats["saved"] == 3 and stats["read"] == 4 and stats["deep_read_imports"] == 1 and stats["my_views"] == 1
    assert stats["relations"] == {"updates": 1}
    assert set(payload["items"]) == {str(i) for p in payload["gains"] + payload["changes"] for i in p["items"]}
    assert sent[0]["kind"] == "weekly_digest" and sent[0]["title"].startswith("本周总结：")
    assert brain.job_counts()["organize"] == {"queued": 1}  # the ai category has three topics
    assert mine in {i for p in payload["gains"] for i in p["items"]}


def test_quiet_week_sends_nothing(owner):
    calls, answers, sent = owner
    add("很久以前的", days_ago=30)
    brain.enqueue_job("digest", payload={"kind": "weekly", "period": "2026-W48"})
    # the insight was written now, so make the window start later to see a quiet week
    assert digest.build_weekly(now=NOW + timedelta(days=8)) is None


def test_weekly_without_a_model_lists_what_was_read(owner):
    calls, answers, sent = owner
    add("读完的一条")
    payload = digest.build_weekly()
    assert payload["gains"][0]["text"] == "读完的一条 的摘要" and payload["headline"].startswith("本周收藏 1 条")


# ---------------------------------------------------------------- push schedule

def test_push_settings_defaults_and_validation(owner):
    assert prefs.push()["daily"] == {"enabled": True, "hour": 21}
    prefs.update_push({"daily": {"hour": 8}, "actions": {"weekdays": [5, 1, 1]}})
    assert prefs.push()["daily"]["hour"] == 8 and prefs.push()["actions"]["weekdays"] == [1, 5]
    for bad in ({"daily": {"hour": 24}}, {"weekly": {"weekday": 7}}, {"actions": {"weekdays": []}},
                {"daily": {"weekday": 1}}, {"monthly": {}}):
        with pytest.raises(ValueError):
            prefs.update_push(bad)


def test_push_tasks_start_counting_on_first_check_and_follow_the_settings(owner):
    local = datetime(2026, 12, 2, 22, 0).astimezone()  # a Wednesday, 22:00 local
    tasks = tuple(t for t in scheduler.TASKS if t.key in ("daily_digest", "weekly_digest", "action_reminders"))
    assert scheduler.tick(local, tasks) == []  # first check: no catch-up of the whole history
    assert brain.job_counts() == {}
    assert scheduler.tick(local + timedelta(hours=23), tasks) == ["daily_digest"]  # Thursday 21:00
    assert scheduler.tick(local + timedelta(hours=23, minutes=5), tasks) == []
    prefs.update_push({"daily": {"enabled": False}})
    assert scheduler.tick(local + timedelta(days=2, hours=15), tasks) == ["action_reminders"]  # Saturday 13:00
    assert brain.job_counts()["remind"] == {"queued": 1}
    assert scheduler.tick(local + timedelta(days=4, hours=-1), tasks) == ["weekly_digest"]  # Sunday 21:00


def test_task_with_several_weekdays_finds_the_latest_slot():
    task = scheduler.Task("x", hour=12, weekdays=(2, 5), run=lambda: 0)
    wed_9 = datetime(2026, 12, 2, 9, 0)
    assert task.last_slot(wed_9) == datetime(2026, 11, 28, 12, 0)  # the Saturday before
    assert task.last_slot(datetime(2026, 12, 2, 13, 0)) == datetime(2026, 12, 2, 12, 0)


# ---------------------------------------------------------------- actions

def test_adding_a_suggestion_twice_keeps_one_todo_and_its_status(owner):
    item = add("写作课", actions_=["每天写 100 字", "试用一个工具"])
    assert actions.for_item(item, ["每天写 100 字", "试用一个工具"]) == [
        {"text": "每天写 100 字", "status": ""}, {"text": "试用一个工具", "status": ""}]
    first = actions.add(item, "每天写 100 字", now=NOW)
    again = actions.add(item, "每天写 100 字", now=NOW + timedelta(days=2))
    assert again == first and first["status"] == "open"  # the reminder does not move either
    actions.decide(first["id"], "done", now=NOW)
    assert actions.add(item, "每天写 100 字", now=NOW)["status"] == "done"
    assert actions.for_item(item, ["每天写 100 字", "试用一个工具"])[0]["status"] == "done"
    assert wake.action_counts(since=NOW - timedelta(days=1)) == {"open": 0, "done": 1, "dropped": 0, "created": 1}
    assert actions.add(item, "收藏里没有的事") is None and actions.add(10 ** 9, "每天写 100 字") is None
    assert len(wake.item_actions(item)) == 1


def test_a_dropped_todo_added_again_starts_over(owner):
    _, _, sent = owner
    item = add("写作课", actions_=["每天写 100 字"])
    todo = actions.add(item, "每天写 100 字", now=NOW)
    assert actions.remind(now=NOW + timedelta(days=3)) == 1 and actions.remind(now=NOW + timedelta(days=10)) == 1
    actions.decide(todo["id"], "dropped", now=NOW + timedelta(days=11))
    back = actions.add(item, "每天写 100 字", now=NOW + timedelta(days=20))
    assert (back["id"], back["status"], back["reminded"], back["done_at"]) == (todo["id"], "open", 0, None)
    assert actions.remind(now=NOW + timedelta(days=22)) == 0
    assert actions.remind(now=NOW + timedelta(days=23)) == 1 and actions.remind(now=NOW + timedelta(days=30)) == 1
    assert actions.remind(now=NOW + timedelta(days=60)) == 0 and len(sent) == 4


def test_long_suggestions_match_their_stored_todo(owner):
    text = " " + "很长的一件事" * 100
    item = add("长", actions_=[text])
    assert actions.add(item, text)["id"] == actions.add(item, text)["id"]
    assert actions.for_item(item, [text]) == [{"text": text, "status": "open"}]


def test_todos_from_old_imports_are_reminded_and_the_last_added_comes_first(owner):
    _, _, sent = owner
    new = add("新收藏", actions_=["早加的"])
    old = add("旧收藏", days_ago=900, via="import", actions_=["后加的"])
    actions.add(new, "早加的", now=NOW)
    actions.add(old, "后加的", now=NOW + timedelta(minutes=1))
    assert [a["text"] for a in wake.list_actions()] == ["后加的", "早加的"]
    assert actions.remind(now=NOW + timedelta(days=2)) == 0
    assert actions.remind(now=NOW + timedelta(days=4)) == 2 and sent[0]["body"] == "后加的；早加的"


def test_reminders_three_at_a_time_twice_each_week_apart(owner):
    _, _, sent = owner
    for n in range(4):
        actions.add(add(f"内容 {n}", actions_=[f"行动 {n}"]), f"行动 {n}", now=NOW - timedelta(minutes=n))
    outdated = add("过时的", actions_=["过时内容的行动"])
    actions.add(outdated, "过时内容的行动", now=NOW)
    brain.update_item(outdated, outdated_status="superseded")
    assert actions.remind(now=NOW + timedelta(days=1)) == 0  # first reminder after three days
    assert actions.remind(now=NOW + timedelta(days=3)) == 3
    assert sent[0]["body"] == "行动 0；行动 1；行动 2" and sent[0]["url"] == "/brain#/actions"
    assert actions.remind(now=NOW + timedelta(days=4)) == 1  # the fourth, last added first
    assert actions.remind(now=NOW + timedelta(days=10)) == 3  # second reminder for the first three
    assert actions.remind(now=NOW + timedelta(days=11)) == 1
    assert actions.remind(now=NOW + timedelta(days=30)) == 0  # two reminders each, then only on the page
    later = wake.list_actions()[-1]
    actions.decide(later["id"], "later", now=NOW + timedelta(days=30))
    assert actions.remind(now=NOW + timedelta(days=37)) == 1


def test_reading_an_item_and_starting_up_leave_the_todos_alone(owner, monkeypatch):
    from app.brain.pipeline import stages
    from app.brain.schemas import Insight, Topic

    row, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
    brain.save_content(row["id"], body_text="这是一段足够长的正文内容，讲怎么每天写作。" * 3)

    def read(*texts):
        monkeypatch.setattr(stages.llm, "run", lambda *a, **k: llm.LLMResult(value=Insight(
            summary_zh="摘要", points=["观点"], actions=list(texts), category="growth", topics=[Topic(name="写作")]),
            model="m", tokens=1))
        stages.understand({"item_id": row["id"], "lane": "realtime"})

    read("每天写作", "找个搭档", "读一本书")
    assert brain.get_insight(row["id"])["actions"] == ["每天写作", "找个搭档", "读一本书"]
    Worker(current_user()).prepare()
    assert wake.item_actions(row["id"]) == []
    todos = {text: actions.add(row["id"], text, now=NOW) for text in ("每天写作", "找个搭档", "读一本书")}
    actions.decide(todos["找个搭档"]["id"], "done", now=NOW)
    actions.decide(todos["读一本书"]["id"], "dropped", now=NOW)
    before = wake.item_actions(row["id"])
    read("读一本书", "换一种说法")  # read again: other words, and one the owner dropped
    Worker(current_user()).prepare()
    assert wake.item_actions(row["id"]) == before
    assert actions.for_item(row["id"], ["读一本书", "换一种说法"]) == [
        {"text": "读一本书", "status": "dropped"}, {"text": "换一种说法", "status": ""}]


# ---------------------------------------------------------------- topic clean-up

def test_cleanup_suggestions_are_validated_and_applied_only_when_accepted(owner):
    calls, answers, sent = owner
    for name in ("智能体", "AI 智能体", "提示词", "向量库"):
        add(f"{name} 的内容", topic=name)
    topics = kn.topics_in_category("ai")
    number = {t["name"]: n for n, t in enumerate(topics, 1)}
    answers["brain_organize"] = lambda user: TopicCleanup(merges=[
        TopicMerge(source=number["AI 智能体"], target=number["智能体"], reason_zh="重复"),
        TopicMerge(source=number["智能体"], target=number["提示词"], reason_zh="同一主题出现两次"),
        TopicMerge(source=1, target=1, reason_zh="自己"),
    ], renames=[TopicRename(topic=number["向量库"], name="向量检索", reason_zh="更准确"),
                TopicRename(topic=number["提示词"], name="智能体", reason_zh="重名"),
                TopicRename(topic=number["AI 智能体"], name="新名字", reason_zh="已被合并")])
    assert organize.queue() == 1
    run_all(kinds=("organize",))
    assert calls[0]["lane"] == "backlog" and "<topics>" in calls[0]["user"]
    pending = wake.list_proposals()
    assert [(p["kind"], p["payload"].get("from_name") or p["payload"].get("old_name")) for p in pending] == [
        ("merge", "AI 智能体"), ("rename", "向量库")]
    assert kn.find_topic("AI 智能体") is not None  # nothing changes before the owner decides

    merge, rename = pending
    organize.apply(merge["id"])
    assert kn.find_topic("AI 智能体") is None
    target = kn.find_topic("智能体")
    assert target["item_count"] == 2 and target["page_stale"] == 1
    organize.dismiss(rename["id"])
    with pytest.raises(ValueError):
        organize.apply(rename["id"])

    run_all_again = organize.validate(TopicCleanup(renames=[TopicRename(topic=3, name="向量检索", reason_zh="再提一次")]),
                                      kn.topics_in_category("ai"),
                                      dismissed={organize.signature(p["kind"], p["payload"]) for p in wake.list_proposals("dismissed")})
    assert all(s["payload"].get("name") != "向量检索" or s["payload"]["topic"] != rename["payload"]["topic"]
               for s in run_all_again)


def test_rename_refuses_an_existing_name(owner):
    a, b = add("一", topic="主题一"), add("二", topic="主题二")
    with pytest.raises(ValueError):
        kn.rename_topic(kn.find_topic("主题一")["id"], "主题二")
    renamed = kn.rename_topic(kn.find_topic("主题一")["id"], "新主题", "说明")
    assert renamed["name"] == "新主题" and renamed["page_stale"] == 1


def test_a_busy_model_is_retried_before_the_digest_falls_back(owner, monkeypatch):
    calls, answers, sent = owner
    a, b = add("新"), add("旧")
    link(a, b, "contradicts", 0.9, "理由")

    def busy(user):
        raise llm.BrainLLMError("failed", "claude-cli-sonnet:busy: concurrency")
    answers["brain_digest"] = busy
    with pytest.raises(llm.BrainLLMError):
        digest.digest_job({"payload": {"kind": "daily", "period": "p"}, "attempts": 1, "max_attempts": 6})
    assert sent == [] and wake.list_digests() == []

    def all_slots_taken(user):
        raise llm.BrainLLMError("busy", "claude-cli-sonnet:busy: concurrency")
    answers["brain_digest"] = all_slots_taken
    with pytest.raises(llm.BrainLLMError):  # busy is waited for even on the last attempt
        digest.digest_job({"payload": {"kind": "daily", "period": "p"}, "attempts": 6, "max_attempts": 6})
    assert sent == []
    answers["brain_digest"] = busy
    digest.digest_job({"payload": {"kind": "daily", "period": "p"}, "attempts": 6, "max_attempts": 6})
    assert sent[0]["kind"] == "daily_digest" and wake.list_digests()[0]["title"] == "今天发现 1 条新关联"


# ---------------------------------------------------------------- nightly backup

def test_backup_copies_checks_and_prunes_only_nightly_copies(tmp_path):
    import os
    import sqlite3

    from app.data_access import brain_backup

    source = tmp_path / "profiles.db"
    with sqlite3.connect(source) as raw:
        raw.execute("PRAGMA journal_mode=WAL")
        raw.execute("CREATE TABLE t (x)")
        raw.execute("INSERT INTO t VALUES ('还在 WAL 里的数据')")
    dest = tmp_path / "backups"
    dest.mkdir()
    manual = dest / "profiles-before-phase4-20261130065607.db"
    old = dest / "profiles-nightly-20261101-020000.db"
    for f in (manual, old):
        f.write_bytes(b"x")
        os.utime(f, (0, 0))  # far in the past
    (dest / "profiles-nightly-20261129-020000.db.part").write_bytes(b"crashed")
    result = brain_backup.backup(dest, keep_days=14, now=datetime(2026, 11, 30, 2, 0), source=source)
    copy = dest / "profiles-nightly-20261130-020000.db"
    assert result["path"] == str(copy) and result["pruned"] == [old.name]
    with sqlite3.connect(copy) as raw:
        assert raw.execute("SELECT x FROM t").fetchall() == [("还在 WAL 里的数据",)]
    assert manual.exists() and not old.exists() and not list(dest.glob("*.part"))
    assert oct(copy.stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("same_disk", [True, False])
def test_backup_is_also_kept_outside_the_data_folder(tmp_path, monkeypatch, same_disk):
    import os
    import shutil
    import sqlite3

    from app.brain import backup, config
    from app.data_access import brain_backup

    root, outside = tmp_path / "data", tmp_path / "outside"
    monkeypatch.setenv("RECALL_DATA_ROOT", str(root))
    assert config.backup_copy_dir() is None  # off unless set
    monkeypatch.setenv("RECALL_BACKUP_COPY_DIR", str(outside))
    outside.mkdir()
    old, manual = outside / "profiles-nightly-20200101-020000.db", outside / "profiles-by-hand.db"
    for f in (old, manual):
        f.write_bytes(b"x")
        os.utime(f, (0, 0))
    source = tmp_path / "profiles.db"
    with sqlite3.connect(source) as raw:
        raw.execute("CREATE TABLE t (x)")
        raw.execute("INSERT INTO t VALUES ('收藏')")
    monkeypatch.setattr(brain_backup, "_source", lambda: source)
    if not same_disk:
        monkeypatch.setattr(brain_backup.os, "link", lambda *a: (_ for _ in ()).throw(OSError("cross-device link")))
    backup.backup_job({"attempts": 1, "max_attempts": 3})
    [inside] = (root / "backups").glob("profiles-nightly-*.db")
    shutil.rmtree(root)  # the whole data folder is gone
    kept = outside / inside.name
    with sqlite3.connect(kept) as raw:
        assert raw.execute("SELECT x FROM t").fetchall() == [("收藏",)]
    assert oct(kept.stat().st_mode & 0o777) == "0o600"
    assert sorted(p.name for p in outside.iterdir()) == sorted([kept.name, manual.name])


def test_backup_job_pushes_only_when_the_last_attempt_fails(owner, monkeypatch):
    from app.brain import backup
    from app.data_access import brain_backup

    calls, answers, sent = owner

    def broken(*a, **k):
        raise brain_backup.BackupError("磁盘满了")
    monkeypatch.setattr(brain_backup, "backup", broken)
    with pytest.raises(brain_backup.BackupError):
        backup.backup_job({"attempts": 1, "max_attempts": 3})
    assert sent == []
    with pytest.raises(brain_backup.BackupError):
        backup.backup_job({"attempts": 3, "max_attempts": 3})
    assert sent[0]["kind"] == "backup_failed" and "磁盘满了" in sent[0]["body"]


def test_backup_runs_on_the_first_check_then_nightly(owner):
    [task] = [t for t in scheduler.TASKS if t.key == "backup"]
    local = datetime(2026, 12, 2, 22, 0).astimezone()
    assert scheduler.tick(local, (task,)) == ["backup"]  # right after deploy: a first copy now
    assert scheduler.tick(local + timedelta(hours=3), (task,)) == []  # 01:00: not yet
    assert scheduler.tick(local + timedelta(hours=5), (task,)) == ["backup"]  # 03:00: 02:00 passed
    assert scheduler.tick(local + timedelta(hours=6), (task,)) == []
    assert brain.job_counts()["backup"] == {"queued": 1}
