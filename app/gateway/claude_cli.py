"""Gateway protocol ``claude_cli``: the local Claude Code CLI as a text-in, JSON-out model.

Kept as a compatibility layer over the generic runner (``app.gateway.agent_cli``);
the Claude invocation itself is one more ``AgentConfig`` (``app/gateway/agents/claude.py``).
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

import shutil  # re-exported: tests patch claude_cli.shutil.which
from typing import Any, Optional

from app.gateway import agent_cli
from app.gateway.agents.claude import SCHEMA_MAX_TURNS, SAFE_FLAGS, _STRIPPED_ENV, CLAUDE
from app.gateway.config import ModelSpec

__all__ = ["binary", "available", "build_command", "call_claude_cli", "SAFE_FLAGS", "SCHEMA_MAX_TURNS"]


def binary() -> str:
    return agent_cli.binary(CLAUDE)


def available() -> bool:
    return agent_cli.available(CLAUDE)


def build_command(spec: ModelSpec, system: str, json_schema: Optional[dict[str, Any]] = None) -> list[str]:
    return agent_cli.build_command(CLAUDE, spec, system=system, json_schema=json_schema)


def call_claude_cli(spec: ModelSpec, *, system: str, user: str, timeout: float,
                    json_schema: Optional[dict[str, Any]] = None, **_: Any):
    return agent_cli.call_agent_cli(CLAUDE, spec, system=system, user=user, timeout=timeout,
                                    json_schema=json_schema)
