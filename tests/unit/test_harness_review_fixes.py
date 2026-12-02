"""Regression tests for the PR #9 benchmark review (P0 / P1 findings)."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.data_access import user_scope
from app import db
from app.agent.harness import context as trace_ctx
from app.agent.harness import leak
from app.agent.harness.redact import redact_obj

db.init_db()

CANARY = "sk-review-canary-0123456789abcdef"


# ------------------------------------------------------------------ P0-1 fail closed


# ------------------------------------------------------------------ P0-2 gate


# ------------------------------------------------------------------ P0-3 honest LLM status


class _Resp:
    def __init__(self, content, pt=11, ct=7):
        self.choices = [SimpleNamespace(message=SimpleNamespace(content=content))]
        self.usage = SimpleNamespace(prompt_tokens=pt, completion_tokens=ct, total_tokens=pt + ct)


class _Client:
    def __init__(self, script):
        self.script = list(script)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


# ------------------------------------------------------------------ P0-4 async traces


# ------------------------------------------------------------------ P1 redaction / truncation


def test_token_telemetry_is_not_mistaken_for_secret():
    out = redact_obj(
        {
            "tokens_in_est": 123,
            "tokens_out_est": 4,
            "max_tokens": 50,
            "prompt_tokens": 9,
            "access_token": "abc",
            "hookToken": "abc",
            "api_key": "x",
        }
    )
    assert out["tokens_in_est"] == 123 and out["tokens_out_est"] == 4
    assert out["max_tokens"] == 50 and out["prompt_tokens"] == 9
    assert out["access_token"] == out["hookToken"] == out["api_key"] == "***"


def test_numeric_phone_and_id_are_masked():
    out = redact_obj({"phone": 13800138000, "contact": {"mobile": "13800138000"}, "n": 13912345678, "tel": "021-12345678"})
    assert "13800138000" not in json.dumps(out) and "13912345678" not in json.dumps(out)
    assert out["phone"] == "138****8000" and out["n"] == "139****5678"
    assert "12345678" not in out["tel"]


@pytest.mark.parametrize("owner_email", ["owner1@own.example", "OWNER1@OWN.EXAMPLE"])
@pytest.mark.parametrize("indexed", [False, True])
def test_email_ownership_uses_full_address(monkeypatch, owner_email, indexed):
    index = {"owner1@own.example": {"other"}} if indexed else {}
    monkeypatch.setattr(leak, "_foreign_values", lambda text: {v: o for v, o in index.items() if v in text})
    out = leak.scan_output(
        "owner1@own.example victim1@foreign.example",
        user_id="owner", profile={"email": owner_email}, strict=True,
    )
    assert out["text"] == "owner1@own.example " + leak.OTHER_USER_PLACEHOLDER
    assert {"type": "other_user_data", "count": 1} in out["hits"]


def test_underscore_fields_are_scanned(monkeypatch):
    from app.agent.harness.guardrails import guard_node_output

    monkeypatch.setattr(leak, "_foreign_values", lambda text: {})
    out, hits = guard_node_output(
        {"draft": {"_raw": "PRIVATE-CONTENT-77"}}, user_id="owner",
        profile={"privacy_sandbox": ["PRIVATE-CONTENT-77"]},
    )
    assert out["draft"]["_raw"] == leak.SANDBOX_PLACEHOLDER
    assert any(h["where"] == "draft._raw" for h in hits)


