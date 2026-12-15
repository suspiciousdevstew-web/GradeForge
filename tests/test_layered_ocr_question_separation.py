from __future__ import annotations

import json
import unittest
from pathlib import Path

from PIL import Image

import gradeforge
from gradeforge.answer_router import (
    classify_page_lines_question_vs_answer_with_ai,
    collect_student_segments,
)
from gradeforge.ocr_enhance import (
    apple_vision_available,
    filter_margin_watermark_words,
    run_handwriting_zone_math_ocr_layer,
    run_on_device_ensemble_ocr,
    sanitize_bogus_kana_in_math_ocr,
    strip_glued_margin_stamp_text,
)
from gradeforge.precision import (
    decompose_rubric_item,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import map_student_answers_and_stems_by_question, parse_rubric
from gradeforge.schemas import (
    BreakdownItem,
    MarkingResult,
    PointDecision,
    PrecisionOptions,
    RubricItem,
)
from gradeforge.spatial_layout import (
    _cluster_vision_observations_to_lines,
    _detect_page_booklet_metadata,
    _fuse_handwriting_layer_into_lines,
    align_breakdown_to_spatial_pages,
    annotate_spatial_page_ocr_layers,
)


class V39LayeredOcrAndQuestionSeparationTests(unittest.TestCase):
    def test_version_is_3_9_0(self) -> None:
        parts = tuple(int(p) for p in gradeforge.__version__.split(".")[:3])
        self.assertGreaterEqual(parts, (3, 9, 0))

    def test_mark_scheme_supplement_stripped_and_wfm01_parses_75_marks_zero_phantoms(self) -> None:
        # Inject the exact raw supplement lines that corrupted history_a8f9d1daf749 (2X, 12A, 12(D), 1(K), 9(B))
        scheme_with_supplement = """
--- PDF PAGE 8 TEXT ---
Question ; Number | Scheme | Notes | Marks
2 | 2x^4 - 8x^3 + 29x^2 - 12x + 39 = 0, x = 2 + 3i | |
(a) | 2 - 3i | Correct conjugate | B1
| | | (1)
(b) | x^2 - 4x + 13 ; 2x^2 + 3 | M1 M1 dM1 A1 | (4)
(c) | Argand diagram | B1 B1 | (2)
[Visual Math OCR Supplement]:
2x^4 - 8x^3 + 29x^2 - 12x + 39 = 0
12a - 5b = 4
12(d) = 13
1(k) = 18M
--- PDF PAGE 14 TEXT ---
Question ; Number | Scheme | Notes | Marks
8 | y^2 = 8x P(2p^2, 4p) Q(2/p^2, -4/p) | |
(a) ; Subs. both ; x and y ; into ; y^2 = 8x | LHS = RHS | B1*
| | | (1)
Alt ; Subs. x or y | Alternative | B1*
| | | (1)
8(b) | Focus (2, 0) ; PQ passes through (2, 0) | B1 M1 A1 A1* | (4)
8 cont. | (c) Tangent at P and Q meet at R | M1 A1 M1 A1 M1 A1 dM1 A1 | (8)
--- PDF PAGE 18 TEXT ---
Question ; Number | Scheme | Notes | Marks
9 | f(n) = 4^n + 6n - 10 | General guidance: starting with f(3) scores 01110 |
Way 1 ; f(k+1) - f(k) | f(2) = 18 | B1 M1 M1 A1 A1
| | | (5)
"""
        parsed = parse_rubric(scheme_with_supplement, 27.0)
        q_nums = [r.questionNumber for r in parsed]
        self.assertEqual(q_nums, ["2(A)", "2(B)", "2(C)", "8(A)", "8(B)", "8(C)", "9"])
        for phantom in ("2X", "12A", "12(D)", "1(K)", "9(B)", "9(B)(I)", "8"):
            self.assertNotIn(phantom, q_nums)
        self.assertAlmostEqual(sum(r.maxQuestionMarks for r in parsed), 25.0, places=4)

        # If real history_a8f9d1daf749 exists locally, verify full 75-mark WFM01 mark scheme parses cleanly
        hist_path = Path.home() / "Library/Application Support/GradeForge/data/history.json"
        if hist_path.exists():
            data = json.loads(hist_path.read_text(encoding="utf-8"))
            entries = data.get("entries", data) if isinstance(data, dict) else data
            rec = next((r for r in entries if isinstance(r, dict) and r.get("id") == "history_a8f9d1daf749"), None)
            if rec and len(rec.get("extractedDocuments") or []) >= 2:
                ms_raw = rec["extractedDocuments"][1]["text"]
                full_qs = parse_rubric(ms_raw, 75.0)
                self.assertEqual(len(full_qs), 23)
                self.assertAlmostEqual(sum(q.maxQuestionMarks for q in full_qs), 75.0, places=4)
                full_nums = [q.questionNumber for q in full_qs]
                for phantom in ("2X", "12A", "12(D)", "1(K)", "9(B)"):
                    self.assertNotIn(phantom, full_nums)

    def test_margin_watermark_and_kana_math_sanitization_preserve_chinese_and_math(self) -> None:
        self.assertEqual(
            strip_glued_margin_stamp_text("n(n+1)(3n^2+7n+2) | DO NOT WRITE IN THIS AREA"),
            "n(n+1)(3n^2+7n+2)",
        )
        self.assertEqual(
            strip_glued_margin_stamp_text("where a, b and c are integers. | (4) | AREA"),
            "where a, b and c are integers. | (4)",
        )
        kept_wds = filter_margin_watermark_words(
            [
                {"text": "n(n+1)", "x": 0.25, "y": 0.50, "w": 0.12, "h": 0.02},
                {"text": "(4)", "x": 0.726, "y": 0.28, "w": 0.026, "h": 0.018},
                {"text": "DO", "x": 0.85, "y": 0.45, "w": 0.02, "h": 0.02},
                {"text": "AREA", "x": 0.85, "y": 0.50, "w": 0.02, "h": 0.02},
            ]
        )
        self.assertEqual([w["text"] for w in kept_wds], ["n(n+1)", "(4)"])

        # Bogus kana glitches from P2 math handwriting must be stripped cleanly while keeping Chinese & math intact
        self.assertEqual(sanitize_bogus_kana_in_math_ocr("初そんゃりで"), "")
        self.assertEqual(sanitize_bogus_kana_in_math_ocr("もしかとなを処やれも"), "")
        self.assertEqual(sanitize_bogus_kana_in_math_ocr("n(n+1)(3n^2+7n+2) しこと"), "n(n+1)(3n^2+7n+2)")
        self.assertEqual(sanitize_bogus_kana_in_math_ocr("解：设复数根为 x = 2 - 3i"), "解：设复数根为 x = 2 - 3i")

    def test_top_grouped_p3_question_and_answer_separation_and_highlight_lockout(self) -> None:
        # Exact P3 geometry from Scanned Document.pdf (printed Q2(a..c) at y=0.11..0.339, student below y=0.34)
        p3_lines = [
            {"page": 3, "text": "2. In this question you must show all stages of your working.", "x": 0.124, "y": 0.111, "w": 0.541, "h": 0.018},
            {"page": 3, "text": "Solutions relying on calculator technology are not acceptable.", "x": 0.256, "y": 0.138, "w": 0.423, "h": 0.018},
            {"page": 3, "text": "Given that x = 2 + 3i is a root of the equation", "x": 0.152, "y": 0.166, "w": 0.303, "h": 0.018},
            {"page": 3, "text": "2x^4 - 8x^3 + 29x^2 - 12x + 39 = 0", "x": 0.367, "y": 0.195, "w": 0.203, "h": 0.018},
            {"page": 3, "text": "(a) write down another complex root of this equation.", "x": 0.156, "y": 0.228, "w": 0.348, "h": 0.018},
            {"page": 3, "text": "(1)", "x": 0.726, "y": 0.241, "w": 0.026, "h": 0.016, "words": [{"text": "(1)", "x": 0.726, "y": 0.241, "w": 0.026, "h": 0.016}]},
            {"page": 3, "text": "(b) Use algebra to determine the other 2 roots of the equation.", "x": 0.156, "y": 0.269, "w": 0.400, "h": 0.018},
            {"page": 3, "text": "(4)", "x": 0.726, "y": 0.282, "w": 0.026, "h": 0.016, "words": [{"text": "(4)", "x": 0.726, "y": 0.282, "w": 0.026, "h": 0.016}]},
            {"page": 3, "text": "(c) Show all 4 roots on a single Argand diagram.", "x": 0.158, "y": 0.311, "w": 0.316, "h": 0.018},
            {"page": 3, "text": "(2)", "x": 0.727, "y": 0.323, "w": 0.024, "h": 0.016, "words": [{"text": "(2)", "x": 0.727, "y": 0.323, "w": 0.024, "h": 0.016}]},
            {"page": 3, "text": "a) 2-3i", "x": 0.164, "y": 0.345, "w": 0.095, "h": 0.022},
            {"page": 3, "text": "b) x1 = 2+3i, x2 = 2-3i", "x": 0.171, "y": 0.385, "w": 0.210, "h": 0.024},
            {"page": 3, "text": "x^2 - 4x + 13 = 0", "x": 0.410, "y": 0.427, "w": 0.150, "h": 0.022},
            {"page": 3, "text": "(2x^4 - 8x^3 + 29x^2 - 12x + 39) / (x^2 - 4x + 13) = 2x^2 + 3", "x": 0.290, "y": 0.464, "w": 0.310, "h": 0.026},
            {"page": 3, "text": "x3 = sqrt(6)/2 i, x4 = -sqrt(6)/2 i", "x": 0.258, "y": 0.527, "w": 0.240, "h": 0.024},
            {"page": 3, "text": "c) Argand diagram: (2, 3), (2, -3), (0, sqrt(6)/2), (0, -sqrt(6)/2)", "x": 0.183, "y": 0.587, "w": 0.350, "h": 0.024},
            {"page": 3, "text": "P 7 3 4 8 6A0 4 3 2", "x": 0.378, "y": 0.911, "w": 0.218, "h": 0.018},
        ]
        meta = _detect_page_booklet_metadata(p3_lines, has_overlay=True)
        self.assertGreaterEqual(meta["topPrintedCutoffY"], 0.33)
        self.assertLessEqual(meta["topPrintedCutoffY"], 0.36)
        self.assertEqual(meta["explicitMainQuestion"], 2)

        annotated = annotate_spatial_page_ocr_layers(p3_lines, top_printed_cutoff_y=meta["topPrintedCutoffY"])
        for ln in annotated[:10]:
            self.assertTrue(ln["isPrintedQuestion"], f"Printed line must be locked: {ln['text']!r}")
            self.assertEqual(ln["ocrLayer"], "printed_question")
            ln["pageTopPrintedCutoffY"] = meta["topPrintedCutoffY"]
        for ln in annotated[10:16]:
            self.assertFalse(ln["isPrintedQuestion"], f"Student line must remain active: {ln['text']!r}")
            self.assertEqual(ln["ocrLayer"], "student_answer")
            ln["pageTopPrintedCutoffY"] = meta["topPrintedCutoffY"]
        self.assertEqual(annotated[16]["ocrLayer"], "margin_boilerplate")

        # Test top-grouped text segmentation in rubric.py
        rubric = [
            RubricItem(questionNumber="2(A)", maxQuestionMarks=1.0, criteria="2 - 3i"),
            RubricItem(questionNumber="2(B)", maxQuestionMarks=4.0, criteria="x^2 - 4x + 13 ; 2x^2 + 3 ; +-sqrt(6)/2 i"),
            RubricItem(questionNumber="2(C)", maxQuestionMarks=2.0, criteria="Plots 4 roots on Argand diagram"),
        ]
        full_p3_txt = "\n".join(ln["text"] for ln in p3_lines[:-1])
        mapped, stems = map_student_answers_and_stems_by_question(full_p3_txt, rubric)
        self.assertIn("2-3i", mapped["2(A)"][0])
        self.assertIn("2x^2 + 3", mapped["2(B)"][0])
        self.assertIn("Argand", mapped["2(C)"][0])
        self.assertNotIn("Given that x = 2 + 3i", mapped["2(A)"][0])
        self.assertNotIn("2x^4 - 8x^3", mapped["2(A)"][0])
        self.assertIn("write down another complex root", stems["2(A)"].lower())

        # Test spatial highlight lockout: quoting 'x = 2 + 3i' or '2x^4 - 8x^3' MUST NEVER highlight y < 0.33!
        result = MarkingResult(
            totalAwarded=5.0,
            maxMarks=7.0,
            overallFeedback="Good work.",
            engine="DeepSeek",
            rubric=rubric,
            breakdown=[
                BreakdownItem(
                    questionNumber="2(A)",
                    marks=1.0,
                    maxQuestionMarks=1.0,
                    reasoning="Valid conjugate root 2-3i written at y=0.345.",
                    pointLedger=[PointDecision(pointId="B1", markCode="B1", requirement="2-3i", maxMarks=1.0, awardedMarks=1.0, status="awarded", verbatimQuote="2-3i", quoteVerified=True)],
                    evidence=["2-3i"],
                ),
                BreakdownItem(
                    questionNumber="2(B)",
                    marks=3.0,
                    maxQuestionMarks=4.0,
                    reasoning="Quadratic factor and quotient computed cleanly.",
                    pointLedger=[
                        PointDecision(pointId="M1", markCode="M1", requirement="Conjugate pair", maxMarks=1.0, awardedMarks=1.0, status="awarded", verbatimQuote="x = 2 + 3i", quoteVerified=True),
                        PointDecision(pointId="M2", markCode="M1", requirement="Division", maxMarks=1.0, awardedMarks=1.0, status="awarded", verbatimQuote="2x^4 - 8x^3 + 29x^2 - 12x + 39 = 2x^2 + 3", quoteVerified=True),
                    ],
                    evidence=["x1 = 2+3i", "2x^2 + 3"],
                ),
                BreakdownItem(
                    questionNumber="2(C)",
                    marks=1.0,
                    maxQuestionMarks=2.0,
                    reasoning="Argand diagram axes and roots sketched.",
                    evidence=["Argand diagram"],
                ),
            ],
        )
        spatial_pages = [
            {
                "pageNumber": 3,
                "sourcePage": 3,
                "fileName": "Scanned Document.pdf",
                "width": 960,
                "height": 1356,
                "imageUrl": "/api/page-assets/s/page_3.jpg",
                "isCoverPage": False,
                "isBlankContinuation": False,
                "topPrintedCutoffY": meta["topPrintedCutoffY"],
                "lines": annotated,
            }
        ]
        align_breakdown_to_spatial_pages(result, spatial_pages, exam_board="edexcel_aqa", subject="Further Mathematics")
        for row in result.breakdown:
            for seg in row.answerSegments:
                self.assertGreaterEqual(seg.y, 0.335, f"{row.questionNumber} segment leaked onto printed question: {seg}")
                self.assertLessEqual(seg.x + seg.w, 0.82)
            for ch in row.creditHighlights:
                for b in ch.boxes:
                    self.assertGreaterEqual(b.y, 0.335, f"{row.questionNumber} credit highlight leaked onto printed question: {b}")

    def test_algorithm_plus_llm_line_classifier_and_printed_quote_revocation(self) -> None:
        pages_meta = [
            {
                "pageNumber": 3,
                "sourcePage": 3,
                "explicitMainQuestion": 2,
                "topPrintedCutoffY": 0.24,
                "isCoverPage": False,
                "isBlankContinuation": False,
                "lines": [
                    {"page": 3, "text": "2. Solve the equation:", "x": 0.12, "y": 0.11, "w": 0.30, "h": 0.018, "ocrLayer": "printed_question", "isPrintedQuestion": True, "printedConfidence": 0.96},
                    {"page": 3, "text": "2x^4 - 8x^3 + 29x^2 - 12x + 39 = 0", "x": 0.35, "y": 0.26, "w": 0.22, "h": 0.018, "ocrLayer": "student_answer", "isPrintedQuestion": False, "printedConfidence": 0.40},
                    {"page": 3, "text": "a) 2 - 3i", "x": 0.16, "y": 0.34, "w": 0.10, "h": 0.022, "ocrLayer": "student_answer", "isPrintedQuestion": False, "printedConfidence": 0.05},
                    {"page": 3, "text": "b) (x - 2)^2 = -9 => x^2 - 4x + 13 = 0", "x": 0.17, "y": 0.40, "w": 0.32, "h": 0.022, "ocrLayer": "student_answer", "isPrintedQuestion": False, "printedConfidence": 0.05},
                ],
            }
        ]
        rubric = [
            RubricItem(questionNumber="2(A)", maxQuestionMarks=1.0, criteria="2 - 3i", questionStem="Given x = 2+3i, write another root"),
            RubricItem(questionNumber="2(B)", maxQuestionMarks=4.0, criteria="x^2 - 4x + 13 = 0 ; 2x^2 + 3 = 0"),
        ]

        def _fake_classifier(*_args, **_kwargs):
            # Intentionally try to route P3.L0 (high-conf printed) as student answer too — Consensus Guard must block it!
            return (
                json.dumps(
                    {
                        "pages": [
                            {
                                "pageNumber": 3,
                                "printedQuestionLineIds": ["P3.L0", "P3.L1"],
                                "crossedOutLineIds": [],
                                "studentAnswerGroups": [
                                    {"questionNumber": "2(A)", "lineIds": ["P3.L0", "P3.L2"]},
                                    {"questionNumber": "2(B)", "lineIds": ["P3.L3"]},
                                ],
                            }
                        ]
                    }
                ),
                {"usage": {"inputTokens": 120, "outputTokens": 60}},
            )

        mapped, stems, pages_by_q, tele = classify_page_lines_question_vs_answer_with_ai(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Further Mathematics",
            api_caller=_fake_classifier,
            parse_json_fn=json.loads,
        )
        self.assertTrue(tele["invoked"])
        self.assertTrue(pages_meta[0]["lines"][0]["isPrintedQuestion"])
        self.assertTrue(pages_meta[0]["lines"][1]["isPrintedQuestion"])
        self.assertEqual(mapped["2(A)"][0], "a) 2 - 3i")
        self.assertIn("x^2 - 4x + 13", mapped["2(B)"][0])
        self.assertEqual(pages_by_q["2(A)"], [3])

        # Printed lines in pages_meta must NEVER be harvested as unclaimed blocks by collect_student_segments
        raw_combo = "\n".join(ln["text"] for ln in pages_meta[0]["lines"])
        segs = collect_student_segments(mapped, raw_combo, stems, pages_meta)
        self.assertTrue(all("29x^2" not in s["text"] and "Solve the equation" not in s["text"] for s in segs))

        # Printed-stem quote revocation even if `full_student_text` still contains the printed question equation!
        ctx = {
            "rubricItem": decompose_rubric_item(rubric[1]),
            "questionNumber": "2(B)",
            "hasMultimodalPageImage": True,
            "studentAnswerEvidence": "x^2 - 4x + 13 = 0",
            "detectedQuestionStem": "2. Solve the equation: Given that x = 2 + 3i is a root of 2x^4 - 8x^3 + 29x^2 - 12x + 39 = 0",
        }
        revoked_row, warns = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "2(B)",
                "marks": 2.0,
                "confidence": 0.90,
                "pointLedger": [
                    {
                        "pointId": "M1",
                        "markCode": "M1",
                        "requirement": "Quadratic factor",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "x^2 - 4x + 13 = 0",
                    },
                    {
                        "pointId": "M2",
                        "markCode": "M1",
                        "requirement": "Division",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "Given that x = 2 + 3i is a root",
                    },
                ],
            },
            context=ctx,
            full_student_text=f"{ctx['detectedQuestionStem']}\n{ctx['studentAnswerEvidence']}",
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(revoked_row.marks, 1.0)
        self.assertTrue(any("printed question prompt" in w.lower() for w in warns))

    def test_real_page2_and_page3_layered_ocr_if_present(self) -> None:
        base = Path.home() / "Library/Application Support/GradeForge/data/page_assets/pages_8670dc4b0e9b"
        if not ((base / "page_2.jpg").exists() and (base / "page_3.jpg").exists()) or not apple_vision_available():
            self.skipTest("Local scanned page assets or Apple Vision unavailable")
        for pg_no, exp_min_cut, exp_max_cut, exp_q in ((2, 0.22, 0.27, 1), (3, 0.32, 0.36, 2)):
            with Image.open(base / f"page_{pg_no}.jpg") as raw_im:
                im = raw_im.convert("RGB")
                obs1 = run_on_device_ensemble_ocr(im, include_words=True)
                l1 = _cluster_vision_observations_to_lines(obs1, pg_no)
                meta = _detect_page_booklet_metadata(l1, has_overlay=True, rgb_image=im)
                cut_y = float(meta.get("topPrintedCutoffY") or 0.0)
                self.assertEqual(meta["explicitMainQuestion"], exp_q)
                self.assertGreaterEqual(cut_y, exp_min_cut)
                self.assertLessEqual(cut_y, exp_max_cut)
                hw = run_handwriting_zone_math_ocr_layer(im, y_start_norm=cut_y)
                fused = _fuse_handwriting_layer_into_lines(l1, hw, pg_no, top_printed_cutoff_y=cut_y)
                ann = annotate_spatial_page_ocr_layers(fused, top_printed_cutoff_y=cut_y)
                student_lines = [ln for ln in ann if ln["ocrLayer"] == "student_answer"]
                self.assertTrue(student_lines, f"Expected student_answer lines on real page_{pg_no}.jpg")
                self.assertTrue(
                    all((ln["y"] + ln["h"] * 0.5) > cut_y - 0.01 for ln in student_lines),
                    f"Real page_{pg_no}.jpg leaked top printed header into student_answer!",
                )


if __name__ == "__main__":
    unittest.main()
