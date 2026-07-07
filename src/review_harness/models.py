from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


@dataclass(slots=True)
class EvidenceSpan:
    evidence_id: str
    document_id: str
    document_type: str
    text_excerpt: str
    page: int | None = None
    table_row: int | None = None
    bbox: list[float] | None = None
    parsed_value: Any | None = None
    confidence: float = 1.0
    produced_by: str = "unknown"
    source_hash: str | None = None


@dataclass(slots=True)
class RiskSignal:
    risk_id: str
    category: str
    severity: Literal["high", "medium", "low", "info"]
    title: str
    description: str
    evidence_ids: list[str]
    source: str
    suggested_action: str
    policy_refs: list[str] = field(default_factory=list)
    human_review_status: str = "pending"
    risk_code: str = ""
    rule_id: str = ""
    feature_values: dict[str, Any] = field(default_factory=dict)
    policy_search: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GuardrailResult:
    guardrail_id: str
    passed: bool
    message: str
    target_id: str | None = None
    severity: str = "info"


@dataclass(slots=True)
class HumanReviewRequest:
    request_id: str
    reason: str
    target_ids: list[str]
    status: str = "pending"


@dataclass(slots=True)
class Artifact:
    artifact_id: str
    name: str
    kind: str
    path: str | None = None
    data: Any | None = None
    produced_by: str = "unknown"


@dataclass(slots=True)
class TraceEvent:
    event_id: str
    run_id: str
    node_name: str
    event_type: str
    input_summary: str
    output_ref: str | None = None
    tool_calls: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    guardrail_results: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)


@dataclass(slots=True)
class ReviewState:
    run_id: str
    case_id: str
    domain: str
    workspace_path: str
    graph_version: str
    domain_pack_version: str
    documents: list[dict[str, Any]] = field(default_factory=list)
    extracted_facts: dict[str, Any] = field(default_factory=dict)
    evidence_spans: list[EvidenceSpan] = field(default_factory=list)
    risk_candidates: list[RiskSignal] = field(default_factory=list)
    policy_refs: list[dict[str, Any]] = field(default_factory=list)
    guardrail_results: list[GuardrailResult] = field(default_factory=list)
    human_review_requests: list[HumanReviewRequest] = field(default_factory=list)
    report_draft: str | None = None
    artifacts: list[Artifact] = field(default_factory=list)
    trace_events: list[TraceEvent] = field(default_factory=list)
    started_at: str = field(default_factory=utc_now_iso)
    finished_at: str | None = None

    def evidence_by_id(self) -> dict[str, EvidenceSpan]:
        return {e.evidence_id: e for e in self.evidence_spans}

    def add_artifact(self, name: str, kind: str, produced_by: str, data: Any = None, path: str | None = None) -> Artifact:
        artifact = Artifact(
            artifact_id=new_id("artifact"),
            name=name,
            kind=kind,
            path=path,
            data=data,
            produced_by=produced_by,
        )
        self.artifacts.append(artifact)
        return artifact


@dataclass(slots=True)
class HarnessRunResult:
    state: ReviewState
    completed: bool


def ensure_workspace(path: str | Path) -> Path:
    root = Path(path)
    for child in ["inputs", "parsed", "evidence", "reports", "traces"]:
        (root / child).mkdir(parents=True, exist_ok=True)
    return root


def coerce_review_state(value: ReviewState | dict[str, Any]) -> ReviewState:
    if isinstance(value, ReviewState):
        return value
    data = dict(value)

    def coerce_list(items: list[Any], cls: type) -> list[Any]:
        coerced = []
        for item in items:
            coerced.append(item if isinstance(item, cls) else cls(**item))
        return coerced

    data["evidence_spans"] = coerce_list(data.get("evidence_spans", []), EvidenceSpan)
    data["risk_candidates"] = coerce_list(data.get("risk_candidates", []), RiskSignal)
    data["guardrail_results"] = coerce_list(data.get("guardrail_results", []), GuardrailResult)
    data["human_review_requests"] = coerce_list(data.get("human_review_requests", []), HumanReviewRequest)
    data["artifacts"] = coerce_list(data.get("artifacts", []), Artifact)
    data["trace_events"] = coerce_list(data.get("trace_events", []), TraceEvent)
    return ReviewState(**data)
