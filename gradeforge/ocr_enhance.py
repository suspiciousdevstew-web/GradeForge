# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import os
import re
import statistics
import time
from functools import lru_cache
from typing import Any, Optional

from PIL import Image, ImageFilter, ImageOps

from .ocr_apple_vision import (
    _ACTIVE_OCR_VOCAB,
    _CGPoint,
    _CGRect,
    _MacVisionRuntime,
    _NSRange,
    _vision_runtime,
    apple_vision_available,
    get_active_ocr_vocabulary,
    set_active_ocr_vocabulary,
)
from .ocr_strikethrough import (
    _CJK_NEUTRAL_GENERIC_TERMS,
    _CLEAN_LEFT_SUBQ_HEAD_RE,
    _remapped_words,
    _vocab_expects_cjk,
    _vocab_expects_japanese,
    band_accepts_horizontal_box,
    box_overlaps_strikethrough,
    crop_upscaled_compound_fraction_png,
    detect_2d_compound_fraction_rois,
    detect_strikethrough_slash_zones,
    encode_vision_image_bytes,
    filter_margin_watermark_words,
    is_opaque_scribble_blob,
    mask_crossed_out_boxes_for_vlm_png,
    normalize_handwritten_ocr_line,
    normalize_illumination_and_faint_ink_rgb,
    observation_has_authentic_chinese,
    recognize_vision_bytes_with_cjk_fallback,
    sanitize_bogus_kana_in_math_ocr,
    strip_glued_margin_stamp_text,
)


