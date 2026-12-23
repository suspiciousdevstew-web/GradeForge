# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
from pathlib import Path

from tests import PAPER_FIXTURES
import unittest

from PIL import Image

import gradeforge
from gradeforge.ai import configured_ai_status as ai_status
from gradeforge.chem_graphics import (
    is_chemistry_or_diagram_graphic_question,
    is_noisy_ocr_on_drawn_structure,
)
from gradeforge.extraction import UploadedDocument, extract_document
from gradeforge.generative_ai import _compress_image_for_gemini, _select_images_for_batch
from gradeforge.handwriting_ocr import _subject_ocr_guidance
from gradeforge.precision import (
    build_precision_question_contexts,
    enrich_rubric_for_precision,
    fuse_mapped_script_answers,
    normalize_question_key,
)
from gradeforge.rubric import parse_rubric
from gradeforge.schemas import BreakdownItem, MarkingResult, PointDecision
import gradeforge.spatial_layout as sl


CHEM_CORPUS_MS_21 = PAPER_FIXTURES / "CAIE_Chemistry_9701/2025_May-Jun_s25/9701_s25_ms_21.pdf"
CHEM_CORPUS_QP_21 = PAPER_FIXTURES / "CAIE_Chemistry_9701/2025_May-Jun_s25/9701_s25_qp_21.pdf"


