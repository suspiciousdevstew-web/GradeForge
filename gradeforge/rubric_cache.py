# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from threading import RLock
from typing import Any, Optional

from .mark_budget import resolve_and_audit_rubric_mark_budget
from .precision_rubric import enrich_rubric_for_precision, main_question_prefix, normalize_question_key
from .rag import extract_paper_code
from .rubric import parse_rubric
from .schemas import AtomicMarkPoint, RubricItem
from .storage import SqliteListStore

COMPILER_SCHEMA_VERSION = "6.0.0-r3"
_CACHE_MAX_ENTRIES = 64
_MEMORY_CACHE: OrderedDict[str, tuple[list[RubricItem], float, dict[str, Any]]] = OrderedDict()
_CACHE_LOCK = RLock()

_TABLE_HEADER_LINE_RE = re.compile(
    r"(?im)^\s*(?:"
    r"question\s*\|\s*(?:answer|marks?|guidance).*|"
    r"part\s*\|\s*marks?\s*\|\s*(?:notes?|guidance).*|"
    r"(?:page\s+\d+\s+of\s+\d+|pmt\s*$)|"
    r"(?:AO\d\s+\d\.\d[a-z]?\s*$)"
    r")\s*$"
)

_MARK_TOGETHER_RE = re.compile(
    r"(?i)\bmark\s+(?:parts?\s+)?\(([a-h]|i{1,3}|iv|v)\)\s*(?:,|and|&)\s*\(([a-h]|i{1,3}|iv|v)\)\s+together\b"
    r"|\bparts?\s+\(([a-h]|i{1,3}|iv|v)\)\s*(?:,|and|&)\s*\(([a-h]|i{1,3}|iv|v)\)\s+(?:are\s+)?marked\s+together\b"
)


def clear_compiled_rubric_cache() -> None:
    with _CACHE_LOCK:
        _MEMORY_CACHE.clear()


