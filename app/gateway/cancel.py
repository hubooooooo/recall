"""Cancelling a model call from the outside (e.g. the owner pressed stop on a streamed answer).

The code that produces an answer sets a threading.Event with ``bind()``; the gateway checks it
before each attempt, and the claude_cli provider kills its subprocess when it is set. A
contextvar carries it, so no function between the API and the provider needs a new argument.
"""
from __future__ import annotations

import threading
from contextvars import ContextVar
from typing import Optional

_EVENT: ContextVar[Optional[threading.Event]] = ContextVar("llm_cancel", default=None)


def bind(event: threading.Event) -> None:
    """Calls made from this context (thread) from now on stop when ``event`` is set."""
    _EVENT.set(event)


def requested() -> bool:
    event = _EVENT.get()
    return bool(event and event.is_set())
