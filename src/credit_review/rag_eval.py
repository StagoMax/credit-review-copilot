from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from review_harness.models import EvidenceSpan, ReviewState, RiskSignal

from .policies import retrieval_backend_status, retrieve_policies
from .policy_taxonomy import build_policy_search_plan

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RISK_SIGNAL_EVAL_PATH = PROJECT_ROOT / "data" / "rag_eval" / "risk_signal_policy_eval.json"
RISK_SIGNAL_RAG_REPORT_PATH = PROJECT_ROOT / "data" / "rag_corpus" / "risk_signal_rag_eval.json"


def load_risk_signal_eval_cases(path: str | Path = RISK_SIGNAL_EVAL_PATH) -> list[dict[str, Any]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def evaluate_risk_signal_policy_retrieval(
    *,
    eval_path: str | Path = RISK_SIGNAL_EVAL_PATH,
    output_path: str | Path | None = RISK_SIGNAL_RAG_REPORT_PATH,
    limit: int = 8,
) -> dict[str, Any]:
    cases = load_risk_signal_eval_cases(eval_path)
    reports: list[dict[str, Any]] = []
    structured_reports = []
    text_only_reports = []

    for index, case in enumerate(cases, start=1):
        state, plan = _build_eval_state(case, index)
        structured = _evaluate_one(
            case=case,
            strategy="structured_signal_taxonomy",
            query=plan["query"],
            tags=plan["tags"],
            limit=limit,
        )
        text_only = _evaluate_one(
            case=case,
            strategy="text_only_baseline",
            query=_text_only_query(case),
            tags=[],
            limit=limit,
        )
        structured_reports.append(structured)
        text_only_reports.append(text_only)
        reports.append({
            "case_id": case["case_id"],
            "risk_code": case["risk_code"],
            "rule_id": case["rule_id"],
            "category": case["category"],
            "expected_source_ids": case["expected_source_ids"],
            "search_plan": {
                "strategy": "structured_risk_signal_taxonomy",
                "tags": plan["tags"],
                "query": plan["query"],
                "feature_values": plan.get("feature_values", {}),
            },
            "structured_signal_taxonomy": structured,
            "text_only_baseline": text_only,
            "state_shape": {
                "risk_count": len(state.risk_candidates),
                "evidence_count": len(state.evidence_spans),
            },
        })

    structured_metrics = _aggregate_metrics(structured_reports, limit)
    text_metrics = _aggregate_metrics(text_only_reports, limit)
    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "eval_name": "risk_signal_policy_retrieval",
        "case_count": len(cases),
        "limit": limit,
        "backend": retrieval_backend_status(),
        "strategies": {
            "structured_signal_taxonomy": structured_metrics,
            "text_only_baseline": text_metrics,
        },
        "lift": _metric_lift(structured_metrics, text_metrics),
        "reports": reports,
    }
    if output_path:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def load_risk_signal_rag_report(path: str | Path = RISK_SIGNAL_RAG_REPORT_PATH) -> dict[str, Any]:
    report_path = Path(path)
    if not report_path.exists():
        return {
            "available": False,
            "report_path": str(report_path),
            "message": "Run `python scripts/evaluate_risk_signal_rag.py` to generate this report.",
        }
    return {
        "available": True,
        "report_path": str(report_path),
        "report": json.loads(report_path.read_text(encoding="utf-8")),
    }


def _build_eval_state(case: dict[str, Any], index: int) -> tuple[ReviewState, dict[str, Any]]:
    evidence_id = f"ev_eval_{index:02d}"
    risk = RiskSignal(
        risk_id=f"risk_eval_{index:02d}",
        category=case["category"],
        severity="medium",
        title=case["title"],
        description=case["description"],
        evidence_ids=[evidence_id],
        source="risk_signal_rag_eval",
        suggested_action="检索相关政策和审核口径，供人工复核。",
        risk_code=case["risk_code"],
        rule_id=case["rule_id"],
        feature_values=case.get("feature_values", {}),
    )
    state = ReviewState(
        run_id=f"run_eval_{index:02d}",
        case_id=case["case_id"],
        domain="credit_review",
        workspace_path="workspace/rag_eval",
        graph_version="eval",
        domain_pack_version="eval",
        risk_candidates=[risk],
        evidence_spans=[
            EvidenceSpan(
                evidence_id=evidence_id,
                document_id=f"doc_eval_{index:02d}",
                document_type="eval_case",
                text_excerpt=case["evidence_text"],
                produced_by="risk_signal_rag_eval",
            )
        ],
    )
    search_plan = build_policy_search_plan(state)
    return state, search_plan["per_risk"][0]


