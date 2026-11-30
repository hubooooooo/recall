// Recall second brain — vanilla JS, no build step. All content is user data from
// saved posts and AI output: it is only ever inserted as text nodes, never parsed as HTML.

const view = document.getElementById("view");
const PLATFORM = { youtube: "YouTube", bilibili: "B 站", douyin: "抖音", xiaoyuzhou: "小宇宙", x: "X", web: "网页" };
const STAGE = { queued: "排队中", fetching: "获取中", transcribing: "转写中", understanding: "理解中",
  embedding: "索引中", linking: "串联中", done: "已完成", failed: "失败", coarse: "未精读" };
const RELATION = { same_concept: "同一概念", supports: "相互印证", contradicts: "观点相反", extends: "补充延伸", updates: "有新进展" };
const RELATION_CLASS = { contradicts: "bad", updates: "warn" };

// ---------------------------------------------------------------- helpers
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function toast(message) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 3200);
}

class ApiError extends Error {
  constructor(status, detail) {
    super((detail && (detail.message || detail)) || `请求失败（${status}）`);
    this.status = status;
    this.code = detail && detail.code;
  }
}

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(`/api/brain${path}`, {
    method, credentials: "same-origin",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.detail);
  return data.data;
}

function clock(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const s = Math.floor(seconds);
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}:${mm}:${ss}` : `${Math.floor(s / 60)}:${ss}`;
}

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const days = Math.floor((Date.now() - d.getTime()) / 86400000);
  if (days < 1) return "今天";
  if (days < 2) return "昨天";
  if (days < 30) return `${days} 天前`;
  return d.toLocaleDateString("zh-CN");
}

function timeLink(item, t) {
  const url = item.canonical_url || "";
  if (t === null || t === undefined) return url;
  if (item.platform === "youtube") return `${url}&t=${Math.floor(t)}s`;
  if (item.platform === "bilibili") return `${url}${url.includes("?") ? "&" : "?"}t=${Math.floor(t)}`;
  return url;
}

function stageChip(item) {
  if (item.stage === "done") return null;
  if (item.stage === "coarse") return h("span", { class: "b-chip", title: "导入的旧收藏，目前只有标题和简介" }, "未精读");
  const cls = item.stage === "failed" ? "b-chip bad" : "b-chip busy";
  return h("span", { class: cls, title: item.error || "" }, STAGE[item.stage] || item.stage);
}

function setNav(name) {
  for (const a of document.querySelectorAll("[data-nav]")) {
    if (a.dataset.nav === name) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

function render(...nodes) {
  view.replaceChildren(...nodes.flat(Infinity).filter((n) => n !== null && n !== undefined && n !== false));
  window.scrollTo(0, 0);
}

// ---------------------------------------------------------------- shared pieces
function askBox(onAsk, placeholder = "问问你的收藏，比如：RAG 和微调有什么区别？", initial = "") {
  const input = h("input", { type: "search", placeholder, value: initial, "aria-label": "提问", enterkeyhint: "search" });
  const form = h("form", { class: "b-ask", onsubmit: (e) => { e.preventDefault(); if (input.value.trim()) onAsk(input.value.trim()); } },
    input, h("button", { class: "b-btn", type: "submit" }, "提问"));
  return form;
}

function itemCard(item) {
  const cover = item.cover_url
    ? h("img", { class: "b-cover", src: item.cover_url, alt: "", loading: "lazy", referrerpolicy: "no-referrer" })
    : null;
  return h("a", { class: "b-card", href: `#/item/${item.id}` }, cover,
    h("div", { class: "b-card-body" },
      h("p", { class: "b-title" }, item.title || item.canonical_url),
      h("div", { class: "b-meta" },
        h("span", { class: "b-chip" }, PLATFORM[item.platform] || item.platform),
        stageChip(item),
        item.outdated_status ? h("span", { class: "b-chip warn", title: item.outdated_reason || "" }, "可能已过时") : null,
        (item.topics || []).map((t) => h("span", { class: "b-chip topic" }, t.name)),
        h("span", {}, when(item.collected_at))),
      item.summary_zh ? h("p", { class: "b-summary" }, item.summary_zh) : null));
}

function topicChip(t) {
  return h("a", { class: "b-chip topic", href: `#/topic/${t.id}` }, t.name);
}

function outdatedBanner(item, newer, onValid) {
  if (!item.outdated_status) return null;
  return h("div", { class: "b-block b-note" },
    h("strong", {}, "这条可能已过时："), item.outdated_reason || "有更新的内容",
    newer ? [" 更新的内容见 ", h("a", { href: `#/item/${newer.id}` }, `《${newer.title}》`), "。"] : null,
    onValid ? h("div", { style: "margin-top:8px" }, h("button", { class: "b-btn quiet small", onclick: onValid }, "仍然有效")) : null);
}

