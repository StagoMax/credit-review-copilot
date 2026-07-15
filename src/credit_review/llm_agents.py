from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from review_harness.guardrails import AUTO_DECISION_TERMS
from review_harness.models import ReviewState

from .llm_client import OpenAICompatibleClient, load_llm_config
from .privacy import deidentify_llm_context, find_llm_pii_leaks
from .serialization import to_plain


def _block_unsafe_llm_egress(metadata: dict[str, Any], context: dict[str, Any]) -> bool:
    violations = find_llm_pii_leaks(context)
    if not violations:
        return False
    metadata["egress_blocked"] = True
    metadata["egress_violations"] = violations
    metadata["fallback_reason"] = "LLM request blocked by PII egress guard."
    return True


def _record_llm_response_metadata(metadata: dict[str, Any], response: str) -> None:
    metadata["response_chars"] = len(response)
    metadata["response_sha256"] = hashlib.sha256(response.encode("utf-8")).hexdigest()


def _safe_llm_failure(exc: Exception) -> str:
    return f"LLM request failed: {type(exc).__name__}"


def generate_risk_analysis_with_llm(state: ReviewState) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    config = load_llm_config(agent_name="risk_analysis_agent")
    metadata: dict[str, Any] = {
        **config.public_status(),
        "agent": "risk_analysis_agent",
        "used": False,
        "fallback_used": True,
        "fallback_reason": config.disabled_reason,
        "candidate_count": 0,
    }
    if not config.enabled:
        return [], metadata

    context = build_risk_analysis_context(state)
    if _block_unsafe_llm_egress(metadata, context):
        return [], metadata
    context_json = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    metadata["prompt_context_chars"] = len(context_json)
    messages = [
        {
            "role": "system",
            "content": (
                "你是银行/消费金融信审风险分析智能体。"
                "你只能基于输入 JSON 中的事实、证据、baseline 风险和政策依据进行分析。"
                "你的输出必须是 JSON 对象，不要输出 Markdown。"
                "每个风险卡必须引用已有 evidence_id；不得编造 evidence_id、policy_id、材料字段或交易。"
                "你可以改写/补充 baseline 风险，也可以新增传统规则未覆盖但证据明确的风险提示。"
                "baseline 风险中的 risk_code、rule_id、feature_values 是结构化风控信号，"
                "你不能把它们当作最终审批结论，只能用于解释和组织证据。"
                "不得输出自动审批、自动拒绝、放款、额度或利率结论。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请输出如下 JSON："
                "{\"risk_cards\":[{\"category\":\"income_consistency\","
                "\"severity\":\"high|medium|low|info\",\"title\":\"...\","
                "\"description\":\"...\",\"evidence_ids\":[\"ev_xxx\"],"
                "\"policy_refs\":[\"policy_xxx\"],\"suggested_action\":\"...\","
                "\"agent_reasoning\":\"为什么该风险值得信审员复核\"}]}。"
                "如果没有新增或需要改写的风险，返回 {\"risk_cards\":[]}。\n\n"
                f"{context_json}"
            ),
        },
    ]

    raw_response = ""
    try:
        raw_response = OpenAICompatibleClient(config).chat(messages, json_mode=True)
        parsed = _loads_json_object(raw_response)
    except Exception as exc:  # pragma: no cover - integration fallback behavior
        metadata["fallback_reason"] = _safe_llm_failure(exc)
        if raw_response:
            _record_llm_response_metadata(metadata, raw_response)
        return [], metadata

    risk_cards = parsed.get("risk_cards") if isinstance(parsed, dict) else None
    if not isinstance(risk_cards, list):
        metadata["fallback_reason"] = "LLM risk response missing risk_cards list."
        _record_llm_response_metadata(metadata, raw_response)
        return [], metadata

    metadata["used"] = True
    metadata["fallback_used"] = False
    metadata["fallback_reason"] = None
    metadata["candidate_count"] = len(risk_cards)
    _record_llm_response_metadata(metadata, raw_response)
    return [item for item in risk_cards if isinstance(item, dict)], metadata


