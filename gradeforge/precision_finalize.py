# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import math
import re
import sympy as sp
from difflib import SequenceMatcher
from typing import Any, Iterable, Literal, Optional
from .handwriting_ocr import is_effectively_blank_handwriting
from .mark_budget import (
    enforce_question_mark_budget_on_ledger,
    extract_inline_or_equivalents,
)
from .rubric import (
    sanitize_question_stem_for_item,
    strip_crossed_out_text_markup,
    tokenize,
)
from .schemas import (
    BreakdownItem,
    PointDecision,
    PrecisionOptions,
    RubricItem,
)
from .symbolic_verifier import (
    CanonicalInequalitySet,
    enforce_cso_proof_gate,
    enforce_show_that_conclusion_gate,
    enforce_show_working_gate,
    parse_math_expression,
    verify_mathematical_equivalence,
)
from .utils import unique_list
from .precision_prose import (
    _BENIGN_PIPELINE_WARNING_RE,
    _is_crossed_out_quote,
    _is_printed_stem_echo,
    _resolve_display_scanned_answer,
    clean_scanned_answer_for_display,
    clean_point_snippet_for_prose,
    compact_explanation_text,
    synchronize_prose_with_frozen_ledger,
)
from .precision_gates import (
    _enforce_anti_implication_and_double_counting,
    _enforce_boltzmann_and_catalyst_visual_gates,
    _enforce_command_word_and_pairing_gates,
    _enforce_conjunctive_and_gates,
    _enforce_skeletal_ester_structure_gates,
    _enforce_strict_science_keyword_gates,
    _enforce_symbolic_math_accuracy_guards,
    _extract_student_quote_math_candidates,
    _extract_subpart_scoped_evidence,
    _extract_target_math_candidates,
    detect_subject_grading_regime,
)
from .math_units import verify_symbolic_follow_through
from .precision_context import (
    _filter_crossed_out_lines_from_text,
    _normalize_math_compact,
    locate_quote_span,
    round_to_granularity,
    verify_quote_grounding,
)
from .precision_rubric import (
    _infer_point_mark_type,
    clean_evidence,
)


_PROMPT_CMD_START_RE = re.compile(
    r"(?i)^\s*(?:\[question\s+\d+\s+context\]|(?:[1-9][0-9]?\s*)?(?:\([a-hivx1-9]{1,4}\)\s*)+)?"
    r"(?:state|explain|describe|calculate|deduce|suggest|predict|complete|identify|draw|sketch|define|write|give|name|find|show|prove|determine|evaluate|compare|outline)\b"
)


def _strip_student_ocr_contamination_from_stem(stem: str, student_ev: str) -> str:
    """Remove invisible-OCR handwriting lines (e.g. GoodNotes alpha=0 overlays) leaked onto trailing lines of questionStem."""
    if not stem or not student_ev:
        return stem
    st_lines = [ln for ln in stem.splitlines() if ln.strip()]
    if len(st_lines) <= 1:
        return stem
    ev_lines = [
        re.sub(r"[^a-z0-9\s]", " ", ln.lower())
        for ln in student_ev.splitlines()
        if len(re.findall(r"[a-zA-Z]", ln)) >= 6
    ]
    ev_lines = [re.sub(r"\s+", " ", x).strip() for x in ev_lines if x.strip()]
    if not ev_lines:
        return stem
    kept: list[str] = []
    saw_prompt = False
    for st_ln in st_lines:
        s_trim = st_ln.strip()
        is_cmd = bool(_PROMPT_CMD_START_RE.match(s_trim) or "?" in s_trim or s_trim.startswith("[Question "))
        if is_cmd or not saw_prompt:
            kept.append(st_ln)
            if is_cmd:
                saw_prompt = True
            continue
        norm_sl = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", s_trim.lower())).strip()
        if len(norm_sl) >= 10 and any(SequenceMatcher(None, norm_sl, ev_l).ratio() >= 0.64 for ev_l in ev_lines):
            continue
        kept.append(st_ln)
    return "\n".join(kept).strip()


def _quote_fuzzy_matches_noisy_student_ocr(quote: str, student_ev: str, opening_prompt: str) -> bool:
    """Verify multi-word VLM handwriting quotes against typo-ridden 1D ink-plane OCR while blocking printed-prompt echoes."""
    q_norm = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", (quote or "").lower())).strip()
    if len(q_norm) < 10 or not student_ev:
        return False
    if opening_prompt and _is_printed_stem_echo(quote, opening_prompt):
        return False
    q_words = q_norm.split()
    if len(q_words) < 3:
        return False
    ev_clean = clean_scanned_answer_for_display(student_ev)
    ev_words = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", ev_clean.lower())).strip().split()
    if len(ev_words) < 3:
        return False
    nq = len(q_words)
    if len(ev_words) <= nq + 2:
        return SequenceMatcher(None, q_norm, " ".join(ev_words)).ratio() >= 0.66
    for w_len in range(max(3, nq - 2), min(len(ev_words), nq + 3) + 1):
        for start_i in range(len(ev_words) - w_len + 1):
            win_s = " ".join(ev_words[start_i : start_i + w_len])
            if SequenceMatcher(None, q_norm, win_s).ratio() >= 0.68:
                return True
    return False


def _enforce_sibling_subpart_boundary_guard(
    ledger: list[PointDecision],
    *,
    q_num: str,
    raw_mapped_ev: str,
    vlm_tx_valid: str,
    strictness: str,
    warnings: list[str],
    mark_together_siblings: Optional[list[str]] = None,
) -> None:
    """
    Prevent an awarded B-mark on subpart `q_num` (e.g. `5(A)`) from borrowing an expression whose only
    appearance in a labeled multi-part script is inside a DIFFERENT sibling subpart section (`c)`).
    """
    if strictness == "generous_formative" or not ledger:
        return
    m_sub = re.search(r"\(([a-h])\)", str(q_num or ""), re.IGNORECASE)
    if not m_sub:
        return
    target_alpha = m_sub.group(1).lower()
    sub_hdr_re = re.compile(r"^\s*(?:[1-9][0-9]?\s*)?(?:\(([a-h])\)|([a-h])\s*[):])\s*(.*)$", re.IGNORECASE)

    source_blob = ""
    raw_stripped, _ = strip_crossed_out_text_markup(raw_mapped_ev or "")
    for cand_blob in (raw_stripped, vlm_tx_valid):
        if not cand_blob:
            continue
        hdrs = {
            (mh.group(1) or mh.group(2) or "").lower()
            for ln in cand_blob.splitlines()
            for mh in [sub_hdr_re.match(ln)]
            if mh
        }
        if len(hdrs) >= 2 and target_alpha in hdrs:
            source_blob = cand_blob
            break
    if not source_blob:
        return

    sec_lines: dict[str, list[str]] = {}
    preamble_lines: list[str] = []
    cur_a = ""
    for ln in source_blob.splitlines():
        s = ln.strip()
        if not s:
            continue
        mh = sub_hdr_re.match(s)
        if mh:
            cur_a = (mh.group(1) or mh.group(2) or "").lower()
            sec_lines.setdefault(cur_a, []).append(s)
            continue
        if cur_a:
            sec_lines.setdefault(cur_a, []).append(s)
        else:
            preamble_lines.append(s)

    own_comp = _normalize_math_compact("\n".join([*preamble_lines, *sec_lines.get(target_alpha, [])]))
    together_alphas: set[str] = set()
    for sib_q in (mark_together_siblings or []):
        m_sib = re.search(r"\(([a-h])\)", str(sib_q or ""), re.IGNORECASE)
        if m_sib:
            together_alphas.add(m_sib.group(1).lower())
    sib_comps = {
        ak: _normalize_math_compact("\n".join(lns))
        for ak, lns in sec_lines.items()
        if ak != target_alpha and ak not in together_alphas
    }
    if not own_comp or not sib_comps:
        return

    for pt in ledger:
        if pt.awardedMarks <= 0 or pt.markType != "B" or not pt.verbatimQuote:
            continue
        q_comp = _normalize_math_compact(pt.verbatimQuote)
        if len(q_comp) < 2:
            continue
        if q_comp not in own_comp and any(q_comp in sc for sc in sib_comps.values()):
            pt.awardedMarks = 0.0
            pt.status = "not_awarded"
            pt.dependencyNote = (
                f"Borrowed quote '{pt.verbatimQuote[:40]}' belongs to a sibling sub-part section, not Q{q_num}."
            )
            pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
            warnings.append(f"Q{q_num} [{pt.pointId}]: revoked cross-subpart borrowed B-mark.")


