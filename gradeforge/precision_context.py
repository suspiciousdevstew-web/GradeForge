# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Iterable, Optional
from .extraction import has_corrupted_math_or_handwriting_text
from .handwriting_ocr import is_effectively_blank_handwriting
from .math_units import compute_cross_part_math_consistency_hints, evaluate_numeric_and_unit_signals
from .rag import extract_paper_code, retrieve_scoped_rules
from .rubric import (
    extract_answer_evidence_text,
    find_printed_question_header_cutoff,
    is_holistic_criterion_rubric,
    keywords,
    lookup_mapped_answer,
    map_student_answers_and_stems_by_question,
    sanitize_question_stem_for_item,
    strip_crossed_out_text_markup,
    strip_trailing_mark_bracket,
    tokenize,
)
from .schemas import (
    RubricItem,
)
from .utils import env_int, truncate_middle
from .precision_rubric import (
    CAUSAL_CONNECTIVE_RE,
    NUMBER_TOKEN_RE,
    UNIT_TOKEN_RE,
    main_question_prefix,
    normalize_question_key,
)


_CJK_OCR_HALLUCINATION_LINE_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]{2,}")


def line_matches_crossed_out(line_text: str, crossed_snippets: Iterable[str]) -> bool:
    """Return True if a candidate OCR/script line belongs to any crossed-out snippet."""
    raw_ln = str(line_text or "").strip()
    if not raw_ln or not crossed_snippets:
        return False
    norm_ln = re.sub(r"\s+", " ", raw_ln.translate(_OCR_NORM)).strip(" \"'").lower()
    comp_ln = _normalize_math_compact(raw_ln)
    toks_ln = [t for t in tokenize(norm_ln) if len(t) >= 2]

    for snip in crossed_snippets:
        raw_s = str(snip or "").strip()
        if not raw_s:
            continue
        norm_s = re.sub(r"\s+", " ", raw_s.translate(_OCR_NORM)).strip(" \"'").lower()
        comp_s = _normalize_math_compact(raw_s)
        if len(norm_ln) >= 3 and len(norm_s) >= 3 and (norm_ln in norm_s or norm_s in norm_ln):
            return True
        if len(comp_ln) >= 3 and len(comp_s) >= 3 and (comp_ln in comp_s or comp_s in comp_ln):
            return True
        if toks_ln:
            toks_s = {t for t in tokenize(norm_s) if len(t) >= 2}
            if toks_s:
                overlap = sum(1 for t in toks_ln if t in toks_s) / float(len(toks_ln))
                if overlap >= 0.75 and len(toks_ln) >= 2:
                    return True
    return False


def _filter_crossed_out_lines_from_text(text: str, crossed_snippets: Iterable[str]) -> tuple[str, list[str]]:
    cleaned, inline_x = strip_crossed_out_text_markup(text)
    all_x = list(dict.fromkeys([*(str(s).strip() for s in (crossed_snippets or []) if str(s).strip()), *inline_x]))
    if not cleaned or not all_x:
        return cleaned, all_x
    kept_lines: list[str] = []
    for ln in cleaned.splitlines():
        s_ln = ln.strip()
        if not s_ln:
            if kept_lines and kept_lines[-1] != "":
                kept_lines.append("")
            continue
        if line_matches_crossed_out(s_ln, all_x):
            continue
        kept_lines.append(s_ln)
    return "\n".join(kept_lines).strip(), all_x