def generate_evidence_critic_with_llm(state: ReviewState) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    fallback_reviews = build_deterministic_evidence_reviews(state)
    config = load_llm_config(agent_name="evidence_citation_critic_agent")
    metadata: dict[str, Any] = {
        **config.public_status(),
        "agent": "evidence_citation_critic_agent",
        "used": False,
        "fallback_used": True,
        "fallback_reason": config.disabled_reason,
        "review_count": len(fallback_reviews),
    }
    if not config.enabled:
        return fallback_reviews, metadata

    context = build_evidence_critic_context(state)
    if _block_unsafe_llm_egress(metadata, context):
        return fallback_reviews, metadata
    context_json = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    metadata["prompt_context_chars"] = len(context_json)
    messages = [
        {
            "role": "system",
            "content": (
                "你是信贷审核 Copilot 的证据引用质检智能体。"
                "你只检查风险卡是否被给定 evidence_id 和 policy_id 支撑，不新增风险。"
                "输出必须是 JSON 对象，不要输出 Markdown。"
                "每条 review 的 risk_id 必须来自输入 risk_cards。"
                "如果风险描述包含证据没有直接支持的推断，请放入 unsupported_claims。"
                "如果证据不足、政策引用不匹配或存在无依据推断，应将 needs_human_review 设为 true。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请输出如下 JSON："
                "{\"reviews\":[{\"risk_id\":\"risk_xxx\",\"evidence_grounded\":true,"
                "\"policy_grounded\":true,\"unsupported_claims\":[],"
                "\"needs_human_review\":false,\"critic_comment\":\"...\"}]}。\n\n"
                f"{context_json}"
            ),
        },
    ]

    raw_response = ""
    try:
        raw_response = OpenAICompatibleClient(config).chat(messages, json_mode=True)
        parsed = _loads_json_object(raw_response)
    except Exception as exc:  # pragma: no cover - integration fallback behavior
        metadata["fallback_reason"] = _safe_llm_failure(exc)
        if raw_response:
            _record_llm_response_metadata(metadata, raw_response)
        return fallback_reviews, metadata

    reviews = parsed.get("reviews") if isinstance(parsed, dict) else None
    if not isinstance(reviews, list):
        metadata["fallback_reason"] = "LLM critic response missing reviews list."
        _record_llm_response_metadata(metadata, raw_response)
        return fallback_reviews, metadata

    normalized_reviews, validation_summary = _normalize_critic_reviews(state, reviews, fallback_reviews)
    metadata["used"] = True
    metadata["fallback_used"] = False
    metadata["fallback_reason"] = None
    metadata["review_count"] = len(normalized_reviews)
    metadata["validation_summary"] = validation_summary
    _record_llm_response_metadata(metadata, raw_response)
    return normalized_reviews, metadata


def generate_report_with_llm(state: ReviewState, fallback_report: str) -> tuple[str, dict[str, Any]]:
    config = load_llm_config(agent_name="report_agent")
    metadata: dict[str, Any] = {
        **config.public_status(),
        "agent": "report_agent",
        "used": False,
        "fallback_used": True,
        "fallback_reason": config.disabled_reason,
    }
    if not config.enabled:
        return fallback_report, metadata

    context = build_report_context(state, compact=True)
    if _block_unsafe_llm_egress(metadata, context):
        return fallback_report, metadata
    metadata["context_summary"] = {
        "risk_count": len(context["risk_cards"]),
        "policy_count": len(context["policy_refs"]),
        "evidence_count": sum(len(risk["evidence"]) for risk in context["risk_cards"]),
    }
    context_json = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    metadata["prompt_context_chars"] = len(context_json)
    messages = [
        {
            "role": "system",
            "content": (
                "你是银行/消费金融信审员 Copilot 的报告智能体。"
                "你的任务是基于输入的结构化事实、风险候选、证据片段和政策依据，"
                "生成可供人工信审员复核的中文审核报告草稿。"
                "必须遵守：只基于输入材料，不编造事实；每个风险点必须引用 evidence_id；"
                "有政策依据时引用 policy_id；不得输出自动审批、自动拒绝、放款、额度、利率等最终决策；"
                "结论只能表述为风险提示、补件建议、核验建议和人工复核建议。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请根据以下 JSON 上下文生成 Markdown 报告。"
                "报告结构建议包含：案件摘要、核心风险判断、逐项风险分析、证据链、政策依据、补件/核验建议、人工复核提示。"
                "请控制在 1200-1800 个中文字符，语言像真实信审员复核意见，不要照抄 JSON。\n\n"
                f"{context_json}"
            ),
        },
    ]

    try:
        report = OpenAICompatibleClient(config).chat(messages)
    except Exception as exc:  # pragma: no cover - covered by integration fallback behavior
        metadata["fallback_reason"] = _safe_llm_failure(exc)
        return fallback_report, metadata

    forbidden_hits = [term for term in AUTO_DECISION_TERMS if term in report]
    if forbidden_hits:
        metadata["fallback_reason"] = f"LLM report contained forbidden auto-decision terms: {', '.join(forbidden_hits)}"
        metadata["guardrail_hits"] = forbidden_hits
        return fallback_report, metadata

    metadata["used"] = True
    metadata["fallback_used"] = False
    metadata["fallback_reason"] = None
    _record_llm_response_metadata(metadata, report)
    return report, metadata


