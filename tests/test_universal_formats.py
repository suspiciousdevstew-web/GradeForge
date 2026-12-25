# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from pathlib import Path
import unittest

from gradeforge import __version__
from gradeforge.extraction import _clean_ruled_lines_and_margin_stamps
from gradeforge.handwriting_ocr import _resolve_rubric_question_label
from gradeforge.narrative import build_marker_engine_report_narrative, build_question_student_comment
from gradeforge.precision import (
    build_precision_question_contexts,
    compact_explanation_text,
    enrich_rubric_for_precision,
    evaluate_marking_confidence_and_revision,
    synchronize_prose_with_frozen_ledger,
)
from gradeforge.rubric import (
    detect_work_format_profile,
    grade_with_rules,
    is_holistic_criterion_rubric,
    map_student_answers_by_question,
    parse_rubric,
)
from gradeforge.schemas import BreakdownItem, ExtractedDocument, MarkingResult, PointDecision
from gradeforge.spatial_layout import annotate_spatial_page_ocr_layers, enrich_igcse_alevel_mark_codes


REPO_ROOT = Path(__file__).resolve().parent.parent


class UniversalFormatsAndConciseExplanationsV43Tests(unittest.TestCase):
    def test_version_bumped_to_4_3_0(self) -> None:
        self.assertEqual(__version__, "7.0.0")
        html = "\n".join(p.read_text(encoding="utf-8") for p in sorted((REPO_ROOT / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
        self.assertIn("GradeForge v7.0.0", html)
        self.assertGreaterEqual(html.count('data-i18n="officialFormatReminder"'), 2)
        self.assertIn('id="workFormatSelect"', html)
        self.assertIn('id="batchWorkFormatSelect"', html)
        self.assertIn('value="general_coursework"', html)

    def test_ap_college_board_scoring_guidelines_structure(self) -> None:
        ap_scheme = """
        AP® Calculus AB/BC 2024 Scoring Guidelines
        Part A (AB or BC): Graphing calculator required
        Question 1
        9 points
        General Scoring Notes
        Answers (numeric or algebraic) need not be simplified.
        Model Solution | Scoring
        (a) C'(5) ≈ (69 - 85) / (7 - 3) = -4 | Estimate with supporting work | 1 point
        | Units (degrees Celsius per minute) | 1 point
        Scoring notes:
        • Difference quotient must use values from table.
        Total for part (a) | 2 points
        (b) Left Riemann sum = 3(100) + 4(85) + 5(69) = 985 | Form of left Riemann sum | 1 point
        | Estimate 985/12 | 1 point
        | Interpretation of average temperature on t=0 to t=12 | 1 point
        Total for part (b) 3 points
        (c) C(20) = 55 + integral_12^20 C'(t) dt = 40.329 | Integral | 1 point
        | Uses initial condition C(12)=55 | 1 point
        | Answer 40.329 | 1 point
        Total for part (c) 3 points
        (d) C''(t) > 0 on 12 < t < 20 so rate is increasing | Answer with reason | 1 point
        Total for part (d) 1 point
        Total for question 1 9 points
        """
        items = parse_rubric(ap_scheme, max_marks=9.0)
        q_map = {it.questionNumber: it.maxQuestionMarks for it in items}
        self.assertEqual(q_map, {"1(A)": 2.0, "1(B)": 3.0, "1(C)": 3.0, "1(D)": 1.0})
        self.assertAlmostEqual(sum(q_map.values()), 9.0)

        enriched = enrich_rubric_for_precision(items)
        by_q = {it.questionNumber: it for it in enriched}
        self.assertEqual(len(by_q["1(A)"].atomicPoints), 2)
        self.assertEqual(len(by_q["1(B)"].atomicPoints), 3)

        prof = detect_work_format_profile(ap_scheme)
        self.assertTrue(prof["isOfficialFormat"])
        self.assertEqual(prof["detectedFormat"], "ap_college_board")

    def test_aqa_five_column_mark_scheme_with_r1_e1_a1f_and_paper_total_guard(self) -> None:
        aqa_scheme = """
        MARK SCHEME – A-LEVEL MATHEMATICS – 7357/1 – SPECIMEN
        Mark scheme instructions to examiners
        General principles apply.
        Q | Marking Instructions | AO | Marks | Typical Solution
        4(a) | Demonstrates p(-3) = 0 | AO1.1b | B1 | p(-3) = -54 + 63 - 6 - 3 = 0
        | Constructs rigorous mathematical proof concluding x+3 is a factor | AO2.1 | R1 | Therefore x + 3 is a factor
        (b) | Factorises numerator and denominator | AO1.1a | M1 | (x+3)(2x+1)(x-1)
        | Finds second factor in numerator | AO1.1b | A1 | (2x+1)(x-1)
        | Obtains solution with domain restriction | AO1.1b | A1F | (2x+1)/(2x-1), x != +-1/2
        | Gives valid criticism of model assumption | AO3.5b | E1 | Mass will not decrease indefinitely
        Total | 6 | | |
        TOTAL | 100 | | |
        """
        items = parse_rubric(aqa_scheme, max_marks=6.0)
        q_map = {it.questionNumber: it.maxQuestionMarks for it in items}
        self.assertEqual(q_map, {"4(A)": 2.0, "4(B)": 4.0})
        self.assertAlmostEqual(sum(q_map.values()), 6.0)

        enriched = enrich_rubric_for_precision(items)
        codes_4a = [pt.markCode for pt in enriched[0].atomicPoints]
        codes_4b = [pt.markCode for pt in enriched[1].atomicPoints]
        self.assertEqual(codes_4a, ["B1", "R1"])
        self.assertEqual(codes_4b, ["M1", "A1", "A1F", "E1"])

    def test_ib_diploma_method2_alternative_not_double_counted(self) -> None:
        ib_scheme = """
        International Baccalaureate Diploma Programme Markscheme
        1. (a) METHOD 1
        use of double-angle identity M1
        (M1) for valid substitution
        correct simplification A1
        METHOD 2
        complex exponential form M1
        algebraic expansion M1
        final trigonometric form A1
        [3 marks]
        """
        items = parse_rubric(ib_scheme, max_marks=3.0)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].questionNumber, "1(A)")
        self.assertAlmostEqual(items[0].maxQuestionMarks, 3.0)
        self.assertIn("Alternative method:", items[0].criteria)

    def test_chinese_gaokao_grids_per_item_marks_and_cumulative_leader_scores(self) -> None:
        raw_gaokao = _clean_ruled_lines_and_margin_stamps(
            """
            永州市2024年高考第二次模拟考试 数学参考答案及评分标准
            一、选择题：本大题共4小题，每小题5分，共20分．
            题号 1 2 3 4
            答案 C A B D
            二、多项选择题：本题共2小题，每小题5分，共10分．
            题号 5 6
            答案 BCD AD
            三、填空题：本大题共2小题，每小题5分，共10分．
            7． -4/3
            8． 1785
            部分小题提示解析：
            4．解：由函数对称性可得 a=128, b=16，故选 D．
            8．解：由累加法可得 a_240 = 1785．
            四、解答题：本大题共22分．
            9．解析：
            （1）当 n=1 时，a_1 = 2 ........................................1 分
            当 n>=2 时，a_n / a_{n-1} = 2 ..................................3 分
            所以 a_n = 2^n .................................................5 分
            （2）分组求和得 b_n 表达式 .....................................6 分
            代入等比数列求和公式 ...........................................8 分
            化简得 T_{2n} 最终结果 ........................................10 分
            """
        )
        items = parse_rubric(raw_gaokao, max_marks=50.0)
        q_map = {it.questionNumber: it.maxQuestionMarks for it in items}
        self.assertEqual(
            q_map,
            {
                "1": 5.0,
                "2": 5.0,
                "3": 5.0,
                "4": 5.0,
                "5": 5.0,
                "6": 5.0,
                "7": 5.0,
                "8": 5.0,
                "9(1)": 5.0,
                "9(2)": 5.0,
            },
        )
        self.assertAlmostEqual(sum(q_map.values()), 50.0)
        q4_item = next(it for it in items if it.questionNumber == "4")
        self.assertIn("a=128", q4_item.criteria)

        enriched = enrich_rubric_for_precision(items)
        q9_1 = next(it for it in enriched if it.questionNumber == "9(1)")
        q9_2 = next(it for it in enriched if it.questionNumber == "9(2)")
        self.assertAlmostEqual(sum(pt.maxMarks for pt in q9_1.atomicPoints), 5.0)
        self.assertAlmostEqual(sum(pt.maxMarks for pt in q9_2.atomicPoints), 5.0)

    def test_university_homework_and_analytic_percentage_essay_rubric(self) -> None:
        hw_scheme = """
        Problem 1 (6 pts): Prove that f(x) = x^3 + x is strictly increasing on R.
        Exercise 2 [4 points]: Compute det(A) for A = [[2, 1], [3, 5]].
        Task 3 (/5): Solve dy/dx = 2xy with y(0) = 3.
        """
        hw_items = parse_rubric(hw_scheme, max_marks=15.0)
        self.assertEqual([(i.questionNumber, i.maxQuestionMarks) for i in hw_items], [("1", 6.0), ("2", 4.0), ("3", 5.0)])

        student_hw = """
        Problem 1: f'(x) = 3x^2 + 1 > 0 for all real x, so f is strictly increasing.
        Exercise 2: det(A) = 2*5 - 1*3 = 7.
        Task 3: dy/y = 2x dx => ln|y| = x^2 + C => y = 3e^(x^2).
        """
        mapped = map_student_answers_by_question(student_hw, hw_items)
        self.assertIn("3x^2 + 1", mapped["1"][0])
        self.assertIn("det(A)", mapped["2"][0])
        self.assertIn("3e^(x^2)", mapped["3"][0])

        # Analytic essay rubric table using percentage weights + holistic routing
        essay_rubric_md = """
        | Criterion | Descriptor | Weight |
        | --- | --- | --- |
        | Thesis & Claim | Presents a defensible, specific thesis responding to the prompt | 20% |
        | Evidence & Analysis | Integrates textual evidence and explains how it supports the argument | 50% |
        | Organization & Style | Maintains coherent paragraph transitions and precise academic register | 30% |
        """
        essay_items = parse_rubric(essay_rubric_md, max_marks=50.0)
        self.assertEqual(
            [(it.questionNumber, it.maxQuestionMarks) for it in essay_items],
            [("Thesis & Claim", 10.0), ("Evidence & Analysis", 25.0), ("Organization & Style", 15.0)],
        )
        self.assertTrue(is_holistic_criterion_rubric(essay_items))

        essay_text = (
            "Industrial urbanization fundamentally reshaped nineteenth-century civic infrastructure by forcing "
            "municipalities to build public sanitation networks. Parliamentary cholera reports from 1854 demonstrate "
            "that waterborne transmission evidence directly catalyzed Joseph Bazalgette's embankment sewer system."
        )
        enriched_essay = enrich_rubric_for_precision(essay_items)
        contexts = build_precision_question_contexts(
            rubric=enriched_essay,
            student_text=essay_text,
            marker_specs_text="",
            manual_context="",
            subject="Humanities",
            memory_rows=[],
        )
        self.assertEqual(len(contexts), 3)
        for ctx in contexts:
            self.assertIn("Bazalgette", ctx["studentAnswerEvidence"])
            self.assertFalse(ctx["deterministicSignals"]["answerIsBlank"])

        # Ensure fake M1/A1/B1 mark codes are NOT synthesized onto holistic / general coursework results
        dummy_res = MarkingResult(
            totalAwarded=42.0,
            maxMarks=50.0,
            breakdown=[
                BreakdownItem(
                    questionNumber=it.questionNumber,
                    marks=it.maxQuestionMarks - 2.0,
                    maxQuestionMarks=it.maxQuestionMarks,
                    reasoning="Clear argument.",
                    pointLedger=[
                        PointDecision(
                            pointId="P1",
                            markCode="",
                            requirement=it.criteria,
                            status="partial",
                            awardedMarks=it.maxQuestionMarks - 2.0,
                            maxMarks=it.maxQuestionMarks,
                        )
                    ],
                )
                for it in enriched_essay
            ],
            overallFeedback="Strong essay.",
            engine="test-precision",
            rubric=enriched_essay,
        )
        synthesized = enrich_igcse_alevel_mark_codes(dummy_res, exam_board="auto", subject="Humanities")
        self.assertFalse(synthesized)
        self.assertTrue(all(pt.markCode == "" for row in dummy_res.breakdown for pt in row.pointLedger))

    def test_digital_typed_and_notebook_submissions_never_locked_out_as_printed_stems(self) -> None:
        # 1. Digital typed submission (essay / LaTeX solution / Python code with arr[3])
        typed_lines = [
            {"text": "1. Let f(x) = x^2 + 3x. Differentiating gives f'(x) = 2x + 3.", "x": 0.10, "y": 0.10, "w": 0.72, "h": 0.022, "words": []},
            {"text": "def solve(arr): return arr[3]", "x": 0.10, "y": 0.16, "w": 0.45, "h": 0.022, "words": []},
            {"text": "Therefore the stationary point is at x = -1.5.", "x": 0.10, "y": 0.22, "w": 0.58, "h": 0.022, "words": []},
        ]
        classified_typed = annotate_spatial_page_ocr_layers(
            typed_lines,
            top_printed_cutoff_y=0.0,
            is_digital_typed_submission=True,
        )
        self.assertEqual([ln["ocrLayer"] for ln in classified_typed], ["student_answer", "student_answer", "student_answer"])
        self.assertTrue(all(not ln["isPrintedQuestion"] for ln in classified_typed))

        # 2. Pure handwritten notebook page without booklet cutoff/badges
        notebook_lines = [
            {"text": "1. dy/dx = 3x^2 - 6x = 0", "x": 0.12, "y": 0.11, "w": 0.48, "h": 0.025, "words": []},
            {"text": "x(3x - 6) = 0 => x = 0 or x = 2", "x": 0.12, "y": 0.17, "w": 0.52, "h": 0.025, "words": []},
        ]
        classified_nb = annotate_spatial_page_ocr_layers(
            notebook_lines,
            top_printed_cutoff_y=0.0,
            is_digital_typed_submission=False,
        )
        self.assertEqual([ln["ocrLayer"] for ln in classified_nb], ["student_answer", "student_answer"])

        # 3. CJK & coursework label resolution in multimodal OCR
        norm_map = {"171": "17(1)", "172": "17(2)", "1a": "1(A)", "论点与立意": "论点与立意"}
        self.assertEqual(_resolve_rubric_question_label("第17题（1）", norm_to_canonical=norm_map), "17(1)")
        self.assertEqual(_resolve_rubric_question_label("Problem 1(a)", norm_to_canonical=norm_map), "1(A)")
        self.assertEqual(_resolve_rubric_question_label("论点与立意", norm_to_canonical=norm_map), "论点与立意")

    def test_official_format_reminder_emitted_as_benign_notice_without_triggering_revision(self) -> None:
        student_doc = ExtractedDocument(
            fileName="hw.txt",
            role="student_paper",
            text="Problem 1: v = u + at = 4 + 2(5) = 14 m/s.",
            extractionMethod="plain-text",
            characterCount=42,
            wordCount=11,
        )
        scheme_doc = ExtractedDocument(
            fileName="rubric.txt",
            role="mark_scheme",
            text="Problem 1 (4 pts): Use v = u + at to obtain 14 m/s.",
            extractionMethod="plain-text",
            characterCount=51,
            wordCount=12,
        )
        rule_res = grade_with_rules(
            student_documents=[student_doc],
            mark_scheme_document=scheme_doc,
            marker_specs_document=None,
            max_marks=4.0,
            subject="Sciences",
        )
        self.assertTrue(any("Universal Format Reminder:" in w for w in rule_res.warnings))

        # Verify precision confidence evaluator treats EN & ZH reminders as benign (never forcing human revision!)
        high_conf_rows = [
            BreakdownItem(
                questionNumber="1",
                marks=4.0,
                maxQuestionMarks=4.0,
                reasoning="Full marks (4/4).",
                confidence=0.95,
            )
        ]
        for reminder in (
            "Universal Format Reminder: Compatible universal grading applied. Uploading in official exam-board paper and mark-scheme format is recommended whenever available for peak precision.",
            "通用格式提示：已启用全题型兼容批改模式。若有官方标准试卷与评分标准（Mark Scheme）格式，推荐优先按官方格式上传以获得最高采分点对齐精度。",
        ):
            canton = evaluate_marking_confidence_and_revision(
                breakdown=high_conf_rows,
                warnings=[reminder],
                engine="precision-ai-v4",
            )
            self.assertFalse(canton["definitelyNeedsHumanRevision"])
            self.assertEqual(canton["humanRevisionWarnings"], [])

    def test_concise_explanations_eliminate_duplicate_badges_float_tails_and_walls_of_text(self) -> None:
        # Exact pathological Q6(D) case from user's screenshot
        noisy_ledger = [
            PointDecision(
                pointId="M1",
                markCode="M1",
                requirement="58 ; arctan 13 =1.5019... or 86.05... or ; 4 ; 13 ; 4 ; arctan 13 =0.068856... o",
                status="not_awarded",
                awardedMarks=0.0,
                maxMarks=1.0,
            ),
            PointDecision(
                pointId="A1",
                markCode="A1",
                requirement="1.502 or 86.1°",
                status="not_awarded",
                awardedMarks=0.0,
                maxMarks=1.0,
                dependencyNote="[Revoked: SymPy mismatch: Symbolic difference != 0 (1.50200000000000 vs 502)]",
            ),
        ]
        reasoning, student_comment = synchronize_prose_with_frozen_ledger(
            raw_reasoning="",
            raw_student_comment=" stale comment ",
            ledger=noisy_ledger,
            marks=0.0,
            max_q=2.0,
            ledger_changed=True,
        )
        self.assertNotIn("M1 [M1]", reasoning)
        self.assertNotIn("A1 [A1]", reasoning)
        self.assertNotIn("from frozen point ledger", reasoning)
        self.assertNotIn("1.50200000000000", reasoning)
        self.assertNotIn("Symbolic difference != 0", reasoning)
        self.assertNotIn("; 4 ; 13", reasoning)
        self.assertLessEqual(len(reasoning.split()), 28)
        self.assertEqual(student_comment, "")

        # Verify ZH & EN student comments stay crisp without '本题暂未得分...请重点复习并补充：[M1] 58 ;'
        row_zero = BreakdownItem(
            questionNumber="6(D)",
            marks=0.0,
            maxQuestionMarks=2.0,
            reasoning=reasoning,
            missingPoints=["58 ; arctan 13 = 1.502 ; 4 ; 13 ;"],
            pointLedger=noisy_ledger,
        )
        zh_comment = build_question_student_comment(row_zero, language="zh")
        en_comment = build_question_student_comment(row_zero, language="en")
        self.assertNotIn("58 ;", zh_comment)
        self.assertNotIn("请重点复习并补充", zh_comment)
        self.assertLessEqual(len(zh_comment), 52)
        self.assertLessEqual(len(en_comment.split()), 16)

        # Verify verbose 90-word LLM output is compacted to <= 32 words and <= 2 sentences
        bloated = (
            "Based on the mark scheme and looking at the student's work, let's evaluate each point carefully. "
            "The student correctly differentiated y = 9/x to obtain dy/dx = -9/x^2 and found the normal gradient t^2, earning M1. "
            "However, when substituting the point P(3t, 3/t) into the normal equation, the student wrote +3t^4 instead of -3t^4 on the right-hand side, losing A1. "
            "Furthermore, we should note that careful algebraic sign checking is always helpful in parametric coordinate geometry questions."
        )
        compacted = compact_explanation_text(bloated, max_words=30, max_sentences=2)
        self.assertLessEqual(len(compacted.split()), 34)
        self.assertNotIn("Based on the mark scheme", compacted)
        self.assertNotIn("Furthermore", compacted)

        # Verify fallback marker report uses 1 short single-line note per question
        rep = build_marker_engine_report_narrative(
            result=MarkingResult(
                totalAwarded=0.0,
                maxMarks=2.0,
                breakdown=[row_zero],
                overallFeedback="Concise check.",
                engine="precision-ai-v4",
            ),
            subject="Mathematics",
            report_language="en",
        )
        self.assertIn("Q6(D) (0/2):", rep)
        self.assertNotIn("no verbatim evidence credited", rep)


if __name__ == "__main__":
    unittest.main()
