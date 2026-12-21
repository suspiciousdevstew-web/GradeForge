# GradeForge v4.9.0 test suite:
# Verifies Offline Hybrid 3A default, zero-copy local GGUF auto-seeding, Exp_3A visual prompt purity,
# Devanagari/boilerplate OCR sanitization, LaTeX macro stripping ('frac'), and LLM-as-final-reasoning-authority.

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gradeforge
from gradeforge import __version__
from gradeforge.api_config import HYBRID_DEFAULT_MIGRATION_TAG, load_api_config
from gradeforge.generative_ai import (
    _group_contexts_into_batches,
    _select_images_for_batch,
    build_local_vlm_lean_grading_prompt,
)
from gradeforge.local_vlm import LOCAL_VLM_PROFILES, is_local_vlm_profile_ready
from gradeforge.ocr_enhance import sanitize_bogus_kana_in_math_ocr
from gradeforge.precision import decompose_rubric_item, finalize_question_breakdown_item
from gradeforge.rubric import extract_answer_evidence_text, keywords
from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem


ROOT = Path(__file__).resolve().parents[1]


class GradeForgeV490OfflineHybridAndLlmAuthorityTests(unittest.TestCase):
    def test_version_and_ui_hybrid_kimi_defaults_switchable_to_any_model(self) -> None:
        self.assertEqual(__version__, "5.5.7")
        self.assertEqual(gradeforge.__version__, "5.5.7")
        ui_html = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
        self.assertIn("GradeForge v5.5.7", ui_html)
        self.assertIn("v4.0 Local-First Hybrid Engine", ui_html)
        self.assertIn("Always-On Local Hybrid Vision Layer", ui_html)
        for sel_id in ("topModelSelect", "modelInput", "batchModelInput"):
            idx = ui_html.find(f'id="{sel_id}"')
            self.assertGreater(idx, 0, f"Missing selector {sel_id}")
            block = ui_html[idx : idx + 360]
            self.assertIn('value="deepseek:deepseek-flash" selected', block)
        # Verify user can switch from Hybrid + Kimi K3 default to Hybrid + any other model (including 100% offline Qwen 2B)
        for switchable_id in (
            'value="kimi:kimi-k3.1-pro"',
            'value="gemini:gemini-3.8-flash"',
            'value="deepseek:deepseek-v4-pro"',
            'value="vsapi:gpt-6.1-terra"',
            'value="local_vlm:qwen3-vl-2b"',
        ):
            self.assertIn(switchable_id, ui_html)

    def test_api_config_non_destructive_v491_hybrid_kimi_migration(self) -> None:
        self.assertEqual(HYBRID_DEFAULT_MIGRATION_TAG, "5.1.0")
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "api_config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "provider": "local_vlm",
                        "model": "qwen3-vl-2b",
                        "hybridDefaultVersion": "4.9.0",
                        "providerKeys": {
                            "deepseek": "sk-deepseek-test-123456",
                            "kimi": "sk-kimi-test-123456",
                            "gemini": "AIzaSyTestKey123456",
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch("gradeforge.api_config.API_CONFIG_FILE", cfg_path), \
                 patch("gradeforge.api_config._is_primary_user_api_config_path", return_value=True):
                loaded = load_api_config()
            saved_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["provider"], "deepseek")
            self.assertEqual(loaded["model"], "deepseek-flash")
            self.assertEqual(loaded["apiKey"], "sk-deepseek-test-123456")
            self.assertEqual(saved_disk["hybridDefaultVersion"], "5.1.0")
            self.assertEqual(loaded["providerKeys"]["kimi"], "sk-kimi-test-123456")
            self.assertEqual(loaded["providerKeys"]["gemini"], "AIzaSyTestKey123456")

    def test_local_vlm_auto_seeds_from_fallback_models_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_src, tempfile.TemporaryDirectory() as tmp_dst:
            src_root = Path(tmp_src)
            dst_root = Path(tmp_dst)
            prof = LOCAL_VLM_PROFILES["qwen3-vl-2b"]
            sdir = src_root / prof.subdir
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / prof.model_file).write_bytes(b"GGUF" + b"\x00" * 1024)
            (sdir / prof.mmproj_file).write_bytes(b"GGUF" + b"\x00" * 1024)

            with patch.dict("os.environ", {"GRADEFORGE_SEED_MODELS_DIR": str(src_root)}):
                ready = is_local_vlm_profile_ready("qwen3-vl-2b", models_dir=dst_root, min_bytes=512)
            self.assertTrue(ready)
            self.assertTrue((dst_root / prof.subdir / prof.model_file).is_file())
            self.assertTrue((dst_root / prof.subdir / prof.mmproj_file).is_file())

    def test_latex_macros_and_fractured_ocr_boilerplate_eliminated(self) -> None:
        kws = keywords(r"Obtain \frac{dy}{dx} = \dfrac{18\sqrt{x}}{\left(3x - 2\right)^5} \cdot \cos x")
        for forbidden in ("frac", "dfrac", "sqrt", "left", "right", "cdot", "cos"):
            self.assertNotIn(forbidden, kws)

        cleaned_ocr = sanitize_bogus_kana_in_math_ocr("a) -(kx - 9) - 2 => y = 7, A(0, 7) का हुड 戸城酎")
        self.assertNotIn("का", cleaned_ocr)
        self.assertNotIn("हुड", cleaned_ocr)
        self.assertIn("A(0, 7)", cleaned_ocr)

        filtered, removed = extract_answer_evidence_text(
            "2 / 14\n(Total for Question 6 is 8 ½ marks)\ndy/dx = 18(3x - 2)^5"
        )
        self.assertGreaterEqual(removed, 2)
        self.assertEqual(filtered.strip(), "dy/dx = 18(3x - 2)^5")

    def test_offline_hybrid_3a_single_item_batches_and_exp3a_prompt_purity(self) -> None:
        ctxs = [
            {
                "questionNumber": "5(A)",
                "mainQuestionGroup": "5",
                "maxQuestionMarks": 2.0,
                "questionStem": "Find the y coordinate of A and, in terms of k, the x coordinate of B.",
                "criteria": "B1: 7 ; B1: 9/k",
                "studentAnswerEvidence": "noisy raw ocr =78-0 ka hud",
                "atomicPoints": [
                    {"pointId": "P1", "markCode": "B1", "maxMarks": 1.0, "requirement": "7"},
                    {"pointId": "P2", "markCode": "B1", "maxMarks": 1.0, "requirement": "9/k"},
                ],
                "deterministicSignals": {},
            },
            {
                "questionNumber": "5(B)",
                "mainQuestionGroup": "5",
                "maxQuestionMarks": 3.0,
                "questionStem": "Find f^{-1}(x).",
                "criteria": "M1 A1 A1",
                "studentAnswerEvidence": "",
                "atomicPoints": [{"pointId": "P1", "markCode": "M1", "maxMarks": 3.0, "requirement": "Inverse"}],
                "deterministicSignals": {},
            },
        ]
        batches = _group_contexts_into_batches(ctxs, batch_size=1, single_item_batches=True)
        self.assertEqual(len(batches), 2)
        self.assertEqual([len(b) for b in batches], [1, 1])

        prompt_with_img = build_local_vlm_lean_grading_prompt(
            subject="Mathematics",
            report_language="en",
            precision=PrecisionOptions(),
            question_contexts=[ctxs[0]],
            prior_subparts=[],
            has_attached_images=True,
        )
        # Exp_3A rule: never poison VLM visual reading with raw noisy ocrHint when cropped image is attached!
        self.assertNotIn("noisy raw ocr", prompt_with_img)
        self.assertNotIn('"ocrHint"', prompt_with_img)
        self.assertIn('"studentTranscription"', prompt_with_img)

        # Verify multi-page continuation sheet attachment (e.g. P8 crop + P9 'Question 6 continued') AND 4-part main-question Hybrid Zone Crop routing for Kimi / Gemini / ChatGPT!
        pages_meta = [
            {"pageNumber": 8, "globalIndex": 8, "explicitMainQuestion": 6, "pngBytes": b"PAGE8_PNG"},
            {"pageNumber": 9, "globalIndex": 9, "continuedQuestion": 6, "isBlankContinuation": False, "pngBytes": b"PAGE9_CONT_PNG"},
        ]
        zone_crops = {
            "6a": {"page": 8, "cropPngBytes": b"Q6A_CROP_PNG"},
            "6b": {"page": 8, "cropPngBytes": b"Q6B_CROP_PNG"},
            "6c": {"page": 8, "cropPngBytes": b"Q6C_CROP_PNG"},
            "6d": {"page": 8, "cropPngBytes": b"Q6D_CROP_PNG"},
        }
        imgs, p_idxs = _select_images_for_batch(
            batch=[{"questionNumber": "6(C)", "mainQuestionGroup": "6", "deterministicSignals": {}}],
            raw_student_text="",
            pages_meta=pages_meta,
            call_index=1,
            total_batches=1,
            zone_crops_by_q=zone_crops,
        )
        self.assertEqual(imgs, [b"Q6C_CROP_PNG", b"PAGE9_CONT_PNG"])
        self.assertEqual(p_idxs, [8, 9])

        # Verify 4-part main question (Q6(A)-(D)) under Hybrid Vision + Kimi K3 stays in 1 main-question batch and attaches all 4 isolated crops + continuation page P9!
        q6_ctxs = [
            {"questionNumber": f"6({pt})", "mainQuestionGroup": "6", "deterministicSignals": {}}
            for pt in ("A", "B", "C", "D")
        ]
        main_batches = _group_contexts_into_batches(q6_ctxs, batch_size=3, single_main_question_batches=True)
        self.assertEqual(len(main_batches), 1)
        imgs_4pt, p_idxs_4pt = _select_images_for_batch(
            batch=main_batches[0],
            raw_student_text="",
            pages_meta=pages_meta,
            call_index=1,
            total_batches=1,
            zone_crops_by_q=zone_crops,
        )
        self.assertEqual(
            imgs_4pt,
            [b"Q6A_CROP_PNG", b"PAGE9_CONT_PNG", b"Q6B_CROP_PNG", b"Q6C_CROP_PNG", b"Q6D_CROP_PNG"],
        )
        self.assertEqual(p_idxs_4pt, [8, 9])

    def test_llm_final_authority_no_blind_sympy_revocation_plus_math_eq_and_science_gate(self) -> None:
        prec = PrecisionOptions()

        # 1. LLM awards M1+A1 (2/2) on visual script where short quote is an unsimplified intermediate form:
        # SymPy must NOT blindly revoke the LLM's A1 award, and VLM studentTranscription must win display!
        r_1a = decompose_rubric_item(
            RubricItem(
                questionNumber="1(A)",
                maxQuestionMarks=2.0,
                criteria=r"M1: k(3x - 2)^5 ; A1: \frac{dy}{dx} = 18(3x - 2)^5",
                markCodes=["M1", "A1"],
            ),
            question_stem="Find dy/dx for y = (3x - 2)^6.",
        )
        ctx_1a = {
            "subject": "Mathematics",
            "rubricItem": r_1a,
            "questionNumber": "1(A)",
            "studentAnswerEvidence": "noisy ocr 18(3x-2)5 =78-0",
            "answerSource": "question-heading",
            "hasMultimodalPageImage": True,
            "explicitlyBlankQuestion": False,
            "crossedOutSnippets": [],
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        raw_1a = {
            "questionNumber": "1(A)",
            "marks": 2.0,
            "confidence": 0.96,
            "studentTranscription": r"\frac{dy}{dx} = 6(3x - 2)^5 \times 3 = 18(3x - 2)^5",
            "pointLedger": [
                {
                    "pointId": r_1a.atomicPoints[0].pointId,
                    "markCode": "M1",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "6(3x - 2)^5 * 3",
                    "rationale": "Valid chain rule",
                },
                {
                    "pointId": r_1a.atomicPoints[1].pointId,
                    "markCode": "A1",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "dy/dx = 18",
                    "rationale": "Correct derivative",
                },
            ],
            "reasoning": "Full marks: valid chain rule and simplified derivative.",
            "studentComment": "Full marks.",
        }
        item_1a, warns_1a = finalize_question_breakdown_item(
            raw_row=raw_1a,
            context=ctx_1a,
            full_student_text="18(3x-2)^5",
            precision=prec,
        )
        self.assertEqual(item_1a.marks, 2.0)
        self.assertEqual(item_1a.scannedAnswer, r"\frac{dy}{dx} = 6(3x - 2)^5 \times 3 = 18(3x - 2)^5")
        self.assertFalse(any("SymPy verification revoked" in w for w in warns_1a))

        # 2. Math Equivalence Promotion on 5(A): A(0, 7) earns 1/2 (first B1 promoted, second B1 requiring 9/k NOT double-promoted!)
        r_5a = RubricItem(
            questionNumber="5(A)",
            maxQuestionMarks=2.0,
            criteria="B1: 7 ; B1: 9/k",
            commandWord="Calculate / Derive",
            questionStem="Find the y coordinate of A and, in terms of k, the x coordinate of B.",
            markCodes=["B1", "B1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="B1", markType="B", requirement="Accurate result for: 7 (but not (7, 0))", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="B1", markType="B", requirement=r"Accurate result for: \frac{9}{k}", maxMarks=1.0),
            ],
        )
        ctx_5a = {
            "subject": "Mathematics",
            "rubricItem": r_5a,
            "questionNumber": "5(A)",
            "studentAnswerEvidence": "a) y = 9 - 2 = 7, A(0, 7)",
            "answerSource": "question-heading",
            "hasMultimodalPageImage": True,
            "explicitlyBlankQuestion": False,
            "crossedOutSnippets": [],
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        raw_5a_undermarked = {
            "questionNumber": "5(A)",
            "marks": 0.0,
            "confidence": 0.88,
            "studentTranscription": "a) x = 0 => y = 9 - 2 = 7, A(0, 7)",
            "pointLedger": [
                {"pointId": "P1", "markCode": "B1", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "A(0, 7)", "rationale": "Wrote coordinate"},
                {"pointId": "P2", "markCode": "B1", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "", "rationale": "Missing B"},
            ],
            "reasoning": "Missed 7 and 9/k.",
        }
        item_5a, _ = finalize_question_breakdown_item(
            raw_row=raw_5a_undermarked,
            context=ctx_5a,
            full_student_text="a) y = 7, A(0, 7)",
            precision=prec,
        )
        self.assertEqual(item_5a.marks, 1.0)
        self.assertEqual(item_5a.pointLedger[0].awardedMarks, 1.0)
        self.assertEqual(item_5a.pointLedger[1].awardedMarks, 0.0)

        # 3. Explicit mark-scheme rejection ('but not (7, 0)') still revokes swapped axes (7, 0) -> 0/2
        ctx_5a_bad = dict(ctx_5a, studentAnswerEvidence="a) A(7, 0)")
        raw_5a_bad = {
            "questionNumber": "5(A)",
            "marks": 1.0,
            "confidence": 0.85,
            "studentTranscription": "a) A(7, 0)",
            "pointLedger": [
                {"pointId": "P1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "A(7, 0)", "rationale": "Has 7"},
                {"pointId": "P2", "markCode": "B1", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": "", "rationale": "Missing B"},
            ],
        }
        item_5a_bad, _ = finalize_question_breakdown_item(
            raw_row=raw_5a_bad,
            context=ctx_5a_bad,
            full_student_text="a) A(7, 0)",
            precision=prec,
        )
        self.assertEqual(item_5a_bad.marks, 0.0)

        # 4. Strict Biology Keyword Gate: right everyday idea without 'active site' / 'enzyme-substrate complex' scores 0
        r_bio = decompose_rubric_item(
            RubricItem(
                questionNumber="2(A)",
                maxQuestionMarks=2.0,
                criteria="B1: substrate is complementary to the active site ; B1: forms an enzyme-substrate complex",
                markCodes=["B1", "B1"],
            ),
            question_stem="Explain how an enzyme catalyses the breakdown of a molecule.",
        )
        ctx_bio = {
            "subject": "Biology",
            "rubricItem": r_bio,
            "questionNumber": "2(A)",
            "studentAnswerEvidence": "The molecule fits into the pocket on the enzyme surface and binds tightly together.",
            "answerSource": "question-heading",
            "hasMultimodalPageImage": False,
            "explicitlyBlankQuestion": False,
            "crossedOutSnippets": [],
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        raw_bio = {
            "questionNumber": "2(A)",
            "marks": 2.0,
            "confidence": 0.85,
            "pointLedger": [
                {"pointId": r_bio.atomicPoints[0].pointId, "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "fits into the pocket on the enzyme surface", "rationale": "Describes fitting"},
                {"pointId": r_bio.atomicPoints[1].pointId, "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "binds tightly together", "rationale": "Describes binding"},
            ],
        }
        item_bio, _ = finalize_question_breakdown_item(
            raw_row=raw_bio,
            context=ctx_bio,
            full_student_text=ctx_bio["studentAnswerEvidence"],
            precision=prec,
        )
        self.assertEqual(item_bio.marks, 0.0)

    def test_kimi_insufficient_balance_fast_failover_to_hybrid_gemini(self) -> None:
        from unittest.mock import MagicMock
        from gradeforge.api_config import call_api_chat

        err_429 = MagicMock()
        err_429.status_code = 429
        err_429.headers = {"Content-Type": "application/json"}
        err_429.text = '{"error":{"message":"Your account is suspended due to insufficient balance"}}'
        err_429.json.return_value = {"error": {"message": "Your account is suspended due to insufficient balance"}}

        ok_gem = MagicMock()
        ok_gem.status_code = 200
        ok_gem.headers = {"Content-Type": "application/json"}
        ok_gem.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"status":"ok"}'}]}}],
            "usageMetadata": {"promptTokenCount": 25, "candidatesTokenCount": 8, "totalTokenCount": 33},
        }

        with patch("gradeforge.api_config._post_json", side_effect=[err_429, ok_gem]) as post_mock:
            text, meta = call_api_chat(
                "Grade Q1",
                system_prompt="JSON only.",
                expect_json=True,
                config_override={
                    "provider": "kimi",
                    "model": "kimi-k3",
                    "apiKey": "sk-ms-test-123456",
                    "baseUrl": "https://api.moonshot.cn/v1",
                    "wireApi": "chat_completions",
                    "providerKeys": {"gemini": "AIzaSyUnitGemFailover"},
                    "enableProviderFailover": True,
                },
            )
        self.assertEqual(text, '{"status":"ok"}')
        self.assertEqual(meta["provider"], "gemini")
        self.assertEqual(meta["failoverFrom"], "kimi:kimi-k3")
        self.assertEqual(post_mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
