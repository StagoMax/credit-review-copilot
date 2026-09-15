from __future__ import annotations

import argparse
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .mcp_facade import DEFAULT_CASE_DIR, CreditReviewMcpFacade
from .mcp_oauth import DemoOAuthProvider, EventSubscriptionStore, install_oauth_routes, oauth_settings

Transport = Literal["stdio", "sse", "streamable-http"]
READ_ONLY_TOOL = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
CASE_SUBMITTED_TRIGGER_META = {
    "ai.opentopia/eventTriggers": [
        {
            "id": "case.submitted",
            "displayName": "信贷案件已提交",
            "description": "信贷材料案件进入审核队列。",
            "payloadSchema": {
                "type": "object",
                "properties": {
                    "案件名称": {"type": "string"},
                    "案件编号": {"type": "string"},
                    "事件类型": {"type": "string"},
                    "载荷引用": {"type": "string"},
                    "合成数据": {"type": "boolean"},
                    "摘要": {"type": "object"},
                },
                "required": ["案件编号", "载荷引用"],
            },
            "suggestedContextLoaders": [
                {
                    "id": "primary_case",
                    "displayName": "装载完整信贷案件",
                    "toolName": "get_credit_case",
                    "arguments": {
                        "case_id": {"fromEvent": "/案件编号"},
                    },
                    "result": {
                        "select": "/case",
                        "writeTo": "/case",
                        "schema": {"type": "object"},
                    },
                    "required": True,
                }
            ],
        }
    ]
}


def create_mcp_server(
    *,
    case_dir: str | Path = DEFAULT_CASE_DIR,
    host: str = "127.0.0.1",
    port: int = 8011,
    oauth_enabled: bool = False,
) -> FastMCP:
    facade = CreditReviewMcpFacade(case_dir=case_dir)
    issuer_url = f"http://{host}:{port}"
    resource_url = f"{issuer_url}/mcp"
    oauth_provider = DemoOAuthProvider(issuer_url, resource_url) if oauth_enabled else None
    mcp = FastMCP(
        "Credit Review Copilot MCP",
        instructions=(
            "Use these tools to load structured credit cases and run deterministic review "
            "stages owned by an OpenTopia Flow. In OpenTopia "
            "Flow, compose get_credit_case, prepare_credit_facts, verify_credit_sources, "
            "analyze_credit_cashflow, evaluate_credit_consistency, and "
            "plan_credit_review_actions. The Flow Agent performs knowledge search, evidence "
            "critique, and report generation. No tool starts a second workflow or exposes "
            "run history. Never invent facts or final credit approval decisions."
        ),
        host=host,
        port=port,
        auth_server_provider=oauth_provider,
        auth=oauth_settings(issuer_url, resource_url) if oauth_provider else None,
        json_response=True,
        stateless_http=True,
    )

    if oauth_provider:
        install_oauth_routes(
            mcp,
            oauth_provider,
            EventSubscriptionStore(Path(".opentopia/event-subscription.json")),
        )

    @mcp.tool(description="List available synthetic credit review cases.")
    def list_cases() -> list[dict]:
        return facade.list_cases()

    @mcp.tool(
        description="Read one complete credit case for a Flow-owned review without starting a workflow.",
        meta=CASE_SUBMITTED_TRIGGER_META,
        annotations=READ_ONLY_TOOL,
    )
    def get_credit_case(case_id: str = "sample") -> dict:
        return facade.get_credit_case(case_id)

    @mcp.tool(
        description=(
            "Normalize documents and extract facts and evidence without an LLM, RAG, or hidden workflow."
        )
    )
    def prepare_credit_facts(case: dict) -> dict:
        return facade.prepare_credit_facts(case)

    @mcp.tool(
        description="Normalize external verification results and return explicit verification risks."
    )
    def verify_credit_sources(review_context: dict) -> dict:
        return facade.verify_credit_sources(review_context)

    @mcp.tool(
        description="Calculate salary and fast-in/fast-out signals from explicit statement data."
    )
    def analyze_credit_cashflow(review_context: dict) -> dict:
        return facade.analyze_credit_cashflow(review_context)

    @mcp.tool(
        description="Evaluate deterministic cross-document credit risks and policy search queries."
    )
    def evaluate_credit_consistency(review_context: dict) -> dict:
        return facade.evaluate_credit_consistency(review_context)

    @mcp.tool(
        description="Create deterministic supplement and manual-review tasks from explicit risks."
    )
    def plan_credit_review_actions(review_context: dict) -> dict:
        return facade.plan_credit_review_actions(review_context)

    return mcp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="credit-review-mcp")
    parser.add_argument("--case-dir", default=str(DEFAULT_CASE_DIR), help="Synthetic case JSON directory.")
    parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="Host for HTTP transports.")
    parser.add_argument("--port", type=int, default=8011, help="Port for HTTP transports.")
    parser.add_argument("--oauth", action="store_true", help="Require OAuth for remote MCP access.")
    args = parser.parse_args(argv)

    server = create_mcp_server(
        case_dir=args.case_dir,
        host=args.host,
        port=args.port,
        oauth_enabled=args.oauth,
    )
    server.run(transport=args.transport)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
