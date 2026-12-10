# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: GPL-3.0-or-later

"""HTML card, summary synthesis, and standalone printable HTML report builder."""

from __future__ import annotations

import base64
from html import escape
from typing import Any, Optional

from PIL import Image

from .precision import extract_row_scanned_answer
from .reports_common import (
    _clean_xml,
    _compute_diagnostic_metrics,
    _effective_review_state,
    _ensure_student_summary,
    _filter_display_warnings,
    _float_val,
    _group_questions_by_script_page,
    _is_benign_unit_check,
    _is_routine_moderator_confirmation,
    _labels,
    _num,
    _palette_for_status,
    _render_annotated_page_image,
    _report_language,
    _resolve_confidence_canton,
    _resolve_script_page_image,
    _row_student_comment,
    _row_verification_badges,
    _sanitize_narrative_for_export,
    _status_color_for_row,
    _truncate_clean,
    _unicode_bar,
)
from .utils import grade_band_for_percentage


def _build_right_explanation_card_html(
    row: dict[str, Any],
    *,
    labels: dict[str, str],
    language: str,
    include_scanned_excerpt: bool = True,
    compact_for_pdf: bool = False,
    density: str = "normal",
    part_continuation_label: str = "",
    ledger_slice: Optional[list[dict[str, Any]]] = None,
    include_prose: bool = True,
) -> str:
    """Render a Workbench-style right-pane marking explanation card for a single question/sub-question."""
    q_num = escape(_clean_xml(str(row.get("questionNumber", ""))))
    part_sfx = f" {escape(part_continuation_label)}" if part_continuation_label else ""
    m_val = _float_val(row.get("marks"))
    max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
    q_conf_val = max(0.05, min(0.99, _float_val(row.get("confidence"), 0.88)))
    q_conf_pct = round(q_conf_val * 100)
    q_flagged, q_reasons = _effective_review_state(row)
    st_col = _status_color_for_row(row)
    pal = _palette_for_status(st_col)

    is_snug = compact_for_pdf and density == "snug"
    is_dense = compact_for_pdf and density == "dense"
    hdr_font = "7.8pt" if is_dense else ("8.2pt" if is_snug else "8.6pt")
    hdr_pad = "2.0pt 5pt" if is_dense else ("2.4pt 5.5pt" if is_snug else "3.2pt 6pt")
    body_pad = "2.2pt 5pt" if is_dense else ("2.8pt 5.5pt" if is_snug else "3.8pt 6pt")
    row_pad = "1.1pt 3.5pt" if is_dense else ("1.4pt 4pt" if is_snug else "2pt 4.5pt")
    row_gap = "1.1pt" if is_dense else ("1.4pt" if is_snug else "2pt")
    row_font = "7.0pt" if is_dense else ("7.35pt" if is_snug else "7.7pt")
    sub_font = "6.7pt" if is_dense else ("7.0pt" if is_snug else "7.2pt")
    prose_font = "7.2pt" if is_dense else ("7.5pt" if is_snug else "7.8pt")

    req_limit = 115 if is_dense else (140 if is_snug else 170)
    quote_limit = 72 if is_dense else (90 if is_snug else 120)
    rat_limit_unmet = 95 if is_dense else (115 if is_snug else 150)
    rat_limit_ok = 68 if is_dense else (92 if is_snug else 135)

    active_ledger = ledger_slice if ledger_slice is not None else list(row.get("pointLedger") or [])[:12]
    code_pills: list[str] = []
    ledger_cards_html: list[str] = []
    has_highlight_boxes = bool(row.get("creditHighlights"))
    for pt in active_ledger:
        if not isinstance(pt, dict):
            continue
        st = str(pt.get("status") or "")
        is_ok = st in {"awarded", "ecf_awarded"}
        is_part = st == "partial"
        sym = "✓" if is_ok else ("~" if is_part else "✗")
        p_col = "#059669" if is_ok else ("#d97706" if is_part else "#dc2626")
        p_bg = "#ecfdf5" if is_ok else ("#fffbeb" if is_part else "#fef2f2")
        p_row_bg = "#f8fafc" if not is_ok and not is_part else ("#f0fdf4" if is_ok else "#fffbeb")
        code_raw = str(pt.get("markCode") or pt.get("pointId") or "P").strip()
        code_pills.append(
            f"<span style='background-color:{p_bg};color:{p_col};border:0.5pt solid {p_col};"
            f"padding:0.8pt 3.8pt;font-size:7.2pt;font-weight:bold;margin-right:2.5pt;'>"
            f"{sym} {escape(_clean_xml(code_raw))}</span>"
        )
        code_lbl = f"[{escape(_clean_xml(str(pt.get('markCode'))))}] " if pt.get("markCode") else ""
        req_lbl = escape(_truncate_clean(_clean_xml(str(pt.get("requirement", ""))), req_limit))
        quote_raw = _clean_xml(str(pt.get("verbatimQuote") or ""))
        quote_sub = ""
        if quote_raw and (is_ok or is_part or not compact_for_pdf):
            q_disp = _truncate_clean(quote_raw, quote_limit)
            hl_tag = (
                f" · <u>{'原卷已高亮' if language == 'zh' else 'Highlighted on script'}</u>"
                if (is_ok or is_part) and (pt.get("highlightBoxes") or has_highlight_boxes)
                else ""
            )
            quote_sub = (
                f"<div style='color:#475569;font-size:{sub_font};margin-top:0.8pt;'>"
                f"“{escape(q_disp)}”{hl_tag}</div>"
            )
        elif quote_raw and not is_ok:
            q_disp = _truncate_clean(quote_raw, quote_limit)
            quote_sub = (
                f"<div style='color:#7f1d1d;font-size:{sub_font};margin-top:0.8pt;'>"
                f"“{escape(q_disp)}”</div>"
            )
        rat_raw = _clean_xml(str(pt.get("rationale") or ""))
        rat_sub = ""
        if rat_raw:
            show_rat = (not is_ok) or (not is_dense)
            if show_rat:
                r_lim = rat_limit_unmet if not is_ok else rat_limit_ok
                rat_disp = _truncate_clean(rat_raw, r_lim)
                rat_col = "#7f1d1d" if (not is_ok and not is_part) else "#334155"
                rat_sub = f"<div style='color:{rat_col};font-size:{sub_font};margin-top:0.8pt;'>{escape(rat_disp)}</div>"
        ledger_cards_html.append(
            f"<div style='background-color:{p_row_bg};border-left:2pt solid {p_col};"
            f"padding:{row_pad};margin-bottom:{row_gap};font-size:{row_font};color:#0f172a;'>"
            f"<span style='color:{p_col};font-weight:bold;'>{sym} {escape(_clean_xml(str(pt.get('pointId', 'P'))))} "
            f"({_num(pt.get('awardedMarks'))}/{_num(pt.get('maxMarks'))}):</span> "
            f"<b>{code_lbl}</b>{req_lbl}{quote_sub}{rat_sub}</div>"
        )

    warn_html = ""
    if q_flagged:
        if q_conf_pct < 76 and not any("confidence" in x.lower() or "置信度" in x for x in q_reasons):
            q_reasons.append(f"{labels['confidence_short']} {q_conf_pct}%")
        r_suf = f": {escape('; '.join(q_reasons[:2]))}" if q_reasons else ""
        warn_html = (
            f"<div style='background-color:#fef2f2;color:#b91c1c;border:0.5pt solid #fca5a5;"
            f"padding:1.6pt 4.5pt;font-size:{sub_font};font-weight:bold;margin-bottom:2pt;'>"
            f"⚠ {escape(labels['rev_required_badge'])}{r_suf}</div>"
        )

    prose_parts: list[str] = []
    if include_prose:
        reasoning_raw = _clean_xml(str(row.get("reasoning") or ""))
        s_comment_raw = _clean_xml(str(row.get("studentComment") or _row_student_comment(row, language)))
        reason_limit = 210 if is_dense else (280 if is_snug else 380)
        sc_limit = 140 if is_dense else (185 if is_snug else 240)
        reasoning_disp = _truncate_clean(reasoning_raw, reason_limit) if compact_for_pdf else reasoning_raw

        if reasoning_disp:
            prose_parts.append(f"<div style='color:#0f172a;margin-top:1.5pt;font-size:{prose_font};'>{escape(reasoning_disp)}</div>")
        if s_comment_raw and s_comment_raw != reasoning_raw and s_comment_raw.lower() not in reasoning_raw.lower():
            sc_disp = _truncate_clean(s_comment_raw, sc_limit) if compact_for_pdf else s_comment_raw
            prose_parts.append(f"<div style='color:#334155;margin-top:1.2pt;font-size:{row_font};'>{escape(sc_disp)}</div>")

        miss_raw = [
            _truncate_clean(_clean_xml(str(x)), 95 if compact_for_pdf else 140)
            for x in (row.get("missingPoints") or [])[:3]
            if str(x).strip()
        ]
        if miss_raw and m_val < max_q:
            miss = "; ".join(escape(x) for x in miss_raw[:2])
            miss_prefix = "缺失采分点:" if language == "zh" else "Missing for full marks:"
            prose_parts.append(f"<div style='color:#b45309;margin-top:1.5pt;font-size:{sub_font};'><b>{miss_prefix}</b> {miss}</div>")
        if row.get("ecfApplied"):
            ecf_note = escape(_truncate_clean(_clean_xml(str(row.get("ecfNote") or "Error Carried Forward credit applied.")), 160))
            prose_parts.append(f"<div style='color:#0369a1;margin-top:1.2pt;font-size:{sub_font};'><b>ECF:</b> {ecf_note}</div>")
        if row.get("moderatorNote") and not (compact_for_pdf and _is_routine_moderator_confirmation(row.get("moderatorNote"))):
            mod_disp = _truncate_clean(_clean_xml(str(row.get("moderatorNote"))), 160 if compact_for_pdf else 260)
            prose_parts.append(
                f"<div style='color:#1d4ed8;margin-top:1.2pt;font-size:{sub_font};'><b>Moderator:</b> {escape(mod_disp)}</div>"
            )
        if row.get("unitAndSigFigCheck") and not _is_benign_unit_check(row.get("unitAndSigFigCheck")):
            prose_parts.append(
                f"<div style='margin-top:1.2pt;font-size:{sub_font};'><b>Units:</b> {escape(_clean_xml(str(row.get('unitAndSigFigCheck'))))}</div>"
            )

    scanned_excerpt_html = ""
    if include_scanned_excerpt:
        raw_scanned = _clean_xml(extract_row_scanned_answer(row) or "")
        if raw_scanned:
            excerpt = " / ".join(ln.strip() for ln in raw_scanned.splitlines() if ln.strip())
            if compact_for_pdf:
                excerpt = _truncate_clean(excerpt, 115)
            scanned_excerpt_html = (
                f"<div style='background-color:#f8fafc;border-left:1.5pt solid #94a3b8;padding:1.5pt 4pt;"
                f"margin-bottom:2pt;font-size:{sub_font};color:#334155;'>"
                f"<b>{escape(labels['scanned_col'])}</b> "
                f"<span style='color:#0f172a;'>{escape(excerpt)}</span></div>"
            )
        else:
            scanned_excerpt_html = (
                f"<div style='background-color:#f8fafc;border-left:1.5pt solid #cbd5e1;padding:1.5pt 4pt;"
                f"margin-bottom:2pt;font-size:{sub_font};color:#64748b;font-style:italic;'>"
                f"<b>{escape(labels['scanned_col'])}</b> {escape(labels['blank_scanned'])}</div>"
            )

    flag_hdr = (
        f" &nbsp;|&nbsp; <span style='color:#b91c1c;'>⚠ {escape(labels['rev_required_badge'])}</span>"
        if q_flagged
        else ""
    )
    v_badges = _row_verification_badges(row)
    v_badges_html = ""
    if v_badges:
        pills_b = []
        for b in v_badges:
            b_bg, b_col, b_bdr = (
                ("#ecfdf5", "#047857", "#6ee7b7") if "SymPy" in b else ("#eef2ff", "#3730a3", "#a5b4fc")
            )
            pills_b.append(
                f"<span style='background-color:{b_bg};color:{b_col};border:0.5pt solid {b_bdr};"
                f"padding:0.7pt 3.5pt;font-size:6.8pt;font-weight:bold;margin-left:3pt;'>{escape(b)}</span>"
            )
        v_badges_html = "".join(pills_b)
    show_pills_row = bool(code_pills) and ((not compact_for_pdf) or density == "normal" or not ledger_cards_html)
    pills_row = f"<div style='margin:1pt 0 2pt 0;'>{' '.join(code_pills)}</div>" if show_pills_row else ""
    prose_hdr = (
        f"<div style='font-size:{sub_font};font-weight:bold;color:#475569;margin-top:1.5pt;'>{escape(labels['explanations_col'])}</div>"
        if prose_parts
        else ""
    )

    return f"""
    <table style="width:100%;border-collapse:collapse;margin:0;border:0.9pt solid {pal['hex_border']};">
      <tr>
        <td style="background-color:{pal['hex_bg']};border-bottom:0.6pt solid {pal['hex_border']};border-left:3pt solid {pal['hex_border']};padding:{hdr_pad};font-weight:bold;font-size:{hdr_font};color:{pal['hex_text']};">
          Q{q_num}{part_sfx} &nbsp;—&nbsp; {escape(labels['score_prefix'])}: {_num(m_val)} / {_num(max_q)}
          &nbsp;|&nbsp; <span style="font-size:{sub_font};color:#475569;">{escape(labels['confidence_short'])}: {q_conf_pct}%</span>{flag_hdr}{v_badges_html}
        </td>
      </tr>
      <tr>
        <td style="background-color:#ffffff;border-left:3pt solid {pal['hex_border']};padding:{body_pad};">
          {warn_html}
          {scanned_excerpt_html}
          {pills_row}
          {''.join(ledger_cards_html)}
          {prose_hdr}
          {''.join(prose_parts)}
        </td>
      </tr>
    </table>
    """


