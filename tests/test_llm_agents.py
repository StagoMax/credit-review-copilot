from __future__ import annotations

import json
import re
from pathlib import Path

from credit_review.domain import build_runner
from credit_review.llm_agents import generate_risk_analysis_with_llm
from credit_review.sample_data import get_sample_case


class FakeOpenAICompatibleClient:
    def __init__(self, config):
        self.config = config

    def chat(self, messages, **kwargs):
        assert messages[0]["role"] == "system"
        assert "evidence_id" in messages[1]["content"]
        return """# 信贷材料智能审核报告草稿

## 案件摘要
- LLM_TEST_MARKER：本报告由报告智能体基于事实层、证据链和政策引用生成。

## 核心风险判断
- 收入证明金额与稳定工资流水之间存在明显差异，需人工复核还款能力。
- 流水存在同交易对手短期转入转出组合，需核验资金来源。

## 人工复核提示
- 本报告仅作为信审员 Copilot 草稿，最终处理意见由人工完成。
"""


class FakeRiskAndReportClient:
    def __init__(self, config):
        self.config = config

    def chat(self, messages, **kwargs):
        system = messages[0]["content"]
        user = messages[1]["content"]
        if "风险分析智能体" in system:
            evidence_ids = re.findall(r"ev_[0-9a-f]+", user)
            policy_ids = re.findall(r'"policy_id":"([^"]+)"', user)
            return json.dumps(
                {
                    "risk_cards": [
                        {
                            "category": "income_consistency",
                            "severity": "high",
                            "title": "LLM识别：收入证明与工资流水支撑不足",
                            "description": "LLM_RISK_MARKER：收入证明金额明显高于工资类入账均值，且证据链显示稳定工资入账不足以支撑申报收入。",
                            "evidence_ids": evidence_ids[:3],
                            "policy_refs": policy_ids[:1],
                            "suggested_action": "建议补充个税、社保或奖金发放证明，并由信审员人工核验收入真实性。",
                            "agent_reasoning": "工资流水均值与收入证明存在显著差异，需要复核还款能力。",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        if "证据引用质检智能体" in system:
            risk_ids = re.findall(r'"risk_id":"(risk_[^"]+)"', user)
            return json.dumps(
                {
                    "reviews": [
                        {
                            "risk_id": risk_id,
                            "evidence_grounded": True,
                            "policy_grounded": True,
                            "unsupported_claims": [],
                            "needs_human_review": False,
                            "critic_comment": "LLM_CRITIC_MARKER：证据和政策引用能够支撑该风险提示。",
                        }
                        for risk_id in dict.fromkeys(risk_ids)
                    ]
                },
                ensure_ascii=False,
            )
        return """# 信贷材料智能审核报告草稿

## 案件摘要
- LLM_TEST_MARKER：报告智能体已基于最终风险卡生成报告。

## 人工复核提示
- 本报告仅作为信审员 Copilot 草稿，最终处理意见由人工完成。
"""


def test_report_agent_uses_openai_compatible_client(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("CREDIT_REVIEW_LLM_ENABLED", "1")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_API_KEY", "test-key")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_MODEL", "fake-credit-review-model")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_REASONING_EFFORT", "高")
    monkeypatch.setattr("credit_review.llm_agents.OpenAICompatibleClient", FakeOpenAICompatibleClient)

    case = get_sample_case()
    state = build_runner(workspace_root=tmp_path).run(
        case_id=case["case_id"],
        documents=case["documents"],
    ).state

    assert "LLM_TEST_MARKER" in state.report_draft
    artifact = next(item for item in state.artifacts if item.name == "llm_report_generation")
    assert artifact.data["used"] is True
    assert artifact.data["fallback_used"] is False
    assert artifact.data["model"] == "fake-credit-review-model"
    assert artifact.data["reasoning_effort"] == "high"
    assert artifact.data["context_summary"]["risk_count"] >= 3


def test_risk_analysis_agent_refines_baseline_risk(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("CREDIT_REVIEW_LLM_ENABLED", "1")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_API_KEY", "test-key")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_MODEL", "fake-credit-review-model")
    monkeypatch.setattr("credit_review.llm_agents.OpenAICompatibleClient", FakeRiskAndReportClient)

    case = get_sample_case()
    state = build_runner(workspace_root=tmp_path).run(
        case_id=case["case_id"],
        documents=case["documents"],
    ).state

    income_risk = next(risk for risk in state.risk_candidates if risk.category == "income_consistency")
    assert "LLM_RISK_MARKER" in income_risk.description
    assert "llm_risk_analysis_agent" in income_risk.source
    assert income_risk.evidence_ids

    artifact = next(item for item in state.artifacts if item.name == "llm_risk_analysis")
    assert artifact.data["used"] is True
    assert artifact.data["fallback_used"] is False
    assert artifact.data["merge_summary"]["accepted_count"] == 1
    assert artifact.data["merge_summary"]["accepted"][0]["operation"] == "refined"

    critic = next(item for item in state.artifacts if item.name == "evidence_citation_critic")
    assert critic.data["metadata"]["used"] is True
    assert critic.data["metadata"]["fallback_used"] is False
    assert critic.data["reviews"]
    assert any("LLM_CRITIC_MARKER" in review["critic_comment"] for review in critic.data["reviews"])


def test_risk_agent_blocks_residual_pii_before_model_call(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("CREDIT_REVIEW_LLM_ENABLED", "1")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_API_KEY", "test-key")
    monkeypatch.setattr(
        "credit_review.llm_agents.build_risk_analysis_context",
        lambda state: {"applicant_name": "张三", "counterparty": "上海星河科技有限公司"},
    )

    class UnexpectedClient:
        def __init__(self, config):
            raise AssertionError("PII egress guard should block before constructing an LLM client")

    monkeypatch.setattr("credit_review.llm_agents.OpenAICompatibleClient", UnexpectedClient)
    state = build_runner(workspace_root=tmp_path).create_state("case_egress_guard", [])
    candidates, metadata = generate_risk_analysis_with_llm(state)

    assert candidates == []
    assert metadata["egress_blocked"] is True
    assert {"applicant_name", "counterparty"} <= set(metadata["egress_violations"])