class TestV451ChemistryGraphicsOcr(unittest.TestCase):
    def test_version_bumped_to_4_5_1(self) -> None:
        self.assertEqual(gradeforge.__version__, "6.1.0")
        self.assertEqual(ai_status()["hybridEngineVersion"], "6.1.0")
        ui_html = "\n".join(p.read_text(encoding="utf-8") for p in sorted((Path(__file__).resolve().parents[1] / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
        self.assertIn("GradeForge v6.1.0", ui_html)

    def test_noisy_bond_ocr_suppressed_during_vlm_structure_fusion(self) -> None:
        self.assertTrue(is_noisy_ocr_on_drawn_structure("O\n11 -Kon\nθ"))
        self.assertTrue(is_noisy_ocr_on_drawn_structure("ㆀ\nO"))
        self.assertFalse(is_noisy_ocr_on_drawn_structure("hydrolysis"))
        self.assertFalse(is_noisy_ocr_on_drawn_structure("CH3CH2OCOCH2COOCH2CH3"))

        fused = fuse_mapped_script_answers(
            {"5(a)": ("O\n11 -Kon\nθ", "spatial-ocr")},
            {
                "5(a)": (
                    "[Structure/Mechanism]: CH3CH2OCOCH2COOCH2CH3 (two ester links -COO-, central -CH2-, two ethyl groups)",
                    "multimodal-handwriting-ocr",
                )
            },
        )
        ans_txt, _src = fused["5(a)"]
        self.assertIn("CH3CH2OCOCH2COOCH2CH3", ans_txt)
        self.assertNotIn("11 -Kon", ans_txt)
        self.assertNotIn("[On-Device OCR]", ans_txt)

    def test_skeletal_vertex_counting_guidance_included_for_chemistry(self) -> None:
        guidance = _subject_ocr_guidance("CAIE A-Level Chemistry 9701", "M1 two ester links ; M2 rest of structure correct")
        self.assertIn("ETHYL (`-CH2CH3`)", guidance)
        self.assertIn("METHYL (`-CH3`)", guidance)
        self.assertIn("CH3CH2OCOCH2COOCH2CH3", guidance)

    @unittest.skipUnless(CHEM_CORPUS_MS_21.exists() and CHEM_CORPUS_QP_21.exists(), "CAIE 9701_s25_21 test corpus not mounted")
    def test_9701_s25_21_q5a_ms_diagram_stem_inheritance_and_full_structure_highlight(self) -> None:
        import pymupdf

        ms_doc = extract_document(
            UploadedDocument(
                role="mark_scheme",
                file_name="9701_s25_ms_21.pdf",
                content_type="application/pdf",
                data=CHEM_CORPUS_MS_21.read_bytes(),
            )
        )
        # Verify embedded raster diagrams extracted for Q3(a)(i) and Q5(a) while skipping preamble stamp icons
        self.assertIn("5a", ms_doc.referenceGraphics)
        self.assertIn("3ai", ms_doc.referenceGraphics)
        self.assertEqual(len(ms_doc.referenceGraphics), 2)

        # Slice Page 12 (Question 5) for fast deterministic spatial extraction
        src_pdf = pymupdf.open(str(CHEM_CORPUS_QP_21))
        sub_pdf = pymupdf.open()
        sub_pdf.insert_pdf(src_pdf, from_page=11, to_page=11)
        qp_up = UploadedDocument(
            role="student_paper",
            file_name="9701_s25_qp_21_p12.pdf",
            content_type="application/pdf",
            data=sub_pdf.tobytes(),
        )
        spatial_pages = sl.extract_spatial_pages([qp_up])
        self.assertEqual(len(spatial_pages), 1)

        raw_rubric = [r for r in parse_rubric(ms_doc.text, 60.0) if r.questionNumber.upper().startswith("5(")]
        enriched = enrich_rubric_for_precision(
            raw_rubric,
            mark_scheme_text=ms_doc.text,
            spatial_pages=spatial_pages,
            reference_graphics=ms_doc.referenceGraphics,
        )
        r5a = next(r for r in enriched if normalize_question_key(r.questionNumber) == "5a")

        # 1. Mark Scheme target diagram & reaction equation Fig. 5.1 inherited cleanly without student bond-OCR noise
        self.assertTrue(bool(r5a.referenceImageBase64))
        self.assertIn("[Official Mark Scheme Target Diagram Attached]", r5a.criteria)
        self.assertIn("HOOCCH2COOH", r5a.questionStem)
        self.assertIn("2CH3CH2OH", r5a.questionStem)
        self.assertNotIn("11 -Kon", r5a.questionStem)
        self.assertTrue(
            is_chemistry_or_diagram_graphic_question(
                r5a.questionStem, r5a.criteria, r5a.commandWord, has_reference_graphic=bool(r5a.referenceImageBase64)
            )
        )

        # 2. All 14 vector strokes (including 4 snap-to-line straight diagonal chemical bonds) & carbonyl tops captured
        crops = sl.crop_question_zone_images(spatial_pages, enriched)
        c5a = crops["5a"]
        self.assertEqual(c5a["inkStrokeCount"], 14)
        ux0, uy0, ux1, uy1 = c5a["freehandUnionBox"]
        self.assertLess(ux0, 0.155)
        self.assertLess(uy0, 0.190)
        self.assertGreater(ux1, 0.805)
        self.assertGreater(uy1, 0.320)
        self.assertLessEqual(c5a["crop_y_start"], 0.070)

        topo = c5a["vectorStructureTopology"]
        self.assertEqual(topo["carbonylDoubleBondCount"], 2)
        self.assertGreater(topo["leftTerminalSpan"], 0.14)
        self.assertGreater(topo["rightTerminalSpan"], 0.16)

        # 3. Multi-part Question 5 batch (6 sub-questions > 3) attaches high-clarity MS Target + Student comparison card!
        ctxs = build_precision_question_contexts(
            rubric=enriched,
            student_text="5(a) CH3CH2OCOCH2COOCH2CH3\n5(b) hydrolysis",
            marker_specs_text="",
            manual_context="",
            subject="Chemistry",
            memory_rows=[],
            has_multimodal_images=True,
        )
        self.assertGreaterEqual(len(ctxs), 6)
        pages_meta = [
            {
                "pageNumber": 1,
                "globalIndex": 1,
                "pngBytes": spatial_pages[0]["pngBytes"],
                "rawPngBytes": spatial_pages[0]["pngBytes"],
                "explicitMainQuestion": 5,
            }
        ]
        batch_imgs, _ = _select_images_for_batch(
            batch=ctxs,
            raw_student_text="",
            pages_meta=pages_meta,
            call_index=1,
            total_batches=1,
            zone_crops_by_q=crops,
        )
        self.assertEqual(len(batch_imgs), 2)  # Full Page 12 + High-Clarity Q5(A) Comparison Card
        compressed_card = _compress_image_for_gemini(batch_imgs[1], high_detail=True)
        self.assertEqual(compressed_card, batch_imgs[1])  # Zero lossy grayscale re-compression on structure card
        with Image.open(io.BytesIO(compressed_card)) as card_im:
            self.assertEqual(card_im.mode, "RGB")
            self.assertGreaterEqual(card_im.width, 1200)
            self.assertGreaterEqual(card_im.height, 900)

        # 4. Full-structure green highlight frames ENTIRE drawn diethyl propanedioate molecule (not single 'O' loop!)
        res = MarkingResult(
            totalAwarded=3.0,
            maxMarks=3.0,
            overallFeedback="Good",
            engine="test",
            rubric=enriched,
            breakdown=[
                BreakdownItem(
                    questionNumber="5(A)",
                    maxQuestionMarks=2.0,
                    marks=2.0,
                    scannedAnswer="[Structure/Mechanism]: CH3CH2OCOCH2COOCH2CH3",
                    reasoning="Full marks (2/2): [M1], [M2] met.",
                    confidence=0.96,
                    pointLedger=[
                        PointDecision(
                            pointId="M1",
                            markCode="M1",
                            requirement="two ester links",
                            status="awarded",
                            awardedMarks=1.0,
                            maxMarks=1.0,
                            verbatimQuote="O",
                            rationale="Two ester links drawn",
                        ),
                        PointDecision(
                            pointId="M2",
                            markCode="M2",
                            requirement="rest of structure correct",
                            status="awarded",
                            awardedMarks=1.0,
                            maxMarks=1.0,
                            verbatimQuote="CH3CH2OCOCH2COOCH2CH3",
                            rationale="Symmetric ethyl groups and central CH2",
                        ),
                    ],
                ),
                BreakdownItem(
                    questionNumber="5(B)",
                    maxQuestionMarks=1.0,
                    marks=1.0,
                    scannedAnswer="hydrolysis",
                    reasoning="Full marks (1/1).",
                    confidence=0.97,
                    pointLedger=[
                        PointDecision(
                            pointId="P1",
                            markCode="B1",
                            requirement="(acid) hydrolysis",
                            status="awarded",
                            awardedMarks=1.0,
                            maxMarks=1.0,
                            verbatimQuote="hydrolysis",
                            rationale="Valid reaction type",
                        )
                    ],
                ),
            ],
        )
        sl.align_breakdown_to_spatial_pages(res, spatial_pages)
        b5a = res.breakdown[0]
        self.assertEqual(b5a.statusColor, "green")
        self.assertEqual(len(b5a.answerSegments), 1)
        seg = b5a.answerSegments[0]
        self.assertLess(seg.x, 0.150)
        self.assertLess(seg.y, 0.185)
        self.assertGreater(seg.w, 0.660)
        self.assertGreater(seg.h, 0.145)
        self.assertEqual(len(b5a.creditHighlights), 2)
        for ch in b5a.creditHighlights:
            self.assertGreater(ch.boxes[0].w, 0.660)

    def test_multiword_noisy_ocr_stem_echo_guard_preserves_q1aii_and_blocks_prompt_echo(self) -> None:
        from gradeforge.precision_finalize import finalize_question_breakdown_item
        from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem

        item = RubricItem(
            questionNumber="1(A)(II)",
            maxQuestionMarks=1.0,
            commandWord="Explain",
            questionStem=(
                "(ii) Explain how solid sodium conducts electricity.\n"
                "sodium contains delocalised electrons that\n"
                "can free to move and carry charge"
            ),
            criteria="delocalised electrons move / mobile delocalised electrons",
            atomicPoints=[
                AtomicMarkPoint(
                    pointId="P1",
                    markCode="B1",
                    markType="B",
                    maxMarks=1.0,
                    requirement="delocalised electrons move / mobile delocalised electrons",
                )
            ],
        )
        noisy_ocr = "sodium ontains deloca lised. glectons\nCan. fyee. to. mave anol camy. Charqe"
        ctx = {
            "rubricItem": item,
            "subject": "CAIE AS Chemistry 9701",
            "studentAnswerEvidence": noisy_ocr,
            "answerSource": "spatial-ocr",
            "hasMultimodalPageImage": True,
            "deterministicSignals": {"vectorZeroStudentInk": False},
        }
        raw_row = {
            "questionNumber": "1(A)(II)",
            "marks": 1.0,
            "confidence": 0.95,
            "studentTranscription": "sodium contains delocalised electrons that can free to move and carry charge",
            "pointLedger": [
                {
                    "pointId": "P1",
                    "markCode": "B1",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "sodium contains delocalised electrons that can free to move",
                    "rationale": "Mobile delocalised electrons stated",
                }
            ],
            "reasoning": "Full marks (1/1).",
        }
        finalized, warns = finalize_question_breakdown_item(
            raw_row=raw_row,
            context=ctx,
            full_student_text=noisy_ocr,
            precision=PrecisionOptions(),
        )
        self.assertEqual(finalized.marks, 1.0)
        self.assertTrue(finalized.pointLedger[0].quoteVerified)
        self.assertFalse(any("belongs to the printed question prompt" in w for w in warns))

        # True printed-prompt echo must still be revoked to 0/1
        prompt_echo_row = {
            **raw_row,
            "pointLedger": [
                {
                    "pointId": "P1",
                    "markCode": "B1",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "Explain how solid sodium conducts electricity",
                    "rationale": "Prompt echo",
                }
            ],
        }
        revoked, rev_warns = finalize_question_breakdown_item(
            raw_row=prompt_echo_row,
            context={**ctx, "studentAnswerEvidence": "solid metal"},
            full_student_text="solid metal",
            precision=PrecisionOptions(),
        )
        self.assertEqual(revoked.marks, 0.0)
        self.assertTrue(any("belongs to the printed question prompt" in w for w in rev_warns))

    def test_skeletal_ester_oxygen_gate_revokes_missing_ox_on_q5a_and_keeps_valid_diester(self) -> None:
        from gradeforge.precision_finalize import finalize_question_breakdown_item
        from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem

        item = RubricItem(
            questionNumber="5(A)",
            maxQuestionMarks=2.0,
            commandWord="Diagram / Table",
            questionStem="[Question 5 Context]: A + 2H2O -> HOOCCH2COOH + 2CH3CH2OH\n(a) Draw the skeletal formula of A.",
            criteria="M1 two ester links ; M2 rest of structure correct",
            atomicPoints=[
                AtomicMarkPoint(pointId="M1", markCode="M1", markType="B", maxMarks=1.0, requirement="two ester links"),
                AtomicMarkPoint(pointId="M2", markCode="M2", markType="B", maxMarks=1.0, requirement="rest of structure correct"),
            ],
        )
        generous_vlm_row = {
            "questionNumber": "5(A)",
            "marks": 2.0,
            "confidence": 0.92,
            "studentTranscription": "[Skeletal drawing of A]",
            "pointLedger": [
                {"pointId": "M1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "two C=O", "rationale": "Two ester links"},
                {"pointId": "M2", "markCode": "M2", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "ethyl groups", "rationale": "Structure correct"},
            ],
        }
        # Missing right closed '-O-' oxygen (only 1 paired closed ester O) + disconnected left alkyl gap => 0/2
        bad_ctx = {
            "rubricItem": item,
            "subject": "CAIE AS Chemistry 9701",
            "studentAnswerEvidence": "[On-Device Visual Scan — 2D Molecular Graph]: organic_structure_C6",
            "answerSource": "spatial-ocr",
            "hasMultimodalPageImage": True,
            "vectorInkAuthoritative": True,
            "onDeviceVisualScanData": {
                "diagramType": "organic_structure",
                "formula": "organic_structure_C6",
                "carbonylCount": 2,
                "inChainOxCount": 1,
                "pairedClosedEsterOxCount": 1,
                "esterLinkCount": 0,
                "hasDisconnectedAlkylGap": True,
                "terminalAlkyls": [],
            },
        }
        bad_res, _ = finalize_question_breakdown_item(
            raw_row=generous_vlm_row,
            context=bad_ctx,
            full_student_text="[Skeletal drawing]",
            precision=PrecisionOptions(),
        )
        self.assertEqual(bad_res.marks, 0.0)

        # Complete connected diethyl propanedioate (2 paired closed '-O-' oxygens, 0 gaps, two ethyls) => 2/2 preserved
        good_ctx = {
            **bad_ctx,
            "onDeviceVisualScanData": {
                "diagramType": "organic_structure",
                "formula": "CH3CH2OCOCH2COOCH2CH3 (diethyl propanedioate)",
                "carbonylCount": 2,
                "inChainOxCount": 2,
                "pairedClosedEsterOxCount": 2,
                "esterLinkCount": 2,
                "hasDisconnectedAlkylGap": False,
                "terminalAlkyls": ["ethyl", "ethyl"],
            },
        }
        good_res, _ = finalize_question_breakdown_item(
            raw_row=generous_vlm_row,
            context=good_ctx,
            full_student_text="[Skeletal drawing]",
            precision=PrecisionOptions(),
        )
        self.assertEqual(good_res.marks, 2.0)


if __name__ == "__main__":
    unittest.main()
