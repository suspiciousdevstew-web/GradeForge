# GradeForge v5.5.8 regression test suite:
# Multi-page answer detection, unheaded continuation sheets, messy upload page ordering,
# Stage 0 main-question co-batching, cross-question hijacking prevention, and pre-AI answer reorganization.

from __future__ import annotations

import io
import json
import unittest
from pathlib import Path

from PIL import Image

import gradeforge
from gradeforge import __version__
from gradeforge.generative_ai import (
    _select_images_for_batch,
    reorganize_multipage_answers_before_grading,
)
from gradeforge.handwriting_ocr import (
    _group_ink_pages_by_main_question,
    transcribe_handwritten_pages_multimodal,
)
from gradeforge.precision import (
    clean_scanned_answer_for_display,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import map_student_answers_and_stems_by_question
from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem
from gradeforge.spatial_layout import (
    _infer_page_exam_signals,
    _order_image_spatial_pages_by_exam_sequence,
    crop_question_zone_images,
)


def _dummy_png(color: tuple[int, int, int] = (252, 252, 250), size: tuple[int, int] = (640, 900)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class V492MultiPageContinuationAndReorgTests(unittest.TestCase):
    def test_version_bumped_to_4_9_2(self) -> None:
        self.assertEqual(__version__, "5.5.8")
        self.assertEqual(gradeforge.__version__, "5.5.8")
        ui_html = "\n".join(p.read_text(encoding="utf-8") for p in sorted((Path(__file__).resolve().parent.parent / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
        self.assertIn("GradeForge v5.5.8", ui_html)

    def test_stage0_cobatches_multipage_question_after_odd_preceding_pages(self) -> None:
        """
        Reproduces Scanned Document 2.pdf active ink pages [P1, P2, P3, P4, P6, P8, P9, P10, P11, P12, P13, P14]:
        5 odd single-question pages precede 2-page Q6 (P8 + P9). Naive 2-page slicing split [P6, P8] and [P9, P10];
        _group_ink_pages_by_main_question MUST keep [P8, P9], [P11, P12], and [P13, P14] together!
        """
        ink_pages = [
            {"pageNumber": 1, "explicitMainQuestion": 1, "continuedQuestion": None},
            {"pageNumber": 2, "explicitMainQuestion": 2, "continuedQuestion": None},
            {"pageNumber": 3, "explicitMainQuestion": 3, "continuedQuestion": None},
            {"pageNumber": 4, "explicitMainQuestion": 4, "continuedQuestion": None},
            {"pageNumber": 6, "explicitMainQuestion": 5, "continuedQuestion": None},
            {"pageNumber": 8, "explicitMainQuestion": 6, "continuedQuestion": None},
            {"pageNumber": 9, "explicitMainQuestion": None, "continuedQuestion": 6},
            {"pageNumber": 10, "explicitMainQuestion": 7, "continuedQuestion": None},
            {"pageNumber": 11, "explicitMainQuestion": 8, "continuedQuestion": None},
            {"pageNumber": 12, "explicitMainQuestion": None, "continuedQuestion": 8},
            {"pageNumber": 13, "explicitMainQuestion": 9, "continuedQuestion": None},
            {"pageNumber": 14, "explicitMainQuestion": None, "continuedQuestion": 9},
        ]
        batches = _group_ink_pages_by_main_question(ink_pages, batch_size=2)
        batch_page_nums = [[p["pageNumber"] for p in b] for b in batches]
        self.assertIn([8, 9], batch_page_nums)
        self.assertIn([11, 12], batch_page_nums)
        self.assertIn([13, 14], batch_page_nums)

    def test_stage0_unheaded_continuation_page_inherits_main_hint_and_clears_page1_blank(self) -> None:
        rubric = [
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="M1 A1 dM1 A1: k = 10"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=1.0, criteria="B1: P(-2, 10)"),
            RubricItem(questionNumber="6(C)", maxQuestionMarks=2.0, criteria="M1 A1: -30 <= f(x) <= 0"),
            RubricItem(questionNumber="6(D)", maxQuestionMarks=3.0, criteria="M1 A1 A1: -36 <= g(x) <= 24"),
        ]
        pages_meta = [
            {
                "pageNumber": 8,
                "pngBytes": _dummy_png((250, 250, 245)),
                "hasHandwritingOverlay": True,
                "explicitMainQuestion": 6,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.62,
                "lines": [],
            },
            {
                "pageNumber": 9,
                "pngBytes": _dummy_png((245, 250, 250)),
                "hasHandwritingOverlay": True,
                "explicitMainQuestion": None,
                "continuedQuestion": None,  # completely unheaded overflow sheet
                "topPrintedCutoffY": 0.0,
                "lines": [],
            },
        ]

        seen_batch_sizes: list[int] = []

        def mock_vlm(prompt: str, **kwargs):
            seen_batch_sizes.append(len(kwargs.get("images") or []))
            return (
                json.dumps(
                    {
                        "segments": [
                            {"page": 8, "questionNumber": "6(a)", "isBlank": False, "transcription": "a) f'(x) = 10(5x^2+9x-2)/(4x+9)^(1/2), k=10"},
                            {"page": 8, "questionNumber": "6(b)", "isBlank": True, "transcription": ""},
                            {"page": 9, "questionNumber": "b)", "isBlank": False, "transcription": "b) 10(5x^2+9x-2)=0 => x=-2, P(-2, 10)"},
                            {"page": 9, "questionNumber": "c)", "isBlank": False, "transcription": "c) -30 <= f(x) <= 0"},
                            {"page": 9, "questionNumber": "d)", "isBlank": False, "transcription": "d) -36 <= g(x) <= 24"},
                        ]
                    }
                ),
                {"usage": {"inputTokens": 200, "outputTokens": 100}},
            )

        mapped, tel = transcribe_handwritten_pages_multimodal(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Mathematics",
            effort="medium",
            api_caller=mock_vlm,
            parse_json_fn=json.loads,
        )
        self.assertEqual(seen_batch_sizes, [2])
        self.assertEqual(set(mapped.keys()), {"6(A)", "6(B)", "6(C)", "6(D)"})
        self.assertEqual(tel["explicitlyBlankQuestions"], [])

    def test_explicit_page_blocks_cross_question_hijacking_and_shares_smudged_continuation(self) -> None:
        """
        1) On Page 12 ('Question 8 continued'), cursive 'b)' misread as 'D)' MUST stay in Question 8 (mapping to 8(B))
           and NEVER jump backwards to 6(D) even though Q6 is the only question in the paper with a part (d)!
        2) On Page 9 (unheaded continuation of Q6), cursive 'c)' and 'd)' misread as '(' inside 6(B)'s multi-line
           block MUST be shared forward via Case C onto trailing siblings 6(C) and 6(D)!
        """
        rubric = [
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="k = 10"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=1.0, criteria="P(-2, 10)"),
            RubricItem(questionNumber="6(C)", maxQuestionMarks=2.0, criteria="-30 <= f(x) <= 0"),
            RubricItem(questionNumber="6(D)", maxQuestionMarks=3.0, criteria="-36 <= g(x) <= 24"),
            RubricItem(questionNumber="8(A)", maxQuestionMarks=2.0, criteria="v = 12 - e^(t-10)"),
            RubricItem(questionNumber="8(B)", maxQuestionMarks=3.0, criteria="12T - e^(T-10) + e^(-10) = 100"),
            RubricItem(questionNumber="8(C)", maxQuestionMarks=2.0, criteria="T = 9.75"),
        ]
        student_script = "\n".join(
            [
                "--- PDF PAGE 8 OCR ---",
                "MP6 1 Item 6 EdexcelIALWMA13June2022 .Q6",
                "(a) Find f'(x) (4)",
                "(b) Find coordinates of P (1)",
                "(c) Find range of f (2)",
                "(d) Find range of g (3)",
                "a) f'(x) = 10(5x^2+9x-2)/(4x+9)^(1/2)",
                "therefore k = 10",
                "--- PDF PAGE 9 OCR ---",
                "A2 Mathematics Homework",
                "b) 10(5x^2+9x-2) = 0",
                "x = -2, y_P = 10",
                "therefore P(-2, 10)",
                "( f(x) <= 0 and f(0) = -30",
                "therefore -30 <= f(x) <= 0",
                "( 2 x (-30) + 24 = -36 and 2 x 0 + 24 = 24",
                "therefore -36 <= g(x) <= 24",
                "--- PDF PAGE 11 OCR ---",
                "MP8 1 Item 8 EdexcelIALWMA13June2022 .Q8",
                "a) v(0) = 12 - e^(-10) > 0",
                "--- PDF PAGE 12 OCR ---",
                "Question 8 continued",
                "D) integral (12 - e^(t-10)) dt = 100",
                "12T - e^(T-10) + e^(-10) = 100",
                "c) T_2 = 8.414, T = 9.749 -> 9.75",
            ]
        )
        mapped, _stems = map_student_answers_and_stems_by_question(student_script, rubric)
        for q_key in ("6(A)", "6(B)", "6(C)", "6(D)", "8(A)", "8(B)", "8(C)"):
            self.assertIn(q_key, mapped, f"Expected {q_key} to be mapped and non-empty")
        # Q8 sprinter equation must live in 8(B) and NEVER pollute 6(C) or 6(D)!
        self.assertIn("12T - e^(T-10)", mapped["8(B)"][0])
        self.assertNotIn("12T - e^(T-10)", mapped["6(C)"][0])
        self.assertNotIn("12T - e^(T-10)", mapped["6(D)"][0])
        # Page 9's range working must be visible to 6(C) and 6(D)!
        self.assertIn("-30 <= f(x) <= 0", mapped["6(C)"][0])
        self.assertIn("-36 <= g(x) <= 24", mapped["6(D)"][0])

    def test_messy_upload_page_fraction_and_unnumbered_continuation_ordering(self) -> None:
        # 1. Footer fraction '8 / 14' and '9 / 14' detection (ignoring score lines like '4 / 4 marks')
        p9_lines = [
            {"page": 1, "text": "A2 Mathematics Homework", "x": 0.2, "y": 0.08, "w": 0.5, "h": 0.02},
            {"page": 1, "text": "b) 10(5x^2+9x-2) = 0", "x": 0.1, "y": 0.22, "w": 0.4, "h": 0.03},
            {"page": 1, "text": "4 / 4 marks", "x": 0.7, "y": 0.83, "w": 0.2, "h": 0.02},
            {"page": 1, "text": "20250095 Chance | 9 / 14", "x": 0.1, "y": 0.88, "w": 0.8, "h": 0.02},
        ]
        p_num, main_q, is_cov = _infer_page_exam_signals(p9_lines)
        self.assertEqual(p_num, 9)
        self.assertIsNone(main_q)
        self.assertFalse(is_cov)

        # 2. Messy upload order with footer page fractions: [P10 (Q7), P9 (unheaded Q6 cont), P1 (Q1), P8 (Q6 p1)]
        messy_fraction_pages = [
            {"pageNumber": 1, "fileName": "img_d.jpg", "lines": [{"page": 1, "text": "10 / 14", "x": 0.8, "y": 0.89, "w": 0.1, "h": 0.02}], "explicitMainQuestion": 7},
            {"pageNumber": 2, "fileName": "img_c.jpg", "lines": p9_lines, "explicitMainQuestion": None},
            {"pageNumber": 3, "fileName": "img_a.jpg", "lines": [{"page": 3, "text": "1 / 14", "x": 0.8, "y": 0.89, "w": 0.1, "h": 0.02}], "explicitMainQuestion": 1},
            {"pageNumber": 4, "fileName": "img_b.jpg", "lines": [{"page": 4, "text": "8 / 14", "x": 0.8, "y": 0.89, "w": 0.1, "h": 0.02}], "explicitMainQuestion": 6},
        ]
        ordered = _order_image_spatial_pages_by_exam_sequence(messy_fraction_pages)
        self.assertEqual([p["fileName"] for p in ordered], ["img_a.jpg", "img_b.jpg", "img_c.jpg", "img_d.jpg"])

        # 3. Unnumbered plain notebook continuation photo stays attached right after its parent Q6 photo
        messy_unnumbered_pages = [
            {"pageNumber": 1, "fileName": "q7.jpg", "lines": [{"page": 1, "text": "Question 7", "x": 0.1, "y": 0.12, "w": 0.2, "h": 0.02}], "explicitMainQuestion": 7},
            {"pageNumber": 2, "fileName": "q6_p1.jpg", "lines": [{"page": 2, "text": "Question 6", "x": 0.1, "y": 0.12, "w": 0.2, "h": 0.02}], "explicitMainQuestion": 6},
            {"pageNumber": 3, "fileName": "q6_p2_cont.jpg", "lines": [{"page": 3, "text": "b) P(-2, 10)", "x": 0.1, "y": 0.18, "w": 0.3, "h": 0.02}], "explicitMainQuestion": None},
            {"pageNumber": 4, "fileName": "q1.jpg", "lines": [{"page": 4, "text": "Question 1", "x": 0.1, "y": 0.12, "w": 0.2, "h": 0.02}], "explicitMainQuestion": 1},
        ]
        ordered_unnum = _order_image_spatial_pages_by_exam_sequence(messy_unnumbered_pages)
        self.assertEqual([p["fileName"] for p in ordered_unnum], ["q1.jpg", "q6_p1.jpg", "q6_p2_cont.jpg", "q7.jpg"])

    def test_pre_ai_reorganizer_stitches_continuation_and_deduplicates_top_grouped_crops(self) -> None:
        rubric = [
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="k = 10"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=1.0, criteria="P(-2, 10)"),
            RubricItem(questionNumber="6(C)", maxQuestionMarks=2.0, criteria="-30 <= f(x) <= 0"),
            RubricItem(questionNumber="6(D)", maxQuestionMarks=3.0, criteria="-36 <= g(x) <= 24"),
        ]
        p8_png = _dummy_png((250, 240, 240))
        p9_png = _dummy_png((240, 250, 240))
        pages_meta = [
            {
                "pageNumber": 8,
                "globalIndex": 8,
                "pngBytes": p8_png,
                "explicitMainQuestion": 6,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.62,
                "lines": [
                    {"page": 8, "text": "(a) Find f'(x) (4)", "x": 0.1, "y": 0.20, "w": 0.7, "h": 0.03, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 8, "text": "(b) Find P (1)", "x": 0.1, "y": 0.32, "w": 0.7, "h": 0.03, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 8, "text": "(c) Find range of f (2)", "x": 0.1, "y": 0.44, "w": 0.7, "h": 0.03, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 8, "text": "(d) Find range of g (3)", "x": 0.1, "y": 0.56, "w": 0.7, "h": 0.03, "ocrLayer": "printed_question", "isPrintedQuestion": True},
                    {"page": 8, "text": "a) k = 10", "x": 0.1, "y": 0.70, "w": 0.3, "h": 0.03, "ocrLayer": "student_answer", "isPrintedQuestion": False},
                ],
            },
            {
                "pageNumber": 9,
                "globalIndex": 9,
                "pngBytes": p9_png,
                "explicitMainQuestion": None,
                "continuedQuestion": 6,
                "topPrintedCutoffY": 0.0,
                "lines": [
                    {"page": 9, "text": "b) P(-2, 10)", "x": 0.1, "y": 0.18, "w": 0.3, "h": 0.03, "ocrLayer": "student_answer", "isPrintedQuestion": False},
                    {"page": 9, "text": "c) -30 <= f(x) <= 0", "x": 0.1, "y": 0.36, "w": 0.35, "h": 0.03, "ocrLayer": "student_answer", "isPrintedQuestion": False},
                    {"page": 9, "text": "d) -36 <= g(x) <= 24", "x": 0.1, "y": 0.54, "w": 0.35, "h": 0.03, "ocrLayer": "student_answer", "isPrintedQuestion": False},
                ],
            },
        ]

        # Simulate worst-case partial pre-mapping where only 6(A) was mapped and 6(B..D) were prematurely flagged blank on P8
        partial_mapped = {"6(A)": ("a) k = 10", "multimodal-handwriting-ocr")}
        reorg_mapped, routed_pages, filtered_blanks, tel = reorganize_multipage_answers_before_grading(
            rubric=rubric,
            mapped_answers=partial_mapped,
            pages_meta=pages_meta,
            routed_pages_by_q={"6(A)": [8]},
            explicit_blanks=["6(B)", "6(C)", "6(D)"],
        )
        self.assertIsNotNone(reorg_mapped)
        assert reorg_mapped is not None
        self.assertEqual(list(reorg_mapped.keys()), ["6(A)", "6(B)", "6(C)", "6(D)"])
        self.assertEqual(filtered_blanks, [])
        for q_id in ("6(A)", "6(B)", "6(C)", "6(D)"):
            self.assertEqual(routed_pages[q_id], [8, 9])
        self.assertIn("P(-2, 10)", reorg_mapped["6(B)"][0])
        self.assertIn("-36 <= g(x) <= 24", reorg_mapped["6(D)"][0])
        # UI display cleaner strips internal reorganization headers
        disp = clean_scanned_answer_for_display(reorg_mapped["6(D)"][0])
        self.assertNotIn("Reorganized Multi-Page Question", disp)
        self.assertIn("-36 <= g(x) <= 24", disp)

        # Zone crop deduplication: 4 shared top-grouped sub-questions on tall Page 8 (upper + lower split crops) + continuation Page 9 -> 3 images!
        zone_crops = crop_question_zone_images(pages_meta, rubric)
        batch_ctxs = [
            {"questionNumber": r.questionNumber, "mainQuestionGroup": "6", "rubricItem": r, "deterministicSignals": {}}
            for r in rubric
        ]
        imgs, img_pages = _select_images_for_batch(
            batch=batch_ctxs,
            raw_student_text="",
            pages_meta=pages_meta,
            call_index=1,
            total_batches=1,
            routed_pages_by_q=routed_pages,
            zone_crops_by_q=zone_crops,
        )
        self.assertEqual(img_pages, [8, 9])
        self.assertEqual(len(imgs), 3)

    def test_pass1_visual_salvage_allowed_on_active_continuation_question(self) -> None:
        item = RubricItem(
            questionNumber="6(B)",
            maxQuestionMarks=1.0,
            criteria="B1: P(-2, 10)",
            atomicPoints=[
                AtomicMarkPoint(pointId="B1", markCode="B1", markType="B", requirement="P(-2, 10)", maxMarks=1.0)
            ],
        )
        ctx = {
            "rubricItem": item,
            "questionNumber": "6(B)",
            "maxQuestionMarks": 1.0,
            "studentAnswerEvidence": "",
            "hasMultimodalPageImage": True,
            "explicitlyBlankQuestion": True,
            "hasActiveContinuationPage": True,
        }
        row, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "6(B)",
                "marks": 1.0,
                "studentTranscription": "b) x = -2, y = 10 => P(-2, 10)",
                "pointLedger": [
                    {
                        "pointId": "B1",
                        "markCode": "B1",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "status": "awarded",
                        "verbatimQuote": "P(-2, 10)",
                    }
                ],
            },
            context=ctx,
            full_student_text="",
            precision=PrecisionOptions(),
        )
        self.assertEqual(row.marks, 1.0)
        self.assertIn("P(-2, 10)", row.scannedAnswer)

    def test_unnumbered_homework_packet_prevents_q3_q4_q6_q7_cross_question_mixing(self) -> None:
        """
        Regression test for Scanned Document 2.pdf (A2 Mathematics Homework):
        - Page 3 right-margin mark bracket '[4]' and math lines '3x^2+k' / '3k = 27' must NEVER trigger false explicitMainQuestion=4 or 3.
        - Unnumbered Page 4 ('Figure 1 ... N = ab^t', '(a) [2]', '(b) [3]', '(c) [2]') must infer Q4, never carry 'Question 3 continued',
          and never absorb Q6(D) or Q7 lines during multipage reorganization.
        - Page 9 ('d) -9/4 <= x <= 0 ... -36 <= g(x) <= 24') must bind to Q6(D) and NEVER receive a fallback Q3(B) spatial overlay box.
        """
        from gradeforge.schemas import BreakdownItem, MarkingResult
        from gradeforge.spatial_alignment import align_breakdown_to_spatial_pages
        from gradeforge.spatial_page_signals import (
            infer_unnumbered_page_main_questions,
            page_starts_new_unnumbered_question,
        )

        rubric = [
            RubricItem(questionNumber="3(A)", maxQuestionMarks=3.0, criteria="u = 3x^2 + k, integral 9x/(3x^2+k) dx = 3/2 ln|3x^2+k|"),
            RubricItem(questionNumber="3(B)", maxQuestionMarks=4.0, criteria="(75+k)/(12+k) = 4 => k = 9"),
            RubricItem(questionNumber="4(A)", maxQuestionMarks=2.0, criteria="log10 N = 0.154t + 3.08, linear relationship Figure 1 N = ab^t"),
            RubricItem(questionNumber="4(B)", maxQuestionMarks=3.0, criteria="a = 10^3.08 = 1200, log10 b = 0.154 => b = 1.43"),
            RubricItem(questionNumber="4(C)", maxQuestionMarks=2.0, criteria="N = 500000 => T = 17.0 years"),
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="f(x) = 5(x^2-2)(4x+9)^(1/2), f'(x) = 10(5x^2+9x-2)/(4x+9)^(1/2)"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=1.0, criteria="stationary point P(-2, 10)"),
            RubricItem(questionNumber="6(C)", maxQuestionMarks=2.0, criteria="-30 <= f(x) <= 0"),
            RubricItem(questionNumber="6(D)", maxQuestionMarks=3.0, criteria="g(x) = 2f(x-4) + 24 => -36 <= g(x) <= 24"),
            RubricItem(questionNumber="7(A)", maxQuestionMarks=4.0, criteria="sec 2A + tan 2A = (cos A + sin A)/(cos A - sin A)"),
        ]

        # 1. Right-margin '[4]' and math '3k = 27' on Page 3 must NOT create a false explicitMainQuestion=4
        p3_lines = [
            {"page": 3, "text": "find the value of k", "x": 0.12, "y": 0.08, "w": 0.25, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
            {"page": 3, "text": "[4]", "x": 0.86, "y": 0.11, "w": 0.04, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
            {"page": 3, "text": "a) u = 3x^2 + k => 3/2 ln|3x^2 + k|", "x": 0.12, "y": 0.22, "w": 0.45, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
            {"page": 3, "text": "3k = 27 => k = 9", "x": 0.54, "y": 0.62, "w": 0.25, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
            {"page": 3, "text": "3 / 14", "x": 0.86, "y": 0.90, "w": 0.06, "h": 0.02, "isPrintedQuestion": False, "ocrLayer": "margin_boilerplate"},
        ]
        p3_num, p3_main_q, p3_cov = _infer_page_exam_signals(p3_lines)
        self.assertEqual(p3_num, 3)
        self.assertIsNone(p3_main_q)
        self.assertFalse(p3_cov)

        # 2. Construct multi-page unnumbered packet: P3 (Q3), P4 (unnumbered Q4), P8 (unnumbered Q6), P9 (unheaded Q6 cont), P10 (unnumbered Q7)
        pages_meta = [
            {
                "pageNumber": 3,
                "globalIndex": 3,
                "fileName": "Scanned Document 2.pdf",
                "sourcePage": 3,
                "explicitMainQuestion": 3,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.14,
                "lines": p3_lines,
            },
            {
                "pageNumber": 4,
                "globalIndex": 4,
                "fileName": "Scanned Document 2.pdf",
                "sourcePage": 4,
                "explicitMainQuestion": None,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.48,
                "lines": [
                    {"page": 4, "text": "Figure 1", "x": 0.12, "y": 0.14, "w": 0.12, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 4, "text": "The number of subscribers N is modelled by N = ab^t", "x": 0.12, "y": 0.18, "w": 0.68, "h": 0.03, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 4, "text": "(a) Find an equation for this line. [2]", "x": 0.12, "y": 0.30, "w": 0.65, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 4, "text": "(b) Find the value of a and the value of b [3]", "x": 0.12, "y": 0.35, "w": 0.65, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 4, "text": "(c) When t = T the number of subscribers is 500 000 [2]", "x": 0.12, "y": 0.40, "w": 0.68, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 4, "text": "a) log10 N = 77/500 t + 3.08", "x": 0.12, "y": 0.54, "w": 0.48, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                    {"page": 4, "text": "b) a = 10^3.08 = 1200, b = 10^0.154 = 1.43", "x": 0.12, "y": 0.64, "w": 0.55, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                    {"page": 4, "text": "c) t = 17.0, 17 years", "x": 0.12, "y": 0.76, "w": 0.42, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                ],
            },
            {
                "pageNumber": 8,
                "globalIndex": 8,
                "fileName": "Scanned Document 2.pdf",
                "sourcePage": 8,
                "explicitMainQuestion": None,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.52,
                "lines": [
                    {"page": 8, "text": "f(x) = 5(x^2 - 2)(4x + 9)^(1/2), x >= -9/4", "x": 0.12, "y": 0.16, "w": 0.62, "h": 0.03, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 8, "text": "(a) Show that f'(x) = k(5x^2 + 9x - 2)/(4x + 9)^(1/2) [4]", "x": 0.12, "y": 0.28, "w": 0.72, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 8, "text": "(b) Find the coordinates of the stationary point P [1]", "x": 0.12, "y": 0.34, "w": 0.70, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 8, "text": "(c) Find the range of f [2]", "x": 0.12, "y": 0.40, "w": 0.50, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 8, "text": "(d) g(x) = 2f(x - 4) + 24, find the range of g [3]", "x": 0.12, "y": 0.46, "w": 0.66, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 8, "text": "a) f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^(1/2)", "x": 0.12, "y": 0.62, "w": 0.58, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                ],
            },
            {
                "pageNumber": 9,
                "globalIndex": 9,
                "fileName": "Scanned Document 2.pdf",
                "sourcePage": 9,
                "explicitMainQuestion": None,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.0,
                "lines": [
                    {"page": 9, "text": "b) 10(5x^2 + 9x - 2) = 0 => P(-2, 10)", "x": 0.12, "y": 0.16, "w": 0.52, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                    {"page": 9, "text": "c) -30 <= f(x) <= 0", "x": 0.12, "y": 0.34, "w": 0.40, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                    {"page": 9, "text": "d) -9/4 <= x <= 0, -36 <= g(x) <= 24", "x": 0.12, "y": 0.54, "w": 0.54, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                ],
            },
            {
                "pageNumber": 10,
                "globalIndex": 10,
                "fileName": "Scanned Document 2.pdf",
                "sourcePage": 10,
                "explicitMainQuestion": None,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.34,
                "lines": [
                    {"page": 10, "text": "(a) Prove that sec 2A + tan 2A = (cos A + sin A)/(cos A - sin A) [4]", "x": 0.12, "y": 0.18, "w": 0.74, "h": 0.03, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"page": 10, "text": "a) LHS = 1/cos 2A + sin 2A/cos 2A = (cos A + sin A)/(cos A - sin A)", "x": 0.12, "y": 0.44, "w": 0.68, "h": 0.03, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                ],
            },
        ]

        self.assertTrue(page_starts_new_unnumbered_question(pages_meta[1]))  # Page 4 starts Q4
        self.assertTrue(page_starts_new_unnumbered_question(pages_meta[2]))  # Page 8 starts Q6
        self.assertFalse(page_starts_new_unnumbered_question(pages_meta[3]))  # Page 9 continues Q6
        self.assertTrue(page_starts_new_unnumbered_question(pages_meta[4]))  # Page 10 starts Q7

        inferred = infer_unnumbered_page_main_questions(pages_meta, rubric)
        self.assertEqual(inferred.get(4), 4)
        self.assertEqual(inferred.get(8), 6)
        self.assertEqual(inferred.get(9), 6)
        self.assertEqual(inferred.get(10), 7)
        self.assertEqual(pages_meta[3].get("inferredContinuationQuestion"), 6)

        # 3. Multipage reorganizer must stitch P8+P9 for Q6, and NEVER leak Q6(D) or Q7 into Q4(B)!
        seed_mapped = {
            "3(A)": ("a) u = 3x^2 + k => 3/2 ln|3x^2 + k|", "vision"),
            "4(A)": ("a) log10 N = 77/500 t + 3.08", "vision"),
            "4(B)": ("b) a = 10^3.08 = 1200, b = 10^0.154 = 1.43", "vision"),
            "4(C)": ("c) t = 17.0, 17 years", "vision"),
            "6(A)": ("a) f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^(1/2)", "vision"),
            "7(A)": ("a) LHS = 1/cos 2A + sin 2A/cos 2A", "vision"),
        }
        reorg_mapped, routed_pages, _, _ = reorganize_multipage_answers_before_grading(
            rubric=rubric,
            mapped_answers=seed_mapped,
            pages_meta=pages_meta,
            routed_pages_by_q={"4(B)": [4], "6(A)": [8]},
            explicit_blanks=[],
        )
        assert reorg_mapped is not None
        self.assertIn("1200", reorg_mapped["4(B)"][0])
        self.assertNotIn("g(x)", reorg_mapped["4(B)"][0])
        self.assertNotIn("sec 2A", reorg_mapped["4(B)"][0])
        self.assertIn("-36 <= g(x) <= 24", reorg_mapped["6(D)"][0])
        self.assertEqual(routed_pages.get("6(D)"), [8, 9])

        # 4. Spatial alignment must place Q6(D) on Page 9 and NEVER draw a fallback Q3(B) box on Page 9!
        bd = [
            BreakdownItem(questionNumber="3(A)", marks=3.0, maxQuestionMarks=3.0, scannedAnswer=reorg_mapped["3(A)"][0], reasoning="ok"),
            BreakdownItem(questionNumber="3(B)", marks=0.0, maxQuestionMarks=4.0, scannedAnswer="", reasoning="No separate b) label"),
            BreakdownItem(questionNumber="4(B)", marks=3.0, maxQuestionMarks=3.0, scannedAnswer=reorg_mapped["4(B)"][0], reasoning="ok"),
            BreakdownItem(questionNumber="6(D)", marks=3.0, maxQuestionMarks=3.0, scannedAnswer=reorg_mapped["6(D)"][0], reasoning="ok"),
        ]
        res_obj = MarkingResult(
            totalAwarded=9.0,
            maxMarks=13.0,
            breakdown=bd,
            rubric=rubric,
            overallFeedback="ok",
            engine="test",
        )
        align_breakdown_to_spatial_pages(res_obj, pages_meta)
        rows_by_q = {r.questionNumber: r for r in res_obj.breakdown}
        self.assertTrue(rows_by_q["6(D)"].questionRegions)
        self.assertEqual(rows_by_q["6(D)"].questionRegions[0].page, 9)
        self.assertEqual(rows_by_q["4(B)"].questionRegions[0].page, 4)
        self.assertNotEqual(rows_by_q["3(B)"].anchorPage, 9)
        for reg in rows_by_q["3(B)"].questionRegions:
            self.assertNotEqual(reg.page, 9, "Q3(B) must NEVER hijack Page 9 (Q6 continuation)!")


if __name__ == "__main__":
    unittest.main()
