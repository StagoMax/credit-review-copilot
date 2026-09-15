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

    server = create_mcp_server()
    assert server is not None
    assert set(server._tool_manager._tools) == {
        "list_cases",
        "get_credit_case",
        "prepare_credit_facts",
        "verify_credit_sources",
        "analyze_credit_cashflow",
        "evaluate_credit_consistency",
        "plan_credit_review_actions",
    }
    tool = server._tool_manager.get_tool("get_credit_case")
    trigger = tool.meta["ai.opentopia/eventTriggers"][0]
    assert trigger["id"] == "case.submitted"
    assert trigger["payloadSchema"]["required"] == ["案件编号", "载荷引用"]
    loader = trigger["suggestedContextLoaders"][0]
    assert loader["toolName"] == "get_credit_case"
    assert loader["arguments"]["case_id"] == {"fromEvent": "/案件编号"}
    assert loader["result"]["select"] == "/case"
    assert loader["result"]["writeTo"] == "/case"
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.destructiveHint is False
    assert server._tool_manager.get_tool("prepare_credit_facts") is not None
    assert server._tool_manager.get_tool("verify_credit_sources") is not None
    assert server._tool_manager.get_tool("analyze_credit_cashflow") is not None
    assert server._tool_manager.get_tool("evaluate_credit_consistency") is not None
    assert server._tool_manager.get_tool("plan_credit_review_actions") is not None


def test_flow_owned_actions_cover_credit_review_without_a_hidden_run(
    tmp_path,
    monkeypatch,
):
    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("standalone Harness must not be called")

    monkeypatch.setattr("credit_review.mcp_facade.build_runner", fail_if_called)
    facade = CreditReviewMcpFacade(workspace_root=tmp_path)
    loaded = facade.get_credit_case("case_income_mismatch")
    prepared = facade.prepare_credit_facts(loaded["case"])
    verified = facade.verify_credit_sources(prepared["review_context"])
    cashflow = facade.analyze_credit_cashflow(verified["review_context"])
    evaluated = facade.evaluate_credit_consistency(cashflow["review_context"])
    planned = facade.plan_credit_review_actions(evaluated["review_context"])

    categories = {item["category"] for item in evaluated["risk_findings"]}
    assert loaded["case_id"] == "case_income_mismatch"
    assert prepared["material_completeness"]["missing"] == []
    assert verified["external_verification_summary"]["check_count"] == 4
    assert cashflow["statement_metrics"]["salary_count"] == 6
    assert {"income_consistency", "cashflow_anomaly", "credit_pressure"} <= categories
    assert evaluated["external_knowledge_queries"]
    assert planned["review_tasks"]
    assert "run_id" not in evaluated
    assert "report" not in evaluated
    assert list(tmp_path.iterdir()) == []
