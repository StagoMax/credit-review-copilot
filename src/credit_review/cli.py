from __future__ import annotations

import argparse
import json
from pathlib import Path

from .poc_eval import summarize_poc_eval
from .privacy import deidentify_case


def load_case(path: str | None) -> dict:
    if path is None:
        from .sample_data import get_sample_case

        return deidentify_case(get_sample_case())
    with Path(path).open("r", encoding="utf-8") as f:
        return deidentify_case(json.load(f))


def run_case(args: argparse.Namespace) -> int:
    from .domain import build_runner
    from .run_history import save_run_record
    from .serialization import to_plain

    case = load_case(args.case)
    runner = build_runner(workspace_root=args.workspace)
    result = runner.run(case_id=case["case_id"], documents=case["documents"])
    state = result.state
    save_run_record(state)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(to_plain(state), ensure_ascii=False, indent=2), encoding="utf-8")
    print(state.report_draft)
    print()
    print(f"run_id={state.run_id}")
    print(f"risks={len(state.risk_candidates)} evidence={len(state.evidence_spans)} trace={len(state.trace_events)}")
    return 0


def eval_cases(args: argparse.Namespace) -> int:
    from .eval import evaluate_dir

    reports = evaluate_dir(args.cases)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def eval_rag(args: argparse.Namespace) -> int:
    from .rag_eval import evaluate_risk_signal_policy_retrieval

    report = evaluate_risk_signal_policy_retrieval(
        eval_path=args.eval,
        output_path=args.output,
        limit=args.limit,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"wrote risk-signal RAG eval report -> {args.output}")
    return 0


def eval_poc(args: argparse.Namespace) -> int:
    report = summarize_poc_eval(include_sample=not args.no_sample)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def serve_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import create_mcp_server

    server = create_mcp_server(
        workspace_root=args.workspace,
        case_dir=args.case_dir,
        enable_sql=not args.disable_sql,
        host=args.host,
        port=args.port,
    )
    server.run(transport=args.transport)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="credit-review")
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="Run the credit review harness for one case.")
    run_parser.add_argument("--case", help="Path to case JSON. Uses built-in sample when omitted.")
    run_parser.add_argument("--workspace", default="workspace/runs")
    run_parser.add_argument("--output", help="Optional path for full run JSON output.")
    run_parser.set_defaults(func=run_case)
    eval_parser = sub.add_parser("eval", help="Evaluate all case JSON files in a directory.")
    eval_parser.add_argument("--cases", default="data/synthetic_cases")
    eval_parser.add_argument("--output", help="Optional path for eval report JSON.")
    eval_parser.set_defaults(func=eval_cases)
    rag_eval_parser = sub.add_parser("rag-eval", help="Evaluate policy retrieval from structured risk signals.")
    rag_eval_parser.add_argument("--eval", default="data/rag_eval/risk_signal_policy_eval.json")
    rag_eval_parser.add_argument("--output", default="data/rag_corpus/risk_signal_rag_eval.json")
    rag_eval_parser.add_argument("--limit", type=int, default=8)
    rag_eval_parser.set_defaults(func=eval_rag)
    poc_eval_parser = sub.add_parser("poc-eval", help="Summarize POC human-vs-Copilot review observations.")
    poc_eval_parser.add_argument("--output", help="Optional path for POC eval report JSON.")
    poc_eval_parser.add_argument("--no-sample", action="store_true", help="Exclude bundled POC sample observations.")
    poc_eval_parser.set_defaults(func=eval_poc)
    mcp_parser = sub.add_parser("mcp", help="Serve structured credit review facts through MCP.")
    mcp_parser.add_argument("--workspace", default="workspace/runs", help="Run history workspace root.")
    mcp_parser.add_argument("--case-dir", default="data/synthetic_cases", help="Synthetic case JSON directory.")
    mcp_parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    mcp_parser.add_argument("--host", default="127.0.0.1", help="Host for HTTP transports.")
    mcp_parser.add_argument("--port", type=int, default=8011, help="Port for HTTP transports.")
    mcp_parser.add_argument("--disable-sql", action="store_true", help="Do not expose run_readonly_sql.")
    mcp_parser.set_defaults(func=serve_mcp)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
