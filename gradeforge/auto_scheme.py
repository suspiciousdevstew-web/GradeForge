# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional, Sequence

from .ai import choose_provider
from .api_catalog import is_deepseek_vision_model
from .api_config import call_api_chat
from .auto_scheme_parser import (
    OFFICIAL_PLATFORM_MARKING_GUIDANCE,
    detect_paper_exam_board,
    extract_paper_problem_context,
)
from .gen_json_repair import _invoke_json_with_repair
from .gen_reorg_and_batches import (
    _compress_exam_page_for_cloud_vision,
    _compress_image_for_gemini,
    _prepare_image_for_local_vlm,
)
from .mark_budget import _partition_budget_across_weights
from .precision_rubric import (
    COMMAND_WORD_PATTERNS,
    NUMBER_TOKEN_RE,
    _extract_required_units_safely,
    main_question_prefix,
    normalize_question_key,
)
from .rubric import parse_rubric
from .rubric_cache import _annotate_compiled_rubric
from .schemas import AtomicMarkPoint, ExtractedDocument, RubricItem
from .utils import round_half


@dataclass
class SynthesizedSchemeOutput:
    """Result returned by autonomous mark-scheme synthesis when no mark scheme is uploaded."""

    mark_scheme_document: ExtractedDocument
    rubric: list[RubricItem]
    resolved_max_marks: float
    mark_scheme_source: Literal["autonomous_ai", "autonomous_deterministic"]
    total_marks_source: str
    warnings: list[str] = field(default_factory=list)


_VALID_POINT_CODE_RE = re.compile(r"^(?:d{1,2}M|M|A|B|SC|R|E|C)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?$", re.IGNORECASE)
_VISION_PROVIDERS = {
    "gemini",
    "chatgpt",
    "openai",
    "openrouter",
    "local_vlm",
    "kimi",
    "moonshot",
    "vsapi",
    "anthropic",
    "openai-compatible",
}


__all__ = [
    "OFFICIAL_PLATFORM_MARKING_GUIDANCE",
    "SynthesizedSchemeOutput",
    "detect_paper_exam_board",
    "extract_paper_problem_context",
    "synthesize_autonomous_mark_scheme",
    "synthesize_deterministic_fallback_scheme",
]


def _clean_point_code(raw_code: Any, fallback_prefix: str = "B", weight: float = 1.0) -> tuple[str, Literal["M", "A", "B", "LOR"]]:
    raw = re.sub(r"\s+", "", str(raw_code or "").strip())
    if _VALID_POINT_CODE_RE.match(raw):
        up = raw.upper()
        if re.match(r"^D*M", up):
            return raw, "M"
        if up.startswith("A"):
            return raw, "A"
        if up.startswith(("R", "E", "C", "LOR")):
            return raw, "LOR"
        return raw, "B"
    pts_int = max(1, int(round(max(0.5, float(weight or 1.0)))))
    pref = fallback_prefix if fallback_prefix in {"M", "A", "B"} else "B"
    mtype: Literal["M", "A", "B", "LOR"] = "M" if pref == "M" else ("A" if pref == "A" else "B")
    return f"{pref}{pts_int}", mtype


def _detect_command_word(text: str) -> str:
    for pattern, label in COMMAND_WORD_PATTERNS:
        if re.search(pattern, text or ""):
            return label
    return "General"


def _is_provider_ready(provider: dict[str, Any]) -> bool:
    if not isinstance(provider, dict):
        return False
    if "mode" in provider:
        return provider.get("mode") == "api" and bool(provider.get("apiKey") or provider.get("configured"))
    model_val = str(provider.get("model") or "").strip()
    if not model_val or model_val == "missing-api-key":
        return False
    if provider.get("id") == "local-vlm" and not provider.get("localVlmReady"):
        return False
    return True


def _select_synthesis_page_images(
    page_images: Sequence[bytes],
    provider_name: str,
    model_name: str,
    max_pages: int = 8,
) -> list[bytes]:
    """Attach compressed page images when the active model supports vision."""
    prov = (provider_name or "").strip().lower()
    vision_ok = prov in _VISION_PROVIDERS or (prov == "deepseek" and is_deepseek_vision_model(model_name))
    if not vision_ok:
        return []

    selected = [b for b in list(page_images or [])[:max_pages] if b]
    compressed: list[bytes] = []
    for img in selected:
        if prov == "gemini":
            compressed.append(_compress_image_for_gemini(img, high_detail=False))
        elif prov == "local_vlm":
            compressed.append(_prepare_image_for_local_vlm(img))
        else:
            compressed.append(_compress_exam_page_for_cloud_vision(img))
    return [b for b in compressed if b]


def _select_batch_page_images(
    all_page_images: Sequence[bytes],
    batch_qs: Sequence[dict[str, Any]],
    provider_name: str,
    model_name: str,
    *,
    max_pages: int = 6,
) -> list[bytes]:
    if not all_page_images:
        return []
    page_idxs = sorted(
        {
            int(i)
            for q in batch_qs
            for i in (q.get("pageIdxs") or [])
            if isinstance(i, int) and 0 <= int(i) < len(all_page_images)
        }
    )
    scoped = [all_page_images[i] for i in page_idxs] if page_idxs else list(all_page_images)
    return _select_synthesis_page_images(scoped, provider_name, model_name, max_pages=max_pages)


