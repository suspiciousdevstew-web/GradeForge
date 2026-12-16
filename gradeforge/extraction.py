from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional, Tuple

from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

from .config import LOCAL_TESSDATA_DIR, MAX_PDF_PAGES, TESSERACT_TIMEOUT_SECONDS
from .extraction_pdf_math import (  # noqa: F401
    _DANGLING_SOFT_WRAP_END_RE,
    _DETACHED_SUBSCRIPT_LINE_RE,
    _FORMULA_HOST_LINE_RE,
    _NEW_CRITERION_SUBLINE_RE,
    _PDF_SYMBOL_PUA_XLATE,
    _TABLE_CELL_BULLET_PUA_RE,
    _classify_vector_node_shape,
    _collect_pdf_math_spans_and_bars,
    _dist_point_to_segment,
    _dist_to_rect,
    _extract_docx,
    _extract_paragraph_runs_docx,
    _extract_pdf_vector_graphics_summary,
    _format_table_rows_preserving_columns,
    _order_non_table_pdf_blocks,
    _page_has_embedded_graphics,
    _pt_xy,
    _reconstruct_2d_math_in_pdf_table_rows,
    _reconstruct_2d_math_in_rect,
    _translate_pdf_symbol_pua,
    normalize_mathtype_inequality_glyphs,
)
from .logging_utils import log
from .utils import import_pymupdf as _import_pymupdf
from .ocr_enhance import (
    apple_vision_available,
    deskew_grayscale_image,
    estimate_ink_ratio,
    estimate_writing_zone_ink_ratio,
    extract_domain_ocr_vocabulary,
    orient_and_deskew_rgb,
    orient_and_split_spread_rgb,
    prepare_rgb_for_vision,
    rapidocr_available,
    reconstruct_layout_from_boxes,
    run_on_device_ensemble_ocr,
    set_active_ocr_vocabulary,
    strip_red_examiner_annotations_rgb,
    suppress_ruled_lines,
    yield_cpu_slice,
)
from .schemas import ExtractedDocument


TEXT_TYPES = {
    "text/plain",
    "text/markdown",
    "text/x-tex",
    "application/x-tex",
    "text/csv",
    "application/json",
}

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
TEXT_EXTENSIONS = {".txt", ".md", ".tex", ".csv", ".json"}


@dataclass(frozen=True)
class UploadedDocument:
    role: str
    file_name: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class OcrCandidate:
    rotation: int
    text: str
    confidence: float
    word_count: int
    score: float
    warning: str = ""


def tesseract_available() -> bool:
    return _working_tesseract_binary() is not None


def tesseract_version() -> Optional[str]:
    return _tesseract_probe()[1]


def tesseract_binary_path() -> Optional[str]:
    return _working_tesseract_binary()


def tesseract_tessdata_path() -> Optional[str]:
    return str(LOCAL_TESSDATA_DIR) if LOCAL_TESSDATA_DIR is not None else None


def pymupdf_available() -> bool:
    try:
        _import_pymupdf()
        return True
    except Exception:
        return False


def extract_document(uploaded: UploadedDocument) -> ExtractedDocument:
    suffix = Path(uploaded.file_name).suffix.lower()
    content_type = (uploaded.content_type or "application/octet-stream").split(";")[0].strip().lower()
    warnings: list[str] = []

    try:
        if content_type in TEXT_TYPES or suffix in TEXT_EXTENSIONS:
            text = _decode_text(uploaded.data)
            if uploaded.role == "student_paper" and text:
                from .rubric import strip_crossed_out_text_markup

                text, _ = strip_crossed_out_text_markup(text)
            return _document(uploaded, text, warnings)

        if content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" or suffix == ".docx":
            text = _extract_docx(uploaded.data, role=uploaded.role)
            if not text.strip():
                warnings.append("No readable Word document text was found.")
            return _document(uploaded, text, warnings)

        if content_type == "application/pdf" or suffix == ".pdf":
            text, pdf_warnings, page_count = _extract_pdf(uploaded.data, role=uploaded.role)
            warnings.extend(pdf_warnings)
            ref_graphics: dict[str, str] = {}
            if uploaded.role == "mark_scheme":
                from .chem_graphics import extract_mark_scheme_cell_graphics

                ref_graphics = extract_mark_scheme_cell_graphics(uploaded.data)
            return _document(uploaded, text, warnings, page_count=page_count, reference_graphics=ref_graphics)

        if content_type.startswith("image/") or suffix in IMAGE_EXTENSIONS:
            text, ocr_warnings = _extract_image(uploaded.data, suffix, role=uploaded.role)
            warnings.extend(ocr_warnings)
            return _document(uploaded, text, warnings, page_count=1)

        text = _decode_text(uploaded.data)
        if not text.strip():
            warnings.append(f"Unsupported file type: {content_type or suffix or 'unknown'}.")
        return _document(uploaded, text, warnings)
    except Exception as exc:
        log(f"Extraction failed for {uploaded.file_name}: {exc}", "WARN")
        warnings.append(f"Could not extract this file: {exc}")
        return _document(uploaded, "", warnings)


def extract_many(documents: Iterable[UploadedDocument]) -> list[ExtractedDocument]:
    doc_list = list(documents)
    results: list[Optional[ExtractedDocument]] = [None] * len(doc_list)
    non_student_texts: list[str] = []

    # 1. Extract mark schemes, question papers, and marker specs FIRST so domain terms boost student OCR
    for idx, doc in enumerate(doc_list):
        if doc.role != "student_paper":
            extracted = extract_document(doc)
            results[idx] = extracted
            if extracted.text:
                non_student_texts.append(extracted.text)

    if non_student_texts:
        set_active_ocr_vocabulary(extract_domain_ocr_vocabulary(*non_student_texts))

    for idx, doc in enumerate(doc_list):
        if results[idx] is None:
            results[idx] = extract_document(doc)

    return [r for r in results if r is not None]


def combine_documents(
    documents: Iterable[ExtractedDocument],
    role: str,
    label: str,
) -> Optional[ExtractedDocument]:
    items = [doc for doc in documents if doc.role == role]
    if not items:
        return None
    if len(items) == 1:
        return items[0]

    text_parts: list[str] = []
    warnings: list[str] = []
    merged_graphics: dict[str, str] = {}
    page_count = 0
    has_page_count = False
    for index, doc in enumerate(items, start=1):
        heading = f"--- {label.upper()} FILE {index}: {doc.fileName} ---"
        text_parts.append(f"{heading}\n{doc.text.strip()}".strip())
        warnings.extend(f"{doc.fileName}: {warning}" for warning in doc.warnings)
        if getattr(doc, "referenceGraphics", None):
            merged_graphics.update(doc.referenceGraphics)
        if doc.pageCount is not None:
            page_count += doc.pageCount
            has_page_count = True

    text = normalize_text("\n\n".join(part for part in text_parts if part.strip()))
    return ExtractedDocument(
        role=role,
        fileName=f"{label} ({len(items)} files)",
        contentType="multipart/mixed",
        text=text,
        warnings=warnings,
        pageCount=page_count if has_page_count else None,
        charCount=len(text),
        wordCount=len(re.findall(r"\b\w+\b", text)),
        referenceGraphics=merged_graphics,
    )


def _document(
    uploaded: UploadedDocument,
    text: str,
    warnings: list[str],
    *,
    page_count: Optional[int] = None,
    reference_graphics: Optional[dict[str, str]] = None,
) -> ExtractedDocument:
    text = normalize_text(text)
    return ExtractedDocument(
        role=uploaded.role,
        fileName=uploaded.file_name,
        contentType=uploaded.content_type or "application/octet-stream",
        text=text,
        warnings=warnings,
        pageCount=page_count,
        charCount=len(text),
        wordCount=len(re.findall(r"\b\w+\b", text)),
        referenceGraphics=dict(reference_graphics or {}),
    )


