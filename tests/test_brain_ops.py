"""Ops scripts: launchd plists hold no secrets; the setup script parses."""
import importlib.util
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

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


@pytest.mark.skipif(sys.platform == "win32", reason="recall_setup.sh is macOS-only")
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
    assert owner.startswith("owner_") and f"\nRECALL_OWNER_USER_ID={owner}\n" in env.read_text(encoding="utf-8")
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
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    assert out.stdout.strip().endswith("True"), out.stderr[-500:]


def test_winservice_tasks_restart_and_hold_no_secrets(monkeypatch, tmp_path):
    import xml.etree.ElementTree as ET

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "super-secret-value")
    winservice = load("recall_winservice")
    specs = winservice.services()
    assert set(specs) == {"RecallWeb", "RecallWorker"}

    # Portable ollama.exe in RecallData/opt/ollama adds the RecallOllama task.
    local_ollama = tmp_path / "opt" / "ollama" / "ollama.exe"
    local_ollama.parent.mkdir(parents=True)
    local_ollama.write_bytes(b"")
    specs = winservice.services()
    assert set(specs) == {"RecallWeb", "RecallWorker", "RecallOllama"}

    for label, spec in specs.items():
        script = winservice.launcher_script(label, spec)
        xml_text = winservice.task_xml(label, tmp_path / "run" / f"{label}.cmd")
        root = ET.fromstring(xml_text)
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        assert root.find(".//t:RunLevel", ns).text == "LeastPrivilege"
        assert root.find(".//t:RestartOnFailure/t:Count", ns).text == "999"
        assert root.find(".//t:ExecutionTimeLimit", ns).text == "PT0S"
        assert root.find(".//t:WorkingDirectory", ns).text == str(ROOT)
        assert "super-secret-value" not in script and "AUTH_SECRET" not in script
        assert "super-secret-value" not in xml_text and "AUTH_SECRET" not in xml_text
        assert "127.0.0.1" in spec["env"]["NO_PROXY"] and "chcp 65001" in script
    web = specs["RecallWeb"]["args"]
    assert web[web.index("--host") + 1] == "127.0.0.1"
    # Launcher must not force RECALL_PREVENT_SLEEP=1 so .env RECALL_PREVENT_SLEEP=0 still takes effect.
    assert "RECALL_PREVENT_SLEEP" not in specs["RecallWorker"]["env"]


def test_winservice_reads_dotenv_and_reports_install_failures(monkeypatch, tmp_path):
    winservice = load("recall_winservice")
    data_from_dotenv = tmp_path / "custom-data"
    local_ollama = data_from_dotenv / "opt" / "ollama" / "ollama.exe"
    local_ollama.parent.mkdir(parents=True)
    local_ollama.write_bytes(b"")
    (tmp_path / ".env").write_text(
        f"PORT=9876\nRECALL_DATA_ROOT={data_from_dotenv}\nAUTH_SECRET=dotenv-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(winservice, "ROOT", tmp_path)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("RECALL_DATA_ROOT", raising=False)

    specs = winservice.services()
    web = specs["RecallWeb"]["args"]
    assert web[web.index("--port") + 1] == "9876"
    assert "RecallOllama" in specs
    assert "dotenv-secret" not in winservice.launcher_script("RecallWeb", specs["RecallWeb"])

    # Explicit environment overrides .env.
    monkeypatch.setenv("PORT", "9999")
    assert winservice.services()["RecallWeb"]["args"][web.index("--port") + 1] == "9999"

    # Non-zero exit code when schtasks fails to register or start a task.
    monkeypatch.setattr(winservice.sys, "platform", "win32")
    monkeypatch.setattr(
        winservice,
        "schtasks",
        lambda *args: subprocess.CompletedProcess(
            ["schtasks", *args],
            returncode=1 if "/Create" in args else 0,
            stdout="",
            stderr="access denied",
        ),
    )
    assert winservice.install() == 1


def test_winservice_decodes_cp936_and_parses_csv_status(monkeypatch):
    winservice = load("recall_winservice")
    monkeypatch.setattr(winservice, "_console_encoding", lambda: "cp936")
    cp936_csv = '"\\RecallWorker","N/A","正在运行"\r\n'.encode("cp936")
    decoded = winservice._decode_console(cp936_csv)
    assert winservice._parse_csv_status(decoded) == "正在运行"
    assert winservice._is_running_state(winservice._parse_csv_status(decoded))
    assert winservice._is_missing_task(winservice._decode_console("错误: 系统找不到指定的文件。".encode("cp936")))


def test_winservice_uninstall_preserves_files_and_fails_on_error(monkeypatch, tmp_path):
    winservice = load("recall_winservice")
    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(winservice.sys, "platform", "win32")
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)
    for label in ("RecallWeb", "RecallWorker"):
        (run_dir / f"{label}.cmd").write_text("@echo off\r\n", encoding="utf-8")
        (run_dir / f"{label}.xml").write_text("<Task/>", encoding="utf-16")

    def fake_schtasks(*args):
        cmd, label = args[0], args[2]
        if cmd == "/Query":
            if label == "RecallOllama":
                return subprocess.CompletedProcess(args, 1, "", "ERROR: The system cannot find the file specified.")
            state = "Running" if label == "RecallWeb" else "Ready"
            return subprocess.CompletedProcess(args, 0, f'"\\{label}","N/A","{state}"\r\n', "")
        if cmd == "/End":
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd == "/Delete":
            if label == "RecallWeb":
                return subprocess.CompletedProcess(args, 1, "", "ERROR: Access is denied.")
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(winservice, "schtasks", fake_schtasks)
    assert winservice.uninstall() == 1
    # Failed removal must keep RecallWeb's launcher/XML; successful removal cleans RecallWorker's.
    assert (run_dir / "RecallWeb.cmd").exists() and (run_dir / "RecallWeb.xml").exists()
    assert not (run_dir / "RecallWorker.cmd").exists() and not (run_dir / "RecallWorker.xml").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell syntax check runs on Windows")
def test_setup_ps1_is_valid_powershell():
    script = str(ROOT / "scripts" / "recall_setup.ps1")
    cmd = (f"$err = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
           f"'{script}', [ref]$null, [ref]$err); "
           f"if ($err.Count -gt 0) {{ $err | ForEach-Object {{ Write-Error $_.Message }}; exit 1 }}")
    res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert res.returncode == 0, res.stderr


def test_bin_path_resolves_windows_exe(monkeypatch, tmp_path):
    from app.brain import config

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(config.sys, "platform", "win32")
    exe = tmp_path / "bin" / "whisper-cli.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert config.bin_path("whisper-cli") == str(exe)
    assert config.bin_path("missing-tool") == "missing-tool"


def test_doctor_finds_tailscale_across_platforms(monkeypatch, tmp_path):
    doctor = load("recall_doctor")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/usr/bin/tailscale" if name == "tailscale" else None)
    assert doctor._tailscale_cli() == "/usr/bin/tailscale"
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(doctor.sys, "platform", "win32")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    ts = tmp_path / "Tailscale" / "tailscale.exe"
    ts.parent.mkdir(parents=True)
    ts.write_bytes(b"")
    assert doctor._tailscale_cli() == str(ts)
