# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import base64
import contextvars
import io
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from PIL import Image
from .config import MAX_PDF_PAGES
from .image_io import encode_pil_jpeg, encode_pil_png
from .extraction import (
    IMAGE_EXTENSIONS,
    TEXT_EXTENSIONS,
    TEXT_TYPES,
    UploadedDocument,
    _clean_ruled_lines_and_margin_stamps,
    _decode_text,
    _extract_docx,
    _import_pymupdf,
    _page_has_embedded_graphics,
    _page_has_stylus_or_raster_overlay,
    _page_has_upright_native_headers,
    _page_needs_ocr,
    ensure_pdf_page_upright,
    extract_pdf_freehand_ink_boxes_norm,
    extract_pdf_strikeout_rects_norm,
    has_corrupted_math_or_handwriting_text,
    is_exam_reference_or_blank_filler_text,
    is_official_exam_booklet_text,
    mask_native_pdf_text_for_student_ink_rgb,
    mask_normalized_rects_white_rgb,
    tesseract_binary_path,
)
from .ocr_enhance import (
    apple_vision_available,
    box_overlaps_strikethrough,
    detect_2d_compound_fraction_rois,
    detect_strikethrough_slash_zones,
    estimate_writing_zone_ink_ratio,
    filter_margin_watermark_words,
    mask_crossed_out_boxes_for_vlm_png,
    rapidocr_available,
    run_handwriting_zone_math_ocr_layer,
    sanitize_bogus_kana_in_math_ocr,
    strip_glued_margin_stamp_text,
    strip_red_examiner_annotations_rgb,
    yield_cpu_slice,
)
from .rubric import (
    _STANDALONE_PAREN_MARK_RE,
    _is_likely_printed_question_line,
    _is_slice_boilerplate_line,
    is_exam_cover_or_instruction_page_text,
    strip_crossed_out_text_markup,
)
from .chem_visual_scanner import (
    extract_page_dual_plane_polylines,
)
from .spatial_page_signals import (
    _CONTINUED_Q_PAGE_RE,
    _DOTTED_OR_RULED_SLOT_RE,
    _WORKSHEET_HEADER_MAIN_Q_PATTERNS,
    _detect_page_booklet_metadata,
    _infer_page_exam_signals,
    _order_image_spatial_pages_by_exam_sequence,
)
from .spatial_ocr_lines import (
    _cluster_vision_observations_to_lines,
    _extract_image_ocr_lines,
    _extract_ink_plane_ocr_lines_via_rois,
    _extract_pdf_native_lines,
    _orient_and_extract_ocr_page,
    _orient_and_extract_ocr_pages,
    _render_text_document_to_spatial_pages,
)


_HAS_KANA_LOCAL_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")


_LOWER_HANDWRITTEN_ALPHA_MARKER_RE = re.compile(
    r"^\s*(?:[a-h]\s*[):]|\([a-h]\)\s*(?:[-+=0-9(]|[a-zA-Z]\s*[=<>+\-*/^]))",
    re.IGNORECASE,
)


_TOP_LEAD_PROMPT_HINT_RE = re.compile(
    r"(?i)\b(?:in\s+this\s+question|solutions\s+relying\s+on|where\s+[a-z]\s*,\s*[a-z].*determined|"
    r"given\s+that\b|show\s+that\b|show\s+all\b|write\s+down\b|use\s+algebra\b|give\s+your\s+answer)\b"
)


def _fuse_handwriting_layer_into_lines(
    base_lines: list[dict[str, Any]],
    hw_obs: list[dict[str, Any]],
    page_num: int,
    *,
    top_printed_cutoff_y: float = 0.0,
) -> list[dict[str, Any]]:
    """
    Fuse Layer 3 (handwriting-zone math/ASCII OCR) observations into Layer 1/2 lines:
    inserts missed handwritten lines below `top_printed_cutoff_y` and upgrades kana-garbled
    or low-confidence lines without touching printed stems above `top_printed_cutoff_y`.
    """
    fused = [dict(ln) for ln in (base_lines or [])]
    if not hw_obs:
        return fused

    hw_lines = _cluster_vision_observations_to_lines(hw_obs, page_num)
    zone_floor = max(0.06, float(top_printed_cutoff_y or 0.0) - 0.008)

    for hw in hw_lines:
        hw_txt = str(hw.get("text") or "").strip()
        if not hw_txt or _HAS_KANA_LOCAL_RE.search(hw_txt):
            continue
        hy = float(hw.get("y", 0.0))
        hh = max(0.008, float(hw.get("h", 0.018)))
        hx = float(hw.get("x", 0.0))
        hw_w = max(0.005, float(hw.get("w", 0.02)))
        h_cy = hy + hh * 0.5
        if h_cy < zone_floor:
            continue
        hw_conf = float(hw.get("confidence", 0.0) or 0.0)

        best_idx: Optional[int] = None
        best_dist = 999.0
        for idx, ex in enumerate(fused):
            ey = float(ex.get("y", 0.0))
            eh = max(0.008, float(ex.get("h", 0.018)))
            ex_x = float(ex.get("x", 0.0))
            ex_w = max(0.005, float(ex.get("w", 0.02)))
            e_cy = ey + eh * 0.5
            v_ov = min(ey + eh, hy + hh) - max(ey, hy)
            h_ov = min(ex_x + ex_w, hx + hw_w) - max(ex_x, hx)
            same_row = (v_ov > 0 and abs(e_cy - h_cy) <= max(0.018, max(eh, hh) * 0.65))
            if same_row and (h_ov > -0.025 or (hx < 0.35 and ex_x < 0.35)):
                dist = abs(e_cy - h_cy)
                if dist < best_dist:
                    best_dist = dist
                    best_idx = idx

        if best_idx is None:
            fused.append(hw)
        else:
            ex = fused[best_idx]
            ex_txt = str(ex.get("text") or "").strip()
            ex_conf = float(ex.get("confidence", 0.0) or 0.0)
            ex_has_kana = bool(_HAS_KANA_LOCAL_RE.search(ex_txt))
            ex_alnum = len(re.findall(r"[A-Za-z0-9=+\-*/^()]", ex_txt))
            hw_alnum = len(re.findall(r"[A-Za-z0-9=+\-*/^()]", hw_txt))
            should_upgrade = (
                ex_has_kana
                or (ex_conf > 0.0 and ex_conf < 76.0 and hw_alnum >= ex_alnum)
                or (re.match(r"^[a-h]\)\s*\S", hw_txt, re.I) and not re.match(r"^[a-h]\)\s*\S", ex_txt, re.I))
                or (hw_alnum > ex_alnum + 2 and hw_conf >= max(55.0, ex_conf - 6.0))
            )
            if should_upgrade:
                if ex_txt and ex_txt != hw_txt and not ex.get("altText"):
                    ex["altText"] = ex_txt
                ex["text"] = hw_txt
                ex["words"] = hw.get("words") or ex.get("words") or []
                ex["x"] = hw["x"]
                ex["y"] = hw["y"]
                ex["w"] = hw["w"]
                ex["h"] = hw["h"]
                ex["confidence"] = max(ex_conf, hw_conf)
                ex["ocrSourceLayer"] = "handwriting_math_layer"
                if hw.get("altCandidates"):
                    ex["altCandidates"] = list(hw["altCandidates"])
                elif ex_txt and hw_txt and ex_txt != hw_txt:
                    ex["altCandidates"] = [(ex_txt, round(ex_conf, 1))]

    fused.sort(key=lambda ln: (float(ln.get("y", 0.0)), float(ln.get("x", 0.0))))
    return fused


