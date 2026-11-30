"""Web Push to the owner's devices (design §9.3, V5).

The VAPID private key is created on first use under ~/RecallData/secrets (mode 0600)
and never enters the repository. Apple's push service rejects unreachable contacts
(V5: mailto:…@localhost → 403 BadJwtToken), so the claim's "sub" is this machine's
https://…ts.net address (RECALL_PUBLIC_URL, which must have no path), valid one hour.
Subscriptions the push service reports gone (404 / 410) are deleted.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path

from app.brain import config
from app.data_access import brain

log = logging.getLogger("app.brain.push")


class PushNotConfigured(RuntimeError):
    pass


def key_path() -> Path:
    return config.data_root() / "secrets" / "vapid_private.pem"


def _vapid():
    from py_vapid import Vapid

    path = key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        v = Vapid()
        v.generate_keys()
        v.save_key(str(path))
        os.chmod(path, 0o600)
    return Vapid.from_file(str(path))


def public_key() -> str:
    from cryptography.hazmat.primitives import serialization

    raw = _vapid().public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _contact() -> str:
    url = config.public_url()
    if not url.startswith("https://"):
        raise PushNotConfigured("需要在 .env 里设置 RECALL_PUBLIC_URL（https://…ts.net）才能推送")
    return url


def send(payload: dict) -> tuple[int, list[str]]:
    """Push to every subscribed device. Returns (accepted, errors)."""
    from pywebpush import WebPushException, webpush

    contact = _contact()
    _vapid()  # make sure the key exists
    accepted, errors = 0, []
    for sub in brain.list_push_subscriptions():
        info = {"endpoint": sub["endpoint"], "keys": sub.get("keys") or {}}
        try:
            webpush(info, json.dumps(payload, ensure_ascii=False), vapid_private_key=str(key_path()),
                    vapid_claims={"sub": contact, "exp": int(time.time()) + 3600}, ttl=3600)
            accepted += 1
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                brain.delete_push_subscription(sub["endpoint"])
                errors.append(f"{sub.get('device_name') or '设备'}的订阅已失效，已删除")
            else:
                errors.append(f"{sub.get('device_name') or '设备'}：推送失败（{status or type(exc).__name__}）")
            log.warning("push to %s… failed: %s", sub["endpoint"][:40], status or type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - network errors must not break the caller
            errors.append(f"{sub.get('device_name') or '设备'}：{type(exc).__name__}")
    return accepted, errors
