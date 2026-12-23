# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from typing import Any, Optional, Sequence

from .extraction import is_exam_reference_or_blank_filler_text
from .mark_budget import extract_declared_paper_max_marks
from .precision_rubric import main_question_prefix, normalize_question_key
from .rubric_mapping import _SCORE_OR_PAGE_FRACTION_PREFIX_RE
from .schemas import ExtractedDocument
from .spatial_page_signals import _MATH_EXPR_LEADING_DIGIT_RE
from .utils import round_half


OFFICIAL_PLATFORM_MARKING_GUIDANCE: dict[str, str] = {
    "edexcel_aqa": (
        "Pearson Edexcel / AQA / OCR General Marking Guidance:\n"
        "- M1 (Method): awarded for a mathematically valid method (correct number of terms, dimensionally consistent, correct trig/log/calculus rule applied). "
        "dM1 (Dependent Method): requires the immediately preceding M mark to have been earned.\n"
        "- A1 (Accuracy): dependent on preceding M mark(s) (M0 => A0). Specify exact forms (surds, e, pi, fractions) or 3 s.f. unless otherwise requested. "
        "Use A1ft for follow-through from an incorrect earlier numeric result where stated; use A1* or A1 cso for 'Show that' / 'Prove' requiring full working, explicit target conclusion, and no false steps.\n"
        "- B1 (Independent): unconditional correct statement/value regardless of working.\n"
        "- Calculator-warning rule: on questions stating 'In this question you must show all stages of your working / Solutions relying entirely on calculator technology are not acceptable', state explicitly in criteria/notes that bare calculator outputs without algebraic steps score M0 A0."
    ),
    "cambridge_cie": (
        "Cambridge International (CAIE / IGCSE / AS & A-Level) Marking Principles:\n"
        "- Break marks strictly 1 mark per discrete biological/chemical/physical/CS concept or calculation step (using B1 for recall/definitions/balanced equations and M1/A1 for multi-step calculations).\n"
        "- Include OWTTE (or words to that effect) equivalents, ORA (or reverse argument) where valid, and clear REJECT / IGNORE boundaries for common misconceptions.\n"
        "- Chemistry/Physics calculation rules: correct final numerical answer scores full marks even without intermediate working unless 'show your working' is requested; award ECF across (i)->(ii) when numerical errors carry forward; state units required for final mark.\n"
        "- Chemical equations: accept multiples/fractions of coefficients and ignore state symbols unless explicitly requested."
    ),
    "ap_college_board": (
        "College Board / AP FRQ Scoring Guidelines:\n"
        "- Award independent additive points aligned strictly to task verbs: Identify/State (1 pt claim only), Describe (observable features), Explain/Justify (reasoning link via scientific/mathematical law), Calculate (setup + substituted value + answer with unit).\n"
        "- On 'Justify' or 'Show your work' tasks, bald answers without reasoning earn 0.\n"
        "- Maintain internal carry-through consistency across parts (a)-(d); accept equivalent unsimplified exact numeric forms unless specified, or round to 3 decimal places."
    ),
    "ib_diploma": (
        "IB Diploma Programme Analytic Markscheme Guidance:\n"
        "- Distinguish implied method (M1) vs explicit M1, R1 (reasoning), A1 (accuracy), and AG (answer given — working must flow forward cleanly without assuming the target).\n"
        "- Apply follow-through (FT) whenever earlier errors are used consistently, and check 3 s.f. + units."
    ),
    "auto": (
        "Universal Exam-Board Marking Guidance:\n"
        "- Adapt mark point style to the detected qualification: Edexcel M1/dM1/A1/A1*/B1 (dependent A-on-M, 'Show all stages of working' anti-calculator gates), "
        "CAIE discrete 1-mark conceptual/calculation points (OWTTE, ECF, REJECT/IGNORE), or AP College Board task-verb additive FRQ points."
    ),
}

