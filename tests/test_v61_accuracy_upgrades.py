# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import unittest

from PIL import Image, ImageDraw

from gradeforge.escalation_scorer import (
    compute_final_answer_discrepancy_signal,
    predict_audit_risk_probability,
)
from gradeforge.gen_json_repair import _wrap_json_value, payload_to_breakdown
from gradeforge.gen_postpass import _collect_recovery_pages_for_question, _is_blank_or_misrouted_recovery_candidate
from gradeforge.gen_prompts import _select_moderation_candidates
from gradeforge.precision import coerce_precision_options, decompose_rubric_item, finalize_question_breakdown_item
from gradeforge.schemas import BreakdownItem, MarkingResult, PointDecision, RubricItem
from gradeforge.stroke_classifier import classify_stroke_zone, filter_stroke_zones_excluding_checkmarks


def _make_verifier() -> MarkingResult:
    return MarkingResult(
        totalAwarded=0.0,
        maxMarks=10.0,
        breakdown=[],
        overallFeedback="",
        engine="verifier",
    )


class TestV61AccuracyUpgrades(unittest.TestCase):
    def test_wrap_json_value_never_hijacks_inner_point_ledger(self) -> None:
        inner_ledger = [
            {"pointId": "P1", "markCode": "M1", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded"},
            {"pointId": "P2", "markCode": "A1", "awardedMarks": 0.0, "maxMarks": 1.0, "status": "not_awarded"},
        ]
        self.assertIsNone(_wrap_json_value(inner_ledger))

        real_bd = [
            {"questionNumber": "1(A)", "marks": 2.0, "pointLedger": inner_ledger},
        ]
        wrapped = _wrap_json_value(real_bd)
        self.assertIsNotNone(wrapped)
        self.assertIn("breakdown", wrapped)  # type: ignore[operator]

    def test_payload_to_breakdown_rejects_misaligned_point_row(self) -> None:
        item = decompose_rubric_item(
            RubricItem(questionNumber="2(B)", maxQuestionMarks=4.0, criteria="M1 step; M1 next; dM1 solve; A1 ans")
        )
        ctx = {
            "questionNumber": "2(B)",
            "maxQuestionMarks": 4.0,
            "criteria": item.criteria,
            "rubricItem": item,
            "studentAnswerEvidence": "x^2 - 4x + 13",
        }
        rows, warns = payload_to_breakdown(
            payload={"breakdown": [{"pointId": "P1", "awardedMarks": 1.0, "maxMarks": 1.0}]},
            question_contexts=[ctx],
            student_text="x^2 - 4x + 13",
            verifier_result=_make_verifier(),
        )
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].reviewFlag)
        self.assertTrue(any("omitted" in w.lower() for w in warns))

    def test_flat_fallback_distributes_marks_instead_of_zeroing_multipoint(self) -> None:
        item = decompose_rubric_item(
            RubricItem(
                questionNumber="3(A)",
                maxQuestionMarks=4.0,
                criteria="B1 dy/dx; M1 normal grad; M1 eq; A1 final",
                markCodes=["B1", "M1", "M1", "A1"],
            )
        )
        ctx = {
            "rubricItem": item,
            "questionNumber": "3(A)",
            "maxQuestionMarks": 4.0,
            "studentAnswerEvidence": "dy/dx = -9x^-2, normal grad = t^2, y = t^2 x + c",
            "answerSource": "question-heading",
            "hasMultimodalPageImage": True,
        }
        bd, _warns = finalize_question_breakdown_item(
            raw_row={"questionNumber": "3(A)", "marks": 3.0, "confidence": 0.85, "pointLedger": []},
            context=ctx,
            full_student_text="dy/dx = -9x^-2",
            precision=coerce_precision_options(),
        )
        self.assertAlmostEqual(bd.marks, 3.0, places=3)
        self.assertAlmostEqual(sum(p.awardedMarks for p in bd.pointLedger), 3.0, places=3)
        self.assertIn("flat_fallback_ledger", bd.reviewReasons)

    def test_checkmark_net_protects_printed_diagram_above_cutoff_and_single_tick(self) -> None:
        img = Image.new("RGB", (600, 800), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Draw a thin sweeping checkmark (✓) below cutoff
        draw.line([(160, 460), (195, 505), (300, 390)], fill=(30, 30, 30), width=3)
        chk_res = classify_stroke_zone(img, (0.24, 0.48, 0.52, 0.65), top_printed_cutoff_y=0.35)
        self.assertEqual(chk_res["label"], "teacher_checkmark_or_diagram")
        self.assertFalse(chk_res["safeToMask"])

        # Diagram above cutoff must ALWAYS be classified as printed_diagram
        diag_res = classify_stroke_zone(img, (0.20, 0.15, 0.50, 0.30), top_printed_cutoff_y=0.36)
        self.assertEqual(diag_res["label"], "printed_diagram")
        self.assertFalse(diag_res["safeToMask"])

        true_c, mask_c, kept = filter_stroke_zones_excluding_checkmarks(
            img,
            [(0.20, 0.15, 0.50, 0.30), (0.24, 0.48, 0.52, 0.65)],
            top_printed_cutoff_y=0.36,
        )
        self.assertEqual(true_c, [])
        self.assertEqual(mask_c, [])
        self.assertEqual(len(kept), 2)

    def test_sympy_final_answer_discrepancy_and_audit_router_net(self) -> None:
        item = decompose_rubric_item(
            RubricItem(
                questionNumber="5(A)",
                maxQuestionMarks=6.0,
                questionStem="Find the initial speed u of the ball.",
                criteria="M1 horiz; A1 80=2ut; M1 vert; A1 t=u/g; dM1 combine; A1 u = 14.3",
                markCodes=["M1", "A1", "M1", "A1", "DM1", "A1"],
                requiredNumbers=["14.3"],
            )
        )
        low_row = BreakdownItem(
            questionNumber="5(A)",
            marks=0.0,
            maxQuestionMarks=6.0,
            scannedAnswer="0 = u - gt, t = u/g, 80 = 2u^2/g, u = 14.3",
            reasoning="The derivation uses an alternative equation; method mark missing.",
            confidence=0.92,
        )
        ctx = {
            "subject": "Edexcel IAL Mechanics",
            "questionNumber": "5(A)",
            "questionStem": item.questionStem,
            "criteria": item.criteria,
            "rubricItem": item,
            "requiredNumbers": ["14.3"],
            "studentAnswerEvidence": low_row.scannedAnswer,
            "deterministicSignals": {},
        }
        sig = compute_final_answer_discrepancy_signal(low_row, ctx)
        self.assertTrue(sig["sympyFinalMatchLowScore"])

        # AuditRouterNet must score zero-on-inked high-mark math item far above confident full-mark item
        full_row = BreakdownItem(
            questionNumber="1(A)",
            marks=4.0,
            maxQuestionMarks=4.0,
            scannedAnswer="mgh + 1/2 m (8^2 - 12^2) = 0, h = 4.1",
            reasoning="All four points earned.",
            confidence=0.96,
            pointLedger=[PointDecision(pointId="P1", status="awarded", awardedMarks=4.0, maxMarks=4.0, requirement="h=4.1")],
        )
        p_low = predict_audit_risk_probability(low_row, ctx)
        p_full = predict_audit_risk_probability(full_row, ctx)
        self.assertGreater(p_low, p_full + 0.25)

        chosen = _select_moderation_candidates([full_row, low_row], [ctx, {**ctx, "questionNumber": "1(A)"}], micro_only=True)
        self.assertTrue(any(c["questionNumber"] == "5(A)" for c in chosen))

    def test_sibling_page_recovery_fallback_and_misrouted_trigger(self) -> None:
        buf = bytearray()
        im = Image.new("RGB", (300, 400), (255, 255, 255))
        import io
        b = io.BytesIO()
        im.save(b, format="PNG")
        png = b.getvalue()
        buf.extend(png)

        pages_meta = [
            {"pageNumber": 1, "globalIndex": 1, "pngBytes": png, "rawPngBytes": png, "explicitMainQuestion": 5},
            {"pageNumber": 2, "globalIndex": 2, "pngBytes": png, "rawPngBytes": png, "explicitMainQuestion": None},
            {"pageNumber": 3, "globalIndex": 3, "pngBytes": png, "rawPngBytes": png, "explicitMainQuestion": None},
        ]
        ctxs = [
            {"questionNumber": "6(A)", "mainQuestionGroup": "6"},
            {"questionNumber": "6(C)", "mainQuestionGroup": "6"},
        ]
        rec = _collect_recovery_pages_for_question(
            ctxs[1],
            pages_meta=pages_meta,
            routed_pages_by_q={"6(A)": [2]},
            question_contexts=ctxs,
            max_pages=3,
        )
        self.assertGreaterEqual(len(rec), 1)

        mis_row = BreakdownItem(
            questionNumber="8(C)",
            marks=0.0,
            maxQuestionMarks=5.0,
            reasoning="No work answering 8(C) appears in its routed working zone; the supplied lines belong to 8(E).",
        )
        self.assertTrue(_is_blank_or_misrouted_recovery_candidate(mis_row, {"deterministicSignals": {}}))

    def test_stage0_ocr_transient_retry_and_scaled_moderation_budget(self) -> None:
        import json
        from unittest.mock import patch
        from gradeforge.handwriting_ocr import _call_ocr_with_transient_retry

        calls = {"n": 0}

        def flaky_caller(prompt: str, **kw: object) -> tuple[str, dict[str, object]]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("Responses API stream failed: upstream_http2_stream_error")
            return json.dumps({"segments": [{"page": 1, "questionNumber": "1(A)", "transcription": "x = 4"}]}), {"usage": {"inputTokens": 10}}

        with patch("gradeforge.handwriting_ocr.time.sleep"):
            segs, p_fail, usage = _call_ocr_with_transient_retry(flaky_caller, "p", [b"img"], json.loads, max_attempts=3)
        self.assertFalse(p_fail)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(segs), 1)
        self.assertEqual(usage["inputTokens"], 10)

        # Scaled Pass-2 moderation budget: 6 on 16-item paper, 8 on 32-item paper
        def _make_pair(n_items: int) -> tuple[list[BreakdownItem], list[dict[str, object]]]:
            bds, ctxs = [], []
            for i in range(n_items):
                qn = f"{i+1}(A)"
                bds.append(BreakdownItem(questionNumber=qn, marks=0.0, maxQuestionMarks=4.0, scannedAnswer="some long inked math working", reasoning="No working credited.", confidence=0.65, reviewFlag=True))
                ctxs.append({"questionNumber": qn, "maxQuestionMarks": 4.0, "subject": "Mathematics", "deterministicSignals": {}})
            return bds, ctxs

        b16, c16 = _make_pair(16)
        b32, c32 = _make_pair(32)
        self.assertEqual(len(_select_moderation_candidates(b16, c16, micro_only=True)), 6)
        self.assertEqual(len(_select_moderation_candidates(b32, c32, micro_only=True)), 8)

    def test_stage0_ocr_checkmark_box_suppresses_crossed_out_snippets(self) -> None:
        import io
        import json
        from gradeforge.handwriting_ocr import transcribe_handwritten_pages_multimodal

        img = Image.new("RGB", (600, 800), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.line([(160, 460), (195, 505), (300, 390)], fill=(30, 30, 30), width=3)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png = buf.getvalue()

        pages_meta = [
            {
                "pageNumber": 1,
                "globalIndex": 1,
                "pngBytes": png,
                "rawPngBytes": png,
                "hasHandwritingOverlay": True,
                "topPrintedCutoffY": 0.30,
                "lines": [],
            }
        ]
        rubric = [RubricItem(questionNumber="9(A)", maxQuestionMarks=4.0, criteria="M1 energy eq; A1 v=23.7")]

        def mock_vlm(prompt: str, **kw: object) -> tuple[str, dict[str, object]]:
            return json.dumps({
                "segments": [{
                    "page": 1,
                    "questionNumber": "9(A)",
                    "transcription": "1/2 m v^2 - 1/2 m u^2 = mgh",
                    "crossedOutText": ["1/2 m v^2 - 1/2 m u^2 = mgh"],
                    "crossedOutBoxes": [[480, 240, 650, 520]],
                    "box_2d": [450, 100, 680, 850],
                    "isBlank": False,
                }]
            }), {"usage": {"inputTokens": 20}}

        _mapped, tel = transcribe_handwritten_pages_multimodal(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Mechanics",
            effort="medium",
            api_caller=mock_vlm,
            parse_json_fn=json.loads,
        )
        self.assertEqual(pages_meta[0].get("crossedOutBoxes") or [], [])
        self.assertEqual(pages_meta[0].get("crossedOutSnippets") or [], [])
        self.assertEqual(tel.get("crossedOutByQuestion") or {}, {})
        self.assertTrue(pages_meta[0].get("teacherCheckmarkBoxes"))


if __name__ == "__main__":
    unittest.main()
