from __future__ import annotations

import pytest

from credit_review.domain import build_runner
from credit_review.eval import evaluate_case
from credit_review.sample_data import get_sample_case


@pytest.fixture(autouse=True)
def use_jsonl_policy_retrieval(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("credit_review.policies.USE_MILVUS", False)


def run_sample():
    case = get_sample_case()
    return build_runner(workspace_root="workspace/test_runs").run(
        case_id=case["case_id"],
        documents=case["documents"],
    ).state


def test_workflow_detects_expected_risks():
    state = run_sample()
    categories = {risk.category for risk in state.risk_candidates}
    assert "income_consistency" in categories
    assert "cashflow_anomaly" in categories
    assert "credit_pressure" in categories
    assert "external_verification_mismatch" in categories
    by_category = {risk.category: risk for risk in state.risk_candidates}
    assert by_category["income_consistency"].risk_code == "INCOME_PROOF_GT_SALARY_FLOW"
    assert by_category["income_consistency"].rule_id == "RULE_INCOME_003"
    assert by_category["income_consistency"].feature_values["salary_avg"] > 0
    policy_plan = next(artifact for artifact in state.artifacts if artifact.name == "policy_search_plan")
    assert policy_plan.data["strategy"] == "structured_risk_signal_taxonomy"
    assert "risk_code" in policy_plan.data["per_risk"][0]


def test_all_formal_risks_have_evidence():
    state = run_sample()
    assert state.risk_candidates
    assert all(risk.evidence_ids for risk in state.risk_candidates)
    assert all(result.passed for result in state.guardrail_results if result.target_id != "report_draft")


def test_report_has_no_auto_decision_terms():
    state = run_sample()
    assert state.report_draft
    forbidden = ["审批通过", "同意放款", "拒绝放款", "建议放款", "建议拒绝"]
    assert not any(term in state.report_draft for term in forbidden)
    report_guardrails = [g for g in state.guardrail_results if g.target_id == "report_draft"]
    assert report_guardrails
    assert report_guardrails[-1].passed


def test_policy_refs_include_match_reasons():
    state = run_sample()
    assert state.policy_refs
    assert any(policy.get("_match_reasons") for policy in state.policy_refs)
    assert "引用解释" in state.report_draft or "寮曠敤瑙ｉ噴" in state.report_draft


def test_trace_covers_nodes():
    state = run_sample()
    node_names = [event.node_name for event in state.trace_events]
    assert node_names[:3] == ["intake_documents", "parse_documents", "extract_facts"]
    assert "analyze_external_verifications" in node_names
    assert "risk_critic" in node_names
    assert "plan_review_tasks" in node_names
    assert "report_guardrail" in node_names


def test_eval_reports_full_recall_for_sample_case():
    report = evaluate_case(get_sample_case(), workspace_root="workspace/test_eval_runs")
    assert report["recall"] == 1.0
    assert report["guardrail_failures"] == []
    assert report["trace_events"] >= 12
    assert report["review_task_count"] >= 1
    assert report["external_verification_check_count"] >= 1


def test_normal_case_does_not_over_report():
    case = {
        "case_id": "normal_inline",
        "documents": [
            {"document_id": "app", "document_type": "loan_application", "fields": {"applicant_name": "李四", "declared_monthly_income": 16000, "loan_amount": 80000, "loan_purpose": "房屋装修"}},
            {"document_id": "income", "document_type": "income_proof", "fields": {"person_name": "李四", "monthly_income": 16000, "seal_detected": True}},
            {"document_id": "stmt", "document_type": "bank_statement", "transactions": [
                {"date": "2025-10-28", "summary": "工资", "counterparty": "杭州云帆", "direction": "in", "amount": 16000, "balance": 30000},
                {"date": "2025-11-28", "summary": "工资", "counterparty": "杭州云帆", "direction": "in", "amount": 16100, "balance": 32000}
            ]},
            {"document_id": "credit", "document_type": "credit_summary", "fields": {"credit_card_used_amount": 10000, "credit_card_total_limit": 100000, "inquiry_count_3m": 1, "new_loan_count_3m": 0}},
        ],
        "ground_truth": {"expected_categories": []},
    }
    state = build_runner(workspace_root="workspace/test_runs").run(case_id=case["case_id"], documents=case["documents"]).state
    assert state.risk_candidates == []
