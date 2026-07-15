from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from credit_review.domain import build_runner
from credit_review.fact_tools import CreditFactTools
from credit_review.sample_data import get_sample_case


def run_sample_with_fact_store(tmp_path: Path):
    case = get_sample_case()
    return build_runner(workspace_root=tmp_path).run(
        case_id=case["case_id"],
        documents=case["documents"],
    ).state


def test_workflow_persists_structured_facts_and_evidence(tmp_path: Path):
    state = run_sample_with_fact_store(tmp_path)
    artifact = next(item for item in state.artifacts if item.name == "fact_store")
    db_path = Path(artifact.path)

    assert db_path.exists()
    assert artifact.data["backend"] == "sqlite"
    assert artifact.data["postgres_compatible_schema"] is True
    assert artifact.data["table_counts"]["documents"] == 5
    assert artifact.data["table_counts"]["bank_transactions"] == 8
    assert artifact.data["table_counts"]["external_verifications"] == 6
    assert artifact.data["table_counts"]["review_tasks"] >= 1
    with sqlite3.connect(db_path) as conn:
        document_columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
    assert "sanitized_json" in document_columns
    assert "raw_json" not in document_columns

    tools = CreditFactTools(db_path, state.case_id)
    application = tools.application_facts()
    income = tools.income_facts()
    credit = tools.credit_summary()
    salary = tools.salary_stats()
    fast_turnarounds = tools.fast_in_fast_out()
    external_verifications = tools.external_verifications()
    review_tasks = tools.review_tasks()

    assert application["declared_monthly_income"] == 28000
    assert application["_evidence"]["declared_monthly_income"].startswith("ev_")
    assert income["monthly_income"] == 28000
    assert credit["inquiry_count_3m"] == 9
    assert salary["salary_count"] == 6
    assert salary["salary_avg"] == pytest.approx(9033.33, abs=0.01)
    assert len(fast_turnarounds) == 1
    assert len(external_verifications) == 6
    assert len(review_tasks) >= 1
    assert any(item["normalized_status"] == "warn" for item in external_verifications)
    assert fast_turnarounds[0]["row_in"] == 6
    assert fast_turnarounds[0]["row_out"] == 7

    evidence = tools.evidence(fast_turnarounds[0]["evidence_ids"][0])
    assert evidence["document_type"] == "bank_statement"
    assert evidence["table_row"] == 6
    assert evidence["parsed_value"]["counterparty"].startswith("[ENTITY_")


def test_fact_tools_readonly_sql_and_risk_policy_roundtrip(tmp_path: Path):
    state = run_sample_with_fact_store(tmp_path)
    artifact = next(item for item in state.artifacts if item.name == "fact_store")
    tools = CreditFactTools(artifact.path, state.case_id)

    txn_counts = tools.readonly_sql(
        "SELECT COUNT(*) AS txn_count FROM bank_transactions WHERE case_id = ?",
        (state.case_id,),
    )
    assert txn_counts[0]["txn_count"] == 8

    risks = tools.readonly_sql(
        """
        SELECT category, policy_refs_json
        FROM risk_candidates
        WHERE case_id = ?
        ORDER BY category
        """,
        (state.case_id,),
    )
    categories = {row["category"] for row in risks}
    assert {"income_consistency", "cashflow_anomaly", "credit_pressure", "external_verification_mismatch"} <= categories
    assert any(row["policy_refs_json"] != "[]" for row in risks)

    with pytest.raises(ValueError):
        tools.readonly_sql("DELETE FROM bank_transactions")