_DECLARED_TOTAL_PAPER_RE = re.compile(
    r"(?i)(?:total\s+for\s+paper\s*[:\-]?\s*(\d{1,3})\s*marks?\b|"
    r"(?:the\s+)?total\s+mark\s+for\s+this\s+paper\s+is\s+(\d{1,3})\b|"
    r"maximum\s+mark\s*[:\-]?\s*(\d{1,3})\b)"
)
_MAIN_TOTAL_FOOTER_RE = re.compile(
    r"(?i)\(\s*total\s+for\s+question\s+(\d{1,2})\s+is\s+(\d{1,3}(?:\.\d+)?)\s*marks?\s*\)|"
    r"\(\s*total\s+(\d{1,3}(?:\.\d+)?)\s*marks?\s*\)|"
    r"\[\s*total\s*[:\-]?\s*(\d{1,3}(?:\.\d+)?)\s*(?:marks?|pts?)?\s*\]",
    re.IGNORECASE,
)
_STRICT_BRACKET_END_RE = re.compile(
    r"(?:^|\s|\|)(?:\[\s*(\d{1,2}(?:\.\d+)?)\s*(?:marks?|pts?|m)?\s*[\])]|"
    r"[\[(]\s*(\d{1,2}(?:\.\d+)?)\s*(?:marks?|pts?|m)?\s*\]|"
    r"\(\s*(\d{1,2}(?:\.\d+)?)\s*marks?\s*\))\s*$",
    re.IGNORECASE,
)
_BARE_PAREN_MARK_END_RE = re.compile(r"(?:^|\s|\|)\(\s*([1-9]|1[0-9]|20)\s*\)\s*$")
_STANDALONE_BRACKET_RE = re.compile(
    r"^\s*(?:[\[(]\s*(\d{1,2})\s*\]|\[\s*(\d{1,2})\s*[\])]|\(\s*([1-9]|1[0-9]|20)\s*(?:marks?)?\s*\))\s*$",
    re.IGNORECASE,
)
_MARK_LIKE_MARGIN_RE = re.compile(
    r"(?:[\[(]\s*\d{1,2}(?:\.\d+)?\s*(?:marks?|pts?|m)?\s*\]|\[\s*\d{1,2}(?:\.\d+)?\s*[\])]|"
    r"\(\s*\d{1,2}(?:\.\d+)?\s*marks?\s*\)|^\s*\(\s*(?:[1-9]|1[0-9]|20)\s*\)\s*$|"
    r"\btotal\b.*\b\d{1,3}\s*marks?\b|\btotal\s*[:\-]?\s*\d{1,3})",
    re.IGNORECASE,
)
_WORKSHEET_BANNER_RE = re.compile(
    r"(?:第\s*[1-9][0-9]?\s*(?:[题盟问]|[Il1rBn]?t?[eéè]m)"
    r"|(?:^|[\s#*·])(?:\d+\s+[A-Z0-9]+\s+)?[Il1rBn]?t?[eéè]m\s*[1-9][0-9]?\b"
    r"|(?:Edexcel|Cambridge|CAIE|IAL|WMA|WFM|WME|WPH|WDM)[A-Za-z0-9().·.\-\s]*?(?:[·.\-]\s*Q|(?:May|Jun|June|Jan|January|Oct|October|Nov|November)\s*20\d{2}[A-Za-z()]*\s+Q)\s*[1-9][0-9]?\b)",
    re.IGNORECASE,
)
_BANNER_EXPLICIT_ITEM_RE = re.compile(
    r"(?:第\s*([1-9][0-9]?)\s*(?:[题盟问]|[Il1rBn]?t?[eéè]m)|[Il1rBn]?t?[eéè]m\s*([1-9][0-9]?)\b)",
    re.IGNORECASE,
)
_BANNER_Q_PAST_RE = re.compile(r"[·.\-]\s*Q\s*([1-9][0-9]?)\b", re.IGNORECASE)
_BANNER_MARGIN_MARK_RE = re.compile(r"\b(\d{1,2})\s*(?:(?:[S分]\s*)?mar[a-z]{1,4}s?\b|分)", re.IGNORECASE)
_PUNCT_MAIN_Q_HEAD_RE = re.compile(
    r"^\s*(?:Q(?:uestion)?\s*([1-9][0-9]?)|([1-9][0-9]?)\s*(?:\.(?!\d)|[)、．:]))\s*(.*)$",
    re.IGNORECASE,
)
_BARE_MAIN_Q_HEAD_RE = re.compile(
    r"^\s*([1-9][0-9]?)(?:\s+(?=[A-Za-z(\u4e00-\u9fff])|\s*$)(.*)$",
)
_ALPHA_SUB_RE = re.compile(r"^\s*(?:\(([a-h])\)|([a-h])\))\s*(.*)$", re.IGNORECASE)
_ROMAN_SUB_RE = re.compile(
    r"^\s*(?:\((i{1,3}|iv|v|vi{0,3}|ix|x)\)|(i{1,3}|iv|v|vi{0,3}|ix|x)\))\s*(.*)$",
    re.IGNORECASE,
)
_INLINE_SUB_ROMAN_RE = re.compile(
    r"^\s*(?:\(([a-h])\)\s*\((i{1,3}|iv|v|vi{0,3}|ix|x)\)|([a-h])\)\s*\((i{1,3}|iv|v|vi{0,3}|ix|x)\))\s*(.*)$",
    re.IGNORECASE,
)
_INLINE_ROMAN_ALPHA_RE = re.compile(
    r"^\s*(?:\((i{1,3}|iv|v|vi{0,3}|ix|x)\)\s*\(([a-h])\)|(i{1,3}|iv|v|vi{0,3}|ix|x)\)\s*\(([a-h])\))\s*(.*)$",
    re.IGNORECASE,
)
_ROMAN_SUFFIX_RE = re.compile(r"^([1-9][0-9]?\([A-H]\))\(([IVX]+)\)$", re.IGNORECASE)
_UNIT_OR_YEAR_AFTER_NUM_RE = re.compile(
    r"^\s*(?:cm\b|mm\b|dm\b|km\b|mg\b|kg\b|mol\b|kJ\b|°C|ms\b|min\b|hr\b|"
    r"hours?\b|minutes?\b|seconds?\b|mV\b|mA\b|kW\b|Hz\b|kHz\b|MHz\b|Pa\b|kPa\b|"
    r"%|×|÷|=|\+|<|>|≤|≥|"
    r"marks?\b|marks?\)|pts?\b|points?\b|sf\b|s\.f\.|dp\b|d\.p\.|Fe\b|Cu\b|Cl\b|Br\b|"
    r"sin\b|cos\b|tan\b|sec\b|cosec\b|cot\b|ln\b|log\b|exp\b)",
    re.IGNORECASE,
)
_COVER_OR_BOILERPLATE_RE = re.compile(
    r"(?i)^(?:candidate\s+(?:name|number)|centre\s+number|surname|other\s+names|"
    r"turn\s+over|blank\s+page|leave\s+blank|blank|do\s+not\s+write|total\s+marks|time\s+allowed|"
    r"instructions\s+to\s+candidates|pearson\s+edexcel|cambridge\s+assessment|©\s*ucles|©\s*20\d{2}|"
    r"http://|https://|\*\s*\d[\d\s]{5,}\*|p\d{5}a\b|n:\d/\d|a2\s+mathematics|成都|continued\b)"
)
_PURE_FILLER_LINE_RE = re.compile(r"^[._…\-\s|]+$")


def detect_paper_exam_board(problem_text: str, paper_title: str = "", requested_board: str = "auto") -> str:
    """Resolve the active exam-board guidance profile (`edexcel_aqa`, `cambridge_cie`, `ap_college_board`, `ib_diploma`, or `auto`)."""
    req = str(requested_board or "auto").strip().lower()
    if req and req != "auto" and req in OFFICIAL_PLATFORM_MARKING_GUIDANCE:
        return req
    blob = f"{paper_title}\n{problem_text[:4500]}".lower()
    if any(tok in blob for tok in ("edexcel", "pearson", "wma", "wfm", "wdm", "wph", "wme", "wch", "wbi", "aqa", "ocr")):
        return "edexcel_aqa"
    if any(tok in blob for tok in ("cambridge", "caie", "ucles", "9701", "9702", "9700", "9618", "9709", "igcse")):
        return "cambridge_cie"
    if any(tok in blob for tok in ("college board", "ap ", "free-response", "frq")):
        return "ap_college_board"
    if any(tok in blob for tok in ("international baccalaureate", "ib diploma")):
        return "ib_diploma"
    return "auto"


def _canon_q(mq: str, alpha: str = "", rom: str = "", *, roman_outer: bool = False) -> str:
    out = mq
    if roman_outer and rom:
        out += f"({rom.upper()})"
        if alpha:
            out += f"({alpha.upper()})"
        return out
    if alpha:
        out += f"({alpha.upper()})"
    if rom:
        out += f"({rom.upper()})"
    return out


