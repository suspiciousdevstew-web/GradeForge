# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from typing import Any, Optional
from PIL import Image
from .extraction import (
    _clean_ruled_lines_and_margin_stamps,
    is_exam_reference_or_blank_filler_text,
)
from .ocr_enhance import (
    estimate_writing_zone_ink_ratio,
    strip_glued_margin_stamp_text,
)
from .rubric import (
    _STANDALONE_PAREN_MARK_RE,
    _is_boilerplate_line,
    _is_likely_printed_question_line,
    extract_authoritative_banner_main_q,
    is_exam_cover_or_instruction_page_text,
    split_question_hierarchy,
    tokenize,
)


_TOP_PAGE_NUM_RE = re.compile(r"^(?:page\s+|id\s+)?([1-9]|[12][0-9]|3[0-6])(?:\s*(?:\||of|/)\s*\d+)?$", re.IGNORECASE)


_WORKSHEET_HEADER_MAIN_Q_PATTERNS = (
    re.compile(r"^\s*([1-9][0-9]?)\s+(?:Edexcel|CAIE|Cambridge|AQA|OCR|WMA|WME|WFM|WST|970\d)", re.IGNORECASE),
    re.compile(r"第\s*([1-9][0-9]?)\s*(?:[题盟问]|[Il1rBn]?[te]m)", re.IGNORECASE),
    re.compile(r"第\s*[A-Za-z]{2,5}\s*([1-9][0-9]?)\b", re.IGNORECASE),
    re.compile(r"(?:\b|(?<=[\u4e00-\u9fff]))(?:Problem|Prob\.?|Exercise|Ex\.?|Task|[Il1rBn]?tem|nem)\s*([1-9][0-9]?)\b", re.IGNORECASE),
    re.compile(r"\bMP\s*([1-9][0-9]?)\b.*(?:\b[Il1rBn]?tem\b|[·.]\s*Q)", re.IGNORECASE),
    re.compile(r"(?:^\s*|[·.]\s*)Q\s*([1-9][0-9]?)\b(?!\s+\d{3,4}\b)"),
    re.compile(r"^\s*\[([1-9][0-9]?)\]\s+(?=[A-Za-z\u4e00-\u9fff(])"),
    re.compile(r"^\s*([1-9][0-9]?)\s*[、．]\s*\S"),
)


_MATH_EXPR_LEADING_DIGIT_RE = re.compile(
    r"^\s*\d+\s*(?:sin|cos|tan|sec|cosec|csc|cot|sinh|cosh|tanh|ln|log|exp|sqrt|[a-z]\s*(?:[0-9²³]|[=+\-*/^²³(])|\((?!(?:[a-h]|iv|iii|ii|i)\)(?:\s+\S|\s*$))\s*[-+0-9a-z\\])",
    re.IGNORECASE,
)


_EXPLICIT_MAIN_Q_LINE_RE = re.compile(
    r"^\s*(?:"
    r"(?i:q(?:uestion)?|problem|prob|exercise|ex|task)\.?\s*([1-9][0-9]?)\b"
    r"|([1-9][0-9]?)(?:"
    r"\s*(?:\|\s*)?(?:[A-Z\u4e00-\u9fff]|\((?i:[a-h1-9]|[ivx]{1,4})\))"
    r"|\s*[:.)、．]\s*(?:\|\s*)?(?:[A-Z\u4e00-\u9fff]|[a-z]\s*\(|\(\s*\)|\((?i:[a-h1-9]|[ivx]{1,4})\)|$)"
    r"|A\s+[a-z]{3,}"
    r"|\s*\((?i:[a-h1-9]|[ivx]{1,4})\)"
    r")"
    r")"
)


_CONTINUED_Q_PAGE_RE = re.compile(r"\b(?:question|problem|exercise|task)\s+([1-9][0-9]?)\s+continued\b", re.IGNORECASE)


_DOTTED_OR_RULED_SLOT_RE = re.compile(r"(?:\.{4,}|_{4,}|…{3,})")


def _detect_earliest_raster_handwritten_answer_y(sorted_lines: list[dict[str, Any]]) -> Optional[float]:
    """Identify earliest clear student calculation line on raster/camera scans to prevent topPrintedCutoffY swallowing answers."""
    _cmd_prefix_re = re.compile(
        r"(?i)^\s*(?:q(?:uestion)?\s*\d|show\s+that|prove\s+that|find\s+|hence\b|given\s+that|determine\b|write\s+down|sketch\b|state\b|explain\b|calculate\b)"
    )
    _hw_calc_re = re.compile(
        r"(?:=>|∴|∵|\b(?:LHS|RHS)\s*=|(?:dy/dx|d\^?2y/dx\^?2|f'\(x\))\s*=|"
        r"^\s*(?:\([a-h]\)|[a-h]\))\s*(?:[-+0-9(]|dy/dx|y\s*=|x\s*=|let\b)|"
        r"^\s*[A-Za-z]\s*=\s*[-+]?\d+(?:\.\d+|/\d+)?\s*(?:$|[,;+*/\-]))",
        re.IGNORECASE,
    )
    for ln in sorted_lines:
        ly = float(ln.get("y", 1.0))
        if ly < 0.08 or ly > 0.72:
            continue
        t = strip_glued_margin_stamp_text(str(ln.get("text") or ""))
        if not t or _is_boilerplate_line(t) or _is_likely_printed_question_line(t) or _cmd_prefix_re.match(t):
            continue
        if re.search(r"(?:\[\s*[1-9][0-9]?\s*\]|\(\s*[1-9][0-9]?\s*\)\s*$|\bmarks?\))", t, re.IGNORECASE):
            continue
        if _hw_calc_re.search(t):
            return ly
    return None


