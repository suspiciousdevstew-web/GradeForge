# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Smart deterministic + optional AI refinement extractor for exam paper metadata.

Extracts `paperCode`, `studentName`, `subject`, `examBoard`, `examSession`,
`paperTitle`, `uploadedAt`, `uploadedDate`, and `sourceFileNames` from both
scanned Page 1/2 content (including cover pages before stripping) and uploaded
student / mark-scheme / question-paper filenames.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

_GENERIC_STUDENT_NAMES = {"", "student", "unknown", "candidate", "name", "n/a"}
_GENERIC_PAPER_TITLES = {
    "",
    "assessment",
    "class assessment",
    "marked paper",
    "sample assessment",
    "paper",
    "untitled",
}
_GENERIC_SUBJECTS = {"", "general", "auto", "unknown", "other"}
_GENERIC_BOARDS = {"", "auto", "general", "unknown"}

# Boundary helpers that work cleanly with underscore-delimited filenames (`_` is \w).
_L = r"(?:^|[^A-Za-z0-9])"
_R = r"(?:[^A-Za-z0-9]|$)"

# Pearson Edexcel unit prefix → (canonical subject, display unit title).
_EDEXCEL_UNIT_INFO: dict[str, tuple[str, str]] = {
    "WMA11": ("Mathematics", "Pure Mathematics P1"),
    "WMA12": ("Mathematics", "Pure Mathematics P2"),
    "WMA13": ("Mathematics", "Pure Mathematics P3"),
    "WMA14": ("Mathematics", "Pure Mathematics P4"),
    "WME01": ("Mathematics", "Mechanics M1"),
    "WME02": ("Mathematics", "Mechanics M2"),
    "WME03": ("Mathematics", "Mechanics M3"),
    "WFM01": ("Further Mathematics", "Further Pure Mathematics F1"),
    "WFM02": ("Further Mathematics", "Further Pure Mathematics F2"),
    "WFM03": ("Further Mathematics", "Further Pure Mathematics F3"),
    "WST01": ("Mathematics", "Statistics S1"),
    "WST02": ("Mathematics", "Statistics S2"),
    "WST03": ("Mathematics", "Statistics S3"),
    "WDM01": ("Mathematics", "Decision Mathematics D1"),
    "WDM11": ("Mathematics", "Decision Mathematics D1"),
    "9MA0": ("Mathematics", "A-Level Mathematics"),
    "9FM0": ("Further Mathematics", "A-Level Further Mathematics"),
    "4MA1": ("Mathematics", "IGCSE Mathematics"),
}
for _i in range(11, 17):
    _EDEXCEL_UNIT_INFO[f"WCH{_i}"] = ("Chemistry", f"Chemistry Unit {_i - 10}")
    _EDEXCEL_UNIT_INFO[f"WPH{_i}"] = ("Physics", f"Physics Unit {_i - 10}")
    _EDEXCEL_UNIT_INFO[f"WBI{_i}"] = ("Biology", f"Biology Unit {_i - 10}")

# Cambridge International (CAIE) syllabus code → (subject, display title).
_CAIE_SYLLABUS_INFO: dict[str, tuple[str, str]] = {
    "9701": ("Chemistry", "Chemistry"),
    "9618": ("Computer Science", "Computer Science"),
    "9709": ("Mathematics", "Mathematics"),
    "9231": ("Further Mathematics", "Further Mathematics"),
    "9700": ("Biology", "Biology"),
    "9702": ("Physics", "Physics"),
    "9708": ("Economics", "Economics"),
    "0580": ("Mathematics", "IGCSE Mathematics"),
    "0606": ("Further Mathematics", "IGCSE Additional Mathematics"),
    "0620": ("Chemistry", "IGCSE Chemistry"),
    "0625": ("Physics", "IGCSE Physics"),
    "0478": ("Computer Science", "IGCSE Computer Science"),
}

_EDEXCEL_CODE_RE = re.compile(
    _L
    + r"(WMA1[1-4]|WME0[1-3]|WFM0[1-3]|WST0[1-3]|WDM(?:01|11)|WCH1[1-6]|WPH1[1-6]|WBI1[1-6]|9MA0|9FM0|4MA1)"
    + r"(?:[/_\-\s]+(0[1-4][A-Z]?|1[1-6][A-Z]?))?"
    + _R,
    re.IGNORECASE,
)

# CAIE filename style: 9701_s25_ms_21, 9618_s23_qp_12, 9709_w24_qp_32
_CAIE_FILE_CODE_RE = re.compile(
    _L
    + r"(9701|9618|9709|9231|9700|9702|9708|0580|0606|0620|0625|0478)"
    + r"[/_\-\s]+([smw])(\d{2})"
    + r"(?:[/_\-\s]+(?:qp|ms|in|er|gt|sf|paper|p))?"
    + r"(?:[/_\-\s]+(\d{1,2}))?"
    + _R,
    re.IGNORECASE,
)

# CAIE slash / underscore paper style: 9701/23, 9618/12, 9709_32
_CAIE_SLASH_CODE_RE = re.compile(
    _L
    + r"(9701|9618|9709|9231|9700|9702|9708|0580|0606|0620|0625|0478)"
    + r"[/_\-]+(\d{2})"
    + _R,
    re.IGNORECASE,
)