def fuse_mapped_script_answers(
    mapped_answers: dict[str, tuple[str, str]],
    vision_mapped_answers: Optional[dict[str, tuple[str, str]]],
    *,
    vision_authoritative: bool = False,
    vision_explicit_blanks: Optional[Iterable[str]] = None,
    crossed_out_by_question: Optional[dict[str, list[str]]] = None,
) -> dict[str, tuple[str, str]]:
    """Fuse on-device ensemble OCR question slices with Multimodal Vision OCR slices while excluding crossed-out text."""
    crossed_by_norm: dict[str, list[str]] = {}
    all_crossed: list[str] = []
    for q_k, s_list in (crossed_out_by_question or {}).items():
        nk_c = normalize_question_key(q_k)
        vals = [str(s).strip() for s in (s_list or []) if str(s).strip()]
        if vals:
            crossed_by_norm.setdefault(nk_c, []).extend(vals)
            all_crossed.extend(vals)
    all_crossed = list(dict.fromkeys(all_crossed))

    if not vision_mapped_answers and not vision_explicit_blanks and not all_crossed:
        return dict(mapped_answers)
    if vision_authoritative:
        return dict(vision_mapped_answers or {})

    explicit_blank_norms = {normalize_question_key(q) for q in (vision_explicit_blanks or []) if normalize_question_key(q)}
    fused_map: dict[str, tuple[str, str]] = {}
    on_dev_by_norm = {normalize_question_key(k): (k, v) for k, v in mapped_answers.items()}
    vis_by_norm = {normalize_question_key(k): (k, v) for k, v in (vision_mapped_answers or {}).items()}
    all_norms = list(dict.fromkeys([*on_dev_by_norm.keys(), *vis_by_norm.keys()]))
    for nk in all_norms:
        on_entry = on_dev_by_norm.get(nk)
        vis_entry = vis_by_norm.get(nk)
        q_crossed = list(dict.fromkeys(crossed_by_norm.get(nk) or []))
        raw_on = (on_entry[1][0] or "").strip() if on_entry else ""
        on_src = (on_entry[1][1] or "") if on_entry else ""
        raw_vis = (vis_entry[1][0] or "").strip() if vis_entry else ""
        if str(on_src).startswith("multimodal"):
            on_txt, _ = strip_crossed_out_text_markup(raw_on)
        else:
            on_txt, _ = _filter_crossed_out_lines_from_text(raw_on, q_crossed)
        vis_txt, _ = strip_crossed_out_text_markup(raw_vis)
        if on_txt and is_effectively_blank_handwriting(on_txt):
            on_txt = ""
        if vis_txt and is_effectively_blank_handwriting(vis_txt):
            vis_txt = ""
        target_k = (vis_entry[0] if vis_entry else on_entry[0])  # type: ignore[index]

        if vis_txt and on_txt:
            from .chem_graphics import is_noisy_ocr_on_drawn_structure

            vis_toks = set(tokenize(vis_txt))
            on_toks = set(tokenize(on_txt))
            has_q_crossed = nk in crossed_by_norm
            vis_is_structured_graphic = bool(
                re.search(r"(?i)\[(?:Structure/Mechanism|Diagram|Chart/Graph|Flowchart|Logic\s+Circuit)\]", vis_txt)
            )
            noisy_on_device = (
                has_corrupted_math_or_handwriting_text(on_txt)
                or bool(_CJK_OCR_HALLUCINATION_LINE_RE.search(on_txt))
                or vis_is_structured_graphic
                or is_noisy_ocr_on_drawn_structure(on_txt)
            )
            if not has_q_crossed and not noisy_on_device and len(on_toks - vis_toks) >= 2:
                fused_map[target_k] = (f"{vis_txt}\n[On-Device OCR]: {on_txt}"[:4200], "multimodal+ondevice-ocr")
            else:
                fused_map[target_k] = (vis_txt, vis_entry[1][1])  # type: ignore[index]
        elif vis_txt:
            fused_map[target_k] = (vis_txt, vis_entry[1][1])  # type: ignore[index]
        elif on_txt:
            # Never let noisy On-Device OCR override an explicit Vision blank (e.g. wholly crossed-out work!)
            if nk in explicit_blank_norms:
                continue
            fused_map[target_k] = (on_txt, on_entry[1][1])  # type: ignore[index]
    return fused_map


