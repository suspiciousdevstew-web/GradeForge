# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any
from .extraction import has_corrupted_math_or_handwriting_text
from .handwriting_ocr import is_effectively_blank_handwriting
from .rubric import (
    strip_crossed_out_text_markup,
    strip_trailing_mark_bracket,
)
from .schemas import (
    BreakdownItem,
    PointDecision,
)
from .utils import unique_list
from .precision_context import (
    _CJK_OCR_HALLUCINATION_LINE_RE,
    _OCR_NORM,
    _normalize_math_compact,
    line_matches_crossed_out,
    verify_quote_grounding,
)
from .precision_rubric import (
    clean_evidence,
)


def _is_printed_stem_echo(quote: str, combined_question_stem: str) -> bool:
    """
    Return True ONLY when `quote` is literally or near-verbatim copied from `combined_question_stem`
    (never using loose bag-of-words overlap that falsely flags genuine trig/calculus derivations).
    """
    raw_q = (quote or "").strip()
    raw_st = (combined_question_stem or "").strip()
    if not raw_q or not raw_st:
        return False

    norm_q = re.sub(r"\s+", " ", raw_q.translate(_OCR_NORM)).strip(" \"'").lower()
    norm_st = re.sub(r"\s+", " ", raw_st.translate(_OCR_NORM)).strip().lower()
    if len(norm_q) >= 6 and norm_q in norm_st:
        return True

    comp_q = _normalize_math_compact(norm_q)
    comp_st = _normalize_math_compact(norm_st)
    if len(comp_q) >= 6 and comp_q in comp_st:
        return True

    if len(norm_q) >= 8:
        for st_ln in raw_st.splitlines():
            clean_st = re.sub(r"\s+", " ", strip_trailing_mark_bracket(st_ln).translate(_OCR_NORM)).strip().lower()
            if len(clean_st) < 8:
                continue
            if norm_q in clean_st or SequenceMatcher(None, norm_q, clean_st).ratio() >= 0.84:
                return True
    return False


def _is_crossed_out_quote(
    quote: str,
    crossed_out_snippets: list[str],
    active_student_evidence: str,
) -> bool:
    """
    Return True ONLY when `quote` matches a known crossed-out snippet AND does NOT appear in
    clean, un-crossed-out `active_student_evidence` (preserving cleanly rewritten sub-expressions!).
    """
    raw_q = (quote or "").strip()
    if not raw_q or not crossed_out_snippets:
        return False
    if active_student_evidence.strip() and verify_quote_grounding(raw_q, active_student_evidence):
        return False
    return any(
        verify_quote_grounding(raw_q, c_snip) or line_matches_crossed_out(raw_q, [c_snip])
        for c_snip in crossed_out_snippets
        if str(c_snip or "").strip()
    )


_LONG_FLOAT_TAIL_RE = re.compile(r"(\d+\.\d{3,4})\d{4,}")


def _format_ledger_point_badge(pt: PointDecision) -> str:
    pid = (pt.pointId or "").strip()
    mcode = (pt.markCode or "").strip()
    if mcode and (not pid or pid.upper() == mcode.upper()):
        return f"[{mcode}]"
    if mcode and pid:
        return f"[{mcode}]"
    if pid:
        return f"[{pid}]"
    return "[Pt]"


def clean_point_snippet_for_prose(raw: str, *, max_chars: int = 46) -> str:
    """Clean noisy OCR table semicolons, SymPy internal jargon, and long float tails into a crisp human phrase."""
    if not raw:
        return ""
    s = str(raw).strip()
    s = _LONG_FLOAT_TAIL_RE.sub(lambda m: m.group(1).rstrip("0").rstrip("."), s)
    s = re.sub(r"(?i)SymPy\s+mismatch\s*:\s*Symbolic\s+difference\s*!=\s*0", "value mismatch", s)
    s = re.sub(r"(?i)SymPy\s+mismatch\s*:", "value mismatch:", s)
    s = re.sub(r"(?i)\[Revoked\s*:\s*([^\]]+)\]", r"\1", s)
    s = re.sub(r"(?i)\bfrom\s+frozen\s+point\s+ledger\b", "", s)
    # Strip isolated OCR table cell digits separated by semicolons (e.g. '58 ; arctan 13 ... ; 4 ; 13 ;')
    parts = [p.strip() for p in re.split(r"\s*;\s*", s) if p.strip()]
    meaningful_parts = [p for p in parts if not re.fullmatch(r"[0-9]{1,3}|[a-zA-Z]", p)]
    s = (meaningful_parts[0] if meaningful_parts else (parts[0] if parts else s)).strip(" .;:,")
    s = re.sub(r"\s{2,}", " ", s)
    if len(s) > max_chars:
        cut = s[:max_chars].rsplit(" ", 1)[0] if " " in s[:max_chars] else s[:max_chars]
        s = f"{cut.rstrip(' ,;:.')}…"
    return s


