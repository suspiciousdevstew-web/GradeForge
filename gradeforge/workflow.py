# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .ai import grade_submission
from .auto_scheme import synthesize_autonomous_mark_scheme
from .config import PAGE_ASSETS_DIR
from .extraction import (
    IMAGE_EXTENSIONS,
    UploadedDocument,
    combine_documents,
    extract_many,
)
from .heuristics import extract_heuristics_from_text, heuristic_to_dict
from .logging_utils import log
from .ocr_enhance import extract_domain_ocr_vocabulary, set_active_ocr_vocabulary
from .paper_metadata import resolve_paper_metadata
from .precision import coerce_precision_options, evaluate_marking_confidence_and_revision, line_matches_crossed_out
from .schemas import ExtractedDocument, Heuristic, MarkingResult, PrecisionOptions
from .spatial_layout import align_breakdown_to_spatial_pages, extract_spatial_pages
from .storage import HEURISTICS_LIMIT, HISTORY_LIMIT, heuristics_store, history_store, new_id, utc_now
from .utils import emit_progress


# OCR line layers that are never part of the student's own answer text.
_NON_ANSWER_OCR_LAYERS = frozenset({"printed_question", "margin_boilerplate", "crossed_out"})
_WORD_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]+")
# History entries reference their rendered page PNGs by session directory, so keep at least as many page-asset
# sessions as history entries (plus headroom for unsaved / sample runs); otherwise older History items lose images.
PAGE_ASSET_SESSION_LIMIT = HISTORY_LIMIT + 40


@dataclass(frozen=True)
class MarkingWorkflowOutput:
    result: MarkingResult
    extracted_documents: list[ExtractedDocument]
    stored_rule_count: int = 0


@dataclass(frozen=True)
class StudentScript:
    """Everything extracted from one student's uploads that the grader and spatial aligner need."""

    student_docs: list[ExtractedDocument]
    spatial_pages: list[dict[str, Any]]
    pages_meta: list[dict[str, Any]]
    page_images: list[bytes]


def _student_answer_page_text(page: dict[str, Any]) -> str:
    """Join a page's OCR lines, keeping only student-written (not printed / crossed-out / margin) text."""
    return "\n".join(
        str(ln.get("text") or "").strip()
        for ln in (page.get("lines") or [])
        if str(ln.get("text") or "").strip()
        and not ln.get("isCrossedOut")
        and not ln.get("isPrintedQuestion")
        and ln.get("ocrLayer") not in _NON_ANSWER_OCR_LAYERS
    )


def _format_page_chunk(page: dict[str, Any], page_text: str) -> str:
    """Prefix a page's answer text with its page marker and (continued) question header."""
    emq = page.get("explicitMainQuestion")
    cmq = page.get("continuedQuestion")
    if emq is not None:
        q_hdr = f"Question {int(emq)}\n"
    elif cmq is not None:
        q_hdr = f"Question {int(cmq)} continued\n"
    else:
        q_hdr = ""
    p_num_idx = int(page.get("pageNumber") or page.get("sourcePage") or 1)
    return f"--- PDF PAGE {p_num_idx} OCR ---\n{q_hdr}{page_text}"


def _is_visual_student_upload(upload: UploadedDocument) -> bool:
    sfx = Path(upload.file_name).suffix.lower()
    ctype = str(upload.content_type or "").lower()
    return sfx in IMAGE_EXTENSIONS or ctype.startswith("image/") or sfx == ".pdf" or ctype == "application/pdf"