@lru_cache(maxsize=1)
def _configure_smooth_cpu_threads() -> tuple[int, int]:
    """Bound OpenCV & ONNX Runtime worker pools to half of logical cores so CPU runs fast and UI stays smooth."""
    logical = os.cpu_count() or 4
    intra = min(4, max(2, logical // 2))
    try:
        import cv2

        cv2.setNumThreads(2)
    except Exception:
        pass
    return intra, 1


def yield_cpu_slice() -> None:
    """Cooperatively yield the GIL and OS scheduler slice between heavy OCR operations."""
    time.sleep(0)


def extract_domain_ocr_vocabulary(*texts: str, limit: int = 220) -> list[str]:
    """
    Extract technical keywords, acronyms, and 2-word domain phrases from mark schemes
    and question papers to bias Apple Vision / ensemble OCR toward authentic subject terminology.
    """
    combined = "\n".join(t for t in texts if t)
    if not combined.strip():
        return []

    stop = {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has",
        "must", "should", "answer", "mark", "marks", "scheme", "question", "allow", "accept",
        "award", "point", "points", "correct", "method", "working", "because", "therefore",
        "where", "when", "what", "which", "will", "can", "not", "one", "two", "three", "four",
        "each", "max", "notes", "page", "paper", "total", "give", "state", "describe", "explain",
        "calculate", "complete", "draw", "write", "identify", "using", "into", "than", "then",
    }
    scored: dict[str, int] = {}

    # 1. Domain technical words (>= 4 letters) & uppercase acronyms (SQL, LAN, WAN, HTML, HDMI, ATP, DNA)
    for tok in re.findall(r"\b(?:[A-Z]{2,8}|[A-Za-z][A-Za-z\-']{3,24})\b", combined):
        low = tok.lower()
        if low in stop:
            continue
        scored[tok] = scored.get(tok, 0) + (3 if tok.isupper() else 1)

    # 2. High-signal two-word domain collocations ('Data dictionary', 'Referential integrity', 'Integrating factor')
    clean_words = re.findall(r"\b[A-Za-z][A-Za-z\-]{2,20}\b", combined)
    for i in range(len(clean_words) - 1):
        w1, w2 = clean_words[i], clean_words[i + 1]
        if w1.lower() in stop or w2.lower() in stop:
            continue
        phrase = f"{w1} {w2}"
        scored[phrase] = scored.get(phrase, 0) + 2

    # 3. CJK domain terminology (2-6 contiguous Hanzi chars) for Chinese exam rubrics
    for cjk_term in re.findall(r"[\u4e00-\u9fff]{2,6}", combined):
        if cjk_term in _CJK_NEUTRAL_GENERIC_TERMS:
            continue
        scored[cjk_term] = scored.get(cjk_term, 0) + 3

    ranked = sorted(scored.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    out: list[str] = []
    seen_low: set[str] = set()
    for term, _sc in ranked:
        tl = term.lower()
        if tl in seen_low:
            continue
        seen_low.add(tl)
        out.append(term)
        if len(out) >= limit:
            break
    return out


def _char_advance_weight(ch: str) -> float:
    code = ord(ch)
    if 0x2E80 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF:
        return 1.85
    if ch in "iIl1.,:;'!|()[]{}":
        return 0.52
    if ch.isspace():
        return 0.58
    if ch in "MW@#%&+=−×÷" or ch.isupper():
        return 1.16
    return 1.0


def _weighted_word_boxes_for_line(
    text: str,
    x: float,
    top: float,
    w: float,
    h: float,
) -> list[dict[str, Any]]:
    """Interpolate word bounding boxes inside a normalized OCR line box."""
    if not text or w <= 0.0:
        return []
    weights = [_char_advance_weight(c) for c in text]
    prefix = [0.0]
    for wt in weights:
        prefix.append(prefix[-1] + wt)
    total_w = max(prefix[-1], 1e-6)
    words: list[dict[str, Any]] = []
    for m in re.finditer(r"\S+", text):
        f0 = prefix[m.start()] / total_w
        f1 = prefix[m.end()] / total_w
        wx = max(0.0, min(1.0, x + f0 * w))
        ww = max(0.004, min(1.0 - wx, (f1 - f0) * w))
        words.append(
            {
                "text": m.group(0),
                "x": round(wx, 5),
                "y": round(top, 5),
                "w": round(ww, 5),
                "h": round(h, 5),
            }
        )
    return words


_BILINEAR = getattr(getattr(Image, "Resampling", Image), "BILINEAR", Image.BILINEAR)
_BICUBIC = getattr(getattr(Image, "Resampling", Image), "BICUBIC", Image.BICUBIC)
_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS", _BICUBIC)


def estimate_skew_angle(image: Image.Image, *, max_angle: float = 6.0) -> float:
    """Estimate small rotational tilt (-max_angle..+max_angle) via fast downsampled coarse-to-fine projection variance."""
    _configure_smooth_cpu_threads()
    gray = image if image.mode == "L" else ImageOps.grayscale(image)
    width, height = gray.size
    if min(width, height) < 80:
        return 0.0

    try:
        import numpy as np
    except Exception:
        return 0.0

    scale = min(1.0, 520.0 / max(width, height))
    small = gray if scale >= 0.99 else gray.resize((max(1, int(width * scale)), max(1, int(height * scale))), _BILINEAR)
    arr = np.asarray(small, dtype=np.float32)
    cv2_mod: Any = None
    try:
        import cv2 as _cv2

        cv2_mod = _cv2
    except Exception:
        cv2_mod = None
    if cv2_mod is not None:
        local_bg = cv2_mod.GaussianBlur(arr, (0, 0), sigmaX=14.0, sigmaY=14.0)
    else:
        local_bg = np.asarray(small.filter(ImageFilter.GaussianBlur(radius=12)), dtype=np.float32)
    diff = local_bg - arr
    thr = max(11.0, float(np.std(diff)) * 0.85)
    ink = (diff > thr).astype(np.uint8) * 255
    if int(np.count_nonzero(ink)) < 32:
        return 0.0

    sh, sw = ink.shape[:2]
    center = (sw * 0.5, sh * 0.5)

    ink_img = Image.fromarray(ink, mode="L") if cv2_mod is None else None
    score_cache: dict[float, float] = {}

    def _score(angle: float) -> float:
        key = round(float(angle), 2)
        if key in score_cache:
            return score_cache[key]
        if key == 0.0:
            row_sums = ink.astype(np.float32).sum(axis=1)
        elif cv2_mod is not None:
            mat = cv2_mod.getRotationMatrix2D(center, key, 1.0)
            rot = cv2_mod.warpAffine(ink, mat, (sw, sh), flags=cv2_mod.INTER_LINEAR, borderValue=0)
            row_sums = rot.astype(np.float32).sum(axis=1)
        else:
            rotated = ink_img.rotate(key, resample=_BILINEAR, expand=False, fillcolor=0)  # type: ignore[union-attr]
            row_sums = np.asarray(rotated, dtype=np.float32).sum(axis=1)
        val = float(np.var(row_sums))
        score_cache[key] = val
        return val

    lim = int(max_angle)
    coarse_angles = [float(a) for a in range(-lim, lim + 1)]
    best_angle = max(coarse_angles, key=_score)
    mid_angles = [round(best_angle + d, 2) for d in (-0.5, 0.0, 0.5) if abs(best_angle + d) <= max_angle]
    best_angle = max(mid_angles or [best_angle], key=_score)
    fine_angles = [round(best_angle + d, 2) for d in (-0.25, 0.0, 0.25) if abs(best_angle + d) <= max_angle]
    best_angle = max(fine_angles or [best_angle], key=_score)
    if abs(best_angle) < 0.40:
        return 0.0
    return float(best_angle)


def deskew_grayscale_image(image: Image.Image, *, max_angle: float = 6.0) -> tuple[Image.Image, float]:
    """Estimate small rotational tilt (-max_angle..+max_angle) via horizontal projection variance and deskew."""
    gray = image if image.mode == "L" else ImageOps.grayscale(image)
    best_angle = estimate_skew_angle(gray, max_angle=max_angle)
    if abs(best_angle) < 0.40:
        return gray, 0.0
    corrected = gray.rotate(best_angle, resample=_BICUBIC, expand=True, fillcolor=255)
    return corrected, float(best_angle)


def deskew_rgb_image(image: Image.Image, *, max_angle: float = 6.0) -> tuple[Image.Image, float]:
    """Deskew an RGB page image onto clean white paper so rendered image & OCR boxes align 1:1."""
    rgb = image.convert("RGB") if image.mode != "RGB" else image
    best_angle = estimate_skew_angle(rgb, max_angle=max_angle)
    if abs(best_angle) < 0.45:
        return rgb, 0.0
    corrected = rgb.rotate(best_angle, resample=_BICUBIC, expand=True, fillcolor=(255, 255, 255))
    return corrected, float(best_angle)


def suppress_ruled_lines(gray_np: Any) -> Any:
    """Attenuate faint horizontal notebook rules while preserving intersecting handwriting strokes."""
    try:
        import numpy as np

        arr = np.asarray(gray_np, dtype=np.float32)
        h, w = arr.shape
        if h < 40 or w < 80:
            return gray_np

        out = arr.copy()
        white_ref = max(175.0, float(np.percentile(arr, 90)))
        dark_mask = arr < (white_ref - 14.0)
        row_density = dark_mask.mean(axis=1)
        candidate_rows = np.where(row_density >= 0.55)[0]
        if candidate_rows.size == 0:
            return out

        for y in candidate_rows:
            if y < 2 or y >= h - 2:
                continue
            above = arr[y - 2]
            below = arr[y + 2]
            rule_only = dark_mask[y] & (above >= white_ref - 14.0) & (below >= white_ref - 14.0)
            if rule_only.any():
                out[y, rule_only] = np.maximum(out[y, rule_only], (above[rule_only] + below[rule_only]) * 0.5)
        return np.clip(out, 0.0, 255.0)
    except Exception:
        return gray_np


def estimate_ink_ratio(image: Image.Image) -> float:
    """Estimate fraction of pixels containing ink/dark markings relative to paper background."""
    try:
        import numpy as np

        gray = image if image.mode == "L" else ImageOps.grayscale(image)
        small = gray.resize((min(320, gray.width), min(320, gray.height)), _BICUBIC)
        arr = np.asarray(small, dtype=np.float32)
        paper = max(120.0, float(np.percentile(arr, 90)))
        return float((arr < (paper - 28.0)).mean())
    except Exception:
        return 0.05


def estimate_writing_zone_ink_ratio(image: Image.Image) -> float:
    """
    Estimate ink density inside the central writing area (excluding page headers, footers, and
    left/right 'DO NOT WRITE IN THIS AREA' margin strips) after suppressing horizontal ruled lines.
    Returns ~0.0 on blank ruled 'Question N continued' pages and >0.00015 when handwriting is present.
    """
    try:
        import numpy as np

        gray = image if image.mode == "L" else ImageOps.grayscale(image)
        w, h = gray.size
        if min(w, h) < 60:
            return estimate_ink_ratio(gray)
        crop = gray.crop((int(w * 0.10), int(h * 0.085), int(w * 0.90), int(h * 0.86)))
        target_w = min(480, max(120, crop.width))
        target_h = min(640, max(120, crop.height))
        small = crop.resize((target_w, target_h), _BICUBIC)
        arr = suppress_ruled_lines(np.asarray(small, dtype=np.float32))
        paper = max(155.0, float(np.percentile(arr, 90)))
        return float((arr < (paper - 26.0)).mean())
    except Exception:
        return 0.01


def detect_red_examiner_ink_ratio(image: Image.Image) -> float:
    """Estimate fraction of high-chroma red examiner pen pixels (ticks, circles, '-1', '66') on an RGB page."""
    try:
        import numpy as np

        rgb = image.convert("RGB") if image.mode != "RGB" else image
        small = rgb.resize((min(480, max(64, rgb.width)), min(640, max(64, rgb.height))), _BICUBIC)
        arr = np.asarray(small, dtype=np.int16)
        r = arr[:, :, 0]
        gb_max = np.maximum(arr[:, :, 1], arr[:, :, 2])
        red_mask = (r >= 115) & ((r - gb_max) >= 52) & (r * 10 >= gb_max * 13)
        return float(red_mask.mean())
    except Exception:
        return 0.0


def strip_red_examiner_annotations_rgb(image: Image.Image) -> tuple[Image.Image, bool]:
    """
    Mask high-saturation red examiner pen ink (ticks, crosses, circled terms, marginal '-1'/'-2'/'66')
    to clean paper background while preserving black/grey/blue student handwriting and printed stems.
    Returns `(cleaned_rgb, masked_any_red_ink)`.
    """
    rgb = image.convert("RGB") if image.mode != "RGB" else image
    try:
        import numpy as np

        arr = np.asarray(rgb, dtype=np.uint8).copy()
        r = arr[:, :, 0].astype(np.int16)
        g = arr[:, :, 1].astype(np.int16)
        b = arr[:, :, 2].astype(np.int16)
        gb_max = np.maximum(g, b)
        red_mask = (r >= 110) & ((r - gb_max) >= 48) & (r * 10 >= gb_max * 13)
        if float(red_mask.mean()) < 0.00020:
            return rgb, False
        try:
            import cv2

            dilated = cv2.dilate(red_mask.astype(np.uint8) * 255, np.ones((3, 3), dtype=np.uint8), iterations=1) > 0
            dark_student_ink = (gb_max < 75) & (r < 125)
            erase_mask = dilated & (~dark_student_ink)
        except Exception:
            erase_mask = red_mask
        gray_bg = int(np.percentile(arr[:, :, 1], 90))
        paper_val = max(242, min(255, gray_bg))
        arr[erase_mask] = (paper_val, paper_val, paper_val)
        return Image.fromarray(arr, mode="RGB"), True
    except Exception:
        return rgb, False


def prepare_rgb_for_vision(image: Image.Image, *, max_side: int = 1800) -> Image.Image:
    """Produce a clean, EXIF-corrected contrast-balanced RGB image for neural Vision OCR & multimodal AI."""
    im = ImageOps.exif_transpose(image)
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, rgba).convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")

    longest = max(im.size)
    if longest > max_side:
        scale = max_side / longest
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), _LANCZOS)
    elif longest < 1000:
        scale = 1000 / max(1, longest)
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), _LANCZOS)

    return ImageOps.autocontrast(im, cutoff=0.5).filter(ImageFilter.UnsharpMask(radius=1.0, percent=80, threshold=2))


def reconstruct_layout_from_boxes(lines: list[dict[str, Any]]) -> tuple[str, float, int]:
    """Cluster normalized OCR boxes into rows and preserve table columns with ' | ' separators."""
    cleaned: list[dict[str, Any]] = []
    confs: list[float] = []
    for item in lines:
        if item.get("isCrossedOut"):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        x = float(item.get("x", 0.0))
        top = float(item.get("top", 0.0))
        w = max(0.0, float(item.get("w", 0.0)))
        h = max(0.005, float(item.get("h", 0.015)))
        conf = float(item.get("confidence", 0.0))
        if conf > 0:
            confs.append(conf)
        cleaned.append({"text": text, "x": x, "top": top, "w": w, "h": h, "cy": top + h * 0.5, "right": x + w})

    if not cleaned:
        return "", 0.0, 0

    heights = [c["h"] for c in cleaned]
    median_h = statistics.median(heights) if heights else 0.018
    y_tol = min(0.022, max(0.010, median_h * 0.48))

    cleaned.sort(key=lambda c: (c["top"], c["x"]))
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

    bands.sort(key=lambda b: min(item["top"] for item in b))
    out_lines: list[str] = []
    word_count = 0
    prev_bottom: Optional[float] = None

    for band in bands:
        band.sort(key=lambda item: item["x"])
        band_top = min(item["top"] for item in band)
        band_bottom = max(item["top"] + item["h"] for item in band)
        if prev_bottom is not None and (band_top - prev_bottom) > max(0.032, median_h * 1.9):
            if out_lines and out_lines[-1] != "":
                out_lines.append("")

        parts: list[str] = []
        for idx, box in enumerate(band):
            if idx > 0:
                gap = box["x"] - band[idx - 1]["right"]
                parts.append(" | " if gap >= 0.065 else " ")
            parts.append(box["text"])
            word_count += len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", box["text"]))
        line_str = normalize_handwritten_ocr_line("".join(parts).strip())
        if line_str:
            out_lines.append(line_str)
        prev_bottom = band_bottom

    mean_conf = (sum(confs) / len(confs)) if confs else 0.0
    return "\n".join(out_lines).strip(), round(mean_conf, 1), word_count


