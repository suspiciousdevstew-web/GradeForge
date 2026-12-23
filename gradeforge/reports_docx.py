# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Landscape OpenXML Word (.docx) side-by-side report builder."""

from __future__ import annotations

import io
import zipfile
from html import escape
from typing import Any, Optional

from PIL import Image

from .precision import extract_row_scanned_answer
from .reports_common import (
    A_NS,
    PIC_NS,
    REL_NS,
    WORD_NS,
    WP_NS,
    _clean_xml,
    _compute_diagnostic_metrics,
    _ensure_student_summary,
    _filter_display_warnings,
    _float_val,
    _format_clean_explanation_lines,
    _group_questions_by_script_page,
    _labels,
    _num,
    _palette_for_status,
    _render_annotated_page_image,
    _report_language,
    _resolve_confidence_canton,
    _resolve_script_page_image,
    _resolve_total_awarded,
    _row_student_comment,
    _sanitize_narrative_for_export,
    _status_color_for_row,
    _unicode_bar,
)
from .utils import grade_band_for_percentage


def _page_break_paragraph() -> str:
    return '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'


def _docx_inline_image_paragraph(*, rel_id: str, doc_pr_id: int, name: str, cx: int, cy: int) -> str:
    safe_name = escape(_clean_xml(name))
    return f"""
<w:p>
  <w:r>
    <w:drawing>
      <wp:inline distT="0" distB="0" distL="0" distR="0">
        <wp:extent cx="{cx}" cy="{cy}"/>
        <wp:docPr id="{doc_pr_id}" name="{safe_name}"/>
        <a:graphic>
          <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
            <pic:pic>
              <pic:nvPicPr>
                <pic:cNvPr id="{doc_pr_id}" name="{safe_name}"/>
                <pic:cNvPicPr/>
              </pic:nvPicPr>
              <pic:blipFill>
                <a:blip r:embed="{rel_id}"/>
                <a:stretch><a:fillRect/></a:stretch>
              </pic:blipFill>
              <pic:spPr>
                <a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
              </pic:spPr>
            </pic:pic>
          </a:graphicData>
        </a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
</w:p>
"""


def _paragraph(text: str, *, style: Optional[str] = None, bold: bool = False) -> str:
    p_pr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    r_pr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    lines = _clean_xml(text).splitlines() or [""]
    runs = []
    for idx, line in enumerate(lines):
        br = "<w:br/>" if idx > 0 else ""
        escaped = escape(line)
        runs.append(f'{br}<w:t xml:space="preserve">{escaped}</w:t>')
    return f"<w:p>{p_pr}<w:r>{r_pr}{''.join(runs)}</w:r></w:p>"


def _single_xml_box(inner_xml: str, *, fill: str = "F8FAFC", border_color: str = "CBD5E1") -> str:
    return f"""
<w:tbl>
  <w:tblPr>
    <w:tblW w:w="5000" w:type="pct"/>
    <w:tblBorders>
      <w:top w:val="single" w:sz="6" w:space="0" w:color="{border_color}"/>
      <w:left w:val="single" w:sz="14" w:space="0" w:color="{border_color}"/>
      <w:bottom w:val="single" w:sz="6" w:space="0" w:color="{border_color}"/>
      <w:right w:val="single" w:sz="6" w:space="0" w:color="{border_color}"/>
    </w:tblBorders>
  </w:tblPr>
  <w:tr>
    <w:tc>
      <w:tcPr><w:tcW w:w="5000" w:type="pct"/><w:shd w:val="clear" w:color="auto" w:fill="{fill}"/></w:tcPr>
      {inner_xml}
    </w:tc>
  </w:tr>
</w:tbl>
"""


def _single_box_table(
    text: str,
    *,
    fill: str = "F8FAFC",
    border_color: str = "CBD5E1",
    bold_first: bool = False,
) -> str:
    lines = _clean_xml(text).splitlines() or [""]
    if bold_first and len(lines) > 1:
        p_xml = _paragraph(lines[0], bold=True) + "".join(_paragraph(ln) for ln in lines[1:])
    else:
        p_xml = _paragraph(text, bold=bold_first)
    return _single_xml_box(p_xml, fill=fill, border_color=border_color)


