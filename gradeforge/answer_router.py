# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import re
import time
from difflib import SequenceMatcher
from typing import Any, Callable, Iterable, Optional

from .logging_utils import log
from .rubric import (
    BOILERPLATE_LINE_PATTERNS,
    _is_likely_printed_question_line,
    is_exam_cover_or_instruction_page_text,
    sanitize_question_stem_for_item,
    split_question_hierarchy,
    strip_crossed_out_text_markup,
    strip_exam_cover_page_blocks,
    strip_trailing_mark_bracket,
    tokenize,
)
from .schemas import RubricItem
from .utils import emit_progress, truncate_middle


_SHARED_ZONE_PREFIX_RE = re.compile(r"^\[Shared Question [^\]]+\]:\s*\n?", re.IGNORECASE)
_ROUTED_PREFIX_RE = re.compile(r"^\[(?:Re-attributed|Shared/Routed)[^\]]+\]:\s*\n?", re.IGNORECASE)

_GENERIC_EXAM_WORDS = {
    "use",
    "using",
    "find",
    "show",
    "determine",
    "state",
    "give",
    "explain",
    "describe",
    "calculate",
    "work",
    "working",
    "answer",
    "question",
    "hence",
    "otherwise",
    "value",
    "values",
    "form",
    "simplest",
    "exact",
    "following",
    "data",
    "used",
    "make",
    "made",
    "one",
    "two",
    "three",
    "four",
    "marks",
    "mark",
    "check",
    "part",
    "line",
    "lines",
    "area",
    "write",
    "written",
}

_MATH_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_DISTINCTIVE_DOMAIN_RE = re.compile(
    r"(?i)\b(?:sin|cos|tan|sec|cosec|cot|sinh|cosh|tanh|arcsin|arccos|arctan|ln|log|exp|"
    r"select|from|where|count|sum|join|group|order|xor|nor|nand|xnor|ram|rom|lan|wan|usb|"
    r"ethernet|tcp|dns|dhcp|ide|breakpoint|interpreter|compiler|assembler|dictionary|"
    r"referential|integrity|normalization|de\s*moivre|taylor|maclaurin|partial\s+fraction|"
    r"integrating\s+factor|modulus|arg|conjugate|mitosis|meiosis|osmosis|enzyme|"
    r"xylem|phloem|endothermic|exothermic|alkane|alkene|enthalpy)\b"
)


