from __future__ import annotations

import json

from credit_review.case_ingest import build_supplemented_case, import_case_files, import_case_payload


def test_import_case_payload_normalizes_upstream_case(tmp_path):
    result = import_case_payload(
        {
            "case_id": "upstream_001",
            "application": {
                "applicant_name": "导入客户",
                "declared_monthly_income": "26000",
                "loan_amount": "180000",
                "loan_purpose": "经营周转",
            },
            "income_proof": {"person_name": "导入客户", "monthly_income": "26000"},
            "transactions": [
                {"交易日期": "2026-01-01", "摘要": "工资", "对方户名": "A公司", "收支": "收入", "金额": "12000", "余额": "22000"}
            ],
            "credit_summary": {"active_loan_balance": "60000", "inquiry_count_3m": "5"},
        },
        source_system="unit_test_los",
        operator="tester",
        case_dir=tmp_path,
    )

    case = result["case"]
    assert result["case_id"] == "upstream_001"
    assert case["metadata"]["source_system"] == "unit_test_los"
    assert result["missing_required_documents"] == []
    statement = next(doc for doc in case["documents"] if doc["document_type"] == "bank_statement")
    assert statement["transactions"][0]["direction"] == "in"
    assert statement["transactions"][0]["amount"] == 12000
    application = next(doc for doc in case["documents"] if doc["document_type"] == "loan_application")
    income = next(doc for doc in case["documents"] if doc["document_type"] == "income_proof")
    assert application["fields"]["applicant_name"].startswith("[PERSON_")
    assert application["fields"]["applicant_name"] == income["fields"]["person_name"]
    assert statement["transactions"][0]["counterparty"].startswith("[ENTITY_")
    assert all("raw_text" not in document and "source_file" not in document for document in case["documents"])
    assert all(document["source_document_ref"].startswith("review:doc_") for document in case["documents"])
    assert result["schema_version"] == "credit_review_case_v2"
    assert "导入客户" not in json.dumps(case, ensure_ascii=False)


def test_import_case_files_supports_csv_and_json(tmp_path):
    csv_bytes = "交易日期,摘要,对方户名,收支,金额,余额\n2026-01-01,工资,A公司,收入,10000,20000\n".encode("utf-8")
    json_bytes = json.dumps(
        {
            "case_id": "file_import_001",
            "application": {"applicant_name": "文件客户", "loan_amount": 50000, "loan_purpose": "消费"},
            "income_proof": {"person_name": "文件客户", "monthly_income": 15000},
            "credit_summary": {"active_loan_balance": 10000},
        },
        ensure_ascii=False,
    ).encode("utf-8")

    result = import_case_files(
        [("case.json", json_bytes), ("statement.csv", csv_bytes)],
        source_system="file_adapter",
        case_dir=tmp_path,
    )

    assert result["case_id"] == "file_import_001"
    assert result["document_count"] == 4
    assert result["case"]["metadata"]["source_system"] == "file_adapter"
    assert "statement.csv" not in json.dumps(result["case"], ensure_ascii=False)
    assert all("source_file" not in document for document in result["case"]["documents"])


def test_build_supplemented_case_creates_new_case_id():
    base_case = {
        "case_id": "case_base",
        "documents": [
            {"document_id": "doc_application", "document_type": "loan_application", "fields": {"applicant_name": "A"}}
        ],
    }

    supplemented = build_supplemented_case(
        base_case,
        {"note": "客户补交收入证明。"},
        source_system="supplement_api",
        operator="reviewer",
    )

    assert supplemented["case_id"].startswith("case_base_sup_")
    assert supplemented["metadata"]["source_case_id"] == "case_base"
    assert supplemented["metadata"]["supplement_count"] == 1
    assert supplemented["documents"][-1]["source_stage"] == "supplement"
