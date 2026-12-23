# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Algorithmic history search & ranking engine for GradeForge.

Combines:
- Structured filter parsing (`board:`, `code:`, `subject:`, `grade:`, `score>=`, `date:`, `needs-review`)
- Natural date tokens (`today`, `yesterday`, `this week`, `2024`, `may 2025`, `2026-12-16`)
- Domain synonym & alias expansion (`edexcel↔pearson↔ial`, `p3↔wma13`, `chem↔9701`, etc.)
- Weighted BM25F scoring across structured metadata & feedback fields
- Normalized paper-code matching (`wma1301` → `WMA13/01`)
- Typo-tolerant Damerau-Levenshtein (optimal string alignment) distance
- Character trigram Jaccard + ordered subsequence bonuses + gentle recency tie-break
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .paper_metadata import backfill_history_metadata
from .utils import grade_band_for_percentage

# Field weights for BM25F scoring.
_FIELD_WEIGHTS: dict[str, float] = {
    "paperCode": 4.2,
    "studentName": 3.8,
    "paperTitle": 2.8,
    "examBoard": 2.4,
    "subject": 2.2,
    "examSession": 2.0,
    "sourceFileNames": 1.8,
    "uploadedDate": 1.6,
    "overallFeedback": 0.9,
}

# Domain synonym & alias groups (all lowercase).
_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("edexcel", "pearson", "ial", "爱德思"),
    ("caie", "cambridge", "cie", "剑桥"),
    ("ap", "college board", "collegeboard"),
    ("ib", "baccalaureate"),
    ("wma11", "p1", "pure 1"),
    ("wma12", "p2", "pure 2"),
    ("wma13", "p3", "pure 3"),
    ("wma14", "p4", "pure 4"),
    ("wme01", "m1", "mechanics 1"),
    ("wme02", "m2", "mechanics 2", "mechanics"),
    ("wfm01", "f1", "fp1", "further pure 1"),
    ("wfm02", "f2", "fp2", "further pure 2"),
    ("wst01", "s1", "statistics 1", "statistics", "stats"),
    ("wst02", "s2", "statistics 2"),
    ("wdm01", "wdm11", "d1", "decision 1", "decision"),
    ("9701", "chem", "chemistry", "化学"),
    ("9618", "cs", "computer science", "computing", "计算机"),
    ("9709", "math", "maths", "mathematics", "数学"),
    ("9231", "further maths", "further mathematics", "进阶数学"),
    ("9702", "phys", "physics", "物理"),
    ("9700", "bio", "biology", "生物"),
    ("9708", "econ", "economics", "经济"),
)

_SYNONYM_INDEX: dict[str, set[str]] = {}
for _grp in _SYNONYM_GROUPS:
    _norm_grp = [g.lower() for g in _grp]
    for _term in _norm_grp:
        bucket = _SYNONYM_INDEX.setdefault(_term, set())
        bucket.update(_norm_grp)

_MONTH_NUM: dict[str, str] = {
    "jan": "01", "january": "01", "1月": "01",
    "feb": "02", "february": "02", "2月": "02",
    "mar": "03", "march": "03", "3月": "03",
    "apr": "04", "april": "04", "4月": "04",
    "may": "05", "5月": "05",
    "jun": "06", "june": "06", "6月": "06",
    "jul": "07", "july": "07", "7月": "07",
    "aug": "08", "august": "08", "8月": "08",
    "sep": "09", "sept": "09", "september": "09", "9月": "09",
    "oct": "10", "october": "10", "10月": "10",
    "nov": "11", "november": "11", "11月": "11",
    "dec": "12", "december": "12", "12月": "12",
}

_TOKEN_RE = re.compile(r"[a-z0-9\u4e00-\u9fff]+", re.IGNORECASE)
_QUOTE_RE = re.compile(r'"([^"]+)"')
_SCORE_OP_RE = re.compile(r"^(?:score|pct|percent)?\s*(>=|<=|>|<)\s*(\d+(?:\.\d+)?)%?$", re.IGNORECASE)
_KV_RE = re.compile(r"^(board|exam|code|paper|subject|subj|grade|date|is):(.+)$", re.IGNORECASE)


def _norm_code(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(str(text or "")) if t]


