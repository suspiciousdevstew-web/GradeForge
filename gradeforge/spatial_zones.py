# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import re
from typing import Any, Optional
from PIL import Image
from .extraction import (
    is_exam_reference_or_blank_filler_text,
)
from .precision import normalize_question_key
from .rubric import (
    QUESTION_COMMAND_RE,
    _is_likely_printed_question_line,
    _is_slice_boilerplate_line,
    extract_authoritative_banner_main_q,
    match_contextual_question_heading,
    question_heading_regex,
    sanitize_question_stem_for_item,
    split_question_hierarchy,
    strip_trailing_mark_bracket,
    tokenize,
)
from .chem_visual_scanner import (
    scan_scientific_graphic_zone_on_device,
)
from .spatial_pages import (
    _ANSWER_PROMPT_LINE_RE,
    _CONTINUATION_ARROW_OR_TEXT_RE,
)
from .spatial_page_signals import (
    _DOTTED_OR_RULED_SLOT_RE,
    _EXPLICIT_MAIN_Q_LINE_RE,
    _MARK_BRACKET_END_RE,
    _MATH_EXPR_LEADING_DIGIT_RE,
    infer_unnumbered_page_main_questions,
)


def extract_template_question_zones(
    pages: list[dict[str, Any]],
    rubric: list[Any],
    *,
    descender_buffer: float = 0.06,
) -> dict[str, dict[str, Any]]:
    """
    Extract exact `[page, x_start, y_start, x_end, y_end]` regions strictly anchored between
    sub-question stems (`(a)`, `(b)`, `(i)`) at the top and right-margin mark brackets (`[1]`, `[2]`, `[4]`)
    at the bottom, plus a `6%` (`0.06`) vertical buffer below dotted lines for descenders/overflow,
    clamped strictly above the next sub-question stem so sibling columns/parts NEVER merge!
    """
    if not pages or not rubric:
        return {}

    infer_unnumbered_page_main_questions(pages, rubric)
    q_patterns = [
        (normalize_question_key(r.questionNumber), r.questionNumber, question_heading_regex(r.questionNumber))
        for r in rubric
    ]
    norm_to_canonical = {nk: rq for nk, rq, _ in q_patterns}
    main_groups = {
        split_question_hierarchy(r.questionNumber)[0]
        for r in rubric
        if split_question_hierarchy(r.questionNumber)[0]
    }
    rubric_token_map: dict[str, set[str]] = {}
    for r in rubric:
        nk = normalize_question_key(r.questionNumber)
        rubric_token_map[nk] = set(tokenize(f"{r.criteria} {r.questionStem}"))

    all_lines: list[dict[str, Any]] = []
    primary_locked_page_by_main: dict[str, int] = {}
    for p_idx, pg in enumerate(pages, start=1):
        if pg.get("isCoverPage"):
            continue
        src_lns = sorted(
            (pg.get("nativePdfLines") or pg.get("lines") or []),
            key=lambda item: (float(item.get("y", 0.0)), float(item.get("x", 0.0))),
        )
        if pg.get("isBlankContinuation"):
            # Skip 'Question N continued', 'BLANK PAGE', 'Periodic Table', and 'Important values',
            # EXCEPT keep genuine unattempted question pages (like s25_24 P9 4(d) or w25_23 P13 4(b)(iii)) so their zones anchor as 0-ink blanks!
            pg_blob = " ".join(str(x.get("text") or "") for x in src_lns[:25])
            if (
                pg.get("continuedQuestion") is not None
                or is_exam_reference_or_blank_filler_text(pg_blob)
                or not re.search(r"\[\s*[1-9]\s*\]|\([1-9]\)", pg_blob)
            ):
                continue
        p_no = int(pg.get("pageNumber") or pg.get("templatePage") or p_idx)
        pg_meta_q = pg.get("explicitMainQuestion") or pg.get("continuedQuestion")
        pg_inf_q = pg.get("inferredMainQuestion") or pg.get("inferredContinuationQuestion")
        distinct_page_mains: set[str] = set()
        if pg_meta_q is not None and str(int(pg_meta_q)) in main_groups:
            distinct_page_mains.add(str(int(pg_meta_q)))
        for sln in src_lns:
            if sln.get("_fromStudentInkPlane") or str(sln.get("ocrLayer") or "") in {"student_answer", "crossed_out"}:
                continue
            stxt = str(sln.get("text") or "").strip()
            if not stxt:
                continue
            bq = extract_authoritative_banner_main_q(stxt)
            if bq is not None and str(bq) in main_groups:
                distinct_page_mains.add(str(bq))
                continue
            slx = float(sln.get("x", 0.5))
            if slx <= 0.145 and not _is_slice_boilerplate_line(stxt) and not _MATH_EXPR_LEADING_DIGIT_RE.match(stxt):
                mq_m = _EXPLICIT_MAIN_Q_LINE_RE.match(stxt)
                mq_tok = (mq_m.group(1) or mq_m.group(2) or "") if mq_m else ""
                if mq_tok and mq_tok in main_groups and (_is_likely_printed_question_line(stxt) or re.search(r"\([a-h1-9]\)", stxt, re.I)):
                    distinct_page_mains.add(mq_tok)
        page_lock_main = (
            str(int(pg_meta_q))
            if (pg_meta_q is not None and str(int(pg_meta_q)) in main_groups and len(distinct_page_mains) <= 1)
            else ""
        )
        page_inferred_main = (
            str(int(pg_inf_q))
            if (not page_lock_main and pg_inf_q is not None and str(int(pg_inf_q)) in main_groups)
            else ""
        )
        eff_single_main = page_lock_main or (page_inferred_main if len(distinct_page_mains) <= 1 else "")
        if eff_single_main and pg.get("continuedQuestion") is None and pg.get("inferredContinuationQuestion") is None:
            primary_locked_page_by_main.setdefault(eff_single_main, p_no)
        pg_cut_y = float(pg.get("topPrintedCutoffY") or 0.0)
        pg_vec_auth = bool(pg.get("vectorInkAuthoritative"))
        pg_glyph_strokes = [
            (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            for b in (pg.get("freehandInkBoxes") or [])
            if pg_vec_auth and len(b) >= 4 and (float(b[3]) - float(b[1])) >= 0.008 and (float(b[2]) - float(b[0])) <= 0.25
        ]
        for ln in src_lns:
            if ln.get("_fromStudentInkPlane") or str(ln.get("ocrLayer") or "") == "crossed_out":
                continue
            txt = str(ln.get("text") or "").strip()
            if txt:
                cp = dict(ln)
                cp["page"] = p_no
                if pg_glyph_strokes and not re.match(r"^\s*(?:[1-9][0-9]?\s+\([a-h]\)|\([a-hivx1-9]{1,4}\))", txt, re.I):
                    wds = cp.get("words") or []
                    probe_wds = wds if wds else [{"x": float(cp.get("x", 0.0)), "y": float(cp.get("y", 0.0)), "w": float(cp.get("w", 0.05)), "h": float(cp.get("h", 0.018))}]
                    hit_w = 0
                    hit_stroke_ids: set[int] = set()
                    for wd_b in probe_wds:
                        wx0, wy0 = float(wd_b.get("x", 0.0)), float(wd_b.get("y", 0.0))
                        wx1, wy1 = wx0 + float(wd_b.get("w", 0.01)), wy0 + float(wd_b.get("h", 0.015))
                        wd_matched = False
                        for s_i, (sx0, sy0, sx1, sy1) in enumerate(pg_glyph_strokes):
                            if min(wx1, sx1) > max(wx0, sx0) and min(wy1, sy1) > max(wy0, sy0):
                                wd_matched = True
                                hit_stroke_ids.add(s_i)
                        if wd_matched:
                            hit_w += 1
                    if len(hit_stroke_ids) >= 3 and hit_w >= max(1, int(len(probe_wds) * 0.58)):
                        cp["_overlapsStudentVectorInk"] = True
                if page_lock_main:
                    cp["pageLockMainQ"] = page_lock_main
                elif page_inferred_main:
                    cp["pageInferredMainQ"] = page_inferred_main
                if pg_cut_y > 0.05:
                    cp["pageTopPrintedCutoffY"] = pg_cut_y
                all_lines.append(cp)
    if not all_lines:
        return {}

    stem_hits: list[tuple[int, str, int, float]] = []  # (line_idx, norm_q, page, y_top)
    seen_norms: set[str] = set()
    cur_main = ""
    cur_alpha = ""
    cur_main_explicit = False
    prev_page_no: Optional[int] = None
    for idx, ln in enumerate(all_lines):
        cur_page_no = int(ln["page"])
        page_lock = str(ln.get("pageLockMainQ") or "")
        page_inf = str(ln.get("pageInferredMainQ") or "")
        if cur_page_no != prev_page_no:
            prev_page_no = cur_page_no
            if page_lock and page_lock in main_groups:
                cur_main = page_lock
                cur_alpha = ""
                cur_main_explicit = True
            else:
                cur_main_explicit = False
                if page_inf and page_inf in main_groups and page_inf != cur_main:
                    cur_main = page_inf
                    cur_alpha = ""
        elif page_lock and page_lock in main_groups:
            cur_main = page_lock
            cur_main_explicit = True
        txt = str(ln.get("text") or "").strip()
        if str(ln.get("ocrLayer") or "") == "student_answer":
            cut_y_ln = float(ln.get("pageTopPrintedCutoffY") or 0.0)
            if re.match(r"^\s*[a-h]\s*\)", txt, re.IGNORECASE) or (cut_y_ln > 0.05 and float(ln.get("y", 0.0)) > cut_y_ln + 0.01):
                continue
        if _is_slice_boilerplate_line(txt) and not _MARK_BRACKET_END_RE.search(txt):
            continue
        lx = float(ln.get("x", 0.0))
        # Indented body lines (x > 0.145) can start sub-questions '(a)' / '(i)', NEVER bare main question numbers ('1', '2')!
        if (
            lx > 0.145
            and re.match(r"^\s*[1-9][0-9]?(?!\s*\([a-hivx]{1,4}\))", txt, re.IGNORECASE)
            and not re.match(r"^\s*(?:q(?:uestion)?|problem|prob|exercise|ex|task|item|第)\b", txt, re.IGNORECASE)
        ):
            continue
        lookahead = "\n".join(
            str(all_lines[k].get("text") or "")
            for k in range(idx, min(len(all_lines), idx + 6))
            if int(all_lines[k]["page"]) == cur_page_no
        )
        prev_main = cur_main
        matched_q, new_main, new_alpha = match_contextual_question_heading(
            txt,
            explicit_patterns=q_patterns,
            norm_to_canonical=norm_to_canonical,
            main_groups=main_groups,
            current_main=cur_main,
            current_alpha=cur_alpha,
            allow_relative=(lx <= 0.46),
            seen_norms=seen_norms,
            window_text=lookahead,
            rubric_token_map=rubric_token_map,
            main_is_explicit=cur_main_explicit,
        )
        if page_lock and page_lock in main_groups:
            new_main = page_lock
            cur_main_explicit = True
            if matched_q is not None:
                mq_hit = split_question_hierarchy(norm_to_canonical.get(matched_q, matched_q))[0]
                if mq_hit and mq_hit != page_lock:
                    matched_q = None
            if (
                matched_q is None
                and f"{page_lock}a" in norm_to_canonical
                and f"{page_lock}a" not in seen_norms
                and f"{page_lock}b" not in seen_norms
                and lx <= 0.35
                and float(ln.get("y", 1.0)) <= 0.48
                and (ln.get("_isNativePdfText") or ln.get("isPrintedQuestion") or str(ln.get("ocrLayer") or "") == "printed_question")
                and QUESTION_COMMAND_RE.match(re.sub(r"^\s*[\|:\-.,;]+\s*", "", txt))
                and re.search(r"(?:^|\n)\s*\(b\)\s+\S", lookahead, re.IGNORECASE)
            ):
                matched_q = f"{page_lock}a"
                new_alpha = "a"
            elif (
                matched_q is None
                and f"{page_lock}a" in seen_norms
                and f"{page_lock}b" in norm_to_canonical
                and f"{page_lock}b" not in seen_norms
                and f"{page_lock}c" not in norm_to_canonical
                and float(ln.get("y", 1.0)) <= 0.52
                and (ln.get("_isNativePdfText") or ln.get("isPrintedQuestion") or str(ln.get("ocrLayer") or "") == "printed_question")
                and stem_hits
                and stem_hits[-1][1] == f"{page_lock}a"
                and stem_hits[-1][2] == cur_page_no
                and any(
                    _MARK_BRACKET_END_RE.search(str(all_lines[k].get("text") or "").strip())
                    for k in range(stem_hits[-1][0], idx)
                    if int(all_lines[k]["page"]) == cur_page_no
                )
            ):
                matched_q = f"{page_lock}b"
                new_alpha = "b"
        elif new_main and new_main != prev_main and lx <= 0.145 and re.match(
            rf"^\s*(?:(?:q(?:uestion)?|problem|prob|exercise|task|item)\.?\s*)?{re.escape(new_main)}\b",
            txt,
            re.IGNORECASE,
        ):
            cur_main_explicit = True
        cur_main, cur_alpha = new_main, new_alpha
        if matched_q is not None and matched_q not in seen_norms:
            seen_norms.add(matched_q)
            stem_hits.append((idx, matched_q, cur_page_no, float(ln.get("y", 0.0))))

    zones: dict[str, dict[str, Any]] = {}
    for h_i, (s_idx, norm_k, s_page, s_y) in enumerate(stem_hits):
        next_idx = stem_hits[h_i + 1][0] if h_i + 1 < len(stem_hits) else len(all_lines)
        next_page = stem_hits[h_i + 1][2] if h_i + 1 < len(stem_hits) else None
        next_stem_y = stem_hits[h_i + 1][3] if h_i + 1 < len(stem_hits) else None
        prev_same_page_bottom = 0.04
        if h_i > 0 and stem_hits[h_i - 1][2] == s_page:
            prev_zone = zones.get(stem_hits[h_i - 1][1])
            prev_same_page_bottom = float(prev_zone["y_end"]) if prev_zone else float(stem_hits[h_i - 1][3])

        slice_lines = [ln for ln in all_lines[s_idx:next_idx] if int(ln["page"]) == s_page]
        if not slice_lines:
            continue

        # Locate right-margin '[marks]' bracket bottom inside this sub-question slice
        mark_bracket_bottom: Optional[float] = None
        has_standalone_bottom_box_bracket = False
        from .chem_graphics import is_noisy_ocr_on_drawn_structure

        last_prompt_text_bottom = s_y
        answer_line_ln: Optional[dict[str, Any]] = None
        for ln in slice_lines:
            txt = str(ln.get("text") or "").strip()
            ln_top = float(ln.get("y", 0.0))
            ln_bot = ln_top + float(ln.get("h", 0.018))
            is_printed_ln = (
                (
                    ln.get("_isNativePdfText")
                    or ln.get("isPrintedQuestion")
                    or str(ln.get("ocrLayer") or "") == "printed_question"
                    or ln.get("ocrLayer") is None
                )
                and not ln.get("_overlapsStudentVectorInk")
            )
            if _ANSWER_PROMPT_LINE_RE.search(txt):
                answer_line_ln = ln
            core_no_mark = strip_trailing_mark_bracket(txt)
            is_clean_prompt_core = bool(core_no_mark and not is_noisy_ocr_on_drawn_structure(core_no_mark))
            if _MARK_BRACKET_END_RE.search(txt):
                mark_bracket_bottom = max(mark_bracket_bottom or 0.0, ln_bot)
                if "[" in txt and not core_no_mark and (ln_top - last_prompt_text_bottom) >= 0.035:
                    has_standalone_bottom_box_bracket = True
                elif is_printed_ln and is_clean_prompt_core:
                    last_prompt_text_bottom = max(last_prompt_text_bottom, ln_bot)
            else:
                found_wd_bracket = False
                for wd in ln.get("words") or []:
                    wt = str(wd.get("text") or "").strip()
                    if re.fullmatch(r"\[\s*\d+(?:\.\d+)?\s*\]", wt) and float(wd.get("x", 0.0)) >= 0.72:
                        wd_top = float(wd.get("y", 0.0))
                        mark_bracket_bottom = max(
                            mark_bracket_bottom or 0.0,
                            wd_top + float(wd.get("h", 0.018)),
                        )
                        found_wd_bracket = True
                        if not core_no_mark and (wd_top - last_prompt_text_bottom) >= 0.035:
                            has_standalone_bottom_box_bracket = True
                if is_printed_ln and is_clean_prompt_core and not found_wd_bracket:
                    last_prompt_text_bottom = max(last_prompt_text_bottom, ln_bot)

        last_slice_bottom = max(float(l.get("y", 0.0)) + float(l.get("h", 0.018)) for l in slice_lines)
        slice_blob = " ".join(str(l.get("text") or "") for l in slice_lines)
        has_dedicated_slot = bool(
            _DOTTED_OR_RULED_SLOT_RE.search(slice_blob)
            or answer_line_ln is not None
            or re.search(r"(?i)\bcomplete\s+(?:the\s+)?(?:[\w\-]+\s+){0,3}(?:table|fig|diagram|chart|flowchart)", slice_blob)
            or (has_standalone_bottom_box_bracket and mark_bracket_bottom is not None and (mark_bracket_bottom - s_y) >= 0.06)
        )
        cur_hit_main = split_question_hierarchy(norm_to_canonical.get(norm_k, norm_k))[0]
        next_hit_main = (
            split_question_hierarchy(norm_to_canonical.get(stem_hits[h_i + 1][1], stem_hits[h_i + 1][1]))[0]
            if h_i + 1 < len(stem_hits)
            else ""
        )
        same_main_as_next = bool(cur_hit_main and cur_hit_main == next_hit_main)
        is_shared_top_grouped = False
        if next_page == s_page and next_stem_y is not None:
            # Top-grouped stem (e.g. Edexcel WFM02 '(a) ... (4)' followed by '(b) ... (6)' of the SAME main question with zero answer slot between them):
            # share the page's lower working area instead of clamping (a) to the printed prompt strip!
            if same_main_as_next and not has_dedicated_slot and (next_stem_y - s_y) <= 0.34 and s_y <= 0.84:
                is_shared_top_grouped = True
                y_end = 0.992
            else:
                anchor_bottom = mark_bracket_bottom if mark_bracket_bottom is not None else last_slice_bottom
                padded_bottom = min(0.965, anchor_bottom + max(0.0, float(descender_buffer)))
                y_end = max(s_y + 0.025, min(padded_bottom, next_stem_y - 0.004))
        else:
            # Last stem on the page: if no dedicated '[marks]' dotted/boxed slot bottom (e.g. open math workspace), extend to bottom of writing area!
            prev_same_main_shared = bool(
                h_i > 0
                and stem_hits[h_i - 1][2] == s_page
                and cur_hit_main
                and cur_hit_main == split_question_hierarchy(norm_to_canonical.get(stem_hits[h_i - 1][1], stem_hits[h_i - 1][1]))[0]
                and (zones.get(stem_hits[h_i - 1][1]) or {}).get("isSharedTopGroupedWorkspace")
            )
            if not has_dedicated_slot:
                is_shared_top_grouped = bool(mark_bracket_bottom is not None or prev_same_main_shared)
                y_end = 0.992
            else:
                anchor_bottom = mark_bracket_bottom if mark_bracket_bottom is not None else last_slice_bottom
                padded_bottom = min(0.965, anchor_bottom + max(0.0, float(descender_buffer)))
                y_end = max(s_y + 0.030, padded_bottom)

        y_start = max(0.02, s_y - 0.006)
        # Include preamble Table/Figure placed directly ABOVE '(a)(i) Complete / Sketch on / Annotate Table X.Y / Fig. X.Y'
        m_comp_ref = re.search(
            r"(?i)\b(?:complete|sketch\s+on|annotate|draw\s+(?:on|in)|label|shade|mark\s+on|add\s+to)\s+((?:table|fig\.?|figure)\s*\d+(?:\.\d+)?)",
            slice_blob,
        )
        if m_comp_ref:
            ref_tok = r"\s*".join(re.escape(part) for part in m_comp_ref.group(1).strip().split())
            ref_pat = re.compile(rf"(?i)\b{ref_tok}\b")
            above_matches = [
                float(prev_ln.get("y", s_y))
                for prev_ln in all_lines[:s_idx]
                if int(prev_ln["page"]) == s_page
                and prev_same_page_bottom <= float(prev_ln.get("y", s_y)) < s_y
                and ref_pat.search(str(prev_ln.get("text") or ""))
            ]
            if above_matches:
                y_start = max(0.04, min(y_start, min(above_matches) - 0.012))

        def _is_verified_printed_stem_ln(ln_cand: dict[str, Any]) -> bool:
            txt_c = str(ln_cand.get("text") or "").strip()
            if not txt_c or is_noisy_ocr_on_drawn_structure(txt_c) or ln_cand.get("_overlapsStudentVectorInk"):
                return False
            if ln_cand.get("_fromStudentInkPlane") or str(ln_cand.get("ocrLayer") or "") in {"student_answer", "crossed_out", "margin_boilerplate"}:
                return False
            return bool(
                ln_cand.get("_isNativePdfText")
                or ln_cand.get("isPrintedQuestion")
                or str(ln_cand.get("ocrLayer") or "") == "printed_question"
            )

        # Capture unclaimed main-question preamble / reaction scheme (e.g. '5 Compound A ... Fig. 5.1') directly above this sub-question
        prev_hit_idx = stem_hits[h_i - 1][0] if (h_i > 0 and stem_hits[h_i - 1][2] == s_page) else 0
        preamble_lines = [
            prev_ln
            for prev_ln in all_lines[prev_hit_idx:s_idx]
            if int(prev_ln["page"]) == s_page
            and _is_verified_printed_stem_ln(prev_ln)
            and max(0.06, prev_same_page_bottom - 0.004) <= float(prev_ln.get("y", s_y)) < (s_y - 0.004)
            and not _is_slice_boilerplate_line(str(prev_ln.get("text") or ""))
            and not bool(_DOTTED_OR_RULED_SLOT_RE.fullmatch(re.sub(r"\s+", "", str(prev_ln.get("text") or ""))))
        ]
        context_y_start = y_start
        if preamble_lines:
            first_pre_y = min(float(pl.get("y", y_start)) for pl in preamble_lines)
            context_y_start = max(0.04, min(y_start, first_pre_y - 0.010))

        clean_preamble_txt = "\n".join(
            re.sub(r"\.{4,}|_{4,}", " ", str(pl.get("text") or "")).strip()
            for pl in preamble_lines
            if re.sub(r"\.{4,}|_{4,}", " ", str(pl.get("text") or "")).strip()
        ).strip()
        clean_slice_stem_txt = "\n".join(
            re.sub(r"\.{4,}|_{4,}", " ", str(sl.get("text") or "")).strip()
            for sl in slice_lines
            if _is_verified_printed_stem_ln(sl)
            and re.sub(r"\.{4,}|_{4,}", " ", str(sl.get("text") or "")).strip()
            and not re.fullmatch(r"\[\s*\d+(?:\.\d+)?\s*\]", re.sub(r"\.{4,}|_{4,}", " ", str(sl.get("text") or "")).strip())
        ).strip()

        q_canon = norm_to_canonical.get(norm_k, norm_k.upper())
        clean_slice_stem_txt = sanitize_question_stem_for_item(clean_slice_stem_txt, q_canon)
        clean_preamble_txt = sanitize_question_stem_for_item(
            clean_preamble_txt,
            split_question_hierarchy(q_canon)[0] or q_canon,
        )
        has_continuation = any(
            bool(_CONTINUATION_ARROW_OR_TEXT_RE.search(str(ln.get("text") or "")))
            for ln in slice_lines
        )

        zone_info: dict[str, Any] = {
            "questionNumber": q_canon,
            "page": s_page,
            "x_start": 0.015,
            "y_start": round(y_start, 5),
            "context_y_start": round(context_y_start, 5),
            "x_end": 0.992,
            "y_end": round(min(0.995, y_end), 5),
            "anchoredByMarkBracket": mark_bracket_bottom is not None,
            "isSharedTopGroupedWorkspace": is_shared_top_grouped,
            "hasDedicatedSlot": has_dedicated_slot,
            "descenderBuffer": round(float(descender_buffer), 4),
            "hasContinuationMarker": has_continuation,
            "printedStemText": clean_slice_stem_txt[:600],
            "preambleText": clean_preamble_txt[:600],
        }
        if answer_line_ln is not None:
            ans_y0 = max(y_start, float(answer_line_ln.get("y", y_start)) - 0.012)
            ans_y1 = min(zone_info["y_end"], float(answer_line_ln.get("y", y_start)) + float(answer_line_ln.get("h", 0.024)) + 0.022)
            if ans_y0 > y_start + 0.025:
                zone_info["workingBox"] = {
                    "page": s_page,
                    "x_start": 0.015,
                    "y_start": round(y_start, 5),
                    "x_end": 0.992,
                    "y_end": round(ans_y0, 5),
                }
            zone_info["answerLineBox"] = {
                "page": s_page,
                "x_start": 0.015,
                "y_start": round(ans_y0, 5),
                "x_end": 0.992,
                "y_end": round(ans_y1, 5),
            }
        zones[norm_k] = zone_info

    # Backfill missing rubric sub-parts when OCR missed a smudged sub-header on a known main-question page
    # (e.g. single-part Q1 on WFM01, camera-smudged Q9(a)-(d) on Ancy_2024, or merged Roman sibling 1(b)(ii))
    for r in rubric:
        nk_r = normalize_question_key(r.questionNumber)
        if nk_r in zones:
            continue
        mq_r, alpha_r, _roman_r = split_question_hierarchy(r.questionNumber)
        if not mq_r:
            continue
        sib_zones = [
            z_it for z_it in zones.values()
            if split_question_hierarchy(str(z_it.get("questionNumber") or ""))[0] == mq_r
        ]
        shared_sib = next((z_it for z_it in sib_zones if z_it.get("isSharedTopGroupedWorkspace")), None)
        if shared_sib is not None:
            zones[nk_r] = {
                **shared_sib,
                "questionNumber": r.questionNumber,
            }
            continue
        same_alpha_sib = next(
            (
                z_it for z_it in sib_zones
                if alpha_r and split_question_hierarchy(str(z_it.get("questionNumber") or ""))[1] == alpha_r
            ),
            None,
        )
        if same_alpha_sib is not None:
            zones[nk_r] = {
                **same_alpha_sib,
                "questionNumber": r.questionNumber,
                "y_end": round(max(float(same_alpha_sib.get("y_end", 0.5)), min(0.992, float(same_alpha_sib.get("y_end", 0.5)) + 0.18)), 5),
                "hasDedicatedSlot": False,
            }
            continue
        if not sib_zones and mq_r in primary_locked_page_by_main:
            p_locked = primary_locked_page_by_main[mq_r]
            zones[nk_r] = {
                "questionNumber": r.questionNumber,
                "page": p_locked,
                "x_start": 0.015,
                "y_start": 0.055,
                "context_y_start": 0.04,
                "x_end": 0.992,
                "y_end": 0.992,
                "hasDedicatedSlot": False,
                "isSharedTopGroupedWorkspace": True,
                "hasContinuationMarker": False,
                "printedStemText": "",
                "preambleText": "",
            }

    # Propagate main-question preamble (e.g. '5 Compound A ... Fig. 5.1') and local sub-section preambles (e.g. 'Fig. 5.2') to sibling sub-parts
    main_preamble_by_grp: dict[str, str] = {}
    for _nk, z_item in zones.items():
        mq_grp = split_question_hierarchy(z_item["questionNumber"])[0]
        pre_t = str(z_item.get("preambleText") or "").strip()
        if mq_grp and pre_t and mq_grp not in main_preamble_by_grp:
            main_preamble_by_grp[mq_grp] = pre_t
    for _nk, z_item in zones.items():
        q_num_z = str(z_item["questionNumber"])
        mq_grp = split_question_hierarchy(q_num_z)[0]
        own_pre = str(z_item.get("preambleText") or "").strip()
        grp_pre = main_preamble_by_grp.get(mq_grp, "") if mq_grp else ""
        stem_parts: list[str] = []
        if grp_pre and grp_pre != own_pre:
            stem_parts.append(f"[Question {mq_grp} Context]: {grp_pre}")
        if own_pre:
            stem_parts.append(own_pre)
        if z_item.get("printedStemText"):
            stem_parts.append(str(z_item["printedStemText"]))
        raw_full_stem = "\n".join(stem_parts).strip()
        z_item["fullBookletStem"] = sanitize_question_stem_for_item(raw_full_stem, q_num_z)[:900]
    return zones


def extract_booklet_question_stems(
    spatial_pages: list[dict[str, Any]],
    rubric: list[Any],
) -> dict[str, str]:
    """Extract printed sub-question stems with inherited main-question reaction schemes/figures from write-on booklets."""
    zones = extract_template_question_zones(spatial_pages, rubric)
    out: dict[str, str] = {}
    for nk, z in zones.items():
        full_st = str(z.get("fullBookletStem") or z.get("printedStemText") or "").strip()
        if full_st:
            out[nk] = full_st
    return out


def _crop_png_region(png_bytes: bytes, x0: float, y0: float, x1: float, y1: float) -> bytes:
    try:
        with Image.open(io.BytesIO(png_bytes)) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            px0 = max(0, min(w - 1, int(round(w * x0))))
            py0 = max(0, min(h - 1, int(round(h * y0))))
            px1 = max(px0 + 1, min(w, int(round(w * x1))))
            py1 = max(py0 + 1, min(h, int(round(h * y1))))
            crop = rgb.crop((px0, py0, px1, py1))
            buf = io.BytesIO()
            crop.save(buf, format="PNG", compress_level=1)
            return buf.getvalue()
    except Exception:
        return b"" 


def crop_question_zone_images(
    spatial_pages: list[dict[str, Any]],
    rubric: list[Any],
    *,
    template_pages: Optional[list[dict[str, Any]]] = None,
    descender_buffer: float = 0.06,
) -> dict[str, dict[str, Any]]:
    """
    Produce strictly isolated per-sub-question image crops (`cropPngBytes`, plus optional
    `graphicZoomPngBytes`, `inkOnlyCropPngBytes`, `workingPngBytes`, `answerLinePngBytes`, and
    `continuationCropPngBytes` ONLY when an explicit continuation arrow/marker is detected).
    """
    if not spatial_pages or not rubric:
        return {}

    from .chem_graphics import (
        analyze_vector_chemical_structure_topology,
        compute_boxes_union,
        is_chemistry_or_diagram_graphic_question,
    )

    anchor_source = template_pages if template_pages else spatial_pages
    zones = extract_template_question_zones(anchor_source, rubric, descender_buffer=descender_buffer)
    if not zones and template_pages:
        zones = extract_template_question_zones(spatial_pages, rubric, descender_buffer=descender_buffer)
    if not zones:
        return {}

    rubric_by_nk = {normalize_question_key(r.questionNumber): r for r in rubric}
    pages_by_num = {int(p.get("pageNumber") or (i + 1)): p for i, p in enumerate(spatial_pages)}
    ordered_keys = list(zones.keys())
    dedicated_zone_pages = {
        int(z_v["page"])
        for z_v in zones.values()
        if z_v.get("hasDedicatedSlot") and not z_v.get("isSharedTopGroupedWorkspace")
    }
    crops_out: dict[str, dict[str, Any]] = {}

    for idx, norm_k in enumerate(ordered_keys):
        z = zones[norm_k]
        p_num = int(z["page"])
        pg = pages_by_num.get(p_num)
        if pg is None and template_pages:
            pg = next(
                (sp for sp in spatial_pages if int(sp.get("matchedTemplatePage") or -1) == p_num),
                None,
            )
        if pg is None or not pg.get("pngBytes"):
            continue

        prev_same_pg_y1 = 0.055
        if z.get("isSharedTopGroupedWorkspace"):
            same_pg_shared_y0s = [
                float(zones[ok]["y_start"])
                for ok in ordered_keys
                if int(zones[ok]["page"]) == p_num and zones[ok].get("isSharedTopGroupedWorkspace")
            ]
            if same_pg_shared_y0s:
                z = {**z, "y_start": min(same_pg_shared_y0s)}
        elif idx > 0 and int(zones[ordered_keys[idx - 1]]["page"]) == p_num:
            prev_z_obj = zones[ordered_keys[idx - 1]]
            prev_same_pg_y1 = float(prev_z_obj["y_start"] if prev_z_obj.get("isSharedTopGroupedWorkspace") else prev_z_obj["y_end"])

        # Also inspect student OCR lines inside this zone for handwritten continuation markers ('see below', '->')
        pg_top_cut = float(pg.get("topPrintedCutoffY") or 0.0)
        student_zone_lines = [
            str(ln.get("text") or "")
            for ln in (pg.get("lines") or [])
            if (z["y_start"] - 0.02) <= float(ln.get("y", 0.0)) <= (z["y_end"] + 0.01)
            and (pg_top_cut <= 0.05 or float(ln.get("y", 0.0)) > pg_top_cut + 0.004)
            and not ln.get("isPrintedQuestion")
            and str(ln.get("ocrLayer") or "") not in {"printed_question", "margin_boilerplate", "crossed_out"}
            and not _is_likely_printed_question_line(str(ln.get("text") or ""))
        ]
        has_cont = bool(z.get("hasContinuationMarker")) or any(
            bool(_CONTINUATION_ARROW_OR_TEXT_RE.search(txt)) for txt in student_zone_lines
        )

        eff_y0 = float(z["y_start"])
        eff_y1 = float(z["y_end"])
        next_same_pg_y0 = (
            float(zones[ordered_keys[idx + 1]]["y_start"]) - 0.004
            if (
                idx + 1 < len(ordered_keys)
                and int(zones[ordered_keys[idx + 1]]["page"]) == p_num
                and not z.get("isSharedTopGroupedWorkspace")
                and not zones[ordered_keys[idx + 1]].get("isSharedTopGroupedWorkspace")
            )
            else 0.995
        )
        protrude_floor = max(prev_same_pg_y1 + 0.004, eff_y0 - 0.040)
        vec_auth = bool(pg.get("vectorInkAuthoritative"))
        fh_boxes = list(pg.get("freehandInkBoxes") or [])
        zone_strokes = [
            b for b in fh_boxes
            if not (b[1] < 0.13 and b[2] < 0.32)
            and protrude_floor <= (0.5 * (b[1] + b[3])) <= (eff_y1 + 0.015)
        ]
        fh_union = compute_boxes_union(zone_strokes)
        if fh_union is not None:
            eff_y0 = max(0.02, min(eff_y0, fh_union[1] - 0.010))
            eff_y1 = max(eff_y1, min(min(0.995, next_same_pg_y0 + 0.024), fh_union[3] + 0.010))
            student_zone_lines = [
                str(ln.get("text") or "")
                for ln in (pg.get("lines") or [])
                if (min(float(z["y_start"]), eff_y0) - 0.02) <= float(ln.get("y", 0.0)) <= (max(float(z["y_end"]), eff_y1) + 0.01)
                and (pg_top_cut <= 0.05 or float(ln.get("y", 0.0)) > pg_top_cut + 0.004)
                and not ln.get("isPrintedQuestion")
                and str(ln.get("ocrLayer") or "") not in {"printed_question", "margin_boilerplate", "crossed_out"}
                and not _is_likely_printed_question_line(str(ln.get("text") or ""))
            ]

        # Tighten empty trailing whitespace on tall single-page vector-ink math questions so exponents stay high-res
        if vec_auth and zone_strokes and (eff_y1 - eff_y0) >= 0.42:
            max_stroke_y1 = max(b[3] for b in zone_strokes)
            eff_y1 = max(eff_y0 + 0.16, min(eff_y1, max_stroke_y1 + 0.04))

        # Include main-question reaction scheme / figure preamble directly above first sub-part on page in VLM crop
        ctx_y0 = min(eff_y0, float(z.get("context_y_start", eff_y0)))

        is_tall_split = False
        tall_lower_png: Optional[bytes] = None
        if (eff_y1 - ctx_y0) >= 0.50 and (not vec_auth or len(zone_strokes) >= 12):
            mid_y = 0.5 * (ctx_y0 + eff_y1)
            crop_png = _crop_png_region(pg["pngBytes"], z["x_start"], ctx_y0, z["x_end"], min(eff_y1, mid_y + 0.045))
            tall_lower_png = _crop_png_region(pg["pngBytes"], z["x_start"], max(ctx_y0, mid_y - 0.045), z["x_end"], eff_y1)
            is_tall_split = True
        else:
            crop_png = _crop_png_region(pg["pngBytes"], z["x_start"], ctx_y0, z["x_end"], eff_y1)

        r_obj = rubric_by_nk.get(norm_k)
        ocr_alnum_cnt = len(re.findall(r"[A-Za-z0-9]", " ".join(student_zone_lines)))
        probe_z_meta = {
            "freehandUnionBox": fh_union,
            "inkStrokeCount": len(zone_strokes),
            "studentOcrAlnumCount": ocr_alnum_cnt,
        }
        is_chem_graphic = is_chemistry_or_diagram_graphic_question(
            question_stem=f"{getattr(r_obj, 'questionStem', '') if r_obj else ''} {z.get('fullBookletStem', '')}",
            criteria=getattr(r_obj, "criteria", "") if r_obj else "",
            command_word=getattr(r_obj, "commandWord", "") if r_obj else "",
            zone_info=probe_z_meta,
            has_reference_graphic=bool(getattr(r_obj, "referenceImageBase64", "") if r_obj else ""),
        )
        topo_info = analyze_vector_chemical_structure_topology(zone_strokes) if (is_chem_graphic and zone_strokes) else {}
        on_device_scan: dict[str, Any] = {}
        if is_chem_graphic:
            try:
                on_device_scan = scan_scientific_graphic_zone_on_device(
                    question_number=str(z["questionNumber"]),
                    question_stem=f"{getattr(r_obj, 'questionStem', '') if r_obj else ''} {z.get('fullBookletStem', '')}",
                    criteria=getattr(r_obj, "criteria", "") if r_obj else "",
                    spatial_page=pg,
                    y_band=(float(eff_y0), float(eff_y1)),
                )
                if fh_union is None and on_device_scan.get("unionBox"):
                    ub = on_device_scan["unionBox"]
                    if isinstance(ub, (list, tuple)) and len(ub) == 4:
                        fh_union = (float(ub[0]), float(ub[1]), float(ub[2]), float(ub[3]))
            except Exception:
                on_device_scan = {}

        entry: dict[str, Any] = {
            **z,
            "y_start": round(eff_y0, 5),
            "crop_y_start": round(ctx_y0, 5),
            "y_end": round(eff_y1, 5),
            "page": int(pg.get("pageNumber") or p_num),
            "hasContinuationMarker": has_cont,
            "vectorInkAuthoritative": vec_auth,
            "inkStrokeCount": len(zone_strokes),
            "hasStudentInk": (len(zone_strokes) > 0) if vec_auth else True,
            "vectorZeroStudentInk": bool(vec_auth and len(zone_strokes) == 0),
            "freehandUnionBox": fh_union,
            "isGraphicStructureQuestion": is_chem_graphic,
            "vectorStructureTopology": topo_info,
            "onDeviceVisualScan": on_device_scan,
            "studentZoneText": "\n".join(s.strip() for s in student_zone_lines if s.strip()),
            "studentOcrAlnumCount": ocr_alnum_cnt,
            "isTallSplitCrop": is_tall_split,
            "cropPngBytes": crop_png,
        }
        if is_chem_graphic and ((len(zone_strokes) > 0) if vec_auth else True):
            zoom_y0 = max(0.02, (fh_union[1] - 0.018) if fh_union else eff_y0)
            zoom_y1 = min(0.995, (fh_union[3] + 0.018) if fh_union else eff_y1)
            zoom_png = _crop_png_region(pg["pngBytes"], z["x_start"], min(eff_y0, zoom_y0), z["x_end"], max(eff_y1, zoom_y1))
            entry["graphicZoomPngBytes"] = zoom_png
            pg.setdefault("graphicZoneZooms", []).append(
                {
                    "questionNumber": z["questionNumber"],
                    "y_mid": round(0.5 * (zoom_y0 + zoom_y1), 4),
                    "pngBytes": zoom_png,
                    "topologySummary": topo_info.get("summary", ""),
                }
            )
        if tall_lower_png is not None:
            entry["continuationCropPngBytes"] = tall_lower_png
        if pg.get("inkOnlyPngBytes"):
            entry["inkOnlyCropPngBytes"] = _crop_png_region(
                pg["inkOnlyPngBytes"], z["x_start"], eff_y0, z["x_end"], eff_y1
            )
        if z.get("workingBox"):
            wb = z["workingBox"]
            entry["workingPngBytes"] = _crop_png_region(
                pg["pngBytes"], wb["x_start"], wb["y_start"], wb["x_end"], wb["y_end"]
            )
        if z.get("answerLineBox"):
            ab = z["answerLineBox"]
            entry["answerLinePngBytes"] = _crop_png_region(
                pg["pngBytes"], ab["x_start"], ab["y_start"], ab["x_end"], ab["y_end"]
            )
        # Expand to adjacent zone if an explicit continuation arrow or 'see below' marker was detected
        if has_cont and (idx + 1) < len(ordered_keys):
            nxt_z = zones[ordered_keys[idx + 1]]
            nxt_pg = pages_by_num.get(int(nxt_z["page"]))
            if nxt_pg is not None and nxt_pg.get("pngBytes"):
                entry["continuationCropPngBytes"] = _crop_png_region(
                    nxt_pg["pngBytes"],
                    nxt_z["x_start"],
                    nxt_z["y_start"],
                    nxt_z["x_end"],
                    nxt_z["y_end"],
                )
        # Attach active non-blank multi-page continuation sheet(s) belonging to the same main question
        # (e.g. Page 9 continuing Question 6's b), c), d) where Page 8 only had printed stems + a))
        main_q_grp = split_question_hierarchy(str(z.get("questionNumber") or ""))[0]
        if main_q_grp:
            cont_page_nums: list[int] = []
            cont_page_pngs: list[bytes] = []
            for sp in spatial_pages:
                if sp.get("isCoverPage") or sp.get("isBlankContinuation") or not sp.get("pngBytes"):
                    continue
                sp_no = int(sp.get("pageNumber") or 0)
                sp_owner = str(
                    sp.get("explicitMainQuestion")
                    or sp.get("continuedQuestion")
                    or sp.get("inferredContinuationQuestion")
                    or sp.get("inferredMainQuestion")
                    or ""
                )
                is_overflow_cont_pg = bool(
                    sp.get("continuedQuestion") is not None
                    or sp.get("inferredContinuationQuestion") is not None
                    or sp_no not in dedicated_zone_pages
                )
                if sp_no > 0 and sp_no != int(entry["page"]) and sp_owner == main_q_grp and is_overflow_cont_pg:
                    cont_page_nums.append(sp_no)
                    cont_page_pngs.append(sp["pngBytes"])
            if cont_page_pngs:
                entry["continuationPageNumbers"] = cont_page_nums
                entry["continuationPagesPngBytes"] = cont_page_pngs
                if not entry.get("continuationCropPngBytes"):
                    entry["continuationCropPngBytes"] = cont_page_pngs[0]
        crops_out[norm_k] = entry
    return crops_out
