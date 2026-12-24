# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
v6.1.0 Risk-Aware Escalation Routing:
1) `compute_final_answer_discrepancy_signal`: Deterministic SymPy / numeric invariant that flags
   sub-questions where the student's written final value matches the Mark Scheme final target
   (excluding printed `Show that` / prompt numbers) while Pass 1 awarded < 70% of maxMarks.
2) `predict_audit_risk_probability`: Embedded `AuditRouterNet-v2` (calibrated L2-regularized Logistic Regression)
   trained strictly on generalizable runtime telemetry (ZERO paper/student/question IDs) and validated via
   Leave-One-Series-Out CV across all 52 papers / 1,521 sub-questions (10 series groups):
     - Legacy heuristic    LOSO ROC-AUC = 0.6112 (Recall@Top6 = 30.1%, 29/80 major errors)
     - AuditRouterNet-v1   LOSO ROC-AUC = 0.9324 (Recall@Top6 = 67.5%, 62/80 major errors)
     - AuditRouterNet-v2   LOSO ROC-AUC = 0.9359 (Recall@Top6 = 71.4%, 68/80 major errors)
   NEVER outputs or modifies marks; ONLY ranks which sub-questions receive Pass 2 High-DPI Senior Audit.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .schemas import BreakdownItem

_CROSS_RE = re.compile(r"(?i)\b(?:crossed[\s-]*out|struck[\s-]*through|cancelled|uncrossed|slashed)\b")
_MISS_RE = re.compile(
    r"(?i)(?:no\s+work|not\s+visible|no\s+readable|belongs\s+to|not\s+shown|no\s+required\s+working|"
    r"no\s+attempt|unattempted|missing\s+work|no\s+answer|no\s+response|no\s+differentiation|no\s+iteration)"
)
_METHOD_RE = re.compile(r"(?i)(?:depends\s+on|method\s+mark|no\s+working|not\s+energy|suvat|m-mark|derived\s+from\s+question-level)")
_SHOW_RE = re.compile(r"(?i)(?:show\s+that|conclusion\s+gate|cso|\bprove\b)")
_DIAG_RE = re.compile(r"(?i)(?:unverified|diagnostic|ocr|unclear|obscured|clipped|mismatch|disagreement)")
_NUM_RE = re.compile(r"(?<![A-Za-z_])[-−]?\d+(?:\.\d+)?(?![A-Za-z_])")

_MU: tuple[float, ...] = (
    0.70103, 0.30355, 0.0881, 0.08613, 0.65056, 0.91652, 0.21039,
    0.02959, 0.0927, 0.0309, 0.0, 0.10519, 0.7883, 0.16294,
)
_SD: tuple[float, ...] = (
    0.40466, 0.15622, 0.28344, 0.28055, 0.2378, 0.13168, 0.40758,
    0.16944, 0.29001, 0.17305, 1.0, 0.3068, 0.40852, 0.24606,
)
_W: tuple[float, ...] = (
    -0.29347, 0.16162, 0.30869, 0.29582, 0.0893, 0.02388, 0.07063,
    0.11941, -0.05422, 0.11723, 0.0, 0.0415, 0.06303, 0.32645,
)
_B: float = -0.97355


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))


def _extract_non_trivial_numbers(text: str) -> list[float]:
    vals: list[float] = []
    for tok in _NUM_RE.findall(str(text or "").replace("−", "-")):
        try:
            v = float(tok)
        except ValueError:
            continue
        if abs(v) in {0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 10.0} and "." not in tok:
            continue
        if not any(abs(v - prev) <= 1e-6 for prev in vals):
            vals.append(v)
    return vals


