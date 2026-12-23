# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional, Sequence
from .mark_budget import (
    compute_criteria_mark_code_budget,
)
from .rag import CJK_RE, tokenize as _base_tokenize


QUESTION_RE = re.compile(
    r"^\s*(?:"
    r"(?:q(?:uestion)?|problem|prob|exercise|ex|task|item)\.?\s*([1-9][0-9]?\*?(?:\.[1-9][0-9]?|[a-z](?![a-z])|\([a-z0-9ivx]+\)|（[a-z0-9ivx]+）)*|[A-H](?=\s*[:.)\-|\s]))"
    r"|(?:part|section|row|criterion|criteria|dimension)\.?\s*([1-9][0-9]?|[A-H](?![a-z]))(?=\s*(?:[:.)\-|]|\s+\S|$))"
    r"|第\s*([1-9][0-9]?|[一二三四五六七八九十]{1,3})\s*[题问部分节]"
    r"|([1-9][0-9]?\*?(?:\s*[.．、:]?\s*(?:\([a-z0-9ivx]+\)|（[a-z0-9ivx]+）))+)"
    r"|([1-9][0-9]?\.[1-9][0-9]?)(?=\s*(?:[:)\-|]|\s+[A-Za-z\u4e00-\u9fff(\[]))"
    r"|([1-9][0-9]?[a-z]?\*?)(?=\s*(?:[:)\-|、．]|\.(?!\d)))"
    r"|(\([a-h]\)\s*\([ivx]{1,4}\)|\([ivx]{1,4}\)|\([a-z]\)|（[1-9][0-9]?）|\([1-9]\)(?=\s+[A-Za-z\u4e00-\u9fff\\])|（[a-h]）|[a-z](?=\)))"
    r")\s*[:).\-|、．]?\s*(.*)$",
    re.IGNORECASE,
)


BARE_QUESTION_WITH_MARKS_RE = re.compile(
    r"^\s*([1-9][0-9]?[a-z]?)\s+([A-Za-z\u4e00-\u9fff].+)$"
)


_NAMED_ANALYTIC_CRITERION_LINE_RE = re.compile(
    r"^\s*(?:[-•*]\s*)?"
    r"([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff/&,\-\s]{1,36}?)"
    r"\s*(?:\(\s*(?:0\s*[–\-]\s*)?([1-9][0-9]?(?:\.[0-9]{1,2})?)\s*(?:marks?|pts?|points?|分|%)\s*\)"
    r"|\[\s*(?:0\s*[–\-]\s*)?([1-9][0-9]?(?:\.[0-9]{1,2})?)\s*(?:marks?|pts?|points?|分|%)?\s*\])"
    r"\s*[:\-|]?\s*(.*)$",
    re.IGNORECASE,
)


NON_QUESTION_START_WORDS = (
    "mark",
    "marks",
    "pt",
    "pts",
    "point",
    "points",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "january",
    "february",
    "march",
    "april",
    "cm",
    "mm",
    "km",
    "kg",
    "mg",
    "ml",
    "hz",
    "kb",
    "mb",
    "gb",
    "min",
    "mins",
    "sec",
    "secs",
    "hour",
    "hours",
    "year",
    "years",
    "day",
    "days",
    "percent",
    "level",
    "levels",
    "band",
    "bands",
    "tier",
    "ao",
)


MARK_RE = re.compile(
    r"(?<!\+)(?:\[|\(|（|\b)(?:0\s*[–\-to]+\s*|0(?:\s*,\s*\d+)+\s*,?\s*or\s+)?([0-9]+(?:\.[0-9]{1,2})?)\s*(?:marks?|pts?|points?|分)(?:\]|\)|）|\b)?"
    r"|(?:\bout of\s+)([0-9]+(?:\.[0-9]{1,2})?)\b"
    r"|(?:\(|\[)\s*/\s*([1-9][0-9]?(?:\.[0-9]{1,2})?)\s*(?:marks?|pts?|points?|分)?\s*(?:\)|\])"
    r"|\bmax(?:imum)?\s*(?:score|marks?|pts?|points?)?\s*[:=]\s*([1-9][0-9]?(?:\.[0-9]{1,2})?)\b",
    re.IGNORECASE,
)


QUESTION_COMMAND_RE = re.compile(
    r"^(?:q(?:uestion)?\.?\s*)?(?:[1-9][0-9]?(?:\s*[a-z](?![a-z])|\s*\([a-z0-9ivx]+\))*|(?:\([a-z0-9ivx]+\)\s*)+|[a-z]\))?\s*[:.)\-]?\s*"
    r"(?:state(?!\s+(?:of|that\s+it|is|was|are))|describe|explain|identify|give\s+(?:one|two|three|four|an?\b|your\s+answer|examples?|reasons?)|calculate|complete(?:\s+the\s+(?:flowchart|flow\s+chart|table|diagram|chart|graph|grid|tree|venn))?|fill\s+in|trace|shade|draw|write\s+(?:down|an?\b|the\b)|define|compare|discuss|evaluate|assess|examine|analy[sz]e|to\s+what\s+extent|comment\s+on|distinguish|show\s+(?:that|the\s+result|your\s+working)|determine|hence\s+find|find(?:\s+(?:the[a-z]*|an?|dx\b|dy\b|f\b|g\b))?|hence|prove|solve|verify|sketch|plot|label|annotate|match|connect|classify|predict|construct|express|deduce|simplify|differentiate|integrate|factori[sz]e|expand|use\s+algebra|tick|circle|select(?!\s+(?:\*|distinct\b|count\b|sum\b|[a-z0-9_.,\s]+\bfrom\b))|name|outline|suggest|justify|convert|indicate)\b",
    re.IGNORECASE,
)


