"""Generic CLI agent runner: command assembly, prompt handling, output parsing,
timeout/cancel, env stripping and structured-output degradation (design P1).

The Claude config is covered by tests/test_brain_gateway.py (exact pinned flags);
these tests drive custom AgentConfigs through the generic runner.
"""
import json
import stat
import sys
import threading
import time

import pytest

from app.gateway import agent_cli, cancel, providers
from app.gateway.agents import AgentConfig, all_agents, get, register
from app.gateway.config import PROTOCOL_AGENT_CLI, ModelSpec, reset_config_cache

FAKE = r'''#!{python}
import json, os, sys
args = sys.argv[1:]
record = {{"args": args, "cwd": os.getcwd(), "stdin": sys.stdin.read(), "cwd_files": os.listdir("."),
          "sensitive": [k for k in ("ANTHROPIC_API_KEY", "MY_API_KEY", "MY_TOKEN") if k in os.environ]}}
open({log!r}, "a").write(json.dumps(record) + "\n")
mode = os.environ.get("FAKE_AGENT_MODE", "ok")
if mode == "ok":
    if "--json-schema" in args:
        out = {{"type": "result", "is_error": False, "result": "plain text",
               "structured_output": {{"summary_zh": "摘要", "points": ["一"]}},
               "usage": {{"input_tokens": 10, "output_tokens": 7}}}}
        print(json.dumps(out))
    else:
        print(json.dumps({{"type": "result", "is_error": False, "result": "plain text",
                          "usage": {{"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}}}}))
elif mode == "raw":
    print("raw answer text")
elif mode == "slow":
    import time; time.sleep(30)
    print("too late")
elif mode == "limit":
    print("usage limit reached"); sys.exit(1)
'''


@pytest.fixture
def fake_bin(tmp_path):
    log = tmp_path / "calls.jsonl"
    path = tmp_path / "fakeagent"
    path.write_text(FAKE.format(python=sys.executable, log=str(log)))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return path, calls


@pytest.fixture
def agent_env(monkeypatch):
    for key in ("MY_API_KEY", "MY_TOKEN", "ANTHROPIC_API_KEY", "FAKE_AGENT_MODE"):
        monkeypatch.delenv(key, raising=False)

    def make(name, fake_path, **over):
        monkeypatch.setenv(f"RECALL_{name.upper()}_BIN", str(fake_path))
        base = dict(
            name=name,
            binary_names=(name,),
            env_bin_override=f"RECALL_{name.upper()}_BIN",
            args=("--model", "{model}", "--turns", "{max_turns}"),
            system_args=("--system", "{system_prompt}"),
            system_via_arg=True,
            prompt_via_stdin=True,
            envelope=True,
            text_key="result",
            structured_key="structured_output",
            usage_keys=("input_tokens", "cache_read_input_tokens", "output_tokens"),
            strip_env=("MY_API_KEY", "MY_TOKEN", "ANTHROPIC_API_KEY"),
            native_json_schema=True,
            schema_args=("--json-schema", "{schema}"),
            default_max_turns="1",
            schema_max_turns="3",
        )
        base.update(over)
        return register(AgentConfig(**base))
    return make


SPEC = ModelSpec(id="t", model="sonnet", protocol=PROTOCOL_AGENT_CLI, base_url="cli://t", agent="tester")


def test_command_assembly_and_prompt_modes(fake_bin, agent_env, monkeypatch):
    path, calls = fake_bin
    agent = agent_env("tester", path)
    cmd = agent_cli.build_command(agent, SPEC, system="系统提示")
    assert cmd[0] == str(path)
    assert cmd[cmd.index("--model") + 1] == "sonnet" and cmd[cmd.index("--turns") + 1] == "1"
    assert cmd[cmd.index("--system") + 1] == "系统提示"
    comp = agent_cli.call_agent_cli(agent, SPEC, system="系统提示", user="不可信的收藏内容", timeout=30)
    assert comp.content == "plain text"
    call = calls()[0]
    assert call["stdin"] == "不可信的收藏内容" and "recall-tester-" in call["cwd"] and call["cwd_files"] == []
    # no separate system flag: the runner folds the system prompt into the prompt text
    monkeypatch.setenv("FAKE_AGENT_MODE", "raw")
    folded = agent_env("folded", path, args=(), system_via_arg=False, envelope=False, text_key="",
                       structured_key="", usage_keys=())
    comp = agent_cli.call_agent_cli(folded, SPEC, system="系统", user="问题", timeout=30)
    assert comp.content == "raw answer text"
    assert calls()[-1]["stdin"].startswith("系统") and "问题" in calls()[-1]["stdin"]


