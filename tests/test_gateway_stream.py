"""Claude answers are read while they are written.

2027-01-01: the proxy on the owner's Mac drops every connection that carries no data for 30 s. An
answer sent in one piece is silent until it is complete, so 888 Haiku calls were cut in five days.
The tests go through the real gateway, with only the HTTP transport replaced.
"""
import json
import time
from pathlib import Path

import httpx
import pytest

from app.gateway import config as gcfg, core, limiter, providers

AIHUBMIX = Path(__file__).parents[1] / "config" / "llm_models.aihubmix.json"
DOC = {
    "providers": {"relay": {"protocol": "anthropic", "base_url": "https://relay.example.test/v1",
                            "api_key_env": "RELAY_API_KEY"}},
    "models": {"big": {"provider": "relay", "model": "claude-big", "timeout": 30, "max_tokens": 500,
                       "params": {"output_config": {"effort": "low"}}}},
    "tiers": {"fast": ["big"], "strong": ["big"]},
}


def sse(*events):
    """Written like aihubmix does: characters beyond ASCII stand in the JSON as they are."""
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode()


START = {"type": "message_start", "message": {"content": [], "usage": {"input_tokens": 12, "output_tokens": 1}}}
THINKING = {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "不该出现"}}
PING = {"type": "ping"}
END = ({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 34}},
       {"type": "message_stop"})


def words(text):
    return {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text}}


ANSWER = sse(START, THINKING, PING, words("灯塔"), words("亮了"), *END)


class Body(httpx.SyncByteStream):
    """The parts arrive one by one; an exception among them is raised at that point."""
    def __init__(self, parts):
        self.parts = parts

    def __iter__(self):
        for part in self.parts:
            if isinstance(part, Exception):
                raise part
            yield part


def stream(*parts):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body(parts))


@pytest.fixture
def relay(monkeypatch):
    """(answers, requests): answers are served in turn."""
    monkeypatch.delenv("LLM_CONFIG_FILE", raising=False)
    monkeypatch.setenv("LLM_CONFIG_JSON", json.dumps(DOC))
    monkeypatch.setenv("RELAY_API_KEY", "relay-test-key")
    monkeypatch.setattr("app.gateway.core._sleep", lambda s: None)
    gcfg.reset_config_cache()
    limiter.reset()
    answers, requests = [], []

    def handle(request):
        requests.append(request)
        return answers.pop(0)
    providers.set_transport_factory(lambda: httpx.MockTransport(handle))
    yield answers, requests
    providers.set_transport_factory(None)
    limiter.reset()
    gcfg.reset_config_cache()


def ask(**kw):
    return core.complete("系统", "问题", tier="strong", temperature=0.2, **kw)


def errors(res):
    return [a["error"] for a in res.attempts]


def test_a_streamed_answer_is_put_together(relay):
    answers, requests = relay
    answers.append(stream(ANSWER))
    res = ask()
    assert res.content == "灯塔亮了"  # no thinking in it
    assert (res.attempts[0]["prompt_tokens"], res.attempts[0]["completion_tokens"]) == (12, 34)
    sent = json.loads(requests[0].content)
    assert str(requests[0].url) == "https://relay.example.test/v1/messages" and sent["stream"] is True
    assert (sent["system"], sent["max_tokens"], sent["output_config"]) == ("系统", 500, {"effort": "low"})


def test_parts_may_be_cut_anywhere_and_hold_line_separators(relay):
    """Network parts end in the middle of a character, and U+2028 inside an answer is not a new line."""
    text = "第一段\u2028第二段\x85完"
    raw = sse(START, words(text), *END)
    relay[0].append(stream(*(raw[i:i + 1] for i in range(len(raw)))))
    assert ask().content == text


@pytest.mark.parametrize("rest", [(), (httpx.RemoteProtocolError("peer closed connection"),)])
def test_half_an_answer_is_never_used(relay, rest):
    """The connection goes away in the middle, with or without an error: ask again."""
    answers, requests = relay
    answers += [stream(sse(START, words("灯")), *rest), stream(ANSWER)]
    res = ask()
    assert res.content == "灯塔亮了" and errors(res) == ["connect", ""] and len(requests) == 2


def test_pings_do_not_stretch_the_time_limit(relay):
    def endless():
        yield sse(START)
        while True:
            time.sleep(0.02)
            yield sse(PING)
    relay[0].append(stream())
    relay[0][0].stream.parts = endless()
    began = time.monotonic()
    res = ask(timeout=0.6)
    assert not res.ok and errors(res) == ["timeout"] and time.monotonic() - began < 5


@pytest.mark.parametrize("kind,seen", [("overloaded_error", "server"), ("rate_limit_error", "rate_limited")])
def test_an_error_inside_the_stream_is_retried(relay, kind, seen):
    bad = {"type": "error", "error": {"type": kind, "message": "busy now"}}
    relay[0].extend([stream(sse(START, bad)), stream(ANSWER)])
    res = ask()
    assert res.content == "灯塔亮了" and errors(res) == [seen, ""]


def test_broken_json_in_the_stream_is_an_error_of_the_server(relay):
    relay[0].extend([stream(sse(START) + b"data: {oops\n\n"), stream(ANSWER)])
    assert errors(ask()) == ["server", ""]


def test_a_server_without_streams_still_works(relay):
    relay[0].append(httpx.Response(200, json={
        "content": [{"type": "text", "text": "好的"}], "stop_reason": "end_turn",
        "usage": {"input_tokens": 3, "output_tokens": 4}}))
    res = ask()
    assert res.content == "好的" and res.attempts[0]["completion_tokens"] == 4


def test_errors_before_the_stream_keep_their_meaning(relay):
    """The reason stands in the body, which has to be read first."""
    answers, requests = relay
    answers.append(httpx.Response(403, stream=Body([b'{"error":{"message":"Your account balance is insufficient"}}'])))
    res = ask()
    assert errors(res) == ["rate_limited"] and "balance" in res.last_error and len(requests) == 1


def test_claude_models_on_aihubmix_are_streamed(monkeypatch):
    """In the OpenAI format a model that thinks for 30 s is silent, streamed or not."""
    monkeypatch.delenv("LLM_CONFIG_JSON", raising=False)
    monkeypatch.setenv("LLM_CONFIG_FILE", str(AIHUBMIX))
    gcfg.reset_config_cache()
    try:
        models = [m for m in gcfg.get_config().models.values() if m.model.startswith("claude-") and m.vendor == "relay"]
    finally:
        gcfg.reset_config_cache()
    assert len(models) == 3 and {m.protocol for m in models} == {"anthropic"}
    assert not any("reasoning_effort" in m.params for m in models)  # that is the OpenAI name for it
