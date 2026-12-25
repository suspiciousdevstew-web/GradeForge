# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import re
import time
from typing import Any, Callable, Optional

from .api_config import resolve_provider_profile
from .gen_json_repair import _invoke_json_with_repair, _payload_rows
from .gen_prompts import (
    _run_senior_moderator_pass,
    _select_moderation_candidates,
    build_local_vlm_lean_grading_prompt,
    build_precision_grading_prompt,
)
from .gen_reorg_and_batches import prepare_high_dpi_roi_crop
from .logging_utils import log
from .math_units import extract_subpart_algebraic_bindings
from .precision import (
    finalize_question_breakdown_item,
    normalize_question_key,
    verifier_row,
)
from .schemas import BreakdownItem, MarkingResult, PrecisionOptions
from .telemetry import extract_token_counts
from .utils import emit_progress


def _probe_image_max_side(img_bytes: bytes) -> int:
    if not img_bytes:
        return 0
    try:
        from PIL import Image

        with Image.open(io.BytesIO(img_bytes)) as im:
            w, h = im.size
            return max(int(w), int(h))
    except Exception:
        return 0


def _locate_high_res_roi_for_question(
    ctx: dict[str, Any],
    *,
    pages_meta: list[dict[str, Any]],
    routed_pages_by_q: Optional[dict[str, list[int]]] = None,
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]] = None,
    min_source_side: int = 1300,
) -> Optional[bytes]:
    """Return an 1800px high-DPI ROI JPEG if the underlying script source is high resolution (>=1300px)."""
    q_key = normalize_question_key(ctx.get("questionNumber"))
    zc = (zone_crops_by_q or {}).get(q_key)
    if zc:
        raw_c = zc.get("rawCropPngBytes") or zc.get("cropBytes") or zc.get("cropPngBytes")
        p_no = int(zc.get("page") or 1)
        src_pg = next(
            (m for m in pages_meta if int(m.get("globalIndex") or m.get("pageNumber") or 0) == p_no),
            None,
        )
        pg_bytes = (src_pg.get("rawPngBytes") or src_pg.get("pngBytes")) if src_pg else b""
        src_max = max(_probe_image_max_side(raw_c or b""), _probe_image_max_side(pg_bytes or b""))
        if src_max >= min_source_side:
            y_band = None
            if zc.get("y_start") is not None and zc.get("y_end") is not None and pg_bytes:
                y_band = (float(zc["y_start"]), float(zc["y_end"]))
                return prepare_high_dpi_roi_crop(pg_bytes, y_band=y_band, max_side=1800, quality=84)
            if raw_c:
                return prepare_high_dpi_roi_crop(raw_c, max_side=1800, quality=84)

    cand_pages: list[int] = []
    if routed_pages_by_q:
        routed_norm = {normalize_question_key(k): v for k, v in routed_pages_by_q.items()}
        cand_pages.extend(routed_norm.get(q_key) or [])
    by_num = {int(m.get("globalIndex") or m.get("pageNumber") or (i + 1)): m for i, m in enumerate(pages_meta)}
    for p_id in cand_pages:
        pm = by_num.get(p_id)
        if not pm:
            continue
        raw_pg = pm.get("rawPngBytes") or pm.get("pngBytes") or b""
        if _probe_image_max_side(raw_pg) >= min_source_side:
            return prepare_high_dpi_roi_crop(raw_pg, max_side=1800, quality=84)

    main_grp = str(ctx.get("mainQuestionGroup") or "").strip()
    active_pages = [
        pm for pm in pages_meta
        if not pm.get("isBlankContinuation") and not pm.get("isCoverPage")
    ]
    for pm in active_pages:
        p_lock = str(pm.get("continuedQuestion") or pm.get("explicitMainQuestion") or pm.get("inferredMainQuestion") or "")
        if main_grp and p_lock == main_grp:
            raw_pg = pm.get("rawPngBytes") or pm.get("pngBytes") or b""
            if _probe_image_max_side(raw_pg) >= min_source_side:
                return prepare_high_dpi_roi_crop(raw_pg, max_side=1800, quality=84)
    if len(active_pages) == 1:
        raw_pg = active_pages[0].get("rawPngBytes") or active_pages[0].get("pngBytes") or b""
        if _probe_image_max_side(raw_pg) >= min_source_side:
            return prepare_high_dpi_roi_crop(raw_pg, max_side=1800, quality=84)
    return None


