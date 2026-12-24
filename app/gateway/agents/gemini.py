"""Gemini CLI agent template.

Arguments below are a best-effort template and are marked ``needs_help_check``:
before relying on this agent, run ``gemini --help`` (or ``gemini-cli --help``)
and correct ``args`` / ``schema_args`` in this file or in your own registered
config. The gateway treats an unverified agent like any other: it must answer
text-in, JSON-out with the tools disabled.
"""
from __future__ import annotations

from app.gateway.agents import AgentConfig, register

GEMINI = register(AgentConfig(
    name="gemini",
    binary_names=("gemini", "gemini-cli"),
    env_bin_override="RECALL_GEMINI_BIN",
    args=("-p", "{prompt}", "--model", "{model}"),   # TODO verify: prompt may be positional or --prompt
    system_via_arg=False,                            # TODO verify: no documented separate system flag
    prompt_via_stdin=False,
    models={"sonnet": "gemini-2.5-pro", "haiku": "gemini-2.5-flash"},  # TODO verify model names
    native_json_schema=False,                        # prompt-side JSON requirement until verified
    strip_env=("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    timeout=180.0,
    max_concurrency=2,
    envelope=False,                                  # TODO verify: plain stdout; adopt --output-format json later
    text_key="",
    structured_key="",
    usage_keys=(),
    verify_hint="gemini --help 核对参数模板，gemini --version 确认可用；改 app/gateway/agents/gemini.py",
    needs_help_check=True,
))
