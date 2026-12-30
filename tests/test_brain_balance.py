"""The relay account runs out of money: every step waits for the top-up instead of failing.

2026-12-30: aihubmix answered 403 "Your account balance is insufficient" for three hours. That was
read as a wrong key, so 105 items failed and 78 transcripts were marked corrected without being so.
These tests go through the real gateway, with only the HTTP transport replaced.
"""
import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app import db
from app.brain import config, jobs, knowledge, llm
from app.brain.pipeline import correct, media, stages
from app.brain.schemas import TranscriptFixes
from app.brain.worker import Worker
from app.data_access import brain, user_scope
from app.gateway import config as gcfg, limiter, providers

NO_BALANCE = (403, '{"error":{"message":"Your account balance is insufficient. Please recharge your account","type":"x"}}')
PAYMENT_REQUIRED = (402, "Payment Required")
WRONG_KEY = (403, '{"error":{"message":"Invalid API key"}}')
TOO_MANY = (429, "slow down")
HEARD = ["今天讲 Cloud 3.5 的产言", "他说的是产言", "没有听错的一行"]
DOC = {
    "providers": {"relay": {"protocol": "openai", "base_url": "https://relay.example.test/v1",
                            "api_key_env": "RELAY_API_KEY"}},
    "models": {"big": {"provider": "relay", "model": "chat-big"}, "small": {"provider": "relay", "model": "chat-small"},
               "embed": {"provider": "relay", "model": "bge-m3"}},
    "tiers": {"fast": ["small"], "strong": ["big", "small"]},
    "embedding_tasks": {"brain_embed": "embed"},
    "task_chains": {**{task: ["big", "small"] for task in gcfg.BRAIN_TASKS}, "brain_correct": ["big"]},
}


