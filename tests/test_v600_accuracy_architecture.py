# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Regression tests for GradeForge v6.0.0 dataset-engineered accuracy architecture (Pillars 1–6)."""

from __future__ import annotations

import unittest
from pathlib import Path

import gradeforge
from gradeforge.precision_finalize import (
    _enforce_post_gate_m_to_a_dependencies,
    finalize_question_breakdown_item,
)
from gradeforge.precision_gates import _enforce_anti_implication_and_double_counting
from gradeforge.precision_rubric import decompose_rubric_item
from gradeforge.rubric_parser import parse_rubric
from gradeforge.schemas import AtomicMarkPoint, PointDecision, PrecisionOptions, RubricItem
from gradeforge.symbolic_verifier import check_numeric_bound_contradiction


DATASET_DIR = Path("/Users/stevensuper/Desktop/GradeForge Dataset")


class TestV600AccuracyArchitecture(unittest.TestCase):
    def test_version_is_6_0_0(self) -> None:
        self.assertEqual(gradeforge.__version__, "6.0.1")

    def test_pillar1_compiled_item_ordered_ms_no_collision(self) -> None:
        """Duplicate original past-paper Q# labels (e.g. two Q8s) must never collide."""
        ms_text = """--- PDF PAGE 1 TEXT ---
PAIRED OFFICIAL MARK SCHEME (ITEM-ORDERED)
Custom Homework
HW Item
HW Page
Official Edexcel Paper & Series
Orig. Q
Marks
Compiled & Source Pages
Item 01
1/2
WMA13/01 · May 2026
Q8
5
p. 2 (src p.20)
Item 02
2/2
WMA13/01 · Oct 2025
Q8
6
p. 3 (src p.22)

--- PDF PAGE 2 TEXT ---
Question Number
Scheme
Marks
8 (a)
sec x = 1/cos x
M1 A1
(2)
(b)
cos 2x = 1/2
M1 A1 A1
(3)
(5 marks)

--- PDF PAGE 3 TEXT ---
Question Number
Scheme
Marks
8 (a)
f'(x) = 2x + 1
M1 A1
(2)
(b)
x = -1/2, y = 3/4
M1 dM1 A1 A1
(4)
(6 marks)
"""
        items = parse_rubric(ms_text, 11.0)
        q_nums = [r.questionNumber for r in items]
        self.assertTrue(any(q.startswith("1") for q in q_nums), q_nums)
        self.assertTrue(any(q.startswith("2") for q in q_nums), q_nums)
        self.assertAlmostEqual(sum(r.maxQuestionMarks for r in items), 11.0, places=2)
        self.assertTrue(all(r.maxQuestionMarks < 20.0 for r in items))

    def test_pillar2_blank_after_filter_flags_review_on_inked_page(self) -> None:
        item = RubricItem(
            questionNumber="8(C)",
            maxQuestionMarks=5.0,
            criteria="M1 A1 dM1 M1 A1 differentiate H and solve dH/dt = 0",
            atomicPoints=[AtomicMarkPoint(pointId=f"P{i}", markCode="M1" if i in (1, 3, 4) else "A1", markType="M" if i in (1, 3, 4) else "A", requirement="step", maxMarks=1.0) for i in range(1, 6)],
        )
        ctx = {
            "rubricItem": item,
            "questionNumber": "8(C)",
            "studentAnswerEvidence": "",
            "pageHasStudentInk": True,
            "hasMultimodalPageImage": True,
            "deterministicSignals": {"vectorZeroStudentInk": False},
        }
        row, warns = finalize_question_breakdown_item(
            raw_row={"questionNumber": "8(C)", "marks": 0.0, "pointLedger": []},
            context=ctx,
            full_student_text="",
            precision=PrecisionOptions(),
        )
        self.assertEqual(row.marks, 0.0)
        self.assertTrue(row.reviewFlag)
        self.assertLessEqual(row.confidence, 0.60)
        self.assertIn("blank_after_filter_needs_visual_check", row.reviewReasons)
        self.assertTrue(any("flagged for visual recovery" in w for w in warns))

    def test_pillar5_numeric_bound_contradiction_catches_false_pi_over_2_claim(self) -> None:
        warn = check_numeric_bound_contradiction("The student's root theta = 1.47 exceeds pi/2, so A1 is withheld.")
        self.assertIsNotNone(warn)
        self.assertIn("1.47", warn or "")
        # Valid inequality claim must NOT fire
        self.assertIsNone(check_numeric_bound_contradiction("The root 1.80 exceeds pi/2."))

    def test_pillar5_implied_method_guard_skips_cascade_when_allowed(self) -> None:
        ledger = [
            PointDecision(pointId="M1", markCode="M1", markType="M", requirement="method", status="not_awarded", awardedMarks=0.0, maxMarks=1.0, verbatimQuote="", rationale="concise"),
            PointDecision(pointId="A1", markCode="A1", markType="A", requirement="0.086%", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="0.086%", rationale="exact"),
        ]
        warns: list[str] = []
        _enforce_post_gate_m_to_a_dependencies(ledger, scheme_allows_ecf=False, q_num="5(B)(II)", warnings=warns, allow_implied_method=True)
        self.assertEqual(ledger[1].awardedMarks, 1.0)
        self.assertEqual(warns, [])

    def test_pillar6_multi_peak_ir_not_revoked_as_double_count(self) -> None:
        ledger = [
            PointDecision(
                pointId="OPT3",
                markCode="B1",
                markType="B",
                requirement="O-H hydroxy 3200-3600",
                status="awarded",
                awardedMarks=1.0,
                maxMarks=1.0,
                verbatimQuote="O-H 3200-3600, C=O 1710-1750",
                rationale="correct",
            ),
            PointDecision(
                pointId="OPT5",
                markCode="B1",
                markType="B",
                requirement="C=O ester 1710-1750",
                status="awarded",
                awardedMarks=1.0,
                maxMarks=1.0,
                verbatimQuote="O-H 3200-3600, C=O 1710-1750",
                rationale="correct",
            ),
        ]
        warns: list[str] = []
        _enforce_anti_implication_and_double_counting(
            ledger,
            student_evidence="O-H 3200-3600, C=O 1710-1750",
            question_stem="Identify two IR peaks.",
            strictness="strict_exam_board",
            q_num="4(C)",
            warnings=warns,
        )
        self.assertEqual(ledger[0].awardedMarks, 1.0)
        self.assertEqual(ledger[1].awardedMarks, 1.0)

    def test_pillar6_atomic_point_sum_integrity_balances_deficit(self) -> None:
        item = RubricItem(
            questionNumber="5(A)",
            maxQuestionMarks=4.0,
            criteria="M1 set r=0; A1 theta=2pi/3; M1 second step",
        )
        dec = decompose_rubric_item(item, question_stem="Find theta.")
        total_atomic = sum(float(p.maxMarks) for p in dec.atomicPoints)
        self.assertGreaterEqual(total_atomic, 4.0 - 1e-6)

    def test_pillar2_recrop_priority_elevates_blank_recovery(self) -> None:
        from gradeforge.gen_postpass import _recrop_priority
        from gradeforge.schemas import BreakdownItem

        row = BreakdownItem(
            questionNumber="8(C)",
            marks=0.0,
            maxQuestionMarks=5.0,
            reasoning="Awarded 0: no readable student response remained after printed-prompt/boilerplate filtering.",
            confidence=0.50,
            reviewFlag=True,
            reviewReasons=["blank_after_filter_needs_visual_check"],
        )
        prio = _recrop_priority(row, {"deterministicSignals": {"answerIsBlank": True, "vectorZeroStudentInk": False}})
        self.assertGreaterEqual(prio, 6.0)
        # True vector-zero-ink blank must stay 0.0 priority
        self.assertEqual(_recrop_priority(row, {"deterministicSignals": {"vectorZeroStudentInk": True}}), 0.0)

    def test_pillar2_single_pdf_non_decreasing_questions_never_scrambled(self) -> None:
        from gradeforge.spatial_page_signals import _order_image_spatial_pages_by_exam_sequence

        pages = [
            {"fileName": "script.pdf", "pageNumber": 1, "explicitMainQuestion": 1, "lines": [{"text": "1.", "x": 0.05, "y": 0.1}, {"text": "21/7", "x": 0.3, "y": 0.12}]},
            {"fileName": "script.pdf", "pageNumber": 2, "explicitMainQuestion": 2, "lines": [{"text": "2.", "x": 0.05, "y": 0.1}, {"text": "21", "x": 0.5, "y": 0.06}]},
            {"fileName": "script.pdf", "pageNumber": 3, "explicitMainQuestion": 3, "lines": [{"text": "3.", "x": 0.05, "y": 0.1}]},
            {"fileName": "script.pdf", "pageNumber": 4, "continuedQuestion": 3, "lines": [{"text": "cont", "x": 0.1, "y": 0.2}, {"text": "4/4", "x": 0.9, "y": 0.95}]},
        ]
        out = _order_image_spatial_pages_by_exam_sequence([dict(p) for p in pages])
        self.assertEqual([p["pageNumber"] for p in out], [1, 2, 3, 4])
        self.assertEqual(out[3].get("continuedQuestion"), 3)

    def test_v600_monochrome_teacher_checkmark_not_strikethrough_prompts(self) -> None:
        ocr_src = (Path(__file__).resolve().parents[1] / "gradeforge" / "handwriting_ocr.py").read_text(encoding="utf-8")
        prm_src = (Path(__file__).resolve().parents[1] / "gradeforge" / "gen_prompts.py").read_text(encoding="utf-8")
        self.assertIn("MONOCHROME TEACHER CHECKMARK", ocr_src)
        self.assertIn("Teacher Checkmarks (✓) on B&W Scans Are NOT Cross-Outs", prm_src)

    def test_v600_scoring_meta_preserves_compiled_provenance(self) -> None:
        item = RubricItem(
            questionNumber="1(C)",
            maxQuestionMarks=4.0,
            criteria="M1 step; A1 final",
            scoringMeta={"compiledItemNumber": 1, "sourceOriginalQuestion": "Q8", "sourceSeries": "WMA13"},
        )
        dec = decompose_rubric_item(item, question_stem="Solve.")
        self.assertEqual(dec.scoringMeta.get("compiledItemNumber"), 1)
        self.assertEqual(dec.scoringMeta.get("sourceOriginalQuestion"), "Q8")
        self.assertTrue(dec.scoringMeta.get("mode"))

    def test_v600_stacked_subparts_and_split_prefix_parser(self) -> None:
        from gradeforge.rubric_compiled import _split_stacked_subparts_row

        row_txt = "5a ; 5b ; 5c | Use a=dv/dt ; t=0 => a=2j ; 11(2t-4)=3t^2-4 ; t=4 ; speed=4sqrt(122) ; Use r=int v ; r=0 ; only t=0 | M1 ; A1 (2) ; M1 ; M1 ; DM1 ; A1 (4) ; M1 ; A1 ; M1 ; A1* (4) ; [10]\n5a M1 ; A1 Powers going down"
        split = _split_stacked_subparts_row(row_txt, "5", 10.0)
        self.assertIsNotNone(split)
        self.assertEqual([(x.questionNumber, x.maxQuestionMarks) for x in split], [("5(A)", 2.0), ("5(B)", 4.0), ("5(C)", 4.0)])

    @unittest.skipUnless(DATASET_DIR.exists(), "Local GradeForge Dataset not mounted (e.g. CI).")
    def test_v600_compiled_ms_preserve_exact_totals_through_compiler(self) -> None:
        from gradeforge.extraction import UploadedDocument, extract_document
        from gradeforge.rubric_cache import compile_or_load_cached_rubric

        p12 = DATASET_DIR / "Edexcel_Mechanics_M2_WME02/Custom_Homeworks/2026-12-11_QK_Q12_1320/Mark_Scheme/WME02_Custom_HW_2026-12-11_QK_Q12_1320_MS.pdf"
        ext12 = extract_document(UploadedDocument("mark_scheme", p12.name, "application/pdf", p12.read_bytes()))
        comp12, rmax12, _ = compile_or_load_cached_rubric(mark_scheme_text=ext12.text, requested_max_marks=122.0, use_cache=False)
        by_q12 = {r.questionNumber: r.maxQuestionMarks for r in comp12}
        self.assertAlmostEqual(sum(by_q12.values()), 122.0, places=2)
        self.assertAlmostEqual(rmax12, 122.0, places=2)
        self.assertEqual((by_q12.get("8(A)"), by_q12.get("8(B)"), by_q12.get("8(C)")), (2.0, 4.0, 4.0))
        self.assertEqual((by_q12.get("10(A)"), by_q12.get("10(B)")), (5.0, 5.0))

        p7 = DATASET_DIR / "Edexcel_Pure_Maths_P3_WMA13/Custom_Homeworks/2026-12-15_QK_Q7_0819/Mark_Scheme/WMA13_Custom_HW_2026-12-15_QK_Q7_0819_MS.pdf"
        ext7 = extract_document(UploadedDocument("mark_scheme", p7.name, "application/pdf", p7.read_bytes()))
        comp7, rmax7, _ = compile_or_load_cached_rubric(mark_scheme_text=ext7.text, requested_max_marks=67.0, use_cache=False)
        by_q7 = {r.questionNumber: r.maxQuestionMarks for r in comp7}
        self.assertAlmostEqual(sum(by_q7.values()), 67.0, places=2)
        self.assertAlmostEqual(rmax7, 67.0, places=2)
        self.assertEqual(by_q7.get("1(C)"), 4.0)

    def test_v600_r2_source_paper_q1_banner_does_not_hijack_item_9(self) -> None:
        from gradeforge.spatial_page_signals import _infer_page_exam_signals

        lines = [
            {"text": "9 EdexcelIALWME02M2October2024.Q1 | 10 marks", "x": 0.06, "y": 0.08},
            {"text": "(a) Find the position vector of P.", "x": 0.08, "y": 0.16},
        ]
        _p_no, main_q, is_cov = _infer_page_exam_signals(lines)
        self.assertFalse(is_cov)
        self.assertEqual(main_q, 9)

    def test_v600_r2_parenthesized_edexcel_units_are_optional(self) -> None:
        from gradeforge.precision_rubric import _extract_required_units_safely

        self.assertEqual(_extract_required_units_safely("t = 0 => a = 2j (ms^-2); r = 87i + 45j (m); t = 4 (s)"), [])
        self.assertIn("m/s", _extract_required_units_safely("Speed = 12 m/s; must include units."))

    def test_v600_r2_math_derivation_skips_prose_double_count_revocation(self) -> None:
        ledger = [
            PointDecision(pointId="OPT1", markCode="B1", markType="B", requirement="integrate v", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="r = (t^3 - 4t)i + (t^2 - 4t)j", rationale="ok"),
            PointDecision(pointId="OPT2", markCode="B1", markType="B", requirement="zero constant", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="r = (t^3 - 4t)i + (t^2 - 4t)j", rationale="ok"),
        ]
        warns: list[str] = []
        _enforce_anti_implication_and_double_counting(
            ledger,
            student_evidence="r = (t^3 - 4t)i + (t^2 - 4t)j",
            question_stem="Find the position vector by integrating velocity v = (3t^2-4)i+(2t-4)j.",
            strictness="strict_exam_board",
            q_num="8(C)",
            warnings=warns,
        )
        self.assertEqual(ledger[0].awardedMarks, 1.0)
        self.assertEqual(ledger[1].awardedMarks, 1.0)

    def test_v600_r2_blank_recovery_feeds_transcription_into_finalize(self) -> None:
        src = (Path(__file__).resolve().parents[1] / "gradeforge" / "gen_postpass.py").read_text(encoding="utf-8")
        self.assertIn('ctx_finalize["studentAnswerEvidence"] = rec_ev', src)
        self.assertIn("context=ctx_finalize", src)

    @unittest.skipUnless(DATASET_DIR.exists(), "Local GradeForge Dataset not mounted (e.g. CI).")
    def test_live_17_mark_schemes_parse_exact(self) -> None:
        from gradeforge.extraction import UploadedDocument, extract_document

        cases = [
            (60.0, "CAIE_Chemistry_9701/2025_May-Jun_9701_21/Mark_Scheme/9701_s25_ms_21.pdf"),
            (75.0, "Edexcel_Further_Maths_F2_WFM02/2025_Jan_WFM02_01/Mark_Scheme/WFM02_01_2025_Jan_MS.pdf"),
            (75.0, "Edexcel_Pure_Maths_P3_WMA13/2024_Oct_WMA13_01/Mark_Scheme/WMA13_01_2024_Oct_MS.pdf"),
            (67.0, "Edexcel_Pure_Maths_P3_WMA13/Custom_Homeworks/2026-12-15_QK_Q7_0819/Mark_Scheme/WMA13_Custom_HW_2026-12-15_QK_Q7_0819_MS.pdf"),
            (76.0, "Edexcel_Pure_Maths_P3_WMA13/Custom_Homeworks/2026-12-16_P3_Functions/Mark_Scheme/WMA13_Custom_HW_2026-12-16_P3_Functions_MS.pdf"),
            (130.0, "Edexcel_Mechanics_M2_WME02/Custom_Homeworks/2026-12-10_QK_Q10_1045/Mark_Scheme/WME02_Custom_HW_2026-12-10_QK_Q10_1045_MS.pdf"),
            (122.0, "Edexcel_Mechanics_M2_WME02/Custom_Homeworks/2026-12-11_QK_Q12_1320/Mark_Scheme/WME02_Custom_HW_2026-12-11_QK_Q12_1320_MS.pdf"),
        ]
        for exp, rel in cases:
            p = DATASET_DIR / rel
            ext = extract_document(UploadedDocument("mark_scheme", p.name, "application/pdf", p.read_bytes()))
            items = parse_rubric(ext.text or "", exp)
            tot = round(sum(float(r.maxQuestionMarks) for r in items), 2)
            self.assertAlmostEqual(tot, exp, delta=0.5, msg=f"{p.name}: got {tot}/{exp}")
            self.assertTrue(all(r.maxQuestionMarks < 20.0 for r in items), msg=f"Oversized item in {p.name}")


if __name__ == "__main__":
    unittest.main()
