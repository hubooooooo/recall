"""The local cover copies (docs/第二大脑-前端改版需求.md §四)."""
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import db
from app.brain import covers, knowledge
from app.data_access import brain, user_scope

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
REAL_CLIENT = httpx.Client


@pytest.fixture
def owner(monkeypatch, tmp_path):
    db.init_db()
    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(knowledge, "embed", lambda text: None)
    uid = "u-" + uuid.uuid4().hex
    with user_scope(uid):
        brain.ensure_categories()
        yield uid


def item(platform="bilibili", days=1, cover=True, **fields):
    row, _ = brain.upsert_item(platform=platform, external_id=uuid.uuid4().hex,
                               canonical_url=f"https://example.com/{uuid.uuid4().hex}",
                               collected_at=NOW - timedelta(days=days), **fields)
    brain.update_item(row["id"], title=f"{platform} 第 {row['id']} 条", stage="done", depth="deep",
                      cover_url="https://i0.hdslb.com/bfs/a.jpg" if cover else "")
    return row["id"]


def test_cover_hosts_are_allow_listed():
    assert covers.allowed("https://i0.hdslb.com/bfs/a.jpg") and covers.allowed("https://i.ytimg.com/vi/x/hq.jpg")
    for bad in ("https://127.0.0.1/a.jpg", "https://evil.com/a.jpg", "https://i0.hdslb.com.evil.com/a.jpg",
                "http://i0.hdslb.com/a.jpg", "https://user:pw@i0.hdslb.com/a.jpg", "file:///etc/passwd"):
        assert not covers.allowed(bad), bad
    assert covers.normalize("//i0.hdslb.com/a.jpg") == "https://i0.hdslb.com/a.jpg"
    assert covers.normalize("http://i0.hdslb.com/a.jpg") == "https://i0.hdslb.com/a.jpg"


def mock_client(monkeypatch, handler):
    seen = []

    def wrapped(request):
        seen.append(str(request.url))
        assert "cookie" not in {k.lower() for k in request.headers} and request.headers["user-agent"].startswith("Recall/")
        return handler(request)
    monkeypatch.setattr(covers.httpx, "Client", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(wrapped), **kw))
    return seen


def test_cover_is_downloaded_once_and_kept_privately(owner, monkeypatch):
    seen = mock_client(monkeypatch, lambda r: httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"jpeg"))
    entry = {"id": 7, "cover_url": "http://i0.hdslb.com/bfs/a.jpg"}
    path = covers.fetch(entry)
    assert path.read_bytes() == b"jpeg" and path.suffix == ".jpg"
    if sys.platform != "win32":
        assert oct(os.stat(path).st_mode)[-3:] == "600"
    assert covers.fetch(entry) == path and seen == ["https://i0.hdslb.com/bfs/a.jpg"]  # https, and only once
    assert covers.remove(7) == 1 and not path.exists()


def test_cover_redirects_and_contents_are_checked(owner, monkeypatch):
    mock_client(monkeypatch, lambda r: httpx.Response(302, headers={"location": "https://169.254.169.254/latest"}))
    with pytest.raises(covers.CoverError):
        covers.fetch({"id": 1, "cover_url": "https://i0.hdslb.com/a.jpg"})
    mock_client(monkeypatch, lambda r: httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>"))
    with pytest.raises(covers.CoverError):
        covers.fetch({"id": 2, "cover_url": "https://i0.hdslb.com/b.jpg"})
    mock_client(monkeypatch, lambda r: httpx.Response(200, headers={"content-type": "image/png"},
                                                      content=b"x" * (covers.MAX_BYTES + 1)))
    with pytest.raises(covers.CoverError):
        covers.fetch({"id": 3, "cover_url": "https://i0.hdslb.com/c.png"})
    with pytest.raises(covers.CoverError):
        covers.fetch({"id": 4, "cover_url": ""})
    assert list(covers.cover_dir().glob("*")) == []  # nothing half-written is left behind


def test_cover_endpoint(client, auth, monkeypatch, tmp_path):
    db.init_db()
    uid = "owner-" + uuid.uuid4().hex
    monkeypatch.setenv("RECALL_OWNER_USER_ID", uid)
    monkeypatch.setenv("RECALL_DATA_ROOT", str(tmp_path))
    with user_scope(uid):
        brain.ensure_categories()
        a, b = item(), item(cover=False)
    h = auth(uid)
    assert client.get(f"/api/brain/items/{b}/cover", headers=h).status_code == 404  # no cover
    mock_client(monkeypatch, lambda r: httpx.Response(200, headers={"content-type": "image/webp"}, content=b"webp"))
    got = client.get(f"/api/brain/items/{a}/cover", headers=h)
    assert got.status_code == 200 and got.content == b"webp" and got.headers["content-type"] == "image/webp"
    assert "private" in got.headers["cache-control"]
    assert client.get(f"/api/brain/items/{a}/cover", headers=auth("someone-else")).status_code == 403


def test_a_dead_youtube_cover_falls_back_to_the_standard_one(owner, monkeypatch):
    seen = mock_client(monkeypatch, lambda r: httpx.Response(404) if "maxres" in str(r.url)
                       else httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"hq"))
    entry = {"id": 9, "platform": "youtube", "external_id": "abc123",
             "cover_url": "https://i.ytimg.com/vi_lc/abc123/maxresdefault_zh.jpg"}
    path = covers.fetch(entry)
    assert path.read_bytes() == b"hq" and seen[-1] == "https://i.ytimg.com/vi/abc123/hqdefault.jpg"
    assert covers.fetch(entry) == path and len(seen) == 2  # found again under the stored link's name