def _norm_q(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _strip_router_headers(text: str) -> str:
    s = (text or "").strip()
    s = _SHARED_ZONE_PREFIX_RE.sub("", s, count=1).strip()
    s = _ROUTED_PREFIX_RE.sub("", s, count=1).strip()
    return s


def _find_page_for_text(
    text: str,
    pages_meta: list[dict[str, Any]],
    raw_student_text: str,
) -> Optional[int]:
    lns = [ln.strip().lower() for ln in (text or "").splitlines() if len(ln.strip()) >= 6]
    if pages_meta and lns:
        best_pg: Optional[int] = None
        best_hits = 0
        for m in pages_meta:
            p_low = str(m.get("pageText") or "").lower()
            if not p_low:
                continue
            hits = sum(1 for ln in lns[:6] if ln[:28] in p_low)
            if hits > best_hits:
                best_hits = hits
                best_pg = int(m.get("globalIndex") or m.get("pageNumber") or 1)
        if best_pg is not None and best_hits >= 1:
            return best_pg

    if raw_student_text and lns:
        markers = [
            (m.start(), int(m.group(1)))
            for m in re.finditer(r"---\s*PDF\s+PAGE\s+(\d+)\s+(?:TEXT|OCR)\s*---", raw_student_text)
        ]
        if markers:
            raw_low = raw_student_text.lower()
            for probe in lns[:4]:
                pos = raw_low.find(probe[:36])
                if pos >= 0:
                    return max((p for off, p in markers if off <= pos), default=markers[0][1])
    return None


_PDF_PAGE_HDR_RE = re.compile(r"^---\s*PDF\s+PAGE\s+(\d+)\s+(?:TEXT|OCR)\s*---", re.IGNORECASE)


def collect_student_segments(
    mapped_answers: dict[str, tuple[str, str]],
    raw_student_text: str,
    detected_stems: dict[str, str],
    pages_meta: list[dict[str, Any]],
    *,
    vision_transcribed_pages: Optional[Iterable[int]] = None,
    crossed_out_snippets: Optional[Iterable[str]] = None,
) -> list[dict[str, Any]]:
    """
    Collect all student-written content slices across the script (both tentatively mapped
    segments and any substantive unclaimed blocks) for holistic belonging verification,
    excluding crossed-out/struck-through text and skipping Vision-already-transcribed pages
    during unclaimed harvesting so cancelled work is never resurrected.
    """
    from .precision import line_matches_crossed_out

    segments: list[dict[str, Any]] = []
    claimed_line_set: set[str] = set()
    seg_idx = 0

    vis_page_set = {int(p) for p in (vision_transcribed_pages or []) if int(p) > 0}
    crossed_pool = [str(s).strip() for s in (crossed_out_snippets or []) if str(s).strip()]

    clean_raw_student_text, raw_inline_x = strip_crossed_out_text_markup(strip_exam_cover_page_blocks(raw_student_text))
    if raw_inline_x:
        crossed_pool = list(dict.fromkeys([*crossed_pool, *raw_inline_x]))

    for qn, (raw_txt, src) in mapped_answers.items():
        clean_txt = _strip_router_headers(raw_txt)
        clean_txt, _ = strip_crossed_out_text_markup(clean_txt)
        if not clean_txt or is_exam_cover_or_instruction_page_text(clean_txt):
            continue
        for ln in clean_txt.splitlines():
            s_ln = ln.strip().lower()
            if len(s_ln) >= 5:
                claimed_line_set.add(s_ln)
        seg_idx += 1
        segments.append(
            {
                "segmentId": f"S{seg_idx}",
                "provisionalQuestion": qn,
                "source": src,
                "pageNumber": _find_page_for_text(clean_txt, pages_meta, clean_raw_student_text),
                "text": clean_txt,
                "isSharedZone": src == "shared-main-question-zone",
            }
        )

    # Also capture any substantive unclaimed student lines not yet covered in mapped_answers or printed stems
    stem_line_set = {
        ln.strip().lower()
        for blob in (detected_stems or {}).values()
        for ln in blob.splitlines()
        if len(ln.strip()) >= 5
    }
    stem_line_set |= {
        str(ln.get("text") or "").strip().lower()
        for m in (pages_meta or [])
        for ln in (m.get("lines") or [])
        if (ln.get("isPrintedQuestion") or ln.get("ocrLayer") in {"printed_question", "margin_boilerplate", "crossed_out"})
        and len(str(ln.get("text") or "").strip()) >= 4
    }
    if clean_raw_student_text.strip():
        cur_unclaimed: list[str] = []
        current_pdf_page: Optional[int] = None

        def _flush_unclaimed(block_lines: list[str], pdf_pg: Optional[int]) -> None:
            nonlocal seg_idx
            if len("\n".join(block_lines)) < 28:
                return
            if pdf_pg is not None and pdf_pg in vis_page_set:
                return
            block = "\n".join(block_lines).strip()
            if is_exam_cover_or_instruction_page_text(block):
                return
            found_pg = _find_page_for_text(block, pages_meta, clean_raw_student_text)
            if found_pg is not None and found_pg in vis_page_set:
                return
            seg_idx += 1
            segments.append(
                {
                    "segmentId": f"S{seg_idx}",
                    "provisionalQuestion": "",
                    "source": "unclaimed-script-block",
                    "pageNumber": found_pg if found_pg is not None else pdf_pg,
                    "text": block,
                    "isSharedZone": False,
                }
            )

        for raw_ln in clean_raw_student_text.splitlines():
            ln = raw_ln.strip()
            m_hdr = _PDF_PAGE_HDR_RE.match(ln)
            if not ln or ln.startswith("--- "):
                _flush_unclaimed(cur_unclaimed, current_pdf_page)
                cur_unclaimed = []
                if m_hdr:
                    current_pdf_page = int(m_hdr.group(1))
                continue
            low = ln.lower()
            if (
                (current_pdf_page is not None and current_pdf_page in vis_page_set)
                or low in claimed_line_set
                or low in stem_line_set
                or any(p.search(ln) for p in BOILERPLATE_LINE_PATTERNS)
                or _is_likely_printed_question_line(ln)
                or (crossed_pool and line_matches_crossed_out(ln, crossed_pool))
            ):
                continue
            cur_unclaimed.append(strip_trailing_mark_bracket(ln) or ln)
        _flush_unclaimed(cur_unclaimed, current_pdf_page)
    return segments


def score_segment_rubric_affinity(text: str, item: RubricItem, stem_text: str = "") -> float:
    """Score topical/mathematical affinity between a student answer segment and a rubric item."""
    ans = (text or "").strip()
    if not ans:
        return 0.0
    ref = f"{item.criteria}\n{stem_text or item.questionStem}".strip()
    if not ref:
        return 0.0

    ans_toks = {t for t in tokenize(ans) if len(t) >= 3 and t not in _GENERIC_EXAM_WORDS}
    ref_toks = {t for t in tokenize(ref) if len(t) >= 3 and t not in _GENERIC_EXAM_WORDS}
    ans_dom = {m.lower() for m in _DISTINCTIVE_DOMAIN_RE.findall(ans)}
    ref_dom = {m.lower() for m in _DISTINCTIVE_DOMAIN_RE.findall(ref)}
    ans_nums = {
        n for n in _MATH_NUM_RE.findall(ans) if len(n.replace(".", "")) >= 2 and n not in {"10", "12", "2023", "2024", "2025", "2026"}
    }
    ref_nums = {
        n for n in _MATH_NUM_RE.findall(ref) if len(n.replace(".", "")) >= 2 and n not in {"10", "12", "2023", "2024", "2025", "2026"}
    }

    word_hits = len(ans_toks & ref_toks)
    dom_hits = len(ans_dom & ref_dom)
    num_hits = len(ans_nums & ref_nums)
    return word_hits * 1.4 + dom_hits * 2.2 + num_hits * 1.8


_EXPLICIT_STUDENT_MAIN_OVERRIDE_RE = re.compile(
    r"^\s*(?:q(?:uestion)?\.?\s*([1-9][0-9]?)|([1-9][0-9]?)\s*\([a-h]\))",
    re.IGNORECASE,
)


def _build_page_main_lock_map(pages_meta: Optional[list[dict[str, Any]]], rubric: list[RubricItem]) -> dict[int, str]:
    rubric_mains = {split_question_hierarchy(r.questionNumber)[0] for r in rubric if split_question_hierarchy(r.questionNumber)[0]}
    lock_map: dict[int, str] = {}
    for pm in (pages_meta or []):
        pno = int(pm.get("globalIndex") or pm.get("pageNumber") or 0)
        pmq = pm.get("explicitMainQuestion") or pm.get("continuedQuestion")
        if pno > 0 and pmq is not None and str(int(pmq)) in rubric_mains:
            lock_map[pno] = str(int(pmq))
    return lock_map


def apply_deterministic_cross_question_routing(
    mapped_answers: dict[str, tuple[str, str]],
    segments: list[dict[str, Any]],
    rubric: list[RubricItem],
    *,
    detected_stems: Optional[dict[str, str]] = None,
    pages_meta: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, tuple[str, str]], list[dict[str, Any]]]:
    """
    Deterministically detect severely misplaced segments (e.g., an Ethernet LAN answer mapped under
    Operating Systems or Q2 algebra mapped under Q1) and re-attribute them to their true question,
    while respecting explicit page-level main-question locks on printed worksheets/booklets.
    """
    if len(rubric) < 2 or not segments:
        return dict(mapped_answers), []

    updated = dict(mapped_answers)
    rerouted: list[dict[str, Any]] = []
    stems = detected_stems or {}
    page_main_locks = _build_page_main_lock_map(pages_meta, rubric)

    for seg in segments:
        txt = str(seg.get("text") or "").strip()
        if len(txt) < 18 or seg.get("isSharedZone"):
            continue
        prov_q = str(seg.get("provisionalQuestion") or "").strip()
        seg_pg = int(seg.get("pageNumber") or 0) if seg.get("pageNumber") is not None else 0
        locked_main = page_main_locks.get(seg_pg, "")
        if locked_main and _EXPLICIT_STUDENT_MAIN_OVERRIDE_RE.match(txt):
            locked_main = ""
        scores = {
            item.questionNumber: score_segment_rubric_affinity(
                txt,
                item,
                stem_text=stems.get(item.questionNumber, item.questionStem),
            )
            for item in rubric
            if not locked_main or split_question_hierarchy(item.questionNumber)[0] == locked_main
        }
        if not scores:
            continue
        best_q, best_score = max(scores.items(), key=lambda kv: kv[1])
        best_main = split_question_hierarchy(best_q)[0]

        if prov_q:
            prov_main = split_question_hierarchy(prov_q)[0]
            if locked_main and prov_main == locked_main:
                continue
            if best_main == prov_main:
                continue
            prov_group_best = max(
                (scores.get(r.questionNumber, 0.0) for r in rubric if split_question_hierarchy(r.questionNumber)[0] == prov_main),
                default=0.0,
            )
            if prov_group_best <= 1.0 and best_score >= 4.2 and best_score >= prov_group_best * 3.5 + 1.5:
                existing_prov = _strip_router_headers((updated.get(prov_q, ("", ""))[0] or ""))
                if existing_prov == txt:
                    updated.pop(prov_q, None)
                existing_best, existing_src = updated.get(best_q, ("", ""))
                tagged = f"[Re-attributed from Q{prov_q} to Q{best_q}]:\n{txt}"
                if existing_best.strip() and txt not in existing_best:
                    updated[best_q] = (f"{existing_best.strip()}\n\n{tagged}"[:4200], existing_src or "rerouted-cross-question")
                else:
                    updated[best_q] = (tagged[:4200], "rerouted-cross-question")
                seg["provisionalQuestion"] = best_q
                rerouted.append(
                    {
                        "segmentId": seg["segmentId"],
                        "from": prov_q,
                        "to": [best_q],
                        "reason": "deterministic-domain-reattribution",
                    }
                )
        else:
            existing_best, _ = updated.get(best_q, ("", ""))
            if not existing_best.strip() and best_score >= 4.0:
                updated[best_q] = (txt[:4200], "rerouted-unclaimed-block")
                seg["provisionalQuestion"] = best_q
                rerouted.append(
                    {
                        "segmentId": seg["segmentId"],
                        "from": "unclaimed",
                        "to": [best_q],
                        "reason": "deterministic-unclaimed-routing",
                    }
                )
    return updated, rerouted


