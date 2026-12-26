"""Relay access (P2): the generated Shortcut carries a device token, and the self-check
judges the public URL instead of requiring Tailscale."""
import importlib.util
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from app import db
from app.data_access import brain, user_scope

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    uid = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", uid)
    return uid


def test_generated_shortcut_carries_a_device_token(owner):
    """The default since the relay rework: the Shortcut authenticates with rcl_…, no Tailscale."""
    recall_shortcut = _load("recall_shortcut")
    form = recall_shortcut.workflow("https://recall.example.com", "rcl_secret")
    request = form["WFWorkflowActions"][0]["WFWorkflowActionParameters"]
    assert request["WFURL"] == "https://recall.example.com/api/brain/inbox"
    headers = request["WFHTTPHeaders"]["Value"]["WFDictionaryFieldValueItems"]
    auth = next(i for i in headers if i["WFKey"]["Value"]["string"] == "Authorization")
    assert auth["WFValue"]["Value"]["string"] == "Bearer rcl_secret"
    bare = recall_shortcut.workflow("https://recall.example.com")
    assert "WFHTTPHeaders" not in bare["WFWorkflowActions"][0]["WFWorkflowActionParameters"]  # Tailscale mode


def test_mint_device_token_replaces_the_shortcut_token(owner):
    recall_shortcut = _load("recall_shortcut")
    first = recall_shortcut.mint_device_token()
    assert first.startswith("rcl_")
    second = recall_shortcut.mint_device_token()
    with user_scope(owner):
        tokens = brain.list_device_tokens()
    assert [t["device_name"] for t in tokens] == [recall_shortcut.TOKEN_NAME]  # the old one is revoked
    from app.data_access import system_scope

    with system_scope():  # token lookup runs before an identity is installed (like the inbox)
        assert brain.device_token_owner(first) is None
        assert brain.device_token_owner(second) == owner  # the fresh token opens the inbox


def test_relay_self_check_online_offline_and_foreign(monkeypatch):
    doctor = _load("recall_doctor")

    def record():
        return doctor.results[-1]

    monkeypatch.delenv("RECALL_PUBLIC_URL", raising=False)
    doctor.results.clear()
    doctor.check_relay()
    assert record()[0] == "!"  # nothing configured: informative, not broken

    monkeypatch.setenv("RECALL_PUBLIC_URL", "https://recall.example.com")

    def ok(url, **kw):
        return httpx.Response(200, json={"service": "recall", "version": "0.8.2", "ok": True})

    monkeypatch.setattr(httpx, "get", ok)
    doctor.results.clear()
    doctor.check_relay()
    assert record()[0] == "✓" and "recall.example.com" in record()[2]

    def down(url, **kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", down)
    doctor.results.clear()
    doctor.check_relay()
    assert record()[0] == "✗" and "打不开" in record()[2]

    def foreign(url, **kw):
        return httpx.Response(200, json={"service": "something-else"})

    monkeypatch.setattr(httpx, "get", foreign)
    doctor.results.clear()
    doctor.check_relay()
    assert record()[0] == "✗" and "不是 Recall" in record()[2]
