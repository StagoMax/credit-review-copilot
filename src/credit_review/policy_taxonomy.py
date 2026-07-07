from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from review_harness.models import ReviewState, RiskSignal

TAXONOMY_PATH = Path(__file__).resolve().parents[2] / "data" / "domain_packs" / "credit_review" / "policy_taxonomy.json"

CATEGORY_FALLBACK_CODES = {
    "missing_document": "MISSING_REQUIRED_DOCUMENTS",
    "cashflow_anomaly": "CASHFLOW_FAST_IN_OUT",
    "income_consistency": "INCOME_PROOF_GT_SALARY_FLOW",
    "credit_pressure": "CREDIT_PRESSURE_RECENT_FINANCING",
    "purpose_mismatch": "PURPOSE_FLOW_MISMATCH",
    "external_verification_mismatch": "EXTERNAL_VERIFICATION_MISMATCH",
}


def load_policy_taxonomy() -> dict[str, dict[str, Any]]:
    if not TAXONOMY_PATH.exists():
        return {}
    return json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))


def taxonomy_for_risk(risk: RiskSignal, taxonomy: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    taxonomy = taxonomy or load_policy_taxonomy()
    risk_code = risk.risk_code or CATEGORY_FALLBACK_CODES.get(risk.category, "LLM_RISK_DISCOVERY")
    return taxonomy.get(risk_code, taxonomy.get("LLM_RISK_DISCOVERY", {}))


def build_policy_search_plan(state: ReviewState) -> dict[str, Any]:
    taxonomy = load_policy_taxonomy()
    evidence_map = state.evidence_by_id()
    per_risk = []
    all_tags: list[str] = []
    query_blocks: list[str] = []

    for risk in state.risk_candidates:
        entry = taxonomy_for_risk(risk, taxonomy)
        tags = [str(tag) for tag in entry.get("tags", [])]
        all_tags.extend(tags)
        evidence_summary = [
            {
                "evidence_id": ev_id,
                "text": evidence_map[ev_id].text_excerpt[:180],
            }
            for ev_id in risk.evidence_ids[:5]
            if ev_id in evidence_map
        ]
        query_terms = "；".join(str(term) for term in entry.get("query_terms", []))
        feature_summary = json.dumps(risk.feature_values or {}, ensure_ascii=False, sort_keys=True)
        evidence_text = "；".join(item["text"] for item in evidence_summary)
        query = (
            f"风险码：{risk.risk_code or CATEGORY_FALLBACK_CODES.get(risk.category, 'LLM_RISK_DISCOVERY')}\n"
            f"规则编号：{risk.rule_id or 'LLM_OR_UNMAPPED'}\n"
            f"风险类别：{risk.category}\n"
            f"命中特征：{feature_summary}\n"
            f"证据摘要：{evidence_text}\n"
            f"检索目标：{entry.get('search_intent', '查询相关审核政策和人工复核依据')}\n"
            f"候选术语：{query_terms}"
        )
        plan = {
            "risk_id": risk.risk_id,
            "risk_code": risk.risk_code or CATEGORY_FALLBACK_CODES.get(risk.category, "LLM_RISK_DISCOVERY"),
            "rule_id": risk.rule_id or "LLM_OR_UNMAPPED",
            "category": risk.category,
            "search_intent": entry.get("search_intent"),
            "tags": tags,
            "policy_id_keywords": entry.get("policy_id_keywords", []),
            "query": query,
            "feature_values": risk.feature_values or {},
            "evidence_summary": evidence_summary,
        }
        risk.policy_search = plan
        per_risk.append(plan)
        query_blocks.append(query)

    deduped_tags = list(dict.fromkeys(all_tags))
    return {
        "strategy": "structured_risk_signal_taxonomy",
        "description": "Use risk_code/rule_id/feature_values/evidence summary to retrieve policy chunks; LLM is not used for deterministic scoring.",
        "tags": deduped_tags,
        "query": "\n\n---\n\n".join(query_blocks),
        "per_risk": per_risk,
    }


def policy_matches_plan(policy: dict[str, Any], plan: dict[str, Any]) -> bool:
    policy_id = str(policy.get("policy_id", "")).lower()
    policy_tags = set(policy.get("tags", []))
    plan_tags = set(plan.get("tags", []))
    keywords = [str(item).lower() for item in plan.get("policy_id_keywords", [])]
    return bool(policy_tags & plan_tags) or any(keyword and keyword in policy_id for keyword in keywords)
