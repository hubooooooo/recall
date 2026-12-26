"""Hybrid retrieval, citation validation and /api/brain/ask (stubbed embeddings and model)."""
import json
import uuid

import pytest
from pydantic import ValidationError

from app import db
from app.brain import answer, llm, retrieval
from app.brain.schemas import QUOTE_MAX_CHARS, Answer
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


def test_an_overlong_quote_is_cut_instead_of_voiding_the_answer(owner, monkeypatch):
    passage = "RAG 先检索 再生成 " + "可以减少幻觉并给出出处" * 40
    add_item("RAG 入门", "RAG 先检索 再生成", [passage])
    raw = json.dumps({"answer_zh": "先检索再生成 [2]。", "citations": [{"source": 2, "quote": passage}]}, ensure_ascii=False)
    value = Answer.model_validate_json(raw)  # what the gateway and llm.run check
    assert value.citations[0].quote == passage[:QUOTE_MAX_CHARS].rstrip()
    monkeypatch.setattr(answer.llm, "run", lambda *a, **k: llm.LLMResult(value=value, model="m", tokens=1))
    result = answer.ask("RAG 先检索 再生成", user_id=owner)
    quote = result["citations"][0]["quote"]
    assert quote and quote in passage  # still verbatim, so it survives the source check


def test_an_answer_must_state_its_citations():
    schema = Answer.model_json_schema()
    assert "citations" in schema["required"]  # the model is told
    assert list(schema["properties"])[-1] == "answer_zh"  # fields behind the long text get left out
    with pytest.raises(ValidationError):  # and a reply without them is retried, not shown sourceless
        Answer.model_validate_json('{"answer_zh": "先检索再生成 [1]。"}')
    assert Answer.model_validate_json('{"answer_zh": "没有讲到", "citations": []}').citations == []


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


def test_recall_questions_pull_in_topic_items_with_dates_and_outdated_marks(owner, stub):
    from app.data_access import brain_knowledge as kn
    from app.gateway.embeddings import vector_blob

    assert retrieval.is_recall_question("我对 Agent 知道些什么？")
    assert retrieval.is_recall_question("关于复利我都收藏过哪些")
    assert not retrieval.is_recall_question("RAG 是什么")

    a = add_item("Agent 入门", "智能体 自己 调用 工具", ["智能体 规划 执行"])
    b = add_item("工具调用 价格", "调用 一次 一美分", ["计费 方式"])  # does not share the question's words
    kn.mark_outdated(b, "价格已经变了")
    topic = kn.create_topic("智能体", "ai", embedding=vector_blob(fake_vector("我对 智能体 知道 些 什么")))
    for i in (a, b):
        kn.set_item_topics(i, [topic["id"]])
    found = retrieval.search("我对 智能体 知道 些 什么")
    assert {a, b} <= set(found.items) and [t["name"] for t in found.topics] == ["智能体"]
    context = answer.build_context(found)
    assert "收藏于" in context and "可能已过时：价格已经变了" in context

    events = list(answer.ask_events("我对 智能体 知道 些 什么", user_id=owner))
    assert any("主题：智能体" in (e.get("message") or "") for e in events)
    final = events[-1]
    flags = {c["item_id"]: c["outdated"] for c in final["citations"]}
    assert flags and all(isinstance(v, bool) for v in flags.values())
