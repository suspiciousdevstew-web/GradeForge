# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional
from .precision import (
    finalize_question_breakdown_item,
    normalize_question_key,
    verifier_row,
    verify_quote_grounding,
)
from .schemas import BreakdownItem, MarkingResult, PrecisionOptions, RubricItem
from .utils import env_flag, env_int, round_half


def _invoke_json_with_repair(
    *,
    prompt: str,
    system_prompt: str,
    question_count: int,
    effort: str,
    images: Optional[list[bytes]],
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
) -> tuple[dict[str, Any], bool, int, dict[str, Any]]:
    tokens_per_q = max(500, env_int("GRADEFORGE_AI_MAX_TOKENS_PER_QUESTION", 1200))
    max_tokens = max(2400, min(12288, tokens_per_q * max(1, question_count)))

    def _call(
        p: str,
        sp: str,
        imgs: Optional[list[bytes]] = None,
        *,
        toks_override: Optional[int] = None,
        effort_override: Optional[str] = None,
    ) -> tuple[str, dict[str, Any]]:
        eff_toks = toks_override if toks_override is not None else max_tokens
        eff_level = effort_override if effort_override is not None else effort
        try:
            return api_caller(
                p,
                system_prompt=sp,
                max_tokens=eff_toks,
                expect_json=True,
                reasoning_effort_override=eff_level,
                images=imgs,
            )
        except TypeError:
            # Backward compatibility for unit test mocks accepting fewer kwargs
            return api_caller(
                p,
                system_prompt=sp,
                max_tokens=eff_toks,
                expect_json=True,
            )

    raw, meta = _call(prompt, system_prompt, images)
    try:
        return parse_json_object(raw), False, len(raw), meta
    except Exception as first_err:
        cleaned_raw = _strip_thinking_and_fences(raw)[:14000]
        if not cleaned_raw.strip():
            # Empty content (e.g. reasoning exhaustion): re-issue the grading prompt concisely at higher token budget
            repair_prompt = (
                "IMPORTANT: Keep internal reasoning concise and output the complete valid JSON object immediately.\n\n"
                f"{prompt}"
            )
            repair_sys = f"{system_prompt} Output a single valid JSON object only."
        else:
            repair_prompt = (
                "Repair the following examiner output into ONE valid JSON object only without prose or markdown fences:\n\n"
                f"Broken output:\n{cleaned_raw}\n\nParser error: {first_err}"
            )
            repair_sys = "Return valid JSON only."
        repaired_raw, meta2 = _call(
            repair_prompt,
            repair_sys,
            None,
            toks_override=max(6144, max_tokens),
            effort_override="low",
        )
        merged_meta = dict(meta)
        u1 = meta.get("usage") or {}
        u2 = meta2.get("usage") or {}
        if u1 or u2:
            merged_meta["usage"] = {
                k: int(u1.get(k, 0) or 0) + int(u2.get(k, 0) or 0)
                for k in ("inputTokens", "outputTokens", "reasoningTokens", "totalTokens")
            }
        return parse_json_object(repaired_raw), True, len(raw) + len(repaired_raw), merged_meta


