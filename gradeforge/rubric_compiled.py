# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Compiled mixed-series, item-ordered Mark Scheme parser (GradeForge v6.0.0 Pillar 1)."""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from .mark_budget import reconcile_roman_subpart_mark_hierarchy
from .schemas import RubricItem


_PDF_PAGE_SPLIT_RE = re.compile(r"(?m)^---\s*PDF\s+PAGE\s+(\d+)(?:\s+TEXT)?\s*---\s*$")
_COMPILED_ITEM_MARKER_RE = re.compile(r"^Item\s*0?([1-9][0-9]?)$", re.IGNORECASE)
_COMPILED_PAGE_RANGE_RE = re.compile(r"\bpp?\.?\s*(\d{1,3})(?:\s*[–\-]\s*(\d{1,3}))?", re.IGNORECASE)
_COMPILED_ORIG_Q_RE = re.compile(r"^Q\s*([1-9][0-9]?)$", re.IGNORECASE)
_VISUAL_SUPP_RE = re.compile(r"\n?\[Visual Math OCR Supplement\]:\s*([\s\S]*?)(?=\n---\s*PDF\s+PAGE\s+\d+|\Z)")
_ASCII_CIPHER_CRIT_RE = re.compile(
    r"(?:\\frac\{\s*[!\"#$%&'()*+,\-\s]{1,12}\}"
    r"|\\frac\{[^}]*\}\{\s*[!\"#$%&']{1,12}\s*\}"
    r"|[!\"#$%&']{2,}\s*=\s*[!\"#$%&'\\]"
    r"|=\s*[!\"#$%&']{3,}"
    r"|=\s*\\frac\{[!\"#$%&']{1,6}\}"
    r"|(?:^|[\s|:;])(?:!\"|\"#|#\$|\$%|%&|#!|!#|\"\$|\$#|%\$)[!\"#$%&'()+\-*/]*)"
)


def _has_ascii_cipher_noise(text: str) -> bool:
    return bool(text and _ASCII_CIPHER_CRIT_RE.search(text))


def sum_compiled_index_declared_marks(mark_scheme_text: str) -> Optional[float]:
    """Sum declared marks from a compiled item-ordered mark-scheme cover table when all items specify marks."""
    if not mark_scheme_text or "mark" not in mark_scheme_text[:1500].lower():
        return None
    p1 = _split_text_by_pdf_pages(mark_scheme_text).get(1, "")
    ents = _extract_compiled_index_entries(p1) if p1 else []
    if len(ents) >= 2 and all(e.get("declaredMarks") for e in ents):
        tot = round(sum(float(e["declaredMarks"]) for e in ents), 2)
        if 5.0 <= tot <= 300.0:
            return tot
    return None


def _slice_supplement_for_question(supplement_text: str, q_label: str, orig_q: str = "") -> str:
    """Slice the matching sub-part block (e.g. `(b)`, `(c)`, `(a)(i)`) from a Visual OCR supplement."""
    s = (supplement_text or "").strip()
    if not s:
        return ""
    m_parts = re.findall(r"\(([A-Za-z0-9]+)\)", str(q_label or ""))
    # Candidate sub-part anchor patterns ordered from most specific to simplest
    anchors: list[str] = []
    if len(m_parts) >= 2:
        p1, p2 = re.escape(m_parts[0]), re.escape(m_parts[1])
        anchors.append(rf"(?im)^\s*(?:\|{0,1}\s*)?(?:{re.escape(orig_q)}\s*)?\(\s*{p1}\s*\)\s*\(\s*{p2}\s*\)")
    if m_parts:
        last_p = re.escape(m_parts[-1])
        anchors.append(rf"(?im)^\s*(?:\|{0,1}\s*)?(?:{re.escape(orig_q)}\s*)?\(\s*{last_p}\s*\)(?=\s|\||:|$)")
        if last_p.lower() == "i":
            anchors.append(rf"(?im)^\s*(?:\|{0,1}\s*)?\(\s*[1il|]\s*\)(?=\s|\||:|$)")
    next_hdr_re = re.compile(r"(?im)^\s*(?:\|\s*)?(?:\([a-h]\)|\([ivx]{1,3}\)|Notes\b|Alternative\b)")
    for pat in anchors:
        m_st = re.search(pat, s)
        if m_st:
            tail = s[m_st.start() :]
            m_end = next_hdr_re.search(tail[max(3, m_st.end() - m_st.start()) :])
            if m_end and m_end.start() >= 20:
                sliced = tail[: max(3, m_st.end() - m_st.start()) + m_end.start()].strip()
            else:
                sliced = tail[:780].strip()
            # Keep [2D Fractions] line if present in supplement
            m_2d = re.search(r"(?m)^\[2D Fractions\]:.*$", s)
            if m_2d and m_2d.group(0) not in sliced:
                sliced = f"{sliced}\n{m_2d.group(0)}"
            return sliced[:950]
    return s[:950]


def attach_visual_math_ocr_supplements(
    items: list[RubricItem],
    supplement_text: str,
    *,
    orig_q: str = "",
) -> list[RubricItem]:
    """Attach decoded Visual OCR equations ONLY to RubricItems whose criteria contain corrupted math glyphs."""
    supp = (supplement_text or "").strip()
    if not supp or not items:
        return items
    out: list[RubricItem] = []
    for it in items:
        crit = str(it.criteria or "")
        if _has_ascii_cipher_noise(crit) and "[Decoded Mark Scheme Equations" not in crit:
            dec = _slice_supplement_for_question(supp, str(it.questionNumber or ""), orig_q=orig_q)
            if dec:
                it = it.model_copy(
                    update={"criteria": f"{crit}\n[Decoded Mark Scheme Equations (Visual OCR)]:\n{dec}"}
                )
        out.append(it)
    return out


