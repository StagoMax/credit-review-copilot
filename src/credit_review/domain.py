from __future__ import annotations

from review_harness import GraphRunner

from .nodes import build_credit_review_nodes


def build_runner(workspace_root: str = "workspace/runs") -> GraphRunner:
    return GraphRunner(
        domain="credit_review",
        graph_version="credit_review_graph_v0.1",
        domain_pack_version="credit_review_pack_v0.1",
        nodes=build_credit_review_nodes(),
        workspace_root=workspace_root,
    )