def _partition_questions_for_batches(parsed_questions: Sequence[dict[str, Any]], max_subq_per_batch: int = 8) -> list[list[dict[str, Any]]]:
    if len(parsed_questions) <= max_subq_per_batch:
        return [list(parsed_questions)] if parsed_questions else []
    by_main: list[list[dict[str, Any]]] = []
    cur_main = None
    for q in parsed_questions:
        mq = main_question_prefix(q["questionNumber"])
        if not by_main or mq != cur_main:
            by_main.append([q])
            cur_main = mq
        else:
            by_main[-1].append(q)

    batches: list[list[dict[str, Any]]] = []
    cur_batch: list[dict[str, Any]] = []
    cur_main_cnt = 0
    for grp in by_main:
        if cur_batch and (len(cur_batch) + len(grp) > max_subq_per_batch or cur_main_cnt >= 3):
            batches.append(cur_batch)
            cur_batch = []
            cur_main_cnt = 0
        cur_batch.extend(grp)
        cur_main_cnt += 1
    if cur_batch:
        batches.append(cur_batch)
    return batches


def _build_synthesis_prompts(
    *,
    subject: str,
    paper_title: str,
    problem_context: dict[str, Any],
    batch_questions: Sequence[dict[str, Any]],
    user_max_marks: float,
    user_max_marks_explicit: bool,
    board_profile: str = "auto",
    marker_specs_text: str = "",
    manual_context: str = "",
) -> tuple[str, str]:
    board_guidance = OFFICIAL_PLATFORM_MARKING_GUIDANCE.get(board_profile, OFFICIAL_PLATFORM_MARKING_GUIDANCE["auto"])
    system_prompt = (
        "You are a senior Chief Examiner (Edexcel / Cambridge CAIE / IB / AP) writing an official, "
        "mathematically and scientifically rigorous Mark Scheme directly from an exam paper.\n"
        f"{board_guidance}\n"
        "CRITICAL RULES:\n"
        "1. Solve every question independently and rigorously FIRST. Never trust student answers.\n"
        "2. Output EXACTLY the questionNumber values listed in the Question Skeleton — do not invent extra question numbers, "
        "rename sub-parts, or emit cover/periodic-table text.\n"
        "3. Strictly honour every [LOCKED: X marks] and [SHARED GROUP ...: split M marks] constraint.\n"
        "4. Decompose each sub-question into atomic mark points summing to maxQuestionMarks using authentic pointCodes "
        "(`M1`, `dM1`, `A1`, `A1ft`, `A1*`, `B1`, `SC1`), exact numerical/algebraic answers, `acceptedVariants`, `requiredUnits`, and `sigFigs`.\n"
        "5. Keep `workedSolution` concise (<= 140 chars showing key equation/final value) so the JSON stays compact and complete.\n"
        "6. When page images are attached, treat them as AUTHORITATIVE over 1D OCR text for all mathematical expressions, stacked fractions, exponents (`x^2` vs `x^3`), symbols (`π` vs `x`, `(1/2)x` vs `1/x`), diagrams/graphs, and `[k]` mark brackets.\n"
        "7. For 'Show that' / trigonometric or algebraic identity proofs, formulate `M1` method criteria and `acceptedVariants` so any mathematically valid algebraic/trigonometric derivation route (e.g. via `sin/cos`, `tan`, or `sec/cosec/cot` identities) earns full method credit provided it legitimately reaches the given result without circular reasoning.\n"
        "8. Output strictly valid JSON only."
    )

    lines: list[str] = [
        f"Subject: {subject}",
        f"Paper Title: {paper_title}",
        f"Exam Board Guidance Profile: {board_profile}",
    ]
    if marker_specs_text.strip():
        lines.append(f"\n--- UPLOADED MARKING GUIDANCE / EXAMINER STANDARDIZATION NOTES ---\n{marker_specs_text.strip()[:4500]}")
    if manual_context.strip():
        lines.append(f"\n--- TEACHER NOTES ---\n{manual_context.strip()[:1500]}")

    shared_budgets = problem_context.get("sharedGroupBudgets") or {}
    printed_marks = problem_context.get("printedSubqMarks") or {}
    main_totals = problem_context.get("mainTotals") or {}
    batch_mains = {main_question_prefix(q["questionNumber"]) for q in batch_questions}

    if problem_context.get("declaredPaperMax"):
        lines.append(f"Paper Total Marks: {problem_context['declaredPaperMax']:g}")
    relevant_totals = {k: v for k, v in main_totals.items() if k in batch_mains}
    if relevant_totals:
        lines.append("Main-Question Totals: " + ", ".join(f"Q{k}={v:g}" for k, v in relevant_totals.items()))
    relevant_shared = {
        k: v for k, v in shared_budgets.items()
        if any(main_question_prefix(q["questionNumber"]) == main_question_prefix(k) for q in batch_questions)
    }
    if relevant_shared:
        lines.append("Shared Sub-Part Groups (MUST sum to group total): " + ", ".join(f"{k}={v:g}" for k, v in relevant_shared.items()))
    if user_max_marks_explicit and not batch_questions:
        lines.append(f"Teacher Specified Total Max Marks: {user_max_marks:g}")

    if batch_questions:
        lines.append("\nLocked Question Skeleton (USE THESE EXACT questionNumber KEYS):")
        for q in batch_questions:
            qn = q["questionNumber"]
            nk = normalize_question_key(qn)
            if nk in printed_marks:
                tag = f"[LOCKED: {printed_marks[nk]:g} marks]"
            else:
                shared_match = next((p for p in shared_budgets if nk.startswith(p)), None)
                if shared_match:
                    tag = f"[SHARED GROUP {shared_match.upper()}: split {shared_budgets[shared_match]:g} marks]"
                else:
                    tag = "[ESTIMATE MARKS FROM STEPS]"
            lines.append(f"- {qn} {tag}: {str(q.get('stem') or '')[:260]}")

    prob_text = str(problem_context.get("problemText") or "")
    if batch_questions and len(prob_text) > 5500 and len(problem_context.get("parsedQuestions") or []) > len(batch_questions):
        excerpt = "\n".join(
            f"{q['questionNumber']}: {q.get('stem', '')}" for q in batch_questions
        )
        lines.append(f"\n--- TARGET QUESTIONS TEXT ---\n{excerpt[:12000]}")
    else:
        lines.append(f"\n--- PAPER CONTENT ---\n{prob_text[:18000] or '(See attached page images)'}")

    lines.append(
        "\nReturn ONLY valid JSON matching:\n"
        "{\n"
        '  "examBoard": "Edexcel | Cambridge | AP | IB | General",\n'
        '  "questions": [\n'
        "    {\n"
        '      "questionNumber": "1(A)",\n'
        '      "questionText": "short stem summary",\n'
        '      "maxQuestionMarks": 1,\n'
        '      "commandWord": "State / Define",\n'
        '      "markSchemePoints": [\n'
        "        {\n"
        '          "pointCode": "B1",\n'
        '          "marks": 1,\n'
        '          "pointType": "B",\n'
        '          "criteria": "exact answer/step",\n'
        '          "acceptedVariants": ["equiv1"],\n'
        '          "requiredUnits": [],\n'
        '          "sigFigs": null\n'
        "        }\n"
        "      ],\n"
        '      "workedSolution": "concise derivation & final answer"\n'
        "    }\n"
        "  ]\n"
        "}"
    )
    return system_prompt, "\n".join(lines)


