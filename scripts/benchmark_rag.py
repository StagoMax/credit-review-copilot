from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

from credit_review.embedding import embed_texts, embedding_status, policy_chunk_text
from credit_review.milvus_store import load_corpus, milvus_status, search_milvus
from credit_review.policies import retrieve_policies
from credit_review.reranker import rerank_policies, reranker_status

EVAL_PATH = Path("data/rag_eval/credit_retrieval_eval.json")
REPORT_PATH = Path("data/rag_corpus/rag_benchmark.json")


def infer_query_tags(query: str) -> list[str]:
    mapping = {
        "收入": "income",
        "工资": "income",
        "流水": "statement",
        "转入": "statement",
        "转出": "statement",
        "刷流水": "fraud",
        "快进快出": "fast_in_fast_out",
        "经营": "sme",
        "进货": "purpose",
        "用途": "purpose",
        "证券": "purpose",
        "征信": "credit_report",
        "查询": "inquiry",
        "多头": "multi_borrowing",
        "负债": "debt",
        "AI": "ai_boundary",
        "审批": "manual_review",
        "拒绝": "manual_review",
        "证据": "evidence",
        "材料": "material",
        "补件": "supplement",
        "社保": "social_security",
        "公积金": "housing_fund",
        "个税": "tax",
        "单位": "employer",
        "电话": "phone_verification",
        "话术": "phone_verification",
        "交易对手": "counterparty",
        "报告": "report",
        "RAG": "rag",
        "知识库": "rag",
        "版本": "version",
        "来源": "source",
        "小微": "sme",
        "营业执照": "business",
        "尽调": "due_diligence",
        "资产": "asset",
        "房产": "asset",
        "车辆": "asset",
        "担保": "guarantee",
        "抵押": "collateral",
        "贷后": "post_loan",
        "预警": "warning",
        "消费金融": "consumer_loan",
        "风险管理": "risk_management",
    }
    return [tag for needle, tag in mapping.items() if needle in query]


def timed_ms(fn):
    start = time.perf_counter()
    value = fn()
    return value, (time.perf_counter() - start) * 1000


def summarize(values: list[float]) -> dict:
    values = sorted(values)
    if not values:
        return {"count": 0, "avg_ms": 0, "p50_ms": 0, "p95_ms": 0, "max_ms": 0}
    p95_index = min(len(values) - 1, max(0, int(len(values) * 0.95) - 1))
    return {
        "count": len(values),
        "avg_ms": round(statistics.mean(values), 2),
        "p50_ms": round(statistics.median(values), 2),
        "p95_ms": round(values[p95_index], 2),
        "max_ms": round(max(values), 2),
    }


def retrieval_metrics(cases: list[dict]) -> tuple[dict, list[dict]]:
    reports = []
    recall_at_1 = recall_at_3 = recall_at_5 = recall_at_8 = hit_count = wrong_top1 = 0
    reciprocal_ranks = []
    ndcg_at_5 = []
    latencies = []
    for case in cases:
        tags = sorted(set(case.get("expected_tags", []) + infer_query_tags(case["query"])))
        retrieved, latency = timed_ms(lambda: retrieve_policies(tags, query=case["query"], limit=8))
        latencies.append(latency)
        expected_sources = set(case["expected_source_ids"])
        ranked_sources = [item.get("source_id") for item in retrieved]
        hit = bool(set(ranked_sources) & expected_sources)
        first_rank = next((idx + 1 for idx, source in enumerate(ranked_sources) if source in expected_sources), None)
        hit_count += int(hit)
        recall_at_1 += int(bool(set(ranked_sources[:1]) & expected_sources))
        recall_at_3 += int(bool(set(ranked_sources[:3]) & expected_sources))
        recall_at_5 += int(bool(set(ranked_sources[:5]) & expected_sources))
        recall_at_8 += int(bool(set(ranked_sources[:8]) & expected_sources))
        wrong_top1 += int(bool(ranked_sources) and ranked_sources[0] not in expected_sources)
        reciprocal_ranks.append((1 / first_rank) if first_rank else 0)
        ndcg_at_5.append(_ndcg_at_k(ranked_sources, expected_sources, k=5))
        reports.append({
            "query": case["query"],
            "latency_ms": round(latency, 2),
            "first_relevant_rank": first_rank,
            "top_source_id": ranked_sources[0] if ranked_sources else None,
            "expected_sources": sorted(expected_sources),
            "top_policy_ids": [item["policy_id"] for item in retrieved[:3]],
        })
    total = len(cases)
    return {
        "cases": total,
        "hit_rate": hit_count / total if total else 1.0,
        "recall_at_1": recall_at_1 / total if total else 1.0,
        "recall_at_3": recall_at_3 / total if total else 1.0,
        "recall_at_5": recall_at_5 / total if total else 1.0,
        "recall_at_8": recall_at_8 / total if total else 1.0,
        "mrr": sum(reciprocal_ranks) / total if total else 1.0,
        "ndcg_at_5": sum(ndcg_at_5) / total if total else 1.0,
        "wrong_source_top1_rate": wrong_top1 / total if total else 0.0,
        "latency": summarize(latencies),
    }, reports


