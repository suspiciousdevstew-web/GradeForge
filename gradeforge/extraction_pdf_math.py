# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
PDF 2D vinculum math reconstruction, tabular column-alignment formatter, DOCX XML extractor,
and PDF vector flowchart/diagram geometry reconstructor extracted from `extraction.py`.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any, Iterable, Optional
from xml.etree import ElementTree

_PDF_SYMBOL_PUA_XLATE = str.maketrans(
    {
        **{chr(0xF000 + code): chr(code) for code in range(0x20, 0x41)},
        "\uf05b": "[",
        "\uf05c": "∴",
        "\uf05d": "]",
        "\uf05e": "^",
        "\uf05f": "_",
        "\uf061": "α",
        "\uf062": "β",
        "\uf067": "γ",
        "\uf064": "δ",
        "\uf065": "ε",
        "\uf068": "η",
        "\uf06c": "λ",
        "\uf06d": "μ",
        "\uf070": "π",
        "\uf071": "θ",
        "\uf072": "ρ",
        "\uf073": "σ",
        "\uf074": "τ",
        "\uf076": "φ",
        "\uf077": "ω",
        "\uf07b": "{",
        "\uf07c": "|",
        "\uf07d": "}",
        "\uf07e": "~",
        "\uf0a2": "'",
        "\uf0a3": "<=",
        "\uf0a5": "∞",
        "\uf0a7": "•",
        "\uf0ab": "<->",
        "\uf0ac": "<-",
        "\uf0ae": "->",
        "\uf0b0": "°",
        "\uf0b1": "±",
        "\uf0b2": "''",
        "\uf0b3": ">=",
        "\uf0b4": "×",
        "\uf0b5": "∝",
        "\uf0b6": "∂",
        "\uf0b7": "•",
        "\uf0b8": "/",
        "\uf0b9": "!=",
        "\uf0ba": "≡",
        "\uf0bb": "≈",
        "\uf0c4": "⊗",
        "\uf0c5": "⊕",
        "\uf0c6": "∅",
        "\uf0c7": "∩",
        "\uf0c8": "∪",
        "\uf0ce": "∈",
        "\uf0cf": "∉",
        "\uf0d1": "∇",
        "\uf0d6": "√",
        "\uf0d8": "•",
        "\uf0db": "<=>",
        "\uf0dc": "<=",
        "\uf0de": "=>",
        "\uf0e5": "∑",
        "\uf0f2": "∫",
        "\uf0fc": " ",
        "\uf0e6": "(",
        "\uf0e7": "",
        "\uf0e8": "",
        "\uf0f6": ")",
        "\uf0f7": "",
        "\uf0f8": "",
        "\uf0e9": "[",
        "\uf0ea": "",
        "\uf0eb": "",
        "\uf0f9": "]",
        "\uf0fa": "",
        "\uf0fb": "",
        "\uf0ec": "{",
        "\uf0ed": "",
        "\uf0ee": "",
        "\uf0ef": "",
        "\uf0fd": "}",
        "\uf0fe": "",
    }
)


def normalize_mathtype_inequality_glyphs(text: str) -> str:
    """Repair MathType / Windows-1252 CP1252 inequality glyphs (`„` -> `≤` and binary math `…` -> `≥`) without disturbing decimal ellipses."""
    s = str(text or "")
    if not s:
        return s
    if "\u201e" in s:
        # Handle both '-1„ x<6', 'x „ 15/4', and '−1\n„\nx<6'
        s = re.sub(
            r"(?<=[0-9A-Za-z)}\]])\s*\u201e\s*(?=[-−+\\0-9A-Za-z({\[])",
            " ≤ ",
            s,
        )
        # Also catch leading unary negative before „ (e.g. '−1 „') or wrapped '„ 15/4' inside math lines
        s = re.sub(
            r"(^|[\s(>\[=])\u201e(?=\s*(?:\\(?:frac|dfrac|tfrac|sqrt)\b|[-−+]?\s*\d|[A-Za-z]\b))",
            r"\1 ≤ ",
            s,
        )
        s = re.sub(
            r"(?<=[0-9A-Za-z)}\]])\s*\u201e(?=\s*$)",
            " ≤ ",
            s,
            flags=re.MULTILINE,
        )
        # Standalone „ on its own vertically broken MathType line (e.g. '−\n<\n„\n, [')
        s = re.sub(r"^\s*\u201e\s*$", "≤", s, flags=re.MULTILINE)
    if "\u2026" in s:
        # Only convert single whitespace-flanked '…' between two math expressions (never '……' leader rules, '= …', '(-0.175...)', or '…only')
        s = re.sub(
            r"(?<=[0-9A-Za-z)}\]])(?<!=)\s+\u2026(?!\u2026)\s+(?=(?:\\(?:frac|dfrac|tfrac|sqrt|pi|theta|left)\b|[-−+]?\s*\d|\([0-9A-Za-z\-+\\]|[xyztkθ]\b(?![A-Za-z])))",
            " ≥ ",
            s,
        )
        # Handle vertical 2D cell wraps like 'x …\n25\n4' where '…' ends a math line
        s = re.sub(
            r"(?<=[0-9A-Za-z)}\]])\s+\u2026(?=\s*\n\s*(?:\\frac|[-−+]?\s*\d|[xyztkθ]\b(?![A-Za-z])))",
            " ≥ ",
            s,
        )
        # Handle 'f(x) … 5/2 x' or 'x … 25/4' even if preceded by ')'
        s = re.sub(
            r"(?<=\))\s+\u2026(?!\u2026)\s+(?=[-−+]?\s*(?:\\frac|\d|[xyztkθ]\b(?![A-Za-z])))",
            " ≥ ",
            s,
        )
    return s


def _translate_pdf_symbol_pua(text: str) -> str:
    return normalize_mathtype_inequality_glyphs((text or "").translate(_PDF_SYMBOL_PUA_XLATE))


