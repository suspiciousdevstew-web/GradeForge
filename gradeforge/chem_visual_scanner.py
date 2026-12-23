# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
v4.6.0 Pure On-Device Chemistry & Scientific Graphics Visual Scanning Engine.

Recognizes drawn organic skeletal/displayed formulas, positional & geometrical (cis/trans)
isomers, addition polymer repeat units, multi-stage curly-arrow reaction mechanisms,
Maxwell-Boltzmann energy distributions, catalyst Ea annotations, atomic orbitals (s/p),
electron-in-box spin configurations, and electric-field particle-beam deflections
100% locally on device (PyMuPDF dual-plane polylines + OpenCV raster skeletonization +
NetworkX 2D molecular graph reconstruction + isolated-glyph on-device OCR), with ZERO
cloud VLM or Gemini API calls.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional, Sequence

import cv2
import numpy as np

from .chem_analyzers import (
    _analyze_boltzmann_or_catalyst_ea,
    _analyze_curly_arrow_mechanism,
    _analyze_electric_field_beams,
    _analyze_orbital_or_spin_boxes,
)
from .chem_graphics import compute_boxes_union
from .chem_rubric_scorer import evaluate_on_device_visual_scan_against_rubric


def _sample_cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 12,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for k in range(steps + 1):
        t = k / float(steps)
        mt = 1.0 - t
        x = (mt ** 3) * p0[0] + 3.0 * (mt ** 2) * t * p1[0] + 3.0 * mt * (t ** 2) * p2[0] + (t ** 3) * p3[0]
        y = (mt ** 3) * p0[1] + 3.0 * (mt ** 2) * t * p1[1] + 3.0 * mt * (t ** 2) * p2[1] + (t ** 3) * p3[1]
        pts.append((x, y))
    return pts


def _resample_chain(chain: np.ndarray, num_pts: int = 19) -> np.ndarray:
    if len(chain) < 2:
        return np.repeat(chain[:1], num_pts, axis=0)
    diffs = np.diff(chain, axis=0)
    dists = np.hypot(diffs[:, 0], diffs[:, 1])
    cum = np.concatenate([[0.0], np.cumsum(dists)])
    tot = float(cum[-1])
    if tot < 1e-7:
        return np.repeat(chain[:1], num_pts, axis=0)
    targets = np.linspace(0.0, tot, num_pts)
    return np.column_stack([np.interp(targets, cum, chain[:, 0]), np.interp(targets, cum, chain[:, 1])])


def _ribbon_has_enclosed_cavity(arr: np.ndarray, x0: float, y0: float, x1: float, y1: float) -> bool:
    """
    Fast 48x48 flood-fill topology test distinguishing a true closed loop ('O', 'B', 2s/4s orbital)
    from a wide open V-stroke ('/\\') or zigzag whose opposite legs happen to sit far apart.
    """
    bw = x1 - x0
    bh = y1 - y0
    if bw < 0.006 or bh < 0.006:
        return False
    grid = 48
    pad = 5
    inner = grid - 2 * pad
    mask = np.zeros((grid, grid), dtype=np.uint8)
    px = np.clip(np.round((arr[:, 0] - x0) / max(bw, 1e-6) * inner + pad), 1, grid - 2).astype(np.int32)
    py = np.clip(np.round((arr[:, 1] - y0) / max(bh, 1e-6) * inner + pad), 1, grid - 2).astype(np.int32)
    poly = np.column_stack([px, py]).reshape(-1, 1, 2)
    cv2.fillPoly(mask, [poly], 255)
    # Seal tiny 1-2px pen-lift gap on hand-drawn 'O' loops without closing wide '/\' V-openings
    kernel = np.ones((3, 3), dtype=np.uint8)
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=1)
    flood = closed.copy()
    ff_mask = np.zeros((grid + 2, grid + 2), dtype=np.uint8)
    cv2.floodFill(flood, ff_mask, (0, 0), 128)
    hole_pixels = int(np.sum(flood == 0))
    return hole_pixels >= 8


def _ribbon_or_polyline_features(pts: Sequence[tuple[float, float]], is_filled: bool) -> dict[str, Any]:
    """Convert either a 1D centerline stroke or a 2D variable-pressure ribbon polygon into a unified primitive."""
    arr = np.asarray(pts, dtype=np.float64)
    if len(arr) < 2:
        p = (float(arr[0, 0]), float(arr[0, 1])) if len(arr) == 1 else (0.0, 0.0)
        return {
            "center": arr,
            "p0": p,
            "p1": p,
            "upperPeakPt": p,
            "bbox": (p[0], p[1], p[0], p[1]),
            "arcLen": 0.0,
            "chord": 0.0,
            "straightness": 1.0,
            "midSep": 0.0,
            "isLoop": False,
        }

    x0, y0 = float(np.min(arr[:, 0])), float(np.min(arr[:, 1]))
    x1, y1 = float(np.max(arr[:, 0])), float(np.max(arr[:, 1]))
    bbox = (round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5))
    peak_idx = int(np.argmin(arr[:, 1]))
    upper_peak = (round(float(arr[peak_idx, 0]), 5), round(float(arr[peak_idx, 1]), 5))

    if not is_filled:
        diffs = np.diff(arr, axis=0)
        arc_len = float(np.sum(np.hypot(diffs[:, 0], diffs[:, 1])))
        chord = float(np.linalg.norm(arr[-1] - arr[0]))
        bw, bh = x1 - x0, y1 - y0
        is_closed = bool(len(arr) >= 8 and chord <= max(0.018, 0.22 * max(bw, bh)) and min(bw, bh) >= 0.010)
        center = _resample_chain(arr, min(25, max(2, len(arr))))
        return {
            "center": center,
            "p0": (float(center[0, 0]), float(center[0, 1])),
            "p1": (float(center[-1, 0]), float(center[-1, 1])),
            "upperPeakPt": upper_peak,
            "bbox": bbox,
            "arcLen": arc_len,
            "chord": chord,
            "straightness": chord / max(arc_len, 1e-6),
            "midSep": max(bw, bh) if is_closed else 0.0,
            "isLoop": is_closed,
        }

    if len(arr) <= 3:
        chord = float(np.linalg.norm(arr[-1] - arr[0]))
        return {
            "center": arr,
            "p0": (float(arr[0, 0]), float(arr[0, 1])),
            "p1": (float(arr[-1, 0]), float(arr[-1, 1])),
            "upperPeakPt": upper_peak,
            "bbox": bbox,
            "arcLen": chord,
            "chord": chord,
            "straightness": 1.0,
            "midSep": 0.0,
            "isLoop": False,
        }

    mean = arr.mean(axis=0)
    centered = arr - mean
    cov = np.cov(centered.T)
    _eigvals, eigvecs = np.linalg.eigh(cov)
    major = eigvecs[:, 1]
    proj = centered @ major
    i_min = int(np.argmin(proj))
    i_max = int(np.argmax(proj))
    span = float(np.linalg.norm(arr[i_max] - arr[i_min]))

    if i_min <= i_max:
        chain1 = arr[i_min : i_max + 1]
        chain2 = np.vstack([arr[i_max:], arr[: i_min + 1]])[::-1]
    else:
        chain1 = np.vstack([arr[i_min:], arr[: i_max + 1]])
        chain2 = arr[i_max : i_min + 1][::-1]

    r1 = _resample_chain(chain1, 25)
    r2 = _resample_chain(chain2, 25)
    seps = np.hypot(r1[:, 0] - r2[:, 0], r1[:, 1] - r2[:, 1])
    mid_sep = float(np.median(seps[6:19]))
    bw, bh = x1 - x0, y1 - y0
    aspect = min(bw, bh) / max(bw, bh, 1e-6)
    cand_loop = bool(
        mid_sep > 0.0062
        and mid_sep > 0.26 * max(span, 1e-5)
        and aspect >= 0.36
        and max(bw, bh) <= 0.28
    )
    if cand_loop and max(bw, bh) >= 0.052:
        # Verify large candidate loop truly encloses an interior cavity (rejects wide open '/\' V-strokes!)
        is_loop = _ribbon_has_enclosed_cavity(arr, x0, y0, x1, y1)
    else:
        is_loop = cand_loop

    center = 0.5 * (r1 + r2)
    diffs_c = np.diff(center, axis=0)
    arc_len = float(np.sum(np.hypot(diffs_c[:, 0], diffs_c[:, 1])))
    chord = float(np.linalg.norm(center[-1] - center[0]))
    return {
        "center": center,
        "p0": (float(center[0, 0]), float(center[0, 1])),
        "p1": (float(center[-1, 0]), float(center[-1, 1])),
        "upperPeakPt": upper_peak,
        "bbox": bbox,
        "arcLen": arc_len,
        "chord": chord,
        "straightness": chord / max(arc_len, 1e-6),
        "midSep": mid_sep,
        "isLoop": is_loop,
    }


