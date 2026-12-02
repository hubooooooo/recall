"""Daily new-link digest and weekly summary (requirements §8, design §13.6-3/4).

Both run as the ``digest`` job in the realtime lane: they are the fixed daily and
weekly cost (requirements §10.2) and must not wait for the backlog lane. If the
model is missing, out of quota or failing, the digest still goes out, built from
the scores and statistics alone.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.brain import llm, notify
from app.brain.jobs import handler
from app.brain.schemas import DailyDigest, WeeklySummary
from app.brain.topics import PLATFORMS, _date, _source_block
from app.data_access import brain, brain_knowledge as knowledge, brain_wake as wake, current_user
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.digest")

DAILY_PROMPT = ("brain.digest", "v1")
WEEKLY_PROMPT = ("brain.weekly", "v1")
LOOKBACK = timedelta(days=3)       # a daily digest considers links of the last three days at most
CANDIDATES = 12
FALLBACK_PICKS = 3
RELATION_WEIGHT = {"contradicts": 1.0, "updates": 0.9, "extends": 0.7, "supports": 0.6, "same_concept": 0.4}
RELATION_ZH = {"contradicts": "观点矛盾", "updates": "更新了旧内容", "extends": "延伸", "supports": "互相支持",
               "same_concept": "讲同一个概念"}
MAX_ATTEMPTS = 6  # a busy or failing model is retried with backoff (about half an hour) before the fallback
WEEKLY_SOURCES = 40
WEEKLY_DETAILED = 25


def _now() -> datetime:
    return datetime.now(timezone.utc)


def period_key(kind: str, when: datetime | None = None) -> str:
    local = (when or _now()).astimezone()
    if kind == "weekly":
        year, week, _ = local.isocalendar()
        return f"{year}-W{week:02d}"
    return f"{local:%Y-%m-%d}"


def _brief(item: dict) -> dict:
    saved = item.get("collected_at")
    return {"id": item["id"], "title": item.get("title") or item.get("canonical_url") or "", "platform": item.get("platform"),
            "origin": item.get("origin"), "collected_at": saved.isoformat() if isinstance(saved, datetime) else saved,
            "outdated": bool(item.get("outdated_status"))}


# ---------------------------------------------------------------- daily

def score(link: dict, src: dict, dst: dict) -> float:
    """How worth showing a link is, before any model call (design §13.6-3)."""
    value = RELATION_WEIGHT.get(link.get("relation"), 0.3) * 0.6 + float(link.get("strength") or 0) * 0.4
    if src.get("platform") != dst.get("platform"):
        value += 0.15
    a, b = src.get("collected_at"), dst.get("collected_at")
    if a and b and abs(a - b) >= timedelta(days=90):
        value += 0.1
    if "my_view" in (src.get("origin"), dst.get("origin")):
        value += 0.1
    return round(value, 4)


def rank_links(links: list[dict], items: dict[int, dict]) -> list[dict]:
    scored = [{**l, "score": score(l, items[l["src_item_id"]], items[l["dst_item_id"]])}
              for l in links if l["src_item_id"] in items and l["dst_item_id"] in items]
    return sorted(scored, key=lambda l: (-l["score"], -l["id"]))


def _candidate_block(n: int, link: dict, items: dict[int, dict], insights: dict[int, dict]) -> str:
    def side(item: dict) -> str:
        mine = "，我的观点" if item.get("origin") == "my_view" else ""
        summary = ((insights.get(item["id"]) or {}).get("summary_zh") or "")[:120]
        return (f"《{item.get('title') or item.get('canonical_url')}》（{PLATFORMS.get(item['platform'], item['platform'])}，"
                f"收藏于 {_date(item.get('collected_at'))}{mine}）：{summary}")
    src, dst = items[link["src_item_id"]], items[link["dst_item_id"]]
    return (f"[{n}] {RELATION_ZH.get(link['relation'], link['relation'])}\n新：{side(src)}\n旧：{side(dst)}\n"
            f"理由：{link.get('rationale_zh') or ''}")


def _pick(link: dict, items: dict[int, dict], note: str) -> dict:
    return {"link_id": link["id"], "relation": link["relation"], "note": note or link.get("rationale_zh") or "",
            "rationale": link.get("rationale_zh") or "", "src": _brief(items[link["src_item_id"]]),
            "dst": _brief(items[link["dst_item_id"]])}


def _give_up(exc: llm.BrainLLMError, retry: bool) -> None:
    """Fall back to the model-free digest, unless the failure is passing: a busy model is always
    waited for (the job is deferred), other failures only while the job has attempts left."""
    if exc.kind in ("busy", "limited") or (retry and exc.kind == "failed"):
        raise exc
    log.info("digest without a model: %s", exc)


def build_daily(*, now: datetime | None = None, user_id: str | None = None, retry: bool = False) -> dict | None:
    """The day's digest payload, or None when there is no new link."""
    now = now or _now()
    links = wake.undigested_links(since=now - LOOKBACK)
    if not links:
        return None
    items = brain.get_items({l["src_item_id"] for l in links} | {l["dst_item_id"] for l in links})
    ranked = rank_links(links, items)[:CANDIDATES]
    headline, picks, model = "", [], ""
    if ranked:
        insights = brain.get_insights(items)
        text = "\n\n".join(_candidate_block(n, l, items, insights) for n, l in enumerate(ranked, 1))
        try:
            system = load_prompt(*DAILY_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
            result = llm.run("brain_digest", system, f"<candidates>\n{text}\n</candidates>", DailyDigest, lane="realtime")
            seen = set()
            for p in result.value.picks:
                if 1 <= p.candidate <= len(ranked) and p.candidate not in seen:
                    seen.add(p.candidate)
                    picks.append(_pick(ranked[p.candidate - 1], items, p.note_zh))
            headline, model = result.value.headline, result.model
        except llm.BrainLLMError as exc:
            _give_up(exc, retry)
        if not picks:  # no model, or it picked nothing valid: the best-scored links
            picks = [_pick(l, items, "") for l in ranked[:FALLBACK_PICKS]]
            headline = ""
    if user_id:
        from app.agent.harness.guardrails import guard_text

        headline = guard_text(headline, user_id=user_id, where="brain_digest") if headline else ""
        for p in picks:
            p["note"] = guard_text(p["note"], user_id=user_id, where="brain_digest")
    headline = headline or f"今天发现 {len(links)} 条新关联"
    return {"headline": headline, "picks": picks, "candidates": len(links), "model": model,
            "link_ids": [l["id"] for l in links]}


def daily(*, period: str, push: bool, now: datetime | None = None, retry: bool = False) -> dict | None:
    payload = build_daily(now=now, user_id=current_user(), retry=retry)
    if payload is None:
        if not push:  # asked for on the page: say so instead of showing nothing
            return wake.save_digest("daily", period, "今天还没有新关联", {"headline": "今天还没有新关联", "picks": []})
        log.info("daily digest %s: no new links, nothing sent", period)
        return None
    link_ids = payload.pop("link_ids")
    digest = wake.save_digest("daily", period, payload["headline"], payload)
    wake.mark_links_digested(link_ids, when=now)
    if push:
        first = payload["picks"][0] if payload["picks"] else None
        body = f"《{first['src']['title']}》和《{first['dst']['title']}》：{first['note']}" if first else ""
        notify.send("daily_digest", f"今日新关联：{payload['headline']}", body[:200], url=f"/brain#/digest/{digest['id']}")
    return digest


# ---------------------------------------------------------------- weekly

def weekly_stats(since: datetime, until: datetime) -> dict:
    saved = wake.items_saved_between(since, until)
    read = wake.items_read_between(since, until)
    by_platform: dict[str, int] = {}
    for item in saved:
        by_platform[item["platform"]] = by_platform.get(item["platform"], 0) + 1
    categories = {c["code"]: c["name"] for c in brain.list_categories()}
    by_category: dict[str, int] = {}
    for item in read:
        name = categories.get(item.get("category_code") or "", "")
        if name:
            by_category[name] = by_category.get(name, 0) + 1
    links = wake.links_between(since, until)
    relations: dict[str, int] = {}
    for l in links:
        relations[l["relation"]] = relations.get(l["relation"], 0) + 1
    return {
        "saved": len(saved), "by_platform": by_platform, "by_category": by_category,
        "read": len(read), "deep_read_imports": sum(1 for i in read if i.get("via") == "import"),
        "my_views": sum(1 for i in saved if i.get("origin") == "my_view"),
        "links": len(links), "relations": relations,
        "outdated": len(wake.outdated_between(since, until)),
        "actions": wake.action_counts(since=since),
        "hot": [{"id": t["id"], "name": t["name"], "new_7d": t["new_7d"]} for t in knowledge.hot_topics(now=until)],
    }


def _weekly_sources(since: datetime, until: datetime) -> tuple[list[dict], list[dict], list[dict]]:
    """Items to write from (this week's saves first, my views, then deep-read imports), and the
    contradict / update links and outdated marks of the week."""
    read = wake.items_read_between(since, until)
    order = sorted(read, key=lambda i: (i.get("via") == "import", i.get("origin") != "my_view"))
    changes = wake.links_between(since, until, relations=("contradicts", "updates"))[:12]
    outdated = wake.outdated_between(since, until)[:8]
    chosen = {i["id"]: i for i in order[:WEEKLY_SOURCES]}
    extra = brain.get_items({l["src_item_id"] for l in changes} | {l["dst_item_id"] for l in changes}
                            | {i["id"] for i in outdated} | {i["superseded_by"] for i in outdated if i.get("superseded_by")})
    for item_id, item in extra.items():
        chosen.setdefault(item_id, item)
    return list(chosen.values()), changes, outdated


def build_weekly(*, now: datetime | None = None, user_id: str | None = None, retry: bool = False) -> dict | None:
    until = now or _now()
    since = until - timedelta(days=7)
    stats = weekly_stats(since, until)
    done = stats["actions"].get("done", 0) + stats["actions"].get("dropped", 0)
    if not (stats["saved"] or stats["read"] or stats["links"] or done):
        return None
    items, changes, outdated = _weekly_sources(since, until)
    order = [i["id"] for i in items]
    number_of = {item_id: n for n, item_id in enumerate(order, 1)}
    insights = brain.get_insights(order)
    gains: list[dict] = []
    shifts: list[dict] = []
    next_week: list[str] = []
    headline, model = "", ""
    if items:
        blocks = [_source_block(number_of[i["id"]], i, insights.get(i["id"]) or {}, detailed=n < WEEKLY_DETAILED)
                  for n, i in enumerate(items)]
        change_lines = [f"[{number_of[l['src_item_id']]}] {RELATION_ZH.get(l['relation'])} [{number_of[l['dst_item_id']]}]："
                        f"{l.get('rationale_zh') or ''}" for l in changes
                        if l["src_item_id"] in number_of and l["dst_item_id"] in number_of]
        change_lines += [f"[{number_of[i['id']]}] 被标为可能过时：{i.get('outdated_reason') or ''}"
                         for i in outdated if i["id"] in number_of]
        stat_lines = [f"本周新收藏 {stats['saved']} 条，读完 {stats['read']} 条（其中旧收藏精读 {stats['deep_read_imports']} 条），"
                      f"发现关联 {stats['links']} 条",
                      "热门主题：" + "、".join(f"{t['name']}（+{t['new_7d']}）" for t in stats["hot"]),
                      f"行动：完成 {stats['actions'].get('done', 0)} 件，不做 {stats['actions'].get('dropped', 0)} 件，"
                      f"还有 {stats['actions'].get('open', 0)} 件没做"]
        user = "\n".join(["<stats>", *stat_lines, "</stats>", "<source>", "\n\n".join(blocks), "</source>",
                          "<changes>", "\n".join(change_lines) or "（本周没有）", "</changes>"])
        try:
            system = load_prompt(*WEEKLY_PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
            result = llm.run("brain_weekly", system, user, WeeklySummary, lane="realtime")
            value: WeeklySummary = result.value

            def points(section) -> list[dict]:
                out = []
                for p in section:
                    ids = list(dict.fromkeys(order[n - 1] for n in p.sources if 1 <= n <= len(order)))
                    if ids:
                        out.append({"text": p.text, "items": ids})
                return out
            gains, shifts, next_week = points(value.gains), points(value.changes), list(value.next_week)
            headline, model = value.headline, result.model
        except llm.BrainLLMError as exc:
            _give_up(exc, retry)
        if not gains:  # statistics only, plus what was read
            gains = [{"text": (insights.get(i["id"]) or {}).get("summary_zh", "")[:120] or i.get("title") or "",
                      "items": [i["id"]]} for i in items[:5] if i.get("stage") == "done"]
    if user_id:
        from app.agent.harness.guardrails import guard_text

        def guard(text: str) -> str:
            return guard_text(text, user_id=user_id, where="brain_weekly") if text else ""
        headline = guard(headline)
        for p in gains + shifts:
            p["text"] = guard(p["text"])
        next_week = [guard(t) for t in next_week]
    headline = headline or f"本周收藏 {stats['saved']} 条，读完 {stats['read']} 条"
    cited = {i for p in gains + shifts for i in p["items"]}
    return {"headline": headline, "stats": stats, "gains": gains, "changes": shifts, "next_week": next_week,
            "items": {str(i["id"]): _brief(i) for i in items if i["id"] in cited}, "model": model,
            "since": since.isoformat(), "until": until.isoformat()}


def weekly(*, period: str, push: bool, now: datetime | None = None, retry: bool = False) -> dict | None:
    payload = build_weekly(now=now, user_id=current_user(), retry=retry)
    if payload is None:
        if not push:
            return wake.save_digest("weekly", period, "本周没有新内容", {"headline": "本周没有新内容", "gains": []})
        log.info("weekly summary %s: nothing new this week, nothing sent", period)
        return None
    digest = wake.save_digest("weekly", period, payload["headline"], payload)
    from app.brain import organize
    organize.queue()
    if push:
        stats = payload["stats"]
        body = f"新收藏 {stats['saved']} 条，读完 {stats['read']} 条，新关联 {stats['links']} 条"
        notify.send("weekly_digest", f"本周总结：{payload['headline']}", body, url=f"/brain#/digest/{digest['id']}")
    return digest


@handler("digest")
def digest_job(job: dict):
    payload = job.get("payload") or {}
    kind = payload.get("kind") or "daily"
    period = payload.get("period") or period_key(kind)
    push = not payload.get("manual")
    retry = int(job.get("attempts") or 1) < int(job.get("max_attempts") or 1)
    if kind == "weekly":
        weekly(period=period, push=push, retry=retry)
    else:
        daily(period=period, push=push, retry=retry)
    return None