_LOSS_REASON_PATTERNS: list[tuple[str, str, str]] = [
    (r"prerequisite\s+(?:method\s+mark|m-mark)|prerequisite\s+m\b", "depends on the method mark above", "依赖前面的方法分"),
    (r"calculator|reciprocal", "calculator jump; working stage skipped", "跳步（计算器），缺少过程"),
    (r"intermediate\s+(?:algebraic\s+)?(?:line|step)", "no intermediate line before given answer", "缺少中间步骤"),
    (r"implication|implied|implicit", "method only implied, not shown", "方法仅隐含，未写出"),
    (r"crossed\s+out|scribbled", "work was crossed out", "该步骤已被划掉"),
    (r"borrowed\s+quote|sibling\s+sub-?part", "working belongs to another part", "过程属于其他小题"),
    (r"mismatch|does\s+not\s+match|!=|coordinate\s+#|inequality", "value does not match the scheme", "结果与评分标准不符"),
    (r"show\s+that|conclusion", "given result not properly shown", "未完整证明所给结论"),
    (r"\bblank\b|no\s+(?:working|answer|evidence)|not\s+(?:seen|found)|missing", "not seen in the script", "答卷中未见"),
]


def short_loss_reason(pt: PointDecision, *, language: str = "en") -> str:
    """Concise, human-readable reason why a mark point lost marks (never the rubric text, never ends in an ellipsis)."""
    zh = language == "zh"
    default = "答卷中未见" if zh else "not seen in the script"
    src = str(pt.dependencyNote or pt.rationale or "").strip()
    m_rev = re.search(r"(?i)\[Revoked\s*:\s*([^\]]+)\]?", src)
    if m_rev:
        src = m_rev.group(1).strip()
    src = re.sub(r"(?i)^\s*revoked\s*:\s*", "", src).strip()
    if not src:
        return default
    for pat, en_txt, zh_txt in _LOSS_REASON_PATTERNS:
        if re.search(pat, src, flags=re.IGNORECASE):
            return zh_txt if zh else en_txt
    cleaned = clean_point_snippet_for_prose(src, max_chars=70).rstrip(" ,;:.…")
    cleaned = re.sub(r"\s*\[[^\]]*$", "", cleaned).strip()
    if len(cleaned) <= 2:
        return default
    return cleaned