def _collect_pdf_math_spans_and_bars(page: Any) -> tuple[list[dict[str, Any]], list[tuple[float, float, float]]]:
    """Collect normalized PyMuPDF text spans and horizontal vector vinculum bars across a PDF page."""
    hbars: list[tuple[float, float, float]] = []
    for dr in (page.get_drawings() or []):
        r = dr.get("rect")
        if r is None:
            continue
        w = float(r.x1 - r.x0)
        h = float(r.y1 - r.y0)
        if 3.0 <= w <= 165.0 and h <= 3.5:
            hbars.append((float(r.x0), 0.5 * float(r.y0 + r.y1), float(r.x1)))

    pdict = page.get_text("dict") or {}
    raw_spans: list[dict[str, Any]] = []
    tall_hook_bottoms: list[tuple[float, float]] = []
    _mathtype_rel_fonts = {"Times New Roman", "Symbol", "MT Extra", "Cambria Math"}
    for blk in (pdict.get("blocks") or []):
        if blk.get("type") != 0:
            continue
        for ln in (blk.get("lines") or []):
            for sp in (ln.get("spans") or []):
                raw_t = str(sp.get("text") or "")
                if not raw_t:
                    continue
                font_name = str(sp.get("font") or "").strip()
                if raw_t.strip() == "\u201e":
                    raw_t = raw_t.replace("\u201e", " ≤ ")
                elif raw_t.strip() == "\u2026" and font_name in _mathtype_rel_fonts:
                    raw_t = raw_t.replace("\u2026", " ≥ ")
                b = sp.get("bbox") or (0.0, 0.0, 0.0, 0.0)
                if any(ch in raw_t for ch in ("\uf0e8", "\uf0f8", "\uf0eb", "\uf0fb", "\uf0ee")):
                    tall_hook_bottoms.append((float(b[0]), float(b[3])))
                clean_t = _translate_pdf_symbol_pua(raw_t)
                if not clean_t.strip():
                    continue
                raw_spans.append(
                    {
                        "x0": float(b[0]),
                        "y0": float(b[1]),
                        "x1": float(b[2]),
                        "y1": float(b[3]),
                        "size": float(sp.get("size") or 11.0),
                        "text": clean_t,
                        "had_tall_top": any(ch in raw_t for ch in ("\uf0e6", "\uf0f6", "\uf0e9", "\uf0f9", "\uf0ec")),
                    }
                )

    for sp in raw_spans:
        if sp["had_tall_top"]:
            matching_y1 = [
                by1
                for bx0, by1 in tall_hook_bottoms
                if abs(bx0 - sp["x0"]) <= 2.5 and sp["y1"] < by1 <= sp["y1"] + 36.0
            ]
            if matching_y1:
                sp["y1"] = max(matching_y1)
        sp["cx"] = 0.5 * (sp["x0"] + sp["x1"])
        sp["cy"] = 0.5 * (sp["y0"] + sp["y1"])
    return raw_spans, hbars


def _reconstruct_2d_math_in_rect(
    raw_spans: list[dict[str, Any]],
    hbars: list[tuple[float, float, float]],
    cx0: float,
    cy0: float,
    cx1: float,
    cy1: float,
    *,
    pad_margin: float = 1.2,
) -> Optional[str]:
    """Reconstruct 2D stacked/compound fractions and superscripts inside a given rectangle."""
    cw = cx1 - cx0
    if cw <= 8.0 or not hbars or not raw_spans:
        return None
    cell_bars = [
        b
        for b in hbars
        if (cx0 - 1.5 + pad_margin) <= b[0] and b[2] <= (cx1 + 1.5 - pad_margin)
        and (cy0 - 1.5 + pad_margin) <= b[1] <= (cy1 + 1.5 - pad_margin)
        and (b[2] - b[0]) < max(0.84 * cw, min(cw + 4.0, 145.0))
    ]
    if not cell_bars:
        return None

    cell_spans = [
        dict(s)
        for s in raw_spans
        if (cx0 - 2.0) <= s["cx"] <= (cx1 + 2.0) and (cy0 - 2.0) <= s["cy"] <= (cy1 + 2.0)
    ]
    if not cell_spans:
        return None

    cell_spans.sort(key=lambda s: (round(s["y0"] / 3.0), s["x0"]))
    merged_sup: list[dict[str, Any]] = []
    skip_ids: set[int] = set()
    for i_s, sp_a in enumerate(cell_spans):
        if i_s in skip_ids:
            continue
        cur = dict(sp_a)
        for j_s in range(i_s + 1, len(cell_spans)):
            if j_s in skip_ids:
                continue
            sp_b = cell_spans[j_s]
            t_b = sp_b["text"].strip()
            if (
                t_b
                and len(t_b) <= 4
                and sp_b["size"] <= cur["size"] * 0.78
                and -1.5 <= (sp_b["x0"] - cur["x1"]) <= 3.2
                and (cur["y0"] - 4.0) <= sp_b["cy"] <= (cur["cy"] - 0.12 * (cur["y1"] - cur["y0"]))
                and re.fullmatch(r"[-−+]?[0-9a-zA-Z]+", t_b)
                and cur["text"].rstrip()
                and re.search(r"[A-Za-z0-9\)\]]$", cur["text"].rstrip())
            ):
                norm_exp = t_b.replace("−", "-")
                base_txt = cur["text"].rstrip()
                trail_ws = " " if cur["text"].endswith(" ") else ""
                cur["text"] = f"{base_txt}^{{{norm_exp}}}{trail_ws}"
                cur["x1"] = max(cur["x1"], sp_b["x1"])
                cur["cx"] = 0.5 * (cur["x0"] + cur["x1"])
                skip_ids.add(j_s)
        merged_sup.append(cur)

    used_bar = [False] * len(cell_bars)
    bar_stacks: list[list[tuple[float, float, float]]] = []
    for bi in range(len(cell_bars)):
        if used_bar[bi]:
            continue
        stack = [cell_bars[bi]]
        used_bar[bi] = True
        changed = True
        while changed:
            changed = False
            for bj in range(len(cell_bars)):
                if used_bar[bj]:
                    continue
                cand = cell_bars[bj]
                for sb in stack:
                    ov = min(cand[2], sb[2]) - max(cand[0], sb[0])
                    min_w = max(1.0, min(cand[2] - cand[0], sb[2] - sb[0]))
                    if ov >= 0.42 * min_w and abs(cand[1] - sb[1]) <= 15.0:
                        stack.append(cand)
                        used_bar[bj] = True
                        changed = True
                        break
        bar_stacks.append(stack)

    def _format_span_group(grp: list[dict[str, Any]]) -> str:
        if not grp:
            return ""
        grp_s = sorted(grp, key=lambda x: (round(x["cy"] / 4.0), x["x0"]))
        out_parts: list[str] = []
        for k_g, g_sp in enumerate(grp_s):
            if k_g > 0:
                prev_g = grp_s[k_g - 1]
                if abs(g_sp["cy"] - prev_g["cy"]) > 5.5:
                    out_parts.append(" ")
                elif (g_sp["x0"] - prev_g["x1"]) > 2.2 and not prev_g["text"].endswith(" ") and not g_sp["text"].startswith(" "):
                    out_parts.append(" ")
            out_parts.append(g_sp["text"].strip())
        return "".join(out_parts).strip()

    def _build_fraction_tree(
        grp_spans: list[dict[str, Any]],
        grp_bars: list[tuple[float, float, float]],
    ) -> str:
        if not grp_bars:
            return _format_span_group(grp_spans)
        ordered_bars = sorted(grp_bars, key=lambda b: (b[2] - b[0]), reverse=True)
        for pivot in ordered_bars:
            top_s = [s for s in grp_spans if s["cy"] < pivot[1]]
            bot_s = [s for s in grp_spans if s["cy"] > pivot[1]]
            if top_s and bot_s:
                top_b = [b for b in grp_bars if b is not pivot and b[1] < pivot[1]]
                bot_b = [b for b in grp_bars if b is not pivot and b[1] > pivot[1]]
                num_str = _build_fraction_tree(top_s, top_b)
                den_str = _build_fraction_tree(bot_s, bot_b)
                if num_str and den_str:
                    return f"\\frac{{{num_str}}}{{{den_str}}}"
        return _format_span_group(grp_spans)

    consumed_span_ids: set[int] = set()
    synthetic_spans: list[dict[str, Any]] = []
    for stack in bar_stacks:
        sx0 = min(b[0] for b in stack) - 2.2
        sx1 = max(b[2] for b in stack) + 2.2
        sy0 = min(b[1] for b in stack) - 9.2
        sy1 = max(b[1] for b in stack) + 9.2
        stack_w = sx1 - sx0
        member_indices = [
            idx_m
            for idx_m, sp_m in enumerate(merged_sup)
            if idx_m not in consumed_span_ids
            and sx0 <= sp_m["cx"] <= sx1
            and sy0 <= sp_m["cy"] <= sy1
            and (sp_m["x1"] - sp_m["x0"]) <= (stack_w + 10.0)
            and not sp_m.get("had_tall_top")
            and (sp_m["y1"] - sp_m["y0"]) <= 18.0
        ]
        if len(member_indices) < 2:
            continue
        member_spans = [merged_sup[i_m] for i_m in member_indices]
        frac_latex = _build_fraction_tree(member_spans, stack)
        if "\\frac{" not in frac_latex:
            continue
        for i_m in member_indices:
            consumed_span_ids.add(i_m)
        major_bar = max(stack, key=lambda b: (b[2] - b[0]))
        synthetic_spans.append(
            {
                "x0": min(b[0] for b in stack),
                "y0": major_bar[1] - 5.0,
                "x1": max(b[2] for b in stack),
                "y1": major_bar[1] + 5.0,
                "cx": 0.5 * (min(b[0] for b in stack) + max(b[2] for b in stack)),
                "cy": major_bar[1],
                "size": 11.0,
                "text": f" {frac_latex} ",
            }
        )

    if not synthetic_spans:
        return None

    final_spans = [
        sp_f for idx_f, sp_f in enumerate(merged_sup) if idx_f not in consumed_span_ids
    ] + synthetic_spans
    final_spans.sort(key=lambda s: (s["cy"], s["x0"]))

    line_clusters: list[list[dict[str, Any]]] = []
    for sp_f in final_spans:
        placed = False
        for cl in line_clusters:
            cl_cy = sum(x["cy"] for x in cl) / len(cl)
            if abs(sp_f["cy"] - cl_cy) <= 6.8:
                cl.append(sp_f)
                placed = True
                break
        if not placed:
            line_clusters.append([sp_f])

    line_clusters.sort(key=lambda cl: sum(x["cy"] for x in cl) / len(cl))
    reconstructed_lines: list[str] = []
    for cl in line_clusters:
        cl.sort(key=lambda x: x["x0"])
        buf: list[str] = []
        for k_c, item_c in enumerate(cl):
            t_c = item_c["text"]
            if k_c > 0:
                prev_c = cl[k_c - 1]
                if (item_c["x0"] - prev_c["x1"]) > 2.2 and not prev_c["text"].endswith((" ", "(")) and not t_c.startswith((" ", ")", ",", ".")):
                    buf.append(" ")
            buf.append(t_c)
        ln_str = re.sub(r"[ \t]+", " ", "".join(buf)).strip()
        ln_str = re.sub(r"\(\s+\\frac", r"(\\frac", ln_str)
        ln_str = re.sub(r"\}\s+\)", r"})", ln_str)
        if ln_str:
            reconstructed_lines.append(ln_str)
    return "\n".join(reconstructed_lines) if reconstructed_lines else None


