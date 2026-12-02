"""Identity comes from the server session, never from a client user_id."""

from __future__ import annotations

import uuid

import pytest

from app.auth import mint_user_token
from app.main import app
from tests.conftest import RawTestClient


@pytest.fixture
def raw():
    return RawTestClient(app)


def H(uid):
    return {"X-User-Token": mint_user_token(uid)}


@pytest.fixture
def ab():
    return f"qa-a-{uuid.uuid4().hex[:8]}", f"qa-b-{uuid.uuid4().hex[:8]}"


@pytest.fixture(autouse=True)
def _trusted_test_setup():
    from app.data_access import system_scope
    with system_scope():
        yield


@pytest.fixture
def owner(monkeypatch, ab):
    """The second brain answers only its configured owner."""
    from app import db

    db.init_db()
    monkeypatch.setenv("RECALL_OWNER_USER_ID", ab[0])
    return ab[0]


def test_session_endpoint_mints_server_chosen_user(raw, owner):
    r = raw.post("/api/session")
    assert r.status_code == 200
    uid = r.json()["data"]["user_id"]
    assert uid.startswith("u_") and "ja_session" in r.cookies
    # The cookie alone authenticates; a client cannot choose its id.
    r2 = raw.post("/api/session", json={"user_id": "victim"})
    assert r2.json()["data"]["user_id"] == uid
    me = raw.get("/api/brain/me")  # a fresh browser is not the owner until it pairs
    assert me.status_code == 403 and me.json()["detail"]["code"] == "not_owner"


def test_no_session_is_401(raw):
    for path in ("/api/brain/status", "/api/brain/items", "/api/brain/me"):
        r = raw.get(path)
        assert r.status_code == 401 and r.json()["detail"]["code"] == "unauthenticated", path
    assert raw.post("/api/brain/ask", json={"question": "hi"}).status_code == 401


def test_fail_closed_without_auth_secret(raw, monkeypatch):
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    assert raw.get("/api/brain/status").status_code == 503
    assert raw.post("/api/session").status_code == 503


def test_a_claimed_user_id_never_changes_the_caller(raw, owner, ab):
    a, b = ab
    # Someone else's session claiming the owner's id: the same 404 as an unknown record.
    r = raw.get(f"/api/brain/items?user_id={a}", headers=H(b))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    r = raw.post("/api/brain/items", json={"text": "https://example.com/a", "user_id": a}, headers=H(b))
    assert r.status_code == 404
    # The owner's own session works with or without a matching user_id.
    assert raw.get("/api/brain/items", headers=H(a)).status_code == 200
    assert raw.get(f"/api/brain/items?user_id={a}", headers=H(a)).status_code == 200
    # A session that is not the owner's is refused by the brain itself.
    assert raw.get("/api/brain/items", headers=H(b)).status_code == 403


def test_pairing_and_the_inbox_bring_their_own_credential(raw):
    # No session needed: a pairing code or a device token is checked by the brain router.
    r = raw.post("/api/brain/pair", json={"code": "not-a-code"})
    assert r.json()["detail"]["code"] == "bad_pairing_code"  # the brain's answer, not the session gate's
    r = raw.post("/api/brain/inbox", json={"text": "https://example.com"})
    assert r.status_code == 401 and r.json()["detail"].get("code") != "unauthenticated"
