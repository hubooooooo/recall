"""The concurrency cap of a model account holds across processes (web service + worker)."""
import multiprocessing
import time

import pytest

from app.gateway import limiter


def _hold(lock_dir, ready, release):
    import os
    os.environ["LLM_LOCK_DIR"] = lock_dir
    from app.gateway import limiter as lim

    b = lim._Bucket(1, 0, group="acct")
    with b.slot(5):
        ready.set()
        release.wait(10)


def test_two_buckets_of_one_account_share_its_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_LOCK_DIR", str(tmp_path))
    web, worker = limiter._Bucket(2, 0, group="claude_cli"), limiter._Bucket(2, 0, group="claude_cli")
    with web.slot(1), worker.slot(1):
        with pytest.raises(limiter.Busy):
            with web.slot(0.3):
                pass
    with web.slot(0.3):  # released again
        pass


def test_the_cap_holds_against_another_process(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_LOCK_DIR", str(tmp_path))
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    other = ctx.Process(target=_hold, args=(str(tmp_path), ready, release))
    other.start()
    try:
        assert ready.wait(20)
        started = time.monotonic()
        with pytest.raises(limiter.Busy):
            with limiter._Bucket(1, 0, group="acct").slot(0.5):
                pass
        assert time.monotonic() - started >= 0.4  # it waited for the slot, then gave up
    finally:
        release.set()
        other.join(10)
    with limiter._Bucket(1, 0, group="acct").slot(1):  # the other process let go
        pass