def build_deterministic_evidence_reviews(state: ReviewState) -> list[dict[str, Any]]:
    evidence_ids = set(state.evidence_by_id())
    policy_ids = {str(policy.get("policy_id")) for policy in state.policy_refs if policy.get("policy_id")}
    reviews = []
    for risk in state.risk_candidates:
        missing_evidence = [ev_id for ev_id in risk.evidence_ids if ev_id not in evidence_ids]
        missing_policy = [policy_id for policy_id in risk.policy_refs if policy_id not in policy_ids]
        evidence_grounded = bool(risk.evidence_ids) and not missing_evidence
        policy_grounded = not missing_policy
        needs_human_review = risk.severity == "high" or not evidence_grounded or not policy_grounded
        unsupported_claims = []
        if not risk.evidence_ids:
            unsupported_claims.append("风险卡没有绑定 evidence_id。")
        if missing_evidence:
            unsupported_claims.append(f"存在无效 evidence_id: {', '.join(missing_evidence)}。")
        if missing_policy:
            unsupported_claims.append(f"存在无效 policy_id: {', '.join(missing_policy)}。")
        reviews.append(
            {
                "risk_id": risk.risk_id,
                "category": risk.category,
                "evidence_grounded": evidence_grounded,
                "policy_grounded": policy_grounded,
                "unsupported_claims": unsupported_claims,
                "needs_human_review": needs_human_review,
                "critic_comment": "确定性证据校验通过。" if not unsupported_claims else "证据或政策引用需要人工复核。",
                "source": "deterministic_evidence_critic",
            }
        )
    return reviews


def build_evidence_critic_context(state: ReviewState) -> dict[str, Any]:
    evidence_map = state.evidence_by_id()
    policy_map = {policy["policy_id"]: policy for policy in state.policy_refs}
    risk_cards = []
    for risk in state.risk_candidates:
        risk_cards.append(
            {
                "risk_id": risk.risk_id,
                "category": risk.category,
                "risk_code": risk.risk_code,
                "rule_id": risk.rule_id,
                "feature_values": risk.feature_values,
                "severity": risk.severity,
                "title": risk.title,
                "description": risk.description,
                "suggested_action": risk.suggested_action,
                "evidence": [
                    {
                        "evidence_id": ev_id,
                        "document_type": evidence_map[ev_id].document_type,
                        "location": f"row {evidence_map[ev_id].table_row}" if evidence_map[ev_id].table_row else "field",
                        "text_excerpt": _truncate(evidence_map[ev_id].text_excerpt, 220),
                    }
                    for ev_id in risk.evidence_ids
                    if ev_id in evidence_map
                ],
                "policy_refs": [
                    {
                        "policy_id": policy_id,
                        "title": policy_map.get(policy_id, {}).get("title"),
                        "text": _truncate(str(policy_map.get(policy_id, {}).get("text", "")), 220),
                    }
                    for policy_id in risk.policy_refs
                ],
            }
        )
    return {
        "risk_cards": risk_cards,
        "available_risk_ids": [risk.risk_id for risk in state.risk_candidates],
        "available_evidence_ids": list(evidence_map),
        "available_policy_ids": list(policy_map),
        "review_rules": [
            "风险描述中的事实必须能从 evidence.text_excerpt 直接或合理推出。",
            "policy_refs 只证明审核口径，不替代材料证据。",
            "如果风险卡只是提示需人工核验但证据不充分，应标记 needs_human_review=true。",
            "不要新增 risk_id，不要输出审批结论。",
        ],
    }


