"""Second-brain data layer: dedupe, isolation, full-text and vector search, job queue."""
import struct
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.data_access import brain, brain_search, system_scope, user_scope


def vec(*head):
    values = list(head) + [0.0] * (1024 - len(head))
    return struct.pack("<1024f", *values)


@pytest.fixture
def owner():
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    with user_scope(uid):
        brain.ensure_categories()
        yield uid


def new_item(ext=None, **fields):
    item, created = brain.upsert_item(platform="youtube", external_id=ext or uuid.uuid4().hex,
                                      canonical_url="https://youtu.be/x", **fields)
    assert created
    return item


def test_upsert_dedupes_per_owner(owner):
    item = new_item("abc", title="RAG 入门")
    again, created = brain.upsert_item(platform="youtube", external_id="abc")
    assert not created and again["id"] == item["id"]
    other = "u-" + uuid.uuid4().hex
    with user_scope(other):
        # Same external id for another owner is a separate item, and cannot see the first.
        mine, created = brain.upsert_item(platform="youtube", external_id="abc")
        assert created and mine["id"] != item["id"]
        assert brain.get_item(item["id"]) is None
        assert brain.list_items() == [mine]


def test_categories_seeded_once(owner):
    brain.ensure_categories()
    assert [c["code"] for c in brain.list_categories()] == ["ai", "life", "growth", "edu"]
    assert [c["name"] for c in brain.list_categories()][1:] == ["人生观点与思维", "商业与个人成长", "教育与内容创作"]


def test_phase1_categories_move_to_the_requirement_set(owner):
    from app.data_access.brain import BrainCategory, BrainTopic
    from app.data_access.session import write_session

    from sqlalchemy import delete

    with write_session() as session:  # the phase-1 seed
        session.execute(delete(BrainCategory))
        for code, name, sort in (("ai", "AI 与技术", 1), ("life", "人生观与思考", 2), ("work", "工作与效率", 3),
                                 ("other", "其他", 4)):
            session.add(BrainCategory(user_id=owner, code=code, name=name, sort=sort))
        session.add(BrainTopic(user_id=owner, name="效率", category_code="work"))
    item, _ = brain.upsert_item(platform="web", external_id="w1", category_code="work")
    brain.ensure_categories()
    assert [(c["code"], c["name"]) for c in brain.list_categories()] == [
        ("ai", "AI 与技术"), ("life", "人生观点与思维"), ("growth", "商业与个人成长"), ("edu", "教育与内容创作")]
    assert brain.get_item(item["id"])["category_code"] == "growth"
    assert brain.list_topics()[0]["category_code"] == "growth"
    brain.rename_category("life", "人生与思考")
    brain.ensure_categories()  # an owner's name survives
    assert brain.list_categories()[1]["name"] == "人生与思考"
    assert brain.rename_category("work", "x") is None and brain.rename_category("ai", " ") is None


def test_content_insight_and_json_fields(owner):
    item = new_item()
    brain.save_content(item["id"], transcript=[{"start": 0, "end": 2, "text": "你好"}],
                       transcript_source="asr")
    brain.save_insight(item["id"], {"summary_zh": "摘要", "points": ["观点一"], "concepts": ["RAG"]},
                       model="sonnet", prompt_version="brain_extract/v1")
    content = brain.get_content(item["id"])
    assert content["transcript"][0]["text"] == "你好" and content["transcript_source"] == "asr"
    insight = brain.get_insight(item["id"])
    assert insight["points"] == ["观点一"] and insight["concepts"] == ["RAG"]


def test_fulltext_search_is_owner_scoped(owner):
    item = new_item(title="检索增强生成")
    brain_search.index_item(item["id"], "检索增强生成", "RAG 先检索再生成，可以减少幻觉。复利")
    hits = brain_search.search_text("增强生成")
    assert [h["item_id"] for h in hits] == [item["id"]] and "[" in hits[0]["snippet"]
    assert [h["item_id"] for h in brain_search.search_text("复利")] == [item["id"]]  # 2-char LIKE path
    with user_scope("u-" + uuid.uuid4().hex):
        assert brain_search.search_text("增强生成") == []
    brain_search.index_item(item["id"], "新标题", "完全不同的内容")  # reindex replaces
    assert brain_search.search_text("增强生成") == []


def test_vector_search_ranks_and_scopes(owner):
    a, b = new_item(), new_item()
    brain.replace_chunks(a["id"], [{"text": "a1", "embedding": vec(1.0, 0.0)}])
    brain.replace_chunks(b["id"], [{"text": "b1", "embedding": vec(0.0, 1.0)}])
    brain.set_item_vector(a["id"], vec(1.0, 0.1))
    brain.set_item_vector(b["id"], vec(0.1, 1.0))
    hits = brain_search.knn_chunks(vec(0.9, 0.1), k=2)
    assert [h["item_id"] for h in hits] == [a["id"], b["id"]]
    assert [h["item_id"] for h in brain_search.knn_items(vec(1.0), k=5, exclude_item_id=a["id"])] == [b["id"]]
    with user_scope("u-" + uuid.uuid4().hex):
        assert brain_search.knn_chunks(vec(1.0), k=5) == []


