# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Iterable, Optional
from .mark_budget import (
    extract_inline_and_conjuncts,
    extract_inline_or_equivalents,
    split_top_level_alternative_routes,
)
from .rag import extract_paper_code, retrieve_relevant_rules, retrieve_scoped_rules
from .schemas import BreakdownItem, ExtractedDocument, MarkingResult, RubricItem
from .rubric_patterns import (
    _is_meaningful_keyword,
    _minimum_required_matches,
    _round_half,
    extract_answer_evidence_text,
    keywords,
    tokenize,
)
from .rubric_parser import (
    detect_work_format_profile,
    parse_rubric,
)
from .rubric_mapping import (
    lookup_mapped_answer,
    map_student_answers_by_question,
)


def _locate_spatial_page_for_rubric_item(
    item: RubricItem,
    spatial_pages: list[dict[str, Any]],
    template_zones: dict[str, dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], Optional[tuple[float, float]]]:
    """Match a RubricItem to its exact spatial page purely on device using main-question & sub-part header alignment."""
    from .chem_visual_scanner import _split_question_parts, locate_exact_subquestion_band
    from .precision import normalize_question_key

    nk = normalize_question_key(item.questionNumber)
    t_main, t_alpha, t_roman = _split_question_parts(item.questionNumber)
    pages_by_num = {int(pg.get("pageNumber") or (idx + 1)): pg for idx, pg in enumerate(spatial_pages)}

    # Score every active page directly using main-question ownership + exact subquestion header presence
    best_pg: Optional[dict[str, Any]] = None
    best_score = -1
    for pg in spatial_pages:
        if pg.get("isCoverPage") or pg.get("isBlankContinuation"):
            continue
        p_main = pg.get("explicitMainQuestion") or pg.get("continuedQuestion")
        blocks = list(pg.get("printedBlocks") or pg.get("nativePdfLines") or pg.get("lines") or [])
        if not blocks:
            continue
        blob = "\n".join(str(b.get("text") or "") for b in blocks)
        blob_low = blob.lower()

        has_main_hdr_on_pg = bool(
            t_main and re.search(rf"(?m)^\s*{re.escape(t_main)}\s+(?:[A-Z(]|\([a-h]\))", blob)
        )
        other_main_hdrs = [
            m.group(1)
            for m in re.finditer(r"(?m)^\s*([1-9][0-9]?)\s+(?:Compound|The|A\s+|An\s+|Fig|Table|Element| Atoms?|In\s+|This\s+|When\s+| Alk|Prop|But|Eth|Meth| Carbon| Nitrogen| Phosphorus| Sodium)", blob)
            if t_main and m.group(1) != t_main
        ]
        score = 0
        if has_main_hdr_on_pg:
            score += 12
        elif t_main and p_main is not None and str(int(p_main)) == t_main and not other_main_hdrs:
            score += 10
        elif t_main and p_main is not None and str(int(p_main)) != t_main:
            continue
        elif other_main_hdrs and not has_main_hdr_on_pg:
            continue

        if t_alpha and re.search(rf"(?:^|\s)\({re.escape(t_alpha)}\)", blob_low):
            score += 5
        if t_roman and re.search(rf"(?:^|\s)\({re.escape(t_roman)}\)", blob_low):
            score += 6
        elif t_roman and not re.search(rf"(?:^|\s)\({re.escape(t_roman)}\)", blob_low):
            continue

        y0, y1 = locate_exact_subquestion_band(
            item.questionNumber,
            pg.get("printedBlocks") or [],
            pg.get("lines") or [],
            fallback_band=(-1.0, -1.0),
        )
        if y0 > 0.0 and (y1 - y0) >= 0.04:
            score += 8
            zone_txt = " ".join(
                str(b.get("text") or "")
                for b in (pg.get("printedBlocks") or [])
                if y0 - 0.05 <= float((b.get("bbox") or [0, 0, 0, 0])[1]) <= y1 + 0.02
            ).lower()
            if item.questionStem:
                stem_words = [w for w in tokenize(item.questionStem) if len(w) >= 4][:10]
                score += min(6, sum(1 for w in stem_words if w in zone_txt))

        if score > best_score:
            best_score = score
            best_pg = pg

    if best_pg is not None and best_score >= 8:
        return best_pg, None

    z = template_zones.get(nk)
    if z is not None:
        pg = pages_by_num.get(int(z.get("page") or 1))
        if pg is not None:
            if pg.get("printedBlocks"):
                return pg, None
            return pg, (float(z.get("y_start", 0.04)), float(z.get("y_end", 0.94)))
    return None, None


