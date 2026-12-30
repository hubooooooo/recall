"""/api/brain: owner-only endpoints, plus two that carry their own credential.

* /api/brain/pair  — a short-lived pairing code turns this browser into the owner.
* /api/brain/inbox — the iPhone Shortcut posts shared links, authenticated by a device
  token or, without one, by the Tailscale identity ``tailscale serve`` attaches.
Both are exempt from SessionIdentityMiddleware (app.session_identity.EXEMPT_EXACT);
every other route requires the session user to be the configured owner.
"""
from __future__ import annotations

import ipaddress
import logging
import secrets
from typing import Optional

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app.auth import SESSION_COOKIE, mint_user_token
from app.brain import config, intake, owner as owner_mod, trails
from app.data_access import brain, brain_backlog, brain_knowledge as knowledge, brain_sync, system_scope, user_scope

log = logging.getLogger("app.brain.api")


def _no_store(response: Response) -> None:
    # Private, changing data: the home-screen app must never show a cached copy.
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/brain", dependencies=[Depends(_no_store)])


def ok(data, status: str = "brain"):
    return {"ok": True, "status": status, "data": data}


# ------------------------------------------------------------ pairing & identity

class PairBody(BaseModel):
    code: str = Field(min_length=10, max_length=512)


@router.post("/pair")
def pair(body: PairBody, request: Request):
    owner = owner_mod.redeem_pairing_code(body.code)
    if not owner:
        raise HTTPException(401, detail={"code": "bad_pairing_code", "message": "配对链接无效或已过期，请重新生成"})
    response = JSONResponse(ok({"paired": True}))
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(SESSION_COOKIE, mint_user_token(owner), httponly=True, samesite="lax",
                        secure=secure, max_age=30 * 24 * 3600, path="/")
    return response


@router.post("/sessions/sign-out-others")
def sign_out_other_devices(request: Request):
    """Every browser session minted before now stops working (a lost phone, a shared computer);
    this device gets a fresh one. Shortcut device tokens are separate (see /devices)."""
    import time

    from app.data_access import brain_wake
    from app.session_identity import SESSIONS_VALID_AFTER

    owner = owner_mod.require_owner()
    brain_wake.set_setting(SESSIONS_VALID_AFTER, int(time.time()))
    response = JSONResponse(ok({"signed_out_others": True}))
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(SESSION_COOKIE, mint_user_token(owner), httponly=True, samesite="lax",
                        secure=secure, max_age=30 * 24 * 3600, path="/")
    return response


@router.get("/me")
def me():
    owner_mod.require_owner()
    return ok({"owner": True})


# ------------------------------------------------------------ device tokens (Shortcut)

class DeviceBody(BaseModel):
    device_name: str = Field(default="iPhone", max_length=64)


@router.get("/devices")
def devices():
    owner_mod.require_owner()
    return ok(brain.list_device_tokens())


@router.post("/devices")
def create_device(body: DeviceBody):
    owner_mod.require_owner()
    token = "rcl_" + secrets.token_urlsafe(24)
    row = brain.add_device_token(token, body.device_name or "iPhone")
    # The token is shown exactly once; only its SHA-256 is stored.
    return ok({**{k: v for k, v in row.items() if k != "token_hash"}, "token": token})


@router.delete("/devices/{token_id}")
def delete_device(token_id: int):
    owner_mod.require_owner()
    if not brain.revoke_device_token(token_id):
        raise HTTPException(404, "没有这个设备")
    return ok({"deleted": True})


SHORTCUT_NAME = "存到 Recall.shortcut"


@router.get("/shortcut")
def shortcut():
    """The signed «存到 Recall» Shortcut (scripts/recall_shortcut.py), for the iPhone to import."""
    owner_mod.require_owner()
    path = config.data_root() / SHORTCUT_NAME
    if not path.is_file():
        raise HTTPException(404, detail={"code": "shortcut_missing",
                                         "message": "还没有生成快捷指令：在 Mac 上运行 python scripts/recall_shortcut.py"})
    return FileResponse(path, media_type="application/octet-stream", filename=SHORTCUT_NAME)


class InboxBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)  # shared text or URL
    note: str = Field(default="", max_length=2000)
    lane: str = "realtime"


# tailscale serve forwards from loopback; uvicorn --proxy-headers then reports the
# tailnet peer (100.64.0.0/10 or fd7a:115c:a1e0::/48) as the client. Loopback itself is not
# a tailnet peer: any local process (or a re-pointed page in the owner's browser) connects from
# there, and could name the owner in Tailscale-User-Login.
_TAILNET = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48")]


def _tailnet_owner(request: Request) -> Optional[str]:
    """The owner, when this request came through tailscale serve from the owner's own login.

    The web service listens on 127.0.0.1 only, so the one way in from another device is
    tailscale serve, which sets Tailscale-User-Login to the verified tailnet user.
    """
    login, owner = config.tailscale_login(), config.owner_id()
    claimed = (request.headers.get("tailscale-user-login") or "").strip().lower()
    if not (login and owner and claimed == login and request.client):
        return None
    try:
        peer = ipaddress.ip_address(request.client.host)
    except ValueError:
        return None
    return owner if any(peer in net for net in _TAILNET) else None


def _device_owner(request: Request) -> str:
    raw = request.headers.get("authorization") or ""
    token = raw[7:].strip() if raw.lower().startswith("bearer ") else ""
    if not token:
        tailnet = _tailnet_owner(request)
        if tailnet:
            return tailnet
    if not token.startswith("rcl_"):
        raise HTTPException(401, detail={"code": "device_token_required", "message": "需要设备令牌"})
    with system_scope():
        uid = brain.device_token_owner(token)
    if not uid:
        raise HTTPException(401, detail={"code": "bad_device_token", "message": "设备令牌无效或已撤销"})
    return uid


@router.post("/inbox")
def inbox(body: InboxBody, request: Request):
    # Every answer carries a top-level "message" so the Shortcut can show it as is.
    try:
        uid = _device_owner(request)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail, "message": exc.detail["message"]}, status_code=exc.status_code)
    lane = body.lane if body.lane in brain.LANES else "realtime"
    with user_scope(uid):
        try:
            item, created = intake.submit(body.text, via="share", lane=lane, note=body.note)
        except intake.NotALink as exc:
            detail = {"code": "no_link", "message": str(exc)}
            return JSONResponse({"detail": detail, "message": detail["message"]}, status_code=422)
    message = "已收到，正在处理" if created else "这条之前已经收藏过了"
    return {**ok({"item_id": item["id"], "created": created, "message": message, "title": item.get("title", "")}),
            "message": message}


# ------------------------------------------------------------ items

class SubmitBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    note: str = Field(default="", max_length=2000)
    user_id: Optional[str] = None  # injected by SessionIdentityMiddleware


@router.post("/items")
def submit_item(body: SubmitBody):
    owner_mod.require_owner()
    try:
        item, created = intake.submit(body.text, via="web", note=body.note)
    except intake.NotALink as exc:
        raise HTTPException(422, detail={"code": "no_link", "message": str(exc)}) from None
    return ok({"item": item, "created": created})


def _with_summaries(items: list[dict]) -> list[dict]:
    ids = [i["id"] for i in items]
    insights, topics = brain.get_insights(ids), brain.item_topics(ids)
    for item in items:
        insight = insights.get(item["id"]) or {}
        item["summary_zh"] = insight.get("summary_zh", "")
        item["topics"] = topics.get(item["id"], [])
    return items


