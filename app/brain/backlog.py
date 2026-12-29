"""Old favourites, coarse first and deep later (requirements §4.5, design §13.5).

* import  — a source's collector reads older favourites batch by batch (backfill);
            each new item is stored as depth=coarse and gets a `coarse` job.
* coarse  — no model call: one retrieval chunk from title + description, an item
            vector and the full-text index, so the item is searchable at once.
* deep    — every day up to RECALL_DEEP_PER_DAY coarse items (recent saves → related
            to recent questions → the rest) go through the full pipeline in the
            backlog lane; an item a question cites is deep-read at once in the
            realtime lane, outside the daily count. A video or podcast without
            subtitles needs a transcription, by far the dearest step: the daily
            batch marks it (needs_transcript) and leaves it coarse, unless
            RECALL_DEEP_TRANSCRIBE=1, and even then one longer than
            RECALL_DEEP_TRANSCRIBE_MAX_MINUTES keeps waiting. Read at once, it is
            always transcribed.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.brain import config, knowledge, notify
from app.brain.collectors import base, browser
from app.brain.jobs import Deferred, handler
from app.data_access import brain, brain_backlog, brain_search, brain_sync

log = logging.getLogger("app.brain.backlog")
DEFAULT_PACE_S = 1800


def ingest_coarse(items: list[base.RawItem]) -> int:
    new = 0
    for raw in items:
        fields = {k: v for k, v in dict(title=raw.title[:500], author=raw.author[:256], published_at=raw.published_at,
                                         collected_at=raw.collected_at, cover_url=raw.cover_url,
                                         duration_s=raw.duration_s).items() if v}
        item, created = brain.upsert_item(platform=raw.platform, external_id=raw.external_id, canonical_url=raw.url,
                                          via="import", origin=raw.origin, depth="coarse", **fields)
        if not created:
            continue  # already synced, shared or imported
        meta = {"description": raw.text[:5000], "sync": raw.raw, "media": raw.media}
        if raw.media == "text":
            meta["prefetched_text"] = raw.text
        brain.save_content(item["id"], raw_meta=meta)
        brain.enqueue_job("coarse", item_id=item["id"], lane="backlog")
        new += 1
    return new


@handler("coarse")
def coarse(job: dict):
    item = brain.get_item(job["item_id"])
    meta = (brain.get_content(item["id"]) or {}).get("raw_meta") or {}
    description = meta.get("description") or ""
    text = "\n".join(p for p in (item.get("title") or "", item.get("author") or "", description) if p)[:2000]
    if not text.strip():
        text = item.get("canonical_url") or ""
    blob = knowledge.embed(text)
    brain.replace_chunks(item["id"], [{"seq": 0, "text": text, "embedding": blob}])
    brain.set_item_vector(item["id"], blob)
    brain_search.index_item(item["id"], item.get("title") or "", description)
    return None


def start_import(source_id: int) -> dict:
    source = brain_sync.get_source(source_id)
    fields = {"import_status": "running"}
    if not source.get("import_started_at"):
        fields["import_started_at"] = datetime.now(timezone.utc)
    source = brain_sync.update_source(source_id, **fields)
    # One import chain per source: resuming (or pressing start twice) wakes the chain's next
    # batch instead of queueing a second chain that would run alongside it.
    if not brain.wake_pending_job("import", source_id=source_id):
        brain.enqueue_job("import", lane="backlog",
                          payload={"source_id": source_id, "round": int(source.get("imported") or 0)})
    return source


def reopen_import(source: dict) -> bool:
    """Whether an import called done had not reached the end after all; if so it can be started
    again from where the collector says (items already stored are skipped)."""
    collector = base.collectors().get((source["platform"], source["kind"]))
    cursor = collector.reopen(dict(source.get("import_cursor") or {})) if hasattr(collector, "reopen") else None
    if cursor is None:
        return False
    brain_sync.update_source(source["id"], import_cursor=cursor, import_done_at=None)
    return True


def pause_import(source_id: int) -> dict:
    return brain_sync.update_source(source_id, import_status="paused")


@handler("import")
def import_batch(job: dict):
    payload = job.get("payload") or {}
    source = brain_sync.get_source(int(payload.get("source_id") or 0))
    if source is None or source.get("import_status") != "running":
        return None  # paused or finished meanwhile
    collector = base.collectors().get((source["platform"], source["kind"]))
    if collector is None or not hasattr(collector, "backfill"):
        brain_sync.update_source(source["id"], import_status="done", import_done_at=datetime.now(timezone.utc))
        return None
    try:
        result = collector.backfill(source, dict(source.get("import_cursor") or {}))
    except browser.BrowserBusy as exc:
        raise Deferred(120, str(exc)) from None
    except base.CollectorError as exc:
        # Login and API problems are reported by the regular sync; try this batch again later.
        log.info("import %s waits an hour: %s", source["platform"], exc)
        brain_sync.update_source(source["id"], last_error=f"导入暂停：{exc.detail}"[:1000])
        brain.enqueue_job("import", lane="backlog", run_after=datetime.now(timezone.utc) + timedelta(hours=1),
                          payload={"source_id": source["id"], "round": int(payload.get("round") or 0) + 1})
        return None
    new = ingest_coarse(result.items)
    imported = int(source.get("imported") or 0) + new
    fields = {"import_cursor": result.cursor, "imported": imported}
    if (source.get("last_error") or "").startswith("导入暂停"):
        fields["last_error"] = ""  # this batch worked
    if result.config is not None:
        fields["config"] = result.config
    if result.stopped:  # the owner can continue it on the sources page
        brain_sync.update_source(source["id"], **{**fields, "import_status": "paused",
                                                  "last_error": f"导入暂停：{result.note}"[:1000]})
        notify.send("import_paused", f"{getattr(collector, 'name', source['platform'])}的旧收藏还没导入完",
                    f"{result.note}。已导入 {imported} 条，可以在采集状态页点「继续导入」再试。", url="/brain#/sources")
        return None
    if result.done:
        fields.update(import_status="done", import_done_at=datetime.now(timezone.utc))
        brain_sync.update_source(source["id"], **fields)
        name = getattr(collector, "name", source["platform"])
        notify.send("import_done", f"{name}的旧收藏导入完成",
                    f"共导入 {imported} 条，现在都能搜到；每天精读 {config.deep_reads_per_day()} 条。{result.note}",
                    url="/brain#/sources")
        return None
    brain_sync.update_source(source["id"], **fields)
    pace = int(getattr(collector, "import_pace_s", DEFAULT_PACE_S))
    brain.enqueue_job("import", lane="backlog", run_after=datetime.now(timezone.utc) + timedelta(seconds=pace),
                      payload={"source_id": source["id"], "round": int(payload.get("round") or 0) + 1})
    log.info("import %s: %d new this batch, %d in all", source["platform"], new, imported)
    return None


def promote(item_id: int, *, lane: str, priority: int = 0) -> bool:
    """Send a coarse item into the full pipeline. False if it is not waiting."""
    item = brain.get_item(item_id)
    if item is None or item.get("depth") != "coarse" or item.get("stage") != "coarse":
        return False
    brain.update_item(item_id, stage="queued", needs_transcript=0, error="")
    brain.enqueue_job("fetch", item_id=item_id, lane=lane, priority=priority)
    return True


def local_midnight(now: datetime | None = None) -> datetime:
    local = (now or datetime.now(timezone.utc)).astimezone()
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def queue_deep_reads(now: datetime | None = None) -> int:
    """Top up today's deep reads to the daily number (checked every minute by the worker)."""
    left = config.deep_reads_per_day() - brain_backlog.deep_reads_started_since(local_midnight(now))
    if left <= 0:
        return 0
    picked = brain_backlog.pick_for_deep_reading(left, question_distance=config.deep_question_distance(), now=now,
                                                 transcribe=config.deep_reads_transcribe(),
                                                 transcribe_max_s=config.deep_transcribe_max_s())
    return sum(promote(item_id, lane="backlog") for item_id in picked)
