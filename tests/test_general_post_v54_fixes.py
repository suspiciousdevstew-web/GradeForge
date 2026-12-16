from __future__ import annotations

import unittest

from gradeforge.extraction_pdf_math import normalize_mathtype_inequality_glyphs
from gradeforge.gen_reorg_and_batches import _select_images_for_batch
from gradeforge.precision import finalize_question_breakdown_item
from gradeforge.precision_rubric import enrich_rubric_for_precision
from gradeforge.rubric import parse_rubric
from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem
from gradeforge.spatial_pages import annotate_spatial_page_ocr_layers


class GeneralPostV54FixesTests(unittest.TestCase):
    def test_mathtype_inequality_glyphs_normalized_without_corrupting_ellipses_or_leaders(self) -> None:
        self.assertEqual(normalize_mathtype_inequality_glyphs("−1 „ x < 6"), "−1 ≤ x < 6")
        self.assertEqual(normalize_mathtype_inequality_glyphs(r"y „ \frac{27}{2}"), r"y ≤ \frac{27}{2}")
        self.assertEqual(
            normalize_mathtype_inequality_glyphs(r"x „ \frac{15}{4} or x … \frac{25}{4}"),
            r"x ≤ \frac{15}{4} or x ≥ \frac{25}{4}",
        )
        # Vertically broken standalone inequality line
        self.assertEqual(normalize_mathtype_inequality_glyphs("−1\n„\nx\n<\n6"), "−1 ≤ x\n<\n6")

        # Ellipses, equations with ellipsis placeholders, prose, and dotted leaders remain unchanged
        self.assertEqual(normalize_mathtype_inequality_glyphs("leading to x = …"), "leading to x = …")
        self.assertEqual(normalize_mathtype_inequality_glyphs("(-0.175...)"), "(-0.175...)")
        self.assertEqual(normalize_mathtype_inequality_glyphs("…only the 8 is required"), "…only the 8 is required")
        self.assertEqual(normalize_mathtype_inequality_glyphs("………………."), "……………….")

    def test_multicode_wrapped_cells_diagram_rows_and_per_code_examiner_notes(self) -> None:
        ms_text = (
            "1(a) | 3x + 2 = 14 => x = 4 | M1, A1 ; ft | 2\n"
            "Notes:\n"
            "M1: Attempts linear rearrangement\n"
            "A1*: Shows 3x = 12 with at least one intermediate step\n"
            "\n"
            "2(a) | | M1 ; A1 ; A1 ; A1ft | 4\n"
            "\n"
            "3(b) | y - 6 = -5/16(x - 2) => 16y - 96 = -5x + 10 => 16y + 5x = 106 * | M1, A1* | 2\n"
            "Notes:\n"
            "M1: Uses negative reciprocal gradient at (2, 6)\n"
            "A1*: y − 6 = −5/16 (x − 2) o.e with at least one correct intermediate line leading to 16y + 5x = 106\n"
        )
        items = enrich_rubric_for_precision(parse_rubric(ms_text, 8.0))
        by_q = {it.questionNumber: it for it in items}

        self.assertIn("1(A)", by_q)
        codes_1a = [pt.markCode for pt in by_q["1(A)"].atomicPoints]
        self.assertEqual(codes_1a, ["M1", "A1FT"])
        self.assertEqual(sum(pt.maxMarks for pt in by_q["1(A)"].atomicPoints), 2.0)

        self.assertIn("2(A)", by_q)
        codes_2a = [pt.markCode for pt in by_q["2(A)"].atomicPoints]
        self.assertEqual(codes_2a, ["M1", "A1", "A1", "A1FT"])
        self.assertEqual(len(by_q["2(A)"].atomicPoints), 4)
        self.assertEqual(sum(pt.maxMarks for pt in by_q["2(A)"].atomicPoints), 4.0)

        self.assertIn("3(B)", by_q)
        a1_star = next(pt for pt in by_q["3(B)"].atomicPoints if "*" in pt.markCode)
        self.assertIn("at least one correct intermediate line leading to 16y + 5x = 106", a1_star.examinerNote)

    def test_select_images_for_batch_emits_tall_split_lower_crop_before_continuation_pages(self) -> None:
        upper_p8 = b"\x89PNG\r\n\x1a\n" + b"UPPER_P8_" * 80
        lower_p8 = b"\x89PNG\r\n\x1a\n" + b"LOWER_P8_" * 80
        cont_p9 = b"\x89PNG\r\n\x1a\n" + b"CONT__P9_" * 80

        r_a = RubricItem(questionNumber="8(A)", maxQuestionMarks=1.0, criteria="B1: 52 b.p.m")
        r_b = RubricItem(questionNumber="8(B)", maxQuestionMarks=1.0, criteria="B1: 32 b.p.m")
        batch = [
            {"questionNumber": "8(A)", "mainQuestionGroup": "8", "rubricItem": r_a, "deterministicSignals": {}},
            {"questionNumber": "8(B)", "mainQuestionGroup": "8", "rubricItem": r_b, "deterministicSignals": {}},
        ]
        zone_crops = {
            "8a": {
                "page": 8,
                "isSharedTopGroupedWorkspace": True,
                "isTallSplitCrop": True,
                "cropPngBytes": upper_p8,
                "continuationCropPngBytes": lower_p8,
                "continuationPageNumbers": [9],
                "continuationPagesPngBytes": [cont_p9],
            },
            "8b": {
                "page": 8,
                "isSharedTopGroupedWorkspace": True,
                "isTallSplitCrop": True,
                "cropPngBytes": upper_p8,
                "continuationCropPngBytes": lower_p8,
                "continuationPageNumbers": [9],
                "continuationPagesPngBytes": [cont_p9],
            },
        }
        imgs, img_pages = _select_images_for_batch(
            batch=batch,
            raw_student_text="",
            pages_meta=[
                {"pageNumber": 8, "globalIndex": 8, "pngBytes": upper_p8, "explicitMainQuestion": 8},
                {"pageNumber": 9, "globalIndex": 9, "pngBytes": cont_p9, "continuedQuestion": 8},
            ],
            call_index=1,
            total_batches=1,
            routed_pages_by_q={"8(A)": [8], "8(B)": [8, 9]},
            zone_crops_by_q=zone_crops,
            enable_high_dpi_roi=False,
        )
        self.assertEqual(img_pages, [8, 9])
        self.assertEqual(imgs, [upper_p8, lower_p8, cont_p9])

    def test_footer_barcode_filter_preserves_math_equations_while_dropping_edexcel_barcodes(self) -> None:
        lines = [
            {"text": "164+8x106.", "x": 0.14, "y": 0.945, "w": 0.28, "h": 0.022},
            {"text": "16y+5x=106", "x": 0.14, "y": 0.920, "w": 0.30, "h": 0.022},
            {"text": "*P75705A02532*", "x": 0.32, "y": 0.955, "w": 0.36, "h": 0.025},
        ]
        annotated = annotate_spatial_page_ocr_layers(lines, top_printed_cutoff_y=0.35)
        by_txt = {ln["text"]: ln["ocrLayer"] for ln in annotated}
        self.assertEqual(by_txt["164+8x106."], "student_answer")
        self.assertEqual(by_txt["16y+5x=106"], "student_answer")
        self.assertEqual(by_txt["*P75705A02532*"], "margin_boilerplate")

    def test_pure_inequality_and_coordinate_tuple_post_gates(self) -> None:
        prec = PrecisionOptions(strictness="strict_exam_board")

        # 1a. Pure relational inequality B1: -1 <= x < 6 revokes 1 <= x <= 6 and x < 6
        r_dom = RubricItem(
            questionNumber="6(B)",
            maxQuestionMarks=1.0,
            criteria="B1: −1 ≤ x < 6",
            questionStem="Find f^-1(x) and state its domain.",
            markCodes=["B1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="B1", markCode="B1", markType="B", requirement="−1 ≤ x < 6", maxMarks=1.0)
            ],
        )
        for bad_q in ("1 <= x <= 6", "Domain of f^-1: 1 <= x <= 6", "x < 6"):
            ctx_dom = {
                "subject": "Mathematics",
                "rubricItem": r_dom,
                "questionNumber": "6(B)",
                "studentAnswerEvidence": bad_q,
                "answerSource": "question-heading",
                "hasMultimodalPageImage": True,
                "explicitlyBlankQuestion": False,
                "crossedOutSnippets": [],
                "deterministicSignals": {},
                "retrievedRules": [],
            }
            raw_dom = {
                "questionNumber": "6(B)",
                "marks": 1.0,
                "confidence": 0.85,
                "studentTranscription": bad_q,
                "pointLedger": [
                    {"pointId": "B1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": bad_q, "rationale": "Interval"}
                ],
            }
            res_dom, _ = finalize_question_breakdown_item(raw_row=raw_dom, context=ctx_dom, full_student_text=bad_q, precision=prec)
            self.assertEqual(res_dom.marks, 0.0, f"Expected 0 marks for bad inequality {bad_q!r}")

        # 1b. Function-notation range alias ('g(x) <= 27/2' against 'y <= 27/2') MUST NOT be revoked
        r_rng = RubricItem(
            questionNumber="7(C)",
            maxQuestionMarks=1.0,
            criteria=r"A1: y ≤ \frac{27}{2}",
            questionStem="Find the range of g.",
            markCodes=["A1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="A1", markCode="A1", markType="A", requirement=r"y ≤ \frac{27}{2}", maxMarks=1.0)
            ],
        )
        res_rng, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "7(C)",
                "marks": 1.0,
                "confidence": 0.9,
                "studentTranscription": "g(x) <= 27/2",
                "pointLedger": [
                    {"pointId": "A1", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "g(x) <= 27/2", "rationale": "Correct range"}
                ],
            },
            context={
                "subject": "Mathematics",
                "rubricItem": r_rng,
                "questionNumber": "7(C)",
                "studentAnswerEvidence": "g(x) <= 27/2",
                "answerSource": "question-heading",
                "hasMultimodalPageImage": True,
                "explicitlyBlankQuestion": False,
                "crossedOutSnippets": [],
                "deterministicSignals": {},
                "retrievedRules": [],
            },
            full_student_text="g(x) <= 27/2",
            precision=prec,
        )
        self.assertEqual(res_rng.marks, 1.0)

        # 2. Pure coordinate tuple A1: 'Accurate result for: (2, 7)' revokes '(2, -13/2)' and keeps '(2, 7)'
        r_tup = RubricItem(
            questionNumber="7(D)",
            maxQuestionMarks=1.0,
            criteria="A1: (2, 7)",
            questionStem="Find the coordinates of P.",
            markCodes=["A1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="A1", markCode="A1", markType="A", requirement="Accurate result for: (2, 7 )", maxMarks=1.0)
            ],
        )
        for coord_str, expected_m in (("(2, -13/2)", 0.0), ("(2, 7)", 1.0)):
            res_tup, _ = finalize_question_breakdown_item(
                raw_row={
                    "questionNumber": "7(D)",
                    "marks": 1.0,
                    "confidence": 0.9,
                    "studentTranscription": coord_str,
                    "pointLedger": [
                        {"pointId": "A1", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": coord_str, "rationale": "Coords"}
                    ],
                },
                context={
                    "subject": "Mathematics",
                    "rubricItem": r_tup,
                    "questionNumber": "7(D)",
                    "studentAnswerEvidence": coord_str,
                    "answerSource": "question-heading",
                    "hasMultimodalPageImage": True,
                    "explicitlyBlankQuestion": False,
                    "crossedOutSnippets": [],
                    "deterministicSignals": {},
                    "retrievedRules": [],
                },
                full_student_text=coord_str,
                precision=prec,
            )
            self.assertEqual(res_tup.marks, expected_m)

    def test_reciprocal_trig_calculator_jump_and_a1_star_intermediate_line_gates(self) -> None:
        prec = PrecisionOptions(strictness="strict_exam_board")

        # Guard 4: Reciprocal-trig calculator jump under 'Show all stages'
        r_q1 = RubricItem(
            questionNumber="1",
            maxQuestionMarks=5.0,
            criteria="M1: 3(sec^2θ-1)+7secθ-3=0 ; A1: 3sec^2θ+7secθ-6=0 ; DM1: (3secθ-2)(secθ+3)=0=>secθ=...=>cosθ= ; A1: 109.5° ; A1: 250.5°",
            questionStem="Solve for 0 <= θ < 360°, 3tan^2 θ + 7sec θ - 3 = 0. Solutions based entirely on calculator technology are not acceptable. You must show all stages of your working.",
            markCodes=["M1", "A1", "DM1", "A1", "A1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="M1", markCode="M1", markType="M", requirement="3tan^2θ+7secθ-3=0 => 3(sec^2θ-1)+7secθ-3=0", maxMarks=1.0),
                AtomicMarkPoint(pointId="A1", markCode="A1", markType="A", requirement="3sec^2θ+7secθ-6=0", maxMarks=1.0),
                AtomicMarkPoint(pointId="DM1", markCode="DM1", markType="M", requirement="(3secθ−2)(secθ+3)=0=>secθ=...=>cosθ=", maxMarks=1.0),
                AtomicMarkPoint(pointId="P4", markCode="A1", markType="A", requirement="109.5°", maxMarks=1.0),
                AtomicMarkPoint(pointId="P5", markCode="A1", markType="A", requirement="250.5°", maxMarks=1.0),
            ],
        )
        tx_jump = "3(sec^2θ - 1) + 7secθ - 3 = 0\n3sec^2θ + 7secθ - 6 = 0\nsecθ = 2/3, -3\nθ = 109.5°, 250.5°"
        raw_jump = {
            "questionNumber": "1",
            "marks": 5.0,
            "confidence": 0.9,
            "studentTranscription": tx_jump,
            "pointLedger": [
                {"pointId": "M1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3(sec^2θ - 1) + 7secθ - 3 = 0"},
                {"pointId": "A1", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3sec^2θ + 7secθ - 6 = 0"},
                {"pointId": "DM1", "markCode": "DM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "secθ = 2/3, -3"},
                {"pointId": "P4", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "θ = 109.5°"},
                {"pointId": "P5", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "250.5°"},
            ],
        }
        res_jump, _ = finalize_question_breakdown_item(
            raw_row=raw_jump,
            context={
                "subject": "Mathematics",
                "rubricItem": r_q1,
                "questionNumber": "1",
                "studentAnswerEvidence": tx_jump,
                "answerSource": "question-heading",
                "hasMultimodalPageImage": True,
                "explicitlyBlankQuestion": False,
                "crossedOutSnippets": [],
                "deterministicSignals": {},
                "retrievedRules": [],
            },
            full_student_text=tx_jump,
            precision=prec,
        )
        # DM1 revoked -> cascades P4 (A0) and P5 (A0) -> 2/5
        self.assertEqual(res_jump.marks, 2.0)

        tx_ok = "3(sec^2θ - 1) + 7secθ - 3 = 0\n3sec^2θ + 7secθ - 6 = 0\nsecθ = 2/3, -3\ncosθ = -1/3\nθ = 109.5°, 250.5°"
        raw_ok = {
            **raw_jump,
            "studentTranscription": tx_ok,
            "pointLedger": [
                raw_jump["pointLedger"][0],
                raw_jump["pointLedger"][1],
                {"pointId": "DM1", "markCode": "DM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "secθ = -3 => cosθ = -1/3"},
                raw_jump["pointLedger"][3],
                raw_jump["pointLedger"][4],
            ],
        }
        res_ok, _ = finalize_question_breakdown_item(
            raw_row=raw_ok,
            context={
                "subject": "Mathematics",
                "rubricItem": r_q1,
                "questionNumber": "1",
                "studentAnswerEvidence": tx_ok,
                "answerSource": "question-heading",
                "hasMultimodalPageImage": True,
                "explicitlyBlankQuestion": False,
                "crossedOutSnippets": [],
                "deterministicSignals": {},
                "retrievedRules": [],
            },
            full_student_text=tx_ok,
            precision=prec,
        )
        self.assertEqual(res_ok.marks, 5.0)

        # Guard 5: A1* 'Show that' mandatory intermediate algebraic line
        r_9b = RubricItem(
            questionNumber="9(B)",
            maxQuestionMarks=3.0,
            criteria="M1: f'(2) = 16/5 ; DM1: y - 6 = -5/16(x - 2) ; A1*: 16y + 5x = 106",
            questionStem="Show that an equation of l is 16y + 5x = 106.",
            markCodes=["M1", "DM1", "A1*"],
            atomicPoints=[
                AtomicMarkPoint(pointId="M1", markCode="M1", markType="M", requirement="At x = 2 => f'(x) = 16/5", maxMarks=1.0),
                AtomicMarkPoint(pointId="DM1", markCode="DM1", markType="M", requirement="y - 6 = -5/16(x - 2)", maxMarks=1.0),
                AtomicMarkPoint(
                    pointId="A1*",
                    markCode="A1*",
                    markType="A",
                    requirement="16y-96=-5x+10 => 16y+5x=106 *",
                    examinerNote="A1*: y-6 = -5/16(x-2) o.e with at least one correct intermediate line leading to 16y+5x=106",
                    maxMarks=1.0,
                ),
            ],
        )
        tx_9b_jump = "x = 2 => f'(2) = 16/5\ny - 6 = -5/16(x - 2)\n16y + 5x = 106"
        res_9b_jump, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "9(B)",
                "marks": 3.0,
                "confidence": 0.9,
                "studentTranscription": tx_9b_jump,
                "pointLedger": [
                    {"pointId": "M1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "f'(2) = 16/5"},
                    {"pointId": "DM1", "markCode": "DM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "y - 6 = -5/16(x - 2)"},
                    {"pointId": "A1*", "markCode": "A1*", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "16y + 5x = 106"},
                ],
            },
            context={
                "subject": "Mathematics",
                "rubricItem": r_9b,
                "questionNumber": "9(B)",
                "studentAnswerEvidence": tx_9b_jump,
                "answerSource": "question-heading",
                "hasMultimodalPageImage": True,
                "explicitlyBlankQuestion": False,
                "crossedOutSnippets": [],
                "deterministicSignals": {},
                "retrievedRules": [],
            },
            full_student_text=tx_9b_jump,
            precision=prec,
        )
        self.assertEqual(res_9b_jump.marks, 2.0)

        for inter_line in ("16y - 96 = -5x + 10", "16(y - 6) = -5(x - 2)"):
            tx_9b_ok = f"x = 2 => f'(2) = 16/5\ny - 6 = -5/16(x - 2)\n{inter_line}\n16y + 5x = 106"
            res_9b_ok, _ = finalize_question_breakdown_item(
                raw_row={
                    "questionNumber": "9(B)",
                    "marks": 3.0,
                    "confidence": 0.9,
                    "studentTranscription": tx_9b_ok,
                    "pointLedger": [
                        {"pointId": "M1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "f'(2) = 16/5"},
                        {"pointId": "DM1", "markCode": "DM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "y - 6 = -5/16(x - 2)"},
                        {"pointId": "A1*", "markCode": "A1*", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": f"{inter_line} => 16y + 5x = 106"},
                    ],
                },
                context={
                    "subject": "Mathematics",
                    "rubricItem": r_9b,
                    "questionNumber": "9(B)",
                    "studentAnswerEvidence": tx_9b_ok,
                    "answerSource": "question-heading",
                    "hasMultimodalPageImage": True,
                    "explicitlyBlankQuestion": False,
                    "crossedOutSnippets": [],
                    "deterministicSignals": {},
                    "retrievedRules": [],
                },
                full_student_text=tx_9b_ok,
                precision=prec,
            )
            self.assertEqual(res_9b_ok.marks, 3.0, f"Expected 3/3 when intermediate line {inter_line!r} is shown")


if __name__ == "__main__":
    unittest.main()