def normalize_text(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def extract_pdf_strikeout_rects_norm(page: Any) -> list[tuple[float, float, float, float]]:
    """Return normalized `(x, y, w, h)` bounding boxes for PDF `StrikeOut` / `Redact` annotations on `page`."""
    try:
        annots = page.annots()
        if not annots:
            return []
        rect = page.rect
        rx0, ry0 = float(rect.x0), float(rect.y0)
        pw = max(1.0, float(rect.width))
        ph = max(1.0, float(rect.height))
        out: list[tuple[float, float, float, float]] = []
        for annot in annots:
            a_type = getattr(annot, "type", None)
            type_id = int(a_type[0]) if isinstance(a_type, (list, tuple)) and a_type else -1
            type_name = str(a_type[1] or "").lower() if isinstance(a_type, (list, tuple)) and len(a_type) > 1 else ""
            if type_id in {11, 12} or type_name in {"strikeout", "redact"}:
                ar = getattr(annot, "rect", None)
                if ar is None:
                    continue
                nx = max(0.0, min(1.0, (float(ar.x0) - rx0) / pw))
                ny = max(0.0, min(1.0, (float(ar.y0) - ry0) / ph))
                nw = max(0.004, min(1.0 - nx, (float(ar.x1) - float(ar.x0)) / pw))
                nh = max(0.004, min(1.0 - ny, (float(ar.y1) - float(ar.y0)) / ph))
                out.append((round(nx, 5), round(ny, 5), round(nw, 5), round(nh, 5)))
        return out
    except Exception:
        return []


def mask_normalized_rects_white_rgb(image: Image.Image, rects: list[tuple[float, float, float, float]]) -> Image.Image:
    """Paint normalized `(x, y, w, h)` strikeout rectangles solid white on an RGB image before OCR."""
    if not rects:
        return image
    from PIL import ImageDraw

    rgb = image.convert("RGB") if image.mode != "RGB" else image.copy()
    draw = ImageDraw.Draw(rgb)
    W, H = rgb.size
    for nx, ny, nw, nh in rects:
        x0 = max(0, int(round(nx * W)) - 2)
        y0 = max(0, int(round(ny * H)) - 2)
        x1 = min(W, int(round((nx + nw) * W)) + 2)
        y1 = min(H, int(round((ny + nh) * H)) + 2)
        if x1 > x0 and y1 > y0:
            draw.rectangle([x0, y0, x1, y1], fill=(255, 255, 255))
    return rgb


def _extract_pdf_text_excluding_norm_rects(page: Any, strike_rects: list[tuple[float, float, float, float]]) -> str:
    """Reconstruct native PDF text while omitting any words whose center falls inside a `StrikeOut` annotation."""
    if not strike_rects:
        return _extract_pdf_page_text(page)
    fitz = _import_pymupdf()
    rect = page.rect
    rx0, ry0 = float(rect.x0), float(rect.y0)
    pw = max(1.0, float(rect.width))
    ph = max(1.0, float(rect.height))
    rot_m = page.rotation_matrix
    has_rot = int(getattr(page, "rotation", 0) or 0) % 360 != 0
    try:
        raw_words = page.get_text("words") or []
    except Exception:
        return _extract_pdf_page_text(page)
    if not raw_words:
        return _extract_pdf_page_text(page)

    lines_map: dict[tuple[int, int], list[tuple[float, float, str]]] = {}
    for entry in raw_words:
        if len(entry) < 8:
            continue
        x0, y0, x1, y1, tok, blk, ln_no, _wno = entry[:8]
        t_str = str(tok or "").strip()
        if not t_str:
            continue
        if has_rot:
            wr = fitz.Rect(float(x0), float(y0), float(x1), float(y1)) * rot_m
            wx0, wy0, wx1, wy1 = float(wr.x0), float(wr.y0), float(wr.x1), float(wr.y1)
        else:
            wx0, wy0, wx1, wy1 = float(x0), float(y0), float(x1), float(y1)
        cx = ((wx0 + wx1) * 0.5 - rx0) / pw
        cy = ((wy0 + wy1) * 0.5 - ry0) / ph
        if any(sx - 0.004 <= cx <= sx + sw + 0.004 and sy - 0.004 <= cy <= sy + sh + 0.004 for sx, sy, sw, sh in strike_rects):
            continue
        lines_map.setdefault((int(blk), int(ln_no)), []).append((wy0, wx0, t_str))

    ordered_lines: list[tuple[float, str]] = []
    for w_list in lines_map.values():
        w_list.sort(key=lambda item: item[1])
        ordered_lines.append((min(item[0] for item in w_list), " ".join(item[2] for item in w_list)))
    ordered_lines.sort(key=lambda item: item[0])
    return "\n".join(txt for _y, txt in ordered_lines if txt.strip()).strip()


def detect_pdf_page_upright_rotation(page: Any) -> int:
    """
    Inspect native PDF text span baseline vectors in visual (post-rotation) space and return
    the additional clockwise rotation (0, 90, 180, or 270) needed to make text read horizontally left-to-right.
    """
    try:
        d = page.get_text("dict", flags=0) or {}
        rot_m = page.rotation_matrix
    except Exception:
        return 0

    sum_x = 0.0
    sum_y = 0.0
    total_w = 0
    for block in d.get("blocks") or []:
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines") or []:
            raw_dir = line.get("dir") or (1.0, 0.0)
            dx, dy = float(raw_dir[0]), float(raw_dir[1])
            # Transform baseline direction vector by linear 2x2 part of page.rotation_matrix
            vx = dx * float(rot_m.a) + dy * float(rot_m.c)
            vy = dx * float(rot_m.b) + dy * float(rot_m.d)
            chars = sum(len(str(sp.get("text") or "").strip()) for sp in (line.get("spans") or []))
            if chars <= 0:
                continue
            sum_x += vx * chars
            sum_y += vy * chars
            total_w += chars

    if total_w < 3:
        return 0
    avg_x = sum_x / total_w
    avg_y = sum_y / total_w
    if abs(avg_x) >= abs(avg_y):
        return 0 if avg_x >= 0 else 180
    # avg_y > 0 means baseline points downward (90° CW rotated) -> add 270° CW to restore upright
    # avg_y < 0 means baseline points upward (90° CCW rotated) -> add 90° CW to restore upright
    return 270 if avg_y > 0 else 90


def ensure_pdf_page_upright(page: Any) -> int:
    """Normalize a digital PDF page's /Rotate metadata if its dominant text baseline is sideways or upside-down."""
    delta_cw = detect_pdf_page_upright_rotation(page)
    if delta_cw:
        try:
            current_rot = int(getattr(page, "rotation", 0) or 0)
            page.set_rotation((current_rot + delta_cw) % 360)
        except Exception:
            return 0
    return delta_cw


def _extract_pdf_page_text(page: Any) -> str:
    """Extract text from a PyMuPDF page while normalizing rotation, reconstructing 2D math, preserving 2-column reading order, and aligning tables & vector flowcharts."""
    ensure_pdf_page_upright(page)
    raw_text = page.get_text("text", sort=True).strip()
    fitz = _import_pymupdf()
    raw_tables: list[Any] = []
    if hasattr(page, "find_tables"):
        try:
            finder = page.find_tables()
            raw_tables = list(getattr(finder, "tables", []) or [])
        except Exception:
            raw_tables = []

    tables: list[Any] = []
    if len(raw_tables) <= 1:
        tables = raw_tables
    else:
        t_rects = [fitz.Rect(tbl.bbox) for tbl in raw_tables]
        t_areas = [max(0.0, float(r.width)) * max(0.0, float(r.height)) for r in t_rects]
        t_multi = [
            len(getattr(tbl, "rows", []) or []) >= 2 or int(getattr(tbl, "col_count", 0) or 0) >= 2
            for tbl in raw_tables
        ]
        for i_t, tbl_i in enumerate(raw_tables):
            a_i = t_areas[i_t]
            r_i = t_rects[i_t]
            is_nested = False
            if a_i > 0.0:
                for j_t, r_j in enumerate(t_rects):
                    if i_t == j_t or not t_multi[j_t] or t_areas[j_t] <= a_i * 1.15:
                        continue
                    iw = max(0.0, min(float(r_i.x1), float(r_j.x1)) - max(float(r_i.x0), float(r_j.x0)))
                    ih = max(0.0, min(float(r_i.y1), float(r_j.y1)) - max(float(r_i.y0), float(r_j.y0)))
                    if (iw * ih) >= 0.70 * a_i:
                        is_nested = True
                        break
            if not is_nested:
                tables.append(tbl_i)

    table_rects = [fitz.Rect(tbl.bbox) for tbl in tables]
    graphic_summaries = _extract_pdf_vector_graphics_summary(page, table_rects)
    try:
        raw_spans, hbars = _collect_pdf_math_spans_and_bars(page)
    except Exception:
        raw_spans, hbars = [], []

    non_table_blocks: list[tuple[float, float, float, float, str]] = []
    for block in page.get_text("blocks"):
        if len(block) < 5 or (len(block) >= 7 and block[6] != 0):
            continue
        rect = fitz.Rect(block[:4])
        block_text = str(block[4] or "").strip()
        if not block_text:
            continue
        cx = (rect.x0 + rect.x1) / 2
        cy = (rect.y0 + rect.y1) / 2
        if any(t_rect.x0 - 2 <= cx <= t_rect.x1 + 2 and t_rect.y0 - 2 <= cy <= t_rect.y1 + 2 for t_rect in table_rects):
            continue
        non_table_blocks.append((float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1), block_text))

    if not tables:
        ordered_blocks = _order_non_table_pdf_blocks(page, non_table_blocks, raw_spans, hbars)
        base_out = _translate_pdf_symbol_pua("\n".join(t for _y, t in ordered_blocks)).strip() if ordered_blocks else _translate_pdf_symbol_pua(raw_text)
        if graphic_summaries:
            extra = "\n".join(s for _y, s in graphic_summaries)
            return f"{base_out}\n\n{extra}".strip() if base_out else extra
        return base_out

    ordered_items: list[tuple[float, str]] = list(graphic_summaries)
    for y_pos, blk_txt in _order_non_table_pdf_blocks(page, non_table_blocks, raw_spans, hbars):
        ordered_items.append((y_pos, blk_txt))

    for tbl in tables:
        try:
            rows = tbl.extract()
        except Exception:
            continue
        if rows:
            rows = _reconstruct_2d_math_in_pdf_table_rows(page, tbl, rows)
        formatted_rows = _format_table_rows_preserving_columns(rows or [])
        if formatted_rows:
            ordered_items.append((tbl.bbox[1], "\n".join(formatted_rows)))

    if not ordered_items:
        return _translate_pdf_symbol_pua(raw_text)
    ordered_items.sort(key=lambda item: item[0])
    return _translate_pdf_symbol_pua("\n".join(text for _y, text in ordered_items)).strip()


