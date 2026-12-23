# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
100% On-Device Multi-Engine Hybrid OCR & Visual Extraction Pipeline.

Combines four complementary local engines with ZERO cloud image uploads:
1. Spatial Multi-OCR Ensemble (Apple Vision + RapidOCR ONNX + Bundled Tesseract + PyMuPDF Dual-Plane)
   for layout coordinates, printed-question header locking, crossed-out masking, and prose/box labels.
2. On-Device Offline VLM (`qwen3-vl-2b` primary + `glm-ocr-0.9b` formula/compound-fraction spotter via
   local `llama-server`) running independently on isolated, crossed-out-masked answer zones without
   noisy 1D OCR prompt poisoning (per Experiment 3A ablation findings).
3. Deterministic OpenCV `CV-C` Scientific Vision (grid-calibrated Savitzky-Golay curve calculus,
   red-ink-stripped Hough Argand rays, and Zhang-Suen `1 px` skeleton 2D crossing-line tracer)
   plus 2D organic chemistry vector/raster topology scanning.
4. Consensus Fusion producing clean, structured text/LaTeX + deterministic geometry diagnostics
   for downstream AI reasoning models while saving ~75–85% of cloud prompt tokens.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np
from PIL import Image

from .graph_cv import (
    analyze_argand_or_polar_rays,
    analyze_plotted_curve,
    decode_image_bytes_bgr,
    detect_perpendicular_axes,
)
from .handwriting_ocr import (
    _resolve_rubric_question_label,
    _subject_ocr_guidance,
    is_effectively_blank_handwriting,
    prepare_page_image_for_vision_ocr,
    synthesize_spatial_lines_from_segments,
)
from .local_vlm import (
    LOCAL_VLM_MANAGER,
    LOCAL_VLM_PROFILES,
    is_local_vlm_profile_ready,
    resolve_llama_mtmd_cli_binary,
    resolve_llama_server_binary,
    seed_existing_local_models,
)
from .logging_utils import log
from .ocr_enhance import (
    crop_upscaled_compound_fraction_png,
    mask_crossed_out_boxes_for_vlm_png,
    reconstruct_layout_from_boxes,
    run_apple_vision_ocr,
    run_on_device_ensemble_ocr,
    sanitize_bogus_kana_in_math_ocr,
)
from .precision import normalize_question_key
from .rubric import (
    extract_answer_evidence_text,
    is_holistic_criterion_rubric,
    split_question_hierarchy,
)
from .schemas import RubricItem
from .utils import emit_progress


_ON_DEVICE_VLM_OCR_CACHE: dict[tuple[str, str, tuple[str, ...]], str] = {}


def _is_running_unit_tests() -> bool:
    if (
        os.environ.get("GRADEFORGE_IGNORE_BUNDLED_KEYS", "").strip().lower() in {"1", "true", "yes", "on"}
        and not os.environ.get("GRADEFORGE_PACKAGED_APP")
        and not os.environ.get("GRADEFORGE_SHAREABLE_BUILD")
    ):
        return True
    if "_pytest" in sys.modules:
        return True
    main_mod = sys.modules.get("__main__")
    main_pkg = str(getattr(main_mod, "__package__", "") or "").lower()
    main_file = str(getattr(main_mod, "__file__", "") or "").replace("\\", "/").lower()
    if main_pkg == "unittest" or "/unittest/" in main_file or Path(main_file).name.startswith("test_"):
        return True
    for arg in sys.argv[:3]:
        norm = str(arg or "").replace("\\", "/").lower()
        name = Path(norm).name
        if name in {"unittest", "pytest"} or name.startswith("test_") or "/unittest/" in norm:
            return True
    return False