@router.get("/items")
def list_items(limit: int = 30, before_id: Optional[int] = None, stage: Optional[str] = None,
               category: Optional[str] = None, platform: Optional[str] = None, depth: Optional[str] = None,
               topic_id: Optional[int] = None):
    owner_mod.require_owner()
    limit = max(1, min(limit, 200))  # the store's own bounds: "a full page" must be judged on these
    items = _with_summaries(brain.list_items(limit=limit, before_id=before_id, stage=stage, category=category,
                                             platform=platform, depth=depth, topic_id=topic_id))
    return ok({"items": items, "next_before_id": items[-1]["id"] if len(items) == limit else None})


@router.get("/insights")
def insights():
    """Numbers for the charts page (no model call)."""
    owner_mod.require_owner()
    stats = brain.insight_stats()
    names = {c["code"]: c["name"] for c in brain.list_categories()}
    tree = knowledge.knowledge_map(concepts_per_topic=0)
    topic_counts = {c["code"]: len(c["topics"]) for c in tree}
    growing = sorted((dict(t, category=c["name"]) for c in tree for t in c["topics"]),
                     key=lambda t: (-t["new_30d"], -t["item_count"]))[:10]
    return ok({**stats,
               "quota": {lane: config.daily_quota(lane) for lane in ("realtime", "backlog")},
               "categories": [{"code": code, "name": names.get(code, code), "topics": topic_counts.get(code, 0), **v}
                              for code, v in sorted(stats["categories"].items(), key=lambda kv: -kv[1]["items"])],
               "platforms": brain_backlog.depth_counts(),
               "growing": [{"id": t["id"], "name": t["name"], "category": t["category"], "item_count": t["item_count"],
                            "new_30d": t["new_30d"], "new_7d": t["new_7d"]} for t in growing if t["new_30d"]]})


def _match_text(text: str, item: dict) -> str:
    """A not-yet-read item is indexed as "title author description": the list already shows the
    title and author, so the snippet starts after them."""
    rest = text.strip()
    for part in (item.get("title"), item.get("author")):
        part = (part or "").strip()
        if part and rest.startswith(part):
            rest = rest[len(part):].lstrip(" ·:：\n")
    return rest or text


@router.get("/search")
def search_items(q: str, limit: int = 30):
    """The saved items that best match a query (the same hybrid full-text + vector retrieval
    questions use), each with the passage that matched. No model call."""
    from app.brain import answer, retrieval

    owner_mod.require_owner()
    q = q.strip()[:200]
    if not q:
        return ok({"items": [], "query": ""})
    found = retrieval.search(q, max_items=max(1, min(limit, 60)), chunks_per_item=1, survey=False)
    best: dict[int, retrieval.Passage] = {}
    for passage in found.passages:
        best.setdefault(passage.item_id, passage)
    items = _with_summaries([dict(found.items[i]) for i in best if i in found.items])
    for item in items:
        p = best[item["id"]]
        item["match"] = {"text": _match_text(p.text, item)[:240], "kind": p.kind, "t_start": p.t_start,
                         "url": answer.deep_link(item, p.t_start)}
    return ok({"items": items, "query": q, "topics": found.topics})


@router.get("/items/{item_id}")
def get_item(item_id: int):
    from app.brain import actions

    owner_mod.require_owner()
    item = brain.get_item(item_id)
    if item is None:
        raise HTTPException(404, "没有这条内容")
    links = brain.links_for(item_id)
    other_ids = {l["dst_item_id"] if l["src_item_id"] == item_id else l["src_item_id"] for l in links}
    others = brain.get_items(other_ids)
    related = []
    for l in links:  # "earlier": the other item came before this one (design §13.9)
        other = others.get(l["dst_item_id"] if l["src_item_id"] == item_id else l["src_item_id"])
        related.append({**l, "other": other, **(trails.seen_from(item, l, other) if other else {})})
    # Not deep-read yet: no links were judged, so say what it sits close to instead (design §13.9).
    loose = trails.similar_read(item) if item.get("stage") != "done" and not links else {"similar": [], "trails": []}
    content = brain.get_content(item_id) or {}
    newer = brain.get_item(item["superseded_by"]) if item.get("superseded_by") else None
    insight = brain.get_insight(item_id)
    return ok({"item": item, "insight": insight, **loose,
               "actions": actions.for_item(item_id, (insight or {}).get("actions", [])),
               "topics": brain.item_topics([item_id]).get(item_id, []),
               "concepts": knowledge.item_concepts([item_id]).get(item_id, []),
               "superseded_by": {"id": newer["id"], "title": newer["title"]} if newer else None,
               "links": [r for r in related if r["other"]],
               "transcript": content.get("transcript") or [], "body_text": content.get("body_text", ""),
               "transcript_source": content.get("transcript_source", "none"),
               "jobs": brain.item_jobs(item_id)})


