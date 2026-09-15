from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .domain import build_runner
from .fact_tools import CreditFactTools
from .flow_actions import (
    analyze_credit_cashflow,
    evaluate_credit_consistency,
    plan_credit_review_actions,
    prepare_credit_facts,
    verify_credit_sources,
)
from .policies import list_policies, retrieval_backend_status, retrieve_policies
from .privacy import deidentify_case
from .run_history import get_run_record, list_run_records, load_run_report, load_run_state, save_run_record
from .sample_data import get_sample_case
from .serialization import to_plain

DEFAULT_CASE_DIR = Path("data/synthetic_cases")
DEFAULT_WORKSPACE_ROOT = Path("workspace/runs")
MAX_LIST_LIMIT = 500
MAX_SQL_ROWS = 500
MAX_POLICY_LIMIT = 50


class CreditReviewMcpFacade:
    """Application facade used by the MCP protocol adapter.

    Keeping this layer free of MCP SDK types lets the same controlled data tools
    be reused by tests, FastAPI endpoints, future workers, or another protocol.
    """

    def __init__(
        self,
        *,
        workspace_root: str | Path = DEFAULT_WORKSPACE_ROOT,
        case_dir: str | Path = DEFAULT_CASE_DIR,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.case_dir = Path(case_dir)

    def list_cases(self) -> list[dict[str, Any]]:
        cases = []
        for path in sorted(self.case_dir.glob("*.json")):
            data = self.load_case(path.stem)
            expected = data.get("ground_truth", {}).get("expected_categories", [])
            cases.append({"case_id": data["case_id"], "file": path.name, "expected_categories": expected})
        return cases

    def run_case(self, case_id: str | None = None) -> dict[str, Any]:
        return self._run_case(case_id, knowledge_mode="legacy")

    def get_credit_case(self, case_id: str | None = None) -> dict[str, Any]:
        """Read one complete case without starting a workflow."""
        case = self.load_case(case_id)
        return {
            "case_id": case["case_id"],
            "source": "data/synthetic_cases",
            "case": case,
        }

    def prepare_credit_facts(self, case: dict[str, Any]) -> dict[str, Any]:
        return prepare_credit_facts(case)

    def verify_credit_sources(self, review_context: dict[str, Any]) -> dict[str, Any]:
        return verify_credit_sources(review_context)

    def analyze_credit_cashflow(self, review_context: dict[str, Any]) -> dict[str, Any]:
        return analyze_credit_cashflow(review_context)

    def evaluate_credit_consistency(self, review_context: dict[str, Any]) -> dict[str, Any]:
        return evaluate_credit_consistency(review_context)

    def plan_credit_review_actions(self, review_context: dict[str, Any]) -> dict[str, Any]:
        return plan_credit_review_actions(review_context)

    def _run_case(self, case_id: str | None, *, knowledge_mode: str) -> dict[str, Any]:
        case = self.load_case(case_id)
        result = build_runner(
            workspace_root=self.workspace_root,
            knowledge_mode=knowledge_mode,
        ).run(
            case_id=case["case_id"],
            documents=case["documents"],
        )
        summary = save_run_record(result.state)
        return {
            **summary,
            "risk_count": len(result.state.risk_candidates),
            "evidence_count": len(result.state.evidence_spans),
            "knowledge_mode": knowledge_mode,
            "policy_search_plan": result.state.extracted_facts.get("policy_search_plan", {}),
            "report_preview": (result.state.report_draft or "")[:800],
        }

    def list_recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        return list_run_records(workspace_root=self.workspace_root, limit=_cap(limit, default=20, maximum=MAX_LIST_LIMIT))

    def get_run_summary(self, run_id: str) -> dict[str, Any]:
        return self._require_record(run_id)

    def get_run_state(self, run_id: str) -> dict[str, Any]:
        return load_run_state(run_id, workspace_root=self.workspace_root)

    def get_run_report(self, run_id: str) -> str:
        return load_run_report(run_id, workspace_root=self.workspace_root)

    def get_run_facts(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {
            "run_id": run_id,
            "case_id": meta["case_id"],
            "fact_store": meta["fact_store_path"],
            "tools": tools.tool_manifest(),
            "facts": tools.case_facts(),
        }

    def get_application_facts(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {"run_id": run_id, "case_id": meta["case_id"], "application": tools.application_facts()}

    def get_income_facts(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {"run_id": run_id, "case_id": meta["case_id"], "income_proof": tools.income_facts()}

    def get_credit_summary(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {"run_id": run_id, "case_id": meta["case_id"], "credit_summary": tools.credit_summary()}

    def get_salary_stats(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {"run_id": run_id, "case_id": meta["case_id"], "salary_stats": tools.salary_stats()}

    def find_fast_in_fast_out(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {"run_id": run_id, "case_id": meta["case_id"], "matches": tools.fast_in_fast_out()}

    def get_evidence(self, run_id: str, evidence_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        evidence = tools.evidence(evidence_id)
        if not evidence:
            raise LookupError(f"evidence not found: {evidence_id}")
        return {"run_id": run_id, "case_id": meta["case_id"], "evidence": evidence}

    def describe_fact_schema(self, run_id: str) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        return {"run_id": run_id, "case_id": meta["case_id"], "schema": tools.schema_summary()}

    def run_readonly_sql(
        self,
        run_id: str,
        sql: str,
        params: list[str | int | float | None] | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        tools, meta = self._tools_for_run(run_id)
        rows = tools.readonly_sql(sql, tuple(params or []))
        row_limit = _cap(max_rows, default=100, maximum=MAX_SQL_ROWS)
        visible_rows = rows[:row_limit]
        return {
            "run_id": run_id,
            "case_id": meta["case_id"],
            "row_count": len(rows),
            "returned_count": len(visible_rows),
            "max_rows": row_limit,
            "truncated": len(rows) > row_limit,
            "rows": visible_rows,
        }

    def search_policies(
        self,
        query: str,
        tags: list[str] | None = None,
        limit: int = 8,
    ) -> dict[str, Any]:
        normalized_tags = [tag.strip() for tag in tags or [] if tag and tag.strip()]
        result_limit = _cap(limit, default=8, maximum=MAX_POLICY_LIMIT)
        return {
            "query": query,
            "tags": normalized_tags,
            "backend": retrieval_backend_status(),
            "results": retrieve_policies(normalized_tags, query=query, limit=result_limit),
        }

    def list_policy_chunks(self, limit: int = 50) -> dict[str, Any]:
        policy_limit = _cap(limit, default=50, maximum=MAX_LIST_LIMIT)
        policies = list_policies()
        return {
            "total": len(policies),
            "returned_count": min(len(policies), policy_limit),
            "results": policies[:policy_limit],
        }

    def load_case(self, case_id: str | None = None) -> dict[str, Any]:
        if not case_id or case_id == "sample":
            return deidentify_case(get_sample_case())

        candidates = [self.case_dir / f"{case_id}.json"]
        candidates.extend(self.case_dir.glob(f"*{case_id}*.json"))
        seen_paths: set[Path] = set()
        for path in candidates:
            if path in seen_paths:
                continue
            seen_paths.add(path)
            if path.exists():
                return deidentify_case(_load_json(path))

        for path in sorted(self.case_dir.glob("*.json")):
            if path in seen_paths:
                continue
            data = _load_json(path)
            if data.get("case_id") == case_id:
                return deidentify_case(data)
        raise LookupError(f"case not found: {case_id}")

    def _tools_for_run(self, run_id: str) -> tuple[CreditFactTools, dict[str, Any]]:
        record = self._require_record(run_id)
        db_path_value = record.get("fact_store_path")
        if not db_path_value:
            raise LookupError(f"fact store not recorded for run: {run_id}")
        db_path = Path(str(db_path_value))
        if not db_path.exists():
            raise LookupError(f"fact store not found for run: {run_id}")
        return CreditFactTools(db_path, str(record["case_id"])), record

    def _require_record(self, run_id: str) -> dict[str, Any]:
        record = get_run_record(run_id, workspace_root=self.workspace_root)
        if not record:
            raise LookupError(f"run record not found: {run_id}")
        return record


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _cap(value: int, *, default: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if number < 1:
        return default
    return min(number, maximum)