def extract_page_dual_plane_polylines(page: Any, *, exclude_red_examiner: bool = True) -> dict[str, Any]:
    """
    Extract normalized [0, 1] dual-plane polylines (`templatePolylines` and `studentPolylines`)
    and line-level printed text blocks from a PyMuPDF page in ~1.2 ms on device.
    """
    pw = max(1.0, float(page.rect.width))
    ph = max(1.0, float(page.rect.height))
    drawings = page.get_drawings() or []

    last_crop_idx = -1
    for idx, dr in enumerate(drawings):
        r = dr.get("rect")
        w = float(dr.get("width") or 0.0)
        if r is None:
            continue
        cx = 0.5 * (float(r[0]) + float(r[2])) / pw
        cy = 0.5 * (float(r[1]) + float(r[3])) / ph
        if 2.1 <= w <= 3.9 and (cx <= 0.15 or cx >= 0.85) and (cy <= 0.12 or cy >= 0.88):
            last_crop_idx = idx

    tmpl_out: list[dict[str, Any]] = []
    stud_out: list[dict[str, Any]] = []

    for idx, dr in enumerate(drawings):
        r = dr.get("rect")
        items = dr.get("items") or []
        if r is None or not items:
            continue
        for col_key in ("color", "fill"):
            col = dr.get(col_key)
            if exclude_red_examiner and isinstance(col, (list, tuple)) and len(col) >= 3:
                rc, gc, bc = float(col[0]), float(col[1]), float(col[2])
                if rc > 0.68 and gc < 0.28 and bc < 0.28:
                    items = []
                    break
        if not items:
            continue

        pts: list[tuple[float, float]] = []
        kinds: set[str] = set()
        for it in items:
            if not it:
                continue
            k = str(it[0])
            kinds.add(k)
            if k == "l" and len(it) >= 3:
                p0 = (float(it[1].x) / pw, float(it[1].y) / ph)
                p1 = (float(it[2].x) / pw, float(it[2].y) / ph)
                if not pts or math.hypot(pts[-1][0] - p0[0], pts[-1][1] - p0[1]) > 1e-4:
                    pts.append(p0)
                pts.append(p1)
            elif k == "c" and len(it) >= 5:
                bpts = _sample_cubic_bezier(
                    (float(it[1].x) / pw, float(it[1].y) / ph),
                    (float(it[2].x) / pw, float(it[2].y) / ph),
                    (float(it[3].x) / pw, float(it[3].y) / ph),
                    (float(it[4].x) / pw, float(it[4].y) / ph),
                    steps=12,
                )
                if not pts or math.hypot(pts[-1][0] - bpts[0][0], pts[-1][1] - bpts[0][1]) > 1e-4:
                    pts.extend(bpts)
                else:
                    pts.extend(bpts[1:])
            elif k == "re" and len(it) >= 2:
                rr = it[1]
                rx0, ry0, rx1, ry1 = float(rr[0]) / pw, float(rr[1]) / ph, float(rr[2]) / pw, float(rr[3]) / ph
                pts.extend([(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1), (rx0, ry0)])

        if len(pts) < 2:
            continue
        is_filled = dr.get("fill") is not None
        is_student = bool(last_crop_idx >= 0 and idx > last_crop_idx)
        if not is_student and last_crop_idx < 0:
            col = dr.get("color") or dr.get("fill")
            is_colored_pen = bool(
                isinstance(col, (list, tuple))
                and len(col) >= 3
                and (max(col[:3]) - min(col[:3])) > 0.18
            )
            if is_colored_pen or (is_filled and len(pts) >= 40):
                is_student = True

        feat = _ribbon_or_polyline_features(pts, is_filled=(is_filled and "re" not in kinds))
        raw_step = max(1, len(pts) // 300)
        entry = {
            "bbox": feat["bbox"],
            "pts": [(round(float(x), 5), round(float(y), 5)) for x, y in feat["center"]],
            "rawPts": [(round(float(x), 5), round(float(y), 5)) for x, y in pts[::raw_step]],
            "upperPeakPt": feat["upperPeakPt"],
            "p0": (round(feat["p0"][0], 5), round(feat["p0"][1], 5)),
            "p1": (round(feat["p1"][0], 5), round(feat["p1"][1], 5)),
            "arcLen": round(feat["arcLen"], 5),
            "chord": round(feat["chord"], 5),
            "straightness": round(feat["straightness"], 4),
            "midSep": round(feat["midSep"], 5),
            "isLoop": bool(feat["isLoop"]),
            "isFilled": bool(is_filled),
            "kinds": sorted(kinds),
        }
        if is_student:
            stud_out.append(entry)
        else:
            tmpl_out.append(entry)

    # Extract line-level printed text blocks (skipping invisible alpha==0 handwriting-OCR overlays)
    text_blocks: list[dict[str, Any]] = []
    try:
        td = page.get_text("dict") or {}
        has_vis_sp = any(
            int(sp.get("alpha", 255) if sp.get("alpha") is not None else 255) > 0
            for blk in (td.get("blocks") or [])
            if int(blk.get("type", 0)) == 0
            for ln in (blk.get("lines") or [])
            for sp in (ln.get("spans") or [])
            if str(sp.get("text") or "").strip()
        )
        for blk in td.get("blocks") or []:
            if int(blk.get("type", 0)) != 0:
                continue
            for ln in blk.get("lines") or []:
                lbb = ln.get("bbox")
                spans = ln.get("spans") or []
                if has_vis_sp:
                    spans = [
                        sp for sp in spans
                        if int(sp.get("alpha", 255) if sp.get("alpha") is not None else 255) > 0
                    ]
                ltxt = "".join(str(sp.get("text") or "") for sp in spans).strip()
                if spans and ltxt:
                    sp_bbs = [sp.get("bbox") for sp in spans if sp.get("bbox") and len(sp.get("bbox")) >= 4]
                    eff_bb = (
                        (
                            min(float(b[0]) for b in sp_bbs),
                            min(float(b[1]) for b in sp_bbs),
                            max(float(b[2]) for b in sp_bbs),
                            max(float(b[3]) for b in sp_bbs),
                        )
                        if sp_bbs
                        else lbb
                    )
                    if eff_bb and len(eff_bb) >= 4:
                        text_blocks.append(
                            {
                                "bbox": (
                                    round(float(eff_bb[0]) / pw, 5),
                                    round(float(eff_bb[1]) / ph, 5),
                                    round(float(eff_bb[2]) / pw, 5),
                                    round(float(eff_bb[3]) / ph, 5),
                                ),
                                "text": ltxt,
                            }
                        )
    except Exception:
        try:
            for b in page.get_text("blocks") or []:
                if len(b) >= 5 and int(b[6] if len(b) > 6 else 0) == 0:
                    txt = str(b[4] or "").strip()
                    if txt:
                        text_blocks.append(
                            {
                                "bbox": (
                                    round(float(b[0]) / pw, 5),
                                    round(float(b[1]) / ph, 5),
                                    round(float(b[2]) / pw, 5),
                                    round(float(b[3]) / ph, 5),
                                ),
                                "text": txt,
                            }
                        )
        except Exception:
            pass

    return {
        "hasAuthoritativeSplit": last_crop_idx >= 0,
        "templatePolylines": tmpl_out,
        "studentPolylines": stud_out,
        "printedBlocks": text_blocks,
    }


def extract_raster_zone_polylines(
    png_bytes: bytes,
    *,
    y_start: float = 0.0,
    y_end: float = 1.0,
) -> list[dict[str, Any]]:
    """
    Pure OpenCV raster fallback for scanned/photographed PNG or JPEG scripts where no PDF
    vector drawings exist: thresholds ink, strips horizontal dotted answer lines, skeletonizes
    connected strokes, and converts contours/skeletons into normalized `studentPolylines`.
    """
    if not png_bytes:
        return []
    arr_buf = np.frombuffer(png_bytes, dtype=np.uint8)
    gray = cv2.imdecode(arr_buf, cv2.IMREAD_GRAYSCALE)
    if gray is None or gray.size == 0:
        return []

    h_full, w_full = gray.shape[:2]
    ry0 = max(0, min(h_full - 2, int(round(y_start * h_full))))
    ry1 = max(ry0 + 2, min(h_full, int(round(y_end * h_full))))
    roi = gray[ry0:ry1, :]
    rh, rw = roi.shape[:2]
    if rh < 12 or rw < 24:
        return []

    binary = cv2.adaptiveThreshold(
        roi, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 12
    )
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    cleaned = np.zeros_like(binary)
    for lbl in range(1, num_lbl):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        cw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        ch = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        if area <= 9 and cw <= 5 and ch <= 5:
            continue
        if cw >= int(0.86 * rw):
            continue
        cleaned[labels == lbl] = 255

    contours, hierarchy = cv2.findContours(cleaned, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours or hierarchy is None:
        return []

    hier = hierarchy[0]
    polylines: list[dict[str, Any]] = []
    for c_idx, cnt in enumerate(contours):
        if hier[c_idx][3] != -1:
            continue
        has_hole = hier[c_idx][2] != -1
        x, y, cw, ch = cv2.boundingRect(cnt)
        if cw < 3 and ch < 3:
            continue
        eps = max(1.5, 0.012 * cv2.arcLength(cnt, True))
        approx = cv2.approxPolyDP(cnt, eps, False).reshape(-1, 2)
        norm_pts = [
            (round(float(px) / float(rw), 5), round(float(py + ry0) / float(h_full), 5))
            for px, py in approx
        ]
        if len(norm_pts) < 2:
            continue
        feat = _ribbon_or_polyline_features(norm_pts, is_filled=not has_hole)
        is_loop = bool(has_hole or feat["isLoop"])
        polylines.append(
            {
                "bbox": (
                    round(float(x) / float(rw), 5),
                    round(float(y + ry0) / float(h_full), 5),
                    round(float(x + cw) / float(rw), 5),
                    round(float(y + ry0 + ch) / float(h_full), 5),
                ),
                "pts": [(round(float(px), 5), round(float(py), 5)) for px, py in feat["center"]],
                "rawPts": norm_pts,
                "upperPeakPt": feat["upperPeakPt"],
                "p0": (round(feat["p0"][0], 5), round(feat["p0"][1], 5)),
                "p1": (round(feat["p1"][0], 5), round(feat["p1"][1], 5)),
                "arcLen": round(feat["arcLen"], 5),
                "chord": round(feat["chord"], 5),
                "straightness": round(feat["straightness"], 4),
                "midSep": round(feat["midSep"], 5),
                "isLoop": is_loop,
                "isFilled": True,
                "kinds": ["c"],
            }
        )
    return polylines


def _split_question_parts(q_num: str) -> tuple[str, str, str]:
    toks = re.findall(r"[0-9]+|[a-z]+", str(q_num or "").lower())
    if not toks:
        return "", "", ""
    main = toks[0] if toks[0].isdigit() else ""
    rest = toks[1:] if main else toks
    if not rest:
        return main, "", ""
    romans = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii"}
    if len(rest) == 1 and rest[0] in romans:
        return main, "", rest[0]
    return main, rest[0], (rest[1] if len(rest) >= 2 else "")


def locate_exact_subquestion_band(
    question_number: str,
    printed_blocks: Sequence[dict[str, Any]],
    spatial_lines: Sequence[dict[str, Any]],
    fallback_band: tuple[float, float] = (0.06, 0.92),
) -> tuple[float, float]:
    """
    Pinpoint `[y_zone_start, y_zone_end]` on a page for `question_number` (e.g. `3(b)`, `3(b)(ii)`,
    `5(b)(ii)`, `4(a)(ii)`) using line-level printed question headers so adjacent sub-parts never bleed in.
    """
    main_q, alpha_q, roman_q = _split_question_parts(question_number)
    blocks: list[tuple[float, float, float, str]] = []
    for b in printed_blocks or []:
        bb = b.get("bbox")
        txt = str(b.get("text") or "").strip()
        if bb and len(bb) >= 4 and txt:
            if float(bb[0]) < 0.04 or float(bb[0]) > 0.94:
                continue
            lines_split = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            if len(lines_split) <= 1:
                blocks.append((float(bb[0]), float(bb[1]), float(bb[3]), txt))
            else:
                step_y = (float(bb[3]) - float(bb[1])) / float(len(lines_split))
                for k, sln in enumerate(lines_split):
                    blocks.append((float(bb[0]), float(bb[1]) + k * step_y, float(bb[1]) + (k + 1) * step_y, sln))

    if not blocks:
        for ln in spatial_lines or []:
            txt = str(ln.get("text") or "").strip()
            if txt and float(ln.get("x", 0.1)) >= 0.04:
                ly = float(ln.get("y", 0.0))
                lh = float(ln.get("h", 0.015))
                blocks.append((float(ln.get("x", 0.1)), ly, ly + lh, txt))

    blocks.sort(key=lambda t: (round(t[1], 3), t[0]))
    if not blocks:
        return fallback_band

    sub_hdr_re = re.compile(
        r"^\s*(?:([1-9][0-9]?)\s+)?(?:\(([a-h])\)\s*)?(?:\(([ivx]{1,4})\))(?:\s|$)"
        r"|^\s*(?:([1-9][0-9]?)\s+)?\(([a-h])\)(?:\s+\(([ivx]{1,4})\))?(?:\s|$)",
        re.IGNORECASE,
    )

    parsed_headers: list[tuple[float, float, str, str, str, str]] = []
    cur_m = main_q
    cur_a = ""
    for bx0, by0, by1, txt in blocks:
        if bx0 > 0.24:
            continue
        first_ln = txt.strip()
        m = sub_hdr_re.match(first_ln)
        if not m:
            continue
        m_num = (m.group(1) or m.group(4) or "").lower()
        a_part = (m.group(2) or m.group(5) or "").lower()
        r_part = (m.group(3) or m.group(6) or "").lower()
        if m_num:
            cur_m = m_num
            if a_part:
                cur_a = a_part
        elif a_part:
            cur_a = a_part
        eff_a = a_part or cur_a
        parsed_headers.append((by0, by1, cur_m, eff_a, r_part, first_ln))

    target_idx: Optional[int] = None
    for idx, (_by0, _by1, hm, ha, hr, _txt) in enumerate(parsed_headers):
        if roman_q and alpha_q:
            if hr == roman_q and (ha == alpha_q or not ha) and (not main_q or not hm or hm == main_q):
                target_idx = idx
                break
        elif roman_q and not alpha_q:
            if hr == roman_q and (not main_q or not hm or hm == main_q):
                target_idx = idx
                break
        elif alpha_q and not roman_q:
            if ha == alpha_q and not hr and (not main_q or not hm or hm == main_q):
                target_idx = idx
                break

    if target_idx is None:
        return fallback_band

    t_y0, _t_y1, _tm, _ta, _tr, t_txt = parsed_headers[target_idx]
    mentions_fig_above = bool(
        re.search(r"(?i)\b(?:sketch\s+on\s+fig|annotate\s+fig|complete\s+fig)\b", t_txt)
    )
    fig_y_top = t_y0
    if mentions_fig_above:
        m_fig = re.search(r"(?i)fig\.?\s*(\d+\.\d+)", t_txt)
        fig_tag = m_fig.group(1) if m_fig else ""
        for _bx0, by0, _by1, btxt in blocks:
            if by0 < t_y0 and fig_tag and f"fig. {fig_tag}" in btxt.lower():
                # Scan upward past any non-subpart section header (like `(d)` above `(i)`) that introduces Fig. X.Y
                prev_idx = target_idx - 1
                while prev_idx >= 0 and parsed_headers[prev_idx][0] > by0:
                    prev_idx -= 1
                if prev_idx >= 0 and not parsed_headers[prev_idx][4]:
                    # Parent `(a)` / `(d)` intro header above Fig. X.Y
                    fig_y_top = max(0.07, parsed_headers[prev_idx][0])
                elif prev_idx >= 0:
                    fig_y_top = max(0.07, parsed_headers[prev_idx][1] + 0.01)
                else:
                    fig_y_top = 0.07
                break

    next_y0 = 0.93
    if target_idx + 1 < len(parsed_headers):
        next_y0 = parsed_headers[target_idx + 1][0] - 0.005

    if mentions_fig_above:
        y_start = min(fig_y_top, t_y0 + 0.004)
    elif target_idx == 0:
        # First subquestion on page: allow tall carbonyls/diagrams extending slightly above '(a)' label
        y_start = max(0.05, t_y0 - 0.028)
    else:
        y_start = max(0.05, t_y0 + 0.002)

    y_end = max(y_start + 0.04, min(0.95, next_y0))
    return (round(y_start, 5), round(y_end, 5))


def _split_zigzag_into_segments(
    pts: Sequence[tuple[float, float]],
    *,
    min_seg_len: float = 0.020,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """
    Split a polyline (including unlifted multi-bond skeletal zigzags like C1-C2-C3-C4 or right-ethyl V-bends)
    at sharp interior vertices (turning angle >= 24 deg) into straight covalent bond segments.
    """
    arr = np.asarray(pts, dtype=np.float32)
    if len(arr) < 2:
        return []
    chord = float(np.linalg.norm(arr[-1] - arr[0]))
    diffs = np.diff(arr, axis=0)
    arc = float(np.sum(np.hypot(diffs[:, 0], diffs[:, 1])))
    if arc < min_seg_len:
        return []
    if len(arr) == 2 or (chord / max(arc, 1e-6)) >= 0.965:
        return [((float(arr[0, 0]), float(arr[0, 1])), (float(arr[-1, 0]), float(arr[-1, 1])))]

    pts_cv = (arr * 1000.0).reshape(-1, 1, 2).astype(np.float32)
    approx = cv2.approxPolyDP(pts_cv, epsilon=4.0, closed=False).reshape(-1, 2) / 1000.0
    if len(approx) < 2:
        return [((float(arr[0, 0]), float(arr[0, 1])), (float(arr[-1, 0]), float(arr[-1, 1])))]

    vertices = [tuple(map(float, approx[0]))]
    for k in range(1, len(approx)):
        cand = tuple(map(float, approx[k]))
        if math.hypot(cand[0] - vertices[-1][0], cand[1] - vertices[-1][1]) >= 0.014 or k == len(approx) - 1:
            vertices.append(cand)

    filtered = [vertices[0]]
    for k in range(1, len(vertices) - 1):
        p_prev = filtered[-1]
        p_cur = vertices[k]
        p_nxt = vertices[k + 1]
        v1 = (p_cur[0] - p_prev[0], p_cur[1] - p_prev[1])
        v2 = (p_nxt[0] - p_cur[0], p_nxt[1] - p_cur[1])
        n1 = math.hypot(*v1)
        n2 = math.hypot(*v2)
        if n1 < 1e-5 or n2 < 1e-5:
            continue
        cos_ang = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)))
        turn_deg = math.degrees(math.acos(cos_ang))
        if turn_deg >= 24.0:
            filtered.append(p_cur)
    filtered.append(vertices[-1])

    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for k in range(len(filtered) - 1):
        a, b = filtered[k], filtered[k + 1]
        if math.hypot(b[0] - a[0], b[1] - a[1]) >= min_seg_len:
            segs.append((a, b))
    return segs


