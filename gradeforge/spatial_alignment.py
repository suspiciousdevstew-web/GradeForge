# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Literal, Optional
from .handwriting_ocr import synthesize_spatial_lines_from_segments
from .precision import normalize_question_key
from .rubric import (
    _BARE_QUESTION_LABEL_ONLY_RE,
    _STANDALONE_PAREN_MARK_RE,
    _is_likely_printed_question_line,
    _is_slice_boilerplate_line,
    find_printed_question_header_cutoff,
    match_contextual_question_heading,
    question_heading_regex,
    split_question_hierarchy,
    strip_trailing_mark_bracket,
    tokenize,
)
from .schemas import (
    AnswerSegment,
    BreakdownItem,
    CreditHighlight,
    MarkingResult,
    ScriptPageView,
    SpatialBox,
)
from .spatial_ocr_lines import (
    _ACCURACY_CUE_RE,
    _IGCSE_ALEVEL_SIGNAL_RE,
    _METHOD_CUE_RE,
    _NORM_TRANS,
    score_to_status_color,
)
from .spatial_page_signals import (
    _MARK_BRACKET_END_RE,
    infer_unnumbered_page_main_questions,
)
from .spatial_zones import (
    extract_template_question_zones,
)
from .spatial_uncertainty import (
    detect_uncertain_student_spans,
    find_fuzzy_quote_boxes_in_student_lines,
    partition_unclaimed_main_question_lines,
)


def _norm_token(tok: str) -> str:
    cleaned = tok.translate(_NORM_TRANS).lower()
    return re.sub(r"^[^a-z0-9\u4e00-\u9fff]+|[^a-z0-9\u4e00-\u9fff]+$", "", cleaned)


def find_quote_boxes_in_lines(
    quote: str,
    candidate_lines: list[dict[str, Any]],
    fallback_lines: Optional[list[dict[str, Any]]] = None,
) -> list[SpatialBox]:
    """Locate a verbatim or slightly OCR-noisy quote down to exact word/phrase bounding boxes."""
    raw_q = (quote or "").strip().strip("\"'“”‘’")
    if not raw_q:
        return []

    pools = [candidate_lines]
    if fallback_lines and fallback_lines is not candidate_lines:
        pools.append(fallback_lines)

    for lines in pools:
        if not lines:
            continue
        boxes = _match_quote_in_line_pool(raw_q, lines)
        if boxes:
            return boxes
    return []


def _match_quote_in_line_pool(raw_q: str, lines: list[dict[str, Any]]) -> list[SpatialBox]:
    # 1. Word-stream sliding window alignment (handles single-word, phrase, or multi-line sentences!)
    q_tokens = [_norm_token(t) for t in raw_q.split()]
    q_tokens = [t for t in q_tokens if t]

    word_stream: list[tuple[str, int, int, dict[str, Any]]] = []
    for ln_idx, ln in enumerate(lines):
        page_num = int(ln["page"])
        for wd in ln.get("words") or []:
            nt = _norm_token(str(wd.get("text") or ""))
            if nt:
                word_stream.append((nt, page_num, ln_idx, wd))

    if q_tokens and word_stream and not any(re.search(r"[\u4e00-\u9fff]", t) and len(t) > 3 for t in q_tokens):
        m_len = len(q_tokens)
        q_joined = " ".join(q_tokens)
        best_score = 0.0
        best_slice: Optional[tuple[int, int]] = None

        min_win = max(1, m_len - 1)
        max_win = min(len(word_stream), m_len + 2)
        for start in range(len(word_stream)):
            # Quick anchor filter when stream is large
            first_w = word_stream[start][0]
            if len(word_stream) > 120 and m_len >= 2:
                if first_w[:2] != q_tokens[0][:2] and (len(q_tokens) < 2 or first_w[:2] != q_tokens[1][:2]):
                    continue
            for win in range(min_win, max_win + 1):
                end = start + win
                if end > len(word_stream):
                    break
                cand_tokens = [word_stream[k][0] for k in range(start, end)]
                if cand_tokens == q_tokens:
                    best_score = 1.0
                    best_slice = (start, end)
                    break
                cand_joined = " ".join(cand_tokens)
                ratio = SequenceMatcher(None, q_joined, cand_joined).ratio()
                if ratio > best_score:
                    best_score = ratio
                    best_slice = (start, end)
            if best_score >= 0.995:
                break

        threshold = 0.82 if m_len == 1 else 0.72
        if best_slice is not None and best_score >= threshold:
            return _merge_word_slice_by_line(word_stream[best_slice[0] : best_slice[1]])
        # Retry stripping conjunctive filler ('both 1 and 2' / '1 and 2') so stacked multi-line answers ('1' then '2') highlight both lines!
        q_no_conj = [t for t in q_tokens if t not in {"both", "and"}]
        if 2 <= len(q_no_conj) < len(q_tokens):
            nc_len = len(q_no_conj)
            for start in range(len(word_stream) - nc_len + 1):
                if [word_stream[k][0] for k in range(start, start + nc_len)] == q_no_conj:
                    return _merge_word_slice_by_line(word_stream[start : start + nc_len])

    # 2. Character-level / CJK / compact formula substring search within individual lines
    norm_q = re.sub(r"\s+", " ", raw_q.translate(_NORM_TRANS)).strip().lower()
    if len(norm_q) < 2:
        return []

    best_ln: Optional[dict[str, Any]] = None
    best_span: Optional[tuple[int, int]] = None
    best_ln_score = 0.0

    for ln in lines:
        ln_txt = re.sub(r"\s+", " ", str(ln.get("text") or "").translate(_NORM_TRANS)).strip()
        ln_low = ln_txt.lower()
        if not ln_low:
            continue
        pos = ln_low.find(norm_q)
        if pos >= 0:
            best_ln = ln
            best_span = (pos, pos + len(norm_q))
            best_ln_score = 1.0
            break
        if len(norm_q) <= len(ln_low) + 8:
            matcher = SequenceMatcher(None, norm_q, ln_low)
            match = matcher.find_longest_match(0, len(norm_q), 0, len(ln_low))
            cov = match.size / max(1, len(norm_q))
            if cov > best_ln_score and cov >= 0.65:
                best_ln = ln
                best_span = (match.b, min(len(ln_low), match.b + len(norm_q)))
                best_ln_score = cov

    if best_ln is not None and best_span is not None:
        raw_ln_len = max(1, len(str(best_ln.get("text") or "")))
        f0 = max(0.0, min(0.95, best_span[0] / raw_ln_len))
        f1 = max(f0 + 0.04, min(1.0, best_span[1] / raw_ln_len))
        bx = best_ln["x"] + f0 * best_ln["w"]
        bw = (f1 - f0) * best_ln["w"]
        return [
            SpatialBox(
                page=int(best_ln["page"]),
                x=round(max(0.0, min(1.0, bx)), 5),
                y=round(float(best_ln["y"]), 5),
                w=round(max(0.012, min(1.0 - bx, bw)), 5),
                h=round(float(best_ln["h"]), 5),
            )
        ]
    return []


def _merge_word_slice_by_line(
    matched_words: list[tuple[str, int, int, dict[str, Any]]]
) -> list[SpatialBox]:
    by_line: dict[tuple[int, int], list[dict[str, Any]]] = {}
    order: list[tuple[int, int]] = []
    for _nt, page_num, ln_idx, wd in matched_words:
        key = (page_num, ln_idx)
        if key not in by_line:
            by_line[key] = []
            order.append(key)
        by_line[key].append(wd)

    boxes: list[SpatialBox] = []
    for page_num, ln_idx in order:
        wds = by_line[(page_num, ln_idx)]
        x0 = min(float(w["x"]) for w in wds)
        y0 = min(float(w["y"]) for w in wds)
        x1 = max(float(w["x"]) + float(w["w"]) for w in wds)
        y1 = max(float(w["y"]) + float(w["h"]) for w in wds)
        boxes.append(
            SpatialBox(
                page=page_num,
                x=round(max(0.0, x0 - 0.003), 5),
                y=round(max(0.0, y0 - 0.001), 5),
                w=round(min(1.0 - max(0.0, x0 - 0.003), (x1 - x0) + 0.006), 5),
                h=round(min(1.0 - max(0.0, y0 - 0.001), (y1 - y0) + 0.003), 5),
            )
        )
    return boxes