_MARGIN_WATERMARK_RE = re.compile(
    r"(?i)\bdo\s+not\s+write\s+in\s+this\s+area\b"
    r"|^\s*(?:DO|NOT|WRITE|IN|THIS|AREA)\s*$"
)


def _clean_ruled_lines_and_margin_stamps(text: str) -> str:
    """Strip long ruled writing underscores ('_____') and Edexcel margin stamps while preserving handwriting and dotted right-margin score leaders ('…… 3 分')."""
    out: list[str] = []
    for raw in (text or "").splitlines():
        s = re.sub(
            r"(?:\.{4,}|…{2,})\s*([0-9]+(?:\.[0-9]+)?\s*(?:分|pts?|points?|marks?))",
            r" …… \1",
            raw,
            flags=re.IGNORECASE,
        )
        s = re.sub(r"_{4,}|\.{6,}", " ", s)
        s = re.sub(r"(?i)\bdo\s+not\s+write\s+in\s+this\s+area\b", " ", s)
        s = re.sub(r"(?:^\s*|\s+$)\b(?:DO\s+NOT|WRITE\s+IN|THIS\s+AREA|AREA)\b", " ", s)
        s = re.sub(r"[ \t]+", " ", s).strip()
        if not s or re.fullmatch(r"(?:DO|NOT|WRITE|IN|THIS|AREA)", s):
            continue
        out.append(s)
    return "\n".join(out)


def _strip_pdf_noise(text: str) -> str:
    kept: list[str] = []
    for raw in _clean_ruled_lines_and_margin_stamps(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if any(
            k in low
            for k in (
                "scanned with camscanner",
                "created with",
                "adobe scan",
                "microsoft lens",
                "camscanner",
            )
        ):
            continue
        if re.fullmatch(r"page\s+\d+(?:\s+of\s+\d+)?", low):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


_CAMBRIA_MATH_PUA_RE = re.compile(
    r"[\u1200-\u137f\u1d2c-\u1dbf]|(?![\uf0b7\uf0a7\uf0d8\uf0fc\uf076])[\ue000-\uf8ff]"
)
_CORRUPTED_MATH_SYMBOL_RE = re.compile(
    r"(?:\b(?:dy|dx|sin|cos|tan|sec|ln|exp)\b[^\n]{0,24}[!\"]\s*[A-Za-z0-9]"
    r"|\b[A-Za-z0-9]\s*!\s*[A-Za-z0-9]+\s*\"\s*[A-Za-z0-9]"
    r"|[\uac00-\ud7af\u3040-\u30ff]"
    r"|[\u1200-\u137f\u1d2c-\u1dbf]|(?![\uf0b7\uf0a7\uf0d8\uf0fc\uf076])[\ue000-\uf8ff])"
)
_CONTINUED_HEADER_RE = re.compile(r"\bquestion\s+([1-9][0-9]?)\s+continued\b", re.IGNORECASE)
_UPRIGHT_NATIVE_PDF_HEADER_RE = re.compile(
    r"(?i)(?:\bquestion\s+[1-9][0-9]?\b|\bdo\s+not\s+write\s+in\s+this\s+area\b"
    r"|\bturn\s+over\b|\btotal\s+for\s+question\b|\*[A-Z][0-9A-Z]{6,}\*|\bcontinued\b)"
)


def has_corrupted_cambria_math_glyphs(text: str) -> bool:
    """Detect Cambria Math / custom CMap PUA, Ethiopic, or phonetic-modifier glyph corruption (excluding Wingdings bullets)."""
    return bool(text and _CAMBRIA_MATH_PUA_RE.search(text))


def clean_corrupted_math_font_text(text: str) -> str:
    """Normalize corrupted Cambria Math CMap and MathType inequality glyphs (`„` -> `≤`, `…` -> `≥`) into clean ASCII/Unicode math."""
    s = normalize_mathtype_inequality_glyphs(text) if text else text
    if not s or not has_corrupted_cambria_math_glyphs(s):
        return s
    s = s.replace("ቄ", "{").replace("ቅ", "}")
    s = re.sub(r"ᵄ+\s*ᵄ*ᵆ+", "arg z", s)
    s = re.sub(r"ᵆ{2,}", "z", s)
    s = re.sub(r"5\s*ᶜ+", "5pi/6", s)
    s = re.sub(r"(?<=[:<≤])\s*ᶜ+", " pi/6", s)
    s = _CAMBRIA_MATH_PUA_RE.sub(" ", s)
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def _page_has_upright_native_headers(page_text: str, delta_cw: int = 0) -> bool:
    """Return True when a PDF page already has verified upright (0° rotation) native exam booklet headers/footers."""
    if delta_cw != 0 or not page_text:
        return False
    alnum = len(re.findall(r"[A-Za-z0-9]", page_text))
    return bool(alnum >= 16 and _UPRIGHT_NATIVE_PDF_HEADER_RE.search(page_text))


def has_corrupted_math_or_handwriting_text(text: str) -> bool:
    """Detect symbol-font equation corruption ('! 3 y tan x \" sec x'), Cambria Math PUA glyphs, or noisy tablet OCR."""
    if not text:
        return False
    return bool(_CORRUPTED_MATH_SYMBOL_RE.search(text))


_REFERENCE_OR_BLANK_PAGE_RE = re.compile(
    r"(?i)(?:\bblank\s+page\b|\bimportant\s+values,\s*constants\s+and\s+standards\b"
    r"|\bthe\s+periodic\s+table\s+of\s+elements\b"
    r"|\blist\s+of\s+data,\s*formulae\s+and\s+relationships\b"
    r"|\bmathematical\s+formulae\s+and\s+statistical\s+tables\b"
    r"|\b(?:data\s+and\s+formulae|formulae\s+and\s+statistical\s+tables)\b"
    r"|\bto\s+avoid\s+the\s+issue\s+of\s+disclosure\s+of\s+answer-related\s+information\b"
    r"|\bcambridge\s+assessment\s+international\s+education\s+copyright\s+acknowledgements\b"
    r"|\badditional\s+page\b[\s\S]{0,160}\bif\s+you\s+use\s+the\s+following\b)"
)


def is_exam_reference_or_blank_filler_text(text: str) -> bool:
    """Return True if page text is a dedicated BLANK PAGE, blank Additional Page, Copyright Disclosure, Formulae Sheet, or Periodic Table."""
    if not text:
        return False
    cleaned = _clean_ruled_lines_and_margin_stamps(text)
    if not _REFERENCE_OR_BLANK_PAGE_RE.search(cleaned):
        return False
    up = cleaned.upper()
    if any(
        hdr in up
        for hdr in (
            "THE PERIODIC TABLE OF ELEMENTS",
            "IMPORTANT VALUES, CONSTANTS AND STANDARDS",
            "LIST OF DATA, FORMULAE AND RELATIONSHIPS",
            "MATHEMATICAL FORMULAE AND STATISTICAL TABLES",
            "TO AVOID THE ISSUE OF DISCLOSURE OF ANSWER-RELATED INFORMATION",
            "COPYRIGHT ACKNOWLEDGEMENTS",
        )
    ):
        return True
    is_addl_page = "ADDITIONAL PAGE" in up and "BLANK PAGE" not in up
    meaningful = []
    for raw_ln in cleaned.splitlines():
        s = raw_ln.strip()
        if not s:
            continue
        if re.fullmatch(
            r"(?i)(?:blank\s+page|additional\s+page|turn\s+over|margin|this\s+margin|in\s+this\s+margin|"
            r"(?:do\s+not\s+)?(?:wr)?i?te\s+in\s+this\s+margin|do\s+not\s+write\s+in\s+this\s+(?:area|margin)|"
            r"\*?\s*(?:[A-Z0-9]\s*){5,}\*?|[0-9]{4}\s*/\s*[0-9]{2}[A-Z0-9/\-\s]*|"
            r"[0-9]{1,2}|©.*|.*ucles.*|if\s+you\s+use\s+the\s+following.*|"
            r".*must\s+write\s+the\s+question\s+number.*|.*answers?\s+on\s+this\s+page.*)",
            s,
        ):
            continue
        meaningful.append(s)
    return len(meaningful) == 0 if is_addl_page else len(meaningful) <= 2


_OFFICIAL_BOOKLET_CHROME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bdo\s+not\s+write\s+in\s+this\s+(?:area|margin)\b"),
    re.compile(r"(?i)\bturn\s+over\b"),
    re.compile(r"(?i)\btotal\s+for\s+question\s+\d+\s+is\s+\d+\s*marks?\b|\[\s*total\s*:\s*\d+\s*\]"),
    re.compile(r"\*[P0-9A-Z]{6,}\*|\b(?:UCLES|PEARSON\s+EDEXCEL)\b"),
    re.compile(r"(?i)\bquestion\s+\d+\s+continued\b"),
    re.compile(r"(?i)\b(?:answer\s+all\s+questions\b[\s\S]{0,120}\bspaces?\s+provided|there\s+may\s+be\s+more\s+space\s+than\s+you\s+need)\b"),
)


