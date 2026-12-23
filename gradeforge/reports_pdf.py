# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Side-by-side Landscape A4 PDF report builder with Bezier connectors and relaxation-aligned cards."""

from __future__ import annotations

from html import escape
from typing import Any, Optional

from PIL import Image

from . import __version__
from .reports_common import (
    _clean_xml,
    _compute_diagnostic_metrics,
    _extract_official_report_meta,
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
    _resolve_total_awarded,
    _row_student_comment,
    _status_color_for_row,
    _truncate_clean,
)
from .reports_html import (
    _build_cover_page_dossier_html,
    _build_end_summary_blocks,
    _build_left_text_highlight_box_html,
    _build_right_explanation_card_html,
    _vector_bar_table_html,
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


def _rect_radius(rect: Any, pts: float = 8.5) -> tuple[float, float]:
    """Convert desired corner radius in points into PyMuPDF relative (rx, ry) tuple."""
    w = max(1.0, float(rect.width))
    h = max(1.0, float(rect.height))
    return (min(0.49, pts / w), min(0.49, pts / h))


def _paint_apple_canvas(pdf_page: Any, fitz_mod: Any, page_w: float, page_h: float) -> None:
    """Fill page with authentic Apple grouped light-canvas neutral (#F8F8FA)."""
    sh = pdf_page.new_shape()
    sh.draw_rect(fitz_mod.Rect(0, 0, page_w, page_h))
    sh.finish(color=None, fill=(0.973, 0.973, 0.980), width=0.0)
    sh.commit()


def _draw_apple_platter(
    pdf_page: Any,
    fitz_mod: Any,
    rect: Any,
    *,
    radius_pts: float = 8.5,
    accent_rgb: Optional[tuple[float, float, float]] = None,
    fill_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0),
    border_rgb: tuple[float, float, float] = (0.886, 0.886, 0.906),
    border_width: float = 0.55,
) -> None:
    """Draw a rounded white Apple HIG card platter with ultra-subtle shadow and optional slim left accent bar."""
    rad = _rect_radius(rect, radius_pts)
    sh = pdf_page.new_shape()
    sh_rect = fitz_mod.Rect(rect.x0, rect.y0 + 1.1, rect.x1, rect.y1 + 1.1)
    sh.draw_rect(sh_rect, radius=rad)
    sh.finish(color=None, fill=(0.89, 0.89, 0.91), fill_opacity=0.42, width=0.0)
    sh.draw_rect(rect, radius=rad)
    sh.finish(color=border_rgb, fill=fill_rgb, width=border_width)
    if accent_rgb is not None:
        bar_rect = fitz_mod.Rect(rect.x0 + 0.6, rect.y0 + 4.0, rect.x0 + 3.0, max(rect.y0 + 8.0, rect.y1 - 4.0))
        sh.draw_rect(bar_rect, radius=_rect_radius(bar_rect, 1.4))
        sh.finish(color=None, fill=accent_rgb, width=0.0)
    sh.commit()


def _draw_connector_curve(
    pdf_page: Any,
    fitz_mod: Any,
    p_start: tuple[float, float],
    p_end: tuple[float, float],
    rgb: tuple[float, float, float],
) -> None:
    """Draw a calm continuous Bezier connector curve + haloed pin dots between script highlight and card."""
    x0, y0 = p_start
    x3, y3 = p_end
    mid_x = (x0 + x3) * 0.5
    p0 = fitz_mod.Point(x0, y0)
    p1 = fitz_mod.Point(mid_x, y0)
    p2 = fitz_mod.Point(mid_x, y3)
    p3 = fitz_mod.Point(x3, y3)
    shape = pdf_page.new_shape()
    shape.draw_bezier(p0, p1, p2, p3)
    shape.finish(color=rgb, width=0.95, stroke_opacity=0.52, closePath=False)
    for pt in (p0, p3):
        shape.draw_circle(pt, 3.0)
        shape.finish(color=(1.0, 1.0, 1.0), fill=(1.0, 1.0, 1.0), width=0.4)
        shape.draw_circle(pt, 1.9)
        shape.finish(color=rgb, fill=rgb, width=0.4)
    shape.commit()


def _stamp_official_footers(
    doc: Any,
    fitz_mod: Any,
    *,
    meta: dict[str, str],
    labels: dict[str, str],
    language: str,
) -> None:
    """Stamp crisp 3-column official running footers with `Page X of Y` onto every page."""
    total_pages = len(doc)
    if total_pages == 0:
        return
    footer_css = "body, div, span { font-family: sans-serif; font-size: 6.8pt; color: #6E6E73; line-height: 1.1; }"
    left_bits = [labels["official_record_footer"]]
    if meta.get("examBoard"):
        left_bits.append(meta["examBoard"])
    if meta.get("paperCode"):
        left_bits.append(meta["paperCode"])
    left_bits.append(f"{labels['document_ref']} {meta['documentRef']}")
    left_txt = " · ".join(left_bits)
    center_txt = (
        f"{labels['uploaded_date']}: {meta['uploadedDate']} · "
        f"{labels['assessed_date']}: {meta['assessedDate']}"
    )
    for idx, page in enumerate(doc):
        pw = float(page.rect.width)
        ph = float(page.rect.height)
        margin_x = 22.0 if pw >= 700.0 else 28.0
        line_y = ph - 20.5
        sh = page.new_shape()
        sh.draw_line(fitz_mod.Point(margin_x, line_y), fitz_mod.Point(pw - margin_x, line_y))
        sh.finish(color=(0.824, 0.824, 0.843), width=0.45)
        sh.commit()
        page_lbl = f"第 {idx + 1} / {total_pages} 页" if language == "zh" else f"Page {idx + 1} of {total_pages}"
        mid_w = max(140.0, pw - margin_x * 2)
        left_end = margin_x + mid_w * 0.50
        mid_end = margin_x + mid_w * 0.83
        page.insert_htmlbox(
            fitz_mod.Rect(margin_x, line_y + 2.5, left_end, ph - 4.0),
            f"<div style='text-align:left;'>{escape(_clean_xml(left_txt))}</div>",
            css=footer_css,
            scale_low=0.65,
        )
        page.insert_htmlbox(
            fitz_mod.Rect(left_end + 2.0, line_y + 2.5, mid_end, ph - 4.0),
            f"<div style='text-align:center;'>{escape(_clean_xml(center_txt))}</div>",
            css=footer_css,
            scale_low=0.65,
        )
        page.insert_htmlbox(
            fitz_mod.Rect(mid_end + 2.0, line_y + 2.5, pw - margin_x, ph - 4.0),
            f"<div style='text-align:right;color:#1D1D1F;font-weight:bold;'>{escape(page_lbl)}</div>",
            css=footer_css,
            scale_low=0.70,
        )


