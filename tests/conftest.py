"""Offline test harness: isolated DATA_DIR, no model keys, no .env, no real browser."""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

# Isolated data dir must be in place before app modules import (DATA_DIR is read at import).
_TMP = Path(tempfile.mkdtemp(prefix="recall-tests-"))
os.environ["DATA_DIR"] = str(_TMP)
# Recall's large-file root (temp audio, browser profile) must not be the real ~/RecallData.
os.environ["RECALL_DATA_ROOT"] = str(_TMP / "recall-data")
# Never drive the owner's real ego lite browser from tests (tests opt in by patching ego).
os.environ["RECALL_EGO_PLATFORMS"] = ""
# A filled .env must never leak real model keys into the suite (app/__init__ and app.llm load it).
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _k in list(os.environ):
    if _k.endswith("_API_KEY") or _k in ("LLM_FAST_MODEL", "LLM_STRONG_MODEL", "OPENAI_BASE_URL", "LLM_BASE_URL"):
        os.environ.pop(_k, None)
os.environ.setdefault("AUTH_SECRET", "test-auth-secret-0123456789abcdef")
# Starlette's TestClient sends "Host: testserver"; production only accepts localhost and the tailnet name.
os.environ["RECALL_EXTRA_HOSTS"] = "testserver"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_SECRET_KEYS = (
    "SILICONFLOW_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY",
    "DASHSCOPE_API_KEY", "LLM_FAST_API_KEY", "LLM_STRONG_API_KEY",
)


def _init_tables() -> None:
    from app import db

    db.init_db()
    db.Base.metadata.create_all(db.ENGINE)


_init_tables()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _SECRET_KEYS:
        monkeypatch.delenv(key, raising=False)
    # The API is closed without AUTH_SECRET; tests run with one by default.
    monkeypatch.setenv("AUTH_SECRET", "test-auth-secret-0123456789abcdef")
    yield


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def uid():
    """Identity for direct test calls; HTTP requests still authenticate independently."""
    from app.data_access import user_scope

    value = f"u-{uuid.uuid4().hex[:10]}"
    with user_scope(value):
        yield value


@pytest.fixture
def auth(monkeypatch):
    """Enable AUTH_SECRET and return a header factory for a user."""
    monkeypatch.setenv("AUTH_SECRET", "test-secret")
    from app.auth import mint_user_token

    def _headers(user_id: str, ttl: int | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {mint_user_token(user_id, ttl)}"}

    return _headers


# ----- session identity: test plumbing -----
# Production derives the user only from a server-signed session. SessionTestClient
# signs a session for the user a request claims (user_id in the body or query), or
# "demo"; requests that carry their own Authorization / X-User-Token are left alone.
# Cross-account tests use RawTestClient and explicit tokens.
from urllib.parse import parse_qs as _parse_qs, urlsplit as _urlsplit  # noqa: E402

import fastapi.testclient as _ft  # noqa: E402
import starlette.testclient as _st  # noqa: E402

RawTestClient = _st.TestClient


def _claimed_user(url: str, kw: dict) -> str:
    for src in (kw.get("json"), kw.get("params"), kw.get("data")):
        if isinstance(src, dict) and src.get("user_id") is not None:
            return str(src["user_id"]).strip()
    q = _parse_qs(_urlsplit(str(url)).query, keep_blank_values=True)
    return q["user_id"][0].strip() if "user_id" in q else "demo"


class SessionTestClient(RawTestClient):
    def request(self, method, url, **kw):
        from app.auth import auth_configured, mint_user_token

        headers = dict(kw.pop("headers", None) or {})
        has_auth = any(k.lower() in ("authorization", "x-user-token") for k in headers)
        if not has_auth and auth_configured() and str(url).split("?")[0].startswith("/api/"):
            claimed = _claimed_user(url, kw)
            if claimed:  # an explicitly blank user_id gets no session (→ 401)
                headers["X-User-Token"] = mint_user_token(claimed)
        return super().request(method, url, headers=headers, **kw)


_st.TestClient = SessionTestClient
_ft.TestClient = SessionTestClient
