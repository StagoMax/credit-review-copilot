from __future__ import annotations

import json
from pathlib import Path

from credit_review.audit import append_audit_event
from credit_review.batch_jobs import PersistentJobStore
from credit_review.domain import build_runner
from credit_review.llm_agents import build_report_context, build_risk_analysis_context
from credit_review.privacy import deidentify_case, find_llm_pii_leaks
from credit_review.sample_data import get_sample_case
from credit_review.serialization import to_plain


def test_case_deidentification_preserves_relationships_without_direct_identifiers():
    case = {
        "case_id": "upstream_case_001",
        "documents": [
            {
                "document_id": "application",
                "document_type": "loan_application",
                "source_file": "张三_申请表.pdf",
                "raw_text": "姓名: 张三\n手机号: 13800138000\n身份证号: 310101199001011234\n地址: 上海市浦东新区",
                "fields": {
                    "applicant_name": "张三",
                    "person_name": "张三",
                    "phone": "13800138000",
                    "id_no": "310101199001011234",
                    "home_address": "上海市浦东新区",
                    "employer_name": "上海星河科技有限公司",
                },
            },
            {
                "document_id": "statement",
                "document_type": "bank_statement",
                "transactions": [
                    {"counterparty": "上海星河科技有限公司", "summary": "工资入账", "amount": 9000},
                    {"counterparty": "李某", "summary": "转入", "amount": 50000},
                ],
            },
        ],
    }

    sanitized = deidentify_case(case)
    fields = sanitized["documents"][0]["fields"]
    serialized = json.dumps(sanitized, ensure_ascii=False)

    for direct_identifier in ["张三", "李某", "13800138000", "310101199001011234", "上海市浦东新区", "上海星河科技有限公司"]:
        assert direct_identifier not in serialized
    assert fields["applicant_name"] == fields["person_name"]
    assert fields["employer_name"] == sanitized["documents"][1]["transactions"][0]["counterparty"]
    assert fields["applicant_name"].startswith("[PERSON_")
    assert fields["phone"].startswith("[PHONE_")
    assert fields["id_no"].startswith("[IDENTIFIER_")
    assert fields["home_address"].startswith("[ADDRESS_")
    assert "source_file" not in sanitized["documents"][0]
    assert "raw_text" not in sanitized["documents"][0]
    assert sanitized["documents"][0]["source_document_ref"] == "review:doc_loan_application_001"
    assert sanitized["metadata"]["privacy"]["mode"] == "pseudonymized"
    assert deidentify_case(sanitized) == sanitized


def test_workflow_persistence_and_llm_contexts_use_pseudonyms(tmp_path):
    case = get_sample_case()
    state = build_runner(workspace_root=tmp_path).run(
        case_id=case["case_id"],
        documents=case["documents"],
    ).state
    fact_store = next(item for item in state.artifacts if item.name == "fact_store")
    serialized_state = json.dumps(to_plain(state), ensure_ascii=False)
    serialized_context = json.dumps(
        {"risk": build_risk_analysis_context(state), "report": build_report_context(state)},
        ensure_ascii=False,
    )
    persisted = Path(fact_store.path).read_bytes()

    for direct_identifier in ["张三", "李某", "上海星河科技有限公司"]:
        assert direct_identifier not in serialized_state
        assert direct_identifier not in serialized_context
        assert direct_identifier.encode("utf-8") not in persisted
    assert "[PERSON_" in serialized_context
    assert "[ENTITY_" in serialized_context


def test_audit_event_sanitizes_operator_and_free_text(tmp_path):
    event = append_audit_event(
        event_type="review_feedback",
        operator="审核员张三",
        summary="姓名: 张三，联系电话: 13800138000",
        metadata={"applicant_name": "张三", "id_no": "310101199001011234"},
        audit_path=tmp_path / "audit.jsonl",
    )
    serialized = json.dumps(event, ensure_ascii=False)

    for direct_identifier in ["审核员张三", "张三", "13800138000", "310101199001011234"]:
        assert direct_identifier not in serialized
    assert event["operator"].startswith("[OPERATOR_")
    assert event["metadata"]["applicant_name"].startswith("[PERSON_")


def test_persistent_job_queue_does_not_store_direct_identifiers(tmp_path):
    store = PersistentJobStore(tmp_path / "jobs.sqlite3")
    job = store.create_job(
        case={
            "case_id": "queue_case_001",
            "documents": [
                {
                    "document_id": "application",
                    "document_type": "loan_application",
                    "fields": {"applicant_name": "张三", "phone": "13800138000"},
                }
            ],
        }
    )
    serialized = json.dumps(job, ensure_ascii=False)

    assert "张三" not in serialized
    assert "13800138000" not in serialized
    assert job["case"]["documents"][0]["fields"]["applicant_name"].startswith("[PERSON_")


def test_llm_egress_guard_detects_residual_direct_identifiers():
    violations = find_llm_pii_leaks(
        {
            "applicant_name": "张三",
            "contact_phone": "13800138000",
            "source_document_ref": "los:document_12345678",
        }
    )

    assert "applicant_name" in violations
    assert "contact_phone" in violations
    assert "phone_pattern" in violations
    assert "source_document_ref" in violations
