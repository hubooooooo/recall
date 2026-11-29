"""The collection browser: a dedicated Playwright Chromium profile (design §5.2).

It is separate from the owner's everyday browser. The owner logs in to each
platform once with scripts/recall_login.py; collectors and downloads reuse that
login. Tools that need cookies (yt-dlp for Bilibili and Douyin, see V3) get a
temporary Netscape cookie file limited to that platform's domains, created with
mode 0600 and deleted right after use. Cookies are never logged.
"""
from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from app.brain import config

DOMAINS = {
    "bilibili": (".bilibili.com",),
    "douyin": (".douyin.com",),
    "youtube": (".youtube.com", ".google.com"),
    "x": (".x.com", ".twitter.com"),
    "xiaoyuzhou": (".xiaoyuzhoufm.com",),
}
LOGIN_PAGES = {
    "bilibili": "https://passport.bilibili.com/login",
    "douyin": "https://www.douyin.com/",
    "youtube": "https://accounts.google.com/ServiceLogin?service=youtube",
    "x": "https://x.com/login",
}
# Platforms whose downloads fail without a login (V3), or hit bot checks (YouTube, 2026-11-29).
NEEDS_COOKIES = {"bilibili", "douyin", "youtube"}


def profile_dir() -> Path:
    path = config.data_root() / "browser-profile"
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def available() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return (config.data_root() / "browser-profile").exists()


def _netscape(cookies: list[dict]) -> str:
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        domain = c["domain"]
        lines.append("\t".join([domain, "TRUE" if domain.startswith(".") else "FALSE", c.get("path") or "/",
                                "TRUE" if c.get("secure") else "FALSE", str(int(c.get("expires") or 0)
                                                                            if (c.get("expires") or 0) > 0 else 0),
                                c["name"], c["value"]]))
    return "\n".join(lines) + "\n"


def read_cookies(platform: str) -> list[dict]:
    from playwright.sync_api import sync_playwright

    domains = DOMAINS.get(platform, ())
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(profile_dir()), headless=True)
        try:
            cookies = context.cookies()
        finally:
            context.close()
    return [c for c in cookies if any(c["domain"] == d or c["domain"].endswith(d) for d in domains)]


@contextmanager
def cookies_file(platform: str) -> Iterator[Optional[str]]:
    """Yield a temporary cookie file for one platform, or None when there is no login."""
    if platform not in NEEDS_COOKIES or not available():
        yield None
        return
    cookies = read_cookies(platform)
    if not cookies:
        yield None
        return
    fd, path = tempfile.mkstemp(prefix=f"recall-{platform}-", suffix=".txt", dir=config.tmp_dir())
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(_netscape(cookies))
        yield path
    finally:
        Path(path).unlink(missing_ok=True)


def login(platforms: list[str]) -> None:
    """Open a visible browser on each login page; returns when the owner closes it."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(profile_dir()), headless=False)
        blank = list(context.pages)
        for platform in platforms:
            context.new_page().goto(LOGIN_PAGES[platform])
        for page in blank:  # the empty start tab
            page.close()
        # On macOS closing the window does not quit the browser: wait until every tab is
        # closed, then shut the browser down cleanly so the login is written to disk.
        while True:
            pages = [page for page in context.pages if not page.is_closed()]
            if not pages:
                break
            try:
                pages[0].wait_for_event("close", timeout=0)
            except Exception:  # noqa: BLE001 - the browser itself went away
                break
        try:
            context.close()
        except Exception:  # noqa: BLE001 - already closed by the user quitting the app
            pass


def logged_in(platform: str) -> bool:
    names = {c["name"] for c in read_cookies(platform)}
    markers = {"bilibili": {"SESSDATA"}, "douyin": {"sessionid", "sessionid_ss"}, "x": {"auth_token"},
               "youtube": {"SID", "__Secure-3PSID"}}.get(platform, set())
    return bool(names & markers)
