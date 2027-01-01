"""Scheduled sync of the owner's collection sources (design §5.5, §13.4).

Every minute the worker queues a `sync` job for each enabled source whose next run
has come. A sync reads new items through the source's collector, stores them like
shared links (via="sync", same dedupe on platform + external id) and queues their
processing. Sync itself never calls a model (requirements §4.2).

Failures follow §5.5:
* auth_expired   → "needs login"; pushed at once.
* rate_limited   → interval doubles up to 12 hours; pushed after 3 in a row.
* network        → normal retry; pushed when failing for over an hour.
* schema_changed (and unexpected errors) → diagnosed by Claude, then pushed.
A source that never worked (e.g. X before the owner logs in) is only shown on the
sources page, never pushed. One push per failure episode; success resets it.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone

from app.brain import notify
from app.brain.collectors import base, browser
from app.brain.jobs import Deferred, handler
from app.data_access import brain, brain_sync

log = logging.getLogger("app.brain.sync")

FIRST_WINDOW = timedelta(days=7)  # first sync: only the last week (older ones: phase-4 import)
JITTER = timedelta(minutes=15)
MAX_BACKOFF = timedelta(hours=12)
RATE_LIMIT_PUSH_AFTER = 3
NETWORK_PUSH_AFTER = timedelta(hours=1)
LOGIN_COMMAND = "python scripts/recall_login.py {platform}"
PLATFORM_NAMES = {"bilibili": "B 站", "youtube": "YouTube", "x": "X", "douyin": "抖音"}


def ensure_sources() -> None:
    for (platform, kind), collector in base.collectors().items():
        brain_sync.ensure_source(platform, kind)


def queue_due(now: datetime | None = None) -> int:
    due = brain_sync.due_sources(now)
    for source in due:
        brain.enqueue_job("sync", payload={"source_id": source["id"]})
    return len(due)


def next_run(interval_s: int, now: datetime) -> datetime:
    jitter = random.uniform(-JITTER.total_seconds(), JITTER.total_seconds())
    return now + timedelta(seconds=max(600.0, interval_s + jitter))


def ingest(items: list[base.RawItem]) -> int:
    """Store new items and queue their processing; returns how many were new."""
    new = 0
    for raw in items:
        fields = {k: v for k, v in dict(title=raw.title[:500], author=raw.author[:256], published_at=raw.published_at,
                                         collected_at=raw.collected_at, cover_url=raw.cover_url,
                                         duration_s=raw.duration_s).items() if v}
        item, created = brain.upsert_item(platform=raw.platform, external_id=raw.external_id, canonical_url=raw.url,
                                          via="sync", origin=raw.origin, **fields)
        if not created:
            continue  # already shared by hand, or synced before
        meta = {"description": raw.text[:5000], "sync": raw.raw, "media": raw.media}
        if raw.media == "text":
            meta["prefetched_text"] = raw.text
        brain.save_content(item["id"], raw_meta=meta)
        brain.enqueue_job("fetch", item_id=item["id"], priority=5)
        new += 1
    return new


def describe(source: dict) -> str:
    collector = base.collectors().get((source["platform"], source["kind"]))
    return collector.name if collector else f"{source['platform']} {source['kind']}"


@handler("sync")
def sync(job: dict):
    payload = job.get("payload") or {}
    source = brain_sync.get_source(int(payload.get("source_id") or 0))
    if source is None or not (source.get("enabled") or payload.get("manual")):
        return None  # "manual": the owner pressed 抓取, which works with the automatic sync off
    collector = base.collectors().get((source["platform"], source["kind"]))
    if collector is None:
        return None
    now = datetime.now(timezone.utc)
    run_id = brain_sync.start_run(source["id"])
    try:
        result = collector.fetch(source, since=now - FIRST_WINDOW)
    except browser.BrowserBusy as exc:
        brain_sync.finish_run(run_id, ok=False, error_kind="busy", error_detail=str(exc))
        raise Deferred(90, str(exc)) from None
    except base.CollectorError as exc:
        return failed(source, run_id, exc.kind, exc.detail, exc.sample, now=now)
    except Exception as exc:  # noqa: BLE001 - an unknown failure is diagnosed like a changed API
        log.exception("sync %s failed unexpectedly", source["id"])
        return failed(source, run_id, "unknown", f"{type(exc).__name__}: {exc}"[:1000], None, now=now)
    new = ingest(result.items)
    brain_sync.finish_run(run_id, ok=True, found=result.found, new=new, sample=result.sample)
    brain_sync.update_source(source["id"], status="ok", ever_ok=1, last_ok_at=now, last_run_at=now,
                             next_run_at=next_run(source["interval_s"], now), cursor=result.cursor,
                             config=result.config if result.config is not None else source.get("config") or {},
                             last_error="", fail_kind="", consecutive_failures=0, failing_since=None,
                             notified_kind="")
    log.info("sync %s: looked at %d, %d new%s", describe(source), result.found, new,
             f", stopped short, the next sync reads on: {result.note}" if result.note else "")
    return None


def failed(source: dict, run_id: int, kind: str, detail: str, sample, *, now: datetime):
    brain_sync.finish_run(run_id, ok=False, error_kind=kind, error_detail=detail, sample=sample)
    fails = (source.get("consecutive_failures") or 0) + 1
    since = source.get("failing_since") or now
    interval = timedelta(seconds=source["interval_s"])
    if kind == "rate_limited":
        status, wait = "backoff", min(interval * (2 ** fails), MAX_BACKOFF)
        next_at = now + wait
    else:
        status = "needs_login" if kind == "auth_expired" else "failing"
        next_at = next_run(source["interval_s"], now)
    brain_sync.update_source(source["id"], status=status, last_run_at=now, next_run_at=next_at, last_error=detail[:1000],
                             fail_kind=kind, consecutive_failures=fails, failing_since=since)
    if kind in ("schema_changed", "unknown"):
        # Claude explains what changed; the push goes out with the diagnosis (app.brain.diagnose).
        # Once per failure episode: the same failure again (every sync, ~16 a day) is not re-diagnosed,
        # whether or not a push went out (a source that never worked is never pushed about).
        first_of_kind = source.get("fail_kind") != kind or not source.get("consecutive_failures")
        if first_of_kind and source.get("notified_kind") != kind:
            brain.enqueue_job("diagnose", payload={"run_id": run_id, "source_id": source["id"]})
        return None
    if should_push(source, kind, fails, now - since):
        push_failure(source, kind, detail)
    return None


def should_push(source: dict, kind: str, fails: int, failing_for: timedelta) -> bool:
    if not source.get("ever_ok") or source.get("notified_kind") == kind:
        return False  # never worked yet (shown on the page only), or already told about this episode
    if kind == "auth_expired":
        return True
    if kind == "rate_limited":
        return fails >= RATE_LIMIT_PUSH_AFTER
    if kind == "network":
        return failing_for >= NETWORK_PUSH_AFTER
    return True


def login_hint(platform: str) -> dict:
    """How the owner logs this platform in: a command for the collection browser, or ego lite."""
    from app.brain.collectors import ego

    if ego.enabled_for(platform):
        name = PLATFORM_NAMES.get(platform, platform)
        return {"text": f"在这台 Mac 的 ego lite 浏览器里登录 {name}（Recall 用它的登录状态读取）", "command": ""}
    return {"text": "在 Mac 的终端里运行：", "command": LOGIN_COMMAND.format(platform=platform)}


def advice(platform: str, kind: str) -> str:
    name = PLATFORM_NAMES.get(platform, platform)
    if kind == "auth_expired":
        hint = login_hint(platform)
        how = f"请在 Mac 上运行 {hint['command']} 重新登录" if hint["command"] else hint["text"].split("（")[0]
        return f"{name} 的登录过期了。{how}。"
    if kind == "rate_limited":
        return f"{name} 暂时限制了访问，已自动拉长同步间隔，恢复后会继续。一般不用处理。"
    if kind == "network":
        return f"连续一个多小时连不上 {name}。请检查 Mac 的网络和代理，恢复后会自动继续。"
    return f"{name} 的同步出错了，打开采集状态页查看原因。"


def push_failure(source: dict, kind: str, detail: str, *, body: str | None = None) -> None:
    title = f"{describe(source)}同步失败"
    notify.send("source_failure", title, body or advice(source["platform"], kind), url="/brain#/sources")
    brain_sync.update_source(source["id"], notified_kind=kind)
