# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: GPL-3.0-or-later

"""Side-by-side Landscape A4 PDF report builder with Bezier connectors and relaxation-aligned cards."""

from __future__ import annotations

from html import escape
from typing import Any, Optional

from PIL import Image

from .reports_common import (
    _clean_xml,
    _float_val,
    _group_questions_by_script_page,
    _labels,
    _normalize_page_base_rgb,
    _num,
    _palette_for_status,
    _render_annotated_page_image,
    _report_language,
    _resolve_confidence_canton,
    _resolve_script_page_image,
    _status_color_for_row,
    _truncate_clean,
)
from .reports_html import (
    _build_end_summary_blocks,
    _build_left_text_highlight_box_html,
    _build_right_explanation_card_html,
)
from .utils import grade_band_for_percentage, import_pymupdf


def _solve_non_overlapping_card_positions(
    ideal_tops: list[float],
    heights: list[float],
    *,
    pane_top: float,
    pane_bottom: float,
    gap: float = 6.5,
) -> list[float]:
    """Place right-hand explanation cards aligned to their left-paper highlight Y without overlapping or overflowing."""
    n = len(heights)
    if n == 0:
        return []
    pos = [0.0] * n
    for i in range(n):
        floor_y = pane_top if i == 0 else (pos[i - 1] + heights[i - 1] + gap)
        pos[i] = max(floor_y, ideal_tops[i])
    if pos[-1] + heights[-1] > pane_bottom:
        pos[-1] = max(pane_top, pane_bottom - heights[-1])
        for i in range(n - 2, -1, -1):
            pos[i] = min(pos[i], pos[i + 1] - heights[i] - gap)
        if pos[0] < pane_top:
            pos[0] = pane_top
            for i in range(1, n):
                pos[i] = max(pos[i], pos[i - 1] + heights[i - 1] + gap)
    return pos


def _draw_connector_curve(
    pdf_page: Any,
    fitz_mod: Any,
    p_start: tuple[float, float],
    p_end: tuple[float, float],
    rgb: tuple[float, float, float],
) -> None:
    """Draw a smooth dashed Bezier connector curve + endpoint pin dots between left highlight and right explanation card."""
    x0, y0 = p_start
    x3, y3 = p_end
    mid_x = (x0 + x3) * 0.5
    p0 = fitz_mod.Point(x0, y0)
    p1 = fitz_mod.Point(mid_x, y0)
    p2 = fitz_mod.Point(mid_x, y3)
    p3 = fitz_mod.Point(x3, y3)
    shape = pdf_page.new_shape()
    shape.draw_bezier(p0, p1, p2, p3)
    shape.finish(color=rgb, width=1.35, dashes="[3 2] 0", stroke_opacity=0.88, closePath=False)
    shape.draw_circle(p0, 2.7)
    shape.finish(color=rgb, fill=rgb, width=0.8)
    shape.draw_circle(p3, 2.7)
    shape.finish(color=rgb, fill=rgb, width=0.8)
    shape.commit()