def grade_with_rules(
    *,
    student_documents: Iterable[ExtractedDocument],
    mark_scheme_document: ExtractedDocument,
    marker_specs_document: Optional[ExtractedDocument],
    max_marks: float,
    expected_total_score: Optional[float] = None,
    subject: str = "General",
    heuristics: Optional[Iterable[dict]] = None,
    engine_name: str = "rule-based",
    extra_warnings: Optional[Iterable[str]] = None,
    manual_context: str = "",
    spatial_pages: Optional[list[dict[str, Any]]] = None,
    precomputed_rubric: Optional[list[RubricItem]] = None,
    use_on_device_visual_scanner: bool = True,
    enable_sympy_and_graph_cv: bool = True,
    enable_rubric_cache: bool = True,
) -> MarkingResult:
    raw_student_text = "\n\n".join(doc.text for doc in student_documents).strip()
    student_text, removed_prompt_lines = extract_answer_evidence_text(raw_student_text)
    scheme_text = mark_scheme_document.text
    marker_specs_text = marker_specs_document.text if marker_specs_document and marker_specs_document.text else ""
    paper_code_hint = extract_paper_code(scheme_text[:2500])

    if precomputed_rubric:
        rubric = list(precomputed_rubric)
        max_marks = float(sum(float(r.maxQuestionMarks) for r in rubric) or max_marks)
    else:
        from .rubric_cache import compile_or_load_cached_rubric
        rubric, max_marks, _budget_audit = compile_or_load_cached_rubric(
            mark_scheme_text=scheme_text,
            question_paper_text="",
            student_text=raw_student_text,
            requested_max_marks=max_marks,
            spatial_pages=spatial_pages,
            reference_graphics=getattr(mark_scheme_document, "referenceGraphics", None),
            use_cache=enable_rubric_cache,
        )

    template_zones: dict[str, dict[str, Any]] = {}
    if use_on_device_visual_scanner and spatial_pages:
        try:
            from .spatial_layout import extract_template_question_zones
            full_zone_rub = parse_rubric(scheme_text, 60.0) if (precomputed_rubric and scheme_text.strip()) else rubric
            template_zones = extract_template_question_zones(list(spatial_pages), full_zone_rub or rubric)
        except Exception:
            template_zones = {}
    mapped_answers = map_student_answers_by_question(student_text, rubric) if len(rubric) > 1 else {}
    has_question_headings = bool(mapped_answers)
    full_student_tokens = set(tokenize(student_text))
    sibling_alg_by_group: dict[str, dict[str, dict[str, str]]] = {}
    parent_show_that_penalized: set[str] = set()
    memory_rows = list(heuristics or [])
    global_memory = retrieve_relevant_rules(
        subject=subject,
        query=f"{scheme_text}\n{marker_specs_text}\n{manual_context}",
        rows=memory_rows,
        limit=10,
        min_score=0.05,
        exclude_paper_question_scoped=True,
    )
    breakdown: list[BreakdownItem] = []
    total = 0.0
    consensus_mismatches = 0

    for item in rubric:
        item_keywords = item.keywords or keywords(item.criteria)
        if has_question_headings:
            item_answer, _source = lookup_mapped_answer(mapped_answers, item.questionNumber)
            item_tokens = set(tokenize(item_answer))
        else:
            item_answer = student_text
            item_tokens = full_student_tokens
        item_memory = retrieve_scoped_rules(
            subject=subject,
            query=f"{item.questionNumber} {item.criteria}\n{marker_specs_text}\n{manual_context}",
            rows=memory_rows,
            paper_code=item.paperCode or paper_code_hint,
            question_id=item.questionNumber,
            required_units=item.requiredUnits,
            limit=5,
            min_score=0.05,
        )

        # v4.6.0 Pure On-Device Scientific & Chemistry Visual Scanner (0 cloud calls!)
        if use_on_device_visual_scanner and spatial_pages:
            from .chem_graphics import is_chemistry_or_diagram_graphic_question
            from .chem_visual_scanner import (
                evaluate_on_device_visual_scan_against_rubric,
                scan_scientific_graphic_zone_on_device,
            )
            from .schemas import CreditHighlight, PointDecision, SpatialBox

            sp_pg, fb_band = _locate_spatial_page_for_rubric_item(item, list(spatial_pages), template_zones)
            page_zone_prompt = ""
            if sp_pg is not None:
                from .chem_visual_scanner import locate_exact_subquestion_band
                zyb0, zyb1 = locate_exact_subquestion_band(
                    item.questionNumber,
                    sp_pg.get("printedBlocks") or [],
                    sp_pg.get("lines") or [],
                    fallback_band=fb_band if fb_band is not None else (0.06, 0.92),
                )
                page_zone_prompt = " ".join(
                    str(b.get("text") or "")
                    for b in (sp_pg.get("printedBlocks") or [])
                    if zyb0 - 0.05 <= float((b.get("bbox") or [0, 0, 0, 0])[1]) <= zyb1 + 0.03
                )
            is_graphic_q = is_chemistry_or_diagram_graphic_question(
                question_stem=f"{item.questionStem} {page_zone_prompt}",
                criteria=item.criteria,
                command_word=item.commandWord,
                has_reference_graphic=bool(item.referenceImageBase64),
            ) or bool(
                re.search(
                    r"(?i)\b(?:draw\s+(?:the|a|one|two)|skeletal\s+formula|displayed\s+formula|structural\s+formula|"
                    r"sketch\s+on\s+fig|complete\s+fig|annotate\s+fig|curly\s+arrows?|repeat\s+unit|electric\s+field|"
                    r"arrangement\s+of\s+electrons|shape\s+of\s+.*orbital|propane-1,3-diol|hooc|ch2=c)\b",
                    f"{item.questionStem} {page_zone_prompt} {item.criteria}",
                )
            )
            if is_graphic_q and sp_pg is not None:
                if True:
                    od_scan = scan_scientific_graphic_zone_on_device(
                        question_number=item.questionNumber,
                        question_stem=item.questionStem,
                        criteria=item.criteria,
                        spatial_page=sp_pg,
                        y_band=fb_band,
                    )
                    if str(od_scan.get("diagramType") or "") not in {"", "unknown"} or od_scan.get("isBlank"):
                        od_eval = evaluate_on_device_visual_scan_against_rubric(
                            od_scan,
                            max_marks=item.maxQuestionMarks,
                            criteria=item.criteria,
                            question_stem=item.questionStem,
                        )
                        marks = _round_half(min(float(item.maxQuestionMarks), max(0.0, float(od_eval["marks"]))))
                        total += marks
                        p_no = int(sp_pg.get("pageNumber") or 1)
                        ub = od_scan.get("unionBox")
                        zb = od_scan.get("yBand") or [0.10, 0.45]
                        hl_boxes: list[SpatialBox] = []
                        if isinstance(ub, (list, tuple)) and len(ub) == 4:
                            bx0, by0, bx1, by1 = [float(v) for v in ub]
                            hl_boxes.append(
                                SpatialBox(
                                    page=p_no,
                                    x=round(max(0.0, bx0), 4),
                                    y=round(max(0.0, by0), 4),
                                    w=round(max(0.02, bx1 - bx0), 4),
                                    h=round(max(0.02, by1 - by0), 4),
                                )
                            )
                        else:
                            hl_boxes.append(
                                SpatialBox(
                                    page=p_no,
                                    x=0.08,
                                    y=round(float(zb[0]), 4),
                                    w=0.82,
                                    h=round(max(0.05, float(zb[1]) - float(zb[0])), 4),
                                )
                            )
                        q_region = SpatialBox(
                            page=p_no,
                            x=0.06,
                            y=round(float(zb[0]), 4),
                            w=0.86,
                            h=round(max(0.06, float(zb[1]) - float(zb[0])), 4),
                        )
                        ev_list = list(od_eval.get("evidence") or [])
                        miss_list = list(od_eval.get("missingPoints") or [])
                        atomic_pts = list(item.atomicPoints or [])
                        ledger: list[PointDecision] = []
                        rem_m = marks
                        n_slots = max(1, len(atomic_pts) if atomic_pts else int(round(item.maxQuestionMarks)))
                        for s_i in range(n_slots):
                            ap = atomic_pts[s_i] if s_i < len(atomic_pts) else None
                            slot_max = float(ap.maxMarks) if ap else min(1.0, max(0.5, item.maxQuestionMarks - s_i))
                            slot_aw = min(slot_max, max(0.0, rem_m))
                            rem_m = max(0.0, rem_m - slot_aw)
                            m_code = (ap.markCode if ap and ap.markCode else f"M{s_i + 1}")
                            req_txt = (ap.requirement if ap else (ev_list[s_i] if s_i < len(ev_list) else item.criteria[:140]))
                            st_val = "awarded" if slot_aw >= slot_max - 1e-6 else ("partial" if slot_aw > 0 else "not_awarded")
                            quote_txt = ev_list[min(s_i, len(ev_list) - 1)] if (slot_aw > 0 and ev_list) else str(od_scan.get("transcript") or "")[:160]
                            ledger.append(
                                PointDecision(
                                    pointId=ap.pointId if ap else f"{item.questionNumber}_P{s_i + 1}",
                                    markCode=m_code,
                                    markType=ap.markType if ap else "M",
                                    requirement=req_txt,
                                    status=st_val,
                                    awardedMarks=slot_aw,
                                    maxMarks=slot_max,
                                    verbatimQuote=quote_txt,
                                    evidenceChannel="diagram" if not od_scan.get("isBlank") else "none",
                                    quoteVerified=bool(slot_aw > 0),
                                    highlightBoxes=hl_boxes if not od_scan.get("isBlank") else [q_region],
                                    rationale=str(od_eval.get("reasoning") or ""),
                                )
                            )
                        cred_hls = [
                            CreditHighlight(
                                pointId=pd.pointId,
                                markCode=pd.markCode,
                                awardedMarks=pd.awardedMarks,
                                maxMarks=pd.maxMarks,
                                status=pd.status,
                                quote=pd.verbatimQuote,
                                requirement=pd.requirement,
                                boxes=pd.highlightBoxes,
                            )
                            for pd in ledger
                        ]
                        st_color = "green" if marks >= item.maxQuestionMarks - 1e-6 else ("yellow" if marks > 0 else "red")
                        scanned_trans = str(od_scan.get("transcript") or item_answer or "").strip()
                        breakdown.append(
                            BreakdownItem(
                                questionNumber=item.questionNumber,
                                marks=marks,
                                maxQuestionMarks=item.maxQuestionMarks,
                                reasoning=str(od_eval.get("reasoning") or "Evaluated by pure on-device visual scanner."),
                                scannedAnswer=scanned_trans[:2400],
                                confidence=float(od_eval.get("confidence") or 0.94),
                                evidence=ev_list[:12],
                                missingPoints=miss_list[:6] if marks < item.maxQuestionMarks else [],
                                retrievedRules=item_memory,
                                pointLedger=ledger,
                                reviewFlag=False,
                                reviewReasons=[],
                                anchorPage=p_no,
                                anchorY=round(float(hl_boxes[0].y), 4),
                                statusColor=st_color,
                                questionRegions=[q_region],
                                creditHighlights=cred_hls,
                                graphCvVerified=True,
                                graphCvNote=scanned_trans[:280],
                                verificationBadges=["on-device-chem-scanner-v4.6"],
                            )
                        )
                        continue

        # Coordinate curve & bipartite-matching CV evaluation for pure on-device visual questions
        if enable_sympy_and_graph_cv and use_on_device_visual_scanner and spatial_pages:
            comb_g = f"{item.questionStem} {item.criteria}"
            if len(spatial_pages) == 1 and re.search(r"(?i)\b(?:sketch|plot)\b.*\b(?:parabola|curve|turning\s+point|intercepts)\b", comb_g):
                sp_pg_c = spatial_pages[0]
                png_c = sp_pg_c.get("rawPngBytes") or sp_pg_c.get("pngBytes")
                if png_c:
                    cv_bd = _score_coordinate_curve_with_cv(item=item, png_bytes=png_c, student_text=item_answer, item_memory=item_memory)
                    if cv_bd is not None:
                        total += cv_bd.marks
                        breakdown.append(cv_bd)
                        continue
            elif re.search(r"(?i)\b(?:draw\s+(?:one\s+|a\s+)?line|matching|connect\s+each|pair\s+each)\b", comb_g):
                bm_bd = _score_bipartite_matching_with_cv(item=item, spatial_pages=list(spatial_pages), student_text=item_answer, item_memory=item_memory)
                if bm_bd is not None:
                    total += bm_bd.marks
                    breakdown.append(bm_bd)
                    continue

        from .precision_rubric import main_question_prefix
        q_grp = main_question_prefix(item.questionNumber)
        upstream_alg = sibling_alg_by_group.get(q_grp) if (enable_sympy_and_graph_cv and q_grp) else None

        pass_one = _score_item(
            item=item,
            item_keywords=item_keywords,
            student_text=item_answer,
            student_tokens=item_tokens,
            retrieved_rules=item_memory,
            profile="strict",
            enable_sympy=enable_sympy_and_graph_cv,
            upstream_alg=upstream_alg,
            parent_show_that_penalized=parent_show_that_penalized,
        )
        pass_two = _score_item(
            item=item,
            item_keywords=item_keywords,
            student_text=item_answer,
            student_tokens=item_tokens,
            retrieved_rules=item_memory,
            profile="evidence",
            enable_sympy=enable_sympy_and_graph_cv,
            upstream_alg=upstream_alg,
            parent_show_that_penalized=parent_show_that_penalized,
        )
        if abs(pass_one["marks"] - pass_two["marks"]) <= 0.01:
            scored = pass_one
            consensus_note = "Two marker-engine passes agreed."
        else:
            consensus_mismatches += 1
            scored = _adjudicate_scores(pass_one, pass_two)
            consensus_note = (
                f"Pass disagreement ({pass_one['marks']:g} vs {pass_two['marks']:g}); "
                "conservative adjudication used."
            )

        marks = scored["marks"]
        total += marks
        if enable_sympy_and_graph_cv and q_grp:
            from .math_units import extract_subpart_algebraic_bindings
            grp_entry = sibling_alg_by_group.setdefault(q_grp, {"student": {}, "scheme": {}, "had_error": False})
            grp_entry["student"].update(extract_subpart_algebraic_bindings(item_answer))
            grp_entry["scheme"].update(extract_subpart_algebraic_bindings(item.criteria))
            if marks < item.maxQuestionMarks - 1e-6:
                grp_entry["had_error"] = True

        if item_keywords:
            evidence = scored["evidence"][:12]
            reason = (
                f"{consensus_note} Matched {scored['matchedCount']} of {len(item_keywords)} rubric keywords"
                f"{' plus numeric evidence' if scored['numericBoost'] else ''}. "
                f"{scored['ruleNote']}"
            )
        elif scored.get("evidence") or scored.get("marks", 0.0) > 0:
            evidence = list(scored.get("evidence") or [])[:12]
            reason = f"{consensus_note} Matched {len(evidence)} numeric/symbolic criterion target(s). {scored['ruleNote']}".strip()
        else:
            evidence = []
            reason = "No clear rubric keywords were detected, so this item received a conservative estimate."

        item_conf = _confidence(scored["overlap"], bool(student_text), item_keywords)
        clean_item_display = re.sub(
            r"(?im)^\s*\[(?:Shared\s+Question[^\]]*|Shared/Routed\s+Student\s+Working\s+Zone[^\]]*|On-Device\s+OCR)\]\s*:?\s*",
            "",
            str(item_answer or ""),
        ).strip()
        breakdown.append(
            BreakdownItem(
                questionNumber=item.questionNumber,
                marks=marks,
                maxQuestionMarks=item.maxQuestionMarks,
                reasoning=reason,
                scannedAnswer=clean_item_display[:2400],
                confidence=item_conf,
                evidence=evidence,
                missingPoints=scored.get("missingPoints", [])[:6] if marks < item.maxQuestionMarks else [],
                retrievedRules=item_memory,
                reviewFlag=True,
                reviewReasons=["Heuristic keyword grading (human revision required)"],
            )
        )

    total = _round_half(min(total, max_marks))
    if total > max_marks:
        total = max_marks

    warnings = list(extra_warnings or [])
    if not raw_student_text:
        warnings.append("No readable student answer text was extracted.")
    elif not student_text:
        warnings.append("Only printed exam/question-paper text or boilerplate was detected after strict filtering; answers were treated as blank.")
    elif removed_prompt_lines:
        warnings.append(f"Strict filtering ignored {removed_prompt_lines} likely printed question/boilerplate line(s) before scoring.")
    if mark_scheme_document.wordCount < 10:
        warnings.append("The mark scheme extraction is short; grading quality may be poor.")
    if expected_total_score is not None and abs(total - expected_total_score) > max(2, max_marks * 0.15):
        warnings.append(
            f"Estimated score differs from the review target by {abs(total - expected_total_score):g} marks."
        )
    if consensus_mismatches:
        warnings.append(
            f"{consensus_mismatches} question(s) had marker-engine pass disagreement; conservative adjudication was used."
        )

    feedback = (
        f"Marker-engine grading completed for {subject}. "
        "Marks were computed from OCR evidence, rubric criteria, retrieved local memory, and consensus checks. "
        "The report-writing AI did not decide the score."
    )

    fmt_profile = detect_work_format_profile(scheme_text, raw_student_text, exam_board="auto")
    if not fmt_profile.get("isOfficialFormat"):
        rem_msg = (
            "Universal Format Reminder: Compatible universal grading applied. "
            "Uploading in official exam-board paper and mark-scheme format is recommended whenever available for peak precision."
        )
        if rem_msg not in warnings:
            warnings.append(rem_msg)

    documents = list(student_documents)
    documents.append(mark_scheme_document)
    if marker_specs_document:
        documents.append(marker_specs_document)

    avg_rule_conf = round(sum(r.confidence for r in breakdown) / max(1, len(breakdown)), 2)
    any_unverified_rule = any(r.reviewFlag for r in breakdown)
    rev_warns = (
        [
            "Graded by heuristic rule fallback without AI precision verification — mandatory human revision required.",
            *[w for w in warnings if not w.startswith("Strict filtering ignored ")],
        ]
        if any_unverified_rule
        else [w for w in warnings if not w.startswith("Strict filtering ignored ")]
    )
    return MarkingResult(
        totalAwarded=total,
        maxMarks=max_marks,
        breakdown=breakdown,
        overallFeedback=feedback,
        engine=engine_name,
        overallConfidence=min(0.65, avg_rule_conf),
        confidenceLevel="low",
        definitelyNeedsHumanRevision=True,
        humanRevisionWarnings=rev_warns[:16],
        needsReview=True,
        warnings=warnings,
        extractedDocuments=documents,
        rubric=rubric,
        retrievedMemory=global_memory,
        audit={
            "studentWordCount": sum(doc.wordCount for doc in documents if doc.role == "student_paper"),
            "strictAnswerWordCount": len(tokenize(student_text)),
            "ignoredPromptOrBoilerplateLines": removed_prompt_lines,
            "markSchemeWordCount": mark_scheme_document.wordCount,
            "rubricItemCount": len(rubric),
            "expectedTotalScore": expected_total_score,
            "heuristicCount": len(memory_rows),
            "retrievedMemoryCount": len(global_memory),
            "consensusMismatches": consensus_mismatches,
            "manualContextProvided": bool(manual_context.strip()),
        },
    )


