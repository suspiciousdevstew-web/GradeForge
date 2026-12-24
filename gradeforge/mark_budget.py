# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Authoritative Mark Budget & Mark-Scheme Algebra Engine (`gradeforge.mark_budget`)."""

from __future__ import annotations

import re
from typing import Any, Literal, Optional, Sequence

from .schemas import AtomicMarkPoint, PointDecision, RubricItem
from .utils import round_half


_WORD_NUM_MAP: dict[str, int] = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}

_DECLARED_PAPER_MAX_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?im)^\s*\|?\s*maximum\s+(?:raw\s+)?mark\b(?:\s*\|\s*|\s*[:=]\s*|\s+)([1-9][0-9]{1,2}(?:\.[05])?)\b"),
    re.compile(r"(?i)\b(?:the\s+)?(?:total|maximum)\s+(?:number\s+of\s+)?marks?\s+for\s+(?:this|the)\s+paper\s+is\s*[:=]?\s*([1-9][0-9]{1,2}(?:\.[05])?)\b"),
    re.compile(r"(?im)^\s*paper\s+total\s*[:=]\s*([1-9][0-9]{1,2}(?:\.[05])?)\b"),
    re.compile(r"(?i)\btotal\s+for\s+paper\s*(?:[:=|]|\bis\b)\s*([1-9][0-9]{1,2}(?:\.[05])?)\s*(?:marks?)?\b"),
    re.compile(r"(?i)(?:^|\|\s*)(?:total\s+marks?|满分|总分)\s*[：:=]\s*([1-9][0-9]{1,2}(?:\.[05])?)\b"),
    re.compile(r"(?i)\b[1-9][0-9]?\s+items?\s*[•·|]\s*([1-9][0-9]{1,2}(?:\.[05])?)\s*marks?\b"),
)

_MAIN_TOTAL_FOOTER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\(\s*total\s+for\s+question\s+([1-9][0-9]?)\s+is\s+([1-9][0-9]?)\s*marks?\s*\)"),
    re.compile(r"(?i)\[\s*total\s*:\s*([1-9][0-9]?)\s*\]"),
)

_PROSE_EXPLICIT_CAP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:1|one)\s+mark\s+(?:each\s+)?(?:to\s+)?max(?:imum)?\s+(one|two|three|four|five|six|[1-9][0-9]?)\b"
    ),
    re.compile(
        r"(?i)\bto\s+max(?:imum)?\s+(one|two|three|four|five|six|[1-9][0-9]?)(?:\s*marks?)?\b"
    ),
    re.compile(
        r"(?i)\bany\s+(one|two|three|four|five|six|[1-9])\s+(?:from|of|points?|reasons?|features?|examples?|ways?|factors?|advantages?|disadvantages?|differences?|similarities?)\b"
    ),
    re.compile(
        r"(?i)\ball\s+(?:three|four|five|[3-6])\s+for\s+(one|two|three|four|[1-4])\s+marks?\b"
    ),
    re.compile(
        r"(?i)\b(?:two|three|[23])\s+correct\s+for\s+one\s+mark\s*,\s*all\s+(?:three|four|five|[3-6])\s+for\s+(two|three|[23])\s+marks?\b"
    ),
)

_PARTIAL_THRESHOLD_RE = re.compile(
    r"(?i)\b(?:any\s+)?(?P<p_cnt>one|two|three|four|[1-4])(?:\s+(?:points?|correct))?\s*(?:=|for)\s*(?P<p_mk>one|1)(?:\s*marks?)?\s*[,;]\s*all\s+(?P<f_cnt>three|four|five|six|[3-6])(?:\s+(?:points?|correct))?\s*(?:=|for)\s*(?P<f_mk>two|three|[23])(?:\s*marks?)?\s*:?"
)
_ALL_N_FOR_K_RE = re.compile(
    r"(?i)\ball\s+(?P<f_cnt>two|three|four|five|six|[2-6])\s+for\s+(?P<f_mk>one|two|three|[1-3])\s+marks?\s*:?"
)

# Back-references to earlier mark codes inside prose ('values from M1', 'ecf from M1', 'score a maximum of B1M0A0')
_BACKREF_CODE_CONTEXT_RE = re.compile(
    r"(?i)\b(?:from|in|of|for|after|see|using|awarded|earned|given|implies|imply|maximum\s+of|max\s+of|score(?:s)?\s+a?\s*max(?:imum)?\s+of)\s+"
    r"(?:\(?(?:d{1,2}M|M|A|B|R|E|C|SC)[0-9](?:ft|F|cao|cso|oe|isw|dep|\*)?\)?[\s,/+-]*)+"
)
_ZERO_SCORE_PATTERN_RE = re.compile(
    r"(?i)\b(?:[d]{0,2}[MAB][01]){2,6}\b"
)
_CODE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9/\\])(?P<prefix>d{1,2}M|M|A|B|R|E|C|SC)(?P<num>[1-9])(?P<suffix>ft|F|cao|cso|oe|isw|dep|\*)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Cover-page boilerplate detector (prevents CAIE/Edexcel cover instructions from becoming 'Item 1: max=60')
_COVER_PREAMBLE_BOILERPLATE_RE = re.compile(
    r"(?i)(?:it\s+shows\s+the\s+basis\s+on\s+which\s+examiners\s+were\s+instructed\s+to\s+award\s+marks"
    r"|generic\s+marking\s+principles"
    r"|these\s+general\s+marking\s+principles\s+must\s+be\s+applied"
    r"|this\s+mark\s+scheme\s+is\s+published\s+as\s+an\s+aid"
    r"|cambridge\s+international\s+will\s+not\s+enter\s+into\s+discussions"
    r"|examiners\s+must\s+mark\s+the\s+first\s+candidate"
    r"|mark\s+scheme\s+notes\s+for\s+examiners)"
)

# Top-level alternative route block separator ('OR', 'Way 2', 'Method 2', 'Alternative method', 'Either ... Or ...')
_TOP_LEVEL_ROUTE_SPLIT_RE = re.compile(
    r"(?i)(?:^\s*|\n\s*|\s*;\s*)(?:OR|ALT(?:ERNATIVE)?(?:\s+METHOD)?(?:\s+[1-9IVX]+)?|WAY\s+[2-9]|METHOD\s+[2-9])\s*(?:[:\-]|\s*;\s*|\n\s*)"
)
_LINE_LEVEL_ROUTE_SPLIT_RE = re.compile(
    r"(?i)(?:^\s*|\n\s*)(?:OR|ALT(?:ERNATIVE)?(?:\s+METHOD)?(?:\s+[1-9IVX]+)?|WAY\s+[2-9]|METHOD\s+[2-9])\s*(?:[:\-;]|\n\s*)"
)

# Scientific/math unit & ratio slash tokens that must NEVER be split as verbal 'A / B' synonyms
_UNIT_OR_MATH_SLASH_RE = re.compile(
    r"(?i)^(?:[0-9.\-+]+|d[xyztuv]|c|b|a|m|e|g|kg|mg|mol|dm3|cm3|m3|s|ms|j|kj|v|w|kw|pa|kpa|hz|n|km|cm|mm)$"
)


def _word_or_int(tok: str) -> Optional[int]:
    t = (tok or "").strip().lower()
    if t in _WORD_NUM_MAP:
        return _WORD_NUM_MAP[t]
    if t.isdigit():
        return int(t)
    return None


def _norm_q_key(q: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(q or "").strip().lower())


def is_exam_cover_preamble_rubric_item(question_number: str, criteria_text: str) -> bool:
    """Return True if an extracted rubric item is actually cover-page mark-scheme boilerplate (e.g. 'Item 1')."""
    qn = str(question_number or "").strip()
    if not qn or re.match(r"^(?:item\s*\d+|overall|preamble|general|notes?)$", qn, re.IGNORECASE):
        if _COVER_PREAMBLE_BOILERPLATE_RE.search(criteria_text or ""):
            return True
    return False


def split_top_level_alternative_routes(criteria_text: str) -> list[str]:
    """
    Split a sub-question's primary criteria into mutually exclusive block-level alternative routes
    (e.g., `M1: ... A1: ... ; OR ; M1: ... A1: ...` or `Way 1 ... ; Way 2 ...`) ONLY when at least
    two resulting branches carry independent mark codes (`M1/A1/B1`), preventing inline `X OR Y`
    within a single point from being falsely treated as separate whole-question routes.
    """
    s = (criteria_text or "").strip()
    if not s:
        return []
    # Normalize standalone 'Either ... Or ...' lead-in
    s_norm = re.sub(r"(?im)^\s*either\s*[:\-;]?\s*", "", s)
    coded_line_count = sum(
        1
        for ln in s_norm.splitlines()
        if re.match(r"^\s*\(?(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9]", ln, re.IGNORECASE)
    )
    split_re = _LINE_LEVEL_ROUTE_SPLIT_RE if coded_line_count >= 2 else _TOP_LEVEL_ROUTE_SPLIT_RE
    parts = [p.strip(" ;\n\t") for p in split_re.split(s_norm) if p and p.strip(" ;\n\t")]
    if len(parts) < 2:
        return [s]

    # Verify whether parts represent genuine multi-route coded alternatives (each branch has mark codes,
    # or restarts from M1/B1, or explicitly used Way 2 / Method 2 / Alternative method).
    has_explicit_way = bool(re.search(r"(?i)\b(?:way\s+[2-9]|method\s+[2-9]|alternative\s+method)\b", s))
    branch_code_lists: list[list[str]] = []
    for p in parts:
        p_clean = _BACKREF_CODE_CONTEXT_RE.sub(" ", _ZERO_SCORE_PATTERN_RE.sub(" ", p))
        codes = [f"{m.group('prefix').upper()}{m.group('num')}" for m in _CODE_TOKEN_RE.finditer(p_clean)]
        branch_code_lists.append(codes)

    coded_branches = sum(1 for c in branch_code_lists if len(c) >= 1)
    restarts_code = (
        len(branch_code_lists) >= 2
        and bool(branch_code_lists[0])
        and any(bool(cl) and (cl[0] == branch_code_lists[0][0] or cl[0] in {"M1", "B1"}) for cl in branch_code_lists[1:])
    )
    if has_explicit_way or (coded_branches >= 2 and restarts_code):
        return parts
    return [s]


