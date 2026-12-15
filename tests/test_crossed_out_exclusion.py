from __future__ import annotations

import io
import json
import unittest
import zipfile

from PIL import Image, ImageDraw

from gradeforge import __version__
from gradeforge.answer_router import collect_student_segments
from gradeforge.extraction import UploadedDocument, extract_document
from gradeforge.handwriting_ocr import (
    _resolve_rubric_question_label,
    transcribe_handwritten_pages_multimodal,
)
from gradeforge.ocr_enhance import is_opaque_scribble_blob, reconstruct_layout_from_boxes
from gradeforge.precision import (
    build_precision_question_contexts,
    finalize_question_breakdown_item,
    fuse_mapped_script_answers,
)
from gradeforge.rubric import grade_with_rules, strip_crossed_out_text_markup
from gradeforge.schemas import (
    AtomicMarkPoint,
    BreakdownItem,
    ExtractedDocument,
    MarkingResult,
    PrecisionOptions,
    RubricItem,
)
from gradeforge.spatial_layout import align_breakdown_to_spatial_pages
from gradeforge.workflow import sync_handwriting_segments_to_spatial_pages


def _make_blank_png_bytes(width: int = 800, height: int = 1100) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _make_docx_with_strikethrough() -> bytes:
    doc_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p>
      <w:r><w:t>1. Answer: </w:t></w:r>
      <w:r><w:rPr><w:strike/></w:rPr><w:t>Router directs packets</w:t></w:r>
      <w:r><w:t> Server stores shared files.</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>2. Answer: </w:t></w:r>
      <w:r><w:rPr><w:dstrike/></w:rPr><w:t>Compiler translates line by line</w:t></w:r>
      <w:del><w:r><w:delText>Deleted revision text</w:delText></w:r></w:del>
    </w:p>
    <w:p>
      <w:r><w:rPr><w:strike w:val="0"/></w:rPr><w:t>3. Distribution X ~ B(10, 0.5) active text.</w:t></w:r>
    </w:p>
  </w:body>
</w:document>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _make_pdf_with_strikeout_annot() -> bytes:
    import pymupdf as fitz

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "1. Correct active answer: Client runs local UI.")
    r_strike = page.insert_text((72, 150), "2. Crossed out PDF annotation answer: Wrong compiler guess.")
    # Wrap second line cleanly in a StrikeOut annotation
    rect = fitz.Rect(70, 136, 460, 156) if not isinstance(r_strike, fitz.Rect) else r_strike
    page.add_strikeout_annot(rect)
    return doc.tobytes()