def annotate_contexts_with_checkmark_signals(
    question_contexts: list[dict[str, Any]],
    *,
    pages_meta: Optional[list[dict[str, Any]]],
    routed_pages_by_q: Optional[dict[str, list[int]]] = None,
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]] = None,
) -> int:
    """Propagate CheckmarkNet-v3 detected monochrome teacher checkmarks (✓) into deterministicSignals."""
    if not pages_meta:
        return 0
    by_num: dict[int, dict[str, Any]] = {
        int(m.get("globalIndex") or m.get("pageNumber") or (i + 1)): m for i, m in enumerate(pages_meta)
    }
    routed_norm = {normalize_question_key(k): list(v or []) for k, v in (routed_pages_by_q or {}).items()}
    annotated = 0
    for ctx in question_contexts:
        q_key = normalize_question_key(ctx.get("questionNumber"))
        zc = (zone_crops_by_q or {}).get(q_key)
        cand_pages: list[int] = []
        y_band: Optional[tuple[float, float]] = None
        if zc:
            p_no = int(zc.get("page") or 0)
            if p_no > 0:
                cand_pages.append(p_no)
            if zc.get("y_start") is not None and zc.get("y_end") is not None:
                y_band = (max(0.0, float(zc["y_start"]) - 0.04), min(1.0, float(zc["y_end"]) + 0.04))
            for cp in zc.get("continuationPageNumbers") or []:
                if int(cp) > 0 and int(cp) not in cand_pages:
                    cand_pages.append(int(cp))
        for rp in routed_norm.get(q_key) or []:
            if int(rp) > 0 and int(rp) not in cand_pages:
                cand_pages.append(int(rp))
        if not cand_pages:
            main_grp = str(ctx.get("mainQuestionGroup") or "").strip()
            for p_id, pm in by_num.items():
                p_lock = str(pm.get("continuedQuestion") or pm.get("explicitMainQuestion") or pm.get("inferredMainQuestion") or "")
                if main_grp and p_lock == main_grp:
                    cand_pages.append(p_id)

        hit = False
        for p_id in cand_pages:
            pm = by_num.get(p_id)
            if not pm:
                continue
            boxes = pm.get("teacherCheckmarkBoxes") or []
            if not boxes:
                continue
            if y_band is None or (zc is not None and p_id != int(zc.get("page") or 0)):
                hit = True
                break
            for b in boxes:
                if isinstance(b, (list, tuple)) and len(b) >= 4:
                    by0, by1 = float(b[1]), float(b[3])
                    if by1 >= y_band[0] and by0 <= y_band[1]:
                        hit = True
                        break
            if hit:
                break
        if hit:
            sigs = ctx.setdefault("deterministicSignals", {})
            sigs["teacherCheckmarksDetected"] = (
                "Sweeping diagonal stroke(s) in this zone were verified by CheckmarkNet-v3 as teacher grading "
                "checkmarks (✓) or diagram lines — NOT student cross-outs. Credit underlying uncrossed equations normally."
            )
            annotated += 1
    return annotated


_BLANK_OR_MISROUTED_RE = re.compile(
    r"\bno\s+(?:readable\s+)?(?:student\s+)?(?:work(?:ing)?|answer|response|calculation|method|attempt)\b"
    r"|\bno\s+q?\d+[a-z()]*\s+work(?:ing)?\b"
    r"|\bnot\s+seen\s+in\s+the\s+script\b"
    r"|\bsupplied\s+(?:lines?|working)\s+(?:belong|is\s+labelled|is\s+labeled)\b"
    r"|\brouted\s+working\s+contains\s+only\b"
    r"|\b(?:belongs?\s+to|answers?\s+(?:part\s+|q)?\d|label(?:led|ed)\s+(?:as|for)?\s*[\"'“]?\(?[0-9a-h])\b"
    r"|\b(?:all\s+(?:visible|energy|substantial)\b.*|work(?:ing)?\s+(?:was|is)\s+|apparent\s+.*is\s+)(?:crossed[\s-]out|struck[\s-]through|scribbled[\s-]out)\b",
    re.IGNORECASE,
)
_CROSSOUT_PARTIAL_RE = re.compile(r"\b(?:crossed[\s-]out|struck[\s-]through|scribbled[\s-]out)\b", re.IGNORECASE)


def _is_blank_or_misrouted_recovery_candidate(
    row: BreakdownItem,
    ctx: dict[str, Any],
    *,
    has_multipage_candidates: bool = False,
) -> bool:
    sigs = ctx.get("deterministicSignals") or {}
    if bool(sigs.get("vectorZeroStudentInk")):
        return False
    reas_low = str(row.reasoning or "").lower()
    if row.marks <= 1e-6 and (
        "blank_after_filter_needs_visual_check" in (row.reviewReasons or [])
        or bool(_BLANK_OR_MISROUTED_RE.search(reas_low))
    ):
        return True
    if (
        0.0 < row.marks <= 1.0
        and row.maxQuestionMarks >= 3.0
        and has_multipage_candidates
        and bool(_CROSSOUT_PARTIAL_RE.search(reas_low))
    ):
        return True
    return False


def _recrop_priority(row: BreakdownItem, ctx: dict[str, Any]) -> float:
    sigs = ctx.get("deterministicSignals") or {}
    if sigs.get("vectorZeroStudentInk"):
        return 0.0
    if _is_blank_or_misrouted_recovery_candidate(row, ctx):
        return 6.5
    if sigs.get("answerIsBlank"):
        return 0.0
    if row.marks >= row.maxQuestionMarks - 1e-6:
        return 0.0
    score = 0.0
    if sigs.get("crossPartMathConsistency"):
        score += 4.5
    if row.confidence < 0.78:
        score += 3.5
    if any("unverified" in str(r).lower() for r in (row.reviewReasons or [])):
        score += 2.5
    if "diagnostic check:" in str(row.sympyNote or "").lower():
        score += 2.0
    return score