def annotate_spatial_page_ocr_layers(
    lines: list[dict[str, Any]],
    *,
    top_printed_cutoff_y: float = 0.0,
    continued_q: Optional[int] = None,
    allow_japanese: bool = False,
    compound_fraction_rois: Optional[list[dict[str, float]]] = None,
    is_digital_typed_submission: bool = False,
) -> list[dict[str, Any]]:
    """
    Layer 2 Geometric + Lexical Line Classifier (3-Modality Aware):
    Supports (1) Official Exam Booklets with handwriting, (2) Pure Handwritten Notebook/Tablet sheets,
    and (3) Digital Typed Submissions (essays, lab reports, LaTeX homework, code) without falsely
    locking out student paragraphs or numbered solutions as printed booklet stems.
    """
    if not lines:
        return []

    lower_alpha_ys: dict[str, list[float]] = {}
    for ln in lines:
        t = strip_glued_margin_stamp_text(str(ln.get("text") or ""))
        m_low = re.match(r"^\s*(?:([a-h])\s*[):]|(\([a-h]\))\s*\S)", t, re.IGNORECASE)
        if m_low and not _is_likely_printed_question_line(t):
            ltr = (m_low.group(1) or m_low.group(2) or "").strip("()").lower()
            lower_alpha_ys.setdefault(ltr, []).append(float(ln.get("y", 0.5)))

    has_booklet_cutoff = top_printed_cutoff_y > 0.05
    lead_block_active = (continued_q is None) and (not is_digital_typed_submission)
    lead_last_y = 0.0
    out: list[dict[str, Any]] = []

    for ln in lines:
        raw_txt = str(ln.get("text") or "").strip()
        txt = strip_glued_margin_stamp_text(raw_txt)
        if not txt:
            continue
        words = filter_margin_watermark_words(ln.get("words") or [])
        if words and len(words) < len(ln.get("words") or []):
            wx0 = min(float(w["x"]) for w in words)
            wy0 = min(float(w["y"]) for w in words)
            wx1 = max(float(w["x"]) + float(w["w"]) for w in words)
            wy1 = max(float(w["y"]) + float(w["h"]) for w in words)
            ln["x"] = round(wx0, 5)
            ln["y"] = round(wy0, 5)
            ln["w"] = round(max(0.005, wx1 - wx0), 5)
            ln["h"] = round(max(0.008, wy1 - wy0), 5)
            ln["words"] = words
        elif float(ln.get("x", 0.0)) < 0.78 and float(ln.get("x", 0.0)) + float(ln.get("w", 0.0)) > 0.81 and txt != raw_txt:
            ln["w"] = round(max(0.02, min(float(ln.get("w", 0.5)), 0.785 - float(ln.get("x", 0.0)))), 5)

        ly = float(ln.get("y", 0.5))
        lh = float(ln.get("h", 0.018))
        lx = float(ln.get("x", 0.1))
        cy = ly + lh * 0.5

        if ln.get("isCrossedOut"):
            ln["text"] = txt
            ln["ocrLayer"] = "crossed_out"
            ln["isPrintedQuestion"] = False
            ln["printedConfidence"] = 0.0
            out.append(ln)
            continue

        if ln.get("_isNativePdfText"):
            if _is_slice_boilerplate_line(txt) or bool(_DOTTED_OR_RULED_SLOT_RE.fullmatch(re.sub(r"\s+", "", txt))):
                ln["text"] = txt
                ln["ocrLayer"] = "margin_boilerplate"
                ln["isPrintedQuestion"] = False
                ln["printedConfidence"] = 0.0
            else:
                ln["text"] = txt
                ln["ocrLayer"] = "printed_question"
                ln["isPrintedQuestion"] = True
                ln["printedConfidence"] = 0.99
            out.append(ln)
            continue

        if ln.get("_fromStudentInkPlane"):
            is_ink_footer_boiler = bool(
                _is_slice_boilerplate_line(txt)
                or re.search(r"(?i)\b(?:made\s+with\s+goodnotes|goodnotes|notability|camscanner)\b", txt)
                or (
                    ly >= 0.962
                    and (
                        bool(re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4,}|\d+\s*/\s*\d+", txt.strip()))
                        or not bool(re.search(r"[=+\-*/^<>≤≥]", txt))
                    )
                )
            )
            if is_ink_footer_boiler:
                ln["text"] = txt
                ln["ocrLayer"] = "margin_boilerplate"
                ln["isPrintedQuestion"] = False
                ln["printedConfidence"] = 0.0
                out.append(ln)
                continue
            clean_hw = sanitize_bogus_kana_in_math_ocr(txt, allow_japanese=allow_japanese)
            if clean_hw:
                ln["text"] = clean_hw
                ln["ocrLayer"] = "student_answer"
                ln["isPrintedQuestion"] = False
                ln["printedConfidence"] = 0.01
                out.append(ln)
            continue

        compact_foot = re.sub(r"[^A-Za-z0-9]", "", txt)
        is_footer_barcode = bool(
            ly >= 0.870
            and not re.search(r"[=+\-*/^<>≤≥()]", txt)
            and (txt.strip().upper().startswith(("P", "*P")) or ly >= 0.935)
            and re.fullmatch(r"p?\d{4,6}[a-z][0-9a-z]{2,8}", compact_foot, re.I)
        )
        in_comp_frac = any(
            (float(r.get("x", 0.0)) - 0.02) <= lx <= (float(r.get("x", 0.0)) + float(r.get("w", 0.0)) + 0.02)
            and (float(r.get("y", 0.0)) - 0.015) <= cy <= (float(r.get("y", 0.0)) + float(r.get("h", 0.0)) + 0.015)
            for r in (compound_fraction_rois or [])
        )
        is_corner_page_num = bool(
            re.fullmatch(r"([1-9]|[12][0-9])", txt.strip())
            and (ly <= 0.085 or ly >= 0.855 or lx <= 0.185 or lx >= 0.790)
            and not in_comp_frac
        )
        is_margin = bool(
            is_footer_barcode
            or _is_slice_boilerplate_line(txt)
            or is_corner_page_num
            or (
                (lx >= 0.885 or "do not write" in txt.lower())
                and not _STANDALONE_PAREN_MARK_RE.match(txt)
                and not re.search(r"[=+\-*/^<>≤≥]", txt)
            )
            or (ly <= 0.068 and re.fullmatch(r"(?:page\s*)?\d{1,2}", txt, re.I))
            or (ly <= 0.082 and (re.search(r"(?i)\b(?:mathematics|physics|chemistry|biology|homework)\b", txt) or (ly <= 0.055 and len(txt) <= 12)))
            or (ly >= 0.94 and re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4,}(?:\s*\|\s*\d+\s*/\s*\d+)?", txt))
        )
        if is_margin:
            ln["text"] = txt
            ln["ocrLayer"] = "margin_boilerplate"
            ln["isPrintedQuestion"] = False
            ln["printedConfidence"] = 0.0
            out.append(ln)
            continue

        is_above_cutoff = bool(
            top_printed_cutoff_y > 0.05
            and cy <= (top_printed_cutoff_y + 0.005)
            and not _LOWER_HANDWRITTEN_ALPHA_MARKER_RE.match(txt)
        )
        is_right_badge = bool(_STANDALONE_PAREN_MARK_RE.match(txt) and lx >= 0.64)

        if lead_block_active and ly >= 0.055 and ly <= 0.74:
            if has_booklet_cutoff and cy > (top_printed_cutoff_y + 0.005):
                lead_block_active = False
            else:
                # Only treat bare '1. ...' at top of page as a printed lead stem if the page has booklet mark badges or prompt syntax
                is_booklet_numbered_stem = bool(
                    re.match(r"^\s*[1-9][0-9]?\.\s+\S", txt)
                    and (has_booklet_cutoff or _is_likely_printed_question_line(txt) or _TOP_LEAD_PROMPT_HINT_RE.search(txt))
                )
                if lead_last_y > 0.0 and (ly - lead_last_y) > 0.075:
                    lead_block_active = False
                elif _LOWER_HANDWRITTEN_ALPHA_MARKER_RE.match(txt) or (
                    not is_above_cutoff
                    and not _is_likely_printed_question_line(txt)
                    and not _TOP_LEAD_PROMPT_HINT_RE.search(txt)
                    and not _STANDALONE_PAREN_MARK_RE.match(txt)
                    and not is_booklet_numbered_stem
                ):
                    looks_like_given_eq = (
                        lead_last_y > 0.0
                        and ly <= 0.72
                        and ("=" in txt or re.search(r"\([a-h]\)", txt, re.I))
                        and txt.count("=") < 2
                        and not txt.lstrip().startswith((")", "="))
                        and not _HAS_KANA_LOCAL_RE.search(txt)
                        and len(txt) <= 68
                    )
                    if not looks_like_given_eq:
                        lead_block_active = False
            if lead_block_active:
                lead_last_y = max(lead_last_y, ly + lh)

        m_sub_p = re.match(r"^\s*\(([a-h])\)\s+\S", txt, re.I)
        has_matching_lower_alpha = bool(
            not is_digital_typed_submission
            and m_sub_p
            and _is_likely_printed_question_line(txt)
            and any(abs_y > ly + 0.028 for abs_y in lower_alpha_ys.get(m_sub_p.group(1).lower(), []))
        )

        # Require leading whitespace/pipe before '[3]' so code indexing like 'arr[3]' is never flagged as a mark badge
        has_inline_mark_tail = bool(
            not is_digital_typed_submission
            and ly <= 0.76
            and re.search(r"(?:^|\s|\|)(\([1-9][0-9]?\)|\[[1-9][0-9EI]?\])\s*$", txt)
            and not _LOWER_HANDWRITTEN_ALPHA_MARKER_RE.match(txt)
        )
        is_worksheet_q_banner = bool(
            ly <= 0.28
            and any(wp.search(txt) for wp in _WORKSHEET_HEADER_MAIN_Q_PATTERNS)
            and (re.search(r"(?i)\b(?:edexcel|cambridge|caie|ial|wma|wfm|item|problem|may|june|jan|oct|nov)\b", txt) or "题" in txt)
        )
        is_direct_printed_prompt = bool(
            is_worksheet_q_banner
            or (
            continued_q is None
            and ly <= 0.75
            and (
                (not is_digital_typed_submission and (_is_likely_printed_question_line(txt) or has_inline_mark_tail))
                or (
                    is_digital_typed_submission
                    and bool(re.match(r"^\s*(?:q(?:uestion)?|problem|exercise|task)\s*[1-9]", txt, re.I))
                    and (_is_likely_printed_question_line(txt) or bool(re.search(r"\[\d+\s*(?:marks?|pts?|points?)\]\s*$", txt, re.I)))
                )
            )
            and not _LOWER_HANDWRITTEN_ALPHA_MARKER_RE.match(txt)
            )
        )
        is_printed_q = bool(
            (not is_digital_typed_submission and (is_above_cutoff or is_right_badge))
            or is_direct_printed_prompt
            or (lead_block_active and ly >= 0.055 and ly <= 0.74 and lead_last_y > 0.0)
            or has_matching_lower_alpha
        )

        if is_printed_q:
            ln["text"] = txt
            ln["ocrLayer"] = "printed_question"
            ln["isPrintedQuestion"] = True
            ln["printedConfidence"] = 0.96 if (is_above_cutoff or is_right_badge) else 0.85
            out.append(ln)
            continue

        # Student answer layer: sanitize bogus kana hallucinations on non-Japanese math scripts
        clean_hw = sanitize_bogus_kana_in_math_ocr(txt, allow_japanese=allow_japanese)
        if not clean_hw:
            continue
        ln["text"] = clean_hw
        ln["ocrLayer"] = "student_answer"
        ln["isPrintedQuestion"] = False
        ln["printedConfidence"] = 0.05
        out.append(ln)

    if not is_digital_typed_submission and continued_q is None:
        _close_top_grouped_printed_block(out)

    return out


