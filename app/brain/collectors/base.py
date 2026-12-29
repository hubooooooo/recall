"""The collector protocol (design §5.1, §13.4).

A collector reads one collection location of the owner's own account (Bilibili
favourites, YouTube likes, X own posts) and returns new items since its cursor.
Collectors are read-only: they never like, favourite, follow or post
(tests/test_brain_collectors.py scans this package for write endpoints).

Failures are raised as CollectorError with one of the §5.5 kinds, so the sync job
can decide between backing off, asking the owner to log in, or diagnosing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Protocol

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
    note: str = ""  # backfill only: how far it got, for the owner (why it stopped short, or where the list ends)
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