def _build_left_text_highlight_box_html(
    row: dict[str, Any],
    *,
    labels: dict[str, str],
) -> str:
    """Styled left-pane highlighted student paper box used when no raster script image file is available."""
    q_num = escape(_clean_xml(str(row.get("questionNumber", ""))))
    m_val = _float_val(row.get("marks"))
    max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
    st_col = _status_color_for_row(row)
    pal = _palette_for_status(st_col)
    raw_scanned = _clean_xml(extract_row_scanned_answer(row) or "")
    if raw_scanned:
        lines_html = "<br/>".join(escape(ln) for ln in raw_scanned.splitlines()[:10] if ln.strip())
        body = f"<span style='font-family:monospace;font-size:7.9pt;color:#0f172a;'>{lines_html}</span>"
    else:
        body = f"<span style='font-size:7.9pt;color:#64748b;font-style:italic;'>{escape(labels['blank_scanned'])}</span>"

    earned_stamps = [
        f"<span style='background-color:#059669;color:#ffffff;padding:0.8pt 3.5pt;font-size:7pt;font-weight:bold;'>"
        f"✓ {escape(_clean_xml(str(pt.get('markCode') or pt.get('pointId'))))}</span>"
        for pt in (row.get("pointLedger") or [])
        if isinstance(pt, dict) and str(pt.get("status") or "") in {"awarded", "ecf_awarded"}
    ]
    stamps_div = f"<div style='margin-top:3pt;'>{' &nbsp; '.join(earned_stamps)}</div>" if earned_stamps else ""

    return f"""
    <table style="width:100%;border-collapse:collapse;margin:0;border:0.9pt solid {pal['hex_border']};background-color:{pal['hex_bg']};">
      <tr>
        <td style="padding:3.5pt 6pt;border-left:3.5pt solid {pal['hex_border']};">
          <div style="font-size:7.8pt;font-weight:bold;color:{pal['hex_text']};margin-bottom:2pt;">
            Q{q_num} · {_num(m_val)}/{_num(max_q)} &nbsp;<span style="font-weight:normal;color:#64748b;">({escape(labels['scanned_col'])})</span>
          </div>
          {body}
          {stamps_div}
        </td>
      </tr>
    </table>
    """