def _collect_recovery_pages_for_question(
    ctx: dict[str, Any],
    *,
    pages_meta: list[dict[str, Any]],
    routed_pages_by_q: Optional[dict[str, list[int]]] = None,
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]] = None,
    question_contexts: Optional[list[dict[str, Any]]] = None,
    max_pages: int = 3,
) -> list[bytes]:
    """Collect up to 3 crisp full-page images (owning page, sibling-routed, compiled Item headers & overflow sheets)."""
    active_pages = [pm for pm in pages_meta if not pm.get("isBlankContinuation") and not pm.get("isCoverPage")]
    if not active_pages:
        return []
    main_grp = str(ctx.get("mainQuestionGroup") or "").strip()
    q_key = normalize_question_key(ctx.get("questionNumber"))
    page_num_to_idx = {
        int(pm.get("globalIndex") or pm.get("pageNumber") or (i + 1)): i for i, pm in enumerate(active_pages)
    }
    matched_idx: list[int] = []

    # 1. Prioritize the full un-cropped owning page (and continuation pages) from zone_crops_by_q
    zc = (zone_crops_by_q or {}).get(q_key)
    if zc:
        p_no = int(zc.get("page") or 0)
        if p_no in page_num_to_idx:
            matched_idx.append(page_num_to_idx[p_no])
        for cp in zc.get("continuationPageNumbers") or []:
            if int(cp) in page_num_to_idx:
                matched_idx.append(page_num_to_idx[int(cp)])

    # 2. Match explicit / continued / inferred question locks & compiled-homework Item/第N题 or restart headers
    hdr_item_re = re.compile(rf"(?i)(?:\bitem\s*0?{re.escape(main_grp)}\b|第\s*0?{re.escape(main_grp)}\s*题)") if main_grp else None
    hdr_restart_re = (
        re.compile(rf"(?m)^\s*(?:q(?:uestion)?\s*)?{re.escape(main_grp)}\s*(?:[):.]|\([a-d]\))", re.IGNORECASE)
        if main_grp and main_grp.isdigit()
        else None
    )
    for idx_pm, pm in enumerate(active_pages):
        p_lock = str(
            pm.get("continuedQuestion")
            or pm.get("explicitMainQuestion")
            or pm.get("inferredMainQuestion")
            or pm.get("inferredContinuationQuestion")
            or ""
        )
        if main_grp and p_lock == main_grp:
            matched_idx.append(idx_pm)
            continue
        p_txt = str(pm.get("pageText") or "")
        if p_txt and ((hdr_item_re and hdr_item_re.search(p_txt)) or (hdr_restart_re and hdr_restart_re.search(p_txt))):
            matched_idx.append(idx_pm)

    routed_norm = {normalize_question_key(k): v for k, v in (routed_pages_by_q or {}).items()}
    if routed_norm:
        r_nums = set(routed_norm.get(q_key) or [])
        if not r_nums and main_grp and question_contexts:
            # Sibling fallback: reuse pages routed to ANY sub-part sharing the same mainQuestionGroup!
            for sib in question_contexts:
                if str(sib.get("mainQuestionGroup") or "").strip() == main_grp:
                    r_nums.update(routed_norm.get(normalize_question_key(sib.get("questionNumber"))) or [])
        for r_no in sorted(r_nums):
            if r_no in page_num_to_idx:
                matched_idx.append(page_num_to_idx[r_no])

    # Include the immediately following page if unheaded continuation or overflow
    matched_idx = list(dict.fromkeys(matched_idx))
    if matched_idx:
        last_i = matched_idx[-1]
        if last_i + 1 < len(active_pages) and (last_i + 1) not in matched_idx:
            nxt = active_pages[last_i + 1]
            if (nxt.get("explicitMainQuestion") is None and nxt.get("inferredMainQuestion") is None) or len(matched_idx) == 1:
                matched_idx.append(last_i + 1)
    matched_idx = list(dict.fromkeys(matched_idx))
    out: list[bytes] = []
    for idx_pm in matched_idx[:max_pages]:
        raw_pg = active_pages[idx_pm].get("rawPngBytes") or active_pages[idx_pm].get("pngBytes") or b""
        if raw_pg:
            out.append(prepare_high_dpi_roi_crop(raw_pg, max_side=1800, quality=84))
    return out