def is_official_exam_booklet_text(text: str) -> bool:
    """Return True when document/page text contains >=2 official exam-booklet chrome markers (never matching plain essays)."""
    if not text or not text.strip():
        return False
    hits = sum(1 for pat in _OFFICIAL_BOOKLET_CHROME_PATTERNS if pat.search(text))
    return hits >= 2


def _is_red_or_green_examiner_vector_color(col: Any) -> bool:
    """Return True when a PDF vector stroke color is high-chroma red/magenta examiner ink (not student black/blue/grey)."""
    if not isinstance(col, (tuple, list)) or len(col) < 3:
        return False
    r, g, b = float(col[0]), float(col[1]), float(col[2])
    gb_max = max(g, b)
    # High-chroma red/crimson examiner ink
    if r >= 0.55 and (r - gb_max) >= 0.22 and r >= g * 1.35:
        return True
    return False


def extract_pdf_freehand_ink_boxes_norm(page: Any, *, exclude_red_examiner: bool = True) -> list[tuple[float, float, float, float]]:
    """
    Extract normalized `(x0, y0, x1, y1)` bounding boxes of genuine freehand stylus/Apple-Pencil strokes
    from `page.get_drawings()`, filtering out pre-crop-mark printed template geometry, boxes/rules/barcodes,
    and red examiner annotations while preserving concise post-template student strokes.
    """
    try:
        rect = page.rect
        rx0, ry0 = float(rect.x0), float(rect.y0)
        pw = max(1.0, float(rect.width))
        ph = max(1.0, float(rect.height))
        drawings = page.get_drawings() or []
    except Exception:
        return []

    if not drawings:
        return []

    # Official print-ready exam PDFs (e.g. CAIE) emit all printed diagrams/bonds BEFORE the 4-corner crop marks
    crop_mark_indices: list[int] = []
    for idx_cm, d_cm in enumerate(drawings):
        w_cm = float(d_cm.get("width") or 0.0)
        if not (2.3 <= w_cm <= 3.6):
            continue
        it_cm = d_cm.get("items") or []
        r_cm = d_cm.get("rect")
        if r_cm is None or len(it_cm) > 4:
            continue
        cx_cm = ((float(r_cm[0]) + float(r_cm[2])) * 0.5 - rx0) / pw
        cy_cm = ((float(r_cm[1]) + float(r_cm[3])) * 0.5 - ry0) / ph
        if (cx_cm <= 0.14 or cx_cm >= 0.86) and (cy_cm <= 0.11 or cy_cm >= 0.89):
            crop_mark_indices.append(idx_cm)
    last_template_idx = max(crop_mark_indices) if len(crop_mark_indices) >= 4 else -1

    boxes: list[tuple[float, float, float, float]] = []
    for idx_d, d in enumerate(drawings):
        if last_template_idx >= 0 and idx_d <= last_template_idx:
            continue
        items = d.get("items") or []
        is_post_template = last_template_idx >= 0 and idx_d > last_template_idx
        if len(items) < (1 if is_post_template else 2):
            # Preserve tablet stylus snap-to-line diagonal chemical bonds even on PDFs without corner crop marks
            if len(items) == 1 and items[0] and items[0][0] == "l":
                sw_pre = float(d.get("width") or 0.0)
                r_pre = d.get("rect")
                if not (
                    r_pre is not None
                    and 1.1 <= sw_pre <= 8.5
                    and (float(r_pre[2]) - float(r_pre[0])) >= 6.0
                    and (float(r_pre[3]) - float(r_pre[1])) >= 6.0
                ):
                    continue
            else:
                continue
        r = d.get("rect")
        if r is None:
            continue
        col = d.get("color") if d.get("color") is not None else d.get("fill")
        if isinstance(col, (tuple, list)) and len(col) >= 3:
            r_c, g_c, b_c = float(col[0]), float(col[1]), float(col[2])
            if min(r_c, g_c, b_c) >= 0.91:
                continue  # white mask / light-grey margin shading
            if exclude_red_examiner and _is_red_or_green_examiner_vector_color(col):
                continue
            if not is_post_template:
                # Filter Pearson InDesign CMYK Rich Black (#231F20 -> 0.1367, 0.1220, 0.1253) and CMYK neutral CAD grays
                if 0.130 <= r_c <= 0.145 and 0.115 <= g_c <= 0.130 and 0.118 <= b_c <= 0.133 and b_c > g_c:
                    continue
                if 0.45 <= r_c <= 0.91 and r_c <= g_c <= b_c and 0.004 <= (b_c - r_c) <= 0.030:
                    continue
        x0 = max(0.0, min(1.0, (float(r[0]) - rx0) / pw))
        y0 = max(0.0, min(1.0, (float(r[1]) - ry0) / ph))
        x1 = max(0.0, min(1.0, (float(r[2]) - rx0) / pw))
        y1 = max(0.0, min(1.0, (float(r[3]) - ry0) / ph))
        bw = x1 - x0
        bh = y1 - y0
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        # Exclude extreme header/footer barcodes, margin stamps, and huge page frames while preserving bottom-margin answers
        if cy < 0.055 or cy > 0.988 or cx < 0.015 or cx > 0.990:
            continue
        if bw > 0.82 or bh > 0.65:
            continue
        if all(it and it[0] in {"re", "qu"} for it in items):
            continue
        n_c = sum(1 for it in items if it and it[0] == "c")
        n_l = sum(1 for it in items if it and it[0] == "l")
        is_filled_calligraphy = d.get("color") is None and d.get("fill") is not None
        if is_post_template:
            if n_c < 1 and n_l < 1:
                continue
            if bw < 0.0010 and bh < 0.0010:
                continue
            if n_c == 0 and n_l == 1 and ((bw > 0.65 and bh < 0.002) or (bh > 0.45 and bw < 0.002)):
                continue
        else:
            # Exclude pure single horizontal/vertical printed rules or small printed axis ticks
            if is_filled_calligraphy:
                if n_c < 1 and n_l < 3:
                    continue
            elif n_c < 2 and n_l < 5:
                sw_cur = float(d.get("width") or 0.0)
                if not (n_l == 1 and 1.1 <= sw_cur <= 8.5 and bw >= 0.010 and bh >= 0.008):
                    continue
            if bw < 0.0015 and bh < 0.0015:
                continue
        boxes.append((round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)))
    return boxes


