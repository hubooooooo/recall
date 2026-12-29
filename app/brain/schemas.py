"""Structured model outputs for the brain (validated by pydantic, enforced by --json-schema)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


def _drop_extras(cls, value, info):
    """Models list one entry too many now and then (9 points for 8). The first ones are what was
    asked for; rejecting the answer would pay for the whole reading again, or leave it to a weaker model."""
    limit = next(m.max_length for m in cls.model_fields[info.field_name].metadata if hasattr(m, "max_length"))
    return value[:limit] if isinstance(value, list) else value


def _drop_oldest(cls, value, info):
    """The same for a list written in time order: what is dropped is its start, not the latest news."""
    limit = next(m.max_length for m in cls.model_fields[info.field_name].metadata if hasattr(m, "max_length"))
    return value[-limit:] if isinstance(value, list) else value


class Topic(BaseModel):
    name: str = Field(max_length=20, description="细分主题名，2–10 个字")
    description: str = Field(default="", max_length=120)


class Concept(BaseModel):
    name: str = Field(max_length=40, description="最常见的叫法，有通用英文缩写时用缩写，例如 RAG")
    aliases: list[str] = Field(default_factory=list, max_length=3, description="其他叫法，例如中文全称")

    _aliases = field_validator("aliases", mode="before")(classmethod(_drop_extras))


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

    _extras = field_validator("points", "quotes", "concepts", "actions", "topics", mode="before")(classmethod(_drop_extras))

    @field_validator("concepts", mode="before")
    @classmethod
    def _plain_names(cls, value):  # phase-1 prompts (and tests) give bare names
        return [{"name": v} if isinstance(v, str) else v for v in value or []]


class PartNotes(BaseModel):
    """Notes on one part of a content too long to read in one go; the Insight is written from all of them.
    Only the Insight's prompt reads them, so the limits are looser than what the prompt asks for: one
    point too many is no reason to pay for the part again."""
    summary_zh: str = Field(max_length=1200)
    points: list[str] = Field(max_length=16)
    quotes: list[str] = Field(default_factory=list, max_length=6)
    lang: str = Field(default="", max_length=8)
    injection_seen: bool = False


class TranscriptFix(BaseModel):
    n: int = Field(description="行号")
    wrong: str = Field(description="这一行里听错的词，逐字照抄")
    right: str = Field(description="正确写法")


class TranscriptFixes(BaseModel):
    """Misheard words in one piece of a transcript. No limits here: correct.apply drops what does not fit."""
    fixes: list[TranscriptFix] = Field(default_factory=list)


class LinkJudgement(BaseModel):
    candidate: int = Field(ge=1, description="旧内容编号")
    relation: Literal["same_concept", "supports", "contradicts", "extends", "updates"]
    strength: float = Field(ge=0, le=1)
    rationale_zh: str = Field(max_length=200)


class LinkResult(BaseModel):
    links: list[LinkJudgement] = Field(default_factory=list, max_length=8)
    recall_note_zh: str = Field(default="", max_length=300)


QUOTE_MAX_CHARS = 200


class Citation(BaseModel):
    source: int = Field(ge=1, description="引用的资料编号")
    quote: str = Field(default="", max_length=QUOTE_MAX_CHARS)

    @field_validator("quote", mode="before")
    @classmethod
    def _cut_long_quote(cls, value):
        # Models overrun the limit now and then; a long quote must not void the whole answer.
        # A cut quote is still verbatim, so answer.validate can check it against its source.
        return value[:QUOTE_MAX_CHARS].rstrip() if isinstance(value, str) else value


class Answer(BaseModel):
    # The order matters: models write the fields in schema order, and after a long answer_zh they
    # sometimes closed the object without the fields behind it, on the retry too. Short fields first.
    # citations is required (an empty list is fine): an answer without it would show no sources.
    citations: list[Citation] = Field(max_length=12)
    insufficient: bool = False
    answer_zh: str = Field(max_length=4000)


class PagePoint(BaseModel):
    text: str = Field(max_length=300)
    sources: list[int] = Field(default_factory=list, max_length=8, description="用到的资料编号")

    _extras = field_validator("sources", mode="before")(classmethod(_drop_extras))


class TimelineEntry(BaseModel):
    when: str = Field(max_length=20, description="例如 2025-03")
    text: str = Field(max_length=300)
    sources: list[int] = Field(default_factory=list, max_length=8)

    _extras = field_validator("sources", mode="before")(classmethod(_drop_extras))


class TopicPage(BaseModel):
    # One list too long is by far the most common mistake here (19 months in a timeline of 12), also on
    # the retry: on 2026-12-29 19 of 54 Sonnet answers were rejected, all of them billed.
    one_liner: str = Field(max_length=200)
    consensus: list[PagePoint] = Field(default_factory=list, max_length=10)
    disputes: list[PagePoint] = Field(default_factory=list, max_length=6)
    timeline: list[TimelineEntry] = Field(default_factory=list, max_length=12)
    my_views: list[PagePoint] = Field(default_factory=list, max_length=6)
    outdated: list[PagePoint] = Field(default_factory=list, max_length=6)

    _extras = field_validator("consensus", "disputes", "my_views", "outdated", mode="before")(classmethod(_drop_extras))
    _oldest = field_validator("timeline", mode="before")(classmethod(_drop_oldest))


class Review(BaseModel):
    verdict: Literal["valid", "suspect", "unknown"]
    reason_zh: str = Field(default="", max_length=200)
    newer: Optional[int] = Field(default=None, ge=1, description="推翻或更新它的那条较新内容的编号")


# ---------------------------------------------------------------- phase 5 (design §13.6)

class DailyPick(BaseModel):
    candidate: int = Field(ge=1, description="候选关联编号")
    note_zh: str = Field(max_length=120, description="一句话说明为什么值得看")


class DailyDigest(BaseModel):
    headline: str = Field(max_length=60, description="日报标题，一句话")
    picks: list[DailyPick] = Field(default_factory=list, max_length=5)


class WeeklySummary(BaseModel):
    headline: str = Field(max_length=80)
    gains: list[PagePoint] = Field(default_factory=list, max_length=5, description="本周收获")
    changes: list[PagePoint] = Field(default_factory=list, max_length=4, description="观点变化")
    next_week: list[str] = Field(default_factory=list, max_length=3, description="下周建议")


class TopicMerge(BaseModel):
    source: int = Field(ge=1, description="并入别的主题、随后删除的主题编号")
    target: int = Field(ge=1, description="保留的主题编号")
    reason_zh: str = Field(max_length=150)


class TopicRename(BaseModel):
    topic: int = Field(ge=1)
    name: str = Field(max_length=20, description="新名称，2–10 个字")
    description: str = Field(default="", max_length=120)
    reason_zh: str = Field(max_length=150)


class TopicCleanup(BaseModel):
    merges: list[TopicMerge] = Field(default_factory=list, max_length=8)
    renames: list[TopicRename] = Field(default_factory=list, max_length=8)


class Draft(BaseModel):
    title: str = Field(max_length=80)
    body_md: str = Field(max_length=12000, description="Markdown 正文，用 [n] 标注资料编号")