def run_targeted_high_dpi_recrop_pass(
    *,
    breakdown: list[BreakdownItem],
    question_contexts: list[dict[str, Any]],
    pages_meta: list[dict[str, Any]],
    routed_pages_by_q: Optional[dict[str, list[int]]],
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]],
    subject: str,
    max_marks: float,
    question_paper_text: str,
    marker_specs_text: str,
    manual_context: str,
    report_language: str,
    precision: PrecisionOptions,
    raw_student_text: str,
    verifier_result: MarkingResult,
    parent_show_that_penalized: set[str],
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    is_local_vlm: bool,
    compact_mode: bool,
    max_recrops: int = 2,
    progress_callback: Optional[Callable[[str], None]] = None,
    label: str = "Chief Examiner",
) -> tuple[list[BreakdownItem], dict[str, Any], list[str], list[dict[str, Any]], float, int]:
    """Pass 1.75 targeted 1800px ROI re-verification for uncertain or margin-digit near-miss sub-questions."""
    summary: dict[str, Any] = {"enabled": bool(getattr(precision, "enableTargetedHighDpiRecrop", True)), "invoked": False, "recroppedQuestions": [], "acceptedQuestions": []}
    if not summary["enabled"] or not pages_meta:
        return breakdown, summary, [], [], 0.0, 0

    ctx_by_q = {normalize_question_key(c.get("questionNumber")): c for c in question_contexts}
    ranked: list[tuple[float, int, BreakdownItem, dict[str, Any], bytes]] = []
    for idx_b, row in enumerate(breakdown):
        ctx = ctx_by_q.get(normalize_question_key(row.questionNumber))
        if not ctx:
            continue
        rec_pages_probe: list[bytes] = []
        is_blank_recovery = _is_blank_or_misrouted_recovery_candidate(row, ctx, has_multipage_candidates=False)
        if not is_blank_recovery and 0.0 < row.marks <= 1.0 and row.maxQuestionMarks >= 3.0 and _CROSSOUT_PARTIAL_RE.search(str(row.reasoning or "")):
            rec_pages_probe = _collect_recovery_pages_for_question(
                ctx,
                pages_meta=pages_meta,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
                question_contexts=question_contexts,
                max_pages=3,
            )
            is_blank_recovery = _is_blank_or_misrouted_recovery_candidate(
                row, ctx, has_multipage_candidates=(len(rec_pages_probe) >= 2)
            )
        prio = 6.5 if is_blank_recovery else _recrop_priority(row, ctx)
        if prio < 2.5:
            continue
        roi_jpeg = None
        if not is_blank_recovery:
            roi_jpeg = _locate_high_res_roi_for_question(
                ctx,
                pages_meta=pages_meta,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
            )
        else:
            rec_pages = rec_pages_probe or _collect_recovery_pages_for_question(
                ctx,
                pages_meta=pages_meta,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
                question_contexts=question_contexts,
                max_pages=3,
            )
            roi_jpeg = rec_pages[0] if rec_pages else None
            if rec_pages:
                ctx = dict(ctx)
                ctx["_recoveryImages"] = rec_pages
                ctx["_isBlankRecovery"] = True
        if roi_jpeg:
            ranked.append((prio, idx_b, row, ctx, roi_jpeg))

    if not ranked:
        return breakdown, summary, [], [], 0.0, 0

    ranked.sort(key=lambda t: (-t[0], -t[2].maxQuestionMarks, t[1]))
    # Separate blank/misrouted recovery slots (up to 8) from ROI re-crop slots (up to max_recrops)
    # so blank recoveries never starve each other or crowd out digit near-miss re-crops!
    blank_items = [t for t in ranked if t[3].get("_isBlankRecovery")][:8]
    roi_items = [t for t in ranked if not t[3].get("_isBlankRecovery")][:max_recrops]
    chosen = [*blank_items, *roi_items]
    out_breakdown = list(breakdown)
    warnings: list[str] = []
    calls: list[dict[str, Any]] = []
    elapsed_total = 0.0
    repairs = 0

    for _prio, idx_b, old_row, ctx, roi_jpeg in chosen:
        q_num = str(old_row.questionNumber)
        is_blank_rec = bool(ctx.get("_isBlankRecovery"))
        emit_progress(progress_callback, f"{label}: High-DPI 1800px {'blank recovery' if is_blank_rec else 'ROI re-verification'} on Q{q_num}...")
        started = time.perf_counter()
        try:
            imgs = list(ctx.get("_recoveryImages") or [roi_jpeg]) if is_blank_rec else [roi_jpeg]
            if is_blank_rec:
                ctx_prompt = dict(ctx)
                ctx_prompt.pop("_recoveryImages", None)
                ctx_prompt.pop("_isBlankRecovery", None)
                ctx_prompt["explicitlyBlankQuestion"] = False
                ctx_prompt["hasActiveContinuationPage"] = True
                ctx_prompt.setdefault("deterministicSignals", {})["answerIsBlank"] = False
                ctx_prompt["studentAnswerEvidence"] = ""
            else:
                ctx_prompt = ctx
            if is_local_vlm:
                prompt = build_local_vlm_lean_grading_prompt(
                    subject=subject,
                    report_language=report_language,
                    precision=precision,
                    question_contexts=[ctx_prompt],
                    prior_subparts=[],
                    has_attached_images=True,
                )
            else:
                prompt = build_precision_grading_prompt(
                    subject=subject,
                    max_marks=max_marks,
                    question_paper_text=question_paper_text,
                    marker_specs_text=marker_specs_text,
                    manual_context=manual_context,
                    report_language=report_language,
                    precision=precision,
                    question_contexts=[ctx_prompt],
                    prior_subparts=[],
                    has_attached_images=True,
                    compact_mode=compact_mode,
                )
            sys_prompt = (
                f"You are GradeForge's Chief Examiner performing FULL-PAGE VISUAL RECOVERY for Q{q_num}. "
                "Ignore prior blank/misrouted OCR routing! Carefully inspect ALL attached full pages across all columns "
                "(left and right), top/bottom margins, and continuation/replacement sheets. A sweeping monochrome teacher "
                "checkmark (✓) drawn diagonally across equations is a grading mark, NOT a student cross-out — credit the "
                "underlying equations normally. A crossed-out attempt on one page/column NEVER invalidates clean uncrossed "
                "replacement working elsewhere. Transcribe verbatim any uncrossed student work for Q" + q_num + " in "
                "studentTranscription (preserving student errors) and grade strictly against the mark scheme. Return JSON only."
                if is_blank_rec
                else (
                    f"You are GradeForge's Chief Examiner reading an 1800px High-DPI close-up crop of Q{q_num}. "
                    "Re-verify every handwritten digit, sign, subscript, and bracket carefully (do NOT auto-correct student errors) and return JSON only."
                )
            )
            payload, repaired, _chars, meta = _invoke_json_with_repair(
                prompt=prompt,
                system_prompt=sys_prompt,
                question_count=1,
                effort=precision.reasoningEffort,
                images=imgs,
                api_caller=api_caller,
            )
            elapsed = time.perf_counter() - started
            elapsed_total += elapsed
            if repaired:
                repairs += 1
            raw_rows = _payload_rows(payload)
            matched_raw = next(
                (r for r in raw_rows if isinstance(r, dict) and normalize_question_key(r.get("questionNumber")) == normalize_question_key(q_num)),
                raw_rows[0] if raw_rows and isinstance(raw_rows[0], dict) else None,
            )
            usage = extract_token_counts((meta or {}).get("usage"))
            summary["invoked"] = True
            summary["recroppedQuestions"].append(q_num)
            calls.append({"pass": "high_dpi_roi_recrop", "questions": [q_num], "status": "ok", "usage": usage, "elapsedSeconds": round(elapsed, 2)})
            if not matched_raw:
                continue
            ctx_finalize = ctx_prompt
            if is_blank_rec:
                rec_tx = str(matched_raw.get("studentTranscription") or matched_raw.get("scannedAnswer") or "").strip()
                rec_quotes = " ; ".join(
                    str(p.get("verbatimQuote") or "").strip()
                    for p in (matched_raw.get("pointLedger") or [])
                    if isinstance(p, dict) and str(p.get("verbatimQuote") or "").strip()
                )
                rec_ev = rec_tx or rec_quotes
                if rec_ev and not re.fullmatch(r"(?i)(?:blank|empty|no\s+work.*|no\s+answer.*|none|n/a)", rec_tx):
                    ctx_finalize = dict(ctx_prompt)
                    ctx_finalize["studentAnswerEvidence"] = rec_ev
                    ctx_finalize["answerSource"] = "multimodal_blank_recovery"
                    old_x = [str(s).strip() for s in (ctx_finalize.get("crossedOutSnippets") or []) if str(s).strip()]
                    if old_x:
                        from .precision_context import verify_quote_grounding
                        from .precision_prose import line_matches_crossed_out

                        ctx_finalize["crossedOutSnippets"] = [
                            xs
                            for xs in old_x
                            if not (verify_quote_grounding(xs, rec_ev) or line_matches_crossed_out(rec_ev, [xs]))
                        ]
            upd, item_warns = finalize_question_breakdown_item(
                raw_row=matched_raw,
                context=ctx_finalize,
                full_student_text=raw_student_text,
                precision=precision,
                verifier_item=verifier_row(q_num, verifier_result),
                parent_show_that_penalized=parent_show_that_penalized,
            )
            has_cross = bool((ctx.get("deterministicSignals") or {}).get("crossPartMathConsistency"))
            accept_upd = (
                (is_blank_rec and bool(str(upd.scannedAnswer or "").strip()) and upd.marks >= old_row.marks - 1e-6)
                or (upd.confidence >= old_row.confidence + 0.02 and not is_blank_rec)
                or (not is_blank_rec and has_cross and upd.confidence >= old_row.confidence - 1e-6 and (upd.sympyVerified or upd.marks > old_row.marks))
            )
            if accept_upd:
                if abs(upd.marks - old_row.marks) > 1e-6:
                    upd.moderatorNote = f"High-DPI ROI 1800px {'blank recovery' if is_blank_rec else 're-crop'} updated {old_row.marks:g} -> {upd.marks:g}."
                out_breakdown[idx_b] = upd
                warnings.extend(item_warns)
                summary["acceptedQuestions"].append(q_num)
        except Exception as exc:
            elapsed_total += time.perf_counter() - started
            log(f"High-DPI ROI re-crop skipped for Q{q_num}: {exc}", "WARNING")
    return out_breakdown, summary, warnings, calls, elapsed_total, repairs


