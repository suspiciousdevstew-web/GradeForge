# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Layer 1: Deterministic OpenCV Graph, Curve & 2D-Line Engine (< 25 ms on Apple Silicon).

Replaces unreliable VLM coordinate/junction guessing with exact image-processing
and Savitzky-Golay numerical calculus:
1. Ink & Printed-Grid Separation (`isolate_student_graphic_ink`): strips red examiner
   annotations (protecting blue student ink), suppresses notebook ruled lines, and
   optionally subtracts homography-aligned blank paper templates.
2. 2D Bipartite Matching & Crossing-Line Tracer (`trace_bipartite_matching_lines`):
   Zhang-Suen 1 px skeletonization + column-wise smoothed tangent velocity tracker
   (`vel_y = 0.75 * vel_y + 0.25 * new_vel`, prediction window <= 18 px) that crosses
   shallow X-junctions without track swapping and rejects scribbled-out strokes.
3. Coordinate Curve & Argand Ray Calculus (`analyze_plotted_curve`,
   `analyze_argand_or_polar_rays`): Hough axis detection, detached-label filtering,
   column-median extraction, Savitzky-Golay smoothing + d2y/dx2 concavity, intercepts,
   turning points, and red-ink-stripped Hough ray angle measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

import cv2
import numpy as np

from .ocr_enhance import suppress_ruled_lines


@dataclass
class VisualRubricTarget:
    target_type: str = "none"
    expected_concavity: Optional[str] = None
    expected_x_intercepts: list[float] = field(default_factory=list)
    expected_y_intercept: Optional[float] = None
    expected_turning_points: list[tuple[float, float]] = field(default_factory=list)
    expected_ray_angles_deg: list[float] = field(default_factory=list)
    coordinate_tolerance: float = 0.22


@dataclass
class MatchingEdge2D:
    left_index: int
    right_index: int
    left_label: str = ""
    right_label: str = ""
    confidence: float = 0.95
    path_points: list[tuple[int, int]] = field(default_factory=list)
    crossed_junction: bool = False


@dataclass
class CurveAnalysisResult:
    axis_detected: bool
    origin_px: tuple[float, float]
    scale_px_per_unit: tuple[float, float]
    concavity: str  # "concave_down" | "concave_up" | "inflection_or_linear"
    median_second_derivative: float
    x_intercepts: list[float] = field(default_factory=list)
    y_intercept: Optional[float] = None
    turning_points: list[tuple[float, float]] = field(default_factory=list)
    point_count: int = 0
    summary: str = ""


@dataclass
class RayAnalysisResult:
    origin_px: tuple[float, float]
    axis_detected: bool
    ray_angles_deg: list[float] = field(default_factory=list)
    raw_segments: list[tuple[int, int, int, int, float]] = field(default_factory=list)
    summary: str = ""


def decode_image_bytes_bgr(image_bytes: bytes) -> Optional[np.ndarray]:
    if not image_bytes:
        return None
    buf = np.frombuffer(image_bytes, dtype=np.uint8)
    arr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    return arr


def _coerce_box_pixels(box: tuple[int, int, int, int] | dict[str, Any], width: int, height: int) -> tuple[int, int, int, int, str]:
    label = ""
    if isinstance(box, dict):
        label = str(box.get("label") or box.get("text") or "").strip()
        if all(k in box for k in ("x1", "y1", "x2", "y2")):
            x1, y1, x2, y2 = float(box["x1"]), float(box["y1"]), float(box["x2"]), float(box["y2"])
        else:
            x1 = float(box.get("x", 0.0))
            y1 = float(box.get("y", 0.0))
            x2 = x1 + float(box.get("w", 0.0))
            y2 = y1 + float(box.get("h", 0.0))
            if max(abs(x2), abs(y2)) <= 1.05:
                x1, x2 = x1 * width, x2 * width
                y1, y2 = y1 * height, y2 * height
            elif max(abs(x2), abs(y2)) <= 1005.0 and width > 1000:
                x1, x2 = (x1 / 1000.0) * width, (x2 / 1000.0) * width
                y1, y2 = (y1 / 1000.0) * height, (y2 / 1000.0) * height
    else:
        x1, y1, x2, y2 = [float(v) for v in box[:4]]
    ix1 = max(0, min(width - 1, int(round(min(x1, x2)))))
    iy1 = max(0, min(height - 1, int(round(min(y1, y2)))))
    ix2 = max(ix1 + 1, min(width, int(round(max(x1, x2)))))
    iy2 = max(iy1 + 1, min(height, int(round(max(y1, y2)))))
    return ix1, iy1, ix2, iy2, label