@router.post("/items/{item_id}/retry")
def retry_item(item_id: int):
    owner_mod.require_owner()
    item = brain.get_item(item_id)
    if item is None:
        raise HTTPException(404, "没有这条内容")
    brain.update_item(item_id, stage="queued", error="")
    brain.enqueue_job("fetch", item_id=item_id, priority=10)
    return ok({"queued": True})


@router.post("/items/{item_id}/deepen")
def deepen_item(item_id: int):
    """Read an imported old favourite now (realtime lane, outside the daily number)."""
    from app.brain import backlog

    owner_mod.require_owner()
    if brain.get_item(item_id) is None:
        raise HTTPException(404, "没有这条内容")
    return ok({"queued": backlog.promote(item_id, lane="realtime", priority=9)})


@router.post("/items/{item_id}/still-valid")
def item_still_valid(item_id: int):
    """The owner overrules a "possibly outdated" mark."""
    from app.brain import topics as topic_pages

    owner_mod.require_owner()
    if brain.get_item(item_id) is None:
        raise HTTPException(404, "没有这条内容")
    topic_pages.still_valid(item_id)
    return ok({"item": brain.get_item(item_id)})


@router.delete("/items/{item_id}")
def delete_item(item_id: int, confirm: bool = False):
    owner_mod.require_owner()
    if not confirm:
        raise HTTPException(400, detail={"code": "confirm_required", "message": "删除需要 confirm=true"})
    if not brain.delete_item(item_id):
        raise HTTPException(404, "没有这条内容")
    from app.brain import covers

    covers.remove(item_id)
    return ok({"deleted": True})


@router.get("/items/{item_id}/cover")
def item_cover(item_id: int):
    """The item's cover from this Mac's copy (downloaded once from the platform's public image host)."""
    from app.brain import covers

    owner_mod.require_owner()
    item = brain.get_item(item_id)
    if item is None:
        raise HTTPException(404, "没有这条内容")
    try:
        path = covers.fetch(item)
    except (covers.CoverError, httpx.HTTPError) as exc:
        raise HTTPException(404, detail={"code": "no_cover", "message": str(exc)[:200] or "封面下载失败"}) from None
    return FileResponse(path, media_type=covers.media_type(path),
                        headers={"Cache-Control": "private, max-age=2592000", "X-Content-Type-Options": "nosniff"})


@router.get("/status")
def status():
    owner_mod.require_owner()
    depth = brain_backlog.depth_counts()
    totals = {k: sum(v.get(k, 0) for v in depth.values()) for k in ("deep", "coarse", "to_transcribe", "reading", "failed")}
    return ok({"stages": brain.stage_counts(), "jobs": brain.job_counts(), "usage_today": brain.usage_for_day(),
               "depth": totals})


# ------------------------------------------------------------ questions

class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    item_id: Optional[int] = None
    stream: bool = False
    user_id: Optional[str] = None  # injected by SessionIdentityMiddleware


def ask_failure(exc: Exception) -> tuple[str, str]:
    """(kind, what to tell the owner) for an answer that failed."""
    from app.brain import llm

    kind = exc.kind if isinstance(exc, llm.BrainLLMError) else ""
    message = {"quota": "今天的模型额度用完了", "busy": "模型正在忙别的任务，过一两分钟再问",
               "limited": "模型额度暂时用完了（订阅限流或中转站余额不足），过一会儿再问"}.get(kind, "回答失败，请稍后再试")
    return kind or "failed", message


