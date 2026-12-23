# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import csv
import io
import os
import re
import statistics
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal
from PIL import Image, ImageDraw, ImageFont, ImageOps
from .config import LOCAL_TESSDATA_DIR, TESSERACT_TIMEOUT_SECONDS
from .extraction import (
    _import_pymupdf,
    _prepare_image_for_ocr,
    tesseract_binary_path,
)
from .ocr_enhance import (
    _char_advance_weight,
    apple_vision_available,
    deskew_rgb_image,
    filter_margin_watermark_words,
    orient_and_deskew_rgb,
    orient_and_split_spread_rgb,
    rapidocr_available,
    run_on_device_ensemble_ocr,
    strip_glued_margin_stamp_text,
    strip_red_examiner_annotations_rgb,
)
from .ocr_strikethrough import band_accepts_horizontal_box, normalize_handwritten_ocr_line
from .rubric import (
    _STANDALONE_PAREN_MARK_RE,
    _is_boilerplate_line,
)


_NORM_TRANS = str.maketrans(
    {
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "×": "x",
        "−": "-",
        "—": "-",
        "–": "-",
    }
)


_METHOD_CUE_RE = re.compile(
    r"(?i)\b(?:formula|equation|substitut|method|working|gradient|slope|integral|derivative|differenti|"
    r"rearrang|apply|using|set\s+up|expression|step)\b|[=×÷*/+\-].*\d|公式|代入|推导|步骤|列式"
)


_ACCURACY_CUE_RE = re.compile(
    r"(?i)\b(?:cao|c\.a\.o\.|final\s+answer|correct\s+answer|value\s+of|answer\s*[:=]|s\.f\.|d\.p\.|unit)\b|"
    r"^(?:[-+]?\d+(?:\.\d+)?)\b|最终结果|计算结果|答案"
)


_IGCSE_ALEVEL_SIGNAL_RE = re.compile(
    r"(?i)\b(?:igcse|a[\s\-]*level|as[\s\-]*level|cambridge|cie|ucles|edexcel|aqa|ocr|"
    r"9709|9702|9701|9700|9618|9608|0580|0606|0625|0620|0610|0478|"
    r"m1|a1|b1|sc1|ft1|ao1|ao2|ao3|ao4|lor|owtte|cao|isw)\b"
)


def score_to_status_color(marks: float, max_marks: float) -> Literal["green", "yellow", "red"]:
    """Map question score fraction to semantic overlay color: green (>=75%), yellow (30%..75%), red (<30%)."""
    denom = max(float(max_marks or 0.0), 0.5)
    ratio = float(marks or 0.0) / denom
    if ratio >= 0.75:
        return "green"
    if ratio >= 0.30:
        return "yellow"
    return "red"


def _split_line_into_weighted_words(
    text: str,
    x: float,
    y: float,
    w: float,
    h: float,
) -> list[dict[str, Any]]:
    """Interpolate tight word sub-boxes inside an OCR line using per-glyph visual advance weights."""
    if not text or w <= 0.0:
        return []
    weights = [_char_advance_weight(c) for c in text]
    prefix = [0.0]
    for wt in weights:
        prefix.append(prefix[-1] + wt)
    total_w = max(prefix[-1], 1e-6)

    words: list[dict[str, Any]] = []
    for m in re.finditer(r"\S+", text):
        s_idx, e_idx = m.start(), m.end()
        frac_0 = prefix[s_idx] / total_w
        frac_1 = prefix[e_idx] / total_w
        wx = max(0.0, min(1.0, x + frac_0 * w))
        ww = max(0.004, min(1.0 - wx, (frac_1 - frac_0) * w))
        words.append(
            {
                "text": m.group(0),
                "x": round(wx, 5),
                "y": round(y, 5),
                "w": round(ww, 5),
                "h": round(h, 5),
            }
        )
    return words