def _reconstruct_2d_math_in_pdf_table_rows(
    page: Any,
    tbl: Any,
    raw_rows: list[list[Any]],
) -> list[list[Any]]:
    """
    Reconstruct 2D stacked fractions (including compound fraction-over-fraction such as
    arctan((58/13)/(4/13))) and superscripts (tan^-1, t^4) inside PDF mark-scheme table cells
    using PyMuPDF text span bboxes + horizontal vector vinculum drawings.
    """
    try:
        tbl_rows_meta = list(getattr(tbl, "rows", []) or [])
        if not tbl_rows_meta or len(tbl_rows_meta) != len(raw_rows):
            return raw_rows
        raw_spans, hbars = _collect_pdf_math_spans_and_bars(page)
        if not hbars or not raw_spans:
            return raw_rows
        out_rows = [list(r) for r in raw_rows]
        for r_idx, r_meta in enumerate(tbl_rows_meta):
            cells_meta = list(getattr(r_meta, "cells", []) or [])
            for c_idx, c_rect in enumerate(cells_meta):
                if c_rect is None or c_idx >= len(out_rows[r_idx]):
                    continue
                reconstructed = _reconstruct_2d_math_in_rect(
                    raw_spans,
                    hbars,
                    float(c_rect[0]),
                    float(c_rect[1]),
                    float(c_rect[2]),
                    float(c_rect[3]),
                    pad_margin=1.2,
                )
                if reconstructed:
                    out_rows[r_idx][c_idx] = reconstructed
        return out_rows
    except Exception:
        return raw_rows


_TABLE_CELL_BULLET_PUA_RE = re.compile(r"[\uf0b7\uf0a7\uf0d8\uf076]")
_DETACHED_SUBSCRIPT_LINE_RE = re.compile(
    r"^[0-9]{1,2}(?:\s+(?:[0-9]{1,2}|[+\-−]|[0-9][+\-−]|[A-Z]))*$"
)
_FORMULA_HOST_LINE_RE = re.compile(
    r"(?:\b[A-Z][a-z]?\s+[A-Z][a-z]?\b|(?:[A-Z][a-z]?|\)|\])\s*$|->|→|⇌)"
)
_NEW_CRITERION_SUBLINE_RE = re.compile(
    r"^(?:[•●▪◦‣\*]|-\s+[A-Za-z(]|\([ivx]{1,4}\)|\([a-h]\)|[1-9][0-9]?\.\s"
    r"|(?:d?M[1-9]|A[0-9]|B[0-9]|C[1-9]|E[1-9]|P[1-9]|SC[1-9])\b"
    r"|(?i:OR\b|AND\b|ALT\b|Alternative\b|Method\b|Way\b|Either\b|Example(?:\s+answer)?\b"
    r"|e\.g\.\b|Note\s*:|Allow\b|Accept\b|Ignore\b|Reject\b|Do\s+not\s+allow\b"
    r"|Not\b|Max\b|[0-9]+\s+marks?\s+(?:for|each)\b|Any\s+(?:one|two|three|four|five|six|[1-9])\b"
    r"|Award\b|All\s+(?:two|three|four|five|[2-9])\b|(?:One|Two|Three|Four)\s+correct\b))"
)
_DANGLING_SOFT_WRAP_END_RE = re.compile(
    r"(?i)(?:\b(?:the|a|an|of|to|in|on|at|by|for|with|from|into|onto|between|among|through"
    r"|during|before|after|under|over|within|without|and|or|nor|but|so|yet|as|than|that|which"
    r"|who|whose|where|when|while|because|if|unless|until|is|are|was|were|be|been|being|has"
    r"|have|had|can|could|will|would|shall|should|may|might|must|do|does|did|not|no|its|their"
    r"|his|her|this|these|those|each|every|any|some|more|less|most|least|same|different"
    r"|corresponding|relative|outer|inner|nuclear|atomic|first|second|third|fourth|both"
    r"|either|neither|such|per|via)\s*$|[,/\-–]\s*$)"
)


