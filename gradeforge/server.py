# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import sys
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from threading import Lock
from typing import Any, Optional

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from . import __version__
from .ai import configured_ai_status
from .api_config import (
    claim_startup_onboarding,
    ensure_api_config_file,
    list_selectable_marking_models,
    masked_api_config,
    save_api_config,
    select_active_model,
    sync_cc_switch_config_to_gradeforge,
    sync_codex_config_to_gradeforge,
    test_api_connection,
)
from .auth import (
    AUTH_COOKIE_NAME,
    build_session_cookie_value,
    get_auth_status,
    get_or_create_server_token,
    is_auth_required_for_request,
    rotate_server_token,
    verify_request_authenticated,
    verify_token_string,
)
from .batch import build_batch_csv, build_batch_reports_zip, run_batch_marking
from .benchmark import evaluate_heuristic_replay_impact
from .config import DATA_DIR, DB_FILE, MAX_UPLOAD_MB, PAGE_ASSETS_DIR, ROOT_DIR, UI_DIR, ensure_data_files, load_local_env
from .errors import build_error_payload, format_exception_message, redact_secrets
from .db import (
    ensure_database,
    get_job_state,
    list_job_states,
    recover_interrupted_jobs_on_startup,
    save_job_state,
)
from .extraction import (
    UploadedDocument,
    apple_vision_available,
    combine_documents,
    extract_many,
    pymupdf_available,
    tesseract_available,
    tesseract_binary_path,
    tesseract_tessdata_path,
    tesseract_version,
)
from .heuristics import extract_heuristics_from_text, heuristic_to_dict
from .local_vlm import (
    LOCAL_VLM_MANAGER,
    get_local_models_status,
    seed_existing_local_models,
    start_local_model_download,
)
from .logging_utils import log, read_log_tail, rotate_logs_if_needed
from .precision import coerce_precision_options, evaluate_marking_confidence_and_revision
from .reports import build_docx_report, build_pdf_report, build_report_html, safe_export_filename
from .runtime_diagnostics import collect_runtime_diagnostics
from .samples import build_sample_zip, ensure_sample_files_on_disk, get_sample_uploads, list_samples
from .schemas import PrecisionOptions
from .storage import (
    FEEDBACK_LIMIT,
    HEURISTICS_LIMIT,
    HISTORY_LIMIT,
    feedback_store,
    review_store,
    heuristics_store,
    history_store,
    new_id,
    summarize_history_record,
    utc_now,
)
from .telemetry import clear_provider_metrics, summarize_provider_metrics
from .updates import check_for_updates
from .utils import (
    delete_linked_feedback_heuristics as _delete_linked_feedback_heuristics,
    feedback_result_summary as _feedback_result_summary,
    feedback_to_rule as _feedback_to_rule,
    model_to_dict as _model_to_dict,
)
from .workflow import run_marking_workflow


load_local_env()
ensure_data_files()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    ensure_data_files()
    rotate_logs_if_needed()
    ensure_database()
    recovered = recover_interrupted_jobs_on_startup()
    if recovered:
        log(f"Recovered {recovered} interrupted marking job(s) from SQLite after restart.", "WARN")
    _ = history_store.count()
    _ = heuristics_store.count()
    _ = feedback_store.count()
    try:
        seed_existing_local_models()
    except Exception as exc:
        log(f"Local VLM seed check skipped: {exc}", "WARN")
    ensure_api_config_file()
    get_or_create_server_token()
    ensure_sample_files_on_disk()
    ai_state = configured_ai_status()
    log(f"GradeForge v{__version__} Python backend started (active model: {ai_state['markingAuthority']}).")
    try:
        yield
    finally:
        LOCAL_VLM_MANAGER.stop()


_IS_PACKAGED_OR_SEALED = (
    os.environ.get("GRADEFORGE_PACKAGED_APP", "").strip() == "1"
    or os.environ.get("GRADEFORGE_SEALED_VAULT", "").strip() == "1"
)
app = FastAPI(
    title="GradeForge",
    version=__version__,
    lifespan=_lifespan,
    docs_url=None if _IS_PACKAGED_OR_SEALED else "/docs",
    redoc_url=None if _IS_PACKAGED_OR_SEALED else "/redoc",
    openapi_url=None if _IS_PACKAGED_OR_SEALED else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_AUTH_EXEMPT_API_PATHS = {"/api/auth/status", "/api/auth/login", "/api/auth/logout"}
_SEAL_COOKIE_NAME = "gf_seal_session"


@app.middleware("http")
async def enforce_nonlocal_authentication(request: Request, call_next):
    seal_token = os.environ.get("GRADEFORGE_VAULT_SESSION_TOKEN", "").strip()
    if seal_token:
        expected_seal_cookie = hmac.new(seal_token.encode("utf-8"), b"gf-webview-seal-v1", hashlib.sha256).hexdigest()
        q_seal = request.query_params.get("gf_seal", "").strip()
        if q_seal and hmac.compare_digest(q_seal, seal_token):
            redir = RedirectResponse(url="/", status_code=302)
            redir.set_cookie(
                key=_SEAL_COOKIE_NAME,
                value=expected_seal_cookie,
                httponly=True,
                samesite="lax",
                path="/",
            )
            redir.headers["X-Content-Type-Options"] = "nosniff"
            redir.headers["X-Frame-Options"] = "DENY"
            redir.headers["Referrer-Policy"] = "no-referrer"
            return redir
        hdr_seal = request.headers.get("x-gradeforge-seal", "").strip()
        ck_seal = request.cookies.get(_SEAL_COOKIE_NAME, "").strip()
        has_hdr = bool(hdr_seal and hmac.compare_digest(hdr_seal, seal_token))
        has_ck = bool(ck_seal and hmac.compare_digest(ck_seal, expected_seal_cookie))
        if not (has_hdr or has_ck):
            return JSONResponse(
                status_code=403,
                content={"detail": "Access restricted to GradeForge desktop window."},
            )

    path = request.url.path
    if path.startswith("/api/") and path not in _AUTH_EXEMPT_API_PATHS:
        if is_auth_required_for_request(request) and not verify_request_authenticated(request):
            return JSONResponse(
                status_code=401,
                content={
                    "detail": "Authentication required. Sign in with your GradeForge Keychain access token.",
                    "authRequired": True,
                },
            )
    resp = await call_next(request)
    if seal_token or os.environ.get("GRADEFORGE_SEALED_VAULT", "").strip() == "1":
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    payload = build_error_payload(exc)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
    log(f"Unhandled error {payload['errorId']} on {request.method} {request.url.path}: {payload['error']}\n{tb}", "ERROR")
    return JSONResponse(status_code=500, content={"detail": payload["error"], **payload})


EXECUTOR = ThreadPoolExecutor(max_workers=2)
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = Lock()
MAX_STORED_JOBS = 100
_CLIENT_ERROR_LOCK = Lock()
_CLIENT_ERROR_TIMESTAMPS: deque[float] = deque()
_CLIENT_ERROR_WINDOW_SEC = 60.0
_CLIENT_ERROR_MAX_PER_WINDOW = 30


@app.get("/api/auth/status")
def auth_status_endpoint(request: Request) -> dict[str, Any]:
    return get_auth_status(request)


@app.post("/api/auth/login")
def auth_login_endpoint(response: Response, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    candidate = str((body or {}).get("token") or "").strip()
    if not verify_token_string(candidate):
        raise HTTPException(status_code=401, detail="Invalid GradeForge access token.")
    cookie_val = build_session_cookie_value(get_or_create_server_token())
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=cookie_val,
        httponly=True,
        samesite="strict",
        max_age=86400 * 14,
        path="/",
    )
    return {"ok": True, "authenticated": True}


@app.post("/api/auth/logout")
def auth_logout_endpoint(response: Response) -> dict[str, Any]:
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"ok": True, "authenticated": False}


