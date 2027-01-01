"""Wire protocols: OpenAI-compatible ``/chat/completions`` and Anthropic ``/v1/messages``.

One pooled ``httpx.Client`` per (base_url, api_key) so concurrent requests reuse
TLS connections instead of opening a fresh client per call.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterator, Optional

import httpx

from app.gateway.config import PROTOCOL_AGENT_CLI, PROTOCOL_ANTHROPIC, PROTOCOL_CLAUDE_CLI, ModelSpec, _loopback

ANTHROPIC_VERSION = "2023-06-01"


@dataclass
class Completion:
    content: str
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    finish_reason: str = ""
    logprobs: Optional[dict[str, Any]] = None


class ProviderError(Exception):
    """Classified upstream failure.

    kind: timeout | connect | rate_limited | server | auth | bad_request | empty | busy | no_key
    """

    RETRYABLE = frozenset({"connect", "rate_limited", "server"})

    def __init__(self, kind: str, message: str = "", *, status: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.kind in self.RETRYABLE


def _int_env(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip() or default)
    except ValueError:
        return default


_clients: dict[str, httpx.Client] = {}
_clients_lock = threading.Lock()


def _client(base_url: str, api_key: str) -> httpx.Client:
    key = base_url + "|" + hashlib.sha256(api_key.encode()).hexdigest()[:16]
    c = _clients.get(key)
    if c is not None and not c.is_closed:
        return c
    with _clients_lock:
        c = _clients.get(key)
        if c is None or c.is_closed:
            c = httpx.Client(
                limits=httpx.Limits(
                    max_connections=_int_env("LLM_HTTP_MAX_CONNECTIONS", 32),
                    max_keepalive_connections=_int_env("LLM_HTTP_MAX_KEEPALIVE", 16),
                    keepalive_expiry=30.0,
                ),
                transport=_transport_factory(),
                # A system proxy (HTTP_PROXY) must not intercept local model servers (V4).
                trust_env=not _loopback(base_url),
            )
            _clients[key] = c
    return c


def _default_transport() -> Optional[httpx.BaseTransport]:
    return None


# Tests swap this for an httpx.MockTransport factory.
_transport_factory = _default_transport


def set_transport_factory(factory) -> None:
    global _transport_factory
    _transport_factory = factory or _default_transport
    close_all()


def close_all() -> None:
    with _clients_lock:
        for c in _clients.values():
            try:
                c.close()
            except Exception:
                pass
        _clients.clear()


def pool_stats() -> dict[str, Any]:
    return {"clients": len(_clients)}


def _retry_after(resp: httpx.Response) -> Optional[float]:
    raw = resp.headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


BALANCE_RETRY_AFTER_S = 600.0  # longer than any retry in place: the caller has to wait for a top-up


def out_of_balance(resp: httpx.Response) -> bool:
    """The account behind the key has no money left. aihubmix says so with a 403, like a wrong key."""
    return resp.status_code == 402 or (resp.status_code == 403 and "balance is insufficient" in resp.text.lower())


def _raise_for_status(resp: httpx.Response) -> None:
    s = resp.status_code
    if s < 400:
        return
    body = resp.text[:200]
    if s == 429:
        raise ProviderError("rate_limited", body, status=s, retry_after=_retry_after(resp))
    if out_of_balance(resp):  # passes once the account is topped up: wait like for a usage limit
        raise ProviderError("rate_limited", body, status=s, retry_after=BALANCE_RETRY_AFTER_S)
    if s in (401, 403):
        raise ProviderError("auth", body, status=s)
    if s >= 500 or s == 408 or s == 529:
        raise ProviderError("server", body, status=s, retry_after=_retry_after(resp))
    raise ProviderError("bad_request", body, status=s)


def _post(spec: ModelSpec, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    client = _client(spec.base_url, headers.get("Authorization", "") + headers.get("x-api-key", ""))
    to = httpx.Timeout(timeout, connect=min(5.0, timeout))
    try:
        resp = client.post(url, json=body, headers=headers, timeout=to)
    except httpx.TimeoutException as e:
        raise ProviderError("timeout", type(e).__name__) from e
    except httpx.TransportError as e:
        raise ProviderError("connect", type(e).__name__ + ": " + str(e)[:120]) from e
    return _reply(resp)


def _reply(resp: httpx.Response) -> dict[str, Any]:
    _raise_for_status(resp)
    try:
        return resp.json()
    except ValueError as e:
        raise ProviderError("server", "invalid json body", status=resp.status_code) from e


def _post_message(spec: ModelSpec, url: str, headers: dict[str, str], body: dict[str, Any],
                  timeout: float) -> dict[str, Any]:
    """Like _post for the Messages API, but the answer is read while it is written.

    The proxy on this Mac drops every connection that carries no data for 30 s (measured
    2027-01-01), and an answer sent in one piece is silent until it is complete. A stream is not:
    while the model thinks, the Messages API sends a ping about every 15 s. Streams in the OpenAI
    format have no pings, so there a model that thinks for 30 s is still cut off.
    """
    client = _client(spec.base_url, headers.get("x-api-key", ""))
    to = httpx.Timeout(timeout, connect=min(5.0, timeout))
    until = time.monotonic() + timeout  # httpx only limits each wait, and the pings keep those short
    try:
        with client.stream("POST", url, json={**body, "stream": True}, headers=headers, timeout=to) as resp:
            if resp.status_code >= 400 or "event-stream" not in resp.headers.get("content-type", ""):
                resp.read()  # an error, or a server that answers in one piece anyway
                return _reply(resp)
            return _read_message(resp, until)
    except httpx.TimeoutException as e:
        raise ProviderError("timeout", type(e).__name__) from e
    except httpx.TransportError as e:
        raise ProviderError("connect", type(e).__name__ + ": " + str(e)[:120]) from e


def _read_message(resp: httpx.Response, until: float) -> dict[str, Any]:
    """The events of one streamed message, put together in the shape of the one-piece answer."""
    text: list[str] = []
    usage: dict[str, Any] = {}
    stop_reason = None
    for line in _lines(resp):
        if time.monotonic() > until:
            raise ProviderError("timeout", "the answer was not complete in time")
        if not line.startswith(b"data:"):
            continue
        try:
            event = json.loads(line[5:])
        except ValueError as e:
            raise ProviderError("server", "invalid json in the stream", status=resp.status_code) from e
        kind, delta = event.get("type"), event.get("delta") or {}
        if kind == "message_start":
            usage.update((event.get("message") or {}).get("usage") or {})
        elif kind == "content_block_delta" and delta.get("type") == "text_delta":
            text.append(str(delta.get("text") or ""))
        elif kind == "message_delta":
            stop_reason = delta.get("stop_reason") or stop_reason
            usage.update({k: v for k, v in (event.get("usage") or {}).items() if v is not None})
        elif kind == "message_stop":
            return {"content": [{"type": "text", "text": "".join(text)}], "stop_reason": stop_reason, "usage": usage}
        elif kind == "error":
            error = event.get("error") or {}
            raise ProviderError("rate_limited" if error.get("type") == "rate_limit_error" else "server",
                                str(error.get("message") or error.get("type") or "")[:200])
    raise ProviderError("connect", "the stream ended before the answer was complete")


def _lines(resp: httpx.Response) -> Iterator[bytes]:
    """The lines of an event stream. httpx's iter_lines also splits at characters such as U+2028,
    which can stand inside the JSON of an event."""
    rest = b""
    for part in resp.iter_bytes():
        *lines, rest = (rest + part).split(b"\n")
        yield from lines
    yield rest


def kimi_params(spec: ModelSpec, tier: str) -> dict[str, Any]:
    """Moonshot quirks: k3 reasoning_effort, k2.x thinking off."""
    mid = spec.model.lower()
    vendor = (spec.vendor or "").lower()
    out: dict[str, Any] = {}
    if "kimi-k3" in mid:
        out["reasoning_effort"] = os.getenv("KIMI_K3_EFFORT", "low" if tier == "fast" else "high")
    elif vendor in ("kimi", "moonshot") or "kimi" in mid:
        if "kimi-k2" in mid:
            out["thinking"] = {"type": "disabled"}
    return out


def locks_temperature(spec: ModelSpec) -> bool:
    """Moonshot Kimi pins temperature (k2.6→0.6, k3→1); sending one errors or is ignored."""
    mid = spec.model.lower()
    vendor = (spec.vendor or "").lower()
    return vendor in ("kimi", "moonshot") or "kimi" in mid or "moonshot" in mid or "moonshot" in spec.base_url


def call_openai(
    spec: ModelSpec,
    *,
    api_key: str,
    system: str,
    user: str,
    tier: str,
    timeout: float,
    temperature: Optional[float],
    max_tokens: Optional[int],
    logprobs: bool = False,
) -> Completion:
    body: dict[str, Any] = {
        "model": spec.model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if temperature is not None and not locks_temperature(spec):
        body["temperature"] = temperature
    mt = max_tokens or spec.max_tokens
    if mt:
        body["max_tokens"] = mt
    body.update(kimi_params(spec, tier))
    body.update(spec.params)
    if logprobs:
        body.update(logprobs=True, top_logprobs=20, max_tokens=1, temperature=0)
    data = _post(
        spec,
        spec.base_url + "/chat/completions",
        {"Authorization": f"Bearer {api_key}"},
        body,
        timeout,
    )
    try:
        choice = (data.get("choices") or [{}])[0]
        content = ((choice.get("message") or {}).get("content") or "").strip()
        finish = str(choice.get("finish_reason") or "")
    except (AttributeError, IndexError, TypeError):
        content, finish = "", ""
    usage = data.get("usage") or {}
    return Completion(
        content=content,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        finish_reason=finish,
        logprobs=choice.get("logprobs") if logprobs else None,
    )


def call_anthropic(
    spec: ModelSpec,
    *,
    api_key: str,
    system: str,
    user: str,
    tier: str,
    timeout: float,
    temperature: Optional[float],
    max_tokens: Optional[int],
    logprobs: bool = False,
) -> Completion:
    if logprobs:
        raise ProviderError("unsupported", "logprobs unavailable")
    body: dict[str, Any] = {
        "model": spec.model,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "max_tokens": max_tokens or spec.max_tokens or 1024,
    }
    if temperature is not None:
        body["temperature"] = temperature
    body.update(spec.params)
    base = spec.base_url
    url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
    data = _post_message(
        spec,
        url,
        {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION},
        body,
        timeout,
    )
    parts = data.get("content") or []
    content = "".join(
        str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text"
    ).strip()
    usage = data.get("usage") or {}
    return Completion(
        content=content,
        prompt_tokens=usage.get("input_tokens"),
        completion_tokens=usage.get("output_tokens"),
        finish_reason=str(data.get("stop_reason") or ""),
    )


def with_json_schema(prompt: str, json_schema: dict[str, Any]) -> str:
    """The prompt plus the required output format, for models with no schema argument of their own.

    Fields with a default are optional in the schema, and models then leave some out: an answer
    without its citations loses every source. So all fields are asked for."""
    return (prompt + "\n\n输出必须是符合下面 JSON Schema 的单个 JSON 对象，除 JSON 外不要输出任何其他文字。"
            "Schema 里的每个字段都要写出来，没有内容时写默认值或空列表：\n"
            + json.dumps(json_schema, ensure_ascii=False))


def call(spec: ModelSpec, **kwargs: Any) -> Completion:
    if spec.protocol == PROTOCOL_CLAUDE_CLI:
        from app.gateway.claude_cli import call_claude_cli

        return call_claude_cli(spec, **kwargs)
    if spec.protocol == PROTOCOL_AGENT_CLI:
        from app.gateway.agent_cli import call_agent_cli
        from app.gateway.agents import get as get_agent

        agent = get_agent(spec.agent)
        if agent is None:  # registered at config-parse time; this only guards a runtime race
            raise ProviderError("no_key", f"agent {spec.agent!r} is not registered")
        return call_agent_cli(agent, spec, **kwargs)
    # Relays differ in which response_format they accept, so the schema goes into the system prompt
    # (not the user part, which carries untrusted sources); app.gateway.core validates the reply.
    json_schema = kwargs.pop("json_schema", None)
    if json_schema is not None:
        kwargs["system"] = with_json_schema(kwargs["system"], json_schema)
    if spec.protocol == PROTOCOL_ANTHROPIC:
        return call_anthropic(spec, **kwargs)
    return call_openai(spec, **kwargs)
