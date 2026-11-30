"""Collector failure diagnosis (design §9.4, §13.4-5).

Runs for changed APIs and unexpected errors. Claude (no tools) sees the failure,
the *structure* of the last good and the failed responses (key names and types
only: no cookies, ids, titles or text), and the collector's source code, and
suggests causes and fixes. The suggestion is stored on the run, shown on the
sources page and pushed; nothing is changed automatically (requirements §9).
"""
from __future__ import annotations

import importlib
import inspect
import json
import logging
from datetime import timedelta
from typing import Optional

from pydantic import BaseModel, Field

from app.brain import llm, sync
from app.brain.jobs import handler
from app.data_access import brain_sync
from app.prompts import load_prompt
from app.tools.prompt_data import UNTRUSTED_DATA_RULE

log = logging.getLogger("app.brain.diagnose")
PROMPT = ("brain.diagnose", "v1")
MAX_CODE = 12000


class Fix(BaseModel):
    plan_zh: str = Field(max_length=300)
    pros_zh: str = Field(default="", max_length=200)
    cons_zh: str = Field(default="", max_length=200)


class CodeChange(BaseModel):
    file: str = Field(max_length=200)
    change_zh: str = Field(max_length=300)


class Diagnosis(BaseModel):
    cause_zh: str = Field(max_length=300)
    options: list[Fix] = Field(default_factory=list, max_length=2)
    owner_action_zh: str = Field(default="", max_length=200)
    code_changes: list[CodeChange] = Field(default_factory=list, max_length=6)
    summary_zh: str = Field(max_length=80)


def collector_code(platform: str) -> str:
    try:
        module = importlib.import_module(f"app.brain.collectors.{platform}")
        return inspect.getsource(module)[:MAX_CODE]
    except (ImportError, OSError):
        return ""


def build_request(source: dict, run: dict, last_ok: Optional[dict]) -> str:
    dump = lambda value: json.dumps(value, ensure_ascii=False)[:6000] if value else "（无）"  # noqa: E731
    return "\n".join([
        "<failure>", f"采集器：app/brain/collectors/{source['platform']}.py（{sync.describe(source)}）",
        f"类型：{run.get('error_kind')}", f"错误：{run.get('error_detail')}", "</failure>",
        "<last_ok_structure>", dump((last_ok or {}).get("sample")), "</last_ok_structure>",
        "<failed_structure>", dump(run.get("sample")), "</failed_structure>",
        "<collector_code>", collector_code(source["platform"]), "</collector_code>"])


@handler("diagnose")
def diagnose(job: dict):
    payload = job.get("payload") or {}
    run = brain_sync.get_run(int(payload.get("run_id") or 0))
    source = brain_sync.get_source(int(payload.get("source_id") or 0))
    if run is None or source is None:
        return None
    system = load_prompt(*PROMPT, untrusted_data_rule=UNTRUSTED_DATA_RULE)
    result = llm.run("brain_diagnose", system, build_request(source, run, brain_sync.last_ok_run(source["id"])),
                     Diagnosis, lane="realtime")
    found: Diagnosis = result.value
    brain_sync.set_run_diagnosis(run["id"], {**found.model_dump(), "model": result.model})
    source = brain_sync.get_source(source["id"]) or source
    if source.get("fail_kind") == run.get("error_kind") and sync.should_push(
            source, run["error_kind"], source.get("consecutive_failures") or 1, timedelta(0)):
        sync.push_failure(source, run["error_kind"], run.get("error_detail") or "", body=found.summary_zh)
    log.info("diagnosed run %s: %s", run["id"], found.summary_zh)
    return None
