from __future__ import annotations

from credit_review.rag_eval import evaluate_risk_signal_policy_retrieval, load_risk_signal_eval_cases


def test_risk_signal_policy_eval_compares_structured_and_text_baseline(monkeypatch, tmp_path):
    monkeypatch.setattr("credit_review.policies.USE_MILVUS", False)
    output_path = tmp_path / "risk_signal_rag_eval.json"

    report = evaluate_risk_signal_policy_retrieval(output_path=output_path)

    assert output_path.exists()
    assert report["eval_name"] == "risk_signal_policy_retrieval"
    assert report["case_count"] == len(load_risk_signal_eval_cases())
    assert set(report["strategies"]) == {"structured_signal_taxonomy", "text_only_baseline"}
    assert report["strategies"]["structured_signal_taxonomy"]["recall_at_3"] >= 0.5
    assert "mrr" in report["lift"]
    assert "风险码：" in report["reports"][0]["search_plan"]["query"]
    assert report["reports"][0]["search_plan"]["tags"]