def _looks_strictly_printed_stem(text: str, stem_pool: list[str]) -> bool:
    clean = re.sub(r"\s+", " ", (text or "")).strip().lower()
    if not clean or len(clean) > 220:
        return False
    if any(len(s) >= 12 and (clean in s or SequenceMatcher(None, clean, s).ratio() >= 0.86) for s in stem_pool):
        return True
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return bool(lines) and all(_is_likely_printed_question_line(ln) for ln in lines)


def route_and_verify_student_answers_with_ai(
    *,
    rubric: list[RubricItem],
    mapped_answers: dict[str, tuple[str, str]],
    raw_student_text: str,
    detected_stems: dict[str, str],
    pages_meta: list[dict[str, Any]],
    subject: str,
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    parse_json_fn: Callable[[str], dict[str, Any]],
    progress_callback: Optional[Callable[[str], None]] = None,
    label: str = "",
    scheme_text: str = "",
    vision_transcribed_pages: Optional[Iterable[int]] = None,
    crossed_out_snippets: Optional[Iterable[str]] = None,
) -> tuple[dict[str, tuple[str, str]], dict[str, list[int]], dict[str, Any]]:
    """
    Holistic Answer-Belonging & Re-Attribution Pass:
    Inspect ALL extracted student segments together against ALL questions & mark-scheme answers
    and verify for each segment: 'Does this belong to its current question, or to another question
    (e.g. Q2 answer sitting under Q1 due to OCR/layout drift)?'
    """
    telemetry: dict[str, Any] = {
        "invoked": False,
        "segmentsAnalyzed": 0,
        "deterministicReroutes": [],
        "aiReroutes": [],
        "evictedPrintedStems": [],
        "usage": {},
    }
    routed_pages_by_q: dict[str, list[int]] = {}
    if len(rubric) < 2:
        return dict(mapped_answers), routed_pages_by_q, telemetry

    segments = collect_student_segments(
        mapped_answers,
        raw_student_text,
        detected_stems,
        pages_meta,
        vision_transcribed_pages=vision_transcribed_pages,
        crossed_out_snippets=crossed_out_snippets,
    )
    if not segments:
        return dict(mapped_answers), routed_pages_by_q, telemetry

    telemetry["segmentsAnalyzed"] = len(segments)
    det_mapped, det_reroutes = apply_deterministic_cross_question_routing(
        mapped_answers,
        segments,
        rubric,
        detected_stems=detected_stems,
        pages_meta=pages_meta,
    )
    telemetry["deterministicReroutes"] = det_reroutes

    # Build initial routed_pages_by_q from segments
    for seg in segments:
        pq = seg.get("provisionalQuestion")
        pg = seg.get("pageNumber")
        if pq and pg is not None:
            routed_pages_by_q.setdefault(pq, [])
            if pg not in routed_pages_by_q[pq]:
                routed_pages_by_q[pq].append(pg)

    substantive_segs = [s for s in segments if len(str(s.get("text") or "").strip()) >= 12]
    should_run_ai = bool(substantive_segs) and (bool(pages_meta) or bool(det_reroutes) or len(segments) >= 3)
    if not should_run_ai:
        return det_mapped, routed_pages_by_q, telemetry

    canonical_by_norm = {_norm_q(item.questionNumber): item.questionNumber for item in rubric}
    rubric_index = [
        {
            "questionNumber": item.questionNumber,
            "maxMarks": item.maxQuestionMarks,
            "questionStem": truncate_middle((detected_stems.get(item.questionNumber) or item.questionStem or "").strip(), 180),
            "expectedAnswer": truncate_middle((item.criteria or "").strip(), 220),
        }
        for item in rubric[:40]
    ]
    seg_rows = [
        {
            "segmentId": s["segmentId"],
            "pageNumber": s.get("pageNumber"),
            "provisionalQuestion": s.get("provisionalQuestion") or "UNCLAIMED",
            "studentText": truncate_middle(s["text"], 480),
        }
        for s in substantive_segs[:36]
    ]

    prompt = (
        f"You are GradeForge's Holistic Exam Script Router reviewing a {subject} script BEFORE marking.\n"
        "You have ALL questions & official mark-scheme answers below, plus ALL segments extracted by OCR from the student's script.\n\n"
        "For EVERY segment S1..Sn, ask carefully:\n"
        "1) Was this text written by the student to answer its `provisionalQuestion`, OR due to an OCR heading error, "
        "page ordering quirk, or top-grouped exam booklet layout does it ACTUALLY answer a DIFFERENT question (e.g. an answer for Q2 stuck under Q1)?\n"
        "2) If a segment is inside a shared booklet working zone containing answers for multiple sub-parts of the same main question "
        "(e.g. both 8(a) and 8(b)), list BOTH [\"8(A)\", \"8(B)\"] in `trueQuestions` (NEVER include an unanswered sibling like \"8(C)\").\n"
        "3) Only set `isPrintedPromptOnly: true` when the segment contains ONLY printed exam question text/formulas and ZERO handwritten/typed student working.\n\n"
        f"All Questions & Expected Answers:\n{json.dumps(rubric_index, ensure_ascii=False)}\n\n"
        f"Extracted Student Script Segments:\n{json.dumps(seg_rows, ensure_ascii=False)}\n\n"
        "Return JSON ONLY matching this exact schema (keep internal reasoning brief and each reason under 8 words):\n"
        '{"segments":[{"segmentId":"S1","isPrintedPromptOnly":false,"trueQuestions":["1(A)"],"reason":"brief note"}]}'
    )

    stage = f"{label or 'AI'}: Verifying answer belonging across all questions ({len(seg_rows)} segments)..."
    emit_progress(progress_callback, stage)
    log(stage)
    started = time.perf_counter()

    try:
        try:
            raw, meta = api_caller(
                prompt,
                system_prompt=(
                    "You verify which exam question each student answer segment belongs to before grading. "
                    "Never invent text. Return valid JSON matching the schema only."
                ),
                max_tokens=4096,
                expect_json=True,
                reasoning_effort_override="low",
                images=None,
            )
        except TypeError:
            raw, meta = api_caller(
                prompt,
                system_prompt="Return valid JSON only.",
                max_tokens=4096,
                expect_json=True,
            )
        payload = parse_json_fn(raw)
    except Exception as exc:
        log(f"Holistic answer-belonging router skipped after non-fatal error: {exc}", "WARNING")
        return det_mapped, routed_pages_by_q, telemetry

    if not isinstance(payload, dict):
        return det_mapped, routed_pages_by_q, telemetry
    # Static unit-test mocks returning Pass-1 {"breakdown": ...} without "segments" pass through cleanly!
    decisions = payload.get("segments")
    if not isinstance(decisions, list) or not decisions:
        return det_mapped, routed_pages_by_q, telemetry

    telemetry["invoked"] = True
    telemetry["elapsedSeconds"] = round(time.perf_counter() - started, 2)
    telemetry["usage"] = dict(meta.get("usage") or {})

    stem_pool = [
        re.sub(r"\s+", " ", s).strip().lower()
        for s in [*(detected_stems or {}).values(), *(r.questionStem for r in rubric)]
        if s and s.strip()
    ]
    seg_by_id = {s["segmentId"]: s for s in segments}
    decision_by_id = {
        str(d.get("segmentId") or "").strip(): d
        for d in decisions
        if isinstance(d, dict) and str(d.get("segmentId") or "").strip() in seg_by_id
    }

    # Build final segment assignments preserving untouched segments + applying AI re-attributions
    assigned_chunks: dict[str, list[tuple[str, str]]] = {}
    ai_reroutes: list[dict[str, Any]] = []
    evicted_stems: list[str] = []
    new_routed_pages: dict[str, list[int]] = {}

    for seg in segments:
        sid = seg["segmentId"]
        prov_q = str(seg.get("provisionalQuestion") or "").strip()
        src = str(seg.get("source") or "question-heading")
        txt = str(seg.get("text") or "").strip()
        pg = seg.get("pageNumber")
        dec = decision_by_id.get(sid)

        if dec is None:
            if prov_q:
                assigned_chunks.setdefault(prov_q, []).append((txt, src))
                if pg is not None:
                    new_routed_pages.setdefault(prov_q, []).append(pg)
            continue

        if bool(dec.get("isPrintedPromptOnly")) or _looks_strictly_printed_stem(txt, stem_pool):
            if _looks_strictly_printed_stem(txt, stem_pool):
                if prov_q:
                    evicted_stems.append(f"{sid}@{prov_q}")
                continue

        page_main_locks = _build_page_main_lock_map(pages_meta, rubric)
        seg_pg_i = int(pg) if pg is not None else 0
        locked_main = page_main_locks.get(seg_pg_i, "")
        if locked_main and _EXPLICIT_STUDENT_MAIN_OVERRIDE_RE.match(txt):
            locked_main = ""

        raw_targets = dec.get("trueQuestions") if isinstance(dec.get("trueQuestions"), list) else []
        valid_targets: list[str] = []
        for t in raw_targets:
            cn = canonical_by_norm.get(_norm_q(t))
            if cn and cn not in valid_targets:
                if locked_main and split_question_hierarchy(cn)[0] != locked_main:
                    continue
                valid_targets.append(cn)

        # Keep valid assignment unless AI clearly identified target question(s)
        if not valid_targets:
            if prov_q and (not locked_main or split_question_hierarchy(prov_q)[0] == locked_main):
                assigned_chunks.setdefault(prov_q, []).append((txt, src))
                if pg is not None:
                    new_routed_pages.setdefault(prov_q, []).append(pg)
            continue

        reason = str(dec.get("reason") or "").strip()
        if prov_q not in valid_targets or (len(valid_targets) >= 2 and prov_q != valid_targets[0]):
            ai_reroutes.append(
                {
                    "segmentId": sid,
                    "from": prov_q or "unclaimed",
                    "to": valid_targets,
                    "reason": reason[:140],
                }
            )

        for target_q in valid_targets:
            if len(valid_targets) >= 2:
                tag = (
                    f"[Shared/Routed Student Working Zone — grade ONLY steps/statements answering Q{target_q}; "
                    f"ignore work meant for sibling questions]:\n{txt}"
                )
                t_src = "shared-main-question-zone"
            elif prov_q and target_q != prov_q:
                tag = f"[Re-attributed from Q{prov_q} to Q{target_q}]:\n{txt}"
                t_src = "ai-rerouted-question"
            elif not prov_q:
                tag = txt
                t_src = "ai-routed-unclaimed"
            else:
                tag = txt
                t_src = src
            assigned_chunks.setdefault(target_q, []).append((tag, t_src))
            if pg is not None:
                new_routed_pages.setdefault(target_q, []).append(pg)

    rebuilt_map: dict[str, tuple[str, str]] = {}
    for qn, chunk_pairs in assigned_chunks.items():
        deduped_txt: list[str] = []
        chosen_src = "question-heading"
        for ch_txt, ch_src in chunk_pairs:
            if ch_txt not in deduped_txt:
                deduped_txt.append(ch_txt)
            chosen_src = ch_src
        joined = "\n\n".join(deduped_txt).strip()
        if joined:
            rebuilt_map[qn] = (joined[:4200], chosen_src)

    # Deduplicate page lists per question
    for qn, p_list in new_routed_pages.items():
        new_routed_pages[qn] = list(dict.fromkeys(p_list))

    telemetry["aiReroutes"] = ai_reroutes
    telemetry["evictedPrintedStems"] = evicted_stems
    if ai_reroutes or evicted_stems:
        log(
            f"Holistic Answer Router verified {len(seg_rows)} segments: "
            f"rerouted {len(ai_reroutes)} misplaced/shared segment(s), evicted {len(evicted_stems)} prompt-only segment(s)."
        )
    return rebuilt_map, new_routed_pages, telemetry


