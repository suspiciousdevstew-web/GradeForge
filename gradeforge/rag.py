# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Iterable, Sequence

TOKEN_RE = re.compile(r"[a-z][a-z0-9+\-]{1,}|\d+(?:\.\d+)?|[\u4e00-\u9fff]+", re.IGNORECASE)
CJK_RE = re.compile(r"[\u3400-\u9fff]")
PAPER_CODE_RE = re.compile(
    r"\b((?:[A-Z]{2,4}\d{2,3}|[0-9][A-Z]{2}[0-9]|\d{4})\s*[/_\-]\s*[0-9]{1,2}|P\d{5}[A-Z])\b",
    re.IGNORECASE,
)
RULE_QUESTION_TAG_RE = re.compile(
    r"(?i)\b(?:q(?:uestion)?\s*([1-9][0-9]?(?:\([a-z0-9ivx]+\))*)|([1-9][0-9]?(?:\([a-z0-9ivx]+\))+))"
)
RULE_EXPLICIT_UNIT_RE = re.compile(
    r"(?<!\w)(?:KiB|MiB|GiB|TiB|kB|MB|GB|TB|kbps|Mbps|Gbps|kHz|MHz|GHz|Hz|mol\s*dm\^-3|kJ\s*mol\^-1|m/s\^?2|m/s|kg|cm|mm|km|kPa|Pa|mA|kW|kV|mV|eV)(?!\w)"
)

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
    "is",
    "in",
    "on",
    "at",
    "to",
    "of",
    "or",
    "an",
    "as",
    "by",
    "be",
    "do",
    "if",
    "it",
    "no",
    "so",
    "up",
    "we",
    "he",
    "my",
    "us",
    "go",
    "me",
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
}
CJK_STOPWORDS = {"的", "了", "和", "是", "在", "有", "与", "及", "或", "将", "把", "被", "也", "都", "而", "对", "为", "中"}


