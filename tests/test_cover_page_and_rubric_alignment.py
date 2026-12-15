# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

from pathlib import Path
import unittest

import gradeforge
from gradeforge.answer_router import collect_student_segments
from gradeforge.extraction import UploadedDocument, _format_table_rows_preserving_columns, extract_document
from gradeforge.precision import (
    enrich_rubric_for_precision,
    evaluate_marking_confidence_and_revision,
)
from gradeforge.rag import PAPER_CODE_RE
from gradeforge.rubric import (
    extract_answer_evidence_text,
    is_exam_cover_or_instruction_page_text,
    map_student_answers_and_stems_by_question,
    parse_rubric,
    strip_exam_cover_page_blocks,
)
from gradeforge.schemas import BreakdownItem, ExtractedDocument, MarkingResult
from gradeforge.spatial_layout import align_breakdown_to_spatial_pages, extract_spatial_pages
from gradeforge.workflow import _build_image_student_docs_from_spatial_pages, sync_student_docs_from_spatial_pages


def _build_wfm01_summer_2023_multiline_table_scheme() -> str:
    """
    Construct the full 9-question (75-mark) Pearson Edexcel IAL Further Pure Mathematics F1 (WFM01/01)
    Summer 2023 mark scheme using authentic multi-line PDF cells (`\\n` inside cells) and blank-column-0
    continuation rows ('45', '9 - 8k', '12a - 5b + (5a + 12b)i') that previously triggered Q45, Q12A,
    0/0.5 items, and Q1<-Q5 mark-scheme contamination.
    """
    header = ["Question Number", "Scheme", "Notes", "Marks"]
    raw_rows = [
        header,
        [
            "1",
            "sum r^2(r+2) = sum r^3 + 2 sum r^2\n"
            "= 1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1)\n"
            "= 1/12 n(n+1)[3n(n+1) + 4(2n+1)]\n"
            "= 1/12 n(n+1)(3n^2 + 11n + 4)  (a=3, b=11, c=4)",
            "B1: Expands r^2(r+2) = r^3 + 2r^2 (allow unsimplified)\n"
            "M1: Substitutes at least one of the standard formulae for sum r^3 or sum r^2 correctly\n"
            "dM1: Dependent on M1. Factorises out 1/12 n(n+1) (or n(n+1)/k) and attempts to collect quadratic terms\n"
            "A1: Fully correct algebraic work reaching 1/12 n(n+1)(3n^2 + 11n + 4) or stating a=3, b=11, c=4",
            "B1\nM1\ndM1 A1\nTotal 4",
        ],
        header,
        ["2", "2x^4 - 8x^3 + 29x^2 - 12x + 39 = 0, root 2 + 3i", "Condone work in z throughout", ""],
        ["(a)", "2 - 3i", "B1: Correct complex conjugate root seen in (a)", "B1\n(1)"],
        [
            "(b)",
            "(x - (2+3i))(x - (2-3i)) = x^2 - 4x + 13\n"
            "2x^4 - 8x^3 + 29x^2 - 12x + 39 = (x^2 - 4x + 13)(2x^2 + 3)\n"
            "2x^2 + 3 = 0 => x = +- sqrt(6)/2 i",
            "M1: Forms quadratic factor from conjugate pair\n"
            "M1: Divides or inspects to obtain quadratic factor 2x^2 + 3\n"
            "dM1: Solves 2x^2 + 3 = 0 for imaginary roots\n"
            "A1: Both exact roots +- sqrt(6)/2 i",
            "M1\nM1\ndM1\nA1\n(4)",
        ],
        [
            "(c)",
            "Plots (2, 3) and (2, -3) symmetrically in Q1 and Q4\n"
            "Plots (0, sqrt(6)/2) and (0, -sqrt(6)/2) on imaginary axis closer to origin",
            "B1: One conjugate pair plotted correctly\nB1: Both pairs plotted in correct relative positions",
            "B1\nB1\n(2)",
        ],
        ["", "", "", "Total 7"],
        header,
        [
            "3(a)",
            "y = 9x^-1 => dy/dx = -9x^-2 = -1/t^2\n"
            "m_N = t^2 => y - 3/t = t^2(x - 3t)\n"
            "ty - t^3 x = 3 - 3t^4",
            "B1: Correct derivative at x = 3t\nM1: Perpendicular gradient t^2\nM1: Line equation through (3t, 3/t)\nA1: Correct printed form",
            "B1\nM1\nM1\nA1\n(4)",
        ],
        [
            "(b)",
            "At t = 2: 2y - 8x = 3 - 48",
            "M1: Substitutes t = 2 into their normal equation",
            "M1",
        ],
        [
            "",
            "45\ny = 4x - 45/2 => 4x - 45/2 = 9/x\n8x^2 - 45x - 18 = 0 => (8x + 3)(x - 6) = 0 => (-3/8, -24)",
            "dM1: Forms and solves 3TQ to find second intersection\nA1: (-3/8, -24)",
            "dM1\nA1\n(3)\nTotal 7",
        ],
        header,
        ["4", "A = (-3  8 ; k  -3)", "", ""],
        ["(i)", "det A = (-3)(-3) - 8k", "M1: Attempts det A", "M1"],
        [
            "",
            "9 - 8k = +- 3 => k = 3/4, k = 3/2",
            "M1: Equates |det A| to 3\nA1: One correct k\nA1: Both k = 3/4 and k = 3/2",
            "M1\nA1\nA1\n(4)",
        ],
        [
            "(ii)",
            "det B = 3a + 8, B^-1 = 1/(3a+8) (3  -4 ; -2  a)\n"
            "C = B^-1 (BC) = 1/(3a+8) (10  31  -11 ; -4+a  -10+4a  2+2a)",
            "B1: det B = 3a + 8\nM1: Correct B^-1\nM1: Pre-multiplies BC by B^-1\nA1: Correct 2x3 matrix C",
            "B1\nM1\nM1\nA1\n(4)",
        ],
        [
            "4(ii)\nAlt Sim.\nequations",
            "a c_11 + 4 c_21 = 2, 2 c_11 + 3 c_21 = 1 => c_11 = 10/(3a+8)",
            "Alternative simultaneous equations method",
            "B1\nM1\nM1\nA1\n(4)\nTotal 8",
        ],
        header,
        ["5", "Solutions that rely entirely on solving x^2 - 6x + 3 = 0 score 0", "", ""],
        [
            "(a)",
            "alpha + beta = 6, alpha beta = 3\n"
            "(alpha^2 + 1)(beta^2 + 1) = (alpha beta)^2 + (alpha + beta)^2 - 2 alpha beta + 1 = 40",
            "B1: Allow 6/1 and 3/1\nM1: Expands product\nM1: Substitutes symmetric sums\nA1: 40",
            "B1\nM1\nM1\nA1\n(4)",
        ],
        [
            "(b)",
            "Sum = (alpha(beta^2+1) + beta(alpha^2+1))/40 = (alpha beta(alpha+beta) + (alpha+beta))/40 = 24/40\n"
            "Product = alpha beta / 40 = 3/40\n"
            "40x^2 - 24x + 3 = 0",
            "B1: Common denominator 40\nM1: Correct sum numerator\nM1: Correct product\nA1: 3/5 and 3/40\nM1: Forms x^2 - Sx + P = 0\nA1: 40x^2 - 24x + 3 = 0",
            "B1\nM1\nM1\nA1\nM1\nA1\n(6)\nTotal 10",
        ],
        header,
        ["6(a)", "z_1 + z_2 = 5 + 5i => |z_1 + z_2| = sqrt(50) = 5 sqrt(2)", "M1: Modulus method\nA1: 5 sqrt(2)", "M1\nA1\n(2)"],
        ["(b)", "(2+3i + a+bi)/(3+2i) * (3-2i)/(3-2i) ; denominator = 13", "M1: Multiplies by (3-2i)/(3-2i)\nB1: 13", "M1\nB1"],
        [
            "",
            "12a - 5b + (5a + 12b)i all over 13 = ((3a+2b+12) + (3b-2a+5)i)/13",
            "dM1: Separates real and imaginary parts\nA1: Correct simplified form",
            "dM1\nA1\n(4)",
        ],
        ["(c)", "a = 2, b = 4", "M1: Equates components\nA1: a=2, b=4", "M1\nA1\n(2)"],
        ["(d)", "arg w = arctan(58/4) = 1.502", "M1: arctan(Im/Re)\nA1: 1.50", "M1\nA1\n(2)\nTotal 10"],
        header,
        ["7(a)", "f(1) = -1 < 0, f(2) = 5.657 > 0 => sign change so root in [1, 2]", "M1: Evaluates f(1), f(2)\nA1: Conclusion", "M1\nA1\n(2)"],
        ["(b)", "f(1.5) = 1.255 > 0, f(1.25) = -0.053 < 0 => 1.25 < alpha < 1.5", "M1: f(1.5)\ndM1: f(1.25)\nA1: [1.25, 1.5]", "M1\ndM1\nA1\n(3)"],
        ["(c)(i)", "f'(x) = 3/2 x^(1/2) + 1", "B1: Correct derivative", "B1"],
        ["(c)(ii)", "x_1 = 1.4 - f(1.4)/f'(1.4) = 1.380", "M1: Newton-Raphson formula\nA1: 1.380", "M1\nA1\n(3)"],
        ["(d)", "(alpha - 1.25)/(1.5 - alpha) = 0.053/1.255 => alpha = 1.260", "M1: Linear interpolation\ndM1: Solves for alpha\nA1: 1.260", "M1\ndM1\nA1\n(3)"],
        ["7(d)\nAlt", "Similar triangles ratio", "Alternative interpolation layout", "M1\ndM1\nA1\n(3)\nTotal 11"],
        header,
        ["8", "Each part is marked separately", "", ""],
        ["(a)", "(2p)^2 = 8(p^2/2) = 4p^2", "B1*: Verifies y^2 = 8x", "B1*\n(1)"],
        ["8(a)\nAlt", "Substitutes x = p^2/2 into y^2 = 8x => y = +- 2p", "Alternative verification", "B1*\n(1)"],
        ["(b)", "Focus S(2, 0) ; line PS through (2, 0) gives pq = -2", "B1: S(2,0)\nM1: Chord gradient\nA1: Line equation\nA1*: pq = -2", "B1\nM1\nA1\nA1*\n(4)"],
        ["(b)\nAlt 1", "Uses gradients m_PS = m_QS", "Alternative chord proof", "B1\nM1\nA1\nA1*\n(4)"],
        ["8(b) cont.", "Completes cso check for pq = -2", "Examiner note on cso", ""],
        header,
        [
            "8 cont.",
            "(c) dy/dx = 4/y = 2/p => tangent py = 2x + p^2\n"
            "Tangents at P and Q meet at R(-2, p - 2/p)\n"
            "Area triangle PQR = 4(p^2 + 4)^(3/2) / p^2",
            "M1: Derivative\nA1: Tangent\nM1: Intersection R\nA1: R coords\nM1: Shoelace/base-height\nA1: Expression\ndM1: Uses pq=-2\nA1: Correct area",
            "M1\nA1\nM1\nA1\nM1\nA1\ndM1\nA1\n(8)\nTotal 13",
        ],
        header,
        [
            "9\nWay 1",
            "n = 1: 4^1 + 6(1) - 10 = 0, divisible by 18\n"
            "Assume f(k) = 4^k + 6k - 10 = 18M\n"
            "f(k+1) - 4f(k) = -18k + 36 = 18(2 - k) => f(k+1) = 72M + 18(2 - k), divisible by 18\n"
            "True for n=1, if true for n=k then true for n=k+1, hence true for all n in Z+",
            "B1: Base case n=1\nM1: Inductive step f(k+1) - 4f(k) or f(k+1) - f(k)\nM1: Expresses in terms of 18\nA1: Correct algebra\nA1: Full inductive conclusion",
            "B1\nM1\nM1\nA1\nA1\n(5)",
        ],
        [
            "9 cont.",
            "Way 2: f(k+1) = 4(18M - 6k + 10) + 6(k+1) - 10 = 72M - 18k + 36",
            "Alternative direct substitution",
            "B1\nM1\nM1\nA1\nA1\n(5)\n(5 marks)",
        ],
    ]
    preamble = (
        "Mark Scheme (Results) Summer 2023\n"
        "Pearson Edexcel International Advanced Level In Further Pure Mathematics F1 (WFM01) Paper 01\n"
        "General Marking Guidance\n"
        "Method marks (M), Accuracy marks (A), Unconditional accuracy marks (B).\n"
    )
    table_lines = _format_table_rows_preserving_columns(raw_rows)
    return f"{preamble}\n" + "\n".join(table_lines) + "\nPAPER TOTAL: 75\n"


