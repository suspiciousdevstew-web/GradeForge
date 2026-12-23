# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Strikethrough slash-zone detection, opaque scribble rejection, crossed-out region veiling,
and 2D compound-fraction ROI cropping extracted from `ocr_enhance.py`.
"""

from __future__ import annotations

import io
import re
from typing import Any, Optional

from PIL import Image, ImageFilter, ImageOps

from .image_io import encode_pil_jpeg
from .ocr_apple_vision import get_active_ocr_vocabulary

_CJK_NEUTRAL_GENERIC_TERMS = frozenset({
    "评分标准", "参考答案", "学生答卷", "得分", "题目", "本题", "满分", "可以", "或者", "以及",
    "其中", "答出", "给分", "不给分", "解析", "答案", "要求", "说明", "第题", "小题", "总分",
})
_LATIN_CYRILLIC_LOOKALIKES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j",
    "к": "k", "н": "h", "в": "b", "ѕ": "s", "л": "n",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C",
    "Т": "T", "Х": "X", "І": "I", "Ј": "J", "Ѕ": "S",
})
_UNICODE_LIGATURES_XLATE = str.maketrans({
    "\u0131": "i",
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\u2018": "'",
    "\u2019": "'",
})
_OCR_ACRONYM_CONFUSION_PAIRS = frozenset({
    ("O", "D"), ("D", "O"), ("Q", "O"), ("O", "Q"), ("0", "O"), ("O", "0"), ("0", "D"), ("D", "0"),
    ("I", "L"), ("L", "I"), ("1", "I"), ("I", "1"), ("1", "L"), ("L", "1"),
    ("8", "B"), ("B", "8"), ("5", "S"), ("S", "5"), ("U", "V"), ("V", "U"),
    ("C", "G"), ("G", "C"), ("R", "K"), ("K", "R"), ("M", "N"), ("N", "M"),
})
_COMMON_UPPER_STOP = frozenset({
    "THE", "AND", "FOR", "NOT", "ALL", "ANY", "ONE", "TWO", "MAX", "MIN",
    "OUT", "USE", "SET", "GET", "ADD", "SUB", "END", "ARE", "WAS", "CAN", "HAS",
})

_CLEAN_LEFT_SUBQ_HEAD_RE = re.compile(r"^\s*(?:\([a-hivx]{1,4}\)|[a-h]\s*[):])\s*\S", re.IGNORECASE)
_MARGIN_WATERMARK_GLUE_RE = re.compile(
    r"(?i)(?:\s*\|\s*)?(?:do\s+not\s+write\s+in\s+this\s+area|write\s+in\s+this\s+area|do\s+not\s+write(?:\s+in\s+this)?|v3hv\s+sihl\s+ni\s+3lium\s+lon\s+og)\b|\s*\|\s*(?:in\s+this\s+area|area)\s*$",
    re.IGNORECASE,
)
_MARGIN_WATERMARK_WORD_RE = re.compile(
    r"^(?:do|not|write|in|this|area|v3hv|sihl|ni|3lium|lon|og|\|)$",
    re.IGNORECASE,
)
_HAS_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_KANA_GLITCH_RUN_RE = re.compile(
    r"(?:[\u4e00-\u9fff]?[\u3040-\u309f\u30a0-\u30ffー]+[\u4e00-\u9fff]?)+"
)
_FULLWIDTH_MATH_PUNCT_XLATE = str.maketrans(
    {
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "｛": "{",
        "｝": "}",
        "，": ",",
        "：": ":",
        "；": ";",
    }
)


def strip_glued_margin_stamp_text(text: str) -> str:
    """Remove vertical Booklet margin stamps ('| DO NOT WRITE IN THIS AREA', '| AREA') glued onto OCR lines."""
    s = (text or "").strip()
    if not s:
        return ""
    cleaned = _MARGIN_WATERMARK_GLUE_RE.sub(" ", s)
    cleaned = re.sub(r"\s+\|\s*$", "", cleaned)
    cleaned = re.sub(r"^\s*\|\s+", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def filter_margin_watermark_words(words: Optional[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Strip vertical right-margin watermark word boxes ('DO NOT WRITE IN THIS AREA') while keeping mark badges."""
    if not words:
        return []
    kept: list[dict[str, Any]] = []
    for wd in words:
        wt = str(wd.get("text") or "").strip()
        if not wt:
            continue
        wx = float(wd.get("x", 0.0))
        if wx >= 0.790 and _MARGIN_WATERMARK_WORD_RE.match(wt):
            continue
        if wx >= 0.855 and len(wt) <= 4 and _MARGIN_WATERMARK_WORD_RE.match(re.sub(r"[^A-Za-z0-9]", "", wt)):
            continue
        kept.append(wd)
    return kept