def _strip_duplicate_collapsed_table_summary(chunk_text: str) -> str:
    """Drop 1-line collapsed 'Question Scheme Marks ; \\frac{Number}{...}' summary dumps when a real pipe table follows."""
    if not chunk_text or "Question Scheme Marks" not in chunk_text:
        return chunk_text
    lines = chunk_text.splitlines()
    has_real_pipe_table = any(
        ln.strip().startswith("|") and ln.count("|") >= 3 and re.search(r"(?i)scheme|marks|question|\(\s*[a-h]\s*\)", ln)
        for ln in lines
    )
    if not has_real_pipe_table:
        return chunk_text
    kept = [
        ln for ln in lines
        if not re.match(r"^\s*Question\s+(?:Number\s+)?Scheme\s+Marks\s*;", ln, re.IGNORECASE)
    ]
    return "\n".join(kept)


def _preprocess_stacked_edexcel_rows(chunk_text: str, orig_q: str, decl_m: Optional[float]) -> str:
    """
    Expand PyMuPDF-merged multi-part Edexcel pipe-table cells BEFORE `parse_core`:
    - Case B: Single-row 1-mark-per-code sub-parts like `5(a) ; (i) ; (ii) | 7 ; \\frac{9}{k} | B1 ; B1`
    - Case C: Multi-row merged Roman headers like `4 (a)(i)(ii) ; (ii) ; (iii) ; (iv) | | a = 1/2 | ... | B1`
    - Single compound semicolon cell: `8(a) ; (i) | ...` -> `8(a)(i) | ...`
    """
    if not chunk_text or "|" not in chunk_text:
        return chunk_text
    lines = chunk_text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if "|" not in s:
            out.append(ln)
            i += 1
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        ne = [c for c in cells if c]
        if not ne:
            out.append(ln)
            i += 1
            continue
        col0 = cells[0].strip()

        # Single compound cell: `8(a) ; (i)` -> `8(a)(i)` (strictly ONE roman/alpha child)
        m_one_sub = re.fullmatch(
            r"([1-9][0-9]?\.?\s*\([a-h]\))\s*;\s*(\([ivx]{1,4}\))",
            col0,
            re.IGNORECASE,
        )
        if m_one_sub:
            parent_clean = re.sub(r"\s+", "", m_one_sub.group(1))
            cells[0] = f"{parent_clean}{m_one_sub.group(2).lower()}"
            out.append(" | ".join(cells))
            i += 1
            continue

        # Case B: `5(a) ; (i) ; (ii) | 7 ; \frac{9}{k} | B1 ; B1` (same # of codes & scheme clauses)
        m_case_b = re.fullmatch(
            r"([1-9][0-9]?\.?\s*\([a-h]\))\s*;\s*(\([ivx]{1,3}\)(?:\s*;\s*\([ivx]{1,3}\))+)",
            col0,
            re.IGNORECASE,
        )
        if m_case_b and len(cells) >= 3:
            parent_q = re.sub(r"\s+", "", m_case_b.group(1))
            rom_toks = re.findall(r"\([ivx]{1,3}\)", m_case_b.group(2), re.IGNORECASE)
            rest_ne = [c for c in cells[1:] if c]
            if len(rest_ne) == 2:
                scheme_parts = [p.strip() for p in rest_ne[0].split(";") if p.strip()]
                mark_parts = [p.strip() for p in rest_ne[1].split(";") if p.strip()]
                if len(rom_toks) == len(mark_parts) == len(scheme_parts) and all(
                    re.fullmatch(r"(?:d{0,2}M|A|B|SC)[1-9]\*?", mp, re.IGNORECASE) for mp in mark_parts
                ):
                    for rt, sp_p, mp_p in zip(rom_toks, scheme_parts, mark_parts):
                        val_m = int(re.search(r"[1-9]", mp_p).group(0))
                        out.append(f"{parent_q}{rt.lower()} | {sp_p} | {mp_p} ({val_m})")
                    i += 1
                    continue

        # Case C: Multi-row merged Roman header like `4 (a)(i)(ii) ; (ii) ; (iii) ; (iv) | | a = 1/2 | ... | B1`
        m_case_c = re.match(
            r"^([1-9][0-9]?\.?\s*\([a-h]\))\s*\([ivx]{1,3}\)\s*(?:\([ivx]{1,3}\))?\s*;\s*((?:\([ivx]{1,3}\)\s*;\s*)*\([ivx]{1,3}\))$",
            col0,
            re.IGNORECASE,
        )
        if m_case_c:
            parent_q = re.sub(r"\s+", "", m_case_c.group(1))
            tail_roms = re.findall(r"\([ivx]{1,3}\)", m_case_c.group(2), re.IGNORECASE)
            # Detect `(a)(i)(ii) ; (ii) ; (iii) ; (iv)` where the first `(ii)` is a PyMuPDF wrap duplicate of item 2
            rom_labels = ["(i)", *tail_roms]
            block_rows: list[list[str]] = [cells]
            j = i + 1
            while j < len(lines) and len(block_rows) < len(rom_labels):
                nxt_s = lines[j].strip()
                if not nxt_s or "|" not in nxt_s:
                    break
                nxt_cells = [c.strip() for c in nxt_s.strip("|").split("|")]
                if nxt_cells[0].strip():
                    break
                nxt_ne = [c for c in nxt_cells[1:] if c]
                if not nxt_ne:
                    break
                # Stop at total row like `(6)`
                if len(nxt_ne) == 1 and re.fullmatch(r"\(\s*\d+\s*\)", nxt_ne[0]):
                    break
                block_rows.append(nxt_cells)
                j += 1
            if len(block_rows) == len(rom_labels):
                for rl, br in zip(rom_labels, block_rows):
                    br_ne = [c for c in br[1:] if c]
                    if len(br_ne) >= 2:
                        marks_c = br_ne[-1]
                        scheme_c = " ; ".join(br_ne[:-1])
                        codes_in = re.findall(r"(?:d{0,2}M|A|B|SC)[1-9]\*?", marks_c, re.IGNORECASE)
                        row_pts = sum(int(re.search(r"[1-9]", cc).group(0)) for cc in codes_in)
                        if row_pts > 0:
                            out.append(f"{parent_q}{rl} | {scheme_c} | {marks_c} ({row_pts})")
                        else:
                            out.append(f"{parent_q}{rl} | {scheme_c} | {marks_c}")
                    else:
                        out.append(f"{parent_q}{rl} | {' | '.join(br[1:])}")
                i = j
                continue

        out.append(ln)
        i += 1
    return "\n".join(out)


