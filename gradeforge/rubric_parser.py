# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import re
from typing import Any, Optional, Sequence
from .mark_budget import (
    extract_declared_paper_max_marks,
    extract_prose_mark_cap,
    is_exam_cover_preamble_rubric_item,
    reconcile_roman_subpart_mark_hierarchy,
)
from .schemas import RubricItem
from .rubric_patterns import (
    BARE_QUESTION_WITH_MARKS_RE,
    MARK_RE,
    NON_QUESTION_START_WORDS,
    QUESTION_RE,
    _ALT_IN_Q_CELL_RE,
    _ALT_SCHEME_LINE_RE,
    _AP_SUBPART_TOTAL_LINE_RE,
    _CN_CUM_LEADER_SCORE_RE,
    _CN_PER_ITEM_MARKS_RE,
    _CN_SECTION_BANNER_RE,
    _COMBINED_ROMAN_SUB_RE,
    _CONT_Q_CELL_RE,
    _EDEXCEL_SUBPART_TOTAL_RE,
    _GENERAL_MS_PREAMBLE_HEADER_RE,
    _INLINE_MCQ_PAIR_RE,
    _LOR_BAND_OR_AO_LINE_RE,
    _LOR_BAND_TOP_MARK_RE,
    _MAIN_QUESTION_TOTAL_LINE_RE,
    _NAMED_ANALYTIC_CRITERION_LINE_RE,
    _NOTES_HEADER_RE,
    _PIPE_MARK_CODE_CELL_RE,
    _PIPE_SUBPART_MARKS_TAIL_RE,
    _PIPE_TOTAL_MARKS_TAIL_RE,
    _PRIMARY_WAY1_TAG_RE,
    _cn_numeral_to_str,
    _is_algebraic_false_question_token,
    _is_binary_table_data_row,
    _is_boilerplate_line,
    _is_extraction_heading,
    _round_half,
    _sum_primary_mark_codes,
    keywords,
)


def _preprocess_universal_exam_structures(text: str) -> str:
    """
    Normalize compact single-line MCQ keys, Chinese Gaokao horizontal '题号/答案' grids,
    section-level '每小题N分' defaults, '部分小题提示解析' solution notes, and right-margin
    cumulative dotted-leader scores ('…… 1 分', '…… 3 分', '…… 5 分') into exact incremental rubric lines.
    """
    raw_lines = (text or "").splitlines()
    out_lines: list[str] = []
    section_item_marks: Optional[float] = None
    in_cn_explanation_supplement = False
    pending_q_row: list[str] = []
    in_cn_free_response = False
    current_fr_main = ""
    prev_cum_pts = 0.0
    sub_start_cum_pts = 0.0
    in_fr_sub = False

    idx = 0
    while idx < len(raw_lines):
        raw_ln = raw_lines[idx]
        s = raw_ln.strip()
        if not s:
            out_lines.append(raw_ln)
            idx += 1
            continue

        if re.match(r"^\s*(?:部分)?(?:小题|选择题|填空题)?(?:提示)?解析\s*[：:]?\s*$", s):
            in_cn_explanation_supplement = True
            out_lines.append("Notes:")
            idx += 1
            continue

        if _CN_SECTION_BANNER_RE.match(s):
            in_cn_explanation_supplement = False
            pending_q_row = []
            m_per = _CN_PER_ITEM_MARKS_RE.search(s)
            section_item_marks = float(m_per.group(1)) if m_per else None
            in_cn_free_response = bool("解答题" in s or "计算题" in s or "综合题" in s)
            current_fr_main = ""
            prev_cum_pts = 0.0
            sub_start_cum_pts = 0.0
            in_fr_sub = False
            idx += 1
            continue

        if in_cn_explanation_supplement:
            out_lines.append(raw_ln)
            idx += 1
            continue

        s_no_pipe = re.sub(r"\|+", " ", s).strip()
        if re.match(r"^题\s*号\b", s_no_pipe):
            nums = re.findall(r"[1-9][0-9]?", s_no_pipe)
            if nums:
                pending_q_row = nums
                idx += 1
                continue
        if pending_q_row and re.match(r"^答\s*案\b", s_no_pipe):
            ans_tail = re.sub(r"^答\s*案\s*[:：]?\s*", "", s_no_pipe).strip()
            opts = re.findall(r"[A-F]{1,4}", ans_tail)
            if len(opts) == len(pending_q_row):
                m_val = section_item_marks if section_item_marks is not None else 1.0
                for qn_s, opt_s in zip(pending_q_row, opts):
                    out_lines.append(f"{qn_s}: Correct option {opt_s.upper()} [{m_val:g} marks]")
                pending_q_row = []
                idx += 1
                continue
            pending_q_row = []

        if not _is_table_header_row(s):
            chunks = [c.strip() for c in re.split(r"(?:\s*[,;|]\s*|\s{2,})", s) if c.strip()]
            if len(chunks) < 3:
                punct_pairs = re.findall(r"(?:q\.?\s*)?([1-9][0-9]?)\s*[:.)、．]\s*\(?([A-E]{1,4})\)?(?=\s|$)", s, flags=re.I)
                if len(punct_pairs) >= 3 and len(re.sub(r"[\s().:、．qQ]", "", s)) == sum(len(q) + len(o) for q, o in punct_pairs):
                    nums = [int(q) for q, _ in punct_pairs]
                    if all(nums[i + 1] > nums[i] for i in range(len(nums) - 1)):
                        m_val = section_item_marks if section_item_marks is not None else 1.0
                        for q, opt in punct_pairs:
                            out_lines.append(f"{q}: Correct option {opt.upper()} [{m_val:g} marks]")
                        idx += 1
                        continue
            else:
                parsed_pairs: list[tuple[int, str]] = []
                valid_all = True
                for ch in chunks:
                    m_p = _INLINE_MCQ_PAIR_RE.match(ch)
                    if not m_p:
                        valid_all = False
                        break
                    parsed_pairs.append((int(m_p.group(1)), m_p.group(2).upper()))
                if valid_all and len(parsed_pairs) >= 3 and all(
                    parsed_pairs[i + 1][0] > parsed_pairs[i][0] for i in range(len(parsed_pairs) - 1)
                ):
                    m_val = section_item_marks if section_item_marks is not None else 1.0
                    for q_num, opt in parsed_pairs:
                        out_lines.append(f"{q_num}: Correct option {opt} [{m_val:g} marks]")
                    idx += 1
                    continue

        if section_item_marks is not None and not in_cn_free_response:
            m_fill = re.match(r"^([1-9][0-9]?)\s*[.．、]\s*(.+)$", s)
            if m_fill and _extract_marks(s) is None and "分" not in s:
                out_lines.append(f"{m_fill.group(1)}. {m_fill.group(2)} [{section_item_marks:g} marks]")
                idx += 1
                continue

        m_fr_q = re.match(r"^(?:第\s*)?([1-9][0-9]?)\s*(?:题\s*)?[.．、:：]\s*(?:解|解析|证明|答)?\s*[：:]?\s*(.*)$", s)
        if m_fr_q and (in_cn_free_response or "解析" in s or "解：" in s):
            if in_fr_sub and prev_cum_pts > sub_start_cum_pts:
                sub_tot = prev_cum_pts - sub_start_cum_pts
                out_lines.append(f"({sub_tot:g})")
            elif current_fr_main and not in_fr_sub and prev_cum_pts > 0:
                out_lines.append(f"Total {prev_cum_pts:g}")
            in_cn_free_response = True
            current_fr_main = m_fr_q.group(1)
            prev_cum_pts = 0.0
            sub_start_cum_pts = 0.0
            in_fr_sub = False

        if current_fr_main:
            m_cn_sub = re.match(r"^[（(]([1-9])[)）]\s*(.*)$", s)
            if m_cn_sub:
                if in_fr_sub and prev_cum_pts > sub_start_cum_pts:
                    sub_tot = prev_cum_pts - sub_start_cum_pts
                    out_lines.append(f"({sub_tot:g})")
                sub_start_cum_pts = prev_cum_pts
                in_fr_sub = True
                s_rewritten = f"({m_cn_sub.group(1)}) {m_cn_sub.group(2)}"
                m_cum = _CN_CUM_LEADER_SCORE_RE.search(s_rewritten)
                if m_cum:
                    cum_val = float(m_cum.group(1))
                    if cum_val > prev_cum_pts:
                        delta = cum_val - prev_cum_pts
                        prev_cum_pts = cum_val
                        s_rewritten = _CN_CUM_LEADER_SCORE_RE.sub(f" [+{delta:g}分]", s_rewritten)
                out_lines.append(s_rewritten)
                idx += 1
                continue

            m_cum = _CN_CUM_LEADER_SCORE_RE.search(s)
            if m_cum:
                cum_val = float(m_cum.group(1))
                if cum_val > prev_cum_pts:
                    delta = cum_val - prev_cum_pts
                    prev_cum_pts = cum_val
                    s_step = _CN_CUM_LEADER_SCORE_RE.sub(f" [+{delta:g}分]", s)
                    out_lines.append(s_step)
                    idx += 1
                    continue

        out_lines.append(raw_ln)
        idx += 1

    if current_fr_main and in_fr_sub and prev_cum_pts > sub_start_cum_pts:
        sub_tot = prev_cum_pts - sub_start_cum_pts
        out_lines.append(f"({sub_tot:g})")
    elif current_fr_main and not in_fr_sub and prev_cum_pts > 0:
        out_lines.append(f"Total {prev_cum_pts:g}")

    return "\n".join(out_lines)


def _expand_inline_mcq_key_lines(text: str) -> str:
    return _preprocess_universal_exam_structures(text)


def _is_valid_analytic_criterion_title(title: str) -> bool:
    t = (title or "").strip()
    if not t or len(t) > 40 or len(t) < 2:
        return False
    if any(ch in t for ch in ("=", "\\", "^", "+", ";", "<", ">")):
        return False
    words = t.split()
    if len(words) > 6:
        return False
    low = t.lower()
    bad_starts = (
        "alternative", "alt ", "way ", "method ", "note", "notes", "total", "award", "accept",
        "allow", "condone", "ignore", "reject", "do not", "level ", "band ", "markband",
        "either", "or ", "then", "scoring", "general", "example", "typical",
    )
    if low in NON_QUESTION_START_WORDS or any(low.startswith(bs) for bs in bad_starts):
        return False
    return True


