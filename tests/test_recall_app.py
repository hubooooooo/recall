"""The Mac app's launcher (scripts/recall_app.py); no real process is started or stopped here."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("recall_app", ROOT / "scripts" / "recall_app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "STARTED", tmp_path / "recall-app.json")
    return module


def test_only_this_folders_recall_processes_count(app, monkeypatch):
    listed = """  11 .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
  12 /opt/x/bin/python3.12 -m app.brain.worker
  13 .venv/bin/python -m app.brain.worker
  14 /bin/zsh -c pgrep -f "python -m app.brain.worker"
  15 .venv/bin/python -m uvicorn other.main:app
"""
    monkeypatch.setattr(app.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listed))
    monkeypatch.setattr(app, "_folder", lambda pid: "/another/copy" if pid == 13 else str(app.ROOT))
    assert app.running() == {11: "web", 12: "worker"}


@pytest.mark.parametrize("now, ours, healthy, starts", [
    ({1: "web", 2: "worker"}, {1: "web", 2: "worker"}, True, False),   # already open: only show the page
    ({1: "web", 2: "worker"}, {}, True, True),                         # started some other way: taken over
    ({1: "web"}, {1: "web", 2: "worker"}, True, True),                 # the worker is gone
    ({}, {1: "web", 2: "worker"}, False, True),                        # after a restart of the Mac
])
def test_opening_starts_what_is_missing_and_then_shows_the_page(app, monkeypatch, now, ours, healthy, starts):
    from app.brain import owner

    state, done = {"running": now, "healthy": healthy}, []
    monkeypatch.setattr(app, "running", lambda: state["running"])
    monkeypatch.setattr(app, "healthy", lambda: state["healthy"])
    monkeypatch.setattr(app, "ours", lambda: ours)
    monkeypatch.setattr(app, "stop", lambda wait=0: done.append("stop"))
    monkeypatch.setattr(app, "launch", lambda: (done.append("launch"),
                                                state.update(running={8: "web", 9: "worker"}, healthy=True)))
    monkeypatch.setattr(owner, "pairing_code", lambda: "code")
    monkeypatch.setattr(app.subprocess, "run", lambda command, **k: done.append(command[-1]))
    assert app.start() == 0
    assert done == (["stop", "launch"] if starts else []) + [f"{app.BASE}/brain#pair=code"]


def test_another_copy_answering_on_the_port_is_not_taken_for_a_start(app, monkeypatch, capsys):
    monkeypatch.setattr(app, "running", lambda: {9: "worker"})
    monkeypatch.setattr(app, "healthy", lambda: True)
    monkeypatch.setattr(app, "stop", lambda wait=0: None)
    monkeypatch.setattr(app, "launch", lambda: None)
    assert app.start() == 1 and "网页服务没有启动" in capsys.readouterr().err