def _close_top_grouped_printed_block(out: list[dict[str, Any]]) -> None:
    """Close centered equations, bullet lists, and wrapped prose tails inside top-grouped printed blocks."""
    if not out or any(_DOTTED_OR_RULED_SLOT_RE.search(str(item.get("text") or "")) for item in out):
        return

    printed_idx = [
        i
        for i, item in enumerate(out)
        if item.get("ocrLayer") == "printed_question" and float(item.get("y", 1.0)) <= 0.76
    ]
    if not printed_idx:
        return

    # Pre-scan right-half handwritten sub-question markers (e.g. 'a)', 'b)', '5) 9=a+10b') so
    # student working written beside left-aligned printed stems is never erased into printed_question.
    right_hw_marker_ys = [
        float(it.get("y", 1.0))
        for it in out
        if it.get("ocrLayer") == "student_answer"
        and float(it.get("x", 0.0)) >= 0.45
        and re.match(r"^\s*(?:\(?[a-h1-9]\)|[a-h]\s*[:.])", str(it.get("text") or "").strip(), re.I)
    ]

    # 1. Close lines sandwiched between verified top printed prompts
    for p_pos in range(len(printed_idx) - 1):
        i0, i1 = printed_idx[p_pos], printed_idx[p_pos + 1]
        if i1 - i0 <= 1:
            continue
        top_bot = float(out[i0].get("y", 0.0)) + float(out[i0].get("h", 0.018))
        y_gap = float(out[i1].get("y", 0.0)) - top_bot
        is_figure_anchor = bool(re.match(r"^\s*Figure\s+\d+\b", str(out[i1].get("text") or ""), re.I))
        if y_gap > (0.26 if is_figure_anchor else 0.105):
            continue
        mid_student = [
            out[k]
            for k in range(i0 + 1, i1)
            if out[k].get("ocrLayer") == "student_answer"
        ]
        if not mid_student or len(mid_student) > 5:
            continue
        is_compact_figure_labels = bool(
            is_figure_anchor
            and all(
                len(str(it.get("text") or "").strip()) <= 18 and float(it.get("w", 0.0)) <= 0.16
                for it in mid_student
            )
        )
        if y_gap > 0.105 and not is_compact_figure_labels:
            continue
        if any(
            item.get("_fromStudentInkPlane")
            or item.get("_overlapsStudentVectorInk")
            or _LOWER_HANDWRITTEN_ALPHA_MARKER_RE.match(str(item.get("text") or "").strip())
            for item in mid_student
        ):
            continue
        eq_cnt = sum(1 for item in mid_student if "=" in str(item.get("text") or ""))
        if y_gap > 0.055 and eq_cnt >= 2 and not is_compact_figure_labels:
            continue
        prev_p_txt = str(out[i0].get("text") or "").strip()
        introduces_centered_eq = bool(
            re.search(
                r"(?i)\b(?:show\s+that|equation|where|given\s+that|defined\s+by|curve|graph|such\s+that|find|solve)\s*$",
                prev_p_txt,
            )
        )
        for item in mid_student:
            it_x = float(item.get("x", 0.0))
            it_y = float(item.get("y", 1.0))
            it_txt = str(item.get("text") or "").strip()
            if not is_compact_figure_labels:
                if it_x >= 0.60 and not _STANDALONE_PAREN_MARK_RE.match(it_txt):
                    continue
                if re.match(r"^\s*[1-9a-h]\s*\)", it_txt, re.I):
                    continue
                if (
                    it_x >= 0.46
                    and "=" in it_txt
                    and (any(ym <= it_y + 0.04 for ym in right_hw_marker_ys) or not introduces_centered_eq)
                ):
                    continue
            item["ocrLayer"] = "printed_question"
            item["isPrintedQuestion"] = True
            item["printedConfidence"] = 0.88

    # 2. Close immediate wrapped prose tails or centered equations right below the bottommost top printed prompt
    last_pi = max(
        (i for i, item in enumerate(out) if item.get("ocrLayer") == "printed_question" and float(item.get("y", 1.0)) <= 0.76),
        default=-1,
    )
    if last_pi < 0:
        return
    cur_p = out[last_pi]
    for k in range(last_pi + 1, min(len(out), last_pi + 5)):
        cand = out[k]
        if cand.get("ocrLayer") != "student_answer" or cand.get("_fromStudentInkPlane") or cand.get("_overlapsStudentVectorInk"):
            if cand.get("ocrLayer") == "margin_boilerplate":
                continue
            break
        k_txt = str(cand.get("text") or "").strip()
        p_txt = str(cur_p.get("text") or "").strip()
        if not k_txt or _LOWER_HANDWRITTEN_ALPHA_MARKER_RE.match(k_txt):
            break
        gap_y = float(cand.get("y", 1.0)) - (float(cur_p.get("y", 0.0)) + float(cur_p.get("h", 0.018)))
        if gap_y < -0.005 or gap_y > 0.042:
            break
        lx = float(cand.get("x", 0.0))
        rx = lx + float(cand.get("w", 0.0))
        is_wrapped_prose = (
            0.08 <= lx <= 0.26
            and not re.search(r"[=<>]", k_txt)
            and bool(re.search(r"\b[a-z]{2,}\b", k_txt))
            and not re.search(r"[.?!\]]\s*$", p_txt)
        )
        is_centered_eq = (
            0.26 <= lx <= 0.65
            and rx <= 0.76
            and gap_y <= 0.038
            and bool(re.search(r"(?i)\b(?:such\s+that|for\s+which|where|equation|formula|show\s+that|solve|defined\s+by|curve)\b", p_txt))
        )
        is_mark_tail = bool(lx >= 0.70 and _STANDALONE_PAREN_MARK_RE.match(k_txt))
        if is_wrapped_prose or is_centered_eq or is_mark_tail:
            cand["ocrLayer"] = "printed_question"
            cand["isPrintedQuestion"] = True
            cand["printedConfidence"] = 0.87
            cur_p = cand
        else:
            break