def _match_rubric_question(line: str, *, allow_named_criterion: bool = False) -> Optional[tuple[str, str]]:
    if _is_binary_table_data_row(line):
        return None
    if _CN_SECTION_BANNER_RE.match(line):
        return None
    comb_m = _COMBINED_ROMAN_SUB_RE.match(line)
    if comb_m:
        base_q = comb_m.group(1).strip().replace(" ", "")
        if base_q.startswith("(") and base_q.endswith(")"):
            base_q = base_q[1:-1]
        rem = comb_m.group(2) or ""
        return base_q.upper(), f"(parts (i)+(ii)) {rem}".strip()
    question_match = QUESTION_RE.match(line)
    if question_match:
        g_groups = question_match.groups()
        raw_question = next((g for g in g_groups[:-1] if g), "")
        remainder = g_groups[-1] if g_groups[-1] is not None else line
        cleaned_question = raw_question.strip().replace(" ", "").replace("（", "(").replace("）", ")")
        cleaned_question = re.sub(r"[.．、:]+(?=\()", "", cleaned_question)
        cleaned_question = _cn_numeral_to_str(cleaned_question)
        m_dot_sub = re.fullmatch(r"([1-9][0-9]?)\.([1-9][0-9]?)", cleaned_question)
        if m_dot_sub:
            cleaned_question = f"{m_dot_sub.group(1)}({m_dot_sub.group(2)})"
        if cleaned_question.startswith("(") and cleaned_question.endswith(")") and ")(" not in cleaned_question:
            inner_tok = cleaned_question[1:-1]
            if re.fullmatch(r"[1-9]", inner_tok):
                cleaned_question = f"({inner_tok})"
            else:
                cleaned_question = inner_tok
        if question_match.group(2):
            pref_m = re.match(r"^\s*(criterion|criteria|row|dimension|part|section)\b", line, re.IGNORECASE)
            if pref_m and pref_m.group(1).lower() in {"criterion", "criteria", "row", "dimension"}:
                label_word = "Row" if pref_m.group(1).lower() == "row" else "Criterion"
                return f"{label_word} {cleaned_question.upper()}", remainder or line
        if cleaned_question:
            return cleaned_question.upper(), remainder
    bare_match = BARE_QUESTION_WITH_MARKS_RE.match(line)
    if bare_match and (_extract_marks(line) is not None or _extract_percentage_weight(line) is not None):
        candidate_num = bare_match.group(1)
        remainder = bare_match.group(2)
        first_word = remainder.split(None, 1)[0].strip(".,:;()").lower()
        if first_word not in NON_QUESTION_START_WORDS:
            return candidate_num.upper(), remainder
    if allow_named_criterion:
        crit_m = _NAMED_ANALYTIC_CRITERION_LINE_RE.match(line)
        if crit_m and _is_valid_analytic_criterion_title(crit_m.group(1)):
            title_clean = re.sub(r"\s+", " ", crit_m.group(1)).strip()
            rem_clean = (crit_m.group(4) or title_clean).strip()
            return title_clean, rem_clean
    return None


_MARKS_HEADER_CELL_WORDS = {
    "marks", "mark", "points", "pts", "point", "score", "max", "max points",
    "max marks", "max score", "weight", "weighting", "scoring", "分值", "分数", "满分", "权重",
}


_ANALYTIC_FIRST_COL_WORDS = {
    "criterion", "criteria", "dimension", "category", "rubric", "component", "aspect",
    "reporting category", "scoring criteria", "评分项", "评分维度", "评分标准", "项目", "维度",
}


def _parse_table_header_metadata(line: str) -> Optional[dict[str, Any]]:
    if "|" not in line:
        return None
    stripped = line.strip()
    if re.fullmatch(r"[\s|:\-]+", stripped) and "-" in stripped:
        return {"isSeparator": True, "marksColIdx": None, "isAnalytic": False}
    outer_pipes = bool(stripped.startswith("|") and stripped.endswith("|"))
    raw_cells = _split_pipe_table_cells(line, outer_pipes)
    norm_cells = [
        re.sub(r"[;:\s]+", " ", re.sub(r"[*_`#]+", "", c)).strip().lower()
        for c in raw_cells
    ]
    ne_cells = [c for c in norm_cells if c]
    if not ne_cells:
        return {"isSeparator": True, "marksColIdx": None, "isAnalytic": False}
    header_words = {
        "question", "question number", "question no", "question no.", "q. no.", "q no", "q",
        "problem", "exercise", "task", "item", "part", "section",
        "answer", "answers", "model solution", "typical solution", "marking instructions",
        "marks", "mark", "points", "pts", "score", "max", "max points", "weight", "scoring",
        "scheme", "mark scheme", "guidance", "additional guidance", "decision rules",
        "descriptor", "description", "criteria", "criterion", "dimension", "category",
        "notes", "ao", "total",
        "题号", "题目", "答案", "参考答案", "评分标准", "评分维度", "评分项", "分值", "分数", "满分", "说明",
    }
    first_col_words = {
        "question", "question number", "question no", "question no.", "q. no.", "q no",
        "q", "item", "part", "no", "no.", "problem", "exercise", "task", "section",
        "model solution", "题号", "题目",
        *_ANALYTIC_FIRST_COL_WORDS,
    }
    if len(ne_cells) >= 3 and all((len(c) == 1 and c.isalpha()) or c in {"working space", "output", "out"} for c in ne_cells):
        return {"isSeparator": True, "marksColIdx": None, "isAnalytic": False}
    if ne_cells[0] in first_col_words and sum(1 for c in ne_cells if c in header_words) >= 2:
        marks_idx: Optional[int] = None
        last_nonempty_hdr_idx = max((i for i, v in enumerate(norm_cells) if v), default=0)
        for idx_c, c_val in enumerate(norm_cells):
            if c_val in _MARKS_HEADER_CELL_WORDS:
                # Only pin a middle column index (e.g. AQA 'Marks' before 'Typical Solution'); when Marks/Scoring is already the final header column, always read the row's final column
                marks_idx = idx_c if idx_c < last_nonempty_hdr_idx else None
                break
        return {
            "isSeparator": False,
            "marksColIdx": marks_idx,
            "isAnalytic": ne_cells[0] in _ANALYTIC_FIRST_COL_WORDS,
            "numCols": len(raw_cells),
        }
    return None


def _is_table_header_row(line: str) -> bool:
    return _parse_table_header_metadata(line) is not None


def _is_answer_content_table_header(raw_line: str) -> bool:
    """Detect embedded answer-content table headers (Trace Table, Data Table, Accounting Ledger) inside a question."""
    if "|" not in raw_line or _is_table_header_row(raw_line):
        return False
    stripped = raw_line.strip().strip("|").strip()
    cells = [re.sub(r"[*_`#]+", "", c).strip() for c in stripped.split("|")]
    ne_cells = [c for c in cells if c]
    if len(ne_cells) < 2 or _extract_marks(raw_line) is not None:
        return False
    rubric_hdr_vocab = {
        "question", "question number", "question no", "question no.", "scheme",
        "mark scheme", "notes", "marks", "mark", "guidance", "additional guidance",
    }
    if any(c.lower() in rubric_hdr_vocab for c in ne_cells):
        return False
    # Never classify a mark-scheme criteria row ending in M1/A1/B1/etc. as an embedded data-table header
    if any(_PIPE_MARK_CODE_CELL_RE.fullmatch(c) for c in ne_cells):
        return False
    if any(len(c) > 22 or "=" in c or "=>" in c or "^" in c or ";" in c for c in ne_cells):
        return False
    first_low = ne_cells[0].lower()
    if re.match(r"^(?:q(?:uestion)?\.?\s*)?[1-9]|\([a-h]\)", first_low, re.I):
        return False
    col_names = {
        "pass", "step", "row", "time", "input", "variable", "var", "account", "stage",
        "item", "symbol", "count", "total", "output", "out", "index",
        "x", "y", "z", "p", "q", "r", "a", "b", "c", "d", "debit", "credit", "date",
    }
    first_tok = re.split(r"[\s/(]+", first_low)[0]
    if first_tok in col_names and re.fullmatch(r"[A-Za-z][A-Za-z0-9_()\s/%-]{0,16}", ne_cells[0]):
        return True
    return len(ne_cells) >= 3 and all(len(c) <= 18 for c in ne_cells) and not any("." in c for c in ne_cells)


def _split_pipe_table_cells(raw_line: str, outer_pipes: Optional[bool] = None) -> list[str]:
    """Split a pipe-delimited table row while strictly preserving an empty Column 0 ('Question Number')."""
    raw_no_nl = (raw_line or "").rstrip("\r\n")
    s_trim = raw_no_nl.strip()
    use_outer = (
        outer_pipes
        if outer_pipes is not None
        else (
            not raw_no_nl.startswith(" |")
            and s_trim.startswith("|")
            and s_trim.endswith("|")
            and s_trim.count("|") >= 2
        )
    )
    if use_outer and s_trim.startswith("|") and s_trim.endswith("|"):
        return [c.strip() for c in s_trim[1:-1].split("|")]
    return [c.strip() for c in raw_no_nl.split("|")]


def _is_numeric_or_trace_table_data_row(raw_line: str, current: Optional[dict[str, object]]) -> bool:
    """Detect multi-column trace/data table rows like '1 | 0 | 5 | \"Start\"' inside a question with header marks."""
    if current is None or not current.get("explicitHeaderMarks") or "|" not in raw_line:
        return False
    if re.match(r"^\s*(?:q(?:uestion)?\b|\d+\s*\([a-h]\))", raw_line, re.I):
        return False
    cells = [re.sub(r"[*_`]+", "", c).strip() for c in raw_line.strip().strip("|").split("|") if c.strip()]
    if len(cells) < 3 or not re.fullmatch(r"[0-9]{1,2}", cells[0]):
        return False
    val_cells = sum(
        1
        for c in cells[1:]
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?|[01TFtf]|'[^']{0,32}'|\"[^\"]{0,32}\"|\??|[∅\-—]", c)
    )
    return val_cells >= 2


