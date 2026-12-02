"""Trails (design §13.9): saved items in the order they appeared and the links between them.
Read-only and model-free: the links are the ones the pipeline already stored."""
import math
import uuid
from datetime import datetime, timezone

import pytest

from app import db
from app.brain import knowledge, trails
from app.data_access import brain, brain_knowledge as kn, brain_search, user_scope
from app.gateway.embeddings import vector_blob


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    uid = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", uid)
    monkeypatch.setattr(knowledge, "embed", lambda text: None)
    with user_scope(uid):
        brain.ensure_categories()
    return uid


def day(month, d=1, year=2024):
    return datetime(year, month, d, tzinfo=timezone.utc)


def add(title, published=None, *, via="import", stage="done", read=True):
    row, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex, canonical_url=f"https://e.com/{uuid.uuid4().hex}",
                               via=via)
    brain.update_item(row["id"], title=title, stage=stage, published_at=published)
    if read:
        brain.save_insight(row["id"], {"summary_zh": f"{title}的摘要"}, model="m", prompt_version="p")
    return row["id"]


def link(dst, relation="extends", strength=0.7, why=""):
    return {"dst_item_id": dst, "relation": relation, "strength": strength, "rationale_zh": why}


@pytest.mark.parametrize("stored, src_is_later, shown", [
    ("旧内容讲定位，新内容给出实操流程。", True, "较早那条讲定位，较晚那条给出实操流程。"),
    # an old favourite read after a newer item: what the reason calls 新内容 is the earlier one
    ("旧内容讲定位，新内容给出实操流程。", False, "较晚那条讲定位，较早那条给出实操流程。"),
    ("同系列周报；旧条讲卸任，新条是早期进展，旧条目有更多细节。", True, "同系列周报；较早那条讲卸任，较晚那条是早期进展，较早那条有更多细节。"),
    ("都在讲最新内容和新条件下的旧条款。", True, "都在讲最新内容和新条件下的旧条款。"),  # ordinary words stay
    ("都讲同一个概念。", False, "都讲同一个概念。"),
])
def test_a_link_reason_names_its_items_by_time(stored, src_is_later, shown):
    assert trails.plain_rationale(stored, src_is_later=src_is_later) == shown


def test_a_topic_trail_runs_in_the_order_things_appeared(owner):
    with user_scope(owner):
        topic = knowledge.resolve_topics("ai", [{"name": "算力投资"}])[0]
        other_topic = knowledge.resolve_topics("ai", [{"name": "别的主题"}])[0]
        # read (and therefore linked) in an order that is not the order of publication
        late = add("十一月：已经上市", day(11))
        early = add("二月：访谈", day(2))
        middle = add("十月：预计上市", day(10))
        elsewhere = add("别处的一条", day(5))
        undated = add("没有发布时间的一条")  # falls back to when it was saved: now, so it comes last
        for i in (late, early, middle, undated):
            kn.set_item_topics(i, [topic])
        kn.set_item_topics(elsewhere, [other_topic])
        brain.save_links(early, [link(late, "supports", 0.6, "旧内容给出数据，新内容是早先的判断。")])
        brain.save_links(middle, [link(late, "updates", 0.8, "新内容「预计上市」已成为过去。"),
                                  link(early, "extends", 0.5, "新内容补充了融资细节。"),
                                  link(elsewhere, "same_concept", 0.9, "讲同一件事。")])
        trail = trails.topic_trail(topic)
    assert [i["id"] for i in trail] == [early, middle, late, undated]
    by_id = {i["id"]: i for i in trail}
    assert by_id[early]["prev"] == [] and by_id[undated]["prev"] == []
    assert by_id[early]["summary_zh"] == "二月：访谈的摘要" and by_id[early]["when"] == day(2)
    # every link hangs on its later end and points back at the earlier one, strongest first
    assert [(p["item_id"], p["relation"]) for p in by_id[late]["prev"]] == [(middle, "updates"), (early, "supports")]
    assert by_id[late]["prev"][0]["rationale_zh"] == "较早那条「预计上市」已成为过去。"
    assert by_id[late]["prev"][1]["rationale_zh"] == "较晚那条给出数据，较早那条是早先的判断。"
    assert [(p["item_id"], p["rationale_zh"]) for p in by_id[middle]["prev"]] == [(early, "较晚那条补充了融资细节。")]
    assert by_id[middle]["outside"] == 1 and by_id[late]["outside"] == 0  # the link that leaves the topic