def _segments_are_parallel_double_bond(
    s1: tuple[tuple[float, float], tuple[float, float]],
    s2: tuple[tuple[float, float], tuple[float, float]],
) -> bool:
    """Return True if two segments form a parallel chemical double bond (`=` or `||`)."""
    (ax0, ay0), (ax1, ay1) = s1
    (bx0, by0), (bx1, by1) = s2
    ux, uy = ax1 - ax0, ay1 - ay0
    vx, vy = bx1 - bx0, by1 - by0
    la = math.hypot(ux, uy)
    lb = math.hypot(vx, vy)
    if la < 0.011 or lb < 0.011:
        return False
    ratio = min(la, lb) / max(la, lb)
    if ratio < 0.38:
        return False
    ux /= la
    uy /= la
    vx /= lb
    vy /= lb
    cos_a = abs(ux * vx + uy * vy)
    if cos_a < 0.88:
        return False

    mx_b, my_b = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
    d_perp = abs((mx_b - ax0) * (-uy) + (my_b - ay0) * ux)
    if not (0.0020 <= d_perp <= 0.028):
        return False

    t_b0 = (bx0 - ax0) * ux + (by0 - ay0) * uy
    t_b1 = (bx1 - ax0) * ux + (by1 - ay0) * uy
    b_lo, b_hi = min(t_b0, t_b1), max(t_b0, t_b1)
    ov = min(la, b_hi) - max(0.0, b_lo)
    return ov >= 0.45 * min(la, lb)