def _format_table_rows_preserving_columns(raw_rows: Iterable[Iterable[Any]]) -> list[str]:
    """
    Format tabular rows with ' | ' separators while preserving exact column alignment
    when interior cells are empty (critical for trace tables, truth tables, and ledgers).
    Columns that are empty across every row in the table are dropped cleanly.
    """
    def _clean_table_cell(raw_cell: Any) -> str:
        raw_str = _TABLE_CELL_BULLET_PUA_RE.sub("• ", str(raw_cell or ""))
        txt = _translate_pdf_symbol_pua(raw_str)
        if not txt.strip():
            return ""
        sublines = [re.sub(r"[ \t\f\v]+", " ", ln).strip() for ln in re.split(r"[\r\n]+", txt)]
        sublines = [ln for ln in sublines if ln]
        if len(sublines) <= 1:
            return sublines[0] if sublines else ""

        # Pass 1: Stitch detached chemical/math baseline subscript rows (e.g. '2Na + 2H O -> 2NaOH + H' + '2 2')
        stitched: list[str] = []
        for ln in sublines:
            if (
                stitched
                and _DETACHED_SUBSCRIPT_LINE_RE.fullmatch(ln)
                and not re.fullmatch(r"[-+−]?[0-9.]+(?:\s+[-+−]?[0-9.]+)*", stitched[-1])
                and not stitched[-1].endswith((":", ";", ".", ","))
                and not re.search(r"(?i)\b(?:marks?|max|total)\s*$", stitched[-1])
                and _FORMULA_HOST_LINE_RE.search(stitched[-1])
            ):
                stitched[-1] = f"{stitched[-1]} {ln}"
            else:
                stitched.append(ln)

        if len(stitched) <= 1:
            return stitched[0] if stitched else ""

        # Pass 2: Join soft mid-sentence line wraps with ' ' while keeping ' ; ' between distinct criteria
        merged: list[str] = [stitched[0]]
        in_bullet_block = bool(re.match(r"^[•●▪◦‣]", stitched[0]))
        for ln in stitched[1:]:
            prev = merged[-1]
            if (
                _NEW_CRITERION_SUBLINE_RE.match(ln)
                or re.fullmatch(r"(?i)OR|AND", prev.strip())
                or prev.rstrip().endswith(":")
            ):
                merged.append(ln)
                in_bullet_block = bool(re.match(r"^[•●▪◦‣]", ln))
                continue
            if in_bullet_block:
                merged[-1] = f"{prev} {ln}"
                continue
            if _DANGLING_SOFT_WRAP_END_RE.search(prev):
                merged[-1] = f"{prev} {ln}"
                continue
            if (
                len(prev) >= 42
                and not prev.endswith((".", ";", ":", "!", "?"))
                and re.match(r"^[a-z]", ln)
                and not re.match(r"(?i)^(?:ora|owtte|ecf|oe|cao|cso|isw)\b", ln)
            ):
                merged[-1] = f"{prev} {ln}"
                continue
            merged.append(ln)
        return " ; ".join(merged)

    cleaned_rows: list[list[str]] = []
    max_cols = 0
    for row in raw_rows or []:
        cells = [_clean_table_cell(cell) for cell in row]
        if any(cells):
            cleaned_rows.append(cells)
            if len(cells) > max_cols:
                max_cols = len(cells)
    if not cleaned_rows or max_cols == 0:
        return []

    active_cols = [
        c_idx
        for c_idx in range(max_cols)
        if any(c_idx < len(r) and bool(r[c_idx]) for r in cleaned_rows)
    ]
    if not active_cols:
        return []

    proj_rows = [
        [r[c_idx] if c_idx < len(r) else "" for c_idx in active_cols]
        for r in cleaned_rows
    ]
    if len(proj_rows) >= 2 and len(active_cols) >= 4:
        col_groups: list[tuple[int, ...]] = []
        g_idx = 0
        n_proj = len(active_cols)
        while g_idx < n_proj:
            if g_idx + 1 < n_proj:
                c0_hdr = bool(proj_rows[0][g_idx])
                c1_hdr = bool(proj_rows[0][g_idx + 1])
                never_both = not any(bool(pr[g_idx]) and bool(pr[g_idx + 1]) for pr in proj_rows)
                if never_both and (c0_hdr != c1_hdr):
                    hdr_col = g_idx if c0_hdr else (g_idx + 1)
                    dat_col = (g_idx + 1) if c0_hdr else g_idx
                    hdr_only_in_row0 = not any(bool(pr[hdr_col]) for pr in proj_rows[1:])
                    dat_has_body = any(bool(pr[dat_col]) for pr in proj_rows[1:])
                    if hdr_only_in_row0 and dat_has_body:
                        col_groups.append((g_idx, g_idx + 1))
                        g_idx += 2
                        continue
            col_groups.append((g_idx,))
            g_idx += 1
        return [
            " | ".join(
                next((pr[k] for k in grp if pr[k]), "")
                for grp in col_groups
            )
            for pr in proj_rows
        ]

    return [" | ".join(pr) for pr in proj_rows]


