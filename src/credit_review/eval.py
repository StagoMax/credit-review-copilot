from __future__ import annotations

import json
from pathlib import Path

from .domain import build_runner


def evaluate_case(case: dict, workspace_root: str = "workspace/eval_runs") -> dict:
    expected = set(case.get("ground_truth", {}).get("expected_categories", []))
    result = build_runner(workspace_root=workspace_root).run(case_id=case["case_id"], documents=case["documents"])
    state = result.state
    predicted = {risk.category for risk in state.risk_candidates}
    true_positive = expected & predicted
    false_negative = expected - predicted
    false_positive = predicted - expected
    risk_with_evidence = [risk.category for risk in state.risk_candidates if risk.evidence_ids]
    failed_guardrails = [g.message for g in state.guardrail_results if not g.passed]
    external_summary = state.extracted_facts.get("external_verification_summary") or {}
    review_tasks = state.extracted_facts.get("review_tasks") or []
    phone_questions = state.extracted_facts.get("phone_verification_questions") or []
    evidence_coverage = len(risk_with_evidence) / len(state.risk_candidates) if state.risk_candidates else 1.0
    return {
        "case_id": case["case_id"],
        "expected": sorted(expected),
        "predicted": sorted(predicted),
        "recall": len(true_positive) / len(expected) if expected else 1.0,
        "precision": len(true_positive) / len(predicted) if predicted else 1.0,
        "false_negative": sorted(false_negative),
        "false_positive": sorted(false_positive),
        "risk_with_evidence": sorted(risk_with_evidence),
        "guardrail_failures": failed_guardrails,
        "trace_events": len(state.trace_events),
        "human_review_requests": len(state.human_review_requests),
        "evidence_coverage": evidence_coverage,
        "external_verification_check_count": external_summary.get("check_count", 0),
        "external_verification_failed_or_warn_count": external_summary.get("failed_or_warn_count", 0),
        "review_task_count": len(review_tasks),
        "phone_question_count": len(phone_questions),
    }


def evaluate_dir(path: str | Path) -> list[dict]:
    reports = []
    for case_path in sorted(Path(path).glob("*.json")):
        with case_path.open("r", encoding="utf-8") as f:
            reports.append(evaluate_case(json.load(f)))
    return reports