def compact_explanation_text(
    text: str,
    *,
    max_words: int = 30,
    max_cjk_chars: int = 56,
    max_sentences: int = 2,
) -> str:
    """Deterministically compact verbose LLM marking explanations while keeping key formulas, scores, and missing points intact."""
    if not text:
        return ""
    s = str(text).strip()
    s = _LONG_FLOAT_TAIL_RE.sub(lambda m: m.group(1).rstrip("0").rstrip("."), s)
    s = re.sub(r"(?i)\b(?:M|A|B|R|E|dM)([1-9])\s+\[(?:M|A|B|R|E|dM)\1\]", lambda m: f"[{m.group(0).split()[-1].strip('[]')}]", s)
    s = re.sub(r"(?i)Awarded\s+([0-9.]+/[0-9.]+)\s+from\s+frozen\s+point\s+ledger\s*\(no\s+points\s+credited\)\.?", r"\1:", s)
    s = re.sub(r"(?i)Awarded\s+([0-9.]+/[0-9.]+)\s+from\s+frozen\s+point\s+ledger\s*", r"\1 ", s)
    s = re.sub(r"(?i)SymPy\s+mismatch\s*:\s*Symbolic\s+difference\s*!=\s*0", "value mismatch", s)
    s = re.sub(
        r"(?i)^\s*(?:Based\s+on\s+the\s+(?:mark\s+scheme|rubric|provided\s+script)[,\s]*|"
        r"Looking\s+at\s+the\s+student(?:'s)?\s+(?:work|answer|response)[,\s]*|"
        r"Let(?:'s)?\s+evaluate\s+each\s+point[,:\s]*)",
        "",
        s,
    )
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""

    raw_sents = [seg.strip() for seg in re.split(r"(?<=[.!?。！？])\s+", s) if seg.strip()]
    if not raw_sents:
        raw_sents = [s]

    dedup_sents: list[str] = []
    seen_low: set[str] = set()
    for sent in raw_sents:
        k = re.sub(r"\W+", "", sent.lower())
        if k and k not in seen_low:
            seen_low.add(k)
            dedup_sents.append(sent)

    kept: list[str] = []
    words_used = 0
    cjk_used = 0
    for sent in dedup_sents:
        if len(kept) >= max_sentences:
            break
        w_cnt = len(sent.split())
        cjk_cnt = len(re.findall(r"[\u4e00-\u9fff]", sent))
        if kept and (words_used + w_cnt > max_words + 4 or (cjk_cnt > 0 and cjk_used + cjk_cnt > max_cjk_chars + 6)):
            break
        kept.append(sent)
        words_used += w_cnt
        cjk_used += cjk_cnt

    out = " ".join(kept).strip()
    out_cjk = len(re.findall(r"[\u4e00-\u9fff]", out))
    if out_cjk > max_cjk_chars + 8:
        # Truncate CJK cleanly at clause boundary
        clauses = re.split(r"([，；。！？,;])", out)
        acc = ""
        for tok in clauses:
            if len(re.findall(r"[\u4e00-\u9fff]", acc + tok)) <= max_cjk_chars + 4:
                acc += tok
            else:
                break
        out = (acc.rstrip("，；,; ") or out[: max_cjk_chars + 8]).rstrip("。.") + "。"
    else:
        out_words = out.split()
        if len(out_words) > max_words + 4:
            out = " ".join(out_words[:max_words]).rstrip(",;:.") + "."
    out = re.sub(r"\.\.+", ".", out)
    return out


