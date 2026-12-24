"""MIMO CLI agent template.

The argument template is a placeholder marked ``needs_help_check``: run
``mimo --help`` and fill in ``args`` / ``schema_args`` before using it. Nothing
here is assumed from memory — an unverified template must not silently drive a
real workload.
"""
from __future__ import annotations

from app.gateway.agents import AgentConfig, register

MIMO = register(AgentConfig(
    name="mimo",
    binary_names=("mimo",),
    env_bin_override="RECALL_MIMO_BIN",
    args=("-p", "{prompt}", "--model", "{model}"),   # TODO verify against mimo --help
    system_via_arg=False,                            # TODO verify: no confirmed separate system flag
    prompt_via_stdin=False,
    models={"sonnet": "mimo-pro", "haiku": "mimo-flash"},  # TODO verify model names
    native_json_schema=False,
    strip_env=(),
    timeout=180.0,
    max_concurrency=2,
    envelope=False,
    text_key="",
    structured_key="",
    usage_keys=(),
    verify_hint="mimo --help 核对参数模板，mimo --version 确认可用；改 app/gateway/agents/mimo.py",
    needs_help_check=True,
))