def _extract_pdf_native_lines(page: Any, page_num: int) -> list[dict[str, Any]]:
    """Extract sub-point accurate word and line boxes from a digital PDF page (accounting for rotation & CropBox)."""
    fitz = _import_pymupdf()
    rect = page.rect
    rx0 = float(rect.x0)
    ry0 = float(rect.y0)
    pw = max(1.0, float(rect.width))
    ph = max(1.0, float(rect.height))
    rot_m = page.rotation_matrix
    has_rot = int(getattr(page, "rotation", 0) or 0) % 360 != 0

    try:
        raw_words = page.get_text("words") or []
    except Exception:
        return []
    if not raw_words:
        return []

    # Detect invisible searchable handwriting-OCR spans (alpha == 0, e.g. GoodNotes / Notability / PDFKit overlays)
    # when genuine visible printed spans (alpha > 0) also exist on the page, so student ink OCR is never tagged as printed stem.
    invisible_span_rects: list[tuple[float, float, float, float]] = []
    has_visible_spans = False
    try:
        td = page.get_text("dict") or {}
        for blk in td.get("blocks") or []:
            if int(blk.get("type", 0)) != 0:
                continue
            for ln_d in blk.get("lines") or []:
                for sp in ln_d.get("spans") or []:
                    stxt = str(sp.get("text") or "").strip()
                    if not stxt:
                        continue
                    sp_alpha = int(sp.get("alpha", 255) if sp.get("alpha") is not None else 255)
                    if sp_alpha > 0:
                        has_visible_spans = True
                    else:
                        sbb = sp.get("bbox")
                        if sbb and len(sbb) >= 4:
                            if has_rot:
                                sr = fitz.Rect(float(sbb[0]), float(sbb[1]), float(sbb[2]), float(sbb[3])) * rot_m
                                invisible_span_rects.append((float(sr.x0), float(sr.y0), float(sr.x1), float(sr.y1)))
                            else:
                                invisible_span_rects.append((float(sbb[0]), float(sbb[1]), float(sbb[2]), float(sbb[3])))
    except Exception:
        invisible_span_rects = []

    grouped: dict[tuple[int, int], list[tuple[float, float, float, float, str, int]]] = {}
    for entry in raw_words:
        if len(entry) < 8:
            continue
        x0, y0, x1, y1, w_str, block_no, line_no, word_no = entry[:8]
        token = str(w_str or "").strip()
        if not token:
            continue
        if has_rot:
            wr = fitz.Rect(float(x0), float(y0), float(x1), float(y1)) * rot_m
            tx0, ty0, tx1, ty1 = float(wr.x0), float(wr.y0), float(wr.x1), float(wr.y1)
        else:
            tx0, ty0, tx1, ty1 = float(x0), float(y0), float(x1), float(y1)
        if has_visible_spans and invisible_span_rects:
            wcx, wcy = 0.5 * (tx0 + tx1), 0.5 * (ty0 + ty1)
            if any((ix0 - 1.5) <= wcx <= (ix1 + 1.5) and (iy0 - 1.5) <= wcy <= (iy1 + 1.5) for ix0, iy0, ix1, iy1 in invisible_span_rects):
                continue
        grouped.setdefault((int(block_no), int(line_no)), []).append(
            (tx0, ty0, tx1, ty1, token, int(word_no))
        )

    raw_lines: list[dict[str, Any]] = []
    for (_b, _l), w_items in grouped.items():
        w_items.sort(key=lambda t: (t[0], t[5]))
        words: list[dict[str, Any]] = []
        for x0, y0, x1, y1, token, _wno in w_items:
            nx = max(0.0, min(1.0, (x0 - rx0) / pw))
            ny = max(0.0, min(1.0, (y0 - ry0) / ph))
            nw = max(0.003, min(1.0 - nx, (x1 - x0) / pw))
            nh = max(0.006, min(1.0 - ny, (y1 - y0) / ph))
            words.append(
                {
                    "text": token,
                    "x": round(nx, 5),
                    "y": round(ny, 5),
                    "w": round(nw, 5),
                    "h": round(nh, 5),
                }
            )
        if not words:
            continue
        lx = min(wd["x"] for wd in words)
        ly = min(wd["y"] for wd in words)
        lr = max(wd["x"] + wd["w"] for wd in words)
        lb = max(wd["y"] + wd["h"] for wd in words)
        line_text = " ".join(wd["text"] for wd in words)
        raw_lines.append(
            {
                "page": page_num,
                "text": line_text,
                "x": round(lx, 5),
                "y": round(ly, 5),
                "w": round(max(0.005, lr - lx), 5),
                "h": round(max(0.008, lb - ly), 5),
                "words": words,
            }
        )

    # Merge side-by-side column fragments & left-margin question gutter numbers sharing the same row
    raw_lines.sort(key=lambda ln: (ln["y"], ln["x"]))
    merged: list[dict[str, Any]] = []
    for ln in raw_lines:
        if merged:
            prev = merged[-1]
            prev_cy = prev["y"] + prev["h"] * 0.5
            cur_cy = ln["y"] + ln["h"] * 0.5
            is_margin_gutter = prev["x"] < 0.18 and len(prev["text"].strip()) <= 6
            tol = max(0.013, max(prev["h"], ln["h"]) * 0.72) if is_margin_gutter else max(0.008, min(prev["h"], ln["h"]) * 0.58)
            if abs(cur_cy - prev_cy) <= tol and ln["x"] >= prev["x"] + prev["w"] - 0.015:
                gap = ln["x"] - (prev["x"] + prev["w"])
                sep = " " if (is_margin_gutter or gap < 0.065) else " | "
                prev["text"] = f"{prev['text']}{sep}{ln['text']}".strip()
                prev["words"].extend(ln["words"])
                new_x = min(prev["x"], ln["x"])
                new_y = min(prev["y"], ln["y"])
                new_r = max(prev["x"] + prev["w"], ln["x"] + ln["w"])
                new_b = max(prev["y"] + prev["h"], ln["y"] + ln["h"])
                prev["x"] = round(new_x, 5)
                prev["y"] = round(new_y, 5)
                prev["w"] = round(new_r - new_x, 5)
                prev["h"] = round(new_b - new_y, 5)
                continue
        merged.append(ln)
    return merged


