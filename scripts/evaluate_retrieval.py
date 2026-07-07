from __future__ import annotations

import json
from pathlib import Path

from credit_review.policies import retrieval_backend_status, retrieve_policies

EVAL_PATH = Path("data/rag_eval/credit_retrieval_eval.json")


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


def main() -> None:
    cases = json.loads(EVAL_PATH.read_text(encoding="utf-8"))
    reports = []
    hit_count = 0
    recall_at_1 = 0
    recall_at_3 = 0
    recall_at_5 = 0
    recall_at_8 = 0
    reciprocal_ranks = []
    ndcg_at_5 = []
    wrong_source_top1 = 0
    for case in cases:
        tags = sorted(set(case.get("expected_tags", []) + infer_query_tags(case["query"])))
        retrieved = retrieve_policies(tags, query=case["query"], limit=8)
        expected_sources = set(case["expected_source_ids"])
        ranked_sources = [item.get("source_id") for item in retrieved]
        retrieved_sources = set(ranked_sources)
        hit = bool(retrieved_sources & expected_sources)
        hit_count += int(hit)
        recall_at_1 += int(bool(set(ranked_sources[:1]) & expected_sources))
        recall_at_3 += int(bool(set(ranked_sources[:3]) & expected_sources))
        recall_at_5 += int(bool(set(ranked_sources[:5]) & expected_sources))
        recall_at_8 += int(bool(set(ranked_sources[:8]) & expected_sources))
        first_rank = next((idx + 1 for idx, source in enumerate(ranked_sources) if source in expected_sources), None)
        reciprocal_ranks.append((1 / first_rank) if first_rank else 0)
        ndcg_at_5.append(_ndcg_at_k(ranked_sources, expected_sources, k=5))
        wrong_source_top1 += int(bool(ranked_sources) and ranked_sources[0] not in expected_sources)
        reports.append({
            "query": case["query"],
            "hit": hit,
            "first_relevant_rank": first_rank,
            "expected_sources": sorted(expected_sources),
            "retrieved_sources": ranked_sources,
            "top_policy_ids": [item["policy_id"] for item in retrieved[:5]],
            "top_scores": [
                {
                    "policy_id": item["policy_id"],
                    "vector_score": item.get("_score"),
                    "hybrid_score": item.get("_hybrid_score"),
                    "rerank_score": item.get("_rerank_score"),
                    "rerank_model": item.get("_rerank_model"),
                    "final_rank_score": item.get("_final_rank_score"),
                }
                for item in retrieved[:5]
            ],
        })
    total = len(cases)
    output = {
        "cases": total,
        "backend": retrieval_backend_status(),
        "hit_rate": hit_count / total if total else 1.0,
        "recall_at_1": recall_at_1 / total if total else 1.0,
        "recall_at_3": recall_at_3 / total if total else 1.0,
        "recall_at_5": recall_at_5 / total if total else 1.0,
        "recall_at_8": recall_at_8 / total if total else 1.0,
        "mrr": sum(reciprocal_ranks) / total if total else 1.0,
        "ndcg_at_5": sum(ndcg_at_5) / total if total else 1.0,
        "wrong_source_top1_rate": wrong_source_top1 / total if total else 0.0,
        "reports": reports,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))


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


if __name__ == "__main__":
    main()
