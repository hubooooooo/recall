"""Brain model calls: gateway chain, schema-validated output, daily quota, usage.

Brain tasks (brain_extract / brain_link / brain_answer) route through the base
gateway (app.gateway.core), so the claude_cli protocol, fallbacks, rate limits
and the usage ledger all apply. Output is validated against a pydantic model;
with claude_cli the schema is also enforced natively by --json-schema.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.brain import budget
from app.gateway import core

T = TypeVar("T", bound=BaseModel)


class BrainLLMError(RuntimeError):
    def __init__(self, kind: str, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind = kind  # not_configured / quota / busy / limited / failed / schema

    @property
    def retryable(self) -> bool:
        return self.kind in ("quota", "busy", "limited", "failed")


@dataclass
class LLMResult:
    value: BaseModel
    model: str
    tokens: int


def configured(task: str) -> bool:
    from app.gateway.config import get_config

    return any(spec.has_key() for spec in get_config().task_chain(task, "strong"))


def run(task: str, system: str, user: str, response_model: type[T], *, lane: str = "realtime",
        timeout: float | None = None) -> LLMResult:
    if not configured(task):
        raise BrainLLMError("not_configured", f"{task} has no model (set RECALL_LLM_CLAUDE_CLI=1)")
    budget.reserve(lane, task)  # raises BrainLLMError("quota") when today's lane quota is used up
    res = core.complete(system, user, tier="strong", task=task, kind="json", timeout=timeout,
                        temperature=0.2, response_model=response_model)
    errors = [a.get("error") for a in res.attempts]
    if errors and all(e == "busy" for e in errors):
        # Every model slot was taken (e.g. two drafts are being written): nothing was sent, so the
        # reserved call goes back to the quota. Callers wait a few minutes and try again.
        budget.release(lane, task)
        raise BrainLLMError("busy", res.last_error or "all model slots are in use")
    tokens = sum(int(a.get("prompt_tokens") or 0) + int(a.get("completion_tokens") or 0) for a in res.attempts)
    budget.record(lane, task, tokens)
    if res.mode == "mock":
        raise BrainLLMError("failed", res.last_error or "no model answered")
    if not res.ok:
        if errors and errors[-1] == "busy":
            # An error first, then every slot taken on the retry: still a passing state.
            raise BrainLLMError("busy", res.last_error or "all model slots are in use")
        if "rate_limited" in errors:
            # The provider says "later" (the Claude subscription's usage limit, or a relay account
            # without balance): wait, don't fail. When no model did any work, the reserved call goes
            # back to the quota; else jobs that try every half hour use up the day before the top-up.
            if all(e in ("rate_limited", "busy") for e in errors):
                budget.release(lane, task)
            raise BrainLLMError("limited", res.last_error or "the model provider is rate limiting")
        raise BrainLLMError("failed", res.last_error or "no model answered")
    try:
        value = response_model.model_validate_json(_strip_fence(res.content))
    except ValidationError as exc:
        issues = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['type']}"
                           for e in exc.errors(include_input=False, include_url=False))
        raise BrainLLMError("schema", issues[:300]) from None
    return LLMResult(value=value, model=res.spec.model if res.spec else "", tokens=tokens)


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()
