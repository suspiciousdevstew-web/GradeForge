# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from typing import Any, Callable, Sequence

from .precision import clean_point_snippet_for_prose, compact_explanation_text, short_loss_reason
from .rubric import split_question_hierarchy
from .schemas import BreakdownItem, MarkingResult
from .utils import contains_cjk, grade_band_for_percentage


_UNCLOSED_THINK_RE = re.compile(r"<(?:think|reasoning|thought)\b[^>]*>", re.IGNORECASE)
_CLOSED_THINK_RE = re.compile(
    r"<(?:think|reasoning|thought)\b[^>]*>.*?</(?:think|reasoning|thought)>",
    re.IGNORECASE | re.DOTALL,
)
_SCRATCHPAD_MONOLOGUE_RE = re.compile(
    r"(?i)(?:\bwe\s+need\s+(?:to\s+)?(?:answer\s+as\s+report|follow\s+exact\s+headings|write\s+plain\s+text|ensure|include)\b"
    r"|\bneed\s+(?:to\s+)?(?:follow\s+exact\s+headings|ensure\s+no\s+invented|ensure\s+plain\s+text|check\s+each\s+question)\b"
    r"|\bmany\s+questions\.\s+need\b"
    r"|\bplain\s+text\s+only[.,]\s*(?:no\s+markdown|use\s+exact|need)\b"
    r"|\blet'?s\s+(?:draft|write|structure|summarize|go\s+through)\s+(?:the\s+)?(?:teacher|examiner|report|each\s+question)\b)"
)
_CHUNK_NOTE_LINE_RE = re.compile(r"^(?:Q\s*[0-9]+|第\s*[0-9]+)", re.IGNORECASE)


def has_unclosed_think_block(text: str) -> bool:
    """Return True if an inline `<think>` / `<reasoning>` / `<thought>` tag is opened without a closing tag."""
    raw = str(text or "")
    stripped_closed = _CLOSED_THINK_RE.sub("", raw)
    return bool(_UNCLOSED_THINK_RE.search(stripped_closed))


def rank_student_summary_highlights(
    breakdown: Sequence[BreakdownItem],
    *,
    min_strength_marks: float = 3.0,
    limit: int = 8,
) -> tuple[list[str], list[str]]:
    """
    Stage 6 Summary Analytics:
    1) Sort `Priority questions to revise` by `(max_marks - awarded_marks) DESC, (awarded_marks / max_marks) ASC`
       so high-value wipeouts (`0/4` on `Q5(B)`, `Q7(A)(II)`) always rank above minor 1-mark slips.
    2) Aggregate `Strongest questions` at the parent-question level (`Q4 (6/6)`, `Q6 (4/4)`) with a
       minimum mark threshold (`max_marks >= 3`) so trivial 1–2 mark leaf sub-parts do not dominate Page 1.
    """
    if not breakdown:
        return [], []

    # 1. Priority questions to revise: sort by marks_lost DESC, score_ratio ASC, paper_order ASC
    revision_candidates: list[tuple[float, float, int, str]] = []
    for idx, row in enumerate(breakdown):
        max_q = max(0.5, float(row.maxQuestionMarks or 1.0))
        awarded = max(0.0, float(row.marks or 0.0))
        lost = round(max_q - awarded, 4)
        ratio = awarded / max_q
        if lost > 1e-6 and (ratio < 0.75 or lost >= 1.0):
            revision_candidates.append((-lost, ratio, idx, f"Q{row.questionNumber} ({awarded:g}/{max_q:g})"))
    revision_candidates.sort(key=lambda t: (t[0], t[1], t[2]))
    targets = [item[3] for item in revision_candidates[:limit]]

    # 2. Strongest questions: aggregate at parent-question level with max_marks >= min_strength_marks
    parent_buckets: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(breakdown):
        main_q, _al, _rm = split_question_hierarchy(row.questionNumber)
        parent_key = main_q if main_q else str(row.questionNumber)
        bucket = parent_buckets.setdefault(
            parent_key,
            {"label": f"Q{parent_key}", "awarded": 0.0, "max": 0.0, "first_idx": idx},
        )
        bucket["awarded"] += max(0.0, float(row.marks or 0.0))
        bucket["max"] += max(0.5, float(row.maxQuestionMarks or 1.0))

    has_substantial_parent = any(b["max"] >= min_strength_marks - 1e-6 for b in parent_buckets.values())
    eff_min_marks = min_strength_marks if has_substantial_parent else 0.5

    strength_candidates: list[tuple[float, float, int, str]] = []
    for b in parent_buckets.values():
        p_max = float(b["max"])
        p_awd = float(b["awarded"])
        if p_max < eff_min_marks - 1e-6:
            continue
        p_ratio = p_awd / max(0.5, p_max)
        if p_ratio >= 0.85:
            strength_candidates.append(
                (-round(p_ratio, 4), -round(p_max, 4), int(b["first_idx"]), f"{b['label']} ({p_awd:g}/{p_max:g})")
            )
    strength_candidates.sort(key=lambda t: (t[0], t[1], t[2]))
    strengths = [item[3] for item in strength_candidates[:limit]]
    return strengths, targets