def payload_to_breakdown(
    *,
    payload: dict[str, Any],
    question_contexts: list[dict[str, Any]],
    student_text: str,
    verifier_result: MarkingResult,
    precision: Optional[PrecisionOptions] = None,
    parent_show_that_penalized: Optional[set[str]] = None,
) -> tuple[list[BreakdownItem], list[str]]:
    prec = precision or PrecisionOptions()
    rows_payload = _payload_rows(payload)
    if not rows_payload:
        raise RuntimeError("AI response JSON did not include a non-empty breakdown list.")

    by_question = {
        normalize_question_key(row.get("questionNumber")): row
        for row in rows_payload
        if isinstance(row, dict) and row.get("questionNumber") is not None
    }
    warnings: list[str] = []
    rows: list[BreakdownItem] = []

    expected_keys = {normalize_question_key(c.get("questionNumber")) for c in question_contexts}
    same_length = len(rows_payload) == len(question_contexts)
    penalized_parents = parent_show_that_penalized if parent_show_that_penalized is not None else set()

    for index, raw_ctx in enumerate(question_contexts):
        ctx = _ensure_rich_context(raw_ctx)
        question_number = str(ctx["questionNumber"])
        norm_q = normalize_question_key(question_number)
        row_payload = by_question.get(norm_q)
        if row_payload is None and index < len(rows_payload) and isinstance(rows_payload[index], dict):
            cand_row = rows_payload[index]
            cand_key = normalize_question_key(cand_row.get("questionNumber"))
            looks_like_point_row = (
                "pointId" in cand_row
                and "questionNumber" not in cand_row
                and "pointLedger" not in cand_row
            )
            # Only align positionally if counts match 1:1 or cand_row isn't claiming a different question in this batch
            # and never misalign an inner PointDecision dict or a ledger-less fallback on a multi-point question.
            if not looks_like_point_row and (same_length or not cand_key or cand_key not in expected_keys):
                if same_length or len(question_contexts) == 1:
                    is_multi_pt_q = len(getattr(ctx.get("rubricItem"), "atomicPoints", None) or []) >= 2
                    has_ledger = isinstance(cand_row.get("pointLedger"), list) and len(cand_row.get("pointLedger") or []) > 0
                    if is_multi_pt_q and not has_ledger and not cand_key:
                        row_payload = None
                    else:
                        row_payload = cand_row
                        warnings.append(f"AI did not label Q{question_number} verbatim; aligned by paper order.")

        if row_payload is None:
            warnings.append(f"AI omitted Q{question_number}; conservative fallback row was used.")
            rows.append(fallback_row_for_context(ctx, verifier_result))
            continue

        item_row, item_warnings = finalize_question_breakdown_item(
            raw_row=row_payload,
            context=ctx,
            full_student_text=student_text,
            precision=prec,
            verifier_item=verifier_row(question_number, verifier_result),
            parent_show_that_penalized=penalized_parents,
        )
        rows.append(item_row)
        warnings.extend(item_warnings)

    return rows, warnings


def _ensure_rich_context(ctx: dict[str, Any]) -> dict[str, Any]:
    if "rubricItem" in ctx:
        return ctx
    from .precision import decompose_rubric_item

    item = decompose_rubric_item(
        RubricItem(
            questionNumber=str(ctx.get("questionNumber", "1")),
            maxQuestionMarks=float(ctx.get("maxQuestionMarks", 1.0)),
            criteria=str(ctx.get("criteria", "")),
            rejectedTerms=list(ctx.get("rejectedTerms") or []),
            markCodes=list(ctx.get("markCodes") or []),
        )
    )
    enriched = dict(ctx)
    enriched["rubricItem"] = item
    return enriched


def fallback_row_for_context(context: dict[str, Any], verifier_result: MarkingResult) -> BreakdownItem:
    question_number = str(context["questionNumber"])
    return BreakdownItem(
        questionNumber=question_number,
        marks=0.0,
        maxQuestionMarks=float(context["maxQuestionMarks"]),
        scannedAnswer=str(context.get("studentAnswerEvidence") or "")[:600],
        reasoning="AI grading response was unavailable for this sub-question; flagged for human review instead of rigid keyword scoring.",
        studentComment="Flagged for quick manual check (AI response unavailable).",
        confidence=0.25,
        evidence=[],
        retrievedRules=list(context.get("retrievedRules") or []),
        reviewFlag=True,
        reviewReasons=["AI fallback"],
    )