def _build_end_summary_blocks(
    result: dict[str, Any],
    *,
    student_name: str,
    paper_title: str,
    language: str,
    labels: dict[str, str],
    chart_chunk_size: int = 10,
) -> list[str]:
    """Build discrete, self-contained HTML blocks for the End-of-Report Synthesis."""
    breakdown = list(result.get("breakdown") or [])
    total_f = _float_val(result.get("totalAwarded"))
    max_f = max(0.0, _float_val(result.get("maxMarks")))
    pct = (total_f / max_f * 100.0) if max_f > 0 else 0.0
    band = grade_band_for_percentage(pct)
    subject_name = _clean_xml(str(result.get("subject") or (result.get("audit") or {}).get("subject") or "General"))
    feedback = _clean_xml(result.get("overallFeedback") or "No feedback provided.")
    engine = _clean_xml(result.get("engine") or "GradeForge")
    display_warnings = _filter_display_warnings(result.get("warnings") or [])
    report_narrative = _sanitize_narrative_for_export(str(result.get("reportNarrative") or ""), result, language=language)
    student_summary = _clean_xml(result.get("studentSummary") or _ensure_student_summary(result, language=language))

    diag = _compute_diagnostic_metrics(breakdown, language=language)
    conf_info = _resolve_confidence_canton(result, language=language)
    conf_val = float(conf_info["overallConfidence"])
    conf_pct = round(conf_val * 100)
    conf_level = str(conf_info.get("confidenceLevel") or ("high" if conf_val >= 0.85 else ("moderate" if conf_val >= 0.72 else "low")))
    conf_bar = _unicode_bar(conf_val, width=14)
    needs_rev = bool(conf_info["definitelyNeedsHumanRevision"])
    rev_warns: list[str] = [_clean_xml(w) for w in conf_info["humanRevisionWarnings"]]
    conf_color = "#059669" if conf_val >= 0.85 and not needs_rev else ("#d97706" if conf_val >= 0.70 else "#dc2626")

    blocks: list[str] = []

    diag_cells_html: list[str] = []
    if diag["hasMarkCodes"]:
        for lbl_key, earned_v, max_v in (
            (labels["method_marks"], diag["mEarned"], diag["mMax"]),
            (labels["accuracy_marks"], diag["aEarned"], diag["aMax"]),
            (labels["independent_marks"], diag["bEarned"], diag["bMax"]),
        ):
            if max_v > 0:
                p_v = round((earned_v / max_v) * 100)
                diag_cells_html.append(f"<td><b>{escape(lbl_key)}:</b> {_num(earned_v)} / {_num(max_v)} ({p_v}%)</td>")
    ecf_suffix = f" · {diag['ecfCount']} ECF" if diag["ecfCount"] else ""
    diag_cells_html.append(
        f"<td><b>{escape(labels['outcomes_label'])}:</b> "
        f"{diag['fullCount']} {escape(labels['full_short'])} · "
        f"{diag['partialCount']} {escape(labels['partial_short'])} · "
        f"{diag['zeroCount']} {escape(labels['zero_short'])}{ecf_suffix}</td>"
    )

    topic_pills_html = ""
    if len(diag["parentTopics"]) >= 2:
        pills: list[str] = []
        for tp in diag["parentTopics"][:14]:
            tp_ratio = tp["earned"] / max(0.5, tp["max"])
            tp_col = "green" if tp_ratio >= 0.75 else ("yellow" if tp["earned"] > 0 else "red")
            tp_pal = _palette_for_status(tp_col)
            pills.append(
                f"<span style='background-color:{tp_pal['hex_bg']};color:{tp_pal['hex_text']};"
                f"border:0.5pt solid {tp_pal['hex_border']};padding:1.5pt 5pt;margin-right:4pt;font-size:8pt;font-weight:bold;'>"
                f"{escape(tp['question'])}: {_num(tp['earned'])}/{_num(tp['max'])} ({round(tp_ratio * 100)}%)</span>"
            )
        topic_hdr = "大题/模块得分汇总:" if language == "zh" else "Main-Question Mastery:"
        topic_pills_html = (
            f"<div class='box' style='padding:4.5pt 7pt;margin-bottom:5pt;'>"
            f"<b style='font-size:8.2pt;color:#334155;'>{topic_hdr}</b> &nbsp; {''.join(pills)}</div>"
        )

    blocks.append(
        f"""
        <h1>{escape(labels['final_review_heading'])} — {escape(_clean_xml(paper_title))}</h1>
        <table>
          <tr>
            <td><b>{escape(labels['student'])}:</b> {escape(_clean_xml(student_name))}</td>
            <td><b>{escape(labels['paper'])}:</b> {escape(_clean_xml(paper_title))} ({escape(subject_name)})</td>
            <td><b>{escape(labels['score'])}:</b> {_num(total_f)} / {_num(max_f)} ({pct:.1f}%)</td>
            <td><b>{escape(labels['grade_band'])}:</b> {escape(band)} &nbsp;·&nbsp; <b>{escape(labels['confidence_short'])}:</b> {conf_pct}%</td>
          </tr>
        </table>
        <table><tr>{''.join(diag_cells_html)}</tr></table>
        {topic_pills_html}
        """
    )

    high_conf_q_count = 0
    mod_conf_q_count = 0
    flagged_q_count = 0
    bar_rows_html: list[str] = []
    for row in breakdown:
        q_num = escape(_clean_xml(str(row.get("questionNumber", ""))))
        m_val = _float_val(row.get("marks"))
        max_q = max(0.5, _float_val(row.get("maxQuestionMarks"), 1.0))
        q_conf_pct = round(max(0.05, min(0.99, _float_val(row.get("confidence"), 0.88))) * 100)
        is_flg, _q_reasons = _effective_review_state(row)
        if q_conf_pct >= 82 and not is_flg:
            high_conf_q_count += 1
        elif not is_flg:
            mod_conf_q_count += 1
        if is_flg:
            flagged_q_count += 1
        ratio = max(0.0, min(1.0, m_val / max_q))
        pct_q = round(ratio * 100)
        st_col = _status_color_for_row(row)
        pal = _palette_for_status(st_col)
        s_comment_raw = _clean_xml(str(row.get("studentComment") or _row_student_comment(row, language)))
        s_comment = escape(s_comment_raw[:135] + ("…" if len(s_comment_raw) > 137 else ""))
        bar_glyphs = _unicode_bar(ratio, width=10)
        conf_cell_col = "#b91c1c" if is_flg else ("#059669" if q_conf_pct >= 85 else "#475569")
        conf_badge = f"{'⚠ ' if is_flg else ''}{q_conf_pct}%"
        bar_rows_html.append(
            f"<tr>"
            f"<td style='width:10%;font-weight:bold;'>Q{q_num}</td>"
            f"<td style='width:13%;font-weight:bold;background-color:{pal['hex_bg']};color:{pal['hex_text']};'>{_num(m_val)} / {_num(max_q)}</td>"
            f"<td style='width:22%;font-size:8.1pt;'><span style='color:{pal['hex_border']};font-family:monospace;'>{bar_glyphs}</span> <b>{pct_q}%</b></td>"
            f"<td style='width:10%;font-size:8pt;font-weight:bold;color:{conf_cell_col};'>{conf_badge}</td>"
            f"<td style='width:45%;font-size:8.2pt;color:#1e293b;'>{s_comment}</td>"
            f"</tr>"
        )

    if not bar_rows_html:
        blocks.append(f"<h2>{escape(labels['chart_heading'])}</h2><div class='box'>{escape(labels['no_breakdown'])}</div>")
    else:
        total_q_chunks = (len(bar_rows_html) + chart_chunk_size - 1) // chart_chunk_size
        for c_idx in range(total_q_chunks):
            slice_rows = bar_rows_html[c_idx * chart_chunk_size : (c_idx + 1) * chart_chunk_size]
            cont_lbl = f" ({c_idx + 1}/{total_q_chunks})" if total_q_chunks > 1 else ""
            blocks.append(
                f"""
                <h2>{escape(labels['chart_heading'])}{cont_lbl}</h2>
                <table>
                  <thead>
                    <tr>
                      <th>{escape(labels['question'])}</th>
                      <th>{escape(labels['marks'])}</th>
                      <th>{escape(labels['chart'])}</th>
                      <th>{escape(labels['confidence_short'])}</th>
                      <th>{escape(labels['student_comment'])}</th>
                    </tr>
                  </thead>
                  <tbody>{''.join(slice_rows)}</tbody>
                </table>
                """
            )

    if diag["lostTargets"]:
        rec_chunk_sz = max(6, min(10, chart_chunk_size))
        total_rec_chunks = (len(diag["lostTargets"]) + rec_chunk_sz - 1) // rec_chunk_sz
        for r_idx in range(total_rec_chunks):
            rec_chunk = diag["lostTargets"][r_idx * rec_chunk_sz : (r_idx + 1) * rec_chunk_sz]
            rec_lbl = f" ({r_idx + 1}/{total_rec_chunks})" if total_rec_chunks > 1 else ""
            target_rows = "".join(
                f"<tr>"
                f"<td style='width:13%;font-weight:bold;color:#991b1b;'>Q{escape(_clean_xml(t['questionNumber']))}</td>"
                f"<td style='width:17%;font-weight:bold;background-color:#fef2f2;color:#b91c1c;'>-{_num(t['lost'])} ({_num(t['marks'])}/{_num(t['maxMarks'])})</td>"
                f"<td style='width:70%;font-size:8.3pt;color:#1e293b;'>{escape(_truncate_clean(_clean_xml(t['detail']), 240))}</td>"
                f"</tr>"
                for t in rec_chunk
            )
            blocks.append(
                f"""
                <h2>{escape(labels['recovery_heading'])}{rec_lbl}</h2>
                <table>
                  <thead>
                    <tr>
                      <th>{escape(labels['question'])}</th>
                      <th>{escape(labels['marks_lost'])}</th>
                      <th>{escape(labels['recovery_action'])}</th>
                    </tr>
                  </thead>
                  <tbody>{target_rows}</tbody>
                </table>
                """
            )
    else:
        blocks.append(
            f"<h2>{escape(labels['recovery_heading'])}</h2>"
            f"<div class='box' style='background-color:#ecfdf5;border-color:#16a34a;color:#065f46;font-weight:bold;'>"
            f"✓ {escape(labels['full_marks_congrats'])}</div>"
        )

    student_html = "<br/>".join(escape(ln) for ln in str(student_summary).splitlines() if ln.strip())
    feedback_html = "<br/>".join(escape(ln) for ln in str(feedback).splitlines() if ln.strip())
    blocks.append(
        f"""
        <h2>{escape(labels['feedback'])} &amp; {escape(labels['student_section'])}</h2>
        <div class="box" style="border-left:3pt solid #1e3a8a;">
          <div style="margin-bottom:5pt;"><b>{escape(labels['feedback'])}:</b><br/>{feedback_html}</div>
          <div><b>{escape(labels['student_section'])}:</b><br/>{student_html}</div>
        </div>
        """
    )

    narrative_lines_raw = [ln.strip() for ln in str(report_narrative).splitlines() if ln.strip()]
    narrative_lines: list[str] = []
    for ln in narrative_lines_raw:
        if len(ln) <= 780:
            narrative_lines.append(ln)
            continue
        rem = ln
        while len(rem) > 780:
            cut = -1
            for sep in ("。", "；", ". ", "; ", " "):
                pos_s = rem.rfind(sep, 240, 780)
                if pos_s > cut:
                    cut = pos_s + (1 if sep in {"。", "；"} else len(sep))
            if cut <= 0:
                cut = 780
            narrative_lines.append(rem[:cut].strip())
            rem = rem[cut:].strip()
        if rem:
            narrative_lines.append(rem)

    if narrative_lines:
        nar_chunks: list[list[str]] = []
        cur_lines: list[str] = []
        cur_chars = 0
        for ln in narrative_lines:
            if cur_lines and (cur_chars + len(ln) > 1050 or len(cur_lines) >= 9):
                nar_chunks.append(cur_lines)
                cur_lines = [ln]
                cur_chars = len(ln)
            else:
                cur_lines.append(ln)
                cur_chars += len(ln)
        if cur_lines:
            nar_chunks.append(cur_lines)

        for n_idx, n_grp in enumerate(nar_chunks):
            cont = f" ({n_idx + 1}/{len(nar_chunks)})" if len(nar_chunks) > 1 else ""
            nar_html = "<br/>".join(escape(x) for x in n_grp)
            blocks.append(
                f"<h2>{escape(labels['teacher_report'])}{cont}</h2>"
                f"<div class='box'>{nar_html}</div>"
            )

    if display_warnings:
        w_items = "".join(f"<li>{escape(w[:220])}</li>" for w in display_warnings[:10])
        blocks.append(f"<h2>{escape(labels['warnings'])}</h2><ul>{w_items}</ul>")

    tier_lbl = (
        ("高置信度" if conf_level == "high" else ("中等置信度" if conf_level == "moderate" else "低置信度"))
        if language == "zh"
        else (
            "High Confidence"
            if conf_level == "high"
            else ("Moderate Confidence" if conf_level == "moderate" else "Low Confidence")
        )
    )
    telemetry_line = (
        f"<div style='font-size:8.3pt;color:#334155;margin-top:4pt;'>"
        f"<b>{escape(labels['verified_items'])}:</b> {high_conf_q_count + mod_conf_q_count} / {max(1, len(breakdown))} &nbsp;|&nbsp; "
        f"<b>{escape(labels['flagged_items'])}:</b> {flagged_q_count} &nbsp;|&nbsp; "
        f"<b>{escape(labels['quote_grounding'])}:</b> {diag['quoteRate']}% &nbsp;|&nbsp; "
        f"<b>{escape(labels['engine'])}:</b> {escape(engine)}</div>"
    )
    if needs_rev:
        warn_items_html = "".join(
            f"<li style='margin-bottom:2pt;'>{escape(w[:200])}</li>" for w in rev_warns[:10]
        )
        canton_html = f"""
        <table>
          <tr>
            <td style="background-color:#fef2f2;border:1.2pt solid #dc2626;border-left:4pt solid #dc2626;padding:8pt 10pt;">
              <div style="color:#991b1b;font-weight:bold;font-size:10.6pt;margin-bottom:3pt;">
                ⚠ {escape(labels['rev_required_banner'])} — {escape(labels['confidence_label'])}:
                <span style="font-family:monospace;color:{conf_color};">{conf_bar}</span> {conf_pct}% ({escape(tier_lbl)})
              </div>
              <ul style="margin:4pt 0 4pt 15pt;padding:0;color:#7f1d1d;font-size:8.6pt;">
                {warn_items_html}
              </ul>
              {telemetry_line}
            </td>
          </tr>
        </table>
        """
    else:
        canton_html = f"""
        <table>
          <tr>
            <td style="background-color:#ecfdf5;border:1pt solid #16a34a;border-left:4pt solid #16a34a;padding:8pt 10pt;">
              <div style="color:#065f46;font-weight:bold;font-size:10.6pt;">
                ✓ {escape(labels['rev_verified_banner'])} — {escape(labels['confidence_label'])}:
                <span style="font-family:monospace;color:#059669;">{conf_bar}</span> {conf_pct}% ({escape(tier_lbl)})
              </div>
              {telemetry_line}
            </td>
          </tr>
        </table>
        """

    signoff_html = f"""
    <table>
      <tr>
        <td style="background-color:#f8fafc;width:36%;"><b>{escape(labels['signoff_reviewer'])}:</b> ______________________</td>
        <td style="background-color:#f8fafc;width:34%;"><b>{escape(labels['signoff_score'])}:</b> ______ / {_num(max_f)}</td>
        <td style="background-color:#f8fafc;width:30%;"><b>{escape(labels['signoff_date'])}:</b> ______________</td>
      </tr>
    </table>
    """

    blocks.append(
        f"""
        <h2>{escape(labels['confidence_canton_heading'])}</h2>
        {canton_html}
        {signoff_html}
        """
    )
    return blocks