@app.post("/api/auth/rotate")
def auth_rotate_endpoint(request: Request, response: Response) -> dict[str, Any]:
    if is_auth_required_for_request(request) and not verify_request_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required to rotate server token.")
    new_token = rotate_server_token()
    cookie_val = build_session_cookie_value(new_token)
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=cookie_val,
        httponly=True,
        samesite="strict",
        max_age=86400 * 14,
        path="/",
    )
    return {"ok": True, "token": new_token, "tokenPreview": f"{new_token[:10]}...{new_token[-4:]}"}


@app.get("/api/metrics")
def get_provider_metrics(
    days: Optional[int] = Query(default=None, ge=1, le=365),
    limit: int = Query(default=30, ge=0, le=200),
) -> dict[str, Any]:
    return summarize_provider_metrics(days=days, limit_recent=limit)


@app.delete("/api/metrics")
def delete_provider_metrics() -> dict[str, Any]:
    deleted = clear_provider_metrics()
    return {"deleted": deleted}


@app.get("/api/status")
def status() -> dict[str, Any]:
    ai_state = configured_ai_status()
    return {
        "app": "GradeForge",
        "version": __version__,
        "projectGoal": (
            "Extract text, tables, and page visuals from student scripts and mark schemes; decompose rubrics into "
            "atomic mark points; grade with user-selected models + Senior Moderator audit; "
            "and export precision PDF/Word reports."
        ),
        "backend": "python-fastapi",
        "database": str(DB_FILE),
        "markingEngine": f"{ai_state['markingAuthority']} · Examiner + Senior Moderator Double-Pass",
        "npmRequired": False,
        "python": platform.python_version(),
        "dataDir": str(DATA_DIR),
        "ocr": {
            "appleVisionAvailable": apple_vision_available(),
            "tesseractAvailable": tesseract_available(),
            "tesseractVersion": tesseract_version(),
            "tesseractBinary": tesseract_binary_path(),
            "tessdataPath": tesseract_tessdata_path(),
            "pymupdfAvailable": pymupdf_available(),
        },
        "runtimeReadiness": collect_runtime_diagnostics(run_ocr_probe=False),
        "ai": ai_state,
        "counts": {
            "history": history_store.count(),
            "heuristics": heuristics_store.count(),
            "feedback": feedback_store.count(),
            "reviews": review_store.count(),
        },
    }


@app.get("/api/diagnostics/self-test")
def diagnostics_self_test() -> dict[str, Any]:
    return collect_runtime_diagnostics(run_ocr_probe=True)


@app.get("/api/models")
def models() -> list[dict[str, Any]]:
    return list_selectable_marking_models()