def _build_image_student_docs_from_spatial_pages(
    image_uploads: list[UploadedDocument],
    spatial_pages: list[dict[str, Any]],
) -> list[ExtractedDocument]:
    """Construct ExtractedDocument records for visual (image/PDF) student uploads directly from spatial_pages to avoid running OCR twice."""
    if not image_uploads:
        return []
    pages_by_file: dict[str, list[dict[str, Any]]] = {}
    chunks_by_file: dict[str, list[str]] = {}
    skipped_cover_pages_by_file: dict[str, list[int]] = {}
    for pg in spatial_pages:
        fname = str(pg.get("fileName") or "")
        if not fname:
            continue
        pages_by_file.setdefault(fname, []).append(pg)
        if pg.get("isCoverPage"):
            skipped_cover_pages_by_file.setdefault(fname, []).append(int(pg.get("pageNumber") or 1))
            continue
        if pg.get("isBlankContinuation"):
            continue
        page_text = _student_answer_page_text(pg)
        # NEVER fall back to printed_question lines when a page has zero student-written lines!
        if page_text:
            chunks_by_file.setdefault(fname, []).append(_format_page_chunk(pg, page_text))

    docs: list[ExtractedDocument] = []
    missing_uploads: list[UploadedDocument] = []
    for upload in image_uploads:
        file_pages = pages_by_file.get(upload.file_name)
        if file_pages is None:
            missing_uploads.append(upload)
            continue
        sp_text = "\n\n".join(chunks_by_file.get(upload.file_name, [])).strip()
        sp_words = len(_WORD_RE.findall(sp_text))
        doc_warnings: list[str] = []
        skipped_covers = skipped_cover_pages_by_file.get(upload.file_name, [])
        if skipped_covers:
            for c_pg in skipped_covers:
                doc_warnings.append(f"Skipped exam cover/instructions page {c_pg}.")
        if not sp_text and not skipped_covers:
            doc_warnings.append("No readable text was detected in this document.")
        docs.append(
            ExtractedDocument(
                role="student_paper",
                fileName=upload.file_name,
                contentType=upload.content_type or "image/png",
                text=sp_text,
                charCount=len(sp_text),
                wordCount=sp_words,
                pageCount=max(1, len(file_pages)),
                warnings=doc_warnings,
            )
        )
    if missing_uploads:
        docs.extend(extract_many(missing_uploads))
    return docs


def extract_student_script(
    student_uploads: list[UploadedDocument],
    *,
    precision: PrecisionOptions,
    question_paper_uploads: Optional[list[UploadedDocument]] = None,
    ocr_vocabulary: Optional[list[str]] = None,
) -> StudentScript:
    """Render, OCR and spatially index one student's uploads (shared by single-paper and batch marking).

    Visual uploads (images / PDFs) are OCR'd once via ``extract_spatial_pages`` and their text documents are
    rebuilt from those pages, so the script is never OCR'd twice.
    """
    session_id = new_id("pages")
    # The vocabulary is a ContextVar, so setting it here is safe inside batch worker threads.
    set_active_ocr_vocabulary(list(ocr_vocabulary or ()))
    try:
        spatial_pages = extract_spatial_pages(
            student_uploads,
            question_paper_uploads=question_paper_uploads or None,
            asset_dir=PAGE_ASSETS_DIR / session_id,
            url_prefix=f"/api/page-assets/{session_id}",
        )
        _prune_old_page_assets(max_sessions=PAGE_ASSET_SESSION_LIMIT)
        image_uploads = [u for u in student_uploads if _is_visual_student_upload(u)]
        other_uploads = [u for u in student_uploads if not _is_visual_student_upload(u)]
        student_docs = _build_image_student_docs_from_spatial_pages(image_uploads, spatial_pages)
        if other_uploads:
            student_docs += extract_many(other_uploads)
        if not student_docs:
            raise RuntimeError("No readable student script was found in the upload.")
        sync_student_docs_from_spatial_pages(student_docs, spatial_pages)
    finally:
        set_active_ocr_vocabulary(())

    pages_meta = build_multimodal_pages_meta(spatial_pages) if spatial_pages else []
    page_images = [m["pngBytes"] for m in pages_meta] if precision.multimodalPageGrading else []
    return StudentScript(
        student_docs=student_docs,
        spatial_pages=spatial_pages,
        pages_meta=pages_meta,
        page_images=page_images,
    )


def align_result_to_script(
    result: MarkingResult,
    script: StudentScript,
    *,
    precision: PrecisionOptions,
    subject: str,
) -> None:
    """Attach answer segments, crossed-out regions and earned-mark highlight boxes to the scanned pages."""
    sync_handwriting_segments_to_spatial_pages(script.pages_meta, script.spatial_pages)
    align_breakdown_to_spatial_pages(
        result,
        script.spatial_pages,
        exam_board=precision.examBoard,
        subject=subject,
    )


