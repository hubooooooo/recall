"""Claude Code CLI agent config — byte-for-byte the behaviour of the original
``app/gateway/claude_cli.py`` (fixed safe flags, schema over ``--json-schema``).

Tests pin the exact invocation (tests/test_brain_gateway.py, tests/test_agent_cli.py):
``--tools ""`` disables every built-in tool, ``--strict-mcp-config`` and
``--setting-sources ""`` keep settings and hooks out, ``--no-session-persistence``
and ``--max-turns 1`` (3 with a schema) bound the run, and the user prompt goes
in on stdin with an empty temporary working directory.
"""
from __future__ import annotations

from app.gateway.agents import AgentConfig, register

# Kept public: tests and docs refer to these exact flags (with --max-turns 1; 3 with a schema).
SAFE_FLAGS = ("--output-format", "json", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
              "--no-session-persistence", "--max-turns", "1")
SCHEMA_MAX_TURNS = "3"
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                 "CLAUDE_CODE_USE_VERTEX")

CLAUDE = register(AgentConfig(
    name="claude",
    binary_names=("claude",),
    env_bin_override="RECALL_CLAUDE_BIN",
    args=("-p", "--model", "{model}", "--output-format", "json", "--tools", "", "--strict-mcp-config",
          "--setting-sources", "", "--no-session-persistence", "--max-turns", "{max_turns}"),
    system_args=("--system-prompt", "{system_prompt}"),
    system_via_arg=True,
    prompt_via_stdin=True,
    native_json_schema=True,
    schema_args=("--json-schema", "{schema}"),
    default_max_turns="1",
    schema_max_turns=SCHEMA_MAX_TURNS,
    strip_env=_STRIPPED_ENV,
    extra_env={"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
    timeout=180.0,
    max_concurrency=2,
    envelope=True,
    is_error_key="is_error",
    text_key="result",
    structured_key="structured_output",
    usage_keys=("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"),
    verify_hint="claude --version；登录状态用 claude auth status（自检会读它）",
    stop_message_hints=("rate limit", "usage limit"),
))