# AQA / OCR / generic GCE codes
_AQA_OCR_CODE_RE = re.compile(
    _L + r"(7357|7367|7405|7408|7517|H240|H245|H432|H446|H556)(?:[/_\-]+(0?\d[A-Z]?))?" + _R,
    re.IGNORECASE,
)

# AP exam codes / labels
_AP_SUBJECT_RE = re.compile(
    _L
    + r"AP[\s_\-]+(Calculus\s*(?:AB|BC)|Chemistry|Physics\s*(?:1|2|C)?|Computer\s*Science\s*(?:A|Principles)?|Biology|Statistics|Macroeconomics|Microeconomics)"
    + _R,
    re.IGNORECASE,
)

_BOARD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Pearson Edexcel", re.compile(r"(?:pearson\s+edexcel|\bedexcel\b|\bial\b|international\s+advanced\s+level)", re.IGNORECASE)),
    ("Cambridge CAIE", re.compile(r"(?:cambridge\s+(?:assessment\s+)?international|\bcaie\b|\bcie\b|cambridge\s+as\s*(?:&|and)\s*a\s*level)", re.IGNORECASE)),
    ("College Board AP", re.compile(r"(?:college\s*board|\bap\s+(?:calculus|chemistry|physics|biology|statistics|computer\s+science))", re.IGNORECASE)),
    ("IB", re.compile(r"(?:international\s+baccalaureate|\bib\s+(?:diploma|maths|mathematics|chemistry|physics|biology))", re.IGNORECASE)),
    ("AQA", re.compile(_L + r"aqa" + _R, re.IGNORECASE)),
    ("OCR", re.compile(_L + r"ocr\s+(?:a\s*level|mathematics|chemistry|physics|computer\s+science|h\d{3})", re.IGNORECASE)),
)

_ISO_DATE_RE = re.compile(_L + r"(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])" + _R)
_COMPACT_YYMMDD_RE = re.compile(_L + r"(2[0-9])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])" + _R)
_YEAR_SESSION_RE = re.compile(
    _L
    + r"(20\d{2})[/_\-\s]+(may[/_\-\s]*jun(?:e)?|oct(?:ober)?[/_\-\s]*nov(?:ember)?|feb(?:ruary)?[/_\-\s]*mar(?:ch)?|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|jun(?:e)?|oct(?:ober)?|nov(?:ember)?|summer|winter|spring|autumn|0?[1-9]|1[0-2])"
    + _R,
    re.IGNORECASE,
)
_SESSION_YEAR_RE = re.compile(
    _L
    + r"(may[/_\-\s]*jun(?:e)?|oct(?:ober)?[/_\-\s]*nov(?:ember)?|feb(?:ruary)?[/_\-\s]*mar(?:ch)?|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|jun(?:e)?|oct(?:ober)?|nov(?:ember)?|summer|winter|spring|autumn)"
    + r"[/_\-\s]+(20\d{2})"
    + _R,
    re.IGNORECASE,
)
_MONTH_MAP = {
    "01": "January", "1": "January", "jan": "January", "january": "January",
    "02": "February", "2": "February", "feb": "February", "february": "February",
    "03": "March", "3": "March", "mar": "March", "march": "March",
    "04": "April", "4": "April", "apr": "April",
    "05": "May", "5": "May", "may": "May",
    "06": "June", "6": "June", "jun": "June", "june": "June",
    "07": "July", "7": "July", "jul": "July",
    "08": "August", "8": "August", "aug": "August",
    "09": "September", "9": "September", "sep": "September",
    "10": "October", "oct": "October", "october": "October",
    "11": "November", "nov": "November", "november": "November",
    "12": "December", "dec": "December", "december": "December",
    "summer": "Summer", "winter": "Winter", "spring": "Spring", "autumn": "Autumn",
}
_CAIE_SERIES_MAP = {"s": "May/June", "w": "Oct/Nov", "m": "Feb/Mar"}

_COVER_BOILERPLATE_RE = re.compile(
    r"(?:please\s+check|examination\s+details|centre\s+number|candidate\s+number|"
    r"instructions?|write\s+your\s+name|total\s+marks?|time\s*:|you\s+must\s+have|"
    r"turn\s+over|blank\s+page|do\s+not\s+write|paper\s+reference|surname|other\s+names|"
    r"capital\s+letters|black\s+ink|ball[\s\-]*point|calculator|fill\s+in\s+the\s+boxes|"
    r"international\s+advanced|pearson\s+edexcel|cambridge|syllabus|question\s+paper|"
    r"mark\s+scheme|signature|date\s+of\s+birth|school|class|teacher|examiner)",
    re.IGNORECASE,
)