def refresh_marking_confidence(result: MarkingResult, *, report_language: str) -> None:
    """Recompute overall confidence + human-revision warnings after alignment / extra warnings were added."""
    lang = "zh" if str(result.audit.get("reportLanguage") or report_language).lower() == "zh" else "en"
    refreshed = evaluate_marking_confidence_and_revision(
        breakdown=result.breakdown,
        warnings=result.warnings,
        engine=result.engine,
        audit=result.audit,
        language=lang,
    )
    result.overallConfidence = float(refreshed["overallConfidence"])
    result.confidenceLevel = refreshed["confidenceLevel"]
    result.definitelyNeedsHumanRevision = bool(refreshed["definitelyNeedsHumanRevision"])
    result.humanRevisionWarnings = list(refreshed["humanRevisionWarnings"])
    result.needsReview = bool(refreshed["definitelyNeedsHumanRevision"])


def extract_question_paper_visual_context(
    qp_uploads: list[UploadedDocument],
    *,
    precision: PrecisionOptions,
) -> tuple[list[dict[str, Any]], list[bytes]]:
    """Extract spatial layout and page images for visual question paper uploads."""
    if qp_uploads and any(_is_visual_student_upload(u) for u in qp_uploads):
        try:
            pages = extract_spatial_pages(qp_uploads)
            images: list[bytes] = []
            if precision.multimodalPageGrading and pages:
                pages_meta = build_multimodal_pages_meta(pages)
                images = [bytes(m["pngBytes"]) for m in pages_meta if m.get("pngBytes")]
            return pages, images
        except Exception:
            return [], []
    return [], []