function linkRow(link) {
  const rel = h("span", { class: `b-rel b-chip ${RELATION_CLASS[link.relation] || ""}` }, RELATION[link.relation] || link.relation);
  return h("div", { class: "b-link-row" },
    h("div", {}, h("a", { href: `#/item/${link.src.id}` }, `《${link.src.title}》`), rel,
      h("a", { href: `#/item/${link.dst.id}` }, `《${link.dst.title}》`)),
    link.rationale_zh ? h("div", { class: "b-muted" }, link.rationale_zh) : null);
}

// ---------------------------------------------------------------- views
async function home() {
  setNav("home");
  const linkInput = h("input", { class: "b-input", placeholder: "粘贴一个链接或分享文字，添加到第二大脑", "aria-label": "添加链接" });
  const add = h("form", { class: "b-ask", onsubmit: async (e) => {
    e.preventDefault();
    const text = linkInput.value.trim();
    if (!text) return;
    try {
      const data = await api("/items", { method: "POST", body: { text } });
      toast(data.created ? "已添加，正在处理" : "这条之前已经收藏过了");
      linkInput.value = "";
      home();
    } catch (err) { toast(err.message); }
  } }, linkInput, h("button", { class: "b-btn quiet", type: "submit" }, "添加"));

  const [status, list, links, map, srcs] = await Promise.all([api("/status"), api("/items?limit=20"),
    api("/links/recent?limit=8"), api("/map"), api("/sources")]);
  const broken = (srcs.sources || []).filter((s) => s.enabled && s.ever_ok && ["needs_login", "failing", "backoff"].includes(s.status));
  const hot = map.hot || [];
  const stages = status.stages || {};
  const busy = Object.entries(stages).filter(([k]) => !["done", "failed", "coarse"].includes(k)).reduce((n, [, v]) => n + v, 0);
  const depth = status.depth || {};
  const usage = status.usage_today || {};
  const stats = h("div", { class: "b-stats" },
    h("div", { class: "b-stat" }, h("b", {}, stages.done || 0), h("span", {}, "已收录")),
    h("div", { class: "b-stat" }, h("b", {}, busy), h("span", {}, "处理中")),
    depth.coarse || depth.reading
      ? h("a", { class: "b-stat", href: "#/sources", style: "color:inherit;text-decoration:none" },
          h("b", {}, (depth.coarse || 0) + (depth.reading || 0)), h("span", {}, "旧收藏未精读"))
      : h("div", { class: "b-stat" }, h("b", {}, stages.failed || 0), h("span", {}, "失败")),
    h("div", { class: "b-stat" }, h("b", {}, (usage.realtime || 0) + (usage.backlog || 0)), h("span", {}, "今日模型调用")));

  const items = list.items || [];
  let before = list.next_before_id;
  const listEl = h("div", {}, items.length ? items.map(itemCard)
    : h("div", { class: "b-empty" }, "还没有收藏。", h("br"), "在 iPhone 上用快捷指令分享链接，或在上面粘贴一个链接试试。"));
  const more = before ? h("button", { class: "b-btn quiet small b-more", onclick: async () => {
    const next = await api(`/items?limit=20&before_id=${before}`);
    listEl.append(...next.items.map(itemCard));
    before = next.next_before_id;
    if (!before) more.remove();
  } }, "加载更多") : null;

  render(
    askBox((q) => { location.hash = `#/ask?q=${encodeURIComponent(q)}`; }),
    add,
    broken.length ? h("a", { class: "b-block b-note b-alert", href: "#/sources" },
      `${broken.map((s) => s.name).join("、")}同步出了问题，点这里看原因和修复方法 →`) : null,
    stats,
    h("div", { class: "b-row", style: "justify-content:flex-end;margin-top:6px" },
      h("a", { class: "b-muted", href: "#/sources" }, "采集状态 →")),
    hot.length ? [h("div", { class: "b-section" }, h("h2", {}, "本周热门主题"), h("a", { class: "b-muted", href: "#/map" }, "知识地图 →")),
      h("div", { class: "b-meta b-hot" }, hot.map((t) => h("a", { class: "b-chip topic", href: `#/topic/${t.id}` },
        `${t.name} +${t.new_7d}`)))] : [],
    links.length ? [h("div", { class: "b-section" }, h("h2", {}, "新发现的关联")), links.map(linkRow)] : [],
    h("div", { class: "b-section" }, h("h2", {}, "最近收录"), busy ? h("span", { class: "b-muted" }, "处理中的内容会自动刷新") : null),
    listEl, more);
  if (busy) schedule(home, 8000);
}