def classify_page_lines_question_vs_answer_with_ai(
    *,
    pages_meta: list[dict[str, Any]],
    rubric: list[RubricItem],
    subject: str,
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    parse_json_fn: Callable[[str], dict[str, Any]],
    progress_callback: Optional[Callable[[str], None]] = None,
    label: str = "",
    vision_transcribed_pages: Optional[Iterable[int]] = None,
) -> tuple[dict[str, tuple[str, str]], dict[str, str], dict[str, list[int]], dict[str, Any]]:
    """
    Joint Algorithm + LLM Page Line-Role & Question Classifier:
    Inspects coordinate-indexed OCR lines [P{page}.L{idx}] from every active page alongside all
    exam questions, separates PRINTED_QUESTION / CROSSED_OUT / STUDENT_ANSWER lines, locks printed
    lines out of answer evidence and PDF highlights, and routes student answer groups to exact questions.
    """
    telemetry: dict[str, Any] = {
        "invoked": False,
        "pagesAnalyzed": 0,
        "printedLinesFlagged": 0,
        "routedAnswerGroups": 0,
        "usage": {},
        "elapsedSeconds": 0.0,
    }
    if not pages_meta or not rubric:
        return {}, {}, {}, telemetry

    vis_page_set = {int(p) for p in (vision_transcribed_pages or []) if int(p) > 0}
    candidate_pages = [
        m
        for m in pages_meta
        if not m.get("isCoverPage")
        and not m.get("isBlankContinuation")
        and len(m.get("lines") or []) >= 2
        and (
            int(m.get("pageNumber") or 0) not in vis_page_set
            or not (isinstance(m.get("handwritingSegments"), list) and bool(m.get("handwritingSegments")))
        )
    ]
    if not candidate_pages:
        return {}, {}, {}, telemetry

    canonical_by_norm = {_norm_q(item.questionNumber): item.questionNumber for item in rubric}
    rubric_index = [
        {
            "questionNumber": item.questionNumber,
            "maxMarks": item.maxQuestionMarks,
            "topic": truncate_middle((item.questionStem or item.criteria or "").strip(), 150),
        }
        for item in rubric[:40]
    ]

    total_usage: dict[str, int] = {"inputTokens": 0, "outputTokens": 0, "reasoningTokens": 0}
    total_elapsed = 0.0
    invoked_any = False
    printed_flagged = 0
    routed_groups = 0

    for b_start in range(0, len(candidate_pages), 8):
        batch_pages = candidate_pages[b_start : b_start + 8]
        line_lookup: dict[str, tuple[int, dict[str, Any]]] = {}
        pages_payload: list[dict[str, Any]] = []
        for pm in batch_pages:
            p_no = int(pm.get("pageNumber") or pm.get("sourcePage") or 1)
            indexed_rows: list[dict[str, Any]] = []
            for l_i, ln in enumerate(pm.get("lines") or []):
                txt = str(ln.get("text") or "").strip()
                if not txt or ln.get("isCrossedOut") or ln.get("ocrLayer") == "margin_boilerplate":
                    continue
                lid = f"P{p_no}.L{l_i}"
                line_lookup[lid] = (p_no, ln)
                indexed_rows.append(
                    {
                        "lineId": lid,
                        "y": round(float(ln.get("y", 0.5)), 3),
                        "x": round(float(ln.get("x", 0.1)), 3),
                        "h": round(float(ln.get("h", 0.018)), 3),
                        "algoLayer": str(ln.get("ocrLayer") or ("printed_question" if ln.get("isPrintedQuestion") else "student_answer")),
                        "text": txt[:200],
                    }
                )
            if indexed_rows:
                pages_payload.append(
                    {
                        "pageNumber": p_no,
                        "explicitMainQuestionHint": pm.get("explicitMainQuestion") or pm.get("inferredMainQuestion"),
                        "continuationMainQuestionHint": pm.get("continuedQuestion") or pm.get("inferredContinuationQuestion"),
                        "topPrintedCutoffY": float(pm.get("topPrintedCutoffY") or 0.0),
                        "lines": indexed_rows[:90],
                    }
                )
        if not pages_payload:
            continue

        prompt = (
            f"You are GradeForge's Multi-Layer OCR & Question-vs-Answer Separator inspecting {subject} exam script pages.\n"
            "Every line from the page is indexed as `P<page>.L<idx>` in top-to-bottom order with normalized `y`, `x`, `h`, and our geometric `algoLayer` hint.\n\n"
            "For EVERY page:\n"
            "1. Put ALL printed exam question numbers, instructions, mark brackets '(1)'/'(4)', and printed/given question equations/tables in `printedQuestionLineIds` (NEVER put student answers here).\n"
            "2. Put clearly crossed-out / struck-through student work in `crossedOutLineIds`.\n"
            "3. Group ONLY genuine handwritten/typed student answer lines into `studentAnswerGroups` mapped to the exact `questionNumber` they answer (use question topics if handwritten labels like 'a)' / 'b)' are noisy or misplaced across pages).\n\n"
            f"Exam Questions:\n{json.dumps(rubric_index, ensure_ascii=False)}\n\n"
            f"Page OCR Lines:\n{json.dumps(pages_payload, ensure_ascii=False)}\n\n"
            "Return JSON ONLY matching this exact schema:\n"
            '{"pages":[{"pageNumber":3,"printedQuestionLineIds":["P3.L0"],"crossedOutLineIds":[],"studentAnswerGroups":[{"questionNumber":"2(A)","lineIds":["P3.L10"]}]}]}'
        )
        stage = f"{label or 'AI'}: Separating printed questions from student answers ({len(pages_payload)} page(s))..."
        emit_progress(progress_callback, stage)
        log(stage)
        started = time.perf_counter()

        try:
            try:
                raw, meta = api_caller(
                    prompt,
                    system_prompt=(
                        "You separate printed exam questions from handwritten/typed student answers per page line ID. "
                        "Never treat printed question equations or stems as student answers. Return valid JSON only."
                    ),
                    max_tokens=4096,
                    expect_json=True,
                    reasoning_effort_override="low",
                    images=None,
                )
            except TypeError:
                raw, meta = api_caller(
                    prompt,
                    system_prompt="Return valid JSON only.",
                    max_tokens=4096,
                    expect_json=True,
                )
            payload = parse_json_fn(raw)
        except Exception as exc:
            log(f"Layered question-vs-answer classifier skipped batch after non-fatal error: {exc}", "WARNING")
            continue

        if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
            continue

        invoked_any = True
        total_elapsed += time.perf_counter() - started
        u = meta.get("usage") or {}
        total_usage["inputTokens"] += int(u.get("inputTokens", 0) or 0)
        total_usage["outputTokens"] += int(u.get("outputTokens", 0) or 0)
        total_usage["reasoningTokens"] += int(u.get("reasoningTokens", 0) or 0)

        for pg_out in payload.get("pages") or []:
            if not isinstance(pg_out, dict):
                continue
            for lid in (pg_out.get("printedQuestionLineIds") or []):
                pair = line_lookup.get(str(lid).strip())
                if pair is None:
                    continue
                _pno, ln = pair
                ln["isPrintedQuestion"] = True
                ln["ocrLayer"] = "printed_question"
                ln["printedConfidence"] = 0.98
                ln.pop("llmQuestionNumber", None)
                printed_flagged += 1

            for lid in (pg_out.get("crossedOutLineIds") or []):
                pair = line_lookup.get(str(lid).strip())
                if pair is None:
                    continue
                _pno, ln = pair
                ln["isCrossedOut"] = True
                ln["ocrLayer"] = "crossed_out"
                ln["isPrintedQuestion"] = False
                ln.pop("llmQuestionNumber", None)

            page_main_locks = _build_page_main_lock_map(batch_pages, rubric)
            for grp in (pg_out.get("studentAnswerGroups") or []):
                if not isinstance(grp, dict):
                    continue
                cn_q = canonical_by_norm.get(_norm_q(grp.get("questionNumber")))
                if not cn_q:
                    continue
                cn_main = split_question_hierarchy(cn_q)[0]
                assigned_any = False
                for lid in (grp.get("lineIds") or []):
                    pair = line_lookup.get(str(lid).strip())
                    if pair is None:
                        continue
                    _pno, ln = pair
                    # Consensus Guard: never allow LLM to turn high-confidence deterministic printed/margin lines into answers
                    if ln.get("isCrossedOut") or ln.get("ocrLayer") in {"margin_boilerplate", "crossed_out"}:
                        continue
                    if ln.get("isPrintedQuestion") and float(ln.get("printedConfidence", 0.0) or 0.0) >= 0.85:
                        continue
                    locked_pg_main = page_main_locks.get(int(_pno), "")
                    ln_txt_chk = str(ln.get("text") or "").strip()
                    if locked_pg_main and cn_main != locked_pg_main and not _EXPLICIT_STUDENT_MAIN_OVERRIDE_RE.match(ln_txt_chk):
                        continue
                    ln["isPrintedQuestion"] = False
                    ln["ocrLayer"] = "student_answer"
                    ln["llmQuestionNumber"] = cn_q
                    assigned_any = True
                if assigned_any:
                    routed_groups += 1

    # Refresh `pageText` and compile clean student-only `mapped_answers` + `detected_stems` + `pages_by_q`
    layer_chunks_by_q: dict[str, list[str]] = {}
    layer_stems_by_q: dict[str, list[str]] = {}
    layer_pages_by_q: dict[str, list[int]] = {}
    for pm in candidate_pages:
        p_no = int(pm.get("pageNumber") or pm.get("sourcePage") or 1)
        student_lines_txt: list[str] = []
        printed_lines_txt: list[str] = []
        for ln in (pm.get("lines") or []):
            t = str(ln.get("text") or "").strip()
            if not t or ln.get("isCrossedOut") or ln.get("ocrLayer") == "margin_boilerplate":
                continue
            if ln.get("isPrintedQuestion") or ln.get("ocrLayer") == "printed_question":
                printed_lines_txt.append(t)
                continue
            student_lines_txt.append(t)
            llm_q = str(ln.get("llmQuestionNumber") or "").strip()
            if llm_q:
                layer_chunks_by_q.setdefault(llm_q, []).append(t)
                layer_pages_by_q.setdefault(llm_q, [])
                if p_no not in layer_pages_by_q[llm_q]:
                    layer_pages_by_q[llm_q].append(p_no)
        if student_lines_txt:
            pm["pageText"] = "\n".join(student_lines_txt)
        eff_main_q = pm.get("explicitMainQuestion") or pm.get("inferredMainQuestion")
        if printed_lines_txt and eff_main_q is not None:
            m_q_prefix = str(int(eff_main_q))
            printed_blob = "\n".join(printed_lines_txt)
            for r in rubric:
                if split_question_hierarchy(r.questionNumber)[0] == m_q_prefix:
                    clean_sub_stem = sanitize_question_stem_for_item(printed_blob, r.questionNumber)
                    if clean_sub_stem:
                        layer_stems_by_q.setdefault(r.questionNumber, []).append(clean_sub_stem)

    layer_mapped_out = {
        qn: ("\n".join(lns)[:3600], "layered-ocr-llm-classifier")
        for qn, lns in layer_chunks_by_q.items()
        if lns
    }
    layer_stems_out = {
        qn: sanitize_question_stem_for_item("\n".join(dict.fromkeys(parts)), qn)[:1200]
        for qn, parts in layer_stems_by_q.items()
        if parts and sanitize_question_stem_for_item("\n".join(dict.fromkeys(parts)), qn)
    }
    telemetry["invoked"] = invoked_any
    telemetry["pagesAnalyzed"] = len(candidate_pages)
    telemetry["printedLinesFlagged"] = printed_flagged
    telemetry["routedAnswerGroups"] = routed_groups
    telemetry["elapsedSeconds"] = round(total_elapsed, 2)
    telemetry["usage"] = total_usage
    if invoked_any:
        log(
            f"Layered OCR+LLM Line Classifier analyzed {len(candidate_pages)} page(s): "
            f"locked {printed_flagged} printed line(s), routed {routed_groups} student answer group(s)."
        )
    return layer_mapped_out, layer_stems_out, layer_pages_by_q, telemetry
