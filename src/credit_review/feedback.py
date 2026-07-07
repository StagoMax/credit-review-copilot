from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from review_harness.models import utc_now_iso

FEEDBACK_PATH = Path("workspace/feedback/review_feedback.jsonl")


def append_feedback(
    *,
    run_id: str,
    case_id: str,
    target_type: str,
    target_id: str,
    action: str,
    note: str = "",
    operator: str = "demo_reviewer",
    feedback_path: str | Path = FEEDBACK_PATH,
) -> dict[str, Any]:
    record = {
        "feedback_id": f"fb_{utc_now_iso().replace(':', '').replace('.', '').replace('+', '')}",
        "run_id": run_id,
        "case_id": case_id,
        "target_type": target_type,
        "target_id": target_id,
        "action": action,
        "note": note,
        "operator": operator,
        "created_at": utc_now_iso(),
    }
    path = Path(feedback_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def list_feedback(
    *,
    run_id: str | None = None,
    case_id: str | None = None,
    feedback_path: str | Path = FEEDBACK_PATH,
) -> list[dict[str, Any]]:
    path = Path(feedback_path)
    if not path.exists():
        return []
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            record = json.loads(line)
            if run_id and record.get("run_id") != run_id:
                continue
            if case_id and record.get("case_id") != case_id:
                continue
            records.append(record)
    return records


def latest_feedback_by_target(records: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        key = (str(record.get("target_type")), str(record.get("target_id")))
        latest[key] = record
    return latest


def apply_feedback_overlay(state: dict[str, Any]) -> dict[str, Any]:
    records = list_feedback(run_id=state.get("run_id"))
    latest = latest_feedback_by_target(records)

    for risk in state.get("risk_candidates", []):
        record = latest.get(("risk", risk.get("risk_id")))
        if record:
            risk["human_review_status"] = record.get("action", risk.get("human_review_status"))
            risk["human_review_note"] = record.get("note", "")
            risk["human_review_updated_at"] = record.get("created_at")

    extracted = state.setdefault("extracted_facts", {})
    for task in extracted.get("review_tasks", []):
        record = latest.get(("review_task", task.get("task_id")))
        if record:
            task["status"] = record.get("action", task.get("status"))
            task["review_note"] = record.get("note", "")
            task["updated_at"] = record.get("created_at")

    state["review_feedback"] = records
    return state
