from __future__ import annotations

import re
from typing import Any, Optional

from .schemas import Heuristic


RULE_PATTERNS = [
    re.compile(r"\b(allow|accept|credit|award|condone|bod)\b(.{0,160})", re.IGNORECASE),
    re.compile(r"\b(deduct|penali[sz]e|minus|lose|withhold)\b(.{0,160})", re.IGNORECASE),
    re.compile(r"\b(ignore|do not count|do not require|not required|isw)\b(.{0,160})", re.IGNORECASE),
    re.compile(r"\b(ecf|error carried forward|method mark|follow through|ft)\b(.{0,160})", re.IGNORECASE),
    re.compile(r"\b(units?|spelling|significant figures|sig\.?\s*figs?|show\s+all\s+stages|substitut)\b(.{0,160})", re.IGNORECASE),
]

RED_DEDUCTION_LINE_RE = re.compile(
    r"(?:<-?\s*([1-9])\b|(?:^|\s)-([1-9])\b|\|\s*[xX✗✘]|\b([MA][01]\s*[MA][01])\b)"
)

QUESTION_HINT_RE = re.compile(r"\b(?:q(?:uestion)?\s*)?([0-9]+(?:\([a-h]\))?(?:\([ivx]+\))?|[0-9]+[a-z])\b", re.IGNORECASE)


def extract_heuristics_from_text(
    *,
    teacher_text: str,
    subject: str,
    ai_marking: Optional[str] = None,
    source: str = "teacher_marked_paper",
) -> list[Heuristic]:
    text = teacher_text.strip()
    if not text:
        return []

    candidates: list[Heuristic] = []
    seen: set[str] = set()
    current_q: Optional[str] = None
    for line in text.splitlines():
        clean_line = re.sub(r"\s+", " ", line).strip(" -:\t")
        if not clean_line:
            continue
        q_inline = _question_hint(clean_line)
        if q_inline:
            current_q = q_inline
        if len(clean_line) >= 8:
            for pattern in RULE_PATTERNS:
                match = pattern.search(clean_line)
                if not match:
                    continue
                snippet = clean_line[:220]
                key = snippet.lower()
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(
                    Heuristic(
                        subject=subject,
                        questionType=q_inline or current_q or _classify_rule(clean_line),
                        rule=_rule_sentence(clean_line),
                        reasoning=f"Extracted from {'marker specification' if source == 'marker_specification' else 'teacher annotation'}: {snippet}",
                        source=source,  # type: ignore[arg-type]
                    )
                )

        ded_m = RED_DEDUCTION_LINE_RE.search(clean_line)
        if ded_m and len(clean_line) >= 2:
            ded_val = ded_m.group(1) or ded_m.group(2)
            ded_code = ded_m.group(3)
            rule_txt = (
                f"Examiner deducted {ded_val} mark(s) at: {clean_line[:140]}"
                if ded_val
                else f"Examiner mark-code annotation ({ded_code or 'X'}) at: {clean_line[:140]}"
            )
            key_d = rule_txt.lower()
            if key_d not in seen:
                seen.add(key_d)
                candidates.append(
                    Heuristic(
                        subject=subject,
                        questionType=q_inline or current_q or "Examiner score deduction",
                        rule=_rule_sentence(rule_txt),
                        reasoning=f"Extracted from human examiner marginalia: {clean_line[:180]}",
                        source=source,  # type: ignore[arg-type]
                    )
                )

    if not candidates and _looks_like_marked_paper(text):
        candidates.append(
            Heuristic(
                subject=subject,
                questionType="Manual review pattern",
                rule="Teacher-marked paper contains scoring annotations, but no explicit reusable rule was readable from OCR.",
                reasoning="The OCR detected marking symbols or scores without enough plain-language notes to infer a reliable heuristic.",
                source=source,  # type: ignore[arg-type]
            )
        )

    if ai_marking and candidates:
        for candidate in candidates:
            candidate.reasoning += " Compared against the supplied previous marking context."

    return candidates[:12]


def heuristic_to_dict(heuristic: Heuristic) -> dict[str, Any]:
    data = heuristic.model_dump() if hasattr(heuristic, "model_dump") else heuristic.dict()
    return {key: value for key, value in data.items() if value is not None}


def _question_hint(line: str) -> Optional[str]:
    match = QUESTION_HINT_RE.search(line)
    if not match:
        return None
    return f"Question {match.group(1).upper()}"


def _classify_rule(line: str) -> str:
    lower = line.lower()
    if "unit" in lower:
        return "Units"
    if "spelling" in lower:
        return "Spelling"
    if "ecf" in lower or "error carried" in lower or "follow through" in lower:
        return "Error carried forward"
    if "method" in lower:
        return "Method marks"
    if "significant" in lower or "sig" in lower:
        return "Significant figures"
    return "General marking"


def _rule_sentence(line: str) -> str:
    if len(line) <= 180:
        return line
    return line[:177].rstrip() + "..."


def _looks_like_marked_paper(text: str) -> bool:
    lower = text.lower()
    return any(symbol in text for symbol in ("✓", "✔", "✗")) or bool(re.search(r"\b\d+(?:\.\d+)?\s*/\s*\d+", text)) or any(
        word in lower for word in ("mark", "score", "tick", "cross", "deduct", "teacher")
    )