def _detect_page_booklet_metadata(
    lines: list[dict[str, Any]],
    *,
    native_lines: Optional[list[dict[str, Any]]] = None,
    plain_text: str = "",
    has_overlay: bool = False,
    rgb_image: Optional[Image.Image] = None,
    freehand_boxes: Optional[list[tuple[float, float, float, float]]] = None,
    is_born_digital_pdf: bool = False,
) -> dict[str, Any]:
    """
    Detect cover pages, reference/blank sheets ('BLANK PAGE', 'Periodic Table', 'Important values'),
    'Question N continued' pages, explicit main question numbers, and single-block top printed question
    cutoff Y (strictly disabled on multi-slot interleaved CAIE/AQA answer pages!).
    """
    probe_lines = native_lines if native_lines else lines
    raw_joined = "\n".join(
        filter(
            None,
            [
                plain_text or "",
                *(str(ln.get("text") or "").strip() for ln in (probe_lines or [])),
            ],
        )
    )
    joined_text = _clean_ruled_lines_and_margin_stamps(raw_joined)
    upper = joined_text.upper()
    body_freehand = [
        b for b in (freehand_boxes or [])
        if not (b[1] < 0.13 and b[2] < 0.32)
    ]

    if is_exam_reference_or_blank_filler_text(raw_joined) and len(body_freehand) == 0:
        return {
            "isCoverPage": False,
            "isBlankContinuation": True,
            "continuedQuestion": None,
            "explicitMainQuestion": None,
            "topPrintedCutoffY": 0.0,
            "hasHandwritingOverlay": False,
        }

    is_cover = bool(
        (
            ("CANDIDATE" in upper or "CENTRE NUMBER" in upper or "CHECK THE EXAMINATION DETAILS" in upper)
            and ("INSTRUCTIONS" in upper or "ANSWER ALL QUESTIONS" in upper or "TOTAL MARK" in upper or "FILL IN THE BOXES" in upper)
        )
        or is_exam_cover_or_instruction_page_text(joined_text)
    )
    cont_m = _CONTINUED_Q_PAGE_RE.search(joined_text)
    continued_q = int(cont_m.group(1)) if cont_m else None

    _p_num, explicit_main_q, _cov2 = _infer_page_exam_signals(probe_lines or lines)
    if lines and lines is not probe_lines and (explicit_main_q is None or _p_num is None):
        _p_ocr, _q_ocr, _cov_ocr = _infer_page_exam_signals(lines)
        if explicit_main_q is None and _q_ocr is not None:
            explicit_main_q = _q_ocr
        if _cov_ocr:
            _cov2 = True
    if _cov2:
        is_cover = True
    if is_cover:
        explicit_main_q = None

    # Detect right-margin printed mark badges '(1)', '(2)', '(4)', '[3]' across native OR OCR lines (x >= 0.68, y <= 0.68)
    top_printed_cutoff_y = 0.0
    if continued_q is not None and not is_cover:
        top_printed_cutoff_y = 0.082
    elif not is_cover:
        badge_source_lines = native_lines if native_lines else lines
        badge_candidates: list[tuple[float, int, str]] = []
        for idx_b, ln in enumerate(badge_source_lines or []):
            ln_txt = strip_glued_margin_stamp_text(str(ln.get("text") or ""))
            ly = float(ln.get("y", 1.0))
            lh = float(ln.get("h", 0.018))
            lx = float(ln.get("x", 0.0))
            lw = float(ln.get("w", 0.0))
            if not ln_txt or ly < 0.055 or ly > 0.76 or ".." in ln_txt or "…" in ln_txt:
                continue
            matched_badge = False
            for wd in ln.get("words") or []:
                wt = str(wd.get("text") or "").strip()
                wy = float(wd.get("y", 1.0))
                wh = float(wd.get("h", 0.016))
                if (
                    re.fullmatch(r"(?:\([1-9][0-9]?\)|\[[1-9][0-9]?\]|\[[EI]\])", wt)
                    and float(wd.get("x", 0.0)) >= 0.62
                    and wy <= 0.76
                ):
                    badge_candidates.append((round(wy + wh, 4), idx_b, wt))
                    matched_badge = True
            if not matched_badge:
                m_tail_b = re.search(r"(?:^|\s|\|)(\([1-9][0-9]?\)|\[[1-9][0-9]?\]|\[[EI]\])\s*$", ln_txt)
                if m_tail_b and (lx + lw) >= 0.62:
                    badge_candidates.append((round(ly + lh, 4), idx_b, m_tail_b.group(1)))

        if badge_candidates:
            badge_candidates.sort(key=lambda item: (item[0], item[1]))
            prev_b = 0.0
            for b_i, (curr_b, _b_idx, _b_tok) in enumerate(badge_candidates):
                mid_lines = [
                    ln
                    for ln in (badge_source_lines or [])
                    if (prev_b + 0.004) <= (float(ln.get("y", 0.0)) + float(ln.get("h", 0.02)) * 0.5) <= (curr_b - 0.004)
                    and float(ln.get("x", 0.0)) < 0.78
                    and not _is_boilerplate_line(strip_glued_margin_stamp_text(str(ln.get("text") or "")))
                ]
                mid_texts = [strip_glued_margin_stamp_text(str(ln.get("text") or "")) for ln in mid_lines if strip_glued_margin_stamp_text(str(ln.get("text") or ""))]
                has_handwritten_prefix = any(
                    re.match(r"^\s*(?:[a-h]\)|ans(?:wer)?\s*[:=]|∴|=>)", t, re.IGNORECASE)
                    and not _is_likely_printed_question_line(t)
                    for t in mid_texts
                )
                # CRITICAL MULTI-SLOT GUARD (CAIE / AQA / IB vs Edexcel):
                # In CAIE-style booklets, '[1]' / '[2]' sits at the BOTTOM-RIGHT of the student's dotted answer slot
                # or input table, so dotted answer lines or student ink strokes appear ABOVE curr_b!
                # Never set topPrintedCutoffY across an answer slot or student ink!
                raw_mid_lines = [
                    str(ln.get("text") or "")
                    for ln in (badge_source_lines or [])
                    if (prev_b + 0.002) <= (float(ln.get("y", 0.0)) + float(ln.get("h", 0.02)) * 0.5) <= (curr_b + 0.006)
                ]
                has_dotted_or_table_slot = any(
                    bool(_DOTTED_OR_RULED_SLOT_RE.search(rt))
                    or bool(re.search(r"(?i)\b(?:table\s+\d|complete\s+fig|complete\s+table|answer\s*[=:.])", rt))
                    for rt in raw_mid_lines
                ) or (
                    b_i == 0 and bool(_DOTTED_OR_RULED_SLOT_RE.search(plain_text[:900] if plain_text else ""))
                    and any("[" in bt for _, _, bt in badge_candidates[:2])
                )
                has_ink_above_badge = any(
                    (prev_b + 0.012) <= (0.5 * (fy0 + fy1)) <= (curr_b - 0.004)
                    for _fx0, fy0, _fx1, fy1 in body_freehand
                )
                is_square_bracket_slot_end = str(_b_tok).startswith("[") and (curr_b - max(0.08, prev_b)) >= 0.075
                if has_dotted_or_table_slot or has_ink_above_badge or is_square_bracket_slot_end:
                    break
                if b_i == 0:
                    if curr_b <= 0.72 and not has_handwritten_prefix:
                        top_printed_cutoff_y = round(min(0.76, curr_b), 4)
                        prev_b = curr_b
                        continue
                    break
                non_printed_mid = [
                    t
                    for t in mid_texts
                    if not _is_likely_printed_question_line(t)
                    and not _STANDALONE_PAREN_MARK_RE.match(t)
                    and not re.match(r"^\s*(?:[1-9][0-9]?\.|\([a-h]\)|\([ivx]+\))(?:\s|$|[A-Za-z])", t, re.I)
                ]
                if (curr_b - prev_b) <= 0.16 and not has_handwritten_prefix and len(non_printed_mid) <= 1:
                    top_printed_cutoff_y = round(min(0.76, curr_b), 4)
                    prev_b = curr_b
                else:
                    break

        # Always verify/extend contiguous top printed prompt block (including across Figure 1-5 diagrams)
        lead_bottom = top_printed_cutoff_y
        src_sorted = sorted((badge_source_lines or []), key=lambda x: (float(x.get("y", 0.0)), float(x.get("x", 0.0))))
        for idx_l, ln in enumerate(src_sorted):
            ly = float(ln.get("y", 1.0))
            lh = float(ln.get("h", 0.018))
            lx = float(ln.get("x", 0.0))
            if ly < 0.055 or lx >= 0.78:
                continue
            if ly > (lead_bottom + 0.28 if lead_bottom > 0.0 else 0.30):
                break
            t = strip_glued_margin_stamp_text(str(ln.get("text") or ""))
            if not t or _is_boilerplate_line(t) or re.fullmatch(r"[1-9][0-9]?", t):
                continue
            if re.match(r"^\s*(?:[a-h]\s*\)|∴|=>)", t, re.IGNORECASE) and not _is_likely_printed_question_line(t):
                break
            is_lead_prompt = (
                _is_likely_printed_question_line(t)
                or bool(re.match(r"^\s*[1-9][0-9]?\.\s+\S", t))
                or bool(re.match(r"^\s*\([a-h]\)\s*[A-Za-z]{2,}", t))
                or bool(re.search(r"(?:^|\s|\|)(\([1-9][0-9]?\)|\[[1-9][0-9EI]?\])\s*$", t))
                or bool(re.search(r"(?i)\b(?:in\s*this\s*question|solutions\s*relying|where\s*[a-z].*(?:determined|found|constant)|give\s*your\s*answer|write\s*your\s*answer|according\s*to\s*the\s*model)\b", t))
            )
            if is_lead_prompt:
                lead_bottom = max(lead_bottom, ly + lh)
            elif lead_bottom > 0.0 and ly <= 0.76:
                # Only consume an un-labeled formula/diagram token if ANOTHER printed prompt line sits below it!
                has_following_prompt = any(
                    (
                        _is_likely_printed_question_line(strip_glued_margin_stamp_text(str(nxt_ln.get("text") or "")))
                        or bool(re.match(r"^\s*\([a-h]\)\s*[A-Za-z]{2,}", strip_glued_margin_stamp_text(str(nxt_ln.get("text") or ""))))
                        or bool(re.search(r"(?:^|\s|\|)(\([1-9][0-9]?\)|\[[1-9][0-9EI]?\])\s*$", strip_glued_margin_stamp_text(str(nxt_ln.get("text") or ""))))
                    )
                    and not re.match(r"^\s*[a-h]\s*\)", strip_glued_margin_stamp_text(str(nxt_ln.get("text") or "")), re.I)
                    for nxt_ln in src_sorted[idx_l + 1 : idx_l + 6]
                    if float(nxt_ln.get("y", 1.0)) <= ly + 0.24
                )
                if has_following_prompt:
                    lead_bottom = max(lead_bottom, ly + lh)
                else:
                    break
            elif lead_bottom > 0.0:
                break
        has_multi_slot_brackets = bool(
            re.search(r"\[\s*[1-9]\s*\]", joined_text)
            and (
                _DOTTED_OR_RULED_SLOT_RE.search(raw_joined)
                or sum(1 for m_b in re.finditer(r"\[\s*[1-9]\s*\]", joined_text)) >= 2
            )
        )
        if has_multi_slot_brackets:
            top_printed_cutoff_y = 0.0
        else:
            earliest_raster_hw_y = None if body_freehand else _detect_earliest_raster_handwritten_answer_y(src_sorted)
            if lead_bottom >= 0.14 or top_printed_cutoff_y >= 0.12:
                if body_freehand:
                    first_ink_y = min(fy0 for _fx0, fy0, _fx1, _fy1 in body_freehand if fy0 >= 0.09) if any(fy0 >= 0.09 for _, fy0, _, _ in body_freehand) else 1.0
                    lead_bottom = min(lead_bottom, max(0.0, first_ink_y - 0.008))
                    top_printed_cutoff_y = min(top_printed_cutoff_y, lead_bottom)
                elif earliest_raster_hw_y is not None:
                    clamp_y = max(0.0, earliest_raster_hw_y - 0.008)
                    lead_bottom = min(lead_bottom, clamp_y)
                    top_printed_cutoff_y = min(top_printed_cutoff_y, clamp_y)
                if lead_bottom >= 0.12:
                    top_printed_cutoff_y = round(max(top_printed_cutoff_y, min(0.76, lead_bottom)), 4)

    # Detect empty 'Question N continued' OR empty ruled worksheet continuation pages — with strict zero-loss protection
    # so pages containing real handwritten equations (like Q3 or Q9(b)) are NEVER flagged blank!
    is_blank_continuation = False
    is_zero_ink_question_page = False
    if not is_cover:
        substantive_body = [
            str(ln.get("text") or "").strip()
            for ln in (lines or [])
            if 0.08 <= float(ln.get("y", 0.5)) <= 0.96
            and str(ln.get("text") or "").strip()
            and not _is_boilerplate_line(str(ln.get("text") or "").strip())
            and not _CONTINUED_Q_PAGE_RE.search(str(ln.get("text") or ""))
            and not re.fullmatch(r"\d{1,2}\s*/\s*\d{1,2}|/\s*\d{1,2}|[A-Za-z0-9\-]{6,14}|\d{5,}|[A-Z0-9]{4}-[A-Z0-9]{5,}", str(ln.get("text") or "").strip())
            and len(re.sub(r"[^A-Za-z0-9\u4e00-\u9fff=+\-*/()]", "", str(ln.get("text") or ""))) >= 3
        ]
        has_real_math_or_words = any(
            bool(re.search(r"[=+\-*/()]|[0-9]{2,}|[A-Za-z]{4,}", s))
            for s in substantive_body
        )
        wz_ink = estimate_writing_zone_ink_ratio(rgb_image) if rgb_image is not None else 0.0
        has_student_plane_lines = any(bool(ln.get("_fromStudentInkPlane")) for ln in (lines or []))
        if is_born_digital_pdf and freehand_boxes is not None and len(body_freehand) == 0 and not has_student_plane_lines:
            has_real_printed_subquestions = bool(
                continued_q is None
                and not is_exam_reference_or_blank_filler_text(plain_text or raw_joined)
                and re.search(r"\[\s*[1-9][0-9]?\s*\]|\(\s*[1-9][0-9]?\s*\)", raw_joined)
            )
            if has_real_printed_subquestions:
                is_zero_ink_question_page = True
            elif continued_q is not None:
                is_blank_continuation = True
            elif not has_overlay and _DOTTED_OR_RULED_SLOT_RE.search(raw_joined):
                is_blank_continuation = True
        if not is_blank_continuation and not is_zero_ink_question_page and continued_q is not None:
            if not has_overlay and (not substantive_body or is_born_digital_pdf) and not (len(body_freehand) >= 1 or has_student_plane_lines):
                is_blank_continuation = True
            elif rgb_image is not None and wz_ink < 0.0012 and not substantive_body and not (len(body_freehand) >= 1 or has_student_plane_lines):
                is_blank_continuation = True
        elif not is_zero_ink_question_page and explicit_main_q is None and rgb_image is not None and (not substantive_body or not has_real_math_or_words) and wz_ink < 0.032:
            # Unnumbered blank ruled worksheet continuation sheet (e.g. Sheet 5/14 & 7/14 with only school banner + QR/frame + footer)
            has_worksheet_banner = any(
                re.search(r"(?i)homework|学校|\b\d{1,2}\s*/\s*\d{1,2}\b|/\s*14\b|202\d{5}", str(ln.get("text") or ""))
                for ln in (lines or [])
            )
            if has_worksheet_banner or (wz_ink < 0.0030 and len(lines or []) <= 4):
                is_blank_continuation = True

    return {
        "isCoverPage": is_cover,
        "isBlankContinuation": is_blank_continuation,
        "isZeroInkQuestionPage": is_zero_ink_question_page,
        "continuedQuestion": continued_q,
        "explicitMainQuestion": explicit_main_q,
        "topPrintedCutoffY": top_printed_cutoff_y,
        "hasHandwritingOverlay": bool(has_overlay and not is_cover and not is_blank_continuation),
    }


