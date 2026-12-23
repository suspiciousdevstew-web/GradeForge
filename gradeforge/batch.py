# GradeForge - local paper marking assistant.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import csv
import io
import math
import mimetypes
import os
import re
import statistics
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from .ai import grade_submission
from .auto_scheme import synthesize_autonomous_mark_scheme
from .config import MAX_UPLOAD_MB
from .extraction import (
    UploadedDocument,
    combine_documents,
    extract_many,
)
from .heuristics import extract_heuristics_from_text
from .logging_utils import log
from .ocr_enhance import extract_domain_ocr_vocabulary
from .precision import coerce_precision_options, enrich_rubric_for_precision
from .reports import build_docx_report, build_pdf_report, build_report_html
from .rubric import parse_rubric
from .schemas import (
    BatchMarkingResult,
    BatchMarkingSummary,
    BatchPointStat,
    BatchQuestionStat,
    BatchStudentItem,
    PrecisionOptions,
)
from .storage import HISTORY_LIMIT, heuristics_store, history_store, new_id, utc_now
from .utils import emit_progress, env_int, grade_band_for_percentage, model_to_dict, round_half
from .workflow import (
    StudentScript,
    align_result_to_script,
    build_history_payload,
    extract_question_paper_visual_context,
    extract_student_script,
    refresh_marking_confidence,
    store_new_rules,
)


SUPPORTED_STUDENT_SUFFIXES = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
    ".docx",
    ".txt",
    ".md",
    ".tex",
}

PAGE_SUFFIX_RE = re.compile(r"(?i)[_\-\s]+(?:p(?:age)?\s*\d+|part\s*\d+)$")


def group_student_uploads(uploads: list[UploadedDocument]) -> list[tuple[str, list[UploadedDocument]]]:
    """Expand any ZIP archives and group uploaded files into per-student bundles."""
    grouped: dict[str, list[UploadedDocument]] = {}
    order: list[str] = []

    def _add(student_key: str, doc: UploadedDocument) -> None:
        if student_key not in grouped:
            grouped[student_key] = []
            order.append(student_key)
        grouped[student_key].append(doc)

    for upload in uploads:
        suffix = Path(upload.file_name).suffix.lower()
        if suffix == ".zip" or upload.content_type in {"application/zip", "application/x-zip-compressed"}:
            for student_name, member_doc in _unpack_student_zip(upload.data):
                _add(student_name, member_doc)
            continue
        student_name = _student_name_from_filename(upload.file_name)
        _add(student_name, upload)

    return [(name, grouped[name]) for name in order]


def _unpack_student_zip(data: bytes) -> list[tuple[str, UploadedDocument]]:
    items: list[tuple[str, UploadedDocument]] = []
    max_member_bytes = MAX_UPLOAD_MB * 1024 * 1024
    max_total_bytes = MAX_UPLOAD_MB * 4 * 1024 * 1024
    max_members = 250
    total_unpacked = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in sorted(zf.infolist(), key=lambda entry: entry.filename):
            if info.is_dir():
                continue
            rel_path = Path(info.filename)
            if any(part.startswith(".") or part in {"__MACOSX", ".."} for part in rel_path.parts):
                continue
            if rel_path.suffix.lower() not in SUPPORTED_STUDENT_SUFFIXES:
                continue
            if len(items) >= max_members:
                raise ValueError(f"Class ZIP archive exceeds the {max_members}-file batch safety limit.")
            if info.file_size > max_member_bytes:
                raise ValueError(
                    f"ZIP entry '{rel_path.name}' ({info.file_size / 1024 / 1024:.1f} MB) exceeds the {MAX_UPLOAD_MB} MB per-file limit."
                )
            with zf.open(info, "r") as member_fh:
                raw_bytes = member_fh.read(max_member_bytes + 1)
            if len(raw_bytes) > max_member_bytes:
                raise ValueError(
                    f"ZIP entry '{rel_path.name}' exceeds the {MAX_UPLOAD_MB} MB uncompressed file size limit."
                )
            if not raw_bytes:
                continue
            total_unpacked += len(raw_bytes)
            if total_unpacked > max_total_bytes:
                raise ValueError(
                    f"Class ZIP archive exceeds the {MAX_UPLOAD_MB * 4} MB cumulative uncompressed size limit."
                )
            if len(rel_path.parts) >= 2:
                student_name = _clean_student_label(rel_path.parts[0])
            else:
                student_name = _student_name_from_filename(rel_path.name)
            mime = mimetypes.guess_type(rel_path.name)[0] or "application/octet-stream"
            items.append(
                (
                    student_name,
                    UploadedDocument(
                        role="student_paper",
                        file_name=rel_path.name,
                        content_type=mime,
                        data=raw_bytes,
                    ),
                )
            )
    return items