@pytest.fixture
def relay(tmp_path, monkeypatch):
    """(owner, answers, requests): answers are served in turn, the last one for ever."""
    for name in ("RECALL_LLM_CLAUDE_CLI", "RECALL_EMBED_OLLAMA", "LLM_CONFIG_JSON", "RECALL_STT_MODEL"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "llm_models.json"
    path.write_text(json.dumps(DOC), encoding="utf-8")
    monkeypatch.setenv("LLM_CONFIG_FILE", str(path))
    monkeypatch.setenv("RELAY_API_KEY", "relay-test-key")
    monkeypatch.setattr("app.gateway.core._sleep", lambda s: None)
    gcfg.reset_config_cache()
    limiter.reset()
    answers, requests = [NO_BALANCE], []

    def handle(request):
        requests.append(request)
        status, body = answers.pop(0) if len(answers) > 1 else answers[0]
        return httpx.Response(status, text=body)
    providers.set_transport_factory(lambda: httpx.MockTransport(handle))
    db.init_db()
    uid = "u-" + uuid.uuid4().hex
    with user_scope(uid):
        brain.ensure_categories()
        yield uid, answers, requests
    providers.set_transport_factory(None)
    limiter.reset()
    gcfg.reset_config_cache()


def queued(kind, **job):
    """An item transcribed on this Mac, with one job of this kind waiting."""
    item, _ = brain.upsert_item(platform="douyin", external_id=uuid.uuid4().hex)
    brain.update_item(item["id"], title="产研访谈", lang="zh")
    brain.save_content(item["id"], transcript=[{"start": i, "end": i + 1, "text": t} for i, t in enumerate(HEARD)],
                       transcript_source=correct.LOCAL)
    brain.enqueue_job(kind, item_id=item["id"], lane="backlog", **job)
    return item["id"]


def assert_waits(item_id, since, *, minutes=(29, 41), says="余额不足"):
    item, [job] = brain.get_item(item_id), brain.item_jobs(item_id)
    assert (item["stage"], job["status"], job["attempts"]) == ("queued", "queued", 0), item["error"]
    assert says in item["error"]
    run_after = job["run_after"] if isinstance(job["run_after"], datetime) else datetime.fromisoformat(str(job["run_after"]))
    low, high = minutes
    assert timedelta(minutes=low) < run_after.replace(tzinfo=None) - since < timedelta(minutes=high)


@pytest.mark.parametrize("answer", [NO_BALANCE, (403, NO_BALANCE[1].upper()), (403, " " * 300 + NO_BALANCE[1]), PAYMENT_REQUIRED])
def test_no_balance_is_a_wait_and_costs_no_quota(relay, answer):
    _, answers, requests = relay
    answers[:] = [answer]
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_link", "s", "u", TranscriptFixes, lane="backlog")
    assert exc.value.kind == "limited"
    assert len(requests) == 2  # each model of the chain once: trying again within seconds cannot help
    assert brain.usage_for_day() == {}  # else half-hourly tries use up the day before the top-up


def test_an_answered_call_still_counts_when_the_balance_then_runs_out(relay):
    _, answers, _ = relay
    prose = (200, json.dumps({"choices": [{"message": {"content": "不是 JSON"}}]}))
    answers[:] = [prose, NO_BALANCE]
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_link", "s", "u", TranscriptFixes, lane="backlog")
    assert exc.value.kind == "limited" and brain.usage_for_day() == {"backlog": 1}


def test_a_wrong_key_is_still_a_failure(relay):
    uid, answers, _ = relay
    answers[:] = [WRONG_KEY]
    with pytest.raises(llm.BrainLLMError) as exc:
        llm.run("brain_link", "s", "u", TranscriptFixes, lane="backlog")
    assert exc.value.kind == "failed" and brain.usage_for_day() == {"backlog": 1}
    failed = [queued(kind, max_attempts=1) for kind in ("understand", "coarse", "embed")]
    Worker(uid).drain()
    assert [brain.get_item(i)["stage"] for i in failed] == ["failed"] * 3


def test_an_item_waits_and_its_transcript_stays_uncorrected(relay):
    uid, _, _ = relay
    item_id, since = queued("understand"), datetime.utcnow()
    Worker(uid).drain()
    assert_waits(item_id, since)
    content = brain.get_content(item_id)
    assert content["transcript_source"] == correct.LOCAL and [s["text"] for s in content["transcript"]] == HEARD


def test_correcting_goes_on_after_the_top_up_where_it_stopped(relay, monkeypatch):
    uid, answers, requests = relay
    monkeypatch.setattr(correct, "PIECE_CHARS", 1)  # a piece per line

    def fixes(*found):
        value = {"fixes": [{"n": n, "wrong": w, "right": r} for n, w, r in found]}
        return 200, json.dumps({"choices": [{"message": {"content": json.dumps(value)}}]})
    answers[:] = [fixes((0, "产言", "产研")), NO_BALANCE]
    item_id, since = queued("understand"), datetime.utcnow()
    Worker(uid).drain()
    assert_waits(item_id, since)
    assert brain.get_content(item_id)["transcript_source"] == correct.LOCAL and len(requests) == 2
    answers[:] = [fixes((1, "产言", "产研")), fixes()]
    [job] = brain.item_jobs(item_id)  # the same job, as its next try sees it
    correct.run(job, brain.get_item(item_id))
    content = brain.get_content(item_id)
    assert content["transcript_source"] == correct.DONE and len(requests) == 4  # the first piece is not paid for again
    assert [s["text"] for s in content["transcript"]] == ["今天讲 Cloud 3.5 的产研", "他说的是产研", HEARD[2]]


@pytest.mark.parametrize("kind", ["coarse", "embed"])
@pytest.mark.parametrize("answer, minutes, says", [
    (NO_BALANCE, (29, 41), "余额不足"), (PAYMENT_REQUIRED, (29, 41), "余额不足"), (TOO_MANY, (4, 6), "太频繁")])
def test_vectors_wait_too(relay, kind, answer, minutes, says):
    uid, answers, _ = relay
    answers[:] = [answer]
    item_id, since = queued(kind), datetime.utcnow()
    Worker(uid).drain()
    assert_waits(item_id, since, minutes=minutes, says=says)


@pytest.mark.parametrize("retry_after, seconds", [(None, 300), (20, 300), (900, 900), (86400, jobs.LIMITED_DELAY_S[1])])
def test_a_busy_vector_service_says_how_long_to_wait(monkeypatch, retry_after, seconds):
    def busy(text, task):
        raise providers.ProviderError("rate_limited", "slow down", status=429, retry_after=retry_after)
    monkeypatch.setattr(knowledge.embeddings, "embed_for_task", busy)
    with pytest.raises(jobs.Deferred) as exc:
        knowledge.embed("t")
    assert exc.value.seconds == seconds


def test_cloud_transcription_waits_too(relay, monkeypatch, tmp_path):
    monkeypatch.setenv("RECALL_STT_BASE_URL", "https://relay.example.test/v1")
    monkeypatch.setenv("RECALL_STT_API_KEY", "stt-test-key")
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"m4a")
    monkeypatch.setattr(media, "download_audio_file", lambda url, cookies=None: audio)
    monkeypatch.setattr(media, "whisper_installed", lambda: False)
    item, _ = brain.upsert_item(platform="youtube", external_id=uuid.uuid4().hex, canonical_url="https://youtu.be/a")
    with pytest.raises(jobs.Deferred, match="余额不足"):
        stages.transcribe({"item_id": item["id"], "lane": "realtime"})
    assert not audio.exists() and not any(Path(config.tmp_dir()).glob("stt_*"))