def _strip_trailing_mark_bracket(
    text: str,
    *,
    has_spatial: bool,
    col_x: Optional[float],
    col_w: Optional[float],
) -> tuple[str, Optional[float]]:
    m_exp = _STRICT_BRACKET_END_RE.search(text)
    if m_exp:
        raw_v = m_exp.group(1) or m_exp.group(2) or m_exp.group(3)
        val = float(raw_v)
        if 0.5 <= val <= 40.0:
            return text[: m_exp.start()].strip(), val
    m_bare = _BARE_PAREN_MARK_END_RE.search(text)
    if m_bare:
        prefix = text[: m_bare.start()].strip()
        allow_bare = False
        if has_spatial and col_x is not None:
            right_edge = float(col_x) + float(col_w or 0.0)
            if (col_x >= 0.66 or right_edge >= 0.72) and not re.search(
                r"(?i)(?:\b(?:question|figure|diagram|table|pass|item|sin|cos|tan|sec|csc|cosec|cot|arcsin|arccos|arctan|ln|log|exp|sqrt)|[=+\-*/^,]|(?:^|[^A-Za-z])[fghFpPQvV]\s*(?:[-−^]\s*1|[⁻¹'])?)\s*$",
                prefix,
            ):
                allow_bare = True
        elif not prefix:
            allow_bare = True
        if allow_bare:
            return prefix, float(m_bare.group(1))
    return text, None


def _split_pipe_segments(ln: dict[str, Any]) -> list[tuple[float, float, float, str, str, bool, bool, bool]]:
    """
    Split wide multi-column OCR lines separated by ` | ` cleanly by horizontal ratio.
    Returns tuples `(x, w, y, text, ocrLayer, isPrintedQuestion, fromDetachedTrailingBracket, forceRightCol)`.
    """
    txt = re.sub(r"\s+", " ", str(ln.get("text") or "")).strip()
    if not txt:
        return []
    x = float(ln.get("x", 0.0))
    w = max(0.01, float(ln.get("w", 0.5)))
    y = float(ln.get("y", 0.0))
    layer = str(ln.get("ocrLayer") or "").lower()
    is_prn = bool(ln.get("isPrintedQuestion"))
    if " | " in txt and (x < 0.36 and (x + w) > 0.58 or bool(_STRICT_BRACKET_END_RE.search(txt))):
        parts = [p.strip() for p in txt.split(" | ") if p.strip()]
        if len(parts) >= 2:
            total_ch = max(1, sum(len(p) for p in parts))
            trailing_is_bracket = any(
                bool(_STANDALONE_BRACKET_RE.match(p) or _STRICT_BRACKET_END_RE.search(p))
                for p in parts[1:]
            )
            out: list[tuple[float, float, float, str, str, bool, bool, bool]] = []
            cur_ch = 0
            preceded_by_new_sub = False
            saw_right_trigger = False
            for idx_p, part in enumerate(parts):
                px = x + (cur_ch / total_ch) * w
                pw = max(0.02, (len(part) / total_ch) * w)
                is_bracket_seg = bool(_STANDALONE_BRACKET_RE.match(part))
                if trailing_is_bracket and idx_p < len(parts) - 1 and not is_bracket_seg:
                    pw = min(pw, max(0.04, 0.62 - px))
                detached = bool(idx_p > 0 and is_bracket_seg and preceded_by_new_sub)
                if idx_p > 0 and (
                    _WORKSHEET_BANNER_RE.search(part)
                    or (px >= 0.42 and re.match(r"^(?:Q?\d{1,2}\.(?!\d)|\([a-h]\))\s+\S", part, re.IGNORECASE))
                ):
                    saw_right_trigger = True
                force_right = bool(idx_p > 0 and (saw_right_trigger or px >= 0.495))
                out.append((px, pw, y, part, layer, is_prn, detached, force_right))
                if idx_p == 0 and re.match(r"^\s*(?:\([a-h]\)|[a-h]\))\s+\S", part, re.IGNORECASE):
                    preceded_by_new_sub = True
                cur_ch += len(part)
            return out
    return [(x, w, y, txt, layer, is_prn, False, False)]


def _looks_like_blank_answer_book_page(lines: Sequence[dict[str, Any]]) -> bool:
    """Detect Answer-Book blank continuation pages (`Leave blank` + `_____` ruled lines) that hold no question stems."""
    texts = [str(ln.get("text") or "").strip() for ln in lines if str(ln.get("text") or "").strip()]
    if not texts:
        return True
    ruled_count = sum(1 for t in texts if _PURE_FILLER_LINE_RE.match(t) and len(t) >= 5)
    head_blob = " ".join(texts[:8])
    has_leave_or_cont = bool(re.search(r"(?i)\bleave\s+blank\b|\bquestion\s+\d+\s+continued\b", head_blob))
    has_question_content = False
    for ln in lines:
        t = str(ln.get("text") or "").strip()
        if not t:
            continue
        lx = float(ln.get("x", 0.0))
        lw = float(ln.get("w", 0.0))
        if (
            re.match(r"^\s*\([a-h]\)\s+\S", t, re.IGNORECASE)
            or re.match(r"^\s*\((?:i{1,3}|iv|v|vi{0,3})\)\s+\S", t, re.IGNORECASE)
            or re.match(r"^\s*(?:Q(?:uestion)?\s*)?\d{1,2}\.(?!\d)\s+\S", t, re.IGNORECASE)
            or _WORKSHEET_BANNER_RE.search(t)
            or re.search(r"[\[(]\s*\d{1,2}\s*(?:marks?)?\s*\]|\(\s*\d{1,2}\s*marks?\s*\)", t, re.IGNORECASE)
            or (lx + lw >= 0.72 and re.search(r"(?:^|\s)\(\s*(?:[1-9]|1[0-9]|20)\s*\)\s*$", t))
        ):
            has_question_content = True
            break
    return (has_leave_or_cont or ruled_count >= 8) and not has_question_content