# Tokens that frequently appear in exam/homework filenames and are NOT student names.
_FILENAME_STOPWORDS = {
    "script", "scripts", "completed", "marked", "answers", "answer", "ans", "scan", "scanned",
    "submission", "submissions", "student", "students", "candidate", "document", "doc",
    "paper", "qp", "ms", "in", "er", "gt", "sf", "qp1", "qp2", "ms1", "ms2", "mock",
    "pdf", "png", "jpg", "jpeg", "webp", "docx", "txt", "md", "run", "run1", "run2",
    "page", "pages", "part", "item", "all", "sorted", "final", "draft", "copy", "report",
    "gradeforge", "evaluation", "custom", "hw", "homework", "assignment", "test", "quiz",
    "exam", "midterm", "worksheet", "sheet", "sample", "practice", "review", "revision",
    "qk", "ial", "al", "as", "a2", "gce", "igcse", "gcse", "edexcel", "pearson", "caie",
    "cambridge", "cie", "aqa", "ocr", "ib", "ap", "college", "board",
    "maths", "math", "mathematics", "further", "pure", "mechanics", "statistics", "decision",
    "chemistry", "chem", "physics", "phys", "biology", "bio", "computer", "science", "sciences",
    "economics", "econ", "history", "english", "general", "humanities",
    "p1", "p2", "p3", "p4", "m1", "m2", "m3", "s1", "s2", "s3", "f1", "f2", "f3", "fp1", "fp2", "fp3", "d1",
    "jan", "january", "feb", "february", "mar", "march", "apr", "april", "may", "jun", "june",
    "jul", "july", "aug", "august", "sep", "sept", "september", "oct", "october", "nov", "november", "dec", "december",
    "summer", "winter", "spring", "autumn",
    "functions", "integration", "differentiation", "algebra", "trigonometry", "calculus",
    "vectors", "matrices", "complex", "numbers", "series", "sequences", "probability",
    "random", "variables", "distributions", "cumulative", "discrete", "continuous",
    "energy", "power", "work", "momentum", "kinematics", "statics", "dynamics", "projectiles",
    "equilibrium", "collisions", "moments", "centres", "mass", "centre", "motion", "graphs",
    "logarithms", "logarithmic", "exponentials", "rational", "modulus", "numerical", "methods",
    "and", "the", "for", "with", "from", "of", "to", "in", "by", "on", "at", "unit", "set", "class",
}

_SUBJECT_KEYWORD_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Further Mathematics", re.compile(r"(?:further\s+(?:pure\s+)?math|wfm0[1-3]|9231|9fm0|\bfp[1-3]\b)", re.IGNORECASE)),
    ("Computer Science", re.compile(r"(?:computer\s+science|\b9618\b|\b0478\b|\b7517\b|\bh446\b|pseudocode|binary\s+tree|logic\s+gate)", re.IGNORECASE)),
    ("Chemistry", re.compile(r"(?:chemistry|\b9701\b|\b0620\b|wch1[1-6]|\b7405\b|\bh432\b|enthalpy|stoichiometry|molar|organic\s+synthesis)", re.IGNORECASE)),
    ("Physics", re.compile(r"(?:physics|\b9702\b|\b0625\b|wph1[1-6]|\b7408\b|\bh556\b|quantum|electromagnetic|wavelength|refraction)", re.IGNORECASE)),
    ("Biology", re.compile(r"(?:biology|\b9700\b|wbi1[1-6]|photosynthesis|mitosis|enzyme|allele|ribosome)", re.IGNORECASE)),
    ("Economics", re.compile(r"(?:economics|\b9708\b|elasticity|aggregate\s+demand|monetary\s+policy|gdp)", re.IGNORECASE)),
    ("Mathematics", re.compile(r"(?:mathematics|\bmaths?\b|wma1[1-4]|wme0[1-3]|wst0[1-3]|wdm(?:01|11)|\b9709\b|\b0580\b|\b0606\b|calculus|integration|differentiation|projectile|distribution|binomial)", re.IGNORECASE)),
)


def _is_generic(val: Any, generic_set: set[str]) -> bool:
    return str(val or "").strip().lower() in generic_set


def _clean_date_iso(raw: Any) -> tuple[str, str]:
    """Return (iso_timestamp, YYYY-MM-DD) defaulting to current UTC time when empty/invalid."""
    text = str(raw or "").strip()
    if text:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
        if m:
            return text, m.group(1)
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            iso = dt.astimezone(timezone.utc).isoformat(timespec="seconds")
            return iso, iso[:10]
        except ValueError:
            pass
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return now_iso, now_iso[:10]


def _normalize_session_label(raw_tok: str) -> str:
    low = re.sub(r"[\s_\-]+", "/", str(raw_tok or "").strip().lower())
    if low in {"may/jun", "may/june"}:
        return "May/June"
    if low in {"oct/nov", "october/nov", "oct/november", "october/november"}:
        return "Oct/Nov"
    if low in {"feb/mar", "february/mar", "feb/march", "february/march"}:
        return "Feb/Mar"
    return _MONTH_MAP.get(low.strip("/"), raw_tok.strip().title())


def _extract_cover_and_header_text(
    spatial_pages: Optional[list[dict[str, Any]]],
    *,
    max_pages: int = 2,
    max_chars: int = 3500,
) -> str:
    """Read lines & printedBlocks from the first pages INCLUDING cover pages (`isCoverPage == True`)."""
    if not spatial_pages:
        return ""
    chunks: list[str] = []
    for pg in list(spatial_pages)[:max_pages]:
        if not isinstance(pg, dict):
            continue
        pg_lines: list[str] = []
        for blk in pg.get("printedBlocks") or []:
            if isinstance(blk, dict):
                t = str(blk.get("text") or "").strip()
                if t:
                    pg_lines.append(t)
        for ln in pg.get("lines") or []:
            if isinstance(ln, dict):
                t = str(ln.get("text") or "").strip()
                if t and t not in pg_lines:
                    pg_lines.append(t)
        if pg_lines:
            chunks.append("\n".join(pg_lines))
        else:
            raw_pt = str(pg.get("pageText") or pg.get("rawText") or "").strip()
            if raw_pt:
                chunks.append(raw_pt)
    return "\n\n".join(chunks)[:max_chars]


