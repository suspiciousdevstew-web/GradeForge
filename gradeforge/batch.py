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
from .paper_metadata import resolve_paper_metadata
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

_PAPER_CODE_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])(WFM0[123]|WMA1[1234]|WME0[123]|WST0[123]|WDM11|970[01289]|9231|9618|9609|0580|0620|0625)"
    r"(?:[/_\-\s]+(?:0?[1-6]|[1-6]\d))?(?:[^a-z0-9]|$)"
)
_YEAR_RE = re.compile(r"(?:^|[^0-9])(20\d{2})(?:[^0-9]|$)")
_SESSION_WORD_RE = re.compile(
    r"(?i)(?:^|[^a-z])(jan(?:uary)?|feb(?:ruary)?[_\-\s/]+mar(?:ch)?|feb(?:ruary)?|mar(?:ch)?|may[_\-\s/]+jun(?:e)?|may|jun(?:e)?|oct(?:ober)?[_\-\s/]+nov(?:ember)?|oct(?:ober)?|nov(?:ember)?)(?:[^a-z]|$)"
)
_CAIE_SESSION_RE = re.compile(r"(?i)(?:^|[^a-z0-9])([msw])(\d{2})(?:[^a-z0-9]|$)")
_TOKEN_RE = re.compile(r"[a-z]{4,}")
_MAIN_Q_RE = re.compile(r"(?m)^\s*(?:Q(?:uestion)?\s*)?(\d{1,2})\s*[\.)]")
_PROMPT_LINE_RE = re.compile(
    r"(?i)(?:\[\s*\d+\s*\]|\(\s*\d+\s*(?:marks?|m)?\s*\)|\b(?:find|show|prove|state|calculate|solve|sketch|explain|describe|determine|evaluate|write|hence|given\s+that|figure\s+\d+)\b)"
)
_BOILERPLATE_STOPWORDS = {
    "question", "questions", "marks", "mark", "total", "page", "pages", "leave", "blank",
    "turn", "over", "continued", "answer", "answers", "write", "space", "candidate", "name",
    "paper", "edexcel", "pearson", "cambridge", "international", "mathematics", "pure",
    "further", "mechanics", "statistics", "chemistry", "physics", "biology", "science",
    "script", "completed", "examination", "session", "time", "hours", "minutes", "allow",
    "working", "must", "shown", "give", "exact", "form", "where", "values", "value", "find",
    "show", "that", "with", "from", "this", "which", "your", "does", "also", "then", "into",
}


def _normalize_session_token(text: str) -> str:
    m = _SESSION_WORD_RE.search(text)
    if m:
        raw = m.group(1).lower()
        if raw.startswith("jan"):
            return "jan"
        if raw.startswith(("feb", "mar")):
            return "feb_mar"
        if raw.startswith(("may", "jun")):
            return "may_jun"
        if raw.startswith(("oct", "nov")):
            return "oct_nov"
    cm = _CAIE_SESSION_RE.search(text)
    if cm:
        code = cm.group(1).lower()
        return {"m": "feb_mar", "s": "may_jun", "w": "oct_nov"}.get(code, "")
    return ""