def _vocab_expects_cjk(custom_words: Optional[list[str]] = None) -> bool:
    vocab = custom_words if custom_words is not None else get_active_ocr_vocabulary()
    return any(bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", str(w))) for w in (vocab or ()))


def _vocab_expects_japanese(custom_words: Optional[list[str]] = None) -> bool:
    vocab = custom_words if custom_words is not None else get_active_ocr_vocabulary()
    return any(bool(_HAS_KANA_RE.search(str(w))) for w in (vocab or ()))


def sanitize_bogus_kana_in_math_ocr(
    text: str,
    *,
    allow_japanese: Optional[bool] = None,
    custom_words: Optional[list[str]] = None,
    allow_cjk: Optional[bool] = None,
) -> str:
    """
    Eliminate sporadic CJK / Kana / full-width symbol hallucinations produced when RapidOCR or Vision
    misreads cursive math strokes, QR finder boxes, or ruled lines ('戸城酎+5', '之414x+7】', '七=', '三', '白', '回')
    on non-CJK STEM scripts while preserving authentic Chinese answers when the exam/rubric uses Chinese.
    """
    s = (text or "").strip()
    if not s:
        return s
    if re.fullmatch(r"[回口囗田□■]+", s):
        return ""
    if allow_cjk is not None:
        eff_cjk = bool(allow_cjk)
    elif _vocab_expects_cjk(custom_words):
        eff_cjk = True
    else:
        eff_cjk = (
            not _HAS_KANA_RE.search(s)
            and not re.search(r"[戸畑辻込枠酎]", s)
            and bool(
                re.search(
                    r"(?:^\s*[解答证明设当若由故因所以则即]\s*[：:]|[\u4e00-\u9fff]{3,}\s*(?:[=：:]|[a-zA-Z0-9])|第\s*\d+\s*[题盟问])",
                    s,
                )
            )
        )
    if not eff_cjk:
        s = s.translate(_FULLWIDTH_MATH_PUNCT_XLATE)
    if "七" in s:
        s = re.sub(r"(?<![\u4e00-\u9fff])七(?=\s*=)", "t", s)
    if "三" in s:
        if re.fullmatch(r"三+", s):
            return ""
        s = re.sub(r"(?<=[A-Za-z0-9)\]\-])\s*三\s*(?=[A-Za-z0-9(\[\-])", " = ", s)
    if "白" in s or "日" in s:
        s = re.sub(
            r"(?i)\b((?:sin|cos|tan|sec|csc|cosec|cot)(?:\s*[²³]|\s*\^\s*\d)?\s*2?)\s*[白日]",
            r"\1θ",
            s,
        )
    # Strip Devanagari (e.g. 'का हुड'), Arabic, and Thai Vision hallucinations on STEM/English papers
    if re.search(r"[\u0900-\u097f\u0600-\u06ff\u0e00-\u0e7f]", s):
        s = re.sub(r"[\u0900-\u097f\u0600-\u06ff\u0e00-\u0e7f]+", " ", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
    if not eff_cjk and re.search(r"[\u4e00-\u9fff\uac00-\ud7af]", s) and not re.search(r"第\s*\d+\s*[题盟问]", s):
        s = re.sub(r"[\u4e00-\u9fff\uac00-\ud7af]+", " ", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
    if _HAS_KANA_RE.search(s):
        eff_allow_jp = allow_japanese if allow_japanese is not None else _vocab_expects_japanese(custom_words)
        if not eff_allow_jp:
            s = re.sub(r"(?<![\u4e00-\u9fff])[\u4e00-\u9fff]?[\u3040-\u309f\u30a0-\u30ffー]+(?:[\u4e00-\u9fff](?![\u4e00-\u9fff]))?", " ", s)
            s = _KANA_GLITCH_RUN_RE.sub(" ", s)
            s = re.sub(r"\s{2,}", " ", s).strip()
    if not s or not re.search(r"[A-Za-z0-9\u4e00-\u9fff∑∫√±θπ=+\-*/^()\[\]{}<>]", s):
        return ""
    return s


def is_opaque_scribble_blob(rgb_image: Image.Image, box: dict[str, Any]) -> bool:
    """
    Detect ONLY dense opaque dark ink scratch-outs / scribbles obscuring handwritten tokens
    (never triggers on ordinary letters, digits, or handwritten fraction/radical bars).
    """
    try:
        import numpy as np

        ox = float(box.get("x", 0.0))
        oy = float(box.get("top", box.get("y", 0.0)))
        ow = float(box.get("w", 0.0))
        oh = float(box.get("h", 0.0))
        if ox >= 0.78 or oy < 0.08 or oy > 0.90:
            return False
        W, H = rgb_image.size
        x0, x1 = max(0, int(round(ox * W))), min(W, int(round((ox + ow) * W)))
        y0, y1 = max(0, int(round(oy * H))), min(H, int(round((oy + oh) * H)))
        bw, bh = x1 - x0, y1 - y0
        if bw < 18 or bw > int(W * 0.24) or bh < 12 or bh > int(H * 0.12):
            return False
        pad_x = min(12, max(4, bw // 3))
        pad_y = min(12, max(4, bh // 2))
        px0, px1 = max(0, x0 - pad_x), min(W, x1 + pad_x)
        py0, py1 = max(0, y0 - pad_y), min(H, y1 + pad_y)
        patch = np.asarray(rgb_image.crop((px0, py0, px1, py1)).convert("L"), dtype=np.uint8)
        bg_val = max(175.0, float(np.percentile(patch, 88)))
        ry0, ry1 = y0 - py0, y1 - py0
        rx0, rx1 = x0 - px0, x1 - px0
        arr_crop = patch[ry0:ry1, rx0:rx1]
        if arr_crop.size == 0:
            return False
        dark_mask = (arr_crop <= 125) & ((bg_val - arr_crop.astype(np.float32)) >= 42.0)
        fill_ratio = float(dark_mask.mean())
        white_ratio = float((arr_crop >= 200).mean())
        return fill_ratio >= 0.58 and white_ratio <= 0.15
    except Exception:
        return False


def detect_strikethrough_slash_zones(
    rgb_image: Image.Image,
    *,
    top_printed_cutoff_y: float = 0.0,
    return_metadata: bool = False,
) -> Any:
    """
    Detect genuine diagonal/angled pen slash strokes and multi-line cross-out scribbles across handwritten work
    while remaining 100% immune to page lighting shadows, printed coordinate graphs, skeletal organic chemistry
    structures, division slashes ('30.4/31.0'), radical vincula, sweeping B&W teacher checkmarks (✓),
    printed diagrams above `top_printed_cutoff_y`, and answer underlines.
    Returns normalized `(x0, y0, x1, y1)` bounding boxes (or a dict when `return_metadata=True`).
    """
    try:
        import cv2
        import numpy as np

        orig_w, orig_h = rgb_image.size
        if min(orig_w, orig_h) < 260:
            return {"crossouts": [], "maskableCrossouts": [], "keptCheckmarksOrDiagrams": []} if return_metadata else []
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
        sig_x = max(12.0, float(W) * 0.024)
        sig_y = max(12.0, float(H) * 0.020)
        local_bg = cv2.GaussianBlur(gray_f, (0, 0), sigmaX=sig_x, sigmaY=sig_y)
        pen_mask = (((local_bg - gray_f) >= 36.0) & (gray <= 194)).astype(np.uint8) * 255
        top_clip = max(int(H * 0.10), int(H * (float(top_printed_cutoff_y) + 0.005))) if top_printed_cutoff_y > 0.05 else int(H * 0.10)
        pen_mask[: min(H - 1, top_clip), :] = 0
        pen_mask[int(H * 0.855) :, :] = 0
        pen_mask[:, : int(W * 0.05)] = 0
        pen_mask[:, int(W * 0.81) :] = 0

        # True cross-out angles only (exclude <=18° slanted fraction bars/underlines and >=60° division slashes '30/31')
        diag_pos = np.zeros_like(pen_mask)
        diag_neg = np.zeros_like(pen_mask)
        ker_len = max(36, int(round(W * 0.048)))
        cx, cy = ker_len // 2, ker_len // 2
        half_span = ker_len * 0.48
        for deg in (-50, -38, -26, 26, 38, 50):
            ker = np.zeros((ker_len, ker_len), dtype=np.uint8)
            rad = np.deg2rad(deg)
            dx = int(round(np.cos(rad) * half_span))
            dy = int(round(np.sin(rad) * half_span))
            cv2.line(ker, (cx - dx, cy - dy), (cx + dx, cy + dy), 1, 1)
            opened = cv2.morphologyEx(pen_mask, cv2.MORPH_OPEN, ker)
            if deg > 0:
                diag_pos = cv2.bitwise_or(diag_pos, opened)
            else:
                diag_neg = cv2.bitwise_or(diag_neg, opened)
        diag_acc = cv2.bitwise_or(diag_pos, diag_neg)

        h_axes = cv2.morphologyEx(pen_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(64, int(W * 0.12)), 1)))
        v_axes = cv2.morphologyEx(pen_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(54, int(H * 0.075)))))

        non_diag_ink = cv2.bitwise_and(pen_mask, cv2.bitwise_not(cv2.dilate(diag_acc, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))))
        dil = cv2.dilate(diag_acc, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
        num_cc, _labels, stats, _ = cv2.connectedComponentsWithStats(dil)
        zones: list[tuple[float, float, float, float]] = []
        min_w = int(W * 0.068)
        min_h = int(H * 0.028)
        max_w = int(W * 0.62)
        max_h = int(H * 0.34)
        max_bbox_area = int(W * H * 0.14)
        for cid in range(1, num_cc):
            x, y, w, h, area = stats[cid]
            has_both_dirs = (
                int(np.count_nonzero(diag_pos[y : y + h, x : x + w])) >= 24
                and int(np.count_nonzero(diag_neg[y : y + h, x : x + w])) >= 24
            )
            # Require BOTH width and height for a single-direction slash (or an explicit X-cross with both slopes)
            if area < 420:
                continue
            if not ((w >= min_w and h >= min_h) or (has_both_dirs and w >= int(W * 0.042) and h >= int(H * 0.022))):
                continue
            if w > max_w or h > max_h or (w * h) > max_bbox_area:
                continue
            pad = 5
            y0p, y1p = max(0, y - pad), min(H, y + h + pad)
            x0p, x1p = max(0, x - pad), min(W, x + w + pad)
            char_pixels = int(np.count_nonzero(non_diag_ink[y0p:y1p, x0p:x1p]))
            # Must actually pierce underlying written glyphs (prevents blank skeletal bond hexagons/alkenes & reaction cycle triangles from triggering!)
            if char_pixels < max(150, int(area * 0.22)):
                continue
            ax_pad = max(18, int(W * 0.045))
            ay0, ay1 = max(0, y - ax_pad), min(H, y + h + ax_pad)
            ax0, ax1 = max(0, x - ax_pad), min(W, x + w + ax_pad)
            if np.count_nonzero(v_axes[ay0:ay1, ax0:ax1]) > 28 and np.count_nonzero(h_axes[ay0:ay1, ax0:ax1]) > 28:
                continue
            zones.append(
                (
                    float(round(max(0.0, x / float(W)), 5)),
                    float(round(max(0.0, y / float(H)), 5)),
                    float(round(min(1.0, (x + w) / float(W)), 5)),
                    float(round(min(1.0, (y + h) / float(H)), 5)),
                )
            )
        from .stroke_classifier import filter_stroke_zones_excluding_checkmarks

        true_cross, maskable_cross, kept_chk = filter_stroke_zones_excluding_checkmarks(
            rgb_image,
            zones,
            top_printed_cutoff_y=top_printed_cutoff_y,
        )
        if return_metadata:
            return {
                "crossouts": true_cross,
                "maskableCrossouts": maskable_cross,
                "keptCheckmarksOrDiagrams": kept_chk,
            }
        return true_cross
    except Exception:
        return {"crossouts": [], "maskableCrossouts": [], "keptCheckmarksOrDiagrams": []} if return_metadata else []


def box_overlaps_strikethrough(
    box: dict[str, Any],
    slash_zones: list[tuple[float, float, float, float]],
) -> bool:
    """Return True if an OCR observation/line box is genuinely struck through across its body."""
    if not slash_zones:
        return False
    bx0 = float(box.get("x", 0.0))
    by0 = float(box.get("top", box.get("y", 0.0)))
    bw = max(1e-4, float(box.get("w", 0.0)))
    bh = max(1e-4, float(box.get("h", 0.0)))
    bx1 = bx0 + bw
    by1 = by0 + bh
    bcx = bx0 + 0.5 * bw
    bcy = by0 + 0.5 * bh

    txt = str(box.get("text") or "").strip()
    if bx0 <= 0.28 and _CLEAN_LEFT_SUBQ_HEAD_RE.match(txt):
        head_x1 = min(bx1, bx0 + 0.14)
        head_hit = any(
            min(head_x1, sx1) - max(bx0, sx0) >= 0.035 and min(by1, sy1) - max(by0, sy0) >= 0.40 * bh
            for sx0, sy0, sx1, sy1 in slash_zones
        )
        if not head_hit:
            return False

    hit_w_sum = 0.0
    for sx0, sy0, sx1, sy1 in slash_zones:
        sw = sx1 - sx0
        sh = sy1 - sy0
        # Large multi-line slash box completely enclosing the line center
        if sw >= max(0.08, 0.55 * bw) and sh >= max(0.035, 0.75 * bh) and (sx0 - 0.004) <= bcx <= (sx1 + 0.004) and (sy0 - 0.004) <= bcy <= (sy1 + 0.004):
            return True
        ov_x = min(bx1, sx1 + 0.004) - max(bx0, sx0 - 0.004)
        ov_y = min(by1, sy1 + 0.004) - max(by0, sy0 - 0.004)
        if ov_x > 0 and ov_y >= 0.42 * bh:
            hit_w_sum += ov_x
            if ov_x >= max(0.068, 0.42 * bw) or hit_w_sum >= max(0.075, 0.48 * bw):
                return True
    return False


def detect_2d_compound_fraction_rois(rgb_image: Image.Image) -> list[dict[str, float]]:
    """
    Detect handwritten 3-tier / 4-tier compound ('fraction-over-fraction') math zones such as
    `tan^-1((58/13)/(4/13)) = 1.502` by finding a major horizontal vinculum that horizontally
    encompasses narrower sub-vincula directly above and/or below after ruled-line removal.
    """
    try:
        import cv2
        import numpy as np

        W, H = rgb_image.size
        if min(W, H) < 260:
            return []
        gray = np.asarray(rgb_image.convert("L"), dtype=np.uint8)
        bg_val = max(175.0, float(np.percentile(gray, 88)))
        pen = ((bg_val - gray.astype(np.float32)) >= 50.0).astype(np.uint8) * 255
        faint_all = ((bg_val - gray.astype(np.float32)) >= 24.0).astype(np.uint8) * 255
        ruled = cv2.morphologyEx(faint_all, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(80, W // 10), 2)))
        pen = cv2.bitwise_and(pen, cv2.bitwise_not(cv2.dilate(ruled, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))))
        pen[: int(H * 0.08), :] = 0
        pen[int(H * 0.90) :, :] = 0
        pen[:, : int(W * 0.05)] = 0
        pen[:, int(W * 0.81) :] = 0

        hbar_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, int(W * 0.020)), 1))
        hbars_img = cv2.morphologyEx(pen, cv2.MORPH_OPEN, hbar_k)
        n_hb, _lbl, hb_s, _ = cv2.connectedComponentsWithStats(
            cv2.dilate(hbars_img, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3)))
        )
        bars: list[tuple[float, float, float, float]] = []
        for hid in range(1, n_hb):
            bx, by, bw, bh, _ = hb_s[hid]
            if int(W * 0.020) <= bw <= int(W * 0.135) and bh <= max(12, int(H * 0.014)):
                bars.append((float(bx) / float(W), (float(by) + 0.5 * float(bh)) / float(H), float(bx + bw) / float(W), float(bw) / float(W)))

        rois: list[dict[str, float]] = []
        used_major: set[int] = set()
        for i, maj in enumerate(bars):
            mx0, my, mx1, mw = maj
            if mw < 0.055 or i in used_major:
                continue
            above_minors = [
                b for j, b in enumerate(bars)
                if j != i and b[3] <= mw * 0.78
                and 0.008 <= (my - b[1]) <= 0.026
                and (min(mx1, b[2]) - max(mx0, b[0])) >= 0.60 * b[3]
            ]
            below_minors = [
                b for j, b in enumerate(bars)
                if j != i and b[3] <= mw * 0.78
                and 0.008 <= (b[1] - my) <= 0.026
                and (min(mx1, b[2]) - max(mx0, b[0])) >= 0.60 * b[3]
            ]
            if (above_minors and below_minors) or len(above_minors) + len(below_minors) >= 2:
                used_major.add(i)
                stack = [maj, *above_minors, *below_minors]
                top_y = float(max(0.06, min(b[1] for b in stack) - 0.032))
                bot_y = float(min(0.92, max(b[1] for b in stack) + 0.032))
                left_x = float(max(0.06, mx0 - 0.24))
                right_x = float(min(0.80, mx1 + 0.24))
                rois.append(
                    {
                        "x": float(round(left_x, 5)),
                        "y": float(round(top_y, 5)),
                        "w": float(round(right_x - left_x, 5)),
                        "h": float(round(bot_y - top_y, 5)),
                        "fracX0": float(round(min(b[0] for b in stack), 5)),
                        "fracX1": float(round(max(b[2] for b in stack), 5)),
                        "majorBarY": float(round(my, 5)),
                        "barCount": float(len(stack)),
                    }
                )
        return rois
    except Exception:
        return []