def _damerau_levenshtein(a: str, b: str, max_dist: int = 2) -> int:
    """Optimal String Alignment distance with early exit when > max_dist."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev_prev: list[int] = []
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        curr = [i] + [0] * lb
        row_min = curr[0]
        ai = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            best = min(
                prev[j] + 1,
                curr[j - 1] + 1,
                prev[j - 1] + cost,
            )
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                best = min(best, prev_prev[j - 2] + 1)
            curr[j] = best
            if best < row_min:
                row_min = best
        if row_min > max_dist:
            return max_dist + 1
        prev_prev = prev
        prev = curr
    return prev[lb]


def _trigrams(s: str) -> set[str]:
    clean = _norm_code(s)
    if len(clean) < 3:
        return {clean} if clean else set()
    return {clean[i : i + 3] for i in range(len(clean) - 2)}


def _trigram_jaccard(a: str, b: str) -> float:
    ta, tb = _trigrams(a), _trigrams(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if not inter:
        return 0.0
    return inter / float(len(ta | tb))


def _is_subsequence(needle: str, haystack: str) -> bool:
    if not needle or len(needle) < 2 or len(needle) > len(haystack):
        return False
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _expand_synonyms(term: str) -> set[str]:
    low = term.lower().strip()
    out = {low}
    if low in _SYNONYM_INDEX:
        out.update(_SYNONYM_INDEX[low])
    return out


def _record_dates(row: dict[str, Any]) -> tuple[str, Optional[datetime]]:
    audit = row.get("audit") if isinstance(row.get("audit"), dict) else {}
    raw_up = str(row.get("uploadedDate") or audit.get("uploadedDate") or "").strip()[:10]
    raw_iso = str(row.get("uploadedAt") or audit.get("uploadedAt") or row.get("createdAt") or "").strip()
    dt: Optional[datetime] = None
    if raw_iso:
        try:
            dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if not raw_up:
                raw_up = dt.date().isoformat()
        except ValueError:
            pass
    if not raw_up and raw_iso and re.match(r"^\d{4}-\d{2}-\d{2}", raw_iso):
        raw_up = raw_iso[:10]
    return raw_up, dt


def _record_percentage(row: dict[str, Any]) -> float:
    awarded = float(row.get("awardedMarks", row.get("totalAwarded", 0)) or 0.0)
    max_m = max(0.5, float(row.get("maxMarks", 100) or 100.0))
    return (awarded / max_m) * 100.0


def _record_grade_band(row: dict[str, Any]) -> str:
    explicit = str(row.get("gradeBand") or "").strip()
    if explicit:
        return explicit.upper()
    return grade_band_for_percentage(_record_percentage(row)).upper()


def parse_history_query(raw_query: str, *, now: Optional[datetime] = None) -> dict[str, Any]:
    """Parse free-text + structured filter tokens + natural date expressions."""
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    today = now_dt.date()

    raw = str(raw_query or "").strip()
    phrases = [p.strip().lower() for p in _QUOTE_RE.findall(raw) if p.strip()]
    remainder = _QUOTE_RE.sub(" ", raw)

    # Multi-word natural date expressions before splitting whitespace.
    date_prefixes: list[str] = []
    date_range: Optional[tuple[str, str]] = None
    if re.search(r"\bthis\s+week\b", remainder, re.IGNORECASE):
        start = today - timedelta(days=today.weekday())
        date_range = (start.isoformat(), today.isoformat())
        remainder = re.sub(r"\bthis\s+week\b", " ", remainder, flags=re.IGNORECASE)
    elif re.search(r"\blast\s+week\b", remainder, re.IGNORECASE):
        start = today - timedelta(days=today.weekday() + 7)
        end = start + timedelta(days=6)
        date_range = (start.isoformat(), end.isoformat())
        remainder = re.sub(r"\blast\s+week\b", " ", remainder, flags=re.IGNORECASE)
    elif re.search(r"\bthis\s+month\b", remainder, re.IGNORECASE):
        date_prefixes.append(today.isoformat()[:7])
        remainder = re.sub(r"\bthis\s+month\b", " ", remainder, flags=re.IGNORECASE)

    boards: list[str] = []
    codes: list[str] = []
    subjects: list[str] = []
    grades: list[str] = []
    score_filters: list[tuple[str, float]] = []
    needs_review_only = False
    terms: list[str] = []
    soft_years: list[str] = []
    soft_months: list[str] = []

    for tok in remainder.split():
        low = tok.lower().strip()
        if not low:
            continue
        if low in {"needs-review", "needsreview", "flagged", "is:review", "is:flagged"}:
            needs_review_only = True
            continue
        if low == "today":
            date_prefixes.append(today.isoformat())
            continue
        if low == "yesterday":
            date_prefixes.append((today - timedelta(days=1)).isoformat())
            continue
        m_sc = _SCORE_OP_RE.match(low)
        if m_sc:
            score_filters.append((m_sc.group(1), float(m_sc.group(2))))
            continue
        m_kv = _KV_RE.match(tok)
        if m_kv:
            k, v = m_kv.group(1).lower(), m_kv.group(2).strip().lower()
            if k in {"board", "exam"}:
                boards.append(v)
            elif k in {"code", "paper"}:
                codes.append(v)
            elif k in {"subject", "subj"}:
                subjects.append(v)
            elif k == "grade":
                grades.append(v.upper())
            elif k == "date":
                date_prefixes.append(v)
            elif k == "is" and v in {"review", "flagged", "needs-review"}:
                needs_review_only = True
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", low) or re.fullmatch(r"\d{4}-\d{2}", low):
            date_prefixes.append(low)
            continue
        if re.fullmatch(r"20\d{2}", low):
            soft_years.append(low)
            terms.append(low)
            continue
        if low in _MONTH_NUM:
            soft_months.append(_MONTH_NUM[low])
            terms.append(low)
            continue
        terms.append(low)

    return {
        "raw": raw,
        "phrases": phrases,
        "terms": terms,
        "boards": boards,
        "codes": codes,
        "subjects": subjects,
        "grades": grades,
        "scoreFilters": score_filters,
        "datePrefixes": date_prefixes,
        "dateRange": date_range,
        "softYears": soft_years,
        "softMonths": soft_months,
        "needsReviewOnly": needs_review_only,
    }


def _extract_row_fields(row: dict[str, Any]) -> dict[str, str]:
    audit = row.get("audit") if isinstance(row.get("audit"), dict) else {}
    paper_code = str(row.get("paperCode") or audit.get("paperCode") or "").strip()
    exam_board = str(row.get("examBoard") or audit.get("examBoard") or "").strip()
    exam_session = str(row.get("examSession") or audit.get("examSession") or "").strip()
    uploaded_date, _ = _record_dates(row)
    source_files = row.get("sourceFileNames") or audit.get("sourceFileNames") or []
    if not (paper_code and exam_board and uploaded_date):
        bf = backfill_history_metadata(row)
        paper_code = paper_code or bf.get("paperCode", "")
        exam_board = exam_board or bf.get("examBoard", "")
        exam_session = exam_session or bf.get("examSession", "")
        uploaded_date = uploaded_date or bf.get("uploadedDate", "")
        if not source_files:
            source_files = bf.get("sourceFileNames") or []
    files_str = " ".join(str(x) for x in source_files if x) if isinstance(source_files, list) else str(source_files)
    feedback_str = " ".join(
        str(x) for x in (row.get("overallFeedback") or "", row.get("studentSummary") or "") if x
    )
    return {
        "paperCode": paper_code,
        "studentName": str(row.get("studentName") or ""),
        "paperTitle": str(row.get("paperTitle") or ""),
        "examBoard": exam_board,
        "subject": str(row.get("subject") or ""),
        "examSession": exam_session,
        "sourceFileNames": files_str,
        "uploadedDate": uploaded_date,
        "overallFeedback": feedback_str,
    }


def _score_filter_match(score_pct: float, op: str, target: float) -> bool:
    if op == ">=":
        return score_pct + 1e-6 >= target
    if op == "<=":
        return score_pct - 1e-6 <= target
    if op == ">":
        return score_pct > target
    if op == "<":
        return score_pct < target
    return True


def search_history_records(
    rows: list[dict[str, Any]],
    *,
    query: str = "",
    subject: str = "",
    exam_board: str = "",
    needs_review: Optional[bool] = None,
    sort_by: str = "relevance",
    now: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """Filter and rank history records using structured filters, BM25F, fuzzy & synonym matching."""
    if not rows:
        return []
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    parsed = parse_history_query(query, now=now_dt)
    subj_filter = str(subject or "").strip().lower()
    if subj_filter == "all":
        subj_filter = ""
    board_filter = str(exam_board or "").strip().lower()
    if board_filter == "all":
        board_filter = ""

    # Pre-tokenize documents and compute corpus averages for BM25F.
    docs: list[tuple[dict[str, Any], dict[str, str], dict[str, list[str]], str, Optional[datetime], float, str]] = []
    field_len_sums: dict[str, int] = {k: 0 for k in _FIELD_WEIGHTS}
    df_counts: dict[str, int] = {}

    for row in rows:
        if not isinstance(row, dict):
            continue
        fields = _extract_row_fields(row)
        up_date, up_dt = _record_dates(row)
        pct = _record_percentage(row)
        grade = _record_grade_band(row)

        # Hard facet filters
        if subj_filter and fields["subject"].strip().lower() != subj_filter:
            continue
        if board_filter:
            b_low = fields["examBoard"].strip().lower()
            b_syns = _expand_synonyms(board_filter)
            if not any(syn in b_low for syn in b_syns):
                continue
        is_rev = bool(row.get("needsReview") or row.get("definitelyNeedsHumanRevision"))
        if needs_review is True and not is_rev:
            continue
        if needs_review is False and is_rev:
            continue
        if parsed["needsReviewOnly"] and not is_rev:
            continue
        if parsed["boards"]:
            b_low = fields["examBoard"].lower()
            if not all(any(syn in b_low for syn in _expand_synonyms(bf)) for bf in parsed["boards"]):
                continue
        if parsed["codes"]:
            c_norm = _norm_code(fields["paperCode"] + " " + fields["paperTitle"] + " " + fields["sourceFileNames"])
            if not all(_norm_code(cf) in c_norm for cf in parsed["codes"]):
                continue
        if parsed["subjects"]:
            s_low = (fields["subject"] + " " + fields["paperTitle"]).lower()
            if not all(any(syn in s_low for syn in _expand_synonyms(sf)) for sf in parsed["subjects"]):
                continue
        if parsed["grades"]:
            if not any(grade == gf for gf in parsed["grades"]):
                continue
        if parsed["scoreFilters"]:
            if not all(_score_filter_match(pct, op, val) for op, val in parsed["scoreFilters"]):
                continue
        if parsed["datePrefixes"]:
            date_hay = f"{up_date} {fields['examSession']} {row.get('createdAt') or ''}".lower()
            if not all(dp in date_hay for dp in parsed["datePrefixes"]):
                continue
        if parsed["dateRange"]:
            lo, hi = parsed["dateRange"]
            if not (up_date and lo <= up_date <= hi):
                continue

        tok_fields = {k: _tokenize(v) for k, v in fields.items()}
        for k, toks in tok_fields.items():
            field_len_sums[k] += len(toks)
        doc_vocab = {t for toks in tok_fields.values() for t in toks}
        for t in doc_vocab:
            df_counts[t] = df_counts.get(t, 0) + 1
        docs.append((row, fields, tok_fields, up_date, up_dt, pct, grade))

    n_docs = len(docs)
    if n_docs == 0:
        return []

    has_ranking_query = bool(parsed["terms"] or parsed["phrases"])
    avg_flens = {k: max(1.0, field_len_sums[k] / float(n_docs)) for k in _FIELD_WEIGHTS}
    k1, b = 1.2, 0.55

    scored_results: list[tuple[float, float, float, str, dict[str, Any]]] = []
    for row, fields, tok_fields, _up_date, up_dt, pct, _grade in docs:
        ts_val = up_dt.timestamp() if up_dt is not None else 0.0
        name_key = str(row.get("studentName") or "").lower()

        if not has_ranking_query:
            scored_results.append((0.0, ts_val, pct, name_key, dict(row)))
            continue

        total_score = 0.0
        matched_fields: list[str] = []
        match_terms: set[str] = set()
        terms_hit = 0
        joined_all = " ".join(v.lower() for v in fields.values())
        norm_code_hay = _norm_code(fields["paperCode"])
        norm_title_hay = _norm_code(fields["paperTitle"] + " " + fields["sourceFileNames"])

        # Phrase bonuses
        phrase_ok = True
        for ph in parsed["phrases"]:
            if ph in joined_all:
                total_score += 8.0
                match_terms.add(ph)
                for fk, fv in fields.items():
                    if ph in fv.lower() and fk not in matched_fields:
                        matched_fields.append(fk)
            else:
                phrase_ok = False
        if not phrase_ok:
            continue

        for q_term in parsed["terms"]:
            q_norm = _norm_code(q_term)
            syns = _expand_synonyms(q_term)
            best_term_score = 0.0
            q_max_dist = 0 if len(q_term) < 4 else (1 if len(q_term) <= 6 else 2)

            # Fast normalized code match boost (e.g. wma1301 -> WMA13/01)
            if len(q_norm) >= 4 and (q_norm in norm_code_hay or q_norm in norm_title_hay):
                code_boost = 9.0 if q_norm in norm_code_hay else 5.0
                if code_boost > best_term_score:
                    best_term_score = code_boost
                    match_terms.add(q_term)
                    target_f = "paperCode" if q_norm in norm_code_hay else "paperTitle"
                    if target_f not in matched_fields:
                        matched_fields.append(target_f)

            for fname, weight in _FIELD_WEIGHTS.items():
                ftoks = tok_fields[fname]
                if not ftoks:
                    continue
                fval_low = fields[fname].lower()
                dl = len(ftoks)
                avgdl = avg_flens[fname]

                # Exact & synonym matches in this field
                tf_exact = 0.0
                matched_here = ""
                for syn in syns:
                    if " " in syn:
                        if syn in fval_low:
                            tf_exact += 0.9 if syn != q_term else 1.5
                            matched_here = syn
                    else:
                        c = ftoks.count(syn)
                        if c:
                            tf_exact += c * (1.0 if syn == q_term else 0.85)
                            matched_here = syn
                        elif len(syn) >= 2 and any(t.startswith(syn) for t in ftoks):
                            tf_exact += 0.75 if syn == q_term else 0.6
                            matched_here = syn

                # Fuzzy Damerau-Levenshtein & trigram fallback when exact/prefix missed
                if tf_exact == 0.0 and q_max_dist > 0:
                    best_fuzzy = 0.0
                    for tok in ftoks:
                        if len(tok) < 3:
                            continue
                        d = _damerau_levenshtein(q_term, tok, max_dist=q_max_dist)
                        if d <= q_max_dist:
                            sim = 1.0 - (d / float(max(len(q_term), len(tok))))
                            if sim > best_fuzzy:
                                best_fuzzy = sim
                                matched_here = tok
                        elif len(q_norm) >= 4:
                            jacc = _trigram_jaccard(q_norm, tok)
                            if jacc >= 0.45 and jacc * 0.75 > best_fuzzy:
                                best_fuzzy = jacc * 0.75
                                matched_here = tok
                    if best_fuzzy > 0.0:
                        tf_exact = best_fuzzy * 0.72
                elif tf_exact == 0.0 and len(q_norm) >= 3 and fname in {"paperCode", "studentName", "paperTitle"}:
                    if _is_subsequence(q_norm, _norm_code(fval_low)):
                        tf_exact = 0.35
                        matched_here = q_term

                if tf_exact > 0.0:
                    df = df_counts.get(q_term, 1)
                    idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                    bm25 = idf * (tf_exact * (k1 + 1.0)) / (tf_exact + k1 * (1.0 - b + b * (dl / avgdl)))
                    cand_score = weight * bm25
                    if cand_score > best_term_score:
                        best_term_score = cand_score
                    if fname not in matched_fields:
                        matched_fields.append(fname)
                    if matched_here:
                        match_terms.add(matched_here)

            if best_term_score > 0.0:
                total_score += best_term_score
                terms_hit += 1

        # Require at least one matching term when user gave a ranking query; require all terms for tight multi-word queries
        # unless a soft year/month token was paired.
        if terms_hit == 0:
            continue
        req_hits = len(parsed["terms"]) if len(parsed["terms"]) <= 2 else max(2, len(parsed["terms"]) - 1)
        if terms_hit < req_hits:
            continue

        # Gentle recency tie-break (0..0.45 pts)
        if up_dt is not None:
            age_days = max(0.0, (now_dt - up_dt).total_seconds() / 86400.0)
            total_score += 0.45 / (1.0 + math.log1p(age_days))

        enriched = dict(row)
        enriched["_searchScore"] = round(total_score, 4)
        enriched["_matchedFields"] = matched_fields[:4]
        enriched["_matchTerms"] = sorted(match_terms, key=len, reverse=True)[:8]
        scored_results.append((total_score, ts_val, pct, name_key, enriched))

    mode = str(sort_by or "relevance").strip().lower()
    if mode == "newest":
        scored_results.sort(key=lambda x: (-x[1], -x[0]))
    elif mode == "oldest":
        scored_results.sort(key=lambda x: (x[1], -x[0]))
    elif mode == "score_desc":
        scored_results.sort(key=lambda x: (-x[2], -x[1]))
    elif mode == "score_asc":
        scored_results.sort(key=lambda x: (x[2], -x[1]))
    elif mode == "name_asc":
        scored_results.sort(key=lambda x: (x[3], -x[1]))
    else:
        if has_ranking_query:
            scored_results.sort(key=lambda x: (-x[0], -x[1]))
        else:
            scored_results.sort(key=lambda x: (-x[1], -x[0]))

    return [item[4] for item in scored_results]