def extract_inline_or_equivalents(requirement_text: str) -> list[str]:
    """
    Extract mutually acceptable inline alternatives from a single mark-point requirement:
    - `tri-iodomethane OR CHI3` -> `['tri-iodomethane', 'CHI3']`
    - `same electronic configuration OR same shielding` -> `['same electronic configuration', 'same shielding']`
    - `(2,4)-dinitrophenylhydrazine / (2,4)-DNPH` -> `['(2,4)-dinitrophenylhydrazine', '(2,4)-DNPH']`
    - `orange / red / yellow precipitate` -> `['orange precipitate', 'red precipitate', 'yellow precipitate']`
    - `... (accept: X / Y)` or `allow Z` -> appends `X`, `Y`, `Z`
    Never splits numeric fractions (`435/64`, `240 / 8`), units (`g/cm3`, `m/e`), or `AND` clauses.
    """
    req = re.sub(r"\s+", " ", (requirement_text or "")).strip()
    if not req:
        return []

    # Strip leading role prefixes like '[M1]', 'M1:', 'Method for:'
    core = re.sub(
        r"^(?:\[[A-Za-z0-9*]+\]\s*|(?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)\s*[:\-]?\s*"
        r"|(?:Method(?:/working)?|Accuracy(?:\s+target\s*\d+)?|Accurate\s+result)\s+for:\s*)",
        "",
        req,
        flags=re.IGNORECASE,
    ).strip()

    equivalents: list[str] = []

    # 1. Extract parenthetical '(accept: ...)' / '(allow: ...)' / '; allow ...'
    for m_acc in re.finditer(r"(?i)(?:\(\s*(?:accept|allow)\s*[:\-]?\s*([^)]{2,90})\)|;\s*(?:accept|allow)\s*[:\-]?\s*([^;.\n]{2,90}))", core):
        acc_blob = (m_acc.group(1) or m_acc.group(2) or "").strip()
        for sub_a in re.split(r"(?i)\s+(?:or|//)\s+|\s+/\s+", acc_blob):
            sa = sub_a.strip(" .,;:")
            if len(sa) >= 2 and sa not in equivalents:
                equivalents.append(sa)
    core_no_acc = re.sub(r"(?i)\(\s*(?:accept|allow)\s*[:\-]?[^)]{1,100}\)", "", core).strip(" ;.,")
    core_no_acc = re.sub(r"(?i)\b(?:o\.?e\.?|owtte|or\s+equivalent|or\s+words\s+to\s+that\s+effect)\b\.?", "", core_no_acc).strip(" ;.,")

    # Do not split across 'OR' as top-level equivalents if top-level explicit 'AND' binds the requirement
    # (unless OR is inside one side; handled safely below)
    has_uppercase_and = bool(re.search(r"\bAND\b", core_no_acc))
    if not has_uppercase_and and re.search(r"(?i)\s+(?:OR|//)\s+", core_no_acc):
        or_parts = [p.strip(" ;.,:") for p in re.split(r"(?i)\s+(?:OR|//)\s+", core_no_acc) if p.strip(" ;.,:")]
        if 2 <= len(or_parts) <= 6 and all(len(p) >= 2 for p in or_parts):
            for p in or_parts:
                if p not in equivalents:
                    equivalents.append(p)

    # 2. Spaced slash alternatives: 'A / B' or 'orange / red / yellow precipitate'
    if " / " in core_no_acc and not has_uppercase_and:
        slash_tokens = [t.strip() for t in core_no_acc.split(" / ") if t.strip()]
        if 2 <= len(slash_tokens) <= 6:
            # Guard against arithmetic divisions like '240 / 8 = 30' or '28.40 / 1000'
            is_math_div = any(
                re.search(r"[0-9)\]]\s*$", slash_tokens[i]) and re.match(r"^[(\[0-9\-+]", slash_tokens[i + 1])
                for i in range(len(slash_tokens) - 1)
            )
            is_unit_div = all(_UNIT_OR_MATH_SLASH_RE.match(t.split()[0]) for t in slash_tokens if t.split())
            if not is_math_div and not is_unit_div:
                # Check shared trailing noun pattern: 'orange / red / yellow precipitate'
                last_words = slash_tokens[-1].split()
                if (
                    len(last_words) >= 2
                    and all(len(t.split()) == 1 for t in slash_tokens[:-1])
                    and slash_tokens[0][0].isalpha()
                ):
                    shared_tail = " ".join(last_words[1:])
                    expanded = [*(f"{t} {shared_tail}" for t in slash_tokens[:-1]), slash_tokens[-1]]
                    for ex in expanded:
                        if ex not in equivalents:
                            equivalents.append(ex)
                else:
                    for st in slash_tokens:
                        st_clean = st.strip(" ;.,:")
                        if len(st_clean) >= 2 and st_clean not in equivalents:
                            equivalents.append(st_clean)

    return equivalents[:8]


def extract_inline_and_conjuncts(requirement_text: str) -> list[str]:
    """
    Detect explicit conjunctive `AND` clauses within a single atomic mark point
    (e.g. `sodium – metallic AND sodium oxide – ionic` [1], `NaOH(aq) AND heat`, `NaCl +1 AND PCl5 +5`)
    where ALL conjuncts must be satisfied to earn the mark.
    """
    req = re.sub(r"\s+", " ", (requirement_text or "")).strip()
    if not req:
        return []
    core = re.sub(
        r"^(?:\[[A-Za-z0-9*]+\]\s*|(?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)\s*[:\-]?\s*)",
        "",
        req,
        flags=re.IGNORECASE,
    ).strip()

    # Match explicit uppercase 'AND' or 'both X and Y' (including 1-char values like 'both 1 and 2' or '1 AND 2')
    if re.search(r"\s+AND\s+", core):
        parts = [p.strip(" ;.,:") for p in re.split(r"\s+AND\s+", core) if p.strip(" ;.,:")]
        if 2 <= len(parts) <= 5 and all(bool(re.search(r"[A-Za-z0-9\u4e00-\u9fff]", p)) for p in parts):
            return parts
    m_both = re.match(r"(?i)^both\s+(.{1,80}?)\s+and\s+(.{1,80})$", core)
    if m_both and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", m_both.group(1)) and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", m_both.group(2)):
        return [m_both.group(1).strip(" ;.,:"), m_both.group(2).strip(" ;.,:")]
    return []


def _enrich_points_with_logical_operators(
    points: list[AtomicMarkPoint],
    *,
    item_accepted_variants: Sequence[str] = (),
    alt_route_texts: Sequence[str] = (),
) -> tuple[list[AtomicMarkPoint], dict[str, list[str]]]:
    """
    Populate `acceptedEquivalents` from inline `OR` / `/` / `accept` / `allow` clauses (plus
    corresponding steps from block-level `OR` alternative routes) and return `conjuncts_by_point`
    for explicit `AND` points.
    """
    # Parse coded points inside alternative routes so Route 2's M1/A1 attach to Route 1's M1/A1
    alt_by_code: dict[str, list[str]] = {}
    alt_positional: list[list[str]] = []
    for route_txt in alt_route_texts:
        r_segs: list[str] = []
        for seg in re.split(r"(?:\n|;\s*)", route_txt):
            s = seg.strip(" ;.,")
            if not s:
                continue
            r_segs.append(s)
            m_c = re.match(
                r"^((?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)\s*[:\-]\s*(.+)$",
                s,
                re.IGNORECASE,
            )
            if m_c:
                c_key = re.sub(r"(?:ft|F|cao|cso|oe|isw|dep|\*)$", "", m_c.group(1).upper(), flags=re.I)
                alt_by_code.setdefault(c_key, []).append(m_c.group(2).strip())
        if r_segs:
            alt_positional.append(r_segs)

    enriched: list[AtomicMarkPoint] = []
    conjuncts_by_point: dict[str, list[str]] = {}
    base_variants = [str(v).strip() for v in item_accepted_variants if str(v).strip()]

    for idx, pt in enumerate(points):
        eqs: list[str] = []
        for ex in list(pt.acceptedEquivalents or []):
            if ex and ex not in eqs:
                eqs.append(ex)
        for inl in extract_inline_or_equivalents(pt.requirement):
            if inl and inl not in eqs:
                eqs.append(inl)
        if pt.markCode:
            c_norm = re.sub(r"(?:ft|F|cao|cso|oe|isw|dep|\*)$", "", pt.markCode.upper(), flags=re.I)
            for alt_eq in alt_by_code.get(c_norm, []):
                if alt_eq and alt_eq not in eqs:
                    eqs.append(alt_eq[:220])
        elif len(points) == 1 and alt_route_texts:
            for rt in alt_route_texts:
                rt_clean = re.sub(r"\s+", " ", rt).strip()
                if rt_clean and rt_clean not in eqs:
                    eqs.append(rt_clean[:220])
        elif alt_positional:
            for r_segs in alt_positional:
                if len(r_segs) == len(points) and idx < len(r_segs):
                    cand_s = r_segs[idx]
                    if cand_s and cand_s not in eqs:
                        eqs.append(cand_s[:220])
        if idx == 0:
            for bv in base_variants[:4]:
                if bv not in eqs:
                    eqs.append(bv)

        conj = extract_inline_and_conjuncts(pt.requirement)
        if conj:
            conjuncts_by_point[pt.pointId] = conj

        enriched.append(pt.model_copy(update={"acceptedEquivalents": eqs[:8]}))

    return enriched, conjuncts_by_point


def extract_declared_paper_max_marks(
    mark_scheme_text: str = "",
    question_paper_text: str = "",
    student_text: str = "",
    spatial_pages: Optional[list[dict[str, Any]]] = None,
) -> Optional[float]:
    """
    Extract the authoritative paper total declared on the Mark Scheme or Question Paper cover
    (e.g. 'Maximum Mark: 60', 'The total mark for this paper is 75', or complete '[Total: N]' sums).
    """
    cover_spatial_text = "\n".join(
        str(ln.get("text") or "")
        for pg in (spatial_pages or [])[:3]
        for ln in (pg.get("nativePdfLines") or pg.get("lines") or [])
    )
    for src in (mark_scheme_text or "", question_paper_text or "", cover_spatial_text, (student_text or "")[:3500]):
        if not src:
            continue
        head = src if len(src) <= 12000 else f"{src[:6000]}\n{src[-5000:]}"
        for pat in _DECLARED_PAPER_MAX_PATTERNS:
            m = pat.search(head)
            if m:
                val = float(m.group(1))
                if 5.0 <= val <= 300.0:
                    return val

    from .rubric_compiled import sum_compiled_index_declared_marks

    comp_tot = sum_compiled_index_declared_marks(mark_scheme_text)
    if comp_tot is not None:
        return comp_tot
    # Fallback: check if Question Paper or Student Booklet has a complete set of '(Total for Question k is N marks)'
    for src in (question_paper_text or "", student_text or ""):
        if not src:
            continue
        edexcel_totals: dict[int, float] = {}
        for m_ed in _MAIN_TOTAL_FOOTER_PATTERNS[0].finditer(src):
            edexcel_totals[int(m_ed.group(1))] = float(m_ed.group(2))
        if len(edexcel_totals) >= 3:
            keys = sorted(edexcel_totals)
            if keys == list(range(1, keys[-1] + 1)):
                tot = sum(edexcel_totals.values())
                if 15.0 <= tot <= 250.0:
                    return tot
    return None


def extract_prose_mark_cap(criteria_text: str) -> Optional[float]:
    """Detect explicit mark caps stated in mark-scheme prose ('1 mark each to max 3', 'All three for two marks')."""
    if not criteria_text:
        return None
    skip_re = re.compile(r"^\s*(?:examiner\s+note:|notes?\s*[:;]|remember\s+to\s+look|\(?(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9][^\n:]{0,6}\)?\s*[:\-])", re.I)
    scan_text = "\n".join(ln for ln in criteria_text.splitlines() if ln.strip() and not skip_re.match(ln))
    if not scan_text:
        return None
    for pat in _PROSE_EXPLICIT_CAP_PATTERNS:
        for m in pat.finditer(scan_text):
            if re.search(r"(?i)\bof\s+the\s+following\b", m.group(0)) and re.search(r"(?i)\bapplied\b", scan_text[m.end() : m.end() + 30]):
                continue
            n_val = _word_or_int(m.group(1))
            if n_val is not None and 1 <= n_val <= 20:
                return float(n_val)
    return None