async function itemView(id) {
  setNav("");
  const data = await api(`/items/${id}`);
  const { item, insight, topics, links, concepts = [] } = data;
  const header = h("div", {},
    h("div", { class: "b-meta" }, h("span", { class: "b-chip" }, PLATFORM[item.platform] || item.platform), stageChip(item),
      item.author ? h("span", {}, item.author) : null, item.duration_s ? h("span", {}, clock(item.duration_s)) : null,
      h("span", {}, `收藏于${when(item.collected_at)}`)),
    h("h1", {}, item.title || item.canonical_url),
    h("div", { class: "b-row" },
      h("a", { class: "b-btn quiet small", href: item.canonical_url, target: "_blank", rel: "noopener noreferrer",
        style: "display:inline-flex;align-items:center;text-decoration:none" }, "打开原文"),
      item.stage === "failed" ? h("button", { class: "b-btn small", onclick: async () => {
        await api(`/items/${id}/retry`, { method: "POST" }); toast("已重新排队"); itemView(id);
      } }, "重试") : null,
      h("button", { class: "b-btn danger small", onclick: async () => {
        if (!confirm("从第二大脑删除这条内容？摘要、转写和关联都会一起删除，不能恢复。")) return;
        await api(`/items/${id}?confirm=true`, { method: "DELETE" }); toast("已删除"); location.hash = "#/";
      } }, "删除")),
    item.stage === "failed" && item.error ? h("div", { class: "b-block b-note" }, item.error) : null,
    outdatedBanner(item, data.superseded_by, async () => {
      await api(`/items/${id}/still-valid`, { method: "POST" }); toast("已取消过时标记"); itemView(id);
    }));

  const blocks = [];
  if (insight) {
    if (insight.recall_note_zh) blocks.push(h("div", { class: "b-block b-recall" }, h("h3", {}, "你已经知道的"), insight.recall_note_zh));
    blocks.push(h("div", { class: "b-block" }, h("h3", {}, "摘要"), insight.summary_zh,
      topics.length ? h("div", { class: "b-meta", style: "margin-top:10px" }, topics.map(topicChip)) : null,
      insight.timeliness === "time_sensitive" ? h("div", { class: "b-meta", style: "margin-top:8px" },
        h("span", { class: "b-chip warn" }, "有时效性"), insight.review_after ? `建议 ${new Date(insight.review_after).toLocaleDateString("zh-CN")} 复查` : "") : null));
    if (insight.points?.length) blocks.push(h("div", { class: "b-block" }, h("h3", {}, "关键观点"), h("ul", {}, insight.points.map((p) => h("li", {}, p)))));
    if (insight.quotes?.length) blocks.push(h("div", { class: "b-block" }, h("h3", {}, "金句"), insight.quotes.map((q) => h("p", { class: "b-quote" }, q))));
    if (insight.actions?.length) blocks.push(h("div", { class: "b-block" }, h("h3", {}, "可以去做"), h("ul", {}, insight.actions.map((a) => h("li", {}, a)))));
    const names = concepts.length ? concepts : (insight.concepts || []).map((name) => ({ name }));
    if (names.length) blocks.push(h("div", { class: "b-block" }, h("h3", {}, "概念"), h("div", { class: "b-meta" },
      names.map((c) => h("span", { class: "b-chip", title: c.item_count > 1 ? `你收藏的 ${c.item_count} 条内容讲到它` : "" },
        c.item_count > 1 ? `${c.name} · ${c.item_count}` : c.name)))));
  } else if (item.stage === "coarse") {
    blocks.push(h("div", { class: "b-block" },
      "这是导入的旧收藏，目前只有标题和简介，已经能被搜到。每天会按顺序精读一批；想现在就看摘要和关联，可以立即精读。",
      h("div", { style: "margin-top:10px" }, h("button", { class: "b-btn small", onclick: async () => {
        await api(`/items/${id}/deepen`, { method: "POST" }); toast("已开始精读，几分钟后回来看"); itemView(id);
      } }, "现在精读"))));
  } else if (item.stage !== "failed") {
    blocks.push(h("div", { class: "b-block" }, `正在处理（${STAGE[item.stage] || item.stage}），完成后这里会出现摘要和关联。`));
    schedule(() => itemView(id), 6000);
  }
  if (links.length) {
    blocks.push(h("div", { class: "b-block" }, h("h3", {}, "和你以前的收藏"),
      links.map((l) => h("div", { style: "margin-bottom:10px" },
        h("span", { class: `b-chip ${RELATION_CLASS[l.relation] || ""}` }, RELATION[l.relation] || l.relation), " ",
        h("a", { href: `#/item/${l.other.id}` }, `《${l.other.title}》`),
        l.rationale_zh ? h("div", { class: "b-muted" }, l.rationale_zh) : null))));
  }
  const answerEl = h("div");
  if (item.stage === "done") {
    blocks.push(h("div", { class: "b-section" }, h("h2", {}, "针对这条提问")),
      askBox((q) => runAsk(q, answerEl, Number(id)), "比如：它的核心论证是什么？"), answerEl);
  }
  if (data.transcript?.length) {
    const source = data.transcript_source === "asr" ? "本地转写" : "平台字幕";
    blocks.push(h("details", { class: "b-block" }, h("summary", {}, `${source}（${data.transcript.length} 段）`),
      h("div", { class: "b-transcript" }, data.transcript.map((s) => h("p", {},
        h("a", { class: "b-time", href: timeLink(item, s.start), target: "_blank", rel: "noopener noreferrer" }, clock(s.start)), s.text)))));
  } else if (data.body_text) {
    blocks.push(h("details", { class: "b-block" }, h("summary", {}, "正文"), h("div", { class: "b-transcript" },
      data.body_text.split(/\n+/).map((p) => h("p", {}, p)))));
  }
  render(h("article", { class: "b-detail" }, header, blocks));
}

