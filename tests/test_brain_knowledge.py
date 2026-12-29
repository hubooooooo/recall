"""Topic and concept resolution, backfill, outdated marks and the knowledge map (design §13.3)."""
import math
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.brain import knowledge
from app.data_access import brain, brain_knowledge as kn, user_scope
from app.gateway.embeddings import vector_blob


def unit(*weights):
    """A 1024-dim vector with the given leading components, normalised."""
    v = list(weights) + [0.0] * (1024 - len(weights))
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return vector_blob([x / n for x in v])


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    vectors = {}
    monkeypatch.setattr(knowledge, "embed", lambda text: vectors.get(text, unit(0, 0, 0, 1)))
    with user_scope(uid):
        brain.ensure_categories()
        yield vectors


def item(title="t", **fields):
    row, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex, **fields)
    brain.update_item(row["id"], title=title, stage="done")
    return row["id"]


def test_near_synonym_topics_merge_within_a_category(owner):
    owner["检索增强生成：先检索再生成"] = unit(1, 0.1)
    owner["RAG 实践：检索加生成"] = unit(1, 0.15)  # very close
    owner["长期主义：看长远"] = unit(0, 1)
    a, b, c = item(), item(), item()
    first = knowledge.resolve_topics("ai", [{"name": "检索增强生成", "description": "先检索再生成"}])
    assert knowledge.resolve_topics("ai", [{"name": "RAG 实践", "description": "检索加生成"}]) == first
    assert knowledge.resolve_topics("ai", [{"name": "检索增强生成"}]) == first  # exact name, no vector needed
    other = knowledge.resolve_topics("life", [{"name": "长期主义", "description": "看长远"}])
    assert other != first
    owner["RAG 实践：检索加生成"] = unit(1, 0.15)
    assert knowledge.resolve_topics("life", [{"name": "RAG 实践", "description": "检索加生成"}]) != first  # other category
    for i in (a, b):
        kn.set_item_topics(i, first)
    kn.set_item_topics(c, other)
    topic = kn.get_topic(first[0])
    assert topic["item_count"] == 2 and topic["page_stale"] == 1 and topic["last_item_at"]
    assert [t["id"] for t in kn.stale_topics()] == first  # one-item topics are not paged
    kn.save_topic_page(first[0], {"one_liner": "x"}, item_count=2, full=True)
    assert kn.stale_topics() == []
    from app.data_access.brain import BrainTopic
    from app.data_access.session import write_session
    from sqlalchemy import update
    with write_session() as session:  # a phase-1 topic: never paged, not flagged stale
        session.execute(update(BrainTopic).where(BrainTopic.id == first[0]).values(page_json="", page_stale=0))
    assert [t["id"] for t in kn.stale_topics()] == first


def test_topic_names_that_differ_only_in_spaces_case_or_width_are_one_topic(owner):
    [notion] = knowledge.resolve_topics("ai", [{"name": "Notion 入门"}])
    for n, variant in enumerate(("Notion入门", "notion 入门", "Ｎｏｔｉｏｎ　入门")):
        owner[f"{variant}：另一种说法"] = unit(0, 1, n)  # far away: the name alone decides
        assert knowledge.resolve_topics("edu", [{"name": variant, "description": "另一种说法"}]) == [notion]
        assert kn.create_topic(variant, "edu")["id"] == notion  # two items read at the same time
    assert kn.get_topic(notion)["name"] == "Notion 入门" and kn.get_topic(notion)["category_code"] == "ai"
    owner["C++"], owner["C"] = unit(0, 1), unit(1)
    assert knowledge.resolve_topics("ai", [{"name": "C++"}]) != knowledge.resolve_topics("ai", [{"name": "C"}])


