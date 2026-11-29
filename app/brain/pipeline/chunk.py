"""Split transcripts and article text into retrieval chunks that keep their timestamps."""
from __future__ import annotations

import re

CJK = re.compile(r"[㐀-鿿]")


def _target(text: str) -> int:
    """~400 Chinese characters, or ~1400 characters (~250 words) of Latin text."""
    sample = text[:2000]
    return 400 if sample and len(CJK.findall(sample)) / len(sample) > 0.3 else 1400


def from_segments(segments: list[dict]) -> list[dict]:
    joined = "".join(s["text"] for s in segments)
    target = _target(joined)
    sep = "" if target == 400 else " "
    chunks, buf, start = [], [], None
    for seg in segments:
        if start is None:
            start = seg["start"]
        buf.append(seg["text"])
        if len(sep.join(buf)) >= target:
            chunks.append({"text": sep.join(buf), "t_start": start, "t_end": seg["end"]})
            buf, start = [], None
    if buf:
        tail = sep.join(buf)
        if chunks and len(tail) < target / 4:  # fold a short tail into the previous chunk
            chunks[-1]["text"] += sep + tail
            chunks[-1]["t_end"] = segments[-1]["end"]
        else:
            chunks.append({"text": tail, "t_start": start, "t_end": segments[-1]["end"]})
    return [{**c, "seq": i} for i, c in enumerate(chunks)]


def from_text(text: str) -> list[dict]:
    target = _target(text)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    chunks, buf = [], ""
    for para in paragraphs:
        while len(para) > target * 1.5:  # very long paragraph: hard split
            head, para = para[:target], para[target:]
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(head)
        buf = f"{buf}\n{para}" if buf else para
        if len(buf) >= target:
            chunks.append(buf)
            buf = ""
    if buf:
        chunks.append(buf)
    return [{"text": c, "t_start": None, "t_end": None, "seq": i} for i, c in enumerate(chunks)]