def test_links_topics_and_delete_cascade(owner):
    a, b = new_item(), new_item()
    brain.save_content(a["id"], body_text="x")
    brain.replace_chunks(a["id"], [{"text": "a1"}])
    brain_search.index_item(a["id"], "标题甲", "内容甲内容")
    assert brain.save_links(a["id"], [{"dst_item_id": b["id"], "relation": "supports", "strength": 0.8},
                                      {"dst_item_id": b["id"], "relation": "bogus"},
                                      {"dst_item_id": a["id"], "relation": "supports"}]) == 1
    topics = brain.assign_topics(a["id"], "ai", [{"name": "RAG"}, {"name": "向量检索"}])
    assert {t["name"] for t in topics} == {"RAG", "向量检索"} and topics[0]["item_count"] == 1
    assert [t["name"] for t in brain.item_topics([a["id"]])[a["id"]]] == ["RAG", "向量检索"]
    assert brain.links_for(b["id"])[0]["relation"] == "supports"
    assert brain.delete_item(a["id"])
    assert brain.get_item(a["id"]) is None and brain.get_content(a["id"]) is None
    assert brain.links_for(b["id"]) == [] and brain.item_chunks(a["id"]) == []
    assert brain_search.search_text("内容甲") == []


def test_job_queue_lease_retry_and_dedupe(owner):
    item = new_item()
    job = brain.enqueue_job("fetch", item_id=item["id"])
    assert brain.enqueue_job("fetch", item_id=item["id"])["id"] == job["id"]  # no duplicate
    backlog = brain.enqueue_job("fetch", item_id=new_item()["id"], lane="backlog", priority=9)
    claimed = brain.claim_jobs(["fetch"], limit=5)
    assert [j["id"] for j in claimed] == [job["id"], backlog["id"]]  # realtime lane first
    assert brain.claim_jobs(["fetch"]) == []  # leased
    failed = brain.fail_job(job["id"], "boom", retry_in_s=60)
    assert failed["status"] == "queued" and failed["run_after"] > datetime.now(timezone.utc)
    assert brain.claim_jobs(["fetch"]) == []  # not due yet
    brain.finish_job(backlog["id"])
    assert brain.job_counts()["fetch"] == {"queued": 1, "done": 1}
    assert brain.fail_job(job["id"], "boom", permanent=True)["status"] == "failed"


def test_expired_lease_is_reclaimed(owner):
    job = brain.enqueue_job("embed", item_id=new_item()["id"])
    assert brain.claim_jobs(["embed"], lease_s=-1)  # lease already expired
    again = brain.claim_jobs(["embed"])
    assert again[0]["id"] == job["id"] and again[0]["attempts"] == 2


def test_jobs_are_owner_scoped(owner):
    brain.enqueue_job("fetch", item_id=new_item()["id"])
    with user_scope("u-" + uuid.uuid4().hex):
        assert brain.claim_jobs(["fetch"]) == []


def test_device_tokens_store_only_hashes(owner):
    brain.add_device_token("secret-token-value", "iPhone")
    listed = brain.list_device_tokens()
    assert listed[0]["device_name"] == "iPhone" and "token_hash" not in listed[0]
    with system_scope():
        assert brain.device_token_owner("secret-token-value") == owner
        assert brain.device_token_owner("wrong") is None
    with pytest.raises(PermissionError):
        brain.device_token_owner("secret-token-value")  # inside a user scope


def test_usage_counts_per_lane(owner):
    brain.record_usage("brain_extract", lane="realtime")
    brain.record_usage("brain_extract", lane="realtime")
    brain.record_usage("brain_link", lane="backlog")
    assert brain.usage_for_day() == {"realtime": 2, "backlog": 1}


def test_deleting_an_item_refreshes_topic_and_concept_counts(owner):
    from app.data_access import brain_knowledge

    a, b = new_item(), new_item()
    brain.assign_topics(a["id"], "ai", [{"name": "只此一条"}, {"name": "两条都有"}])
    brain.assign_topics(b["id"], "ai", [{"name": "两条都有"}])
    concept = brain_knowledge.create_concept("RAG")
    brain_knowledge.set_item_concepts(a["id"], [concept["id"]])
    assert brain.delete_item(a["id"])
    only = brain_knowledge.find_topic("只此一条")
    both = brain_knowledge.find_topic("两条都有")
    assert (only["item_count"], both["item_count"]) == (0, 1)
    assert only["page_stale"] == 1
    assert brain_knowledge.create_concept("RAG")["item_count"] == 0


def test_a_topic_name_proposed_twice_is_one_topic(owner):
    from app.data_access import brain_knowledge

    first = brain_knowledge.create_topic("同名主题", "ai")
    again = brain_knowledge.create_topic("同名主题", "ai")  # a second item understood at the same time
    assert again["id"] == first["id"]


def test_raw_meta_is_merged_not_replaced(owner):
    a = new_item()
    brain.save_content(a["id"], raw_meta={"prefetched_text": "帖子正文", "description": "简介"})
    brain.save_content(a["id"], raw_meta={"note": "我的备注"})  # shared again with a note
    assert brain.get_content(a["id"])["raw_meta"] == {"prefetched_text": "帖子正文", "description": "简介",
                                                      "note": "我的备注"}