def _enrich_raw_page_with_layered_ocr(item: dict[str, Any]) -> None:
    """Run Layer 3 math-zone OCR fusion, slash cross-out & re-label supersession, 2D column ordering, and compound-fraction ROI detection."""
    lines = item.get("lines") or []
    rgb = item.get("rgbImage")
    is_cover = bool(item.get("isCoverPage"))
    is_blank = bool(item.get("isBlankContinuation"))
    continued_q = item.get("continuedQuestion")
    cutoff_y = float(item.get("topPrintedCutoffY") or 0.0)

    slash_zones: list[tuple[float, float, float, float]] = []
    maskable_slash_zones: list[tuple[float, float, float, float]] = []
    kept_checkmark_zones: list[tuple[float, float, float, float]] = []
    compound_rois: list[dict[str, float]] = []
    vec_auth_page = bool(item.get("vectorInkAuthoritative"))
    vec_ink_boxes = item.get("freehandInkBoxes") or []
    if (
        not is_cover
        and not is_blank
        and rgb is not None
        and item.get("hasHandwritingOverlay")
        and (not vec_auth_page or len(vec_ink_boxes) >= 3)
    ):
        scan_canvas = item.get("inkOnlyRgbImage") if (vec_auth_page and item.get("inkOnlyRgbImage") is not None) else rgb
        sz_meta = detect_strikethrough_slash_zones(scan_canvas, top_printed_cutoff_y=cutoff_y, return_metadata=True)
        if isinstance(sz_meta, dict):
            slash_zones = list(sz_meta.get("crossouts") or [])
            maskable_slash_zones = list(sz_meta.get("maskableCrossouts") or [])
            kept_checkmark_zones = list(sz_meta.get("keptCheckmarksOrDiagrams") or [])
        else:
            slash_zones = list(sz_meta or [])
            maskable_slash_zones = list(slash_zones)
        if kept_checkmark_zones:
            item["teacherCheckmarkBoxes"] = kept_checkmark_zones
        compound_rois = detect_2d_compound_fraction_rois(scan_canvas)
        if compound_rois:
            item["compoundFractionRois"] = compound_rois

        if (
            not item.get("_skipLayer3MathOcr")
            and (apple_vision_available() or rapidocr_available())
        ):
            try:
                below_cut_lines = [
                    ln for ln in lines
                    if float(ln.get("y", 0.0)) >= max(0.08, cutoff_y - 0.01)
                ]
                has_kana_or_weak = (
                    len(below_cut_lines) < 2
                    or any(
                        bool(_HAS_KANA_LOCAL_RE.search(str(ln.get("text") or "")))
                        or (0.0 < float(ln.get("confidence", 100.0)) < 76.0)
                        for ln in below_cut_lines
                    )
                )
                if has_kana_or_weak and estimate_writing_zone_ink_ratio(rgb) >= 0.0012:
                    y_start = cutoff_y if cutoff_y > 0.05 else 0.08
                    hw_obs = run_handwriting_zone_math_ocr_layer(
                        rgb,
                        y_start_norm=y_start,
                        precomputed_slash_zones=slash_zones,
                        allow_rapid_fallback=(len(below_cut_lines) < 2),
                    )
                    if hw_obs:
                        lines = _fuse_handwriting_layer_into_lines(
                            lines,
                            hw_obs,
                            int(item.get("pageNumber") or 1),
                            top_printed_cutoff_y=cutoff_y,
                        )
            except Exception:
                pass

    # Hard-protect all printed question stems & headers above cutoff_y from false strike-out flags,
    # and propagate diagonal pen slash cross-outs strictly onto student working lines below cutoff_y
    for ln in lines:
        ly = float(ln.get("y", 0.0))
        lh = float(ln.get("h", 0.018))
        ltxt = strip_glued_margin_stamp_text(str(ln.get("text") or ""))
        above_printed_cut = cutoff_y > 0.05 and (ly + 0.5 * lh) <= (cutoff_y + 0.008)
        if above_printed_cut or _is_slice_boilerplate_line(ltxt) or (ly <= 0.55 and _is_likely_printed_question_line(ltxt)):
            ln["isCrossedOut"] = False
            continue
        if slash_zones and not ln.get("isCrossedOut") and box_overlaps_strikethrough(ln, slash_zones):
            ln["isCrossedOut"] = True

    is_digital_typed = bool(
        not item.get("hasHandwritingOverlay", True)
        and cutoff_y <= 0.05
        and not is_cover
    )
    classified = annotate_spatial_page_ocr_layers(
        lines,
        top_printed_cutoff_y=cutoff_y,
        continued_q=continued_q if isinstance(continued_q, int) else None,
        compound_fraction_rois=compound_rois or None,
        is_digital_typed_submission=is_digital_typed,
    )

    # Explicit Re-Label Supersession: if a student crosses out an upper rough attempt (2+ slash zones above)
    # and explicitly re-writes a clean 'a)' / '(a)' sub-question anchor lower down on the left, supersede
    # all un-anchored rough student lines above that fresh 'a)' anchor!
    relabel_a_y: Optional[float] = None
    for ln in classified:
        if ln.get("isCrossedOut") or ln.get("isPrintedQuestion") or ln.get("ocrLayer") != "student_answer":
            continue
        lx = float(ln.get("x", 0.0))
        ly = float(ln.get("y", 0.0))
        txt = str(ln.get("text") or "").strip()
        if lx <= 0.30 and ly >= max(0.42, cutoff_y + 0.10) and re.match(r"^\s*(?:\(a\)|a\s*[):])\s*\S", txt, re.IGNORECASE):
            slashes_above = [sz for sz in slash_zones if sz[1] < (ly - 0.015) and sz[3] > max(0.08, cutoff_y)]
            if len(slashes_above) >= 2:
                relabel_a_y = ly
                break

    crossed_boxes_xywh: list[tuple[float, float, float, float]] = [
        (round(sx0, 5), round(sy0, 5), round(max(0.005, sx1 - sx0), 5), round(max(0.008, sy1 - sy0), 5))
        for sx0, sy0, sx1, sy1 in slash_zones
    ]
    if relabel_a_y is not None:
        min_rough_y = max(0.08, cutoff_y + 0.012)
        for ln in classified:
            if ln.get("ocrLayer") == "student_answer" and not ln.get("isPrintedQuestion"):
                ly = float(ln.get("y", 0.0))
                lh = float(ln.get("h", 0.018))
                if min_rough_y <= ly and (ly + 0.5 * lh) < (relabel_a_y - 0.008):
                    ln["isCrossedOut"] = True
                    ln["ocrLayer"] = "crossed_out"
                    crossed_boxes_xywh.append(
                        (
                            round(float(ln.get("x", 0.0)), 5),
                            round(ly, 5),
                            round(max(0.01, float(ln.get("w", 0.05))), 5),
                            round(max(0.01, lh), 5),
                        )
                    )

    for ln in classified:
        if ln.get("isCrossedOut"):
            crossed_boxes_xywh.append(
                (
                    round(float(ln.get("x", 0.0)), 5),
                    round(float(ln.get("y", 0.0)), 5),
                    round(max(0.01, float(ln.get("w", 0.05))), 5),
                    round(max(0.01, float(ln.get("h", 0.018))), 5),
                )
            )

    if crossed_boxes_xywh:
        dedup_cboxes = list(dict.fromkeys(crossed_boxes_xywh))
        item["crossedOutBoxes"] = dedup_cboxes
        # CheckmarkNet-v2 safety rule: only veil high-confidence/dense multi-stroke student cross-outs on the VLM copy
        # (never paint grey-red X masks over single diagonal strokes or sweeping teacher checkmarks!).
        safe_mask_xywh = [
            (round(sx0, 5), round(sy0, 5), round(max(0.005, sx1 - sx0), 5), round(max(0.008, sy1 - sy0), 5))
            for sx0, sy0, sx1, sy1 in maskable_slash_zones
            if sy0 >= max(0.05, cutoff_y - 0.004)
        ]
        if safe_mask_xywh and item.get("pngBytes"):
            item["vlmMaskedPngBytes"] = mask_crossed_out_boxes_for_vlm_png(item["pngBytes"], safe_mask_xywh)

    # 2D Two-Column Reading Order: when an active right-column sub-question anchor (e.g. 'b)' at x >= 0.44)
    # coexists alongside left-column active lines ('a)' at x < 0.44), sort student lines left-column first
    # then right-column so left-column conclusions never get interleaved into right-column 'b)'!
    has_right_col_subq = any(
        ln.get("ocrLayer") == "student_answer"
        and not ln.get("isCrossedOut")
        and 0.44 <= float(ln.get("x", 0.0)) <= 0.72
        and float(ln.get("y", 0.0)) >= max(0.34, cutoff_y + 0.02)
        and bool(re.match(r"^\s*(?:\([b-hivx]{1,4}\)|[b-h]\s*[):])\s*\S", str(ln.get("text") or "").strip(), re.IGNORECASE))
        for ln in classified
    )
    if has_right_col_subq:
        top_part = [ln for ln in classified if float(ln.get("y", 0.0)) < max(0.34, cutoff_y + 0.01)]
        ans_part = [ln for ln in classified if float(ln.get("y", 0.0)) >= max(0.34, cutoff_y + 0.01)]
        ans_part.sort(key=lambda ln: (0 if float(ln.get("x", 0.0)) < 0.44 else 1, float(ln.get("y", 0.0)), float(ln.get("x", 0.0))))
        classified = top_part + ans_part

    if is_cover or is_blank:
        for ln in classified:
            ln["ocrLayer"] = "margin_boilerplate"
            ln["isPrintedQuestion"] = False
    item["lines"] = classified