def test_envelope_output_structured_json_and_prompt_arg(fake_bin, agent_env):
    path, calls = fake_bin
    agent = agent_env("tester2", path, prompt_via_stdin=False, args=("--model", "{model}", "{prompt}"),
                      system_via_arg=False)
    comp = agent_cli.call_agent_cli(agent, SPEC, system="s", user="不可信的收藏内容", timeout=30)
    assert (comp.content, comp.prompt_tokens, comp.completion_tokens) == ("plain text", 15, 7)
    assert calls()[0]["stdin"] == "" and "不可信的收藏内容" in calls()[0]["args"][-1]
    comp = agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=30, json_schema={"type": "object"})
    assert json.loads(comp.content) == {"summary_zh": "摘要", "points": ["一"]}
    args = calls()[-1]["args"]
    assert json.loads(args[args.index("--json-schema") + 1]) == {"type": "object"}  # native schema flag
    assert any(part.endswith("u") for part in args)  # the folded prompt travels as an argument


def test_non_native_agent_gets_the_schema_in_the_prompt(fake_bin, agent_env, monkeypatch):
    """No schema CLI flag is invented for an agent that does not declare one: the
    requirement travels with the prompt and the gateway validates the answer."""
    monkeypatch.setenv("FAKE_AGENT_MODE", "raw")
    path, calls = fake_bin
    agent = agent_env("noflag", path, args=(), system_via_arg=False, native_json_schema=False,
                      envelope=False, text_key="", structured_key="", usage_keys=())
    comp = agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=30,
                                    json_schema={"type": "object", "properties": {"a": {"type": "string"}}})
    assert comp.content == "raw answer text"
    stdin = calls()[-1]["stdin"]
    assert "JSON Schema" in stdin and '"a"' in stdin  # the schema rides with the prompt
    assert "s\n" in stdin  # the system prompt was folded in too
    assert calls()[-1]["args"] == []  # and no --json-schema was invented


def test_env_is_stripped_before_the_agent_runs(fake_bin, agent_env, monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "sk-leak")
    monkeypatch.setenv("MY_TOKEN", "tok-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-leak")
    monkeypatch.setenv("FAKE_AGENT_MODE", "raw")
    path, calls = fake_bin
    agent = agent_env("stripped", path, args=(), system_via_arg=False, envelope=False,
                      text_key="", structured_key="", usage_keys=())
    agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=30)
    assert calls()[-1]["sensitive"] == []  # every listed billing key is gone


def test_timeout_and_cancel_kill_the_agent(fake_bin, agent_env, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "slow")
    path, calls = fake_bin
    agent = agent_env("slowpoke", path, args=(), system_via_arg=False, envelope=False,
                      text_key="", structured_key="", usage_keys=())
    with pytest.raises(providers.ProviderError) as exc:
        agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=0.8)
    assert exc.value.kind == "timeout"

    stop = threading.Event()
    cancel.bind(stop)
    threading.Timer(0.6, stop.set).start()
    started = time.monotonic()
    try:
        with pytest.raises(providers.ProviderError) as exc:
            agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=60)
    finally:
        cancel.bind(threading.Event())
    assert exc.value.kind == "cancelled" and time.monotonic() - started < 5


def test_failures_are_classified(fake_bin, agent_env, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "limit")
    path, calls = fake_bin
    agent = agent_env("limited", path)
    with pytest.raises(providers.ProviderError) as exc:
        agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=30)
    assert exc.value.kind == "rate_limited" and exc.value.retry_after == 600


def test_unverified_template_agents_are_blocked_at_run_time(fake_bin, agent_env):
    """A needs_help_check template must never drive a real workload: verify --help first."""
    path, calls = fake_bin
    agent = agent_env("placeholder", path, needs_help_check=True, verify_hint="先跑 placeholder --help")
    with pytest.raises(providers.ProviderError) as exc:
        agent_cli.call_agent_cli(agent, SPEC, system="s", user="u", timeout=30)
    assert exc.value.kind == "bad_request"
    assert "needs_help_check" in str(exc.value) and "placeholder --help" in str(exc.value)
    assert calls() == []  # the process never started
    for name in ("gemini", "mimo", "kimi"):  # the built-in templates ship blocked too
        assert get(name).needs_help_check


def test_gateway_config_requires_a_registered_agent(monkeypatch):
    from app.gateway.config import ConfigError, get_config

    monkeypatch.setenv("LLM_CONFIG_JSON", json.dumps({
        "models": {"m": {"protocol": "agent_cli", "agent": "ghost", "model": "x"}}}))
    reset_config_cache()
    with pytest.raises(ConfigError, match="unknown agent"):
        get_config()
    monkeypatch.setenv("LLM_CONFIG_JSON", json.dumps({
        "models": {"m": {"protocol": "agent_cli", "model": "x"}}}))
    reset_config_cache()
    with pytest.raises(ConfigError, match="needs an"):
        get_config()
    monkeypatch.delenv("LLM_CONFIG_JSON", raising=False)
    reset_config_cache()


