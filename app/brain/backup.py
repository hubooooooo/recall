"""The nightly backup job (design §12.2): backups/ in the data folder, 14 days kept.

With RECALL_BACKUP_COPY_DIR set, every backup is kept there as well.

Runs in the realtime lane (no model calls). A failure is retried; when the last
attempt fails too the owner gets a push, because a silently missing backup is
only found out when it is needed.
"""
from __future__ import annotations

import logging
import os

from app.brain import config, notify
from app.brain.jobs import handler
from app.data_access import brain_backup

log = logging.getLogger("app.brain.backup")


def backup_dir():
    return config.data_root() / "backups"


def keep_days() -> int:
    try:
        return max(1, int(os.getenv("RECALL_BACKUP_KEEP_DAYS") or 14))
    except ValueError:
        return 14


@handler("backup")
def backup_job(job: dict):
    last = int(job.get("attempts") or 1) >= int(job.get("max_attempts") or 1)
    try:
        result = brain_backup.backup(backup_dir(), keep_days=keep_days(), copy_dir=config.backup_copy_dir())
    except Exception as exc:  # noqa: BLE001 - disk full, locked file, failed check …
        if last:
            notify.send("backup_failed", "Recall 每晚备份失败", f"{type(exc).__name__}：{str(exc)[:150]}",
                        url="/brain#/settings")
        raise
    if result:
        log.info("backup %s (%.1f MB), pruned %d old copy(ies)", result["path"], result["bytes"] / 1e6,
                 len(result["pruned"]))
    return None
