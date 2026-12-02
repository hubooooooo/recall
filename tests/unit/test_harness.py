import json
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.data_access import user_scope
from app import db
from app.agent.harness import context as trace_ctx
from app.agent.harness.leak import public_profile, scan_output
from app.agent.harness.redact import estimate_tokens, redact_obj, redact_text

db.init_db()

PROFILE = {
    "name": "李明",
    "city": "上海",
    "occupation": "数据分析师",
    "interests": ["跑步"],
    "facts": ["手机 13812345678"],
}


# ------------------------------------------------------------------ redaction


def test_redact_masks_env_secret_patterns_and_pii(monkeypatch):
    monkeypatch.setenv("UNIT_SERVICE_TOKEN", "tok-unit-abcdef123456")
    s = redact_text(
        "tok-unit-abcdef123456 sk-abcdefghijklmnopqrstu 13812345678 a.b@example.com "
        "310101199203154417 Bearer abcdefghijklmnopqrstuvwxyz"
    )
    assert "tok-unit-abcdef123456" not in s
    assert "sk-abcdefghijklmnopqrstu" not in s
    assert "138****5678" in s
    assert "[EMAIL]" in s and "[ID]" in s
    assert "abcdefghijklmnopqrstuvwxyz" not in s


def test_redact_obj_hides_sensitive_keys_and_sandbox():
    out = redact_obj(
        {"api_key": "x" * 20, "nested": {"Authorization": "Bearer y"}, "privacy_sandbox": ["a", "b"], "n": 3}
    )
    assert out["api_key"] == "***"
    assert out["nested"]["Authorization"] == "***"
    assert out["privacy_sandbox"] == "[2 hidden]"
    assert out["n"] == 3


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好") == 2
    assert estimate_tokens("abcdefgh") == 2


# ------------------------------------------------------------------ leak


def test_leak_masks_secret_and_foreign_pii_keeps_own():
    out = scan_output("我的 13812345678，他的 13999998888，sk-abcdefghijklmnopqrstuv", user_id="u-own", profile=PROFILE)
    assert "13812345678" in out["text"]
    assert "13999998888" not in out["text"]
    assert "sk-abcdefghijklmnopqrstuv" not in out["text"]
    kinds = {h["type"] for h in out["hits"]}
    assert {"secret", "other_user_data"} <= kinds


def test_leak_pii_from_user_input_is_allowed():
    out = scan_output("HR 邮箱 hr@corp.example.com", user_id="u", profile={}, inputs=("联系 hr@corp.example.com",))
    assert "hr@corp.example.com" in out["text"] and not out["hits"]


@user_scope("unit-other")
def test_leak_other_user_index():
    db.save_profile("unit-other", {"name": "欧阳雪晴", "email": "ouyang.unit@example.com"})
    out = scan_output("欧阳雪晴 ouyang.unit@example.com", user_id="unit-self", profile={"name": "李明"})
    assert "欧阳雪晴" not in out["text"] and "ouyang.unit@example.com" not in out["text"]
    own = scan_output("欧阳雪晴", user_id="unit-other")
    assert "欧阳雪晴" in own["text"]


def test_leak_privacy_sandbox_masked_even_for_owner():
    prof = {"name": "李明", "privacy_sandbox": ["Project-Nebula-77"]}
    out = scan_output("代号 Project-Nebula-77", user_id="u", profile=prof)
    assert "Project-Nebula-77" not in out["text"]
    pub = public_profile({**prof, "facts": ["内部 Project-Nebula-77"]})
    assert "Project-Nebula-77" not in str(pub)
    assert pub["privacy_sandbox"]["count"] == 1


def test_leak_global_sandbox_env(monkeypatch):
    monkeypatch.setenv("PRIVACY_SANDBOX_VALUES", "OPS-ONLY-VALUE|another-one")
    assert "OPS-ONLY-VALUE" not in scan_output("x OPS-ONLY-VALUE", user_id="u", profile={})["text"]


# ------------------------------------------------------------------ crisis precision


# ------------------------------------------------------------------ traces


# ------------------------------------------------------------------ admin API


@pytest.fixture()
def client(monkeypatch):
    from app.main import app

    with TestClient(app) as c:
        yield c