def _clean_markdown_rubric_line(raw_line: str) -> str:
    """Normalize Markdown headings, pipe-table cells, bold question labels, and <br> tags for rubric parsing."""
    line = re.sub(r"(?i)<br\s*/?>", " ; ", raw_line or "")
    s = line.strip()
    is_outer_pipe = s.startswith("|") and s.endswith("|") and s.count("|") >= 2
    if "|" in s:
        cells = [c.strip() for c in s.strip("|").split("|")]
        ne_cells = [c for c in cells if c]
        if len(ne_cells) == 1:
            s = ne_cells[0]
        elif len(ne_cells) >= 2:
            c0_clean = re.sub(r"[*_`]+", "", ne_cells[0]).strip()
            looks_like_q0 = bool(
                re.match(r"^(?:q(?:uestion)?\.?\s*)?(?:[1-9][0-9]?\*?(?:\([a-z0-9ivx]+\))*|\([a-z0-9ivx]+\))$", c0_clean, re.I)
            )
            if len(ne_cells) >= 3 and (is_outer_pipe or looks_like_q0):
                if re.fullmatch(r"\*{0,2}\s*[0-9]+(?:\.[05])?\s*\*{0,2}", ne_cells[-1]):
                    pts_num = re.sub(r"\*+", "", ne_cells[-1]).strip()
                    ne_cells[-1] = f"[{pts_num}]"
            s = " | ".join(ne_cells)
    s = re.sub(r"^#{1,6}\s+", "", s)
    s = re.sub(r"^\*{1,2}\s*((?:q(?:uestion)?\.?\s*)?[0-9A-Za-z().]+)\s*\*{1,2}", r"\1", s, flags=re.IGNORECASE)
    return s.strip(" \t-•")


def _resolve_hierarchical_question(
    raw_q: str,
    active_main: str,
    active_sub: str,
) -> tuple[str, str, str]:
    """Resolve continuation sub-questions such as (ii) -> 1(A)(II), (b) -> 1(B), and (1) -> 17(1)."""
    q_raw = raw_q.strip().rstrip("*").strip()
    if q_raw.lower().startswith(("criterion ", "row ")) or (
        not re.match(r"^(?:[1-9]|\(|[a-h]$|[ivx]{1,4}$)", q_raw, re.IGNORECASE)
        and len(q_raw) > 2
    ):
        return q_raw, active_main, active_sub
    q = q_raw.upper()
    num_sub = re.fullmatch(r"\(([1-9])\)", q)
    if num_sub and active_main:
        return f"{active_main}({num_sub.group(1)})", active_main, num_sub.group(1)
    main_match = re.match(r"^([1-9][0-9]?)(.*)$", q)
    if main_match:
        main_num = main_match.group(1)
        rest = main_match.group(2)
        sub_match = re.search(r"\(?([A-H]|[1-9])\)?(?![A-Z0-9])", rest)
        new_sub = sub_match.group(1) if sub_match else ""
        return q, main_num, new_sub

    comp_sub = re.fullmatch(r"\(([A-H])\)\(([IVX]{1,4})\)", q)
    if comp_sub and active_main:
        ltr, rom = comp_sub.group(1), comp_sub.group(2)
        return f"{active_main}({ltr})({rom})", active_main, ltr

    if re.fullmatch(r"(?:I|II|III|IV|V|VI|VII|VIII|IX|X)", q) and active_main:
        if active_sub:
            return f"{active_main}({active_sub})({q})", active_main, active_sub
        return f"{active_main}({q})", active_main, active_sub

    if re.fullmatch(r"[A-H]", q) and active_main:
        return f"{active_main}({q})", active_main, q

    return q, active_main, active_sub