def mask_crossed_out_boxes_for_vlm_png(
    img_bytes: bytes,
    crossed_boxes: list[tuple[float, float, float, float]] | list[list[float]],
) -> bytes:
    """
    Softly veil confirmed crossed-out student regions on the VLM grading copy (88% pale neutral fill
    + thin red-grey cross-out X) while leaving the UI display image untouched, preventing compact or
    cloud VLMs from reading struck-through equations as the student's active answer.
    """
    if not img_bytes or not crossed_boxes:
        return img_bytes
    try:
        from PIL import ImageDraw

        with Image.open(io.BytesIO(img_bytes)) as im:
            rgba = ImageOps.exif_transpose(im).convert("RGBA")
            W, H = rgba.size
            overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            for box in crossed_boxes:
                if len(box) < 4:
                    continue
                bx, by, bw_or_x1, bh_or_y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
                # Support both (x, y, w, h) and (x0, y0, x1, y1) when caller passes slash rectangles vs line boxes
                x0 = int(round(max(0.0, min(1.0, bx)) * W))
                y0 = int(round(max(0.0, min(1.0, by)) * H))
                x1 = int(round(max(0.0, min(1.0, bx + bw_or_x1)) * W))
                y1 = int(round(max(0.0, min(1.0, by + bh_or_y1)) * H))
                if x1 - x0 < 10 or y1 - y0 < 8:
                    continue
                draw.rectangle([x0, y0, x1, y1], fill=(244, 242, 240, 226), outline=(190, 120, 120, 185), width=2)
                draw.line([x0 + 3, y0 + 3, x1 - 3, y1 - 3], fill=(185, 95, 95, 175), width=2)
                draw.line([x0 + 3, y1 - 3, x1 - 3, y0 + 3], fill=(185, 95, 95, 175), width=2)
            out_rgb = Image.alpha_composite(rgba, overlay).convert("RGB")
            from .image_io import encode_pil_jpeg

            return encode_pil_jpeg(out_rgb, quality=88, optimize=True)
    except Exception:
        return img_bytes


