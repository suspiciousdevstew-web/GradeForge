from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image, ImageDraw

from gradeforge.api_config import _call_deepseek
from gradeforge.extraction import UploadedDocument, _import_pymupdf
from gradeforge.handwriting_ocr import is_effectively_blank_handwriting
from gradeforge.narrative import (
    clean_report_text,
    generate_report_narrative,
    looks_unusable_report_text,
    populate_student_feedback,
    rank_student_summary_highlights,
)
from gradeforge.precision import (
    decompose_rubric_item,
    finalize_question_breakdown_item,
)
from gradeforge.rag import retrieve_scoped_rules
from gradeforge.reports import build_pdf_report, build_report_html
from gradeforge.rubric import map_student_answers_and_stems_by_question, parse_rubric
from gradeforge.schemas import BreakdownItem, MarkingResult, PrecisionOptions, RubricItem
from gradeforge.spatial_layout import (
    align_page_to_blank_template_homography,
    crop_question_zone_images,
    extract_spatial_pages,
    extract_template_question_zones,
    isolate_handwritten_ink_image,
    render_blank_qp_templates,
)


def _make_blank_qp_and_student_pdf() -> tuple[bytes, Image.Image, Image.Image]:
    """Create a realistic Cambridge-style blank Question Paper PDF + rotated/warped student page with $2^{16}$."""
    fitz = _import_pymupdf()
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((285, 36), "4", fontsize=11)
    page.insert_text((48, 72), "9618/12 Cambridge International AS & A Level June 2023", fontsize=9)
    # Q2(a) table with printed Row 3 'Logical schema'
    page.draw_rect(fitz.Rect(48, 96, 545, 220))
    page.draw_line((220, 96), (220, 220))
    page.insert_text((56, 114), "2 (a) Complete the database schema table below.", fontsize=11)
    page.insert_text((56, 152), "Schema name", fontsize=10)
    page.insert_text((232, 152), "Description", fontsize=10)
    page.insert_text((56, 196), "Logical schema", fontsize=10)
    page.insert_text((232, 196), "Overview of tables, fields and relationships", fontsize=10)
    page.insert_text((518, 214), "[2]", fontsize=11)

    # Q4(a) dotted space with [1] bracket
    page.insert_text((48, 275), "4 (a) State the maximum number of memory locations addressable by a 16-bit bus.", fontsize=11)
    page.insert_text((48, 332), "........................................................................................ [1]", fontsize=11)

    # Q4(c) Working + Answer line with [2] bracket
    page.insert_text((48, 390), "(c) Convert the hexadecimal number A04 into denary. Show your working.", fontsize=11)
    page.insert_text((48, 430), "Working ................................................................................", fontsize=10)
    page.insert_text((48, 488), "Answer ................................................................................. [2]", fontsize=11)

    pdf_bytes = doc.tobytes()
    pix = page.get_pixmap(dpi=190, alpha=False)
    clean_rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    # Draw handwritten blue ink on student copy (`2^16` in Q4(a) and `10*256+4=2564` / `2564` in Q4(c))
    student_rgb = clean_rgb.copy()
    draw = ImageDraw.Draw(student_rgb)
    sx = clean_rgb.width / 595.0
    sy = clean_rgb.height / 842.0
    # Tiny handwritten superscript 2^16 in Q4(a)
    draw.line([(int(90 * sx), int(315 * sy)), (int(108 * sx), int(315 * sy))], fill=(15, 45, 195), width=3)
    draw.rectangle([int(92 * sx), int(302 * sy), int(126 * sx), int(324 * sy)], outline=(15, 45, 195), width=3)
    # Apply slight perspective warp to student_rgb so homography must recover exact registration
    import cv2

    arr = np.asarray(student_rgb, dtype=np.uint8)
    h, w = arr.shape[:2]
    src = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    dst = np.float32([[14, 10], [w - 18, 6], [w - 8, h - 14], [8, h - 10]])
    M = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(arr, M, (w, h), borderValue=(255, 255, 255))
    doc.close()
    return pdf_bytes, clean_rgb, Image.fromarray(warped, mode="RGB")