def mask_native_pdf_text_for_student_ink_rgb(
    rgb_image: Image.Image,
    native_lines: list[dict[str, Any]],
    freehand_boxes: list[tuple[float, float, float, float]],
) -> Image.Image:
    """
    Dual-Plane Student-Ink Isolator for digital stylus booklets:
    Masks printed native PDF word boxes to clean paper white EXCEPT pixels directly inside a student freehand
    ink stroke bounding box, yielding a crisp student-handwriting-only RGB canvas for OCR & VLM diffing.
    """
    if not native_lines:
        return rgb_image
    try:
        import numpy as np

        arr = np.asarray(rgb_image.convert("RGB"), dtype=np.uint8).copy()
        H, W = arr.shape[:2]
        keep_ink = np.zeros((H, W), dtype=bool)
        for fx0, fy0, fx1, fy1 in (freehand_boxes or []):
            px0 = max(0, int(round(fx0 * W)) - 2)
            py0 = max(0, int(round(fy0 * H)) - 2)
            px1 = min(W, int(round(fx1 * W)) + 2)
            py1 = min(H, int(round(fy1 * H)) + 2)
            if px1 > px0 and py1 > py0:
                keep_ink[py0:py1, px0:px1] = True

        erase = np.zeros((H, W), dtype=bool)
        for ln in native_lines:
            for wd in (ln.get("words") or [ln]):
                wx0 = max(0, int(round(float(wd.get("x", 0.0)) * W)) - 2)
                wy0 = max(0, int(round(float(wd.get("y", 0.0)) * H)) - 2)
                wx1 = min(W, int(round((float(wd.get("x", 0.0)) + float(wd.get("w", 0.0))) * W)) + 2)
                wy1 = min(H, int(round((float(wd.get("y", 0.0)) + float(wd.get("h", 0.0))) * H)) + 2)
                if wx1 > wx0 and wy1 > wy0:
                    erase[wy0:wy1, wx0:wx1] = True

        final_erase = erase & (~keep_ink)
        arr[final_erase] = 255
        return Image.fromarray(arr, mode="RGB")
    except Exception:
        return rgb_image


def _page_has_stylus_or_raster_overlay(page: Any) -> bool:
    """Detect scanned raster overlays, PDF ink annotations, or genuine iPad/stylus vector handwriting strokes."""
    try:
        page_rect = page.rect
        pw = max(1.0, float(page_rect.width))
        ph = max(1.0, float(page_rect.height))
        page_area = max(1.0, pw * ph)
        raster_area = 0.0
        if hasattr(page, "get_image_info"):
            for info in page.get_image_info() or []:
                bbox = info.get("bbox")
                if bbox and len(bbox) >= 4:
                    w = max(0.0, float(bbox[2]) - float(bbox[0]))
                    h = max(0.0, float(bbox[3]) - float(bbox[1]))
                    if w < 42.0 and h > ph * 0.5:
                        continue
                    raster_area += w * h
        elif hasattr(page, "get_images") and page.get_images():
            return True
        if (raster_area / page_area) >= 0.22:
            return True
        if hasattr(page, "annots") and page.annots() is not None:
            if any(True for _ in page.annots()):
                return True
        freehand_boxes = extract_pdf_freehand_ink_boxes_norm(page, exclude_red_examiner=True)
        # Cover/logo pages have <= 4 tiny crest curves near top-left; body strokes >= 1 preserve concise booklet answers
        body_freehand = [
            b for b in freehand_boxes
            if not (b[1] < 0.14 and b[2] < 0.32)
        ]
        if len(body_freehand) >= 1:
            return True
    except Exception:
        return False
    return False


def _page_needs_ocr(page: Any, extracted_text: str, *, role: str = "student_paper") -> bool:
    """Detect pure-image PDFs, hybrid scans, and vector question papers with raster/stylus handwriting overlays."""
    clean_text = _strip_pdf_noise(extracted_text)
    if len(clean_text) < 20:
        return True
    # Born-digital mark schemes, question papers, and specs with substantial vector text may embed diagrams;
    # never overwrite their clean native vector tables/math with raster OCR!
    if role in {"mark_scheme", "question_paper", "marker_specs"} and len(clean_text) >= 90:
        return False
    if _page_has_stylus_or_raster_overlay(page):
        return True
    if len(clean_text) >= 140:
        return False
    return False


def _extract_pdf(data: bytes, *, role: str = "student_paper") -> Tuple[str, list[str], Optional[int]]:
    warnings: list[str] = []
    try:
        fitz = _import_pymupdf()
    except Exception:
        warnings.append("PDF support requires PyMuPDF. Install requirements.txt, then retry.")
        return "", warnings, None

    text_parts: list[str] = []
    ocr_pages = 0
    page_count: Optional[int] = None
    with fitz.open(stream=data, filetype="pdf") as document:
        page_count = len(document)
        ocr_ready = apple_vision_available() or rapidocr_available() or tesseract_available()
        missing_ocr_warned = False
        doc_is_official_booklet = bool(
            role == "student_paper"
            and (page_count or 0) >= 2
            and is_official_exam_booklet_text(
                "\n".join((document[i].get_text("text") or "") for i in range(min(page_count or 0, 6)))
            )
        )
        for index, page in enumerate(document):
            if index >= MAX_PDF_PAGES:
                warnings.append(f"Only the first {MAX_PDF_PAGES} PDF pages were processed.")
                break
            delta_cw = ensure_pdf_page_upright(page)
            strike_rects = extract_pdf_strikeout_rects_norm(page) if role == "student_paper" else []
            raw_page_text = (
                _extract_pdf_text_excluding_norm_rects(page, strike_rects)
                if strike_rects
                else _extract_pdf_page_text(page)
            )
            if role == "student_paper" and raw_page_text:
                from .rubric import strip_crossed_out_text_markup

                raw_page_text, _ = strip_crossed_out_text_markup(raw_page_text)
            had_cambria_pua = has_corrupted_cambria_math_glyphs(raw_page_text)
            if had_cambria_pua:
                raw_page_text = clean_corrupted_math_font_text(raw_page_text)
            page_text = _clean_ruled_lines_and_margin_stamps(raw_page_text)
            lock_up = _page_has_upright_native_headers(page_text, delta_cw)
            from .rubric import is_exam_cover_or_instruction_page_text

            is_born_digital_booklet_page = False
            if role == "student_paper" and doc_is_official_booklet and len(_strip_pdf_noise(page_text)) >= 25:
                max_im_ratio = 0.0
                if hasattr(page, "get_image_info"):
                    p_area = max(1.0, float(page.rect.width) * float(page.rect.height))
                    for inf in page.get_image_info() or []:
                        bb = inf.get("bbox")
                        if bb and len(bb) >= 4:
                            max_im_ratio = max(max_im_ratio, (max(0.0, float(bb[2]) - float(bb[0])) * max(0.0, float(bb[3]) - float(bb[1]))) / p_area)
                is_born_digital_booklet_page = max_im_ratio < 0.62

            if not _page_needs_ocr(page, page_text, role=role):
                if role == "student_paper" and (page_count or 0) >= 2 and is_exam_cover_or_instruction_page_text(page_text):
                    warnings.append(f"Skipped exam cover/instructions page {index + 1}.")
                    continue
                if is_born_digital_booklet_page:
                    # Born-digital 0-ink official booklet page: never feed printed stems/questions into student answer text
                    continue
                has_structured_table = (" | " in page_text) or (len(page_text.strip()) >= 120 and role in {"mark_scheme", "question_paper", "marker_specs"})
                if (
                    had_cambria_pua
                    and not (role in {"mark_scheme", "question_paper", "marker_specs"} and has_structured_table)
                    and (apple_vision_available() or rapidocr_available())
                ):
                    try:
                        pm = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
                        with Image.open(io.BytesIO(pm.tobytes("png"))) as ms_im:
                            ms_rgb = mask_normalized_rects_white_rgb(ms_im.convert("RGB"), strike_rects) if strike_rects else ms_im.convert("RGB")
                            rec_obs = run_on_device_ensemble_ocr(ms_rgb, include_words=False, enable_tiling=False)
                            rec_txt, _, _ = reconstruct_layout_from_boxes(rec_obs)
                            if rec_txt.strip():
                                page_text = f"{page_text}\n[Visual Math OCR Supplement]:\n{_clean_ruled_lines_and_margin_stamps(rec_txt)}".strip()
                    except Exception:
                        pass
                text_parts.append(f"--- PDF PAGE {index + 1} TEXT ---\n{page_text}")
                continue

            if role == "student_paper" and (page_count or 0) >= 2 and page_text and (is_exam_cover_or_instruction_page_text(page_text) or is_exam_reference_or_blank_filler_text(page_text)):
                warnings.append(f"Skipped exam cover/reference page {index + 1}.")
                continue

            if not ocr_ready and not _vision_api_configured():
                if page_text and not is_born_digital_booklet_page:
                    text_parts.append(f"--- PDF PAGE {index + 1} TEXT ---\n{page_text}")
                elif not missing_ocr_warned:
                    warnings.append("This PDF appears scanned, but no local OCR engine is installed.")
                    missing_ocr_warned = True
                continue

            pixmap = page.get_pixmap(matrix=fitz.Matrix(2.2, 2.2), alpha=False)
            image = Image.open(io.BytesIO(pixmap.tobytes("png")))
            if strike_rects:
                image = mask_normalized_rects_white_rgb(image, strike_rects)
            if is_born_digital_booklet_page:
                try:
                    from .spatial_ocr_lines import _extract_pdf_native_lines

                    fh_boxes = extract_pdf_freehand_ink_boxes_norm(page, exclude_red_examiner=True)
                    native_lns = _extract_pdf_native_lines(page, index + 1)
                    if native_lns:
                        image = mask_native_pdf_text_for_student_ink_rgb(image, native_lns, fh_boxes)
                except Exception:
                    pass
            # Skip OCR on flat-scanned empty 'Question N continued' pages with no ink in the writing area
            if _CONTINUED_HEADER_RE.search(page_text) and estimate_writing_zone_ink_ratio(image) < 0.0012:
                if not is_born_digital_booklet_page:
                    text_parts.append(f"--- PDF PAGE {index + 1} TEXT ---\n{page_text}")
                continue
            ocr_text, page_warnings = _ocr_pil_image(
                image,
                lock_upright=lock_up,
                strip_red_ink=(role == "student_paper"),
            )
            yield_cpu_slice()
            ocr_text = _clean_ruled_lines_and_margin_stamps(clean_corrupted_math_font_text(ocr_text))
            warnings.extend(page_warnings)
            ocr_pages += 1
            if role == "student_paper" and (page_count or 0) >= 2 and (is_exam_cover_or_instruction_page_text(ocr_text or page_text) or is_exam_reference_or_blank_filler_text(ocr_text or page_text)):
                warnings.append(f"Skipped exam cover/reference page {index + 1}.")
                continue
            if is_born_digital_booklet_page:
                if ocr_text.strip():
                    text_parts.append(f"--- PDF PAGE {index + 1} OCR ---\n{ocr_text.strip()}")
                continue
            clean_existing = _strip_pdf_noise(page_text)
            existing_alnum = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", clean_existing))
            ocr_alnum = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", ocr_text))
            existing_corrupted = has_corrupted_math_or_handwriting_text(clean_existing)
            if ocr_text.strip() and (
                ocr_alnum >= max(int(existing_alnum * 1.08), existing_alnum + 8)
                or (existing_corrupted and ocr_alnum >= max(12, int(existing_alnum * 0.55)))
            ):
                text_parts.append(f"--- PDF PAGE {index + 1} OCR ---\n{ocr_text.strip()}")
            elif page_text:
                text_parts.append(f"--- PDF PAGE {index + 1} TEXT ---\n{page_text}")
            elif ocr_text.strip():
                text_parts.append(f"--- PDF PAGE {index + 1} OCR ---\n{ocr_text.strip()}")

    if ocr_pages:
        warnings.append(f"Rendered {ocr_pages} PDF page(s) for multi-engine OCR.")
    elif any(has_corrupted_math_or_handwriting_text(p) for p in text_parts):
        warnings.append("Detected mathematical symbol-encoded or scanned text; multimodal page inspection enabled.")

    return "\n\n".join(text_parts).strip(), warnings, page_count


