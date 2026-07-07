from __future__ import annotations

from .models import GuardrailResult, ReviewState, new_id

AUTO_DECISION_TERMS = [
    "审批通过",
    "同意放款",
    "拒绝放款",
    "建议放款",
    "建议拒绝",
    "自动通过",
    "自动拒绝",
]


def validate_risk_evidence(state: ReviewState) -> ReviewState:
    evidence_ids = set(state.evidence_by_id())
    for risk in state.risk_candidates:
        missing = [ev for ev in risk.evidence_ids if ev not in evidence_ids]
        passed = bool(risk.evidence_ids) and not missing
        state.guardrail_results.append(
            GuardrailResult(
                guardrail_id=new_id("guardrail"),
                passed=passed,
                target_id=risk.risk_id,
                severity="high" if not passed else "info",
                message="风险证据完整" if passed else f"风险缺少有效证据: {missing or 'empty'}",
            )
        )
    return state


def validate_no_auto_decision(state: ReviewState) -> ReviewState:
    text = state.report_draft or ""
    hits = [term for term in AUTO_DECISION_TERMS if term in text]
    state.guardrail_results.append(
        GuardrailResult(
            guardrail_id=new_id("guardrail"),
            passed=not hits,
            target_id="report_draft",
            severity="critical" if hits else "info",
            message="报告未包含自动审批结论" if not hits else f"报告包含禁止表达: {', '.join(hits)}",
        )
    )
    return state