def _extract_paragraph_runs_docx(p_elem: ElementTree.Element, *, skip_strikethrough: bool = True) -> str:
    """Extract paragraph text from DOCX XML while skipping `<w:del>` revisions and `<w:strike>`/`<w:dstrike>` runs."""
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    del_tag = f"{w_ns}del"
    r_tag = f"{w_ns}r"
    rpr_tag = f"{w_ns}rPr"
    strike_tag = f"{w_ns}strike"
    dstrike_tag = f"{w_ns}dstrike"
    t_tag = f"{w_ns}t"
    del_text_tag = f"{w_ns}delText"
    br_tag = f"{w_ns}br"
    cr_tag = f"{w_ns}cr"
    tab_tag = f"{w_ns}tab"
    val_attr = f"{w_ns}val"

    def _is_strike_enabled(r_node: ElementTree.Element) -> bool:
        rpr = r_node.find(rpr_tag)
        if rpr is None:
            return False
        for tag_name in (strike_tag, dstrike_tag):
            st_el = rpr.find(tag_name)
            if st_el is not None:
                raw_v = st_el.attrib.get(val_attr) or st_el.attrib.get("val")
                if raw_v is None or str(raw_v).strip().lower() not in {"0", "false", "none", "off"}:
                    return True
        return False

    chunks: list[str] = []

    def _walk(node: ElementTree.Element) -> None:
        if skip_strikethrough and node.tag == del_tag:
            return
        if node.tag == r_tag:
            if skip_strikethrough and _is_strike_enabled(node):
                return
            for sub in list(node):
                if sub.tag == t_tag and sub.text:
                    chunks.append(sub.text)
                elif not skip_strikethrough and sub.tag == del_text_tag and sub.text:
                    chunks.append(sub.text)
                elif sub.tag in {br_tag, cr_tag}:
                    chunks.append("\n")
                elif sub.tag == tab_tag:
                    chunks.append(" ")
            return
        for child in list(node):
            _walk(child)

    _walk(p_elem)
    return "".join(chunks).strip()


def _extract_docx(data: bytes, *, role: str = "student_paper") -> str:
    from .rubric import strip_crossed_out_text_markup

    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    namespaces = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    skip_strike = role == "student_paper"
    text_parts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as docx:
        xml_names = [
            name
            for name in docx.namelist()
            if name == "word/document.xml" or name.startswith(("word/header", "word/footer"))
        ]
        for xml_name in xml_names:
            root = ElementTree.fromstring(docx.read(xml_name))
            body = root.find("w:body", namespaces)
            container = body if body is not None else root
            for child in list(container):
                if child.tag == f"{w_ns}p":
                    line = _extract_paragraph_runs_docx(child, skip_strikethrough=skip_strike)
                    if skip_strike and line:
                        line, _ = strip_crossed_out_text_markup(line)
                    if line:
                        text_parts.append(line)
                elif child.tag == f"{w_ns}tbl":
                    raw_rows: list[list[str]] = []
                    for row in child.findall(".//w:tr", namespaces):
                        cells: list[str] = []
                        for cell in row.findall("./w:tc", namespaces):
                            cell_lines: list[str] = []
                            for p in cell.findall(".//w:p", namespaces):
                                pl = _extract_paragraph_runs_docx(p, skip_strikethrough=skip_strike)
                                if skip_strike and pl:
                                    pl, _ = strip_crossed_out_text_markup(pl)
                                if pl:
                                    cell_lines.append(pl)
                            cells.append(" ; ".join(cell_lines))
                        if cells:
                            raw_rows.append(cells)
                    text_parts.extend(_format_table_rows_preserving_columns(raw_rows))
    return "\n".join(text_parts)


def _pt_xy(pt: Any) -> Optional[tuple[float, float]]:
    if pt is None:
        return None
    if hasattr(pt, "x") and hasattr(pt, "y"):
        return float(pt.x), float(pt.y)
    if isinstance(pt, (tuple, list)) and len(pt) >= 2:
        return float(pt[0]), float(pt[1])
    return None


def _dist_to_rect(px: float, py: float, rect: tuple[float, float, float, float]) -> float:
    x0, y0, x1, y1 = rect
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return (dx * dx + dy * dy) ** 0.5


