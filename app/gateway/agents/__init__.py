"""Registry of CLI agent configs for the gateway's ``agent_cli`` protocol.

One config per command-line coding agent (Claude Code, Gemini CLI, MIMO CLI, …).
Adding a tool means adding one module that defines an ``AgentConfig`` and
registering it — the runner (``app.gateway.agent_cli``) and the main flow do not
change. The built-in templates for tools other than Claude mark every argument
that has not yet been verified against that tool's ``--help`` with
``needs_help_check=True``; run ``verify_hint`` to confirm before relying on them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class AgentConfig:
    """How to drive one CLI agent as a text-in, JSON-out model."""

    name: str
    binary_names: tuple[str, ...]          # looked up on PATH in order
    args: tuple[str, ...]                  # argv after the binary; {model} {system_prompt} {max_turns} {schema}
    system_via_arg: bool = True            # False: the runner prepends the system prompt to the user text
    system_args: tuple[str, ...] = ("--system-prompt", "{system_prompt}")
    prompt_via_stdin: bool = True          # False: {prompt} in args, else appended as the final argument
    models: dict[str, str] = field(default_factory=dict)  # gateway model name -> CLI model name
    native_json_schema: bool = False       # True: the schema goes to the CLI (see schema_args)
    schema_args: tuple[str, ...] = ()      # appended when a schema is passed; {schema} is the JSON text
    default_max_turns: str = ""            # {max_turns} without a schema ("" = no such placeholder)
    schema_max_turns: str = ""             # {max_turns} while a schema is active (Claude needs 3)
    strip_env: tuple[str, ...] = ()        # keys removed before running (never leak API billing keys)
    extra_env: dict[str, str] = field(default_factory=dict)
    timeout: float = 180.0
    max_concurrency: int = 2
    envelope: bool = True                  # stdout is a JSON envelope; False: stdout is the text itself
    is_error_key: str = "is_error"
    text_key: str = "result"               # plain-text answer inside the envelope
    structured_key: str = "structured_output"  # native schema answer; "" = never present
    usage_keys: tuple[str, ...] = ("input_tokens", "cache_creation_input_tokens",
                                   "cache_read_input_tokens", "output_tokens")
    env_bin_override: str = ""             # e.g. RECALL_CLAUDE_BIN
    verify_hint: str = ""                  # what the self-check runs / tells the owner
    needs_help_check: bool = False         # args are a template: verify against the tool's --help first
    stop_message_hints: tuple[str, ...] = ()  # extra phrases that mark "rate limited" in an error body
    _DOC_ONLY: bool = False                # a template kept for reference, never auto-selected


_REGISTRY: dict[str, AgentConfig] = {}


def register(config: AgentConfig) -> AgentConfig:
    _REGISTRY[config.name] = config
    return config


def get(name: str) -> Optional[AgentConfig]:
    _load_builtins()
    return _REGISTRY.get(name)


def all_agents() -> dict[str, AgentConfig]:
    _load_builtins()
    return dict(_REGISTRY)


_loaded = False


def _load_builtins() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    from app.gateway.agents import agy, claude, gemini, kimi, mimo  # noqa: F401 - register on import