def test_an_exact_topic_name_wins_over_a_variant_and_the_bigger_variant_over_a_smaller(owner):
    """Variants made before this rule stay as they are; each is still found by its own name."""
    from app.data_access.brain import BrainTopic
    from app.data_access.session import write_session
    with write_session() as session:
        rows = [BrainTopic(user_id=brain._owner(), name=name, category_code=code, item_count=count)
                for name, code, count in (("AI 绘画", "ai", 1), ("AI绘画", "edu", 5))]
        session.add_all(rows)
        session.flush()
        small, big = (r.id for r in rows)
    assert kn.find_topic("AI 绘画")["id"] == small and kn.find_topic("AI绘画")["id"] == big
    assert kn.find_topic("ai绘画")["id"] == big
    assert kn.find_topic("ai绘画", "ai")["id"] == small


def many_topics(monkeypatch, common=6):
    """More topics than are shown: `common` with two items each, then small ones in another category."""
    monkeypatch.setattr(knowledge, "COMMON_TOPICS", common)
    for n in range(common):
        topic = kn.create_topic(f"常用主题{n}", "ai", embedding=unit(0, 0, 1))
        for _ in range(2):
            kn.set_item_topics(item(), [topic["id"]])


def shown_length(topics):
    by_category = {}
    for t in topics:
        by_category.setdefault(t["category_code"], []).append(t["name"])
    names = {c["code"]: c["name"] for c in brain.list_categories()}
    return len("；".join(f"{names[code]}：{'、'.join(ts)}" for code, ts in by_category.items()))


def test_small_related_topics_are_offered_to_the_model(owner, monkeypatch):
    many_topics(monkeypatch)
    near, far, reading, unread = item(), item(), item(), item()
    of_neighbour = kn.create_topic("手冲咖啡", "life", embedding=unit(0, 0, 0, 0, 1))  # its own vector is far
    kn.set_item_topics(near, [of_neighbour["id"]])
    by_vector = kn.create_topic("咖啡豆", "life", embedding=unit(1, 0.2))
    unrelated = kn.create_topic("挂谷猜想", "edu", embedding=unit(0, 0, 0, 0, 0, 1))
    kn.set_item_topics(far, [unrelated["id"]])
    skimmed_topic = kn.create_topic("只粗读过", "edu", embedding=unit(0, 0, 0, 0, 0, 1))
    kn.set_item_topics(unread, [skimmed_topic["id"]])
    brain.update_item(unread, stage="coarse")
    for i, blob in ((near, unit(1, 0.1)), (far, unit(0, 0, 0, 0, 0, 1)), (reading, unit(1)), (unread, unit(1))):
        brain.set_item_vector(i, blob)
    monkeypatch.setattr(knowledge, "RELATED_TOPICS", 2)
    monkeypatch.setattr(knowledge, "NEAR_ITEMS", 1)
    monkeypatch.setattr(knowledge, "embed", lambda text: pytest.fail("an old favourite already has a vector"))
    common = brain.list_topics(limit=6)
    offered = knowledge.topics_to_offer(reading, "咖啡")
    assert {t["name"] for t in offered[:2]} == {"手冲咖啡", "咖啡豆"}
    assert "常用主题0" in [t["name"] for t in offered] and "挂谷猜想" not in [t["name"] for t in offered]
    assert len({t["id"] for t in offered}) == len(offered)
    assert shown_length(offered) <= shown_length(common)  # never more words than before
    assert by_vector["id"] in {t["id"] for t in offered}


def test_a_new_item_is_embedded_once_and_a_failure_falls_back_to_the_common_topics(owner, monkeypatch):
    many_topics(monkeypatch)
    small = kn.create_topic("手冲咖啡", "life", embedding=unit(1))
    reading = item()
    asked = []
    monkeypatch.setattr(knowledge, "embed", lambda text: asked.append(text) or unit(1))
    assert small["id"] in {t["id"] for t in knowledge.topics_to_offer(reading, "咖" * 5000)}
    assert asked == ["咖" * 2000]
    for error in (knowledge.Deferred(300, "down"), knowledge.Permanent("no key"),
                  knowledge.providers.ProviderError("server", "x")):
        def broken(text, error=error):
            raise error
        monkeypatch.setattr(knowledge, "embed", broken)
        assert [t["id"] for t in knowledge.topics_to_offer(reading, "咖啡")] == [
            t["id"] for t in brain.list_topics(limit=6)]


