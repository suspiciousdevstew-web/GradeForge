from __future__ import annotations

import io
import unittest
import zipfile
from pathlib import Path

import pymupdf as fitz

from gradeforge import __version__
from gradeforge.precision import (
    clean_scanned_answer_for_display,
    evaluate_marking_confidence_and_revision,
)
from gradeforge.reports import (
    build_docx_report,
    build_pdf_report,
    build_report_html,
)
from gradeforge.schemas import BreakdownItem, MarkingResult, PointDecision, RubricItem


ROOT = Path(__file__).resolve().parent.parent


class V34ConfidenceCantonAndTableLayoutTests(unittest.TestCase):
    def test_version_is_at_least_3_4_0(self) -> None:
        parts = tuple(int(p) for p in __version__.split(".")[:3])
        self.assertGreaterEqual(parts, (3, 4, 0))

    def test_high_confidence_clean_script_ignores_benign_pipeline_notices(self) -> None:
        breakdown = [
            BreakdownItem(
                questionNumber="1(a)",
                marks=3.0,
                maxQuestionMarks=3.0,
                scannedAnswer="dy/dx = 3x^2 - 4x\nAt x = 2, gradient = 4",
                confidence=0.95,
                reviewFlag=False,
                reasoning="Correct derivative and substitution.",
                studentComment="Full marks awarded.",
                pointLedger=[
                    PointDecision(
                        pointId="P1",
                        markCode="M1",
                        requirement="Differentiate y wrt x",
                        maxMarks=1.0,
                        awardedMarks=1.0,
                        status="awarded",
                        verbatimQuote="dy/dx = 3x^2 - 4x",
                        quoteVerified=True,
                    ),
                    PointDecision(
                        pointId="P2",
                        markCode="A2",
                        requirement="Evaluate gradient = 4",
                        maxMarks=2.0,
                        awardedMarks=2.0,
                        status="awarded",
                        verbatimQuote="gradient = 4",
                        quoteVerified=True,
                    ),
                ],
            ),
            BreakdownItem(
                questionNumber="1(b)",
                marks=4.0,
                maxQuestionMarks=4.0,
                scannedAnswer="y - 3 = 4(x - 2) => y = 4x - 5",
                confidence=0.92,
                reviewFlag=False,
                reasoning="Tangent equation simplified cleanly.",
                studentComment="All marks credited.",
            ),
        ]
        summary = evaluate_marking_confidence_and_revision(
            breakdown=breakdown,
            warnings=[
                "Filtered 14 printed prompt/header line(s) from student paper before grading.",
                "Stored 1 new reusable RAG rule(s) learned from teacher-marked paper.",
            ],
            engine="vsapi:gpt-6.1-sol",
        )
        self.assertGreaterEqual(summary["overallConfidence"], 0.90)
        self.assertEqual(summary["confidenceLevel"], "high")
        self.assertFalse(summary["definitelyNeedsHumanRevision"])
        self.assertEqual(summary["humanRevisionWarnings"], [])

    def test_low_confidence_flagged_and_contradiction_trigger_human_revision_warnings(self) -> None:
        breakdown = [
            BreakdownItem(
                questionNumber="3(b)",
                marks=2.0,
                maxQuestionMarks=4.0,
                scannedAnswer="f''(0) = -2 ... crossed smudge near denominator",
                confidence=0.61,
                reviewFlag=True,
                contradictionDetected=True,
                ecfApplied=True,
                reasoning="Ambiguous sign in second derivative and contradictory final line.",
                pointLedger=[
                    PointDecision(
                        pointId="P1",
                        markCode="M1",
                        requirement="Substitute x=0",
                        maxMarks=1.0,
                        awardedMarks=1.0,
                        status="awarded",
                        verbatimQuote="hallucinated_line_not_in_ocr",
                        quoteVerified=False,
                    )
                ],
            ),
            BreakdownItem(
                questionNumber="4(a)",
                marks=5.0,
                maxQuestionMarks=5.0,
                scannedAnswer="r = 4 cos theta",
                confidence=0.94,
                reviewFlag=False,
                reasoning="Correct polar equation.",
            ),
        ]
        summary = evaluate_marking_confidence_and_revision(
            breakdown=breakdown,
            warnings=["Total differs from review target 10.0 by 3.0 marks."],
            moderation_summary={"adjustedQuestions": ["3(b)"]},
            engine="gemini:gemini-3.8-flash",
        )
        self.assertTrue(summary["definitelyNeedsHumanRevision"])
        self.assertIn(summary["confidenceLevel"], {"moderate", "low"})
        joined = " | ".join(summary["humanRevisionWarnings"])
        self.assertIn("Q3(b)", joined)
        self.assertIn("low marking confidence", joined)
        self.assertIn("contradictory statements", joined)
        self.assertIn("unverified script quote", joined)
        self.assertIn("Moderator Pass 2", joined)
        self.assertIn("review target", joined)

    def test_clean_scanned_answer_strips_internal_zone_markers_and_pua(self) -> None:
        raw = "[QUESTION_ZONE Q5(b) Page 4]\n--- Page 4 ---\n\uf02b y = e^{-2x}(A cos x + B sin x)\uf0b7"
        cleaned = clean_scanned_answer_for_display(raw)
        self.assertNotIn("QUESTION_ZONE", cleaned)
        self.assertNotIn("--- Page 4 ---", cleaned)
        self.assertNotIn("\uf02b", cleaned)
        self.assertIn("y = e^{-2x}(A cos x + B sin x)", cleaned)

    def test_reports_render_confidence_canton_and_two_column_explanations_table_en_and_zh(self) -> None:
        result = MarkingResult(
            subject="Further Mathematics",
            totalAwarded=5.0,
            maxMarks=8.0,
            overallConfidence=0.68,
            confidenceLevel="low",
            definitelyNeedsHumanRevision=True,
            humanRevisionWarnings=[
                "Q2(a) (1/4): flagged for human verification; low marking confidence (58%)",
                "Q2(a): OCR digit near-miss near right margin — verify 3 d.p. rounding.",
            ],
            needsReview=True,
            rubric=[
                RubricItem(questionNumber="1(a)", maxQuestionMarks=4.0, criteria="M1 A1 M1 A1"),
                RubricItem(questionNumber="2(a)", maxQuestionMarks=4.0, criteria="M1 A1 B1 A1"),
            ],
            breakdown=[
                BreakdownItem(
                    questionNumber="1(a)",
                    marks=4.0,
                    maxQuestionMarks=4.0,
                    scannedAnswer="int (1/(x^2 + 9)) dx = (1/3) arctan(x/3) + c",
                    confidence=0.96,
                    reviewFlag=False,
                    reasoning="Standard arctan integral form and constant of integration present.",
                    pointLedger=[
                        PointDecision(
                            pointId="P1",
                            markCode="M1",
                            requirement="Recognise arctan form",
                            maxMarks=2.0,
                            awardedMarks=2.0,
                            status="awarded",
                        ),
                        PointDecision(
                            pointId="P2",
                            markCode="A2",
                            requirement="Exact coefficient 1/3",
                            maxMarks=2.0,
                            awardedMarks=2.0,
                            status="awarded",
                        ),
                    ],
                ),
                BreakdownItem(
                    questionNumber="2(a)",
                    marks=1.0,
                    maxQuestionMarks=4.0,
                    scannedAnswer="theta = 0.524, r = 2.18?",
                    confidence=0.58,
                    reviewFlag=True,
                    reasoning="Valid polar setup, but final root blurred near margin.",
                    missingPoints=["Verify second root theta = -0.524"],
                ),
            ],
            studentSummary="Solid integration in Q1(a); review polar root precision in Q2(a).",
            overallFeedback="Human verification required on Q2(a).",
            engine="vsapi:gpt-6.1-sol",
        )

        # English HTML + PDF + DOCX
        html_en = build_report_html(result, student_name="Alex Rivera", paper_title="FP2 Mock", report_language="en")
        self.assertIn("Definitely Needs Human Revision", html_en)
        self.assertIn("68%", html_en)
        self.assertIn("Score: 4 / 4", html_en)
        self.assertIn("Score: 1 / 4", html_en)
        self.assertIn("Original scanned answers:", html_en)
        self.assertIn("The marking explanations:", html_en)
        self.assertIn("arctan(x/3)", html_en)

        import unicodedata
        pdf_en = build_pdf_report(result, student_name="Alex Rivera", paper_title="FP2 Mock", report_language="en")
        with fitz.open(stream=pdf_en, filetype="pdf") as doc:
            pdf_text = unicodedata.normalize("NFKC", "\n".join(page.get_text("text") for page in doc))
        self.assertIn("Definitely Needs Human Revision", pdf_text)
        self.assertIn("Original scanned answers:", pdf_text)
        self.assertIn("The marking explanations:", pdf_text)
        self.assertIn("Score: 4 / 4", pdf_text)

        docx_en = build_docx_report(result, student_name="Alex Rivera", paper_title="FP2 Mock", report_language="en")
        with zipfile.ZipFile(io.BytesIO(docx_en)) as zf:
            xml_en = zf.read("word/document.xml").decode("utf-8")
        self.assertIn("Definitely Needs Human Revision", xml_en)
        self.assertIn("Original scanned answers:", xml_en)
        self.assertIn("The marking explanations:", xml_en)
        self.assertIn("Score: 4 / 4", xml_en)

        # Chinese HTML + PDF
        html_zh = build_report_html(result, student_name="林伟", paper_title="进阶数学", report_language="zh")
        self.assertIn("必须人工复核", html_zh)
        self.assertIn("Original scanned answers", html_zh)
        self.assertIn("The marking explanations", html_zh)

    def test_classic_ui_renders_confidence_canton_and_two_column_explanations_table(self) -> None:
        ui_text = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((ROOT / "ui").rglob("*"))
            if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts
        )
        self.assertIn("markingConfidenceCanton", ui_text)
        self.assertIn("% conf", ui_text)
        self.assertIn("Original scanned answers:", ui_text)
        self.assertIn("The marking explanations:", ui_text)
        self.assertNotIn("welcomeOverlay", ui_text)
        self.assertNotIn("blackHoleCanvas", ui_text)
        self.assertRegex(ui_text, r"GradeForge v(?:3\.(?:[4-9]|[1-9]\d+)|[4567]\.\d+)")


if __name__ == "__main__":
    unittest.main()