def _numeric_match_boost(criteria: str, student_text: str) -> float:
    criteria_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", criteria))
    if not criteria_numbers:
        return 0.0
    student_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", student_text))
    matches = len(criteria_numbers & student_numbers)
    return min(0.2, matches / max(1, len(criteria_numbers)) * 0.2)


def _sympy_match_math_clause(
    clause_text: str,
    student_text: str,
    *,
    mark_code: str = "",
    upstream_alg: Optional[dict[str, Any]] = None,
) -> tuple[float, list[str], bool]:
    """Check if SymPy proves equivalence (or FT equivalence) between any student math expression and rubric target."""
    if not clause_text or not student_text:
        return 0.0, [], False
    from .math_units import verify_symbolic_follow_through
    from .precision_gates import _extract_student_quote_math_candidates, _extract_target_math_candidates
    from .symbolic_verifier import verify_mathematical_equivalence

    targets = _extract_target_math_candidates(clause_text, None, include_promotion_targets=True)
    if not targets:
        return 0.0, [], False
    active_lines = "\n".join(
        ln for ln in student_text.splitlines() if ln.strip() and not ("~~" in ln and ln.count("~~") >= 2)
    )
    stu_exprs = _extract_student_quote_math_candidates(active_lines)
    if not stu_exprs:
        return 0.0, [], False

    allow_round = not bool(re.search(r"(?i)\b(?:not\s+awrt|exact\s+value|exact\s+form)\b", clause_text))
    for sc in stu_exprs:
        for tg in targets:
            res = verify_mathematical_equivalence(
                sc,
                tg,
                allow_decimal_rounding=allow_round,
                allow_representation_equivalence=True,
                context_hint=clause_text,
            )
            if res.parsed_ok and res.equivalent is True:
                return 1.0, [sc[:80]], False

    mc_up = str(mark_code or "").upper()
    is_ft = mc_up.endswith("FT") or bool(re.search(r"(?i)\b(?:ft|follow\s+through)\b", clause_text))
    is_restricted = ("CAO" in mc_up or "CSO" in mc_up or "*" in mc_up)
    if is_ft and not is_restricted and upstream_alg and upstream_alg.get("had_error"):
        ft_res = verify_symbolic_follow_through(
            student_candidates=stu_exprs,
            target_candidates=targets,
            upstream_student_bindings=dict(upstream_alg.get("student") or {}),
            upstream_scheme_bindings=dict(upstream_alg.get("scheme") or {}),
            allow_decimal_rounding=allow_round,
        )
        if ft_res is not None:
            return 1.0, [ft_res[0][:80]], True
    return 0.0, [], False


