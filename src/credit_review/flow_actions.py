from __future__ import annotations

from typing import Any

from review_harness.models import EvidenceSpan, ReviewState, RiskSignal

from .nodes import (
    analyze_bank_statement,
    analyze_external_verifications,
    cross_document_consistency,
    extract_facts,
    intake_documents,
    parse_documents,
    plan_review_tasks,
)
from .policy_taxonomy import build_policy_search_plan
from .privacy import deidentify_case
from .serialization import to_plain


def prepare_credit_facts(case: dict[str, Any]) -> dict[str, Any]:
    """Normalize documents and extract evidence without starting a Harness run."""
    normalized = _validated_case(case)
    state = _new_state(
        case_id=normalized["case_id"],
        documents=normalized["documents"],
    )
    intake_documents(state)
    parse_documents(state, persist=False)
    extract_facts(state, persist=False)
    context = _public_context(state)
    return {
        "case_id": state.case_id,
        "review_context": context,
        "material_completeness": state.extracted_facts["material_completeness"],
        "extracted_facts": _public_facts(state.extracted_facts),
        "evidence_spans": to_plain(state.evidence_spans),
        "risk_findings": to_plain(state.risk_candidates),
    }


def verify_credit_sources(review_context: dict[str, Any]) -> dict[str, Any]:
    """Normalize external verification results and return their explicit risks."""
    state = _state_from_context(review_context)
    _remove_rules(state, {"RULE_VERIFICATION_001"})
    analyze_external_verifications(state, persist=False)
    context = _public_context(state)
    return {
        "case_id": state.case_id,
        "review_context": context,
        "external_verification_summary": state.extracted_facts.get(
            "external_verification_summary", {}
        ),
        "risk_findings": to_plain(state.risk_candidates),
        "evidence_spans": to_plain(state.evidence_spans),
    }


def analyze_credit_cashflow(review_context: dict[str, Any]) -> dict[str, Any]:
    """Calculate salary and fast-in/fast-out signals from explicit statement data."""
    state = _state_from_context(review_context)
    _remove_rules(state, {"RULE_STATEMENT_001"})
    analyze_bank_statement(state, persist=False)
    context = _public_context(state)
    return {
        "case_id": state.case_id,
        "review_context": context,
        "statement_metrics": state.extracted_facts.get("statement_metrics", {}),
        "risk_findings": to_plain(state.risk_candidates),
        "evidence_spans": to_plain(state.evidence_spans),
    }


def evaluate_credit_consistency(review_context: dict[str, Any]) -> dict[str, Any]:
    """Evaluate cross-document credit rules and produce policy search queries."""
    state = _state_from_context(review_context)
    _remove_rules(
        state,
        {
            "RULE_INCOME_003",
            "RULE_CREDIT_002",
            "RULE_PURPOSE_002",
        },
    )
    cross_document_consistency(state, persist=False)
    search_plan = build_policy_search_plan(state)
    context = _public_context(state)
    return {
        "case_id": state.case_id,
        "status": "review_ready",
        "review_context": context,
        "structured_facts": state.extracted_facts.get("structured_fact_snapshot", {}),
        "risk_findings": to_plain(state.risk_candidates),
        "external_knowledge_queries": search_plan["per_risk"],
        "evidence_spans": to_plain(state.evidence_spans),
    }


def plan_credit_review_actions(review_context: dict[str, Any]) -> dict[str, Any]:
    """Create deterministic supplement and manual-review tasks from explicit risks."""
    state = _state_from_context(review_context)
    plan_review_tasks(state, persist=False)
    return {
        "case_id": state.case_id,
        "composite_judgement": state.extracted_facts.get("composite_judgement", {}),
        "review_tasks": state.extracted_facts.get("review_tasks", []),
        "phone_verification_questions": state.extracted_facts.get(
            "phone_verification_questions", []
        ),
        "human_review_requests": to_plain(state.human_review_requests),
    }


def _validated_case(case: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(case, dict):
        raise ValueError("case must be a JSON object")
    case_id = str(case.get("case_id") or "").strip()
    documents = case.get("documents")
    if not case_id:
        raise ValueError("case.case_id is required")
    if not isinstance(documents, list):
        raise ValueError("case.documents must be an array")
    return deidentify_case(case)


def _new_state(
    *,
    case_id: str,
    documents: list[dict[str, Any]],
) -> ReviewState:
    return ReviewState(
        run_id="",
        case_id=case_id,
        domain="credit_review",
        workspace_path="",
        graph_version="opentopia_flow",
        domain_pack_version="credit_review_pack_v0.1",
        documents=documents,
    )


def _state_from_context(
    review_context: dict[str, Any],
) -> ReviewState:
    if not isinstance(review_context, dict):
        raise ValueError("review_context must be a JSON object")
    case_id = str(review_context.get("case_id") or "").strip()
    documents = review_context.get("documents")
    extracted_facts = review_context.get("extracted_facts")
    evidence_spans = review_context.get("evidence_spans")
    risk_findings = review_context.get("risk_findings")
    if not case_id:
        raise ValueError("review_context.case_id is required")
    if not isinstance(documents, list):
        raise ValueError("review_context.documents must be an array")
    if not isinstance(extracted_facts, dict):
        raise ValueError("review_context.extracted_facts must be an object")
    if not isinstance(evidence_spans, list):
        raise ValueError("review_context.evidence_spans must be an array")
    if not isinstance(risk_findings, list):
        raise ValueError("review_context.risk_findings must be an array")
    return ReviewState(
        run_id="",
        case_id=case_id,
        domain="credit_review",
        workspace_path="",
        graph_version="opentopia_flow",
        domain_pack_version="credit_review_pack_v0.1",
        documents=documents,
        extracted_facts=extracted_facts,
        evidence_spans=[EvidenceSpan(**item) for item in evidence_spans],
        risk_candidates=[RiskSignal(**item) for item in risk_findings],
    )


def _public_context(state: ReviewState) -> dict[str, Any]:
    return {
        "case_id": state.case_id,
        "documents": state.documents,
        "extracted_facts": _public_facts(state.extracted_facts),
        "evidence_spans": to_plain(state.evidence_spans),
        "risk_findings": to_plain(state.risk_candidates),
    }


def _public_facts(facts: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in facts.items() if key != "fact_store"}


def _remove_rules(state: ReviewState, rule_ids: set[str]) -> None:
    state.risk_candidates = [
        risk for risk in state.risk_candidates if risk.rule_id not in rule_ids
    ]