def sse_relay(request: Request, owner: str, produce):
    """A text/event-stream response of the SSE frames that produce(stopped) yields.

    One thread runs produce inside the owner's scope for the whole answer; the response only
    relays the frames (a sync generator would hop between contexts). ``stopped`` is set once the
    client is gone — stop pressed or page closed — which also ends the model call
    (app.gateway.cancel). produce reports its own failures as frames; one that still raises just
    ends the stream."""
    import queue
    import threading

    from fastapi.responses import StreamingResponse
    from starlette.concurrency import run_in_threadpool

    pending: queue.Queue = queue.Queue()
    stopped = threading.Event()

    def run():
        from app.gateway import cancel

        cancel.bind(stopped)
        with user_scope(owner):
            try:
                for frame in produce(stopped):
                    pending.put(frame)
            except Exception:  # noqa: BLE001 - never a broken stream
                log.exception("answer stream failed")
            finally:
                pending.put(None)

    threading.Thread(target=run, name="brain-ask", daemon=True).start()

    async def frames():
        # Wait in short steps: a thread-pool wait cannot be cancelled, so a client that went away
        # (stop pressed, page closed) would only be noticed after the model had finished. Moving
        # between pages keeps the stream open, so an answer left behind still finishes.
        try:
            while True:
                try:
                    frame = await run_in_threadpool(pending.get, True, 0.5)
                except queue.Empty:
                    if await request.is_disconnected():
                        return
                    continue
                if frame is None:
                    return
                yield frame
        finally:
            stopped.set()

    return StreamingResponse(frames(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/ask")
def ask(body: AskBody, request: Request):
    """One question, no conversation: kept for pages loaded before /agui existed."""
    import json

    from app.brain import answer, llm

    owner = owner_mod.require_owner()
    if body.item_id is not None and brain.get_item(body.item_id) is None:
        raise HTTPException(404, "没有这条内容")
    if not llm.configured("brain_answer"):
        raise HTTPException(503, detail={"code": "model_not_configured", "message": "问答模型没有配置"})

    if not body.stream:
        try:
            return ok(answer.ask(body.question, user_id=owner, item_id=body.item_id))
        except llm.BrainLLMError as exc:
            raise HTTPException(502, detail={"code": exc.kind, "message": ask_failure(exc)[1]}) from None

    def sse(event: dict) -> str:
        return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"

    def produce(stopped):
        try:
            for event in answer.ask_events(body.question, user_id=owner, item_id=body.item_id):
                yield sse(event)
        except Exception as exc:  # noqa: BLE001 - report as an event, never a broken stream
            yield sse({"type": "error", "message": ask_failure(exc)[1]})

    return sse_relay(request, owner, produce)


@router.get("/topics")
def topics():
    owner_mod.require_owner()
    return ok({"topics": brain.list_topics(), "categories": brain.list_categories()})


@router.get("/map")
def knowledge_map():
    """Categories → topics → concepts with growth counts (no model calls)."""
    owner_mod.require_owner()
    tree = knowledge.knowledge_map()
    return ok({"categories": tree, "hot": knowledge.hot_topics()})


@router.get("/map/graph")
def knowledge_graph():
    """The knowledge graph: categories → topics (as on /map) plus how strongly topics are connected."""
    owner_mod.require_owner()
    tree = knowledge.knowledge_map(concepts_per_topic=0)
    present = {t["id"] for c in tree for t in c["topics"]}
    links = [l for l in knowledge.topic_links() if l["a"] in present and l["b"] in present]
    return ok({"categories": tree, "links": links})


@router.get("/topics/{topic_id}")
def topic_detail(topic_id: int):
    owner_mod.require_owner()
    topic = knowledge.get_topic(topic_id)
    if topic is None:
        raise HTTPException(404, "没有这个主题")
    items = knowledge.topic_items(topic_id)
    ids = [i["id"] for i in items]
    insights, topics_of = brain.get_insights(ids), brain.item_topics(ids)
    related: dict[int, dict] = {}
    for item_id in ids:  # topics that share items with this one
        for t in topics_of.get(item_id, []):
            if t["id"] != topic_id:
                related.setdefault(t["id"], {**t, "shared": 0})["shared"] += 1
    done = sum(1 for i in items if i.get("stage") == "done")
    page = topic.get("page") or None
    if not page and done >= 2:  # first visit: write the page now instead of waiting for the night
        brain.enqueue_job("topic_page", payload={"topic_id": topic_id})
    category = next((c for c in brain.list_categories() if c["code"] == topic.get("category_code")), None)
    return ok({"topic": {k: v for k, v in topic.items() if k != "page"}, "page": page,
               "category": category, "generating": knowledge.topic_page_pending(topic_id),
               "items": [{**i, "summary_zh": (insights.get(i["id"]) or {}).get("summary_zh", "")} for i in items],
               "related": sorted(related.values(), key=lambda t: -t["shared"])[:8]})


@router.post("/topics/{topic_id}/refresh")
def refresh_topic(topic_id: int):
    owner_mod.require_owner()
    if knowledge.get_topic(topic_id) is None:
        raise HTTPException(404, "没有这个主题")
    brain.enqueue_job("topic_page", payload={"topic_id": topic_id, "full": True})
    return ok({"queued": True})


class CategoryBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)


@router.patch("/categories/{code}")
def rename_category(code: str, body: CategoryBody):
    owner_mod.require_owner()
    row = brain.rename_category(code, body.name)
    if row is None:
        raise HTTPException(404, "没有这个大类")
    return ok(row)


# ------------------------------------------------------------ sources (phase 3)

def _source_view(source: dict, depth: dict | None = None) -> dict:
    from app.brain import config, sync
    from app.brain.collectors import base

    runs = brain_sync.recent_runs(source["id"], limit=8)
    collector = base.collectors().get((source["platform"], source["kind"]))
    counts = (depth if depth is not None else brain_backlog.depth_counts()).get(source["platform"], {})
    waiting = counts.get("coarse", 0) + counts.get("reading", 0)
    diagnosis = next((r.get("diagnosis") for r in runs if not r["ok"] and r.get("diagnosis")), None)
    hint = sync.login_hint(source["platform"])
    return {**{k: v for k, v in source.items() if k not in ("cursor", "import_cursor")}, "name": sync.describe(source),
            "login_command": hint["command"], "login_text": hint["text"], "diagnosis": diagnosis,
            "can_import": bool(collector and hasattr(collector, "backfill")), "depth": counts,
            "deep_per_day": config.deep_reads_per_day(),
            "days_left": -(-waiting // max(1, config.deep_reads_per_day())) if waiting else 0,
            "runs": [{k: r[k] for k in ("id", "started_at", "finished_at", "ok", "found", "new", "error_kind",
                                         "error_detail")} for r in runs]}


@router.get("/sources")
def sources():
    owner_mod.require_owner()
    depth = brain_backlog.depth_counts()
    return ok({"sources": [_source_view(s, depth) for s in brain_sync.list_sources()]})


class ImportBody(BaseModel):
    action: str = Field(pattern="^(start|pause)$")


@router.post("/sources/{source_id}/import")
def source_import(source_id: int, body: ImportBody):
    from app.brain import backlog
    from app.brain.collectors import base

    owner_mod.require_owner()
    source = brain_sync.get_source(source_id)
    if source is None:
        raise HTTPException(404, "没有这个采集位置")
    collector = base.collectors().get((source["platform"], source["kind"]))
    if not (collector and hasattr(collector, "backfill")):
        raise HTTPException(400, detail={"code": "no_import", "message": "这个平台还不支持导入旧收藏"})
    if body.action == "start":
        if source.get("import_status") == "done" and not backlog.reopen_import(source):
            raise HTTPException(409, detail={"code": "import_done", "message": "旧收藏已经导入完了"})
        backlog.start_import(source_id)
    else:
        backlog.pause_import(source_id)
    return ok(_source_view(brain_sync.get_source(source_id)))


@router.post("/sources/{source_id}/sync")
def sync_now(source_id: int):
    owner_mod.require_owner()
    source = brain_sync.get_source(source_id)
    if source is None:
        raise HTTPException(404, "没有这个采集位置")
    brain.enqueue_job("sync", payload={"source_id": source_id, "manual": True})
    return ok({"queued": True})


class SourceBody(BaseModel):
    enabled: Optional[bool] = None
    folders: Optional[dict[str, bool]] = None  # Bilibili folder id → on / off


@router.patch("/sources/{source_id}")
def update_source(source_id: int, body: SourceBody):
    owner_mod.require_owner()
    source = brain_sync.get_source(source_id)
    if source is None:
        raise HTTPException(404, "没有这个采集位置")
    fields: dict = {}
    if body.enabled is not None:
        fields["enabled"] = int(body.enabled)
        if body.enabled:
            fields["next_run_at"] = None  # run soon after being switched back on
    if body.folders:
        config = dict(source.get("config") or {})
        folders = dict(config.get("folders") or {})
        for fid, on in body.folders.items():
            if fid in folders:
                folders[fid] = {**folders[fid], "enabled": bool(on)}
        config["folders"] = folders
        fields["config"] = config
    return ok(_source_view(brain_sync.update_source(source_id, **fields)))


@router.get("/notifications")
def notifications(limit: int = 30):
    owner_mod.require_owner()
    return ok(brain_sync.list_notifications(limit=max(1, min(limit, 100))))


# ------------------------------------------------------------ web push

@router.get("/push/key")
def push_key():
    from app.brain import push

    owner_mod.require_owner()
    return ok({"public_key": push.public_key()})


class SubscribeBody(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: dict[str, str]
    device_name: str = Field(default="", max_length=64)


@router.post("/push/subscribe")
def push_subscribe(body: SubscribeBody):
    owner_mod.require_owner()
    if not body.endpoint.startswith("https://") or not {"p256dh", "auth"} <= set(body.keys):
        raise HTTPException(422, detail={"code": "bad_subscription", "message": "订阅信息不完整"})
    brain.save_push_subscription(body.endpoint, body.keys, body.device_name or "设备")
    return ok({"devices": _devices()})


def _devices() -> list[dict]:
    return [{"device_name": s["device_name"], "created_at": s["created_at"], "endpoint_tail": s["endpoint"][-12:],
             "service": s["endpoint"].split("/")[2]} for s in brain.list_push_subscriptions()]


@router.get("/push/devices")
def push_devices():
    owner_mod.require_owner()
    return ok({"devices": _devices()})


@router.post("/push/test")
def push_test():
    from app.brain import notify

    owner_mod.require_owner()
    sent = notify.send("test", "Recall 测试通知", "收到这条，说明采集出问题时你能及时知道。", url="/brain#/settings")
    return ok({"delivered": sent["delivered"], "error": sent["error"]})


@router.post("/pair-link")
def pair_link():
    """A paired device creates a 10-minute link for another device (e.g. Mac → iPhone)."""
    owner_mod.require_owner()
    return ok({"url": owner_mod.pairing_url(), "expires_in_s": owner_mod.PAIR_TTL_S})


# Phase 5 endpoints (digests, actions, topic clean-up, drafts) register on the same router,
# and so do the conversations (threads, the AG-UI run endpoint) and the trails.
from app.brain import api_wake  # noqa: E402,F401
from app.brain import api_chat  # noqa: E402,F401
from app.brain import api_trails  # noqa: E402,F401