def _cell(
    text: str,
    *,
    width_pct: int = 1250,
    fill: Optional[str] = None,
    bold: bool = False,
) -> str:
    shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
    return f'<w:tc><w:tcPr><w:tcW w:w="{width_pct}" w:type="pct"/>{shd}</w:tcPr>{_paragraph(str(text), bold=bold)}</w:tc>'


def _wrap_table(row_xml: list[str]) -> str:
    return f"""
<w:tbl>
  <w:tblPr>
    <w:tblW w:w="5000" w:type="pct"/>
    <w:tblBorders>
      <w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
      <w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
      <w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
      <w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
      <w:insideH w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
      <w:insideV w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
    </w:tblBorders>
  </w:tblPr>
  {''.join(row_xml)}
</w:tbl>
"""


def _question_two_col_table(
    *,
    score_header: str,
    header_fill: str,
    left_col_title: str,
    right_col_title: str,
    scanned_text: str,
    explanation_text: str,
) -> str:
    top_row = (
        f"<w:tr><w:tc><w:tcPr><w:tcW w:w=\"5000\" w:type=\"pct\"/><w:gridSpan w:val=\"2\"/>"
        f"<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"{header_fill}\"/></w:tcPr>"
        f"{_paragraph(score_header, bold=True)}</w:tc></w:tr>"
    )
    sub_hdr_row = (
        f"<w:tr>"
        f"{_cell(left_col_title, width_pct=2300, fill='F1F5F9', bold=True)}"
        f"{_cell(right_col_title, width_pct=2700, fill='F1F5F9', bold=True)}"
        f"</w:tr>"
    )
    body_row = (
        f"<w:tr>"
        f"{_cell(scanned_text, width_pct=2300, fill='F8FAFC')}"
        f"{_cell(explanation_text, width_pct=2700)}"
        f"</w:tr>"
    )
    return _wrap_table([top_row, sub_hdr_row, body_row]) + _paragraph("")


def _summary_grid_table(rows: list[list[str]]) -> str:
    row_xml = []
    for row in rows:
        cells = [
            _cell(row[0], width_pct=1100, fill="F1F5F9", bold=True),
            _cell(row[1], width_pct=1400),
            _cell(row[2], width_pct=1100, fill="F1F5F9", bold=True),
            _cell(row[3], width_pct=1400),
        ]
        row_xml.append(f"<w:tr>{''.join(cells)}</w:tr>")
    return _wrap_table(row_xml)


def _chart_table(rows: list[Any]) -> str:
    row_xml = []
    for idx, row in enumerate(rows):
        if idx == 0:
            cells = [
                _cell(row[0], width_pct=700, fill="E2E8F0", bold=True),
                _cell(row[1], width_pct=850, fill="E2E8F0", bold=True),
                _cell(row[2], width_pct=1450, fill="E2E8F0", bold=True),
                _cell(row[3], width_pct=2000, fill="E2E8F0", bold=True),
            ]
        else:
            q_label, m_label, bar, comment, shade = row
            cells = [
                _cell(q_label, width_pct=700, bold=True),
                _cell(m_label, width_pct=850, fill=shade, bold=True),
                _cell(bar, width_pct=1450),
                _cell(comment, width_pct=2000),
            ]
        row_xml.append(f"<w:tr>{''.join(cells)}</w:tr>")
    return _wrap_table(row_xml)


def _table(rows: list[list[str]], *, col_pcts: tuple[int, ...] = (1666, 1666, 1668)) -> str:
    row_xml = []
    for idx, row in enumerate(rows):
        is_header = idx == 0
        cells = [
            _cell(
                value,
                width_pct=col_pcts[col_i] if col_i < len(col_pcts) else 1250,
                fill="E2E8F0" if is_header else None,
                bold=is_header,
            )
            for col_i, value in enumerate(row)
        ]
        row_xml.append(f"<w:tr>{''.join(cells)}</w:tr>")
    return _wrap_table(row_xml)


