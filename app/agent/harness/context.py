"""Per-request guardrail context: guard_text records its hits here (app.session_identity opens one per request)."""

from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Any, Iterator, Optional

_current: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "harness_step_ctx", default=None
)


@contextmanager
def step_context(**meta: Any) -> Iterator[dict[str, Any]]:
    ctx: dict[str, Any] = {"meta": dict(meta), "guardrails": []}
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


def current() -> Optional[dict[str, Any]]:
    return _current.get()


def record_guardrail(hit: dict[str, Any]) -> None:
    ctx = _current.get()
    if ctx is not None:
        ctx["guardrails"].append(hit)