def _score_coordinate_curve_with_cv(
    *,
    item: RubricItem,
    png_bytes: bytes,
    student_text: str,
    item_memory: list[dict[str, Any]],
) -> Optional[BreakdownItem]:
    """Evaluate freehand parabola/curve sketch items purely on device via calibrated OpenCV grid analysis."""
    from .on_device_hybrid_ocr import analyze_calibrated_curve_on_device
    from .schemas import PointDecision

    diag = analyze_calibrated_curve_on_device(png_bytes)
    if not diag or not diag.get("summary"):
        return None
    summary = str(diag["summary"])
    concavity = str(diag.get("concavity") or "")
    roots = [float(r) for r in (diag.get("xIntercepts") or diag.get("roots") or [])]
    tps = list(diag.get("turningPoints") or [])
    vertex = tps[0] if tps else diag.get("vertex")
    y_int = diag.get("yIntercept")

    ledger: list[PointDecision] = []
    for pt in (item.atomicPoints or []):
        req_low = f"{pt.requirement} {pt.examinerNote}".lower()
        aw = 0.0
        quote = ""
        if "concave" in req_low or "inverted" in req_low or "parabol" in req_low:
            exp_down = "down" in req_low or "inverted" in req_low or "n-shaped" in req_low or "maximum" in req_low
            exp_up = "up" in req_low or "u-shaped" in req_low or "minimum" in req_low
            if (exp_down and "down" in concavity) or (exp_up and "up" in concavity) or (not exp_down and not exp_up and "concave" in concavity):
                aw = float(pt.maxMarks or 1.0)
                quote = f"concavity={concavity}"
        elif "y-axis" in req_low or "y intercept" in req_low or "y-intercept" in req_low:
            m_y = re.search(r"\(\s*0\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)", req_low)
            if m_y and y_int is not None and abs(float(y_int) - float(m_y.group(1))) <= 0.65:
                aw = float(pt.maxMarks or 1.0)
                quote = f"yIntercept={y_int}"
        elif "x-axis" in req_low or "root" in req_low or "crosses x" in req_low:
            pair_vals = [float(v) for v in re.findall(r"\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*0\s*\)", req_low)]
            if pair_vals and all(any(abs(rt - pv) <= 0.55 for rt in roots) for pv in pair_vals):
                aw = float(pt.maxMarks or 1.0)
                quote = f"roots={roots}"
        elif "turning point" in req_low or "vertex" in req_low or "maximum" in req_low or "minimum" in req_low:
            m_v = re.search(r"\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)", req_low)
            if m_v and isinstance(vertex, (tuple, list)) and len(vertex) == 2:
                if abs(float(vertex[0]) - float(m_v.group(1))) <= 0.55 and abs(float(vertex[1]) - float(m_v.group(2))) <= 0.65:
                    aw = float(pt.maxMarks or 1.0)
                    quote = f"vertex={vertex}"
        ledger.append(
            PointDecision(
                pointId=pt.pointId,
                markCode=pt.markCode,
                markType=pt.markType,
                requirement=pt.requirement,
                status="awarded" if aw > 0 else "not_awarded",
                awardedMarks=aw,
                maxMarks=float(pt.maxMarks or 1.0),
                verbatimQuote=quote,
                evidenceChannel="diagram" if aw > 0 else "none",
                quoteVerified=bool(aw > 0),
                rationale=summary[:120] if aw > 0 else "Graph feature mismatch on CV scan.",
            )
        )
    marks = _round_half(min(item.maxQuestionMarks, sum(p.awardedMarks for p in ledger)))
    return BreakdownItem(
        questionNumber=item.questionNumber,
        marks=marks,
        maxQuestionMarks=item.maxQuestionMarks,
        reasoning=summary,
        scannedAnswer=(student_text or summary)[:1200],
        confidence=0.90,
        evidence=[p.verbatimQuote for p in ledger if p.awardedMarks > 0],
        missingPoints=[p.requirement[:90] for p in ledger if p.awardedMarks <= 0],
        retrievedRules=item_memory,
        pointLedger=ledger,
        graphCvVerified=True,
        graphCvNote=summary[:280],
        verificationBadges=["on-device-curve-cv"],
        reviewFlag=False,
    )