def _extract_image(data: bytes, suffix: str, *, role: str = "student_paper") -> tuple[str, list[str]]:
    warnings: list[str] = []
    if suffix in {".heic", ".heif"}:
        warnings.append("HEIC/HEIF support depends on the local Pillow build. Convert to JPEG if extraction fails.")
    try:
        image = Image.open(io.BytesIO(data))
    except UnidentifiedImageError:
        return "", ["The image could not be read by Pillow."]
    ocr_txt, ocr_warns = _ocr_pil_image(image, strip_red_ink=(role == "student_paper"))
    return ocr_txt, [*warnings, *ocr_warns]


def _vision_api_configured() -> bool:
    try:
        from .api_config import load_api_config

        cfg = load_api_config()
        return bool(cfg.get("enableVisionOcr") and cfg.get("apiKey"))
    except Exception:
        return False


def _effective_tesseract_lang() -> str:
    explicit = os.environ.get("GRADEFORGE_TESSERACT_LANG", "").strip()
    if explicit:
        return explicit
    search_dirs = [LOCAL_TESSDATA_DIR] if LOCAL_TESSDATA_DIR is not None else []
    env_prefix = os.environ.get("TESSDATA_PREFIX")
    if env_prefix:
        search_dirs.append(Path(env_prefix))
    search_dirs.extend([Path("/opt/homebrew/share/tessdata"), Path("/usr/local/share/tessdata")])
    for d in search_dirs:
        if d and (d / "chi_sim.traineddata").exists():
            return "eng+chi_sim"
    return "eng"


def _ocr_pil_image(
    image: Image.Image,
    *,
    lock_upright: bool = False,
    strip_red_ink: bool = False,
) -> tuple[str, list[str]]:
    warnings: list[str] = []
    if strip_red_ink:
        cleaned_rgb, masked_red = strip_red_examiner_annotations_rgb(image)
        if masked_red:
            image = cleaned_rgb
            warnings.append("Masked red-ink examiner annotations before blind student-script grading.")
    rgb_for_vision = prepare_rgb_for_vision(image)
    candidates: list[OcrCandidate] = []
    last_error = ""

    # Tier 1A: Multi-engine on-device neural OCR (Apple Vision ANE v3 tiled + RapidOCR PP-OCRv4 ONNX)
    if apple_vision_available() or rapidocr_available():
        try:
            spread_parts = orient_and_split_spread_rgb(
                image,
                max_side=1850,
                enable_deskew=not lock_upright,
                lock_upright=lock_upright,
            )
            v_texts: list[str] = []
            v_confs: list[float] = []
            v_words_total = 0
            v_rot = spread_parts[0][1] if spread_parts else 0
            v_skew = spread_parts[0][2] if spread_parts else 0.0
            if spread_parts:
                rgb_for_vision = spread_parts[0][0]
            if len(spread_parts) == 2:
                warnings.append("Split two-page open booklet spread into Left & Right pages for full-resolution OCR.")
            if abs(v_skew) >= 0.5:
                warnings.append(f"Deskewed scanned page by {v_skew:+.1f}°.")
            for p_rgb, _p_rot, _p_skew, p_obs, side_tag in spread_parts:
                fused_obs = run_on_device_ensemble_ocr(p_rgb, base_observations=p_obs or None, include_words=False)
                if not fused_obs:
                    continue
                pt_txt, pt_conf, pt_words = reconstruct_layout_from_boxes(fused_obs)
                if not pt_txt.strip():
                    continue
                if side_tag and len(spread_parts) == 2:
                    v_texts.append(f"--- BOOKLET {side_tag.upper()} PAGE ---\n{pt_txt.strip()}")
                else:
                    v_texts.append(pt_txt.strip())
                v_confs.append(pt_conf)
                v_words_total += pt_words
            v_text = "\n\n".join(v_texts).strip()
            v_conf = (sum(v_confs) / len(v_confs)) if v_confs else 0.0
            if v_text:
                v_score = _score_ocr_candidate(v_text, v_conf, v_words_total) + (18.0 if v_words_total >= 8 else 0.0)
                candidates.append(
                    OcrCandidate(
                        rotation=v_rot,
                        text=v_text,
                        confidence=v_conf,
                        word_count=v_words_total,
                        score=v_score,
                    )
                )
        except Exception as exc:
            last_error = str(exc)

    best_tier1a = max(candidates, key=lambda c: c.score) if candidates else None
    skip_heavy_tesseract = bool(best_tier1a and best_tier1a.confidence >= 76.0 and best_tier1a.word_count >= 8)

    # Tier 1B: Deskewed + ruled-line/shadow-normalized Tesseract OCR (including 4-way rotation search whenever weak)
    if tesseract_available() and not skip_heavy_tesseract:
        base_gray = _prepare_image_for_ocr(image)
        processed, skew_angle = (base_gray, 0.0) if lock_upright else deskew_grayscale_image(base_gray)
        if abs(skew_angle) >= 0.5 and not any("Deskewed" in w for w in warnings):
            warnings.append(f"Deskewed scanned page by {skew_angle:+.1f}°.")
        with tempfile.TemporaryDirectory(prefix="gradeforge_ocr_") as tmp_dir:
            binary = _working_tesseract_binary() or "tesseract"
            image_path = Path(tmp_dir) / "page_0.png"
            processed.save(image_path)
            first_candidate, first_error = _run_tesseract_candidate(binary, image_path, 0)
            if first_candidate:
                candidates.append(first_candidate)
            if first_error:
                last_error = first_error

            best_zero = max((c.score for c in candidates), default=0.0)
            if not first_candidate or first_candidate.confidence < 65 or first_candidate.word_count < 12:
                handwriting_img = _prepare_handwriting_image_for_ocr(processed)
                hw_path = Path(tmp_dir) / "page_hw.png"
                handwriting_img.save(hw_path)
                hw_candidate, hw_error = _run_tesseract_candidate(binary, hw_path, 0, psm="6")
                if hw_candidate:
                    candidates.append(hw_candidate)
                elif hw_error:
                    last_error = hw_error
                best_zero = max((c.score for c in candidates), default=0.0)

            # Always check 90°/180°/270° if 0° candidates look weak UNLESS native PDF headers locked upright=0°!
            if best_zero < 220 and not lock_upright:
                for rotation in (90, 180, 270):
                    candidate_image = processed.rotate(rotation, expand=True)
                    rot_path = Path(tmp_dir) / f"page_{rotation}.png"
                    candidate_image.save(rot_path)
                    candidate, error = _run_tesseract_candidate(binary, rot_path, rotation)
                    if candidate:
                        candidates.append(candidate)
                    if error:
                        last_error = error

    best_local = sorted(candidates, key=lambda item: item.score, reverse=True)[0] if candidates else None
    if best_local and best_local.rotation in {90, 180, 270} and (not best_tier1a or best_local.rotation != best_tier1a.rotation):
        rgb_for_vision = prepare_rgb_for_vision(image).rotate(best_local.rotation, expand=True)
    ink_ratio = estimate_ink_ratio(image)
    needs_on_device_vlm_fallback = best_local is None or (best_local.word_count < 3 and ink_ratio > 0.012)

    # Tier 2: Conditional 100% on-device Offline VLM fallback only when Tier 1A/1B extracted <3 words on an inky page
    # (Full rubric-aware sub-question zone Offline VLM + OpenCV runs in Stage 0 of gen_orchestrator.py)
    if needs_on_device_vlm_fallback:
        vision_text = _try_vision_ocr_if_enabled(rgb_for_vision)
        if vision_text:
            vision_words = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", vision_text))
            candidates.append(
                OcrCandidate(
                    rotation=0,
                    text=vision_text,
                    confidence=88.0,
                    word_count=vision_words,
                    score=_score_ocr_candidate(vision_text, 88.0, vision_words) + 30.0,
                    warning="Enhanced transcription using On-Device Hybrid VLM OCR (0 cloud tokens).",
                )
            )

    if not candidates:
        if not apple_vision_available() and not rapidocr_available() and not tesseract_available():
            return "", ["No local OCR engine (Apple Vision, RapidOCR, or Tesseract) is installed or configured."]
        return "", [f"OCR failed: {last_error or 'no OCR candidates completed.'}"]

    best = sorted(candidates, key=lambda item: item.score, reverse=True)[0]
    text = best.text.strip()
    if not text:
        warnings.append("OCR ran successfully but found little or no text.")
    if best.rotation:
        warnings.append(f"OCR selected a {best.rotation} degree rotation for the clearest reading order.")
    if best.confidence and best.confidence < 45 and best.word_count >= 8:
        warnings.append(f"OCR average confidence was low ({best.confidence:.0f}%). Review the extracted text.")
    if best.warning:
        warnings.append(best.warning)
    return text, warnings


