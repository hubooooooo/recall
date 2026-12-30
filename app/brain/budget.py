"""Daily model-call quota per lane (design §8.3).

The realtime lane (new shares) and the backlog lane (old favourites) have
separate daily budgets so a large import never starves fresh content. Counts
live in brain_usage (per local day) and survive restarts.
"""
from __future__ import annotations

from app.brain import config
from app.data_access import brain


def remaining(lane: str) -> int:
    used = brain.usage_for_day().get(lane, 0)
    return max(0, config.daily_quota(lane) - used)


def reserve(lane: str, task: str) -> None:
    """Take one call of today's lane quota before the call is made (atomic across processes)."""
    from app.brain.llm import BrainLLMError

    if not brain.reserve_usage(task, lane=lane, quota=config.daily_quota(lane)):
        raise BrainLLMError("quota", f"{lane} lane used its daily quota ({config.daily_quota(lane)} calls)")


def record(lane: str, task: str, tokens: int) -> None:
    """The reserved call was made: add its tokens (the call itself is already counted)."""
    brain.record_usage(task, lane=lane, est_tokens=tokens, calls=0)


def release(lane: str, task: str) -> None:
    """The reserved call did no work (every model slot was busy, or the provider refused it): give it back."""
    brain.record_usage(task, lane=lane, calls=-1)