def crop_upscaled_compound_fraction_png(img_bytes: bytes, roi: dict[str, Any], *, scale: float = 2.6) -> bytes:
    """Extract a high-resolution, contrast-sharpened PNG strip of a 4-tier compound-fraction equation ROI."""
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            W, H = rgb.size
            x0 = max(0, int(round(float(roi.get("x", 0.06)) * W)))
            y0 = max(0, int(round(float(roi.get("y", 0.10)) * H)))
            x1 = min(W, int(round((float(roi.get("x", 0.06)) + float(roi.get("w", 0.70))) * W)))
            y1 = min(H, int(round((float(roi.get("y", 0.10)) + float(roi.get("h", 0.10))) * H)))
            if (x1 - x0) < 40 or (y1 - y0) < 24:
                return b""
            crop = rgb.crop((x0, y0, x1, y1))
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            nw = min(1400, max(320, int(round(crop.width * scale))))
            nh = min(560, max(96, int(round(crop.height * scale))))
            up = ImageOps.autocontrast(crop.resize((nw, nh), resampling), cutoff=0.35).filter(
                ImageFilter.UnsharpMask(radius=1.1, percent=115, threshold=2)
            )
            buf = io.BytesIO()
            up.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return b""


def _remapped_words(
    words: Optional[list[dict[str, Any]]],
    *,
    y_offset: float,
    y_scale: float,
) -> list[dict[str, Any]]:
    """Remap word bounding boxes inside a cropped horizontal strip back to full-page normalized Y."""
    if not words:
        return []
    out: list[dict[str, Any]] = []
    for wd in words:
        out.append(
            {
                "text": str(wd.get("text") or ""),
                "x": round(max(0.0, min(1.0, float(wd.get("x", 0.0)))), 5),
                "y": round(max(0.0, min(1.0, y_offset + float(wd.get("y", 0.0)) * y_scale)), 5),
                "w": round(max(0.003, min(1.0, float(wd.get("w", 0.01)))), 5),
                "h": round(max(0.006, min(1.0, float(wd.get("h", 0.015)) * y_scale)), 5),
            }
        )
    return out


