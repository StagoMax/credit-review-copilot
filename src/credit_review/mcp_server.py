from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

from .mcp_facade import DEFAULT_CASE_DIR, DEFAULT_WORKSPACE_ROOT, CreditReviewMcpFacade

Transport = Literal["stdio", "sse", "streamable-http"]


def create_mcp_server(
    *,
    workspace_root: str | Path = DEFAULT_WORKSPACE_ROOT,
    case_dir: str | Path = DEFAULT_CASE_DIR,
    enable_sql: bool = True,
    host: str = "127.0.0.1",
    port: int = 8011,
) -> FastMCP:
    facade = CreditReviewMcpFacade(workspace_root=workspace_root, case_dir=case_dir)
    mcp = FastMCP(
        "Credit Review Copilot MCP",
        instructions=(
            "Use these tools to inspect credit review runs, scoped structured facts, "
            "evidence spans, policy retrieval results, and generated reports. "
            "Facts are scoped by run_id and evidence_id; do not invent facts or final "
            "credit approval decisions."
        ),
        host=host,
        port=port,
    )

    @mcp.tool(description="List available synthetic credit review cases.")
    def list_cases() -> list[dict]:
        return facade.list_cases()

    @mcp.tool(description="Run the credit review workflow for a synthetic case and save it to run history.")
    def run_case(case_id: str = "sample") -> dict:
        return facade.run_case(case_id)

    @mcp.tool(
        description=(
            "Run structured credit review stages without the local policy RAG and return "
            "a policy search plan for an externally bound SAG library."
        )
    )
    def run_case_for_external_sag(case_id: str = "sample") -> dict:
        return facade.run_case_for_external_sag(case_id)

    @mcp.tool(description="List recent review runs saved under the configured workspace root.")
    def list_recent_runs(limit: int = 20) -> list[dict]:
        return facade.list_recent_runs(limit=limit)

    @mcp.tool(description="Return one run summary from the run history index.")
    def get_run_summary(run_id: str) -> dict:
        return facade.get_run_summary(run_id)

    @mcp.tool(description="Return normalized application, income, credit, salary and cashflow facts for a run.")
    def get_run_facts(run_id: str) -> dict:
        return facade.get_run_facts(run_id)

    @mcp.tool(description="Return normalized application form fields with field-level evidence ids.")
    def get_application_facts(run_id: str) -> dict:
        return facade.get_application_facts(run_id)

    @mcp.tool(description="Return normalized income proof fields with field-level evidence ids.")
    def get_income_facts(run_id: str) -> dict:
        return facade.get_income_facts(run_id)

    @mcp.tool(description="Return credit summary metrics such as active loan balance, overdue counts and inquiries.")
    def get_credit_summary(run_id: str) -> dict:
        return facade.get_credit_summary(run_id)

    @mcp.tool(description="Return salary-like bank statement inflow statistics and counterparties.")
    def get_salary_stats(run_id: str) -> dict:
        return facade.get_salary_stats(run_id)

    @mcp.tool(description="Find adjacent same-counterparty inflow/outflow pairs with linked evidence ids.")
    def find_fast_in_fast_out(run_id: str) -> dict:
        return facade.find_fast_in_fast_out(run_id)

    @mcp.tool(description="Fetch one evidence span by evidence_id for source-grounded explanation.")
    def get_evidence(run_id: str, evidence_id: str) -> dict:
        return facade.get_evidence(run_id, evidence_id)

    @mcp.tool(description="Describe fact database tables, columns and indexes for the selected run.")
    def describe_fact_schema(run_id: str) -> dict:
        return facade.describe_fact_schema(run_id)

    @mcp.tool(
        description=(
            "Run one read-only SELECT/WITH statement against the scoped fact store. "
            "This is intended for analyst debugging; mutation and admin SQL are rejected."
        )
    )
    def run_readonly_sql(
        run_id: str,
        sql: str,
        params: list[str | int | float | None] | None = None,
        max_rows: int = 100,
    ) -> dict:
        if not enable_sql:
            raise PermissionError("run_readonly_sql is disabled for this MCP server instance.")
        return facade.run_readonly_sql(run_id, sql, params=params, max_rows=max_rows)

    @mcp.tool(description="Search policy, SOP and regulatory chunks with optional tags.")
    def search_policies(query: str, tags: list[str] | None = None, limit: int = 8) -> dict:
        return facade.search_policies(query=query, tags=tags, limit=limit)

    @mcp.tool(description="List policy corpus chunks from the local JSONL fallback corpus.")
    def list_policy_chunks(limit: int = 50) -> dict:
        return facade.list_policy_chunks(limit=limit)

    @mcp.tool(description="Return the generated Markdown report for a review run.")
    def get_run_report(run_id: str) -> str:
        return facade.get_run_report(run_id)

    @mcp.resource("credit-review://runs", mime_type="application/json")
    def recent_runs_resource() -> str:
        return _json(facade.list_recent_runs(limit=50))

    @mcp.resource("credit-review://runs/{run_id}/summary", mime_type="application/json")
    def run_summary_resource(run_id: str) -> str:
        return _json(facade.get_run_summary(run_id))

    @mcp.resource("credit-review://runs/{run_id}/state", mime_type="application/json")
    def run_state_resource(run_id: str) -> str:
        return _json(facade.get_run_state(run_id))

    @mcp.resource("credit-review://runs/{run_id}/facts", mime_type="application/json")
    def run_facts_resource(run_id: str) -> str:
        return _json(facade.get_run_facts(run_id))

    @mcp.resource("credit-review://runs/{run_id}/schema", mime_type="application/json")
    def run_schema_resource(run_id: str) -> str:
        return _json(facade.describe_fact_schema(run_id))

    @mcp.resource("credit-review://runs/{run_id}/report", mime_type="text/markdown")
    def run_report_resource(run_id: str) -> str:
        return facade.get_run_report(run_id)

    @mcp.resource("credit-review://policies", mime_type="application/json")
    def policies_resource() -> str:
        return _json(facade.list_policy_chunks(limit=200))

    return mcp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="credit-review-mcp")
    parser.add_argument("--workspace", default=str(DEFAULT_WORKSPACE_ROOT), help="Run history workspace root.")
    parser.add_argument("--case-dir", default=str(DEFAULT_CASE_DIR), help="Synthetic case JSON directory.")
    parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="Host for HTTP transports.")
    parser.add_argument("--port", type=int, default=8011, help="Port for HTTP transports.")
    parser.add_argument("--disable-sql", action="store_true", help="Do not expose run_readonly_sql.")
    args = parser.parse_args(argv)

    server = create_mcp_server(
        workspace_root=args.workspace,
        case_dir=args.case_dir,
        enable_sql=not args.disable_sql,
        host=args.host,
        port=args.port,
    )
    server.run(transport=args.transport)
    return 0


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
