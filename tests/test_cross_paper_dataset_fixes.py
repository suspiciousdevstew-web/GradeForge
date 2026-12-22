from __future__ import annotations

import unittest

from gradeforge.extraction_pdf_math import _translate_pdf_symbol_pua
from gradeforge.gen_reorg_and_batches import _group_contexts_into_batches, _select_images_for_batch
from gradeforge.handwriting_ocr import is_effectively_blank_handwriting
from gradeforge.narrative import build_question_student_comment
from gradeforge.ocr_enhance import detect_booklet_spread_spine
from gradeforge.precision import enrich_rubric_for_precision, finalize_question_breakdown_item
from gradeforge.rubric import (
    extract_answer_evidence_text,
    extract_authoritative_banner_main_q,
    map_student_answers_and_stems_by_question,
    parse_rubric,
)
from gradeforge.rubric_rules_scorer import grade_with_rules
from gradeforge.schemas import AtomicMarkPoint, BreakdownItem, CreditHighlight, ExtractedDocument, PrecisionOptions, RubricItem
from gradeforge.spatial_alignment import _build_answer_segments, find_quote_boxes_in_lines
from gradeforge.symbolic_verifier import verify_mathematical_equivalence
from gradeforge.spatial_page_signals import _infer_page_exam_signals
from gradeforge.spatial_zones import extract_template_question_zones