def parse_rubric(mark_scheme_text: str, max_marks: float) -> list[RubricItem]:
    if abs(float(max_marks or 0.0) - 100.0) <= 1e-6:
        declared_max = extract_declared_paper_max_marks(mark_scheme_text or "")
        if declared_max is not None and 5.0 <= declared_max <= 500.0:
            max_marks = declared_max
    cleaned_ms_text = re.sub(
        r"\n?\[Visual Math OCR Supplement\]:[\s\S]*?(?=\n---\s*PDF\s+PAGE\s+\d+|\Z)",
        "",
        mark_scheme_text or "",
    )
    text = _expand_inline_mcq_key_lines(cleaned_ms_text.strip())
    if not text:
        return [RubricItem(questionNumber="Overall", maxQuestionMarks=max_marks, criteria="No readable mark scheme text.")]

    items: list[dict[str, object]] = []
    current: Optional[dict[str, object]] = None
    active_main = ""
    active_sub = ""
    in_notes_section = False
    in_alt_block = False
    alt_target: Optional[dict[str, object]] = None
    in_embedded_table = False
    in_diagram_label_block = False
    in_general_preamble = False
    seen_rubric_table_header = False
    notes_target: Optional[dict[str, object]] = None
    table_uses_outer_pipes: Optional[bool] = None
    table_marks_col_idx: Optional[int] = None
    table_is_analytic = False

    def _find_item_by_q(q_label: str) -> Optional[dict[str, object]]:
        q_norm = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", q_label.lower())
        all_candidates = [*items, *([current] if current else [])]
        for cand in reversed(all_candidates):
            if re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(cand.get("questionNumber") or "").lower()) == q_norm:
                return cand
        m_parent_sub = re.match(r"^([1-9][0-9]?\([A-H]\))\([IVX]+\)$", q_label.strip().upper())
        if m_parent_sub:
            p_norm = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", m_parent_sub.group(1).lower())
            for cand in reversed(all_candidates):
                if re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(cand.get("questionNumber") or "").lower()) == p_norm:
                    return cand
        return None

    for raw_line in text.splitlines():
        if _is_extraction_heading(raw_line) or _is_boilerplate_line(raw_line):
            in_embedded_table = False
            continue
        raw_strip = raw_line.strip()
        if in_general_preamble and re.match(
            r"^\s*(?:model\s+solution\b|(?:question|problem|row|criterion)\s+[1-9A-H](?:\s|$|:))",
            raw_strip,
            re.IGNORECASE,
        ):
            in_general_preamble = False
        if _GENERAL_MS_PREAMBLE_HEADER_RE.match(raw_strip):
            if not seen_rubric_table_header:
                if current is not None and active_main == "1" and bool(current.get("explicitQuestionKeyword")):
                    in_general_preamble = True
                else:
                    in_general_preamble = True
                    items.clear()
                    current = None
                    active_main = ""
                    active_sub = ""
                continue
        hdr_meta = _parse_table_header_metadata(raw_line)
        if hdr_meta is not None:
            if not hdr_meta.get("isSeparator"):
                s_hdr = raw_line.strip()
                table_uses_outer_pipes = bool(s_hdr.startswith("|") and s_hdr.endswith("|"))
                table_marks_col_idx = (
                    int(hdr_meta["marksColIdx"])
                    if hdr_meta.get("marksColIdx") is not None
                    else None
                )
                table_is_analytic = bool(hdr_meta.get("isAnalytic"))
            in_general_preamble = False
            in_notes_section = False
            in_alt_block = False
            alt_target = None
            in_embedded_table = False
            in_diagram_label_block = False
            notes_target = None
            pre_candidates = [*items, *([current] if current else [])]
            has_table_or_coded_items = seen_rubric_table_header or any(
                bool(it.get("fromPipeTable"))
                or _sum_primary_mark_codes(it.get("criteria") or []) > 0.0  # type: ignore[arg-type]
                for it in pre_candidates
            )
            seen_rubric_table_header = True
            if not has_table_or_coded_items:
                items.clear()
                if not (
                    current is not None
                    and active_main == "1"
                    and str(current.get("questionNumber") or "") == "1"
                    and bool(current.get("explicitQuestionKeyword"))
                ):
                    current = None
                    active_main = ""
                active_sub = ""
            continue
        if in_general_preamble and "|" not in raw_line:
            continue

        # Embedded answer tables (Trace Tables, Accounting Ledgers, Flowchart step tables) inside an active question
        raw_s = raw_line.strip()
        if not raw_s or "|" not in raw_s:
            in_embedded_table = False
        elif current is not None and not in_notes_section:
            if in_embedded_table:
                if re.fullmatch(r"[\s|:\-]+", raw_s) and "-" in raw_s:
                    continue
                first_pipe_cell = re.sub(r"[*_`#]+", "", _split_pipe_table_cells(raw_line, table_uses_outer_pipes)[0]).strip()
                is_new_subq_row = bool(
                    re.match(
                        r"^\s*(?:q(?:uestion)?\.?\s*[1-9]|[1-9][0-9]?\.?\s*\([a-h]\)|\([a-h]\)(?:\s*\([ivx]{1,4}\)|\s|$)|\([ivx]{1,4}\)(?:\s|$))",
                        first_pipe_cell,
                        re.I,
                    )
                    or (
                        re.match(r"^(?:q(?:uestion)?\.?\s*)?(?:[1-9][0-9]?\.?(?:\([a-z0-9ivx]+\))+|\([a-hivx]{1,4}\))$", first_pipe_cell, re.I)
                        and _match_rubric_question(_clean_markdown_rubric_line(raw_line)) is not None
                    )
                )
                if is_new_subq_row:
                    in_embedded_table = False
                else:
                    row_cells = [c.strip() for c in raw_s.strip("|").split("|")]
                    if any(row_cells):
                        current["criteria"].append(f"[table-row: {' | '.join(row_cells)}]")  # type: ignore[index, union-attr]
                    continue
            elif _is_answer_content_table_header(raw_line):
                in_embedded_table = True
                hdr_cells = [re.sub(r"[*_`#]+", "", c).strip() for c in raw_s.strip("|").split("|") if c.strip()]
                current["criteria"].append(f"[table-header: {' | '.join(hdr_cells)}]")  # type: ignore[index, union-attr]
                continue
            elif _is_numeric_or_trace_table_data_row(raw_line, current):
                in_embedded_table = True
                row_cells = [c.strip() for c in raw_s.strip("|").split("|")]
                if any(row_cells):
                    current["criteria"].append(f"[table-row: {' | '.join(row_cells)}]")  # type: ignore[index, union-attr]
                continue

        # Inspect tabular pipe columns BEFORE _clean_markdown_rubric_line strips empty Column 0!
        pipe_continuation_only = False
        pipe_col0_has_question = False
        is_structured_pipe_row = False
        pipe_marks_col_val: Optional[float] = None
        pipe_marks_col_is_bare_number = False
        pipe_col1_raw = ""
        pipe_subpart_marks: Optional[float] = None
        pipe_total_marks: Optional[float] = None
        effective_raw_line = raw_line

        if "|" in raw_s and not in_embedded_table:
            if seen_rubric_table_header and in_notes_section:
                in_notes_section = False
                notes_target = None
            p_cells = _split_pipe_table_cells(raw_line, table_uses_outer_pipes)
            if len(p_cells) >= 2:
                is_structured_pipe_row = len(p_cells) >= 3
                col0_raw = re.sub(r"[*_`#]+", "", p_cells[0]).strip()
                col1_raw = p_cells[1].strip()
                pipe_col1_raw = col1_raw
                target_marks_cell = (
                    p_cells[table_marks_col_idx].strip()
                    if table_marks_col_idx is not None and table_marks_col_idx < len(p_cells) and p_cells[table_marks_col_idx].strip()
                    else (
                        p_cells[-1].strip()
                        if is_structured_pipe_row
                        else next((c for c in reversed(p_cells[1:]) if c), "")
                    )
                )
                if (
                    not target_marks_cell
                    and is_structured_pipe_row
                    and table_marks_col_idx is None
                    and len(p_cells) >= 4
                    and not p_cells[-1].strip()
                ):
                    penult_raw = p_cells[-2].strip()
                    penult_clean = re.sub(r"[*_`]+", "", penult_raw).strip()
                    if penult_clean and (
                        not p_cells[-3].strip()
                        or len([c for c in p_cells[:-2] if c.strip()]) >= 2
                    ) and (
                        re.fullmatch(r"\[?[0-9]+(?:\.[0-9]{1,2})?\]?", penult_clean)
                        or bool(_PIPE_SUBPART_MARKS_TAIL_RE.search(penult_raw))
                        or bool(_PIPE_MARK_CODE_CELL_RE.fullmatch(penult_clean))
                    ):
                        target_marks_cell = penult_raw
                if (
                    table_marks_col_idx is not None
                    and 1 <= table_marks_col_idx < len(p_cells) - 1
                    and p_cells[table_marks_col_idx].strip()
                ):
                    m_cell_val = p_cells[table_marks_col_idx].strip()
                    other_cells = [c for idx_c, c in enumerate(p_cells) if idx_c != table_marks_col_idx]
                    p_cells = [*other_cells, m_cell_val]
                    effective_raw_line = " | ".join(p_cells)

                if target_marks_cell:
                    sub_m_tail = _PIPE_SUBPART_MARKS_TAIL_RE.search(target_marks_cell)
                    if sub_m_tail:
                        pipe_subpart_marks = float(sub_m_tail.group(1))
                    tot_m_tail = _PIPE_TOTAL_MARKS_TAIL_RE.search(target_marks_cell)
                    if tot_m_tail:
                        tot_v = float(tot_m_tail.group(1) or tot_m_tail.group(2))
                        if tot_v < 45.0:
                            pipe_total_marks = tot_v
                    if is_structured_pipe_row:
                        marks_col_clean = re.sub(r"[*_`]+", "", target_marks_cell).strip()
                        if re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", marks_col_clean):
                            m_num = float(marks_col_clean)
                            if 0.0 < m_num <= 50.0:
                                pipe_marks_col_val = m_num
                                if pipe_subpart_marks is None and pipe_total_marks is None and m_num <= 20.0:
                                    pipe_marks_col_is_bare_number = True
                        else:
                            pipe_marks_col_val = _extract_marks(marks_col_clean)

                ap_pipe_sub = _AP_SUBPART_TOTAL_LINE_RE.match(raw_s.replace("|", " "))
                if ap_pipe_sub and current is not None:
                    current["maxQuestionMarks"] = float(ap_pipe_sub.group(2))
                    current["explicitSubpartMarks"] = True
                    continue
                if col0_raw.lower() in {"total", "total marks", "total points"} and len([c for c in p_cells[1:] if c.strip()]) == 1:
                    tot_only_str = next((c.strip() for c in p_cells[1:] if c.strip()), "")
                    m_tot_num = re.match(r"^([0-9]+(?:\.[05])?)", tot_only_str)
                    if m_tot_num:
                        t_val = float(m_tot_num.group(1))
                        if current is not None and "(" not in str(current.get("questionNumber") or "") and current.get("maxQuestionMarks") is None and t_val <= 35.0:
                            current["maxQuestionMarks"] = t_val
                    continue

                if not col0_raw:
                    non_empty_rest = [c for c in p_cells[1:] if c]
                    if not non_empty_rest:
                        continue
                    if len(non_empty_rest) <= 2 and _MAIN_QUESTION_TOTAL_LINE_RE.match(" ".join(non_empty_rest)):
                        if current is not None and "(" not in str(current.get("questionNumber") or "") and current.get("maxQuestionMarks") is None and pipe_total_marks is not None and pipe_total_marks <= 35.0:
                            current["maxQuestionMarks"] = pipe_total_marks
                        continue
                    if _ALT_SCHEME_LINE_RE.match(col1_raw):
                        in_alt_block = True
                        target_it = alt_target or (current if current is not None else (items[-1] if items else None))
                        alt_target = target_it
                        alt_body = _strip_mark_notation(" | ".join(non_empty_rest))
                        if target_it is not None and alt_body:
                            target_it["criteria"].append(f"Alternative method: {alt_body}")  # type: ignore[index, union-attr]
                        continue
                    if re.match(r"^\([a-hivx1-9]{1,4}\)(?:\s*\([ivx]{1,4}\))?(?:\s|$)", col1_raw, re.IGNORECASE):
                        effective_raw_line = " | ".join(p_cells[1:])
                        pipe_col0_has_question = True
                    else:
                        pipe_continuation_only = True
                else:
                    # Strip primary 'Way 1' tag ONLY when 'Way 1' actually appears in Column 0
                    if _PRIMARY_WAY1_TAG_RE.search(col0_raw):
                        col0_clean_way = _PRIMARY_WAY1_TAG_RE.sub("", col0_raw).strip(" ;:.")
                        in_alt_block = False
                        alt_target = None
                        if not col0_clean_way or not re.fullmatch(
                            r"(?:q(?:uestion)?\.?\s*)?(?:[1-9][0-9]?(?:\.?\s*\([a-z0-9ivx]+\))*|(?:\([a-hivx]{1,4}\)\s*)+)",
                            col0_clean_way,
                            re.IGNORECASE,
                        ):
                            # Primary 'Way 1 ; f(k+1) - f(k)' belongs inside the active question's primary criteria
                            p_cells[0] = ""
                            p_cells[1] = " ; ".join(part for part in (col0_clean_way, col1_raw) if part)
                            col0_raw = ""
                            col1_raw = p_cells[1]
                            effective_raw_line = " | ".join(p_cells)
                            pipe_continuation_only = True
                        else:
                            col0_raw = col0_clean_way
                            p_cells[0] = col0_raw
                            effective_raw_line = " | ".join(p_cells)

                    # Handle '8 cont.', '8(b) cont.', '9 cont.' in Column 0
                    cont_m = _CONT_Q_CELL_RE.match(col0_raw) if col0_raw else None
                    if cont_m:
                        base_q_raw = cont_m.group(1).strip()
                        cont_tail = (cont_m.group(2) or "").strip()
                        sub_in_col1 = re.match(
                            r"^(\([a-hivx]{1,4}\)(?:\s*\([ivx]{1,4}\))?)(?:\s|$|[|:.-])\s*(.*)$",
                            col1_raw,
                            re.IGNORECASE,
                        )
                        if sub_in_col1 and "(" not in base_q_raw:
                            # e.g. '8 cont. | (c) dy/dx = ...' -> starts new sub-question '8(c)'!
                            p_cells[0] = f"{base_q_raw}{sub_in_col1.group(1)}"
                            p_cells[1] = sub_in_col1.group(2).strip()
                            col0_raw = p_cells[0]
                            effective_raw_line = " | ".join(p_cells)
                            pipe_col0_has_question = True
                        else:
                            resolved_cont_q, active_main, active_sub = _resolve_hierarchical_question(
                                base_q_raw, active_main, active_sub
                            )
                            target_it = _find_item_by_q(resolved_cont_q) or current
                            rest_joined = " | ".join(c for c in [cont_tail, *p_cells[1:]] if c)
                            if _ALT_SCHEME_LINE_RE.match(cont_tail) or _ALT_SCHEME_LINE_RE.match(col1_raw):
                                in_alt_block = True
                            cleaned_cont = _strip_mark_notation(rest_joined)
                            if target_it is not None and cleaned_cont:
                                pref = "Alternative method: " if in_alt_block else ""
                                target_it["criteria"].append(f"{pref}{cleaned_cont}")  # type: ignore[index, union-attr]
                            if (
                                target_it is not None
                                and not in_alt_block
                                and not target_it.get("explicitSubpartMarks")
                                and pipe_subpart_marks is not None
                            ):
                                target_it["maxQuestionMarks"] = pipe_subpart_marks
                                target_it["explicitSubpartMarks"] = True
                            continue

                    # Handle '4(ii) ; Alt Sim. equations', '(b) ; Alt 1', 'Alt(b)', '8(a) ; Alt', 'Way 2' inside Column 0
                    alt_q_m = _ALT_IN_Q_CELL_RE.match(col0_raw) if col0_raw else None
                    if alt_q_m and (current is not None or items):
                        in_alt_block = True
                        q_pref = (alt_q_m.group(1) or "").strip()
                        alt_label = (alt_q_m.group(2) or "").strip()
                        if not q_pref:
                            m_post_sub = re.match(r"^alt(?:ernative)?\s*(\([a-hivx1-9]{1,4}\))", alt_label, re.IGNORECASE)
                            if m_post_sub:
                                q_pref = m_post_sub.group(1)
                        target_it = current
                        if q_pref:
                            resolved_alt_q, _am_tmp, _as_tmp = _resolve_hierarchical_question(
                                q_pref, active_main, active_sub
                            )
                            matched_alt = _find_item_by_q(resolved_alt_q)
                            if matched_alt is not None:
                                target_it = matched_alt
                        if target_it is None and items:
                            target_it = items[-1]
                        alt_target = target_it
                        rest_body = _strip_mark_notation(" | ".join([alt_label, *p_cells[1:]]))
                        if target_it is not None and rest_body:
                            target_it["criteria"].append(f"Alternative method: {rest_body}")  # type: ignore[index, union-attr]
                        continue

                    # Handle sub-part + method caption merged into Column 0 (e.g. '(a) ; Subs. both ; x and y ; into ; y2 =8x')
                    if col0_raw and not pipe_continuation_only:
                        sub_with_note = re.match(
                            r"^((?:q(?:uestion)?\.?\s*)?(?:[1-9][0-9]?\.?\s*)?(?:\([a-hivx]{1,4}\)\s*)+)\s*[;:]\s*(.+)$",
                            col0_raw,
                            re.IGNORECASE,
                        )
                        if sub_with_note and not _ALT_SCHEME_LINE_RE.match(sub_with_note.group(2).strip()):
                            col0_raw = sub_with_note.group(1).strip()
                            p_cells[0] = col0_raw
                            p_cells[1] = " ; ".join(part for part in (sub_with_note.group(2).strip(), col1_raw) if part)
                            effective_raw_line = " | ".join(p_cells)
                            pipe_col0_has_question = True

                    if col0_raw and re.fullmatch(
                        r"(?:(?:q(?:uestion)?|problem|prob|exercise|ex|task|item|row|criterion)\.?\s*)?(?:[1-9][0-9]?\*?(?:\.[1-9][0-9]?|\.?\s*\([a-z0-9ivx]+\))*|(?:\([a-hivx1-9]{1,4}\)\s*)+|[A-H])",
                        col0_raw,
                        re.IGNORECASE,
                    ):
                        m_q0_int = re.match(r"^(?:(?:q(?:uestion)?|problem|prob|exercise|ex|task|item)\.?\s*)?([1-9][0-9]?)\*?$", col0_raw, re.IGNORECASE)
                        if not m_q0_int or int(m_q0_int.group(1)) <= 35:
                            pipe_col0_has_question = True
                    elif (
                        table_is_analytic
                        and col0_raw
                        and (pipe_marks_col_val is not None or _extract_percentage_weight(target_marks_cell) is not None)
                        and _is_valid_analytic_criterion_title(col0_raw)
                    ):
                        pipe_col0_has_question = True
                        effective_raw_line = f"{col0_raw} ({target_marks_cell}): {' ; '.join(c for c in p_cells[1:-1] if c)}"

        line = _clean_markdown_rubric_line(effective_raw_line)
        if not line:
            continue

        ap_sub_tot_m = _AP_SUBPART_TOTAL_LINE_RE.match(line)
        if ap_sub_tot_m:
            sub_pts_ap = float(ap_sub_tot_m.group(2))
            sub_lbl_ap = ap_sub_tot_m.group(1).strip().upper()
            target_ap = _find_item_by_q(f"{active_main}({sub_lbl_ap})") if active_main else current
            if target_ap is None:
                target_ap = current
            if target_ap is not None and 0.5 <= sub_pts_ap <= 40.0:
                target_ap["maxQuestionMarks"] = sub_pts_ap
                target_ap["explicitSubpartMarks"] = True
            continue

        if (
            seen_rubric_table_header
            and not in_notes_section
            and "|" not in raw_s
            and not in_embedded_table
            and not in_diagram_label_block
            and not re.match(r"^\s*[A-F]\s*(?::|=|-\s+)", line)
            and active_main
            and not re.match(r"^\s*(?:(?:q(?:uestion)?|problem|exercise|task)\s+[1-9]|[1-9][0-9]?\s*\([a-h]\)|\([a-h]\)(?:\s|$))", line, re.IGNORECASE)
            and any(
                bool(it.get("fromPipeTable"))
                and str(it.get("questionNumber") or "").startswith(active_main)
                for it in [*items, *([current] if current else [])]
            )
        ):
            if _EDEXCEL_SUBPART_TOTAL_RE.match(line) or _MAIN_QUESTION_TOTAL_LINE_RE.match(line):
                continue
            if current:
                items.append(current)
                current = None
            in_notes_section = True
            in_alt_block = False
            alt_target = None
            in_diagram_label_block = False
            first_main_it = next(
                (it for it in items if str(it.get("questionNumber") or "").startswith(active_main)),
                items[-1] if items else None,
            )
            notes_target = first_main_it

        if _NOTES_HEADER_RE.match(line):
            if current:
                items.append(current)
                current = None
            in_notes_section = True
            in_alt_block = False
            alt_target = None
            in_diagram_label_block = False
            notes_target = items[-1] if items else None
            continue

        # Handle Diagram / Flowchart uppercase label keys ('A: ...', 'B: ...', 'C: ...') without clobbering sub-parts
        if current is not None and not in_notes_section and not in_embedded_table and not pipe_col0_has_question:
            if re.match(r"^\s*(?:\([a-hivx]{1,4}\)|(?:q(?:uestion)?\.?\s*)?[1-9])", line, re.I):
                in_diagram_label_block = False
            else:
                m_lbl = re.match(r"^\s*([A-F])\s*(?::|=|-\s+|\|\s*)(.+)$", line)
                if m_lbl and not re.match(r"^\s*[\(\d]", line):
                    cur_q = str(current.get("questionNumber") or "")
                    cur_crit_txt = " ".join(str(x) for x in (current.get("criteria") or []))
                    has_visual_ctx = bool(
                        re.search(
                            r"(?i)\b(?:diagram|flowchart|flow\s+chart|label|structure|figure|chart|box(?:es)?|gate|organ|part)\b",
                            cur_crit_txt,
                        )
                    )
                    if in_diagram_label_block or (
                        m_lbl.group(1) == "A" and (cur_q.endswith("(A)") or has_visual_ctx)
                    ):
                        in_diagram_label_block = True
                        lbl_rem = _strip_mark_notation(m_lbl.group(2)).strip()
                        if lbl_rem:
                            current["criteria"].append(f"Label {m_lbl.group(1)}: {lbl_rem}")  # type: ignore[index, union-attr]
                        continue

        # Handle examiner 'Notes:' blocks without spawning duplicate items or overwriting maxQuestionMarks
        if in_notes_section:
            pq_note = None if pipe_continuation_only else _match_rubric_question(line)
            existing_note_item = _find_item_by_q(pq_note[0]) if pq_note is not None else None
            if pq_note is not None and re.match(r"^[1-9]", pq_note[0]):
                cand_m = re.match(r"^([1-9][0-9]?)", pq_note[0])
                allow_notes_exit = (
                    existing_note_item is None
                    and (
                        not seen_rubric_table_header
                        or "|" in raw_s
                        or bool(re.match(r"^\s*(?:q(?:uestion)?|problem|exercise|task)\.?\s*[1-9]", line, re.IGNORECASE))
                    )
                )
                if cand_m and cand_m.group(1) != active_main and allow_notes_exit:
                    in_notes_section = False
                    notes_target = None
                elif seen_rubric_table_header and "|" not in raw_s and cand_m and cand_m.group(1) != active_main and existing_note_item is None:
                    pq_note = None
            if in_notes_section:
                if pq_note is not None and (
                    existing_note_item is not None
                    or not seen_rubric_table_header
                    or "|" in raw_s
                    or not re.fullmatch(r"[1-9][0-9]?", pq_note[0].strip())
                ):
                    if existing_note_item is not None:
                        notes_target = existing_note_item
                    else:
                        resolved_q, _cand_main, cand_sub = _resolve_hierarchical_question(
                            pq_note[0], active_main, active_sub
                        )
                        if not seen_rubric_table_header or _cand_main == active_main:
                            active_main = _cand_main
                            active_sub = cand_sub
                        matched_it = _find_item_by_q(resolved_q)
                        if matched_it is not None:
                            notes_target = matched_it
                    rem_note = _strip_mark_notation(pq_note[1]).strip()
                    if notes_target is not None and rem_note:
                        notes_target["criteria"].append(f"Examiner note: {rem_note}")  # type: ignore[index, union-attr]
                elif notes_target is not None and not _EDEXCEL_SUBPART_TOTAL_RE.match(line) and not _MAIN_QUESTION_TOTAL_LINE_RE.match(line):
                    cleaned_note = _strip_mark_notation(line).strip()
                    if cleaned_note:
                        notes_target["criteria"].append(f"Examiner note: {cleaned_note}")  # type: ignore[index, union-attr]
                continue

        # Handle 'Alt (a)', 'Alt(b)', '(b) Alt (i)', 'Way 2' alternative-method blocks inside Scheme tables
        alt_m = _ALT_SCHEME_LINE_RE.match(line)
        if alt_m and (current is not None or items):
            in_alt_block = True
            sub_in_alt = (
                re.match(r"^\s*(?:[1-9][0-9]?\s*)?\(([a-h])\)\s*alt\b", line, re.IGNORECASE)
                or re.match(r"^\s*alt(?:ernative)?\s*\(([a-h])\)", line, re.IGNORECASE)
            )
            target_it = current
            if sub_in_alt and active_main:
                found_alt_t = _find_item_by_q(f"{active_main}({sub_in_alt.group(1).upper()})")
                if found_alt_t is not None:
                    target_it = found_alt_t
            if target_it is None and items:
                target_it = items[-1]
            alt_target = target_it
            alt_rem = _strip_mark_notation(alt_m.group(1) or "").strip()
            if target_it is not None and alt_rem:
                target_it["criteria"].append(f"Alternative method: {alt_rem}")  # type: ignore[index, union-attr]
            continue

        # Standalone Edexcel sub-part mark total e.g. '(2)', '(4)', '(6)'
        edexcel_sub_m = _EDEXCEL_SUBPART_TOTAL_RE.match(line)
        if edexcel_sub_m and current is not None:
            sub_pts = float(edexcel_sub_m.group(1))
            if 1.0 <= sub_pts <= 25.0 and not in_alt_block and current.get("maxQuestionMarks") is None:
                current["maxQuestionMarks"] = sub_pts
            continue

        # Skip main-question or whole-paper summary lines like '(6 marks)', '(Total 8 marks)', 'Total for question 1 9 points', or 'TOTAL 100'
        if _MAIN_QUESTION_TOTAL_LINE_RE.match(line):
            if re.search(r"\bpaper\b", line, re.IGNORECASE):
                continue
            if current is not None and "(" not in str(current.get("questionNumber") or "") and current.get("maxQuestionMarks") is None:
                nums_tot = [float(x) for x in re.findall(r"([1-9][0-9]{0,2}(?:\.[05])?)", line)]
                m_tot_val = nums_tot[-1] if nums_tot else None
                if m_tot_val is not None and m_tot_val <= 35.0 and not (len(items) >= 2 and abs(m_tot_val - max_marks) <= 1e-3) and not in_alt_block:
                    current["maxQuestionMarks"] = m_tot_val
                continue
            if active_sub or (current and "(" in str(current.get("questionNumber") or "")) or len(items) >= 1:
                continue

        # Handle Level-of-Response (LoR) / Banded Essay & AO descriptor lines inside Humanities/Econ/English schemes
        if _LOR_BAND_OR_AO_LINE_RE.match(line) and current is not None:
            band_top_m = _LOR_BAND_TOP_MARK_RE.match(line)
            if band_top_m and not current.get("explicitHeaderMarks"):
                top_val = float(band_top_m.group(1))
                current["maxQuestionMarks"] = max(float(current.get("maxQuestionMarks") or 0.0), top_val)
            current["criteria"].append(line)  # type: ignore[index, union-attr]
            continue

        has_numbered_items_so_far = any(
            re.match(r"^[1-9]", str(it.get("questionNumber") or ""))
            for it in [*items, *([current] if current else [])]
        )
        parsed_question = (
            None
            if pipe_continuation_only
            else _match_rubric_question(line, allow_named_criterion=(table_is_analytic or not has_numbered_items_so_far))
        )
        marks = pipe_marks_col_val if is_structured_pipe_row else _extract_marks(line)
        pct_weight = _extract_percentage_weight(line)
        is_explicit_sub = bool(re.match(r"^\s*(?:[1-9][0-9]?\.?\s*)?\([a-hivx1-9]{1,4}\)", line, re.IGNORECASE))
        explicit_q_kw = bool(re.match(r"^\s*(?:q(?:uestion)?|problem|prob|exercise|ex|task|item|row|criterion|第)\b", line, re.I))
        starts_item = bool(
            parsed_question
            and (
                pipe_col0_has_question
                or marks is not None
                or pct_weight is not None
                or len(line) < (420 if is_explicit_sub else 260)
            )
        )
        if starts_item and parsed_question is not None:
            cand_raw_q = parsed_question[0].strip().upper()
            cand_rem = parsed_question[1]
            if _is_algebraic_false_question_token(cand_raw_q, cand_rem, line):
                starts_item = False
            elif re.fullmatch(r"[1-9]", cand_raw_q) and active_main:
                if cand_raw_q == "1" and active_main != "1" and not explicit_q_kw:
                    starts_item = False
                elif marks is None and not pipe_col0_has_question and re.fullmatch(r"[1-9]", line.strip()):
                    starts_item = False
                elif active_main.isdigit() and int(cand_raw_q) < int(active_main) and not explicit_q_kw:
                    starts_item = False
            elif active_main.isdigit() and int(active_main) >= 1:
                m_back = re.match(r"^([1-9][0-9]?)([A-Z]?)$", cand_raw_q)
                if m_back:
                    cand_int = int(m_back.group(1))
                    if cand_int < int(active_main) and not explicit_q_kw:
                        starts_item = False
                    elif cand_int > int(active_main) + 10 and not explicit_q_kw:
                        starts_item = False

        if starts_item and parsed_question is not None:
            if current:
                items.append(current)
            in_alt_block = False
            alt_target = None
            raw_question, remainder = parsed_question
            question, active_main, active_sub = _resolve_hierarchical_question(raw_question, active_main, active_sub)
            effective_marks = pipe_subpart_marks if pipe_subpart_marks is not None else marks
            if effective_marks is None and pipe_total_marks is not None and "(" not in question:
                effective_marks = pipe_total_marks
            if (
                "(" in question
                and pipe_subpart_marks is None
                and pipe_total_marks is not None
                and effective_marks == pipe_total_marks
            ):
                effective_marks = None
            current = {
                "questionNumber": question,
                "maxQuestionMarks": effective_marks,
                "weightPercent": pct_weight,
                "explicitQuestionKeyword": explicit_q_kw,
                "explicitHeaderMarks": effective_marks is not None,
                "explicitSubpartMarks": pipe_subpart_marks is not None,
                "hasBarePipeMarksCol": bool(pipe_marks_col_is_bare_number and effective_marks == pipe_marks_col_val),
                "fromPipeTable": bool("|" in raw_s),
                "criteria": [_strip_mark_notation(remainder).strip()],
            }
        elif current:
            dest_item = alt_target if (in_alt_block and alt_target is not None) else current
            if _is_binary_table_data_row(line):
                row_compact = " ".join(c.strip() for c in line.split("|") if c.strip())
                if dest_item["criteria"]:
                    dest_item["criteria"][-1] = f"{dest_item['criteria'][-1]} [row: {row_compact}]"  # type: ignore[index]
                else:
                    dest_item["criteria"].append(f"[row: {row_compact}]")  # type: ignore[index, union-attr]
            elif pipe_continuation_only and is_structured_pipe_row and not pipe_col1_raw and pipe_marks_col_is_bare_number:
                # Continuation row with empty Answer column carrying only a marginal mark (e.g. '| | 1')
                pass
            else:
                prefix = "Alternative method: " if in_alt_block else ""
                cleaned_crit = _strip_mark_notation(line)
                if cleaned_crit:
                    dest_item["criteria"].append(f"{prefix}{cleaned_crit}")  # type: ignore[index, union-attr]
            # Guard against atomic AP '1 point' lines overwriting a part's maxQuestionMarks before 'Total for part (a) N points'
            is_ap_atomic_pt_line = bool(
                "|" in raw_s
                and re.search(r"\|\s*[1-3]\s*points?\s*$", raw_s, re.IGNORECASE)
                and not re.search(r"\btotal\b", raw_s, re.IGNORECASE)
            )
            cand_cont_marks = pipe_subpart_marks if pipe_subpart_marks is not None else (None if is_ap_atomic_pt_line else marks)
            if cand_cont_marks is None and pipe_total_marks is not None and "(" not in str(current.get("questionNumber") or ""):
                cand_cont_marks = pipe_total_marks
            if (
                "(" in str(current.get("questionNumber") or "")
                and pipe_subpart_marks is None
                and pipe_total_marks is not None
                and cand_cont_marks == pipe_total_marks
            ):
                cand_cont_marks = None
            if (
                not in_alt_block
                and pipe_subpart_marks is not None
                and not current.get("explicitSubpartMarks")
            ):
                current["maxQuestionMarks"] = pipe_subpart_marks
                current["explicitSubpartMarks"] = True
            elif (
                not in_alt_block
                and pipe_continuation_only
                and pipe_marks_col_is_bare_number
                and pipe_marks_col_val is not None
                and current.get("hasBarePipeMarksCol")
                and not current.get("explicitSubpartMarks")
                and not is_ap_atomic_pt_line
                and not re.match(r"^(?:alternative\s+answer|alternative\s+method|alt\b|or\s*$)", pipe_col1_raw, re.IGNORECASE)
            ):
                current["maxQuestionMarks"] = float(current.get("maxQuestionMarks") or 0.0) + float(pipe_marks_col_val)
            elif not in_alt_block and current.get("maxQuestionMarks") is None and cand_cont_marks is not None:
                current["maxQuestionMarks"] = cand_cont_marks
        elif items:
            cleaned_tail = _strip_mark_notation(line)
            if cleaned_tail:
                items[-1]["criteria"].append(f"Alternative method: {cleaned_tail}")  # type: ignore[index, union-attr]
        else:
            current = {
                "questionNumber": f"Item {len(items) + 1}",
                "maxQuestionMarks": marks,
                "weightPercent": pct_weight,
                "criteria": [_strip_mark_notation(line)],
            }

    if current:
        items.append(current)

    if len(items) >= 3 and any(re.match(r"^[1-9]", str(it.get("questionNumber") or "")) for it in items):
        first_real_idx = next(
            (idx for idx, it in enumerate(items) if re.match(r"^[1-9]", str(it.get("questionNumber") or ""))),
            0,
        )
        if first_real_idx > 0 and all(
            re.fullmatch(r"(?:I|II|III|IV|V|VI|ITEM\s*\d+)", str(it.get("questionNumber") or ""), re.I)
            and it.get("maxQuestionMarks") is None
            for it in items[:first_real_idx]
        ):
            items = items[first_real_idx:]

    # Repair duplicate sequential Roman typo BEFORE deduped_items merges identical labels ([I, II, II, IV] -> [I, II, III, IV])
    _rom_seq = ("I", "II", "III", "IV", "V", "VI")
    rom_groups: dict[str, list[tuple[int, str]]] = {}
    for idx_r_fix, it_r_fix in enumerate(items):
        m_rg = re.fullmatch(r"([1-9][0-9]?\([A-H]\))\(([IVX]+)\)", str(it_r_fix.get("questionNumber") or "").upper())
        if m_rg:
            rom_groups.setdefault(m_rg.group(1), []).append((idx_r_fix, m_rg.group(2)))
    for grp_p, entries in rom_groups.items():
        if len(entries) >= 3 and len(entries) <= len(_rom_seq) and all(rom in _rom_seq for _, rom in entries):
            roms = [r for _, r in entries]
            dup_pos = [p for p in range(1, len(roms)) if roms[p] == roms[p - 1] and _rom_seq[p] not in roms]
            if len(dup_pos) == 1 and all(p in dup_pos or roms[p] == _rom_seq[p] for p in range(len(roms))):
                items[entries[dup_pos[0]][0]]["questionNumber"] = f"{grp_p}({_rom_seq[dup_pos[0]]})"

    deduped_items: list[dict[str, object]] = []
    by_q_norm: dict[str, dict[str, object]] = {}
    for raw_it in items:
        q_str = str(raw_it.get("questionNumber") or "").strip()
        q_key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", q_str.lower())
        if q_key and not q_str.lower().startswith("item ") and q_key in by_q_norm:
            existing = by_q_norm[q_key]
            alt_crit = [str(c) for c in (raw_it.get("criteria") or []) if str(c).strip()]  # type: ignore[union-attr]
            if alt_crit:
                existing["criteria"].append(f"Alternative method: {' ; '.join(alt_crit)}")  # type: ignore[index, union-attr]
            if existing.get("maxQuestionMarks") is None and raw_it.get("maxQuestionMarks") is not None:
                existing["maxQuestionMarks"] = raw_it["maxQuestionMarks"]
            continue
        if q_key:
            by_q_norm[q_key] = raw_it
        deduped_items.append(raw_it)
    items = deduped_items

    # Fold parent question preamble rows (including AP/homework 'Question 1 (9 points)' headers before '1(A)', '1(B)') into their first sub-part
    child_mains = {
        m_ch.group(1)
        for it in items
        for m_ch in [re.match(r"^([1-9][0-9]?)\(", str(it.get("questionNumber") or ""))]
        if m_ch
    }
    if child_mains:
        folded_items = []
        pending_preambles: dict[str, list[str]] = {}
        for it in items:
            q_str = str(it.get("questionNumber") or "").strip()
            if q_str in child_mains and _sum_primary_mark_codes(it.get("criteria") or []) == 0.0:  # type: ignore[arg-type]
                children_of_q = [
                    ch for ch in items if str(ch.get("questionNumber") or "").startswith(f"{q_str}(")
                ]
                children_have_marks = any(
                    ch.get("maxQuestionMarks") is not None or _sum_primary_mark_codes(ch.get("criteria") or []) > 0.0  # type: ignore[arg-type]
                    for ch in children_of_q
                )
                if it.get("maxQuestionMarks") is None or children_have_marks:
                    pre_lines = [str(c).strip() for c in (it.get("criteria") or []) if str(c).strip()]  # type: ignore[union-attr]
                    if pre_lines:
                        pending_preambles.setdefault(q_str, []).extend(pre_lines)
                    continue
            m_parent = re.match(r"^([1-9][0-9]?)\(", q_str)
            if m_parent and m_parent.group(1) in pending_preambles:
                pre_blob = " ; ".join(pending_preambles.pop(m_parent.group(1)))
                it["criteria"] = [f"[Shared preamble: {pre_blob}]", *(it.get("criteria") or [])]  # type: ignore[list-item]
            folded_items.append(it)
        items = folded_items

    # Distribute shared Edexcel parenthesized sub-part totals across Roman sub-parts (e.g. '7(C)(I)' [B1] + '7(C)(II)' [M1 A1 (3)] -> 1 + 2 = 3)
    idx_r = 0
    while idx_r < len(items):
        m_rom = re.match(r"^([1-9][0-9]?\([A-H]\))\([IVX]+\)$", str(items[idx_r].get("questionNumber") or ""), re.IGNORECASE)
        if not m_rom:
            idx_r += 1
            continue
        grp_prefix = m_rom.group(1).upper()
        grp_end = idx_r
        while grp_end + 1 < len(items):
            q_nxt = str(items[grp_end + 1].get("questionNumber") or "")
            if re.match(rf"^{re.escape(grp_prefix)}\([IVX]+\)$", q_nxt, re.IGNORECASE):
                grp_end += 1
            else:
                break
        if grp_end > idx_r:
            grp_slice = items[idx_r : grp_end + 1]
            last_it = grp_slice[-1]
            last_explicit = last_it.get("maxQuestionMarks")
            if (
                last_explicit is not None
                and all(g.get("maxQuestionMarks") is None for g in grp_slice[:-1])
            ):
                code_counts = [_sum_primary_mark_codes(g.get("criteria") or []) for g in grp_slice]  # type: ignore[arg-type]
                if all(c >= 1.0 for c in code_counts) and abs(sum(code_counts) - float(last_explicit)) <= 1e-6:
                    for g, c_val in zip(grp_slice, code_counts):
                        g["maxQuestionMarks"] = c_val
        idx_r = grp_end + 1

    if len(items) >= 2 and str(items[0].get("questionNumber") or "").startswith("Item "):
        first_crit_blob = "\n".join(str(x) for x in (items[0].get("criteria") or []))
        rest_explicit = sum(float(row["maxQuestionMarks"]) for row in items[1:] if row.get("maxQuestionMarks") is not None)
        has_numbered_rest = any(re.match(r"^[1-9]", str(row.get("questionNumber") or "")) for row in items[1:])
        if (
            items[0].get("maxQuestionMarks") is None
            or (rest_explicit > 0 and abs(rest_explicit - max_marks) <= 0.5)
            or (has_numbered_rest and is_exam_cover_preamble_rubric_item(str(items[0].get("questionNumber") or ""), first_crit_blob))
        ):
            items = items[1:]

    if len(items) == 1 and len(str(items[0].get("criteria", [""])[0])) > 1000:
        items = _split_long_scheme(text, max_marks)

    parsed = _allocate_missing_marks(items, max_marks)
    if parsed:
        parsed = reconcile_roman_subpart_mark_hierarchy(
            parsed,
            declared_paper_max=extract_declared_paper_max_marks(mark_scheme_text or ""),
        )
    return parsed or [RubricItem(questionNumber="Overall", maxQuestionMarks=max_marks, criteria=text, keywords=keywords(text))]


