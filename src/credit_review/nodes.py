from __future__ import annotations

from statistics import mean
from typing import Any

from review_harness.guardrails import AUTO_DECISION_TERMS, validate_no_auto_decision, validate_risk_evidence
from review_harness.models import (
    EvidenceSpan,
    GuardrailResult,
    HumanReviewRequest,
    ReviewState,
    RiskSignal,
    new_id,
    utc_now_iso,
)

from .fact_store import FactStore, state_fact_db_path
from .fact_tools import CreditFactTools
from .llm_agents import (
    generate_evidence_critic_with_llm,
    generate_report_with_llm,
    generate_risk_analysis_with_llm,
)
from .policies import explain_policy_match, retrieve_policies
from .policy_taxonomy import build_policy_search_plan, policy_matches_plan
from .privacy import deidentify_documents


def _doc(state: ReviewState, doc_type: str) -> dict[str, Any] | None:
    return next((doc for doc in state.documents if doc.get("document_type") == doc_type), None)


def _add_field_evidence(
    state: ReviewState,
    *,
    document: dict[str, Any],
    field_name: str,
    value: Any,
    produced_by: str,
) -> str:
    evidence = EvidenceSpan(
        evidence_id=new_id("ev"),
        document_id=document["document_id"],
        document_type=document["document_type"],
        text_excerpt=f"{field_name}: {value}",
        parsed_value=value,
        produced_by=produced_by,
    )
    state.evidence_spans.append(evidence)
    return evidence.evidence_id


def _fact_tools(state: ReviewState) -> CreditFactTools:
    return CreditFactTools(state_fact_db_path(state), state.case_id)


PASS_STATUSES = {"pass", "passed", "match", "matched", "consistent", "success", "valid", "ok", "通过", "一致", "成功", "有效", "存续", "无异常"}
FAIL_STATUSES = {"fail", "failed", "mismatch", "not_found", "inconsistent", "invalid", "hit", "risk", "不通过", "不一致", "查无", "异常", "命中", "失效"}
WARN_STATUSES = {"warning", "warn", "manual_review", "partial", "uncertain", "review", "需复核", "待复核", "部分一致", "存疑"}


def _external_verification_checks(state: ReviewState) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for document in state.documents:
        if document.get("document_type") not in {"external_verification", "verification_results"}:
            continue
        raw_checks = document.get("checks") or document.get("systems") or document.get("results") or []
        for idx, check in enumerate(raw_checks, start=1):
            normalized = dict(check)
            normalized.setdefault("check_id", f"{document['document_id']}_{idx}")
            normalized["document_id"] = document["document_id"]
            normalized["row_number"] = idx
            checks.append(normalized)
    return checks


def _verification_status(check: dict[str, Any]) -> str:
    raw = str(
        check.get("status")
        or check.get("result")
        or check.get("conclusion")
        or check.get("match_status")
        or ""
    ).strip()
    lowered = raw.lower()
    if raw in PASS_STATUSES or lowered in PASS_STATUSES:
        return "pass"
    if raw in FAIL_STATUSES or lowered in FAIL_STATUSES:
        return "fail"
    if raw in WARN_STATUSES or lowered in WARN_STATUSES:
        return "warn"
    return "unknown"


def _check_title(check: dict[str, Any]) -> str:
    return str(
        check.get("name")
        or check.get("check_type")
        or check.get("system")
        or check.get("check_id")
        or "外部核验"
    )


def _check_summary(check: dict[str, Any]) -> str:
    fields = check.get("fields") if isinstance(check.get("fields"), dict) else {}
    diff = check.get("differences") if isinstance(check.get("differences"), dict) else {}
    parts = [
        f"system={check.get('system', '-')}",
        f"type={check.get('check_type', '-')}",
        f"status={check.get('status') or check.get('conclusion') or '-'}",
        f"summary={check.get('summary') or check.get('message') or '-'}",
    ]
    if fields:
        parts.append(f"fields={fields}")
    if diff:
        parts.append(f"differences={diff}")
    return "；".join(parts)


def _persist_fact_store(state: ReviewState, *, produced_by: str) -> FactStore:
    db_path = state_fact_db_path(state)
    store = FactStore(db_path)
    store.persist_state(state)
    counts = store.table_counts()
    fact_store_data = {
        "backend": "sqlite",
        "postgres_compatible_schema": True,
        "db_path": str(db_path),
        "table_counts": counts,
        "last_updated_by": produced_by,
    }
    state.extracted_facts["fact_store"] = fact_store_data
    existing = next((artifact for artifact in state.artifacts if artifact.name == "fact_store"), None)
    if existing:
        existing.data = fact_store_data
        existing.path = str(db_path)
        existing.produced_by = produced_by
    else:
        state.add_artifact("fact_store", "sqlite", produced_by, data=fact_store_data, path=str(db_path))
    return store