BOILERPLATE_LINE_PATTERNS = (
    re.compile(r"\bcambridge\b", re.IGNORECASE),
    re.compile(r"\binternational\b.*\b(?:education|as\s*&?\s*a\s*level|a\s*level|advanced\s+level|examinations?)\b", re.IGNORECASE),
    re.compile(r"\bucLES\b|\b©\s*ucLES\b|\bpearson\s*education\b", re.IGNORECASE),
    re.compile(r"\b(?:may|june|november|october|january)\s*/?\s*(?:june|november)?\s*20\d{2}\b", re.IGNORECASE),
    re.compile(r"\bpaper\s+0?\d+\b", re.IGNORECASE),
    re.compile(r"\bsyllabus\b|\bmark\s+scheme\b|\bgrade\s+threshold\b|\bpublications?\s+code\b", re.IGNORECASE),
    re.compile(r"\bpage\s+\d+\s+(?:of|/)\s+\d+\b", re.IGNORECASE),
    re.compile(r"^\s*(?:syllabus\s+|paper\s+|component\s+)?(?<!\.)\d{4}\s*[/_\-]\s*\d{1,2}(?:\s+(?:mark\s+scheme|paper|published|may|june|oct|nov|feb|mar)\b[^\n|]*)?\s*$", re.IGNORECASE),
    re.compile(r"(?:candidate|centre)\s*(?:number|name|surname)", re.IGNORECASE),
    re.compile(r"please\s*check\s*the\s*examination\s*details|instructions\s*to\s*candidates", re.IGNORECASE),
    re.compile(r"\badditional\s+materials\b|\bno\s+additional\s+materials\b", re.IGNORECASE),
    re.compile(r"read\s*these\s*instructions|answer\s*all\s*questions", re.IGNORECASE),
    re.compile(r"answer\s*(?:all\s*(?:the\s*)?|the\s*)?questions?\s*in\s*the\s*spaces?\s*provided", re.IGNORECASE),
    re.compile(r"write\s*your\s*answers?\s*in\s*the\s*spaces?\s*provided|in\s*the\s*spaces?\s*provided|there\s*may\s*be\s*more\s*space\s*than\s*you\s*need", re.IGNORECASE),
    re.compile(r"show\s*sufficient\s*working\s*to\s*make\s*your\s*methods?\s*clear|answers?\s*without\s*working\s*may\s*not\s*gain", re.IGNORECASE),
    re.compile(r"inexact\s*answers?\s*should\s*be\s*given\s*to\s*three\s*significant\s*figures", re.IGNORECASE),
    re.compile(r"mathematical\s*formulae\s*and\s*statistical\s*tables", re.IGNORECASE),
    re.compile(r"there\s*are\s*\d+\s*questions?\s*in\s*this\s*question\s*paper", re.IGNORECASE),
    re.compile(r"the\s*total\s*mark\s*for\s*this\s*paper\s*is\s*\d+|maximum\s*mark\s*for\s*this\s*paper\s*is\s*\d+", re.IGNORECASE),
    re.compile(r"the\s*marks?\s*for\s*each\s*question\s*are\s*shown\s*in\s*brackets|use\s*this\s*as\s*a\s*guide\s*as\s*to\s*how\s*much\s*time", re.IGNORECASE),
    re.compile(r"read\s*each\s*question\s*carefully\s*before\s*you\s*start|try\s*to\s*answer\s*every\s*question|check\s*your\s*answers?\s*if\s*you\s*have\s*time", re.IGNORECASE),
    re.compile(r"if\s*you\s*change\s*your\s*mind\s*about\s*an?\s*answer|fill\s*in\s*the\s*boxes\s*at\s*the\s*top\s*of\s*this\s*page|use\s*black\s*ink\s*or\s*ball", re.IGNORECASE),
    re.compile(r"\bblank\s*page\b|\bturn\s*over\b", re.IGNORECASE),
    re.compile(r"\bscoring\s+guidelines\b.*\b(?:ap®?|college\s+board|20\d{2})\b|\bap®\b.*\bscoring\s+guidelines\b", re.IGNORECASE),
    re.compile(r"^\s*part\s+[a-c]\b.*\bgraphing\s+calculator\s+(?:required|not\s+allowed)\b", re.IGNORECASE),
    re.compile(r"total\s*for\s*(?:question\s*\d+|paper)\s*is\s*\d+(?:\s*[½¼¾])?\s*marks?", re.IGNORECASE),
    re.compile(r"\*[A-Z0-9]\d{4,}[A-Z0-9]*\*|[\uf0a0-\uf0af]{2,}|\bP\d{5}[A-Z]\b|\bP(?:\s+\d){5}\s+[A-Z]\b"),
    re.compile(r"\bW[A-Z]{2}\d{2}\s*[/_\-]\s*\d{2}\b|\bPAPER\s+TOTAL\s*:\s*\d+\b", re.IGNORECASE),
    re.compile(r"\bmaximum\s+raw\s+mark\b|\bgeneric\s+marking\s+principles\b", re.IGNORECASE),
    re.compile(r"^\s*(?:PMT|PUBLISHED|Instructions|Information|Advice|Pearson)\s*$", re.IGNORECASE),
    re.compile(r"(?:a2|as|igcse|ial)?\s*(?:further\s*)?mathematics[·\s]*(?:homework|classwork)|请在答题区内作答|成都.{0,6}学校|[狄球玖伙饮软邮]邦.{0,3}学校", re.IGNORECASE),
    re.compile(r"^\s*(?:202[0-9sSoO]{4,6}\s*[A-Za-z]{2,}(?:\s*\|\s*[A-Z0-9!/?\-]{1,14}){0,2}|\d{2,4}\s*Cha[rn]i?c[eo]\b.*|[A-Z0-9]{4}\s*-\s*[A-Z0-9]{5,8})\s*$", re.IGNORECASE),
    re.compile(r"^\s*https?://\S+\s*$|britishstudentroom\.wordpress\.com", re.IGNORECASE),
    re.compile(r"^\s*(?:[a-z0-9]{1,3}\s*\|\s*)?\d{1,2}\s*(?:[½¼¾]\s*)?(?:分\s*[a-z]{0,7}|(?:\d\s+)?mar[a-z]{1,4}s?)\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:[1-9]|1[0-9])\s*:\s*1[2-9]\s*$"),
    re.compile(r"^\s*(?:[1-9]|[12][0-9])\s*/\s*(?:[6-9]|[1-4][0-9])\s*$"),
)