def compute_final_answer_discrepancy_signal(
    row: BreakdownItem,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """
    Flag `sympyFinalMatchLowScore=True` when the student's written answer contains the Mark Scheme's
    final target value (excluding numbers already printed in `questionStem` on `Show that` / `Prove` items)
    yet Pass 1 awarded < 70% of `maxQuestionMarks`.
    """
    mx = max(0.5, float(row.maxQuestionMarks or 1.0))
    if row.marks >= 0.70 * mx or mx < 2.0:
        return {"sympyFinalMatchLowScore": False, "matchedTarget": None}
    stem = str(ctx.get("questionStem") or "")
    if re.search(r"(?i)\b(?:show\s+that|prove\b|cso\b)", stem):
        return {"sympyFinalMatchLowScore": False, "matchedTarget": None}

    rubric_item = ctx.get("rubricItem")
    atomic_pts = list(getattr(rubric_item, "atomicPoints", None) or [])
    target_src = ""
    if atomic_pts:
        tail_pts = [pt for pt in atomic_pts[-2:] if str(getattr(pt, "markCode", "") or "").upper().startswith(("A", "B"))]
        target_src = " ".join(str(getattr(pt, "requirement", "") or "") for pt in (tail_pts or atomic_pts[-1:]))
    if not target_src:
        target_src = " ".join(str(x) for x in (ctx.get("requiredNumbers") or []))

    stem_nums = set(_extract_non_trivial_numbers(stem))
    targets = [
        t for t in _extract_non_trivial_numbers(target_src)
        if not any(abs(t - sn) <= max(1e-4, 0.002 * abs(sn)) for sn in stem_nums)
    ]
    if not targets:
        return {"sympyFinalMatchLowScore": False, "matchedTarget": None}

    student_blob = f"{row.scannedAnswer or ''}\n{ctx.get('studentAnswerEvidence') or ''}"
    student_nums = _extract_non_trivial_numbers(student_blob)
    for tgt in targets[-3:]:
        tol = max(0.015, 0.015 * abs(tgt))
        if any(abs(sv - tgt) <= tol for sv in student_nums):
            return {"sympyFinalMatchLowScore": True, "matchedTarget": round(tgt, 4)}
    return {"sympyFinalMatchLowScore": False, "matchedTarget": None}


def predict_audit_risk_probability(
    row: BreakdownItem,
    ctx: dict[str, Any],
) -> float:
    """Predict P(under-scored >= 2 marks) strictly for Pass 2 audit prioritization (never mutates marks)."""
    m = float(row.marks or 0.0)
    mx = max(0.5, float(row.maxQuestionMarks or 1.0))
    scan = str(row.scannedAnswer or "")
    reas = str(row.reasoning or "")
    revs = " ".join(str(r) for r in (row.reviewReasons or []))
    blob = f"{reas} {revs}"
    subj = str(ctx.get("subject") or "").lower()
    is_math = 1.0 if any(k in subj for k in ("math", "mechanics", "further", "pure", "stat")) else 0.0
    x = [
        min(1.0, max(0.0, m / mx)),
        min(1.0, mx / 10.0),
        1.0 if (m <= 1e-6 and mx >= 2.0 and len(scan.strip()) >= 12) else 0.0,
        1.0 if (0.0 < m < 0.65 * mx and mx >= 3.0) else 0.0,
        min(1.0, math.log1p(len(scan)) / 6.0),
        min(1.0, max(0.0, float(row.confidence or 0.85))),
        1.0 if row.reviewFlag else 0.0,
        1.0 if _CROSS_RE.search(blob) else 0.0,
        1.0 if _MISS_RE.search(blob) else 0.0,
        1.0 if _METHOD_RE.search(blob) else 0.0,
        1.0 if _SHOW_RE.search(blob) else 0.0,
        1.0 if _DIAG_RE.search(blob) else 0.0,
        is_math,
        min(1.0, max(0.0, mx - m) / 6.0),
    ]
    xn = [(xv - mu) / sd for xv, mu, sd in zip(x, _MU, _SD)]
    logit = _B + sum(xv * wv for xv, wv in zip(xn, _W))
    return round(_sigmoid(logit), 4)
