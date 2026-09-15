from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4

try:
    from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
    from fastapi.staticfiles import StaticFiles
except ImportError:  # pragma: no cover
    FastAPI = None  # type: ignore
from pydantic import BaseModel, ConfigDict

from .audit import append_audit_event, list_audit_events
from .batch_jobs import get_job_manager
from .case_ingest import IMPORTED_CASE_DIR, build_supplemented_case, import_case_files, import_case_payload, save_imported_case
from .domain import build_runner
from .fact_tools import CreditFactTools
from .feedback import append_feedback, apply_feedback_overlay, list_feedback
from .llm_client import load_llm_config
from .opentopia_events import OpenTopiaEventError, OpenTopiaEventPublisher
from .policies import list_policies, retrieval_backend_status, retrieve_policies
from .poc_eval import record_observation, summarize_poc_eval
from .privacy import deidentify_case
from .rag_eval import load_risk_signal_rag_report
from .run_history import get_run_record, list_run_records, load_run_report, load_run_state, save_run_record
from .sample_data import get_sample_case
from .serialization import to_plain

CASE_DIR = Path("data/synthetic_cases")
CASE_DIRS = [CASE_DIR, IMPORTED_CASE_DIR]
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
MAX_TRACKED_RUNS = 50
MAX_TRACKED_JOBS = 50
RUN_FACT_INDEX: dict[str, dict[str, str]] = {}
RUN_JOBS: dict[str, dict] = {}
RUN_JOBS_LOCK = Lock()
JOB_MANAGER = get_job_manager()


class SqlQueryRequest(BaseModel):
    sql: str
    params: list[str | int | float | None] = []


class ReviewFeedbackRequest(BaseModel):
    action: str
    note: str = ""
    operator: str = "demo_reviewer"
    role: str = "credit_reviewer"


class BatchRunRequest(BaseModel):
    case_ids: list[str] | None = None
    source: str = "manual_batch"
    max_attempts: int = 1
    requested_concurrency: int | None = None
    metadata: dict = {}
    operator: str = "demo_reviewer"
    role: str = "credit_reviewer"


class CaseImportRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    case: dict | None = None
    payload: dict | None = None
    source_system: str = "upstream_los"
    operator: str = "demo_reviewer"
    role: str = "credit_reviewer"


class SupplementImportRequest(BaseModel):
    documents: list[dict] = []
    note: str = ""
    source_system: str = "supplement_channel"
    operator: str = "demo_reviewer"
    role: str = "credit_reviewer"
    auto_run: bool = False


class PocEvalObservationRequest(BaseModel):
    case_id: str
    mode: str
    reviewer: str = "demo_reviewer"
    elapsed_seconds: float = 0
    report_generation_seconds: float = 0
    detected_categories: list[str] = []
    evidence_correct_count: int = 0
    evidence_total_count: int = 0
    report_edit_ratio: float = 0
    accepted_risk_count: int = 0
    total_risk_count: int = 0
    note: str = ""
    source: str = "manual_poc"

if FastAPI is None:  # pragma: no cover
    app = None
else:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        JOB_MANAGER.ensure_started()
        yield

    app = FastAPI(title="Credit Review Copilot", lifespan=lifespan)
    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _load_workbench_html()

    @app.get("/poc-tester", response_class=HTMLResponse)
    def poc_tester() -> str:
        return _load_poc_tester_html()

    @app.get("/opentopia-flow")
    def opentopia_flow_test():
        return FileResponse(WEB_DIR / "opentopia_flow_test.html")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "queue": JOB_MANAGER.snapshot()}

    @app.get("/cases")
    def list_cases() -> list[dict]:
        cases = []
        seen: set[str] = set()
        for path in _case_paths():
            data = _load_case(path.stem)
            if data.get("case_id") in seen:
                continue
            seen.add(data.get("case_id"))
            expected = data.get("ground_truth", {}).get("expected_categories", [])
            cases.append({
                **_case_queue_summary(data),
                "file": path.name,
                "expected_categories": expected,
            })
        return cases

    @app.get("/cases/{case_id}")
    def get_case(case_id: str) -> dict:
        return _load_case(case_id)

    @app.get("/api/opentopia-flow/status")
    def opentopia_flow_status() -> dict:
        return OpenTopiaEventPublisher().status()

    @app.post("/api/opentopia-flow/preview")
    def preview_opentopia_flow_event(payload: dict) -> dict:
        case_id, idempotency_key = _opentopia_dispatch_input(payload)
        try:
            return OpenTopiaEventPublisher().preview(
                _load_case(case_id), idempotency_key=idempotency_key
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/opentopia-flow/dispatch")
    def dispatch_opentopia_flow_event(payload: dict) -> dict:
        case_id, idempotency_key = _opentopia_dispatch_input(payload)
        try:
            return OpenTopiaEventPublisher().dispatch(
                _load_case(case_id), idempotency_key=idempotency_key
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OpenTopiaEventError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/opentopia-flow/runs/{run_id}")
    def get_opentopia_flow_run(run_id: str) -> dict:
        raise HTTPException(
            status_code=410,
            detail="运行结果由 OpenTopia 保存，请在 OpenTopia 的运行记录中查看。",
        )

    @app.get("/api/opentopia-flow/cases/{flow_case_id}")
    def get_opentopia_flow_case(flow_case_id: str) -> dict:
        raise HTTPException(
            status_code=410,
            detail="Flow Case 由 OpenTopia 保存，请在 OpenTopia 的运行记录中查看。",
        )

    @app.post("/cases/import")
    def import_case(request: CaseImportRequest) -> dict:
        reserved = {"case", "payload", "source_system", "operator", "role"}
        extra_payload = {key: value for key, value in (request.model_extra or {}).items() if key not in reserved}
        payload = request.case or request.payload or extra_payload
        if not payload:
            raise HTTPException(status_code=400, detail="case or payload is required")
        result = import_case_payload(
            payload,
            source_system=request.source_system,
            operator=request.operator,
        )
        append_audit_event(
            event_type="case_imported",
            operator=request.operator,
            role=request.role,
            case_id=result["case_id"],
            summary="从进件系统导入案件材料包。",
            metadata={"source_system": request.source_system, "document_count": result["document_count"]},
        )
        return result

    @app.post("/cases/import/file")
    async def import_case_file(
        files: list[UploadFile] = File(...),
        source_system: str = Form("upstream_los"),
        operator: str = Form("demo_reviewer"),
        role: str = Form("credit_reviewer"),
    ) -> dict:
        raw_files = []
        for upload in files:
            raw_files.append((upload.filename or "material.bin", await upload.read()))
        result = import_case_files(raw_files, source_system=source_system, operator=operator)
        append_audit_event(
            event_type="case_imported",
            operator=operator,
            role=role,
            case_id=result["case_id"],
            summary="从材料文件导入案件。",
            metadata={
                "source_system": source_system,
                "file_count": len(raw_files),
                "document_count": result["document_count"],
                "warnings": result.get("warnings", []),
            },
        )
        return result

    @app.post("/cases/{case_id}/supplements")
    def import_supplement(case_id: str, request: SupplementImportRequest) -> dict:
        base_case = _load_case(case_id)
        supplement_payload = {"documents": request.documents, "note": request.note}
        supplemented = build_supplemented_case(
            base_case,
            supplement_payload,
            source_system=request.source_system,
            operator=request.operator,
        )
        result = save_imported_case(supplemented)
        append_audit_event(
            event_type="supplement_imported",
            operator=request.operator,
            role=request.role,
            case_id=result["case_id"],
            target_type="source_case",
            target_id=case_id,
            summary="补件材料已回收并生成新的复核案件。",
            metadata={"source_case_id": case_id, "document_count": result["document_count"]},
        )
        return result

    @app.post("/cases/{case_id}/supplements/jobs")
    def import_supplement_and_run(case_id: str, request: SupplementImportRequest) -> dict:
        result = import_supplement(case_id, request)
        job = JOB_MANAGER.enqueue_case(result["case"], max_attempts=1, source="supplement_rerun")
        append_audit_event(
            event_type="supplement_rerun_started",
            operator=request.operator,
            role=request.role,
            case_id=result["case_id"],
            target_type="source_case",
            target_id=case_id,
            batch_id=job.get("batch_id"),
            summary="补件回收后已触发重新审核。",
            metadata={"job_id": job.get("job_id")},
        )
        return {"import_result": result, "job": job}

    @app.get("/policies")
    def policies() -> list[dict]:
        return list_policies()

    @app.get("/rag/status")
    def rag_status() -> dict:
        return retrieval_backend_status()

    @app.get("/llm/status")
    def llm_status() -> dict:
        status = load_llm_config().public_status()
        status["agent_routes"] = {
            "risk_analysis_agent": load_llm_config(agent_name="risk_analysis_agent").public_status(),
            "evidence_citation_critic_agent": load_llm_config(agent_name="evidence_citation_critic_agent").public_status(),
            "report_agent": load_llm_config(agent_name="report_agent").public_status(),
        }
        return status

    @app.get("/rag/search")
    def rag_search(q: str, tags: str = "", limit: int = 8) -> dict:
        tag_list = [tag.strip() for tag in tags.split(",") if tag.strip()]
        return {
            "query": q,
            "tags": tag_list,
            "backend": retrieval_backend_status(),
            "results": retrieve_policies(tag_list, query=q, limit=limit),
        }

    @app.get("/rag/eval")
    def rag_eval() -> dict:
        return load_risk_signal_rag_report()

    @app.get("/eval/summary")
    def eval_summary() -> dict:
        return _evaluation_summary()

    @app.get("/eval/cases")
    def eval_cases() -> list[dict]:
        return _evaluation_cases()

    @app.get("/poc-eval/summary")
    def poc_eval_summary(include_sample: bool = True) -> dict:
        return summarize_poc_eval(include_sample=include_sample)

    @app.post("/poc-eval/observations")
    def poc_eval_observation(request: PocEvalObservationRequest) -> dict:
        try:
            record = record_observation(request.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        append_audit_event(
            event_type="poc_eval_observation_recorded",
            operator=request.reviewer,
            role="poc_evaluator",
            case_id=request.case_id,
            summary="记录 POC 人审对比评测观测。",
            metadata={
                "mode": request.mode,
                "elapsed_seconds": request.elapsed_seconds,
                "report_generation_seconds": request.report_generation_seconds,
                "detected_categories": request.detected_categories,
                "accepted_risk_count": request.accepted_risk_count,
                "total_risk_count": request.total_risk_count,
            },
        )
        return {"record": record, "summary": summarize_poc_eval(include_sample=True)}

    @app.get("/history")
    def history(limit: int = 50) -> list[dict]:
        return list_run_records(limit=limit)

    @app.get("/cases/{case_id}/history")
    def case_history(case_id: str, limit: int = 12) -> list[dict]:
        return [
            record for record in list_run_records(limit=500)
            if record.get("case_id") == case_id
        ][:limit]

    @app.get("/history/{run_id}")
    def history_detail(run_id: str) -> dict:
        try:
            state = load_run_state(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        state = apply_feedback_overlay(state)
        _remember_plain_run(state)
        return state

    @app.get("/history/{run_id}/report", response_class=PlainTextResponse)
    def history_report(run_id: str) -> str:
        try:
            return load_run_report(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/history/{run_id}/json")
    def history_json_export(run_id: str) -> JSONResponse:
        try:
            state = apply_feedback_overlay(load_run_state(run_id))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        headers = {"Content-Disposition": f'attachment; filename="{run_id}.json"'}
        return JSONResponse(state, headers=headers)

    @app.get("/runs/{run_id}/feedback")
    def run_feedback(run_id: str) -> dict:
        try:
            state = load_run_state(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "run_id": run_id,
            "case_id": state["case_id"],
            "feedback": list_feedback(run_id=run_id),
        }

    @app.post("/runs/{run_id}/risks/{risk_id}/review")
    def review_risk(run_id: str, risk_id: str, request: ReviewFeedbackRequest) -> dict:
        return _append_review_feedback(
            run_id=run_id,
            target_type="risk",
            target_id=risk_id,
            request=request,
        )

    @app.post("/runs/{run_id}/review-tasks/{task_id}")
    def update_review_task(run_id: str, task_id: str, request: ReviewFeedbackRequest) -> dict:
        return _append_review_feedback(
            run_id=run_id,
            target_type="review_task",
            target_id=task_id,
            request=request,
        )

    @app.post("/runs/sample")
    def run_sample() -> dict:
        case = get_sample_case()
        result = build_runner().run(case_id=case["case_id"], documents=case["documents"])
        _remember_run(result.state)
        return to_plain(result.state)

    @app.post("/runs/{case_id}")
    def run_case(case_id: str) -> dict:
        case = _load_case(case_id)
        result = build_runner().run(case_id=case["case_id"], documents=case["documents"])
        _remember_run(result.state)
        return to_plain(result.state)

    @app.post("/runs/{case_id}/jobs")
    def start_run_job(case_id: str) -> dict:
        case = _load_case(case_id)
        job = JOB_MANAGER.enqueue_case(case, max_attempts=1, source="single_case_api")
        append_audit_event(
            event_type="review_job_started",
            case_id=case["case_id"],
            batch_id=job.get("batch_id"),
            summary="人工触发单案审核。",
            metadata={"job_id": job.get("job_id")},
        )
        return job

    @app.get("/jobs/{job_id}")
    def get_run_job(job_id: str) -> dict:
        try:
            job = JOB_MANAGER.store.get_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}") from exc
        if job.get("result"):
            _remember_plain_run(job["result"])
        return job

    @app.post("/jobs/{job_id}/retry")
    def retry_run_job(job_id: str) -> dict:
        try:
            job = JOB_MANAGER.store.retry_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}") from exc
        JOB_MANAGER.ensure_started()
        append_audit_event(
            event_type="review_job_retried",
            case_id=job.get("case_id"),
            batch_id=job.get("batch_id"),
            summary="人工重试审核任务。",
            metadata={"job_id": job_id},
        )
        return job

    @app.post("/jobs/{job_id}/cancel")
    def cancel_run_job(job_id: str, request: Request) -> dict:
        operator = _operator_from_request(request)
        role = _role_from_request(request)
        try:
            job = JOB_MANAGER.store.cancel_job(job_id, operator=operator)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}") from exc
        append_audit_event(
            event_type="review_job_cancel_requested",
            operator=operator,
            role=role,
            case_id=job.get("case_id"),
            batch_id=job.get("batch_id"),
            summary="人工请求取消审核任务。",
            metadata={"job_id": job_id, "status": job.get("status")},
        )
        return job

    @app.get("/queue/status")
    def queue_status() -> dict:
        JOB_MANAGER.ensure_started()
        return JOB_MANAGER.snapshot()

    @app.post("/batches")
    def start_batch(request: BatchRunRequest) -> dict:
        cases = _load_batch_cases(request.case_ids)
        if not cases:
            raise HTTPException(status_code=400, detail="batch has no cases")
        if len(cases) > 500:
            raise HTTPException(status_code=400, detail="batch limit is 500 cases per request")
        batch = JOB_MANAGER.enqueue_batch(
            cases,
            source=request.source,
            requested_concurrency=request.requested_concurrency,
            max_attempts=request.max_attempts,
            metadata={
                **request.metadata,
                "case_count": len(cases),
                "requested_case_ids": request.case_ids or "all_cases",
            },
        )
        append_audit_event(
            event_type="batch_started",
            operator=request.operator,
            role=request.role,
            batch_id=batch.get("batch_id"),
            summary="人工发起批量审核。",
            metadata={"source": request.source, "case_count": len(cases), "requested_concurrency": request.requested_concurrency},
        )
        return batch

    @app.post("/batches/{batch_id}/cancel")
    def cancel_batch(batch_id: str, request: Request) -> dict:
        operator = _operator_from_request(request)
        role = _role_from_request(request)
        try:
            batch = JOB_MANAGER.store.cancel_batch(batch_id, operator=operator)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}") from exc
        append_audit_event(
            event_type="batch_cancel_requested",
            operator=operator,
            role=role,
            batch_id=batch_id,
            summary="人工请求取消批次。",
            metadata={"status": batch.get("status"), "cancelled_count": batch.get("cancelled_count")},
        )
        return batch

    @app.post("/batches/{batch_id}/retry-failed")
    def retry_failed_batch(batch_id: str, request: Request) -> dict:
        operator = _operator_from_request(request)
        role = _role_from_request(request)
        try:
            batch = JOB_MANAGER.store.retry_failed_batch(batch_id, operator=operator)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}") from exc
        JOB_MANAGER.ensure_started()
        append_audit_event(
            event_type="batch_failed_jobs_retried",
            operator=operator,
            role=role,
            batch_id=batch_id,
            summary="人工重试批次失败任务。",
            metadata={"failed_count_before_retry": batch.get("failed_count")},
        )
        return batch

    @app.get("/batches")
    def list_batches(limit: int = 50) -> list[dict]:
        return JOB_MANAGER.store.list_batches(limit=limit)

    @app.get("/batches/{batch_id}")
    def get_batch(batch_id: str) -> dict:
        try:
            return JOB_MANAGER.store.get_batch(batch_id, include_jobs=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}") from exc

    @app.get("/batches/{batch_id}/jobs")
    def list_batch_jobs(batch_id: str, limit: int = 1000) -> list[dict]:
        try:
            JOB_MANAGER.store.get_batch(batch_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}") from exc
        return JOB_MANAGER.store.list_jobs(batch_id=batch_id, limit=limit)

    @app.get("/runs/{run_id}/facts")
    def get_run_facts(run_id: str) -> dict:
        tools, meta = _tools_for_run(run_id)
        return {
            "run_id": run_id,
            "case_id": meta["case_id"],
            "fact_store": meta["db_path"],
            "tools": tools.tool_manifest(),
            "facts": tools.case_facts(),
        }

    @app.get("/runs/{run_id}/evidence/{evidence_id}")
    def get_run_evidence(run_id: str, evidence_id: str) -> dict:
        tools, _ = _tools_for_run(run_id)
        evidence = tools.evidence(evidence_id)
        if not evidence:
            raise HTTPException(status_code=404, detail=f"evidence not found: {evidence_id}")
        return evidence

    @app.post("/runs/{run_id}/sql")
    def run_readonly_sql(run_id: str, request: SqlQueryRequest) -> dict:
        tools, meta = _tools_for_run(run_id)
        try:
            rows = tools.readonly_sql(request.sql, tuple(request.params))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "run_id": run_id,
            "case_id": meta["case_id"],
            "rows": rows,
        }

    @app.get("/audit")
    def audit(case_id: str | None = None, run_id: str | None = None, batch_id: str | None = None, limit: int = 100) -> list[dict]:
        return list_audit_events(case_id=case_id, run_id=run_id, batch_id=batch_id, limit=limit)

    @app.get("/auth/session")
    def auth_session(request: Request) -> dict:
        return {
            "operator": _operator_from_request(request),
            "role": _role_from_request(request),
            "mode": "demo_header_rbac",
            "permissions": ["case:read", "case:import", "review:run", "feedback:write", "batch:operate", "audit:read"],
            "note": "Demo 使用请求头模拟 RBAC；生产环境应接入企业 IAM/SSO。",
        }

    @app.get("/ops/metrics")
    def ops_metrics() -> dict:
        return _ops_metrics()


