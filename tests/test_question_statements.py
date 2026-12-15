# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import unittest
from pathlib import Path

from gradeforge import __version__
from gradeforge.answer_router import (
    classify_page_lines_question_vs_answer_with_ai,
    route_and_verify_student_answers_with_ai,
)
from gradeforge.extraction import UploadedDocument, extract_document
from gradeforge.generative_ai import grade_with_gpt_precision, parse_json_object
from gradeforge.precision import (
    _extract_student_quote_math_candidates,
    _extract_target_math_candidates,
)
from gradeforge.rubric import grade_with_rules, parse_rubric
from gradeforge.schemas import BreakdownItem, ExtractedDocument, MarkingResult, PointDecision, RubricItem
from gradeforge.spatial_layout import align_breakdown_to_spatial_pages, extract_spatial_pages
from gradeforge.symbolic_verifier import enforce_cso_proof_gate, verify_mathematical_equivalence
from gradeforge.workflow import (
    _build_image_student_docs_from_spatial_pages,
    build_multimodal_pages_meta,
    sync_student_docs_from_spatial_pages,
)


class TestV42QuestionStatementAndP3Fixes(unittest.TestCase):
    def test_version_is_4_2_0_or_later(self) -> None:
        parts = tuple(int(p) for p in __version__.split(".")[:3])
        self.assertGreaterEqual(parts, (4, 2, 0))

    def test_edexcel_2022_mark_scheme_preamble_and_post_table_notes_zero_phantoms(self) -> None:
        ms_path = Path("/Users/stevensuper/Desktop/June 2022 MS (1).pdf")
        if ms_path.exists():
            ms_doc = extract_document(
                UploadedDocument(
                    role="mark_scheme",
                    file_name=ms_path.name,
                    content_type="application/pdf",
                    data=ms_path.read_bytes(),
                )
            )
            items = parse_rubric(ms_doc.text, 75.0)
            q_nums = [it.questionNumber for it in items]
            self.assertEqual(round(sum(it.maxQuestionMarks for it in items), 2), 75.0)
            self.assertEqual(
                q_nums,
                [
                    "1(A)", "1(B)",
                    "2(A)", "2(B)", "2(C)",
                    "3(A)", "3(B)",
                    "4(A)", "4(B)", "4(C)",
                    "5(A)", "5(B)", "5(C)",
                    "6(A)", "6(B)", "6(C)", "6(D)",
                    "7(A)", "7(B)",
                    "8(A)", "8(B)", "8(C)",
                    "9(A)", "9(B)",
                ],
            )
            for phantom in ("2(I)", "2(II)", "4", "7", "7(C)", "10", "10(B)", "10(C)", "10(D)"):
                self.assertNotIn(phantom, q_nums)
        else:
            synthetic_2022_ms = (
                "PEARSON EDEXCEL IAL MATHEMATICS\n"
                "General Instructions for Marking\n"
                "1. The total number of marks for the paper is 75.\n"
                "2. The Edexcel Mathematics mark schemes use the following types of marks:\n"
                "(i) should have the correct number of terms\n"
                "(ii) be dimensionally correct\n"
                "4. All A marks are 'correct answer only' (cao.).\n"
                "7. Ignore wrong working following a correct answer.\n"
                "Question ; Number | Scheme | Marks\n"
                "1(a) | dy/dx = 18(3x-2)^5 | M1A1\n"
                "| | (2)\n"
                "(b) | 3x - 54y + 53 = 0 | M1 ; M1 ; dM1 ; A1\n"
                "| | (4)\n"
                "| | (6 marks)\n"
                "(a)\n"
                "M1 Applies the chain rule\n"
                "2\n"
                "(b)\n"
                "A1 3x - 54y + 53 = 0\n"
            )
            items = parse_rubric(synthetic_2022_ms, 6.0)
            self.assertEqual([it.questionNumber for it in items], ["1(A)", "1(B)"])
            self.assertEqual(sum(it.maxQuestionMarks for it in items), 6.0)

    def test_printed_statement_never_reinjected_and_single_q1_never_marks_q2_zero(self) -> None:
        # 1. Blank page with ONLY printed question lines must produce empty student_docs text (zero prompt leakage)
        blank_q1_page = {
            "pageNumber": 1,
            "sourcePage": 1,
            "fileName": "q1_only.pdf",
            "spreadSide": "",
            "width": 1000,
            "height": 1400,
            "isCoverPage": False,
            "isBlankContinuation": False,
            "explicitMainQuestion": 1,
            "continuedQuestion": None,
            "topPrintedCutoffY": 0.36,
            "pngBytes": b"fake-png",
            "lines": [
                {"page": 1, "lineIndex": 1, "x": 0.10, "y": 0.12, "w": 0.60, "h": 0.02, "text": "第1题 Item 1 Edexcel IAL WMA13 P3 May 2022 · Q1", "ocrLayer": "printed_question", "isPrintedQuestion": True},
                {"page": 1, "lineIndex": 2, "x": 0.10, "y": 0.18, "w": 0.55, "h": 0.02, "text": "The curve C has equation y = (3x - 2)^6", "ocrLayer": "printed_question", "isPrintedQuestion": True},
                {"page": 1, "lineIndex": 3, "x": 0.10, "y": 0.24, "w": 0.45, "h": 0.02, "text": "(a) Find dy/dx [2]", "ocrLayer": "printed_question", "isPrintedQuestion": True},
            ],
        }
        up = UploadedDocument(role="student_paper", file_name="q1_only.pdf", content_type="application/pdf", data=b"%PDF")
        docs = _build_image_student_docs_from_spatial_pages([up], [blank_q1_page])
        sync_student_docs_from_spatial_pages(docs, [blank_q1_page])
        self.assertEqual(docs[0].text, "")

        # 2. Single-question Q1 worksheet uploaded against a 4-main-question Mark Scheme auto-scopes to Q1 only
        q1_answered_page = dict(blank_q1_page)
        q1_answered_page["lines"] = [
            *blank_q1_page["lines"],
            {"page": 1, "lineIndex": 4, "x": 0.12, "y": 0.44, "w": 0.48, "h": 0.03, "text": "a) dy/dx = 18(3x - 2)^5", "ocrLayer": "student_answer", "isPrintedQuestion": False},
            {"page": 1, "lineIndex": 5, "x": 0.12, "y": 0.54, "w": 0.52, "h": 0.03, "text": "b) 3x - 54y + 53 = 0", "ocrLayer": "student_answer", "isPrintedQuestion": False},
        ]
        pages_meta = build_multimodal_pages_meta([q1_answered_page])
        self.assertNotIn("The curve C has equation", pages_meta[0]["pageText"])
        self.assertIn("18(3x - 2)^5", pages_meta[0]["pageText"])

        full_scheme = ExtractedDocument(
            role="mark_scheme",
            fileName="ms.txt",
            contentType="text/plain",
            text=(
                "Question Number | Scheme | Marks\n"
                "1(a) | dy/dx = 18(3x-2)^5 | M1A1\n"
                "| | (2)\n"
                "(b) | 3x - 54y + 53 = 0 | M1 M1 dM1 A1\n"
                "| | (4)\n"
                "2(a) | fg(5) = 2/11 | M1 A1\n"
                "| | (2)\n"
                "3(a) | 3/2 ln(3x^2+k) + C | M1 A1\n"
                "| | (2)\n"
                "4(a) | log N = 3.08 + 0.154t | M1 A1\n"
                "| | (2)\n"
            ),
            charCount=240,
            wordCount=45,
            pageCount=1,
        )
        stu_docs = _build_image_student_docs_from_spatial_pages([up], [q1_answered_page])

        def _fake_call_api_chat(prompt: str, **kwargs: object) -> tuple[str, dict]:
            if "printedQuestionLineIds" in prompt:
                return json.dumps({
                    "pages": [{
                        "pageNumber": 1,
                        "printedQuestionLineIds": ["P1.L0", "P1.L1", "P1.L2"],
                        "crossedOutLineIds": [],
                        "studentAnswerGroups": [
                            {"questionNumber": "1(A)", "lineIds": ["P1.L3"]},
                            {"questionNumber": "1(B)", "lineIds": ["P1.L4"]},
                        ],
                    }]
                }), {"usage": {}}
            if "trueQuestions" in prompt:
                return json.dumps({"segments": []}), {"usage": {}}
            return json.dumps({
                "breakdown": [
                    {
                        "questionNumber": "1(A)",
                        "marks": 2.0,
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "dy/dx = 18(3x - 2)^5", "rationale": "Chain rule"},
                            {"pointId": "P2", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "dy/dx = 18(3x - 2)^5", "rationale": "Correct derivative"},
                        ],
                        "reasoning": "Full marks.",
                    },
                    {
                        "questionNumber": "1(B)",
                        "marks": 4.0,
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3x - 54y + 53 = 0", "rationale": "Gradient"},
                            {"pointId": "P2", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3x - 54y + 53 = 0", "rationale": "Normal"},
                            {"pointId": "P3", "markCode": "DM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3x - 54y + 53 = 0", "rationale": "Line"},
                            {"pointId": "P4", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3x - 54y + 53 = 0", "rationale": "Exact form"},
                        ],
                        "reasoning": "Full marks.",
                    },
                ],
                "overallFeedback": "Great work on Q1.",
            }), {"usage": {}}

        verifier_res = grade_with_rules(
            student_documents=stu_docs,
            mark_scheme_document=full_scheme,
            marker_specs_document=None,
            max_marks=75.0,
            subject="Mathematics",
        )
        res = grade_with_gpt_precision(
            provider={"provider": "deepseek", "model": "deepseek-reasoner", "apiKey": "sk-test"},
            student_documents=stu_docs,
            mark_scheme_document=full_scheme,
            marker_specs_document=None,
            question_paper_document=None,
            student_page_images=[],
            student_pages_meta=pages_meta,
            max_marks=75.0,
            expected_total_score=None,
            subject="Mathematics",
            heuristics=[],
            manual_context="",
            report_language="en",
            precision_options=None,
            verifier_result=verifier_res,
            base_warnings=[],
            api_caller=_fake_call_api_chat,
        )
        self.assertEqual([b.questionNumber for b in res.breakdown], ["1(A)", "1(B)"])
        self.assertEqual(res.maxMarks, 6.0)
        self.assertEqual(res.totalAwarded, 6.0)

        # 3. Even if an unattempted Q2 breakdown row exists on a Q1-only spatial page, it NEVER anchors onto Page 1!
        res_extra = MarkingResult(
            subject="Mathematics",
            totalAwarded=2.0,
            maxMarks=4.0,
            engine="test",
            overallFeedback="ok",
            rubric=[
                RubricItem(questionNumber="1(A)", maxQuestionMarks=2.0, criteria="18(3x-2)^5"),
                RubricItem(questionNumber="2(A)", maxQuestionMarks=2.0, criteria="2/11"),
            ],
            breakdown=[
                BreakdownItem(questionNumber="1(A)", marks=2.0, maxQuestionMarks=2.0, reasoning="ok", scannedAnswer="a) dy/dx = 18(3x - 2)^5", confidence=0.95),
                BreakdownItem(questionNumber="2(A)", marks=0.0, maxQuestionMarks=2.0, reasoning="unanswered", scannedAnswer="", confidence=0.95),
            ],
        )
        align_breakdown_to_spatial_pages(res_extra, [q1_answered_page], subject="Mathematics")
        self.assertEqual(res_extra.breakdown[0].anchorPage, 1)
        self.assertIsNone(res_extra.breakdown[1].anchorPage)

    def test_hard_page_main_question_lock_blocks_cross_question_hijack(self) -> None:
        rubric = [
            RubricItem(questionNumber="4(A)", maxQuestionMarks=2.0, criteria="log N = 3.08 + 0.154t"),
            RubricItem(questionNumber="6(A)", maxQuestionMarks=4.0, criteria="f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^{1/2}"),
        ]
        pages_meta = [
            {
                "pageNumber": 8,
                "globalIndex": 8,
                "explicitMainQuestion": 6,
                "topPrintedCutoffY": 0.45,
                "pageText": "f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^{1/2}",
                "lines": [
                    {"lineIndex": 1, "x": 0.12, "y": 0.65, "w": 0.5, "h": 0.03, "text": "f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^{1/2}", "ocrLayer": "student_answer", "isPrintedQuestion": False},
                ],
            }
        ]
        bad_cls_json = json.dumps({
            "pages": [{
                "pageNumber": 8,
                "printedQuestionLineIds": [],
                "crossedOutLineIds": [],
                "studentAnswerGroups": [{"questionNumber": "4(A)", "lineIds": ["P8.L0"]}],
            }]
        })
        mapped, _stems, _pgs, _tel = classify_page_lines_question_vs_answer_with_ai(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Mathematics",
            api_caller=lambda *a, **kw: (bad_cls_json, {"usage": {}}),
            parse_json_fn=parse_json_object,
        )
        self.assertNotIn("4(A)", mapped)

        prov_map = {"6(A)": ("f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^{1/2}", "question-heading")}
        bad_route_json = json.dumps({
            "segments": [{"segmentId": "S1", "isPrintedPromptOnly": False, "trueQuestions": ["4(A)"], "reason": "wrong"}]
        })
        rebuilt, _, _ = route_and_verify_student_answers_with_ai(
            rubric=rubric,
            mapped_answers=prov_map,
            raw_student_text="f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^{1/2}",
            detected_stems={},
            pages_meta=pages_meta,
            subject="Mathematics",
            api_caller=lambda *a, **kw: (bad_route_json, {"usage": {}}),
            parse_json_fn=parse_json_object,
        )
        self.assertIn("6(A)", rebuilt)
        self.assertNotIn("4(A)", rebuilt)

    def test_sympy_parity_plus_minus_units_awrt_rejected_roots_and_cso_scoping(self) -> None:
        cases = [
            ("dy/dx = 18(3x - 2)^5", "(=18(3x-2)^5)"),
            ("f^{-1}(x) = (5 - 2x)/(3x + 1)", "f-1(x) = (5-2x)/(3x+1)"),
            ("a = (1 ± √33)/8", "(a =) (1 ± √33)/8"),
            ("f'(x) = 10(5x^2 + 9x - 2)/(4x + 9)^{1/2}", "10(5x^2 + 9x - 2)/(4x + 9)^{1/2}"),
            ("3cosec^2 2θ - 13cosec 2θ - 10 = 0", "3cosec^2 2θ - 13cosec 2θ - 10 = 0"),
            ("cosec 2θ = 5, -2/3 (舍去)", "cosec 2θ = 5"),
            ("e^{t - 10}", "9e^{-0.75t} = e^{t - 10}"),
            ("v = 11.89 m s^{-1}", "awrt 11.9 (ms-1)"),
            ("12t - e^{t - 10} + 16e^{-0.75t}", "12t - e^{(t-10)} + 16e^{-0.75t}"),
        ]
        for s_quote, req in cases:
            s_cands = _extract_student_quote_math_candidates(s_quote)
            t_cands = _extract_target_math_candidates(req)
            eqs = [verify_mathematical_equivalence(sc, tc, allow_decimal_rounding=True) for sc in s_cands for tc in t_cands]
            parsed = [r for r in eqs if r.parsed_ok and r.equivalent is not None]
            would_revoke = bool(parsed and not any(r.equivalent is True for r in parsed))
            self.assertFalse(would_revoke, f"Unexpected SymPy revocation for {s_quote!r} vs {req!r}")

        pm_set_eq = verify_mathematical_equivalence("a = (1 ± √33)/8", "{(1 - sqrt(33))/8, (1 + sqrt(33))/8}")
        self.assertTrue(pm_set_eq.equivalent)

        unit_eq = verify_mathematical_equivalence("v = 11.89 m s^{-1}", "awrt 11.9 (ms-1)", allow_decimal_rounding=True)
        self.assertTrue(unit_eq.equivalent)

        ledger = [
            PointDecision(
                pointId="P4",
                markCode="A1*",
                markType="A",
                requirement="3cosec^2 2θ - 13cosec 2θ - 10 = 0",
                status="awarded",
                awardedMarks=1.0,
                maxMarks=1.0,
            )
        ]
        g3 = enforce_cso_proof_gate(
            ledger,
            student_evidence="5a - 1 = (2a - 1)(3 + 2a)\n4a^2 - a - 2 = 0",
            question_stem="",
            rubric_criteria="[Shared preamble: cso - correct solution only]\nA1*",
            q_num="7(B)",
        )
        self.assertIsNone(g3)
        self.assertEqual(ledger[0].awardedMarks, 1.0)

    def test_real_scanned_document_2_p3_packet_all_14_sheets_if_present(self) -> None:
        sc_path = Path("/Users/stevensuper/Desktop/Scanned Document 2.pdf")
        if not sc_path.exists():
            self.skipTest("Local Scanned Document 2.pdf not present in CI")
        pages = extract_spatial_pages(
            [
                UploadedDocument(
                    role="student_paper",
                    file_name=sc_path.name,
                    content_type="application/pdf",
                    data=sc_path.read_bytes(),
                )
            ]
        )
        self.assertEqual(len(pages), 14)
        for active_idx in (0, 1, 2, 3, 5, 7, 8, 9, 10, 11, 12, 13):
            self.assertFalse(pages[active_idx]["isBlankContinuation"], f"Page {active_idx+1} falsely marked blank!")
            stu_lines = [ln for ln in pages[active_idx]["lines"] if ln.get("ocrLayer") == "student_answer" and not ln.get("isCrossedOut")]
            self.assertGreaterEqual(len(stu_lines), 3, f"Page {active_idx+1} lost student handwriting lines!")
        self.assertTrue(pages[4]["isBlankContinuation"])
        self.assertTrue(pages[6]["isBlankContinuation"])
        eff_mains = [p.get("explicitMainQuestion") or p.get("continuedQuestion") for p in pages]
        self.assertEqual(eff_mains, [1, 2, 3, 4, 4, 5, 5, 6, 6, 7, 8, 8, 9, 9])


if __name__ == "__main__":
    unittest.main()