_UPRIGHT_LEXICAL_RE = re.compile(
    r"(?i)\b(?:the|and|for|with|that|from|this|are|was|were|is|of|to|in|on|at|by|as|"
    r"question|answer|calculate|explain|state|describe|find|show|marks?|total|force|mass|"
    r"energy|velocity|speed|time|current|voltage|acid|cell|water|graph|table|equation)\b|"
    r"[\u4e00-\u9fff]{2,}"
)


def dewarp_perspective_rgb(image: Image.Image) -> Image.Image:
    """
    Dewarp camera perspective distortion when an exam sheet quadrilateral sits inside a contrasting
    desk/background frame using OpenCV contour polygon approximation + `getPerspectiveTransform`.
    Leaves flat scans, cropped regions, and digital renders completely untouched.
    """
    rgb = image.convert("RGB") if image.mode != "RGB" else image
    w, h = rgb.size
    if min(w, h) < 320:
        return rgb
    try:
        import cv2
        import numpy as np

        arr = np.asarray(rgb, dtype=np.uint8)
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        border_strip = np.concatenate([gray[:8, :].ravel(), gray[-8:, :].ravel(), gray[:, :8].ravel(), gray[:, -8:].ravel()])
        interior = gray[int(h * 0.2) : int(h * 0.8), int(w * 0.2) : int(w * 0.8)]
        if interior.size == 0 or float(np.median(interior)) - float(np.median(border_strip)) < 38.0:
            return rgb

        blurred = cv2.GaussianBlur(gray, (7, 7), 0)
        _, thresh = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return rgb
        largest = max(contours, key=cv2.contourArea)
        area_ratio = float(cv2.contourArea(largest)) / float(max(1, w * h))
        if not (0.38 <= area_ratio <= 0.94):
            return rgb
        peri = cv2.arcLength(largest, True)
        approx = cv2.approxPolyDP(largest, 0.025 * peri, True)
        if len(approx) != 4:
            return rgb

        pts = approx.reshape(4, 2).astype(np.float32)
        s = pts.sum(axis=1)
        diff = np.diff(pts, axis=1).ravel()
        ordered = np.array(
            [pts[np.argmin(s)], pts[np.argmin(diff)], pts[np.argmax(s)], pts[np.argmax(diff)]],
            dtype=np.float32,
        )
        width_top = float(np.linalg.norm(ordered[1] - ordered[0]))
        width_bot = float(np.linalg.norm(ordered[2] - ordered[3]))
        height_left = float(np.linalg.norm(ordered[3] - ordered[0]))
        height_right = float(np.linalg.norm(ordered[2] - ordered[1]))
        dst_w = max(200, int(round(max(width_top, width_bot))))
        dst_h = max(200, int(round(max(height_left, height_right))))
        dst = np.array([[0, 0], [dst_w - 1, 0], [dst_w - 1, dst_h - 1], [0, dst_h - 1]], dtype=np.float32)
        mat = cv2.getPerspectiveTransform(ordered, dst)
        warped = cv2.warpPerspective(arr, mat, (dst_w, dst_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        return Image.fromarray(warped, mode="RGB")
    except Exception:
        return rgb


def _compare_axis_projection_variance(image: Image.Image) -> tuple[float, float]:
    """Return (horizontal_row_variance, vertical_col_variance) of dark ink density."""
    try:
        import numpy as np

        gray = image if image.mode == "L" else ImageOps.grayscale(image)
        scale = min(1.0, 640.0 / max(1, max(gray.size)))
        small = (
            gray
            if scale >= 0.99
            else gray.resize((max(16, int(gray.width * scale)), max(16, int(gray.height * scale))), _BICUBIC)
        )
        arr = np.asarray(small, dtype=np.float32)
        white_ref = max(140.0, float(np.percentile(arr, 88)))
        ink = (arr < (white_ref - 20.0)).astype(np.float32)
        if float(ink.sum()) < 25.0:
            return 0.0, 0.0
        h_var = float(np.var(ink.mean(axis=1)))
        v_var = float(np.var(ink.mean(axis=0)))
        return h_var, v_var
    except Exception:
        return 1.0, 0.0


def _score_vision_orientation(
    obs_list: list[dict[str, Any]],
    *,
    img_w: int = 1000,
    img_h: int = 1400,
) -> tuple[float, int, float, float]:
    """Return (orientation_score, multi_char_words, mean_conf, upright_ratio) for an OCR orientation candidate."""
    if not obs_list:
        return 0.0, 0, 0.0, 0.0
    confs: list[float] = []
    horiz_box_count = 0
    vert_box_penalty = 0
    upside_down_penalty = 0
    multi_words = 0
    alnum_chars = 0
    lexical_hits = 0
    multi_char_obs = 0
    for item in obs_list:
        txt = str(item.get("text") or "").strip()
        if not txt:
            continue
        if re.search(r"(?i)\b(?:write\s+in\s+this\s+margin|do\s+not\s+write\s+in\s+this|this\s+margin)\b", txt) or txt.upper() == "MARGIN":
            continue
        conf = float(item.get("confidence", 0.0))
        confs.append(conf)
        px_w = float(item.get("w", 0.0)) * float(max(1, img_w))
        px_h = max(1.0, float(item.get("h", 0.015)) * float(max(1, img_h)))
        qdx = float(item.get("qdx", 0.0)) if "qdx" in item else 0.0
        has_qdx = "qdx" in item
        if len(txt) >= 3:
            multi_char_obs += 1
            if has_qdx and qdx < -0.005:
                upside_down_penalty += 1
            elif px_w >= px_h * 1.45 and (not has_qdx or qdx > 0.005):
                horiz_box_count += 1
            elif px_h > px_w * 1.35:
                vert_box_penalty += 1
        tokens = re.findall(r"[A-Za-z]{2,}|\d+(?:\.\d+)?|[\u4e00-\u9fff]", txt)
        multi_words += len(tokens)
        alnum_chars += len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", txt))
        lexical_hits += len(_UPRIGHT_LEXICAL_RE.findall(txt))

    mean_conf = (sum(confs) / len(confs)) if confs else 0.0
    upright_ratio = horiz_box_count / max(1, multi_char_obs) if multi_char_obs else 0.0
    score = (
        horiz_box_count * 24.0
        + multi_words * 9.0 * max(0.05 if upside_down_penalty > horiz_box_count else 0.25, upright_ratio)
        + alnum_chars * 0.60 * max(0.05 if upside_down_penalty > horiz_box_count else 0.25, upright_ratio)
        + mean_conf * (1.50 if horiz_box_count >= 2 else 0.20)
        + lexical_hits * 22.0 * max(0.05 if upside_down_penalty > horiz_box_count else 0.30, upright_ratio)
        - vert_box_penalty * 30.0
        - upside_down_penalty * 36.0
    )
    return score, multi_words, mean_conf, upright_ratio


def _is_confidently_upright_pass(obs_list: list[dict[str, Any]], rgb_im: Image.Image) -> bool:
    """
    Verify that a 0° image is genuinely upright horizontal text before skipping the 4-way cardinal probe.
    Prevents macOS Vision's axis-aligned `topLeft`/`topRight` boxes on 90°/180°/270° rotated scans from
    bypassing cardinal rotation recovery.
    """
    if not obs_list:
        return False
    upside_down = sum(
        1
        for it in obs_list
        if len(str(it.get("text") or "").strip()) >= 3 and "qdx" in it and float(it.get("qdx", 0.0)) < -0.005
    )
    if upside_down > 0:
        return False
    h_var, v_var = _compare_axis_projection_variance(rgb_im)
    if v_var > 0.0 and h_var < v_var * 1.12:
        return False
    _sc, multi_words, mean_conf, up_ratio = _score_vision_orientation(
        obs_list, img_w=rgb_im.width, img_h=rgb_im.height
    )
    lex_hits = sum(len(_UPRIGHT_LEXICAL_RE.findall(str(it.get("text") or ""))) for it in obs_list)
    math_hits = sum(len(re.findall(r"[=+\-*/^()\[\]]", str(it.get("text") or ""))) for it in obs_list)
    return bool(
        multi_words >= 4
        and mean_conf >= 75.0
        and up_ratio >= 0.62
        and (lex_hits >= 2 or (lex_hits >= 1 and math_hits >= 2) or math_hits >= 4)
    )


def orient_and_deskew_rgb(
    image: Image.Image,
    *,
    max_side: int = 1850,
    enable_deskew: bool = True,
    lock_upright: bool = False,
) -> tuple[Image.Image, int, float, list[dict[str, Any]]]:
    """
    Auto-detect 0°/90°/180°/270° page orientation + arbitrary camera tilt (-15°..+15°) + perspective dewarp,
    rotate upright, and return (upright_rgb, rotation_deg_ccw, skew_deg, accurate_vision_observations).
    When `lock_upright=True` (e.g. born-digital/hybrid PDF page whose native headers are verified upright),
    skip 90°/180°/270° cardinal rotation so sparse continuation pages (`Q3(b)`) never flip upside down.
    """
    base_rgb = ImageOps.exif_transpose(image)
    if base_rgb.mode in ("RGBA", "LA") or (base_rgb.mode == "P" and "transparency" in base_rgb.info):
        rgba = base_rgb.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        base_rgb = Image.alpha_composite(bg, rgba).convert("RGB")
    elif base_rgb.mode != "RGB":
        base_rgb = base_rgb.convert("RGB")

    if not lock_upright:
        base_rgb = dewarp_perspective_rgb(base_rgb)

    longest = max(base_rgb.size)
    if longest > max_side:
        scale = max_side / longest
        base_rgb = base_rgb.resize((max(1, int(base_rgb.width * scale)), max(1, int(base_rgb.height * scale))), _LANCZOS)
    elif longest < 1000:
        scale = 1000 / max(1, longest)
        base_rgb = base_rgb.resize((max(1, int(base_rgb.width * scale)), max(1, int(base_rgb.height * scale))), _LANCZOS)

    runtime = _vision_runtime()
    has_rapid = rapidocr_available()
    if runtime is None and not has_rapid:
        skew_deg = 0.0
        out_rgb = base_rgb
        if enable_deskew and not lock_upright:
            out_rgb, skew_deg = deskew_rgb_image(out_rgb, max_angle=8.0)
        return out_rgb, 0, skew_deg, []

    def _run_vision_on_rgb(
        rgb_im: Image.Image,
        *,
        with_words: bool,
        fast: bool = False,
        orientation_probe: bool = False,
    ) -> list[dict[str, Any]]:
        rgb_clean = normalize_illumination_and_faint_ink_rgb(rgb_im)
        ready = ImageOps.autocontrast(rgb_clean, cutoff=0.4).filter(
            ImageFilter.UnsharpMask(radius=1.0, percent=80, threshold=2)
        )
        if runtime is not None:
            vis_obs = recognize_vision_bytes_with_cjk_fallback(
                runtime,
                encode_vision_image_bytes(ready),
                include_words=with_words,
                fast=fast,
            )
            if vis_obs:
                return vis_obs
        if has_rapid:
            return run_rapidocr_ocr(ready, use_cls=not orientation_probe)
        return []

    if lock_upright:
        obs_locked = _run_vision_on_rgb(base_rgb, with_words=True)
        return base_rgb, 0, 0.0, obs_locked

    # Pass 1: Check if 0° is already cleanly upright & level (disable 180° line-flip cls during orientation check)
    h_var_0, v_var_0 = _compare_axis_projection_variance(base_rgb)
    initial_obs = (
        _run_vision_on_rgb(base_rgb, with_words=True, orientation_probe=True)
        if (h_var_0 >= v_var_0 * 0.85)
        else []
    )
    if initial_obs and _is_confidently_upright_pass(initial_obs, base_rgb):
        if enable_deskew:
            fine_skew = estimate_skew_angle(base_rgb, max_angle=8.0)
            if abs(fine_skew) >= 0.55:
                hist_r = base_rgb.getchannel(0).histogram()
                bg_val = next((v for v in range(255, 180, -1) if hist_r[v] > 50), 255)
                deskewed = base_rgb.rotate(fine_skew, resample=_BICUBIC, expand=False, fillcolor=(bg_val, bg_val, bg_val))
                return deskewed, 0, fine_skew, _run_vision_on_rgb(deskewed, with_words=True)
        return base_rgb, 0, 0.0, initial_obs

    # Pass 2: Full 4-way cardinal probe (0°, 90°, 180°, 270°) with per-candidate tilt deskew up to ±14°
    probe_side = 1150
    p_scale = min(1.0, probe_side / max(1, max(base_rgb.size)))
    probe_base = (
        base_rgb
        if p_scale >= 0.98
        else base_rgb.resize((max(1, int(base_rgb.width * p_scale)), max(1, int(base_rgb.height * p_scale))), _BICUBIC)
    )
    chosen_rot = 0
    chosen_skew = estimate_skew_angle(probe_base, max_angle=14.0) if enable_deskew else 0.0
    if initial_obs and abs(chosen_skew) < 0.55:
        best_score, _, _, _ = _score_vision_orientation(initial_obs, img_w=base_rgb.width, img_h=base_rgb.height)
    else:
        cand_0 = (
            probe_base.rotate(chosen_skew, resample=_BICUBIC, expand=False, fillcolor=(255, 255, 255))
            if abs(chosen_skew) >= 0.55
            else probe_base
        )
        obs_0 = _run_vision_on_rgb(cand_0, with_words=False, orientation_probe=True)
        best_score, _, _, _ = _score_vision_orientation(obs_0, img_w=cand_0.width, img_h=cand_0.height)

    for deg in (90, 180, 270):
        cand_im = probe_base.rotate(deg, expand=True)
        cand_h_var, cand_v_var = _compare_axis_projection_variance(cand_im)
        if cand_v_var > 0.0 and cand_h_var < cand_v_var * 0.32:
            continue
        cand_skew = estimate_skew_angle(cand_im, max_angle=14.0) if enable_deskew else 0.0
        if abs(cand_skew) >= 0.55:
            cand_eval_im = cand_im.rotate(cand_skew, resample=_BICUBIC, expand=False, fillcolor=(255, 255, 255))
            cand_h_var, cand_v_var = _compare_axis_projection_variance(cand_eval_im)
        else:
            cand_eval_im = cand_im

        if cand_v_var > 0.0 and cand_h_var < cand_v_var * 0.55:
            continue
        cand_obs = _run_vision_on_rgb(cand_eval_im, with_words=False, orientation_probe=True)
        sc, wd, cf, up_ratio = _score_vision_orientation(
            cand_obs, img_w=cand_eval_im.width, img_h=cand_eval_im.height
        )
        if sc > best_score + 14.0 and up_ratio >= 0.45 and (wd >= 2 or cf >= 52.0):
            best_score = sc
            chosen_rot = deg
            chosen_skew = cand_skew

    if chosen_rot == 0 and abs(chosen_skew) < 0.55:
        if not initial_obs:
            initial_obs = _run_vision_on_rgb(base_rgb, with_words=True)
        return base_rgb, 0, 0.0, initial_obs

    best_rgb = base_rgb.rotate(chosen_rot, expand=True) if chosen_rot else base_rgb
    skew_deg = chosen_skew if enable_deskew else 0.0
    if enable_deskew and abs(skew_deg) >= 0.50:
        hist_r = best_rgb.getchannel(0).histogram()
        bg_val = next((v for v in range(255, 180, -1) if hist_r[v] > 50), 255)
        best_rgb = best_rgb.rotate(
            skew_deg,
            resample=_BICUBIC,
            expand=False,
            fillcolor=(bg_val, bg_val, bg_val),
        )

    final_obs = _run_vision_on_rgb(best_rgb, with_words=True)
    return best_rgb, chosen_rot, round(skew_deg, 2), final_obs


def _detect_projection_gutter_x(rgb_image: Optional[Image.Image]) -> Optional[float]:
    """
    Detect the vertical centre gutter of a 2-up exam booklet spread using ink projection profiles
    (after suppressing horizontal ruled lines), finding a clean margin valley inside x in [0.44, 0.56].
    """
    if rgb_image is None:
        return None
    w, h = rgb_image.size
    if w < h * 1.15 or min(w, h) < 240:
        return None
    try:
        import numpy as np

        gray = ImageOps.grayscale(rgb_image)
        small = gray.resize((400, 280), _BICUBIC)
        arr = suppress_ruled_lines(np.asarray(small, dtype=np.float32))[24:256, :]
        paper = max(155.0, float(np.percentile(arr, 90)))
        ink = (arr < (paper - 24.0)).astype(np.float32)
        col_density = ink.mean(axis=0)

        left_mean = float(col_density[32:168].mean())
        right_mean = float(col_density[232:368].mean())
        if left_mean < 0.004 or right_mean < 0.004:
            return None

        kernel = np.ones(5, dtype=np.float32) / 5.0
        smooth = np.convolve(col_density, kernel, mode="same")
        center_slice = smooth[176:225]
        min_idx = int(np.argmin(center_slice)) + 176
        min_val = float(smooth[min_idx])
        if min_val <= min(left_mean, right_mean) * 0.22 and min_val <= 0.006:
            return round(min_idx / 400.0, 4)
    except Exception:
        return None
    return None


def detect_booklet_spread_spine(
    width: int,
    height: int,
    obs_list: list[dict[str, Any]],
    rgb_image: Optional[Image.Image] = None,
) -> Optional[float]:
    """
    Detect whether an upright landscape image (width > height * 1.08) is a two-page open exam booklet
    spread (Left Page | Right Page), combining OCR text-box gutter analysis with vertical projection-profile
    gutter valley detection, returning the normalized vertical gutter x in [0.42, 0.58] or None.
    """
    is_landscape = width >= height * 1.08

    boxes = [
        o
        for o in (obs_list or [])
        if len(str(o.get("text") or "").strip()) >= 2 and float(o.get("w", 0.0)) >= 0.010
    ]

    best_s: Optional[float] = None
    best_key: tuple[int, float] = (999, 999.0)
    best_cut_x: Optional[float] = None
    two_up_hdr_re = re.compile(
        r"(?i)(?:第\s*[0-9一二三四五六七八九十]+\s*[题页]|item\s*[0-9]+|\bquestion\s+[0-9]+\b|\b[1-9][0-9]?\s*/\s*1[0-9]\b|homework)"
    )

    if len(boxes) >= (4 if is_landscape else 12):
        for step_idx in range(43, 58):
            s = step_idx / 100.0
            left = [o for o in boxes if (float(o["x"]) + float(o["w"])) <= s + 0.014]
            right = [o for o in boxes if float(o["x"]) >= s - 0.014]
            crossing = [
                o
                for o in boxes
                if float(o["x"]) < s - 0.025 and (float(o["x"]) + float(o["w"])) > s + 0.025
            ]
            if len(left) < (2 if is_landscape else 6) or len(right) < (1 if is_landscape else 6) or len(crossing) > 0:
                continue
            right_has_page_span = any(
                (float(o["x"]) + float(o["w"])) >= s + 0.14 or "blank page" in str(o.get("text") or "").lower()
                for o in right
            )
            left_span = max(float(o["x"]) + float(o["w"]) for o in left) - min(float(o["x"]) for o in left)
            left_has_page_span = any(float(o["w"]) >= 0.10 for o in left) or (len(left) >= 2 and left_span >= 0.16)
            if not (left_has_page_span and right_has_page_span):
                continue

            max_left_r = max((float(o["x"]) + float(o["w"])) for o in left)
            min_right_x = min(float(o["x"]) for o in right)
            gap = min_right_x - max_left_r
            if not is_landscape:
                if gap < 0.018:
                    continue
                if not (
                    any(two_up_hdr_re.search(str(o.get("text") or "")) for o in left)
                    and any(two_up_hdr_re.search(str(o.get("text") or "")) for o in right)
                ):
                    continue
            cand_key = (0, abs(s - 0.50) * 0.35 - gap)
            if cand_key < best_key:
                best_key = cand_key
                best_s = s
                if min_right_x > max_left_r + 0.004:
                    best_cut_x = max_left_r + (min_right_x - max_left_r) * 0.45
                else:
                    best_cut_x = min(s, min_right_x - 0.003)

    final_x = best_cut_x if best_cut_x is not None else best_s
    if final_x is not None:
        return round(max(0.42, min(0.58, final_x)), 4)

    if not is_landscape:
        return None
    proj_x = _detect_projection_gutter_x(rgb_image)
    if proj_x is not None:
        crossing_proj = [
            o
            for o in boxes
            if float(o["x"]) < proj_x - 0.035 and (float(o["x"]) + float(o["w"])) > proj_x + 0.035
        ]
        if len(crossing_proj) == 0:
            return proj_x
    return None


def orient_and_split_spread_rgb(
    image: Image.Image,
    *,
    max_side: int = 1850,
    enable_deskew: bool = True,
    lock_upright: bool = False,
    allow_spread_split: bool = True,
) -> list[tuple[Image.Image, int, float, list[dict[str, Any]], str]]:
    """
    Auto-orient & deskew an image, and if it is a two-page open exam booklet spread,
    split it at the center spine into two full-resolution upright portrait pages [('left'), ('right')].
    Returns list of (page_rgb, rotation_deg_ccw, skew_deg, vision_obs, side_tag).
    """
    probe_max = max(max_side, 2300)
    upright_rgb, chosen_rot, skew_deg, obs = orient_and_deskew_rgb(
        image,
        max_side=probe_max,
        enable_deskew=enable_deskew,
        lock_upright=lock_upright,
    )
    spine_x = (
        None
        if not allow_spread_split
        else detect_booklet_spread_spine(upright_rgb.width, upright_rgb.height, obs, rgb_image=upright_rgb)
    )
    if spine_x is None:
        if max(upright_rgb.size) > max_side:
            scale = max_side / max(upright_rgb.size)
            upright_rgb = upright_rgb.resize(
                (max(1, int(upright_rgb.width * scale)), max(1, int(upright_rgb.height * scale))),
                _LANCZOS,
            )
        return [(upright_rgb, chosen_rot, skew_deg, obs, "")]

    src_rgb = ImageOps.exif_transpose(image)
    if src_rgb.mode in ("RGBA", "LA") or (src_rgb.mode == "P" and "transparency" in src_rgb.info):
        rgba = src_rgb.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        src_rgb = Image.alpha_composite(bg, rgba).convert("RGB")
    elif src_rgb.mode != "RGB":
        src_rgb = src_rgb.convert("RGB")
    src_rgb = dewarp_perspective_rgb(src_rgb)

    hi_limit = max(max_side * 2, 3200)
    if max(src_rgb.size) > hi_limit:
        sc = hi_limit / max(src_rgb.size)
        src_rgb = src_rgb.resize((max(1, int(src_rgb.width * sc)), max(1, int(src_rgb.height * sc))), _LANCZOS)

    if chosen_rot:
        src_rgb = src_rgb.rotate(chosen_rot, expand=True)
    if enable_deskew and abs(skew_deg) >= 0.45:
        hist_r = src_rgb.getchannel(0).histogram()
        bg_val = next((v for v in range(255, 180, -1) if hist_r[v] > 50), 255)
        src_rgb = src_rgb.rotate(
            skew_deg,
            resample=_BICUBIC,
            expand=False,
            fillcolor=(bg_val, bg_val, bg_val),
        )

    sw, sh = src_rgb.size
    left_r = min(sw, int(round(sw * min(0.985, spine_x))))
    right_l = max(0, int(round(sw * max(0.015, spine_x - 0.005))))
    left_crop = src_rgb.crop((0, 0, left_r, sh))
    right_crop = src_rgb.crop((right_l, 0, sw, sh))

    pages_out: list[tuple[Image.Image, int, float, list[dict[str, Any]], str]] = []
    for side_tag, crop_im in (("left", left_crop), ("right", right_crop)):
        half_rgb, half_rot, half_skew, half_obs = orient_and_deskew_rgb(
            crop_im,
            max_side=max_side,
            enable_deskew=enable_deskew,
        )
        if side_tag == "left" and half_obs:
            half_obs = [
                o
                for o in half_obs
                if not (float(o.get("x", 0.0)) >= 0.91 and float(o.get("w", 0.0)) <= 0.09)
            ]
        total_rot = (chosen_rot + half_rot) % 360
        total_skew = round(skew_deg + half_skew, 2)
        pages_out.append((half_rgb, total_rot, total_skew, half_obs, side_tag))
    return pages_out


@lru_cache(maxsize=1)
def _rapidocr_runtime() -> Any:
    """Lazy-load on-device RapidOCR (PP-OCRv4 DBNet++ & SVTRv2 ONNX) engine with smooth CPU thread caps."""
    try:
        from rapidocr_onnxruntime import RapidOCR

        intra_threads, inter_threads = _configure_smooth_cpu_threads()
        return RapidOCR(
            det_limit_side_len=1344,
            det_limit_type="max",
            det_db_box_thresh=0.40,
            det_db_unclip_ratio=1.8,
            rec_batch_num=12,
            cls_batch_num=12,
            intra_op_num_threads=intra_threads,
            inter_op_num_threads=inter_threads,
        )
    except Exception:
        return None


def rapidocr_available() -> bool:
    return _rapidocr_runtime() is not None


def _enhance_for_superres_ocr(rgb_image: Image.Image, *, target_long_side: int = 2100) -> Image.Image:
    rgb = normalize_illumination_and_faint_ink_rgb(rgb_image)
    w, h = rgb.size
    longest = max(1, max(w, h))
    if longest < target_long_side:
        scale = min(1.85, float(target_long_side) / float(longest))
        rgb = rgb.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), _BICUBIC)
    return ImageOps.autocontrast(rgb, cutoff=0.30).filter(
        ImageFilter.UnsharpMask(radius=1.0, percent=95, threshold=2)
    )