def reconcile_with_verifier(
    *,
    breakdown: list[BreakdownItem],
    verifier_result: MarkingResult,
    student_text: str,
) -> tuple[list[BreakdownItem], list[str], list[str]]:
    """Enforce blank-script zero guard and optional upward verifier reconciliation."""
    warnings: list[str] = []
    reconciled: list[str] = []
    allow_upward = env_flag("GRADEFORGE_STRICT_ALLOW_UPWARD_RECONCILIATION", default=False)
    updated: list[BreakdownItem] = []

    for row in breakdown:
        verifier = verifier_row(row.questionNumber, verifier_result)
        if verifier is None:
            updated.append(row)
            continue

        has_grounded_ev = any(verify_quote_grounding(ev, student_text) for ev in row.evidence)
        if not student_text.strip() and not str(row.scannedAnswer or "").strip() and row.marks > 0:
            row = row.model_copy(
                update={
                    "marks": 0.0,
                    "reasoning": f"{row.reasoning} Clamped to 0 because student script text is empty.",
                    "reviewFlag": True,
                }
            )
            reconciled.append(row.questionNumber)
        elif allow_upward and row.marks <= 0 and verifier.marks > 0 and len(verifier.evidence) >= 2:
            conservative_mark = min(row.maxQuestionMarks, verifier.marks if has_grounded_ev else round_half(verifier.marks * 0.75))
            if conservative_mark > row.marks:
                row = row.model_copy(
                    update={
                        "marks": conservative_mark,
                        "evidence": row.evidence or verifier.evidence[:8],
                        "confidence": round(min(max(row.confidence, 0.35), 0.75), 2),
                        "reasoning": (
                            f"{row.reasoning} Reconciled upward to {conservative_mark:g}/{row.maxQuestionMarks:g} "
                            f"from verifier keyword matches ({', '.join(verifier.evidence[:5])})."
                        ),
                        "reviewFlag": True,
                    }
                )
                reconciled.append(row.questionNumber)
                warnings.append(f"Q{row.questionNumber} reconciled upward with verifier evidence; review required.")
        elif row.marks <= 0 and verifier.marks >= max(1.5, row.maxQuestionMarks * 0.5) and len(verifier.evidence) >= 2:
            warnings.append(
                f"Q{row.questionNumber}: GPT awarded 0 while lexical pre-check matched {len(verifier.evidence)} keyword(s); "
                "kept strict GPT score (check for Reject/command-word reason)."
            )
        updated.append(row)

    return updated, warnings, reconciled