def _enforce_post_gate_m_to_a_dependencies(
    ledger: list[PointDecision],
    *,
    scheme_allows_ecf: bool,
    q_num: str,
    warnings: list[str],
    allow_implied_method: bool = False,
) -> None:
    """Re-verify M -> dM -> stage-local A dependency chain after all deterministic post-gates have run."""
    if not ledger:
        return
    if allow_implied_method:
        # v6.0.0: Do NOT cascade-revoke earned A/M marks solely because concise working omitted an intermediate step
        # when the prompt does NOT forbid calculator-only / working-omitted answers.
        return
    seen_m_total = 0
    seen_m_earned = 0
    stage_m_total = 0
    stage_m_earned = 0
    last_m_earned = True
    in_a_tail = False
    for pt in ledger:
        mc_up = str(pt.markCode or "").upper()
        is_dm = mc_up.startswith(("DM", "DDM"))
        is_m = (not is_dm) and (mc_up.startswith("M") or pt.markType == "M")
        is_a = (not is_dm and not is_m) and (mc_up.startswith("A") or pt.markType == "A")
        if is_dm:
            if in_a_tail:
                stage_m_total = 0
                stage_m_earned = 0
                in_a_tail = False
            prereq_failed = (seen_m_total > 0 and (seen_m_earned == 0 or not last_m_earned)) or (
                mc_up.startswith("DDM") and seen_m_earned < seen_m_total
            )
            if prereq_failed and pt.awardedMarks > 0:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = "Withheld dependent method mark (dM) because prerequisite M-mark was revoked or not earned."
                warnings.append(f"Q{q_num} [{pt.markCode or pt.pointId}]: {pt.dependencyNote}")
            seen_m_total += 1
            stage_m_total += 1
            last_m_earned = pt.awardedMarks > 0
            if pt.awardedMarks > 0:
                seen_m_earned += 1
                stage_m_earned += 1
        elif is_m:
            if in_a_tail:
                stage_m_total = 0
                stage_m_earned = 0
                in_a_tail = False
            seen_m_total += 1
            stage_m_total += 1
            last_m_earned = pt.awardedMarks > 0
            if pt.awardedMarks > 0:
                seen_m_earned += 1
                stage_m_earned += 1
        elif is_a:
            in_a_tail = True
            if stage_m_total > 0 and (stage_m_earned == 0 or not last_m_earned):
                is_explicit_ft = mc_up.endswith("FT") and pt.status == "ecf_awarded" and scheme_allows_ecf
                if pt.awardedMarks > 0 and not is_explicit_ft:
                    pt.awardedMarks = 0.0
                    pt.status = "not_awarded"
                    pt.dependencyNote = "Withheld A-mark because prerequisite method mark (M) for this stage was not earned."
                    warnings.append(f"Q{q_num} [{pt.markCode or pt.pointId}]: {pt.dependencyNote}")


