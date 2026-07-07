from __future__ import annotations

from fastapi.testclient import TestClient

from credit_review import poc_eval
from credit_review.api import app


def test_poc_eval_sample_summary_has_comparison():
    summary = poc_eval.summarize_poc_eval(include_sample=True)

    assert summary["observation_count"] >= 10
    assert summary["sample_observation_count"] >= 10
    assert summary["modes"]["human_baseline"]["avg_elapsed_seconds"] > summary["modes"]["copilot_assisted"]["avg_elapsed_seconds"]
    assert summary["modes"]["copilot_assisted"]["avg_recall"] >= summary["modes"]["human_baseline"]["avg_recall"]
    assert summary["comparison"]["speedup"] > 1
    assert summary["comparison"]["time_saved_rate"] > 0


def test_poc_eval_record_observation_to_temp_file(tmp_path):
    path = tmp_path / "observations.jsonl"
    record = poc_eval.record_observation(
        {
            "case_id": "case_purpose_mismatch",
            "mode": "copilot_assisted",
            "reviewer": "pytest",
            "elapsed_seconds": 120,
            "detected_categories": ["purpose_mismatch"],
            "evidence_correct_count": 2,
            "evidence_total_count": 2,
            "report_edit_ratio": 0.1,
        },
        path=path,
    )

    assert record["observation_id"].startswith("poc_obs_")
    assert path.exists()
    assert "case_purpose_mismatch" in path.read_text(encoding="utf-8")


def test_poc_eval_api_records_observation(monkeypatch, tmp_path):
    monkeypatch.setattr(poc_eval, "OBSERVATIONS_PATH", tmp_path / "api_observations.jsonl")
    client = TestClient(app)

    before = client.get("/poc-eval/summary")
    assert before.status_code == 200
    assert before.json()["sample_observation_count"] >= 10

    response = client.post(
        "/poc-eval/observations",
        json={
            "case_id": "case_income_mismatch",
            "mode": "human_baseline",
            "reviewer": "pytest",
            "elapsed_seconds": 600,
            "detected_categories": ["income_consistency"],
            "evidence_correct_count": 1,
            "evidence_total_count": 2,
            "report_edit_ratio": 0.5,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["record"]["case_id"] == "case_income_mismatch"
    assert body["summary"]["manual_observation_count"] == 1
