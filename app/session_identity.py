"""S1/#5: server-side session identity for every user-scoped /api endpoint.

The caller's user is derived ONLY from a server-signed session token
(``Authorization: Bearer`` / ``X-User-Token`` / HttpOnly ``ja_session`` cookie,
minted by ``POST /api/session``). A client-supplied ``user_id`` (query, JSON
body, path segment, form) is never trusted:

* missing  -> the session user is injected, so handlers keep their signatures;
* matching -> passes through unchanged;
* different -> the same 404 as an unknown owner.

Without ``AUTH_SECRET`` the protected surface fails closed (503).
"""

from __future__ import annotations

import json
import secrets
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Match

from app.data_access import user_scope

from app.auth import SESSION_COOKIE, auth_configured, token_issued_at, verify_user_token
from app.agent.harness.context import step_context


# Paths that never carry a browser user, or carry their own credential.
EXEMPT_EXACT = {
    "/api/health",
    "/api/session",
    # Second brain: a pairing code or a device token is the credential (app.brain.api).
    "/api/brain/pair",
    "/api/brain/inbox",
}


def is_protected(path: str) -> bool:
    return path.startswith("/api/") and path not in EXEMPT_EXACT


def token_from_scope(headers: dict[str, str], cookies: dict[str, str]) -> str:
    raw = headers.get("authorization") or ""
    tok = raw[7:].strip() if raw.lower().startswith("bearer ") else ""
    return tok or (headers.get("x-user-token") or "").strip() or (cookies.get(SESSION_COOKIE) or "").strip()


SESSIONS_VALID_AFTER = "session.valid_after"  # per-user setting: "sign out every other device"


def session_user(request: Request) -> Optional[str]:
    tok = token_from_scope(
        {k.lower(): v for k, v in request.headers.items()}, dict(request.cookies)
    )
    uid = verify_user_token(tok) if tok else None
    if uid and _revoked(uid, token_issued_at(tok)):
        return None
    return uid


def _revoked(uid: str, issued_at: Optional[int]) -> bool:
    """A session minted before the user signed out every other device no longer counts (and cannot
    be renewed through /api/session either)."""
    from app.data_access import brain_wake

    try:
        with user_scope(uid):
            after = brain_wake.get_setting(SESSIONS_VALID_AFTER)
    except Exception:  # noqa: BLE001 - no settings store for this user: nothing was revoked
        return False
    return bool(after) and (issued_at is None or issued_at < int(after))


def new_anonymous_user_id() -> str:
    return "u_" + secrets.token_hex(12)


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)


class SessionIdentityMiddleware:
    def __init__(self, app, router=None):
        self.app = app
        self.router = router

    def _path_params(self, scope) -> dict[str, Any]:
        router = self.router
        if router is None:
            return {}
        for route in router.routes:
            try:
                match, child = route.matches(scope)
            except Exception:
                continue
            if match == Match.FULL:
                return dict(child.get("path_params") or {})
        return {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") == "OPTIONS" or not is_protected(scope["path"]):
            return await self.app(scope, receive, send)

        request = Request(scope)
        if not auth_configured():
            return await _err(503, "auth_not_configured", "AUTH_SECRET 未配置，接口已关闭")(scope, receive, send)
        uid = session_user(request)
        if not uid:
            return await _err(401, "unauthenticated", "会话已失效，请刷新页面")(scope, receive, send)

        # Path segment user_id
        params = self._path_params(scope)
        if "user_id" in params and str(params["user_id"]).strip() != uid:
            return await _err(404, "not_found", "没有找到这条记录")(scope, receive, send)

        # Query string
        q = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        claimed = [v for k, v in q if k == "user_id" and v.strip()]
        if any(v.strip() != uid for v in claimed):
            return await _err(404, "not_found", "没有找到这条记录")(scope, receive, send)
        q = [(k, v) for k, v in q if k != "user_id"] + [("user_id", uid)]
        scope = dict(scope)
        scope["query_string"] = urlencode(q).encode("latin-1")
        scope.setdefault("state", {})
        scope["state"] = dict(scope["state"], session_user=uid)

        ctype = (dict((k.decode().lower(), v.decode()) for k, v in scope.get("headers", [])).get("content-type") or "")
        if scope["method"] in ("POST", "PUT", "PATCH", "DELETE") and "application/json" in ctype:
            chunks = []
            more = True
            while more:
                msg = await receive()
                chunks.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            raw = b"".join(chunks)
            try:
                body = json.loads(raw.decode("utf-8") or "null")
            except (ValueError, UnicodeDecodeError):
                body = None
            if isinstance(body, dict):
                c = body.get("user_id")
                if c not in (None, "") and str(c).strip() != uid:
                    return await _err(404, "not_found", "没有找到这条记录")(scope, receive, send)
                body["user_id"] = uid
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                scope["headers"] = [
                    (k, v) for k, v in scope["headers"] if k.lower() != b"content-length"
                ] + [(b"content-length", str(len(raw)).encode())]
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return await receive()

            # The trusted identity also propagates to sync workers (run_in_threadpool copies context).
            with user_scope(uid), step_context(user_id=uid):
                return await self.app(scope, replay, send)
        with user_scope(uid), step_context(user_id=uid):
            return await self.app(scope, receive, send)