def build_risk_analysis_context(state: ReviewState) -> dict[str, Any]:
    evidence_map = state.evidence_by_id()
    structured_facts = state.extracted_facts.get("structured_fact_snapshot") or {}
    application = structured_facts.get("application") or state.extracted_facts.get("application", {})

    evidence_pool = []
    for evidence in state.evidence_spans[:32]:
        evidence_pool.append(
            {
                "evidence_id": evidence.evidence_id,
                "document_type": evidence.document_type,
                "location": f"row {evidence.table_row}" if evidence.table_row else "field",
                "text_excerpt": _truncate(evidence.text_excerpt, 180),
            }
        )

    baseline_risks = []
    for risk in state.risk_candidates:
        baseline_risks.append(
            {
                "risk_id": risk.risk_id,
                "category": risk.category,
                "risk_code": risk.risk_code,
                "rule_id": risk.rule_id,
                "feature_values": risk.feature_values,
                "severity": risk.severity,
                "title": risk.title,
                "description": risk.description,
                "evidence_ids": risk.evidence_ids,
                "policy_refs": risk.policy_refs,
                "suggested_action": risk.suggested_action,
                "source": risk.source,
                "evidence_excerpt": [
                    {
                        "evidence_id": ev_id,
                        "text_excerpt": _truncate(evidence_map[ev_id].text_excerpt, 180),
                    }
                    for ev_id in risk.evidence_ids
                    if ev_id in evidence_map
                ],
            }
        )

    context = {
        "case": {
            "run_id": state.run_id,
            "case_id": state.case_id,
            "applicant_name": application.get("applicant_name"),
            "loan_amount": application.get("loan_amount"),
            "loan_purpose": application.get("loan_purpose"),
        },
        "structured_facts": {
            "application": application,
            "income_proof": structured_facts.get("income_proof") or state.extracted_facts.get("income_proof", {}),
            "credit_summary": structured_facts.get("credit_summary") or state.extracted_facts.get("credit_summary", {}),
            "salary_stats": _compact_salary_stats(
                structured_facts.get("salary_stats") or state.extracted_facts.get("statement_metrics", {})
            ),
            "fast_in_fast_out": structured_facts.get("fast_in_fast_out")
            or state.extracted_facts.get("statement_metrics", {}).get("fact_tool_checks", {}).get("fast_in_fast_out", []),
            "external_verifications": state.extracted_facts.get("external_verifications", []),
            "external_verification_summary": state.extracted_facts.get("external_verification_summary", {}),
        },
        "baseline_risks": baseline_risks,
        "evidence_pool": evidence_pool,
        "policy_refs": [
            {
                "policy_id": policy.get("policy_id"),
                "title": policy.get("title"),
                "source": policy.get("source"),
                "text": _truncate(str(policy.get("text", "")), 240),
            }
            for policy in state.policy_refs[:8]
        ],
        "available_evidence_ids": list(evidence_map)[:64],
        "available_policy_ids": [policy.get("policy_id") for policy in state.policy_refs[:12]],
        "constraints": [
            "risk_cards 中 evidence_ids 必须来自 available_evidence_ids。",
            "policy_refs 必须来自 available_policy_ids，可以为空。",
            "不要输出自动审批或拒绝建议。",
        ],
    }
    return deidentify_llm_context(context, case_id=state.case_id)


