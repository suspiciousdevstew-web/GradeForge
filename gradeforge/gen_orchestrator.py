# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import io
import re
import time
from typing import Any, Callable, Iterable, Optional

from . import __version__
from .answer_router import (
    classify_page_lines_question_vs_answer_with_ai,
    route_and_verify_student_answers_with_ai,
)
from .api_config import (
    call_api_chat,
    is_deepseek_vision_model,
    is_insufficient_tokens_or_quota_error,
    resolve_provider_profile,
)
from .graph_cv import analyze_argand_or_polar_rays, decode_image_bytes_bgr
from .handwriting_ocr import (
    is_effectively_blank_handwriting,
    should_run_multimodal_handwriting_ocr,
    transcribe_handwritten_pages_multimodal,
)
from .local_vlm import is_local_vlm_profile_ready
from .on_device_hybrid_ocr import (
    analyze_bipartite_matching_on_device,
    analyze_calibrated_curve_on_device,
    grade_batch_with_on_device_fallback,
    resolve_on_device_fallback_grader_profile,
    run_on_device_hybrid_ocr_pipeline,
)
from .spatial_layout import crop_question_zone_images
from .spatial_page_signals import infer_unnumbered_page_main_questions
from .logging_utils import log
from .mark_budget import resolve_and_audit_rubric_mark_budget
from .math_units import build_ecf_numeric_bindings, extract_subpart_algebraic_bindings
from .precision import (
    build_precision_question_contexts,
    coerce_precision_options,
    combined_student_text,
    evaluate_marking_confidence_and_revision,
    finalize_question_breakdown_item,
    fuse_mapped_script_answers,
    infer_effective_mark_granularity,
    line_matches_crossed_out,
    normalize_question_key,
    round_to_granularity,
    verifier_row,
)
from .rag import retrieve_relevant_rules
from .rubric import (
    detect_work_format_profile,
    extract_answer_evidence_text,
    map_student_answers_and_stems_by_question,
    map_student_answers_by_question,
    sanitize_question_stem_for_item,
    split_question_hierarchy,
)
from .rubric_cache import compile_or_load_cached_rubric
from .schemas import BreakdownItem, ExtractedDocument, MarkingResult, PrecisionOptions
from .telemetry import extract_token_counts
from .utils import approx_tokens, emit_progress, env_int, round_half, truncate_middle, unique_list
from .gen_reorg_and_batches import (
    _compress_exam_page_for_cloud_vision,
    _compress_image_for_gemini,
    _group_contexts_into_batches,
    _prepare_image_for_local_vlm,
    _select_images_for_batch,
    reorganize_multipage_answers_before_grading,
)
from .gen_json_repair import (
    _ensure_rich_context,
    _invoke_json_with_repair,
    _payload_rows,
    fallback_row_for_context,
    parse_json_object,
    payload_to_breakdown,
    reconcile_with_verifier,
)
from .gen_prompts import (
    build_local_vlm_lean_grading_prompt,
    build_precision_grading_prompt,
)
from .gen_postpass import (
    annotate_contexts_with_checkmark_signals,
    apply_sibling_symbolic_ft_reconciliation,
    run_deepseek_text_escalation_pass,
    run_postpass_senior_moderation,
    run_targeted_high_dpi_recrop_pass,
)
from .gen_retry import (
    invoke_json_with_transient_backoff,
    propagate_ink_and_continuation_flags,
    retry_omitted_pass1_rows,
)