def _compute_single_route_mark_code_budget(joined: str, prose_cap: Optional[float]) -> tuple[float, bool]:
    """Compute `(budget, is_sequential_ordinal_m)` for a single non-branching solution route."""
    _pref_pat = re.compile(
        r"^((?:\(?(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?\)?\+?)+)\s*[:\-]",
        re.IGNORECASE,
    )
    primary_chunks: list[str] = []
    for raw_ln in [ln.strip() for ln in joined.splitlines() if ln.strip()]:
        if raw_ln.lstrip().startswith("•"):
            continue
        if ";" in raw_ln:
            m_ln_pref = _pref_pat.match(raw_ln)
            sub_clauses = [c.strip() for c in raw_ln.split(";") if c.strip()]
            if m_ln_pref and len(sub_clauses) >= 2:
                head_code_norm = m_ln_pref.group(1).strip("()").upper()
                tail_prefs = [_pref_pat.match(c) for c in sub_clauses[1:]]
                if "+" in head_code_norm or (
                    all(tp is None for tp in tail_prefs)
                    and not any(re.search(r"(?<![A-Za-z0-9/\\])(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9]\b", c, re.I) for c in sub_clauses[1:])
                ) or (
                    len(sub_clauses) == 2
                    and tail_prefs[0] is not None
                    and tail_prefs[0].group(1).strip("()").upper() == head_code_norm
                    and head_code_norm.startswith("B")
                ):
                    primary_chunks.append(f"{m_ln_pref.group(1)}:")
                    continue
        primary_chunks.extend(c.strip() for c in raw_ln.split(";") if c.strip())

    raw_codes: list[tuple[str, int]] = []
    for ln in primary_chunks:
        if ln.lstrip().startswith("•"):
            continue
        m_pref = _pref_pat.match(ln)
        scan_str = m_pref.group(1) if m_pref else ln
        for m_fused in re.finditer(
            r"(?<![A-Za-z0-9/\\])(?:(d{1,2}M|M|A|B|R|E|C|SC)([1-9])(?:ft|F|cao|cso|oe|isw|dep|\*)?){2,4}(?![A-Za-z0-9])",
            scan_str,
            re.IGNORECASE,
        ):
            for sub_m in re.finditer(r"(d{1,2}M|M|A|B|R|E|C|SC)([1-9])", m_fused.group(0), re.IGNORECASE):
                raw_codes.append((sub_m.group(1).upper(), int(sub_m.group(2))))
        scan_no_fused = re.sub(
            r"(?<![A-Za-z0-9/\\])(?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?){2,4}(?![A-Za-z0-9])",
            " ",
            scan_str,
            flags=re.IGNORECASE,
        )
        for m_tok in _CODE_TOKEN_RE.finditer(scan_no_fused):
            raw_codes.append((m_tok.group("prefix").upper(), int(m_tok.group("num"))))

    if raw_codes:
        prefixes = [p for p, _ in raw_codes]
        nums = [n for _, n in raw_codes]
        if all(p == "M" for p in prefixes) and len(nums) >= 2:
            distinct_in_order: list[int] = []
            for n in nums:
                if n not in distinct_in_order:
                    distinct_in_order.append(n)
            if distinct_in_order == list(range(1, len(distinct_in_order) + 1)):
                return float(len(distinct_in_order)), True
        if all(p == "B" for p in prefixes) and len(nums) >= 2 and nums == list(range(1, len(nums) + 1)):
            return float(len(nums)), True

        weighted_sum = float(sum(n for _, n in raw_codes))
        if prose_cap is not None and prose_cap < weighted_sum:
            return prose_cap, False
        return weighted_sum, False

    ap_steps = [
        float(m.group(1))
        for m in re.finditer(r"\[\+([0-9]+(?:\.[0-9]+)?)\s*(?:分|pts?|points?|marks?)\]", joined, re.IGNORECASE)
    ]
    if ap_steps:
        return sum(ap_steps), False

    if prose_cap is not None:
        return prose_cap, False
    return 0.0, False


def compute_criteria_mark_code_budget(criteria_lines_or_text: Sequence[object] | str) -> tuple[float, bool]:
    """
    Compute `(inferred_mark_budget, is_sequential_ordinal_m)` from primary mark-scheme lines:
    - Ignores `Alternative method:`, `Examiner note:`, `Example answer:`, `[Shared preamble:]`,
      zero-cap guidance (`B1M0A0M0A0`), and prose back-references (`from M1`, `in M1`).
    - Splits mutually exclusive `OR` / `ALT` / `Way 2` / `Method 2` route blocks and takes
      `max(route_budget)` rather than summing alternative solution branches!
    - Distinguishes Cambridge sequential ordinal codes (`M1, M2, M3, M4` = 1 mark each -> 4 marks)
      from Edexcel/AQA weighted value codes (`B2, M1, A1` -> 2 + 1 + 1 = 4 marks).
    """
    if isinstance(criteria_lines_or_text, str):
        lines = criteria_lines_or_text.splitlines()
    else:
        lines = [str(x or "") for x in criteria_lines_or_text]

    primary_chunks: list[str] = []
    for raw_ln in lines:
        s = raw_ln.strip()
        if not s:
            continue
        low = s.lower()
        if low.startswith(("notes:", "notes ;", "note:", "remember to look for answers")):
            break
        if low.startswith(("alternative method:", "examiner note:", "[shared preamble:", "scoring notes", "general guidance", "example answer")):
            continue
        s_clean = _ZERO_SCORE_PATTERN_RE.sub(" ", s)
        s_clean = _BACKREF_CODE_CONTEXT_RE.sub(" ", s_clean)
        primary_chunks.append(s_clean)

    joined = "\n".join(primary_chunks)
    if not joined.strip():
        return 0.0, False

    prose_cap = extract_prose_mark_cap(joined)
    routes = split_top_level_alternative_routes(joined)
    if len(routes) >= 2:
        route_results = [_compute_single_route_mark_code_budget(rt, prose_cap) for rt in routes]
        best_budget, best_seq = max(route_results, key=lambda pair: pair[0])
        if prose_cap is not None and 0.0 < prose_cap < best_budget:
            return prose_cap, False
        return best_budget, best_seq

    return _compute_single_route_mark_code_budget(joined, prose_cap)


def estimate_uncoded_atomic_clause_count(criteria_text: str) -> int:
    """
    Estimate the number of distinct mandatory criterion clauses in an uncoded sub-part
    (e.g. `(a)(i)` has 1 definition clause while `(a)(ii)` has 2 distinct bullet/semicolon clauses).
    Treats `X OR Y` as 1 clause (never 2!).
    """
    s = (criteria_text or "").strip()
    if not s:
        return 1
    lines: list[str] = []
    for ln in s.splitlines():
        t = ln.strip()
        if not t:
            continue
        low = t.lower()
        if low.startswith(("alternative method:", "examiner note:", "[shared preamble:", "scoring notes", "general guidance", "example answer")):
            continue
        lines.append(t)
    if not lines:
        return 1
    blob = "\n".join(lines)
    # Collapse '; OR ;' / '\nOR\n' into inline ' OR ' so OR-alternatives count as ONE clause!
    blob = re.sub(r"(?i)(?:\s*;\s*|\n\s*)or(?:\s*[:\-;]?\s*|\s+\n?)", " OR ", blob)
    raw_clauses = [
        c.strip(" ;•-\n\t")
        for c in re.split(r"(?:\n|;|•|\u2022|\uf0b7)", blob)
        if c and c.strip(" ;•-\n\t") and not _ECHOED_TABLE_HEADER_PREFIX_RE.match(c.strip())
    ]
    meaningful = [c for c in raw_clauses if len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", c)) >= 1]
    return max(1, len(meaningful))


def extract_booklet_question_marks_map(
    *,
    rubric: Sequence[RubricItem],
    question_paper_text: str = "",
    spatial_pages: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, float], dict[str, float]]:
    """
    Extract authoritative per-sub-question `[marks]` / `(marks)` brackets AND per-main-question
    `[Total: N]` / `(Total for Question K is N marks)` directly from the Question Paper or Student Booklet.
    Returns `(subquestion_marks_by_norm, main_totals_by_main_str)`.
    """
    subq_marks: dict[str, float] = {}
    main_totals: dict[str, float] = {}

    if not rubric:
        return subq_marks, main_totals

    # 1. Extract from spatial_pages native/printed PDF lines using exact sub-question template zones!
    if spatial_pages:
        try:
            from .spatial_layout import extract_template_question_zones

            zones = extract_template_question_zones(list(spatial_pages), list(rubric))
            pages_by_no = {
                int(p.get("pageNumber") or p.get("templatePage") or (i + 1)): p
                for i, p in enumerate(spatial_pages)
            }
            for nk, z in zones.items():
                if z.get("isSharedTopGroupedWorkspace") and _ROMAN_LEAF_Q_RE.match(str(z.get("questionNumber") or "")):
                    continue
                pg = pages_by_no.get(int(z["page"]))
                if pg is None:
                    continue
                src_lines = pg.get("nativePdfLines") or [
                    ln for ln in (pg.get("lines") or [])
                    if not ln.get("_fromStudentInkPlane")
                    and ln.get("ocrLayer") != "student_answer"
                ]
                y0, y1 = float(z["y_start"]), float(z["y_end"])
                found_vals: list[tuple[float, float]] = []
                for ln in src_lines:
                    ly = float(ln.get("y", 0.0))
                    if not ((y0 - 0.008) <= ly <= (y1 + 0.012)):
                        continue
                    txt = str(ln.get("text") or "").strip()
                    if not txt or re.search(r"(?i)\btotal\b", txt):
                        continue
                    matched_wd = False
                    for wd in (ln.get("words") or []):
                        wt = str(wd.get("text") or "").strip()
                        wx = float(wd.get("x", 0.0))
                        m_w = re.fullmatch(r"\[\s*([1-9][0-9]?)\s*\]|\(\s*([1-9][0-9]?)\s*\)", wt)
                        if m_w and wx >= (0.80 if wt.startswith("(") else 0.68):
                            v = float(m_w.group(1) or m_w.group(2))
                            if 1.0 <= v <= 25.0:
                                found_vals.append((ly, v))
                                matched_wd = True
                    if not matched_wd:
                        m_tail = re.search(
                            r"(?:\[\s*([1-9][0-9]?)\s*\]|\(\s*([1-9][0-9]?)\s*marks?\s*\)"
                            r"|(?:^|\s|\|)\(\s*([1-9][0-9]?)\s*\))\s*$",
                            txt,
                            re.IGNORECASE,
                        )
                        if m_tail and (float(ln.get("x", 0.0)) + float(ln.get("w", 0.0))) >= (0.82 if m_tail.group(3) else 0.68):
                            v = float(m_tail.group(1) or m_tail.group(2) or m_tail.group(3))
                            if 1.0 <= v <= 25.0:
                                found_vals.append((ly, v))
                if found_vals:
                    chosen_v = found_vals[0][1] if z.get("isSharedTopGroupedWorkspace") else found_vals[-1][1]
                    subq_marks[nk] = chosen_v

            cur_main_q = ""
            for pg in spatial_pages:
                if pg.get("isCoverPage"):
                    continue
                if pg.get("explicitMainQuestion") is not None:
                    cur_main_q = str(int(pg["explicitMainQuestion"]))
                elif pg.get("continuedQuestion") is not None:
                    cur_main_q = str(int(pg["continuedQuestion"]))
                src_lines = pg.get("nativePdfLines") or (pg.get("lines") or [])
                for ln in src_lines:
                    txt = str(ln.get("text") or "").strip()
                    m_ed = _MAIN_TOTAL_FOOTER_PATTERNS[0].search(txt)
                    if m_ed:
                        main_totals[m_ed.group(1)] = float(m_ed.group(2))
                    m_caie = _MAIN_TOTAL_FOOTER_PATTERNS[1].search(txt)
                    if m_caie and cur_main_q:
                        main_totals[cur_main_q] = float(m_caie.group(1))
        except Exception:
            pass

    # 2. Also scan question_paper_text (or student_text with printed brackets) if provided
    if question_paper_text and question_paper_text.strip():
        try:
            from .rubric import map_student_answers_by_question

            qp_slices = map_student_answers_by_question(question_paper_text, list(rubric), strip_prompts=False)
            for item in rubric:
                nk = _norm_q_key(item.questionNumber)
                if nk in subq_marks:
                    continue
                sl_txt = (qp_slices.get(item.questionNumber) or ("", ""))[0]
                if not sl_txt:
                    continue
                hits = [
                    float(m.group(1) or m.group(2) or m.group(3))
                    for m in re.finditer(
                        r"(?m)(?:\[\s*([1-9][0-9]?)\s*\]|\(\s*([1-9][0-9]?)\s*marks?\s*\)|(?:^|[\s|])\(\s*([1-9][0-9]?)\s*\))\s*$",
                        sl_txt,
                        re.IGNORECASE,
                    )
                ]
                if hits:
                    subq_marks[nk] = hits[-1]
            for m_ed in _MAIN_TOTAL_FOOTER_PATTERNS[0].finditer(question_paper_text):
                main_totals.setdefault(m_ed.group(1), float(m_ed.group(2)))
        except Exception:
            pass

    return subq_marks, main_totals


