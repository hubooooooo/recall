"""/api/brain: owner-only access, pairing, Shortcut inbox with device tokens."""
import uuid

import pytest

from app import db
from app.data_access import brain, user_scope


@pytest.fixture
def owner(monkeypatch, auth):
    db.init_db()
    uid = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", uid)
    return uid


def test_non_owner_sessions_are_refused(client, auth, owner):
    assert client.get("/api/brain/items", headers=auth("someone-else")).status_code == 403
    ok = client.get("/api/brain/items", headers=auth(owner))
    assert ok.status_code == 200 and ok.headers["cache-control"] == "no-store"


def test_unconfigured_owner_fails_closed(client, auth, monkeypatch):
    monkeypatch.delenv("RECALL_OWNER_USER_ID", raising=False)
    r = client.get("/api/brain/items", headers=auth("anyone"))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "owner_not_configured"


def test_pairing_code_turns_a_browser_into_the_owner(owner):
    from app.brain import owner as owner_mod
    from starlette.testclient import TestClient
    from app.main import app

    # The suite patches TestClient to sign a session per request; pairing needs a plain browser.
    RawTestClient = TestClient.__mro__[1] if TestClient.__name__ == "SessionTestClient" else TestClient

    with RawTestClient(app) as browser:
        assert browser.post("/api/brain/pair", json={"code": "v1.bogus.0.deadbeefdead"}).status_code == 401
        r = browser.post("/api/brain/pair", json={"code": owner_mod.pairing_code()})
        assert r.status_code == 200 and "ja_session" in r.cookies
        assert browser.get("/api/brain/me").status_code == 200  # the cookie is the owner session


def test_a_pairing_code_pairs_once_and_is_no_session_token(owner):
    """A leaked pairing link (screenshot, terminal output) must not become lasting owner access."""
    from app.brain import owner as owner_mod
    from starlette.testclient import TestClient
    from app.main import app

    RawTestClient = TestClient.__mro__[1] if TestClient.__name__ == "SessionTestClient" else TestClient
    code = owner_mod.pairing_code()
    with RawTestClient(app) as thief:  # used as a Bearer token it is not the owner's session
        assert thief.get("/api/brain/me", headers={"Authorization": f"Bearer {code}"}).status_code != 200
        r = thief.post("/api/session", headers={"Authorization": f"Bearer {code}"})
        assert thief.get("/api/brain/me").status_code != 200
    with RawTestClient(app) as phone:
        assert phone.post("/api/brain/pair", json={"code": code}).status_code == 200
    with RawTestClient(app) as again:
        assert again.post("/api/brain/pair", json={"code": code}).status_code == 401  # used up


def test_pairing_code_for_another_user_is_rejected(client, auth, owner):
    from app.auth import mint_user_token
    assert client.post("/api/brain/pair", json={"code": mint_user_token("intruder", 600)},
                       headers={"Authorization": "x"}).status_code == 401