def test_topic_trail_endpoint(client, auth, owner):
    with user_scope(owner):
        topic = knowledge.resolve_topics("ai", [{"name": "智能体"}])[0]
        first, second = add("先发布的", day(3)), add("后发布的", day(6))
        kn.set_item_topics(first, [topic])
        kn.set_item_topics(second, [topic])
        brain.save_links(second, [link(first, "contradicts", 0.9, "新内容反驳了旧内容。")])
    h = auth(owner)
    data = client.get(f"/api/brain/topics/{topic}/trail", headers=h).json()["data"]
    assert data["topic"]["name"] == "智能体" and "page" not in data["topic"] and data["category"]["code"] == "ai"
    assert [i["id"] for i in data["items"]] == [first, second] and data["links"] == 1
    assert data["items"][1]["prev"][0] | {"link_id": 0} == {
        "link_id": 0, "item_id": first, "relation": "contradicts", "strength": 0.9, "rationale_zh": "较晚那条反驳了较早那条。"}
    assert client.get("/api/brain/topics/999999/trail", headers=h).status_code == 404
    assert client.get(f"/api/brain/topics/{topic}/trail", headers=auth("someone-else")).status_code == 403


def test_recent_shows_what_each_new_item_continues(client, auth, owner):
    with user_scope(owner):
        rag, agents = (knowledge.resolve_topics("ai", [{"name": n}])[0] for n in ("检索增强", "智能体"))
        old_a = add("旧收藏甲", day(1))
        old_b = add("旧收藏乙", day(2))
        shared = add("新分享的一条", day(6), via="share")
        synced = add("同步来的一条", day(7), via="sync")
        add("还在排队的新分享", day(8), via="share", stage="queued", read=False)
        backfill = add("补读的旧收藏", day(9))  # read last, but an import: not "new"
        kn.set_item_topics(old_a, [rag])
        kn.set_item_topics(old_b, [agents])
        kn.set_item_topics(shared, [agents, rag])
        brain.save_links(shared, [link(old_a, "extends", 0.8, "新内容在旧内容上更进一步。"),
                                  link(old_b, "supports", 0.5, "互相印证。")])
        brain.save_links(backfill, [link(shared, "updates", 0.7, "新内容更新了旧内容的数字。")])
    h = auth(owner)
    new = client.get("/api/brain/trails/recent", headers=h).json()["data"]
    assert [i["id"] for i in new["items"]] == [synced, shared] and new["next_offset"] is None
    item = new["items"][1]
    assert [(p["item"]["id"], p["relation"], p["rationale_zh"]) for p in item["prev"]] == [
        (old_a, "extends", "较晚那条在较早那条上更进一步。"), (old_b, "supports", "互相印证。")]
    # the old favourite read afterwards was published later: it continues this item
    assert [(n["item"]["id"], n["rationale_zh"]) for n in item["next"]] == [(backfill, "较晚那条更新了较早那条的数字。")]
    assert (item["prev_count"], item["next_count"]) == (2, 1) and item["summary_zh"] == "新分享的一条的摘要"
    assert item["trail_topic"]["id"] in (rag, agents) and len(item["topics"]) == 2
    assert new["items"][0]["prev"] == [] and new["items"][0]["trail_topic"] is None
    everything = client.get("/api/brain/trails/recent", params={"scope": "all", "limit": 2}, headers=h).json()["data"]
    assert [i["id"] for i in everything["items"]] == [backfill, synced] and everything["next_offset"] == 2
    rest = client.get("/api/brain/trails/recent", params={"scope": "all", "limit": 2, "offset": 2}, headers=h).json()["data"]
    assert [i["id"] for i in rest["items"]] == [shared, old_b]
    assert client.get("/api/brain/trails/recent", params={"scope": "x"}, headers=h).status_code == 400
    assert client.get("/api/brain/trails/recent", params={"limit": -5, "offset": -1}, headers=h).status_code == 200
    assert client.get("/api/brain/trails/recent", headers=auth("someone-else")).status_code == 403