def extract_spatial_pages(
    uploads: list[UploadedDocument],
    *,
    question_paper_uploads: Optional[list[UploadedDocument]] = None,
    asset_dir: Optional[Path] = None,
    url_prefix: str = "",
    max_pages: int = MAX_PDF_PAGES,
) -> list[dict[str, Any]]:
    """Render student script uploads to crisp page JPEGs/PNGs + coordinate-indexed lines & words."""
    raw_pages: list[dict[str, Any]] = []
    fitz: Any = None
    try:
        fitz = _import_pymupdf()
    except Exception:
        fitz = None
    qp_templates = render_blank_qp_templates(question_paper_uploads or [], max_pages=max_pages)

    for upload in uploads:
        if len(raw_pages) >= max_pages:
            break
        suffix = Path(upload.file_name).suffix.lower()
        ctype = (upload.content_type or "").split(";")[0].strip().lower()
        remaining = max_pages - len(raw_pages)

        try:
            if suffix == ".pdf" or ctype == "application/pdf":
                if fitz is None:
                    continue
                with fitz.open(stream=upload.data, filetype="pdf") as pdf:
                    is_student_role = (upload.role == "student_paper")
                    pdf_raw_start = len(raw_pages)
                    pdf_has_scanned_signal = False
                    doc_is_official_booklet = bool(
                        is_student_role
                        and len(pdf) >= 2
                        and is_official_exam_booklet_text(
                            "\n".join((pdf[i].get_text("text") or "") for i in range(min(len(pdf), 6)))
                        )
                    )
                    in_backmatter_reference_section = False
                    for p_idx in range(min(len(pdf), remaining)):
                        yield_cpu_slice()
                        global_p = len(raw_pages) + 1
                        page = pdf[p_idx]
                        delta_cw = ensure_pdf_page_upright(page)
                        plain_txt = page.get_text("text", sort=True) or ""
                        lock_up = _page_has_upright_native_headers(plain_txt, delta_cw)
                        strike_rects = extract_pdf_strikeout_rects_norm(page) if is_student_role else []
                        native_pdf_lines = _extract_pdf_native_lines(page, global_p)
                        if is_student_role:
                            for n_ln in native_pdf_lines:
                                n_txt_raw = str(n_ln.get("text") or "")
                                n_txt_clean, _ = strip_crossed_out_text_markup(n_txt_raw)
                                if not n_txt_clean:
                                    n_ln["isCrossedOut"] = True
                                elif n_txt_clean != n_txt_raw:
                                    n_ln["text"] = n_txt_clean
                                ncx = float(n_ln.get("x", 0.0)) + float(n_ln.get("w", 0.0)) * 0.5
                                ncy = float(n_ln.get("y", 0.0)) + float(n_ln.get("h", 0.0)) * 0.5
                                if strike_rects and any(sx - 0.004 <= ncx <= sx + sw + 0.004 and sy - 0.004 <= ncy <= sy + sh + 0.004 for sx, sy, sw, sh in strike_rects):
                                    n_ln["isCrossedOut"] = True
                        freehand_boxes = extract_pdf_freehand_ink_boxes_norm(page, exclude_red_examiner=is_student_role)
                        body_freehand = [b for b in freehand_boxes if not (b[1] < 0.13 and b[2] < 0.32)]
                        plain_up = plain_txt.upper()
                        if p_idx >= max(2, int(len(pdf) * 0.65)) and any(
                            hdr in plain_up
                            for hdr in (
                                "LIST OF DATA, FORMULAE AND RELATIONSHIPS",
                                "IMPORTANT VALUES, CONSTANTS AND STANDARDS",
                                "THE PERIODIC TABLE OF ELEMENTS",
                                "MATHEMATICAL FORMULAE AND STATISTICAL TABLES",
                            )
                        ):
                            in_backmatter_reference_section = True
                        elif in_backmatter_reference_section and re.search(r"(?i)\b(?:question\s+\d|total\s+for\s+question|\[\s*total\s*:)", plain_txt):
                            in_backmatter_reference_section = False
                        is_backmatter_cont = bool(
                            in_backmatter_reference_section
                            and len(body_freehand) == 0
                            and not strike_rects
                            and not re.search(r"(?i)\b(?:question\s+\d|total\s+for\s+question|\[\s*total\s*:)", plain_txt)
                        )
                        has_raster_imgs = bool(page.get_images())
                        max_img_area_ratio = 0.0
                        if has_raster_imgs and hasattr(page, "get_image_info"):
                            p_area = max(1.0, float(page.rect.width) * float(page.rect.height))
                            for im_inf in (page.get_image_info() or []):
                                bb = im_inf.get("bbox")
                                if bb and len(bb) >= 4:
                                    ia = max(0.0, float(bb[2]) - float(bb[0])) * max(0.0, float(bb[3]) - float(bb[1]))
                                    if ia / p_area > max_img_area_ratio:
                                        max_img_area_ratio = ia / p_area
                        has_full_page_scan_img = bool(has_raster_imgs and (max_img_area_ratio >= 0.62 or len(native_pdf_lines) < 5))
                        is_born_digital_booklet = bool(len(native_pdf_lines) >= 3 and not has_full_page_scan_img)
                        has_overlay = _page_has_stylus_or_raster_overlay(page)
                        has_graphics = _page_has_embedded_graphics(page)
                        needs_ocr = _page_needs_ocr(page, plain_txt)

                        # Fast-path non-graded cover / Periodic Table / BLANK PAGE / empty 0-ink continuation sheets BEFORE 190-DPI render
                        early_skip_non_graded = bool(
                            is_born_digital_booklet
                            and len(body_freehand) == 0
                            and not has_overlay
                            and (
                                is_backmatter_cont
                                or is_exam_reference_or_blank_filler_text(plain_txt)
                                or is_exam_cover_or_instruction_page_text(_clean_ruled_lines_and_margin_stamps(plain_txt))
                                or bool(_CONTINUED_Q_PAGE_RE.search(plain_txt))
                                or (is_student_role and (doc_is_official_booklet or bool(_DOTTED_OR_RULED_SLOT_RE.search(plain_txt))))
                            )
                        )
                        dp_polylines: dict[str, Any] = {}
                        if is_student_role and not early_skip_non_graded:
                            try:
                                dp_polylines = extract_page_dual_plane_polylines(page, exclude_red_examiner=True)
                            except Exception:
                                dp_polylines = {}
                        render_dpi = 105 if early_skip_non_graded else 220
                        pix = page.get_pixmap(dpi=render_dpi, alpha=False)
                        rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                        if is_student_role and not early_skip_non_graded:
                            rgb, _ = strip_red_examiner_annotations_rgb(rgb)
                        ocr_rgb = mask_normalized_rects_white_rgb(rgb, strike_rects) if (strike_rects and not early_skip_non_graded) else rgb

                        if (is_backmatter_cont or is_exam_reference_or_blank_filler_text(plain_txt)) and len(body_freehand) == 0 and not has_raster_imgs:
                            needs_ocr = False
                            has_overlay = False
                            has_graphics = False
                        elif needs_ocr and _CONTINUED_Q_PAGE_RE.search(plain_txt) and len(body_freehand) == 0 and estimate_writing_zone_ink_ratio(rgb) < 0.0012:
                            needs_ocr = False
                            has_overlay = False
                            has_graphics = False

                        if (
                            has_full_page_scan_img
                            or has_overlay
                            or bool(freehand_boxes)
                            or needs_ocr
                            or not is_born_digital_booklet
                        ):
                            pdf_has_scanned_signal = True

                        # v4.4.1 Smooth-CPU Dual-Plane PDF Extraction: preserve 100% of native printed stem lines
                        # and run ROI-cropped student-ink OCR strictly on clustered `body_freehand` bands!
                        if is_student_role and is_born_digital_booklet and len(body_freehand) >= (1 if doc_is_official_booklet else 3):
                            for n_ln in native_pdf_lines:
                                n_ln["_isNativePdfText"] = True
                            ink_only_rgb = mask_native_pdf_text_for_student_ink_rgb(ocr_rgb, native_pdf_lines, freehand_boxes)
                            ink_ocr_lines: list[dict[str, Any]] = []
                            if apple_vision_available() or rapidocr_available() or tesseract_binary_path():
                                ink_ocr_lines = _extract_ink_plane_ocr_lines_via_rois(ink_only_rgb, body_freehand, global_p)
                                for iln in ink_ocr_lines:
                                    iln["page"] = global_p
                                    iln["_fromStudentInkPlane"] = True
                            combined_lines = sorted(
                                [*native_pdf_lines, *ink_ocr_lines],
                                key=lambda l: (float(l.get("y", 0.0)), float(l.get("x", 0.0))),
                            )
                            meta_flags = _detect_page_booklet_metadata(
                                combined_lines,
                                native_lines=native_pdf_lines,
                                plain_text=plain_txt,
                                has_overlay=True,
                                rgb_image=rgb,
                                freehand_boxes=freehand_boxes,
                                is_born_digital_pdf=True,
                            )
                            pg_dict = {
                                "pageNumber": global_p,
                                "sourcePage": p_idx + 1,
                                "fileName": upload.file_name,
                                "spreadSide": "",
                                "rgbImage": rgb,
                                "inkOnlyRgbImage": ink_only_rgb,
                                "freehandInkBoxes": freehand_boxes,
                                "vectorInkAuthoritative": True,
                                "hasAuthoritativeVectorSplit": bool(dp_polylines.get("hasAuthoritativeSplit")),
                                "templatePolylines": list(dp_polylines.get("templatePolylines") or []),
                                "studentPolylines": list(dp_polylines.get("studentPolylines") or []),
                                "printedBlocks": list(dp_polylines.get("printedBlocks") or []),
                                "nativePdfLines": native_pdf_lines,
                                "_skipLayer3MathOcr": bool(
                                    ink_ocr_lines
                                    and (sum(float(x.get("confidence", 0.0)) for x in ink_ocr_lines) / max(1, len(ink_ocr_lines))) >= 87.0
                                    and all(float(x.get("confidence", 100.0)) >= 76.0 for x in ink_ocr_lines)
                                ),
                                "width": rgb.width,
                                "height": rgb.height,
                                "lines": combined_lines,
                                "hasVisualGraphics": bool(
                                    (has_graphics or True)
                                    and not meta_flags["isCoverPage"]
                                    and not meta_flags["isBlankContinuation"]
                                ),
                                **meta_flags,
                            }
                            if strike_rects:
                                pg_dict["crossedOutBoxes"] = list(strike_rects)
                            raw_pages.append(pg_dict)
                        elif needs_ocr and not is_born_digital_booklet:
                            allow_split_pdf_page = True
                            ocr_pages = _orient_and_extract_ocr_pages(
                                ocr_rgb,
                                len(raw_pages) + 1,
                                lock_upright=lock_up,
                                strip_red_ink=False,
                                allow_spread_split=allow_split_pdf_page,
                            )
                            for sub_rgb, sub_lines, side_tag in ocr_pages:
                                if len(raw_pages) >= max_pages:
                                    break
                                gp = len(raw_pages) + 1
                                for ln in sub_lines:
                                    ln["page"] = gp
                                    if strike_rects and len(ocr_pages) == 1:
                                        lcx = float(ln.get("x", 0.0)) + float(ln.get("w", 0.0)) * 0.5
                                        lcy = float(ln.get("y", 0.0)) + float(ln.get("h", 0.0)) * 0.5
                                        if any(sx - 0.004 <= lcx <= sx + sw + 0.004 and sy - 0.004 <= lcy <= sy + sh + 0.004 for sx, sy, sw, sh in strike_rects):
                                            ln["isCrossedOut"] = True
                                meta_flags = _detect_page_booklet_metadata(
                                    sub_lines,
                                    native_lines=native_pdf_lines if len(ocr_pages) == 1 else None,
                                    plain_text=plain_txt if len(ocr_pages) == 1 else "",
                                    has_overlay=True,
                                    rgb_image=sub_rgb,
                                )
                                pg_dict = {
                                    "pageNumber": gp,
                                    "sourcePage": p_idx + 1,
                                    "fileName": upload.file_name,
                                    "spreadSide": side_tag,
                                    "rgbImage": sub_rgb,
                                    "width": sub_rgb.width,
                                    "height": sub_rgb.height,
                                    "lines": sub_lines,
                                    "hasVisualGraphics": bool(
                                        (has_graphics or True)
                                        and not meta_flags["isCoverPage"]
                                        and not meta_flags["isBlankContinuation"]
                                    ),
                                    **meta_flags,
                                }
                                if strike_rects and len(ocr_pages) == 1:
                                    pg_dict["crossedOutBoxes"] = list(strike_rects)
                                raw_pages.append(pg_dict)
                        else:
                            lines = native_pdf_lines
                            if is_student_role and is_born_digital_booklet and len(body_freehand) == 0 and (
                                doc_is_official_booklet or _CONTINUED_Q_PAGE_RE.search(plain_txt) or _DOTTED_OR_RULED_SLOT_RE.search(plain_txt)
                            ):
                                for n_ln in lines:
                                    n_ln["_isNativePdfText"] = True
                            if not lines:
                                rgb, lines = _orient_and_extract_ocr_page(ocr_rgb, global_p, lock_upright=lock_up)
                            meta_flags = _detect_page_booklet_metadata(
                                lines,
                                native_lines=native_pdf_lines,
                                plain_text=plain_txt,
                                has_overlay=has_overlay or has_corrupted_math_or_handwriting_text(plain_txt),
                                rgb_image=rgb,
                                freehand_boxes=freehand_boxes if is_born_digital_booklet else None,
                                is_born_digital_pdf=is_born_digital_booklet,
                            )
                            if is_backmatter_cont and not meta_flags["isCoverPage"]:
                                meta_flags["isBlankContinuation"] = True
                                meta_flags["hasHandwritingOverlay"] = False
                            pg_dict = {
                                "pageNumber": global_p,
                                "sourcePage": p_idx + 1,
                                "fileName": upload.file_name,
                                "spreadSide": "",
                                "rgbImage": rgb,
                                "freehandInkBoxes": freehand_boxes if is_born_digital_booklet else [],
                                "vectorInkAuthoritative": bool(is_student_role and is_born_digital_booklet and not has_overlay),
                                "hasAuthoritativeVectorSplit": bool(dp_polylines.get("hasAuthoritativeSplit")),
                                "templatePolylines": list(dp_polylines.get("templatePolylines") or []),
                                "studentPolylines": list(dp_polylines.get("studentPolylines") or []),
                                "printedBlocks": list(dp_polylines.get("printedBlocks") or []),
                                "nativePdfLines": native_pdf_lines if is_born_digital_booklet else [],
                                "width": rgb.width,
                                "height": rgb.height,
                                "lines": lines,
                                "hasVisualGraphics": bool(
                                    has_graphics
                                    and not meta_flags["isCoverPage"]
                                    and not meta_flags["isBlankContinuation"]
                                ),
                                **meta_flags,
                            }
                            if strike_rects:
                                pg_dict["crossedOutBoxes"] = list(strike_rects)
                            raw_pages.append(pg_dict)
                    for rp_entry in raw_pages[pdf_raw_start:]:
                        rp_entry["isScanned"] = pdf_has_scanned_signal
            elif suffix in IMAGE_EXTENSIONS or ctype.startswith("image/"):
                with Image.open(io.BytesIO(upload.data)) as im:
                    ocr_pages = _orient_and_extract_ocr_pages(
                        im,
                        len(raw_pages) + 1,
                        strip_red_ink=(upload.role == "student_paper"),
                    )
                for sub_idx, (sub_rgb, sub_lines, side_tag) in enumerate(ocr_pages, start=1):
                    if len(raw_pages) >= max_pages:
                        break
                    gp = len(raw_pages) + 1
                    for ln in sub_lines:
                        ln["page"] = gp
                    meta_flags = _detect_page_booklet_metadata(
                        sub_lines,
                        has_overlay=True,
                        rgb_image=sub_rgb,
                    )
                    raw_pages.append(
                        {
                            "pageNumber": gp,
                            "sourcePage": sub_idx,
                            "fileName": upload.file_name,
                            "spreadSide": side_tag,
                            "rgbImage": sub_rgb,
                            "width": sub_rgb.width,
                            "height": sub_rgb.height,
                            "lines": sub_lines,
                            "hasVisualGraphics": bool(
                                not meta_flags["isCoverPage"]
                                and not meta_flags["isBlankContinuation"]
                            ),
                            "isScanned": True,
                            **meta_flags,
                        }
                    )
            elif suffix == ".docx" or ctype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
                text = _extract_docx(upload.data, role=upload.role)
                raw_pages.extend(
                    _render_text_document_to_spatial_pages(
                        text,
                        file_name=upload.file_name,
                        start_global_page=len(raw_pages) + 1,
                        max_pages=remaining,
                    )
                )
            elif suffix in TEXT_EXTENSIONS or ctype in TEXT_TYPES or upload.data:
                text = _decode_text(upload.data)
                if upload.role == "student_paper" and text:
                    text, _ = strip_crossed_out_text_markup(text)
                raw_pages.extend(
                    _render_text_document_to_spatial_pages(
                        text,
                        file_name=upload.file_name,
                        start_global_page=len(raw_pages) + 1,
                        max_pages=remaining,
                    )
                )
        except Exception:
            continue

    if len(raw_pages) >= 2:
        raw_pages = _order_image_spatial_pages_by_exam_sequence(raw_pages)

    if qp_templates:
        _apply_blank_qp_homography_to_raw_pages(raw_pages, qp_templates)

    from .spatial_page_signals import page_starts_new_unnumbered_question

    # Backward anchor inference: if page i+1 explicitly prints "Question N continued",
    # and the immediately preceding non-cover page i had its top-left "N." missed by OCR, lock page i to N.
    for idx_b in range(len(raw_pages) - 1):
        cur_p = raw_pages[idx_b]
        nxt_p = raw_pages[idx_b + 1]
        if (
            not cur_p.get("isCoverPage")
            and cur_p.get("explicitMainQuestion") is None
            and cur_p.get("continuedQuestion") is None
            and nxt_p.get("continuedQuestion") is not None
        ):
            cur_p["explicitMainQuestion"] = int(nxt_p["continuedQuestion"])

    # Monotonic sandwich inference: if k new-question pages sit strictly between explicit Q=A and Q=B
    # with B - A - 1 == k (e.g. Page 3 between Q1 on Page 2 and Q3 on Page 4 -> Q2), lock them deterministically.
    non_cover_idxs = [i for i, rp in enumerate(raw_pages) if not rp.get("isCoverPage") and not rp.get("isBlankContinuation")]
    locked_positions = [
        (pos, int(raw_pages[i]["explicitMainQuestion"]))
        for pos, i in enumerate(non_cover_idxs)
        if raw_pages[i].get("explicitMainQuestion") is not None
    ]
    one_to_one_worksheet = (
        len(locked_positions) >= 4
        and not any(rp.get("continuedQuestion") is not None for rp in raw_pages)
        and sum(
            1
            for k in range(len(locked_positions) - 1)
            if (locked_positions[k + 1][0] - locked_positions[k][0]) == (locked_positions[k + 1][1] - locked_positions[k][1]) == 1
        )
        >= max(3, int(0.70 * (len(locked_positions) - 1)))
    )
    for lp_i in range(len(locked_positions) - 1):
        pos_a, q_a = locked_positions[lp_i]
        pos_b, q_b = locked_positions[lp_i + 1]
        gap_count = q_b - q_a - 1
        if 1 <= gap_count == (pos_b - pos_a - 1):
            mid_raw_idxs = [non_cover_idxs[p] for p in range(pos_a + 1, pos_b)]
            if all(
                raw_pages[mi].get("continuedQuestion") is None
                and (page_starts_new_unnumbered_question(raw_pages[mi]) or one_to_one_worksheet)
                for mi in mid_raw_idxs
            ):
                for offset, mi in enumerate(mid_raw_idxs, start=1):
                    raw_pages[mi]["explicitMainQuestion"] = q_a + offset

    # Propagate continuedQuestion onto unnumbered continuation sheets in canonical exam sequence
    # (e.g. Sheet 9/14 continuing Q6, Sheet 12/14 continuing Q8, Sheet 14/14 continuing Q9) without
    # ever stamping continuation onto a page that starts a brand-new question!
    if sum(1 for rp in raw_pages if rp.get("explicitMainQuestion") is not None) >= 2:
        running_main_q: Optional[int] = None
        for rp in raw_pages:
            if rp.get("isCoverPage"):
                continue
            if rp.get("explicitMainQuestion") is not None:
                running_main_q = int(rp["explicitMainQuestion"])
            elif rp.get("continuedQuestion") is not None:
                running_main_q = int(rp["continuedQuestion"])
            elif running_main_q is not None:
                if page_starts_new_unnumbered_question(rp):
                    running_main_q = None
                else:
                    rp["continuedQuestion"] = running_main_q

    if asset_dir is not None:
        asset_dir.mkdir(parents=True, exist_ok=True)

    def _enrich_and_encode_raw_page(item: dict[str, Any]) -> dict[str, Any]:
        yield_cpu_slice()
        _enrich_raw_page_with_layered_ocr(item)
        rgb: Image.Image = item.pop("rgbImage")
        ink_only_rgb: Optional[Image.Image] = item.pop("inkOnlyRgbImage", None)
        p_num = int(item["pageNumber"])

        jpg_bytes = encode_pil_jpeg(rgb, quality=85, optimize=False)
        png_bytes = encode_pil_png(rgb, compress_level=1)
        ink_only_png_bytes = encode_pil_png(ink_only_rgb, compress_level=1) if ink_only_rgb is not None else None

        if asset_dir is not None and url_prefix:
            fname = f"page_{p_num}.jpg"
            (asset_dir / fname).write_bytes(jpg_bytes)
            image_url = f"{url_prefix.rstrip('/')}/{fname}"
        else:
            b64 = base64.b64encode(jpg_bytes).decode("ascii")
            image_url = f"data:image/jpeg;base64,{b64}"

        if item.get("crossedOutBoxes") and not item.get("vlmMaskedPngBytes"):
            item["vlmMaskedPngBytes"] = mask_crossed_out_boxes_for_vlm_png(png_bytes, item["crossedOutBoxes"])

        entry_out: dict[str, Any] = {
            **item,
            "imageUrl": image_url,
            "pngBytes": png_bytes,
            "jpgBytes": jpg_bytes,
        }
        if ink_only_png_bytes is not None:
            entry_out["inkOnlyPngBytes"] = ink_only_png_bytes
        return entry_out

    if len(raw_pages) >= 2:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(contextvars.copy_context().run, _enrich_and_encode_raw_page, item) for item in raw_pages]
            encoded_pages = [f.result() for f in futs]
    else:
        encoded_pages = [_enrich_and_encode_raw_page(item) for item in raw_pages]

    finalized: list[dict[str, Any]] = []
    global_line_idx = 0
    for entry_out in encoded_pages:
        page_cut_y = float(entry_out.get("topPrintedCutoffY") or 0.0)
        page_main_q = entry_out.get("explicitMainQuestion")
        page_cont_q = entry_out.get("continuedQuestion")
        for ln in entry_out["lines"]:
            global_line_idx += 1
            ln["lineIndex"] = global_line_idx
            if page_cut_y > 0.0:
                ln["pageTopPrintedCutoffY"] = page_cut_y
            if page_main_q is not None:
                ln["pageExplicitMainQ"] = int(page_main_q)
            if page_cont_q is not None:
                ln["pageContinuedQ"] = int(page_cont_q)
        finalized.append(entry_out)
    return finalized


