"""The owner's own ego lite browser, for platforms whose login the collection browser
cannot hold (design §13.4).

Google refuses to sign in inside an automated browser (2026-11-30), so the YouTube
login stays where the owner already has it: ego lite. Recall drives ego lite through
its own CLI (`ego-browser nodejs`), in a task space it opens and closes per run:

* liked videos are read from the owner's "Liked videos" page (the page's own data);
* scripts never read cookies: ego lite refuses it (since 0.6.4, 2026-12-01). Whether a
  platform is signed in is read from its own pages (sent to a login page or not, the
  list answering or not), and a download that needs a login uses the collection
  browser's login instead (scripts/recall_login.py).

The network log keeps up to 20 MB per response (a Douyin list answer is about 1 MB; with
the default buffers the browser sometimes dropped it before the script read it).

Pages are opened with waitUntil "domcontentloaded": every script reads what the page
loads afterwards, and since 0.6.4 goto() otherwise waits for the full load event, which
pages such as Douyin's never reach in time.

Read-only, like every collector: nothing is clicked, typed or posted.
X works the same way: the owner's own profile page, scrolled slowly, with the
timeline responses the page itself loads read back through the browser's network
log (no request of our own, no click, no typing).

YouTube videos are understood from their captions: the watch page is opened muted and
paused, the page's own player is asked to show the best caption track (what pressing
CC does), and the captions the player then loads are read from the network log. The
caption URLs in the page only answer the player itself, so Recall never requests them
on its own and never runs YouTube's checks.

Douyin (phase 4) is read the same way: the favourites tab of the owner's own profile,
whose list requests carry Douyin's own signatures; Recall only reaches the end of the
list so the page loads its next part, and reads what it loaded. A video's audio comes
from the address the video page itself loads, downloaded inside that page.

Choose platforms with RECALL_EGO_PLATFORMS (default "youtube,x,douyin"; "" turns it off).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

class EgoError(RuntimeError):
    def __init__(self, message: str, *, unavailable: bool = False, timed_out: bool = False):
        super().__init__(message)
        self.timed_out = timed_out  # the script was stopped at its time limit
        # ego lite itself cannot be used right now (not installed, not running, not answering, hung):
        # every item would fail the same way, so the job waits instead of spending its attempts.
        self.unavailable = unavailable


# Failure text that means the browser, not the page, is the problem.
_UNAVAILABLE = re.compile(r"ECONNREFUSED|ECONNRESET|not running|could not connect|cannot connect|"
                          r"CdpRequestTimeoutError|无法连接|未运行|没有运行", re.I)


def binary() -> str | None:
    found = shutil.which("ego-browser")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "ego-browser"
    return str(fallback) if fallback.exists() else None


def enabled_for(platform: str) -> bool:
    platforms = {p.strip() for p in os.getenv("RECALL_EGO_PLATFORMS", "youtube,x,douyin").split(",") if p.strip()}
    return platform in platforms and binary() is not None


NETWORK_BUFFERS = '{ maxTotalBufferSize: 200000000, maxResourceBufferSize: 20000000 }'


def run(script: str, *, timeout: float = 120.0) -> Any:
    """Run an ego-browser Node.js script that calls save(value); returns that value.

    The result travels through a 0600 temp file (console output may be truncated), which
    is deleted right after it is read.
    """
    exe = binary()
    if not exe:
        raise EgoError("没有找到 ego-browser 命令", unavailable=True)
    script = script.replace("__NETWORK_BUFFERS__", NETWORK_BUFFERS)
    from app.brain import config
    from app.brain.collectors.browser import _profile_lock

    # One Recall script in ego lite at a time (a sync and an import must not share it).
    with _profile_lock(timeout + 60, name="ego.lock"):
        return _run_locked(exe, script, timeout, config)


def _run_locked(exe: str, script: str, timeout: float, config) -> Any:
    fd, out = tempfile.mkstemp(prefix="recall-ego-", suffix=".json", dir=config.tmp_dir())
    os.close(fd)
    os.chmod(out, 0o600)
    lines = out + ".lines"  # append(value): large results streamed one JSON per line
    prelude = ("const save = async (value) => { const fs = await import(\"node:fs/promises\"); "
               f"await fs.writeFile({json.dumps(out)}, JSON.stringify(value)); }};\n"
               "const append = async (value) => { const fs = await import(\"node:fs/promises\"); "
               f"await fs.appendFile({json.dumps(lines)}, JSON.stringify(value) + \"\\n\", {{ mode: 0o600 }}); }};\n")
    try:
        try:
            done = subprocess.run([exe, "nodejs"], input=prelude + script, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            raise EgoError("ego lite 没有及时响应", unavailable=True, timed_out=True) from None
        text = Path(out).read_text(encoding="utf-8")
        if text:
            value = json.loads(text)
            if Path(lines).exists() and isinstance(value, dict):
                # split on "\n" only: splitlines() would also cut at U+2028 and similar inside post text
                value["appended"] = [json.loads(line) for line in Path(lines).read_text(encoding="utf-8").split("\n")
                                     if line.strip()]
            return value
        detail = " / ".join(line.strip() for line in ((done.stderr or "") + "\n" + (done.stdout or "")).splitlines()
                            if line.strip())[-600:] or "无输出"
        raise EgoError(f"ego lite 运行失败：{detail}", unavailable=bool(_UNAVAILABLE.search(detail)))
    finally:
        Path(out).unlink(missing_ok=True)
        Path(lines).unlink(missing_ok=True)


# Turns one entry of the likes list (old or new page format) into {id, type, title, …}.
_YT_ITEM = """
const ytItem = (i) => {
  if (i.playlistVideoRenderer) {
    const v = i.playlistVideoRenderer;
    return { id: v.videoId, title: v.title?.runs?.[0]?.text || "", channel: v.shortBylineText?.runs?.[0]?.text || "",
             duration: v.lengthText?.simpleText || "", thumb: (v.thumbnail?.thumbnails || []).slice(-1)[0]?.url || "" };
  }
  const l = i.lockupViewModel;
  if (!l) return null;
  const meta = l.metadata?.lockupMetadataViewModel || {};
  const rows = meta.metadata?.contentMetadataViewModel?.metadataRows || [];
  const overlays = JSON.stringify(l.contentImage?.thumbnailViewModel?.overlays || []);
  const duration = (overlays.match(/"text":"(\\d+(?::\\d+)+)"/) || [])[1] || "";
  const sources = l.contentImage?.thumbnailViewModel?.image?.sources || [];
  return { id: l.contentId, type: l.contentType, title: meta.title?.content || "",
           channel: rows[0]?.metadataParts?.[0]?.text?.content || "", duration, thumb: sources.slice(-1)[0]?.url || "" };
};
"""

# pending: requestId → failed attempts to read that answer. An answer is readable before the page asks
# for the one after it, so one that failed twice by the time a later one is enough stays missing.
_STUCK = """
const stuck = (pending) => [...pending.values()].some((tries) => tries > 1);
"""

# One task space per run, always closed again; the page's own data, no clicks.
_LIKES = _YT_ITEM + """
const task = await taskSpace("Recall 同步 YouTube 点赞 " + Date.now());
try {
  const page = task.page("p1");
  await page.goto("https://www.youtube.com/playlist?list=LL", { timeout: 45000, waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => !!window.ytInitialData, undefined, { timeout: 20000 });
  const first = await page.evaluate(() => {
    const signedIn = !!(window.ytcfg && ytcfg.get && ytcfg.get("LOGGED_IN"));
    const d = window.ytInitialData || {};
    const tab = (d.contents?.twoColumnBrowseResultsRenderer?.tabs || [])[0]?.tabRenderer?.content;
    const section = tab?.sectionListRenderer?.contents?.[0]?.itemSectionRenderer;
    return { signedIn, entries: section ? section.contents || [] : null };
  });
  if (!first.entries) await save({ signedIn: first.signedIn, error: "no_list" });
  else {
    const entries = first.entries.filter((i) => i.lockupViewModel || i.playlistVideoRenderer);
    await save({ signedIn: first.signedIn, items: entries.slice(0, __LIMIT__).map(ytItem).filter(Boolean),
                 keys: entries[0] ? Object.keys(entries[0]) : [] });
  }
} finally {
  await task.finish({ keep: [] });
}
"""

# The whole likes list for the import, or for a sync as far as the first known like: the first
# part comes with the page, the rest is what the page itself loads while reaching the end of the
# list (read from the network log).
_LIKES_ALL = _YT_ITEM + _STUCK + """
const task = await taskSpace("Recall 导入 YouTube 点赞 " + Date.now());
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", __NETWORK_BUFFERS__);
  await page.goto("https://www.youtube.com/playlist?list=LL", { timeout: 45000, waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => !!window.ytInitialData, undefined, { timeout: 20000 });
  const first = await page.evaluate(() => {
    const d = window.ytInitialData || {};
    const tab = (d.contents?.twoColumnBrowseResultsRenderer?.tabs || [])[0]?.tabRenderer?.content;
    const section = tab?.sectionListRenderer?.contents?.[0]?.itemSectionRenderer;
    return { signedIn: !!(window.ytcfg && ytcfg.get && ytcfg.get("LOGGED_IN")), entries: section ? section.contents || [] : null };
  });
  if (!first.entries) { await save({ signedIn: first.signedIn, error: "no_list" }); }
  else {
    let entries = first.entries;
    // The list ends when a part arrives without the "more" marker, never because nothing arrived.
    const marksMore = (part) => part.some((i) => i.continuationItemRenderer || i.continuationItemViewModel);
    const known = new Set(__KNOWN__);
    const videos = () => entries.map(ytItem).filter(Boolean);
    const enough = () => videos().length >= __MOST__ || videos().some((v) => known.has(v.id));
    let more = marksMore(entries), lost = false;
    const pending = new Map();
    let idle = 0;
    for (let round = 0; round < __ROUNDS__ && more && idle < 3 && !enough(); round++) {
      let gotMore = false;
      for (let wait = 0; wait < 8 && !gotMore; wait++) {
        // Every time: a scroll made before the page is ready for it loads nothing.
        await page.evaluate(() => window.scrollTo(0, document.scrollingElement.scrollHeight));
        await page.waitForTimeout(1000 + Math.floor(Math.random() * 1000));
        for (const e of await page.events()) {
          if (e.method === "Network.responseReceived" && e.params.response.url.includes("/youtubei/v1/browse")) pending.set(e.params.requestId, 0);
        }
        for (const [id, tries] of [...pending]) {
          try {
            const body = JSON.parse((await page.cdp("Network.getResponseBody", { requestId: id })).body);
            pending.delete(id);
            for (const action of body.onResponseReceivedActions || []) {
              const items = action.appendContinuationItemsAction?.continuationItems || [];
              if (items.length) { entries = entries.concat(items); more = marksMore(items); gotMore = true; }
            }
          } catch (err) { if (tries >= 8) { pending.delete(id); lost = true; } else pending.set(id, tries + 1); }
        }
      }
      idle = gotMore ? 0 : idle + 1;
    }
    lost = lost || stuck(pending);
    await save({ signedIn: first.signedIn, items: videos(), complete: !more && !lost, lost });
  }
} finally {
  await task.finish({ keep: [] });
}
"""

_X_TIMELINE = _STUCK + """
const task = await taskSpace("Recall 同步 X 发帖 " + Date.now());
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", __NETWORK_BUFFERS__);
  // Signed in or not, and where the owner's profile is, from the page itself (ego lite does not
  // let scripts read cookies): X sends a signed-out visitor from /home to its login flow, and the
  // signed-in side bar links to the owner's profile.
  await page.goto("https://x.com/home", { timeout: 45000, waitUntil: "domcontentloaded" });
  let href = null, loginUrl = null;
  for (let wait = 0; wait < 20 && !href && !loginUrl; wait++) {
    const now = (await page.url()).split("?")[0];
    if (/\\/(login|i\\/flow)/.test(now)) loginUrl = now;
    else href = await page.evaluate(() => document.querySelector('a[data-testid="AppTabBar_Profile_Link"]')?.getAttribute("href") || null);
    if (!href && !loginUrl) await page.waitForTimeout(1000);
  }
  if (loginUrl) { await save({ signedIn: false, url: loginUrl }); }
  else if (!href) { await save({ signedIn: true, profileMissing: true, url: (await page.url()).split("?")[0] }); }
  else {
    const floor = Date.parse(__FLOOR__);
    const pattern = new RegExp(__PATTERN__);
    const patient = __MINUTES__ > 0;  // the import, or catching up: go slowly, wait for X's request allowance
    const deadline = Date.now() + __MINUTES__ * 60000;
    let streamed = 0;
    let limited = false;        // X answered 429: stop reading, keep what we have
    let lost = 0;               // answers the browser never handed over: posts are missing in between
    let quota = null;           // what X's answer says is left: { left, resets }
    const statuses = new Map();
    const pending = new Map();  // requestId → attempts; a body is readable only once loading finished
    const collect = async (into) => {
      for (const e of await page.events()) {
        const url = e.params?.response?.url || "";
        if (e.method === "Network.responseReceived" && pattern.test(url)) {
          pending.set(e.params.requestId, 0);
          statuses.set(e.params.requestId, e.params.response.status);
          const head = Object.fromEntries(Object.entries(e.params.response.headers || {}).map(([k, v]) => [k.toLowerCase(), v]));
          const left = parseInt(head["x-rate-limit-remaining"], 10), resets = parseInt(head["x-rate-limit-reset"], 10) * 1000;
          quota = left >= 0 && resets > 0 ? { left, resets } : null;
        }
      }
      for (const [id, tries] of [...pending]) {
        if (statuses.get(id) === 429) { limited = true; pending.delete(id); continue; }
        try {
          into.push(JSON.parse((await page.cdp("Network.getResponseBody", { requestId: id })).body));
          pending.delete(id);
        } catch (err) {
          if (tries >= 8) { pending.delete(id); lost++; } else pending.set(id, tries + 1);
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
    // X ends a timeline with an answer that holds nothing but cursors.
    const isLast = (body) => {
      const user = body?.data?.user?.result || {};
      const instructions = (user.timeline_v2 || user.timeline || {}).timeline?.instructions;
      if (!instructions || body.errors?.length) return false;
      return !instructions.some((ins) => (ins.entries || []).some((e) => !/^cursor-/.test(e.entryId || "") && !e.content?.cursorType));
    };
    // One profile tab: load it, then keep reaching the end of the list until the posts are older
    // than what we already have or the list ends. Says why it stopped: only "end" is the end.
    const scanTab = async (name) => {
      const seen = { answers: 0, screens: 0, posts: 0, oldest: null, stop: "" };
      let ended = false, idle = 0;
      const take = async () => {
        const got = [];
        await collect(got);
        for (const body of got) {
          await append(body);  // stream: the whole timeline can be tens of MB
          const dates = postDates(body);
          seen.posts += dates.length;
          if (dates.length) seen.oldest = Math.min(seen.oldest ?? Infinity, ...dates);
          ended = isLast(body);
        }
        seen.answers += got.length;
        return got.length;
      };
      quota = null;
      lost = 0;
      await page.goto(profile + name, { timeout: 45000, waitUntil: "domcontentloaded" });
      for (let wait = 0; wait < 10 && !seen.answers && !limited; wait++) { await page.waitForTimeout(1000); await take(); }
      while (true) {
        if (limited) seen.stop = "rate_limited";
        else if (!seen.answers) seen.stop = "nothing";
        else if (ended) seen.stop = lost || pending.size ? "lost" : "end";
        else if (seen.oldest !== null && seen.oldest <= floor) seen.stop = lost || stuck(pending) ? "lost" : "reached";
        else if (idle >= (patient ? 4 : 2)) seen.stop = "stalled";
        else if (seen.screens >= __SCREENS__) seen.stop = "screens";
        else if (patient && Date.now() >= deadline) seen.stop = "time";
        if (seen.stop) break;
        if (patient && quota && quota.left <= 5 && Date.now() < quota.resets + 5000) {
          // Nearly used up: stay on the page until X allows more, instead of running into a 429.
          await page.waitForTimeout(Math.min(10000, quota.resets + 5000 - Date.now()));
          await take();
          continue;
        }
        if (idle) {  // the page may have missed the last one: leave the end of the list, then reach it again
          await page.evaluate(() => window.scrollBy(0, -2 * window.innerHeight));
          await page.waitForTimeout(1000);
        }
        await page.evaluate(() => window.scrollTo(0, document.scrollingElement.scrollHeight));
        seen.screens++;
        let more = 0;
        for (let wait = 0; wait < 6 && !more && !limited; wait++) {
          await page.waitForTimeout(1000 + Math.floor(Math.random() * 1000));
          more = await take();
        }
        idle = more ? 0 : idle + 1;
        // The import goes slower; 50 answers in 15 minutes is X's usual limit when it does not say.
        await page.waitForTimeout((patient ? (quota ? 3000 : 18000) : 1000) + Math.floor(Math.random() * 2000));
      }
      streamed += seen.answers;
      return seen;
    };
    const profile = new URL(href, "https://x.com").href.split("?")[0].replace(/\\/$/, "");
    // The owner's numeric id: the profile page's own UserByScreenName response names it.
    let uid = null;
    const userRequests = [];
    await page.goto(profile, { timeout: 45000, waitUntil: "domcontentloaded" });
    for (let wait = 0; wait < 10 && !uid; wait++) {
      await page.waitForTimeout(1000);
      for (const e of await page.events()) {
        if (e.method === "Network.responseReceived" && /\\/UserByScreenName\\b/.test(e.params?.response?.url || "")) userRequests.push(e.params.requestId);
      }
      for (const id of userRequests) {
        try { uid = uid || JSON.parse((await page.cdp("Network.getResponseBody", { requestId: id })).body)?.data?.user?.result?.rest_id || null; }
        catch (err) { /* still loading: try again next second; the timeline names the owner too */ }
      }
    }
    await page.events();  // drop what this visit loaded; scanTab reloads each tab itself
    const read = {};
    for (const tab of __TABS__) {        // "" = 帖子 (own posts); "/reposts" = 转帖 (own tab since 2026)
      if (!limited) read[tab] = await scanTab(tab);
    }
    await save({ signedIn: true, uid, url: profile, streamed, rateLimited: limited, read });
  }
} finally {
  await task.finish({ keep: [] });
}
"""


def x_timeline(floor_iso: str, pattern: str, screens: int = 10, tabs: tuple[str, ...] = ("", "/reposts"),
               minutes: int = 0) -> dict:
    """The owner's profile tabs ("" posts, "/reposts" reposts), newest down to floor_iso.
    Stops early when X rate-limits (rateLimited=True), keeping what it read.

    read[tab] says how far each tab got: {answers, screens, posts, oldest (ms), stop}, where stop is
    end / reached (floor_iso) / lost (one of these two, but some answers could not be read) /
    rate_limited / stalled / screens / time / nothing.
    With `minutes` (the import, or a sync catching up) it goes slowly for up to that long, and waits on the page when X's
    own answers say the request allowance is nearly used up."""
    script = (_X_TIMELINE.replace("__FLOOR__", json.dumps(floor_iso)).replace("__PATTERN__", json.dumps(pattern))
              .replace("__SCREENS__", str(int(screens))).replace("__TABS__", json.dumps(list(tabs)))
              .replace("__MINUTES__", str(int(minutes))))
    # up to ~15 s per screen; with minutes the script stops by itself, sign-in and opening pages come on top
    return run(script, timeout=minutes * 60 + 240 if minutes else max(240, screens * len(tabs) * 15))


_YT_CAPTIONS = """
const task = await taskSpace("Recall 读取 YouTube 字幕 " + Date.now());
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", __NETWORK_BUFFERS__);
  // Never make a sound on the owner's Mac: mute any media the moment it starts.
  await page.cdp("Page.addScriptToEvaluateOnNewDocument", {
    source: "document.addEventListener('play', (e) => { try { e.target.muted = true; } catch (x) {} }, true);" });
  await page.goto("https://www.youtube.com/watch?v=" + __VIDEO__, { timeout: 45000, waitUntil: "domcontentloaded" });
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


# Douyin favourites: the page's own list responses (they carry Douyin's signatures, which
# Recall never computes), reaching the end of the list slowly so the page loads more.
_DY_FAVS = _STUCK + """
const task = await taskSpace("Recall 读取抖音收藏 " + Date.now());
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", __NETWORK_BUFFERS__);
  // Signed in or not, from the page itself (ego lite does not let scripts read cookies): the
  // favourites list answers status_code 0 only to a signed-in visitor.
  await page.goto("https://www.douyin.com/user/self?showTab=favorite_collection", { timeout: 45000, waitUntil: "domcontentloaded" });
  {
    const known = new Set(__KNOWN__);
    const want = __WANT__;           // stop once this many favourites were read
    const items = [];
    let hasMore = true, limited = false, listed = false, refused = null, seen = 0, unreadable = 0;
    const pending = new Map();
    const toItem = (a) => {
      const audio = (a.video?.bit_rate_audio || [])[0]?.audio_meta;
      return { id: a.aweme_id, desc: a.desc || "", created: a.create_time || 0, author: a.author?.nickname || "",
               duration: a.video?.duration || 0, cover: a.video?.cover?.url_list?.[0] || "",
               images: (a.images || []).length, type: a.aweme_type, audio: !!audio };
    };
    const collect = async () => {
      for (const e of await page.events()) {
        if (e.method === "Network.responseReceived" && e.params.response.url.includes("/aweme/v1/web/aweme/listcollection/")) {
          seen++;
          if (e.params.response.status === 429) limited = true; else pending.set(e.params.requestId, 0);
        }
      }
      let added = 0;
      for (const [id, tries] of [...pending]) {
        try {
          const body = JSON.parse((await page.cdp("Network.getResponseBody", { requestId: id })).body);
          pending.delete(id);
          if (body.status_code) { refused = body.status_code; continue; }  // e.g. 8: not signed in
          listed = true;
          for (const a of body.aweme_list || []) { items.push(toItem(a)); added++; }
          hasMore = !!body.has_more;
        } catch (err) { if (tries >= 8) { pending.delete(id); unreadable++; } else pending.set(id, tries + 1); }
      }
      return added;
    };
    for (let wait = 0; wait < 25 && !listed && refused === null && !limited; wait++) { await page.waitForTimeout(1000); await collect(); }
    if (refused !== null) { await save({ signedIn: false, statusCode: refused }); }
    else if (!listed) {
      // No list: a signed-out page offers to log in; otherwise the page did not load its list.
      const url = (await page.url()).split("?")[0];
      const loginShown = /login/.test(url) || await page.evaluate(() => [...document.querySelectorAll("button, a, div, span, p")]
        .some((el) => el.children.length === 0 && /^(登录|扫码登录|请先登录)$/.test(el.textContent.trim())));
      await save({ signedIn: !loginShown, items: null, rateLimited: limited, url, seen, unreadable });
    }
    else {
      let idle = 0;
      const view = await page.evaluate(() => ({ w: innerWidth, h: innerHeight }));
      while (items.length && hasMore && !limited && items.length < want && !items.some((i) => known.has(i.id)) && idle < 3) {
        // The list scrolls inside its own container: reach its end (and the window's), like a person would.
        await page.evaluate(() => {
          for (const el of document.querySelectorAll("*")) {
            if (el.scrollHeight > el.clientHeight + 200 && /(auto|scroll)/.test(getComputedStyle(el).overflowY)) el.scrollTop = el.scrollHeight;
          }
          window.scrollTo(0, document.scrollingElement.scrollHeight);
        });
        await page.mouse.move(Math.floor(view.w / 2), Math.floor(view.h * 0.7));
        await page.mouse.wheel(0, 1500, { label: "scroll favourites" });
        let added = 0;
        for (let wait = 0; wait < 8 && !added; wait++) {
          await page.waitForTimeout(1500 + Math.floor(Math.random() * 2500));
          added = await collect();
        }
        idle = added ? 0 : idle + 1;
      }
      await save({ signedIn: true, items, hasMore, rateLimited: limited, lost: unreadable > 0 || stuck(pending) });
    }
  }
} finally {
  await task.finish({ keep: [] });
}
"""

# One video's audio: the address the video page itself loads, downloaded inside the page.
# It comes in ranges, three at a time, as a player buffers: the CDN gave one connection only
# 170-450 KB/s (2026-12-29), so a long video ran into the time limit and started over, forever.
# Now and then a connection hangs: small ranges with a short limit lose seconds, not a minute.
# A page stays open at least 12-18 seconds, so short videos do not flip through pages.
# A video without separate sound comes in its smallest version. What does not fit into one visit is
# finished in later ones (2026-12-31: five videos started over every time): the script stops by
# itself, closes its page and keeps the checked ranges, named after the version they belong to.
_DY_AUDIO = """
const RANGE = 1024 * 1024;
const opened = Date.now();
const task = await taskSpace("Recall 读取抖音音频 " + Date.now());
try {
  const page = task.page("p1");
  await page.cdp("Network.enable", __NETWORK_BUFFERS__);
  await page.cdp("Page.addScriptToEvaluateOnNewDocument", {
    source: "document.addEventListener('play', (e) => { try { e.target.muted = true; } catch (x) {} }, true);" });
  await page.goto("https://www.douyin.com/video/" + __VIDEO__, { timeout: 45000, waitUntil: "domcontentloaded" });
  let detail = null;
  for (let wait = 0; wait < 15 && !detail; wait++) {
    await page.waitForTimeout(1000);
    for (const e of await page.events()) {
      if (e.method !== "Network.responseReceived" || !e.params.response.url.includes("/aweme/v1/web/aweme/detail/")) continue;
      for (let tries = 0; tries < 6 && !detail; tries++) {
        try { detail = JSON.parse((await page.cdp("Network.getResponseBody", { requestId: e.params.requestId })).body).aweme_detail; }
        catch (err) { await page.waitForTimeout(500); }
      }
    }
  }
  await page.evaluate(() => { for (const m of document.querySelectorAll("video, audio")) { try { m.pause(); } catch (e) {} } });
  if (!detail) { await save({ found: false }); }
  else if (detail.ent_video_detail?.is_ent_encrypt_video) {  // a paid video: its sound cannot be read, bought or not
    await save({ found: true, saved: null, encrypted: true, desc: detail.desc || "", duration: detail.video?.duration || 0 });
  }
  else {
    const fs = await import("node:fs/promises");
    const meta = (detail.video?.bit_rate_audio || [])[0]?.audio_meta || {};
    // Direct addresses of one file; /aweme/v1/play/ redirects and may lead to another version of it.
    const direct = (list) => (list || []).filter((u) => u && !u.includes("/play/"));
    // Only the sound is wanted, so the smallest version will do ("dash" ones have no sound in them).
    const small = [detail.video?.play_addr, ...(detail.video?.bit_rate || []).filter((b) => b.format !== "dash").map((b) => b.play_addr)]
      .filter((a) => a?.data_size > 0 && direct(a.url_list).length).sort((a, b) => a.data_size - b.data_size)[0];
    const urls = [...new Set([meta.url_list?.main_url, meta.url_list?.backup_url, meta.url_list?.fallback_url,
                              ...(meta.url_list ? [] : small?.url_list || []),
                              ...(detail.video?.play_addr?.url_list || [])].filter(Boolean))];
    let saved = null, size = 0, have = 0;
    let deadline = Date.now() + __MOST_MS__;
    const inRanges = async (list, version) => {
      // The time the file needs at a slow 100 KB/s; a very large one gets the rest in later visits.
      deadline = Math.min(deadline, Date.now() + 120000 + size / 100);
      const count = Math.ceil(size / RANGE);
      const name = `${__PARTS__}${size}-${String(version || "").replace(/[^\\w-]/g, "_").slice(0, 80)}.part`;
      const part = (n) => __DIR__ + "/" + name + n;
      const length = (n) => Math.min(size, (n + 1) * RANGE) - n * RANGE;
      const missing = [];
      const kept = new Set(await fs.readdir(__DIR__));
      for (const old of kept) {  // another version of this video, or a range cut off half-way
        if (old.startsWith(__PARTS__) && (!old.startsWith(name) || old.endsWith(".new"))) await fs.rm(__DIR__ + "/" + old, { force: true });
      }
      for (let n = 0; n < count; n++) {
        if (kept.has(name + n) && (await fs.stat(part(n))).size === length(n)) have += length(n); else missing.push(n);
      }
      let failed = false;
      const worker = async () => {
        while (missing.length && !failed && Date.now() < deadline) {
          const n = missing.shift(), start = n * RANGE, end = start + length(n) - 1;
          let ok = false;
          for (let tries = 0; tries < 4 && !ok && !failed && Date.now() < deadline; tries++) {
            try {
              // Longer each time: on a slow line (110 KB/s in all, 2026-12-31) 20 s are too short for a range.
              const timeout = Math.max(5000, Math.min(20000 * (tries + 1), deadline - Date.now()));
              const r = await page.fetch(list[tries % list.length],
                { headers: { Range: `bytes=${start}-${end}` }, saveAs: part(n) + ".new", timeout });
              // The total too: an address with another version of the file would spoil the sound unnoticed.
              ok = r.status === 206 && r.headers?.["content-range"] === `bytes ${start}-${end}/${size}`
                && (await fs.stat(part(n) + ".new")).size === length(n);
              if (ok) { await fs.rename(part(n) + ".new", part(n)); have += length(n); }
            } catch (err) { ok = false; /* try again, at the next address */ }
          }
          if (!ok) failed = true;
        }
      };
      await Promise.all([worker(), worker(), worker()]);
      if (have < size) return false;
      await fs.writeFile(__DEST__, "");
      for (let n = 0; n < count; n++) await fs.appendFile(__DEST__, await fs.readFile(part(n)));
      return true;
    };
    const audio = direct([meta.url_list?.main_url, meta.url_list?.backup_url, meta.url_list?.fallback_url]);
    if (audio.length && meta.size > 0) {
      size = meta.size;
      if (await inRanges(audio, "sound-" + (meta.file_id || ""))) saved = "audio";
    } else if (!meta.url_list && small) {
      size = small.data_size;
      if (await inRanges(direct(small.url_list), small.file_hash || small.url_key || small.uri)) saved = "video";
    }
    // No size given, or ranges refused: the whole file in one go. One connection cannot bring a
    // large one in time, so when some ranges did come the rest is left for the next visit.
    for (const url of saved || (have && size > 40 * RANGE) ? [] : urls) {
      const left = deadline - Date.now();
      if (left < 5000) break;
      try {
        const r = await page.fetch(url, { saveAs: __DEST__, timeout: Math.min(120000, left) });
        if (r.ok) { saved = url.includes("/play/") || !meta.url_list ? "video" : "audio"; break; }
      } catch (err) { /* try the next address */ }
    }
    if (saved) {
      for (const old of await fs.readdir(__DIR__)) if (old.startsWith(__PARTS__)) await fs.rm(__DIR__ + "/" + old, { force: true });
    }
    await save({ found: true, saved, unfinished: !saved && (have > 0 || deadline - Date.now() < 5000), size,
                 desc: detail.desc || "", duration: detail.video?.duration || 0 });
  }
  await page.waitForTimeout(Math.max(0, 12000 + Math.floor(Math.random() * 6000) - (Date.now() - opened)));
} finally {
  await task.finish({ keep: [] });
}
"""


def douyin_favorites(known: list[str], want: int) -> dict:
    """Favourites from the top of the list until a known id, `want` items, or the end."""
    script = _DY_FAVS.replace("__KNOWN__", json.dumps(known[:200])).replace("__WANT__", str(int(want)))
    return run(script, timeout=max(240, want // 10 * 12))


DOUYIN_VISIT_S = 400  # downloading, per visit; opening the page and closing it come on top
DOUYIN_PARTS_DAYS = 3  # ranges of an unfinished video nobody came back for


def _douyin_parts(folder: Path, video_id: str = "*") -> list[Path]:
    return list(folder.glob(f"douyin_{video_id}.*.part*"))


def drop_douyin_parts(folder: Path, video_id: str | None = None) -> None:
    """Delete the kept ranges of one video, or without an id those too old to be of use."""
    oldest = time.time() - DOUYIN_PARTS_DAYS * 86400
    for part in _douyin_parts(folder, video_id or "*"):
        try:
            if video_id or part.stat().st_mtime < oldest:
                part.unlink()
        except FileNotFoundError:
            pass


def douyin_audio(video_id: str, dest: str) -> dict:
    """One video's sound at ``dest``. ``unfinished`` means it did not fit into this visit: ``have`` of
    ``size`` bytes are kept next to ``dest``, and the next call goes on from there."""
    folder = Path(dest).parent

    def have() -> int:
        return sum(p.stat().st_size for p in _douyin_parts(folder, video_id) if p.suffix != ".new")

    drop_douyin_parts(folder)
    before = have()
    script = (_DY_AUDIO.replace("__VIDEO__", json.dumps(video_id)).replace("__DEST__", json.dumps(dest))
              .replace("__DIR__", json.dumps(str(folder))).replace("__PARTS__", json.dumps(f"douyin_{video_id}."))
              .replace("__MOST_MS__", str(DOUYIN_VISIT_S * 1000)))
    try:
        got = run(script, timeout=DOUYIN_VISIT_S + 240)
    except EgoError as exc:
        if not exc.timed_out or have() <= before:
            raise
        got = {"found": True, "saved": None, "unfinished": True}  # stopped from outside, but it got further
    return {**got, "have": have()} if got.get("unfinished") else got


def youtube_likes(limit: int = 50) -> dict:
    return run(_LIKES.replace("__LIMIT__", str(int(limit))))


def youtube_all_likes(rounds: int = 60, *, known: list[str] | tuple = (), most: int = 10**6) -> dict:
    """Every liked video the list shows (up to `rounds` loads of about 100), or from the top of
    the list until a known id or `most` videos."""
    return run(_LIKES_ALL.replace("__ROUNDS__", str(int(rounds))).replace("__KNOWN__", json.dumps(list(known)))
               .replace("__MOST__", str(int(most))), timeout=900)
