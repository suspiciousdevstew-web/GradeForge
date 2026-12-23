# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
OCR-noise-tolerant answer partitioning across sub-questions + handwritten ambiguity estimator
that flags in-between student digits/symbols (e.g. 8 vs 0 vs 6) with thin blue squiggles.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Optional

from .precision import normalize_question_key
from .rubric import split_question_hierarchy
from .schemas import BreakdownItem, SpatialBox, UncertainSpan

_BLANK_SCAN_RE = re.compile(
    r"(?i)^\s*(?:no\s+(?:answer|working)\s+(?:written|found|provided)|unattempted|blank|none|n/?a)\b"
)

_SKELETON_MAP = str.maketrans(
    {
        "0": "0",
        "6": "0",
        "8": "0",
        "o": "0",
        "q": "0",
        "1": "1",
        "7": "1",
        "l": "1",
        "i": "1",
        "|": "1",
        "!": "1",
        "2": "2",
        "z": "2",
        "5": "5",
        "s": "5",
        "t": "+",
        "α": "a",
        "θ": "0",
        "π": "p",
        "×": "x",
        "−": "-",
        "—": "-",
        "–": "-",
    }
)

_CONFUSABLE_CHAR_GROUPS: tuple[frozenset[str], ...] = (
    frozenset("0689oqOQ"),
    frozenset("17lLiI|!"),
    frozenset("2zZ3"),
    frozenset("5sS68"),
    frozenset("49Aa"),
    frozenset("ecEC("),
)


def normalize_math_skeleton(text: str) -> str:
    """Normalize LaTeX & handwritten glyph confusions into a noise-tolerant comparison skeleton."""
    s = (text or "").strip().lower()
    if not s:
        return ""
    s = s.replace("\\left", "").replace("\\right", "").replace("\\cdot", "*")
    s = re.sub(r"\\(?:frac|sqrt|ln|log|sin|cos|tan|sec|csc|cot)\b", lambda m: m.group(0)[1:], s)
    s = re.sub(r"[\\{}$^_\s`~]", "", s)
    return s.translate(_SKELETON_MAP)


def _extract_value_tokens(text: str) -> list[str]:
    cleaned = re.sub(r"\\(?:frac|left|right|times|cdot)\b|[\\{}$^_]", " ", text or "")
    toks: list[str] = []
    for tok in re.findall(r"[A-Za-z0-9.=+\-*/<>()]+", cleaned):
        t = tok.strip("()[].,;:")
        if t and (len(t) >= 2 or t.isdigit()):
            toks.append(t)
    return toks


def _chars_are_confusable(a: str, b: str) -> bool:
    if a == b:
        return True
    if a in ".•·," and (b in ".•·," or b.isdigit()):
        return True
    if b in ".•·," and (a in ".•·," or a.isdigit()):
        return True
    return any(a in grp and b in grp for grp in _CONFUSABLE_CHAR_GROUPS)


def _diff_confusable_chars(raw_tok: str, est_tok: str) -> tuple[bool, list[str]]:
    """Return (is_confusable_near_miss, candidate_chars) when two tokens differ by ambiguous handwriting glyphs."""
    r = re.sub(r"[()\[\]{},;:`'\"]", "", raw_tok or "").strip()
    e = re.sub(r"[()\[\]{},;:`'\"]", "", est_tok or "").strip()
    if not r or not e or r.lower() == e.lower():
        return False, []
    if max(len(r), len(e)) > 14 or abs(len(r) - len(e)) > 2:
        return False, []
    if len(r) == 1 and len(e) == 1:
        if r.isdigit() and e.isdigit() and _chars_are_confusable(r, e):
            return True, sorted({r, e})
        return False, []

    sm = SequenceMatcher(None, r.lower(), e.lower())
    mismatches = 0
    confusable_hits: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        sub_r = r[i1:i2]
        sub_e = e[j1:j2]
        if tag == "replace" and len(sub_r) == len(sub_e):
            for ch_r, ch_e in zip(sub_r, sub_e):
                mismatches += 1
                if _chars_are_confusable(ch_r, ch_e):
                    confusable_hits.extend([ch_r, ch_e])
                else:
                    return False, []
        elif tag in {"insert", "delete"}:
            seg = sub_e if tag == "insert" else sub_r
            if len(seg) == 1 and seg in ".•·-01l":
                mismatches += 1
                confusable_hits.append(seg)
            else:
                return False, []
        else:
            return False, []
    if 1 <= mismatches <= 3 and confusable_hits and (any(ch.isdigit() for ch in r) or any(ch.isdigit() for ch in e)):
        dedup = list(dict.fromkeys(confusable_hits))
        return True, dedup
    return False, []