function answerBody(text, citations) {
  const valid = new Set(citations.map((c) => c.n));
  const paragraphs = text.split(/\n+/).filter((line) => line.trim());
  const nodes = [];
  let list = null;
  for (const line of paragraphs) {
    const bullet = /^\s*[-•*]\s+/.test(line);
    const parts = line.replace(/^\s*[-•*]\s+/, "").split(/(\[\d+\]|\*\*[^*]+\*\*)/g).map((part) => {
      const m = part.match(/^\[(\d+)\]$/);
      if (m) return valid.has(Number(m[1])) ? h("sup", {}, h("a", { href: `#cite-${m[1]}` }, m[1])) : "";
      const bold = part.match(/^\*\*([^*]+)\*\*$/);
      return bold ? h("strong", {}, bold[1]) : part;
    });
    if (bullet) {
      if (!list) { list = h("ul"); nodes.push(list); }
      list.append(h("li", {}, parts));
    } else {
      list = null;
      nodes.push(h("p", {}, parts));
    }
  }
  return nodes;
}

async function runAsk(question, target, itemId = null) {
  const status = h("div", { class: "b-status" }, "正在你的收藏里查找…");
  target.replaceChildren(status);
  let res;
  try {
    res = await fetch("/api/brain/ask", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, item_id: itemId, stream: true }) });
  } catch { status.textContent = "网络出错了，请重试"; return; }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    status.textContent = (data.detail && data.detail.message) || "回答失败";
    return;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const line = buffer.slice(0, cut).trim();
      buffer = buffer.slice(cut + 2);
      if (!line.startsWith("data: ")) continue;
      const event = JSON.parse(line.slice(6));
      if (event.type === "status") status.textContent = event.message;
      else if (event.type === "error") status.textContent = event.message;
      else if (event.type === "answer") showAnswer(event, target);
    }
  }
}

function showAnswer(answer, target) {
  const cites = answer.citations || [];
  const body = h("div", { class: "b-block b-answer" },
    answer.insufficient ? h("div", { class: "b-meta", style: "margin-bottom:8px" }, h("span", { class: "b-chip warn" }, "收藏里的资料不足")) : null,
    answerBody(answer.answer_zh || "", cites),
    cites.length ? h("ol", { class: "b-cites" }, cites.map((c) => h("li", { id: `cite-${c.n}`, value: c.n },
      h("a", { href: `#/item/${c.item_id}` }, `《${c.title}》`), " ",
      h("span", { class: "b-muted" }, `${PLATFORM[c.platform] || c.platform}${c.kind === "summary" ? " · AI 摘要" : ""}`),
      c.clock ? [" ", h("a", { class: "b-time", href: c.url, target: "_blank", rel: "noopener noreferrer" }, `▶ ${c.clock}`)] : null,
      c.outdated ? [" ", h("span", { class: "b-chip warn", title: c.outdated_reason || "" }, "可能已过时")] : null,
      c.quote ? h("div", { class: "b-quote" }, c.quote) : null))) : null);
  target.replaceChildren(body);
}

function askView(params) {
  setNav("ask");
  const q = params.get("q") || "";
  const answerEl = h("div");
  render(h("div", { class: "b-section" }, h("h2", {}, "问问你的收藏")),
    askBox((question) => {
      history.replaceState(null, "", `#/ask?q=${encodeURIComponent(question)}`);
      runAsk(question, answerEl);
    }, undefined, q),
    h("p", { class: "b-muted" }, "只根据你收藏过的内容回答，每句都标出处；收藏里没有的会直接说。"),
    answerEl);
  if (q) runAsk(q, answerEl);
}

// ---------------------------------------------------------------- knowledge map & topics
async function mapView() {
  setNav("map");
  const data = await api("/map");
  const total = data.categories.reduce((n, c) => n + c.topics.length, 0);
  const sections = data.categories.map((cat) => h("section", { class: "b-cat" },
    h("div", { class: "b-section" }, h("h2", {}, cat.name),
      h("span", { class: "b-muted" }, cat.topics.length ? `${cat.topics.length} 个主题 · ${cat.item_count} 条` : "")),
    cat.topics.length ? cat.topics.map((t) => h("a", { class: "b-topic-row", href: `#/topic/${t.id}` },
      h("div", { class: "b-topic-head" },
        h("span", { class: "b-title" }, t.name),
        h("span", { class: "b-meta" },
          t.hot ? h("span", { class: "b-chip warn" }, "在变热") : t.new ? h("span", { class: "b-chip busy" }, "新主题") : null,
          h("span", {}, `${t.item_count} 条`),
          t.new_7d ? h("span", {}, `近 7 天 +${t.new_7d}`) : null)),
      t.description ? h("div", { class: "b-muted" }, t.description) : null,
      t.concepts.length ? h("div", { class: "b-meta", style: "margin-top:6px" },
        t.concepts.map((c) => h("span", { class: "b-chip" }, c.name))) : null))
      : h("p", { class: "b-muted", style: "margin:0 0 8px" }, "还没有内容")));
  render(h("div", { class: "b-section" }, h("h2", {}, "知识地图"),
    h("span", { class: "b-muted" }, "大类 → 主题 → 概念")),
    total ? null : h("div", { class: "b-empty" }, "还没有主题。收藏几条内容后，这里会长出你的知识结构。"),
    sections);
}

