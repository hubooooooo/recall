"""Worker and job outcomes with stub stage handlers (no network, no models)."""
import uuid

import pytest

from app import db
from app.brain import jobs
from app.brain.llm import BrainLLMError
from app.brain.worker import Worker
from app.data_access import brain, user_scope


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    stubs = {kind: (lambda job, k=kind: jobs.PIPELINE[jobs.PIPELINE.index(k) + 1]
                    if k != jobs.PIPELINE[-1] else None) for kind in jobs.PIPELINE}
    monkeypatch.setattr(jobs, "_HANDLERS", dict(stubs))
    with user_scope(uid):
        yield uid


def item():
    row, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
    brain.enqueue_job("fetch", item_id=row["id"])
    return row["id"]


def test_item_walks_every_stage_to_done(owner):
    item_id = item()
    Worker(owner).drain()
    assert brain.get_item(item_id)["stage"] == "done"
    assert [j["kind"] for j in brain.item_jobs(item_id)] == list(jobs.PIPELINE)
    assert all(j["status"] == "done" for j in brain.item_jobs(item_id))


def test_retries_then_marks_the_item_failed(owner, monkeypatch):
    calls = []

    def broken(job):
        calls.append(job["attempts"])
        raise RuntimeError("network down")
    monkeypatch.setitem(jobs._HANDLERS, "transcribe", broken)
    item_id = item()
    worker = Worker(owner)
    worker.drain()
    job = next(j for j in brain.item_jobs(item_id) if j["kind"] == "transcribe")
    assert job["status"] == "queued" and calls == [1]  # waits for backoff
    for _ in range(2):  # make the retry due and run it
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import update
        from app.data_access.session import write_session
        with write_session() as s:
            s.execute(update(brain.BrainJob).where(brain.BrainJob.id == job["id"])
                      .values(run_after=datetime.now(timezone.utc) - timedelta(seconds=1)))
        worker.drain()
    assert calls == [1, 2, 3]
    final = brain.get_item(item_id)
    assert final["stage"] == "failed" and "network down" in final["error"]


def test_permanent_errors_fail_immediately(owner, monkeypatch):
    monkeypatch.setitem(jobs._HANDLERS, "fetch", lambda job: (_ for _ in ()).throw(jobs.Permanent("不支持的链接")))
    item_id = item()
    Worker(owner).drain()
    assert brain.get_item(item_id)["stage"] == "failed"
    assert brain.item_jobs(item_id)[0]["attempts"] == 1


def test_quota_defers_without_spending_attempts(owner, monkeypatch):
    def quota(job):
        raise BrainLLMError("quota", "used up")
    monkeypatch.setitem(jobs._HANDLERS, "fetch", quota)
    item_id = item()
    Worker(owner).drain()
    job = brain.item_jobs(item_id)[0]
    assert (job["status"], job["attempts"]) == ("queued", 0)
    assert brain.get_item(item_id)["error"].startswith("今天的模型额度用完了")



def test_a_busy_model_defers_without_spending_attempts(owner, monkeypatch):
    """Both Claude slots taken by other jobs: wait a few minutes, however often it happens."""
    from datetime import datetime, timedelta

    def busy(job):
        raise BrainLLMError("busy", "claude-cli-sonnet:busy: concurrency")
    monkeypatch.setitem(jobs._HANDLERS, "fetch", busy)
    item_id = item()
    before = datetime.utcnow()
    Worker(owner).drain()
    [job] = brain.item_jobs(item_id)
    assert (job["status"], job["attempts"]) == ("queued", 0)
    run_after = job["run_after"] if isinstance(job["run_after"], datetime) else datetime.fromisoformat(str(job["run_after"]))
    wait = run_after.replace(tzinfo=None) - before
    assert timedelta(minutes=2) < wait < timedelta(minutes=6)
    assert brain.get_item(item_id)["stage"] == "queued" and brain.get_item(item_id)["error"] == ""

def test_a_rate_limited_model_waits_half_an_hour_without_spending_attempts(owner, monkeypatch):
    """The Claude subscription's usage limit: the item waits and continues by itself."""
    from datetime import datetime, timedelta

    def limited(job):
        raise BrainLLMError("limited", "claude-cli-sonnet:rate_limited: usage limit reached")
    monkeypatch.setitem(jobs._HANDLERS, "fetch", limited)
    item_id = item()
    before = datetime.utcnow()
    Worker(owner).drain()
    [job] = brain.item_jobs(item_id)
    assert (job["status"], job["attempts"]) == ("queued", 0)
    run_after = job["run_after"] if isinstance(job["run_after"], datetime) else datetime.fromisoformat(str(job["run_after"]))
    wait = run_after.replace(tzinfo=None) - before
    assert timedelta(minutes=29) < wait < timedelta(minutes=41)
    assert brain.get_item(item_id)["stage"] == "queued" and "订阅限流" in brain.get_item(item_id)["error"]


def test_a_busy_collection_browser_defers_without_spending_attempts(owner, monkeypatch):
    """A long sync or import holds the browser: the item waits instead of failing in minutes."""
    from app.brain.collectors.browser import BrowserBusy

    def busy(job):
        raise BrowserBusy("采集浏览器正被另一个任务使用，稍后再试")
    monkeypatch.setitem(jobs._HANDLERS, "fetch", busy)
    item_id = item()
    Worker(owner).drain()
    [job] = brain.item_jobs(item_id)
    assert (job["status"], job["attempts"]) == ("queued", 0)
    assert brain.get_item(item_id)["stage"] == "queued"


