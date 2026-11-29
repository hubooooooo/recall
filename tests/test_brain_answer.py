"""Hybrid retrieval, citation validation and /api/brain/ask (stubbed embeddings and model)."""
import json
import uuid

import pytest

from app import db
from app.brain import answer, llm, retrieval
from app.brain.schemas import Answer
from app.data_access import brain, brain_search, user_scope
from tests.test_brain_pipeline import fake_vector


@pytest.fixture
def stub(monkeypatch):
    class Emb:
        def __init__(self, text):
            self.vector, self.model = fake_vector(text), "fake"
    monkeypatch.setattr(retrieval.embeddings, "embed_for_task", lambda text, task: Emb(text))
    calls = []

    def fake_run(task, system, user, model, *, lane="realtime", timeout=None):
        calls.append(user)
        return llm.LLMResult(value=Answer(
            answer_zh="RAG 先检索再生成 [1]，能减少幻觉 [2]。编造的来源 [9]。",
            citations=[{"source": 1, "quote": "RAG 先检索 再生成"}, {"source": 2, "quote": "这句话不在资料里"},
                       {"source": 9, "quote": "x"}, {"source": 1, "quote": "重复"}]), model="sonnet", tokens=1)
    monkeypatch.setattr(answer.llm, "run", fake_run)
    monkeypatch.setattr(llm, "configured", lambda task: True)
    return calls


def add_item(title, summary, chunks, platform="youtube"):
    from app.gateway.embeddings import vector_blob
    item, _ = brain.upsert_item(platform=platform, external_id=uuid.uuid4().hex,
                                canonical_url=f"https://www.youtube.com/watch?v={uuid.uuid4().hex[:11]}")
    brain.update_item(item["id"], title=title, stage="done", author="作者")
    brain.save_insight(item["id"], {"summary_zh": summary, "points": [summary]}, model="m", prompt_version="v1")
    brain.replace_chunks(item["id"], [{"seq": i, "text": t, "t_start": 60.0 * i, "embedding": vector_blob(fake_vector(t))}
                                      for i, t in enumerate(chunks)])
    brain.set_item_vector(item["id"], vector_blob(fake_vector(summary)))
    brain_search.index_item(item["id"], title, summary + "\n" + "\n".join(chunks))
    return item["id"]


@pytest.fixture
def owner(stub):
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    with user_scope(uid):
        yield uid


def test_hybrid_retrieval_fuses_vector_and_fulltext(owner):
    rag = add_item("RAG 入门", "RAG 先检索 再生成", ["RAG 先检索 再生成 可以 减少 幻觉", "向量 数据库 存储 片段"])
    other = add_item("红烧肉", "红烧肉 做法", ["焯水 炒糖色 小火 慢炖"])
    found = retrieval.search("RAG 先检索 再生成")
    assert found.passages[0].item_id == rag and found.passages[0].kind == "summary"
    assert other not in {p.item_id for p in found.passages[:2]}
    assert any(p.kind == "chunk" and p.t_start == 0.0 for p in found.passages)
    only = retrieval.search("做法", item_id=other)
    assert {p.item_id for p in only.passages} == {other}


def test_citations_are_validated_and_bad_markers_removed(owner, stub):
    add_item("RAG 入门", "RAG 先检索 再生成", ["RAG 先检索 再生成 可以 减少 幻觉"])
    result = answer.ask("RAG 先检索 再生成", user_id=owner)
    assert [c["n"] for c in result["citations"]] == [1, 2]
    assert result["citations"][0]["quote"] == "RAG 先检索 再生成"  # verbatim, kept
    assert result["citations"][1]["quote"] == ""  # not in the source, cleared
    assert "[9]" not in result["answer_zh"] and "[1]" in result["answer_zh"]
    assert result["citations"][1]["url"].endswith("&t=0s") and result["citations"][1]["clock"] == "0:00"
    assert "<source>" in stub[0] and "<request>RAG 先检索 再生成</request>" in stub[0]


def test_no_sources_means_no_model_call(owner, stub):
    result = answer.ask("完全无关的问题", user_id=owner)
    assert result["insufficient"] and result["citations"] == [] and stub == []


def test_ask_endpoint_json_and_stream(client, auth, monkeypatch, stub):
    db.init_db()
    owner_id = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", owner_id)
    with user_scope(owner_id):
        item_id = add_item("RAG 入门", "RAG 先检索 再生成", ["RAG 先检索 再生成 可以 减少 幻觉"])
    h = auth(owner_id)
    r = client.post("/api/brain/ask", json={"question": "RAG 先检索 再生成"}, headers=h)
    assert r.status_code == 200 and r.json()["data"]["citations"][0]["item_id"] == item_id
    with client.stream("POST", "/api/brain/ask", json={"question": "RAG 先检索 再生成", "item_id": item_id,
                                                        "stream": True}, headers=h) as s:
        events = [json.loads(line[6:]) for line in s.iter_lines() if line.startswith("data: ")]
    assert [e["type"] for e in events] == ["status", "sources", "status", "answer"]
    assert events[-1]["citations"]
    assert client.post("/api/brain/ask", json={"question": "x"}, headers=auth("intruder")).status_code == 403
    assert client.post("/api/brain/ask", json={"question": "x", "item_id": 999999}, headers=h).status_code == 404