def _extract_exam_directives(criteria: str) -> tuple[list[str], list[str]]:
    rejected: list[str] = []
    for match in re.finditer(
        r"(?i)\b(?:do\s+not\s+(?:accept|allow|credit)|reject)\s*[:\-]?\s*([^.;|\n]{2,90})",
        criteria or "",
    ):
        raw_clause = match.group(1).strip(" \"'.,:;-")
        # Strip trailing context qualifiers like "in human muscle" or "for photosynthesis"
        trimmed = re.sub(r"(?i)\s+\b(?:in|for|on|at|during|when|if|as)\b.*$", "", raw_clause).strip(" \"'.,:;-")
        for candidate in re.split(r"(?i)\s+(?:or|and)\s+|\s*[,/]\s*", trimmed or raw_clause):
            term = candidate.strip(" \"'.,:;-")
            if len(term) >= 3:
                rejected.append(term)
    codes = [
        m.upper()
        for m in re.findall(
            r"\b(?:d{1,2}M[1-9](?:dep|\*)?|M[1-9](?:ft|dep|\*)?|[AB][1-9](?:ft|dep|isw|cso|cao|\*)?|[RC][1-9]|SC[1-9]|AO[1-5]|ECF|FT|CSO|CAO|ISW)\b",
            criteria or "",
            flags=re.IGNORECASE,
        )
    ]
    # Also decompose fused Edexcel codes like 'M1A1', 'M1A1*', 'B1B1'
    for m_fused in re.finditer(r"\b(?:(?:d{0,2}M|A|B)[1-9](?:ft|\*)?){2,4}", criteria or "", flags=re.IGNORECASE):
        for sub_c in re.findall(r"(?:d{0,2}M|A|B)[1-9](?:ft|\*)?", m_fused.group(0), flags=re.IGNORECASE):
            codes.append(sub_c.upper())
    return list(dict.fromkeys(rejected)), list(dict.fromkeys(codes))


