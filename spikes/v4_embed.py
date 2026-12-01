"""V4 spike: local bge-m3 (Ollama) through the base gateway's embedding path.

Prereq: `ollama serve` running and `ollama pull bge-m3`.
Run with the project venv:  .venv/bin/python spikes/v4_embed.py

Checks: 1024-dim vectors accepted by vector_blob(), latency per call, and that
semantically close Chinese / English sentences score higher than unrelated ones.
Not production code.
"""
from __future__ import annotations

import json
import math
import os
import time

os.environ.setdefault("OLLAMA_API_KEY", "ollama")  # Ollama ignores it; the gateway requires a non-empty key.
os.environ["LLM_CONFIG_JSON"] = json.dumps({
    "models": {"ollama-bge-m3": {
        "model": "bge-m3", "protocol": "openai", "vendor": "ollama",
        "base_url": os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
        "api_key_env": "OLLAMA_API_KEY", "timeout": 30,
    }},
    "embedding_tasks": {"memory_embed": "ollama-bge-m3"},
})

from app.gateway import embeddings  # noqa: E402  (env must be set first)
from app.gateway.config import get_config  # noqa: E402

TEXTS = {
    "rag_zh": "检索增强生成先从知识库检索相关片段，再交给大模型生成答案，可以减少幻觉。",
    "rag_en": "Retrieval-augmented generation retrieves relevant passages before the LLM answers, reducing hallucinations.",
    "compound_zh": "长期主义就是相信复利，把时间花在会持续增值的事情上。",
    "cooking_zh": "红烧肉要先焯水，再用冰糖炒出糖色，小火慢炖一个小时。",
}


def cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def main():
    spec = get_config().embedding_model("memory_embed")
    print("spec:", spec.id, spec.base_url, spec.model)
    vecs, times = {}, []
    for name, text in TEXTS.items():
        t0 = time.perf_counter()
        emb = embeddings._embed_text(text)
        times.append(time.perf_counter() - t0)
        embeddings.vector_blob(emb.vector)  # raises unless 1024 finite float32 values
        vecs[name] = emb.vector
    print("dims:", len(vecs["rag_zh"]), "| first call %.2fs, later avg %.3fs" % (times[0], sum(times[1:]) / (len(times) - 1)))
    for a, b in [("rag_zh", "rag_en"), ("rag_zh", "compound_zh"), ("rag_zh", "cooking_zh")]:
        print(f"cos({a}, {b}) = {cos(vecs[a], vecs[b]):.3f}")
    t0 = time.perf_counter()
    for i in range(50):
        embeddings._embed_text(f"第 {i} 段：" + TEXTS["compound_zh"] * 6)
    print("50 chunks (~150 chars each): %.2fs total" % (time.perf_counter() - t0))


if __name__ == "__main__":
    main()
