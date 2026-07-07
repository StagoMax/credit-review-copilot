from __future__ import annotations

import argparse
import json
from pathlib import Path

from credit_review.rag_eval import RISK_SIGNAL_RAG_REPORT_PATH, evaluate_risk_signal_policy_retrieval


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate policy retrieval from structured risk signals.")
    parser.add_argument("--eval", default="data/rag_eval/risk_signal_policy_eval.json", help="Risk signal eval case JSON.")
    parser.add_argument("--output", default=str(RISK_SIGNAL_RAG_REPORT_PATH), help="Output report JSON.")
    parser.add_argument("--limit", type=int, default=8, help="Retrieval topK.")
    args = parser.parse_args()

    report = evaluate_risk_signal_policy_retrieval(
        eval_path=args.eval,
        output_path=args.output,
        limit=args.limit,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"wrote risk-signal RAG eval report -> {Path(args.output)}")


if __name__ == "__main__":
    main()