def _infer_page_exam_signals(lines: list[dict[str, Any]]) -> tuple[Optional[int], Optional[int], bool]:
    """Infer (printed_page_number, explicit_main_question, is_cover_page) from a single spatial page's lines."""
    if not lines:
        return None, None, False

    full_page_text = "\n".join(str(ln.get("text") or "").strip() for ln in lines if str(ln.get("text") or "").strip())
    joined_upper = " ".join(str(ln.get("text") or "") for ln in lines[:18]).upper()
    is_cover = bool(
        (
            ("CANDIDATE" in joined_upper or "INSTRUCTIONS" in joined_upper)
            and ("ANSWER ALL QUESTIONS" in joined_upper or "HOUR" in joined_upper or "TOTAL MARK" in joined_upper)
        )
        or is_exam_cover_or_instruction_page_text(full_page_text)
    )
    if is_cover:
        return 1, None, True

    first_q_y = 0.18
    for ln in lines:
        txt_q = str(ln.get("text") or "").strip()
        ly_q = float(ln.get("y", 0.5))
        lx_q = float(ln.get("x", 0.5))
        if ly_q >= 0.06 and lx_q <= 0.38 and not _is_boilerplate_line(txt_q):
            if _EXPLICIT_MAIN_Q_LINE_RE.match(txt_q) or re.match(r"^\s*\([a-h]\)\s+\S", txt_q, re.IGNORECASE):
                first_q_y = ly_q
                break

    top_header_cut_y = min(0.17, max(0.088, first_q_y - 0.01))
    _footer_fraction_re = re.compile(
        r"(?:^|\s|\|)(?:page\s*)?([1-9]|[12][0-9]|3[0-6])\s*(?:/|of)\s*([2-9]|[1-4][0-9])(?:\s*$|\s*\||\b)",
        re.IGNORECASE,
    )
    page_num: Optional[int] = None
    # v6.0.0: Prefer explicit bottom footer 'k / N' / 'Page k' BEFORE top-header standalone numbers,
    # so a printed question badge '9' or formula '21/7' never overrides footer '11/12' or '2/12'!
    for ln in lines:
        txt = str(ln.get("text") or "").strip()
        ly = float(ln.get("y", 0.5))
        if ly >= 0.80:
            m_bot = re.search(r"\bpage\s+([1-9]|[12][0-9]|3[0-6])\b", txt, re.IGNORECASE)
            if m_bot:
                page_num = int(m_bot.group(1))
                break
            if not re.search(r"(?i)\b(?:marks?|pts?|points?)\b|分|[=+*^]", txt):
                m_frac = _footer_fraction_re.search(txt)
                if m_frac:
                    p_cand, p_tot = int(m_frac.group(1)), int(m_frac.group(2))
                    if 1 <= p_cand <= p_tot <= 48:
                        page_num = p_cand
                        break
    if page_num is None:
        for ln in lines:
            txt = str(ln.get("text") or "").strip()
            ly = float(ln.get("y", 0.5))
            lx = float(ln.get("x", 0.5))
            if ly <= top_header_cut_y:
                if not re.search(r"(?i)\b(?:marks?|pts?|points?)\b|分", txt):
                    m_top_frac = _footer_fraction_re.search(txt)
                    if m_top_frac:
                        p_cand, p_tot = int(m_top_frac.group(1)), int(m_top_frac.group(2))
                        if 1 <= p_cand <= p_tot <= 48:
                            page_num = p_cand
                            break
                for part in txt.split("|"):
                    p_clean = part.strip()
                    m_top = _TOP_PAGE_NUM_RE.match(p_clean)
                    if m_top and (lx >= 0.20 or "page" in p_clean.lower() or len(lines) >= 3):
                        cand_p = int(m_top.group(1))
                        if 1 <= cand_p <= 36:
                            page_num = cand_p
                            break
                if page_num is not None:
                    break

    main_q: Optional[int] = None
    # Pass 1a: Authoritative worksheet/homework question banner ('第 1 题 Item 1 ... · Q8' -> 1) across all top lines first
    for ln in lines:
        raw_txt = str(ln.get("text") or "").strip()
        ly = float(ln.get("y", 0.5))
        if not raw_txt or ly > 0.30:
            continue
        auth_q = extract_authoritative_banner_main_q(raw_txt)
        if auth_q is not None and auth_q.isdigit() and 1 <= int(auth_q) <= 25:
            main_q = int(auth_q)
            break
    # Pass 1b: Secondary worksheet header patterns if no authoritative banner matched
    if main_q is None:
        for ln in lines:
            raw_txt = str(ln.get("text") or "").strip()
            ly = float(ln.get("y", 0.5))
            lx_w = float(ln.get("x", 0.0))
            if not raw_txt or ly > 0.30:
                continue
            for wp in _WORKSHEET_HEADER_MAIN_Q_PATTERNS:
                if raw_txt.lstrip().startswith("[") and lx_w > 0.32:
                    continue
                if "Q\\s*" in wp.pattern and re.search(
                    r"(?:Edexcel|CAIE|Cambridge|WMA|WME|WFM|WST|20\d{2}|Jan(?:uary)?|May|June?|Oct(?:ober)?|Nov(?:ember)?)",
                    raw_txt,
                    re.IGNORECASE,
                ):
                    continue
                mw = wp.search(raw_txt)
                if mw:
                    q_val = int(mw.group(1))
                    if 1 <= q_val <= 25:
                        main_q = q_val
                        break
            if main_q is not None:
                break

    # Pass 2: Standard exam booklet top-left main question number ('1.', '2 (a)', 'Question 3') strictly in left margin (x <= 0.23)
    if main_q is None and "THE PERIODIC TABLE OF ELEMENTS" not in joined_upper and "IMPORTANT VALUES, CONSTANTS" not in joined_upper:
        for ln in lines:
            raw_txt = str(ln.get("text") or "").strip()
            txt = re.sub(r"\s*\|\s*DO\s+NOT\s+WRITE\s+IN\s+THIS\s+AREA.*$", "", raw_txt, flags=re.IGNORECASE).strip()
            ly = float(ln.get("y", 0.5))
            lx = float(ln.get("x", 0.5))
            if not txt or ly < 0.052 or ly > 0.34 or lx > 0.23 or _is_boilerplate_line(txt):
                continue
            if ly < 0.066 and lx > 0.145 and not re.match(r"^\s*(?:q(?:uestion)?\b|[1-9][0-9]?\s*(?:\.\s*(?:\S|$)|\([a-h]\)))", txt, re.I):
                continue
            if str(ln.get("ocrLayer") or "") == "student_answer" and not re.match(r"^\s*(?:q(?:uestion)?\b|[1-9][0-9]?\s*(?:\([a-h1-9]\)|[.:]\s+))", txt, re.I):
                continue
            # Never treat a bare standalone integer ('3', '9', '11') without punctuation or stem words as a main question!
            if re.fullmatch(r"[0-9]{1,2}", txt):
                continue
            if page_num is not None and re.match(rf"^{page_num}\s*$", txt):
                continue
            if _MATH_EXPR_LEADING_DIGIT_RE.match(txt) and not re.match(r"^\s*(?:q(?:uestion)?\b|[1-9][0-9]?\s*(?:[.:]\s+[A-Z(]|\([a-h]\)\s+[A-Z]))", txt, re.I):
                continue
            m_q = _EXPLICIT_MAIN_Q_LINE_RE.match(txt)
            if m_q:
                q_str = m_q.group(1) or m_q.group(2) or ""
                if q_str.isdigit() and 1 <= int(q_str) <= 25:
                    main_q = int(q_str)
                    break
    return page_num, main_q, False