_COVER_SIGNAL_PATTERNS = (
    re.compile(r"(?:candidate|centre)\s*(?:number|name|surname)|fill\s*in\s*the\s*boxes\s*at\s*the\s*top|check\s*the\s*examination\s*details", re.IGNORECASE),
    re.compile(r"answer\s*(?:all\s*(?:the\s*)?|the\s*)?questions?\s*in\s*the\s*spaces?\s*provided|there\s*may\s*be\s*more\s*space\s*than\s*you\s*need|use\s*black\s*ink\s*or\s*ball", re.IGNORECASE),
    re.compile(r"show\s*sufficient\s*working|answers?\s*without\s*working\s*may\s*not\s*gain|inexact\s*answers?\s*should\s*be\s*given\s*to\s*three\s*significant", re.IGNORECASE),
    re.compile(r"there\s*are\s*\d+\s*questions?\s*in\s*this\s*question\s*paper|the\s*total\s*mark\s*for\s*this\s*paper\s*is\s*\d+|maximum\s*mark\s*for\s*this\s*paper\s*is\s*\d+", re.IGNORECASE),
    re.compile(r"mathematical\s*formulae\s*and\s*statistical\s*tables|the\s*marks?\s*for\s*each\s*question\s*are\s*shown\s*in\s*brackets|use\s*this\s*as\s*a\s*guide\s*as\s*to\s*how\s*much\s*time", re.IGNORECASE),
    re.compile(r"read\s*each\s*question\s*carefully\s*before\s*you\s*start|try\s*to\s*answer\s*every\s*question|check\s*your\s*answers?\s*if\s*you\s*have\s*time|if\s*you\s*change\s*your\s*mind\s*about\s*an?\s*answer", re.IGNORECASE),
    re.compile(r"instructions\s*to\s*candidates|do\s*not\s*open\s*this\s*(?:examination\s*|question\s*)?paper\s*until|\bP\d{5}[A-Z]\b", re.IGNORECASE),
)


_REAL_COVER_EXEMPT_QUESTION_LINE_RE = re.compile(
    r"^\s*(?:q(?:uestion)?\.?\s*)?([1-9][0-9]?)(?:\s*[.)]\s*(?:\|\s*)?[A-Za-z(]|\s*\([a-hivx]{1,4}\)\s+\S|\s+(?:Use|Find|Show|Prove|Given|Solve|Hence|Determine|Calculate|State|Write|Express|Evaluate|Differentiate|Integrate|Sketch|Complete|Describe|Explain)\b)",
)


def is_exam_cover_or_instruction_page_text(text: str) -> bool:
    """Return True when a page block is an exam cover / instructions / test-description page (full or cropped)."""
    if not text or not text.strip():
        return False
    hits = sum(1 for pat in _COVER_SIGNAL_PATTERNS if pat.search(text))
    if hits < 2:
        # Also catch cropped bottom-of-cover pages with 'Information' + 'Advice' + Pearson/paper-ref/turn-over
        has_info_advice = bool(re.search(r"(?im)^\s*Information\b", text) and re.search(r"(?im)^\s*Advice\b", text))
        if not (has_info_advice and hits >= 1):
            return False
    for raw_ln in text.splitlines():
        s = raw_ln.strip()
        if not s or s.startswith("--- "):
            continue
        if any(bp.search(s) for bp in BOILERPLATE_LINE_PATTERNS):
            continue
        if re.match(r"^\s*\d+\s*(?:hours?|hrs?|minutes?|mins?)\b", s, re.IGNORECASE):
            continue
        if _REAL_COVER_EXEMPT_QUESTION_LINE_RE.match(s):
            return False
    return True


_PAGE_BLOCK_SPLIT_RE = re.compile(r"(?m)(?=^\s*---\s*(?:PDF\s+PAGE\s+\d+|BOOKLET\s+[A-Z]+\s+PAGE)\b[^\n]*---\s*$)")


def strip_exam_cover_page_blocks(text: str) -> str:
    """Strip any exam cover/instruction page blocks from multi-page extracted student script text."""
    if not text or not text.strip():
        return text
    parts = [p for p in _PAGE_BLOCK_SPLIT_RE.split(text) if p.strip()]
    if len(parts) <= 1:
        return "" if is_exam_cover_or_instruction_page_text(text) else text
    kept = [p for p in parts if not is_exam_cover_or_instruction_page_text(p)]
    return "\n\n".join(p.strip() for p in kept).strip()


BOILERPLATE_TOKENS = {
    "cambridge",
    "international",
    "ucLES".lower(),
    "page",
    "paper",
    "june",
    "may",
    "november",
    "october",
    "candidate",
    "centre",
    "syllabus",
    "level",
    "advanced",
    "copyright",
    "blank",
    "turn",
    "over",
    "marking",
    "generic",
    "principles",
    "descriptor",
    "descriptors",
    "awarded",
    "marks",
    "9618",
    "2023",
    "2024",
    "2025",
    "2026",
}


STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "are",
    "was",
    "were",
    "have",
    "has",
    "had",
    "must",
    "should",
    "student",
    "answer",
    "answers",
    "mark",
    "marks",
    "scheme",
    "question",
    "credit",
    "allow",
    "accept",
    "award",
    "point",
    "points",
    "correct",
    "incorrect",
    "method",
    "shown",
    "working",
    "because",
    "therefore",
    "where",
    "when",
    "what",
    "which",
    "will",
    "can",
    "not",
    "one",
    "two",
    "three",
    "给分",
    "评分",
    "得分",
    "答案",
    "题目",
    "分点",
}


def _is_binary_table_data_row(line: str) -> bool:
    """Detect truth-table / binary data rows like '1 | 0 | 0 | 1' so they aren't mistaken for Question 1."""
    if "|" not in line:
        return False
    cells = [re.sub(r"[\[\]*_`]+", "", c).strip() for c in line.split("|") if c.strip()]
    if len(cells) >= 3 and all(re.fullmatch(r"[01TFtf?]", c) for c in cells):
        return True
    return False


_COMBINED_ROMAN_SUB_RE = re.compile(
    r"^\s*((?:[1-9][0-9]?)?\s*\([a-h]\))\s*\([ivx]+\)\s*(?:\+|&|and)\s*\([ivx]+\)\s*[:.)\-|]?\s*(.*)$",
    re.IGNORECASE,
)


