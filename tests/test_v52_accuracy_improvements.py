# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from gradeforge import config
from gradeforge.benchmark import evaluate_heuristic_replay_impact, prune_regressing_heuristics
from gradeforge.extraction import ExtractedDocument
from gradeforge.gen_orchestrator import grade_with_gpt_precision
from gradeforge.gen_postpass import apply_sibling_symbolic_ft_reconciliation
from gradeforge.gen_prompts import _select_moderation_candidates
from gradeforge.gen_reorg_and_batches import (
    _is_targeted_high_dpi_roi_jpeg,
    needs_proactive_high_dpi_crop,
    prepare_high_dpi_roi_crop,
)
from gradeforge.math_units import extract_subpart_algebraic_bindings, verify_symbolic_follow_through
from gradeforge.precision import build_precision_question_contexts, finalize_question_breakdown_item
from gradeforge.rag import retrieve_relevant_rules, retrieve_scoped_rules
from gradeforge.rubric import grade_with_rules, parse_rubric
from gradeforge.rubric_cache import (
    clear_compiled_rubric_cache,
    compile_or_load_cached_rubric,
    detect_mark_parts_together_groups,
    sanitize_mark_scheme_table_artifacts,
)
from gradeforge.schemas import AtomicMarkPoint, BreakdownItem, MarkingResult, PrecisionOptions, RubricItem
from gradeforge.spatial_page_signals import _detect_page_booklet_metadata
from gradeforge.spatial_pages import _close_top_grouped_printed_block
from gradeforge.spatial_uncertainty import (
    detect_uncertain_student_spans,
    partition_unclaimed_main_question_lines,
)
from gradeforge.utils import feedback_to_rule