def _norm_q_id(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _norm_paper_code(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    m = PAPER_CODE_RE.search(raw)
    target = m.group(1) if m else raw
    return re.sub(r"[\s_\-]+", "/", target).upper()


def extract_paper_code(*texts: str) -> str:
    """Extract canonical syllabus/component paper code (e.g. '9618/11', '9709/32') when present."""
    for txt in texts:
        if not txt:
            continue
        m = PAPER_CODE_RE.search(txt)
        if m:
            return re.sub(r"[\s_\-]+", "/", m.group(1)).upper()
    return ""


def _rule_matches_deterministic_scope(
    row: dict[str, Any],
    *,
    paper_code: str = "",
    question_id: str = "",
    required_units: Sequence[str] = (),
) -> bool:
    """
    Enforce deterministic `(paper_code, question_id)` lookup & unit-rule isolation so external rules
    (such as `'deduct 1 mark if required units MB missing'` from another paper/question) never leak
    into unrelated questions like `Q3`.
    """
    row_paper = _norm_paper_code(row.get("paperCode") or "")
    if not row_paper:
        row_paper = extract_paper_code(str(row.get("source") or ""), str(row.get("rule") or ""))
    active_paper = _norm_paper_code(paper_code)
    if row_paper and active_paper and row_paper != active_paper:
        return False

    row_qid = _norm_q_id(row.get("questionId") or "")
    if row_paper and row_qid and not active_paper:
        return False
    if not row_qid:
        qtype_raw = str(row.get("questionType") or "").strip()
        m_qt = RULE_QUESTION_TAG_RE.fullmatch(qtype_raw)
        if m_qt:
            row_qid = _norm_q_id(m_qt.group(1) or m_qt.group(2))
        else:
            m_rule_q = RULE_QUESTION_TAG_RE.search(str(row.get("rule") or ""))
            if m_rule_q:
                row_qid = _norm_q_id(m_rule_q.group(1) or m_rule_q.group(2))

    active_qid = _norm_q_id(question_id)
    if row_qid and active_qid:
        # Allow exact sub-question match or parent-question prefix match (e.g. rule on '3' applies to '3(a)', never to '2(a)')
        is_exact = row_qid == active_qid
        is_parent_prefix = active_qid.startswith(row_qid) and len(active_qid) > len(row_qid) and not active_qid[len(row_qid)].isdigit()
        if not (is_exact or is_parent_prefix):
            return False

    # Prevent specific unit-deduction rules (e.g. 'MB', 'KiB', 'mol dm^-3') from contaminating questions without that unit
    rule_text = str(row.get("rule") or "")
    rule_low = rule_text.lower()
    if any(w in rule_low for w in ("deduct", "penalize", "penalise", "lose", "missing")) and "unit" in rule_low:
        rule_units = {u.lower() for u in RULE_EXPLICIT_UNIT_RE.findall(rule_text)}
        item_units = {str(u).strip().lower() for u in (required_units or ()) if str(u).strip()}
        if rule_units:
            if not (row_qid and active_qid and row_qid == active_qid) and not (rule_units & item_units):
                return False
        elif not item_units and not (row_qid and active_qid and row_qid == active_qid):
            return False

    return True


def retrieve_scoped_rules(
    *,
    subject: str,
    query: str,
    rows: Iterable[dict[str, Any]],
    paper_code: str = "",
    question_id: str = "",
    required_units: Sequence[str] = (),
    limit: int = 5,
    min_score: float = 0.08,
) -> list[dict[str, Any]]:
    """
    Deterministic `(paper_code, question_id)` scoped rule lookup first, followed by filtered subject
    rules that pass strict paper/question/unit isolation gates.
    """
    exact_matches: list[dict[str, Any]] = []
    candidate_rows: list[dict[str, Any]] = []
    active_paper = _norm_paper_code(paper_code)
    active_qid = _norm_q_id(question_id)

    for row in rows:
        if not _rule_matches_deterministic_scope(
            row,
            paper_code=paper_code,
            question_id=question_id,
            required_units=required_units,
        ):
            continue
        r_paper = _norm_paper_code(row.get("paperCode") or "") or extract_paper_code(str(row.get("source") or ""), str(row.get("rule") or ""))
        r_qid = _norm_q_id(row.get("questionId") or "")
        if active_qid and r_qid == active_qid and (not active_paper or not r_paper or r_paper == active_paper):
            enriched = dict(row)
            enriched["_ragScore"] = 1.0
            exact_matches.append(enriched)
        else:
            candidate_rows.append(row)

    remaining = max(0, limit - len(exact_matches))
    ranked_general = (
        retrieve_relevant_rules(
            subject=subject,
            query=query,
            rows=candidate_rows,
            limit=remaining,
            min_score=min_score,
        )
        if remaining > 0 and candidate_rows
        else []
    )
    return [*exact_matches[:limit], *ranked_general[:remaining]]


def retrieve_relevant_rules(
    *,
    subject: str,
    query: str,
    rows: Iterable[dict[str, Any]],
    limit: int = 6,
    min_score: float = 0.08,
    exclude_paper_question_scoped: bool = False,
) -> list[dict[str, Any]]:
    """Hybrid Okapi BM25 + character 3-gram Jaccard + subject/question-type boost."""
    query_tokens_list = tokenize(f"{subject} {query}")
    if not query_tokens_list:
        return []
    query_tokens = Counter(query_tokens_list)
    query_trigrams = _char_trigrams(f"{subject} {query}")

    docs: list[tuple[dict[str, Any], Counter[str], int, set[str]]] = []
    df: Counter[str] = Counter()
    for row in rows:
        if exclude_paper_question_scoped and str(row.get("paperCode") or "").strip() and str(row.get("questionId") or "").strip():
            continue
        row_subject = str(row.get("subject") or "General")
        row_text = _row_text(row)
        toks = tokenize(f"{row_subject} {row_text}")
        if not toks:
            continue
        tf = Counter(toks)
        for t in tf:
            df[t] += 1
        docs.append((row, tf, len(toks), _char_trigrams(f"{row_subject} {row_text}")))

    if not docs:
        return []

    n_docs = len(docs)
    avgdl = sum(dl for _r, _tf, dl, _tg in docs) / max(1, n_docs)
    k1 = 1.5
    b = 0.75
    query_low = (query or "").lower()

    scored: list[tuple[float, dict[str, Any]]] = []
    for row, tf, dl, row_trigrams in docs:
        bm25 = 0.0
        for term, q_freq in query_tokens.items():
            f = tf.get(term, 0)
            if f == 0:
                continue
            idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            denom = f + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            bm25 += idf * (f * (k1 + 1.0) / max(1e-9, denom)) * min(2.0, 1.0 + 0.2 * (q_freq - 1))

        # Normalize BM25 to [0, ~1] range and blend with character 3-gram Jaccard for morphological tolerance
        norm_bm25 = bm25 / (bm25 + 2.5) if bm25 > 0 else 0.0
        cos_sim = _cosine(query_tokens, tf)
        trigram_sim = _jaccard(query_trigrams, row_trigrams)
        score = norm_bm25 * 0.55 + cos_sim * 0.25 + trigram_sim * 0.35

        row_subject = str(row.get("subject") or "General")
        if row_subject.lower() == subject.lower():
            score += 0.2
        elif row_subject.lower() == "general":
            score += 0.08

        question_type = str(row.get("questionType") or "").strip().lower()
        if question_type and question_type in query_low:
            score += 0.15

        if score >= min_score:
            enriched = dict(row)
            enriched["_ragScore"] = round(score, 3)
            scored.append((score, enriched))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [row for _score, row in scored[:limit]]


def _row_text(row: dict[str, Any]) -> str:
    return " ".join(
        str(row.get(key) or "")
        for key in ("questionType", "rule", "reasoning", "source")
    )


def _char_trigrams(text: str) -> set[str]:
    cleaned = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(cleaned) < 3:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 3] for i in range(len(cleaned) - 2)}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    inter = len(left & right)
    if inter == 0:
        return 0.0
    return inter / len(left | right)


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in TOKEN_RE.findall(text or ""):
        if CJK_RE.search(raw):
            chars = [ch for ch in raw if ch not in CJK_STOPWORDS]
            if not chars:
                continue
            if len(chars) == 1:
                tokens.append(chars[0])
            else:
                for idx in range(len(chars) - 1):
                    tokens.append(chars[idx] + chars[idx + 1])
            continue
        lowered = raw.lower()
        if lowered in STOPWORDS:
            continue
        if len(lowered) == 2 and lowered.isalpha() and lowered not in {
            "ai", "os", "ip", "io", "ui", "ux", "db", "ml", "ph", "dc", "ac", "uv", "ir",
        }:
            continue
        tokens.append(lowered)
    return tokens


def _cosine(left: Counter[str], right: Counter[str]) -> float:
    common = set(left) & set(right)
    numerator = sum(left[token] * right[token] for token in common)
    left_norm = math.sqrt(sum(value * value for value in left.values()))
    right_norm = math.sqrt(sum(value * value for value in right.values()))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return numerator / (left_norm * right_norm)