_ALT_SCHEME_LINE_RE = re.compile(
    r"^\s*(?:alt(?:ernative)?(?:\s+method|\s+from\b[^\n|;]*|\s*\([^)]*\)|\s+by\b|\s+sim\b[^\n|;]*|\s*[1-9])?|way\s*(?:[2-9]|[1-9][0-9])|method\s*(?:[2-9]|[1-9][0-9])|"
    r"(?:[1-9][0-9]?\s*)?\([a-h]\)\s*(?:alt(?:ernative)?(?:\s*[1-9])?|way\s*(?:[2-9]|[1-9][0-9])|method\s*(?:[2-9]|[1-9][0-9])))\b\s*[:.)\-|;]?\s*(.*)$",
    re.IGNORECASE,
)


_NOTES_HEADER_RE = re.compile(r"^\s*(?:examiner\s+|scoring\s+|general\s+scoring\s+)?notes?\s*:?\s*$", re.IGNORECASE)


_GENERAL_MS_PREAMBLE_HEADER_RE = re.compile(
    r"^\s*(?:general\s+instructions\s+for\s+marking|general\s+marking\s+guidance|general\s+principles\s+for\s+.*?\bmarking|general\s+abbreviations|general\s+scoring\s+notes|mark\s+scheme\s+instructions\s+to\s+examiners|key\s+to\s+mark\s+(?:types|scheme\s+abbreviations))\b",
    re.IGNORECASE,
)


_EDEXCEL_SUBPART_TOTAL_RE = re.compile(r"^\s*\(([1-9][0-9]?)\)\s*$")


_AP_SUBPART_TOTAL_LINE_RE = re.compile(
    r"^\s*(?:\|\s*)?total\s+for\s+part\s+\(?([a-hivx0-9]+)\)?\s*[|:\-]?\s*([1-9][0-9]?(?:\.[0-9]{1,2})?)\s*(?:points?|pts?|marks?|分)?\s*(?:\|\s*)?$",
    re.IGNORECASE,
)


_MAIN_QUESTION_TOTAL_LINE_RE = re.compile(
    r"^\s*[\(\[]?\s*(?:total(?:\s+for\s+(?:question|problem|task|paper)\s*\d*)?(?:\s+is)?\s*[|:\-]?\s*[1-9][0-9]{0,2}(?:\.[05])?(?:\s*(?:marks?|points?|pts?|分))?|[1-9][0-9]?\s*(?:marks?|points?|pts?))\s*[\)\]]?\s*$",
    re.IGNORECASE,
)


_PIPE_MARK_CODE_CELL_RE = re.compile(
    r"^(?:\(?(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?\)?(?:\s+|\s*[,;/+]\s*)?)+$",
    re.IGNORECASE,
)


_PIPE_SUBPART_MARKS_TAIL_RE = re.compile(
    r"(?:^|[;\s]|(?<=(?:M|A|B|R|E|C)[1-9])|(?<=ft)|(?<=oe)|(?<=dep)|(?<=cso)|(?<=cao)|(?<=isw)|(?<=\*))\(([1-9][0-9]?)\)(?:\s*;\s*(?:total\b|\([1-9][0-9]?\s*(?:marks?|points?|pts?)\))[^\n]*)?\s*$",
    re.IGNORECASE,
)


_PIPE_TOTAL_MARKS_TAIL_RE = re.compile(
    r"(?:^|[;|\s])[\(\[]?\s*(?:total(?:\s+for\s+(?:question|problem)\s+\d+)?(?:\s+is)?\s*[|:\-]?\s*([1-9][0-9]{0,2})(?:\s*(?:marks?|points?|pts?|分))?|\(\s*([1-9][0-9]?)\s*(?:marks?|points?|pts?)\s*\))\s*[\)\]]?\s*$",
    re.IGNORECASE,
)


_CONT_Q_CELL_RE = re.compile(
    r"^(?:(?:q(?:uestion)?|problem|prob|exercise|task)\.?\s*)?([1-9][0-9]?\.?(?:\s*\([a-z0-9ivx]+\))*)\s*cont(?:inued|\.?)\b\s*[;:.]?\s*(.*)$",
    re.IGNORECASE,
)


_PRIMARY_WAY1_TAG_RE = re.compile(r"(?:^|[;\s])(?:way|method)\s*1\b\s*[;:.]?", re.IGNORECASE)


_ALT_IN_Q_CELL_RE = re.compile(
    r"^(?:((?:[1-9][0-9]?\s*)?(?:\([a-z0-9ivx]+\))+|[1-9][0-9]?)\s*[;:\s]+\s*)?"
    r"((?:alt(?:ernative)?(?:\s*\([a-z0-9ivx]+\)|\s+method|\s+from\b[^\n|;]*|\s+sim\.?(?:\s*equations?)?|\s*[1-9])?|(?:way|method)\s*(?:[2-9]|[1-9][0-9]))(?:\b|(?=\())\s*.*)$",
    re.IGNORECASE,
)


def _is_algebraic_false_question_token(cand_q: str, remainder: str, raw_line: str) -> bool:
    """Return True when a regex-matched question token ('45', '9', '12A') is actually math algebra."""
    q_up = cand_q.strip().upper()
    rem = (remainder or "").strip()
    explicit_q_prefix = bool(re.match(r"^\s*q(?:uestion)?\b", raw_line or "", re.IGNORECASE))
    if not explicit_q_prefix:
        m_num = re.match(r"^([1-9][0-9]?)([A-Z]?)$", q_up)
        if m_num:
            q_int = int(m_num.group(1))
            q_suf = m_num.group(2)
            if q_int > 35:
                return True
            # e.g. '12a - 5b + (5a + 12b)i' -> cand_q='12A', remainder='- 5b ...'
            if q_suf and re.match(r"^[-+*/=^]\s*[0-9a-z(]", rem, re.IGNORECASE):
                return True
            # e.g. '9 - 8k = ...', '1 = S In ...' -> cand_q='9' or '1', remainder starts with binary operator (NOT '7. -4/3' unary negative fraction!)
            if not q_suf and re.match(r"^(?:[=+*/÷×<>≤≥≈≠≡^]|[-−]\s+(?=[0-9a-z(\[])|[-+*/^]\s*\d+[a-z(])", rem, re.IGNORECASE):
                return True
    return False


