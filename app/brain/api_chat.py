"""Conversations (design §13.8): the threads kept on the server and the AG-UI run endpoint.

POST /api/brain/agui speaks the AG-UI protocol (https://docs.ag-ui.com): the request is a
RunAgentInput, the response a stream of AG-UI events. One run answers the thread's last user
message:

    RUN_STARTED
    ACTIVITY_SNAPSHOT   activityType "recall.progress": searching, what was found, writing
    TEXT_MESSAGE_START / TEXT_MESSAGE_CONTENT / TEXT_MESSAGE_END   the answer, in one piece
    CUSTOM              name "recall.answer": the answer's citations
    RUN_FINISHED        — or RUN_ERROR, in place of everything after the failure

The answer is not streamed word by word: its citations are checked and its text passes the
leak guard before anything leaves (app.brain.answer), so there is nothing to forward earlier.

The server is the conversation's memory. It keeps each thread under its threadId, and reads a
follow-up question against the turns it stored itself, not against the messages a client sends
along; of those only the last user message, the new question, is used. ``forwardedProps.item_id``
limits the question to one saved item.

Registered on the same owner-only router as app.brain.api.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import Body, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from app.brain import owner as owner_mod
from app.brain.api import ask_failure, ok, router, sse_relay
from app.data_access import brain, brain_threads as threads

log = logging.getLogger("app.brain.api_chat")

PROGRESS = "recall.progress"  # ACTIVITY_SNAPSHOT activityType
ANSWER = "recall.answer"  # CUSTOM event name
MAX_QUESTION = 1000


# ------------------------------------------------------------ threads

def _thread_view(thread: dict) -> dict:
    return {"id": thread["key"], "title": thread["title"], "about_item": thread["about_item_id"],
            "updated_at": thread["updated_at"]}


def _message_view(message: dict) -> dict:
    return {"id": message["key"], "role": message["role"], "kind": message["kind"], "content": message["content"],
            "citations": (message.get("meta") or {}).get("citations") or [], "created_at": message["created_at"]}


@router.get("/threads")
def list_threads():
    owner_mod.require_owner()
    return ok({"threads": [_thread_view(t) for t in threads.list_threads()]})


@router.get("/threads/{key}")
def get_thread(key: str):
    """A conversation nobody has asked in yet is an empty one, not an error: the browser names
    a conversation before its first question."""
    owner_mod.require_owner()
    thread = threads.get_thread(key) if threads.valid_key(key) else None
    if thread is None:
        return ok({"thread": None, "messages": []})
    return ok({"thread": _thread_view(thread), "messages": [_message_view(m) for m in threads.thread_messages(key)]})


@router.delete("/threads/{key}")
def delete_thread(key: str):
    owner_mod.require_owner()
    if not (threads.valid_key(key) and threads.delete_thread(key)):
        raise HTTPException(404, "没有这段对话")
    return ok({"deleted": key})


class ImportedMessage(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    role: Literal["user", "assistant"]
    kind: Literal["text", "error", "stopped"] = "text"
    content: str = Field(default="", max_length=threads.MAX_CONTENT)
    citations: list[dict] = Field(default_factory=list, max_length=12)


class ImportedThread(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(default="", max_length=200)
    about_item: Optional[int] = None
    updated_at: Optional[float] = None  # epoch milliseconds, as the browser kept it
    messages: list[ImportedMessage] = Field(default_factory=list, max_length=400)


class ThreadsImportBody(BaseModel):
    threads: list[ImportedThread] = Field(max_length=20)
    user_id: Optional[str] = None  # injected by SessionIdentityMiddleware


_CITATION_TEXT = ("title", "platform", "author", "kind", "clock", "quote", "outdated_reason")


def _citation(c: dict) -> dict | None:
    """A citation shaped as this server writes them: known fields, expected types, web links only."""
    try:
        n, item_id = int(c["n"]), int(c["item_id"])
    except (KeyError, TypeError, ValueError):
        return None
    url, t_start = c.get("url"), c.get("t_start")
    return {"n": n, "item_id": item_id, **{k: str(c.get(k) or "")[:500] for k in _CITATION_TEXT},
            "t_start": float(t_start) if isinstance(t_start, (int, float)) and not isinstance(t_start, bool) else None,
            "url": url[:2000] if isinstance(url, str) and url.startswith(("https://", "http://")) else "",
            "outdated": bool(c.get("outdated")), "coarse": bool(c.get("coarse"))}


def _when(ms: float | None) -> datetime | None:
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc) if ms else None
    except (OverflowError, OSError, ValueError):
        return None


@router.post("/threads/import")
def import_threads(body: ThreadsImportBody):
    """Conversations a browser kept before the server did, or one being put back after a delete.
    A thread whose id is already here is left as it is."""
    owner_mod.require_owner()
    imported = 0
    for t in body.threads:
        if not threads.valid_key(t.id):
            continue
        messages = [{"key": m.id, "role": m.role, "kind": m.kind, "content": m.content,
                     "meta": {"citations": [c for c in map(_citation, m.citations) if c]} if m.role == "assistant" else {}}
                    for m in t.messages if threads.valid_key(m.id)]
        imported += threads.import_thread(t.id, title=t.title, about_item_id=t.about_item,
                                          updated_at=_when(t.updated_at), messages=messages)
    return ok({"imported": imported})


# ------------------------------------------------------------ AG-UI run

def _bad(code: str, message: str) -> HTTPException:
    return HTTPException(422, detail={"code": code, "message": message})


def _text(content: Any) -> str:
    """Text of an AG-UI message: a string, or the text parts of a multimodal one."""
    if isinstance(content, str):
        return content
    return "\n".join(part.text for part in content or [] if isinstance(getattr(part, "text", None), str))


@router.post("/agui")
def agui_run(request: Request, body: dict = Body(...)):
    try:
        from ag_ui.core import (ActivitySnapshotEvent, CustomEvent, RunAgentInput, RunErrorEvent, RunFinishedEvent,
                                RunStartedEvent, TextMessageContentEvent, TextMessageEndEvent, TextMessageStartEvent)
        from ag_ui.encoder import EventEncoder
    except ImportError:  # deployed without re-installing requirements.txt
        raise HTTPException(503, detail={"code": "dependency_missing",
                                         "message": "缺少 ag-ui-protocol：在 Recall 目录执行 scripts/recall_setup.sh"}) from None

    from app.brain import answer, llm

    owner = owner_mod.require_owner()
    body.pop("user_id", None)  # injected by SessionIdentityMiddleware; not part of the protocol
    try:
        run = RunAgentInput.model_validate(body)
    except ValidationError:
        raise _bad("bad_input", "请求不是合法的 AG-UI RunAgentInput（需要 threadId、runId、messages）") from None
    if not threads.valid_key(run.thread_id):
        raise _bad("bad_thread", "threadId 只能用字母、数字和 _ . : -，最长 64 个字符")
    last = next((m for m in reversed(run.messages) if m.role == "user"), None)
    question = _text(last.content).strip() if last else ""
    if not question:
        raise _bad("no_question", "没有要回答的问题")
    if len(question) > MAX_QUESTION:
        raise _bad("question_too_long", f"问题太长了，请控制在 {MAX_QUESTION} 字以内")
    props = run.forwarded_props if isinstance(run.forwarded_props, dict) else {}
    item_id = props.get("item_id")
    if isinstance(item_id, bool) or not isinstance(item_id, int):
        item_id = None
    if item_id is not None and brain.get_item(item_id) is None:
        raise HTTPException(404, "没有这条内容")
    if not llm.configured("brain_answer"):
        raise HTTPException(503, detail={"code": "model_not_configured", "message": "问答模型没有配置"})

    thread_id, run_id = run.thread_id, run.run_id
    history = threads.history(thread_id, turns=answer.HISTORY_TURNS)  # before this question joins it
    threads.open_thread(thread_id, about_item_id=item_id)
    threads.add_message(thread_id, key=last.id if threads.valid_key(last.id) else "q" + uuid.uuid4().hex,
                        role="user", content=question)
    encode = EventEncoder(accept=request.headers.get("accept")).encode

    def produce(stopped):
        yield encode(RunStartedEvent(thread_id=thread_id, run_id=run_id))
        shown: dict[str, Any] = {}
        try:
            for event in answer.ask_events(question, user_id=owner, item_id=item_id, history=history):
                if event["type"] == "sources":  # shown with the status line that follows it
                    shown.update(count=event["count"], titles=event["titles"], topics=event["topics"])
                elif event["type"] == "status":
                    shown["message"] = event["message"]
                    yield encode(ActivitySnapshotEvent(message_id=f"progress-{run_id}", activity_type=PROGRESS,
                                                       content=dict(shown)))
                elif event["type"] == "answer":
                    reply = "a" + uuid.uuid4().hex
                    meta = {"citations": event["citations"], "insufficient": event["insufficient"],
                            "sources": event["sources"], "model": event.get("model", "")}
                    # Stored before it is sent: the owner may have left the page; it is there on return.
                    threads.add_message(thread_id, key=reply, role="assistant", content=event["answer_zh"], meta=meta)
                    yield encode(TextMessageStartEvent(message_id=reply, role="assistant"))
                    if event["answer_zh"]:
                        yield encode(TextMessageContentEvent(message_id=reply, delta=event["answer_zh"]))
                    yield encode(TextMessageEndEvent(message_id=reply))
                    yield encode(CustomEvent(name=ANSWER, value={"messageId": reply, **meta}))
        except Exception as exc:  # noqa: BLE001 - a failed answer is an event and a stored reply, never a broken stream
            if stopped.is_set():  # the owner pressed stop or left: the model call was ended on purpose
                threads.add_message(thread_id, key="s" + uuid.uuid4().hex, role="assistant", kind="stopped", content="")
                return
            if not isinstance(exc, llm.BrainLLMError):
                log.exception("answer failed")
            kind, message = ask_failure(exc)
            threads.add_message(thread_id, key="e" + uuid.uuid4().hex, role="assistant", kind="error", content=message)
            yield encode(RunErrorEvent(message=message, code=kind))
            return
        yield encode(RunFinishedEvent(thread_id=thread_id, run_id=run_id))

    return sse_relay(request, owner, produce)
