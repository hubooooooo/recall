"""Structured model outputs for the brain (validated by pydantic, enforced by --json-schema)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class Topic(BaseModel):
    name: str = Field(max_length=20, description="细分主题名，2–10 个字")
    description: str = Field(default="", max_length=120)


class Insight(BaseModel):
    summary_zh: str = Field(max_length=600)
    points: list[str] = Field(max_length=8)
    quotes: list[str] = Field(default_factory=list, max_length=3)
    concepts: list[str] = Field(default_factory=list, max_length=8)
    actions: list[str] = Field(default_factory=list, max_length=3)
    category: Literal["ai", "life", "work", "other"]
    topics: list[Topic] = Field(min_length=1, max_length=3)
    timeliness: Literal["evergreen", "time_sensitive"] = "evergreen"
    review_after_days: Optional[int] = Field(default=None, ge=7, le=730)
    lang: str = Field(default="", max_length=8)
    injection_seen: bool = False


class LinkJudgement(BaseModel):
    candidate: int = Field(ge=1, description="旧内容编号")
    relation: Literal["same_concept", "supports", "contradicts", "extends", "updates"]
    strength: float = Field(ge=0, le=1)
    rationale_zh: str = Field(max_length=200)


class LinkResult(BaseModel):
    links: list[LinkJudgement] = Field(default_factory=list, max_length=8)
    recall_note_zh: str = Field(default="", max_length=200)


class Citation(BaseModel):
    source: int = Field(ge=1, description="引用的资料编号")
    quote: str = Field(default="", max_length=200)


class Answer(BaseModel):
    answer_zh: str = Field(max_length=4000)
    citations: list[Citation] = Field(default_factory=list, max_length=12)
    insufficient: bool = False