class V38CrossedOutExclusionTests(unittest.TestCase):
    def test_version_is_at_least_3_8_0(self) -> None:
        parts = tuple(int(x) for x in __version__.split(".")[:3])
        self.assertGreaterEqual(parts, (3, 8, 0))

    def test_strip_crossed_out_markup_preserves_math_tilde_and_fractions(self) -> None:
        raw = (
            r"1. Random variable X ~ B(10, 0.3) and \frac{5a+12b}{13} approx ~3.14. "
            "~~Compiler translates line by line~~ Interpreter translates line by line. "
            "<del>Old wrong branch</del> <s>Wrong token</s> [Crossed out: 400] "
            "w\u0336r\u0336o\u0336n\u0336g\u0336"
        )
        cleaned, removed = strip_crossed_out_text_markup(raw)
        self.assertIn("X ~ B(10, 0.3)", cleaned)
        self.assertIn(r"\frac{5a+12b}{13}", cleaned)
        self.assertIn("~3.14", cleaned)
        self.assertIn("Interpreter translates line by line", cleaned)
        self.assertNotIn("Compiler", cleaned)
        self.assertNotIn("Old wrong branch", cleaned)
        self.assertNotIn("Wrong token", cleaned)
        self.assertNotIn("400", cleaned)
        self.assertNotIn("wrong", cleaned)
        self.assertEqual(
            removed,
            [
                "Compiler translates line by line",
                "Old wrong branch",
                "Wrong token",
                "400",
                "wrong",
            ],
        )

    def test_resolve_rubric_question_label_strips_q_and_question_prefixes(self) -> None:
        norm_map = {"1": "1", "2a": "2(A)", "2b": "2(B)", "3a": "3(A)"}
        self.assertEqual(_resolve_rubric_question_label("Q1", norm_to_canonical=norm_map), "1")
        self.assertEqual(_resolve_rubric_question_label("Question 1", norm_to_canonical=norm_map), "1")
        self.assertEqual(_resolve_rubric_question_label("1(a)", norm_to_canonical=norm_map), "1")
        self.assertEqual(_resolve_rubric_question_label("Q2(a)", norm_to_canonical=norm_map), "2(A)")
        self.assertEqual(_resolve_rubric_question_label("Question 3(a)", norm_to_canonical=norm_map), "3(A)")

    def test_wholly_crossed_out_answer_stays_blank_and_unresurrected(self) -> None:
        rubric = [
            RubricItem(
                questionNumber="1",
                maxQuestionMarks=2.0,
                criteria="B1: Interpreter translates line by line\nB1: Executes immediately",
                atomicPoints=[
                    AtomicMarkPoint(pointId="B1", markCode="B1", markType="B", requirement="Translates line by line", maxMarks=1.0),
                    AtomicMarkPoint(pointId="B2", markCode="B1", markType="B", requirement="Executes immediately", maxMarks=1.0),
                ],
            ),
            RubricItem(
                questionNumber="2",
                maxQuestionMarks=1.0,
                criteria="B1: Server stores shared files",
                atomicPoints=[
                    AtomicMarkPoint(pointId="B1", markCode="B1", markType="B", requirement="Server stores shared files", maxMarks=1.0),
                ],
            ),
        ]
        pages_meta = [
            {
                "pageNumber": 2,
                "sourcePage": 2,
                "fileName": "script.pdf",
                "pngBytes": _make_blank_png_bytes(),
                "hasHandwritingOverlay": True,
                "explicitMainQuestion": 1,
                "lines": [],
            }
        ]

        def mock_vlm(prompt: str, **kwargs):
            return (
                json.dumps(
                    {
                        "segments": [
                            {
                                "page": 2,
                                "questionNumber": "Q1",
                                "column": "full",
                                "graphicType": "none",
                                "isBlank": True,
                                "box_2d": [200, 80, 420, 820],
                                "crossedOutText": ["Compiler translates and executes line by line"],
                                "crossedOutBoxes": [[210, 90, 390, 800]],
                                "transcription": "",
                            },
                            {
                                "page": 2,
                                "questionNumber": "2",
                                "column": "full",
                                "graphicType": "none",
                                "isBlank": False,
                                "box_2d": [480, 80, 560, 700],
                                "crossedOutText": [],
                                "transcription": "Server stores shared files.",
                            },
                        ]
                    }
                ),
                {"usage": {"inputTokens": 100, "outputTokens": 50}},
            )

        vision_mapped, v_tel = transcribe_handwritten_pages_multimodal(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Computer Science",
            effort="medium",
            api_caller=mock_vlm,
            parse_json_fn=json.loads,
        )
        self.assertIn("2", vision_mapped)
        self.assertNotIn("1", vision_mapped)
        self.assertIn("1", v_tel["explicitlyBlankQuestions"])
        self.assertEqual(v_tel["crossedOutByQuestion"]["1"], ["Compiler translates and executes line by line"])
        self.assertEqual(v_tel["transcribedPages"], [2])

        # Even if on-device OCR read >3 words of the crossed-out Q1 line, fusion must keep Q1 blank!
        on_dev_mapped = {
            "1": ("Compiler translates and executes line by line", "question-heading"),
            "2": ("Server stores shared files.", "question-heading"),
        }
        fused = fuse_mapped_script_answers(
            on_dev_mapped,
            vision_mapped,
            vision_explicit_blanks=v_tel["explicitlyBlankQuestions"],
            crossed_out_by_question=v_tel["crossedOutByQuestion"],
        )
        self.assertNotIn("1", fused)
        self.assertIn("2", fused)

        # Answer router must NOT harvest the omitted crossed-out line on page 2 as an unclaimed block!
        raw_student = "--- PDF PAGE 2 OCR ---\n1. Explain interpreter\nCompiler translates and executes line by line\n2. Server stores shared files."
        segs = collect_student_segments(
            fused,
            raw_student,
            {},
            pages_meta,
            vision_transcribed_pages=v_tel["transcribedPages"],
            crossed_out_snippets=["Compiler translates and executes line by line"],
        )
        seg_texts = " ".join(s["text"] for s in segs)
        self.assertNotIn("Compiler translates", seg_texts)

        contexts = build_precision_question_contexts(
            rubric=rubric,
            student_text=raw_student,
            marker_specs_text="",
            manual_context="",
            subject="Computer Science",
            memory_rows=[],
            precomputed_mapped_answers=fused,
            vision_explicit_blanks=v_tel["explicitlyBlankQuestions"],
            crossed_out_by_question=v_tel["crossedOutByQuestion"],
            has_multimodal_images=True,
        )
        q1_ctx = next(c for c in contexts if c["questionNumber"] == "1")
        self.assertEqual(q1_ctx["studentAnswerEvidence"], "")
        self.assertTrue(q1_ctx["explicitlyBlankQuestion"])

        # Even if an LLM tried to hallucinate 2/2 from the crossed-out text, finalize revokes it to 0!
        q1_row, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1",
                "marks": 2.0,
                "pointLedger": [
                    {"pointId": "B1", "markCode": "B1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "translates line by line"},
                    {"pointId": "B2", "markCode": "B1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "executes"},
                ],
            },
            context=q1_ctx,
            full_student_text=raw_student,
            precision=PrecisionOptions(),
        )
        self.assertEqual(q1_row.marks, 0.0)

    def test_crossed_out_wrong_attempt_with_clean_replacement_drops_ondevice_noise_and_awards_replacement(self) -> None:
        rubric = [
            RubricItem(
                questionNumber="3(A)",
                maxQuestionMarks=4.0,
                criteria="B1: dy/dx = -9/x^2\nM1: m_N = t^2\nM1: y - 3/t = t^2(x - 3t)\nA1: ty - t^3 x = 3 - 3t^4",
                atomicPoints=[
                    AtomicMarkPoint(pointId="B1", markCode="B1", markType="B", requirement="dy/dx = -9/x^2", maxMarks=1.0),
                    AtomicMarkPoint(pointId="M1", markCode="M1", markType="M", requirement="m_N = t^2", maxMarks=1.0),
                    AtomicMarkPoint(pointId="M2", markCode="M2", markType="M", requirement="point-gradient form", maxMarks=1.0),
                    AtomicMarkPoint(pointId="A1", markCode="A1", markType="A", requirement="ty - t^3 x = 3 - 3t^4", maxMarks=1.0),
                ],
            )
        ]
        vis_mapped = {
            "3(A)": (
                "a) dy/dx = -9x^-2\nm_N = t^2\ny - 3/t = t^2(x - 3t)\nty - t^3 x = 3 - 3t^4",
                "multimodal-handwriting-ocr",
            )
        }
        # On-device OCR still picked up crossed-out rough attempt ('Normal: -1/9 x^2')!
        on_dev_mapped = {
            "3(A)": (
                "Normal: -1/9 x^2 f(x) = 1/9 x^3 dy/dx = -9x^-2\nty - t^3 x = 3 - 3t^4",
                "question-heading",
            )
        }
        crossed_by_q = {"3(A)": ["dy/dx = -9x^-2", "Normal: -1/9 x^2 f(x) = 1/9 x^3"]}
        fused = fuse_mapped_script_answers(
            on_dev_mapped,
            vis_mapped,
            crossed_out_by_question=crossed_by_q,
        )
        ans_text, ans_src = fused["3(A)"]
        self.assertEqual(ans_src, "multimodal-handwriting-ocr")
        self.assertNotIn("[On-Device OCR]", ans_text)
        self.assertNotIn("Normal: -1/9 x^2", ans_text)
        # Rewritten expression inside active Vision answer must still be preserved!
        self.assertIn("dy/dx = -9x^-2", ans_text)

        # Crossing out 'Compiler' in Q1 must NOT delete active 'Compiler' in Q2!
        cross_q_fused = fuse_mapped_script_answers(
            {"1": ("", "question-heading"), "2": ("Compiler compiles whole program", "question-heading")},
            {"2": ("Compiler compiles whole program", "multimodal-handwriting-ocr")},
            vision_explicit_blanks=["1"],
            crossed_out_by_question={"1": ["Compiler"]},
        )
        self.assertNotIn("1", cross_q_fused)
        self.assertIn("Compiler compiles whole program", cross_q_fused["2"][0])

        # Rewritten expression inside active answer must still earn full marks!
        ctxs = build_precision_question_contexts(
            rubric=rubric,
            student_text=ans_text,
            marker_specs_text="",
            manual_context="",
            subject="Further Mathematics",
            memory_rows=[],
            precomputed_mapped_answers=fused,
            crossed_out_by_question=crossed_by_q,
        )
        self.assertIn("dy/dx = -9x^-2", ctxs[0]["studentAnswerEvidence"])
        row, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)",
                "marks": 4.0,
                "pointLedger": [
                    {"pointId": "B1", "markCode": "B1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "dy/dx = -9x^-2"},
                    {"pointId": "M1", "markCode": "M1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "m_N = t^2"},
                    {"pointId": "M2", "markCode": "M2", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "y - 3/t = t^2(x - 3t)"},
                    {"pointId": "A1", "markCode": "A1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "ty - t^3 x = 3 - 3t^4"},
                ],
            },
            context=ctxs[0],
            full_student_text=ans_text,
            precision=PrecisionOptions(),
        )
        self.assertEqual(row.marks, 4.0)

    def test_crossed_out_m1_revocation_cascades_to_a1(self) -> None:
        item = RubricItem(
            questionNumber="4(C)",
            maxQuestionMarks=2.0,
            criteria="M1: 10 * 256 + 4\nA1: 2564",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="M1", markType="M", requirement="10 * 256 + 4", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="A1", markType="A", requirement="2564", maxMarks=1.0),
            ],
        )
        ctx = {
            "rubricItem": item,
            "questionNumber": "4(C)",
            "maxQuestionMarks": 2.0,
            "studentAnswerEvidence": "unrelated clean scratch 999",
            "crossedOutSnippets": ["10 * 256 + 4 = 2564"],
            "hasMultimodalPageImage": True,
            "explicitlyBlankQuestion": False,
        }
        row, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "4(C)",
                "marks": 2.0,
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "10 * 256 + 4"},
                    {"pointId": "P2", "markCode": "A1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "verbatimQuote": "2564"},
                ],
            },
            context=ctx,
            full_student_text="unrelated clean scratch 999",
            precision=PrecisionOptions(),
        )
        self.assertEqual(row.pointLedger[0].awardedMarks, 0.0)
        self.assertEqual(row.pointLedger[1].awardedMarks, 0.0)
        self.assertEqual(row.marks, 0.0)


    def test_docx_pdf_strikeout_annotations_and_scribble_blob_excluded(self) -> None:
        docx_doc = extract_document(
            UploadedDocument(
                role="student_paper",
                file_name="student.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                data=_make_docx_with_strikethrough(),
            )
        )
        self.assertIn("Server stores shared files", docx_doc.text)
        self.assertIn("X ~ B(10, 0.5)", docx_doc.text)
        self.assertNotIn("Router directs packets", docx_doc.text)
        self.assertNotIn("Compiler translates", docx_doc.text)
        self.assertNotIn("Deleted revision", docx_doc.text)

        pdf_doc = extract_document(
            UploadedDocument(
                role="student_paper",
                file_name="student_struck.pdf",
                content_type="application/pdf",
                data=_make_pdf_with_strikeout_annot(),
            )
        )
        self.assertIn("Client runs local UI", pdf_doc.text)
        self.assertNotIn("Wrong compiler guess", pdf_doc.text)

        # Deterministic rubric pre-check must score 0 on a struck-through markdown answer
        ms_doc = ExtractedDocument(
            role="mark_scheme",
            fileName="ms.txt",
            contentType="text/plain",
            text="2. Compiler translates line by line [1]",
        )
        det = grade_with_rules(
            student_documents=[
                ExtractedDocument(
                    role="student_paper",
                    fileName="s.txt",
                    contentType="text/plain",
                    text="2. ~~Compiler translates line by line~~",
                )
            ],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=1.0,
            subject="Computer Science",
        )
        self.assertEqual(det.totalAwarded, 0.0)

        # Dense opaque scribble rectangle should trigger `is_opaque_scribble_blob` while white empty box does not
        img = Image.new("RGB", (1000, 1400), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([200, 300, 320, 340], fill=(15, 15, 15))
        blob_box = {"x": 0.20, "top": 300 / 1400, "w": 0.12, "h": 40 / 1400, "text": "scribble"}
        clean_box = {"x": 0.45, "top": 300 / 1400, "w": 0.12, "h": 40 / 1400, "text": "active"}
        self.assertTrue(is_opaque_scribble_blob(img, blob_box))
        self.assertFalse(is_opaque_scribble_blob(img, clean_box))
        layout_txt, _, _ = reconstruct_layout_from_boxes([{**blob_box, "isCrossedOut": True}, clean_box])
        self.assertEqual(layout_txt, "active")

    def test_spatial_highlights_exclude_crossed_out_boxes_and_lines(self) -> None:
        pages_meta = [
            {
                "pageNumber": 2,
                "crossedOutBoxes": [(0.10, 0.30, 0.40, 0.06)],
                "crossedOutSnippets": ["Normal: -1/9 x^2"],
                "handwritingSegments": [
                    {
                        "page": 2,
                        "questionNumber": "3(A)",
                        "column": "full",
                        "graphicType": "none",
                        "normBox": (0.10, 0.55, 0.50, 0.08),
                        "transcription": "m_N = t^2",
                    }
                ],
            }
        ]
        spatial_pages = [
            {
                "pageNumber": 2,
                "sourcePage": 2,
                "fileName": "script.pdf",
                "width": 960,
                "height": 1356,
                "imageUrl": "",
                "lines": [
                    {"page": 2, "text": "Normal: -1/9 x^2", "x": 0.12, "y": 0.31, "w": 0.30, "h": 0.03, "words": []},
                    {"page": 2, "text": "m_N = t^2", "x": 0.12, "y": 0.56, "w": 0.22, "h": 0.03, "words": []},
                ],
            }
        ]
        sync_handwriting_segments_to_spatial_pages(pages_meta, spatial_pages)
        self.assertTrue(spatial_pages[0]["lines"][0].get("isCrossedOut"))

        from gradeforge.schemas import PointDecision

        res = MarkingResult(
            totalAwarded=1.0,
            maxMarks=1.0,
            overallFeedback="Good gradient step.",
            engine="test-engine",
            breakdown=[
                BreakdownItem(
                    questionNumber="3(A)",
                    marks=1.0,
                    maxQuestionMarks=1.0,
                    reasoning="Valid gradient.",
                    evidence=["m_N = t^2"],
                    pointLedger=[
                        PointDecision(
                            pointId="M1",
                            markCode="M1",
                            markType="M",
                            requirement="m_N = t^2",
                            status="awarded",
                            awardedMarks=1.0,
                            maxMarks=1.0,
                            verbatimQuote="m_N = t^2",
                            quoteVerified=True,
                        )
                    ],
                )
            ],
        )
        align_breakdown_to_spatial_pages(res, spatial_pages)
        segs = res.breakdown[0].answerSegments
        self.assertTrue(segs)
        # None of the highlight boxes may lie in the crossed-out y=0.30 band
        self.assertTrue(all(seg.y > 0.45 for seg in segs))


if __name__ == "__main__":
    unittest.main()