def build_report_context(state: ReviewState, *, compact: bool = False) -> dict[str, Any]:
    evidence_map = state.evidence_by_id()
    policy_map = {policy["policy_id"]: policy for policy in state.policy_refs}
    structured_facts = state.extracted_facts.get("structured_fact_snapshot") or {}
    application = structured_facts.get("application") or state.extracted_facts.get("application", {})

    risk_cards = []
    for risk in state.risk_candidates:
        evidence_items = []
        evidence_limit = 5 if compact else len(risk.evidence_ids)
        for ev_id in risk.evidence_ids[:evidence_limit]:
            evidence = evidence_map.get(ev_id)
            if not evidence:
                continue
            item = {
                "evidence_id": evidence.evidence_id,
                "document_type": evidence.document_type,
                "location": f"row {evidence.table_row}" if evidence.table_row else "field",
                "text_excerpt": _truncate(evidence.text_excerpt, 180 if compact else 500),
            }
            if not compact:
                item["parsed_value"] = to_plain(evidence.parsed_value)
            evidence_items.append(item)
        policy_items = []
        policy_limit = 2 if compact else len(risk.policy_refs)
        for policy_id in risk.policy_refs[:policy_limit]:
            policy = policy_map.get(policy_id)
            if not policy:
                continue
            policy_items.append(
                {
                    "policy_id": policy_id,
                    "title": policy.get("title"),
                    "text": _truncate(str(policy.get("text", "")), 220 if compact else 420),
                    "source": policy.get("source"),
                    "match_reason": policy.get("_match_reasons", {}).get(risk.risk_id),
                }
            )
        risk_cards.append(
            {
                "risk_id": risk.risk_id,
                "category": risk.category,
                "risk_code": risk.risk_code,
                "rule_id": risk.rule_id,
                "feature_values": risk.feature_values,
                "severity": risk.severity,
                "baseline_title": risk.title,
                "baseline_description": risk.description,
                "baseline_suggested_action": risk.suggested_action,
                "evidence": evidence_items,
                "policy_refs": policy_items,
            }
        )

    context = {
        "case": {
            "run_id": state.run_id,
            "case_id": state.case_id,
            "domain": state.domain,
            "applicant_name": application.get("applicant_name"),
            "loan_amount": application.get("loan_amount"),
            "loan_purpose": application.get("loan_purpose"),
        },
        "material_completeness": state.extracted_facts.get("material_completeness"),
        "external_verifications": state.extracted_facts.get("external_verifications", []),
        "external_verification_summary": state.extracted_facts.get("external_verification_summary", {}),
        "composite_judgement": state.extracted_facts.get("composite_judgement", {}),
        "review_tasks": state.extracted_facts.get("review_tasks", []),
        "phone_verification_questions": state.extracted_facts.get("phone_verification_questions", []),
        "structured_facts": {
            "application": application,
            "income_proof": structured_facts.get("income_proof") or state.extracted_facts.get("income_proof", {}),
            "credit_summary": structured_facts.get("credit_summary") or state.extracted_facts.get("credit_summary", {}),
            "salary_stats": _compact_salary_stats(
                structured_facts.get("salary_stats") or state.extracted_facts.get("statement_metrics", {})
            ),
            "fast_in_fast_out": structured_facts.get("fast_in_fast_out")
            or state.extracted_facts.get("statement_metrics", {}).get("fact_tool_checks", {}).get("fast_in_fast_out", []),
        },
        "risk_cards": risk_cards,
        "policy_refs": [
            {
                "policy_id": policy.get("policy_id"),
                "title": policy.get("title"),
                "source": policy.get("source"),
                "text": _truncate(str(policy.get("text", "")), 220 if compact else 360),
            }
            for policy in state.policy_refs[:5 if compact else 8]
        ],
        "human_review_requests": [to_plain(request) for request in state.human_review_requests],
        "report_boundaries": [
            "报告只作为信审员 Copilot 草稿。",
            "最终审批、拒绝、补件、额度和利率必须由人工完成。",
            "不得生成无 evidence_id 支撑的新风险事实。",
        ],
    }
    return deidentify_llm_context(context, case_id=state.case_id)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _loads_json_object(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?", "", stripped, flags=re.IGNORECASE).strip()
        stripped = re.sub(r"```$", "", stripped).strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", stripped, flags=re.DOTALL)
        if not match:
            raise
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("LLM response must be a JSON object.")
    return parsed


def _normalize_critic_reviews(
    state: ReviewState,
    reviews: list[Any],
    fallback_reviews: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    valid_risk_ids = {risk.risk_id for risk in state.risk_candidates}
    fallback_by_risk_id = {review["risk_id"]: review for review in fallback_reviews}
    normalized_by_risk_id: dict[str, dict[str, Any]] = {}
    rejected = []
    for review in reviews:
        if not isinstance(review, dict):
            rejected.append({"reason": "review_not_object"})
            continue
        risk_id = str(review.get("risk_id", "")).strip()
        if risk_id not in valid_risk_ids:
            rejected.append({"risk_id": risk_id, "reason": "unknown_risk_id"})
            continue
        fallback = fallback_by_risk_id[risk_id]
        unsupported_claims = review.get("unsupported_claims")
        if not isinstance(unsupported_claims, list):
            unsupported_claims = []
        unsupported_claims = [
            _truncate(str(item).strip(), 180)
            for item in unsupported_claims
            if str(item).strip()
        ][:5]
        normalized_by_risk_id[risk_id] = {
            "risk_id": risk_id,
            "category": fallback["category"],
            "evidence_grounded": _as_bool(review.get("evidence_grounded"), fallback["evidence_grounded"]),
            "policy_grounded": _as_bool(review.get("policy_grounded"), fallback["policy_grounded"]),
            "unsupported_claims": unsupported_claims,
            "needs_human_review": _as_bool(review.get("needs_human_review"), fallback["needs_human_review"]),
            "critic_comment": _truncate(str(review.get("critic_comment") or fallback["critic_comment"]).strip(), 360),
            "source": "llm_evidence_citation_critic_agent",
        }

    for risk_id, fallback in fallback_by_risk_id.items():
        normalized_by_risk_id.setdefault(risk_id, fallback)

    return list(normalized_by_risk_id.values()), {
        "accepted_count": len(normalized_by_risk_id),
        "rejected_count": len(rejected),
        "rejected": rejected,
    }


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "是"}:
            return True
        if lowered in {"false", "0", "no", "否"}:
            return False
    return default


def _compact_salary_stats(value: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "salary_count",
        "salary_avg",
        "salary_min",
        "salary_max",
        "short_turnaround_count",
        "counterparty_concentration",
    ]
    return {key: value.get(key) for key in keys if key in value}
