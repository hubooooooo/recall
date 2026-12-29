"""claude_cli protocol, brain task routing, local embeddings and the brain LLM wrapper."""
import json
import os
import stat
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from app import db
from app.data_access import brain, user_scope
from app.gateway import claude_cli, config as gcfg, core, embeddings, providers

FAKE = r'''#!{python}
import json, os, sys
args = sys.argv[1:]
record = {{"args": args, "cwd": os.getcwd(), "stdin": sys.stdin.read(),
          "has_api_key": "ANTHROPIC_API_KEY" in os.environ, "cwd_files": os.listdir(".")}}
open({log!r}, "a").write(json.dumps(record) + "\n")
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "ok":
    out = {{"type": "result", "is_error": False, "result": "plain text", "permission_denials": [],
           "usage": {{"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}}}}
    if "--json-schema" in args:
        out["structured_output"] = {{"summary_zh": "摘要", "points": ["一"]}}
elif mode == "tool":
    out = {{"type": "result", "is_error": False, "result": "x", "permission_denials": [{{"tool_name": "Bash"}}]}}
elif mode == "slow":
    import time; time.sleep(30)
    out = {{"type": "result", "is_error": False, "result": "too late", "permission_denials": []}}
elif mode == "limit":
    out = {{"type": "result", "is_error": True, "result": "Claude AI usage limit reached"}}
    print(json.dumps(out)); sys.exit(1)
print(json.dumps(out))
'''


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    log = tmp_path / "calls.jsonl"
    path = tmp_path / "claude"
    path.write_text(FAKE.format(python=sys.executable, log=str(log)))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("RECALL_CLAUDE_BIN", str(path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    gcfg.reset_config_cache()

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    yield calls
    gcfg.reset_config_cache()


SPEC = gcfg.ModelSpec(id="c", model="sonnet", protocol="claude_cli", base_url="cli://claude")


def test_cli_runs_without_tools_settings_or_api_key(fake_claude):
    comp = claude_cli.call_claude_cli(SPEC, system="系统提示", user="不可信的收藏内容", timeout=30)
    assert comp.content == "plain text" and comp.prompt_tokens == 15 and comp.completion_tokens == 7
    call = fake_claude()[0]
    args = call["args"]
    assert args[args.index("--tools") + 1] == "" and args[args.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in args and "--mcp-config" not in args
    assert args[args.index("--max-turns") + 1] == "1" and "--no-session-persistence" in args
    assert args[args.index("--system-prompt") + 1] == "系统提示" and call["stdin"] == "不可信的收藏内容"
    assert not call["has_api_key"] and call["cwd_files"] == [] and "recall-claude-" in call["cwd"]


def test_cli_structured_output_with_schema(fake_claude):
    comp = claude_cli.call_claude_cli(SPEC, system="s", user="u", timeout=30, json_schema={"type": "object"})
    assert json.loads(comp.content) == {"summary_zh": "摘要", "points": ["一"]}
    args = fake_claude()[0]["args"]
    assert json.loads(args[args.index("--json-schema") + 1]) == {"type": "object"}
    # Structured output can need a second (or retry) turn; tools stay off either way.
    assert args[args.index("--max-turns") + 1] == "3" and args[args.index("--tools") + 1] == ""


@pytest.mark.parametrize("mode,kind", [("tool", "bad_request"), ("limit", "rate_limited")])
def test_cli_failures_are_classified(fake_claude, monkeypatch, mode, kind):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(providers.ProviderError) as exc:
        claude_cli.call_claude_cli(SPEC, system="s", user="u", timeout=30)
    assert exc.value.kind == kind


def test_brain_tasks_route_to_claude_cli_only_when_enabled(fake_claude, monkeypatch):
    assert "claude-cli-sonnet" not in gcfg.build_config().models
    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    cfg = gcfg.get_config()
    chain = cfg.task_chain("brain_extract", "strong")
    assert chain[0].id == "claude-cli-sonnet" and chain[0].has_key()
    monkeypatch.setenv("RECALL_CLAUDE_BIN", "/nonexistent/claude")
    monkeypatch.setattr(claude_cli.shutil, "which", lambda name: None)
    assert not chain[0].has_key()  # no CLI on this machine -> not "configured"


def test_local_embedding_bypasses_proxy_and_needs_no_key(monkeypatch):
    monkeypatch.setenv("RECALL_EMBED_OLLAMA", "1")
    gcfg.reset_config_cache()
    spec = gcfg.get_config().embedding_model("brain_embed")
    assert (spec.model, spec.base_url, spec.api_key()) == ("bge-m3", "http://127.0.0.1:11434/v1", "local")
    client = providers._client(spec.base_url, "local")
    assert client._trust_env is False
    assert providers._client("https://api.example.com/v1", "k")._trust_env is True
    gcfg.reset_config_cache()


def test_brain_embed_falls_back_to_memory_embed_config(monkeypatch):
    monkeypatch.delenv("RECALL_EMBED_OLLAMA", raising=False)
    gcfg.reset_config_cache()
    assert gcfg.get_config().embedding_model("brain_embed").id == "siliconflow-bge-m3"


@pytest.fixture
def embedding_transport(monkeypatch):
    for name in ("RECALL_EMBED_OLLAMA", "LLM_CONFIG_FILE", "LLM_CONFIG_JSON"):
        monkeypatch.delenv(name, raising=False)
    gcfg.reset_config_cache()
    requests, response = [], {"data": [{"embedding": [0.5] * 1024}]}

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=response)

    providers.set_transport_factory(lambda: httpx.MockTransport(handle))
    yield requests, response
    providers.set_transport_factory(None)
    gcfg.reset_config_cache()


def test_brain_embedding_request_and_configured_endpoint(embedding_transport, monkeypatch):
    requests, _ = embedding_transport
    monkeypatch.setenv("SILICONFLOW_API_KEY", "test-placeholder")  # dummy value
    result = embeddings.embed_for_task("一段收藏", "brain_embed")
    assert result.model == "BAAI/bge-m3" and len(result.vector) == 1024
    assert str(requests[0].url) == "https://api.siliconflow.cn/v1/embeddings"
    assert requests[0].headers["Authorization"] == "Bearer test-placeholder"
    assert json.loads(requests[0].content) == {"input": "一段收藏", "model": "BAAI/bge-m3", "encoding_format": "float"}
    monkeypatch.setenv("LLM_CONFIG_JSON", json.dumps({
        "providers": {"sf": {"base_url": "https://embedding.example.test/v1", "api_key_env": "EMBED_TEST_API_KEY"}},
        "models": {"bge": {"provider": "sf", "model": "BAAI/bge-m3", "timeout": 7}},
        "embedding_tasks": {"brain_embed": "bge"},
    }))
    monkeypatch.setenv("EMBED_TEST_API_KEY", "custom-test-placeholder")
    gcfg.reset_config_cache()
    embeddings.embed_for_task("第二段", "brain_embed")
    assert str(requests[1].url) == "https://embedding.example.test/v1/embeddings"
    assert requests[1].headers["Authorization"] == "Bearer custom-test-placeholder"
    assert requests[1].extensions["timeout"]["read"] == 7


def test_brain_embedding_needs_a_key(embedding_transport, monkeypatch):
    requests, _ = embedding_transport
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    with pytest.raises(providers.ProviderError, match="not configured"):
        embeddings.embed_for_task("x", "brain_embed")
    assert requests == []


@pytest.mark.parametrize("response", [{}, {"data": []}, {"data": [{"embedding": [0.0] * 1024}]}])
def test_brain_embedding_rejects_invalid_responses(embedding_transport, monkeypatch, response):
    _, payload = embedding_transport
    payload.clear()
    payload.update(response)
    monkeypatch.setenv("SILICONFLOW_API_KEY", "test-placeholder")
    with pytest.raises(providers.ProviderError, match="invalid embedding response"):
        embeddings.embed_for_task("x", "brain_embed")


def test_brain_embedding_dimension_mismatch_names_the_model(embedding_transport, monkeypatch):
    """"Wrong dims" is a model-choice error: the message must name the model and the 1024 requirement."""
    _, payload = embedding_transport
    payload.clear()
    payload.update({"data": [{"embedding": [1.0]}]})
    monkeypatch.setenv("SILICONFLOW_API_KEY", "test-placeholder")
    with pytest.raises(providers.ProviderError, match="dimension mismatch") as exc:
        embeddings.embed_for_task("x", "brain_embed")
    assert "BAAI/bge-m3" in str(exc.value) and "1024" in str(exc.value)


def test_relay_embedding_works_without_ollama(relay_config, monkeypatch):
    """API embedding mode: no RECALL_EMBED_OLLAMA, no Ollama — just the relay's brain_embed."""
    monkeypatch.setenv("RELAY_API_KEY", "relay-test-key")
    gcfg.reset_config_cache()
    requests, response = [], {"data": [{"embedding": [0.5] * 1024}]}

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=response)

    providers.set_transport_factory(lambda: httpx.MockTransport(handle))
    try:
        result = embeddings.embed_for_task("一段收藏", "brain_embed")
    finally:
        providers.set_transport_factory(None)
    assert result.model == "bge-m3" and len(result.vector) == 1024
    assert str(requests[0].url) == "https://relay.example.test/v1/embeddings"
    assert requests[0].headers["Authorization"] == "Bearer relay-test-key"


def test_embedding_config_rejects_unknown_model(monkeypatch):
    monkeypatch.delenv("LLM_CONFIG_FILE", raising=False)
    monkeypatch.setenv("LLM_CONFIG_JSON", json.dumps({"embedding_tasks": {"brain_embed": "missing"}}))
    gcfg.reset_config_cache()
    with pytest.raises(gcfg.ConfigError, match="undeclared model"):
        gcfg.get_config()
    gcfg.reset_config_cache()


# ------------------------------------------------------------ relay (one OpenAI-compatible relay) setup

RELAY_DOC = {
    "providers": {"relay": {"protocol": "openai", "base_url": "https://relay.example.test/v1",
                            "api_key_env": "RELAY_API_KEY", "max_concurrency": 4}},
    "models": {
        "relay-fast": {"provider": "relay", "model": "chat-fast", "timeout": 30},
        "relay-strong": {"provider": "relay", "model": "chat-strong", "timeout": 60},
        "relay-embed": {"provider": "relay", "model": "bge-m3", "timeout": 20},
    },
    "tiers": {"fast": ["relay-fast"], "strong": ["relay-strong", "relay-fast"]},
    "embedding_tasks": {"brain_embed": "relay-embed"},
    "task_chains": {task: ["relay-strong", "relay-fast"] for task in gcfg.BRAIN_TASKS},
}


@pytest.fixture
def relay_config(tmp_path, monkeypatch):
    for name in ("RECALL_LLM_CLAUDE_CLI", "RECALL_EMBED_OLLAMA", "RELAY_API_KEY", "LLM_CONFIG_JSON"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "llm_models.json"
    path.write_text(json.dumps(RELAY_DOC), encoding="utf-8")
    monkeypatch.setenv("LLM_CONFIG_FILE", str(path))
    gcfg.reset_config_cache()
    yield path
    gcfg.reset_config_cache()


def test_relay_config_drives_brain_tasks_and_embeddings(relay_config, monkeypatch):
    """Only LLM_CONFIG_FILE + RELAY_API_KEY: the brain chains and the embedding model come
    from the relay file, with no RECALL_LLM_CLAUDE_CLI and no key in the environment."""
    cfg = gcfg.get_config()
    chain = cfg.task_chain("brain_answer", "fast")
    assert [m.id for m in chain] == ["relay-strong", "relay-fast"]
    assert all(m.base_url == "https://relay.example.test/v1" for m in chain)
    embed = cfg.embedding_model("brain_embed")
    assert embed.id == "relay-embed" and embed.model == "bge-m3"
    assert not chain[0].has_key()  # parses fine without RELAY_API_KEY in the environment
    monkeypatch.setenv("RELAY_API_KEY", "relay-test-key")
    gcfg.reset_config_cache()
    assert gcfg.get_config().task_chain("brain_answer", "fast")[0].api_key() == "relay-test-key"


def test_config_file_overrides_claude_cli_defaults(relay_config, monkeypatch):
    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    gcfg.reset_config_cache()
    cfg = gcfg.get_config()
    assert "claude-cli-sonnet" in cfg.models  # the opt-in channel stays declared…
    assert [m.id for m in cfg.task_chain("brain_extract", "strong")][:2] == ["relay-strong", "relay-fast"]  # …but the file wins
    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "0")
    gcfg.reset_config_cache()
    assert "claude-cli-sonnet" not in gcfg.get_config().models


def test_aihubmix_config_reads_favourites_cheaply_and_answers_on_the_strong_model(monkeypatch):
    """Reading and linking run once or more per favourite, topic pages up to 40 a night; answers when the owner asks."""
    monkeypatch.delenv("LLM_CONFIG_JSON", raising=False)
    monkeypatch.delenv("RECALL_LLM_CLAUDE_CLI", raising=False)
    monkeypatch.setenv("LLM_CONFIG_FILE", str(Path(__file__).parents[1] / "config" / "llm_models.aihubmix.json"))
    gcfg.reset_config_cache()
    try:
        cfg = gcfg.get_config()
        first = {task: [m.model for m in cfg.task_chain(task, "strong")] for task in gcfg.BRAIN_TASKS}
    finally:
        gcfg.reset_config_cache()
    cheap = {task for task, chain in first.items() if chain[0] == "claude-haiku-5-5"}
    assert cheap == {"brain_extract", "brain_link", "brain_correct", "brain_topic_page"}
    assert {chain[0] for task, chain in first.items() if task not in cheap} == {"claude-sonnet-4-6"}
    # Each has a fallback, except correcting: a weaker model's guesses are worse than the original words.
    assert {task for task, chain in first.items() if len(chain) == 1} == {"brain_correct"}


class Summary(BaseModel):
    summary_zh: str
    points: list[str]


@pytest.mark.parametrize("protocol,wire", [("openai", "call_openai"), ("anthropic", "call_anthropic")])
def test_api_models_are_told_the_json_schema(relay_config, monkeypatch, protocol, wire):
    """The brain prompts never mention JSON: without the schema a relay model answers in prose
    and every structured task fails validation (2026-12-26: no question could be answered)."""
    doc = json.loads(relay_config.read_text(encoding="utf-8"))
    for name in ("relay-strong", "relay-fast"):  # embeddings stay on the openai protocol
        doc["models"][name]["protocol"] = protocol
    relay_config.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("RELAY_API_KEY", "relay-test-key")
    gcfg.reset_config_cache()
    seen = []
    replies = iter(["这是一段普通文字", '{"summary_zh": "好", "points": []}'])

    def fake_wire(spec, *, system, user, **kw):
        assert "json_schema" not in kw  # the wire functions do not take it
        seen.append((spec.id, system, user))
        return providers.Completion(content=next(replies))

    monkeypatch.setattr(providers, wire, fake_wire)
    res = core.complete("系统提示", "用户内容", tier="strong", task="brain_answer", kind="json", response_model=Summary)
    assert res.ok and json.loads(res.content)["summary_zh"] == "好"
    schema = json.dumps(Summary.model_json_schema(), ensure_ascii=False)
    assert [s[0] for s in seen] == ["relay-strong", "relay-strong"]
    for _, system, user in seen:  # the retry keeps the schema too
        assert system.startswith("系统提示") and system.count(schema) == 1
        assert "每个字段都要写出来" in system  # else citations, optional in the schema, get left out
        assert user == "用户内容"  # untrusted sources live here; the format rule must not
    assert "上次输出未通过格式校验" in seen[1][1]


def test_plain_text_calls_get_no_schema(relay_config, monkeypatch):
    monkeypatch.setenv("RELAY_API_KEY", "relay-test-key")
    gcfg.reset_config_cache()
    seen = []
    monkeypatch.setattr(providers, "call_openai",
                        lambda spec, *, system, **kw: seen.append(system) or providers.Completion(content="好的"))
    assert core.complete("系统提示", "u", tier="strong", task="brain_answer").content == "好的"
    assert seen == ["系统提示"]


@pytest.fixture
def owner():
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    with user_scope(uid):
        yield uid


def test_brain_llm_wrapper_validates_and_counts_usage(fake_claude, monkeypatch, owner):
    from app.brain import llm

    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    result = llm.run("brain_extract", "系统", "内容", Summary)
    assert result.value.summary_zh == "摘要" and result.model == "sonnet" and result.tokens == 22
    assert brain.usage_for_day() == {"realtime": 1}
    assert "--json-schema" in fake_claude()[0]["args"]  # the schema reached the CLI


def test_brain_llm_quota_and_unconfigured(fake_claude, monkeypatch, owner):
    from app.brain import llm

    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_extract", "s", "u", Summary)
    assert exc.value.kind == "not_configured" and not exc.value.retryable
    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    monkeypatch.setenv("RECALL_QUOTA_BACKLOG", "1")
    llm.run("brain_extract", "s", "u", Summary, lane="backlog")
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_extract", "s", "u", Summary, lane="backlog")
    assert exc.value.kind == "quota" and exc.value.retryable
    llm.run("brain_extract", "s", "u", Summary, lane="realtime")  # the other lane is unaffected


def test_a_busy_model_raises_busy_without_spending_quota(fake_claude, monkeypatch, owner):
    """Every slot taken (e.g. two drafts in progress): nothing reached the model, so the call is
    'busy', not 'failed', and today's quota is untouched; a real failure still counts."""
    from app.brain import llm
    from app.gateway import core

    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    busy = core.Result(attempts=[{"error": "busy"}, {"error": "busy"}],
                       last_error="claude-cli-sonnet:busy: concurrency")
    monkeypatch.setattr(llm.core, "complete", lambda *a, **k: busy)
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_link", "s", "u", Summary, lane="backlog")
    assert exc.value.kind == "busy" and exc.value.retryable
    assert brain.usage_for_day() == {}
    failed = core.Result(attempts=[{"error": "busy"}, {"error": "server"}], last_error="claude-cli-sonnet:server: exit 1")
    monkeypatch.setattr(llm.core, "complete", lambda *a, **k: failed)
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_link", "s", "u", Summary, lane="backlog")
    assert exc.value.kind == "failed" and brain.usage_for_day() == {"backlog": 1}


def test_an_error_then_busy_is_still_busy(fake_claude, monkeypatch, owner):
    """A failed first try, then every slot taken on the retry: wait, don't fail the job."""
    from app.brain import llm
    from app.gateway import core

    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    mixed = core.Result(attempts=[{"error": "server"}, {"error": "busy"}],
                        last_error="claude-cli-sonnet:busy: concurrency")
    monkeypatch.setattr(llm.core, "complete", lambda *a, **k: mixed)
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_link", "s", "u", Summary, lane="backlog")
    assert exc.value.kind == "busy" and brain.usage_for_day() == {"backlog": 1}  # the first try was sent


def test_subscription_usage_limit_is_tried_once_and_waits(fake_claude, monkeypatch, owner):
    """The CLI's usage limit asks for minutes, not seconds: one try, then 'limited' (the job waits)."""
    from app.brain import llm

    monkeypatch.setenv("RECALL_LLM_CLAUDE_CLI", "1")
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "limit")
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_extract", "s", "u", Summary)
    assert exc.value.kind == "limited" and exc.value.retryable
    assert len(fake_claude()) == 1  # no retry burst against a usage limit