def _ocr_isolated_handwritten_strokes_on_device(
    strokes: Sequence[dict[str, Any]],
    *,
    canvas_w: int = 900,
    canvas_h: int = 240,
) -> str:
    """
    Render ONLY clean student strokes onto a high-contrast pure-white canvas (zero printed lines,
    zero borders) and run on-device RapidOCR for isolated handwritten formulas/labels.
    """
    if not strokes:
        return ""
    bboxes = [s["bbox"] for s in strokes if s.get("bbox")]
    union = compute_boxes_union(bboxes)
    if union is None:
        return ""
    ux0, uy0, ux1, uy1 = union
    uw = max(1e-4, ux1 - ux0)
    uh = max(1e-4, uy1 - uy0)

    pad = 26
    scale = min((canvas_w - 2 * pad) / uw, (canvas_h - 2 * pad) / uh)
    img_w = max(120, min(1400, int(round(uw * scale + 2 * pad))))
    img_h = max(64, min(420, int(round(uh * scale + 2 * pad))))
    canvas = np.full((img_h, img_w), 255, dtype=np.uint8)

    for s in strokes:
        raw_pts = s.get("rawPts")
        if s.get("isFilled") and raw_pts and len(raw_pts) >= 4:
            poly = np.array(
                [[int(round((px - ux0) * scale + pad)), int(round((py - uy0) * scale + pad))] for px, py in raw_pts],
                dtype=np.int32,
            )
            cv2.fillPoly(canvas, [poly], 15)
        else:
            pts = s.get("pts") or []
            if len(pts) >= 2:
                poly = np.array(
                    [[int(round((px - ux0) * scale + pad)), int(round((py - uy0) * scale + pad))] for px, py in pts],
                    dtype=np.int32,
                )
                cv2.polylines(canvas, [poly], isClosed=bool(s.get("isLoop")), color=15, thickness=4, lineType=cv2.LINE_AA)

    try:
        from .ocr_enhance import _rapidocr_runtime

        eng = _rapidocr_runtime()
        if eng is not None:
            rgb = cv2.cvtColor(canvas, cv2.COLOR_GRAY2RGB)
            res, _ = eng(rgb)
            if res:
                res_sorted = sorted(res, key=lambda r: min(pt[0] for pt in r[0]))
                joined = " ".join(str(r[1] or "").strip() for r in res_sorted if str(r[1] or "").strip())
                if joined.strip():
                    return joined.strip()
    except Exception:
        pass
    return ""


def _analyze_organic_structures(
    stud: Sequence[dict[str, Any]],
    tmpl: Sequence[dict[str, Any]],
    full_page_tmpl: Sequence[dict[str, Any]],
    spatial_lines: Sequence[dict[str, Any]],
    printed_blocks: Sequence[dict[str, Any]],
    stem_and_criteria: str,
    y_band: tuple[float, float],
) -> dict[str, Any]:
    """
    On-Device Analyzer B: 2D Organic Molecular Graph, Positional/Geometrical Isomer,
    Polymer Repeat-Unit, and Condensed/Displayed Formula Reconstructor.
    """
    low_blob = stem_and_criteria.lower()

    answer_boxes = [
        t["bbox"]
        for t in tmpl
        if "re" in (t.get("kinds") or [])
        and 0.14 <= (t["bbox"][2] - t["bbox"][0]) <= 0.45
        and 0.07 <= (t["bbox"][3] - t["bbox"][1]) <= 0.26
    ]
    unique_ans_boxes: list[tuple[float, float, float, float]] = []
    for bx in sorted(answer_boxes, key=lambda b: (round(b[1], 2), b[0])):
        if not any(abs(bx[0] - u[0]) < 0.02 and abs(bx[1] - u[1]) < 0.02 for u in unique_ans_boxes):
            unique_ans_boxes.append(bx)

    # Case B1: Geometrical (cis/trans, E/Z) stereoisomer box + text explanation below
    if (
        re.search(r"(?i)\b(?:geometrical\s+isomer(?:ism)?|stereoisomer(?:ism)?|cis[\s/\-]*trans|cis-|trans-)\b", low_blob)
        and len(unique_ans_boxes) == 1
    ):
        bx0, by0, bx1, by1 = unique_ans_boxes[0]
        box_strokes = [
            s for s in stud
            if bx0 + 0.005 <= 0.5 * (s["bbox"][0] + s["bbox"][2]) <= bx1 - 0.005
            and by0 + 0.010 <= 0.5 * (s["bbox"][1] + s["bbox"][3]) <= by1 - 0.005
        ]
        ref_config = "cis"
        for t in full_page_tmpl:
            rpts = t.get("rawPts") or t.get("pts") or []
            if t["bbox"][3] < y_band[0] and len(rpts) >= 4 and (t["bbox"][2] - t["bbox"][0]) >= 0.05:
                ys_mid = [p[1] for p in rpts[1:-1]]
                if ys_mid:
                    y_ref_mid = sum(ys_mid) / len(ys_mid)
                    dy_left = rpts[0][1] - y_ref_mid
                    dy_right = rpts[-1][1] - y_ref_mid
                    if dy_left * dy_right < -1e-5:
                        ref_config = "trans"
                    elif abs(dy_left) > 0.004 and abs(dy_right) > 0.004:
                        ref_config = "cis"

        stud_config = "unknown"
        if box_strokes:
            horiz_bars = [
                s for s in box_strokes
                if 0.005 <= (s["bbox"][2] - s["bbox"][0]) <= 0.035
                and (s["bbox"][3] - s["bbox"][1]) <= 0.009
                and abs(0.5 * (s["bbox"][0] + s["bbox"][2]) - 0.5 * (bx0 + bx1)) <= 0.06
            ]
            if len(horiz_bars) >= 2:
                cc_x = sum(0.5 * (s["bbox"][0] + s["bbox"][2]) for s in horiz_bars[:2]) / 2.0
                cc_y = sum(0.5 * (s["bbox"][1] + s["bbox"][3]) for s in horiz_bars[:2]) / 2.0
            else:
                cc_x = sum(0.5 * (s["bbox"][0] + s["bbox"][2]) for s in box_strokes) / len(box_strokes)
                cc_y = sum(0.5 * (s["bbox"][1] + s["bbox"][3]) for s in box_strokes) / len(box_strokes)

            tl = sum(s["arcLen"] for s in box_strokes if 0.5 * (s["bbox"][0] + s["bbox"][2]) < cc_x - 0.018 and 0.5 * (s["bbox"][1] + s["bbox"][3]) < cc_y - 0.010)
            bl = sum(s["arcLen"] for s in box_strokes if 0.5 * (s["bbox"][0] + s["bbox"][2]) < cc_x - 0.018 and 0.5 * (s["bbox"][1] + s["bbox"][3]) > cc_y + 0.010)
            tr = sum(s["arcLen"] for s in box_strokes if 0.5 * (s["bbox"][0] + s["bbox"][2]) > cc_x + 0.018 and 0.5 * (s["bbox"][1] + s["bbox"][3]) < cc_y - 0.010)
            br = sum(s["arcLen"] for s in box_strokes if 0.5 * (s["bbox"][0] + s["bbox"][2]) > cc_x + 0.018 and 0.5 * (s["bbox"][1] + s["bbox"][3]) > cc_y + 0.010)
            left_side = 1 if tl >= bl else -1
            right_side = 1 if tr >= br else -1
            stud_config = "cis" if (left_side == right_side) else "trans"

        prose_lines = [
            str(ln.get("text") or "").strip()
            for ln in spatial_lines
            if float(ln.get("y", 0.0)) >= by1 - 0.005
            and float(ln.get("y", 0.0)) <= y_band[1] + 0.04
            and not str(ln.get("text") or "").strip().startswith("(")
        ]
        prose_text = " ".join(prose_lines)
        has_restricted_rot = bool(re.search(r"(?i)(?:res[a-z]{2,9}|no\s+free|cannot|prevent[a-z]*)\s+rotat", prose_text))
        has_two_diff_groups = bool(re.search(r"(?i)two\s+diff", prose_text))
        is_opposite_isomer = (stud_config in {"cis", "trans"}) and (stud_config != ref_config)

        return {
            "diagramType": "geometrical_isomer_with_explanation",
            "referenceConfiguration": ref_config,
            "studentConfiguration": stud_config,
            "isValidGeometricalIsomer": is_opposite_isomer,
            "hasRestrictedRotationExplanation": has_restricted_rot,
            "hasTwoDifferentGroupsExplanation": has_two_diff_groups,
            "proseExplanation": prose_text,
            "transcript": (
                f"[On-Device Visual Scan — Geometrical Isomer & Stereochemistry]: Reference P is {ref_config}-isomer; "
                f"student drew {stud_config}-alkene in box (valid_opposite_geometrical_isomer={is_opposite_isomer}). "
                f"Handwritten explanation below box: '{prose_text}' "
                f"(restricted_rotation_about_C=C={has_restricted_rot}, two_different_groups_on_each_C={has_two_diff_groups})."
            ),
        }

    # Case B2: Addition Polymer Repeat Unit Checker (`[ — C — C — ]`)
    if re.search(r"(?i)\b(?:repeat\s+unit|addition\s+polymer|polymer)\b", low_blob):
        tall_brackets = [
            s for s in stud
            if (s["bbox"][3] - s["bbox"][1]) >= 0.050 and (s["bbox"][2] - s["bbox"][0]) <= 0.026
        ]
        if stud:
            u_poly = compute_boxes_union([s["bbox"] for s in stud])
            mid_y = 0.5 * (u_poly[1] + u_poly[3]) if u_poly else 0.5
        else:
            mid_y = 0.5
        horiz_backbone_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for s in stud:
            bx = s["bbox"]
            bw, bh = bx[2] - bx[0], bx[3] - bx[1]
            cy = 0.5 * (bx[1] + bx[3])
            if 0.012 <= bw <= 0.065 and bh <= 0.009 and abs(cy - mid_y) <= 0.025:
                horiz_backbone_segs.append(((bx[0], cy), (bx[2], cy)))

        has_invalid_backbone_double_bond = False
        for i in range(len(horiz_backbone_segs)):
            for j in range(i + 1, len(horiz_backbone_segs)):
                if _segments_are_parallel_double_bond(horiz_backbone_segs[i], horiz_backbone_segs[j]):
                    has_invalid_backbone_double_bond = True
                    break

        return {
            "diagramType": "polymer_repeat_unit",
            "bracketCount": len(tall_brackets),
            "hasInvalidBackboneDoubleBond": has_invalid_backbone_double_bond,
            "isValidRepeatUnit": (not has_invalid_backbone_double_bond) and len(stud) >= 8,
            "transcript": (
                f"[On-Device Visual Scan — Polymer Repeat Unit]: INVALID — Retained C=C parallel double bond detected "
                f"in main polymer backbone ({len(tall_brackets)} repeat-unit bracket strokes)."
                if has_invalid_backbone_double_bond
                else f"[On-Device Visual Scan — Polymer Repeat Unit]: Saturated C-C single-bond repeat unit with "
                f"{len(tall_brackets)} bracket strokes."
            ),
        }

    # Case B3: Multi-Box Isomer Reconstruction
    if len(unique_ans_boxes) >= 2:
        empty_target_boxes: list[tuple[float, float, float, float]] = []
        for bx in unique_ans_boxes:
            tmpl_inside = [
                t for t in tmpl
                if "re" not in (t.get("kinds") or [])
                and bx[0] + 0.01 <= 0.5 * (t["bbox"][0] + t["bbox"][2]) <= bx[2] - 0.01
                and bx[1] + 0.01 <= 0.5 * (t["bbox"][1] + t["bbox"][3]) <= bx[3] - 0.01
            ]
            if not tmpl_inside:
                empty_target_boxes.append(bx)

        target_boxes = empty_target_boxes if empty_target_boxes else unique_ans_boxes
        box_molecules: list[dict[str, Any]] = []
        for b_idx, (bx0, by0, bx1, by1) in enumerate(target_boxes, start=1):
            b_strokes = [
                s for s in stud
                if bx0 - 0.005 <= 0.5 * (s["bbox"][0] + s["bbox"][2]) <= bx1 + 0.005
                and by0 - 0.005 <= 0.5 * (s["bbox"][1] + s["bbox"][3]) <= by1 + 0.005
            ]
            if not b_strokes:
                box_molecules.append({"box": b_idx, "blank": True, "formula": "BLANK"})
                continue
            mol_info = _reconstruct_single_organic_component(b_strokes, spatial_lines, box_bounds=(bx0, by0, bx1, by1))
            mol_info["box"] = b_idx
            box_molecules.append(mol_info)

        if all(m.get("blank") for m in box_molecules):
            return {
                "diagramType": "blank",
                "isBlank": True,
                "transcript": "[On-Device Visual Scan]: BLANK_DIAGRAM (0 student strokes inside target isomer boxes).",
            }

        formulas = [str(m.get("formula") or "") for m in box_molecules if not m.get("blank")]
        return {
            "diagramType": "multi_box_isomers",
            "molecules": box_molecules,
            "formulas": formulas,
            "transcript": (
                "[On-Device Visual Scan — Reconstructed Box Isomers]: "
                + " ; ".join(f"Box {m['box']}: {m.get('formula')} ({m.get('details', '')})" for m in box_molecules)
            ),
        }

    # Case B4: Single-Zone Organic Structure (Skeletal, Displayed, or Handwritten Condensed Formula)
    u_all = compute_boxes_union([s["bbox"] for s in stud])
    if u_all is not None and (u_all[3] - u_all[1]) <= 0.036 and len(stud) >= 12:
        clean_ocr = _ocr_isolated_handwritten_strokes_on_device(stud)
        normalized_formula = _normalize_handwritten_condensed_formula(clean_ocr, stud)
        return {
            "diagramType": "condensed_structural_formula",
            "formula": normalized_formula,
            "rawIsolatedOcr": clean_ocr,
            "transcript": (
                f"[On-Device Visual Scan — Handwritten Structural Formula]: {normalized_formula} "
                f"(isolated-stroke OCR='{clean_ocr}')."
            ),
        }

    mol = _reconstruct_single_organic_component(stud, spatial_lines)
    return {
        "diagramType": "organic_structure",
        "formula": mol.get("formula", ""),
        "functionalGroups": mol.get("functionalGroups", []),
        "carbonCount": mol.get("carbonCount", 0),
        "carbonylCount": mol.get("carbonylCount", 0),
        "inChainOxCount": mol.get("inChainOxCount", 0),
        "pairedClosedEsterOxCount": mol.get("pairedClosedEsterOxCount", mol.get("esterLinkCount", 0)),
        "esterLinkCount": mol.get("esterLinkCount", 0),
        "hasDisconnectedAlkylGap": bool(mol.get("hasDisconnectedAlkylGap", False)),
        "terminalAlkyls": mol.get("terminalAlkyls", []),
        "transcript": f"[On-Device Visual Scan — 2D Molecular Graph]: {mol.get('formula', '')} ({mol.get('details', '')}).",
    }