def run_tiled_apple_vision_ocr(
    rgb_image: Image.Image,
    *,
    base_observations: Optional[list[dict[str, Any]]] = None,
    include_words: bool = True,
    enable_tiling: bool = True,
    custom_words: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """
    Run ANE Vision v3 OCR + adaptive horizontal strip tiling (tiling only bands that are empty
    or have <78% confidence observations) to recover small subscripts without wasting 3x passes.
    """
    runtime = _vision_runtime()
    if runtime is None or getattr(runtime, "_xpc_blocked", False):
        return [dict(o) for o in (base_observations or [])]

    up: Optional[Image.Image] = None
    if base_observations is not None:
        fused = [dict(o) for o in base_observations]
    else:
        up = _enhance_for_superres_ocr(rgb_image, target_long_side=2100)
        fused = recognize_vision_bytes_with_cjk_fallback(
            runtime,
            encode_vision_image_bytes(up),
            include_words=include_words,
            fast=False,
            use_language_correction=True,
            custom_words=custom_words,
        )
        yield_cpu_slice()
        if getattr(runtime, "_xpc_blocked", False):
            return fused

    if not enable_tiling or min(rgb_image.size) < 260:
        return fused

    # Adaptive strip selection: skip 2100px strip passes when full-page Vision already has high confidence across the band
    if fused:
        mean_c = sum(float(o.get("confidence", 0.0)) for o in fused) / len(fused)
        min_c = min(float(o.get("confidence", 100.0)) for o in fused)
        if len(fused) >= 4 and mean_c >= 86.0 and min_c >= 70.0:
            return fused

    if up is None:
        up = _enhance_for_superres_ocr(rgb_image, target_long_side=2100)
    uw, uh = up.size
    if min(uw, uh) < 260:
        return fused

    for y0_f, y1_f in ((0.0, 0.42), (0.28, 0.72), (0.58, 1.0)):
        if fused:
            band_obs = [
                o for o in fused
                if y0_f <= (float(o.get("top", 0.0)) + 0.5 * float(o.get("h", 0.015))) <= y1_f
            ]
            if len(band_obs) >= 2 and min(float(o.get("confidence", 100.0)) for o in band_obs) >= 78.0:
                continue
        sy0 = max(0, int(round(uh * y0_f)))
        sy1 = min(uh, int(round(uh * y1_f)))
        if sy1 - sy0 < 80:
            continue
        crop = up.crop((0, sy0, uw, sy1))
        strip_obs = recognize_vision_bytes_with_cjk_fallback(
            runtime,
            encode_vision_image_bytes(crop),
            include_words=include_words,
            fast=False,
            use_language_correction=True,
            custom_words=custom_words,
        )
        yield_cpu_slice()
        span = y1_f - y0_f
        for ob in strip_obs:
            m_top = max(0.0, min(1.0, y0_f + float(ob.get("top", 0.0)) * span))
            m_h = max(0.006, min(1.0 - m_top, float(ob.get("h", 0.015)) * span))
            m_x = max(0.0, min(1.0, float(ob.get("x", 0.0))))
            m_w = max(0.005, min(1.0 - m_x, float(ob.get("w", 0.02))))
            ob_txt = str(ob.get("text") or "").strip()
            if not ob_txt:
                continue
            ob_conf = float(ob.get("confidence", 0.0))

            matched_idx: Optional[int] = None
            for idx, ex in enumerate(fused):
                ex_top = float(ex.get("top", 0.0))
                ex_h = max(0.006, float(ex.get("h", 0.015)))
                ex_x = float(ex.get("x", 0.0))
                ex_w = max(0.005, float(ex.get("w", 0.02)))
                v_ov = min(ex_top + ex_h, m_top + m_h) - max(ex_top, m_top)
                h_ov = min(ex_x + ex_w, m_x + m_w) - max(ex_x, m_x)
                if v_ov > min(ex_h, m_h) * 0.45 and h_ov > min(ex_w, m_w) * 0.35:
                    matched_idx = idx
                    break

            if matched_idx is None:
                new_ob = dict(ob)
                new_ob["top"] = round(m_top, 5)
                new_ob["h"] = round(m_h, 5)
                if include_words and ob.get("words"):
                    new_ob["words"] = _remapped_words(ob.get("words"), y_offset=y0_f, y_scale=span)
                fused.append(new_ob)
            else:
                ex = fused[matched_idx]
                ex_txt = str(ex.get("text") or "")
                ex_conf = float(ex.get("confidence", 0.0))
                if ob_conf > ex_conf + 3.5 and len(ob_txt) >= int(len(ex_txt) * 0.85):
                    if ex_txt and ex_txt != ob_txt:
                        ex["altText"] = ex_txt
                    ex["text"] = ob_txt
                    ex["confidence"] = ob_conf
                    if include_words and ob.get("words"):
                        ex["words"] = _remapped_words(ob.get("words"), y_offset=y0_f, y_scale=span)
                elif ob_txt != ex_txt and not ex.get("altText"):
                    ex["altText"] = ob_txt
    return fused


def run_rapidocr_ocr(
    rgb_image: Image.Image,
    *,
    use_cls: bool = True,
    upscale_small: bool = True,
) -> list[dict[str, Any]]:
    """Run on-device PP-OCRv4 ONNX text detection + recognition and return normalized observation boxes."""
    engine = _rapidocr_runtime()
    if engine is None:
        return []
    try:
        import numpy as np

        rgb = rgb_image.convert("RGB") if rgb_image.mode != "RGB" else rgb_image
        w, h = rgb.size
        if min(w, h) < 24:
            return []
        if upscale_small and (max(w, h) < 1200 or min(w, h) < 145):
            sc_long = 1400.0 / float(max(1, max(w, h)))
            sc_short = 152.0 / float(max(1, min(w, h)))
            scale = min(2.05, max(1.45, sc_long, min(1.95, sc_short)))
            if max(w, h) * scale > 2350:
                scale = max(1.0, 2350.0 / float(max(w, h)))
            if scale > 1.08:
                rgb = ImageOps.autocontrast(
                    rgb.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), _LANCZOS),
                    cutoff=0.25,
                ).filter(ImageFilter.UnsharpMask(radius=0.9, percent=85, threshold=2))
        rw, rh = max(1, rgb.width), max(1, rgb.height)
        res, _ = engine(np.asarray(rgb), use_cls=use_cls)
        yield_cpu_slice()
        if not res:
            return []
        out: list[dict[str, Any]] = []
        for item in res:
            if not item or len(item) < 3:
                continue
            pts, text, score = item[0], str(item[1] or "").strip(), float(item[2] or 0.0)
            if not text or not pts:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            nx = max(0.0, min(1.0, min(xs) / float(rw)))
            ntop = max(0.0, min(1.0, min(ys) / float(rh)))
            nw = max(0.005, min(1.0 - nx, (max(xs) - min(xs)) / float(rw)))
            nh = max(0.008, min(1.0 - ntop, (max(ys) - min(ys)) / float(rh)))
            out.append(
                {
                    "text": text,
                    "confidence": round(score * 100.0, 2),
                    "x": round(nx, 5),
                    "top": round(ntop, 5),
                    "w": round(nw, 5),
                    "h": round(nh, 5),
                    "words": _weighted_word_boxes_for_line(text, nx, ntop, nw, nh),
                    "source": "rapidocr",
                }
            )
        return out
    except Exception:
        return []