def _parse_code_board_subject_from_text(
    text: str,
) -> tuple[str, str, str, str, str]:
    """Return (paper_code, exam_board, subject, unit_title, session_hint)."""
    if not text:
        return "", "", "", "", ""

    # 1. Pearson Edexcel
    m_ed = _EDEXCEL_CODE_RE.search(text)
    if m_ed:
        unit = m_ed.group(1).upper()
        comp = (m_ed.group(2) or "").upper()
        if not comp and unit.startswith(("WMA", "WME", "WFM", "WST", "WDM", "WCH", "WPH", "WBI")):
            code = f"{unit}/01"
        elif comp:
            code = f"{unit}/{comp}"
        else:
            code = unit
        subj, unit_title = _EDEXCEL_UNIT_INFO.get(unit, ("Mathematics", unit))
        return code, "Pearson Edexcel", subj, unit_title, ""

    # 2. CAIE filename format (e.g. 9618_s23_ms_12)
    m_cf = _CAIE_FILE_CODE_RE.search(text)
    if m_cf:
        syl = m_cf.group(1)
        series_ch = m_cf.group(2).lower()
        yy = m_cf.group(3)
        comp = m_cf.group(4) or ""
        code = f"{syl}/{comp.zfill(2)}" if comp else syl
        subj, unit_title = _CAIE_SYLLABUS_INFO.get(syl, ("General", syl))
        session_hint = f"{_CAIE_SERIES_MAP.get(series_ch, '')} 20{yy}".strip()
        return code, "Cambridge CAIE", subj, unit_title, session_hint

    # 3. CAIE slash/underscore format (e.g. 9701/23)
    m_cs = _CAIE_SLASH_CODE_RE.search(text)
    if m_cs:
        syl = m_cs.group(1)
        comp = m_cs.group(2)
        subj, unit_title = _CAIE_SYLLABUS_INFO.get(syl, ("General", syl))
        return f"{syl}/{comp}", "Cambridge CAIE", subj, unit_title, ""

    # 4. AQA / OCR
    m_ao = _AQA_OCR_CODE_RE.search(text)
    if m_ao:
        base = m_ao.group(1).upper()
        comp = (m_ao.group(2) or "").upper()
        code = f"{base}/{comp}" if comp else base
        board = "OCR" if base.startswith("H") else "AQA"
        subj = "Mathematics"
        if base in {"7405", "H432"}:
            subj = "Chemistry"
        elif base in {"7408", "H556"}:
            subj = "Physics"
        elif base in {"7517", "H446"}:
            subj = "Computer Science"
        elif base in {"7367", "H245"}:
            subj = "Further Mathematics"
        return code, board, subj, f"{board} {code}", ""

    # 5. AP exams
    m_ap = _AP_SUBJECT_RE.search(text)
    if m_ap:
        ap_subj_raw = re.sub(r"[_\s]+", " ", m_ap.group(1)).strip().title()
        low = ap_subj_raw.lower()
        subj = "Mathematics"
        if "chem" in low:
            subj = "Chemistry"
        elif "phys" in low:
            subj = "Physics"
        elif "bio" in low:
            subj = "Biology"
        elif "computer" in low:
            subj = "Computer Science"
        code_slug = re.sub(r"[^A-Z0-9]+", "-", f"AP {ap_subj_raw}".upper()).strip("-")
        return code_slug, "College Board AP", subj, f"AP {ap_subj_raw}", ""

    return "", "", "", "", ""


def _detect_board_only(text: str) -> str:
    for board_name, pat in _BOARD_PATTERNS:
        if pat.search(text):
            return board_name
    return ""


def _detect_subject_only(text: str) -> str:
    for subj, pat in _SUBJECT_KEYWORD_RULES:
        if pat.search(text):
            return subj
    return ""


def _extract_exam_session(text: str) -> str:
    if not text:
        return ""
    m_iso = _ISO_DATE_RE.search(text)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_ys = _YEAR_SESSION_RE.search(text)
    if m_ys:
        yr = m_ys.group(1)
        sess = _normalize_session_label(m_ys.group(2))
        return f"{sess} {yr}".strip()
    m_sy = _SESSION_YEAR_RE.search(text)
    if m_sy:
        sess = _normalize_session_label(m_sy.group(1))
        yr = m_sy.group(2)
        return f"{sess} {yr}".strip()
    m_compact = _COMPACT_YYMMDD_RE.search(text)
    if m_compact:
        return f"20{m_compact.group(1)}-{m_compact.group(2)}-{m_compact.group(3)}"
    return ""


def _clean_candidate_value(raw: str) -> str:
    val = re.sub(r"[\s_|]+", " ", str(raw or "")).strip(" :-.,;/_|[]()")
    if not val or len(val) < 2 or len(val) > 64:
        return ""
    if _COVER_BOILERPLATE_RE.search(val):
        return ""
    # Reject pure digits or strings with excessive digits (candidate numbers/barcodes).
    if re.fullmatch(r"[\d\s\-/]+", val):
        return ""
    if sum(ch.isdigit() for ch in val) > 1:
        return ""
    # Require mostly letters or CJK characters.
    alpha_or_cjk = sum(1 for ch in val if ch.isalpha() or ("\u4e00" <= ch <= "\u9fff"))
    if alpha_or_cjk < 2:
        return ""
    return val


