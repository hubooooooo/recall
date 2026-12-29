"""/api/brain endpoints of phase 5: digests, actions, topic clean-up, drafts and push
settings (design §13.6). Registered on the same owner-only router as app.brain.api.
"""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.brain import owner as owner_mod
from app.brain.api import ok, router
from app.data_access import brain, brain_output as store, brain_wake as wake


def _bad(code: str, message: str, status: int = 400):
    raise HTTPException(status, detail={"code": code, "message": message})


# ------------------------------------------------------------ digests

def _digest_view(digest: dict) -> dict:
    payload = digest.get("payload") or {}
    out = {k: v for k, v in digest.items() if k != "payload"}
    out.update(payload)
    if digest["kind"] == "weekly":
        out["proposals"] = _proposals("pending")
    return out


@router.get("/digests")
def digests(kind: Optional[str] = None, limit: int = 30):
    owner_mod.require_owner()
    rows = wake.list_digests(kind if kind in ("daily", "weekly") else None, limit=max(1, min(limit, 100)))
    return ok([{k: v for k, v in d.items() if k != "payload"} for d in rows])


@router.get("/digests/{digest_id}")
def digest_detail(digest_id: int):
    owner_mod.require_owner()
    digest = wake.get_digest(digest_id)
    if digest is None:
        raise HTTPException(404, "没有这份日报")
    return ok(_digest_view(digest))


class DigestBody(BaseModel):
    kind: str = Field(pattern="^(daily|weekly)$")


@router.post("/digests")
def make_digest(body: DigestBody):
    """「立即生成」: build today's digest or this week's summary now, without a push."""
    from app.brain import digest

    owner_mod.require_owner()
    job = brain.enqueue_job("digest", lane="realtime", max_attempts=digest.MAX_ATTEMPTS,
                            payload={"kind": body.kind, "period": digest.period_key(body.kind), "manual": True})
    return ok({"queued": True, "job_id": job["id"]})


# ------------------------------------------------------------ actions

@router.get("/actions")
def actions(status: str = "open", limit: int = 50, offset: int = 0):
    owner_mod.require_owner()
    if status not in wake.ACTION_STATUSES:
        _bad("bad_status", "状态只能是 open、done 或 dropped")
    rows = wake.list_actions(status, limit=max(1, min(limit, 200)), offset=max(0, offset))
    return ok({"actions": rows, "counts": wake.action_counts()})


class ActionBody(BaseModel):
    decision: str = Field(pattern="^(done|dropped|later|open)$")


class AddActionBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/items/{item_id}/actions")
def add_action(item_id: int, body: AddActionBody):
    """「加入待办」 next to one of the item's suggestions; adding it again changes nothing."""
    from app.brain import actions as actions_mod

    owner_mod.require_owner()
    row = actions_mod.add(item_id, body.text)
    if row is None:
        raise HTTPException(404, "这条收藏里没有这件事了，可能刚重新读过")
    return ok(row)


@router.post("/actions/{action_id}")
def decide_action(action_id: int, body: ActionBody):
    from app.brain import actions as actions_mod

    owner_mod.require_owner()
    row = actions_mod.decide(action_id, body.decision)
    if row is None:
        raise HTTPException(404, "没有这条行动")
    return ok(row)


# ------------------------------------------------------------ topic clean-up

def _proposals(status: str) -> list[dict]:
    categories = {c["code"]: c["name"] for c in brain.list_categories()}
    return [{**p, "category": categories.get(p["category_code"], "")} for p in wake.list_proposals(status)]


@router.get("/proposals")
def proposals(status: str = "pending"):
    owner_mod.require_owner()
    return ok(_proposals(status if status in ("pending", "applied", "dismissed") else "pending"))


class ProposalBody(BaseModel):
    decision: str = Field(pattern="^(apply|dismiss)$")


@router.post("/proposals/{proposal_id}")
def decide_proposal(proposal_id: int, body: ProposalBody):
    from app.brain import organize

    owner_mod.require_owner()
    if wake.get_proposal(proposal_id) is None:
        raise HTTPException(404, "没有这条建议")
    if body.decision == "dismiss":
        organize.dismiss(proposal_id)
        return ok(wake.get_proposal(proposal_id))
    try:
        return ok(organize.apply(proposal_id))
    except ValueError as exc:
        _bad("cannot_apply", str(exc), 409)