def _score_bipartite_matching_with_cv(
    *,
    item: RubricItem,
    spatial_pages: list[dict[str, Any]],
    student_text: str,
    item_memory: list[dict[str, Any]],
) -> Optional[BreakdownItem]:
    """Evaluate bipartite matching line diagrams purely on device using OpenCV Zhang-Suen skeleton tracing."""
    import io
    from PIL import Image
    from .on_device_hybrid_ocr import analyze_bipartite_matching_on_device
    from .schemas import PointDecision

    png_m: Optional[bytes] = None
    if len(spatial_pages) == 1:
        png_m = spatial_pages[0].get("rawPngBytes") or spatial_pages[0].get("pngBytes")
    elif len(spatial_pages) == 2 and spatial_pages[0].get("sourcePage", 1) == spatial_pages[1].get("sourcePage", 2):
        b0 = spatial_pages[0].get("rawPngBytes") or spatial_pages[0].get("pngBytes")
        b1 = spatial_pages[1].get("rawPngBytes") or spatial_pages[1].get("pngBytes")
        if b0 and b1:
            try:
                with Image.open(io.BytesIO(b0)) as im0, Image.open(io.BytesIO(b1)) as im1:
                    r0, r1 = im0.convert("RGB"), im1.convert("RGB")
                    stitched = Image.new("RGB", (r0.width + r1.width, max(r0.height, r1.height)), (255, 255, 255))
                    stitched.paste(r0, (0, 0))
                    stitched.paste(r1, (r0.width, 0))
                    buf = io.BytesIO()
                    stitched.save(buf, format="PNG")
                    png_m = buf.getvalue()
            except Exception:
                png_m = None
    if not png_m:
        return None

    diag = analyze_bipartite_matching_on_device(png_m)
    conns = list((diag or {}).get("connections") or [])
    if not conns:
        return None

    def _side_match(req: str, obs: str) -> bool:
        a = re.sub(r"\s+", " ", req).strip().lower()
        b = re.sub(r"\s+", " ", obs).strip().lower()
        if not a or not b:
            return False
        return a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.72

    summary = str((diag or {}).get("summary") or "")
    ledger: list[PointDecision] = []
    for pt in (item.atomicPoints or []):
        parts = re.split(r"\s*(?:->|→)\s*", str(pt.requirement or ""), maxsplit=1)
        aw = 0.0
        quote = ""
        if len(parts) == 2:
            rl, rr = parts
            for c in conns:
                cl, cr = str(c.get("leftLabel") or ""), str(c.get("rightLabel") or "")
                if _side_match(rl, cl) and _side_match(rr, cr):
                    aw = float(pt.maxMarks or 1.0)
                    quote = f"{cl} -> {cr}"
                    break
        ledger.append(
            PointDecision(
                pointId=pt.pointId,
                markCode=pt.markCode,
                markType=pt.markType,
                requirement=pt.requirement,
                status="awarded" if aw > 0 else "not_awarded",
                awardedMarks=aw,
                maxMarks=float(pt.maxMarks or 1.0),
                verbatimQuote=quote,
                evidenceChannel="diagram" if aw > 0 else "none",
                quoteVerified=bool(aw > 0),
                rationale=quote if aw > 0 else "Traced line target mismatch.",
            )
        )
    marks = _round_half(min(item.maxQuestionMarks, sum(p.awardedMarks for p in ledger)))
    return BreakdownItem(
        questionNumber=item.questionNumber,
        marks=marks,
        maxQuestionMarks=item.maxQuestionMarks,
        reasoning=summary,
        scannedAnswer=(summary or student_text)[:1200],
        confidence=0.92,
        evidence=[p.verbatimQuote for p in ledger if p.awardedMarks > 0],
        missingPoints=[p.requirement[:90] for p in ledger if p.awardedMarks <= 0],
        retrievedRules=item_memory,
        pointLedger=ledger,
        graphCvVerified=True,
        graphCvNote=summary[:280],
        verificationBadges=["on-device-bipartite-cv"],
        reviewFlag=False,
    )


