# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import io
import shutil
import unicodedata
import unittest
import zipfile

from PIL import Image, ImageDraw

import gradeforge
from gradeforge.config import HISTORY_FILE, PAGE_ASSETS_DIR
from gradeforge.reports import build_docx_report, build_pdf_report, build_report_html
from gradeforge.server import add_history, export_history_entry, export_report


def _make_synthetic_page_png(title: str, lines: list[tuple[int, int, str]]) -> bytes:
    img = Image.new("RGB", (900, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([36, 36, 864, 1164], outline=(180, 190, 205), width=2)
    draw.text((64, 60), title, fill=(20, 25, 35))
    for x, y, txt in lines:
        draw.text((x, y), txt, fill=(15, 23, 42))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class V36SideBySideAnnotatedExportTests(unittest.TestCase):
    def test_version_is_at_least_3_6_0(self) -> None:
        parts = tuple(int(x) for x in gradeforge.__version__.split(".")[:3])
        self.assertGreaterEqual(parts, (3, 6, 0))

    def test_pdf_docx_and_html_render_highlighted_left_pages_right_explanations_and_end_confidence(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz  # type: ignore[no-redef]

        session_dir = PAGE_ASSETS_DIR / "test_v36_export_session"
        session_dir.mkdir(parents=True, exist_ok=True)
        try:
            p1_png = _make_synthetic_page_png(
                "Pearson Edexcel WFM01/01 Cover Page",
                [
                    (80, 320, "Instructions: Answer all questions in the spaces provided."),
                    (80, 380, "Information: There are 9 questions. Total mark is 75."),
                ],
            )
            p2_png = _make_synthetic_page_png(
                "Question 1 (4 Marks)",
                [
                    (80, 180, "1. Show sum r^2(r+2) = 1/12 n(n+1)(an^2 + bn + c)"),
                    (110, 340, "= 1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1)"),
                    (110, 440, "= 1/12 n(n+1)(3n^2 + 7n + 2), a=3, b=7, c=2"),
                ],
            )
            p3_png = _make_synthetic_page_png(
                "Question 2 (7 Marks)",
                [
                    (100, 260, "(a) 2 - 3i"),
                    (100, 460, "(b) (x^2 - 4x + 13)(2x^2 + 3) = 0 => x = +- sqrt(6)/2 i"),
                ],
            )
            (session_dir / "page_1.png").write_bytes(p1_png)
            (session_dir / "page_2.png").write_bytes(p2_png)
            (session_dir / "page_3.png").write_bytes(p3_png)

            sample_result = {
                "subject": "Further Mathematics",
                "totalAwarded": 8.0,
                "maxMarks": 9.0,
                "overallConfidence": 0.91,
                "confidenceLevel": "high",
                "definitelyNeedsHumanRevision": True,
                "humanRevisionWarnings": [
                    "Q1 (3/4): verify arithmetic multiplier slip 2(2n+1) vs 4(2n+1) on dM1/A0 boundary."
                ],
                "overallFeedback": "Strong complex roots mastery in Q2; watch common-denominator factoring in Q1.",
                "studentSummary": "Prioritize checking constant terms with n=1 on series summation proofs.",
                "reportNarrative": "Examiner audit confirmed 8/9 marks across Q1 and Q2.",
                "engine": "vsapi:gpt-6.1-sol",
                "scriptPages": [
                    {
                        "pageNumber": 1,
                        "fileName": "Scanned_Document.pdf",
                        "width": 900,
                        "height": 1200,
                        "isCoverPage": True,
                        "imageUrl": "/api/page-assets/test_v36_export_session/page_1.png",
                    },
                    {
                        "pageNumber": 2,
                        "fileName": "Scanned_Document.pdf",
                        "width": 900,
                        "height": 1200,
                        "isCoverPage": False,
                        "imageUrl": "/api/page-assets/test_v36_export_session/page_2.png",
                    },
                    {
                        "pageNumber": 3,
                        "fileName": "Scanned_Document.pdf",
                        "width": 900,
                        "height": 1200,
                        "isCoverPage": False,
                        "imageUrl": "/api/page-assets/test_v36_export_session/page_3.png",
                    },
                ],
                "breakdown": [
                    {
                        "questionNumber": "1",
                        "marks": 3.0,
                        "maxQuestionMarks": 4.0,
                        "confidence": 0.86,
                        "reviewFlag": True,
                        "reviewReasons": ["Verify dM1 algebra condolence"],
                        "scannedAnswer": "1/4 n^2(n+1)^2 + 2 * 1/6 n(n+1)(2n+1) = 1/12 n(n+1)(3n^2 + 7n + 2)",
                        "reasoning": "B1 M1 dM1 earned; A0 lost on 2(2n+1) instead of 4(2n+1).",
                        "missingPoints": ["Factor 4(2n+1) to reach 3n^2 + 11n + 4"],
                        "statusColor": "yellow",
                        "anchorPage": 2,
                        "anchorY": 0.30,
                        "answerSegments": [
                            {
                                "page": 2,
                                "x": 0.10,
                                "y": 0.26,
                                "w": 0.76,
                                "h": 0.18,
                                "segmentIndex": 1,
                                "statusColor": "yellow",
                                "earnedCodes": ["B1", "M1", "dM1"],
                            }
                        ],
                        "creditHighlights": [
                            {
                                "pointId": "P1",
                                "markCode": "M1",
                                "awardedMarks": 1.0,
                                "maxMarks": 1.0,
                                "status": "awarded",
                                "boxes": [{"page": 2, "x": 0.12, "y": 0.28, "w": 0.52, "h": 0.03}],
                            }
                        ],
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "B1", "requirement": "Expands r^3 + 2r^2", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P2", "markCode": "M1", "requirement": "Substitutes standard formulae", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P3", "markCode": "dM1", "requirement": "Factors out 1/12 n(n+1)", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P4", "markCode": "A1", "requirement": "Reaches 3n^2 + 11n + 4", "maxMarks": 1.0, "awardedMarks": 0.0, "status": "unmet"},
                        ],
                    },
                    {
                        "questionNumber": "2(A)",
                        "marks": 1.0,
                        "maxQuestionMarks": 1.0,
                        "confidence": 0.98,
                        "scannedAnswer": "2 - 3i",
                        "reasoning": "Exact conjugate stated.",
                        "statusColor": "green",
                        "anchorPage": 3,
                        "anchorY": 0.22,
                        "answerSegments": [
                            {"page": 3, "x": 0.10, "y": 0.20, "w": 0.35, "h": 0.06, "segmentIndex": 1, "statusColor": "green", "earnedCodes": ["B1"]}
                        ],
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "B1", "requirement": "States 2 - 3i", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"}
                        ],
                    },
                    {
                        "questionNumber": "2(B)",
                        "marks": 4.0,
                        "maxQuestionMarks": 4.0,
                        "confidence": 0.96,
                        "scannedAnswer": "(x^2 - 4x + 13)(2x^2 + 3) = 0 => +- sqrt(6)/2 i",
                        "reasoning": "All stages shown and exact roots obtained.",
                        "statusColor": "green",
                        "anchorPage": 3,
                        "anchorY": 0.40,
                        "answerSegments": [
                            {"page": 3, "x": 0.10, "y": 0.36, "w": 0.72, "h": 0.12, "segmentIndex": 1, "statusColor": "green", "earnedCodes": ["M1", "M1", "dM1", "A1"]}
                        ],
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "M1", "requirement": "Forms x^2 - 4x + 13", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P2", "markCode": "M1", "requirement": "Finds 2x^2 + 3", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P3", "markCode": "dM1", "requirement": "Solves 2x^2 + 3 = 0", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P4", "markCode": "A1", "requirement": "Exact roots +- sqrt(6)/2 i", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                        ],
                    },
                ],
            }

            # 1. Verify Landscape Side-by-Side PDF Report
            pdf_bytes = build_pdf_report(
                sample_result,
                student_name="Steven",
                paper_title="WFM01 Summer 2023",
                report_language="en",
            )
            with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf_doc:
                self.assertGreaterEqual(len(pdf_doc), 4)
                # Landscape orientation (width > height)
                self.assertGreater(pdf_doc[0].rect.width, pdf_doc[0].rect.height)
                # Pages 1..3 embed the annotated student script images on the left
                self.assertGreaterEqual(len(pdf_doc[0].get_images()), 1)
                self.assertGreaterEqual(len(pdf_doc[1].get_images()), 1)
                self.assertGreaterEqual(len(pdf_doc[2].get_images()), 1)

                p1_text = unicodedata.normalize("NFKC", pdf_doc[0].get_text("text"))
                p2_text = unicodedata.normalize("NFKC", pdf_doc[1].get_text("text"))
                end_text = unicodedata.normalize("NFKC", "\n".join(pg.get_text("text") for pg in pdf_doc[3:]))

            self.assertIn("excluded from marking", p1_text.lower())
            self.assertIn("Score: 3 / 4", p2_text)
            # Final feedback, mark-type diagnostics, recovery plan, and overall confidence rating are at the END
            self.assertIn("Final Feedback, Diagnostic Summary & Overall Confidence Rating", end_text)
            self.assertIn("Method Marks (M/dM)", end_text)
            self.assertIn("Accuracy Marks (A)", end_text)
            self.assertIn("Prioritized Lost-Mark Recovery Plan", end_text)
            self.assertIn("Strong complex roots mastery in Q2", end_text)
            self.assertIn("Definitely Needs Human Revision", end_text)
            self.assertIn("91%", end_text)

            # 2. Verify Landscape Side-by-Side DOCX Report with embedded annotated page PNGs
            docx_bytes = build_docx_report(
                sample_result,
                student_name="Steven",
                paper_title="WFM01 Summer 2023",
                report_language="en",
            )
            with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
                names = set(zf.namelist())
                self.assertIn("word/media/script_page_1.png", names)
                self.assertIn("word/media/script_page_2.png", names)
                self.assertIn("word/media/script_page_3.png", names)
                self.assertIn("word/_rels/document.xml.rels", names)
                doc_xml = zf.read("word/document.xml").decode("utf-8")

            self.assertIn('w:orient="landscape"', doc_xml)
            idx_breakdown = doc_xml.find("Annotated Student Script &amp; Aligned Marking Explanations")
            idx_final_fb = doc_xml.find("Strong complex roots mastery in Q2")
            idx_conf_end = doc_xml.find("Overall Marking Confidence Rating &amp; Human Revision Status")
            self.assertGreater(idx_breakdown, 0)
            self.assertGreater(idx_final_fb, idx_breakdown)
            self.assertGreater(idx_conf_end, idx_final_fb)

            # 3. Verify Standalone HTML Report & Server HTML/History export routes
            html_str = build_report_html(
                sample_result,
                student_name="Steven",
                paper_title="WFM01 Summer 2023",
                report_language="en",
            )
            self.assertIn("data:image/png;base64,", html_str)
            self.assertLess(html_str.find("data:image/png;base64,"), html_str.find("Overall Marking Confidence Rating"))

            html_resp = export_report(
                {"result": sample_result, "format": "html", "studentName": "Steven", "paperTitle": "WFM01"}
            )
            self.assertEqual(html_resp.status_code, 200)
            self.assertIn("text/html", html_resp.media_type)

            # Verify History export preserves scriptPages & embedded page images
            from gradeforge.storage import history_store as _hs_test
            _hs_before = _hs_test.read()
            hist_backup = HISTORY_FILE.read_bytes() if HISTORY_FILE.exists() else None
            try:
                rows = add_history({**sample_result, "awardedMarks": 8.0, "studentName": "Steven", "paperTitle": "WFM01"})
                hid = rows[0]["id"]
                hist_pdf_resp = export_history_entry(hid, {"format": "pdf"})
                self.assertEqual(hist_pdf_resp.status_code, 200)
                with fitz.open(stream=hist_pdf_resp.body, filetype="pdf") as h_doc:
                    self.assertGreaterEqual(len(h_doc[1].get_images()), 1)
            finally:
                _hs_test.write(_hs_before)
                if hist_backup is None:
                    if HISTORY_FILE.exists():
                        HISTORY_FILE.unlink()
                else:
                    HISTORY_FILE.write_bytes(hist_backup)
                _hs_test.write(_hs_before)
        finally:
            shutil.rmtree(session_dir, ignore_errors=True)

    def test_large_32_question_paper_paginates_end_summary_with_zero_blank_pages_and_clean_math(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz  # type: ignore[no-redef]

        breakdown = [
            {
                "questionNumber": f"{(i // 4) + 1}({chr(65 + (i % 4))})",
                "marks": float(i % 3),
                "maxQuestionMarks": 2.0,
                "confidence": 0.92 if (i % 5) else 0.64,
                "reviewFlag": (i % 5) == 0,
                "scannedAnswer": r"[Re-attributed from Q2]: \sum_{r=1}^{n} \frac{1}{4} n^2 \pm \sqrt{6}",
                "reasoning": r"Evaluated \frac{1}{12}n(n+1) correctly.",
                "missingPoints": ["State final simplified integer coefficient"] if (i % 3) < 2 else [],
                "pointLedger": [
                    {
                        "pointId": "P1",
                        "markCode": "M1",
                        "requirement": r"Applies \frac{1}{4}n^2(n+1)^2",
                        "maxMarks": 1.0,
                        "awardedMarks": 1.0 if (i % 3) >= 1 else 0.0,
                        "status": "awarded" if (i % 3) >= 1 else "not_awarded",
                        "verbatimQuote": r"\frac{1}{4}n^2",
                    },
                    {
                        "pointId": "P2",
                        "markCode": "A1",
                        "requirement": "Exact simplified form",
                        "maxMarks": 1.0,
                        "awardedMarks": 1.0 if (i % 3) >= 2 else 0.0,
                        "status": "awarded" if (i % 3) >= 2 else "not_awarded",
                    },
                ],
            }
            for i in range(32)
        ]
        large_result = {
            "subject": "Further Mathematics",
            "totalAwarded": 32.0,
            "maxMarks": 64.0,
            "overallConfidence": 0.84,
            "confidenceLevel": "moderate",
            "definitelyNeedsHumanRevision": True,
            "humanRevisionWarnings": ["Check borderline working on Q1(A) and Q2(B)."],
            "overallFeedback": "Solid method marks across series and complex numbers; improve final simplification.",
            "reportNarrative": "<think>internal scratchpad</think>Overall judgement\n Verified 32 sub-questions.\n"
            + "\n".join(f"Q{(i // 4) + 1}({chr(65 + (i % 4))}): Detailed examiner check completed." for i in range(32)),
            "breakdown": breakdown,
        }
        pdf_bytes = build_pdf_report(large_result, student_name="Steven Su", paper_title="FP1 32-Part Paper", report_language="en")
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            self.assertGreaterEqual(len(doc), 12)
            for idx, page in enumerate(doc):
                txt = unicodedata.normalize("NFKC", page.get_text("text")).strip()
                self.assertTrue(len(txt) > 25, f"PDF page {idx + 1} rendered blank!")
            all_text = unicodedata.normalize("NFKC", "\n".join(p.get_text("text") for p in doc))
            last_text = unicodedata.normalize("NFKC", "\n".join(p.get_text("text") for p in doc[-3:]))

        self.assertNotIn("[Re-attributed", all_text)
        self.assertNotIn(r"\frac", all_text)
        self.assertNotIn("internal scratchpad", all_text)
        self.assertIn("Main-Question Mastery", all_text)
        self.assertIn("Solid method marks across series", last_text)
        self.assertIn("84%", last_text)


if __name__ == "__main__":
    unittest.main()