def _sum_primary_mark_codes(criteria_lines: Sequence[object]) -> float:
    """Compute primary mark-code budget while distinguishing ordinal M1..Mk codes from weighted B2/M1/A1 codes."""
    return compute_criteria_mark_code_budget(criteria_lines)[0]


_LOR_BAND_OR_AO_LINE_RE = re.compile(
    r"^\s*(?:level\s*[0-6]|band\s*[0-6]|markband\s*[0-6]*|ao[1-5](?:\.[0-9a-z]+)?\b|indicative\s+content\b|一类卷|二类卷|三类卷|四类卷)\b",
    re.IGNORECASE,
)


_LOR_BAND_TOP_MARK_RE = re.compile(
    r"^\s*(?:level|band|markband)\s*[1-6]\s*[\(\[:\-]?\s*(?:\d+\s*[–\-to]+\s*)([1-9][0-9]?)\s*(?:marks?|pts?|points?)?",
    re.IGNORECASE,
)


_INLINE_MCQ_PAIR_RE = re.compile(
    r"^\s*(?:q(?:uestion)?\.?\s*)?([1-9][0-9]?)\s*(?:[:.)\-、．]\s*|\s+)\(?([A-E]{1,4})\)?\s*$",
    re.IGNORECASE,
)


_CN_NUM_MAP = {
    "一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
    "六": "6", "七": "7", "八": "8", "九": "9", "十": "10",
    "十一": "11", "十二": "12", "十三": "13", "十四": "14", "十五": "15",
    "十六": "16", "十七": "17", "十八": "18", "十九": "19", "二十": "20",
}


_CN_SECTION_BANNER_RE = re.compile(
    r"^\s*(?:第[一二三四五六七八九十]+部分|[一二三四五六七八九十]{1,2}\s*[、.．])\s*"
    r"(?:单项选择题|多项选择题|选择题|填空题|解答题|判断题|简答题|计算题|综合题|实验题|论述题|写作题|阅读理解)",
)


_CN_PER_ITEM_MARKS_RE = re.compile(r"每(?:小)?题\s*([0-9]+(?:\.[05])?)\s*分")


_CN_CUM_LEADER_SCORE_RE = re.compile(r"(?:……|\.{4,}|…{2,})\s*([0-9]+(?:\.[05])?)\s*分\s*$")


def _cn_numeral_to_str(token: str) -> str:
    t = token.strip()
    return _CN_NUM_MAP.get(t, t)


def tokenize(text: str) -> list[str]:
    return [
        token
        for token in _base_tokenize(text)
        if token not in STOPWORDS and token not in BOILERPLATE_TOKENS
    ]


def _question_heading_variants(question_number: str) -> list[str]:
    clean = str(question_number).strip()
    variants = [rf"{re.escape(clean)}(?![A-Za-z0-9])"]
    parts = [part for part in re.split(r"[().\s]+", clean) if part]
    if len(parts) >= 2:
        flexible = r"[\s.]*".join(rf"\(?{re.escape(part)}\)?" for part in parts)
        variants.append(rf"{flexible}(?![A-Za-z0-9])")
    compact = re.sub(r"[()\s]+", "", clean)
    if compact and compact != clean:
        variants.append(rf"{re.escape(compact)}(?![A-Za-z0-9])")
    dotted = ".".join(part for part in re.split(r"[()\s]+", clean) if part)
    if dotted and dotted != clean:
        variants.append(rf"{re.escape(dotted)}(?![A-Za-z0-9])")
    return list(dict.fromkeys(variants))


def question_heading_regex(question_number: str) -> re.Pattern[str]:
    alt = "|".join(_question_heading_variants(question_number))
    return re.compile(
        rf"(?im)^\s*(?:(?:#{{1,6}}\s+|\|\s*|\*{{1,2}}|[-–—]+\s*))*?(?:"
        rf"(?:q(?:uestion)?|problem|prob|exercise|ex|task|item|part|section|row|criterion|criteria)\.?\s*\(?(?:{alt})\)?\s*(?:\*{{1,2}}\s*)?(?:[:)\-–—|、．]|\.(?!\d)|\s|$)"
        rf"|第\s*(?:{alt})\s*[题问部分节]\s*(?:[:)\-–—|、．]|\s|$)"
        rf"|[\(（](?:{alt})[\)）]\s*(?:\*{{1,2}}\s*)?(?:[:)\-–—|、．]|\.(?!\d)|\s|$)"
        rf"|(?:{alt})\s*(?:\*{{1,2}}\s*)?(?:[:)\-–—|、．]|\.(?!\d))"
        rf"|(?:{alt})(?:\*{{1,2}})?(?=\s+(?![0-9=+\-−*/÷×<>≤≥≈≠≡^|]|(?:marks?|pts?|points?|分|may|june|july|august|september|october|november|december|january|february|march|april|cm|mm|kg|mg|ml|hz|kb|mb|gb)\b))"
        rf")"
    )


_MAIN_ARTICLE_FALSE_SUB_RE = re.compile(r"^\s*(?:(?i:q(?:uestion)?|problem|prob|exercise|task)\.?\s*)?([1-9][0-9]?)\s*A\s+[a-z]{2,}")


_MAIN_ONLY_HEADING_RE = re.compile(
    r"^\s*(?:(?i:q(?:uestion)?|problem|prob|exercise|ex|task|item)\.?\s*|第\s*)?([1-9][0-9]?)(?:\s*题)?(?:"
    r"A(?=\s+[a-z]{2,})"
    r"|\s*(?:[:、．]|\.(?![\d.])|\)(?=\s+(?:[A-Z\u4e00-\u9fff]|\([a-h1-9]\)|\([ivx]{1,4}\))|\s*$))"
    r"|\s*\|\s*(?=[A-Z\u4e00-\u9fff]|\([a-h1-9]\)|\([ivx]{1,4}\))"
    r"|\s+[-–—]\s+(?=[A-Z\u4e00-\u9fff]|\([a-h1-9]\))"
    r"|\s+(?:[A-Z\u4e00-\u9fff]|\([a-h1-9]\)|\([ivx]{1,4}\))"
    r"|\s*$)"
)