_CONTINUATION_ARROW_OR_TEXT_RE = re.compile(
    r"(?i)(?:\bsee\s+(?:below|overleaf|next\s+page|cont(?:inued)?)\b|\bcont(?:inued|\.)\b|->|→|↓|↘|⇓)"
)


_ANSWER_PROMPT_LINE_RE = re.compile(
    r"(?i)^\s*(?:answer|final\s+answer|ans)\b|\banswer\s*[.:=]{1,4}"
)


def render_blank_qp_templates(
    question_paper_uploads: list[UploadedDocument],
    *,
    dpi: int = 190,
    max_pages: int = MAX_PDF_PAGES,
) -> list[dict[str, Any]]:
    """Render clean blank Question Paper PDF pages + sub-point native lines for homography & template slicing."""
    if not question_paper_uploads:
        return []
    try:
        fitz = _import_pymupdf()
    except Exception:
        return []

    templates: list[dict[str, Any]] = []
    for upload in question_paper_uploads:
        if len(templates) >= max_pages:
            break
        suffix = Path(upload.file_name).suffix.lower()
        ctype = (upload.content_type or "").split(";")[0].strip().lower()
        if suffix != ".pdf" and ctype != "application/pdf":
            continue
        try:
            with fitz.open(stream=upload.data, filetype="pdf") as pdf:
                for p_idx in range(min(len(pdf), max_pages - len(templates))):
                    page = pdf[p_idx]
                    ensure_pdf_page_upright(page)
                    tp_num = len(templates) + 1
                    pix = page.get_pixmap(dpi=dpi, alpha=False)
                    rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    lines = _extract_pdf_native_lines(page, tp_num)
                    p_sig, q_sig, is_cov = _infer_page_exam_signals(lines)
                    templates.append(
                        {
                            "templatePage": tp_num,
                            "printedPageNumber": p_sig or tp_num,
                            "explicitMainQuestion": q_sig,
                            "isCoverPage": is_cov,
                            "rgbImage": rgb,
                            "width": rgb.width,
                            "height": rgb.height,
                            "lines": lines,
                        }
                    )
        except Exception:
            continue
    return templates