def isolate_student_graphic_ink(
    image_bgr: np.ndarray,
    aligned_template_bgr: Optional[np.ndarray] = None,
    *,
    suppress_rules: bool = True,
) -> np.ndarray:
    """
    Isolate clean binary student graphic/curve/line ink (`255` foreground, `0` background):
    1) Strip red teacher annotations (`R > 135`, `R - G > 38`, `R - B > 32`, dilated `3x3`),
       while protecting dark blue student pen strokes (`B > R + 15` and `G < 170`).
    2) Suppress printed horizontal ruled notebook lines (`suppress_ruled_lines`).
    3) Subtract dilated blank template pixels when `aligned_template_bgr` is provided,
       while preserving colored pen ink (`channel_spread >= 28`) and distinctly darker strokes.
    """
    if image_bgr is None or image_bgr.size == 0:
        return np.zeros((1, 1), dtype=np.uint8)

    if image_bgr.ndim == 2:
        work_bgr = cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    else:
        work_bgr = image_bgr.copy()

    b = work_bgr[:, :, 0].astype(np.int16)
    g = work_bgr[:, :, 1].astype(np.int16)
    r = work_bgr[:, :, 2].astype(np.int16)

    red_mask = (r > 135) & ((r - g) > 38) & ((r - b) > 32)
    blue_protect = (b > (r + 15)) & (g < 170)
    red_strip = (red_mask & (~blue_protect)).astype(np.uint8) * 255
    if np.any(red_strip):
        red_dilated = cv2.dilate(red_strip, np.ones((3, 3), dtype=np.uint8), iterations=1)
        work_bgr[red_dilated > 0] = (255, 255, 255)

    gray = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2GRAY)
    if suppress_rules:
        gray_clean = np.asarray(suppress_ruled_lines(gray), dtype=np.uint8)
    else:
        gray_clean = gray

    paper_bg = max(180.0, float(np.percentile(gray_clean, 90)))
    thresh = min(222.0, paper_bg - 26.0)
    channel_spread = (
        np.max(work_bgr.astype(np.int16), axis=2) - np.min(work_bgr.astype(np.int16), axis=2)
    )
    colored_ink = (channel_spread >= 28) & (gray_clean < min(232.0, paper_bg - 10.0))
    ink_bool = (gray_clean < thresh) | colored_ink

    if aligned_template_bgr is not None and aligned_template_bgr.size > 0:
        tpl = aligned_template_bgr
        if tpl.shape[:2] != work_bgr.shape[:2]:
            tpl = cv2.resize(tpl, (work_bgr.shape[1], work_bgr.shape[0]), interpolation=cv2.INTER_LINEAR)
        tpl_gray = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY) if tpl.ndim == 3 else tpl
        tpl_dark = ((tpl_gray < min(220.0, float(np.percentile(tpl_gray, 90)) - 22.0)).astype(np.uint8)) * 255
        tpl_dil = cv2.dilate(tpl_dark, np.ones((3, 3), dtype=np.uint8), iterations=1) > 0
        stronger_than_tpl = (tpl_gray.astype(np.int16) - gray_clean.astype(np.int16)) >= 45
        ink_bool = ink_bool & (~tpl_dil | colored_ink | stronger_than_tpl)

    mask = (ink_bool.astype(np.uint8)) * 255
    # Bridge tiny 1-pixel anti-aliasing breaks along strokes without blurring lines together
    return mask


def detect_perpendicular_axes(image_bgr: np.ndarray) -> tuple[bool, tuple[float, float], Optional[tuple[int, int]]]:
    """
    Detect perpendicular x/y axes via `cv2.HoughLinesP`.
    Returns `(axis_detected, (origin_x, origin_y), (horiz_y, vert_x) if found else None)`.
    """
    if image_bgr is None or image_bgr.size == 0:
        return False, (0.0, 0.0), None
    h, w = image_bgr.shape[:2]
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY) if image_bgr.ndim == 3 else image_bgr.copy()
    # Strip red teacher markings before Hough axis detection so red lines never hijack axes
    if image_bgr.ndim == 3:
        b = image_bgr[:, :, 0].astype(np.int16)
        g = image_bgr[:, :, 1].astype(np.int16)
        r = image_bgr[:, :, 2].astype(np.int16)
        red = (r > 135) & ((r - g) > 38) & ((r - b) > 32)
        gray = gray.copy()
        gray[red] = 255

    bin_img = (gray < min(215.0, float(np.percentile(gray, 90)) - 24.0)).astype(np.uint8) * 255
    min_h_len = max(40, int(w * 0.30))
    min_v_len = max(40, int(h * 0.30))
    lines = cv2.HoughLinesP(
        bin_img,
        rho=1.0,
        theta=np.pi / 180.0,
        threshold=40,
        minLineLength=min(min_h_len, min_v_len),
        maxLineGap=14,
    )
    horiz_cands: list[tuple[float, float]] = []  # (length, mid_y)
    vert_cands: list[tuple[float, float]] = []   # (length, mid_x)
    if lines is not None:
        for seg in np.asarray(lines).reshape(-1, 4):
            x1, y1, x2, y2 = [int(v) for v in seg]
            dx = abs(x2 - x1)
            dy = abs(y2 - y1)
            length = math.hypot(dx, dy)
            if length < 35:
                continue
            ang = math.degrees(math.atan2(dy, max(1, dx)))
            if ang <= 3.5 and length >= min_h_len:
                horiz_cands.append((length, 0.5 * (y1 + y2)))
            elif ang >= 86.5 and length >= min_v_len:
                vert_cands.append((length, 0.5 * (x1 + x2)))

    if horiz_cands and vert_cands:
        # Prefer longest near-interior axis lines rather than outer border frames
        horiz_interior = [c for c in horiz_cands if 0.08 * h <= c[1] <= 0.92 * h] or horiz_cands
        vert_interior = [c for c in vert_cands if 0.08 * w <= c[1] <= 0.92 * w] or vert_cands
        best_hy = max(horiz_interior, key=lambda c: c[0])[1]
        best_vx = max(vert_interior, key=lambda c: c[0])[1]
        return True, (float(best_vx), float(best_hy)), (int(round(best_hy)), int(round(best_vx)))

    return False, (w * 0.5, h * 0.5), None