def _is_pure_blank_filler_page(lines: list[dict[str, Any]]) -> bool:
    """Return True if a booklet half-page only says 'BLANK PAGE' plus optional headers/page numbers."""
    meaningful = [
        str(ln.get("text") or "").strip()
        for ln in lines
        if str(ln.get("text") or "").strip() and not _is_boilerplate_line(str(ln.get("text") or "").strip())
    ]
    if not meaningful:
        joined_all = " ".join(str(ln.get("text") or "").lower() for ln in lines)
        return "blank page" in joined_all
    return False


def _orient_and_extract_ocr_pages(
    rgb_image: Image.Image,
    start_page_num: int,
    *,
    lock_upright: bool = False,
    strip_red_ink: bool = False,
    allow_spread_split: bool = True,
) -> list[tuple[Image.Image, list[dict[str, Any]], str]]:
    """
    Auto-orient (0°/90°/180°/270°), deskew, and if a two-page open booklet spread is detected,
    split into Left & Right full-resolution portrait pages with exact word bounding boxes.
    """
    if strip_red_ink:
        rgb_image, _ = strip_red_examiner_annotations_rgb(rgb_image)
    if apple_vision_available() or rapidocr_available():
        try:
            parts = orient_and_split_spread_rgb(
                rgb_image,
                max_side=1850,
                enable_deskew=not lock_upright,
                lock_upright=lock_upright,
                allow_spread_split=allow_spread_split,
            )
            if len(parts) == 2:
                out_pairs: list[tuple[Image.Image, list[dict[str, Any]], str]] = []
                for p_rgb, _rot, _skew, obs_list, side_tag in parts:
                    p_num = start_page_num + len(out_pairs)
                    fused_obs = run_on_device_ensemble_ocr(p_rgb, base_observations=obs_list or None, include_words=True)
                    p_lines = (
                        _cluster_vision_observations_to_lines(fused_obs, p_num)
                        if fused_obs
                        else _extract_tesseract_tsv_lines(p_rgb, p_num)
                    )
                    out_pairs.append((p_rgb, p_lines, side_tag))
                # Omit a pure 'BLANK PAGE' booklet filler half when the sibling half has real content
                non_blank = [entry for entry in out_pairs if not _is_pure_blank_filler_page(entry[1])]
                if len(non_blank) == 1:
                    only_rgb, only_lines, only_side = non_blank[0]
                    for ln in only_lines:
                        ln["page"] = start_page_num
                    return [(only_rgb, only_lines, only_side)]
                return out_pairs
            elif parts:
                upright_rgb, _rot, _skew, obs_list, side_tag = parts[0]
                fused_obs = run_on_device_ensemble_ocr(upright_rgb, base_observations=obs_list or None, include_words=True)
                lines = (
                    _cluster_vision_observations_to_lines(fused_obs, start_page_num)
                    if fused_obs
                    else _extract_tesseract_tsv_lines(upright_rgb, start_page_num)
                )
                return [(upright_rgb, lines, side_tag)]
        except Exception:
            pass

    rgb_single, lines_single = _orient_and_extract_ocr_page(rgb_image, start_page_num, lock_upright=lock_upright)
    return [(rgb_single, lines_single, "")]


def _orient_and_extract_ocr_page(
    rgb_image: Image.Image,
    page_num: int,
    *,
    lock_upright: bool = False,
) -> tuple[Image.Image, list[dict[str, Any]]]:
    """
    Auto-orient (0°/90°/180°/270°) + deskew a scanned/photo page onto clean upright RGB,
    and extract normalized line & exact word bounding boxes in the upright coordinate space.
    """
    if apple_vision_available() or rapidocr_available():
        try:
            upright_rgb, _rot, _skew, obs_list = orient_and_deskew_rgb(
                rgb_image,
                max_side=1850,
                enable_deskew=not lock_upright,
                lock_upright=lock_upright,
            )
            fused_obs = run_on_device_ensemble_ocr(upright_rgb, base_observations=obs_list or None, include_words=True)
            if fused_obs:
                return upright_rgb, _cluster_vision_observations_to_lines(fused_obs, page_num)
            return upright_rgb, _extract_tesseract_tsv_lines(upright_rgb, page_num)
        except Exception:
            pass

    # Fallback when Apple Vision is unavailable: Tesseract 4-way orientation + deskew
    base_rgb = ImageOps.exif_transpose(rgb_image).convert("RGB")
    longest = max(base_rgb.size)
    if longest > 1850:
        scale = 1850.0 / longest
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        base_rgb = base_rgb.resize((max(1, int(base_rgb.width * scale)), max(1, int(base_rgb.height * scale))), resampling)

    lines_0 = _extract_tesseract_tsv_lines(base_rgb, page_num)
    words_0 = sum(len(ln.get("words") or []) for ln in lines_0)
    best_rgb = base_rgb
    best_lines = lines_0
    best_score = words_0 * 10 + sum(len(str(ln.get("text") or "")) for ln in lines_0)

    if words_0 < 8 and not lock_upright:
        for deg in (90, 180, 270):
            cand_rgb = base_rgb.rotate(deg, expand=True)
            cand_lines = _extract_tesseract_tsv_lines(cand_rgb, page_num)
            cand_words = sum(len(ln.get("words") or []) for ln in cand_lines)
            cand_score = cand_words * 10 + sum(len(str(ln.get("text") or "")) for ln in cand_lines)
            if cand_score > best_score + 20 and cand_words >= 2:
                best_score = cand_score
                best_rgb = cand_rgb
                best_lines = cand_lines

    if not lock_upright:
        deskewed_rgb, skew_deg = deskew_rgb_image(best_rgb, max_angle=6.0)
        if abs(skew_deg) >= 0.45:
            best_rgb = deskewed_rgb
            best_lines = _extract_tesseract_tsv_lines(best_rgb, page_num)
    return best_rgb, best_lines


