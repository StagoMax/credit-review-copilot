from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol

from .models import HarnessRunResult, ReviewState, TraceEvent, ensure_workspace, new_id, utc_now_iso


class ReviewNode(Protocol):
    name: str

    def __call__(self, state: ReviewState) -> ReviewState:
        ...


NodeFn = Callable[[ReviewState], ReviewState]
ProgressCallback = Callable[[dict], None]


class GraphRunner:
    """Small deterministic runner with a LangGraph-compatible mental model.

    The project is designed to use LangGraph for production orchestration.
    This runner keeps the MVP runnable in a fresh environment while preserving
    explicit state, node ordering, trace events, and replayable artifacts.
    """

    def __init__(
        self,
        *,
        domain: str,
        graph_version: str,
        domain_pack_version: str,
        nodes: Iterable[tuple[str, NodeFn]],
        workspace_root: str | Path = "workspace/runs",
    ) -> None:
        self.domain = domain
        self.graph_version = graph_version
        self.domain_pack_version = domain_pack_version
        self.nodes = list(nodes)
        self.workspace_root = Path(workspace_root)

    def create_state(self, case_id: str, documents: list[dict]) -> ReviewState:
        run_id = new_id("run")
        workspace = ensure_workspace(self.workspace_root / run_id)
        return ReviewState(
            run_id=run_id,
            case_id=case_id,
            domain=self.domain,
            workspace_path=str(workspace),
            graph_version=self.graph_version,
            domain_pack_version=self.domain_pack_version,
            documents=documents,
        )

    def run(
        self,
        *,
        case_id: str,
        documents: list[dict],
        progress_callback: ProgressCallback | None = None,
    ) -> HarnessRunResult:
        state = self.create_state(case_id, documents)
        self._emit_progress(
            progress_callback,
            {
                "event_type": "run_started",
                "run_id": state.run_id,
                "case_id": state.case_id,
                "node_count": len(self.nodes),
                "message": "运行工作区已创建",
            },
        )
        try:
            for index, (node_name, node) in enumerate(self.nodes, start=1):
                self._emit_progress(
                    progress_callback,
                    {
                        "event_type": "node_started",
                        "run_id": state.run_id,
                        "case_id": state.case_id,
                        "node_name": node_name,
                        "node_index": index,
                        "node_count": len(self.nodes),
                        "input_summary": self._summarize_state(state),
                    },
                )
                before_evidence = {e.evidence_id for e in state.evidence_spans}
                before_guardrails = {g.guardrail_id for g in state.guardrail_results}
                state = node(state)
                new_evidence = [e.evidence_id for e in state.evidence_spans if e.evidence_id not in before_evidence]
                new_guardrails = [g.guardrail_id for g in state.guardrail_results if g.guardrail_id not in before_guardrails]
                trace_event = TraceEvent(
                    event_id=new_id("trace"),
                    run_id=state.run_id,
                    node_name=node_name,
                    event_type="node_completed",
                    input_summary=self._summarize_state(state),
                    output_ref=self._latest_artifact_ref(state),
                    evidence_ids=new_evidence,
                    guardrail_results=new_guardrails,
                )
                state.trace_events.append(trace_event)
                self._emit_progress(
                    progress_callback,
                    {
                        "event_type": "node_completed",
                        "run_id": state.run_id,
                        "case_id": state.case_id,
                        "node_name": node_name,
                        "node_index": index,
                        "node_count": len(self.nodes),
                        "input_summary": trace_event.input_summary,
                        "output_ref": trace_event.output_ref,
                        "evidence_ids": new_evidence,
                        "guardrail_results": new_guardrails,
                        "risk_count": len(state.risk_candidates),
                        "evidence_count": len(state.evidence_spans),
                        "artifact_count": len(state.artifacts),
                    },
                )
        except Exception as exc:
            state.finished_at = utc_now_iso()
            self._emit_progress(
                progress_callback,
                {
                    "event_type": "run_failed",
                    "run_id": state.run_id,
                    "case_id": state.case_id,
                    "message": str(exc),
                },
            )
            raise
        state.finished_at = utc_now_iso()
        self._emit_progress(
            progress_callback,
            {
                "event_type": "run_completed",
                "run_id": state.run_id,
                "case_id": state.case_id,
                "node_count": len(self.nodes),
                "risk_count": len(state.risk_candidates),
                "evidence_count": len(state.evidence_spans),
                "artifact_count": len(state.artifacts),
            },
        )
        return HarnessRunResult(state=state, completed=True)

    @staticmethod
    def _emit_progress(callback: ProgressCallback | None, event: dict) -> None:
        if callback:
            callback(event)

    @staticmethod
    def _latest_artifact_ref(state: ReviewState) -> str | None:
        if not state.artifacts:
            return None
        artifact = state.artifacts[-1]
        return artifact.path or artifact.name

    @staticmethod
    def _summarize_state(state: ReviewState) -> str:
        return (
            f"documents={len(state.documents)}, evidence={len(state.evidence_spans)}, "
            f"risks={len(state.risk_candidates)}, guardrails={len(state.guardrail_results)}"
        )