def _opentopia_dispatch_input(payload: dict) -> tuple[str, str]:
    case_id = str(payload.get("caseId") or "").strip()
    idempotency_key = str(payload.get("idempotencyKey") or "").strip()
    missing = [
        name
        for name, value in (
            ("caseId", case_id),
            ("idempotencyKey", idempotency_key),
        )
        if not value
    ]
    if missing:
        raise HTTPException(status_code=400, detail=f"missing fields: {', '.join(missing)}")
    return case_id, idempotency_key


def _load_case(case_id: str) -> dict:
    candidates = []
    for case_dir in CASE_DIRS:
        candidates.append(case_dir / f"{case_id}.json")
        candidates.extend(case_dir.glob(f"*{case_id}*.json"))
    seen_paths: set[Path] = set()
    for path in candidates:
        if path in seen_paths:
            continue
        seen_paths.add(path)
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                return deidentify_case(json.load(f))
    for path in _case_paths():
        if path in seen_paths:
            continue
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("case_id") == case_id:
            return deidentify_case(data)
    raise HTTPException(status_code=404, detail=f"case not found: {case_id}")


def _load_batch_cases(case_ids: list[str] | None) -> list[dict]:
    if case_ids:
        seen: set[str] = set()
        cases = []
        for case_id in case_ids:
            if case_id in seen:
                continue
            seen.add(case_id)
            cases.append(_load_case(case_id))
        return cases
    cases = []
    for path in _case_paths():
        cases.append(_load_case(path.stem))
    return cases