def align_page_to_blank_template_homography(
    student_rgb: Image.Image,
    template_rgb: Image.Image,
) -> tuple[Image.Image, bool, int]:
    """
    Register an upright student script page to the clean blank Question Paper page using
    ORB/SIFT keypoints + `cv2.findHomography(..., cv2.RANSAC, 5.0)`. Returns `(aligned_rgb, ok, inliers)`.
    """
    s_rgb = student_rgb.convert("RGB") if student_rgb.mode != "RGB" else student_rgb
    t_rgb = template_rgb.convert("RGB") if template_rgb.mode != "RGB" else template_rgb
    try:
        import cv2
        import numpy as np

        s_arr = np.asarray(s_rgb, dtype=np.uint8)
        t_arr = np.asarray(t_rgb, dtype=np.uint8)
        s_gray = cv2.cvtColor(s_arr, cv2.COLOR_RGB2GRAY)
        t_gray = cv2.cvtColor(t_arr, cv2.COLOR_RGB2GRAY)
        th, tw = t_gray.shape[:2]
        if min(th, tw, s_gray.shape[0], s_gray.shape[1]) < 160:
            return s_rgb, False, 0

        orb = cv2.ORB_create(nfeatures=2400)
        kp_s, des_s = orb.detectAndCompute(s_gray, None)
        kp_t, des_t = orb.detectAndCompute(t_gray, None)
        good_matches: list[Any] = []
        if des_s is not None and des_t is not None and len(kp_s) >= 16 and len(kp_t) >= 16:
            bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
            knn = bf.knnMatch(des_s, des_t, k=2)
            for pair in knn:
                if len(pair) == 2 and pair[0].distance < 0.76 * pair[1].distance:
                    good_matches.append(pair[0])

        if len(good_matches) < 16 and hasattr(cv2, "SIFT_create"):
            sift = cv2.SIFT_create(nfeatures=1800)
            kp_s, des_s = sift.detectAndCompute(s_gray, None)
            kp_t, des_t = sift.detectAndCompute(t_gray, None)
            if des_s is not None and des_t is not None and len(kp_s) >= 16 and len(kp_t) >= 16:
                bf_l2 = cv2.BFMatcher(cv2.NORM_L2, crossCheck=False)
                knn2 = bf_l2.knnMatch(des_s, des_t, k=2)
                good_matches = [
                    pair[0]
                    for pair in knn2
                    if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance
                ]

        if len(good_matches) < 14:
            return s_rgb, False, 0

        src_pts = np.float32([kp_s[m.queryIdx].pt for m in good_matches]).reshape(-1, 1, 2)
        dst_pts = np.float32([kp_t[m.trainIdx].pt for m in good_matches]).reshape(-1, 1, 2)
        H, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
        if H is None or mask is None:
            return s_rgb, False, 0
        inliers = int(mask.ravel().sum())
        if inliers < 12:
            return s_rgb, False, inliers

        # Sanity-check homography geometry: preserve orientation & bounded aspect scale
        corners = np.float32([[0, 0], [s_gray.shape[1], 0], [s_gray.shape[1], s_gray.shape[0]], [0, s_gray.shape[0]]]).reshape(-1, 1, 2)
        warped_c = cv2.perspectiveTransform(corners, H).reshape(4, 2)
        w_top = float(np.linalg.norm(warped_c[1] - warped_c[0]))
        h_left = float(np.linalg.norm(warped_c[3] - warped_c[0]))
        det_2x2 = float(H[0, 0] * H[1, 1] - H[0, 1] * H[1, 0])
        if det_2x2 <= 0.05 or not (0.55 * tw <= w_top <= 1.45 * tw) or not (0.55 * th <= h_left <= 1.45 * th):
            return s_rgb, False, inliers

        warped = cv2.warpPerspective(
            s_arr,
            H,
            (tw, th),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(255, 255, 255),
        )
        return Image.fromarray(warped, mode="RGB"), True, inliers
    except Exception:
        return s_rgb, False, 0