def _extract_assessment_fingerprint(script: StudentScript, files: list[UploadedDocument]) -> dict[str, Any]:
    printed_chunks: list[str] = []
    main_qs: set[int] = set()
    for pg in (getattr(script, "spatial_pages", None) or []):
        if pg.get("isCoverPage"):
            continue
        emq = pg.get("explicitMainQuestion")
        if emq is not None:
            try:
                main_qs.add(int(emq))
            except (TypeError, ValueError):
                pass
        for ln in (pg.get("lines") or []):
            layer = str(ln.get("ocrLayer") or "").lower()
            if ln.get("isPrinted") or layer in {"printed_question", "printed_prompt", "boilerplate"}:
                txt = str(ln.get("text") or "").strip()
                if txt:
                    printed_chunks.append(txt)
        for qz in (pg.get("questionZones") or []):
            stem = str(qz.get("stemText") or qz.get("text") or "").strip()
            if stem:
                printed_chunks.append(stem)

    if not printed_chunks:
        for doc in (getattr(script, "student_docs", None) or []):
            for line in str(getattr(doc, "text", "") or "").splitlines():
                s = line.strip()
                if not s:
                    continue
                mq = _MAIN_Q_RE.match(s)
                if mq:
                    try:
                        main_qs.add(int(mq.group(1)))
                    except (TypeError, ValueError):
                        pass
                if _PROMPT_LINE_RE.search(s) or _PAPER_CODE_RE.search(s):
                    printed_chunks.append(s)
    elif not main_qs:
        for txt in printed_chunks:
            mq = _MAIN_Q_RE.match(txt)
            if mq:
                try:
                    main_qs.add(int(mq.group(1)))
                except (TypeError, ValueError):
                    pass

    fname_text = " ".join(f.file_name for f in files)
    printed_text = "\n".join(printed_chunks)
    meta_text = f"{fname_text}\n{printed_text[:4000]}"

    pm = _PAPER_CODE_RE.search(meta_text)
    paper_code = re.sub(r"[^A-Z0-9]", "", pm.group(1).upper()) if pm else ""

    ym = _YEAR_RE.search(fname_text) or _YEAR_RE.search(printed_text[:4000])
    year = ym.group(1) if ym else ""
    if not year:
        cm = _CAIE_SESSION_RE.search(fname_text)
        if cm:
            year = f"20{cm.group(2)}"

    session = _normalize_session_token(fname_text) or _normalize_session_token(printed_text[:4000])
    tokens = {
        tok for tok in _TOKEN_RE.findall(printed_text.lower())
        if tok not in _BOILERPLATE_STOPWORDS
    }
    return {
        "paper_code": paper_code,
        "year": year,
        "session": session,
        "tokens": tokens,
        "main_qs": main_qs,
    }