def run_marking_workflow(
    *,
    uploads: list[UploadedDocument],
    subject: str = "General",
    student_name: str = "Student",
    paper_title: str = "Assessment",
    max_marks: float = 100.0,
    max_marks_auto: bool = False,
    expected_total_score: Optional[float] = None,
    model: str = "api",
    manual_feedback: str = "",
    report_language: str = "auto",
    precision_options: Optional[PrecisionOptions | dict[str, Any]] = None,
    teacher_uploads: Optional[list[UploadedDocument]] = None,
    save_history: bool = True,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> MarkingWorkflowOutput:
    precision = coerce_precision_options(precision_options)
    emit_progress(progress_callback, "Extracting mark scheme & context documents.")
    non_student_uploads = [u for u in uploads if u.role != "student_paper"]
    raw_student_uploads = [u for u in uploads if u.role == "student_paper"]
    non_student_docs = extract_many(non_student_uploads) if non_student_uploads else []
    mark_scheme_doc = combine_documents(non_student_docs, "mark_scheme", "Mark scheme")
    marker_specs_doc = combine_documents(non_student_docs, "marker_specs", "Marker specifications")
    question_paper_doc = combine_documents(non_student_docs, "question_paper", "Question paper")
    if not raw_student_uploads:
        raise RuntimeError("At least one student paper is required.")

    qp_uploads = [u for u in non_student_uploads if u.role == "question_paper"]
    emit_progress(progress_callback, "Extracting student script & on-device word coordinates...")
    script = extract_student_script(
        raw_student_uploads,
        precision=precision,
        question_paper_uploads=qp_uploads,
        ocr_vocabulary=extract_domain_ocr_vocabulary(
            mark_scheme_doc.text if mark_scheme_doc else "",
            question_paper_doc.text if question_paper_doc else "",
            marker_specs_doc.text if marker_specs_doc else "",
            manual_feedback,
        ),
    )
    student_docs = script.student_docs
    uploaded_at = utc_now()
    ms_uploads = [u for u in non_student_uploads if u.role == "mark_scheme"]
    spec_uploads = [u for u in non_student_uploads if u.role == "marker_specs"]
    meta = resolve_paper_metadata(
        student_file_names=[u.file_name for u in raw_student_uploads],
        mark_scheme_file_names=[u.file_name for u in ms_uploads],
        question_paper_file_names=[u.file_name for u in qp_uploads],
        marker_specs_file_names=[u.file_name for u in spec_uploads],
        spatial_pages=script.spatial_pages,
        student_text="\n\n".join(d.text or "" for d in student_docs),
        mark_scheme_text=mark_scheme_doc.text if mark_scheme_doc else "",
        question_paper_text=question_paper_doc.text if question_paper_doc else "",
        user_student_name=student_name,
        user_paper_title=paper_title,
        user_subject=subject,
        user_exam_board=precision.examBoard,
        uploaded_at=uploaded_at,
        allow_ai=True,
    )
    effective_subject = str(meta.get("subject") or subject or "General").strip() or "General"
    clean_student = str(meta.get("studentName") or student_name or "Student").strip() or "Student"
    clean_paper = str(meta.get("paperTitle") or paper_title or "Assessment").strip() or "Assessment"
    if str(precision.examBoard or "").strip().lower() in {"", "auto"} and meta.get("examBoard"):
        precision = precision.model_copy(update={"examBoard": str(meta["examBoard"])})
    precomputed_rubric = None
    effective_max_marks = max_marks
    mark_scheme_source = "uploaded"
    total_marks_source = "mark_scheme"
    synthesis_warnings: list[str] = []

    if not mark_scheme_doc:
        emit_progress(progress_callback, "Synthesizing autonomous mark scheme & mark budget...")
        qp_spatial, qp_images = extract_question_paper_visual_context(qp_uploads, precision=precision)
        has_qp_text = bool(question_paper_doc and question_paper_doc.text.strip())
        synth = synthesize_autonomous_mark_scheme(
            question_paper_doc=question_paper_doc,
            student_documents=student_docs,
            spatial_pages=qp_spatial if has_qp_text else (qp_spatial or script.spatial_pages),
            page_images=qp_images if has_qp_text else (qp_images or script.page_images),
            marker_specs_doc=marker_specs_doc,
            manual_context=manual_feedback,
            exam_board=precision.examBoard,
            subject=effective_subject,
            paper_title=clean_paper,
            user_max_marks=max_marks,
            user_max_marks_explicit=(not max_marks_auto),
            model=model,
        )
        mark_scheme_doc = synth.mark_scheme_document
        precomputed_rubric = synth.rubric
        effective_max_marks = synth.resolved_max_marks
        mark_scheme_source = synth.mark_scheme_source
        total_marks_source = synth.total_marks_source
        synthesis_warnings = list(synth.warnings)
        non_student_docs = [mark_scheme_doc, *non_student_docs]
        _sync_page_owners_from_synthesized_rubric(precomputed_rubric, script.spatial_pages, script.pages_meta)

    docs = student_docs + non_student_docs

    emit_progress(progress_callback, "Retrieving and saving RAG marking rules.")
    stored_count = _store_context_rules(
        subject=effective_subject,
        manual_feedback=manual_feedback,
        marker_specs_doc=marker_specs_doc,
    )
    teacher_warnings: list[str] = []
    if teacher_uploads:
        teacher_docs = extract_many(teacher_uploads)
        teacher_combined = combine_documents(teacher_docs, "teacher_marked_paper", "Teacher-marked paper")
        docs.extend(teacher_docs)
        teacher_warnings.extend(
            f"{doc.fileName}: {warning}"
            for doc in teacher_docs
            for warning in doc.warnings
        )
        if teacher_combined and teacher_combined.text:
            stored_count += store_new_rules(
                extract_heuristics_from_text(
                    teacher_text=teacher_combined.text,
                    subject=effective_subject,
                    ai_marking=manual_feedback or None,
                    source="teacher_marked_paper",
                )
            )

    emit_progress(progress_callback, f"Running High-Precision Marking ({precision.reasoningEffort})...")
    result = grade_submission(
        student_documents=student_docs,
        mark_scheme_document=mark_scheme_doc,
        marker_specs_document=marker_specs_doc,
        question_paper_document=question_paper_doc,
        student_page_images=script.page_images,
        student_pages_meta=script.pages_meta,
        precomputed_rubric=precomputed_rubric,
        max_marks=effective_max_marks,
        expected_total_score=expected_total_score,
        subject=effective_subject,
        heuristics=heuristics_store.read(),
        preferred_model=model,
        manual_context=manual_feedback,
        report_language=report_language,
        precision_options=precision,
        progress_callback=progress_callback,
    )
    emit_progress(progress_callback, "Aligning answer segments & earned-mark coordinates...")
    align_result_to_script(result, script, precision=precision, subject=effective_subject)
    if teacher_uploads:
        result.extractedDocuments.extend(doc for doc in docs if doc.role == "teacher_marked_paper")
    result.audit["storedRagRuleCount"] = stored_count
    result.audit["markSchemeSource"] = mark_scheme_source
    result.audit["totalMarksSource"] = total_marks_source
    if synthesis_warnings:
        result.warnings.extend(synthesis_warnings)
    if teacher_warnings:
        result.warnings.extend(teacher_warnings)
    if stored_count:
        result.warnings.append(f"Stored {stored_count} new reusable RAG memory rule(s).")

    # Re-evaluate confidence & humanRevisionWarnings after spatial alignment & teacher warnings
    refresh_marking_confidence(result, report_language=report_language)

    result.audit["studentName"] = clean_student
    result.audit["paperTitle"] = clean_paper
    result.audit["subject"] = effective_subject
    result.audit["paperCode"] = str(meta.get("paperCode") or "")
    result.audit["examBoard"] = str(meta.get("examBoard") or "")
    result.audit["examSession"] = str(meta.get("examSession") or "")
    result.audit["uploadedAt"] = str(meta.get("uploadedAt") or uploaded_at)
    result.audit["uploadedDate"] = str(meta.get("uploadedDate") or uploaded_at[:10])
    result.audit["sourceFileNames"] = list(meta.get("sourceFileNames") or [])
    result.audit["metadataSource"] = str(meta.get("metadataSource") or "default")

    if save_history:
        emit_progress(progress_callback, "Saving marking session to History...")
        saved_entry = history_store.prepend(
            build_history_payload(
                result=result,
                subject=effective_subject,
                student_name=clean_student,
                paper_title=clean_paper,
                expected_total_score=expected_total_score,
                manual_feedback=manual_feedback,
                report_language=report_language,
            ),
            prefix="history",
            limit=HISTORY_LIMIT,
        )
        result.audit["historyId"] = saved_entry.get("id")

    return MarkingWorkflowOutput(result=result, extracted_documents=docs, stored_rule_count=stored_count)


def _store_context_rules(
    *,
    subject: str,
    manual_feedback: str,
    marker_specs_doc: Optional[ExtractedDocument],
) -> int:
    stored_count = 0
    if manual_feedback.strip():
        stored_count += store_new_rules(
            extract_heuristics_from_text(
                teacher_text=manual_feedback,
                subject=subject,
                source="manual",
            )
        )
    if marker_specs_doc and marker_specs_doc.text:
        stored_count += store_new_rules(
            extract_heuristics_from_text(
                teacher_text=marker_specs_doc.text,
                subject=subject,
                source="marker_specification",
            )
        )
    return stored_count


def store_new_rules(rules: Iterable[Heuristic]) -> int:
    existing = {str(row.get("rule") or "").strip().lower() for row in heuristics_store.read()}
    new_rules = []
    for rule in rules:
        key = str(getattr(rule, "rule", "") or "").strip().lower()
        # Skip empty rules and duplicates, both against the store and within this same extraction batch.
        if not key or key in existing:
            continue
        existing.add(key)
        new_rules.append(heuristic_to_dict(rule))
    if new_rules:
        heuristics_store.prepend_many(new_rules, prefix="heuristic", limit=HEURISTICS_LIMIT)
        log(f"Stored {len(new_rules)} new memory rule(s) for future retrieval.")
    return len(new_rules)


def _sync_page_owners_from_synthesized_rubric(
    rubric_items: Optional[list[Any]],
    spatial_pages: list[dict[str, Any]],
    pages_meta: list[dict[str, Any]],
) -> None:
    """Keep explicitMainQuestion aligned with synthesized rubric question numbers & pageIdxs."""
    if not rubric_items or not spatial_pages:
        return
    from .rubric import split_question_hierarchy

    rubric_mains: set[str] = set()
    page_mains: dict[int, list[str]] = {}
    for it in rubric_items:
        mq = split_question_hierarchy(str(getattr(it, "questionNumber", "") or ""))[0]
        if not mq or not mq.isdigit():
            continue
        rubric_mains.add(mq)
        for p_idx in ((getattr(it, "scoringMeta", None) or {}).get("pageIdxs") or []):
            if isinstance(p_idx, int) and p_idx >= 0:
                lst = page_mains.setdefault(p_idx + 1, [])
                if mq not in lst:
                    lst.append(mq)
    if not rubric_mains:
        return
    seen_started: set[str] = set()
    resolved_by_pno: dict[int, int] = {}
    for p_no in sorted(page_mains):
        candidates = page_mains[p_no]
        new_here = [m for m in candidates if m not in seen_started]
        pick = new_here[-1] if new_here else candidates[-1]
        seen_started.update(candidates)
        resolved_by_pno[p_no] = int(pick)
    for collection in (spatial_pages, pages_meta):
        for pg in collection:
            pno = int(pg.get("pageNumber") or 0)
            cur = pg.get("explicitMainQuestion")
            if pno in resolved_by_pno and (cur is None or str(int(cur)) not in rubric_mains):
                pg["explicitMainQuestion"] = resolved_by_pno[pno]


def build_history_payload(
    *,
    result: MarkingResult,
    subject: str,
    student_name: str,
    paper_title: str,
    expected_total_score: Optional[float],
    manual_feedback: str,
    report_language: str,
) -> dict[str, Any]:
    """Serialize a finished marking result into the persisted History record format."""
    audit = result.audit if isinstance(result.audit, dict) else {}
    uploaded_at = str(audit.get("uploadedAt") or utc_now())
    return {
        "subject": subject,
        "studentName": student_name,
        "paperTitle": paper_title,
        "paperCode": str(audit.get("paperCode") or ""),
        "examBoard": str(audit.get("examBoard") or ""),
        "examSession": str(audit.get("examSession") or ""),
        "uploadedAt": uploaded_at,
        "uploadedDate": str(audit.get("uploadedDate") or uploaded_at[:10])[:10],
        "sourceFileNames": list(audit.get("sourceFileNames") or []),
        "metadataSource": str(audit.get("metadataSource") or "default"),
        "awardedMarks": result.totalAwarded,
        "totalAwarded": result.totalAwarded,
        "maxMarks": result.maxMarks,
        "breakdown": [row.model_dump() for row in result.breakdown],
        "rubric": [row.model_dump() for row in result.rubric],
        "overallFeedback": result.overallFeedback,
        "studentSummary": result.studentSummary,
        "status": "completed",
        "engine": result.engine,
        "overallConfidence": result.overallConfidence,
        "confidenceLevel": result.confidenceLevel,
        "definitelyNeedsHumanRevision": result.definitelyNeedsHumanRevision,
        "humanRevisionWarnings": result.humanRevisionWarnings,
        "needsReview": result.needsReview,
        "expectedScore": expected_total_score,
        "manualFeedback": manual_feedback,
        "reportLanguage": result.audit.get("reportLanguage", report_language),
        "warnings": result.warnings,
        "retrievedMemory": result.retrievedMemory,
        "scriptPages": [p.model_dump() for p in result.scriptPages],
        "extractedDocuments": [d.model_dump() for d in result.extractedDocuments],
        "reportNarrative": result.reportNarrative,
        "audit": result.audit,
    }


def build_multimodal_pages_meta(spatial_pages: list[dict[str, Any]], *, limit: int = 32) -> list[dict[str, Any]]:
    """Build multimodal page metadata excluding blank 'Question N continued' filler sheets and cover pages."""
    if not spatial_pages:
        return []
    active = [
        p
        for p in spatial_pages
        if not p.get("isCoverPage") and not p.get("isBlankContinuation")
    ]
    chosen = (active or spatial_pages[:1])[:limit]
    return [
        {
            "pageNumber": p["pageNumber"],
            "sourcePage": p["sourcePage"],
            "globalIndex": p["pageNumber"],
            "fileName": p["fileName"],
            "pngBytes": p.get("vlmMaskedPngBytes") or p["pngBytes"],
            "rawPngBytes": p["pngBytes"],
            "inkOnlyPngBytes": p.get("inkOnlyPngBytes"),
            "rgbImage": p.get("rgbImage"),
            "inkOnlyRgbImage": p.get("inkOnlyRgbImage"),
            "freehandInkBoxes": list(p.get("freehandInkBoxes") or []),
            "vectorInkAuthoritative": bool(p.get("vectorInkAuthoritative")),
            "hasAuthoritativeVectorSplit": bool(p.get("hasAuthoritativeVectorSplit")),
            "templatePolylines": list(p.get("templatePolylines") or []),
            "studentPolylines": list(p.get("studentPolylines") or []),
            "printedBlocks": list(p.get("printedBlocks") or []),
            "nativePdfLines": list(p.get("nativePdfLines") or []),
            "homographyAligned": bool(p.get("homographyAligned")),
            "matchedTemplatePage": p.get("matchedTemplatePage"),
            "lines": list(p.get("lines") or []),
            "crossedOutBoxes": list(p.get("crossedOutBoxes") or []),
            "compoundFractionRois": list(p.get("compoundFractionRois") or []),
            "hasHandwritingOverlay": bool(p.get("hasHandwritingOverlay")),
            "hasVisualGraphics": bool(p.get("hasVisualGraphics")),
            "isCoverPage": bool(p.get("isCoverPage")),
            "isBlankContinuation": bool(p.get("isBlankContinuation")),
            "explicitMainQuestion": p.get("explicitMainQuestion"),
            "continuedQuestion": p.get("continuedQuestion"),
            "topPrintedCutoffY": float(p.get("topPrintedCutoffY") or 0.0),
            "pageText": _student_answer_page_text(p),
        }
        for p in chosen
    ]


def sync_handwriting_segments_to_spatial_pages(
    pages_meta: list[dict[str, Any]],
    spatial_pages: list[dict[str, Any]],
) -> None:
    """Copy structured multimodal handwriting segments, crossed-out regions, and 2-column boxes onto spatial_pages."""
    if not pages_meta or not spatial_pages:
        return
    by_pnum = {int(p.get("pageNumber") or 0): p for p in spatial_pages}
    for m in pages_meta:
        target = by_pnum.get(int(m.get("pageNumber") or 0))
        if target is None:
            continue
        segs = m.get("handwritingSegments")
        if isinstance(segs, list) and segs:
            target["handwritingSegments"] = list(segs)
        # Propagate line-level classifications (isPrintedQuestion, ocrLayer, isCrossedOut, llmQuestionNumber)
        src_lines = list(m.get("lines") or [])
        dst_lines = list(target.get("lines") or [])
        if src_lines and dst_lines:
            dst_by_idx = {int(ln.get("lineIndex")): ln for ln in dst_lines if ln.get("lineIndex") is not None}
            for s_pos, s_ln in enumerate(src_lines):
                d_ln = dst_by_idx.get(int(s_ln.get("lineIndex"))) if s_ln.get("lineIndex") is not None else None
                if d_ln is None and s_pos < len(dst_lines):
                    d_ln = dst_lines[s_pos]
                if d_ln is None:
                    continue
                for key_f in ("isPrintedQuestion", "ocrLayer", "isCrossedOut", "llmQuestionNumber", "printedConfidence"):
                    if key_f in s_ln:
                        d_ln[key_f] = s_ln[key_f]
        c_boxes = list(m.get("crossedOutBoxes") or [])
        c_snips = list(m.get("crossedOutSnippets") or [])
        if c_boxes:
            merged_boxes = list(target.get("crossedOutBoxes") or [])
            for b in c_boxes:
                if b not in merged_boxes:
                    merged_boxes.append(b)
            target["crossedOutBoxes"] = merged_boxes
        if c_snips:
            merged_snips = list(target.get("crossedOutSnippets") or [])
            for s in c_snips:
                if s not in merged_snips:
                    merged_snips.append(s)
            target["crossedOutSnippets"] = merged_snips

        eff_boxes = list(target.get("crossedOutBoxes") or [])
        eff_snips = list(target.get("crossedOutSnippets") or [])
        active_seg_texts = [
            str(sg.get("transcription") or "")
            for sg in (target.get("handwritingSegments") or [])
        ]
        if eff_boxes or eff_snips:
            for ln in target.get("lines") or []:
                if ln.get("isCrossedOut"):
                    continue
                lcx = float(ln.get("x", 0.0)) + float(ln.get("w", 0.0)) * 0.5
                lcy = float(ln.get("y", 0.0)) + float(ln.get("h", 0.0)) * 0.5
                in_cbox = any(
                    float(bx) - 0.004 <= lcx <= float(bx) + float(bw) + 0.004
                    and float(by) - 0.004 <= lcy <= float(by) + float(bh) + 0.004
                    for bx, by, bw, bh in eff_boxes
                )
                txt_ln = str(ln.get("text") or "").strip()
                if in_cbox or (
                    eff_snips
                    and txt_ln
                    and line_matches_crossed_out(txt_ln, eff_snips)
                    and not any(line_matches_crossed_out(txt_ln, [at]) for at in active_seg_texts if at.strip())
                ):
                    ln["isCrossedOut"] = True


def sync_student_docs_from_spatial_pages(
    student_docs: list[ExtractedDocument],
    spatial_pages: list[dict[str, Any]],
) -> None:
    """Sync split-booklet upright OCR text and auto-ordered exam page sequence back into student_docs."""
    if not student_docs or not spatial_pages:
        return
    by_file: dict[str, list[str]] = {}
    file_order: list[str] = []
    split_files: set[str] = set()
    stripped_cover_files: set[str] = set()
    for pg in spatial_pages:
        fname = str(pg.get("fileName") or "")
        if fname and fname not in file_order:
            file_order.append(fname)
        if pg.get("spreadSide"):
            split_files.add(fname)
        if pg.get("isCoverPage") or pg.get("isBlankContinuation"):
            if fname:
                stripped_cover_files.add(fname)
            continue
        page_text = _student_answer_page_text(pg)
        if fname and page_text:
            by_file.setdefault(fname, []).append(_format_page_chunk(pg, page_text))

    for doc in student_docs:
        sp_chunks = by_file.get(doc.fileName)
        if not sp_chunks and doc.fileName not in stripped_cover_files:
            continue
        sp_text = "\n\n".join(sp_chunks or []).strip()
        sp_words = len(_WORD_RE.findall(sp_text))
        cur_words = len(_WORD_RE.findall(doc.text or ""))
        has_merged_spread_pipes = " | " in (doc.text or "") and doc.fileName in split_files
        if (
            doc.fileName in stripped_cover_files
            or has_merged_spread_pipes
            or sp_words > max(cur_words + 4, int(cur_words * 1.15))
        ):
            doc.text = sp_text
            doc.charCount = len(sp_text)
            doc.wordCount = sp_words

    if len(student_docs) >= 2 and file_order:
        order_map = {fn: idx for idx, fn in enumerate(file_order)}
        student_docs.sort(key=lambda d: order_map.get(d.fileName, 9999))


_PAGE_ASSET_SESSION_RE = re.compile(r"/api/page-assets/([A-Za-z0-9_\-]+)/")


def _active_history_page_asset_sessions() -> set[str]:
    """Return page-asset session directory names actively referenced by saved history entries."""
    protected: set[str] = set()
    try:
        for row in history_store.read():
            if not isinstance(row, dict):
                continue
            for page in row.get("scriptPages") or []:
                if not isinstance(page, dict):
                    continue
                for key in ("imageUrl", "inkOnlyImageUrl"):
                    url = str(page.get(key) or "")
                    m = _PAGE_ASSET_SESSION_RE.search(url)
                    if m:
                        protected.add(m.group(1))
    except Exception:
        pass
    return protected


def _prune_old_page_assets(max_sessions: int = PAGE_ASSET_SESSION_LIMIT) -> None:
    try:
        if not PAGE_ASSETS_DIR.exists():
            return
        dirs = [p for p in PAGE_ASSETS_DIR.iterdir() if p.is_dir()]
        if len(dirs) <= max_sessions:
            return
        protected = _active_history_page_asset_sessions()
        protected_dirs = [d for d in dirs if d.name in protected]
        unreferenced_dirs = [d for d in dirs if d.name not in protected]
        unreferenced_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        keep_unref = max(0, max_sessions - len(protected_dirs))
        for old_dir in unreferenced_dirs[keep_unref:]:
            shutil.rmtree(old_dir, ignore_errors=True)
    except Exception:
        pass
