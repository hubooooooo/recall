"""Shared links: find the URL in share text, identify the platform, normalise it.

Apps share text like "【标题】 https://b23.tv/AbCd 复制此链接…". parse_share()
is pure (no network); short links (b23.tv, v.douyin.com) are expanded by
resolve_short_link() with a bounded redirect walk before parsing again.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

URL_RE = re.compile(r"https?://[^\s<>\"'，。、【】（）()]+", re.IGNORECASE)
SHORT_HOSTS = {"b23.tv", "v.douyin.com", "t.co", "xhslink.com"}
TRACKING = re.compile(r"^(utm_|spm|share_|vd_source|from|seid|si$|feature$|is_from|unique_k)", re.I)


@dataclass(frozen=True)
class SharedLink:
    platform: str  # youtube / bilibili / douyin / xiaoyuzhou / x / web
    external_id: str
    canonical_url: str
    kind: str = "video"  # video / audio / post / article


class NotALink(ValueError):
    pass


def extract_url(text: str) -> str:
    match = URL_RE.search(text or "")
    if not match:
        raise NotALink("没有在分享内容里找到链接")
    return match.group(0).rstrip(".,;:!?）)】")


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _clean(url: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(k)]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", urlencode(query), ""))


def parse_url(url: str) -> SharedLink:
    host, path = _host(url), urlsplit(url).path
    query = dict(parse_qsl(urlsplit(url).query))

    if host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}:
        vid = (path.strip("/") if host == "youtu.be" else
               query.get("v") or (re.match(r"/(?:shorts|live|embed)/([\w-]{6,})", path) or [None, None])[1])
        if vid:
            vid = vid.split("/")[0]
            return SharedLink("youtube", vid, f"https://www.youtube.com/watch?v={vid}")

    if host.endswith("bilibili.com"):
        m = re.search(r"/video/(BV[0-9A-Za-z]{10}|av\d+)", path)
        if m:
            vid = m.group(1)
            page = query.get("p")
            ext = f"{vid}?p={page}" if page and page != "1" else vid
            return SharedLink("bilibili", ext, f"https://www.bilibili.com/video/{ext}")

    if host.endswith("douyin.com"):
        m = re.search(r"/(?:video|note|share/video)/(\d{8,})", path) or re.match(r"(\d{8,})", query.get("modal_id", ""))
        if m:
            return SharedLink("douyin", m.group(1), f"https://www.douyin.com/video/{m.group(1)}")

    if host == "xiaoyuzhoufm.com":
        m = re.search(r"/episode/([0-9a-f]{24})", path)
        if m:
            return SharedLink("xiaoyuzhou", m.group(1), f"https://www.xiaoyuzhoufm.com/episode/{m.group(1)}", "audio")

    if host in {"x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"}:
        m = re.search(r"/status(?:es)?/(\d+)", path)
        if m:
            return SharedLink("x", m.group(1), f"https://x.com/i/status/{m.group(1)}", "post")

    clean = _clean(url)
    return SharedLink("web", hashlib.sha1(clean.encode("utf-8")).hexdigest()[:24], clean, "article")


def resolve_short_link(url: str, *, timeout: float = 8.0, max_hops: int = 5) -> str:
    """Follow redirects for known short-link hosts only; returns the final URL."""
    for _ in range(max_hops):
        if _host(url) not in SHORT_HOSTS:
            return url
        with httpx.Client(timeout=timeout, follow_redirects=False,
                          headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"}) as client:
            response = client.get(url)
        location = response.headers.get("location")
        if not location:
            return url
        url = str(httpx.URL(url).join(location))
    return url


def parse_share(text: str, *, resolve: bool = True) -> SharedLink:
    url = extract_url(text)
    if resolve and _host(url) in SHORT_HOSTS:
        url = resolve_short_link(url)
    return parse_url(url)