class V52AccuracyImprovementsTests(unittest.TestCase):
    def _high_res_png(self, w: int = 1800, h: int = 2400) -> bytes:
        img = Image.new("RGB", (w, h), (255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_high_dpi_roi_crop_proactive_and_recrop_gates(self) -> None:
        hi_png = self._high_res_png()
        roi = prepare_high_dpi_roi_crop(hi_png, y_band=(0.6, 0.9), max_side=1800)
        self.assertTrue(_is_targeted_high_dpi_roi_jpeg(roi))
        with Image.open(io.BytesIO(roi)) as im_roi:
            self.assertGreaterEqual(max(im_roi.size), 1300)

        self.assertTrue(
            needs_proactive_high_dpi_crop(
                {"questionNumber": "7(C)", "deterministicSignals": {"crossPartMathConsistency": ["near miss"]}}
            )
        )
        self.assertTrue(
            needs_proactive_high_dpi_crop(
                {"questionNumber": "4(II)", "questionStem": "Find matrix B^(-1)", "criteria": "det(B)=3a+8"}
            )
        )

        ms = ExtractedDocument(role="mark_scheme", fileName="ms.txt", text="7(c) [3 marks]\nM1: solves equation\nA1: 0.199\nA1: 8.464")
        st = ExtractedDocument(role="student_paper", fileName="s.txt", text="7(c) solves equation, x = 0.199, x = 8.461")
        rub_it = parse_rubric(ms.text, 3.0)[0]
        v_mock = grade_with_rules(student_documents=[st], mark_scheme_document=ms, marker_specs_document=None, max_marks=3.0)

        rescued_payloads = [
            (json.dumps({"breakdown": [{"questionNumber": "7(C)", "marks": 2.0, "confidence": 0.70, "pointLedger": [{"pointId": "P1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "solves equation"}, {"pointId": "P2", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "0.199"}, {"pointId": "P3", "awardedMarks": 0.0, "maxMarks": 1.0, "status": "not_awarded", "verbatimQuote": ""}]}]}), {"usage": {}}),
            (json.dumps({"breakdown": [{"questionNumber": "7(C)", "marks": 3.0, "confidence": 0.92, "pointLedger": [{"pointId": "P1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "solves equation"}, {"pointId": "P2", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "0.199"}, {"pointId": "P3", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "8.464"}]}]}), {"usage": {}}),
        ]
        idx1 = {"i": 0}

        def caller_good(_p, **_kw):
            r = rescued_payloads[min(idx1["i"], 1)]
            idx1["i"] += 1
            return r

        res_good = grade_with_gpt_precision(
            student_documents=[st],
            mark_scheme_document=ms,
            precomputed_rubric=[rub_it],
            student_pages_meta=[{"pageNumber": 1, "globalIndex": 1, "pngBytes": hi_png, "rawPngBytes": hi_png}],
            max_marks=3.0,
            expected_total_score=None,
            subject="Mathematics",
            heuristics=[],
            provider={"provider": "deepseek", "model": "deepseek-flash"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(enableTargetedHighDpiRecrop=True, markGranularity=1.0),
            verifier_result=v_mock,
            base_warnings=[],
            api_caller=caller_good,
        )
        self.assertEqual(res_good.totalAwarded, 3.0)
        self.assertTrue(res_good.audit["highDpiRecrop"]["invoked"])
        self.assertEqual(res_good.audit["highDpiRecrop"]["acceptedQuestions"], ["7(C)"])

        # Negative control: noisier lower-confidence recrop must be rejected
        noisy_payloads = [
            rescued_payloads[0],
            (json.dumps({"breakdown": [{"questionNumber": "7(C)", "marks": 0.0, "confidence": 0.55, "pointLedger": [{"pointId": "P1", "awardedMarks": 0.0, "maxMarks": 1.0, "status": "not_awarded", "verbatimQuote": ""}, {"pointId": "P2", "awardedMarks": 0.0, "maxMarks": 1.0, "status": "not_awarded", "verbatimQuote": ""}, {"pointId": "P3", "awardedMarks": 0.0, "maxMarks": 1.0, "status": "not_awarded", "verbatimQuote": ""}]}]}), {"usage": {}}),
        ]
        idx2 = {"i": 0}

        def caller_noisy(_p, **_kw):
            r = noisy_payloads[min(idx2["i"], 1)]
            idx2["i"] += 1
            return r

        res_noisy = grade_with_gpt_precision(
            student_documents=[st],
            mark_scheme_document=ms,
            precomputed_rubric=[rub_it],
            student_pages_meta=[{"pageNumber": 1, "globalIndex": 1, "pngBytes": hi_png, "rawPngBytes": hi_png}],
            max_marks=3.0,
            expected_total_score=None,
            subject="Mathematics",
            heuristics=[],
            provider={"provider": "deepseek", "model": "deepseek-flash"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(enableTargetedHighDpiRecrop=True, markGranularity=1.0),
            verifier_result=v_mock,
            base_warnings=[],
            api_caller=caller_noisy,
        )
        self.assertEqual(res_noisy.totalAwarded, 2.0)
        self.assertEqual(res_noisy.audit["highDpiRecrop"]["acceptedQuestions"], [])

    def test_uncertainty_gated_micro_moderation_priority_and_zero_call_when_confident(self) -> None:
        rows = [
            BreakdownItem(questionNumber=f"{i}(A)", marks=4.0, maxQuestionMarks=4.0, reasoning="ok", confidence=0.98)
            for i in range(1, 6)
        ] + [
            BreakdownItem(
                questionNumber="6(C)",
                marks=3.0,
                maxQuestionMarks=4.0,
                reasoning="sympy check",
                confidence=0.72,
                sympyNote="Diagnostic check: mismatch",
                reviewFlag=True,
                reviewReasons=["Low confidence"],
            ),
            BreakdownItem(questionNumber="8(B)", marks=2.0, maxQuestionMarks=5.0, reasoning="check", confidence=0.76, reviewFlag=True),
        ]
        ctxs = [{"questionNumber": r.questionNumber, "deterministicSignals": {}} for r in rows]

        cands_frugal = _select_moderation_candidates(rows, ctxs, frugal_mode=True)
        q_sel = {c["questionNumber"] for c in cands_frugal}
        self.assertEqual(q_sel, {"6(C)", "8(B)"})

        cands_micro = _select_moderation_candidates(rows, ctxs, frugal_mode=True, micro_only=True)
        self.assertLessEqual(len(cands_micro), 3)
        self.assertEqual({c["questionNumber"] for c in cands_micro}, {"6(C)", "8(B)"})

        confident_rows = [BreakdownItem(questionNumber="1(A)", marks=4.0, maxQuestionMarks=4.0, reasoning="ok", confidence=0.97)]
        self.assertEqual(_select_moderation_candidates(confident_rows, ctxs[:1], frugal_mode=True, micro_only=True), [])

    def test_cross_part_symbolic_ecf_ft_promotion_and_cao_protection(self) -> None:
        binds = extract_subpart_algebraic_bindings("a = 1200, b = 1.5\nx = 0")
        self.assertEqual(binds["a"], "1200")
        self.assertEqual(binds["b"], "1.5")

        ft_hit = verify_symbolic_follow_through(
            student_candidates=["8000"],
            target_candidates=["a * b^3"],
            upstream_student_bindings={"a": "1000", "b": "2"},
            upstream_scheme_bindings={"a": "1200", "b": "1.4"},
        )
        self.assertIsNotNone(ft_hit)

        r5a = RubricItem(
            questionNumber="5(A)",
            maxQuestionMarks=2.0,
            criteria="A1: k = 9/2 ; B1: y = 7",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="A1", markType="A", requirement="k = 9/2", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="B1", markType="B", requirement="y = 7", maxMarks=1.0),
            ],
        )
        r5c_ft = RubricItem(
            questionNumber="5(C)",
            maxQuestionMarks=1.0,
            criteria="B1ft: B = (9/k, -2)",
            atomicPoints=[AtomicMarkPoint(pointId="P1", markCode="B1ft", markType="B", requirement="(9/k, -2)", maxMarks=1.0)],
        )
        r5c_cao = RubricItem(
            questionNumber="5(C)",
            maxQuestionMarks=1.0,
            criteria="A1cao: (9/k, -2)",
            atomicPoints=[AtomicMarkPoint(pointId="P1", markCode="A1cao", markType="A", requirement="(9/k, -2)", maxMarks=1.0)],
        )

        ctxs_ft = build_precision_question_contexts(
            rubric=[r5a, r5c_ft],
            student_text="5(a) k = 5, y = 7\n5(c) B = (9/5, -2)",
            marker_specs_text="",
            manual_context="",
            subject="Mathematics",
            memory_rows=[],
            has_multimodal_images=False,
        )
        bd_ft = [
            BreakdownItem(questionNumber="5(A)", marks=1.0, maxQuestionMarks=2.0, reasoning="y=7", scannedAnswer="k = 5, y = 7"),
            BreakdownItem(
                questionNumber="5(C)",
                marks=0.0,
                maxQuestionMarks=1.0,
                reasoning="miss",
                scannedAnswer="(9/5, -2)",
                pointLedger=[{"pointId": "P1", "markCode": "B1ft", "markType": "B", "requirement": "(9/k, -2)", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "(9/5, -2)"}],
            ),
        ]
        bd_prom, prom_qs, _ = apply_sibling_symbolic_ft_reconciliation(
            breakdown=bd_ft,
            question_contexts=ctxs_ft,
            precision=PrecisionOptions(markGranularity=1.0),
            raw_student_text="5(a) k = 5\n5(c) (9/5, -2)",
            verifier_result=MarkingResult(totalAwarded=1.0, maxMarks=3.0, breakdown=bd_ft, overallFeedback="", engine="test"),
        )
        self.assertIn("5(C)", prom_qs)
        self.assertEqual(bd_prom[1].marks, 1.0)
        self.assertTrue(bd_prom[1].ecfApplied)

        # Negative control: A1cao must never receive FT promotion
        ctxs_cao = build_precision_question_contexts(
            rubric=[r5a, r5c_cao],
            student_text="5(a) k = 5\n5(c) (9/5, -2)",
            marker_specs_text="",
            manual_context="",
            subject="Mathematics",
            memory_rows=[],
            has_multimodal_images=False,
        )
        bd_cao = [
            BreakdownItem(questionNumber="5(A)", marks=1.0, maxQuestionMarks=2.0, reasoning="y=7", scannedAnswer="k = 5"),
            BreakdownItem(
                questionNumber="5(C)",
                marks=0.0,
                maxQuestionMarks=1.0,
                reasoning="miss",
                scannedAnswer="(9/5, -2)",
                pointLedger=[{"pointId": "P1", "markCode": "A1cao", "markType": "A", "requirement": "(9/k, -2)", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "(9/5, -2)"}],
            ),
        ]
        bd_cao_out, prom_cao, _ = apply_sibling_symbolic_ft_reconciliation(
            breakdown=bd_cao,
            question_contexts=ctxs_cao,
            precision=PrecisionOptions(markGranularity=1.0),
            raw_student_text="5(a) k = 5\n5(c) (9/5, -2)",
            verifier_result=MarkingResult(totalAwarded=1.0, maxMarks=3.0, breakdown=bd_cao, overallFeedback="", engine="test"),
        )
        self.assertEqual(prom_cao, [])
        self.assertEqual(bd_cao_out[1].marks, 0.0)

    def test_cached_ms_compiler_mark_together_and_raster_cutoff(self) -> None:
        ms_dirty = (
            "Question | Answer | Marks | Guidance\n"
            "AO1 1.1b\n"
            "WFM02/01\n"
            "1(a) [2 marks]\n"
            "M1: y=v sec x\n"
            "A1*: cso show that sec^3 x\n"
            "1(b) [4 marks]\n"
            "Mark parts (a) and (b) together\n"
            "M1: integrates\n"
            "A1ft: y = tan x sec^2 x + c sec^3 x isw"
        )
        cleaned = sanitize_mark_scheme_table_artifacts(ms_dirty)
        self.assertNotIn("Question | Answer", cleaned)
        self.assertNotIn("AO1 1.1b", cleaned)

        with tempfile.TemporaryDirectory(prefix="gf_rc_") as tmp:
            with patch.object(config, "DB_FILE", Path(tmp) / "rc.db"):
                clear_compiled_rubric_cache()
                rub1, m1, aud1 = compile_or_load_cached_rubric(mark_scheme_text=ms_dirty, requested_max_marks=6.0)
                rub2, m2, aud2 = compile_or_load_cached_rubric(mark_scheme_text=ms_dirty, requested_max_marks=6.0)
                self.assertFalse(aud1["rubricCacheHit"])
                self.assertTrue(aud2["rubricCacheHit"])
                self.assertEqual((m1, m2), (6.0, 6.0))
                self.assertTrue(any(f.get("ft") and f.get("isw") for f in (rub2[1].scoringMeta.get("pointFlags") or {}).values()))
                self.assertTrue(any(f.get("cso") for f in (rub2[0].scoringMeta.get("pointFlags") or {}).values()))
                tog = detect_mark_parts_together_groups(ms_dirty, rub2)
                self.assertEqual(tog.get("1(A)"), ["1(B)"])

                # Mark parts (a) and (b) together allows cross-part working while unflagged parts stay isolated
                shared = "(a) x = 1\n(b) u = cos x"
                r_tog = RubricItem(
                    questionNumber="1(A)",
                    maxQuestionMarks=2.0,
                    criteria="B1: x=1 ; B1: u=cos x",
                    atomicPoints=[
                        AtomicMarkPoint(pointId="P1", markCode="B1", markType="B", requirement="x=1", maxMarks=1.0),
                        AtomicMarkPoint(pointId="P2", markCode="B1", markType="B", requirement="u=cos x", maxMarks=1.0),
                    ],
                    scoringMeta={"markTogetherSiblings": ["1(B)"]},
                )
                fin_tog, _ = finalize_question_breakdown_item(
                    raw_row={
                        "questionNumber": "1(A)",
                        "marks": 2.0,
                        "studentTranscription": shared,
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "x = 1"},
                            {"pointId": "P2", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "u = cos x"},
                        ],
                    },
                    context={"subject": "Mathematics", "rubricItem": r_tog, "studentAnswerEvidence": shared, "markTogetherSiblings": ["1(B)"], "hasMultimodalPageImage": True},
                    full_student_text=shared,
                    precision=PrecisionOptions(markGranularity=1.0),
                )
                self.assertEqual(fin_tog.marks, 2.0)

        # Raster topPrintedCutoffY clamp when body_freehand == []
        raster_lines = [
            {"text": "6. Find the general solution of the differential equation.", "x": 0.08, "y": 0.12, "w": 0.6, "h": 0.02},
            {"text": "(Total 7 marks)", "x": 0.72, "y": 0.19, "w": 0.14, "h": 0.02},
            {"text": "(a) dy/dx = 3x^2 + 2 => y = x^3 + 2x + c", "x": 0.12, "y": 0.24, "w": 0.5, "h": 0.025},
        ]
        meta_ras = _detect_page_booklet_metadata(
            lines=raster_lines,
            plain_text="\n".join(ln["text"] for ln in raster_lines),
            freehand_boxes=[],
        )
        self.assertGreaterEqual(float(meta_ras["topPrintedCutoffY"]), 0.12)
        self.assertLess(float(meta_ras["topPrintedCutoffY"]), 0.24)

    def test_scoped_teacher_override_isolation_and_replay_gate(self) -> None:
        good_rule = feedback_to_rule(
            correction="Accept (1/12)n(n+1)(3n^2+11n+4) on Q1",
            accuracy="too_strict",
            question_number="1",
            subject="Mathematics",
            result={"paperTitle": "WFM01/01 Jan", "totalAwarded": 3.0, "maxMarks": 4.0},
        )
        self.assertEqual(good_rule["paperCode"], "WFM01/01")
        self.assertEqual(good_rule["questionId"], "1")
        self.assertEqual(
            retrieve_relevant_rules(subject="Mathematics", query="Q1 quadratic factor", rows=[good_rule], exclude_paper_question_scoped=True),
            [],
        )
        self.assertEqual(
            len(retrieve_scoped_rules(subject="Mathematics", query="1 factorization", rows=[good_rule], paper_code="WFM01/01", question_id="1")),
            1,
        )

        self.assertTrue(evaluate_heuristic_replay_impact(good_rule)["accepted"])
        bad_rule = {
            "subject": "Chemistry",
            "questionType": "Overall",
            "rule": "Deduct 1 mark if missing explicit significant figures on final answer.",
            "source": "teacher_feedback",
        }
        res_bad = evaluate_heuristic_replay_impact(bad_rule)
        self.assertFalse(res_bad["accepted"])
        self.assertLess(res_bad["exactMatchDelta"], 0)
        kept, rejected = prune_regressing_heuristics([good_rule, bad_rule])
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(rejected), 1)

    def test_top_grouped_printed_block_closure_and_dotted_slot_safety(self) -> None:
        q9_lines = [
            {"text": "Solutions relying on calculator technology are not acceptable.", "x": 0.10, "y": 0.16, "w": 0.46, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "yA", "x": 0.42, "y": 0.18, "w": 0.026, "h": 0.016, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "v=f(x)", "x": 0.62, "y": 0.25, "w": 0.065, "h": 0.016, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "x = k", "x": 0.35, "y": 0.36, "w": 0.049, "h": 0.016, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "Figure 2", "x": 0.10, "y": 0.39, "w": 0.07, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "Figure 2 shows a sketch of the curve with equation", "x": 0.10, "y": 0.41, "w": 0.39, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "y = |2 - 4ln(x+1)|, x > k", "x": 0.40, "y": 0.43, "w": 0.23, "h": 0.018, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "Given that the curve", "x": 0.10, "y": 0.48, "w": 0.16, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "• has an asymptote at x = k", "x": 0.10, "y": 0.50, "w": 0.22, "h": 0.018, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "(a) state the value of k [1]", "x": 0.10, "y": 0.55, "w": 0.80, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "(c) Using algebra and showing your working, find the set of values of x such that", "x": 0.10, "y": 0.68, "w": 0.63, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "|2 - 4ln(x+1)| > 3", "x": 0.45, "y": 0.70, "w": 0.16, "h": 0.018, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "a) k = -1", "x": 0.12, "y": 0.76, "w": 0.14, "h": 0.025, "ocrLayer": "student_answer", "isPrintedQuestion": False},
        ]
        _close_top_grouped_printed_block(q9_lines)
        for ln in q9_lines[:-1]:
            self.assertEqual(ln["ocrLayer"], "printed_question", msg=f"Printed/figure line leaked: {ln['text']}")
        self.assertEqual(q9_lines[-1]["ocrLayer"], "student_answer")

        caie_lines = [
            {"text": "(a) Define acceleration.", "x": 0.08, "y": 0.15, "w": 0.30, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True},
            {"text": "rate of change of velocity", "x": 0.12, "y": 0.20, "w": 0.32, "h": 0.022, "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"text": "....................................................", "x": 0.12, "y": 0.23, "w": 0.60, "h": 0.010, "ocrLayer": "printed_question", "isPrintedQuestion": True},
        ]
        _close_top_grouped_printed_block(caie_lines)
        self.assertEqual(caie_lines[1]["ocrLayer"], "student_answer")

    def test_noisy_subpart_partitioning_and_uncertain_digit_squiggle_detection(self) -> None:
        rows = [
            BreakdownItem(questionNumber="9(a)", marks=1.0, maxQuestionMarks=1.0, reasoning="Correct k=-1", scannedAnswer="k = -1", confidence=0.9),
            BreakdownItem(questionNumber="9(b)(i)", marks=1.0, maxQuestionMarks=1.0, reasoning="Correct y=2", scannedAnswer="|2 - 4ln(0+1)| = 2", confidence=0.9),
            BreakdownItem(questionNumber="9(b)(ii)", marks=1.0, maxQuestionMarks=2.0, reasoning="Starts ln(x+1)=1/2", scannedAnswer="2 - 4ln(x+1) = 0 => x = e^(1/2) - 1", confidence=0.8),
        ]
        pool = [
            {"lineIndex": 1, "page": 9, "x": 0.12, "y": 0.76, "w": 0.14, "h": 0.028, "text": "914=", "words": [{"text": "914=", "x": 0.12, "y": 0.76, "w": 0.14, "h": 0.028}]},
            {"lineIndex": 2, "page": 9, "x": 0.11, "y": 0.82, "w": 0.43, "h": 0.030, "text": "bif:: (2-414 (071)1 =2", "words": [{"text": "bif::", "x": 0.11, "y": 0.82, "w": 0.06, "h": 0.028}, {"text": "(2-414(071)1", "x": 0.18, "y": 0.82, "w": 0.24, "h": 0.030}, {"text": "=2", "x": 0.44, "y": 0.82, "w": 0.06, "h": 0.028}]},
            {"lineIndex": 3, "page": 9, "x": 0.22, "y": 0.87, "w": 0.50, "h": 0.030, "text": "2 - 4ln(x+1) = 0", "words": [{"text": "2-4ln(x+1)=0", "x": 0.22, "y": 0.87, "w": 0.30, "h": 0.030}]},
        ]
        repart = partition_unclaimed_main_question_lines("9", rows, pool, {"9a": []}, {})
        self.assertEqual([ln["lineIndex"] for ln in repart.get("9a", [])], [1])
        self.assertEqual([ln["lineIndex"] for ln in repart.get("9bi", [])], [2])
        self.assertEqual([ln["lineIndex"] for ln in repart.get("9bii", [])], [3])

        row_10d = BreakdownItem(
            questionNumber="10(d)(ii)",
            marks=0.0,
            maxQuestionMarks=1.0,
            reasoning="Student wrote x = 260",
            scannedAnswer="x = 260",
            confidence=0.6,
        )
        uncertain_lines = [
            {
                "page": 11,
                "x": 0.35,
                "y": 0.84,
                "w": 0.16,
                "h": 0.025,
                "text": "x = 268",
                "altCandidates": [("x = 260", 0.55)],
                "words": [
                    {"text": "x=", "x": 0.35, "y": 0.84, "w": 0.04, "h": 0.025},
                    {"text": "268", "x": 0.40, "y": 0.84, "w": 0.07, "h": 0.025},
                ],
            }
        ]
        spans = detect_uncertain_student_spans(uncertain_lines, row=row_10d)
        self.assertTrue(spans)
        self.assertEqual(spans[0].rawText, "268")
        self.assertEqual(spans[0].estimatedText, "260")
        self.assertTrue(any(c in spans[0].candidates for c in ("8", "0")))

    def test_ui_renders_thin_blue_squiggly_underline_for_uncertain_spans(self) -> None:
        root = Path(__file__).resolve().parent.parent
        renderer_js = (root / "ui" / "js" / "workbench_renderer.js").read_text(encoding="utf-8")
        workbench_css = (root / "ui" / "styles" / "workbench.css").read_text(encoding="utf-8")
        self.assertIn("uncertain-squiggle-overlay", renderer_js)
        self.assertIn("uncertainSpans", renderer_js)
        self.assertIn(".uncertain-squiggle-overlay", workbench_css)
        self.assertIn(".legend-squiggly", workbench_css)


if __name__ == "__main__":
    unittest.main()