def _split_text_by_pdf_pages(text: str) -> dict[int, str]:
    """Split extracted PDF text keyed by 1-based page number from `--- PDF PAGE N TEXT ---` headers."""
    matches = list(_PDF_PAGE_SPLIT_RE.finditer(text or ""))
    if not matches:
        return {}
    pages: dict[int, str] = {}
    for idx, m in enumerate(matches):
        pno = int(m.group(1))
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        pages[pno] = text[start:end].strip()
    return pages


def _extract_compiled_index_entries(page1_text: str) -> list[dict[str, Any]]:
    """Parse an item-ordered cover table (e.g. 'Item 01 | 1/7 | WMA13/01 ... | Q8 | 9 | pp. 2-3')."""
    lines = [ln.strip() for ln in (page1_text or "").splitlines() if ln.strip()]
    entries: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        m_item = _COMPILED_ITEM_MARKER_RE.match(lines[i])
        if not m_item:
            i += 1
            continue
        item_num = int(m_item.group(1))
        window = lines[i + 1 : i + 8]
        # Find the next Item marker inside window so we never bleed into the next row
        for j, wln in enumerate(window):
            if _COMPILED_ITEM_MARKER_RE.match(wln):
                window = window[:j]
                break
        orig_q = ""
        declared_marks: Optional[float] = None
        p_start: Optional[int] = None
        p_end: Optional[int] = None
        series = ""
        for wln in window:
            if not orig_q:
                mq = _COMPILED_ORIG_Q_RE.match(wln)
                if mq:
                    orig_q = mq.group(1)
                    continue
            if declared_marks is None and orig_q and re.fullmatch(r"[1-9][0-9]?(?:\.[05])?", wln):
                declared_marks = float(wln)
                continue
            if p_start is None:
                mp = _COMPILED_PAGE_RANGE_RE.search(wln)
                if mp and ("pp" in wln.lower() or "p." in wln.lower() or "src" in wln.lower()):
                    p_start = int(mp.group(1))
                    p_end = int(mp.group(2) or mp.group(1))
                    continue
            if not series and re.search(r"(?:WMA|WFM|WME|WST|WDM|970\d|9618|0580|20\d{2}|May|June|Jan|Oct|Nov|Feb|Mar)", wln, re.I):
                series = wln
        if p_start is not None and p_end is not None and p_end >= p_start and p_start >= 2:
            entries.append(
                {
                    "itemNum": item_num,
                    "origQ": orig_q,
                    "series": series,
                    "declaredMarks": declared_marks,
                    "pageStart": p_start,
                    "pageEnd": p_end,
                }
            )
            i += 1 + len(window)
            continue
        i += 1
    # Require >= 2 unique sequential items with non-overlapping page ranges
    if len(entries) < 2:
        # Fallback: 7-column 'ITEM / SHEET / SOURCE PAPER / Q / MARKS / SOURCE PP. / PDF PP.' cover index
        start_idx = next((idx + 1 for idx, ln in enumerate(lines) if re.fullmatch(r"PDF\s+PP\.?", ln, re.I)), 0)
        if start_idx:
            range_re = re.compile(r"^(\d{1,3})(?:\s*[–\-]\s*(\d{1,3}))?$")
            j = start_idx
            while j + 6 < len(lines):
                if re.match(r"^Reading\s+the\s+table\b", lines[j], re.I):
                    break
                if not re.fullmatch(r"0?[1-9][0-9]?", lines[j]):
                    j += 1
                    continue
                item_num = int(lines[j])
                _sheet_s, series_s, q_s, marks_s, _src_pp_s, pdf_pp_s = lines[j + 1 : j + 7]
                m_q = re.fullmatch(r"Q?\s*([1-9][0-9]?)", q_s, re.I)
                m_mk = re.fullmatch(r"([1-9][0-9]?(?:\.[05])?)", marks_s)
                m_pp = range_re.match(pdf_pp_s)
                if m_q and m_mk and m_pp:
                    p_st = int(m_pp.group(1))
                    p_en = int(m_pp.group(2) or m_pp.group(1))
                    if p_st >= 2 and p_en >= p_st:
                        entries.append(
                            {
                                "itemNum": item_num,
                                "origQ": m_q.group(1),
                                "series": series_s,
                                "declaredMarks": float(m_mk.group(1)),
                                "pageStart": p_st,
                                "pageEnd": p_en,
                            }
                        )
                    j += 7
                else:
                    j += 1
    if len(entries) < 2:
        return []
    seen_nums = {e["itemNum"] for e in entries}
    if len(seen_nums) != len(entries):
        return []
    return sorted(entries, key=lambda e: e["itemNum"])


