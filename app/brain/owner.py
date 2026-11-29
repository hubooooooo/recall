"""Single-owner identity for the second brain.

Every browser normally gets its own anonymous session user. The second brain
belongs to one configured owner (RECALL_OWNER_USER_ID); a device joins by
opening a short-lived pairing link, which replaces its session with the
owner's. Pairing codes are ordinary signed user tokens (app.auth) with a
10-minute lifetime, so no extra secret store is needed.
"""
from __future__ import annotations

from fastapi import HTTPException

from app.auth import auth_configured, mint_user_token, verify_user_token
from app.brain import config
from app.data_access import current_user

PAIR_TTL_S = 600


def require_owner() -> str:
    """For /api/brain handlers: the session user must be the configured owner."""
    owner = config.owner_id()
    if not owner:
        raise HTTPException(503, detail={"code": "owner_not_configured",
                                         "message": "还没有设置主人：运行 python scripts/recall_pair.py"})
    uid = current_user()
    if uid != owner:
        raise HTTPException(403, detail={"code": "not_owner",
                                         "message": "这台设备还没有配对。请在电脑上运行 python scripts/recall_pair.py"})
    return owner


def pairing_code() -> str:
    owner = config.owner_id()
    if not owner or not auth_configured():
        raise RuntimeError("RECALL_OWNER_USER_ID and AUTH_SECRET must be set")
    return mint_user_token(owner, PAIR_TTL_S)


def redeem_pairing_code(code: str) -> str | None:
    """Return the owner id when the code is a valid, unexpired owner token."""
    owner = config.owner_id()
    return owner if owner and verify_user_token(code or "") == owner else None


def pairing_url(code: str | None = None) -> str:
    return f"{config.public_url() or 'http://127.0.0.1:8787'}/brain#pair={code or pairing_code()}"
