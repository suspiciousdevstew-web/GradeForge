# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Regression tests for v6.3.0-rc2 root-cause accuracy fixes."""

from __future__ import annotations

import unittest

from gradeforge.extraction import has_ascii_cipher_math_corruption
from gradeforge.precision_gates import _enforce_anti_implication_and_double_counting
from gradeforge.rubric_compiled import (
    _preprocess_stacked_edexcel_rows,
    _split_stacked_subparts_row,
    attach_visual_math_ocr_supplements,
)
from gradeforge.rubric_parser import _parse_rubric_core
from gradeforge.schemas import PointDecision, RubricItem


class TestV63AccuracyFixes(unittest.TestCase):
    def test_ascii_cipher_math_detection_and_visual_ocr_attachment(self) -> None:
        self.assertTrue(has_ascii_cipher_math_corruption(r'M1: !!"=!"!"!" "=###!"'))
        self.assertTrue(has_ascii_cipher_math_corruption(r'B1: "#$!% = \frac{!}{\frac{& +\'}{!}}'))
        self.assertFalse(has_ascii_cipher_math_corruption("M1: Differentiates using the product rule to obtain 7x^2(2x+3)."))

        items = [
            RubricItem(questionNumber="4(A)", maxQuestionMarks=2.0, criteria="B1: Clean standard text."),
            RubricItem(questionNumber="4(B)", maxQuestionMarks=4.0, criteria=r'M1: !!"=!"!"!" "=###!"'),
        ]
        supp = "(a) sketch V shape\n(b) a - x = 3x - 2a => x = 3/4 a\n(c) unrelated"
        enriched = attach_visual_math_ocr_supplements(items, supp, orig_q="8")
        self.assertNotIn("[Decoded Mark Scheme Equations", enriched[0].criteria)
        self.assertIn("[Decoded Mark Scheme Equations", enriched[1].criteria)
        self.assertIn("3/4 a", enriched[1].criteria)
        self.assertNotIn("unrelated", enriched[1].criteria)

    def test_roman_first_hierarchy_and_post_table_notes(self) -> None:
        text = """| Question | Scheme | Marks |
| Number | | |
3.(i)(a) | div | M1
| Quotient = x - 5 and Remainder = 16 | A1
| | (2)
(b) | int | M1, B1ft, ; A1
| | (3)
(ii) | trig | M1
| | dM1 A1 ddM1 A1
| | (5)
| | (10 marks)
(b)
M1: note for part (i)(b)
"""
        items = _parse_rubric_core(text, 10.0, allow_compiled_split=False)
        self.assertEqual(
            [(it.questionNumber, it.maxQuestionMarks) for it in items],
            [("3(I)(A)", 2.0), ("3(I)(B)", 3.0), ("3(II)", 5.0)],
        )
        self.assertIn("note for part (i)(b)", items[1].criteria)

    def test_continuation_roman_alpha_subpart(self) -> None:
        text = """| Question | Scheme | Marks |
| Number | | |
1(i)(a) | | int | M1 A1
| | | (2)
(i)(b) | | int2 | M1 A1
| | | (2)
(ii) | | int3 | M1 A1 dM1 A1
| | | (4)
| | | (8 marks)
"""
        items = _parse_rubric_core(text, 8.0, allow_compiled_split=False)
        self.assertEqual(
            [(it.questionNumber, it.maxQuestionMarks) for it in items],
            [("1(I)(A)", 2.0), ("1(I)(B)", 2.0), ("1(II)", 4.0)],
        )

    def test_stacked_edexcel_rows_parenthesized_alt_and_multi_row(self) -> None:
        # Case A: parenthesized with trailing `8 marks`
        row_fn = (
            "5 (a) ; (b) ; (c) | | ff(x)=... ; f(x)=12 ; ln a = 8,-2 | "
            "M1, dM1, A1 ; (3) ; M1 A1 ; (2) ; M1 ; dM1 ; A1 ; (3) ; 8 marks"
        )
        sp_fn = _split_stacked_subparts_row(row_fn, "5", 8.0)
        self.assertIsNotNone(sp_fn)
        self.assertEqual([(x.questionNumber, x.maxQuestionMarks) for x in sp_fn], [("5(A)", 3.0), ("5(B)", 2.0), ("5(C)", 3.0)])

        # Case A with trailing Alt(c)
        row_rv = (
            "1.(a) ; (b) ; (c) ; Alt(c) | | F(5)=5/6 ; E(X)=2 ; Var=7.5 ; alt | | "
            "B1 ; (1) ; M1 ; A1 ; (2) ; M1 ; M1A1 ; (3) ; M1M1 ; A1 ; (3) |"
        )
        sp_rv = _split_stacked_subparts_row(row_rv, "1", 6.0)
        self.assertIsNotNone(sp_rv)
        self.assertEqual([(x.questionNumber, x.maxQuestionMarks) for x in sp_rv], [("1(A)", 1.0), ("1(B)", 2.0), ("1(C)", 3.0)])
        self.assertIn("Alternative marks", sp_rv[2].criteria)

        # Case C: multi-row merged Roman header
        rv3 = """| Question | Scheme | Marks |
4 (a)(i)(ii) ; (ii) ; (iii) ; (iv) | | a = 1/2 | | B1 |
| | d = 1 | | B1 |
| | a + 3b = 1 => b = 1/6 | | M1A1 |
| | c = 5/6 | | M1A1 |
| | | | (6) |"""
        pre = _preprocess_stacked_edexcel_rows(rv3, "4", 6.0)
        self.assertIn("4(a)(i) | a = 1/2 | B1 (1)", pre)
        self.assertIn("4(a)(iv) | c = 5/6 | M1A1 (2)", pre)

    def test_chained_inequality_double_b_mark_not_revoked(self) -> None:
        ledger = [
            PointDecision(
                pointId="B1_1",
                markCode="B1",
                markType="B",
                requirement="Lower bound 0 <= f",
                status="awarded",
                awardedMarks=1.0,
                maxMarks=1.0,
                verbatimQuote="0 ≤ f < 2/3",
            ),
            PointDecision(
                pointId="B1_2",
                markCode="B1",
                markType="B",
                requirement="Upper bound f < 2/3",
                status="awarded",
                awardedMarks=1.0,
                maxMarks=1.0,
                verbatimQuote="0 ≤ f < 2/3",
            ),
        ]
        warns: list[str] = []
        _enforce_anti_implication_and_double_counting(
            ledger,
            question_stem="Find the range of f.",
            student_evidence="0 ≤ f < 2/3",
            strictness="strict_exam_board",
            q_num="1(B)",
            warnings=warns,
        )
        self.assertEqual(sum(p.awardedMarks for p in ledger), 2.0)
        self.assertEqual(warns, [])


if __name__ == "__main__":
    unittest.main()