def _extract_image_ocr_lines(rgb_image: Image.Image, page_num: int) -> list[dict[str, Any]]:
    """Extract normalized line & word bounding boxes from an upright page image via multi-engine neural OCR or Tesseract TSV."""
    if apple_vision_available() or rapidocr_available():
        try:
            obs_list = run_on_device_ensemble_ocr(rgb_image, include_words=True)
            if obs_list:
                return _cluster_vision_observations_to_lines(obs_list, page_num)
        except Exception:
            pass

    return _extract_tesseract_tsv_lines(rgb_image, page_num)


def cluster_student_ink_band_rois(
    freehand_boxes: list[tuple[float, float, float, float]],
    *,
    pad_x: float = 0.040,
    pad_y: float = 0.030,
    merge_y_gap: float = 0.056,
) -> list[tuple[float, float, float, float]]:
    """
    Cluster normalized student freehand vector ink boxes `(x0, y0, x1, y1)` into tight horizontal
    ROI bands `(rx0, ry0, rx1, ry1)` so Dual-Plane OCR skips 70%–90% empty white page pixels
    while giving multi-line answers, superscripts, and 2-tier fractions generous breathing room.
    """
    if not freehand_boxes:
        return []
    padded: list[list[float]] = []
    for fx0, fy0, fx1, fy1 in freehand_boxes:
        if fx1 <= fx0 or fy1 <= fy0:
            continue
        rx0 = max(0.014, float(fx0) - pad_x)
        ry0 = max(0.030, float(fy0) - pad_y)
        rx1 = min(0.968, float(fx1) + pad_x)
        ry1 = min(0.970, float(fy1) + pad_y)
        if (rx1 - rx0) < 0.13:
            mid_x = 0.5 * (rx0 + rx1)
            rx0 = max(0.014, mid_x - 0.068)
            rx1 = min(0.968, mid_x + 0.068)
        if (ry1 - ry0) < 0.052:
            mid_y = 0.5 * (ry0 + ry1)
            ry0 = max(0.030, mid_y - 0.028)
            ry1 = min(0.970, mid_y + 0.028)
        padded.append([rx0, ry0, rx1, ry1])
    if not padded:
        return []
    padded.sort(key=lambda b: (b[1], b[0]))
    merged: list[list[float]] = [padded[0]]
    for bx0, by0, bx1, by1 in padded[1:]:
        cur = merged[-1]
        if by0 <= cur[3] + merge_y_gap:
            cur[0] = min(cur[0], bx0)
            cur[1] = min(cur[1], by0)
            cur[2] = max(cur[2], bx1)
            cur[3] = max(cur[3], by1)
        else:
            merged.append([bx0, by0, bx1, by1])
    return [(round(b[0], 5), round(b[1], 5), round(b[2], 5), round(b[3], 5)) for b in merged]