_PERCENT_WEIGHT_RE = re.compile(
    r"(?:\(|\[|\|\s*|^\s*)([1-9][0-9]?(?:\.[0-9]+)?)\s*%(?:\)|\]|\s*\||\s*$)"
)


def _extract_percentage_weight(line: str) -> Optional[float]:
    if not line or "%" not in line:
        return None
    m = _PERCENT_WEIGHT_RE.search(line)
    if m:
        val = float(m.group(1))
        if 1.0 <= val <= 100.0:
            return val
    return None


def _extract_marks(line: str) -> Optional[float]:
    if "|" in line:
        cells = [c.strip() for c in line.split("|") if c.strip()]
        if len(cells) >= 2:
            last_cell = cells[-1].strip()
            last_clean = last_cell.strip("[]()* ")
            if re.fullmatch(r"[1-9][0-9]?(?:\.[0-9]{1,2})?", last_clean):
                val = float(last_clean)
                if val <= 50:
                    return val
            sub_m = _PIPE_SUBPART_MARKS_TAIL_RE.search(last_cell)
            if sub_m:
                val = float(sub_m.group(1))
                if val <= 50:
                    return val
            last_no_tot = _PIPE_TOTAL_MARKS_TAIL_RE.sub("", last_cell).strip(" ;")
            if len(cells) >= 4 and not _PIPE_MARK_CODE_CELL_RE.match(last_no_tot):
                penult_clean = cells[-2].strip("[]()* ")
                if re.fullmatch(r"[1-9][0-9]?(?:\.[0-9]{1,2})?", penult_clean):
                    val = float(penult_clean)
                    if val <= 50:
                        return val
    bracket_match = re.search(r"\[([0-9]+(?:\.[0-9]{1,2})?)\]\s*$", line)
    if bracket_match:
        return float(bracket_match.group(1))
    max_cap_match = re.search(r"\bto\s+max(?:imum)?\s+([1-9][0-9]?)\b", line, re.IGNORECASE)
    if max_cap_match:
        return float(max_cap_match.group(1))
    for grp_tuple in MARK_RE.findall(line):
        raw = next((g for g in grp_tuple if g), "")
        if raw:
            try:
                val_m = float(raw)
                if val_m > 0:
                    return val_m
            except ValueError:
                continue
    return None