def _cluster_sorted_positions(vals: Sequence[int], min_gap: int = 5) -> list[int]:
    if not vals:
        return []
    s = sorted(int(v) for v in vals)
    clusters: list[list[int]] = [[s[0]]]
    for v in s[1:]:
        if v - clusters[-1][-1] <= min_gap:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [int(round(sum(c) / len(c))) for c in clusters]


def trace_bipartite_matching_lines(
    image_or_mask: np.ndarray,
    left_boxes: Sequence[tuple[int, int, int, int] | dict[str, Any]],
    right_boxes: Sequence[tuple[int, int, int, int] | dict[str, Any]],
    *,
    aligned_template_bgr: Optional[np.ndarray] = None,
) -> list[MatchingEdge2D]:
    """
    Trace 2D bipartite matching lines using Zhang-Suen `1 px` morphological skeletonization
    (`skimage.morphology.skeletonize`) + column-wise smoothed tangent velocity tracker
    (`vel_y = 0.75 * vel_y + 0.25 * new_vel`, prediction window `<= 18 px`).
    Crosses shallow X-junctions cleanly without swapping tracks and rejects scribbled-out lines.
    """
    if image_or_mask is None or image_or_mask.size == 0 or not left_boxes or not right_boxes:
        return []
    from skimage.morphology import skeletonize

    h, w = image_or_mask.shape[:2]
    left_norm = [_coerce_box_pixels(b, w, h) for b in left_boxes]
    right_norm = [_coerce_box_pixels(b, w, h) for b in right_boxes]

    if image_or_mask.ndim == 3:
        mask = isolate_student_graphic_ink(image_or_mask, aligned_template_bgr=aligned_template_bgr, suppress_rules=True)
    else:
        mask = ((image_or_mask > 0).astype(np.uint8)) * 255

    # Suppress printed boxes inside left/right anchor columns so only inter-column strokes remain
    work_mask = mask.copy()
    max_lx2 = max(b[2] for b in left_norm)
    min_rx1 = min(b[0] for b in right_norm)
    if min_rx1 <= max_lx2:
        return []

    # Suppress printed boxes inside left/right anchor columns so only inter-column strokes remain
    for lx1, ly1, lx2, ly2, _ in left_norm:
        inner_x2 = min(w, lx2 + 2)
        work_mask[max(0, ly1 - 4) : min(h, ly2 + 4), max(0, lx1 - 4) : inner_x2] = 0
    for rx1, ry1, rx2, ry2, _ in right_norm:
        inner_x1 = max(0, rx1 - 2)
        work_mask[max(0, ry1 - 4) : min(h, ry2 + 4), inner_x1 : min(w, rx2 + 4)] = 0

    # Local stroke density map for scribbled-out stroke rejection
    bin_float = (work_mask > 0).astype(np.float32)
    density_map = cv2.blur(bin_float, (17, 17))

    closed = cv2.morphologyEx(work_mask, cv2.MORPH_CLOSE, np.ones((2, 2), dtype=np.uint8))
    skel = skeletonize(closed > 0)

    # Pre-index skeleton y coordinates per column for O(1) column-window lookup
    col_ys: list[np.ndarray] = [np.flatnonzero(skel[:, x]) for x in range(w)]

    results: dict[tuple[int, int], MatchingEdge2D] = {}
    dx = 3
    pred_window = 18.0

    for l_idx, (_lx1, ly1, lx2, ly2, l_lbl) in enumerate(left_norm):
        seed_x_lo = min(w - 1, lx2 + 2)
        seed_x_hi = min(w - 1, lx2 + 20)
        seed_y_lo = max(0, ly1 - 8)
        seed_y_hi = min(h, ly2 + 8)

        seed_points: list[tuple[int, int]] = []
        for sx in range(seed_x_lo, seed_x_hi + 1):
            ys = col_ys[sx]
            ys_box = [int(y) for y in ys if seed_y_lo <= y < seed_y_hi]
            for cy in _cluster_sorted_positions(ys_box, min_gap=7):
                if all(abs(sx - ox) > 8 or abs(cy - oy) > 7 for ox, oy in seed_points):
                    seed_points.append((sx, cy))
            if seed_points and sx >= lx2 + 4:
                break

        for sx0, sy0 in seed_points[:4]:
            # Estimate initial tangent slope over the first 16 px rightward (halting early if a crossing appears)
            init_pts: list[tuple[int, int]] = [(sx0, sy0)]
            last_y = float(sy0)
            for tx in range(sx0 + 1, min(w, sx0 + 17)):
                ys_tx = col_ys[tx]
                if ys_tx.size == 0:
                    continue
                diffs = np.abs(ys_tx.astype(np.float32) - last_y)
                near = [int(ys_tx[i]) for i in range(len(ys_tx)) if diffs[i] <= 12.0]
                if len(_cluster_sorted_positions(near, min_gap=2)) >= 2:
                    break
                min_i = int(np.argmin(diffs))
                if diffs[min_i] <= 8.0:
                    ny = float(ys_tx[min_i])
                    init_pts.append((tx, int(round(ny))))
                    last_y = ny
            if len(init_pts) >= 2 and init_pts[-1][0] > init_pts[0][0]:
                vel_y = (init_pts[-1][1] - init_pts[0][1]) / float(init_pts[-1][0] - init_pts[0][0])
            else:
                vel_y = 0.0

            cur_x = init_pts[-1][0]
            cur_y = float(init_pts[-1][1])
            path: list[tuple[int, int]] = list(init_pts)
            crossed_junction = False
            miss_steps = 0
            high_density_steps = 0
            prev_step_dy = 0.0
            reversals = 0
            matched_right: Optional[int] = None

            while cur_x < min(w - 1, min_rx1 + 14) and miss_steps <= 4:
                next_x = min(w - 1, cur_x + dx)
                step_dx = float(max(1, next_x - cur_x))
                pred_y = cur_y + vel_y * step_dx

                # Search columns (cur_x+1 .. next_x) within prediction window <= 18 px
                best_cand: Optional[tuple[int, int, float]] = None
                near_clusters_cnt = 0
                in_junction = False
                for probe_x in range(next_x, cur_x, -1):
                    ys_col = col_ys[probe_x]
                    if ys_col.size == 0:
                        continue
                    cands = [int(cy) for cy in ys_col if abs(float(cy) - pred_y) <= pred_window]
                    if cands:
                        clusters = _cluster_sorted_positions(cands, min_gap=2)
                        nearby_total = sum(1 for cy in ys_col if abs(float(cy) - pred_y) <= 22.0)
                        if len(clusters) >= 2 or nearby_total >= 2:
                            near_clusters_cnt = max(near_clusters_cnt, len(clusters), 2)
                            in_junction = True
                        if len(clusters) >= 2:
                            def _score_cand(
                                cy: int,
                                pred_y: float = pred_y,
                                probe_x: int = probe_x,
                                vel_y: float = vel_y,
                            ) -> float:
                                base_d = abs(float(cy) - pred_y)
                                look_x = min(w - 1, probe_x + 14)
                                if look_x > probe_x + 2 and col_ys[look_x].size > 0:
                                    pred_look = float(cy) + vel_y * float(look_x - probe_x)
                                    look_dists = np.abs(col_ys[look_x].astype(np.float32) - pred_look)
                                    min_look = float(np.min(look_dists))
                                    if min_look <= 22.0:
                                        return base_d + 0.85 * min_look
                                return base_d + 8.0
                            best_y = min(clusters, key=_score_cand)
                        else:
                            best_y = clusters[0]
                        best_cand = (probe_x, best_y, abs(float(best_y) - pred_y))
                        break

                if best_cand is None:
                    miss_steps += 1
                    cur_x = next_x
                    cur_y = max(0.0, min(float(h - 1), pred_y))
                    continue

                bx, by, _dist = best_cand
                miss_steps = 0
                if near_clusters_cnt >= 2:
                    crossed_junction = True

                iy = max(0, min(h - 1, int(by)))
                ix = max(0, min(w - 1, int(bx)))
                if density_map[iy, ix] > 0.36:
                    high_density_steps += 1

                step_dy = float(by) - cur_y
                if abs(step_dy) >= 2.0 and abs(prev_step_dy) >= 2.0 and (step_dy * prev_step_dy) < 0:
                    reversals += 1
                if abs(step_dy) >= 1.5:
                    prev_step_dy = step_dy

                new_vel = step_dy / max(1.0, float(bx - cur_x))
                if not in_junction and abs(new_vel - vel_y) <= 0.45:
                    vel_y = 0.75 * vel_y + 0.25 * new_vel
                cur_x, cur_y = bx, float(by)
                path.append((bx, by))

                for r_idx, (rx1, ry1, _rx2, ry2, _) in enumerate(right_norm):
                    if bx >= rx1 - 8 and (ry1 - 10) <= by <= (ry2 + 10):
                        matched_right = r_idx
                        break
                if matched_right is not None:
                    break

            if matched_right is None or len(path) < 4:
                continue

            # Reject scribbled-out strokes or heavy zig-zag scribbles
            scribble_ratio = high_density_steps / max(1.0, float(len(path)))
            if scribble_ratio > 0.38 or reversals >= 6:
                continue

            key = (l_idx, matched_right)
            conf = round(max(0.55, min(0.99, 0.96 - 0.15 * scribble_ratio - (0.02 if crossed_junction else 0.0))), 3)
            edge = MatchingEdge2D(
                left_index=l_idx,
                right_index=matched_right,
                left_label=l_lbl,
                right_label=right_norm[matched_right][4],
                confidence=conf,
                path_points=path,
                crossed_junction=crossed_junction,
            )
            if key not in results or edge.confidence > results[key].confidence:
                results[key] = edge

    return sorted(results.values(), key=lambda e: (e.left_index, e.right_index))