def build_precision_question_contexts(
    *,
    rubric: list[RubricItem],
    student_text: str,
    marker_specs_text: str,
    manual_context: str,
    subject: str,
    memory_rows: list[dict[str, Any]],
    question_paper_text: str = "",
    tolerance_percent: float = 1.0,
    vision_mapped_answers: Optional[dict[str, tuple[str, str]]] = None,
    vision_authoritative: bool = False,
    has_multimodal_images: bool = False,
    vision_explicit_blanks: Optional[Iterable[str]] = None,
    precomputed_mapped_answers: Optional[dict[str, tuple[str, str]]] = None,
    precomputed_detected_stems: Optional[dict[str, str]] = None,
    routed_answers_finalized: bool = False,
    crossed_out_by_question: Optional[dict[str, list[str]]] = None,
) -> list[dict[str, Any]]:
    answer_limit = max(600, env_int("GRADEFORGE_AI_ANSWER_CHARS", 2600))
    criteria_limit = max(400, env_int("GRADEFORGE_AI_CRITERIA_CHARS", 1800))
    if precomputed_mapped_answers is not None:
        mapped_answers = dict(precomputed_mapped_answers)
        detected_stems = dict(precomputed_detected_stems or {})
    elif len(rubric) > 1:
        mapped_answers, detected_stems = map_student_answers_and_stems_by_question(
            student_text,
            rubric,
            question_paper_text=question_paper_text,
        )
    else:
        mapped_answers = {}
        detected_stems = {}
        if rubric and student_text.strip():
            single_lns = [ln.strip() for ln in student_text.splitlines() if ln.strip() and not ln.strip().startswith("--- ")]
            cut_0 = find_printed_question_header_cutoff(single_lns)
            if cut_0 >= 0:
                detected_stems[rubric[0].questionNumber] = "\n".join(single_lns[: cut_0 + 1]).strip()
                student_text = "\n".join(single_lns[cut_0 + 1 :]).strip()

    explicit_blank_norms = {normalize_question_key(q) for q in (vision_explicit_blanks or []) if normalize_question_key(q)}

    if (vision_mapped_answers or ((vision_explicit_blanks or crossed_out_by_question) and precomputed_mapped_answers is None)) and not routed_answers_finalized:
        mapped_answers = fuse_mapped_script_answers(
            mapped_answers,
            vision_mapped_answers,
            vision_authoritative=vision_authoritative,
            vision_explicit_blanks=vision_explicit_blanks,
            crossed_out_by_question=crossed_out_by_question,
        )

    crossed_norm_map = {
        normalize_question_key(k): [str(s).strip() for s in (v or []) if str(s).strip()]
        for k, v in (crossed_out_by_question or {}).items()
    }

    # Remove all detected printed question-stem lines from filtered_student_text so unheaded keyword recovery
    # NEVER mistakes printed question equations/tables/prompts above blank answers for student work!
    stem_line_set = {
        re.sub(r"\s+", " ", ln).strip().lower()
        for s_blob in detected_stems.values()
        for ln in s_blob.splitlines()
        if len(ln.strip()) >= 5
    }
    raw_filtered_text, _removed = extract_answer_evidence_text(student_text)
    if stem_line_set:
        filtered_student_text = "\n".join(
            ln
            for ln in raw_filtered_text.splitlines()
            if re.sub(r"\s+", " ", strip_trailing_mark_bracket(ln)).strip().lower() not in stem_line_set
        ).strip()
    else:
        filtered_student_text = raw_filtered_text

    holistic_criterion_mode = is_holistic_criterion_rubric(rubric)
    has_question_headings = (bool(mapped_answers) or bool(detected_stems)) and not holistic_criterion_mode
    contexts: list[dict[str, Any]] = []

    for item in rubric:
        det_stem = detected_stems.get(item.questionNumber, "")
        norm_t = normalize_question_key(item.questionNumber)
        if not det_stem:
            for k_s, v_s in detected_stems.items():
                if normalize_question_key(k_s) == norm_t:
                    det_stem = v_s
                    break
        det_stem = sanitize_question_stem_for_item(det_stem, item.questionNumber)
        effective_stem = sanitize_question_stem_for_item(item.questionStem or det_stem, item.questionNumber)
        direct_mapped, direct_src = lookup_mapped_answer(mapped_answers, item.questionNumber)
        is_explicit_blank = (not holistic_criterion_mode) and (norm_t in explicit_blank_norms) and not direct_mapped
        if is_explicit_blank:
            answer_snippet, answer_source = "", "unanswered-question"
        elif holistic_criterion_mode:
            if direct_mapped and not is_effectively_blank_handwriting(direct_mapped):
                answer_snippet, answer_source = direct_mapped, direct_src
            elif filtered_student_text.strip():
                answer_snippet, answer_source = filtered_student_text.strip()[:4800], "holistic-full-submission"
            else:
                answer_snippet, answer_source = "", "empty"
        else:
            answer_snippet, answer_source = _select_student_evidence_for_item(
                item=item,
                student_text=filtered_student_text,
                mapped_answers=mapped_answers,
                has_question_headings=has_question_headings,
                vision_authoritative=vision_authoritative,
            )
        q_crossed_list = list(dict.fromkeys(crossed_norm_map.get(norm_t) or []))
        if str(answer_source).startswith("multimodal"):
            answer_snippet, inline_x = strip_crossed_out_text_markup(answer_snippet)
        else:
            answer_snippet, inline_x = _filter_crossed_out_lines_from_text(answer_snippet, q_crossed_list)
        if not answer_snippet.strip():
            if not is_explicit_blank and norm_t in explicit_blank_norms:
                is_explicit_blank = True
            answer_source = "unanswered-question"
        active_paper_code = item.paperCode or extract_paper_code(
            question_paper_text, item.criteria, marker_specs_text, manual_context
        )
        rules = retrieve_scoped_rules(
            subject=subject,
            query=f"{item.questionNumber} {item.criteria}\n{marker_specs_text}\n{manual_context}",
            rows=memory_rows,
            paper_code=active_paper_code,
            question_id=item.questionNumber,
            required_units=item.requiredUnits,
            limit=5,
            min_score=0.05,
        )
        precheck = compute_deterministic_precheck(
            item=item,
            student_answer=answer_snippet,
            rel_tol=max(0.001, tolerance_percent / 100.0),
        )
        contexts.append(
            {
                "subject": subject,
                "rubricItem": item,
                "paperCode": active_paper_code,
                "scoringMeta": dict(item.scoringMeta or {}),
                "markTogetherSiblings": list((item.scoringMeta or {}).get("markTogetherSiblings") or []),
                "pointFlags": dict((item.scoringMeta or {}).get("pointFlags") or {}),
                "questionNumber": item.questionNumber,
                "mainQuestionGroup": main_question_prefix(item.questionNumber),
                "maxQuestionMarks": item.maxQuestionMarks,
                "commandWord": item.commandWord,
                "questionStem": effective_stem[:800],
                "detectedQuestionStem": det_stem[:800],
                "criteria": truncate_middle(item.criteria.strip(), criteria_limit),
                "selectionRule": item.selectionRule,
                "maxSelectablePoints": item.maxSelectablePoints,
                "sigFigRequirement": item.sigFigRequirement,
                "atomicPoints": [pt.model_dump() for pt in item.atomicPoints],
                "rejectedTerms": list(item.rejectedTerms),
                "ignoredPoints": list(item.ignoredPoints),
                "acceptedVariants": list(item.acceptedVariants),
                "markCodes": list(item.markCodes),
                "requiredUnits": list(item.requiredUnits),
                "requiredNumbers": list(item.requiredNumbers),
                "studentAnswerEvidence": truncate_middle(answer_snippet, answer_limit),
                "answerSource": answer_source,
                "hasMultimodalPageImage": has_multimodal_images,
                "explicitlyBlankQuestion": is_explicit_blank,
                "crossedOutSnippets": list(dict.fromkeys([*q_crossed_list, *inline_x]))[:24],
                "deterministicSignals": precheck,
                "retrievedRules": rules,
            }
        )

    cross_hints = compute_cross_part_math_consistency_hints(contexts)
    for ctx in contexts:
        q_hints = cross_hints.get(str(ctx["questionNumber"]))
        if q_hints:
            ctx["deterministicSignals"]["crossPartMathConsistency"] = q_hints
    return contexts