def _renumber_item_question_label(q_label: str, item_num: int) -> str:
    """Replace leading original past-paper Q# (e.g. '8(A)', '8(B)(I)', '8') with compiled HW `item_num`."""
    q_s = str(q_label or "").strip()
    if not q_s:
        return str(item_num)
    m = re.match(r"^(?:Q(?:uestion)?\s*)?([1-9][0-9]?)(.*)$", q_s, re.IGNORECASE)
    if m:
        suffix = m.group(2) or ""
        return f"{item_num}{suffix}"
    if q_s.startswith("("):
        return f"{item_num}{q_s}"
    return f"{item_num}({q_s})" if re.fullmatch(r"[A-Za-z]+", q_s) else f"{item_num}"


def _resolve_stacked_subpart_labels(orig_q: str, tokens: list[str]) -> list[str]:
    """Resolve stacked header tokens like `['(i)', '(ii) (a)', '(b)']` into canonical labels `['3(I)', '3(II)(A)', '3(II)(B)']`."""
    out: list[str] = []
    cur_rom = ""
    cur_alpha = ""
    for raw_tok in tokens:
        t = raw_tok.strip()
        # Strip leading `orig_q` + optional `.`
        t = re.sub(rf"^{re.escape(orig_q)}\.?\s*", "", t, flags=re.IGNORECASE).strip()
        # Flat `5a`
        m_flat = re.fullmatch(r"([a-h])", t, re.IGNORECASE)
        if m_flat:
            ltr = m_flat.group(1).upper()
            if cur_rom and not cur_alpha:
                out.append(f"{orig_q}({cur_rom})({ltr})")
            else:
                cur_alpha = ltr
                cur_rom = ""
                out.append(f"{orig_q}({ltr})")
            continue
        m_ra = re.fullmatch(r"\(\s*([ivx]{1,4})\s*\)\s*\(\s*([a-h])\s*\)", t, re.IGNORECASE)
        if m_ra:
            cur_rom = m_ra.group(1).upper()
            cur_alpha = ""
            out.append(f"{orig_q}({cur_rom})({m_ra.group(2).upper()})")
            continue
        m_ar = re.fullmatch(r"\(\s*([a-h])\s*\)\s*\(\s*([ivx]{1,4})\s*\)", t, re.IGNORECASE)
        if m_ar:
            cur_alpha = m_ar.group(1).upper()
            cur_rom = ""
            out.append(f"{orig_q}({cur_alpha})({m_ar.group(2).upper()})")
            continue
        m_p_alpha = re.fullmatch(r"\(\s*([a-h])\s*\)", t, re.IGNORECASE)
        if m_p_alpha:
            ltr = m_p_alpha.group(1).upper()
            if cur_rom and not cur_alpha:
                out.append(f"{orig_q}({cur_rom})({ltr})")
            else:
                cur_alpha = ltr
                cur_rom = ""
                out.append(f"{orig_q}({ltr})")
            continue
        m_p_rom = re.fullmatch(r"\(\s*([ivx]{1,4})\s*\)", t, re.IGNORECASE)
        if m_p_rom:
            rm = m_p_rom.group(1).upper()
            if cur_alpha and not cur_rom:
                out.append(f"{orig_q}({cur_alpha})({rm})")
            else:
                cur_rom = rm
                cur_alpha = ""
                out.append(f"{orig_q}({rm})")
            continue
        out.append(f"{orig_q}({t.strip('()').upper()})")
    return out