def encode_vision_image_bytes(rgb_image: Image.Image) -> bytes:
    """Fast Vision-ready image serialization via SIMD JPEG (5-8x faster than Python PNG)."""
    rgb = rgb_image.convert("RGB") if rgb_image.mode != "RGB" else rgb_image
    return encode_pil_jpeg(rgb, quality=95, optimize=False)


def recognize_vision_bytes_with_cjk_fallback(
    runtime: Any,
    img_bytes: bytes,
    *,
    include_words: bool = True,
    fast: bool = False,
    use_language_correction: bool = False,
    custom_words: Optional[list[str]] = None,
    allow_japanese: bool = False,
) -> list[dict[str, Any]]:
    """Run Vision OCR on encoded bytes and automatically retry with CJK languages if mojibake appears."""
    eng_only = (not _vocab_expects_cjk(custom_words)) and (allow_japanese is not True)
    obs = runtime.recognize_png(
        img_bytes,
        include_words=include_words,
        fast=fast,
        use_language_correction=use_language_correction,
        custom_words=custom_words,
        english_only=eng_only,
    )
    if eng_only and needs_cjk_vision_retry(obs):
        cjk_obs = runtime.recognize_png(
            img_bytes,
            include_words=include_words,
            fast=fast,
            use_language_correction=use_language_correction,
            custom_words=custom_words,
            english_only=False,
        )
        if cjk_obs and any(
            observation_has_authentic_chinese(str(o.get("text") or ""), float(o.get("confidence", 0.0) or 0.0))
            for o in cjk_obs
        ):
            return cjk_obs
    return obs