def score_line_against_question_answer(
    ln: dict[str, Any],
    row: BreakdownItem,
    r_item: Any = None,
) -> float:
    """Score how strongly a `student_answer` OCR line belongs to a specific `BreakdownItem`."""
    ln_raw = str(ln.get("text") or "").strip()
    if not ln_raw:
        return 0.0
    ans_blob = " ".join(
        filter(
            None,
            [
                str(row.scannedAnswer or ""),
                *(str(pt.verbatimQuote or "") for pt in (row.pointLedger or [])),
                *(str(ev).split("~", 1)[0] for ev in (row.evidence or [])),
            ],
        )
    ).strip()
    if not ans_blob or _BLANK_SCAN_RE.match(row.scannedAnswer or ""):
        return 0.0

    # Prefix bonus when noisy OCR still carries an identifiable sub-part prefix
    _m, alpha, rom = split_question_hierarchy(row.questionNumber)
    prefix_bonus = 0.0
    if alpha == "a" and not rom and re.match(r"^\s*(?:a\b|9\s*[,.])", ln_raw, re.I):
        prefix_bonus = 0.28
    elif alpha == "b" and rom == "i" and re.match(r"^\s*b\s*(?:\(|[i1l,:f/;]{1,4}\b)", ln_raw, re.I):
        prefix_bonus = 0.42
    elif alpha and not rom and re.match(rf"^\s*{re.escape(alpha)}\s*[):.,]", ln_raw, re.I):
        prefix_bonus = 0.28

    ln_nums = set(re.findall(r"\d+(?:\.\d+)?", ln_raw))
    ans_nums = set(re.findall(r"\d+(?:\.\d+)?", ans_blob))
    num_score = 0.0
    if ln_nums and ans_nums:
        shared_nums = ln_nums & ans_nums
        significant = [n for n in shared_nums if len(n) >= 2]
        if significant:
            num_score = min(0.75, 0.32 * len(significant) + 0.12 * len(shared_nums))
        elif shared_nums:
            num_score = min(0.32, 0.14 * len(shared_nums))

    ln_skel = normalize_math_skeleton(ln_raw)
    ans_skel = normalize_math_skeleton(ans_blob)
    skel_score = 0.0
    if len(ln_skel) >= 3 and len(ans_skel) >= 3:
        if ln_skel in ans_skel:
            skel_score = 0.85
        else:
            sm = SequenceMatcher(None, ln_skel, ans_skel)
            blk = sm.find_longest_match(0, len(ln_skel), 0, len(ans_skel))
            cov = blk.size / float(max(3, min(len(ln_skel), 18)))
            if cov >= 0.45:
                skel_score = min(0.78, cov * 0.80)

    # Check individual lines/clauses inside scannedAnswer for tighter partial match
    clause_score = 0.0
    for clause in re.split(r"[\n;]+", ans_blob):
        c_sk = normalize_math_skeleton(clause)
        if len(c_sk) >= 3 and len(ln_skel) >= 3:
            ratio = SequenceMatcher(None, ln_skel, c_sk).ratio()
            if ratio > clause_score:
                clause_score = ratio

    return min(1.5, prefix_bonus + max(num_score + 0.35 * skel_score, skel_score, clause_score * 0.85))