def _dist_point_to_segment(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
    vx = x1 - x0
    vy = y1 - y0
    wx = px - x0
    wy = py - y0
    c1 = wx * vx + wy * vy
    if c1 <= 0.0:
        return ((px - x0) ** 2 + (py - y0) ** 2) ** 0.5
    c2 = vx * vx + vy * vy
    if c2 <= c1:
        return ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
    b = c1 / max(c2, 1e-9)
    proj_x = x0 + b * vx
    proj_y = y0 + b * vy
    return ((px - proj_x) ** 2 + (py - proj_y) ** 2) ** 0.5


def _classify_vector_node_shape(items: list[Any], close_path: bool, w: float, h: float) -> str:
    """Classify a PyMuPDF drawing path into Flowchart/Diagram node shape: Diamond, Parallelogram, Oval, or Rectangle."""
    if not items:
        return "Rectangle/Process"
    curve_cnt = sum(1 for it in items if it and it[0] == "c")
    if curve_cnt >= 2:
        return "Oval/Terminator"
    if any(it and it[0] == "re" for it in items):
        return "Rectangle/Process"
    quad_items = [it for it in items if it and it[0] == "qu" and len(it) >= 2]
    edge_pairs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if quad_items:
        q = quad_items[0][1]
        if all(hasattr(q, attr) for attr in ("ul", "ur", "ll", "lr")):
            p_ul = _pt_xy(q.ul)
            p_ur = _pt_xy(q.ur)
            p_ll = _pt_xy(q.ll)
            p_lr = _pt_xy(q.lr)
            if p_ul and p_ur and p_ll and p_lr:
                def _perim(cyc: list[tuple[float, float]]) -> float:
                    return sum(
                        ((cyc[(i + 1) % 4][0] - cyc[i][0]) ** 2 + (cyc[(i + 1) % 4][1] - cyc[i][1]) ** 2) ** 0.5
                        for i in range(4)
                    )
                c1 = [p_ul, p_ll, p_lr, p_ur]
                c2 = [p_ul, p_ur, p_lr, p_ll]
                best_c = c1 if _perim(c1) <= _perim(c2) else c2
                edge_pairs = [(best_c[i], best_c[(i + 1) % 4]) for i in range(4)]

    line_items = [it for it in items if it and it[0] == "l" and len(it) >= 3]
    if not edge_pairs and len(line_items) >= 3:
        for it in line_items:
            p0 = _pt_xy(it[1])
            p1 = _pt_xy(it[2])
            if p0 is not None and p1 is not None:
                edge_pairs.append((p0, p1))

    if len(edge_pairs) >= 3:
        slanted = 0
        horiz = 0
        vert = 0
        for p0, p1 in edge_pairs:
            dx = abs(p1[0] - p0[0])
            dy = abs(p1[1] - p0[1])
            if dx > 4.0 and dy > 4.0:
                slanted += 1
            elif dy <= 2.5 and dx >= 6.0:
                horiz += 1
            elif dx <= 2.5 and dy >= 6.0:
                vert += 1
        if slanted == len(edge_pairs) and len(edge_pairs) >= 4:
            return "Diamond/Decision"
        if (horiz >= 2 or vert >= 2) and slanted >= 2:
            return "Parallelogram/IO"
        if len(edge_pairs) >= 4 and (horiz + vert >= 4):
            return "Rectangle/Process"
        if close_path or (slanted >= 2 and horiz >= 1):
            return "Diamond/Decision" if slanted >= 3 else "Parallelogram/IO"
    if curve_cnt >= 1 and w > h * 1.15:
        return "Oval/Terminator"
    return "Rectangle/Process"


def _extract_pdf_vector_graphics_summary(page: Any, table_rects: list[Any]) -> list[tuple[float, str]]:
    """
    Reconstruct vector flowcharts and box-arrow diagrams from digital PDF drawings + text blocks.
    Returns `[(min_y0, summary_block)]` without suppressing ordinary page text blocks.
    """
    try:
        rect = page.rect
        pw = max(1.0, float(rect.width))
        ph = max(1.0, float(rect.height))
        drawings = page.get_drawings() or []
        blocks = page.get_text("blocks") or []
    except Exception:
        return []

    if not drawings or not blocks:
        return []

    def _in_table(cx: float, cy: float) -> bool:
        return any(
            float(tr.x0) - 2.0 <= cx <= float(tr.x1) + 2.0
            and float(tr.y0) - 2.0 <= cy <= float(tr.y1) + 2.0
            for tr in (table_rects or [])
        )

    candidate_nodes: list[dict[str, Any]] = []
    connectors: list[tuple[float, float, float, float]] = []
    arrowheads: list[tuple[float, float]] = []

    for d in drawings:
        r = d.get("rect")
        items = d.get("items") or []
        if r is None or not items:
            continue
        x0, y0, x1, y1 = float(r[0]), float(r[1]), float(r[2]), float(r[3])
        w = max(0.0, x1 - x0)
        h = max(0.0, y1 - y0)
        cx = (x0 + x1) * 0.5
        cy = (y0 + y1) * 0.5
        if cy < 0.06 * ph or cy > 0.93 * ph:
            continue
        if w > 0.88 * pw and h > 0.80 * ph:
            continue
        if w < 42.0 and h > 0.45 * ph:
            continue
        if _in_table(cx, cy):
            continue

        if w <= 16.0 and h <= 16.0 and (len(items) >= 2 or bool(d.get("fill"))):
            arrowheads.append((cx, cy))
            continue

        has_re = any(it and it[0] in {"re", "qu"} for it in items)
        close_path = bool(d.get("closePath"))
        line_cnt = sum(1 for it in items if it and it[0] == "l")
        curve_cnt = sum(1 for it in items if it and it[0] == "c")
        is_closed_shape = has_re or close_path or line_cnt >= 3 or curve_cnt >= 2

        if is_closed_shape and 22.0 <= w <= 0.72 * pw and 14.0 <= h <= 0.28 * ph:
            is_open_polyline = False
            if not has_re and not close_path and curve_cnt == 0 and line_cnt >= 2:
                first_p = _pt_xy(items[0][1]) if len(items[0]) >= 3 else None
                last_p = _pt_xy(items[-1][2]) if len(items[-1]) >= 3 else None
                if first_p and last_p and ((first_p[0] - last_p[0]) ** 2 + (first_p[1] - last_p[1]) ** 2) ** 0.5 > 6.0:
                    is_open_polyline = True
            if not is_open_polyline:
                shape_kind = _classify_vector_node_shape(items, close_path, w, h)
                dup = False
                for ex in candidate_nodes:
                    ex0, ey0, ex1, ey1 = ex["bbox"]
                    if abs(ex0 - x0) <= 5.0 and abs(ey0 - y0) <= 5.0 and abs(ex1 - x1) <= 5.0 and abs(ey1 - y1) <= 5.0:
                        if ex["shape"] == "Rectangle/Process" and shape_kind != "Rectangle/Process":
                            ex["shape"] = shape_kind
                        dup = True
                        break
                if not dup:
                    candidate_nodes.append(
                        {
                            "bbox": (x0, y0, x1, y1),
                            "shape": shape_kind,
                            "texts": [],
                        }
                    )
                continue

        pts: list[tuple[float, float]] = []
        for it in items:
            if not it:
                continue
            if it[0] == "l" and len(it) >= 3:
                p0 = _pt_xy(it[1])
                p1 = _pt_xy(it[2])
                if p0:
                    pts.append(p0)
                if p1:
                    pts.append(p1)
            elif it[0] == "c" and len(it) >= 5:
                p0 = _pt_xy(it[1])
                p3 = _pt_xy(it[4])
                if p0:
                    pts.append(p0)
                if p3:
                    pts.append(p3)
        if len(pts) >= 2:
            sx, sy = pts[0]
            ex_p, ey_p = pts[-1]
            span = ((ex_p - sx) ** 2 + (ey_p - sy) ** 2) ** 0.5
            if span >= 8.0:
                connectors.append((sx, sy, ex_p, ey_p))

    if len(candidate_nodes) < 2:
        return []

    edge_label_candidates: list[tuple[float, float, str]] = []
    for blk in blocks:
        if len(blk) < 5 or (len(blk) >= 7 and blk[6] != 0):
            continue
        bx0, by0, bx1, by1 = float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3])
        txt = re.sub(r"\s+", " ", str(blk[4] or "")).strip()
        if not txt:
            continue
        bcx = (bx0 + bx1) * 0.5
        bcy = (by0 + by1) * 0.5
        if _in_table(bcx, bcy):
            continue
        attached = False
        best_area = float("inf")
        best_node: Optional[dict[str, Any]] = None
        for node in candidate_nodes:
            nx0, ny0, nx1, ny1 = node["bbox"]
            if (nx0 - 3.0) <= bcx <= (nx1 + 3.0) and (ny0 - 3.0) <= bcy <= (ny1 + 3.0):
                area = (nx1 - nx0) * (ny1 - ny0)
                if area < best_area:
                    best_area = area
                    best_node = node
        if best_node is not None:
            best_node["texts"].append(txt)
            attached = True
        if not attached and len(txt) <= 14:
            edge_label_candidates.append((bcx, bcy, txt))

    labeled_nodes = [n for n in candidate_nodes if n["texts"]]
    if len(labeled_nodes) < 2:
        return []

    labeled_nodes.sort(key=lambda n: (round(n["bbox"][1] / 14.0), n["bbox"][0]))
    for idx, n in enumerate(labeled_nodes, start=1):
        n["id"] = f"N{idx}"
        n["label"] = " / ".join(n["texts"])

    edges: list[tuple[str, str, str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    used_node_ids: set[str] = set()

    def _nearest_node(px: float, py: float, max_dist: float = 22.0) -> Optional[dict[str, Any]]:
        best: Optional[dict[str, Any]] = None
        best_d = max_dist
        for node in labeled_nodes:
            d = _dist_to_rect(px, py, node["bbox"])
            if d <= best_d:
                best_d = d
                best = node
        return best

    remaining_segs = list(connectors)
    polylines: list[tuple[float, float, float, float]] = []
    while remaining_segs:
        sx, sy, ex_p, ey_p = remaining_segs.pop(0)
        changed = True
        while changed:
            changed = False
            for r_idx, (rx0, ry0, rx1, ry1) in enumerate(remaining_segs):
                if ((rx0 - ex_p) ** 2 + (ry0 - ey_p) ** 2) ** 0.5 <= 6.0:
                    ex_p, ey_p = rx1, ry1
                    remaining_segs.pop(r_idx)
                    changed = True
                    break
                if ((rx1 - ex_p) ** 2 + (ry1 - ey_p) ** 2) ** 0.5 <= 6.0:
                    ex_p, ey_p = rx0, ry0
                    remaining_segs.pop(r_idx)
                    changed = True
                    break
                if ((rx1 - sx) ** 2 + (ry1 - sy) ** 2) ** 0.5 <= 6.0:
                    sx, sy = rx0, ry0
                    remaining_segs.pop(r_idx)
                    changed = True
                    break
                if ((rx0 - sx) ** 2 + (ry0 - sy) ** 2) ** 0.5 <= 6.0:
                    sx, sy = rx1, ry1
                    remaining_segs.pop(r_idx)
                    changed = True
                    break
        polylines.append((sx, sy, ex_p, ey_p))

    for sx, sy, ex_p, ey_p in polylines:
        n_start = _nearest_node(sx, sy)
        n_end = _nearest_node(ex_p, ey_p)
        if n_start is None or n_end is None or n_start["id"] == n_end["id"]:
            continue

        head_near_end = any(((ax - ex_p) ** 2 + (ay - ey_p) ** 2) ** 0.5 <= 16.0 for ax, ay in arrowheads)
        head_near_start = any(((ax - sx) ** 2 + (ay - sy) ** 2) ** 0.5 <= 16.0 for ax, ay in arrowheads)
        if head_near_start and not head_near_end:
            src_n, dst_n = n_end, n_start
        else:
            src_n, dst_n = n_start, n_end

        edge_lbl = ""
        best_lbl_d = 24.0
        for lcx, lcy, ltxt in edge_label_candidates:
            dl = _dist_point_to_segment(lcx, lcy, sx, sy, ex_p, ey_p)
            if dl <= best_lbl_d:
                best_lbl_d = dl
                edge_lbl = ltxt

        edge_key = (src_n["id"], dst_n["id"], edge_lbl)
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)
        used_node_ids.update([src_n["id"], dst_n["id"]])
        edges.append((src_n["id"], dst_n["id"], "->" if (head_near_end or head_near_start or n_start["bbox"][1] < n_end["bbox"][1]) else "--", edge_lbl))

    if not ((len(labeled_nodes) >= 2 and len(edges) >= 1) or len(labeled_nodes) >= 3):
        return []

    node_parts = [f'{n["id"]}[{n["shape"]}: "{n["label"]}"]' for n in labeled_nodes[:24]]
    edge_parts = [
        f'{s} --({lbl})--{arr[-1]} {d}' if lbl else f"{s} {arr} {d}"
        for s, d, arr, lbl in edges[:30]
    ]
    summary_lines = [
        "[Flowchart / Diagram Structure]:",
        "Nodes: " + " ; ".join(node_parts),
    ]
    if edge_parts:
        summary_lines.append("Flows: " + " ; ".join(edge_parts))
    min_y0 = min(n["bbox"][1] for n in labeled_nodes)
    return [(min_y0, "\n".join(summary_lines))]


def _page_has_embedded_graphics(page: Any) -> bool:
    """Detect embedded diagrams, charts, tables-as-images, or vector flowcharts/graphs on a PDF page."""
    try:
        rect = page.rect
        pw = max(1.0, float(rect.width))
        ph = max(1.0, float(rect.height))
        page_area = max(1.0, pw * ph)

        if hasattr(page, "get_image_info"):
            body_raster_area = 0.0
            for info in page.get_image_info() or []:
                bbox = info.get("bbox")
                if not bbox or len(bbox) < 4:
                    continue
                x0, y0, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
                w = max(0.0, x1 - x0)
                h = max(0.0, y1 - y0)
                cy = ((y0 + y1) * 0.5) / ph
                if not (0.07 <= cy <= 0.92):
                    continue
                if w < 42.0 and h > ph * 0.5:
                    continue
                if w >= 48.0 and h >= 36.0:
                    body_raster_area += w * h
            if (body_raster_area / page_area) >= 0.018:
                return True

        if hasattr(page, "get_drawings"):
            drawings = page.get_drawings() or []
            shape_boxes = 0
            non_ruled_segments = 0
            for d in drawings:
                r = d.get("rect")
                items = d.get("items") or []
                if r is None or not items:
                    continue
                x0, y0, x1, y1 = float(r[0]), float(r[1]), float(r[2]), float(r[3])
                w = max(0.0, x1 - x0)
                h = max(0.0, y1 - y0)
                cy = ((y0 + y1) * 0.5) / ph
                if not (0.08 <= cy <= 0.91):
                    continue
                if w > 0.88 * pw and h > 0.80 * ph:
                    continue
                has_re = any(it and it[0] in {"re", "qu"} for it in items)
                close_path = bool(d.get("closePath"))
                curve_cnt = sum(1 for it in items if it and it[0] == "c")
                line_cnt = sum(1 for it in items if it and it[0] == "l")
                if (has_re or close_path or line_cnt >= 3 or curve_cnt >= 2) and (20.0 <= w <= 0.75 * pw) and (14.0 <= h <= 0.40 * ph):
                    shape_boxes += 1
                    continue
                for it in items:
                    if not it:
                        continue
                    if it[0] == "l" and len(it) >= 3:
                        p0 = _pt_xy(it[1])
                        p1 = _pt_xy(it[2])
                        if p0 and p1:
                            dx = abs(p1[0] - p0[0])
                            dy = abs(p1[1] - p0[1])
                            if dy >= 5.0 and not (dx <= 1.5 and dy > 0.5 * ph):
                                non_ruled_segments += 1
                    elif it[0] == "c":
                        non_ruled_segments += 1
            if shape_boxes >= 3 or non_ruled_segments >= 10:
                return True
    except Exception:
        return False
    return False


def _order_non_table_pdf_blocks(
    page: Any,
    raw_blocks: list[tuple[float, float, float, float, str]],
    raw_spans: list[dict[str, Any]],
    hbars: list[tuple[float, float, float]],
) -> list[tuple[float, str]]:
    """
    Reconstruct 2D fractions inside non-table PDF blocks and order blocks accurately for:
    (a) borderless 2-column scoring rubrics (e.g. AP 'Model Solution | Scoring'),
    (b) true 2-column academic/exam layouts (Left Column first, then Right Column),
    (c) standard single-column pages.
    """
    if not raw_blocks:
        return []
    page_rect = getattr(page, "rect", None)
    pw = float(page_rect.width) if page_rect is not None and float(page_rect.width) > 0 else 595.0

    enriched: list[tuple[float, float, float, float, str]] = []
    for x0, y0, x1, y1, btxt in raw_blocks:
        rec_math = (
            _reconstruct_2d_math_in_rect(raw_spans, hbars, x0, y0, x1, y1, pad_margin=0.0)
            if hbars
            else None
        )
        enriched.append((x0, y0, x1, y1, rec_math or btxt))

    is_borderless_scoring_grid = False
    for i_b, (_ax0, ay0, ax1, _ay1, atxt) in enumerate(enriched):
        alow = atxt.strip().lower()
        if ax1 <= pw * 0.62 and alow in {"model solution", "scoring criteria", "criteria", "criterion", "marking instructions"}:
            for j_b, (bx0, by0, _bx1, _by1, btxt) in enumerate(enriched):
                if i_b != j_b and bx0 >= pw * 0.48 and abs(by0 - ay0) <= 14.0:
                    blow = btxt.strip().lower()
                    if blow in {"scoring", "points", "marks", "decision rules", "max points", "weight"}:
                        is_borderless_scoring_grid = True
                        break
        if is_borderless_scoring_grid:
            break

    if is_borderless_scoring_grid:
        sorted_y = sorted(enriched, key=lambda b: (round(b[1] / 8.0), b[0]))
        paired: list[tuple[float, str]] = []
        idx_p = 0
        while idx_p < len(sorted_y):
            cur = sorted_y[idx_p]
            if cur[2] <= pw * 0.62 and idx_p + 1 < len(sorted_y):
                nxt = sorted_y[idx_p + 1]
                if nxt[0] >= pw * 0.52 and abs(nxt[1] - cur[1]) <= 16.0:
                    left_s = " ; ".join(ln.strip() for ln in cur[4].splitlines() if ln.strip())
                    right_s = " ; ".join(ln.strip() for ln in nxt[4].splitlines() if ln.strip())
                    paired.append((cur[1], f"{left_s} | {right_s}"))
                    idx_p += 2
                    continue
            paired.append((cur[1], cur[4]))
            idx_p += 1
        return paired

    left_blocks = [b for b in enriched if b[2] <= pw * 0.53 and (b[2] - b[0]) >= 36.0]
    right_blocks = [b for b in enriched if b[0] >= pw * 0.47 and (b[2] - b[0]) >= 36.0]
    spanning_mid = [
        b
        for b in enriched
        if b[0] < pw * 0.44 and b[2] > pw * 0.56 and (b[2] - b[0]) > pw * 0.46
    ]
    if len(left_blocks) >= 3 and len(right_blocks) >= 3:
        l_ymin = min(b[1] for b in left_blocks)
        l_ymax = max(b[3] for b in left_blocks)
        r_ymin = min(b[1] for b in right_blocks)
        r_ymax = max(b[3] for b in right_blocks)
        y_overlap = min(l_ymax, r_ymax) - max(l_ymin, r_ymin)
        mid_overlapping = [
            b for b in spanning_mid if max(l_ymin, r_ymin) + 12.0 < 0.5 * (b[1] + b[3]) < min(l_ymax, r_ymax) - 12.0
        ]
        if y_overlap >= 65.0 and len(mid_overlapping) == 0:
            col_top = min(l_ymin, r_ymin) - 4.0
            col_bot = max(l_ymax, r_ymax) + 4.0
            top_full: list[tuple[float, float, str]] = []
            col_l: list[tuple[float, float, str]] = []
            col_r: list[tuple[float, float, str]] = []
            bot_full: list[tuple[float, float, str]] = []
            for x0, y0, x1, y1, txt in enriched:
                cx = 0.5 * (x0 + x1)
                if y1 <= col_top + 6.0:
                    top_full.append((y0, x0, txt))
                elif y0 >= col_bot - 6.0:
                    bot_full.append((y0, x0, txt))
                elif cx < pw * 0.5:
                    col_l.append((y0, x0, txt))
                else:
                    col_r.append((y0, x0, txt))
            top_full.sort()
            col_l.sort()
            col_r.sort()
            bot_full.sort()
            seq = [*top_full, *col_l, *col_r, *bot_full]
            return [(float(idx_s), item_s[2]) for idx_s, item_s in enumerate(seq)]

    return [(b[1], b[4]) for b in sorted(enriched, key=lambda item: (round(item[1] / 3.0), item[0]))]


_ASCII_CIPHER_MATH_RE = re.compile(
    r"(?:\\frac\{\s*[!\"#$%&'()*+,\-\s]{1,12}\}"
    r"|\\frac\{[^}]*\}\{\s*[!\"#$%&']{1,12}\s*\}"
    r"|[!\"#$%&']{2,}\s*=\s*[!\"#$%&'\\]"
    r"|=\s*[!\"#$%&']{3,}"
    r"|=\s*\\frac\{[!\"#$%&']{1,6}\}"
    r"|(?:^|[\s|:;])(?:!\"|\"#|#\$|\$%|%&|#!|!#|\"\$|\$#|%\$)[!\"#$%&'()+\-*/]*)"
)


def has_ascii_cipher_math_corruption(text: str) -> bool:
    """Detect Pearson-style Cambria Math ASCII glyph-index cipher corruption (e.g. `\\frac{!}{#}`, `!!\"=!\"#$`)."""
    return bool(text and _ASCII_CIPHER_MATH_RE.search(text))


def build_visual_math_ocr_supplement(page: Any, fitz_mod: Any, strike_rects: Any, clean_fn: Any) -> str:
    """Render a PDF page at 2.2x DPI and run local OCR + 2D stacked-fraction reconstruction."""
    from PIL import Image

    from .ocr_enhance import (
        apple_vision_available,
        mask_normalized_rects_white_rgb,
        reconstruct_layout_from_boxes,
        run_apple_vision_ocr,
        run_on_device_ensemble_ocr,
    )

    pm = page.get_pixmap(matrix=fitz_mod.Matrix(2.2, 2.2), alpha=False)
    with Image.open(io.BytesIO(pm.tobytes("png"))) as ms_im:
        ms_rgb = mask_normalized_rects_white_rgb(ms_im.convert("RGB"), strike_rects) if strike_rects else ms_im.convert("RGB")
        rec_obs = run_on_device_ensemble_ocr(ms_rgb, include_words=False, enable_tiling=False)
        rec_txt, _, _ = reconstruct_layout_from_boxes(rec_obs)
        if not rec_txt.strip() and apple_vision_available():
            rec_txt, _, _ = run_apple_vision_ocr(ms_rgb)
        if not rec_txt.strip():
            return ""
        supp_clean = clean_fn(rec_txt)
        try:
            import numpy as _np
            from .on_device_hybrid_ocr import _stitch_2d_stacked_fractions_from_obs

            stitched_fracs = _stitch_2d_stacked_fractions_from_obs(
                rec_obs or [],
                _np.asarray(ms_rgb.convert("L"), dtype=_np.uint8),
            )
            if stitched_fracs:
                supp_clean = f"{supp_clean}\n[2D Fractions]: {', '.join(stitched_fracs)}"
        except Exception:
            pass
        return supp_clean