def observation_has_authentic_chinese(text: str, confidence: float = 0.0) -> bool:
    """Return True when a line shows genuine Chinese Hanzi rather than English math-stroke Kana noise."""
    s = (text or "").strip()
    if not s or _HAS_KANA_RE.search(s) or re.search(r"[戸畑辻込枠酎]", s):
        return False
    hanzi_count = len(re.findall(r"[\u4e00-\u9fff]", s))
    if hanzi_count >= 3:
        return True
    return bool(re.search(r"[\u4e00-\u9fff]{2,}", s)) and confidence >= 68.0


def needs_cjk_vision_retry(observations: list[dict[str, Any]]) -> bool:
    """Detect English-only Vision mojibake on standalone Chinese student scripts (excluding STEM symbols ±°²³·µ×÷)."""
    if not observations:
        return False
    joined = " ".join(str(o.get("text") or "") for o in observations)
    cyr_or_mojibake = len(
        re.findall(r"[\u0400-\u04ff\u0100-\u017f‡žŸ¡¢£¤¥¦§¨©ª«¬®¯´¶¸¹º»¼½¾¿À-ÖØ-öø-ÿ]", joined)
    )
    if cyr_or_mojibake >= 3:
        return True
    confs = [float(o.get("confidence", 0.0) or 0.0) for o in observations if float(o.get("confidence", 0.0) or 0.0) > 0.0]
    mean_conf = (sum(confs) / len(confs)) if confs else 0.0
    if len(observations) >= 2 and mean_conf > 0.0 and mean_conf < 54.0:
        ascii_words = len(re.findall(r"\b[A-Za-z]{3,}\b", joined))
        if ascii_words < len(observations):
            return True
    return False


