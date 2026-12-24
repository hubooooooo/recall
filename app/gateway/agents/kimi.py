"""Kimi CLI agent template.

The argument template is a placeholder marked ``needs_help_check``: run
``kimi --help`` (or whatever the Kimi CLI binary is called) and fill in
``args`` / ``schema_args`` before using it.
"""
from __future__ import annotations

from app.gateway.agents import AgentConfig, register

KIMI = register(AgentConfig(
    name="kimi",
    binary_names=("kimi", "kimi-cli"),
    env_bin_override="RECALL_KIMI_BIN",
    args=("-p", "{prompt}", "--model", "{model}"),   # TODO verify against kimi --help
    system_via_arg=False,                            # TODO verify: no confirmed separate system flag
    prompt_via_stdin=False,
    models={"sonnet": "kimi-k3", "haiku": "kimi-k2.6"},  # TODO verify model names
    native_json_schema=False,
    strip_env=("MOONSHOT_API_KEY", "KIMI_API_KEY"),
    timeout=180.0,
    max_concurrency=2,
    envelope=False,
    text_key="",
    structured_key="",
    usage_keys=(),
    verify_hint="kimi --help 核对参数模板，kimi --version 确认可用；改 app/gateway/agents/kimi.py",
    needs_help_check=True,
))