def _extract_ordered_printed_entries(
    spatial_pages: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], Optional[float], dict[str, float]]:
    """
    Order printed lines across 1-up and 2-up exam pages, recovering right-margin `[k]`/`(k)` marks,
    handling worksheet banners, and harvesting cover/answer-book total footers while skipping blank/reference sheets.
    """
    entries: list[dict[str, Any]] = []
    declared_max: Optional[float] = None
    preharvested_totals: dict[str, float] = {}

    for p_idx, pg in enumerate(spatial_pages or []):
        native = pg.get("nativePdfLines") or []
        using_native = bool(native)
        raw_lines = native if using_native else [ln for ln in (pg.get("lines") or []) if not ln.get("_fromStudentInkPlane")]
        all_texts = [re.sub(r"\s+", " ", str(ln.get("text") or "")).strip() for ln in raw_lines]
        page_blob = "\n".join(t for t in all_texts if t)

        m_paper = _DECLARED_TOTAL_PAPER_RE.search(page_blob)
        if m_paper:
            val_s = next((g for g in m_paper.groups() if g), "")
            if val_s and 5.0 <= float(val_s) <= 300.0:
                declared_max = float(val_s)

        q_marker_match = re.search(r"(?i)(?:question\s+([1-9][0-9]?)\s+continued|^\s*Q([1-9][0-9]?)\s*$)", page_blob, re.MULTILINE)
        page_q_hint = (q_marker_match.group(1) or q_marker_match.group(2)) if q_marker_match else ""
        if not page_q_hint and pg.get("explicitMainQuestion"):
            page_q_hint = str(pg.get("explicitMainQuestion"))
        for m_ft in _MAIN_TOTAL_FOOTER_RE.finditer(page_blob):
            if m_ft.group(1) and m_ft.group(2):
                preharvested_totals[str(int(m_ft.group(1)))] = float(m_ft.group(2))
            elif (m_ft.group(3) or m_ft.group(4)) and page_q_hint:
                preharvested_totals[str(int(page_q_hint))] = float(m_ft.group(3) or m_ft.group(4))

        if pg.get("isCoverPage") or is_exam_reference_or_blank_filler_text(page_blob):
            continue
        if _looks_like_blank_answer_book_page(raw_lines):
            continue

        split_spans: list[tuple[float, float, float, str, str, bool, bool, bool]] = []
        for ln in raw_lines:
            split_spans.extend(_split_pipe_segments(ln))

        banner_xs = [sx for (sx, _sw, _sy, st, _sl, _sp, _det, _fr) in split_spans if _WORKSHEET_BANNER_RE.search(st)]
        has_right_banner = any(sx >= 0.48 for sx in banner_xs) or any(
            fr and _WORKSHEET_BANNER_RE.search(st) for (_sx, _sw, _sy, st, _sl, _sp, _det, fr) in split_spans
        )
        right_subq_cnt = sum(
            1 for (sx, _sw, sy, st, _sl, _sp, _det, _fr) in split_spans
            if 0.48 <= sx <= 0.64 and 0.10 <= sy <= 0.88 and re.match(r"^\([a-h]\)\s+\S", st, re.IGNORECASE)
        )
        is_two_up = has_right_banner or (right_subq_cnt >= 2)

        cols: dict[int, list[tuple[float, float, float, str, str, bool, bool]]] = {}
        for sx, sw, sy, st, sl, sp_flag, detached, force_right in split_spans:
            if not st or _PURE_FILLER_LINE_RE.match(st):
                continue
            if is_two_up and (sx >= 0.495 or force_right):
                col_id = 1
                col_x = max(0.0, (sx - 0.495) * 2.0)
                col_w = min(1.0, sw * 2.0)
            elif is_two_up:
                col_id = 0
                col_x = sx * 2.0
                col_w = min(1.0, sw * 2.0)
            else:
                col_id = 0
                col_x = sx
                col_w = sw
            cols.setdefault(col_id, []).append((col_x, col_w, sy, st, sl, sp_flag, detached))

        for col_id in sorted(cols):
            # Maintain exact span order on same y so detached trailing `[k]` follows its sub-part header
            col_items = sorted(cols[col_id], key=lambda it: (round(it[2], 3), 1 if it[6] else 0, round(it[0], 3)))
            if not using_native:
                printed_ys = [
                    it[2] for it in col_items
                    if it[5] or it[4] == "printed_question" or (it[4] == "margin_boilerplate" and _MARK_LIKE_MARGIN_RE.search(it[3]))
                ]
                max_prn_y = max(printed_ys) if printed_ys else 0.42
            else:
                printed_ys = []
                max_prn_y = 1.0

            prn_cap_y = min(max_prn_y + 0.015, 0.72) if printed_ys else 0.45

            for col_x, col_w, sy, st, sl, sp_flag, detached in col_items:
                if sl == "crossed_out":
                    continue
                if re.search(r"DO NOT WRITE IN THIS MARGIN|^\*\s*0000", st):
                    continue
                if re.fullmatch(r"\d{1,2}", st):
                    if sy <= 0.065 or sy >= 0.92:
                        continue
                    if 0.42 <= col_x <= 0.58 and (sy <= 0.08 or sy >= 0.88):
                        continue

                keep = False
                if using_native:
                    keep = True
                elif sp_flag or sl == "printed_question":
                    keep = True
                elif sl == "margin_boilerplate":
                    if (
                        _MARK_LIKE_MARGIN_RE.search(st)
                        or _WORKSHEET_BANNER_RE.search(st)
                        or (col_x <= 0.16 and 0.05 <= sy <= 0.88 and re.fullmatch(r"\d{1,2}\.?", st))
                    ):
                        keep = True
                elif sl in {"student_answer", ""}:
                    if sy <= 0.85 and _WORKSHEET_BANNER_RE.search(st):
                        keep = True
                    elif sy <= prn_cap_y:
                        looks_like_printed_sub = bool(
                            col_x <= 0.24 and re.match(r"^\((?:[a-h]|i{1,3}|iv|v|vi{0,3})\)\s+(?:[A-Z]|\()", st)
                        )
                        looks_like_standalone_printed_sub = bool(
                            printed_ys
                            and 0.06 <= col_x <= 0.24
                            and sy < max_prn_y
                            and re.match(r"^\((?:[a-h]|i{1,3}|iv|v|vi{0,3})\)$", st)
                        )
                        looks_like_printed_formula = bool(
                            0.28 <= col_x <= 0.72 and not re.search(r"=>|∴|\b202\d{5}\b", st) and sy < max_prn_y
                        )
                        if (
                            looks_like_printed_sub
                            or looks_like_standalone_printed_sub
                            or looks_like_printed_formula
                            or _MARK_LIKE_MARGIN_RE.search(st)
                        ):
                            keep = True

                if keep:
                    ban_margin_marks: Optional[float] = None
                    m_ban_check = _WORKSHEET_BANNER_RE.search(st)
                    if m_ban_check and _parse_banner_match(m_ban_check, 1)[2] is None:
                        for ox, _ow, oy, ot, _ol, _osp, _odet in col_items:
                            if ox >= 0.68 and abs(oy - sy) <= 0.025:
                                m_bm = _BANNER_MARGIN_MARK_RE.search(ot)
                                if m_bm:
                                    b_val = float(m_bm.group(1))
                                    if 1.0 <= b_val <= 30.0:
                                        ban_margin_marks = b_val
                                        break
                    ent_dict: dict[str, Any] = {
                        "pageIdx": p_idx,
                        "colId": col_id,
                        "colX": col_x,
                        "colW": col_w,
                        "y": sy,
                        "text": st,
                        "detachedBracket": detached,
                        "explicitMainQuestion": pg.get("explicitMainQuestion"),
                    }
                    if ban_margin_marks is not None:
                        ent_dict["bannerMarks"] = ban_margin_marks
                    entries.append(ent_dict)

    return entries, declared_max, preharvested_totals