def band_accepts_horizontal_box(box: dict[str, Any], band: list[dict[str, Any]], y_tol: float) -> bool:
    """Reject stacking boxes vertically into the same horizontal band when they occupy overlapping x-spans."""
    bx0, br, bcy, bh = box["x"], box["right"], box["cy"], box["h"]
    bw = max(0.002, box["w"])
    for item in band:
        ix0, ir = item["x"], item["right"]
        iw = max(0.002, item["w"])
        ov_x = min(br, ir) - max(bx0, ix0)
        min_w = min(bw, iw)
        if ov_x > max(0.008, min_w * 0.25):
            is_dup = (ov_x > min_w * 0.80) and (abs(bcy - item["cy"]) <= min(bh, item["h"]) * 0.22)
            if not is_dup:
                return False
    nearest = min(
        band,
        key=lambda b: min(abs(bx0 - b["right"]), abs(b["x"] - br), abs(bx0 - b["x"])),
    )
    return abs(bcy - nearest["cy"]) <= y_tol


def normalize_illumination_and_faint_ink_rgb(rgb_image: Image.Image) -> Image.Image:
    """
    Flatten uneven smartphone camera shadows, attenuate colored blue/cyan notebook rules,
    and amplify faint HB pencil strokes in shadowed regions while leaving clean scans untouched.
    """
    rgb = rgb_image.convert("RGB") if rgb_image.mode != "RGB" else rgb_image
    w, h = rgb.size
    if min(w, h) < 64:
        return rgb_image
    try:
        import cv2
        import numpy as np
    except Exception:
        return rgb_image

    scale = min(1.0, 420.0 / float(max(w, h)))
    sw = max(32, int(round(w * scale)))
    sh = max(32, int(round(h * scale)))
    arr = np.asarray(rgb, dtype=np.uint8)
    small = arr if scale >= 0.99 else cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
    small_g = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32)
    dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    small_bg = cv2.GaussianBlur(cv2.dilate(small_g, dil_k), (0, 0), sigmaX=16.0, sigmaY=16.0)

    bg_spread = float(np.percentile(small_bg, 95) - np.percentile(small_bg, 10))
    ink_contrast = float(np.percentile(small_bg, 50) - np.percentile(small_g, 0.4))
    ch_diff = small[:, :, 2].astype(np.float32) - small[:, :, 0].astype(np.float32)
    blue_rule_excess = float(np.percentile(ch_diff, 92))
    if bg_spread < 18.0 and ink_contrast >= 95.0 and blue_rule_excess < 18.0:
        return rgb_image

    bg_full = cv2.resize(small_bg, (w, h), interpolation=cv2.INTER_LINEAR)
    arr_f = arr.astype(np.float32)
    r_ch = arr_f[:, :, 0]
    g_ch = arr_f[:, :, 1]
    b_ch = arr_f[:, :, 2]
    lum = 0.299 * r_ch + 0.587 * g_ch + 0.114 * b_ch

    # Suppress colored blue/cyan notebook lines while preserving genuine dark pen ink
    if blue_rule_excess >= 16.0:
        rule_mask = ((b_ch - r_ch) >= 16.0) & ((b_ch - g_ch) >= 5.0) & (lum > bg_full * 0.55)
        if np.any(rule_mask):
            for c_idx in range(3):
                ch = arr_f[:, :, c_idx]
                ch[rule_mask] = bg_full[rule_mask]

    gain = 248.0 / np.maximum(bg_full, 36.0)
    norm = np.clip(arr_f * gain[:, :, None], 0.0, 255.0)
    if ink_contrast < 95.0 or bg_spread >= 18.0:
        boost = 1.48 if ink_contrast < 82.0 else 1.24
        delta = np.maximum(0.0, 248.0 - norm)
        norm = np.clip(250.0 - delta * boost, 0.0, 255.0)
    return Image.fromarray(norm.astype(np.uint8), mode="RGB")


def _canon_roman_subpart(raw: str) -> str:
    s = raw.lower().replace("|", "i").replace("1", "i").replace("l", "i")
    if s in {"i", "ii", "iii", "iv", "v", "vi"}:
        return s
    return raw.lower()


