"""Embeddings for the second brain (brain_embed) through the gateway registry and pooled transport."""
from dataclasses import dataclass
import math
import struct
from typing import Sequence

from app.gateway import providers
from app.gateway.config import get_config

DIMENSIONS = 1024


def vector_blob(vector: Sequence[float]) -> bytes:
    """Validate and encode the float32 representation consumed by sqlite-vec."""
    if len(vector) != DIMENSIONS:
        raise ValueError("Embeddings must have 1024 dimensions")
    try:
        blob = struct.pack(f"<{DIMENSIONS}f", *vector)
    except (OverflowError, TypeError, struct.error) as exc:
        raise ValueError("Embeddings must contain finite float32 values") from exc
    values = struct.unpack(f"<{DIMENSIONS}f", blob)
    if not all(math.isfinite(v) for v in values) or not any(values):
        raise ValueError("Embeddings must be finite and nonzero")
    return blob


@dataclass(frozen=True)
class Embedding:
    vector: Sequence[float]
    model: str


def embed_for_task(text: str, task: str, *, timeout: float | None = None) -> Embedding:
    """Embedding for a named task (brain_embed)."""
    return _embed_text(text, timeout=timeout, task=task)


def _embed_text(text: str, *, task: str, timeout: float | None = None) -> Embedding:
    spec = get_config().embedding_model(task)
    api_key = spec.api_key()
    if not api_key:
        raise providers.ProviderError("no_key", f"{task} is not configured")
    data = providers._post(
        spec, spec.base_url.rstrip("/") + "/embeddings",
        {"Authorization": f"Bearer {api_key}"},
        {**spec.params, "model": spec.model, "input": text, "encoding_format": "float"},
        timeout if timeout is not None else spec.timeout or 20.0,
    )
    try:
        vector = data["data"][0]["embedding"]
        dims = len(vector)
    except (KeyError, IndexError, TypeError) as exc:
        raise providers.ProviderError("server", "invalid embedding response") from exc
    try:
        vector_blob(vector)
    except ValueError as exc:
        if dims != DIMENSIONS:
            # The model itself does not match the index: say so, or the user only sees
            # "invalid response" and cannot tell they must pick a 1024-dim model (bge-m3).
            raise providers.ProviderError(
                "server",
                f"embedding dimension mismatch: model {spec.model!r} returned {dims} dimensions, "
                f"expected {DIMENSIONS} (configure a 1024-dim model such as bge-m3)",
            ) from exc
        raise providers.ProviderError("server", "invalid embedding response") from exc
    return Embedding(vector=vector, model=spec.model)