def test_a_small_library_shows_every_topic_without_an_embedding(owner, monkeypatch):
    monkeypatch.setattr(knowledge, "embed", lambda text: pytest.fail("nothing to choose from"))
    kn.create_topic("手冲咖啡", "life")
    assert [t["name"] for t in knowledge.topics_to_offer(item(), "咖啡")] == ["手冲咖啡"]


def test_concepts_match_by_alias_then_vector(owner):
    rag = knowledge.resolve_concepts([{"name": "RAG", "aliases": ["检索增强生成"]}])
    assert knowledge.resolve_concepts([{"name": "检索 增强 生成"}]) == rag  # normalised alias
    assert knowledge.resolve_concepts([{"name": "rag"}]) == rag
    owner["Retrieval-Augmented Generation"] = unit(0, 0, 0, 1)  # same vector as RAG's default
    assert knowledge.resolve_concepts([{"name": "Retrieval-Augmented Generation"}]) == rag
    owner["复利"] = unit(1)
    assert knowledge.resolve_concepts([{"name": "复利"}]) != rag
    assert knowledge.resolve_concepts([{"name": "  "}, {"name": "——"}]) == []
    a, b, c = item(), item(), item()
    for i in (a, b):
        kn.set_item_concepts(i, rag)
    kn.set_item_concepts(c, knowledge.resolve_concepts([{"name": "复利"}]))
    assert kn.items_sharing_concepts(a) == [(b, 1)]
    assert kn.item_concepts([a])[a][0]["item_count"] == 2
    found = kn.find_concept("Retrieval Augmented Generation")
    assert found and found["id"] == rag[0]


def test_backfill_gives_phase1_data_vectors_and_concepts(owner):
    from app.brain.worker import Worker

    owner["向量检索"] = unit(0, 1)
    a = item()
    brain.save_insight(a, {"summary_zh": "s", "concepts": ["RAG", "向量检索"]}, model="m", prompt_version="v1")
    brain.assign_topics(a, "ai", [{"name": "检索增强生成"}])  # phase-1 path: no topic vector
    assert knowledge.backfill_needed()
    brain.enqueue_job("backfill", lane="backlog")
    from app.data_access import current_user

    Worker(current_user(), kinds=("backfill",)).drain()
    assert not knowledge.backfill_needed()
    assert [c["name"] for c in kn.item_concepts([a])[a]] == ["RAG", "向量检索"]


def test_outdated_marks_and_reviews(owner):
    old, new = item("旧版本"), item("新版本")
    brain.save_insight(old, {"summary_zh": "s", "timeliness": "time_sensitive",
                             "review_after": datetime.now(timezone.utc) - timedelta(days=1)}, model="m", prompt_version="v")
    kn.set_item_topics(old, knowledge.resolve_topics("ai", [{"name": "工具"}]))
    kn.clear_topic_stale(kn.find_topic("工具")["id"])
    assert kn.due_reviews() == [old]
    assert kn.mark_outdated(old, "新版本改了价格", superseded_by=new)
    assert not kn.mark_outdated(old, "again")  # already flagged
    row = brain.get_item(old)
    assert (row["outdated_status"], row["superseded_by"]) == ("suspect", new) and row["outdated_at"]
    assert kn.find_topic("工具")["page_stale"] == 1  # its topic page must mention it
    assert kn.due_reviews() == []
    kn.clear_outdated(old)
    assert brain.get_item(old)["outdated_status"] == ""


def test_knowledge_map_counts_growth_and_concepts(owner):
    now = datetime.now(timezone.utc)
    ids = [item(collected_at=now - timedelta(days=d)) for d in (1, 2, 3, 10, 40)]
    topic = knowledge.resolve_topics("ai", [{"name": "智能体"}])
    for i in ids:
        kn.set_item_topics(i, topic)
    agent = knowledge.resolve_concepts([{"name": "Agent"}])
    for i in ids[:3]:
        kn.set_item_concepts(i, agent)
    owner["MCP"] = unit(0, 1)
    kn.set_item_concepts(ids[3], knowledge.resolve_concepts([{"name": "MCP"}]))
    tree = kn.knowledge_map(now=now)
    assert [c["code"] for c in tree] == ["ai", "life", "growth", "edu"]
    t = tree[0]["topics"][0]
    assert (t["item_count"], t["new_7d"], t["new_30d"], t["hot"], t["new"]) == (5, 3, 4, True, True)
    assert [c["name"] for c in t["concepts"]] == ["Agent", "MCP"]
    assert tree[0]["item_count"] == 5 and tree[1]["topics"] == []
    assert kn.hot_topics(now=now)[0]["name"] == "智能体"