def populate_student_feedback(result: MarkingResult, *, language: str = "en") -> MarkingResult:
    """Populate per-question studentComment and overall studentSummary from finalized point ledgers."""
    for row in result.breakdown:
        if not row.studentComment:
            row.studentComment = build_question_student_comment(row, language=language)

    strengths, targets = rank_student_summary_highlights(result.breakdown)
    if not result.studentSummary:
        result.studentSummary = build_student_summary(
            result,
            strengths=strengths,
            targets=targets,
            language=language,
        )
    return result


def build_question_student_comment(row: BreakdownItem, *, language: str = "en") -> str:
    max_q = max(0.5, float(row.maxQuestionMarks or 1.0))
    ratio = float(row.marks) / max_q
    cleaned_missing = [
        clean_point_snippet_for_prose(m, max_chars=42)
        for m in (row.missingPoints or [])[:2]
        if clean_point_snippet_for_prose(m, max_chars=42)
    ]
    missing_preview = "; ".join(cleaned_missing)
    lost_pts = [p for p in (row.pointLedger or []) if p.awardedMarks < p.maxMarks - 1e-6]
    lost_preview = "; ".join(
        f"[{p.markCode or p.pointId}] {short_loss_reason(p, language=language)}" for p in lost_pts[:2]
    )
    if lost_preview and language != "zh" and len(lost_preview.split()) > 11:
        lost_preview = f"[{lost_pts[0].markCode or lost_pts[0].pointId}] {short_loss_reason(lost_pts[0], language=language)}"
    if lost_preview and language == "zh" and len(lost_preview) > 34:
        lost_preview = f"[{lost_pts[0].markCode or lost_pts[0].pointId}] {short_loss_reason(lost_pts[0], language=language)}"
    extra_notes: list[str] = []
    if row.unitAndSigFigCheck and row.unitAndSigFigCheck.lower() not in {"ok", "not applicable", "n/a", ""}:
        extra_notes.append(clean_point_snippet_for_prose(row.unitAndSigFigCheck, max_chars=28))
    if row.contradictionNote:
        extra_notes.append(clean_point_snippet_for_prose(row.contradictionNote, max_chars=36))
    elif row.commandWordCheck and row.commandWordCheck.lower() not in {"ok", "satisfied", "not applicable", "n/a", ""}:
        extra_notes.append(clean_point_snippet_for_prose(row.commandWordCheck, max_chars=36))
    if row.ecfApplied:
        extra_notes.append("ECF" if language != "zh" else "ECF步骤分")

    if language == "zh":
        if ratio >= 0.99:
            return f"满分（{row.marks:g}/{row.maxQuestionMarks:g}）。"
        if lost_preview:
            return f"{row.marks:g}/{row.maxQuestionMarks:g} 分：失分 {lost_preview}。"
        if ratio > 0:
            msg = f"{row.marks:g}/{row.maxQuestionMarks:g} 分"
            if missing_preview:
                msg += f"：待补 {missing_preview}"
            elif extra_notes:
                msg += f"：{'; '.join(extra_notes)}"
            else:
                msg += "：其余采分步骤或结果分未获得"
            if missing_preview and extra_notes:
                msg += f"（{'; '.join(extra_notes)}）"
            return msg.rstrip("。.") + "。"
        if missing_preview:
            return f"0/{row.maxQuestionMarks:g} 分：缺 {missing_preview}。"
        return f"0/{row.maxQuestionMarks:g} 分：未见有效采分点。"

    if ratio >= 0.99:
        return f"Full marks ({row.marks:g}/{row.maxQuestionMarks:g})."
    if lost_preview:
        return f"{row.marks:g}/{row.maxQuestionMarks:g}: Lost {lost_preview}."
    if ratio > 0:
        msg = f"{row.marks:g}/{row.maxQuestionMarks:g}"
        if missing_preview:
            msg += f": Missing {missing_preview}"
        elif extra_notes:
            msg += f": {'; '.join(extra_notes)}"
        else:
            msg += ": Remaining required mark-scheme points were not earned"
        if missing_preview and extra_notes:
            msg += f" ({'; '.join(extra_notes)})"
        return msg.rstrip(".") + "."
    if missing_preview:
        return f"0/{row.maxQuestionMarks:g}: Missing {missing_preview}."
    return f"0/{row.maxQuestionMarks:g}: No valid mark points found."


