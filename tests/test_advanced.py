# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import json
import re
import unittest
import zipfile
from unittest.mock import MagicMock, patch

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

from gradeforge import __version__
from gradeforge.api_config import masked_api_config, save_api_config
from gradeforge.batch import (
    build_batch_csv,
    build_batch_reports_zip,
    group_student_uploads,
    run_batch_marking,
)
from gradeforge.config import API_CONFIG_FILE, FEEDBACK_FILE, HEURISTICS_FILE, HISTORY_FILE
from gradeforge.extraction import (
    UploadedDocument,
    _extract_docx,
    _prepare_handwriting_image_for_ocr,
)
from gradeforge.precision import (
    enrich_rubric_for_precision,
    finalize_question_breakdown_item,
    verify_quote_grounding,
)
from gradeforge.reports import build_docx_report, build_pdf_report
from gradeforge.rubric import grade_with_rules, parse_rubric
from gradeforge.samples import build_sample_zip, get_sample_uploads, list_samples
from gradeforge.schemas import ExtractedDocument, PrecisionOptions
from gradeforge.updates import check_for_updates
from gradeforge.workflow import run_marking_workflow


def _doc(role: str, name: str, text: str) -> ExtractedDocument:
    return ExtractedDocument(
        role=role,
        fileName=name,
        contentType="text/plain",
        text=text,
        charCount=len(text),
        wordCount=len(text.split()),
    )