def _format_canonical_mark_scheme_text(items: Sequence[RubricItem], *, source_label: str, total_max: float) -> str:
    """Serialize synthesized RubricItems cleanly into readable exam-board mark scheme text."""
    lines = [
        f"Autonomous Mark Scheme ({source_label})",
        f"Maximum Mark: {total_max:g}",
        "",
    ]
    for it in items:
        mk_word = "mark" if abs(it.maxQuestionMarks - 1.0) <= 1e-6 else "marks"
        lines.append(f"Q{it.questionNumber} [{it.maxQuestionMarks:g} {mk_word}]")
        for pt in it.atomicPoints:
            code = pt.markCode or "B1"
            suffix_parts: list[str] = []
            if pt.acceptedEquivalents:
                suffix_parts.append("accept " + " / ".join(pt.acceptedEquivalents[:4]))
            if pt.examinerNote:
                suffix_parts.append(pt.examinerNote)
            if pt.requiredUnits:
                suffix_parts.append(f"units: {', '.join(pt.requiredUnits)}")
            extra = f" ({'; '.join(suffix_parts)})" if suffix_parts else ""
            lines.append(f"  {code} [{pt.maxMarks:g}]: {pt.requirement}{extra}")
        worked = str((it.scoringMeta or {}).get("workedSolution") or "").strip()
        if worked:
            lines.append(f"  Worked solution: {worked}")
        lines.append("")
    return "\n".join(lines).strip()


def _reconcile_atomic_points_to_budget(
    points: list[AtomicMarkPoint],
    target_marks: float,
) -> list[AtomicMarkPoint]:
    if not points:
        return []
    cur_sum = sum(float(p.maxMarks or 0.0) for p in points)
    if abs(cur_sum - target_marks) <= 1e-6:
        return points
    if len(points) == 1:
        code, mtype = _clean_point_code(points[0].markCode, points[0].markType, target_marks)
        return [points[0].model_copy(update={"maxMarks": round(target_marks, 2), "markCode": code, "markType": mtype})]
    if target_marks < 0.5 * len(points) and len(points) > 1:
        kept = points[: max(1, int(round(target_marks)))]
        weights = [max(0.5, float(p.maxMarks or 1.0)) for p in kept]
        shares = _partition_budget_across_weights(target_marks, weights)
        return [pt.model_copy(update={"maxMarks": round(sh, 2)}) for pt, sh in zip(kept, shares)]
    weights = [max(0.5, float(p.maxMarks or 1.0)) for p in points]
    shares = _partition_budget_across_weights(target_marks, weights)
    return [pt.model_copy(update={"maxMarks": round(sh, 2)}) for pt, sh in zip(points, shares)]