function pageCites(itemIds, numberOf) {
  return itemIds.filter((id) => numberOf.has(id)).map((id) =>
    h("sup", {}, h("a", { href: `#/item/${id}` }, String(numberOf.get(id)))));
}

async function topicView(id) {
  setNav("map");
  const data = await api(`/topics/${id}`);
  const { topic, page, items } = data;
  const numberOf = new Map(items.map((item, n) => [item.id, n + 1]));
  const point = (p) => h("li", {}, p.when ? h("strong", {}, `${p.when} `) : null, p.text, pageCites(p.items || [], numberOf));
  const section = (title, points) => points?.length ? h("div", { class: "b-block b-answer" }, h("h3", {}, title),
    h("ul", {}, points.map(point))) : null;
  const done = items.filter((i) => i.stage === "done").length;
  let body;
  if (page) {
    body = [h("div", { class: "b-block b-recall" }, page.one_liner),
      section("核心观点", page.consensus), section("分歧与争议", page.disputes), section("时间线", page.timeline),
      section("我的观点", page.my_views), section("可能已过时的内容", page.outdated)];
  } else if (done < 2) {
    body = h("div", { class: "b-block b-muted" }, "这个主题目前只有一条内容，收藏到第二条时会生成主题页。");
  } else {
    body = h("div", { class: "b-block b-muted" }, "主题页正在生成，大约一分钟，完成后会自动出现。");
  }
  if (!page && data.generating) schedule(() => topicView(id), 8000);
  render(h("article", { class: "b-detail" },
    h("div", { class: "b-meta" }, data.category ? h("a", { class: "b-chip", href: "#/map" }, data.category.name) : null,
      h("span", {}, `${topic.item_count} 条内容`),
      topic.page_updated_at ? h("span", {}, `主题页更新于${when(topic.page_updated_at)}`) : null,
      data.generating && page ? h("span", { class: "b-chip busy" }, "正在更新") : null),
    h("h1", {}, topic.name),
    topic.description ? h("p", { class: "b-muted", style: "margin-top:0" }, topic.description) : null,
    body,
    h("div", { class: "b-section" }, h("h2", {}, "这个主题下的内容"),
      page && done >= 2 ? h("button", { class: "b-btn quiet small", onclick: async () => {
        await api(`/topics/${id}/refresh`, { method: "POST" }); toast("已开始重写主题页"); topicView(id);
      } }, "重写主题页") : null),
    h("ol", { class: "b-topic-items" }, items.map((item) => h("li", {}, itemCard(item)))),
    data.related.length ? [h("div", { class: "b-section" }, h("h2", {}, "相关主题")),
      h("div", { class: "b-meta" }, data.related.map(topicChip))] : null));
}

// ---------------------------------------------------------------- sources & notifications
const SOURCE_STATUS = { ok: ["正常", ""], new: ["还没运行", "busy"], needs_login: ["需要登录", "warn"],
  failing: ["出错", "bad"], backoff: ["被限流，已放慢", "warn"] };
const ERROR_KIND = { auth_expired: "登录过期", rate_limited: "被限流", schema_changed: "平台接口变了",
  network: "网络问题", unknown: "未知错误", busy: "浏览器忙" };

function at(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return `${d.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" })} ${d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}`;
}

function diagnosisBlock(d) {
  if (!d) return null;
  return h("div", { class: "b-block" }, h("h3", {}, "诊断（Claude 的分析，仅供参考，不会自动改代码）"),
    h("p", { style: "margin-top:0" }, d.cause_zh),
    d.options?.length ? h("ol", {}, d.options.map((o) => h("li", {}, o.plan_zh,
      o.pros_zh || o.cons_zh ? h("div", { class: "b-muted" }, [o.pros_zh && `好处：${o.pros_zh}`, o.cons_zh && `代价：${o.cons_zh}`].filter(Boolean).join("；")) : null))) : null,
    d.owner_action_zh ? h("p", {}, h("strong", {}, "你需要做的："), d.owner_action_zh) : null,
    d.code_changes?.length ? h("ul", { class: "b-muted" }, d.code_changes.map((c) => h("li", {}, h("code", {}, c.file), "：", c.change_zh))) : null);
}