def _strip_mark_notation(line: str) -> str:
    # Preserve AP atomic scoring column ('Estimate with supporting work | 1 point') as '[+1pt]: Estimate with supporting work'
    if "|" in line:
        raw_pipe_cells = [c.strip() for c in line.split("|") if c.strip()]
        if len(raw_pipe_cells) >= 2:
            ap_pt_m = re.fullmatch(r"([1-5])\s*(?:points?|pts?)", raw_pipe_cells[-1], re.IGNORECASE)
            if ap_pt_m and not re.search(r"\btotal\b", raw_pipe_cells[0], re.IGNORECASE):
                body_ap = " ; ".join(raw_pipe_cells[:-1]).strip()
                return re.sub(r"\s{2,}", " ", f"[+{ap_pt_m.group(1)}pt]: {body_ap}").strip(" -:;|\t")
    line = MARK_RE.sub("", line)
    line = _PERCENT_WEIGHT_RE.sub(" ", line)
    line = re.sub(r"\[([0-9]+(?:\.[0-9]{1,2})?)\]\s*$", "", line)
    if "|" in line:
        cells = [c.strip() for c in line.split("|") if c.strip()]
        filtered_cells = [
            c for idx, c in enumerate(cells)
            if idx == 0 or not re.fullmatch(r"\[?[1-9][0-9]?(?:\.[0-9]{1,2})?\]?", c)
        ]
        if len(filtered_cells) >= 2:
            tail_cell = filtered_cells[-1]
            tail_stripped = _PIPE_TOTAL_MARKS_TAIL_RE.sub("", tail_cell).strip(" ;")
            tail_stripped = _PIPE_SUBPART_MARKS_TAIL_RE.sub("", tail_stripped).strip(" ;")
            if tail_stripped and _PIPE_MARK_CODE_CELL_RE.match(tail_stripped):
                step_body = " ; ".join(filtered_cells[:-1]).strip()
                individual_codes = re.findall(r"(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?", tail_stripped, flags=re.IGNORECASE)
                if step_body and individual_codes:
                    code_tag = "+".join(c.upper() for c in individual_codes)
                    return re.sub(r"\s{2,}", " ", f"{code_tag}: {step_body}").strip(" -:;|\t")
            if tail_stripped != tail_cell:
                if tail_stripped:
                    filtered_cells[-1] = tail_stripped
                else:
                    filtered_cells = filtered_cells[:-1]
        line = " ; ".join(filtered_cells)
    return re.sub(r"\s{2,}", " ", line).strip(" -:;|\t")


