# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
v4.5.1 Chemistry & Scientific Graphics Engine:
1. Extracts embedded raster & vector chemical/graph target diagrams directly from Mark Scheme table cells.
2. Analyzes born-digital stylus vector topology for organic skeletal & displayed structures (double-bond C=O
   pairs, heteroatom loops, terminal alkyl chain segments, full 2D structure bounding boxes).
3. Builds high-clarity RGB crops and color-bannered [Official Mark Scheme Target] vs [Student Drawn Answer]
   comparison cards so fine chemical bonds, curly arrows, lone pairs, dipoles, and steep terminal alkyl
   segments are never blurred or misread.
"""

from __future__ import annotations

import base64
import io
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .utils import import_pymupdf as _import_pymupdf


_CHEM_OR_GRAPHIC_PROMPT_RE = re.compile(
    r"(?i)(?:\b(?:draw\s+(?:the|a|an|two|three)?\s*(?:skeletal|displayed|structural|stereoisomer|geometrical|optical|isomer|structure|formula|repeat\s+unit|section\s+of|polymer|shape|orbital|diagram|mechanism|dot[\s\-]*and[\s\-]*cross)|"
    r"skeletal\s+(?:formula|structure)|displayed\s+formula|structural\s+(?:formula|isomers?)|"
    r"stereoisomers?|geometrical\s+isomers?|optical\s+isomers?|cis[\s/\-]*trans|repeat\s+units?|"
    r"complete\s+fig\.?\s*\d+(?:\.\d+)?\s+to\s+show\s+(?:the|this)?\s*mechanism|"
    r"curly\s+arrows?|lone\s+pairs?|dipoles?|dot[\s\-]*and[\s\-]*cross|"
    r"sketch\s+(?:on\s+fig|the\s+shape|a\s+graph|the\s+curve)|annotate\s+fig\.?\s*\d|"
    r"two\s+ester\s+links|rest\s+of\s+structure\s+correct)\b)"
)

_GARBLED_BOND_OCR_LINE_RE = re.compile(
    r"^(?:[O0oθΘIl1|/\\\-_=+~〜ㆀії।,:;.'\"`()\s]{1,14}|11\s*[-–]?\s*kon|[Il1]{1,3}\s*[-–]\s*[A-Za-z]{1,4})$",
    re.IGNORECASE,
)


def _norm_q_key(raw: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(raw or "").strip().lower())


def is_chemistry_or_diagram_graphic_question(
    question_stem: str = "",
    criteria: str = "",
    command_word: str = "",
    *,
    zone_info: Optional[dict[str, Any]] = None,
    has_reference_graphic: bool = False,
) -> bool:
    """Return True when a sub-question expects or contains a drawn chemical structure, mechanism, curve, or diagram."""
    if has_reference_graphic:
        return True
    blob = f"{question_stem or ''}\n{criteria or ''}"
    if _CHEM_OR_GRAPHIC_PROMPT_RE.search(blob):
        return True
    if str(command_word or "").strip() == "Diagram / Table":
        if not re.search(r"(?i)\b(?:complete\s+table|table\s+\d|truth\s+table|trace\s+table)\b", blob):
            return True
    if isinstance(zone_info, dict):
        f_box = zone_info.get("freehandUnionBox")
        if isinstance(f_box, (list, tuple)) and len(f_box) >= 4:
            fw = float(f_box[2]) - float(f_box[0])
            fh = float(f_box[3]) - float(f_box[1])
            ocr_chars = int(zone_info.get("studentOcrAlnumCount", 99) or 0)
            stroke_cnt = int(zone_info.get("inkStrokeCount", 0) or 0)
            has_sci_diag_context = bool(
                re.search(
                    r"(?i)\b(?:compound|molecule|organic|ester|alkene|alkane|alcohol|carbonyl|ketone|aldehyde|carboxylic|amine|amide|nitrile|benzene|phenol|polymer|isomer|(?:skeletal|displayed|structural|molecular|empirical|chemical)\s+formula|structure|mechanism|diagram|fig\.?\s*\d|sketch|draw|bond|orbital|dipoles?|arrows?)\b",
                    blob,
                )
            )
            if has_sci_diag_context and fw >= 0.24 and fh >= 0.065 and stroke_cnt >= 4 and ocr_chars <= 10:
                return True
    return False


def is_noisy_ocr_on_drawn_structure(ocr_text: str) -> bool:
    """
    Detect garbage character hallucinations emitted when text-only OCR engines try to read
    skeletal zigzag chemical bonds (e.g. 'O \\n 11 -Kon \\n θ' or 'ㆀ \\n O').
    """
    raw = (ocr_text or "").strip()
    if not raw:
        return True
    if re.search(r"(?i)\[(?:Structure/Mechanism|Diagram|Chart/Graph|Flowchart|Table)\]", raw):
        return False
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines or len(lines) > 6:
        return False
    alnum = re.findall(r"[A-Za-z0-9]", raw)
    if len(alnum) > 14:
        return False
    if all(_GARBLED_BOND_OCR_LINE_RE.match(ln) for ln in lines):
        return True
    words = re.findall(r"[A-Za-z]{4,}", raw)
    valid_chem = {
        "ch3ch2", "cooh", "cooch", "ester", "hydrolysis", "oxidation", "reduction",
        "alkene", "alkane", "alcohol", "ketone", "aldehyde", "carboxylic", "amine",
        "amide", "nitrile", "benzene", "phenol", "polymer", "catalyst",
    }
    if not any(any(vc in w.lower() for vc in valid_chem) for w in words) and len(alnum) <= 9:
        if any(ch in raw for ch in ("θ", "ㆀ", "〜", "ії")) or re.search(r"(?i)\b11\s*[-–]?\s*kon\b", raw):
            return True
    return False


def extract_mark_scheme_cell_graphics(
    pdf_bytes: bytes,
    *,
    dpi: int = 220,
    max_pages: int = 40,
) -> dict[str, str]:
    """
    Extract embedded target diagrams (skeletal organic structures, mechanisms, Maxwell-Boltzmann
    curves, orbital shapes, graphs) from Mark Scheme `Question | Answer | Marks` table cells.
    Returns `{normalized_question_key: base64_png_str}`.
    """
    if not pdf_bytes:
        return {}
    try:
        fitz = _import_pymupdf()
    except Exception:
        return {}

    graphics_by_q: dict[str, str] = {}
    q_label_re = re.compile(r"^\s*(?:Q(?:uestion)?\s*)?([1-9][0-9]?(?:\s*\([a-hivx0-9]+\))*)\s*$", re.IGNORECASE)

    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            for p_idx in range(min(len(doc), max_pages)):
                page = doc[p_idx]
                txt = page.get_text("text") or ""
                if "Question" not in txt or ("Answer" not in txt and "Marks" not in txt):
                    continue
                # Skip CAIE 'Annotation | Meaning' stamp legend pages on preamble sheets
                if "Annotation" in txt and "Meaning" in txt and "correct point" in txt.lower():
                    continue
                if not hasattr(page, "find_tables"):
                    continue
                try:
                    tabs = page.find_tables()
                    tables = list(getattr(tabs, "tables", []) or [])
                except Exception:
                    continue
                if not tables:
                    continue

                raw_imgs = []
                if hasattr(page, "get_image_info"):
                    for im in (page.get_image_info() or []):
                        bb = im.get("bbox")
                        if not bb or len(bb) < 4:
                            continue
                        iw = float(bb[2]) - float(bb[0])
                        ih = float(bb[3]) - float(bb[1])
                        if iw >= 34.0 and ih >= 18.0:
                            raw_imgs.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])))

                raw_draws = page.get_drawings() or []
                pw = max(1.0, float(page.rect.width))
                ph = max(1.0, float(page.rect.height))

                for tbl in tables:
                    try:
                        ext = tbl.extract() or []
                        t_rows = list(getattr(tbl, "rows", []) or [])
                    except Exception:
                        continue
                    if len(t_rows) < 2 or len(ext) != len(t_rows):
                        continue
                    hdr_joined = " ".join(str(c or "") for c in ext[0]).lower()
                    if "annotation" in hdr_joined and "meaning" in hdr_joined:
                        continue

                    cur_q_norm = ""
                    for r_idx, row_obj in enumerate(t_rows):
                        row_cells_txt = ext[r_idx] if r_idx < len(ext) else []
                        q_raw = re.sub(r"\s+", "", str(row_cells_txt[0] if row_cells_txt else "").strip())
                        if q_raw and q_raw.lower() != "question":
                            m_q = q_label_re.match(q_raw)
                            if m_q:
                                cur_q_norm = _norm_q_key(m_q.group(1))
                        if not cur_q_norm or cur_q_norm in graphics_by_q:
                            continue

                        rb = row_obj.bbox
                        rx0, ry0, rx1, ry1 = float(rb[0]), float(rb[1]), float(rb[2]), float(rb[3])
                        if (ry1 - ry0) < 20.0:
                            continue

                        # Determine Answer column x-interval (between Question col0 and Marks last col)
                        cells_meta = [c for c in (getattr(row_obj, "cells", []) or []) if c is not None]
                        ans_x0 = rx0 + 48.0
                        ans_x1 = rx1 - 32.0
                        if len(cells_meta) >= 3:
                            ans_x0 = float(cells_meta[0][2]) - 2.0
                            ans_x1 = float(cells_meta[-1][0]) + 2.0

                        matched_rects: list[tuple[float, float, float, float]] = []
                        for ix0, iy0, ix1, iy1 in raw_imgs:
                            icx = 0.5 * (ix0 + ix1)
                            icy = 0.5 * (iy0 + iy1)
                            if (ans_x0 - 4.0) <= icx <= (ans_x1 + 4.0) and (ry0 - 4.0) <= icy <= (ry1 + 4.0):
                                matched_rects.append((ix0, iy0, ix1, iy1))

                        # Also check non-table vector diagrams inside the Answer cell (excluding inner sub-table borders)
                        if not matched_rects and raw_draws:
                            diag_rects: list[tuple[float, float, float, float]] = []
                            slanted_or_curve = 0
                            for dr in raw_draws:
                                dr_r = dr.get("rect")
                                items = dr.get("items") or []
                                if dr_r is None or not items:
                                    continue
                                dx0, dy0, dx1, dy1 = float(dr_r[0]), float(dr_r[1]), float(dr_r[2]), float(dr_r[3])
                                dw, dh = dx1 - dx0, dy1 - dy0
                                if dx0 < ans_x0 + 3.0 or dx1 > ans_x1 - 3.0 or dy0 < ry0 + 3.0 or dy1 > ry1 - 3.0:
                                    continue
                                if dw > (ans_x1 - ans_x0) * 0.82 or (dw < 1.5 and dh < 1.5):
                                    continue
                                has_curve_or_slant = False
                                for it in items:
                                    if not it:
                                        continue
                                    if it[0] == "c":
                                        has_curve_or_slant = True
                                        break
                                    if it[0] == "l" and len(it) >= 3:
                                        p0, p1 = it[1], it[2]
                                        if abs(float(p1.x) - float(p0.x)) >= 3.0 and abs(float(p1.y) - float(p0.y)) >= 3.0:
                                            has_curve_or_slant = True
                                            break
                                if has_curve_or_slant:
                                    slanted_or_curve += 1
                                    diag_rects.append((dx0, dy0, dx1, dy1))
                            if slanted_or_curve >= 6 and diag_rects:
                                ux0 = min(r[0] for r in diag_rects)
                                uy0 = min(r[1] for r in diag_rects)
                                ux1 = max(r[2] for r in diag_rects)
                                uy1 = max(r[3] for r in diag_rects)
                                if (ux1 - ux0) >= 36.0 and (uy1 - uy0) >= 20.0:
                                    matched_rects.append((ux0, uy0, ux1, uy1))

                        if matched_rects:
                            gx0 = max(0.0, min(r[0] for r in matched_rects) - 6.0)
                            gy0 = max(0.0, min(r[1] for r in matched_rects) - 6.0)
                            gx1 = min(pw, max(r[2] for r in matched_rects) + 6.0)
                            gy1 = min(ph, max(r[3] for r in matched_rects) + 6.0)
                            clip_rect = fitz.Rect(gx0, gy0, gx1, gy1)
                            pix = page.get_pixmap(dpi=dpi, clip=clip_rect, alpha=False)
                            if pix.width >= 32 and pix.height >= 16:
                                png_bytes = pix.tobytes("png")
                                graphics_by_q[cur_q_norm] = base64.b64encode(png_bytes).decode("ascii")
    except Exception:
        return graphics_by_q

    return graphics_by_q


def compute_boxes_union(
    boxes: Iterable[tuple[float, float, float, float]],
) -> Optional[tuple[float, float, float, float]]:
    """Return `(x0, y0, x1, y1)` union across normalized `(x0, y0, x1, y1)` boxes."""
    valid = [
        (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        for b in (boxes or [])
        if len(b) >= 4 and float(b[2]) > float(b[0]) and float(b[3]) > float(b[1])
    ]
    if not valid:
        return None
    return (
        round(min(b[0] for b in valid), 5),
        round(min(b[1] for b in valid), 5),
        round(max(b[2] for b in valid), 5),
        round(max(b[3] for b in valid), 5),
    )


def analyze_vector_chemical_structure_topology(
    zone_strokes: list[tuple[float, float, float, float]],
) -> dict[str, Any]:
    """
    Fast (<0.5 ms) geometric topology analysis of born-digital vector stylus strokes inside
    a chemistry structure / diagram zone. Identifies overall 2D span, vertical C=O double-bond
    parallel pairs, heteroatom 'O' loops, and left/right terminal alkyl branch spans.
    """
    union = compute_boxes_union(zone_strokes)
    if union is None or len(zone_strokes) < 3:
        return {}

    ux0, uy0, ux1, uy1 = union
    x_span = round(ux1 - ux0, 4)
    y_span = round(uy1 - uy0, 4)
    if x_span < 0.12 or y_span < 0.04:
        return {}

    # 1. Detect near-vertical parallel double-bond pairs (e.g. C=O carbonyl double bonds '||')
    vert_stems: list[tuple[int, float, float, float, float]] = []
    for idx, (x0, y0, x1, y1) in enumerate(zone_strokes):
        bw = x1 - x0
        bh = y1 - y0
        if bw <= 0.026 and bh >= 0.028 and bh >= bw * 1.8:
            vert_stems.append((idx, 0.5 * (x0 + x1), y0, y1, bh))

    used_stem_ids: set[int] = set()
    carbonyl_pairs_x: list[float] = []
    vert_stems.sort(key=lambda t: t[1])
    for i in range(len(vert_stems)):
        id_a, cx_a, y0_a, y1_a, h_a = vert_stems[i]
        if id_a in used_stem_ids:
            continue
        for j in range(i + 1, len(vert_stems)):
            id_b, cx_b, y0_b, y1_b, h_b = vert_stems[j]
            if id_b in used_stem_ids:
                continue
            dx = abs(cx_b - cx_a)
            y_ov = min(y1_a, y1_b) - max(y0_a, y0_b)
            if 0.004 <= dx <= 0.034 and y_ov >= 0.52 * min(h_a, h_b):
                used_stem_ids.update([id_a, id_b])
                carbonyl_pairs_x.append(round(0.5 * (cx_a + cx_b), 4))
                break

    # 2. Detect compact closed heteroatom loops (handwritten 'O' atoms)
    o_loops: list[tuple[float, float]] = []
    for idx, (x0, y0, x1, y1) in enumerate(zone_strokes):
        if idx in used_stem_ids:
            continue
        bw = x1 - x0
        bh = y1 - y0
        if 0.014 <= bw <= 0.056 and 0.016 <= bh <= 0.056 and 0.42 <= (bw / max(bh, 1e-5)) <= 2.35:
            o_loops.append((round(0.5 * (x0 + x1), 4), round(0.5 * (y0 + y1), 4)))

    # Classify carbonyl '=O' loops (near top/bottom of a C=O double-bond pair) vs in-chain '-O-' loops
    carbonyl_o_count = 0
    in_chain_o_x: list[float] = []
    for ox, _oy in o_loops:
        if any(abs(ox - cpx) <= 0.036 for cpx in carbonyl_pairs_x):
            carbonyl_o_count += 1
        else:
            in_chain_o_x.append(ox)

    # Greedily pair each C=O double bond 1-to-1 with its own distinct closed in-chain '-O-' loop
    avail_in_chain_ox = sorted(in_chain_o_x)
    paired_ester_links = 0
    for cpx in sorted(carbonyl_pairs_x):
        best_idx = -1
        best_dx = 999.0
        for oi, cand_ox in enumerate(avail_in_chain_ox):
            dx = abs(cand_ox - cpx)
            if 0.012 <= dx <= 0.145 and dx < best_dx:
                best_dx = dx
                best_idx = oi
        if best_idx >= 0:
            paired_ester_links += 1
            avail_in_chain_ox.pop(best_idx)

    anchor_xs = sorted([*carbonyl_pairs_x, *in_chain_o_x])
    left_branch_span = round(max(0.0, (min(anchor_xs) - ux0)), 4) if anchor_xs else 0.0
    right_branch_span = round(max(0.0, (ux1 - max(anchor_xs))), 4) if anchor_xs else 0.0

    left_branch_strokes = (
        sum(1 for (x0, _y0, x1, _y1) in zone_strokes if 0.5 * (x0 + x1) < min(anchor_xs) - 0.012)
        if anchor_xs
        else 0
    )
    right_branch_strokes = (
        sum(1 for (x0, _y0, x1, _y1) in zone_strokes if 0.5 * (x0 + x1) > max(anchor_xs) + 0.012)
        if anchor_xs
        else 0
    )

    parts = [
        f"{len(zone_strokes)} student vector strokes spanning x={ux0:.3f}..{ux1:.3f} (width={x_span:.3f}), y={uy0:.3f}..{uy1:.3f} (height={y_span:.3f})"
    ]
    if carbonyl_pairs_x:
        parts.append(
            f"{len(carbonyl_pairs_x)} parallel vertical double-bond C=O group(s) at x≈{', '.join(f'{v:.2f}' for v in carbonyl_pairs_x)} "
            f"with {len(in_chain_o_x)} closed in-chain '-O-' loop(s) ({paired_ester_links} paired -C(=O)-O- ester link(s))"
        )
    if left_branch_span >= 0.05:
        parts.append(f"left terminal alkyl branch spanning Δx={left_branch_span:.3f} ({left_branch_strokes} stroke(s) left of x={min(anchor_xs):.2f})")
    if right_branch_span >= 0.05:
        parts.append(f"right terminal alkyl branch spanning Δx={right_branch_span:.3f} ({right_branch_strokes} stroke(s) right of x={max(anchor_xs):.2f})")

    return {
        "strokeCount": len(zone_strokes),
        "unionBox": union,
        "xSpan": x_span,
        "ySpan": y_span,
        "carbonylDoubleBondCount": len(carbonyl_pairs_x),
        "carbonylOxCount": carbonyl_o_count,
        "inChainOxCount": len(in_chain_o_x),
        "pairedEsterLinkCount": paired_ester_links,
        "leftTerminalSpan": left_branch_span,
        "rightTerminalSpan": right_branch_span,
        "summary": "; ".join(parts),
    }


@lru_cache(maxsize=4)
def _load_banner_font(size: int = 18) -> Any:
    for p in (
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/SFNS.ttf",
    ):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                continue
    if hasattr(ImageFont, "load_default"):
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()
    return None


def prepare_high_clarity_graphic_crop(
    student_crop_bytes: bytes,
    *,
    ms_reference_b64: str = "",
    question_label: str = "",
    max_width: int = 1680,
) -> bytes:
    """
    Prepare a razor-sharp RGB image for chemistry/diagram grading (preserving fine double-bond
    gaps, lone pairs, dipoles, and steep terminal alkyl strokes). When `ms_reference_b64` is
    available, builds a two-panel labeled comparison card:
      - Top (navy header): OFFICIAL MARK SCHEME TARGET DIAGRAM (REFERENCE ONLY)
      - Bottom (emerald header): STUDENT HANDWRITTEN ANSWER (GRADE THIS DRAWING)
    """
    try:
        resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
        with Image.open(io.BytesIO(student_crop_bytes)) as s_im:
            s_rgb = ImageOps.exif_transpose(s_im).convert("RGB")

        sw, sh = s_rgb.size
        if sw < 1100:
            up_scale = min(2.2, 1280.0 / max(1.0, float(sw)))
            s_rgb = s_rgb.resize((max(1, int(round(sw * up_scale))), max(1, int(round(sh * up_scale)))), resampling)
        elif sw > max_width:
            dn_scale = float(max_width) / float(sw)
            s_rgb = s_rgb.resize((max(1, int(round(sw * dn_scale))), max(1, int(round(sh * dn_scale)))), resampling)

        s_rgb = ImageOps.autocontrast(s_rgb, cutoff=0.2).filter(
            ImageFilter.UnsharpMask(radius=1.05, percent=115, threshold=2)
        )

        from .image_io import encode_pil_jpeg
        if not ms_reference_b64:
            return encode_pil_jpeg(s_rgb, quality=90, subsampling=0, optimize=True)

        ref_bytes = base64.b64decode(ms_reference_b64)
        with Image.open(io.BytesIO(ref_bytes)) as r_im:
            r_rgb = r_im.convert("RGB")

        target_w = max(960, s_rgb.width)
        # Scale reference diagram comfortably (~52% of card width, capped height) so both are crystal clear
        desired_rw = min(int(target_w * 0.62), max(380, r_rgb.width * 2))
        r_scale = desired_rw / max(1.0, float(r_rgb.width))
        r_resized = r_rgb.resize(
            (max(1, int(round(r_rgb.width * r_scale))), max(1, int(round(r_rgb.height * r_scale)))),
            resampling,
        )

        banner_h = 34
        pad = 14
        gap = 14
        q_tag = f" — Q{question_label}" if question_label else ""

        top_box_h = banner_h + r_resized.height + pad * 2
        bot_box_h = banner_h + s_rgb.height + pad * 2
        canvas_w = target_w + pad * 2
        canvas_h = top_box_h + gap + bot_box_h + pad * 2

        canvas = Image.new("RGB", (canvas_w, canvas_h), (244, 246, 250))
        draw = ImageDraw.Draw(canvas)
        font = _load_banner_font(17)

        # Panel 1: Official Mark Scheme Target Reference
        p1_x0, p1_y0 = pad, pad
        p1_x1, p1_y1 = canvas_w - pad, pad + top_box_h
        draw.rectangle([p1_x0, p1_y0, p1_x1, p1_y1], fill=(255, 255, 255), outline=(30, 64, 175), width=3)
        draw.rectangle([p1_x0, p1_y0, p1_x1, p1_y0 + banner_h], fill=(30, 64, 175))
        draw.text(
            (p1_x0 + 12, p1_y0 + 7),
            f"OFFICIAL MARK SCHEME TARGET DIAGRAM{q_tag} (REFERENCE ONLY — NOT STUDENT WORK)",
            fill=(255, 255, 255),
            font=font,
        )
        rx_paste = p1_x0 + max(12, (target_w - r_resized.width) // 2)
        canvas.paste(r_resized, (rx_paste, p1_y0 + banner_h + pad))

        # Panel 2: Student Handwritten / Drawn Answer
        p2_x0, p2_y0 = pad, p1_y1 + gap
        p2_x1, p2_y1 = canvas_w - pad, p2_y0 + bot_box_h
        draw.rectangle([p2_x0, p2_y0, p2_x1, p2_y1], fill=(255, 255, 255), outline=(5, 150, 105), width=3)
        draw.rectangle([p2_x0, p2_y0, p2_x1, p2_y0 + banner_h], fill=(5, 150, 105))
        draw.text(
            (p2_x0 + 12, p2_y0 + 7),
            f"STUDENT HANDWRITTEN / DRAWN ANSWER{q_tag} (GRADE THIS DRAWING)",
            fill=(255, 255, 255),
            font=font,
        )
        sx_paste = p2_x0 + max(0, (target_w - s_rgb.width) // 2)
        canvas.paste(s_rgb, (sx_paste, p2_y0 + banner_h + pad))

        return encode_pil_jpeg(canvas, quality=90, subsampling=0, optimize=True)
    except Exception:
        return student_crop_bytes
