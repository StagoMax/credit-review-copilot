from __future__ import annotations

from credit_review.batch_jobs import PersistentJobStore


def test_persistent_job_store_can_enqueue_hundred_case_batch(tmp_path):
    store = PersistentJobStore(tmp_path / "review_jobs.sqlite3")
    cases = [
        {
            "case_id": f"case_{index:03d}",
            "documents": [],
        }
        for index in range(100)
    ]

    batch = store.create_batch(
        cases=cases,
        source="unit_test_large_batch",
        requested_concurrency=8,
        max_attempts=2,
    )

    assert batch["total_count"] == 100
    assert batch["queued_count"] == 100
    assert batch["requested_concurrency"] == 8

    jobs = store.list_jobs(batch_id=batch["batch_id"], limit=120)
    assert len(jobs) == 100
    assert {job["status"] for job in jobs} == {"queued"}
    assert {job["max_attempts"] for job in jobs} == {2}

    status = store.queue_status()
    assert status["jobs"]["queued"] == 100
    assert status["batches"]["queued"] == 1

    detail = store.get_batch(batch["batch_id"], include_jobs=True)
    assert len(detail["jobs"]) == 100


def test_persistent_job_store_can_cancel_and_retry_failed_jobs(tmp_path):
    store = PersistentJobStore(tmp_path / "review_jobs.sqlite3")
    batch = store.create_batch(
        cases=[
            {"case_id": "case_cancel", "documents": []},
            {"case_id": "case_fail", "documents": []},
        ],
        source="unit_test_control",
    )
    jobs = store.list_jobs(batch_id=batch["batch_id"])
    cancelled = store.cancel_job(jobs[0]["job_id"], operator="tester")
    assert cancelled["status"] == "cancelled"

    claimed = store.claim_next_job("worker_test")
    assert claimed["case_id"] == "case_fail"
    failed = store.fail_job(claimed["job_id"], "unit test failure")
    assert failed["status"] == "failed"

    retried_batch = store.retry_failed_batch(batch["batch_id"], operator="tester")
    statuses = {job["case_id"]: job["status"] for job in retried_batch["jobs"]}
    assert statuses["case_cancel"] == "cancelled"
    assert statuses["case_fail"] == "queued"
