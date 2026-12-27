"""The closeness settings: defaults for bge-m3, and what changing each one does (docs/llm-gateway.md)."""
import math
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.brain import backlog, config, knowledge, retrieval, trails
from app.data_access import brain, brain_backlog, brain_knowledge as kn, user_scope
from app.gateway.embeddings import vector_blob

NOW = datetime(2026, 12, 1, 4, tzinfo=timezone.utc)
SETTINGS = ("RECALL_LINK_MAX_DISTANCE", "RECALL_TOPIC_MERGE_DISTANCE", "RECALL_CONCEPT_MERGE_DISTANCE",
            "RECALL_TOPIC_MATCH_DISTANCE", "RECALL_DEEP_QUESTION_DISTANCE", "RECALL_TRAIL_NEAR",
            "RECALL_TRAIL_PAIR_NEAR", "RECALL_TRAIL_PAIR_SECOND")


def at(distance):
    """A unit vector at this cosine distance from the first axis."""
    cosine = 1.0 - distance
    return vector_blob([cosine, math.sqrt(1.0 - cosine * cosine)] + [0.0] * 1022)


@pytest.fixture
def vectors(monkeypatch):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    db.init_db()
    known = {}
    monkeypatch.setattr(knowledge, "embed", lambda text: known[text])
    monkeypatch.setattr(retrieval, "_query_vector", lambda query: known[query])
    with user_scope("u-" + uuid.uuid4().hex):
        brain.ensure_categories()
        yield known


def test_defaults_and_unreadable_values(vectors, monkeypatch):
    assert (config.topic_match_distance(), config.deep_question_distance()) == (0.40, 0.45)
    assert config.trail_distances() == (0.30, 0.35, 0.40)
    monkeypatch.setenv("RECALL_TOPIC_MATCH_DISTANCE", "近一点")
    monkeypatch.setenv("RECALL_TRAIL_PAIR_NEAR", "")
    assert config.topic_match_distance() == 0.40 and config.trail_distances() == (0.30, 0.35, 0.40)


def test_a_question_matches_a_topic_within_the_set_distance(vectors, monkeypatch):
    vectors.update({"定价": at(0.0), "怎么给产品定价": at(0.5)})
    topic = knowledge.resolve_topics("growth", [{"name": "定价"}])[0]
    assert retrieval.search("怎么给产品定价").topics == []
    monkeypatch.setenv("RECALL_TOPIC_MATCH_DISTANCE", "0.55")
    assert [t["id"] for t in retrieval.search("怎么给产品定价").topics] == [topic]


def test_a_question_brings_forward_old_favourites_within_the_set_distance(vectors, monkeypatch):
    monkeypatch.setattr(config, "deep_reads_per_day", lambda: 1)
    ids = []
    for days, distance in ((900, 0.6), (400, 0.9)):  # the older one is about the question
        row, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex, canonical_url=f"u/{days}",
                                   depth="coarse", collected_at=NOW - timedelta(days=days))
        brain.update_item(row["id"], stage="coarse")
        brain.set_item_vector(row["id"], at(distance))
        ids.append(row["id"])
    brain_backlog.record_question("问题", at(0.0))
    asked = []
    monkeypatch.setattr(backlog, "promote", lambda item_id, lane: asked.append(item_id) or True)
    backlog.queue_deep_reads(now=NOW)
    monkeypatch.setenv("RECALL_DEEP_QUESTION_DISTANCE", "0.65")
    backlog.queue_deep_reads(now=NOW)
    assert asked == [ids[1], ids[0]]  # newest first, then the one the question is about


def test_trail_distances_can_be_set(vectors, monkeypatch):
    middling, pair = [0.41], [0.46, 0.51]
    assert not trails.hangs_on(middling) and not trails.hangs_on(pair)
    for name, value in (("NEAR", "0.42"), ("PAIR_NEAR", "0.47"), ("PAIR_SECOND", "0.52")):
        monkeypatch.setenv(f"RECALL_TRAIL_{name}", value)
    assert trails.hangs_on(middling) and trails.hangs_on(pair)
    assert not trails.hangs_on([0.43]) and not trails.hangs_on([0.46, 0.53])


def test_items_beyond_the_default_distances_reach_a_trail_once_it_is_widened(vectors, monkeypatch):
    vectors["主题"] = at(0.0)
    topic = knowledge.resolve_topics("ai", [{"name": "主题"}])[0]
    read, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
    brain.update_item(read["id"], stage="done")
    brain.set_item_vector(read["id"], at(0.0))
    kn.set_item_topics(read["id"], [topic])
    skimmed, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex, depth="coarse")
    brain.update_item(skimmed["id"], stage="coarse")
    brain.set_item_vector(skimmed["id"], at(0.41))  # farther than every default: the scan itself must widen

    def seen():
        found = trails.similar_read(brain.get_item(skimmed["id"]))
        return ([i["id"] for i in trails.loose_items(trails.topic_trail(topic))[0]],
                [s["other"]["id"] for s in found["similar"]], [t["id"] for t in found["trails"]])
    assert seen() == ([], [], [])
    for name, value in (("NEAR", "0.42"), ("PAIR_NEAR", "0.47"), ("PAIR_SECOND", "0.52")):
        monkeypatch.setenv(f"RECALL_TRAIL_{name}", value)
    assert seen() == ([skimmed["id"]], [read["id"]], [topic])


def test_concept_distance_zero_leaves_merging_to_names_and_aliases(vectors, monkeypatch):
    vectors.update({"GPT-4": at(0.0), "GPT-4o": at(0.05), "GPT-5": at(0.05)})
    four = knowledge.resolve_concepts([{"name": "GPT-4", "aliases": ["第四代 GPT"]}])
    assert knowledge.resolve_concepts([{"name": "GPT-4o"}]) == four  # by distance, under the default
    monkeypatch.setenv("RECALL_CONCEPT_MERGE_DISTANCE", "0")
    assert knowledge.resolve_concepts([{"name": "GPT-5"}]) != four
    assert knowledge.resolve_concepts([{"name": "第四代GPT"}]) == four