_DETACHED_SUBSCRIPT_FRAGMENT_RE = re.compile(
    r"^\s*(?:[0-9]{1,2}(?:\s+[0-9]{1,2}){0,7}|[0-9]\s+[A-Z]|[A-Z]\s+[0-9]|[-−+])\s*$"
)
_ECHOED_TABLE_HEADER_PREFIX_RE = re.compile(
    r"(?i)^\s*(?:sodium\s+sodium\s+oxide|feature\s+description|particle\s+number\s+of\s+particles[^\n;]*|wavenumber\s+bond\s+functional\s+group|(?:1\s+mark\s+)?for\s+each\s+correct\s+[a-z/\s]{2,40}|each\s+to\s+max(?:imum)?\s+\d+)\s*$"
)
_EXAMPLE_BLOCK_SPLIT_RE = re.compile(
    r"(?i)(?:^|\s*;\s*|\n)\s*(?:example\s+answer(?:s)?|specimen\s+answer|e\.g\.\s+complete\s+answer)\s*[:\-]\s*"
)


def _merge_or_and_example_clauses(segments: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """
    Fold standalone `OR ...` / `// ...` / detached subscript fragments / worked arithmetic repetitions
    into the preceding atomic requirement instead of spawning spurious extra mark points.
    """
    merged: list[tuple[str, str]] = []
    pending_or = False
    for code, req in segments:
        s = req.strip(" ;.,")
        if not s:
            continue
        if _ECHOED_TABLE_HEADER_PREFIX_RE.match(s):
            continue
        if _DETACHED_SUBSCRIPT_FRAGMENT_RE.match(s):
            if merged and not code:
                prev_c, prev_r = merged[-1]
                merged[-1] = (prev_c, f"{prev_r} {s}".strip())
            continue
        if re.fullmatch(r"(?i)or|either", s):
            pending_or = True
            continue
        if (pending_or or re.match(r"(?i)^or\b\s*[:\-]?\s*", s)) and merged and not code:
            clean_alt = re.sub(r"(?i)^or\b\s*[:\-]?\s*", "", s).strip()
            prev_c, prev_r = merged[-1]
            if clean_alt:
                merged[-1] = (prev_c, f"{prev_r} OR {clean_alt}")
            pending_or = False
            continue
        pending_or = False
        if merged and not code and re.fullmatch(r"(?i)one\s+(?:similarity|difference)", merged[-1][1]):
            prev_c, prev_r = merged[-1]
            merged[-1] = (prev_c, f"{prev_r}: {s}")
            continue
        if not code and re.fullmatch(r"(?i)one\s+(?:similarity|difference)", s) and merged:
            prev_c, prev_r = merged[-1]
            if "similarity" not in prev_r.lower() and "difference" not in prev_r.lower():
                merged[-1] = (prev_c, f"{s}: {prev_r}")
                continue
        merged.append((code, s))
    return merged


def _compile_sequential_ordinal_m_points(
    primary_text: str,
    *,
    max_marks: float,
    aux_note: str,
    accepted_variants: list[str],
    command_word: str,
) -> Optional[list[AtomicMarkPoint]]:
    """
    Compile Cambridge-style sequential ordinal `M1 ... M2 ... M3 ... M4` criteria blocks where
    each `M_k` is worth 1 mark and any bullets / `OR` expressions / worked fractions between `M_k`
    and `M_{k+1}` belong INSIDE `M_k` (fixing Q2(b)(i) 1/4 -> 1/2 and Q4(b)(ii) 7 -> 3!).
    """
    m_plus_seq = re.match(r"^\s*(M1(?:\+M[2-9])+)\s*[:\-]\s*(.+)$", primary_text or "", re.IGNORECASE)
    if m_plus_seq:
        plus_codes = [c.strip().upper() for c in m_plus_seq.group(1).split("+") if c.strip()]
        shared_req = m_plus_seq.group(2).strip(" ;:-\n\t")
        if len(plus_codes) >= 2 and abs(float(len(plus_codes)) - max_marks) <= 0.05 and shared_req:
            return [
                AtomicMarkPoint(
                    pointId=c_lbl,
                    markCode=c_lbl,
                    markType="B",
                    requirement=f"Part {i} of: {shared_req}"[:320],
                    examinerNote=aux_note if i == len(plus_codes) else "",
                    maxMarks=1.0,
                    acceptedEquivalents=accepted_variants[:4] if i == 1 else [],
                )
                for i, c_lbl in enumerate(plus_codes, start=1)
            ]
        return None
    masked = _BACKREF_CODE_CONTEXT_RE.sub(lambda m: " " * len(m.group(0)), primary_text)
    boundary_hits: list[tuple[int, int, str, int]] = []
    for m in re.finditer(r"(?<![A-Za-z0-9/\\])(M)([1-9])(?![A-Za-z0-9])", masked):
        num = int(m.group(2))
        boundary_hits.append((m.start(), m.end(), f"M{num}", num))

    if len(boundary_hits) < 2:
        return None

    kept_hits: list[tuple[int, int, str, int]] = []
    expected_n = 1
    for st, en, lbl, num in boundary_hits:
        if num == expected_n:
            kept_hits.append((st, en, lbl, num))
            expected_n += 1
    if len(kept_hits) < 2:
        return None

    k_count = len(kept_hits)
    if abs(float(k_count) - max_marks) > 0.05 and max_marks >= 1.0:
        if k_count > int(round(max_marks)):
            kept_hits = kept_hits[: int(round(max_marks))]
            k_count = len(kept_hits)
        if k_count < 2:
            return None

    lead_preamble = primary_text[: kept_hits[0][0]].strip(" ;:-\n\t")
    per_m_mark = round_half(max_marks / k_count) if abs(float(k_count) - max_marks) > 0.05 else 1.0

    points: list[AtomicMarkPoint] = []
    for idx, (_st, en, code_lbl, _num) in enumerate(kept_hits, start=1):
        next_st = kept_hits[idx][0] if idx < len(kept_hits) else len(primary_text)
        body = primary_text[en:next_st].strip(" ;:-\n\t")
        body = re.sub(r"\s*;\s*•\s*", ": ", body, count=1)
        body = re.sub(r"\s*;\s*OR\s*;\s*•?\s*", " OR ", body, flags=re.IGNORECASE)
        body = re.sub(r"\s*•\s*", " ", body)
        body = re.sub(r"\s*;\s*(?=[0-9]{1,2}(?:\s+[0-9A-Z]{1,2}){0,6}(?:\s*;|\s*$))", " ", body)
        body = re.sub(r"\s+", " ", body).strip(" ;:-")
        if idx == 1 and lead_preamble and len(lead_preamble) <= 80 and not lead_preamble.lower().startswith("[shared"):
            body = f"{body} (e.g. {lead_preamble})" if body else lead_preamble
        if not body:
            body = f"Satisfy {code_lbl} requirement"

        is_final_calc_acc = (
            idx == k_count
            and (
                command_word == "Calculate / Derive"
                or bool(re.search(r"(?i)\b(?:final\s+answer|1\s*d\.?p\.?|2\s*d\.?p\.?|3\s*s\.?f\.?|added\s+together\s+correctly)\b|=\s*[-+]?\d", body))
            )
        )
        m_type: Literal["M", "A", "B", "LOR"] = (
            "A" if is_final_calc_acc else ("M" if command_word == "Calculate / Derive" else "B")
        )
        points.append(
            AtomicMarkPoint(
                pointId=code_lbl,
                markCode=code_lbl,
                markType=m_type,
                requirement=body[:320],
                examinerNote=aux_note if idx == k_count else "",
                maxMarks=min(max_marks, per_m_mark),
                acceptedEquivalents=accepted_variants[:4] if idx == 1 else [],
            )
        )
    return points


def _compile_threshold_checklist_points(
    primary_text: str,
    *,
    max_marks: float,
    aux_note: str,
) -> Optional[list[AtomicMarkPoint]]:
    """
    Compile threshold-based checklist rubrics into exact `max_marks` slots:
    - 'Two correct for one mark, all four for two marks: • f1 • f2 • f3 • f4' -> B1 (1m) + B2 (1m) = 2m
    - 'All three for two marks: • f1 • f2 • f3' -> B1 (2m, or B1+B2 = 2m when partial rule applies)
    """
    m_part = _PARTIAL_THRESHOLD_RE.search(primary_text)
    if m_part and abs(max_marks - 2.0) <= 0.05:
        p_cnt = _word_or_int(m_part.group("p_cnt")) or 2
        f_cnt = _word_or_int(m_part.group("f_cnt")) or 4
        combined_rest = " ; ".join(
            seg.strip(" ;:-\n")
            for seg in (primary_text[: m_part.start()], primary_text[m_part.end() :])
            if seg.strip(" ;:-\n")
        )
        bullets = [b.strip(" ;•-\n") for b in re.split(r"(?:•|\u2022|\uf0b7|;\s*)", combined_rest) if b.strip(" ;•-\n")]
        checklist = "; ".join(f"({i}) {b}" for i, b in enumerate(bullets[:8], start=1))
        return [
            AtomicMarkPoint(
                pointId="B1",
                markCode="B1",
                markType="B",
                requirement=f"At least {p_cnt} of {f_cnt} required features correct: {checklist}"[:340],
                maxMarks=1.0,
            ),
            AtomicMarkPoint(
                pointId="B2",
                markCode="B2",
                markType="B",
                requirement=f"All {f_cnt} required features completely correct: {checklist}"[:340],
                examinerNote=aux_note,
                maxMarks=1.0,
            ),
        ]

    m_all = _ALL_N_FOR_K_RE.search(primary_text)
    if m_all:
        f_cnt = _word_or_int(m_all.group("f_cnt")) or 3
        f_mk = float(_word_or_int(m_all.group("f_mk")) or int(round(max_marks)))
        eff_mk = max_marks if max_marks > 0 else f_mk
        tail = primary_text[m_all.end() :].strip(" ;:-\n")
        bullets = [b.strip(" ;•-\n") for b in re.split(r"(?:•|\u2022|\uf0b7|;\s*)", tail) if b.strip(" ;•-\n")]
        checklist = "; ".join(f"({i}) {b}" for i, b in enumerate(bullets[:8], start=1))
        return [
            AtomicMarkPoint(
                pointId="B1",
                markCode=f"B{int(round(eff_mk))}" if eff_mk >= 1.0 else "B1",
                markType="B",
                requirement=f"All {f_cnt} required conditions met for {eff_mk:g} marks: {checklist}"[:340],
                examinerNote=aux_note,
                maxMarks=eff_mk,
            )
        ]
    return None


def compile_budget_aligned_atomic_points(
    item: RubricItem,
    *,
    base_points: list[AtomicMarkPoint],
) -> RubricItem:
    """
    Align `item.atomicPoints`, `item.selectionRule`, `item.maxSelectablePoints`, and `item.scoringMeta`
    strictly to the verified `item.maxQuestionMarks` budget, while attaching inline `OR` / `/` / `accept`
    equivalents, block-level `OR` alternative routes, and explicit `AND` conjuncts.
    """
    max_q = float(item.maxQuestionMarks)
    criteria = (item.criteria or "").strip()
    if not criteria or max_q <= 0:
        return item

    # Leave Level-of-Response (LoR), AO-banded assessment objectives, and custom PAIR benefit/expansion items intact
    if any(
        p.markCode == "LOR"
        or p.markType == "LOR"
        or str(p.markCode or "").upper().startswith("AO")
        or bool(re.match(r"^PAIR_?\d+_", str(p.pointId or ""), re.IGNORECASE))
        for p in base_points
    ):
        return item

    # Separate auxiliary lines (Alternative method, Examiner note, Shared preamble, General guidance, Example answer)
    aux_lines: list[str] = []
    alt_route_lines: list[str] = []
    primary_lines: list[str] = []
    for raw_ln in criteria.splitlines():
        s = raw_ln.strip()
        if not s:
            continue
        low = s.lower()
        if low.startswith(("notes:", "notes ;", "note:", "remember to look for answers")):
            break
        if low.startswith("alternative method:"):
            alt_body = re.sub(r"(?i)^alternative\s+method\s*:\s*", "", s).strip()
            if alt_body:
                alt_route_lines.append(alt_body)
            aux_lines.append(s)
        elif low.startswith(
            (
                "examiner note:",
                "[shared preamble:",
                "scoring notes",
                "general guidance",
            )
        ):
            aux_lines.append(s)
        else:
            primary_lines.append(s)

    primary_blob = "\n".join(primary_lines).strip()
    ex_split = _EXAMPLE_BLOCK_SPLIT_RE.split(primary_blob, maxsplit=1)
    if len(ex_split) == 2 and ex_split[0].strip():
        primary_blob = ex_split[0].strip()
        aux_lines.append(f"Example answer: {ex_split[1].strip()[:240]}")

    # Detect block-level 'OR' / 'Way 2' / 'Method 2' routes inside primary_blob
    top_routes = split_top_level_alternative_routes(primary_blob)
    if len(top_routes) >= 2 and max_q >= 2.0:
        r0_budget, _ = _compute_single_route_mark_code_budget(top_routes[0], None)
        full_budget, _ = _compute_single_route_mark_code_budget(primary_blob, None)
        if 0 < r0_budget < max_q - 0.05 and abs(full_budget - max_q) <= 0.05:
            top_routes = [primary_blob]
    if len(top_routes) >= 2:
        primary_blob = top_routes[0]
        for extra_rt in top_routes[1:]:
            alt_route_lines.append(extra_rt)
            aux_lines.append(f"Alternative OR route (full credit if followed): {extra_rt[:220]}")

    aux_note = " ; ".join(aux_lines)[:460]

    def _finalize_item(
        pts: list[AtomicMarkPoint],
        *,
        max_sel: Optional[int] = None,
        sel_rule: Optional[str] = None,
        extra_meta: Optional[dict[str, Any]] = None,
    ) -> RubricItem:
        enr_pts, conj_map = _enrich_points_with_logical_operators(
            pts,
            item_accepted_variants=list(item.acceptedVariants or []),
            alt_route_texts=alt_route_lines,
        )
        meta_out: dict[str, Any] = {**(item.scoringMeta or {}), **(extra_meta or {})}
        if alt_route_lines:
            meta_out["alternativeRoutes"] = [r[:260] for r in alt_route_lines[:4]]
        if conj_map:
            meta_out["conjunctsByPoint"] = conj_map
        if max_sel is None and enr_pts and meta_out.get("mode") != "optional_point_pool":
            pts_sum = round(sum(float(p.maxMarks) for p in enr_pts), 2)
            if 0 < pts_sum < max_q - 0.05:
                deficit = round(max_q - pts_sum, 2)
                if len(enr_pts) == 1 or not (enr_pts[-1].markCode or "").strip():
                    enr_pts[-1] = enr_pts[-1].model_copy(update={"maxMarks": round(float(enr_pts[-1].maxMarks) + deficit, 2)})
                else:
                    enr_pts.append(
                        AtomicMarkPoint(
                            pointId=f"P{len(enr_pts) + 1}",
                            markCode="",
                            markType="A" if any(p.markType == "M" for p in enr_pts) else "B",
                            requirement=f"Additional required step/accuracy criterion for remaining {deficit:g} mark(s): {primary_blob[:180]}",
                            examinerNote=aux_note,
                            maxMarks=deficit,
                        )
                    )
        upd: dict[str, Any] = {"atomicPoints": enr_pts, "scoringMeta": meta_out}
        if (
            max_sel is not None
            or "maxSelectablePoints" in (extra_meta or {})
            or meta_out.get("mode") in {"threshold_checklist", "sequential_coded_points"}
        ):
            upd["maxSelectablePoints"] = max_sel
        if sel_rule is not None:
            upd["selectionRule"] = sel_rule
        return item.model_copy(update=upd)

    # 1. Threshold checklist rubrics ('All three for two marks', 'Two correct for one mark, all four for two marks')
    thresh_pts = _compile_threshold_checklist_points(primary_blob, max_marks=max_q, aux_note=aux_note)
    if thresh_pts:
        return _finalize_item(
            thresh_pts,
            max_sel=None,
            sel_rule=f"Threshold rubric (strictly max {max_q:g} marks total)",
            extra_meta={"mode": "threshold_checklist", "maxAwardableMarks": max_q},
        )

    # 2. Cambridge sequential ordinal M1..Mk ('M1 ... • ... OR • ... ; M2 ...')
    seq_m_pts = _compile_sequential_ordinal_m_points(
        primary_blob,
        max_marks=max_q,
        aux_note=aux_note,
        accepted_variants=list(item.acceptedVariants or []),
        command_word=item.commandWord,
    )
    if seq_m_pts:
        return _finalize_item(
            seq_m_pts,
            max_sel=None,
            sel_rule=f"Award 1 mark per satisfied sequential point up to {max_q:g} marks",
            extra_meta={"mode": "sequential_coded_points", "maxAwardableMarks": max_q},
        )

    # 3. Clean & merge OR-alternatives, echoed table headers, and detached subscript fragments in base_points
    was_synthetic_b_or_opt = bool(
        any(str(p.pointId or "").upper().startswith("OPT") for p in base_points)
        or (item.scoringMeta or {}).get("mode") == "optional_point_pool"
    )
    raw_pairs = [
        ("" if (was_synthetic_b_or_opt or str(p.pointId or "").upper().startswith("OPT")) else (p.markCode or ""), p.requirement or "")
        for p in base_points
    ]
    if re.match(r"^\s*(?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?\+){1,3}(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9]", primary_blob, re.I):
        m_comb = re.match(
            r"^\s*((?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?\+)+(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)\s*[:\-]\s*(.+)$",
            primary_blob.replace("\n", " ; "),
            re.IGNORECASE,
        )
        if m_comb:
            codes_split = [c.strip().upper() for c in m_comb.group(1).split("+") if c.strip()]
            full_expr = re.sub(r"^\s*[-−]\s*;\s*", "", m_comb.group(2)).strip()
            full_expr = re.sub(r"^\s*\(i\)\s*;\s*\(ii\)\s*;\s*", "", full_expr, flags=re.I).strip()
            if len(codes_split) >= 2 and full_expr:
                clean_segs: list[str] = []
                for raw_seg in full_expr.split(";"):
                    sg = raw_seg.strip()
                    if not sg or re.fullmatch(r"[-−+•]+", sg) or re.fullmatch(r"\([ivx1-4]+\)", sg, re.IGNORECASE):
                        continue
                    sg = re.sub(r"^\s*\([ivx1-4]+\)\s*", "", sg, flags=re.IGNORECASE).strip()
                    if sg:
                        clean_segs.append(sg)
                per_code_targets: Optional[list[str]] = None
                if len(clean_segs) == len(codes_split):
                    per_code_targets = clean_segs
                elif (
                    len(clean_segs) > len(codes_split)
                    and codes_split[0].startswith(("M", "DM", "DDM"))
                    and all(not c.startswith(("M", "DM", "DDM")) for c in codes_split[1:])
                ):
                    n_tail = len(codes_split) - 1
                    lead_joined = " ; ".join(clean_segs[:-n_tail])
                    per_code_targets = [lead_joined, *clean_segs[-n_tail:]]

                rebuilt_comb: list[AtomicMarkPoint] = []
                for c_idx, sc in enumerate(codes_split, start=1):
                    m_num = re.search(r"([1-9])", sc)
                    c_wt = float(m_num.group(1)) if m_num else 1.0
                    target_expr = per_code_targets[c_idx - 1] if per_code_targets is not None else full_expr
                    if sc.upper().startswith(("M", "DM", "DDM")):
                        role = "Method/working for: "
                    elif per_code_targets is not None:
                        role = "Accurate result for: "
                    else:
                        role = f"Accuracy target {c_idx - 1} for: " if len(codes_split) > 2 else "Accurate result for: "
                    m_tp: Literal["M", "A", "B", "LOR"] = (
                        "M" if sc.upper().startswith(("M", "DM", "DDM")) else ("A" if sc.upper().startswith("A") else "B")
                    )
                    rebuilt_comb.append(
                        AtomicMarkPoint(
                            pointId=sc if all(x.pointId != sc for x in rebuilt_comb) else f"{sc}_{c_idx}",
                            markCode=sc,
                            markType=m_tp,
                            requirement=f"{role}{target_expr}"[:320],
                            examinerNote=aux_note,
                            maxMarks=min(max_q, c_wt),
                        )
                    )
                if abs(sum(p.maxMarks for p in rebuilt_comb) - max_q) <= 0.05:
                    return _finalize_item(rebuilt_comb)

    cleaned_pairs = _merge_or_and_example_clauses(raw_pairs)
    if not cleaned_pairs:
        cleaned_pairs = [("", re.sub(r"\s+", " ", primary_blob)[:280] or "Satisfy mark-scheme criteria")]

    # 4. If coded points exist and exceed max_q due to trailing Alt/OR/Note rows, keep primary prefix summing to max_q
    if all(c for c, _ in cleaned_pairs) and len(cleaned_pairs) > 1:
        acc = 0.0
        prefix_pts: list[tuple[str, str]] = []
        extra_notes: list[str] = []
        for c, r in cleaned_pairs:
            m_n = re.search(r"([1-9])", c)
            wt = float(m_n.group(1)) if m_n else 1.0
            if acc + wt <= max_q + 1e-6:
                prefix_pts.append((c, r))
                acc += wt
            else:
                extra_notes.append(f"{c}: {r}")
                alt_route_lines.append(f"{c}: {r}")
        if abs(acc - max_q) <= 1e-6 and extra_notes:
            merged_note = " ; ".join([*([aux_note] if aux_note else []), f"Alternative/Guidance: {' ; '.join(extra_notes)}"])[:460]
            out_coded: list[AtomicMarkPoint] = []
            for idx_c, (c, r) in enumerate(prefix_pts, start=1):
                m_n = re.search(r"([1-9])", c)
                wt = float(m_n.group(1)) if m_n else 1.0
                mtp: Literal["M", "A", "B", "LOR"] = (
                    "M" if c.upper().startswith(("M", "DM", "DDM")) else ("A" if c.upper().startswith("A") else "B")
                )
                pid = c if all(p.pointId != c for p in out_coded) else f"P{idx_c}"
                out_coded.append(
                    AtomicMarkPoint(
                        pointId=pid,
                        markCode=c,
                        markType=mtp,
                        requirement=r[:320],
                        examinerNote=merged_note if idx_c == len(prefix_pts) else "",
                        maxMarks=wt,
                    )
                )
            return _finalize_item(out_coded)

    n_cands = len(cleaned_pairs)
    int_max = max(1, int(round(max_q)))
    explicit_cap = extract_prose_mark_cap(primary_blob)

    # 5. Single-point or fewer-points-than-marks mandatory item
    if n_cands <= int_max:
        if (
            len(base_points) == n_cands
            and abs(sum(float(p.maxMarks) for p in base_points) - max_q) <= 0.05
            and any(bool(p.markCode) for p in base_points)
        ):
            preserved: list[AtomicMarkPoint] = []
            for i_b, bp in enumerate(base_points, start=1):
                c_b, r_b = cleaned_pairs[i_b - 1]
                preserved.append(
                    bp.model_copy(
                        update={
                            "requirement": r_b[:320],
                            "examinerNote": bp.examinerNote or (aux_note if i_b == n_cands else ""),
                        }
                    )
                )
            return _finalize_item(preserved)

        if n_cands == 1:
            c0, r0 = cleaned_pairs[0]
            code0 = c0 or ""
            pt0 = AtomicMarkPoint(
                pointId=code0 if code0 else "P1",
                markCode=code0,
                markType="M" if code0.upper().startswith("M") else ("A" if code0.upper().startswith("A") else "B"),
                requirement=r0[:340],
                examinerNote=aux_note,
                maxMarks=max_q,
                acceptedEquivalents=list(item.acceptedVariants or [])[:4],
            )
            return _finalize_item([pt0])

        base_each = float(int(max_q // n_cands)) if max_q >= n_cands else round_half(max_q / n_cands)
        rem = round(max_q - base_each * n_cands, 2)
        built: list[AtomicMarkPoint] = []
        for i_p, (c_p, r_p) in enumerate(cleaned_pairs, start=1):
            m_num_c = re.search(r"([1-9])", c_p) if c_p else None
            wt = float(m_num_c.group(1)) if (m_num_c and all(bool(x[0]) for x in cleaned_pairs)) else (base_each + (rem if i_p == n_cands else 0.0))
            c_disp = c_p or ""
            pid = c_disp if (c_disp and all(x.pointId != c_disp for x in built)) else f"P{i_p}"
            mtp_i: Literal["M", "A", "B", "LOR"] = (
                "M" if c_disp.upper().startswith(("M", "DM", "DDM")) else ("A" if c_disp.upper().startswith("A") else "B")
            )
            built.append(
                AtomicMarkPoint(
                    pointId=pid,
                    markCode=c_disp,
                    markType=mtp_i,
                    requirement=r_p[:320],
                    examinerNote=aux_note if i_p == n_cands else "",
                    maxMarks=max(0.5, min(max_q, wt)),
                    acceptedEquivalents=list(item.acceptedVariants or [])[:4] if i_p == 1 else [],
                )
            )
        return _finalize_item(built)

    # 6. N > K Case: check 1-mark compound AND requirement vs 1-mark OR requirement vs Any-K-from-N pool
    if max_q == 1.0 and explicit_cap is None:
        if re.search(r"(?i)\b(?:or|either)\b|//", primary_blob) and not re.search(r"(?i)\b(?:any|each)\b", primary_blob):
            combined_or_1m = " OR ".join(
                re.sub(r"(?i)^or\b\s*[:\-]?\s*", "", r).strip() for _, r in cleaned_pairs if r.strip()
            )
            return _finalize_item(
                [AtomicMarkPoint(pointId="P1", markCode="", markType="B", requirement=combined_or_1m[:340], examinerNote=aux_note, maxMarks=1.0, acceptedEquivalents=list(item.acceptedVariants or [])[:4])]
            )
        if not re.search(r"(?i)\b(?:any|either|each|or\b|//)", primary_blob):
            combined_1m = " AND ".join(
                re.sub(r"(?i)^and\b\s*", "", r).strip() for _, r in cleaned_pairs if r.strip()
            )
            return _finalize_item(
                [AtomicMarkPoint(pointId="P1", markCode="", markType="B", requirement=combined_1m[:340], examinerNote=aux_note, maxMarks=1.0, acceptedEquivalents=list(item.acceptedVariants or [])[:4])]
            )

    _pool_choice_re = re.compile(r"(?i)\b(?:any\s+(?:\d+|one|two|three|four|five)|max(?:imum)?\s*\d+|1\s+mark\s+(?:each|per))\b")
    _mb_codes = [c.upper() for c in re.findall(r"(?<![A-Za-z0-9])(?:d{0,2}M|A|B)[1-9]\*?(?![A-Za-z0-9])", primary_blob, re.I)]
    if explicit_cap is None and not _pool_choice_re.search(primary_blob) and len(_mb_codes) >= 2:
        _mb_sum = sum(float(re.search(r"[1-9]", c).group(0)) for c in _mb_codes)
        if max_q - 1.0 <= _mb_sum <= max_q + 0.05:
            _m_pts = [AtomicMarkPoint(pointId=f"{c}_{i}" if _mb_codes[:i - 1].count(c) else c, markCode=c, markType="M" if c.startswith(("M", "DM", "DDM")) else ("A" if c.startswith("A") else "B"), requirement=cleaned_pairs[min(i - 1, len(cleaned_pairs) - 1)][1][:300], examinerNote=aux_note if i == len(_mb_codes) else "", maxMarks=float(re.search(r"[1-9]", c).group(0))) for i, c in enumerate(_mb_codes, 1)]
            return _finalize_item(_m_pts)
    pool_pts: list[AtomicMarkPoint] = []
    _pool_noise_re = re.compile(r"^(?:p\.\d+/\d+.*|\([a-h]\)|\d{1,2}[a-h]|(?:d{0,2}M|A|B)[1-9]\*?)$", re.IGNORECASE)
    for idx_opt, (c_opt, r_opt) in enumerate([p for p in cleaned_pairs if not _pool_noise_re.fullmatch(p[1].strip())][:max(12, int_max + 2)], start=1):
        code_opt = c_opt or ""
        pool_pts.append(
            AtomicMarkPoint(
                pointId=f"OPT{idx_opt}",
                markCode=code_opt,
                markType="B",
                requirement=r_opt[:300],
                examinerNote=aux_note if idx_opt == min(12, len(cleaned_pairs)) else "",
                maxMarks=1.0,
                acceptedEquivalents=list(item.acceptedVariants or [])[:4] if idx_opt == 1 else [],
            )
        )

    pool_rule = (
        f"OPTIONAL CANDIDATE POOL ({len(pool_pts)} acceptable mark-scheme points that COULD earn credit, "
        f"STRICT QUESTION CAP = {max_q:g} marks total): Award 1 mark per valid distinct option matched "
        f"in the student's answer, up to AT MOST {int_max} mark(s). Unchosen options are alternative routes, "
        f"NOT missing errors once {max_q:g} mark(s) are earned."
    )
    return _finalize_item(
        pool_pts,
        max_sel=int_max,
        sel_rule=pool_rule,
        extra_meta={"mode": "optional_point_pool", "poolSize": len(pool_pts), "maxAwardableMarks": max_q},
    )


_ROMAN_LEAF_Q_RE = re.compile(r"^([1-9][0-9]?\([A-H]\))\(([IVX]+)\)$", re.IGNORECASE)
_ALPHA_PARENT_Q_RE = re.compile(r"^([1-9][0-9]?\([A-H]\))$", re.IGNORECASE)


def _append_budget_adjustment(
    adj: list[dict[str, Any]], question_number: Any, old_marks: float, new_marks: float, reason: str
) -> None:
    """Record a single mark-budget reconciliation adjustment entry."""
    adj.append({"questionNumber": question_number, "oldMaxMarks": old_marks, "newMaxMarks": new_marks, "reason": reason})


def _partition_budget_across_weights(total_budget: float, weights: Sequence[float]) -> list[float]:
    """Partition `total_budget` across `k >= 2` sibling sub-parts proportionally into clean integer/half marks."""
    k = len(weights)
    if k <= 0:
        return []
    if k == 1:
        return [round(total_budget, 2)]
    clean_w = [max(0.5, float(w)) for w in weights]
    w_sum = sum(clean_w)
    if abs(w_sum - total_budget) <= 1e-6:
        return [round(w, 2) for w in clean_w]

    # Prefer exact integer partition (>= 1 mark per sub-part) when total_budget is an integer >= k
    int_tot = int(round(total_budget))
    if abs(total_budget - int_tot) <= 1e-6 and int_tot >= k:
        raw_shares = [(total_budget * w) / w_sum for w in clean_w]
        floors = [max(1, int(s)) for s in raw_shares]
        while sum(floors) > int_tot:
            # Decrement largest floor > 1 with smallest fractional excess
            cand_idxs = [i for i, fv in enumerate(floors) if fv > 1]
            if not cand_idxs:
                break
            drop_i = min(cand_idxs, key=lambda i: raw_shares[i] - floors[i])
            floors[drop_i] -= 1
        rem = int_tot - sum(floors)
        if rem > 0:
            order = sorted(range(k), key=lambda i: (raw_shares[i] - floors[i], clean_w[i]), reverse=True)
            for idx_add in order[:rem]:
                floors[idx_add] += 1
        return [float(v) for v in floors]

    # Half-mark fallback for sub-integer budgets (e.g. 1.5 across 2 parts -> 0.5 + 1.0)
    raw_half = [max(0.5, round_half((total_budget * w) / w_sum)) for w in clean_w]
    diff = round(total_budget - sum(raw_half), 2)
    if abs(diff) >= 0.25:
        raw_half[-1] = max(0.5, round(raw_half[-1] + diff, 2))
    return raw_half


def reconcile_roman_subpart_mark_hierarchy(
    items: list[RubricItem],
    *,
    qp_subq_marks: Optional[dict[str, float]] = None,
    qp_main_totals: Optional[dict[str, float]] = None,
    declared_paper_max: Optional[float] = None,
    adjustments: Optional[list[dict[str, Any]]] = None,
) -> list[RubricItem]:
    """
    Fix Hierarchical Sub-Part Mark Duplication (`1(a)(i)` & `1(a)(ii)` both assigned parent `(a)`'s 3-mark total):
    1. Strips cover-page boilerplate `Item 1` (`'It shows the basis on which Examiners were instructed...'`)
       when numbered exam questions exist.
    2. Folds redundant alpha-parent rows (`1(A)` [3 marks]) that appear alongside Roman children
       (`1(A)(I)`, `1(A)(II)`), passing their parent budget `M = 3` down to the Roman children!
    3. Detects when `k >= 2` sibling Roman sub-parts (`1(A)(I)`, `1(A)(II)`, ...) all carry the
       identical duplicated parent mark `M` (`[3, 3]` from a vertically merged `Marks` cell or shared `(a)` header)
       and partitions `M` cleanly across `(i)..(k)` (`1 + 2 = 3`, etc.) using printed booklet `[marks]`,
       mark-code weights, or atomic criterion clause counts so `sum(children) == parent_total`!
    """
    if not items:
        return items

    qp_sub = qp_subq_marks or {}
    qp_mains = qp_main_totals or {}
    adj = adjustments if adjustments is not None else []

    # Step 1: Drop cover-page preamble items ('Item 1: max=60') when real numbered questions exist
    has_numbered_q = any(re.match(r"^[1-9]", str(it.questionNumber or "").strip()) for it in items)
    if has_numbered_q and len(items) >= 2:
        filtered_cover: list[RubricItem] = []
        for it in items:
            if is_exam_cover_preamble_rubric_item(it.questionNumber, it.criteria):
                _append_budget_adjustment(adj, it.questionNumber, float(it.maxQuestionMarks), 0.0, "Removed mark-scheme cover-page preamble boilerplate item")
                continue
            filtered_cover.append(it)
        if filtered_cover:
            items = filtered_cover

    # Step 2: Fold redundant alpha-parent rows ('1(A)' [3]) when Roman children ('1(A)(I)', '1(A)(II)') also exist
    roman_children_by_parent: dict[str, set[str]] = {}
    for it in items:
        m_r = _ROMAN_LEAF_Q_RE.match(str(it.questionNumber or "").strip())
        if m_r:
            roman_children_by_parent.setdefault(m_r.group(1).upper(), set()).add(m_r.group(2).upper())
    roman_parents_present: set[str] = {
        p_key for p_key, romans in roman_children_by_parent.items() if "I" in romans or len(romans) >= 2
    }

    parent_alpha_budgets: dict[str, float] = {}
    if roman_parents_present:
        folded: list[RubricItem] = []
        pending_alpha_preamble: dict[str, str] = {}
        for it in items:
            q_up = str(it.questionNumber or "").strip().upper()
            m_ap = _ALPHA_PARENT_Q_RE.match(q_up)
            if m_ap and m_ap.group(1) in roman_parents_present:
                p_key = m_ap.group(1)
                code_b, _ = compute_criteria_mark_code_budget(it.criteria)
                # Pure parent header / shared stem row whose marks represent the total for (a)(i)+(a)(ii)
                if code_b == 0.0:
                    if float(it.maxQuestionMarks or 0.0) >= 1.0:
                        parent_alpha_budgets[p_key] = float(it.maxQuestionMarks)
                    crit_clean = (it.criteria or "").strip()
                    if crit_clean:
                        pending_alpha_preamble[p_key] = crit_clean
                    _append_budget_adjustment(adj, it.questionNumber, float(it.maxQuestionMarks), 0.0, f"Folded parent {p_key} header ({it.maxQuestionMarks:g}m) into Roman sub-parts")
                    continue
            m_rl = _ROMAN_LEAF_Q_RE.match(q_up)
            if m_rl and m_rl.group(1) in pending_alpha_preamble:
                pre_txt = pending_alpha_preamble.pop(m_rl.group(1))
                it = it.model_copy(update={"criteria": f"[Shared preamble: {pre_txt}]\n{it.criteria}".strip()})
            folded.append(it)
        items = folded

    # Step 3: Expand combined '(parts (i)+(ii))' single item ONLY when QP/Booklet defines separate printed [m_i] + [m_ii]
    expanded_items: list[RubricItem] = []
    for it in items:
        q_up = str(it.questionNumber or "").strip().upper()
        if (
            _ALPHA_PARENT_Q_RE.match(q_up)
            and q_up not in roman_parents_present
            and re.search(r"(?i)\(parts\s*\(i\)\s*\+\s*\(ii\)\)", it.criteria or "")
        ):
            nk_i = _norm_q_key(f"{q_up}(I)")
            nk_ii = _norm_q_key(f"{q_up}(II)")
            if nk_i in qp_sub and nk_ii in qp_sub and abs((qp_sub[nk_i] + qp_sub[nk_ii]) - float(it.maxQuestionMarks)) <= 1e-6:
                clean_c = re.sub(r"(?i)^\s*\(parts\s*\(i\)\s*\+\s*\(ii\)\)\s*", "", it.criteria or "").strip()
                expanded_items.append(it.model_copy(update={"questionNumber": f"{q_up}(I)", "maxQuestionMarks": qp_sub[nk_i], "criteria": clean_c}))
                expanded_items.append(it.model_copy(update={"questionNumber": f"{q_up}(II)", "maxQuestionMarks": qp_sub[nk_ii], "criteria": clean_c}))
                continue
        expanded_items.append(it)
    items = expanded_items

    # Step 4: Group contiguous/matching sibling Roman sub-parts Q(A)(I), Q(A)(II), ... and de-duplicate parent totals
    out = list(items)
    groups: dict[str, list[int]] = {}
    for idx, it in enumerate(out):
        m_r = _ROMAN_LEAF_Q_RE.match(str(it.questionNumber or "").strip())
        if m_r:
            groups.setdefault(m_r.group(1).upper(), []).append(idx)

    for grp_prefix, idxs in groups.items():
        if len(idxs) < 2:
            continue
        k = len(idxs)
        cur_marks = [float(out[i].maxQuestionMarks) for i in idxs]
        cur_grp_sum = sum(cur_marks)
        main_q_m = re.match(r"^([1-9][0-9]?)", grp_prefix)
        main_q = main_q_m.group(1) if main_q_m else ""

        # Check 4A: Do we have printed Booklet/QP brackets for ALL siblings in this Roman group?
        qp_vals = [qp_sub.get(_norm_q_key(out[i].questionNumber)) for i in idxs]
        if all(v is not None and v >= 0.5 for v in qp_vals):
            target_alloc = [float(v) for v in qp_vals if v is not None]
            if any(abs(a - b) > 1e-6 for a, b in zip(cur_marks, target_alloc)):
                for pos, idx_item in enumerate(idxs):
                    old_v = float(out[idx_item].maxQuestionMarks)
                    new_v = target_alloc[pos]
                    if abs(old_v - new_v) > 1e-6:
                        out[idx_item] = out[idx_item].model_copy(update={"maxQuestionMarks": new_v})
                        _append_budget_adjustment(adj, out[idx_item].questionNumber, old_v, new_v, f"Allocated Roman sub-part mark from printed booklet bracket [{new_v:g}]")
            continue

        # Compute intrinsic per-sibling weights from mark codes, prose caps, or atomic clause counts
        code_weights: list[float] = []
        clause_weights: list[float] = []
        has_all_codes = True
        for i in idxs:
            cb, _ = compute_criteria_mark_code_budget(out[i].criteria)
            pc = extract_prose_mark_cap(out[i].criteria)
            eff_cb = pc if (pc is not None and (cb <= 0 or pc < cb)) else cb
            if eff_cb <= 0:
                has_all_codes = False
            code_weights.append(eff_cb)
            clause_weights.append(float(estimate_uncoded_atomic_clause_count(out[i].criteria)))

        intrinsic_weights = code_weights if has_all_codes else [
            code_weights[p] if code_weights[p] > 0 else clause_weights[p]
            for p in range(k)
        ]
        intrinsic_sum = sum(intrinsic_weights)

        # Check 4B: Detect Duplicate Parent Total M assigned to EVERY Roman sibling ([M, M] e.g. [3, 3] -> 6 instead of 3!)
        all_identical_m = len({round(m, 2) for m in cur_marks}) == 1 and cur_marks[0] >= 2.0
        shared_m = cur_marks[0] if all_identical_m else None

        # Also check explicit parent_alpha_budget (from folded '1(A)' [3] row)
        explicit_parent_m = parent_alpha_budgets.get(grp_prefix)

        # Check if main question total or paper total proves an exact +(k-1)*M duplication overflow!
        overflow_matches_dup = False
        if shared_m is not None:
            expected_dup_excess = (k - 1) * shared_m
            if main_q and main_q in qp_mains:
                main_idxs = [
                    j for j, it_j in enumerate(out)
                    if str(it_j.questionNumber or "").startswith(f"{main_q}(") or str(it_j.questionNumber or "") == main_q
                ]
                main_sum = sum(float(out[j].maxQuestionMarks) for j in main_idxs)
                if abs((main_sum - expected_dup_excess) - qp_mains[main_q]) <= 0.5:
                    overflow_matches_dup = True
            if not overflow_matches_dup and declared_paper_max is not None:
                paper_sum = sum(float(it_all.maxQuestionMarks) for it_all in out)
                if abs((paper_sum - expected_dup_excess) - declared_paper_max) <= 0.5:
                    overflow_matches_dup = True

        target_parent_total: Optional[float] = None
        dup_reason = ""

        if explicit_parent_m is not None and abs(cur_grp_sum - explicit_parent_m) > 1e-6:
            # Only override if children duplicated parent M (e.g. [3, 3] = 6 vs parent 3) or defaulted to [1, 1]
            if (shared_m is not None and abs(shared_m - explicit_parent_m) <= 1e-6) or abs(intrinsic_sum - explicit_parent_m) <= 1e-6 or cur_grp_sum > explicit_parent_m + 1e-6:
                target_parent_total = explicit_parent_m
                dup_reason = f"Conserved parent {grp_prefix} total ({explicit_parent_m:g}m) across {k} Roman sub-parts"

        if target_parent_total is None and shared_m is not None:
            # Trigger de-duplication of [M, M, ...] -> sum = M when:
            # (1) intrinsic mark-code / prose-cap / uncoded-clause counts sum directly to M (e.g. 1 + 2 = 3, or 1 + 1 + 1 = 3!), OR
            # (2) main-question [Total: T] or paper declared_paper_max proves +(k-1)*M overflow!
            if abs(intrinsic_sum - shared_m) <= 1e-6:
                # Guard: what if 1(a)(i) TRULY has 3 marks AND 1(a)(ii) TRULY has 3 marks?
                # If both truly had 3 marks, intrinsic_sum would be 3 + 3 = 6 (NOT 3 = shared_m)!
                # Because each sibling has >= 1 weight, intrinsic_sum == shared_m means their COMBINED points equal M!
                target_parent_total = shared_m
                dup_reason = f"Split duplicated parent {grp_prefix} mark ({shared_m:g}m) across Roman sub-parts ({' + '.join(f'{w:g}' for w in intrinsic_weights)} = {shared_m:g})"
            elif overflow_matches_dup:
                target_parent_total = shared_m
                dup_reason = f"Eliminated duplicated parent {grp_prefix} mark ({shared_m:g}m x {k}) using authoritative question/paper total"

        # Also handle [M, 1.0] or [1.0, M] where one sibling grabbed the group total M (e.g. 3) and the other defaulted to 1.0 while codes sum to M (1 + 2 = 3)
        if target_parent_total is None and has_all_codes and intrinsic_sum >= 2.0:
            if any(abs(m - intrinsic_sum) <= 1e-6 for m in cur_marks) and abs(cur_grp_sum - intrinsic_sum) > 1e-6:
                target_parent_total = intrinsic_sum
                dup_reason = f"Distributed shared {grp_prefix} group total ({intrinsic_sum:g}m) by sub-part mark codes"

        if target_parent_total is not None:
            # If partial booklet marks exist for some siblings (e.g. (i) has [1], total is 3 -> (ii) gets 2), honor known booklet brackets!
            if any(v is not None for v in qp_vals) and sum(float(v or 0.0) for v in qp_vals) < target_parent_total:
                known_sum = sum(float(v) for v in qp_vals if v is not None)
                unknown_positions = [p for p, v in enumerate(qp_vals) if v is None]
                rem_budget = max(0.5 * len(unknown_positions), target_parent_total - known_sum)
                rem_weights = [intrinsic_weights[p] for p in unknown_positions]
                rem_alloc = _partition_budget_across_weights(rem_budget, rem_weights)
                alloc = [0.0] * k
                for p, v in enumerate(qp_vals):
                    if v is not None:
                        alloc[p] = float(v)
                for pos_u, val_u in zip(unknown_positions, rem_alloc):
                    alloc[pos_u] = val_u
            else:
                alloc = _partition_budget_across_weights(target_parent_total, intrinsic_weights)

            for pos, idx_item in enumerate(idxs):
                old_v = float(out[idx_item].maxQuestionMarks)
                new_v = alloc[pos]
                if abs(old_v - new_v) > 1e-6:
                    out[idx_item] = out[idx_item].model_copy(update={"maxQuestionMarks": new_v})
                    _append_budget_adjustment(adj, out[idx_item].questionNumber, old_v, new_v, dup_reason)

    return out


def resolve_and_audit_rubric_mark_budget(
    rubric: list[RubricItem],
    *,
    requested_max_marks: float,
    mark_scheme_text: str = "",
    question_paper_text: str = "",
    student_text: str = "",
    spatial_pages: Optional[list[dict[str, Any]]] = None,
) -> tuple[list[RubricItem], float, dict[str, Any]]:
    """
    Master 3-Way Authoritative Mark Budget Resolver:
    1. Removes cover-page boilerplate items (`Item 1: max=60`) and enforces Hierarchical Sub-Part
       Mark Conservation across `(a)` -> `(a)(i), (a)(ii)` so parent totals are NEVER duplicated (`3 + 3 = 6`).
    2. Resolves true paper `effective_max_marks` and cross-verifies every sub-question's `maxQuestionMarks`
       against Question-Paper/Booklet printed `[marks]` brackets, `[Total: N]` footers, and Mark-Scheme algebra
       (evaluating mutually exclusive `OR` / `ALT` routes via `max`, never `sum`).
    3. Recompiles `atomicPoints` with inline `OR` / `/` equivalents and explicit `AND` conjuncts strictly
       obeying `maxQuestionMarks`.
    """
    if not rubric:
        return rubric, requested_max_marks, {"resolvedPaperMaxMarks": requested_max_marks, "adjustments": []}

    declared_paper_max = extract_declared_paper_max_marks(
        mark_scheme_text=mark_scheme_text,
        question_paper_text=question_paper_text,
        student_text=student_text,
        spatial_pages=spatial_pages,
    )
    has_authoritative_qp = bool(question_paper_text and question_paper_text.strip())
    eff_qp_text = question_paper_text if has_authoritative_qp else student_text
    qp_subq_marks, qp_main_totals = extract_booklet_question_marks_map(
        rubric=rubric,
        question_paper_text=eff_qp_text,
        spatial_pages=spatial_pages,
    )

    adjustments: list[dict[str, Any]] = []
    non_cov = [it for it in rubric if not (len(rubric) >= 2 and is_exam_cover_preamble_rubric_item(it.questionNumber, it.criteria))]
    pre_sum_exact = bool(
        not has_authoritative_qp
        and declared_paper_max is not None
        and abs(round(sum(float(x.maxQuestionMarks) for x in non_cov), 2) - declared_paper_max) <= 1e-6
        and all(0.5 <= float(x.maxQuestionMarks) <= 16.0 for x in non_cov)
    )

    # Pre-pass: strip cover preamble Item 1 & fix hierarchical (a)(i)/(a)(ii) duplicated parent totals!
    rubric = reconcile_roman_subpart_mark_hierarchy(
        list(rubric),
        qp_subq_marks=(None if pre_sum_exact else qp_subq_marks),
        qp_main_totals=qp_main_totals,
        declared_paper_max=declared_paper_max,
        adjustments=adjustments,
    )

    initial_rubric_sum = round(sum(float(r.maxQuestionMarks) for r in rubric), 2)
    # Only let QP brackets invalidate a declared-sum-verified Mark Scheme when an authoritative Question Paper was uploaded!
    qp_has_disagreement = bool(
        has_authoritative_qp
        and any(
            _norm_q_key(r.questionNumber) in qp_subq_marks
            and abs(float(r.maxQuestionMarks) - float(qp_subq_marks[_norm_q_key(r.questionNumber)])) > 1e-6
            for r in rubric
        )
    )
    is_compiled_ms = any((r.scoringMeta or {}).get("compiledItemNumber") is not None for r in rubric)
    ms_sum_verified = bool(
        ((declared_paper_max is not None and abs(initial_rubric_sum - declared_paper_max) <= 1e-6) or (is_compiled_ms and abs(initial_rubric_sum - float(requested_max_marks)) <= 1e-6))
        and not qp_has_disagreement
        and all(0.5 <= float(r.maxQuestionMarks) <= 16.0 and abs((float(r.maxQuestionMarks) * 2) % 2 - 1.0) >= 0.05 for r in rubric)
    )

    updated_items: list[RubricItem] = []

    for item in rubric:
        nk = _norm_q_key(item.questionNumber)
        old_m = float(item.maxQuestionMarks)
        if ms_sum_verified:
            updated_items.append(compile_budget_aligned_atomic_points(item, base_points=list(item.atomicPoints)))
            continue
        code_budget, _is_seq = compute_criteria_mark_code_budget(item.criteria)
        prose_cap = extract_prose_mark_cap(item.criteria)
        qp_m = qp_subq_marks.get(nk)

        new_m = old_m
        reason = ""

        # Priority 1: Question Paper / Student Booklet printed '[marks]' bracket
        # Never allow noisy OCR brackets from a student scan (when no authoritative QP was uploaded)
        # to overwrite an explicit Mark Scheme sub-part budget that already equals its mark-code sum!
        ms_code_verified = bool(not has_authoritative_qp and code_budget >= 1.0 and abs(old_m - code_budget) <= 1e-6)
        if qp_m is not None and 0.5 <= qp_m <= 30.0 and not ms_code_verified:
            if abs(old_m - qp_m) > 1e-6:
                is_fractional_guess = abs((old_m * 2) % 2 - 1.0) < 0.05 and abs((qp_m * 2) % 2) < 0.05
                if old_m > 15.0 or is_fractional_guess or code_budget in {0.0, qp_m} or prose_cap == qp_m or abs(old_m - qp_m) >= 1.0:
                    new_m = qp_m
                    reason = f"Aligned to printed booklet mark bracket [{qp_m:g}]"

        # Priority 2: Corrupt outlier guard (>15 marks on a sub-question, e.g. '26' leaked from '26 protons')
        if new_m > 15.0 and "(" in str(item.questionNumber):
            if prose_cap is not None and 1.0 <= prose_cap <= 12.0:
                new_m = prose_cap
                reason = f"Clamped outlier ({old_m:g}) to explicit prose cap ({new_m:g})"
            elif 1.0 <= code_budget <= 15.0:
                new_m = code_budget
                reason = f"Clamped outlier ({old_m:g}) to mark-code count ({new_m:g})"

        # Priority 3: Ordinal M1..Mk or block-OR inflation fix
        if qp_m is None and code_budget >= 1.0 and abs(new_m - code_budget) >= 0.5:
            if prose_cap is not None and abs(prose_cap - code_budget) <= 1e-6:
                new_m = prose_cap
                reason = f"Aligned to explicit mark cap ({new_m:g})"
            elif "(" in str(item.questionNumber) and (_is_seq or len(split_top_level_alternative_routes(item.criteria)) >= 2) and new_m > code_budget:
                new_m = code_budget
                reason = f"Corrected sequential/alternative-route mark-code total ({old_m:g} -> {new_m:g})"

        if abs(new_m - old_m) > 1e-6:
            _append_budget_adjustment(adjustments, item.questionNumber, old_m, new_m, reason or "Authoritative mark budget reconciliation")
            item = item.model_copy(update={"maxQuestionMarks": new_m})

        item = compile_budget_aligned_atomic_points(item, base_points=list(item.atomicPoints))
        updated_items.append(item)

    # Second hierarchical conservation check after individual QP/code adjustments
    pre_second_marks = [it.maxQuestionMarks for it in updated_items]
    updated_items = reconcile_roman_subpart_mark_hierarchy(
        updated_items,
        qp_subq_marks=qp_subq_marks,
        qp_main_totals=qp_main_totals,
        declared_paper_max=declared_paper_max,
        adjustments=adjustments,
    )
    for idx_u, it_u in enumerate(updated_items):
        if idx_u < len(pre_second_marks) and abs(it_u.maxQuestionMarks - pre_second_marks[idx_u]) > 1e-6:
            updated_items[idx_u] = compile_budget_aligned_atomic_points(it_u, base_points=list(it_u.atomicPoints))

    # Check main-question '[Total: T]' conservation where available
    if qp_main_totals:
        by_main: dict[str, list[int]] = {}
        for idx, it in enumerate(updated_items):
            m_main = re.match(r"^([1-9][0-9]?)", str(it.questionNumber).strip())
            if m_main:
                by_main.setdefault(m_main.group(1), []).append(idx)
        for mq, idxs in by_main.items():
            target_t = qp_main_totals.get(mq)
            if target_t is None:
                continue
            cur_sum = sum(updated_items[i].maxQuestionMarks for i in idxs)
            if abs(cur_sum - target_t) > 1e-6 and len(idxs) == 1:
                old_v = updated_items[idxs[0]].maxQuestionMarks
                updated_items[idxs[0]] = compile_budget_aligned_atomic_points(
                    updated_items[idxs[0]].model_copy(update={"maxQuestionMarks": target_t}),
                    base_points=list(updated_items[idxs[0]].atomicPoints),
                )
                _append_budget_adjustment(adjustments, updated_items[idxs[0]].questionNumber, old_v, target_t, f"Aligned to printed Question {mq} [Total: {target_t:g}]")

    rubric_sum = round(sum(float(r.maxQuestionMarks) for r in updated_items), 2)
    effective_max = float(requested_max_marks)

    if declared_paper_max is not None and abs(rubric_sum - declared_paper_max) <= 0.5:
        if abs(requested_max_marks - 100.0) <= 1e-6 or requested_max_marks <= 0 or abs(requested_max_marks - rubric_sum) > 0.5:
            effective_max = rubric_sum
    elif len(updated_items) >= 4 and (abs(requested_max_marks - 100.0) <= 1e-6 or requested_max_marks <= 0):
        all_integer_marks = all(
            abs(float(r.maxQuestionMarks) - round(float(r.maxQuestionMarks))) <= 1e-6
            for r in updated_items
        )
        if qp_subq_marks and len(qp_subq_marks) >= max(3, int(len(updated_items) * 0.7)):
            effective_max = rubric_sum
        elif declared_paper_max is not None and 10.0 <= declared_paper_max <= 250.0:
            effective_max = declared_paper_max
        elif all_integer_marks and 5.0 <= rubric_sum <= 250.0 and abs(rubric_sum - 100.0) > 0.5:
            effective_max = rubric_sum
    elif len(updated_items) >= 2 and adjustments and any("Roman sub-part" in str(a.get("reason")) or "parent" in str(a.get("reason")) for a in adjustments):
        # When requested_max_marks equaled the inflated pre-dedup sum (e.g. 6 instead of 3 on a 1-question worksheet), auto-correct effective_max!
        if abs(requested_max_marks - 100.0) <= 1e-6 or requested_max_marks > rubric_sum + 0.5:
            effective_max = rubric_sum

    telemetry = {
        "requestedMaxMarks": requested_max_marks,
        "declaredPaperMaxMarks": declared_paper_max,
        "rubricSumMarks": rubric_sum,
        "resolvedPaperMaxMarks": effective_max,
        "bookletSubquestionMarksFound": len(qp_subq_marks),
        "bookletMainTotalsFound": len(qp_main_totals),
        "adjustments": adjustments,
    }
    return updated_items, effective_max, telemetry


def enforce_question_mark_budget_on_ledger(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    granularity: float = 1.0,
) -> list[PointDecision]:
    """
    Post-grading ledger budget & display slot normalizer:
    - Hard-caps cumulative awarded marks across `ledger` to `item.maxQuestionMarks`.
    - For `optional_point_pool` questions ('Any K from N', where N > K points COULD earn a mark),
      compacts `ledger` to at most `K` display slots (`credited` options first, plus only `K - credited_count`
      uncredited guidance slots when `earned < K`, and ZERO spurious red `xB1` chips when full marks `K/K`
      are earned!).
    """
    if not ledger:
        return ledger

    max_q = float(item.maxQuestionMarks)
    meta = dict(item.scoringMeta or {})
    k_slots = max(1, int(item.maxSelectablePoints or round(max_q)))
    ledger_max_sum = sum(float(pt.maxMarks or 0.0) for pt in ledger)
    needs_pool_compaction = (
        len(ledger) > k_slots
        and (
            meta.get("mode") == "optional_point_pool"
            or (bool(item.maxSelectablePoints) and float(item.maxSelectablePoints) >= max_q - 0.01)
            or ledger_max_sum > max_q + 0.05
        )
    )

    if not needs_pool_compaction:
        running = 0.0
        for pt in ledger:
            pt.maxMarks = min(max_q, float(pt.maxMarks or 1.0))
            allowed = max(0.0, round(max_q - running, 4))
            if pt.awardedMarks > allowed:
                pt.awardedMarks = allowed
                if pt.awardedMarks <= 0:
                    pt.status = "not_awarded"
            running += pt.awardedMarks
        return ledger

    credited: list[PointDecision] = []
    uncredited: list[PointDecision] = []
    running = 0.0

    for pt in ledger:
        if pt.awardedMarks > 0 and running < max_q - 1e-6 and len(credited) < k_slots:
            pt_cap = min(max_q, max(1.0, float(pt.maxMarks or 1.0))) if max_q >= 1.0 else max_q
            take = min(float(pt.awardedMarks), pt_cap, max(0.0, round(max_q - running, 4)))
            slot_max = max(take, 1.0 if max_q >= 1.0 else max_q)
            cp = pt.model_copy(
                update={
                    "awardedMarks": take,
                    "maxMarks": min(max_q, slot_max),
                    "status": "awarded" if take >= slot_max - 1e-6 else pt.status,
                }
            )
            credited.append(cp)
            running += take
        else:
            uncredited.append(pt)

    compacted: list[PointDecision] = list(credited)
    remaining_slots = max(0, k_slots - len(compacted))
    if remaining_slots > 0 and running < max_q - 1e-6:
        other_reqs = [u.requirement for u in uncredited if u.requirement]
        for slot_i in range(remaining_slots):
            if slot_i < len(uncredited):
                base_u = uncredited[slot_i]
                extra_count = len(other_reqs) - remaining_slots
                req_summary = base_u.requirement
                if slot_i == remaining_slots - 1 and extra_count > 0:
                    alt_preview = " / ".join(r[:55] for r in other_reqs[remaining_slots : remaining_slots + 2])
                    req_summary = f"Any valid mark-scheme point, e.g.: {base_u.requirement[:95]} (or: {alt_preview})"[:240]
                compacted.append(
                    base_u.model_copy(
                        update={
                            "awardedMarks": 0.0,
                            "maxMarks": 1.0 if max_q >= 1.0 else max_q,
                            "status": "not_awarded",
                            "requirement": req_summary,
                        }
                    )
                )

    for idx_s, pt_s in enumerate(compacted, start=1):
        pt_s.pointId = f"P{idx_s}"
        if pt_s.markCode:
            if pt_s.markCode.upper().startswith("OPT") or (pt_s.markCode == "B1" and len(compacted) >= 2):
                pt_s.markCode = f"B{idx_s}"
    return compacted