def build_student_summary(
    result: MarkingResult,
    *,
    strengths: list[str],
    targets: list[str],
    language: str = "en",
) -> str:
    pct = (result.totalAwarded / result.maxMarks * 100) if result.maxMarks > 0 else 0.0
    band = grade_band_for_percentage(pct)

    if language == "zh":
        lines = [
            f"总分：{result.totalAwarded:g}/{result.maxMarks:g}（{pct:.1f}%，等级 {band}）。",
        ]
        if strengths:
            lines.append(f"优势题：{', '.join(strengths[:6])}。")
        if targets:
            lines.append(f"重点订正：{', '.join(targets[:6])}。")
        else:
            lines.append("采分点覆盖完整。")
        return "\n".join(lines)

    lines = [
        f"Score: {result.totalAwarded:g}/{result.maxMarks:g} ({pct:.1f}%, band {band}).",
    ]
    if strengths:
        lines.append(f"Strongest: {', '.join(strengths[:6])}.")
    if targets:
        lines.append(f"Revise first: {', '.join(targets[:6])}.")
    else:
        lines.append("Complete coverage across all mark points.")
    return "\n".join(lines)


def _format_row_for_report_prompt(row: BreakdownItem) -> str:
    rules = "; ".join(str(rule.get("rule", "")) for rule in row.retrievedRules[:3])
    evidence = ", ".join(row.evidence[:8])
    missing = ", ".join(row.missingPoints[:6])
    ledger_bits = ", ".join(
        f"{pt.pointId}[{pt.status}:{pt.awardedMarks:g}/{pt.maxMarks:g}]"
        for pt in row.pointLedger[:8]
    )
    return (
        f"- Q{row.questionNumber}: {row.marks:g}/{row.maxQuestionMarks:g}. "
        f"Ledger: {ledger_bits or 'n/a'}. Evidence: {evidence or 'none'}. Missing: {missing or 'none'}. "
        f"CommandWord: {row.commandWordCheck or 'n/a'}. Units: {row.unitAndSigFigCheck or 'n/a'}. "
        f"Rules: {rules or 'none'}. Reason: {row.reasoning}"
    )