def enrich_igcse_alevel_mark_codes(
    result: MarkingResult,
    *,
    exam_board: str = "auto",
    subject: str = "",
) -> bool:
    """Ensure M1/A1/B1/ECF mark codes are populated ONLY on IGCSE/A-Level papers or rubrics that already carry mark codes."""
    from .rubric import detect_work_format_profile, is_holistic_criterion_rubric

    board_norm = (exam_board or "auto").strip().lower()
    has_existing_codes = any(
        bool(pt.markCode)
        for r in result.rubric
        for pt in r.atomicPoints
    ) or any(
        bool(pt.markCode)
        for row in result.breakdown
        for pt in row.pointLedger
    )
    if board_norm in {"general_coursework", "university_stem", "ap_college_board", "gaokao"} and not has_existing_codes:
        return False
    if is_holistic_criterion_rubric(result.rubric) and not has_existing_codes:
        return False

    ms_blob = "\n".join(r.criteria for r in result.rubric)
    doc_blob = "\n".join(
        [
            *(doc.text[:1500] for doc in result.extractedDocuments),
            ms_blob,
            subject or "",
        ]
    )
    if board_norm == "auto" and not has_existing_codes:
        fmt_prof = detect_work_format_profile(ms_blob, doc_blob, exam_board="auto")
        if fmt_prof.get("detectedFormat") not in {"cambridge_cie", "edexcel_aqa"}:
            return False
    is_board_match = board_norm in {"cambridge_cie", "edexcel_aqa"} or (
        board_norm == "auto" and bool(_IGCSE_ALEVEL_SIGNAL_RE.search(doc_blob))
    )
    if not (has_existing_codes or is_board_match):
        return False

    rubric_by_q = {normalize_question_key(r.questionNumber): r for r in result.rubric}

    for r_item in result.rubric:
        _assign_codes_to_points(r_item.atomicPoints, is_rubric=True)

    for row in result.breakdown:
        r_item = rubric_by_q.get(normalize_question_key(row.questionNumber))
        r_codes = {pt.pointId: pt.markCode for pt in (r_item.atomicPoints if r_item else []) if pt.markCode}
        m_idx = 0
        a_idx = 0
        b_idx = 0
        saw_method = False
        total_pts = len(row.pointLedger)
        for idx, pt in enumerate(row.pointLedger):
            if pt.markCode:
                if pt.markCode.upper().startswith("M"):
                    saw_method = True
                continue
            if pt.status == "ecf_awarded":
                pt.markCode = "ECF"
                continue
            if pt.pointId in r_codes:
                pt.markCode = r_codes[pt.pointId]
                if pt.markCode.upper().startswith("M"):
                    saw_method = True
                continue
            req = pt.requirement or ""
            if _METHOD_CUE_RE.search(req) and idx < total_pts - 1:
                m_idx += 1
                saw_method = True
                pt.markCode = f"M{m_idx}"
            elif (saw_method and idx == total_pts - 1) or _ACCURACY_CUE_RE.search(req):
                a_idx += 1
                pt.markCode = f"A{a_idx}"
            else:
                b_idx += 1
                pt.markCode = f"B{b_idx}"
    return True


def _assign_codes_to_points(atomic_points: list[Any], *, is_rubric: bool = True) -> None:
    m_idx = 0
    a_idx = 0
    b_idx = 0
    saw_method = False
    total = len(atomic_points)
    for idx, pt in enumerate(atomic_points):
        if pt.markCode:
            if pt.markCode.upper().startswith("M"):
                saw_method = True
            continue
        req = str(getattr(pt, "requirement", "") or "")
        if _METHOD_CUE_RE.search(req) and idx < total - 1:
            m_idx += 1
            saw_method = True
            pt.markCode = f"M{m_idx}"
        elif (saw_method and idx == total - 1) or _ACCURACY_CUE_RE.search(req):
            a_idx += 1
            pt.markCode = f"A{a_idx}"
        else:
            b_idx += 1
            pt.markCode = f"B{b_idx}"


