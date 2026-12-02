"""The new front end (web/, built into static/app) and the read-only endpoints it added:
list filters and search. The pages themselves are checked in a browser; here, the serving
rules, the safety rule for its source, and the data it asks for."""
import re
import uuid
from pathlib import Path

import pytest

from app import db
from app.brain import knowledge
from app.data_access import brain, brain_knowledge as kn, user_scope

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def owner(monkeypatch):
    db.init_db()
    uid = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", uid)
    monkeypatch.setattr(knowledge, "embed", lambda text: None)
    with user_scope(uid):
        brain.ensure_categories()
    return uid


def add(platform, depth="deep", stage="done", title="t"):
    row, _ = brain.upsert_item(platform=platform, external_id=uuid.uuid4().hex, canonical_url=f"https://e.com/{uuid.uuid4().hex}")
    brain.update_item(row["id"], title=title, depth=depth, stage=stage)
    return row["id"]


def test_items_can_be_filtered_by_platform_depth_and_topic(client, auth, owner):
    with user_scope(owner):
        a = add("bilibili")
        b = add("douyin", depth="coarse", stage="coarse")
        c = add("bilibili", depth="coarse", stage="coarse")
        rag = knowledge.resolve_topics("ai", [{"name": "检索增强生成"}])[0]
        kn.set_item_topics(a, [rag])
    h = auth(owner)
    ids = lambda **q: [i["id"] for i in client.get("/api/brain/items", params=q, headers=h).json()["data"]["items"]]  # noqa: E731
    assert ids(platform="bilibili") == [c, a]
    assert ids(depth="coarse") == [c, b]
    assert ids(platform="bilibili", depth="deep") == [a]
    assert ids(topic_id=rag) == [a]
    assert ids(stage="coarse", platform="douyin") == [b]


def test_processing_filter_covers_every_stage_on_the_way_to_done(client, auth, owner):
    with user_scope(owner):
        queued = add("bilibili", stage="queued")
        reading = add("youtube", depth="coarse", stage="understanding")  # an old favourite being deep-read
        fetching = add("douyin", stage="fetching")
        add("bilibili")  # done
        add("bilibili", depth="coarse", stage="coarse")
        add("bilibili", stage="failed")
    listing = client.get("/api/brain/items", params={"stage": "processing"}, headers=auth(owner)).json()["data"]["items"]
    assert [i["id"] for i in listing] == [fetching, reading, queued]


def test_search_snippet_does_not_repeat_the_title_and_author(client, auth, owner, monkeypatch):
    from app.brain import retrieval

    with user_scope(owner):
        a = add("x", depth="coarse", stage="coarse", title="多 agent 系统设计指南")
        brain.update_item(a, author="yibie")
        items = brain.get_items([a])
    monkeypatch.setattr(retrieval, "search", lambda *a_, **k: retrieval.Retrieved(items=items, passages=[
        retrieval.Passage(item_id=a, kind="meta", text="多 agent 系统设计指南 yibie 读容易并行，写容易冲突")]))
    data = client.get("/api/brain/search", params={"q": "agent"}, headers=auth(owner)).json()["data"]
    assert data["items"][0]["match"]["text"] == "读容易并行，写容易冲突"


def test_search_returns_the_matching_items_with_their_passage(client, auth, owner, monkeypatch):
    from app.brain import retrieval

    with user_scope(owner):
        a = add("youtube", title="本地跑大模型")
        b = add("bilibili", title="Ollama 入门")
        items = brain.get_items([a, b])

    def fake_search(query, *, max_items=6, chunks_per_item=2, item_id=None, survey=True):
        assert max_items == 20 and chunks_per_item == 1
        assert survey is False  # the page asked for 20: a "what do I know" query must not cut it to 10
        return retrieval.Retrieved(items=items, passages=[
            retrieval.Passage(item_id=b, kind="chunk", text="用 Ollama 在本机运行模型", t_start=65.0),
            retrieval.Passage(item_id=a, kind="summary", text="摘要：本地部署"),
            retrieval.Passage(item_id=b, kind="chunk", text="第二段，不重复列出")])
    monkeypatch.setattr(retrieval, "search", fake_search)
    data = client.get("/api/brain/search", params={"q": "  本地模型 ", "limit": 20}, headers=auth(owner)).json()["data"]
    assert data["query"] == "本地模型" and [i["id"] for i in data["items"]] == [b, a]  # best first, each once
    assert data["items"][0]["match"]["text"] == "用 Ollama 在本机运行模型" and data["items"][0]["match"]["t_start"] == 65.0
    assert client.get("/api/brain/search", params={"q": " "}, headers=auth(owner)).json()["data"]["items"] == []
    assert client.get("/api/brain/search", params={"q": "x"}, headers=auth("someone-else")).status_code == 403


def test_the_app_is_served_and_its_hashed_files_are_cached_for_good(client):
    page = client.get("/app/library")
    assert page.status_code == 200 and '<div id="root">' in page.text and page.headers["cache-control"] == "no-cache"
    assert client.get("/app").status_code == 200
    # /brain stays the entry for the home-screen icon, notifications and pairing links: same page
    assert client.get("/brain").text == page.text
    asset = re.search(r'src="(/static/app/assets/[^"]+\.js)"', page.text).group(1)
    r = client.get(asset)
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]


def test_the_app_source_never_parses_html():
    """Saved content and AI answers are untrusted: React renders them as text, Markdown without raw HTML."""
    offenders = []
    for path in (ROOT / "web" / "src").rglob("*.ts*"):
        text = path.read_text(encoding="utf-8")
        for bad in ("dangerouslySetInnerHTML", "innerHTML", "outerHTML", "insertAdjacentHTML", "rehype-raw", "eval("):
            if bad in text:
                offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert not offenders, offenders


def test_old_brain_addresses_still_lead_somewhere():
    """Notifications and pairing links say /brain#/…; the page maps each to its new address."""
    main = (ROOT / "web" / "src" / "main.tsx").read_text(encoding="utf-8")
    sent = set()
    for path in (ROOT / "app" / "brain").rglob("*.py"):
        sent |= set(re.findall(r'/brain#/(\w+)', path.read_text(encoding="utf-8")))
    assert sent >= {"sources", "settings", "digest", "actions"}, sent
    for page in sent:
        assert re.search(rf"\b{page}: ", main), page
    assert "#pair=" in main


def test_the_committed_build_matches_the_source_layout():
    """static/app is what the service serves; it must exist and point at its own hashed files."""
    index = (ROOT / "static" / "app" / "index.html").read_text(encoding="utf-8")
    for ref in re.findall(r'(?:src|href)="/static/app/(assets/[^"]+)"', index):
        assert (ROOT / "static" / "app" / ref).exists(), ref


def test_list_and_number_edges_answer_cleanly(client, auth, owner):
    h = auth(owner)
    assert client.get("/api/brain/items", params={"limit": 0}, headers=h).status_code == 200
    with user_scope(owner):
        for _ in range(3):
            add("bilibili", title="分页")
    page = client.get("/api/brain/items", params={"limit": 500}, headers=h).json()["data"]
    assert page["next_before_id"] is None and len(page["items"]) <= 200
    huge = 10 ** 20
    assert client.get(f"/api/brain/items/{huge}", headers=h).status_code == 400
    assert client.get("/api/brain/items", params={"before_id": huge}, headers=h).status_code == 400
    r = client.patch("/api/brain/settings/push", content='{"daily": {"hour": 1e999}}',
                     headers={**h, "Content-Type": "application/json"})
    assert r.status_code == 400
