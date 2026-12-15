from __future__ import annotations

import unittest

from gradeforge.mark_budget import (
    compute_criteria_mark_code_budget,
    extract_declared_paper_max_marks,
    resolve_and_audit_rubric_mark_budget,
)
from gradeforge.precision import (
    decompose_rubric_item,
    enrich_rubric_for_precision,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import parse_rubric
from gradeforge.schemas import PrecisionOptions, RubricItem


class TestV44MarkBudgetAndOptionalPools(unittest.TestCase):
    def test_screenshot3_q2e_nested_table_26_protons_never_inflates_4_mark_question(self) -> None:
        """Regression for Screenshot 3: Q2(E) [4 marks, M1..M4] must be 4.0 marks (3/4), never 26.0 marks (3/26)."""
        ms_text = """
Maximum Mark: 60
| Question | | Answer | | Marks
2(b)(ii) | | particle | protons | 26 ; nucleons | 56 | | 2 |
2(e) | | M1 same electronic configuration / same shielding ; M2 same number of protons / same nuclear charge ; M3 so same nuclear attraction to outer shell electron ; M4 no change / will not be affected | | 4 |
""".strip()
        rubric = enrich_rubric_for_precision(
            parse_rubric(ms_text, 100.0),
            mark_scheme_text=ms_text,
            requested_max_marks=100.0,
        )
        q2e = next(r for r in rubric if r.questionNumber == "2(E)")
        self.assertEqual(q2e.maxQuestionMarks, 4.0)
        self.assertEqual(len(q2e.atomicPoints), 4)
        self.assertEqual([p.markCode for p in q2e.atomicPoints], ["M1", "M2", "M3", "M4"])
        self.assertTrue(all(p.maxMarks == 1.0 for p in q2e.atomicPoints))

        # Even if an upstream item arrived corrupted with maxQuestionMarks=26.0, budget resolver clamps it to 4.0
        corrupted = q2e.model_copy(update={"maxQuestionMarks": 26.0})
        audited, _, _ = resolve_and_audit_rubric_mark_budget(
            [corrupted],
            requested_max_marks=60.0,
            mark_scheme_text="Maximum Mark: 60",
        )
        self.assertEqual(audited[0].maxQuestionMarks, 4.0)

    def test_screenshot2_q2bi_ordinal_m1_m2_with_or_and_backref_is_2_marks_not_4(self) -> None:
        """Regression for Screenshot 2: Q2(B)(I) has M1 (with OR formula) + M2 ('values from M1') = 2 marks, not 4."""
        criteria = (
            "M1 method showing each abundance multiplied by m/e value ; "
            "• (5.9 × 54) and (91.9 × 56) and (2.2 × 57) ; OR ; "
            "• (0.059 × 54) and (0.919 × 56) and (0.022 × 57) ; "
            "M2 the three values from M1 expressed as a percentage and added together correctly with final answer to 1 d.p = 55.9"
        )
        budget, is_seq = compute_criteria_mark_code_budget(criteria)
        self.assertEqual(budget, 2.0)
        self.assertTrue(is_seq)

        item = decompose_rubric_item(RubricItem(questionNumber="2(B)(I)", maxQuestionMarks=2.0, criteria=criteria))
        self.assertEqual(item.maxQuestionMarks, 2.0)
        self.assertEqual(len(item.atomicPoints), 2)
        self.assertEqual([p.markCode for p in item.atomicPoints], ["M1", "M2"])

        student_work = "(54 * 5.9% + 56 * 91.9% + 57 * 2.2%) / 100 = 55.904"
        raw_row = {
            "questionNumber": "2(B)(I)",
            "marks": 1.0,
            "confidence": 0.94,
            "pointLedger": [
                {
                    "pointId": "M1",
                    "markCode": "M1",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "54 * 5.9% + 56 * 91.9% + 57 * 2.2%",
                    "rationale": "Valid isotope abundance sum",
                },
                {
                    "pointId": "M2",
                    "markCode": "M2",
                    "status": "not_awarded",
                    "awardedMarks": 0.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "55.904",
                    "rationale": "Given to 3 d.p. instead of required 1 d.p. (55.9)",
                },
            ],
        }
        finalized, _ = finalize_question_breakdown_item(
            raw_row=raw_row,
            context={"rubricItem": item, "studentAnswerEvidence": student_work, "answerSource": "question-heading"},
            full_student_text=student_work,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(finalized.marks, 1.0)
        self.assertEqual(finalized.maxQuestionMarks, 2.0)
        self.assertEqual(len(finalized.pointLedger), 2)

    def test_screenshot1_q1biii_table_header_stripped_and_2_marks_preserved(self) -> None:
        """Regression for Screenshot 1: Q1(B)(III) strips 'sodium sodium oxide' header and keeps 2 clean B1/B2 marks."""
        ms_text = """
Maximum Mark: 60
| Question | | Answer | | Marks
1(b)(iii) | | sodium sodium oxide ; (both) solids disappear ; one similarity ; OR (both produce) colourless solutions ; one difference effervescence no effervescence | | 2 |
""".strip()
        rubric = enrich_rubric_for_precision(
            parse_rubric(ms_text, 60.0),
            mark_scheme_text=ms_text,
            requested_max_marks=60.0,
        )
        q1b3 = rubric[0]
        self.assertEqual(q1b3.questionNumber, "1(B)(III)")
        self.assertEqual(q1b3.maxQuestionMarks, 2.0)
        self.assertEqual(len(q1b3.atomicPoints), 2)
        self.assertFalse(any(p.requirement.lower().strip() == "sodium sodium oxide" for p in q1b3.atomicPoints))

    def test_optional_candidate_pool_preserves_all_candidates_and_compacts_ledger_to_k_slots(self) -> None:
        """'Points that COULD get a mark' ('1 mark each to max 3' with 6 bullets) evaluates all 6, caps at 3, and compacts display chips."""
        criteria = (
            "1 mark each to max 3 ; "
            "• Makes sure data is consistent ; "
            "• Makes sure all data is up-to-date ; "
            "• Ensures every foreign key has a corresponding primary key ; "
            "• Prevents records from being added or deleted incorrectly ; "
            "• Cascading updates propagate across linked tables ; "
            "• Ensures queries return accurate and complete results"
        )
        item = decompose_rubric_item(RubricItem(questionNumber="2(B)", maxQuestionMarks=3.0, criteria=criteria))
        self.assertEqual(item.maxQuestionMarks, 3.0)
        self.assertEqual(item.maxSelectablePoints, 3)
        self.assertEqual((item.scoringMeta or {}).get("mode"), "optional_point_pool")
        # All 6 candidates preserved for AI evaluation (even after repeated budget audits)
        self.assertEqual(len(item.atomicPoints), 6)
        audited, _, _ = resolve_and_audit_rubric_mark_budget([item], requested_max_marks=3.0)
        self.assertEqual(len(audited[0].atomicPoints), 6)

        student_full = (
            "Referential integrity makes sure data is consistent, ensures every foreign key has a corresponding primary key, "
            "prevents records from being deleted incorrectly, and ensures queries return accurate results."
        )
        # Suppose AI matched 4 valid options out of 6: score MUST cap at 3/3 and show ONLY 3 green B1..B3 chips (0 red xB chips!)
        raw_four_matched = {
            "questionNumber": "2(B)",
            "marks": 4.0,
            "confidence": 0.96,
            "pointLedger": [
                {"pointId": "OPT1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "makes sure data is consistent", "rationale": "Consistent data"},
                {"pointId": "OPT2", "markCode": "B1", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "", "rationale": "Not stated"},
                {"pointId": "OPT3", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "every foreign key has a corresponding primary key", "rationale": "FK matches PK"},
                {"pointId": "OPT4", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "prevents records from being deleted incorrectly", "rationale": "Prevents invalid delete"},
                {"pointId": "OPT5", "markCode": "B1", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "", "rationale": "Not stated"},
                {"pointId": "OPT6", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "queries return accurate results", "rationale": "Accurate queries"},
            ],
        }
        fin_full, _ = finalize_question_breakdown_item(
            raw_row=raw_four_matched,
            context={"rubricItem": item, "studentAnswerEvidence": student_full, "answerSource": "question-heading"},
            full_student_text=student_full,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(fin_full.marks, 3.0)
        self.assertEqual(fin_full.maxQuestionMarks, 3.0)
        self.assertEqual(len(fin_full.pointLedger), 3)
        self.assertTrue(all(pt.awardedMarks == 1.0 for pt in fin_full.pointLedger))
        self.assertEqual(fin_full.missingPoints, [])

        # Partial 1/3 case: compacts to 3 display slots (1 awarded + 2 uncredited guidance slots, not 5 red badges!)
        student_one = "Referential integrity makes sure data is consistent."
        raw_one_matched = {
            "questionNumber": "2(B)",
            "marks": 1.0,
            "confidence": 0.93,
            "pointLedger": [
                {"pointId": "OPT1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "makes sure data is consistent", "rationale": "Consistent data"},
                *[{"pointId": f"OPT{i}", "markCode": "B1", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "", "rationale": "Not stated"} for i in range(2, 7)],
            ],
        }
        fin_partial, _ = finalize_question_breakdown_item(
            raw_row=raw_one_matched,
            context={"rubricItem": item, "studentAnswerEvidence": student_one, "answerSource": "question-heading"},
            full_student_text=student_one,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(fin_partial.marks, 1.0)
        self.assertEqual(fin_partial.maxQuestionMarks, 3.0)
        self.assertEqual(len(fin_partial.pointLedger), 3)
        self.assertEqual(sum(1 for p in fin_partial.pointLedger if p.awardedMarks > 0), 1)

    def test_threshold_rubrics_and_untouched_100_default_auto_resolution(self) -> None:
        """Threshold checklists ('Two correct for one mark, all four for two marks') and UI 100->60/75 resolution."""
        thresh_item = decompose_rubric_item(
            RubricItem(
                questionNumber="5(C)(I)",
                maxQuestionMarks=2.0,
                criteria="Two correct for one mark, all four for two marks: • ester linkage • side-chain methyl • OH group • NH2 group",
            )
        )
        self.assertEqual(len(thresh_item.atomicPoints), 2)
        self.assertEqual(sum(p.maxMarks for p in thresh_item.atomicPoints), 2.0)

        self.assertEqual(extract_declared_paper_max_marks("Cambridge International\nMaximum Mark: 60\n"), 60.0)
        self.assertEqual(extract_declared_paper_max_marks("The total mark for this paper is 75"), 75.0)

        edexcel_ms = """
Question | Scheme | Marks
1(a) | dy/dx = 3x^2 | M1 A1cao (2)
1(b) | y - 4 = 12(x - 2) | M1 A1 (2)
2(a) | z = 3 + 4i | B1 (1)
2(b) | |z| = 5 | M1 A1 (2)
""".strip()
        raw_ed = parse_rubric(edexcel_ms, 100.0)
        enr_ed = enrich_rubric_for_precision(raw_ed, mark_scheme_text=edexcel_ms, requested_max_marks=100.0)
        aud_ed, eff_max, _ = resolve_and_audit_rubric_mark_budget(enr_ed, requested_max_marks=100.0, mark_scheme_text=edexcel_ms)
        self.assertEqual(eff_max, 7.0)
        self.assertEqual(sum(r.maxQuestionMarks for r in aud_ed), 7.0)
        self.assertIn("A1CAO", [p.markCode.upper() for p in aud_ed[0].atomicPoints])


if __name__ == "__main__":
    unittest.main()