def generate_report_narrative(
    *,
    result: MarkingResult,
    subject: str,
    provider: dict[str, str],
    manual_context: str = "",
    report_language: str = "auto",
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
) -> str:
    """
    Generate teacher-facing report from the FROZEN ledger.
    For papers with > 10 sub-questions (e.g. 29-part Cambridge papers), chunk per-question notes
    into bounded groups and concatenate in code with `reasoning_effort_override='low'` and high
    output-token headroom (`16384`) so `<think>` reasoning streams never starve tokens!
    """
    sys_msg = (
        "Write precision examiner report prose strictly from supplied frozen marking data and point ledgers. "
        "Do not alter finalized marks, invent evidence, or emit internal scratchpad planning."
    )
    if len(result.breakdown) <= 10:
        prompt = build_report_prompt(
            result=result,
            subject=subject,
            manual_context=manual_context,
            report_language=report_language,
        )
        raw, _meta = api_caller(
            prompt,
            system_prompt=sys_msg,
            max_tokens=8192,
            expect_json=False,
            reasoning_effort_override="low",
        )
        if has_unclosed_think_block(raw):
            return ""
        cleaned_single = clean_report_text(raw)
        if not cleaned_single or _SCRATCHPAD_MONOLOGUE_RE.search(cleaned_single):
            return ""
        return cleaned_single

    # Chunked synthesis for multi-question exam papers (> 10 sub-questions)
    lang_rules = language_instructions(report_language)
    chunk_size = 8
    note_chunks: list[str] = []
    for start in range(0, len(result.breakdown), chunk_size):
        sub_rows = result.breakdown[start : start + chunk_size]
        rows_txt = "\n".join(_format_row_for_report_prompt(r) for r in sub_rows)
        q_range = f"Q{sub_rows[0].questionNumber}..Q{sub_rows[-1].questionNumber}"
        chunk_prompt = (
            f"Write concise chief-examiner question-by-question notes for {subject} ({q_range}) "
            f"strictly from the frozen point ledgers below.\n\n"
            f"Language rules:\n{lang_rules}\n\n"
            f"Questions:\n{rows_txt}\n\n"
            f"Output plain text lines only (one short paragraph per question starting with 'Q<id>:'), "
            f"with no headings and no markdown."
        )
        raw_chunk, _ = api_caller(
            chunk_prompt,
            system_prompt=sys_msg,
            max_tokens=4096,
            expect_json=False,
            reasoning_effort_override="low",
        )
        if has_unclosed_think_block(raw_chunk):
            return ""
        cleaned_chunk = clean_report_text(raw_chunk)
        if cleaned_chunk:
            c_lines = [ln.strip() for ln in cleaned_chunk.splitlines() if ln.strip()]
            first_q_idx = next((i for i, ln in enumerate(c_lines) if _CHUNK_NOTE_LINE_RE.match(ln)), None)
            if first_q_idx is not None and first_q_idx > 0:
                c_lines = c_lines[first_q_idx:]
            c_lines = [ln for ln in c_lines if not _SCRATCHPAD_MONOLOGUE_RE.search(ln)]
            cleaned_chunk = "\n".join(c_lines).strip()
        if not cleaned_chunk or _SCRATCHPAD_MONOLOGUE_RE.search(cleaned_chunk):
            return ""
        note_chunks.append(cleaned_chunk)

    pct = (result.totalAwarded / result.maxMarks * 100.0) if result.maxMarks > 0 else 0.0
    flagged = [f"Q{r.questionNumber} ({', '.join(r.reviewReasons)})" for r in result.breakdown if r.reviewFlag]
    if report_language == "zh":
        header_sec = [
            "总体判断",
            f"{subject}：{result.totalAwarded:g}/{result.maxMarks:g}（{pct:.1f}%）。{report_score_source_sentence(result, 'zh')}",
            "",
            "逐题说明",
            "\n".join(note_chunks),
            "",
            "复核重点",
            (
                f"建议教师重点人工签核：{'; '.join(flagged[:8])}。"
                if flagged
                else "各采分点均已完成冻结台账核验，建议抽查临界得分题。"
            ),
        ]
    else:
        header_sec = [
            "Overall judgement",
            f"{subject}: {result.totalAwarded:g}/{result.maxMarks:g} ({pct:.1f}%). {report_score_source_sentence(result, 'en')}",
            "",
            "Question-by-question notes",
            "\n".join(note_chunks),
            "",
            "Review priorities",
            (
                f"Flagged for marker sign-off: {'; '.join(flagged[:8])}."
                if flagged
                else "All atomic mark points were grounded in frozen ledgers; spot-check borderline items."
            ),
        ]
    return "\n".join(header_sec).strip()


def build_report_prompt(*, result: MarkingResult, subject: str, manual_context: str, report_language: str) -> str:
    breakdown = [_format_row_for_report_prompt(row) for row in result.breakdown]

    warnings = "\n".join(f"- {warning}" for warning in result.warnings) or "None"
    memory = "\n".join(
        f"- {row.get('subject', 'General')} / {row.get('questionType', 'General')}: {row.get('rule', '')}"
        for row in result.retrievedMemory[:8]
    ) or "None"

    lang_rules = language_instructions(report_language)
    section_labels = (
        "总体判断\n逐题说明\n复核重点"
        if report_language == "zh"
        else "Overall judgement\nQuestion-by-question notes\nReview priorities"
    )

    return f"""
You are a senior chief-examiner report writer for GradeForge.

The scores and atomic mark-point ledgers below are finalized. You have zero authority to change any mark, total, or point status.
Write a SHORT, high-signal teacher report (NO long paragraphs): keep 'Overall judgement'/'总体判断' to 1-2 short sentences, keep 'Question-by-question notes'/'逐题说明' to ONE crisp line per question (max 20 words / 38 Chinese chars per question), and keep 'Review priorities'/'复核重点' to 1-2 short lines.

Language rules:
{lang_rules}

Subject: {subject}
Score: {result.totalAwarded:g}/{result.maxMarks:g}
Manual teacher context:
{manual_context or "None"}

Retrieved RAG rules:
{memory}

Question breakdown & atomic ledgers:
{chr(10).join(breakdown)}

Warnings:
{warnings}

Write plain text only without markdown symbols.
Use exact section headings:
{section_labels}
""".strip()