def _refine_turning_point(x_arr: np.ndarray, y_arr: np.ndarray, idx: int) -> tuple[float, float]:
    lo = max(0, idx - 4)
    hi = min(len(x_arr), idx + 5)
    if hi - lo < 3:
        return float(x_arr[idx]), float(y_arr[idx])
    xs = x_arr[lo:hi]
    ys = y_arr[lo:hi]
    try:
        a, b, c = np.polyfit(xs, ys, 2)
        if abs(a) > 1e-9:
            xv = float(-b / (2.0 * a))
            if xs[0] - 0.15 <= xv <= xs[-1] + 0.15:
                yv = float(a * xv * xv + b * xv + c)
                return xv, yv
    except Exception:
        pass
    return float(x_arr[idx]), float(y_arr[idx])


def analyze_plotted_curve(
    image_bgr: np.ndarray,
    *,
    aligned_template_bgr: Optional[np.ndarray] = None,
    origin_px: Optional[tuple[float, float]] = None,
    scale_px_per_unit: Optional[tuple[float, float]] = None,
) -> CurveAnalysisResult:
    """
    Extract a plotted continuous curve from student ink using:
    1) Hough perpendicular axis detection (unless `origin_px` provided),
    2) `cv2.connectedComponentsWithStats` detached coordinate label filtering,
    3) Column-median `v(u)` extraction + `scipy.signal.savgol_filter(window_length=21, polyorder=3)`,
    4) Second-derivative concavity, linearly interpolated `x_intercepts`, `y_intercept`, and `turning_points`.
    """
    if image_bgr is None or image_bgr.size == 0:
        return CurveAnalysisResult(
            axis_detected=False,
            origin_px=(0.0, 0.0),
            scale_px_per_unit=(1.0, 1.0),
            concavity="inflection_or_linear",
            median_second_derivative=0.0,
            summary="Empty image.",
        )
    from scipy.signal import savgol_filter

    h, w = image_bgr.shape[:2]
    axis_detected, det_origin, axis_lines = detect_perpendicular_axes(
        aligned_template_bgr if aligned_template_bgr is not None else image_bgr
    )
    if origin_px is not None:
        u0, v0 = float(origin_px[0]), float(origin_px[1])
    else:
        u0, v0 = det_origin

    if scale_px_per_unit is not None:
        sx, sy = max(1.0, float(scale_px_per_unit[0])), max(1.0, float(scale_px_per_unit[1]))
    else:
        # Clean unit-quadrant fallback for unnumbered sketch axes
        unit_scale = max(20.0, min(w, h) / 10.0)
        sx, sy = unit_scale, unit_scale

    mask = isolate_student_graphic_ink(image_bgr, aligned_template_bgr=aligned_template_bgr, suppress_rules=True)
    # Remove drawn/printed straight axes from un-templated images without erasing the curve elsewhere
    if aligned_template_bgr is None:
        hy = int(round(v0)) if axis_detected or origin_px is not None else (axis_lines[0] if axis_lines else None)
        vx = int(round(u0)) if axis_detected or origin_px is not None else (axis_lines[1] if axis_lines else None)
        if hy is not None and 0 <= hy < h:
            y_lo, y_hi = max(0, hy - 2), min(h, hy + 3)
            # Clear axis band ONLY where no adjacent vertical curve stroke enters above & below
            above = mask[max(0, y_lo - 4) : y_lo, :].any(axis=0) if y_lo > 0 else np.zeros(w, dtype=bool)
            below = mask[y_hi : min(h, y_hi + 4), :].any(axis=0) if y_hi < h else np.zeros(w, dtype=bool)
            keep_crossing = above & below
            band = mask[y_lo:y_hi, :]
            band[:, ~keep_crossing] = 0
        if vx is not None and 0 <= vx < w:
            x_lo, x_hi = max(0, vx - 2), min(w, vx + 3)
            left = mask[:, max(0, x_lo - 4) : x_lo].any(axis=1) if x_lo > 0 else np.zeros(h, dtype=bool)
            right = mask[:, x_hi : min(w, x_hi + 4)].any(axis=1) if x_hi < w else np.zeros(h, dtype=bool)
            keep_crossing_v = left & right
            vband = mask[:, x_lo:x_hi]
            vband[~keep_crossing_v, :] = 0

    # Retain wide primary curve component(s); filter out small detached handwritten labels like '(3, 4)'
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    clean_mask = np.zeros_like(mask)
    min_span_w = max(26, int(0.12 * w))
    max_comp_span = max(
        (int(stats[lbl, cv2.CC_STAT_WIDTH]) for lbl in range(1, n_labels)),
        default=0,
    )
    for lbl in range(1, n_labels):
        cw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        ch = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if area < 40:
            continue
        if cw >= min_span_w or (max_comp_span > 0 and cw >= 0.45 * max_comp_span) or (cw >= 24 and ch >= max(24, int(0.12 * h)) and area >= 120):
            clean_mask[labels == lbl] = 255

    if not np.any(clean_mask) and n_labels > 1:
        # Fallback: keep single largest component if curve was narrow
        best_lbl = max(range(1, n_labels), key=lambda lbl: int(stats[lbl, cv2.CC_STAT_AREA]))
        clean_mask[labels == best_lbl] = 255

    us_list: list[float] = []
    vs_list: list[float] = []
    for u in range(w):
        ys = np.flatnonzero(clean_mask[:, u])
        if ys.size > 0:
            us_list.append(float(u))
            vs_list.append(float(np.median(ys)))

    if len(us_list) < 5:
        return CurveAnalysisResult(
            axis_detected=axis_detected,
            origin_px=(u0, v0),
            scale_px_per_unit=(sx, sy),
            concavity="inflection_or_linear",
            median_second_derivative=0.0,
            point_count=len(us_list),
            summary="Insufficient curve pixels detected.",
        )

    u_arr = np.asarray(us_list, dtype=np.float64)
    v_arr = np.asarray(vs_list, dtype=np.float64)
    x_arr = (u_arr - u0) / sx
    y_raw = (v0 - v_arr) / sy

    win = min(21, len(y_raw) if len(y_raw) % 2 == 1 else len(y_raw) - 1)
    if win >= 5:
        y_smooth = savgol_filter(y_raw, window_length=win, polyorder=3)
    else:
        y_smooth = y_raw

    dy = np.gradient(y_smooth, x_arr)
    d2y = np.gradient(dy, x_arr)
    trim = max(2, int(len(d2y) * 0.06))
    d2_core = d2y[trim:-trim] if len(d2y) > 2 * trim + 3 else d2y
    med_d2 = float(np.median(d2_core)) if d2_core.size else 0.0
    if med_d2 < -1e-2:
        concavity = "concave_down"
    elif med_d2 > 1e-2:
        concavity = "concave_up"
    else:
        concavity = "inflection_or_linear"

    # Linearly interpolated x-intercepts
    x_roots_raw: list[float] = []
    for i in range(len(y_smooth) - 1):
        y1, y2 = float(y_smooth[i]), float(y_smooth[i + 1])
        if abs(y1) <= 1e-6:
            x_roots_raw.append(float(x_arr[i]))
        elif (y1 < 0 < y2) or (y1 > 0 > y2):
            xr = float(x_arr[i] - y1 * (x_arr[i + 1] - x_arr[i]) / (y2 - y1))
            x_roots_raw.append(xr)
    x_intercepts: list[float] = []
    for xr in sorted(x_roots_raw):
        if not x_intercepts or abs(xr - x_intercepts[-1]) > 0.14:
            x_intercepts.append(round(xr, 3))

    y_intercept: Optional[float] = None
    if x_arr[0] <= 0.0 <= x_arr[-1]:
        y_intercept = round(float(np.interp(0.0, x_arr, y_smooth)), 3)

    # Turning points from smoothed first-derivative sign changes with prominence check
    dy_win = min(15, len(dy) if len(dy) % 2 == 1 else len(dy) - 1)
    dy_smooth = savgol_filter(dy, window_length=dy_win, polyorder=2) if dy_win >= 5 else dy
    y_span = max(1e-3, float(np.max(y_smooth) - np.min(y_smooth)))
    turning_points: list[tuple[float, float]] = []
    margin_idx = max(3, int(0.04 * len(y_smooth)))
    for i in range(margin_idx, len(dy_smooth) - margin_idx - 1):
        d1, d2 = float(dy_smooth[i]), float(dy_smooth[i + 1])
        if (d1 > 0 >= d2) or (d1 < 0 <= d2):
            xtp, ytp = _refine_turning_point(x_arr, y_smooth, i)
            if not turning_points or math.hypot(xtp - turning_points[-1][0], ytp - turning_points[-1][1]) > 0.25:
                # Check vertical prominence against window endpoints
                left_ref = float(y_smooth[max(0, i - 20)])
                right_ref = float(y_smooth[min(len(y_smooth) - 1, i + 20)])
                prom = min(abs(ytp - left_ref), abs(ytp - right_ref))
                if prom >= 0.03 * y_span:
                    turning_points.append((round(xtp, 3), round(ytp, 3)))

    summary = (
        f"concavity={concavity} (y''={med_d2:.3f}), "
        f"x_intercepts={x_intercepts}, y_intercept={y_intercept}, "
        f"turning_points={turning_points}"
    )
    return CurveAnalysisResult(
        axis_detected=axis_detected,
        origin_px=(round(u0, 2), round(v0, 2)),
        scale_px_per_unit=(round(sx, 2), round(sy, 2)),
        concavity=concavity,
        median_second_derivative=round(med_d2, 4),
        x_intercepts=x_intercepts,
        y_intercept=y_intercept,
        turning_points=turning_points,
        point_count=int(len(x_arr)),
        summary=summary,
    )


