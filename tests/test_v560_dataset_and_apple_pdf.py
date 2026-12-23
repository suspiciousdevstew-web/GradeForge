# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Regression tests for GradeForge v5.6.0 dataset fixes and Apple HIG PDF report redesign."""

from __future__ import annotations

import re
import unicodedata
import unittest

import pymupdf as fitz

from gradeforge.auto_scheme_parser import (
    _parse_banner_match,
    _strip_trailing_mark_bracket,
    _WORKSHEET_BANNER_RE,
)
from gradeforge.reports import build_pdf_report, build_report_html
from gradeforge.reports_common import (
    _clean_quote_snippet,
    _palette_for_status,
    _prettify_math_text,
    _resolve_total_awarded,
)
from gradeforge.symbolic_verifier import _parse_inequality_expression, strip_math_prose_wrapper


class TestV560DatasetAndApplePdf(unittest.TestCase):
    def test_strip_math_prose_wrapper_and_inequality_parsing(self) -> None:
        self.assertEqual(strip_math_prose_wrapper("Gives 7/k < x < 11/k oe"), "7/k < x < 11/k")
        self.assertEqual(strip_math_prose_wrapper("Obtains x >= 3 cso."), "x >= 3")
        parsed = _parse_inequality_expression("Gives 7/k < x < 11/k")
        self.assertIsNotNone(parsed)
        self.assertNotIn("G*i*v*e*s", str(parsed))
        self.assertNotIn("E*I*G", str(parsed))

    def test_worksheet_banner_regex_accepts_accented_item_and_wme(self) -> None:
        for sample, expected_item in (
            ("*12 Itém 12 Edexcel IAL WME02 M2 May 2025 Q2 [7]", "12"),
            ("# 8 Item 8 Edexcel IAL WMA13 P3 May 2024 · Q4", "8"),
        ):
            m = _WORKSHEET_BANNER_RE.search(sample)
            self.assertIsNotNone(m, f"Banner not matched: {sample}")
            info = _parse_banner_match(m, 1)
            self.assertEqual(info[0], expected_item)

    def test_strip_trailing_mark_bracket_rejects_function_evaluation_prefix(self) -> None:
        cleaned, marks = _strip_trailing_mark_bracket("Find F (12)", has_spatial=True, col_x=0.70, col_w=0.18)
        self.assertIsNone(marks)
        self.assertIn("12", cleaned)
        cleaned2, marks2 = _strip_trailing_mark_bracket("Find f⁻¹(12) [2]", has_spatial=True, col_x=0.70, col_w=0.18)
        self.assertEqual(marks2, 2.0)
        self.assertIn("f⁻¹(12)", cleaned2)

    def test_resolve_total_awarded_falls_back_to_awarded_marks_and_breakdown(self) -> None:
        self.assertEqual(_resolve_total_awarded({"totalAwarded": 45.0, "awardedMarks": 12.0}), 45.0)
        self.assertEqual(_resolve_total_awarded({"awardedMarks": 32.0, "maxMarks": 60.0}), 32.0)
        self.assertEqual(
            _resolve_total_awarded({"breakdown": [{"marks": 3.0}, {"marks": 4.5}]}),
            7.5,
        )

    def test_prettify_math_text_and_clean_quote_snippet(self) -> None:
        raw = r"\( \frac25 + \sqrt6 + \sin(30^{\circ}) + f^{-1}(x) \)"
        pretty = _prettify_math_text(raw)
        self.assertNotIn(r"\(", pretty)
        self.assertNotIn(r"\)", pretty)
        self.assertNotIn(r"\frac", pretty)
        self.assertNotIn(r"\sin", pretty)
        self.assertIn("2/5", pretty)
        self.assertIn("√6", pretty)
        self.assertIn("sin(30°)", pretty)
        self.assertIn("f⁻¹(x)", pretty)
        self.assertEqual(_clean_quote_snippet('""y = 2x + 1""'), "y = 2x + 1")
        self.assertEqual(_clean_quote_snippet("“sin θ = 1/2”"), "sin θ = 1/2")

    def test_apple_hig_palette_and_pdf_has_zero_unicode_bar_tofu_or_machine_ids(self) -> None:
        pal_g = _palette_for_status("green")
        self.assertEqual(pal_g["hex_border"], "#007AFF")

        result = {
            "subject": "Mathematics",
            "awardedMarks": 3.0,  # History-style payload without totalAwarded
            "maxMarks": 4.0,
            "overallConfidence": 0.94,
            "confidenceLevel": "high",
            "definitelyNeedsHumanRevision": True,
            "humanRevisionWarnings": ["Q1(A) [A1*]: verify conclusion statement."],
            "overallFeedback": "Good calculus method.",
            "breakdown": [
                {
                    "questionNumber": "1(A)",
                    "marks": 3.0,
                    "maxQuestionMarks": 4.0,
                    "confidence": 0.94,
                    "scannedAnswer": r"\(y = \frac25 x + \sin(30^{\circ})\)",
                    "reasoning": r"Applied \frac25 factor accurately.",
                    "sympyVerified": True,
                    "missingPoints": ["State explicit conclusion"],
                    "pointLedger": [
                        {
                            "pointId": "1a_M1_1",
                            "markCode": "M1",
                            "requirement": r"Uses \frac25 derivative rule",
                            "maxMarks": 1.0,
                            "awardedMarks": 1.0,
                            "status": "awarded",
                            "verbatimQuote": '""dy/dx = 2/5""',
                            "rationale": "Valid differentiation.",
                        },
                        {
                            "pointId": "1a_A1_1",
                            "markCode": "A1*",
                            "requirement": "States final conclusion",
                            "maxMarks": 1.0,
                            "awardedMarks": 0.0,
                            "status": "not_awarded",
                            "rationale": "Missing conclusion line.",
                        },
                    ],
                }
            ],
        }
        pdf_bytes = build_pdf_report(result, student_name="Candidate A", paper_title="WMA13 Check", report_language="en")
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            full_text = unicodedata.normalize("NFKC", "\n".join(p.get_text("text") for p in doc))

        # History awardedMarks fallback must render Score: 3/4, NOT 0/4
        self.assertIn("Score: 3/4", full_text)
        self.assertIn("Score: 3 / 4", full_text)
        # Zero missing-glyph Unicode block bars (█ / ░)
        self.assertNotIn("\u2591", full_text)
        self.assertNotIn("\u2588", full_text)
        # Clean markCode labels instead of noisy internal pointIds
        self.assertNotIn("1a_M1_1", full_text)
        self.assertNotIn("1a_A1_1", full_text)
        # Prettified math and calm confidence tier
        self.assertNotIn(r"\frac", full_text)
        self.assertNotIn(r"\(", full_text)
        self.assertIn("2/5", full_text)
        self.assertIn("High Confidence · Review Notes Below", full_text)

        # Standalone HTML report uses Apple grouped canvas & CSS progress bars
        html_out = build_report_html(result, student_name="Candidate A", paper_title="WMA13 Check", report_language="en")
        self.assertIn("#F5F5F7", html_out)
        self.assertIn("border-radius:999px", html_out)
        self.assertIsNone(re.search(r"1a_[MA]1_1", html_out))


if __name__ == "__main__":
    unittest.main()