def build_marker_engine_report_narrative(
    *,
    result: MarkingResult,
    subject: str,
    manual_context: str = "",
    report_language: str = "en",
) -> str:
    if report_language == "zh":
        return _build_marker_engine_report_narrative_zh(result=result, subject=subject, manual_context=manual_context)

    percentage = (result.totalAwarded / result.maxMarks * 100) if result.maxMarks else 0
    if percentage >= 80:
        judgement = "The submitted script demonstrates high-precision alignment with the atomic mark-scheme criteria."
    elif percentage >= 50:
        judgement = "The submitted script satisfies core mark points with specific gaps in method, depth, or precision."
    else:
        judgement = "The submitted script does not yet provide sufficient verifiable evidence for most atomic mark points."

    lines = [
        "Overall judgement",
        f"{subject}: {result.totalAwarded:g}/{result.maxMarks:g} ({percentage:.1f}%). {judgement}",
        report_score_source_sentence(result, "en"),
        "",
        "Question-by-question notes",
    ]

    if not result.breakdown:
        lines.append("No question-level breakdown was available from the mark scheme extraction.")
    for row in result.breakdown:
        short_reason = compact_explanation_text(row.reasoning, max_words=22, max_cjk_chars=44, max_sentences=1)
        lines.append(f"Q{row.questionNumber} ({row.marks:g}/{row.maxQuestionMarks:g}): {short_reason}")

    lines.extend(["", "Review priorities"])
    flagged = [f"Q{r.questionNumber} ({', '.join(r.reviewReasons)})" for r in result.breakdown if r.reviewFlag]
    if flagged:
        lines.append(f"Flagged for marker sign-off: {'; '.join(flagged[:8])}.")
    elif result.warnings:
        lines.append("Review the extraction and moderation warnings before finalizing official grades.")
    else:
        lines.append("All atomic mark points were grounded in script evidence with high confidence; spot-check borderline items.")

    if manual_context.strip():
        lines.append(f"Examiner calibration context considered: {manual_context.strip()[:260]}")
    if result.warnings:
        lines.extend(["", "Warnings", *[f"- {warning}" for warning in result.warnings]])
    return "\n".join(lines)


def _build_marker_engine_report_narrative_zh(
    *,
    result: MarkingResult,
    subject: str,
    manual_context: str = "",
) -> str:
    percentage = (result.totalAwarded / result.maxMarks * 100) if result.maxMarks else 0
    if percentage >= 80:
        judgement = "答卷证据与评分标准各细分采分点高度吻合。"
    elif percentage >= 50:
        judgement = "答卷覆盖了部分核心采分点，但在步骤完整性、因果深度或单位精度上仍有失分。"
    else:
        judgement = "答卷中可核实的采分点证据较少。"

    lines = [
        "总体判断",
        f"{subject}：{result.totalAwarded:g}/{result.maxMarks:g}（{percentage:.1f}%）。{judgement}",
        report_score_source_sentence(result, "zh"),
        "",
        "逐题说明",
    ]

    if not result.breakdown:
        lines.append("未能从评分标准文本中提取分题评分明细。")
    for row in result.breakdown:
        short_reason = compact_explanation_text(row.reasoning, max_words=22, max_cjk_chars=44, max_sentences=1)
        lines.append(f"第 {row.questionNumber} 题（{row.marks:g}/{row.maxQuestionMarks:g}）：{short_reason}")

    lines.extend(["", "复核重点"])
    flagged = [f"Q{r.questionNumber}（{'、'.join(r.reviewReasons)}）" for r in result.breakdown if r.reviewFlag]
    if flagged:
        lines.append(f"建议教师重点人工签核：{'; '.join(flagged[:8])}。")
    elif result.warnings:
        lines.append("在作为正式成绩使用前，请先复核提取与仲裁提示。")
    else:
        lines.append("各采分点均已完成原文证据核验，建议抽查部分得分题。")

    if manual_context.strip():
        lines.append(f"已纳入阅卷补充说明：{manual_context.strip()[:260]}")
    if result.warnings:
        lines.extend(["", "提示与警告", *[f"- {warning}" for warning in result.warnings]])
    return "\n".join(lines)