function sourceCard(src, reload) {
  const [label, cls] = SOURCE_STATUS[src.status] || [src.status, ""];
  const last = src.runs?.[0];
  const folders = Object.entries(src.config?.folders || {});
  const needsLogin = src.status === "needs_login";
  return h("div", { class: "b-block" },
    h("div", { class: "b-topic-head" }, h("span", { class: "b-title" }, src.name),
      h("span", { class: "b-meta" }, src.enabled ? h("span", { class: `b-chip ${cls}` }, label) : h("span", { class: "b-chip" }, "已暂停"))),
    h("div", { class: "b-meta", style: "margin:6px 0 10px" },
      h("span", {}, `上次成功：${at(src.last_ok_at)}`),
      src.enabled ? h("span", {}, `下次同步：${src.next_run_at ? at(src.next_run_at) : "马上"}`) : null,
      last && last.ok ? h("span", {}, `上次看了 ${last.found} 条，新增 ${last.new} 条`) : null),
    needsLogin ? h("div", { class: "b-block b-note", style: "margin:0 0 10px" },
      src.ever_ok ? "登录过期了。" : "还没有登录这个平台。", src.login_text || "在 Mac 的终端里运行：",
      src.login_command ? h("div", { class: "b-code", style: "margin-top:6px" }, src.login_command) : null) : null,
    src.last_error && !needsLogin ? h("div", { class: "b-block b-note", style: "margin:0 0 10px" },
      `${ERROR_KIND[src.fail_kind] || "出错"}：${src.last_error}`) : null,
    diagnosisBlock(src.diagnosis),
    folders.length ? h("details", { style: "margin-bottom:10px" }, h("summary", { class: "b-muted" }, `收藏夹（${folders.length} 个）`),
      folders.map(([fid, f]) => h("label", { class: "b-row b-check" },
        h("input", { type: "checkbox", checked: f.enabled !== false, onchange: async (e) => {
          await api(`/sources/${src.id}`, { method: "PATCH", body: { folders: { [fid]: e.target.checked } } });
          toast(e.target.checked ? `会同步「${f.title}」` : `不再同步「${f.title}」`);
        } }), `${f.title}`, h("span", { class: "b-muted" }, `${f.count ?? ""} 条`)))) : null,
    src.can_import ? importBlock(src, reload) : null,
    h("div", { class: "b-row" },
      src.enabled ? h("button", { class: "b-btn small", onclick: async () => {
        await api(`/sources/${src.id}/sync`, { method: "POST" }); toast("已开始同步，稍后刷新查看"); schedule(reload, 8000);
      } }, "立即同步") : null,
      h("button", { class: "b-btn quiet small", onclick: async () => {
        await api(`/sources/${src.id}`, { method: "PATCH", body: { enabled: !src.enabled } }); reload();
      } }, src.enabled ? "暂停" : "启用")));
}

function importBlock(src, reload) {
  const d = src.depth || {};
  const waiting = (d.coarse || 0) + (d.reading || 0);
  const act = (action) => async () => {
    try { await api(`/sources/${src.id}/import`, { method: "POST", body: { action } }); reload(); }
    catch (err) { toast(err.message); }
  };
  const state = {
    "": ["还没有导入旧收藏。导入后先只存标题和简介（马上能搜到），再每天精读一批。", "导入旧收藏", "start"],
    running: [`正在导入旧收藏：已导入 ${src.imported} 条，分批进行。`, "暂停导入", "pause"],
    paused: [`导入已暂停：已导入 ${src.imported} 条。`, "继续导入", "start"],
    done: [`旧收藏已全部导入：共 ${src.imported} 条。`, null, null],
  }[src.import_status || ""] || ["", null, null];
  return h("div", { class: "b-block b-import" },
    h("div", {}, state[0]),
    waiting || d.deep ? h("div", { class: "b-muted", style: "margin-top:4px" },
      `已精读 ${d.deep || 0} 条，未精读 ${waiting} 条` + (waiting ? `，按每天 ${src.deep_per_day} 条约 ${src.days_left} 天读完` : "")) : null,
    state[1] ? h("button", { class: `b-btn small ${state[2] === "pause" ? "quiet" : ""}`, style: "margin-top:8px",
      onclick: act(state[2]) }, state[1]) : null);
}

async function sourcesView() {
  setNav("");
  const [data, notes] = await Promise.all([api("/sources"), api("/notifications?limit=15")]);
  render(h("div", { class: "b-section" }, h("h2", {}, "采集状态"),
    h("span", { class: "b-muted" }, "照常在平台上收藏，每 1–2 小时自动同步")),
    (data.sources || []).map((src) => sourceCard(src, sourcesView)),
    h("div", { class: "b-section" }, h("h2", {}, "最近的通知"), h("a", { class: "b-muted", href: "#/settings" }, "通知设置 →")),
    notes.length ? notes.map((n) => h("div", { class: "b-link-row" },
      h("div", { class: "b-topic-head" }, h("strong", {}, n.title), h("span", { class: "b-muted" }, at(n.created_at))),
      n.body ? h("div", {}, n.body) : null,
      h("div", { class: "b-muted" }, n.delivered ? `已送达 ${n.delivered} 台设备` : `没有送达${n.error ? `：${n.error}` : "（还没有开启通知的设备）"}`)))
      : h("p", { class: "b-muted" }, "还没有通知。"));
}

