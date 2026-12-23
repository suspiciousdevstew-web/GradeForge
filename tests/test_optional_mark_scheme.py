# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import asyncio
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.datastructures import Headers, UploadFile

from gradeforge.auto_scheme import (
    detect_paper_exam_board,
    extract_paper_problem_context,
    synthesize_autonomous_mark_scheme,
)
from gradeforge.batch import run_batch_marking
from gradeforge.extraction import UploadedDocument
from gradeforge.gen_json_repair import parse_json_object
from gradeforge.precision_prose import _BENIGN_PIPELINE_WARNING_RE
from gradeforge.schemas import ExtractedDocument
from gradeforge.server import app, batch_mark_sync, mark_paper_sync
from gradeforge.workflow import run_marking_workflow


ROOT_DIR = Path(__file__).resolve().parent.parent


class OptionalMarkSchemeTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["GRADEFORGE_KEYCHAIN_BACKEND"] = "memory"

    def test_edexcel_ai_synthesis_reads_printed_total_and_codes(self) -> None:
        qp_doc = ExtractedDocument(
            role="question_paper",
            fileName="edexcel_p3_q1.txt",
            text=(
                "1. Figure 2 shows a sketch of y = |2 - 4 ln(x + 1)|, x > k.\n"
                "(a) State the value of k. [1]\n"
                "(b) Find the exact x coordinate of B. [3]\n"
                "(c) Using algebra, solve |2 - 4 ln(x + 1)| > 3. [5]\n"
                "(Total for Question 1 is 9 marks)\n"
            ),
        )
        student_doc = ExtractedDocument(
            role="student_paper",
            fileName="student.txt",
            text="1(a) k = -1\n1(b) 2 - 4 ln(x+1) = 0 => x = e^(1/2) - 1",
        )
        fake_ai_json = json.dumps(
            {
                "examBoard": "Edexcel",
                "totalMaxMarks": 9,
                "totalMarksBasis": "printed_mark_brackets",
                "questions": [
                    {
                        "questionNumber": "1(a)",
                        "questionText": "State the value of k.",
                        "maxQuestionMarks": 1,
                        "topic": "Logarithms",
                        "commandWord": "State / Define",
                        "markSchemePoints": [
                            {
                                "pointId": "1a_B1",
                                "pointCode": "B1",
                                "marks": 1,
                                "pointType": "B",
                                "criteria": "k = -1",
                                "acceptedVariants": ["-1", "x = -1"],
                            }
                        ],
                        "workedSolution": "Asymptote when x + 1 = 0 => k = -1.",
                    },
                    {
                        "questionNumber": "1(b)",
                        "questionText": "Find the exact x coordinate of B.",
                        "maxQuestionMarks": 3,
                        "markSchemePoints": [
                            {
                                "pointId": "1b_M1",
                                "pointCode": "M1",
                                "marks": 1,
                                "pointType": "M",
                                "criteria": "Set 2 - 4 ln(x + 1) = 0 to obtain ln(x + 1) = 1/2",
                            },
                            {
                                "pointId": "1b_dM1",
                                "pointCode": "dM1",
                                "marks": 1,
                                "pointType": "M",
                                "criteria": "Invert logarithm: x + 1 = e^(1/2)",
                                "dependsOn": ["1b_M1"],
                            },
                            {
                                "pointId": "1b_A1",
                                "pointCode": "A1",
                                "marks": 1,
                                "pointType": "A",
                                "criteria": "x = sqrt(e) - 1",
                                "acceptedVariants": ["e^(1/2) - 1"],
                                "dependsOn": ["1b_dM1"],
                                "exactOnly": True,
                            },
                        ],
                    },
                    {
                        "questionNumber": "1(c)",
                        "questionText": "Solve |2 - 4 ln(x + 1)| > 3.",
                        "maxQuestionMarks": 5,
                        "markSchemePoints": [
                            {"pointCode": "M1", "marks": 1, "criteria": "Solve upper branch 2 - 4 ln(x + 1) > 3"},
                            {"pointCode": "A1", "marks": 1, "criteria": "Obtain -1 < x < e^(-1/4) - 1"},
                            {"pointCode": "M1", "marks": 1, "criteria": "Solve lower branch 2 - 4 ln(x + 1) < -3"},
                            {"pointCode": "dM1", "marks": 1, "criteria": "Rearrange to ln(x + 1) > 5/4"},
                            {"pointCode": "A1", "marks": 1, "criteria": "Full set: -1 < x < e^(-1/4) - 1 or x > e^(5/4) - 1"},
                        ],
                    },
                ],
            }
        )
        out = synthesize_autonomous_mark_scheme(
            question_paper_doc=qp_doc,
            student_documents=[student_doc],
            subject="Mathematics",
            paper_title="Edexcel Pure Math",
            user_max_marks=100.0,
            user_max_marks_explicit=False,
            model="api",
            provider_chooser=lambda _m: {"mode": "api", "provider": "deepseek", "model": "deepseek-chat", "apiKey": "sk-test", "configured": True},
            api_caller=lambda *_a, **_kw: (fake_ai_json, {"provider": "deepseek", "model": "deepseek-chat"}),
        )
        self.assertEqual(out.mark_scheme_source, "autonomous_ai")
        self.assertEqual(out.resolved_max_marks, 9.0)
        self.assertEqual(len(out.rubric), 3)
        self.assertEqual(out.rubric[0].atomicPoints[0].markCode, "B1")
        self.assertEqual([pt.markCode for pt in out.rubric[1].atomicPoints], ["M1", "dM1", "A1"])
        self.assertIn("e^(1/2) - 1", out.rubric[1].atomicPoints[2].acceptedEquivalents)

    def test_shared_parent_bracket_reconciles_roman_subparts(self) -> None:
        qp_doc = ExtractedDocument(
            role="question_paper",
            fileName="qp_shared.txt",
            text=(
                "1. (a) State k. [1]\n"
                "(b) (i) Find A.\n"
                "    (ii) Find B. [3]\n"
                "(c) Solve f(x) > 3. [4]\n"
                "(Total for Question 1 is 8 marks)\n"
            ),
        )
        ctx = extract_paper_problem_context(qp_doc, [])
        self.assertEqual(ctx["mainTotals"].get("1"), 8.0)
        self.assertEqual(ctx["sharedGroupBudgets"].get("1b"), 3.0)

        fake_overallocated = json.dumps(
            {
                "examBoard": "Edexcel",
                "questions": [
                    {"questionNumber": "1(a)", "questionText": "State k.", "maxQuestionMarks": 1, "markSchemePoints": [{"pointCode": "B1", "marks": 1, "criteria": "k = -1"}]},
                    {"questionNumber": "1(b)(i)", "questionText": "Find A.", "maxQuestionMarks": 3, "markSchemePoints": [{"pointCode": "B1", "marks": 3, "criteria": "y = 2"}]},
                    {"questionNumber": "1(b)(ii)", "questionText": "Find B.", "maxQuestionMarks": 3, "markSchemePoints": [{"pointCode": "M1", "marks": 1, "criteria": "ln=1/2"}, {"pointCode": "A1", "marks": 2, "criteria": "x=sqrt(e)-1"}]},
                    {"questionNumber": "1(c)", "questionText": "Solve.", "maxQuestionMarks": 4, "markSchemePoints": [{"pointCode": "M1", "marks": 2, "criteria": "branches"}, {"pointCode": "A1", "marks": 2, "criteria": "intervals"}]},
                ],
            }
        )
        out = synthesize_autonomous_mark_scheme(
            question_paper_doc=qp_doc,
            student_documents=[],
            user_max_marks=100.0,
            user_max_marks_explicit=False,
            provider_chooser=lambda _m: {"mode": "api", "provider": "deepseek", "model": "deepseek-chat", "apiKey": "sk-test", "configured": True},
            api_caller=lambda *_a, **_kw: (fake_overallocated, {"provider": "deepseek", "model": "deepseek-chat"}),
        )
        self.assertEqual(out.resolved_max_marks, 8.0)
        by_q = {it.questionNumber.lower(): it.maxQuestionMarks for it in out.rubric}
        self.assertAlmostEqual(by_q["1(b)(i)"] + by_q["1(b)(ii)"], 3.0, places=5)
        self.assertAlmostEqual(sum(by_q.values()), 8.0, places=5)

    def test_workflow_on_device_without_mark_scheme_and_benign_warning(self) -> None:
        student_up = UploadedDocument(
            role="student_paper",
            file_name="student_work.txt",
            content_type="text/plain",
            data=b"1. 3x + 2 = 11 => x = 3\n2. 12 * 4 = 48\n",
        )
        qp_up = UploadedDocument(
            role="question_paper",
            file_name="paper.txt",
            content_type="text/plain",
            data=b"1. Solve 3x + 2 = 11. [2]\n2. Calculate 12 * 4. [3]\n",
        )
        out = run_marking_workflow(
            uploads=[student_up, qp_up],
            subject="Mathematics",
            max_marks=100.0,
            max_marks_auto=True,
            model="on_device",
            save_history=False,
        )
        self.assertEqual(out.result.maxMarks, 5.0)
        self.assertEqual(out.result.audit.get("markSchemeSource"), "autonomous_deterministic")
        for warn in out.result.warnings:
            if "synthesized autonomous" in warn.lower() or "on-device mode active" in warn.lower():
                self.assertRegex(warn, _BENIGN_PIPELINE_WARNING_RE)

    def test_batch_without_mark_scheme_reuses_first_script(self) -> None:
        alice = UploadedDocument(
            role="student_paper",
            file_name="Alice.txt",
            content_type="text/plain",
            data=b"1. Solve 2x + 4 = 10. [2]\nx = 3\n2. Calculate 5 + 7. [2]\n12\n",
        )
        bob = UploadedDocument(
            role="student_paper",
            file_name="Bob.txt",
            content_type="text/plain",
            data=b"1. x = 3\n2. 11\n",
        )
        extract_calls = 0
        from gradeforge import batch as batch_mod

        orig_extract = batch_mod.extract_student_script

        def counting_extract(*args, **kwargs):
            nonlocal extract_calls
            extract_calls += 1
            return orig_extract(*args, **kwargs)

        with patch("gradeforge.batch.extract_student_script", side_effect=counting_extract):
            batch_res = run_batch_marking(
                student_uploads=[alice, bob],
                mark_scheme_uploads=None,
                subject="Mathematics",
                max_marks=100.0,
                max_marks_auto=True,
                model="on_device",
                save_history=False,
            )
        self.assertEqual(extract_calls, 2)
        self.assertEqual(batch_res.summary.studentCount, 2)
        self.assertEqual(batch_res.summary.maxMarks, 4.0)
        for st in batch_res.students:
            self.assertEqual(st.status, "completed")
            self.assertEqual(st.result.audit.get("markSchemeSource"), "autonomous_deterministic")

    def test_sync_endpoints_accept_omitted_mark_scheme(self) -> None:
        schema = app.openapi()
        for api_path in ("/api/mark-paper", "/api/mark-paper-sync", "/api/batch-mark", "/api/batch-mark-sync"):
            op = schema["paths"][api_path]["post"]
            mp_schema = op["requestBody"]["content"]["multipart/form-data"]["schema"]
            if "$ref" in mp_schema:
                ref_name = mp_schema["$ref"].split("/")[-1]
                mp_schema = schema["components"]["schemas"][ref_name]
            self.assertIn("markScheme", mp_schema.get("properties", {}), api_path)
            self.assertNotIn("markScheme", mp_schema.get("required", []), api_path)

        def _up(name: str, data: bytes) -> UploadFile:
            return UploadFile(file=io.BytesIO(data), filename=name, headers=Headers({"content-type": "text/plain"}))

        body = asyncio.run(
            mark_paper_sync(
                studentPaper=[_up("student.txt", b"1. Calculate 6 + 4 = 10\n2. Solve 2x - 6 = 8 => x = 7\n")],
                markScheme=None,
                questionPaper=[_up("qp.txt", b"1. Calculate 6 + 4. [1]\n2. Solve 2x - 6 = 8. [3]\n")],
                teacherPaper=None,
                teacherPaperForMarking=None,
                markerSpecs=None,
                subject="Mathematics",
                studentName="Student",
                paperTitle="Assessment",
                maxMarks="auto",
                expectedTotalScore="",
                model="on_device",
                reportLanguage="auto",
                manualFeedback="",
                precisionOptions="",
            )
        )
        self.assertEqual(body["maxMarks"], 4.0)
        self.assertEqual(body["audit"]["markSchemeSource"], "autonomous_deterministic")

        b_body = asyncio.run(
            batch_mark_sync(
                studentPapers=[
                    _up("student_a.txt", b"1. 10\n2. x = 7\n"),
                    _up("student_b.txt", b"1. 10\n2. x = 0\n"),
                ],
                markScheme=None,
                questionPaper=[_up("qp.txt", b"1. Calculate 6 + 4. [1]\n2. Solve 2x - 6 = 8. [3]\n")],
                markerSpecs=None,
                subject="Mathematics",
                paperTitle="Class Assessment",
                maxMarks="auto",
                model="on_device",
                reportLanguage="auto",
                manualFeedback="",
                precisionOptions="",
            )
        )
        self.assertEqual(b_body["summary"]["maxMarks"], 4.0)
        self.assertEqual(b_body["summary"]["completedCount"], 2)

    def test_ui_optional_mark_scheme_badges_and_line_budget(self) -> None:
        html_text = (ROOT_DIR / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="markSchemeBadge">Optional<', html_text)
        self.assertIn('id="batchMarkSchemeBadge">Optional<', html_text)
        self.assertNotIn("AI Auto", html_text)

        i18n_lines = (ROOT_DIR / "ui" / "js" / "i18n_and_state.js").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(i18n_lines), 1500)
        i18n_text = "\n".join(i18n_lines)
        self.assertIn('["markScheme", "markSchemeList", "tileMarkScheme", "markSchemeBadge", false]', i18n_text)
        self.assertIn('["batchMarkScheme", "batchMarkSchemeList", "tileBatchScheme", "batchMarkSchemeBadge", false]', i18n_text)
        self.assertNotIn("AI Auto", i18n_text)
        self.assertIn('studentPaperHint: "PDF, images, Word, or text"', i18n_text)
        self.assertIn('markSchemeHint: "PDF, images, Word, or text"', i18n_text)
        self.assertIn('batchScriptsHint: "PDF, images, Word/text, or class ZIP"', i18n_text)
        self.assertIn('batchSchemeHint: "PDF, images, Word, or text"', i18n_text)
        self.assertIn('studentPaperHint: "支持 PDF、图片、Word 或文本"', i18n_text)
        self.assertIn('batchScriptsHint: "PDF、图片、Word/文本或班级 ZIP"', i18n_text)
        self.assertIn('readySub: "Add a student paper to begin. A mark scheme is optional."', i18n_text)
        self.assertIn('readySub: "上传学生答卷即可开始。评分标准为可选。"', i18n_text)
        self.assertNotIn("Attach a student script and mark scheme", i18n_text)
        self.assertNotIn("上传学生答卷与评分标准并点击", i18n_text)

        jobs_text = (ROOT_DIR / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        self.assertNotIn("!studentFiles.length || !markSchemeFiles.length", jobs_text)
        self.assertIn('formData.set("maxMarks", "auto")', jobs_text)

    def test_choose_provider_external_api_schema_and_config_override(self) -> None:
        qp_doc = ExtractedDocument(
            role="question_paper",
            fileName="q.txt",
            text="1. Find x if 2x = 10. [2]\n",
        )
        seen_kwargs: dict[str, object] = {}

        def fake_caller(*args, **kwargs):
            seen_kwargs.update(kwargs)
            payload = {
                "examBoard": "Edexcel",
                "questions": [
                    {
                        "questionNumber": "1",
                        "questionText": "Find x if 2x = 10.",
                        "maxQuestionMarks": 2,
                        "markSchemePoints": [
                            {"pointCode": "M1", "marks": 1, "criteria": "Divide by 2"},
                            {"pointCode": "A1", "marks": 1, "criteria": "x = 5"},
                        ],
                    }
                ],
            }
            return json.dumps(payload), {"provider": "deepseek", "model": "deepseek-flash"}

        out = synthesize_autonomous_mark_scheme(
            question_paper_doc=qp_doc,
            student_documents=[],
            provider_chooser=lambda _m: {
                "id": "external-api",
                "provider": "deepseek",
                "model": "deepseek-flash",
                "configOverride": {"provider": "deepseek", "baseUrl": "https://api.deepseek.com/v1"},
            },
            api_caller=fake_caller,
        )
        self.assertEqual(out.mark_scheme_source, "autonomous_ai")
        self.assertEqual(out.resolved_max_marks, 2.0)
        self.assertEqual(seen_kwargs.get("config_override"), {"provider": "deepseek", "baseUrl": "https://api.deepseek.com/v1"})

    def test_spatial_bare_marks_blank_answer_book_and_false_main_rejection(self) -> None:
        spatial_pages = [
            {
                "pageNumber": 1,
                "lines": [
                    {"x": 0.10, "w": 0.60, "y": 0.12, "text": "1. Solve 3x = 12.", "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"x": 0.78, "w": 0.06, "y": 0.12, "text": "(2)", "ocrLayer": "margin_boilerplate"},
                    {"x": 0.10, "w": 0.50, "y": 0.25, "text": "2 A sample of iron is heated.", "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"x": 0.12, "w": 0.45, "y": 0.30, "text": "5.00 cm3 of acid was added.", "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"x": 0.12, "w": 0.45, "y": 0.35, "text": "5 and 6. Use these values.", "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"x": 0.78, "w": 0.06, "y": 0.35, "text": "(3)", "ocrLayer": "margin_boilerplate"},
                ],
            },
            {
                "pageNumber": 2,
                "lines": [{"x": 0.10, "w": 0.30, "y": 0.05, "text": "Leave blank", "ocrLayer": "margin_boilerplate"}]
                + [{"x": 0.10, "w": 0.80, "y": 0.12 + i * 0.06, "text": "_______________", "ocrLayer": "printed_question"} for i in range(9)],
            },
            {
                "pageNumber": 3,
                "lines": [
                    {"x": 0.15, "w": 0.50, "y": 0.85, "text": "(Total for Question 1 is 2 marks)", "ocrLayer": "margin_boilerplate"},
                    {"x": 0.15, "w": 0.50, "y": 0.90, "text": "TOTAL FOR PAPER: 5 MARKS", "ocrLayer": "margin_boilerplate"},
                ],
            },
        ]
        ctx = extract_paper_problem_context(None, [], spatial_pages=spatial_pages)
        q_nums = [q["questionNumber"] for q in ctx["parsedQuestions"]]
        self.assertEqual(q_nums, ["1", "2"])
        self.assertEqual(ctx["printedSubqMarks"].get("1"), 2.0)
        self.assertEqual(ctx["printedSubqMarks"].get("2"), 3.0)
        self.assertEqual(ctx["declaredPaperMax"], 5.0)

    def test_shared_roman_sibling_without_footer_and_single_paper_deduction(self) -> None:
        qp_doc = ExtractedDocument(
            role="question_paper",
            fileName="edexcel_mock.txt",
            text=(
                "Pearson Edexcel IAL Mathematics\n"
                "Total for paper: 10 marks\n"
                "7. (a) State the asymptotes of C.\n"
                "(b) Find the coordinates of intersection. [5]\n"
                "(c) (i) Sketch C.\n"
                "(ii) Find the area enclosed. [3]\n"
            ),
        )
        ctx = extract_paper_problem_context(qp_doc, [])
        self.assertEqual(ctx["sharedGroupBudgets"].get("7c"), 3.0)
        self.assertEqual(ctx["printedSubqMarks"].get("7a"), 2.0)
        self.assertEqual(ctx["printedSubqMarks"].get("7b"), 5.0)
        self.assertNotIn("7ci", ctx["printedSubqMarks"])
        self.assertNotIn("7cii", ctx["printedSubqMarks"])

    def test_two_up_spread_pipe_split_and_detached_bracket(self) -> None:
        spatial_pages = [
            {
                "pageNumber": 1,
                "lines": [
                    {
                        "x": 0.04,
                        "w": 0.88,
                        "y": 0.12,
                        "text": "Item 1 Edexcel WMA13 · Q1 | Item 2 Edexcel WMA13 · Q2",
                        "isPrintedQuestion": True,
                        "ocrLayer": "printed_question",
                    },
                    {
                        "x": 0.05,
                        "w": 0.42,
                        "y": 0.20,
                        "text": "(a) Differentiate y = ln(3x). | [3]",
                        "isPrintedQuestion": True,
                        "ocrLayer": "printed_question",
                    },
                    {
                        "x": 0.05,
                        "w": 0.85,
                        "y": 0.25,
                        "text": "(b) Find the normal. | [4] | (a) Solve f(x) = 0.",
                        "isPrintedQuestion": True,
                        "ocrLayer": "printed_question",
                    },
                    {
                        "x": 0.86,
                        "w": 0.06,
                        "y": 0.25,
                        "text": "[2]",
                        "isPrintedQuestion": True,
                        "ocrLayer": "margin_boilerplate",
                    },
                ],
            }
        ]
        ctx = extract_paper_problem_context(None, [], spatial_pages=spatial_pages)
        by_q = {q["questionNumber"]: q["printedMarks"] for q in ctx["parsedQuestions"]}
        self.assertEqual(by_q.get("1(A)"), 3.0)
        self.assertEqual(by_q.get("1(B)"), 4.0)
        self.assertEqual(by_q.get("2(A)"), 2.0)

    def test_detect_exam_board_and_inject_uploaded_marker_guidance(self) -> None:
        self.assertEqual(detect_paper_exam_board("Pearson Edexcel International A Level WMA13"), "edexcel_aqa")
        self.assertEqual(detect_paper_exam_board("Cambridge International 9701 Chemistry Paper 21"), "cambridge_cie")
        self.assertEqual(detect_paper_exam_board("AP Calculus BC Free-Response Questions College Board"), "ap_college_board")
        self.assertEqual(detect_paper_exam_board("IB Diploma Programme Mathematics HL"), "ib_diploma")

        qp_doc = ExtractedDocument(role="question_paper", fileName="frq.txt", text="1. Justify why rate increases. [2]\n")
        specs_doc = ExtractedDocument(
            role="marker_specs",
            fileName="ap_guidance.pdf",
            text="CUSTOM AP RULE: Deduct point if activation energy comparison is omitted.",
        )
        captured_prompts: dict[str, str] = {}

        def fake_caller(prompt, *, system_prompt="", **_kwargs):
            captured_prompts["system"] = system_prompt
            captured_prompts["user"] = prompt
            return (
                json.dumps(
                    {
                        "examBoard": "AP",
                        "questions": [
                            {
                                "questionNumber": "1",
                                "questionText": "Justify why rate increases.",
                                "maxQuestionMarks": 2,
                                "markSchemePoints": [{"pointCode": "E1", "marks": 1, "criteria": "Higher T increases fraction >= Ea"}, {"pointCode": "E2", "marks": 1, "criteria": "More frequent successful collisions"}],
                            }
                        ],
                    }
                ),
                {"provider": "deepseek", "model": "deepseek-flash"},
            )

        out = synthesize_autonomous_mark_scheme(
            question_paper_doc=qp_doc,
            student_documents=[],
            marker_specs_doc=specs_doc,
            exam_board="ap_college_board",
            provider_chooser=lambda _m: {"id": "external-api", "provider": "deepseek", "model": "deepseek-flash"},
            api_caller=fake_caller,
        )
        self.assertEqual(out.mark_scheme_source, "autonomous_ai")
        self.assertIn("College Board / AP FRQ Scoring Guidelines", captured_prompts["system"])
        self.assertIn("CUSTOM AP RULE: Deduct point if activation energy comparison is omitted.", captured_prompts["user"])

    def test_truncated_questions_json_salvage(self) -> None:
        truncated = (
            '{"examBoard": "Edexcel", "questions": ['
            '{"questionNumber": "1(a)", "maxQuestionMarks": 2, "markSchemePoints": [{"pointCode": "B1", "marks": 2, "criteria": "x = 3"}]}, '
            '{"questionNumber": "1(b)", "maxQuestionMarks": 4, "markSchemePoints": [{"pointCode": "M1"'
        )
        repaired = parse_json_object(truncated)
        self.assertIsInstance(repaired, dict)
        self.assertEqual(len(repaired.get("questions") or []), 1)
        self.assertEqual(repaired["questions"][0]["questionNumber"], "1(a)")

    def test_text_question_paper_not_shadowed_by_student_spatial_pages(self) -> None:
        from gradeforge.schemas import ExtractedDocument as _Doc
        from gradeforge.workflow import StudentScript

        mock_script = StudentScript(
            student_docs=[
                _Doc(
                    role="student_paper",
                    fileName="q3.png",
                    contentType="image/png",
                    text="(a) dy/dx = -9/x^2 => ty - t^3 x = 3 - 3t^4\n(b) x = -3/8, y = -24",
                )
            ],
            spatial_pages=[
                {
                    "pageNumber": 1,
                    "sourcePage": 1,
                    "fileName": "q3.png",
                    "pngBytes": b"png",
                    "lines": [
                        {"x": 0.10, "w": 0.70, "y": 0.12, "text": "(a) Find the normal to H. [4]", "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                        {"x": 0.10, "w": 0.70, "y": 0.28, "text": "(b) Find the second intersection. [3]", "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    ],
                }
            ],
            pages_meta=[],
            page_images=[],
        )
        qp_up = UploadedDocument(
            role="question_paper",
            file_name="fp1_q3.txt",
            content_type="text/plain",
            data=b"3. The rectangular hyperbola H has equation xy = 9.\n(a) Find the normal to H. [4]\n(b) Find the second intersection. [3]\n",
        )
        student_up = UploadedDocument(
            role="student_paper",
            file_name="q3.png",
            content_type="image/png",
            data=b"fake-png",
        )
        with patch("gradeforge.workflow.extract_student_script", return_value=mock_script):
            out = run_marking_workflow(
                uploads=[student_up, qp_up],
                subject="Mathematics",
                max_marks=100.0,
                max_marks_auto=True,
                model="on_device",
                save_history=False,
            )
        self.assertEqual([b.questionNumber for b in out.result.breakdown], ["3(A)", "3(B)"])
        self.assertEqual(out.result.maxMarks, 7.0)


if __name__ == "__main__":
    unittest.main()