def _split_stacked_subparts_row(chunk_text: str, orig_q: str, decl_m: Optional[float]) -> Optional[list[RubricItem]]:
    """
    Split stacked Edexcel pipe-table rows across ANY number of pipe columns, supporting:
    - Unparenthesized `5a ; 5b ; 5c | scheme | M1 ; A1 (2) ; ... ; [10]`
    - Parenthesized / Roman `5 (a) ; (b) ; (c)`, `4.(a) ; (b)`, `3 (i) ; (ii) (a) ; (b)`, `3 (i) ; (ii)`
    - Trailing `Alt(c)` alternatives (`1.(a) ; (b) ; (c) ; Alt(c)` with `(1);(2);(3);(3)` and `decl_m=6`)
    - Nested sub-bullets (`4 (a) ; (i) ; (ii) ; (b)` with `(4);(5)` and `decl_m=9`)
    """
    if not orig_q or decl_m is None or "|" not in (chunk_text or ""):
        return None
    cand_row_re = re.compile(
        rf"(?m)^\|?\s*({re.escape(orig_q)}\.?\s*(?:[a-h]|\([a-hivx]{{1,4}}\))(?:\s*\([a-hivx]{{1,4}}\))?\s*(?:;\s*(?:Alt\s*\([^)]+\)|(?:{re.escape(orig_q)}\.?\s*)?(?:[a-h]|\([a-hivx]{{1,4}}\)(?:\s*\([a-hivx]{{1,4}}\))?))\s*)+)\s*\|(.*)\|\s*$",
        re.IGNORECASE,
    )
    m_row = cand_row_re.search(chunk_text or "")
    if not m_row:
        # Try without trailing pipe
        cand_row_re2 = re.compile(
            rf"(?m)^\|?\s*({re.escape(orig_q)}\.?\s*(?:[a-h]|\([a-hivx]{{1,4}}\))(?:\s*\([a-hivx]{{1,4}}\))?\s*(?:;\s*(?:Alt\s*\([^)]+\)|(?:{re.escape(orig_q)}\.?\s*)?(?:[a-h]|\([a-hivx]{{1,4}}\)(?:\s*\([a-hivx]{{1,4}}\))?))\s*)+)\s*\|(.+)$",
            re.IGNORECASE,
        )
        m_row = cand_row_re2.search(chunk_text or "")
    if not m_row:
        return None
    header_raw = m_row.group(1).strip()
    rest_cols = [c.strip() for c in m_row.group(2).split("|") if c.strip()]
    if len(rest_cols) < 2:
        return None
    marks_col = rest_cols[-1]
    scheme_col = " ; ".join(rest_cols[:-1]).strip()

    raw_tokens = [t.strip() for t in header_raw.split(";") if t.strip()]
    if len(raw_tokens) < 2:
        return None

    # Strip trailing total marker (`; [10]`, `; (10 marks)`, `; 8 marks`)
    marks_clean = re.sub(r";?\s*(?:\[\s*\d+\s*\]|\(\s*\d+\s*marks?\s*\)|\b\d+\s*marks?)\s*$", "", marks_col, flags=re.IGNORECASE).strip(" ;")
    part_blocks = re.findall(r"(.*?)\(\s*([1-9][0-9]?)\s*\)", marks_clean)
    if len(part_blocks) < 2:
        return None

    # Handle trailing `Alt(x)` token paired with an extra trailing `(N)` mark block
    alt_note_by_token: dict[str, str] = {}
    has_alt_tokens = [i for i, tok in enumerate(raw_tokens) if re.match(r"^Alt\b", tok, re.IGNORECASE)]
    active_tokens = list(raw_tokens)
    active_blocks = list(part_blocks)
    if has_alt_tokens and len(active_blocks) == len(active_tokens):
        keep_toks: list[str] = []
        keep_blks: list[tuple[str, str]] = []
        for _idx_t, (tok, blk) in enumerate(zip(active_tokens, active_blocks)):
            if re.match(r"^Alt\b", tok, re.IGNORECASE):
                alt_note_by_token[tok.lower()] = f"Alternative marks: {blk[0].strip(' ;')} ({blk[1]})"
            else:
                keep_toks.append(tok)
                keep_blks.append(blk)
        if abs(sum(float(b[1]) for b in keep_blks) - float(decl_m)) <= 0.01:
            active_tokens = keep_toks
            active_blocks = keep_blks

    # Handle nested Roman sub-bullets inside alpha headers (`4 (a) ; (i) ; (ii) ; (b)` vs 2 totals `(4); (5)`)
    if len(active_tokens) > len(active_blocks):
        alpha_only = [
            tok for tok in active_tokens
            if re.search(r"(?:[a-h]$|\(\s*[a-h]\s*\))", tok, re.IGNORECASE)
            and not re.match(r"^Alt\b", tok, re.IGNORECASE)
        ]
        if len(alpha_only) == len(active_blocks):
            active_tokens = alpha_only

    if len(active_tokens) != len(active_blocks) or len(active_tokens) < 2:
        return None
    part_totals = [float(tot_s) for _codes, tot_s in active_blocks]
    if abs(sum(part_totals) - float(decl_m)) > 0.01:
        return None

    labels = _resolve_stacked_subpart_labels(orig_q, active_tokens)
    scheme_clauses = [c.strip() for c in scheme_col.split(";") if c.strip() and c.strip().lower() != "notes"]
    code_groups = [re.findall(r"(?:d{0,2}M|A|B|SC)[1-9](?:ft|cso|cao|\*)?", codes_s, re.IGNORECASE) for codes_s, _ in active_blocks]
    weights = [max(1, len(cg)) for cg in code_groups]
    tot_w = sum(weights)
    after_row = chunk_text[m_row.end() :].strip()

    items_out: list[RubricItem] = []
    cursor = 0
    for idx, (lbl, p_tot, cg, w) in enumerate(zip(labels, part_totals, code_groups, weights)):
        if idx == len(labels) - 1:
            part_clauses = scheme_clauses[cursor:]
        else:
            take = max(1, round(len(scheme_clauses) * w / tot_w))
            part_clauses = scheme_clauses[cursor : cursor + take]
            cursor += take
        # Extract matching notes subsection for this sub-part from `after_row`
        m_sub_parts = re.findall(r"\(([A-Za-z0-9]+)\)", lbl)
        note_hit = ""
        if after_row and m_sub_parts:
            tail_sub = m_sub_parts[-1]
            # First try exact full suffix e.g. `(ii)(a)`
            if len(m_sub_parts) >= 2:
                m_n2 = re.search(
                    rf"(?im)^\s*\(\s*{re.escape(m_sub_parts[-2])}\s*\)\s*\(\s*{re.escape(tail_sub)}\s*\)\b([\s\S]{{0,700}}?)(?=^\s*(?:\([a-h]\)|\([ivx]{{1,3}}\)|Alternative\b|Note:)|\Z)",
                    after_row,
                )
                if m_n2:
                    note_hit = m_n2.group(0).strip()[:650]
            if not note_hit:
                m_n1 = re.search(
                    rf"(?im)(?:^\s*(?:{re.escape(orig_q)})?\s*\(\s*{re.escape(tail_sub)}\s*\)\b|^\s*{re.escape(orig_q)}{re.escape(tail_sub)}\b|;\s*\(\s*{re.escape(tail_sub)}\s*\)\s*;)([\s\S]{{0,700}}?)(?=^\s*(?:\([a-h]\)|\([ivx]{{1,3}}\)|Alternative\b)|\Z)",
                    after_row,
                )
                if m_n1:
                    note_hit = m_n1.group(0).strip()[:650]

        codes_str = " ; ".join(cg)
        crit_lines = [f"{codes_str} ({p_tot:g})" if codes_str else f"({p_tot:g})"]
        if part_clauses:
            crit_lines.append(" ; ".join(part_clauses))
        if idx == len(labels) - 1 and alt_note_by_token:
            crit_lines.extend(alt_note_by_token.values())
        if note_hit:
            crit_lines.append(f"Notes: {note_hit}")
        elif after_row and len(labels) <= 3:
            crit_lines.append(f"Shared context: {after_row[:360]}")
        items_out.append(
            RubricItem(
                questionNumber=lbl,
                maxQuestionMarks=p_tot,
                criteria="\n".join(crit_lines),
            )
        )
    return items_out


