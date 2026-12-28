"""Run Recall as macOS login services (launchd user agents), restarted if they crash.

    python scripts/recall_launchd.py install     # write ~/Library/LaunchAgents/com.recall.*.plist and start them
    python scripts/recall_launchd.py status
    python scripts/recall_launchd.py uninstall   # stop and remove them (data is kept)

Services: com.recall.web (uvicorn on 127.0.0.1:$PORT, default 8787), com.recall.worker
(python -m app.brain.worker under `caffeinate -i` so idle sleep does not stop
processing) and com.recall.ollama (local bge-m3). Logs go to logs/ in the data folder
(RECALL_DATA_ROOT, default ~/RecallData).
Secrets stay in .env, which the app reads itself; plists hold no secrets.
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.brain import config  # noqa: E402 - loads .env, where RECALL_DATA_ROOT may be set

DATA = config.data_root()
AGENTS = Path.home() / "Library" / "LaunchAgents"
PYTHON = ROOT / ".venv" / "bin" / "python"


def services() -> dict[str, dict]:
    port = os.getenv("PORT", "8787")
    env = {
        "PATH": f"{DATA / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin:{Path.home() / '.local' / 'bin'}",
        "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1",
        "HOME": str(Path.home()), "LANG": "zh_CN.UTF-8", "PYTHONUNBUFFERED": "1",
    }
    return {
        "com.recall.web": {"args": [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", port,
                                    "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"], "env": env},
        "com.recall.worker": {"args": ["/usr/bin/caffeinate", "-i", str(PYTHON), "-m", "app.brain.worker"], "env": env},
        "com.recall.ollama": {"args": [str(DATA / "bin" / "ollama"), "serve"],
                              "env": {**env, "OLLAMA_MODELS": str(DATA / "ollama-models"), "OLLAMA_HOST": "127.0.0.1:11434"}},
    }


def plist(label: str, spec: dict) -> bytes:
    logs = DATA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return plistlib.dumps({
        "Label": label, "ProgramArguments": spec["args"], "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": spec["env"], "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30,
        # On stop the worker lets running jobs finish (a model call takes up to ~3 minutes);
        # launchd's default 20 s would kill them half-way.
        "ExitTimeOut": 180,
        "StandardOutPath": str(logs / f"{label}.log"), "StandardErrorPath": str(logs / f"{label}.log"),
    })


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _stop(domain: str, label: str) -> None:
    """Boot the service out and wait until launchd has really let go of it."""
    launchctl("bootout", f"{domain}/{label}")
    for _ in range(20):
        if launchctl("print", f"{domain}/{label}").returncode != 0:
            return
        time.sleep(0.5)


def install() -> int:
    AGENTS.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    for label, spec in services().items():
        path = AGENTS / f"{label}.plist"
        _stop(domain, label)
        path.write_bytes(plist(label, spec))
        for _ in range(5):  # bootstrap right after bootout can fail with "5: Input/output error"
            result = launchctl("bootstrap", domain, str(path))
            if result.returncode == 0:
                break
            time.sleep(2)
        print(f"{label}: {'已启动' if result.returncode == 0 else '启动失败 ' + result.stderr.strip()}")
    print(f"日志在 {DATA / 'logs'}；用 python scripts/recall_doctor.py 检查。")
    return 0


def uninstall() -> int:
    domain = f"gui/{os.getuid()}"
    for label in services():
        _stop(domain, label)
        (AGENTS / f"{label}.plist").unlink(missing_ok=True)
        print(f"{label}: 已停止并移除")
    return 0


def status() -> int:
    for label in services():
        out = launchctl("print", f"gui/{os.getuid()}/{label}")
        state = next((line.split("=", 1)[1].strip() for line in out.stdout.splitlines() if "state =" in line), "未安装")
        print(f"{label}: {state}")
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "status"
    raise SystemExit({"install": install, "uninstall": uninstall, "status": status}.get(command, status)())