def _raw_question_dict_to_rubric_item(
    raw_q: dict[str, Any],
    *,
    q_num: str,
    parsed_by_norm: dict[str, dict[str, Any]],
    printed_subq_marks: dict[str, float],
) -> RubricItem:
    nk = normalize_question_key(q_num)
    q_text = re.sub(r"\s+", " ", str(raw_q.get("questionText") or parsed_by_norm.get(nk, {}).get("stem") or "")).strip()
    raw_pts = raw_q.get("markSchemePoints") or []
    atomic_points: list[AtomicMarkPoint] = []
    sig_fig_strs: list[str] = []
    all_variants: list[str] = []
    all_units: list[str] = []

    for p_idx, rp in enumerate(raw_pts, start=1):
        if not isinstance(rp, dict):
            continue
        crit = re.sub(r"\s+", " ", str(rp.get("criteria") or "")).strip()
        if not crit:
            continue
        p_marks = max(0.5, round_half(float(rp.get("marks") or 1.0)))
        p_code, m_type = _clean_point_code(rp.get("pointCode"), str(rp.get("pointType") or "B"), p_marks)
        pid = str(rp.get("pointId") or f"{nk}_{p_code}_{p_idx}").strip()
        variants = [str(v).strip() for v in (rp.get("acceptedVariants") or []) if str(v).strip()][:6]
        deps = [str(d).strip() for d in (rp.get("dependsOn") or []) if str(d).strip()]
        units = [str(u).strip() for u in (rp.get("requiredUnits") or []) if str(u).strip()] or _extract_required_units_safely(crit)
        req_nums = list(dict.fromkeys(NUMBER_TOKEN_RE.findall(crit)[:6]))
        sf = rp.get("sigFigs")
        if isinstance(sf, (int, float)) and 1 <= int(sf) <= 8:
            sig_fig_strs.append(f"{int(sf)} s.f.")

        notes: list[str] = []
        if deps:
            notes.append(f"dep on {', '.join(deps)}")
        ft_rule = str(rp.get("followThroughRule") or "").strip()
        if ft_rule:
            notes.append(f"ft: {ft_rule}")
        if rp.get("exactOnly"):
            notes.append("exact form required")
        if rp.get("strictConclusionRequired") or p_code.upper().endswith("*") or re.search(r"\bshow\s+that\b|\bprove\b", q_text, re.IGNORECASE):
            notes.append("explicit conclusion required")

        for v in variants:
            if v not in all_variants:
                all_variants.append(v)
        for u in units:
            if u not in all_units:
                all_units.append(u)

        atomic_points.append(
            AtomicMarkPoint(
                pointId=pid,
                markCode=p_code,
                markType=m_type,
                requirement=crit,
                examinerNote="; ".join(notes),
                maxMarks=p_marks,
                acceptedEquivalents=variants,
                requiredNumbers=req_nums,
                requiredUnits=units,
            )
        )

    raw_max_q = float(raw_q.get("maxQuestionMarks") or 0.0)
    if nk in printed_subq_marks:
        max_q = printed_subq_marks[nk]
    elif raw_max_q > 0:
        max_q = round_half(raw_max_q)
    elif atomic_points:
        max_q = round_half(sum(p.maxMarks for p in atomic_points))
    else:
        max_q = 1.0

    if not atomic_points:
        code, mtype = _clean_point_code("", "B" if max_q <= 1.5 else "M", max_q)
        crit = str(raw_q.get("workedSolution") or q_text or f"Correct answer to Question {q_num}").strip()
        all_units = _extract_required_units_safely(crit)
        atomic_points = [
            AtomicMarkPoint(
                pointId=f"{nk}_{code}",
                markCode=code,
                markType=mtype,
                requirement=crit,
                maxMarks=max_q,
                requiredUnits=all_units,
            )
        ]

    atomic_points = _reconcile_atomic_points_to_budget(atomic_points, max_q)
    criteria_summary = " ; ".join(f"{pt.markCode}: {pt.requirement}" for pt in atomic_points)
    keywords = list(dict.fromkeys(NUMBER_TOKEN_RE.findall(criteria_summary)[:8]))
    cmd_word = str(raw_q.get("commandWord") or "").strip() or _detect_command_word(q_text)
    scoring_meta: dict[str, Any] = {
        "mode": "independent_points",
        "max_pairs": None,
        "allow_unambiguous_spelling": True,
        "synthesized": True,
        "workedSolution": str(raw_q.get("workedSolution") or "").strip(),
        "commonPitfalls": str(raw_q.get("commonPitfalls") or "").strip(),
        "topic": str(raw_q.get("topic") or "").strip(),
    }
    pq_entry = parsed_by_norm.get(nk)
    if pq_entry and pq_entry.get("pageIdxs"):
        scoring_meta["pageIdxs"] = [int(i) for i in pq_entry["pageIdxs"] if isinstance(i, int) and i >= 0]
    return RubricItem(
        questionNumber=q_num,
        maxQuestionMarks=max_q,
        criteria=criteria_summary,
        keywords=keywords,
        markCodes=list(dict.fromkeys(pt.markCode for pt in atomic_points if pt.markCode)),
        acceptedVariants=all_variants[:10],
        requiredUnits=all_units[:8],
        requiredNumbers=list(dict.fromkeys(NUMBER_TOKEN_RE.findall(criteria_summary)[:8])),
        commandWord=cmd_word,
        questionStem=q_text,
        sigFigRequirement=sig_fig_strs[0] if sig_fig_strs else "",
        scoringMeta=scoring_meta,
        atomicPoints=atomic_points,
    )


def _update_item_marks(item: RubricItem, new_marks: float) -> RubricItem:
    new_pts = _reconcile_atomic_points_to_budget(list(item.atomicPoints), new_marks)
    return item.model_copy(
        update={
            "maxQuestionMarks": new_marks,
            "atomicPoints": new_pts,
            "markCodes": list(dict.fromkeys(p.markCode for p in new_pts if p.markCode)),
            "criteria": " ; ".join(f"{p.markCode}: {p.requirement}" for p in new_pts),
        }
    )


