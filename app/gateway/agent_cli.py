"""Generic runner for command-line agents (the gateway's ``agent_cli`` protocol).

One ``AgentConfig`` (``app/gateway/agents/``) per tool; this module turns it into
a subprocess call and back into a ``Completion``. Security rules match the old
Claude-only runner: the CLI gets no API-billing keys (``strip_env``), runs in an
empty temporary working directory, and a cancelled caller kills the process at
once (``app.gateway.cancel``).

Structured output: only an agent whose config declares ``native_json_schema``
receives the schema as a CLI argument; every other agent gets the JSON Schema
appended to the prompt and the gateway validates the answer locally (a parse
failure retries once, then the chain moves to the next model — see
``app.gateway.core``).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from typing import Any, Optional

from app.gateway.agents import AgentConfig
from app.gateway.config import ModelSpec


def binary(agent: AgentConfig) -> str:
    configured = (os.getenv(agent.env_bin_override) or "").strip() if agent.env_bin_override else ""
    if configured:
        return configured if os.access(configured, os.X_OK) else ""
    for name in agent.binary_names:
        found = shutil.which(name)
        if found:
            return found
    return ""


def available(agent: AgentConfig) -> bool:
    return bool(binary(agent))


def cli_model(agent: AgentConfig, spec: ModelSpec) -> str:
    return agent.models.get(spec.model, spec.model)


def build_command(agent: AgentConfig, spec: ModelSpec, *, system: str,
                  json_schema: Optional[dict[str, Any]] = None) -> list[str]:
    """argv for one call. Placeholders are plain text replacements, so a JSON
    schema full of braces never trips up a format parser."""
    schema = json.dumps(json_schema, ensure_ascii=False) if json_schema is not None else ""
    max_turns = agent.schema_max_turns if (json_schema is not None and agent.schema_max_turns) else agent.default_max_turns
    values = {"{model}": cli_model(agent, spec), "{system_prompt}": system,
              "{max_turns}": max_turns, "{schema}": schema}

    def fill(parts: tuple[str, ...]) -> list[str]:
        out = [p for part in parts for p in (part,)]
        for token, value in values.items():
            out = [p.replace(token, value) for p in out]
        return out

    cmd = [binary(agent), *fill(agent.args)]
    if agent.system_via_arg:
        cmd += fill(agent.system_args)
    if json_schema is not None and agent.native_json_schema:
        cmd += fill(agent.schema_args)
    return cmd


def _with_prompt_schema(user: str, json_schema: dict[str, Any]) -> str:
    return (user + "\n\n输出必须是符合下面 JSON Schema 的单个 JSON 对象，除 JSON 外不要输出任何其他文字：\n"
            + json.dumps(json_schema, ensure_ascii=False))


def _env(agent: AgentConfig) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in agent.strip_env}
    env.update(agent.extra_env)
    return env


def _run(agent: AgentConfig, cmd: list[str], user: str, cwd: str, timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run(), except that a cancelled call kills the CLI at once
    instead of letting it finish an answer nobody waits for (and hold a slot)."""
    from app.gateway import cancel
    from app.gateway.providers import ProviderError

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=cwd, env=_env(agent), text=True)
    deadline = time.monotonic() + timeout
    first = True
    while True:
        try:
            out, err = proc.communicate(input=user if first else None, timeout=0.5)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            first = False
            if cancel.requested() or time.monotonic() >= deadline:
                proc.kill()
                proc.communicate()
                if cancel.requested():
                    raise ProviderError("cancelled", "the caller stopped waiting") from None
                raise subprocess.TimeoutExpired(cmd, timeout) from None
        except BaseException:
            proc.kill()
            proc.communicate()
            raise


def _classify_failure(agent: AgentConfig, message: str, proc: subprocess.CompletedProcess, envelope: dict) -> None:
    from app.gateway.providers import ProviderError

    lowered = message.lower()
    hints = ("rate limit", "usage limit", *agent.stop_message_hints)
    if ("rate" in lowered and "limit" in lowered) or any(h in lowered for h in hints):
        raise ProviderError("rate_limited", message, retry_after=600)
    if "login" in lowered or "auth" in lowered or "credential" in lowered:
        raise ProviderError("auth", message)
    kind = f" {envelope['subtype']}" if envelope.get("subtype") else ""  # e.g. error_max_turns, for the logs
    raise ProviderError("server", message or f"exit {proc.returncode}{kind}")