def test_the_trail_topic_is_where_most_linked_items_sit(owner):
    with user_scope(owner):
        small, big = (knowledge.resolve_topics("ai", [{"name": n}])[0] for n in ("小主题", "大主题"))
        a, b, c = add("甲", day(1)), add("乙", day(2)), add("丙", day(3))
        new = add("新的", day(5), via="share")
        kn.set_item_topics(a, [small])
        kn.set_item_topics(b, [big])
        kn.set_item_topics(c, [big])
        kn.set_item_topics(new, [small, big])
        brain.save_links(new, [link(a), link(b), link(c)])
        items, more = trails.recent(5, new_only=True)
    assert not more and items[0]["trail_topic"] == {"id": big, "name": "大主题"}


def test_item_detail_says_which_linked_items_came_before(client, auth, owner):
    with user_scope(owner):
        earlier, this, later = add("更早的", day(1)), add("这一条", day(5)), add("更晚的", day(9))
        brain.save_links(this, [link(earlier, "extends", 0.8, "新内容延伸了旧内容。"),
                                link(later, "updates", 0.6, "旧内容的数字比新内容新。")])
    links = client.get(f"/api/brain/items/{this}", headers=auth(owner)).json()["data"]["links"]
    assert [(l["other"]["id"], l["earlier"], l["rationale_zh"]) for l in links] == [
        (earlier, True, "较晚那条延伸了较早那条。"), (later, False, "较晚那条的数字比较早那条新。")]


# ---------------------------------------------------------------- items that were not deep-read

def toward(first, second=0.0):
    """A unit vector whose cosine with the first axis is ``first`` and with the second ``second``:
    its distance to an item lying on an axis is one minus that."""
    return [first, second, math.sqrt(max(0.0, 1.0 - first * first - second * second))]


def beside(parts, cosine):
    """A unit vector at ``cosine`` to ``parts``, leaning away along an axis of its own."""
    return [p * cosine for p in parts] + [math.sqrt(1.0 - cosine * cosine)]


def read(title, published, parts):
    item = add(title, published)
    brain.set_item_vector(item, vector_blob(list(parts) + [0.0] * (1024 - len(parts))))
    return item


def skimmed(title, published, parts=None):
    """An old favourite that was only skimmed: a vector of its title, no insight, topic or link."""
    row, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex, canonical_url=f"https://e.com/{uuid.uuid4().hex}",
                               via="import", depth="coarse")
    brain.update_item(row["id"], title=title, stage="coarse", published_at=published)
    if parts is not None:
        brain.set_item_vector(row["id"], vector_blob(list(parts) + [0.0] * (1024 - len(parts))))
    return row["id"]


@pytest.fixture(params=["sqlite-vec", "python"])
def library(request, owner, monkeypatch):
    """A topic with two deep-read items on different axes, another topic, and skimmed items around
    them; once with sqlite-vec and once with the pure-Python distances."""
    with user_scope(owner):
        topic, other = (knowledge.resolve_topics("ai", [{"name": n}])[0] for n in ("算力", "别的"))
        ids = {"a": read("精读甲", day(2), toward(1.0)), "b": read("精读乙", day(6), toward(0.0, 1.0)),
               "elsewhere": read("别的主题的精读", day(3), beside(toward(0.67, 0.62), 0.76)),  # 0.24 from 和甲乙都相近
               "very_near": skimmed("和甲几乎一样", day(4), toward(0.75)),        # 0.25 from 甲
               "two_near": skimmed("和甲乙都相近", day(8), toward(0.67, 0.62)),   # 0.33 from 甲, 0.38 from 乙
               "one_near": skimmed("只和甲相近", day(5), toward(0.67)),           # 0.33 from 甲 alone
               "far": skimmed("离得远", day(7), toward(0.55)),                    # 0.45
               "no_vector": skimmed("还没有向量", day(1))}
        kn.set_item_topics(ids["a"], [topic])
        kn.set_item_topics(ids["b"], [topic])
        kn.set_item_topics(ids["elsewhere"], [other])
    if request.param == "python":  # after the topics exist: naming them goes through the vector index too
        monkeypatch.setattr(brain_search, "_has_sqlite_vec", lambda session: False)
    return {**ids, "topic": topic, "other": other, "owner": owner}