def _compile_synthesized_payload(
    *,
    payload: dict[str, Any],
    problem_context: dict[str, Any],
    user_max_marks: float,
    user_max_marks_explicit: bool,
    source_label: str,
) -> tuple[list[RubricItem], str, float, str]:
    raw_questions: Any = None
    if isinstance(payload, dict):
        raw_questions = payload.get("questions") or payload.get("breakdown") or payload.get("items")
    if not isinstance(raw_questions, list) or not raw_questions:
        return [], "", 0.0, "empty"

    parsed_qs = list(problem_context.get("parsedQuestions") or [])
    parsed_by_norm = {normalize_question_key(q["questionNumber"]): q for q in parsed_qs}
    printed_subq_marks: dict[str, float] = dict(problem_context.get("printedSubqMarks") or {})
    shared_group_budgets: dict[str, float] = dict(problem_context.get("sharedGroupBudgets") or {})
    main_totals: dict[str, float] = dict(problem_context.get("mainTotals") or {})
    declared_paper_max: Optional[float] = problem_context.get("declaredPaperMax")

    ai_by_norm: dict[str, dict[str, Any]] = {}
    ai_order: list[tuple[str, dict[str, Any]]] = []
    for q_idx, raw_q in enumerate(raw_questions, start=1):
        if not isinstance(raw_q, dict):
            continue
        q_num = str(raw_q.get("questionNumber") or q_idx).strip()
        q_num = re.sub(r"^Q(?:uestion)?\s*", "", q_num, flags=re.IGNORECASE).strip() or str(q_idx)
        nk = normalize_question_key(q_num)
        if not nk or nk in ai_by_norm:
            continue
        ai_by_norm[nk] = raw_q
        ai_order.append((q_num, raw_q))

    enforce_skeleton = len(parsed_qs) >= 2 and (bool(printed_subq_marks) or bool(main_totals))
    items: list[RubricItem] = []

    if enforce_skeleton:
        for pq in parsed_qs:
            q_num = str(pq["questionNumber"])
            nk = normalize_question_key(q_num)
            raw_q = ai_by_norm.get(nk)
            if raw_q is None:
                est_m = float(pq["printedMarks"]) if pq.get("printedMarks") is not None else 2.0
                stem = str(pq.get("stem") or "")
                raw_q = {
                    "questionNumber": q_num,
                    "questionText": stem,
                    "maxQuestionMarks": est_m,
                    "commandWord": _detect_command_word(stem),
                    "markSchemePoints": _build_deterministic_points_for_question(q_num, stem, est_m),
                    "workedSolution": _try_solve_simple_stem(stem),
                }
            items.append(
                _raw_question_dict_to_rubric_item(
                    raw_q,
                    q_num=q_num,
                    parsed_by_norm=parsed_by_norm,
                    printed_subq_marks=printed_subq_marks,
                )
            )
    else:
        for q_num, raw_q in ai_order:
            items.append(
                _raw_question_dict_to_rubric_item(
                    raw_q,
                    q_num=q_num,
                    parsed_by_norm=parsed_by_norm,
                    printed_subq_marks=printed_subq_marks,
                )
            )

    if not items:
        return [], "", 0.0, "empty"

    locked_group_nks: set[str] = set()
    for parent_nk, group_budget in shared_group_budgets.items():
        group_idxs = [
            idx
            for idx, it in enumerate(items)
            if normalize_question_key(it.questionNumber) != parent_nk
            and normalize_question_key(it.questionNumber).startswith(parent_nk)
        ]
        if len(group_idxs) >= 2:
            cur_sum = sum(items[i].maxQuestionMarks for i in group_idxs)
            if abs(cur_sum - group_budget) > 1e-6:
                shares = _partition_budget_across_weights(group_budget, [items[i].maxQuestionMarks for i in group_idxs])
                for idx_i, sh in zip(group_idxs, shares):
                    items[idx_i] = _update_item_marks(items[idx_i], sh)
            for idx_i in group_idxs:
                locked_group_nks.add(normalize_question_key(items[idx_i].questionNumber))

    for main_q, tot in main_totals.items():
        idxs = [i for i, it in enumerate(items) if main_question_prefix(it.questionNumber) == main_q]
        if not idxs:
            continue
        cur_main_sum = sum(items[i].maxQuestionMarks for i in idxs)
        if abs(cur_main_sum - tot) <= 1e-6:
            continue
        locked_idxs = [
            i for i in idxs
            if normalize_question_key(items[i].questionNumber) in printed_subq_marks
            or normalize_question_key(items[i].questionNumber) in locked_group_nks
        ]
        unlocked_idxs = [i for i in idxs if i not in locked_idxs]
        locked_sum = sum(items[i].maxQuestionMarks for i in locked_idxs)
        rem_budget = round_half(tot - locked_sum)
        if unlocked_idxs and rem_budget >= 0.5 * len(unlocked_idxs):
            shares = _partition_budget_across_weights(rem_budget, [items[i].maxQuestionMarks for i in unlocked_idxs])
            for idx_i, sh in zip(unlocked_idxs, shares):
                items[idx_i] = _update_item_marks(items[idx_i], sh)
        elif not locked_idxs:
            shares = _partition_budget_across_weights(tot, [items[i].maxQuestionMarks for i in idxs])
            for idx_i, sh in zip(idxs, shares):
                items[idx_i] = _update_item_marks(items[idx_i], sh)

    locked_all = {
        i
        for i, it in enumerate(items)
        if normalize_question_key(it.questionNumber) in printed_subq_marks
        or normalize_question_key(it.questionNumber) in locked_group_nks
    }
    unlocked_all = [i for i in range(len(items)) if i not in locked_all]
    raw_sum = round(sum(it.maxQuestionMarks for it in items), 2)
    if declared_paper_max and declared_paper_max >= 5.0:
        if abs(raw_sum - declared_paper_max) <= 1e-6:
            resolved_max = float(declared_paper_max)
            total_basis = "declared_paper_total"
        elif 1 <= len(unlocked_all) <= 4:
            locked_sum_all = sum(items[i].maxQuestionMarks for i in locked_all)
            rem_paper_budget = round_half(declared_paper_max - locked_sum_all)
            if rem_paper_budget >= 0.5 * len(unlocked_all):
                shares = _partition_budget_across_weights(rem_paper_budget, [items[i].maxQuestionMarks for i in unlocked_all])
                for idx_i, sh in zip(unlocked_all, shares):
                    items[idx_i] = _update_item_marks(items[idx_i], sh)
                resolved_max = float(declared_paper_max)
                total_basis = "declared_paper_total"
            elif printed_subq_marks or main_totals:
                resolved_max = raw_sum
                total_basis = "printed_mark_brackets"
            else:
                resolved_max = raw_sum
                total_basis = str((payload or {}).get("totalMarksBasis") or "ai_estimated")
        elif abs(raw_sum - declared_paper_max) <= 1.0 and unlocked_all:
            resolved_max = float(declared_paper_max)
            diff = round_half(resolved_max - raw_sum)
            cand_m = items[unlocked_all[-1]].maxQuestionMarks + diff
            if cand_m >= 0.5:
                items[unlocked_all[-1]] = _update_item_marks(items[unlocked_all[-1]], cand_m)
            total_basis = "declared_paper_total"
        elif not printed_subq_marks and not main_totals:
            resolved_max = float(declared_paper_max)
            total_basis = "declared_paper_total"
            shares = _partition_budget_across_weights(resolved_max, [it.maxQuestionMarks for it in items])
            for idx_i, sh in enumerate(shares):
                items[idx_i] = _update_item_marks(items[idx_i], sh)
        else:
            resolved_max = raw_sum
            total_basis = "printed_mark_brackets" if (printed_subq_marks or main_totals) else "ai_estimated"
    elif printed_subq_marks or main_totals:
        resolved_max = round(sum(it.maxQuestionMarks for it in items), 2)
        total_basis = "printed_mark_brackets"
    elif user_max_marks_explicit and user_max_marks > 0:
        resolved_max = float(user_max_marks)
        total_basis = "user_max_marks"
        if abs(raw_sum - resolved_max) > 1e-6:
            shares = _partition_budget_across_weights(resolved_max, [it.maxQuestionMarks for it in items])
            for idx_i, sh in enumerate(shares):
                items[idx_i] = _update_item_marks(items[idx_i], sh)
    else:
        resolved_max = raw_sum
        total_basis = str((payload or {}).get("totalMarksBasis") or "ai_estimated")

    canonical_ms_text = _format_canonical_mark_scheme_text(items, source_label=source_label, total_max=resolved_max)
    items = _annotate_compiled_rubric(items, mark_scheme_text=canonical_ms_text, paper_code=None)
    final_max = round(sum(it.maxQuestionMarks for it in items), 2) or resolved_max
    canonical_ms_text = _format_canonical_mark_scheme_text(items, source_label=source_label, total_max=final_max)
    return items, canonical_ms_text, final_max, total_basis