def run_postpass_senior_moderation(
    *,
    breakdown: list[BreakdownItem],
    question_contexts: list[dict[str, Any]],
    subject: str,
    report_language: str,
    precision: PrecisionOptions,
    raw_student_text: str,
    verifier_result: MarkingResult,
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    pages_meta: Optional[list[dict[str, Any]]],
    routed_pages_by_q: Optional[dict[str, list[int]]],
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]],
    is_local_vlm: bool,
    frugal_mod: bool,
    progress_callback: Optional[Callable[[str], None]] = None,
    label: str = "Chief Examiner",
    next_call_index: int = 1,
) -> tuple[list[BreakdownItem], dict[str, Any], list[str], Optional[dict[str, Any]], float]:
    """Run Pass 2 Senior Moderation or uncertainty-gated Micro-Moderation according to PrecisionOptions."""
    micro_mode = str(getattr(precision, "microModerationMode", "off") or "off")
    run_full = bool(precision.enableDoublePassModeration) or micro_mode == "full"
    run_micro = (not run_full) and micro_mode == "auto_uncertain"

    mod_summary: dict[str, Any] = {
        "enabled": bool(run_full or run_micro),
        "mode": "full" if run_full else ("auto_uncertain" if run_micro else "off"),
        "invoked": False,
        "adjustedQuestions": [],
    }
    if is_local_vlm or not (run_full or run_micro):
        return breakdown, mod_summary, [], None, 0.0

    candidates = _select_moderation_candidates(
        breakdown,
        question_contexts,
        verifier_result=verifier_result,
        frugal_mode=frugal_mod,
        micro_only=run_micro,
    )
    if not candidates:
        return breakdown, mod_summary, [], None, 0.0

    emit_progress(
        progress_callback,
        f"{label} [{precision.reasoningEffort}]: Pass 2 {'Micro-Moderator' if run_micro else 'Senior Moderator'} auditing {len(candidates)} question(s)...",
    )
    started = time.perf_counter()
    elapsed = 0.0
    updated_bd = list(breakdown)
    all_mod_warns: list[str] = []
    all_adj: list[str] = []
    total_mod_usage: dict[str, int] = {}
    try:
        # Process up to 2 focused batches of <= 3 candidates so every candidate gets its crisp high-DPI page image(s)!
        chunks = [candidates[i : i + 3] for i in range(0, len(candidates), 3)]
        for ch in chunks:
            updated_bd, mod_meta, mod_warns = _run_senior_moderator_pass(
                breakdown=updated_bd,
                candidates=ch,
                subject=subject,
                report_language=report_language,
                precision=precision,
                full_student_text=raw_student_text,
                verifier_result=verifier_result,
                api_caller=api_caller,
                pages_meta=pages_meta,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
            )
            all_mod_warns.extend(mod_warns)
            all_adj.extend(mod_meta.get("adjustedQuestions") or [])
            u_ch = extract_token_counts(mod_meta.get("usage"))
            for uk in ("inputTokens", "outputTokens", "reasoningTokens", "totalTokens"):
                total_mod_usage[uk] = int(total_mod_usage.get(uk, 0)) + int(u_ch.get(uk, 0) or 0)
        elapsed = time.perf_counter() - started
        mod_meta = {"usage": total_mod_usage, "adjustedQuestions": list(dict.fromkeys(all_adj))}
        mod_warns = all_mod_warns
        if run_micro:
            old_by_q = {normalize_question_key(r.questionNumber): r for r in breakdown}
            safe_bd: list[BreakdownItem] = []
            kept_adjusted: list[str] = []
            for r_new in updated_bd:
                r_old = old_by_q.get(normalize_question_key(r_new.questionNumber))
                if r_old is not None and abs(r_new.marks - r_old.marks) > 1e-6 and r_new.confidence < r_old.confidence - 0.05:
                    safe_bd.append(r_old)
                else:
                    safe_bd.append(r_new)
                    if r_old is not None and abs(r_new.marks - r_old.marks) > 1e-6:
                        kept_adjusted.append(r_new.questionNumber)
            updated_bd = safe_bd
            mod_meta = dict(mod_meta)
            mod_meta["adjustedQuestions"] = kept_adjusted

        usage = extract_token_counts(mod_meta.get("usage"))
        raw_mod_usage = mod_meta.get("usage", {})
        mod_summary = {
            "enabled": True,
            "mode": "auto_uncertain" if run_micro else "full",
            "invoked": True,
            "auditedQuestions": [c["questionNumber"] for c in candidates],
            "adjustedQuestions": mod_meta.get("adjustedQuestions", []),
            "elapsedSeconds": round(elapsed, 2),
            "usage": raw_mod_usage,
        }
        api_call = {
            "pass": "micro_moderator_pass_2" if run_micro else "moderator_pass_2",
            "call": next_call_index,
            "questions": [c["questionNumber"] for c in candidates],
            "status": "ok",
            "usage": usage or raw_mod_usage,
            "elapsedSeconds": round(elapsed, 2),
        }
        return updated_bd, mod_summary, mod_warns, api_call, elapsed
    except Exception as exc:
        log(f"Senior Moderator pass skipped after non-fatal error: {exc}", "WARNING")
        mod_summary["error"] = str(exc)
        return breakdown, mod_summary, [], None, 0.0


