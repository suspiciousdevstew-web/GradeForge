# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import unittest

from gradeforge import __version__
from gradeforge.answer_router import classify_page_lines_question_vs_answer_with_ai
from gradeforge.precision import (
    decompose_rubric_item,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import (
    map_student_answers_and_stems_by_question,
    sanitize_question_stem_for_item,
)
from gradeforge.schemas import PrecisionOptions, RubricItem
from gradeforge.spatial_layout import (
    annotate_spatial_page_ocr_layers,
    extract_template_question_zones,
)


class V481StemIsolationAndZoneLockingTests(unittest.TestCase):
    def test_version_is_481(self) -> None:
        self.assertEqual(__version__, "6.2.0")

    def test_q1a_never_inherits_q7_show_that_stem_or_conclusion_revocation(self) -> None:
        q1a_raw = RubricItem(
            questionNumber="1(A)",
            maxQuestionMarks=2.0,
            criteria="M1: k(3x - 2)^5\nA1: 18(3x - 2)^5",
        )
        leaked_q7_stem = (
            "MP7 2 Item 7\n"
            "EdexcelIALWMA13P3May2022 .Q7\n"
            "7 In this question you must show all stages of your working.\n"
            "(a) Show that the equation 2 sin θ(3 cot^2 2θ - 7) = 13 sec θ\n"
            "can be written as 3cosec^2 2θ - 13cosec 2θ - 10 = 0 [4]\n"
            "(b) Hence solve, for 0 < θ < π/2, the equation 2 sin θ(3 cot^2 2θ - 7) = 13 sec θ"
        )
        self.assertEqual(sanitize_question_stem_for_item(leaked_q7_stem, "1(A)"), "")

        item_1a = decompose_rubric_item(q1a_raw, question_stem=leaked_q7_stem)
        self.assertEqual(item_1a.questionStem, "")

        ctx = {
            "subject": "Mathematics",
            "rubricItem": item_1a,
            "questionNumber": "1(A)",
            "maxQuestionMarks": 2.0,
            "questionStem": leaked_q7_stem,
            "detectedQuestionStem": leaked_q7_stem,
            "studentAnswerEvidence": "a) dy/dx = 3 × 6(3x - 2)^5 = 18(3x - 2)^5",
            "answerSource": "multimodal-crop",
            "hasMultimodalPageImage": True,
        }
        raw_row = {
            "questionNumber": "1(A)",
            "marks": 2.0,
            "confidence": 0.96,
            "studentTranscription": "a) dy/dx = 3 × 6(3x - 2)^5 = 18(3x - 2)^5",
            "pointLedger": [
                {
                    "pointId": "M1",
                    "markCode": "M1",
                    "markType": "M",
                    "requirement": "Apply the chain rule to obtain a multiple of (3x-2)^5.",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "3 × 6(3x - 2)^5",
                    "rationale": "Correct chain rule form.",
                },
                {
                    "pointId": "A1",
                    "markCode": "A1",
                    "markType": "A",
                    "requirement": "Obtain dy/dx = 18(3x-2)^5 or equivalent.",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "18(3x - 2)^5",
                    "rationale": "Fully correct simplified derivative.",
                },
            ],
            "reasoning": "Full marks 2/2.",
        }
        bd, _warns = finalize_question_breakdown_item(
            raw_row=raw_row,
            context=ctx,
            full_student_text="a) dy/dx = 3 × 6(3x - 2)^5 = 18(3x - 2)^5",
            precision=PrecisionOptions(),
        )
        self.assertEqual(bd.marks, 2.0)
        self.assertNotIn("Show that", bd.reasoning)
        self.assertTrue(all(pt.awardedMarks == 1.0 for pt in bd.pointLedger))

    def test_p1_first_student_line_below_cutoff_is_never_classified_as_printed_question(self) -> None:
        raw_lines = [
            {"page": 1, "text": "第1题Item 1 Edexcel IALWMA13P3May2022.Q1", "x": 0.17, "y": 0.157, "w": 0.55, "h": 0.018},
            {"page": 1, "text": "The curve C has equation y=(3x-2)^6", "x": 0.16, "y": 0.183, "w": 0.48, "h": 0.020},
            {"page": 1, "text": "(a) Find dy/dx", "x": 0.19, "y": 0.221, "w": 0.22, "h": 0.018},
            {"page": 1, "text": "(b) Given that the point P(1/3, 1) lies on C,", "x": 0.19, "y": 0.247, "w": 0.46, "h": 0.018},
            {"page": 1, "text": "find the equation of the normal to C at P. Write your answer in the form", "x": 0.23, "y": 0.271, "w": 0.52, "h": 0.018},
            {"page": 1, "text": "ax+by+c=0 where a, b and c are integers to be found. [4]", "x": 0.23, "y": 0.296, "w": 0.54, "h": 0.018},
            {"page": 1, "text": ")=3x6(3x-2)5 = 18(3×-2)", "x": 0.20, "y": 0.315, "w": 0.36, "h": 0.020},
        ]
        classified = annotate_spatial_page_ocr_layers(raw_lines, top_printed_cutoff_y=0.3108)
        by_txt = {ln["text"]: ln["ocrLayer"] for ln in classified}
        self.assertEqual(
            by_txt["find the equation of the normal to C at P. Write your answer in the form"],
            "printed_question",
        )
        self.assertEqual(by_txt[")=3x6(3x-2)5 = 18(3×-2)"], "student_answer")

    def test_template_zones_honor_page_main_question_lock_and_open_workspace_y_end(self) -> None:
        rubric = [
            RubricItem(questionNumber="1(A)", maxQuestionMarks=2.0, criteria="18(3x-2)^5"),
            RubricItem(questionNumber="1(B)", maxQuestionMarks=4.0, criteria="3x - 54y + 53 = 0"),
            RubricItem(questionNumber="2(A)", maxQuestionMarks=2.0, criteria="11/2"),
            RubricItem(questionNumber="2(B)", maxQuestionMarks=3.0, criteria="(5x-2)/(x+3)"),
            RubricItem(questionNumber="2(C)", maxQuestionMarks=4.0, criteria="a = 1"),
            RubricItem(questionNumber="7(A)", maxQuestionMarks=4.0, criteria="3cosec^2 2θ - 13cosec 2θ - 10 = 0"),
            RubricItem(questionNumber="7(B)", maxQuestionMarks=4.0, criteria="0.101, 1.47"),
        ]
        pages = [
            {
                "pageNumber": 1,
                "explicitMainQuestion": 1,
                "topPrintedCutoffY": 0.31,
                "lines": [
                    {"page": 1, "text": "The curve C has equation y=(3x-2)^6", "x": 0.16, "y": 0.18, "w": 0.45, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 1, "text": "(a) Find dy/dx", "x": 0.19, "y": 0.22, "w": 0.20, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 1, "text": "(b) Find the normal [4]", "x": 0.19, "y": 0.26, "w": 0.40, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                ],
            },
            {
                "pageNumber": 2,
                "explicitMainQuestion": 2,
                "topPrintedCutoffY": 0.34,
                "lines": [
                    {"page": 2, "text": "2 The functions f and g are defined by", "x": 0.08, "y": 0.18, "w": 0.45, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 2, "text": "Find thevalue of fg(5)", "x": 0.14, "y": 0.25, "w": 0.30, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 2, "text": "(b) Find f^-1", "x": 0.11, "y": 0.28, "w": 0.25, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 2, "text": "(c) Solve f^-1(a) = g(a+3) | [4]", "x": 0.11, "y": 0.31, "w": 0.70, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 2, "text": "c) a = 1", "x": 0.15, "y": 0.72, "w": 0.25, "h": 0.02, "ocrLayer": "student_answer", "isPrintedQuestion": False},
                ],
            },
            {
                "pageNumber": 10,
                "explicitMainQuestion": 7,
                "topPrintedCutoffY": 0.35,
                "lines": [
                    {"page": 10, "text": "MP7 2 Item 7 EdexcelIALWMA13P3May2022 .Q7", "x": 0.08, "y": 0.15, "w": 0.60, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 10, "text": "(a) Show that 2sinθ(3cot^2 2θ-7)=13secθ can be written as 3cosec^2 2θ-13cosec 2θ-10=0 | [4]", "x": 0.09, "y": 0.22, "w": 0.72, "h": 0.03, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 10, "text": "2sinθ(3cot^2 2θ-7)=13secθ | [4]", "x": 0.35, "y": 0.32, "w": 0.45, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 10, "text": "giving your answers to 3 significant figures.", "x": 0.13, "y": 0.34, "w": 0.48, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                ],
            },
        ]
        zones = extract_template_question_zones(pages, rubric)
        self.assertEqual(zones["1a"]["page"], 1)
        self.assertEqual(zones["1b"]["page"], 1)
        self.assertEqual(zones["2a"]["page"], 2)
        self.assertEqual(zones["2b"]["page"], 2)
        self.assertEqual(zones["2c"]["page"], 2)
        self.assertGreaterEqual(zones["2c"]["y_end"], 0.94)
        self.assertEqual(zones["7a"]["page"], 10)
        self.assertEqual(zones["7b"]["page"], 10)
        self.assertGreaterEqual(zones["7a"]["y_end"], 0.94)
        self.assertGreaterEqual(zones["7b"]["y_end"], 0.94)
        self.assertNotIn("Show that", zones["1a"]["fullBookletStem"])
        self.assertNotIn("Show that", zones["7b"]["fullBookletStem"])

    def test_sibling_subpart_never_inherits_show_that_from_part_a_in_router_or_gate(self) -> None:
        rubric = [
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="Show f'(x) = 10(5x^2+9x-2)/(4x+9)^{3/2}"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=1.0, criteria="x = 1/5, -2"),
        ]
        pages_meta = [
            {
                "pageNumber": 8,
                "explicitMainQuestion": 6,
                "topPrintedCutoffY": 0.55,
                "lines": [
                    {"text": "6. Given f(x) = 5(x^2-2)/(4x+9)^{1/2}", "x": 0.1, "y": 0.20, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"text": "(a) Show that f'(x) = k(5x^2+9x-2)/(4x+9)^{3/2}", "x": 0.1, "y": 0.25, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"text": "(b) Hence find the x-coordinates of stationary points [1]", "x": 0.1, "y": 0.30, "h": 0.02, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"text": "b) x = 1/5, x = -2", "x": 0.15, "y": 0.65, "h": 0.02, "ocrLayer": "student_answer", "isPrintedQuestion": False},
                ],
            }
        ]

        def _fake_api(*_args, **_kwargs):
            return (
                '{"pages":[{"pageNumber":8,"printedQuestionLineIds":["P8.L0","P8.L1","P8.L2"],"crossedOutLineIds":[],"studentAnswerGroups":[{"questionNumber":"6(B)","lineIds":["P8.L3"]}]}]}',
                {"usage": {}},
            )

        import json

        _mapped, layer_stems, _pages, _tel = classify_page_lines_question_vs_answer_with_ai(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Mathematics",
            api_caller=_fake_api,
            parse_json_fn=json.loads,
        )
        self.assertIn("Show that", layer_stems.get("6(A)", ""))
        self.assertNotIn("Show that", layer_stems.get("6(B)", ""))

    def test_explicit_page_question_header_locks_relative_subheadings_against_cross_question_drift(self) -> None:
        rubric = [
            RubricItem(questionNumber="2(A)", maxQuestionMarks=2.0, criteria="fg(5) = 11/2"),
            RubricItem(questionNumber="2(B)", maxQuestionMarks=3.0, criteria="f^-1(x) = (5x-2)/(x+3)"),
            RubricItem(questionNumber="2(C)", maxQuestionMarks=4.0, criteria="f^-1(a) = g(a+3) => a = 1"),
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="f'(x) = 10(5x^2+9x-2)/(4x+9)^{3/2}"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=1.0, criteria="x = 1/5, -2"),
            RubricItem(questionNumber="6(C)", maxQuestionMarks=2.0, criteria="P(-2, 10)"),
        ]
        student_text = (
            "--- PDF PAGE 2 OCR ---\n"
            "Question 2\n"
            "g(5) = 3, f(3) = 11/2\n"
            "b) f^-1(x) = (5-2x)/(3x+1)\n"
            "c) f(a) = g(a+3) => 4a^2 - 9a + 2 = 0\n\n"
            "--- PDF PAGE 8 OCR ---\n"
            "Question 6\n"
            "a) f'(x) = 10(5x^2+9x-2)/(4x+9)^{3/2}\n"
            "b) x = -2\n"
            "c) P(-2, 10)\n"
        )
        mapped, _stems = map_student_answers_and_stems_by_question(student_text, rubric)
        self.assertIn("4a^2 - 9a + 2", mapped["2(C)"][0])
        self.assertNotIn("4a^2 - 9a + 2", mapped["6(C)"][0])
        self.assertIn("P(-2, 10)", mapped["6(C)"][0])


if __name__ == "__main__":
    unittest.main()
