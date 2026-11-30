"""The owner's own ego lite browser, for platforms whose login the collection browser
cannot hold (design §13.4).

Google refuses to sign in inside an automated browser (2026-11-30), so the YouTube
login stays where the owner already has it: ego lite. Recall drives ego lite through
its own CLI (`ego-browser nodejs`), in a task space it opens and closes per run:

* liked videos are read from the owner's "Liked videos" page (the page's own data);
* for a download that needs the login, the YouTube cookies are read from ego lite
  right before yt-dlp runs and handed over in a 0600 temp file deleted right after
  (YouTube rotates its cookies, so a stored copy would stop working anyway).

Read-only, like every collector: nothing is clicked, typed or posted.
Turn it off with RECALL_EGO_PLATFORMS="" (default "youtube").
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

class EgoError(RuntimeError):
    pass


def binary() -> str | None:
    found = shutil.which("ego-browser")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "ego-browser"
    return str(fallback) if fallback.exists() else None


def enabled_for(platform: str) -> bool:
    platforms = {p.strip() for p in os.getenv("RECALL_EGO_PLATFORMS", "youtube").split(",") if p.strip()}
    return platform in platforms and binary() is not None


def run(script: str, *, timeout: float = 120.0) -> Any:
    """Run an ego-browser Node.js script that calls save(value); returns that value.

    The result travels through a 0600 temp file (console output may be truncated), which
    is deleted right after it is read.
    """
    exe = binary()
    if not exe:
        raise EgoError("没有找到 ego-browser 命令")
    from app.brain import config

    fd, out = tempfile.mkstemp(prefix="recall-ego-", suffix=".json", dir=config.tmp_dir())
    os.close(fd)
    os.chmod(out, 0o600)
    prelude = ("const save = async (value) => { const fs = await import(\"node:fs/promises\"); "
               f"await fs.writeFile({json.dumps(out)}, JSON.stringify(value)); }};\n")
    try:
        try:
            done = subprocess.run([exe, "nodejs"], input=prelude + script, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            raise EgoError("ego lite 没有及时响应") from None
        text = Path(out).read_text(encoding="utf-8")
        if text:
            return json.loads(text)
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["无输出"]
        raise EgoError(f"ego lite 运行失败：{tail[0][:200]}")
    finally:
        Path(out).unlink(missing_ok=True)


# One task space per run, always closed again; the page's own data, no clicks.
_LIKES = """
const task = await taskSpace("Recall 同步 YouTube 点赞");
try {
  const page = task.page("p1");
  await page.goto("https://www.youtube.com/playlist?list=LL", { timeout: 45000 });
  await page.waitForFunction(() => !!window.ytInitialData, undefined, { timeout: 20000 });
  const out = await page.evaluate((limit) => {
    const signedIn = !!(window.ytcfg && ytcfg.get && ytcfg.get("LOGGED_IN"));
    const d = window.ytInitialData || {};
    const tab = (d.contents?.twoColumnBrowseResultsRenderer?.tabs || [])[0]?.tabRenderer?.content;
    const section = tab?.sectionListRenderer?.contents?.[0]?.itemSectionRenderer;
    if (!section) return { signedIn, error: "no_list" };
    const entries = (section.contents || []).filter((i) => i.lockupViewModel || i.playlistVideoRenderer).slice(0, limit);
    const items = entries.map((i) => {
      if (i.playlistVideoRenderer) {
        const v = i.playlistVideoRenderer;
        return { id: v.videoId, title: v.title?.runs?.[0]?.text || "", channel: v.shortBylineText?.runs?.[0]?.text || "",
                 duration: v.lengthText?.simpleText || "", thumb: (v.thumbnail?.thumbnails || []).slice(-1)[0]?.url || "" };
      }
      const l = i.lockupViewModel;
      const meta = l.metadata?.lockupMetadataViewModel || {};
      const rows = meta.metadata?.contentMetadataViewModel?.metadataRows || [];
      const overlays = JSON.stringify(l.contentImage?.thumbnailViewModel?.overlays || []);
      const duration = (overlays.match(/"text":"(\\d+(?::\\d+)+)"/) || [])[1] || "";
      const sources = l.contentImage?.thumbnailViewModel?.image?.sources || [];
      return { id: l.contentId, type: l.contentType, title: meta.title?.content || "",
               channel: rows[0]?.metadataParts?.[0]?.text?.content || "", duration, thumb: sources.slice(-1)[0]?.url || "" };
    });
    return { signedIn, items, keys: entries[0] ? Object.keys(entries[0]) : [] };
  }, __LIMIT__);
  await save(out);
} finally {
  await task.finish({ keep: [] });
}
"""

_COOKIES = """
const task = await taskSpace("Recall 读取 YouTube 登录");
try {
  const page = task.page("p1");
  await page.goto("https://www.youtube.com/robots.txt", { timeout: 30000 });
  const got = await page.cdp("Network.getCookies", { urls: __URLS__ });
  await save(got.cookies || []);
} finally {
  await task.finish({ keep: [] });
}
"""

COOKIE_URLS = {"youtube": ["https://www.youtube.com", "https://youtube.com", "https://accounts.google.com",
                           "https://www.google.com"]}


def youtube_likes(limit: int = 50) -> dict:
    return run(_LIKES.replace("__LIMIT__", str(int(limit))))


def cookies(platform: str) -> list[dict]:
    """Cookies of one platform from ego lite, in Playwright's cookie format."""
    urls = COOKIE_URLS.get(platform)
    if not urls:
        return []
    raw = run(_COOKIES.replace("__URLS__", json.dumps(urls)), timeout=60)
    return [{"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c.get("path") or "/",
             "secure": bool(c.get("secure")), "expires": c.get("expires") or 0} for c in raw]