def _try_solve_simple_stem(stem: str) -> str:
    """Safely evaluate trivial explicit arithmetic expressions in a stem for deterministic offline synthesis."""
    m_expr = re.search(r"(-?\d+(?:\.\d+)?)\s*([+\-*/])\s*(-?\d+(?:\.\d+)?)", stem or "")
    if m_expr:
        a, op, b = float(m_expr.group(1)), m_expr.group(2), float(m_expr.group(3))
        if op == "+":
            val = a + b
        elif op == "-":
            val = a - b
        elif op == "*":
            val = a * b
        else:
            val = a / b if abs(b) > 1e-12 else None
        if val is not None:
            return f"{val:g}"
    m_lin = re.search(r"(?i)(\d+)\s*x\s*([+\-])\s*(\d+)\s*=\s*(-?\d+)", stem or "")
    if m_lin:
        a, op, b, c = float(m_lin.group(1)), m_lin.group(2), float(m_lin.group(3)), float(m_lin.group(4))
        rhs = (c - b) if op == "+" else (c + b)
        if abs(a) > 1e-12:
            return f"x = {rhs / a:g}"
    return ""


def _build_deterministic_points_for_question(q_num: str, stem: str, marks: float) -> list[dict[str, Any]]:
    solved = _try_solve_simple_stem(stem)
    cmd = _detect_command_word(stem)
    int_m = max(1, int(round(max(0.5, marks))))
    if int_m == 1:
        crit = solved or (f"Correct statement / value for: {stem[:120]}" if stem else f"Correct response to {q_num}")
        return [
            {
                "pointId": f"{normalize_question_key(q_num)}_B1",
                "pointCode": "B1",
                "marks": float(marks),
                "pointType": "B",
                "criteria": crit,
                "acceptedVariants": [solved] if solved else [],
            }
        ]

    pts: list[dict[str, Any]] = []
    m_steps = max(1, int_m - 1) if int_m <= 3 else max(1, (int_m + 1) // 2)
    a_steps = max(1, int_m - m_steps)
    show_that = bool(re.search(r"\b(?:show\s+that|prove)\b", stem or "", re.IGNORECASE))
    for i in range(m_steps):
        code = "M1" if i == 0 else "dM1"
        pts.append(
            {
                "pointId": f"{normalize_question_key(q_num)}_{code}_{i + 1}",
                "pointCode": code,
                "marks": 1.0,
                "pointType": "M",
                "criteria": f"Valid method / algebraic setup step {i + 1} for {q_num}" + (f" ({cmd})" if cmd != "General" else ""),
            }
        )
    for j in range(a_steps):
        is_last = j == a_steps - 1
        code = "A1*" if (is_last and show_that) else "A1"
        crit = (
            f"Final accurate answer: {solved}"
            if (is_last and solved)
            else f"Accurate intermediate/final expression step {j + 1} for {q_num}"
        )
        pts.append(
            {
                "pointId": f"{normalize_question_key(q_num)}_{code}_{j + 1}",
                "pointCode": code,
                "marks": 1.0,
                "pointType": "A",
                "criteria": crit,
                "strictConclusionRequired": bool(is_last and show_that),
            }
        )
    return pts


def synthesize_deterministic_fallback_scheme(
    *,
    problem_context: dict[str, Any],
    user_max_marks: float,
    user_max_marks_explicit: bool,
    extra_warning: str = "",
) -> SynthesizedSchemeOutput:
    """
    Pure on-device / offline autonomous rubric generator when cloud AI is disabled or unavailable.
    Respects every printed `[k]` / `(Total for Question K is N marks)` bracket cleanly.
    """
    parsed = list(problem_context.get("parsedQuestions") or [])
    if not parsed:
        fallback_items = parse_rubric(problem_context.get("problemText") or "", user_max_marks)
        if fallback_items:
            parsed = [
                {
                    "questionNumber": it.questionNumber,
                    "stem": it.criteria,
                    "printedMarks": it.maxQuestionMarks if it.maxQuestionMarks != user_max_marks else None,
                }
                for it in fallback_items
            ]
        else:
            parsed = [{"questionNumber": "1", "stem": (problem_context.get("problemText") or "Paper Question 1")[:200], "printedMarks": None}]

    raw_questions: list[dict[str, Any]] = []
    for q in parsed:
        qn = str(q.get("questionNumber") or "1")
        stem = str(q.get("stem") or "").strip()
        mk = q.get("printedMarks")
        if mk is None:
            if re.search(r"\b(?:prove|show\s+that|derive|evaluate|discuss|sketch)\b", stem, re.IGNORECASE):
                est = 4.0
            elif re.search(r"\b(?:calculate|solve|find|determine|explain)\b", stem, re.IGNORECASE):
                est = 2.0
            else:
                est = 1.0
        else:
            est = float(mk)
        raw_questions.append(
            {
                "questionNumber": qn,
                "questionText": stem,
                "maxQuestionMarks": est,
                "topic": stem[:50] or f"Question {qn}",
                "commandWord": _detect_command_word(stem),
                "markSchemePoints": _build_deterministic_points_for_question(qn, stem, est),
                "workedSolution": _try_solve_simple_stem(stem),
            }
        )

    payload = {
        "examBoard": "General",
        "totalMarksBasis": "printed_mark_brackets" if problem_context.get("printedSubqMarks") else "ai_estimated",
        "questions": raw_questions,
    }
    items, canonical_text, final_max, total_basis = _compile_synthesized_payload(
        payload=payload,
        problem_context=problem_context,
        user_max_marks=user_max_marks,
        user_max_marks_explicit=user_max_marks_explicit,
        source_label="Deterministic On-Device",
    )
    doc = ExtractedDocument(
        fileName="AI Synthesized Mark Scheme",
        role="mark_scheme",
        text=canonical_text,
        pageCount=1,
        charCount=len(canonical_text),
        wordCount=len(canonical_text.split()),
    )
    warns = [
        f"Synthesized autonomous deterministic mark scheme ({len(items)} question(s), total {final_max:g} marks)."
    ]
    if extra_warning:
        warns.append(extra_warning)
    return SynthesizedSchemeOutput(
        mark_scheme_document=doc,
        rubric=items,
        resolved_max_marks=final_max,
        mark_scheme_source="autonomous_deterministic",
        total_marks_source=total_basis,
        warnings=warns,
    )


def synthesize_autonomous_mark_scheme(
    *,
    question_paper_doc: Optional[ExtractedDocument],
    student_documents: Sequence[ExtractedDocument],
    spatial_pages: Optional[Sequence[dict[str, Any]]] = None,
    page_images: Optional[Sequence[bytes]] = None,
    marker_specs_doc: Optional[ExtractedDocument] = None,
    manual_context: str = "",
    exam_board: str = "auto",
    subject: str = "General",
    paper_title: str = "Assessment",
    user_max_marks: float = 100.0,
    user_max_marks_explicit: bool = False,
    model: str = "api",
    provider_chooser: Callable[[str], dict[str, Any]] = choose_provider,
    api_caller: Callable[..., tuple[str, dict[str, Any]]] = call_api_chat,
) -> SynthesizedSchemeOutput:
    """
    When no Mark Scheme file is provided, infer question structure, solve every item independently,
    reconcile printed `[k]` / `(Total for Question Q is N marks)` mark budgets, apply platform/uploaded
    marking guidance, and build an exam-board atomic Mark Scheme (`M1`, `dM1`, `A1`, `B1`, equivalents, units, sig-figs).
    """
    problem_context = extract_paper_problem_context(
        question_paper_doc,
        student_documents,
        spatial_pages=spatial_pages,
    )
    norm_model = (model or "").strip().lower()
    is_pure_offline = norm_model in {"on_device", "rules", "local_ocr"} or norm_model.startswith("on_device:")
    if is_pure_offline:
        return synthesize_deterministic_fallback_scheme(
            problem_context=problem_context,
            user_max_marks=user_max_marks,
            user_max_marks_explicit=user_max_marks_explicit,
            extra_warning="On-device mode active — using deterministic rubric synthesis.",
        )

    provider = provider_chooser(model)
    if not _is_provider_ready(provider):
        return synthesize_deterministic_fallback_scheme(
            problem_context=problem_context,
            user_max_marks=user_max_marks,
            user_max_marks_explicit=user_max_marks_explicit,
            extra_warning="Cloud AI not configured — using deterministic rubric synthesis.",
        )

    config_override = provider.get("configOverride")
    if isinstance(config_override, dict):
        def _bound_caller(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
            if "config_override" not in kwargs:
                kwargs["config_override"] = config_override
            return api_caller(*args, **kwargs)
        eff_caller: Callable[..., tuple[str, dict[str, Any]]] = _bound_caller
    else:
        eff_caller = api_caller

    prov_name = str(provider.get("provider") or "").strip().lower()
    model_name = str(provider.get("model") or "").strip()
    board_profile = detect_paper_exam_board(
        problem_context.get("problemText") or "",
        paper_title=paper_title,
        requested_board=exam_board,
    )
    specs_text = marker_specs_doc.text if marker_specs_doc else ""
    parsed_qs = list(problem_context.get("parsedQuestions") or [])
    batches = _partition_questions_for_batches(parsed_qs, max_subq_per_batch=8) if parsed_qs else [[]]
    all_page_images = list(page_images or [])
    per_batch_max_pages = 6 if len(batches) > 1 else 8
    total_attached_pages = 0

    def _run_batch(batch_qs: Sequence[dict[str, Any]]) -> tuple[list[dict[str, Any]], str, Optional[str], int]:
        batch_images = _select_batch_page_images(
            all_page_images,
            batch_qs,
            prov_name,
            model_name,
            max_pages=per_batch_max_pages,
        )
        sys_p, usr_p = _build_synthesis_prompts(
            subject=subject,
            paper_title=paper_title,
            problem_context=problem_context,
            batch_questions=batch_qs,
            user_max_marks=user_max_marks,
            user_max_marks_explicit=user_max_marks_explicit,
            board_profile=board_profile,
            marker_specs_text=specs_text,
            manual_context=manual_context,
        )
        q_hint = max(len(batch_qs), 6)
        payload, _, _, _ = _invoke_json_with_repair(
            prompt=usr_p,
            system_prompt=sys_p,
            question_count=q_hint,
            effort="low",
            images=batch_images or None,
            api_caller=lambda p, system_prompt, expect_json, max_tokens, reasoning_effort_override, images: eff_caller(
                p,
                system_prompt=system_prompt,
                expect_json=expect_json,
                max_tokens=max(4096, min(7200, int(max_tokens))),
                reasoning_effort_override=reasoning_effort_override,
                images=images,
            ),
        )
        if not isinstance(payload, dict):
            return [], "AI", None, len(batch_images)
        rows = payload.get("questions") or payload.get("breakdown") or payload.get("items") or []
        board = str(payload.get("examBoard") or "AI").strip()
        basis = payload.get("totalMarksBasis")
        return ([r for r in rows if isinstance(r, dict)], board, str(basis) if basis else None, len(batch_images))

    merged_rows: list[dict[str, Any]] = []
    board_label = "AI"
    total_basis_ai: Optional[str] = None
    batch_errors: list[str] = []

    try:
        if len(batches) == 1:
            rows, board_label, total_basis_ai, b_imgs = _run_batch(batches[0])
            merged_rows.extend(rows)
            total_attached_pages = b_imgs
        else:
            with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
                futures = [pool.submit(_run_batch, bq) for bq in batches]
                for fut, _bq in zip(futures, batches):
                    try:
                        rows, b_lbl, basis, b_imgs = fut.result()
                        merged_rows.extend(rows)
                        total_attached_pages = max(total_attached_pages, b_imgs)
                        if b_lbl and b_lbl != "AI":
                            board_label = b_lbl
                        if basis and not total_basis_ai:
                            total_basis_ai = basis
                    except Exception as b_exc:
                        batch_errors.append(str(b_exc))

        if merged_rows:
            merged_payload = {
                "examBoard": board_label,
                "totalMarksBasis": total_basis_ai or "ai_estimated",
                "questions": merged_rows,
            }
            items, canonical_text, final_max, total_basis = _compile_synthesized_payload(
                payload=merged_payload,
                problem_context=problem_context,
                user_max_marks=user_max_marks,
                user_max_marks_explicit=user_max_marks_explicit,
                source_label=f"{board_label} Synthesized",
            )
            if items:
                doc = ExtractedDocument(
                    fileName="AI Synthesized Mark Scheme",
                    role="mark_scheme",
                    text=canonical_text,
                    pageCount=max(1, total_attached_pages or len(all_page_images)),
                    charCount=len(canonical_text),
                    wordCount=len(canonical_text.split()),
                )
                warns = [
                    f"Synthesized autonomous mark scheme ({len(items)} question(s), total {final_max:g} marks; no mark scheme file uploaded)."
                ]
                if batch_errors:
                    warns.append(f"{len(batch_errors)} synthesis chunk(s) used deterministic fallback.")
                return SynthesizedSchemeOutput(
                    mark_scheme_document=doc,
                    rubric=items,
                    resolved_max_marks=final_max,
                    mark_scheme_source="autonomous_ai",
                    total_marks_source=total_basis,
                    warnings=warns,
                )
    except Exception as exc:
        return synthesize_deterministic_fallback_scheme(
            problem_context=problem_context,
            user_max_marks=user_max_marks,
            user_max_marks_explicit=user_max_marks_explicit,
            extra_warning=f"AI scheme synthesis fell back to deterministic mode ({exc}).",
        )

    return synthesize_deterministic_fallback_scheme(
        problem_context=problem_context,
        user_max_marks=user_max_marks,
        user_max_marks_explicit=user_max_marks_explicit,
        extra_warning="AI scheme synthesis returned no items; used deterministic fallback.",
    )