def report_score_source_sentence(result: MarkingResult, language: str) -> str:
    engine = str(result.engine or "")
    authority = str((result.audit or {}).get("markingAuthority") or engine)
    effort = str((result.audit or {}).get("reasoningEffort") or "high")
    auth_low = authority.lower()
    is_ai_engine = any(k in auth_low or k in engine.lower() for k in ("api", "kimi", "gemini", "gpt", "codex", "deepseek", "local", "qwen", "precision"))
    if language == "zh":
        if is_ai_engine:
            return f"该分数由 GradeForge 高精度阅卷引擎（{authority}，推理强度 {effort}）按细分采分点台账与证据校验评定；报告撰写阶段不会改动已定分数。"
        return "该分数由评分校验引擎根据原文证据、评分标准与检索到的本地 RAG 规则计算；报告撰写阶段不会修改分数。"
    if is_ai_engine:
        return (
            f"Scores were determined by GradeForge's High-Precision Marking Engine ({authority}, reasoning={effort}) "
            "using atomic mark-point ledgers, verbatim quote verification, and moderator checks. The report stage cannot alter marks."
        )
    return (
        "The score was computed by the deterministic rubric engine from OCR evidence and retrieved RAG memory. "
        "The report-writing stage did not alter the marks."
    )


def resolve_report_language(
    requested: str,
    *,
    subject: str = "",
    manual_context: str = "",
    result: Any = None,
) -> str:
    normalized = (requested or "auto").strip().lower()
    if normalized in {"zh", "zh-cn", "zh-hans", "chinese", "中文"}:
        return "zh"
    if normalized in {"en", "english", "英文"}:
        return "en"

    sample_parts = [subject, manual_context]
    if result is not None:
        sample_parts.extend(doc.text[:1500] for doc in getattr(result, "extractedDocuments", [])[:4])
        sample_parts.extend(item.criteria[:600] for item in getattr(result, "rubric", [])[:8])
    return "zh" if contains_cjk("\n".join(sample_parts)) else "en"


def language_instructions(report_language: str) -> str:
    if report_language == "zh":
        return (
            "Write reasoning and student feedback in concise, high-signal Simplified Chinese (简体中文) — max 1-2 short sentences per item, zero filler. "
            "Preserve exact question numbers, mark codes, formulas, numbers, units, and verbatim quotes."
        )
    return (
        "Write reasoning and student feedback in concise, high-signal English — max 1-2 short sentences per item, zero filler. "
        "Preserve exact question numbers, mark codes, formulas, numbers, units, and verbatim quotes."
    )


def clean_report_text(text: str) -> str:
    raw = str(text or "").strip()
    if has_unclosed_think_block(raw):
        return ""
    cleaned = _CLOSED_THINK_RE.sub("", raw).strip()
    cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    cleaned = re.sub(r"(?m)^#{1,6}\s*", "", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "")
    return cleaned.strip()


def looks_unusable_report_text(text: str) -> bool:
    raw = str(text or "")
    if has_unclosed_think_block(raw):
        return True
    cleaned = clean_report_text(raw)
    if len(cleaned) < 80:
        return True
    if _SCRATCHPAD_MONOLOGUE_RE.search(cleaned):
        return True
    lower = cleaned.lower()
    bad_phrases = (
        "unable to generate",
        "cannot generate",
        "as an ai",
        "i cannot",
        "not enough information to",
        "error report",
    )
    if any(phrase in lower for phrase in bad_phrases):
        return True
    has_en = all(section in lower for section in ("overall judgement", "question-by-question"))
    has_zh = all(section in cleaned for section in ("总体判断", "逐题说明"))
    return not (has_en or has_zh)
