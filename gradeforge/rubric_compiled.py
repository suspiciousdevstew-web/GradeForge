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


def _split_stacked_subparts_row(chunk_text: str, orig_q: str, decl_m: Optional[float]) -> Optional[list[RubricItem]]:
    """Split stacked Edexcel pipe-table rows like '5a ; 5b ; 5c | scheme... | M1 ; A1 (2) ; ... ; [10]'."""
    if not orig_q or decl_m is None:
        return None
    row_re = re.compile(
        rf"(?m)^\s*({re.escape(orig_q)}[a-h](?:\s*;\s*{re.escape(orig_q)}[a-h])+)\s*\|(.*?)\|([^|\n]*)$",
        re.IGNORECASE,
    )
    m_row = row_re.search(chunk_text or "")
    if not m_row:
        return None
    part_letters = re.findall(rf"{re.escape(orig_q)}([a-h])", m_row.group(1), re.IGNORECASE)
    if len(part_letters) < 2:
        return None
    scheme_col = m_row.group(2).strip()
    marks_col = m_row.group(3).strip()
    # Split marks column into per-subpart code groups ending at each parenthesized total '(N)'
    marks_clean = re.sub(r";\s*\[\s*\d+\s*\]\s*$", "", marks_col).strip()
    part_blocks = re.findall(r"(.*?)\(\s*([1-9][0-9]?)\s*\)", marks_clean)
    if len(part_blocks) != len(part_letters):
        return None
    part_totals = [float(tot_s) for _codes, tot_s in part_blocks]
    if abs(sum(part_totals) - float(decl_m)) > 0.01:
        return None
    # Count mark codes per subpart to partition semicolon-delimited scheme clauses proportionally
    scheme_clauses = [c.strip() for c in scheme_col.split(";") if c.strip() and c.strip().lower() != "notes"]
    code_groups = [re.findall(r"(?:d{0,2}M|A|B|SC)[1-9]\*?", codes_s, re.IGNORECASE) for codes_s, _ in part_blocks]
    weights = [max(1, len(cg)) for cg in code_groups]
    tot_w = sum(weights)
    # Optional notes section following the row
    after_row = chunk_text[m_row.end() :].strip()
    notes_by_part: dict[str, str] = {}
    for ch in part_letters:
        m_n = re.search(rf"(?i)\b{re.escape(orig_q)}{re.escape(ch)}\b([^\n]*(?:\n(?![1-9][0-9]?[a-h]\b)[^\n]*)*)", after_row)
        if m_n:
            notes_by_part[ch.lower()] = m_n.group(0).strip()[:600]
    items_out: list[RubricItem] = []
    cursor = 0
    for idx, (ch, p_tot, cg, w) in enumerate(zip(part_letters, part_totals, code_groups, weights)):
        if idx == len(part_letters) - 1:
            part_clauses = scheme_clauses[cursor:]
        else:
            take = max(1, round(len(scheme_clauses) * w / tot_w))
            part_clauses = scheme_clauses[cursor : cursor + take]
            cursor += take
        codes_str = " ; ".join(cg)
        crit_lines = [f"{codes_str} ({p_tot:g})" if codes_str else f"({p_tot:g})"]
        if part_clauses:
            crit_lines.append(" ; ".join(part_clauses))
        if ch.lower() in notes_by_part:
            crit_lines.append(f"Notes: {notes_by_part[ch.lower()]}")
        elif after_row:
            crit_lines.append(f"Shared context: {after_row[:360]}")
        items_out.append(
            RubricItem(
                questionNumber=f"{orig_q}({ch.upper()})",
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
    pages = _split_text_by_pdf_pages(cleaned_ms_text)
    if len(pages) < 3:
        return None
    page1 = pages.get(1, "")
    has_compiled_banner = bool(
        re.search(r"PAIRED\s+OFFICIAL\s+MARK\s+SCHEME|ITEM[\s\-]+ORDERED|Compiled\s*&\s*Source\s*Pages", page1, re.IGNORECASE)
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
        if not chunk_text:
            continue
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

        # First parse using the chunk's own declared/official total
        sub_items = parse_core(chunk_text, float(chunk_total or 10.0), allow_compiled_split=False)
        # Drop stray 'Overall' or header noise if real subparts exist
        if len(sub_items) >= 2:
            sub_items = [it for it in sub_items if str(it.questionNumber).lower() not in {"overall", "item", ""}]
        if len(sub_items) == 1 and decl_m is not None:
            stacked_split = _split_stacked_subparts_row(chunk_text, orig_q, decl_m)
            if stacked_split:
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


