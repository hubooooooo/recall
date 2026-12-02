"""Single-owner identity for the second brain.

Every browser normally gets its own anonymous session user. The second brain
belongs to one configured owner (RECALL_OWNER_USER_ID); a device joins by
opening a short-lived pairing link, which replaces its session with the
owner's. Pairing codes are signed by app.auth (10-minute lifetime) and each
one is redeemed once; they are not session tokens.
"""
from __future__ import annotations

import time

from fastapi import HTTPException

from app.auth import auth_configured, mint_pair_code, verify_pair_code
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
    return mint_pair_code(PAIR_TTL_S)


def redeem_pairing_code(code: str) -> str | None:
    """Return the owner id for a valid, unexpired pairing code that was not used before.

    A code pairs one device: a link that leaks after use (a screenshot, the terminal output)
    is worthless, and a code is never a session token itself.
    """
    owner = config.owner_id()
    found = verify_pair_code(code or "")
    if not owner or found is None:
        return None
    nonce, exp = found
    from app.data_access import brain_wake, user_scope

    with user_scope(owner):
        return owner if brain_wake.claim_once("pair.used", nonce, exp, now=int(time.time())) else None


def pairing_url(code: str | None = None) -> str:
    return f"{config.public_url() or 'http://127.0.0.1:8787'}/brain#pair={code or pairing_code()}"