def _case_paths() -> list[Path]:
    paths: list[Path] = []
    for case_dir in CASE_DIRS:
        if case_dir.exists():
            paths.extend(sorted(case_dir.glob("*.json")))
    return paths


def _case_queue_summary(case: dict) -> dict:
    app = _first_doc(case, "loan_application").get("fields", {})
    credit = _first_doc(case, "credit_summary").get("fields", {})
    external_checks = []
    for document in case.get("documents", []):
        if document.get("document_type") in {"external_verification", "verification_results"}:
            external_checks.extend(document.get("checks") or document.get("systems") or document.get("results") or [])
    latest = next(
        (record for record in list_run_records(limit=500) if record.get("case_id") == case.get("case_id")),
        None,
    )
    status = "pending_initial_review"
    status_label = "待初审"
    if latest:
        if latest.get("pending_review_task_count", 0) > 0 or latest.get("risk_count", 0) > 0:
            status = "manual_review"
            status_label = "待人工复核"
        else:
            status = "completed"
            status_label = "已完成"
    if latest and latest.get("supplement_task_count", 0) > 0:
        status = "supplement_required"
        status_label = "需补件"
    return {
        "case_id": case["case_id"],
        "applicant_name": app.get("applicant_name") or app.get("company_name") or "-",
        "loan_amount": app.get("loan_amount"),
        "loan_purpose": app.get("loan_purpose"),
        "product_type": app.get("product_type") or _infer_product_type(app),
        "channel": app.get("channel") or "线上进件",
        "queue_status": status,
        "queue_status_label": status_label,
        "latest_run_id": latest.get("run_id") if latest else None,
        "latest_finished_at": latest.get("finished_at") if latest else None,
        "latest_risk_count": latest.get("risk_count", 0) if latest else 0,
        "latest_risk_categories": latest.get("risk_categories", []) if latest else [],
        "latest_review_task_count": latest.get("review_task_count", 0) if latest else 0,
        "latest_pending_review_task_count": latest.get("pending_review_task_count", 0) if latest else 0,
        "latest_supplement_task_count": latest.get("supplement_task_count", 0) if latest else 0,
        "latest_external_verification": latest.get("external_verification", {}) if latest else {},
        "latest_llm_risk_analysis_used": latest.get("llm_risk_analysis_used", False) if latest else False,
        "latest_llm_report_used": latest.get("llm_report_used", False) if latest else False,
        "latest_rag_backend": latest.get("rag_backend") if latest else None,
        "external_check_count": len(external_checks),
        "credit_inquiry_count_3m": credit.get("inquiry_count_3m"),
        "source_system": case.get("metadata", {}).get("source_system") or "synthetic_case_pack",
        "imported_at": case.get("metadata", {}).get("imported_at"),
        "source_case_id": case.get("metadata", {}).get("source_case_id"),
        "missing_required_documents": case.get("metadata", {}).get("missing_required_documents", []),
        "supplement_count": case.get("metadata", {}).get("supplement_count", 0),
    }


def _first_doc(case: dict, document_type: str) -> dict:
    return next((doc for doc in case.get("documents", []) if doc.get("document_type") == document_type), {})


def _infer_product_type(app: dict) -> str:
    purpose = str(app.get("loan_purpose") or "")
    if any(term in purpose for term in ["经营", "进货", "周转"]):
        return "小微经营贷"
    if any(term in purpose for term in ["装修", "教育", "消费"]):
        return "个人消费贷"
    return "个人信贷"