def align_breakdown_to_spatial_pages(
    result: MarkingResult,
    spatial_pages: list[dict[str, Any]],
    *,
    exam_board: str = "auto",
    subject: str = "",
) -> None:
    """Attach page views, question answer start coordinates, Green/Yellow/Red regions, and phrase underlines."""
    enrich_igcse_alevel_mark_codes(result, exam_board=exam_board, subject=subject)

    if not spatial_pages:
        for row in result.breakdown:
            row.statusColor = score_to_status_color(row.marks, row.maxQuestionMarks)
        return

    if result.rubric:
        infer_unnumbered_page_main_questions(spatial_pages, result.rubric)

    result.scriptPages = [
        ScriptPageView(
            pageNumber=int(p["pageNumber"]),
            sourcePage=int(p.get("sourcePage", p["pageNumber"])),
            fileName=str(p.get("fileName") or ""),
            width=int(p.get("width") or 960),
            height=int(p.get("height") or 1356),
            imageUrl=str(p.get("imageUrl") or ""),
            isCoverPage=bool(p.get("isCoverPage")),
            isBlankContinuation=bool(p.get("isBlankContinuation")),
            isScanned=bool(p.get("isScanned", False)),
        )
        for p in spatial_pages
    ]

    first_active_page = next(
        (
            int(p["pageNumber"])
            for p in spatial_pages
            if not p.get("isCoverPage") and not p.get("isBlankContinuation")
        ),
        1,
    )
    has_non_cover_pages = any(
        not p.get("isCoverPage") and not p.get("isBlankContinuation")
        for p in spatial_pages
    )

    all_lines: list[dict[str, Any]] = []
    for p in spatial_pages:
        if has_non_cover_pages and (p.get("isCoverPage") or p.get("isBlankContinuation")):
            continue
        p_cboxes = list(p.get("crossedOutBoxes") or [])
        p_exp_mq = p.get("explicitMainQuestion")
        p_cont_mq = p.get("continuedQuestion")
        p_inf_mq = p.get("inferredMainQuestion") or p.get("inferredContinuationQuestion")
        p_top_cut = float(p.get("topPrintedCutoffY") or 0.0)
        for ln in (p.get("lines") or []):
            if not str(ln.get("text") or "").strip() or ln.get("isCrossedOut"):
                continue
            if p_exp_mq is not None and ln.get("pageExplicitMainQ") is None:
                ln["pageExplicitMainQ"] = int(p_exp_mq)
            if p_cont_mq is not None and ln.get("pageContinuedQ") is None:
                ln["pageContinuedQ"] = int(p_cont_mq)
            if p_inf_mq is not None and ln.get("pageExplicitMainQ") is None and ln.get("pageContinuedQ") is None:
                ln["pageInferredMainQ"] = int(p_inf_mq)
            if p_top_cut > 0.0 and not ln.get("pageTopPrintedCutoffY"):
                ln["pageTopPrintedCutoffY"] = p_top_cut
            if p_cboxes:
                lcx = float(ln.get("x", 0.0)) + float(ln.get("w", 0.0)) * 0.5
                lcy = float(ln.get("y", 0.0)) + float(ln.get("h", 0.0)) * 0.5
                if any(
                    float(bx) - 0.004 <= lcx <= float(bx) + float(bw) + 0.004
                    and float(by) - 0.004 <= lcy <= float(by) + float(bh) + 0.004
                    for bx, by, bw, bh in p_cboxes
                ):
                    continue
            all_lines.append(ln)
    vision_lines_by_q: dict[str, list[dict[str, Any]]] = {}
    vision_segmented_pages: set[int] = set()
    for p in spatial_pages:
        if has_non_cover_pages and (p.get("isCoverPage") or p.get("isBlankContinuation")):
            continue
        hw_segs = p.get("handwritingSegments")
        if isinstance(hw_segs, list) and hw_segs:
            p_no = int(p["pageNumber"])
            vision_segmented_pages.add(p_no)
            synth = synthesize_spatial_lines_from_segments(p_no, hw_segs)
            for vl in synth:
                nk_hint = normalize_question_key(vl.get("questionHint"))
                if nk_hint:
                    vision_lines_by_q.setdefault(nk_hint, []).append(vl)
                all_lines.append(vl)

    for g_idx, ln in enumerate(all_lines, start=1):
        ln["lineIndex"] = g_idx

    for row in result.breakdown:
        row.statusColor = score_to_status_color(row.marks, row.maxQuestionMarks)

    if not all_lines or not result.breakdown:
        return

    # 1. Segment global lines by full & contextual question headings in reading order
    q_patterns = [
        (normalize_question_key(row.questionNumber), row.questionNumber, question_heading_regex(row.questionNumber))
        for row in result.breakdown
    ]
    norm_to_canonical = {norm_k: raw_q for norm_k, raw_q, _ in q_patterns}
    main_groups = {
        split_question_hierarchy(row.questionNumber)[0]
        for row in result.breakdown
        if split_question_hierarchy(row.questionNumber)[0]
    }
    rubric_by_norm = {normalize_question_key(r.questionNumber): r for r in result.rubric}
    rubric_token_map: dict[str, set[str]] = {}
    for r_obj in result.rubric:
        nk = normalize_question_key(r_obj.questionNumber)
        rtoks = set(tokenize(f"{r_obj.criteria} {r_obj.questionStem}"))
        rtoks |= set(re.findall(r"\b\d+(?:\.\d+)?\b", f"{r_obj.criteria} {r_obj.questionStem}"))
        rubric_token_map[nk] = rtoks

    def _is_spatial_header_or_boilerplate(ln_obj: dict[str, Any]) -> bool:
        txt = str(ln_obj.get("text") or "").strip()
        if not txt:
            return True
        ly = float(ln_obj.get("y", 0.5))
        lx = float(ln_obj.get("x", 0.1))
        # Preserve left-margin main question numbers ('1', '2') outside top/bottom page margins
        if re.fullmatch(r"[1-9][0-9]?", txt) and 0.055 <= ly <= 0.935 and lx <= 0.35:
            return False
        # Preserve numeric answers inside page body
        if 0.065 <= ly <= 0.930 and re.fullmatch(r"\d{1,8}", txt) and lx > 0.07:
            return False
        return _is_slice_boilerplate_line(txt)

    def _is_locked_non_student_line(ln_obj: dict[str, Any]) -> bool:
        if ln_obj.get("isCrossedOut") or ln_obj.get("isPrintedQuestion"):
            return True
        if str(ln_obj.get("ocrLayer") or "") in {"printed_question", "margin_boilerplate", "crossed_out"}:
            return True
        if float(ln_obj.get("x", 0.0)) >= 0.795:
            return True
        if not ln_obj.get("fromVisionHandwriting"):
            cut_y = float(ln_obj.get("pageTopPrintedCutoffY") or 0.0)
            cy_obj = float(ln_obj.get("y", 0.5)) + float(ln_obj.get("h", 0.02)) * 0.5
            if cut_y > 0.05 and cy_obj <= (cut_y + 0.004):
                return True
            if _is_spatial_header_or_boilerplate(ln_obj):
                return True
        return False

    student_all_lines = [ln for ln in all_lines if not _is_locked_non_student_line(ln)]

    # Honor explicit Algorithm+LLM per-line question tags when provided
    llm_lines_by_q: dict[str, list[dict[str, Any]]] = {}
    for ln in student_all_lines:
        llm_q = str(ln.get("llmQuestionNumber") or "").strip()
        if llm_q:
            llm_lines_by_q.setdefault(normalize_question_key(llm_q), []).append(ln)

    heading_hits: list[tuple[int, str]] = []  # (idx_in_all_lines, norm_q_key)
    printed_lines_by_q: dict[str, list[dict[str, Any]]] = {}
    seen_norms: set[str] = set()
    cur_main = ""
    cur_alpha = ""
    cur_main_is_locked = False
    prev_bullet_num = 0
    prev_scan_page: Optional[int] = None
    for idx, ln in enumerate(all_lines):
        if ln.get("fromVisionHandwriting") or _is_spatial_header_or_boilerplate(ln):
            continue
        pg_num_cur = int(ln.get("page") or 0)
        if pg_num_cur != prev_scan_page:
            prev_scan_page = pg_num_cur
            pg_hint_q = ln.get("pageExplicitMainQ") or ln.get("pageContinuedQ") or ln.get("pageInferredMainQ")
            if pg_hint_q is not None and str(int(pg_hint_q)) in main_groups:
                cur_main_is_locked = True
                if str(int(pg_hint_q)) != cur_main:
                    cur_main = str(int(pg_hint_q))
                    cur_alpha = ""
            else:
                cur_main_is_locked = False
        txt = str(ln["text"]).strip()
        m_bnum = re.match(r"^\s*([1-9])\.\s+[A-Za-z]", txt)
        if m_bnum and int(m_bnum.group(1)) == prev_bullet_num + 1 and prev_bullet_num >= 1:
            prev_bullet_num = int(m_bnum.group(1))
            continue
        lx = float(ln.get("x", 0.0))
        lookahead_txt = "\n".join(
            str(all_lines[k].get("text") or "")
            for k in range(idx, min(len(all_lines), idx + 6))
        )
        is_printed_ln = _is_locked_non_student_line(ln)
        matched_q, cur_main, cur_alpha = match_contextual_question_heading(
            txt,
            explicit_patterns=q_patterns,
            norm_to_canonical=norm_to_canonical,
            main_groups=main_groups,
            current_main=cur_main,
            current_alpha=cur_alpha,
            # Relative markers like '(a)', '(b)', '(ii)' may appear in either the left or right student column
            allow_relative=(lx <= 0.68),
            seen_norms=seen_norms,
            window_text=lookahead_txt,
            rubric_token_map=rubric_token_map,
            main_is_explicit=cur_main_is_locked,
        )
        if matched_q is not None:
            if is_printed_ln:
                # Never let a top-grouped printed stem ('(a) write down... (1)') consume `seen_norms`
                # or steal student `heading_hits` — save ONLY for blank-question anchor fallback!
                printed_lines_by_q.setdefault(matched_q, []).append(ln)
                prev_bullet_num = 0
                continue
            seen_norms.add(matched_q)
            prev_bullet_num = 0
            if not heading_hits or heading_hits[-1][1] != matched_q:
                heading_hits.append((idx, matched_q))
        elif m_bnum and int(m_bnum.group(1)) == 1:
            prev_bullet_num = 1

    lines_by_q: dict[str, list[dict[str, Any]]] = {}
    for h_i, (start_idx, norm_k) in enumerate(heading_hits):
        end_idx = heading_hits[h_i + 1][0] if h_i + 1 < len(heading_hits) else len(all_lines)
        hit_main_q = split_question_hierarchy(norm_to_canonical.get(norm_k, norm_k))[0]
        start_txt_s = str(all_lines[start_idx].get("text") or "").strip()
        explicit_multi_q_on_page = bool(
            hit_main_q
            and re.match(
                rf"^\s*(?:q(?:uestion)?\.?\s*)?{re.escape(hit_main_q)}\s*(?:[\(（][a-h1-9]|[a-h]\)|[:.)])",
                start_txt_s,
                re.IGNORECASE,
            )
        )
        chunk = [
            ln
            for ln in all_lines[start_idx:end_idx]
            if not ln.get("fromVisionHandwriting")
            and not _is_locked_non_student_line(ln)
            and (
                not hit_main_q
                or explicit_multi_q_on_page
                or (ln.get("pageExplicitMainQ") is None and ln.get("pageContinuedQ") is None and ln.get("pageInferredMainQ") is None)
                or str(int(ln.get("pageExplicitMainQ") or ln.get("pageContinuedQ") or ln.get("pageInferredMainQ"))) == hit_main_q
            )
            and not (
                int(ln.get("page", 0)) in vision_segmented_pages
                and float(ln.get("pageTopPrintedCutoffY") or 0.0) > 0.05
                and (float(ln.get("y", 0.0)) + float(ln.get("h", 0.02)) * 0.5) > float(ln.get("pageTopPrintedCutoffY") or 0.0) + 0.004
            )
            and (bool(_MARK_BRACKET_END_RE.search(str(ln.get("text") or "").strip())) or not _is_spatial_header_or_boilerplate(ln))
            and not re.fullmatch(r"[1-9][0-9]?", str(ln.get("text") or "").strip())
        ]
        if chunk:
            lines_by_q.setdefault(norm_k, []).extend(chunk)

    # Split adjacent unmapped sibling sub-questions across internal '[marks]' boundaries (e.g. missed '(ii)' after '.. [2]')
    for b_idx in range(len(result.breakdown) - 1):
        nk_curr = normalize_question_key(result.breakdown[b_idx].questionNumber)
        nk_next = normalize_question_key(result.breakdown[b_idx + 1].questionNumber)
        if nk_curr not in lines_by_q or nk_next in lines_by_q:
            continue
        m_c, _, _ = split_question_hierarchy(result.breakdown[b_idx].questionNumber)
        m_n, _, _ = split_question_hierarchy(result.breakdown[b_idx + 1].questionNumber)
        if not m_c or m_c != m_n:
            continue
        cur_chunk = lines_by_q[nk_curr]
        for s_i in range(1, len(cur_chunk) - 2):
            if _MARK_BRACKET_END_RE.search(str(cur_chunk[s_i].get("text") or "").strip()):
                tail_chunk = cur_chunk[s_i + 1 :]
                if any(len(strip_trailing_mark_bracket(str(tl.get("text") or ""))) >= 3 for tl in tail_chunk):
                    lines_by_q[nk_curr] = cur_chunk[: s_i + 1]
                    lines_by_q[nk_next] = tail_chunk
                    break

    # Assign unclaimed student lines on single-question pages (e.g. Page 2 Q1) OR unclaimed lead student lines
    # preceding an anchored sibling sub-part (e.g. left-column Q3(a) lines preceding right-column 'b)' when 'a)' was smudged)
    main_q_subparts: dict[str, list[str]] = {}
    for row in result.breakdown:
        mq = split_question_hierarchy(row.questionNumber)[0]
        if mq:
            main_q_subparts.setdefault(mq, []).append(normalize_question_key(row.questionNumber))
    for p in spatial_pages:
        if p.get("isCoverPage") or p.get("isBlankContinuation"):
            continue
        pg_mq = p.get("explicitMainQuestion") or p.get("continuedQuestion") or p.get("inferredMainQuestion") or p.get("inferredContinuationQuestion")
        if pg_mq is None:
            continue
        mq_str = str(int(pg_mq))
        sub_nks = main_q_subparts.get(mq_str) or []
        if len(sub_nks) == 1 and sub_nks[0] in norm_to_canonical and sub_nks[0] not in lines_by_q:
            pg_student_lns = [
                ln
                for ln in (p.get("lines") or [])
                if not _is_locked_non_student_line(ln)
            ]
            if pg_student_lns:
                lines_by_q[sub_nks[0]] = pg_student_lns
        elif len(sub_nks) >= 2 and sub_nks[0] in norm_to_canonical and sub_nks[0] not in lines_by_q:
            p_no = int(p.get("pageNumber") or 0)
            later_line_indices = [
                int(ln.get("lineIndex") or 999999)
                for sib_nk in sub_nks[1:]
                for ln in (lines_by_q.get(sib_nk) or [])
                if int(ln.get("page") or 0) == p_no
            ]
            if later_line_indices:
                first_sib_idx = min(later_line_indices)
                lead_lns = [
                    ln
                    for ln in student_all_lines
                    if int(ln.get("page") or 0) == p_no
                    and int(ln.get("lineIndex") or 0) < first_sib_idx
                    and not ln.get("fromVisionHandwriting")
                ]
                if lead_lns:
                    lines_by_q[sub_nks[0]] = lead_lns

    # Prefer Algorithm+LLM line-classifier assignments where available, and structured VLM handwriting segments above all
    for nk_llm, llm_chunk in llm_lines_by_q.items():
        if llm_chunk:
            lines_by_q[nk_llm] = llm_chunk
    for nk_vis, vis_chunk in vision_lines_by_q.items():
        if vis_chunk:
            lines_by_q[nk_vis] = vis_chunk

    # 2. Fallback line discovery for any question without an explicit heading match (strictly from unclaimed / same-main-question student lines)
    claimed_main_by_lid: dict[int, str] = {}
    for c_nk, c_lns in lines_by_q.items():
        c_main = split_question_hierarchy(norm_to_canonical.get(c_nk, c_nk))[0]
        if c_main:
            for c_ln in c_lns:
                claimed_main_by_lid[int(c_ln.get("lineIndex", 0))] = c_main

    for row in result.breakdown:
        norm_k = normalize_question_key(row.questionNumber)
        if norm_k in lines_by_q and lines_by_q[norm_k]:
            continue
        row_main_q = split_question_hierarchy(row.questionNumber)[0]
        quotes = [
            *(pt.verbatimQuote for pt in row.pointLedger if pt.verbatimQuote),
            *(ev.split("~", 1)[0] for ev in row.evidence if len(ev) >= 4),
        ]
        matched_lns: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        unclaimed_pool = [
            ln
            for ln in student_all_lines
            if (not ln.get("fromVisionHandwriting") or normalize_question_key(ln.get("questionHint")) == norm_k)
            and (
                not row_main_q
                or claimed_main_by_lid.get(int(ln.get("lineIndex", 0)), row_main_q) == row_main_q
            )
            and (
                not row_main_q
                or (
                    ln.get("pageExplicitMainQ") is None
                    and ln.get("pageContinuedQ") is None
                    and ln.get("pageInferredMainQ") is None
                )
                or str(int(ln.get("pageExplicitMainQ") or ln.get("pageContinuedQ") or ln.get("pageInferredMainQ"))) == row_main_q
            )
        ]
        for q_str in quotes:
            q_boxes = find_quote_boxes_in_lines(q_str, unclaimed_pool)
            for qb in q_boxes:
                for ln in unclaimed_pool:
                    lid = int(ln.get("lineIndex", 0))
                    ln_x0 = float(ln.get("x", 0.0))
                    ln_x1 = ln_x0 + float(ln.get("w", 0.0))
                    x_ov = min(ln_x1, qb.x + qb.w) - max(ln_x0, qb.x)
                    if lid not in seen_ids and int(ln["page"]) == qb.page and abs(float(ln["y"]) - qb.y) <= 0.025 and x_ov >= -0.025:
                        seen_ids.add(lid)
                        matched_lns.append(ln)
        if not matched_lns and len(result.breakdown) == 1:
            matched_lns = list(student_all_lines)
        if matched_lns:
            matched_lns.sort(key=lambda l: int(l.get("lineIndex", 0)))
            lines_by_q[norm_k] = matched_lns

    # 2b. Partition student lines across attempted sub-questions within each main question whenever any attempted
    # sub-question was missed by 1D heading matching (common on handwritten '(a)', 'b)(i)', '(c)' labels).
    row_by_norm = {normalize_question_key(r.questionNumber): r for r in result.breakdown}
    page_owner_map: dict[int, str] = {}
    for pg in spatial_pages:
        if pg.get("isCoverPage") or pg.get("isBlankContinuation"):
            continue
        pno = int(pg.get("pageNumber") or 0)
        pmq = pg.get("explicitMainQuestion") or pg.get("continuedQuestion") or pg.get("inferredMainQuestion") or pg.get("inferredContinuationQuestion")
        if pno > 0 and pmq is not None and str(int(pmq)) in main_groups:
            page_owner_map[pno] = str(int(pmq))

    for mq in sorted(main_groups):
        sub_nks = main_q_subparts.get(mq) or []
        sub_rows = [row_by_norm[nk] for nk in sub_nks if nk in row_by_norm]
        if len(sub_rows) < 2:
            continue
        if all(bool(lines_by_q.get(nk)) for nk in sub_nks if row_by_norm.get(nk) and row_by_norm[nk].marks > 0):
            # Also trigger if any substantive attempted sub-question got 0 lines
            missing_attempted = [
                nk for nk in sub_nks
                if nk in row_by_norm
                and not lines_by_q.get(nk)
                and (row_by_norm[nk].marks > 0 or len(str(row_by_norm[nk].scannedAnswer or "").strip()) >= 8)
            ]
            if not missing_attempted:
                continue
        if all(lines_by_q.get(nk) and all(ln.get("fromVisionHandwriting") for ln in lines_by_q[nk]) for nk in sub_nks):
            continue

        mq_pages = {pno for pno, owner in page_owner_map.items() if owner == mq}
        for nk in sub_nks:
            for ln in (lines_by_q.get(nk) or []):
                pno = int(ln.get("page") or 0)
                if pno > 0 and page_owner_map.get(pno, mq) == mq:
                    mq_pages.add(pno)
        if not mq_pages:
            continue
        mq_student_pool = [
            ln
            for ln in student_all_lines
            if int(ln.get("page") or 0) in mq_pages
            and (not ln.get("llmQuestionNumber") or split_question_hierarchy(str(ln.get("llmQuestionNumber")))[0] == mq)
        ]
        repart = partition_unclaimed_main_question_lines(
            mq,
            sub_rows,
            mq_student_pool,
            lines_by_q,
            rubric_by_norm,
        )
        if repart:
            for nk, lns in repart.items():
                if not (lines_by_q.get(nk) and all(ln.get("fromVisionHandwriting") for ln in lines_by_q[nk])):
                    lines_by_q[nk] = lns

    # 3. Compute sentence/phrase creditHighlights, isolate student answer lines from printed prompts, and set anchors
    from .chem_graphics import compute_boxes_union, is_chemistry_or_diagram_graphic_question

    template_zones = extract_template_question_zones(spatial_pages, result.rubric) if result.rubric else {}
    ordered_zone_keys = list(template_zones.keys())
    zone_index_map = {zk: zi for zi, zk in enumerate(ordered_zone_keys)}
    pages_by_pno = {int(p.get("pageNumber") or (i + 1)): p for i, p in enumerate(spatial_pages)}

    def _zone_freehand_graphic_union(nk_probe: str) -> Optional[tuple[int, tuple[float, float, float, float], int]]:
        z_obj = template_zones.get(nk_probe)
        if not z_obj:
            return None
        zp = int(z_obj["page"])
        pg_obj = pages_by_pno.get(zp)
        if not pg_obj:
            return None
        fh_list = list(pg_obj.get("freehandInkBoxes") or [])
        if not fh_list:
            return None
        zi = zone_index_map.get(nk_probe, 0)
        prev_y1 = 0.055
        if zi > 0:
            prev_z = template_zones.get(ordered_zone_keys[zi - 1])
            if prev_z and int(prev_z["page"]) == zp:
                prev_y1 = float(prev_z["y_end"])
        zy0 = float(z_obj["y_start"])
        zy1 = float(z_obj["y_end"])
        protrude_floor = max(prev_y1 + 0.004, zy0 - 0.040)
        c_boxes = list(pg_obj.get("crossedOutBoxes") or [])
        active_fh: list[tuple[float, float, float, float]] = []
        for fb in fh_list:
            if len(fb) < 4:
                continue
            fx0, fy0, fx1, fy1 = float(fb[0]), float(fb[1]), float(fb[2]), float(fb[3])
            if fy0 < 0.13 and fx1 < 0.32:
                continue
            fcy = 0.5 * (fy0 + fy1)
            fcx = 0.5 * (fx0 + fx1)
            if not (protrude_floor <= fcy <= (zy1 + 0.015)):
                continue
            if c_boxes and any(
                float(cb[0]) - 0.004 <= fcx <= float(cb[0]) + float(cb[2]) + 0.004
                and float(cb[1]) - 0.004 <= fcy <= float(cb[1]) + float(cb[3]) + 0.004
                for cb in c_boxes
            ):
                continue
            active_fh.append((fx0, fy0, fx1, fy1))
        u_box = compute_boxes_union(active_fh)
        if u_box is None:
            return None
        return zp, u_box, len(active_fh)

    claimed_lid_to_nk = {
        int(c_ln.get("lineIndex", 0)): c_nk
        for c_nk, c_lns in lines_by_q.items()
        for c_ln in c_lns
        if c_ln.get("lineIndex") is not None
    }
    resolved_anchors: list[Optional[tuple[int, float, float]]] = []  # (page, y_start, y_end)
    for row in result.breakdown:
        norm_k = normalize_question_key(row.questionNumber)
        row_mq = split_question_hierarchy(row.questionNumber)[0]
        q_lines = lines_by_q.get(norm_k) or []
        student_q_lines = [ln for ln in q_lines if not _is_locked_non_student_line(ln)]
        same_mq_student_lines = [
            ln
            for ln in student_all_lines
            if (
                not row_mq
                or page_owner_map.get(int(ln.get("page") or 0), row_mq) == row_mq
            )
            and claimed_lid_to_nk.get(int(ln.get("lineIndex", 0)), norm_k) == norm_k
        ]
        r_item = rubric_by_norm.get(norm_k)
        z_meta = template_zones.get(norm_k) or {}
        fh_info = _zone_freehand_graphic_union(norm_k)
        is_graphic_q = is_chemistry_or_diagram_graphic_question(
            question_stem=f"{getattr(r_item, 'questionStem', '') if r_item else ''} {z_meta.get('printedStemText', '')}",
            criteria=getattr(r_item, "criteria", "") if r_item else "",
            command_word=getattr(r_item, "commandWord", "") if r_item else "",
            has_reference_graphic=bool(getattr(r_item, "referenceImageBase64", "") if r_item else ""),
        ) or bool(
            re.search(r"(?i)\[(?:Structure/Mechanism|Diagram|Chart/Graph|Flowchart|Logic\s+Circuit)\]", row.scannedAnswer or "")
        )

        q_pages_set = {int(x.get("page", -1)) for x in student_q_lines}
        max_sq_y_by_p = {
            pno: max(float(x.get("y", 0.0)) for x in student_q_lines if int(x.get("page", -1)) == pno)
            for pno in q_pages_set
        }
        min_sq_y_by_p = {
            pno: min(float(x.get("y", 0.0)) for x in student_q_lines if int(x.get("page", -1)) == pno)
            for pno in q_pages_set
        }
        interleaved_printed = [
            aln for aln in all_lines
            if int(aln.get("page", -1)) in q_pages_set
            and (aln.get("isPrintedQuestion") or str(aln.get("ocrLayer") or "") == "printed_question")
            and min_sq_y_by_p[int(aln.get("page", -1))] - 0.004 <= float(aln.get("y", 0.0)) < max_sq_y_by_p[int(aln.get("page", -1))] - 0.004
        ]
        printed_q_lns = [*(printed_lines_by_q.get(norm_k) or []), *interleaved_printed]
        initial_answer_lines = _isolate_student_answer_lines(
            student_q_lines,
            r_item=r_item,
            protected_line_ids=set(),
            printed_q_lines=printed_q_lns,
        )
        search_primary = initial_answer_lines or student_q_lines

        # Determine full drawn-structure graphic box (prefer union of vector freehand strokes + VLM graphicBox)
        full_graphic_box: Optional[tuple[int, float, float, float, float]] = None
        if fh_info is not None:
            fp_no, (ux0, uy0, ux1, uy1), fh_cnt = fh_info
            if is_graphic_q or (fh_cnt >= 4 and (ux1 - ux0) >= 0.22 and (uy1 - uy0) >= 0.06):
                gx0 = max(0.018, ux0 - 0.008)
                gy0 = max(0.008, uy0 - 0.006)
                gx1 = min(0.968, ux1 + 0.008)
                gy1 = min(0.988, uy1 + 0.006)
                full_graphic_box = (fp_no, gx0, gy0, max(0.06, gx1 - gx0), max(0.025, gy1 - gy0))
        if full_graphic_box is None and search_primary:
            g_lns_init = [
                ln
                for ln in search_primary
                if ln.get("graphicBox") and str(ln.get("graphicType") or "none") in {"flowchart", "chart", "diagram", "matching", "table"}
            ]
            if g_lns_init:
                gp0 = int(g_lns_init[0]["page"])
                gbx, gby, gbw, gbh = [float(v) for v in g_lns_init[0]["graphicBox"]]
                full_graphic_box = (gp0, gbx, gby, max(0.06, gbw), max(0.025, gbh))

        # Locate exact sentence/phrase coordinates that earned marks first so segments & anchors know exact answer locations
        credits: list[CreditHighlight] = []
        graphic_pt_offset = 0
        n_awarded_pts = max(1, sum(1 for p_it in row.pointLedger if p_it.awardedMarks > 0 and p_it.status in {"awarded", "ecf_awarded", "partial"}))
        for pt in row.pointLedger:
            if pt.awardedMarks <= 0 or pt.status not in {"awarded", "ecf_awarded", "partial"}:
                continue
            target_quote = (pt.verbatimQuote or "").strip()
            if not target_quote and row.evidence:
                req_toks = set(tokenize(pt.requirement))
                for ev in row.evidence:
                    ev_clean = ev.split("~", 1)[0].strip()
                    if not req_toks or (set(tokenize(ev_clean)) & req_toks):
                        target_quote = ev_clean
                        break
            boxes = find_quote_boxes_in_lines(
                target_quote,
                search_primary,
                fallback_lines=student_q_lines or (same_mq_student_lines if not is_graphic_q else []),
            )
            if not boxes and search_primary and target_quote and not is_graphic_q:
                boxes = find_fuzzy_quote_boxes_in_student_lines(target_quote, search_primary)
            if not boxes and search_primary and pt.requirement and not is_graphic_q:
                boxes = _best_requirement_line_box(pt.requirement, search_primary)

            # Prevent tiny 1-character OCR artifacts (e.g. a single carbonyl 'O' loop) from shrinking a drawn structure highlight!
            if is_graphic_q and full_graphic_box is not None:
                g_page, gx, gy, gw, gh = full_graphic_box
                matched_w = max((float(b.w) for b in boxes if b.page == g_page), default=0.0)
                if not boxes or matched_w < 0.42 * gw:
                    band_h = max(0.022, gh / float(n_awarded_pts))
                    slot_y = min(max(0.008, gy + gh - band_h), gy + (graphic_pt_offset % n_awarded_pts) * band_h)
                    boxes = [
                        SpatialBox(
                            page=g_page,
                            x=round(gx, 5),
                            y=round(slot_y, 5),
                            w=round(gw, 5),
                            h=round(band_h, 5),
                        )
                    ]
                    graphic_pt_offset += 1
            elif not boxes and search_primary:
                if full_graphic_box is not None:
                    g_page, gx, gy, gw, gh = full_graphic_box
                    band_h = max(0.020, gh / float(n_awarded_pts))
                    slot_y = min(max(0.008, gy + gh - band_h), gy + (graphic_pt_offset % n_awarded_pts) * band_h)
                    boxes = [
                        SpatialBox(
                            page=g_page,
                            x=round(gx, 5),
                            y=round(slot_y, 5),
                            w=round(max(0.06, gw), 5),
                            h=round(band_h, 5),
                        )
                    ]
                    graphic_pt_offset += 1
                elif r_item is not None and getattr(r_item, "commandWord", "") == "Diagram / Table":
                    target_ln = search_primary[min(graphic_pt_offset, len(search_primary) - 1)]
                    boxes = [
                        SpatialBox(
                            page=int(target_ln["page"]),
                            x=round(float(target_ln["x"]), 5),
                            y=round(float(target_ln["y"]), 5),
                            w=round(float(target_ln["w"]), 5),
                            h=round(float(target_ln["h"]), 5),
                        )
                    ]
                    graphic_pt_offset += 1
            if boxes:
                pt.highlightBoxes = boxes
                credits.append(
                    CreditHighlight(
                        pointId=pt.pointId,
                        markCode=pt.markCode,
                        awardedMarks=pt.awardedMarks,
                        maxMarks=pt.maxMarks,
                        status=pt.status,
                        quote=target_quote,
                        requirement=pt.requirement,
                        boxes=boxes,
                    )
                )

        if not credits and row.marks > 0 and full_graphic_box is not None and is_graphic_q:
            g_page, gx, gy, gw, gh = full_graphic_box
            credits.append(
                CreditHighlight(
                    pointId="G1",
                    markCode="",
                    awardedMarks=row.marks,
                    maxMarks=row.maxQuestionMarks,
                    status="awarded" if row.marks >= row.maxQuestionMarks else "partial",
                    quote=row.scannedAnswer[:120] if row.scannedAnswer else "Drawn structure / diagram",
                    requirement="Matched drawn structure / diagram",
                    boxes=[SpatialBox(page=g_page, x=round(gx, 5), y=round(gy, 5), w=round(gw, 5), h=round(gh, 5))],
                )
            )
        elif not credits and row.marks > 0 and row.evidence:
            for ev_idx, ev in enumerate(row.evidence[:4], start=1):
                ev_clean = ev.split("~", 1)[0].strip()
                boxes = find_quote_boxes_in_lines(
                    ev_clean,
                    search_primary,
                    fallback_lines=student_q_lines or same_mq_student_lines,
                )
                if not boxes and search_primary:
                    boxes = find_fuzzy_quote_boxes_in_student_lines(ev_clean, search_primary)
                if boxes:
                    credits.append(
                        CreditHighlight(
                            pointId=f"E{ev_idx}",
                            markCode="",
                            awardedMarks=row.marks if ev_idx == 1 else 0.0,
                            maxMarks=row.maxQuestionMarks,
                            status="awarded",
                            quote=ev_clean,
                            requirement="Matched mark-scheme evidence",
                            boxes=boxes,
                        )
                    )
        row.creditHighlights = credits

        # Protect any student line that contains an earned credit highlight so we never strip a valid inline student answer
        credit_line_ids: set[int] = set()
        for ch in credits:
            for b in ch.boxes:
                b_cy = b.y + b.h * 0.5
                for ln in student_q_lines:
                    if int(ln["page"]) == b.page and (float(ln["y"]) - 0.008) <= b_cy <= (float(ln["y"]) + float(ln["h"]) + 0.008):
                        credit_line_ids.add(int(ln.get("lineIndex", id(ln))))

        answer_lines = _isolate_student_answer_lines(
            student_q_lines,
            r_item=r_item,
            protected_line_ids=credit_line_ids,
            printed_q_lines=printed_q_lns,
        )
        region_lines = answer_lines if answer_lines else (student_q_lines if (row.marks > 0 or credits or bool(row.scannedAnswer and row.scannedAnswer.strip())) else [])

        segments: list[AnswerSegment] = []
        if region_lines:
            segments = _build_answer_segments(region_lines, credits, row.statusColor)
        row.uncertainSpans = detect_uncertain_student_spans(
            region_lines or [],
            row=row,
            r_item=r_item,
        )

        # Frame the ENTIRE drawn chemical structure / curve / diagram whenever freehand graphic strokes exist
        if full_graphic_box is not None and (is_graphic_q or not segments):
            g_page, gx, gy, gw, gh = full_graphic_box
            has_student_attempt = bool(row.marks > 0 or credits or (row.scannedAnswer and row.scannedAnswer.strip()) or (fh_info and fh_info[2] >= 3))
            if has_student_attempt:
                ux0, uy0, ux1, uy1 = gx, gy, gx + gw, gy + gh
                for sg in segments:
                    if sg.page == g_page:
                        ux0 = min(ux0, sg.x)
                        uy0 = min(uy0, sg.y)
                        ux1 = max(ux1, sg.x + sg.w)
                        uy1 = max(uy1, sg.y + sg.h)
                earned_lbls: list[str] = []
                for ch in credits:
                    lbl = ch.markCode or f"+{ch.awardedMarks:g}"
                    if lbl not in earned_lbls:
                        earned_lbls.append(lbl)
                seg_txt = (
                    row.scannedAnswer[:280]
                    if (row.scannedAnswer and row.scannedAnswer.strip())
                    else " ".join(s.text for s in segments if s.text).strip()[:280]
                )
                other_page_segs = [sg for sg in segments if sg.page != g_page]
                segments = [
                    AnswerSegment(
                        segmentIndex=1,
                        page=g_page,
                        x=round(ux0, 5),
                        y=round(uy0, 5),
                        w=round(max(0.06, ux1 - ux0), 5),
                        h=round(max(0.025, uy1 - uy0), 5),
                        text=seg_txt,
                        statusColor=row.statusColor,
                        earnedCodes=earned_lbls,
                    ),
                    *other_page_segs,
                ]
                for idx_sg, sg_item in enumerate(segments, start=1):
                    sg_item.segmentIndex = idx_sg

        if segments:
            q_main_num = split_question_hierarchy(row.questionNumber)[0]
            if q_main_num:
                own_page_segs = [
                    sg for sg in segments
                    if page_owner_map.get(int(sg.page)) == q_main_num
                ]
                if own_page_segs:
                    segments = own_page_segs
            row.answerSegments = segments
            row.questionRegions = [
                SpatialBox(page=s.page, x=s.x, y=s.y, w=s.w, h=s.h)
                for s in segments
            ]
            row.anchorPage = segments[0].page
            row.anchorY = segments[0].y
            resolved_anchors.append((segments[0].page, segments[0].y, segments[-1].y + segments[-1].h))
        elif z_meta:
            row.answerSegments = []
            row.questionRegions = []
            row.anchorPage = int(z_meta["page"])
            row.anchorY = round(min(0.92, float(z_meta["y_start"]) + 0.02), 4)
            resolved_anchors.append((row.anchorPage, row.anchorY, min(0.96, float(z_meta["y_end"]))))
        elif q_lines or printed_lines_by_q.get(norm_k):
            last_p_ln = (q_lines or printed_lines_by_q[norm_k])[-1]
            row.answerSegments = []
            row.questionRegions = []
            row.anchorPage = int(last_p_ln["page"])
            row.anchorY = round(min(0.92, float(last_p_ln["y"]) + float(last_p_ln["h"]) + 0.025), 4)
            resolved_anchors.append((row.anchorPage, row.anchorY, min(0.96, row.anchorY + 0.03)))
        else:
            resolved_anchors.append(None)

    # 4. Monotonically interpolate anchorPage / anchorY for unanswered questions while respecting page main-question isolation
    _interpolate_missing_anchors(
        result.breakdown,
        resolved_anchors,
        min_page=first_active_page,
        max_page=len(spatial_pages),
        spatial_pages=spatial_pages,
    )