def synchronize_prose_with_frozen_ledger(
    *,
    raw_reasoning: str,
    raw_student_comment: str,
    ledger: list[PointDecision],
    marks: float,
    max_q: float,
    ledger_changed: bool,
    contradiction_note: str = "",
    ecf_note: str = "",
) -> tuple[str, str]:
    """
    Ensure `reasoning` and `studentComment` are ALWAYS synchronized with the frozen `pointLedger`
    AND compacted into crisp, readable 1-2 sentence summaries without duplicate `[M1]` badges or noisy dumps.
    """
    non_awarded_ids = [pt.pointId for pt in ledger if pt.awardedMarks <= 0 and pt.pointId]
    prose_contradicts_ledger = False
    if raw_reasoning and non_awarded_ids:
        for nid in non_awarded_ids:
            if re.search(
                rf"(?i)\b{re.escape(nid)}\b[^.;]{{0,36}}\b(?:are\s+both\s+credited|both\s+credited|is\s+credited|awarded|earned)\b"
                rf"|\b(?:credited|awarded)\b[^.;]{{0,28}}\b{re.escape(nid)}\b",
                raw_reasoning,
            ) and not re.search(rf"(?i)\b(?:not\s+(?:credited|awarded)|withheld|revoked)\b[^.;]{{0,24}}\b{re.escape(nid)}\b", raw_reasoning):
                prose_contradicts_ledger = True
                break

    bare_reasoning = re.sub(r"^\s*\d+(?:\.\d+)?\s*/\s*\d+(?:\.\d+)?\s*[:.]?\s*", "", raw_reasoning or "").strip()
    lacks_explanation = marks < max_q - 1e-6 and len(bare_reasoning.split()) < 3 and not re.search(r"[\u4e00-\u9fff]{4,}", bare_reasoning)
    needs_sync = ledger_changed or prose_contradicts_ledger or not raw_reasoning or lacks_explanation
    if needs_sync:
        if marks >= max_q - 1e-6 and max_q > 0:
            badges_won = ", ".join(_format_ledger_point_badge(pt) for pt in ledger if pt.awardedMarks > 0)
            reasoning = (
                f"Full marks ({marks:g}/{max_q:g}): {badges_won} met."
                if badges_won
                else f"Full marks ({marks:g}/{max_q:g})."
            )
        else:
            credited = [
                _format_ledger_point_badge(pt)
                for pt in ledger
                if pt.awardedMarks > 0
            ]
            withheld = []
            for pt in ledger:
                if pt.awardedMarks < pt.maxMarks - 1e-6:
                    badge = _format_ledger_point_badge(pt)
                    why = short_loss_reason(pt)
                    withheld.append(f"{badge} {why}".strip() if why else badge)
            if credited and withheld:
                reasoning = f"{marks:g}/{max_q:g}: Credited {', '.join(credited[:4])}; missed {'; '.join(withheld[:3])}."
            elif withheld:
                reasoning = f"{marks:g}/{max_q:g}: Missing {'; '.join(withheld[:3])}."
            else:
                reasoning = f"{marks:g}/{max_q:g}."
        student_comment = "" if (ledger_changed or prose_contradicts_ledger or lacks_explanation) else raw_student_comment
    else:
        reasoning = compact_explanation_text(raw_reasoning, max_words=30, max_cjk_chars=56, max_sentences=2)
        student_comment = (
            compact_explanation_text(raw_student_comment, max_words=24, max_cjk_chars=46, max_sentences=1)
            if raw_student_comment
            else ""
        )

    if contradiction_note and contradiction_note not in reasoning:
        short_contra = clean_point_snippet_for_prose(contradiction_note, max_chars=56)
        reasoning = f"{reasoning} {short_contra}.".replace("..", ".").strip()
    if ecf_note and ecf_note not in reasoning:
        short_ecf = clean_point_snippet_for_prose(ecf_note, max_chars=48)
        reasoning = f"{reasoning} [ECF: {short_ecf}]".strip()

    reasoning = compact_explanation_text(reasoning, max_words=34, max_cjk_chars=64, max_sentences=2)
    if student_comment:
        if marks >= max_q - 1e-6:
            has_cjk_sc = bool(re.search(r"[\u4e00-\u9fff]", student_comment))
            student_comment = f"满分（{marks:g}/{max_q:g}）。" if has_cjk_sc else f"Full marks ({marks:g}/{max_q:g})."
        elif re.sub(r"\W+", "", student_comment.lower()) == re.sub(r"\W+", "", reasoning.lower()):
            student_comment = ""
    return reasoning, student_comment


_BENIGN_PIPELINE_WARNING_RE = re.compile(
    r"(?i)^(?:[^:\n]{1,120}:\s*)?(?:filtered\s+\d+\s+printed\s+prompt|strict\s+filtering\s+ignored\s+\d+|"
    r"stored\s+\d+\s+new\s+reusable\s+rag|skipped\s+exam\s+cover|deskewed\s+scanned\s+page|"
    r"rendered\s+\d+\s+pdf\s+page|detected\s+mathematical\s+symbol-encoded|"
    r"split\s+two-page\s+open\s+booklet\s+spread|ocr\s+selected\s+a\s+\d+\s+degree\s+rotation|"
    r"selected\s+(?:[a-z0-9_.\-]+\s+)?model\b[^;\n]*;\s*(?:automatically\s+)?completed\s+(?:marking\s+)?(?:on|with|via)\b|"
    r"cloud\s+model\b[^;\n]*reported\s+insufficient\s+tokens/balance[^;\n]*;\s*automatically\s+completed|"
    r"aligned\s+question\s+score\s+\([^)]+\)\s+with\s+atomic\s+point-ledger\s+sum|"
    r"report-writing\s+ai\s+failed;\s+marker-engine\s+report\s+text\s+was\s+used\s+instead|"
    r"synthesized\s+autonomous\s+(?:deterministic\s+)?mark\s+scheme|on-device\s+mode\s+active|"
    r"cloud\s+ai\s+not\s+configured|ai\s+scheme\s+synthesis|"
    r"universal\s+format\s+reminder|uploading\s+in\s+official\s+exam-board|通用格式提示|推荐优先按官方)"
)