_REL_ALPHA_SUB_RE = re.compile(
    r"^\s*(?:[.·•]\s*)?(?:[\(（]([a-h1-9])[\)）]|([a-h])\))\s*(?:\(([ivx1lI]{1,4})\))?(?:\s+|[:.\-|、．]|(?=[0-9A-Za-z\u4e00-\u9fff(\[\\+\-−√])|$)",
    re.IGNORECASE,
)


_REL_ROMAN_SUB_RE = re.compile(
    r"^\s*(?:[.·•]\s*)?(?:\(([ivx]{1,4})\)|([ivx]{1,4})\))(?:\s+|[:.\-|]|(?=[0-9A-Za-z(\[\\+\-−√])|$)",
    re.IGNORECASE,
)


_OCR_ROMAN_CONFUSION_RE = re.compile(
    r"^\s*\(([1lI|]{1,3}|[iIl1]{2,3})\)(?:\s+|[:.\-|]|$)",
)


_OCR_ALPHA_A_CONFUSION_RE = re.compile(
    r"^\s*\(([9@])\)(?:\s+|[:.\-|]|$)",
)


_TRAILING_MARK_BADGE_RE = re.compile(
    r"(?:[.\-_|…\s]{2,}|\s*\|\s*|\s+)\[\s*(?:total\s*:?\s*)?\d+(?:\.\d+)?(?:\s*marks?)?\s*\]\s*$"
    r"|(?:\s+)\(\s*\d+(?:\.\d+)?\s*marks?\s*\)\s*$",
    re.IGNORECASE,
)


_PURE_DOTS_AND_MARK_RE = re.compile(
    r"^\s*(?:[.\-_…|:]|\s)*(?:\[\s*\d+(?:\.\d+)?(?:\s*marks?)?\s*\]|\(\s*\d+(?:\.\d+)?\s*marks?\s*\)|\[\d+|\d+\])\s*$",
    re.IGNORECASE,
)


def strip_trailing_mark_bracket(line: str) -> str:
    """Strip trailing exam mark badges like '.. [1]' or '| [2]' while keeping any student answer before them."""
    s = (line or "").strip()
    if not s or _PURE_DOTS_AND_MARK_RE.match(s):
        return ""
    if not _TRAILING_MARK_BADGE_RE.search(s):
        return s
    cleaned = _TRAILING_MARK_BADGE_RE.sub("", s).strip(" .…|_-\t")
    if _PURE_DOTS_AND_MARK_RE.match(cleaned):
        return ""
    return cleaned


def is_printed_stem_mark_terminator(line: str) -> bool:
    """
    Return True when a line ending in '[2]' or '(2 marks)' is the end of a printed question prompt sentence
    (e.g. 'Calculate the momentum of the trolley. [2]' or '...where g = 9.8 N kg^-1. [2]'),
    and False when it is a Cambridge write-on answer line ('.. [3]', '246 .. [1]', 'Answer. 2564 [2]').
    """
    s = (line or "").strip()
    if not s or _PURE_DOTS_AND_MARK_RE.match(s):
        return False
    has_std_mark = bool(
        re.search(r"(?:\[\s*(?:total\s*:?\s*)?\d+(?:\.\d+)?(?:\s*marks?)?\s*\]|\(\s*\d+(?:\.\d+)?\s*marks?\s*\))\s*$", s, re.I)
    )
    has_ocr1_mark = bool(re.search(r"(?<![.\s])[.?!:]\s*\[\s*[1Il]\s*\]\s*$", s))
    if not has_std_mark and not has_ocr1_mark:
        return False
    # Dotted or pipe-separated write-on answer lines like '246 .. [1]' or 'Answer. | 2564 | [2]'
    if re.search(r"(?:\.{2,}|…|\|)\s*\[\s*\d+\s*\]\s*$", s):
        return False
    core = re.sub(r"\s+\[\s*[1Il]\s*\]\s*$", "", s).strip(" .…|_-\t") if (has_ocr1_mark and not has_std_mark) else strip_trailing_mark_bracket(s)
    if re.match(r"^(?:answer|working|ans|sol(?:ution)?)\b", core, re.IGNORECASE):
        return False
    # Single sentence punctuation right before '[n]' (e.g. '...trolley. [2]', '...below. [1]')
    if re.search(r"(?<![.\s])[.?!:]\s*(?:\[\s*(?:\d|[1Il]\s*\])|\(\s*\d)", s) and len(re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]", core)) >= 2:
        return True
    if "=" in core:
        return False
    alpha_words = re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]", core)
    return len(alpha_words) >= 3


_LATEX_FORMATTING_NOISE_TOKENS = {
    "frac", "dfrac", "tfrac", "cfrac", "sqrt", "cdot", "times", "div",
    "left", "right", "mathrm", "mathbf", "mathit", "mathsf", "mathbb",
    "text", "textbf", "textit", "displaystyle", "textstyle", "scriptstyle",
    "operatorname", "begin", "end", "pmatrix", "bmatrix", "vmatrix", "matrix",
    "aligned", "align", "cases", "quad", "qquad", "hspace", "vspace", "overline",
    "underline", "hat", "bar", "vec", "tilde", "pm", "mp", "leq", "geq", "neq",
    "approx", "equiv", "implies", "rightarrow", "Rightarrow", "therefore",
}


def keywords(text: str, limit: int = 24) -> list[str]:
    # Exclude "Ignore ..." and "Do not accept / Reject ..." clauses and LaTeX formatting macros from positive keyword extraction
    positive_text = re.sub(
        r"(?i)(?:;\s*|\.\s+|\|\s*|\b)(?:ignore|do\s+not\s+(?:accept|allow|credit)|reject)\b[^.;|\n]*",
        " ",
        text or "",
    )
    positive_text = re.sub(r"\\[A-Za-z]+", " ", positive_text)
    positive_text = re.sub(r"\b(?:d{0,2}[MABC][1-9](?:ft|\*)?|ECF|FT|OWTTE|ORA|ISW|CAO|CSO|AWRT)\b", " ", positive_text, flags=re.IGNORECASE)
    counts = Counter(
        token
        for token in tokenize(positive_text)
        if _is_meaningful_keyword(token) and token.lower() not in _LATEX_FORMATTING_NOISE_TOKENS
    )
    if not counts:
        return []
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [word for word, _count in ranked[:limit]]