def _append_review_feedback(
    *,
    run_id: str,
    target_type: str,
    target_id: str,
    request: ReviewFeedbackRequest,
) -> dict:
    try:
        state = load_run_state(run_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    record = append_feedback(
        run_id=run_id,
        case_id=state["case_id"],
        target_type=target_type,
        target_id=target_id,
        action=request.action,
        note=request.note,
        operator=request.operator,
    )
    append_audit_event(
        event_type="human_review_feedback",
        operator=request.operator,
        role=request.role,
        case_id=state["case_id"],
        run_id=run_id,
        target_type=target_type,
        target_id=target_id,
        summary=f"人工复核动作：{request.action}",
        metadata={"note": request.note},
    )
    return {
        "saved": record,
        "state": apply_feedback_overlay(state),
    }


def _evaluation_cases() -> list[dict]:
    rows = []
    records = list_run_records(limit=500)
    for case_path in _case_paths():
        with case_path.open("r", encoding="utf-8") as f:
            case = json.load(f)
        expected = set(case.get("ground_truth", {}).get("expected_categories", []))
        latest = next((record for record in records if record.get("case_id") == case.get("case_id")), None)
        predicted = set(latest.get("risk_categories", [])) if latest else set()
        true_positive = expected & predicted
        rows.append(
            {
                "case_id": case.get("case_id"),
                "expected": sorted(expected),
                "predicted": sorted(predicted),
                "has_run": latest is not None,
                "latest_run_id": latest.get("run_id") if latest else None,
                "precision": len(true_positive) / len(predicted) if predicted else (1.0 if not expected else 0.0),
                "recall": len(true_positive) / len(expected) if expected else 1.0,
                "false_negative": sorted(expected - predicted),
                "false_positive": sorted(predicted - expected),
            }
        )
    return rows


def _evaluation_summary() -> dict:
    cases = _evaluation_cases()
    evaluated = [row for row in cases if row["has_run"]]
    records = list_run_records(limit=500)
    fallback_records = [
        record for record in records
        if record.get("llm_risk_analysis_fallback") or record.get("evidence_critic_fallback") or record.get("llm_report_fallback")
    ]
    rag_report = load_risk_signal_rag_report()
    if evaluated:
        precision = sum(row["precision"] for row in evaluated) / len(evaluated)
        recall = sum(row["recall"] for row in evaluated) / len(evaluated)
    else:
        precision = recall = 0.0
    evidence_coverages = []
    guardrail_failure_count = 0
    for record in records[:100]:
        try:
            state = load_run_state(record["run_id"])
        except FileNotFoundError:
            continue
        risks = state.get("risk_candidates", [])
        if risks:
            evidence_coverages.append(
                len([risk for risk in risks if risk.get("evidence_ids")]) / len(risks)
            )
        guardrail_failure_count += len([item for item in state.get("guardrail_results", []) if not item.get("passed")])
    return {
        "case_count": len(cases),
        "evaluated_case_count": len(evaluated),
        "risk_precision_avg": round(precision, 4),
        "risk_recall_avg": round(recall, 4),
        "evidence_citation_coverage_avg": round(sum(evidence_coverages) / len(evidence_coverages), 4) if evidence_coverages else 0,
        "guardrail_failure_count": guardrail_failure_count,
        "llm_fallback_rate": round(len(fallback_records) / len(records), 4) if records else 0,
        "run_count": len(records),
        "rag": rag_report,
        "note": "该面板基于合成案例标签与历史运行结果，适合 Demo 展示；生产环境应接入人工质检标签。",
    }


def _ops_metrics() -> dict:
    records = list_run_records(limit=500)
    risk_counts = [int(record.get("risk_count") or 0) for record in records]
    audits = list_audit_events(limit=500)
    return {
        "queue": JOB_MANAGER.snapshot(),
        "runs": {
            "total": len(records),
            "avg_risk_count": round(sum(risk_counts) / len(risk_counts), 2) if risk_counts else 0,
            "llm_runs": len([record for record in records if record.get("llm_risk_analysis_used") or record.get("llm_report_used")]),
            "fallback_runs": len([record for record in records if record.get("llm_risk_analysis_fallback") or record.get("llm_report_fallback")]),
        },
        "audit": {
            "recent_event_count": len(audits),
            "latest_event_at": audits[0]["created_at"] if audits else None,
        },
        "case_store": {
            "synthetic_cases": len(list(CASE_DIR.glob("*.json"))) if CASE_DIR.exists() else 0,
            "imported_cases": len(list(IMPORTED_CASE_DIR.glob("*.json"))) if IMPORTED_CASE_DIR.exists() else 0,
        },
    }


def _operator_from_request(request: Request) -> str:
    return request.headers.get("X-Operator") or "demo_reviewer"


def _role_from_request(request: Request) -> str:
    return request.headers.get("X-Role") or "credit_reviewer"


def _remember_run(state) -> None:
    save_run_record(state)
    fact_store = next((artifact for artifact in state.artifacts if artifact.name == "fact_store"), None)
    if not fact_store or not fact_store.path:
        return
    RUN_FACT_INDEX[state.run_id] = {
        "case_id": state.case_id,
        "db_path": fact_store.path,
    }
    while len(RUN_FACT_INDEX) > MAX_TRACKED_RUNS:
        oldest = next(iter(RUN_FACT_INDEX))
        RUN_FACT_INDEX.pop(oldest, None)


def _remember_plain_run(state: dict) -> None:
    fact_store_path = None
    for artifact in state.get("artifacts", []):
        if artifact.get("name") == "fact_store":
            fact_store_path = artifact.get("path")
            break
    if not fact_store_path:
        return
    RUN_FACT_INDEX[state["run_id"]] = {
        "case_id": state["case_id"],
        "db_path": fact_store_path,
    }


def _tools_for_run(run_id: str) -> tuple[CreditFactTools, dict[str, str]]:
    meta = RUN_FACT_INDEX.get(run_id)
    if not meta:
        record = get_run_record(run_id)
        if record and record.get("fact_store_path"):
            meta = {
                "case_id": record["case_id"],
                "db_path": record["fact_store_path"],
            }
            RUN_FACT_INDEX[run_id] = meta
    if not meta:
        raise HTTPException(status_code=404, detail=f"run not found or expired: {run_id}")
    db_path = Path(meta["db_path"])
    if not db_path.exists():
        raise HTTPException(status_code=404, detail=f"fact store not found for run: {run_id}")
    return CreditFactTools(db_path, meta["case_id"]), meta


def _create_run_job(case_id: str) -> str:
    job_id = f"job_{uuid4().hex[:12]}"
    now = _utc_now_iso()
    job = {
        "job_id": job_id,
        "case_id": case_id,
        "run_id": None,
        "status": "queued",
        "active_node": None,
        "created_at": now,
        "updated_at": now,
        "finished_at": None,
        "error": None,
        "events": [
            {
                "event_id": f"jobevt_{uuid4().hex[:12]}",
                "event_type": "queued",
                "case_id": case_id,
                "message": "任务已进入审核队列",
                "created_at": now,
            }
        ],
        "result": None,
    }
    with RUN_JOBS_LOCK:
        RUN_JOBS[job_id] = job
        while len(RUN_JOBS) > MAX_TRACKED_JOBS:
            oldest = next(iter(RUN_JOBS))
            RUN_JOBS.pop(oldest, None)
    return job_id


def _run_case_job(job_id: str, case: dict) -> None:
    _update_job(job_id, status="running", active_node="startup")

    def on_progress(event: dict) -> None:
        _append_job_event(job_id, event)

    try:
        result = build_runner().run(
            case_id=case["case_id"],
            documents=case["documents"],
            progress_callback=on_progress,
        )
        _remember_run(result.state)
        plain_state = to_plain(result.state)
        _append_job_event(
            job_id,
            {
                "event_type": "history_saved",
                "run_id": result.state.run_id,
                "case_id": result.state.case_id,
                "message": "审核结果已写入历史记录",
            },
        )
        _update_job(
            job_id,
            status="completed",
            active_node=None,
            run_id=result.state.run_id,
            result=plain_state,
            finished_at=result.state.finished_at,
        )
    except Exception as exc:  # pragma: no cover - exercised through API behavior
        _append_job_event(job_id, {"event_type": "job_failed", "message": str(exc), "case_id": case.get("case_id")})
        _update_job(job_id, status="failed", active_node=None, error=str(exc), finished_at=_utc_now_iso())


def _append_job_event(job_id: str, event: dict) -> None:
    payload = {
        "event_id": f"jobevt_{uuid4().hex[:12]}",
        "created_at": _utc_now_iso(),
        **event,
    }
    with RUN_JOBS_LOCK:
        job = RUN_JOBS.get(job_id)
        if not job:
            return
        job["events"].append(payload)
        job["updated_at"] = payload["created_at"]
        event_type = payload.get("event_type")
        if payload.get("run_id"):
            job["run_id"] = payload["run_id"]
        if event_type == "node_started":
            job["active_node"] = payload.get("node_name")
        elif event_type in {"node_completed", "run_completed", "run_failed"}:
            job["active_node"] = None if event_type != "node_completed" else job.get("active_node")


def _update_job(job_id: str, **updates) -> None:
    with RUN_JOBS_LOCK:
        job = RUN_JOBS.get(job_id)
        if not job:
            return
        job.update(updates)
        job["updated_at"] = _utc_now_iso()


def _job_snapshot(job_id: str) -> dict:
    with RUN_JOBS_LOCK:
        job = RUN_JOBS[job_id]
        return {
            **job,
            "events": [dict(event) for event in job["events"]],
            "result": job.get("result"),
        }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_workbench_html() -> str:
    workbench_path = Path(__file__).with_name("workbench.html")
    if workbench_path.exists():
        return workbench_path.read_text(encoding="utf-8")
    return WORKBENCH_HTML


def _load_poc_tester_html() -> str:
    poc_path = Path(__file__).with_name("poc_tester.html")
    if poc_path.exists():
        return poc_path.read_text(encoding="utf-8")
    return "<html><body><h1>poc_tester.html not found</h1></body></html>"


WORKBENCH_HTML = r"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>信贷材料智能审核 Copilot</title>
  <style>
    :root { color-scheme: light; font-family: Inter, "Microsoft YaHei", Arial, sans-serif; }
    body { margin: 0; background: #f6f7f9; color: #17202a; }
    header { height: 56px; display: flex; align-items: center; justify-content: space-between; padding: 0 20px; background: #0f172a; color: white; }
    header h1 { font-size: 17px; margin: 0; font-weight: 650; }
    header .meta { font-size: 12px; color: #cbd5e1; }
    main { display: grid; grid-template-columns: 300px minmax(420px, 1fr) 420px; gap: 12px; padding: 12px; height: calc(100vh - 80px); box-sizing: border-box; }
    section { background: white; border: 1px solid #e5e7eb; border-radius: 8px; overflow: hidden; display: flex; flex-direction: column; min-height: 0; }
    .section-title { padding: 12px 14px; border-bottom: 1px solid #e5e7eb; font-weight: 650; font-size: 14px; display: flex; justify-content: space-between; align-items: center; }
    .content { padding: 12px; overflow: auto; }
    button { border: 1px solid #cbd5e1; background: #fff; border-radius: 6px; padding: 8px 10px; cursor: pointer; font-size: 13px; }
    button.primary { background: #155eef; color: white; border-color: #155eef; }
    button:hover { filter: brightness(0.98); }
    .case { display: block; width: 100%; text-align: left; margin-bottom: 8px; }
    .case.active { border-color: #155eef; box-shadow: 0 0 0 2px rgba(21,94,239,.12); }
    .tag { display: inline-block; padding: 2px 6px; border-radius: 999px; background: #eef2ff; color: #3730a3; margin: 4px 4px 0 0; font-size: 11px; }
    .risk { border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px; margin-bottom: 10px; }
    .risk.high { border-left: 4px solid #dc2626; }
    .risk.medium { border-left: 4px solid #f59e0b; }
    .risk.low,.risk.info { border-left: 4px solid #64748b; }
    .risk h3 { margin: 0 0 8px; font-size: 14px; }
    .muted { color: #64748b; font-size: 12px; }
    pre { white-space: pre-wrap; word-break: break-word; background: #f8fafc; border: 1px solid #e5e7eb; border-radius: 6px; padding: 10px; font-size: 12px; line-height: 1.55; }
    .evidence { background: #f8fafc; padding: 6px; border-radius: 6px; margin-top: 6px; font-size: 12px; }
    .split { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .tool-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
    textarea,input { width: 100%; box-sizing: border-box; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px; font-family: inherit; font-size: 12px; }
    textarea { min-height: 96px; resize: vertical; font-family: Consolas, "Microsoft YaHei", monospace; }
    .inline-actions { display: flex; gap: 8px; align-items: center; margin: 8px 0; }
    .inline-actions button { white-space: nowrap; }
    @media (max-width: 1100px) { main { grid-template-columns: 1fr; height: auto; } section { min-height: 360px; } }
  </style>
</head>
<body>
  <header>
    <h1>信贷材料智能审核与风险识别 Copilot</h1>
    <div class="meta">Evidence-driven Review Harness · LangGraph-ready · Human-in-the-loop</div>
  </header>
  <main>
    <section>
      <div class="section-title">案例 <button onclick="loadCases()">刷新</button></div>
      <div id="cases" class="content"></div>
    </section>
    <section>
      <div class="section-title">
        <span>风险与证据</span>
        <button class="primary" onclick="runSelected()">运行审核</button>
      </div>
      <div id="risks" class="content"><p class="muted">请选择案例并运行审核。</p></div>
    </section>
    <section>
      <div class="section-title">报告 / Trace / RAG / Facts</div>
      <div class="content">
        <div class="tool-grid">
          <button onclick="showTab('report')">报告</button>
          <button onclick="showHistory()">历史</button>
          <button onclick="showTab('trace')">Trace</button>
          <button onclick="showRiskAgent()">风险Agent</button>
          <button onclick="showEvidenceCritic()">证据Critic</button>
          <button onclick="showFacts()">事实</button>
          <button onclick="showSql()">SQL</button>
          <button onclick="showEvidenceLookup()">证据</button>
          <button onclick="showPolicies()">RAG</button>
          <button onclick="showRagStatus()">RAG 状态</button>
          <button onclick="showLlmStatus()">LLM 状态</button>
          <button onclick="searchRag()">检索测试</button>
        </div>
        <div id="detail"></div>
      </div>
    </section>
  </main>
  <script>
    let selectedCase = null;
    let lastRun = null;
    async function loadCases() {
      const res = await fetch('/cases');
      const cases = await res.json();
      const box = document.getElementById('cases');
      box.innerHTML = cases.map(c => `
        <button class="case ${selectedCase===c.case_id?'active':''}" onclick="selectCase('${c.case_id}')">
          <strong>${c.case_id}</strong><br/>
          <span class="muted">${c.file}</span><br/>
          ${(c.expected_categories||[]).map(x => `<span class="tag">${x}</span>`).join('') || '<span class="tag">normal</span>'}
        </button>`).join('');
      if (!selectedCase && cases.length) { selectedCase = cases[0].case_id; loadCases(); }
    }
    function selectCase(id) { selectedCase = id; loadCases(); document.getElementById('risks').innerHTML = '<p class="muted">已选择 ' + id + '，点击运行审核。</p>'; }
    async function runSelected() {
      if (!selectedCase) return;
      document.getElementById('risks').innerHTML = '<p class="muted">审核中...</p>';
      const res = await fetch('/runs/' + selectedCase, {method: 'POST'});
      lastRun = await res.json();
      renderRisks();
      showTab('report');
    }
    function renderRisks() {
      const evidence = Object.fromEntries((lastRun.evidence_spans||[]).map(e => [e.evidence_id, e]));
      const risks = lastRun.risk_candidates || [];
      document.getElementById('risks').innerHTML = risks.length ? risks.map(r => `
        <div class="risk ${r.severity}">
          <h3>${r.title}</h3>
          <div class="muted">${r.category} · ${r.severity} · ${r.source}</div>
          <p>${r.description}</p>
          <p><strong>建议：</strong>${r.suggested_action}</p>
          <div>${(r.policy_refs||[]).map(p => `<span class="tag">${p}</span>`).join('')}</div>
          ${(r.evidence_ids||[]).map(id => {
            const e = evidence[id] || {};
            return `<div class="evidence"><strong>${id}</strong> ${e.document_type || ''} ${e.table_row ? 'row '+e.table_row : ''}<br/>${e.text_excerpt || ''}</div>`;
          }).join('')}
        </div>`).join('') : '<p class="muted">未识别到重大风险点。</p>';
    }
    function showTab(tab) {
      if (!lastRun) { document.getElementById('detail').innerHTML = '<p class="muted">暂无运行结果。</p>'; return; }
      if (tab === 'trace') {
        document.getElementById('detail').innerHTML = '<pre>' + (lastRun.trace_events||[]).map(t => `${t.node_name} | ${t.event_type} | evidence=${(t.evidence_ids||[]).length}`).join('\n') + '</pre>';
      } else {
        const llmArtifact = (lastRun.artifacts || []).find(a => a.name === 'llm_report_generation') || {};
        const llmMeta = llmArtifact.data || {};
        const llmSummary = {
          agent: llmMeta.agent,
          used: llmMeta.used,
          fallback_used: llmMeta.fallback_used,
          model: llmMeta.model,
          base_url: llmMeta.base_url,
          fallback_reason: llmMeta.fallback_reason,
          context_summary: llmMeta.context_summary
        };
        document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify({llm_report_generation: llmSummary}, null, 2) + '</pre><pre>' + (lastRun.report_draft || '') + '</pre>';
      }
    }
    async function showFacts() {
      if (!lastRun) { document.getElementById('detail').innerHTML = '<p class="muted">暂无运行结果。</p>'; return; }
      const res = await fetch('/runs/' + lastRun.run_id + '/facts');
      const body = await res.json();
      const facts = body.facts || {};
      document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify({
        run_id: body.run_id,
        case_id: body.case_id,
        fact_store: body.fact_store,
        application: facts.application,
        income_proof: facts.income_proof,
        credit_summary: facts.credit_summary,
        salary_stats: facts.salary_stats,
        fast_in_fast_out: facts.fast_in_fast_out,
        available_tools: (body.tools || []).map(t => t.name)
      }, null, 2) + '</pre>';
    }
    async function showHistory() {
      const res = await fetch('/history?limit=30');
      const runs = await res.json();
      document.getElementById('detail').innerHTML = runs.length ? runs.map(r => `
        <button class="case" onclick="loadHistoryRun('${r.run_id}')">
          <strong>${r.case_id}</strong><br/>
          <span class="muted">${r.run_id}</span><br/>
          <span class="muted">${r.finished_at || ''}</span><br/>
          ${(r.risk_categories||[]).map(x => `<span class="tag">${x}</span>`).join('')}
          ${r.llm_risk_analysis_used ? '<span class="tag">risk-agent</span>' : ''}
          ${r.evidence_critic_used ? '<span class="tag">critic</span>' : ''}
          ${r.llm_report_used ? '<span class="tag">report-agent</span>' : ''}
        </button>`).join('') : '<p class="muted">暂无历史记录。</p>';
    }
    async function loadHistoryRun(runId) {
      const res = await fetch('/history/' + runId);
      lastRun = await res.json();
      selectedCase = lastRun.case_id;
      renderRisks();
      showTab('report');
    }
    function showRiskAgent() {
      if (!lastRun) { document.getElementById('detail').innerHTML = '<p class="muted">暂无运行结果。</p>'; return; }
      const artifact = (lastRun.artifacts || []).find(a => a.name === 'llm_risk_analysis') || {};
      const criticArtifact = (lastRun.artifacts || []).find(a => a.name === 'evidence_citation_critic') || {};
      const finalRisks = (lastRun.risk_candidates || []).map(r => ({
        category: r.category,
        severity: r.severity,
        source: r.source,
        title: r.title,
        evidence_ids: r.evidence_ids,
        policy_refs: r.policy_refs
      }));
      document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify({
        llm_risk_analysis: artifact.data || null,
        evidence_citation_critic_summary: (criticArtifact.data || {}).metadata || null,
        final_risks: finalRisks
      }, null, 2) + '</pre>';
    }
    function showEvidenceCritic() {
      if (!lastRun) { document.getElementById('detail').innerHTML = '<p class="muted">暂无运行结果。</p>'; return; }
      const artifact = (lastRun.artifacts || []).find(a => a.name === 'evidence_citation_critic') || {};
      document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify(artifact.data || null, null, 2) + '</pre>';
    }
    function showSql() {
      if (!lastRun) { document.getElementById('detail').innerHTML = '<p class="muted">暂无运行结果。</p>'; return; }
      document.getElementById('detail').innerHTML = `
        <p class="muted">只读 SQL Tool：仅允许 SELECT/WITH，变更语句会被后端拒绝。</p>
        <textarea id="sqlInput">SELECT row_number, txn_date, summary, counterparty, direction, amount, balance
FROM bank_transactions
WHERE case_id = '${lastRun.case_id}'
ORDER BY row_number
LIMIT 8</textarea>
        <div class="inline-actions"><button class="primary" onclick="runSql()">运行 SQL</button></div>
        <pre id="sqlResult"></pre>`;
    }
    async function runSql() {
      const sql = document.getElementById('sqlInput').value;
      const res = await fetch('/runs/' + lastRun.run_id + '/sql', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sql, params: []})
      });
      const body = await res.json();
      document.getElementById('sqlResult').textContent = JSON.stringify(body, null, 2);
    }
    function showEvidenceLookup() {
      if (!lastRun) { document.getElementById('detail').innerHTML = '<p class="muted">暂无运行结果。</p>'; return; }
      const firstRisk = (lastRun.risk_candidates || []).find(r => (r.evidence_ids || []).length);
      const firstEvidenceId = firstRisk ? firstRisk.evidence_ids[0] : ((lastRun.evidence_spans || [])[0] || {}).evidence_id || '';
      document.getElementById('detail').innerHTML = `
        <p class="muted">按 evidence_id 回查材料、行号、原文摘录和解析值。</p>
        <div class="inline-actions">
          <input id="evidenceInput" value="${firstEvidenceId}" />
          <button class="primary" onclick="fetchEvidence()">回查</button>
        </div>
        <pre id="evidenceResult"></pre>`;
      if (firstEvidenceId) fetchEvidence();
    }
    async function fetchEvidence() {
      const evidenceId = document.getElementById('evidenceInput').value.trim();
      if (!evidenceId) return;
      const res = await fetch('/runs/' + lastRun.run_id + '/evidence/' + encodeURIComponent(evidenceId));
      const body = await res.json();
      document.getElementById('evidenceResult').textContent = JSON.stringify(body, null, 2);
    }
    async function showPolicies() {
      const res = await fetch('/policies');
      const policies = await res.json();
      document.getElementById('detail').innerHTML = '<pre>' + policies.map(p => `${p.policy_id} | ${p.title}\n${p.text}\nsource: ${p.source}`).join('\n\n') + '</pre>';
    }
    async function showRagStatus() {
      const res = await fetch('/rag/status');
      const status = await res.json();
      document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify(status, null, 2) + '</pre>';
    }
    async function showLlmStatus() {
      const res = await fetch('/llm/status');
      const status = await res.json();
      document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify(status, null, 2) + '</pre>';
    }
    async function searchRag() {
      const res = await fetch('/rag/search?q=' + encodeURIComponent('收入证明高于工资流水') + '&tags=income,statement');
      const body = await res.json();
      document.getElementById('detail').innerHTML = '<pre>' + JSON.stringify({
        backend: body.backend.active_backend,
        embedding: body.backend.embedding,
        reranker: body.backend.reranker,
        results: body.results.slice(0, 5).map(p => ({
          policy_id: p.policy_id,
          source_id: p.source_id,
          vector_score: p._score,
          hybrid_score: p._hybrid_score,
          rerank_score: p._rerank_score,
          rerank_model: p._rerank_model,
          final_rank_score: p._final_rank_score,
          section_path: p.section_path,
          content_hash: p.content_hash,
          tag_reasons: p.tag_reasons,
          title: p.title
        }))
      }, null, 2) + '</pre>';
    }
    loadCases();
  </script>
</body>
</html>
"""