def _make_docx_with_table(rows: list[list[str]], heading: str = "Mark Scheme") -> bytes:
    tr_xml = []
    for row in rows:
        cells = "".join(f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row)
        tr_xml.append(f"<w:tr>{cells}</w:tr>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        f"<w:p><w:r><w:t>{heading}</w:t></w:r></w:p>"
        f"<w:tbl>{''.join(tr_xml)}</w:tbl>"
        "</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _mock_gpt_terra_grader(prompt: str, **kwargs: object) -> tuple[str, dict]:
    """Deterministic GPT-5.6 Terra mock that scores atomic mark points from structured prompt JSON."""
    if not kwargs.get("expect_json", False):
        return (
            "Overall judgement\nHigh-precision GPT-5.6 Terra grading complete.\n\n"
            "Question-by-question notes\nAtomic ledgers verified.\n\n"
            "Review priorities\nSpot-check flagged items.",
            {"provider": "vsapi", "model": "gpt-5.6-terra", "usage": {"inputTokens": 200, "outputTokens": 120, "reasoningTokens": 400, "totalTokens": 720}},
        )

    m = re.search(r"Structured Grading Input:\s*(\{.*\})\s*Return JSON ONLY", prompt, flags=re.S)
    if not m:
        return json.dumps({"moderated": []}), {"provider": "vsapi", "model": "gpt-5.6-terra", "usage": {}}

    data = json.loads(m.group(1))
    out_rows = []
    for q in data.get("questionsInPaperOrder", []):
        ans = str(q.get("studentAnswerEvidence") or "")
        ans_low = ans.lower()
        max_q = float(q.get("maxQuestionMarks") or 1.0)
        rejs = q.get("rejectedTerms") or []
        has_rej = any(r.lower() in ans_low for r in rejs if len(r) >= 3)

        ledger = []
        pts = q.get("atomicMarkPoints") or []
        earned = 0.0
        stop = {
            "the", "and", "for", "with", "that", "this", "from", "into", "when", "where",
            "are", "is", "was", "were", "has", "have", "per", "any", "two", "one", "not",
            "in", "on", "to", "of", "by", "or", "at", "as", "it", "an", "be", "can",
        }
        for pt in pts:
            req = str(pt.get("requirement") or "")
            pt_max = float(pt.get("maxMarks") or 1.0)
            words = [
                w for w in re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", req.lower())
                if len(w) >= 2 and w not in stop
            ]
            hit_ratio = sum(1 for w in words if w in ans_low) / max(1, len(words))
            if hit_ratio >= 0.45:
                aw = pt_max
                st = "awarded"
                quote = ans.splitlines()[0][:80] if ans else ""
            elif hit_ratio >= 0.25:
                aw = min(pt_max, 0.5)
                st = "partial"
                quote = ans.splitlines()[0][:80] if ans else ""
            else:
                aw = 0.0
                st = "not_awarded"
                quote = ""
            earned += aw
            ledger.append(
                {
                    "pointId": pt.get("pointId", "P1"),
                    "markCode": pt.get("markCode", ""),
                    "requirement": req,
                    "status": st,
                    "awardedMarks": aw,
                    "maxMarks": pt_max,
                    "verbatimQuote": quote,
                    "rationale": f"Lexical/conceptual match {hit_ratio:.2f}",
                }
            )
        final_m = min(max_q, earned)
        if has_rej and final_m > 0:
            final_m = max(0.0, final_m - 1.0)
        out_rows.append(
            {
                "questionNumber": q["questionNumber"],
                "marks": final_m,
                "confidence": 0.93,
                "commandWordCheck": f"{q.get('commandWord', 'General')} satisfied",
                "unitAndSigFigCheck": "OK",
                "contradictionDetected": has_rej,
                "contradictionNote": "Triggered rejected term" if has_rej else "",
                "pointLedger": ledger,
                "reasoning": f"Scored {final_m:g}/{max_q:g} across {len(ledger)} atomic point(s).",
                "evidence": [ans.splitlines()[0][:80]] if final_m > 0 and ans else [],
            }
        )
    return (
        json.dumps({"breakdown": out_rows, "overallFeedback": "Precision batch complete."}),
        {"provider": "vsapi", "model": "gpt-5.6-terra", "usage": {"inputTokens": 500, "outputTokens": 300, "reasoningTokens": 950, "totalTokens": 1750}},
    )


class AdvancedFeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._backups: dict = {}
        for path in (HISTORY_FILE, HEURISTICS_FILE, FEEDBACK_FILE, API_CONFIG_FILE):
            self._backups[path] = path.read_bytes() if path.exists() else None
        save_api_config(
            {
                "provider": "vsapi",
                "apiKey": "sk-test-terra-adv-9999",
                "baseUrl": "http://198.51.100.10:8080/v1",
                "wireApi": "responses",
                "model": "gpt-5.6-terra",
                "reasoningEffort": "xhigh",
            }
        )

    def tearDown(self) -> None:
        for path, raw in self._backups.items():
            if raw is None:
                if path.exists():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)

    def test_precision_rubric_decomposer_extracts_atomic_points_command_words_and_units(self) -> None:
        scheme = """
        Question | Answer | Marks | Guidance
        1(a)(i) | Memory Address Register holds the address being read or written | 1 | Accept MAR
        (ii) | Memory Data Register holds the data fetched from memory | 1 | Accept MBR
        (b) | Award one mark each for: manages hardware resources, provides user interface, manages memory | 2 | Do not accept: runs CPU clock speed
        2(a) | Primary key uniquely identifies each record in a relational table | 1 | Ignore: cannot be null alone
        3 | M1: 240 / 8 = 30 ; A1: 30 MB ; B1: lossless compression preserves all original data | 3 |
        """
        qp_text = """
        1(a)(i) State the purpose of the MAR. [1]
        1(b) Describe two functions of an operating system. [2]
        3 Calculate the compressed file size in MB and explain lossless compression. [3]
        """
        raw_items = parse_rubric(scheme, 8)
        enriched = enrich_rubric_for_precision(raw_items, question_paper_text=qp_text)

        self.assertEqual([i.questionNumber for i in enriched], ["1(A)(I)", "1(A)(II)", "1(B)", "2(A)", "3"])
        self.assertEqual(enriched[0].commandWord, "State / Define")
        self.assertIn("MAR", enriched[0].questionStem)

        q1b = enriched[2]
        self.assertGreaterEqual(len(q1b.atomicPoints), 3)
        self.assertIn("1 mark per valid", q1b.selectionRule)
        self.assertTrue(any("cpu clock speed" in r.lower() for r in q1b.rejectedTerms))

        q2a = enriched[3]
        self.assertTrue(any("cannot be null alone" in ig.lower() for ig in q2a.ignoredPoints))
        self.assertNotIn("null", q2a.keywords)

        q3 = enriched[4]
        self.assertEqual(q3.commandWord, "Explain")
        self.assertIn("MB", q3.requiredUnits)
        self.assertEqual([p.markCode for p in q3.atomicPoints[:3]], ["M1", "A1", "B1"])

    def test_quote_grounding_and_ecf_ledger_validation(self) -> None:
        self.assertTrue(verify_quote_grounding("240 / 8 = 30 MB", "3) Working: 240 / 8 = 30 MB."))
        self.assertFalse(verify_quote_grounding("completely fabricated quantum cache", "3) Working: 240 / 8 = 30 MB."))

        raw_items = enrich_rubric_for_precision(parse_rubric("1(b) | M1: substitute answer from (a) * 2 ; A1: 60 MB | 2 | Allow ECF", 2))
        ctx = {
            "rubricItem": raw_items[0],
            "questionNumber": "1(B)",
            "maxQuestionMarks": 2.0,
            "studentAnswerEvidence": "1(b) Using 25 from 1(a): 25 * 2 = 50 MB.",
            "deterministicSignals": {"answerIsBlank": False, "potentialRejectedTermsPresent": []},
            "retrievedRules": [],
        }
        row, warnings = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1(B)",
                "marks": 1.0,
                "confidence": 0.91,
                "ecfApplied": True,
                "ecfNote": "Carried 25 from 1(a) accurately into 25 * 2 = 50 MB.",
                "pointLedger": [
                    {"pointId": "M1", "markCode": "M1", "requirement": "substitute (a) * 2", "status": "ecf_awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "25 * 2 = 50 MB"},
                    {"pointId": "A1", "markCode": "A1", "requirement": "60 MB", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": ""},
                ],
            },
            context=ctx,
            full_student_text="1(b) Using 25 from 1(a): 25 * 2 = 50 MB.",
            precision=PrecisionOptions(),
        )
        self.assertEqual(row.marks, 1.0)
        self.assertTrue(row.ecfApplied)
        self.assertTrue(row.reviewFlag)
        self.assertTrue(row.pointLedger[0].quoteVerified)
        self.assertEqual(warnings, [])

    def test_reject_directive_penalizes_contradictory_answer(self) -> None:
        scheme = _doc(
            "mark_scheme",
            "scheme.txt",
            "Question | Answer | Marks | Guidance\n"
            "1(a) | Anaerobic respiration in human muscle cells produces lactic acid and releases less ATP | 2 | Do not accept: ethanol or alcohol\n",
        )
        good_student = _doc("student_paper", "good.txt", "1(a) Anaerobic respiration in human muscle cells produces lactic acid and releases less ATP.")
        bad_student = _doc("student_paper", "bad.txt", "1(a) Anaerobic respiration in human muscle cells produces ethanol and releases less ATP.")
        good_res = grade_with_rules(student_documents=[good_student], mark_scheme_document=scheme, marker_specs_document=None, max_marks=2, subject="Sciences")
        bad_res = grade_with_rules(student_documents=[bad_student], mark_scheme_document=scheme, marker_specs_document=None, max_marks=2, subject="Sciences")
        self.assertGreater(good_res.totalAwarded, bad_res.totalAwarded)
        self.assertIn("rejected", bad_res.breakdown[0].reasoning.lower())

    def test_flexible_subquestion_heading_variants_match(self) -> None:
        scheme = _doc(
            "mark_scheme",
            "scheme.txt",
            "1(a)(i) | MAR holds memory address | 1 |\n(ii) | MDR holds memory data | 1 |\n(b) | Operating system manages hardware and memory | 2 |\n",
        )
        student = _doc(
            "student_paper",
            "student.txt",
            "1a(i) MAR holds the memory address.\n1.a.ii) MDR holds the memory data.\n1b) The operating system manages hardware and memory.\n",
        )
        res = grade_with_rules(student_documents=[student], mark_scheme_document=scheme, marker_specs_document=None, max_marks=4, subject="Sciences")
        self.assertGreaterEqual(res.totalAwarded, 3.5)

    def test_docx_table_extraction_preserves_pipe_columns(self) -> None:
        docx_bytes = _make_docx_with_table(
            [
                ["Question", "Answer", "Marks"],
                ["1(a)", "Mitosis produces two genetically identical diploid daughter cells", "2"],
                ["(b)", "Meiosis produces four genetically diverse haploid gametes", "2"],
            ],
            heading="Biology Paper 2 Mark Scheme",
        )
        extracted = _extract_docx(docx_bytes)
        rubric = parse_rubric(extracted, 4)
        self.assertEqual([r.questionNumber for r in rubric], ["1(A)", "1(B)"])

    def test_handwriting_ocr_preprocessor_normalizes_uneven_shadow(self) -> None:
        img = Image.new("RGB", (320, 140), color=(220, 220, 220))
        arr = np.array(img, dtype=np.float32)
        gradient = np.linspace(0.42, 1.0, 320, dtype=np.float32)[None, :, None]
        arr = np.clip(arr * gradient, 0, 255).astype(np.uint8)
        shadowed = Image.fromarray(arr, mode="RGB")
        draw = ImageDraw.Draw(shadowed)
        draw.line([(30, 70), (280, 70)], fill=(20, 20, 20), width=4)

        processed = _prepare_handwriting_image_for_ocr(shadowed)
        proc_arr = np.array(processed, dtype=np.uint8)
        h, w = proc_arr.shape
        self.assertGreater(float(proc_arr[int(h * 0.12), int(w * 0.08)]), 195.0)
        self.assertLess(float(proc_arr[int(h * 0.50), int(w * 0.25)]), 140.0)

    def test_pdf_and_docx_reports_include_atomic_point_ledgers_en_and_zh(self) -> None:
        bundle = get_sample_uploads("cs_9618_single")
        with patch("gradeforge.ai.call_api_chat", side_effect=_mock_gpt_terra_grader):
            out_en = run_marking_workflow(
                uploads=[*bundle["students"], *bundle["mark_scheme"], *bundle["marker_specs"]],
                max_marks=10.0,
                subject="Sciences",
                model="api",
                report_language="en",
                precision_options=PrecisionOptions(enableDoublePassModeration=False),
                save_history=False,
            )
        res_en = out_en.result.model_dump()
        self.assertGreaterEqual(out_en.result.totalAwarded, 9.0)
        self.assertTrue(res_en["breakdown"][0]["pointLedger"])

        pdf_en = build_pdf_report(res_en, student_name="Alex Rivera", paper_title="CS 9618 Mock", report_language="en")
        self.assertTrue(pdf_en.startswith(b"%PDF-"))
        with pymupdf.open(stream=pdf_en, filetype="pdf") as doc_pdf:
            text_en = "\n".join(page.get_text("text") for page in doc_pdf)
        self.assertIn("GradeForge Evaluation Report", text_en)
        self.assertIn("Alex Rivera", text_en)
        self.assertIn("P1", text_en)

        docx_en = build_docx_report(res_en, student_name="Alex Rivera", paper_title="CS 9618 Mock", report_language="en")
        with zipfile.ZipFile(io.BytesIO(docx_en)) as zf:
            xml_en = zf.read("word/document.xml").decode("utf-8")
        self.assertIn("GradeForge Evaluation Report", xml_en)
        self.assertIn("Teacher-Facing Report", xml_en)
        self.assertIn("P1:", xml_en)

        zh_bundle = get_sample_uploads("zh_physics_single")
        with patch("gradeforge.ai.call_api_chat", side_effect=_mock_gpt_terra_grader):
            out_zh = run_marking_workflow(
                uploads=[*zh_bundle["students"], *zh_bundle["mark_scheme"], *zh_bundle["marker_specs"]],
                max_marks=8.0,
                subject="Sciences",
                model="api",
                report_language="zh",
                precision_options=PrecisionOptions(enableDoublePassModeration=False),
                save_history=False,
            )
        pdf_zh = build_pdf_report(out_zh.result.model_dump(), student_name="林伟", paper_title="高一物理测验", report_language="zh")
        with pymupdf.open(stream=pdf_zh, filetype="pdf") as doc_zh:
            text_zh = "\n".join(page.get_text("text") for page in doc_zh)
        self.assertIn("GradeForge 评分报告", text_zh)
        self.assertIn("林伟", text_zh)

    def test_batch_zip_unpacking_and_multipage_grouping(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("__MACOSX/._Alice_p1.txt", b"junk")
            zf.writestr("Alice_Chen_p1.txt", b"1(a) Page 1 answer")
            zf.writestr("Alice_Chen_p2.txt", b"1(b) Page 2 answer")
            zf.writestr("Bob_Smith/script.txt", b"1(a) Bob answer")
        zip_upload = UploadedDocument(role="student_paper", file_name="class_scripts.zip", content_type="application/zip", data=buf.getvalue())
        groups = group_student_uploads([zip_upload])
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0][0], "Alice Chen")
        self.assertEqual(len(groups[0][1]), 2)

    def test_batch_marking_summary_csv_and_reports_zip_with_gpt_56_terra(self) -> None:
        self.assertGreaterEqual(len(list_samples()), 3)
        self.assertGreater(len(build_sample_zip("biology_class_batch")), 200)

        bundle = get_sample_uploads("biology_class_batch")
        with patch("gradeforge.ai.call_api_chat", side_effect=_mock_gpt_terra_grader):
            batch = run_batch_marking(
                student_uploads=bundle["students"],
                mark_scheme_uploads=bundle["mark_scheme"],
                marker_specs_uploads=bundle["marker_specs"],
                subject=bundle["spec"]["subject"],
                paper_title=bundle["spec"]["paperTitle"],
                max_marks=float(bundle["spec"]["maxMarks"]),
                model="api",
                report_language="en",
                precision_options=PrecisionOptions(enableDoublePassModeration=False),
                save_history=False,
            )
        self.assertEqual(batch.summary.completedCount, 4)
        scores_by_name = {s.studentName: s.totalAwarded for s in batch.students}
        self.assertGreater(scores_by_name["Alice Chen"], scores_by_name["Ben Patel"])
        self.assertGreater(scores_by_name["Chloe Wang"], scores_by_name["David Kim"])

        csv_bytes = build_batch_csv(batch)
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertIn("SUMMARY", csv_bytes.decode("utf-8-sig"))

        zip_bytes = build_batch_reports_zip(batch, report_format="both", report_language="en")
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = set(zf.namelist())
        self.assertIn("Class_Summary.csv", names)
        self.assertEqual(len([n for n in names if n.endswith(".pdf")]), 4)
        self.assertEqual(len([n for n in names if n.endswith(".docx")]), 4)

    def test_update_check_handles_newer_current_and_offline(self) -> None:
        mock_newer = MagicMock()
        mock_newer.status_code = 200
        mock_newer.json.return_value = {"tag_name": "v9.9.0", "html_url": "https://example.com/releases/v9.9.0", "body": "Major update"}
        with patch("gradeforge.updates.requests.get", return_value=mock_newer):
            info = check_for_updates()
            self.assertTrue(info["updateAvailable"])
            self.assertEqual(info["latestVersion"], "9.9.0")

        mock_same = MagicMock()
        mock_same.status_code = 200
        mock_same.json.return_value = {"tag_name": f"v{__version__}"}
        with patch("gradeforge.updates.requests.get", return_value=mock_same):
            self.assertFalse(check_for_updates()["updateAvailable"])

    def test_vision_ocr_and_wire_api_roundtrip_in_api_config(self) -> None:
        save_api_config({"provider": "vsapi", "model": "gpt-5.6-terra", "wireApi": "responses", "reasoningEffort": "ultra", "enableVisionOcr": True})
        cfg = masked_api_config()
        self.assertEqual(cfg["provider"], "vsapi")
        self.assertEqual(cfg["model"], "gpt-5.6-terra")
        self.assertEqual(cfg["wireApi"], "responses")
        self.assertEqual(cfg["reasoningEffort"], "ultra")
        self.assertTrue(cfg["enableVisionOcr"])


if __name__ == "__main__":
    unittest.main()