def grade_with_gpt_precision(
    *,
    student_documents: list[ExtractedDocument],
    mark_scheme_document: ExtractedDocument,
    marker_specs_document: Optional[ExtractedDocument] = None,
    question_paper_document: Optional[ExtractedDocument] = None,
    student_page_images: Optional[list[bytes]] = None,
    student_pages_meta: Optional[list[dict[str, Any]]] = None,
    precomputed_rubric: Optional[list[Any]] = None,
    max_marks: float,
    expected_total_score: Optional[float],
    subject: str,
    heuristics: Iterable[dict],
    provider: dict[str, Any],
    manual_context: str,
    report_language: str,
    precision_options: Optional[PrecisionOptions | dict[str, Any]],
    verifier_result: MarkingResult,
    base_warnings: Iterable[str],
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    progress_callback: Optional[Callable[[str], None]] = None,
) -> MarkingResult:
    """Chief-Examiner multi-stage grading with Offline Hybrid 3A VLM or Cloud Multimodal LLMs, atomic mark points, ECF, and Moderator pass."""
    precision = coerce_precision_options(precision_options)
    raw_student_text = combined_student_text(student_documents)
    filtered_student_text, removed_prompt_lines = extract_answer_evidence_text(raw_student_text)
    scheme_text = mark_scheme_document.text
    marker_specs_text = marker_specs_document.text if marker_specs_document and marker_specs_document.text else ""
    question_paper_text = question_paper_document.text if question_paper_document and question_paper_document.text else ""

    pages_meta = list(student_pages_meta or [])
    if not pages_meta and student_page_images:
        pages_meta = [
            {"pageNumber": i + 1, "globalIndex": i + 1, "fileName": f"page_{i + 1}", "pngBytes": img}
            for i, img in enumerate(student_page_images)
        ]

    ms_ref_graphics = dict(getattr(mark_scheme_document, "referenceGraphics", None) or {})
    if precomputed_rubric is not None:
        rubric = list(precomputed_rubric)
        if ms_ref_graphics:
            ref_norm_map = {normalize_question_key(k): v for k, v in ms_ref_graphics.items() if v}
            rubric = [
                r.model_copy(update={"referenceImageBase64": ref_norm_map[normalize_question_key(r.questionNumber)]})
                if normalize_question_key(r.questionNumber) in ref_norm_map and not getattr(r, "referenceImageBase64", "")
                else r
                for r in rubric
            ]
        needs_spatial_budget_fix = (
            abs(float(max_marks) - 100.0) <= 1e-6
            or any(float(r.maxQuestionMarks) > 15.0 or abs((float(r.maxQuestionMarks) * 2) % 2 - 1.0) < 0.05 for r in rubric)
        )
        if needs_spatial_budget_fix:
            rubric, max_marks, mark_budget_telemetry = resolve_and_audit_rubric_mark_budget(
                rubric,
                requested_max_marks=max_marks,
                mark_scheme_text=scheme_text,
                question_paper_text=question_paper_text,
                student_text=raw_student_text,
                spatial_pages=pages_meta or None,
            )
        else:
            mark_budget_telemetry = {
                "requestedMaxMarks": max_marks,
                "resolvedPaperMaxMarks": max_marks,
                "rubricSumMarks": round(sum(float(r.maxQuestionMarks) for r in rubric), 2),
                "precomputedRubricPreserved": True,
                "adjustments": [],
            }
    else:
        rubric, max_marks, mark_budget_telemetry = compile_or_load_cached_rubric(
            mark_scheme_text=scheme_text,
            question_paper_text=question_paper_text,
            student_text=raw_student_text,
            requested_max_marks=max_marks,
            spatial_pages=pages_meta or None,
            reference_graphics=ms_ref_graphics or None,
        )

    eff_gran = infer_effective_mark_granularity(precision, scheme_text, rubric)
    if eff_gran != precision.markGranularity:
        precision = precision.model_copy(update={"markGranularity": eff_gran})
    memory_rows = list(heuristics or [])
    global_memory = retrieve_relevant_rules(
        subject=subject,
        query=f"{scheme_text}\n{marker_specs_text}\n{manual_context}",
        rows=memory_rows,
        limit=10,
        min_score=0.05,
        exclude_paper_question_scoped=True,
    )
    is_gemini = str(provider.get("provider") or "").lower() == "gemini"
    is_kimi = str(provider.get("provider") or "").lower() == "kimi"
    is_deepseek = str(provider.get("provider") or "").lower() == "deepseek"
    is_local_vlm = str(provider.get("provider") or "").lower() == "local_vlm"
    effective_provider = str(provider.get("provider") or "local_vlm")
    effective_model = str(provider.get("model") or "qwen3-vl-2b")
    is_deepseek_text_only = is_deepseek and not is_deepseek_vision_model(effective_model)
    prov_title = (
        "Offline Hybrid 3A"
        if is_local_vlm
        else ("Gemini" if is_gemini else ("Kimi" if is_kimi else ("DeepSeek" if is_deepseek else "ChatGPT")))
    )
    label = f"{prov_title} ({effective_provider}:{effective_model})"

    # Partial Worksheet Auto-Scoping: scope full mark scheme when every active page locks to a subset of main Qs
    if precomputed_rubric is None and pages_meta:
        active_pms = [m for m in pages_meta if not m.get("isCoverPage") and not m.get("isBlankContinuation")]
        if active_pms and all((m.get("explicitMainQuestion") or m.get("continuedQuestion")) is not None for m in active_pms):
            present_mains = {str(int(m.get("explicitMainQuestion") or m.get("continuedQuestion"))) for m in active_pms}
            rubric_mains = {split_question_hierarchy(r.questionNumber)[0] for r in rubric if split_question_hierarchy(r.questionNumber)[0]}
            if len(rubric_mains) >= 4 and 1 <= len(present_mains) <= max(1, len(rubric_mains) // 3) and present_mains.issubset(rubric_mains):
                other_mains_in_text = any(
                    re.search(rf"(?im)^\s*(?:q(?:uestion)?\.?\s*{re.escape(om)}\b|{re.escape(om)}\s*\([a-h]\))", filtered_student_text)
                    for om in (rubric_mains - present_mains)
                )
                if not other_mains_in_text:
                    scoped_rubric = [r for r in rubric if split_question_hierarchy(r.questionNumber)[0] in present_mains]
                    scoped_max = round(sum(float(r.maxQuestionMarks) for r in scoped_rubric), 2)
                    if scoped_rubric and scoped_max > 0 and (expected_total_score is None or expected_total_score <= scoped_max + 0.5):
                        log(
                            f"Auto-scoped multi-question mark scheme ({len(rubric_mains)} main Qs) to uploaded worksheet main Q(s) "
                            f"{sorted(present_mains)} ({len(scoped_rubric)} sub-questions, {scoped_max:g} marks)."
                        )
                        rubric = scoped_rubric
                        max_marks = scoped_max

    has_handwriting_overlay = any(bool(m.get("hasHandwritingOverlay")) for m in pages_meta)
    has_visual_graphics = any(bool(m.get("hasVisualGraphics")) for m in pages_meta)
    has_scanned_pages = any(
        bool(m.get("pngBytes")) and len(m.get("nativePdfLines") or []) < 4
        for m in pages_meta
        if not m.get("isCoverPage") and not m.get("isBlankContinuation")
    )
    text_word_count = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", filtered_student_text))
    has_ocr_warning = any(
        w for w in base_warnings if any(k in w.lower() for k in ("ocr", "image", "scanned", "multimodal"))
    )

    # Hybrid Vision + Cloud Multimodal default (`onDeviceOnlyOcr=False`, `sendImagesToCloudAi=True`)
    on_device_only_ocr = bool(getattr(precision, "onDeviceOnlyOcr", False)) and not bool(getattr(precision, "sendImagesToCloudAi", True))
    aux_vlm_profile: Optional[dict[str, Any]] = None
    if not on_device_only_ocr and is_deepseek_text_only and precision.multimodalPageGrading and (has_handwriting_overlay or has_visual_graphics or has_ocr_warning or has_scanned_pages):
        if getattr(precision, "enableHybridLocalVisuals", True) and is_local_vlm_profile_ready("qwen3-vl-2b"):
            try:
                aux_vlm_profile = resolve_provider_profile("local_vlm:qwen3-vl-2b")
            except Exception:
                aux_vlm_profile = None
        if aux_vlm_profile is None:
            for cand_vlm in ("deepseek:deepseek-flash", "gemini", "vsapi", "openai", "kimi"):
                try:
                    v_prof = resolve_provider_profile(cand_vlm)
                    if v_prof.get("apiKey"):
                        aux_vlm_profile = v_prof
                        break
                except Exception:
                    continue

    skip_images_for_token_economy = (
        (not is_local_vlm and on_device_only_ocr)
        or (is_deepseek_text_only and aux_vlm_profile is None)
        or (
            is_gemini
            and text_word_count >= 20
            and not has_ocr_warning
            and not has_handwriting_overlay
            and not has_visual_graphics
            and not has_scanned_pages
        )
    )
    vision_candidate_pages = [
        m
        for m in (pages_meta if precision.multimodalPageGrading else [])
        if not m.get("isBlankContinuation") and not m.get("isCoverPage")
    ]
    if vision_candidate_pages and rubric:
        infer_unnumbered_page_main_questions(vision_candidate_pages, rubric)
    active_pages_meta = (
        vision_candidate_pages
        if is_local_vlm
        else ([] if (on_device_only_ocr or is_deepseek_text_only or skip_images_for_token_economy) else vision_candidate_pages)
    )
    zone_crops_by_q: dict[str, dict[str, Any]] = (
        crop_question_zone_images(vision_candidate_pages, rubric)
        if (vision_candidate_pages and getattr(precision, "enableHybridLocalVisuals", True))
        else {}
    )
    hybrid_visual_layer_active = bool(
        getattr(precision, "enableHybridLocalVisuals", True)
        and (zone_crops_by_q or vision_candidate_pages)
    )

    api_calls: list[dict[str, Any]] = []
    total_elapsed = 0.0
    total_in_tokens = 0
    total_out_tokens = 0
    total_reas_tokens = 0
    json_repair_count = 0
    ai_question_count = 0
    insufficient_token_fallback: dict[str, Any] = {"triggered": False}
    observed_token_exhaustion: list[str] = []
    orig_api_caller = api_caller

    def _tracked_api_caller(p: str, **kw: Any) -> tuple[str, dict[str, Any]]:
        try:
            return orig_api_caller(p, **kw)
        except Exception as call_exc:
            if is_insufficient_tokens_or_quota_error(call_exc):
                observed_token_exhaustion.append(str(call_exc))
            raise

    api_caller = _tracked_api_caller

    # Stage 0: 100% On-Device Hybrid OCR Ensemble (default, 0 cloud tokens) OR opt-in Cloud Multimodal OCR
    # Skipped when `is_local_vlm` is primary grader because Offline Hybrid 3A grades 1 sub-question per call from isolated crops.
    vision_mapped_answers: dict[str, tuple[str, str]] = {}
    vision_ocr_telemetry: dict[str, Any] = {"invoked": False}
    initial_mapped_count = len(map_student_answers_by_question(raw_student_text, rubric)) if len(rubric) > 1 else (1 if filtered_student_text.strip() else 0)
    stage0_pages = vision_candidate_pages if (on_device_only_ocr or aux_vlm_profile is not None or not skip_images_for_token_economy) else []
    # Stage 0 On-Device Hybrid OCR runs ONLY when sending 0 images to cloud (`on_device_only_ocr=True`);
    # when cloud multimodal images are attached (`active_pages_meta` non-empty), skipping Stage-0 1D re-OCR
    # saves 20-45s of local CPU wait and prevents noisy 1D math OCR from poisoning visual reading (Exp_3A rule).
    use_zero_token_stage0_ocr = bool(on_device_only_ocr)
    if not is_local_vlm and precision.multimodalPageGrading and stage0_pages:
        if use_zero_token_stage0_ocr:
            vision_mapped_answers, vision_ocr_telemetry = run_on_device_hybrid_ocr_pipeline(
                pages_meta=stage0_pages,
                rubric=rubric,
                zone_crops_by_q=zone_crops_by_q,
                subject=subject,
                scheme_text=scheme_text,
                progress_callback=progress_callback,
            )
        elif not is_deepseek and should_run_multimodal_handwriting_ocr(
            pages_meta=stage0_pages,
            rubric=rubric,
            raw_student_text=raw_student_text,
            scheme_text=scheme_text,
            mapped_count=initial_mapped_count,
            is_text_only_provider=(is_deepseek_text_only and aux_vlm_profile is None),
        ):
            def _vlm_stage0_caller(p: str, **kw: Any) -> tuple[str, dict[str, Any]]:
                if aux_vlm_profile is not None:
                    return api_caller(p, config_override=aux_vlm_profile, **kw)
                return api_caller(p, **kw)

            vision_mapped_answers, vision_ocr_telemetry = transcribe_handwritten_pages_multimodal(
                pages_meta=stage0_pages,
                rubric=rubric,
                subject=subject,
                effort=precision.reasoningEffort,
                api_caller=_vlm_stage0_caller,
                parse_json_fn=parse_json_object,
                progress_callback=progress_callback,
                label=f"VLM ({aux_vlm_profile['provider']}:{aux_vlm_profile['model']})" if aux_vlm_profile else label,
                scheme_text=scheme_text,
            )
        if vision_ocr_telemetry.get("invoked"):
            v_usage = vision_ocr_telemetry.get("usage") or {}
            total_in_tokens += int(v_usage.get("inputTokens", 0) or 0)
            total_out_tokens += int(v_usage.get("outputTokens", 0) or 0)
            total_reas_tokens += int(v_usage.get("reasoningTokens", 0) or 0)
            total_elapsed += float(vision_ocr_telemetry.get("elapsedSeconds", 0.0) or 0.0)
            api_calls.append(
                {
                    "pass": "vision_handwriting_ocr",
                    "call": 0,
                    "questions": vision_ocr_telemetry.get("questionsTranscribed", []),
                    "status": "ok",
                    "usage": v_usage,
                    "elapsedSeconds": vision_ocr_telemetry.get("elapsedSeconds", 0.0),
                }
            )
            if vision_mapped_answers:
                synthesized_script = "\n\n".join(
                    f"Q{q_k}: {val_pair[0]}" for q_k, val_pair in vision_mapped_answers.items() if val_pair[0].strip()
                )
                if synthesized_script.strip():
                    filtered_student_text = f"{filtered_student_text}\n\n{synthesized_script}".strip()
                    raw_student_text = f"{raw_student_text}\n\n{synthesized_script}".strip()

            # Flag crossed-out on-device lines on stage0 pages immediately so downstream steps never resurrect them
            for sp_m in stage0_pages:
                c_boxes = list(sp_m.get("crossedOutBoxes") or [])
                c_snips = list(sp_m.get("crossedOutSnippets") or [])
                active_seg_texts = [
                    str(sg.get("transcription") or "")
                    for sg in (sp_m.get("handwritingSegments") or [])
                ]
                if not c_boxes and not c_snips:
                    continue
                for ln in sp_m.get("lines") or []:
                    if ln.get("isCrossedOut"):
                        continue
                    lcx = float(ln.get("x", 0.0)) + float(ln.get("w", 0.0)) * 0.5
                    lcy = float(ln.get("y", 0.0)) + float(ln.get("h", 0.0)) * 0.5
                    in_cbox = any(
                        float(bx) - 0.004 <= lcx <= float(bx) + float(bw) + 0.004
                        and float(by) - 0.004 <= lcy <= float(by) + float(bh) + 0.004
                        for bx, by, bw, bh in c_boxes
                    )
                    txt_ln = str(ln.get("text") or "").strip()
                    if in_cbox or (
                        c_snips
                        and txt_ln
                        and line_matches_crossed_out(txt_ln, c_snips)
                        and not any(line_matches_crossed_out(txt_ln, [at]) for at in active_seg_texts if at.strip())
                    ):
                        ln["isCrossedOut"] = True

    # Selective Cursive-Math Low-Res Rescue: if On-Device OCR ran without Metal VLM (vlmCalls == 0)
    # and specific pages have dense handwriting strokes (>=50) where 1D OCR extracted severely garbled/sparse text (<0.42 alnum/stroke),
    # attach compact 820px grayscale JPEGs (~25 KB, ~600 tokens) ONLY for those cursive-garbled pages so 2D calculus never collapses.
    if on_device_only_ocr and not is_local_vlm and not is_deepseek_text_only and int(vision_ocr_telemetry.get("vlmCalls", 0) or 0) == 0:
        garbled_rescue_pages: list[dict[str, Any]] = []
        for pm_cand in vision_candidate_pages:
            n_strk = max(len(pm_cand.get("studentPolylines") or []), len(pm_cand.get("freehandInkBoxes") or []))
            alnum_c = sum(ch.isalnum() for ch in str(pm_cand.get("pageText") or ""))
            is_raster_hw = bool(n_strk == 0 and (pm_cand.get("hasHandwritingOverlay") or pm_cand.get("hasVisualGraphics")))
            if ((n_strk >= 50 and alnum_c < n_strk * 0.42) or is_raster_hw) and pm_cand.get("pngBytes"):
                try:
                    from PIL import Image as _PILImage
                    with _PILImage.open(io.BytesIO(pm_cand["pngBytes"])) as _im:
                        _g = _im.convert("L")
                        _w, _h = _g.size
                        if max(_w, _h) > 860:
                            _sc = 860.0 / float(max(_w, _h))
                            _g = _g.resize((max(1, int(_w * _sc)), max(1, int(_h * _sc))))
                        _buf = io.BytesIO()
                        _g.convert("RGB").save(_buf, format="JPEG", quality=62, optimize=True)
                        garbled_rescue_pages.append({**pm_cand, "pngBytes": _buf.getvalue(), "rawPngBytes": _buf.getvalue()})
                except Exception:
                    pass
        if garbled_rescue_pages:
            active_pages_meta = garbled_rescue_pages
            log(f"On-Device OCR Cursive-Math Rescue: attached {len(garbled_rescue_pages)} compact 860px JPEG page(s) where 1D OCR was sparse without Metal VLM.")

    active_cont_main_set = {
        str(int(m.get("continuedQuestion")))
        for m in vision_candidate_pages
        if m.get("continuedQuestion") is not None and not m.get("isBlankContinuation")
    }
    explicit_blanks = [
        q_bl
        for q_bl in (vision_ocr_telemetry.get("explicitlyBlankQuestions") or [])
        if split_question_hierarchy(str(q_bl))[0] not in active_cont_main_set
    ]
    vision_crossed_by_q: dict[str, list[str]] = dict(vision_ocr_telemetry.get("crossedOutByQuestion") or {})
    all_vision_crossed_snippets = list(
        dict.fromkeys(s for s_list in vision_crossed_by_q.values() for s in (s_list or []) if str(s).strip())
    )
    vision_transcribed_pages: set[int] = {
        int(p) for p in (vision_ocr_telemetry.get("transcribedPages") or []) if int(p) > 0
    }
    for sp_m in stage0_pages:
        pno_s = int(sp_m.get("pageNumber") or 0)
        spno_s = int(sp_m.get("sourcePage") or 0)
        if pno_s in vision_transcribed_pages and spno_s > 0:
            vision_transcribed_pages.add(spno_s)

    layer_mapped_answers: dict[str, tuple[str, str]] = {}
    layer_stems: dict[str, str] = {}
    layer_pages_by_q: dict[str, list[int]] = {}
    layer_telemetry: dict[str, Any] = {"invoked": False}
    skip_cloud_line_classifier = bool(
        (on_device_only_ocr or is_deepseek)
        and (
            bool(active_pages_meta)
            or len(zone_crops_by_q) >= max(2, int(len(rubric) * 0.50))
            or len(vision_mapped_answers) >= max(1, int(len(rubric) * 0.45))
            or (
                len(vision_candidate_pages) >= 1
                and all((m.get("explicitMainQuestion") or m.get("continuedQuestion") or m.get("inferredMainQuestion")) is not None for m in vision_candidate_pages)
            )
        )
    )
    if vision_candidate_pages and rubric and not is_local_vlm and not skip_cloud_line_classifier:
        layer_mapped_answers, layer_stems, layer_pages_by_q, layer_telemetry = classify_page_lines_question_vs_answer_with_ai(
            pages_meta=vision_candidate_pages,
            rubric=rubric,
            subject=subject,
            api_caller=api_caller,
            parse_json_fn=parse_json_object,
            progress_callback=progress_callback,
            label=label,
            vision_transcribed_pages=vision_transcribed_pages or None,
        )
        if layer_telemetry.get("invoked"):
            l_usage = layer_telemetry.get("usage") or {}
            total_in_tokens += int(l_usage.get("inputTokens", 0) or 0)
            total_out_tokens += int(l_usage.get("outputTokens", 0) or 0)
            total_reas_tokens += int(l_usage.get("reasoningTokens", 0) or 0)
            total_elapsed += float(layer_telemetry.get("elapsedSeconds", 0.0) or 0.0)
            api_calls.append(
                {
                    "pass": "layered_line_classifier",
                    "call": len(api_calls),
                    "pagesAnalyzed": layer_telemetry.get("pagesAnalyzed", 0),
                    "printedLinesFlagged": layer_telemetry.get("printedLinesFlagged", 0),
                    "routedAnswerGroups": layer_telemetry.get("routedAnswerGroups", 0),
                    "status": "ok",
                    "usage": l_usage,
                    "elapsedSeconds": layer_telemetry.get("elapsedSeconds", 0.0),
                }
            )

    routed_pages_by_q: dict[str, list[int]] = {q_k: list(p_l) for q_k, p_l in layer_pages_by_q.items()}
    routing_telemetry: dict[str, Any] = {"invoked": False}
    pre_mapped_out: Optional[dict[str, tuple[str, str]]] = None
    pre_stems_out: Optional[dict[str, str]] = None
    if len(rubric) > 1:
        base_mapped, pre_stems_out = map_student_answers_and_stems_by_question(
            raw_student_text,
            rubric,
            question_paper_text=question_paper_text,
        )
        for q_k, l_val in layer_mapped_answers.items():
            if q_k not in vision_mapped_answers and str(l_val[0] or "").strip():
                base_mapped[q_k] = l_val
        if zone_crops_by_q:
            for r_it in rubric:
                nk_r = normalize_question_key(r_it.questionNumber)
                zc_r = zone_crops_by_q.get(nk_r)
                if not zc_r:
                    continue
                z_pno = int(zc_r.get("page") or 0)
                z_p_list = [p for p in [z_pno, *(zc_r.get("continuationPageNumbers") or [])] if int(p) > 0]
                if z_p_list:
                    routed_pages_by_q[r_it.questionNumber] = list(
                        dict.fromkeys([*(routed_pages_by_q.get(r_it.questionNumber) or []), *(int(p) for p in z_p_list)])
                    )
                if (
                    r_it.questionNumber not in base_mapped
                    and r_it.questionNumber not in (vision_mapped_answers or {})
                    and r_it.questionNumber not in (explicit_blanks or [])
                    and bool(zc_r.get("hasDedicatedSlot"))
                    and not zc_r.get("isSharedTopGroupedWorkspace")
                    and not zc_r.get("vectorZeroStudentInk")
                ):
                    z_txt = str(zc_r.get("studentZoneText") or "").strip()
                    if z_txt and not is_effectively_blank_handwriting(z_txt):
                        base_mapped[r_it.questionNumber] = (z_txt, "spatial-zone-ocr")
        if layer_stems:
            pre_stems_out = pre_stems_out or {}
            for q_k, st_val in layer_stems.items():
                clean_st_val = sanitize_question_stem_for_item(st_val, q_k)
                if clean_st_val and clean_st_val not in (pre_stems_out.get(q_k) or ""):
                    merged_st = f"{pre_stems_out.get(q_k, '')}\n{clean_st_val}".strip()
                    pre_stems_out[q_k] = sanitize_question_stem_for_item(merged_st, q_k)
        fused_mapped = fuse_mapped_script_answers(
            base_mapped,
            vision_mapped_answers or None,
            vision_authoritative=False,
            vision_explicit_blanks=explicit_blanks or None,
            crossed_out_by_question=vision_crossed_by_q or None,
        )
        router_pages_meta = active_pages_meta or vision_candidate_pages
        active_router_pms = [
            m for m in (router_pages_meta or [])
            if not m.get("isCoverPage") and not m.get("isBlankContinuation")
        ]
        has_deterministic_page_locks = bool(
            len(active_router_pms) >= 2
            and all((m.get("explicitMainQuestion") or m.get("continuedQuestion") or m.get("inferredMainQuestion")) is not None for m in active_router_pms)
            and (hybrid_visual_layer_active or len(fused_mapped) >= max(1, int(len(rubric) * 0.55)))
        )
        single_page_stage0_mapped = bool((on_device_only_ocr or is_deepseek) and (vision_mapped_answers or active_pages_meta) and len(active_router_pms) <= 1)
        on_device_zone_routed = bool(
            (on_device_only_ocr or is_deepseek)
            and len(zone_crops_by_q) >= max(2, int(len(rubric) * 0.55))
            and (bool(active_pages_meta) or len(fused_mapped) >= max(2, int(len(rubric) * 0.60)))
        )
        if has_deterministic_page_locks or is_local_vlm or single_page_stage0_mapped or on_device_zone_routed:
            # Pages carry printed booklet headers, single-sheet Stage 0 On-Device Hybrid OCR mapping,
            # or Offline Hybrid 3A visual zone crops: preserve spatial mapping directly!
            pre_mapped_out = fused_mapped
            pages_by_main_lock: dict[str, list[int]] = {}
            for m_pg in active_router_pms:
                pm_val = m_pg.get("explicitMainQuestion") or m_pg.get("continuedQuestion") or m_pg.get("inferredMainQuestion")
                p_idx = int(m_pg.get("globalIndex") or m_pg.get("pageNumber") or 0)
                if pm_val is not None and p_idx > 0:
                    pages_by_main_lock.setdefault(str(int(pm_val)), []).append(p_idx)
            for r_it in rubric:
                m_grp = split_question_hierarchy(r_it.questionNumber)[0]
                if m_grp and m_grp in pages_by_main_lock:
                    routed_pages_by_q[r_it.questionNumber] = list(
                        dict.fromkeys([*(routed_pages_by_q.get(r_it.questionNumber) or []), *pages_by_main_lock[m_grp]])
                    )
            routing_telemetry = {
                "invoked": False,
                "deterministicPageLocksUsed": has_deterministic_page_locks,
                "offlineHybridSpatialRouting": is_local_vlm,
                "lockedPageCount": len(active_router_pms),
            }
        else:
            pre_mapped_out, ai_routed_pages, routing_telemetry = route_and_verify_student_answers_with_ai(
                rubric=rubric,
                mapped_answers=fused_mapped,
                raw_student_text=raw_student_text,
                detected_stems=pre_stems_out,
                pages_meta=router_pages_meta,
                subject=subject,
                api_caller=api_caller,
                parse_json_fn=parse_json_object,
                progress_callback=progress_callback,
                label=label,
                scheme_text=scheme_text,
                vision_transcribed_pages=vision_transcribed_pages or None,
                crossed_out_snippets=all_vision_crossed_snippets or None,
            )
            for q_k, p_l in ai_routed_pages.items():
                routed_pages_by_q[q_k] = list(dict.fromkeys([*(routed_pages_by_q.get(q_k) or []), *p_l]))
            if routing_telemetry.get("invoked"):
                r_usage = routing_telemetry.get("usage") or {}
                total_in_tokens += int(r_usage.get("inputTokens", 0) or 0)
                total_out_tokens += int(r_usage.get("outputTokens", 0) or 0)
                total_reas_tokens += int(r_usage.get("reasoningTokens", 0) or 0)
                total_elapsed += float(routing_telemetry.get("elapsedSeconds", 0.0) or 0.0)
                api_calls.append(
                    {
                        "pass": "answer_belonging_router",
                        "call": len(api_calls),
                        "segmentsAnalyzed": routing_telemetry.get("segmentsAnalyzed", 0),
                        "reroutedCount": len(routing_telemetry.get("aiReroutes") or []),
                        "status": "ok",
                        "usage": r_usage,
                        "elapsedSeconds": routing_telemetry.get("elapsedSeconds", 0.0),
                    }
                )

    pre_mapped_out, routed_pages_by_q, explicit_blanks, pre_ai_reorg_telemetry = (
        reorganize_multipage_answers_before_grading(
            rubric=rubric,
            mapped_answers=pre_mapped_out,
            pages_meta=active_pages_meta or vision_candidate_pages,
            routed_pages_by_q=routed_pages_by_q,
            explicit_blanks=explicit_blanks,
            crossed_out_by_question=vision_crossed_by_q or None,
        )
    )
    active_continuation_mains = set(pre_ai_reorg_telemetry.get("multiPageMainQuestions") or [])

    paper_question_topics = [
        {"q": r.questionNumber, "topic": truncate_middle((r.questionStem or r.criteria or "").strip(), 95)}
        for r in rubric[:32]
    ]
    question_contexts = build_precision_question_contexts(
        rubric=rubric,
        student_text=raw_student_text,
        marker_specs_text=marker_specs_text,
        manual_context=manual_context,
        subject=subject,
        memory_rows=memory_rows,
        question_paper_text=question_paper_text,
        tolerance_percent=precision.numericTolerancePercent,
        vision_mapped_answers=vision_mapped_answers or None,
        vision_authoritative=False,
        has_multimodal_images=bool(active_pages_meta or (on_device_only_ocr and vision_candidate_pages)),
        vision_explicit_blanks=explicit_blanks or None,
        precomputed_mapped_answers=pre_mapped_out,
        precomputed_detected_stems=pre_stems_out,
        routed_answers_finalized=(pre_mapped_out is not None),
        crossed_out_by_question=vision_crossed_by_q or None,
    )
    propagate_ink_and_continuation_flags(
        question_contexts=question_contexts,
        pages_meta=(active_pages_meta or vision_candidate_pages),
        active_continuation_mains=active_continuation_mains,
    )

    # v4.4.0 Deterministic Vector Zero-Ink Blank Gate:
    # On born-digital PDF booklets with authoritative vector stylus ink extraction, any sub-question whose
    # anchored answer slot contains ZERO student ink strokes (and whose main question has no separate active
    # continuation page or routed text evidence) is deterministically blank (0 marks) — preventing VLMs from
    # ever awarding marks to printed question prompts, chemical equations, or 'Show that' target formulas!
    if zone_crops_by_q:
        active_cont_mains = {
            str(int(m.get("continuedQuestion")))
            for m in vision_candidate_pages
            if m.get("continuedQuestion") is not None and not m.get("isBlankContinuation")
        }
        for ctx in question_contexts:
            qk_norm = normalize_question_key(ctx.get("questionNumber"))
            zc = zone_crops_by_q.get(qk_norm)
            if not zc or not zc.get("vectorInkAuthoritative"):
                continue
            main_grp = str(ctx.get("mainQuestionGroup") or "")
            ans_src = str(ctx.get("answerSource") or "")
            has_text_ev = bool(
                str(ctx.get("studentAnswerEvidence") or "").strip()
                and ans_src not in {"empty", "unanswered-question", "global-start", "keyword-retrieval", "unheaded-keyword-recovery"}
            )
            slot_tall_enough = (float(zc.get("y_end", 0.0)) - float(zc.get("y_start", 0.0))) >= 0.020
            if slot_tall_enough and not zc.get("hasStudentInk") and not zc.get("hasContinuationMarker") and main_grp not in active_cont_mains and not has_text_ev:
                ctx.setdefault("deterministicSignals", {})["answerIsBlank"] = True
                ctx["deterministicSignals"]["vectorZeroStudentInk"] = True
                ctx["studentAnswerEvidence"] = ""

    if zone_crops_by_q:
        for ctx in question_contexts:
            qk_norm = normalize_question_key(ctx.get("questionNumber"))
            zc_g = zone_crops_by_q.get(qk_norm)
            if (
                (ctx.get("deterministicSignals") or {}).get("answerIsBlank")
                and str(ctx.get("answerSource") or "") in {"empty", "unanswered-question"}
                and str(ctx.get("questionNumber") or "") not in (explicit_blanks or [])
                and not (ctx.get("deterministicSignals") or {}).get("vectorZeroStudentInk")
                and zc_g
                and bool(zc_g.get("hasDedicatedSlot"))
                and not zc_g.get("isSharedTopGroupedWorkspace")
                and not zc_g.get("vectorZeroStudentInk")
                and (int(zc_g.get("studentOcrAlnumCount") or 0) >= 3 or int(zc_g.get("inkStrokeCount") or 0) >= 3)
            ):
                ctx["deterministicSignals"]["answerIsBlank"] = False
                ctx["explicitlyBlankQuestion"] = False
                z_txt_rec = str(zc_g.get("studentZoneText") or "").strip()
                if z_txt_rec and not str(ctx.get("studentAnswerEvidence") or "").strip():
                    ctx["studentAnswerEvidence"] = z_txt_rec
                    ctx["answerSource"] = "spatial-zone-ocr"
            if (ctx.get("deterministicSignals") or {}).get("answerIsBlank"):
                continue
            r_obj_g = ctx.get("rubricItem")
            ref_b64_g = str(getattr(r_obj_g, "referenceImageBase64", "") or "") if r_obj_g is not None else ""
            if zc_g and (zc_g.get("vectorStructureTopology") or zc_g.get("onDeviceVisualScan")):
                topo_sum = str((zc_g.get("vectorStructureTopology") or {}).get("summary") or "").strip()
                if topo_sum:
                    ctx.setdefault("deterministicSignals", {})["vectorStructureTopology"] = topo_sum
                od_scan = zc_g.get("onDeviceVisualScan") or {}
                if isinstance(od_scan, dict) and od_scan:
                    ctx["onDeviceVisualScanData"] = od_scan
                    ctx["vectorInkAuthoritative"] = bool(zc_g.get("vectorInkAuthoritative"))
                od_trans = str(od_scan.get("transcript") or "").strip() if isinstance(od_scan, dict) else ""
                if od_trans:
                    ctx.setdefault("deterministicSignals", {})["onDeviceVisualScan"] = od_trans
            if ref_b64_g:
                ctx.setdefault("deterministicSignals", {})["officialMarkSchemeDiagramAttached"] = True
            if not str(ctx.get("questionStem") or "").strip() and zc_g and zc_g.get("fullBookletStem"):
                ctx["questionStem"] = sanitize_question_stem_for_item(
                    str(zc_g["fullBookletStem"]),
                    str(ctx.get("questionNumber") or ""),
                )[:800]

    if getattr(precision, "enableLocalGraphCv", True) and (zone_crops_by_q or vision_candidate_pages):
        single_page_fallback_b = (
            (vision_candidate_pages[0].get("rawPngBytes") or vision_candidate_pages[0].get("pngBytes"))
            if len(vision_candidate_pages) == 1
            else None
        )
        for ctx in question_contexts:
            qk_norm = normalize_question_key(ctx.get("questionNumber"))
            crop_entry = zone_crops_by_q.get(qk_norm)
            use_auth_crop = bool(crop_entry and crop_entry.get("vectorInkAuthoritative"))
            raw_crop_b = ((crop_entry.get("cropBytes") or crop_entry.get("cropPngBytes")) if use_auth_crop else None) or single_page_fallback_b
            if not raw_crop_b:
                continue
            stem_crit = f"{ctx.get('questionStem', '')} {ctx.get('criteria', '')}"
            is_matching = bool(
                re.search(r"(?i)\b(?:match|matching|draw\s+(?:one\s+|a\s+)?line|connect\s+each|pair\s+each)\b", stem_crit)
            )
            is_argand = bool(re.search(r"(?i)\b(?:argand|half-line|locus|ray|polar)\b", stem_crit))
            is_curve = bool(re.search(r"(?i)\b(?:sketch|parabola|curve|turning\s+point|concave|asymptote|intercept)\b", stem_crit))
            if not (is_matching or is_argand or is_curve):
                continue
            if is_matching:
                match_res = analyze_bipartite_matching_on_device(raw_crop_b)
                if match_res and match_res.get("summary"):
                    ctx["graphCvDiagnostic"] = match_res
                    ctx.setdefault("deterministicSignals", {})["openCvGraphAnalysis"] = match_res["summary"]
                    ctx["deterministicSignals"]["answerIsBlank"] = False
                    cur_ev = str(ctx.get("studentAnswerEvidence") or "").strip()
                    if "[Matching Lines]" not in cur_ev:
                        ctx["studentAnswerEvidence"] = f"{match_res['summary']}\n{cur_ev}".strip()
                    if match_res["summary"] not in raw_student_text:
                        raw_student_text = f"{raw_student_text}\n{match_res['summary']}".strip()
            elif is_argand:
                bgr = decode_image_bytes_bgr(raw_crop_b)
                if bgr is not None:
                    ray_res = analyze_argand_or_polar_rays(bgr)
                    if ray_res.ray_angles_deg:
                        ctx["graphCvDiagnostic"] = {
                            "targetType": "argand_locus",
                            "verified": True,
                            "summary": f"Argand Ray CV angles: {ray_res.summary}",
                        }
                        ctx.setdefault("deterministicSignals", {})["openCvGraphAnalysis"] = ctx["graphCvDiagnostic"]["summary"]
            elif is_curve:
                curve_diag = analyze_calibrated_curve_on_device(raw_crop_b)
                if curve_diag and curve_diag.get("summary"):
                    ctx["graphCvDiagnostic"] = curve_diag
                    ctx.setdefault("deterministicSignals", {})["openCvGraphAnalysis"] = curve_diag["summary"]
                    cur_ev_c = str(ctx.get("studentAnswerEvidence") or "").strip()
                    if curve_diag["summary"] not in cur_ev_c:
                        ctx["studentAnswerEvidence"] = f"[Chart/Graph] {curve_diag['summary']}\n{cur_ev_c}".strip()
                    if curve_diag["summary"] not in raw_student_text:
                        raw_student_text = f"{raw_student_text}\n[Chart/Graph] {curve_diag['summary']}".strip()

    work_format_profile = detect_work_format_profile(
        scheme_text,
        raw_student_text,
        exam_board=precision.examBoard,
    )
    warnings = [
        warning
        for warning in unique_list([*base_warnings, *verifier_result.warnings])
        if not str(warning).startswith("Estimated score differs from the review target")
    ]
    if not work_format_profile.get("isOfficialFormat"):
        fmt_reminder = (
            "通用格式提示：已启用全题型兼容批改模式。若有官方标准试卷与评分标准（Mark Scheme）格式，推荐优先按官方格式上传以获得最高采分点对齐精度。"
            if str(report_language or "").lower().startswith("zh")
            else "Universal Format Reminder: Compatible universal grading applied. Uploading in official exam-board paper and mark-scheme format is recommended whenever available for peak precision."
        )
        warnings = [w for w in warnings if not str(w).startswith(("Universal Format Reminder:", "通用格式提示："))]
        warnings.append(fmt_reminder)
    if not raw_student_text.strip() and not student_page_images:
        warnings.append("No readable student answer text was extracted.")
    elif not filtered_student_text.strip() and not student_page_images:
        warnings.append("Only printed exam/question-paper text or boilerplate was detected after strict filtering; answers were treated as blank.")
    elif removed_prompt_lines:
        warnings.append(f"Filtered {removed_prompt_lines} printed prompt/boilerplate line(s) before precision grading.")

    raw_batch_env = env_int("GRADEFORGE_AI_QUESTIONS_PER_CALL", 0)
    if raw_batch_env > 0:
        batch_size = max(1, min(25, raw_batch_env))
    elif is_local_vlm:
        batch_size = 1
    elif on_device_only_ocr or skip_images_for_token_economy:
        batch_size = 8
    elif is_deepseek and not is_deepseek_text_only:
        # Token-optimized Single-Pass Hybrid Multimodal Vision: 2-3 main questions (~6 sub-questions) per batch (~3-5 calls/paper)
        batch_size = 6
    elif has_handwriting_overlay:
        # Keep handwritten math batches focused (1-2 main questions per call) so every relevant page image fits cleanly
        batch_size = 3
    else:
        batch_size = 5 if is_gemini else 4
    batches = _group_contexts_into_batches(
        question_contexts,
        batch_size=batch_size,
        single_item_batches=(is_local_vlm and raw_batch_env <= 0),
    )
    total_batches = len(batches)

    breakdown: list[BreakdownItem] = []
    prior_subparts_ledger: list[dict[str, Any]] = []
    fallback_questions: list[str] = []
    paper_show_that_penalized: set[str] = set()

    def _activate_and_run_on_device_fallback(cur_batch: list[dict[str, Any]], idx_call: int, reason_msg: str) -> bool:
        nonlocal effective_provider, effective_model, is_local_vlm, is_gemini, is_kimi, is_deepseek, is_deepseek_text_only
        nonlocal active_pages_meta, label, insufficient_token_fallback, ai_question_count, json_repair_count
        nonlocal total_elapsed, total_in_tokens, total_out_tokens, total_reas_tokens
        if not insufficient_token_fallback.get("triggered"):
            fb_prof = resolve_on_device_fallback_grader_profile(allow_custom_caller=(orig_api_caller is not call_api_chat))
            if not fb_prof:
                return False
            prev_auth = f"{effective_provider}:{effective_model}"
            insufficient_token_fallback = {"triggered": True, "fromAuthority": prev_auth, "toAuthority": f"local_vlm:{fb_prof}", "failedAtBatch": idx_call, "reason": reason_msg[:240]}
            effective_provider, effective_model, is_local_vlm = "local_vlm", fb_prof, True
            is_gemini = is_kimi = is_deepseek = is_deepseek_text_only = False
            active_pages_meta, label = vision_candidate_pages, f"Offline Hybrid 3A (local_vlm:{fb_prof})"
            warnings.append(f"Cloud model {prev_auth} reported insufficient tokens/balance ({reason_msg[:120]}); automatically completed marking with On-Device Offline Hybrid 3A (local_vlm:{fb_prof}, 0 cloud tokens).")
        fb_rows, fb_warns, fb_calls, fb_u, fb_rep, fb_el = grade_batch_with_on_device_fallback(
            batch=cur_batch, local_profile=effective_model, subject=subject, report_language=report_language, precision=precision,
            raw_student_text=raw_student_text, vision_candidate_pages=vision_candidate_pages, routed_pages_by_q=routed_pages_by_q,
            zone_crops_by_q=zone_crops_by_q, prior_subparts_ledger=prior_subparts_ledger, verifier_result=verifier_result,
            paper_show_that_penalized=paper_show_that_penalized, api_caller=orig_api_caller, call_index=idx_call,
            total_batches=total_batches, progress_callback=progress_callback,
        )
        breakdown.extend(fb_rows); warnings.extend(fb_warns); api_calls.extend(fb_calls)
        ai_question_count += len(fb_rows); json_repair_count += fb_rep; total_elapsed += fb_el
        total_in_tokens += fb_u["inputTokens"]; total_out_tokens += fb_u["outputTokens"]; total_reas_tokens += fb_u["reasoningTokens"]
        return True

    max_pages_attached = 3 if (is_gemini and (has_handwriting_overlay or has_visual_graphics)) else (2 if is_gemini else 6)
    attach_images = [m["pngBytes"] for m in active_pages_meta[:max_pages_attached]]
    sent_page_indices: set[int] = set()
    img_cache: dict[tuple[str, str], bytes] = {}

    def _add_usage(u_raw: Any) -> dict[str, int]:
        nonlocal total_in_tokens, total_out_tokens, total_reas_tokens
        cnts = extract_token_counts(u_raw if isinstance(u_raw, dict) else None)
        in_t, out_t, reas_t, tot_t = cnts["promptTokens"], cnts["completionTokens"], cnts["reasoningTokens"], cnts["totalTokens"]
        total_in_tokens += in_t; total_out_tokens += out_t; total_reas_tokens += reas_t
        return {"inputTokens": in_t, "outputTokens": out_t, "reasoningTokens": reas_t, "totalTokens": tot_t}

    def _compress_cached(raw_img: bytes, mode: str) -> bytes:
        key = (hashlib.sha1(raw_img).hexdigest(), mode)
        cached = img_cache.get(key)
        if cached is not None:
            return cached
        out = (
            _prepare_image_for_local_vlm(raw_img)
            if mode == "local"
            else (_compress_exam_page_for_cloud_vision(raw_img) if mode == "deepseek" else _compress_image_for_gemini(raw_img, high_detail=(mode == "gemini_hi")))
        )
        img_cache[key] = out
        return out

    def _postprocess_graded_rows(ctxs: list[dict[str, Any]], graded_rows: list[BreakdownItem]) -> None:
        for b_ctx, r_item in zip(ctxs, graded_rows):
            if (b_ctx.get("deterministicSignals") or {}).get("vectorZeroStudentInk"):
                r_item.marks, r_item.confidence, r_item.evidence = 0.0, 0.98, []
                for pt_d in r_item.pointLedger:
                    pt_d.awardedMarks, pt_d.status, pt_d.verbatimQuote, pt_d.rationale = 0.0, "not_awarded", "", "Blank answer zone (no student ink)."
                r_item.reasoning = "Blank answer zone below printed stem (0 student ink strokes)."
                r_item.studentComment = "Question left unattempted."
            ans_for_ecf = str(r_item.scannedAnswer or b_ctx.get("studentAnswerEvidence") or "")
            ecf_binding = build_ecf_numeric_bindings(question_number=r_item.questionNumber, scheme_numbers=list(b_ctx.get("requiredNumbers") or []), student_answer=ans_for_ecf)
            alg_student = extract_subpart_algebraic_bindings(ans_for_ecf)
            alg_scheme = extract_subpart_algebraic_bindings(str(b_ctx.get("criteria") or ""))
            prior_entry: dict[str, Any] = {"questionNumber": r_item.questionNumber, "mainQuestionGroup": b_ctx.get("mainQuestionGroup", ""), "awardedMarks": r_item.marks, "maxMarks": r_item.maxQuestionMarks, "studentAnswerSnippet": ans_for_ecf[:280]}
            if ecf_binding:
                prior_entry["numericDeviationForECF"] = ecf_binding
            if alg_student or alg_scheme:
                prior_entry["algebraicBindingsForECF"] = {"student": alg_student, "scheme": alg_scheme}
            prior_subparts_ledger.append(prior_entry)

    annotate_contexts_with_checkmark_signals(question_contexts, pages_meta=active_pages_meta, routed_pages_by_q=routed_pages_by_q, zone_crops_by_q=zone_crops_by_q)
    emitted_failover_sources: set[str] = set()
    emitted_failover_pairs: set[tuple[str, str]] = set()
    for call_index, batch in enumerate(batches, start=1):
        batch_questions = [str(ctx["questionNumber"]) for ctx in batch]
        if insufficient_token_fallback.get("triggered") or (not is_local_vlm and observed_token_exhaustion and getattr(precision, "fallbackToOnDeviceWhenTokensInsufficient", True)):
            if _activate_and_run_on_device_fallback(batch, call_index, (observed_token_exhaustion[0] if observed_token_exhaustion else "insufficient tokens")):
                continue
        # Fast-skip API call if every question in this batch is completely blank (or vector zero-ink)
        if all((ctx.get("deterministicSignals") or {}).get("vectorZeroStudentInk") for ctx in batch) or (
            not attach_images and all((ctx.get("deterministicSignals") or {}).get("answerIsBlank") for ctx in batch)
        ):
            for ctx in batch:
                row, _ = finalize_question_breakdown_item(
                    raw_row={},
                    context=ctx,
                    full_student_text=raw_student_text,
                    precision=precision,
                    verifier_item=verifier_row(str(ctx["questionNumber"]), verifier_result),
                )
                breakdown.append(row)
                ai_question_count += 1
            continue

        batch_images, batch_page_idxs = _select_images_for_batch(
            batch=batch,
            raw_student_text=raw_student_text,
            pages_meta=active_pages_meta,
            call_index=call_index,
            total_batches=total_batches,
            routed_pages_by_q=routed_pages_by_q,
            zone_crops_by_q=zone_crops_by_q,
            enable_high_dpi_roi=bool(getattr(precision, "enableTargetedHighDpiRecrop", True)),
        )
        if is_local_vlm and batch_images:
            batch_images = [_compress_cached(img, "local") for img in batch_images[:2]]
            batch_page_idxs = batch_page_idxs[:2]
        elif (is_gemini or is_kimi or (is_deepseek and not is_deepseek_text_only)) and batch_images:
            has_graphic_card = any(
                bool((c.get("deterministicSignals") or {}).get("officialMarkSchemeDiagramAttached"))
                or bool((c.get("deterministicSignals") or {}).get("vectorStructureTopology"))
                for c in batch
            )
            max_b_imgs = (
                min(8, max(5, len(batch) + 2))
                if (hybrid_visual_layer_active or has_graphic_card or is_deepseek)
                else 3
            )
            if is_deepseek:
                batch_images = [_compress_cached(img, "deepseek") for img in batch_images[:max_b_imgs]]
            else:
                g_mode = "gemini_hi" if (hybrid_visual_layer_active or has_handwriting_overlay or has_visual_graphics or has_graphic_card) else "gemini_lo"
                batch_images = [_compress_cached(img, g_mode) for img in batch_images[:max_b_imgs]]
            batch_page_idxs = batch_page_idxs[:max_b_imgs]
        sent_page_indices.update(batch_page_idxs)

        if is_local_vlm:
            prompt = build_local_vlm_lean_grading_prompt(
                subject=subject,
                report_language=report_language,
                precision=precision,
                question_contexts=batch,
                prior_subparts=[
                    p for p in prior_subparts_ledger[-3:]
                    if str(p.get("mainQuestionGroup") or "") == str(batch[0].get("mainQuestionGroup") or "")
                ] if precision.allowErrorCarriedForward else [],
                has_attached_images=bool(batch_images),
            )
        else:
            prompt = build_precision_grading_prompt(
                subject=subject,
                max_marks=max_marks,
                question_paper_text=question_paper_text,
                marker_specs_text=marker_specs_text,
                manual_context=manual_context,
                report_language=report_language,
                precision=precision,
                question_contexts=batch,
                prior_subparts=prior_subparts_ledger[-6:] if precision.allowErrorCarriedForward else [],
                has_attached_images=bool(batch_images),
                compact_mode=(is_gemini or is_local_vlm or on_device_only_ocr or is_deepseek),
                paper_question_topics=paper_question_topics,
            )
        prompt_tokens_est = approx_tokens(prompt)
        stage = (
            f"{label} [{precision.reasoningEffort}]: Pass 1 Examiner grading Q{', '.join(batch_questions)} "
            f"({call_index}/{total_batches}, ~{prompt_tokens_est} tokens)..."
        )
        emit_progress(progress_callback, stage)
        log(stage)
        started = time.perf_counter()

        try:
            payload, repaired, raw_chars, call_meta = _invoke_json_with_repair(
                prompt=prompt,
                system_prompt=(
                    f"You are GradeForge's Chief Examiner powered by {effective_model}. "
                    "Reason like an experienced human Chief Examiner: evaluate mathematical/scientific meaning and atomic mark points "
                    "accurately from the attached visual script and mark scheme without rigid literal string matching. Return valid JSON only."
                ),
                question_count=len(batch),
                effort=precision.reasoningEffort,
                images=batch_images or None,
                api_caller=api_caller,
            )
            prev_id = f"{effective_provider}:{effective_model}"
            if call_meta.get("provider"):
                effective_provider = str(call_meta["provider"])
            if call_meta.get("model"):
                effective_model = str(call_meta["model"])
            new_id = f"{effective_provider}:{effective_model}"
            is_gemini = effective_provider.lower() == "gemini"
            is_kimi = effective_provider.lower() == "kimi"
            is_deepseek = effective_provider.lower() == "deepseek"
            is_deepseek_text_only = is_deepseek and not is_deepseek_vision_model(effective_model)
            is_local_vlm = effective_provider.lower() == "local_vlm"
            prov_title = (
                "Offline Hybrid 3A"
                if is_local_vlm
                else ("Gemini" if is_gemini else ("Kimi" if is_kimi else ("DeepSeek" if is_deepseek else "ChatGPT")))
            )
            label = f"{prov_title} ({effective_provider}:{effective_model})"
            if new_id != prev_id:
                log(f"Auto-cascaded from {prev_id} to active model {new_id} due to upstream demand/availability.")
                fo_src = str(call_meta.get("failoverFrom") or "").strip()
                if fo_src:
                    emitted_failover_sources.add(fo_src)
                    if (fo_src, new_id) not in emitted_failover_pairs:
                        emitted_failover_pairs.add((fo_src, new_id))
                        if fo_src.startswith("deepseek:"):
                            warnings.append(
                                f"Selected DeepSeek model ({fo_src}) was unavailable (e.g. HTTP 402 Insufficient Balance); "
                                f"automatically completed marking with {new_id}."
                            )
                        elif fo_src.startswith("kimi:"):
                            warnings.append(
                                f"Selected Kimi model ({fo_src}) returned upstream HTTP 429 / Insufficient Balance; "
                                f"automatically completed marking on Hybrid Local Vision + {new_id} (top up Kimi balance or switch model anytime)."
                            )
            elapsed = time.perf_counter() - started
            total_elapsed += elapsed
            if repaired:
                json_repair_count += 1
            usage = _add_usage(call_meta.get("usage"))

            # Detect if the model collapsed or omitted sub-questions (e.g. omitting 2(B) in a multi-part batch) and retry them directly
            initial_rows_raw = _payload_rows(payload)
            if len(initial_rows_raw) < len(batch):
                returned_keys = {
                    normalize_question_key(r.get("questionNumber"))
                    for r in initial_rows_raw
                    if isinstance(r, dict) and r.get("questionNumber") is not None
                }
                omitted_ctxs = [
                    c
                    for c in batch
                    if normalize_question_key(c["questionNumber"]) not in returned_keys
                    and (not (c.get("deterministicSignals") or {}).get("answerIsBlank") or bool(batch_images))
                ]
                merged_rows_list = list(initial_rows_raw)
                step_sz = 1 if is_local_vlm else 3
                for r_start in range(0, len(omitted_ctxs), step_sz):
                    sub_omitted = omitted_ctxs[r_start : r_start + step_sz]
                    if not sub_omitted:
                        continue
                    try:
                        retry_imgs, _ = _select_images_for_batch(
                            batch=sub_omitted,
                            raw_student_text=raw_student_text,
                            pages_meta=active_pages_meta,
                            call_index=call_index,
                            total_batches=total_batches,
                            routed_pages_by_q=routed_pages_by_q,
                            zone_crops_by_q=zone_crops_by_q,
                        )
                        if is_local_vlm and retry_imgs:
                            retry_imgs = [_compress_cached(img, "local") for img in retry_imgs[:2]]
                        elif is_deepseek and retry_imgs:
                            retry_imgs = [_compress_cached(img, "deepseek") for img in retry_imgs[:3]]
                        elif is_gemini and retry_imgs:
                            retry_imgs = [_compress_cached(img, "gemini_lo") for img in retry_imgs[:2]]
                        if is_local_vlm:
                            retry_prompt = build_local_vlm_lean_grading_prompt(
                                subject=subject,
                                report_language=report_language,
                                precision=precision,
                                question_contexts=sub_omitted,
                                prior_subparts=prior_subparts_ledger[-2:] if precision.allowErrorCarriedForward else [],
                                has_attached_images=bool(retry_imgs),
                            )
                        else:
                            retry_prompt = build_precision_grading_prompt(
                                subject=subject,
                                max_marks=max_marks,
                                question_paper_text=question_paper_text,
                                marker_specs_text=marker_specs_text,
                                manual_context=manual_context,
                                report_language=report_language,
                                precision=precision,
                                question_contexts=sub_omitted,
                                prior_subparts=prior_subparts_ledger[-4:] if precision.allowErrorCarriedForward else [],
                                has_attached_images=bool(retry_imgs),
                                compact_mode=(is_gemini or on_device_only_ocr or is_deepseek),
                            )
                        r_started = time.perf_counter()
                        r_payload, r_repaired, _r_chars, r_meta = _invoke_json_with_repair(
                            prompt=retry_prompt,
                            system_prompt=(
                                f"You are GradeForge's Chief Examiner powered by {effective_model}. "
                                f"Return a breakdown entry for EVERY requested questionNumber ({', '.join(str(x['questionNumber']) for x in sub_omitted)}). "
                                "Never merge or skip sub-questions. Return valid JSON only."
                            ),
                            question_count=len(sub_omitted),
                            effort=precision.reasoningEffort,
                            images=retry_imgs or None,
                            api_caller=api_caller,
                        )
                        total_elapsed += time.perf_counter() - r_started
                        if r_repaired:
                            json_repair_count += 1
                        _add_usage(r_meta.get("usage"))
                        r_rows = _payload_rows(r_payload)
                        if len(r_rows) == len(sub_omitted):
                            for s_ctx, r_item in zip(sub_omitted, r_rows):
                                if isinstance(r_item, dict) and not r_item.get("questionNumber"):
                                    r_item["questionNumber"] = s_ctx["questionNumber"]
                        merged_rows_list.extend(r_rows)
                    except Exception as retry_exc:
                        log(f"Omitted sub-question retry skipped: {retry_exc}", "WARN")
                if len(merged_rows_list) > len(initial_rows_raw):
                    payload = dict(payload)
                    payload["breakdown"] = merged_rows_list

            rows, row_warnings = payload_to_breakdown(
                payload=payload,
                question_contexts=batch,
                student_text=raw_student_text,
                verifier_result=verifier_result,
                precision=precision,
                parent_show_that_penalized=paper_show_that_penalized,
            )
            if not is_local_vlm:
                rows, row_warnings, _om_reps = retry_omitted_pass1_rows(
                    batch=batch, rows=rows, row_warnings=row_warnings,
                    select_images_fn=lambda b: _select_images_for_batch(batch=b, raw_student_text=raw_student_text, pages_meta=active_pages_meta, call_index=call_index, total_batches=total_batches, routed_pages_by_q=routed_pages_by_q, zone_crops_by_q=zone_crops_by_q)[0],
                    subject=subject, max_marks=max_marks, question_paper_text=question_paper_text, marker_specs_text=marker_specs_text,
                    manual_context=manual_context, report_language=report_language, precision=precision, prior_subparts_ledger=prior_subparts_ledger,
                    compact_mode=(is_gemini or on_device_only_ocr or is_deepseek), paper_question_topics=paper_question_topics,
                    effective_model=effective_model, api_caller=api_caller, raw_student_text=raw_student_text,
                    verifier_result=verifier_result, paper_show_that_penalized=paper_show_that_penalized, add_usage_fn=_add_usage,
                )
                json_repair_count += _om_reps
            _postprocess_graded_rows(batch, rows)
            breakdown.extend(rows)
            warnings.extend(row_warnings)
            ai_question_count += len(rows)

            api_calls.append(
                {
                    "pass": "examiner_pass_1",
                    "call": call_index,
                    "questions": batch_questions,
                    "status": "ok",
                    "promptTokensEstimate": prompt_tokens_est,
                    "usage": usage,
                    "rawOutputChars": raw_chars,
                    "elapsedSeconds": round(elapsed, 2),
                    "jsonRepaired": repaired,
                }
            )
            log(f"{label} finished Pass 1 Q{', '.join(batch_questions)} in {elapsed:.1f}s ({raw_chars} chars).")
            emit_progress(
                progress_callback,
                f"Completed Pass 1 Q{', '.join(batch_questions)} ({call_index}/{total_batches}).",
            )
        except Exception as exc:
            elapsed = time.perf_counter() - started
            total_elapsed += elapsed
            err_msg = str(exc)
            if not is_local_vlm and getattr(precision, "fallbackToOnDeviceWhenTokensInsufficient", True) and is_insufficient_tokens_or_quota_error(exc):
                if _activate_and_run_on_device_fallback(batch, call_index, err_msg):
                    continue
            # Immediately surface fatal auth / permission errors without burning quota on splits
            if any(tok in err_msg for tok in ("API key is not configured", "HTTP 401", "HTTP 403")):
                fallback_questions.extend(batch_questions)
                api_calls.append(
                    {
                        "pass": "examiner_pass_1",
                        "call": call_index,
                        "questions": batch_questions,
                        "status": "error",
                        "elapsedSeconds": round(elapsed, 2),
                        "error": err_msg,
                    }
                )
                log(f"{label} error on Q{', '.join(batch_questions)}: {exc}", "ERROR")
                raise RuntimeError(f"{label} failed while marking Q{', '.join(batch_questions)}: {exc}") from exc

            # Automatic 1-question lean recovery when a batch (or single local VLM question) hits a transient JSON/context error
            split_recovered = False
            if len(batch) >= 2 or is_local_vlm:
                log(
                    f"{label} batch Q{', '.join(batch_questions)} hit error ({err_msg}); retrying one question at a time...",
                    "WARNING",
                )
                split_rows: list[BreakdownItem] = []
                split_warnings: list[str] = []
                local_batch_fails = 0
                for sub_idx, sub_ctx in enumerate(batch):
                    sub_q = str(sub_ctx["questionNumber"])
                    sub_started = time.perf_counter()
                    try:
                        sub_imgs, _ = _select_images_for_batch(
                            batch=[sub_ctx],
                            raw_student_text=raw_student_text,
                            pages_meta=active_pages_meta,
                            call_index=call_index,
                            total_batches=total_batches,
                            routed_pages_by_q=routed_pages_by_q,
                            zone_crops_by_q=zone_crops_by_q,
                        )
                        if is_local_vlm and sub_imgs:
                            # On retry, send only the primary cropped zone image to guarantee maximum JSON stability
                            sub_imgs = [_compress_cached(sub_imgs[0], "local")]
                        elif is_deepseek and sub_imgs:
                            sub_imgs = [_compress_cached(im, "deepseek") for im in sub_imgs[:2]]
                        elif is_gemini and sub_imgs:
                            g_sub_mode = "gemini_hi" if (has_handwriting_overlay or has_visual_graphics) else "gemini_lo"
                            sub_imgs = [_compress_cached(im, g_sub_mode) for im in sub_imgs[:2]]
                        if is_local_vlm:
                            sub_prompt = build_local_vlm_lean_grading_prompt(
                                subject=subject,
                                report_language=report_language,
                                precision=precision,
                                question_contexts=[sub_ctx],
                                prior_subparts=[],
                                has_attached_images=bool(sub_imgs),
                            )
                        else:
                            sub_prompt = build_precision_grading_prompt(
                                subject=subject,
                                max_marks=max_marks,
                                question_paper_text=question_paper_text,
                                marker_specs_text=marker_specs_text,
                                manual_context=manual_context,
                                report_language=report_language,
                                precision=precision,
                                question_contexts=[sub_ctx],
                                prior_subparts=prior_subparts_ledger[-4:] if precision.allowErrorCarriedForward else [],
                                has_attached_images=bool(sub_imgs),
                                compact_mode=(is_gemini or on_device_only_ocr or is_deepseek),
                                paper_question_topics=paper_question_topics,
                            )
                        sub_payload, sub_repaired, sub_chars, sub_meta = invoke_json_with_transient_backoff(
                            prompt=sub_prompt,
                            system_prompt=f"You are GradeForge's Chief Examiner powered by {effective_model}. Score Q{sub_q} strictly and output a single concise valid JSON object only.",
                            question_count=1, effort=precision.reasoningEffort, images=sub_imgs or None,
                            api_caller=api_caller, label_q=sub_q, max_attempts=3,
                        )
                        sub_elapsed = time.perf_counter() - sub_started
                        total_elapsed += sub_elapsed
                        if sub_repaired:
                            json_repair_count += 1
                        s_usage = _add_usage(sub_meta.get("usage"))
                        s_rows, s_warns = payload_to_breakdown(
                            payload=sub_payload,
                            question_contexts=[sub_ctx],
                            student_text=raw_student_text,
                            verifier_result=verifier_result,
                            precision=precision,
                            parent_show_that_penalized=paper_show_that_penalized,
                        )
                        _postprocess_graded_rows([sub_ctx], s_rows)
                        split_rows.extend(s_rows)
                        split_warnings.extend(s_warns)
                        api_calls.append(
                            {
                                "pass": "examiner_pass_1",
                                "call": f"{call_index}.{sub_q}",
                                "questions": [sub_q],
                                "status": "ok",
                                "usage": s_usage,
                                "rawOutputChars": sub_chars,
                                "elapsedSeconds": round(sub_elapsed, 2),
                                "jsonRepaired": sub_repaired,
                                "splitRecovery": True,
                            }
                        )
                    except Exception as sub_exc:
                        total_elapsed += time.perf_counter() - sub_started
                        if not is_local_vlm and getattr(precision, "fallbackToOnDeviceWhenTokensInsufficient", True) and is_insufficient_tokens_or_quota_error(sub_exc):
                            if split_rows:
                                breakdown.extend(split_rows); warnings.extend(split_warnings); ai_question_count += len(split_rows)
                            if _activate_and_run_on_device_fallback(batch[sub_idx:], call_index, str(sub_exc)):
                                split_rows = []; split_recovered = True; break
                        local_batch_fails += 1
                        fallback_questions.append(sub_q)
                        split_warnings.append(
                            f"Q{sub_q}: AI structured output could not be parsed ({sub_exc}); used conservative fallback."
                        )
                        log(f"Split recovery fallback for Q{sub_q}: {sub_exc}", "WARNING")
                        fb_row = fallback_row_for_context(_ensure_rich_context(sub_ctx), verifier_result)
                        fb_row.confidence = 0.0
                        fb_row.reviewFlag = True
                        split_rows.append(fb_row)
                if split_rows and (local_batch_fails < len(batch) or ai_question_count > 0):
                    breakdown.extend(split_rows)
                    warnings.extend(split_warnings)
                    ai_question_count += (len(batch) - local_batch_fails)
                    split_recovered = True

            if split_recovered:
                emit_progress(
                    progress_callback,
                    f"Completed Pass 1 Q{', '.join(batch_questions)} via single-question recovery ({call_index}/{total_batches}).",
                )
                continue

            if ai_question_count > 0:
                fallback_questions.extend(batch_questions)
                api_calls.append(
                    {
                        "pass": "examiner_pass_1",
                        "call": call_index,
                        "questions": batch_questions,
                        "status": "fallback",
                        "elapsedSeconds": round(elapsed, 2),
                        "error": err_msg,
                    }
                )
                warnings.append(
                    f"Batch Q{', '.join(batch_questions)} fell back after non-fatal AI error: {err_msg}"
                )
                log(f"{label} batch Q{', '.join(batch_questions)} recovered via fallback after error: {exc}", "WARNING")
                for ctx in batch:
                    breakdown.append(fallback_row_for_context(_ensure_rich_context(ctx), verifier_result))
                continue

            fallback_questions.extend(batch_questions)
            api_calls.append(
                {
                    "pass": "examiner_pass_1",
                    "call": call_index,
                    "questions": batch_questions,
                    "status": "error",
                    "elapsedSeconds": round(elapsed, 2),
                    "error": err_msg,
                }
            )
            log(f"{label} error on Q{', '.join(batch_questions)}: {exc}", "ERROR")
            raise RuntimeError(f"{label} failed while marking Q{', '.join(batch_questions)}: {exc}") from exc

    breakdown, escalation_summary, esc_warnings, esc_call, esc_elapsed = run_deepseek_text_escalation_pass(
        breakdown=breakdown,
        question_contexts=question_contexts,
        precision=precision,
        raw_student_text=raw_student_text,
        verifier_result=verifier_result,
        parent_show_that_penalized=paper_show_that_penalized,
        orig_api_caller=orig_api_caller,
        is_local_vlm=is_local_vlm,
        next_call_index=len(api_calls) + 1,
    )
    total_elapsed += esc_elapsed
    warnings.extend(esc_warnings)
    if esc_call:
        _add_usage(esc_call.get("usage"))
        api_calls.append(esc_call)

    # Pass 1.75: Targeted 1800px High-DPI ROI re-crop for uncertain or margin-digit near-miss sub-questions
    breakdown, high_dpi_recrop_summary, recrop_warnings, recrop_calls, recrop_elapsed, recrop_repairs = (
        run_targeted_high_dpi_recrop_pass(
            breakdown=breakdown,
            question_contexts=question_contexts,
            pages_meta=active_pages_meta,
            routed_pages_by_q=routed_pages_by_q,
            zone_crops_by_q=zone_crops_by_q,
            subject=subject,
            max_marks=max_marks,
            question_paper_text=question_paper_text,
            marker_specs_text=marker_specs_text,
            manual_context=manual_context,
            report_language=report_language,
            precision=precision,
            raw_student_text=raw_student_text,
            verifier_result=verifier_result,
            parent_show_that_penalized=paper_show_that_penalized,
            api_caller=api_caller,
            is_local_vlm=is_local_vlm,
            compact_mode=(is_gemini or is_local_vlm or on_device_only_ocr or is_deepseek),
            max_recrops=2 if is_local_vlm else 6,
            progress_callback=progress_callback,
            label=label,
        )
    )
    total_elapsed += recrop_elapsed
    json_repair_count += recrop_repairs
    warnings.extend(recrop_warnings)
    for rc_call in recrop_calls:
        rc_call["call"] = len(api_calls) + 1
        _add_usage(rc_call.get("usage"))
        api_calls.append(rc_call)

    # Pass 2: Senior Moderator Verification / Uncertainty-Gated Micro-Moderation
    frugal_mod = is_gemini or effective_provider == "gemini" or is_deepseek or on_device_only_ocr
    breakdown, moderation_summary, mod_warnings, mod_call, mod_elapsed = run_postpass_senior_moderation(
        breakdown=breakdown,
        question_contexts=question_contexts,
        subject=subject,
        report_language=report_language,
        precision=precision,
        raw_student_text=raw_student_text,
        verifier_result=verifier_result,
        api_caller=api_caller,
        pages_meta=active_pages_meta,
        routed_pages_by_q=routed_pages_by_q,
        zone_crops_by_q=zone_crops_by_q,
        is_local_vlm=is_local_vlm,
        frugal_mod=frugal_mod,
        progress_callback=progress_callback,
        label=label,
        next_call_index=len(api_calls) + 1,
    )
    total_elapsed += mod_elapsed
    warnings.extend(mod_warnings)
    if mod_call:
        _add_usage(mod_call.get("usage"))
        api_calls.append(mod_call)

    breakdown, sibling_ft_promoted, sibling_ft_warnings = apply_sibling_symbolic_ft_reconciliation(
        breakdown=breakdown,
        question_contexts=question_contexts,
        precision=precision,
        raw_student_text=raw_student_text,
        verifier_result=verifier_result,
        parent_show_that_penalized=paper_show_that_penalized,
    )
    warnings.extend(sibling_ft_warnings)

    breakdown, reconciliation_warnings, reconciled_questions = reconcile_with_verifier(
        breakdown=breakdown,
        verifier_result=verifier_result,
        student_text=raw_student_text,
    )
    warnings.extend(reconciliation_warnings)

    total = round_to_granularity(sum(row.marks for row in breakdown), precision.markGranularity)
    if total > max_marks:
        warnings.append("Sum of question marks exceeded declared paper maximum; clamped to maximum.")
        total = max_marks

    if expected_total_score is not None and abs(total - expected_total_score) > max(1.5, max_marks * 0.12):
        warnings.append(f"Awarded score ({total:g}) differs from calibration target ({expected_total_score:g}) by {abs(total - expected_total_score):g} marks.")

    documents = list(student_documents)
    documents.append(mark_scheme_document)
    if question_paper_document:
        documents.append(question_paper_document)
    if marker_specs_document:
        documents.append(marker_specs_document)

    req_provider = str(provider.get("provider") or "local_vlm")
    req_model = str(provider.get("model") or effective_model)
    if (
        ai_question_count > 0
        and (effective_provider != req_provider or effective_model != req_model)
        and f"{req_provider}:{req_model}" not in emitted_failover_sources
    ):
        warnings.append(
            f"Selected model {req_provider}:{req_model} was temporarily busy/unavailable; completed via {effective_provider}:{effective_model}."
        )

    is_gem_final = effective_provider == "gemini"
    is_kimi_final = effective_provider == "kimi"
    is_ds_final = effective_provider == "deepseek"
    is_local_final = effective_provider == "local_vlm"
    brand_en = "Offline Hybrid 3A VLM" if is_local_final else ("Gemini" if is_gem_final else ("Kimi" if is_kimi_final else ("DeepSeek" if is_ds_final else "ChatGPT")))
    brand_zh = "离线混合 3A 视觉引擎" if is_local_final else ("Gemini" if is_gem_final else ("Kimi" if is_kimi_final else ("DeepSeek" if is_ds_final else "ChatGPT")))
    engine_prefix = "local-vlm" if is_local_final else ("gemini" if is_gem_final else ("kimi" if is_kimi_final else ("deepseek" if is_ds_final else "chatgpt")))
    engine_id = f"{engine_prefix}-{effective_model}-{'hybrid-v5.1' if is_local_final else 'precision-v3'}"
    deduped_warnings = unique_list(warnings)
    conf_summary = evaluate_marking_confidence_and_revision(
        breakdown=breakdown,
        warnings=deduped_warnings,
        engine=engine_id,
        language="zh" if report_language == "zh" else "en",
    )
    flagged_count = len(conf_summary["flaggedQuestions"])
    avg_conf = float(conf_summary["overallConfidence"])

    feedback = (
        f"{brand_en} High-Precision Marking ({effective_model}, reasoning={precision.reasoningEffort}) completed {subject}: "
        f"{total:g}/{max_marks:g} across {len(breakdown)} question(s) (confidence {round(avg_conf * 100)}%)."
        if report_language != "zh"
        else f"{brand_zh} 高精度阅卷引擎（{effective_model}，推理强度 {precision.reasoningEffort}）已完成 {subject} 逐采分点评定："
        f"{total:g}/{max_marks:g}（共 {len(breakdown)} 题，综合置信度 {round(avg_conf * 100)}%）。"
    )

    return MarkingResult(
        totalAwarded=total,
        maxMarks=max_marks,
        breakdown=breakdown,
        overallFeedback=feedback,
        engine=engine_id,
        overallConfidence=avg_conf,
        confidenceLevel=conf_summary["confidenceLevel"],
        definitelyNeedsHumanRevision=bool(conf_summary["definitelyNeedsHumanRevision"]),
        humanRevisionWarnings=list(conf_summary["humanRevisionWarnings"]),
        needsReview=bool(conf_summary["definitelyNeedsHumanRevision"]),
        warnings=deduped_warnings,
        extractedDocuments=documents,
        rubric=rubric,
        retrievedMemory=global_memory,
        audit={
            "apiAiInvoked": True,
            "onDeviceOnlyOcr": on_device_only_ocr,
            "cloudImagesSent": 0 if (on_device_only_ocr or is_local_vlm) else len(sent_page_indices),
            "hybridVisionLayer": (
                f"always_on_device_hybrid_ocr_v{__version__}"
                if on_device_only_ocr
                else (f"always_on_local_hybrid_v{__version__}" if getattr(precision, "enableHybridLocalVisuals", True) else "disabled")
            ),
            "hybridZoneCropsCount": len(zone_crops_by_q),
            "requestedAuthority": f"{req_provider}:{req_model}",
            "markingAuthority": f"{effective_provider}:{effective_model}",
            "insufficientTokenFallback": insufficient_token_fallback,
            "wireApi": provider.get("wireApi", "responses"),
            "reasoningEffort": precision.reasoningEffort,
            "precisionOptions": precision.model_dump(),
            "highDpiRecrop": high_dpi_recrop_summary,
            "moderationSummary": moderation_summary,
            "hybridEscalation": escalation_summary,
            "visionHandwritingOcr": vision_ocr_telemetry,
            "answerRouting": routing_telemetry,
            "preAiAnswerReorganization": pre_ai_reorg_telemetry,
            "markBudget": mark_budget_telemetry,
            "workFormatProfile": work_format_profile,
            "meanConfidence": avg_conf,
            "flaggedQuestionCount": flagged_count,
            "multimodalPagesSent": len(sent_page_indices),
            "tokenUsage": {
                "inputTokens": total_in_tokens,
                "outputTokens": total_out_tokens,
                "reasoningTokens": total_reas_tokens,
                "totalTokens": total_in_tokens + total_out_tokens,
            },
            "verificationEngine": verifier_result.engine,
            "verifierTotalAwarded": verifier_result.totalAwarded,
            "verifierDelta": round_half(abs(total - verifier_result.totalAwarded)),
            "rubricItemCount": len(rubric),
            "rubricQuestionOrder": [item.questionNumber for item in rubric],
            "questionMap": [
                {
                    "questionNumber": ctx["questionNumber"],
                    "commandWord": ctx["commandWord"],
                    "atomicPoints": len(ctx["atomicPoints"]),
                    "source": ctx["answerSource"],
                    "chars": len(str(ctx.get("studentAnswerEvidence") or "")),
                    "retrievedRules": len(ctx.get("retrievedRules") or []),
                }
                for ctx in question_contexts
            ],
            "apiCallCount": len(api_calls),
            "apiCalls": api_calls,
            "elapsedSeconds": round(total_elapsed, 2),
            "jsonRepairCount": json_repair_count,
            "reconciledQuestions": reconciled_questions,
            "fallbackQuestions": fallback_questions,
            "heuristicCount": len(memory_rows),
            "retrievedMemoryCount": len(global_memory),
            "expectedTotalScore": expected_total_score,
            "manualContextProvided": bool(manual_context.strip()),
        },
    )