def _apply_pdf_metadata(doc: Any, *, meta: dict[str, str], labels: dict[str, str], pdf_format: str) -> None:
    """Embed official searchable PDF document metadata properties."""
    kind = "Official Transcript" if pdf_format == "official_transcript" else labels["title"]
    title_parts = [p for p in (meta.get("paperCode"), meta.get("paperTitle"), meta.get("studentName")) if p]
    subj_parts = [p for p in (meta.get("examBoard"), meta.get("paperCode"), meta.get("subject"), meta.get("examSession")) if p]
    keywords = ", ".join(
        p for p in ("GradeForge", meta.get("examBoard"), meta.get("paperCode"), meta.get("subject"), meta.get("examSession"), meta.get("documentRef")) if p
    )
    try:
        doc.set_metadata(
            {
                "title": f"{kind} — {' · '.join(title_parts)}",
                "author": "GradeForge AI Paper Marking Workbench",
                "subject": " · ".join(subj_parts) or meta.get("subject") or "Assessment",
                "keywords": keywords,
                "creator": f"GradeForge v{__version__}",
                "producer": f"GradeForge PDF Engine v{__version__}",
            }
        )
    except Exception:
        pass


def _build_official_transcript_pdf(
    result: dict[str, Any],
    *,
    meta: dict[str, str],
    labels: dict[str, str],
    language: str,
    fitz: Any,
) -> bytes:
    """Render an institutional Portrait A4 Statement of Marks & Official Examination Transcript."""
    breakdown: list[dict[str, Any]] = list(result.get("breakdown") or [])
    total_f = _resolve_total_awarded(result, breakdown)
    max_f = max(0.0, _float_val(result.get("maxMarks")))
    pct = (total_f / max_f * 100.0) if max_f > 0 else 0.0
    band = grade_band_for_percentage(pct)
    conf_info = _resolve_confidence_canton(result, language=language)
    conf_pct = round(float(conf_info["overallConfidence"]) * 100)
    diag = _compute_diagnostic_metrics(breakdown, language=language)

    page_w, page_h = 595.0, 842.0  # Portrait A4
    margin_x = 28.0
    content_w = page_w - margin_x * 2
    css = (
        "body, div, td, th, span, p, li { font-family: sans-serif; font-size: 8.3pt; color: #1D1D1F; line-height: 1.32; } "
        "h2 { font-size: 9.6pt; color: #1D1D1F; margin: 6pt 0 3.5pt 0; border-bottom: 0.7pt solid #D2D2D7; padding-bottom: 1.8pt; } "
        "table { width: 100%; border-collapse: collapse; margin-bottom: 5pt; } "
        "th, td { border: 0.45pt solid #E5E5EA; padding: 3pt 5pt; vertical-align: top; text-align: left; } "
        "th { background-color: #F2F2F7; font-size: 7.4pt; color: #48484A; }"
    )

    doc = fitz.open()
    measure_doc = fitz.open()
    try:
        def _measure(html_s: str, width: float) -> float:
            mp = measure_doc.new_page(width=page_w, height=1800)
            try:
                sp, _ = mp.insert_htmlbox(fitz.Rect(0, 0, width, 1600), html_s, css=css, scale_low=0.85)
                return max(20.0, (1600.0 - float(sp)) + 4.0) if sp >= 0 else 1200.0
            except Exception:
                return 80.0
            finally:
                try:
                    measure_doc.delete_page(0)
                except Exception:
                    pass

        def _draw_letterhead(p: Any, is_first: bool) -> float:
            sh = p.new_shape()
            sh.draw_rect(fitz.Rect(0, 0, page_w, page_h))
            sh.finish(color=None, fill=(1.0, 1.0, 1.0), width=0.0)
            hdr_h = 62.0 if is_first else 42.0
            sh.draw_rect(fitz.Rect(0, 0, page_w, hdr_h))
            sh.finish(color=None, fill=(0.973, 0.976, 0.984), width=0.0)
            sh.draw_rect(fitz.Rect(0, 0, 4.2, hdr_h))
            sh.finish(color=None, fill=(0.0, 0.333, 0.702), width=0.0)
            sh.draw_line(fitz.Point(margin_x, hdr_h), fitz.Point(page_w - margin_x, hdr_h))
            sh.finish(color=(0.0, 0.333, 0.702), width=0.9 if is_first else 0.55)
            sh.commit()
            if is_first:
                eyebrow = labels["official_header_eyebrow"]
                if meta["examBoard"]:
                    eyebrow += f" · {meta['examBoard'].upper()}"
                lh_html = (
                    f"<div style='font-size:6.8pt;font-weight:bold;color:#0055B3;letter-spacing:0.6pt;'>{escape(_clean_xml(eyebrow))}</div>"
                    f"<div style='font-size:12.8pt;font-weight:bold;color:#1D1D1F;margin-top:1.5pt;'>{escape(labels['transcript_title'])}</div>"
                    f"<div style='font-size:7.6pt;color:#6E6E73;margin-top:1pt;'>{escape(_clean_xml(meta['paperTitle']))} &nbsp;·&nbsp; {escape(_clean_xml(meta['studentName']))}</div>"
                )
                ref_html = (
                    f"<div style='text-align:right;font-size:7.1pt;color:#6E6E73;'>{escape(labels['document_ref'])}<br/>"
                    f"<b style='font-family:monospace;font-size:8.6pt;color:#0055B3;'>{escape(meta['documentRef'])}</b></div>"
                )
                p.insert_htmlbox(fitz.Rect(margin_x, 10.0, page_w - 138.0, hdr_h - 4.0), lh_html, css=css, scale_low=0.72)
                p.insert_htmlbox(fitz.Rect(page_w - 134.0, 16.0, page_w - margin_x, hdr_h - 6.0), ref_html, css=css, scale_low=0.75)
            else:
                cont_l = f"<b>{escape(labels['transcript_title'])}</b> &nbsp;·&nbsp; <span style='color:#6E6E73;'>{escape(_clean_xml(meta['paperCode'] or meta['paperTitle']))} — {escape(_clean_xml(meta['studentName']))}</span>"
                cont_r = f"<b style='font-family:monospace;color:#0055B3;'>{_num(total_f)}/{_num(max_f)} ({pct:.1f}% · {escape(band)})</b>"
                p.insert_htmlbox(fitz.Rect(margin_x, 13.0, page_w - 160.0, hdr_h - 4.0), f"<div style='font-size:8.0pt;'>{cont_l}</div>", css=css, scale_low=0.72)
                p.insert_htmlbox(fitz.Rect(page_w - 156.0, 13.0, page_w - margin_x, hdr_h - 4.0), f"<div style='text-align:right;font-size:7.8pt;'>{cont_r}</div>", css=css, scale_low=0.72)
            return hdr_h + 12.0

        # Build discrete flow sections for Portrait A4 pagination.
        blocks: list[str] = []
        blocks.append(
            f"""
            <table>
              <tr>
                <td style="width:28%;background-color:#F8F8FA;"><b>{escape(labels['student'])}</b><br/><span style="font-size:9.2pt;font-weight:bold;">{escape(_clean_xml(meta['studentName']))}</span></td>
                <td style="width:22%;background-color:#F8F8FA;"><b>{escape(labels['paper_code'])}</b><br/><span style="font-family:monospace;font-size:9.0pt;color:#0055B3;font-weight:bold;">{escape(_clean_xml(meta['paperCode'] or '—'))}</span></td>
                <td style="width:26%;background-color:#F8F8FA;"><b>{escape(labels['exam_board'])}</b><br/>{escape(_clean_xml(meta['examBoard'] or '—'))}</td>
                <td style="width:24%;background-color:#F8F8FA;"><b>{escape(labels['exam_session'])}</b><br/>{escape(_clean_xml(meta['examSession'] or '—'))}</td>
              </tr>
              <tr>
                <td><b>{'Subject' if language != 'zh' else '学科'}</b><br/>{escape(_clean_xml(meta['subject']))}</td>
                <td><b>{escape(labels['uploaded_date'])}</b><br/><span style="font-family:monospace;">{escape(meta['uploadedDate'])}</span></td>
                <td><b>{escape(labels['assessed_date'])}</b><br/><span style="font-family:monospace;">{escape(meta['assessedDate'])}</span></td>
                <td><b>{escape(labels['ms_provenance'])}</b><br/>{escape(_clean_xml(meta['markSchemeProvenance']))}</td>
              </tr>
            </table>
            """
        )

        mt_html = ""
        if diag["hasMarkCodes"]:
            mt_cells: list[str] = []
            for m_lbl, m_earn, m_max, m_col in (
                (labels["method_marks"], diag["mEarned"], diag["mMax"], "#007AFF"),
                (labels["accuracy_marks"], diag["aEarned"], diag["aMax"], "#0055B3"),
                (labels["independent_marks"], diag["bEarned"], diag["bMax"], "#5856D6"),
            ):
                if m_max > 0:
                    mt_cells.append(
                        f"<td style='background-color:#FFFFFF;border:0.45pt solid #DCE7F5;padding:4pt 6pt;'>"
                        f"<div style='font-size:7.0pt;color:#6E6E73;'>{escape(m_lbl)}</div>"
                        f"<div style='margin-top:2pt;'>{_vector_bar_table_html(m_earn / m_max, m_col, width_pt=56, height_pt=4.5)}"
                        f"<b style='font-family:monospace;font-size:8.0pt;'>{_num(m_earn)}/{_num(m_max)}</b></div></td>"
                    )
            if mt_cells:
                mt_html = f"<table style='margin-top:5pt;margin-bottom:0;'><tr>{''.join(mt_cells)}</tr></table>"

        blocks.append(
            f"""
            <div style="background-color:#F4F8FF;border:0.7pt solid #C9DDF8;border-left:3.2pt solid #0055B3;padding:9pt 11pt;margin-bottom:6pt;">
              <table style="margin:0;">
                <tr>
                  <td style="border:none;background:transparent;padding:0;width:44%;">
                    <div style="font-size:7.1pt;font-weight:bold;color:#0055B3;">{escape(labels['score'])}</div>
                    <div style="font-size:18pt;font-weight:bold;font-family:monospace;color:#1D1D1F;">{_num(total_f)} / {_num(max_f)}</div>
                  </td>
                  <td style="border:none;background:transparent;padding:0;width:22%;text-align:center;">
                    <div style="font-size:7.1pt;color:#6E6E73;">Percentage</div>
                    <div style="font-size:14pt;font-weight:bold;font-family:monospace;color:#0055B3;">{pct:.1f}%</div>
                  </td>
                  <td style="border:none;background:transparent;padding:0;width:18%;text-align:center;">
                    <div style="font-size:7.1pt;color:#6E6E73;">{escape(labels['grade_band'])}</div>
                    <div style="font-size:15pt;font-weight:bold;color:#1D1D1F;">{escape(band)}</div>
                  </td>
                  <td style="border:none;background:transparent;padding:0;width:16%;text-align:right;">
                    <div style="font-size:7.1pt;color:#6E6E73;">{escape(labels['confidence_short'])}</div>
                    <div style="font-size:13pt;font-weight:bold;font-family:monospace;color:#1D1D1F;">{conf_pct}%</div>
                  </td>
                </tr>
              </table>
              {mt_html}
            </div>
            """
        )

        # Chunked official Question & Mark-Point Ledger
        chunk_sz = 9
        q_rows: list[str] = []
        for idx_r, row in enumerate(breakdown):
            qk = escape(_clean_xml(str(row.get("questionNumber") or "")))
            mv = _float_val(row.get("marks"))
            mx = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
            ratio = max(0.0, min(1.0, mv / mx))
            st_col = _status_color_for_row(row)
            pal = _palette_for_status(st_col)
            st_lbl = f"✓ {labels['status_full']}" if st_col == "green" else (f"◐ {labels['status_partial']}" if st_col == "yellow" else f"× {labels['status_unmet']}")
            ledger = [pt for pt in (row.get("pointLedger") or []) if isinstance(pt, dict)]
            code_summary = " ".join(
                f"{'✓' if str(pt.get('status') or '') in {'awarded', 'ecf_awarded'} else ('~' if str(pt.get('status') or '') == 'partial' else '×')}{escape(_clean_xml(str(pt.get('markCode') or 'P')))}"
                for pt in ledger[:8]
            )
            comment_txt = _truncate_clean(_clean_xml(str(row.get("studentComment") or _row_student_comment(row, language) or row.get("reasoning") or "")), 145)
            zebra = "#FAFAFC" if (idx_r % 2 == 1) else "#FFFFFF"
            code_div = (
                f"<div style='font-family:monospace;color:#0055B3;font-size:7.1pt;margin-bottom:1pt;'>{code_summary}</div>"
                if code_summary
                else ""
            )
            q_rows.append(
                f"<tr style='background-color:{zebra};'>"
                f"<td style='width:10%;font-weight:bold;'>Q{qk}</td>"
                f"<td style='width:13%;font-family:monospace;font-weight:bold;color:{pal['hex_text']};background-color:{pal['hex_bg']};'>{_num(mv)} / {_num(mx)}</td>"
                f"<td style='width:24%;'>{_vector_bar_table_html(ratio, pal['hex_border'], width_pt=46, height_pt=4.0)}<b style='font-family:monospace;font-size:7.6pt;'>{round(ratio*100)}%</b> <span style='font-size:6.8pt;color:#6E6E73;'>{escape(st_lbl)}</span></td>"
                f"<td style='width:53%;font-size:7.5pt;color:#3A3A3C;'>{code_div}{escape(comment_txt)}</td>"
                f"</tr>"
            )
        if q_rows:
            total_c = (len(q_rows) + chunk_sz - 1) // chunk_sz
            for ci in range(total_c):
                sfx = f" ({ci + 1}/{total_c})" if total_c > 1 else ""
                slice_r = "".join(q_rows[ci * chunk_sz : (ci + 1) * chunk_sz])
                blocks.append(
                    f"<h2>{escape(labels['chart_heading'])}{sfx}</h2>"
                    f"<table><thead><tr>"
                    f"<th>{escape(labels['question'])}</th>"
                    f"<th>{escape(labels['marks'])}</th>"
                    f"<th>{escape(labels['attainment_status'])}</th>"
                    f"<th>{escape(labels['explanations_col'])}</th>"
                    f"</tr></thead><tbody>{slice_r}</tbody></table>"
                )

        # Reuse official feedback, recovery plan, narrative, confidence & sign-off blocks from reports_html
        end_blocks = _build_end_summary_blocks(
            result,
            student_name=meta["studentName"],
            paper_title=meta["paperTitle"],
            language=language,
            labels=labels,
            chart_chunk_size=10,
            vector_bars=True,
        )
        # Skip the first 2 duplicate overview/chart blocks since transcript already rendered them richer above.
        if len(end_blocks) >= 2:
            blocks.extend(end_blocks[2:])
        else:
            blocks.extend(end_blocks)

        page_bottom = page_h - 32.0
        cur_p = doc.new_page(width=page_w, height=page_h)
        y_cur = _draw_letterhead(cur_p, is_first=True)
        for blk in blocks:
            blk_s = f"<div>{blk}</div>"
            bh = _measure(blk_s, content_w)
            if y_cur + bh > page_bottom and y_cur > 100.0:
                cur_p = doc.new_page(width=page_w, height=page_h)
                y_cur = _draw_letterhead(cur_p, is_first=False)
            avail = max(40.0, page_bottom - y_cur)
            sp, _ = cur_p.insert_htmlbox(fitz.Rect(margin_x, y_cur, page_w - margin_x, page_bottom), blk_s, css=css, scale_low=0.38)
            if sp >= 0:
                used = max(24.0, (avail - float(sp)) + 6.0)
                y_cur += used + 4.0
            else:
                cur_p = doc.new_page(width=page_w, height=page_h)
                y_cur = _draw_letterhead(cur_p, is_first=False)
                cur_p.insert_htmlbox(fitz.Rect(margin_x, y_cur, page_w - margin_x, page_bottom), blk_s, css=css, scale_low=0.28)
                y_cur = page_bottom

        _stamp_official_footers(doc, fitz, meta=meta, labels=labels, language=language)
        _apply_pdf_metadata(doc, meta=meta, labels=labels, pdf_format="official_transcript")
        try:
            doc.subset_fonts()
        except Exception:
            pass
        return doc.tobytes(garbage=4, deflate=True)
    finally:
        try:
            measure_doc.close()
        except Exception:
            pass
        try:
            doc.close()
        except Exception:
            pass


