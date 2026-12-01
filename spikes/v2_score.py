"""V2 scoring: error rate of each backend's transcript against a reference.

  python spikes/v2_score.py zh <ref.vtt> <seconds> <backend.json> [...]   # CER, Chinese characters
  python spikes/v2_score.py en <ref.vtt> <seconds> <backend.json> [...]   # WER, English words

The reference is a WebVTT subtitle file cut to the same first <seconds> as the clip.
Text is normalised (punctuation removed, case folded, digits kept) before an edit-distance
comparison. Not production code.
"""
from __future__ import annotations

import json
import re
import sys


def vtt_text(path: str, limit_s: float) -> str:
    out, keep = [], False
    seen = set()
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        m = re.match(r"(\d+):(\d+):([\d.]+) -->", line)
        if m:
            start = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
            keep = start < limit_s
            continue
        if keep and line and not line.startswith(("WEBVTT", "Kind:", "Language:")):
            line = re.sub(r"<[^>]+>", "", line)  # auto-caption word timing tags
            if line not in seen:  # auto captions repeat the previous line
                seen.add(line)
                out.append(line)
    return " ".join(out)


def tokens(text: str, lang: str) -> list[str]:
    text = text.lower()
    if lang == "zh":
        # Chinese characters one by one; latin words / numbers as whole tokens.
        return re.findall(r"[一-鿿]|[a-z0-9]+", text)
    return re.findall(r"[a-z0-9']+", text)


def edit_distance(a: list[str], b: list[str]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


if __name__ == "__main__":
    lang, ref_path, secs, *files = sys.argv[1:]
    ref = tokens(vtt_text(ref_path, float(secs)), lang)
    print(f"reference tokens: {len(ref)}")
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        hyp = tokens(d["text"], lang)
        err = edit_distance(ref, hyp) / max(1, len(ref))
        print(f"{d['backend']:<55} {'CER' if lang == 'zh' else 'WER'} {err:6.1%}  tokens {len(hyp)}")