def _merge_llm_risk_candidates(state: ReviewState, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    evidence_ids = set(state.evidence_by_id())
    policy_ids = {str(policy.get("policy_id")) for policy in state.policy_refs if policy.get("policy_id")}
    risks_by_category = {risk.category: risk for risk in state.risk_candidates}
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for candidate in candidates:
        category = _clean_text(candidate.get("category"), max_length=80)
        title = _clean_text(candidate.get("title"), max_length=120)
        description = _clean_text(candidate.get("description"), max_length=700)
        suggested_action = _clean_text(candidate.get("suggested_action"), max_length=300)
        severity = _normalize_severity(candidate.get("severity"))
        candidate_evidence = _valid_ids(candidate.get("evidence_ids"), evidence_ids, limit=10)
        candidate_policies = _valid_ids(candidate.get("policy_refs"), policy_ids, limit=5)
        agent_reasoning = _clean_text(candidate.get("agent_reasoning"), max_length=500)

        if not category or not title or not description or not suggested_action:
            rejected.append({"category": category, "reason": "missing_required_text"})
            continue
        if not candidate_evidence:
            rejected.append({"category": category, "reason": "missing_valid_evidence"})
            continue
        forbidden_hits = [
            term for term in AUTO_DECISION_TERMS
            if term in f"{title}\n{description}\n{suggested_action}"
        ]
        if forbidden_hits:
            rejected.append({"category": category, "reason": "forbidden_auto_decision_terms", "hits": forbidden_hits})
            continue

        existing = risks_by_category.get(category)
        if existing:
            existing.title = title
            existing.description = description
            existing.suggested_action = suggested_action
            existing.severity = severity
            existing.evidence_ids = _dedupe([*existing.evidence_ids, *candidate_evidence])[:10]
            existing.policy_refs = _dedupe([*existing.policy_refs, *candidate_policies])[:5]
            if "llm_risk_analysis_agent" not in existing.source:
                existing.source = f"{existing.source}+llm_risk_analysis_agent"
            existing.feature_values.setdefault("llm_agent_reasoning", agent_reasoning)
            accepted.append({"category": category, "operation": "refined", "risk_id": existing.risk_id, "agent_reasoning": agent_reasoning})
        else:
            risk = RiskSignal(
                risk_id=new_id("risk"),
                category=category,
                severity=severity,
                title=title,
                description=description,
                evidence_ids=candidate_evidence,
                source="llm_risk_analysis_agent",
                suggested_action=suggested_action,
                policy_refs=candidate_policies,
                risk_code="LLM_RISK_DISCOVERY",
                rule_id="LLM_RISK_AGENT_001",
                feature_values={
                    "agent_reasoning": agent_reasoning,
                    "category": category,
                },
            )
            state.risk_candidates.append(risk)
            risks_by_category[category] = risk
            accepted.append({"category": category, "operation": "added", "risk_id": risk.risk_id, "agent_reasoning": agent_reasoning})

    return {
        "input_candidates": len(candidates),
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "accepted": accepted,
        "rejected": rejected,
    }


def _attach_policy_match_reasons(state: ReviewState) -> None:
    for policy in state.policy_refs:
        matched_risks = [risk for risk in state.risk_candidates if policy["policy_id"] in risk.policy_refs]
        if matched_risks:
            policy["_match_reasons"] = {
                risk.risk_id: explain_policy_match(risk, policy) for risk in matched_risks
            }


def _valid_ids(value: Any, valid_ids: set[str], *, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return _dedupe([str(item) for item in value if str(item) in valid_ids])[:limit]


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _clean_text(value: Any, *, max_length: int) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text[:max_length]


def _normalize_severity(value: Any) -> str:
    severity = str(value or "").strip().lower()
    if severity in {"high", "medium", "low", "info"}:
        return severity
    return "medium"


def intake_documents(state: ReviewState) -> ReviewState:
    state.documents, privacy_summary = deidentify_documents(state.documents, case_id=state.case_id)
    state.add_artifact("privacy_deidentification", "json", "intake_documents", privacy_summary)
    required = {"loan_application", "income_proof", "bank_statement", "credit_summary"}
    present = {doc.get("document_type") for doc in state.documents}
    missing = sorted(required - present)
    state.extracted_facts["material_completeness"] = {
        "required": sorted(required),
        "present": sorted(present),
        "missing": missing,
    }
    if missing:
        state.risk_candidates.append(
            RiskSignal(
                risk_id=new_id("risk"),
                category="missing_document",
                severity="info",
                title="申请材料不完整",
                description=f"缺少材料: {', '.join(missing)}。",
                evidence_ids=[],
                source="rule_guardrail",
                suggested_action="建议补齐缺失材料后再进行完整审核。",
                risk_code="MISSING_REQUIRED_DOCUMENTS",
                rule_id="RULE_MATERIAL_001",
                feature_values={
                    "required_documents": sorted(required),
                    "present_documents": sorted(present),
                    "missing_documents": missing,
                },
            )
        )
    state.add_artifact("material_completeness", "json", "intake_documents", state.extracted_facts["material_completeness"])
    return state


def parse_documents(state: ReviewState, *, persist: bool = True) -> ReviewState:
    for document in state.documents:
        fields = document.get("fields") or {}
        for field_name, value in fields.items():
            _add_field_evidence(state, document=document, field_name=field_name, value=value, produced_by="parse_documents")
        if document.get("document_type") == "bank_statement":
            for idx, txn in enumerate(document.get("transactions", []), start=1):
                excerpt = (
                    f"{txn.get('date')} {txn.get('summary')} {txn.get('counterparty')} "
                    f"{txn.get('direction')} {txn.get('amount')} balance={txn.get('balance')}"
                )
                state.evidence_spans.append(
                    EvidenceSpan(
                        evidence_id=new_id("ev"),
                        document_id=document["document_id"],
                        document_type="bank_statement",
                        text_excerpt=excerpt,
                        table_row=idx,
                        parsed_value=txn,
                        produced_by="parse_documents",
                    )
                )
        if document.get("document_type") in {"external_verification", "verification_results"}:
            for idx, check in enumerate(document.get("checks") or document.get("systems") or document.get("results") or [], start=1):
                parsed_value = dict(check)
                parsed_value.setdefault("check_id", f"{document['document_id']}_{idx}")
                state.evidence_spans.append(
                    EvidenceSpan(
                        evidence_id=new_id("ev"),
                        document_id=document["document_id"],
                        document_type="external_verification",
                        text_excerpt=_check_summary(parsed_value),
                        table_row=idx,
                        parsed_value=parsed_value,
                        produced_by="parse_documents",
                    )
                )
    state.add_artifact("evidence_spans", "json", "parse_documents", [e.evidence_id for e in state.evidence_spans])
    if persist:
        _persist_fact_store(state, produced_by="parse_documents")
    return state


def extract_facts(state: ReviewState, *, persist: bool = True) -> ReviewState:
    application = _doc(state, "loan_application") or {}
    income = _doc(state, "income_proof") or {}
    credit = _doc(state, "credit_summary") or {}
    statement = _doc(state, "bank_statement") or {}
    external_verifications = _external_verification_checks(state)

    facts = {
        "application": application.get("fields", {}),
        "income_proof": income.get("fields", {}),
        "credit_summary": credit.get("fields", {}),
        "statement_transactions": statement.get("transactions", []),
        "external_verifications": external_verifications,
    }
    state.extracted_facts.update(facts)
    state.add_artifact("extracted_facts", "json", "extract_facts", facts)
    if persist:
        _persist_fact_store(state, produced_by="extract_facts")
    return state


def analyze_external_verifications(
    state: ReviewState,
    *,
    persist: bool = True,
) -> ReviewState:
    checks = state.extracted_facts.get("external_verifications") or _external_verification_checks(state)
    evidence_by_check_id = {
        str(ev.parsed_value.get("check_id")): ev.evidence_id
        for ev in state.evidence_spans
        if ev.document_type == "external_verification" and isinstance(ev.parsed_value, dict)
    }
    status_counts = {"pass": 0, "warn": 0, "fail": 0, "unknown": 0}
    normalized_checks = []
    failed_or_warn = []
    for check in checks:
        normalized = dict(check)
        status = _verification_status(normalized)
        normalized["normalized_status"] = status
        normalized["evidence_id"] = evidence_by_check_id.get(str(normalized.get("check_id")))
        status_counts[status] = status_counts.get(status, 0) + 1
        normalized_checks.append(normalized)
        if status in {"fail", "warn"}:
            failed_or_warn.append(normalized)

    summary = {
        "check_count": len(normalized_checks),
        "status_counts": status_counts,
        "all_passed": bool(normalized_checks) and not failed_or_warn and status_counts["unknown"] == 0,
        "failed_or_warn_count": len(failed_or_warn),
        "checks": normalized_checks,
    }
    state.extracted_facts["external_verifications"] = normalized_checks
    state.extracted_facts["external_verification_summary"] = summary
    state.add_artifact("external_verifications", "json", "analyze_external_verifications", summary)

    if failed_or_warn:
        evidence_ids = [
            check["evidence_id"] for check in failed_or_warn
            if check.get("evidence_id")
        ]
        titles = "、".join(_check_title(check) for check in failed_or_warn[:3])
        state.risk_candidates.append(
            RiskSignal(
                risk_id=new_id("risk"),
                category="external_verification_mismatch",
                severity="high",
                title="外部核验结果存在不一致或需复核",
                description=(
                    f"{titles} 等外部接口返回不一致、异常或需人工复核。"
                    "该结论通常来自生产系统的二维码查验、身份/工商/司法/票据/流水验真接口，"
                    "Copilot 不替代接口验真，但会将异常结论纳入证据链。"
                ),
                evidence_ids=evidence_ids,
                source="external_verification_adapter",
                suggested_action="建议回查来源系统原始结果，要求客户经理补充原始凭证或重新触发外部核验。",
                risk_code="EXTERNAL_VERIFICATION_MISMATCH",
                rule_id="RULE_VERIFICATION_001",
                feature_values={
                    "failed_or_warn_count": len(failed_or_warn),
                    "failed_checks": [
                        {
                            "check_id": check.get("check_id"),
                            "system": check.get("system"),
                            "check_type": check.get("check_type"),
                            "status": check.get("status") or check.get("conclusion"),
                        }
                        for check in failed_or_warn
                    ],
                },
            )
        )
    if persist:
        _persist_fact_store(state, produced_by="analyze_external_verifications")
    return state


def analyze_bank_statement(
    state: ReviewState,
    *,
    persist: bool = True,
) -> ReviewState:
    transactions = state.extracted_facts.get("statement_transactions", [])
    salary_keywords = ["工资", "薪资", "薪酬", "代发", "劳务报酬", "奖金"]
    salary_txns = [
        txn for txn in transactions
        if txn.get("direction") == "in"
        and any(keyword in str(txn.get("summary")) for keyword in salary_keywords)
    ]
    incoming_by_counterparty: dict[str, list[dict[str, Any]]] = {}
    for txn in transactions:
        if txn.get("direction") == "in":
            incoming_by_counterparty.setdefault(str(txn.get("counterparty")), []).append(txn)

    salary_avg = round(mean([float(txn["amount"]) for txn in salary_txns]), 2) if salary_txns else 0
    short_turnarounds = []
    for idx, txn in enumerate(transactions[:-1]):
        next_txn = transactions[idx + 1]
        if (
            txn.get("direction") == "in"
            and next_txn.get("direction") == "out"
            and txn.get("counterparty") == next_txn.get("counterparty")
            and abs(float(txn.get("amount", 0)) - float(next_txn.get("amount", 0))) <= max(1000, float(txn.get("amount", 0)) * 0.05)
        ):
            short_turnarounds.append((idx + 1, idx + 2, txn, next_txn))

    metrics = {
        "salary_avg": salary_avg,
        "salary_count": len(salary_txns),
        "short_turnaround_count": len(short_turnarounds),
        "counterparty_concentration": {
            cp: len(items) for cp, items in incoming_by_counterparty.items() if len(items) >= 2
        },
    }
    if persist:
        fact_tools = _fact_tools(state)
        salary_stats = fact_tools.salary_stats()
        fast_in_fast_out = fact_tools.fast_in_fast_out()
    else:
        salary_amounts = [float(txn["amount"]) for txn in salary_txns]
        salary_by_counterparty: dict[str, list[dict[str, Any]]] = {}
        for txn in salary_txns:
            salary_by_counterparty.setdefault(str(txn.get("counterparty")), []).append(txn)
        salary_stats = {
            "salary_count": len(salary_amounts),
            "salary_avg": salary_avg,
            "salary_min": min(salary_amounts) if salary_amounts else None,
            "salary_max": max(salary_amounts) if salary_amounts else None,
            "counterparties": [
                {
                    "counterparty": counterparty,
                    "txn_count": len(items),
                    "avg_amount": round(
                        mean(float(item["amount"]) for item in items),
                        2,
                    ),
                }
                for counterparty, items in salary_by_counterparty.items()
            ],
        }
        evidence_by_row = {
            item.table_row: item.evidence_id
            for item in state.evidence_spans
            if item.document_type == "bank_statement"
        }
        fast_in_fast_out = [
            {
                "row_in": row_in,
                "row_out": row_out,
                "counterparty": txn_in.get("counterparty"),
                "amount_in": float(txn_in.get("amount", 0)),
                "amount_out": float(txn_out.get("amount", 0)),
                "date_in": txn_in.get("date"),
                "date_out": txn_out.get("date"),
                "evidence_ids": [
                    evidence_by_row[row]
                    for row in (row_in, row_out)
                    if row in evidence_by_row
                ],
            }
            for row_in, row_out, txn_in, txn_out in short_turnarounds
        ]
    if salary_stats.get("salary_count"):
        metrics["salary_avg"] = salary_stats["salary_avg"]
        metrics["salary_count"] = salary_stats["salary_count"]
    metrics["fact_tool_checks"] = {
        "salary_stats": salary_stats,
        "fast_in_fast_out": fast_in_fast_out,
    }
    state.extracted_facts["statement_metrics"] = metrics
    state.add_artifact("statement_metrics", "json", "analyze_bank_statement", metrics)

    if short_turnarounds:
        evidence_ids = []
        evidence_by_row = {e.table_row: e.evidence_id for e in state.evidence_spans if e.document_type == "bank_statement"}
        for row_in, row_out, *_ in short_turnarounds:
            for row in [row_in, row_out]:
                ev_id = evidence_by_row.get(row)
                if ev_id:
                    evidence_ids.append(ev_id)
        state.risk_candidates.append(
            RiskSignal(
                risk_id=new_id("risk"),
                category="cashflow_anomaly",
                severity="high",
                title="疑似贷前集中刷流水或快进快出",
                description="流水中存在同一交易对手大额转入后短期转出的交易组合，余额未形成稳定沉淀，需核实资金来源和交易真实性。",
                evidence_ids=evidence_ids,
                source="statement_analyst_agent",
                suggested_action="建议电话核验交易对手和资金来源，必要时要求补充收入或经营证明。",
                risk_code="CASHFLOW_FAST_IN_OUT",
                rule_id="RULE_STATEMENT_001",
                feature_values={
                    "short_turnaround_count": len(short_turnarounds),
                    "rows": [
                        {
                            "row_in": row_in,
                            "row_out": row_out,
                            "counterparty": txn_in.get("counterparty"),
                            "amount_in": txn_in.get("amount"),
                            "amount_out": txn_out.get("amount"),
                        }
                        for row_in, row_out, txn_in, txn_out in short_turnarounds
                    ],
                },
            )
        )
    if persist:
        _persist_fact_store(state, produced_by="analyze_bank_statement")
    return state


def _in_memory_case_facts(state: ReviewState) -> dict[str, Any]:
    def fields_for(document_type: str) -> dict[str, Any]:
        document = _doc(state, document_type) or {}
        fields = dict(document.get("fields") or {})
        document_id = document.get("document_id")
        fields["_evidence"] = {
            item.text_excerpt.split(":", 1)[0]: item.evidence_id
            for item in state.evidence_spans
            if item.document_id == document_id
            and item.table_row is None
            and ":" in item.text_excerpt
        }
        return fields

    metrics = state.extracted_facts.get("statement_metrics", {})
    checks = metrics.get("fact_tool_checks", {})
    return {
        "application": fields_for("loan_application"),
        "income_proof": fields_for("income_proof"),
        "credit_summary": fields_for("credit_summary"),
        "salary_stats": checks.get("salary_stats", {}),
        "fast_in_fast_out": checks.get("fast_in_fast_out", []),
        "external_verifications": state.extracted_facts.get(
            "external_verifications", []
        ),
        "review_tasks": state.extracted_facts.get("review_tasks", []),
    }


def cross_document_consistency(
    state: ReviewState,
    *,
    persist: bool = True,
) -> ReviewState:
    if persist:
        structured_facts = _fact_tools(state).case_facts()
    else:
        structured_facts = _in_memory_case_facts(state)
    state.extracted_facts["structured_fact_snapshot"] = structured_facts
    state.add_artifact("structured_fact_snapshot", "json", "cross_document_consistency", structured_facts)

    app = structured_facts.get("application") or state.extracted_facts.get("application", {})
    income = structured_facts.get("income_proof") or state.extracted_facts.get("income_proof", {})
    credit = structured_facts.get("credit_summary") or state.extracted_facts.get("credit_summary", {})
    metrics = state.extracted_facts.get("statement_metrics", {})
    evidence = state.evidence_by_id()

    declared_income = float(app.get("declared_monthly_income") or 0)
    proof_income = float(income.get("monthly_income") or 0)
    salary_avg = float(metrics.get("salary_avg") or 0)

    if proof_income and salary_avg and salary_avg < proof_income * 0.5:
        evidence_ids = [
            ev.evidence_id for ev in evidence.values()
            if ev.document_type in {"loan_application", "income_proof", "bank_statement"}
            and (
                "declared_monthly_income" in ev.text_excerpt
                or "monthly_income" in ev.text_excerpt
                or "工资" in ev.text_excerpt
            )
        ][:8]
        state.risk_candidates.append(
            RiskSignal(
                risk_id=new_id("risk"),
                category="income_consistency",
                severity="high",
                title="收入证明金额与稳定工资流水不匹配",
                description=(
                    f"申请/收入证明显示月收入约 {max(declared_income, proof_income):.0f} 元，"
                    f"但工资类入账均值约 {salary_avg:.0f} 元，缺少稳定奖金或补贴入账支持。"
                ),
                evidence_ids=evidence_ids,
                source="consistency_agent",
                suggested_action="建议补充个税、社保、公积金、劳动合同或奖金发放证明，并人工核验单位收入真实性。",
                risk_code="INCOME_PROOF_GT_SALARY_FLOW",
                rule_id="RULE_INCOME_003",
                feature_values={
                    "declared_monthly_income": declared_income,
                    "income_proof_monthly_income": proof_income,
                    "salary_avg": salary_avg,
                    "proof_to_salary_ratio": round(proof_income / salary_avg, 2) if salary_avg else None,
                    "threshold": "salary_avg < income_proof_monthly_income * 0.5",
                },
            )
        )

    used = float(credit.get("credit_card_used_amount") or 0)
    limit = float(credit.get("credit_card_total_limit") or 0)
    inquiry_3m = int(credit.get("inquiry_count_3m") or 0)
    new_loan_3m = int(credit.get("new_loan_count_3m") or 0)
    utilization = used / limit if limit else 0
    if utilization >= 0.7 or inquiry_3m >= 8 or new_loan_3m >= 2:
        evidence_ids = [
            ev.evidence_id for ev in evidence.values()
            if ev.document_type == "credit_summary"
            and any(key in ev.text_excerpt for key in ["credit_card_used_amount", "credit_card_total_limit", "inquiry_count_3m", "new_loan_count_3m"])
        ]
        state.risk_candidates.append(
            RiskSignal(
                risk_id=new_id("risk"),
                category="credit_pressure",
                severity="medium",
                title="征信显示负债压力或近期融资活跃",
                description=(
                    f"信用卡使用率约 {utilization:.0%}，近 3 个月查询 {inquiry_3m} 次，"
                    f"新增贷款 {new_loan_3m} 笔，需核实多头借贷和短期偿债压力。"
                ),
                evidence_ids=evidence_ids,
                source="consistency_agent",
                suggested_action="建议核实申请人未披露负债和近期贷款用途，结合收入稳定性复核还款能力。",
                risk_code="CREDIT_PRESSURE_RECENT_FINANCING",
                rule_id="RULE_CREDIT_002",
                feature_values={
                    "credit_card_used_amount": used,
                    "credit_card_total_limit": limit,
                    "credit_card_utilization": round(utilization, 4),
                    "inquiry_count_3m": inquiry_3m,
                    "new_loan_count_3m": new_loan_3m,
                    "threshold": "utilization >= 0.7 or inquiry_3m >= 8 or new_loan_3m >= 2",
                },
            )
        )

    purpose = str(app.get("loan_purpose") or "")
    transactions = state.extracted_facts.get("statement_transactions", [])
    suspicious_purpose_terms = ["证券", "投资", "借贷", "网贷", "游戏", "博彩", "理财", "期货", "虚拟币"]
    if purpose and any(term in purpose for term in ["装修", "进货", "经营", "教育", "消费", "周转"]):
        suspicious_rows = [
            idx for idx, txn in enumerate(transactions, start=1)
            if txn.get("direction") == "out"
            and any(
                term in str(txn.get("summary", "")) or term in str(txn.get("counterparty", ""))
                for term in suspicious_purpose_terms
            )
        ]
        if suspicious_rows:
            evidence_by_row = {ev.table_row: ev.evidence_id for ev in evidence.values() if ev.document_type == "bank_statement"}
            purpose_evidence = [
                ev.evidence_id for ev in evidence.values()
                if ev.document_type == "loan_application" and "loan_purpose" in ev.text_excerpt
            ]
            row_evidence = [evidence_by_row[row] for row in suspicious_rows if row in evidence_by_row]
            state.risk_candidates.append(
                RiskSignal(
                    risk_id=new_id("risk"),
                    category="purpose_mismatch",
                    severity="medium",
                    title="贷款用途与近期资金流向不匹配",
                    description=(
                        f"申请用途为“{purpose}”，但流水出现与该用途不一致的支出方向，"
                        "需核实贷款资金真实用途和是否存在资金挪用风险。"
                    ),
                    evidence_ids=(purpose_evidence + row_evidence)[:8],
                    source="consistency_agent",
                    suggested_action="建议补充合同、订单、发票或装修/采购协议，并人工核验资金用途合理性。",
                    risk_code="PURPOSE_FLOW_MISMATCH",
                    rule_id="RULE_PURPOSE_002",
                    feature_values={
                        "loan_purpose": purpose,
                        "suspicious_rows": suspicious_rows,
                        "suspicious_terms": suspicious_purpose_terms,
                        "threshold": "purpose is stated but outgoing statement rows contain unrelated investment/lending terms",
                    },
                )
            )
    state.add_artifact("risk_candidates", "json", "cross_document_consistency", [r.category for r in state.risk_candidates])
    if persist:
        _persist_fact_store(state, produced_by="cross_document_consistency")
    return state


def retrieve_policy_refs(state: ReviewState) -> ReviewState:
    search_plan = build_policy_search_plan(state)
    state.extracted_facts["policy_search_plan"] = search_plan
    if not state.risk_candidates:
        state.policy_refs = []
        llm_candidates, llm_metadata = generate_risk_analysis_with_llm(state)
        llm_metadata["merge_summary"] = _merge_llm_risk_candidates(state, llm_candidates)
        state.add_artifact("llm_risk_analysis", "json", "risk_analysis_agent", llm_metadata)
        state.add_artifact("policy_search_plan", "json", "retrieve_policy", search_plan)
        state.add_artifact("policy_refs", "json", "retrieve_policy", [])
        _persist_fact_store(state, produced_by="retrieve_policy")
        return state
    policies = retrieve_policies(search_plan["tags"], query=search_plan["query"], limit=8)
    state.policy_refs = policies
    plans_by_risk = {plan["risk_id"]: plan for plan in search_plan["per_risk"]}
    for risk in state.risk_candidates:
        plan = plans_by_risk.get(risk.risk_id, {})
        matched_policy_ids = [
            policy["policy_id"]
            for policy in policies
            if policy_matches_plan(policy, plan)
        ]
        risk.policy_refs = _dedupe(matched_policy_ids or [policy["policy_id"] for policy in policies])[:3]
    llm_candidates, llm_metadata = generate_risk_analysis_with_llm(state)
    llm_metadata["merge_summary"] = _merge_llm_risk_candidates(state, llm_candidates)
    state.add_artifact("llm_risk_analysis", "json", "risk_analysis_agent", llm_metadata)
    _attach_policy_match_reasons(state)
    state.add_artifact("policy_search_plan", "json", "retrieve_policy", search_plan)
    state.add_artifact("policy_refs", "json", "retrieve_policy", policies)
    _persist_fact_store(state, produced_by="retrieve_policy")
    return state


def external_sag_handoff(state: ReviewState) -> ReviewState:
    """Publish policy search intent without querying the project's legacy RAG."""
    search_plan = build_policy_search_plan(state)
    state.extracted_facts["policy_search_plan"] = search_plan
    state.extracted_facts["knowledge_mode"] = "external_sag"
    state.policy_refs = []
    for risk in state.risk_candidates:
        risk.policy_refs = []
    state.add_artifact("policy_search_plan", "json", "external_sag_handoff", search_plan)
    state.add_artifact(
        "policy_refs",
        "json",
        "external_sag_handoff",
        {"knowledge_mode": "external_sag", "items": []},
    )
    _persist_fact_store(state, produced_by="external_sag_handoff")
    return state


def risk_critic(state: ReviewState) -> ReviewState:
    critic_reviews, critic_metadata = generate_evidence_critic_with_llm(state)
    state.extracted_facts["evidence_citation_critic"] = critic_reviews
    critic_metadata["human_review_targets"] = [
        review["risk_id"] for review in critic_reviews if review.get("needs_human_review")
    ]
    state.add_artifact("evidence_citation_critic", "json", "evidence_citation_critic_agent", {
        "metadata": critic_metadata,
        "reviews": critic_reviews,
    })

    high_or_missing = [
        risk.risk_id for risk in state.risk_candidates
        if risk.severity == "high" or not risk.evidence_ids
    ]
    critic_targets = [review["risk_id"] for review in critic_reviews if review.get("needs_human_review")]
    review_targets = _dedupe([*high_or_missing, *critic_targets])
    if review_targets:
        state.human_review_requests.append(
            HumanReviewRequest(
                request_id=new_id("review"),
                reason="高风险、证据不足或证据质检提示的风险点需要人工复核",
                target_ids=review_targets,
            )
        )
    state.add_artifact("human_review_requests", "json", "risk_critic", [r.request_id for r in state.human_review_requests])
    return state


def plan_review_tasks(state: ReviewState, *, persist: bool = True) -> ReviewState:
    verifications = state.extracted_facts.get("external_verification_summary") or {}
    all_external_passed = bool(verifications.get("all_passed"))
    has_business_risks = any(
        risk.category not in {"missing_document", "external_verification_mismatch"}
        for risk in state.risk_candidates
    )
    composite = {
        "summary": "",
        "all_external_checks_passed": all_external_passed,
        "risk_signal_count": len(state.risk_candidates),
        "reasoning_boundary": (
            "外部接口负责验真和字段一致性；Copilot 负责把接口结果、结构化规则信号、"
            "流水/征信/用途/经营背景组织成可复核的业务判断。"
        ),
        "requires_manual_review": bool(state.risk_candidates),
    }
    if all_external_passed and has_business_risks:
        composite["summary"] = (
            "外部核验结果整体通过，但仍存在收入、流水、征信、用途或经营逻辑层面的风险信号。"
            "接口通过只能说明材料/主体/票据等单点结果较可信，不能证明还款能力稳定或贷款用途合理。"
        )
    elif verifications.get("failed_or_warn_count"):
        composite["summary"] = "外部核验存在不一致或待复核结果，应先回查来源系统，再结合业务风险继续审核。"
    elif state.risk_candidates:
        composite["summary"] = "系统识别到业务风险信号，需要人工复核证据链和补件材料。"
    else:
        composite["summary"] = "当前未形成明显风险信号，但仍需信审员按制度完成抽样复核。"

    tasks: list[dict[str, Any]] = []
    phone_questions: list[dict[str, Any]] = []
    for risk in state.risk_candidates:
        risk_tasks, risk_questions = _tasks_for_risk(risk)
        tasks.extend(risk_tasks)
        phone_questions.extend(risk_questions)

    state.extracted_facts["composite_judgement"] = composite
    state.extracted_facts["review_tasks"] = tasks
    state.extracted_facts["phone_verification_questions"] = phone_questions
    state.add_artifact("composite_judgement", "json", "review_task_planner", composite)
    state.add_artifact("review_tasks", "json", "review_task_planner", tasks)
    state.add_artifact("phone_verification_questions", "json", "review_task_planner", phone_questions)
    if tasks:
        target_ids = _dedupe([target for task in tasks for target in task.get("target_ids", [])])
        state.human_review_requests.append(
            HumanReviewRequest(
                request_id=new_id("review"),
                reason="系统已生成补件、电话核验或人工复核任务，需信审员处理后闭环。",
                target_ids=target_ids,
            )
        )
    if persist:
        _persist_fact_store(state, produced_by="review_task_planner")
    return state


def _base_task(
    *,
    task_type: str,
    title: str,
    description: str,
    risk: RiskSignal,
    priority: str,
    owner_role: str,
) -> dict[str, Any]:
    return {
        "task_id": new_id("task"),
        "task_type": task_type,
        "title": title,
        "description": description,
        "status": "pending",
        "priority": priority,
        "owner_role": owner_role,
        "target_ids": [risk.risk_id],
        "evidence_ids": risk.evidence_ids[:5],
        "risk_category": risk.category,
        "risk_code": risk.risk_code,
        "generated_by": "review_task_planner",
        "created_at": utc_now_iso(),
    }


def _base_question(
    *,
    target_role: str,
    question: str,
    purpose: str,
    risk: RiskSignal,
) -> dict[str, Any]:
    return {
        "question_id": new_id("q"),
        "target_role": target_role,
        "question": question,
        "purpose": purpose,
        "risk_ids": [risk.risk_id],
        "evidence_ids": risk.evidence_ids[:5],
        "risk_code": risk.risk_code,
        "generated_by": "review_task_planner",
    }


def _tasks_for_risk(risk: RiskSignal) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tasks: list[dict[str, Any]] = []
    questions: list[dict[str, Any]] = []
    if risk.category == "income_consistency":
        tasks.append(_base_task(
            task_type="supplement",
            title="补充收入真实性材料",
            description="要求补充近 6-12 个月个税、社保、公积金、劳动合同、奖金/提成发放证明或工资卡完整流水。",
            risk=risk,
            priority="high",
            owner_role="客户经理",
        ))
        questions.append(_base_question(
            target_role="用人单位/HR",
            question="请核实申请人当前岗位、入职时间、固定工资、奖金/提成发放周期和近 6 个月实际发放区间。",
            purpose="验证收入证明金额是否有稳定、持续、可解释的入账来源。",
            risk=risk,
        ))
    elif risk.category == "cashflow_anomaly":
        tasks.append(_base_task(
            task_type="supplement",
            title="补充大额转入转出交易背景",
            description="要求提供交易对手关系说明、合同/借据/聊天记录/付款凭证，并说明资金是否属于临时过账。",
            risk=risk,
            priority="high",
            owner_role="客户经理",
        ))
        questions.append(_base_question(
            target_role="交易对手",
            question="请说明该笔大额转入转出的真实交易背景、双方关系、资金用途和是否存在短期归还约定。",
            purpose="核实是否存在贷前刷流水、循环转账或包装流水。",
            risk=risk,
        ))
    elif risk.category == "credit_pressure":
        tasks.append(_base_task(
            task_type="manual_review",
            title="复核近期融资和未披露负债",
            description="核对申请表披露负债与征信余额差异，要求说明近 3 个月查询和新增贷款用途。",
            risk=risk,
            priority="medium",
            owner_role="信审员",
        ))
        questions.append(_base_question(
            target_role="借款人",
            question="请逐项说明近 3 个月征信查询原因、新增贷款用途和当前月还款压力。",
            purpose="确认多头借贷和短期偿债压力是否影响第一还款来源。",
            risk=risk,
        ))
    elif risk.category == "purpose_mismatch":
        tasks.append(_base_task(
            task_type="supplement",
            title="补充用途真实性材料",
            description="要求补充采购/装修/经营合同、订单、发票、物流单、付款计划或上下游交易证明。",
            risk=risk,
            priority="medium",
            owner_role="客户经理",
        ))
        questions.append(_base_question(
            target_role="借款人",
            question="请说明贷款资金具体用途、收款对象、付款时间表，以及流水中非经营/非用途相关支出的原因。",
            purpose="核实贷款用途是否合理，是否存在资金挪用或借新还旧。",
            risk=risk,
        ))
    elif risk.category == "external_verification_mismatch":
        tasks.append(_base_task(
            task_type="verification_recheck",
            title="回查外部核验异常结果",
            description="回查二维码查验、身份/工商/司法/票据/流水验真等来源系统原始结果，必要时重新触发核验。",
            risk=risk,
            priority="high",
            owner_role="运营/客户经理",
        ))
    else:
        tasks.append(_base_task(
            task_type="manual_review",
            title="人工复核风险证据链",
            description="核对风险点对应证据、政策依据和客户解释，判断是否需要补件或升级审批。",
            risk=risk,
            priority="medium",
            owner_role="信审员",
        ))
    return tasks, questions


def evidence_guardrail(state: ReviewState) -> ReviewState:
    return validate_risk_evidence(state)


def draft_report(state: ReviewState) -> ReviewState:
    fallback_report = _draft_template_report(state)
    report, llm_metadata = generate_report_with_llm(state, fallback_report)
    state.report_draft = report
    state.add_artifact("llm_report_generation", "json", "report_agent", llm_metadata)
    state.add_artifact("report_draft", "markdown", "draft_report", state.report_draft)
    return state


def _draft_template_report(state: ReviewState) -> str:
    app = state.extracted_facts.get("application", {})
    verification_summary = state.extracted_facts.get("external_verification_summary") or {}
    composite = state.extracted_facts.get("composite_judgement") or {}
    review_tasks = state.extracted_facts.get("review_tasks") or []
    phone_questions = state.extracted_facts.get("phone_verification_questions") or []
    lines = [
        "# 信贷材料智能审核报告草稿",
        "",
        "## 案件摘要",
        f"- 申请人：{app.get('applicant_name', '未知')}",
        f"- 贷款用途：{app.get('loan_purpose', '未填写')}",
        f"- 申请金额：{app.get('loan_amount', '未知')} 元",
        "",
        "## 外部核验结果摘要",
    ]
    if verification_summary.get("check_count"):
        counts = verification_summary.get("status_counts", {})
        lines.extend([
            f"- 核验接口数：{verification_summary.get('check_count')}",
            f"- 通过：{counts.get('pass', 0)}；异常/不一致：{counts.get('fail', 0)}；需复核：{counts.get('warn', 0)}；未知：{counts.get('unknown', 0)}",
            "- 说明：外部接口负责材料/主体/票据/流水等单点验真，接口通过不等于还款能力或用途合理。",
        ])
    else:
        lines.append("- 当前案件未提供外部核验接口结果，需以已上传材料和人工核验为准。")
    lines.extend([
        "",
        "## Copilot 综合研判",
        f"- {composite.get('summary', '系统已完成材料、流水、征信和政策依据的初步整理，需信审员复核。')}",
        f"- 边界：{composite.get('reasoning_boundary', 'Copilot 不替代外部接口验真，也不做最终审批决策。')}",
        "",
        "## 风险提示",
    ]
    )
    if not state.risk_candidates:
        lines.append("- 未识别到重大风险点，仍需信审员人工复核原始材料。")
    evidence_map = state.evidence_by_id()
    policy_map = {p["policy_id"]: p for p in state.policy_refs}
    for risk in state.risk_candidates:
        lines.extend([
            f"### {risk.title}",
            f"- 风险等级：{risk.severity}",
            f"- 风险说明：{risk.description}",
            f"- 建议动作：{risk.suggested_action}",
            "- 证据：",
        ])
        for ev_id in risk.evidence_ids:
            ev = evidence_map.get(ev_id)
            if ev:
                loc = f"row {ev.table_row}" if ev.table_row else "field"
                lines.append(f"  - `{ev.evidence_id}` {ev.document_type} {loc}: {ev.text_excerpt}")
        if risk.policy_refs:
            lines.append("- 依据：")
            for policy_id in risk.policy_refs:
                policy = policy_map.get(policy_id)
                if policy:
                    lines.append(f"  - `{policy_id}` {policy['title']}：{policy['text']}")
                    reason = policy.get("_match_reasons", {}).get(risk.risk_id)
                    if reason:
                        lines.append(f"    - 引用解释：{reason}")
        lines.append("")
    lines.extend([
        "## 补件与核验任务",
    ])
    if review_tasks:
        for task in review_tasks:
            lines.append(
                f"- [{task.get('status', 'pending')}] {task.get('title')} "
                f"({task.get('task_type')} / {task.get('owner_role')} / {task.get('priority')}): {task.get('description')}"
            )
    else:
        lines.append("- 暂无自动生成的补件或核验任务。")
    lines.extend([
        "",
        "## 电话核验问题",
    ])
    if phone_questions:
        for item in phone_questions:
            lines.append(f"- 面向{item.get('target_role')}：{item.get('question')}（目的：{item.get('purpose')}）")
    else:
        lines.append("- 暂无自动生成的电话核验问题。")
    lines.extend([
        "",
        "## 人工复核",
        "- 本报告仅为信审员 Copilot 草稿，不构成自动审批结论。",
        "- 最终审批、拒绝、补件、额度和利率由人工完成。",
    ])
    return "\n".join(lines)


def report_guardrail(state: ReviewState) -> ReviewState:
    return validate_no_auto_decision(state)


def build_credit_review_nodes(knowledge_mode: str = "legacy"):
    if knowledge_mode not in {"legacy", "external_sag"}:
        raise ValueError(f"unsupported knowledge_mode: {knowledge_mode}")
    policy_node = external_sag_handoff if knowledge_mode == "external_sag" else retrieve_policy_refs
    return [
        ("intake_documents", intake_documents),
        ("parse_documents", parse_documents),
        ("extract_facts", extract_facts),
        ("analyze_external_verifications", analyze_external_verifications),
        ("analyze_bank_statement", analyze_bank_statement),
        ("cross_document_consistency", cross_document_consistency),
        ("external_sag_handoff" if knowledge_mode == "external_sag" else "retrieve_policy", policy_node),
        ("risk_critic", risk_critic),
        ("plan_review_tasks", plan_review_tasks),
        ("evidence_guardrail", evidence_guardrail),
        ("draft_report", draft_report),
        ("report_guardrail", report_guardrail),
    ]