def isolate_handwritten_ink_image(
    aligned_student_rgb: Image.Image,
    template_rgb: Image.Image,
) -> Image.Image:
    """
    Diff/mask printed blank-QP pixels directly from an aligned student page onto clean white paper.
    Preserves tiny handwritten superscripts like `$2^{16}$` while zeroing out printed table prompts
    like `Logical schema` in `Q2(a)` Row 3.
    """
    s_rgb = aligned_student_rgb.convert("RGB") if aligned_student_rgb.mode != "RGB" else aligned_student_rgb
    t_rgb = template_rgb.convert("RGB") if template_rgb.mode != "RGB" else template_rgb
    if s_rgb.size != t_rgb.size:
        resampling = getattr(getattr(Image, "Resampling", Image), "BILINEAR", Image.BILINEAR)
        t_rgb = t_rgb.resize(s_rgb.size, resampling)
    try:
        import cv2
        import numpy as np

        s_arr = np.asarray(s_rgb, dtype=np.uint8).copy()
        t_arr = np.asarray(t_rgb, dtype=np.uint8)
        s_gray = cv2.cvtColor(s_arr, cv2.COLOR_RGB2GRAY)
        t_gray = cv2.cvtColor(t_arr, cv2.COLOR_RGB2GRAY)

        t_paper = max(185.0, float(np.percentile(t_gray, 90)))
        s_paper = max(165.0, float(np.percentile(s_gray, 88)))
        printed_mask = (t_gray < (t_paper - 26.0)).astype(np.uint8) * 255
        kernel = np.ones((3, 3), dtype=np.uint8)
        printed_dilated = cv2.dilate(printed_mask, kernel, iterations=1) > 0

        # Keep colored pen ink (blue/red) even if intersecting a printed rule; mask neutral printed black pixels
        channel_spread = s_arr.max(axis=2).astype(np.int16) - s_arr.min(axis=2).astype(np.int16)
        colored_ink = (channel_spread >= 28) & (s_gray < (s_paper - 18.0))
        erase_mask = printed_dilated & (~colored_ink)
        s_arr[erase_mask] = 255
        return Image.fromarray(s_arr, mode="RGB")
    except Exception:
        return s_rgb


def _apply_blank_qp_homography_to_raw_pages(
    raw_pages: list[dict[str, Any]],
    qp_templates: list[dict[str, Any]],
) -> None:
    """Match each student page to its corresponding blank Question Paper template and align via homography."""
    if not raw_pages or not qp_templates:
        return
    by_printed_p = {int(t["printedPageNumber"]): t for t in qp_templates}
    by_seq_p = {int(t["templatePage"]): t for t in qp_templates}

    for idx, pg in enumerate(raw_pages):
        rgb = pg.get("rgbImage")
        if not isinstance(rgb, Image.Image) or pg.get("isCoverPage"):
            continue
        p_sig, _q_sig, _cov = _infer_page_exam_signals(pg.get("lines") or [])
        tmpl = (
            by_printed_p.get(p_sig) if p_sig is not None else None
        ) or by_seq_p.get(int(pg.get("pageNumber") or (idx + 1)))
        if tmpl is None:
            continue
        aligned_rgb, ok, inliers = align_page_to_blank_template_homography(rgb, tmpl["rgbImage"])
        if not ok:
            continue
        pg["rgbImage"] = aligned_rgb
        pg["width"] = aligned_rgb.width
        pg["height"] = aligned_rgb.height
        pg["homographyAligned"] = True
        pg["homographyInliers"] = inliers
        pg["matchedTemplatePage"] = int(tmpl["templatePage"])
        pg["inkOnlyRgbImage"] = isolate_handwritten_ink_image(aligned_rgb, tmpl["rgbImage"])
        new_lines = _extract_image_ocr_lines(aligned_rgb, int(pg["pageNumber"]))
        if new_lines:
            pg["lines"] = new_lines