def finalize_question_breakdown_item(
    *,
    raw_row: dict[str, Any],
    context: dict[str, Any],
    full_student_text: str,
    precision: PrecisionOptions,
    verifier_item: Optional[BreakdownItem] = None,
    parent_show_that_penalized: Optional[set[str]] = None,
) -> tuple[BreakdownItem, list[str]]:
    """Validate pointLedger arithmetic, quote grounding, Reject penalties, granularity, and review flags."""
    warnings: list[str] = []
    item: RubricItem = context["rubricItem"]
    q_num = str(item.questionNumber)
    max_q = float(item.maxQuestionMarks)
    crossed_out_snippets: list[str] = [str(s).strip() for s in (context.get("crossedOutSnippets") or []) if str(s).strip()]
    raw_mapped_ev = str(context.get("studentAnswerEvidence") or "").strip()
    if str(context.get("answerSource") or "").startswith("multimodal"):
        mapped_evidence_text, inline_x = strip_crossed_out_text_markup(raw_mapped_ev)
    else:
        mapped_evidence_text, inline_x = _filter_crossed_out_lines_from_text(raw_mapped_ev, crossed_out_snippets)
    if inline_x:
        crossed_out_snippets = list(dict.fromkeys([*crossed_out_snippets, *inline_x]))
    combined_question_stem = sanitize_question_stem_for_item(
        "\n".join(
            p for p in [item.questionStem, str(context.get("detectedQuestionStem") or "")] if p and p.strip()
        ).strip(),
        q_num,
    )
    combined_question_stem = _strip_student_ocr_contamination_from_stem(combined_question_stem, mapped_evidence_text)

    if mapped_evidence_text and is_effectively_blank_handwriting(mapped_evidence_text):
        mapped_evidence_text = ""

    # Check if mapped_evidence_text is merely an echo of the printed question stem above the answer area
    if mapped_evidence_text and combined_question_stem:
        norm_ev = re.sub(r"\s+", " ", mapped_evidence_text).strip().lower()
        norm_st = re.sub(r"\s+", " ", combined_question_stem).strip().lower()
        ev_toks = set(tokenize(norm_ev))
        st_toks = set(tokenize(norm_st))
        if norm_ev in norm_st or (
            ev_toks
            and len(ev_toks - st_toks) == 0
            and SequenceMatcher(None, norm_ev, norm_st).ratio() >= 0.75
        ):
            mapped_evidence_text = ""

    full_student_clean, _ = _filter_crossed_out_lines_from_text(full_student_text, crossed_out_snippets)
    allow_visual_salvage = bool(context.get("hasMultimodalPageImage")) and (
        not bool(context.get("explicitlyBlankQuestion"))
        or bool(context.get("hasActiveContinuationPage"))
    )
    vlm_tx_valid = ""
    if allow_visual_salvage:
        raw_vlm_tx, _ = strip_crossed_out_text_markup(str(raw_row.get("studentTranscription") or ""))
        vlm_tx_cand = clean_scanned_answer_for_display(raw_vlm_tx)
        if (
            vlm_tx_cand
            and not is_effectively_blank_handwriting(vlm_tx_cand)
            and not (combined_question_stem and _is_printed_stem_echo(vlm_tx_cand, combined_question_stem))
            and not _is_crossed_out_quote(vlm_tx_cand, crossed_out_snippets, "")
        ):
            vlm_tx_valid = vlm_tx_cand

    source_for_grounding = mapped_evidence_text or full_student_clean
    if vlm_tx_valid and vlm_tx_valid not in source_for_grounding:
        source_for_grounding = f"{vlm_tx_valid}\n{source_for_grounding}".strip()

    # Salvage legitimate image-grounded Pass 1 answers (including 0-mark transcriptions!) if OCR heading segmentation missed the question
    # (never bypass if Vision confirmed a single-page question is blank or quotes are printed-stem/crossed-out!)
    if not mapped_evidence_text and allow_visual_salvage:
        cand_img_quotes: list[str] = [vlm_tx_valid] if vlm_tx_valid else []
        raw_ledger_chk = raw_row.get("pointLedger") if isinstance(raw_row.get("pointLedger"), list) else []
        for entry in raw_ledger_chk:
            if not isinstance(entry, dict):
                continue
            q_cand = clean_evidence(str(entry.get("verbatimQuote") or ""))
            if not q_cand or is_effectively_blank_handwriting(q_cand):
                continue
            if combined_question_stem and _is_printed_stem_echo(q_cand, combined_question_stem):
                continue
            if _is_crossed_out_quote(q_cand, crossed_out_snippets, ""):
                continue
            cand_img_quotes.append(q_cand)
        if not cand_img_quotes:
            for ev_item in raw_row.get("evidence") or []:
                ev_c = clean_evidence(str(ev_item or ""))
                if not ev_c or is_effectively_blank_handwriting(ev_c):
                    continue
                if combined_question_stem and _is_printed_stem_echo(ev_c, combined_question_stem):
                    continue
                if _is_crossed_out_quote(ev_c, crossed_out_snippets, ""):
                    continue
                cand_img_quotes.append(ev_c)
        if cand_img_quotes:
            mapped_evidence_text = "\n".join(unique_list(cand_img_quotes))
            source_for_grounding = mapped_evidence_text

    # Blank answer hard guard: if strict filtering left zero student answer text for this question, score MUST be 0
    if not mapped_evidence_text:
        empty_ledger = enforce_question_mark_budget_on_ledger(
            [
                PointDecision(
                    pointId=pt.pointId,
                    markCode=pt.markCode,
                    requirement=pt.requirement,
                    status="not_awarded",
                    awardedMarks=0.0,
                    maxMarks=pt.maxMarks,
                    verbatimQuote="",
                    quoteVerified=False,
                    rationale="No readable student response was mapped to this question.",
                )
                for pt in item.atomicPoints
            ],
            item=item,
            granularity=precision.markGranularity,
        )
        has_non_zero_ink = bool(context.get("pageHasStudentInk") or context.get("hasMultimodalPageImage")) and not bool(
            (context.get("deterministicSignals") or {}).get("vectorZeroStudentInk")
        )
        blank_conf = 0.50 if has_non_zero_ink else 0.95
        blank_flag = bool(has_non_zero_ink)
        blank_reasons = ["blank_after_filter_needs_visual_check"] if has_non_zero_ink else []
        if has_non_zero_ink:
            warnings.append(f"Q{q_num}: no readable student text remained after filtering on an inked page; flagged for visual recovery.")
        return (
            BreakdownItem(
                questionNumber=q_num,
                marks=0.0,
                maxQuestionMarks=max_q,
                reasoning="Awarded 0: no readable student response remained after printed-prompt/boilerplate filtering.",
                scannedAnswer="",
                confidence=blank_conf,
                evidence=[],
                missingPoints=[pt.requirement[:100] for pt in item.atomicPoints[:6]],
                retrievedRules=list(context.get("retrievedRules") or []),
                pointLedger=empty_ledger,
                commandWordCheck="Blank response" if not has_non_zero_ink else "Needs visual recovery",
                unitAndSigFigCheck="Not applicable",
                reviewFlag=blank_flag,
                reviewReasons=blank_reasons,
            ),
            warnings,
        )

    raw_ledger = raw_row.get("pointLedger") if isinstance(raw_row.get("pointLedger"), list) else []
    ledger: list[PointDecision] = []
    unverified_quotes = 0
    scheme_allows_ecf = (
        any(code in {"ECF", "FT"} or code.endswith("FT") for code in item.markCodes)
        or precision.allowErrorCarriedForward
    )
    has_mm_page = bool(context.get("hasMultimodalPageImage"))

    atomic_by_id = {pt.pointId.upper(): pt for pt in item.atomicPoints}
    seen_m_total = 0
    seen_m_earned = 0
    stage_m_total = 0
    stage_m_earned = 0
    last_m_earned = True
    in_a_tail = False
    for idx, entry in enumerate(raw_ledger):
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("pointId") or f"P{idx + 1}").strip()
        ref_pt = atomic_by_id.get(pid.upper()) or (item.atomicPoints[idx] if idx < len(item.atomicPoints) else None)
        pt_max = float(entry.get("maxMarks") or (ref_pt.maxMarks if ref_pt else 1.0) or 1.0)
        pt_max = max(0.5, min(max_q, pt_max))
        awarded = _safe_float(entry.get("awardedMarks"), 0.0)
        awarded = max(0.0, min(pt_max, round_to_granularity(awarded, precision.markGranularity)))

        status_raw = str(entry.get("status") or "").strip().lower()
        if status_raw not in {"awarded", "partial", "not_awarded", "rejected", "ecf_awarded"}:
            if awarded >= pt_max - 1e-6:
                status_raw = "awarded"
            elif awarded > 0:
                status_raw = "partial"
            else:
                status_raw = "not_awarded"
        elif status_raw in {"awarded", "ecf_awarded"} and awarded <= 0.0:
            awarded = pt_max
        elif status_raw in {"not_awarded", "rejected"} and awarded > 0.0:
            awarded = 0.0

        mark_code = str(entry.get("markCode") or (ref_pt.markCode if ref_pt else "")).strip().upper()
        req_str = str(entry.get("requirement") or (ref_pt.requirement if ref_pt else f"Point {idx + 1}")).strip()
        raw_mtype = str(entry.get("markType") or (ref_pt.markType if ref_pt else "")).strip().upper()
        dep_note = ""
        quote = clean_evidence(str(entry.get("verbatimQuote") or ""))
        eff_mtype: Literal["M", "A", "B", "LOR"] = (
            raw_mtype  # type: ignore[assignment]
            if raw_mtype in {"M", "A", "B", "LOR"}
            else _infer_point_mark_type(
                mark_code,
                req_str,
                idx=idx + 1,
                total=max(1, len(raw_ledger)),
                command_word=item.commandWord,
                saw_method=(seen_m_total > 0),
            )
        )
        # Auto-promote calculation pair (working + final numeric value) even when Cambridge table omits literal M1/A1 codes
        if eff_mtype == "B" and len(raw_ledger) >= 2:
            if idx == 0 and re.search(
                r"(?i)\b(?:working|method|substitut|convert|10\s*\*\s*256|multiply|divide)\b|[=×÷*/+]\s*\d",
                f"{req_str} {quote}",
            ):
                next_req = str((raw_ledger[1] if isinstance(raw_ledger[1], dict) else {}).get("requirement") or "")
                if re.search(r"(?i)\b(?:final\s+answer|answer|cao)\b|^[-+]?\d+(?:\.\d+)?$", next_req.strip()):
                    eff_mtype = "M"
            elif idx == len(raw_ledger) - 1 and seen_m_total > 0 and re.search(
                r"(?i)\b(?:final\s+answer|answer|cao)\b|^[-+]?\d+(?:\.\d+)?$",
                req_str.strip(),
            ):
                eff_mtype = "A"

        verified, quote_span = locate_quote_span(quote, source_for_grounding) if quote else (False, None)
        # Hard guard: revoke any award quoting crossed-out student work BEFORE evaluating M->dM->A dependencies
        if awarded > 0 and quote and _is_crossed_out_quote(quote, crossed_out_snippets, mapped_evidence_text):
            awarded = 0.0
            status_raw = "not_awarded"
            verified = False
            quote_span = None
            dep_note = "Revoked: quoted work was crossed out by the student and cannot be verified as an answer."
            warnings.append(f"Q{q_num} [{pid}]: {dep_note}")
        is_dm_pt = mark_code.startswith(("DM", "DDM"))
        is_m_pt = (not is_dm_pt) and (mark_code.startswith("M") or eff_mtype == "M")
        is_a_pt = (not is_dm_pt and not is_m_pt) and (mark_code.startswith("A") or eff_mtype == "A")
        if is_dm_pt:
            if in_a_tail:
                stage_m_total = 0
                stage_m_earned = 0
                in_a_tail = False
            # Dependent method mark (dM1 / ddM1): requires immediate/prior M-mark(s) to be earned
            prereq_failed = (seen_m_total > 0 and (seen_m_earned == 0 or not last_m_earned)) or (
                mark_code.startswith("DDM") and seen_m_earned < seen_m_total
            )
            if prereq_failed and awarded > 0:
                awarded = 0.0
                status_raw = "not_awarded"
                dep_note = "Withheld dependent method mark (dM) because prerequisite M-mark was not earned."
                warnings.append(f"Q{q_num} [{mark_code or pid}]: {dep_note}")
            seen_m_total += 1
            stage_m_total += 1
            last_m_earned = awarded > 0
            if awarded > 0:
                seen_m_earned += 1
                stage_m_earned += 1
        elif is_m_pt:
            if in_a_tail:
                stage_m_total = 0
                stage_m_earned = 0
                in_a_tail = False
            seen_m_total += 1
            stage_m_total += 1
            last_m_earned = awarded > 0
            if awarded > 0:
                seen_m_earned += 1
                stage_m_earned += 1
        elif is_a_pt:
            in_a_tail = True
            # Stage-local M -> A gate: an A-mark requires the prerequisite M-mark of its own (M+, A+) stage (blocks M0 A1 and M1 M0 A1!)
            if stage_m_total > 0 and (stage_m_earned == 0 or not last_m_earned):
                is_explicit_ft = mark_code.endswith("FT") and status_raw == "ecf_awarded" and scheme_allows_ecf
                if awarded > 0 and not is_explicit_ft:
                    awarded = 0.0
                    status_raw = "not_awarded"
                    dep_note = "Withheld A-mark because prerequisite method mark (M) for this stage was not earned."
                    warnings.append(f"Q{q_num} [{mark_code or pid}]: {dep_note}")

        # Hard guard against LLM quoting the printed question stem above the answer space (e.g. from page image or questionStem)
        opening_prompt_only = "\n".join(
            ln for ln in (combined_question_stem or "").splitlines()
            if _PROMPT_CMD_START_RE.match(ln.strip()) or "?" in ln
        ).strip() or ((combined_question_stem or "").splitlines()[0] if combined_question_stem else "")
        fuzzy_student_ocr_match = bool(
            has_mm_page
            and not (context.get("deterministicSignals") or {}).get("vectorZeroStudentInk")
            and mapped_evidence_text.strip()
            and _quote_fuzzy_matches_noisy_student_ocr(quote, mapped_evidence_text, opening_prompt_only)
        )
        if fuzzy_student_ocr_match:
            verified = True
        quote_in_student_only = bool(
            (mapped_evidence_text.strip() and locate_quote_span(quote, mapped_evidence_text)[0])
            or fuzzy_student_ocr_match
        )
        is_valid_show_that_conclusion = bool(
            has_mm_page
            and mark_code.startswith("A")
            and stage_m_earned > 0
            and re.search(r"(?i)\bshow\s+that\b", combined_question_stem or "")
        )
        req_blob_low = f"{(ref_pt.requirement if ref_pt else '')} {' '.join((ref_pt.acceptedEquivalents if ref_pt else []) or [])}".lower()
        q_clean_low = re.sub(r"\s+", " ", quote).strip(" \"'.,;:").lower()
        is_legit_short_slot_answer = bool(
            has_mm_page
            and not (context.get("deterministicSignals") or {}).get("vectorZeroStudentInk")
            and 1 <= len(q_clean_low.split()) <= 4
            and len(q_clean_low) <= 32
            and not re.match(r"(?i)^(?:state|explain|describe|calculate|deduce|suggest|predict|complete|identify|draw|sketch)\b", q_clean_low)
            and q_clean_low
            and (q_clean_low in req_blob_low or any(len(tok) >= 4 and tok in req_blob_low for tok in tokenize(q_clean_low)))
        )
        if (
            awarded > 0
            and quote
            and combined_question_stem
            and not quote_in_student_only
            and not is_valid_show_that_conclusion
            and not is_legit_short_slot_answer
        ):
            if _is_printed_stem_echo(quote, combined_question_stem):
                verified = False
                awarded = 0.0
                status_raw = "not_awarded"
                dep_note = "Revoked: quoted text belongs to the printed question prompt above the answer, not the student's response."
                warnings.append(f"Q{q_num} [{pid}]: {dep_note}")
        if awarded > 0 and quote and not verified:
            is_visual_or_math_obs = bool(
                re.search(r"[0-9=+\-*/^√∫πθ✓✔∅]", quote)
                or item.commandWord == "Diagram / Table"
                or re.search(
                    r"(?i)\b(?:flowchart|flow\s+chart|oval|parallelogram|diamond|rectangle|node|branch|edge|"
                    r"diagram|graph|chart|histogram|scatter|bar|sector|pie|best\s+fit|venn|tree|state|erd|"
                    r"ledger|punnett|circuit|gate|arrow|line|curve|axis|axes|switch|table|cell|row|column|"
                    r"ticked|circled|selected|matching)\b",
                    f"{quote} {entry.get('rationale', '')}",
                )
            )
            if has_mm_page and is_visual_or_math_obs:
                verified = True
            else:
                unverified_quotes += 1

        raw_ev_chan = str(entry.get("evidenceChannel") or "").strip()
        ev_chan: Literal["working", "final_answer", "prose", "diagram", "table_cell", "none"] = (
            raw_ev_chan  # type: ignore[assignment]
            if raw_ev_chan in {"working", "final_answer", "prose", "diagram", "table_cell", "none"}
            else (
                "final_answer"
                if eff_mtype == "A"
                else ("working" if eff_mtype == "M" else ("diagram" if item.commandWord == "Diagram / Table" else "prose"))
            )
        )

        ledger.append(
            PointDecision(
                pointId=pid,
                markCode=mark_code,
                markType=eff_mtype,
                requirement=req_str,
                status=status_raw,  # type: ignore[arg-type]
                awardedMarks=awarded,
                maxMarks=pt_max,
                verbatimQuote=quote,
                evidenceChannel=ev_chan,
                quoteVerified=verified,
                quoteSpan=quote_span,
                dependencyNote=dep_note,
                rationale=str(entry.get("rationale") or "").strip()[:300],
            )
        )

    # Backfill rubric points the LLM never listed so every lost mark has an explicit, explained ledger row
    backfilled_ids: set[str] = set()
    is_optional_pool = bool(
        item.maxSelectablePoints
        and len(item.atomicPoints) > int(item.maxSelectablePoints)
    )
    if ledger and item.atomicPoints:
        matched_rub: dict[int, int] = {}
        for li, lpt in enumerate(ledger):
            ridx = next((ri for ri, rp in enumerate(item.atomicPoints) if rp.pointId.upper() == lpt.pointId.upper() and ri not in matched_rub.values()), None)
            if ridx is None:
                ridx = next(
                    (
                        ri
                        for ri, rp in enumerate(item.atomicPoints)
                        if ri not in matched_rub.values() and str(rp.markCode or "").upper() == str(lpt.markCode or "").upper()
                    ),
                    None,
                )
            if ridx is not None:
                matched_rub[li] = ridx
        used_ids = {p.pointId.upper() for p in ledger}
        running_total = sum(p.maxMarks for p in ledger)
        new_by_rub: dict[int, PointDecision] = {}
        for ri, rp in enumerate(item.atomicPoints):
            if ri in matched_rub.values() or running_total + rp.maxMarks > max_q + 1e-6:
                continue
            nid = rp.pointId
            while nid.upper() in used_ids:
                nid = f"{nid}_b"
            used_ids.add(nid.upper())
            running_total += rp.maxMarks
            backfilled_ids.add(nid)
            bf_rationale = (
                f"Additional distinct valid point required ({int(item.maxSelectablePoints or 1)} required in total)."
                if is_optional_pool
                else "Not seen in the script."
            )
            new_by_rub[ri] = PointDecision(
                pointId=nid,
                markCode=rp.markCode,
                markType=rp.markType,
                requirement=rp.requirement,
                status="not_awarded",
                awardedMarks=0.0,
                maxMarks=rp.maxMarks,
                verbatimQuote="",
                evidenceChannel="none",
                quoteVerified=False,
                rationale=bf_rationale,
            )
        if new_by_rub:
            if len(matched_rub) == len(ledger):
                order: list[tuple[int, PointDecision]] = [(matched_rub[li], lpt) for li, lpt in enumerate(ledger)]
                order.extend(new_by_rub.items())
                order.sort(key=lambda t: t[0])
                ledger = [p for _, p in order]
            else:
                ledger = [*ledger, *new_by_rub.values()]

    raw_awarded_before_post = {pt.pointId: pt.awardedMarks for pt in ledger}

    _enforce_anti_implication_and_double_counting(
        ledger,
        student_evidence=source_for_grounding,
        question_stem=combined_question_stem,
        strictness=precision.strictness,
        q_num=q_num,
        warnings=warnings,
    )
    _enforce_conjunctive_and_gates(
        ledger,
        item=item,
        student_evidence=source_for_grounding,
        strictness=precision.strictness,
        has_mm_page=has_mm_page,
        q_num=q_num,
        warnings=warnings,
    )
    subject_regime = detect_subject_grading_regime(
        str(context.get("subject") or ""),
        f"{combined_question_stem}\n{item.criteria}",
    )
    if subject_regime == "strict_science_keywords":
        _enforce_strict_science_keyword_gates(
            ledger,
            item=item,
            atomic_by_id=atomic_by_id,
            student_evidence=source_for_grounding,
            strictness=precision.strictness,
            q_num=q_num,
            warnings=warnings,
        )
    _enforce_skeletal_ester_structure_gates(
        ledger,
        item=item,
        scan_data=context.get("onDeviceVisualScanData") if isinstance(context.get("onDeviceVisualScanData"), dict) else None,
        vector_authoritative=bool(context.get("vectorInkAuthoritative", False)),
        strictness=precision.strictness,
        q_num=q_num,
        warnings=warnings,
    )
    _enforce_boltzmann_and_catalyst_visual_gates(
        ledger,
        item=item,
        scan_data=context.get("onDeviceVisualScanData") if isinstance(context.get("onDeviceVisualScanData"), dict) else None,
        vector_authoritative=bool(context.get("vectorInkAuthoritative", False)),
        strictness=precision.strictness,
        q_num=q_num,
        warnings=warnings,
    )
    _enforce_sibling_subpart_boundary_guard(
        ledger,
        q_num=q_num,
        raw_mapped_ev=raw_mapped_ev,
        vlm_tx_valid=vlm_tx_valid,
        strictness=precision.strictness,
        warnings=warnings,
        mark_together_siblings=list(context.get("markTogetherSiblings") or (item.scoringMeta or {}).get("markTogetherSiblings") or []),
    )

    cmd_gate_note = _enforce_command_word_and_pairing_gates(
        ledger,
        item=item,
        student_evidence=source_for_grounding,
        question_stem=combined_question_stem,
        precision=precision,
        q_num=q_num,
        warnings=warnings,
    )
    _enforce_symbolic_math_accuracy_guards(
        ledger,
        item=item,
        student_evidence=source_for_grounding,
        question_stem=combined_question_stem,
        precision=precision,
        q_num=q_num,
        warnings=warnings,
        has_mm_page=has_mm_page,
        vlm_student_tx=vlm_tx_valid,
    )

    sympy_verified = False
    sympy_notes: list[str] = []
    if getattr(precision, "enableSympyVerification", True) and ledger:
        allow_math_rep_eq = (subject_regime == "math_equivalence")
        is_show_that_item = bool(re.search(r"(?i)\bshow\s+that\b", combined_question_stem))
        promo_source_blob = (
            vlm_tx_valid
            if vlm_tx_valid
            else mapped_evidence_text
        )
        scoped_promo_ev = _extract_subpart_scoped_evidence(promo_source_blob, q_num) if (allow_math_rep_eq or "\n" in promo_source_blob) else ""
        stage_m_ok_so_far = True
        seen_m_in_loop = False
        used_b_expr_norms: set[str] = {
            _normalize_math_compact(p_b.verbatimQuote)
            for p_b in ledger
            if p_b.awardedMarks > 0 and p_b.markType == "B" and p_b.verbatimQuote
        }
        pt_flags_map = dict(
            context.get("pointFlags")
            or (item.scoringMeta or {}).get("pointFlags")
            or {}
        )
        upstream_alg = context.get("upstreamAlgebraicBindings") if isinstance(context.get("upstreamAlgebraicBindings"), dict) else {}
        for idx_pt, pt in enumerate(ledger):
            mc_up = str(pt.markCode or "").upper()
            if pt.markType == "M" or mc_up.startswith(("M", "DM", "DDM")):
                seen_m_in_loop = True
                stage_m_ok_so_far = (pt.awardedMarks > 0)
                continue
            if pt.markType not in {"A", "B"}:
                continue
            p_flags = dict(pt_flags_map.get(pt.pointId) or {})
            is_ft_eligible = bool(
                mc_up.endswith("FT")
                or p_flags.get("ft")
                or re.search(r"(?i)\b(?:ft|follow\s+through)\b", f"{pt.markCode} {pt.requirement}")
            )
            is_cao_or_cso = bool(
                p_flags.get("cao")
                or p_flags.get("cso")
                or "CAO" in mc_up
                or "CSO" in mc_up
                or "*" in mc_up
            )
            if pt.status == "ecf_awarded" or (mc_up.endswith("FT") and pt.awardedMarks > 0):
                continue
            ref_pt = atomic_by_id.get(pt.pointId.upper()) or (
                item.atomicPoints[idx_pt] if idx_pt < len(item.atomicPoints) else None
            )
            targets = _extract_target_math_candidates(
                pt.requirement,
                ref_pt.acceptedEquivalents if ref_pt else None,
                include_promotion_targets=bool(allow_math_rep_eq),
            )
            if not targets:
                continue
            ctx_hint_str = f"{combined_question_stem} {pt.requirement} {(ref_pt.examinerNote if ref_pt else '')} {item.criteria}"
            allow_rounding = not bool(re.search(r"(?i)\b(?:not\s+awrt|exact\s+value|exact\s+form)\b", pt.requirement))

            is_multiline_set_target = bool(
                "\n" in promo_source_blob
                and not item.requiredUnits
                and isinstance(parse_math_expression(pt.requirement), sp.FiniteSet)
            )
            probe_quote = pt.verbatimQuote
            if not probe_quote and pt.awardedMarks <= 0 and (allow_math_rep_eq or is_multiline_set_target) and scoped_promo_ev:
                probe_quote = scoped_promo_ev
            if not probe_quote:
                continue

            student_exprs = _extract_student_quote_math_candidates(probe_quote)
            # If Pass 1 put an incomplete/different quote on a 0-mark math/multi-line-set point, also check scoped_promo_ev
            if pt.awardedMarks <= 0 and (allow_math_rep_eq or is_multiline_set_target) and scoped_promo_ev and probe_quote != scoped_promo_ev:
                for extra_e in _extract_student_quote_math_candidates(scoped_promo_ev):
                    if extra_e not in student_exprs:
                        student_exprs.append(extra_e)
            if not student_exprs:
                continue

            eq_results_pairs = [
                (
                    s_cand,
                    tgt,
                    verify_mathematical_equivalence(
                        s_cand,
                        tgt,
                        allow_decimal_rounding=allow_rounding,
                        allow_representation_equivalence=allow_math_rep_eq,
                        context_hint=ctx_hint_str,
                    ),
                )
                for s_cand in student_exprs
                for tgt in targets
            ]
            parsed_pairs = [(sc, tg, r) for sc, tg, r in eq_results_pairs if r.parsed_ok and r.equivalent is not None]
            ft_match = None
            if (
                pt.awardedMarks <= 0
                and is_ft_eligible
                and not is_cao_or_cso
                and getattr(precision, "allowErrorCarriedForward", True)
                and not pt.dependencyNote
                and upstream_alg.get("student")
                and (pt.markType == "B" or (pt.markType == "A" and (not seen_m_in_loop or stage_m_ok_so_far)))
            ):
                ft_match = verify_symbolic_follow_through(
                    student_candidates=student_exprs,
                    target_candidates=targets,
                    upstream_student_bindings=dict(upstream_alg.get("student") or {}),
                    upstream_scheme_bindings=dict(upstream_alg.get("scheme") or {}),
                    allow_decimal_rounding=allow_rounding,
                )
            if not parsed_pairs and ft_match is None:
                continue
            sympy_verified = True
            true_pair = next(
                (
                    (sc, tg, r)
                    for sc, tg, r in parsed_pairs
                    if r.equivalent is True
                    and not (pt.awardedMarks <= 0 and pt.markType == "B" and _normalize_math_compact(sc) in used_b_expr_norms)
                ),
                None,
            )
            explicit_rej_pair = next(((sc, tg, r) for sc, tg, r in parsed_pairs if r.method == "explicit_rejection"), None)
            if explicit_rej_pair is not None:
                if pt.awardedMarks > 0:
                    pt.awardedMarks = 0.0
                    pt.status = "not_awarded"
                    pt.dependencyNote = explicit_rej_pair[2].difference_summary
                    pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                sympy_notes.append(explicit_rej_pair[2].difference_summary)
            elif true_pair is not None and not mc_up.endswith("FT"):
                matched_sc, matched_tg, match_r = true_pair
                sympy_notes.append(match_r.difference_summary)
                # Deterministic Math Equivalence Promotion: rescue undermarked equivalent representations (e.g. A(0, 7) for 7 / y = 7, or k > 18/5 for k > 3.6)
                can_promote_math = (
                    pt.awardedMarks <= 0
                    and (allow_math_rep_eq or (is_multiline_set_target and match_r.method == "set"))
                    and not is_show_that_item
                    and not pt.dependencyNote
                    and "cso" not in mc_up.lower()
                    and "*" not in mc_up
                    and (pt.markType == "B" or (pt.markType == "A" and (not seen_m_in_loop or stage_m_ok_so_far)))
                    and not (combined_question_stem and _is_printed_stem_echo(matched_sc, combined_question_stem))
                    and not _is_crossed_out_quote(matched_sc, crossed_out_snippets, mapped_evidence_text)
                )
                if can_promote_math:
                    pt.awardedMarks = pt.maxMarks
                    pt.status = "awarded"
                    if pt.markType == "B":
                        used_b_expr_norms.add(_normalize_math_compact(matched_sc))
                    if not pt.verbatimQuote:
                        pt.verbatimQuote = clean_evidence(matched_sc)
                        pt.quoteVerified = True
                    pt.rationale = f"Equivalent to {matched_tg} ({match_r.method})."[:120]
            elif ft_match is not None:
                ft_sc, _ft_tg, ft_note = ft_match
                if not (
                    (combined_question_stem and _is_printed_stem_echo(ft_sc, combined_question_stem))
                    or _is_crossed_out_quote(ft_sc, crossed_out_snippets, mapped_evidence_text)
                ):
                    pt.awardedMarks = pt.maxMarks
                    pt.status = "ecf_awarded"
                    if not pt.verbatimQuote:
                        pt.verbatimQuote = clean_evidence(ft_sc)
                        pt.quoteVerified = True
                    pt.rationale = ft_note[:120]
                    sympy_notes.append(ft_note)
            elif pt.awardedMarks > 0:
                # Narrow high-certainty deterministic revocations for pure inequalities and pure 2D/3D coordinate tuples
                # (all other sub-expressions remain diagnostic-only to preserve LLM reasoning authority).
                revoked_msg: Optional[str] = None
                if (
                    parsed_pairs
                    and precision.strictness != "generous_formative"
                    and pt.markType in {"A", "B"}
                    and not is_ft_eligible
                ):
                    req_raw_s = str(pt.requirement or "").strip()
                    req_low_s = req_raw_s.lower()
                    # Case 1: Pure relational inequality target (e.g. '-1 <= x < 6' vs student '1 <= x <= 6' or 'x < 6';
                    # preserve function-alias ranges such as 'g(x) <= 27/2' against 'y <= 27/2').
                    if "or" not in req_low_s and targets:
                        tgt_objs = [parse_math_expression(tg) for tg in targets]
                        if tgt_objs and all(isinstance(to, CanonicalInequalitySet) for to in tgt_objs):
                            ineq_pairs: list[tuple[CanonicalInequalitySet, CanonicalInequalitySet, Any]] = []
                            for sc, tg_s, res_r in parsed_pairs:
                                so = parse_math_expression(sc)
                                to = parse_math_expression(tg_s)
                                if isinstance(so, CanonicalInequalitySet) and isinstance(to, CanonicalInequalitySet):
                                    ineq_pairs.append((so, to, res_r))
                            if (
                                ineq_pairs
                                and all(ir.equivalent is False for _, _, ir in ineq_pairs)
                                and all(
                                    len(soi.clauses) != len(toi.clauses)
                                    or (
                                        bool(soi.clauses)
                                        and bool(toi.clauses)
                                        and soi.clauses[0][2] == toi.clauses[0][2]
                                    )
                                    for soi, toi, _ in ineq_pairs
                                )
                            ):
                                revoked_msg = ineq_pairs[0][2].difference_summary

                    # Case 2: Pure 2D/3D coordinate-tuple target (e.g. 'Accurate result for: (2, 7)' vs '(2, -13/2)').
                    if revoked_msg is None and "o.e" not in req_low_s and targets:
                        req_coord_core = re.sub(
                            r"(?i)^(?:accuracy/result\s+for|accurate\s+result\s+for|correct\s+coordinates?)\s*:\s*",
                            "",
                            req_raw_s,
                        ).strip()
                        if re.match(r"^[A-Z]?\s*\([^()]+,[^()]+\)\.?$", req_coord_core):
                            tgt_tup_objs = [parse_math_expression(tg) for tg in targets]
                            if tgt_tup_objs and all(isinstance(to, sp.Tuple) and len(to) in {2, 3} for to in tgt_tup_objs):
                                tup_pairs: list[tuple[sp.Tuple, sp.Tuple, Any]] = []
                                for sc, tg_s, res_r in parsed_pairs:
                                    so = parse_math_expression(sc)
                                    to = parse_math_expression(tg_s)
                                    if isinstance(so, sp.Tuple) and isinstance(to, sp.Tuple) and len(so) == len(to):
                                        tup_pairs.append((so, to, res_r))
                                if tup_pairs and all(tr.equivalent is False for _, _, tr in tup_pairs):
                                    revoked_msg = tup_pairs[0][2].difference_summary

                if revoked_msg:
                    pt.awardedMarks = 0.0
                    pt.status = "not_awarded"
                    pt.dependencyNote = revoked_msg
                    pt.rationale = f"{pt.rationale} [Revoked: {revoked_msg}]".strip()
                    sympy_verified = True
                    sympy_notes.append(revoked_msg)
                    warnings.append(f"Q{q_num} [{pt.pointId}]: revoked accuracy/B mark ({revoked_msg}).")
                elif parsed_pairs:
                    # v4.9.0 LLM Final Reasoning Authority: never blindly revoke an LLM-reasoned mark solely because
                    # a quote snippet parsed differently from a heuristic sub-expression target; record diagnostic only.
                    first_bad = parsed_pairs[0][2]
                    sympy_notes.append(f"Diagnostic check: {first_bad.difference_summary}")

        # Run working/conclusion/cso gates on pure-text scripts AND run conclusion/cso gates on clean non-truncated VLM transcriptions.
        tx_is_authoritative = bool(
            vlm_tx_valid
            and len(vlm_tx_valid.strip()) >= 12
            and "..." not in vlm_tx_valid
            and "…" not in vlm_tx_valid
        )
        if precision.strictness != "generous_formative":
            g1: Optional[str] = None
            g2: Optional[str] = None
            g3: Optional[str] = None
            if not has_mm_page:
                g1 = enforce_show_working_gate(
                    ledger,
                    student_evidence=source_for_grounding,
                    question_stem=combined_question_stem,
                    rubric_criteria=item.criteria,
                    q_num=q_num,
                    warnings=warnings,
                )
                if raw_mapped_ev.strip():
                    g2 = enforce_show_that_conclusion_gate(
                        ledger,
                        student_evidence=source_for_grounding,
                        question_stem=combined_question_stem,
                        max_q=max_q,
                        q_num=q_num,
                        parent_penalized_set=parent_show_that_penalized,
                        warnings=warnings,
                        rubric_criteria=item.criteria,
                    )
                g3 = enforce_cso_proof_gate(
                    ledger,
                    student_evidence=mapped_evidence_text,
                    question_stem=combined_question_stem,
                    rubric_criteria=item.criteria,
                    q_num=q_num,
                    warnings=warnings,
                )
            elif tx_is_authoritative:
                quotes_blob = "\n".join(pt.verbatimQuote for pt in ledger if pt.verbatimQuote)
                g2 = enforce_show_that_conclusion_gate(
                    ledger,
                    student_evidence="\n".join(p for p in (vlm_tx_valid, mapped_evidence_text, quotes_blob) if p),
                    question_stem=combined_question_stem,
                    max_q=max_q,
                    q_num=q_num,
                    parent_penalized_set=parent_show_that_penalized,
                    warnings=warnings,
                    rubric_criteria=item.criteria,
                )
                g3 = enforce_cso_proof_gate(
                    ledger,
                    student_evidence=vlm_tx_valid,
                    question_stem=combined_question_stem,
                    rubric_criteria=item.criteria,
                    q_num=q_num,
                    warnings=warnings,
                )
            for gate_note in (g1, g2, g3):
                if gate_note:
                    sympy_verified = True
                    sympy_notes.append(gate_note)

    # v6.0.0: Detect whether explicit step-by-step working is mandated by prompt or mark scheme
    _req_work_blob = f"{combined_question_stem}\n{item.criteria or ''}"
    _requires_explicit_working = bool(
        re.search(
            r"(?i)(?:show\s+your\s+working|show\s+all\s+(?:stages|steps|working)|solutions?\s+(?:relying|based)\s+entirely\s+on\s+calculator|"
            r"must\s+show\s+(?:all\s+)?(?:working|stages)|do\s+not\s+condone\s+missing|answers?\s+only\s+(?:is|scores?|gets?)\s+0|"
            r"\bshow\s+that\b|\bprove\b|\bby\s+algebra\b|\busing\s+algebra\b|\bcso\b|A1\*|B1\*)",
            _req_work_blob,
        )
    )
    _ledger_has_verified_exact_final = any(
        pt.awardedMarks > 0 and (pt.markCode or "").upper().startswith(("A", "B"))
        for pt in ledger
    ) or bool(sympy_verified and any("verified" in str(n).lower() for n in sympy_notes))
    _allow_implied_m = (not _requires_explicit_working) and _ledger_has_verified_exact_final and (
        not any("do not condone" in str(pt.examinerNote or "").lower() for pt in (item.atomicPoints or []))
    )

    raw_reasoning_chk = str(raw_row.get("reasoning") or "")
    if raw_reasoning_chk:
        from .symbolic_verifier import check_numeric_bound_contradiction

        bound_warn = check_numeric_bound_contradiction(raw_reasoning_chk)
        if bound_warn:
            warnings.append(f"Q{q_num}: {bound_warn}")
            sympy_notes.append(bound_warn)
    _enforce_post_gate_m_to_a_dependencies(
        ledger,
        scheme_allows_ecf=scheme_allows_ecf,
        q_num=q_num,
        warnings=warnings,
        allow_implied_method=_allow_implied_m,
    )

    graph_diag = context.get("graphCvDiagnostic") if isinstance(context.get("graphCvDiagnostic"), dict) else None
    graph_cv_verified = bool(graph_diag and graph_diag.get("verified"))
    graph_cv_note = str((graph_diag or {}).get("summary") or "").strip() if graph_cv_verified else ""
    badges: list[str] = []
    if sympy_verified:
        badges.append("[SymPy Verified]")
    if graph_cv_verified:
        badges.append("[OpenCV Graph Verified]")

    raw_marks = _safe_float(raw_row.get("marks", raw_row.get("awardedMarks", 0.0)), 0.0)
    if ledger:
        ledger = enforce_question_mark_budget_on_ledger(
            ledger,
            item=item,
            granularity=precision.markGranularity,
        )
        ledger_sum = sum(pt.awardedMarks for pt in ledger)
        # Reconcile question total with atomic point ledger sum, honoring "Any K from N" caps
        marks = min(max_q, max(0.0, round_to_granularity(ledger_sum, precision.markGranularity)))
        is_choice_pool = bool(item.maxSelectablePoints) or sum(pt.maxMarks for pt in ledger) > max_q + 0.01
        if abs(raw_marks - marks) > 0.51 and 0 <= raw_marks <= max_q and not (is_choice_pool and abs(marks - max_q) <= 0.01):
            warnings.append(
                f"Q{q_num}: aligned question score ({marks:g}/{max_q:g}) with atomic point-ledger sum ({ledger_sum:g})."
            )
    else:
        marks = min(max_q, max(0.0, round_to_granularity(raw_marks, precision.markGranularity)))
        # Synthesize atomic ledger summary if provider returned flat breakdown without zeroing multi-point scores
        rem_alloc = marks
        for pt in item.atomicPoints:
            alloc = min(pt.maxMarks, rem_alloc)
            alloc = max(0.0, round_to_granularity(alloc, precision.markGranularity))
            rem_alloc = max(0.0, round_to_granularity(rem_alloc - alloc, precision.markGranularity))
            pt_status = "awarded" if alloc >= pt.maxMarks - 1e-6 else ("partial" if alloc > 0 else "not_awarded")
            ledger.append(
                PointDecision(
                    pointId=pt.pointId,
                    markCode=pt.markCode,
                    markType=pt.markType,
                    requirement=pt.requirement,
                    status=pt_status,  # type: ignore[arg-type]
                    awardedMarks=alloc,
                    maxMarks=pt.maxMarks,
                    verbatimQuote="",
                    quoteVerified=False,
                    rationale="Derived from question-level assessment.",
                )
            )
        if len(item.atomicPoints) >= 2:
            raw_row = dict(raw_row)
            raw_row.setdefault("_flatFallbackLedger", True)

    contradiction_detected = bool(raw_row.get("contradictionDetected", False))
    contradiction_note = str(raw_row.get("contradictionNote") or "").strip()
    precheck = context.get("deterministicSignals") or {}
    rej_hits = precheck.get("potentialRejectedTermsPresent") or []
    if precision.penalizeContradictions and rej_hits and not contradiction_detected:
        # Flag potential rejected term for transparency; deduct if full marks were awarded without noticing
        contradiction_detected = True
        contradiction_note = f"Student script contains mark-scheme rejected term(s): {', '.join(rej_hits)}."
        if marks >= max_q and max_q > 0:
            deduction = min(1.0, max(0.5, round_to_granularity(max_q * 0.5, precision.markGranularity)))
            marks = max(0.0, round_to_granularity(marks - deduction, precision.markGranularity))
            warnings.append(f"Q{q_num}: deducted {deduction:g} mark(s) for rejected term ({', '.join(rej_hits)}).")

    ecf_applied = bool(raw_row.get("ecfApplied", False)) or any(pt.status == "ecf_awarded" for pt in ledger)
    ecf_note = str(raw_row.get("ecfNote") or "").strip()
    cmd_check = str(raw_row.get("commandWordCheck") or "").strip()
    if cmd_gate_note:
        cmd_check = f"{cmd_check}; {cmd_gate_note}".strip("; ") if cmd_check else cmd_gate_note
    unit_check = str(raw_row.get("unitAndSigFigCheck") or "").strip()
    mod_note = str(raw_row.get("moderatorNote") or "").strip()

    evidence_list: list[str] = []
    for pt in ledger:
        if pt.awardedMarks > 0 and pt.verbatimQuote and pt.quoteVerified:
            evidence_list.append(pt.verbatimQuote)
    for raw_ev in raw_row.get("evidence") or []:
        cleaned_ev = clean_evidence(str(raw_ev))
        if not cleaned_ev:
            continue
        if verify_quote_grounding(cleaned_ev, source_for_grounding):
            evidence_list.append(cleaned_ev)
        else:
            unverified_quotes += 1
    if not evidence_list and marks > 0 and verifier_item and verifier_item.evidence:
        evidence_list.extend(verifier_item.evidence[:4])
    evidence_list = unique_list(evidence_list)[:10]

    missing_points: list[str] = []
    if marks < max_q - 1e-6:
        credited_alt_tok_sets: list[set[str]] = []
        for pt in ledger:
            if pt.awardedMarks >= pt.maxMarks - 1e-6:
                ref_c = atomic_by_id.get(pt.pointId.upper())
                alt_strs = [
                    pt.requirement,
                    *extract_inline_or_equivalents(pt.requirement),
                    *(list(ref_c.acceptedEquivalents) if ref_c else []),
                ]
                for a_s in alt_strs:
                    ts = {t for t in tokenize(a_s) if len(t) >= 2}
                    if ts:
                        credited_alt_tok_sets.append(ts)
            elif pt.awardedMarks < pt.maxMarks:
                label = f"[{pt.markCode}] {pt.requirement}" if pt.markCode else pt.requirement
                missing_points.append(label[:110])
        coded_mp_tok_sets = [
            {t for t in tokenize(mp) if len(t) >= 2}
            for mp in missing_points
        ]
        for raw_mp in raw_row.get("missingPoints") or []:
            mp_str = str(raw_mp).strip()
            if not mp_str:
                continue
            mp_toks = {t for t in tokenize(mp_str) if len(t) >= 2}
            if mp_toks and any(
                len(mp_toks & c_set) / float(len(mp_toks)) >= 0.78
                for c_set in credited_alt_tok_sets
            ):
                continue
            if mp_toks and not mp_str.startswith("[") and any(
                c_set and len(mp_toks & c_set) / float(len(mp_toks)) >= 0.50
                for c_set in coded_mp_tok_sets
            ):
                continue
            missing_points.append(mp_str[:110])
    missing_points = unique_list(missing_points)[:8]

    confidence = _safe_float(raw_row.get("confidence"), 0.85)
    confidence = max(0.05, min(0.99, confidence))
    if unverified_quotes:
        confidence = max(0.25, round(confidence - 0.18, 2))
        warnings.append(f"Q{q_num}: {unverified_quotes} quoted snippet(s) could not be verified verbatim against OCR text.")

    review_reasons: list[str] = []
    if confidence < 0.76:
        review_reasons.append(f"Low confidence ({confidence:.2f})")
    if unverified_quotes:
        review_reasons.append("Unverified evidence quote")
    if ecf_applied:
        review_reasons.append("Error Carried Forward (ECF) applied")
    if contradiction_detected:
        review_reasons.append("Contradiction / Reject-term check triggered")
    if mod_note and "adjusted" in mod_note.lower():
        review_reasons.append("Moderator adjusted score")
    if raw_row.get("_flatFallbackLedger"):
        review_reasons.append("flat_fallback_ledger")
    is_symbolic_math_item = (
        item.commandWord == "Calculate / Derive"
        or any(bool(re.match(r"^(?:D*M|A|B)\d", str(pt.markCode or "").strip(), re.I)) for pt in ledger)
        or bool(
            re.search(
                r"(?:\\frac|\\int|\\sqrt|\\theta|\\pi|\\sum|dy/dx|d\^?[23]y|\^[0-9a-zA-Z]|[√∑∫±≤≥≠]|f'\(x\)|det\s+[A-Z])",
                f"{item.criteria} {combined_question_stem}",
            )
        )
        or (
            marks > 0
            and not unverified_quotes
            and all((pt.quoteVerified or bool(str(pt.verbatimQuote or "").strip())) for pt in ledger if pt.awardedMarks > 0)
        )
    )
    if not is_symbolic_math_item and verifier_item is not None and abs(marks - verifier_item.marks) >= max(2.0, max_q * 0.65):
        review_reasons.append(f"Large delta vs lexical pre-check ({verifier_item.marks:g}/{max_q:g})")
    if marks < max_q and precheck.get("crossPartMathConsistency"):
        review_reasons.append("OCR digit near-miss / cross-part consistency check")

    # Stage 4: Freeze the ledger FIRST, then synchronize reasoning & studentComment so prose NEVER contradicts marks!
    ledger_changed_after_llm = (
        bool(backfilled_ids)
        or abs(raw_marks - marks) > 1e-6
        or any(abs(raw_awarded_before_post.get(pt.pointId, pt.awardedMarks) - pt.awardedMarks) > 1e-6 for pt in ledger)
        or any(bool(pt.dependencyNote) for pt in ledger)
    )
    for pt_item in ledger:
        if pt_item.awardedMarks < pt_item.maxMarks - 1e-6:
            lost_src = (pt_item.dependencyNote or "").strip() or re.sub(
                r"(?is)^.*?\[Revoked\s*:\s*([^\]]*)\]?.*$", r"\1", pt_item.rationale or ""
            ).strip()
            if not lost_src:
                lost_src = "Not seen in the script."
            lost_src = clean_point_snippet_for_prose(lost_src, max_chars=160)
            lost_txt = compact_explanation_text(lost_src, max_words=26, max_cjk_chars=40, max_sentences=1)
            lost_txt = re.sub(r"\s*\[[^\]]*$", "", lost_txt).rstrip(" ,;:…")
            pt_item.rationale = lost_txt if len(lost_txt) > 2 else "Not seen in the script."
        elif pt_item.rationale:
            pt_item.rationale = compact_explanation_text(
                pt_item.rationale,
                max_words=14,
                max_cjk_chars=26,
                max_sentences=1,
            )
    reasoning, student_comment = synchronize_prose_with_frozen_ledger(
        raw_reasoning=str(raw_row.get("reasoning") or "").strip(),
        raw_student_comment=str(raw_row.get("studentComment") or "").strip(),
        ledger=ledger,
        marks=marks,
        max_q=max_q,
        ledger_changed=ledger_changed_after_llm,
        contradiction_note=contradiction_note,
        ecf_note=ecf_note,
    )

    resolved_scanned_display = _resolve_display_scanned_answer(
        mapped_evidence_text=mapped_evidence_text,
        raw_row=raw_row,
        has_mm_page=has_mm_page,
        combined_question_stem=combined_question_stem,
        crossed_out_snippets=crossed_out_snippets,
    )
    return (
        BreakdownItem(
            questionNumber=q_num,
            marks=marks,
            maxQuestionMarks=max_q,
            reasoning=reasoning,
            scannedAnswer=resolved_scanned_display,
            confidence=round(confidence, 2),
            evidence=evidence_list,
            missingPoints=missing_points,
            studentComment=student_comment,
            retrievedRules=list(context.get("retrievedRules") or []),
            pointLedger=ledger,
            commandWordCheck=cmd_check,
            unitAndSigFigCheck=unit_check,
            contradictionDetected=contradiction_detected,
            contradictionNote=contradiction_note,
            ecfApplied=ecf_applied,
            ecfNote=ecf_note,
            moderatorNote=mod_note,
            reviewFlag=bool(review_reasons),
            reviewReasons=review_reasons,
            sympyVerified=sympy_verified,
            sympyNote="; ".join(dict.fromkeys(sympy_notes))[:280],
            graphCvVerified=graph_cv_verified,
            graphCvNote=graph_cv_note[:280],
            verificationBadges=badges,
        ),
        warnings,
    )