def _is_gemini_provider_active() -> bool:
    try:
        from .api_config import load_api_config

        return str(load_api_config().get("provider") or "").lower() == "gemini"
    except Exception:
        return False


def _try_vision_ocr_if_enabled(rgb_image: Image.Image) -> str:
    try:
        from .api_config import load_api_config
        from .on_device_hybrid_ocr import transcribe_image_on_device_hybrid

        cfg = load_api_config()
        if not cfg.get("enableVisionOcr"):
            return ""
        buf = io.BytesIO()
        rgb_image.save(buf, format="PNG")
        text, _meta = transcribe_image_on_device_hybrid(buf.getvalue())
        return text.strip()
    except Exception as exc:
        log(f"On-device Hybrid Vision OCR fallback skipped: {exc}", "WARNING")
        return ""


def _run_tesseract_candidate(
    binary: str,
    image_path: Path,
    rotation: int,
    *,
    psm: str = "3",
) -> tuple[Optional[OcrCandidate], str]:
    lang = _effective_tesseract_lang()
    base_command = [binary, str(image_path), "stdout"]
    command_sets = []
    if LOCAL_TESSDATA_DIR is not None:
        command_sets.append([*base_command, "--tessdata-dir", str(LOCAL_TESSDATA_DIR), "-l", lang, "--oem", "1", "--psm", psm, "tsv"])
    command_sets.append([*base_command, "-l", lang, "--oem", "1", "--psm", psm, "tsv"])

    last_error = ""
    for command in command_sets:
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=TESSERACT_TIMEOUT_SECONDS,
                env=os.environ.copy(),
            )
            if completed.returncode == 0:
                text, confidence, word_count = _text_from_tesseract_tsv(completed.stdout)
                if not text.strip():
                    text = _run_tesseract_plain_text(binary, image_path, lang)
                    confidence = 0.0
                    word_count = len(re.findall(r"\b\w+\b", text))
                return OcrCandidate(
                    rotation=rotation,
                    text=text,
                    confidence=confidence,
                    word_count=word_count,
                    score=_score_ocr_candidate(text, confidence, word_count),
                ), ""
            last_error = completed.stderr.strip() or f"exit code {completed.returncode}"
        except subprocess.TimeoutExpired:
            last_error = f"Tesseract timed out after {TESSERACT_TIMEOUT_SECONDS}s."
        except Exception as exc:
            last_error = str(exc)
    return None, last_error


def _run_tesseract_plain_text(binary: str, image_path: Path, lang: str) -> str:
    base_command = [binary, str(image_path), "stdout"]
    command_sets = []
    if LOCAL_TESSDATA_DIR is not None:
        command_sets.append([*base_command, "--tessdata-dir", str(LOCAL_TESSDATA_DIR), "-l", lang, "--oem", "1", "--psm", "6"])
    command_sets.append([*base_command, "-l", lang, "--oem", "1", "--psm", "6"])
    for command in command_sets:
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=TESSERACT_TIMEOUT_SECONDS,
                env=os.environ.copy(),
            )
        except Exception:
            continue
        if completed.returncode == 0 and completed.stdout.strip():
            return completed.stdout.strip()
    return ""


def _text_from_tesseract_tsv(tsv: str) -> tuple[str, float, int]:
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t")
    words: list[dict[str, Any]] = []
    confidences: list[float] = []
    for row in reader:
        text = (row.get("text") or "").strip()
        if not text:
            continue
        try:
            confidence = float(row.get("conf") or -1)
        except ValueError:
            confidence = -1
        if confidence >= 0:
            confidences.append(confidence)
        words.append(row)

    if not words:
        return "", 0.0, 0

    def key(row: dict[str, Any]) -> tuple[int, int, int, int, int]:
        return (
            _int_field(row, "page_num"),
            _int_field(row, "block_num"),
            _int_field(row, "par_num"),
            _int_field(row, "line_num"),
            _int_field(row, "word_num"),
        )

    words.sort(key=key)
    heights = [_int_field(row, "height") for row in words if _int_field(row, "height") > 0]
    avg_height = (sum(heights) / len(heights)) if heights else 18.0
    col_gap_threshold = max(42, int(avg_height * 3.5))

    lines: list[str] = []
    current_key: Optional[tuple[int, int, int, int]] = None
    current_rows: list[dict[str, Any]] = []
    previous_block: Optional[tuple[int, int]] = None

    def _join_line_rows(line_rows: list[dict[str, Any]]) -> str:
        if not line_rows:
            return ""
        line_rows.sort(key=lambda r: (_int_field(r, "left"), _int_field(r, "word_num")))
        lefts = [_int_field(r, "left") for r in line_rows]
        rights = [_int_field(r, "left") + _int_field(r, "width") for r in line_rows]
        line_span = (max(rights) - min(lefts)) if lefts and rights else 0
        parts: list[str] = []
        for idx, r in enumerate(line_rows):
            tok = (r.get("text") or "").strip()
            if idx > 0:
                prev_right = _int_field(line_rows[idx - 1], "left") + _int_field(line_rows[idx - 1], "width")
                gap = _int_field(r, "left") - prev_right
                parts.append(" | " if (line_span >= 220 and prev_right > 0 and gap >= col_gap_threshold) else " ")
            parts.append(tok)
        return "".join(parts)

    for row in words:
        page_block = (_int_field(row, "page_num"), _int_field(row, "block_num"))
        line_key = (
            _int_field(row, "page_num"),
            _int_field(row, "block_num"),
            _int_field(row, "par_num"),
            _int_field(row, "line_num"),
        )
        if current_key is not None and line_key != current_key:
            if current_rows:
                lines.append(_join_line_rows(current_rows))
            current_rows = []
            if previous_block is not None and page_block != previous_block and lines and lines[-1] != "":
                lines.append("")
        current_key = line_key
        previous_block = page_block
        current_rows.append(row)

    if current_rows:
        lines.append(_join_line_rows(current_rows))

    confidence = sum(confidences) / len(confidences) if confidences else 0.0
    return "\n".join(line for line in lines if line is not None).strip(), confidence, len(words)


