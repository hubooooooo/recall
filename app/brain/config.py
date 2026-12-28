"""Environment settings for the second brain, read at call time so tests can patch them."""
from __future__ import annotations

import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def owner_id() -> str | None:
    """The single owner of the second brain (requirements §12: only you use it)."""
    return (os.getenv("RECALL_OWNER_USER_ID") or "").strip() or None


def tailscale_login() -> str | None:
    """The owner's Tailscale login (e.g. you@gmail.com). Optional legacy path: requests that
    ``tailscale serve`` forwards from this login may use the Shortcut inbox without a device
    token. The default since the relay rework is a device token (rcl_…), which works through
    any reverse proxy and needs no Tailscale."""
    return (os.getenv("RECALL_TAILSCALE_LOGIN") or "").strip().lower() or None


def data_root() -> Path:
    """Large local files (models, temporary audio, logs, browser profile): ~/RecallData unless set.
    Inside the repository it must be data/, which git ignores."""
    return Path(os.getenv("RECALL_DATA_ROOT") or Path.home() / "RecallData").expanduser()


def tmp_dir() -> Path:
    path = data_root() / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def backup_copy_dir() -> Path | None:
    """A second place for the nightly backups, for when the data folder itself gets deleted (off when unset)."""
    path = (os.getenv("RECALL_BACKUP_COPY_DIR") or "").strip()
    return Path(path).expanduser() if path else None


def bin_path(name: str) -> str:
    """Local tools live in the data folder's bin/ (no Homebrew, see the design §1.1)."""
    candidate = data_root() / "bin" / name
    return str(candidate) if candidate.exists() else name


def whisper_model() -> Path:
    return Path(os.getenv("RECALL_WHISPER_MODEL") or data_root() / "models" / "ggml-large-v3-turbo-q5_0.bin")


def public_url() -> str:
    """This Mac's HTTPS address as the outside world sees it: a Tencent Cloud relay domain
    (https://your-domain), a tailnet name (https://mac.tailnet.ts.net) or any other reverse
    proxy front. Used in pairing links and the Shortcut's inbox URL."""
    return (os.getenv("RECALL_PUBLIC_URL") or "").rstrip("/")


def daily_quota(lane: str) -> int:
    """Model calls per local day: realtime (new shares) and backlog (old favourites)."""
    return _int("RECALL_QUOTA_REALTIME", 300) if lane == "realtime" else _int("RECALL_QUOTA_BACKLOG", 200)


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def topic_merge_distance() -> float:
    """A new topic joins an existing one in its category within this cosine distance (bge-m3).

    Calibrated 2026-11-30: synonyms (长期主义 / 长期思维, 检索增强生成 / RAG) measure 0.15–0.21,
    related but distinct topics (大模型底层原理 / 大语言模型局限) 0.33 and more."""
    return _float("RECALL_TOPIC_MERGE_DISTANCE", 0.22)


def concept_merge_distance() -> float:
    """A new concept becomes an alias of an existing one within this cosine distance.

    Kept tight: GPT / ChatGPT measure 0.29 and must stay apart; abbreviations and full names
    (RAG / 检索增强生成: 0.70) are matched through the aliases the model gives, not vectors."""
    return _float("RECALL_CONCEPT_MERGE_DISTANCE", 0.15)


# The distances below, like the two above and pipeline.stages.link_threshold, are calibrated for
# bge-m3. Another embedding model spreads its distances differently and needs its own values:
# docs/llm-gateway.md lists the ones measured for text-embedding-3-small.

def topic_match_distance() -> float:
    """A question this close to a topic vector pulls in that topic's items.

    Calibrated 2026-11-30: questions about a topic measure 0.30–0.37, unrelated topics 0.42 and more."""
    return _float("RECALL_TOPIC_MATCH_DISTANCE", 0.40)


def deep_question_distance() -> float:
    """Old favourites this close to a recent question are deep-read before the others."""
    return _float("RECALL_DEEP_QUESTION_DISTANCE", 0.45)


def trail_distances() -> tuple[float, float, float]:
    """(near, pair_near, pair_second): how close an item that was not deep-read must be to a
    topic's deep-read items to hang on its trail (see trails.hangs_on)."""
    return (_float("RECALL_TRAIL_NEAR", 0.30), _float("RECALL_TRAIL_PAIR_NEAR", 0.35),
            _float("RECALL_TRAIL_PAIR_SECOND", 0.40))


def deep_reads_per_day() -> int:
    """Old favourites deep-read per day (design §13.5; agreed 60 on 2026-11-30)."""
    return _int("RECALL_DEEP_PER_DAY", 60)


def deep_reads_transcribe() -> bool:
    """Whether the daily batch also transcribes old favourites without subtitles (off: they wait, marked)."""
    return _int("RECALL_DEEP_TRANSCRIBE", 0) == 1


def deep_transcribe_max_s() -> int | None:
    """The longest recording the daily batch transcribes; longer ones wait until they are asked for.
    A few long ones hold most of the hours (2026-12-28: 66 of 302 waiting items, 180 of 255 h)."""
    minutes = _int("RECALL_DEEP_TRANSCRIBE_MAX_MINUTES", 60)
    return minutes * 60 if minutes > 0 else None


def batch_transcribes(duration_s: int | None) -> bool:
    """Whether the daily batch transcribes a recording of this length (unknown: yes)."""
    limit = deep_transcribe_max_s()
    return deep_reads_transcribe() and (limit is None or (duration_s or 0) <= limit)


def topic_pages_per_night() -> int:
    return _int("RECALL_TOPIC_PAGES_PER_NIGHT", 40)


def worker_poll_s() -> float:
    return float(os.getenv("RECALL_WORKER_POLL_S") or 2.0)


def concurrency(kind: str) -> int:
    """Parallel jobs per stage: transcription is CPU/GPU bound, model calls are quota bound."""
    defaults = {"fetch": 2, "transcribe": 1, "understand": 2, "embed": 2, "link": 2, "topic_page": 1, "review": 1,
                "backfill": 1, "sync": 1, "diagnose": 1, "import": 1, "coarse": 2,
                "digest": 1, "remind": 1, "organize": 1, "output": 2}
    return _int(f"RECALL_CONCURRENCY_{kind.upper()}", defaults.get(kind, 1))