def _select_student_evidence_for_item(
    *,
    item: RubricItem,
    student_text: str,
    mapped_answers: dict[str, tuple[str, str]],
    has_question_headings: bool,
    vision_authoritative: bool = False,
) -> tuple[str, str]:
    if has_question_headings:
        mapped, source = lookup_mapped_answer(mapped_answers, item.questionNumber)
        if mapped and not is_effectively_blank_handwriting(mapped):
            return mapped, source
        if vision_authoritative:
            return "", "unanswered-question"
    stripped = student_text.strip()
    if not stripped:
        return "", "empty"
    if has_question_headings:
        # Fallback for smudged/cropped sub-question labels (e.g. '2b' missed by OCR):
        # search unclaimed passages in student_text for strong domain-specific overlap before assuming blank.
        claimed_blobs = "\n".join(val for val, _src in mapped_answers.values()).lower()
        claimed_line_set = {
            ln.strip().lower()
            for val, _src in mapped_answers.values()
            for ln in val.splitlines()
            if len(ln.strip()) >= 4
        }
        item_terms = set(item.keywords or keywords(item.criteria))
        if item.questionStem:
            item_terms |= set(tokenize(item.questionStem))
        req_nums = set(NUMBER_TOKEN_RE.findall(item.criteria))
        if item_terms:
            recovered: list[tuple[float, int, str]] = []
            cand_lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
            # Slide 3-line windows over filtered student text to recover unheaded sub-answers
            step = 2
            for w_idx in range(0, len(cand_lines), step):
                win_lns = cand_lines[w_idx : w_idx + 4]
                win = "\n".join(win_lns).strip()
                if not win or win.lower() in claimed_blobs:
                    continue
                if win_lns and sum(1 for wl in win_lns if wl.lower() in claimed_line_set) >= max(1, (len(win_lns) + 1) // 2):
                    continue
                w_terms = set(tokenize(win))
                matched_t = item_terms & w_terms
                num_hits = len(req_nums & set(NUMBER_TOKEN_RE.findall(win)))
                if len(matched_t) >= 2 or (len(matched_t) >= 1 and num_hits >= 1):
                    ratio = len(matched_t) / max(1, min(8, len(item_terms)))
                    sc = len(matched_t) * 1.5 + ratio * 2.0 + num_hits * 1.2
                    if sc >= 3.2:
                        recovered.append((sc, w_idx, win))
            if recovered:
                top_rec = sorted(sorted(recovered, key=lambda r: r[0], reverse=True)[:2], key=lambda r: r[1])
                return "\n".join(part for _s, _i, part in top_rec)[:1800].strip(), "unheaded-keyword-recovery"
        return "", "unanswered-question"

    item_terms = set(item.keywords or keywords(item.criteria))
    passages = [part.strip() for part in re.split(r"\n\s*\n|(?<=\.)\s+(?=[A-Z0-9])", stripped) if part.strip()]
    scored: list[tuple[float, int, str]] = []
    for index, passage in enumerate(passages):
        passage_terms = set(tokenize(passage))
        if not passage_terms:
            continue
        overlap = len(item_terms & passage_terms) / max(1, len(item_terms))
        numeric_overlap = len(
            set(NUMBER_TOKEN_RE.findall(item.criteria)) & set(NUMBER_TOKEN_RE.findall(passage))
        )
        score = overlap + numeric_overlap * 0.1
        if score > 0:
            scored.append((score, index, passage))

    if not scored:
        return stripped[:2400], "global-start"

    selected = sorted(sorted(scored, key=lambda row: row[0], reverse=True)[:5], key=lambda row: row[1])
    return "\n\n".join(part for _s, _i, part in selected)[:3600].strip(), "keyword-retrieval"


def compute_deterministic_precheck(
    *,
    item: RubricItem,
    student_answer: str,
    rel_tol: float = 0.015,
) -> dict[str, Any]:
    """Extract objective mathematical, dimensional, unit, sig-fig, and reject-term signals before LLM grading."""
    ans = (student_answer or "").strip()
    lower_ans = ans.lower()
    student_numbers = list(dict.fromkeys(NUMBER_TOKEN_RE.findall(ans)))[:12]
    student_units = list(dict.fromkeys(UNIT_TOKEN_RE.findall(ans)))[:10]
    math_signals = evaluate_numeric_and_unit_signals(
        item.criteria,
        ans,
        required_units=item.requiredUnits,
        required_numbers=item.requiredNumbers,
        rel_tol=rel_tol,
    )
    matched_numbers = list(
        dict.fromkeys(
            [
                *[n for n in item.requiredNumbers if _number_matches_any(n, student_numbers, rel_tol=rel_tol)],
                *math_signals["matchedExactNumbers"],
            ]
        )
    )
    missing_numbers = [n for n in item.requiredNumbers if n not in matched_numbers and not math_signals["dimensionallyEquivalentMatches"]]
    missing_units = math_signals["missingRequiredUnits"]
    rejected_hits = [
        rej for rej in item.rejectedTerms if len(rej.strip()) >= 3 and rej.strip().lower() in lower_ans
    ]
    has_causal_connector = bool(CAUSAL_CONNECTIVE_RE.search(ans))
    graphic_tag_patterns: tuple[tuple[str, str], ...] = (
        (r"(?i)\[Flowchart(?:\s*/\s*Diagram\s+Structure)?\]", "Flowchart"),
        (r"(?i)\[(?:Table|Table\s+Cell)\]", "Table"),
        (r"(?i)\[(?:Chart/Graph|Chart|Graph)\]", "Chart/Graph"),
        (r"(?i)\[Logic\s+Circuit\]", "Logic Circuit"),
        (r"(?i)\[Tree/Venn\s+Diagram\]", "Tree/Venn Diagram"),
        (r"(?i)\[State/ERD\s+Diagram\]", "State/ERD Diagram"),
        (r"(?i)\[Structure/Mechanism\]", "Structure/Mechanism"),
        (r"(?i)\[(?:Labeled\s+)?Diagram(?:/Table)?\]", "Diagram"),
        (r"(?i)\[Matching\s+Lines\]", "Matching Lines"),
        (r"(?i)\[Selected\]", "Selected"),
    )
    graphics_found: list[str] = [lbl for pat, lbl in graphic_tag_patterns if re.search(pat, ans)]
    pipe_rows = [ln for ln in ans.splitlines() if ln.count("|") >= 2]
    table_entry_count = len(re.findall(r"(?i)\[(?:Table|Table\s+Cell)\]|row\s*\d+\s*:", ans)) + len(pipe_rows)
    if len(pipe_rows) >= 2 and "Table" not in graphics_found:
        graphics_found.append("Table")

    flowchart_arrows = len(re.findall(r"(?:-->|->|⇒)", ans)) if (
        "Flowchart" in graphics_found or re.search(r"(?i)\b(?:flowchart|flow\s+chart|diamond|oval|parallelogram)\b", ans)
    ) else 0
    flowchart_has_decision = bool(re.search(r"(?i)\b(?:yes|no|true|false)\b", ans)) if (
        flowchart_arrows > 0 or "Flowchart" in graphics_found
    ) else False

    out_signals: dict[str, Any] = {
        "answerIsBlank": not bool(ans),
        "studentNumbersFound": student_numbers,
        "studentUnitsFound": student_units,
        "matchedSchemeNumbers": matched_numbers,
        "missingSchemeNumbers": missing_numbers,
        "dimensionallyEquivalentMatches": math_signals["dimensionallyEquivalentMatches"],
        "unitPowerErrors": math_signals["unitPowerErrors"],
        "missingRequiredUnits": missing_units,
        "sigFigRequirement": math_signals["sigFigRequirement"],
        "sigFigSatisfied": math_signals["sigFigSatisfied"],
        "potentialRejectedTermsPresent": rejected_hits,
        "hasCausalMechanismConnector": has_causal_connector,
    }
    if graphics_found:
        out_signals["studentGraphicsFound"] = graphics_found
    if table_entry_count > 0:
        out_signals["studentTableRowCount"] = table_entry_count
    if flowchart_arrows > 0 or "Flowchart" in graphics_found:
        out_signals["studentFlowchartSignals"] = {
            "arrowCount": flowchart_arrows,
            "hasDecisionBranchLabels": flowchart_has_decision,
        }
    return out_signals


def _number_matches_any(target_str: str, candidates: list[str], rel_tol: float = 0.015) -> bool:
    if target_str in candidates:
        return True
    try:
        t = float(target_str)
    except ValueError:
        return False
    for cand in candidates:
        try:
            c = float(cand)
            if abs(c - t) <= max(1e-6, abs(t) * rel_tol):
                return True
        except ValueError:
            continue
    return False


_OCR_NORM = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "×": "x", "−": "-", "—": "-"})