def _score_ocr_candidate(text: str, confidence: float, word_count: int) -> float:
    normalized = text.strip()
    if not normalized:
        return 0.0
    alnum = len(re.findall(r"[A-Za-z0-9]", normalized))
    line_count = len([line for line in normalized.splitlines() if line.strip()])
    garbage = len(re.findall(r"[|_~{}<>]", normalized))
    return word_count * 8 + alnum * 0.35 + line_count * 1.5 + confidence * 1.2 - garbage * 3


def _int_field(row: dict[str, Any], key: str) -> int:
    try:
        return int(row.get(key) or 0)
    except ValueError:
        return 0


def _prepare_image_for_ocr(image: Image.Image) -> Image.Image:
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(background, rgba).convert("RGB")
    elif image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    grayscale = ImageOps.grayscale(image)

    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
    width, height = grayscale.size
    longest = max(width, height)
    if longest > 2600:
        scale = 2600 / longest
        grayscale = grayscale.resize((max(1, int(width * scale)), max(1, int(height * scale))), resampling)
    elif longest < 1200:
        scale = 1200 / longest
        grayscale = grayscale.resize((max(1, int(width * scale)), max(1, int(height * scale))), resampling)

    grayscale = ImageOps.autocontrast(grayscale)
    grayscale = grayscale.filter(ImageFilter.SHARPEN)
    return grayscale


def _prepare_handwriting_image_for_ocr(image: Image.Image) -> Image.Image:
    """Normalize uneven shadows, suppress ruled lines, and boost faint handwritten ink/pencil strokes."""
    base = image if image.mode == "L" else _prepare_image_for_ocr(image)
    try:
        import numpy as np

        radius = max(24, min(base.size) // 12)
        blurred = base.filter(ImageFilter.MaxFilter(size=5)).filter(ImageFilter.BoxBlur(radius=radius))
        fg = np.asarray(base, dtype=np.float32)
        bg = np.maximum(np.asarray(blurred, dtype=np.float32), 24.0)
        normalized = np.clip((fg / bg) * 252.0, 0.0, 255.0)
        normalized = suppress_ruled_lines(normalized)
        white_level = max(180.0, float(np.percentile(normalized, 90)))
        ink_pixels = normalized[normalized < white_level - 18.0]
        black_level = float(np.percentile(ink_pixels, 10)) if ink_pixels.size >= 20 else 0.0
        black_level = min(black_level, white_level - 65.0)
        stretched = np.clip((normalized - black_level) / max(35.0, white_level - black_level) * 255.0, 0.0, 255.0)
        # Soft gamma darkening for faint pencil strokes without harsh binary speckle
        gamma = np.power(stretched / 255.0, 1.2) * 255.0
        result = Image.fromarray(gamma.astype(np.uint8), mode="L")
        return result.filter(ImageFilter.UnsharpMask(radius=1.4, percent=140, threshold=3))
    except Exception:
        return ImageOps.autocontrast(base, cutoff=2)


def _tesseract_candidates() -> list[str]:
    candidates: list[str] = []
    explicit = os.environ.get("GRADEFORGE_TESSERACT_BINARY")
    if explicit:
        path = Path(explicit).expanduser()
        if path.exists() and os.access(path, os.X_OK):
            candidates.append(str(path))
    discovered = shutil.which("tesseract")
    for brew_cand in ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract"):
        if brew_cand not in candidates and Path(brew_cand).exists() and os.access(brew_cand, os.X_OK):
            candidates.append(brew_cand)
    if discovered and discovered not in candidates:
        candidates.append(discovered)
    return candidates


def _tesseract_probe() -> tuple[Optional[str], Optional[str], Optional[str]]:
    return _tesseract_probe_cached(
        os.environ.get("GRADEFORGE_TESSERACT_BINARY", ""),
        os.environ.get("PATH", ""),
    )


@lru_cache(maxsize=4)
def _tesseract_probe_cached(_explicit: str, _path: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    last_error: Optional[str] = None
    for binary in _tesseract_candidates():
        try:
            completed = subprocess.run(
                [binary, "--version"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except Exception as exc:
            last_error = str(exc)
            continue
        if completed.returncode == 0:
            first_line = completed.stdout.splitlines()[0].strip() if completed.stdout else binary
            return binary, first_line, None
        last_error = completed.stderr.strip() or f"exit code {completed.returncode}"
    return None, None, last_error


def _working_tesseract_binary() -> Optional[str]:
    return _tesseract_probe()[0]


def render_student_pages_with_metadata(
    uploads: list[UploadedDocument],
    *,
    max_pages: int = 8,
) -> list[dict[str, Any]]:
    """Render uploaded student PDFs or images into PNG byte buffers with page/file metadata."""
    rendered: list[dict[str, Any]] = []
    fitz: Any = None
    try:
        fitz = _import_pymupdf()
    except Exception:
        fitz = None

    for upload in uploads:
        if len(rendered) >= max_pages:
            break
        suffix = Path(upload.file_name).suffix.lower()
        ctype = (upload.content_type or "").lower()
        try:
            if suffix == ".pdf" or ctype == "application/pdf":
                if fitz is None:
                    continue
                with fitz.open(stream=upload.data, filetype="pdf") as pdf:
                    for page_idx in range(min(len(pdf), max_pages - len(rendered))):
                        page = pdf[page_idx]
                        delta_cw = ensure_pdf_page_upright(page)
                        native_txt = page.get_text("text") or ""
                        lock_up = _page_has_upright_native_headers(native_txt, delta_cw)
                        pix = page.get_pixmap(dpi=160, alpha=False)
                        raw_png = pix.tobytes("png")
                        with Image.open(io.BytesIO(raw_png)) as p_im:
                            clean_im, red_masked = strip_red_examiner_annotations_rgb(p_im) if upload.role == "student_paper" else (p_im, False)
                            if _page_needs_ocr(page, native_txt) and apple_vision_available() and not lock_up:
                                oriented_rgb, p_rot, p_skew, _ = orient_and_deskew_rgb(
                                    clean_im, max_side=1600, enable_deskew=True
                                )
                                if p_rot or abs(p_skew) >= 0.45 or red_masked:
                                    p_buf = io.BytesIO()
                                    oriented_rgb.save(p_buf, format="PNG", optimize=True)
                                    raw_png = p_buf.getvalue()
                            elif red_masked:
                                p_buf = io.BytesIO()
                                clean_im.save(p_buf, format="PNG", optimize=True)
                                raw_png = p_buf.getvalue()
                        rendered.append(
                            {
                                "pageNumber": page_idx + 1,
                                "globalIndex": len(rendered) + 1,
                                "fileName": upload.file_name,
                                "pngBytes": raw_png,
                            }
                        )
            elif suffix in IMAGE_EXTENSIONS or ctype.startswith("image/"):
                with Image.open(io.BytesIO(upload.data)) as im:
                    clean_im, _ = strip_red_examiner_annotations_rgb(im) if upload.role == "student_paper" else (im, False)
                    if apple_vision_available():
                        rgb, _, _, _ = orient_and_deskew_rgb(clean_im, max_side=1600, enable_deskew=True)
                    else:
                        rgb = ImageOps.exif_transpose(clean_im).convert("RGB")
                        max_side = max(rgb.size)
                        if max_side > 1600:
                            scale = 1600 / max_side
                            resampling = getattr(Image, "Resampling", Image).LANCZOS
                            rgb = rgb.resize((max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale))), resampling)
                    buf = io.BytesIO()
                    rgb.save(buf, format="PNG", optimize=True)
                    rendered.append(
                        {
                            "pageNumber": 1,
                            "globalIndex": len(rendered) + 1,
                            "fileName": upload.file_name,
                            "pngBytes": buf.getvalue(),
                        }
                    )
        except Exception:
            continue
    return rendered


def render_upload_preview_images(uploads: list[UploadedDocument], *, max_pages: int = 4) -> list[bytes]:
    """Render uploaded student PDFs or images into clean PNG byte buffers for multimodal grading."""
    return [item["pngBytes"] for item in render_student_pages_with_metadata(uploads, max_pages=max_pages)]