def _student_name_from_filename(file_name: str) -> str:
    stem = Path(file_name).stem.strip()
    stripped = PAGE_SUFFIX_RE.sub("", stem).strip()
    return _clean_student_label(stripped or stem or "Student")


def _clean_student_label(raw: str) -> str:
    cleaned = re.sub(r"[_\-]+", " ", raw).strip()
    return cleaned or "Student"


def run_batch_marking(
    *,
    student_uploads: list[UploadedDocument],
    mark_scheme_uploads: Optional[list[UploadedDocument]] = None,
    marker_specs_uploads: Optional[list[UploadedDocument]] = None,
    question_paper_uploads: Optional[list[UploadedDocument]] = None,
    subject: str = "General",
    paper_title: str = "Class Assessment",
    max_marks: float = 100.0,
    max_marks_auto: bool = False,
    model: str = "api",
    manual_feedback: str = "",
    report_language: str = "auto",
    precision_options: Optional[PrecisionOptions | dict[str, Any]] = None,
    save_history: bool = True,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> BatchMarkingResult:
    """Mark an entire class of student submissions against a shared or autonomously synthesized mark scheme."""
    precision = coerce_precision_options(precision_options)
    groups = group_student_uploads(student_uploads)
    if not groups:
        raise RuntimeError("No readable student files were found in the batch upload.")

    ms_uploads = list(mark_scheme_uploads or [])
    qp_uploads = list(question_paper_uploads or [])
    emit_progress(progress_callback, "Extracting shared mark scheme, question paper, and specifications...")
    shared_docs = extract_many([*ms_uploads, *(marker_specs_uploads or []), *qp_uploads])
    mark_scheme_doc = combine_documents(shared_docs, "mark_scheme", "Mark scheme")
    marker_specs_doc = combine_documents(shared_docs, "marker_specs", "Marker specifications")
    question_paper_doc = combine_documents(shared_docs, "question_paper", "Question paper")

    if manual_feedback.strip():
        stored_rule_count = store_new_rules(
            extract_heuristics_from_text(teacher_text=manual_feedback, subject=subject, source="manual")
        )
    else:
        stored_rule_count = 0
    if marker_specs_doc and marker_specs_doc.text:
        stored_rule_count += store_new_rules(
            extract_heuristics_from_text(teacher_text=marker_specs_doc.text, subject=subject, source="marker_specification")
        )
    heuristics = heuristics_store.read()

    shared_ocr_vocabulary = extract_domain_ocr_vocabulary(
        mark_scheme_doc.text if mark_scheme_doc else "",
        question_paper_doc.text if question_paper_doc else "",
        marker_specs_doc.text if marker_specs_doc else "",
        manual_feedback,
    )

    pre_extracted_scripts: dict[int, StudentScript] = {}
    effective_max_marks = max_marks
    mark_scheme_source = "uploaded"
    total_marks_source = "mark_scheme"
    synthesis_warnings: list[str] = []

    if mark_scheme_doc is not None:
        shared_rubric = enrich_rubric_for_precision(
            parse_rubric(mark_scheme_doc.text, max_marks),
            question_paper_text=question_paper_doc.text if question_paper_doc else "",
            mark_scheme_text=mark_scheme_doc.text,
            requested_max_marks=max_marks,
            reference_graphics=getattr(mark_scheme_doc, "referenceGraphics", None) or None,
        )
    else:
        # Synthesize one shared autonomous mark scheme before grading any student scripts.
        first_student_files = groups[0][1]
        first_script = extract_student_script(
            first_student_files,
            precision=precision,
            question_paper_uploads=qp_uploads,
            ocr_vocabulary=shared_ocr_vocabulary,
        )
        pre_extracted_scripts[1] = first_script
        qp_spatial, qp_images = extract_question_paper_visual_context(qp_uploads, precision=precision)
        has_qp_text = bool(question_paper_doc and question_paper_doc.text.strip())
        emit_progress(progress_callback, "Synthesizing autonomous mark scheme & mark budget...")
        synth = synthesize_autonomous_mark_scheme(
            question_paper_doc=question_paper_doc,
            student_documents=first_script.student_docs,
            spatial_pages=qp_spatial if has_qp_text else (qp_spatial or first_script.spatial_pages),
            page_images=qp_images if has_qp_text else (qp_images or first_script.page_images),
            marker_specs_doc=marker_specs_doc,
            manual_context=manual_feedback,
            exam_board=precision.examBoard,
            subject=subject,
            paper_title=paper_title,
            user_max_marks=max_marks,
            user_max_marks_explicit=(not max_marks_auto),
            model=model,
        )
        mark_scheme_doc = synth.mark_scheme_document
        shared_rubric = synth.rubric
        effective_max_marks = synth.resolved_max_marks
        mark_scheme_source = synth.mark_scheme_source
        total_marks_source = synth.total_marks_source
        synthesis_warnings = list(synth.warnings)

    total_students = len(groups)
    # GRADEFORGE_BATCH_WORKERS (1-4) wins when set; otherwise Gemini runs serially (tight per-minute quotas) and
    # other providers use 2 parallel students.
    if os.environ.get("GRADEFORGE_BATCH_WORKERS", "").strip():
        workers = max(1, min(4, env_int("GRADEFORGE_BATCH_WORKERS", 2)))
    else:
        try:
            from .api_config import load_api_config
            is_gemini_batch = str(model or "").startswith("gemini:") or (
                str(load_api_config().get("provider") or "").lower() == "gemini"
            )
        except Exception:
            is_gemini_batch = False
        workers = 1 if is_gemini_batch else 2

    def _grade_one(entry: tuple[int, tuple[str, list[UploadedDocument]]]) -> BatchStudentItem:
        index, (student_name, files) = entry
        emit_progress(
            progress_callback,
            f"Batch marking student {index}/{total_students}: {student_name} ({len(files)} file(s))...",
        )
        student_id = f"student_{index:03d}"
        file_names = [f.file_name for f in files]
        try:
            script = pre_extracted_scripts.get(index)
            if script is None:
                script = extract_student_script(
                    files,
                    precision=precision,
                    question_paper_uploads=qp_uploads,
                    ocr_vocabulary=shared_ocr_vocabulary,
                )
            result = grade_submission(
                student_documents=script.student_docs,
                mark_scheme_document=mark_scheme_doc,
                marker_specs_document=marker_specs_doc,
                question_paper_document=question_paper_doc,
                student_page_images=script.page_images,
                student_pages_meta=script.pages_meta,
                precomputed_rubric=[item.model_copy(deep=True) for item in shared_rubric],
                max_marks=effective_max_marks,
                expected_total_score=None,
                subject=subject,
                heuristics=heuristics,
                preferred_model=model,
                manual_context=manual_feedback,
                report_language=report_language,
                precision_options=precision,
                progress_callback=None,
            )
            align_result_to_script(result, script, precision=precision, subject=subject)
            result.audit["markSchemeSource"] = mark_scheme_source
            result.audit["totalMarksSource"] = total_marks_source
            if synthesis_warnings:
                result.warnings.extend(synthesis_warnings)
            refresh_marking_confidence(result, report_language=report_language)
            pct = round((result.totalAwarded / result.maxMarks * 100.0) if result.maxMarks > 0 else 0.0, 1)
            band = grade_band_for_percentage(pct)
            result.audit["studentName"] = student_name
            result.audit["paperTitle"] = paper_title
            result.audit["storedRagRuleCount"] = stored_rule_count
            if save_history:
                saved_entry = history_store.prepend(
                    build_history_payload(
                        result=result,
                        subject=subject,
                        student_name=student_name,
                        paper_title=paper_title,
                        expected_total_score=None,
                        manual_feedback=manual_feedback,
                        report_language=report_language,
                    ),
                    prefix="history",
                    limit=HISTORY_LIMIT,
                )
                result.audit["historyId"] = saved_entry.get("id")
            return BatchStudentItem(
                studentId=student_id,
                studentName=student_name,
                fileNames=file_names,
                totalAwarded=result.totalAwarded,
                maxMarks=result.maxMarks,
                percentage=pct,
                gradeBand=band,
                needsReview=result.needsReview,
                status="completed",
                result=result,
            )
        except Exception as exc:
            log(f"Batch marking failed for {student_name}: {exc}", "ERROR")
            return BatchStudentItem(
                studentId=student_id,
                studentName=student_name,
                fileNames=file_names,
                maxMarks=max_marks,
                status="error",
                error=str(exc),
            )

    indexed_groups = list(enumerate(groups, start=1))
    if workers > 1 and total_students > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            students = list(pool.map(_grade_one, indexed_groups))
    else:
        students = [_grade_one(item) for item in indexed_groups]

    engine_used = next((s.result.engine for s in students if s.result is not None and s.result.engine), "")
    resolved_batch_max = next((float(s.result.maxMarks) for s in students if s.result is not None and s.result.maxMarks > 0), max_marks)

    summary = compute_batch_summary(students, max_marks=resolved_batch_max)
    return BatchMarkingResult(
        batchId=new_id("batch"),
        subject=subject,
        paperTitle=paper_title,
        engine=engine_used or model,
        summary=summary,
        students=students,
        createdAt=utc_now(),
    )


def compute_batch_summary(students: list[BatchStudentItem], *, max_marks: float) -> BatchMarkingSummary:
    completed = [s for s in students if s.status == "completed" and s.result is not None]
    scores = [float(s.totalAwarded) for s in completed]
    if not scores:
        return BatchMarkingSummary(
            studentCount=len(students),
            completedCount=0,
            errorCount=len(students),
            maxMarks=max_marks,
        )

    mean_m = round(statistics.mean(scores), 2)
    median_m = round(statistics.median(scores), 2)
    min_m = round_half(min(scores))
    max_m = round_half(max(scores))
    std_m = round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0
    mean_pct = round((mean_m / max_marks * 100.0) if max_marks > 0 else 0.0, 1)
    pass_count = sum(1 for s in completed if s.percentage >= 50.0)
    pass_rate = round(pass_count / len(completed) * 100.0, 1)

    q_order: list[str] = []
    q_max: dict[str, float] = {}
    q_scores: dict[str, list[float]] = {}
    point_scores: dict[tuple[str, str], list[float]] = {}
    point_meta: dict[tuple[str, str], tuple[str, str, float]] = {}
    for s in completed:
        assert s.result is not None
        for b in s.result.breakdown:
            q = b.questionNumber
            if q not in q_scores:
                q_order.append(q)
                q_scores[q] = []
                q_max[q] = float(b.maxQuestionMarks)
            q_scores[q].append(float(b.marks))
            for pt in b.pointLedger:
                key = (q, str(pt.pointId or pt.markCode or "P"))
                point_scores.setdefault(key, []).append(float(pt.awardedMarks))
                point_meta[key] = (str(pt.markCode or ""), str(pt.requirement or ""), max(0.5, float(pt.maxMarks or 1.0)))

    q_stats: list[BatchQuestionStat] = []
    for q in q_order:
        vals = q_scores[q]
        mx = max(0.5, q_max[q])
        avg_q = round(statistics.mean(vals), 2)
        avg_pct = round(avg_q / mx * 100.0, 1)
        q_stats.append(
            BatchQuestionStat(
                questionNumber=q,
                maxQuestionMarks=q_max[q],
                meanMarks=avg_q,
                averagePercentage=avg_pct,
                fullMarksCount=sum(1 for v in vals if v >= q_max[q] - 1e-6),
                zeroMarksCount=sum(1 for v in vals if v <= 1e-6),
            )
        )

    hardest = min(q_stats, key=lambda item: item.averagePercentage).questionNumber if q_stats else ""
    easiest = max(q_stats, key=lambda item: item.averagePercentage).questionNumber if q_stats else ""
    point_stats = []
    for (question_number, point_id), values in point_scores.items():
        mark_code, requirement, point_max = point_meta[(question_number, point_id)]
        point_stats.append(
            BatchPointStat(
                questionNumber=question_number,
                pointId=point_id,
                markCode=mark_code,
                requirement=requirement,
                attempts=len(values),
                missedCount=sum(1 for value in values if value < point_max - 1e-6),
                averagePercentage=round(statistics.mean(values) / point_max * 100.0, 1),
            )
        )
    point_stats.sort(key=lambda item: (-item.missedCount, item.averagePercentage, item.questionNumber, item.pointId))

    return BatchMarkingSummary(
        studentCount=len(students),
        completedCount=len(completed),
        errorCount=len(students) - len(completed),
        maxMarks=max_marks,
        meanMarks=mean_m,
        medianMarks=median_m,
        minMarks=min_m,
        maxAwarded=max_m,
        stdDevMarks=std_m,
        meanPercentage=mean_pct,
        passRate=pass_rate,
        hardestQuestion=f"Q{hardest}" if hardest else "",
        easiestQuestion=f"Q{easiest}" if easiest else "",
        questionStats=q_stats,
        pointStats=point_stats[:20],
    )


_NUMERIC_CSV_CELL_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?%?$")


def _sanitize_csv_cell(value: Any) -> str:
    """Escape formula-triggering leading characters while keeping plain numeric strings unquoted."""
    s = "" if value is None else str(value)
    if not s:
        return ""
    stripped = s.lstrip(" \t\r\n")
    if stripped and stripped[0] in {"=", "+", "-", "@"} and not _NUMERIC_CSV_CELL_RE.fullmatch(stripped):
        return f"'{s}"
    if s[0] in {"\t", "\r"}:
        return f"'{s}"
    return s


def build_batch_csv(batch: dict[str, Any] | BatchMarkingResult) -> bytes:
    data = model_to_dict(batch)
    students = data.get("students") or []
    summary = data.get("summary") or {}
    q_stats = summary.get("questionStats") or []
    q_numbers = [str(qs.get("questionNumber")) for qs in q_stats]

    buf = io.StringIO()
    writer = csv.writer(buf)
    header = [
        _sanitize_csv_cell(h)
        for h in [
            "Student ID",
            "Student Name",
            "Files",
            "Status",
            "Awarded Marks",
            "Max Marks",
            "Percentage (%)",
            "Grade Band",
            *[f"Q{q} (/{_fmt_num(next((qs.get('maxQuestionMarks') for qs in q_stats if str(qs.get('questionNumber')) == q), 0))})" for q in q_numbers],
            "Needs Review",
            "Overall Feedback",
        ]
    ]
    writer.writerow(header)

    for student in students:
        res = student.get("result") or {}
        by_q = {str(b.get("questionNumber")): b.get("marks", "") for b in (res.get("breakdown") or [])}
        writer.writerow(
            [
                _sanitize_csv_cell(student.get("studentId", "")),
                _sanitize_csv_cell(student.get("studentName", "")),
                _sanitize_csv_cell("; ".join(student.get("fileNames") or [])),
                _sanitize_csv_cell(student.get("status", "")),
                _fmt_num(student.get("totalAwarded", 0)),
                _fmt_num(student.get("maxMarks", 0)),
                _fmt_num(student.get("percentage", 0)),
                _sanitize_csv_cell(student.get("gradeBand", "")),
                *[_fmt_num(by_q[q]) if q in by_q else "" for q in q_numbers],
                "Yes" if student.get("needsReview", True) else "No",
                _sanitize_csv_cell(student.get("error") or res.get("studentSummary") or res.get("overallFeedback") or ""),
            ]
        )

    if summary.get("completedCount", 0) > 0:
        writer.writerow([])
        writer.writerow(
            [
                "SUMMARY",
                _sanitize_csv_cell(f"Mean (n={summary.get('completedCount')})"),
                _sanitize_csv_cell(f"Median={_fmt_num(summary.get('medianMarks'))}, SD={_fmt_num(summary.get('stdDevMarks'))}"),
                _sanitize_csv_cell(f"Pass rate={_fmt_num(summary.get('passRate'))}%"),
                _fmt_num(summary.get("meanMarks", 0)),
                _fmt_num(summary.get("maxMarks", 0)),
                _fmt_num(summary.get("meanPercentage", 0)),
                "",
                *[_fmt_num(qs.get("meanMarks", 0)) for qs in q_stats],
                "",
                _sanitize_csv_cell(f"Hardest: {summary.get('hardestQuestion') or '-'}, Easiest: {summary.get('easiestQuestion') or '-'}"),
            ]
        )

    # Prepend UTF-8 BOM so Microsoft Excel opens CJK/Unicode columns cleanly
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def build_batch_reports_zip(
    batch: dict[str, Any] | BatchMarkingResult,
    *,
    report_format: str = "both",
    report_language: str = "auto",
) -> bytes:
    """Create a ZIP containing Class_Summary.csv plus each student's Word/PDF report."""
    data = model_to_dict(batch)
    paper_title = str(data.get("paperTitle") or data.get("subject") or "Class Assessment")
    fmt = (report_format or "both").strip().lower()
    include_docx = fmt in {"both", "all", "docx", "word"}
    include_pdf = fmt in {"both", "all", "pdf"}
    include_html = fmt in {"all", "html"}

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Class_Summary.csv", build_batch_csv(data))
        for student in data.get("students") or []:
            res = student.get("result")
            if student.get("status") != "completed" or not isinstance(res, dict):
                continue
            name = str(student.get("studentName") or student.get("studentId") or "Student")
            safe_slug = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", name).strip("_") or "Student"
            sid = str(student.get("studentId") or "")
            prefix = f"reports/{sid}_{safe_slug}" if sid else f"reports/{safe_slug}"
            if include_docx:
                zf.writestr(
                    f"{prefix}.docx",
                    build_docx_report(res, student_name=name, paper_title=paper_title, report_language=report_language),
                )
            if include_pdf:
                zf.writestr(
                    f"{prefix}.pdf",
                    build_pdf_report(res, student_name=name, paper_title=paper_title, report_language=report_language),
                )
            if include_html:
                zf.writestr(
                    f"{prefix}.html",
                    build_report_html(res, student_name=name, paper_title=paper_title, report_language=report_language).encode("utf-8"),
                )
    return buffer.getvalue()


def _fmt_num(val: Any) -> str:
    if val in (None, ""):
        return ""
    try:
        f = float(val)
        if math.isnan(f):
            return ""
        return f"{f:g}"
    except (TypeError, ValueError):
        return str(val)