class V35CoverPageAndRubricAlignmentTests(unittest.TestCase):
    def test_version_is_at_least_3_5_0(self) -> None:
        parts = tuple(int(x) for x in gradeforge.__version__.split(".")[:3])
        self.assertGreaterEqual(parts, (3, 5, 0))

    def test_full_and_cropped_cover_pages_detected_and_question_pages_exempt(self) -> None:
        full_glued_cover = (
            "Pleasechecktheexamination detailsbelowbefore entering yourcandidateinformation\n"
            "Candidatesurname | Other names\n"
            "Centre Number | CandidateNumber\n"
            "Afternoon(Time:1hour30minutes) Paper WFM01/01\n"
            "Instructions\n"
            "Answerthequestionsinthespacesprovided\n"
            "Youshouldshowsufficientworkingtomakeyourmethodsclear.\n"
            "Information\n"
            "Thereare9questionsinthisquestionpaper.Thetotal markforthispaperis75.\n"
            "P73486A\n"
        )
        cropped_bottom_cover = (
            "Answer the questions in the spaces provided\n"
            "- there may be more space than you need.\n"
            "You should show sufficient working to make your methods clear. Answers without working may not gain full credit.\n"
            "Inexact answers should be given to three significant figures unless otherwise stated.\n"
            "Information\n"
            "A booklet 'Mathematical Formulae and Statistical Tables' is provided.\n"
            "There are 9 questions in this question paper. The total mark for this paper is 75.\n"
            "The marks for each question are shown in brackets\n"
            "Advice\n"
            "Read each question carefully before you start to answer it.\n"
            "Turn over\n"
            "P73486A\n"
            "Pearson\n"
        )
        real_q1_page = (
            "1. Use the standard results for sum r^2 and sum r^3 to show that, for all positive integers n\n"
            "sum r^2(r + 2) = 1/12 n(n + 1)(an^2 + bn + c)\n"
            "where a, b and c are integers to be determined. (4)\n"
            "= 1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1)\n"
        )
        self.assertTrue(is_exam_cover_or_instruction_page_text(full_glued_cover))
        self.assertTrue(is_exam_cover_or_instruction_page_text(cropped_bottom_cover))
        self.assertFalse(is_exam_cover_or_instruction_page_text(real_q1_page))

        combined = f"--- PDF PAGE 1 OCR ---\n{cropped_bottom_cover}\n\n--- PDF PAGE 2 OCR ---\n{real_q1_page}"
        stripped = strip_exam_cover_page_blocks(combined)
        self.assertNotIn("There are 9 questions in this question paper", stripped)
        self.assertNotIn("P73486A", stripped)
        self.assertIn("1/4 n^2(n+1)^2", stripped)

        ev_text, _removed = extract_answer_evidence_text(combined)
        self.assertNotIn("three significant figures", ev_text.lower())
        self.assertIn("1/4 n^2(n+1)^2", ev_text)

    def test_wfm01_multiline_mark_scheme_parses_75_marks_zero_phantoms_and_isolates_q1_from_q5(self) -> None:
        scheme_text = _build_wfm01_summer_2023_multiline_table_scheme()
        raw_rubric = parse_rubric(scheme_text, 75.0)
        enriched = enrich_rubric_for_precision(raw_rubric)

        q_nums = [r.questionNumber for r in enriched]
        expected_q_nums = [
            "1",
            "2(A)", "2(B)", "2(C)",
            "3(A)", "3(B)",
            "4(I)", "4(II)",
            "5(A)", "5(B)",
            "6(A)", "6(B)", "6(C)", "6(D)",
            "7(A)", "7(B)", "7(C)(I)", "7(C)(II)", "7(D)",
            "8(A)", "8(B)", "8(C)",
            "9",
        ]
        self.assertEqual(q_nums, expected_q_nums)
        self.assertNotIn("45", q_nums)
        self.assertNotIn("12A", q_nums)
        self.assertNotIn("4", q_nums)
        self.assertTrue(all(r.maxQuestionMarks >= 1.0 for r in enriched), "No 0.5-mark phantom items allowed")
        self.assertAlmostEqual(sum(r.maxQuestionMarks for r in enriched), 75.0, places=4)

        by_q = {r.questionNumber: r for r in enriched}
        self.assertEqual(by_q["1"].maxQuestionMarks, 4.0)
        self.assertEqual(by_q["4(I)"].maxQuestionMarks, 4.0)
        self.assertEqual(by_q["4(II)"].maxQuestionMarks, 4.0)
        self.assertEqual(by_q["5(A)"].maxQuestionMarks, 4.0)
        self.assertEqual(by_q["5(B)"].maxQuestionMarks, 6.0)
        self.assertEqual(by_q["7(C)(I)"].maxQuestionMarks, 1.0)
        self.assertEqual(by_q["7(C)(II)"].maxQuestionMarks, 2.0)
        self.assertEqual(by_q["8(C)"].maxQuestionMarks, 8.0)
        self.assertEqual(by_q["9"].maxQuestionMarks, 5.0)

        # Q1 must strictly hold the summation scheme, with zero contamination from Q5's alpha/beta roots scheme
        self.assertIn("3n^2 + 11n + 4", by_q["1"].criteria)
        self.assertNotIn("alpha", by_q["1"].criteria.lower())
        self.assertNotIn("40x^2", by_q["1"].criteria.lower())

    def test_workflow_router_and_spatial_alignment_exclude_cover_page_and_keep_notice_benign(self) -> None:
        spatial_pages = [
            {
                "pageNumber": 1,
                "sourcePage": 1,
                "fileName": "Scanned Document.pdf",
                "width": 960,
                "height": 1356,
                "imageUrl": "/api/page-assets/s/p1.png",
                "isCoverPage": True,
                "isBlankContinuation": False,
                "lines": [
                    {"page": 1, "text": "Answer the questions in the spaces provided", "x": 0.23, "y": 0.58, "w": 0.52, "h": 0.02},
                    {"page": 1, "text": "There are 9 questions in this question paper. The total mark for this paper is 75.", "x": 0.23, "y": 0.68, "w": 0.62, "h": 0.02},
                    {"page": 1, "text": "P73486A", "x": 0.13, "y": 0.85, "w": 0.12, "h": 0.02},
                ],
            },
            {
                "pageNumber": 2,
                "sourcePage": 2,
                "fileName": "Scanned Document.pdf",
                "width": 960,
                "height": 1356,
                "imageUrl": "/api/page-assets/s/p2.png",
                "isCoverPage": False,
                "isBlankContinuation": False,
                "lines": [
                    {"page": 2, "text": "1. Use the standard results for r^2 and r^3 to show that (4)", "x": 0.16, "y": 0.11, "w": 0.65, "h": 0.03},
                    {"page": 2, "text": "= 1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1) = 1/12 n(n+1)(3n^2 + 7n + 2)", "x": 0.20, "y": 0.42, "w": 0.58, "h": 0.04},
                ],
            },
        ]
        student_doc = ExtractedDocument(
            role="student_paper",
            fileName="Scanned Document.pdf",
            contentType="application/pdf",
            text=(
                "--- PDF PAGE 1 OCR ---\n"
                "Answer the questions in the spaces provided\n"
                "You should show sufficient working to make your methods clear.\n"
                "There are 9 questions in this question paper. The total mark for this paper is 75.\n"
                "P73486A\n\n"
                "--- PDF PAGE 2 OCR ---\n"
                "1. Use the standard results for r^2 and r^3 to show that (4)\n"
                "= 1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1) = 1/12 n(n+1)(3n^2 + 7n + 2)\n"
            ),
            charCount=360,
            wordCount=65,
            pageCount=2,
        )
        sync_student_docs_from_spatial_pages([student_doc], spatial_pages)
        self.assertNotIn("There are 9 questions", student_doc.text)
        self.assertIn("1/4 n^2(n+1)^2", student_doc.text)

        img_docs = _build_image_student_docs_from_spatial_pages(
            [UploadedDocument(role="student_paper", file_name="cover_only.png", content_type="image/png", data=b"x")],
            [{**spatial_pages[0], "fileName": "cover_only.png"}],
        )
        self.assertEqual(img_docs[0].text, "")
        self.assertIn("Skipped exam cover", img_docs[0].warnings[0])

        rubric = enrich_rubric_for_precision(parse_rubric(_build_wfm01_summer_2023_multiline_table_scheme(), 75.0))[:2]
        mapped, stems = map_student_answers_and_stems_by_question(student_doc.text, rubric)
        segs = collect_student_segments(mapped, student_doc.text, stems, spatial_pages)
        self.assertTrue(all("spaces provided" not in s["text"].lower() for s in segs))

        breakdown = [
            BreakdownItem(
                questionNumber="1",
                maxQuestionMarks=4.0,
                marks=2.0,
                reasoning="B1 M1 awarded; arithmetic slip on expansion.",
                evidence=["1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1)"],
                confidence=0.92,
            ),
            BreakdownItem(
                questionNumber="2(A)",
                maxQuestionMarks=1.0,
                marks=0.0,
                reasoning="No response written.",
                evidence=[],
                confidence=0.95,
            ),
        ]
        result = MarkingResult(
            totalAwarded=2.0,
            maxMarks=5.0,
            overallFeedback="Summary",
            engine="ChatGPT",
            rubric=rubric,
            breakdown=breakdown,
            warnings=["Scanned Document.pdf: Skipped exam cover/instructions page 1."],
        )
        align_breakdown_to_spatial_pages(result, spatial_pages, exam_board="edexcel", subject="Further Mathematics")
        for row in result.breakdown:
            self.assertGreaterEqual(row.anchorPage or 2, 2, f"{row.questionNumber} must never anchor onto Cover Page 1")
            for reg in row.questionRegions:
                self.assertNotEqual(reg.page, 1, "Cover Page 1 must never receive red/yellow/green question boxes")
            for seg in row.answerSegments:
                self.assertNotEqual(seg.page, 1, "Cover Page 1 must never receive answerSegments")

        conf = evaluate_marking_confidence_and_revision(
            breakdown=result.breakdown,
            warnings=result.warnings,
            engine="ChatGPT",
            audit={},
            language="en",
        )
        self.assertFalse(conf["definitelyNeedsHumanRevision"])
        self.assertEqual(conf["humanRevisionWarnings"], [])

    def test_paper_code_regex_matches_edexcel_cie_and_pearson_codes(self) -> None:
        sample = "Paper WFM01/01 and WFM02_01 and 9618/12 and 9MA0-01 ref P73486A"
        found = [m.group(1) for m in PAPER_CODE_RE.finditer(sample)]
        self.assertIn("WFM01/01", found)
        self.assertIn("WFM02_01", found)
        self.assertIn("9618/12", found)
        self.assertIn("9MA0-01", found)
        self.assertIn("P73486A", found)

    def test_real_scanned_document_pdf_cover_page_and_q1_to_q9_routing(self) -> None:
        pdf_path = Path("/Users/stevensuper/Desktop/Scanned Document.pdf")
        if not pdf_path.exists():
            self.skipTest("Local Scanned Document.pdf not present in CI")
        import fitz  # type: ignore[import-untyped]

        data = pdf_path.read_bytes()
        with fitz.open(stream=data, filetype="pdf") as full_doc:
            two_page = fitz.open()
            two_page.insert_pdf(full_doc, from_page=0, to_page=1)
            two_page_bytes = two_page.tobytes()
            two_page.close()

        extracted = extract_document(
            UploadedDocument(
                role="student_paper",
                file_name="Scanned Document.pdf",
                content_type="application/pdf",
                data=two_page_bytes,
            )
        )
        self.assertTrue(any("Skipped exam cover/instructions page 1" in w for w in extracted.warnings))
        self.assertNotIn("--- PDF PAGE 1 ", extracted.text)
        self.assertNotIn("thereare9questions", extracted.text.replace(" ", "").lower())

        upload = UploadedDocument(
            role="student_paper",
            file_name="Scanned Document.pdf",
            content_type="application/pdf",
            data=data,
        )
        sp_pages = extract_spatial_pages([upload])
        self.assertEqual(len(sp_pages), 10)
        self.assertTrue(sp_pages[0]["isCoverPage"])
        self.assertIsNone(sp_pages[0]["explicitMainQuestion"])
        self.assertEqual(
            [p["explicitMainQuestion"] for p in sp_pages[1:]],
            [1, 2, 3, 4, 5, 6, 7, 8, 9],
        )


if __name__ == "__main__":
    unittest.main()