def _content_types_xml(*, has_png: bool = False) -> str:
    png_default = '  <Default Extension="png" ContentType="image/png"/>\n' if has_png else ""
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
{png_default}  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""


def _root_rels_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""


def _document_rels_xml(media_files: list[tuple[str, str, bytes]]) -> str:
    rels = [
        '  <Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    for rel_id, zip_target, _data in media_files:
        rel_target = zip_target[len("word/") :] if zip_target.startswith("word/") else zip_target
        rels.append(
            f'  <Relationship Id="{rel_id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="{escape(rel_target)}"/>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        + "\n".join(rels)
        + "\n</Relationships>\n"
    )


def _styles_xml() -> str:
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{WORD_NS}">
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/>
    <w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:rPr><w:b/><w:color w:val="1E3A8A"/><w:sz w:val="24"/></w:rPr>
  </w:style>
</w:styles>
"""


def build_docx_report(
    result: Any,
    *,
    student_name: str = "Student",
    paper_title: str = "Assessment",
    report_language: str = "auto",
) -> bytes:
    """
    Build a Landscape Word (.docx) report with side-by-side Workbench layout:
    - First section: Highlighted student paper images (or highlighted scanned answers) on the LEFT + aligned explanations on the RIGHT.
    - Final section: Scorecard, Topic & Mark-Type diagnostics, Lost-Mark Recovery Plan, Final Feedback, Teacher Report, and Overall Confidence Canton.
    """
    if hasattr(result, "model_dump"):
        result = result.model_dump()
    breakdown: list[dict[str, Any]] = list(result.get("breakdown") or [])
    script_pages: list[dict[str, Any]] = list(result.get("scriptPages") or [])
    total_f = _resolve_total_awarded(result, breakdown)
    max_f = max(0.0, _float_val(result.get("maxMarks")))
    pct = (total_f / max_f * 100.0) if max_f > 0 else 0.0
    band = grade_band_for_percentage(pct)
    feedback = _clean_xml(result.get("overallFeedback") or "No feedback provided.")
    engine = _clean_xml(result.get("engine") or "GradeForge")
    display_warnings = _filter_display_warnings(result.get("warnings") or [])
    audit = result.get("audit") if isinstance(result.get("audit"), dict) else {}
    report_writer = _clean_xml(audit.get("reportWriter") or "marker-engine-template")
    language = _report_language(result, report_language)
    labels = _labels(language)
    report_narrative = _sanitize_narrative_for_export(str(result.get("reportNarrative") or ""), result, language=language)
    student_summary = _clean_xml(result.get("studentSummary") or _ensure_student_summary(result, language=language))

    diag = _compute_diagnostic_metrics(breakdown, language=language)
    conf_info = _resolve_confidence_canton(result, language=language)
    conf_pct = round(float(conf_info["overallConfidence"]) * 100)
    conf_bar = _unicode_bar(float(conf_info["overallConfidence"]), width=12)
    needs_rev = bool(conf_info["definitelyNeedsHumanRevision"])
    rev_warns: list[str] = [_clean_xml(w) for w in conf_info["humanRevisionWarnings"]]
    conf_status_text = labels["rev_required_badge"] if needs_rev else labels["rev_verified_badge"]

    resolved_images: dict[int, Image.Image] = {}
    for idx_p, pg in enumerate(script_pages):
        p_no = int(pg.get("pageNumber") or (idx_p + 1))
        im = _resolve_script_page_image(pg)
        if im is not None:
            resolved_images[p_no] = im

    media_files: list[tuple[str, str, bytes]] = []
    side_by_side_xml: list[str] = []

    def _format_row_card_xml(row: dict[str, Any], *, include_scanned_text: bool) -> str:
        q_num = str(row.get("questionNumber", ""))
        m_val = _float_val(row.get("marks"))
        max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
        q_conf_pct = round(max(0.05, min(0.99, _float_val(row.get("confidence"), 0.88))) * 100)
        q_flagged = bool(row.get("reviewFlag", False)) or q_conf_pct < 76
        st_col = _status_color_for_row(row)
        pal = _palette_for_status(st_col)
        score_header = (
            f"Q{q_num} — {labels['score_prefix']}: {_num(m_val)} / {_num(max_q)}   "
            f"({labels['confidence_short']}: {q_conf_pct}%"
            f"{' · ⚠ ' + labels['rev_required_badge'] if q_flagged else ''})"
        )
        explain_lines = _format_clean_explanation_lines(row, language=language)
        if q_flagged:
            q_reasons = "; ".join(_clean_xml(str(x)) for x in (row.get("reviewReasons") or []) if str(x).strip()) or labels["rev_required_badge"]
            explain_lines.insert(0, f"⚠ {labels['rev_required_badge']}: {q_reasons}")
        parts_p = [_paragraph(score_header, bold=True)]
        if include_scanned_text:
            scanned_ans = _clean_xml(extract_row_scanned_answer(row) or "") or labels["blank_scanned"]
            parts_p.append(_paragraph(f"{labels['scanned_col']} {scanned_ans}"))
        parts_p.append(_paragraph(labels["explanations_col"], bold=True))
        parts_p.extend(_paragraph(ln) for ln in explain_lines)
        return _single_xml_box("".join(parts_p), fill=pal["docx_fill"], border_color=pal["docx_border"])

    if resolved_images and script_pages:
        by_page, unassigned, cover_pnums = _group_questions_by_script_page(script_pages, breakdown)
        if unassigned:
            first_active = next(
                (int(pg.get("pageNumber") or 1) for pg in script_pages if int(pg.get("pageNumber") or 1) not in cover_pnums),
                int(script_pages[0].get("pageNumber") or 1),
            )
            by_page.setdefault(first_active, []).extend(unassigned)

        hdr_row = (
            f"<w:tr>"
            f"{_cell(labels['scanned_col'], width_pct=2400, fill='E2E8F0', bold=True)}"
            f"{_cell(labels['explanations_col'], width_pct=2600, fill='E2E8F0', bold=True)}"
            f"</w:tr>"
        )
        table_rows = [hdr_row]
        for idx_p, pg in enumerate(script_pages):
            p_no = int(pg.get("pageNumber") or (idx_p + 1))
            is_cov = p_no in cover_pnums
            page_rows = [] if is_cov else by_page.get(p_no, [])
            base_im = resolved_images.pop(p_no, None)
            fname_short = str(pg.get("fileName") or "Script")
            if base_im is not None:
                ann_png, iw, ih, _anchors = _render_annotated_page_image(
                    base_im,
                    page_num=p_no,
                    assigned_rows=page_rows,
                    all_breakdown=breakdown,
                    is_cover_page=is_cov,
                )
                rel_id = f"rIdImg{len(media_files) + 1}"
                media_name = f"media/script_page_{p_no}.png"
                media_files.append((rel_id, f"word/{media_name}", ann_png))
                max_cx = 4050000
                max_cy = 5550000
                sc = min(max_cx / float(max(1, iw)), max_cy / float(max(1, ih)))
                cx, cy = max(91440, round(iw * sc)), max(91440, round(ih * sc))
                left_inner = _paragraph(f"{fname_short} · P{p_no}", bold=True) + _docx_inline_image_paragraph(
                    rel_id=rel_id,
                    doc_pr_id=len(media_files),
                    name=f"Page_{p_no}",
                    cx=cx,
                    cy=cy,
                )
            else:
                left_inner = _paragraph(f"{fname_short} · P{p_no}", bold=True)

            if page_rows:
                right_inner = _paragraph("").join(
                    _format_row_card_xml(r, include_scanned_text=True) for r in page_rows
                )
            else:
                empty_note = labels["cover_excluded_note"] if is_cov else labels["blank_page_note"]
                right_inner = _paragraph(f"✓ {fname_short} · P{p_no}: {empty_note}")

            table_rows.append(
                f"<w:tr>"
                f"<w:tc><w:tcPr><w:tcW w:w=\"2400\" w:type=\"pct\"/><w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"F8FAFC\"/></w:tcPr>{left_inner}</w:tc>"
                f"<w:tc><w:tcPr><w:tcW w:w=\"2600\" w:type=\"pct\"/></w:tcPr>{right_inner}</w:tc>"
                f"</w:tr>"
            )
        side_by_side_xml.append(_wrap_table(table_rows))
    else:
        for row in breakdown:
            q_num = str(row.get("questionNumber", ""))
            m_val = _float_val(row.get("marks"))
            max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
            q_conf_pct = round(max(0.05, min(0.99, _float_val(row.get("confidence"), 0.88))) * 100)
            q_flagged = bool(row.get("reviewFlag", False)) or q_conf_pct < 76
            st_col = _status_color_for_row(row)
            pal = _palette_for_status(st_col)

            scanned_ans = _clean_xml(extract_row_scanned_answer(row) or "") or labels["blank_scanned"]
            explain_lines = _format_clean_explanation_lines(row, language=language)
            if q_flagged:
                q_reasons = "; ".join(_clean_xml(str(x)) for x in (row.get("reviewReasons") or []) if str(x).strip()) or labels["rev_required_badge"]
                explain_lines.insert(0, f"⚠ {labels['rev_required_badge']}: {q_reasons}")

            score_header = (
                f"Q{q_num} — {labels['score_prefix']}: {_num(m_val)} / {_num(max_q)}   "
                f"({labels['confidence_short']}: {q_conf_pct}%"
                f"{' · ⚠ ' + labels['rev_required_badge'] if q_flagged else ''})"
            )
            side_by_side_xml.append(
                _question_two_col_table(
                    score_header=score_header,
                    header_fill=pal["docx_fill"],
                    left_col_title=labels["scanned_col"],
                    right_col_title=labels["explanations_col"],
                    scanned_text=scanned_ans,
                    explanation_text="\n".join(explain_lines),
                )
            )

    chart_rows: list[Any] = [[labels["question"], labels["marks"], labels["chart"], labels["student_comment"]]]
    for row in breakdown:
        q_num = str(row.get("questionNumber", ""))
        m_val = _float_val(row.get("marks"))
        max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
        ratio = max(0.0, min(1.0, m_val / max_q))
        q_conf_pct = round(max(0.05, min(0.99, _float_val(row.get("confidence"), 0.88))) * 100)
        bar = _unicode_bar(ratio, width=10) + f" {round(ratio * 100)}% ({labels['confidence_short']}: {q_conf_pct}%)"
        s_comment = _clean_xml(str(row.get("studentComment") or _row_student_comment(row, language)))
        pal = _palette_for_status(_status_color_for_row(row))
        chart_rows.append((f"Q{q_num}", f"{_num(m_val)} / {_num(max_q)}", bar, s_comment, pal["docx_fill"]))

    summary_rows = [
        [labels["student"], student_name, labels["paper"], paper_title],
        [labels["score"], f"{_num(total_f)} / {_num(max_f)} ({pct:.1f}%)", labels["grade_band"], band],
        [labels["confidence_label"], f"{conf_bar} {conf_pct}%", labels["revision_status"], conf_status_text],
        [labels["engine"], str(engine), labels["writer"], str(report_writer)],
    ]

    topic_summary_xml: list[str] = []
    if len(diag["parentTopics"]) >= 2:
        tp_line = "  ·  ".join(
            f"{tp['question']}: {_num(tp['earned'])}/{_num(tp['max'])} ({round(tp['earned'] / max(0.5, tp['max']) * 100)}%)"
            for tp in diag["parentTopics"][:14]
        )
        tp_hdr = "大题/模块得分汇总: " if language == "zh" else "Main-Question Mastery: "
        topic_summary_xml.append(_single_box_table(tp_hdr + tp_line, fill="F8FAFC", border_color="94A3B8", bold_first=False))

    recovery_xml: list[str] = [_paragraph(labels["recovery_heading"], style="Heading1")]
    if diag["lostTargets"]:
        rec_rows = [
            [labels["question"], labels["marks_lost"], labels["recovery_action"]],
            *[
                [f"Q{t['questionNumber']}", f"-{_num(t['lost'])} ({_num(t['marks'])}/{_num(t['maxMarks'])})", t["detail"]]
                for t in diag["lostTargets"][:10]
            ],
        ]
        recovery_xml.append(_table(rec_rows, col_pcts=(750, 950, 3300)))
    else:
        recovery_xml.append(_single_box_table(f"✓ {labels['full_marks_congrats']}", fill="ECFDF5", border_color="16A34A", bold_first=True))

    canton_parts: list[str] = [_paragraph(labels["confidence_canton_heading"], style="Heading1")]
    if needs_rev:
        canton_lines = [f"⚠ {labels['rev_required_banner']} ({conf_pct}%)", *[f"• {rw}" for rw in rev_warns]]
        canton_parts.append(
            _single_box_table("\n".join(canton_lines), fill="FEF2F2", border_color="DC2626", bold_first=True)
        )
    else:
        canton_parts.append(
            _single_box_table(
                f"✓ {labels['rev_verified_banner']} ({conf_pct}%)",
                fill="ECFDF5",
                border_color="16A34A",
                bold_first=True,
            )
        )

    body_parts = [
        _paragraph(
            f"{labels['title']} — {paper_title} ({student_name} · {_num(total_f)}/{_num(max_f)} · {pct:.1f}% · {band})",
            style="Title",
        ),
        _paragraph(labels["breakdown"], style="Heading1"),
        *(side_by_side_xml or [_paragraph(labels["no_breakdown"])]),
        _page_break_paragraph(),
        _paragraph(labels["final_review_heading"], style="Heading1"),
        _summary_grid_table(summary_rows),
        *topic_summary_xml,
        _paragraph(labels["chart_heading"], style="Heading1"),
        _chart_table(chart_rows),
        *recovery_xml,
        _paragraph(labels["feedback"], style="Heading1"),
        *[_paragraph(line) for line in str(feedback).splitlines() if line.strip()],
        _paragraph(labels["student_section"], style="Heading1"),
        *[_paragraph(line) for line in str(student_summary).splitlines() if line.strip()],
    ]

    if report_narrative:
        body_parts.append(_paragraph(labels["teacher_report"], style="Heading1"))
        body_parts.extend(_paragraph(line) for line in str(report_narrative).splitlines() if line.strip())

    if display_warnings:
        body_parts.append(_paragraph(labels["warnings"], style="Heading1"))
        body_parts.extend(_paragraph(f"• {warning}") for warning in display_warnings)

    body_parts.extend(canton_parts)

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{WORD_NS}" xmlns:r="{REL_NS}" xmlns:wp="{WP_NS}" xmlns:a="{A_NS}" xmlns:pic="{PIC_NS}">
  <w:body>
    {''.join(body_parts)}
    <w:sectPr>
      <w:pgSz w:w="15840" w:h="12240" w:orient="landscape"/>
      <w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720"/>
    </w:sectPr>
  </w:body>
</w:document>
"""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as docx:
        docx.writestr("[Content_Types].xml", _content_types_xml(has_png=bool(media_files)))
        docx.writestr("_rels/.rels", _root_rels_xml())
        docx.writestr("word/_rels/document.xml.rels", _document_rels_xml(media_files))
        docx.writestr("word/document.xml", document_xml)
        docx.writestr("word/styles.xml", _styles_xml())
        for _rid, zip_target, png_data in media_files:
            # Skip redundant second zlib pass over already-compressed PNG payloads.
            docx.writestr(zip_target, png_data, compress_type=zipfile.ZIP_STORED)
    return buffer.getvalue()