def _expand_nested_fractions_associative(text: str) -> str:
    """Recursively expand nested \\frac/\\dfrac/\\tfrac/\\cfrac into parenthesized ((num)/(den)) form."""
    out = text
    for cmd in ("dfrac", "tfrac", "cfrac", "frac"):
        token = f"\\{cmd}"
        while token in out:
            idx = out.find(token)
            pos = idx + len(token)
            args: list[str] = []
            ok = True
            for _ in range(2):
                while pos < len(out) and out[pos].isspace():
                    pos += 1
                if pos >= len(out) or out[pos] != "{":
                    ok = False
                    break
                depth = 0
                start_a = pos + 1
                while pos < len(out):
                    if out[pos] == "{":
                        depth += 1
                    elif out[pos] == "}":
                        depth -= 1
                        if depth == 0:
                            args.append(out[start_a:pos])
                            pos += 1
                            break
                    pos += 1
                else:
                    ok = False
                    break
            if not ok or len(args) != 2:
                break
            out = f"{out[:idx]}(({args[0]})/({args[1]})){out[pos:]}"
    return out


def _normalize_math_compact(s: str) -> str:
    """Normalize LaTeX/ASCII mathematical expressions (including nested compound fractions and tan^-1) cleanly."""
    t = (s or "").translate(_OCR_NORM).lower()
    t = re.sub(
        r"\\?(sin|cos|tan)\s*(?:\^\s*\{\s*-\s*1\s*\}|\^\s*-\s*1|⁻¹)",
        lambda m: f"arc{m.group(1)}",
        t,
    )
    t = _expand_nested_fractions_associative(t)
    t = re.sub(r"\\(?:left|right|cdot|times|displaystyle|text|mathrm|mathbf)\b", "", t)
    t = t.replace("\\sqrt", "sqrt").replace("√", "sqrt").replace("θ", "theta").replace("π", "pi").replace("⇒", "=>")
    t = re.sub(r"[\\{}$()\s]", "", t)
    return t


