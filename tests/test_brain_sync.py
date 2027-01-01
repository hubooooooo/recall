"""Scheduled sync, failure policy, notifications, Web Push and diagnosis (design §5.5, §9, §13.4)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.brain import diagnose, jobs, llm, notify, push, sync
from app.brain.collectors import base, browser
from app.brain.worker import Worker
from app.data_access import brain, brain_sync, current_user, user_scope

NOW = datetime.now(timezone.utc)
REAL_SEND = push.send  # the fixture replaces push.send; the push test calls the real one


class Fake:
    platform, kind, name = "bilibili", "favorites", "B 站收藏夹"

    def __init__(self):
        self.result, self.error, self.calls = None, None, []

    def fetch(self, source, *, since):
        self.calls.append((source, since))
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def env(monkeypatch):
    db.init_db()
    fake = Fake()
    monkeypatch.setattr(base, "collectors", lambda: {("bilibili", "favorites"): fake})
    pushes = []
    monkeypatch.setattr(push, "send", lambda payload: pushes.append(payload) or (1, []))
    with user_scope("u-" + uuid.uuid4().hex):
        brain.ensure_categories()
        sync.ensure_sources()
        source = brain_sync.list_sources()[0]
        yield fake, source, pushes


def raw(ext, days=0, **kw):
    return base.RawItem("bilibili", ext, f"https://www.bilibili.com/video/{ext}", title=f"标题{ext}",
                        collected_at=NOW - timedelta(days=days), **kw)


def run():
    Worker(current_user(), kinds=("sync", "diagnose")).drain()


def source():
    return brain_sync.list_sources()[0]


def test_sync_ingests_new_items_and_moves_the_cursor(env):
    fake, src, pushes = env
    shared, _ = brain.upsert_item(platform="bilibili", external_id="BVshared", canonical_url="u", via="share")
    fake.result = base.FetchResult(items=[raw("BVa", text="简介"), raw("BVshared"), raw("x1", media="text",
                                   text="一条纯文字的帖子内容")], cursor={"folders": {"1": 5}}, found=9,
                                   config={"folders": {"1": {"enabled": True}}}, sample={"k": "str"})
    assert sync.queue_due() == 1
    run()
    s = source()
    assert (s["status"], s["ever_ok"], s["cursor"], s["consecutive_failures"]) == ("ok", 1, {"folders": {"1": 5}}, 0)
    assert s["next_run_at"] > NOW + timedelta(minutes=10) and s["config"]["folders"]["1"]["enabled"]
    assert fake.calls[0][1] < NOW - timedelta(days=6)  # first-sync window: the last 7 days
    items = {i["external_id"]: i for i in brain.list_items()}
    assert items["BVa"]["via"] == "sync" and items["BVa"]["title"] == "标题BVa" and items["BVshared"]["via"] == "share"
    assert brain.get_content(items["x1"]["id"])["raw_meta"]["prefetched_text"] == "一条纯文字的帖子内容"
    assert {j["kind"] for j in brain.item_jobs(items["BVa"]["id"])} == {"fetch"}
    assert brain.item_jobs(shared["id"]) == []  # already known: not processed again
    runs = brain_sync.recent_runs(src["id"])
    assert (runs[0]["ok"], runs[0]["found"], runs[0]["new"]) == (1, 9, 2)
    assert sync.queue_due() == 0 and pushes == []


def test_a_sync_that_stopped_short_says_so_in_the_log(env, caplog):
    fake, _, pushes = env
    fake.result = base.FetchResult(items=[raw("BVa")], cursor={"last_at": "t", "short": True}, found=3, note="「转帖」页没读完")
    sync.queue_due()
    with caplog.at_level("INFO", logger="app.brain.sync"):
        run()
    assert "stopped short" in caplog.text and "「转帖」页没读完" in caplog.text
    assert source()["status"] == "ok" and source()["cursor"]["short"] and pushes == []
    assert len(brain.list_items()) == 1


def test_text_posts_skip_downloading(env):
    from app.brain.pipeline import stages

    item, _ = brain.upsert_item(platform="x", external_id="1", canonical_url="https://x.com/i/status/1", via="sync")
    brain.save_content(item["id"], raw_meta={"prefetched_text": "我自己写的一段观点"})
    assert stages.fetch({"item_id": item["id"], "lane": "realtime"}) == "understand"
    assert brain.get_content(item["id"])["body_text"] == "我自己写的一段观点"


def test_login_failure_is_pushed_once_and_only_after_the_source_worked(env):
    fake, src, pushes = env
    fake.error = base.CollectorError("auth_expired", "登录已失效")
    sync.queue_due()
    run()
    assert source()["status"] == "needs_login" and pushes == []  # never worked yet: page only
    brain_sync.update_source(src["id"], ever_ok=1, next_run_at=None)
    sync.queue_due()
    run()
    assert len(pushes) == 1 and "recall_login.py bilibili" in pushes[0]["body"] and pushes[0]["url"] == "/brain#/sources"
    brain_sync.update_source(src["id"], next_run_at=None)
    sync.queue_due()
    run()
    assert len(pushes) == 1  # same episode: no second push
    assert brain_sync.list_notifications()[0]["delivered"] == 1
    fake.error, fake.result = None, base.FetchResult(items=[], cursor={})
    brain_sync.update_source(src["id"], next_run_at=None)
    sync.queue_due()
    run()
    assert source()["notified_kind"] == "" and source()["status"] == "ok"  # recovered: next failure pushes again


def test_rate_limits_back_off_and_push_after_three(env):
    fake, src, pushes = env
    brain_sync.update_source(src["id"], ever_ok=1)
    fake.error = base.CollectorError("rate_limited", "412")
    waits = []
    for _ in range(4):
        brain_sync.update_source(src["id"], next_run_at=None)
        sync.queue_due()
        run()
        s = source()
        waits.append(round((s["next_run_at"] - s["last_run_at"]).total_seconds() / 3600, 1))
    assert waits == [3.0, 6.0, 12.0, 12.0] and source()["status"] == "backoff"
    assert len(pushes) == 1  # on the third failure


def test_network_failures_push_after_an_hour(env):
    fake, src, pushes = env
    brain_sync.update_source(src["id"], ever_ok=1)
    fake.error = base.CollectorError("network", "timeout")
    sync.queue_due()
    run()
    assert pushes == [] and source()["failing_since"]
    brain_sync.update_source(src["id"], next_run_at=None, failing_since=NOW - timedelta(hours=2))
    sync.queue_due()
    run()
    assert len(pushes) == 1


def test_changed_api_is_diagnosed_then_pushed(env, monkeypatch):
    fake, src, pushes = env
    brain_sync.update_source(src["id"], ever_ok=1)
    seen = {}

    def fake_llm(task, system, user, model, *, lane="realtime", timeout=None):
        seen.update(task=task, user=user)
        return llm.LLMResult(value=diagnose.Diagnosis(cause_zh="字段改名", summary_zh="B 站收藏字段改名，需改采集器",
                                                      options=[{"plan_zh": "改字段映射"}]), model="m", tokens=1)
    monkeypatch.setattr(diagnose.llm, "run", fake_llm)
    fake.error = base.CollectorError("schema_changed", "缺少 fav_time", sample={"favTime": "int"})
    sync.queue_due()
    run()
    assert seen["task"] == "brain_diagnose" and '"favTime": "int"' in seen["user"]
    assert "collectors/bilibili.py" in seen["user"] and "def collect" in seen["user"]  # the collector's code
    assert pushes[0]["body"] == "B 站收藏字段改名，需改采集器"
    view = brain_sync.recent_runs(src["id"])[0]
    assert view["diagnosis"]["cause_zh"] == "字段改名" and view["error_kind"] == "schema_changed"


def test_a_failure_episode_is_diagnosed_once(env, monkeypatch):
    """A source that never worked fails the same way every sync: one diagnosis, not one per sync."""
    fake, src, pushes = env
    diagnosed = []

    def fake_llm(task, system, user, model, *, lane="realtime", timeout=None):
        diagnosed.append(task)
        return llm.LLMResult(value=diagnose.Diagnosis(cause_zh="字段改名", summary_zh="需改采集器",
                                                      options=[{"plan_zh": "改字段映射"}]), model="m", tokens=1)
    monkeypatch.setattr(diagnose.llm, "run", fake_llm)
    fake.error = base.CollectorError("schema_changed", "奇怪的回答", sample={"x": "int"})
    for _ in range(3):
        brain_sync.update_source(src["id"], next_run_at=NOW - timedelta(minutes=1))
        sync.queue_due()
        run()
    assert diagnosed == ["brain_diagnose"] and not pushes  # never worked: shown on the page, not pushed
    fake.error, fake.result = None, base.FetchResult(items=[], cursor={})
    brain_sync.update_source(src["id"], next_run_at=NOW - timedelta(minutes=1))
    sync.queue_due()
    run()  # works again: the episode ends
    fake.error = base.CollectorError("schema_changed", "又坏了", sample={"x": "int"})
    brain_sync.update_source(src["id"], next_run_at=NOW - timedelta(minutes=1))
    sync.queue_due()
    run()
    assert diagnosed == ["brain_diagnose", "brain_diagnose"]  # a new episode is diagnosed again


def test_busy_browser_defers_without_counting_a_failure(env):
    fake, src, pushes = env
    fake.error = browser.BrowserBusy("busy")
    sync.queue_due()
    job = brain.claim_jobs(["sync"])[0]
    assert jobs.run_job(job) == "deferred"
    assert source()["consecutive_failures"] == 0 and source()["status"] == "new"


def test_web_push_cleans_up_gone_devices(env, monkeypatch, tmp_path):
    pywebpush = pytest.importorskip("pywebpush")  # requirements-brain.txt (not installed in CI)
    pytest.importorskip("py_vapid")

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("RECALL_PUBLIC_URL", "https://mac.tailnet.ts.net")
    brain.save_push_subscription("https://web.push.apple.com/a", {"p256dh": "k", "auth": "a"}, "iPhone")
    brain.save_push_subscription("https://web.push.apple.com/b", {"p256dh": "k", "auth": "a"}, "旧 iPad")
    calls = []

    class Gone:
        status_code = 410

    def fake_webpush(info, data, vapid_private_key, vapid_claims, ttl):
        calls.append(vapid_claims)
        if info["endpoint"].endswith("/b"):
            raise pywebpush.WebPushException("gone", response=Gone())
    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    accepted, errors = REAL_SEND({"title": "t"})
    assert accepted == 1 and "已删除" in errors[0]
    assert [s["device_name"] for s in brain.list_push_subscriptions()] == ["iPhone"]
    assert calls[0]["sub"] == "https://mac.tailnet.ts.net" and calls[0]["exp"] > NOW.timestamp()
    key = tmp_path / "secrets" / "vapid_private.pem"
    assert key.exists() and oct(key.stat().st_mode)[-3:] == "600" and len(push.public_key()) > 80
    monkeypatch.delenv("RECALL_PUBLIC_URL")
    with pytest.raises(push.PushNotConfigured):
        REAL_SEND({"title": "t"})


def test_notifications_are_recorded_even_when_not_delivered(env, monkeypatch):
    def broken(payload):
        raise push.PushNotConfigured("需要 RECALL_PUBLIC_URL")
    monkeypatch.setattr(push, "send", broken)
    sent = notify.send("test", "标题", "正文")
    assert sent["delivered"] == 0 and "RECALL_PUBLIC_URL" in sent["error"]
    assert brain_sync.list_notifications()[0]["title"] == "标题"


def test_a_grab_by_hand_works_with_the_automatic_sync_off(env):
    fake, src, _ = env
    brain_sync.update_source(src["id"], enabled=0)
    fake.result = base.FetchResult(items=[raw("BVhand")], cursor={"folders": {"1": 5}}, found=1)
    assert sync.queue_due(NOW + timedelta(days=30)) == 0
    brain.enqueue_job("sync", payload={"source_id": src["id"]})  # an automatic one queued before it was turned off
    run()
    assert fake.calls == []
    brain.enqueue_job("sync", payload={"source_id": src["id"], "manual": True})
    run()
    assert len(fake.calls) == 1 and source()["status"] == "ok" and source()["enabled"] == 0
    assert sync.queue_due(NOW + timedelta(days=30)) == 0  # still off