def call_agent_cli(agent: AgentConfig, spec: ModelSpec, *, system: str, user: str, timeout: float,
                   json_schema: Optional[dict[str, Any]] = None, **_: Any):
    from app.gateway.providers import Completion, ProviderError

    if agent.needs_help_check:
        # An unverified template must never silently drive a real workload: its flags are
        # guesses, and its tools are not confirmed disabled. Verify against --help first.
        raise ProviderError(
            "bad_request",
            f"{agent.name} CLI 的参数模板还没按 --help 核对，拒绝运行："
            f"核对 app/gateway/agents/{agent.name}.py 并把 needs_help_check 改为 False 后再用。{agent.verify_hint}",
        )
    if not available(agent):
        raise ProviderError("no_key", f"{agent.name} CLI not found")
    prompt = user
    if json_schema is not None and not agent.native_json_schema:
        prompt = _with_prompt_schema(user, json_schema)
    if not agent.system_via_arg:  # no separate system flag: fold it into the prompt
        prompt = f"{system}\n\n{prompt}"
        system = ""
    cmd = build_command(agent, spec, system=system, json_schema=json_schema if agent.native_json_schema else None)
    if agent.prompt_via_stdin:
        stdin_text = prompt
    elif any("{prompt}" in part for part in agent.args):
        stdin_text = ""
        cmd = [part.replace("{prompt}", prompt) for part in cmd]
    else:
        stdin_text = ""
        cmd.append(prompt)
    with tempfile.TemporaryDirectory(prefix=f"recall-{agent.name}-") as cwd:
        try:
            proc = _run(agent, cmd, stdin_text, cwd, max(5.0, timeout))
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("timeout", f"{agent.name} CLI timed out") from exc
        except OSError as exc:
            raise ProviderError("connect", f"{agent.name} CLI failed to start: {type(exc).__name__}") from exc
    stdout = proc.stdout or ""
    envelope: dict[str, Any] = {}
    if agent.envelope:
        try:
            data = json.loads(stdout or "{}")
        except json.JSONDecodeError:
            data = {}
        envelope = data if isinstance(data, dict) else {}
        structured = envelope.get(agent.structured_key) if agent.structured_key else None
        content = json.dumps(structured, ensure_ascii=False) if structured is not None else str(envelope.get(agent.text_key) or "")
        if proc.returncode != 0 or envelope.get(agent.is_error_key):
            # The reason may be only in stdout when it is not the JSON result (e.g. a crash or a CLI
            # notice): keep its tail, or the failure reads as a bare "exit 1" (redacted downstream).
            raw_tail = "" if envelope else " ".join(stdout.split())[-200:]
            message = str(envelope.get(agent.text_key) or (proc.stderr or "").strip() or raw_tail or "")[-200:]
            _classify_failure(agent, message, proc, envelope)
        if isinstance(envelope.get("permission_denials"), list) and envelope["permission_denials"]:
            # The model tried to use a tool despite having none: treat as a failed call.
            raise ProviderError("bad_request", f"{agent.name} CLI attempted a tool call")
    else:
        content = stdout.strip()
        if proc.returncode != 0:
            message = (proc.stderr or "").strip()[-200:] or " ".join(stdout.split())[-200:]
            _classify_failure(agent, message, proc, envelope)
    usage = envelope.get("usage") or {}
    prompt_tokens = (sum(int(usage.get(k) or 0) for k in agent.usage_keys[:-1]) or None) if agent.usage_keys else None
    completion = usage.get(agent.usage_keys[-1]) if agent.usage_keys else None
    return Completion(content=content.strip(), prompt_tokens=prompt_tokens,
                      completion_tokens=completion, finish_reason=str(envelope.get("subtype") or ""))