def _extract_student_name_from_content(text: str) -> str:
    """Extract handwritten/printed candidate name from cover sheets or header labels."""
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    surname = ""
    other_names = ""
    for idx, ln in enumerate(lines[:60]):
        m_sur = re.match(r"^(?:surname|family\s+name)\s*[:\-]?\s*(.*)$", ln, re.IGNORECASE)
        if m_sur:
            cand = _clean_candidate_value(m_sur.group(1))
            if not cand and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if not re.match(r"^(?:other\s+names?|first\s+name|centre|candidate|paper|instructions?)", nxt, re.IGNORECASE):
                    cand = _clean_candidate_value(nxt)
            if cand:
                surname = cand
            continue
        m_oth = re.match(r"^(?:other\s+names?|first\s+name|given\s+names?)\s*[:\-]?\s*(.*)$", ln, re.IGNORECASE)
        if m_oth:
            cand = _clean_candidate_value(m_oth.group(1))
            if not cand and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if not re.match(r"^(?:surname|centre|candidate|paper|instructions?|you\s+must)", nxt, re.IGNORECASE):
                    cand = _clean_candidate_value(nxt)
            if cand:
                other_names = cand
            continue

    if surname and other_names:
        combined = f"{other_names} {surname}".strip()
        if combined.isascii():
            return combined.title()
        return combined
    if surname:
        return surname.title() if surname.isascii() else surname

    explicit_re = re.compile(
        r"^(?:candidate\s*name|student\s*name|full\s*name|name|姓名|学生姓名|考生姓名)\s*[:：\-]\s*(.+)$",
        re.IGNORECASE,
    )
    for ln in lines[:50]:
        m_ex = explicit_re.match(ln)
        if m_ex:
            cand = _clean_candidate_value(m_ex.group(1))
            if cand:
                return cand.title() if cand.isascii() else cand
    return ""


def _tokenize_stem(file_name: str) -> list[str]:
    stem = Path(str(file_name or "")).stem
    # Remove ISO dates, compact dates, paper codes, and CAIE series codes first.
    cleaned = _ISO_DATE_RE.sub(" ", stem)
    cleaned = _EDEXCEL_CODE_RE.sub(" ", cleaned)
    cleaned = _CAIE_FILE_CODE_RE.sub(" ", cleaned)
    cleaned = _CAIE_SLASH_CODE_RE.sub(" ", cleaned)
    cleaned = _AQA_OCR_CODE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\b(?:20\d{2}|2[0-9](?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))\b", " ", cleaned)
    cleaned = re.sub(r"[_\-\.\s()\[\]]+", " ", cleaned)
    return [tok for tok in cleaned.split() if tok]


def _extract_student_name_from_filenames(
    student_file_names: list[str],
    reference_file_names: list[str],
) -> str:
    """Infer a student name from student script filename(s), stripping exam/unit/date boilerplate."""
    if not student_file_names:
        return ""
    ref_tokens = {tok.lower() for fn in reference_file_names for tok in _tokenize_stem(fn)}
    candidates: list[str] = []

    for fn in student_file_names:
        tokens = _tokenize_stem(fn)
        kept: list[str] = []
        for tok in tokens:
            low = tok.lower()
            if low in _FILENAME_STOPWORDS or low in ref_tokens:
                continue
            if re.fullmatch(r"\d+", tok):
                continue
            if re.fullmatch(r"[qQ]\d+[a-zA-Z]?", tok) or re.fullmatch(r"item\d+", low):
                continue
            if re.fullmatch(r"0\d[a-zA-Z]?", tok):
                continue
            # Require alphabetic ASCII >= 2 chars or CJK >= 1 char.
            is_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in tok)
            if not is_cjk and (not tok.isalpha() or len(tok) < 2):
                continue
            kept.append(tok)
        if not kept:
            continue
        # When trailing tokens remain after stripping exam metadata, the name is almost always the last 1-3 words.
        pick = kept[-3:] if len(kept) <= 3 else kept[-2:]
        joined = " ".join(pick).strip()
        if joined:
            if joined.isascii():
                joined = " ".join(p.title() if p.islower() or p.isupper() else p for p in joined.split())
            candidates.append(joined)

    if not candidates:
        return ""
    # Prefer the shortest clean non-empty candidate (most likely just the person's name).
    best = min(candidates, key=lambda s: (len(s.split()) > 3, len(s)))
    return best


def _extract_custom_hw_topic(file_names: list[str]) -> str:
    for fn in file_names:
        m = re.search(r"custom[_\-\s]*hw[_\-\s]*(?:20\d{2}-\d{2}-\d{2}[_\-\s]*)?(.+?)(?:[_\-\s]*(?:ms|qp|script|completed|marked))?$", Path(fn).stem, re.IGNORECASE)
        if not m:
            continue
        raw = m.group(1)
        # Drop unit/code tokens & student names only loosely by keeping known topic tokens or short segment.
        parts = [p for p in re.split(r"[_\-\s]+", raw) if p and not re.fullmatch(r"\d+", p)]
        topic_parts: list[str] = []
        for p in parts:
            low = p.lower()
            if low in {"script", "ms", "qp", "completed", "marked"}:
                break
            topic_parts.append(p)
        if len(topic_parts) >= 2:
            return " ".join(topic_parts[:4]).replace("  ", " ").strip()
    return ""


