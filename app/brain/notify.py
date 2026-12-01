"""Notifications: record every one in brain_notifications, then push it to the owner's devices."""
from __future__ import annotations

import logging

from app.brain import push
from app.data_access import brain_sync

log = logging.getLogger("app.brain.notify")


def send(kind: str, title: str, body: str = "", url: str = "/brain#/") -> dict:
    """Never raises: a failed push is recorded on the notification and shown in the app."""
    row = brain_sync.add_notification(kind, title, body, url)
    try:
        accepted, errors = push.send({"title": title, "body": body, "url": url, "tag": f"recall-{kind}"})
    except push.PushNotConfigured as exc:
        accepted, errors = 0, [str(exc)]
    except Exception as exc:  # noqa: BLE001 - e.g. pywebpush missing
        accepted, errors = 0, [type(exc).__name__]
    brain_sync.mark_notification(row["id"], delivered=accepted, error="；".join(errors))
    if not accepted:
        log.info("notification %s recorded but not delivered: %s", kind, errors or "no subscribed device")
    return {**row, "delivered": accepted, "error": "；".join(errors)}