def test_item_less_jobs_dedupe_by_payload(owner):
    a = brain.enqueue_job("topic_page", payload={"topic_id": 1})
    assert brain.enqueue_job("topic_page", payload={"topic_id": 1})["id"] == a["id"]
    assert brain.enqueue_job("topic_page", payload={"topic_id": 2})["id"] != a["id"]


def test_scheduler_bookkeeping(owner):
    assert kn.last_run("nightly") is None
    when = datetime(2026, 1, 1, 3, tzinfo=timezone.utc)
    kn.set_last_run("nightly", when)
    kn.set_last_run("nightly", when + timedelta(days=1))
    assert kn.last_run("nightly") == when + timedelta(days=1)


def test_a_brand_new_topic_is_new_not_heating_up(owner):
    ids = [item() for _ in range(3)]
    topic = knowledge.resolve_topics("ai", [{"name": "全新主题"}])
    for i in ids:
        kn.set_item_topics(i, topic)
    t = kn.knowledge_map()[0]["topics"][0]
    assert (t["new_7d"], t["hot"], t["new"]) == (3, False, True)


def test_topic_links_count_item_links_and_shared_items(owner):
    """The 3D map's connections: a link between items of two topics counts once per topic pair,
    and so does an item in two topics; links inside one topic do not count."""
    rag = knowledge.resolve_topics("ai", [{"name": "检索增强生成"}])[0]
    habit = knowledge.resolve_topics("life", [{"name": "习惯"}])[0]
    work = knowledge.resolve_topics("growth", [{"name": "职业"}])[0]
    i1, i2, i3, i4 = item(), item(), item(), item()
    kn.set_item_topics(i1, [rag])
    kn.set_item_topics(i2, [habit])
    kn.set_item_topics(i3, [rag, work])       # shared: rag–work
    kn.set_item_topics(i4, [rag])
    brain.save_links(i1, [{"dst_item_id": i2, "relation": "supports", "strength": 0.8},   # rag–habit
                          {"dst_item_id": i4, "relation": "extends", "strength": 0.7}])   # same topic: ignored
    brain.save_links(i3, [{"dst_item_id": i2, "relation": "contradicts", "strength": 0.9}])  # rag–habit, work–habit
    pair = lambda a, b: (min(a, b), max(a, b))  # noqa: E731
    got = {pair(l["a"], l["b"]): l["weight"] for l in kn.topic_links()}
    assert got == {pair(rag, habit): 2, pair(work, habit): 1, pair(rag, work): 1}
    assert kn.topic_links(limit=1)[0]["weight"] == 2  # strongest first


def test_embed_errors_map_to_permanent_and_deferred(monkeypatch):
    """API embedding mode without Ollama: no key is a permanent config problem, an unreachable
    embedding service is a wait — the copy must not assume Ollama either way."""
    from app.brain import jobs
    from app.gateway import providers

    def raise_kind(kind):
        def _f(text, task, **kw):
            raise providers.ProviderError(kind, "x")
        return _f

    monkeypatch.setattr(knowledge.embeddings, "embed_for_task", raise_kind("no_key"))
    with pytest.raises(jobs.Permanent) as exc:
        knowledge.embed("t")
    assert "向量模型没有配置" in str(exc.value) and "Ollama" not in str(exc.value)
    monkeypatch.setattr(knowledge.embeddings, "embed_for_task", raise_kind("connect"))
    with pytest.raises(jobs.Deferred) as exc:
        knowledge.embed("t")
    assert "向量服务暂时连不上" in str(exc.value) and "Ollama" not in str(exc.value)