def locate_quote_span(quote: str, student_text: str) -> tuple[bool, Optional[list[int]]]:
    """Verify verbatim quote against student script (with OCR & LaTeX math tolerance) and return [start, end] span."""
    raw_quote = (quote or "").strip()
    raw_student = student_text or ""
    if not raw_quote or not raw_student.strip():
        return False, None

    norm_student = raw_student.translate(_OCR_NORM)
    norm_quote = re.sub(r"\s+", " ", raw_quote.translate(_OCR_NORM)).strip(" \"'")
    if not norm_quote:
        return False, None
    idx = norm_student.lower().find(norm_quote.lower())
    if idx >= 0:
        return True, [idx, idx + len(norm_quote)]

    words = [re.escape(w) for w in norm_quote.split() if w]
    if 2 <= len(words) <= 18:
        fuzzy_ws_re = re.compile(r"\s+".join(words), flags=re.IGNORECASE)
        m = fuzzy_ws_re.search(norm_student)
        if m:
            return True, [m.start(), m.end()]

    # Compact mathematical equivalence check (e.g. '\cos^3 x' vs 'cos^3(x)', '\frac{445}{64}' vs '445/64')
    comp_q = _normalize_math_compact(norm_quote)
    comp_s = _normalize_math_compact(norm_student)
    if len(comp_q) >= 3 and comp_q in comp_s:
        return True, None

    q_tokens = tokenize(norm_quote.lower())
    cleaned_student = re.sub(r"\s+", " ", norm_student.lower()).strip()
    if not q_tokens:
        alnum_q = re.findall(r"[a-z0-9.]+", norm_quote.lower())
        alnum_s = set(re.findall(r"[a-z0-9.]+", cleaned_student))
        ok = bool(alnum_q) and sum(1 for tok in alnum_q if tok in alnum_s) / len(alnum_q) >= 0.75
        return ok, None
    s_tokens_list = tokenize(cleaned_student)
    s_tokens = set(s_tokens_list)

    def _tok_in_student(qt: str) -> bool:
        if qt in s_tokens:
            return True
        if len(qt) >= 4:
            return any(SequenceMatcher(None, qt, st).ratio() >= 0.76 for st in s_tokens_list if abs(len(st) - len(qt)) <= 3)
        return False

    overlap = sum(1 for tok in q_tokens if _tok_in_student(tok)) / max(1, len(q_tokens))
    return overlap >= 0.70, None


def verify_quote_grounding(quote: str, student_text: str) -> bool:
    """Verify that a quoted snippet genuinely comes from the student's extracted script."""
    ok, _span = locate_quote_span(quote, student_text)
    return ok


def round_to_granularity(value: float, granularity: float = 0.5) -> float:
    step = 1.0 if granularity >= 0.99 else 0.5
    return round(value / step) * step