def test_the_last_call_of_the_quota_goes_to_one_caller_only(owner, monkeypatch):
    """The web service and the worker check the quota at the same time: only one gets the last call."""
    import threading

    from app.brain import budget
    from app.data_access import current_user

    monkeypatch.setenv("RECALL_QUOTA_BACKLOG", "1")
    uid, got, start = current_user(), [], threading.Barrier(6)

    def caller():
        with user_scope(uid):
            start.wait()
            try:
                budget.reserve("backlog", "brain_extract")
                got.append(1)
            except Exception:  # noqa: BLE001 - quota
                pass
    threads = [threading.Thread(target=caller) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == [1] and brain.usage_for_day() == {"backlog": 1}


def test_a_stopped_answer_kills_the_cli_at_once(fake_claude, monkeypatch):
    """The owner pressed stop: the CLI is ended, not left running for minutes holding a model slot."""
    import threading
    import time

    from app.gateway import cancel

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "slow")
    stop = threading.Event()
    cancel.bind(stop)
    threading.Timer(0.6, stop.set).start()
    started = time.monotonic()
    try:
        with pytest.raises(providers.ProviderError) as exc:
            claude_cli.call_claude_cli(SPEC, system="s", user="u", timeout=60)
    finally:
        cancel.bind(threading.Event())  # this test thread's later calls are not cancelled
    assert exc.value.kind == "cancelled" and time.monotonic() - started < 5