@app.post("/api/models/select")
def select_model_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not isinstance(body, dict) or not str(body.get("model") or "").strip():
        raise HTTPException(status_code=400, detail="Model identifier is required.")
    try:
        return select_active_model(str(body["model"]).strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/api-config")
def get_api_config() -> dict[str, Any]:
    return masked_api_config()


@app.post("/api/api-config")
@app.put("/api/api-config")
def update_api_config(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return save_api_config(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/api-config/claim-onboarding")
def claim_onboarding_endpoint() -> dict[str, bool]:
    return {"show": claim_startup_onboarding()}


@app.post("/api/api-config/sync-codex")
def sync_codex_endpoint(body: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    opts = body if isinstance(body, dict) else {}
    return sync_codex_config_to_gradeforge(
        model=str(opts.get("model") or "").strip() or None,
        reasoning_effort=str(opts.get("reasoningEffort") or "").strip().lower() or None,
    )


@app.post("/api/api-config/sync-cc-switch")
def sync_cc_switch_endpoint(body: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    opts = body if isinstance(body, dict) else {}
    try:
        return sync_cc_switch_config_to_gradeforge(
            model=str(opts.get("model") or "").strip() or None,
            reasoning_effort=str(opts.get("reasoningEffort") or "").strip().lower() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/api-config/test")
def test_api_config_endpoint(body: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    try:
        override = body if isinstance(body, dict) and body else None
        if override and "apiKey" in override and not str(override.get("apiKey") or "").strip():
            override.pop("apiKey", None)
        return test_api_connection(override=override)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(format_exception_message(exc))) from exc


@app.get("/api/local-models")
def local_models_status_endpoint() -> dict[str, Any]:
    return get_local_models_status()


@app.post("/api/local-models/seed")
def seed_local_models_endpoint() -> dict[str, Any]:
    try:
        seed_res = seed_existing_local_models()
        status_res = get_local_models_status()
        status_res["seedResult"] = seed_res
        return status_res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(format_exception_message(exc))) from exc


@app.post("/api/local-models/download")
def download_local_model_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    model_id = str((body or {}).get("modelId") or (body or {}).get("id") or "").strip()
    if not model_id:
        raise HTTPException(status_code=400, detail="modelId is required.")
    blocking = bool((body or {}).get("blocking", False))
    try:
        return start_local_model_download(model_id, blocking=blocking)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(format_exception_message(exc))) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=redact_secrets(format_exception_message(exc))) from exc


@app.post("/api/local-models/stop")
def stop_local_models_endpoint() -> dict[str, Any]:
    LOCAL_VLM_MANAGER.stop()
    return get_local_models_status()


@app.post("/api/mark-paper")
async def mark_paper(
    studentPaper: list[UploadFile] = File(...),
    markScheme: Optional[list[UploadFile]] = File(default=None),
    questionPaper: Optional[list[UploadFile]] = File(default=None),
    teacherPaper: Optional[list[UploadFile]] = File(default=None),
    teacherPaperForMarking: Optional[list[UploadFile]] = File(default=None),
    markerSpecs: Optional[list[UploadFile]] = File(default=None),
    subject: str = Form("General"),
    studentName: str = Form("Student"),
    paperTitle: str = Form("Assessment"),
    maxMarks: str | float = Form("auto"),
    expectedTotalScore: str = Form(""),
    model: str = Form("api"),
    reportLanguage: str = Form("auto"),
    manualFeedback: str = Form(""),
    precisionOptions: str = Form(""),
) -> dict[str, str]:
    parsed_max_marks, max_marks_auto = _parse_max_marks_and_auto(maxMarks)
    student_uploads = await _read_uploads(studentPaper, "student_paper")
    mark_scheme_uploads = await _read_uploads(markScheme, "mark_scheme")
    question_paper_uploads = await _read_uploads(questionPaper, "question_paper")
    tp_a = teacherPaper if isinstance(teacherPaper, list) else []
    tp_b = teacherPaperForMarking if isinstance(teacherPaperForMarking, list) else []
    merged_teacher_files = [*tp_a, *tp_b] or None
    teacher_uploads = await _read_uploads(merged_teacher_files, "teacher_marked_paper")
    marker_spec_uploads = await _read_uploads(markerSpecs, "marker_specs")
    if not student_uploads:
        raise HTTPException(status_code=400, detail="Upload at least one student paper.")

    uploads = [*student_uploads, *mark_scheme_uploads, *question_paper_uploads, *marker_spec_uploads]
    precision = _parse_precision_json(precisionOptions)

    job_id = new_id("job")
    _set_job(
        job_id,
        jobType="mark_paper",
        status="processing",
        progress=5,
        studentName=studentName,
        paperTitle=paperTitle,
        subject=subject,
        stage="Queued for OCR, rubric decomposition, and AI grading.",
    )
    expected = _parse_optional_float(expectedTotalScore)
    try:
        EXECUTOR.submit(
            _run_marking_job,
            job_id,
            uploads,
            teacher_uploads,
            subject,
            studentName,
            paperTitle,
            parsed_max_marks,
            expected,
            model,
            manualFeedback,
            reportLanguage,
            precision,
            max_marks_auto,
        )
    except RuntimeError as exc:
        _mark_job_failed(job_id, build_error_payload(exc))
        raise HTTPException(status_code=503, detail="The marking engine is restarting. Please try again in a moment.") from exc
    return {"jobId": job_id}


@app.get("/api/jobs")
def list_jobs_endpoint(limit: int = Query(default=25, ge=1, le=100)) -> list[dict[str, Any]]:
    return list_job_states(limit=limit, include_result=False)


@app.get("/api/mark-paper/status/{job_id}")
def mark_status(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        job = get_job_state(job_id)
        if job:
            with JOBS_LOCK:
                JOBS[job_id] = job
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@app.post("/api/mark-paper-sync")
async def mark_paper_sync(
    studentPaper: list[UploadFile] = File(...),
    markScheme: Optional[list[UploadFile]] = File(default=None),
    questionPaper: Optional[list[UploadFile]] = File(default=None),
    teacherPaper: Optional[list[UploadFile]] = File(default=None),
    teacherPaperForMarking: Optional[list[UploadFile]] = File(default=None),
    markerSpecs: Optional[list[UploadFile]] = File(default=None),
    subject: str = Form("General"),
    studentName: str = Form("Student"),
    paperTitle: str = Form("Assessment"),
    maxMarks: str | float = Form("auto"),
    expectedTotalScore: str = Form(""),
    model: str = Form("api"),
    reportLanguage: str = Form("auto"),
    manualFeedback: str = Form(""),
    precisionOptions: str = Form(""),
) -> dict[str, Any]:
    parsed_max_marks, max_marks_auto = _parse_max_marks_and_auto(maxMarks)
    student_uploads = await _read_uploads(studentPaper, "student_paper")
    mark_scheme_uploads = await _read_uploads(markScheme, "mark_scheme")
    question_paper_uploads = await _read_uploads(questionPaper, "question_paper")
    tp_a = teacherPaper if isinstance(teacherPaper, list) else []
    tp_b = teacherPaperForMarking if isinstance(teacherPaperForMarking, list) else []
    merged_teacher_files = [*tp_a, *tp_b] or None
    teacher_uploads = await _read_uploads(merged_teacher_files, "teacher_marked_paper")
    marker_spec_uploads = await _read_uploads(markerSpecs, "marker_specs")
    if not student_uploads:
        raise HTTPException(status_code=400, detail="Upload at least one student paper.")
    uploads = [*student_uploads, *mark_scheme_uploads, *question_paper_uploads, *marker_spec_uploads]
    precision = _parse_precision_json(precisionOptions)
    try:
        result = _run_marking(
            uploads,
            subject,
            parsed_max_marks,
            _parse_optional_float(expectedTotalScore),
            model,
            manualFeedback,
            reportLanguage,
            precision_options=precision,
            teacher_uploads=teacher_uploads,
            student_name=studentName,
            paper_title=paperTitle,
            max_marks_auto=max_marks_auto,
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(format_exception_message(exc))) from exc
    return _model_to_dict(result)


@app.get("/api/heuristics")
def get_heuristics() -> list[dict[str, Any]]:
    return heuristics_store.read()


@app.post("/api/heuristics")
def add_heuristics(body: Any = Body(...)) -> list[dict[str, Any]]:
    rows = body if isinstance(body, list) else [body]
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(status_code=400, detail="Each heuristic must be an object.")
        if not row.get("rule"):
            raise HTTPException(status_code=400, detail="Each heuristic must include a rule.")
        normalized.append(
            {
                "subject": row.get("subject") or "General",
                "questionType": row.get("questionType") or "General",
                "rule": row.get("rule"),
                "reasoning": row.get("reasoning") or "",
                "source": row.get("source") or "manual",
            }
        )
    heuristics_store.prepend_many(normalized, prefix="heuristic", limit=HEURISTICS_LIMIT)
    return heuristics_store.read()


@app.delete("/api/heuristics/{heuristic_id}")
def delete_heuristic(heuristic_id: str) -> dict[str, bool]:
    return {"deleted": heuristics_store.delete(heuristic_id)}


@app.delete("/api/heuristics")
def clear_heuristics() -> dict[str, bool]:
    heuristics_store.clear()
    return {"cleared": True}


@app.post("/api/extract-heuristics")
@app.post("/api/learn-heuristics")
async def extract_heuristics(
    teacherPaper: list[UploadFile] = File(...),
    subject: str = Form("General"),
    aiMarking: str = Form(""),
) -> dict[str, Any]:
    uploads = await _read_uploads(teacherPaper, "teacher_marked_paper")
    if not uploads:
        raise HTTPException(status_code=400, detail="Upload at least one teacher-marked paper.")
    extracted_docs = extract_many(uploads)
    extracted = combine_documents(extracted_docs, "teacher_marked_paper", "Teacher-marked paper")
    if extracted is None:
        raise HTTPException(status_code=400, detail="No readable teacher-marked paper was uploaded.")
    rules = extract_heuristics_from_text(
        teacher_text=extracted.text,
        subject=subject,
        ai_marking=aiMarking or None,
    )
    stored = heuristics_store.prepend_many([heuristic_to_dict(rule) for rule in rules], prefix="heuristic", limit=HEURISTICS_LIMIT)
    return {
        "heuristics": stored,
        "added": stored,
        "document": _model_to_dict(extracted),
        "documents": [_model_to_dict(doc) for doc in extracted_docs],
        "warnings": extracted.warnings,
    }


@app.get("/api/history")
def get_history(
    summary: bool = False,
    q: str = "",
    subject: str = "",
    examBoard: str = "",
    sort: str = "relevance",
    needsReview: Optional[bool] = None,
) -> list[dict[str, Any]]:
    if summary and hasattr(history_store, "read_summaries"):
        rows = history_store.read_summaries()
    else:
        raw_rows = history_store.read()
        rows = [summarize_history_record(row) for row in raw_rows if isinstance(row, dict)] if summary else raw_rows
    has_query = bool(
        str(q or "").strip()
        or (str(subject or "").strip() and str(subject).strip().lower() != "all")
        or (str(examBoard or "").strip() and str(examBoard).strip().lower() != "all")
        or needsReview is not None
        or str(sort or "relevance").strip().lower() not in {"", "relevance"}
    )
    if has_query:
        from .history_search import search_history_records

        return search_history_records(
            rows,
            query=q,
            subject=subject,
            exam_board=examBoard,
            needs_review=needsReview,
            sort_by=sort,
        )
    return rows


@app.get("/api/feedback")
def get_feedback() -> list[dict[str, Any]]:
    return feedback_store.read()


@app.get("/api/reviews")
def get_reviews(status: str = "") -> list[dict[str, Any]]:
    """Return saved question/mark-point review items, newest first."""
    rows = review_store.read()
    wanted = str(status or "").strip().lower()
    if wanted:
        rows = [row for row in rows if str(row.get("status") or "open").lower() == wanted]
    return rows


@app.post("/api/reviews")
def add_review(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Review item must be an object.")
    history_id = str(body.get("historyId") or "").strip()
    question_number = str(body.get("questionNumber") or "").strip()
    if not history_id or not question_number:
        raise HTTPException(status_code=400, detail="A historyId and questionNumber are required.")
    if history_store.get(history_id) is None:
        raise HTTPException(status_code=404, detail="The linked marking is no longer available.")
    point_id = str(body.get("pointId") or "").strip()
    existing = next(
        (
            row for row in review_store.read()
            if row.get("historyId") == history_id
            and str(row.get("questionNumber") or "") == question_number
            and str(row.get("pointId") or "") == point_id
            and str(row.get("status") or "open") == "open"
        ),
        None,
    )
    if existing:
        return existing
    row = {
        "historyId": history_id,
        "questionNumber": question_number,
        "pointId": point_id,
        "markCode": str(body.get("markCode") or "").strip(),
        "requirement": str(body.get("requirement") or "").strip()[:500],
        "reason": str(body.get("reason") or "").strip()[:700],
        "paperTitle": str(body.get("paperTitle") or "Assessment").strip()[:240],
        "studentName": str(body.get("studentName") or "Student").strip()[:160],
        "subject": str(body.get("subject") or "General").strip()[:120],
        "status": "open",
    }
    return review_store.prepend(row, prefix="review")


@app.put("/api/reviews/{review_id}")
def update_review(review_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Review update must be an object.")
    status = str(body.get("status") or "").strip().lower()
    if status not in {"open", "reviewed", "dismissed"}:
        raise HTTPException(status_code=400, detail="Review status must be open, reviewed, or dismissed.")
    updates: dict[str, Any] = {"status": status}
    if status == "reviewed":
        updates["reviewedAt"] = utc_now()
    elif status == "open":
        updates["reviewedAt"] = ""
    updated = review_store.update(review_id, updates)
    if updated is None:
        raise HTTPException(status_code=404, detail="Review item not found.")
    return updated


@app.delete("/api/reviews/{review_id}")
def delete_review(review_id: str) -> dict[str, bool]:
    return {"deleted": review_store.delete(review_id)}


@app.delete("/api/reviews")
def clear_reviews(status: str = "") -> dict[str, Any]:
    """Clear all saved review items, or only those matching a given status (`open`, `reviewed`, `dismissed`, `closed`)."""
    wanted = str(status or "").strip().lower()
    if not wanted:
        count = review_store.count()
        review_store.clear()
        return {"cleared": True, "deleted": count}
    if wanted == "closed":
        drop_statuses = {"reviewed", "dismissed"}
    elif wanted in {"open", "reviewed", "dismissed"}:
        drop_statuses = {wanted}
    else:
        raise HTTPException(
            status_code=400,
            detail="Review clear status must be empty, open, reviewed, dismissed, or closed.",
        )
    rows = review_store.read()
    remaining = [row for row in rows if str(row.get("status") or "open").lower() not in drop_statuses]
    deleted_count = len(rows) - len(remaining)
    if deleted_count:
        review_store.write(remaining)
    return {"cleared": True, "deleted": deleted_count}


@app.post("/api/feedback")
def add_feedback(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Feedback must be an object.")

    correction = str(body.get("correction") or body.get("feedback") or "").strip()
    accuracy = str(body.get("accuracy") or "unspecified").strip().lower()
    subject = str(body.get("subject") or "General").strip() or "General"
    question_number = str(body.get("questionNumber") or "Overall").strip() or "Overall"
    result = body.get("result") if isinstance(body.get("result"), dict) else {}

    linked_heuristics: list[dict[str, Any]] = []
    quarantined_rule: Optional[dict[str, Any]] = None
    if correction:
        rule = _feedback_to_rule(
            correction=correction,
            accuracy=accuracy,
            question_number=question_number,
            subject=subject,
            result=result,
            paper_code=str(body.get("paperCode") or ""),
            question_id=str(body.get("questionId") or ""),
        )
        replay_res = evaluate_heuristic_replay_impact(rule)
        if replay_res["accepted"] or body.get("forceSaveRule") is True:
            linked = heuristics_store.prepend(rule, prefix="heuristic", limit=HEURISTICS_LIMIT)
            linked_heuristics.append(linked)
        else:
            quarantined_rule = {**rule, "replayValidation": replay_res}

    feedback = feedback_store.prepend(
        {
            "subject": subject,
            "questionNumber": question_number,
            "accuracy": accuracy,
            "expectedScore": body.get("expectedScore"),
            "awardedScore": body.get("awardedScore"),
            "correction": correction,
            "notes": str(body.get("notes") or "").strip(),
            "source": "teacher_feedback",
            "heuristicIds": [row.get("id") for row in linked_heuristics if row.get("id")],
            "resultSummary": _feedback_result_summary(result),
        },
        prefix="feedback",
        limit=FEEDBACK_LIMIT,
    )
    resp: dict[str, Any] = {"feedback": feedback, "linkedHeuristics": linked_heuristics}
    if quarantined_rule is not None:
        resp["quarantinedRule"] = quarantined_rule
    return resp


@app.delete("/api/feedback/{feedback_id}")
def delete_feedback(feedback_id: str) -> dict[str, bool]:
    row = feedback_store.get(feedback_id)
    if row:
        _delete_linked_feedback_heuristics(row)
    return {"deleted": feedback_store.delete(feedback_id)}


@app.delete("/api/feedback")
def clear_feedback() -> dict[str, bool]:
    for row in feedback_store.read():
        _delete_linked_feedback_heuristics(row)
    feedback_store.clear()
    return {"cleared": True}


@app.get("/api/history/{history_id}")
def get_history_entry(history_id: str) -> dict[str, Any]:
    entry = history_store.get(history_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="History entry not found.")
    entry.setdefault("awardedMarks", entry.get("totalAwarded", 0))
    entry.setdefault("totalAwarded", entry.get("awardedMarks", 0))
    return entry


@app.put("/api/history/{history_id}")
def update_history_entry(history_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Update payload must be an object.")
    existing = history_store.get(history_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="History entry not found.")
    allowed_fields = {
        "studentName",
        "paperTitle",
        "paperCode",
        "examBoard",
        "examSession",
        "subject",
        "awardedMarks",
        "maxMarks",
        "breakdown",
        "overallFeedback",
        "studentSummary",
        "reportNarrative",
    }
    updates = {k: v for k, v in body.items() if k in allowed_fields}
    if "awardedMarks" in updates:
        # Records carry both aliases (exports read totalAwarded first); keep them in sync after a teacher edit.
        updates["totalAwarded"] = updates["awardedMarks"]
    if "breakdown" in updates or "awardedMarks" in updates:
        eff_breakdown = updates.get("breakdown") if isinstance(updates.get("breakdown"), list) else (existing.get("breakdown") or [])
        audit_obj = dict(existing.get("audit")) if isinstance(existing.get("audit"), dict) else {}
        rep_lang = "zh" if str(audit_obj.get("reportLanguage") or existing.get("reportLanguage") or "").lower() == "zh" else "en"
        refreshed = evaluate_marking_confidence_and_revision(
            breakdown=eff_breakdown,
            warnings=list(existing.get("warnings") or []),
            engine=str(existing.get("engine") or "GradeForge"),
            audit=audit_obj or None,
            language=rep_lang,
        )
        updates["overallConfidence"] = float(refreshed["overallConfidence"])
        updates["confidenceLevel"] = refreshed["confidenceLevel"]
        updates["definitelyNeedsHumanRevision"] = bool(refreshed["definitelyNeedsHumanRevision"])
        updates["humanRevisionWarnings"] = list(refreshed["humanRevisionWarnings"])
        updates["needsReview"] = bool(refreshed["definitelyNeedsHumanRevision"])
        if audit_obj:
            audit_obj["meanConfidence"] = float(refreshed["overallConfidence"])
            audit_obj["flaggedQuestionCount"] = len(refreshed.get("flaggedQuestions") or [])
            updates["audit"] = audit_obj
    updated = history_store.update(history_id, updates)
    if updated is None:
        raise HTTPException(status_code=404, detail="History entry not found.")
    if "breakdown" in updates and isinstance(updates.get("breakdown"), list):
        subj_u = str(updated.get("subject") or existing.get("subject") or "General")
        for b_item in updates["breakdown"]:
            if not isinstance(b_item, dict) or not b_item.get("teacherOverride"):
                continue
            ov_rule_txt = str(b_item.get("teacherOverrideRule") or b_item.get("overrideReason") or "").strip()
            if not ov_rule_txt:
                continue
            cand_rule = _feedback_to_rule(
                correction=ov_rule_txt,
                accuracy="teacher_override",
                question_number=str(b_item.get("questionNumber") or "Overall"),
                subject=subj_u,
                result=updated,
            )
            if evaluate_heuristic_replay_impact(cand_rule)["accepted"]:
                heuristics_store.prepend(cand_rule, prefix="heuristic", limit=HEURISTICS_LIMIT)
    return updated


@app.post("/api/history/{history_id}/export")
def export_history_entry(history_id: str, body: Optional[dict[str, Any]] = Body(default=None)) -> Response:
    entry = history_store.get(history_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="History entry not found.")
    opts = body if isinstance(body, dict) else {}
    fmt = str(opts.get("format") or "pdf").strip().lower()
    pdf_format = str(opts.get("pdfFormat") or "annotated").strip().lower()
    student_name = str(opts.get("studentName") or entry.get("studentName") or "Student")
    paper_title = str(opts.get("paperTitle") or entry.get("paperTitle") or entry.get("subject") or "Assessment")
    report_language = str(opts.get("reportLanguage") or entry.get("reportLanguage") or "auto")
    audit_payload = dict(entry.get("audit") or {})
    audit_payload.setdefault("reportLanguage", report_language)
    for m_key in ("paperCode", "examBoard", "examSession", "uploadedAt", "uploadedDate"):
        if entry.get(m_key) and not audit_payload.get(m_key):
            audit_payload[m_key] = entry.get(m_key)
    result_dict = {
        "subject": entry.get("subject") or "General",
        "paperCode": entry.get("paperCode") or audit_payload.get("paperCode") or "",
        "examBoard": entry.get("examBoard") or audit_payload.get("examBoard") or "",
        "examSession": entry.get("examSession") or audit_payload.get("examSession") or "",
        "uploadedAt": entry.get("uploadedAt") or audit_payload.get("uploadedAt") or entry.get("createdAt") or "",
        "uploadedDate": entry.get("uploadedDate") or audit_payload.get("uploadedDate") or "",
        "createdAt": entry.get("createdAt") or "",
        "totalAwarded": entry.get("awardedMarks", entry.get("totalAwarded", 0)),
        "maxMarks": entry.get("maxMarks", 100),
        "breakdown": entry.get("breakdown") or [],
        "rubric": entry.get("rubric") or [],
        "scriptPages": entry.get("scriptPages") or [],
        "overallConfidence": entry.get("overallConfidence"),
        "confidenceLevel": entry.get("confidenceLevel"),
        "definitelyNeedsHumanRevision": entry.get("definitelyNeedsHumanRevision"),
        "humanRevisionWarnings": entry.get("humanRevisionWarnings") or [],
        "overallFeedback": entry.get("overallFeedback") or "",
        "studentSummary": entry.get("studentSummary") or "",
        "reportNarrative": entry.get("reportNarrative") or "",
        "engine": entry.get("engine") or "GradeForge",
        "warnings": entry.get("warnings") or [],
        "audit": audit_payload,
    }
    return export_report(
        {
            "result": result_dict,
            "format": fmt,
            "pdfFormat": pdf_format,
            "studentName": student_name,
            "paperTitle": paper_title,
            "reportLanguage": report_language,
        }
    )


@app.delete("/api/history/{history_id}")
def delete_history_entry(history_id: str) -> dict[str, bool]:
    deleted = history_store.delete(history_id)
    if deleted:
        rows = review_store.read()
        remaining = [row for row in rows if row.get("historyId") != history_id]
        if len(remaining) != len(rows):
            review_store.write(remaining)
    return {"deleted": deleted}


@app.delete("/api/history")
def clear_history() -> dict[str, bool]:
    history_store.clear()
    review_store.clear()
    return {"cleared": True}


@app.post("/api/history")
def add_history(body: dict[str, Any] = Body(...)) -> list[dict[str, Any]]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="History entry must be an object.")
    history_store.prepend(body, prefix="history", limit=HISTORY_LIMIT)
    return history_store.read()


@app.post("/api/export-report")
def export_report(body: dict[str, Any] = Body(...)) -> Response:
    result = body.get("result") if isinstance(body.get("result"), dict) else body
    if "totalAwarded" not in result and "awardedMarks" in result:
        result = {**result, "totalAwarded": result.get("awardedMarks")}
    student_name = str(body.get("studentName") or result.get("studentName") or "Student")
    paper_title = str(body.get("paperTitle") or result.get("paperTitle") or result.get("subject") or "Assessment")
    report_language = str(body.get("reportLanguage") or "auto")
    fmt = str(body.get("format") or "docx").strip().lower()
    pdf_format = str(body.get("pdfFormat") or "annotated").strip().lower()
    if fmt == "pdf":
        suffix_label = f"{paper_title}_Transcript" if pdf_format == "official_transcript" else paper_title
        fname = safe_export_filename(student_name, suffix_label, "pdf")
        pdf_bytes = build_pdf_report(
            result,
            student_name=student_name,
            paper_title=paper_title,
            report_language=report_language,
            pdf_format=pdf_format,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )
    if fmt == "html":
        fname = safe_export_filename(student_name, paper_title, "html")
        html_str = build_report_html(
            result,
            student_name=student_name,
            paper_title=paper_title,
            report_language=report_language,
        )
        return Response(
            content=html_str.encode("utf-8"),
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )
    fname = safe_export_filename(student_name, paper_title, "docx")
    report = build_docx_report(
        result,
        student_name=student_name,
        paper_title=paper_title,
        report_language=report_language,
    )
    return Response(
        content=report,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@app.post("/api/export-report-pdf")
def export_report_pdf(body: dict[str, Any] = Body(...)) -> Response:
    body = dict(body or {})
    body["format"] = "pdf"
    return export_report(body)


@app.post("/api/batch-mark")
async def batch_mark(
    studentPapers: list[UploadFile] = File(...),
    markScheme: Optional[list[UploadFile]] = File(default=None),
    questionPaper: Optional[list[UploadFile]] = File(default=None),
    markerSpecs: Optional[list[UploadFile]] = File(default=None),
    subject: str = Form("General"),
    paperTitle: str = Form("Class Assessment"),
    maxMarks: str | float = Form("auto"),
    model: str = Form("api"),
    reportLanguage: str = Form("auto"),
    manualFeedback: str = Form(""),
    precisionOptions: str = Form(""),
) -> dict[str, str]:
    parsed_max_marks, max_marks_auto = _parse_max_marks_and_auto(maxMarks)
    student_uploads = await _read_uploads(studentPapers, "student_paper")
    mark_scheme_uploads = await _read_uploads(markScheme, "mark_scheme")
    question_paper_uploads = await _read_uploads(questionPaper, "question_paper")
    marker_spec_uploads = await _read_uploads(markerSpecs, "marker_specs")
    if not student_uploads:
        raise HTTPException(status_code=400, detail="Upload student files or a class ZIP archive.")

    precision = _parse_precision_json(precisionOptions)
    job_id = new_id("batchjob")
    _set_job(job_id, jobType="batch_mark", status="processing", paperTitle=paperTitle, subject=subject, stage="Queued class batch marking.")
    try:
        EXECUTOR.submit(
            _run_batch_job,
            job_id,
            student_uploads,
            mark_scheme_uploads,
            question_paper_uploads,
            marker_spec_uploads,
            subject,
            paperTitle,
            parsed_max_marks,
            model,
            manualFeedback,
            reportLanguage,
            precision,
            max_marks_auto,
        )
    except RuntimeError as exc:
        _mark_job_failed(job_id, build_error_payload(exc))
        raise HTTPException(status_code=503, detail="The marking engine is restarting. Please try again in a moment.") from exc
    return {"jobId": job_id}


@app.post("/api/batch-mark-sync")
async def batch_mark_sync(
    studentPapers: list[UploadFile] = File(...),
    markScheme: Optional[list[UploadFile]] = File(default=None),
    questionPaper: Optional[list[UploadFile]] = File(default=None),
    markerSpecs: Optional[list[UploadFile]] = File(default=None),
    subject: str = Form("General"),
    paperTitle: str = Form("Class Assessment"),
    maxMarks: str | float = Form("auto"),
    model: str = Form("api"),
    reportLanguage: str = Form("auto"),
    manualFeedback: str = Form(""),
    precisionOptions: str = Form(""),
) -> dict[str, Any]:
    parsed_max_marks, max_marks_auto = _parse_max_marks_and_auto(maxMarks)
    student_uploads = await _read_uploads(studentPapers, "student_paper")
    mark_scheme_uploads = await _read_uploads(markScheme, "mark_scheme")
    question_paper_uploads = await _read_uploads(questionPaper, "question_paper")
    marker_spec_uploads = await _read_uploads(markerSpecs, "marker_specs")
    if not student_uploads:
        raise HTTPException(status_code=400, detail="Upload student files or a class ZIP archive.")
    precision = _parse_precision_json(precisionOptions)
    try:
        batch_result = run_batch_marking(
            student_uploads=student_uploads,
            mark_scheme_uploads=mark_scheme_uploads,
            marker_specs_uploads=marker_spec_uploads,
            question_paper_uploads=question_paper_uploads,
            subject=subject,
            paper_title=paperTitle,
            max_marks=parsed_max_marks,
            max_marks_auto=max_marks_auto,
            model=model,
            manual_feedback=manualFeedback,
            report_language=reportLanguage,
            precision_options=precision,
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(format_exception_message(exc))) from exc
    return _model_to_dict(batch_result)


@app.post("/api/batch-export/csv")
def batch_export_csv(body: dict[str, Any] = Body(...)) -> Response:
    batch = body.get("batch") if isinstance(body.get("batch"), dict) else body
    csv_bytes = build_batch_csv(batch)
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="GradeForge_Class_Summary.csv"'},
    )


@app.post("/api/batch-export/zip")
def batch_export_zip(body: dict[str, Any] = Body(...)) -> Response:
    batch = body.get("batch") if isinstance(body.get("batch"), dict) else body
    fmt = str(body.get("format") or "both")
    lang = str(body.get("reportLanguage") or "auto")
    zip_bytes = build_batch_reports_zip(batch, report_format=fmt, report_language=lang)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="GradeForge_Class_Reports.zip"'},
    )


@app.get("/api/samples")
def samples_list() -> list[dict[str, Any]]:
    return list_samples()


@app.get("/api/samples/{sample_id}/download")
def sample_download(sample_id: str) -> Response:
    try:
        zip_bytes = build_sample_zip(sample_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{sample_id}.zip"'},
    )


@app.post("/api/samples/{sample_id}/run")
def sample_run(sample_id: str, body: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    try:
        bundle = get_sample_uploads(sample_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    spec = bundle["spec"]
    opts = body if isinstance(body, dict) else {}
    chosen_model = str(opts.get("model") or "api")
    chosen_lang = str(opts.get("reportLanguage") or spec["reportLanguage"])
    should_save_history = bool(opts.get("saveHistory", True))
    sample_student_name = str(opts.get("studentName") or "Alex Rivera")
    sample_paper_title = str(opts.get("paperTitle") or spec.get("paperTitle") or "Sample Assessment")
    precision = coerce_precision_options(opts.get("precisionOptions") if isinstance(opts.get("precisionOptions"), dict) else None)
    try:
        if spec["mode"] == "batch":
            batch_res = run_batch_marking(
                student_uploads=bundle["students"],
                mark_scheme_uploads=bundle["mark_scheme"],
                marker_specs_uploads=bundle["marker_specs"],
                subject=spec["subject"],
                paper_title=sample_paper_title,
                max_marks=float(spec["maxMarks"]),
                model=chosen_model,
                report_language=chosen_lang,
                precision_options=precision,
                save_history=should_save_history,
            )
            return {"mode": "batch", "batch": _model_to_dict(batch_res)}

        output = run_marking_workflow(
            uploads=[*bundle["students"], *bundle["mark_scheme"], *bundle["marker_specs"]],
            subject=spec["subject"],
            student_name=sample_student_name,
            paper_title=sample_paper_title,
            max_marks=float(spec["maxMarks"]),
            expected_total_score=None,
            model=chosen_model,
            report_language=chosen_lang,
            precision_options=precision,
            save_history=should_save_history,
        )
        return {"mode": "single", "result": _model_to_dict(output.result)}
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(format_exception_message(exc))) from exc


@app.get("/api/update-check")
def update_check() -> dict[str, Any]:
    return check_for_updates()


@app.get("/api/page-assets/{session_id}/{file_name}", include_in_schema=False)
def get_page_asset(session_id: str, file_name: str) -> FileResponse:
    base_root = PAGE_ASSETS_DIR.resolve()
    target = (base_root / session_id / file_name).resolve()
    if not (target.exists() and target.is_file() and base_root in target.parents):
        raise HTTPException(status_code=404, detail="Page asset not found.")
    media = "image/png" if target.suffix.lower() == ".png" else "image/jpeg"
    return FileResponse(target, media_type=media, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/logs", response_class=PlainTextResponse)
def logs() -> str:
    return read_log_tail()


@app.post("/api/client-errors")
def client_error_report_endpoint(body: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    payload = body if isinstance(body, dict) else {}
    message = str(payload.get("message") or "").strip()[:500]
    source = str(payload.get("source") or "").strip()[:200]
    stack = str(payload.get("stack") or "").strip()[:2000]
    version = str(payload.get("version") or "").strip()[:20]
    now = time.monotonic()
    with _CLIENT_ERROR_LOCK:
        while _CLIENT_ERROR_TIMESTAMPS and (now - _CLIENT_ERROR_TIMESTAMPS[0]) > _CLIENT_ERROR_WINDOW_SEC:
            _CLIENT_ERROR_TIMESTAMPS.popleft()
        if len(_CLIENT_ERROR_TIMESTAMPS) >= _CLIENT_ERROR_MAX_PER_WINDOW:
            return {"ok": True, "logged": False}
        _CLIENT_ERROR_TIMESTAMPS.append(now)
    ver_tag = f" v{version}" if version else ""
    src_part = f" @ {source}" if source else ""
    line = f"[ui{ver_tag}] {message or 'Unknown client error'}{src_part}"
    if stack:
        line = f"{line}\n{stack}"
    log(line.rstrip(), "WARN")
    return {"ok": True, "logged": True}


@app.get("/LICENSE", include_in_schema=False)
def license_file() -> FileResponse:
    return FileResponse(ROOT_DIR / "LICENSE", media_type="text/plain")


_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
}


def _vault_ui_response(rel_path: str) -> Optional[Response]:
    vault = sys.modules.get("_gf_vault")
    if vault is None or not hasattr(vault, "get_ui_asset"):
        return None
    hit = vault.get_ui_asset(rel_path)
    if not hit:
        return None
    raw_bytes, media_type = hit
    return Response(content=raw_bytes, media_type=media_type, headers=_NO_CACHE_HEADERS)


@app.get("/", include_in_schema=False)
def index() -> Response:
    sealed = _vault_ui_response("index.html")
    if sealed is not None:
        return sealed
    return FileResponse(UI_DIR / "index.html", headers=_NO_CACHE_HEADERS)


@app.get("/{path:path}", include_in_schema=False)
def static_files(path: str) -> Response:
    if path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API route not found.")
    clean_rel = path.lstrip("/")
    target = (UI_DIR / path).resolve()
    ui_root = UI_DIR.resolve()
    if target.exists() and target.is_file() and (target == ui_root or ui_root in target.parents):
        headers = {"Cache-Control": "public, max-age=3600"} if path.startswith(("assets/sf/", "vendor/")) else _NO_CACHE_HEADERS
        return FileResponse(target, headers=headers)
    sealed_asset = _vault_ui_response(clean_rel)
    if sealed_asset is not None:
        return sealed_asset
    sealed_index = _vault_ui_response("index.html")
    if sealed_index is not None:
        return sealed_index
    return FileResponse(UI_DIR / "index.html", headers=_NO_CACHE_HEADERS)


async def _read_upload(file: UploadFile, role: str) -> UploadedDocument:
    limit = int(MAX_UPLOAD_MB * 1024 * 1024)
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"{file.filename or role} is larger than {MAX_UPLOAD_MB} MB; limit is {MAX_UPLOAD_MB} MB.",
            )
        chunks.append(chunk)
    if total == 0:
        raise HTTPException(status_code=400, detail=f"{file.filename or role} is empty.")
    data = b"".join(chunks)
    return UploadedDocument(
        role=role,
        file_name=file.filename or role,
        content_type=file.content_type or "application/octet-stream",
        data=data,
    )


async def _read_uploads(files: Optional[list[UploadFile]], role: str) -> list[UploadedDocument]:
    if not isinstance(files, list):
        return []
    uploads: list[UploadedDocument] = []
    for file in files:
        if file is None or not file.filename:
            continue
        uploads.append(await _read_upload(file, role))
    return uploads


def _infer_stage_progress(stage: str, prev_progress: int = 0) -> int:
    s = str(stage or "").lower()
    inferred = prev_progress
    if "queued" in s or "starting" in s:
        inferred = 6
    elif "extracting shared mark scheme" in s:
        inferred = 12
    elif "batch marking student" in s:
        m = re.search(r"student\s+(\d+)\s*/\s*(\d+)", s)
        if m:
            idx, total = int(m.group(1)), max(1, int(m.group(2)))
            inferred = 14 + int(((idx - 0.5) / total) * 82)
        else:
            inferred = max(prev_progress, 25)
    elif "extracting text" in s:
        inferred = 14
    elif "rendering scanned pages" in s or "word coordinates" in s:
        inferred = 25
    elif "synthesizing autonomous mark scheme" in s:
        inferred = 30
    elif "rag marking rules" in s or "retrieving" in s:
        inferred = 33
    elif "running chatgpt" in s or "high-precision marking" in s:
        inferred = 38
    elif "pass 1 examiner grading" in s:
        m = re.search(r"\((\d+)\s*/\s*(\d+)", s)
        if m:
            idx, total = int(m.group(1)), max(1, int(m.group(2)))
            inferred = 40 + int(((idx - 1) / total) * 38)
        else:
            inferred = 44
    elif "completed pass 1" in s:
        m = re.search(r"\((\d+)\s*/\s*(\d+)\)", s)
        if m:
            idx, total = int(m.group(1)), max(1, int(m.group(2)))
            inferred = 40 + int((idx / total) * 40)
        else:
            inferred = 78
    elif "pass 2" in s or "moderator" in s:
        inferred = 86
    elif "aligning answer segments" in s:
        inferred = 93
    elif "saving marking session" in s:
        inferred = 97
    elif "completed" in s:
        inferred = 100
    return max(prev_progress, min(99, inferred))


def _safe_progress(job_id: str):
    def _cb(stage: str) -> None:
        try:
            _set_job(job_id, status="processing", stage=stage)
        except Exception as exc:
            log(f"Progress update for job {job_id} skipped: {exc}", "WARN")

    return _cb


def _mark_job_failed(job_id: str, payload: dict[str, Any]) -> None:
    try:
        _set_job(job_id, status="error", stage="Failed.", **payload)
    except Exception as persist_exc:
        log(f"Could not persist failure for job {job_id}: {persist_exc}", "ERROR")
        with JOBS_LOCK:
            JOBS[job_id] = {**(JOBS.get(job_id) or {"id": job_id}), "status": "error", "stage": "Failed.", **payload}


def _run_marking_job(
    job_id: str,
    uploads: list[UploadedDocument],
    teacher_uploads: list[UploadedDocument],
    subject: str,
    student_name: str,
    paper_title: str,
    max_marks: float,
    expected_total_score: Optional[float],
    model: str,
    manual_feedback: str,
    report_language: str,
    precision_options: PrecisionOptions,
    max_marks_auto: bool = False,
) -> None:
    try:
        _set_job(job_id, status="processing", progress=10, stage="Extracting text & decomposing rubric into atomic mark points...")
        result = _run_marking(
            uploads,
            subject,
            max_marks,
            expected_total_score,
            model,
            manual_feedback,
            report_language,
            precision_options=precision_options,
            teacher_uploads=teacher_uploads,
            student_name=student_name,
            paper_title=paper_title,
            progress_callback=_safe_progress(job_id),
            max_marks_auto=max_marks_auto,
        )
        _set_job(job_id, status="completed", progress=100, stage="Completed.", result=_model_to_dict(result))
        log(f"Marking job {job_id} completed with {result.totalAwarded:g}/{result.maxMarks:g} using {result.engine}.")
    except Exception as exc:
        payload = build_error_payload(exc)
        log(
            f"Marking job {job_id} failed [{payload['errorId']} {payload['errorCode']}]: {payload['error']}\n"
            f"{traceback.format_exc().rstrip()}",
            "ERROR",
        )
        _mark_job_failed(job_id, payload)


def _run_marking(
    uploads: list[UploadedDocument],
    subject: str,
    max_marks: float,
    expected_total_score: Optional[float],
    model: str,
    manual_feedback: str = "",
    report_language: str = "auto",
    precision_options: Optional[PrecisionOptions] = None,
    teacher_uploads: Optional[list[UploadedDocument]] = None,
    student_name: str = "Student",
    paper_title: str = "Assessment",
    progress_callback: Optional[Any] = None,
    max_marks_auto: bool = False,
):
    output = run_marking_workflow(
        uploads=uploads,
        max_marks=max_marks,
        max_marks_auto=max_marks_auto,
        expected_total_score=expected_total_score,
        subject=subject,
        student_name=student_name,
        paper_title=paper_title,
        model=model,
        manual_feedback=manual_feedback,
        report_language=report_language,
        precision_options=precision_options,
        teacher_uploads=teacher_uploads,
        progress_callback=progress_callback,
    )
    return output.result


def _run_batch_job(
    job_id: str,
    student_uploads: list[UploadedDocument],
    mark_scheme_uploads: list[UploadedDocument],
    question_paper_uploads: list[UploadedDocument],
    marker_spec_uploads: list[UploadedDocument],
    subject: str,
    paper_title: str,
    max_marks: float,
    model: str,
    manual_feedback: str,
    report_language: str,
    precision_options: PrecisionOptions,
    max_marks_auto: bool = False,
) -> None:
    try:
        _set_job(job_id, status="processing", progress=8, paperTitle=paper_title, subject=subject, stage="Starting class batch marking...")
        batch_result = run_batch_marking(
            student_uploads=student_uploads,
            mark_scheme_uploads=mark_scheme_uploads,
            marker_specs_uploads=marker_spec_uploads,
            question_paper_uploads=question_paper_uploads,
            subject=subject,
            paper_title=paper_title,
            max_marks=max_marks,
            max_marks_auto=max_marks_auto,
            model=model,
            manual_feedback=manual_feedback,
            report_language=report_language,
            precision_options=precision_options,
            progress_callback=_safe_progress(job_id),
        )
        _set_job(job_id, status="completed", progress=100, stage="Completed.", batch=_model_to_dict(batch_result))
        log(
            f"Batch job {job_id} completed: {batch_result.summary.completedCount}/{batch_result.summary.studentCount} "
            f"student(s), mean={batch_result.summary.meanMarks:g}/{batch_result.summary.maxMarks:g}."
        )
    except Exception as exc:
        payload = build_error_payload(exc)
        log(
            f"Batch job {job_id} failed [{payload['errorId']} {payload['errorCode']}]: {payload['error']}\n"
            f"{traceback.format_exc().rstrip()}",
            "ERROR",
        )
        _mark_job_failed(job_id, payload)


def _format_job_error(exc: BaseException) -> str:
    return format_exception_message(exc)


def _set_job(job_id: str, **updates: Any) -> None:
    with JOBS_LOCK:
        existing = JOBS.get(job_id) or get_job_state(job_id) or {"id": job_id, "progress": 0}
        row = dict(existing)
        prev_prog = int(row.get("progress") or 0)
        row.update(updates)
        if "progress" not in updates:
            if row.get("status") == "completed":
                row["progress"] = 100
            elif row.get("status") == "processing" and "stage" in updates:
                row["progress"] = _infer_stage_progress(str(updates.get("stage") or ""), prev_prog)
        persisted = save_job_state(job_id, row, max_stored_jobs=MAX_STORED_JOBS)
        JOBS[job_id] = persisted
        if len(JOBS) > MAX_STORED_JOBS:
            removable = [
                existing_id
                for existing_id, existing_job in JOBS.items()
                if existing_id != job_id and existing_job.get("status") != "processing"
            ]
            for stale_id in removable[: len(JOBS) - MAX_STORED_JOBS]:
                JOBS.pop(stale_id, None)


def _parse_precision_json(raw: str) -> PrecisionOptions:
    if not raw or not raw.strip():
        return PrecisionOptions()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return coerce_precision_options(parsed)
    except Exception:
        log("Ignored malformed precisionOptions JSON; using defaults.", "WARN")
    return PrecisionOptions()


def _parse_max_marks_and_auto(value: Any) -> tuple[float, bool]:
    if value is None:
        return 100.0, True
    if isinstance(value, (int, float)):
        numeric = float(value)
        auto_flag = False
    else:
        cleaned = str(value).strip()
        if not cleaned or cleaned.lower() == "auto":
            return 100.0, True
        try:
            numeric = float(cleaned)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Max marks must be a valid positive number.") from exc
        auto_flag = False
    if numeric <= 0:
        raise HTTPException(status_code=400, detail="Max marks must be greater than zero.")
    return numeric, auto_flag


def _parse_max_marks(value: Any) -> float:
    return _parse_max_marks_and_auto(value)[0]


def _parse_optional_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