class GradeForgeV32ArchitecturalFixesTests(unittest.TestCase):
    def test_stage1_homography_ink_isolation_and_question_mark_blanks(self) -> None:
        qp_pdf, clean_rgb, warped_student_rgb = _make_blank_qp_and_student_pdf()
        templates = render_blank_qp_templates(
            [UploadedDocument(role="question_paper", file_name="qp.pdf", content_type="application/pdf", data=qp_pdf)]
        )
        self.assertEqual(len(templates), 1)

        aligned_rgb, ok, inliers = align_page_to_blank_template_homography(warped_student_rgb, clean_rgb)
        self.assertTrue(ok)
        self.assertGreaterEqual(inliers, 12)
        self.assertEqual(aligned_rgb.size, clean_rgb.size)

        ink_only = isolate_handwritten_ink_image(aligned_rgb, clean_rgb)
        ink_arr = np.asarray(ink_only, dtype=np.uint8)
        sx = clean_rgb.width / 595.0
        sy = clean_rgb.height / 842.0
        # Printed 'Logical schema' table row (y ~ 184..204) must be masked out to near-pure white
        printed_patch = ink_arr[int(184 * sy) : int(204 * sy), int(52 * sx) : int(200 * sx)]
        self.assertGreater(float(printed_patch.mean()), 252.0)
        # Handwritten blue ink in Q4(a) (y ~ 300..326) must survive intact!
        hw_patch = ink_arr[int(300 * sy) : int(326 * sy), int(88 * sx) : int(130 * sx)]
        self.assertLess(float(hw_patch.min()), 210.0)

        # Standalone '?' marks ('Q2(a)', 'Q3(a)') must be treated as explicit blanks
        for qmark in ("?", "??", "???", "Answer: ?", "(a) ?"):
            self.assertTrue(is_effectively_blank_handwriting(qmark), f"Expected {qmark!r} to be blank")
        self.assertFalse(is_effectively_blank_handwriting("2^16"))
        self.assertFalse(is_effectively_blank_handwriting("HDMI"))

    def test_stage2_template_coordinate_slicing_and_no_shared_working_zones(self) -> None:
        qp_pdf, _clean_rgb, warped_student_rgb = _make_blank_qp_and_student_pdf()
        buf = io.BytesIO()
        warped_student_rgb.save(buf, format="PNG")
        qp_up = UploadedDocument(role="question_paper", file_name="qp.pdf", content_type="application/pdf", data=qp_pdf)
        st_up = UploadedDocument(role="student_paper", file_name="page4.png", content_type="image/png", data=buf.getvalue())

        templates = render_blank_qp_templates([qp_up])
        rubric = [
            RubricItem(questionNumber="2(A)", maxQuestionMarks=2, criteria="Physical schema ; External schema"),
            RubricItem(questionNumber="4(A)", maxQuestionMarks=1, criteria="2^16 // 65536"),
            RubricItem(questionNumber="4(C)", maxQuestionMarks=2, criteria="M1: 10 * 256 + 4 ; A1: 2564"),
        ]
        zones = extract_template_question_zones(templates, rubric, descender_buffer=0.06)
        self.assertIn("2a", zones)
        self.assertIn("4a", zones)
        self.assertIn("4c", zones)
        # Strict non-overlapping y-bounds: 2(a) ends strictly before 4(a), and 4(a) ends strictly before 4(c)
        self.assertLess(zones["2a"]["y_end"], zones["4a"]["y_start"] + 0.01)
        self.assertLess(zones["4a"]["y_end"], zones["4c"]["y_start"] + 0.01)
        # Separate Working box & Answer line box extracted on Q4(c)
        self.assertIn("workingBox", zones["4c"])
        self.assertIn("answerLineBox", zones["4c"])

        spatial_pages = extract_spatial_pages([st_up], question_paper_uploads=[qp_up])
        crops = crop_question_zone_images(spatial_pages, rubric, template_pages=templates)
        self.assertIn("4a", crops)
        self.assertNotIn("continuationCropPngBytes", crops["4a"])

        # Verify short Cambridge answers ('HDMI', 'Pre-compiled subroutines') are NEVER merged into Shared Working Zones
        cambridge_script = (
            "5 (c) (ii) Give one port used to connect a monitor. [1]\n"
            "HDMI .. [1]\n"
            "5 (d) (i) Explain two memory management tasks of an OS. [4]\n"
            "Allocates RAM frames to active processes and handles paging between RAM and virtual memory .. [4]\n"
            "7 (a) (i) Define a program library. [2]\n"
            "Pre-compiled subroutines that can be imported into programs .. [2]\n"
            "7 (a) (ii) Explain two benefits of DLLs. [4]\n"
            "? .. [4]\n"
            "7 (b) Identify the translator. [1]\n"
            "Interpreter .. [1]\n"
        )
        r_cam = [
            RubricItem(questionNumber="5(C)(II)", maxQuestionMarks=1, criteria="HDMI // DisplayPort"),
            RubricItem(questionNumber="5(D)(I)", maxQuestionMarks=4, criteria="Paging ; Segmentation"),
            RubricItem(questionNumber="7(A)(I)", maxQuestionMarks=2, criteria="Pre-compiled subroutines"),
            RubricItem(questionNumber="7(A)(II)", maxQuestionMarks=4, criteria="Saved memory"),
            RubricItem(questionNumber="7(B)", maxQuestionMarks=1, criteria="Interpreter"),
        ]
        mapped, _ = map_student_answers_and_stems_by_question(cambridge_script, r_cam)
        self.assertEqual(mapped["5(C)(II)"][0], "HDMI")
        self.assertNotIn("Shared Question", mapped["5(C)(II)"][0])
        self.assertIn("Pre-compiled subroutines", mapped["7(A)(I)"][0])
        self.assertNotIn("Interpreter", mapped["7(A)(I)"][0])
        self.assertEqual(mapped["7(B)"][0], "Interpreter")

    def test_stage3_ms_compiler_meta_stripping_table_fencing_describe_gate_and_scoped_rules(self) -> None:
        # 1. Embedded table in Q2(a) must NOT bleed into Q2(c)(i)
        ms_text = (
            "| Question | Answer | Marks |\n"
            "| 2(a) | Schema | Description | 2 |\n"
            "| Pass | Output | Count |\n"
            "| 1 | 0 | 5 |\n"
            "| 2(c)(i) | Presence check: verifies required field is not left empty | 2 |\n"
            "| 5(b) | for description ; Transfers control signals across components ; Carries clock pulses | 2 |\n"
            "| 7(a)(ii) | Mark in pairs ; 1 mark for benefit, 1 mark for expansion ; Reduces RAM usage ; DLL loaded only when needed | 4 |\n"
        )
        parsed = parse_rubric(ms_text, max_marks=10)
        by_q = {r.questionNumber: decompose_rubric_item(r) for r in parsed}
        self.assertIn("2(C)(I)", by_q)
        self.assertNotIn("table-row", by_q["2(C)(I)"].criteria)

        # 2. Examiner meta-instructions ('for description', 'Mark in pairs', '1 mark for benefit, 1 mark for expansion') stripped from atomic points
        q5b_reqs = [p.requirement.lower() for p in by_q["5(B)"].atomicPoints]
        self.assertTrue(all(r != "for description" for r in q5b_reqs))
        q7aii_reqs = [p.requirement.lower() for p in by_q["7(A)(II)"].atomicPoints]
        self.assertTrue(all("mark in pairs" not in r and "1 mark for benefit" not in r for r in q7aii_reqs))
        self.assertEqual(by_q["7(A)(II)"].scoringMeta.get("mode"), "paired_benefit_expansion")

        # 3. Command-word 'Describe' gate revokes bare noun labels ('Existence check') and vague stem echoes ('at a point')
        desc_rubric = decompose_rubric_item(
            RubricItem(
                questionNumber="2(C)(I)",
                maxQuestionMarks=1,
                commandWord="Describe / Outline",
                criteria="Checks that data has been entered and field is not left blank",
            ),
            question_stem="Describe one validation check used on the customer form.",
        )
        ctx_desc = {"rubricItem": desc_rubric, "studentAnswerEvidence": "Existence check", "detectedQuestionStem": ""}
        fin_bare, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "2(C)(I)",
                "marks": 1.0,
                "pointLedger": [
                    {
                        "pointId": "P1",
                        "markCode": "B1",
                        "requirement": desc_rubric.atomicPoints[0].requirement,
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "Existence check",
                        "rationale": "Named validation check.",
                    }
                ],
            },
            context=ctx_desc,
            full_student_text="Existence check",
            precision=PrecisionOptions(strictness="strict_exam_board", enforceCommandWords=True),
        )
        self.assertEqual(fin_bare.marks, 0.0)
        self.assertIn("Describe gate", fin_bare.commandWordCheck)

        # 4. Deterministic scoped rule lookup blocks external 'MB' unit rule from contaminating Q3
        stored_rules = [
            {
                "subject": "Computer Science",
                "paperCode": "9618/11",
                "questionId": "1(b)",
                "questionType": "Calculation",
                "rule": "Deduct 1 mark if required units MB missing in file size calculation.",
            },
            {
                "subject": "Computer Science",
                "paperCode": "9618/12",
                "questionId": "3(a)",
                "questionType": "Assembler",
                "rule": "First pass adds labels to symbol table; second pass generates machine code.",
            },
        ]
        q3_rules = retrieve_scoped_rules(
            subject="Computer Science",
            query="3(a) two-pass assembler symbol table",
            rows=stored_rules,
            paper_code="9618/12",
            question_id="3(a)",
            required_units=[],
        )
        self.assertEqual(len(q3_rules), 1)
        self.assertIn("symbol table", q3_rules[0]["rule"])
        self.assertTrue(all("MB" not in r["rule"] for r in q3_rules))

    def test_stage4_m1_a1_exempt_from_dedup_and_frozen_ledger_prose_sync(self) -> None:
        # 1. Q4(c): A04 = 2564 — [M1] working + [A1] final answer sharing '2564' MUST keep 2/2!
        q4c_item = decompose_rubric_item(
            RubricItem(
                questionNumber="4(C)",
                maxQuestionMarks=2,
                commandWord="Calculate / Derive",
                criteria="10 * 256 + 4 = 2564 ; 2564",
            ),
            question_stem="Convert hexadecimal A04 to denary. Show your working.",
        )
        student_q4c = "10 * 256 + 4 = 2564\nAnswer: 2564"
        fin_q4c, warns_q4c = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "4(C)",
                "marks": 2.0,
                "reasoning": "P1 and P2 are both credited for valid hex-to-denary working and final value 2564.",
                "pointLedger": [
                    {
                        "pointId": "P1",
                        "requirement": "10 * 256 + 4 = 2564",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "10 * 256 + 4 = 2564",
                        "rationale": "Valid multiplication working.",
                    },
                    {
                        "pointId": "P2",
                        "requirement": "2564",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "Answer: 2564",
                        "rationale": "Correct denary answer.",
                    },
                ],
            },
            context={"rubricItem": q4c_item, "studentAnswerEvidence": student_q4c, "detectedQuestionStem": ""},
            full_student_text=student_q4c,
            precision=PrecisionOptions(strictness="strict_exam_board", markGranularity=1.0),
        )
        self.assertEqual(fin_q4c.marks, 2.0)
        self.assertEqual(fin_q4c.pointLedger[0].markType, "M")
        self.assertEqual(fin_q4c.pointLedger[1].markType, "A")
        self.assertTrue(all("double-count" not in w for w in warns_q4c))

        # 2. Independent B-marks ('Q1(a)') DO still deduplicate single-clause double-counting AND sync prose afterwards!
        q1a_item = decompose_rubric_item(
            RubricItem(
                questionNumber="1(A)",
                maxQuestionMarks=2,
                commandWord="State / Define",
                criteria="Share files across network ; Centralised backup on server",
            ),
            question_stem="State two benefits of a LAN.",
        )
        student_q1a = "Users can share files over the network"
        fin_q1a, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1(A)",
                "marks": 2.0,
                "reasoning": "P1 and P2 are both credited.",
                "studentComment": "Full marks (2/2)!",
                "pointLedger": [
                    {
                        "pointId": "P1",
                        "markCode": "B1",
                        "requirement": "Share files across network",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "Users can share files over the network",
                        "rationale": "States file sharing.",
                    },
                    {
                        "pointId": "P2",
                        "markCode": "B1",
                        "requirement": "Centralised backup on server",
                        "status": "awarded",
                        "awardedMarks": 1.0,
                        "maxMarks": 1.0,
                        "verbatimQuote": "Users can share files over the network",
                        "rationale": "Also relates to network files.",
                    },
                ],
            },
            context={"rubricItem": q1a_item, "studentAnswerEvidence": student_q1a, "detectedQuestionStem": ""},
            full_student_text=student_q1a,
            precision=PrecisionOptions(strictness="strict_exam_board", markGranularity=1.0),
        )
        self.assertEqual(fin_q1a.marks, 1.0)
        self.assertNotIn("P1 and P2 are both credited", fin_q1a.reasoning)
        self.assertIn("1/2", fin_q1a.reasoning)
        self.assertEqual(fin_q1a.studentComment, "")  # Rebuilt cleanly downstream by populate_student_feedback!

    def test_stage5_sanitize_think_streams_and_chunked_teacher_report(self) -> None:
        # 1. DeepSeek reasoning_content MUST NEVER leak into content, and length/unclosed <think> triggers budget retry
        resp_1 = MagicMock()
        resp_1.status_code = 200
        resp_1.json.return_value = {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {
                        "content": "<think>We need answer as report. Need follow exact headings. Plain text only...",
                        "reasoning_content": "We need answer as report. Answer.. | 256",
                    },
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 2048},
        }
        resp_2 = MagicMock()
        resp_2.status_code = 200
        resp_2.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": "<think>Brief check.</think>Overall judgement\nClean final report.\n\nQuestion-by-question notes\nQ1: 2/2.\n\nReview priorities\nNone.",
                        "reasoning_content": "Internal monologue stays isolated.",
                    },
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 150},
        }
        with patch("gradeforge.api_config._post_json", side_effect=[resp_1, resp_2]) as mock_post:
            content, _usage, _mod = _call_deepseek(
                base_url="https://api.deepseek.com/v1",
                api_key="sk-test",
                model="deepseek-flash",
                system_prompt="Examiner",
                prompt="Write report",
                temperature=0.0,
                max_tokens=1400,
                timeout=30,
                expect_json=False,
                allow_model_cascade=False,
            )
            self.assertEqual(mock_post.call_count, 2)
            self.assertNotIn("<think>", content)
            self.assertNotIn("We need answer as report", content)
            self.assertIn("Overall judgement", content)

        # 2. Unclosed <think> or leaked scratchpad monologue is rejected by looks_unusable_report_text
        self.assertTrue(
            looks_unusable_report_text("<think>We need answer as report. Overall judgement\nQuestion-by-question notes")
        )
        self.assertTrue(
            looks_unusable_report_text(
                "We need answer as report. Need follow exact headings. Plain text only. Overall judgement\nQuestion-by-question notes"
            )
        )
        self.assertEqual(clean_report_text("<think>unclosed scratchpad"), "")

        # 3. 29-sub-question paper chunks teacher report synthesis across multiple calls instead of starving tokens
        rows_29 = [
            BreakdownItem(questionNumber=f"{(i // 4) + 1}({chr(65 + (i % 4))})", marks=1.0, maxQuestionMarks=2.0, reasoning="Partial.")
            for i in range(29)
        ]
        res_29 = MarkingResult(totalAwarded=29.0, maxMarks=58.0, breakdown=rows_29, overallFeedback="Done", engine="api")
        calls_made: list[int] = []

        def _fake_caller(prompt: str, **kwargs: object) -> tuple[str, dict[str, object]]:
            calls_made.append(int(kwargs.get("max_tokens") or 0))
            return ("Q1: Concise verified examiner note for this question chunk.", {"usage": {}})

        report_txt = generate_report_narrative(
            result=res_29,
            subject="Computer Science",
            provider={"provider": "deepseek", "model": "deepseek-flash"},
            report_language="en",
            api_caller=_fake_caller,
        )
        self.assertEqual(len(calls_made), 4)  # ceil(29 / 8) == 4 chunked calls
        self.assertIn("Overall judgement", report_txt)
        self.assertIn("Question-by-question notes", report_txt)

    def test_stage6_page1_summary_ranks_wipeouts_first_and_groups_parent_strengths(self) -> None:
        breakdown = [
            BreakdownItem(questionNumber="1(A)", marks=1, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="1(B)", marks=1, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="2(A)", marks=1, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="2(B)", marks=1, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="2(C)(I)", marks=0, maxQuestionMarks=1, reasoning=""),
            BreakdownItem(questionNumber="2(C)(II)", marks=1, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="2(C)(III)", marks=1, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="3(A)", marks=0, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="4(A)", marks=1, maxQuestionMarks=1, reasoning=""),
            BreakdownItem(questionNumber="4(B)", marks=3, maxQuestionMarks=3, reasoning=""),
            BreakdownItem(questionNumber="4(C)", marks=2, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="5(B)", marks=0, maxQuestionMarks=4, reasoning=""),
            BreakdownItem(questionNumber="5(D)(II)", marks=2, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="6(A)", marks=2, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="6(B)", marks=2, maxQuestionMarks=2, reasoning=""),
            BreakdownItem(questionNumber="7(A)(II)", marks=0, maxQuestionMarks=4, reasoning=""),
        ]
        strengths, targets = rank_student_summary_highlights(breakdown)
        # 0/4 wipeouts (Q5(B), Q7(A)(II)) MUST rank #1 and #2 in revision targets!
        self.assertTrue(targets[0].startswith("Q5(B) (0/4)"))
        self.assertTrue(targets[1].startswith("Q7(A)(II) (0/4)"))
        self.assertTrue(targets[2].startswith("Q3(A) (0/2)"))
        # Parent-level full-mark questions with max >= 3 (Q4: 6/6, Q6: 4/4) lead Strongest questions!
        self.assertEqual(strengths[:2], ["Q4 (6/6)", "Q6 (4/4)"])

        mr = MarkingResult(totalAwarded=17, maxMarks=33, breakdown=breakdown, overallFeedback="OK", engine="api")
        populate_student_feedback(mr, language="en")
        self.assertIn("Q4 (6/6), Q6 (4/4)", mr.studentSummary)
        self.assertIn("Q5(B) (0/4), Q7(A)(II) (0/4)", mr.studentSummary)
        html = build_report_html(mr.model_dump(), student_name="Alex", paper_title="9618/12")
        self.assertIn("Q5(B) (0/4)", html)
        pdf = build_pdf_report(mr.model_dump(), student_name="Alex", paper_title="9618/12")
        self.assertTrue(pdf.startswith(b"%PDF-"))



if __name__ == "__main__":
    unittest.main()
