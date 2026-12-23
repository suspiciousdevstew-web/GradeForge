# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from gradeforge.api_config import call_vision_ocr, is_insufficient_tokens_or_quota_error
from gradeforge.benchmark import BenchmarkSetup
from gradeforge.config import ROOT_DIR
from gradeforge.generative_ai import grade_with_gpt_precision
from gradeforge.on_device_hybrid_ocr import (
    analyze_bipartite_matching_on_device,
    analyze_calibrated_curve_on_device,
)
from gradeforge.rubric import grade_with_rules
from gradeforge.schemas import ExtractedDocument, PrecisionOptions


class TestOnDeviceHybridOcr(unittest.TestCase):
    def test_precision_options_default_to_hybrid_vision_plus_cloud_multimodal(self) -> None:
        opts = PrecisionOptions()
        self.assertEqual(opts.reasoningEffort, "medium")
        self.assertEqual(opts.microModerationMode, "auto_uncertain")
        self.assertFalse(opts.enableDoublePassModeration)
        self.assertFalse(opts.onDeviceOnlyOcr)
        self.assertTrue(opts.sendImagesToCloudAi)
        self.assertTrue(opts.multimodalPageGrading)
        self.assertTrue(opts.fallbackToOnDeviceWhenTokensInsufficient)

        b_default = BenchmarkSetup(name="Default", model="deepseek:deepseek-flash")
        p_def = b_default.to_precision_options()
        self.assertFalse(p_def.onDeviceOnlyOcr)
        self.assertTrue(p_def.sendImagesToCloudAi)
        self.assertTrue(p_def.multimodalPageGrading)

        b_ondev = BenchmarkSetup(name="OnDeviceOptIn", model="deepseek:deepseek-flash", ocr_mode="on_device_hybrid_vlm")
        p_ondev = b_ondev.to_precision_options()
        self.assertTrue(p_ondev.onDeviceOnlyOcr)
        self.assertFalse(p_ondev.sendImagesToCloudAi)

    def test_insufficient_token_error_detection(self) -> None:
        self.assertTrue(is_insufficient_tokens_or_quota_error("API returned HTTP 402: Insufficient Balance"))
        self.assertTrue(is_insufficient_tokens_or_quota_error("API returned HTTP 429: insufficient_quota"))
        self.assertTrue(is_insufficient_tokens_or_quota_error("Quota exceeded for metric: generate_content_free_tier_requests"))
        self.assertTrue(is_insufficient_tokens_or_quota_error("RESOURCE_EXHAUSTED: out of tokens"))
        self.assertTrue(is_insufficient_tokens_or_quota_error("Your account is suspended due to insufficient balance"))
        self.assertFalse(is_insufficient_tokens_or_quota_error("API returned HTTP 401: authentication rejected"))
        self.assertFalse(is_insufficient_tokens_or_quota_error("Unexpected non-JSON response"))

    def test_call_vision_ocr_is_strictly_on_device_zero_cloud_calls(self) -> None:
        t09_path = ROOT_DIR / "experiments" / "v4_local_hybrid_benchmark" / "bench_suite" / "T09_parabola_sketch.png"
        png_bytes = t09_path.read_bytes()
        with (
            patch("gradeforge.api_config.load_api_config", return_value={"enableVisionOcr": True}),
            patch("gradeforge.api_config.call_api_chat", side_effect=AssertionError("Cloud API must never be called by call_vision_ocr")),
        ):
            out = call_vision_ocr(png_bytes)
        self.assertIn("Curve CV", out)

    def test_calibrated_curve_cv_on_t09_parabola(self) -> None:
        t09_path = ROOT_DIR / "experiments" / "v4_local_hybrid_benchmark" / "bench_suite" / "T09_parabola_sketch.png"
        diag = analyze_calibrated_curve_on_device(t09_path.read_bytes())
        self.assertIsNotNone(diag)
        assert diag is not None
        self.assertEqual(diag["concavity"], "concave_down")
        roots = diag["xIntercepts"]
        self.assertEqual(len(roots), 2)
        self.assertAlmostEqual(roots[0], 1.0, delta=0.15)
        self.assertAlmostEqual(roots[1], 5.0, delta=0.15)
        vx, vy = diag["turningPoints"][0]
        self.assertAlmostEqual(vx, 3.0, delta=0.15)
        self.assertAlmostEqual(vy, 4.0, delta=0.20)
        self.assertAlmostEqual(float(diag["yIntercept"]), -3.0, delta=0.20)

    def test_bipartite_matching_lines_cv_on_t10(self) -> None:
        t10_path = ROOT_DIR / "experiments" / "v4_local_hybrid_benchmark" / "bench_suite" / "T10_matching_lines.png"
        res = analyze_bipartite_matching_on_device(t10_path.read_bytes())
        self.assertIsNotNone(res)
        assert res is not None
        pairs = {(c["leftIndex"], c["rightIndex"]) for c in res["connections"]}
        self.assertEqual(pairs, {(0, 2), (1, 0), (2, 1), (3, 1)})
        self.assertIn("[Matching Lines]", res["summary"])

    def test_grade_with_gpt_precision_sends_multimodal_images_and_local_cv_by_default(self) -> None:
        t10_path = Path(ROOT_DIR / "experiments" / "v4_local_hybrid_benchmark" / "bench_suite" / "T10_matching_lines.png")
        img_bytes = t10_path.read_bytes()
        student_doc = ExtractedDocument(
            role="student_paper",
            fileName="T10_matching_lines.png",
            contentType="image/png",
            text="Lexical analysis Syntax analysis Code optimisation Linker",
            pageCount=1,
            charCount=57,
            wordCount=7,
        )
        ms_doc = ExtractedDocument(
            role="mark_scheme",
            fileName="ms.txt",
            contentType="text/plain",
            text=(
                "Question 1 (4 marks): Draw one line from each compiler stage on the left to its correct description.\n"
                "- B1: Lexical analysis -> Tokenises & strips comments\n"
                "- B1: Syntax analysis -> Builds AST & checks grammar\n"
                "- B1: Code optimisation -> Removes redundant instructions\n"
                "- B1: Linker -> Combines object modules & libraries\n"
            ),
            pageCount=1,
            charCount=280,
            wordCount=45,
        )
        verifier = grade_with_rules(
            student_documents=[student_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=4.0,
            subject="Computer Science",
        )

        observed_calls: list[dict] = []

        def _fake_cloud_caller(prompt: str, **kwargs):
            imgs = kwargs.get("images")
            observed_calls.append({"prompt": prompt, "images": imgs})
            reply = {
                "breakdown": [
                    {
                        "questionNumber": "1",
                        "marks": 0,
                        "maxQuestionMarks": 4,
                        "confidence": 0.96,
                        "scannedAnswer": "[Matching Lines] traced locally",
                        "pointLedger": [],
                        "reasoning": "All 4 student lines connect to wrong descriptions.",
                        "studentComment": "Review compiler stage definitions.",
                    }
                ]
            }
            return json.dumps(reply), {
                "provider": "deepseek",
                "model": "deepseek-flash",
                "usage": {"inputTokens": 420, "outputTokens": 110, "reasoningTokens": 60, "totalTokens": 530},
            }

        res = grade_with_gpt_precision(
            student_documents=[student_doc],
            mark_scheme_document=ms_doc,
            student_pages_meta=[
                {
                    "pageNumber": 1,
                    "globalIndex": 1,
                    "fileName": "T10_matching_lines.png",
                    "pngBytes": img_bytes,
                    "hasHandwritingOverlay": True,
                    "hasVisualGraphics": True,
                }
            ],
            max_marks=4.0,
            expected_total_score=None,
            subject="Computer Science",
            heuristics=[],
            provider={"provider": "deepseek", "model": "deepseek-flash", "wireApi": "chat_completions"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(),
            verifier_result=verifier,
            base_warnings=[],
            api_caller=_fake_cloud_caller,
        )

        self.assertGreaterEqual(len(observed_calls), 1)
        self.assertTrue(any(bool(c["images"]) for c in observed_calls), "Multimodal images must be sent to cloud AI by default")
        self.assertTrue(any("[Matching Lines]" in c["prompt"] for c in observed_calls))
        self.assertFalse(res.audit.get("onDeviceOnlyOcr"))
        self.assertGreaterEqual(int(res.audit.get("multimodalPagesSent", 0)), 1)

    def test_auto_fallback_to_on_device_qwen3_vl_2b_when_cloud_tokens_insufficient(self) -> None:
        t09_path = Path(ROOT_DIR / "experiments" / "v4_local_hybrid_benchmark" / "bench_suite" / "T09_parabola_sketch.png")
        img_bytes = t09_path.read_bytes()
        student_doc = ExtractedDocument(
            role="student_paper",
            fileName="T09_parabola_sketch.png",
            contentType="image/png",
            text="Q1(a) x = 1, 5\nQ1(b) vertex (3, 4)",
            pageCount=1,
            charCount=34,
            wordCount=8,
        )
        ms_doc = ExtractedDocument(
            role="mark_scheme",
            fileName="ms.txt",
            contentType="text/plain",
            text=(
                "1(a) (2 marks): Roots at x = 1 and x = 5. B1 for x=1, B1 for x=5.\n"
                "1(b) (2 marks): Turning point / vertex at (3, 4). B2 for (3, 4).\n"
            ),
            pageCount=1,
            charCount=132,
            wordCount=28,
        )
        verifier = grade_with_rules(
            student_documents=[student_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=4.0,
            subject="Mathematics",
        )

        local_calls: list[dict] = []

        def _token_depleted_cloud_then_local_caller(prompt: str, **kwargs):
            override = kwargs.get("config_override") or {}
            if override.get("provider") == "local_vlm":
                local_calls.append({"prompt": prompt, "images": kwargs.get("images"), "override": override})
                q_num = "1(A)" if "1(A)" in prompt else "1(B)"
                reply = {
                    "breakdown": [
                        {
                            "questionNumber": q_num,
                            "marks": 2.0,
                            "maxQuestionMarks": 2.0,
                            "confidence": 0.94,
                            "scannedAnswer": "x = 1, 5" if q_num == "1(A)" else "(3, 4)",
                            "pointLedger": [],
                            "reasoning": f"Verified {q_num} on-device via Offline Hybrid 3A.",
                            "studentComment": "Full marks.",
                        }
                    ]
                }
                return json.dumps(reply), {
                    "provider": "local_vlm",
                    "model": "qwen3-vl-2b",
                    "usage": {"inputTokens": 0, "outputTokens": 0, "reasoningTokens": 0, "totalTokens": 0},
                }

            raise RuntimeError("API returned HTTP 402: Insufficient Balance — account balance is insufficient.")

        res = grade_with_gpt_precision(
            student_documents=[student_doc],
            mark_scheme_document=ms_doc,
            student_pages_meta=[
                {
                    "pageNumber": 1,
                    "globalIndex": 1,
                    "fileName": "T09_parabola_sketch.png",
                    "pngBytes": img_bytes,
                    "hasHandwritingOverlay": True,
                    "hasVisualGraphics": True,
                }
            ],
            max_marks=4.0,
            expected_total_score=None,
            subject="Mathematics",
            heuristics=[],
            provider={"provider": "deepseek", "model": "deepseek-flash", "wireApi": "chat_completions"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(onDeviceOnlyOcr=True, sendImagesToCloudAi=False),
            verifier_result=verifier,
            base_warnings=[],
            api_caller=_token_depleted_cloud_then_local_caller,
        )

        self.assertEqual(len(local_calls), 2)
        self.assertEqual(res.totalAwarded, 4.0)
        self.assertEqual(res.audit.get("markingAuthority"), "local_vlm:qwen3-vl-2b")
        fb_meta = res.audit.get("insufficientTokenFallback") or {}
        self.assertTrue(fb_meta.get("triggered"))
        self.assertEqual(fb_meta.get("fromAuthority"), "deepseek:deepseek-flash")
        self.assertEqual(fb_meta.get("toAuthority"), "local_vlm:qwen3-vl-2b")

    def test_sympy_non_expr_and_set_builder_safety(self) -> None:
        from gradeforge.symbolic_verifier import parse_math_expression, verify_mathematical_equivalence

        sb = parse_math_expression("{w : pi/3 < arg(w) < 5*pi/6}")
        self.assertIsNotNone(sb)
        mat = parse_math_expression("[[3, 4], [-2, a]]")
        self.assertIsNotNone(mat)
        self.assertIsNone(parse_math_expression("tan"))
        eq_res = verify_mathematical_equivalence("[[3, 4], [-2, a]]", "[[3, 4], [-2, a]]")
        self.assertTrue(eq_res.equivalent)


if __name__ == "__main__":
    unittest.main()
