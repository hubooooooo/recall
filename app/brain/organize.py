"""Weekly topic clean-up suggestions (design §13.6-5).

Claude looks at one category's topics and suggests merges and renames. Nothing
changes until the owner accepts a suggestion on the weekly summary or the map;
suggestions the owner dismissed are not made again.
"""
from __future__ import annotations

import logging

from app.brain import llm
from app.brain.jobs import handler
from app.brain.schemas import TopicCleanup
from app.data_access import brain, brain_knowledge as knowledge, brain_wake as wake
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.organize")

PROMPT = ("brain.organize", "v1")
MIN_TOPICS = 3
MAX_TOPICS = 80
SAMPLES = 3


def queue() -> int:
    """One job per category with enough topics; backlog lane (not urgent)."""
    queued = 0
    for category in brain.list_categories():
        if len(knowledge.topics_in_category(category["code"])) >= MIN_TOPICS:
            brain.enqueue_job("organize", lane="backlog", payload={"category": category["code"]})
            queued += 1
    return queued


def signature(kind: str, payload: dict) -> tuple:
    if kind == "merge":
        return ("merge", payload.get("from"), payload.get("into"))
    return ("rename", payload.get("topic"), payload.get("name"))


def build_request(topics: list[dict]) -> str:
    lines = ["<topics>"]
    for n, topic in enumerate(topics, 1):
        titles = [i.get("title") or "" for i in knowledge.topic_items(topic["id"])[:SAMPLES]]
        lines.append(f"[{n}] {topic['name']}（{topic['item_count']} 条）：{topic.get('description') or ''}\n"
                     f"示例：{'；'.join(t[:40] for t in titles if t)}")
    lines.append("</topics>")
    return "\n".join(lines)


def validate(result: TopicCleanup, topics: list[dict], *, dismissed: set[tuple]) -> list[dict]:
    """Suggestions that are safe to show: valid numbers, no topic in two merges, no clashing names,
    nothing the owner already dismissed."""
    total = len(topics)
    taken: set[int] = set()
    out: list[dict] = []
    for m in result.merges:
        if not (1 <= m.source <= total and 1 <= m.target <= total) or m.source == m.target:
            continue
        source, target = topics[m.source - 1], topics[m.target - 1]
        if source["id"] in taken or target["id"] in taken:
            continue
        payload = {"from": source["id"], "into": target["id"], "from_name": source["name"], "into_name": target["name"]}
        if signature("merge", payload) in dismissed:
            continue
        taken.update((source["id"], target["id"]))
        out.append({"kind": "merge", "payload": payload, "reason": m.reason_zh})
    names = {t["name"] for t in brain.list_topics(limit=5000)}
    merged_away = {p["payload"]["from"] for p in out}
    for r in result.renames:
        if not 1 <= r.topic <= total:
            continue
        topic = topics[r.topic - 1]
        name = r.name.strip()
        if not name or name == topic["name"] or name in names or topic["id"] in merged_away:
            continue
        payload = {"topic": topic["id"], "old_name": topic["name"], "name": name, "description": r.description.strip()}
        if signature("rename", payload) in dismissed:
            continue
        names.add(name)
        out.append({"kind": "rename", "payload": payload, "reason": r.reason_zh})
    return out


@handler("organize")
def organize(job: dict):
    code = (job.get("payload") or {}).get("category") or ""
    topics = knowledge.topics_in_category(code)[:MAX_TOPICS]
    if len(topics) < MIN_TOPICS:
        return None
    system = load_prompt(*PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    result = llm.run("brain_organize", system, build_request(topics), TopicCleanup, lane=job.get("lane") or "backlog")
    dismissed = {signature(p["kind"], p.get("payload") or {}) for p in wake.list_proposals("dismissed", limit=1000)}
    suggestions = validate(result.value, topics, dismissed=dismissed)
    wake.drop_pending_proposals(code)
    for s in suggestions:
        wake.add_proposal(s["kind"], code, s["payload"], s["reason"])
    log.info("topic clean-up for %s: %d suggestion(s)", code, len(suggestions))
    return None


def apply(proposal_id: int) -> dict:
    """Carry out an accepted suggestion. Raises ValueError when it no longer applies."""
    proposal = wake.get_proposal(proposal_id)
    if proposal is None or proposal["status"] != "pending":
        raise ValueError("这条建议已经处理过了")
    payload = proposal.get("payload") or {}
    if proposal["kind"] == "merge":
        if not knowledge.merge_topics(int(payload["from"]), int(payload["into"])):
            wake.decide_proposal(proposal_id, "void")
            raise ValueError("主题已经不存在了")
        wake.decide_proposal(proposal_id, "applied")
        wake.void_proposals_for_topic(int(payload["from"]))
    else:
        from app.brain import knowledge as brain_knowledge

        name, description = payload["name"], payload.get("description") or None
        try:
            blob = brain_knowledge.embed(f"{name}：{description or ''}")
        except Exception:  # noqa: BLE001 - Ollama down: keep the old vector, the name still changes
            blob = None
        if knowledge.rename_topic(int(payload["topic"]), name, description, embedding=blob) is None:
            wake.decide_proposal(proposal_id, "void")
            raise ValueError("主题已经不存在了")
        wake.decide_proposal(proposal_id, "applied")
    return wake.get_proposal(proposal_id)


def dismiss(proposal_id: int) -> None:
    wake.decide_proposal(proposal_id, "dismissed")
