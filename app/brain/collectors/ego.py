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
X works the same way: the owner's own profile page, scrolled slowly, with the
timeline responses the page itself loads read back through the browser's network
log (no request of our own, no click, no typing).

YouTube videos are understood from their captions: the watch page is opened muted and
paused, the page's own player is asked to show the best caption track (what pressing
CC does), and the captions the player then loads are read from the network log. The
caption URLs in the page only answer the player itself, so Recall never requests them
on its own and never runs YouTube's checks.

Choose platforms with RECALL_EGO_PLATFORMS (default "youtube,x"; "" turns it off).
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
    platforms = {p.strip() for p in os.getenv("RECALL_EGO_PLATFORMS", "youtube,x").split(",") if p.strip()}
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
const task = await taskSpace("Recall 读取登录状态");
try {
  const page = task.page("p1");
  await page.goto(__HOME__, { timeout: 30000 });
  const got = await page.cdp("Network.getCookies", { urls: __URLS__ });
  await save(got.cookies || []);
} finally {
  await task.finish({ keep: [] });
}
"""

_X_TIMELINE = """
const task = await taskSpace("Recall 同步 X 发帖");
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", {});
  const { cookies } = await page.cdp("Network.getCookies", { urls: ["https://x.com"] });
  const signedIn = cookies.some((c) => c.name === "auth_token");
  const uid = (decodeURIComponent((cookies.find((c) => c.name === "twid") || {}).value || "").match(/u=(\\d+)/) || [])[1];
  if (!signedIn || !uid) { await save({ signedIn: false }); }
  else {
    const floor = Date.parse(__FLOOR__);
    const pattern = new RegExp(__PATTERN__);
    const bodies = [];
    const pending = new Map();  // requestId → attempts; a body is readable only once loading finished
    const collect = async (into) => {
      for (const e of await page.events()) {
        const url = e.params?.response?.url || "";
        if (e.method === "Network.responseReceived" && pattern.test(url)) pending.set(e.params.requestId, 0);
      }
      for (const [id, tries] of [...pending]) {
        try {
          into.push(JSON.parse((await page.cdp("Network.getResponseBody", { requestId: id })).body));
          pending.delete(id);
        } catch (err) {
          if (tries >= 8) pending.delete(id); else pending.set(id, tries + 1);
        }
      }
    };
    // Post dates of the timeline entries (not pinned posts, not account creation dates).
    const postDates = (body) => {
      const user = body?.data?.user?.result || {};
      const timeline = (user.timeline_v2 || user.timeline || {}).timeline;
      const dates = [];
      for (const ins of timeline?.instructions || []) {
        for (const entry of ins.entries || []) {
          const c = entry.content || {};
          for (const item of [c.itemContent, ...(c.items || []).map((i) => i.item?.itemContent)]) {
            let r = item?.tweet_results?.result;
            if (r?.__typename === "TweetWithVisibilityResults") r = r.tweet;
            const d = Date.parse(r?.legacy?.created_at || "");
            if (!Number.isNaN(d)) dates.push(d);
          }
        }
      }
      return dates;
    };
    // One profile tab: load it, then keep reaching the end of the list until the posts are
    // older than what we already have, or the page loads nothing more.
    const scanTab = async (url) => {
      const tab = [];
      await page.goto(url, { timeout: 45000 });
      for (let wait = 0; wait < 10 && !tab.length; wait++) { await page.waitForTimeout(1000); await collect(tab); }
      let idle = 0;
      for (let screen = 0; screen < __SCREENS__ && tab.length && Math.min(...tab.flatMap(postDates)) > floor && idle < 2; screen++) {
        const before = tab.length;
        await page.evaluate(() => window.scrollTo(0, document.scrollingElement.scrollHeight));
        for (let wait = 0; wait < 6 && tab.length === before; wait++) {
          await page.waitForTimeout(1000 + Math.floor(Math.random() * 1000));
          await collect(tab);
        }
        idle = tab.length === before ? idle + 1 : 0;
        await page.waitForTimeout(1000 + Math.floor(Math.random() * 2000));
      }
      bodies.push(...tab);
    };
    await page.goto(`https://x.com/i/user/${uid}`, { timeout: 45000 });
    await page.waitForTimeout(3000);
    const profile = (await page.url()).split("?")[0].replace(/\\/$/, "");
    if (/\\/(login|i\\/flow)/.test(profile)) { await save({ signedIn: false, url: profile }); }
    else {
      await page.events();  // drop what the redirect loaded; scanTab reloads the tab itself
      await scanTab(profile);              // 帖子: the owner's own posts
      await scanTab(profile + "/reposts"); // 转帖: reposts live on their own tab since 2026
      await save({ signedIn: true, uid, url: profile, bodies });
    }
  }
} finally {
  await task.finish({ keep: [] });
}
"""


def x_timeline(floor_iso: str, pattern: str, screens: int = 10) -> dict:
    script = (_X_TIMELINE.replace("__FLOOR__", json.dumps(floor_iso)).replace("__PATTERN__", json.dumps(pattern))
              .replace("__SCREENS__", str(int(screens))))
    return run(script, timeout=240)


_YT_CAPTIONS = """
const task = await taskSpace("Recall 读取 YouTube 字幕");
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", {});
  // Never make a sound on the owner's Mac: mute any media the moment it starts.
  await page.cdp("Page.addScriptToEvaluateOnNewDocument", {
    source: "document.addEventListener('play', (e) => { try { e.target.muted = true; } catch (x) {} }, true);" });
  await page.goto("https://www.youtube.com/watch?v=" + __VIDEO__, { timeout: 45000 });
  await page.waitForFunction(() => !!window.ytInitialPlayerResponse && !!document.getElementById("movie_player")?.setOption,
                             undefined, { timeout: 25000 });
  const meta = await page.evaluate((prefs) => {
    const player = document.getElementById("movie_player");
    try { player.mute(); player.pauseVideo(); } catch (e) { /* not ready: muted below */ }
    const p = window.ytInitialPlayerResponse || {};
    const d = p.videoDetails || {};
    const micro = p.microformat?.playerMicroformatRenderer || {};
    const tracks = (p.captions?.playerCaptionsTracklistRenderer?.captionTracks || [])
      .map((t) => ({ lang: t.languageCode, kind: t.kind || "manual" }));
    const spoken = (tracks.find((t) => t.kind === "asr") || {}).lang || "";
    const rank = (t) => {
      const pref = prefs.indexOf(t.lang);
      if (t.kind !== "asr" && pref >= 0) return pref;                       // manual Chinese first
      if (t.kind !== "asr" && spoken && t.lang.split("-")[0] === spoken.split("-")[0]) return 50;
      if (t.kind === "asr") return 60;                                     // automatic, spoken language
      if (t.lang.startsWith("en")) return 70;
      return 90;
    };
    const chosen = tracks.slice().sort((a, b) => rank(a) - rank(b))[0] || null;
    return { status: p.playabilityStatus?.status || "", reason: p.playabilityStatus?.reason || "",
             title: d.title || "", author: d.author || "", seconds: Number(d.lengthSeconds || 0),
             description: d.shortDescription || "", published: micro.publishDate || micro.uploadDate || "",
             thumb: (d.thumbnail?.thumbnails || []).slice(-1)[0]?.url || "", tracks: tracks.length, chosen };
  }, __PREFS__);
  let body = "";
  if (meta.chosen) {
    await page.events();
    await page.evaluate((track) => {
      const player = document.getElementById("movie_player");
      try { player.mute(); player.pauseVideo(); } catch (e) {}
      player.loadModule?.("captions");
      player.setOption("captions", "track", track.kind === "asr" ? { languageCode: track.lang, kind: "asr" }
                                                                 : { languageCode: track.lang });
    }, meta.chosen);
    for (let i = 0; i < 12 && !body; i++) {
      await page.waitForTimeout(1000);
      for (const e of await page.events()) {
        if (e.method !== "Network.responseReceived" || !e.params.response.url.includes("/api/timedtext")) continue;
        for (let tries = 0; tries < 6 && !body; tries++) {
          try { body = (await page.cdp("Network.getResponseBody", { requestId: e.params.requestId })).body || ""; }
          catch (err) { await page.waitForTimeout(500); }
        }
      }
    }
    await page.evaluate(() => { try { document.getElementById("movie_player").pauseVideo(); } catch (e) {} });
  }
  await save({ ...meta, body });
} finally {
  await task.finish({ keep: [] });
}
"""

CAPTION_PREFS = ["zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "zh-HK"]


def youtube_captions(video_id: str) -> dict:
    """Metadata of one video and the captions its player loads (json3 text, or "")."""
    script = _YT_CAPTIONS.replace("__VIDEO__", json.dumps(video_id)).replace("__PREFS__", json.dumps(CAPTION_PREFS))
    return run(script, timeout=150)


COOKIE_URLS = {"x": ["https://x.com", "https://twitter.com"], "youtube": ["https://www.youtube.com", "https://youtube.com", "https://accounts.google.com",
                           "https://www.google.com"]}


def youtube_likes(limit: int = 50) -> dict:
    return run(_LIKES.replace("__LIMIT__", str(int(limit))))


def cookies(platform: str) -> list[dict]:
    """Cookies of one platform from ego lite, in Playwright's cookie format."""
    urls = COOKIE_URLS.get(platform)
    if not urls:
        return []
    raw = run(_COOKIES.replace("__URLS__", json.dumps(urls)).replace("__HOME__", json.dumps(urls[0] + "/robots.txt")),
              timeout=60)
    return [{"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c.get("path") or "/",
             "secure": bool(c.get("secure")), "expires": c.get("expires") or 0} for c in raw]
