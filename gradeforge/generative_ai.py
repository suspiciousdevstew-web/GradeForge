# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

"""Modularized facade for GradeForge generative_ai subsystem."""

from .gen_json_repair import (
    _invoke_json_with_repair,
    payload_to_breakdown,
    _ensure_rich_context,
    fallback_row_for_context,
    reconcile_with_verifier,
    _strip_thinking_and_fences,
    _sanitize_llm_json,
    _wrap_json_value,
    _scan_and_merge_json_objects,
    _salvage_truncated_json,
    parse_json_object,
    _payload_rows,
)
from .gen_reorg_and_batches import (
    _extract_active_page_student_lines,
    reorganize_multipage_answers_before_grading,
    _group_contexts_into_batches,
    _select_images_for_batch,
    _prepare_image_for_local_vlm,
    _compress_image_for_gemini,
)
from .gen_prompts import (
    STRICTNESS_INSTRUCTIONS,
    _build_subject_grading_guidance,
    build_local_vlm_lean_grading_prompt,
    build_precision_grading_prompt,
    _select_moderation_candidates,
    _run_senior_moderator_pass,
)
from .gen_orchestrator import (
    grade_with_gpt_precision,
)

__all__ = [
    "_invoke_json_with_repair",
    "payload_to_breakdown",
    "_ensure_rich_context",
    "fallback_row_for_context",
    "reconcile_with_verifier",
    "_strip_thinking_and_fences",
    "_sanitize_llm_json",
    "_wrap_json_value",
    "_scan_and_merge_json_objects",
    "_salvage_truncated_json",
    "parse_json_object",
    "_payload_rows",
    "_extract_active_page_student_lines",
    "reorganize_multipage_answers_before_grading",
    "_group_contexts_into_batches",
    "_select_images_for_batch",
    "_prepare_image_for_local_vlm",
    "_compress_image_for_gemini",
    "STRICTNESS_INSTRUCTIONS",
    "_build_subject_grading_guidance",
    "build_local_vlm_lean_grading_prompt",
    "build_precision_grading_prompt",
    "_select_moderation_candidates",
    "_run_senior_moderator_pass",
    "grade_with_gpt_precision",
]