def partition_unclaimed_main_question_lines(
    main_q: str,
    sub_rows: list[BreakdownItem],
    page_student_lines: list[dict[str, Any]],
    existing_lines_by_q: dict[str, list[dict[str, Any]]],
    rubric_by_norm: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """
    Partition student lines of main question `main_q` across its attempted sub-questions when 1D
    heading detection missed noisy handwritten labels (e.g. `(b)(i)` -> `bif::`) or one fallback
    sub-question swallowed lines belonging to sibling attempted sub-questions.
    """
    attempted_rows = [
        r
        for r in sub_rows
        if r.marks > 0 or (bool((r.scannedAnswer or "").strip()) and not _BLANK_SCAN_RE.match(r.scannedAnswer or ""))
    ]
    if not attempted_rows or not page_student_lines:
        return {}

    nks = [normalize_question_key(r.questionNumber) for r in attempted_rows]
    # Preserve Vision-segmented assignments if ALL attempted sub-questions already have lines
    if all(bool(existing_lines_by_q.get(nk)) for nk in nks):
        return {}

    raw_pool = sorted(
        (ln for ln in page_student_lines if not ln.get("fromVisionHandwriting")),
        key=lambda l: (int(l.get("page", 0)), float(l.get("y", 0.0)), float(l.get("x", 0.0))),
    )
    if not raw_pool:
        return {}

    if len(attempted_rows) == 1:
        return {nks[0]: raw_pool}

    scores_per_line: list[list[float]] = []
    for ln in raw_pool:
        row_scores = [
            score_line_against_question_answer(ln, row, rubric_by_norm.get(nk))
            for nk, row in zip(nks, attempted_rows)
        ]
        scores_per_line.append(row_scores)

    # Spatial neighbor smoothing (same page, overlapping x column, close vertical gap <= 0.075)
    smoothed = [list(s) for s in scores_per_line]
    for i, ln in enumerate(raw_pool):
        best_direct = max(scores_per_line[i])
        if best_direct >= 0.42:
            continue
        p_i = int(ln.get("page", 0))
        y_i = float(ln.get("y", 0.0))
        x0_i = float(ln.get("x", 0.0))
        x1_i = x0_i + float(ln.get("w", 0.0))
        for j, nbr in enumerate(raw_pool):
            if i == j or int(nbr.get("page", 0)) != p_i:
                continue
            y_j = float(nbr.get("y", 0.0))
            if abs(y_i - y_j) > 0.085:
                continue
            x0_j = float(nbr.get("x", 0.0))
            x1_j = x0_j + float(nbr.get("w", 0.0))
            if min(x1_i, x1_j) - max(x0_i, x0_j) < -0.10:
                continue
            nbr_best = max(scores_per_line[j])
            if nbr_best >= 0.42:
                weight = max(0.20, 0.55 - abs(y_i - y_j) * 4.0)
                for k_idx in range(len(attempted_rows)):
                    smoothed[i][k_idx] += weight * scores_per_line[j][k_idx]

    # Identify first strong anchor line index per sub-question to prevent weak preceding lines
    # from leaping ahead past an anchored later sub-question.
    first_strong_anchor: dict[int, int] = {}
    for k_idx in range(len(attempted_rows)):
        for i in range(len(raw_pool)):
            if scores_per_line[i][k_idx] >= 0.45:
                first_strong_anchor[k_idx] = i
                break

    assigned: dict[str, list[dict[str, Any]]] = {nk: [] for nk in nks}
    prev_k = 0
    n_pool = len(raw_pool)
    n_rows = len(attempted_rows)
    for i, ln in enumerate(raw_pool):
        max_raw = max(scores_per_line[i])
        later_strong_k = [k for k, a_idx in first_strong_anchor.items() if i < a_idx]
        max_allowed_k = min(later_strong_k) - 1 if (later_strong_k and max_raw < 0.35) else (n_rows - 1)
        rel_i = i / float(max(1, n_pool - 1))
        # Monotonic mild tie-breaker toward current/following sub-question order + relative depth
        cands = []
        for k_idx in range(n_rows):
            rel_k = k_idx / float(max(1, n_rows - 1))
            pos_prior = max(0.0, 0.10 - 0.14 * abs(rel_i - rel_k))
            seq_bias = 0.04 if k_idx == prev_k else (0.015 if k_idx == prev_k + 1 else 0.0)
            val = smoothed[i][k_idx] + pos_prior + seq_bias
            if k_idx > max_allowed_k:
                val = -1.0
            cands.append(val)
        best_k = max(range(n_rows), key=lambda idx: cands[idx])
        if max(smoothed[i]) >= 0.14 or max_raw < 0.35 or n_pool <= 6:
            assigned[nks[best_k]].append(ln)
            prev_k = best_k
        elif existing_lines_by_q.get(nks[prev_k]) or assigned[nks[prev_k]]:
            assigned[nks[prev_k]].append(ln)

    return {nk: lns for nk, lns in assigned.items() if lns}


def find_fuzzy_quote_boxes_in_student_lines(
    quote: str,
    candidate_lines: list[dict[str, Any]],
) -> list[SpatialBox]:
    """Locate an OCR-noisy quote inside verified student lines via normalized math skeleton matching."""
    q_skel = normalize_math_skeleton(quote)
    if len(q_skel) < 3 or not candidate_lines:
        return []

    best_ln: Optional[dict[str, Any]] = None
    best_score = 0.0
    for ln in candidate_lines:
        l_skel = normalize_math_skeleton(str(ln.get("text") or ""))
        if len(l_skel) < 2:
            continue
        if q_skel in l_skel or (len(l_skel) >= 4 and l_skel in q_skel):
            score = min(1.0, len(l_skel) / float(max(1, len(q_skel))) + 0.35)
        else:
            sm = SequenceMatcher(None, q_skel, l_skel)
            blk = sm.find_longest_match(0, len(q_skel), 0, len(l_skel))
            score = blk.size / float(max(3, min(len(q_skel), len(l_skel))))
        if score > best_score:
            best_score = score
            best_ln = ln

    if best_ln is not None and best_score >= 0.52:
        return [
            SpatialBox(
                page=int(best_ln["page"]),
                x=round(float(best_ln["x"]), 5),
                y=round(float(best_ln["y"]), 5),
                w=round(max(0.02, float(best_ln["w"])), 5),
                h=round(max(0.012, float(best_ln["h"])), 5),
            )
        ]
    return []


def detect_uncertain_student_spans(
    region_lines: list[dict[str, Any]],
    *,
    row: BreakdownItem,
    r_item: Any = None,
    max_spans: int = 4,
) -> list[UncertainSpan]:
    """
    Estimate whether handwritten tokens/digits look in-between ambiguous readings (e.g. 8 vs 0 vs 6)
    and return tight word sub-boxes for thin blue squiggly underline rendering.
    """
    if not region_lines or _BLANK_SCAN_RE.match(row.scannedAnswer or ""):
        return []

    est_blob = " ".join(
        filter(
            None,
            [
                str(row.scannedAnswer or ""),
                *(str(pt.verbatimQuote or "") for pt in (row.pointLedger or [])),
            ],
        )
    )
    est_tokens = _extract_value_tokens(est_blob)
    est_tokens = [t for t in est_tokens if any(ch.isdigit() for ch in t) or len(t) >= 3]

    spans: list[tuple[int, UncertainSpan]] = []  # (priority, span)
    for ln in region_lines:
        if ln.get("isPrintedQuestion") or str(ln.get("ocrLayer") or "") == "printed_question":
            continue
        pno = int(ln.get("page", 1))
        ln_conf = float(ln.get("confidence", 0.0) or 0.0)
        alt_tokens = _extract_value_tokens(str(ln.get("altText") or ""))
        for alt_txt, alt_conf in (ln.get("altCandidates") or []):
            if float(alt_conf or 0.0) >= max(20.0, ln_conf - 30.0):
                alt_tokens.extend(_extract_value_tokens(str(alt_txt or "")))

        for wd in (ln.get("words") or []):
            w_txt = str(wd.get("text") or "").strip()
            w_core = w_txt.strip("()[]{}.,;:")
            if not w_core:
                continue
            wx = float(wd.get("x", ln.get("x", 0.0)))
            wy = float(wd.get("y", ln.get("y", 0.0)))
            ww = max(0.014, float(wd.get("w", 0.025)))
            wh = max(0.012, float(wd.get("h", ln.get("h", 0.018))))
            box = SpatialBox(page=pno, x=round(wx, 5), y=round(wy, 5), w=round(ww, 5), h=round(wh, 5))

            matched_span: Optional[tuple[int, UncertainSpan]] = None
            # 1. Compare raw OCR token against Vision/VLM estimated student answer tokens
            for est in est_tokens:
                ok_miss, cand_chars = _diff_confusable_chars(w_core, est)
                if ok_miss:
                    c_desc = " / ".join(cand_chars[:4])
                    matched_span = (
                        3,
                        UncertainSpan(
                            box=box,
                            rawText=w_txt,
                            estimatedText=est,
                            candidates=cand_chars[:4],
                            reason=f"Unsure reading: looks between {c_desc} (est. {est})",
                        ),
                    )
                    break

            # 2. Check close Apple Vision / multi-layer OCR candidate disagreements
            if matched_span is None and alt_tokens:
                for alt in alt_tokens:
                    ok_miss, cand_chars = _diff_confusable_chars(w_core, alt)
                    if ok_miss:
                        c_desc = " / ".join(cand_chars[:4])
                        matched_span = (
                            2,
                            UncertainSpan(
                                box=box,
                                rawText=w_txt,
                                estimatedText=alt,
                                candidates=cand_chars[:4],
                                reason=f"In-between character reading: {c_desc} ({w_core} vs {alt})",
                            ),
                        )
                        break

            # 3. Low-confidence ambiguous digit/symbol cluster fallback
            if (
                matched_span is None
                and 0.0 < ln_conf <= 58.0
                and (
                    (any(c in "0689517" for c in w_core) and (w_core.isdigit() or len(w_core) >= 2))
                    or "?" in w_txt
                )
            ):
                amb_chars = list(dict.fromkeys(c for c in w_core if any(c in grp for grp in _CONFUSABLE_CHAR_GROUPS[:4])))
                c_desc = " / ".join(amb_chars[:4]) if amb_chars else w_core
                matched_span = (
                    1,
                    UncertainSpan(
                        box=box,
                        rawText=w_txt,
                        estimatedText=w_core,
                        candidates=amb_chars[:4],
                        reason=f"Low-confidence handwritten symbol ({c_desc})",
                    ),
                )

            if matched_span is not None:
                spans.append(matched_span)

    if not spans:
        return []

    spans.sort(key=lambda item: (-item[0], item[1].box.page, item[1].box.y, item[1].box.x))
    out: list[UncertainSpan] = []
    for _prio, sp in spans:
        bx = sp.box
        overlaps = any(
            ex.box.page == bx.page
            and min(ex.box.x + ex.box.w, bx.x + bx.w) - max(ex.box.x, bx.x) > 0.005
            and abs(ex.box.y - bx.y) <= 0.015
            for ex in out
        )
        if not overlaps:
            out.append(sp)
        if len(out) >= max_spans:
            break
    return out