def _synthesize_paper_title(
    *,
    paper_code: str,
    unit_title: str,
    subject: str,
    exam_session: str,
    file_names: list[str],
) -> str:
    is_custom_hw = any(re.search(r"custom[_\-\s]*hw", fn, re.IGNORECASE) for fn in file_names)
    base_label = unit_title or (subject if not _is_generic(subject, _GENERIC_SUBJECTS) else "")
    if is_custom_hw:
        topic = _extract_custom_hw_topic(file_names)
        head = f"{paper_code} · Custom HW" if paper_code else "Custom HW"
        if topic and topic.lower() not in head.lower():
            head = f"{head} {topic}"
        return f"{head} ({exam_session})" if exam_session else head
    if paper_code and base_label:
        title = f"{paper_code} · {base_label}" if paper_code.lower() not in base_label.lower() else base_label
    elif paper_code:
        title = paper_code
    elif base_label:
        title = base_label
    else:
        return "Assessment"
    if exam_session:
        return f"{title} ({exam_session})"
    return title


def _dedupe_filenames(names: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for n in names:
        clean = str(n or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def extract_paper_metadata_deterministic(
    *,
    student_file_names: Optional[list[str]] = None,
    mark_scheme_file_names: Optional[list[str]] = None,
    question_paper_file_names: Optional[list[str]] = None,
    marker_specs_file_names: Optional[list[str]] = None,
    spatial_pages: Optional[list[dict[str, Any]]] = None,
    student_text: str = "",
    mark_scheme_text: str = "",
    question_paper_text: str = "",
    user_student_name: str = "",
    user_paper_title: str = "",
    user_subject: str = "",
    user_exam_board: str = "",
    uploaded_at: Optional[str] = None,
) -> dict[str, Any]:
    """Deterministically extract structured paper metadata from filenames & scanned content."""
    s_files = _dedupe_filenames(student_file_names or [])
    ms_files = _dedupe_filenames(mark_scheme_file_names or [])
    qp_files = _dedupe_filenames(question_paper_file_names or [])
    spec_files = _dedupe_filenames(marker_specs_file_names or [])
    ref_files = [*ms_files, *qp_files, *spec_files]
    all_files = _dedupe_filenames([*s_files, *ms_files, *qp_files, *spec_files])

    iso_uploaded, date_uploaded = _clean_date_iso(uploaded_at)
    cover_text = _extract_cover_and_header_text(spatial_pages, max_pages=2, max_chars=3500)
    content_blob = "\n\n".join(
        t[:3500] for t in (cover_text, mark_scheme_text, question_paper_text, student_text) if t and str(t).strip()
    )
    fn_blob_primary = "\n".join([*ms_files, *qp_files, *s_files])

    # Extract code, board, subject & unit title (prefer filenames first, then cover/content headers).
    paper_code, exam_board, subject_det, unit_title, session_hint = _parse_code_board_subject_from_text(fn_blob_primary)
    from_fn = bool(paper_code or exam_board)
    from_content = False
    if not paper_code:
        c_code, c_board, c_subj, c_unit, c_sess = _parse_code_board_subject_from_text(content_blob)
        if c_code:
            paper_code = c_code
            from_content = True
        if not exam_board and c_board:
            exam_board = c_board
            from_content = True
        if not subject_det and c_subj:
            subject_det = c_subj
            from_content = True
        if not unit_title and c_unit:
            unit_title = c_unit
        if not session_hint and c_sess:
            session_hint = c_sess

    if not exam_board:
        exam_board = _detect_board_only(fn_blob_primary)
        if exam_board:
            from_fn = True
        else:
            exam_board = _detect_board_only(content_blob)
            if exam_board:
                from_content = True

    if not subject_det:
        subject_det = _detect_subject_only(fn_blob_primary)
        if subject_det:
            from_fn = True
        else:
            subject_det = _detect_subject_only(content_blob)
            if subject_det:
                from_content = True

    exam_session = session_hint or _extract_exam_session(fn_blob_primary) or _extract_exam_session(content_blob)

    # Student name: prefer explicit user input; else cover sheet labeled field; else student filename.
    explicit_student = str(user_student_name or "").strip()
    if not _is_generic(explicit_student, _GENERIC_STUDENT_NAMES):
        student_name = explicit_student
    else:
        student_from_cover = _extract_student_name_from_content(cover_text or student_text[:2500])
        if student_from_cover:
            student_name = student_from_cover
            from_content = True
        else:
            student_from_fn = _extract_student_name_from_filenames(s_files, ref_files)
            if student_from_fn:
                student_name = student_from_fn
                from_fn = True
            else:
                student_name = "Student"

    # Subject & Exam Board: respect explicit user choices when non-generic.
    explicit_subject = str(user_subject or "").strip()
    if not _is_generic(explicit_subject, _GENERIC_SUBJECTS):
        final_subject = explicit_subject
    else:
        final_subject = subject_det or "General"

    explicit_board = str(user_exam_board or "").strip()
    if not _is_generic(explicit_board, _GENERIC_BOARDS):
        final_board = explicit_board
    else:
        final_board = exam_board

    # Paper title: respect explicit user title when non-generic.
    explicit_title = str(user_paper_title or "").strip()
    if not _is_generic(explicit_title, _GENERIC_PAPER_TITLES):
        final_title = explicit_title
    else:
        final_title = _synthesize_paper_title(
            paper_code=paper_code,
            unit_title=unit_title,
            subject=final_subject,
            exam_session=exam_session,
            file_names=all_files,
        )

    if from_fn and from_content:
        src = "filename+content"
    elif from_content:
        src = "content"
    elif from_fn:
        src = "filename"
    else:
        src = "default"

    return {
        "studentName": student_name,
        "paperTitle": final_title,
        "paperCode": paper_code,
        "subject": final_subject,
        "examBoard": final_board,
        "examSession": exam_session,
        "uploadedAt": iso_uploaded,
        "uploadedDate": date_uploaded,
        "sourceFileNames": all_files,
        "metadataSource": src,
    }


def _strip_json_fences(raw: str) -> str:
    txt = str(raw or "").strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*```$", "", txt)
    m = re.search(r"\{[\s\S]*\}", txt)
    return m.group(0) if m else txt


def _can_run_live_ai_metadata() -> bool:
    """Return True only when a live provider is configured and `_post_json` is NOT test-patched."""
    try:
        from . import api_config

        post_fn = api_config._post_json
        if getattr(post_fn, "__module__", "") != api_config.__name__:
            return False
        cfg = api_config.load_api_config()
        provider = str(cfg.get("provider") or "").strip().lower()
        if provider == "local_vlm":
            return False
        if not provider:
            return False
        api_key = str(cfg.get("apiKey") or "").strip()
        return bool(api_key)
    except Exception:
        return False


def extract_paper_metadata_with_ai(
    base_meta: dict[str, Any],
    *,
    student_file_names: Optional[list[str]] = None,
    mark_scheme_file_names: Optional[list[str]] = None,
    question_paper_file_names: Optional[list[str]] = None,
    cover_text: str = "",
    mark_scheme_text: str = "",
    cover_page_png: Optional[bytes] = None,
    user_student_name: str = "",
    user_paper_title: str = "",
    user_subject: str = "",
    user_exam_board: str = "",
    force_ai: bool = False,
) -> dict[str, Any]:
    """Optionally refine unresolved metadata fields with a single lightweight structured AI call."""
    merged = dict(base_meta)
    missing_student = _is_generic(merged.get("studentName"), _GENERIC_STUDENT_NAMES) and _is_generic(user_student_name, _GENERIC_STUDENT_NAMES)
    missing_code = not str(merged.get("paperCode") or "").strip()
    missing_board = _is_generic(merged.get("examBoard"), _GENERIC_BOARDS) and _is_generic(user_exam_board, _GENERIC_BOARDS)
    missing_subject = _is_generic(merged.get("subject"), _GENERIC_SUBJECTS) and _is_generic(user_subject, _GENERIC_SUBJECTS)

    if not (missing_student or missing_code or missing_board or missing_subject):
        return merged
    if not force_ai and not _can_run_live_ai_metadata():
        return merged

    try:
        from .api_config import call_api_chat

        prompt = json.dumps(
            {
                "task": "Extract exam metadata from filenames and cover/header text. Return JSON only.",
                "schema": {
                    "studentName": "candidate name or empty string",
                    "paperCode": "official code like WMA13/01 or 9701/21 or empty string",
                    "examBoard": "Pearson Edexcel | Cambridge CAIE | College Board AP | IB | AQA | OCR | empty string",
                    "subject": "Mathematics | Further Mathematics | Chemistry | Physics | Biology | Computer Science | Economics | Humanities | General",
                    "examSession": "e.g. May/June 2025 or January 2026 or empty string",
                    "paperTitle": "concise title or empty string",
                },
                "studentFiles": list(student_file_names or [])[:6],
                "markSchemeFiles": list(mark_scheme_file_names or [])[:4],
                "questionPaperFiles": list(question_paper_file_names or [])[:4],
                "coverAndHeaderText": str(cover_text or "")[:1800],
                "markSchemeHeader": str(mark_scheme_text or "")[:900],
            },
            ensure_ascii=False,
        )
        images = [cover_page_png] if (cover_page_png and missing_student) else None
        raw_reply, _meta = call_api_chat(
            prompt,
            system_prompt=(
                "You are a precise academic exam metadata extractor. Return strictly a single JSON object "
                "with keys studentName, paperCode, examBoard, subject, examSession, paperTitle. "
                "Leave unknown fields as empty strings; never guess fake student names."
            ),
            max_tokens=320,
            expect_json=True,
            reasoning_effort_override="low",
            images=images,
        )
        parsed = json.loads(_strip_json_fences(raw_reply))
        if not isinstance(parsed, dict):
            return merged
    except Exception:
        return merged

    updated = False
    if missing_student:
        ai_stu = _clean_candidate_value(str(parsed.get("studentName") or ""))
        if ai_stu:
            merged["studentName"] = ai_stu
            updated = True
    if missing_code:
        ai_code = str(parsed.get("paperCode") or "").strip()[:32]
        if ai_code and re.search(r"[A-Za-z0-9]{3,}", ai_code):
            merged["paperCode"] = ai_code
            updated = True
    if missing_board:
        ai_board = str(parsed.get("examBoard") or "").strip()[:48]
        if ai_board and not _is_generic(ai_board, _GENERIC_BOARDS):
            merged["examBoard"] = ai_board
            updated = True
    if missing_subject:
        ai_subj = str(parsed.get("subject") or "").strip()[:48]
        if ai_subj and not _is_generic(ai_subj, _GENERIC_SUBJECTS):
            merged["subject"] = ai_subj
            updated = True
    if not merged.get("examSession"):
        ai_sess = str(parsed.get("examSession") or "").strip()[:40]
        if ai_sess:
            merged["examSession"] = ai_sess
            updated = True
    if _is_generic(user_paper_title, _GENERIC_PAPER_TITLES) and _is_generic(merged.get("paperTitle"), _GENERIC_PAPER_TITLES):
        ai_title = str(parsed.get("paperTitle") or "").strip()[:96]
        if ai_title:
            merged["paperTitle"] = ai_title
            updated = True

    if updated:
        merged["metadataSource"] = "ai_refined"
    return merged


def resolve_paper_metadata(
    *,
    student_file_names: Optional[list[str]] = None,
    mark_scheme_file_names: Optional[list[str]] = None,
    question_paper_file_names: Optional[list[str]] = None,
    marker_specs_file_names: Optional[list[str]] = None,
    spatial_pages: Optional[list[dict[str, Any]]] = None,
    student_text: str = "",
    mark_scheme_text: str = "",
    question_paper_text: str = "",
    user_student_name: str = "",
    user_paper_title: str = "",
    user_subject: str = "",
    user_exam_board: str = "",
    uploaded_at: Optional[str] = None,
    allow_ai: bool = True,
    force_ai: bool = False,
) -> dict[str, Any]:
    """Run deterministic metadata extraction followed by optional gated AI refinement."""
    base = extract_paper_metadata_deterministic(
        student_file_names=student_file_names,
        mark_scheme_file_names=mark_scheme_file_names,
        question_paper_file_names=question_paper_file_names,
        marker_specs_file_names=marker_specs_file_names,
        spatial_pages=spatial_pages,
        student_text=student_text,
        mark_scheme_text=mark_scheme_text,
        question_paper_text=question_paper_text,
        user_student_name=user_student_name,
        user_paper_title=user_paper_title,
        user_subject=user_subject,
        user_exam_board=user_exam_board,
        uploaded_at=uploaded_at,
    )
    if not allow_ai:
        return base
    cover_text = _extract_cover_and_header_text(spatial_pages, max_pages=2, max_chars=1800) or student_text[:1800]
    cover_png = None
    if spatial_pages and isinstance(spatial_pages[0], dict):
        raw_png = spatial_pages[0].get("pngBytes")
        if isinstance(raw_png, (bytes, bytearray)) and raw_png:
            cover_png = bytes(raw_png)
    return extract_paper_metadata_with_ai(
        base,
        student_file_names=student_file_names,
        mark_scheme_file_names=mark_scheme_file_names,
        question_paper_file_names=question_paper_file_names,
        cover_text=cover_text,
        mark_scheme_text=mark_scheme_text,
        cover_page_png=cover_png,
        user_student_name=user_student_name,
        user_paper_title=user_paper_title,
        user_subject=user_subject,
        user_exam_board=user_exam_board,
        force_ai=force_ai,
    )


def backfill_history_metadata(row: dict[str, Any]) -> dict[str, Any]:
    """Deterministically populate missing v6.2 metadata fields on a legacy history record."""
    if not isinstance(row, dict):
        return {}
    audit = row.get("audit") if isinstance(row.get("audit"), dict) else {}
    docs = row.get("extractedDocuments") or []
    s_files: list[str] = []
    ms_files: list[str] = []
    qp_files: list[str] = []
    for d in docs:
        if not isinstance(d, dict):
            continue
        fn = str(d.get("fileName") or "").strip()
        role = str(d.get("role") or "").strip().lower()
        if not fn:
            continue
        if role == "mark_scheme":
            ms_files.append(fn)
        elif role == "question_paper":
            qp_files.append(fn)
        elif role == "student_paper":
            s_files.append(fn)

    stored_sources = row.get("sourceFileNames") or audit.get("sourceFileNames") or []
    if isinstance(stored_sources, list):
        for fn in stored_sources:
            fn_s = str(fn or "").strip()
            if fn_s and fn_s not in s_files and fn_s not in ms_files and fn_s not in qp_files:
                s_files.append(fn_s)

    existing_title = str(row.get("paperTitle") or audit.get("paperTitle") or "").strip()
    existing_code = str(row.get("paperCode") or audit.get("paperCode") or "").strip()
    existing_board = str(row.get("examBoard") or audit.get("examBoard") or "").strip()
    existing_session = str(row.get("examSession") or audit.get("examSession") or "").strip()
    existing_uploaded = str(row.get("uploadedAt") or audit.get("uploadedAt") or row.get("createdAt") or "").strip()
    iso_up, date_up = _clean_date_iso(existing_uploaded)

    # Run deterministic parse across title + doc names when any key field is missing.
    det = extract_paper_metadata_deterministic(
        student_file_names=s_files or ([existing_title] if existing_title else []),
        mark_scheme_file_names=ms_files,
        question_paper_file_names=qp_files,
        student_text=existing_title,
        user_student_name=str(row.get("studentName") or ""),
        user_paper_title=existing_title,
        user_subject=str(row.get("subject") or ""),
        user_exam_board=existing_board,
        uploaded_at=iso_up,
    )
    return {
        "paperCode": existing_code or det["paperCode"],
        "examBoard": existing_board or det["examBoard"],
        "examSession": existing_session or det["examSession"],
        "uploadedAt": iso_up,
        "uploadedDate": str(row.get("uploadedDate") or audit.get("uploadedDate") or date_up)[:10],
        "sourceFileNames": _dedupe_filenames([*s_files, *ms_files, *qp_files]),
        "metadataSource": str(row.get("metadataSource") or audit.get("metadataSource") or det["metadataSource"]),
    }
