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
        # Must be the full Chromium build (new headless mode): Playwright's default
        # headless shell cannot decrypt cookies the visible browser wrote, and
        # deletes them when it opens the profile (found during acceptance, 2026-11-29).
        context = p.chromium.launch_persistent_context(str(profile_dir()), headless=True, channel="chromium")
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


LOGIN_MARKERS = {"bilibili": {"SESSDATA"}, "douyin": {"sessionid", "sessionid_ss"}, "x": {"auth_token"},
                 "youtube": {"SID", "__Secure-3PSID"}}


def _has_login(cookies: list[dict], platform: str) -> bool:
    domains = DOMAINS.get(platform, ())
    names = {c["name"] for c in cookies if any(c["domain"] == d or c["domain"].endswith(d) for d in domains)}
    return bool(names & LOGIN_MARKERS.get(platform, set()))


def login(platforms: list[str], *, timeout_s: int = 900, on_login=None) -> dict[str, bool]:
    """Open a visible browser on each login page and wait until the owner has logged in.

    The window closes by itself once every platform's login cookie appears (or when
    the owner closes all tabs, or after timeout_s). The browser is always shut down
    cleanly so the login is written to the profile.
    """
    import time

    from playwright.sync_api import sync_playwright

    done: dict[str, bool] = {p: False for p in platforms}
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(profile_dir()), headless=False)
        try:
            blank = list(context.pages)
            for platform in platforms:
                context.new_page().goto(LOGIN_PAGES[platform], wait_until="domcontentloaded")
            for page in blank:  # the empty start tab
                page.close()
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                pages = [page for page in context.pages if not page.is_closed()]
                if not pages:
                    break  # the owner closed every tab
                cookies = context.cookies()
                for platform in platforms:
                    if not done[platform] and _has_login(cookies, platform):
                        done[platform] = True
                        if on_login:
                            on_login(platform)
                if all(done.values()):
                    pages[0].wait_for_timeout(1500)  # let the site finish setting its cookies
                    break
                pages[0].wait_for_timeout(2000)
        finally:
            try:
                context.close()  # clean shutdown writes cookies to disk
            except Exception:  # noqa: BLE001 - already gone
                pass
    return done


def logged_in(platform: str) -> bool:
    return _has_login(read_cookies(platform), platform)
