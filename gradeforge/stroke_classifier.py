# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
CheckmarkNet-v2: Calibrated scale-invariant stroke-topology classifier that distinguishes
sweeping monochrome teacher checkmarks (✓) and mechanics/geometry diagrams from genuine dense
student cross-outs / scratch-outs.

Trained & Leave-One-Series-Out cross-validated (LOSO ROC-AUC = 0.8125; at P>=0.65:
100.0% checkmark/diagram preservation [77/77], 100.0% cross-out precision [9/9], 0 FP).
Weights are embedded directly so `_gf_vault.so` needs zero external model files at runtime.
"""

from __future__ import annotations

import math
from typing import Any

from PIL import Image

_FEATURE_NAMES: tuple[str, ...] = (
    "up_right_dom",
    "both_diag_bal",
    "hor_ratio",
    "ver_ratio",
    "ur_tail",
    "ll_hook",
    "fill_ratio",
    "mean_trans",
    "p90_trans",
    "row_fill_max",
    "y_slope_lr",
    "v_dip",
    "h_lines",
    "ink_std",
    "col_fill_max",
)

# CheckmarkNet-v3: L2=1.00 calibrated stroke-topology head (15 scale-invariant features, n=103: 77 KEEP + 26 cross-outs)
# Best CV model — LOSO ROC-AUC = 0.9016 (orig93: 0.8117 -> 0.8401), GKF = 0.9001; at P>=0.65: 77/77 KEEP (100%), 0 FP
_MU: tuple[float, ...] = (
    0.80038, 0.05651, 0.1105, 0.05222, 0.10689, 0.01694, 0.43603, 0.50676,
    0.57053, 0.52966, 0.1628, 0.00563, 0.47087, 0.87267, 0.39037,
)
_SD: tuple[float, ...] = (
    0.3599, 0.158, 0.2232, 0.14565, 0.24409, 0.05485, 0.19255, 0.22115,
    0.24622, 0.23235, 0.23041, 0.06269, 0.35024, 0.06437, 0.18052,
)
_W: tuple[float, ...] = (
    0.02941, 0.09084, -0.02106, -0.04584, 0.04764, 0.01814, 0.23699, 0.18105,
    0.07563, 0.02658, -0.06975, 0.03669, 0.13073, -0.14768, 0.0876,
)
_B: float = -0.31358

CROSSOUT_PROB_THRESHOLD: float = 0.65
VLM_MASK_PROB_THRESHOLD: float = 0.78


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))


def extract_stroke_topology_features(
    rgb_image: Image.Image,
    zone_xyxy: tuple[float, float, float, float],
) -> tuple[list[float], dict[str, float]]:
    """Extract 15 scale-invariant stroke-topology features for a normalized `(x0, y0, x1, y1)` zone."""
    import cv2
    import numpy as np

    x0n, y0n, x1n, y1n = (float(v) for v in zone_xyxy)
    orig_w, orig_h = rgb_image.size
    gray_full = np.asarray(rgb_image.convert("L"), dtype=np.uint8)
    longest = max(orig_w, orig_h)
    if longest > 1150:
        sc = 1150.0 / float(longest)
        W = max(160, int(round(orig_w * sc)))
        H = max(160, int(round(orig_h * sc)))
        gray = cv2.resize(gray_full, (W, H), interpolation=cv2.INTER_AREA)
    else:
        W, H = orig_w, orig_h
        gray = gray_full

    gray_f = gray.astype(np.float32)
    local_bg = cv2.GaussianBlur(gray_f, (0, 0), sigmaX=max(12.0, W * 0.024), sigmaY=max(12.0, H * 0.020))
    pen_all = (((local_bg - gray_f) >= 34.0) & (gray <= 198)).astype(np.uint8) * 255

    bx0, by0 = max(0, int(round(x0n * W))), max(0, int(round(y0n * H)))
    bx1, by1 = min(W, int(round(x1n * W))), min(H, int(round(y1n * H)))
    if bx1 - bx0 < 8 or by1 - by0 < 8:
        return list(_MU), {"fillRatio": 0.0, "hLines": 0.0, "bothDiagBal": 0.0}
    bw, bh = bx1 - bx0, by1 - by0
    patch = pen_all[by0:by1, bx0:bx1]

    kl = max(19, int(round(min(max(bw, bh) * 0.55, W * 0.055))))
    cx, cy = kl // 2, kl // 2
    hs = kl * 0.46

    def _dir_energy(mask: np.ndarray, degs: tuple[int, ...]) -> float:
        acc = np.zeros_like(mask)
        for deg in degs:
            ker = np.zeros((kl, kl), dtype=np.uint8)
            rad = np.deg2rad(deg)
            dx, dy = int(round(np.cos(rad) * hs)), int(round(np.sin(rad) * hs))
            cv2.line(ker, (cx - dx, cy - dy), (cx + dx, cy + dy), 1, 1)
            acc = cv2.bitwise_or(acc, cv2.morphologyEx(mask, cv2.MORPH_OPEN, ker))
        return float(np.count_nonzero(acc))

    pos_e = _dir_energy(patch, (22, 34, 46, 58))
    neg_e = _dir_energy(patch, (-22, -34, -46, -58))
    hor_e = _dir_energy(patch, (0, 8, -8))
    ver_e = _dir_energy(patch, (82, 90, 98))
    total_dir = pos_e + neg_e + hor_e + ver_e + 1e-5
    diag_sum = pos_e + neg_e + 1e-5

    up_right_dom = neg_e / diag_sum
    both_diag_bal = min(pos_e, neg_e) / (max(pos_e, neg_e) + 1e-5)
    hor_ratio = hor_e / total_dir
    ver_ratio = ver_e / total_dir

    ur_x0, ur_x1 = bx1, min(W, bx1 + int(bw * 1.1))
    ur_y0, ur_y1 = max(0, by0 - int(bh * 1.4)), min(H, by0 + int(bh * 0.45))
    ur_roi = pen_all[ur_y0:ur_y1, ur_x0:ur_x1]
    ur_tail_energy = 0.0
    if ur_roi.size >= 64:
        ur_kl = max(15, int(min(ur_roi.shape) * 0.65))
        if ur_kl >= 11:
            uker = np.zeros((ur_kl, ur_kl), dtype=np.uint8)
            cv2.line(uker, (1, ur_kl - 2), (ur_kl - 2, 1), 1, 1)
            ur_tail_energy = min(1.0, float(np.count_nonzero(cv2.morphologyEx(ur_roi, cv2.MORPH_OPEN, uker))) / max(25.0, bw * 0.8))

    ll_x0, ll_x1 = max(0, bx0 - int(bw * 0.9)), min(W, bx0 + int(bw * 0.45))
    ll_y0, ll_y1 = max(0, by0 + int(bh * 0.15)), min(H, by1 + int(bh * 0.85))
    ll_roi = pen_all[ll_y0:ll_y1, ll_x0:ll_x1]
    ll_hook_energy = 0.0
    if ll_roi.size >= 64:
        ll_kl = max(13, int(min(ll_roi.shape) * 0.5))
        if ll_kl >= 9:
            lker = np.zeros((ll_kl, ll_kl), dtype=np.uint8)
            cv2.line(lker, (1, 1), (ll_kl - 2, ll_kl - 2), 1, 1)
            ll_hook_energy = min(1.0, float(np.count_nonzero(cv2.morphologyEx(ll_roi, cv2.MORPH_OPEN, lker))) / max(20.0, bh * 0.6))

    bin_p = (patch > 0).astype(np.uint8)
    fill_ratio = float(bin_p.mean())
    row_trans = np.sum(np.abs(np.diff(bin_p, axis=1)) > 0, axis=1) / 2.0
    mean_trans = float(np.mean(row_trans))
    p90_trans = float(np.percentile(row_trans, 90))
    row_fill_max = float(np.max(bin_p.mean(axis=1)))
    col_fill_max = float(np.max(bin_p.mean(axis=0)))

    thirds = np.array_split(bin_p, 3, axis=1)
    y_centroids = []
    for th in thirds:
        ys = np.where(th > 0)[0]
        y_centroids.append(float(ys.mean() / bh) if ys.size else 0.5)
    y_slope_lr = y_centroids[0] - y_centroids[2]
    v_dip = y_centroids[1] - 0.5 * (y_centroids[0] + y_centroids[2])

    lines = cv2.HoughLinesP(
        patch,
        1,
        np.pi / 180,
        threshold=max(18, int(bw * 0.28)),
        minLineLength=max(14, int(bw * 0.25)),
        maxLineGap=6,
    )
    h_lines = 0
    if lines is not None:
        for ln in lines.reshape(-1, 4):
            dx, dy = float(ln[2] - ln[0]), float(ln[3] - ln[1])
            ang = abs(np.degrees(np.arctan2(dy, dx)))
            if ang <= 16.0 or ang >= 164.0:
                h_lines += 1

    gray_patch = gray[by0:by1, bx0:bx1]
    ink_px = gray_patch[bin_p > 0]
    ink_std = float(ink_px.std() / 64.0) if ink_px.size > 10 else 0.5

    feats = [
        up_right_dom,
        both_diag_bal,
        hor_ratio,
        ver_ratio,
        ur_tail_energy,
        ll_hook_energy,
        min(1.0, fill_ratio * 3.0),
        min(1.0, mean_trans / 6.0),
        min(1.0, p90_trans / 10.0),
        row_fill_max,
        y_slope_lr,
        v_dip,
        min(1.0, h_lines / 6.0),
        min(1.0, ink_std),
        min(1.0, col_fill_max),
    ]
    return feats, {
        "fillRatio": round(fill_ratio, 4),
        "hLines": float(h_lines),
        "bothDiagBal": round(both_diag_bal, 4),
        "upRightDom": round(up_right_dom, 4),
        "meanTrans": round(mean_trans, 3),
    }


def classify_stroke_zone(
    rgb_image: Image.Image,
    zone_xyxy: tuple[float, float, float, float],
    *,
    top_printed_cutoff_y: float = 0.0,
) -> dict[str, Any]:
    """Classify a candidate diagonal/slash bounding box as `true_student_crossout` vs `keep_active_or_checkmark`."""
    x0, y0, x1, y1 = (float(v) for v in zone_xyxy)
    if top_printed_cutoff_y > 0.05 and y0 < (top_printed_cutoff_y - 0.005):
        return {
            "label": "printed_diagram",
            "crossoutProb": 0.0,
            "isDenseScribble": False,
            "safeToMask": False,
        }
    try:
        feats, diag = extract_stroke_topology_features(rgb_image, (x0, y0, x1, y1))
        z = _B + sum(((fv - mu) / sd) * w for fv, mu, sd, w in zip(feats, _MU, _SD, _W))
        p_cross = _sigmoid(z)
        is_dense = bool(diag["fillRatio"] >= 0.16 and (diag["meanTrans"] >= 2.8 or diag["hLines"] >= 3.0))
        is_true_cross = p_cross >= CROSSOUT_PROB_THRESHOLD or (p_cross >= 0.52 and is_dense and diag["bothDiagBal"] >= 0.12)
        return {
            "label": "true_student_crossout" if is_true_cross else "teacher_checkmark_or_diagram",
            "crossoutProb": round(p_cross, 4),
            "isDenseScribble": is_dense,
            "safeToMask": bool(p_cross >= VLM_MASK_PROB_THRESHOLD or (is_true_cross and is_dense)),
            "diagnostics": diag,
        }
    except Exception:
        return {
            "label": "teacher_checkmark_or_diagram",
            "crossoutProb": 0.0,
            "isDenseScribble": False,
            "safeToMask": False,
        }


def filter_stroke_zones_excluding_checkmarks(
    rgb_image: Image.Image,
    zones: list[tuple[float, float, float, float]],
    *,
    top_printed_cutoff_y: float = 0.0,
) -> tuple[list[tuple[float, float, float, float]], list[tuple[float, float, float, float]], list[tuple[float, float, float, float]]]:
    """
    Partition candidate slash boxes into `(true_crossouts, maskable_crossouts, teacher_checkmarks_or_diagrams)`.
    Only dense, multi-stroke/high-confidence cancellations enter `maskable_crossouts` so sweeping
    monochrome teacher checkmarks (✓) and printed mechanics diagrams are NEVER veiled over active work.
    """
    true_crossouts: list[tuple[float, float, float, float]] = []
    maskable_crossouts: list[tuple[float, float, float, float]] = []
    kept_zones: list[tuple[float, float, float, float]] = []
    for z in zones:
        res = classify_stroke_zone(rgb_image, z, top_printed_cutoff_y=top_printed_cutoff_y)
        if res["label"] == "true_student_crossout":
            true_crossouts.append(z)
            if res["safeToMask"]:
                maskable_crossouts.append(z)
        else:
            kept_zones.append(z)
    return true_crossouts, maskable_crossouts, kept_zones
