# GradeForge - local paper marking assistant.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Callable, Iterable, Optional

from .logging_utils import log
from .storage import heuristics_store


def round_half(value: float) -> float:
    return round(value * 2) / 2


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def unique_list(values: Iterable[Any]) -> list[Any]:
    seen = set()
    unique = []
    for value in values:
        key = json.dumps(value, sort_keys=True, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        if key in seen:
            continue
        seen.add(key)
        unique.append(value)
    return unique


_CJK_RE = re.compile(r"[\u3400-\u9fff]")


def contains_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def import_pymupdf() -> Any:
    """Import PyMuPDF under its modern name, falling back to the legacy ``fitz`` alias."""
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        import fitz
        return fitz


def emit_progress(callback: Optional[Callable[[str], None]], message: str) -> None:
    if callback is None:
        return
    try:
        callback(message)
    except Exception:
        log(f"Progress callback failed while sending stage: {message}", "WARNING")


def approx_tokens(text: str) -> int:
    normalized = str(text or "").strip()
    if not normalized:
        return 0
    if normalized.isascii():
        return max(1, math.ceil(len(normalized) / 4))
    ascii_chars = len(normalized.encode("ascii", "ignore"))
    non_ascii_chars = len(normalized) - ascii_chars
    return max(1, math.ceil(ascii_chars / 4 + non_ascii_chars / 1.8))


def truncate_middle(value: str, limit: int) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    head = max(1, int(limit * 0.62))
    tail = max(1, limit - head - 40)
    return f"{text[:head]}\n...[middle omitted for context budget]...\n{text[-tail:]}"


def model_to_dict(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    if isinstance(value, list):
        return [model_to_dict(item) for item in value]
    if isinstance(value, dict):
        return {key: model_to_dict(item) for key, item in value.items()}
    return value


def grade_band_for_percentage(percentage: float) -> str:
    if percentage >= 85:
        return "A*"
    if percentage >= 75:
        return "A"
    if percentage >= 65:
        return "B"
    if percentage >= 55:
        return "C"
    if percentage >= 45:
        return "D"
    if percentage >= 35:
        return "E"
    return "U"


def feedback_to_rule(
    *,
    correction: str,
    accuracy: str,
    question_number: str,
    subject: str,
    result: dict[str, Any],
    paper_code: str = "",
    question_id: str = "",
) -> dict[str, Any]:
    from .rag import extract_paper_code

    question_type = "Overall teacher feedback" if question_number == "Overall" else f"Question {question_number}"
    awarded = result.get("totalAwarded")
    max_marks = result.get("maxMarks")
    score_text = (
        f" Previous engine score was {awarded:g}/{max_marks:g}."
        if isinstance(awarded, (int, float)) and isinstance(max_marks, (int, float))
        else ""
    )
    eff_paper_code = str(paper_code or "").strip()
    if not eff_paper_code and isinstance(result, dict):
        probes = [str(result.get("paperTitle") or "")]
        for r_it in (result.get("rubric") or [])[:4]:
            if isinstance(r_it, dict):
                probes.append(str(r_it.get("paperCode") or ""))
                probes.append(str(r_it.get("criteria") or "")[:300])
        for doc in (result.get("extractedDocuments") or [])[:3]:
            if isinstance(doc, dict):
                probes.append(str(doc.get("text") or "")[:600])
        eff_paper_code = extract_paper_code(*probes)
    eff_qid = str(question_id or "").strip()
    if not eff_qid and str(question_number or "").strip().lower() not in {"", "overall"}:
        eff_qid = str(question_number).strip()
    return {
        "subject": subject or "General",
        "questionType": question_type,
        "paperCode": eff_paper_code,
        "questionId": eff_qid,
        "rule": f"When similar evidence appears, apply this teacher correction: {correction}",
        "reasoning": f"Created from teacher accuracy feedback ({accuracy}).{score_text}",
        "source": "teacher_feedback",
    }


def feedback_result_summary(result: dict[str, Any]) -> dict[str, Any]:
    if not result:
        return {}
    audit = result.get("audit") if isinstance(result.get("audit"), dict) else {}
    return {
        "totalAwarded": result.get("totalAwarded"),
        "maxMarks": result.get("maxMarks"),
        "engine": result.get("engine"),
        "reportWriter": audit.get("reportWriter"),
    }


def delete_linked_feedback_heuristics(row: dict[str, Any]) -> None:
    for item_id in row.get("heuristicIds") or []:
        if item_id:
            heuristics_store.delete(str(item_id))