def _scripts_share_same_assessment(fp_a: dict[str, Any], fp_b: dict[str, Any]) -> bool:
    if fp_a["paper_code"] and fp_b["paper_code"] and fp_a["paper_code"] != fp_b["paper_code"]:
        return False
    if fp_a["year"] and fp_b["year"] and fp_a["year"] != fp_b["year"]:
        return False
    if fp_a["session"] and fp_b["session"] and fp_a["session"] != fp_b["session"]:
        return False
    ta, tb = fp_a["tokens"], fp_b["tokens"]
    if len(ta) >= 12 and len(tb) >= 12:
        inter = len(ta & tb)
        jaccard = inter / max(1, len(ta | tb))
        containment = inter / max(1, min(len(ta), len(tb)))
        return bool(jaccard >= 0.35 or containment >= 0.50)
    qa, qb = fp_a["main_qs"], fp_b["main_qs"]
    if qa and qb and qa.isdisjoint(qb):
        return False
    return True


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

    batch_uploaded_at = utc_now()
    ms_uploads = list(mark_scheme_uploads or [])
    qp_uploads = list(question_paper_uploads or [])
    spec_uploads = list(marker_specs_uploads or [])
    emit_progress(progress_callback, "Extracting shared mark scheme, question paper, and specifications...")
    shared_docs = extract_many([*ms_uploads, *spec_uploads, *qp_uploads])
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
    per_student_scheme: dict[int, tuple[Any, list[Any], float, str, str, list[str]]] = {}
    total_students = len(groups)

    if mark_scheme_doc is not None:
        shared_rubric = enrich_rubric_for_precision(
            parse_rubric(mark_scheme_doc.text, max_marks),
            question_paper_text=question_paper_doc.text if question_paper_doc else "",
            mark_scheme_text=mark_scheme_doc.text,
            requested_max_marks=max_marks,
            reference_graphics=getattr(mark_scheme_doc, "referenceGraphics", None) or None,
        )
        for idx in range(1, total_students + 1):
            per_student_scheme[idx] = (mark_scheme_doc, shared_rubric, max_marks, "uploaded", "mark_scheme", [])
    else:
        qp_spatial, qp_images = extract_question_paper_visual_context(qp_uploads, precision=precision)
        has_qp_text = bool(question_paper_doc and question_paper_doc.text.strip())
        if has_qp_text or qp_spatial:
            first_script = extract_student_script(
                groups[0][1],
                precision=precision,
                question_paper_uploads=qp_uploads,
                ocr_vocabulary=shared_ocr_vocabulary,
            )
            pre_extracted_scripts[1] = first_script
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
            bundle = (
                synth.mark_scheme_document,
                synth.rubric,
                synth.resolved_max_marks,
                synth.mark_scheme_source,
                synth.total_marks_source,
                list(synth.warnings),
            )
            for idx in range(1, total_students + 1):
                per_student_scheme[idx] = bundle
        else:
            # No Mark Scheme & no Blank Question Paper: pre-extract each script once and cluster distinct exams
            # so heterogeneous multi-paper batches synthesize one rubric per distinct assessment.
            def _extract_entry(item: tuple[int, tuple[str, list[UploadedDocument]]]) -> tuple[int, StudentScript]:
                entry_idx, (_name, entry_files) = item
                return (
                    entry_idx,
                    extract_student_script(
                        entry_files,
                        precision=precision,
                        question_paper_uploads=qp_uploads,
                        ocr_vocabulary=shared_ocr_vocabulary,
                    ),
                )

            indexed_extract = list(enumerate(groups, start=1))
            if total_students > 1:
                with ThreadPoolExecutor(max_workers=min(2, total_students)) as extract_pool:
                    for entry_idx, script_obj in extract_pool.map(_extract_entry, indexed_extract):
                        pre_extracted_scripts[entry_idx] = script_obj
            else:
                entry_idx, script_obj = _extract_entry(indexed_extract[0])
                pre_extracted_scripts[entry_idx] = script_obj

            fps: dict[int, dict[str, Any]] = {
                idx: _extract_assessment_fingerprint(pre_extracted_scripts[idx], groups[idx - 1][1])
                for idx in range(1, total_students + 1)
            }
            clusters: list[list[int]] = []
            for idx in range(1, total_students + 1):
                placed = False
                for cluster in clusters:
                    rep_idx = max(cluster, key=lambda c_idx: len(fps[c_idx]["tokens"]))
                    if _scripts_share_same_assessment(fps[rep_idx], fps[idx]):
                        cluster.append(idx)
                        placed = True
                        break
                if not placed:
                    clusters.append([idx])

            for c_num, cluster in enumerate(clusters, start=1):
                rep_idx = max(cluster, key=lambda c_idx: len(fps[c_idx]["tokens"]))
                rep_script = pre_extracted_scripts[rep_idx]
                rep_name = groups[rep_idx - 1][0]
                if len(clusters) > 1:
                    emit_progress(
                        progress_callback,
                        f"Synthesizing autonomous mark scheme ({c_num}/{len(clusters)}) for {rep_name}...",
                    )
                else:
                    emit_progress(progress_callback, "Synthesizing autonomous mark scheme & mark budget...")
                synth = synthesize_autonomous_mark_scheme(
                    question_paper_doc=question_paper_doc,
                    student_documents=rep_script.student_docs,
                    spatial_pages=rep_script.spatial_pages,
                    page_images=rep_script.page_images,
                    marker_specs_doc=marker_specs_doc,
                    manual_context=manual_feedback,
                    exam_board=precision.examBoard,
                    subject=subject,
                    paper_title=paper_title if len(clusters) == 1 else f"{paper_title} — {rep_name}",
                    user_max_marks=max_marks,
                    user_max_marks_explicit=(not max_marks_auto),
                    model=model,
                )
                bundle = (
                    synth.mark_scheme_document,
                    synth.rubric,
                    synth.resolved_max_marks,
                    synth.mark_scheme_source,
                    synth.total_marks_source,
                    list(synth.warnings),
                )
                for member_idx in cluster:
                    per_student_scheme[member_idx] = bundle

    # GRADEFORGE_BATCH_WORKERS (1-4) wins when set; otherwise Gemini and vsapi run serially (tight gateway
    # concurrency/rate quotas) and other providers use 2 parallel students.
    if os.environ.get("GRADEFORGE_BATCH_WORKERS", "").strip():
        workers = max(1, min(4, env_int("GRADEFORGE_BATCH_WORKERS", 2)))
    else:
        try:
            from .api_config import load_api_config
            active_provider = str(load_api_config().get("provider") or "").lower()
            model_lower = str(model or "").lower()
            serial_provider = (
                model_lower.startswith(("gemini:", "vsapi:"))
                or active_provider in {"gemini", "vsapi"}
            )
        except Exception:
            serial_provider = False
        workers = 1 if serial_provider else 2

    def _grade_one(entry: tuple[int, tuple[str, list[UploadedDocument]]]) -> BatchStudentItem:
        index, (student_name, files) = entry
        emit_progress(
            progress_callback,
            f"Batch marking student {index}/{total_students}: {student_name} ({len(files)} file(s))...",
        )
        student_id = f"student_{index:03d}"
        file_names = [f.file_name for f in files]
        st_ms_doc, st_rubric, st_max_marks, st_ms_source, st_total_source, st_synth_warnings = per_student_scheme[index]
        try:
            script = pre_extracted_scripts.get(index)
            if script is None:
                script = extract_student_script(
                    files,
                    precision=precision,
                    question_paper_uploads=qp_uploads,
                    ocr_vocabulary=shared_ocr_vocabulary,
                )
            st_meta = resolve_paper_metadata(
                student_file_names=file_names,
                mark_scheme_file_names=[u.file_name for u in ms_uploads],
                question_paper_file_names=[u.file_name for u in qp_uploads],
                marker_specs_file_names=[u.file_name for u in spec_uploads],
                spatial_pages=script.spatial_pages,
                student_text="\n\n".join(d.text or "" for d in script.student_docs),
                mark_scheme_text=st_ms_doc.text if st_ms_doc else "",
                question_paper_text=question_paper_doc.text if question_paper_doc else "",
                user_student_name="",
                user_paper_title=paper_title,
                user_subject=subject,
                user_exam_board=precision.examBoard,
                uploaded_at=batch_uploaded_at,
                allow_ai=True,
            )
            eff_student_name = (
                str(st_meta.get("studentName") or "").strip()
                if st_meta.get("studentName") and str(st_meta["studentName"]).strip().lower() != "student"
                else student_name
            )
            eff_subject = str(st_meta.get("subject") or subject or "General").strip() or "General"
            eff_paper_title = str(st_meta.get("paperTitle") or paper_title or "Class Assessment").strip() or "Class Assessment"
            st_precision = (
                precision.model_copy(update={"examBoard": str(st_meta["examBoard"])})
                if str(precision.examBoard or "").strip().lower() in {"", "auto"} and st_meta.get("examBoard")
                else precision
            )
            result = grade_submission(
                student_documents=script.student_docs,
                mark_scheme_document=st_ms_doc,
                marker_specs_document=marker_specs_doc,
                question_paper_document=question_paper_doc,
                student_page_images=script.page_images,
                student_pages_meta=script.pages_meta,
                precomputed_rubric=[item.model_copy(deep=True) for item in st_rubric],
                max_marks=st_max_marks,
                expected_total_score=None,
                subject=eff_subject,
                heuristics=heuristics,
                preferred_model=model,
                manual_context=manual_feedback,
                report_language=report_language,
                precision_options=st_precision,
                progress_callback=None,
            )
            align_result_to_script(result, script, precision=st_precision, subject=eff_subject)
            result.audit["markSchemeSource"] = st_ms_source
            result.audit["totalMarksSource"] = st_total_source
            if st_synth_warnings:
                result.warnings.extend(st_synth_warnings)
            refresh_marking_confidence(result, report_language=report_language)
            pct = round((result.totalAwarded / result.maxMarks * 100.0) if result.maxMarks > 0 else 0.0, 1)
            band = grade_band_for_percentage(pct)
            result.audit["studentName"] = eff_student_name
            result.audit["paperTitle"] = eff_paper_title
            result.audit["subject"] = eff_subject
            result.audit["paperCode"] = str(st_meta.get("paperCode") or "")
            result.audit["examBoard"] = str(st_meta.get("examBoard") or "")
            result.audit["examSession"] = str(st_meta.get("examSession") or "")
            result.audit["uploadedAt"] = str(st_meta.get("uploadedAt") or batch_uploaded_at)
            result.audit["uploadedDate"] = str(st_meta.get("uploadedDate") or batch_uploaded_at[:10])
            result.audit["sourceFileNames"] = list(st_meta.get("sourceFileNames") or file_names)
            result.audit["metadataSource"] = str(st_meta.get("metadataSource") or "default")
            result.audit["storedRagRuleCount"] = stored_rule_count
            if save_history:
                saved_entry = history_store.prepend(
                    build_history_payload(
                        result=result,
                        subject=eff_subject,
                        student_name=eff_student_name,
                        paper_title=eff_paper_title,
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
                studentName=eff_student_name,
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
    distinct_maxes = {round(float(s.maxMarks), 2) for s in completed}
    if len(distinct_maxes) > 1:
        mean_pct = round(statistics.mean([float(s.percentage) for s in completed]), 1)
    else:
        mean_pct = round((mean_m / max_marks * 100.0) if max_marks > 0 else 0.0, 1)
    pass_count = sum(1 for s in completed if s.percentage >= 50.0)
    pass_rate = round(pass_count / len(completed) * 100.0, 1)

    q_order: list[str] = []
    q_max: dict[str, float] = {}
    q_scores: dict[str, list[float]] = {}
    q_pcts: dict[str, list[float]] = {}
    point_scores: dict[tuple[str, str], list[float]] = {}
    point_meta: dict[tuple[str, str], tuple[str, str, float]] = {}
    for s in completed:
        assert s.result is not None
        for b in s.result.breakdown:
            q = b.questionNumber
            if q not in q_scores:
                q_order.append(q)
                q_scores[q] = []
                q_pcts[q] = []
                q_max[q] = float(b.maxQuestionMarks)
            q_scores[q].append(float(b.marks))
            q_pcts[q].append(max(0.0, min(100.0, float(b.marks) / max(0.5, float(b.maxQuestionMarks)) * 100.0)))
            for pt in b.pointLedger:
                key = (q, str(pt.pointId or pt.markCode or "P"))
                point_scores.setdefault(key, []).append(float(pt.awardedMarks))
                point_meta[key] = (str(pt.markCode or ""), str(pt.requirement or ""), max(0.5, float(pt.maxMarks or 1.0)))

    q_stats: list[BatchQuestionStat] = []
    for q in q_order:
        vals = q_scores[q]
        avg_q = round(statistics.mean(vals), 2)
        avg_pct = round(statistics.mean(q_pcts[q]), 1)
        q_stats.append(
            BatchQuestionStat(
                questionNumber=q,
                maxQuestionMarks=q_max[q],
                meanMarks=avg_q,
                averagePercentage=avg_pct,
                fullMarksCount=sum(1 for v, p in zip(vals, q_pcts[q]) if p >= 99.99),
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
