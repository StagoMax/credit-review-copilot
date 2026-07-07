from __future__ import annotations

import pytest

from credit_review.milvus_store import DEFAULT_COLLECTION, build_milvus_index, milvus_status, search_milvus
from credit_review.policies import retrieve_policies
from credit_review.reranker import reranker_status


def test_milvus_status_shape():
    status = milvus_status()
    assert status["uri"]
    assert status["collection"] == DEFAULT_COLLECTION
    assert "connected" in status
    assert "message" in status


def test_real_cross_encoder_reranker_is_available():
    status = reranker_status()
    assert status["provider"] == "cross_encoder"
    assert status["model"] in {
        "BAAI/bge-reranker-base",
        "cross-encoder/ms-marco-MiniLM-L2-v2",
    }


def test_milvus_index_and_search_when_service_available():
    status = milvus_status()
    if not status["connected"]:
        pytest.skip(f"Milvus service is not available: {status['message']}")

    result = build_milvus_index(reset=True)
    assert result["row_count"] >= 20
    assert result["embedding"]["provider"] in {"sentence_transformers", "hash"}

    hits = search_milvus(query="收入证明高于工资流水，需要补充个税社保", tags=["income", "statement"], limit=5)
    assert hits
    assert hits[0].get("_score") is not None
    assert hits[0].get("_hybrid_score") is not None
    assert hits[0].get("_rerank_score") is not None
    assert hits[0].get("_final_rank_score") is not None
    assert hits[0].get("_rerank_model") is not None
    assert hits[0].get("embedding_provider") in {"sentence_transformers", "hash"}
    assert hits[0].get("content_hash")
    assert hits[0].get("section_path")
    assert hits[0].get("char_count", 0) > 0
    assert isinstance(hits[0].get("tag_reasons"), dict)
    assert any(hit["source_id"] == "sop_income_review" for hit in hits)


def test_policy_retrieval_marks_backend():
    hits = retrieve_policies(["income", "statement"], query="收入证明高于工资流水", limit=3)
    assert hits
    assert hits[0]["_retrieval_backend"] in {"milvus", "jsonl_fallback"}