def build_pdf_report(
    result: Any,
    *,
    student_name: str = "Student",
    paper_title: str = "Assessment",
    report_language: str = "auto",
    pdf_format: str = "annotated",
) -> bytes:
    """
    Render an official GradeForge PDF report:
    - `pdf_format="annotated"` (default): Landscape A4 side-by-side highlighted script spreads +
      official masthead & Page X of Y running footers + Page 1 examination dossier + end summary.
    - `pdf_format="official_transcript"`: Portrait A4 institutional Statement of Marks & Examiner Transcript.
    """
    if hasattr(result, "model_dump"):
        result = result.model_dump()
    fitz = import_pymupdf()

    language = _report_language(result, report_language)
    labels = _labels(language)
    meta = _extract_official_report_meta(result, student_name=student_name, paper_title=paper_title, language=language)
    fmt_norm = str(pdf_format or "annotated").strip().lower()
    if fmt_norm in {"official_transcript", "transcript", "statement", "official"}:
        return _build_official_transcript_pdf(result, meta=meta, labels=labels, language=language, fitz=fitz)

    breakdown: list[dict[str, Any]] = list(result.get("breakdown") or [])
    script_pages: list[dict[str, Any]] = list(result.get("scriptPages") or [])
    total_f = _resolve_total_awarded(result, breakdown)
    max_f = max(0.0, _float_val(result.get("maxMarks")))
    pct = (total_f / max_f * 100.0) if max_f > 0 else 0.0
    band = grade_band_for_percentage(pct)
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
            _paint_apple_canvas(pdf_page, fitz, page_w, page_h)
            # Crisp Apple light white official header bar + institutional accent + bottom hairline
            hdr_sh = pdf_page.new_shape()
            hdr_sh.draw_rect(fitz.Rect(0, 0, page_w, 42.5))
            hdr_sh.finish(color=None, fill=(1.0, 1.0, 1.0), width=0.0)
            hdr_sh.draw_rect(fitz.Rect(0, 0, 3.6, 42.5))
            hdr_sh.finish(color=None, fill=(0.0, 0.333, 0.702), width=0.0)
            hdr_sh.draw_line(fitz.Point(0, 42.5), fitz.Point(page_w, 42.5))
            hdr_sh.finish(color=(0.824, 0.824, 0.843), width=0.55)
            hdr_sh.commit()

            # Rounded vector score capsule pill on the right
            pill_rect = fitz.Rect(586.0, 12.0, 760.0, 30.0)
            pill_sh = pdf_page.new_shape()
            pill_sh.draw_rect(pill_rect, radius=_rect_radius(pill_rect, 9.0))
            pill_sh.finish(color=(0.788, 0.867, 0.973), fill=(0.941, 0.969, 1.0), width=0.45)
            pill_sh.commit()

            eyebrow_bits = [labels["official_header_eyebrow"]]
            if meta.get("examBoard"):
                eyebrow_bits.append(meta["examBoard"])
            if meta.get("paperCode"):
                eyebrow_bits.append(meta["paperCode"])
            if meta.get("examSession"):
                eyebrow_bits.append(meta["examSession"])
            eyebrow_line = " · ".join(eyebrow_bits)
            title_html = (
                f"<div style='font-size:6.1pt;font-weight:bold;color:#0055B3;letter-spacing:0.4pt;margin-bottom:0.8pt;'>"
                f"{escape(_clean_xml(eyebrow_line))}</div>"
                f"<div style='font-size:{'9.4pt' if is_first else '8.7pt'};color:#1D1D1F;'>"
                f"<b>{escape(labels['title'])}</b> &nbsp;·&nbsp; "
                f"<span style='color:#6E6E73;'>{escape(_clean_xml(paper_title))} ({escape(_clean_xml(student_name))})</span></div>"
            )
            badge_html = (
                f"<div style='text-align:right;font-size:7.3pt;color:#6E6E73;padding-top:4pt;'>"
                f"{escape(page_badge)}</div>"
            )
            pill_html = (
                f"<div style='text-align:center;font-size:7.8pt;color:#1D1D1F;padding-top:1.4pt;'>"
                f"<b>{escape(labels['score'])}: {_num(total_f)}/{_num(max_f)}</b> "
                f"<span style='color:#0055B3;'>({pct:.1f}% · {escape(band)})</span></div>"
            )
            conf_html = (
                f"<div style='text-align:right;font-size:7.6pt;color:#6E6E73;padding-top:2pt;'>"
                f"{escape(labels['confidence_short'])} <b style='color:#1D1D1F;'>{conf_pct}%</b></div>"
            )
            pdf_page.insert_htmlbox(fitz.Rect(left_x0, 7.0, 456.0, 39.5), title_html, css=card_css, scale_low=0.68)
            pdf_page.insert_htmlbox(fitz.Rect(458.0, 12.0, 581.0, 33.0), badge_html, css=card_css, scale_low=0.68)
            pdf_page.insert_htmlbox(fitz.Rect(pill_rect.x0 + 4.0, 13.5, pill_rect.x1 - 4.0, 30.5), pill_html, css=card_css, scale_low=0.68)
            pdf_page.insert_htmlbox(fitz.Rect(764.0, 13.0, right_x1, 31.5), conf_html, css=card_css, scale_low=0.72)

            if not show_split_headers:
                return 49.0

            cap_l = (
                f"<div style='font-size:7.6pt;font-weight:bold;color:#6E6E73;'>"
                f"{escape(labels['scanned_col'])} &nbsp;<span style='font-weight:normal;color:#8E8E93;'>({escape(page_badge)})</span></div>"
            )
            cap_r = (
                f"<div style='font-size:7.6pt;font-weight:bold;color:#6E6E73;'>"
                f"{escape(labels['explanations_col'])}</div>"
            )
            pdf_page.insert_htmlbox(fitz.Rect(left_x0 + 2.0, 46.5, left_x1, 61.0), cap_l, css=card_css, scale_low=0.75)
            pdf_page.insert_htmlbox(fitz.Rect(right_x0 + 2.0, 46.5, 692.0, 61.0), cap_r, css=card_css, scale_low=0.75)
            leg_items = (
                (706.0, (0.0, 0.478, 1.0), "Full"),
                (742.0, (0.76, 0.49, 0.08), "Partial"),
                (784.0, (0.557, 0.557, 0.576), "Review"),
            )
            leg_sh = pdf_page.new_shape()
            for dot_x, rgb, _lbl in leg_items:
                leg_sh.draw_circle(fitz.Point(dot_x, 51.8), 2.3)
                leg_sh.finish(color=None, fill=rgb, width=0.0)
            leg_sh.commit()
            for dot_x, _rgb, lbl_txt in leg_items:
                pdf_page.insert_htmlbox(
                    fitz.Rect(dot_x + 5.0, 46.8, dot_x + 38.0, 60.5),
                    f"<div style='font-size:7.1pt;color:#6E6E73;'>{lbl_txt}</div>",
                    css=card_css,
                    scale_low=0.75,
                )
            return 64.0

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
            draw_platter: bool = True,
        ) -> tuple[Any, float]:
            """Insert a right-pane borderless card inside a native rounded Apple vector platter with strict spare >= 0."""
            _ = pane_width
            st_col_c = _status_color_for_row(row)
            pal_c = _palette_for_status(st_col_c)
            inner_pad_l = 5.5 if draw_platter else 0.0
            inner_pad_r = 3.5 if draw_platter else 0.0
            inner_pad_y = 2.5 if draw_platter else 0.0

            def _try_draw_on(target_p: Any, outer_r: Any, scale_min: float) -> Optional[float]:
                inner_r = fitz.Rect(
                    outer_r.x0 + inner_pad_l,
                    outer_r.y0 + inner_pad_y,
                    outer_r.x1 - inner_pad_r,
                    outer_r.y1 - inner_pad_y,
                )
                try:
                    # Measure exact used height on scratch page first? Use outer_r directly via spare check; draw platter cleanly underneath.
                    if draw_platter:
                        # Compute exact rendered bottom so platter hugs card content nicely
                        spare_chk, _sc_chk = measure_probe_spare(inner_r, html_snippet, css_str, scale_min)
                        if spare_chk < 0:
                            return None
                        used_end = min(outer_r.y1, max(outer_r.y0 + 26.0, inner_r.y1 - spare_chk + inner_pad_y + 1.0))
                        # Re-measure against a generous rect to prevent extra bottom gap from outer_r padding
                        if spare_chk < 6.0 and outer_r.y1 < pane_bottom_y - 4.0:
                            probe_h = _measure_html_height(html_snippet, inner_r.width, css_str=css_str, floor_h=24.0, scale_low=scale_min)
                            used_end = min(outer_r.y1, max(outer_r.y0 + 26.0, outer_r.y0 + probe_h + inner_pad_y * 2.0))
                        _draw_apple_platter(
                            target_p,
                            fitz,
                            fitz.Rect(outer_r.x0, outer_r.y0, outer_r.x1, used_end),
                            radius_pts=8.0,
                            accent_rgb=pal_c["pdf_rgb"],
                        )
                    spare, _sc = target_p.insert_htmlbox(inner_r, html_snippet, css=css_str, scale_low=scale_min)
                    if spare >= 0:
                        return float(inner_r.y1) - float(spare)
                except Exception:
                    return None
                return None

            def measure_probe_spare(rect_in: Any, snip: str, css_s: str, sc_min: float) -> tuple[float, float]:
                if not measure_doc_closed:
                    tp = measure_doc.new_page(width=page_w, height=page_h)
                    try:
                        return tp.insert_htmlbox(rect_in, snip, css=css_s, scale_low=sc_min)
                    finally:
                        try:
                            measure_doc.delete_page(0)
                        except Exception:
                            pass
                tmp_d = fitz.open()
                try:
                    tp = tmp_d.new_page(width=page_w, height=page_h)
                    return tp.insert_htmlbox(rect_in, snip, css=css_s, scale_low=sc_min)
                finally:
                    tmp_d.close()

            used_b = _try_draw_on(pdf_page, c_rect, 0.45)
            if used_b is not None:
                return pdf_page, used_b

            expanded_rect = fitz.Rect(c_rect.x0, c_rect.y0, c_rect.x1, pane_bottom_y)
            used_b = _try_draw_on(pdf_page, expanded_rect, 0.24)
            if used_b is not None:
                return pdf_page, used_b

            ov_page = doc.new_page(width=page_w, height=page_h)
            ov_badge = f"{page_badge} · cont." if page_badge else f"Q{row.get('questionNumber', '')}"
            ov_top = _draw_running_banner(ov_page, is_first=False, page_badge=ov_badge, show_split_headers=True)
            left_frame = fitz.Rect(left_x0, ov_top, left_x1, pane_bottom_y)
            _draw_apple_platter(ov_page, fitz, left_frame, radius_pts=9.0, border_rgb=(0.824, 0.824, 0.843))
            if left_image_bytes:
                iw, ih = left_image_dims
                pad = 6.0
                sc = min((left_frame.width - pad * 2) / float(max(1, iw)), (left_frame.height - pad * 2) / float(max(1, ih)))
                dw, dh = iw * sc, ih * sc
                ix0 = left_frame.x0 + (left_frame.width - dw) * 0.5
                iy0 = left_frame.y0 + (left_frame.height - dh) * 0.5
                ov_page.insert_image(fitz.Rect(ix0, iy0, ix0 + dw, iy0 + dh), stream=left_image_bytes)

            full_rect = fitz.Rect(c_rect.x0, ov_top + 4.0, c_rect.x1, pane_bottom_y)
            used_b = _try_draw_on(ov_page, full_rect, 0.16)
            if used_b is not None:
                return ov_page, used_b

            qk = escape(_clean_xml(str(row.get("questionNumber") or "")))
            m_v = _num(row.get("marks"))
            mx_v = _num(row.get("maxQuestionMarks"))
            r_txt = escape(_truncate_clean(_clean_xml(str(row.get("reasoning") or "")), 420))
            _draw_apple_platter(
                ov_page,
                fitz,
                fitz.Rect(full_rect.x0, full_rect.y0, full_rect.x1, min(pane_bottom_y, full_rect.y0 + 96.0)),
                radius_pts=8.0,
                accent_rgb=pal_c["pdf_rgb"],
            )
            safe_div = (
                f"<div style='padding:5pt 7pt;font-size:7.6pt;color:#1D1D1F;'>"
                f"<b>Q{qk} — {escape(labels['score_prefix'])}: {m_v} / {mx_v}</b><br/>{r_txt}</div>"
            )
            ov_page.insert_htmlbox(fitz.Rect(full_rect.x0 + 5.0, full_rect.y0 + 2.0, full_rect.x1 - 3.0, pane_bottom_y), safe_div, css=card_css, scale_low=0.25)
            return ov_page, ov_top + 96.0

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
                pane_bottom = page_h - 26.0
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
                    _draw_apple_platter(pdf_page, fitz, left_frame, radius_pts=9.0, border_rgb=(0.824, 0.824, 0.843))

                    if ann_png:
                        pad = 6.0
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
                        if is_cov:
                            dossier_html = _build_cover_page_dossier_html(result, meta=meta, labels=labels, language=language)
                            note_rect = fitz.Rect(right_x0, pane_top, right_x1, min(pane_bottom, pane_top + 430.0))
                            _draw_apple_platter(pdf_page, fitz, note_rect, radius_pts=9.0, accent_rgb=(0.0, 0.333, 0.702))
                            pdf_page.insert_htmlbox(
                                fitz.Rect(note_rect.x0 + 5.0, note_rect.y0 + 3.0, note_rect.x1 - 5.0, note_rect.y1 - 3.0),
                                dossier_html,
                                css=card_css,
                                scale_low=0.65,
                            )
                        else:
                            empty_note = labels["blank_page_note"]
                            note_rect = fitz.Rect(right_x0, pane_top + 10.0, right_x1, pane_top + 78.0)
                            _draw_apple_platter(pdf_page, fitz, note_rect, radius_pts=8.5, accent_rgb=(0.557, 0.557, 0.576))
                            note_html = (
                                f"<div style='padding:8pt 10pt;color:#48484A;font-size:8.6pt;'>"
                                f"<b style='color:#1D1D1F;'>✓ {escape(badge_lbl)}</b><br/>{escape(empty_note)}</div>"
                            )
                            pdf_page.insert_htmlbox(
                                fitz.Rect(note_rect.x0 + 5.0, note_rect.y0 + 3.0, note_rect.x1 - 4.0, note_rect.y1 - 3.0),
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
                        nav_rect = fitz.Rect(right_x0, pane_top, right_x1, pane_top + 22.0)
                        _draw_apple_platter(
                            pdf_page,
                            fitz,
                            nav_rect,
                            radius_pts=6.5,
                            fill_rgb=(0.957, 0.973, 1.0),
                            border_rgb=(0.788, 0.867, 0.973),
                            accent_rgb=(0.0, 0.478, 1.0),
                        )
                        nav_html = (
                            f"<div style='padding:2pt 6pt;font-size:7.1pt;color:#0055B3;'>"
                            f"<b>{escape(nav_prefix)}</b> {shown_qs}{sib_txt}</div>"
                        )
                        nav_sp, _ = pdf_page.insert_htmlbox(
                            fitz.Rect(nav_rect.x0 + 4.0, nav_rect.y0 + 1.0, nav_rect.x1 - 3.0, nav_rect.y1 - 1.0),
                            nav_html,
                            css=card_css,
                            scale_low=0.65,
                        )
                        used_nav_h = (20.0 - float(nav_sp)) if nav_sp >= 0 else 18.0
                        eff_pane_top = pane_top + max(16.0, used_nav_h + 5.0)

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
            pane_bottom = page_h - 26.0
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
                _draw_apple_platter(pdf_page, fitz, left_frame, radius_pts=9.0, border_rgb=(0.824, 0.824, 0.843))

                cy = pane_top + 6.0
                for idx_b, (row, l_html, r_html, pair_h) in enumerate(chunk_b):
                    st_col = _status_color_for_row(row)
                    pal = _palette_for_status(st_col)
                    y_end = pane_bottom - 4.0 if idx_b == len(chunk_b) - 1 else min(pane_bottom - 4.0, cy + pair_h + 6.0)
                    _safe_insert_card_htmlbox(
                        pdf_page,
                        fitz.Rect(left_x0 + 6.0, cy, left_x1 - 6.0, y_end),
                        l_html,
                        css_str=density_css_map["snug"],
                        pane_bottom_y=pane_bottom,
                        row=row,
                        page_badge=badge_b,
                        draw_platter=False,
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
            "body, div, td, th, span, p, li { font-family: sans-serif; font-size: 8.5pt; color: #1D1D1F; line-height: 1.34; } "
            "h1 { font-size: 12.6pt; color: #1D1D1F; margin: 0 0 4pt 0; } "
            "h2 { font-size: 9.8pt; color: #1D1D1F; margin: 4pt 0 3.5pt 0; border-bottom: 0.6pt solid #E5E5EA; padding-bottom: 1.5pt; } "
            "table { width: 100%; border-collapse: collapse; margin-bottom: 4pt; } "
            "th, td { border: 0.5pt solid #E5E5EA; padding: 3pt 5.5pt; vertical-align: top; text-align: left; } "
            "th { background-color: #F5F5F7; font-size: 8.0pt; color: #6E6E73; } "
            ".box { background-color: #F8F8FA; border: 0.5pt solid #E5E5EA; padding: 5.5pt 7.5pt; margin-bottom: 4pt; }"
        )
        end_blocks = _build_end_summary_blocks(
            result,
            student_name=student_name,
            paper_title=paper_title,
            language=language,
            labels=labels,
            chart_chunk_size=10,
            vector_bars=True,
        )
        summary_w = right_x1 - left_x0 - 16.0
        summary_top = 49.0
        summary_bottom = page_h - 28.0
        summary_avail_h = summary_bottom - summary_top

        measured_end_blocks: list[tuple[str, float]] = [
            (blk, min(summary_avail_h - 4.0, _measure_html_height(f"<div>{blk}</div>", summary_w, css_str=end_style, floor_h=34.0) + 10.0))
            for blk in end_blocks
            if blk.strip()
        ]
        measure_doc.close()
        measure_doc_closed = True

        packed_pages: list[list[tuple[str, float]]] = []
        cur_pack: list[tuple[str, float]] = []
        cur_ph = 0.0
        for blk_html, blk_h in measured_end_blocks:
            need_h = blk_h + (8.0 if cur_pack else 0.0)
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
                inner_rect = fitz.Rect(left_x0 + 8.0, y_cur + 5.0, right_x1 - 8.0, y_box_end - 5.0)
                platter_h = min(y_box_end, y_cur + blk_h + 2.0)
                _draw_apple_platter(
                    end_p,
                    fitz,
                    fitz.Rect(left_x0, y_cur, right_x1, max(y_cur + 28.0, platter_h)),
                    radius_pts=9.0,
                    border_rgb=(0.824, 0.824, 0.843),
                )
                spare, _sc = end_p.insert_htmlbox(
                    inner_rect,
                    f"<div>{blk_html}</div>",
                    css=end_style,
                    scale_low=0.38,
                )
                if spare >= 0:
                    used = max(28.0, (inner_rect.height - float(spare)) + 10.0)
                    y_cur = min(summary_bottom, y_cur + used + 8.0)
                else:
                    fresh_p = doc.new_page(width=page_w, height=page_h)
                    fy = _draw_running_banner(fresh_p, is_first=False, page_badge=sum_badge, show_split_headers=False)
                    _draw_apple_platter(
                        fresh_p,
                        fitz,
                        fitz.Rect(left_x0, fy, right_x1, summary_bottom),
                        radius_pts=9.0,
                        border_rgb=(0.824, 0.824, 0.843),
                    )
                    fresh_p.insert_htmlbox(
                        fitz.Rect(left_x0 + 8.0, fy + 5.0, right_x1 - 8.0, summary_bottom - 5.0),
                        f"<div>{blk_html}</div>",
                        css=end_style,
                        scale_low=0.25,
                    )

        _stamp_official_footers(doc, fitz, meta=meta, labels=labels, language=language)
        _apply_pdf_metadata(doc, meta=meta, labels=labels, pdf_format="annotated")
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
