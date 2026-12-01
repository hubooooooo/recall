"""X's own data export ("Download an archive of your data") → coarse items (design §13.5).

Reads data/tweets.js (and data/account.js for the owner's id) from the downloaded zip or
its unpacked folder. Same rules as the X collector: the owner's own posts are "my view",
threads of self-replies are merged into their first post; replies to other people and
quote posts are left out. Reposts are left out too: the archive keeps only "RT @…"
text without the original post's id, and recent reposts come from the profile's
reposts tab anyway.
"""
from __future__ import annotations

import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.brain.collectors.base import RawItem

STATUS_URL = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/[^/]+/status/\d+")


def _load(raw: str) -> list:
    """`window.YTD.tweets.part0 = [...]` → the list."""
    return json.loads(raw[raw.index("=") + 1:].strip().rstrip(";"))


def read_archive(path: str | Path) -> tuple[str, list[dict]]:
    """(owner id, tweets) from a zip file or an unpacked archive folder."""
    path = Path(path).expanduser()
    if path.is_dir():
        read = lambda name: (path / name).read_text(encoding="utf-8")  # noqa: E731
        names = [str(p.relative_to(path)) for p in (path / "data").glob("tweets*.js")]
    else:
        archive = zipfile.ZipFile(path)
        read = lambda name: archive.read(name).decode("utf-8")  # noqa: E731
        names = [n for n in archive.namelist() if re.fullmatch(r"data/tweets(-part\d+)?\.js", n)]
    account = _load(read("data/account.js"))
    owner = str(((account[0] or {}).get("account") or {}).get("accountId") or "")
    tweets = [entry.get("tweet") or entry for name in sorted(names) for entry in _load(read(name))]
    return owner, tweets


def _created(tweet: dict) -> Optional[datetime]:
    try:
        return datetime.strptime(tweet.get("created_at", ""), "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        return None


def _is_quote(tweet: dict) -> bool:
    urls = (tweet.get("entities") or {}).get("urls") or []
    return any(STATUS_URL.match(u.get("expanded_url") or "") for u in urls)


def to_items(owner: str, tweets: list[dict]) -> list[RawItem]:
    own: dict[str, dict] = {}
    for t in tweets:
        text = t.get("full_text") or ""
        reply_to = t.get("in_reply_to_user_id_str") or t.get("in_reply_to_user_id")
        if text.startswith("RT @") or _is_quote(t) or (reply_to and str(reply_to) != owner):
            continue
        own[str(t.get("id_str") or t.get("id"))] = t
    roots: dict[str, list[dict]] = {}
    for tid, t in own.items():
        root = tid
        parent = str(t.get("in_reply_to_status_id_str") or "")
        while parent in own:  # walk up the owner's own reply chain
            root = parent
            parent = str(own[parent].get("in_reply_to_status_id_str") or "")
        roots.setdefault(root, []).append(t)
    items = []
    for root, posts in roots.items():
        posts.sort(key=lambda p: int(p.get("id_str") or p.get("id")))
        first = posts[0]
        media = ((first.get("extended_entities") or {}).get("media") or [])
        items.append(RawItem("x", root, f"https://x.com/i/status/{root}", title=(first.get("full_text") or "")[:80],
                             published_at=_created(first), collected_at=_created(first),
                             text="\n\n".join(p.get("full_text") or "" for p in posts),
                             media="video" if any(m.get("type") in ("video", "animated_gif") for m in media) else "text",
                             origin="my_view", raw={"kind": "thread" if len(posts) > 1 else "post", "from": "archive"}))
    return sorted(items, key=lambda i: i.collected_at.timestamp() if i.collected_at else 0, reverse=True)
