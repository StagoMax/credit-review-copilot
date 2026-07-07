from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np

DEFAULT_RERANKER_PROVIDER = os.getenv("RERANKER_PROVIDER", "cross_encoder")
DEFAULT_RERANKER_MODEL = os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-base")
FALLBACK_RERANKER_MODELS = tuple(
    model.strip()
    for model in os.getenv("RERANKER_FALLBACK_MODELS", "cross-encoder/ms-marco-MiniLM-L2-v2").split(",")
    if model.strip()
)
RERANKER_DEVICE = os.getenv("RERANKER_DEVICE", "cpu")
RERANKER_LOCAL_ONLY = os.getenv("RERANKER_LOCAL_ONLY", "1") != "0"
RERANKER_MAX_LENGTH = int(os.getenv("RERANKER_MAX_LENGTH", "512"))


class Reranker(Protocol):
    name: str
    model_name: str
    fallback_reason: str | None

    def score(self, query: str, documents: list[dict]) -> list[float]:
        ...


class LexicalReranker:
    name = "lexical_tag"
    model_name = "metadata_overlap"

    def __init__(self, fallback_reason: str | None = None) -> None:
        self.fallback_reason = fallback_reason

    def score(self, query: str, documents: list[dict]) -> list[float]:
        terms = _terms(query)
        scores = []
        for doc in documents:
            haystack = _policy_text(doc)
            tags = set(doc.get("tags", []))
            score = sum(1.0 for term in terms if term in haystack)
            score += sum(0.8 for term in terms if term in tags)
            scores.append(score)
        return scores


class CrossEncoderReranker:
    name = "cross_encoder"

    def __init__(
        self,
        model_name: str = DEFAULT_RERANKER_MODEL,
        device: str = RERANKER_DEVICE,
        fallback_reason: str | None = None,
    ) -> None:
        from sentence_transformers import CrossEncoder

        self.model_name = model_name
        self.fallback_reason = fallback_reason
        self._model = CrossEncoder(
            model_name,
            device=device,
            local_files_only=RERANKER_LOCAL_ONLY,
            max_length=RERANKER_MAX_LENGTH,
        )

    def score(self, query: str, documents: list[dict]) -> list[float]:
        pairs = [(query, _policy_text(doc)) for doc in documents]
        if not pairs:
            return []
        values = self._model.predict(pairs)
        return np.asarray(values, dtype=float).tolist()


def _terms(query: str) -> set[str]:
    normalized = query.lower()
    terms = set(re.findall(r"[A-Za-z_]+", normalized))
    chinese = re.findall(r"[\u4e00-\u9fff]", normalized)
    terms.update(a + b for a, b in zip(chinese, chinese[1:]))
    terms.update(a + b + c for a, b, c in zip(chinese, chinese[1:], chinese[2:]))
    return terms


def _policy_text(policy: dict) -> str:
    return " ".join([
        str(policy.get("title", "")),
        str(policy.get("text", "")),
        " ".join(policy.get("tags", [])),
        " ".join(policy.get("product_scope", [])),
    ]).lower()


@lru_cache(maxsize=1)
def get_reranker() -> Reranker:
    if DEFAULT_RERANKER_PROVIDER in {"none", "lexical"}:
        return LexicalReranker()
    errors: list[str] = []
    for idx, model_name in enumerate(_candidate_models()):
        if RERANKER_LOCAL_ONLY and not _looks_like_complete_local_model(model_name):
            errors.append(f"{model_name} is not fully cached locally")
            continue
        try:
            reason = None if idx == 0 else "; ".join(errors)
            return CrossEncoderReranker(model_name, fallback_reason=reason)
        except Exception as exc:  # pragma: no cover - model availability boundary
            errors.append(f"{model_name}: {exc}")
    return LexicalReranker(fallback_reason="; ".join(errors) or "no reranker model available")


def reranker_status() -> dict:
    reranker = get_reranker()
    return {
        "provider": reranker.name,
        "model": reranker.model_name,
        "fallback_reason": reranker.fallback_reason,
        "candidate_models": list(_candidate_models()),
        "local_only": RERANKER_LOCAL_ONLY,
        "device": RERANKER_DEVICE,
        "max_length": RERANKER_MAX_LENGTH,
        "fusion": {
            "neural_weight": _neural_weight(reranker),
            "hybrid_weight": 1.0 - _neural_weight(reranker),
        },
    }


def _candidate_models() -> tuple[str, ...]:
    return tuple(dict.fromkeys((DEFAULT_RERANKER_MODEL, *FALLBACK_RERANKER_MODELS)))


def _looks_like_complete_local_model(model_name: str) -> bool:
    if Path(model_name).exists():
        root = Path(model_name)
        return (root / "model.safetensors").exists() or (root / "pytorch_model.bin").exists()
    cache_root = Path(os.getenv("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
    model_dir = cache_root / ("models--" + model_name.replace("/", "--"))
    snapshots = model_dir / "snapshots"
    if not snapshots.exists():
        return False
    for snapshot in snapshots.iterdir():
        if (snapshot / "model.safetensors").exists() or (snapshot / "pytorch_model.bin").exists():
            return True
    return False


def rerank_policies(query: str, policies: list[dict]) -> list[dict]:
    reranker = get_reranker()
    scores = reranker.score(query, policies)
    normalized_rerank = _normalize(scores)
    hybrid_scores = [float(policy.get("_hybrid_score", policy.get("_score", 0.0)) or 0.0) for policy in policies]
    normalized_hybrid = _normalize(hybrid_scores)
    neural_weight = _neural_weight(reranker)
    ranked = []
    for idx, (policy, score, norm_score, norm_hybrid) in enumerate(
        zip(policies, scores, normalized_rerank, normalized_hybrid)
    ):
        policy = dict(policy)
        policy["_rerank_score"] = float(score)
        policy["_rerank_model"] = reranker.model_name
        policy["_final_rank_score"] = neural_weight * norm_score + (1.0 - neural_weight) * norm_hybrid
        ranked.append((float(policy["_final_rank_score"]), -idx, policy))
    return [policy for _, _, policy in sorted(ranked, key=lambda item: item[:2], reverse=True)]


def _normalize(values: list[float]) -> list[float]:
    if not values:
        return []
    low = min(values)
    high = max(values)
    if high == low:
        return [1.0 for _ in values]
    return [(value - low) / (high - low) for value in values]


def _neural_weight(reranker: Reranker) -> float:
    configured = os.getenv("RERANKER_NEURAL_WEIGHT")
    if configured is not None:
        return max(0.0, min(1.0, float(configured)))
    if reranker.name != "cross_encoder":
        return 0.45
    model_name = reranker.model_name.lower()
    if any(name in model_name for name in ["bge-reranker", "gte-multilingual", "jina-reranker"]):
        return 0.65
    return 0.45