def _extract_ink_plane_ocr_lines_via_rois(
    ink_only_rgb: Image.Image,
    body_freehand: list[tuple[float, float, float, float]],
    page_num: int,
) -> list[dict[str, Any]]:
    """
    Crop `ink_only_rgb` strictly to clustered student-ink horizontal bands, run single-pass upright
    neural OCR at native 190-DPI resolution (zero redundant upscaling or tiling over empty white paper),
    and remap all observation & word coordinates back into `[0..1]` full-page normalized space.
    """
    rois = cluster_student_ink_band_rois(body_freehand)
    if not rois:
        return []
    total_area = sum(max(0.0, (rx1 - rx0) * (ry1 - ry0)) for rx0, ry0, rx1, ry1 in rois)
    if total_area >= 0.72 or not (apple_vision_available() or rapidocr_available()):
        return _extract_image_ocr_lines(ink_only_rgb, page_num)

    W, H = ink_only_rgb.size
    if min(W, H) < 120:
        return _extract_image_ocr_lines(ink_only_rgb, page_num)

    remapped_obs: list[dict[str, Any]] = []
    for rx0, ry0, rx1, ry1 in rois:
        px0 = max(0, min(W - 2, int(round(rx0 * W))))
        py0 = max(0, min(H - 2, int(round(ry0 * H))))
        px1 = max(px0 + 1, min(W, int(round(rx1 * W))))
        py1 = max(py0 + 1, min(H, int(round(ry1 * H))))
        if (px1 - px0) < 36 or (py1 - py0) < 28:
            continue
        crop_rgb = ink_only_rgb.crop((px0, py0, px1, py1))
        off_x = px0 / float(W)
        off_y = py0 / float(H)
        span_x = (px1 - px0) / float(W)
        span_y = (py1 - py0) / float(H)
        try:
            band_obs = run_on_device_ensemble_ocr(
                crop_rgb,
                include_words=True,
                enable_tiling=False,
                upscale_small=True,
            )
        except Exception:
            band_obs = []
        for ob in band_obs:
            nx = max(0.0, min(1.0, off_x + float(ob.get("x", 0.0)) * span_x))
            ntop = max(0.0, min(1.0, off_y + float(ob.get("top", 0.0)) * span_y))
            nw = max(0.004, min(1.0 - nx, float(ob.get("w", 0.02)) * span_x))
            nh = max(0.006, min(1.0 - ntop, float(ob.get("h", 0.015)) * span_y))
            new_ob = dict(ob)
            new_ob["x"] = round(nx, 5)
            new_ob["top"] = round(ntop, 5)
            new_ob["w"] = round(nw, 5)
            new_ob["h"] = round(nh, 5)
            raw_words = ob.get("words")
            if isinstance(raw_words, list) and raw_words:
                mapped_w: list[dict[str, Any]] = []
                for wd in raw_words:
                    wx = max(0.0, min(1.0, off_x + float(wd.get("x", 0.0)) * span_x))
                    wy = max(0.0, min(1.0, off_y + float(wd.get("y", 0.0)) * span_y))
                    ww = max(0.003, min(1.0 - wx, float(wd.get("w", 0.01)) * span_x))
                    wh = max(0.005, min(1.0 - wy, float(wd.get("h", 0.015)) * span_y))
                    mapped_w.append(
                        {
                            "text": str(wd.get("text") or ""),
                            "x": round(wx, 5),
                            "y": round(wy, 5),
                            "w": round(ww, 5),
                            "h": round(wh, 5),
                        }
                    )
                new_ob["words"] = mapped_w
            remapped_obs.append(new_ob)

    if not remapped_obs:
        return []
    return _cluster_vision_observations_to_lines(remapped_obs, page_num)