def test_recall_llm_agent_switch_selects_any_agent(monkeypatch):
    assert {"claude", "gemini", "mimo", "kimi"} <= set(all_agents())  # built-in templates registered
    monkeypatch.setenv("RECALL_LLM_AGENT", "gemini")
    monkeypatch.delenv("RECALL_LLM_CLAUDE_CLI", raising=False)
    reset_config_cache()
    from app.gateway.config import get_config

    chain = get_config().task_chain("brain_answer", "strong")
    assert chain[0].id == "agent-cli-gemini" and chain[0].agent == "gemini"
    assert chain[0].model == "sonnet"  # the alias maps through the agent's models table
    assert get("gemini").models["sonnet"] == "gemini-2.5-pro"
    monkeypatch.delenv("RECALL_LLM_AGENT", raising=False)
    reset_config_cache()


def test_schema_failure_retries_once_then_moves_to_the_next_model(monkeypatch):
    """Local validation for non-native agents: one retry, then the chain's next model."""
    from pydantic import BaseModel

    from app.gateway import core

    class Out(BaseModel):
        summary_zh: str

    good = providers.Completion(content='{"summary_zh": "好的"}')
    bad = providers.Completion(content='{"wrong": 1}')
    calls = []

    def fake_call(spec, **kw):
        calls.append(spec.id)
        return bad if len(calls) <= 2 else good  # the first model fails twice (initial + retry)

    monkeypatch.setattr(providers, "call", fake_call)
    monkeypatch.setenv("X_API_KEY", "k")
    monkeypatch.setenv("LLM_CONFIG_JSON", json.dumps({
        "models": {"a1": {"protocol": "openai", "base_url": "https://a.test/v1", "api_key_env": "X_API_KEY"},
                   "a2": {"protocol": "openai", "base_url": "https://b.test/v1", "api_key_env": "X_API_KEY"}},
        "task_chains": {"t_retry": ["a1", "a2"]}}))
    reset_config_cache()
    res = core.complete("s", "u", tier="strong", task="t_retry", kind="json", response_model=Out)
    assert res.ok and json.loads(res.content) == {"summary_zh": "好的"}
    assert calls == ["a1", "a1", "a2"]  # one retry on the first model, then the next
    monkeypatch.delenv("LLM_CONFIG_JSON", raising=False)
    reset_config_cache()


def test_claude_template_keeps_the_pinned_invocation(fake_bin, agent_env, monkeypatch):
    """The built-in Claude config must stay byte-for-byte the old claude_cli behaviour."""
    from app.gateway.agents.claude import CLAUDE, SAFE_FLAGS

    path, calls = fake_bin
    monkeypatch.setenv("RECALL_CLAUDE_BIN", str(path))
    spec = ModelSpec(id="c", model="sonnet", protocol="claude_cli", base_url="cli://claude")
    cmd = agent_cli.build_command(CLAUDE, spec, system="系统提示")
    assert cmd[1:] == ["-p", "--model", "sonnet", *SAFE_FLAGS, "--system-prompt", "系统提示"]
    schema_cmd = agent_cli.build_command(CLAUDE, spec, system="s", json_schema={"type": "object"})
    assert schema_cmd[schema_cmd.index("--max-turns") + 1] == "3"
    assert json.loads(schema_cmd[schema_cmd.index("--json-schema") + 1]) == {"type": "object"}
    assert CLAUDE.native_json_schema and CLAUDE.schema_args == ("--json-schema", "{schema}")
    assert "ANTHROPIC_API_KEY" in CLAUDE.strip_env


def test_agy_template_uses_verified_flags_and_json_envelope(fake_bin, agent_env, monkeypatch):
    """The built-in agy config is verified against `agy 1.6.3`: native schema + JSON envelope."""
    path, calls = fake_bin
    monkeypatch.setenv("RECALL_AGY_BIN", str(path))
    agy = get("agy")
    assert agy is not None and not agy.needs_help_check
    spec = ModelSpec(id="agent-cli-agy", model="sonnet", protocol="agent_cli", base_url="cli://agy", agent="agy")
    comp = agent_cli.call_agent_cli(agy, spec, system="SYS", user="USR", timeout=30,
                                    json_schema={"type": "object", "properties": {"summary_zh": {"type": "string"}}})
    assert json.loads(comp.content) == {"summary_zh": "摘要", "points": ["一"]}
    assert comp.prompt_tokens == 10 and comp.completion_tokens == 7
    args = calls()[0]["args"]
    assert "--output-format" in args and "json" in args
    assert "--disable-slash-commands" in args and "--no-server" in args
    assert "--json-schema" in args
    assert "SYS\n\nUSR" in args
    assert "OPENAI_API_KEY" in agy.strip_env and "RELAY_API_KEY" in agy.strip_env