def _order_image_spatial_pages_by_exam_sequence(raw_pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Sort messy / out-of-order student script uploads (separate photos, multiple PDFs, or scrambled scans)
    into natural exam sequence using printed page numbers ('Page 4', '8/14', '9/14') or main question anchors,
    while keeping unnumbered continuation sheets attached right after their parent question page.
    """
    if len(raw_pages) < 2:
        return raw_pages

    # Group Left+Right halves of a single 2-page spread ONLY when one half lacks its own printed page number;
    # otherwise evaluate each spatial page cleanly so scrambled PDFs and multi-file uploads both sort accurately.
    groups: list[list[dict[str, Any]]] = []
    page_signals_cache: list[tuple[Optional[int], Optional[int], bool, Optional[int]]] = []
    for pg in raw_pages:
        p_lns = pg.get("lines") or []
        p_no, q_no, is_cov = _infer_page_exam_signals(p_lns)
        if q_no is None and pg.get("explicitMainQuestion") is not None:
            try:
                q_no = int(pg["explicitMainQuestion"])
            except (TypeError, ValueError):
                pass
        cont_no: Optional[int] = None
        if pg.get("continuedQuestion") is not None:
            try:
                cont_no = int(pg["continuedQuestion"])
            except (TypeError, ValueError):
                pass
        if cont_no is None:
            pg_blob = " ".join(str(ln.get("text") or "") for ln in p_lns[:12])
            m_c = _CONTINUED_Q_PAGE_RE.search(pg_blob)
            if m_c:
                cont_no = int(m_c.group(1))
        page_signals_cache.append((p_no, q_no, bool(is_cov or pg.get("isCoverPage")), cont_no))

    idx_p = 0
    while idx_p < len(raw_pages):
        cur_pg = raw_pages[idx_p]
        if (
            idx_p + 1 < len(raw_pages)
            and cur_pg.get("fileName") == raw_pages[idx_p + 1].get("fileName")
            and cur_pg.get("sourcePage") == raw_pages[idx_p + 1].get("sourcePage")
            and bool(cur_pg.get("spreadSide"))
            and bool(raw_pages[idx_p + 1].get("spreadSide"))
            and (page_signals_cache[idx_p][0] is None or page_signals_cache[idx_p + 1][0] is None)
        ):
            groups.append([cur_pg, raw_pages[idx_p + 1]])
            idx_p += 2
        else:
            groups.append([cur_pg])
            idx_p += 1
    if len(groups) < 2:
        return raw_pages

    # v6.0.0 Single-PDF Ordered Safety Guard:
    # NEVER scramble a single PDF whose explicit main-question sequence is already strictly non-decreasing
    # (e.g. [1,2,3,4,5,6,7,8,9] with unheaded continuation sheets) — noisy OCR page numbers (like '21' from '21/7')
    # previously moved Q9 between Q8 and Q8(b..e) and orphaned entire sub-questions!
    unique_files = {str(pg.get("fileName") or "") for pg in raw_pages}
    exp_q_seq = [s[1] for s in page_signals_cache if s[1] is not None]
    if (
        len(unique_files) == 1
        and len(exp_q_seq) >= 3
        and all(exp_q_seq[i] <= exp_q_seq[i + 1] for i in range(len(exp_q_seq) - 1))
    ):
        return raw_pages

    # Also reject impossible page numbers (> max_valid_page) and duplicate page-number collisions from OCR noise
    n_total_pages = len(raw_pages)
    max_valid_page = n_total_pages if len(unique_files) == 1 else 48
    valid_p_counts: dict[int, int] = {}
    for s in page_signals_cache:
        if s[0] is not None and 1 <= s[0] <= max_valid_page:
            valid_p_counts[s[0]] = valid_p_counts.get(s[0], 0) + 1
    page_signals_cache = [
        (p_no if (p_no is not None and 1 <= p_no <= max_valid_page and valid_p_counts.get(p_no, 0) == 1) else None, q_no, is_cov, cont_no)
        for p_no, q_no, is_cov, cont_no in page_signals_cache
    ]

    # Choose ONE consistent primary sort axis across all groups (printed page numbers OR main-question numbers)
    # so we never mix page-number scale (1..14) with 2*question-number scale (2..18).
    grp_p_keys: list[Optional[float]] = []
    grp_q_keys: list[Optional[float]] = []
    cursor = 0
    for grp in groups:
        g_sigs = page_signals_cache[cursor : cursor + len(grp)]
        cursor += len(grp)
        has_cov = any(s[2] for s in g_sigs)
        p_vals = [float(s[0] - sub_i) for sub_i, s in enumerate(g_sigs) if s[0] is not None]
        q_vals: list[float] = []
        for sub_i, (_pn, qn, _cv, cn) in enumerate(g_sigs):
            if cn is not None:
                q_vals.append(float(cn) + 0.40 - (0.15 if sub_i > 0 else 0.0))
            elif qn is not None:
                q_vals.append(float(qn) - (0.35 if sub_i > 0 else 0.0))
        grp_p_keys.append(0.5 if has_cov else (min(p_vals) if p_vals else None))
        grp_q_keys.append(0.5 if has_cov else (min(q_vals) if q_vals else None))

    p_count = sum(1 for k in grp_p_keys if k is not None)
    q_count = sum(1 for k in grp_q_keys if k is not None)
    use_page_axis = p_count >= 2 and (p_count >= q_count or p_count >= max(2, int(0.65 * len(groups))))
    primary_keys = grp_p_keys if use_page_axis else grp_q_keys

    anchored_seq = [k for k in primary_keys if k is not None]
    if len(anchored_seq) < 2 or all(anchored_seq[i] <= anchored_seq[i + 1] for i in range(len(anchored_seq) - 1)):
        return raw_pages

    # Attach any unanchored continuation sheet right after its preceding uploaded group (never dump at end of exam!)
    resolved_groups: list[tuple[float, int, list[dict[str, Any]]]] = []
    last_anchor_key: Optional[float] = None
    unanchored_step = 0
    for orig_idx, (k_val, grp) in enumerate(zip(primary_keys, groups)):
        if k_val is not None:
            eff_key = float(k_val)
            last_anchor_key = eff_key
            unanchored_step = 0
        elif not use_page_axis and grp_p_keys[orig_idx] is not None and last_anchor_key is not None:
            unanchored_step += 1
            eff_key = last_anchor_key + 0.18 * unanchored_step
        elif last_anchor_key is not None:
            unanchored_step += 1
            eff_key = last_anchor_key + 0.18 * unanchored_step
        else:
            # Leading unanchored sheet before first detected anchor
            first_known = anchored_seq[0]
            eff_key = first_known - 0.25 * (len(groups) - orig_idx)
        resolved_groups.append((eff_key, orig_idx, grp))

    resolved_groups.sort(key=lambda item: (item[0], item[1]))
    rebuilt: list[dict[str, Any]] = []
    for _k, _idx, grp in resolved_groups:
        for pg in grp:
            new_p = len(rebuilt) + 1
            pg["pageNumber"] = new_p
            for ln in pg.get("lines") or []:
                ln["page"] = new_p
            rebuilt.append(pg)
    return rebuilt


_MARK_BRACKET_END_RE = re.compile(
    r"(?:\[\s*(?:total\s*:?\s*)?\d+(?:\.\d+)?(?:\s*marks?)?\s*\]|\(\s*\d+(?:\.\d+)?\s*marks?\s*\))\s*$",
    re.IGNORECASE,
)


_GENERIC_STEM_STOP_WORDS = {
    "find", "show", "state", "give", "write", "down", "calculate", "determine", "solve",
    "hence", "otherwise", "using", "use", "value", "values", "equation", "expression",
    "form", "simplest", "exact", "figure", "diagram", "curve", "line", "point", "points",
    "marks", "mark", "total", "question", "answer", "working", "where", "when", "given",
    "that", "this", "from", "with", "your", "three", "significant", "figures", "decimal",
}


def page_starts_new_unnumbered_question(pg: dict[str, Any]) -> bool:
    """
    Return True when a page without `explicitMainQuestion` / `continuedQuestion` clearly begins a
    brand-new question (e.g. unnumbered homework/worksheet problem with a top printed stem, printed
    `(a)` prompt, `[marks]` brackets, or leading `(a)` / `a)` sub-part), rather than continuing
    overflow working from the preceding page's question.
    """
    if not isinstance(pg, dict) or pg.get("isCoverPage") or pg.get("isBlankContinuation"):
        return False
    if pg.get("continuedQuestion") is not None:
        return False
    if pg.get("explicitMainQuestion") is not None:
        return True
    if float(pg.get("topPrintedCutoffY") or 0.0) >= 0.105:
        return True

    lines = pg.get("lines") or []
    printed_prompt_count = 0
    mark_badge_count = 0
    first_student_alpha = ""
    for ln in sorted(lines, key=lambda item: (float(item.get("y", 0.5)), float(item.get("x", 0.0)))):
        txt = strip_glued_margin_stamp_text(str(ln.get("text") or "").strip())
        if not txt or _is_boilerplate_line(txt):
            continue
        ly = float(ln.get("y", 0.5))
        if ly > 0.78:
            continue
        is_printed = bool(
            ln.get("_isNativePdfText")
            or ln.get("isPrintedQuestion")
            or str(ln.get("ocrLayer") or "") == "printed_question"
            or _is_likely_printed_question_line(txt)
        )
        if ly <= 0.58 and re.match(r"^\s*\(a\)\s+[A-Za-z\u4e00-\u9fff]{2,}", txt):
            return True
        if is_printed and ly <= 0.62:
            printed_prompt_count += 1
        if ly <= 0.25 and re.search(r"(?i)\b[1-9][0-9]?\s*(?:分\s*marks?|marks?)\b", txt):
            mark_badge_count += 1
        if ly <= 0.68 and (
            _MARK_BRACKET_END_RE.search(txt)
            or re.search(r"(?:^|\s|\|)(\[[1-9][0-9]?\]|\([1-9][0-9]?\))\s*$", txt)
        ):
            mark_badge_count += 1
        m_sub = re.match(r"^\s*(?:\(([a-h])\)|([a-h])\s*[):])(?:\s|$|[-+0-9A-Za-z(\\[])", txt, re.IGNORECASE)
        if m_sub and not is_printed and not first_student_alpha:
            first_student_alpha = (m_sub.group(1) or m_sub.group(2) or "").lower()
            if first_student_alpha == "a" and ly <= 0.55:
                return True

    if printed_prompt_count >= 2 or (printed_prompt_count >= 1 and mark_badge_count >= 1) or mark_badge_count >= 2:
        return True
    return False


def infer_unnumbered_page_main_questions(
    pages_meta: Optional[list[dict[str, Any]]],
    rubric: Optional[list[Any]],
) -> dict[int, int]:
    """
    Resolve `inferredMainQuestion` and `inferredContinuationQuestion` on multi-page worksheets where
    some or all problems omit explicit main-question numbers ('1.', '4.', '6.') and only print stems +
    `(a)`, `(b)`, `(c)` sub-parts (e.g., A-Level homework booklets compiled from past-paper clips).
    """
    if not pages_meta or not rubric:
        return {}
    active_pages = [
        p for p in pages_meta
        if isinstance(p, dict) and not p.get("isCoverPage") and not p.get("isBlankContinuation")
    ]
    if not active_pages:
        return {}
    if all((p.get("explicitMainQuestion") is not None or p.get("continuedQuestion") is not None) for p in active_pages):
        return {}

    active_pages.sort(key=lambda p: int(p.get("globalIndex") or p.get("pageNumber") or 0))

    rubric_mains_ordered: list[str] = []
    sub_alphas_by_m: dict[str, set[str]] = {}
    sub_marks_by_m: dict[str, list[int]] = {}
    tokens_by_m: dict[str, set[str]] = {}
    nums_by_m: dict[str, set[str]] = {}
    dom_by_m: dict[str, set[str]] = {}
    _dom_re = re.compile(
        r"(?i)\b(?:sin|cos|tan|sec|cosec|cot|sinh|cosh|tanh|arcsin|arccos|arctan|ln|log|exp|sqrt|"
        r"integral|differentiate|gradient|subscribers|model|binomial|series|partial|induction|"
        r"matrix|matrices|vector|plane|complex|argand|locus|momentum|impulse|equilibrium|"
        r"select|from|where|ethernet|compiler|interpreter|referential|mitosis|meiosis|enthalpy)\b"
    )
    for item in rubric:
        qn = str(getattr(item, "questionNumber", "") or "")
        mn, al, _rm = split_question_hierarchy(qn)
        if not mn or not mn.isdigit():
            continue
        if mn not in rubric_mains_ordered:
            rubric_mains_ordered.append(mn)
        if al:
            sub_alphas_by_m.setdefault(mn, set()).add(al.lower())
        mx = getattr(item, "maxQuestionMarks", 0)
        try:
            if float(mx) > 0 and float(mx).is_integer():
                sub_marks_by_m.setdefault(mn, []).append(int(float(mx)))
        except (TypeError, ValueError):
            pass
        blob = f"{getattr(item, 'questionStem', '') or ''} {getattr(item, 'criteria', '') or ''}"
        t_set = {
            t.lower() for t in tokenize(blob)
            if len(t) >= 3 and t.lower() not in _GENERIC_STEM_STOP_WORDS
        }
        tokens_by_m.setdefault(mn, set()).update(t_set)
        n_set = {
            n for n in re.findall(r"\b\d+(?:\.\d+)?\b", blob)
            if (len(n.replace(".", "")) >= 2 or "." in n) and n not in {"10", "12", "2023", "2024", "2025", "2026"}
        }
        nums_by_m.setdefault(mn, set()).update(n_set)
        dom_by_m.setdefault(mn, set()).update(m_d.lower() for m_d in _dom_re.findall(blob))

    if len(rubric_mains_ordered) < 2:
        return {}

    assigned_mains: set[str] = {
        str(int(p.get("explicitMainQuestion") or p.get("continuedQuestion")))
        for p in active_pages
        if (p.get("explicitMainQuestion") is not None or p.get("continuedQuestion") is not None)
        and str(int(p.get("explicitMainQuestion") or p.get("continuedQuestion"))) in rubric_mains_ordered
    }

    def _page_features(pg_obj: dict[str, Any]) -> tuple[set[str], set[str], set[str], set[str], list[int]]:
        lns = pg_obj.get("lines") or []
        texts = [strip_glued_margin_stamp_text(str(l.get("text") or "").strip()) for l in lns if str(l.get("text") or "").strip()]
        if pg_obj.get("pageText"):
            texts.append(str(pg_obj["pageText"]))
        for seg in (pg_obj.get("handwritingSegments") or []):
            if isinstance(seg, dict) and seg.get("transcription"):
                texts.append(str(seg["transcription"]))
        full_b = "\n".join(t for t in texts if not _is_boilerplate_line(t))
        p_toks = {t.lower() for t in tokenize(full_b) if len(t) >= 3 and t.lower() not in _GENERIC_STEM_STOP_WORDS}
        p_nums = {
            n for n in re.findall(r"\b\d+(?:\.\d+)?\b", full_b.replace(" ", "")) + re.findall(r"\b\d+(?:\.\d+)?\b", full_b)
            if (len(n.replace(".", "")) >= 2 or "." in n) and n not in {"10", "12", "14", "2023", "2024", "2025", "2026"}
        }
        p_dom = {d.lower() for d in _dom_re.findall(full_b)}
        p_alphas: set[str] = set()
        p_marks: list[int] = []
        for l_obj in lns:
            lt = strip_glued_margin_stamp_text(str(l_obj.get("text") or "").strip())
            if not lt or _is_boilerplate_line(lt) or float(l_obj.get("y", 0.5)) > 0.96:
                continue
            ma = re.match(r"^\s*(?:\(([a-h])\)|([a-h])\s*[):])(?:\s|$|[-+0-9A-Za-z(\\[])", lt, re.IGNORECASE)
            if ma:
                p_alphas.add((ma.group(1) or ma.group(2) or "").lower())
            if float(l_obj.get("y", 0.5)) <= 0.68:
                mb = re.search(r"(?:^|\s|\|)(?:\[([1-9][0-9]?)\]|\(([1-9][0-9]?)\))\s*$", lt)
                if mb:
                    mv = int(mb.group(1) or mb.group(2))
                    if 1 <= mv <= 15:
                        p_marks.append(mv)
        return p_toks, p_nums, p_dom, p_alphas, p_marks

    def _score_page_for_main(
        p_feats: tuple[set[str], set[str], set[str], set[str], list[int]],
        cand_m: str,
        prev_m: Optional[int],
        is_first_page: bool,
    ) -> float:
        p_toks, p_nums, p_dom, p_alphas, p_marks = p_feats
        sc = (
            len(p_toks & tokens_by_m.get(cand_m, set())) * 1.9
            + len(p_nums & nums_by_m.get(cand_m, set())) * 2.4
            + len(p_dom & dom_by_m.get(cand_m, set())) * 2.2
        )
        m_alphas = sub_alphas_by_m.get(cand_m, set())
        if p_alphas and m_alphas:
            if p_alphas == m_alphas and len(m_alphas) >= 2:
                sc += 3.0
            elif p_alphas.issubset(m_alphas):
                sc += 1.6
            else:
                extra = p_alphas - m_alphas
                if extra:
                    sc -= 2.4 * len(extra)
        m_marks = sub_marks_by_m.get(cand_m, [])
        if p_marks and m_marks:
            if p_marks == m_marks:
                sc += 3.5
            elif len(p_marks) >= 2 and p_marks == m_marks[: len(p_marks)]:
                sc += 2.4
            elif len(p_marks) == 1 and len(m_marks) == 1 and p_marks[0] == m_marks[0]:
                sc += 1.8
        if cand_m in assigned_mains:
            sc -= 6.5
        elif prev_m is not None and int(cand_m) == prev_m + 1:
            sc += 2.8
        elif prev_m is not None and int(cand_m) > prev_m + 1:
            sc += max(0.0, 1.0 - 0.35 * (int(cand_m) - prev_m - 1))
        elif prev_m is None and is_first_page and cand_m == rubric_mains_ordered[0]:
            sc += 2.5
        return sc

    resolved_by_pno: dict[int, int] = {}
    cur_owner: Optional[int] = None
    for idx_pg, pg in enumerate(active_pages):
        pno = int(pg.get("globalIndex") or pg.get("pageNumber") or (idx_pg + 1))
        exp_m = pg.get("explicitMainQuestion")
        cnt_m = pg.get("continuedQuestion")
        if exp_m is not None or cnt_m is not None:
            cur_owner = int(exp_m if exp_m is not None else cnt_m)
            assigned_mains.add(str(cur_owner))
            resolved_by_pno[pno] = cur_owner
            continue

        pg.pop("inferredMainQuestion", None)
        pg.pop("inferredContinuationQuestion", None)
        feats = _page_features(pg)
        starts_new = page_starts_new_unnumbered_question(pg)

        if not starts_new and cur_owner is not None:
            p_alphas = feats[3]
            owner_str = str(cur_owner)
            owner_alphas = sub_alphas_by_m.get(owner_str, set())
            # Check that continuation subparts (e.g. b, c, d on Page 9 of Q6) fit cur_owner rather than starting a brand-new topic
            if "a" not in p_alphas and (not p_alphas or not owner_alphas or p_alphas.issubset(owner_alphas)):
                pg["inferredContinuationQuestion"] = cur_owner
                resolved_by_pno[pno] = cur_owner
                continue

        scores = {
            m: _score_page_for_main(feats, m, cur_owner, idx_pg == 0)
            for m in rubric_mains_ordered
        }
        best_m, best_sc = max(scores.items(), key=lambda kv: kv[1])
        if best_sc >= 2.2:
            cur_owner = int(best_m)
            assigned_mains.add(best_m)
            pg["inferredMainQuestion"] = cur_owner
            resolved_by_pno[pno] = cur_owner
        elif starts_new:
            # Even if OCR text was sparse, break continuation carry-over so this new question page never pollutes the previous question!
            cur_owner = None

    return resolved_by_pno