def _cluster_vision_observations_to_lines(obs_list: list[dict[str, Any]], page_num: int) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for obs in obs_list:
        raw_txt = str(obs.get("text") or "").strip()
        txt = strip_glued_margin_stamp_text(raw_txt)
        if not txt:
            continue
        obs_conf = float(obs.get("confidence", 0.0) or 0.0)
        # Drop low-confidence stray micro-noise artifacts (e.g. 'a) fu)', stray ticks, or CJK mojibake on axes)
        if 0.0 < obs_conf < 58.0 and len(txt) <= 6 and not re.search(r"[0-9=+\-*/]", txt) and not re.match(r"^\(?[a-hivx]{1,3}\)?$", txt, re.I):
            continue
        x = max(0.0, min(1.0, float(obs.get("x", 0.0))))
        y = max(0.0, min(1.0, float(obs.get("top", 0.0))))
        w = max(0.005, min(1.0 - x, float(obs.get("w", 0.0))))
        h = max(0.008, min(1.0 - y, float(obs.get("h", 0.016))))
        # Drop pure vertical margin stamp observations at the far right border while preserving
        # mark badges ([1], (2)), worksheet banner totals ('10 分 marks'), and horizontal student math.
        if x >= 0.795:
            is_mark_badge_or_total = bool(
                re.search(
                    r"(?i)(?:^[\(\[]?[0-9EI]{1,2}[\)\]]?$|(?:\b\d{1,3}\s*(?:[S分]\s*)?mar[a-z]{1,4}s?\b|\b\d{1,2}\s*分|\btotal\b.*\d))",
                    txt,
                )
            )
            is_horizontal_right_math = bool(
                x < 0.905
                and w >= h * 1.15
                and re.search(r"[0-9=+\-*/()xy]", txt)
                and "do not write" not in txt.lower()
                and not re.fullmatch(r"(?i)(?:do|not|write|in|this|area|v3hv|sihl|ni|3lium|lon|og|\|)+", txt.strip())
            )
            if not (is_mark_badge_or_total or is_horizontal_right_math):
                continue
        native_words = obs.get("words")
        if isinstance(native_words, list) and native_words:
            words = filter_margin_watermark_words(
                [
                    {
                        "text": str(wd.get("text") or ""),
                        "x": round(max(0.0, min(1.0, float(wd.get("x", x)))), 5),
                        "y": round(max(0.0, min(1.0, float(wd.get("y", y)))), 5),
                        "w": round(max(0.003, min(1.0, float(wd.get("w", 0.01)))), 5),
                        "h": round(max(0.006, min(1.0, float(wd.get("h", h)))), 5),
                    }
                    for wd in native_words
                    if str(wd.get("text") or "").strip()
                ]
            )
            if words:
                x = min(wd["x"] for wd in words)
                y = min(wd["y"] for wd in words)
                w = max(0.005, max(wd["x"] + wd["w"] for wd in words) - x)
                h = max(0.008, max(wd["y"] + wd["h"] for wd in words) - y)
                if len(txt) != len(raw_txt):
                    txt = " ".join(wd["text"] for wd in words).strip() or txt
            else:
                words = _split_line_into_weighted_words(txt, x, y, w, h)
        else:
            words = _split_line_into_weighted_words(txt, x, y, w, h)
        cleaned.append(
            {
                "text": txt,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "cy": y + h * 0.5,
                "right": x + w,
                "words": words,
                "confidence": float(obs.get("confidence", 0.0) or 0.0),
                "ocrSourceLayer": str(obs.get("ocrSourceLayer") or obs.get("source") or "full_page_ocr"),
                "isCrossedOut": bool(obs.get("isCrossedOut")),
                "altText": str(obs.get("altText") or ""),
                "altCandidates": list(obs.get("altCandidates") or []),
            }
        )
    if not cleaned:
        return []

    heights = [c["h"] for c in cleaned]
    median_h = statistics.median(heights) if heights else 0.018
    y_tol = min(0.022, max(0.010, median_h * 0.48))
    cleaned.sort(key=lambda c: (c["y"], c["x"]))

    bands: list[list[dict[str, Any]]] = []
    for box in cleaned:
        placed = False
        for band in bands:
            if band_accepts_horizontal_box(box, band, y_tol):
                band.append(box)
                placed = True
                break
        if not placed:
            bands.append([box])

    bands.sort(key=lambda b: min(item["y"] for item in b))
    lines: list[dict[str, Any]] = []
    for raw_band in bands:
        raw_band.sort(key=lambda item: item["x"])
        # Split horizontal bands across independent two-column student workspaces or right-column sub-question headers ('b)')
        sub_bands: list[list[dict[str, Any]]] = [[raw_band[0]]]
        for item in raw_band[1:]:
            prev_item = sub_bands[-1][-1]
            gap = item["x"] - prev_item["right"]
            item_txt = str(item["text"]).strip()
            starts_right_subq = bool(
                item["x"] >= 0.40
                and gap >= 0.028
                and re.match(
                    r"^\s*(?:\([a-hivx1-9]{1,4}\)|[a-h]\s*[):]|(?:q(?:uestion)?|problem|prob|exercise|task)\.?\s*[1-9]|[1-9][0-9]?\s*[.):、．])\s*\S",
                    item_txt,
                    re.IGNORECASE,
                )
            )
            is_right_mark_badge = bool(item["x"] >= 0.68 and _STANDALONE_PAREN_MARK_RE.match(item_txt))
            is_footer_split = bool(
                item["y"] >= 0.93
                and gap >= 0.015
                and (
                    (re.search(r"(?:20\d{5,}|[A-Z0-9]{4}-[A-Z0-9]{4,})", str(prev_item.get("text") or "")) and any(c.isdigit() or c in "=<>+-" for c in item_txt))
                    or (prev_item["x"] <= 0.28 and item["x"] >= 0.38 and re.search(r"20\d{5,}", str(prev_item.get("text") or "")))
                )
            )
            is_two_col_workspace_split = bool(
                item["y"] >= 0.12
                and gap >= 0.085
                and prev_item["right"] <= 0.50
                and item["x"] >= 0.46
                and not is_right_mark_badge
            )
            if starts_right_subq or is_two_col_workspace_split or is_footer_split:
                sub_bands.append([item])
            else:
                sub_bands[-1].append(item)

        for band in sub_bands:
            bx = min(item["x"] for item in band)
            by = min(item["y"] for item in band)
            br = max(item["right"] for item in band)
            bb = max(item["y"] + item["h"] for item in band)
            parts: list[str] = []
            merged_words: list[dict[str, Any]] = []
            confs: list[float] = []
            sources: set[str] = set()
            for idx, item in enumerate(band):
                if idx > 0:
                    prev_item = band[idx - 1]
                    gap = item["x"] - prev_item["right"]
                    is_left_q_gutter = (
                        idx == 1
                        and prev_item["x"] < 0.24
                        and len(str(prev_item["text"]).strip()) <= 6
                        and gap < 0.16
                    )
                    parts.append(" " if is_left_q_gutter else (" | " if gap >= 0.065 else " "))
                parts.append(item["text"])
                merged_words.extend(item["words"])
                if item.get("confidence", 0.0) > 0:
                    confs.append(float(item["confidence"]))
                if item.get("ocrSourceLayer"):
                    sources.add(str(item["ocrSourceLayer"]))
            src_layer = "handwriting_math_layer" if "handwriting_math_layer" in sources else next(iter(sources), "full_page_ocr")
            line_text = normalize_handwritten_ocr_line("".join(parts).strip())
            alt_texts = [str(it.get("altText") or "").strip() for it in band if str(it.get("altText") or "").strip()]
            alt_cands = [cand_pair for it in band for cand_pair in (it.get("altCandidates") or [])]
            ln_entry: dict[str, Any] = {
                "page": page_num,
                "text": line_text,
                "x": round(bx, 5),
                "y": round(by, 5),
                "w": round(max(0.005, br - bx), 5),
                "h": round(max(0.008, bb - by), 5),
                "words": merged_words,
                "confidence": round(sum(confs) / len(confs), 2) if confs else 0.0,
                "ocrSourceLayer": src_layer,
            }
            if alt_texts:
                ln_entry["altText"] = " ".join(alt_texts)
            if alt_cands:
                ln_entry["altCandidates"] = alt_cands
            lines.append(ln_entry)
    return lines