_MIXED_OCR_GLITCH_TOKEN_RE = re.compile(
    r"\b(?:[a-zA-Z]{1,3}00|[0-9]{2,4}[A-Z][0-9]|[1I]oo\s+an|equillam|eqwilblum|subreded|tempurelue|inarase|uNvito|Rassal)\b"
)


_ORPHAN_HEADER_GLITCH_LINE_RE = re.compile(
    r"^\s*(?:[a-h]\)|\([a-hivx]+\))\s+(?:fu\)|f\)|u\)|ii\)|[a-z]{1,2}\))\s*$",
    re.IGNORECASE,
)


def _has_ocr_corruption_for_display(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    if has_corrupted_math_or_handwriting_text(s) or bool(_CJK_OCR_HALLUCINATION_LINE_RE.search(s)):
        return True
    if _MIXED_OCR_GLITCH_TOKEN_RE.search(s):
        return True
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", s))
    latin_chars = len(re.findall(r"[A-Za-z0-9]", s))
    if 1 <= cjk_chars <= 8 and latin_chars >= cjk_chars * 3:
        return True
    return False


def _resolve_display_scanned_answer(
    *,
    mapped_evidence_text: str,
    raw_row: dict[str, Any],
    has_mm_page: bool,
    combined_question_stem: str,
    crossed_out_snippets: list[str],
) -> str:
    """
    v4.9.0 Hybrid Visual Display Authority:
    Whenever multimodal script crops/pages are inspected by the VLM, ALWAYS prefer the VLM's clean visual
    `studentTranscription` over raw on-device text OCR (strictly verifying it is not blank, crossed-out, or a printed-stem echo),
    falling back to clean visual `pointLedger` quotes if raw OCR is corrupted.
    """
    base_clean = clean_scanned_answer_for_display(mapped_evidence_text)
    if not has_mm_page:
        return base_clean
    vlm_tx_raw = str(raw_row.get("studentTranscription") or "").strip()
    if vlm_tx_raw and not is_effectively_blank_handwriting(vlm_tx_raw):
        vlm_tx, _ = strip_crossed_out_text_markup(vlm_tx_raw)
        vlm_clean = clean_scanned_answer_for_display(vlm_tx)
        if (
            vlm_clean
            and not (combined_question_stem and _is_printed_stem_echo(vlm_clean, combined_question_stem))
            and not (crossed_out_snippets and _is_crossed_out_quote(vlm_clean, crossed_out_snippets, ""))
        ):
            return vlm_clean
    if not base_clean or _has_ocr_corruption_for_display(base_clean):
        raw_l = raw_row.get("pointLedger") if isinstance(raw_row.get("pointLedger"), list) else []
        clean_quotes: list[str] = []
        for ent in raw_l:
            if not isinstance(ent, dict):
                continue
            qc = clean_evidence(str(ent.get("verbatimQuote") or ""))
            if (
                qc
                and not is_effectively_blank_handwriting(qc)
                and not (combined_question_stem and _is_printed_stem_echo(qc, combined_question_stem))
                and not (crossed_out_snippets and _is_crossed_out_quote(qc, crossed_out_snippets, ""))
            ):
                clean_quotes.append(qc)
        if clean_quotes:
            return clean_scanned_answer_for_display("\n".join(unique_list(clean_quotes)))
    return base_clean


def clean_scanned_answer_for_display(raw_text: str) -> str:
    """Strip internal shared-zone / transcription routing headers, fused OCR debug suffixes, and mojibake glyphs so the user sees clean scanned student text."""
    if not raw_text:
        return ""
    raw_s = str(raw_text)
    if "\n[On-Device OCR]:" in raw_s:
        head_part = raw_s.split("\n[On-Device OCR]:", 1)[0].strip()
        if head_part:
            raw_s = head_part
    cleaned = re.sub(
        r"(?im)^\s*\[(?:Reorganized\s+Multi-Page\s+Question[^\]]*|Shared\s+Question[^\]]*|Shared/Routed\s+Student\s+Working\s+Zone[^\]]*|Verified\s+Multimodal\s+Page\s+Transcription[^\]]*|On-Device\s+OCR|(?:SHARED_WORKING_ZONE|QUESTION_ZONE|PAGE\s+\d+)[^\]]*)\]\s*:?\s*",
        "",
        raw_s,
    )
    cleaned = re.sub(r"(?im)^\s*---\s*Page\s+\d+[^\n]*---\s*$", "", cleaned)
    cleaned = re.sub(r"[\uE000-\uF8FF]", "", cleaned)
    total_cjk = len(re.findall(r"[\u4e00-\u9fff]", cleaned))
    total_latin = len(re.findall(r"[A-Za-z0-9]", cleaned))
    is_predominantly_latin = total_latin >= max(3, int(total_cjk * 1.25))
    raw_lines = [ln.rstrip() for ln in cleaned.splitlines()]
    non_empty_count = sum(1 for x in raw_lines if x.strip())
    compact_lines: list[str] = []
    blank_run = 0
    for ln in raw_lines:
        s = ln.strip()
        if not s:
            blank_run += 1
            if blank_run <= 1 and compact_lines:
                compact_lines.append("")
            continue
        if non_empty_count >= 2 and _ORPHAN_HEADER_GLITCH_LINE_RE.match(s):
            continue
        if is_predominantly_latin:
            s = re.sub(r"\s*\|\s*[\u4e00-\u9fff\u3040-\u30ff]{1,8}\s*$", "", s).strip()
            if re.fullmatch(r"[\u4e00-\u9fff\u3040-\u30ff\s|]{1,10}", s):
                continue
        if not s:
            continue
        blank_run = 0
        compact_lines.append(s)
    return "\n".join(compact_lines).strip()[:2400]


def extract_row_scanned_answer(row: BreakdownItem | dict[str, Any]) -> str:
    """Resolve clean original scanned student answer from BreakdownItem or dict (with legacy history fallbacks)."""
    if isinstance(row, BreakdownItem):
        if row.scannedAnswer and row.scannedAnswer.strip():
            return clean_scanned_answer_for_display(row.scannedAnswer)
        seg_texts = [s.text.strip() for s in (row.answerSegments or []) if s.text and s.text.strip()]
        if seg_texts:
            return clean_scanned_answer_for_display("\n".join(unique_list(seg_texts)))
        quotes = [p.verbatimQuote.strip() for p in (row.pointLedger or []) if p.verbatimQuote and p.verbatimQuote.strip()]
        if quotes:
            return clean_scanned_answer_for_display("\n".join(unique_list(quotes)))
        if row.evidence:
            return clean_scanned_answer_for_display("\n".join(unique_list([str(x).strip() for x in row.evidence if str(x).strip()])))
        return ""

    raw_sa = str(row.get("scannedAnswer") or "").strip()
    if raw_sa:
        return clean_scanned_answer_for_display(raw_sa)
    segs = row.get("answerSegments") or []
    seg_texts = [str(s.get("text") or "").strip() for s in segs if isinstance(s, dict) and str(s.get("text") or "").strip()]
    if seg_texts:
        return clean_scanned_answer_for_display("\n".join(unique_list(seg_texts)))
    pts = row.get("pointLedger") or []
    quotes = [str(p.get("verbatimQuote") or "").strip() for p in pts if isinstance(p, dict) and str(p.get("verbatimQuote") or "").strip()]
    if quotes:
        return clean_scanned_answer_for_display("\n".join(unique_list(quotes)))
    evs = [str(x).strip() for x in (row.get("evidence") or []) if str(x).strip()]
    if evs:
        return clean_scanned_answer_for_display("\n".join(unique_list(evs)))
    return ""
