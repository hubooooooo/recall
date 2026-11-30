"""Structured model outputs for the brain (validated by pydantic, enforced by --json-schema)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class Topic(BaseModel):
    name: str = Field(max_length=20, description="细分主题名，2–10 个字")
    description: str = Field(default="", max_length=120)


class Concept(BaseModel):
    name: str = Field(max_length=40, description="最常见的叫法，有通用英文缩写时用缩写，例如 RAG")
    aliases: list[str] = Field(default_factory=list, max_length=3, description="其他叫法，例如中文全称")


class Insight(BaseModel):
    summary_zh: str = Field(max_length=600)
    points: list[str] = Field(max_length=8)
    quotes: list[str] = Field(default_factory=list, max_length=3)
    concepts: list[Concept] = Field(default_factory=list, max_length=8)
    actions: list[str] = Field(default_factory=list, max_length=3)
    category: Literal["ai", "life", "growth", "edu"]
    topics: list[Topic] = Field(min_length=1, max_length=3)
    timeliness: Literal["evergreen", "time_sensitive"] = "evergreen"
    review_after_days: Optional[int] = Field(default=None, ge=7, le=730)
    lang: str = Field(default="", max_length=8)
    injection_seen: bool = False

    @field_validator("concepts", mode="before")
    @classmethod
    def _plain_names(cls, value):  # phase-1 prompts (and tests) give bare names
        return [{"name": v} if isinstance(v, str) else v for v in value or []]


class LinkJudgement(BaseModel):
    candidate: int = Field(ge=1, description="旧内容编号")
    relation: Literal["same_concept", "supports", "contradicts", "extends", "updates"]
    strength: float = Field(ge=0, le=1)
    rationale_zh: str = Field(max_length=200)


class LinkResult(BaseModel):
    links: list[LinkJudgement] = Field(default_factory=list, max_length=8)
    recall_note_zh: str = Field(default="", max_length=300)


class Citation(BaseModel):
    source: int = Field(ge=1, description="引用的资料编号")
    quote: str = Field(default="", max_length=200)


class Answer(BaseModel):
    answer_zh: str = Field(max_length=4000)
    citations: list[Citation] = Field(default_factory=list, max_length=12)
    insufficient: bool = False


class PagePoint(BaseModel):
    text: str = Field(max_length=300)
    sources: list[int] = Field(default_factory=list, max_length=8, description="用到的资料编号")


class TimelineEntry(BaseModel):
    when: str = Field(max_length=20, description="例如 2025-03")
    text: str = Field(max_length=300)
    sources: list[int] = Field(default_factory=list, max_length=8)


class TopicPage(BaseModel):
    one_liner: str = Field(max_length=200)
    consensus: list[PagePoint] = Field(default_factory=list, max_length=10)
    disputes: list[PagePoint] = Field(default_factory=list, max_length=6)
    timeline: list[TimelineEntry] = Field(default_factory=list, max_length=12)
    my_views: list[PagePoint] = Field(default_factory=list, max_length=6)
    outdated: list[PagePoint] = Field(default_factory=list, max_length=6)


class Review(BaseModel):
    verdict: Literal["valid", "suspect", "unknown"]
    reason_zh: str = Field(default="", max_length=200)
    newer: Optional[int] = Field(default=None, ge=1, description="推翻或更新它的那条较新内容的编号")