def _ndcg_at_k(ranked_sources: list[str], expected_sources: set[str], k: int) -> float:
    dcg = 0.0
    seen = set()
    unique_ranked = []
    for source in ranked_sources:
        if source not in seen:
            unique_ranked.append(source)
            seen.add(source)
    for idx, source in enumerate(unique_ranked[:k], start=1):
        if source in expected_sources:
            dcg += 1.0 / _log2(idx + 1)
    ideal_hits = min(len(expected_sources), k)
    ideal = sum(1.0 / _log2(idx + 1) for idx in range(1, ideal_hits + 1))
    return dcg / ideal if ideal else 1.0


def _log2(value: int) -> float:
    import math

    return math.log(value, 2)


def main() -> None:
    corpus = load_corpus()
    cases = json.loads(EVAL_PATH.read_text(encoding="utf-8"))

    warmup_case = cases[0]
    warmup_tags = sorted(set(warmup_case.get("expected_tags", []) + infer_query_tags(warmup_case["query"])))
    embed_texts([policy_chunk_text(corpus[0])])
    search_milvus(query=warmup_case["query"], tags=warmup_tags, limit=3, apply_neural_reranker=False)
    rerank_policies(warmup_case["query"], corpus[:3])

    sample_texts = [policy_chunk_text(row) for row in corpus[: min(64, len(corpus))]]
    _, embedding_ms = timed_ms(lambda: embed_texts(sample_texts))

    rerank_docs = corpus[: min(40, len(corpus))]
    _, rerank_ms = timed_ms(lambda: rerank_policies(cases[0]["query"], rerank_docs))

    vector_recall_latencies = []
    end_to_end_latencies = []
    for case in cases:
        tags = sorted(set(case.get("expected_tags", []) + infer_query_tags(case["query"])))
        _, vector_latency = timed_ms(
            lambda q=case["query"], t=tags: search_milvus(
                query=q,
                tags=t,
                limit=8,
                apply_neural_reranker=False,
            )
        )
        vector_recall_latencies.append(vector_latency)
        _, end_to_end_latency = timed_ms(
            lambda q=case["query"], t=tags: search_milvus(
                query=q,
                tags=t,
                limit=8,
                apply_neural_reranker=True,
            )
        )
        end_to_end_latencies.append(end_to_end_latency)

    metrics, reports = retrieval_metrics(cases)
    output = {
        "backend": milvus_status(force_refresh=True),
        "embedding": {
            **embedding_status(),
            "batch_size": len(sample_texts),
            "batch_latency_ms": round(embedding_ms, 2),
            "docs_per_second": round((len(sample_texts) / embedding_ms) * 1000, 2) if embedding_ms else 0,
        },
        "reranker": {
            **reranker_status(),
            "candidate_count": len(rerank_docs),
            "latency_ms": round(rerank_ms, 2),
            "pairs_per_second": round((len(rerank_docs) / rerank_ms) * 1000, 2) if rerank_ms else 0,
        },
        "vector_recall_latency": summarize(vector_recall_latencies),
        "end_to_end_rag_latency": summarize(end_to_end_latencies),
        "retrieval_quality": metrics,
        "case_reports": reports,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))
    print(f"wrote benchmark report -> {REPORT_PATH}")


if __name__ == "__main__":
    main()
