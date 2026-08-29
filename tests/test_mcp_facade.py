from __future__ import annotations

import credit_review.policies as policies
from credit_review.mcp_facade import CreditReviewMcpFacade
from credit_review.mcp_server import create_mcp_server


def test_mcp_facade_runs_case_and_exposes_scoped_fact_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(policies, "USE_MILVUS", False)
    facade = CreditReviewMcpFacade(workspace_root=tmp_path)

    summary = facade.run_case("sample")
    run_id = summary["run_id"]

    recent_runs = facade.list_recent_runs()
    assert recent_runs[0]["run_id"] == run_id
    assert summary["fact_store_path"]

    facts = facade.get_run_facts(run_id)
    assert facts["case_id"] == summary["case_id"]
    assert facts["facts"]["application"]["declared_monthly_income"] == 28000
    assert facts["facts"]["salary_stats"]["salary_count"] == 6
    assert "schema_summary" in {tool["name"] for tool in facts["tools"]}

    schema = facade.describe_fact_schema(run_id)
    table_names = {table["name"] for table in schema["schema"]["tables"]}
    assert {"cases", "evidence_spans", "bank_transactions", "risk_candidates"} <= table_names

    sql_result = facade.run_readonly_sql(
        run_id,
        "SELECT row_number FROM bank_transactions WHERE case_id = ? ORDER BY row_number",
        params=[summary["case_id"]],
        max_rows=3,
    )
    assert sql_result["row_count"] == 8
    assert sql_result["returned_count"] == 3
    assert sql_result["truncated"] is True

    match = facade.find_fast_in_fast_out(run_id)["matches"][0]
    evidence = facade.get_evidence(run_id, match["evidence_ids"][0])
    assert evidence["evidence"]["document_type"] == "bank_statement"

    report = facade.get_run_report(run_id)
    assert "信贷" in report


def test_mcp_facade_policy_search_and_server_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(policies, "USE_MILVUS", False)
    facade = CreditReviewMcpFacade(workspace_root=tmp_path)
    search_result = facade.search_policies("收入证明高于工资流水", tags=["income", "statement"], limit=3)

    assert search_result["results"]
    assert search_result["backend"]["active_backend"] in {"milvus", "jsonl_fallback"}

    server = create_mcp_server(workspace_root=tmp_path)
    assert server is not None


def test_external_sag_run_does_not_call_legacy_policy_retrieval(tmp_path, monkeypatch):
    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("legacy policy retrieval must not be called")

    monkeypatch.setattr("credit_review.nodes.retrieve_policies", fail_if_called)
    facade = CreditReviewMcpFacade(workspace_root=tmp_path)

    summary = facade.run_case_for_external_sag("sample")
    state = facade.get_run_state(summary["run_id"])

    assert summary["knowledge_mode"] == "external_sag"
    assert summary["policy_search_plan"]
    assert state["policy_refs"] == []
    assert any(
        event["node_name"] == "external_sag_handoff"
        for event in state["trace_events"]
    )
