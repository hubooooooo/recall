"""Gateway protocol ``claude_cli``: the local Claude Code CLI as a text-in, JSON-out model.

Uses the machine's Claude subscription (``claude -p``) instead of an API key.
Saved content is untrusted, so the CLI runs with no capabilities (validated in
V1, docs/第二大脑-验证报告.md):

* ``--tools ""``                  every built-in tool disabled;
* ``--strict-mcp-config``         no MCP servers (none are passed);
* ``--setting-sources ""``        user/project settings, hooks and CLAUDE.md ignored;
* ``--no-session-persistence --max-turns 1`` (3 with a JSON schema, see below);
* an empty temporary working directory, and ANTHROPIC_API_KEY removed so the
  subscription login is used rather than metered API billing.

With a JSON schema, ``--json-schema`` constrains the output; the result is read
from ``structured_output`` and re-serialised, so the gateway's own validation
(response_model) still runs on it. The CLI delivers structured output through its
own internal output step, which can take a second turn (and a third when the first
draft fails the schema); with one turn such calls ended in ``error_max_turns``
(2026-12-01: every chat answer, and about 7% of background calls, fell back to the
strong tier after ~20 s). Built-in tools stay disabled, so the extra turns can
only retry the output.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from app.gateway.config import ModelSpec

# Fixed flags; tests assert these stay present.
SCHEMA_MAX_TURNS = "3"
SAFE_FLAGS = ("--output-format", "json", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
              "--no-session-persistence", "--max-turns", "1")
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                 "CLAUDE_CODE_USE_VERTEX")


def binary() -> str:
    configured = (os.getenv("RECALL_CLAUDE_BIN") or "").strip()
    if configured:
        return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else ""
    return shutil.which("claude") or ""


def available() -> bool:
    return bool(binary())


def command_prefix(exe: Optional[str] = None) -> list[str]:
    """Resolve Windows .cmd/.bat shims to their underlying binary so cmd.exe does not
    truncate multi-line --system-prompt arguments at the first newline."""
    target = exe or binary()
    if not target:
        return []
    if sys.platform != "win32" or Path(target).suffix.lower() not in (".cmd", ".bat"):
        return [target]
    return _unwrap_windows_shim(Path(target))


def _unwrap_windows_shim(shim: Path) -> list[str]:
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [str(shim)]
    base = shim.parent
    # npm binary shim, e.g. "%dp0%\node_modules\@anthropic-ai\claude-code\bin\claude.exe" %*
    m = re.search(r'"%(?:~?dp0)%\\([^"\r\n]+\.exe)"\s+%\*', text, re.I)
    if m:
        resolved = (base / m.group(1).replace("\\", "/")).resolve()
        if resolved.is_file():
            return [str(resolved)]
    # npm JS shim, e.g. "%_prog%" "%dp0%\node_modules\@anthropic-ai\claude-code\cli.js" %*
    m = re.search(r'"%(?:~?dp0)%\\([^"\r\n]+\.(?:js|mjs|cjs))"\s+%\*', text, re.I)
    if m:
        resolved = (base / m.group(1).replace("\\", "/")).resolve()
        node = str(base / "node.exe") if (base / "node.exe").is_file() else (shutil.which("node") or "")
        if resolved.is_file() and node:
            return [node, str(resolved)]
    # Explicit two-path wrapper, e.g. "C:\...\python.exe" "C:\...\script.py" %*
    m = re.search(r'^\s*"([^"\r\n]+)"\s+"([^"\r\n]+)"\s+%\*\s*$', text, re.M)
    if m and Path(m.group(1)).is_file() and Path(m.group(2)).is_file():
        return [m.group(1), m.group(2)]
    return [str(shim)]


def build_command(spec: ModelSpec, system: str, json_schema: Optional[dict[str, Any]] = None) -> list[str]:
    cmd = [*command_prefix(), "-p", "--model", spec.model, *SAFE_FLAGS, "--system-prompt", system]
    if json_schema is not None:
        cmd[cmd.index("--max-turns") + 1] = SCHEMA_MAX_TURNS
        cmd += ["--json-schema", json.dumps(json_schema, ensure_ascii=False)]
    return cmd


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    return env


def _kill_process(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    try:
        proc.kill()
    except OSError:
        pass


def _run(cmd: list[str], user: str, cwd: str, timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run(), except that a cancelled call (app.gateway.cancel) kills the CLI at once
    instead of letting it finish an answer nobody waits for (and hold a model slot meanwhile)."""
    from app.gateway import cancel
    from app.gateway.providers import ProviderError

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=cwd, env=_env(), text=True, encoding="utf-8", errors="replace")
    deadline = time.monotonic() + timeout
    first = True
    while True:
        try:
            out, err = proc.communicate(input=user if first else None, timeout=0.5)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            first = False
            if cancel.requested() or time.monotonic() >= deadline:
                _kill_process(proc)
                proc.communicate()
                if cancel.requested():
                    raise ProviderError("cancelled", "the caller stopped waiting") from None
                raise subprocess.TimeoutExpired(cmd, timeout) from None
        except BaseException:
            _kill_process(proc)
            proc.communicate()
            raise


def call_claude_cli(spec: ModelSpec, *, system: str, user: str, timeout: float,
                    json_schema: Optional[dict[str, Any]] = None, **_: Any):
    from app.gateway.providers import Completion, ProviderError

    if not available():
        raise ProviderError("no_key", "claude CLI not found")
    with tempfile.TemporaryDirectory(prefix="recall-claude-") as cwd:
        try:
            proc = _run(build_command(spec, system, json_schema), user, cwd, max(5.0, timeout))
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("timeout", "claude CLI timed out") from exc
        except OSError as exc:
            raise ProviderError("connect", f"claude CLI failed to start: {type(exc).__name__}") from exc
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if proc.returncode != 0 or data.get("is_error"):
        # The reason may be only in stdout when it is not the JSON result (e.g. a crash or a CLI
        # notice): keep its tail, or the failure reads as a bare "exit 1" (redacted downstream).
        raw_tail = "" if data else " ".join((proc.stdout or "").split())[-200:]
        message = str(data.get("result") or (proc.stderr or "").strip() or raw_tail or "")[-200:]
        lowered = message.lower()
        if "rate" in lowered and "limit" in lowered or "usage limit" in lowered:
            raise ProviderError("rate_limited", message, retry_after=600)
        if "login" in lowered or "auth" in lowered or "credential" in lowered:
            raise ProviderError("auth", message)
        kind = f" {data['subtype']}" if data.get("subtype") else ""  # e.g. error_max_turns, for the logs
        raise ProviderError("server", message or f"exit {proc.returncode}{kind}")
    if data.get("permission_denials"):
        # The model tried to use a tool despite having none: treat as a failed call.
        raise ProviderError("bad_request", "claude CLI attempted a tool call")
    structured = data.get("structured_output")
    content = json.dumps(structured, ensure_ascii=False) if structured is not None else str(data.get("result") or "")
    usage = data.get("usage") or {}
    prompt = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                  "cache_read_input_tokens")) or None
    return Completion(content=content.strip(), prompt_tokens=prompt,
                      completion_tokens=usage.get("output_tokens"), finish_reason=str(data.get("subtype") or ""))
