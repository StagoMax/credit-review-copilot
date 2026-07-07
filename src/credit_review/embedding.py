from __future__ import annotations

import hashlib
import math
import os
import re
from functools import lru_cache
from typing import Protocol

import numpy as np

HASH_EMBEDDING_DIM = 384
DEFAULT_EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")
DEFAULT_EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "sentence_transformers")
EMBEDDING_DEVICE = os.getenv("EMBEDDING_DEVICE", "cpu")
EMBEDDING_LOCAL_ONLY = os.getenv("EMBEDDING_LOCAL_ONLY", "1") != "0"


class EmbeddingProvider(Protocol):
    name: str
    model_name: str
    dimension: int
    fallback_reason: str | None

    def encode(self, texts: list[str]) -> list[list[float]]:
        ...


class HashEmbeddingProvider:
    name = "hash"
    model_name = "deterministic_hash_char_ngram"
    dimension = HASH_EMBEDDING_DIM

    def __init__(self, fallback_reason: str | None = None) -> None:
        self.fallback_reason = fallback_reason

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [_hash_embed(text, dim=self.dimension) for text in texts]


class SentenceTransformersProvider:
    name = "sentence_transformers"

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL, device: str = EMBEDDING_DEVICE) -> None:
        from sentence_transformers import SentenceTransformer

        self.model_name = model_name
        self.fallback_reason = None
        self._model = SentenceTransformer(model_name, device=device, local_files_only=EMBEDDING_LOCAL_ONLY)
        probe = self._model.encode(["dimension probe"], normalize_embeddings=True)
        self.dimension = int(probe.shape[1])

    def encode(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=True, batch_size=32)
        return np.asarray(vectors, dtype=np.float32).tolist()


def _tokens(text: str) -> list[str]:
    normalized = text.lower()
    latin = re.findall(r"[a-z0-9_]+", normalized)
    chinese = re.findall(r"[\u4e00-\u9fff]", normalized)
    bigrams = [a + b for a, b in zip(chinese, chinese[1:])]
    trigrams = [a + b + c for a, b, c in zip(chinese, chinese[1:], chinese[2:])]
    return latin + chinese + bigrams + trigrams


def _hash_embed(text: str, dim: int = HASH_EMBEDDING_DIM) -> list[float]:
    vector = [0.0] * dim
    for token in _tokens(text):
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[bucket] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


@lru_cache(maxsize=1)
def get_embedding_provider() -> EmbeddingProvider:
    if DEFAULT_EMBEDDING_PROVIDER == "hash":
        return HashEmbeddingProvider()
    try:
        return SentenceTransformersProvider(DEFAULT_EMBEDDING_MODEL)
    except Exception as exc:  # pragma: no cover - model availability boundary
        return HashEmbeddingProvider(fallback_reason=str(exc))


def embedding_status() -> dict:
    provider = get_embedding_provider()
    return {
        "provider": provider.name,
        "model": provider.model_name,
        "dimension": provider.dimension,
        "fallback_reason": provider.fallback_reason,
    }


def policy_chunk_text(policy: dict) -> str:
    fields = [
        str(policy.get("policy_id", "")),
        str(policy.get("source_id", "")),
        str(policy.get("source", "")),
        str(policy.get("title", "")),
        str(policy.get("text", "")),
        " ".join(policy.get("tags", [])),
        " ".join(policy.get("product_scope", [])),
    ]
    return "\n".join(fields)


def embed_text(text: str) -> list[float]:
    return get_embedding_provider().encode([text])[0]


def embed_texts(texts: list[str]) -> list[list[float]]:
    return get_embedding_provider().encode(texts)


def embed_policy_chunk(policy: dict) -> list[float]:
    return embed_text(policy_chunk_text(policy))