def run_deepseek_text_escalation_pass(
    *,
    breakdown: list[BreakdownItem],
    question_contexts: list[dict[str, Any]],
    precision: PrecisionOptions,
    raw_student_text: str,
    verifier_result: MarkingResult,
    parent_show_that_penalized: set[str],
    orig_api_caller: Callable[..., tuple[str, dict[str, Any]]],
    is_local_vlm: bool,
    next_call_index: int = 1,
) -> tuple[list[BreakdownItem], dict[str, Any], list[str], Optional[dict[str, Any]], float]:
    """Optional DeepSeek text escalation for low-confidence or >=5-mark local VLM proof items."""
    import json
    import re
    from .gen_json_repair import parse_json_object

    summary: dict[str, Any] = {
        "mode": getattr(precision, "hybridEscalationMode", "offline_only"),
        "invoked": False,
        "escalatedQuestions": [],
    }
    if summary["mode"] != "deepseek_text_escalation" or not is_local_vlm:
        return breakdown, summary, [], None, 0.0
    ds_prof = resolve_provider_profile("deepseek")
    if not ds_prof.get("apiKey"):
        return breakdown, summary, [], None, 0.0

    ctx_lookup = {normalize_question_key(c["questionNumber"]): c for c in question_contexts}
    esc_targets: list[tuple[int, BreakdownItem, dict[str, Any]]] = []
    for idx_b, row in enumerate(breakdown):
        ctx_b = ctx_lookup.get(normalize_question_key(row.questionNumber))
        if not ctx_b or not (row.scannedAnswer or row.marks > 0):
            continue
        is_heavy_proof = row.maxQuestionMarks >= 5.0 and bool(
            re.search(r"(?i)\b(?:prove|show\s+that|induction|derive|differential)\b", f"{ctx_b.get('questionStem','')} {ctx_b.get('criteria','')}")
        )
        if row.confidence < 0.78 or is_heavy_proof:
            esc_targets.append((idx_b, row, ctx_b))

    if not esc_targets:
        return breakdown, summary, [], None, 0.0

    started = time.perf_counter()
    try:
        esc_items_payload = [
            {
                "questionNumber": r.questionNumber,
                "maxQuestionMarks": r.maxQuestionMarks,
                "localVlmTranscript": r.scannedAnswer,
                "localVlmMarks": r.marks,
                "localVlmConfidence": r.confidence,
                "sympyNote": r.sympyNote,
                "graphCvNote": r.graphCvNote,
                "markSchemeCriteria": c.get("criteria", ""),
            }
            for _, r, c in esc_targets[:4]
        ]
        esc_prompt = (
            "Review ONLY using the supplied local VLM transcript, SymPy/OpenCV diagnostics, and Mark Scheme (zero images). "
            "Return JSON object with key 'breakdown' containing verified items.\n\n"
            + json.dumps(esc_items_payload, ensure_ascii=False)
        )
        esc_raw, esc_meta = orig_api_caller(
            esc_prompt,
            system_prompt="You are a DeepSeek Mathematical Proof Escalation Auditor. Output valid JSON only.",
            max_tokens=3000,
            expect_json=True,
            reasoning_effort_override="high",
            images=None,
            config_override={
                "provider": "deepseek",
                "model": ds_prof["model"],
                "apiKey": ds_prof["apiKey"],
                "baseUrl": ds_prof["baseUrl"],
                "wireApi": ds_prof["wireApi"],
                "disableFailover": True,
            },
        )
        elapsed = time.perf_counter() - started
        esc_usage = extract_token_counts((esc_meta or {}).get("usage"))
        esc_rows = _payload_rows(parse_json_object(esc_raw))
        out_bd = list(breakdown)
        warns: list[str] = []
        if esc_rows:
            esc_by_q = {
                normalize_question_key(er.get("questionNumber")): er
                for er in esc_rows
                if isinstance(er, dict) and er.get("questionNumber") is not None
            }
            for idx_b, old_row, ctx_b in esc_targets[:4]:
                er = esc_by_q.get(normalize_question_key(old_row.questionNumber))
                if not er:
                    continue
                upd, esc_warns = finalize_question_breakdown_item(
                    raw_row=er,
                    context=ctx_b,
                    full_student_text=raw_student_text,
                    precision=precision,
                    verifier_item=verifier_row(old_row.questionNumber, verifier_result),
                    parent_show_that_penalized=parent_show_that_penalized,
                )
                upd.moderatorNote = f"Escalated via DeepSeek text reasoning ({ds_prof['model']}): {old_row.marks:g} -> {upd.marks:g}."
                out_bd[idx_b] = upd
                warns.extend(esc_warns)
                summary["escalatedQuestions"].append(old_row.questionNumber)
            summary["invoked"] = bool(summary["escalatedQuestions"])
            summary["model"] = f"deepseek:{ds_prof['model']}"
        api_call = {
            "pass": "deepseek_text_escalation",
            "call": next_call_index,
            "questions": [r.questionNumber for _, r, _ in esc_targets[:4]],
            "status": "ok",
            "usage": esc_usage,
            "elapsedSeconds": round(elapsed, 2),
        }
        return out_bd, summary, warns, api_call, elapsed
    except Exception as esc_exc:
        log(f"DeepSeek text escalation skipped: {esc_exc}", "WARNING")
        summary["error"] = str(esc_exc)
        return breakdown, summary, [], None, 0.0


