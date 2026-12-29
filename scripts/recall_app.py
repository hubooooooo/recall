"""Recall as an ordinary Mac app: open it to start, quit it to stop.

    python scripts/recall_app.py install     # build ~/Applications/Recall.app
    python scripts/recall_app.py start       # what opening the app does
    python scripts/recall_app.py stop        # what quitting it does

Nothing stays behind in the background, and nothing runs at login. The app starts the web
service and the worker, opens the page (already signed in) in the default browser, and stops
both on quit. Work left in the queue continues the next time it is opened. For a Mac that is
always on, scripts/recall_launchd.py keeps the two running instead; use one or the other.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from recall_launchd import DATA, PYTHON, services  # noqa: E402

PORT = os.getenv("PORT", "8787")
BASE = f"http://127.0.0.1:{PORT}"
STARTED = DATA / "recall-app.json"  # the process ids this app started
PART = re.compile(r"(?:^|/)[Pp]ython[\d.]* -m (uvicorn app\.main:app|app\.brain\.worker)(?: |$)")

APPLET = """on recall(verb)
    do shell script {command} & " " & verb
end recall

on open_page()
    try
        recall("start")
    on error problem
        display alert "Recall 没能打开" message problem
    end try
end open_page

on run
    open_page()
end run

on reopen
    open_page()
end reopen

on quit
    try
        recall("stop")
    end try
    continue quit
end quit
"""


def running() -> dict[int, str]:
    """Recall processes of this folder, however they were started: {pid: "web" / "worker"}."""
    listed = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    found = {}
    for line in listed.splitlines():
        pid, _, command = line.strip().partition(" ")
        part = PART.search(command)
        if part and _folder(int(pid)) == str(ROOT):
            found[int(pid)] = "web" if part.group(1).startswith("uvicorn") else "worker"
    return found


def _folder(pid: int) -> str:
    out = subprocess.run(["/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True)
    return next((line[1:] for line in out.stdout.splitlines() if line.startswith("n")), "")


def healthy() -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{BASE}/health", timeout=2) as answer:
            return json.load(answer).get("service") == "recall"
    except (OSError, ValueError):
        return False


def ours() -> dict[int, str]:
    try:
        return {int(pid): part for pid, part in json.loads(STARTED.read_text()).items()}
    except (OSError, ValueError):
        return {}


def stop(wait: float = 0) -> None:
    """Ask every Recall process to finish. The worker completes the step it is in, then exits."""
    for pid in running():
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    STARTED.unlink(missing_ok=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and running():
        time.sleep(0.3)


def launch() -> None:
    spec = services()["com.recall.web"]
    commands = {"web": [*spec["args"], "--timeout-graceful-shutdown", "5"],
                "worker": [str(PYTHON), "-m", "app.brain.worker"]}
    # `open` hands the caller's environment on. An assistant's own temporary folder is deleted when it
    # finishes, and Playwright then cannot start (every Bilibili sync failed, 2026-12-28).
    env = {**os.environ, **spec["env"], "TMPDIR": "/tmp"}
    logs = DATA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    pids = {}
    for part, command in commands.items():
        with (logs / f"{part}.log").open("ab") as log:
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        pids[process.pid] = part
    STARTED.write_text(json.dumps(pids))


def start() -> int:
    now = running()
    if not (now and now == ours() and healthy()):
        # Also replaces processes started some other way, so that the app's own quit stops them all.
        stop(wait=20)
        launch()
        deadline = time.monotonic() + 40
        while not healthy():
            if time.monotonic() > deadline:
                print(f"网页服务没有启动，日志在 {DATA / 'logs' / 'web.log'}", file=sys.stderr)
                return 1
            time.sleep(0.3)
        missing = {"web": "网页服务", "worker": "后台进程"}
        for part in running().values():
            missing.pop(part, None)
        if missing:  # e.g. another copy of Recall holds the port and answered instead
            print(f"{'、'.join(missing.values())}没有启动，日志在 {DATA / 'logs'}", file=sys.stderr)
            return 1
    from app.brain import owner  # reads .env

    # A one-time sign-in link, so the page never asks this Mac to pair.
    subprocess.run(["/usr/bin/open", f"{BASE}/brain#pair={owner.pairing_code()}"], check=True)
    return 0


def install(target: Path = Path.home() / "Applications" / "Recall.app") -> int:
    quoted = " & \" \" & ".join(f"quoted form of {json.dumps(str(p), ensure_ascii=False)}" for p in (PYTHON, Path(__file__).resolve()))
    with tempfile.TemporaryDirectory() as tmp:
        built = Path(tmp) / "Recall.app"
        source = Path(tmp) / "recall.applescript"
        source.write_text(APPLET.replace("{command}", quoted), encoding="utf-8")
        subprocess.run(["/usr/bin/osacompile", "-s", "-o", str(built), str(source)], check=True)
        _icon(built / "Contents" / "Resources", Path(tmp))
        info = built / "Contents" / "Info.plist"
        values = plistlib.loads(info.read_bytes())
        values.pop("CFBundleIconName", None)  # points at the stock applet icon
        values.update(CFBundleIdentifier="com.recall.app", CFBundleName="Recall",
                      NSDocumentsFolderUsageDescription="Recall 的程序放在这个文件夹里。")
        info.write_bytes(plistlib.dumps(values))
        subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(built)], check=True, capture_output=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(built), str(target))
    print(f"已生成 {target}：双击打开，退出即停止。")
    return 0


def _icon(resources: Path, tmp: Path) -> None:
    icons = tmp / "recall.iconset"
    icons.mkdir()
    for size in (16, 32, 128, 256, 512):
        subprocess.run(["/usr/bin/sips", "-z", str(size), str(size), str(ROOT / "static" / "brain" / "icon-512.png"),
                        "--out", str(icons / f"icon_{size}x{size}.png")], check=True, capture_output=True)
    subprocess.run(["/usr/bin/iconutil", "-c", "icns", str(icons), "-o", str(resources / "applet.icns")], check=True)


if __name__ == "__main__":
    verb = sys.argv[1] if len(sys.argv) > 1 else ""
    if verb not in ("install", "start", "stop"):
        raise SystemExit(__doc__)
    raise SystemExit({"install": install, "start": start, "stop": stop}[verb]() or 0)
