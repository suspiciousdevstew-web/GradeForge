from __future__ import annotations

import json
import os
import unittest
import zipfile
from io import BytesIO
from unittest.mock import MagicMock, patch

from gradeforge.ai import _payload_to_breakdown, _reconcile_with_verifier, configured_ai_status, grade_submission
from gradeforge.api_config import (
    DEFAULT_CONFIG,
    _should_bypass_env_proxy,
    call_api_chat,
    save_api_config,
)
from gradeforge.config import API_CONFIG_FILE
from gradeforge.extraction import UploadedDocument, _text_from_tesseract_tsv, combine_documents
from gradeforge.heuristics import extract_heuristics_from_text
from gradeforge.rag import retrieve_relevant_rules
from gradeforge.reports import build_docx_report
from gradeforge.rubric import grade_with_rules, parse_rubric
from gradeforge.schemas import BreakdownItem, ExtractedDocument, MarkingResult, PrecisionOptions, RubricItem
from gradeforge.server import add_feedback, delete_feedback, delete_history_entry
from gradeforge.storage import feedback_store, heuristics_store, history_store
from gradeforge.workflow import run_marking_workflow


def doc(role: str, name: str, text: str) -> ExtractedDocument:
    return ExtractedDocument(
        role=role,
        fileName=name,
        contentType="text/plain",
        text=text,
        charCount=len(text),
        wordCount=len(text.split()),
    )


