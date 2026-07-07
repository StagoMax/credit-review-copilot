from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient

from credit_review.api import app


def test_sample_api_run(monkeypatch):
    monkeypatch.setattr("credit_review.policies.USE_MILVUS", False)
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200
    home = client.get("/")
    assert home.status_code == 200
    assert "信贷材料智能审核" in home.text
    cases = client.get("/cases")
    assert cases.status_code == 200
    assert len(cases.json()) >= 3
    policies = client.get("/policies")
    assert policies.status_code == 200
    assert len(policies.json()) >= 20
    rag_status = client.get("/rag/status")
    assert rag_status.status_code == 200
    assert rag_status.json()["active_backend"] in {"milvus", "jsonl_fallback"}
    llm_status = client.get("/llm/status")
    assert llm_status.status_code == 200
    assert llm_status.json()["enabled"] is False
    rag_search = client.get("/rag/search", params={"q": "收入证明高于工资流水", "tags": "income,statement"})
    assert rag_search.status_code == 200
    assert len(rag_search.json()["results"]) >= 1
    rag_eval = client.get("/rag/eval")
    assert rag_eval.status_code == 200
    assert "available" in rag_eval.json()
    response = client.post("/runs/sample")
    assert response.status_code == 200
    body = response.json()
    assert body["domain"] == "credit_review"
    assert len(body["risk_candidates"]) >= 3
    assert len(body["trace_events"]) == 12
    artifact_names = {artifact["name"] for artifact in body["artifacts"]}
    assert "llm_risk_analysis" in artifact_names
    assert "evidence_citation_critic" in artifact_names
    assert "llm_report_generation" in artifact_names
    assert "external_verifications" in artifact_names
    assert "review_tasks" in artifact_names

    history = client.get("/history")
    assert history.status_code == 200
    assert any(record["run_id"] == body["run_id"] for record in history.json())
    historical = client.get(f"/history/{body['run_id']}")
    assert historical.status_code == 200
    assert historical.json()["run_id"] == body["run_id"]
    historical_json = client.get(f"/history/{body['run_id']}/json")
    assert historical_json.status_code == 200
    assert historical_json.json()["run_id"] == body["run_id"]
    historical_report = client.get(f"/history/{body['run_id']}/report")
    assert historical_report.status_code == 200
    assert "信贷" in historical_report.text

    facts = client.get(f"/runs/{body['run_id']}/facts")
    assert facts.status_code == 200
    facts_body = facts.json()
    assert facts_body["facts"]["application"]["declared_monthly_income"] == 28000
    assert facts_body["facts"]["salary_stats"]["salary_count"] == 6
    assert len(facts_body["facts"]["external_verifications"]) >= 1
    assert len(facts_body["facts"]["review_tasks"]) >= 1
    assert "readonly_sql" in {tool["name"] for tool in facts_body["tools"]}
    assert "external_verifications" in {tool["name"] for tool in facts_body["tools"]}

    sql = client.post(
        f"/runs/{body['run_id']}/sql",
        json={
            "sql": "SELECT COUNT(*) AS txn_count FROM bank_transactions WHERE case_id = ?",
            "params": [body["case_id"]],
        },
    )
    assert sql.status_code == 200
    assert sql.json()["rows"][0]["txn_count"] == 8
    blocked_sql = client.post(f"/runs/{body['run_id']}/sql", json={"sql": "DELETE FROM bank_transactions"})
    assert blocked_sql.status_code == 400

    evidence_id = body["risk_candidates"][0]["evidence_ids"][0]
    evidence = client.get(f"/runs/{body['run_id']}/evidence/{evidence_id}")
    assert evidence.status_code == 200
    assert evidence.json()["evidence_id"] == evidence_id

    risk_feedback = client.post(
        f"/runs/{body['run_id']}/risks/{body['risk_candidates'][0]['risk_id']}/review",
        json={"action": "confirmed", "note": "测试确认", "operator": "pytest"},
    )
    assert risk_feedback.status_code == 200
    assert risk_feedback.json()["state"]["risk_candidates"][0]["human_review_status"] == "confirmed"

    task_id = risk_feedback.json()["state"]["extracted_facts"]["review_tasks"][0]["task_id"]
    task_feedback = client.post(
        f"/runs/{body['run_id']}/review-tasks/{task_id}",
        json={"action": "verified", "note": "已电话核验", "operator": "pytest"},
    )
    assert task_feedback.status_code == 200
    assert task_feedback.json()["state"]["extracted_facts"]["review_tasks"][0]["status"] == "verified"

    specific = client.post("/runs/case_purpose_mismatch")
    assert specific.status_code == 200
    categories = {risk["category"] for risk in specific.json()["risk_candidates"]}
    assert "purpose_mismatch" in categories

    generated_case = client.get("/cases/case_17_purpose_mismatch")
    assert generated_case.status_code == 200
    assert generated_case.json()["case_id"] == "case_17_purpose_mismatch"

    import_response = client.post(
        "/cases/import",
        json={
            "case": {
                "case_id": "pytest_import_case",
                "application": {
                    "applicant_name": "接口导入客户",
                    "declared_monthly_income": 20000,
                    "loan_amount": 120000,
                    "loan_purpose": "经营周转",
                },
                "income_proof": {"person_name": "接口导入客户", "monthly_income": 20000},
                "bank_statement": {
                    "transactions": [
                        {"date": "2026-01-01", "summary": "工资", "counterparty": "A公司", "direction": "in", "amount": 10000, "balance": 20000}
                    ]
                },
                "credit_summary": {"active_loan_balance": 50000, "inquiry_count_3m": 3},
            },
            "source_system": "pytest_los",
            "operator": "pytest",
        },
    )
    assert import_response.status_code == 200
    assert import_response.json()["case"]["metadata"]["source_system"] == "pytest_los"
    assert client.get("/cases/pytest_import_case").status_code == 200

    supplement = client.post(
        "/cases/pytest_import_case/supplements",
        json={"note": "客户补交收入证明。", "operator": "pytest"},
    )
    assert supplement.status_code == 200
    assert supplement.json()["case_id"].startswith("pytest_import_case_sup_")

    eval_summary = client.get("/eval/summary")
    assert eval_summary.status_code == 200
    assert "risk_precision_avg" in eval_summary.json()
    audit = client.get("/audit", params={"case_id": "pytest_import_case"})
    assert audit.status_code == 200
    assert any(item["event_type"] == "case_imported" for item in audit.json())
    for path in Path("data/imported_cases").glob("pytest_import_case*.json"):
        path.unlink()


