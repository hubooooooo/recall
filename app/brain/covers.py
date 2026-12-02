"""Cover images kept on this Mac (docs/第二大脑-前端改版需求.md §四).

Douyin cover links are signed and expire, and Bilibili's image host refuses other sites, so the
pages could not show them directly. So the
first time a cover is needed the server downloads it once and keeps it under ~/RecallData/covers.

Only the platforms' public image hosts are fetched, without cookies and with an honest client
name; any other address is refused, and redirects are checked the same way.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import httpx

from app.brain import config
from app.crawl.http import CrawlError, public_url

HOSTS = ("hdslb.com", "douyinpic.com", "ytimg.com", "ggpht.com", "twimg.com", "xyzcdn.net")
TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif"}
MEDIA = {suffix: media for media, suffix in TYPES.items()}
MAX_BYTES = 8_000_000
TIMEOUT_S = 15.0
USER_AGENT = "Recall/1.0 (personal knowledge base; cover cache)"


class CoverError(Exception):
    pass


def cover_dir() -> Path:
    return config.data_root() / "covers"


def normalize(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):  # every allowed host serves https
        url = "https://" + url[len("http://"):]
    return url


def allowed(url: str) -> bool:
    try:
        parts = public_url(url)
    except CrawlError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == h or host.endswith("." + h) for h in HOSTS)


def _stem(item_id: int, url: str) -> str:
    return f"{int(item_id)}-{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}"


def cached(item_id: int, url: str) -> Path | None:
    for path in cover_dir().glob(_stem(item_id, url) + ".*"):
        if path.suffix in MEDIA:
            return path
    return None


def media_type(path: Path) -> str:
    return MEDIA.get(path.suffix, "application/octet-stream")


def fetch(item: dict) -> Path:
    """The local copy of an item's cover, downloading it the first time."""
    url = normalize(item.get("cover_url") or "")
    if not url:
        raise CoverError("这条内容没有封面")
    if not allowed(url):
        raise CoverError("封面地址不在允许的图片域名里")
    hit = cached(item["id"], url)
    if hit is not None:
        return hit
    try:
        return _download(item["id"], url, url)
    except CoverError:
        spare = fallback(item)
        if not spare or spare == url:
            raise
        return _download(item["id"], url, spare)  # kept under the original address's name


def fallback(item: dict) -> str | None:
    """A platform's standard cover when the stored link has died (YouTube's localized
    maxresdefault_zh.jpg links do; every video has /vi/<id>/hqdefault.jpg)."""
    if item.get("platform") == "youtube" and item.get("external_id"):
        return f"https://i.ytimg.com/vi/{item['external_id']}/hqdefault.jpg"
    return None


def _download(item_id: int, name_url: str, url: str) -> Path:
    target = url
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client:
        for _ in range(3):  # the address itself plus at most two redirects, each checked again
            with client.stream("GET", target) as response:
                if response.is_redirect:
                    target = normalize(str(response.url.join(response.headers.get("location", ""))))
                    if not allowed(target):
                        raise CoverError("封面跳转到了不允许的地址")
                    continue
                if response.status_code != 200:
                    raise CoverError(f"封面下载失败（{response.status_code}）")
                kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind not in TYPES:
                    raise CoverError("封面不是图片")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise CoverError("封面太大")
                return _store(item_id, name_url, bytes(body), TYPES[kind])
    raise CoverError("封面跳转次数太多")


def _store(item_id: int, url: str, body: bytes, suffix: str) -> Path:
    folder = cover_dir()
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / (_stem(item_id, url) + suffix)
    fd, part = tempfile.mkstemp(dir=folder, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        os.chmod(part, 0o600)
        os.replace(part, final)
    except BaseException:
        Path(part).unlink(missing_ok=True)
        raise
    return final


def remove(item_id: int) -> int:
    """Delete an item's stored covers (when the item is deleted)."""
    removed = 0
    for path in cover_dir().glob(f"{int(item_id)}-*"):
        path.unlink(missing_ok=True)
        removed += 1
    return removed