function urlB64ToUint8(base64) {
  const pad = "=".repeat((4 - (base64.length % 4)) % 4);
  const raw = atob((base64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

async function enablePush(box) {
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    toast(/iPhone|iPad/.test(navigator.userAgent) && !standalone ? "请先「分享 → 添加到主屏幕」，再从主屏幕打开 Recall 开启通知" : "这个浏览器不支持网页通知");
    return;
  }
  const permission = await Notification.requestPermission();
  if (permission !== "granted") { toast("没有获得通知权限，可以在系统设置里打开"); return; }
  const reg = await navigator.serviceWorker.register("/brain-sw.js", { scope: "/" }).then(() => navigator.serviceWorker.ready);
  const { public_key } = await api("/push/key");
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlB64ToUint8(public_key) });
  const json = sub.toJSON();
  const device = /iPhone/.test(navigator.userAgent) ? "iPhone" : /iPad/.test(navigator.userAgent) ? "iPad" : /Mac/.test(navigator.userAgent) ? "Mac" : "设备";
  const data = await api("/push/subscribe", { method: "POST", body: { endpoint: json.endpoint, keys: json.keys, device_name: device } });
  toast("通知已开启");
  renderPushDevices(box, data.devices);
}

function renderPushDevices(box, devices) {
  box.replaceChildren(devices.length ? h("ul", { style: "margin:8px 0 0;padding-left:20px" }, devices.map((d) =>
    h("li", {}, d.device_name, h("span", { class: "b-muted" }, ` · ${d.service} · 开启于${when(d.created_at)}`))))
    : h("p", { class: "b-muted", style: "margin:8px 0 0" }, "还没有开启通知的设备。"));
}

async function settingsView() {
  setNav("settings");
  const devices = await api("/devices");
  const tokenBox = h("div");
  const pairBox = h("div");
  const nameInput = h("input", { class: "b-input", value: "iPhone", "aria-label": "设备名称", style: "max-width:220px" });
  const categories = (await api("/topics")).categories || [];
  const catRows = categories.map((c) => {
    const input = h("input", { class: "b-input", value: c.name, maxlength: 64, "aria-label": `大类名称：${c.name}` });
    return h("form", { class: "b-ask", style: "margin:0 0 8px", onsubmit: async (e) => {
      e.preventDefault();
      try { await api(`/categories/${c.code}`, { method: "PATCH", body: { name: input.value.trim() } }); toast("已保存"); }
      catch (err) { toast(err.message); }
    } }, input, h("button", { class: "b-btn quiet small", type: "submit", style: "height:46px" }, "保存"));
  });
  const pushBox = h("div");
  api("/push/devices").then((d) => renderPushDevices(pushBox, d.devices)).catch(() => {});
  render(
    h("div", { class: "b-section" }, h("h2", {}, "通知")),
    h("div", { class: "b-block" },
      h("p", { style: "margin-top:0" }, "采集出问题时推送到手机，告诉你原因和怎么修。iPhone 上要从主屏幕打开 Recall 才能开启。"),
      h("div", { class: "b-row" },
        h("button", { class: "b-btn small", onclick: () => enablePush(pushBox).catch((err) => toast(err.message || "开启失败")) }, "在这台设备上开启通知"),
        h("button", { class: "b-btn quiet small", onclick: async () => {
          const r = await api("/push/test", { method: "POST" });
          toast(r.delivered ? `已发送到 ${r.delivered} 台设备` : `没有送达：${r.error || "还没有开启通知的设备"}`);
        } }, "发测试通知"),
        h("a", { class: "b-muted", href: "#/sources" }, "采集状态 →")),
      pushBox),
    h("div", { class: "b-section" }, h("h2", {}, "四个大类")),
    h("div", { class: "b-block" },
      h("p", { style: "margin-top:0" }, "新内容会被归到这四个大类之一，下面再自动分出细分主题。改名后，之后的整理会用新名字。"),
      catRows),
    h("div", { class: "b-section" }, h("h2", {}, "配对其他设备")),
    h("div", { class: "b-block" },
      h("p", { style: "margin-top:0" }, "生成一个 10 分钟有效的链接，在另一台设备（比如 iPhone 的 Safari）上打开，它就能看到同一个第二大脑。"),
      h("button", { class: "b-btn small", onclick: async () => {
        const data = await api("/pair-link", { method: "POST" });
        pairBox.replaceChildren(h("div", { class: "b-code" }, data.url),
          h("p", { class: "b-muted" }, "可以用隔空投送发到 iPhone。链接 10 分钟后失效，不要发给别人。"));
      } }, "生成配对链接"), pairBox),
    h("div", { class: "b-section" }, h("h2", {}, "安装快捷指令")),
    h("div", { class: "b-block" },
      h("p", { style: "margin-top:0" }, "在 iPhone 上点下面的按钮，下载后点「添加快捷指令」。以后在 B 站、小宇宙等 App 里点「分享」，选「存到 Recall」就行。不需要令牌，Tailscale 开着即可。"),
      h("a", { class: "b-btn small", href: "/api/brain/shortcut" }, "安装「存到 Recall」")),
    h("div", { class: "b-section" }, h("h2", {}, "快捷指令设备令牌（可选）")),
    h("div", { class: "b-block" },
      h("p", { style: "margin-top:0" }, "只有在不经过 Tailscale 发送时才需要。令牌只显示一次，丢了就撤销后重新生成。"),
      h("div", { class: "b-row" }, nameInput, h("button", { class: "b-btn small", onclick: async () => {
        const data = await api("/devices", { method: "POST", body: { device_name: nameInput.value.trim() || "iPhone" } });
        tokenBox.replaceChildren(h("p", {}, "新令牌（现在复制，之后不会再显示）："), h("div", { class: "b-code" }, data.token),
          h("p", { class: "b-muted" }, `收件地址：${location.origin}/api/brain/inbox`));
        settingsList(list);
      } }, "生成令牌")), tokenBox),
    h("div", { class: "b-section" }, h("h2", {}, "已授权的设备"))
  );
  const list = h("div");
  view.append(list);
  renderDevices(list, devices);
}

