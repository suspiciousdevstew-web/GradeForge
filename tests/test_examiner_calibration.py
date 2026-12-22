from __future__ import annotations

import unittest
from PIL import Image, ImageDraw

import gradeforge
from gradeforge.extraction import (
    _page_has_upright_native_headers,
    clean_corrupted_math_font_text,
    has_corrupted_cambria_math_glyphs,
)
from gradeforge.heuristics import extract_heuristics_from_text
from gradeforge.math_units import compute_cross_part_math_consistency_hints
from gradeforge.ocr_enhance import (
    detect_red_examiner_ink_ratio,
    orient_and_deskew_rgb,
    strip_red_examiner_annotations_rgb,
)
from gradeforge.precision import (
    build_precision_question_contexts,
    decompose_rubric_item,
    finalize_question_breakdown_item,
)
from gradeforge.reports import build_pdf_report, build_report_html
from gradeforge.schemas import PrecisionOptions, RubricItem


class V33ExaminerCalibrationTests(unittest.TestCase):
    def test_version_bumped_to_3_3_0(self) -> None:
        self.assertGreaterEqual(tuple(int(x) for x in gradeforge.__version__.split(".")), (3, 3, 0))

    def test_q3b_upright_native_header_lock_prevents_180_flip(self) -> None:
        native_page_9 = "Question 3 continued\nDO NOT WRITE IN THIS AREA\n*P75716A0932*\nTurn over"
        self.assertTrue(_page_has_upright_native_headers(native_page_9, delta_cw=0))
        self.assertFalse(_page_has_upright_native_headers(native_page_9, delta_cw=180))

        # Sparse portrait page locked upright must stay at 0 deg rotation
        canvas = Image.new("RGB", (800, 1120), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        draw.text((80, 140), "f(x) = 1/2 + 3(x-2) + 9/16(x-2)^2 + 145/128(x-2)^3", fill=(18, 18, 18))
        oriented_rgb, rot_deg, skew_deg, _obs = orient_and_deskew_rgb(
            canvas, max_side=1200, enable_deskew=False, lock_upright=True
        )
        self.assertEqual(rot_deg, 0)
        self.assertEqual(skew_deg, 0.0)
        self.assertEqual(oriented_rgb.size[0] < oriented_rgb.size[1], True)

    def test_q3a_q3b_cross_part_taylor_factorial_consistency_hint(self) -> None:
        r3a = decompose_rubric_item(
            RubricItem(
                questionNumber="3(A)",
                maxQuestionMarks=6.0,
                criteria="M1: product rule ; A1: d3y/dx3 = 435/64",
            )
        )
        r3b = decompose_rubric_item(
            RubricItem(
                questionNumber="3(B)",
                maxQuestionMarks=2.0,
                criteria="M1: Taylor series ; A1: y = 1/2 + 3(x-2) + 9/16(x-2)^2 + 145/128(x-2)^3",
            )
        )
        student_script = (
            "3(a) d3y/dx3 = 405/64\n"
            "3(b) f(x) = 1/2 + 3(x-2) + 9/16(x-2)^2 + (435/64)/3!(x-2)^3 = 1/2 + 3(x-2) + 9/16(x-2)^2 + 145/128(x-2)^3"
        )
        ctxs = build_precision_question_contexts(
            rubric=[r3a, r3b],
            student_text=student_script,
            marker_specs_text="",
            manual_context="",
            subject="Further Mathematics",
            memory_rows=[],
        )
        q3a_signals = ctxs[0]["deterministicSignals"]
        self.assertIn("crossPartMathConsistency", q3a_signals)
        joined_hints = " ".join(q3a_signals["crossPartMathConsistency"])
        self.assertIn("145/128", joined_hints)
        self.assertIn("435/64", joined_hints)

    def test_q4b_alternative_method_attached_to_atomic_examiner_note(self) -> None:
        r4b = decompose_rubric_item(
            RubricItem(
                questionNumber="4(B)",
                maxQuestionMarks=5.0,
                criteria=(
                    "M1: writes out at least 3 rows of differences\n"
                    "M1: cancels terms cleanly\n"
                    "A1: 3/2 - 2/(n+1) + 1/(n+2)\n"
                    "M1: common denominator (n+1)(n+2)\n"
                    "A1: (3n^2 + 5n + 2) / (2(n+1)(n+2)) -> (3n^2 + 5n) / (2(n+1)(n+2))?\n"
                    "Alternative method: establishes 3/2 or algebraic terms implies M1A1"
                ),
            )
        )
        self.assertEqual(len(r4b.atomicPoints), 5)
        notes = [pt.examinerNote for pt in r4b.atomicPoints if pt.examinerNote]
        self.assertTrue(any("establishes 3/2" in n for n in notes))

    def test_q5b_show_all_stages_withholds_mark_when_limit_substitution_skipped(self) -> None:
        r5b = decompose_rubric_item(
            RubricItem(
                questionNumber="5(B)",
                maxQuestionMarks=6.0,
                criteria=(
                    "M1: area formula 1/2 integral r^2 dtheta\n"
                    "M1: expands integrand\n"
                    "A1: correct trig integrand\n"
                    "M1: integrates to ln|cos(theta/2)| and tan(theta/2)\n"
                    "dM1: substitutes limits 0 and 2pi/3\n"
                    "A1: 2sqrt(3)ln 2 + 2pi/3 + sqrt(3)\n"
                    "Examiner note: Must see evidence of substitution of limits."
                ),
            ),
            question_stem="In this question you must show all stages of your working. Find the exact area of R.",
        )
        student_ev = (
            "Area = 1/2 [2theta - 4sqrt(3)ln|cos(theta/2)| + 2tan(theta/2)]_0^{2pi/3}\n"
            "= 2sqrt(3)ln 2 + 2pi/3 + sqrt(3)"
        )
        ctx = {
            "rubricItem": r5b,
            "studentAnswerEvidence": student_ev,
            "detectedQuestionStem": r5b.questionStem,
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        raw_row = {
            "questionNumber": "5(B)",
            "marks": 6.0,
            "confidence": 0.92,
            "pointLedger": [
                {
                    "pointId": pt.pointId,
                    "markCode": pt.markCode,
                    "requirement": pt.requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "2sqrt(3)ln 2 + 2pi/3 + sqrt(3)",
                    "rationale": "Awarded",
                }
                for pt in r5b.atomicPoints
            ],
            "reasoning": "All 6 marks awarded.",
        }
        row, warns = finalize_question_breakdown_item(
            raw_row=raw_row,
            context=ctx,
            full_student_text=student_ev,
            precision=PrecisionOptions(markGranularity=1.0, strictness="strict_exam_board"),
        )
        self.assertEqual(row.marks, 5.0)
        self.assertTrue(any("limit-substitution" in w for w in warns))

    def test_q6a_missing_exponential_factor_on_general_solution_revokes_a1(self) -> None:
        r6a = decompose_rubric_item(
            RubricItem(
                questionNumber="6(A)",
                maxQuestionMarks=6.0,
                criteria=(
                    "M1: auxiliary equation m^2 - m + 37/4 = 0\n"
                    "A1: m = 1/2 +- 3i\n"
                    "A1: CF = e^(1/2 x)(A cos 3x + B sin 3x)\n"
                    "M1: tries y = lambda e^(5x)\n"
                    "A1: lambda = 2/39\n"
                    "A1ft: y = e^(1/2 x)(A cos 3x + B sin 3x) + 2/39 e^(5x)"
                ),
            )
        )
        student_ev = (
            "m = 1/2 +- 3i, CF = e^(1/2 x)(A cos 3x + B sin 3x)\n"
            "PI: let y = k e^(5x) => 39k = 2 => k = 2/39\n"
            "y = CF + PI = e^(1/2 x)(A cos 3x + B sin 3x) + 2/39"
        )
        ctx = {
            "rubricItem": r6a,
            "studentAnswerEvidence": student_ev,
            "detectedQuestionStem": "",
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        raw_row = {
            "questionNumber": "6(A)",
            "marks": 6.0,
            "confidence": 0.93,
            "pointLedger": [
                {
                    "pointId": pt.pointId,
                    "markCode": pt.markCode,
                    "requirement": pt.requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "y = CF + PI = e^(1/2 x)(A cos 3x + B sin 3x) + 2/39",
                    "rationale": "General solution formed.",
                }
                for pt in r6a.atomicPoints
            ],
            "reasoning": "Full 6/6 marks credited.",
        }
        row, warns = finalize_question_breakdown_item(
            raw_row=raw_row,
            context=ctx,
            full_student_text=student_ev,
            precision=PrecisionOptions(markGranularity=1.0, strictness="strict_exam_board"),
        )
        self.assertEqual(row.marks, 5.0)
        self.assertEqual(row.pointLedger[-1].awardedMarks, 0.0)
        self.assertIn("5/6", row.reasoning)
        self.assertTrue(any("omitted exponential factor" in w for w in warns))

    def test_q7c_multi_root_margin_digit_ocr_near_miss_hint(self) -> None:
        hints = compute_cross_part_math_consistency_hints(
            [
                {
                    "questionNumber": "7(C)",
                    "mainQuestionGroup": "7",
                    "criteria": "A1: -1.785, -0.461, 0.199, 1.082, 8.464",
                    "studentAnswerEvidence": "x = -1.785, -0.461, 0.191, 0.984, 3.464",
                }
            ]
        )
        self.assertIn("7(C)", hints)
        joined = " ".join(hints["7(C)"])
        self.assertIn("0.191", joined)
        self.assertIn("3.464", joined)

    def test_q8b_stage_local_m_to_a_gate_blocks_m1_m0_a1(self) -> None:
        r8b = decompose_rubric_item(
            RubricItem(
                questionNumber="8(B)",
                maxQuestionMarks=5.0,
                criteria=(
                    "M1: rearranges Mobius transformation for z in terms of w\n"
                    "A1: z = 2(sqrt(3) - i + w)/(sqrt(3) - i - w)\n"
                    "M1: substitutes into |z| = 2\n"
                    "M1: squares both sides using w = u + iv to obtain linear cartesian relation\n"
                    "A1: v = sqrt(3) u"
                ),
            )
        )
        student_ev = (
            "z = 2(sqrt(3) - i + w)/(sqrt(3) - i - w)\n"
            "|2(sqrt(3) - i + w)/(sqrt(3) - i - w)| = 2\n"
            "v = sqrt(3) u"
        )
        ctx = {
            "rubricItem": r8b,
            "studentAnswerEvidence": student_ev,
            "detectedQuestionStem": "",
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        statuses = [
            ("awarded", 1.0),
            ("awarded", 1.0),
            ("awarded", 1.0),
            ("not_awarded", 0.0),  # P4 M1 failed!
            ("awarded", 1.0),      # LLM wrongly tried to award P5 A1 despite P4 M0!
        ]
        raw_row = {
            "questionNumber": "8(B)",
            "marks": 4.0,
            "confidence": 0.88,
            "pointLedger": [
                {
                    "pointId": f"P{i + 1}",
                    "markCode": pt.markCode,
                    "requirement": pt.requirement,
                    "status": st,
                    "awardedMarks": aw,
                    "maxMarks": 1.0,
                    "verbatimQuote": "v = sqrt(3) u" if aw > 0 else "",
                    "rationale": "Check",
                }
                for i, (pt, (st, aw)) in enumerate(zip(r8b.atomicPoints, statuses))
            ],
            "reasoning": "Awarded 4/5.",
        }
        row, warns = finalize_question_breakdown_item(
            raw_row=raw_row,
            context=ctx,
            full_student_text=student_ev,
            precision=PrecisionOptions(markGranularity=1.0, strictness="strict_exam_board"),
        )
        self.assertEqual(row.marks, 3.0)
        self.assertEqual(row.pointLedger[4].awardedMarks, 0.0)
        self.assertTrue(any("prerequisite method mark" in w for w in warns))

    def test_q8c_cambria_math_pua_cleanup_pdf_report_and_red_ink_masking(self) -> None:
        corrupted = "ቄᵆᵆ ∈ ℂ:ᶜᶜ < ᵄᵄ ᵄᵄᵆᵆ < 5ᶜᶜ ቅ"
        self.assertTrue(has_corrupted_cambria_math_glyphs(corrupted))
        # Standard Wingdings bullet must NOT trigger Cambria Math PUA corruption
        self.assertFalse(has_corrupted_cambria_math_glyphs("\uf0b7 First valid marking point"))
        cleaned = clean_corrupted_math_font_text(corrupted)
        self.assertIn("arg z", cleaned)
        self.assertIn("5pi/6", cleaned)
        self.assertFalse(has_corrupted_cambria_math_glyphs(cleaned))

        # Verify HTML & PDF report strip corrupted glyphs and avoid nested div background bars
        sample_res = {
            "totalAwarded": 66.0,
            "maxMarks": 75.0,
            "engine": "GradeForge-v3.3",
            "overallFeedback": "Calibrated against examiner benchmark.",
            "breakdown": [
                {
                    "questionNumber": "8(C)",
                    "marks": 0.0,
                    "maxQuestionMarks": 5.0,
                    "reasoning": f"Required set notation: {corrupted}",
                    "pointLedger": [],
                }
            ],
        }
        html = build_report_html(sample_res, student_name="Candidate B", paper_title="FP2")
        self.assertNotIn("ቄ", html)
        self.assertNotIn("<div style=\"background-color:#e2e8f0", html)
        pdf_bytes = build_pdf_report(sample_res, student_name="Candidate B", paper_title="FP2")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        # Verify red examiner pen masking preserves black student ink while removing red annotations
        img = Image.new("RGB", (300, 200), (252, 252, 252))
        draw = ImageDraw.Draw(img)
        draw.line([(30, 60), (160, 60)], fill=(20, 20, 22), width=3)   # Black student fraction bar
        draw.line([(180, 40), (240, 100)], fill=(225, 25, 25), width=5)  # Red examiner tick/mark
        self.assertGreater(detect_red_examiner_ink_ratio(img), 0.0005)
        masked_img, did_mask = strip_red_examiner_annotations_rgb(img)
        self.assertTrue(did_mask)
        self.assertLess(detect_red_examiner_ink_ratio(masked_img), 0.0001)
        # Black student stroke pixel at (90, 60) remains dark
        self.assertLess(masked_img.getpixel((90, 60))[0], 60)

        # Verify human examiner deduction marginalia extraction
        rules = extract_heuristics_from_text(
            teacher_text="Question 6(a): circled 2/39, missing e^(5x) -1\nQuestion 8(b): <- 2",
            subject="Further Mathematics",
        )
        self.assertGreaterEqual(len(rules), 2)


if __name__ == "__main__":
    unittest.main()