def test_shortcut_inbox_with_device_token(client, auth, owner, monkeypatch):
    created = client.post("/api/brain/devices", json={"device_name": "我的 iPhone"}, headers=auth(owner)).json()
    token = created["data"]["token"]
    assert token.startswith("rcl_")
    assert "token" not in client.get("/api/brain/devices", headers=auth(owner)).json()["data"][0]

    share = "【Intro to LLMs】 https://youtu.be/zjkBMFhNj_g?si=abc"
    r = client.post("/api/brain/inbox", json={"text": share}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["data"]["created"] is True and r.json()["message"] == "已收到，正在处理"
    again = client.post("/api/brain/inbox", json={"text": share}, headers={"Authorization": f"Bearer {token}"})
    assert again.json()["data"]["created"] is False and "收藏过" in again.json()["data"]["message"]

    with user_scope(owner):
        items = brain.list_items()
        assert [(i["platform"], i["external_id"], i["stage"]) for i in items] == [("youtube", "zjkBMFhNj_g", "queued")]
        assert brain.job_counts() == {"fetch": {"queued": 1}}

    bad = client.post("/api/brain/inbox", json={"text": share}, headers={"Authorization": "Bearer rcl_wrong"})
    assert bad.status_code == 401 and bad.json()["message"] == "设备令牌无效或已撤销"
    session_token = client.post("/api/brain/inbox", json={"text": share}, headers=auth(owner))
    assert session_token.status_code == 401  # a session token is not a device token
    no_link = client.post("/api/brain/inbox", json={"text": "没有链接"}, headers={"Authorization": f"Bearer {token}"})
    assert no_link.status_code == 422 and "链接" in no_link.json()["message"]

    device_id = created["data"]["id"]
    assert client.delete(f"/api/brain/devices/{device_id}", headers=auth(owner)).status_code == 200
    assert client.post("/api/brain/inbox", json={"text": share},
                       headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_items_list_detail_and_confirmed_delete(client, auth, owner):
    h = auth(owner)
    r = client.post("/api/brain/items", json={"text": "https://www.xiaoyuzhoufm.com/episode/669628d78fcadceb90ad6796"},
                    headers=h)
    item_id = r.json()["data"]["item"]["id"]
    listing = client.get("/api/brain/items", headers=h).json()["data"]["items"]
    assert listing[0]["id"] == item_id and listing[0]["platform"] == "xiaoyuzhou"
    detail = client.get(f"/api/brain/items/{item_id}", headers=h).json()["data"]
    assert detail["item"]["id"] == item_id and detail["jobs"][0]["kind"] == "fetch"
    assert client.get(f"/api/brain/items/{item_id}", headers=auth("someone-else")).status_code == 403
    assert client.delete(f"/api/brain/items/{item_id}", headers=h).status_code == 400
    assert client.delete(f"/api/brain/items/{item_id}?confirm=true", headers=h).status_code == 200
    assert client.get(f"/api/brain/items/{item_id}", headers=h).status_code == 404


def test_brain_pages_and_service_worker(client):
    page = client.get("/brain")
    assert page.status_code == 200 and "Recall" in page.text and "__APP_VERSION__" not in page.text
    sw = client.get("/brain-sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/"
    assert client.get("/static/brain/manifest.webmanifest").json()["start_url"] == "/brain"
    assert client.get("/static/brain/icon-180.png").content[:8] == b"\x89PNG\r\n\x1a\n"


def test_dashboard_helpers_and_pair_link(client, auth, owner, monkeypatch):
    monkeypatch.setenv("RECALL_PUBLIC_URL", "https://mac.example.ts.net")
    h = auth(owner)
    url = client.post("/api/brain/pair-link", headers=h).json()["data"]["url"]
    assert url.startswith("https://mac.example.ts.net/brain#pair=p1.")
    assert client.get("/api/brain/topics", headers=h).status_code == 200
    assert client.post("/api/brain/pair-link", headers=auth("intruder")).status_code == 403


def test_map_graph_returns_topics_and_their_connections(client, auth, owner, monkeypatch):
    from app.brain import knowledge
    from app.data_access import brain_knowledge as kn

    monkeypatch.setattr(knowledge, "embed", lambda text: None)
    with user_scope(owner):
        brain.ensure_categories()
        rag = knowledge.resolve_topics("ai", [{"name": "检索增强生成"}])[0]
        habit = knowledge.resolve_topics("life", [{"name": "习惯"}])[0]
        a, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
        b, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
        kn.set_item_topics(a["id"], [rag])
        kn.set_item_topics(b["id"], [habit])
        brain.save_links(a["id"], [{"dst_item_id": b["id"], "relation": "supports", "strength": 0.8}])
    data = client.get("/api/brain/map/graph", headers=auth(owner)).json()["data"]
    assert [c["code"] for c in data["categories"]] == ["ai", "life", "growth", "edu"]
    assert [t["name"] for t in data["categories"][0]["topics"]] == ["检索增强生成"]
    assert data["links"] == [{"a": min(rag, habit), "b": max(rag, habit), "weight": 1}]
    assert client.get("/api/brain/map/graph", headers=auth("someone-else")).status_code == 403


def test_shortcut_inbox_accepts_the_owners_tailscale_login(client, owner, monkeypatch):
    from app.brain import api

    share = {"text": "https://www.xiaoyuzhoufm.com/episode/669628d78fcadceb90ad6796"}
    me = {"Tailscale-User-Login": "Me@Example.com"}
    # Not configured: the Tailscale header alone is not enough.
    assert client.post("/api/brain/inbox", json=share, headers=me).status_code == 401
    monkeypatch.setenv("RECALL_TAILSCALE_LOGIN", "me@example.com")
    # The test client is not a tailnet/loopback peer, so the header is still ignored.
    assert client.post("/api/brain/inbox", json=share, headers=me).status_code == 401

    class Peer:
        host = "100.64.249.68"

    class Req:
        def __init__(self, login):
            self.headers = {"tailscale-user-login": login}
            self.client = Peer()

    assert api._tailnet_owner(Req("me@example.com")) == owner
    assert api._tailnet_owner(Req("ME@example.com")) == owner
    assert api._tailnet_owner(Req("someone@else.com")) is None
    assert api._tailnet_owner(Req("")) is None
    Peer.host = "203.0.113.9"  # not from the tailnet
    assert api._tailnet_owner(Req("me@example.com")) is None
    Peer.host = "127.0.0.1"  # a local process (or a re-pointed page) is not a tailnet peer
    assert api._tailnet_owner(Req("me@example.com")) is None


def test_only_localhost_and_the_tailnet_name_are_served(monkeypatch):
    """DNS rebinding: a page whose own domain now points at 127.0.0.1 sends its own Host."""
    from app.main import host_allowed

    monkeypatch.setenv("RECALL_PUBLIC_URL", "https://mac.tailnet.ts.net")
    for good in ("127.0.0.1:8787", "localhost:8787", "[::1]:8787", "mac.tailnet.ts.net", "MAC.tailnet.ts.net."):
        assert host_allowed(good), good
    for bad in ("evil.example:8787", "other.tailnet.ts.net", "", "127.0.0.1.evil.example"):
        assert not host_allowed(bad), bad
    monkeypatch.delenv("RECALL_PUBLIC_URL")  # not configured yet: any tailnet name still works
    assert host_allowed("mac.tailnet.ts.net") and not host_allowed("evil.example")


def test_relay_domain_and_extra_hosts_are_served(monkeypatch):
    """Tencent Cloud relay: the public domain passes, anything else still does not."""
    from app.main import host_allowed

    monkeypatch.setenv("RECALL_PUBLIC_URL", "https://recall.example.com")
    assert host_allowed("recall.example.com") and host_allowed("RECALL.EXAMPLE.COM:443")
    for bad in ("evil.example:8787", "other.example.com", "recall.example.com.evil.example",
                "mac.tailnet.ts.net"):  # a tailnet name is not the configured front
        assert not host_allowed(bad), bad
    monkeypatch.setenv("RECALL_EXTRA_HOSTS", "lan.example, other.example")
    assert host_allowed("lan.example") and host_allowed("other.example") and not host_allowed("evil.example")
    monkeypatch.delenv("RECALL_PUBLIC_URL")  # nothing configured: no arbitrary domain opens up
    monkeypatch.delenv("RECALL_EXTRA_HOSTS")
    assert not host_allowed("evil.example") and not host_allowed("lan.example")


def test_a_foreign_host_is_refused(owner):
    from starlette.testclient import TestClient
    from app.main import app

    RawTestClient = TestClient.__mro__[1] if TestClient.__name__ == "SessionTestClient" else TestClient
    with RawTestClient(app, base_url="http://evil.example:8787") as page:
        assert page.get("/api/health").status_code == 400
    with RawTestClient(app, base_url="http://127.0.0.1:8787") as local:
        assert local.get("/api/health").status_code == 200


def test_shortcut_download_is_owner_only(client, auth, owner, monkeypatch, tmp_path):
    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    assert client.get("/api/brain/shortcut", headers=auth(owner)).status_code == 404
    (tmp_path / "存到 Recall.shortcut").write_bytes(b"signed")
    r = client.get("/api/brain/shortcut", headers=auth(owner))
    assert r.status_code == 200 and r.content == b"signed" and "attachment" in r.headers["content-disposition"]
    assert client.get("/api/brain/shortcut", headers=auth("someone-else")).status_code == 403


def test_map_topic_page_and_outdated_endpoints(client, auth, owner, monkeypatch):
    from app.data_access import brain_knowledge as kn

    h = auth(owner)
    with user_scope(owner):
        brain.ensure_categories()
        ids = []
        for title in ("Agent 入门", "Agent 框架"):
            item, _ = brain.upsert_item(platform="web", external_id=uuid.uuid4().hex)
            brain.update_item(item["id"], title=title, stage="done")
            brain.save_insight(item["id"], {"summary_zh": title}, model="m", prompt_version="v")
            ids.append(item["id"])
        topic = kn.create_topic("智能体", "ai")
        other = kn.create_topic("工具", "ai")
        for i in ids:
            kn.set_item_topics(i, [topic["id"]])
        kn.set_item_topics(ids[0], [topic["id"], other["id"]])
        kn.mark_outdated(ids[0], "有新版本", superseded_by=ids[1])

    tree = client.get("/api/brain/map", headers=h).json()["data"]
    assert [c["code"] for c in tree["categories"]] == ["ai", "life", "growth", "edu"]
    assert tree["categories"][0]["topics"][0]["name"] == "智能体" and tree["hot"][0]["new_7d"] == 2

    first = client.get(f"/api/brain/topics/{topic['id']}", headers=h).json()["data"]
    assert first["page"] is None and first["generating"] is True  # the first visit queues the page
    assert [i["id"] for i in first["items"]] == sorted(ids, reverse=True) and first["items"][0]["summary_zh"]
    assert first["related"][0]["name"] == "工具" and first["category"]["code"] == "ai"
    with user_scope(owner):
        assert brain.job_counts()["topic_page"] == {"queued": 1}
    client.get(f"/api/brain/topics/{topic['id']}", headers=h)
    with user_scope(owner):
        assert brain.job_counts()["topic_page"] == {"queued": 1}  # no duplicate job
    assert client.post(f"/api/brain/topics/{topic['id']}/refresh", headers=h).status_code == 200
    assert client.get("/api/brain/topics/99999", headers=h).status_code == 404

    detail = client.get(f"/api/brain/items/{ids[0]}", headers=h).json()["data"]
    assert detail["item"]["outdated_status"] == "suspect" and detail["superseded_by"]["title"] == "Agent 框架"
    assert detail["concepts"] == []
    assert client.post(f"/api/brain/items/{ids[0]}/still-valid", headers=h).json()["data"]["item"]["outdated_status"] == ""

    assert client.patch("/api/brain/categories/life", json={"name": "人生与思考"}, headers=h).status_code == 200
    assert client.patch("/api/brain/categories/nope", json={"name": "x"}, headers=h).status_code == 404
    assert client.get("/api/brain/map", headers=auth("someone-else")).status_code == 403


def test_sources_and_push_endpoints(client, auth, owner, monkeypatch, tmp_path):
    from app.brain import push, sync
    from app.data_access import brain_sync

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(push, "send", lambda payload: (1, []))
    h = auth(owner)
    with user_scope(owner):
        sync.ensure_sources()
        bili = next(s for s in brain_sync.list_sources() if s["platform"] == "bilibili")
        brain_sync.update_source(bili["id"], config={"folders": {"11": {"title": "默认收藏夹", "enabled": True}}})
    listed = client.get("/api/brain/sources", headers=h).json()["data"]["sources"]
    assert {s["platform"] for s in listed} == {"bilibili", "youtube", "x", "douyin"}
    view = next(s for s in listed if s["platform"] == "bilibili")
    assert view["name"] == "B 站收藏夹" and view["login_command"].endswith("recall_login.py bilibili")
    assert "cursor" not in view
    patched = client.patch(f"/api/brain/sources/{bili['id']}", json={"folders": {"11": False, "99": True}},
                           headers=h).json()["data"]
    assert patched["config"]["folders"] == {"11": {"title": "默认收藏夹", "enabled": False}}
    assert client.patch(f"/api/brain/sources/{bili['id']}", json={"enabled": False}, headers=h).json()["data"]["enabled"] == 0
    assert client.post(f"/api/brain/sources/{bili['id']}/sync", headers=h).status_code == 200
    assert client.post("/api/brain/sources/9999/sync", headers=h).status_code == 404
    with user_scope(owner):  # an X import from before 2026-12-29: called done, but no record of reaching the end
        own = next(s for s in brain_sync.list_sources() if s["platform"] == "x")
        for source in (bili, own):
            brain_sync.update_source(source["id"], import_status="done", import_cursor={"tabs_done": ["", "/reposts"]})
    again = [client.post(f"/api/brain/sources/{s['id']}/import", json={"action": "start"}, headers=h) for s in (bili, own)]
    assert [r.status_code for r in again] == [409, 200] and again[1].json()["data"]["import_status"] == "running"
    assert client.get("/api/brain/sources", headers=auth("someone-else")).status_code == 403


def test_push_endpoints(client, auth, owner, monkeypatch, tmp_path):
    pytest.importorskip("py_vapid")  # Web Push needs requirements-brain.txt (not installed in CI)
    from app.brain import push

    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(push, "send", lambda payload: (1, []))
    h = auth(owner)
    assert len(client.get("/api/brain/push/key", headers=h).json()["data"]["public_key"]) > 80
    sub = {"endpoint": "https://web.push.apple.com/abc123", "keys": {"p256dh": "k", "auth": "a"}, "device_name": "iPhone"}
    assert client.post("/api/brain/push/subscribe", json=sub, headers=h).json()["data"]["devices"][0]["service"] == "web.push.apple.com"
    assert client.post("/api/brain/push/subscribe", json={**sub, "keys": {"auth": "a"}}, headers=h).status_code == 422
    assert client.post("/api/brain/push/test", headers=h).json()["data"]["delivered"] == 1
    assert client.get("/api/brain/notifications", headers=h).json()["data"][0]["kind"] == "test"


def test_signing_out_other_devices(owner, monkeypatch):
    """The lost phone's session stops working (and cannot renew itself); this device stays signed in."""
    import time

    from app import auth
    from app.auth import mint_user_token
    from starlette.testclient import TestClient
    from app.main import app

    RawTestClient = TestClient.__mro__[1] if TestClient.__name__ == "SessionTestClient" else TestClient
    real = time.time()
    monkeypatch.setattr(auth.time, "time", lambda: real - 60)  # both sessions are a minute old
    lost_phone, this_mac = mint_user_token(owner), mint_user_token(owner)
    monkeypatch.setattr(auth.time, "time", lambda: real)
    with RawTestClient(app) as phone, RawTestClient(app) as mac:
        phone.cookies.set("ja_session", lost_phone)
        mac.cookies.set("ja_session", this_mac)
        assert phone.get("/api/brain/me").status_code == 200
        r = mac.post("/api/brain/sessions/sign-out-others")
        assert r.status_code == 200 and "ja_session" in r.cookies
        assert mac.get("/api/brain/me").status_code == 200  # the fresh cookie
        assert phone.get("/api/brain/me").status_code == 401
        phone.post("/api/session")  # trying to renew: it only gets an anonymous session
        assert phone.get("/api/brain/me").status_code == 403


def test_insights_report_the_daily_quota_in_force(client, auth, owner, monkeypatch):
    """The page once named fixed numbers (300 / 300) that did not match the limits applied."""
    for name in ("RECALL_QUOTA_REALTIME", "RECALL_QUOTA_BACKLOG"):
        monkeypatch.delenv(name, raising=False)
    data = client.get("/api/brain/insights", headers=auth(owner)).json()["data"]
    assert data["quota"] == {"realtime": 300, "backlog": 200}
    monkeypatch.setenv("RECALL_QUOTA_BACKLOG", "50")
    assert client.get("/api/brain/insights", headers=auth(owner)).json()["data"]["quota"]["backlog"] == 50
