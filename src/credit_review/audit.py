from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from review_harness.models import utc_now_iso

from .privacy import deidentify_audit_value, pseudonymize_operator

AUDIT_PATH = Path("workspace/audit/audit_log.jsonl")


def append_audit_event(
    *,
    event_type: str,
    operator: str = "demo_reviewer",
    role: str = "credit_reviewer",
    case_id: str | None = None,
    run_id: str | None = None,
    batch_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    summary: str = "",
    metadata: dict[str, Any] | None = None,
    audit_path: str | Path = AUDIT_PATH,
) -> dict[str, Any]:
    record = {
        "audit_id": f"audit_{uuid4().hex[:12]}",
        "event_type": event_type,
        "operator": pseudonymize_operator(operator),
        "role": role,
        "case_id": case_id,
        "run_id": run_id,
        "batch_id": batch_id,
        "target_type": target_type,
        "target_id": target_id,
        "summary": deidentify_audit_value(summary),
        "metadata": deidentify_audit_value(metadata or {}),
        "created_at": utc_now_iso(),
    }
    path = Path(audit_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def list_audit_events(
    *,
    case_id: str | None = None,
    run_id: str | None = None,
    batch_id: str | None = None,
    event_type: str | None = None,
    limit: int = 100,
    audit_path: str | Path = AUDIT_PATH,
) -> list[dict[str, Any]]:
    path = Path(audit_path)
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            record = json.loads(line)
            if case_id and record.get("case_id") != case_id:
                continue
            if run_id and record.get("run_id") != run_id:
                continue
            if batch_id and record.get("batch_id") != batch_id:
                continue
            if event_type and record.get("event_type") != event_type:
                continue
            records.append(record)
    return list(reversed(records))[: max(1, min(limit, 1000))]