def _strip_thinking_and_fences(raw: str) -> str:
    """Remove <think>/<reasoning> blocks and markdown code fences without harming JSON payload."""
    text = str(raw or "").strip()
    text = re.sub(r"<(?:think|reasoning|thought)\b[^>]*>.*?</(?:think|reasoning|thought)>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    m_unclosed = re.search(r"<(?:think|reasoning|thought)\b[^>]*>", text, flags=re.IGNORECASE)
    if m_unclosed:
        m_json_start = re.search(r'\{\s*"(?:breakdown|segments|moderated)"\s*:', text[m_unclosed.start() :])
        if m_json_start:
            text = text[m_unclosed.start() + m_json_start.start() :].strip()
        else:
            text = text[: m_unclosed.start()].strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```\s*$", "", text)
    return text.strip()


_JSON_NEXT_KEY_RE = re.compile(r'"[A-Za-z_][A-Za-z0-9_]{0,60}"\s*:')


def _looks_like_next_json_key(text: str, pos: int) -> bool:
    return bool(_JSON_NEXT_KEY_RE.match(text, pos))


def _sanitize_llm_json(text: str) -> str:
    """Fix unescaped LaTeX backslashes, inner unescaped quotes, raw newlines inside strings, missing field commas, comments, and trailing commas."""
    if not text:
        return ""
    out: list[str] = []
    in_str = False
    str_is_key = False
    last_sig_outside = ""
    ended_value_outside = False
    saw_newline_since_sig = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_str:
            if ch == "\\":
                if i + 1 < n:
                    nxt = text[i + 1]
                    if nxt in {'"', "\\", "/", "b", "f", "n", "r", "t"}:
                        out.append("\\" + nxt)
                        i += 2
                        continue
                    if nxt == "u" and i + 5 < n and all(c in "0123456789abcdefABCDEF" for c in text[i + 2 : i + 6]):
                        out.append(text[i : i + 6])
                        i += 6
                        continue
                out.append("\\\\")
                i += 1
                continue
            if ch == '"':
                j = i + 1
                while j < n and text[j] in (" ", "\t"):
                    j += 1
                is_closing = False
                if j >= n:
                    is_closing = True
                elif str_is_key:
                    k = j
                    while k < n and text[k] in (" ", "\t", "\r", "\n"):
                        k += 1
                    is_closing = k < n and text[k] == ":"
                else:
                    nxt_ch = text[j]
                    if nxt_ch in {",", "}", "]"}:
                        is_closing = True
                    elif nxt_ch in ("\r", "\n"):
                        k = j
                        while k < n and text[k] in (" ", "\t", "\r", "\n"):
                            k += 1
                        if k >= n or text[k] in {",", "}", "]", "{"} or _looks_like_next_json_key(text, k):
                            is_closing = True
                if not is_closing:
                    out.append('\\"')
                    i += 1
                    continue
                in_str = False
                last_sig_outside = '"'
                ended_value_outside = not str_is_key
                saw_newline_since_sig = False
                out.append(ch)
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif ord(ch) < 0x20:
                out.append(" ")
            else:
                out.append(ch)
            i += 1
            continue

        # Outside string literal: strip // and /* */ comments
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            saw_newline_since_sig = True
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end_c = text.find("*/", i + 2)
            i = n if end_c < 0 else end_c + 2
            continue
        if ch in ("\n", "\r"):
            saw_newline_since_sig = True
            out.append(ch)
            i += 1
            continue
        if ch in (" ", "\t"):
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            if ended_value_outside and saw_newline_since_sig and _looks_like_next_json_key(text, i):
                out.append(",")
                last_sig_outside = ","
            in_str = True
            str_is_key = last_sig_outside in {"", "{", ","}
            ended_value_outside = False
            saw_newline_since_sig = False
            out.append(ch)
            i += 1
            continue
        if ch == "{" and ended_value_outside and saw_newline_since_sig:
            out.append(",")
            last_sig_outside = ","
        out.append(ch)
        last_sig_outside = ch
        saw_newline_since_sig = False
        if ch in {"}", "]"} or ch.isalnum():
            ended_value_outside = True
        else:
            ended_value_outside = False
        i += 1

    cleaned = "".join(out)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    cleaned = re.sub(r"\}\s*\{", "},{", cleaned)
    cleaned = re.sub(r"(?<=[:\[,])\s*\bNone\b", " null", cleaned)
    cleaned = re.sub(r"(?<=[:\[,])\s*\bTrue\b", " true", cleaned)
    cleaned = re.sub(r"(?<=[:\[,])\s*\bFalse\b", " false", cleaned)
    cleaned = re.sub(r"(?<=[:\[,])\s*\b(?:NaN|undefined)\b", " null", cleaned)
    return cleaned.strip()


def _wrap_json_value(val: Any) -> Optional[dict[str, Any]]:
    if isinstance(val, dict):
        return val
    if isinstance(val, list) and val:
        first = next((el for el in val if isinstance(el, dict)), None)
        if first is not None:
            is_inner_point_list = (
                "pointId" in first
                and "questionNumber" not in first
                and "pointLedger" not in first
            )
            if not is_inner_point_list and (
                "questionNumber" in first
                or "pointLedger" in first
                or ("marks" in first and "pointId" not in first)
            ):
                return {"breakdown": val}
            if "segmentId" in first or "trueQuestions" in first:
                return {"segments": val}
            if "action" in first or "moderatorNote" in first:
                return {"moderated": val}
    return None


def _scan_and_merge_json_objects(text: str) -> Optional[dict[str, Any]]:
    """Scan all valid JSON objects/arrays in prose via JSONDecoder.raw_decode and merge multi-object streams."""
    decoder = json.JSONDecoder()
    objs: list[dict[str, Any]] = []
    n = len(text)
    idx = 0
    while idx < n:
        pos_b = text.find("{", idx)
        pos_a = text.find("[", idx)
        cands = [p for p in (pos_b, pos_a) if p >= 0]
        if not cands:
            break
        start_p = min(cands)
        try:
            decoded, end_p = decoder.raw_decode(text, start_p)
        except json.JSONDecodeError:
            idx = start_p + 1
            continue
        wrapped = _wrap_json_value(decoded)
        if wrapped is not None:
            objs.append(wrapped)
        idx = max(start_p + 1, end_p)

    if not objs:
        return None

    for container_key in ("breakdown", "questions", "segments", "moderated"):
        merged_items: list[Any] = []
        extra_meta: dict[str, Any] = {}
        for o in objs:
            lst = o.get(container_key)
            if isinstance(lst, list) and lst:
                merged_items.extend(lst)
                for k, v in o.items():
                    if k != container_key and v:
                        extra_meta.setdefault(k, v)
        if merged_items:
            return {container_key: merged_items, **extra_meta}

    q_dicts = [o for o in objs if "questionNumber" in o or "pointLedger" in o]
    if q_dicts:
        return {"breakdown": q_dicts}
    seg_dicts = [o for o in objs if "segmentId" in o or "trueQuestions" in o]
    if seg_dicts:
        return {"segments": seg_dicts}
    mod_dicts = [o for o in objs if "action" in o or "moderatorNote" in o]
    if mod_dicts:
        return {"moderated": mod_dicts}
    if len(objs) == 1:
        return objs[0]
    return max(objs, key=lambda d: len(json.dumps(d, ensure_ascii=False)))


def _salvage_truncated_json(text: str) -> Optional[dict[str, Any]]:
    """Extract all completed top-level elements from a truncated breakdown/questions/segments/moderated array."""
    decoder = json.JSONDecoder()
    for key in ("breakdown", "questions", "segments", "moderated"):
        m_key = re.search(rf'"{key}"\s*:\s*\[', text)
        if not m_key:
            continue
        pos = m_key.end()
        salvaged: list[dict[str, Any]] = []
        n = len(text)
        while pos < n:
            b_idx = text.find("{", pos)
            if b_idx < 0:
                break
            try:
                elem, end_pos = decoder.raw_decode(text, b_idx)
                if isinstance(elem, dict):
                    salvaged.append(elem)
                pos = max(b_idx + 1, end_pos)
            except json.JSONDecodeError:
                # Truncated inside the current top-level array element; stop so nested child dicts aren't promoted
                break
        if salvaged:
            return {key: salvaged}
    return None


def parse_json_object(raw: str) -> dict[str, Any]:
    cleaned = _strip_thinking_and_fences(raw)
    if not cleaned:
        raise ValueError("Could not parse a JSON object from AI output (empty response).")

    # Test fenced code blocks explicitly first if embedded inside prose
    fenced_blocks = re.findall(r"```(?:json)?\s*([\s\S]*?)```", str(raw or ""), flags=re.IGNORECASE)
    candidates = [*fenced_blocks, cleaned] if fenced_blocks else [cleaned]

    for cand in candidates:
        for variant in (cand.strip(), _sanitize_llm_json(cand.strip())):
            if not variant:
                continue
            try:
                parsed = json.loads(variant)
                wrapped = _wrap_json_value(parsed)
                if wrapped is not None:
                    return wrapped
            except json.JSONDecodeError:
                pass
            salvaged = _salvage_truncated_json(variant)
            if salvaged is not None:
                return salvaged
            scanned = _scan_and_merge_json_objects(variant)
            if scanned is not None:
                return scanned

    raise ValueError("Could not parse a JSON object from AI output.")


def _payload_rows(payload: dict[str, Any]) -> list[Any]:
    for key in ("breakdown", "questions", "items", "results"):
        val = payload.get(key)
        if isinstance(val, list) and val:
            return val
    return []
