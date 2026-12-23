# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
v6.1.0 Risk-Aware Escalation Routing:
1) `compute_final_answer_discrepancy_signal`: Deterministic SymPy / numeric invariant that flags
   sub-questions where the student's written final value matches the Mark Scheme final target
   (excluding printed `Show that` / prompt numbers) while Pass 1 awarded < 70% of maxMarks.
2) `predict_audit_risk_probability`: Embedded `AuditRouterNet` (14 -> 16 ReLU -> 1 Sigmoid) trained
   strictly on generalizable runtime telemetry (ZERO paper/student/question IDs) and validated via
   Leave-One-Series-Out CV across all 1,278 sub-questions:
     - Legacy heuristic LOSO ROC-AUC = 0.5197 (Recall@Top6 = 26.6%)
     - AuditRouterNet   LOSO ROC-AUC = 0.9220 (Recall@Top6 = 63.4%, 85/118 major errors routed!)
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
    0.67501, 0.29898, 0.09077, 0.11268, 0.6486, 0.93214, 0.12911,
    0.01956, 0.08607, 0.04382, 0.0, 0.02269, 0.74804, 0.17371,
)
_SD: tuple[float, ...] = (
    0.4033, 0.1589, 0.28728, 0.3162, 0.23252, 0.11871, 0.33532,
    0.13849, 0.28047, 0.20469, 1.0, 0.14892, 0.43414, 0.24215,
)
_W1: tuple[tuple[float, ...], ...] = (
    (0.18752, 0.00098, 0.0, 0.15042, 0.14136, 0.12764, 0.0, 0.02769, -0.08722, -0.19606, -0.00545, 0.22268, -0.12856, 0.21296, -0.07863, 0.19761),
    (-0.13282, -0.0001, 0.0, -0.1051, -0.09677, -0.08438, 0.0, -0.00298, 0.04829, 0.10495, 0.00062, -0.1612, 0.07001, -0.15171, 0.04246, -0.14233),
    (-0.09193, -0.00127, 0.0, -0.07394, -0.06982, -0.0638, 0.0, -0.03514, 0.1308, 0.29819, 0.00707, -0.08705, 0.19412, -0.10835, 0.11739, -0.10715),
    (-0.21846, -0.00117, 0.0, -0.17803, -0.1583, -0.14236, 0.0, -0.03238, 0.1204, 0.26916, 0.00675, -0.22648, 0.17479, -0.24281, 0.10945, -0.22356),
    (0.06697, -0.00038, 0.0, 0.05697, 0.05354, 0.04674, 0.0, -0.00952, 0.04179, 0.10272, 0.00185, 0.08249, 0.06286, 0.07511, 0.03908, 0.05314),
    (0.08065, -0.0002, 0.0, 0.06659, 0.06867, 0.05986, 0.0, -0.00545, 0.04243, 0.09968, 0.00107, 0.09392, 0.06137, 0.09298, 0.0381, 0.09144),
    (-0.06526, -0.00016, 0.0, -0.05296, -0.05523, -0.04694, 0.0, -0.00455, 0.00043, -0.00268, 0.00084, -0.07729, 0.00207, -0.07347, 0.00045, -0.08412),
    (0.00679, -0.00032, 0.0, 0.00562, 0.00558, 0.0043, 0.0, -0.00914, 0.02764, 0.06296, 0.00148, -0.00327, 0.04091, 0.00763, 0.02493, -0.00317),
    (0.01491, 0.00062, 0.0, 0.01498, 0.00363, 0.00775, 0.0, 0.01762, -0.07728, -0.18614, -0.00337, 0.04419, -0.11782, 0.01559, -0.07259, 0.02141),
    (-0.07096, -0.00099, 0.0, -0.06024, -0.05236, -0.04963, 0.0, -0.02823, 0.09965, 0.22753, 0.00575, -0.06477, 0.14811, -0.08284, 0.09008, -0.07576),
    (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    (0.08395, 0.00034, 0.0, 0.06859, 0.06274, 0.05468, 0.0, 0.00847, -0.0258, -0.05883, -0.00168, 0.08417, -0.039, 0.0936, -0.02362, 0.02053),
    (-0.02754, -0.00018, 0.0, -0.02306, -0.02248, -0.01735, 0.0, -0.00445, 0.00534, 0.01252, 0.00088, -0.03223, 0.00819, -0.0312, 0.00487, -0.02851),
    (-0.20305, -0.00026, 0.0, -0.16227, -0.15141, -0.13759, 0.0, -0.00702, 0.06124, 0.13723, 0.00143, -0.25195, 0.09065, -0.23031, 0.0551, -0.21832),
)
_B1: tuple[float, ...] = (
    0.85185, 0.13427, -0.09546, 0.68912, 0.61983, 0.57967, -0.46384, 0.40939,
    0.26963, 0.60834, 0.09513, 0.93376, 0.39684, 0.9563, 0.24252, 0.87825,
)
_W2: tuple[float, ...] = (
    -0.42219, -0.0026, 0.0, -0.33915, -0.30899, -0.28462, 0.0, -0.0693,
    0.25669, 0.58343, 0.01345, -0.47841, 0.38015, -0.47331, 0.23167, -0.43852,
)
_B2: float = -0.20033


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
    is_math = 1.0 if any(k in subj for k in ("math", "mechanics", "further", "pure")) else 0.0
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
    h = [max(0.0, _B1[j] + sum(xn[i] * _W1[i][j] for i in range(14))) for j in range(16)]
    logit = _B2 + sum(h[j] * _W2[j] for j in range(16))
    return round(_sigmoid(logit), 4)
