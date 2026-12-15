import unittest

from gradeforge.extraction import _PDF_SYMBOL_PUA_XLATE
from gradeforge.mark_budget import (
    resolve_and_audit_rubric_mark_budget,
)
from gradeforge.ocr_enhance import sanitize_bogus_kana_in_math_ocr
from gradeforge.precision import (
    build_precision_question_contexts,
    detect_subject_grading_regime,
    enrich_rubric_for_precision,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import (
    map_student_answers_and_stems_by_question,
)
from gradeforge.schemas import PrecisionOptions, RubricItem
from gradeforge.symbolic_verifier import verify_mathematical_equivalence


class TestV480MathEquivalenceScienceKeywordsOcr(unittest.TestCase):
    def test_symbol_pua_decoding_preserves_inequalities(self) -> None:
        raw_ms = "k \uf03e 3.6 ; \uf03c x \uf03c 11/k"
        decoded = raw_ms.translate(_PDF_SYMBOL_PUA_XLATE)
        self.assertIn("k > 3.6", decoded)
        self.assertIn("< x < 11/k", decoded)

    def test_flexible_math_representation_equivalences_and_rejections(self) -> None:
        ctx_5a_i = "Find the y coordinate of A. Examiner note: (i) Condone (0, 7) but not (7, 0)"
        self.assertTrue(
            verify_mathematical_equivalence("A(0, 7)", "7", context_hint=ctx_5a_i).equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence("A (0, 7)", "7", context_hint=ctx_5a_i).equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence("(0, 7)", "y = 7").equivalent
        )
        self.assertFalse(
            verify_mathematical_equivalence("(7, 0)", "7", context_hint=ctx_5a_i).equivalent
        )

        ctx_5a_ii = "Find, in terms of k, the x coordinate of B. Condone (9/k, -2) but not (-2, 9/k)"
        self.assertTrue(
            verify_mathematical_equivalence("B => (9/k, -2)", "9/k", context_hint=ctx_5a_ii).equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence("x = 9/k", r"\frac{9}{k}", context_hint=ctx_5a_ii).equivalent
        )
        self.assertFalse(
            verify_mathematical_equivalence("(-2, 9/k)", "9/k", context_hint=ctx_5a_ii).equivalent
        )

        # Inequalities: improper fraction vs decimal & reversed direction vs bare scalar rejection
        self.assertTrue(
            verify_mathematical_equivalence("k > 18/5", "k > 3.6").equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence("18/5 < k", "k > 3.6").equivalent
        )
        self.assertFalse(
            verify_mathematical_equivalence("18/5", "k > 3.6").equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence("7/k < x < 11/k", "x > 7/k and x < 11/k").equivalent
        )

    def test_one_to_one_multicode_target_splitting_and_partial_credit_5a(self) -> None:
        raw_item = RubricItem(
            questionNumber="5(A)",
            maxQuestionMarks=2.0,
            questionStem="(a) Find the y coordinate of A and find, in terms of k, the x coordinate of B.",
            criteria="B1+B1: (i) ; 7 ; (ii) ; \\frac{9}{k}\nExaminer note: (i) Condone (0, 7) but not (7, 0). (ii) Condone (9/k, -2) but not (-2, 9/k).",
        )
        enriched = enrich_rubric_for_precision([raw_item])[0]
        self.assertEqual(len(enriched.atomicPoints), 2)
        self.assertIn("7", enriched.atomicPoints[0].requirement)
        self.assertNotIn("9", enriched.atomicPoints[0].requirement)
        self.assertIn("9", enriched.atomicPoints[1].requirement)

        student_script = "5(a)\na) -(kx - 9) - 2 => x = 0  9 - 2 = 7 , A (0, 7)"
        ctxs = build_precision_question_contexts(
            rubric=[enriched],
            student_text=student_script,
            marker_specs_text="",
            manual_context="",
            subject="Mathematics",
            memory_rows=[],
        )
        # Simulate an overly literal LLM that awarded 0/2 because student wrote A(0, 7) instead of bare 7
        raw_llm_row = {
            "questionNumber": "5(A)",
            "marks": 0.0,
            "confidence": 0.90,
            "pointLedger": [
                {
                    "pointId": enriched.atomicPoints[0].pointId,
                    "markCode": "B1",
                    "requirement": enriched.atomicPoints[0].requirement,
                    "status": "not_awarded",
                    "awardedMarks": 0.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "a) -(kx - 9) - 2 => x = 0  9 - 2 = 7 , A (0, 7)",
                    "rationale": "Wrote coordinate A(0, 7) instead of 7",
                },
                {
                    "pointId": enriched.atomicPoints[1].pointId,
                    "markCode": "B1",
                    "requirement": enriched.atomicPoints[1].requirement,
                    "status": "not_awarded",
                    "awardedMarks": 0.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "",
                    "rationale": "Missing x-coordinate of B",
                },
            ],
            "reasoning": "Missed 7 and 9/k.",
        }
        final_item, _warns = finalize_question_breakdown_item(
            raw_row=raw_llm_row,
            context=ctxs[0],
            full_student_text=student_script,
            precision=PrecisionOptions(),
        )
        self.assertEqual(final_item.marks, 1.0)
        self.assertEqual(final_item.maxQuestionMarks, 2.0)
        self.assertEqual(final_item.pointLedger[0].awardedMarks, 1.0)
        self.assertEqual(final_item.pointLedger[1].awardedMarks, 0.0)

    def test_strict_science_keyword_gate_revokes_keywordless_paraphrase(self) -> None:
        self.assertEqual(detect_subject_grading_regime("Biology", ""), "strict_science_keywords")
        self.assertEqual(detect_subject_grading_regime("Chemistry", ""), "strict_science_keywords")
        self.assertEqual(detect_subject_grading_regime("Mathematics", ""), "math_equivalence")

        bio_item = enrich_rubric_for_precision(
            [
                RubricItem(
                    questionNumber="2(A)",
                    maxQuestionMarks=2.0,
                    questionStem="Explain how an enzyme catalyses the breakdown of a substrate.",
                    criteria="B1: substrate has a complementary shape to the active site\nB1: forms an enzyme-substrate complex",
                )
            ]
        )[0]

        # Student 1: right conceptual idea in everyday words, ZERO scientific keywords -> MUST score 0/2!
        paraphrase_text = (
            "2(a) The molecule fits neatly into the special pocket on the surface of the protein "
            "and joins together with it temporarily so it breaks apart faster."
        )
        ctxs_bad = build_precision_question_contexts(
            rubric=[bio_item],
            student_text=paraphrase_text,
            marker_specs_text="",
            manual_context="",
            subject="Biology",
            memory_rows=[],
        )
        generous_llm_row = {
            "questionNumber": "2(A)",
            "marks": 2.0,
            "confidence": 0.88,
            "pointLedger": [
                {
                    "pointId": bio_item.atomicPoints[0].pointId,
                    "markCode": "B1",
                    "requirement": bio_item.atomicPoints[0].requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "The molecule fits neatly into the special pocket on the surface",
                    "rationale": "Describes fitting into pocket",
                },
                {
                    "pointId": bio_item.atomicPoints[1].pointId,
                    "markCode": "B1",
                    "requirement": bio_item.atomicPoints[1].requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "joins together with it temporarily",
                    "rationale": "Describes temporary joining",
                },
            ],
            "reasoning": "Awarded 2/2.",
        }
        revoked_item, _ = finalize_question_breakdown_item(
            raw_row=generous_llm_row,
            context=ctxs_bad[0],
            full_student_text=paraphrase_text,
            precision=PrecisionOptions(),
        )
        self.assertEqual(revoked_item.marks, 0.0)

        # Student 2: includes the required scientific keywords -> keeps full 2/2 marks!
        exact_bio_text = (
            "2(a) The substrate has a complementary shape to the enzyme's active site "
            "so it binds to form an enzyme-substrate complex."
        )
        ctxs_good = build_precision_question_contexts(
            rubric=[bio_item],
            student_text=exact_bio_text,
            marker_specs_text="",
            manual_context="",
            subject="Biology",
            memory_rows=[],
        )
        valid_llm_row = {
            "questionNumber": "2(A)",
            "marks": 2.0,
            "confidence": 0.96,
            "pointLedger": [
                {
                    "pointId": bio_item.atomicPoints[0].pointId,
                    "markCode": "B1",
                    "requirement": bio_item.atomicPoints[0].requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "substrate has a complementary shape to the enzyme's active site",
                    "rationale": "Complementary to active site",
                },
                {
                    "pointId": bio_item.atomicPoints[1].pointId,
                    "markCode": "B1",
                    "requirement": bio_item.atomicPoints[1].requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "binds to form an enzyme-substrate complex",
                    "rationale": "Forms ES complex",
                },
            ],
            "reasoning": "Full marks.",
        }
        kept_item, _ = finalize_question_breakdown_item(
            raw_row=valid_llm_row,
            context=ctxs_good[0],
            full_student_text=exact_bio_text,
            precision=PrecisionOptions(),
        )
        self.assertEqual(kept_item.marks, 2.0)

    def test_ocr_cjk_mojibake_sanitization_and_hard_main_question_walls(self) -> None:
        dirty = "f) ~542-2) 1449) 戸城酎+5 (X2-2) 之414x+7】 七=3 sin 2白 回"
        cleaned = sanitize_bogus_kana_in_math_ocr(dirty, allow_cjk=False)
        self.assertNotIn("戸城酎", cleaned)
        self.assertNotIn("之", cleaned)
        self.assertNotIn("】", cleaned)
        self.assertNotIn("回", cleaned)
        self.assertIn("t=3", cleaned)

        rubric = [
            RubricItem(questionNumber="4(C)", maxQuestionMarks=3.0, criteria="M1 A1 A1"),
            RubricItem(questionNumber="5(A)", maxQuestionMarks=2.0, criteria="B1 B1: 7 ; 9/k"),
            RubricItem(questionNumber="5(B)", maxQuestionMarks=3.0, criteria="M1 A1 A1"),
            RubricItem(questionNumber="5(C)", maxQuestionMarks=3.0, criteria="M1 A1 A1: k > 3.6"),
        ]
        script = (
            "--- PDF PAGE 4 OCR ---\n"
            "Question 4\n"
            "(c) t = 12.5\n"
            "--- PDF PAGE 6 OCR ---\n"
            "Question 5\n"
            "Figure 2 shows part of the graph\n"
            "(a) Find the y coordinate of A\n"
            "a) -(kx - 9) - 2 => x = 0  9 - 2 = 7 , A(0, 7)\n"
            "c) B => (9/k, -2)  3 - 2*(9/k) > -2  5k > 18  k > 18/5\n"
        )
        mapped, _stems = map_student_answers_and_stems_by_question(script, rubric)
        self.assertIn("12.5", mapped.get("4(C)", ("", ""))[0])
        self.assertNotIn("A(0, 7)", mapped.get("4(C)", ("", ""))[0])
        self.assertIn("A(0, 7)", mapped.get("5(A)", ("", ""))[0])
        self.assertIn("18/5", mapped.get("5(C)", ("", ""))[0])

    def test_noisy_student_scan_bracket_cannot_inflate_code_verified_ms_budget(self) -> None:
        rubric = [
            RubricItem(
                questionNumber="5(C)",
                maxQuestionMarks=3.0,
                criteria='M1+A1+A1: "-2" = -2 * "(9/k)" + 3 => k = ... ; (k =) 3.6 ; k > 3.6',
            )
        ]
        # Simulate noisy student scan OCR containing a bogus '[4]' under 5(c) without an authoritative QP PDF
        noisy_student_scan = "Question 5\n(c) Find the range of values of k. [4]\nk > 18/5"
        updated, _max_m, _tel = resolve_and_audit_rubric_mark_budget(
            rubric,
            requested_max_marks=3.0,
            mark_scheme_text="",
            question_paper_text="",
            student_text=noisy_student_scan,
        )
        self.assertEqual(updated[0].maxQuestionMarks, 3.0)


if __name__ == "__main__":
    unittest.main()