def normalize_handwritten_ocr_line(
    text: str,
    *,
    custom_words: Optional[list[str]] = None,
) -> str:
    """
    Canonicalize common cross-font serif/cursive OCR confusions without mutating valid math/prose:
    - Dotless 'ı' and Unicode ligatures, Cyrillic-in-Latin homoglyphs
    - Leading question/subpart prefixes ('fla)li)' -> '1(a)(i)', 'lalii)' -> '1(a)(ii)', '(Ib)' -> '1(b)', '2la)' -> '2(a)', '1(a)(1)' -> '1(a)(i)')
    - Dotted cursive acronyms ('.M.A.R' -> 'MAR') & single-glyph uppercase vocab restoration ('MOR' -> 'MDR')
    """
    s = (text or "").translate(_UNICODE_LIGATURES_XLATE)
    if not s.strip():
        return s

    # Repair Cyrillic homoglyphs mixed into English/STEM lines
    if re.search(r"[A-Za-z0-9]", s) and re.search(r"[\u0400-\u04ff]", s):
        s = re.sub(r"(?i)\bтето[rг][yу]\b", "memory", s)
        s = re.sub(
            r"\S+",
            lambda m: m.group(0).translate(_LATIN_CYRILLIC_LOOKALIKES)
            if re.search(r"[\u0400-\u04ff]", m.group(0))
            else m.group(0),
            s,
        )

    # Leading question / subpart label canonicalization
    s = re.sub(
        r"^\s*[fIlLt|!]\s*[l(|]?\s*([a-h])\s*[l)|]\s*[l(|]\s*([ivx1l|]{1,3})\s*\)(?=\s|$|:)",
        lambda m: f"1({m.group(1).lower()})({_canon_roman_subpart(m.group(2))})",
        s,
    )
    s = re.sub(
        r"^\s*[fIl|1]\s*([a-h])\s*[l|]\s*(i{1,3}|iv|v)\s*\)(?=\s|$|:)",
        lambda m: f"1({m.group(1).lower()})({m.group(2).lower()})",
        s,
    )
    s = re.sub(
        r"^\s*[fIlLt|!]\s*[l(|]?\s*([a-h])\s*\)\s*(?:\(\s*([ivx1l|]{1,3})\s*\))?(?=\s|$|:)",
        lambda m: (
            f"1({m.group(1).lower()})({_canon_roman_subpart(m.group(2))})"
            if m.group(2)
            else f"1({m.group(1).lower()})"
        ),
        s,
    )
    s = re.sub(
        r"^\s*[fIlLt|!]\s*([a-h])\s*\(\s*([ivx1l|]{1,3})\s*\)(?=\s|$|:)",
        lambda m: f"1({m.group(1).lower()})({_canon_roman_subpart(m.group(2))})",
        s,
    )
    s = re.sub(
        r"^\s*\(\s*[Il|]\s*([a-h])\s*\)(?=\s|$|:)",
        lambda m: f"1({m.group(1).lower()})",
        s,
    )
    s = re.sub(
        r"^\s*([1-9])\s*[l|]\s*([a-h])\s*\)(?:\s*\(\s*([ivx1l|]{1,3})\s*\))?(?=\s|$|:)",
        lambda m: (
            f"{m.group(1)}({m.group(2).lower()})({_canon_roman_subpart(m.group(3))})"
            if m.group(3)
            else f"{m.group(1)}({m.group(2).lower()})"
        ),
        s,
    )
    s = re.sub(
        r"^\s*([1-9])\s*\(\s*([a-h])\s*\)\s*(?:\(\s*[1l|]\s*\)|[l|]\s*(i{1,3}|iv|v)\s*\))(?=\s|$|:)",
        lambda m: f"{m.group(1)}({m.group(2).lower()})({m.group(3) if m.group(3) else 'i'})",
        s,
    )
    s = re.sub(
        r"^\s*([1-9])\s*\(\s*([a-h])\s*\)\s+\(\s*(i{1,3}|iv|v)\s*\)(?=\s|$|:)",
        r"\1(\2)(\3)",
        s,
    )
    s = re.sub(
        r"^\s*([1-9])\s*([a-h])\s*\(\s*(i{1,3}|iv|v)\s*\)(?=\s|$|:)",
        r"\1(\2)(\3)",
        s,
    )
    s = re.sub(r"^\s*([1-9])\s*\(\s*6\s*\)(?=\s+[A-Za-z])", r"\1(b)", s)
    s = re.sub(r"^(\s*(?:Q\s*)?[1-9][0-9]?)\s*（([a-zA-Z0-9]{1,3})）", r"\1(\2)", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:^|(?<=[.!?]\s))Ihe(?=\s+[a-z])", "The", s)

    # Collapse dotted cursive uppercase acronyms ('.M.A.R' -> 'MAR', '.MD.R' -> 'MDR')
    s = re.sub(
        r"(?:^|(?<=\s))\.?([A-Z]{1,2})\.([A-Z]{1,2})(?:\.([A-Z]{1,2}))?\.?(?=\s|$|[,.;:)])",
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}",
        s,
    )

    eff_vocab = custom_words if custom_words is not None else get_active_ocr_vocabulary()
    upper_vocab = {str(w).strip() for w in (eff_vocab or ()) if str(w).strip().isupper() and str(w).strip().isalpha() and 3 <= len(str(w).strip()) <= 6}
    if upper_vocab:
        def _repair_acronym(match: re.Match[str]) -> str:
            tok = match.group(0)
            if tok in upper_vocab or tok in _COMMON_UPPER_STOP:
                return tok
            cands = []
            for cand in upper_vocab:
                if len(cand) != len(tok):
                    continue
                diffs = [(a, b) for a, b in zip(tok, cand) if a != b]
                if len(diffs) == 1 and diffs[0] in _OCR_ACRONYM_CONFUSION_PAIRS:
                    cands.append(cand)
            return cands[0] if len(cands) == 1 else tok

        s = re.sub(r"\b[A-Z0-9]{3,6}\b", _repair_acronym, s)
    return s