def test_an_interrupted_job_stops_after_its_attempts(owner):
    """A worker killed mid-job leaves it "running"; once its attempts are used it fails, not loops."""
    from datetime import timedelta

    from app.data_access.brain import BrainJob, _now
    from app.data_access.session import write_session

    item_id = item()
    [job] = brain.item_jobs(item_id)
    with write_session() as session:
        row = session.get(BrainJob, job["id"])
        row.status, row.attempts = "running", row.max_attempts
        row.lease_until = _now() - timedelta(minutes=1)
    assert brain.claim_jobs(["fetch"], limit=5) == []
    [job] = brain.item_jobs(item_id)
    assert job["status"] == "failed" and "中断" in job["last_error"]
    assert brain.get_item(item_id)["stage"] == "failed"


def test_a_failing_scheduled_task_does_not_stop_syncs(owner, monkeypatch):
    from app.brain import backlog, scheduler, sync

    ran = []
    monkeypatch.setattr(scheduler, "tick", lambda: (_ for _ in ()).throw(RuntimeError("broken task")))
    monkeypatch.setattr(sync, "queue_due", lambda: ran.append("sync"))
    monkeypatch.setattr(backlog, "queue_deep_reads", lambda: ran.append("deep"))
    Worker(owner).schedule()
    assert ran == ["sync", "deep"]


def test_deferred_and_deleted_items(owner, monkeypatch):
    monkeypatch.setitem(jobs._HANDLERS, "fetch", lambda job: (_ for _ in ()).throw(jobs.Deferred(300, "busy")))
    item_id = item()
    Worker(owner).drain()
    assert brain.item_jobs(item_id)[0]["status"] == "queued"
    gone = item()
    brain.delete_item(gone)
    assert brain.item_jobs(gone) == []  # jobs are removed with their item


def test_worker_never_runs_another_owners_jobs(owner):
    item_id = item()
    other = "u-" + uuid.uuid4().hex
    Worker(other).drain()
    assert brain.get_item(item_id)["stage"] == "queued"


def test_every_job_kind_has_a_handler_in_a_fresh_process():
    """The worker imports knowledge first (start-up backfill); every kind must still resolve."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = ("from app.brain import knowledge, jobs; missing = set(jobs.ALL_KINDS) - set(jobs.handlers()); "
            "print(sorted(missing))")
    env = {"PYTHON_DOTENV_DISABLED": "1", "PYTHONUTF8": "1", "PATH": "/usr/bin:/bin"}
    if sys.platform == "win32":
        for key in ("SYSTEMROOT", "WINDIR", "PATHEXT", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    assert out.stdout.strip() == "[]", (out.stderr or "")[-800:]


def test_an_item_deleted_while_its_job_runs_leaves_nothing_behind(owner, monkeypatch):
    """A model call takes a while; if the owner deletes the item meanwhile, what the job wrote goes too."""
    from app.data_access import brain_knowledge

    def understand_then_deleted(job):
        brain.save_insight(job["item_id"], {"summary_zh": "摘要"}, model="m", prompt_version="v")
        brain.assign_topics(job["item_id"], "ai", [{"name": "孤儿主题"}])
        brain.delete_item(job["item_id"])  # the owner pressed delete during the call
        brain.save_insight(job["item_id"], {"summary_zh": "摘要"}, model="m", prompt_version="v")
        return "embed"
    monkeypatch.setitem(jobs._HANDLERS, "fetch", understand_then_deleted)
    item_id = item()
    Worker(owner).drain()
    assert brain.get_insight(item_id) is None
    assert brain.item_jobs(item_id) == []  # no next stage was queued
    assert brain_knowledge.find_topic("孤儿主题")["item_count"] == 0


def test_failed_items_get_another_go_each_morning_but_not_forever(owner, monkeypatch):
    """A passing failure (network, a site answering badly) is retried daily up to three times;
    a permanent one (removed, login needed) waits for the owner."""
    from datetime import timedelta

    from app.brain import scheduler
    from app.data_access.brain import BrainJob, _now
    from app.data_access.session import write_session

    passing, gone = item(), item()

    def fetch(job):
        if job["item_id"] == gone:
            raise jobs.Permanent("内容已删除")
        raise RuntimeError("site answered 502")
    monkeypatch.setitem(jobs._HANDLERS, "fetch", fetch)

    def fail_now():
        for _ in range(3):  # use up the attempts (backoff skipped)
            Worker(owner).drain()
            with write_session() as session:
                for row in session.query(BrainJob).filter(BrainJob.status == "queued"):
                    row.run_after = _now() - timedelta(seconds=1)
        with write_session() as session:  # failed a while ago
            for row in session.query(BrainJob):
                row.updated_at = _now() - timedelta(hours=2)

    fail_now()
    assert brain.get_item(passing)["stage"] == brain.get_item(gone)["stage"] == "failed"
    for day in range(1, scheduler.AUTO_RETRIES + 1):
        assert scheduler.queue_failed_retries() == 1, day  # only the passing failure
        assert brain.get_item(passing)["stage"] == "queued" and brain.get_item(gone)["stage"] == "failed"
        [queued] = [j for j in brain.item_jobs(passing) if j["status"] == "queued"]
        assert queued["payload"]["auto_retry"] == day
        fail_now()
    assert scheduler.queue_failed_retries() == 0  # three mornings were enough: the owner decides now