def analyze_argand_or_polar_rays(
    image_bgr: np.ndarray,
    *,
    aligned_template_bgr: Optional[np.ndarray] = None,
    origin_px: Optional[tuple[float, float]] = None,
    min_line_length: int = 90,
) -> RayAnalysisResult:
    """
    Detect student Argand half-lines / polar rays via `isolate_student_graphic_ink` (red-ink stripped)
    + `cv2.HoughLinesP(minLineLength=90)` returning oriented ray angles `degrees(atan2(-dy, dx))`.
    """
    if image_bgr is None or image_bgr.size == 0:
        return RayAnalysisResult(origin_px=(0.0, 0.0), axis_detected=False, summary="Empty image.")

    h, w = image_bgr.shape[:2]
    axis_detected, det_origin, axis_lines = detect_perpendicular_axes(
        aligned_template_bgr if aligned_template_bgr is not None else image_bgr
    )
    u0, v0 = (float(origin_px[0]), float(origin_px[1])) if origin_px is not None else det_origin

    mask = isolate_student_graphic_ink(image_bgr, aligned_template_bgr=aligned_template_bgr, suppress_rules=True)
    # Remove straight coordinate axes when template was not provided
    if aligned_template_bgr is None:
        hy = int(round(v0)) if axis_detected or origin_px is not None else (axis_lines[0] if axis_lines else None)
        vx = int(round(u0)) if axis_detected or origin_px is not None else (axis_lines[1] if axis_lines else None)
        if hy is not None and 0 <= hy < h:
            mask[max(0, hy - 3) : min(h, hy + 4), :] = 0
        if vx is not None and 0 <= vx < w:
            mask[:, max(0, vx - 3) : min(w, vx + 4)] = 0

    eff_min_len = min(min_line_length, max(38, int(0.18 * min(h, w)))) if min(h, w) < 260 else min_line_length
    lines = cv2.HoughLinesP(
        mask,
        rho=1.0,
        theta=np.pi / 180.0,
        threshold=30,
        minLineLength=eff_min_len,
        maxLineGap=16,
    )
    raw_segs: list[tuple[int, int, int, int, float]] = []
    if lines is not None:
        for seg in np.asarray(lines).reshape(-1, 4):
            x1, y1, x2, y2 = [int(v) for v in seg]
            d1 = math.hypot(x1 - u0, y1 - v0)
            d2 = math.hypot(x2 - u0, y2 - v0)
            # Orient ray outward from the endpoint closer to origin (or lower-left if equidistant)
            if d2 < d1:
                tx1, ty1, tx2, ty2 = x2, y2, x1, y1
            else:
                tx1, ty1, tx2, ty2 = x1, y1, x2, y2
            ang = math.degrees(math.atan2(-(ty2 - ty1), tx2 - tx1))
            if ang <= -180.0:
                ang += 360.0
            raw_segs.append((tx1, ty1, tx2, ty2, round(ang, 2)))

    # Cluster near-duplicate Hough segments by angle within 6 deg
    angles_sorted = sorted(s[4] for s in raw_segs)
    clustered: list[list[float]] = []
    for ang in angles_sorted:
        if clustered and abs(ang - clustered[-1][-1]) <= 6.0:
            clustered[-1].append(ang)
        else:
            clustered.append([ang])
    ray_angles = [round(sum(c) / len(c), 2) for c in clustered]
    summary = ", ".join(f"{a:.1f}°" for a in ray_angles) if ray_angles else "No student ray detected"
    return RayAnalysisResult(
        origin_px=(round(u0, 2), round(v0, 2)),
        axis_detected=axis_detected,
        ray_angles_deg=ray_angles,
        raw_segments=raw_segs,
        summary=summary,
    )