def build_report_html(
    result: Any,
    *,
    student_name: str = "Student",
    paper_title: str = "Assessment",
    report_language: str = "auto",
) -> str:
    """Build standalone printable HTML report with side-by-side Workbench layout."""
    if hasattr(result, "model_dump"):
        result = result.model_dump()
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

    resolved_images: dict[int, Image.Image] = {}
    for idx_p, pg in enumerate(script_pages):
        p_no = int(pg.get("pageNumber") or (idx_p + 1))
        im = _resolve_script_page_image(pg)
        if im is not None:
            resolved_images[p_no] = im

    spread_rows_html: list[str] = []
    if resolved_images and script_pages:
        by_page, unassigned, cover_pnums = _group_questions_by_script_page(script_pages, breakdown)
        if unassigned:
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
            fname_short = escape(_clean_xml(str(pg.get("fileName") or "Script")))
            if base_im is not None:
                ann_png, _iw, _ih, _anchors = _render_annotated_page_image(
                    base_im,
                    page_num=p_no,
                    assigned_rows=page_rows,
                    all_breakdown=breakdown,
                    is_cover_page=is_cov,
                )
                b64_uri = "data:image/png;base64," + base64.b64encode(ann_png).decode("ascii")
                left_cell = (
                    f"<div style='font-size:8pt;font-weight:bold;color:#475569;margin-bottom:4pt;'>"
                    f"{fname_short} · P{p_no}</div>"
                    f"<img src='{b64_uri}' alt='Page {p_no}' style='width:100%;height:auto;border:1px solid #cbd5e1;border-radius:4px;'/>"
                )
            else:
                left_cell = f"<div style='color:#64748b;'>P{p_no}</div>"

            if page_rows:
                cards_html = "<div style='height:8pt;'></div>".join(
                    _build_right_explanation_card_html(row, labels=labels, language=language, include_scanned_excerpt=True)
                    for row in page_rows
                )
            else:
                empty_note = labels["cover_excluded_note"] if is_cov else labels["blank_page_note"]
                cards_html = f"<div class='box'><b>✓ {fname_short} · P{p_no}</b><br/>{escape(empty_note)}</div>"

            spread_rows_html.append(
                f"""
                <tr style="page-break-inside:avoid;">
                  <td style="width:48%;background-color:#f8fafc;">{left_cell}</td>
                  <td style="width:52%;">{cards_html}</td>
                </tr>
                """
            )
    else:
        for row in breakdown:
            left_box = _build_left_text_highlight_box_html(row, labels=labels)
            right_card = _build_right_explanation_card_html(
                row,
                labels=labels,
                language=language,
                include_scanned_excerpt=False,
            )
            spread_rows_html.append(
                f"""
                <tr style="page-break-inside:avoid;">
                  <td style="width:45%;background-color:#f8fafc;">{left_box}</td>
                  <td style="width:55%;">{right_card}</td>
                </tr>
                """
            )

    end_summary_html = "\n".join(
        _build_end_summary_blocks(
            result,
            student_name=student_name,
            paper_title=paper_title,
            language=language,
            labels=labels,
            chart_chunk_size=40,
        )
    )

    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8"/>