def _is_false_main_candidate(
    num: int,
    rest: str,
    *,
    col_x: Optional[float],
    y: Optional[float],
    prev_main: int,
    is_punct: bool,
    has_explicit_q: bool,
    is_sequential_paper: bool,
) -> bool:
    if not (1 <= num <= 40):
        return True
    if _UNIT_OR_YEAR_AFTER_NUM_RE.match(rest or ""):
        return True
    if col_x is not None:
        limit_x = 0.23 if (is_punct or has_explicit_q) else 0.125
        if col_x > limit_x:
            return True
    if y is not None and not has_explicit_q and (y < 0.05 or y > 0.88):
        return True
    if has_explicit_q:
        return False
    if not is_punct:
        if rest and re.match(r"^[a-z]", rest.strip()):
            return True
        if prev_main == 0:
            return num != 1
        return not (prev_main + 1 <= num <= prev_main + 2)
    if is_sequential_paper and prev_main >= 1:
        if num <= prev_main or num > prev_main + 3:
            return True
    return False


def _parse_banner_match(m_ban: re.Match[str], fallback_item_no: int) -> tuple[str, Optional[str], Optional[float]]:
    raw_line = m_ban.string
    m_item = _BANNER_EXPLICIT_ITEM_RE.search(raw_line)
    explicit_item = (m_item.group(1) or m_item.group(2)) if m_item else ""
    item_no = str(int(explicit_item)) if explicit_item else str(fallback_item_no)
    m_qp = _BANNER_Q_PAST_RE.search(raw_line)
    q_past = m_qp.group(1) if m_qp else None
    m_bm = _BANNER_MARGIN_MARK_RE.search(raw_line)
    ban_m = float(m_bm.group(1)) if m_bm else None
    return item_no, (str(int(q_past)) if q_past else None), ban_m


def _apply_mark_conservation(
    filtered_questions: list[dict[str, Any]],
    *,
    printed_subq_marks: dict[str, float],
    shared_group_budgets: dict[str, float],
    main_totals: dict[str, float],
    declared_paper_max: Optional[float],
    board_guess: str,
) -> None:
    """Reconcile shared Roman sibling brackets and single missing marks using per-question footers and declared paper totals."""
    for main_q, tot in main_totals.items():
        children = [q for q in filtered_questions if main_question_prefix(q["questionNumber"]) == main_q]
        if not children:
            continue
        by_alpha: dict[str, list[dict[str, Any]]] = {}
        for q in children:
            m_r = _ROMAN_SUFFIX_RE.match(q["questionNumber"])
            if m_r:
                by_alpha.setdefault(m_r.group(1), []).append(q)
        for alpha_parent, sibs in by_alpha.items():
            if len(sibs) >= 2:
                sib_vals = [s["printedMarks"] for s in sibs if s["printedMarks"] is not None]
                if len(sib_vals) == 1 and any(s["printedMarks"] is None for s in sibs):
                    other_vals = [
                        float(q["printedMarks"] or 0.0)
                        for q in children
                        if q not in sibs and q["printedMarks"] is not None
                    ]
                    if abs(sum(other_vals) + sib_vals[0] - tot) <= 1e-6:
                        shared_group_budgets[normalize_question_key(alpha_parent)] = float(sib_vals[0])
                        for s in sibs:
                            s["printedMarks"] = None
                            printed_subq_marks.pop(normalize_question_key(s["questionNumber"]), None)

        known_sum = 0.0
        accounted_nks: set[str] = set()
        for parent_nk, g_budget in shared_group_budgets.items():
            group_kids = [q for q in children if normalize_question_key(q["questionNumber"]).startswith(parent_nk)]
            if group_kids:
                known_sum += g_budget
                for gk in group_kids:
                    accounted_nks.add(normalize_question_key(gk["questionNumber"]))
        unknown_kids: list[dict[str, Any]] = []
        for q in children:
            nk = normalize_question_key(q["questionNumber"])
            if nk in accounted_nks:
                continue
            if nk in printed_subq_marks:
                known_sum += printed_subq_marks[nk]
            else:
                unknown_kids.append(q)
        if len(unknown_kids) == 1:
            rem = round_half(tot - known_sum)
            if rem >= 0.5:
                u_q = unknown_kids[0]
                u_q["printedMarks"] = rem
                printed_subq_marks[normalize_question_key(u_q["questionNumber"])] = rem
        elif len(children) == 1 and children[0]["printedMarks"] is None and tot >= 0.5:
            children[0]["printedMarks"] = round_half(tot)
            printed_subq_marks[normalize_question_key(children[0]["questionNumber"])] = round_half(tot)

    # Rule A: Promote trailing shared Roman sibling bracket when per-question footer is missing
    by_main_no_footer: dict[str, list[dict[str, Any]]] = {}
    for q in filtered_questions:
        mq = main_question_prefix(q["questionNumber"])
        if mq not in main_totals:
            by_main_no_footer.setdefault(mq, []).append(q)
    for children in by_main_no_footer.values():
        by_alpha_nf: dict[str, list[dict[str, Any]]] = {}
        for q in children:
            m_r = _ROMAN_SUFFIX_RE.match(q["questionNumber"])
            if m_r:
                by_alpha_nf.setdefault(m_r.group(1), []).append(q)
        for alpha_parent, sibs in by_alpha_nf.items():
            alpha_nk = normalize_question_key(alpha_parent)
            if len(sibs) < 2 or alpha_nk in shared_group_budgets:
                continue
            last_m = sibs[-1]["printedMarks"]
            if last_m is None or float(last_m) < float(len(sibs)) or not all(s["printedMarks"] is None for s in sibs[:-1]):
                continue
            sib_nks = {normalize_question_key(s["questionNumber"]) for s in sibs}
            other_group_member_nks = {
                normalize_question_key(q["questionNumber"])
                for q in filtered_questions
                if any(
                    normalize_question_key(q["questionNumber"]) != p
                    and normalize_question_key(q["questionNumber"]).startswith(p)
                    for p in shared_group_budgets
                )
            }
            other_group_sum = sum(g_val for p_nk, g_val in shared_group_budgets.items() if p_nk != alpha_nk)
            paper_known_if_shared = (
                other_group_sum
                + sum(
                    val
                    for k, val in printed_subq_marks.items()
                    if k not in sib_nks and k not in other_group_member_nks
                )
                + float(last_m)
            )
            n_other_unknown = sum(
                1
                for q in filtered_questions
                if normalize_question_key(q["questionNumber"]) not in sib_nks
                and normalize_question_key(q["questionNumber"]) not in other_group_member_nks
                and normalize_question_key(q["questionNumber"]) not in printed_subq_marks
            )
            should_promote = False
            if declared_paper_max is not None:
                if paper_known_if_shared + 1.0 * n_other_unknown <= declared_paper_max + 1e-6 and (
                    board_guess == "edexcel_aqa"
                    or paper_known_if_shared + 1.0 * (len(sibs) - 1) + 1.0 * n_other_unknown > declared_paper_max - 0.5
                ):
                    should_promote = True
            elif board_guess == "edexcel_aqa":
                should_promote = True
            if should_promote:
                shared_group_budgets[alpha_nk] = float(last_m)
                for s in sibs:
                    s["printedMarks"] = None
                    printed_subq_marks.pop(normalize_question_key(s["questionNumber"]), None)

    # Rule B: Paper-wide single-missing-item deduction from declared paper max
    if declared_paper_max is not None and declared_paper_max >= 5.0:
        paper_known_sum = 0.0
        accounted_paper_nks: set[str] = set()
        for parent_nk, g_budget in shared_group_budgets.items():
            group_kids = [
                q
                for q in filtered_questions
                if normalize_question_key(q["questionNumber"]) != parent_nk
                and normalize_question_key(q["questionNumber"]).startswith(parent_nk)
            ]
            if group_kids:
                paper_known_sum += g_budget
                for gk in group_kids:
                    accounted_paper_nks.add(normalize_question_key(gk["questionNumber"]))
        paper_unknown_kids: list[dict[str, Any]] = []
        for q in filtered_questions:
            nk = normalize_question_key(q["questionNumber"])
            if nk in accounted_paper_nks:
                continue
            if nk in printed_subq_marks:
                paper_known_sum += printed_subq_marks[nk]
            else:
                paper_unknown_kids.append(q)
        if len(paper_unknown_kids) == 1:
            rem_paper = round_half(declared_paper_max - paper_known_sum)
            if 0.5 <= rem_paper <= 15.0:
                u_q = paper_unknown_kids[0]
                u_q["printedMarks"] = rem_paper
                printed_subq_marks[normalize_question_key(u_q["questionNumber"])] = rem_paper


