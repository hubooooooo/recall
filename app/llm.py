"""Legacy tier resolution (env → model/base/key).

``resolve_tier`` seeds the default model registry of ``app.gateway`` (the STRONG tier
Recall falls back to when the Claude CLI fails); the actual HTTP calls, fallback chain,
limits and usage records live in ``app.gateway``.
"""

from __future__ import annotations

import os
from enum import Enum
from typing import Any

from dotenv import load_dotenv

load_dotenv()


class ModelTier(str, Enum):
    """Route by task difficulty so users wait less on easy steps."""

    FAST = "fast"  # cheap / low latency
    STRONG = "strong"  # harder reasoning, longer context


# Provider presets: guessed from model id or base URL
_PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "key_env": "KIMI_API_KEY",
        "alt_key_env": "MOONSHOT_API_KEY",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "key_env": "KIMI_API_KEY",
        "alt_key_env": "MOONSHOT_API_KEY",
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
        "alt_key_env": "",
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_env": "DASHSCOPE_API_KEY",
        "alt_key_env": "",
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_env": "DASHSCOPE_API_KEY",
        "alt_key_env": "",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "key_env": "OPENAI_API_KEY",
        "alt_key_env": "",
    },
}


def guess_provider(model: str, base_url: str = "") -> str:
    mid = (model or "").lower()
    url = (base_url or "").lower()
    if "deepseek" in mid or "deepseek" in url:
        return "deepseek"
    if "qwen" in mid or "dashscope" in mid or "dashscope" in url:
        return "qwen"
    if "kimi" in mid or "moonshot" in mid or "moonshot" in url or "kimi.ai" in url:
        return "kimi"
    if "openai" in url or mid.startswith("gpt-"):
        return "openai"
    if "moonshot" in url or "kimi" in url:
        return "kimi"
    return "openai"


def _env(*names: str) -> str:
    for n in names:
        v = (os.getenv(n) or "").strip()
        if v:
            return v
    return ""


def _default_model(tier: ModelTier) -> str:
    if tier == ModelTier.FAST:
        return _env("MODEL_FAST", "OPENAI_MODEL_FAST") or "deepseek-chat"
    return _env("MODEL_STRONG", "OPENAI_MODEL_STRONG") or "kimi-k3"


def _tier_prefix(tier: ModelTier) -> str:
    return "LLM_FAST" if tier == ModelTier.FAST else "LLM_STRONG"


def resolve_tier(tier: ModelTier) -> dict[str, Any]:
    """Resolve model / base_url / api_key / provider for a tier.

    Key order: tier-specific → provider-guessed → OPENAI_API_KEY → KIMI_API_KEY.
    If this tier has no key, try the other tier when same vendor; else mock.
    """
    prefix = _tier_prefix(tier)
    other = ModelTier.STRONG if tier == ModelTier.FAST else ModelTier.FAST
    other_prefix = _tier_prefix(other)

    model = _env(f"{prefix}_MODEL") or _default_model(tier)

    # Base: LLM_*_BASE_URL → provider preset from model id → OPENAI_BASE_URL → openai
    provider_from_model = guess_provider(model, "")
    preset_from_model = _PROVIDER_PRESETS.get(provider_from_model, {})
    base = (
        _env(f"{prefix}_BASE_URL")
        or preset_from_model.get("base_url")
        or _env("OPENAI_BASE_URL")
        or "https://api.openai.com/v1"
    )
    base = base.rstrip("/")

    provider = guess_provider(model, base)
    preset = _PROVIDER_PRESETS.get(provider, {})

    tier_key = _env(f"{prefix}_API_KEY")
    provider_key = _env(preset.get("key_env", ""), preset.get("alt_key_env", ""))
    openai_key = _env("OPENAI_API_KEY")
    kimi_key = _env("KIMI_API_KEY", "MOONSHOT_API_KEY")

    # Only use OPENAI_/KIMI_ fallbacks when the tier's vendor matches —
    # never send a Kimi key to DeepSeek/Qwen (would 401 and confuse ops).
    if tier_key:
        key, source = tier_key, "tier"
    elif provider_key:
        key, source = provider_key, "provider"
    elif openai_key and provider in ("openai",):
        key, source = openai_key, "openai"
    elif kimi_key and provider == "kimi":
        key, source = kimi_key, "kimi"
    elif openai_key and provider == "kimi":
        # single-provider setups often put Moonshot key in OPENAI_API_KEY
        key, source = openai_key, "openai"
    else:
        key, source = "", "none"

    # Cross-tier fallback when same vendor
    if not key:
        other_model = _env(f"{other_prefix}_MODEL") or _default_model(other)
        other_base = (
            _env(f"{other_prefix}_BASE_URL")
            or _PROVIDER_PRESETS.get(guess_provider(other_model, ""), {}).get("base_url")
            or base
        )
        other_provider = guess_provider(other_model, other_base)
        other_preset = _PROVIDER_PRESETS.get(other_provider, {})
        other_key = _env(f"{other_prefix}_API_KEY") or _env(
            other_preset.get("key_env", ""), other_preset.get("alt_key_env", "")
        )
        if other_key and other_provider == provider:
            key = other_key
            source = f"other_tier:{other.value}"
            if not _env(f"{prefix}_BASE_URL"):
                base = str(other_base).rstrip("/")

    live = bool(key)
    return {
        "tier": tier.value,
        "model": model,
        "base_url": base,
        "provider": provider,
        "has_key": live,
        "key_source": source,
        "api_key": key,  # never expose in health; stripped in routing_config
        "mode": "live" if live else "mock",
    }
