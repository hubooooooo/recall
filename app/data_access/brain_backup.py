"""Nightly online backup of the SQLite store (design §12.2).

SQLite's online backup API copies the live database a few thousand pages at a
time, so the web and worker processes keep writing while it runs. The copy is
checked (PRAGMA quick_check) before it gets its final name;
only files named ``profiles-nightly-*.db`` are ever pruned, so hand-made
snapshots (e.g. before an upgrade) stay.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

PREFIX = "profiles-nightly-"
# The whole file in one step. In WAL mode the copy is a read transaction, which never blocks the
# web or the worker; copying in steps instead restarts from the first page whenever another
# connection writes in between, so at 2 a.m. with jobs running it could take very long.
STEP_PAGES = -1


class BackupError(RuntimeError):
    pass


def _source() -> Path | None:
    from app import db

    return db.DB_PATH if db.ENGINE.dialect.name == "sqlite" else None


def backup(dest_dir: Path, *, keep_days: int = 14, now: datetime | None = None, source: Path | None = None,
           copy_dir: Path | None = None) -> dict | None:
    """Copy the database into ``dest_dir`` and prune nightly copies older than ``keep_days``.
    ``copy_dir`` gets the same file and the same pruning, so it survives the loss of ``dest_dir``.
    Returns {"path", "bytes", "pruned"}, or None when the store is not SQLite (Postgres has its own)."""
    source = source or _source()
    if source is None:
        return None
    now = now or datetime.now()
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / f"{PREFIX}{now:%Y%m%d-%H%M%S}.db"
    part = final.with_name(final.name + ".part")
    part.unlink(missing_ok=True)
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(part))
    try:
        src.backup(dst, pages=STEP_PAGES, sleep=0.05)
        dst.execute("PRAGMA journal_mode=DELETE")  # a single self-contained file
        result = dst.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if result != "ok":
        part.unlink(missing_ok=True)
        raise BackupError(f"备份文件校验失败：{result}")
    os.chmod(part, 0o600)  # personal data
    part.rename(final)
    cutoff = (now - timedelta(days=keep_days)).timestamp()
    pruned = _prune(dest_dir, final, cutoff)
    if copy_dir is not None:
        _keep_copy(final, copy_dir)
        _prune(copy_dir, copy_dir / final.name, cutoff)
    return {"path": str(final), "bytes": final.stat().st_size, "pruned": pruned}


def _keep_copy(final: Path, copy_dir: Path) -> None:
    copy_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    copy = copy_dir / final.name
    part = copy.with_name(copy.name + ".part")
    part.unlink(missing_ok=True)
    try:
        os.link(final, part)  # same disk: a second name for the file, no extra space; deleting one keeps the other
    except OSError:
        shutil.copyfile(final, part)
        os.chmod(part, 0o600)
    part.rename(copy)


def _prune(folder: Path, newest: Path, cutoff: float) -> list[str]:
    pruned = []
    for old in folder.glob(f"{PREFIX}*.db"):
        if old != newest and old.stat().st_mtime < cutoff:
            old.unlink()
            pruned.append(old.name)
    for stale in folder.glob(f"{PREFIX}*.db.part"):  # a crashed earlier run
        stale.unlink(missing_ok=True)
    return pruned