def _score_clause_overlap(
    clause_text: str,
    student_text: str,
    student_tokens: set[str],
    fuzzy_threshold: float,
    *,
    mark_code: str = "",
    enable_sympy: bool = False,
    upstream_alg: Optional[dict[str, Any]] = None,
) -> tuple[float, list[str], list[str]]:
    """Score a single criterion clause with inline OR-max and AND-all semantics."""
    conjuncts = extract_inline_and_conjuncts(clause_text)
    if len(conjuncts) >= 2:
        conj_scores: list[float] = []
        conj_ev: list[str] = []
        conj_miss: list[str] = []
        for cj in conjuncts:
            sc_j, ev_j, ms_j = _score_clause_overlap(
                cj, student_text, student_tokens, fuzzy_threshold,
                mark_code=mark_code, enable_sympy=enable_sympy, upstream_alg=upstream_alg,
            )
            conj_scores.append(sc_j)
            conj_ev.extend(ev_j)
            if sc_j < 0.5:
                conj_miss.extend(ms_j or [cj[:60]])
        if any(s < 0.45 for s in conj_scores):
            eff_and = min(0.40, sum(conj_scores) / max(1, len(conj_scores)) * 0.5)
        else:
            eff_and = sum(conj_scores) / max(1, len(conj_scores))
        return eff_and, list(dict.fromkeys(conj_ev)), list(dict.fromkeys(conj_miss))

    or_alts = extract_inline_or_equivalents(clause_text)
    if len(or_alts) >= 2:
        best_sc = -1.0
        best_ev: list[str] = []
        fallback_miss: list[str] = []
        for alt in or_alts:
            alt_kws = [k for k in keywords(alt) if _is_meaningful_keyword(k)]
            alt_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", alt))
            st_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", student_text))
            m_hits = _matched_keywords(alt_kws, student_tokens, threshold=fuzzy_threshold)
            n_hits = sorted(alt_nums & st_nums)
            denom = max(1, len(alt_kws) + (1 if alt_nums and not alt_kws else 0))
            sc = min(1.0, (len(m_hits) + (len(n_hits) if not alt_kws else 0.35 * len(n_hits))) / denom)
            if alt.strip().lower() in student_text.lower():
                sc = 1.0
                if not m_hits:
                    m_hits = [alt.strip()]
            if enable_sympy and sc < 0.75:
                s_sc, s_ev, _is_ft = _sympy_match_math_clause(alt, student_text, mark_code=mark_code, upstream_alg=upstream_alg)
                if s_sc > sc:
                    sc, m_hits = s_sc, s_ev
            if sc > best_sc:
                best_sc = sc
                best_ev = [*m_hits, *n_hits]
                if not fallback_miss:
                    m_roots = {x.split("~", 1)[0] for x in m_hits}
                    fallback_miss = [kw for kw in alt_kws if kw not in m_roots]
        return max(0.0, best_sc), list(dict.fromkeys(best_ev)), ([] if best_sc >= 0.75 else fallback_miss)

    c_kws = [k for k in keywords(clause_text) if _is_meaningful_keyword(k)]
    c_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", clause_text))
    st_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", student_text))
    m_hits = _matched_keywords(c_kws, student_tokens, threshold=fuzzy_threshold)
    n_hits = sorted(c_nums & st_nums)
    if not c_kws and c_nums:
        sc_plain = len(n_hits) / max(1, len(c_nums))
        if enable_sympy and sc_plain < 0.75:
            s_sc, s_ev, _ = _sympy_match_math_clause(clause_text, student_text, mark_code=mark_code, upstream_alg=upstream_alg)
            if s_sc > sc_plain:
                return s_sc, s_ev, []
        return sc_plain, n_hits, [n for n in sorted(c_nums) if n not in st_nums]
    ov = len(m_hits) / max(1, len(c_kws))
    if n_hits and (m_hits or len(c_kws) <= 1):
        ov = min(1.0, ov + 0.25 * (len(n_hits) / max(1, len(c_nums))))
    if enable_sympy and ov < 0.75:
        s_sc, s_ev, _ = _sympy_match_math_clause(clause_text, student_text, mark_code=mark_code, upstream_alg=upstream_alg)
        if s_sc > ov:
            return s_sc, s_ev, []
    m_roots = {x.split("~", 1)[0] for x in m_hits}
    miss = [kw for kw in c_kws if kw not in m_roots]
    return ov, [*m_hits, *n_hits], ([] if ov >= 0.85 else miss)


