# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Shared report typography, math prettification, diagnostics, localization, and annotated scan overlays."""

from __future__ import annotations

import base64
import hashlib
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw, ImageFont

from .config import PAGE_ASSETS_DIR
from .extraction import clean_corrupted_math_font_text
from .image_io import encode_pil_jpeg, encode_pil_png
from .narrative import (
    build_question_student_comment,
    build_student_summary,
    clean_report_text,
    rank_student_summary_highlights,
)
from .precision import (
    _BENIGN_PIPELINE_WARNING_RE,
    evaluate_marking_confidence_and_revision,
    extract_row_scanned_answer,
)
from .rubric import is_exam_cover_or_instruction_page_text, split_question_hierarchy
from .schemas import BreakdownItem, MarkingResult


WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"

XML_INVALID_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-]+")

_AUX_OCR_TAIL_RE = re.compile(r"\n\s*\[On-Device\s+OCR[^\]]*\][\s\S]*$", re.IGNORECASE)
_INTERNAL_MARKER_LINE_RE = re.compile(
    r"(?im)^\s*(?:\[(?:Re-attributed|Shared\s+Question|Shared/Routed|On-Device\s+OCR|QUESTION_ZONE|PAGE\s+\d+)[^\]]*\]\s*:?\s*"
    r"|---\s*(?:BOOKLET|PDF\s+PAGE|Page)\b[^\n]*---\s*)"
)
_INLINE_INTERNAL_TAG_RE = re.compile(
    r"\[(?:Re-attributed|Shared\s+Question|Shared/Routed|On-Device\s+OCR|QUESTION_ZONE)[^\]]*\]\s*:?\s*",
    re.IGNORECASE,
)
_REVOKED_BRACKET_RE = re.compile(r"\[Revoked\s*:\s*([^\]]+)\]", re.IGNORECASE)
_REVOKED_OPEN_RE = re.compile(r"\[Revoked\s*:\s*", re.IGNORECASE)
_CLOSED_THINK_BLOCK_RE = re.compile(
    r"<(?:think|reasoning|thought)\b[^>]*>.*?</(?:think|reasoning|thought)>",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_THINK_TAIL_RE = re.compile(
    r"<(?:think|reasoning|thought)\b[^>]*>.*$",
    re.IGNORECASE | re.DOTALL,
)
_COVER_QUOTE_NOISE_RE = re.compile(
    r"(?i)(?:you\s+should\s+show\s+sufficient\s+working|fill\s+in\s+the\s+boxes\s+at\s+the\s+top|"
    r"answer\s+(?:all\s+)?(?:the\s+)?questions\s+in\s+the\s+spaces\s+provided|"
    r"total\s+mark\s+for\s+this\s+paper|there\s+may\s+be\s+more\s+space\s+than\s+you\s+need)"
)

_LATEX_SYMBOL_MAP: tuple[tuple[str, str], ...] = (
    (r"\pm", "±"),
    (r"\mp", "∓"),
    (r"\times", "×"),
    (r"\div", "÷"),
    (r"\cdot", "·"),
    (r"\leq", "≤"),
    (r"\le", "≤"),
    (r"\geq", "≥"),
    (r"\ge", "≥"),
    (r"\neq", "≠"),
    (r"\ne", "≠"),
    (r"\approx", "≈"),
    (r"\equiv", "≡"),
    (r"\infty", "∞"),
    (r"\therefore", "∴"),
    (r"\because", "∵"),
    (r"\Rightarrow", "⇒"),
    (r"\implies", "⇒"),
    (r"\rightarrow", "→"),
    (r"\to", "→"),
    (r"\alpha", "α"),
    (r"\beta", "β"),
    (r"\gamma", "γ"),
    (r"\delta", "δ"),
    (r"\Delta", "Δ"),
    (r"\theta", "θ"),
    (r"\lambda", "λ"),
    (r"\mu", "μ"),
    (r"\pi", "π"),
    (r"\sigma", "σ"),
    (r"\omega", "ω"),
    (r"\varphi", "φ"),
    (r"\phi", "φ"),
    (r"\notin", "∉"),
    (r"\in", "∈"),
    (r"\angle", "∠"),
    (r"\perp", "⊥"),
    (r"\parallel", "∥"),
    (r"\cup", "∪"),
    (r"\cap", "∩"),
    (r"\emptyset", "∅"),
    (r"\ldots", "…"),
    (r"\cdots", "…"),
)
_LATEX_SYMBOL_DICT: dict[str, str] = dict(_LATEX_SYMBOL_MAP)
_LATEX_SYMBOL_ALT_RE = re.compile(
    r"(?:" + "|".join(re.escape(src) for src, _ in sorted(_LATEX_SYMBOL_MAP, key=lambda kv: -len(kv[0]))) + r")(?![A-Za-z])"
)

_LATEX_ALIGN_ENV_RE = re.compile(r"\\(?:begin|end)\{(?:aligned|align\*?|array|matrix|pmatrix|bmatrix|cases)\}")
_LATEX_LEFT_RIGHT_RE = re.compile(r"\\(?:left|right)\b")
_LATEX_INLINE_DELIM_RE = re.compile(r"\\[\(\)\[\]]")
_LATEX_SPACE_CMD_RE = re.compile(r"\\(?:quad|qquad|,|;|!)")
_LATEX_TEXT_CMD_RE = re.compile(r"\\(?:text|mathrm|mathbf|mathit)\{([^{}]*)\}")
_LATEX_SQRT_RE = re.compile(r"\\sqrt\s*\{([^{}]+)\}")
_LATEX_SQRT_SHORT_RE = re.compile(r"\\sqrt\s*([A-Za-z0-9])(?![A-Za-z0-9{])")
_LATEX_FRAC_RE = re.compile(r"\\[dt]?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}")
_LATEX_FRAC_SHORT_RE = re.compile(r"\\[dt]?frac\s*([A-Za-z0-9])\s*([A-Za-z0-9])(?![A-Za-z0-9{])")
_SIMPLE_FRAC_OPERAND_RE = re.compile(r"[A-Za-z0-9α-ωπθ√]+")
_LATEX_MATHBB_RE = re.compile(r"\\mathbb\{([RNZQC])\}")
_LATEX_FUNC_BS_RE = re.compile(
    r"\\(arcsin|arccos|arctan|sinh|cosh|tanh|cosec|sin|cos|tan|sec|csc|cot|ln|log|exp|lim|max|min)(?![A-Za-z])"
)
_LATEX_DEG_RE = re.compile(r"\^\{\s*\\circ\s*\}|\^\\circ|\\circ(?![A-Za-z])")
_LATEX_INV_RE = re.compile(r"\^\{\s*-1\s*\}")
_MATHBB_MAP = {"R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ"}
_LATEX_SUM_BOUNDS_RE = re.compile(r"\\sum_\{([^{}]+)\}\^\{([^{}]+)\}")
_LATEX_INT_BOUNDS_RE = re.compile(r"\\int_\{([^{}]+)\}\^\{([^{}]+)\}")
_DISPLAY_DOLLAR_RE = re.compile(r"\$\$([\s\S]+?)\$\$")
_INLINE_DOLLAR_RE = re.compile(r"(?<!\\)\$([^$\n]{1,120}?)(?<!\\)\$")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")

_MATH_MARK_CODE_RE = re.compile(r"^(?:D*M|A|B)\d", re.IGNORECASE)
_M_CODE_RE = re.compile(r"^D*M\d")
_A_CODE_RE = re.compile(r"^A\d")
_B_CODE_RE = re.compile(r"^B\d")
_UNIT_ISSUE_HINT_RE = re.compile(r"(?:deduct|missing|lost|error|wrong|incorrect|penalt|扣|缺|错|失分|漏)", re.IGNORECASE)
_BENIGN_UNIT_RE = re.compile(
    r"^(?:ok\b|not\s+applicable\b|n/a\b|none\b)|(?:无单位|无物理单位|不涉及单位|不涉及有效数字|不适用|未要求标注|no\s+unit)",
    re.IGNORECASE,
)
_MOD_CONFLICT_RE = re.compile(
    r"(?:adjust|chang|reduc|increas|revok|discrepanc|overrid|修改|调整|改判|扣减|分歧)",
    re.IGNORECASE,
)
_MOD_ROUTINE_RE = re.compile(
    r"(?:已确认\s*Pass\s*1|confirmed\s+pass\s*1|pass\s*1\s+confirmed)",
    re.IGNORECASE,
)
_LEXICAL_DELTA_RE = re.compile(r"^\s*(?:Q[^\s:：]*[（(][^）)]*[）)]\s*[:：]\s*)?Large\s+delta\s+vs\s+lexical\s+pre-?check\b", re.IGNORECASE)
_LEADING_Q_REF_RE = re.compile(r"^\s*Q([^\s:：(（]+)", re.IGNORECASE)


def _float_val(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _resolve_total_awarded(result: dict[str, Any], breakdown: Optional[list[dict[str, Any]]] = None) -> float:
    """Resolve awarded total from modern `totalAwarded`, history `awardedMarks`, or sum of breakdown rows."""
    for key in ("totalAwarded", "awardedMarks"):
        raw = result.get(key)
        if raw is not None and str(raw).strip() != "":
            try:
                return float(raw)
            except (TypeError, ValueError):
                continue
    rows = breakdown if breakdown is not None else list(result.get("breakdown") or [])
    return sum(_float_val(r.get("marks")) for r in rows if isinstance(r, dict))


def _clean_quote_snippet(value: Any) -> str:
    """Strip redundant outer ASCII/curly quotation marks from extracted verbatim quotes."""
    txt = _clean_xml(str(value or "")).strip()
    while len(txt) >= 2 and (
        (txt[0] == '"' and txt[-1] == '"')
        or (txt[0] == "“" and txt[-1] == "”")
        or (txt[0] == "'" and txt[-1] == "'")
    ):
        txt = txt[1:-1].strip()
    return txt.strip('“”"')


def _num(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return "0"


def _strip_auxiliary_ocr_supplement(text: str) -> str:
    """Drop trailing noisy [On-Device OCR] blocks when clean primary transcription exists."""
    if "[On-Device" not in text and "[on-device" not in text.lower():
        return text
    m = _AUX_OCR_TAIL_RE.search(text)
    if m and len(text[: m.start()].strip()) >= 3:
        return text[: m.start()].strip()
    return text


def _truncate_clean(text: str, limit: int) -> str:
    """Truncate text cleanly at word/clause boundaries with ellipsis (never mid-word without ellipsis)."""
    txt = str(text or "").strip()
    if len(txt) <= limit or limit <= 4:
        return txt
    win_start = max(1, limit - 24)
    cut = -1
    for sep in (" ", "。", "；", "，", ";", ",", "/"):
        idx = txt.rfind(sep, win_start, limit)
        if idx > cut:
            cut = idx
    if cut <= 0:
        cut = limit - 1
    out = txt[:cut].rstrip(" ,;/，；")
    return f"{out}…" if out else (txt[: limit - 1] + "…")


def _repl_frac(m: re.Match[str]) -> str:
    num = m.group(1).strip()
    den = m.group(2).strip()
    n_part = num if _SIMPLE_FRAC_OPERAND_RE.fullmatch(num) else f"({num})"
    d_part = den if _SIMPLE_FRAC_OPERAND_RE.fullmatch(den) else f"({den})"
    return f"{n_part}/{d_part}"


def _repl_sqrt(m: re.Match[str]) -> str:
    inner = m.group(1).strip()
    return f"√({inner})" if len(inner) > 2 else f"√{inner}"


def _prettify_math_text(value: Any) -> str:
    """Convert raw LaTeX / OCR internal markers into clean, readable mathematical typography for PDF/DOCX/HTML."""
    text = clean_corrupted_math_font_text(str(value or ""))
    if not text:
        return ""
    text = _strip_auxiliary_ocr_supplement(text)
    if "<" in text:
        text = _CLOSED_THINK_BLOCK_RE.sub("", text)
        text = _UNCLOSED_THINK_TAIL_RE.sub("", text)
    if "[" in text or "---" in text:
        text = _INTERNAL_MARKER_LINE_RE.sub("", text)
        text = _INLINE_INTERNAL_TAG_RE.sub("", text)
        text = _REVOKED_BRACKET_RE.sub(r"\1", text)
        text = _REVOKED_OPEN_RE.sub("", text)

    if "\\" in text or "&=" in text or "^{-1}" in text:
        text = _LATEX_INLINE_DELIM_RE.sub("", text)
        text = _LATEX_ALIGN_ENV_RE.sub("", text)
        text = _LATEX_LEFT_RIGHT_RE.sub("", text)
        text = _LATEX_SPACE_CMD_RE.sub(" ", text)
        text = _LATEX_TEXT_CMD_RE.sub(r"\1", text)
        text = _LATEX_MATHBB_RE.sub(lambda m: _MATHBB_MAP.get(m.group(1), m.group(1)), text)
        text = _LATEX_DEG_RE.sub("°", text)
        text = _LATEX_INV_RE.sub("⁻¹", text)
        text = text.replace("&=", "=").replace("\\\\", "\n")
        text = _LATEX_SQRT_RE.sub(_repl_sqrt, text)
        text = _LATEX_SQRT_SHORT_RE.sub(r"√\1", text)
        for _ in range(2):
            if "frac" not in text:
                break
            text = _LATEX_FRAC_RE.sub(_repl_frac, text)
            text = _LATEX_FRAC_SHORT_RE.sub(r"\1/\2", text)
        text = _LATEX_FUNC_BS_RE.sub(r"\1", text)
        if "\\sum" in text or "\\int" in text:
            text = _LATEX_SUM_BOUNDS_RE.sub(r"∑(\1..\2)", text)
            text = _LATEX_INT_BOUNDS_RE.sub(r"∫(\1..\2)", text)
            text = text.replace(r"\sum", "∑").replace(r"\int", "∫")
        if "\\" in text:
            text = _LATEX_SYMBOL_ALT_RE.sub(lambda m: _LATEX_SYMBOL_DICT[m.group(0)], text)

    if "$" in text:
        text = _DISPLAY_DOLLAR_RE.sub(r"\1", text)
        text = _INLINE_DOLLAR_RE.sub(r"\1", text)
    if "\n\n\n" in text:
        text = _MULTI_NEWLINE_RE.sub("\n\n", text)
    return XML_INVALID_CHARS_RE.sub("", text).strip()


def _clean_xml(value: Any) -> str:
    return _prettify_math_text(value)


def _is_benign_unit_check(val: Any) -> bool:
    s = _clean_xml(str(val or ""))
    if not s:
        return True
    if _UNIT_ISSUE_HINT_RE.search(s):
        return False
    return bool(_BENIGN_UNIT_RE.search(s))


def _is_routine_moderator_confirmation(val: Any) -> bool:
    s = _clean_xml(str(val or ""))
    if not s:
        return True
    if _MOD_CONFLICT_RE.search(s):
        return False
    return bool(_MOD_ROUTINE_RE.search(s))


def _effective_review_state(row: dict[str, Any]) -> tuple[bool, list[str]]:
    """Filter stale lexical-precheck delta warnings from high-confidence symbolic/code-rubric items."""
    q_conf_val = max(0.05, min(0.99, _float_val(row.get("confidence"), 0.88)))
    q_conf_pct = round(q_conf_val * 100)
    raw_reasons = [_clean_xml(str(x)) for x in (row.get("reviewReasons") or []) if str(x).strip()]
    ledger = [pt for pt in (row.get("pointLedger") or []) if isinstance(pt, dict)]
    has_math_codes = any(
        bool(_MATH_MARK_CODE_RE.match(str(pt.get("markCode") or "").strip()))
        for pt in ledger
    )
    has_verified_quotes = any(bool(pt.get("quoteVerified") or str(pt.get("verbatimQuote") or "").strip()) for pt in ledger)
    can_filter_lexical = q_conf_val >= 0.78 and (has_math_codes or has_verified_quotes)

    kept_reasons = [r for r in raw_reasons if not (can_filter_lexical and _LEXICAL_DELTA_RE.search(r))]
    raw_flag = bool(row.get("reviewFlag", False))
    if can_filter_lexical and raw_reasons and not kept_reasons and q_conf_pct >= 76:
        return False, []
    q_flagged = raw_flag or (q_conf_pct < 76) or bool(kept_reasons)
    return q_flagged, kept_reasons


def safe_export_filename(student_name: str = "Student", paper_title: str = "Assessment", ext: str = "pdf") -> str:
    clean_ext = ext.lstrip(".").lower() or "pdf"
    parts = []
    for raw in (student_name, paper_title):
        token = re.sub(r"_+", "_", SAFE_FILENAME_RE.sub("_", str(raw or "").strip())).strip("._-")
        if token:
            parts.append(token[:36].strip("._-"))
    stem = re.sub(r"_+", "_", "_".join(parts)) if parts else "Report"
    return f"GradeForge_{stem}.{clean_ext}"


def _status_color_for_row(row: dict[str, Any]) -> str:
    m_val = _float_val(row.get("marks"))
    max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
    ratio = max(0.0, min(1.0, m_val / max_q))
    if ratio >= 0.75:
        return "green"
    if m_val > 0:
        return "yellow"
    return "red"


def _palette_for_status(status_color: str) -> dict[str, Any]:
    """Calm Apple HIG tonal palette matching workbench.css (Apple Blue / warm amber-slate / quiet graphite)."""
    if status_color == "green":
        return {
            "hex_border": "#007AFF",
            "hex_bg": "#EBF3FF",
            "hex_card_bg": "#F5F9FF",
            "hex_text": "#0055B3",
            "docx_fill": "EBF3FF",
            "docx_border": "007AFF",
            "rgba_fill": (0, 122, 255, 22),
            "rgba_dim_fill": (0, 122, 255, 9),
            "rgba_border": (0, 122, 255, 175),
            "rgba_dim_border": (0, 122, 255, 68),
            "rgba_badge": (29, 29, 31, 232),
            "pdf_rgb": (0.0, 0.478, 1.0),
        }
    if status_color == "yellow":
        return {
            "hex_border": "#C97A10",
            "hex_bg": "#F5F3EE",
            "hex_card_bg": "#FAF8F4",
            "hex_text": "#7A4F08",
            "docx_fill": "F5F3EE",
            "docx_border": "C97A10",
            "rgba_fill": (0, 122, 255, 14),
            "rgba_dim_fill": (120, 132, 152, 9),
            "rgba_border": (120, 132, 152, 165),
            "rgba_dim_border": (120, 132, 152, 66),
            "rgba_badge": (44, 44, 46, 228),
            "pdf_rgb": (0.76, 0.49, 0.08),
        }
    return {
        "hex_border": "#8E8E93",
        "hex_bg": "#F2F2F7",
        "hex_card_bg": "#F8F8FA",
        "hex_text": "#6E6E73",
        "docx_fill": "F2F2F7",
        "docx_border": "8E8E93",
        "rgba_fill": (142, 142, 147, 16),
        "rgba_dim_fill": (142, 142, 147, 8),
        "rgba_border": (142, 142, 147, 145),
        "rgba_dim_border": (142, 142, 147, 62),
        "rgba_badge": (58, 58, 60, 224),
        "pdf_rgb": (0.557, 0.557, 0.576),
    }


def _load_stamp_font(size: int) -> Any:
    for font_path in (
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ):
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=max(10, int(size)))
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=max(10, int(size)))
    except TypeError:
        return ImageFont.load_default()


def _candidate_page_assets_roots() -> list[Path]:
    roots: list[Path] = []
    try:
        roots.append(PAGE_ASSETS_DIR.resolve())
    except Exception:
        pass
    try:
        app_support_assets = (Path.home() / "Library" / "Application Support" / "GradeForge" / "data" / "page_assets").resolve()
        if app_support_assets not in roots:
            roots.append(app_support_assets)
    except Exception:
        pass
    return roots


def _resolve_script_page_image(pg: dict[str, Any]) -> Optional[Image.Image]:
    """Load the raster page image for a ScriptPageView from inline bytes/base64, PAGE_ASSETS_DIR, or App Support."""
    raw_bytes = pg.get("pngBytes")
    if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                return im.convert("RGB")
        except Exception:
            pass

    b64_str = str(pg.get("pngBase64") or "").strip()
    img_url = str(pg.get("imageUrl") or "").strip()
    if not b64_str and img_url.startswith("data:image/"):
        comma = img_url.find(",")
        if comma > 0:
            b64_str = img_url[comma + 1 :].strip()
    if b64_str:
        try:
            decoded = base64.b64decode(b64_str)
            with Image.open(io.BytesIO(decoded)) as im:
                return im.convert("RGB")
        except Exception:
            pass

    if img_url.startswith("/api/page-assets/"):
        rel = img_url[len("/api/page-assets/") :].lstrip("/")
        if rel:
            for assets_root in _candidate_page_assets_roots():
                try:
                    candidate = (assets_root / rel).resolve()
                    if (candidate == assets_root or assets_root in candidate.parents) and candidate.is_file():
                        with Image.open(candidate) as im:
                            return im.convert("RGB")
                except Exception:
                    continue

    img_path = str(pg.get("imagePath") or "").strip()
    if img_path:
        try:
            p = Path(img_path).resolve()
            if p.is_file():
                with Image.open(p) as im:
                    return im.convert("RGB")
        except Exception:
            pass

    return None


def _is_bogus_margin_or_barcode_box(box: dict[str, Any]) -> bool:
    """Filter out vertical 'DO NOT WRITE IN THIS AREA' margin strips and bottom-edge barcode boxes."""
    x = _float_val(box.get("x"), 0.1)
    y = _float_val(box.get("y"), 0.1)
    w = _float_val(box.get("w"), 0.5)
    h = _float_val(box.get("h"), 0.04)
    if x >= 0.835 and w <= 0.16:
        return True
    if (x + w) <= 0.075 and w <= 0.075 and h >= 0.12:
        return True
    if y >= 0.912 and h <= 0.065:
        return True
    return False


def _row_segments_for_page(row: dict[str, Any], page_num: int) -> list[dict[str, Any]]:
    raw_segs = row.get("answerSegments")
    if not isinstance(raw_segs, list) or not raw_segs:
        raw_segs = row.get("questionRegions") or []
    return [
        sg
        for sg in raw_segs
        if isinstance(sg, dict)
        and int(sg.get("page") or 0) == page_num
        and not _is_bogus_margin_or_barcode_box(sg)
    ]


def _row_credits_for_page(row: dict[str, Any], page_num: int) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    hits: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for ch in row.get("creditHighlights") or []:
        if not isinstance(ch, dict):
            continue
        hits.extend(
            (ch, b)
            for b in (ch.get("boxes") or [])
            if isinstance(b, dict) and int(b.get("page") or 0) == page_num and not _is_bogus_margin_or_barcode_box(b)
        )
    return hits


def _is_effective_cover_page(
    pg: dict[str, Any],
    *,
    page_num: int,
    total_pages: int,
    breakdown: list[dict[str, Any]],
) -> bool:
    """Detect explicit cover pages as well as legacy pre-v3.7 Page 1 cover sheets."""
    if pg.get("isCoverPage"):
        return True
    if page_num != 1 or total_pages < 2:
        return False
    p1_rows = [
        r
        for r in breakdown
        if int(_float_val(r.get("anchorPage"), 0)) == 1
        or any(int(s.get("page") or 0) == 1 for s in (r.get("answerSegments") or r.get("questionRegions") or []) if isinstance(s, dict))
    ]
    if not p1_rows:
        return not bool(pg.get("isBlankContinuation"))
    cover_hits = 0
    for r in p1_rows:
        blob = " ".join(
            [
                str(extract_row_scanned_answer(r) or ""),
                str(r.get("reasoning") or ""),
                *(str(ev) for ev in (r.get("evidence") or [])),
            ]
        )
        if _COVER_QUOTE_NOISE_RE.search(blob) or is_exam_cover_or_instruction_page_text(blob):
            cover_hits += 1
    return cover_hits > 0 and cover_hits == len(p1_rows)


def _encode_rgb_image_bytes(rgb_img: Image.Image, image_format: str = "PNG") -> bytes:
    if image_format.upper() in {"JPEG", "JPG"}:
        return encode_pil_jpeg(rgb_img, quality=88)
    return encode_pil_png(rgb_img, compress_level=3)


def _normalize_page_base_rgb(base_img: Image.Image, max_dim: int = 1320) -> Image.Image:
    im = base_img.convert("RGB")
    if max(im.width, im.height) > max_dim:
        scale = max_dim / float(max(im.width, im.height))
        im = im.resize(
            (max(120, round(im.width * scale)), max(160, round(im.height * scale))),
            Image.Resampling.BILINEAR,
        )
    return im


def _render_annotated_page_image(
    base_img: Image.Image,
    *,
    page_num: int,
    assigned_rows: list[dict[str, Any]],
    all_breakdown: list[dict[str, Any]],
    active_q_keys: Optional[set[str]] = None,
    is_cover_page: bool = False,
    image_format: str = "PNG",
) -> tuple[bytes, int, int, dict[str, tuple[float, float]]]:
    """
    Composite Workbench-matching Green/Amber/Red answer region highlights, de-collided Q# score pills,
    earned-mark underlines & [✓ B1]/[✓ M1]/[✓ A1] stamps, and right-edge connector pins onto a student page.
    Returns (encoded_bytes, width, height, anchor_norm_coords_by_q).
    """
    im = _normalize_page_base_rgb(base_img, max_dim=1320)
    w, h = im.width, im.height
    if is_cover_page:
        return _encode_rgb_image_bytes(im, image_format=image_format), w, h, {}

    base_rgba = im.convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    tag_font = _load_stamp_font(max(12, round(h * 0.0138)))
    stamp_font = _load_stamp_font(max(11, round(h * 0.0120)))

    anchors_by_q: dict[str, tuple[float, float]] = {}
    assigned_q_set = {str(r.get("questionNumber") or "").strip() for r in assigned_rows}
    focus_q_set = active_q_keys if active_q_keys is not None else assigned_q_set
    occupied_pill_rects: list[tuple[int, int, int, int]] = []

    ordered_rows = [
        r for r in assigned_rows if str(r.get("questionNumber") or "").strip() not in focus_q_set
    ] + [
        r for r in assigned_rows if str(r.get("questionNumber") or "").strip() in focus_q_set
    ]
    if not ordered_rows:
        ordered_rows = [r for r in all_breakdown if _row_segments_for_page(r, page_num) or _row_credits_for_page(r, page_num)]

    for row in ordered_rows:
        q_key = str(row.get("questionNumber") or "").strip()
        is_focused = (not focus_q_set) or (q_key in focus_q_set)
        st_col = _status_color_for_row(row)
        m_str = _num(row.get("marks"))
        max_str = _num(row.get("maxQuestionMarks"))

        segs = _row_segments_for_page(row, page_num)
        for sg_idx, sg in enumerate(segs):
            seg_col = str(sg.get("statusColor") or st_col).lower()
            seg_pal = _palette_for_status(seg_col if seg_col in {"green", "yellow", "red"} else st_col)
            x0 = max(4, min(round(w * 0.84), round(_float_val(sg.get("x"), 0.06) * w)))
            y0 = max(4, min(round(h * 0.91), round(_float_val(sg.get("y"), 0.12) * h)))
            raw_x1 = round((_float_val(sg.get("x"), 0.06) + _float_val(sg.get("w"), 0.80)) * w)
            raw_y1 = round((_float_val(sg.get("y"), 0.12) + _float_val(sg.get("h"), 0.04)) * h)
            x1 = max(x0 + 24, min(round(w * 0.90) if w < h else (w - 6), raw_x1))
            y1 = max(y0 + 18, min(round(h * 0.93), raw_y1))

            fill_rgba = seg_pal["rgba_fill"] if is_focused else seg_pal["rgba_dim_fill"]
            border_rgba = seg_pal["rgba_border"] if is_focused else seg_pal["rgba_dim_border"]
            rad_box = max(5, min(10, round(min(x1 - x0, y1 - y0) * 0.16)))
            draw.rounded_rectangle([x0, y0, x1, y1], radius=rad_box, fill=fill_rgba, outline=border_rgba, width=2 if is_focused else 1)
            stripe_w = max(3, round(w * 0.0040)) if is_focused else max(2, round(w * 0.0026))
            draw.rounded_rectangle([x0, y0, min(x1, x0 + stripe_w), y1], radius=2, fill=border_rgba)

            if sg_idx == 0:
                label_txt = f"Q{q_key} · {m_str}/{max_str}"
                try:
                    tb = draw.textbbox((0, 0), label_txt, font=tag_font)
                    tw, th = tb[2] - tb[0], tb[3] - tb[1]
                except Exception:
                    tw, th = len(label_txt) * 7, 13
                dot_d = max(5, round(th * 0.45))
                pad_x, pad_y = 8, 3
                pill_h = th + pad_y * 2 + 2
                pill_w = tw + pad_x * 2 + dot_d + 5
                py0 = max(3, y0 - pill_h - 2) if y0 >= pill_h + 6 else y0 + 3
                px0 = x0
                for ox0, oy0, ox1, oy1 in occupied_pill_rects:
                    if not (px0 + pill_w < ox0 - 3 or px0 > ox1 + 3 or py0 + pill_h < oy0 - 2 or py0 > oy1 + 2):
                        if ox1 + pill_w + 8 < w - 4:
                            px0 = ox1 + 6
                        else:
                            py0 = min(h - pill_h - 4, oy1 + 3)
                px1 = min(w - 3, px0 + pill_w)
                py1 = py0 + pill_h
                occupied_pill_rects.append((px0, py0, px1, py1))
                badge_rgba = (29, 29, 31, 234) if is_focused else (110, 110, 115, 190)
                draw.rounded_rectangle([px0, py0, px1, py1], radius=max(6, pill_h // 2), fill=badge_rgba)
                dot_cx = px0 + pad_x
                dot_cy = py0 + (pill_h - dot_d) // 2
                dot_rgb = (
                    (0, 122, 255, 255)
                    if st_col == "green"
                    else ((217, 148, 38, 255) if st_col == "yellow" else (174, 174, 178, 255))
                )
                draw.ellipse([dot_cx, dot_cy, dot_cx + dot_d, dot_cy + dot_d], fill=dot_rgb)
                draw.text((px0 + pad_x + dot_d + 5, py0 + pad_y), label_txt, fill=(255, 255, 255, 255), font=tag_font)
                if is_focused or q_key not in anchors_by_q:
                    anchors_by_q[q_key] = (min(0.985, x1 / float(w)), min(0.95, max(0.05, (y0 + y1) * 0.5 / float(h))))

        if not is_focused:
            continue

        ledger_by_id = {
            str(pt.get("pointId")): pt
            for pt in (row.get("pointLedger") or [])
            if isinstance(pt, dict) and pt.get("pointId")
        }
        for ch, box in _row_credits_for_page(row, page_num):
            pt_meta = ledger_by_id.get(str(ch.get("pointId") or ""), {})
            code_lbl = str(ch.get("markCode") or pt_meta.get("markCode") or f"+{_num(ch.get('awardedMarks'))}").strip()
            is_part = str(ch.get("status") or "") == "partial"
            c_fill = (201, 122, 16, 26) if is_part else (0, 122, 255, 26)
            c_line = (194, 118, 16, 224) if is_part else (0, 122, 255, 224)

            bx0 = max(4, min(round(w * 0.84), round(_float_val(box.get("x"), 0.1) * w)))
            by0 = max(4, min(round(h * 0.91), round(_float_val(box.get("y"), 0.1) * h)))
            bw = max(18, round(_float_val(box.get("w"), 0.18) * w))
            bh = max(12, round(_float_val(box.get("h"), 0.024) * h))
            bx1 = max(bx0 + 14, min(round(w * 0.90) if w < h else (w - 6), bx0 + bw))
            by1 = max(by0 + 10, min(round(h * 0.93), by0 + bh))

            draw.rounded_rectangle([bx0, by0, bx1, by1], radius=4, fill=c_fill)
            draw.line([(bx0 + 2, by1), (bx1 - 2, by1)], fill=c_line, width=max(2, round(h * 0.0020)))

            if code_lbl:
                stamp_txt = f"~ {code_lbl}" if is_part else code_lbl
                try:
                    sb = draw.textbbox((0, 0), stamp_txt, font=stamp_font)
                    sw, sh = sb[2] - sb[0], sb[3] - sb[1]
                except Exception:
                    sw, sh = len(stamp_txt) * 6, 11
                icon_w = 0 if is_part else 12
                total_w = sw + icon_w + 11
                sx0 = min(w - total_w - 4, bx1 + 4)
                sy0 = max(2, by0 - 1)
                sh_box = max(15, sh + 6)
                draw.rounded_rectangle([sx0, sy0, sx0 + total_w, sy0 + sh_box], radius=max(6, sh_box // 2), fill=(29, 29, 31, 234))
                if not is_part:
                    cy_mid = sy0 + sh_box // 2
                    draw.line(
                        [(sx0 + 5, cy_mid), (sx0 + 8, cy_mid + 3), (sx0 + 13, cy_mid - 3)],
                        fill=(120, 186, 255, 255),
                        width=2,
                    )
                draw.text((sx0 + 6 + icon_w, sy0 + 2), stamp_txt, fill=(255, 255, 255, 255), font=stamp_font)

            if q_key not in anchors_by_q:
                anchors_by_q[q_key] = (min(0.985, bx1 / float(w)), min(0.95, max(0.05, (by0 + by1) * 0.5 / float(h))))

    target_pin_rows = [r for r in assigned_rows if (not focus_q_set) or str(r.get("questionNumber") or "").strip() in focus_q_set]
    for idx_r, row in enumerate(target_pin_rows):
        q_key = str(row.get("questionNumber") or "").strip()
        st_col = _status_color_for_row(row)
        pal = _palette_for_status(st_col)
        if q_key not in anchors_by_q:
            ay = _float_val(row.get("anchorY"), 0.14 + 0.12 * idx_r)
            ay = min(0.92, max(0.08, ay))
            anchors_by_q[q_key] = (0.94, ay)
        nx, ny = anchors_by_q[q_key]
        px, py = round(nx * w), round(ny * h)
        r_out = max(5, round(w * 0.0062))
        draw.ellipse([px - r_out, py - r_out, px + r_out, py + r_out], fill=pal["rgba_border"], outline=(255, 255, 255, 255), width=2)

    composited = Image.alpha_composite(base_rgba, overlay).convert("RGB")
    return _encode_rgb_image_bytes(composited, image_format=image_format), w, h, anchors_by_q


def _group_questions_by_script_page(
    script_pages: list[dict[str, Any]],
    breakdown: list[dict[str, Any]],
) -> tuple[dict[int, list[dict[str, Any]]], list[dict[str, Any]], set[int]]:
    """
    Assign each question in `breakdown` to its primary `pageNumber` in `script_pages`
    (never assigning questions onto cover pages when content pages exist), ordered top-to-bottom.
    """
    valid_pnums = [int(pg.get("pageNumber") or (i + 1)) for i, pg in enumerate(script_pages)]
    valid_set = set(valid_pnums)
    cover_pnums = {
        int(pg.get("pageNumber") or (i + 1))
        for i, pg in enumerate(script_pages)
        if _is_effective_cover_page(
            pg,
            page_num=int(pg.get("pageNumber") or (i + 1)),
            total_pages=len(script_pages),
            breakdown=breakdown,
        )
    }
    non_cover_pnums = [
        int(pg.get("pageNumber") or (i + 1))
        for i, pg in enumerate(script_pages)
        if int(pg.get("pageNumber") or (i + 1)) not in cover_pnums and not pg.get("isBlankContinuation")
    ]
    fallback_page = non_cover_pnums[0] if non_cover_pnums else (valid_pnums[0] if valid_pnums else 1)

    by_page: dict[int, list[tuple[float, int, dict[str, Any]]]] = {p: [] for p in valid_pnums}
    unassigned: list[dict[str, Any]] = []

    for idx, row in enumerate(breakdown):
        chosen_page: Optional[int] = None
        min_y: Optional[float] = None

        for p_cand in valid_pnums:
            if p_cand in cover_pnums and non_cover_pnums:
                continue
            segs = _row_segments_for_page(row, p_cand)
            if segs:
                chosen_page = p_cand
                min_y = min(_float_val(s.get("y"), 0.5) for s in segs)
                break
        if chosen_page is None:
            for p_cand in valid_pnums:
                if p_cand in cover_pnums and non_cover_pnums:
                    continue
                creds = _row_credits_for_page(row, p_cand)
                if creds:
                    chosen_page = p_cand
                    min_y = min(_float_val(b.get("y"), 0.5) for _, b in creds)
                    break
        if chosen_page is None:
            ap = int(_float_val(row.get("anchorPage"), 0))
            if ap in valid_set:
                if ap in cover_pnums and non_cover_pnums:
                    raw_blob = f"{extract_row_scanned_answer(row) or ''} {row.get('reasoning') or ''}"
                    if (
                        _COVER_QUOTE_NOISE_RE.search(raw_blob)
                        and _float_val(row.get("maxQuestionMarks"), 1.0) <= 0.5
                        and _float_val(row.get("marks"), 0.0) <= 0.0
                    ):
                        continue
                    chosen_page = fallback_page
                else:
                    chosen_page = ap
                min_y = _float_val(row.get("anchorY"), 0.1 + idx * 0.05)

        if chosen_page is None:
            if valid_pnums:
                chosen_page = fallback_page
                min_y = _float_val(row.get("anchorY"), 0.1 + idx * 0.05)
            else:
                unassigned.append(row)
                continue

        by_page.setdefault(chosen_page, []).append((float(min_y if min_y is not None else 0.5), idx, row))

    ordered_by_page: dict[int, list[dict[str, Any]]] = {}
    for p_no, entries in by_page.items():
        min_y_by_main: dict[str, float] = {}
        for y_val, _idx, row in entries:
            main_q, _al, _rm = split_question_hierarchy(str(row.get("questionNumber") or ""))
            if main_q:
                min_y_by_main[main_q] = min(y_val, min_y_by_main.get(main_q, y_val))

        def _page_row_sort_key(
            item: tuple[float, int, dict[str, Any]],
            min_y_by_main: dict[str, float] = min_y_by_main,
        ) -> tuple[float, int]:
            y_val, idx_val, row = item
            main_q, _al, _rm = split_question_hierarchy(str(row.get("questionNumber") or ""))
            eff_y = min_y_by_main[main_q] if (main_q and main_q in min_y_by_main) else y_val
            return (round(eff_y, 3), idx_val)

        entries.sort(key=_page_row_sort_key)
        ordered_by_page[p_no] = [item[2] for item in entries]
    return ordered_by_page, unassigned, cover_pnums


def _compute_diagnostic_metrics(breakdown: list[dict[str, Any]], *, language: str) -> dict[str, Any]:
    """Compute mark-type diagnostics (M, A, B), parent-question topic rollup, outcome counts, and ranked lost-mark targets."""
    m_earned = m_max = 0.0
    a_earned = a_max = 0.0
    b_earned = b_max = 0.0
    full_count = partial_count = zero_count = ecf_count = 0
    total_pts = verified_quotes = 0
    lost_targets: list[dict[str, Any]] = []
    parent_rollup: dict[str, dict[str, Any]] = {}
    parent_order: list[str] = []

    for row in breakdown:
        q_num = str(row.get("questionNumber") or "").strip()
        m_val = _float_val(row.get("marks"))
        max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
        lost = round(max(0.0, max_q - m_val), 2)

        main_q, _al, _rm = split_question_hierarchy(q_num)
        p_key = main_q if main_q else (q_num or "1")
        if p_key not in parent_rollup:
            parent_order.append(p_key)
            parent_rollup[p_key] = {"question": f"Q{p_key}", "earned": 0.0, "max": 0.0, "parts": 0}
        parent_rollup[p_key]["earned"] += m_val
        parent_rollup[p_key]["max"] += max_q
        parent_rollup[p_key]["parts"] += 1

        if m_val >= max_q - 1e-6:
            full_count += 1
        elif m_val > 0:
            partial_count += 1
        else:
            zero_count += 1
        if row.get("ecfApplied"):
            ecf_count += 1

        missed_codes: list[str] = []
        row_has_script_grounding = bool(row.get("creditHighlights") or extract_row_scanned_answer(row))
        for pt in row.get("pointLedger") or []:
            if not isinstance(pt, dict):
                continue
            code = str(pt.get("markCode") or "").strip().upper()
            m_type = str(pt.get("markType") or "").strip().upper()
            p_aw = _float_val(pt.get("awardedMarks"))
            p_mx = max(0.0, _float_val(pt.get("maxMarks"), 1.0))
            if p_aw > 0:
                total_pts += 1
                if pt.get("quoteVerified") or str(pt.get("verbatimQuote") or "").strip() or row_has_script_grounding:
                    verified_quotes += 1
            if _M_CODE_RE.match(code) or m_type == "M":
                m_earned += p_aw
                m_max += p_mx
            elif _A_CODE_RE.match(code) or m_type == "A":
                a_earned += p_aw
                a_max += p_mx
            elif _B_CODE_RE.match(code) or m_type == "B":
                b_earned += p_aw
                b_max += p_mx
            if p_aw < p_mx - 1e-6:
                tag = code or str(pt.get("pointId") or "")
                req = _clean_xml(str(pt.get("requirement") or ""))
                missed_codes.append(f"[{tag}] {req[:76]}" if tag and req else (req[:76] or tag))

        if lost > 0.01:
            miss_list = [_clean_xml(str(x)) for x in (row.get("missingPoints") or []) if str(x).strip()]
            detail = "; ".join(miss_list[:2] or missed_codes[:2]) or _clean_xml(
                str(row.get("studentComment") or row.get("reasoning") or "")
            )[:150]
            lost_targets.append(
                {
                    "questionNumber": q_num,
                    "marks": m_val,
                    "maxMarks": max_q,
                    "lost": lost,
                    "detail": detail,
                }
            )

    lost_targets.sort(key=lambda item: (-item["lost"], item["marks"] / max(0.5, item["maxMarks"]), item["questionNumber"]))
    quote_rate = round((verified_quotes / total_pts) * 100) if total_pts > 0 else 100
    parent_topics = [parent_rollup[k] for k in parent_order]
    return {
        "mEarned": m_earned,
        "mMax": m_max,
        "aEarned": a_earned,
        "aMax": a_max,
        "bEarned": b_earned,
        "bMax": b_max,
        "hasMarkCodes": (m_max + a_max + b_max) > 0,
        "fullCount": full_count,
        "partialCount": partial_count,
        "zeroCount": zero_count,
        "ecfCount": ecf_count,
        "quoteRate": quote_rate,
        "lostTargets": lost_targets,
        "parentTopics": parent_topics,
    }


def _resolve_confidence_canton(result: dict[str, Any], *, language: str) -> dict[str, Any]:
    breakdown = result.get("breakdown") or []
    warnings = result.get("warnings") or []
    engine = str(result.get("engine") or "GradeForge")
    audit = result.get("audit") if isinstance(result.get("audit"), dict) else None
    cleaned_breakdown: list[dict[str, Any]] = []
    for raw_r in breakdown:
        if not isinstance(raw_r, dict):
            continue
        r_copy = dict(raw_r)
        q_flg, q_rsns = _effective_review_state(r_copy)
        r_copy["reviewFlag"] = q_flg
        r_copy["reviewReasons"] = q_rsns
        cleaned_breakdown.append(r_copy)

    computed = evaluate_marking_confidence_and_revision(
        breakdown=cleaned_breakdown,
        warnings=warnings,
        engine=engine,
        audit=audit,
        language=language,
    )
    raw_conf = result.get("overallConfidence")
    if raw_conf is not None and _float_val(raw_conf, 0.0) > 0:
        computed["overallConfidence"] = _float_val(raw_conf)
    if result.get("confidenceLevel") in {"high", "moderate", "low"}:
        computed["confidenceLevel"] = result["confidenceLevel"]

    flagged_q_keys = {
        str(r.get("questionNumber") or "").strip()
        for r in cleaned_breakdown
        if r.get("reviewFlag")
    }
    raw_explicit_rev = [str(x).strip() for x in (result.get("humanRevisionWarnings") or []) if str(x).strip()]
    filtered_explicit_rev: list[str] = []
    for rw in raw_explicit_rev:
        if _LEXICAL_DELTA_RE.search(rw):
            m_q = _LEADING_Q_REF_RE.match(rw)
            q_ref = m_q.group(1).strip() if m_q else ""
            if not q_ref or q_ref not in flagged_q_keys:
                continue
        filtered_explicit_rev.append(rw)

    if "definitelyNeedsHumanRevision" in result and result["definitelyNeedsHumanRevision"] is not None:
        if raw_explicit_rev and not filtered_explicit_rev:
            computed["definitelyNeedsHumanRevision"] = bool(computed["definitelyNeedsHumanRevision"])
        else:
            computed["definitelyNeedsHumanRevision"] = bool(result["definitelyNeedsHumanRevision"]) or bool(
                computed["definitelyNeedsHumanRevision"]
            )
    if filtered_explicit_rev:
        merged = list(dict.fromkeys([*filtered_explicit_rev, *computed["humanRevisionWarnings"]]))
        computed["humanRevisionWarnings"] = merged[:16]
    return computed


def _filter_display_warnings(warnings: list[Any]) -> list[str]:
    out: list[str] = []
    for w in warnings or []:
        s = str(w or "").strip()
        if not s or _BENIGN_PIPELINE_WARNING_RE.search(s):
            continue
        out.append(_clean_xml(s))
    return out


def _row_verification_badges(row: dict[str, Any]) -> list[str]:
    badges: list[str] = []
    raw_badges = [str(b).strip() for b in (row.get("verificationBadges") or []) if str(b).strip()]
    has_sympy = bool(row.get("sympyVerified")) or any("sympy" in b.lower() for b in raw_badges)
    has_graph = bool(row.get("graphCvVerified")) or any("opencv" in b.lower() or "graph" in b.lower() for b in raw_badges)
    if has_sympy:
        badges.append("[SymPy Verified]")
    if has_graph:
        badges.append("[OpenCV Graph Verified]")
    return badges


def _unicode_bar(ratio: float, *, width: int = 12) -> str:
    filled = max(0, min(width, round(ratio * width)))
    return ("█" * filled) + ("░" * (width - filled))


def _row_student_comment(row: dict[str, Any], language: str) -> str:
    item = BreakdownItem(
        questionNumber=str(row.get("questionNumber", "")),
        marks=_float_val(row.get("marks")),
        maxQuestionMarks=max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0)),
        reasoning=_clean_xml(str(row.get("reasoning", ""))),
        evidence=[_clean_xml(str(x)) for x in (row.get("evidence") or [])],
        missingPoints=[_clean_xml(str(x)) for x in (row.get("missingPoints") or [])],
    )
    return build_question_student_comment(item, language=language)


def _ensure_student_summary(result: dict[str, Any], *, language: str) -> str:
    breakdown_items = [
        BreakdownItem(
            questionNumber=str(r.get("questionNumber", "")),
            marks=_float_val(r.get("marks")),
            maxQuestionMarks=max(0.5, _float_val(r.get("maxQuestionMarks"), 1.0)),
            reasoning=_clean_xml(str(r.get("reasoning", ""))),
        )
        for r in (result.get("breakdown") or [])
    ]
    strengths, targets = rank_student_summary_highlights(breakdown_items)
    mr = MarkingResult(
        totalAwarded=_resolve_total_awarded(result),
        maxMarks=max(0.5, _float_val(result.get("maxMarks"), 1.0)),
        breakdown=breakdown_items,
        overallFeedback=_clean_xml(str(result.get("overallFeedback") or "")),
        engine=_clean_xml(str(result.get("engine") or "GradeForge")),
    )
    return build_student_summary(mr, strengths=strengths, targets=targets, language=language)


def _format_clean_explanation_lines(row: dict[str, Any], *, language: str) -> list[str]:
    """Build a crisp, math-prettified list of marking explanation lines for DOCX exports."""
    lines: list[str] = []
    v_badges = _row_verification_badges(row)
    if v_badges:
        lines.append(" · ".join(v_badges))
    for pt in (row.get("pointLedger") or [])[:10]:
        if isinstance(pt, dict):
            st = str(pt.get("status") or "")
            icon = "✓" if st in {"awarded", "ecf_awarded"} else ("~" if st == "partial" else "✗")
            code_tag = f"[{pt.get('markCode')}] " if pt.get("markCode") else ""
            req_clean = _clean_xml(str(pt.get("requirement", "")))[:110]
            quote_clean = _clean_xml(str(pt.get("verbatimQuote") or ""))[:90]
            q_suf = f'  (“{quote_clean}”)' if quote_clean and st in {"awarded", "ecf_awarded", "partial"} else ""
            lines.append(
                f"{icon} {pt.get('pointId', 'P')}: {code_tag}{_num(pt.get('awardedMarks'))}/{_num(pt.get('maxMarks'))} — {req_clean}{q_suf}"
            )

    reasoning = _clean_xml(str(row.get("reasoning") or ""))
    s_comment = _clean_xml(str(row.get("studentComment") or ""))
    if reasoning:
        lines.append(reasoning)
    if s_comment and s_comment != reasoning and s_comment.lower() not in reasoning.lower():
        lines.append(s_comment)

    miss = [_clean_xml(str(x)) for x in (row.get("missingPoints") or [])[:4] if str(x).strip()]
    if miss and _float_val(row.get("marks")) < _float_val(row.get("maxQuestionMarks"), 1.0):
        prefix = "缺失采分点: " if language == "zh" else "Missing: "
        lines.append(prefix + "; ".join(miss))

    if row.get("ecfApplied") and row.get("ecfNote"):
        lines.append(f"ECF: {_clean_xml(row.get('ecfNote'))}")
    if row.get("moderatorNote") and not _is_routine_moderator_confirmation(row.get("moderatorNote")):
        lines.append(f"Moderator: {_clean_xml(row.get('moderatorNote'))}")
    if row.get("unitAndSigFigCheck") and not _is_benign_unit_check(row.get("unitAndSigFigCheck")):
        lines.append(f"Units/SigFigs: {_clean_xml(row.get('unitAndSigFigCheck'))}")
    if row.get("commandWordCheck") and "revoked" in str(row.get("commandWordCheck")).lower():
        lines.append(f"Command word: {_clean_xml(row.get('commandWordCheck'))}")

    if not lines:
        lines.append(_clean_xml(str(_row_student_comment(row, language))))
    return lines


def _fallback_narrative_from_dict(result: dict[str, Any], *, language: str = "en") -> str:
    breakdown = result.get("breakdown") or []
    total = _num(_resolve_total_awarded(result, breakdown))
    max_marks = _num(result.get("maxMarks"))
    if language == "zh":
        lines = [
            "总体判断",
            f"本地评分引擎给出 {total}/{max_marks}。报告撰写模型没有决定或更改分数。",
            "",
            "逐题说明",
        ]
        if not breakdown:
            lines.append("该结果没有逐题明细。")
        lines.extend(
            f"Q{row.get('questionNumber', '')}：{_num(row.get('marks'))}/{_num(row.get('maxQuestionMarks'))}。"
            f"{_clean_xml(row.get('reasoning', ''))}"
            for row in breakdown
        )
        lines.extend(["", "复核重点", "在最终使用该成绩前，请复核提取到的证据和逐题评分理由。"])
        return "\n".join(lines)

    lines = [
        "Overall judgement",
        f"The local marker engine awarded {total}/{max_marks}. The report writer did not decide or alter the marks.",
        "",
        "Question-by-question notes",
    ]
    if not breakdown:
        lines.append("No question-level breakdown was available for this result.")
    lines.extend(
        f"Q{row.get('questionNumber', '')}: {_num(row.get('marks'))}/{_num(row.get('maxQuestionMarks'))}. "
        f"{_clean_xml(row.get('reasoning', ''))}"
        for row in breakdown
    )
    lines.extend(
        [
            "",
            "Review priorities",
            "Review the extracted evidence and question-level reasoning before using this grade as final.",
        ]
    )
    return "\n".join(lines)


def _sanitize_narrative_for_export(raw_narrative: str, result: dict[str, Any], *, language: str) -> str:
    cleaned = clean_report_text(str(raw_narrative or ""))
    if not cleaned:
        return _fallback_narrative_from_dict(result, language=language)
    return _clean_xml(cleaned)


def _report_language(result: dict[str, Any], requested: str) -> str:
    requested = (requested or "auto").strip().lower()
    if requested in {"zh", "chinese", "中文", "zh-cn"}:
        return "zh"
    if requested in {"en", "english", "英文"}:
        return "en"
    audit = result.get("audit") if isinstance(result.get("audit"), dict) else {}
    audit_language = str(audit.get("reportLanguage") or "").lower()
    if audit_language in {"zh", "en"}:
        return audit_language
    text = " ".join(str(result.get(key) or "") for key in ("reportNarrative", "overallFeedback"))
    return "zh" if any("\u3400" <= char <= "\u9fff" for char in text) else "en"


def _extract_official_report_meta(
    result: dict[str, Any],
    *,
    student_name: str,
    paper_title: str,
    language: str,
) -> dict[str, str]:
    """Assemble official exam-board dossier metadata for PDF & HTML headers, footers, and cover sheets."""
    audit = result.get("audit") if isinstance(result.get("audit"), dict) else {}
    subject = str(result.get("subject") or audit.get("subject") or "General").strip() or "General"
    paper_code = str(result.get("paperCode") or audit.get("paperCode") or "").strip()
    exam_board = str(result.get("examBoard") or audit.get("examBoard") or "").strip()
    exam_session = str(result.get("examSession") or audit.get("examSession") or "").strip()
    uploaded_raw = str(
        result.get("uploadedAt")
        or audit.get("uploadedAt")
        or result.get("uploadedDate")
        or audit.get("uploadedDate")
        or result.get("createdAt")
        or ""
    ).strip()
    created_raw = str(result.get("createdAt") or audit.get("createdAt") or uploaded_raw or "").strip()

    if not (paper_code and exam_board):
        from .paper_metadata import backfill_history_metadata

        bf = backfill_history_metadata({**result, "studentName": student_name, "paperTitle": paper_title, "subject": subject})
        paper_code = paper_code or str(bf.get("paperCode") or "")
        exam_board = exam_board or str(bf.get("examBoard") or "")
        exam_session = exam_session or str(bf.get("examSession") or "")
        if not uploaded_raw:
            uploaded_raw = str(bf.get("uploadedDate") or bf.get("uploadedAt") or "")

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    uploaded_date = uploaded_raw[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", uploaded_raw) else now_iso
    assessed_date = created_raw[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", created_raw) else uploaded_date

    # Normalize exam board label for crisp official mastheads.
    eb_low = exam_board.lower()
    if eb_low in {"", "auto", "general"}:
        exam_board_disp = ""
    elif "edexcel" in eb_low or "pearson" in eb_low:
        exam_board_disp = "Pearson Edexcel"
    elif "caie" in eb_low or "cambridge" in eb_low or "cie" in eb_low:
        exam_board_disp = "Cambridge CAIE"
    elif "college board" in eb_low or eb_low == "ap":
        exam_board_disp = "College Board AP"
    else:
        exam_board_disp = exam_board

    hist_id = str(audit.get("historyId") or result.get("id") or "").strip()
    if hist_id:
        ref_hash = hashlib.sha256(hist_id.encode("utf-8")).hexdigest()[:6].upper()
    else:
        seed = f"{student_name}|{paper_title}|{paper_code}|{result.get('maxMarks', 0)}|{uploaded_date}"
        ref_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:6].upper()
    doc_ref = f"GF-{assessed_date[:4]}-{ref_hash}"

    ms_src = str(audit.get("markSchemeSource") or "").strip().lower()
    if ms_src in {"autonomous", "ai", "synthesized", "auto"}:
        ms_prov = "AI 自主生成评分标准" if language == "zh" else "Autonomous AI Mark Scheme"
    else:
        ms_prov = "官方评分标准 (已上传)" if language == "zh" else "Official Mark Scheme (Uploaded)"

    return {
        "studentName": str(student_name or "Student").strip() or "Student",
        "paperTitle": str(paper_title or "Assessment").strip() or "Assessment",
        "subject": subject,
        "paperCode": paper_code,
        "examBoard": exam_board_disp,
        "examSession": exam_session,
        "uploadedDate": uploaded_date,
        "assessedDate": assessed_date,
        "documentRef": doc_ref,
        "markSchemeProvenance": ms_prov,
    }


def _labels(language: str) -> dict[str, str]:
    if language == "zh":
        return {
            "title": "GradeForge 评分报告",
            "final_review_heading": "终评总结、诊断分析与整卷置信度",
            "student": "学生",
            "paper": "试卷",
            "score": "得分",
            "score_prefix": "得分 (Score)",
            "grade_band": "参考等级",
            "confidence_canton_heading": "整卷判分置信度与人工复核评估",
            "confidence_label": "整卷判分置信度",
            "confidence_short": "置信度",
            "revision_status": "人工复核状态",
            "rev_required_badge": "必须人工复核",
            "rev_verified_badge": "高置信度已核验",
            "rev_required_banner": "必须人工复核 — 本次批改存在以下风险提示",
            "rev_verified_banner": "整卷判分置信度高，未触发强制人工复核告警",
            "scanned_col": "原始扫描作答 (Original scanned answers):",
            "explanations_col": "判分解析 (The marking explanations):",
            "blank_scanned": "未检测到有效作答（空白）",
            "cover_excluded_note": "试卷封面与考生须知页 — 已自动排除判分（扣分 0）",
            "blank_page_note": "空白续答页 — 无作答内容",
            "method_marks": "方法分 (M/dM)",
            "accuracy_marks": "准确分 (A)",
            "independent_marks": "独立采分点 (B)",
            "outcomes_label": "题目得分分布",
            "full_short": "满分",
            "partial_short": "部分得分",
            "zero_short": "零分",
            "recovery_heading": "失分重难点与提分优先级清单（按失分排序）",
            "marks_lost": "失分",
            "recovery_action": "扣分原因与订正要点",
            "full_marks_congrats": "全卷满分通过，无失分订正项。",
            "verified_items": "已核验题目",
            "flagged_items": "需复核题目",
            "quote_grounding": "原卷证据锚定率",
            "signoff_reviewer": "复核教师签字",
            "signoff_score": "最终核定总分",
            "signoff_date": "复核日期",
            "student_section": "学生学习反馈与改进建议",
            "chart_heading": "逐题得分与置信度概览",
            "chart": "得分进度",
            "student_comment": "学习建议",
            "evidence_missing": "得分证据 / 缺失要点",
            "breakdown": "原卷高亮与逐题判分对照（左卷右评）",
            "question": "题号",
            "marks": "分数",
            "reasoning": "评分理由",
            "feedback": "总体反馈",
            "teacher_report": "教师用报告",
            "warnings": "系统日志与附加提示",
            "engine": "评分引擎",
            "writer": "报告撰写",
            "no_breakdown": "暂无逐题明细。",
            "official_header_eyebrow": "GRADEFORGE 正式考试评估记录",
            "paper_code": "试卷代码",
            "exam_board": "考试局",
            "exam_session": "考季 / 日期",
            "uploaded_date": "上传日期",
            "assessed_date": "评估日期",
            "document_ref": "档案编号",
            "ms_provenance": "评分标准来源",
            "transcript_title": "正式考试成绩单与逐题评分档案",
            "official_record_footer": "GradeForge 正式评估档案",
            "attainment_status": "状态",
            "status_full": "满分",
            "status_partial": "部分",
            "status_unmet": "未得分",
            "examiner_signoff_title": "阅卷复核与档案确认",
            "mark_type_breakdown": "采分类型达成率",
        }
    return {
        "title": "GradeForge Evaluation Report",
        "final_review_heading": "Final Feedback, Diagnostic Summary & Overall Confidence Rating",
        "student": "Student",
        "paper": "Paper",
        "score": "Score",
        "score_prefix": "Score",
        "grade_band": "Indicative Grade",
        "confidence_canton_heading": "Overall Marking Confidence Rating & Human Revision Status",
        "confidence_label": "Overall Marking Confidence",
        "confidence_short": "Confidence",
        "revision_status": "Revision Status",
        "rev_required_badge": "Needs Human Revision",
        "rev_verified_badge": "Verified High Confidence",
        "rev_required_banner": "Definitely Needs Human Revision — Warnings About This Marking",
        "rev_verified_banner": "High Marking Confidence — No mandatory human revision flags triggered",
        "scanned_col": "Original scanned answers:",
        "explanations_col": "The marking explanations:",
        "blank_scanned": "No readable answer detected (Blank)",
        "cover_excluded_note": "Exam Cover / Candidate Instructions Page — Automatically excluded from marking (0 marks deducted).",
        "blank_page_note": "Blank Continuation Sheet — No written work detected.",
        "method_marks": "Method Marks (M/dM)",
        "accuracy_marks": "Accuracy Marks (A)",
        "independent_marks": "Independent Marks (B)",
        "outcomes_label": "Question Outcomes",
        "full_short": "Full",
        "partial_short": "Partial",
        "zero_short": "Zero",
        "recovery_heading": "Prioritized Lost-Mark Recovery Plan (Ranked by Marks Lost)",
        "marks_lost": "Marks Lost",
        "recovery_action": "Missed Criteria & Actionable Fix",
        "full_marks_congrats": "Full marks achieved across every question — zero lost-mark recovery items.",
        "verified_items": "High-Confidence Questions",
        "flagged_items": "Flagged for Review",
        "quote_grounding": "Quote-Grounded Credits",
        "signoff_reviewer": "Examiner / Teacher Sign-Off",
        "signoff_score": "Final Approved Score",
        "signoff_date": "Date",
        "student_section": "Student Summary & Revision Guidance",
        "chart_heading": "Question Performance Overview",
        "chart": "Performance",
        "student_comment": "Student Feedback",
        "evidence_missing": "Matched / Missing Points",
        "breakdown": "Annotated Student Script & Aligned Marking Explanations",
        "question": "Question",
        "marks": "Marks",
        "reasoning": "Reasoning",
        "feedback": "Final Overall Feedback",
        "teacher_report": "Teacher-Facing Report",
        "warnings": "Additional Pipeline Notes",
        "engine": "Marking engine",
        "writer": "Report writer",
        "no_breakdown": "No question breakdown available.",
        "official_header_eyebrow": "GRADEFORGE OFFICIAL ASSESSMENT RECORD",
        "paper_code": "Paper Code",
        "exam_board": "Exam Board",
        "exam_session": "Series / Date",
        "uploaded_date": "Uploaded",
        "assessed_date": "Assessed",
        "document_ref": "Ref",
        "ms_provenance": "Mark Scheme",
        "transcript_title": "Official Examination Transcript & Statement of Marks",
        "official_record_footer": "GradeForge Official Assessment Record",
        "attainment_status": "Status",
        "status_full": "Full",
        "status_partial": "Partial",
        "status_unmet": "Unmet",
        "examiner_signoff_title": "Examiner Moderation & Verification Sign-Off",
        "mark_type_breakdown": "Mark-Type Attainment",
    }