def _allow_local_vlm_runtime() -> bool:
    """Allow local llama-server VLM in production & benchmarks; keep unit tests fast/hermetic unless opted in."""
    if os.environ.get("GRADEFORGE_DISABLE_LOCAL_OCR_VLM", "").strip().lower() in {"1", "true", "yes", "on"}:
        return False
    if os.environ.get("GRADEFORGE_ENABLE_LOCAL_OCR_VLM_IN_TESTS", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if _is_running_unit_tests():
        return False
    return (resolve_llama_server_binary() is not None) or (resolve_llama_mtmd_cli_binary() is not None)


def resolve_on_device_ocr_vlm_profile() -> Optional[str]:
    """Return the preferred ready local GGUF VLM profile for on-device OCR (`qwen3-vl-2b` -> `glm-ocr-0.9b` -> `qwen3-vl-4b`)."""
    if not _allow_local_vlm_runtime():
        return None
    preferred = os.environ.get("GRADEFORGE_LOCAL_OCR_VLM", "qwen3-vl-2b").strip().lower()
    order = [preferred] if preferred in LOCAL_VLM_PROFILES else []
    for cand in ("qwen3-vl-2b", "glm-ocr-0.9b", "qwen3-vl-4b"):
        if cand not in order:
            order.append(cand)
    for pid in order:
        if is_local_vlm_profile_ready(pid):
            return pid
    try:
        seed_existing_local_models()
    except Exception:
        pass
    for pid in order:
        if is_local_vlm_profile_ready(pid):
            return pid
    return None


def _ocr_single_crop_ensemble(pil_rgb: Image.Image) -> str:
    """Read short printed/handwritten text inside a small crop using on-device Apple Vision + RapidOCR + Tesseract."""
    try:
        obs = run_on_device_ensemble_ocr(pil_rgb)
        if obs:
            full_txt, _conf, _wc = reconstruct_layout_from_boxes(obs)
            cleaned = " ".join(str(full_txt or "").split()).strip()
            if cleaned:
                return cleaned
    except Exception:
        pass
    try:
        v_txt, _v_conf, _v_wc = run_apple_vision_ocr(pil_rgb)
        return " ".join(str(v_txt or "").split()).strip()
    except Exception:
        return ""


def analyze_calibrated_curve_on_device(image_bytes: bytes) -> Optional[dict[str, Any]]:
    """
    Auto-calibrate printed grid periodicity `(sx, sy)` + blue/dark curve ink extraction
    and compute Savitzky-Golay concavity, x-intercepts, y-intercept, and turning/peak vertex.
    """
    bgr = decode_image_bytes_bgr(image_bytes)
    if bgr is None or bgr.size == 0:
        return None
    h, w = bgr.shape[:2]
    axis_ok, (u0, v0), _ = detect_perpendicular_axes(bgr)
    if not axis_ok:
        return None

    b_ch = bgr[:, :, 0].astype(np.int16)
    r_ch = bgr[:, :, 2].astype(np.int16)
    blue_mask = ((b_ch - r_ch) >= 28) & (b_ch > 90)

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    grid_gray = gray.copy()
    grid_gray[blue_mask] = 255
    grid_gray[grid_gray < 150] = 255
    y_pad = min(50, h // 6)
    x_pad = min(50, w // 6)
    col_mean = grid_gray[y_pad : max(y_pad + 10, h - y_pad), :].mean(axis=0)
    row_mean = grid_gray[:, x_pad : max(x_pad + 10, w - x_pad)].mean(axis=1)

    v_grid = [
        x
        for x in range(16, len(col_mean) - 16)
        if col_mean[x] < col_mean[x - 4 : x + 5].mean() - 1.5 and col_mean[x] == col_mean[x - 6 : x + 7].min()
    ]
    h_grid = [
        y
        for y in range(16, len(row_mean) - 16)
        if row_mean[y] < row_mean[y - 4 : y + 5].mean() - 1.5 and row_mean[y] == row_mean[y - 6 : y + 7].min()
    ]
    v_diffs = [v_grid[i + 1] - v_grid[i] for i in range(len(v_grid) - 1) if 22 <= (v_grid[i + 1] - v_grid[i]) <= 220]
    h_diffs = [h_grid[i + 1] - h_grid[i] for i in range(len(h_grid) - 1) if 22 <= (h_grid[i + 1] - h_grid[i]) <= 220]

    scale_arg: Optional[tuple[float, float]] = None
    if len(v_diffs) >= 3 and len(h_diffs) >= 3:
        scale_arg = (float(np.median(v_diffs)), float(np.median(h_diffs)))

    # If distinct blue pen curve ink exists (`B - R >= 28`), extract clean curve directly without grid-line ripple
    if scale_arg is not None and int(blue_mask.sum()) >= 250:
        sx, sy = scale_arg
        num_lbl, lbl_im, stats, _ = cv2.connectedComponentsWithStats(blue_mask.astype(np.uint8), connectivity=8)
        if num_lbl > 1:
            biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            clean_blue = lbl_im == biggest
        else:
            clean_blue = blue_mask
        xs_m: list[float] = []
        ys_m: list[float] = []
        for u in range(w):
            vs = np.flatnonzero(clean_blue[:, u])
            if vs.size > 0 and (int(vs[-1]) - int(vs[0])) <= max(36, int(0.18 * h)):
                xs_m.append((float(u) - u0) / sx)
                ys_m.append((v0 - float(np.median(vs))) / sy)
        if len(xs_m) >= 25:
            from scipy.signal import savgol_filter

            x_arr = np.asarray(xs_m, dtype=np.float64)
            y_raw = np.asarray(ys_m, dtype=np.float64)
            win = min(21, len(y_raw) if len(y_raw) % 2 == 1 else len(y_raw) - 1)
            y_sm = savgol_filter(y_raw, window_length=win, polyorder=3) if win >= 5 else y_raw
            d2y = np.gradient(np.gradient(y_sm, x_arr), x_arr)
            trim = max(2, int(len(d2y) * 0.08))
            med_d2 = float(np.median(d2y[trim:-trim])) if len(d2y) > 2 * trim + 3 else float(np.median(d2y))
            conc = "concave_down" if med_d2 < -0.05 else ("concave_up" if med_d2 > 0.05 else "inflection_or_linear")
            roots: list[float] = []
            for idx in range(len(y_sm) - 1):
                y1, y2 = float(y_sm[idx]), float(y_sm[idx + 1])
                if (y1 <= 0 < y2) or (y1 >= 0 > y2):
                    denom = (y2 - y1) if abs(y2 - y1) > 1e-9 else 1e-9
                    xr = round(float(x_arr[idx] - y1 * (x_arr[idx + 1] - x_arr[idx]) / denom), 2)
                    if not roots or abs(xr - roots[-1]) > 0.2:
                        roots.append(xr)
            y_int = round(float(np.interp(0.0, x_arr, y_sm)), 2) if x_arr[0] <= 0.0 <= x_arr[-1] else None
            v_idx = int(np.argmax(y_sm)) if conc == "concave_down" else int(np.argmin(y_sm))
            vertex = (round(float(x_arr[v_idx]), 2), round(float(y_sm[v_idx]), 2))
            summary = (
                f"Curve CV (grid-calibrated): concavity={conc} (y''={med_d2:.2f}), "
                f"x_intercepts={roots}, turning_point={vertex}, y_intercept={y_int}"
            )
            return {
                "targetType": "cartesian_curve",
                "verified": True,
                "concavity": conc,
                "xIntercepts": roots,
                "yIntercept": y_int,
                "turningPoints": [vertex],
                "summary": summary,
            }

    curve_res = analyze_plotted_curve(bgr, origin_px=(u0, v0), scale_px_per_unit=scale_arg)
    if curve_res.point_count < 12 or len(curve_res.turning_points) > 5 or len(curve_res.x_intercepts) > 5:
        return None
    return {
        "targetType": "cartesian_curve",
        "verified": True,
        "concavity": curve_res.concavity,
        "xIntercepts": curve_res.x_intercepts,
        "yIntercept": curve_res.y_intercept,
        "turningPoints": curve_res.turning_points,
        "summary": f"Curve CV: {curve_res.summary}",
    }


def analyze_bipartite_matching_on_device(image_bytes: bytes) -> Optional[dict[str, Any]]:
    """
    Auto-detect left/right printed rectangular boxes, OCR each box label on-device,
    and trace student connecting lines across X-junctions via Zhang-Suen `1 px` skeletonization.
    """
    bgr = decode_image_bytes_bgr(image_bytes)
    if bgr is None or bgr.size == 0:
        return None
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    bw = (gray < 200).astype(np.uint8) * 255
    cnts, _ = cv2.findContours(bw, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)

    rects: list[tuple[int, int, int, int]] = []
    for c in cnts:
        x, y, cw, ch = cv2.boundingRect(c)
        if 0.12 * w <= cw <= 0.42 * w and 0.045 * h <= ch <= 0.24 * h:
            if (x + cw) <= 0.46 * w or x >= 0.54 * w:
                rects.append((x, y, x + cw, y + ch))

    dedup: list[tuple[int, int, int, int]] = []
    for r in sorted(rects, key=lambda b: (b[1], b[0], -(b[2] - b[0]))):
        if any(abs(r[0] - o[0]) < 16 and abs(r[1] - o[1]) < 16 for o in dedup):
            continue
        dedup.append(r)

    left_rects = sorted([r for r in dedup if r[2] <= 0.46 * w], key=lambda b: b[1])
    right_rects = sorted([r for r in dedup if r[0] >= 0.54 * w], key=lambda b: b[1])
    if len(left_rects) < 2 or len(right_rects) < 2:
        return None

    x_start = max(r[2] for r in left_rects) + 4
    x_end = min(r[0] for r in right_rects) - 4
    if x_end - x_start < 40:
        return None

    pil_full = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    left_labels = [
        _ocr_single_crop_ensemble(pil_full.crop((max(0, r[0] + 3), max(0, r[1] + 3), min(w, r[2] - 3), min(h, r[3] - 3))))
        or f"Left Box {i + 1}"
        for i, r in enumerate(left_rects)
    ]
    right_labels = [
        _ocr_single_crop_ensemble(pil_full.crop((max(0, r[0] + 3), max(0, r[1] + 3), min(w, r[2] - 3), min(h, r[3] - 3))))
        or f"Right Box {i + 1}"
        for i, r in enumerate(right_rects)
    ]

    # Strip red teacher ink before skeletonizing connecting strokes
    b_ch = bgr[:, :, 0].astype(np.int16)
    g_ch = bgr[:, :, 1].astype(np.int16)
    r_ch = bgr[:, :, 2].astype(np.int16)
    red_mask = (r_ch > 135) & ((r_ch - g_ch) > 38) & ((r_ch - b_ch) > 32)
    clean_gray = gray.copy()
    clean_gray[red_mask] = 255

    from skimage.morphology import skeletonize

    skel = skeletonize(clean_gray < 215)
    ys_seed = np.where(skel[:, x_start : min(w, x_start + 7)])[0]
    seeds: list[int] = []
    for y_val in sorted(set(ys_seed.tolist())):
        if not seeds or abs(y_val - seeds[-1]) > 10:
            seeds.append(int(y_val))

    connections: list[dict[str, Any]] = []
    seen_left: set[int] = set()
    for sy in seeds:
        li = next((i for i, lb in enumerate(left_rects) if (lb[1] - 12) <= sy <= (lb[3] + 12)), None)
        if li is None:
            continue
        cy = float(sy)
        vy = 0.0
        misses = 0
        for sx in range(x_start + 1, x_end, 3):
            cys = np.where(skel[:, max(0, sx - 1) : min(w, sx + 2)])[0]
            py = cy + vy * 3.0
            if cys.size == 0:
                misses += 1
                cy = py
                continue
            by = float(cys[np.argmin(np.abs(cys - py))])
            if abs(by - py) <= 18.0:
                misses = 0
                vy = 0.75 * vy + 0.25 * ((by - cy) / 3.0)
                cy = by
            else:
                misses += 1
                cy = py
        if misses > max(8, (x_end - x_start) // 12):
            continue
        ri = next((i for i, rb in enumerate(right_rects) if (rb[1] - 14) <= cy <= (rb[3] + 14)), None)
        if ri is not None and li not in seen_left:
            seen_left.add(li)
            connections.append(
                {
                    "leftIndex": li,
                    "rightIndex": ri,
                    "leftLabel": left_labels[li],
                    "rightLabel": right_labels[ri],
                }
            )

    if not connections:
        return None
    lines_fmt = [f"{c['leftLabel']} -> {c['rightLabel']}" for c in connections]
    unconnected = [left_labels[i] for i in range(len(left_rects)) if i not in seen_left]
    if unconnected:
        lines_fmt.append(f"Unconnected left items: {', '.join(unconnected)}")
    summary = "[Matching Lines] (OpenCV Zhang-Suen Skeleton Traced): " + " ; ".join(lines_fmt)
    return {
        "targetType": "matching_diagram_2d",
        "verified": True,
        "connections": connections,
        "summary": summary,
    }


def _is_fast_metal_vlm_available() -> bool:
    """Return True if local VLM can run on fast Apple Silicon Metal GPU (or CPU VLM is explicitly forced)."""
    if os.environ.get("GRADEFORGE_FORCE_CPU_OCR_VLM", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if getattr(LOCAL_VLM_MANAGER, "_use_zero_socket_cli", False) or getattr(LOCAL_VLM_MANAGER, "_cli_use_amx", False):
        return False
    st = LOCAL_VLM_MANAGER.status()
    if st.get("running") and st.get("backend") == "amx_cpu":
        return False
    # Quick loopback socket bind probe: if sandbox blocks localhost TCP, llama-server cannot run on Metal HTTP
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
    except OSError:
        return False
    return True


def _stitch_2d_stacked_fractions_from_obs(
    obs: list[dict[str, Any]],
    pil_gray: np.ndarray,
) -> list[str]:
    """
    Detect vertically stacked 2D math fractions (`numerator` above a horizontal pen bar above `denominator`)
    from spatial OCR bounding boxes and emit explicit `(num)/(den)` hints so 1D line sorting never scrambles
    fractions like `435/64`, `9/16`, `145/128`, or `(5 - 2x)/(3x + 1)`.
    """
    if not obs or len(obs) < 2 or pil_gray.size == 0:
        return []
    h, w = pil_gray.shape[:2]
    boxes: list[tuple[float, float, float, float, str]] = []
    for item in obs:
        txt = str(item.get("text") or "").strip()
        if not txt or len(txt) > 28 or not re.search(r"[0-9A-Za-z]", txt):
            continue
        bx = float(item.get("x", 0.0))
        by = float(item.get("y", 0.0))
        bw = float(item.get("w", 0.0))
        bh = float(item.get("h", 0.0))
        if bw <= 0.004 or bh <= 0.004:
            continue
        # Normalize pixel coords if > 1.5
        if bx > 1.5 or by > 1.5 or bw > 1.5 or bh > 1.5:
            bx, bw = bx / max(1.0, float(w)), bw / max(1.0, float(w))
            by, bh = by / max(1.0, float(h)), bh / max(1.0, float(h))
        boxes.append((bx, by, bx + bw, by + bh, txt))

    boxes.sort(key=lambda b: (b[1], b[0]))
    stitched: list[str] = []
    used_pairs: set[tuple[int, int]] = set()
    for i, (ax0, ay0, ax1, ay1, atxt) in enumerate(boxes):
        ah = max(0.008, ay1 - ay0)
        for j in range(i + 1, len(boxes)):
            bx0, by0, bx1, by1, btxt = boxes[j]
            v_gap = by0 - ay1
            if v_gap > max(0.085, 2.4 * ah):
                break
            if v_gap < -0.45 * ah:
                continue
            ov_x0 = max(ax0, bx0)
            ov_x1 = min(ax1, bx1)
            min_w = max(0.008, min(ax1 - ax0, bx1 - bx0))
            if (ov_x1 - ov_x0) < 0.42 * min_w:
                continue
            if not (re.fullmatch(r"[-+0-9A-Za-z()²³^√±\s]+", atxt) and re.fullmatch(r"[-+0-9A-Za-z()²³^√±!\s]+", btxt)):
                continue
            # Check pixel strip between ay1 and by0 for a horizontal fraction bar
            px0 = max(0, int(min(ax0, bx0) * w) - 4)
            px1 = min(w, int(max(ax1, bx1) * w) + 4)
            py0 = max(0, int((ay1 - 0.25 * ah) * h))
            py1 = min(h, int((by0 + 0.25 * ah) * h) + 2)
            if px1 - px0 < 8 or py1 - py0 < 2:
                continue
            band = pil_gray[py0:py1, px0:px1] < 190
            row_ink_density = band.mean(axis=1)
            if float(row_ink_density.max()) >= 0.38 and (i, j) not in used_pairs:
                used_pairs.add((i, j))
                n_clean = atxt.strip()
                d_clean = btxt.strip()
                frac_str = f"({n_clean})/({d_clean})" if (" " in n_clean or " " in d_clean or "+" in n_clean or "-" in n_clean[1:] or "+" in d_clean or "-" in d_clean[1:]) else f"{n_clean}/{d_clean}"
                if frac_str not in stitched:
                    stitched.append(frac_str)
    return stitched[:8]


def _ocr_upscaled_math_crop_ensemble(image_bytes: bytes) -> str:
    """
    High-precision 100% offline math/science crop reader:
    Upscales isolated student-ink crop `2.0x` (`LANCZOS`) with adaptive stroke sharpening,
    runs Apple Neural Engine `VNRecognizeTextRequest` + `RapidOCR` ONNX + `Tesseract`,
    and appends 2D stacked-fraction reconstructions (`num/den`).
    """
    if not image_bytes:
        return ""
    try:
        pil = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        w, h = pil.size
        if min(w, h) < 12:
            return ""
        arr = np.asarray(pil, dtype=np.uint8)
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        if int(np.sum(gray < 210)) < 24:
            return ""
        scale = 2.0 if max(w, h) <= 1300 else (1.45 if max(w, h) <= 1900 else 1.0)
        if scale > 1.05:
            resample = getattr(Image, "Resampling", Image).LANCZOS
            pil_up = pil.resize((int(round(w * scale)), int(round(h * scale))), resample=resample)
        else:
            pil_up = pil
        obs = run_on_device_ensemble_ocr(pil_up)
        raw_txt, _conf, _wc = reconstruct_layout_from_boxes(obs) if obs else ("", 0.0, 0)
        cleaned = sanitize_bogus_kana_in_math_ocr(str(raw_txt or "").strip())
        fracs = _stitch_2d_stacked_fractions_from_obs(obs or [], np.asarray(pil_up.convert("L"), dtype=np.uint8))
        if fracs:
            missing_fracs = [f for f in fracs if f not in cleaned]
            if missing_fracs:
                cleaned = f"{cleaned}\n[2D Stacked Fractions]: {', '.join(missing_fracs)}".strip()
        return cleaned
    except Exception:
        return ""


def transcribe_image_on_device_hybrid(
    png_bytes: bytes,
    *,
    raw_png_bytes: Optional[bytes] = None,
    ink_only_png_bytes: Optional[bytes] = None,
    subject: str = "",
    scheme_hint: str = "",
    question_labels: Optional[list[str]] = None,
    skip_local_vlm: bool = False,
) -> tuple[str, dict[str, Any]]:
    """
    Transcribe a single page or cropped zone 100% on-device by combining:
    - Dual-Plane 2.0x Upscaled Spatial Multi-OCR Ensemble (`Apple Vision` + `RapidOCR` + `Tesseract` + 2D Fraction Stitcher)
    - Offline VLM (`qwen3-vl-2b` / `glm-ocr-0.9b` via Metal `llama-server` when Metal GPU is active)
    - OpenCV `CV-C` graph/curve/matching-line detector (strictly gated to graph/matching questions so lined sheets never misfire).
    Never sends any image over the network.
    """
    t0 = time.perf_counter()
    cv_source = raw_png_bytes or png_bytes
    cv_notes: list[str] = []

    direct_unscoped_call = not question_labels
    wants_matching_cv = direct_unscoped_call or bool(
        re.search(r"(?i)\b(?:match|matching|draw\s+(?:one\s+|a\s+)?line|connect\s+each|pair\s+each)\b", scheme_hint)
    )
    wants_curve_cv = direct_unscoped_call or bool(
        re.search(r"(?i)\b(?:sketch|plot|curve|parabola|graph|boltzmann|distribution|asymptote|turning\s+point|intercept)\b", scheme_hint)
    )

    if wants_matching_cv:
        match_res = analyze_bipartite_matching_on_device(cv_source)
        if match_res and match_res.get("summary"):
            cv_notes.append(str(match_res["summary"]))
    if not cv_notes and wants_curve_cv:
        curve_res = analyze_calibrated_curve_on_device(cv_source)
        if curve_res and curve_res.get("summary"):
            cv_notes.append(f"[Chart/Graph] {curve_res['summary']}")

    ink_clean_txt = _ocr_upscaled_math_crop_ensemble(ink_only_png_bytes) if ink_only_png_bytes else ""
    eff_img_bytes = cv_source if cv_notes else png_bytes
    ensemble_txt = _ocr_upscaled_math_crop_ensemble(eff_img_bytes)

    vlm_txt = ""
    vlm_profile = None if skip_local_vlm else (resolve_on_device_ocr_vlm_profile() if _is_fast_metal_vlm_available() else None)
    if vlm_profile:
        vlm_img_src = ink_only_png_bytes if (ink_only_png_bytes and ink_clean_txt) else eff_img_bytes
        q_key = tuple(question_labels) if (question_labels and len(question_labels) > 1) else ()
        cache_key = (hashlib.sha1(vlm_img_src).hexdigest(), vlm_profile, q_key)
        cached_vlm = _ON_DEVICE_VLM_OCR_CACHE.get(cache_key)
        if cached_vlm is not None:
            vlm_txt = cached_vlm
        else:
            try:
                prep_img = prepare_page_image_for_vision_ocr(vlm_img_src, max_side=1152, quality=90)
                domain_rules = _subject_ocr_guidance(subject, scheme_hint)
                if question_labels and len(question_labels) > 1:
                    q_hdr = ", ".join(question_labels)
                    prompt = (
                        f"/no_think\nTranscribe ONLY the active (un-crossed-out) student handwriting, mathematical working, "
                        f"equations, tables, and diagram labels on this exam image for sub-questions: {q_hdr}.\n"
                        f"Format your output strictly using a section header `=== Q<label> ===` for each sub-question in ({q_hdr}), "
                        f"followed by the exact line-by-line verbatim student working (or `[BLANK]` ONLY if that sub-question has zero active writing).\n"
                        f"CRITICAL RULES:\n"
                        f"- Check BOTH top-to-bottom AND left/right columns down to the bottom edge for all sub-parts ({q_hdr}).\n"
                        f"- Do NOT transcribe the printed exam question stem at the top.\n"
                        f"- Completely IGNORE any crossed-out, slashed, or pale veiled rough work.\n"
                        f"- NEVER fix, complete, or alter student errors, missing conclusions, or calculator jumps.\n"
                        f"{domain_rules}"
                    )
                else:
                    q_single = f" for Question {question_labels[0]}" if question_labels else ""
                    prompt = (
                        f"/no_think\nTranscribe ONLY the active (un-crossed-out) student handwriting, mathematical working, "
                        f"equations, matrices, tables, or diagram labels{q_single} on this exam image in exact top-to-bottom order.\n"
                        f"CRITICAL RULES:\n"
                        f"- Output plain text / LaTeX math only without commentary.\n"
                        f"- Do NOT copy the printed question prompt above the student's work.\n"
                        f"- Completely IGNORE crossed-out, struck-through, or veiled rough work.\n"
                        f"- NEVER fix student algebra slips, sign mistakes, inverted fractions, or missing proof conclusions.\n"
                        f"{domain_rules}"
                    )
                vlm_out, _meta = LOCAL_VLM_MANAGER.chat(
                    profile_id=vlm_profile,
                    prompt=prompt,
                    system_prompt="You are a verbatim on-device exam OCR transcriber. Output exact student writing only without repetition.",
                    images=[prep_img],
                    max_tokens=440 if (question_labels and len(question_labels) > 1) else 340,
                    expect_json=False,
                    temperature=0.0,
                    timeout_seconds=35,
                )
                if getattr(LOCAL_VLM_MANAGER, "_use_zero_socket_cli", False) or LOCAL_VLM_MANAGER.status().get("backend") == "amx_cpu":
                    # Discard low-res CPU fallback hallucination if Metal GPU was unavailable
                    vlm_txt = ""
                else:
                    vlm_txt = str(vlm_out or "").strip()
                if vlm_txt:
                    if len(_ON_DEVICE_VLM_OCR_CACHE) >= 64:
                        _ON_DEVICE_VLM_OCR_CACHE.pop(next(iter(_ON_DEVICE_VLM_OCR_CACHE)), None)
                    _ON_DEVICE_VLM_OCR_CACHE[cache_key] = vlm_txt
            except Exception as exc:
                log(f"On-device Offline VLM OCR ({vlm_profile}) fallback to Ensemble OCR: {exc}", "WARNING")
                vlm_txt = ""

    parts: list[str] = []
    if cv_notes:
        parts.extend(cv_notes)
    ens_filtered, _ = extract_answer_evidence_text(ensemble_txt) if ensemble_txt else ("", 0)
    primary_local = ink_clean_txt.strip() if (ink_clean_txt and (not is_effectively_blank_handwriting(ink_clean_txt) or bool(re.search(r"[A-Za-z0-9]", ink_clean_txt)))) else ""
    if vlm_txt and not is_effectively_blank_handwriting(vlm_txt):
        parts.append(vlm_txt)
        anchor = primary_local or ens_filtered.strip()
        if anchor and not is_effectively_blank_handwriting(anchor) and len(anchor) >= 4:
            parts.append(f"[Auxiliary Local Ensemble OCR Anchor]: {anchor[:750]}")
    elif primary_local:
        parts.append(primary_local)
        if ens_filtered.strip() and ens_filtered.strip() != primary_local and not is_effectively_blank_handwriting(ens_filtered):
            parts.append(f"[Context Crop OCR]: {ens_filtered.strip()[:500]}")
    elif ens_filtered.strip() and not is_effectively_blank_handwriting(ens_filtered):
        parts.append(ens_filtered.strip())
    elif ensemble_txt and not is_effectively_blank_handwriting(ensemble_txt):
        parts.append(ensemble_txt)

    elapsed = round(time.perf_counter() - t0, 3)
    return "\n".join(parts).strip(), {
        "vlmProfile": vlm_profile or "apple_vision_rapidocr_2x",
        "vlmUsed": bool(vlm_txt),
        "ensembleChars": len(primary_local or ensemble_txt),
        "vlmChars": len(vlm_txt),
        "cvSignals": cv_notes,
        "elapsedSeconds": elapsed,
    }


def _split_labeled_vlm_sections(
    raw_text: str,
    *,
    expected_questions: list[str],
    norm_to_canonical: dict[str, str],
    page_main_hint: Optional[int] = None,
) -> dict[str, str]:
    """Parse `=== Q3(A) ===` or `3(a)` labeled sections emitted by the on-device VLM into canonical rubric keys."""
    if not raw_text.strip():
        return {}
    if len(expected_questions) == 1:
        return {expected_questions[0]: raw_text.strip()}

    aux_anchor = ""
    core_text = raw_text
    if "\n[Auxiliary Local Ensemble OCR Anchor]:" in core_text:
        core_text, aux_tail = core_text.split("\n[Auxiliary Local Ensemble OCR Anchor]:", 1)
        aux_anchor = f"[Auxiliary Local Ensemble OCR Anchor]:{aux_tail}".strip()

    header_re = re.compile(
        r"(?im)^\s*(?:={2,}\s*|\*{2}\s*|#{1,3}\s*)?(?:question|q)?\s*([0-9]{1,2}\s*(?:\([a-h0-9ivx]+\)){1,2}|\([a-hivx]+\)|(?:[a-h]|iv|iii|ii|i)\))\s*(?:={2,}|\*{2}|:)?\s*$"
    )
    matches = list(header_re.finditer(core_text))
    if not matches:
        inline_re = re.compile(
            r"(?im)^(?:\s*(?:question|q)?\s*([0-9]{1,2}\s*\([a-hivx0-9]+\)|\([a-hivx]+\)|(?:[a-h]|iv|iii|ii|i)\))\s*[:\-]?\s+)"
        )
        matches = list(inline_re.finditer(core_text))
        if not matches:
            return {}

    out: dict[str, list[str]] = {}
    for idx, m in enumerate(matches):
        raw_tok = m.group(1).strip()
        raw_lbl = f"({raw_tok.rstrip(')')})" if (raw_tok.endswith(")") and "(" not in raw_tok) else raw_tok
        q_can = _resolve_rubric_question_label(
            raw_lbl,
            norm_to_canonical=norm_to_canonical,
            page_main_hint=page_main_hint,
        )
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(core_text)
        body = core_text[start:end].strip()
        if q_can in expected_questions or q_can in norm_to_canonical.values():
            out.setdefault(q_can, []).append(body)

    res: dict[str, str] = {}
    for k, v in out.items():
        joined = "\n".join(v).strip()
        if not joined:
            continue
        if aux_anchor and "[BLANK]" not in joined.upper():
            joined = f"{joined}\n{aux_anchor}"
        res[k] = joined
    return res


def run_on_device_hybrid_ocr_pipeline(
    *,
    pages_meta: list[dict[str, Any]],
    rubric: list[RubricItem],
    zone_crops_by_q: dict[str, dict[str, Any]],
    subject: str,
    scheme_text: str = "",
    progress_callback: Optional[Callable[[str], None]] = None,
    skip_local_vlm: bool = False,
) -> tuple[dict[str, tuple[str, str]], dict[str, Any]]:
    """
    Execute 100% On-Device Hybrid OCR across active handwriting/diagram pages & authoritative sub-question zones:
    - Fuses Dual-Plane 2.0x Upscaled Ink-Only Ensemble (`Apple Vision` + `RapidOCR` + `Tesseract` + 2D Stacked-Fraction Stitcher),
      Metal Offline VLM (`qwen3-vl-2b` / `glm-ocr-0.9b`), `chem_visual_scanner` vector/raster topology, and OpenCV CV-C.
    - Populates `page["handwritingSegments"]`, `explicitlyBlankQuestions`, and `vision_mapped_answers`
      so downstream Cloud AI models grade pure structured text/LaTeX with ZERO cloud image tokens.
    """
    t0 = time.perf_counter()
    ink_pages = [
        m
        for m in (pages_meta or [])
        if (
            m.get("hasHandwritingOverlay")
            or m.get("hasVisualGraphics")
            or ("hasHandwritingOverlay" not in m and not m.get("nativePdfLines"))
        )
        and not m.get("isCoverPage")
        and not m.get("isBlankContinuation")
        and m.get("pngBytes")
    ]
    if not ink_pages or not rubric:
        return {}, {
            "invoked": False,
            "mode": "on_device_hybrid_ensemble",
            "cloudImagesSent": 0,
            "vlmProfile": "none",
            "pagesTranscribed": 0,
            "calls": 0,
            "explicitlyBlankQuestions": [],
            "crossedOutByQuestion": {},
            "transcribedPages": [],
            "elapsedSeconds": 0.0,
        }

    vlm_profile = None if skip_local_vlm else (resolve_on_device_ocr_vlm_profile() if _is_fast_metal_vlm_available() else None)
    holistic_mode = is_holistic_criterion_rubric(rubric)
    norm_to_canonical = {
        re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", r.questionNumber.lower()): r.questionNumber
        for r in rubric
        if re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", r.questionNumber.lower())
    }
    rubric_by_q = {r.questionNumber: r for r in rubric}
    page_by_num: dict[int, dict[str, Any]] = {
        int(m.get("pageNumber") or (i + 1)): m for i, m in enumerate(ink_pages)
    }

    tasks_by_digest: dict[str, dict[str, Any]] = {}
    explicitly_blank: list[str] = []
    zone_visual_extras: dict[str, list[str]] = {}

    if not holistic_mode and zone_crops_by_q:
        for r in rubric:
            qk = normalize_question_key(r.questionNumber)
            zc = zone_crops_by_q.get(qk)
            if not zc:
                continue
            pno = int(zc.get("page") or zc.get("pageNumber") or 1)
            pg_zc = page_by_num.get(pno) or {}
            if not (zc.get("vectorInkAuthoritative") or pg_zc.get("homographyAligned")):
                continue
            cont_pngs = list(zc.get("continuationPagesPngBytes") or [])
            if zc.get("continuationCropPngBytes") and not cont_pngs and not zc.get("isTallSplitCrop"):
                cont_pngs = [zc["continuationCropPngBytes"]]
            if (
                zc.get("vectorInkAuthoritative")
                and not zc.get("hasStudentInk")
                and not zc.get("hasContinuationMarker")
                and not cont_pngs
            ):
                slot_h = float(zc.get("y_end", 0.0)) - float(zc.get("y_start", 0.0))
                if slot_h >= 0.048:
                    explicitly_blank.append(r.questionNumber)
                    continue

            # Capture deterministic on-device visual/chemistry diagram scan from chem_visual_scanner
            od_scan = zc.get("onDeviceVisualScan") or {}
            od_trans = str(od_scan.get("transcript") or "").strip()
            if od_trans:
                zone_visual_extras.setdefault(r.questionNumber, []).append(f"[On-Device Diagram/Structure Scan]: {od_trans}")
            topo_sum = str((zc.get("vectorStructureTopology") or {}).get("summary") or "").strip()
            if topo_sum and topo_sum not in od_trans:
                zone_visual_extras.setdefault(r.questionNumber, []).append(f"[Vector Structure Topology]: {topo_sum}")

            raw_crop = zc.get("cropBytes") or zc.get("cropPngBytes")
            ink_crop = zc.get("inkOnlyCropPngBytes")
            if not raw_crop and not ink_crop:
                continue
            digest = hashlib.sha1((ink_crop or raw_crop) + (b"|cont" if cont_pngs else b"")).hexdigest()[:16]
            entry = tasks_by_digest.setdefault(
                digest,
                {
                    "pngBytes": raw_crop or ink_crop,
                    "rawPngBytes": raw_crop or ink_crop,
                    "inkOnlyPngBytes": ink_crop,
                    "tallLowerPngBytes": zc.get("continuationCropPngBytes") if zc.get("isTallSplitCrop") else None,
                    "continuationPagesPngBytes": cont_pngs,
                    "continuationPageNumbers": list(zc.get("continuationPageNumbers") or []),
                    "pageNumber": pno,
                    "questions": [],
                    "normBox": (
                        float(zc.get("x_start", 0.04)),
                        float(zc.get("y_start", 0.12)),
                        max(0.10, float(zc.get("x_end", 0.96)) - float(zc.get("x_start", 0.04))),
                        max(0.06, float(zc.get("y_end", 0.92)) - float(zc.get("y_start", 0.12))),
                    ),
                },
            )
            entry["questions"].append(r.questionNumber)

    # Cover every active ink page not already handled by authoritative booklet zone crops
    covered_pages: set[int] = set()
    for t_val in tasks_by_digest.values():
        covered_pages.add(int(t_val["pageNumber"]))
        for cp_no in (t_val.get("continuationPageNumbers") or []):
            covered_pages.add(int(cp_no))

    for idx, pg in enumerate(ink_pages):
        pno = int(pg.get("pageNumber") or (idx + 1))
        if pno in covered_pages:
            continue
        masked_pg = pg["pngBytes"]
        unmasked_pg = pg.get("rawPngBytes") or masked_pg
        if pg.get("rawPngBytes") is None and pg.get("crossedOutBoxes"):
            try:
                masked_pg = mask_crossed_out_boxes_for_vlm_png(masked_pg, list(pg.get("crossedOutBoxes") or []))
            except Exception:
                pass
        main_q = (
            pg.get("explicitMainQuestion")
            or pg.get("continuedQuestion")
            or pg.get("inferredMainQuestion")
            or pg.get("inferredContinuationQuestion")
        )
        if holistic_mode:
            q_list = ["HOLISTIC"]
        elif main_q is not None:
            q_list = [r.questionNumber for r in rubric if split_question_hierarchy(r.questionNumber)[0] == str(int(main_q))]
        else:
            q_list = [r.questionNumber for r in rubric]
        q_list = q_list or [r.questionNumber for r in rubric]
        digest = hashlib.sha1(unmasked_pg).hexdigest()[:16]
        cut_y = float(pg.get("topPrintedCutoffY") or 0.08)
        # Crop below printed top header on full-page scanned sheets so 2x ensemble OCR focuses purely on student handwriting!
        cropped_ans_pg = masked_pg
        if cut_y >= 0.11:
            try:
                with Image.open(io.BytesIO(masked_pg)) as pim:
                    pw, ph = pim.size
                    py0 = max(0, int(round(ph * max(0.06, cut_y - 0.015))))
                    if ph - py0 >= 60:
                        buf_c = io.BytesIO()
                        pim.crop((0, py0, pw, ph)).save(buf_c, format="PNG", compress_level=1)
                        cropped_ans_pg = buf_c.getvalue()
            except Exception:
                cropped_ans_pg = masked_pg
        tasks_by_digest.setdefault(
            digest,
            {
                "pngBytes": cropped_ans_pg,
                "rawPngBytes": unmasked_pg,
                "inkOnlyPngBytes": pg.get("inkOnlyPngBytes"),
                "pageNumber": pno,
                "questions": q_list,
                "normBox": (0.05, max(0.08, cut_y), 0.90, max(0.15, 0.92 - max(0.08, cut_y))),
            },
        )

    mapped_chunks: dict[str, list[str]] = {}
    for q_vis, extras in zone_visual_extras.items():
        mapped_chunks.setdefault(q_vis, []).extend(extras)

    transcribed_pages: set[int] = set()
    vlm_calls = 0
    cv_signals_count = 0

    task_items = list(tasks_by_digest.values())
    for t_idx, task in enumerate(task_items, start=1):
        pno = int(task["pageNumber"])
        q_targets: list[str] = list(task["questions"])
        pg_meta = page_by_num.get(pno) or ink_pages[0]
        main_hint = (
            pg_meta.get("explicitMainQuestion")
            or pg_meta.get("continuedQuestion")
            or pg_meta.get("inferredMainQuestion")
            or pg_meta.get("inferredContinuationQuestion")
        )
        try:
            main_hint_int = int(main_hint) if main_hint is not None else None
        except (TypeError, ValueError):
            main_hint_int = None

        q_criteria_blob = " ".join(
            f"{rubric_by_q[q].questionStem or ''} {rubric_by_q[q].criteria or ''}"
            for q in q_targets
            if q in rubric_by_q
        )

        emit_progress(
            progress_callback,
            f"On-Device Hybrid OCR ({vlm_profile or '2x Dual-Plane Ensemble+CV'}): Reading Q{', '.join(q_targets[:4])} locally ({t_idx}/{len(task_items)}, 0 cloud tokens)...",
        )

        fused_text, meta = transcribe_image_on_device_hybrid(
            task["pngBytes"],
            raw_png_bytes=task.get("rawPngBytes"),
            ink_only_png_bytes=task.get("inkOnlyPngBytes"),
            subject=subject,
            scheme_hint=q_criteria_blob or scheme_text[:1200],
            question_labels=q_targets,
            skip_local_vlm=skip_local_vlm,
        )
        if task.get("tallLowerPngBytes"):
            lower_txt = _ocr_upscaled_math_crop_ensemble(task["tallLowerPngBytes"])
            if lower_txt and not is_effectively_blank_handwriting(lower_txt):
                low_filt, _ = extract_answer_evidence_text(lower_txt)
                fused_text = f"{fused_text}\n{low_filt or lower_txt}".strip()

        for cont_idx, cont_png in enumerate(task.get("continuationPagesPngBytes") or []):
            cp_no = (task.get("continuationPageNumbers") or [0])[cont_idx] if cont_idx < len(task.get("continuationPageNumbers") or []) else 0
            cp_meta = page_by_num.get(int(cp_no)) if cp_no else None
            cp_ink = cp_meta.get("inkOnlyPngBytes") if cp_meta else None
            cont_txt = _ocr_upscaled_math_crop_ensemble(cp_ink or cont_png)
            if cont_txt and not is_effectively_blank_handwriting(cont_txt):
                c_filt, _ = extract_answer_evidence_text(cont_txt)
                clean_cont = (c_filt or cont_txt).strip()
                if clean_cont:
                    if cp_no:
                        transcribed_pages.add(int(cp_no))
                    fused_text = f"{fused_text}\n[Continuation Page {cp_no or ''} Working]:\n{clean_cont}".strip()

        if meta.get("vlmUsed"):
            vlm_calls += 1
        if meta.get("cvSignals"):
            cv_signals_count += len(meta["cvSignals"])

        needs_compound_closeup = bool(
            re.search(r"(?i)(?:tan\^\{?-1\}?|arctan|arg\b|compound\s+fraction)", q_criteria_blob)
            or ("\\frac" not in fused_text and "/" not in fused_text)
        )
        if needs_compound_closeup:
            for roi in (pg_meta.get("compoundFractionRois") or [])[:1]:
                zoom_png = crop_upscaled_compound_fraction_png(pg_meta.get("rawPngBytes") or pg_meta["pngBytes"], roi)
                if zoom_png:
                    cf_ens = _ocr_upscaled_math_crop_ensemble(zoom_png)
                    if cf_ens and not is_effectively_blank_handwriting(cf_ens):
                        fused_text = f"{fused_text}\n[2.6x Compound Fraction Close-Up]: {cf_ens}".strip()

        # Also check Argand / polar ray CV on unmasked pixels when rubric mentions Argand/locus/ray
        if re.search(r"(?i)\b(?:argand|half-line|locus|ray)\b", q_criteria_blob):
            bgr_ray = decode_image_bytes_bgr(task.get("rawPngBytes") or task["pngBytes"])
            if bgr_ray is not None:
                ray_res = analyze_argand_or_polar_rays(bgr_ray)
                if ray_res.ray_angles_deg:
                    cv_signals_count += 1
                    fused_text = f"[Diagram] Argand Ray CV angles: {ray_res.summary}\n{fused_text}".strip()

        if not fused_text or is_effectively_blank_handwriting(fused_text):
            for qt in q_targets:
                if qt not in mapped_chunks and qt not in explicitly_blank:
                    explicitly_blank.append(qt)
            continue

        transcribed_pages.add(pno)
        split_map = _split_labeled_vlm_sections(
            fused_text,
            expected_questions=q_targets,
            norm_to_canonical=norm_to_canonical,
            page_main_hint=main_hint_int,
        )

        segs_for_page: list[dict[str, Any]] = list(pg_meta.get("handwritingSegments") or [])
        if split_map:
            for qt in q_targets:
                if qt in split_map:
                    sec_txt = split_map[qt].strip()
                    sec_without_aux = sec_txt.split("\n[Auxiliary Local Ensemble OCR Anchor]:", 1)[0].strip()
                    if not sec_without_aux or is_effectively_blank_handwriting(sec_without_aux):
                        if len(q_targets) == 1 and not is_effectively_blank_handwriting(sec_txt):
                            pass
                        else:
                            if qt not in mapped_chunks and qt not in explicitly_blank:
                                explicitly_blank.append(qt)
                            continue
                else:
                    sec_txt = f"[Shared Handwritten Page Transcript — score ONLY work belonging to Q{qt}]:\n{fused_text}"
                if qt in explicitly_blank:
                    explicitly_blank.remove(qt)
                mapped_chunks.setdefault(qt, []).append(sec_txt)
                segs_for_page.append(
                    {
                        "questionNumber": qt,
                        "transcription": sec_txt,
                        "normBox": task["normBox"],
                        "column": "full",
                        "graphicType": "none",
                    }
                )
        else:
            for qt in q_targets:
                if qt in explicitly_blank:
                    explicitly_blank.remove(qt)
                sec_txt_u = (
                    f"[Shared Handwritten Page Transcript — score ONLY work belonging to Q{qt}]:\n{fused_text}"
                    if len(q_targets) > 1
                    else fused_text
                )
                mapped_chunks.setdefault(qt, []).append(sec_txt_u)
                segs_for_page.append(
                    {
                        "questionNumber": qt,
                        "transcription": sec_txt_u,
                        "normBox": task["normBox"],
                        "column": "full",
                        "graphicType": "none",
                    }
                )

        pg_meta["handwritingSegments"] = segs_for_page
        existing_lines = list(pg_meta.get("lines") or [])
        if len(existing_lines) < 3 and segs_for_page:
            pg_meta["lines"] = existing_lines + synthesize_spatial_lines_from_segments(pno, segs_for_page)

    mapped_out: dict[str, tuple[str, str]] = {}
    tag = (
        f"on-device-hybrid-ocr({vlm_profile}+2x-dual-plane-vision+rapidocr+opencv)"
        if vlm_profile
        else "on-device-hybrid-ocr(2x-dual-plane-vision+rapidocr+tesseract+opencv)"
    )
    for q_num, chunks in mapped_chunks.items():
        dedup_c: list[str] = []
        for c in chunks:
            if c and c not in dedup_c:
                dedup_c.append(c)
        joined = "\n".join(dedup_c).strip()
        if joined and not is_effectively_blank_handwriting(joined):
            mapped_out[q_num] = (joined, tag)

    elapsed_total = round(time.perf_counter() - t0, 2)
    log(
        f"On-Device Hybrid OCR completed in {elapsed_total:.2f}s ({vlm_calls} local VLM call(s), "
        f"{cv_signals_count} OpenCV signal(s), {len(mapped_out)} sub-question(s), 0 cloud images)."
    )
    return mapped_out, {
        "invoked": bool(mapped_out or explicitly_blank),
        "mode": "on_device_hybrid_ensemble",
        "onDeviceOnly": True,
        "cloudImagesSent": 0,
        "vlmProfile": vlm_profile or "2x_dual_plane_ensemble",
        "vlmCalls": vlm_calls,
        "openCvSignals": cv_signals_count,
        "pagesTranscribed": len(transcribed_pages),
        "calls": vlm_calls,
        "failedBatches": 0,
        "questionsTranscribed": sorted(mapped_out.keys()),
        "explicitlyBlankQuestions": explicitly_blank,
        "crossedOutByQuestion": {},
        "transcribedPages": sorted(transcribed_pages),
        "usage": {"inputTokens": 0, "outputTokens": 0, "reasoningTokens": 0, "totalTokens": 0},
        "elapsedSeconds": elapsed_total,
    }


def resolve_on_device_fallback_grader_profile(*, allow_custom_caller: bool = False) -> Optional[str]:
    """
    Return the preferred ready On-Device VLM profile (`qwen3-vl-2b` -> `qwen3-vl-4b`)
    for automatic Offline Hybrid 3A grading when cloud tokens/balance/quota are insufficient.
    """
    if os.environ.get("GRADEFORGE_DISABLE_LOCAL_OCR_VLM", "").strip().lower() in {"1", "true", "yes", "on"}:
        return None
    if _allow_local_vlm_runtime():
        for pid in ("qwen3-vl-2b", "qwen3-vl-4b"):
            if is_local_vlm_profile_ready(pid):
                return pid
        try:
            seed_existing_local_models()
        except Exception:
            pass
        for pid in ("qwen3-vl-2b", "qwen3-vl-4b"):
            if is_local_vlm_profile_ready(pid):
                return pid
    if allow_custom_caller:
        return "qwen3-vl-2b"
    return None


def grade_batch_with_on_device_fallback(
    *,
    batch: list[dict[str, Any]],
    local_profile: str,
    subject: str,
    report_language: str,
    precision: Any,
    raw_student_text: str,
    vision_candidate_pages: list[dict[str, Any]],
    routed_pages_by_q: dict[str, list[int]],
    zone_crops_by_q: dict[str, dict[str, Any]],
    prior_subparts_ledger: list[dict[str, Any]],
    verifier_result: Any,
    paper_show_that_penalized: set[str],
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    call_index: int,
    total_batches: int,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> tuple[list[Any], list[str], list[dict[str, Any]], dict[str, int], int, float]:
    """
    Grade a batch one sub-question at a time (`batch_size=1`) using the proven Offline Hybrid 3A
    (`local_vlm:qwen3-vl-2b` + isolated answer-zone crop + OpenCV CV-C + SymPy) pipeline when
    cloud AI tokens/balance/quota are insufficient.
    """
    from .gen_json_repair import _ensure_rich_context, _invoke_json_with_repair, fallback_row_for_context, payload_to_breakdown
    from .gen_prompts import build_local_vlm_lean_grading_prompt
    from .gen_reorg_and_batches import _prepare_image_for_local_vlm, _select_images_for_batch
    from .math_units import build_ecf_numeric_bindings
    from .precision import finalize_question_breakdown_item, verifier_row

    def _local_vlm_caller(p: str, **kw: Any) -> tuple[str, dict[str, Any]]:
        override = {"provider": "local_vlm", "model": local_profile}
        try:
            return api_caller(p, config_override=override, **kw)
        except TypeError:
            return api_caller(p, **kw)

    out_rows: list[Any] = []
    out_warnings: list[str] = []
    out_calls: list[dict[str, Any]] = []
    usage_totals = {"inputTokens": 0, "outputTokens": 0, "reasoningTokens": 0}
    repaired_total = 0
    elapsed_total = 0.0

    for sub_ctx in batch:
        sub_q = str(sub_ctx["questionNumber"])
        if (sub_ctx.get("deterministicSignals") or {}).get("vectorZeroStudentInk"):
            row_z, _ = finalize_question_breakdown_item(
                raw_row={},
                context=sub_ctx,
                full_student_text=raw_student_text,
                precision=precision,
                verifier_item=verifier_row(sub_q, verifier_result),
            )
            out_rows.append(row_z)
            continue

        emit_progress(
            progress_callback,
            f"Offline Hybrid 3A Fallback (local_vlm:{local_profile}): Grading Q{sub_q} on-device (0 cloud tokens)...",
        )
        sub_started = time.perf_counter()
        try:
            sub_imgs, _ = _select_images_for_batch(
                batch=[sub_ctx],
                raw_student_text=raw_student_text,
                pages_meta=vision_candidate_pages,
                call_index=call_index,
                total_batches=total_batches,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
            )
            if sub_imgs:
                sub_imgs = [_prepare_image_for_local_vlm(img) for img in sub_imgs[:2]]
            sub_prompt = build_local_vlm_lean_grading_prompt(
                subject=subject,
                report_language=report_language,
                precision=precision,
                question_contexts=[sub_ctx],
                prior_subparts=[
                    p
                    for p in prior_subparts_ledger[-3:]
                    if str(p.get("mainQuestionGroup") or "") == str(sub_ctx.get("mainQuestionGroup") or "")
                ]
                if getattr(precision, "allowErrorCarriedForward", True)
                else [],
                has_attached_images=bool(sub_imgs),
            )
            sub_payload, sub_repaired, sub_chars, sub_meta = _invoke_json_with_repair(
                prompt=sub_prompt,
                system_prompt=(
                    f"You are GradeForge's Chief Examiner powered by {local_profile}. "
                    f"Score Q{sub_q} strictly using the visual answer crop, transcript, OpenCV/SymPy signals, "
                    "and mark scheme. Output a single valid JSON object only."
                ),
                question_count=1,
                effort=precision.reasoningEffort,
                images=sub_imgs or None,
                api_caller=_local_vlm_caller,
            )
            sub_elapsed = time.perf_counter() - sub_started
            elapsed_total += sub_elapsed
            if sub_repaired:
                repaired_total += 1
            s_usage = sub_meta.get("usage") or {}
            for k_u in ("inputTokens", "outputTokens", "reasoningTokens"):
                usage_totals[k_u] += int(s_usage.get(k_u, 0) or 0)
            s_rows, s_warns = payload_to_breakdown(
                payload=sub_payload,
                question_contexts=[sub_ctx],
                student_text=raw_student_text,
                verifier_result=verifier_result,
                precision=precision,
                parent_show_that_penalized=paper_show_that_penalized,
            )
            out_rows.extend(s_rows)
            out_warnings.extend(s_warns)
            for row_item in s_rows:
                ans_ecf = str(row_item.scannedAnswer or sub_ctx.get("studentAnswerEvidence") or "")
                ecf_bind = build_ecf_numeric_bindings(
                    question_number=row_item.questionNumber,
                    scheme_numbers=list(sub_ctx.get("requiredNumbers") or []),
                    student_answer=ans_ecf,
                )
                p_entry: dict[str, Any] = {
                    "questionNumber": row_item.questionNumber,
                    "mainQuestionGroup": sub_ctx.get("mainQuestionGroup", ""),
                    "awardedMarks": row_item.marks,
                    "maxMarks": row_item.maxQuestionMarks,
                    "studentAnswerSnippet": ans_ecf[:280],
                }
                if ecf_bind:
                    p_entry["numericDeviationForECF"] = ecf_bind
                prior_subparts_ledger.append(p_entry)
            out_calls.append(
                {
                    "pass": "examiner_pass_1_on_device_fallback",
                    "call": f"{call_index}.{sub_q}",
                    "questions": [sub_q],
                    "status": "ok",
                    "authority": f"local_vlm:{local_profile}",
                    "usage": s_usage,
                    "rawOutputChars": sub_chars,
                    "elapsedSeconds": round(sub_elapsed, 2),
                    "jsonRepaired": sub_repaired,
                }
            )
        except Exception as sub_exc:
            elapsed_total += time.perf_counter() - sub_started
            out_warnings.append(
                f"Q{sub_q}: On-device VLM fallback could not parse structured output ({sub_exc}); used deterministic fallback."
            )
            log(f"On-device VLM fallback error on Q{sub_q}: {sub_exc}", "WARNING")
            out_rows.append(fallback_row_for_context(_ensure_rich_context(sub_ctx), verifier_result))
            out_calls.append(
                {
                    "pass": "examiner_pass_1_on_device_fallback",
                    "call": f"{call_index}.{sub_q}",
                    "questions": [sub_q],
                    "status": "fallback",
                    "authority": f"local_vlm:{local_profile}",
                    "error": str(sub_exc),
                }
            )

    return out_rows, out_warnings, out_calls, usage_totals, repaired_total, elapsed_total