def extract_paper_problem_context(
    question_paper_doc: Optional[ExtractedDocument],
    student_documents: Sequence[ExtractedDocument],
    *,
    spatial_pages: Optional[Sequence[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    Build structured problem text, question skeleton, `[k]` / `(k)` mark brackets, and total footers
    from `question_paper_doc` and/or printed spatial lines, obeying 1-up/2-up layout and mark conservation.
    """
    qp_text = (question_paper_doc.text if question_paper_doc else "").strip()
    sp_list = list(spatial_pages or [])
    student_raw_text = "\n\n".join(doc.text for doc in student_documents if doc.text.strip()).strip()

    declared_paper_max = extract_declared_paper_max_marks(
        mark_scheme_text="",
        question_paper_text=qp_text,
        student_text=student_raw_text if not qp_text else "",
        spatial_pages=sp_list or None,
    )

    main_totals: dict[str, float] = {}
    ordered_entries: list[dict[str, Any]] = []
    has_spatial = bool(sp_list)

    if sp_list:
        ordered_entries, sp_declared, pre_totals = _extract_ordered_printed_entries(sp_list)
        if sp_declared is not None and declared_paper_max is None:
            declared_paper_max = sp_declared
        main_totals.update(pre_totals)
    else:
        src_text = qp_text or student_raw_text
        for ln in src_text.splitlines():
            t = re.sub(r"\s+", " ", ln).strip()
            if not t:
                continue
            m_pap = _DECLARED_TOTAL_PAPER_RE.search(t)
            if m_pap and declared_paper_max is None:
                val_s = next((g for g in m_pap.groups() if g), "")
                if val_s and 5.0 <= float(val_s) <= 300.0:
                    declared_paper_max = float(val_s)
            ordered_entries.append(
                {
                    "pageIdx": 0,
                    "colId": 0,
                    "colX": None,
                    "colW": None,
                    "y": None,
                    "text": t,
                    "detachedBracket": False,
                    "explicitMainQuestion": None,
                }
            )

    banner_q_nums: list[str] = []
    for idx_b, ent in enumerate(ordered_entries, start=1):
        m_ban = _WORKSHEET_BANNER_RE.search(ent["text"])
        if m_ban:
            _, q_past, _ = _parse_banner_match(m_ban, idx_b)
            if q_past:
                banner_q_nums.append(q_past)
    use_sequential_item_ids = len(banner_q_nums) != len(set(banner_q_nums))
    is_mixed_worksheet = any(_WORKSHEET_BANNER_RE.search(ent["text"]) for ent in ordered_entries)

    parsed_questions: list[dict[str, Any]] = []
    banner_mark_hints: dict[str, float] = {}
    main_past_ref: dict[str, str] = {}
    current_main = ""
    current_alpha = ""
    current_roman = ""
    roman_outer = False
    prev_main_int = 0
    last_q_idx = -1
    seen_item_counter = 0
    printed_prompt_lines: list[str] = []
    alpha_a_origin: dict[str, tuple[int, int]] = {}
    active_banner_state: Optional[dict[str, Any]] = None

    for ent in ordered_entries:
        ln = ent["text"]
        col_x = ent["colX"]
        col_w = ent["colW"]
        y_pos = ent["y"]
        is_detached = bool(ent.get("detachedBracket"))

        m_tot = _MAIN_TOTAL_FOOTER_RE.search(ln)
        if m_tot:
            if m_tot.group(1) and m_tot.group(2):
                main_totals[str(int(m_tot.group(1)))] = float(m_tot.group(2))
            elif (m_tot.group(3) or m_tot.group(4)) and current_main:
                main_totals.setdefault(current_main, float(m_tot.group(3) or m_tot.group(4)))
            continue

        m_decl = _DECLARED_TOTAL_PAPER_RE.search(ln)
        if m_decl:
            val_s = next((g for g in m_decl.groups() if g), "")
            if val_s and declared_paper_max is None and 5.0 <= float(val_s) <= 300.0:
                declared_paper_max = float(val_s)
            continue

        m_ban = _WORKSHEET_BANNER_RE.search(ln)
        if m_ban:
            seen_item_counter += 1
            item_no, q_past, ban_marks = _parse_banner_match(m_ban, seen_item_counter)
            has_explicit_item = bool(_BANNER_EXPLICIT_ITEM_RE.search(ln))
            if ban_marks is None and ent.get("bannerMarks") is not None:
                ban_marks = float(ent["bannerMarks"])
            if has_explicit_item:
                target_main = str(int(item_no))
            else:
                target_main = str(int(item_no)) if (use_sequential_item_ids or not q_past) else str(int(q_past))
            current_main = target_main
            current_alpha = ""
            current_roman = ""
            roman_outer = False
            prev_main_int = int(target_main)
            ent_pidx_b = int(ent.get("pageIdx", 0))
            active_banner_state = {
                "pageIdx": ent_pidx_b,
                "y": float(y_pos or 0.0),
                "qPast": q_past,
                "main": current_main,
            }
            if q_past:
                main_past_ref[current_main] = f"Past Paper Q{int(q_past)}"
            if ban_marks and 1.0 <= ban_marks <= 30.0:
                banner_mark_hints[current_main] = ban_marks
            # Create a parent placeholder entry so un-subdivided items (e.g. 'Item 12 [7]') retain full stem & marks
            # (and automatically drop out via `has_child` when `(a), (b)` sub-parts follow).
            parent_idx = next((i for i, pq in enumerate(parsed_questions) if pq["questionNumber"] == current_main), None)
            if parent_idx is None:
                past_hdr = f"[Past Paper Q{int(q_past)}]" if q_past else ""
                parsed_questions.append(
                    {
                        "questionNumber": current_main,
                        "stem": past_hdr,
                        "printedMarks": None,
                        "pageIdxs": [ent_pidx_b],
                    }
                )
                last_q_idx = len(parsed_questions) - 1
            else:
                last_q_idx = parent_idx
            printed_prompt_lines.append(f"[Item {item_no} -> Question {current_main}] {ln}")
            continue

        if _COVER_OR_BOILERPLATE_RE.match(ln):
            continue

        printed_prompt_lines.append(ln)
        stem_clean, marks_here = _strip_trailing_mark_bracket(ln, has_spatial=has_spatial, col_x=col_x, col_w=col_w)
        if not stem_clean and marks_here is not None:
            # Handle detached right-margin `[k]` sitting beside a new sub-part line `(b) ... | [4]` when `(a)` above still has None
            if is_detached and last_q_idx >= 1 and parsed_questions[last_q_idx]["printedMarks"] is None:
                prev_q = parsed_questions[last_q_idx - 1]
                cur_q = parsed_questions[last_q_idx]
                if (
                    "(" in prev_q["questionNumber"]
                    and prev_q["printedMarks"] is None
                    and main_question_prefix(prev_q["questionNumber"]) == main_question_prefix(cur_q["questionNumber"])
                ):
                    prev_q["printedMarks"] = marks_here
                    continue
            if last_q_idx >= 0 and parsed_questions[last_q_idx]["printedMarks"] is None:
                parsed_questions[last_q_idx]["printedMarks"] = marks_here
            continue

        q_id = ""
        rest_after = stem_clean
        is_explicit_q_kw = bool(re.match(r"^\s*Q(?:uestion)?\s*[1-9]", stem_clean, re.IGNORECASE))
        m_pmain = _PUNCT_MAIN_Q_HEAD_RE.match(stem_clean) if not _SCORE_OR_PAGE_FRACTION_PREFIX_RE.match(stem_clean) else None
        m_bmain = (
            _BARE_MAIN_Q_HEAD_RE.match(stem_clean)
            if (m_pmain is None and not _MATH_EXPR_LEADING_DIGIT_RE.match(stem_clean) and not _SCORE_OR_PAGE_FRACTION_PREFIX_RE.match(stem_clean))
            else None
        )

        matched_main = False
        ent_pidx_cur = int(ent.get("pageIdx", 0))
        in_banner_echo_zone = bool(
            active_banner_state is not None
            and active_banner_state["pageIdx"] == ent_pidx_cur
            and not is_explicit_q_kw
            and (
                (y_pos is not None and 0.0 <= float(y_pos) - float(active_banner_state["y"]) <= 0.085)
                or (y_pos is None and active_banner_state.get("qPast") is not None)
            )
            and current_alpha == ""
            and current_roman == ""
        )
        if m_pmain and not in_banner_echo_zone:
            cand = int(m_pmain.group(1) or m_pmain.group(2))
            cand_rest = (m_pmain.group(3) or "").strip()
            if not _is_false_main_candidate(
                cand,
                cand_rest,
                col_x=col_x,
                y=y_pos,
                prev_main=prev_main_int,
                is_punct=True,
                has_explicit_q=is_explicit_q_kw,
                is_sequential_paper=not is_mixed_worksheet,
            ):
                matched_main = True
                current_main = str(cand)
                current_alpha = ""
                current_roman = ""
                roman_outer = False
                prev_main_int = cand
                rest_after = cand_rest
        elif m_bmain and not in_banner_echo_zone:
            cand = int(m_bmain.group(1))
            cand_rest = (m_bmain.group(2) or "").strip()
            if not _is_false_main_candidate(
                cand,
                cand_rest,
                col_x=col_x,
                y=y_pos,
                prev_main=prev_main_int,
                is_punct=False,
                has_explicit_q=False,
                is_sequential_paper=not is_mixed_worksheet,
            ):
                matched_main = True
                current_main = str(cand)
                current_alpha = ""
                current_roman = ""
                roman_outer = False
                prev_main_int = cand
                rest_after = cand_rest

        if matched_main:
            m_ra = _INLINE_ROMAN_ALPHA_RE.match(rest_after)
            m_sr = None if m_ra else _INLINE_SUB_ROMAN_RE.match(rest_after)
            if m_ra:
                roman_outer = True
                current_roman = (m_ra.group(1) or m_ra.group(3)).upper()
                current_alpha = (m_ra.group(2) or m_ra.group(4)).upper()
                rest_after = m_ra.group(5).strip()
                q_id = _canon_q(current_main, current_alpha, current_roman, roman_outer=True)
            elif m_sr:
                roman_outer = False
                current_alpha = (m_sr.group(1) or m_sr.group(3)).upper()
                current_roman = (m_sr.group(2) or m_sr.group(4)).upper()
                rest_after = m_sr.group(5).strip()
                q_id = _canon_q(current_main, current_alpha, current_roman)
            else:
                m_sa = _ALPHA_SUB_RE.match(rest_after)
                if m_sa:
                    roman_outer = False
                    current_alpha = (m_sa.group(1) or m_sa.group(2)).upper()
                    current_roman = ""
                    rest_after = m_sa.group(3).strip()
                    q_id = _canon_q(current_main, current_alpha)
                else:
                    m_srom = _ROMAN_SUB_RE.match(rest_after)
                    if m_srom:
                        roman_outer = True
                        current_roman = (m_srom.group(1) or m_srom.group(2)).upper()
                        current_alpha = ""
                        rest_after = m_srom.group(3).strip()
                        q_id = _canon_q(current_main, "", current_roman, roman_outer=True)
                    else:
                        q_id = _canon_q(current_main)
            stem_clean = rest_after
        else:
            allow_sub = (not has_spatial) or (col_x is None) or (col_x <= 0.27)
            if allow_sub:
                def _ensure_main_started() -> None:
                    nonlocal current_main, prev_main_int
                    if not current_main:
                        init_m = str(ent.get("explicitMainQuestion") or "1")
                        current_main = init_m
                        prev_main_int = int(init_m) if init_m.isdigit() else 1

                m_ra = _INLINE_ROMAN_ALPHA_RE.match(stem_clean)
                m_sr = None if m_ra else _INLINE_SUB_ROMAN_RE.match(stem_clean)
                if m_ra:
                    _ensure_main_started()
                    roman_outer = True
                    current_roman = (m_ra.group(1) or m_ra.group(3)).upper()
                    current_alpha = (m_ra.group(2) or m_ra.group(4)).upper()
                    stem_clean = m_ra.group(5).strip()
                    q_id = _canon_q(current_main, current_alpha, current_roman, roman_outer=True)
                elif m_sr:
                    _ensure_main_started()
                    roman_outer = False
                    current_alpha = (m_sr.group(1) or m_sr.group(3)).upper()
                    current_roman = (m_sr.group(2) or m_sr.group(4)).upper()
                    stem_clean = m_sr.group(5).strip()
                    q_id = _canon_q(current_main, current_alpha, current_roman)
                else:
                    m_a = _ALPHA_SUB_RE.match(stem_clean)
                    if m_a:
                        _ensure_main_started()
                        cand_a = (m_a.group(1) or m_a.group(2)).upper()
                        cur_page_col = (int(ent.get("pageIdx", 0)), int(ent.get("colId", 0)))
                        if (
                            cand_a == "A"
                            and not (roman_outer and current_roman)
                            and current_main in alpha_a_origin
                            and alpha_a_origin[current_main] != cur_page_col
                        ):
                            prev_main_int = (int(current_main) if current_main.isdigit() else prev_main_int) + 1
                            current_main = str(prev_main_int)
                            current_alpha = ""
                            current_roman = ""
                            roman_outer = False
                        stem_clean = m_a.group(3).strip()
                        current_alpha = cand_a
                        if roman_outer and current_roman:
                            q_id = _canon_q(current_main, current_alpha, current_roman, roman_outer=True)
                        else:
                            current_roman = ""
                            if cand_a == "A":
                                alpha_a_origin.setdefault(current_main, cur_page_col)
                            q_id = _canon_q(current_main, current_alpha)
                    else:
                        m_rom = _ROMAN_SUB_RE.match(stem_clean)
                        if m_rom:
                            _ensure_main_started()
                            rom = (m_rom.group(1) or m_rom.group(2)).upper()
                            stem_clean = m_rom.group(3).strip()
                            if roman_outer or not current_alpha:
                                roman_outer = True
                                current_roman = rom
                                current_alpha = ""
                                q_id = _canon_q(current_main, "", current_roman, roman_outer=True)
                            else:
                                current_roman = rom
                                q_id = _canon_q(current_main, current_alpha, rom)

        ent_pidx = int(ent.get("pageIdx", 0))
        if q_id:
            if active_banner_state is not None and active_banner_state["pageIdx"] == ent_pidx and ("(" in q_id):
                active_banner_state = None
            if "(A)" in q_id and not roman_outer:
                alpha_a_origin.setdefault(current_main, (ent_pidx, int(ent.get("colId", 0))))
            past_note = main_past_ref.get(current_main, "")
            full_stem = f"[{past_note}] {stem_clean}".strip() if (past_note and stem_clean) else stem_clean
            existing_idx = next((i for i, pq in enumerate(parsed_questions) if pq["questionNumber"] == q_id), None)
            if existing_idx is not None:
                if stem_clean:
                    parsed_questions[existing_idx]["stem"] = f"{parsed_questions[existing_idx]['stem']} {stem_clean}".strip()
                if marks_here is not None and parsed_questions[existing_idx]["printedMarks"] is None:
                    parsed_questions[existing_idx]["printedMarks"] = marks_here
                p_list = parsed_questions[existing_idx].setdefault("pageIdxs", [])
                if ent_pidx not in p_list:
                    p_list.append(ent_pidx)
                last_q_idx = existing_idx
            else:
                parsed_questions.append(
                    {
                        "questionNumber": q_id,
                        "stem": full_stem,
                        "printedMarks": marks_here,
                        "pageIdxs": [ent_pidx],
                    }
                )
                last_q_idx = len(parsed_questions) - 1
        elif last_q_idx >= 0:
            if stem_clean and not stem_clean.lower().startswith("student "):
                parsed_questions[last_q_idx]["stem"] = f"{parsed_questions[last_q_idx]['stem']} {stem_clean}".strip()
            if marks_here is not None and parsed_questions[last_q_idx]["printedMarks"] is None:
                parsed_questions[last_q_idx]["printedMarks"] = marks_here
            p_list = parsed_questions[last_q_idx].setdefault("pageIdxs", [])
            if ent_pidx not in p_list:
                p_list.append(ent_pidx)

    for mq, bm in banner_mark_hints.items():
        main_totals.setdefault(mq, bm)

    all_q_nums = [q["questionNumber"] for q in parsed_questions]
    filtered_questions: list[dict[str, Any]] = []
    shared_group_budgets: dict[str, float] = {}
    for q in parsed_questions:
        qn = q["questionNumber"]
        has_child = any(other != qn and other.startswith(f"{qn}(") for other in all_q_nums)
        if has_child:
            if q["printedMarks"] is not None:
                shared_group_budgets[normalize_question_key(qn)] = float(q["printedMarks"])
            continue
        filtered_questions.append(q)

    printed_subq_marks: dict[str, float] = {}
    for q in filtered_questions:
        if q["printedMarks"] is not None:
            printed_subq_marks[normalize_question_key(q["questionNumber"])] = float(q["printedMarks"])

    board_guess = detect_paper_exam_board(qp_text or "\n".join(printed_prompt_lines) or student_raw_text)
    _apply_mark_conservation(
        filtered_questions,
        printed_subq_marks=printed_subq_marks,
        shared_group_budgets=shared_group_budgets,
        main_totals=main_totals,
        declared_paper_max=declared_paper_max,
        board_guess=board_guess,
    )

    if qp_text:
        primary_problem_text = qp_text[:32000]
    elif printed_prompt_lines:
        primary_problem_text = "\n".join(printed_prompt_lines)[:32000]
    else:
        primary_problem_text = student_raw_text[:32000]

    return {
        "problemText": primary_problem_text,
        "hasQuestionPaper": bool(qp_text),
        "parsedQuestions": filtered_questions,
        "printedSubqMarks": printed_subq_marks,
        "sharedGroupBudgets": shared_group_budgets,
        "mainTotals": main_totals,
        "declaredPaperMax": declared_paper_max,
        "spatialPages": sp_list,
        "studentRawText": student_raw_text[:20000],
    }