def _extract_tesseract_tsv_lines(rgb_image: Image.Image, page_num: int) -> list[dict[str, Any]]:
    binary = tesseract_binary_path()
    if not binary:
        return []
    prepared = _prepare_image_for_ocr(rgb_image)
    img_w = max(1.0, float(prepared.width))
    img_h = max(1.0, float(prepared.height))

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        prepared.save(tmp_path, format="PNG")
        cmd = [binary, str(tmp_path), "stdout", "-l", "eng", "--psm", "6", "tsv"]
        env = os.environ.copy()
        if LOCAL_TESSDATA_DIR is not None:
            env["TESSDATA_PREFIX"] = str(LOCAL_TESSDATA_DIR)
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=TESSERACT_TIMEOUT_SECONDS, env=env)
        if proc.returncode != 0 or not proc.stdout:
            return []
        reader = csv.DictReader(io.StringIO(proc.stdout), delimiter="\t")
        grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for row in reader:
            txt = str(row.get("text") or "").strip()
            if not txt:
                continue
            try:
                conf = float(row.get("conf") or -1)
            except ValueError:
                conf = -1.0
            if conf < 0:
                continue
            try:
                lx = max(0.0, min(1.0, float(row.get("left") or 0) / img_w))
                ly = max(0.0, min(1.0, float(row.get("top") or 0) / img_h))
                lw = max(0.004, min(1.0 - lx, float(row.get("width") or 4) / img_w))
                lh = max(0.008, min(1.0 - ly, float(row.get("height") or 10) / img_h))
            except ValueError:
                continue
            key = (str(row.get("block_num")), str(row.get("par_num")), str(row.get("line_num")))
            grouped.setdefault(key, []).append({"text": txt, "x": round(lx, 5), "y": round(ly, 5), "w": round(lw, 5), "h": round(lh, 5)})

        lines: list[dict[str, Any]] = []
        for words in grouped.values():
            words.sort(key=lambda wd: wd["x"])
            bx = min(wd["x"] for wd in words)
            by = min(wd["y"] for wd in words)
            br = max(wd["x"] + wd["w"] for wd in words)
            bb = max(wd["y"] + wd["h"] for wd in words)
            lines.append(
                {
                    "page": page_num,
                    "text": " ".join(wd["text"] for wd in words),
                    "x": round(bx, 5),
                    "y": round(by, 5),
                    "w": round(max(0.005, br - bx), 5),
                    "h": round(max(0.008, bb - by), 5),
                    "words": words,
                }
            )
        lines.sort(key=lambda ln: (ln["y"], ln["x"]))
        return lines
    except Exception:
        return []
    finally:
        tmp_path.unlink(missing_ok=True)