def evaluate_marking_confidence_and_revision(
    *,
    breakdown: Iterable[BreakdownItem | dict[str, Any]],
    warnings: Iterable[str] = (),
    engine: str = "",
    audit: Optional[dict[str, Any]] = None,
    moderation_summary: Optional[dict[str, Any]] = None,
    language: str = "en",
) -> dict[str, Any]:
    """
    Compute mark-weighted `overallConfidence`, `confidenceLevel` ('high' | 'moderate' | 'low'),
    `definitelyNeedsHumanRevision`, and actionable `humanRevisionWarnings` separating genuine
    marking/OCR/grounding uncertainties from benign boilerplate-filter notices.
    """
    rows = list(breakdown or [])
    weighted_sum = 0.0
    weight_total = 0.0
    flagged_questions: list[str] = []
    question_warnings: list[str] = []
    mod_info = moderation_summary or ((audit or {}).get("moderationSummary") if isinstance(audit, dict) else None) or {}
    mod_adjusted_set = {str(q) for q in (mod_info.get("adjustedQuestions") or []) if str(q).strip()}

    for r in rows:
        teacher_verified = False
        if isinstance(r, BreakdownItem):
            q_num = str(r.questionNumber)
            marks = float(r.marks)
            max_q = max(0.5, float(r.maxQuestionMarks or 1.0))
            conf = float(r.confidence or 0.0)
            rev_flag = bool(r.reviewFlag)
            rev_reasons = list(r.reviewReasons or [])
            contra_flag = bool(r.contradictionDetected)
            contra_note = str(r.contradictionNote or "").strip()
            ecf_flag = bool(r.ecfApplied)
            mod_note = str(r.moderatorNote or "").strip()
            teacher_verified = bool(getattr(r, "teacherOverride", False))
            unverified_pts = [
                p for p in (r.pointLedger or [])
                if float(p.awardedMarks or 0.0) > 0 and p.verbatimQuote and not bool(p.quoteVerified)
            ]
        else:
            q_num = str(r.get("questionNumber") or "")
            marks = _safe_float(r.get("marks"), 0.0)
            max_q = max(0.5, _safe_float(r.get("maxQuestionMarks"), 1.0))
            conf = _safe_float(r.get("confidence"), 0.85)
            rev_flag = bool(r.get("reviewFlag", False))
            rev_reasons = [str(x) for x in (r.get("reviewReasons") or []) if str(x).strip()]
            contra_flag = bool(r.get("contradictionDetected", False))
            contra_note = str(r.get("contradictionNote") or "").strip()
            ecf_flag = bool(r.get("ecfApplied", False))
            mod_note = str(r.get("moderatorNote") or "").strip()
            teacher_verified = bool(r.get("teacherOverride", False))
            unverified_pts = [
                p for p in (r.get("pointLedger") or [])
                if isinstance(p, dict)
                and _safe_float(p.get("awardedMarks"), 0.0) > 0
                and str(p.get("verbatimQuote") or "").strip()
                and p.get("quoteVerified") is False
            ]

        conf_clamped = 0.99 if teacher_verified else max(0.05, min(0.99, conf if conf > 0 else 0.85))
        weighted_sum += conf_clamped * max_q
        weight_total += max_q

        has_signal = False if teacher_verified else bool(
            rev_flag
            or conf_clamped < 0.76
            or contra_flag
            or ecf_flag
            or len(unverified_pts) > 0
            or q_num in mod_adjusted_set
        )
        if has_signal:
            flagged_questions.append(q_num)
            conf_pct = round(conf_clamped * 100)
            reasons_list = list(rev_reasons)
            if conf_clamped < 0.76 and not any("confidence" in x.lower() or "置信度" in x for x in reasons_list):
                reasons_list.append(
                    f"低置信度 ({conf_pct}%)" if language == "zh" else f"low marking confidence ({conf_pct}%)"
                )
            if (contra_flag or contra_note) and not any("contradict" in x.lower() or "矛盾" in x for x in reasons_list):
                reasons_list.append(
                    contra_note or ("检测到前后矛盾作答" if language == "zh" else "contradictory statements detected")
                )
            if ecf_flag and not any("ecf" in x.lower() or "误差传递" in x for x in reasons_list):
                reasons_list.append("应用了误差传递 (ECF)" if language == "zh" else "Error Carried Forward (ECF) applied")
            if unverified_pts and not any("quote" in x.lower() or "引文" in x for x in reasons_list):
                reasons_list.append(
                    "得分点引文未在原卷完全核验" if language == "zh" else "unverified script quote on credited mark"
                )
            if (q_num in mod_adjusted_set or (mod_note and "adjusted" in mod_note.lower())) and not any(
                "moderator" in x.lower() or "二审" in x for x in reasons_list
            ):
                reasons_list.append(
                    mod_note or ("二审复核调整了分值" if language == "zh" else "Moderator Pass 2 adjusted question score")
                )
            reason_txt = "; ".join(reasons_list) or (
                "建议人工核对原卷字迹与采分点" if language == "zh" else "flagged for human verification"
            )
            if language == "zh":
                question_warnings.append(f"Q{q_num}（得分 {marks:g}/{max_q:g}，置信度 {conf_pct}%）：{reason_txt}")
            else:
                question_warnings.append(f"Q{q_num} ({marks:g}/{max_q:g}, {conf_pct}% confidence): {reason_txt}")

    if weight_total > 0:
        overall_conf = round(weighted_sum / weight_total, 2)
    elif isinstance(audit, dict) and audit.get("meanConfidence") is not None:
        overall_conf = round(_safe_float(audit.get("meanConfidence"), 0.85), 2)
    else:
        overall_conf = 0.85

    eng_low = str(engine or "").lower()
    is_rule_only = (
        eng_low in {"rule-based", "deterministic-rubric-precheck-v3"}
        or ("rule" in eng_low and "precision" not in eng_low)
    )
    if is_rule_only:
        overall_conf = min(overall_conf, 0.65)

    actionable_paper_warnings: list[str] = []
    for w in (warnings or []):
        w_str = str(w or "").strip()
        if not w_str or _BENIGN_PIPELINE_WARNING_RE.match(w_str):
            continue
        actionable_paper_warnings.append(w_str)

    definitely_needs_revision = bool(
        is_rule_only
        or overall_conf < 0.78
        or len(flagged_questions) > 0
        or len(actionable_paper_warnings) > 0
    )

    if is_rule_only or overall_conf < 0.70 or (definitely_needs_revision and overall_conf < 0.80):
        conf_level: Literal["high", "moderate", "low"] = "low"
    elif overall_conf < 0.85 or definitely_needs_revision:
        conf_level = "moderate"
    else:
        conf_level = "high"

    revision_warnings: list[str] = []
    if is_rule_only:
        revision_warnings.append(
            "当前结果由本地规则引擎估算（未完成高精度 AI 阅卷），必须进行人工复核。"
            if language == "zh"
            else "Graded by heuristic rule fallback without AI precision verification — mandatory human revision required."
        )
    if overall_conf < 0.78 and not is_rule_only:
        pct_all = round(overall_conf * 100)
        revision_warnings.append(
            f"整卷平均判分置信度较低（{pct_all}%），请重点人工复核字迹模糊或存在争议的题目。"
            if language == "zh"
            else f"Overall marking confidence is {pct_all}% (below 78% threshold) — human revision is strongly required."
        )
    revision_warnings.extend(question_warnings)
    for pw in actionable_paper_warnings:
        if pw not in revision_warnings:
            revision_warnings.append(pw)

    return {
        "overallConfidence": overall_conf,
        "confidenceLevel": conf_level,
        "definitelyNeedsHumanRevision": definitely_needs_revision,
        "humanRevisionWarnings": unique_list(revision_warnings)[:16],
        "flaggedQuestions": unique_list(flagged_questions),
    }


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        f = float(value)
        return default if math.isnan(f) else f
    except (TypeError, ValueError):
        return default
