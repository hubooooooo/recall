"""Antigravity CLI (`agy`) agent config, verified against `agy --help` and `agy 1.6.3`.

Invokes `agy` in non-interactive print mode with JSON envelope output and native
`--json-schema` enforcement:
- `-p {prompt}`: non-interactive single turn;
- `--output-format json`: structured envelope with `response`, `structured_output`,
  and `usage` (`input_tokens`, `cache_read_tokens`, `output_tokens`);
- `--disable-slash-commands --no-server`: keeps slash-command/skill expansion out
  and avoids attaching to any interactive shared server;
- `--json-schema {schema}`: native structured output when a Pydantic schema is requested.

The default model configured in `agy` is used so `RECALL_LLM_AGENT=agy` works out
of the box regardless of which model aliases the user's account has enabled.
"""
from __future__ import annotations

from app.gateway.agents import AgentConfig, register

_STRIPPED_ENV = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "RELAY_API_KEY",
    "MOONSHOT_API_KEY", "KIMI_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY",
)

AGY = register(AgentConfig(
    name="agy",
    binary_names=("agy",),
    env_bin_override="RECALL_AGY_BIN",
    args=("--output-format", "json", "--disable-slash-commands", "--no-server", "-p", "{prompt}"),
    system_via_arg=False,
    prompt_via_stdin=False,
    native_json_schema=True,
    schema_args=("--json-schema", "{schema}"),
    strip_env=_STRIPPED_ENV,
    timeout=180.0,
    max_concurrency=2,
    envelope=True,
    is_error_key="is_error",
    text_key="response",
    structured_key="structured_output",
    usage_keys=("input_tokens", "cache_read_tokens", "output_tokens"),
    verify_hint="agy --version 确认可用；登录态由本机 agy 会话提供",
    needs_help_check=False,
))