def _load_script_font(size: int, mono: bool = False) -> Any:
    candidates = (
        (
            "/System/Library/Fonts/Menlo.ttc",
            "/System/Library/Fonts/Monaco.ttf",
            "/Library/Fonts/Arial Unicode.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/ubuntu/UbuntuMono-R.ttf",
            "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
        )
        if mono
        else (
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/HelveticaNeue.ttc",
            "/System/Library/Fonts/Supplemental/Georgia.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        )
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    if hasattr(ImageFont, "load_default"):
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()
    return None


def _measure_text_px(draw: ImageDraw.ImageDraw, text: str, font: Any) -> float:
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(max(1, bbox[2] - bbox[0]))


def _render_text_document_to_spatial_pages(
    raw_text: str,
    *,
    file_name: str,
    start_global_page: int,
    max_pages: int = 12,
) -> list[dict[str, Any]]:
    """Typeset .txt/.md/.tex/.docx student answers onto crisp A4 exam-sheet images with exact word coordinates."""
    page_w, page_h = 960, 1356
    margin_left = 88
    margin_right = 64
    top_start = 104
    bottom_limit = page_h - 84
    usable_w = page_w - margin_left - margin_right

    body_font = _load_script_font(21, mono=False)
    head_font = _load_script_font(24, mono=False)
    meta_font = _load_script_font(15, mono=True)
    code_font = _load_script_font(19, mono=True)

    dummy_img = Image.new("RGB", (32, 32), (255, 255, 255))
    dummy_draw = ImageDraw.Draw(dummy_img)

    # Wrap raw lines into visual lines preserving tokens
    wrapped_rows: list[tuple[list[str], str]] = []  # (tokens, style)
    in_code_fence = False
    for raw_line in (raw_text or "").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            continue
        if not stripped:
            wrapped_rows.append(([], "blank"))
            continue

        style = "code" if in_code_fence else ("heading" if stripped.startswith("#") else "body")
        display_line = re.sub(r"^#{1,6}\s+", "", stripped) if style == "heading" else raw_line.rstrip()
        if style != "code":
            display_line = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", display_line)
        active_font = code_font if style == "code" else (head_font if style == "heading" else body_font)

        # Tokenize preserving CJK chunks if no spaces
        raw_tokens = display_line.split()
        if len(raw_tokens) == 1 and len(display_line) > 26 and re.search(r"[\u4e00-\u9fff]", display_line):
            raw_tokens = [display_line[i : i + 2] for i in range(0, len(display_line), 2)]

        cur_tokens: list[str] = []
        for tok in raw_tokens:
            trial = " ".join([*cur_tokens, tok]) if not re.search(r"[\u4e00-\u9fff]", tok) else "".join([*cur_tokens, tok])
            if cur_tokens and _measure_text_px(dummy_draw, trial, active_font) > usable_w:
                wrapped_rows.append((cur_tokens, style))
                cur_tokens = [tok]
            else:
                cur_tokens.append(tok)
        if cur_tokens:
            wrapped_rows.append((cur_tokens, style))

    if not wrapped_rows:
        wrapped_rows = [(["(Empty student script)"], "body")]

    pages_out: list[dict[str, Any]] = []
    row_cursor = 0
    local_page = 0

    while row_cursor < len(wrapped_rows) and len(pages_out) < max_pages:
        local_page += 1
        global_page = start_global_page + local_page - 1
        canvas = Image.new("RGB", (page_w, page_h), (252, 252, 250))
        draw = ImageDraw.Draw(canvas)

        # Subtle exam script header & left red-grey margin rule
        draw.line([(0, 68), (page_w, 68)], fill=(224, 224, 222), width=1)
        draw.line([(68, 68), (68, page_h - 54)], fill=(232, 226, 226), width=1)
        draw.text((88, 32), f"{file_name}  ·  Page {local_page}", fill=(130, 130, 130), font=meta_font)

        # Faint ruled notebook lines for authentic script readability
        for ry in range(top_start + 30, bottom_limit + 10, 38):
            draw.line([(72, ry), (page_w - 48, ry)], fill=(242, 242, 240), width=1)

        y_px = float(top_start)
        page_lines: list[dict[str, Any]] = []

        while row_cursor < len(wrapped_rows):
            tokens, style = wrapped_rows[row_cursor]
            if style == "blank":
                y_px += 18.0
                row_cursor += 1
                if y_px > bottom_limit - 30:
                    break
                continue

            active_font = code_font if style == "code" else (head_font if style == "heading" else body_font)
            line_h_px = 34.0 if style == "heading" else 28.0
            step_px = 40.0 if style == "heading" else 38.0
            if y_px + line_h_px > bottom_limit and page_lines:
                break

            is_cjk_join = all(bool(re.search(r"[\u4e00-\u9fff]", t)) for t in tokens)
            sep_str = "" if is_cjk_join else " "
            space_w = _measure_text_px(dummy_draw, sep_str, active_font) if sep_str else 0.0

            cur_x = float(margin_left + (14 if style == "code" else 0))
            word_boxes: list[dict[str, Any]] = []
            for idx, tok in enumerate(tokens):
                if idx > 0:
                    cur_x += space_w
                tok_w = max(6.0, _measure_text_px(draw, tok, active_font))
                ink = (12, 12, 12) if style != "code" else (38, 38, 38)
                draw.text((cur_x, y_px), tok, fill=ink, font=active_font)
                word_boxes.append(
                    {
                        "text": tok,
                        "x": round(max(0.0, min(1.0, cur_x / page_w)), 5),
                        "y": round(max(0.0, min(1.0, y_px / page_h)), 5),
                        "w": round(max(0.004, min(1.0, tok_w / page_w)), 5),
                        "h": round(max(0.008, min(1.0, line_h_px / page_h)), 5),
                    }
                )
                cur_x += tok_w

            if word_boxes:
                lx = min(wd["x"] for wd in word_boxes)
                ly = min(wd["y"] for wd in word_boxes)
                lr = max(wd["x"] + wd["w"] for wd in word_boxes)
                lb = max(wd["y"] + wd["h"] for wd in word_boxes)
                page_lines.append(
                    {
                        "page": global_page,
                        "text": sep_str.join(tokens),
                        "x": round(lx, 5),
                        "y": round(ly, 5),
                        "w": round(max(0.005, lr - lx), 5),
                        "h": round(max(0.008, lb - ly), 5),
                        "words": word_boxes,
                    }
                )

            y_px += step_px
            row_cursor += 1

        pages_out.append(
            {
                "pageNumber": global_page,
                "sourcePage": local_page,
                "fileName": file_name,
                "rgbImage": canvas,
                "width": page_w,
                "height": page_h,
                "lines": page_lines,
            }
        )
    return pages_out
