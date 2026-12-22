"""Run Recall as Windows user-level Scheduled Tasks (no admin rights), restarted if they crash.

    python scripts/recall_winservice.py install     # register RecallWeb / RecallWorker (+ RecallOllama) and start them
    python scripts/recall_winservice.py status
    python scripts/recall_winservice.py uninstall   # stop and remove them (data is kept)

Services: RecallWeb (uvicorn on 127.0.0.1:$PORT, default 8787), RecallWorker
(python -m app.brain.worker, which calls SetThreadExecutionState to prevent idle sleep),
and RecallOllama (local bge-m3 when portable ollama.exe is installed under ~/RecallData/opt/ollama).
Logs go to ~/RecallData/logs/. Secrets stay in .env, which the app reads itself;
neither the task XML nor the launcher scripts hold any secrets.
"""
from __future__ import annotations

import csv
import io
import locale
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"


def _dotenv_values() -> dict[str, str]:
    """Read non-secret settings from the repo .env without mutating os.environ."""
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return {}
    try:
        from dotenv import dotenv_values
    except ImportError:
        return {}
    return {k: v for k, v in dotenv_values(env_file).items() if v is not None}


def _setting(name: str, default: str = "") -> str:
    """Explicit process environment wins over .env, matching python-dotenv override=False."""
    value = (os.getenv(name) or "").strip()
    if value:
        return value
    return (_dotenv_values().get(name) or "").strip() or default


def _data_root() -> Path:
    raw = _setting("RECALL_DATA_ROOT")
    return Path(os.path.expandvars(raw)).expanduser() if raw else Path.home() / "RecallData"