def apply_sibling_symbolic_ft_reconciliation(
    *,
    breakdown: list[BreakdownItem],
    question_contexts: list[dict[str, Any]],
    precision: PrecisionOptions,
    raw_student_text: str,
    verifier_result: MarkingResult,
    parent_show_that_penalized: Optional[set[str]] = None,
) -> tuple[list[BreakdownItem], list[str], list[str]]:
    """
    Propagate deviant algebraic parameter bindings across sibling sub-parts of the same main question
    and re-finalize any 0-mark FT-eligible points deterministically (0 API calls).
    """
    if not getattr(precision, "allowErrorCarriedForward", True) or not getattr(precision, "enableSympyVerification", True):
        return breakdown, [], []

    ctx_by_q = {normalize_question_key(c.get("questionNumber")): c for c in question_contexts}
    by_group_idxs: dict[str, list[int]] = {}
    for idx, row in enumerate(breakdown):
        ctx = ctx_by_q.get(normalize_question_key(row.questionNumber))
        if not ctx:
            continue
        grp = str(ctx.get("mainQuestionGroup") or "").strip()
        if grp:
            by_group_idxs.setdefault(grp, []).append(idx)

    out_bd = list(breakdown)
    promoted_qs: list[str] = []
    warns: list[str] = []

    for _grp, idxs in by_group_idxs.items():
        if len(idxs) < 2:
            continue
        agg_student: dict[str, str] = {}
        agg_scheme: dict[str, str] = {}
        upstream_had_error = False
        for pos, b_idx in enumerate(idxs):
            row = out_bd[b_idx]
            ctx = ctx_by_q.get(normalize_question_key(row.questionNumber))
            if not ctx:
                continue
            if pos > 0 and agg_student and upstream_had_error:
                has_ft_zero = any(
                    float(pt.awardedMarks or 0.0) <= 0.0
                    and (
                        str(pt.markCode or "").upper().endswith("FT")
                        or "follow through" in str(pt.requirement or "").lower()
                        or bool(((ctx.get("scoringMeta") or {}).get("pointFlags") or {}).get(pt.pointId, {}).get("ft"))
                    )
                    for pt in (row.pointLedger or [])
                )
                if has_ft_zero:
                    ctx_ft = dict(ctx)
                    ctx_ft["upstreamAlgebraicBindings"] = {"student": dict(agg_student), "scheme": dict(agg_scheme)}
                    raw_row = {
                        "questionNumber": row.questionNumber,
                        "marks": row.marks,
                        "confidence": row.confidence,
                        "studentTranscription": row.scannedAnswer,
                        "pointLedger": [pt.model_dump() for pt in (row.pointLedger or [])],
                        "reasoning": row.reasoning,
                        "studentComment": row.studentComment,
                        "ecfApplied": row.ecfApplied,
                        "ecfNote": row.ecfNote,
                    }
                    re_row, re_warns = finalize_question_breakdown_item(
                        raw_row=raw_row,
                        context=ctx_ft,
                        full_student_text=raw_student_text,
                        precision=precision,
                        verifier_item=verifier_row(row.questionNumber, verifier_result),
                        parent_show_that_penalized=parent_show_that_penalized,
                    )
                    if re_row.marks > row.marks + 1e-6:
                        re_row.ecfApplied = True
                        if not re_row.ecfNote:
                            re_row.ecfNote = f"Symbolic follow-through credited from sibling error in Q{_grp}."
                        out_bd[b_idx] = re_row
                        promoted_qs.append(row.questionNumber)
                        warns.extend(re_warns)

            # Accumulate this sub-part's final student & scheme bindings for downstream siblings
            ans_src = str(row.scannedAnswer or ctx.get("studentAnswerEvidence") or "")
            agg_student.update(extract_subpart_algebraic_bindings(ans_src))
            agg_scheme.update(extract_subpart_algebraic_bindings(str(ctx.get("criteria") or "")))
            if row.marks < row.maxQuestionMarks - 1e-6:
                upstream_had_error = True

    return out_bd, promoted_qs, warns