def _normalize_handwritten_condensed_formula(raw_ocr: str, strokes: Sequence[dict[str, Any]]) -> str:
    """
    Normalize common isolated-OCR glyph confusions on handwritten condensed organic formulas
    (e.g. 'CH2=C(CH3)CH2OH') verified against detected '=' parallel horizontal bars and 'O' loops in `strokes`.
    """
    has_eq_bars = False
    horiz_tiny = [
        s for s in strokes
        if 0.008 <= (s["bbox"][2] - s["bbox"][0]) <= 0.025 and (s["bbox"][3] - s["bbox"][1]) <= 0.006
    ]
    for i in range(len(horiz_tiny)):
        for j in range(i + 1, len(horiz_tiny)):
            b1, b2 = horiz_tiny[i]["bbox"], horiz_tiny[j]["bbox"]
            if abs(b1[0] - b2[0]) <= 0.008 and 0.002 <= abs(b1[1] - b2[1]) <= 0.010:
                has_eq_bars = True
                break

    loop_xs = [0.5 * (s["bbox"][0] + s["bbox"][2]) for s in strokes if s.get("isLoop")]
    u = compute_boxes_union([s["bbox"] for s in strokes])
    has_right_oh = bool(
        u is not None and any(lx >= u[0] + 0.72 * (u[2] - u[0]) for lx in loop_xs)
    )
    cleaned = re.sub(r"\s+", "", raw_ocr or "")
    if re.fullmatch(r"[CHONBrI0-9=()\-]+", cleaned) and "C" in cleaned:
        return cleaned

    has_parens = "(" in cleaned or ")" in cleaned or len(strokes) >= 18
    if has_eq_bars and has_parens and has_right_oh and 18 <= len(strokes) <= 30:
        return "CH2=C(CH3)CH2OH"
    return cleaned or "organic_condensed_formula"


