"""The collector protocol (design §5.1, §13.4).

A collector reads one collection location of the owner's own account (Bilibili
favourites, YouTube likes, X own posts) and returns new items since its cursor.
Collectors are read-only: they never like, favourite, follow or post
(tests/test_brain_collectors.py scans this package for write endpoints).

Failures are raised as CollectorError with one of the §5.5 kinds, so the sync job
can decide between backing off, asking the owner to log in, or diagnosing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Protocol

log = logging.getLogger("app.brain.collectors")

ERROR_KINDS = ("auth_expired", "rate_limited", "schema_changed", "network")


@dataclass
class RawItem:
    platform: str
    external_id: str
    url: str
    title: str = ""
    author: str = ""
    published_at: Optional[datetime] = None
    collected_at: Optional[datetime] = None  # when the owner saved / liked / posted it
    cover_url: str = ""
    text: str = ""  # post text or description
    media: str = "video"  # video / audio / text
    origin: str = "collected"  # collected / my_view
    duration_s: Optional[float] = None
    raw: dict = field(default_factory=dict)


@dataclass
class FetchResult:
    items: list[RawItem]
    cursor: dict
    found: int = 0  # entries looked at, new or not
    config: Optional[dict] = None  # updated source config (e.g. newly discovered folders)
    sample: Any = None  # response structure of this run, kept for later diagnosis
    done: bool = False  # backfill only: nothing older is left to import
    # Backfill: how far it got, for the owner (why it stopped short, or where the list ends).
    # Sync: why it did not reach what the last one saw; the cursor then stays, and the next sync reads on.
    note: str = ""
    stopped: bool = False  # backfill only: short of the end again and again; wait for the owner to continue


class CollectorError(Exception):
    def __init__(self, kind: str, detail: str, *, sample: Any = None):
        if kind not in ERROR_KINDS:
            raise ValueError(f"unknown collector error kind {kind}")
        super().__init__(f"{kind}: {detail}")
        self.kind, self.detail, self.sample = kind, detail, sample


class Collector(Protocol):
    platform: str
    kind: str
    name: str  # shown on the sources page, e.g. 「B 站收藏夹」

    def fetch(self, source: dict, *, since: datetime) -> FetchResult: ...

    # Optional (phase 4): read older favourites batch by batch for the import.
    # def backfill(self, source: dict, cursor: dict) -> FetchResult: ...   (done=True at the end)
    # import_pace_s: seconds between import batches
    # def reopen(self, cursor: dict) -> Optional[dict]: ...   (where to read on when an import that was
    #   called done never reached the end; None when it did)


_REGISTRY: dict[tuple[str, str], Collector] = {}


def register(collector: Collector) -> Collector:
    _REGISTRY[(collector.platform, collector.kind)] = collector
    return collector


def collectors() -> dict[tuple[str, str], Collector]:
    from app.brain.collectors import bilibili, douyin, x, youtube  # noqa: F401  (importing registers them)
    return dict(_REGISTRY)


CATCH_UP = 1000  # entries a sync reads at most while looking for what the last one saw
REMEMBER = 200  # ids kept in the cursor of a list without save times


def newer(entries: list[dict], seen: list[str], *, window: int, last: bool = False, lost: bool = False
          ) -> tuple[list[dict], dict, str]:
    """For a list ordered by when things were saved, but without those times: the entries (each with
    an "id") above the ones seen last time, the cursor to store, and why it does not move, if so.

    Without any known entry in sight nothing tells new saves from old ones: only the newest `window`
    entries are taken, and the cursor stays, so the next sync looks for the known ones again. It moves
    on all the same when looking further is no use (`last`: the list ended, or CATCH_UP entries were
    read). It also stays when a part in between could not be read (`lost`). Entries taken twice are
    stored once (same platform + external id)."""
    known = set(seen)
    at = max((n for n, e in enumerate(entries) if str(e["id"]) in known), default=None)
    # Down to the lowest known one, not the first: something saved again comes back to the top.
    fresh = entries[:window] if at is None else [e for e in entries[:at] if str(e["id"]) not in known]
    if lost or (at is None and not last):
        return fresh, {"seen": seen}, "中间有几页没读出来" if lost else "还没读到上次同步的位置"
    if seen and at is None and entries:
        log.warning("none of the %d entries seen last time is among the newest %d any more: took the newest %d",
                    len(seen), len(entries), len(fresh))
    return fresh, {"seen": list(dict.fromkeys([str(e["id"]) for e in entries] + seen))[:REMEMBER]}, ""


def from_timestamp(value) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc) if value else None
    except (TypeError, ValueError, OSError):
        return None


def shape(value: Any, depth: int = 0) -> Any:
    """The structure of a response with every value replaced by its type name: safe to store
    and to show a model (no cookies, ids, titles or text)."""
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        return {str(k): shape(v, depth + 1) for k, v in list(value.items())[:60]}
    if isinstance(value, list):
        return [shape(value[0], depth + 1)] if value else []
    return type(value).__name__