def test_async_run_job_exposes_progress_and_result(monkeypatch):
    monkeypatch.setattr("credit_review.policies.USE_MILVUS", False)
    client = TestClient(app)
    started = client.post("/runs/case_purpose_mismatch/jobs")
    assert started.status_code == 200
    job = started.json()
    assert job["status"] in {"queued", "running"}
    assert job["case_id"] == "case_purpose_mismatch"

    deadline = time.time() + 60
    while time.time() < deadline:
        response = client.get(f"/jobs/{job['job_id']}")
        assert response.status_code == 200
        job = response.json()
        if job["status"] == "completed":
            break
        time.sleep(0.2)

    assert job["status"] == "completed"
    event_types = {event["event_type"] for event in job["events"]}
    assert "node_started" in event_types
    assert "node_completed" in event_types
    assert "history_saved" in event_types
    assert job["result"]["case_id"] == "case_purpose_mismatch"

    case_history = client.get("/cases/case_purpose_mismatch/history")
    assert case_history.status_code == 200
    assert any(record["run_id"] == job["run_id"] for record in case_history.json())


def test_batch_run_queue_processes_multiple_cases(monkeypatch):
    monkeypatch.setattr("credit_review.policies.USE_MILVUS", False)
    client = TestClient(app)
    queue = client.get("/queue/status")
    assert queue.status_code == 200
    assert queue.json()["worker"]["concurrency"] >= 1

    started = client.post(
        "/batches",
        json={
            "case_ids": ["case_invoice_qr_mismatch", "case_verified_but_logic_suspicious"],
            "source": "pytest_batch",
            "max_attempts": 1,
        },
    )
    assert started.status_code == 200
    batch = started.json()
    assert batch["total_count"] == 2
    assert len(batch["jobs"]) == 2

    deadline = time.time() + 90
    while time.time() < deadline:
        response = client.get(f"/batches/{batch['batch_id']}")
        assert response.status_code == 200
        batch = response.json()
        if batch["completed_count"] + batch["failed_count"] == batch["total_count"]:
            break
        time.sleep(0.3)

    assert batch["completed_count"] == 2
    assert batch["failed_count"] == 0
    jobs = client.get(f"/batches/{batch['batch_id']}/jobs")
    assert jobs.status_code == 200
    assert {job["status"] for job in jobs.json()} == {"completed"}
    assert all(job["run_id"] for job in jobs.json())