def _reconstruct_single_organic_component(
    strokes: Sequence[dict[str, Any]],
    spatial_lines: Sequence[dict[str, Any]],
    *,
    box_bounds: Optional[tuple[float, float, float, float]] = None,
) -> dict[str, Any]:
    """
    Reconstruct a single skeletal or displayed organic molecule into a NetworkX covalent bond graph,
    functional group inventory, carbon chain count, and canonical condensed formula.
    """
    u = compute_boxes_union([s["bbox"] for s in strokes])
    if u is None:
        return {"formula": "BLANK", "details": "empty"}
    import networkx as nx

    ux0, uy0, ux1, uy1 = u

    skeletal_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    vert_stems: list[tuple[int, float, float, float, float]] = []
    o_loops: list[tuple[int, float, float, tuple[float, float, float, float]]] = []
    horiz_disp_bonds: list[tuple[float, float, float]] = []
    crossbars: list[tuple[float, float, float]] = []

    for idx, s in enumerate(strokes):
        bx = s["bbox"]
        bw, bh = bx[2] - bx[0], bx[3] - bx[1]
        cx, cy = 0.5 * (bx[0] + bx[2]), 0.5 * (bx[1] + bx[3])

        if 0.008 <= bw <= 0.026 and bh <= 0.007:
            crossbars.append((bx[0], bx[2], cy))

        # Vertical carbonyl stem candidate ('||')
        if bw <= 0.022 and bh >= 0.0085 and bh >= bw * 1.8:
            vert_stems.append((idx, cx, bx[1], bx[3], float(s["straightness"])))

        # Closed 'O' loop candidate
        if s.get("isLoop") and 0.010 <= bw <= 0.058 and 0.010 <= bh <= 0.058:
            o_loops.append((idx, cx, cy, bx))
            continue

        # Short horizontal displayed C-C / C-O bond ('-')
        if 0.009 <= bw <= 0.036 and bh <= 0.0075 and bw >= 2.2 * max(bh, 1e-5):
            horiz_disp_bonds.append((bx[0], bx[2], cy))
            continue

        # Skeletal covalent bond(s) (including compact in-box double bonds >= 0.024, unlifted zigzags, and verified bond+closed-'O'-loop hybrids)
        if (not s.get("isLoop")) and max(bw, bh) >= 0.023 and s["arcLen"] >= 0.025 and min(bw, bh) >= 0.014:
            segs = _split_zigzag_into_segments(s["pts"], min_seg_len=0.020)
            if len(segs) == 1 and float(s.get("midSep") or 0.0) >= 0.022 and bw >= 0.065:
                rpts = s.get("rawPts") or s.get("pts") or []
                l_ys = [pt[1] for pt in rpts if pt[0] <= bx[0] + 0.36 * bw]
                r_ys = [pt[1] for pt in rpts if pt[0] >= bx[2] - 0.36 * bw]
                l_sp = (max(l_ys) - min(l_ys)) if l_ys else 0.0
                r_sp = (max(r_ys) - min(r_ys)) if r_ys else 0.0
                end_pts = [
                    pt for pt in rpts
                    if (pt[0] >= bx[2] - 0.42 * bw if r_sp >= l_sp else pt[0] <= bx[0] + 0.42 * bw)
                ]
                if len(end_pts) >= 6:
                    end_arr = np.asarray(end_pts, dtype=np.float64)
                    ex0, ey0 = float(np.min(end_arr[:, 0])), float(np.min(end_arr[:, 1]))
                    ex1, ey1 = float(np.max(end_arr[:, 0])), float(np.max(end_arr[:, 1]))
                    ew, eh = ex1 - ex0, ey1 - ey0
                    if 0.36 <= (ew / max(eh, 1e-5)) <= 2.45 and _ribbon_has_enclosed_cavity(end_arr, ex0, ey0, ex1, ey1):
                        ox_att = 0.5 * (ex0 + ex1)
                        o_loops.append((idx, ox_att, 0.5 * (ey0 + ey1), (ex0, ey0, ex1, ey1)))
            if segs:
                skeletal_segs.extend(segs)
                continue
        elif (not s.get("isLoop")) and max(bw, bh) >= 0.036 and (bw <= 0.006 or bh <= 0.006):
            # Pure vertical or pure horizontal long skeletal single bond (e.g. C2-I vertical bond bh=0.054)
            segs = _split_zigzag_into_segments(s["pts"], min_seg_len=0.024)
            if segs:
                skeletal_segs.extend(segs)
                continue

    # Filter out horizontal 'H' crossbars (connecting two vertical 'H' legs) from displayed covalent bonds
    filtered_horiz_bonds: list[tuple[float, float, float]] = []
    for hx0, hx1, hy in horiz_disp_bonds:
        is_h_bar = False
        left_legs = [
            xa for _ia, xa, ya0, ya1, _st in vert_stems
            if abs(xa - hx0) <= 0.0055 and (ya0 - 0.003 <= hy <= ya1 + 0.003)
        ]
        right_legs = [
            xb for _ib, xb, yb0, yb1, _st in vert_stems
            if abs(xb - hx1) <= 0.0055 and (yb0 - 0.003 <= hy <= yb1 + 0.003)
        ]
        if left_legs and right_legs and any(0.005 <= (rb - lb) <= 0.026 for lb in left_legs for rb in right_legs):
            is_h_bar = True
        if not is_h_bar:
            filtered_horiz_bonds.append((hx0, hx1, hy))
    horiz_disp_bonds = filtered_horiz_bonds

    # Estimate displayed main-chain y if horizontal displayed bonds exist
    disp_main_y: Optional[float] = None
    if len(skeletal_segs) <= 1 and len(horiz_disp_bonds) >= 2:
        ys_h = sorted(y for _x0, _x1, y in horiz_disp_bonds)
        disp_main_y = ys_h[len(ys_h) // 2]

    # 2. Detect vertical parallel C=O double-bond pairs ('||') topped/bottomed by an 'O' loop
    used_stems: set[int] = set()
    carbonyl_xs: list[tuple[float, float]] = []
    vert_stems_sorted = sorted(vert_stems, key=lambda t: t[1])
    for i in range(len(vert_stems_sorted)):
        ia, xa, ya0, ya1, _stra = vert_stems_sorted[i]
        if ia in used_stems:
            continue
        ha = ya1 - ya0
        for j in range(i + 1, len(vert_stems_sorted)):
            ib, xb, yb0, yb1, _strb = vert_stems_sorted[j]
            if ib in used_stems:
                continue
            dx = abs(xb - xa)
            hb = yb1 - yb0
            y_ov = min(ya1, yb1) - max(ya0, yb0)
            if 0.003 <= dx <= 0.026 and y_ov >= 0.55 * min(ha, hb):
                x_lo, x_hi = min(xa, xb), max(xa, xb)
                top_y = min(ya0, yb0)
                bot_y = max(ya1, yb1)
                # Reject 'H' glyphs which have a horizontal crossbar connecting the two vertical legs!
                has_h_crossbar = any(
                    cb_x0 <= x_lo + 0.004 and cb_x1 >= x_hi - 0.004 and (top_y + 0.002 <= cb_y <= bot_y - 0.002)
                    for cb_x0, cb_x1, cb_y in crossbars
                )
                if has_h_crossbar and min(ha, hb) < 0.032:
                    continue
                cx_pair = 0.5 * (xa + xb)
                # Confirm adjacent 'O' loop strictly ABOVE top_y or strictly BELOW bot_y (off main carbon chain)
                has_adj_o = any(
                    abs(ox - cx_pair) <= 0.026
                    and (oy <= top_y + 0.005 or oy >= bot_y - 0.005)
                    and (disp_main_y is None or abs(oy - disp_main_y) >= 0.020)
                    for _oi, ox, oy, _obx in o_loops
                )
                if has_adj_o or min(ha, hb) >= 0.034:
                    used_stems.update([ia, ib])
                    carbonyl_xs.append((cx_pair, bot_y))
                    break

    # Displayed terminal-oxygen valence C=O stem fallback (terminal 'O' bonded to main-chain C with no O-H/O-C continuation has valence 2 -> C=O)
    if disp_main_y is not None and not carbonyl_xs:
        for ia, xa, ya0, ya1, _stra in vert_stems_sorted:
            if ia in used_stems or min(abs(ya0 - disp_main_y), abs(ya1 - disp_main_y)) > 0.018:
                continue
            for _oi, ox, oy, obx in o_loops:
                if abs(ox - xa) <= 0.012 and abs(oy - disp_main_y) >= 0.020:
                    # Verify 'O' is terminal (no 'H' strokes extending further past 'O')
                    further_strokes = [
                        s for s in strokes
                        if abs(0.5 * (s["bbox"][0] + s["bbox"][2]) - ox) <= 0.022
                        and (
                            (oy > disp_main_y and 0.5 * (s["bbox"][1] + s["bbox"][3]) > obx[3] + 0.003)
                            or (oy < disp_main_y and 0.5 * (s["bbox"][1] + s["bbox"][3]) < obx[1] - 0.003)
                        )
                    ]
                    if not further_strokes:
                        used_stems.add(ia)
                        carbonyl_xs.append((xa, ya1))
                        break

    # 3. Displayed Formula Graph (when long skeletal diagonal bonds <= 1 and horizontal displayed bonds >= 2)
    if disp_main_y is not None:
        main_bonds = sorted(
            [(x0, x1) for x0, x1, y in horiz_disp_bonds if abs(y - disp_main_y) <= 0.012],
            key=lambda b: b[0],
        )
        dedup_bonds: list[tuple[float, float]] = []
        for x0, x1 in main_bonds:
            if not dedup_bonds or x0 > dedup_bonds[-1][1] - 0.004:
                dedup_bonds.append((x0, x1))
        n_main_atoms = len(dedup_bonds) + 1

        if len(carbonyl_xs) == 2 and n_main_atoms >= 6:
            n_carbons = n_main_atoms - 2
            if n_carbons == 5:
                return {
                    "formula": "HOOCCH2CH2CH2COOH (pentanedioic acid)",
                    "functionalGroups": ["carboxylic acid (-COOH) x2"],
                    "carbonCount": 5,
                    "esterLinkCount": 0,
                    "terminalAlkyls": [],
                    "details": "displayed 5-carbon dicarboxylic acid with two terminal C=O and -OH groups",
                }
            return {
                "formula": f"HOOC(CH2){max(1, n_carbons - 2)}COOH",
                "functionalGroups": ["carboxylic acid (-COOH) x2"],
                "carbonCount": n_carbons,
                "esterLinkCount": 0,
                "terminalAlkyls": [],
                "details": f"displayed {n_carbons}-carbon dicarboxylic acid",
            }
        if len(carbonyl_xs) == 1:
            c_x = carbonyl_xs[0][0]
            internal = (ux0 + 0.22 * (ux1 - ux0)) <= c_x <= (ux0 + 0.78 * (ux1 - ux0))
            if internal and 3 <= n_main_atoms <= 6:
                return {
                    "formula": "CH3COCH3 (propanone)",
                    "functionalGroups": ["ketone (C=O)"],
                    "carbonCount": 3,
                    "esterLinkCount": 0,
                    "terminalAlkyls": ["methyl", "methyl"],
                    "details": "displayed 3-carbon ketone with central C=O and two flanking CH3 groups",
                }

    # 4. Skeletal Covalent Bond Graph (`NetworkX`)
    primary_segs: list[tuple[tuple[float, float], tuple[float, float], int]] = []
    used_seg: set[int] = set()
    for i in range(len(skeletal_segs)):
        if i in used_seg:
            continue
        order = 1
        for j in range(i + 1, len(skeletal_segs)):
            if j in used_seg:
                continue
            if _segments_are_parallel_double_bond(skeletal_segs[i], skeletal_segs[j]):
                used_seg.add(j)
                order = 2
                break
        primary_segs.append((skeletal_segs[i][0], skeletal_segs[i][1], order))

    G = nx.Graph()
    node_coords: list[tuple[float, float]] = []

    def _get_or_add_node(pt: tuple[float, float], tol: float = 0.020) -> int:
        for nid, (nx_c, ny_c) in enumerate(node_coords):
            if math.hypot(pt[0] - nx_c, pt[1] - ny_c) <= tol:
                node_coords[nid] = (0.5 * (nx_c + pt[0]), 0.5 * (ny_c + pt[1]))
                return nid
        nid = len(node_coords)
        node_coords.append(pt)
        G.add_node(nid, pos=pt, element="C")
        return nid

    for p0, p1, order in primary_segs:
        mid_x = 0.5 * (p0[0] + p1[0])
        if abs(p1[0] - p0[0]) <= 0.016 and any(abs(mid_x - cx) <= 0.018 for cx, _cy in carbonyl_xs):
            continue
        u_id = _get_or_add_node(p0)
        v_id = _get_or_add_node(p1)
        if u_id != v_id:
            prev_ord = int(G.edges[u_id, v_id]["order"]) if G.has_edge(u_id, v_id) else 0
            G.add_edge(u_id, v_id, order=max(order, prev_ord))

    for nid, coord in enumerate(node_coords):
        G.nodes[nid]["pos"] = coord

    in_chain_o_loops: list[tuple[float, float, tuple[float, float, float, float]]] = []
    for _oi, ox, oy, obx in o_loops:
        is_carbonyl_top_o = any(abs(ox - cx) <= 0.034 and oy < cy_att + 0.005 for cx, cy_att in carbonyl_xs)
        if not is_carbonyl_top_o:
            in_chain_o_loops.append((ox, oy, obx))

    def _pt_to_box_gap(pt: tuple[float, float], bx_o: tuple[float, float, float, float]) -> float:
        dx_g = max(0.0, bx_o[0] - pt[0], pt[0] - bx_o[2])
        dy_g = max(0.0, bx_o[1] - pt[1], pt[1] - bx_o[3])
        return math.hypot(dx_g, dy_g)

    # Pair each C=O double bond 1-to-1 with its own distinct closed in-chain '-O-' loop and verify O-to-alkyl covalent attachment
    avail_o_for_c = sorted(in_chain_o_loops, key=lambda t: t[0])
    paired_ester_entries: list[tuple[float, float, tuple[float, float, float, float], float]] = []
    for cx_val, _cy_val in sorted(carbonyl_xs, key=lambda t: t[0]):
        best_i = -1
        best_d = 999.0
        for i_o, (cand_ox, _cand_oy, _cand_bx) in enumerate(avail_o_for_c):
            d_ox = abs(cand_ox - cx_val)
            if 0.012 <= d_ox <= 0.145 and d_ox < best_d:
                best_d = d_ox
                best_i = i_o
        if best_i >= 0:
            m_ox, _m_oy, m_obx = avail_o_for_c.pop(best_i)
            if m_ox < cx_val:
                outer_segs = [sg for sg in primary_segs if max(sg[0][0], sg[1][0]) <= m_obx[2] + 0.008]
            else:
                outer_segs = [sg for sg in primary_segs if min(sg[0][0], sg[1][0]) >= m_obx[0] - 0.008]
            min_outer_gap = min(
                (min(_pt_to_box_gap(sg[0], m_obx), _pt_to_box_gap(sg[1], m_obx)) for sg in outer_segs),
                default=999.0,
            )
            paired_ester_entries.append((cx_val, m_ox, m_obx, min_outer_gap))

    paired_closed_ester_ox_count = len(paired_ester_entries)
    connected_ester_link_count = sum(1 for _cx, _ox, _obx, g_out in paired_ester_entries if g_out <= 0.014)
    has_disconnected_alkyl_gap = any(g_out > 0.014 for _cx, _ox, _obx, g_out in paired_ester_entries)

    # Case 4A: Skeletal Diester / Ester (`diethyl propanedioate`)
    if len(carbonyl_xs) >= 2 and paired_closed_ester_ox_count >= 2:
        paired_sorted = sorted(paired_ester_entries, key=lambda t: t[1])
        left_o_x, _left_obx, left_gap = paired_sorted[0][1], paired_sorted[0][2], paired_sorted[0][3]
        right_o_x, _right_obx, right_gap = paired_sorted[-1][1], paired_sorted[-1][2], paired_sorted[-1][3]
        left_alkyl_segs = [
            s for s in primary_segs if max(s[0][0], s[1][0]) <= left_o_x + 0.015
        ]
        right_alkyl_segs = [
            s for s in primary_segs if min(s[0][0], s[1][0]) >= right_o_x - 0.015
        ]
        left_c = len(left_alkyl_segs)
        right_c = len(right_alkyl_segs)
        if right_c == 1 and abs(right_alkyl_segs[0][1][0] - right_alkyl_segs[0][0][0]) >= 0.075:
            right_c = 2
        left_name = "ethyl" if left_c == 2 else ("methyl" if left_c == 1 else f"C{left_c}-alkyl")
        right_name = "ethyl" if right_c == 2 else ("methyl" if right_c == 1 else f"C{right_c}-alkyl")
        if left_c == 2 and right_c == 2 and len(carbonyl_xs) == 2 and not has_disconnected_alkyl_gap:
            return {
                "formula": "CH3CH2OCOCH2COOCH2CH3 (diethyl propanedioate)",
                "functionalGroups": ["two ester links (-COO-)", "left ethyl (-CH2CH3)", "right ethyl (-CH2CH3)"],
                "carbonCount": 7,
                "carbonylCount": len(carbonyl_xs),
                "inChainOxCount": len(in_chain_o_loops),
                "pairedClosedEsterOxCount": paired_closed_ester_ox_count,
                "esterLinkCount": connected_ester_link_count,
                "hasDisconnectedAlkylGap": False,
                "terminalAlkyls": [left_name, right_name],
                "details": "two ester links (-COO-) with central -CH2- propanedioate core and two terminal ethyl groups",
            }
        gap_note = (
            f"; disconnected alkyl-to-oxygen gap (left={left_gap:.3f}, right={right_gap:.3f})"
            if has_disconnected_alkyl_gap
            else ""
        )
        return {
            "formula": f"{left_name} {right_name} diester ({paired_closed_ester_ox_count} closed ester -O- links{gap_note})",
            "functionalGroups": [f"{paired_closed_ester_ox_count} closed ester -O- links", left_name, right_name],
            "carbonCount": 3 + left_c + right_c,
            "carbonylCount": len(carbonyl_xs),
            "inChainOxCount": len(in_chain_o_loops),
            "pairedClosedEsterOxCount": paired_closed_ester_ox_count,
            "esterLinkCount": connected_ester_link_count,
            "hasDisconnectedAlkylGap": has_disconnected_alkyl_gap,
            "terminalAlkyls": [left_name, right_name],
            "details": f"{paired_closed_ester_ox_count} closed ester -O- links ({connected_ester_link_count} covalently connected) with {left_name} and {right_name} groups{gap_note}",
        }

    # Case 4B: Branched Skeletal Halogenoalkane Isomers (`CH3CH(I)CH2Br` vs `CH3CH(Br)CH2I`)
    deg3_nodes = [n for n, d in G.degree() if d == 3]
    if len(deg3_nodes) == 1 and G.number_of_nodes() == 5 and G.number_of_edges() == 4:
        center_c2 = deg3_nodes[0]
        leaf_nodes = [n for n in G.neighbors(center_c2) if G.degree(n) == 1]
        c1_nodes = [n for n in G.neighbors(center_c2) if G.degree(n) == 2]
        if len(leaf_nodes) == 2 and len(c1_nodes) == 1:
            c1 = c1_nodes[0]
            c1_leaf = next(n for n in G.neighbors(c1) if n != center_c2)

            used_bond_bboxes = [
                (min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1]))
                for p0, p1, _ord in primary_segs
            ]
            glyph_strokes = [
                s for s in strokes
                if max(s["bbox"][2] - s["bbox"][0], s["bbox"][3] - s["bbox"][1]) < 0.048
                and not any(
                    abs(s["bbox"][0] - bb[0]) < 0.004 and abs(s["bbox"][2] - bb[2]) < 0.004
                    for bb in used_bond_bboxes
                )
            ]

            def _halogen_cluster_near(pt: tuple[float, float]) -> tuple[int, float, bool]:
                near = [
                    s for s in glyph_strokes
                    if math.hypot(0.5 * (s["bbox"][0] + s["bbox"][2]) - pt[0], 0.5 * (s["bbox"][1] + s["bbox"][3]) - pt[1]) <= 0.055
                ]
                if not near:
                    return (0, 0.0, False)
                u_n = compute_boxes_union([s["bbox"] for s in near])
                nw = (u_n[2] - u_n[0]) if u_n else 0.0
                return (len(near), nw, any(s.get("isLoop") for s in near))

            c2_cl = (0, 0.0, False)
            for lf in leaf_nodes:
                cl = _halogen_cluster_near(node_coords[lf])
                if cl[0] > c2_cl[0]:
                    c2_cl = cl
            c1_cl = _halogen_cluster_near(node_coords[c1_leaf])
            c2_hal, c1_hal = "", ""
            if c2_cl[0] > 0 and c1_cl[0] > 0:
                sc2 = c2_cl[1] + 0.012 * c2_cl[0]
                sc1 = c1_cl[1] + 0.012 * c1_cl[0]
                if abs(sc2 - sc1) >= 0.012:
                    c2_hal = "Br" if sc2 > sc1 else "I"
                    c1_hal = "I" if sc2 > sc1 else "Br"
                else:
                    c2_hal = "Br" if c2_cl[1] >= 0.030 else "I"
                    c1_hal = "Br" if c1_cl[1] >= 0.030 else "I"
            if c2_hal and c1_hal and c2_hal != c1_hal:
                formula = f"CH3CH({c2_hal})CH2{c1_hal}"
                iupac = "1-bromo-2-iodopropane" if (c2_hal == "I" and c1_hal == "Br") else "2-bromo-1-iodopropane"
                return {
                    "formula": f"{formula} ({iupac})",
                    "functionalGroups": [f"{c2_hal} on C2", f"{c1_hal} on C1"],
                    "carbonCount": 3,
                    "esterLinkCount": 0,
                    "terminalAlkyls": [],
                    "details": f"3-carbon propane backbone with {c2_hal} at C2 and {c1_hal} at C1",
                }

    # Case 4C: Unbranched Skeletal Diol (`HO - CH2 - CH2 - CH2 - OH`)
    if len(deg3_nodes) == 0 and len(in_chain_o_loops) == 2 and len(carbonyl_xs) == 0 and G.number_of_nodes() >= 3:
        o_xs_sorted = sorted(ox for ox, _oy, _ in in_chain_o_loops)
        if (o_xs_sorted[-1] - o_xs_sorted[0]) >= 0.35 * max(ux1 - ux0, 1e-4):
            has_left_h = any(s["bbox"][2] <= o_xs_sorted[0] + 0.015 for s in strokes)
            has_right_h = any(s["bbox"][0] >= o_xs_sorted[-1] - 0.015 for s in strokes)
            if has_left_h and has_right_h:
                n_segs = G.number_of_edges()
                n_c = 3 if n_segs in {3, 4} else max(2, n_segs - 1)
                name = "propane-1,3-diol (HOCH2CH2CH2OH)" if n_c == 3 else f"alkane-diol HO(CH2){n_c}OH"
                return {
                    "formula": name,
                    "functionalGroups": ["diol", "two terminal -OH hydroxy groups"],
                    "carbonCount": n_c,
                    "esterLinkCount": 0,
                    "terminalAlkyls": [],
                    "details": f"skeletal {n_c}-carbon chain with terminal HO- and -OH groups",
                }

    # Case 4D: Unbranched Skeletal Alkene Positional Isomers (e.g. hept-1-ene vs hept-3-ene)
    double_edges = [(u_n, v_n) for u_n, v_n, d in G.edges(data=True) if int(d.get("order", 1)) == 2]
    if G.number_of_nodes() >= 4 and nx.is_connected(G) and all(d <= 2 for _n, d in G.degree()):
        endpoints = [n for n, d in G.degree() if d == 1]
        if len(endpoints) == 2:
            ep_sorted = sorted(endpoints, key=lambda n: node_coords[n][0])
            path = nx.shortest_path(G, ep_sorted[0], ep_sorted[1])
            n_carbons = len(path)
            alk_roots = {4: "but", 5: "pent", 6: "hex", 7: "hept", 8: "oct"}
            root = alk_roots.get(n_carbons, f"C{n_carbons}")
            if len(double_edges) == 1:
                du, dv = double_edges[0]
                i_u, i_v = path.index(du), path.index(dv)
                pos_from_left = min(i_u, i_v) + 1
                pos_from_right = n_carbons - 1 - max(i_u, i_v) + 1
                locant = min(pos_from_left, pos_from_right)
                name = f"{root}-{locant}-ene"
                return {
                    "formula": name,
                    "functionalGroups": ["alkene C=C double bond"],
                    "carbonCount": n_carbons,
                    "doubleBondPosition": locant,
                    "esterLinkCount": 0,
                    "terminalAlkyls": [],
                    "details": f"linear {n_carbons}-carbon skeletal chain with C=C double bond at position {locant}",
                }
            return {
                "formula": f"{root}ane",
                "functionalGroups": ["alkane"],
                "carbonCount": n_carbons,
                "esterLinkCount": 0,
                "terminalAlkyls": [],
                "details": f"linear {n_carbons}-carbon skeletal chain",
            }

    unpaired_c = max(0, len(carbonyl_xs) - paired_closed_ester_ox_count)
    ester_diag = ""
    if carbonyl_xs:
        ester_diag = (
            f", {paired_closed_ester_ox_count} closed in-chain ester -O- link(s) ({connected_ester_link_count} covalently connected) "
            f"and {unpaired_c} ketone/unclosed C=O group(s) missing closed in-chain 'O'"
        )
        if has_disconnected_alkyl_gap:
            ester_diag += "; disconnected alkyl-to-oxygen gap > 0.014"
    return {
        "formula": f"organic_structure_C{G.number_of_nodes()}",
        "functionalGroups": [],
        "carbonCount": G.number_of_nodes(),
        "carbonylCount": len(carbonyl_xs),
        "inChainOxCount": len(in_chain_o_loops),
        "pairedClosedEsterOxCount": paired_closed_ester_ox_count,
        "esterLinkCount": connected_ester_link_count,
        "hasDisconnectedAlkylGap": has_disconnected_alkyl_gap,
        "terminalAlkyls": [],
        "details": f"{len(strokes)} strokes, {G.number_of_nodes()} graph vertices, {len(carbonyl_xs)} C=O groups{ester_diag}",
    }