def _isolate_student_answer_lines(
    q_lines: list[dict[str, Any]],
    *,
    r_item: Any = None,
    protected_line_ids: Optional[set[int]] = None,
    printed_q_lines: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """
    Separate the student's actual written answer lines from multi-line printed exam prompts
    (e.g. printed question blocks ending with '[2]' or matching rubric.questionStem).
    """
    if not q_lines:
        return []
    if all(ln.get("fromVisionHandwriting") for ln in q_lines):
        return list(q_lines)
    protected = protected_line_ids or set()
    working = [
        ln
        for ln in q_lines
        if int(ln.get("lineIndex", id(ln))) in protected
        or (float(ln.get("y", 0.5)) + float(ln.get("h", 0.02)) * 0.5) > float(ln.get("pageTopPrintedCutoffY") or 0.0) + 0.004
    ]
    if not working:
        return []

    # 1. Cut the entire top printed question block (setup context + command word + given formula/expression + mark badge)
    # that sits ABOVE the student's written answer, while protecting any line with an earned credit highlight.
    prot_indices = {
        idx
        for idx, ln in enumerate(working)
        if int(ln.get("lineIndex", id(ln))) in protected
    }
    raw_texts = [str(ln.get("text") or "").strip() for ln in working]
    stem_str = str(getattr(r_item, "questionStem", "") or "")
    qp_lns = [re.sub(r"\s+", " ", s).strip().lower() for s in stem_str.splitlines() if len(s.strip()) >= 12]
    cut_idx = find_printed_question_header_cutoff(raw_texts, qp_lines=qp_lns, protected_indices=prot_indices)
    if cut_idx >= 0 and cut_idx + 1 < len(working):
        working = working[cut_idx + 1 :]
    elif cut_idx >= len(working) - 1:
        return []

    if printed_q_lines and working:
        max_printed_y_by_pg: dict[int, float] = {}
        for pln in printed_q_lines:
            pno = int(pln.get("page", -1))
            pbot = float(pln.get("y", 0.0)) + float(pln.get("h", 0.018))
            if pbot > max_printed_y_by_pg.get(pno, 0.0):
                max_printed_y_by_pg[pno] = pbot
        trimmed_by_printed: list[dict[str, Any]] = []
        for wln in working:
            lid = int(wln.get("lineIndex", id(wln)))
            pno = int(wln.get("page", -1))
            p_max = max_printed_y_by_pg.get(pno, 0.0)
            if (
                lid not in protected
                and p_max > 0.0
                and (float(wln.get("y", 0.0)) + 0.5 * float(wln.get("h", 0.018))) <= (p_max + 0.004)
                and any(int(ol.get("page", -1)) == pno and float(ol.get("y", 0.0)) > (p_max - 0.002) for ol in working)
            ):
                continue
            trimmed_by_printed.append(wln)
        if trimmed_by_printed:
            working = trimmed_by_printed

    # 2. Trim any remaining leading stem lines or boilerplate while preserving answers ending in '.. [1]'
    stem_tokens = set(tokenize(stem_str)) if stem_str else set()
    kept: list[dict[str, Any]] = []
    still_in_leading_stem = True
    for w_i, ln in enumerate(working):
        lid = int(ln.get("lineIndex", id(ln)))
        txt = str(ln.get("text") or "").strip()
        if lid in protected:
            still_in_leading_stem = False
            kept.append(ln)
            continue
        if _is_slice_boilerplate_line(txt) or _STANDALONE_PAREN_MARK_RE.match(txt):
            continue
        if w_i == 0 and cut_idx < 0 and _BARE_QUESTION_LABEL_ONLY_RE.match(txt):
            continue
        core_txt = strip_trailing_mark_bracket(txt)
        if not core_txt or _is_likely_printed_question_line(core_txt):
            continue
        if still_in_leading_stem and stem_tokens:
            ln_toks = set(tokenize(core_txt))
            if ln_toks and len(ln_toks & stem_tokens) / len(ln_toks) >= 0.72:
                continue
        still_in_leading_stem = False
        kept.append(ln)
    return kept


_SENTENCE_END_RE = re.compile(r"[.;!?。；！？]\s*$")


_NEW_STEP_START_RE = re.compile(r"^\s*(?:[-•*]|\(?[0-9ivx]{1,4}\)|step\s*\d|[A-Za-z]\s*=|∴|=>|→)", re.IGNORECASE)


def _build_answer_segments(
    lines: list[dict[str, Any]],
    credits: list[CreditHighlight],
    question_status: Literal["green", "yellow", "red"],
) -> list[AnswerSegment]:
    """Segment a question's answer lines into tight paragraph/column/graphic blocks across all subjects."""
    _GRAPHIC_BLOCK_TYPES = {"flowchart", "chart", "diagram", "matching", "table"}
    is_extended_prose = len(lines) > 8
    chunks: list[list[dict[str, Any]]] = []
    for ln in lines:
        if not chunks:
            chunks.append([ln])
            continue
        prev = chunks[-1][-1]
        same_page = int(ln["page"]) == int(prev["page"])
        ln_gbox = ln.get("graphicBox")
        same_graphic_box = (
            same_page
            and bool(ln_gbox)
            and prev.get("graphicBox") == ln_gbox
            and str(ln.get("graphicType") or "") in _GRAPHIC_BLOCK_TYPES
        )
        if same_graphic_box:
            chunks[-1].append(ln)
            continue
        prev_bottom = float(prev["y"]) + float(prev["h"])
        v_gap = float(ln["y"]) - prev_bottom
        col_or_upward_jump = (v_gap < -0.015) or (abs(float(ln["x"]) - float(prev["x"])) > 0.28) or (
            str(ln.get("column") or "") != str(prev.get("column") or "") and bool(ln.get("column")) and bool(prev.get("column"))
        )
        prev_txt_s = str(prev.get("text") or "").strip()
        cur_txt_s = str(ln.get("text") or "").strip()
        stacked_short_values = (
            same_page
            and not col_or_upward_jump
            and len(prev_txt_s) <= 12
            and len(cur_txt_s) <= 12
            and v_gap <= max(0.038, float(prev["h"]) * 2.2)
        )
        para_break = (not same_page) or col_or_upward_jump or (not stacked_short_values and v_gap > max(0.014, float(prev["h"]) * 0.80))
        if is_extended_prose:
            # Keep multi-paragraph Humanities/Economics/Language essays cleanly grouped by paragraph (up to 7 lines per block)
            sent_break = len(chunks[-1]) >= 7 and bool(_SENTENCE_END_RE.search(str(prev.get("text") or "")))
        else:
            sent_break = bool(_SENTENCE_END_RE.search(str(prev.get("text") or ""))) or bool(
                _NEW_STEP_START_RE.match(str(ln.get("text") or ""))
            )
        if para_break or sent_break:
            chunks.append([ln])
        else:
            chunks[-1].append(ln)

    segments: list[AnswerSegment] = []
    for seg_idx, s_lines in enumerate(chunks, start=1):
        p = int(s_lines[0]["page"])
        first_gbox = s_lines[0].get("graphicBox")
        if first_gbox and str(s_lines[0].get("graphicType") or "") in _GRAPHIC_BLOCK_TYPES and all(
            sl.get("graphicBox") == first_gbox for sl in s_lines
        ):
            gx, gy, gw, gh = [float(v) for v in first_gbox]
            x0 = max(0.018, gx - 0.006)
            y0 = max(0.008, gy - 0.004)
            x1 = min(0.982, gx + gw + 0.008)
            y1 = min(0.992, gy + gh + 0.005)
        else:
            x0 = max(0.018, min(float(l["x"]) for l in s_lines) - 0.010)
            y0 = max(0.008, min(float(l["y"]) for l in s_lines) - 0.004)
            x1 = min(0.982, max(float(l["x"]) + float(l["w"]) for l in s_lines) + 0.012)
            y1 = min(0.992, max(float(l["y"]) + float(l["h"]) for l in s_lines) + 0.005)
        seg_text = " ".join(str(l.get("text") or "").strip() for l in s_lines).strip()

        # Check which marks were earned specifically inside this 2D (x, y) block
        earned_codes: list[str] = []
        has_full = False
        has_partial = False
        for ch in credits:
            for b in ch.boxes:
                if b.page != p:
                    continue
                b_cx = b.x + b.w * 0.5
                b_cy = b.y + b.h * 0.5
                if (y0 - 0.008) <= b_cy <= (y1 + 0.008) and (x0 - 0.018) <= b_cx <= (x1 + 0.018):
                    if ch.status == "partial":
                        has_partial = True
                    else:
                        has_full = True
                    label = ch.markCode or f"+{ch.awardedMarks:g}"
                    if label not in earned_codes:
                        earned_codes.append(label)

        if has_full:
            seg_color: Literal["green", "yellow", "red"] = "green"
        elif has_partial:
            seg_color = "yellow"
        else:
            seg_color = question_status

        segments.append(
            AnswerSegment(
                segmentIndex=seg_idx,
                page=p,
                x=round(x0, 5),
                y=round(y0, 5),
                w=round(max(0.06, x1 - x0), 5),
                h=round(max(0.016, y1 - y0), 5),
                text=seg_text[:280],
                statusColor=seg_color,
                earnedCodes=earned_codes,
            )
        )
    return segments


def _best_requirement_line_box(requirement: str, lines: list[dict[str, Any]]) -> list[SpatialBox]:
    req_toks = set(tokenize(requirement))
    if not req_toks:
        return []
    best_ln: Optional[dict[str, Any]] = None
    best_overlap = 0
    for ln in lines:
        ln_toks = set(tokenize(str(ln.get("text") or "")))
        ov = len(req_toks & ln_toks)
        if ov > best_overlap:
            best_overlap = ov
            best_ln = ln
    if best_ln is None or best_overlap == 0:
        return []
    return [
        SpatialBox(
            page=int(best_ln["page"]),
            x=round(float(best_ln["x"]), 5),
            y=round(float(best_ln["y"]), 5),
            w=round(float(best_ln["w"]), 5),
            h=round(float(best_ln["h"]), 5),
        )
    ]


def _interpolate_missing_anchors(
    breakdown: list[BreakdownItem],
    resolved: list[Optional[tuple[int, float, float]]],
    *,
    min_page: int = 1,
    max_page: int,
    spatial_pages: Optional[list[dict[str, Any]]] = None,
) -> None:
    n = len(breakdown)
    floor_page = max(1, min(min_page, max_page))
    page_main_map: dict[int, str] = {}
    main_to_page_info: dict[str, tuple[int, float]] = {}
    for pg in (spatial_pages or []):
        if pg.get("isCoverPage") or pg.get("isBlankContinuation"):
            continue
        pno = int(pg.get("pageNumber") or 0)
        pmq = pg.get("explicitMainQuestion") or pg.get("continuedQuestion") or pg.get("inferredMainQuestion") or pg.get("inferredContinuationQuestion")
        if pno > 0 and pmq is not None:
            mq_s = str(int(pmq))
            page_main_map[pno] = mq_s
            if mq_s not in main_to_page_info:
                cut_y = float(pg.get("topPrintedCutoffY") or 0.0)
                main_to_page_info[mq_s] = (pno, max(0.18, min(0.84, cut_y + 0.045)))

    for i, row in enumerate(breakdown):
        if resolved[i] is not None:
            continue
        row_mq = split_question_hierarchy(row.questionNumber)[0]
        # 1. If the student script has an explicit page for this main question, anchor directly on that page!
        if row_mq and row_mq in main_to_page_info:
            t_pg, t_y = main_to_page_info[row_mq]
            row.anchorPage = t_pg
            row.anchorY = round(t_y, 4)
            resolved[i] = (row.anchorPage, row.anchorY, min(0.96, row.anchorY + 0.03))
            continue
        # 2. If all active pages belong to other explicit main questions (e.g. student only uploaded Q1),
        # NEVER dump unattempted Q2..Q9 0-mark badges onto Q1's page!
        if row_mq and page_main_map and row_mq not in main_to_page_info:
            row.anchorPage = None
            row.anchorY = None
            continue

        prev_info: Optional[tuple[int, float, float]] = None
        next_info: Optional[tuple[int, float, float]] = None
        for j in range(i - 1, -1, -1):
            if resolved[j] is not None:
                prev_info = resolved[j]
                break
        for j in range(i + 1, n):
            if resolved[j] is not None:
                next_info = resolved[j]
                break

        if prev_info and next_info and prev_info[0] == next_info[0]:
            row.anchorPage = max(floor_page, prev_info[0])
            row.anchorY = round(min(0.94, (prev_info[2] + next_info[1]) * 0.5), 4)
        elif prev_info:
            row.anchorPage = max(floor_page, min(max_page, prev_info[0]))
            row.anchorY = round(min(0.92, prev_info[2] + 0.035), 4)
        elif next_info:
            row.anchorPage = max(floor_page, next_info[0])
            row.anchorY = round(max(0.04, next_info[1] - 0.06), 4)
        else:
            row.anchorPage = floor_page
            row.anchorY = round(min(0.90, 0.08 + (i / max(1, n)) * 0.78), 4)
        resolved[i] = (row.anchorPage, row.anchorY, min(0.96, row.anchorY + 0.03))
