# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Resilient Pass-1 retry/backoff and inked-continuation propagation helpers (GradeForge v6.0.0)."""

from __future__ import annotations

import random
import time
from typing import Any, Callable, Optional

from .gen_json_repair import _invoke_json_with_repair, payload_to_breakdown
from .gen_prompts import build_precision_grading_prompt
from .logging_utils import log


_TRANSIENT_ERROR_TOKENS = (
    "ConnectTimeout",
    "ReadTimeout",
    "timeout",
    "upstream_unavailable",
    "HTTP 429",
    "HTTP 502",
    "HTTP 503",
    "HTTP 504",
    "Connection",
)


def propagate_ink_and_continuation_flags(
    *,
    question_contexts: list[dict[str, Any]],
    pages_meta: list[dict[str, Any]],
    active_continuation_mains: set[str],
) -> None:
    """Attach `pageHasStudentInk` and unheaded continuation adjacency onto every question context."""
    ink_pages = [
        pm for pm in pages_meta
        if not pm.get("isCoverPage") and not pm.get("isBlankContinuation")
    ]
    mains_with_ink: set[str] = set()
    for idx, pm in enumerate(ink_pages):
        owner = str(
            pm.get("explicitMainQuestion")
            or pm.get("continuedQuestion")
            or pm.get("inferredMainQuestion")
            or pm.get("inferredContinuationQuestion")
            or ""
        ).strip()
        if owner and not pm.get("isZeroInkQuestionPage"):
            mains_with_ink.add(owner)
            if idx + 1 < len(ink_pages):
                nxt = ink_pages[idx + 1]
                if (
                    nxt.get("explicitMainQuestion") is None
                    and nxt.get("inferredMainQuestion") is None
                    and not nxt.get("isZeroInkQuestionPage")
                ):
                    active_continuation_mains.add(owner)
    for ctx in question_contexts:
        mg = str(ctx.get("mainQuestionGroup") or "").strip()
        if mg in mains_with_ink:
            ctx["pageHasStudentInk"] = True
        if mg in active_continuation_mains:
            ctx["hasActiveContinuationPage"] = True


def invoke_json_with_transient_backoff(
    *,
    prompt: str,
    system_prompt: str,
    question_count: int,
    effort: str,
    images: Optional[list[bytes]],
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    label_q: str,
    max_attempts: int = 3,
) -> tuple[dict[str, Any], bool, int, dict[str, Any]]:
    """Invoke JSON grading API with jittered exponential backoff (2s -> 6s) on transient timeouts."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        try:
            return _invoke_json_with_repair(
                prompt=prompt,
                system_prompt=system_prompt,
                question_count=question_count,
                effort=effort,
                images=images,
                api_caller=api_caller,
            )
        except Exception as exc:
            last_exc = exc
            msg = str(exc)
            is_transient = any(tok in msg for tok in _TRANSIENT_ERROR_TOKENS)
            if not is_transient or attempt >= max_attempts:
                raise
            delay = (2.0 if attempt == 1 else 6.0) * (0.8 + 0.4 * random.random())
            log(f"Transient error in split recovery for Q{label_q} (attempt {attempt}/{max_attempts}), retrying in {delay:.1f}s: {msg[:120]}", "WARNING")
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def retry_omitted_pass1_rows(
    *,
    batch: list[dict[str, Any]],
    rows: list[Any],
    row_warnings: list[str],
    select_images_fn: Callable[[list[dict[str, Any]]], list[bytes]],
    subject: str,
    max_marks: float,
    question_paper_text: str,
    marker_specs_text: str,
    manual_context: str,
    report_language: str,
    precision: Any,
    prior_subparts_ledger: list[dict[str, Any]],
    compact_mode: bool,
    paper_question_topics: list[dict[str, str]],
    effective_model: str,
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    raw_student_text: str,
    verifier_result: Any,
    paper_show_that_penalized: set[str],
    add_usage_fn: Callable[[Any], Any],
) -> tuple[list[Any], list[str], int]:
    """Retry any silently omitted Pass-1 rows up to 2 times individually before accepting a fallback."""
    omitted_indices = [
        r_idx
        for r_idx, r_obj in enumerate(rows)
        if "AI grading response was unavailable" in str(getattr(r_obj, "reasoning", "") or "")
        or any(f"AI omitted Q{r_obj.questionNumber}" in str(w) for w in row_warnings)
    ]
    if not omitted_indices:
        return rows, row_warnings, 0
    repairs = 0
    out_warns = list(row_warnings)
    for om_idx in omitted_indices:
        om_ctx = batch[om_idx]
        om_q = str(om_ctx["questionNumber"])
        for om_try in range(1, 3):
            time.sleep(2.0 * (3 ** (om_try - 1)) * (0.8 + 0.4 * random.random()))
            try:
                om_imgs = select_images_fn([om_ctx])
                om_prompt = build_precision_grading_prompt(
                    subject=subject,
                    max_marks=max_marks,
                    question_paper_text=question_paper_text,
                    marker_specs_text=marker_specs_text,
                    manual_context=manual_context,
                    report_language=report_language,
                    precision=precision,
                    question_contexts=[om_ctx],
                    prior_subparts=prior_subparts_ledger[-4:] if precision.allowErrorCarriedForward else [],
                    has_attached_images=bool(om_imgs),
                    compact_mode=compact_mode,
                    paper_question_topics=paper_question_topics,
                )
                om_payload, om_rep, _om_chars, om_meta = _invoke_json_with_repair(
                    prompt=om_prompt,
                    system_prompt=(
                        f"You are GradeForge's Chief Examiner powered by {effective_model}. "
                        f"Score Q{om_q} strictly and output a single concise valid JSON object only."
                    ),
                    question_count=1,
                    effort=precision.reasoningEffort,
                    images=om_imgs or None,
                    api_caller=api_caller,
                )
                if om_rep:
                    repairs += 1
                add_usage_fn(om_meta.get("usage"))
                om_rows, om_warns = payload_to_breakdown(
                    payload=om_payload,
                    question_contexts=[om_ctx],
                    student_text=raw_student_text,
                    verifier_result=verifier_result,
                    precision=precision,
                    parent_show_that_penalized=paper_show_that_penalized,
                )
                if om_rows and "AI grading response was unavailable" not in str(om_rows[0].reasoning or ""):
                    rows[om_idx] = om_rows[0]
                    out_warns = [w for w in out_warns if f"AI omitted Q{om_q}" not in str(w)]
                    out_warns.extend(om_warns)
                    log(f"Recovered silently omitted Pass 1 Q{om_q} on retry {om_try}.")
                    break
            except Exception as om_exc:
                log(f"Omitted-row retry {om_try} failed for Q{om_q}: {om_exc}", "WARNING")
        else:
            rows[om_idx].confidence = 0.0
            rows[om_idx].reviewFlag = True
    return rows, out_warns, repairs