def _evaluate_one(
    *,
    case: dict[str, Any],
    strategy: str,
    query: str,
    tags: list[str],
    limit: int,
) -> dict[str, Any]:
    retrieved = retrieve_policies(tags, query=query, limit=limit)
    expected_sources = set(case["expected_source_ids"])
    ranked_sources = [item.get("source_id") for item in retrieved]
    first_rank = next((idx + 1 for idx, source in enumerate(ranked_sources) if source in expected_sources), None)
    return {
        "strategy": strategy,
        "query": query,
        "tags": tags,
        "hit": bool(set(ranked_sources) & expected_sources),
        "first_relevant_rank": first_rank,
        "top_source_id": ranked_sources[0] if ranked_sources else None,
        "retrieved_sources": ranked_sources,
        "top_policy_ids": [item.get("policy_id") for item in retrieved[:5]],
        "top_scores": [
            {
                "policy_id": item.get("policy_id"),
                "backend": item.get("_retrieval_backend"),
                "vector_score": item.get("_score"),
                "hybrid_score": item.get("_hybrid_score"),
                "rerank_score": item.get("_rerank_score"),
                "final_rank_score": item.get("_final_rank_score"),
            }
            for item in retrieved[:5]
        ],
        "recall_at_1": int(bool(set(ranked_sources[:1]) & expected_sources)),
        "recall_at_3": int(bool(set(ranked_sources[:3]) & expected_sources)),
        "recall_at_5": int(bool(set(ranked_sources[:5]) & expected_sources)),
        "recall_at_8": int(bool(set(ranked_sources[:8]) & expected_sources)),
        "mrr": (1 / first_rank) if first_rank else 0,
        "ndcg_at_5": _ndcg_at_k(ranked_sources, expected_sources, k=5),
    }


def _aggregate_metrics(reports: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    total = len(reports)
    if not total:
        return {
            "cases": 0,
            "limit": limit,
            "hit_rate": 1.0,
            "recall_at_1": 1.0,
            "recall_at_3": 1.0,
            "recall_at_5": 1.0,
            "recall_at_8": 1.0,
            "mrr": 1.0,
            "ndcg_at_5": 1.0,
            "wrong_source_top1_rate": 0.0,
        }
    return {
        "cases": total,
        "limit": limit,
        "hit_rate": sum(int(item["hit"]) for item in reports) / total,
        "recall_at_1": sum(item["recall_at_1"] for item in reports) / total,
        "recall_at_3": sum(item["recall_at_3"] for item in reports) / total,
        "recall_at_5": sum(item["recall_at_5"] for item in reports) / total,
        "recall_at_8": sum(item["recall_at_8"] for item in reports) / total,
        "mrr": sum(item["mrr"] for item in reports) / total,
        "ndcg_at_5": sum(item["ndcg_at_5"] for item in reports) / total,
        "wrong_source_top1_rate": sum(int(not item["recall_at_1"]) for item in reports) / total,
    }


def _metric_lift(structured: dict[str, Any], baseline: dict[str, Any]) -> dict[str, float]:
    keys = ["hit_rate", "recall_at_1", "recall_at_3", "mrr", "ndcg_at_5"]
    return {key: round(float(structured.get(key, 0)) - float(baseline.get(key, 0)), 6) for key in keys}


def _text_only_query(case: dict[str, Any]) -> str:
    return "\n".join([
        case["title"],
        case["description"],
        case["evidence_text"],
    ])


def _ndcg_at_k(ranked_sources: list[str | None], expected_sources: set[str], k: int) -> float:
    dcg = 0.0
    seen = set()
    unique_ranked = []
    for source in ranked_sources:
        if not source or source in seen:
            continue
        unique_ranked.append(source)
        seen.add(source)
    for idx, source in enumerate(unique_ranked[:k], start=1):
        if source in expected_sources:
            dcg += 1.0 / math.log(idx + 1, 2)
    ideal_hits = min(len(expected_sources), k)
    ideal = sum(1.0 / math.log(idx + 1, 2) for idx in range(1, ideal_hits + 1))
    return dcg / ideal if ideal else 1.0