def _score_item(
    *,
    item: RubricItem,
    item_keywords: list[str],
    student_text: str,
    student_tokens: set[str],
    retrieved_rules: list[dict[str, Any]],
    profile: str,
    enable_sympy: bool = False,
    upstream_alg: Optional[dict[str, Any]] = None,
    parent_show_that_penalized: Optional[set[str]] = None,
) -> dict[str, Any]:
    if not student_text:
        meaningful_empty = [keyword for keyword in item_keywords if _is_meaningful_keyword(keyword)]
        return {
            "marks": 0.0,
            "overlap": 0.0,
            "matchedCount": 0,
            "numericBoost": 0.0,
            "evidence": [],
            "missingPoints": meaningful_empty[:6],
            "ruleNote": "No readable student response evidence was available.",
        }

    fuzzy_threshold = 0.82 if profile == "strict" else 0.76
    thresholds, rule_note = _thresholds_for_rules(retrieved_rules, profile)

    has_logical_ops = bool(
        item.atomicPoints
        or re.search(r"(?i)\b(?:OR|AND|either|alternative|way\s+2|method\s+2)\b|\s/\s", item.criteria or "")
    )
    if has_logical_ops:
        routes = split_top_level_alternative_routes(item.criteria or "")
        if item.atomicPoints and len(routes) <= 1:
            total_w = 0.0
            earned_w = 0.0
            all_ev: list[str] = []
            all_miss: list[str] = []
            k_cap = item.maxSelectablePoints or len(item.atomicPoints)
            pt_scores: list[tuple[float, float, list[str], list[str], Any]] = []
            for pt in item.atomicPoints:
                cand_clauses = [pt.requirement, *(pt.acceptedEquivalents or [])]
                if extract_inline_and_conjuncts(pt.requirement):
                    p_sc, p_ev, p_ms = _score_clause_overlap(
                        pt.requirement, student_text, student_tokens, fuzzy_threshold,
                        mark_code=pt.markCode, enable_sympy=enable_sympy, upstream_alg=upstream_alg,
                    )
                else:
                    best_p: tuple[float, list[str], list[str]] = (-1.0, [], [])
                    for cc in cand_clauses:
                        if not cc:
                            continue
                        sc_c, ev_c, ms_c = _score_clause_overlap(
                            cc, student_text, student_tokens, fuzzy_threshold,
                            mark_code=pt.markCode, enable_sympy=enable_sympy, upstream_alg=upstream_alg,
                        )
                        if sc_c > best_p[0]:
                            best_p = (sc_c, ev_c, ms_c)
                    p_sc, p_ev, p_ms = best_p if best_p[0] >= 0 else (0.0, [], [])
                pt_scores.append((float(pt.maxMarks or 1.0), p_sc, p_ev, p_ms, pt))
            if (item.scoringMeta or {}).get("mode") == "optional_point_pool" and len(pt_scores) > int(k_cap):
                pt_scores.sort(key=lambda t: t[1], reverse=True)
                chosen = pt_scores[: int(k_cap)]
            else:
                chosen = pt_scores
            if enable_sympy and chosen:
                from .schemas import PointDecision
                from .symbolic_verifier import (
                    enforce_cso_proof_gate,
                    enforce_show_that_conclusion_gate,
                    enforce_show_working_gate,
                )
                tmp_ledger: list[PointDecision] = []
                for w_pt, sc_pt, ev_pt, _ms_pt, pt_obj in chosen:
                    aw_pt = w_pt if sc_pt >= 0.72 and ev_pt else 0.0
                    tmp_ledger.append(
                        PointDecision(
                            pointId=pt_obj.pointId,
                            markCode=pt_obj.markCode,
                            markType=pt_obj.markType,
                            requirement=pt_obj.requirement,
                            status="awarded" if aw_pt > 0 else "not_awarded",
                            awardedMarks=aw_pt,
                            maxMarks=w_pt,
                            verbatimQuote=(ev_pt[0] if ev_pt else ""),
                        )
                    )
                enforce_show_working_gate(tmp_ledger, student_evidence=student_text, question_stem=item.questionStem, rubric_criteria=item.criteria, q_num=item.questionNumber, warnings=[])
                enforce_show_that_conclusion_gate(tmp_ledger, student_evidence=student_text, question_stem=item.questionStem, max_q=item.maxQuestionMarks, q_num=item.questionNumber, parent_penalized_set=parent_show_that_penalized, warnings=[], rubric_criteria=item.criteria)
                enforce_cso_proof_gate(tmp_ledger, student_evidence=student_text, question_stem=item.questionStem, rubric_criteria=item.criteria, q_num=item.questionNumber, warnings=[])
                for dec, (w_pt, sc_pt, ev_pt, ms_pt, _pt_obj) in zip(tmp_ledger, chosen):
                    eff_sc = (dec.awardedMarks / max(0.5, w_pt)) if sc_pt >= 0.72 and ev_pt else sc_pt
                    total_w += w_pt
                    earned_w += w_pt * eff_sc
                    if dec.awardedMarks > 0:
                        all_ev.extend(ev_pt)
                    if eff_sc < 0.75:
                        all_miss.extend(ms_pt)
            else:
                for w_pt, sc_pt, ev_pt, ms_pt, _pt_obj in chosen:
                    total_w += w_pt
                    earned_w += w_pt * sc_pt
                    all_ev.extend(ev_pt)
                    if sc_pt < 0.75:
                        all_miss.extend(ms_pt)
            adjusted_overlap = min(1.0, earned_w / max(0.5, total_w))
            dedup_ev = list(dict.fromkeys(all_ev))
            dedup_miss = list(dict.fromkeys(all_miss))
            marks = _marks_from_overlap(adjusted_overlap, item.maxQuestionMarks, thresholds) if dedup_ev else 0.0
            marks, deduction_note = _apply_specific_rule_deductions(marks, item, student_text, retrieved_rules)
            return {
                "marks": marks,
                "overlap": adjusted_overlap,
                "matchedCount": len(dedup_ev),
                "numericBoost": 0.0,
                "evidence": dedup_ev,
                "missingPoints": ([] if marks >= item.maxQuestionMarks - 1e-6 else dedup_miss[:6]),
                "ruleNote": " ".join(part for part in (rule_note, deduction_note) if part).strip()
                or "Evaluated with logical OR/AND mark-scheme operator awareness.",
            }

        best_route_res: Optional[dict[str, Any]] = None
        for rt in (routes if routes else [item.criteria]):
            sc_rt, ev_rt, ms_rt = _score_clause_overlap(rt, student_text, student_tokens, fuzzy_threshold, enable_sympy=enable_sympy, upstream_alg=upstream_alg)
            rt_marks = _marks_from_overlap(sc_rt, item.maxQuestionMarks, thresholds) if ev_rt else 0.0
            rt_marks, ded_n = _apply_specific_rule_deductions(rt_marks, item, student_text, retrieved_rules)
            cand_res = {
                "marks": rt_marks,
                "overlap": sc_rt,
                "matchedCount": len(ev_rt),
                "numericBoost": 0.0,
                "evidence": ev_rt,
                "missingPoints": ([] if rt_marks >= item.maxQuestionMarks - 1e-6 else ms_rt[:6]),
                "ruleNote": " ".join(part for part in (rule_note, ded_n) if part).strip()
                or "Evaluated with logical OR/AND mark-scheme operator awareness.",
            }
            if best_route_res is None or (cand_res["marks"], cand_res["overlap"]) > (best_route_res["marks"], best_route_res["overlap"]):
                best_route_res = cand_res
        if best_route_res is not None:
            return best_route_res

    meaningful_keywords = [keyword for keyword in item_keywords if _is_meaningful_keyword(keyword)]
    matched = _matched_keywords(meaningful_keywords, student_tokens, threshold=fuzzy_threshold)
    matched_roots = {m.split("~", 1)[0] for m in matched}
    missing_keywords = [kw for kw in meaningful_keywords if kw not in matched_roots]
    min_required = _minimum_required_matches(meaningful_keywords, item.maxQuestionMarks)
    overlap = len(matched) / max(1, len(meaningful_keywords))
    numeric_boost = _numeric_match_boost(item.criteria, student_text) if len(matched) >= min_required else 0.0
    adjusted_overlap = min(1.0, overlap + numeric_boost)
    if len(matched) < min_required:
        marks = 0.0
        rule_note = (
            f"Strict evidence guard required {min_required} meaningful non-boilerplate match(es); "
            f"only {len(matched)} were found."
        )
    else:
        marks = _marks_from_overlap(adjusted_overlap, item.maxQuestionMarks, thresholds)
    marks, deduction_note = _apply_specific_rule_deductions(marks, item, student_text, retrieved_rules)
    return {
        "marks": marks,
        "overlap": adjusted_overlap,
        "matchedCount": len(matched),
        "numericBoost": numeric_boost,
        "evidence": matched,
        "missingPoints": missing_keywords[:6],
        "ruleNote": " ".join(part for part in (rule_note, deduction_note) if part).strip()
        or "No retrieved rule changed this item.",
    }


