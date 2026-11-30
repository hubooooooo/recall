"""Ops scripts: launchd plists hold no secrets; the setup script parses."""
import importlib.util

import pytest
import plistlib
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_launchd_plists_restart_and_hold_no_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "super-secret-value")
    launchd = load("recall_launchd")
    for label, spec in launchd.services().items():
        data = plistlib.loads(launchd.plist(label, spec))
        assert data["Label"] == label and data["KeepAlive"] == {"SuccessfulExit": False}
        assert data["WorkingDirectory"] == str(ROOT)
        assert "super-secret-value" not in str(data) and "AUTH_SECRET" not in data["EnvironmentVariables"]
        assert "127.0.0.1" in data["EnvironmentVariables"]["NO_PROXY"]
    web = launchd.services()["com.recall.web"]["args"]
    assert web[web.index("--host") + 1] == "127.0.0.1"  # never listens on other interfaces
    assert launchd.services()["com.recall.worker"]["args"][:2] == ["/usr/bin/caffeinate", "-i"]


def test_setup_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts" / "recall_setup.sh")]).returncode == 0


def test_login_detection_only_counts_the_platforms_session_cookie():
    from app.brain.collectors import browser
    anon = [{"domain": ".bilibili.com", "name": "buvid3"}]
    assert not browser._has_login(anon, "bilibili")
    assert browser._has_login(anon + [{"domain": ".bilibili.com", "name": "SESSDATA"}], "bilibili")
    assert not browser._has_login([{"domain": ".evil.com", "name": "SESSDATA"}], "bilibili")


def _fake_playwright(monkeypatch, launches):
    import contextlib
    import sys
    import types

    class Context:
        def close(self):
            launches.append("closed")

    class Chromium:
        def launch_persistent_context(self, path, **options):
            launches.append(options)
            return Context()

    @contextlib.contextmanager
    def sync_playwright():
        yield types.SimpleNamespace(chromium=Chromium())
    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = sync_playwright
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)


def test_collection_browser_never_opens_the_profile_with_the_headless_shell(monkeypatch, tmp_path):
    """The headless shell cannot decrypt the visible browser's cookies and deletes them."""
    import re

    from app.brain.collectors import browser

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    launches = []
    _fake_playwright(monkeypatch, launches)
    with browser.session():
        pass
    with browser.session(headless=False):
        pass
    assert launches == [{"headless": True, "channel": "chromium"}, "closed", {"headless": False}, "closed"]
    # nothing else opens the profile on its own
    for path in (ROOT / "app").rglob("*.py"):
        if path.name != "browser.py":
            assert not re.search(r"launch_persistent_context\(", path.read_text(encoding="utf-8")), path


def test_collection_browser_is_used_by_one_task_at_a_time(monkeypatch, tmp_path):
    import threading

    from app.brain.collectors import browser

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    _fake_playwright(monkeypatch, [])
    inside, release = threading.Event(), threading.Event()

    def holder():
        with browser.session():
            inside.set()
            release.wait(5)
    t = threading.Thread(target=holder)
    t.start()
    assert inside.wait(5)
    with pytest.raises(browser.BrowserBusy):
        with browser.session(wait_s=0.6):
            pass
    release.set()
    t.join(5)
    with browser.session(wait_s=1):  # free again
        pass


def test_pair_init_ignores_commented_owner_line(monkeypatch, tmp_path):
    pair = load("recall_pair")
    monkeypatch.setattr(pair, "ROOT", tmp_path)
    monkeypatch.delenv("RECALL_OWNER_USER_ID", raising=False)
    env = tmp_path / ".env"
    env.write_text("# RECALL_OWNER_USER_ID=\nAUTH_SECRET=x\n", encoding="utf-8")
    owner = pair._init_owner()  # a copied .env.example only has the commented line
    assert owner.startswith("owner_") and f"\nRECALL_OWNER_USER_ID={owner}\n" in env.read_text()
    monkeypatch.delenv("RECALL_OWNER_USER_ID")
    assert pair._init_owner() == owner  # second run reuses it


def test_dotenv_is_loaded_before_data_dir_is_resolved(tmp_path):
    """Services (launchd: cwd = repo, no DATA_DIR in env) must honour DATA_DIR from .env."""
    import os
    import sys

    env = {k: v for k, v in os.environ.items() if k not in ("DATA_DIR", "PYTHON_DOTENV_DISABLED")}
    env["PYTHONPATH"] = str(ROOT)
    code = ("import app, pathlib, sys; from dotenv import dotenv_values; "
            "want = dotenv_values(pathlib.Path(app.__file__).parent.parent / '.env').get('DATA_DIR'); "
            "from app import db; print(want is None or db.DATA_DIR == pathlib.Path(want).resolve())")
    if not (ROOT / ".env").exists():
        return
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert out.stdout.strip().endswith("True"), out.stderr[-500:]