async function settingsList(list) { renderDevices(list, await api("/devices")); }

function renderDevices(list, devices) {
  list.replaceChildren(...(devices.length ? devices.map((d) => h("div", { class: "b-link-row b-row", style: "justify-content:space-between" },
    h("span", {}, d.device_name, h("span", { class: "b-muted" }, ` · 创建于${when(d.created_at)}${d.last_used_at ? ` · 最近使用${when(d.last_used_at)}` : ""}`)),
    h("button", { class: "b-btn danger small", onclick: async () => {
      if (!confirm(`撤销「${d.device_name}」的令牌？它将不能再发送链接。`)) return;
      await api(`/devices/${d.id}`, { method: "DELETE" });
      settingsList(list);
    } }, "撤销"))) : [h("p", { class: "b-muted" }, "还没有设备令牌。")]));
}

function notPaired(err) {
  setNav("");
  render(h("div", { class: "b-empty" },
    h("p", { style: "font-weight:600;color:var(--text)" }, err.code === "owner_not_configured" ? "还没有设置主人" : "这台设备还没有配对"),
    h("p", {}, "在电脑上运行下面的命令，用生成的链接打开 Recall："),
    h("div", { class: "b-code", style: "display:inline-block" }, "python scripts/recall_pair.py"),
    h("p", { class: "b-muted" }, "已经配对过的设备也可以在「设置 → 配对其他设备」里生成链接。")));
}

// ---------------------------------------------------------------- router
let timer = null;
function schedule(fn, ms) {
  const hash = location.hash;
  clearTimeout(timer);
  timer = setTimeout(() => { if (location.hash === hash && !document.hidden) fn().catch(() => {}); }, ms);
}

async function route() {
  clearTimeout(timer);
  const [path, query] = (location.hash.slice(1) || "/").split("?");
  const params = new URLSearchParams(query || "");
  try {
    if (path.startsWith("/item/")) await itemView(path.split("/")[2]);
    else if (path.startsWith("/topic/")) await topicView(path.split("/")[2]);
    else if (path === "/map") await mapView();
    else if (path === "/sources") await sourcesView();
    else if (path === "/ask") askView(params);
    else if (path === "/settings") await settingsView();
    else await home();
  } catch (err) {
    if (err.status === 403 || err.status === 503) notPaired(err);
    else render(h("div", { class: "b-empty" }, err.message || "出错了"));
  }
}

async function boot() {
  const pair = location.hash.match(/^#pair=([\w.\-]+)$/);
  if (pair) {
    history.replaceState(null, "", "/brain#/");
    try {
      await api("/pair", { method: "POST", body: { code: pair[1] } });
      toast("配对成功");
    } catch (err) { toast(err.message); }
  } else {
    // Renew the 30-day session cookie on every visit.
    await fetch("/api/session", { method: "POST", credentials: "same-origin" }).catch(() => {});
  }
  window.addEventListener("hashchange", route);
  // Coming back to the app (e.g. after sharing from another app on iPhone): show fresh data.
  let hiddenAt = 0;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) hiddenAt = Date.now();
    else if (Date.now() - hiddenAt > 3000 && !location.hash.startsWith("#/ask")) route();
  });
  route();
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/brain-sw.js", { scope: "/" }).catch(() => {});
}

boot();