def _thresholds_for_rules(retrieved_rules: list[dict[str, Any]], profile: str) -> tuple[dict[str, float], str]:
    thresholds = {"full": 0.85, "three_quarter": 0.65, "half": 0.45, "quarter": 0.25}
    notes = []
    combined = " ".join(str(row.get("rule") or "").lower() for row in retrieved_rules)
    if any(word in combined for word in ("allow", "accept", "ecf", "error carried", "follow through", "spelling variation")):
        adjustment = 0.08 if profile == "evidence" else 0.04
        thresholds = {key: max(0.1, value - adjustment) for key, value in thresholds.items()}
        notes.append("Retrieved leniency rule lowered evidence thresholds.")
    if any(word in combined for word in ("deduct", "penalize", "penalise", "must", "require", "exact")):
        adjustment = 0.04 if profile == "evidence" else 0.06
        thresholds = {key: min(0.95, value + adjustment) for key, value in thresholds.items()}
        notes.append("Retrieved strictness rule raised evidence thresholds.")
    return thresholds, " ".join(notes)


def _apply_specific_rule_deductions(
    marks: float,
    item: RubricItem,
    student_text: str,
    retrieved_rules: list[dict[str, Any]],
) -> tuple[float, str]:
    lower_student = student_text.lower()
    deductions = 0.0
    notes = []

    for rejected in item.rejectedTerms:
        rej_clean = rejected.strip().lower()
        if len(rej_clean) >= 3 and rej_clean in lower_student and marks > 0:
            deductions = max(deductions, min(1.0, item.maxQuestionMarks * 0.5))
            notes.append(f"Penalized rejected mark-scheme term '{rejected}'.")
            break
    for row in retrieved_rules:
        rule = str(row.get("rule") or "").lower()
        if not any(word in rule for word in ("deduct", "penalize", "penalise", "minus", "lose")):
            continue
        if "unit" in rule and "unit" not in lower_student and marks > 0:
            deductions = max(deductions, min(1.0, item.maxQuestionMarks * 0.25))
            notes.append("Applied retrieved unit-deduction rule.")
        if ("significant figure" in rule or "sig fig" in rule) and re.search(r"\d", lower_student) and marks > 0:
            if not re.search(r"\d+\.\d{2,}", lower_student):
                deductions = max(deductions, min(1.0, item.maxQuestionMarks * 0.25))
                notes.append("Applied retrieved significant-figures rule.")
    if deductions:
        marks = max(0.0, _round_half(marks - deductions))
    return marks, " ".join(notes)


def _adjudicate_scores(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    chosen = dict(left if left["marks"] <= right["marks"] else right)
    chosen["evidence"] = sorted(set(left["evidence"]) | set(right["evidence"]))
    chosen["missingPoints"] = list(dict.fromkeys([*left.get("missingPoints", []), *right.get("missingPoints", [])]))[:6]
    chosen["matchedCount"] = min(left["matchedCount"], right["matchedCount"])
    chosen["overlap"] = min(left["overlap"], right["overlap"])
    chosen["numericBoost"] = max(left["numericBoost"], right["numericBoost"])
    chosen["ruleNote"] = _unique_sentences(
        " ".join(part for part in (left.get("ruleNote", ""), right.get("ruleNote", "")) if part)
    )
    return chosen


def _unique_sentences(text: str) -> str:
    seen = set()
    sentences = []
    for sentence in re.split(r"(?<=\.)\s+", text.strip()):
        key = sentence.strip().lower()
        if key and key not in seen:
            seen.add(key)
            sentences.append(sentence.strip())
    return " ".join(sentences)


def _matched_keywords(item_keywords: list[str], student_tokens: set[str], threshold: float = 0.78) -> list[str]:
    matched: list[str] = []
    for keyword in item_keywords:
        if not _is_meaningful_keyword(keyword):
            continue
        if keyword in student_tokens:
            matched.append(keyword)
            continue
        if len(keyword) < 5:
            continue
        best_candidate = ""
        best_ratio = 0.0
        for candidate in student_tokens:
            if candidate.isdigit() or len(candidate) < 5:
                continue
            if keyword in candidate or candidate in keyword:
                best_candidate = candidate
                best_ratio = 1.0
                break
            ratio = SequenceMatcher(None, keyword, candidate).ratio()
            if ratio > best_ratio:
                best_candidate = candidate
                best_ratio = ratio
        if best_ratio >= threshold:
            matched.append(keyword if best_ratio == 1.0 else f"{keyword}~{best_candidate}")
    return matched


def _marks_from_overlap(overlap: float, max_question_marks: float, thresholds: Optional[dict[str, float]] = None) -> float:
    thresholds = thresholds or {"full": 0.85, "three_quarter": 0.65, "half": 0.45, "quarter": 0.25}
    if overlap >= thresholds["full"]:
        fraction = 1.0
    elif overlap >= thresholds["three_quarter"]:
        fraction = 0.75
    elif overlap >= thresholds["half"]:
        fraction = 0.5
    elif overlap >= thresholds["quarter"]:
        fraction = 0.25
    else:
        fraction = 0.0
    return min(max_question_marks, _round_half(max_question_marks * fraction))


def _confidence(overlap: float, has_student_text: bool, item_keywords: list[str]) -> float:
    if not has_student_text or not item_keywords:
        return 0.15
    base = 0.35 + overlap * 0.45
    if len(item_keywords) >= 8:
        base += 0.1
    return round(min(0.9, max(0.1, base)), 2)
