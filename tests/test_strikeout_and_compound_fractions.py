from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

from gradeforge import __version__
from gradeforge.extraction import UploadedDocument, extract_document
from gradeforge.ocr_enhance import (
    crop_upscaled_compound_fraction_png,
    mask_crossed_out_boxes_for_vlm_png,
)
from gradeforge.precision import (
    _extract_student_quote_math_candidates,
    _extract_target_math_candidates,
    _normalize_math_compact,
    build_precision_question_contexts,
    coerce_precision_options,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import parse_rubric
from gradeforge.schemas import MarkingResult
from gradeforge.spatial_layout import align_breakdown_to_spatial_pages, extract_spatial_pages
from gradeforge.symbolic_verifier import verify_mathematical_equivalence


class TestV41StrikeoutAndCompoundFractions(unittest.TestCase):
    def test_version_is_4_1_0(self) -> None:
        parts = tuple(int(p) for p in __version__.split(".")[:3])
        self.assertGreaterEqual(parts, (4, 1, 0))

    def test_decimal_target_extraction_never_splits_1_502_into_502(self) -> None:
        targets = _extract_target_math_candidates("1.502 ; 1.502 only (not awrt)")
        self.assertEqual(targets, ["1.502"])
        self.assertNotIn("502", targets)

    def test_nested_compound_fraction_and_inverse_trig_equivalence(self) -> None:
        r1 = verify_mathematical_equivalence(r"\frac{\frac{58}{13}}{\frac{4}{13}}", "29/2")
        self.assertTrue(r1.parsed_ok and r1.equivalent is True)

        r2 = verify_mathematical_equivalence(
            r"\tan^{-1}\left(\frac{\frac{58}{13}}{\frac{4}{13}}\right)",
            r"\arctan\left(\frac{58}{4}\right)",
        )
        self.assertTrue(r2.parsed_ok and r2.equivalent is True)

        r3 = verify_mathematical_equivalence("1.502", r"arctan(\frac{\frac{58}{13}}{\frac{4}{13}})", allow_decimal_rounding=True)
        self.assertTrue(r3.parsed_ok and r3.equivalent is True)

        r4 = verify_mathematical_equivalence("1.502", "1.502", allow_decimal_rounding=False)
        self.assertTrue(r4.parsed_ok and r4.equivalent is True)

        r5 = verify_mathematical_equivalence("(-8/3, -24)", "(-3/8, -24)")
        self.assertTrue(r5.parsed_ok and r5.equivalent is False)

        cands = _extract_student_quote_math_candidates(r"d) \tan^{-1}(\frac{\frac{58}{13}}{\frac{4}{13}}) = 1.502.")
        self.assertIn("1.502", cands)
        self.assertTrue(any("58" in c and "13" in c for c in cands))
        self.assertIn(
            "arctan58/13/4/13",
            _normalize_math_compact(r"\tan^{-1}\left(\frac{\frac{58}{13}}{\frac{4}{13}}\right)"),
        )

    @unittest.skipUnless(
        Path("/Users/stevensuper/Desktop/Scanned Document.pdf").exists()
        and Path("/Users/stevensuper/Desktop/wfm01-01-rms-20230817.pdf").exists(),
        "Real WFM01/01 Desktop test PDFs not mounted",
    )
    def test_real_wfm01_q3_strikeout_two_column_and_q6d_compound_fraction(self) -> None:
        ms_path = Path("/Users/stevensuper/Desktop/wfm01-01-rms-20230817.pdf")
        sp_path = Path("/Users/stevensuper/Desktop/Scanned Document.pdf")

        ms_doc = extract_document(
            UploadedDocument(role="mark_scheme", file_name=ms_path.name, data=ms_path.read_bytes(), content_type="application/pdf")
        )
        rubric = parse_rubric(ms_doc.text, 75.0)
        by_q = {r.questionNumber.upper(): r for r in rubric}
        self.assertIn(r"arctan(\frac{\frac{58}{13}}{\frac{4}{13}})", by_q["6(D)"].criteria)

        src = pymupdf.open(sp_path)
        sub = pymupdf.open()
        sub.insert_pdf(src, from_page=3, to_page=3)
        sub.insert_pdf(src, from_page=6, to_page=6)
        with tempfile.TemporaryDirectory() as td:
            pages = extract_spatial_pages(
                [UploadedDocument(role="student_paper", file_name="q3_q6.pdf", data=sub.tobytes(), content_type="application/pdf")],
                asset_dir=Path(td) / "assets",
                url_prefix="/assets",
            )
        self.assertEqual(len(pages), 2)

        pg_q3, pg_q6 = pages[0], pages[1]
        self.assertGreaterEqual(len(pg_q3.get("crossedOutBoxes") or []), 20)
        active_q3_texts = [
            ln["text"] for ln in pg_q3["lines"] if not ln.get("isCrossedOut") and ln.get("ocrLayer") == "student_answer"
        ]
        self.assertFalse(any("-9x#" in t or "Womml" in t for t in active_q3_texts))
        self.assertTrue(any("ty-3" in t and "b)" not in t for t in active_q3_texts))
        self.assertTrue(any(t.lstrip().lower().startswith("b)") for t in active_q3_texts))

        comp_rois = pg_q6.get("compoundFractionRois") or []
        self.assertGreaterEqual(len(comp_rois), 1)
        json.dumps(comp_rois)
        q6d_rois = [r for r in comp_rois if 0.74 <= r["majorBarY"] <= 0.80]
        self.assertEqual(len(q6d_rois), 1)
        zoom_bytes = crop_upscaled_compound_fraction_png(pg_q6["pngBytes"], q6d_rois[0])
        self.assertGreater(len(zoom_bytes), 1000)
        masked_bytes = mask_crossed_out_boxes_for_vlm_png(pg_q3["pngBytes"], pg_q3["crossedOutBoxes"])
        self.assertGreater(len(masked_bytes), 1000)
        active_q6_texts = [
            ln["text"] for ln in pg_q6["lines"] if not ln.get("isCrossedOut") and ln.get("ocrLayer") == "student_answer"
        ]
        self.assertIn("58", active_q6_texts)
        self.assertIn("1.502", active_q6_texts)
        self.assertIn("13", active_q6_texts)

        prec = coerce_precision_options({"strictness": "standard", "enableSympyVerification": True})
        q_sub = [by_q["3(A)"], by_q["3(B)"], by_q["6(D)"]]
        ctxs = {
            c["questionNumber"].upper(): c
            for c in build_precision_question_contexts(
                rubric=q_sub,
                student_text="\n".join(active_q3_texts + active_q6_texts),
                marker_specs_text="",
                manual_context="",
                subject="Further Mathematics",
                memory_rows=[],
            )
        }

        q6d_ctx = dict(ctxs["6(D)"])
        q6d_ctx["studentAnswerEvidence"] = r"d) \tan^{-1}(\frac{\frac{58}{13}}{\frac{4}{13}}) = 1.502"
        q6d_item, q6d_warns = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "6(D)",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "markType": "M", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": by_q["6(D)"].criteria.splitlines()[0], "verbatimQuote": r"d) \tan^{-1}(\frac{\frac{58}{13}}{\frac{4}{13}}) = 1.502"},
                    {"pointId": "P2", "markCode": "A1", "markType": "A", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": by_q["6(D)"].criteria.splitlines()[1], "verbatimQuote": r"d) \tan^{-1}(\frac{\frac{58}{13}}{\frac{4}{13}}) = 1.502"},
                ],
            },
            context=q6d_ctx,
            full_student_text=q6d_ctx["studentAnswerEvidence"],
            precision=prec,
        )
        self.assertEqual(q6d_item.marks, 2.0)
        self.assertFalse(any("SymPy verification revoked" in w for w in q6d_warns))

        q3a_ctx = dict(ctxs["3(A)"])
        q3a_ev = "a) dy/dx = -9x^-2\nm_N = t^2\ny - 3/t = t^2(x - 3t)\nty - t^3x = 3 - 3t^4"
        q3a_ctx["studentAnswerEvidence"] = q3a_ev
        q3a_item, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "B1", "markType": "B", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "dy/dx = -9x^-2", "verbatimQuote": "a) dy/dx = -9x^-2"},
                    {"pointId": "P2", "markCode": "M1", "markType": "M", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "m_N = t^2", "verbatimQuote": "m_N = t^2"},
                    {"pointId": "P3", "markCode": "M1", "markType": "M", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "y - 3/t = t^2(x - 3t)", "verbatimQuote": "y - 3/t = t^2(x - 3t)"},
                    {"pointId": "P4", "markCode": "A1", "markType": "A", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "ty - t^3x = 3 - 3t^4", "verbatimQuote": "ty - t^3x = 3 - 3t^4"},
                ],
            },
            context=q3a_ctx,
            full_student_text=q3a_ev,
            precision=prec,
        )
        self.assertEqual(q3a_item.marks, 4.0)

        q3b_ctx = dict(ctxs["3(B)"])
        q3b_ev = "b) 2y - 8x = -45\n2(9/x) - 8x = -45\n8x^2 - 45x - 18 = 0\n(-8/3, -24)"
        q3b_ctx["studentAnswerEvidence"] = q3b_ev
        q3b_item, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(B)",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "markType": "M", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "2(9/x) - 8x = -45", "verbatimQuote": "2(9/x) - 8x = -45"},
                    {"pointId": "P2", "markCode": "DM1", "markType": "M", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "8x^2 - 45x - 18 = 0", "verbatimQuote": "8x^2 - 45x - 18 = 0"},
                    {"pointId": "P3", "markCode": "A1", "markType": "A", "awardedMarks": 1.0, "maxMarks": 1.0, "status": "awarded", "requirement": "(-0.375, -24)", "verbatimQuote": "(-8/3, -24)"},
                ],
            },
            context=q3b_ctx,
            full_student_text=q3b_ev,
            precision=prec,
        )
        self.assertEqual(q3b_item.marks, 2.0)

        res = MarkingResult(
            studentName="Student",
            paperTitle="WFM01/01",
            subject="Further Mathematics",
            totalAwarded=8.0,
            maxMarks=9.0,
            percentage=88.9,
            grade="A*",
            overallFeedback="Verified.",
            engine="v4.1.0-test",
            breakdown=[q3a_item, q3b_item, q6d_item],
        )
        align_breakdown_to_spatial_pages(res, pages, subject="Further Mathematics")
        q3a_regs = res.breakdown[0].questionRegions or []
        q3b_regs = res.breakdown[1].questionRegions or []
        self.assertTrue(q3a_regs and all(r.y >= 0.58 for r in q3a_regs))
        self.assertTrue(q3b_regs and all(r.x >= 0.45 for r in q3b_regs))


if __name__ == "__main__":
    unittest.main()