<title>{escape(labels['title'])} — {escape(_clean_xml(paper_title))}</title>
<style>
  @page {{ size: A4 landscape; margin: 11mm; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; font-size: 9.4pt; color: #0f172a; line-height: 1.42; max-width: 1260px; margin: 0 auto; padding: 12pt; }}
  h1 {{ font-size: 15.5pt; color: #0f172a; margin: 10pt 0 6pt 0; }}
  h2 {{ font-size: 11.8pt; color: #1e3a8a; margin: 14pt 0 6pt 0; border-bottom: 1pt solid #cbd5e1; padding-bottom: 3pt; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 10pt; }}
  th, td {{ border: 0.6pt solid #cbd5e1; padding: 6pt 7pt; vertical-align: top; text-align: left; }}
  th {{ background-color: #f1f5f9; font-size: 9pt; color: #334155; }}
  .top-banner {{ background-color: #0f172a; color: #ffffff; padding: 8pt 12pt; margin-bottom: 10pt; border-radius: 5px; display: flex; justify-content: space-between; align-items: center; }}
  .box {{ background-color: #f8fafc; border: 0.6pt solid #cbd5e1; padding: 8pt 10pt; margin-bottom: 10pt; border-radius: 4px; }}
  .end-section {{ page-break-before: always; margin-top: 18pt; border-top: 2pt solid #0f172a; padding-top: 10pt; }}
</style>
</head>
<body>
  <div class="top-banner">
    <div><b>{escape(labels['title'])}</b> &nbsp;·&nbsp; {escape(_clean_xml(paper_title))} ({escape(_clean_xml(student_name))})</div>
    <div><b>{escape(labels['score'])}: {_num(total_f)} / {_num(max_f)} ({pct:.1f}% · {escape(band)})</b> &nbsp;|&nbsp; {escape(labels['confidence_short'])}: {conf_pct}%</div>
  </div>

  <h2>{escape(labels['breakdown'])}</h2>
  <table>
    <thead>
      <tr>
        <th style="width:48%;">{escape(labels['scanned_col'])}</th>
        <th style="width:52%;">{escape(labels['explanations_col'])}</th>
      </tr>
    </thead>
    <tbody>
      {''.join(spread_rows_html) or f'<tr><td colspan="2">{escape(labels["no_breakdown"])}</td></tr>'}
    </tbody>
  </table>

  <div class="end-section">
    {end_summary_html}
  </div>
</body>
</html>"""