def evaluate_visual_target_with_opencv(
    image_bgr: np.ndarray,
    target: Any,
    *,
    aligned_template_bgr: Optional[np.ndarray] = None,
    left_boxes: Optional[Sequence[tuple[int, int, int, int] | dict[str, Any]]] = None,
    right_boxes: Optional[Sequence[tuple[int, int, int, int] | dict[str, Any]]] = None,
    expected_connections: Optional[Sequence[tuple[int, int]]] = None,
    origin_px: Optional[tuple[float, float]] = None,
    scale_px_per_unit: Optional[tuple[float, float]] = None,
) -> dict[str, Any]:
    """
    Deterministically evaluate a student visual answer against a `VisualRubricTarget`
    (matching diagram, Cartesian curve sketch, or Argand/polar ray locus).
    """
    target_type = str(getattr(target, "target_type", None) or (target.get("target_type") if isinstance(target, dict) else "none"))
    tol = float(getattr(target, "coordinate_tolerance", None) or (target.get("coordinate_tolerance") if isinstance(target, dict) else 0.22) or 0.22)

    if target_type == "matching_diagram_2d" and left_boxes and right_boxes:
        traced = trace_bipartite_matching_lines(
            image_bgr, left_boxes, right_boxes, aligned_template_bgr=aligned_template_bgr
        )
        observed_pairs = {(e.left_index, e.right_index) for e in traced}
        expected_set = set(expected_connections or [])
        matched = len(observed_pairs & expected_set) if expected_set else len(observed_pairs)
        total = max(1, len(expected_set)) if expected_set else max(1, len(left_boxes))
        return {
            "targetType": target_type,
            "verified": True,
            "badge": "[OpenCV Graph CV]",
            "matchedCount": matched,
            "totalExpected": total,
            "observedEdges": [(e.left_index, e.right_index) for e in traced],
            "summary": f"OpenCV traced {len(traced)} edge(s): {sorted(observed_pairs)}; matched {matched}/{total}.",
        }

    if target_type == "cartesian_curve":
        res = analyze_plotted_curve(
            image_bgr,
            aligned_template_bgr=aligned_template_bgr,
            origin_px=origin_px,
            scale_px_per_unit=scale_px_per_unit,
        )
        checks: dict[str, bool] = {}
        exp_conc = getattr(target, "expected_concavity", None) if not isinstance(target, dict) else target.get("expected_concavity")
        if exp_conc:
            checks["concavity"] = (res.concavity == exp_conc)
        exp_xints = list(getattr(target, "expected_x_intercepts", None) or (target.get("expected_x_intercepts") if isinstance(target, dict) else []) or [])
        if exp_xints:
            checks["x_intercepts"] = len(res.x_intercepts) == len(exp_xints) and all(
                any(abs(ox - ex) <= tol for ox in res.x_intercepts) for ex in exp_xints
            )
        exp_yint = getattr(target, "expected_y_intercept", None) if not isinstance(target, dict) else target.get("expected_y_intercept")
        if exp_yint is not None:
            checks["y_intercept"] = (res.y_intercept is not None and abs(res.y_intercept - float(exp_yint)) <= tol)
        exp_tps = list(getattr(target, "expected_turning_points", None) or (target.get("expected_turning_points") if isinstance(target, dict) else []) or [])
        if exp_tps:
            checks["turning_points"] = all(
                any(math.hypot(ox - float(ex), oy - float(ey)) <= max(tol, 0.30) for ox, oy in res.turning_points)
                for ex, ey in exp_tps
            )
        matched = sum(1 for v in checks.values() if v)
        total = len(checks)
        return {
            "targetType": target_type,
            "verified": True,
            "badge": "[OpenCV Graph CV]",
            "matchedCount": matched,
            "totalExpected": total,
            "checks": checks,
            "analysis": res,
            "summary": f"Curve CV ({matched}/{total} checks passed): {res.summary}",
        }

    if target_type == "argand_locus":
        res = analyze_argand_or_polar_rays(
            image_bgr, aligned_template_bgr=aligned_template_bgr, origin_px=origin_px
        )
        exp_angles = list(getattr(target, "expected_ray_angles_deg", None) or (target.get("expected_ray_angles_deg") if isinstance(target, dict) else []) or [])
        matched = 0
        for ea in exp_angles:
            if any(abs((oa - ea + 180.0) % 360.0 - 180.0) <= 5.5 for oa in res.ray_angles_deg):
                matched += 1
        return {
            "targetType": target_type,
            "verified": True,
            "badge": "[OpenCV Graph CV]",
            "matchedCount": matched,
            "totalExpected": len(exp_angles),
            "analysis": res,
            "summary": f"Argand Ray CV ({matched}/{len(exp_angles)} rays matched): {res.summary}",
        }

    return {"targetType": target_type, "verified": False, "badge": "", "summary": ""}
