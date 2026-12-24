"""Recall web entry: the owner's second brain.

Pages come from the front end in web/ (built into static/app); data comes from the
owner-only /api/brain router. Every /api call is bound to the server session first
(app.session_identity).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import GIT_SHA, __version__, db
from app.data_access.public import PublicWriteForbidden
from app.session_identity import SESSION_COOKIE, SessionIdentityMiddleware, new_anonymous_user_id, session_user

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"

# .env is loaded by app/__init__.py, before any module reads its settings.

app = FastAPI(title="Recall", version=__version__)
app.add_middleware(SessionIdentityMiddleware, router=app.router)

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def host_allowed(host_header: str) -> bool:
    """The service listens on 127.0.0.1: it is reached as localhost, or through whatever front
    RECALL_PUBLIC_URL names (a Tencent Cloud relay domain, a tailnet name via tailscale serve).
    RECALL_EXTRA_HOSTS adds more. Any other Host is a page that re-pointed its own domain at
    127.0.0.1 (DNS rebinding) to talk to Recall from the owner's browser: refused."""
    from urllib.parse import urlsplit

    from app.brain import config

    try:
        host = (urlsplit("//" + (host_header or "")).hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    extra = {h.strip().lower() for h in os.getenv("RECALL_EXTRA_HOSTS", "").split(",") if h.strip()}
    if host in extra:
        return True
    public = (urlsplit(config.public_url()).hostname or "").lower()
    return host == public if public else host.endswith(".ts.net")


@app.middleware("http")
async def _only_known_hosts(request: Request, call_next):
    if not host_allowed(request.headers.get("host", "")):
        return JSONResponse(status_code=400, content={"detail": {"code": "unknown_host", "message": "unknown host"}})
    return await call_next(request)


@app.on_event("startup")
def _startup() -> None:
    db.init_db()


@app.post("/api/session")
def create_session(request: Request):
    """Issue (or refresh) the browser session. The user id is chosen by the
    server, never by the client; an existing valid session is kept."""
    from app.auth import auth_configured, mint_user_token

    if not auth_configured():
        raise HTTPException(503, detail={"code": "auth_not_configured", "message": "AUTH_SECRET 未配置，接口已关闭"})
    uid = session_user(request) or new_anonymous_user_id()
    resp = JSONResponse({"ok": True, "status": "session", "data": {"user_id": uid}})
    resp.set_cookie(
        SESSION_COOKIE,
        mint_user_token(uid),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        max_age=30 * 24 * 3600,
        path="/",
    )
    return resp


@app.get("/health")
@app.get("/api/health")
def health() -> dict[str, Any]:
    from app.brain import llm

    return {"ok": True, "service": "recall", "version": __version__, "git_sha": GIT_SHA,
            "brain_llm": llm.configured("brain_answer")}


@app.exception_handler(OverflowError)
async def number_out_of_range(request, exc):
    # e.g. /api/brain/items/99999999999999999999: SQLite integers stop at 2**63-1.
    return JSONResponse(status_code=400, content={"detail": {"code": "number_out_of_range",
                                                             "message": "数字超出范围"}})


@app.exception_handler(PublicWriteForbidden)
async def public_write_forbidden(request, exc):
    return JSONResponse(status_code=exc.http_status, content={"detail": {"code": exc.code, "message": str(exc)}})


class VersionedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):  # type: ignore[override]
        resp = await super().get_response(path, scope)
        # The built front end names every file after a hash of its contents (app/assets/index-1a2b.js):
        # served as they are, cached for good, revalidated never.
        if path.replace("\\", "/").startswith("app/assets/") and resp.status_code == 200:
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


if STATIC.exists():
    app.mount("/static", VersionedStaticFiles(directory=str(STATIC)), name="static")


@app.get("/", include_in_schema=False)
def index():
    return RedirectResponse("/brain")


@app.get("/brain", include_in_schema=False)
@app.get("/app", include_in_schema=False)
@app.get("/app/{path:path}", include_in_schema=False)
def recall_app(path: str = ""):
    """The front end routes in the browser. /brain stays the stable entry (home-screen icon,
    notification and pairing links); the page maps its old #/… addresses to /app/…."""
    page = STATIC / "app" / "index.html"
    if not page.exists():
        raise HTTPException(404, "static/app missing: build web/ first (cd web && npm run build)")
    return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/brain-sw.js", include_in_schema=False)
def brain_service_worker():
    # Served from the root so its scope covers /brain and /app (home-screen app and Web Push).
    return FileResponse(STATIC / "brain" / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


from app.brain.api import router as brain_router  # noqa: E402

app.include_router(brain_router)


def main() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8787")), reload=False)


if __name__ == "__main__":
    main()