_MARKDOWN_STRIKE_SINGLELINE_RE = re.compile(r"(?<!~)~~(?!~)([^~\n]{1,600}?)(?<!~)~~(?!~)")


_MARKDOWN_STRIKE_MULTILINE_RE = re.compile(r"(?<!~)~~(?!~)(\S(?:[^~]|~(?!~)){0,600}?\S|\S)(?<!~)~~(?!~)")


_HTML_STRIKE_RE = re.compile(r"<(?:del|s|strike)\b[^>]*>([\s\S]{1,600}?)</(?:del|s|strike)>", re.IGNORECASE)


_BRACKET_CROSSED_RE = re.compile(
    r"\[(?:crossed[\s\-]*out|struck[\s\-]*through|scribbled[\s\-]*out|cancelled)\s*(?::\s*([^\]]*))?\]"
    r"|\(crossed[\s\-]*out\s*:\s*([^)]*)\)",
    re.IGNORECASE,
)


_COMBINING_STRIKE_RE = re.compile(r"\S*[\u0335\u0336\u0337\u0338]+\S*")


def strip_crossed_out_text_markup(text: str) -> tuple[str, list[str]]:
    """
    Detect and strip crossed-out / struck-through / cancelled markup (`~~...~~`, `<del>`, `<s>`,
    `<strike>`, `[Crossed out: ...]`, and Unicode combining strikethrough overlays `\u0335-\u0338`)
    while preserving single-tilde math notation (`X ~ B(n, p)`, `~3.14`).
    Returns `(cleaned_text, removed_snippets)`.
    """
    raw = str(text or "")
    if not raw:
        return "", []

    removed_snippets: list[str] = []

    def _record_and_drop(inner: Optional[str]) -> str:
        val = re.sub(r"\s+", " ", str(inner or "")).strip(" -:;\"'")
        if val:
            removed_snippets.append(val)
        return " "

    cleaned = _MARKDOWN_STRIKE_SINGLELINE_RE.sub(lambda m: _record_and_drop(m.group(1)), raw)
    if "~~" in cleaned:
        cleaned = _MARKDOWN_STRIKE_MULTILINE_RE.sub(lambda m: _record_and_drop(m.group(1)), cleaned)
    cleaned = _HTML_STRIKE_RE.sub(lambda m: _record_and_drop(m.group(1)), cleaned)
    cleaned = _BRACKET_CROSSED_RE.sub(lambda m: _record_and_drop(m.group(1) or m.group(2)), cleaned)
    if any(ch in cleaned for ch in "\u0335\u0336\u0337\u0338"):
        cleaned = _COMBINING_STRIKE_RE.sub(
            lambda m: _record_and_drop(re.sub(r"[\u0335\u0336\u0337\u0338]+", "", m.group(0))),
            cleaned,
        )

    out_lines: list[str] = []
    for ln in cleaned.splitlines():
        compact = re.sub(r"[ \t]{2,}", " ", ln).strip()
        if compact:
            out_lines.append(compact)
        elif out_lines and out_lines[-1] != "":
            out_lines.append("")
    final_clean = "\n".join(out_lines).strip()
    dedup_removed = list(dict.fromkeys(s for s in removed_snippets if s))
    return final_clean, dedup_removed


def extract_answer_evidence_text(text: str) -> tuple[str, int]:
    clean_no_cover = strip_exam_cover_page_blocks(text)
    removed = max(0, len([ln for ln in text.splitlines() if ln.strip()]) - len([ln for ln in clean_no_cover.splitlines() if ln.strip()]))
    clean_input, _crossed = strip_crossed_out_text_markup(clean_no_cover)
    removed += max(
        0,
        len([ln for ln in clean_no_cover.splitlines() if ln.strip()])
        - len([ln for ln in clean_input.splitlines() if ln.strip()]),
    )
    non_empty_lines = [raw_line.strip() for raw_line in clean_input.splitlines() if raw_line.strip()]
    kept: list[str] = []
    for idx_ln, line in enumerate(non_empty_lines):
        if _is_extraction_heading(line) or _is_likely_printed_question_line(line):
            removed += 1
            continue
        if re.fullmatch(r"([1-9]|[12][0-9])", line):
            prev_ln = non_empty_lines[idx_ln - 1] if idx_ln > 0 else ""
            next_ln = non_empty_lines[idx_ln + 1] if idx_ln + 1 < len(non_empty_lines) else ""
            near_page_boundary = (
                (bool(prev_ln) and (_is_extraction_heading(prev_ln) or any(p.search(prev_ln) for p in BOILERPLATE_LINE_PATTERNS)))
                or (bool(next_ln) and (_is_extraction_heading(next_ln) or any(p.search(next_ln) for p in BOILERPLATE_LINE_PATTERNS)))
            )
            if near_page_boundary:
                removed += 1
                continue
        elif _is_boilerplate_line(line):
            removed += 1
            continue
        kept.append(line)
    return "\n".join(kept).strip(), removed


def _round_half(value: float) -> float:
    return round(value * 2) / 2


def _minimum_required_matches(item_keywords: list[str], max_question_marks: float) -> int:
    if not item_keywords:
        return 1
    if len(item_keywords) == 1:
        return 1
    if max_question_marks <= 1 and len(item_keywords) <= 3:
        return 1
    return 2


def _is_meaningful_keyword(token: str) -> bool:
    lowered = str(token or "").strip().lower()
    if not lowered:
        return False
    if lowered in STOPWORDS or lowered in BOILERPLATE_TOKENS or lowered == "both":
        return False
    if re.fullmatch(r"\d+(?:\.\d+)?", lowered):
        return False
    if CJK_RE.search(lowered):
        return True
    if len(lowered) < 2:
        return False
    return True