def build_pdf_report(
    result: Any,
    *,
    student_name: str = "Student",
    paper_title: str = "Assessment",
    report_language: str = "auto",
) -> bytes:
    """
    Render a side-by-side Landscape A4 PDF report matching the student's paper & GradeForge Workbench layout:
    - Pages 1..N: Highlighted student script page on the LEFT + dashed Bezier connector lines + aligned marking explanations on the RIGHT.
    - Final page(s): Paginated Score & Topic Overview, Mark-Type (M/A/B) Diagnostics, Lost-Mark Recovery Plan,
      Final Overall Feedback, Examiner Narrative, and Overall Marking Confidence Rating Canton (guaranteed zero blank pages).
    """
    if hasattr(result, "model_dump"):
        result = result.model_dump()
    fitz = import_pymupdf()

    breakdown: list[dict[str, Any]] = list(result.get("breakdown") or [])
    script_pages: list[dict[str, Any]] = list(result.get("scriptPages") or [])
    total_f = _float_val(result.get("totalAwarded"))
    max_f = max(0.0, _float_val(result.get("maxMarks")))
    pct = (total_f / max_f * 100.0) if max_f > 0 else 0.0
    band = grade_band_for_percentage(pct)
    language = _report_language(result, report_language)
    labels = _labels(language)
    conf_info = _resolve_confidence_canton(result, language=language)
    conf_pct = round(float(conf_info["overallConfidence"]) * 100)

    page_w, page_h = 842.0, 595.0  # Landscape A4
    left_x0, left_x1 = 20.0, 406.0
    right_x0, right_x1 = 432.0, 822.0
    right_w = right_x1 - right_x0
    card_css = "body, div, td, th, span { font-family: sans-serif; line-height: 1.28; }"
    density_css_map = {
        "normal": card_css,
        "snug": "body, div, td, th, span { font-family: sans-serif; line-height: 1.20; }",
        "dense": "body, div, td, th, span { font-family: sans-serif; line-height: 1.13; }",
    }

    resolved_images: dict[int, Image.Image] = {}
    for idx_p, pg in enumerate(script_pages):
        p_no = int(pg.get("pageNumber") or (idx_p + 1))
        im = _resolve_script_page_image(pg)
        if im is not None:
            resolved_images[p_no] = im

    doc = fitz.open()
    measure_doc = fitz.open()
    measure_doc_closed = False
    height_cache: dict[tuple[str, float, str, float, float], float] = {}

    try:
        def _measure_html_height(
            html_snippet: str,
            width: float,
            *,
            css_str: str = card_css,
            floor_h: float = 34.0,
            scale_low: float = 1.0,
        ) -> float:
            cache_key = (html_snippet, width, css_str, floor_h, scale_low)
            cached_h = height_cache.get(cache_key)
            if cached_h is not None:
                return cached_h
            measured_h = 3800.0
            m_page = measure_doc.new_page(width=page_w, height=4200)
            try:
                spare, _sc = m_page.insert_htmlbox(
                    fitz.Rect(0, 0, width, 3800),
                    html_snippet,
                    css=css_str,
                    scale_low=scale_low,
                )
                if spare >= 0:
                    measured_h = max(floor_h, (3800.0 - float(spare)) + 4.0)
            except Exception:
                pass
            finally:
                try:
                    measure_doc.delete_page(0)
                except Exception:
                    pass
            height_cache[cache_key] = measured_h
            return measured_h

        def _draw_running_banner(pdf_page: Any, *, is_first: bool, page_badge: str, show_split_headers: bool = True) -> float:
            hdr_html = (
                f"<table style='width:100%;border-collapse:collapse;background-color:#0f172a;color:#ffffff;'>"
                f"<tr>"
                f"<td style='padding:4.5pt 8pt;font-weight:bold;font-size:{'10.2pt' if is_first else '9pt'};color:#ffffff;'>"
                f"{escape(labels['title'])} &nbsp;·&nbsp; {escape(_clean_xml(paper_title))} "
                f"<span style='font-weight:normal;color:#cbd5e1;'>({escape(_clean_xml(student_name))})</span></td>"
                f"<td style='padding:4.5pt 8pt;text-align:right;font-size:8.4pt;color:#e2e8f0;'>"
                f"<b>{escape(page_badge)}</b> &nbsp;|&nbsp; "
                f"<b>{escape(labels['score'])}: {_num(total_f)}/{_num(max_f)} ({pct:.1f}% · {escape(band)})</b> &nbsp;|&nbsp; "
                f"{escape(labels['confidence_short'])}: {conf_pct}%</td>"
                f"</tr></table>"
            )
            pdf_page.insert_htmlbox(fitz.Rect(left_x0, 13.0, right_x1, 42.0), hdr_html, css=card_css, scale_low=0.75)
            if not show_split_headers:
                return 47.0
            col_bar_html_l = (
                f"<div style='background-color:#f1f5f9;border:0.6pt solid #cbd5e1;padding:2.5pt 6pt;"
                f"font-size:7.9pt;font-weight:bold;color:#334155;'>"
                f"{escape(labels['scanned_col'])} &nbsp;<span style='font-weight:normal;color:#64748b;'>({escape(page_badge)})</span></div>"
            )
            col_bar_html_r = (
                f"<div style='background-color:#f1f5f9;border:0.6pt solid #cbd5e1;padding:2.5pt 6pt;"
                f"font-size:7.9pt;font-weight:bold;color:#334155;'>"
                f"{escape(labels['explanations_col'])} &nbsp;"
                f"<span style='font-weight:normal;font-size:7.3pt;color:#16a34a;'>■ Full</span> "
                f"<span style='font-weight:normal;font-size:7.3pt;color:#d97706;'>■ Partial</span> "
                f"<span style='font-weight:normal;font-size:7.3pt;color:#dc2626;'>■ Lost/Review</span></div>"
            )
            pdf_page.insert_htmlbox(fitz.Rect(left_x0, 43.0, left_x1, 61.5), col_bar_html_l, css=card_css, scale_low=0.75)
            pdf_page.insert_htmlbox(fitz.Rect(right_x0, 43.0, right_x1, 61.5), col_bar_html_r, css=card_css, scale_low=0.75)
            return 65.0

        def _safe_insert_card_htmlbox(
            pdf_page: Any,
            c_rect: Any,
            html_snippet: str,
            *,
            css_str: str,
            pane_bottom_y: float,
            row: dict[str, Any],
            left_image_bytes: bytes = b"",
            left_image_dims: tuple[int, int] = (960, 1356),
            page_badge: str = "",
            pane_width: Optional[float] = None,
        ) -> tuple[Any, float]:
            """Insert a right-pane HTML card with strict spare >= 0 verification and guaranteed continuation fallback."""
            _ = pane_width
            try:
                spare, _sc = pdf_page.insert_htmlbox(c_rect, html_snippet, css=css_str, scale_low=0.45)
                if spare >= 0:
                    return pdf_page, float(c_rect.y1) - float(spare)
            except Exception:
                spare = -1.0

            expanded_rect = fitz.Rect(c_rect.x0, c_rect.y0, c_rect.x1, pane_bottom_y)
            try:
                spare, _sc = pdf_page.insert_htmlbox(expanded_rect, html_snippet, css=css_str, scale_low=0.24)
                if spare >= 0:
                    return pdf_page, float(expanded_rect.y1) - float(spare)
            except Exception:
                pass

            ov_page = doc.new_page(width=page_w, height=page_h)
            ov_badge = f"{page_badge} · cont." if page_badge else f"Q{row.get('questionNumber', '')}"
            ov_top = _draw_running_banner(ov_page, is_first=False, page_badge=ov_badge, show_split_headers=True)
            left_frame = fitz.Rect(left_x0, ov_top, left_x1, pane_bottom_y)
            shape_bg = ov_page.new_shape()
            shape_bg.draw_rect(left_frame)
            shape_bg.finish(color=(0.79, 0.83, 0.88), fill=(0.973, 0.980, 0.988), width=0.7)
            shape_bg.commit()
            if left_image_bytes:
                iw, ih = left_image_dims
                pad = 5.0
                sc = min((left_frame.width - pad * 2) / float(max(1, iw)), (left_frame.height - pad * 2) / float(max(1, ih)))
                dw, dh = iw * sc, ih * sc
                ix0 = left_frame.x0 + (left_frame.width - dw) * 0.5
                iy0 = left_frame.y0 + (left_frame.height - dh) * 0.5
                ov_page.insert_image(fitz.Rect(ix0, iy0, ix0 + dw, iy0 + dh), stream=left_image_bytes)

            full_rect = fitz.Rect(c_rect.x0, ov_top + 4.0, c_rect.x1, pane_bottom_y)
            try:
                spare2, _sc2 = ov_page.insert_htmlbox(full_rect, html_snippet, css=css_str, scale_low=0.16)
                if spare2 >= 0:
                    return ov_page, float(full_rect.y1) - float(spare2)
            except Exception:
                pass

            qk = escape(_clean_xml(str(row.get("questionNumber") or "")))
            m_v = _num(row.get("marks"))
            mx_v = _num(row.get("maxQuestionMarks"))
            r_txt = escape(_truncate_clean(_clean_xml(str(row.get("reasoning") or "")), 420))
            safe_div = (
                f"<div style='border:1pt solid #64748b;padding:6pt;font-size:7.6pt;color:#0f172a;'>"
                f"<b>Q{qk} — {escape(labels['score_prefix'])}: {m_v} / {mx_v}</b><br/>{r_txt}</div>"
            )
            ov_page.insert_htmlbox(full_rect, safe_div, css=card_css, scale_low=0.25)
            return ov_page, ov_top + 90.0

        def _build_subcards_for_row(
            row: dict[str, Any],
            *,
            density: str,
            include_scanned_excerpt: bool,
            max_card_h: float,
            scale_low: float = 1.0,
        ) -> list[tuple[dict[str, Any], str, float, str]]:
            css_d = density_css_map.get(density, card_css)
            c_html = _build_right_explanation_card_html(
                row,
                labels=labels,
                language=language,
                include_scanned_excerpt=include_scanned_excerpt,
                compact_for_pdf=True,
                density=density,
            )
            c_h = _measure_html_height(c_html, right_w, css_str=css_d, scale_low=scale_low)
            ledger = [pt for pt in (row.get("pointLedger") or []) if isinstance(pt, dict)]
            if c_h <= max_card_h or len(ledger) < 4:
                return [(row, c_html, c_h, css_d)]

            for slice_sz in (5, 4, 3):
                slices = [ledger[i : i + slice_sz] for i in range(0, len(ledger), slice_sz)]
                sub_cards: list[tuple[dict[str, Any], str, float, str]] = []
                for s_idx, slc in enumerate(slices):
                    sub_html = _build_right_explanation_card_html(
                        row,
                        labels=labels,
                        language=language,
                        include_scanned_excerpt=(include_scanned_excerpt and s_idx == 0),
                        compact_for_pdf=True,
                        density=density,
                        part_continuation_label=f"({s_idx + 1}/{len(slices)})",
                        ledger_slice=slc,
                        include_prose=(s_idx == len(slices) - 1),
                    )
                    sub_h = _measure_html_height(sub_html, right_w, css_str=css_d, scale_low=scale_low)
                    sub_cards.append((row, sub_html, sub_h, css_d))
                if all(sc[2] <= max_card_h for sc in sub_cards) or slice_sz == 3:
                    return sub_cards
            return [(row, c_html, c_h, css_d)]

        is_first_spread = True

        if resolved_images and script_pages:
            by_page, unassigned, cover_pnums = _group_questions_by_script_page(script_pages, breakdown)
            if unassigned and script_pages:
                first_active = next(
                    (int(pg.get("pageNumber") or 1) for pg in script_pages if int(pg.get("pageNumber") or 1) not in cover_pnums),
                    int(script_pages[0].get("pageNumber") or 1),
                )
                by_page.setdefault(first_active, []).extend(unassigned)

            for idx_p, pg in enumerate(script_pages):
                p_no = int(pg.get("pageNumber") or (idx_p + 1))
                is_cov = p_no in cover_pnums
                page_rows = [] if is_cov else by_page.get(p_no, [])
                base_im = resolved_images.pop(p_no, None)

                pane_top_est = 65.0
                pane_bottom = page_h - 16.0
                avail_h = pane_bottom - pane_top_est

                card_entries: list[tuple[dict[str, Any], str, float, str]] = []
                selected_gap = 6.0
                if page_rows:
                    tier_specs = (
                        ("normal", True, 6.0, 1.00),
                        ("normal", False, 5.5, 1.00),
                        ("snug", False, 4.5, 1.00),
                        ("dense", False, 3.5, 1.00),
                        ("dense", False, 3.0, 0.86),
                    )
                    fitted_single = False
                    for d_tier, inc_ex, g_pt, sc_chk in tier_specs:
                        cand_entries: list[tuple[dict[str, Any], str, float, str]] = []
                        for row in page_rows:
                            cand_entries.extend(
                                _build_subcards_for_row(
                                    row,
                                    density=d_tier,
                                    include_scanned_excerpt=inc_ex,
                                    max_card_h=avail_h - 4.0,
                                    scale_low=sc_chk,
                                )
                            )
                        tot_h = sum(ent[2] for ent in cand_entries) + g_pt * max(0, len(cand_entries) - 1)
                        if tot_h <= avail_h - 4.0 and len(cand_entries) == len(page_rows):
                            card_entries = cand_entries
                            selected_gap = g_pt
                            fitted_single = True
                            break

                    if not fitted_single:
                        chunk_avail_h = avail_h - 24.0
                        selected_gap = 5.0
                        for row in page_rows:
                            card_entries.extend(
                                _build_subcards_for_row(
                                    row,
                                    density="snug",
                                    include_scanned_excerpt=(len(page_rows) == 1),
                                    max_card_h=chunk_avail_h,
                                    scale_low=0.92,
                                )
                            )

                chunks: list[list[tuple[dict[str, Any], str, float, str]]] = []
                if not card_entries:
                    chunks.append([])
                elif len(card_entries) == len(page_rows) and (
                    sum(ent[2] for ent in card_entries) + selected_gap * max(0, len(card_entries) - 1) <= avail_h - 4.0
                ):
                    chunks.append(card_entries)
                else:
                    chunk_budget = avail_h - 24.0
                    cur_chunk: list[tuple[dict[str, Any], str, float, str]] = []
                    cur_h = 0.0
                    for entry in card_entries:
                        ent_h = min(chunk_budget, entry[2])
                        needed = ent_h + (selected_gap if cur_chunk else 0.0)
                        if cur_chunk and (cur_h + needed > chunk_budget):
                            chunks.append(cur_chunk)
                            cur_chunk = [(entry[0], entry[1], ent_h, entry[3])]
                            cur_h = ent_h
                        else:
                            cur_chunk.append((entry[0], entry[1], ent_h, entry[3]))
                            cur_h += needed
                    if cur_chunk:
                        chunks.append(cur_chunk)

                q_chunk_map: dict[str, int] = {}
                for ci, ch_list in enumerate(chunks):
                    for r_item, _h, _ch, _cs in ch_list:
                        q_k = str(r_item.get("questionNumber") or "").strip()
                        if q_k not in q_chunk_map:
                            q_chunk_map[q_k] = ci + 1

                fname_short = str(pg.get("fileName") or "Script").strip()
                norm_base_im = _normalize_page_base_rgb(base_im, max_dim=1520) if base_im is not None else None
                for chunk_idx, chunk in enumerate(chunks):
                    chunk_q_keys = {str(r.get("questionNumber") or "").strip() for r, _h, _ch, _cs in chunk}
                    if norm_base_im is not None:
                        ann_png, img_w, img_h, anchors_by_q = _render_annotated_page_image(
                            norm_base_im,
                            page_num=p_no,
                            assigned_rows=page_rows,
                            all_breakdown=breakdown,
                            active_q_keys=chunk_q_keys if chunk else set(),
                            is_cover_page=is_cov,
                            image_format="JPEG",
                        )
                    else:
                        ann_png, img_w, img_h, anchors_by_q = b"", 960, 1356, {}

                    pdf_page = doc.new_page(width=page_w, height=page_h)
                    badge_lbl = f"{fname_short} · P{p_no}" + (f" ({chunk_idx + 1}/{len(chunks)})" if len(chunks) > 1 else "")
                    pane_top = _draw_running_banner(pdf_page, is_first=is_first_spread, page_badge=badge_lbl, show_split_headers=True)
                    is_first_spread = False

                    left_frame = fitz.Rect(left_x0, pane_top, left_x1, pane_bottom)
                    shape_bg = pdf_page.new_shape()
                    shape_bg.draw_rect(left_frame)
                    shape_bg.finish(color=(0.79, 0.83, 0.88), fill=(0.973, 0.980, 0.988), width=0.7)
                    shape_bg.commit()

                    if ann_png:
                        pad = 5.0
                        avail_iw = left_frame.width - pad * 2
                        avail_ih = left_frame.height - pad * 2
                        sc = min(avail_iw / float(max(1, img_w)), avail_ih / float(max(1, img_h)))
                        draw_w = img_w * sc
                        draw_h = img_h * sc
                        ix0 = left_frame.x0 + (left_frame.width - draw_w) * 0.5
                        iy0 = left_frame.y0 + (left_frame.height - draw_h) * 0.5
                        img_rect = fitz.Rect(ix0, iy0, ix0 + draw_w, iy0 + draw_h)
                        pdf_page.insert_image(img_rect, stream=ann_png)
                    else:
                        img_rect = left_frame

                    if not chunk:
                        empty_note = labels["cover_excluded_note"] if is_cov else labels["blank_page_note"]
                        note_html = (
                            f"<div style='background-color:#f8fafc;border:0.9pt solid #94a3b8;border-left:3pt solid #64748b;"
                            f"padding:10pt 12pt;color:#334155;font-size:9pt;'>"
                            f"<b>✓ {escape(badge_lbl)}</b><br/>{escape(empty_note)}</div>"
                        )
                        pdf_page.insert_htmlbox(
                            fitz.Rect(right_x0, pane_top + 12.0, right_x1, pane_top + 130.0),
                            note_html,
                            css=card_css,
                            scale_low=0.75,
                        )
                        continue

                    eff_pane_top = pane_top
                    if len(chunks) > 1:
                        shown_qs = ", ".join(
                            f"Q{escape(_clean_xml(str(r.get('questionNumber') or '')))}"
                            for r, _h, _ch, _cs in chunk
                        )
                        sibling_bits: list[str] = []
                        for sib_r in page_rows:
                            sq = str(sib_r.get("questionNumber") or "").strip()
                            if sq and sq not in chunk_q_keys:
                                pg_ref = q_chunk_map.get(sq, 1)
                                sibling_bits.append(
                                    f"Q{escape(_clean_xml(sq))} ({_num(sib_r.get('marks'))}/{_num(sib_r.get('maxQuestionMarks'))})→P{p_no}({pg_ref}/{len(chunks)})"
                                )
                        sib_txt = (
                            (" · 同页其余题目: " if language == "zh" else " · Also on this page: ")
                            + "; ".join(sibling_bits)
                            if sibling_bits
                            else ""
                        )
                        nav_prefix = "同页题目分布:" if language == "zh" else "Same-Page Questions:"
                        nav_html = (
                            f"<div style='background-color:#eff6ff;border:0.6pt solid #bfdbfe;border-left:2.5pt solid #2563eb;"
                            f"padding:2pt 5pt;font-size:7.2pt;color:#1e3a8a;'>"
                            f"<b>{escape(nav_prefix)}</b> {shown_qs}{sib_txt}</div>"
                        )
                        nav_sp, _ = pdf_page.insert_htmlbox(
                            fitz.Rect(right_x0, pane_top, right_x1, pane_top + 22.0),
                            nav_html,
                            css=card_css,
                            scale_low=0.65,
                        )
                        used_nav_h = (22.0 - float(nav_sp)) if nav_sp >= 0 else 18.0
                        eff_pane_top = pane_top + max(16.0, used_nav_h + 3.0)

                    ideal_tops: list[float] = []
                    heights: list[float] = []
                    for idx_c, (row, _chtml, ch, _cs) in enumerate(chunk):
                        qk = str(row.get("questionNumber") or "").strip()
                        _nx, ny = anchors_by_q.get(qk, (0.94, _float_val(row.get("anchorY"), 0.2)))
                        raw_ideal = img_rect.y0 + ny * img_rect.height - 14.0
                        if idx_c == 0 and len(chunks) > 1:
                            raw_ideal = min(raw_ideal, eff_pane_top + 18.0)
                        ideal_tops.append(raw_ideal)
                        heights.append(ch)

                    card_tops = _solve_non_overlapping_card_positions(
                        ideal_tops,
                        heights,
                        pane_top=eff_pane_top,
                        pane_bottom=pane_bottom,
                        gap=selected_gap,
                    )

                    connected_on_page: set[str] = set()
                    for c_idx_r, ((row, c_html, ch, css_d), cy) in enumerate(zip(chunk, card_tops, strict=False)):
                        qk = str(row.get("questionNumber") or "").strip()
                        st_col = _status_color_for_row(row)
                        pal = _palette_for_status(st_col)
                        next_limit = (card_tops[c_idx_r + 1] - 2.0) if (c_idx_r + 1 < len(card_tops)) else pane_bottom
                        c_rect = fitz.Rect(right_x0, cy, right_x1, min(pane_bottom, max(cy + ch + 8.0, next_limit)))
                        target_page, _used_bottom = _safe_insert_card_htmlbox(
                            pdf_page,
                            c_rect,
                            c_html,
                            css_str=css_d,
                            pane_bottom_y=pane_bottom,
                            row=row,
                            left_image_bytes=ann_png,
                            left_image_dims=(img_w, img_h),
                            page_badge=badge_lbl,
                        )

                        if ann_png and qk not in connected_on_page and target_page is pdf_page:
                            connected_on_page.add(qk)
                            nx, ny = anchors_by_q.get(qk, (0.94, _float_val(row.get("anchorY"), 0.2)))
                            start_pt = (img_rect.x0 + nx * img_rect.width, img_rect.y0 + ny * img_rect.height)
                            end_pt = (right_x0, min(pane_bottom - 6.0, cy + 13.0))
                            _draw_connector_curve(pdf_page, fitz, start_pt, end_pt, pal["pdf_rgb"])

        elif breakdown:
            pane_top_est = 65.0
            pane_bottom = page_h - 16.0
            avail_h = pane_bottom - pane_top_est
            left_w = left_x1 - left_x0

            paired_entries: list[tuple[dict[str, Any], str, str, float]] = []
            for row in breakdown:
                l_html = _build_left_text_highlight_box_html(row, labels=labels)
                r_html = _build_right_explanation_card_html(
                    row,
                    labels=labels,
                    language=language,
                    include_scanned_excerpt=False,
                    compact_for_pdf=True,
                    density="snug",
                )
                lh = _measure_html_height(l_html, left_w - 12.0, css_str=density_css_map["snug"])
                rh = _measure_html_height(r_html, right_w, css_str=density_css_map["snug"])
                pair_h = min(avail_h - 4.0, max(lh, rh) + 4.0)
                paired_entries.append((row, l_html, r_html, pair_h))

            chunks_b: list[list[tuple[dict[str, Any], str, str, float]]] = []
            cur_b: list[tuple[dict[str, Any], str, str, float]] = []
            cur_bh = 0.0
            for ent in paired_entries:
                need = ent[3] + (8.0 if cur_b else 0.0)
                if cur_b and (cur_bh + need > avail_h):
                    chunks_b.append(cur_b)
                    cur_b = [ent]
                    cur_bh = ent[3]
                else:
                    cur_b.append(ent)
                    cur_bh += need
            if cur_b:
                chunks_b.append(cur_b)

            for sp_idx, chunk_b in enumerate(chunks_b, start=1):
                pdf_page = doc.new_page(width=page_w, height=page_h)
                badge_b = f"Script Sheet {sp_idx}/{len(chunks_b)}"
                pane_top = _draw_running_banner(
                    pdf_page,
                    is_first=is_first_spread,
                    page_badge=badge_b,
                    show_split_headers=True,
                )
                is_first_spread = False

                left_frame = fitz.Rect(left_x0, pane_top, left_x1, pane_bottom)
                shape_bg = pdf_page.new_shape()
                shape_bg.draw_rect(left_frame)
                shape_bg.finish(color=(0.79, 0.83, 0.88), fill=(0.985, 0.988, 0.992), width=0.7)
                shape_bg.commit()

                cy = pane_top + 4.0
                for idx_b, (row, l_html, r_html, pair_h) in enumerate(chunk_b):
                    st_col = _status_color_for_row(row)
                    pal = _palette_for_status(st_col)
                    y_end = pane_bottom - 2.0 if idx_b == len(chunk_b) - 1 else min(pane_bottom - 2.0, cy + pair_h + 6.0)
                    _safe_insert_card_htmlbox(
                        pdf_page,
                        fitz.Rect(left_x0 + 6.0, cy, left_x1 - 6.0, y_end),
                        l_html,
                        css_str=density_css_map["snug"],
                        pane_bottom_y=pane_bottom,
                        row=row,
                        page_badge=badge_b,
                    )
                    target_p_b, _b_end = _safe_insert_card_htmlbox(
                        pdf_page,
                        fitz.Rect(right_x0, cy, right_x1, y_end),
                        r_html,
                        css_str=density_css_map["snug"],
                        pane_bottom_y=pane_bottom,
                        row=row,
                        page_badge=badge_b,
                    )
                    if target_p_b is pdf_page:
                        _draw_connector_curve(
                            pdf_page,
                            fitz,
                            (left_x1 - 5.0, cy + 14.0),
                            (right_x0, cy + 14.0),
                            pal["pdf_rgb"],
                        )
                    cy = min(pane_bottom, cy + pair_h + 10.0)

        end_style = (
            "body, div, td, th, span, p, li { font-family: sans-serif; font-size: 8.8pt; color: #0f172a; line-height: 1.34; } "
            "h1 { font-size: 13.2pt; color: #0f172a; margin: 0 0 4pt 0; } "
            "h2 { font-size: 10.2pt; color: #1e3a8a; margin: 5pt 0 3.5pt 0; border-bottom: 0.8pt solid #cbd5e1; padding-bottom: 1.5pt; } "
            "table { width: 100%; border-collapse: collapse; margin-bottom: 5pt; } "
            "th, td { border: 0.6pt solid #cbd5e1; padding: 3pt 5.5pt; vertical-align: top; text-align: left; } "
            "th { background-color: #f1f5f9; font-size: 8.2pt; color: #334155; } "
            ".box { background-color: #f8fafc; border: 0.6pt solid #cbd5e1; padding: 5.5pt 7.5pt; margin-bottom: 5pt; }"
        )
        end_blocks = _build_end_summary_blocks(
            result,
            student_name=student_name,
            paper_title=paper_title,
            language=language,
            labels=labels,
            chart_chunk_size=10,
        )
        summary_w = right_x1 - left_x0
        summary_top = 48.0
        summary_bottom = page_h - 18.0
        summary_avail_h = summary_bottom - summary_top

        measured_end_blocks: list[tuple[str, float]] = [
            (blk, min(summary_avail_h - 2.0, _measure_html_height(f"<div>{blk}</div>", summary_w, css_str=end_style, floor_h=34.0)))
            for blk in end_blocks
            if blk.strip()
        ]
        measure_doc.close()
        measure_doc_closed = True

        packed_pages: list[list[tuple[str, float]]] = []
        cur_pack: list[tuple[str, float]] = []
        cur_ph = 0.0
        for blk_html, blk_h in measured_end_blocks:
            need_h = blk_h + (5.0 if cur_pack else 0.0)
            if cur_pack and (cur_ph + need_h > summary_avail_h):
                packed_pages.append(cur_pack)
                cur_pack = [(blk_html, blk_h)]
                cur_ph = blk_h
            else:
                cur_pack.append((blk_html, blk_h))
                cur_ph += need_h
        if cur_pack:
            packed_pages.append(cur_pack)

        for sum_idx, pack in enumerate(packed_pages, start=1):
            sum_badge = (
                ("终评总结" if language == "zh" else "Final Summary & Confidence")
                + (f" ({sum_idx}/{len(packed_pages)})" if len(packed_pages) > 1 else "")
            )
            end_p = doc.new_page(width=page_w, height=page_h)
            y_cur = _draw_running_banner(end_p, is_first=is_first_spread, page_badge=sum_badge, show_split_headers=False)
            is_first_spread = False
            for i_b, (blk_html, blk_h) in enumerate(pack):
                is_last_in_page = i_b == len(pack) - 1
                y_box_end = summary_bottom if is_last_in_page else min(summary_bottom, y_cur + blk_h + 6.0)
                spare, _sc = end_p.insert_htmlbox(
                    fitz.Rect(left_x0, y_cur, right_x1, y_box_end),
                    f"<div>{blk_html}</div>",
                    css=end_style,
                    scale_low=0.38,
                )
                if spare >= 0:
                    used = max(24.0, (y_box_end - y_cur) - float(spare))
                    y_cur = min(summary_bottom, y_cur + used + 5.0)
                else:
                    fresh_p = doc.new_page(width=page_w, height=page_h)
                    fy = _draw_running_banner(fresh_p, is_first=False, page_badge=sum_badge, show_split_headers=False)
                    fresh_p.insert_htmlbox(
                        fitz.Rect(left_x0, fy, right_x1, summary_bottom),
                        f"<div>{blk_html}</div>",
                        css=end_style,
                        scale_low=0.25,
                    )

        try:
            doc.subset_fonts()
        except Exception:
            pass
        return doc.tobytes(garbage=4, deflate=True)
    finally:
        if not measure_doc_closed:
            try:
                measure_doc.close()
            except Exception:
                pass
        try:
            doc.close()
        except Exception:
            pass