# ------------------------------------------------------------ drafts

@router.get("/outputs/options")
def output_options():
    from app.brain import outputs

    owner_mod.require_owner()
    topics = sorted(brain.list_topics(limit=2000), key=lambda t: (-(t.get("item_count") or 0), t["name"]))
    return ok({"kinds": [{"code": k, "name": outputs.KIND_NAMES[k], "forms": list(outputs.FORMS[k])} for k in outputs.FORMS],
               "periods": [{"days": 90, "name": "最近 3 个月"}, {"days": 180, "name": "最近半年"},
                           {"days": 365, "name": "最近一年"}, {"days": None, "name": "全部"}],
               "topics": [{"id": t["id"], "name": t["name"], "item_count": t.get("item_count") or 0}
                          for t in topics if t.get("item_count")]})


@router.get("/outputs")
def outputs_list(limit: int = 50):
    from app.brain import outputs

    owner_mod.require_owner()
    return ok([{**o, "kind_name": outputs.KIND_NAMES.get(o["kind"], o["kind"])}
               for o in store.list_outputs(limit=max(1, min(limit, 200)))])


class OutputBody(BaseModel):
    kind: str = Field(pattern="^(write|course|think|review)$")
    form: str = Field(default="", max_length=32)
    topic_id: Optional[int] = None
    request: str = Field(default="", max_length=2000)
    period_days: Optional[int] = None


@router.post("/outputs")
def create_output(body: OutputBody):
    from app.brain import outputs

    owner_mod.require_owner()
    try:
        row = outputs.start(kind=body.kind, form=body.form, topic_id=body.topic_id, request=body.request,
                            period_days=body.period_days)
    except outputs.OutputError as exc:
        _bad("bad_output", str(exc))
    return ok(outputs.view(row))


def _output(output_id: int) -> dict:
    row = store.get_output(output_id)
    if row is None:
        raise HTTPException(404, "没有这份草稿")
    return row


@router.get("/outputs/{output_id}")
def output_detail(output_id: int):
    from app.brain import outputs

    owner_mod.require_owner()
    return ok(outputs.view(_output(output_id)))


class OutputEdit(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    body: Optional[str] = Field(default=None, max_length=30000)


@router.patch("/outputs/{output_id}")
def edit_output(output_id: int, body: OutputEdit):
    from app.brain import outputs

    owner_mod.require_owner()
    row = _output(output_id)
    if row["status"] == "generating":
        _bad("busy", "还在生成，等一下", 409)
    fields = {k: v for k, v in (("title", body.title), ("body", body.body)) if v is not None}
    return ok(outputs.view(store.update_output(output_id, **fields)))


class ReviseBody(BaseModel):
    feedback: str = Field(default="", max_length=1000)


@router.post("/outputs/{output_id}/revise")
def revise_output(output_id: int, body: ReviseBody):
    from app.brain import outputs

    owner_mod.require_owner()
    _output(output_id)
    try:
        return ok(outputs.view(outputs.revise(output_id, body.feedback)))
    except outputs.OutputError as exc:
        _bad("bad_output", str(exc), 409)


@router.post("/outputs/{output_id}/final")
def finalize_output(output_id: int):
    from app.brain import outputs

    owner_mod.require_owner()
    row = _output(output_id)
    if row["status"] not in ("draft", "final"):
        _bad("not_ready", "草稿还没生成好", 409)
    return ok(outputs.view(store.update_output(output_id, status="final")))


@router.delete("/outputs/{output_id}")
def delete_output(output_id: int):
    owner_mod.require_owner()
    _output(output_id)
    store.delete_output(output_id)
    return ok({"deleted": True})


# ------------------------------------------------------------ push settings

@router.get("/settings/push")
def push_settings():
    from app.brain import prefs

    owner_mod.require_owner()
    return ok(prefs.push())


class PushSettingsBody(BaseModel):
    daily: Optional[dict] = None
    weekly: Optional[dict] = None
    actions: Optional[dict] = None


@router.patch("/settings/push")
def update_push_settings(body: PushSettingsBody):
    from app.brain import prefs

    owner_mod.require_owner()
    try:
        return ok(prefs.update_push(body.model_dump(exclude_none=True)))
    except (TypeError, ValueError) as exc:
        _bad("bad_setting", str(exc))