def fuse_ocr_observation_boxes(
    primary_obs: list[dict[str, Any]],
    secondary_obs: list[dict[str, Any]],
    *,
    include_words: bool = True,
    custom_words: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """
    Fuse boxes from two independent on-device neural OCR engines (e.g. Apple Vision ANE + RapidOCR PP-OCRv4):
    - Adds any line missed by primary engine (zero-loss union for conf >= 52%).
    - Records secondary text as `altText` and upgrades low-confidence (< 68%) or broken-acronym primary lines.
    """
    fused = [dict(o) for o in (primary_obs or [])]
    vocab_low = {str(w).lower() for w in (custom_words if custom_words is not None else get_active_ocr_vocabulary())}

    for sec in secondary_obs or []:
        s_txt = str(sec.get("text") or "").strip()
        if not s_txt:
            continue
        s_conf = float(sec.get("confidence", 0.0))
        if fused and s_conf < 52.0:
            continue
        sx = float(sec.get("x", 0.0))
        stop = float(sec.get("top", 0.0))
        sw = max(0.005, float(sec.get("w", 0.02)))
        sh = max(0.008, float(sec.get("h", 0.015)))

        matched_idx: Optional[int] = None
        for idx, ex in enumerate(fused):
            ex_x = float(ex.get("x", 0.0))
            ex_top = float(ex.get("top", 0.0))
            ex_w = max(0.005, float(ex.get("w", 0.02)))
            ex_h = max(0.008, float(ex.get("h", 0.015)))
            v_ov = min(ex_top + ex_h, stop + sh) - max(ex_top, stop)
            h_ov = min(ex_x + ex_w, sx + sw) - max(ex_x, sx)
            if v_ov > min(ex_h, sh) * 0.42 and h_ov > min(ex_w, sw) * 0.30:
                matched_idx = idx
                break

        if matched_idx is None:
            new_sec = dict(sec)
            if include_words and not new_sec.get("words"):
                new_sec["words"] = _weighted_word_boxes_for_line(s_txt, sx, stop, sw, sh)
            fused.append(new_sec)
        else:
            ex = fused[matched_idx]
            ex_txt = str(ex.get("text") or "")
            ex_conf = float(ex.get("confidence", 0.0))
            s_alnum = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", s_txt))
            e_alnum = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", ex_txt))
            sec_vocab_hits = sum(1 for tok in re.findall(r"[A-Za-z]{3,}", s_txt.lower()) if tok in vocab_low)
            pri_vocab_hits = sum(1 for tok in re.findall(r"[A-Za-z]{3,}", ex_txt.lower()) if tok in vocab_low)
            # Detect mixed letter+digit OCR corruption (e.g. 'sh00', '486A0') vs clean digits/words
            pri_mixed_glitch = len(re.findall(r"\b(?:[A-Za-z]{1,3}[0-9]{2,}|[0-9]{2,}[A-Za-z]{1,2}[0-9]+)\b", ex_txt))
            sec_mixed_glitch = len(re.findall(r"\b(?:[A-Za-z]{1,3}[0-9]{2,}|[0-9]{2,}[A-Za-z]{1,2}[0-9]+)\b", s_txt))
            if (
                (ex_conf < 74.0 and s_conf >= ex_conf + 9.0 and s_alnum >= max(1, e_alnum - 1))
                or (sec_vocab_hits > pri_vocab_hits and s_conf >= 70.0 and ex_conf < 86.0)
                or (pri_mixed_glitch > sec_mixed_glitch and s_conf >= 72.0 and s_alnum >= max(2, int(e_alnum * 0.8)))
            ):
                if ex_txt and ex_txt != s_txt:
                    ex["altText"] = ex_txt
                ex["text"] = s_txt
                ex["confidence"] = s_conf
                ex["words"] = (
                    sec.get("words")
                    if sec.get("words")
                    else (_weighted_word_boxes_for_line(s_txt, float(ex.get("x", sx)), float(ex.get("top", stop)), float(ex.get("w", sw)), float(ex.get("h", sh))) if include_words else [])
                )
            elif s_txt != ex_txt and not ex.get("altText"):
                ex["altText"] = s_txt

    fused.sort(key=lambda o: (round(float(o.get("top", 0.0)), 3), float(o.get("x", 0.0))))
    return fused


def run_on_device_ensemble_ocr(
    rgb_image: Image.Image,
    *,
    base_observations: Optional[list[dict[str, Any]]] = None,
    include_words: bool = True,
    enable_tiling: bool = True,
    custom_words: Optional[list[str]] = None,
    upscale_small: bool = True,
) -> list[dict[str, Any]]:
    """
    Run GradeForge's on-device multi-engine neural OCR ensemble:
    1) Apple Vision Revision 3 on Apple Neural Engine (`usesLanguageCorrection=True` + domain `customWords`)
    2) Adaptive super-resolution + horizontal strip tiling on low-confidence bands
    3) RapidOCR PP-OCRv4 ONNX DBNet++ + SVTRv2 fusion (with deduplicated single-pass upright execution).
    """
    _configure_smooth_cpu_threads()
    w_im, h_im = rgb_image.size
    very_tiny = min(w_im, h_im) < 26 or max(w_im, h_im) < 64
    is_roi_strip = min(w_im, h_im) < 260 and max(w_im, h_im) >= 150
    small_icon = min(w_im, h_im) < 260 and not is_roi_strip
    base_already_rapid = bool(
        base_observations and all(str(o.get("source") or "") == "rapidocr" for o in base_observations)
    )
    vision_obs = run_tiled_apple_vision_ocr(
        rgb_image,
        base_observations=base_observations,
        include_words=include_words,
        enable_tiling=enable_tiling and not (small_icon or is_roi_strip),
        custom_words=custom_words,
    )
    vision_already_rapid = base_already_rapid and len(vision_obs) == len(base_observations or [])
    has_low_or_math_vision = bool(
        vision_obs
        and (
            (sum(float(o.get("confidence", 0.0)) for o in vision_obs) / max(1, len(vision_obs))) < 86.0
            or any(float(o.get("confidence", 100.0)) < 74.0 for o in vision_obs)
            or any(bool(re.search(r"[0-9/=+−\-^]", str(o.get("text") or ""))) for o in vision_obs)
        )
    )
    need_rapid = (
        not very_tiny
        and not vision_already_rapid
        and (
            not vision_obs
            or (not small_icon and has_low_or_math_vision)
        )
    )
    rapid_obs = run_rapidocr_ocr(rgb_image, use_cls=False, upscale_small=upscale_small) if need_rapid else []
    # Preserve authentic Chinese student scripts even without pre-loaded rubric vocab while stripping Kana/CJK math noise
    cjk_hits = sum(1 for vo in (vision_obs or ()) if observation_has_authentic_chinese(str(vo.get("text") or ""), float(vo.get("confidence", 0.0) or 0.0)))
    expect_cjk = _vocab_expects_cjk(custom_words) or cjk_hits >= 1
    if vision_obs and not expect_cjk:
        cleaned_vision: list[dict[str, Any]] = []
        for vo in vision_obs:
            v_orig = str(vo.get("text") or "").strip()
            if re.search(r"第\s*\d+\s*[题盟问]", v_orig) and float(vo.get("top", 1.0)) <= 0.28:
                cleaned_vision.append(vo)
                continue
            had_foreign = bool(re.search(r"[\u0900-\u097f\u0600-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", v_orig))
            if not had_foreign:
                cleaned_vision.append(vo)
                continue
            v_txt = sanitize_bogus_kana_in_math_ocr(v_orig, allow_japanese=False, custom_words=custom_words, allow_cjk=False)
            if not v_txt or (had_foreign and len(re.findall(r"[A-Za-z0-9]", v_txt)) < 1):
                continue
            vo_clean = {**vo, "text": v_txt, "confidence": min(float(vo.get("confidence", 0.0)), 64.0)}
            if vo_clean.get("words") and v_txt != v_orig:
                vo_clean["words"] = _weighted_word_boxes_for_line(
                    v_txt,
                    float(vo.get("x", 0.0)),
                    float(vo.get("top", 0.0)),
                    float(vo.get("w", 0.02)),
                    float(vo.get("h", 0.015)),
                )
            cleaned_vision.append(vo_clean)
        vision_obs = cleaned_vision
    if rapid_obs and not expect_cjk:
        cleaned_rapid: list[dict[str, Any]] = []
        for ro in rapid_obs:
            r_orig = str(ro.get("text") or "").strip()
            if re.search(r"第\s*\d+\s*[题盟问]", r_orig) and float(ro.get("top", 1.0)) <= 0.28:
                cleaned_rapid.append(ro)
                continue
            had_cjk = bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", r_orig))
            r_txt = sanitize_bogus_kana_in_math_ocr(r_orig, allow_japanese=False, custom_words=custom_words, allow_cjk=False)
            if not r_txt:
                continue
            eff_conf = min(float(ro.get("confidence", 0.0)), 62.0) if had_cjk else float(ro.get("confidence", 0.0))
            if had_cjk and len(re.findall(r"[A-Za-z0-9]", r_txt)) < 2:
                continue
            ro_clean = {**ro, "text": r_txt, "confidence": eff_conf}
            if ro_clean.get("words") and r_txt != r_orig:
                ro_clean["words"] = _weighted_word_boxes_for_line(
                    r_txt,
                    float(ro.get("x", 0.0)),
                    float(ro.get("top", 0.0)),
                    float(ro.get("w", 0.02)),
                    float(ro.get("h", 0.015)),
                )
            cleaned_rapid.append(ro_clean)
        rapid_obs = cleaned_rapid

    if not rapid_obs:
        out_obs = sorted(vision_obs, key=lambda o: (round(float(o.get("top", 0.0)), 3), float(o.get("x", 0.0))))
    elif not vision_obs:
        out_obs = sorted(rapid_obs, key=lambda o: (round(float(o.get("top", 0.0)), 3), float(o.get("x", 0.0))))
    else:
        out_obs = fuse_ocr_observation_boxes(vision_obs, rapid_obs, include_words=include_words, custom_words=custom_words)

    if not (small_icon or is_roi_strip) and out_obs:
        for o in out_obs:
            if not o.get("isCrossedOut") and is_opaque_scribble_blob(rgb_image, o):
                o["isCrossedOut"] = True
    return out_obs


def run_handwriting_zone_math_ocr_layer(
    rgb_image: Image.Image,
    *,
    y_start_norm: float = 0.08,
    custom_words: Optional[list[str]] = None,
    allow_japanese: Optional[bool] = None,
    precomputed_slash_zones: Optional[list[tuple[float, float, float, float]]] = None,
    allow_rapid_fallback: bool = False,
) -> list[dict[str, Any]]:
    """
    Layer 3 Dedicated Handwriting-Zone Math/Ink OCR:
    Crops strictly inside the active writing zone below printed headers and inside right margin borders
    (excluding 'DO NOT WRITE IN THIS AREA'), upscales, and runs Vision with `use_language_correction=False`
    so algebraic symbols & short answers ('a) 2-3i', 'x1 = 2+3i') are captured faithfully without kana hallucinations.
    """
    runtime = _vision_runtime()
    vision_live = runtime is not None and not getattr(runtime, "_xpc_blocked", False)
    if not vision_live and not (allow_rapid_fallback and rapidocr_available()):
        return []

    rgb = rgb_image.convert("RGB") if rgb_image.mode != "RGB" else rgb_image
    W, H = rgb.size
    if min(W, H) < 120:
        return []

    crop_x0 = 0.035
    crop_x1 = 0.805
    crop_y0 = max(0.055, min(0.84, float(y_start_norm) - 0.010))
    crop_y1 = 0.955
    px0, py0 = int(round(crop_x0 * W)), int(round(crop_y0 * H))
    px1, py1 = int(round(crop_x1 * W)), int(round(crop_y1 * H))
    if (px1 - px0) < 80 or (py1 - py0) < 80:
        return []

    crop = rgb.crop((px0, py0, px1, py1))
    prepared = _enhance_for_superres_ocr(crop, target_long_side=2000)
    span_x = (px1 - px0) / float(W)
    span_y = (py1 - py0) / float(H)
    off_x = px0 / float(W)
    off_y = py0 / float(H)

    raw_obs: list[dict[str, Any]] = []
    if vision_live and runtime is not None:
        raw_obs = recognize_vision_bytes_with_cjk_fallback(
            runtime,
            encode_vision_image_bytes(prepared),
            include_words=True,
            fast=False,
            use_language_correction=False,
            custom_words=custom_words,
            allow_japanese=(allow_japanese is True),
        )
        yield_cpu_slice()
    elif allow_rapid_fallback and rapidocr_available():
        raw_obs = run_rapidocr_ocr(prepared, use_cls=False, upscale_small=False)

    slash_zones = (
        precomputed_slash_zones
        if precomputed_slash_zones is not None
        else (detect_strikethrough_slash_zones(rgb) if raw_obs else [])
    )
    out: list[dict[str, Any]] = []
    for ob in raw_obs:
        txt = strip_glued_margin_stamp_text(str(ob.get("text") or ""))
        txt = sanitize_bogus_kana_in_math_ocr(txt, allow_japanese=allow_japanese, custom_words=custom_words)
        if not txt:
            continue
        nx = max(0.0, min(1.0, off_x + float(ob.get("x", 0.0)) * span_x))
        ntop = max(0.0, min(1.0, off_y + float(ob.get("top", 0.0)) * span_y))
        nw = max(0.005, min(1.0 - nx, float(ob.get("w", 0.02)) * span_x))
        nh = max(0.008, min(1.0 - ntop, float(ob.get("h", 0.015)) * span_y))
        mapped_words: list[dict[str, Any]] = []
        for wd in (ob.get("words") or []):
            wt = sanitize_bogus_kana_in_math_ocr(
                strip_glued_margin_stamp_text(str(wd.get("text") or "")),
                allow_japanese=allow_japanese,
                custom_words=custom_words,
            )
            if not wt:
                continue
            wx = max(0.0, min(1.0, off_x + float(wd.get("x", 0.0)) * span_x))
            wy = max(0.0, min(1.0, off_y + float(wd.get("y", 0.0)) * span_y))
            ww = max(0.003, min(1.0 - wx, float(wd.get("w", 0.01)) * span_x))
            wh = max(0.006, min(1.0 - wy, float(wd.get("h", 0.015)) * span_y))
            mapped_words.append(
                {
                    "text": wt,
                    "x": round(wx, 5),
                    "y": round(wy, 5),
                    "w": round(ww, 5),
                    "h": round(wh, 5),
                }
            )
        mapped_words = filter_margin_watermark_words(mapped_words)
        entry = dict(ob)
        entry["text"] = txt
        entry["x"] = round(nx, 5)
        entry["top"] = round(ntop, 5)
        entry["w"] = round(nw, 5)
        entry["h"] = round(nh, 5)
        if mapped_words:
            entry["words"] = mapped_words
        entry["ocrSourceLayer"] = "handwriting_math_layer"
        if is_opaque_scribble_blob(rgb, entry) or box_overlaps_strikethrough(entry, slash_zones):
            entry["isCrossedOut"] = True
        else:
            out.append(entry)
    return out


def run_apple_vision_ocr(image: Image.Image) -> tuple[str, float, int]:
    """Run in-process macOS Vision + RapidOCR neural ensemble with 4-way orientation, deskew, and booklet splitting."""
    runtime = _vision_runtime()
    if runtime is None and not rapidocr_available():
        return "", 0.0, 0

    parts = orient_and_split_spread_rgb(image, max_side=1850, enable_deskew=True)
    texts: list[str] = []
    confs: list[float] = []
    total_words = 0
    for p_rgb, _rot, _skew, lines, side_tag in parts:
        fused = run_on_device_ensemble_ocr(p_rgb, base_observations=lines or None, include_words=False)
        if not fused:
            continue
        t, c, w = reconstruct_layout_from_boxes(fused)
        if not t.strip():
            continue
        if side_tag and len(parts) == 2:
            texts.append(f"--- BOOKLET {side_tag.upper()} PAGE ---\n{t.strip()}")
        else:
            texts.append(t.strip())
        confs.append(c)
        total_words += w
    if not texts:
        return "", 0.0, 0
    mean_c = round(sum(confs) / len(confs), 1) if confs else 0.0
    return "\n\n".join(texts), mean_c, total_words


__all__ = [
    "_ACTIVE_OCR_VOCAB",
    "_CGPoint",
    "_CGRect",
    "_CLEAN_LEFT_SUBQ_HEAD_RE",
    "_MacVisionRuntime",
    "_NSRange",
    "_vision_runtime",
    "_vocab_expects_cjk",
    "_vocab_expects_japanese",
    "apple_vision_available",
    "box_overlaps_strikethrough",
    "crop_upscaled_compound_fraction_png",
    "deskew_grayscale_image",
    "deskew_rgb_image",
    "detect_2d_compound_fraction_rois",
    "detect_booklet_spread_spine",
    "detect_red_examiner_ink_ratio",
    "detect_strikethrough_slash_zones",
    "dewarp_perspective_rgb",
    "estimate_ink_ratio",
    "estimate_skew_angle",
    "estimate_writing_zone_ink_ratio",
    "extract_domain_ocr_vocabulary",
    "filter_margin_watermark_words",
    "fuse_ocr_observation_boxes",
    "get_active_ocr_vocabulary",
    "is_opaque_scribble_blob",
    "mask_crossed_out_boxes_for_vlm_png",
    "orient_and_deskew_rgb",
    "orient_and_split_spread_rgb",
    "prepare_rgb_for_vision",
    "rapidocr_available",
    "reconstruct_layout_from_boxes",
    "run_apple_vision_ocr",
    "run_handwriting_zone_math_ocr_layer",
    "run_on_device_ensemble_ocr",
    "run_rapidocr_ocr",
    "run_tiled_apple_vision_ocr",
    "sanitize_bogus_kana_in_math_ocr",
    "set_active_ocr_vocabulary",
    "strip_glued_margin_stamp_text",
    "strip_red_examiner_annotations_rgb",
    "suppress_ruled_lines",
    "yield_cpu_slice",
]
