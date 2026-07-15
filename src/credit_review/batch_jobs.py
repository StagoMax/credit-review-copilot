from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .domain import build_runner
from .privacy import deidentify_audit_value, deidentify_case
from .run_history import save_run_record
from .serialization import to_plain

DEFAULT_JOB_DB = Path(os.getenv("CREDIT_REVIEW_JOB_DB", "workspace/jobs/review_jobs.sqlite3"))
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class PersistentJobStore:
    """SQLite-backed queue used by the API worker pool.

    The table layout mirrors a production PostgreSQL queue closely enough for
    the demo to exercise durable job state, batch progress, retry and replay.
    """

    def __init__(self, path: str | Path = DEFAULT_JOB_DB) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS review_batches (
                    batch_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    source TEXT NOT NULL,
                    requested_concurrency INTEGER,
                    llm_profile TEXT,
                    total_count INTEGER NOT NULL DEFAULT 0,
                    queued_count INTEGER NOT NULL DEFAULT 0,
                    running_count INTEGER NOT NULL DEFAULT 0,
                    completed_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    cancelled_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS review_jobs (
                    job_id TEXT PRIMARY KEY,
                    batch_id TEXT,
                    case_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    active_node TEXT,
                    run_id TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 1,
                    priority INTEGER NOT NULL DEFAULT 100,
                    worker_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    error TEXT,
                    case_json TEXT NOT NULL,
                    result_json TEXT,
                    result_path TEXT,
                    cost_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(batch_id) REFERENCES review_batches(batch_id)
                );

                CREATE TABLE IF NOT EXISTS review_job_events (
                    event_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    node_name TEXT,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(job_id) REFERENCES review_jobs(job_id)
                );

                CREATE INDEX IF NOT EXISTS idx_review_jobs_status_priority
                    ON review_jobs(status, priority, created_at);
                CREATE INDEX IF NOT EXISTS idx_review_jobs_batch
                    ON review_jobs(batch_id, status);
                CREATE INDEX IF NOT EXISTS idx_review_job_events_job
                    ON review_job_events(job_id, created_at);
                """
            )

    def recover_interrupted_jobs(self) -> int:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT job_id FROM review_jobs WHERE status = 'running'"
            ).fetchall()
            for row in rows:
                conn.execute(
                    """
                    UPDATE review_jobs
                    SET status = 'queued', active_node = NULL, worker_id = NULL,
                        updated_at = ?, error = 'Recovered after API restart.'
                    WHERE job_id = ?
                    """,
                    (now, row["job_id"]),
                )
                self._append_event_conn(
                    conn,
                    row["job_id"],
                    {
                        "event_type": "job_recovered",
                        "message": "服务重启后任务已重新进入队列。",
                    },
                )
            self._refresh_all_batches_conn(conn)
            return len(rows)

    def create_job(
        self,
        *,
        case: dict,
        batch_id: str | None = None,
        source: str = "single_case",
        max_attempts: int = 1,
        priority: int = 100,
    ) -> dict:
        case = deidentify_case(case)
        job_id = new_id("job")
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            if batch_id is None:
                batch_id = new_id("batch")
                conn.execute(
                    """
                    INSERT INTO review_batches (
                        batch_id, status, source, requested_concurrency, llm_profile,
                        total_count, queued_count, created_at, updated_at, metadata_json
                    ) VALUES (?, 'queued', ?, NULL, ?, 1, 1, ?, ?, ?)
                    """,
                    (
                        batch_id,
                        source,
                        os.getenv("CREDIT_REVIEW_LLM_PROFILE", "cheap_first"),
                        now,
                        now,
                        _json_dumps({"mode": "single_case"}),
                    ),
                )
            conn.execute(
                """
                INSERT INTO review_jobs (
                    job_id, batch_id, case_id, status, attempts, max_attempts, priority,
                    created_at, updated_at, case_json
                ) VALUES (?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    batch_id,
                    case["case_id"],
                    max(1, int(max_attempts)),
                    priority,
                    now,
                    now,
                    _json_dumps(case),
                ),
            )
            self._append_event_conn(
                conn,
                job_id,
                {
                    "event_type": "queued",
                    "case_id": case["case_id"],
                    "message": "任务已进入持久化审核队列。",
                },
            )
            self._refresh_batch_counts_conn(conn, batch_id)
        return self.get_job(job_id)

    def create_batch(
        self,
        *,
        cases: list[dict],
        source: str = "batch_api",
        requested_concurrency: int | None = None,
        max_attempts: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> dict:
        cases = [deidentify_case(case) for case in cases]
        batch_id = new_id("batch")
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO review_batches (
                    batch_id, status, source, requested_concurrency, llm_profile,
                    total_count, queued_count, created_at, updated_at, metadata_json
                ) VALUES (?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    source,
                    requested_concurrency,
                    os.getenv("CREDIT_REVIEW_LLM_PROFILE", "cheap_first"),
                    len(cases),
                    len(cases),
                    now,
                    now,
                    _json_dumps(deidentify_audit_value(metadata or {}, scope="batch")),
                ),
            )
            for index, case in enumerate(cases):
                job_id = new_id("job")
                conn.execute(
                    """
                    INSERT INTO review_jobs (
                        job_id, batch_id, case_id, status, attempts, max_attempts,
                        priority, created_at, updated_at, case_json
                    ) VALUES (?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        batch_id,
                        case["case_id"],
                        max(1, int(max_attempts)),
                        100 + index,
                        now,
                        now,
                        _json_dumps(case),
                    ),
                )
                self._append_event_conn(
                    conn,
                    job_id,
                    {
                        "event_type": "queued",
                        "case_id": case["case_id"],
                        "batch_id": batch_id,
                        "message": "批量任务已进入持久化审核队列。",
                    },
                )
            self._refresh_batch_counts_conn(conn, batch_id)
        return self.get_batch(batch_id, include_jobs=True)

    def claim_next_job(self, worker_id: str) -> dict | None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM review_jobs
                WHERE status = 'queued'
                ORDER BY priority ASC, created_at ASC
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE review_jobs
                SET status = 'running', active_node = 'startup', attempts = attempts + 1,
                    worker_id = ?, started_at = COALESCE(started_at, ?), updated_at = ?
                WHERE job_id = ? AND status = 'queued'
                """,
                (worker_id, now, now, row["job_id"]),
            )
            self._append_event_conn(
                conn,
                row["job_id"],
                {"event_type": "job_started", "message": f"Worker {worker_id} 已领取任务。"},
            )
            if row["batch_id"]:
                self._refresh_batch_counts_conn(conn, row["batch_id"])
        return self.get_job(row["job_id"])

    def append_event(self, job_id: str, event: dict) -> None:
        with self._lock, self._connect() as conn:
            self._append_event_conn(conn, job_id, event)
            event_type = event.get("event_type")
            active_node = event.get("node_name") if event_type == "node_started" else None
            if event.get("run_id"):
                conn.execute(
                    "UPDATE review_jobs SET run_id = ?, updated_at = ? WHERE job_id = ?",
                    (event["run_id"], utc_now_iso(), job_id),
                )
            if event_type == "node_started":
                conn.execute(
                    "UPDATE review_jobs SET active_node = ?, updated_at = ? WHERE job_id = ?",
                    (active_node, utc_now_iso(), job_id),
                )
            elif event_type in {"node_completed", "run_completed", "run_failed"}:
                conn.execute(
                    "UPDATE review_jobs SET updated_at = ? WHERE job_id = ?",
                    (utc_now_iso(), job_id),
                )

    def complete_job(
        self,
        job_id: str,
        *,
        run_id: str,
        result: dict,
        result_path: str | None,
        cost: dict[str, Any],
    ) -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT batch_id FROM review_jobs WHERE job_id = ?", (job_id,)).fetchone()
            conn.execute(
                """
                UPDATE review_jobs
                SET status = 'completed', active_node = NULL, run_id = ?, result_json = ?,
                    result_path = ?, cost_json = ?, finished_at = ?, updated_at = ?, error = NULL
                WHERE job_id = ?
                """,
                (run_id, _json_dumps(result), result_path, _json_dumps(cost), now, now, job_id),
            )
            self._append_event_conn(
                conn,
                job_id,
                {"event_type": "job_completed", "run_id": run_id, "message": "任务已完成。"},
            )
            if row and row["batch_id"]:
                self._refresh_batch_counts_conn(conn, row["batch_id"])
        return self.get_job(job_id)

    def fail_job(self, job_id: str, error: str) -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT batch_id, attempts, max_attempts FROM review_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if not row:
                raise KeyError(job_id)
            should_retry = int(row["attempts"] or 0) < int(row["max_attempts"] or 1)
            status = "queued" if should_retry else "failed"
            conn.execute(
                """
                UPDATE review_jobs
                SET status = ?, active_node = NULL, worker_id = NULL, error = ?,
                    finished_at = CASE WHEN ? = 'failed' THEN ? ELSE finished_at END,
                    updated_at = ?
                WHERE job_id = ?
                """,
                (status, error, status, now, now, job_id),
            )
            self._append_event_conn(
                conn,
                job_id,
                {
                    "event_type": "job_retry_scheduled" if should_retry else "job_failed",
                    "message": error,
                },
            )
            if row["batch_id"]:
                self._refresh_batch_counts_conn(conn, row["batch_id"])
        return self.get_job(job_id)

    def retry_job(self, job_id: str) -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT batch_id FROM review_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise KeyError(job_id)
            conn.execute(
                """
                UPDATE review_jobs
                SET status = 'queued', active_node = NULL, worker_id = NULL, error = NULL,
                    result_json = NULL, result_path = NULL, finished_at = NULL, updated_at = ?
                WHERE job_id = ?
                """,
                (now, job_id),
            )
            self._append_event_conn(conn, job_id, {"event_type": "job_retry_requested", "message": "人工触发重试。"})
            if row["batch_id"]:
                self._refresh_batch_counts_conn(conn, row["batch_id"])
        return self.get_job(job_id)

    def cancel_job(self, job_id: str, *, operator: str = "demo_reviewer") -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT batch_id, status FROM review_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if not row:
                raise KeyError(job_id)
            if row["status"] == "queued":
                conn.execute(
                    """
                    UPDATE review_jobs
                    SET status = 'cancelled', active_node = NULL, worker_id = NULL,
                        error = NULL, finished_at = ?, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (now, now, job_id),
                )
                message = "任务已取消。"
            elif row["status"] == "running":
                message = "任务正在运行，已记录取消请求；当前 Demo 不强杀正在执行的模型调用。"
            else:
                message = f"任务已处于 {row['status']} 状态，无需取消。"
            self._append_event_conn(
                conn,
                job_id,
                {
                    "event_type": "job_cancel_requested" if row["status"] == "running" else "job_cancelled",
                    "message": message,
                    "operator": operator,
                },
            )
            if row["batch_id"]:
                self._refresh_batch_counts_conn(conn, row["batch_id"])
        return self.get_job(job_id)

    def cancel_batch(self, batch_id: str, *, operator: str = "demo_reviewer") -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            batch = conn.execute("SELECT batch_id FROM review_batches WHERE batch_id = ?", (batch_id,)).fetchone()
            if not batch:
                raise KeyError(batch_id)
            queued = conn.execute(
                "SELECT job_id FROM review_jobs WHERE batch_id = ? AND status = 'queued'",
                (batch_id,),
            ).fetchall()
            running = conn.execute(
                "SELECT job_id FROM review_jobs WHERE batch_id = ? AND status = 'running'",
                (batch_id,),
            ).fetchall()
            conn.execute(
                """
                UPDATE review_jobs
                SET status = 'cancelled', active_node = NULL, worker_id = NULL,
                    finished_at = ?, updated_at = ?
                WHERE batch_id = ? AND status = 'queued'
                """,
                (now, now, batch_id),
            )
            for row in queued:
                self._append_event_conn(
                    conn,
                    row["job_id"],
                    {"event_type": "job_cancelled", "message": "批次取消，未开始任务已取消。", "operator": operator},
                )
            for row in running:
                self._append_event_conn(
                    conn,
                    row["job_id"],
                    {
                        "event_type": "job_cancel_requested",
                        "message": "批次取消请求已记录；运行中任务完成后不再追加新任务。",
                        "operator": operator,
                    },
                )
            self._refresh_batch_counts_conn(conn, batch_id)
        return self.get_batch(batch_id, include_jobs=True)

    def retry_failed_batch(self, batch_id: str, *, operator: str = "demo_reviewer") -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            batch = conn.execute("SELECT batch_id FROM review_batches WHERE batch_id = ?", (batch_id,)).fetchone()
            if not batch:
                raise KeyError(batch_id)
            rows = conn.execute(
                "SELECT job_id FROM review_jobs WHERE batch_id = ? AND status = 'failed'",
                (batch_id,),
            ).fetchall()
            conn.execute(
                """
                UPDATE review_jobs
                SET status = 'queued', active_node = NULL, worker_id = NULL,
                    error = NULL, result_json = NULL, result_path = NULL,
                    finished_at = NULL, updated_at = ?
                WHERE batch_id = ? AND status = 'failed'
                """,
                (now, batch_id),
            )
            for row in rows:
                self._append_event_conn(
                    conn,
                    row["job_id"],
                    {"event_type": "job_retry_requested", "message": "批次失败任务重试。", "operator": operator},
                )
            self._refresh_batch_counts_conn(conn, batch_id)
        return self.get_batch(batch_id, include_jobs=True)

    def get_job(self, job_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM review_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise KeyError(job_id)
            events = conn.execute(
                "SELECT * FROM review_job_events WHERE job_id = ? ORDER BY created_at ASC",
                (job_id,),
            ).fetchall()
        return self._job_payload(row, events)

    def list_jobs(self, *, batch_id: str | None = None, limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            if batch_id:
                rows = conn.execute(
                    "SELECT * FROM review_jobs WHERE batch_id = ? ORDER BY created_at ASC LIMIT ?",
                    (batch_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM review_jobs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._job_payload(row, []) for row in rows]

    def get_batch(self, batch_id: str, *, include_jobs: bool = False) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM review_batches WHERE batch_id = ?", (batch_id,)).fetchone()
            if not row:
                raise KeyError(batch_id)
        payload = self._batch_payload(row)
        payload["cost_summary"] = self.batch_cost_summary(batch_id)
        if include_jobs:
            payload["jobs"] = self.list_jobs(batch_id=batch_id, limit=1000)
        return payload

    def list_batches(self, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM review_batches ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._batch_payload(row) for row in rows]

    def batch_cost_summary(self, batch_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT cost_json, started_at, finished_at FROM review_jobs WHERE batch_id = ?",
                (batch_id,),
            ).fetchall()
        llm_calls = 0
        prompt_context_chars = 0
        models: set[str] = set()
        completed_jobs = 0
        durations: list[float] = []
        for row in rows:
            cost = _json_loads(row["cost_json"], {})
            if cost:
                llm_calls += int(cost.get("llm_calls_used") or 0)
                prompt_context_chars += int(cost.get("prompt_context_chars") or 0)
                models.update(str(model) for model in cost.get("models") or [])
            if row["started_at"] and row["finished_at"]:
                started = _parse_epoch(row["started_at"])
                finished = _parse_epoch(row["finished_at"])
                if started and finished and finished >= started:
                    durations.append(finished - started)
            completed_jobs += 1 if cost else 0
        estimated_tokens = round(prompt_context_chars / 1.8) if prompt_context_chars else 0
        return {
            "completed_jobs_with_cost": completed_jobs,
            "llm_calls_used": llm_calls,
            "prompt_context_chars": prompt_context_chars,
            "estimated_prompt_tokens": estimated_tokens,
            "models": sorted(models),
            "avg_duration_seconds": round(sum(durations) / len(durations), 2) if durations else None,
            "note": "成本为本地估算。生产应由模型网关返回 token 与计费明细。",
        }

    def queue_status(self) -> dict:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM review_jobs GROUP BY status"
            ).fetchall()
            batch_rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM review_batches GROUP BY status"
            ).fetchall()
        return {
            "backend": "sqlite",
            "db_path": str(self.path),
            "jobs": {row["status"]: row["count"] for row in rows},
            "batches": {row["status"]: row["count"] for row in batch_rows},
        }

    def _append_event_conn(self, conn: sqlite3.Connection, job_id: str, event: dict) -> None:
        payload = {
            "event_id": new_id("jobevt"),
            "created_at": utc_now_iso(),
            **event,
        }
        conn.execute(
            """
            INSERT INTO review_job_events (
                event_id, job_id, event_type, node_name, message, created_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload["event_id"],
                job_id,
                payload.get("event_type", "event"),
                payload.get("node_name"),
                payload.get("message"),
                payload["created_at"],
                _json_dumps(payload),
            ),
        )

    def _refresh_all_batches_conn(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT batch_id FROM review_batches").fetchall()
        for row in rows:
            self._refresh_batch_counts_conn(conn, row["batch_id"])

    def _refresh_batch_counts_conn(self, conn: sqlite3.Connection, batch_id: str) -> None:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM review_jobs WHERE batch_id = ? GROUP BY status",
            (batch_id,),
        ).fetchall()
        counts = {row["status"]: int(row["count"]) for row in rows}
        total = sum(counts.values())
        queued = counts.get("queued", 0)
        running = counts.get("running", 0)
        completed = counts.get("completed", 0)
        failed = counts.get("failed", 0)
        cancelled = counts.get("cancelled", 0)
        if total and cancelled == total:
            status = "cancelled"
            finished_at = utc_now_iso()
        elif total and completed + failed + cancelled == total:
            status = "completed" if failed == 0 and cancelled == 0 else "completed_with_errors"
            finished_at = utc_now_iso()
        elif running:
            status = "running"
            finished_at = None
        elif queued:
            status = "queued"
            finished_at = None
        else:
            status = "empty"
            finished_at = None
        conn.execute(
            """
            UPDATE review_batches
            SET status = ?, total_count = ?, queued_count = ?, running_count = ?,
                completed_count = ?, failed_count = ?, cancelled_count = ?,
                updated_at = ?, finished_at = COALESCE(?, finished_at)
            WHERE batch_id = ?
            """,
            (
                status,
                total,
                queued,
                running,
                completed,
                failed,
                cancelled,
                utc_now_iso(),
                finished_at,
                batch_id,
            ),
        )

    @staticmethod
    def _job_payload(row: sqlite3.Row, events: list[sqlite3.Row]) -> dict:
        return {
            "job_id": row["job_id"],
            "batch_id": row["batch_id"],
            "case_id": row["case_id"],
            "run_id": row["run_id"],
            "status": row["status"],
            "active_node": row["active_node"],
            "attempts": row["attempts"],
            "max_attempts": row["max_attempts"],
            "worker_id": row["worker_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "error": row["error"],
            "case": _json_loads(row["case_json"], {}),
            "result": _json_loads(row["result_json"], None),
            "result_path": row["result_path"],
            "cost": _json_loads(row["cost_json"], {}),
            "events": [_json_loads(event["payload_json"], {}) for event in events],
        }

    @staticmethod
    def _batch_payload(row: sqlite3.Row) -> dict:
        return {
            "batch_id": row["batch_id"],
            "status": row["status"],
            "source": row["source"],
            "requested_concurrency": row["requested_concurrency"],
            "llm_profile": row["llm_profile"],
            "total_count": row["total_count"],
            "queued_count": row["queued_count"],
            "running_count": row["running_count"],
            "completed_count": row["completed_count"],
            "failed_count": row["failed_count"],
            "cancelled_count": row["cancelled_count"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
            "metadata": _json_loads(row["metadata_json"], {}),
        }


class ReviewJobWorkerPool:
    def __init__(
        self,
        store: PersistentJobStore | None = None,
        *,
        concurrency: int | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        self.store = store or PersistentJobStore()
        self.concurrency = max(1, int(concurrency or os.getenv("CREDIT_REVIEW_WORKER_CONCURRENCY", "4")))
        self.poll_interval = poll_interval
        self.worker_id = f"worker_{uuid4().hex[:8]}"
        self._executor = ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="credit-review-worker")
        self._futures: dict[Future, str] = {}
        self._lock = threading.RLock()
        self._started = False
        self._stop = threading.Event()
        self._dispatcher: threading.Thread | None = None
        self.last_heartbeat_at: str | None = None
        self.rate_limit_rpm = int(os.getenv("CREDIT_REVIEW_PROVIDER_RPM", "0") or "0")
        self._recent_job_starts: list[float] = []

    def ensure_started(self) -> None:
        with self._lock:
            if self._started:
                return
            self.store.recover_interrupted_jobs()
            self._dispatcher = threading.Thread(target=self._dispatch_loop, daemon=True)
            self._dispatcher.start()
            self._started = True

    def enqueue_case(self, case: dict, *, max_attempts: int = 1, source: str = "single_case") -> dict:
        self.ensure_started()
        job = self.store.create_job(case=case, source=source, max_attempts=max_attempts)
        return self.store.get_job(job["job_id"])

    def enqueue_batch(
        self,
        cases: list[dict],
        *,
        source: str = "batch_api",
        requested_concurrency: int | None = None,
        max_attempts: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> dict:
        self.ensure_started()
        return self.store.create_batch(
            cases=cases,
            source=source,
            requested_concurrency=requested_concurrency,
            max_attempts=max_attempts,
            metadata=metadata,
        )

    def snapshot(self) -> dict:
        return {
            **self.store.queue_status(),
            "worker": {
                "worker_id": self.worker_id,
                "concurrency": self.concurrency,
                "active_futures": len(self._futures),
                "started": self._started,
                "poll_interval": self.poll_interval,
                "last_heartbeat_at": self.last_heartbeat_at,
                "provider_rpm_limit": self.rate_limit_rpm or None,
                "llm_profile": os.getenv("CREDIT_REVIEW_LLM_PROFILE", "cheap_first"),
            },
        }

    def _dispatch_loop(self) -> None:
        while not self._stop.is_set():
            self.last_heartbeat_at = utc_now_iso()
            with self._lock:
                finished = [future for future in self._futures if future.done()]
                for future in finished:
                    self._futures.pop(future, None)
                capacity = self.concurrency - len(self._futures)
                for _ in range(max(0, capacity)):
                    if not self._allow_job_start():
                        break
                    job = self.store.claim_next_job(self.worker_id)
                    if not job:
                        break
                    self._record_job_start()
                    future = self._executor.submit(self._run_job, job)
                    self._futures[future] = job["job_id"]
            time.sleep(self.poll_interval)

    def _allow_job_start(self) -> bool:
        if self.rate_limit_rpm <= 0:
            return True
        now = time.time()
        self._recent_job_starts = [item for item in self._recent_job_starts if now - item < 60]
        return len(self._recent_job_starts) < self.rate_limit_rpm

    def _record_job_start(self) -> None:
        if self.rate_limit_rpm > 0:
            self._recent_job_starts.append(time.time())

    def _run_job(self, job: dict) -> None:
        case = job["case"]
        job_id = job["job_id"]

        def on_progress(event: dict) -> None:
            self.store.append_event(job_id, event)

        try:
            result = build_runner().run(
                case_id=case["case_id"],
                documents=case["documents"],
                progress_callback=on_progress,
            )
            summary = save_run_record(result.state)
            plain_state = to_plain(result.state)
            self.store.append_event(
                job_id,
                {
                    "event_type": "history_saved",
                    "run_id": result.state.run_id,
                    "case_id": result.state.case_id,
                    "message": "审核结果已写入历史记录。",
                },
            )
            self.store.complete_job(
                job_id,
                run_id=result.state.run_id,
                result=plain_state,
                result_path=summary.get("state_path"),
                cost=_estimate_cost(plain_state),
            )
        except Exception as exc:  # pragma: no cover - observable through API
            self.store.fail_job(job_id, str(exc))


def _estimate_cost(state: dict) -> dict[str, Any]:
    artifacts = state.get("artifacts", [])
    llm_artifacts = [item for item in artifacts if item.get("name") in {"llm_risk_analysis", "llm_report_generation", "evidence_citation_critic"}]
    prompt_chars = 0
    used_count = 0
    models = set()
    for artifact in llm_artifacts:
        data = artifact.get("data") or {}
        if artifact.get("name") == "evidence_citation_critic":
            data = data.get("metadata") or {}
        if data.get("used"):
            used_count += 1
        prompt_chars += int(data.get("prompt_context_chars") or 0)
        if data.get("model"):
            models.add(str(data["model"]))
    return {
        "llm_calls_used": used_count,
        "prompt_context_chars": prompt_chars,
        "models": sorted(models),
        "profile": os.getenv("CREDIT_REVIEW_LLM_PROFILE", "cheap_first"),
        "note": "估算字段用于批量处理成本观测；真实生产应接模型网关账单。"
    }


def _parse_epoch(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


_GLOBAL_MANAGER: ReviewJobWorkerPool | None = None


def get_job_manager() -> ReviewJobWorkerPool:
    global _GLOBAL_MANAGER
    if _GLOBAL_MANAGER is None:
        _GLOBAL_MANAGER = ReviewJobWorkerPool()
    return _GLOBAL_MANAGER