class CrossPaperDatasetFixesTests(unittest.TestCase):
    def test_caie_tiered_partial_credit_rubric_not_mangled_or_misclassified_as_pool(self) -> None:
        ms_text = (
            "Question | Answer | Marks\n"
            "2(c)(ii) | • false ; • Al2O3 melting point is lower than MgO ; • charge on Al ion is greater ; Any 2 = 1 mark, all 3 = 2 marks | 2\n"
            "5(b)(v) | • A C–H alkane ; • B C=O ester ; • C C=C alkene ; • D C–O ester 2 points = 1 mark, all 4 points = 2 marks | 2\n"
        )
        items = enrich_rubric_for_precision(parse_rubric(ms_text, 4.0))
        by_q = {it.questionNumber: it for it in items}

        for qn in ("2(C)(II)", "5(B)(V)"):
            self.assertIn(qn, by_q)
            it = by_q[qn]
            self.assertIsNone(it.maxSelectablePoints)
            self.assertEqual((it.scoringMeta or {}).get("mode"), "threshold_checklist")
            self.assertEqual(sum(p.maxMarks for p in it.atomicPoints), 2.0)
            for p in it.atomicPoints:
                self.assertNotIn("Any = , all =", p.requirement)
                self.assertNotIn("= , all =", p.requirement)

    def test_caie_empty_diagram_cell_and_sequential_m1_plus_m2_budget(self) -> None:
        ms_text = (
            "Question | Answer | Marks\n"
            "5(b)(vi) | | 1\n"
            "4(a)(vi) | M1 ; M2 | 2\n"
        )
        items = enrich_rubric_for_precision(parse_rubric(ms_text, 3.0))
        by_q = {it.questionNumber: it for it in items}

        it_5 = by_q["5(B)(VI)"]
        self.assertEqual(it_5.maxQuestionMarks, 1.0)
        self.assertNotEqual(it_5.atomicPoints[0].requirement.strip(), "1")
        self.assertIn("diagram", it_5.atomicPoints[0].requirement.lower())

        it_4 = by_q["4(A)(VI)"]
        self.assertEqual(it_4.maxQuestionMarks, 2.0)
        self.assertEqual(len(it_4.atomicPoints), 2)
        self.assertEqual([p.maxMarks for p in it_4.atomicPoints], [1.0, 1.0])
        for p in it_4.atomicPoints:
            self.assertNotEqual(p.requirement.strip(), "+")

    def test_point_local_choice_phrase_cross_question_note_isolation_and_cs_meta_headers(self) -> None:
        ms_text = (
            "Question | Scheme | Marks\n"
            "1 | 3tan^2 x + 7sec x - 3 = 0 => 3(sec^2 x - 1) + 7sec x - 3 = 0 | M1\n"
            " | 3sec^2 x + 7sec x - 6 = 0 | A1\n"
            " | (2)\n"
            "Notes:\n"
            "M1: Uses sec^2 x - 1 identity\n"
            "February/March 2025\n"
            "PUBLISHED\n"
            "5(b) | 2sin 3x = 5sin 2x => 2(3sin x - 4sin^3 x) = 10sin x cos x | M1\n"
            " | 4cos^2 x - 5cos x - 1 = 0 | dM1\n"
            " | Any two of the following four answers: 180, 360, 100.1, 259.9 | A1\n"
            " | All of 180, 360, 100.1, 259.9 | A1\n"
            " | (4)\n"
            "Notes:\n"
            "M1: Area of R under curve\n"
            "1\n"
            "3\n"
            "dM1: Applies limits 1/3 and 2\n"
        )
        items = enrich_rubric_for_precision(parse_rubric(ms_text, 6.0))
        by_q = {it.questionNumber: it for it in items}

        # Q1 must NOT receive Q5(B)'s 'Area of R' note via bare fraction digit '1'
        for p in by_q["1"].atomicPoints:
            self.assertNotIn("Area of R", p.examinerNote)
            self.assertNotIn("February/March", p.examinerNote)

        # Q5(B) must NOT set maxSelectablePoints=2, and must keep 'Any two of the following four answers'
        it_5b = by_q["5(B)"]
        self.assertIsNone(it_5b.maxSelectablePoints)
        self.assertEqual(len(it_5b.atomicPoints), 4)
        self.assertTrue(any("Any two of the following four answers" in p.requirement for p in it_5b.atomicPoints))

        # CS 9618 meta-rubric headers & PUA bullets
        pua_cleaned = _translate_pdf_symbol_pua("\uf0b7 HDMI\n\uf0a7 USB")
        self.assertEqual(pua_cleaned, "• HDMI\n• USB")
        cs_ms = (
            "Question | Answer | Marks\n"
            "5(c)(ii) | 1 mark for identification of a suitable port. Examples: • HDMI ; • USB ; • VGA | 1\n"
        )
        cs_items = enrich_rubric_for_precision(parse_rubric(cs_ms, 1.0))
        reqs = [p.requirement.lower() for p in cs_items[0].atomicPoints]
        self.assertFalse(any("for identification of a suitable port" in r for r in reqs))

    def test_large_main_question_chunking_and_zone_crop_batch_coverage(self) -> None:
        q_nums = [
            "1(A)(I)", "1(A)(II)", "1(A)(III)",
            "1(B)(I)", "1(B)(II)", "1(B)(III)", "1(B)(IV)", "1(B)(V)",
            "1(C)(I)", "1(C)(II)",
            "1(D)(I)", "1(D)(II)",
        ]
        ctxs = [
            {"questionNumber": qn, "mainQuestionGroup": "1", "rubricItem": RubricItem(questionNumber=qn, maxQuestionMarks=1.0, criteria="B1"), "deterministicSignals": {}}
            for qn in q_nums
        ]
        batches = _group_contexts_into_batches(ctxs, batch_size=6)
        self.assertTrue(all(len(b) <= 6 for b in batches))
        # Verify Roman siblings 1(B)(I)..1(B)(V) stay together in one chunk
        b_chunks = [b for b in batches if any(c["questionNumber"].startswith("1(B)") for c in b)]
        self.assertEqual(len(b_chunks), 1)
        self.assertEqual(len(b_chunks[0]), 5)

        # Verify 7-item batch still uses zone_crops_by_q (len <= 8)
        seven_ctxs = ctxs[:7]
        dummy_crops = {
            c["questionNumber"].lower().replace("(", "").replace(")", ""): {
                "page": 2 if i < 4 else 3,
                "hasDedicatedSlot": True,
                "cropPngBytes": f"PNG_CROP_{i}_".encode() * 60,
            }
            for i, c in enumerate(seven_ctxs)
        }
        imgs, pages = _select_images_for_batch(
            batch=seven_ctxs,
            raw_student_text="",
            pages_meta=[
                {"pageNumber": 2, "globalIndex": 2, "pngBytes": b"PAGE2_" * 80},
                {"pageNumber": 3, "globalIndex": 3, "pngBytes": b"PAGE3_" * 80},
            ],
            call_index=1,
            total_batches=1,
            zone_crops_by_q=dummy_crops,
            enable_high_dpi_roi=False,
        )
        self.assertEqual(pages, [2, 3])
        self.assertEqual(len(imgs), 7)

    def test_portrait_two_up_spread_detection_and_fallback_zone_backfill(self) -> None:
        # 1. Portrait 2-up spread with independent headers on both halves -> detected!
        two_up_obs = [
            {"text": "A2 Mathematics Homework", "x": 0.08, "y": 0.10, "w": 0.30, "h": 0.02},
            {"text": "Item 1 Edexcel Q1", "x": 0.08, "y": 0.15, "w": 0.32, "h": 0.02},
            {"text": "1 The curve C has equation", "x": 0.08, "y": 0.20, "w": 0.34, "h": 0.02},
            {"text": "(a) Find dy/dx [2]", "x": 0.08, "y": 0.26, "w": 0.28, "h": 0.02},
            {"text": "a) dy/dx = 18(3x-2)^5", "x": 0.10, "y": 0.35, "w": 0.30, "h": 0.02},
            {"text": "Page 1/14", "x": 0.10, "y": 0.88, "w": 0.18, "h": 0.02},
            {"text": "A2 Mathematics Homework", "x": 0.54, "y": 0.10, "w": 0.30, "h": 0.02},
            {"text": "Item 2 Edexcel Q2", "x": 0.54, "y": 0.15, "w": 0.32, "h": 0.02},
            {"text": "2 The functions f and g", "x": 0.54, "y": 0.20, "w": 0.34, "h": 0.02},
            {"text": "(a) Find fg(5) [2]", "x": 0.54, "y": 0.26, "w": 0.28, "h": 0.02},
            {"text": "a) fg(5) = 14", "x": 0.56, "y": 0.35, "w": 0.26, "h": 0.02},
            {"text": "Page 2/14", "x": 0.56, "y": 0.88, "w": 0.18, "h": 0.02},
        ]
        spine = detect_booklet_spread_spine(612, 792, two_up_obs)
        self.assertIsNotNone(spine)
        assert spine is not None
        self.assertTrue(0.42 <= spine <= 0.58)

        # Normal portrait 1-up exam page with full-width lines -> None!
        one_up_obs = [
            {"text": "1. In this question you must show all stages of your working.", "x": 0.10, "y": 0.12, "w": 0.78, "h": 0.02},
            {"text": "Solve for 0 <= x < 360, 3tan^2 x + 7sec x - 3 = 0", "x": 0.10, "y": 0.18, "w": 0.72, "h": 0.02},
        ]
        self.assertIsNone(detect_booklet_spread_spine(612, 792, one_up_obs))

        # 2. Fallback zone backfill when camera OCR misses (a)/(b) sub-headers on locked Page 10 (explicitMainQuestion=9)
        rubric = [
            RubricItem(questionNumber="9(A)", maxQuestionMarks=3.0, criteria="M1 A1 A1"),
            RubricItem(questionNumber="9(B)", maxQuestionMarks=3.0, criteria="M1 DM1 A1*"),
        ]
        pages = [
            {
                "pageNumber": 10,
                "explicitMainQuestion": 9,
                "lines": [
                    {"text": "sketch of part of the curve C with equation y = f(x)", "x": 0.10, "y": 0.12, "w": 0.75, "h": 0.02, "isPrintedQuestion": True},
                ],
            }
        ]
        zones = extract_template_question_zones(pages, rubric)
        self.assertIn("9a", zones)
        self.assertIn("9b", zones)
        self.assertEqual(zones["9a"]["page"], 10)
        self.assertTrue(zones["9a"]["isSharedTopGroupedWorkspace"])

    def test_custom_mixed_paper_homework_banners_ignore_quiz_batch_code_and_use_item_index(self) -> None:
        self.assertEqual(extract_authoritative_banner_main_q("# 1 E Item 1 Edexcel1ALWMA13P3May2026.Q8"), "1")
        self.assertEqual(extract_authoritative_banner_main_q("# 2 E2 Item 2 EdexcelIAL·WMA13P3January2026(A).Q9"), "2")
        self.assertEqual(extract_authoritative_banner_main_q("第6题Item6 Edexcel IALWMA13P3October2025(A)·Q8"), "6")
        page_lines = [
            {"text": "2026-12-16 QK Q7 0819 | Candidate A", "x": 0.12, "y": 0.05, "w": 0.55, "h": 0.02},
            {"text": "# 1 E Item 1 Edexcel1ALWMA13P3May2026.Q8", "x": 0.09, "y": 0.12, "w": 0.65, "h": 0.02},
        ]
        _pno, main_q, _cov = _infer_page_exam_signals(page_lines)
        self.assertEqual(main_q, 1)

    def test_optional_pool_partial_credit_backfill_and_null_anchor_coercion(self) -> None:
        # 1. "Any 2 from 4" optional pool where student earns 1/2 and LLM only lists OPT1
        pool_item = RubricItem(
            questionNumber="3(A)",
            maxQuestionMarks=2.0,
            criteria="Any two from: variable oxidation states; coloured ions; catalytic activity; complex ion formation",
            maxSelectablePoints=2,
            atomicPoints=[
                AtomicMarkPoint(pointId="OPT1", markCode="B1", markType="B", requirement="variable oxidation states", maxMarks=1.0),
                AtomicMarkPoint(pointId="OPT2", markCode="B1", markType="B", requirement="coloured ions", maxMarks=1.0),
                AtomicMarkPoint(pointId="OPT3", markCode="B1", markType="B", requirement="catalytic activity", maxMarks=1.0),
                AtomicMarkPoint(pointId="OPT4", markCode="B1", markType="B", requirement="complex ion formation", maxMarks=1.0),
            ],
        )
        b_item, _warns = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)",
                "marks": 1.0,
                "reasoning": "1/2.",
                "studentComment": "1/2.",
                "pointLedger": [
                    {
                        "pointId": "OPT1",
                        "markCode": "B1",
                        "markType": "B",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "variable oxidation states",
                        "rationale": "Stated variable oxidation states.",
                    }
                ],
            },
            context={"rubricItem": pool_item, "studentAnswerEvidence": "variable oxidation states"},
            full_student_text="3(a) variable oxidation states",
            precision=PrecisionOptions(),
        )
        self.assertEqual(b_item.marks, 1.0)
        self.assertEqual(len(b_item.pointLedger), 2)
        self.assertEqual(b_item.pointLedger[1].status, "not_awarded")
        self.assertIn("Additional distinct valid point required", b_item.pointLedger[1].rationale)
        comment = build_question_student_comment(b_item)
        self.assertGreaterEqual(len(comment), 20)
        self.assertNotEqual(comment, "1/2.")

        # 2. Legacy DB BreakdownItem with null anchorPage/anchorY and bare partial credit
        legacy = BreakdownItem.model_validate(
            {
                "questionNumber": "8(A)",
                "marks": 3.0,
                "maxQuestionMarks": 5.0,
                "reasoning": "3/5.",
                "anchorPage": None,
                "anchorY": None,
            }
        )
        self.assertEqual(legacy.anchorPage, 1)
        self.assertEqual(legacy.anchorY, 0.0)
        self.assertIn("Remaining required mark-scheme points", build_question_student_comment(legacy))

    def test_multiline_conjunctive_answer_both_1_and_2_scores_full_marks(self) -> None:
        # 1. Bare '1', '2', and '1\n2' must never be wiped as blank or page-number boilerplate
        for ans in ("1", "2", "1\n2", "A"):
            self.assertFalse(is_effectively_blank_handwriting(ans))
        for stub in ("?", "(c):", "8(c):", "Q1:"):
            self.assertTrue(is_effectively_blank_handwriting(stub))
        ev_clean, _ = extract_answer_evidence_text("1\n2")
        self.assertEqual(ev_clean, "1\n2")

        # 2. Question mapping keeps both '1' and '2' in Q1 without letting bare '2' hijack Q2
        rub = enrich_rubric_for_precision(parse_rubric("Question | Answer | Marks\n1 | both 1 and 2 | 1\n2 | x = 5 | 1", 2.0))
        mapped, _ = map_student_answers_and_stems_by_question("Question 1\n1\n2\nQuestion 2\n5", rub)
        self.assertEqual(mapped["1"][0], "1\n2")
        self.assertEqual(mapped["2"][0], "5")

        # 3. SymPy equivalence & General/Math promotion rescue '1\n2' even if Pass 1 scored each line alone as 0/1
        for tgt in ("both 1 and 2", "1 and 2", "x = 1 and 2", "x = 1 and x = 2", "1, 2", "{1, 2}"):
            self.assertTrue(verify_mathematical_equivalence("1\n2", tgt).equivalent)
        self.assertFalse(verify_mathematical_equivalence("1", "both 1 and 2").equivalent)

        item_both = RubricItem(
            questionNumber="1",
            maxQuestionMarks=1.0,
            criteria="both 1 and 2",
            atomicPoints=[AtomicMarkPoint(pointId="B1", markCode="B1", markType="B", requirement="both 1 and 2", maxMarks=1.0)],
        )
        b_item, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1",
                "marks": 0.0,
                "reasoning": "Each line only gives half of the answer.",
                "studentComment": "0/1.",
                "pointLedger": [
                    {"pointId": "B1", "markCode": "B1", "markType": "B", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "1", "rationale": "Only 1 on first line"}
                ],
            },
            context={"rubricItem": item_both, "studentAnswerEvidence": "1\n2", "subject": "General"},
            full_student_text="1\n2",
            precision=PrecisionOptions(),
        )
        self.assertEqual(b_item.marks, 1.0)

        # 4. Deterministic rule scorer awards 1/1 for '1\n2' and 0/1 for '1' alone
        ms_doc = ExtractedDocument(role="mark_scheme", fileName="ms.txt", text="Question | Answer | Marks\n1 | both 1 and 2 | 1", wordCount=8)
        res_both = grade_with_rules(
            student_documents=[ExtractedDocument(role="student_paper", fileName="st.txt", text="1\n2", wordCount=2)],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=1.0,
        )
        self.assertEqual(res_both.totalAwarded, 1.0)
        res_half = grade_with_rules(
            student_documents=[ExtractedDocument(role="student_paper", fileName="st.txt", text="1", wordCount=1)],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=1.0,
        )
        self.assertEqual(res_half.totalAwarded, 0.0)

        # 5. Spatial page highlighting marks BOTH lines green
        lines = [
            {"page": 1, "x": 0.12, "y": 0.30, "w": 0.03, "h": 0.02, "text": "1", "words": [{"text": "1", "x": 0.12, "y": 0.30, "w": 0.03, "h": 0.02}]},
            {"page": 1, "x": 0.12, "y": 0.34, "w": 0.03, "h": 0.02, "text": "2", "words": [{"text": "2", "x": 0.12, "y": 0.34, "w": 0.03, "h": 0.02}]},
        ]
        boxes = find_quote_boxes_in_lines("both 1 and 2", lines)
        self.assertEqual(len(boxes), 2)
        segs = _build_answer_segments(
            lines,
            [CreditHighlight(pointId="B1", markCode="B1", awardedMarks=1.0, maxMarks=1.0, status="awarded", boxes=boxes)],
            "green",
        )
        self.assertTrue(all(sg.statusColor == "green" for sg in segs))


if __name__ == "__main__":
    unittest.main()