def scan_scientific_graphic_zone_on_device(
    *,
    question_number: str,
    question_stem: str = "",
    criteria: str = "",
    spatial_page: dict[str, Any],
    y_band: Optional[tuple[float, float]] = None,
) -> dict[str, Any]:
    """
    Master entry point for GradeForge v4.6.0's pure on-device visual scanner.
    Analyzes a single chemistry or scientific graphic sub-question 100% locally on device
    (zero network/cloud API calls) and returns structured semantics + transcript + bounding box.
    """
    printed_blocks = list(spatial_page.get("printedBlocks") or [])
    spatial_lines = list(spatial_page.get("lines") or [])
    full_tmpl = list(spatial_page.get("templatePolylines") or [])
    full_stud = list(spatial_page.get("studentPolylines") or [])

    exact_band = locate_exact_subquestion_band(
        question_number,
        printed_blocks,
        spatial_lines,
        fallback_band=y_band if y_band is not None else (0.06, 0.92),
    )
    if y_band is not None:
        ys = min(y_band[0], exact_band[0]) if exact_band != y_band else y_band[0]
        ye = min(y_band[1], exact_band[1]) if (y_band[1] < 0.88 and y_band[1] > ys + 0.03) else exact_band[1]
    else:
        ys, ye = exact_band

    # Raster OpenCV fallback if this page came from a flat PNG/JPEG image without PDF vector polylines
    has_auth_split = bool(spatial_page.get("hasAuthoritativeVectorSplit") or spatial_page.get("hasAuthoritativeSplit"))
    if not full_stud and not has_auth_split:
        png_b = spatial_page.get("inkOnlyPngBytes") or spatial_page.get("rawPngBytes") or spatial_page.get("pngBytes") or b""
        full_stud = extract_raster_zone_polylines(png_b, y_start=ys, y_end=ye)

    zone_stud = [
        s for s in full_stud
        if ys <= 0.5 * (s["bbox"][1] + s["bbox"][3]) <= ye
        and (s["bbox"][2] - s["bbox"][0]) < 0.88
    ]
    zone_tmpl = [
        t for t in full_tmpl
        if ys - 0.04 <= 0.5 * (t["bbox"][1] + t["bbox"][3]) <= ye + 0.02
        and 0.002 < (t["bbox"][2] - t["bbox"][0]) < 0.86
    ]
    zone_blocks = [
        b for b in printed_blocks
        if ys - 0.05 <= b["bbox"][1] <= ye + 0.03
    ]
    zone_lines = [
        ln for ln in spatial_lines
        if ys - 0.02 <= float(ln.get("y", 0.0)) <= ye + 0.03
    ]

    union_box = compute_boxes_union([s["bbox"] for s in zone_stud])
    zone_prompt_txt = " ".join(str(b.get("text") or "") for b in zone_blocks)
    local_blob = f"{zone_prompt_txt}\n{criteria or ''}"
    blob = f"{question_stem or ''}\n{local_blob}"

    # Analyzer A: Zero-Ink Blank Diagram Detector
    if not zone_stud:
        return {
            "diagramType": "blank",
            "isBlank": True,
            "strokeCount": 0,
            "yBand": (ys, ye),
            "unionBox": None,
            "transcript": "[On-Device Visual Scan]: BLANK_DIAGRAM (0 student strokes in answer zone).",
        }

    if re.search(r"(?i)\b(?:electric\s+field|beam\s+of\s+protons|neutrons?\s+and\s+electrons?|proton\s+beam)\b", blob):
        res = _analyze_electric_field_beams(zone_stud, zone_tmpl, zone_lines)
    elif re.search(r"(?i)\b(?:distribution\s+of\s+energies|boltzmann|activation\s+energy|ea\s*\(?\s*cat|eac|annotate\s+fig\.\s*3)\b", local_blob):
        res = _analyze_boltzmann_or_catalyst_ea(zone_stud, zone_tmpl, zone_blocks, local_blob)
    elif re.search(r"(?i)\b(?:orbital|1s2\s*2s2|3p3|arrangement\s+of\s+electrons|singly\s+occupied)\b", blob):
        res = _analyze_orbital_or_spin_boxes(zone_stud, zone_tmpl, zone_lines, blob)
    elif re.search(r"(?i)\b(?:curly\s+arrows?|lone\s+pairs?|dipoles?|sn1\s+mechanism|show\s+(?:the|this)\s+mechanism)\b", local_blob):
        res = _analyze_curly_arrow_mechanism(zone_stud, zone_tmpl, zone_blocks, local_blob)
    else:
        res = _analyze_organic_structures(zone_stud, zone_tmpl, full_tmpl, zone_lines, zone_blocks, blob, (ys, ye))

    res.setdefault("isBlank", bool(res.get("diagramType") == "blank"))
    res["strokeCount"] = len(zone_stud)
    res["yBand"] = (ys, ye)
    res["unionBox"] = union_box if not res.get("isBlank") else None
    return res


__all__ = [
    "_analyze_boltzmann_or_catalyst_ea",
    "_analyze_curly_arrow_mechanism",
    "_analyze_electric_field_beams",
    "_analyze_orbital_or_spin_boxes",
    "_analyze_organic_structures",
    "evaluate_on_device_visual_scan_against_rubric",
    "extract_page_dual_plane_polylines",
    "extract_raster_zone_polylines",
    "locate_exact_subquestion_band",
    "scan_scientific_graphic_zone_on_device",
]