def services() -> dict[str, dict]:
    data = _data_root()
    port = _setting("PORT", "8787")
    bin_dir = data / "bin"
    env = {
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "no_proxy": "localhost,127.0.0.1,::1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONUTF8": "1",
    }
    specs: dict[str, dict] = {
        "RecallWeb": {
            "args": [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", port,
                     "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
            "env": env,
            "prepend_path": str(bin_dir),
        },
        "RecallWorker": {
            "args": [str(PYTHON), "-m", "app.brain.worker"],
            "env": env,
            "prepend_path": str(bin_dir),
        },
    }
    local_ollama = data / "opt" / "ollama" / "ollama.exe"
    if local_ollama.exists():
        specs["RecallOllama"] = {
            "args": [str(local_ollama), "serve"],
            "env": {**env, "OLLAMA_MODELS": str(data / "ollama-models"), "OLLAMA_HOST": "127.0.0.1:11434"},
            "prepend_path": str(bin_dir),
        }
    return specs


def _quote_cmd(arg: str) -> str:
    return '"' + arg.replace('"', '""') + '"'


def launcher_script(label: str, spec: dict) -> str:
    """Small .cmd wrapper that sets non-secret runtime env and appends output to logs/."""
    logs = _data_root() / "logs"
    log_file = logs / f"{label}.log"
    lines = ["@echo off", "chcp 65001 >nul", "setlocal", f"cd /d {_quote_cmd(str(ROOT))}"]
    if spec.get("prepend_path"):
        lines.append(f'set "PATH={spec["prepend_path"]};%PATH%"')
    for key, value in spec["env"].items():
        lines.append(f'set "{key}={value}"')
    cmd = " ".join(_quote_cmd(a) for a in spec["args"])
    lines.append(f"{cmd} >> {_quote_cmd(str(log_file))} 2>&1")
    return "\r\n".join(lines) + "\r\n"


def task_xml(label: str, launcher: Path) -> str:
    """Task Scheduler XML: runs at user logon, no elevation, restarts on crash, no 72 h timeout."""
    cmd = escape(str(launcher))
    workdir = escape(str(ROOT))
    desc = escape(f"Recall service: {label}")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{desc}</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>cmd.exe</Command>
      <Arguments>/c &quot;{cmd}&quot;</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _console_encoding() -> str:
    if sys.platform == "win32":
        try:
            import ctypes

            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            if cp and cp != 65001:
                return f"cp{cp}"
        except Exception:  # noqa: BLE001
            pass
    return locale.getpreferredencoding(False) or "utf-8"


def _decode_console(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    for enc in (_console_encoding(), "mbcs", locale.getpreferredencoding(False)):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def schtasks(*args: str) -> subprocess.CompletedProcess[str]:
    raw = subprocess.run(["schtasks", *args], capture_output=True)
    return subprocess.CompletedProcess(
        raw.args, raw.returncode, _decode_console(raw.stdout), _decode_console(raw.stderr)
    )


def _is_missing_task(output: str) -> bool:
    low = output.lower()
    return any(tok in low for tok in ("cannot find", "does not exist", "找不到", "不存在"))


def _is_running_state(state: str) -> bool:
    low = state.strip().lower()
    return low == "running" or "正在运行" in state


def _parse_csv_status(stdout: str) -> str:
    for row in csv.reader(io.StringIO(stdout)):
        if len(row) >= 3 and row[2].strip():
            return row[2].strip()
    return ""


def _query_task(label: str) -> tuple[str, str]:
    """Return ('ok', state), ('missing', ''), or ('error', detail) without depending on localized labels."""
    out = schtasks("/Query", "/TN", label, "/FO", "CSV", "/NH")
    if out.returncode == 0:
        return "ok", _parse_csv_status(out.stdout) or "已安装"
    detail = (out.stderr or out.stdout).strip()
    if _is_missing_task(detail):
        return "missing", ""
    return "error", detail or f"exit {out.returncode}"


def install() -> int:
    if sys.platform != "win32":
        print("此脚本仅用于 Windows；macOS 请使用 python scripts/recall_launchd.py install", file=sys.stderr)
        return 2
    data = _data_root()
    run_dir = data / "run"
    logs_dir = data / "logs"
    run_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    failed = False
    for label, spec in services().items():
        schtasks("/End", "/TN", label)
        launcher = run_dir / f"{label}.cmd"
        xml_path = run_dir / f"{label}.xml"
        launcher.write_text(launcher_script(label, spec), encoding="utf-8")
        xml_path.write_text(task_xml(label, launcher), encoding="utf-16")
        created = schtasks("/Create", "/TN", label, "/XML", str(xml_path), "/F")
        if created.returncode != 0:
            failed = True
            print(f"{label}: 注册失败 {(created.stderr or created.stdout).strip()}")
            continue
        started = schtasks("/Run", "/TN", label)
        if started.returncode != 0:
            failed = True
        print(f"{label}: {'已启动' if started.returncode == 0 else '启动失败 ' + (started.stderr or started.stdout).strip()}")
    print(f"日志在 {logs_dir}；用 python scripts/recall_doctor.py 检查。")
    return 1 if failed else 0


def uninstall() -> int:
    if sys.platform != "win32":
        print("此脚本仅用于 Windows", file=sys.stderr)
        return 2
    run_dir = _data_root() / "run"
    failed = False
    for label in ("RecallWeb", "RecallWorker", "RecallOllama"):
        kind, state = _query_task(label)
        if kind == "error":
            failed = True
            print(f"{label}: 查询失败，已保留启动文件：{state}")
            continue
        if kind == "missing":
            (run_dir / f"{label}.cmd").unlink(missing_ok=True)
            (run_dir / f"{label}.xml").unlink(missing_ok=True)
            continue
        ended = schtasks("/End", "/TN", label)
        if ended.returncode != 0 and _is_running_state(state):
            failed = True
            print(f"{label}: 停止失败，已保留启动文件：{(ended.stderr or ended.stdout).strip()}")
            continue
        deleted = schtasks("/Delete", "/TN", label, "/F")
        if deleted.returncode != 0:
            failed = True
            print(f"{label}: 移除失败，已保留启动文件：{(deleted.stderr or deleted.stdout).strip()}")
            continue
        (run_dir / f"{label}.cmd").unlink(missing_ok=True)
        (run_dir / f"{label}.xml").unlink(missing_ok=True)
        print(f"{label}: 已停止并移除")
    return 1 if failed else 0


def status() -> int:
    if sys.platform != "win32":
        print("此脚本仅用于 Windows", file=sys.stderr)
        return 2
    failed = False
    for label in services():
        kind, value = _query_task(label)
        if kind == "missing":
            print(f"{label}: 未安装")
        elif kind == "error":
            failed = True
            print(f"{label}: 查询失败（{value}）")
        else:
            print(f"{label}: {value}")
    return 1 if failed else 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "status"
    raise SystemExit({"install": install, "uninstall": uninstall, "status": status}.get(command, status)())
