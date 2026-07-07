from __future__ import annotations

from credit_review.nodes import build_credit_review_nodes
from credit_review.sample_data import get_sample_case
from review_harness.langgraph_adapter import build_langgraph_app, invoke_langgraph_app
from review_harness.runner import GraphRunner


def test_langgraph_adapter_compiles():
    app = build_langgraph_app(build_credit_review_nodes())
    assert app is not None


def test_langgraph_adapter_runs_with_trace():
    case = get_sample_case()
    base_state = GraphRunner(
        domain="credit_review",
        graph_version="credit_review_graph_v0.1",
        domain_pack_version="credit_review_pack_v0.1",
        nodes=[],
        workspace_root="workspace/test_langgraph_runs",
    ).create_state(case["case_id"], case["documents"])
    app = build_langgraph_app(build_credit_review_nodes())
    state = invoke_langgraph_app(app, base_state)
    assert len(state.trace_events) == 12
    assert [event.node_name for event in state.trace_events][3] == "analyze_external_verifications"
    assert [event.node_name for event in state.trace_events][8] == "plan_review_tasks"
    assert {risk.category for risk in state.risk_candidates} >= {
        "income_consistency",
        "cashflow_anomaly",
        "credit_pressure",
    }
    assert state.report_draft