def _allocate_missing_marks(items: list[dict[str, object]], max_marks: float) -> list[RubricItem]:
    # 1. Convert percentage weights ('40%', '60%') to max_marks scale when present
    for item in items:
        if item.get("maxQuestionMarks") is None and item.get("weightPercent") is not None:
            pct = float(item["weightPercent"])  # type: ignore[arg-type]
            if 0.0 < pct <= 100.0:
                item["maxQuestionMarks"] = max(0.5, _round_half((pct / 100.0) * max_marks))

    # 2. Infer missing marks from explicit prose mark caps ('to max 3', 'All three for two marks') or atomic mark codes
    for item in items:
        if item.get("maxQuestionMarks") is None:
            crit_list = item.get("criteria") or []
            prose_cap = extract_prose_mark_cap("\n".join(str(p) for p in crit_list))
            if prose_cap is not None and 0.5 <= prose_cap <= 40.0:
                item["maxQuestionMarks"] = prose_cap
                continue
            code_pts = _sum_primary_mark_codes(crit_list)  # type: ignore[arg-type]
            if 0.5 <= code_pts <= 40.0:
                item["maxQuestionMarks"] = code_pts

    explicit_sum = sum(float(item["maxQuestionMarks"]) for item in items if item.get("maxQuestionMarks") is not None)
    missing = [item for item in items if item.get("maxQuestionMarks") is None]
    remaining = max(max_marks - explicit_sum, 0)

    if missing:
        if remaining > 0:
            default = remaining / len(missing)
        elif explicit_sum == 0:
            default = max_marks / max(1, len(items))
        else:
            default = 1.0
        for item in missing:
            item["maxQuestionMarks"] = max(0.5, _round_half(default))

    parsed = []
    for index, item in enumerate(items, start=1):
        criteria = "\n".join(str(part) for part in item.get("criteria", []) if str(part).strip())
        marks = float(item.get("maxQuestionMarks") or 0)
        if marks <= 0:
            marks = max(0.5, _round_half(max_marks / max(1, len(items))))
        question_number = str(item.get("questionNumber") or index)
        rejected_terms, mark_codes = _extract_exam_directives(criteria)
        parsed.append(
            RubricItem(
                questionNumber=question_number,
                maxQuestionMarks=marks,
                criteria=criteria,
                keywords=keywords(criteria),
                rejectedTerms=rejected_terms,
                markCodes=mark_codes,
            )
        )
    return parsed


def _split_long_scheme(text: str, max_marks: float) -> list[dict[str, object]]:
    paragraphs = [para.strip() for para in re.split(r"\n\s*\n", text) if para.strip()]
    if len(paragraphs) <= 1:
        return [{"questionNumber": "Overall", "maxQuestionMarks": max_marks, "criteria": [text]}]
    per_item = max_marks / len(paragraphs)
    return [
        {
            "questionNumber": f"Item {index}",
            "maxQuestionMarks": _round_half(per_item),
            "criteria": [paragraph],
        }
        for index, paragraph in enumerate(paragraphs, start=1)
    ]


def is_holistic_criterion_rubric(rubric: Sequence[RubricItem]) -> bool:
    """
    Return True when a rubric grades a whole essay/lab/project across named criteria
    (e.g. 'Thesis & Claim', 'Criterion A', 'Row B', '评分维度') rather than numbered questions ('1', '1(A)', '2').
    """
    if not rubric:
        return False
    if len(rubric) == 1 and str(rubric[0].questionNumber or "").strip().lower() in {"overall", "essay", "report"}:
        return True
    criterion_like = 0
    for r in rubric:
        qn = str(r.questionNumber or "").strip()
        if not qn:
            continue
        if qn.lower().startswith(("criterion ", "criteria ", "row ", "dimension ")) or (
            not re.match(r"^(?:[1-9][0-9]?|\([a-hivx1-9]+\)|[a-h]$)", qn, re.IGNORECASE)
            and not re.match(r"^item\s*\d+$", qn, re.IGNORECASE)
        ):
            criterion_like += 1
    return criterion_like >= max(1, (len(rubric) + 1) // 2)


def detect_work_format_profile(
    mark_scheme_text: str,
    student_text: str = "",
    exam_board: str = "auto",
) -> dict[str, Any]:
    """
    Detect whether the uploaded work & mark scheme match an official standardized exam-board format
    (Cambridge CAIE, Pearson Edexcel / AQA / OCR, IB Diploma, AP / College Board, Chinese Gaokao)
    or a general/custom coursework, homework, essay, lab, or teacher-rubric format.
    """
    board = (exam_board or "auto").strip().lower()
    if board in {"general_coursework", "university_stem"}:
        return {"isOfficialFormat": False, "detectedFormat": board}
    if board in {"cambridge_cie", "edexcel_aqa", "ib_diploma", "ap_college_board", "gaokao"}:
        return {"isOfficialFormat": True, "detectedFormat": board}

    combined = f"{mark_scheme_text or ''}\n{(student_text or '')[:4000]}"
    if re.search(
        r"(?i)\b(?:cambridge\s+international|ucles|igcse|\b9709/\d{2}|\b9618/\d{2}|\b9702/\d{2}|\b9701/\d{2}|\b9700/\d{2}|\b0580/\d{2}|\b0625/\d{2})\b",
        combined,
    ):
        return {"isOfficialFormat": True, "detectedFormat": "cambridge_cie"}
    if re.search(
        r"(?i)\b(?:pearson\s+edexcel|edexcel|aqa\b|ocr\b|wfm0\d|wma1\d|wph1\d|9ma0|7357/|do\s+not\s+write\s+in\s+this\s+area)\b",
        combined,
    ):
        return {"isOfficialFormat": True, "detectedFormat": "edexcel_aqa"}
    if re.search(
        r"(?i)\b(?:college\s+board|ap\s+central|ap®|scoring\s+guidelines.*total\s+for\s+part)\b",
        combined,
    ) or ("total for part (a)" in combined.lower() and "scoring notes" in combined.lower()):
        return {"isOfficialFormat": True, "detectedFormat": "ap_college_board"}
    if re.search(
        r"(?i)\b(?:international\s+baccalaureate|ib\s+diploma|markscheme.*method\s+1.*\[\d+\s*marks?\])\b",
        combined,
    ):
        return {"isOfficialFormat": True, "detectedFormat": "ib_diploma"}
    if re.search(r"高考|普通高等学校招生全国统一考试|(?:一、选择题[\s\S]{0,200}二、(?:多项选择题|填空题))", combined):
        return {"isOfficialFormat": True, "detectedFormat": "gaokao"}

    # Official tabular Question | Scheme/Answer | Marks with standardized M1/A1/B1/dM1 codes
    has_official_ms_table = bool(
        re.search(r"(?im)^\s*\|?\s*(?:question|q)\s*\|\s*(?:scheme|answer|marking\s+instructions)\s*\|", mark_scheme_text or "")
        and len(re.findall(r"\b(?:d{1,2}M|M|A|B|R)[1-9](?:ft|F)?\b", mark_scheme_text or "")) >= 4
    )
    if has_official_ms_table:
        return {"isOfficialFormat": True, "detectedFormat": "edexcel_aqa"}

    return {"isOfficialFormat": False, "detectedFormat": "general_coursework"}