def sanitize_mark_scheme_table_artifacts(criteria: str) -> str:
    """Remove leaked PDF table column headers and page markers without altering math, operators, or mark codes."""
    if not criteria:
        return ""
    kept_lines: list[str] = []
    for ln in str(criteria).splitlines():
        s = ln.strip()
        if not s or _TABLE_HEADER_LINE_RE.match(s):
            continue
        kept_lines.append(ln.rstrip())
    cleaned = "\n".join(kept_lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def extract_point_directive_flags(pt: AtomicMarkPoint, item_criteria: str = "") -> dict[str, bool]:
    """Extract per-point exam-board directive flags (ft / cao / cso / isw) deterministically."""
    code = str(pt.markCode or "").strip().lower()
    req_blob = f"{pt.requirement} {pt.examinerNote}".lower()
    full_blob = f"{req_blob} {item_criteria.lower()}"
    return {
        "ft": bool(code.endswith(("ft", "f")) or re.search(r"\b(?:ft|follow\s+through|their\s+[a-z])\b", req_blob)),
        "cao": bool("cao" in code or re.search(r"\b(?:cao|correct\s+answer\s+only)\b", req_blob)),
        "cso": bool("*" in code or "cso" in code or re.search(r"\b(?:cso|correct\s+solution\s+only|answer\s+given|\bag\b)\b", req_blob)),
        "isw": bool("isw" in code or re.search(r"\b(?:isw|ignore\s+subsequent\s+working)\b", full_blob)),
    }


def detect_mark_parts_together_groups(mark_scheme_text: str, rubric: list[RubricItem]) -> dict[str, list[str]]:
    """Map canonical question numbers to sibling parts explicitly flagged 'Mark parts (a) and (b) together'."""
    if not mark_scheme_text or len(rubric) < 2:
        return {}
    by_main: dict[str, list[RubricItem]] = {}
    for item in rubric:
        grp = main_question_prefix(item.questionNumber)
        if grp:
            by_main.setdefault(grp, []).append(item)

    together: dict[str, list[str]] = {}
    q_header_re = re.compile(r"(?im)^\s*(?:Question\s+)?(\d{1,2})\s*(?:\([a-h]\)|[.:])")
    sections = list(q_header_re.finditer(mark_scheme_text))
    for grp, items in by_main.items():
        if len(items) < 2:
            continue
        snippets: list[str] = [it.criteria or "" for it in items]
        for idx, m in enumerate(sections):
            if m.group(1) == grp:
                end_pos = sections[idx + 1].start() if idx + 1 < len(sections) else len(mark_scheme_text)
                snippets.append(mark_scheme_text[m.start() : min(end_pos, m.start() + 3500)])
        sec_blob = "\n".join(snippets)
        for tm in _MARK_TOGETHER_RE.finditer(sec_blob):
            p1 = (tm.group(1) or tm.group(3) or "").lower()
            p2 = (tm.group(2) or tm.group(4) or "").lower()
            if not p1 or not p2:
                continue
            cand1 = f"{grp}({p1.upper()})"
            cand2 = f"{grp}({p2.upper()})"
            norm_map = {normalize_question_key(it.questionNumber): it.questionNumber for it in items}
            real1 = norm_map.get(normalize_question_key(cand1))
            real2 = norm_map.get(normalize_question_key(cand2))
            if real1 and real2 and real1 != real2:
                together.setdefault(real1, [])
                if real2 not in together[real1]:
                    together[real1].append(real2)
                together.setdefault(real2, [])
                if real1 not in together[real2]:
                    together[real2].append(real1)
    return together


def _annotate_compiled_rubric(
    rubric: list[RubricItem],
    *,
    mark_scheme_text: str,
    paper_code: str,
) -> list[RubricItem]:
    together_map = detect_mark_parts_together_groups(mark_scheme_text, rubric)
    annotated: list[RubricItem] = []
    for item in rubric:
        clean_crit = sanitize_mark_scheme_table_artifacts(item.criteria)
        flags_map = {
            pt.pointId: extract_point_directive_flags(pt, clean_crit)
            for pt in (item.atomicPoints or [])
        }
        meta = dict(item.scoringMeta or {})
        meta["pointFlags"] = flags_map
        meta["paperCode"] = item.paperCode or paper_code
        sibs = together_map.get(item.questionNumber) or []
        if sibs:
            meta["markTogetherSiblings"] = sibs
        annotated.append(
            item.model_copy(
                update={
                    "paperCode": item.paperCode or paper_code,
                    "criteria": clean_crit or item.criteria,
                    "scoringMeta": meta,
                }
            )
        )
    return annotated


def _build_rubric_cache_key(
    *,
    paper_code: str,
    mark_scheme_text: str,
    question_paper_text: str,
    student_text: str = "",
    requested_max_marks: float,
    reference_graphics: Optional[dict[str, str]],
    spatial_pages: Optional[list[dict[str, Any]]],
) -> str:
    ref_keys = ",".join(sorted(str(k) for k in (reference_graphics or {}).keys()))
    stems_sig = ""
    if not question_paper_text.strip() and spatial_pages:
        parts = []
        for pg in spatial_pages[:12]:
            blk_txt = " ".join(str(b.get("text") or "")[:60] for b in (pg.get("printedBlocks") or [])[:4])
            if blk_txt:
                parts.append(f"{pg.get('pageNumber')}:{blk_txt}")
        stems_sig = "|".join(parts)
    stu_headings_sig = ""
    if not paper_code and student_text.strip():
        stu_headings_sig = "|".join(re.findall(r"(?im)^\s*(?:Q(?:uestion)?\.?\s*\d+|\d+\s*\([a-h]\))", student_text)[:24])
    h = hashlib.sha256()
    for part in (
        COMPILER_SCHEMA_VERSION,
        paper_code,
        f"{float(requested_max_marks):.2f}",
        mark_scheme_text,
        question_paper_text,
        ref_keys,
        stems_sig,
        stu_headings_sig,
    ):
        h.update(str(part).encode("utf-8", errors="ignore"))
        h.update(b"\x00")
    return f"{paper_code or 'generic'}_{h.hexdigest()[:24]}"


def compile_or_load_cached_rubric(
    *,
    mark_scheme_text: str,
    question_paper_text: str = "",
    student_text: str = "",
    requested_max_marks: float = 100.0,
    spatial_pages: Optional[list[dict[str, Any]]] = None,
    reference_graphics: Optional[dict[str, str]] = None,
    use_cache: bool = True,
) -> tuple[list[RubricItem], float, dict[str, Any]]:
    """Compile and budget-audit a mark scheme with content-SHA256 + paper-code caching."""
    paper_code = extract_paper_code(mark_scheme_text[:2500], question_paper_text[:2500])
    # Only cache when mark_scheme_text is non-empty; empty mark scheme falls back to student headings
    can_cache = bool(use_cache and str(mark_scheme_text or "").strip())
    cache_key = _build_rubric_cache_key(
        paper_code=paper_code,
        mark_scheme_text=mark_scheme_text,
        question_paper_text=question_paper_text,
        student_text=student_text,
        requested_max_marks=requested_max_marks,
        reference_graphics=reference_graphics,
        spatial_pages=spatial_pages,
    )

    if can_cache:
        with _CACHE_LOCK:
            hit = _MEMORY_CACHE.get(cache_key)
            if hit is not None:
                _MEMORY_CACHE.move_to_end(cache_key)
                r_items, r_max, r_audit = hit
                return [it.model_copy(deep=True) for it in r_items], r_max, {**r_audit, "rubricCacheHit": True, "cacheLayer": "memory"}
        try:
            store = SqliteListStore("compiled_rubrics")
            for row in store.read():
                if row.get("id") == cache_key and isinstance(row.get("items"), list):
                    r_items = [RubricItem(**it) for it in row["items"]]
                    r_max = float(row.get("maxMarks") or requested_max_marks)
                    r_audit = dict(row.get("budgetAudit") or {})
                    with _CACHE_LOCK:
                        _MEMORY_CACHE[cache_key] = (r_items, r_max, r_audit)
                        if len(_MEMORY_CACHE) > _CACHE_MAX_ENTRIES:
                            _MEMORY_CACHE.popitem(last=False)
                    return [it.model_copy(deep=True) for it in r_items], r_max, {**r_audit, "rubricCacheHit": True, "cacheLayer": "sqlite"}
        except Exception:
            pass

    clean_ms = sanitize_mark_scheme_table_artifacts(mark_scheme_text) if mark_scheme_text else ""
    raw_rubric = parse_rubric(clean_ms or mark_scheme_text, requested_max_marks)
    rubric = enrich_rubric_for_precision(
        raw_rubric,
        question_paper_text=question_paper_text,
        mark_scheme_text=clean_ms or mark_scheme_text,
        student_text=student_text,
        requested_max_marks=requested_max_marks,
        spatial_pages=spatial_pages,
        reference_graphics=reference_graphics,
    )
    rubric, resolved_max, budget_audit = resolve_and_audit_rubric_mark_budget(
        rubric,
        requested_max_marks=requested_max_marks,
        mark_scheme_text=clean_ms or mark_scheme_text,
        question_paper_text=question_paper_text,
        student_text=student_text,
        spatial_pages=spatial_pages,
    )
    rubric = _annotate_compiled_rubric(rubric, mark_scheme_text=clean_ms or mark_scheme_text, paper_code=paper_code)
    out_audit = {**budget_audit, "rubricCacheHit": False, "paperCode": paper_code, "cacheKey": cache_key}

    if can_cache and rubric:
        with _CACHE_LOCK:
            _MEMORY_CACHE[cache_key] = ([it.model_copy(deep=True) for it in rubric], float(resolved_max), dict(budget_audit))
            if len(_MEMORY_CACHE) > _CACHE_MAX_ENTRIES:
                _MEMORY_CACHE.popitem(last=False)
        try:
            store = SqliteListStore("compiled_rubrics")
            rows = [r for r in store.read() if r.get("id") != cache_key]
            rows.append(
                {
                    "id": cache_key,
                    "paperCode": paper_code,
                    "maxMarks": float(resolved_max),
                    "budgetAudit": dict(budget_audit),
                    "items": [it.model_dump() for it in rubric],
                }
            )
            store.write(rows[-64:])
        except Exception:
            pass

    return rubric, float(resolved_max), out_audit