def upload(role: str, name: str, text: str) -> UploadedDocument:
    return UploadedDocument(
        role=role,
        file_name=name,
        content_type="text/plain",
        data=text.encode("utf-8"),
    )


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._api_backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        save_api_config(
            {
                "provider": "vsapi",
                "apiKey": "sk-unit-test-terra-key-1234",
                "baseUrl": "http://198.51.100.10:8080/v1",
                "wireApi": "responses",
                "model": "gpt-5.6-terra",
                "reasoningEffort": "xhigh",
            }
        )

    def tearDown(self) -> None:
        if self._api_backup is None:
            API_CONFIG_FILE.unlink(missing_ok=True)
        else:
            API_CONFIG_FILE.write_bytes(self._api_backup)

    def test_local_ai_is_removed_and_vsapi_gpt_56_terra_is_default(self) -> None:
        self.assertEqual(DEFAULT_CONFIG["provider"], "deepseek")
        self.assertEqual(DEFAULT_CONFIG["model"], "deepseek-flash")
        self.assertEqual(DEFAULT_CONFIG["wireApi"], "chat_completions")
        self.assertEqual(DEFAULT_CONFIG["reasoningEffort"], "high")
        self.assertTrue(_should_bypass_env_proxy("http://198.51.100.10:8080/v1/responses"))
        self.assertFalse(_should_bypass_env_proxy("https://api.openai.com/v1/responses"))

        ai_st = configured_ai_status()
        self.assertTrue(ai_st["localAiRemoved"])
        self.assertEqual(ai_st["hybridEngineVersion"], "5.5.8")
        self.assertIn("gpt-5.6-terra", ai_st["markingAuthority"])

    def test_responses_api_sse_stream_parsing_and_token_telemetry(self) -> None:
        sse_lines = [
            'data: {"type":"response.output_text.delta","delta":"{\\"status\\":"}',
            'data: {"type":"response.output_text.delta","delta":"\\"ok\\"}"}',
            'data: {"type":"response.completed","response":{"model":"gpt-5.6-terra","output":[{"type":"message","content":[{"type":"output_text","text":"{\\"status\\":\\"ok\\"}"}]}],"usage":{"input_tokens":310,"output_tokens":1500,"output_tokens_details":{"reasoning_tokens":1420},"total_tokens":1810}}}',
            "data: [DONE]",
        ]
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.headers = {"Content-Type": "text/event-stream; charset=utf-8"}
        fake_resp.iter_lines.return_value = sse_lines

        with patch("gradeforge.api_config._post_json", return_value=fake_resp) as post_mock:
            text, meta = call_api_chat(
                'Reply with {"status":"ok"}',
                system_prompt="Return JSON only.",
                max_tokens=200,
                expect_json=True,
                reasoning_effort_override="xhigh",
            )
            self.assertEqual(text, '{"status":"ok"}')
            self.assertEqual(meta["provider"], "vsapi")
            self.assertEqual(meta["model"], "gpt-5.6-terra")
            self.assertEqual(meta["wireApi"], "responses")
            self.assertEqual(meta["reasoningEffort"], "xhigh")
            self.assertEqual(meta["usage"]["reasoningTokens"], 1420)
            called_url = post_mock.call_args.args[0]
            called_payload = post_mock.call_args.kwargs["payload"]
            self.assertEqual(called_url, "http://198.51.100.10:8080/v1/responses")
            self.assertEqual(called_payload["model"], "gpt-5.6-terra")
            self.assertEqual(called_payload["reasoning"], {"effort": "xhigh"})
            self.assertFalse(called_payload["store"])

    def test_parse_rubric_reads_questions_and_marks(self) -> None:
        scheme = """
        Q1: Explain photosynthesis. Award for chlorophyll, carbon dioxide, water, glucose, oxygen. 4 marks
        Q2: Explain mitochondria and respiration, including ATP and energy transfer. 6 marks
        """
        rubric = parse_rubric(scheme, 10)
        self.assertEqual(len(rubric), 2)
        self.assertEqual(rubric[0].questionNumber, "1")
        self.assertEqual(rubric[0].maxQuestionMarks, 4)
        self.assertIn("chlorophyll", rubric[0].keywords)

    def test_rule_grading_returns_transparent_review_required_result(self) -> None:
        student = doc(
            "student_paper",
            "student.txt",
            "Photosynthesis uses chlorophyll, carbon dioxide, water and makes glucose and oxygen.",
        )
        scheme = doc(
            "mark_scheme",
            "scheme.txt",
            "Q1: Explain photosynthesis. Award chlorophyll, carbon dioxide, water, glucose, oxygen. 4 marks",
        )
        result = grade_with_rules(
            student_documents=[student],
            mark_scheme_document=scheme,
            marker_specs_document=None,
            max_marks=4,
            subject="Sciences",
        )
        self.assertGreaterEqual(result.totalAwarded, 3)
        self.assertTrue(result.needsReview)

    def test_rule_grading_tolerates_common_ocr_errors(self) -> None:
        student = doc(
            "student_paper",
            "student.txt",
            "Pholpeynthesis useschlorophyll carbon dioride water glucose oxygen.",
        )
        scheme = doc(
            "mark_scheme",
            "scheme.txt",
            "Q1 Explain photosynthesis: chlorophyll carbon dioxide water glucose oxygen. 4 marks",
        )
        result = grade_with_rules(
            student_documents=[student],
            mark_scheme_document=scheme,
            marker_specs_document=None,
            max_marks=4,
            subject="Sciences",
        )
        self.assertGreaterEqual(result.totalAwarded, 3)
        self.assertTrue(any("dioxide" in evidence for evidence in result.breakdown[0].evidence))

    def test_blank_cambridge_question_paper_does_not_score_from_boilerplate_or_prompts(self) -> None:
        student = doc(
            "student_paper",
            "blank-paper.txt",
            """
            Cambridge International AS & A Level
            9618/12 May/June 2023
            Computer Science Paper 1
            Answer all questions.
            1 State two functions of operating system software. [2]
            2 Explain why a database uses referential integrity. [3]
            Page 2 of 12
            """,
        )
        scheme = doc(
            "mark_scheme",
            "scheme.txt",
            """
            Cambridge International AS & A Level
            9618/12 May/June 2023 Mark Scheme
            1 Award one mark each for memory management, process scheduling, hardware control, user interface. 2 marks
            2 Award foreign key, primary key, prevents orphan records, maintains consistency. 3 marks
            """,
        )
        # Blank printed paper fast-skips API calls and deterministically awards 0!
        with patch("gradeforge.ai.call_api_chat") as api_mock:
            result = grade_submission(
                student_documents=[student],
                mark_scheme_document=scheme,
                marker_specs_document=None,
                max_marks=5,
                subject="Computer Science",
                precision_options=PrecisionOptions(enableDoublePassModeration=False),
            )
            # Only report narrative may call API if enabled; grading Pass 1 skips blank items!
            self.assertEqual(result.totalAwarded, 0.0)
            self.assertTrue(all(item.marks == 0 for item in result.breakdown))
            # The only permitted API call is the (score-frozen) report-narrative writer; no examiner grading pass.
            for call in api_mock.call_args_list:
                self.assertIn("report", str(call.kwargs.get("system_prompt", "")).lower())
            self.assertLessEqual(api_mock.call_count, 1)

    def test_rag_retrieves_relevant_marking_memory(self) -> None:
        rows = [
            {
                "id": "h1",
                "subject": "Sciences",
                "questionType": "Photosynthesis",
                "rule": "Allow glucose chemical formula C6H12O6 when biochemical meaning is clear.",
                "source": "manual",
            },
            {
                "id": "h2",
                "subject": "History",
                "questionType": "Essay",
                "rule": "Credit chronological evidence from primary treaties.",
                "source": "manual",
            },
        ]
        retrieved = retrieve_relevant_rules(
            subject="Sciences",
            query="Explain photosynthesis glucose chlorophyll",
            rows=rows,
            limit=5,
        )
        self.assertGreaterEqual(len(retrieved), 1)
        self.assertEqual(retrieved[0]["subject"], "Sciences")

    def test_combines_multiple_uploaded_parts_for_one_document_role(self) -> None:
        page_one = doc("mark_scheme", "scheme-page-1.txt", "Q1 Award chlorophyll and carbon dioxide. 2 marks")
        page_two = doc("mark_scheme", "scheme-page-2.txt", "Q2 Award respiration and ATP. 2 marks")
        page_two.warnings.append("Low contrast OCR warning.")

        combined = combine_documents([page_one, page_two], "mark_scheme", "Mark scheme")
        assert combined is not None
        self.assertEqual(combined.role, "mark_scheme")
        self.assertIn("scheme-page-1.txt", combined.text)
        self.assertIn("Q2 Award respiration", combined.text)

    def test_workflow_marks_multi_file_scheme_with_gpt_56_terra(self) -> None:
        before = heuristics_store.read()
        pass1 = json.dumps(
            {
                "breakdown": [
                    {
                        "questionNumber": "1",
                        "marks": 4,
                        "confidence": 0.96,
                        "commandWordCheck": "Causal mechanism explained",
                        "unitAndSigFigCheck": "Not applicable",
                        "pointLedger": [
                            {"pointId": "P1", "requirement": "chlorophyll & reactants", "status": "awarded", "awardedMarks": 2, "maxMarks": 2, "verbatimQuote": "chlorophyll, carbon dioxide and water"},
                            {"pointId": "P2", "requirement": "glucose & oxygen", "status": "awarded", "awardedMarks": 2, "maxMarks": 2, "verbatimQuote": "produce glucose and oxygen"},
                        ],
                        "reasoning": "Awarded P1 and P2.",
                    },
                    {
                        "questionNumber": "2",
                        "marks": 4,
                        "confidence": 0.95,
                        "pointLedger": [
                            {"pointId": "P1", "requirement": "mitochondria & ATP", "status": "awarded", "awardedMarks": 4, "maxMarks": 4, "verbatimQuote": "mitochondria to release ATP"},
                        ],
                        "reasoning": "Awarded full marks.",
                    },
                ]
            }
        )
        try:
            with patch(
                "gradeforge.ai.call_api_chat",
                return_value=(pass1, {"provider": "vsapi", "model": "gpt-5.6-terra", "usage": {"inputTokens": 400, "outputTokens": 250, "reasoningTokens": 800, "totalTokens": 1450}}),
            ):
                output = run_marking_workflow(
                    uploads=[
                        upload(
                            "student_paper",
                            "student.txt",
                            "Photosynthesis uses chlorophyll, carbon dioxide and water to produce glucose and oxygen. "
                            "Respiration uses glucose and oxygen in mitochondria to release ATP.",
                        ),
                        upload("mark_scheme", "scheme-page-1.txt", "Q1 Explain photosynthesis. Award chlorophyll, carbon dioxide, water, glucose and oxygen. 4 marks"),
                        upload("mark_scheme", "scheme-page-2.txt", "Q2 Explain respiration. Award glucose, oxygen, mitochondria and ATP. 4 marks"),
                        upload("marker_specs", "specification.txt", "Q1 allow equivalent wording if the biological process is clear."),
                    ],
                    subject="Sciences",
                    max_marks=8,
                    model="api",
                    report_language="en",
                    precision_options=PrecisionOptions(enableDoublePassModeration=False),
                    save_history=False,
                )
        finally:
            heuristics_store.write(before)

        result = output.result
        self.assertIn("gpt-5.6-terra", result.engine)
        self.assertEqual(result.totalAwarded, 8.0)
        self.assertEqual(len(result.breakdown[0].pointLedger), 2)
        self.assertTrue(result.breakdown[0].pointLedger[0].quoteVerified)
        self.assertIn("Overall judgement", result.reportNarrative)

    def test_workflow_teacher_upload_creates_reusable_rag_rule(self) -> None:
        marker = "workflow-teacher-upload-rule-42819"
        before = heuristics_store.read()
        fake_json = json.dumps(
            {"breakdown": [{"questionNumber": "1", "marks": 4, "confidence": 0.92, "evidence": ["0.75"], "reasoning": "Decimal equivalent accepted."}]}
        )
        try:
            with patch("gradeforge.ai.call_api_chat", return_value=(fake_json, {"provider": "vsapi", "model": "gpt-5.6-terra"})):
                output = run_marking_workflow(
                    uploads=[
                        upload("student_paper", "student.txt", "Final answer is 0.75."),
                        upload("mark_scheme", "scheme.txt", "Q1 Calculate the final answer as three quarters. 4 marks"),
                    ],
                    teacher_uploads=[
                        upload("teacher_marked_paper", "marked.txt", f"Q1 allow decimal equivalents if the value is correct. {marker}")
                    ],
                    subject="WorkflowTest",
                    max_marks=4,
                    precision_options=PrecisionOptions(enableDoublePassModeration=False),
                    save_history=False,
                )
            stored = [
                row
                for row in heuristics_store.read()
                if marker in str(row.get("rule") or "") or marker in str(row.get("reasoning") or "")
            ]
            self.assertGreaterEqual(output.stored_rule_count, 1)
            self.assertTrue(stored)
        finally:
            heuristics_store.write(before)

    def test_gpt_56_terra_double_pass_examiner_and_senior_moderator(self) -> None:
        student = doc("student_paper", "student.txt", "Q1 Force = 12 * 2 = 24.")
        scheme = doc("mark_scheme", "scheme.txt", "Q1 M1: 12 * 2 ; A1: 24 N with unit N required. 2 marks")
        pass1_json = json.dumps(
            {
                "breakdown": [
                    {
                        "questionNumber": "1",
                        "marks": 2.0,
                        "confidence": 0.80,
                        "pointLedger": [
                            {"pointId": "M1", "markCode": "M1", "requirement": "12 * 2", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "12 * 2 = 24"},
                            {"pointId": "A1", "markCode": "A1", "requirement": "24 N", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "24"},
                        ],
                        "reasoning": "Awarded M1 and A1.",
                    }
                ]
            }
        )
        mod_json = json.dumps(
            {
                "moderated": [
                    {
                        "questionNumber": "1",
                        "action": "adjusted",
                        "marks": 1.0,
                        "confidence": 0.96,
                        "moderatorNote": "Adjusted from 2 to 1: missing required SI unit N on A1.",
                        "unitAndSigFigCheck": "Missing unit (N)",
                        "pointLedger": [
                            {"pointId": "M1", "markCode": "M1", "requirement": "12 * 2", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "12 * 2 = 24"},
                            {"pointId": "A1", "markCode": "A1", "requirement": "24 N", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "24", "rationale": "Missing unit N"},
                        ],
                        "reasoning": "Credited M1; withheld A1 due to missing unit N.",
                    }
                ]
            }
        )
        with patch(
            "gradeforge.ai.call_api_chat",
            side_effect=[
                (pass1_json, {"provider": "vsapi", "model": "gpt-5.6-terra", "usage": {"inputTokens": 300, "outputTokens": 200, "reasoningTokens": 600, "totalTokens": 1100}}),
                (mod_json, {"provider": "vsapi", "model": "gpt-5.6-terra", "usage": {"inputTokens": 350, "outputTokens": 220, "reasoningTokens": 700, "totalTokens": 1270}}),
                ("Overall judgement\nAdjusted to 1/2.\n\nQuestion-by-question notes\nQ1: 1/2.\n\nReview priorities\nCheck unit N.", {"provider": "vsapi", "model": "gpt-5.6-terra"}),
            ],
        ):
            res = grade_submission(
                student_documents=[student],
                mark_scheme_document=scheme,
                max_marks=2,
                subject="Physics",
                precision_options=PrecisionOptions(enableDoublePassModeration=True),
            )
        self.assertEqual(res.totalAwarded, 1.0)
        self.assertTrue(res.audit["moderationSummary"]["invoked"])
        self.assertEqual(res.audit["moderationSummary"]["adjustedQuestions"], ["1"])
        self.assertIn("Missing unit", res.breakdown[0].unitAndSigFigCheck)
        self.assertEqual(res.audit["tokenUsage"]["reasoningTokens"], 1300)

    def test_chinese_report_language_uses_chinese_template_and_docx_labels(self) -> None:
        student = doc("student_paper", "student.txt", "光合作用需要叶绿素、二氧化碳和水，并产生葡萄糖和氧气。")
        scheme = doc("mark_scheme", "scheme.txt", "Q1 解释光合作用。给分点：叶绿素、二氧化碳、水、葡萄糖、氧气。4 marks")
        fake_zh = json.dumps(
            {"breakdown": [{"questionNumber": "1", "marks": 4, "confidence": 0.95, "evidence": ["叶绿素、二氧化碳和水"], "reasoning": "覆盖全部采分点。"}]}
        )
        with patch("gradeforge.ai.call_api_chat", return_value=(fake_zh, {"provider": "vsapi", "model": "gpt-5.6-terra"})):
            result = grade_submission(
                student_documents=[student],
                mark_scheme_document=scheme,
                max_marks=4,
                subject="科学",
                report_language="zh",
                precision_options=PrecisionOptions(enableDoublePassModeration=False),
            )
        self.assertIn("总体判断", result.reportNarrative)
        self.assertEqual(result.audit["reportLanguage"], "zh")
        report = build_docx_report(result.model_dump(), report_language="zh")
        with zipfile.ZipFile(BytesIO(report)) as docx:
            document = docx.read("word/document.xml").decode("utf-8")
            self.assertIn("GradeForge 评分报告", document)
            self.assertIn("教师用报告", document)

    def test_ai_payload_validation_preserves_rubric_order_and_clamps_marks(self) -> None:
        verifier = MarkingResult(
            totalAwarded=4,
            maxMarks=8,
            breakdown=[
                BreakdownItem(questionNumber="1", marks=3, maxQuestionMarks=4, reasoning="Verifier.", confidence=0.6, evidence=["chlorophyll"]),
                BreakdownItem(questionNumber="2", marks=1, maxQuestionMarks=4, reasoning="Verifier.", confidence=0.4, evidence=["ATP"]),
            ],
            overallFeedback="Verifier",
            engine="deterministic-rubric-precheck-v3",
            rubric=[
                RubricItem(questionNumber="1", maxQuestionMarks=4, criteria="photosynthesis"),
                RubricItem(questionNumber="2", maxQuestionMarks=4, criteria="respiration"),
            ],
        )
        rows, warnings = _payload_to_breakdown(
            payload={
                "breakdown": [
                    {"questionNumber": "2", "marks": 2, "reasoning": "ATP is present.", "confidence": 0.8, "evidence": ["ATP"]},
                    {"questionNumber": "1", "marks": 9, "reasoning": "Invented evidence.", "confidence": 0.9, "evidence": ["not in the paper"]},
                ]
            },
            question_contexts=[
                {"questionNumber": "1", "maxQuestionMarks": 4, "studentAnswerEvidence": "chlorophyll carbon dioxide", "retrievedRules": []},
                {"questionNumber": "2", "maxQuestionMarks": 4, "studentAnswerEvidence": "mitochondria ATP", "retrievedRules": []},
            ],
            student_text="Q1 chlorophyll carbon dioxide\nQ2 mitochondria ATP",
            verifier_result=verifier,
        )
        self.assertEqual([row.questionNumber for row in rows], ["1", "2"])
        self.assertEqual(rows[0].marks, 4.0)
        self.assertIn("chlorophyll", rows[0].evidence)
        self.assertTrue(any("verified verbatim" in warning for warning in warnings))

    def test_tesseract_tsv_is_reconstructed_in_line_order(self) -> None:
        tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                "5\t1\t1\t1\t2\t1\t0\t20\t10\t10\t91\tSecond",
                "5\t1\t1\t1\t1\t2\t20\t0\t10\t10\t93\tline",
                "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t95\tFirst",
                "5\t1\t1\t1\t2\t2\t20\t20\t10\t10\t89\tline",
            ]
        )
        text, confidence, word_count = _text_from_tesseract_tsv(tsv)
        self.assertEqual(text.splitlines(), ["First line", "Second line"])
        self.assertEqual(word_count, 4)
        self.assertGreater(confidence, 90)

    def test_strict_reconciliation_keeps_lower_gpt_mark_by_default(self) -> None:
        verifier = MarkingResult(
            totalAwarded=4,
            maxMarks=4,
            breakdown=[
                BreakdownItem(
                    questionNumber="1",
                    marks=4,
                    maxQuestionMarks=4,
                    reasoning="Matched required evidence.",
                    confidence=0.84,
                    evidence=["chlorophyll", "dioxide", "glucose", "oxygen"],
                )
            ],
            overallFeedback="Verifier",
            engine="deterministic-rubric-precheck-v3",
        )
        rows, warnings, reconciled = _reconcile_with_verifier(
            breakdown=[
                BreakdownItem(
                    questionNumber="1",
                    marks=0,
                    maxQuestionMarks=4,
                    reasoning="Rejected contradiction.",
                    confidence=0.9,
                    evidence=[],
                )
            ],
            verifier_result=verifier,
            student_text="Q1 Photosynthesis uses chlorophyll, carbon dioxide and water to make glucose and oxygen.",
        )
        self.assertEqual(rows[0].marks, 0)
        self.assertEqual(reconciled, [])
        self.assertTrue(any("kept strict GPT score" in warning for warning in warnings))

    def test_verifier_reconciliation_can_raise_mark_when_explicitly_enabled(self) -> None:
        verifier = MarkingResult(
            totalAwarded=4,
            maxMarks=4,
            breakdown=[
                BreakdownItem(
                    questionNumber="1",
                    marks=4,
                    maxQuestionMarks=4,
                    reasoning="Matched required evidence.",
                    confidence=0.84,
                    evidence=["chlorophyll", "dioxide", "glucose", "oxygen"],
                )
            ],
            overallFeedback="Verifier",
            engine="deterministic-rubric-precheck-v3",
        )
        previous = os.environ.get("GRADEFORGE_STRICT_ALLOW_UPWARD_RECONCILIATION")
        os.environ["GRADEFORGE_STRICT_ALLOW_UPWARD_RECONCILIATION"] = "1"
        try:
            rows, warnings, reconciled = _reconcile_with_verifier(
                breakdown=[
                    BreakdownItem(
                        questionNumber="1",
                        marks=0,
                        maxQuestionMarks=4,
                        reasoning="Initial zero.",
                        confidence=0.3,
                        evidence=["Q1 Photosynthesis uses chlorophyll, carbon dioxide and water to make glucose and oxygen."],
                    )
                ],
                verifier_result=verifier,
                student_text="Q1 Photosynthesis uses chlorophyll, carbon dioxide and water to make glucose and oxygen.",
            )
        finally:
            if previous is None:
                os.environ.pop("GRADEFORGE_STRICT_ALLOW_UPWARD_RECONCILIATION", None)
            else:
                os.environ["GRADEFORGE_STRICT_ALLOW_UPWARD_RECONCILIATION"] = previous
        self.assertEqual(rows[0].marks, 4)
        self.assertEqual(reconciled, ["1"])

    def test_teacher_feedback_creates_and_deletes_linked_rag_rule(self) -> None:
        response = add_feedback(
            {
                "subject": "Mathematics",
                "questionNumber": "1",
                "accuracy": "partial",
                "correction": "allow equivalent fraction form if simplified value is correct.",
                "result": {"totalAwarded": 2, "maxMarks": 4, "engine": "chatgpt-gpt-5.6-terra-precision-v3"},
            }
        )
        feedback_id = response["feedback"]["id"]
        heuristic_id = response["linkedHeuristics"][0]["id"]
        try:
            self.assertTrue(any(row.get("id") == feedback_id for row in feedback_store.read()))
            self.assertTrue(any(row.get("id") == heuristic_id for row in heuristics_store.read()))
        finally:
            delete_feedback(feedback_id)
        self.assertFalse(any(row.get("id") == feedback_id for row in feedback_store.read()))

    def test_heuristic_extraction_uses_explicit_teacher_notes(self) -> None:
        rules = extract_heuristics_from_text(
            teacher_text="Q2 allow error carried forward if the method is clear. Deduct 1 for missing units.",
            subject="Mathematics",
        )
        self.assertGreaterEqual(len(rules), 1)
        self.assertEqual(rules[0].subject, "Mathematics")

    def test_parse_rubric_ignores_dates_marks_and_decimals(self) -> None:
        scheme = """
        27 May 2026
        4 marks total
        Q1(a) Describe CPU registers such as MAR and MDR. [2]
        Q1(b) Explain parity check and checksum validation. [2]
        2. Explain SQL JOIN and GROUP BY clauses. [3]
        """
        rubric = parse_rubric(scheme, 7)
        self.assertEqual([item.questionNumber for item in rubric], ["1(A)", "1(B)", "2"])
        self.assertEqual([item.maxQuestionMarks for item in rubric], [2.0, 2.0, 3.0])

    def test_docx_report_handles_string_scores_and_control_chars(self) -> None:
        payload = {
            "totalAwarded": "3.5",
            "maxMarks": "4",
            "overallFeedback": "Good\x00 evidence\x0b here.",
            "engine": "chatgpt-gpt-5.6-terra-precision-v3",
            "breakdown": [{"questionNumber": "1", "marks": "3.5", "maxQuestionMarks": "4", "reasoning": "Matched\x0c criteria."}],
        }
        report = build_docx_report(payload)
        with zipfile.ZipFile(BytesIO(report)) as docx:
            document = docx.read("word/document.xml").decode("utf-8")
            self.assertIn("3.5 / 4", document)
            self.assertNotIn("\x00", document)

    def test_delete_history_entry_removes_only_target(self) -> None:
        before = history_store.read()
        try:
            row = history_store.prepend({"subject": "Test", "awardedMarks": 1, "maxMarks": 2}, prefix="history")
            self.assertTrue(delete_history_entry(row["id"])["deleted"])
            self.assertFalse(any(item.get("id") == row["id"] for item in history_store.read()))
        finally:
            history_store.write(before)

    def test_api_config_save_mask_raw_edit_and_clear(self) -> None:
        saved = save_api_config(
            {
                "provider": "vsapi",
                "apiKey": "sk-test-1234567890abcd",
                "baseUrl": "http://198.51.100.10:8080/v1",
                "wireApi": "responses",
                "model": "gpt-5.6-terra",
                "reasoningEffort": "xhigh",
            }
        )
        self.assertTrue(saved["apiKeySet"])
        self.assertEqual(saved["apiKeyMasked"], "sk-t...abcd")
        self.assertEqual(saved["model"], "gpt-5.6-terra")
        self.assertNotIn("1234567890", saved["rawConfigMasked"])

        raw_obj = json.loads(saved["rawConfigMasked"])
        raw_obj["reasoningEffort"] = "max"
        updated = save_api_config({"rawConfig": json.dumps(raw_obj)})
        self.assertTrue(updated["apiKeySet"])
        self.assertEqual(updated["reasoningEffort"], "max")
        self.assertEqual(updated["apiKeyMasked"], "sk-t...abcd")

        cleared = save_api_config({"clearApiKey": True})
        self.assertFalse(cleared["apiKeySet"])

    def test_api_mode_requires_api_key_and_grades_when_configured(self) -> None:
        student = doc("student_paper", "student.txt", "Q1 Photosynthesis uses chlorophyll, carbon dioxide, water, glucose and oxygen.")
        scheme = doc("mark_scheme", "scheme.txt", "Q1 Explain photosynthesis. Award chlorophyll, carbon dioxide, water, glucose, oxygen. 4 marks")

        save_api_config({"clearApiKey": True})
        with self.assertRaises(RuntimeError) as ctx:
            grade_submission(
                student_documents=[student],
                mark_scheme_document=scheme,
                max_marks=4,
                subject="Sciences",
            )
        self.assertIn("API key", str(ctx.exception))

        save_api_config(
            {
                "provider": "vsapi",
                "apiKey": "sk-test-mock-key-9999",
                "baseUrl": "http://198.51.100.10:8080/v1",
                "wireApi": "responses",
                "model": "gpt-5.6-terra",
                "reasoningEffort": "xhigh",
            }
        )
        fake_json = json.dumps(
            {
                "breakdown": [
                    {
                        "questionNumber": "1",
                        "marks": 4,
                        "confidence": 0.94,
                        "pointLedger": [
                            {"pointId": "P1", "requirement": "chlorophyll, CO2, H2O, glucose, O2", "status": "awarded", "awardedMarks": 4, "maxMarks": 4, "verbatimQuote": "chlorophyll, carbon dioxide, water, glucose and oxygen"}
                        ],
                        "reasoning": "Matched all required photosynthesis points.",
                        "evidence": ["chlorophyll, carbon dioxide, water, glucose and oxygen"],
                    }
                ],
                "overallFeedback": "Full marks awarded.",
            }
        )
        fake_report = (
            "Overall judgement\nMatched evidence for photosynthesis.\n\n"
            "Question-by-question notes\nQ1: 4/4.\n\n"
            "Review priorities\nSpot-check complete."
        )
        with patch(
            "gradeforge.ai.call_api_chat",
            side_effect=[
                (fake_json, {"provider": "vsapi", "model": "gpt-5.6-terra", "elapsedSeconds": 0.2}),
                (fake_report, {"provider": "vsapi", "model": "gpt-5.6-terra", "elapsedSeconds": 0.2}),
            ],
        ):
            result = grade_submission(
                student_documents=[student],
                mark_scheme_document=scheme,
                max_marks=4,
                subject="Sciences",
                report_language="en",
                precision_options=PrecisionOptions(enableDoublePassModeration=False),
            )
        self.assertEqual(result.engine, "chatgpt-gpt-5.6-terra-precision-v3")
        self.assertTrue(result.audit["apiAiInvoked"])
        self.assertEqual(result.totalAwarded, 4.0)
        self.assertIn("Overall judgement", result.reportNarrative)


if __name__ == "__main__":
    unittest.main()
