from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from review_harness.models import ReviewState

from .serialization import to_plain

RUN_STATE_FILENAME = "run_state.json"
RUN_REPORT_FILENAME = "report.md"
RUN_INDEX_FILENAME = "run_index.json"


def save_run_record(state: ReviewState) -> dict[str, Any]:
    run_dir = Path(state.workspace_path)
    reports_dir = run_dir / "reports"
    traces_dir = run_dir / "traces"
    reports_dir.mkdir(parents=True, exist_ok=True)
    traces_dir.mkdir(parents=True, exist_ok=True)

    state_payload = to_plain(state)
    state_path = traces_dir / RUN_STATE_FILENAME
    report_path = reports_dir / RUN_REPORT_FILENAME
    state_path.write_text(json.dumps(state_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path.write_text(state.report_draft or "", encoding="utf-8")

    summary = _run_summary(state, state_path=state_path, report_path=report_path)
    index_path = _index_path(run_dir)
    index = _load_index(index_path)
    records = [record for record in index.get("runs", []) if record.get("run_id") != state.run_id]
    records.insert(0, summary)
    index["runs"] = records[:200]
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def list_run_records(workspace_root: str | Path = "workspace/runs", *, limit: int = 50) -> list[dict[str, Any]]:
    index_path = Path(workspace_root) / RUN_INDEX_FILENAME
    index = _load_index(index_path)
    records = index.get("runs", [])
    return records[:limit]


def load_run_state(run_id: str, workspace_root: str | Path = "workspace/runs") -> dict[str, Any]:
    record = get_run_record(run_id, workspace_root=workspace_root)
    if not record:
        raise FileNotFoundError(f"run record not found: {run_id}")
    state_path = Path(record["state_path"])
    if not state_path.exists():
        raise FileNotFoundError(f"run state file not found: {run_id}")
    return json.loads(state_path.read_text(encoding="utf-8"))


def load_run_report(run_id: str, workspace_root: str | Path = "workspace/runs") -> str:
    record = get_run_record(run_id, workspace_root=workspace_root)
    if not record:
        raise FileNotFoundError(f"run record not found: {run_id}")
    report_path = Path(record["report_path"])
    if not report_path.exists():
        raise FileNotFoundError(f"run report file not found: {run_id}")
    return report_path.read_text(encoding="utf-8")


def get_run_record(run_id: str, workspace_root: str | Path = "workspace/runs") -> dict[str, Any] | None:
    records = list_run_records(workspace_root=workspace_root, limit=500)
    return next((record for record in records if record.get("run_id") == run_id), None)


def _run_summary(state: ReviewState, *, state_path: Path, report_path: Path) -> dict[str, Any]:
    artifact_names = [artifact.name for artifact in state.artifacts]
    fact_store = next((artifact for artifact in state.artifacts if artifact.name == "fact_store"), None)
    review_tasks = state.extracted_facts.get("review_tasks", [])
    pending_review_tasks = [task for task in review_tasks if task.get("status") == "pending"]
    supplement_tasks = [task for task in review_tasks if task.get("task_type") == "supplement"]
    verification_summary = state.extracted_facts.get("external_verification_summary", {})
    return {
        "run_id": state.run_id,
        "case_id": state.case_id,
        "domain": state.domain,
        "started_at": state.started_at,
        "finished_at": state.finished_at,
        "workspace_path": state.workspace_path,
        "state_path": str(state_path),
        "report_path": str(report_path),
        "fact_store_path": fact_store.path if fact_store else None,
        "risk_count": len(state.risk_candidates),
        "risk_categories": [risk.category for risk in state.risk_candidates],
        "review_task_count": len(review_tasks),
        "pending_review_task_count": len(pending_review_tasks),
        "supplement_task_count": len(supplement_tasks),
        "external_verification": {
            "check_count": verification_summary.get("check_count", 0),
            "failed_or_warn_count": verification_summary.get("failed_or_warn_count", 0),
            "all_passed": verification_summary.get("all_passed", False),
        },
        "trace_count": len(state.trace_events),
        "guardrail_failures": [
            result.guardrail_id for result in state.guardrail_results if not result.passed
        ],
        "artifact_names": artifact_names,
        "llm_risk_analysis_used": _artifact_flag(state, "llm_risk_analysis", "used"),
        "llm_risk_analysis_fallback": _artifact_flag(state, "llm_risk_analysis", "fallback_used"),
        "evidence_critic_used": _nested_artifact_flag(state, "evidence_citation_critic", ["metadata", "used"]),
        "evidence_critic_fallback": _nested_artifact_flag(state, "evidence_citation_critic", ["metadata", "fallback_used"]),
        "llm_report_used": _artifact_flag(state, "llm_report_generation", "used"),
        "llm_report_fallback": _artifact_flag(state, "llm_report_generation", "fallback_used"),
    }


def _artifact_flag(state: ReviewState, name: str, key: str) -> bool | None:
    artifact = next((item for item in state.artifacts if item.name == name), None)
    if not artifact or not isinstance(artifact.data, dict):
        return None
    value = artifact.data.get(key)
    return value if isinstance(value, bool) else None


def _nested_artifact_flag(state: ReviewState, name: str, keys: list[str]) -> bool | None:
    artifact = next((item for item in state.artifacts if item.name == name), None)
    value: Any = artifact.data if artifact else None
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value if isinstance(value, bool) else None


def _index_path(run_dir: Path) -> Path:
    return run_dir.parent / RUN_INDEX_FILENAME


def _load_index(index_path: Path) -> dict[str, Any]:
    if not index_path.exists():
        return {"runs": []}
    return json.loads(index_path.read_text(encoding="utf-8"))