def _is_boilerplate_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    # Only standalone 1-2 digit page numbers (NOT 3-8 digit numeric/binary student answers like '246', '2564', '1010')
    if re.fullmatch(r"([1-9]|[12][0-9])", stripped):
        return True
    if _PURE_DOTS_AND_MARK_RE.match(stripped):
        return True
    if re.fullmatch(
        r"(?:(?:february\s*/\s*march|may\s*/\s*june|october\s*/\s*november|january|february|march|may|june|october|november)\s+20\d{2}|published)",
        stripped,
        re.IGNORECASE,
    ):
        return True
    if "|" in stripped and re.match(r"^(?:(?:q(?:uestion)?\.?\s*)?(?:[1-9][0-9]?\*?(?:\.?\s*\([a-hivx1-9]+\))+(?=\s|\|)|[1-9][0-9]?\*?(?=\s*\|))|\([a-hivx1-9]+\)|\|\s*(?:d{0,2}[MABRC]|•|[0-9]))", stripped, re.IGNORECASE):
        return False
    return any(pattern.search(stripped) for pattern in BOILERPLATE_LINE_PATTERNS)


_COLLAPSED_PRINTED_PROMPT_RE = re.compile(
    r"(?i)(?:in\s*this\s*question\s*you\s*must\s*show|solutions\s*relying\s*(?:entirely\s*)?on\s*calculator|"
    r"(?:the|a)\s*(?:curve|line)(?:\s*[a-z])?\s*has\s*(?:parametric\s+)?equations?|the\s*functions?\s*[a-z](?:\s*and\s*[a-z])?\s*(?:is|are)\s*defined\s*by|"
    r"(?:the\s+)?point\s+[A-Z]\b[^\n]{0,40}\blies\s+on\b|"
    r"find\s*the\s*(?:exact\s+|set\s+of\s+)?(?:value|values|equation|coordinates?|range)|given\s*(?:also\s*)?that\b|"
    r"(?:where|and)\s*[a-z](?:\s*,\s*[a-z])*(?:\s*and\s*[a-z])?\s*(?:is|are)\s*(?:an?\s*)?(?:positive\s+)?(?:integers?|constants?|real)|"
    r"intersects?\s*the\s*[xy][\s\-]*axis|has\s*a\s*(?:minimum|maximum|stationary|turning)\s*point\s*at|"
    r"show\s*that(?:\s*the\s*equation)?|can\s*be\s*written\s*as|giving\s*your\s*answers?\s*to|(?:giving\s*)?your\s*answers?\s*to\s*\d+\s*(?:significant\s*figures?|decimal\s*places?|s\.?f\.?|d\.?p\.?)|"
    r"is\s*m[eo]delled\s*by\s*the\s*equation|according\s*to\s*the\s*model|(?:iteration|iterative)\s*formula|approximate\s*value\s*for|use\s+the\s+(?:equation|graph|results?)\s+(?:of\s+the\s+model\s+)?to\s+answer\s+parts?|"
    r"with\s*respect\s*to\s*[a-z]|in\s*simplest\s*form|in\s*terms\s*of\s*[a-z]|figure\s*\d+\s*shows\s*a\s*sketch|as\s*shown\s*in\s*(?:figure|fig\.?|diagram)\s*\d+|point\s*with\s*(?:minimum|maximum)\s*[xy][\s\-]*coordinate|"
    r"using\s*this\s*information|(?:figure|table)\s*\d+(?:\.\d+)?\s*(?:is|shows|gives)|^\s*(?:figure|table)\s*\d+(?:\.\d+)?\s*$|"
    r"^\s*[•◦▪●]\s*(?:has|cuts|meets|passes|touches|crosses|lies|is)\b|"
    r"(?:write\s+)?your\s+answers?\s+(?:clearly\s+)?(?:in\s+the\s+spaces?\s+)?below\b|"
    r"^\s*(?:第\s*(?:\d+\s*[题盟]?|[Il1rB]tem\s*\d+)|[Il1rB]tem\s*\d+).*\bQ\s*\d+\b|^\s*\([a-hivx]{1,4}\)\s*(?:find|show|solve|hence|given|use|using|write|express|determine|calculate|state|identify|describe|explain|complete|deduce|predict|suggest|the\s+[a-z]{3,}\s+(?:of|is|are|has|for|in)\b|the\s*shorthand|assembly\s*language|the\s*iteration|table\s*\d)|^\s*\([a-hq]\)\s*find\b|(?:identify|state|describe|explain|calculate|deduce|predict|suggest|complete)\s*(?:what|why|how|the\s*following)|same\s*group\s*of\s*the\s*periodic\s*table|shorthand\s*electronic\s*configuration|there\s*are\s*(?:two|three|four)\s*errors\s*in\s*the\s*script)"
)


def _is_likely_printed_question_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    core = strip_trailing_mark_bracket(stripped)
    if not core:
        return True
    # Preserve SQL queries ('SELECT ... FROM ...' / lines ending with ';') and code assignments
    if core.endswith(";") or re.match(r"^\s*select\b.*\bfrom\b", core, re.IGNORECASE) or re.match(r"^\s*SELECT\s+", core):
        return False
    # Never classify explicit lowercase 'a) ...' / 'b) ...' student math derivations as printed stems
    if re.match(r"^\s*[a-h]\s*\)\s*[^\s]", core) and ("=" in core or "->" in core or "=>" in core):
        return False
    lowered = core.lower()
    if _COLLAPSED_PRINTED_PROMPT_RE.search(core):
        return True
    if core.endswith("?") and QUESTION_COMMAND_RE.match(core):
        return True
    if QUESTION_COMMAND_RE.match(core) and (
        core.endswith(":")
        or len(tokenize(core)) >= 2
        or any(phrase in lowered for phrase in ("the following", "below", "in the space", "table", "diagram"))
    ):
        return True
    return False


def _is_extraction_heading(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("--- ") and stripped.endswith(" ---")


_MARKS_HEADER_CELL_WORDS = {
    "marks", "mark", "points", "pts", "point", "score", "max", "max points",
    "max marks", "max score", "weight", "weighting", "scoring", "分值", "分数", "满分", "权重",
}


_ANALYTIC_FIRST_COL_WORDS = {
    "criterion", "criteria", "dimension", "category", "rubric", "component", "aspect",
    "reporting category", "scoring criteria", "评分项", "评分维度", "评分标准", "项目", "维度",
}


_PERCENT_WEIGHT_RE = re.compile(
    r"(?:\(|\[|\|\s*|^\s*)([1-9][0-9]?(?:\.[0-9]+)?)\s*%(?:\)|\]|\s*\||\s*$)"
)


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
