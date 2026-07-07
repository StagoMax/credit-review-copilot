from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Callable

from .models import ReviewState, TraceEvent, coerce_review_state, new_id

NodeFn = Callable[[ReviewState], ReviewState]


def build_langgraph_app(nodes: Iterable[tuple[str, NodeFn]]) -> Any:
    """Build a LangGraph app for the harness nodes.

    The default MVP runner is deterministic and dependency-light for local
    tests. This adapter is the production-facing integration point: the same
    node functions can be compiled into a LangGraph StateGraph when durable
    execution, checkpointing, interrupts, or LangGraph Studio inspection are
    needed.
    """

    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("LangGraph is not installed. Run `pip install -e .[dev]`.") from exc

    graph = StateGraph(ReviewState)
    node_names: list[str] = []
    for name, fn in nodes:
        graph.add_node(name, _traceable_node(name, fn))
        node_names.append(name)

    previous = START
    for name in node_names:
        graph.add_edge(previous, name)
        previous = name
    graph.add_edge(previous, END)
    return graph.compile()


def invoke_langgraph_app(app: Any, state: ReviewState) -> ReviewState:
    return coerce_review_state(app.invoke(state))


def _traceable_node(name: str, fn: NodeFn) -> NodeFn:
    def wrapped(raw_state: ReviewState) -> ReviewState:
        state = coerce_review_state(raw_state)
        before_evidence = {e.evidence_id for e in state.evidence_spans}
        before_guardrails = {g.guardrail_id for g in state.guardrail_results}
        state = fn(state)
        new_evidence = [e.evidence_id for e in state.evidence_spans if e.evidence_id not in before_evidence]
        new_guardrails = [g.guardrail_id for g in state.guardrail_results if g.guardrail_id not in before_guardrails]
        state.trace_events.append(
            TraceEvent(
                event_id=new_id("trace"),
                run_id=state.run_id,
                node_name=name,
                event_type="node_completed",
                input_summary=(
                    f"documents={len(state.documents)}, evidence={len(state.evidence_spans)}, "
                    f"risks={len(state.risk_candidates)}, guardrails={len(state.guardrail_results)}"
                ),
                output_ref=state.artifacts[-1].path or state.artifacts[-1].name if state.artifacts else None,
                evidence_ids=new_evidence,
                guardrail_results=new_guardrails,
            )
        )
        return state

    return wrapped