def _parse_compiled_item_ordered_rubric(
    cleaned_ms_text: str,
    max_marks: float,
    parse_core: Callable[..., list[RubricItem]],
) -> Optional[list[RubricItem]]:
    """
    Parse compiled mixed-series custom-homework Mark Scheme PDFs without cross-item Q# collision.
    Detects either an explicit Page-1 'PAIRED OFFICIAL MARK SCHEME (ITEM-ORDERED)' index table
    or multiple separate 'Question Number / Scheme / Marks' tables with overlapping Q# labels.
    """
    pages_raw = _split_text_by_pdf_pages(cleaned_ms_text)
    if len(pages_raw) < 3:
        return None
    # Preserve per-page Visual Math OCR Supplements before stripping them for structural table parsing
    supps_by_page: dict[int, str] = {}
    pages: dict[int, str] = {}
    for pno_r, ptxt_r in pages_raw.items():
        supps_found = [m.group(1).strip() for m in _VISUAL_SUPP_RE.finditer(ptxt_r) if m.group(1).strip()]
        if supps_found:
            supps_by_page[pno_r] = "\n".join(supps_found)
        pages[pno_r] = _VISUAL_SUPP_RE.sub("", ptxt_r).strip()
    page1 = pages.get(1, "")
    has_compiled_banner = bool(
        re.search(
            r"PAIRED\s+OFFICIAL\s+MARK\s+SCHEME|ITEM[\s\-]+ORDERED|Compiled\s*&\s*Source\s*Pages|GRADEFORGE\s*/\s*MARK\s+SCHEMES",
            page1,
            re.IGNORECASE,
        )
    )
    entries = _extract_compiled_index_entries(page1) if has_compiled_banner else []
    if not entries:
        return None

    combined: list[RubricItem] = []
    for ent in entries:
        item_num = int(ent["itemNum"])
        orig_q = str(ent["origQ"] or "")
        p_start = int(ent["pageStart"])
        p_end = int(ent["pageEnd"])
        decl_m = ent["declaredMarks"]
        chunk_parts = [pages[p] for p in range(p_start, p_end + 1) if p in pages]
        chunk_text = "\n\n".join(chunk_parts).strip()
        chunk_supp = "\n\n".join(supps_by_page[p] for p in range(p_start, p_end + 1) if p in supps_by_page).strip()
        if not chunk_text:
            continue
        # Strip duplicate 1-line collapsed table summaries & expand merged Edexcel rows
        chunk_text = _strip_duplicate_collapsed_table_summary(chunk_text)
        chunk_text = _preprocess_stacked_edexcel_rows(chunk_text, orig_q, decl_m)
        # Normalize split pipe-table subpart prefixes like '4 ; (a)' -> '4(a)' and '4 ; (b)' -> '4(b)'
        chunk_text = re.sub(r"(?m)^(\s*[1-9][0-9]?)\s*;\s*(\([a-h]\))", r"\1\2", chunk_text)
        # Ensure chunk starts with original Q# header if the compiled PDF clipped it onto a prior line (e.g. Functions Item 01 starts directly with '(a)')
        first_non_empty = next((ln.strip() for ln in chunk_text.splitlines() if ln.strip()), "")
        if orig_q and re.match(r"^\(\s*a\s*\)", first_non_empty, re.IGNORECASE) and not re.search(rf"(?m)^\s*{re.escape(orig_q)}\s*$", chunk_text[:200]):
            chunk_text = f"Question {orig_q}\n{chunk_text}"

        # Extract true Edexcel item total (e.g. '(9 marks)', '(11)', '(12 marks)') from the isolated chunk
        chunk_total = decl_m
        m_totals = [
            float(m.group(1))
            for m in re.finditer(r"(?i)\(\s*(?:total\s*)?([1-9][0-9]?)\s*marks?\s*\)", chunk_text)
            if 1.0 <= float(m.group(1)) <= 30.0
        ]
        if m_totals:
            # Edexcel prints '(N marks)' at the bottom of the question scheme
            chunk_total = m_totals[-1]
        elif decl_m is None:
            chunk_total = max(1.0, round(max_marks / max(1, len(entries)), 1))

        # First try stacked-row splitting when a single chunk row contains all subparts (`5 (a) ; (b) ; (c)`, `4.(a) ; (b)`, etc.)
        stacked_split = _split_stacked_subparts_row(chunk_text, orig_q, decl_m) if decl_m is not None else None
        if stacked_split and abs(sum(float(x.maxQuestionMarks) for x in stacked_split) - float(decl_m)) <= 0.01:
            sub_items = stacked_split
        else:
            # Parse using the chunk's own declared/official total
            sub_items = parse_core(chunk_text, float(chunk_total or 10.0), allow_compiled_split=False)
            # Drop stray 'Overall' or header noise if real subparts exist
            if len(sub_items) >= 2:
                sub_items = [it for it in sub_items if str(it.questionNumber).lower() not in {"overall", "item", ""}]
            if stacked_split and len(stacked_split) > len(sub_items):
                sub_items = stacked_split
        # Filter strictly to `orig_q` to eliminate neighboring-question bleed on shared Edexcel MS PDF pages
        # (e.g. compiled PDF p.4 containing tail of Q5 + start of Q6, or p.11 containing Q7 + Q8).
        if orig_q and len(sub_items) >= 2:
            matched_orig = [
                it
                for it in sub_items
                if (m_lead := re.match(r"^(?:Q(?:uestion)?\s*)?([1-9][0-9]?)(?:\(|[a-zA-Z]|$)", str(it.questionNumber or "").strip(), re.I))
                and m_lead.group(1) == orig_q
            ]
            if matched_orig:
                orig_sum = sum(float(it.maxQuestionMarks) for it in matched_orig)
                if decl_m is None or orig_sum >= max(1.0, decl_m * 0.5):
                    sub_items = matched_orig
        sub_sum = round(sum(float(it.maxQuestionMarks) for it in sub_items), 2)
        # Guard: final subpart row sometimes swallows the trailing item total (e.g. '10(A)=5, 10(B)=10' for a 10m item,
        # or '10(A)=3, 10(B)=4, 10(C)=3, 10(D)=14' for a 14m item).
        if (
            decl_m is not None
            and len(sub_items) >= 2
            and abs(float(sub_items[-1].maxQuestionMarks) - float(decl_m)) <= 0.01
        ):
            prev_sum = round(sum(float(x.maxQuestionMarks) for x in sub_items[:-1]), 2)
            rem = round(float(decl_m) - prev_sum, 2)
            if 1.0 <= rem <= 12.0:
                sub_items[-1] = sub_items[-1].model_copy(update={"maxQuestionMarks": rem})
                sub_sum = round(float(decl_m), 2)
        # Drop stray bare-parent stub (e.g. '4' = 1m preamble header alongside '4A' + '4B') when explicit subparts match decl_m
        if decl_m is not None and len(sub_items) >= 2:
            no_bare = [
                it for it in sub_items
                if not re.fullmatch(r"(?:Q(?:uestion)?\s*)?[1-9][0-9]?", str(it.questionNumber or "").strip(), re.I)
            ]
            if no_bare and len(no_bare) < len(sub_items):
                nb_sum = round(sum(float(it.maxQuestionMarks) for it in no_bare), 2)
                if abs(nb_sum - decl_m) < abs(sub_sum - decl_m):
                    sub_items = no_bare
                    sub_sum = nb_sum
        # Strip duplicate 'Way 2 / Way 3 / Way 4' mark-count inflation when an Edexcel sub-part prints '(N)' or '[N]' total right beneath it
        if decl_m is not None and abs(sub_sum - decl_m) > 0.01:
            # Extract per-subpart standalone '(N)' / '[N]' totals from pipe rows (ignoring trailing '(Total N marks)' / item total '(16)')
            main_scheme_part = re.split(r"(?im)^\s*\|?\s*\(\s*total\s+\d+\s*marks?\s*\)", chunk_text, maxsplit=1)[0]
            part_totals: list[float] = []
            for ln_pt in main_scheme_part.splitlines():
                st_pt = ln_pt.strip()
                if not st_pt or re.search(r"(?i)\bmarks?\b|HW\s+ITEM|src\s+p", st_pt):
                    continue
                for m_pt in re.finditer(r"(?:^|\|\s*)[\(\[]([1-9][0-9]?)[\)\]](?=\s*(?:\||$))", st_pt):
                    val = float(m_pt.group(1))
                    if 1.0 <= val <= 15.0:
                        part_totals.append(val)
            # Drop trailing item total if it equals decl_m and precedes sum == decl_m
            if len(part_totals) >= len(sub_items) + 1 and abs(part_totals[-1] - decl_m) <= 0.01:
                part_totals = part_totals[:-1]
            # Filter out stray '(1)' / '[1]' table lines when exact suffix of len(sub_items) sums to decl_m
            if len(part_totals) == len(sub_items) and abs(sum(part_totals) - decl_m) <= 1.0:
                sub_items = [
                    si.model_copy(update={"maxQuestionMarks": float(pt_v)})
                    for si, pt_v in zip(sub_items, part_totals)
                ]
                sub_sum = round(sum(part_totals), 2)
            elif len(sub_items) == 1 and decl_m <= 20.0:
                sub_items = [sub_items[0].model_copy(update={"maxQuestionMarks": float(decl_m)})]
                sub_sum = round(float(decl_m), 2)
            else:
                # Per-subpart rescue: for any single sub_item whose max > decl_m or way-duplicated (>6 on a show-that),
                # clamp by matching '(N)' right inside its own criteria text!
                repaired_subs = []
                for si in sub_items:
                    crit_s = str(si.criteria or "")
                    # Prefer explicit final '(N)' / '[N]' at end of row OR Way-1 coded marks sum when 'Way 2' repeats codes
                    m_end_tot = re.findall(r"(?:^|\|\s*|\s)[\(\[]([1-9][0-9]?)[\)\]](?=\s*(?:\||;|$))", crit_s)
                    cand_v = float(si.maxQuestionMarks)
                    if re.search(r"(?i)\bway\s*2\b", crit_s):
                        way1 = re.split(r"(?i)\bway\s*2\b", crit_s, maxsplit=1)[0]
                        w1_codes = re.findall(r"\b(?:d{0,2}M|A|B)[1-9]\*?\b", way1)
                        if w1_codes:
                            cand_v = float(sum(int(re.search(r"[1-9]", c).group(0)) for c in w1_codes))
                    elif m_end_tot:
                        last_t = float(m_end_tot[-1])
                        if 1.0 <= last_t <= 12.0 and last_t <= decl_m:
                            cand_v = last_t
                    repaired_subs.append(si.model_copy(update={"maxQuestionMarks": cand_v}))
                rep_sum = round(sum(float(r.maxQuestionMarks) for r in repaired_subs), 2)
                if abs(rep_sum - decl_m) < abs(sub_sum - decl_m):
                    sub_items = repaired_subs
                    sub_sum = rep_sum
            if sub_items and decl_m is not None and abs(sub_sum - decl_m) > 0.01:
                sub_items = reconcile_roman_subpart_mark_hierarchy(sub_items, declared_paper_max=float(decl_m))
                sub_sum = round(sum(float(it.maxQuestionMarks) for it in sub_items), 2)
                # Final safety: if a single Roman child '(II)' holds a shared parent total, subtract sibling '(I)' marks
                if abs(sub_sum - decl_m) > 0.01 and len(sub_items) >= 2:
                    excess = round(sub_sum - float(decl_m), 2)
                    rom_idx = [
                        idx_r for idx_r, r_it in enumerate(sub_items)
                        if re.search(r"\([IVX]+\)$", str(r_it.questionNumber or ""), re.I)
                    ]
                    if excess > 0 and rom_idx:
                        last_ri = rom_idx[-1]
                        if float(sub_items[last_ri].maxQuestionMarks) - excess >= 1.0:
                            sub_items[last_ri] = sub_items[last_ri].model_copy(
                                update={"maxQuestionMarks": float(sub_items[last_ri].maxQuestionMarks) - excess}
                            )
                            sub_sum = round(sum(float(it.maxQuestionMarks) for it in sub_items), 2)
            # Re-check standalone chunk_text sliced from start of `orig_q` header to next question header
            m_q_start = re.search(rf"(?m)^\s*(?:Question\s+)?{re.escape(orig_q)}\s*(?:$|\n|\(a\)|\"|\bIn\s+this)", chunk_text)
            if m_q_start:
                sliced_after = chunk_text[m_q_start.start() :]
                # Cut if another question number appears as a standalone header inside the same page range
                m_next_q = re.search(
                    r"(?m)^(?:(?:\d{1,2})\s*$\n\s*(?:\(a\)|\"|\bIn\s+this|\bThe\s+)|Question\s+Number\s*\n\s*Scheme\s*\n\s*Marks\s*\n\s*(\d{1,2})\b)",
                    sliced_after[10:],
                )
                if m_next_q:
                    next_num = m_next_q.group(1)
                    if next_num and next_num != orig_q:
                        sliced_after = sliced_after[: 10 + m_next_q.start()]
                if len(sliced_after) >= 80 and len(sliced_after) < len(chunk_text):
                    resliced = parse_core(sliced_after, float(chunk_total or decl_m), allow_compiled_split=False)
                    resliced_matched = [
                        it
                        for it in resliced
                        if (m_l := re.match(r"^(?:Q(?:uestion)?\s*)?([1-9][0-9]?)(?:\(|[a-zA-Z]|$)", str(it.questionNumber or "").strip(), re.I))
                        and m_l.group(1) == orig_q
                    ] or resliced
                    rs_sum = round(sum(float(it.maxQuestionMarks) for it in resliced_matched), 2)
                    if abs(rs_sum - decl_m) < abs(sub_sum - decl_m):
                        sub_items = resliced_matched
                        sub_sum = rs_sum
        explicit_sum_check = sum(
            float(m.group(1))
            for m in re.finditer(r"(?m)^\s*\(([1-9][0-9]?)\)\s*$", chunk_text)
            if 1.0 <= float(m.group(1)) <= 20.0
        )
        # Prefer explicit standalone '(N)' subpart sums only when they closely match declared marks (within +-2)
        if decl_m is not None and explicit_sum_check >= 1.0 and abs(explicit_sum_check - decl_m) <= 2.0 and abs(sub_sum - explicit_sum_check) > 0.01:
            if not m_totals or abs(explicit_sum_check - m_totals[-1]) <= 0.01:
                sub_items_re = parse_core(chunk_text, float(explicit_sum_check), allow_compiled_split=False)
                if orig_q:
                    m_re = [
                        it for it in sub_items_re
                        if (m_l := re.match(r"^(?:Q(?:uestion)?\s*)?([1-9][0-9]?)(?:\(|[a-zA-Z]|$)", str(it.questionNumber or "").strip(), re.I))
                        and m_l.group(1) == orig_q
                    ]
                    if m_re:
                        sub_items_re = m_re
                if sub_items_re and abs(sum(float(it.maxQuestionMarks) for it in sub_items_re) - decl_m) < abs(sub_sum - decl_m):
                    sub_items = sub_items_re
                    sub_sum = round(sum(float(it.maxQuestionMarks) for it in sub_items), 2)

        # Ensure every emitted sub-item belongs strictly to sequential HW `item_num`
        if not sub_items:
            continue
        if chunk_supp:
            sub_items = attach_visual_math_ocr_supplements(sub_items, chunk_supp, orig_q=orig_q)
        used_keys: dict[str, int] = {}
        discrepancy = None
        if decl_m is not None and abs(sub_sum - decl_m) > 0.01:
            discrepancy = f"Official MS total ({sub_sum:g}m) differs from compiled header ({decl_m:g}m)."
        for si in sub_items:
            raw_q = str(si.questionNumber or "")
            new_q = _renumber_item_question_label(raw_q, item_num)
            # If a single sub-part got mis-numbered (e.g. an inner '2' became '2(A)' inside Item 1), force item_num prefix cleanly
            if orig_q and re.match(r"^[1-9][0-9]?\(", raw_q):
                m_lead = re.match(r"^([1-9][0-9]?)(.*)$", raw_q)
                if m_lead and m_lead.group(1) != orig_q and m_lead.group(2):
                    new_q = f"{item_num}{m_lead.group(2)}"
            nkey = re.sub(r"[^a-z0-9]+", "", new_q.lower())
            if nkey in used_keys:
                used_keys[nkey] += 1
                new_q = f"{new_q}({used_keys[nkey]})"
            else:
                used_keys[nkey] = 1
            meta = dict(si.scoringMeta or {})
            meta["compiledItemNumber"] = item_num
            meta["sourceOriginalQuestion"] = f"Q{orig_q}" if orig_q else raw_q
            if ent["series"]:
                meta["sourceSeries"] = ent["series"]
            if discrepancy:
                meta["headerMarkDiscrepancy"] = discrepancy
            combined.append(si.model_copy(update={"questionNumber": new_q, "scoringMeta": meta}))

    if len(combined) >= len(entries):
        return combined
    return None