def test_skimmed_items_hang_on_a_trail_by_closeness(library):
    with user_scope(library["owner"]):
        trail = trails.topic_trail(library["topic"])
        loose, total = trails.loose_items(trail)
        closest, counted = trails.loose_items(trail, 1)
    assert [i["id"] for i in trail] == [library["a"], library["b"]]  # the trail proper is unchanged
    # very close to one item, or close to two; one item at a middling distance is not enough
    assert [i["id"] for i in loose] == [library["very_near"], library["two_near"]] and total == 2
    assert all(i["loose"] and i["prev"] == [] and i["stage"] == "coarse" for i in loose)
    near = loose[1]["near"]
    assert [n["item_id"] for n in near] == [library["a"], library["b"]]
    assert [n["distance"] for n in near] == pytest.approx([0.33, 0.38], abs=0.005)
    assert [i["id"] for i in closest] == [library["very_near"]] and counted == 2


@pytest.mark.parametrize("distances, hangs", [
    ([0.29], True), ([0.31], False), ([0.34, 0.39], True), ([0.34, 0.41], False), ([0.36, 0.36], False),
    ([0.45, 0.29, 0.9], True), ([], False),
])
def test_the_rule_for_hanging_on(distances, hangs):
    assert trails.hangs_on(distances) is hangs


def test_trail_endpoint_merges_skimmed_items_in_time_order(client, auth, library):
    h = auth(library["owner"])
    data = client.get(f"/api/brain/topics/{library['topic']}/trail", headers=h).json()["data"]
    assert [(i["id"], bool(i.get("loose"))) for i in data["items"]] == [
        (library["a"], False), (library["very_near"], True), (library["b"], False), (library["two_near"], True)]
    assert (data["loose"], data["loose_total"], data["links"]) == (2, 2, 0)
    none = client.get(f"/api/brain/topics/{library['topic']}/trail", params={"loose_limit": 0}, headers=h).json()["data"]
    assert [i["id"] for i in none["items"]] == [library["a"], library["b"]] and (none["loose"], none["loose_total"]) == (0, 2)
    assert client.get(f"/api/brain/topics/{library['topic']}/trail", params={"loose_limit": -3}, headers=h).status_code == 200


def test_item_detail_of_a_skimmed_item_names_what_it_is_close_to(client, auth, library):
    h = auth(library["owner"])
    detail = lambda key: client.get(f"/api/brain/items/{library[key]}", headers=h).json()["data"]  # noqa: E731
    two = detail("two_near")
    # nearest first: the other topic's item (0.24), then 甲 (0.33); 乙 at 0.38 only counts towards the trail
    assert [(s["other"]["id"], s["earlier"]) for s in two["similar"]] == [(library["elsewhere"], True), (library["a"], True)]
    assert [s["distance"] for s in two["similar"]] == pytest.approx([0.24, 0.33], abs=0.005)
    assert [t["id"] for t in two["trails"]] == [library["other"], library["topic"]] and two["links"] == []
    one = detail("one_near")  # close to 甲, but hangs on no trail
    assert [s["other"]["id"] for s in one["similar"]] == [library["a"]] and one["trails"] == []
    assert (detail("far")["similar"], detail("far")["trails"]) == ([], [])
    assert (detail("no_vector")["similar"], detail("no_vector")["trails"]) == ([], [])
    assert (detail("a")["similar"], detail("a")["trails"]) == ([], [])  # deep-read items have judged links instead
