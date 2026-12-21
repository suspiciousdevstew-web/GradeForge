from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pymupdf
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gradeforge.config import ensure_data_files
from gradeforge.extraction import (
    UploadedDocument,
    _extract_pdf,
    _page_needs_ocr,
    apple_vision_available,
    render_upload_preview_images,
)
from gradeforge.math_units import build_ecf_numeric_bindings, evaluate_numeric_and_unit_signals
from gradeforge.ocr_enhance import deskew_grayscale_image, run_apple_vision_ocr, suppress_ruled_lines
from gradeforge.precision import (
    compute_deterministic_precheck,
    decompose_rubric_item,
    finalize_question_breakdown_item,
    locate_quote_span,
)
from gradeforge.rag import retrieve_relevant_rules
from gradeforge.rubric import map_student_answers_by_question, parse_rubric
from gradeforge.schemas import PrecisionOptions, RubricItem
from gradeforge.storage import JsonListStore
from tests._fake_keys import fake_provider_keys


class PrecisionOcrV31Tests(unittest.TestCase):
    def setUp(self) -> None:
        ensure_data_files()

    def test_deskew_and_ruled_line_suppression(self) -> None:
        import numpy as np

        canvas = Image.new("L", (900, 500), 255)
        draw = ImageDraw.Draw(canvas)
        for y in range(70, 440, 45):
            draw.line([(40, y), (860, y)], fill=165, width=1)
        for idx, line in enumerate(
            (
                "1(a) Photosynthesis converts light energy into glucose.",
                "1(b) Carbon dioxide enters via stomata by diffusion.",
                "2(a) Acceleration equals force divided by mass.",
            )
        ):
            draw.text((80, 90 + idx * 90), line, fill=18)

        tilted = canvas.rotate(-4.5, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
        deskewed, angle = deskew_grayscale_image(tilted, max_angle=6.0)
        self.assertGreater(abs(angle), 2.0)

        cleaned_np = suppress_ruled_lines(np.asarray(deskewed, dtype=np.float32))
        self.assertEqual(cleaned_np.shape[1], deskewed.size[0])
        # Verify text dark pixels remain preserved after ruled-line suppression
        self.assertLess(float(cleaned_np.min()), 80.0)

    def test_apple_vision_ocr_reads_bilingual_and_columns(self) -> None:
        if not apple_vision_available():
            self.skipTest("macOS Apple Vision runtime unavailable on this platform.")

        canvas = Image.new("RGB", (1200, 420), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.load_default(size=28) if hasattr(ImageFont, "load_default") else None
        draw.text((50, 40), "Question", fill=(10, 10, 10), font=font)
        draw.text((450, 40), "Answer", fill=(10, 10, 10), font=font)
        draw.text((880, 40), "Marks", fill=(10, 10, 10), font=font)
        draw.text((50, 120), "1(a)", fill=(10, 10, 10), font=font)
        draw.text((450, 120), "2400 J", fill=(10, 10, 10), font=font)
        draw.text((880, 120), "2", fill=(10, 10, 10), font=font)
        draw.text((50, 210), "1(b)", fill=(10, 10, 10), font=font)
        draw.text((450, 210), "Chlorophyll absorbs light", fill=(10, 10, 10), font=font)

        text, conf, words = run_apple_vision_ocr(canvas)
        self.assertGreaterEqual(words, 8)
        self.assertGreater(conf, 40.0)
        self.assertIn("2400", text)
        self.assertIn("|", text)

    def test_pdf_multimodal_preview_rendering_no_fitz_nameerror(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), "1(a) Force = 12 * 2 = 24 N", fontsize=14)
        pdf_bytes = doc.tobytes()
        doc.close()

        upload = UploadedDocument(role="student_paper", file_name="script.pdf", content_type="application/pdf", data=pdf_bytes)
        images = render_upload_preview_images([upload], max_pages=2)
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].startswith(b"\x89PNG"))

    def test_hybrid_watermarked_pdf_triggers_ocr(self) -> None:
        img = Image.new("RGB", (600, 300), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((30, 80), "1(a) Referential integrity prevents orphan records.", fill=(0, 0, 0))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")

        doc = pymupdf.open()
        page = doc.new_page(width=600, height=800)
        page.insert_image(pymupdf.Rect(20, 60, 580, 740), stream=img_buf.getvalue())
        page.insert_text((40, 770), "Scanned with CamScanner", fontsize=10)
        pdf_bytes = doc.tobytes()
        doc.close()

        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as check_doc:
            self.assertTrue(_page_needs_ocr(check_doc[0], "Scanned with CamScanner"))

        with patch("gradeforge.extraction._ocr_pil_image", return_value=("1(a) Referential integrity prevents orphan records.", [])):
            text, warnings, _count = _extract_pdf(pdf_bytes)
        self.assertIn("Referential integrity prevents orphan records", text)
        self.assertTrue(any("multi-engine OCR" in w for w in warnings))

    def test_question_first_segmentation_preserves_solid_state_and_prompt_anchors(self) -> None:
        rubric = parse_rubric(
            "1(a) Award solid state drive speed and write blocks. [2]\n1(b) Award floating gate transistors. [2]",
            4.0,
        )
        # Case A: answer line starts with question label and includes "solid state" / "write" nouns/verbs
        script_a = (
            "1a The solid state drive can write blocks quickly.\n"
            "1b Flash memory stores charge in floating gate transistors."
        )
        mapped_a = map_student_answers_by_question(script_a, rubric)
        self.assertIn("1(A)", mapped_a)
        self.assertIn("solid state drive can write", mapped_a["1(A)"][0])

        # Case B: student answers directly beneath a printed question stem containing [2]
        qp_b = "1(a) Explain why solid state storage is fast. [2]\n1(b) Describe how flash stores bits. [2]"
        script_b = (
            "1(a) Explain why solid state storage is fast. [2]\n"
            "Because it has no moving mechanical parts.\n"
            "1(b) Describe how flash stores bits. [2]\n"
            "Uses floating gate transistors."
        )
        mapped_b = map_student_answers_by_question(script_b, rubric, question_paper_text=qp_b)
        self.assertIn("1(A)", mapped_b)
        self.assertEqual(mapped_b["1(A)"][0], "Because it has no moving mechanical parts.")
        self.assertEqual(mapped_b["1(B)"][0], "Uses floating gate transistors.")

    def test_scientific_units_sig_figs_and_dimensional_equivalence(self) -> None:
        signals_ok = evaluate_numeric_and_unit_signals(
            "Calculate current: I = V / R = 0.30 A (give answer to 2 s.f.)",
            "I = 6 / 20 = 300 mA",
            required_units=["A"],
            required_numbers=["0.30"],
            rel_tol=0.015,
        )
        self.assertTrue(any("300 mA" in eq for eq in signals_ok["dimensionallyEquivalentMatches"]))
        self.assertEqual(signals_ok["missingRequiredUnits"], [])

        signals_pow_err = evaluate_numeric_and_unit_signals(
            "I = 0.30 A (2 s.f.)",
            "I = 0.3 mA",
            required_units=["A"],
            required_numbers=["0.30"],
            rel_tol=0.015,
        )
        self.assertTrue(any("10^-3" in err for err in signals_pow_err["unitPowerErrors"]))

        sig_good = evaluate_numeric_and_unit_signals(
            "Give answer to 2 s.f.: 0.24 kg",
            "0.24 kg",
            required_units=["kg"],
            required_numbers=["0.24"],
        )
        self.assertTrue(sig_good["sigFigSatisfied"])

        sig_bad = evaluate_numeric_and_unit_signals(
            "Give answer to 2 s.f.: 0.24 kg",
            "0.245 kg",
            required_units=["kg"],
            required_numbers=["0.24"],
        )
        self.assertFalse(sig_bad["sigFigSatisfied"])

        ecf = build_ecf_numeric_bindings(question_number="1(A)", scheme_numbers=["24"], student_answer="v = 12")
        self.assertIsNotNone(ecf)
        assert ecf is not None
        self.assertEqual(ecf["ratioToScheme"], 0.5)

    def test_m_to_a_mark_dependency_enforcement(self) -> None:
        item = decompose_rubric_item(
            RubricItem(questionNumber="1", maxQuestionMarks=3.0, criteria="M1: Force = 12 * 2 ; A1: 24 N ; B1: downward")
        )
        ctx = {
            "rubricItem": item,
            "questionNumber": "1",
            "studentAnswerEvidence": "12 + 2 = 24 N downward",
            "retrievedRules": [],
            "deterministicSignals": compute_deterministic_precheck(item=item, student_answer="12 + 2 = 24 N downward"),
        }
        row, warnings = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1",
                "marks": 2.0,
                "confidence": 0.9,
                "pointLedger": [
                    {"pointId": "M1", "markCode": "M1", "requirement": "12 * 2", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0},
                    {"pointId": "A1", "markCode": "A1", "requirement": "24 N", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "24 N"},
                    {"pointId": "B1", "markCode": "B1", "requirement": "downward", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "downward"},
                ],
            },
            context=ctx,
            full_student_text="12 + 2 = 24 N downward",
            precision=PrecisionOptions(allowErrorCarriedForward=False),
        )
        # M1=0 must force dependent A1=0 while preserving independent B1=1!
        self.assertEqual(row.marks, 1.0)
        self.assertEqual(row.pointLedger[1].awardedMarks, 0.0)
        self.assertEqual(row.pointLedger[2].awardedMarks, 1.0)
        self.assertIn("prerequisite method mark", row.pointLedger[1].dependencyNote.lower())
        self.assertTrue(any("[A1]" in w for w in warnings))

        ok, span = locate_quote_span("“24 N”", "Answer: 24 N downward")
        self.assertTrue(ok)
        self.assertIsNotNone(span)

    def test_hybrid_bm25_rag_and_threadsafe_storage(self) -> None:
        rows = [
            {"id": "1", "subject": "Chemistry", "questionType": "Redox", "rule": "Accept oxidation state increase +2."},
            {"id": "2", "subject": "History", "questionType": "Source", "rule": "Credit treaty date 1919."},
        ]
        hits = retrieve_relevant_rules(subject="Chemistry", query="1a oxidized copper electron loss", rows=rows, min_score=0.05)
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "1")

        with tempfile.TemporaryDirectory(prefix="gf_store_") as tmp:
            store = JsonListStore(Path(tmp) / "concurrent.json")
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda idx: store.prepend({"val": idx}, prefix="t", limit=50), range(24)))
            saved = store.read()
            self.assertEqual(len(saved), 24)
            self.assertEqual({row["val"] for row in saved}, set(range(24)))

    def test_live_codex_auth_rotation_and_config_toml_binding(self) -> None:
        from gradeforge.api_config import load_api_config, sync_codex_config_to_gradeforge
        from gradeforge.config import API_CONFIG_FILE

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        prev_auth = os.environ.get("CODEX_AUTH_FILE")
        prev_toml = os.environ.get("CODEX_CONFIG_TOML")
        try:
            with tempfile.TemporaryDirectory(prefix="gf_codex_") as tmp:
                auth_path = Path(tmp) / "auth.json"
                toml_path = Path(tmp) / "config.toml"
                auth_path.write_text(json.dumps({"OPENAI_API_KEY": "sk-codex-dummy-rotation-1"}), encoding="utf-8")
                toml_path.write_text(
                    'model = "gpt-6.1-sol"\n'
                    'model_reasoning_effort = "xhigh"\n'
                    'model_provider = "vsapi"\n'
                    'disable_response_storage = true\n\n'
                    '[model_providers.vsapi]\n'
                    'base_url = "http://198.51.100.10:8080/v1"\n'
                    'wire_api = "responses"\n',
                    encoding="utf-8",
                )
                os.environ["CODEX_AUTH_FILE"] = str(auth_path)
                os.environ["CODEX_CONFIG_TOML"] = str(toml_path)

                masked = sync_codex_config_to_gradeforge()
                self.assertEqual(masked["model"], "gpt-6.1-sol")
                self.assertEqual(masked["source"], str(auth_path))
                self.assertTrue(masked["useCodexAuth"])

                raw_file = json.loads(API_CONFIG_FILE.read_text(encoding="utf-8"))
                self.assertTrue(raw_file["useCodexAuth"])
                self.assertEqual(raw_file["apiKey"], "")

                # Rotate OPENAI_API_KEY dynamically in auth.json without touching api_config.json
                auth_path.write_text(json.dumps({"OPENAI_API_KEY": "sk-codex-dummy-rotation-2"}), encoding="utf-8")
                eff = load_api_config()
                self.assertEqual(eff["apiKey"], "sk-codex-dummy-rotation-2")
                self.assertEqual(eff["source"], str(auth_path))

                # Also verify OAuth tokens.access_token fallback format
                auth_path.write_text(json.dumps({"tokens": {"access_token": "tok-codex-oauth-3"}}), encoding="utf-8")
                eff2 = load_api_config()
                self.assertEqual(eff2["apiKey"], "tok-codex-oauth-3")
                self.assertEqual(eff2["source"], str(auth_path))
        finally:
            if prev_auth is None:
                os.environ.pop("CODEX_AUTH_FILE", None)
            else:
                os.environ["CODEX_AUTH_FILE"] = prev_auth
            if prev_toml is None:
                os.environ.pop("CODEX_CONFIG_TOML", None)
            else:
                os.environ["CODEX_CONFIG_TOML"] = prev_toml
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_vsapi_responses_codex_wire_format_and_503_model_fallback(self) -> None:
        from gradeforge.api_config import call_api_chat, sync_codex_config_to_gradeforge
        from gradeforge.config import API_CONFIG_FILE

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        prev_auth = os.environ.get("CODEX_AUTH_FILE")
        prev_toml = os.environ.get("CODEX_CONFIG_TOML")
        try:
            with tempfile.TemporaryDirectory(prefix="gf_wire_") as tmp:
                auth_path = Path(tmp) / "auth.json"
                toml_path = Path(tmp) / "config.toml"
                auth_path.write_text(json.dumps({"OPENAI_API_KEY": "sk-codex-dummy-wire"}), encoding="utf-8")
                toml_path.write_text(
                    'model = "gpt-6.1-sol"\n'
                    'model_reasoning_effort = "xhigh"\n'
                    'model_provider = "vsapi"\n\n'
                    '[model_providers.vsapi]\n'
                    'base_url = "http://198.51.100.10:8080/v1"\n'
                    'wire_api = "responses"\n',
                    encoding="utf-8",
                )
                os.environ["CODEX_AUTH_FILE"] = str(auth_path)
                os.environ["CODEX_CONFIG_TOML"] = str(toml_path)
                sync_codex_config_to_gradeforge()

                err_503 = MagicMock()
                err_503.status_code = 503
                err_503.headers = {"Content-Type": "application/json"}
                err_503.json.return_value = {"error": {"message": "Service temporarily unavailable", "type": "api_error"}}

                ok_200 = MagicMock()
                ok_200.status_code = 200
                ok_200.headers = {"Content-Type": "text/event-stream"}
                ok_200.iter_lines.return_value = [
                    'data: {"type":"response.output_text.delta","delta":"OK"}',
                    'data: {"type":"response.completed","response":{"model":"gpt-5.6-terra","usage":{"input_tokens":10,"output_tokens":2,"total_tokens":12}}}',
                    "data: [DONE]",
                ]

                with patch("gradeforge.api_config._post_json", side_effect=[err_503, ok_200]) as post_mock:
                    text, meta = call_api_chat("Reply OK", system_prompt="Be concise.", max_tokens=64)
                    self.assertEqual(text, "OK")
                    self.assertEqual(meta["model"], "gpt-5.6-terra")
                    self.assertEqual(meta["source"], str(auth_path))

                    first_call = post_mock.call_args_list[0]
                    payload = first_call.kwargs["payload"]
                    headers = first_call.kwargs["headers"]
                    self.assertEqual(payload["model"], "gpt-6.1-sol")
                    self.assertNotIn("max_output_tokens", payload)
                    self.assertEqual([item.get("type") for item in payload["input"]], ["message", "message"])
                    self.assertEqual(headers.get("Originator"), "codex_exec")
                    self.assertIn("codex_exec", headers.get("User-Agent", ""))
        finally:
            if prev_auth is None:
                os.environ.pop("CODEX_AUTH_FILE", None)
            else:
                os.environ["CODEX_AUTH_FILE"] = prev_auth
            if prev_toml is None:
                os.environ.pop("CODEX_CONFIG_TOML", None)
            else:
                os.environ["CODEX_CONFIG_TOML"] = prev_toml
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_provider_keys_vault_preserves_gemini_and_live_codex_across_switches(self) -> None:
        from gradeforge.api_config import masked_api_config, resolve_provider_profile, save_api_config
        from gradeforge.config import API_CONFIG_FILE

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        prev_auth = os.environ.get("CODEX_AUTH_FILE")
        prev_toml = os.environ.get("CODEX_CONFIG_TOML")
        try:
            with tempfile.TemporaryDirectory(prefix="gf_vault_") as tmp:
                auth_path = Path(tmp) / "auth.json"
                toml_path = Path(tmp) / "config.toml"
                auth_path.write_text(json.dumps({"OPENAI_API_KEY": "sk-unit-codex-vault-1111"}), encoding="utf-8")
                toml_path.write_text('model = "gpt-6.1-sol"\nmodel_provider = "vsapi"\n', encoding="utf-8")
                os.environ["CODEX_AUTH_FILE"] = str(auth_path)
                os.environ["CODEX_CONFIG_TOML"] = str(toml_path)

                save_api_config({"provider": "gemini", "model": "gemini-3.8-flash", "apiKey": "AIza-unit-test-gem-8888"})
                m1 = masked_api_config()
                self.assertEqual(m1["provider"], "gemini")
                self.assertTrue(m1["geminiKeySet"])
                self.assertTrue(m1["codexKeySet"])
                self.assertNotIn("8888", m1["rawConfigMasked"].replace("...8888", ""))

                # Switch to vsapi without passing apiKey -> gemini key remains preserved in vault
                save_api_config({"provider": "vsapi"})
                m2 = masked_api_config()
                self.assertEqual(m2["provider"], "vsapi")
                self.assertTrue(m2["geminiKeySet"])
                self.assertTrue(m2["codexKeySet"])
                self.assertEqual(resolve_provider_profile("gemini", "gemini-4-hydrogen")["apiKey"], "AIza-unit-test-gem-8888")
                self.assertEqual(resolve_provider_profile("vsapi")["apiKey"], "sk-unit-codex-vault-1111")
        finally:
            if prev_auth is None:
                os.environ.pop("CODEX_AUTH_FILE", None)
            else:
                os.environ["CODEX_AUTH_FILE"] = prev_auth
            if prev_toml is None:
                os.environ.pop("CODEX_CONFIG_TOML", None)
            else:
                os.environ["CODEX_CONFIG_TOML"] = prev_toml
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_gemini_model_cascade_thought_filtering_and_token_economy(self) -> None:
        from gradeforge.ai import grade_submission
        from gradeforge.api_config import save_api_config
        from gradeforge.config import API_CONFIG_FILE
        from gradeforge.schemas import ExtractedDocument

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        try:
            save_api_config({"provider": "gemini", "model": "gemini-3.8-flash", "apiKey": "AIza-unit-gem-cascade"})

            err_503 = MagicMock()
            err_503.status_code = 503
            err_503.headers = {"Content-Type": "application/json"}
            err_503.text = '{"error":{"code":503,"message":"high demand"}}'
            err_503.json.return_value = {"error": {"code": 503, "message": "high demand"}}

            grading_json = json.dumps(
                {
                    "breakdown": [
                        {
                            "questionNumber": "1",
                            "marks": 2,
                            "confidence": 0.94,
                            "pointLedger": [
                                {"pointId": "P1", "requirement": "acceleration 4 m/s^2", "status": "awarded", "awardedMarks": 2, "maxMarks": 2, "verbatimQuote": "a = 8 / 2 = 4 m/s^2"}
                            ],
                            "reasoning": "Correct.",
                        },
                        {
                            "questionNumber": "2",
                            "marks": 2,
                            "confidence": 0.95,
                            "pointLedger": [
                                {"pointId": "P1", "requirement": "momentum conserved", "status": "awarded", "awardedMarks": 2, "maxMarks": 2, "verbatimQuote": "total momentum conserved in closed system"}
                            ],
                            "reasoning": "Correct.",
                        },
                    ],
                    "overallFeedback": "Full marks.",
                }
            )
            ok_200 = MagicMock()
            ok_200.status_code = 200
            ok_200.headers = {"Content-Type": "application/json"}
            ok_200.json.return_value = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Internal draft reasoning..."},
                                {"text": grading_json},
                            ]
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 410,
                    "candidatesTokenCount": 140,
                    "thoughtsTokenCount": 95,
                    "totalTokenCount": 645,
                },
            }

            student = ExtractedDocument(
                role="student_paper",
                fileName="s.txt",
                contentType="text/plain",
                text="Q1 a = 8 / 2 = 4 m/s^2.\nQ2 Total momentum conserved in closed system with zero external force.",
                charCount=98,
                wordCount=18,
            )
            scheme = ExtractedDocument(
                role="mark_scheme",
                fileName="ms.txt",
                contentType="text/plain",
                text="Q1 Award 2 marks for 4 m/s^2. [2]\nQ2 Award 2 marks for total momentum conserved in closed system. [2]",
                charCount=101,
                wordCount=18,
            )

            with patch("gradeforge.api_config._post_json", side_effect=[err_503, ok_200]) as post_mock:
                res = grade_submission(
                    student_documents=[student],
                    mark_scheme_document=scheme,
                    max_marks=4,
                    subject="Physics",
                    preferred_model="gemini:gemini-3.8-flash",
                )
            self.assertEqual(res.totalAwarded, 4.0)
            self.assertEqual(res.engine, "gemini-gemini-3.6-flash-precision-v3")
            self.assertEqual(res.audit["apiCallCount"], 1)
            self.assertEqual(res.audit["reportWriter"], "chief-examiner-token-saver")
            self.assertEqual(res.audit["tokenUsage"]["reasoningTokens"], 95)
            self.assertEqual(res.audit["tokenUsage"]["totalTokens"], 550)

            self.assertIn("gemini-3.8-flash:generateContent", post_mock.call_args_list[0].args[0])
            self.assertIn("gemini-3.6-flash:generateContent", post_mock.call_args_list[1].args[0])
            gem_payload = post_mock.call_args_list[1].kwargs["payload"]
            prompt_text = gem_payload["contents"][0]["parts"][0]["text"]
            self.assertNotIn('\n  "questionsInPaperOrder"', prompt_text)
        finally:
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_cross_provider_failover_vsapi_503_to_gemini(self) -> None:
        from gradeforge.api_config import call_api_chat, save_api_config
        from gradeforge.config import API_CONFIG_FILE

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        try:
            save_api_config(
                {
                    "provider": "vsapi",
                    "model": "gpt-6.1-sol",
                    "enableProviderFailover": True,
                    "providerKeys": {"gemini": "AIza-unit-gem-failover"},
                }
            )
            save_api_config({"provider": "vsapi", "apiKey": "sk-unit-vsapi-failover", "enableProviderFailover": True})

            err_503 = MagicMock()
            err_503.status_code = 503
            err_503.headers = {"Content-Type": "application/json"}
            err_503.text = '{"error":{"message":"Service temporarily unavailable"}}'
            err_503.json.return_value = {"error": {"message": "Service temporarily unavailable"}}

            ok_gem = MagicMock()
            ok_gem.status_code = 200
            ok_gem.headers = {"Content-Type": "application/json"}
            ok_gem.json.return_value = {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 3, "totalTokenCount": 15},
            }

            with patch("gradeforge.api_config._post_json", side_effect=[err_503, err_503, ok_gem]):
                text, meta = call_api_chat("Reply OK", system_prompt="Briefly reply OK.")
                self.assertEqual(text, "OK")
                self.assertEqual(meta["provider"], "gemini")
                self.assertEqual(meta["model"], "gemini-3.8-flash")
                self.assertTrue(str(meta.get("failoverFrom", "")).startswith("vsapi:"))

            # Also verify cross-provider override when active config is gemini and override requests vsapi without apiKey
            save_api_config({"provider": "gemini", "model": "gemini-3.8-flash"})
            with patch("gradeforge.api_config._post_json", side_effect=[err_503, ok_gem]):
                text2, meta2 = call_api_chat(
                    "Reply OK",
                    system_prompt="Briefly reply OK.",
                    config_override={"provider": "vsapi", "model": "gpt-6.1-sol"},
                )
                self.assertEqual(text2, "OK")
                self.assertEqual(meta2["provider"], "gemini")
                self.assertEqual(meta2["failoverFrom"], "vsapi:gpt-6.1-sol")
        finally:
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_selectable_models_catalog_and_active_model_switching(self) -> None:
        from gradeforge.api_config import (
            list_selectable_marking_models,
            masked_api_config,
            save_api_config,
            select_active_model,
        )
        from gradeforge.config import API_CONFIG_FILE
        from gradeforge.server import index, models

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        prev_auth = os.environ.get("CODEX_AUTH_FILE")
        prev_toml = os.environ.get("CODEX_CONFIG_TOML")
        try:
            with tempfile.TemporaryDirectory(prefix="gf_models_") as tmp:
                auth_path = Path(tmp) / "auth.json"
                toml_path = Path(tmp) / "config.toml"
                auth_path.write_text(json.dumps({"OPENAI_API_KEY": "sk-unit-codex-models-1111"}), encoding="utf-8")
                toml_path.write_text('model = "gpt-6.1-sol"\nmodel_provider = "vsapi"\n', encoding="utf-8")
                os.environ["CODEX_AUTH_FILE"] = str(auth_path)
                os.environ["CODEX_CONFIG_TOML"] = str(toml_path)

                save_api_config({"provider": "gemini", "model": "gemini-3.8-flash", "apiKey": "AIza-unit-gem-models-9999"})
                catalog = list_selectable_marking_models()
                ids = [item["id"] for item in catalog]
                self.assertIn("gemini:gemini-3.8-flash", ids)
                self.assertIn("gemini:gemini-4-hydrogen", ids)
                self.assertIn("gemini:gemma-4-31b-it", ids)
                self.assertIn("vsapi:gpt-6.1-sol", ids)
                self.assertIn("vsapi:gpt-5.6-terra", ids)
                self.assertEqual(len(models()), len(catalog))

                # Switch active model to gemini-4-hydrogen -> preserves both keys
                sel_gem = select_active_model("gemini:gemini-4-hydrogen")
                self.assertEqual(sel_gem["provider"], "gemini")
                self.assertEqual(sel_gem["model"], "gemini-4-hydrogen")
                self.assertTrue(sel_gem["geminiKeySet"])
                self.assertTrue(sel_gem["codexKeySet"])

                # Switch active model to vsapi:gpt-6.1-sol -> still preserves gemini key in vault
                sel_vs = select_active_model("vsapi:gpt-6.1-sol")
                self.assertEqual(sel_vs["provider"], "vsapi")
                self.assertEqual(sel_vs["model"], "gpt-6.1-sol")
                self.assertTrue(sel_vs["geminiKeySet"])
                self.assertTrue(sel_vs["codexKeySet"])

                # Switch to a custom bare model id
                sel_custom = select_active_model("gemini-4-neon")
                self.assertEqual(sel_custom["provider"], "gemini")
                self.assertEqual(sel_custom["model"], "gemini-4-neon")
                self.assertIn("gemini-4-neon", [m["id"] for m in masked_api_config()["geminiModelSuggestions"]])

                # Verify no-store cache headers on root HTML response
                resp = index()
                self.assertIn("no-store", resp.headers.get("cache-control", ""))
        finally:
            if prev_auth is None:
                os.environ.pop("CODEX_AUTH_FILE", None)
            else:
                os.environ["CODEX_AUTH_FILE"] = prev_auth
            if prev_toml is None:
                os.environ.pop("CODEX_CONFIG_TOML", None)
            else:
                os.environ["CODEX_CONFIG_TOML"] = prev_toml
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_broken_tls_ca_bundle_and_dead_proxy_env_recovery(self) -> None:
        from gradeforge.api_config import _post_json, _sanitize_tls_and_proxy_env

        env_keys = (
            "SSL_CERT_FILE",
            "REQUESTS_CA_BUNDLE",
            "CURL_CA_BUNDLE",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "http_proxy",
            "https_proxy",
        )
        saved_env = {k: os.environ.get(k) for k in env_keys}
        try:
            dead_cert = "/var/folders/jp/fake_nonexistent/T/proxy_cert_1495233291.pem"
            os.environ["SSL_CERT_FILE"] = dead_cert
            os.environ["REQUESTS_CA_BUNDLE"] = dead_cert
            os.environ["CURL_CA_BUNDLE"] = dead_cert
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:1"
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"

            verify_path, had_dead = _sanitize_tls_and_proxy_env()
            self.assertTrue(had_dead)
            self.assertNotIn("SSL_CERT_FILE", os.environ)
            self.assertNotIn("REQUESTS_CA_BUNDLE", os.environ)
            self.assertNotIn("HTTPS_PROXY", os.environ)
            self.assertTrue(verify_path is True or Path(str(verify_path)).is_file())

            # Also verify runtime recovery when requests.post raises OSError (TLS cert bundle invalid)
            ok_resp = MagicMock()
            ok_resp.status_code = 200
            mock_session = MagicMock()
            mock_session.__enter__.return_value = mock_session
            mock_session.__exit__.return_value = False
            mock_session.post.return_value = ok_resp

            with (
                patch(
                    "gradeforge.api_config.requests.post",
                    side_effect=OSError("Could not find a suitable TLS CA certificate bundle"),
                ),
                patch("gradeforge.api_config.requests.Session", return_value=mock_session),
            ):
                resp = _post_json(
                    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
                    headers={"Content-Type": "application/json"},
                    payload={"contents": []},
                    timeout=15,
                    max_attempts=1,
                )
                self.assertEqual(resp.status_code, 200)
                self.assertFalse(mock_session.trust_env)
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_gemini_low_effort_omits_zero_budget_and_deep_503_cascade_to_gemma(self) -> None:
        from gradeforge import __version__
        from gradeforge.api_config import save_api_config, test_api_connection
        from gradeforge.config import API_CONFIG_FILE
        from gradeforge.server import status

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        try:
            save_api_config({"provider": "gemini", "model": "gemini-3.8-flash", "apiKey": "AIza-unit-deep-cascade"})
            st = status()
            self.assertEqual(st["version"], __version__)
            self.assertIn("gemini:gemini-3.8-flash", st["markingEngine"])

            err_503 = MagicMock()
            err_503.status_code = 503
            err_503.headers = {"Content-Type": "application/json"}
            err_503.text = '{"error":{"code":503,"message":"This model is currently experiencing high demand."}}'
            err_503.json.return_value = {"error": {"code": 503, "message": "This model is currently experiencing high demand."}}

            ok_gemma = MagicMock()
            ok_gemma.status_code = 200
            ok_gemma.headers = {"Content-Type": "application/json"}
            ok_gemma.json.return_value = {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"promptTokenCount": 14, "candidatesTokenCount": 2, "totalTokenCount": 16},
            }

            # Simulate simultaneous 503 across 3.8-flash, 3.5-flash-lite, 3.1-flash-lite -> gemma-4-26b-a4b-it succeeds
            with patch(
                "gradeforge.api_config._post_json",
                side_effect=[err_503, err_503, err_503, ok_gemma],
            ) as post_mock:
                conn = test_api_connection()
                self.assertTrue(conn["ok"])
                self.assertEqual(conn["model"], "gemma-4-26b-a4b-it")
                # First call (low effort) must NOT include thinkingConfig: {thinkingBudget: 0}
                first_gen_cfg = post_mock.call_args_list[0].kwargs["payload"]["generationConfig"]
                self.assertNotIn("thinkingConfig", first_gen_cfg)
                # Gemma call folds systemInstruction into contents and omits thinkingConfig
                gemma_payload = post_mock.call_args_list[3].kwargs["payload"]
                self.assertNotIn("systemInstruction", gemma_payload)
                self.assertIn("connectivity test", gemma_payload["contents"][0]["parts"][0]["text"])
        finally:
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_spatial_pdf_and_image_question_regions_mark_codes_and_phrase_underlines(self) -> None:
        from gradeforge.schemas import (
            AtomicMarkPoint,
            BreakdownItem,
            ExtractedDocument,
            MarkingResult,
            PointDecision,
            RubricItem,
        )
        from gradeforge.spatial_layout import align_breakdown_to_spatial_pages, extract_spatial_pages

        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((64, 110), "1(a) Force calculation: F = m * a = 12 * 2 = 24 N downward.", fontsize=12)
        page.insert_text((64, 240), "1(b) Momentum is conserved in an isolated system.", fontsize=12)
        page.insert_text((64, 290), "However total kinetic energy is always created out of nothing.", fontsize=12)
        page.insert_text((64, 430), "2(a) Sound waves travel through vacuum at light speed.", fontsize=12)
        pdf_bytes = doc.tobytes()
        doc.close()

        upload = UploadedDocument(role="student_paper", file_name="igcse_physics.pdf", content_type="application/pdf", data=pdf_bytes)
        pages = extract_spatial_pages([upload])
        self.assertEqual(len(pages), 1)
        self.assertGreaterEqual(len(pages[0]["lines"]), 3)

        result = MarkingResult(
            totalAwarded=3.0,
            maxMarks=6.0,
            engine="test-spatial",
            overallFeedback="Done.",
            extractedDocuments=[
                ExtractedDocument(role="mark_scheme", fileName="ms.txt", text="Cambridge IGCSE Physics 0625 Mark Scheme")
            ],
            rubric=[
                RubricItem(
                    questionNumber="1(A)",
                    maxQuestionMarks=2.0,
                    criteria="Formula F=ma substitution 12*2 ; final answer 24 N",
                    atomicPoints=[
                        AtomicMarkPoint(pointId="P1", requirement="Formula F = m * a substitution 12 * 2", maxMarks=1.0),
                        AtomicMarkPoint(pointId="P2", requirement="Final answer 24 N", maxMarks=1.0),
                    ],
                ),
                RubricItem(
                    questionNumber="1(B)",
                    maxQuestionMarks=2.0,
                    criteria="Conserved in an isolated system ; zero external resultant force",
                    atomicPoints=[
                        AtomicMarkPoint(pointId="P1", requirement="conserved in an isolated system", maxMarks=1.0),
                        AtomicMarkPoint(pointId="P2", requirement="zero external resultant force", maxMarks=1.0),
                    ],
                ),
                RubricItem(
                    questionNumber="2(A)",
                    maxQuestionMarks=2.0,
                    criteria="Requires medium vibrating particles",
                    atomicPoints=[
                        AtomicMarkPoint(pointId="P1", requirement="requires medium vibrating particles", maxMarks=2.0),
                    ],
                ),
            ],
            breakdown=[
                BreakdownItem(
                    questionNumber="1(A)",
                    marks=2.0,
                    maxQuestionMarks=2.0,
                    reasoning="Full marks.",
                    pointLedger=[
                        PointDecision(pointId="P1", requirement="Formula F = m * a substitution 12 * 2", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="F = m * a = 12 * 2"),
                        PointDecision(pointId="P2", requirement="Final answer 24 N", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="24 N"),
                    ],
                ),
                BreakdownItem(
                    questionNumber="1(B)",
                    marks=1.0,
                    maxQuestionMarks=2.0,
                    reasoning="Half credit.",
                    pointLedger=[
                        PointDecision(pointId="P1", requirement="conserved in an isolated system", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="conserved in an isolated system"),
                        PointDecision(pointId="P2", requirement="zero external resultant force", status="not_awarded", awardedMarks=0.0, maxMarks=1.0),
                    ],
                ),
                BreakdownItem(
                    questionNumber="2(A)",
                    marks=0.0,
                    maxQuestionMarks=2.0,
                    reasoning="Incorrect physics.",
                    pointLedger=[
                        PointDecision(pointId="P1", requirement="requires medium vibrating particles", status="not_awarded", awardedMarks=0.0, maxMarks=2.0),
                    ],
                ),
            ],
        )

        align_breakdown_to_spatial_pages(result, pages, exam_board="cambridge_cie", subject="Sciences")
        self.assertEqual(len(result.scriptPages), 1)
        b1a, b1b, b2a = result.breakdown

        # Verify Green / Yellow / Red status classification
        self.assertEqual(b1a.statusColor, "green")
        self.assertEqual(b1b.statusColor, "yellow")
        self.assertEqual(b2a.statusColor, "red")

        # Verify monotonic answer-start vertical anchors matching PDF layout & multi-sentence segmentation
        self.assertLess(b1a.anchorY, b1b.anchorY)
        self.assertLess(b1b.anchorY, b2a.anchorY)
        self.assertEqual(len(b1a.questionRegions), 1)
        self.assertEqual(len(b1b.answerSegments), 2)
        self.assertEqual(b1b.answerSegments[0].statusColor, "green")
        self.assertEqual(b1b.answerSegments[1].statusColor, "yellow")
        self.assertEqual(len(b2a.questionRegions), 1)

        # Verify IGCSE M1 / A1 / B1 mark codes inferred cleanly
        self.assertEqual(b1a.pointLedger[0].markCode, "M1")
        self.assertEqual(b1a.pointLedger[1].markCode, "A1")
        self.assertTrue(b1b.pointLedger[0].markCode.startswith("B"))

        # Verify phrase-level sub-box underlining (tighter than full line width!)
        self.assertEqual(len(b1a.creditHighlights), 2)
        box_24n = b1a.creditHighlights[1].boxes[0]
        self.assertLess(box_24n.w, b1a.questionRegions[0].w * 0.45)
        self.assertGreater(box_24n.x, b1a.questionRegions[0].x + 0.15)
        self.assertEqual(len(b2a.creditHighlights), 0)

    def test_markdown_and_latex_scheme_and_script_workflow_serves_page_assets(self) -> None:
        from gradeforge.rubric import parse_rubric
        from gradeforge.server import get_page_asset
        from gradeforge.workflow import run_marking_workflow

        md_scheme = (
            "# A-Level Mechanics Mark Scheme\n\n"
            "| Question | Mark Scheme | Marks |\n"
            "| :--- | :--- | :---: |\n"
            "| **1(a)** | **M1:** Use $E_k = \\frac{1}{2}mv^2 = 0.5 \\times 2 \\times 6^2$ <br> **A1:** $36\\text{ J}$ | 2 |\n"
            "| **1(b)** | **B1:** Total mechanical energy remains constant when air resistance is negligible | 1 |\n"
        )
        parsed = parse_rubric(md_scheme, 3.0)
        self.assertEqual([r.questionNumber for r in parsed], ["1(A)", "1(B)"])
        self.assertEqual([r.maxQuestionMarks for r in parsed], [2.0, 1.0])
        self.assertIn("\\frac{1}{2}mv^2", parsed[0].criteria)

        md_student = (
            "## 1(a)\n"
            "Kinetic energy $E_k = 0.5 \\times 2 \\times 6^2 = 36\\text{ J}$.\n\n"
            "## 1(b)\n"
            "Total mechanical energy remains constant because air resistance is negligible.\n"
        )
        fake_ai_reply = json.dumps(
            {
                "breakdown": [
                    {
                        "questionNumber": "1(A)",
                        "marks": 2.0,
                        "confidence": 0.96,
                        "pointLedger": [
                            {"pointId": "M1", "markCode": "M1", "requirement": "Use $E_k = \\frac{1}{2}mv^2$", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "0.5 \\times 2 \\times 6^2"},
                            {"pointId": "A1", "markCode": "A1", "requirement": "$36\\text{ J}$", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "36\\text{ J}"},
                        ],
                        "reasoning": "Both **M1** ($E_k = \\frac{1}{2}mv^2$) and **A1** ($36\\text{ J}$) awarded.",
                    },
                    {
                        "questionNumber": "1(B)",
                        "marks": 1.0,
                        "confidence": 0.95,
                        "pointLedger": [
                            {"pointId": "B1", "markCode": "B1", "requirement": "Total mechanical energy remains constant", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "Total mechanical energy remains constant"},
                        ],
                        "reasoning": "Awarded **B1**.",
                    },
                ],
                "overallFeedback": "Excellent A-Level mechanics script.",
            }
        )
        with (
            fake_provider_keys(deepseek="sk-ds-unit-test-not-a-real-key", kimi="sk-ms-unit-test-not-a-real-key"),
            patch("gradeforge.ai.call_api_chat", return_value=(fake_ai_reply, {"provider": "gemini", "model": "gemini-3.5-flash-lite", "usage": {}})),
        ):
            out = run_marking_workflow(
                uploads=[
                    UploadedDocument(role="student_paper", file_name="student.md", content_type="text/markdown", data=md_student.encode("utf-8")),
                    UploadedDocument(role="mark_scheme", file_name="scheme.md", content_type="text/markdown", data=md_scheme.encode("utf-8")),
                ],
                subject="Sciences",
                max_marks=3.0,
                save_history=False,
            )
        self.assertEqual(out.result.totalAwarded, 3.0)
        self.assertEqual(len(out.result.scriptPages), 1)
        img_url = out.result.scriptPages[0].imageUrl
        self.assertTrue(img_url.startswith("/api/page-assets/"))
        parts = img_url.strip("/").split("/")
        file_resp = get_page_asset(parts[2], parts[3])
        self.assertTrue(Path(file_resp.path).is_file())
        self.assertGreater(len(out.result.breakdown[0].creditHighlights), 0)

    def test_deepseek_models_catalog_alias_cascade_and_402_failover(self) -> None:
        from gradeforge.api_config import (
            call_api_chat,
            list_selectable_marking_models,
            masked_api_config,
            save_api_config,
            select_active_model,
        )
        from gradeforge.config import API_CONFIG_FILE

        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        try:
            save_api_config(
                {
                    "provider": "gemini",
                    "model": "gemini-3.8-flash",
                    "apiKey": "AIza-unit-gem-ds-test",
                    "providerKeys": {"deepseek": "sk-unit-deepseek-test-9999"},
                    "enableProviderFailover": True,
                }
            )
            m = masked_api_config()
            self.assertTrue(m["deepseekKeySet"])
            self.assertTrue(m["geminiKeySet"])
            self.assertEqual(m["deepseekKeyMasked"], "sk-u...9999")

            catalog = list_selectable_marking_models()
            ds_items = [c for c in catalog if c["provider"] == "deepseek"]
            self.assertEqual(
                [c["id"] for c in ds_items],
                [
                    "deepseek:deepseek-flash",
                    "deepseek:deepseek-v4-pro",
                    "deepseek:deepseek-reasoner",
                    "deepseek:deepseek-chat",
                ],
            )
            self.assertTrue(all(c["configured"] for c in ds_items))

            # Select DeepSeek V4 Pro as active model; verify both vault keys remain intact
            sel = select_active_model("deepseek:deepseek-v4-pro")
            self.assertEqual(sel["provider"], "deepseek")
            self.assertEqual(sel["model"], "deepseek-v4-pro")
            self.assertTrue(sel["deepseekKeySet"])
            self.assertTrue(sel["geminiKeySet"])

            # Case 1: legacy alias deepseek-reasoner gets 404 -> cascades to deepseek-v4-pro (200 OK)
            select_active_model("deepseek:deepseek-reasoner")
            err_404 = MagicMock()
            err_404.status_code = 404
            err_404.headers = {"Content-Type": "application/json"}
            err_404.text = '{"error":{"message":"Model Not Exist"}}'
            err_404.json.return_value = {"error": {"message": "Model Not Exist"}}

            ok_ds = MagicMock()
            ok_ds.status_code = 200
            ok_ds.headers = {"Content-Type": "application/json"}
            ok_ds.json.return_value = {
                "choices": [{"message": {"content": '{"score": 2}', "reasoning_content": "Step 1..."}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 15, "completion_tokens_details": {"reasoning_tokens": 9}, "total_tokens": 35},
            }

            with patch("gradeforge.api_config._post_json", side_effect=[err_404, ok_ds]) as post_mock:
                txt, meta = call_api_chat("Score Q1", system_prompt="JSON only.", expect_json=True)
                self.assertEqual(txt, '{"score": 2}')
                self.assertEqual(meta["provider"], "deepseek")
                self.assertEqual(meta["model"], "deepseek-v4-pro")
                self.assertEqual(meta["usage"]["reasoningTokens"], 9)
                self.assertEqual(post_mock.call_args_list[1].kwargs["payload"]["model"], "deepseek-v4-pro")

            # Case 2: DeepSeek returns HTTP 402 Insufficient Balance -> fails over seamlessly to Gemini
            err_402 = MagicMock()
            err_402.status_code = 402
            err_402.headers = {"Content-Type": "application/json"}
            err_402.text = '{"error":{"message":"Insufficient Balance"}}'
            err_402.json.return_value = {"error": {"message": "Insufficient Balance"}}

            ok_gem = MagicMock()
            ok_gem.status_code = 200
            ok_gem.headers = {"Content-Type": "application/json"}
            ok_gem.json.return_value = {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12},
            }

            select_active_model("deepseek:deepseek-v4-pro")
            with patch("gradeforge.api_config._post_json", side_effect=[err_402, ok_gem]):
                txt2, meta2 = call_api_chat("Reply OK", system_prompt="Briefly reply OK.")
                self.assertEqual(txt2, "OK")
                self.assertEqual(meta2["provider"], "gemini")
                self.assertEqual(meta2["failoverFrom"], "deepseek:deepseek-v4-pro")
        finally:
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

    def test_pdf_and_docx_export_with_spatial_overlays_and_history_endpoints(self) -> None:
        import io
        import zipfile
        from gradeforge.config import HISTORY_FILE, ROOT_DIR
        from gradeforge.server import add_history, export_history_entry, export_report, update_history_entry

        from gradeforge.storage import history_store as _hs_test
        _hs_before = _hs_test.read()
        hist_backup = HISTORY_FILE.read_bytes() if HISTORY_FILE.exists() else None
        try:
            sample_result = {
                "subject": "Sciences",
                "totalAwarded": 4.5,
                "maxMarks": 5.0,
                "overallFeedback": "Strong physics derivation with minor rounding issue.",
                "studentSummary": "You earned 4.5/5 marks (90%).",
                "reportNarrative": "Full examiner moderation narrative.",
                "engine": "gemini:gemini-3.8-flash",
                "scriptPages": [
                    {"pageNumber": 1, "fileName": "script.pdf", "width": 1240, "height": 1754, "imageUrl": "/api/page-assets/test/page_1.jpg"}
                ],
                "breakdown": [
                    {
                        "questionNumber": "1(a)",
                        "marks": 4.5,
                        "maxQuestionMarks": 5.0,
                        "reasoning": "Correctly applied Newton's second law $F = ma$ and stated equilibrium.",
                        "studentComment": "Well structured calculation.",
                        "statusColor": "green",
                        "anchorPage": 1,
                        "anchorY": 0.14,
                        "answerSegments": [
                            {"page": 1, "x": 0.08, "y": 0.14, "w": 0.78, "h": 0.09, "segmentIndex": 1, "statusColor": "green", "earnedCodes": ["B1", "M1", "A1"]}
                        ],
                        "creditHighlights": [
                            {
                                "pointId": "P1",
                                "markCode": "B1",
                                "requirement": "States resultant force is zero",
                                "awardedMarks": 1.0,
                                "maxMarks": 1.0,
                                "status": "awarded",
                                "boxes": [{"page": 1, "x": 0.12, "y": 0.15, "w": 0.34, "h": 0.024}],
                            }
                        ],
                        "pointLedger": [
                            {
                                "pointId": "P1",
                                "markCode": "B1",
                                "requirement": "States resultant force is zero",
                                "maxMarks": 1.0,
                                "awardedMarks": 1.0,
                                "status": "awarded",
                                "verbatimQuote": "resultant force is zero",
                                "quoteVerified": True,
                            }
                        ],
                    }
                ],
            }

            # 1. Direct PDF export
            pdf_resp = export_report(
                {"result": sample_result, "format": "pdf", "studentName": "Alex Rivera", "paperTitle": "IGCSE Physics P4"}
            )
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertTrue(pdf_resp.body.startswith(b"%PDF-"))
            self.assertIn("GradeForge_Alex_Rivera_IGCSE_Physics_P4.pdf", pdf_resp.headers.get("content-disposition", ""))

            # 2. Direct DOCX export
            docx_resp = export_report(
                {"result": sample_result, "format": "docx", "studentName": "Alex Rivera", "paperTitle": "IGCSE Physics P4"}
            )
            self.assertEqual(docx_resp.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(docx_resp.body), "r") as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                self.assertIn("Alex Rivera", doc_xml)
                self.assertIn("IGCSE Physics P4", doc_xml)
                self.assertIn("[B1]", doc_xml)

            # 3. History storage, score-override PUT update, and direct History export
            rows = add_history(
                {
                    "studentName": "Alex Rivera",
                    "paperTitle": "IGCSE Physics P4",
                    "subject": "Sciences",
                    "awardedMarks": 4.5,
                    "maxMarks": 5.0,
                    "breakdown": sample_result["breakdown"],
                    "scriptPages": sample_result["scriptPages"],
                    "engine": "gemini:gemini-3.8-flash",
                }
            )
            created_id = rows[0]["id"]

            updated = update_history_entry(created_id, {"awardedMarks": 5.0, "maxMarks": 5.0})
            self.assertEqual(updated["awardedMarks"], 5.0)

            hist_pdf = export_history_entry(created_id, {"format": "pdf"})
            self.assertEqual(hist_pdf.status_code, 200)
            self.assertTrue(hist_pdf.body.startswith(b"%PDF-"))

            hist_docx = export_history_entry(created_id, {"format": "docx"})
            self.assertEqual(hist_docx.status_code, 200)
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(hist_docx.body)))

            # 4. Verify UI wires native save bridge, History tab, hover-only Q & M1/B1 tags, persistent session bar, % progress, and GPU layout
            from gradeforge.server import _infer_stage_progress

            p1 = _infer_stage_progress("Extracting text & tables from uploaded documents.", 0)
            p2 = _infer_stage_progress("Rendering scanned pages & word coordinates...", p1)
            p3 = _infer_stage_progress("Gemini: Pass 1 Examiner grading Q1(a), 1(b) (1/2, ~1800 tokens)...", p2)
            p4 = _infer_stage_progress("Completed Pass 1 Q1(a), 1(b) (2/2).", p3)
            p5 = _infer_stage_progress("Aligning answer segments & earned-mark coordinates...", p4)
            self.assertTrue(0 < p1 < p2 < p3 < p4 < p5 < 100)

            ui_html = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT_DIR / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
            self.assertIn("gradeforgeSaveFile", ui_html)
            self.assertIn(".credit-box-overlay:hover .credit-stamp", ui_html)
            self.assertIn(".q-region-overlay:hover .q-region-tag", ui_html)
            self.assertIn("visibility: hidden;", ui_html)
            self.assertNotIn("showCreditHoverCard", ui_html)
            self.assertIn('id="persistentSessionBar"', ui_html)
            self.assertIn("closePreviousMarkingWindow", ui_html)
            self.assertIn("closeCurrentMarkingWindow", ui_html)
            self.assertIn('id="jobPctLabel"', ui_html)
            self.assertIn("contain: inline-size;", ui_html)
            self.assertIn("cleanStageMessage", ui_html)
            self.assertIn("translate3d(0, ${topPx}px, 0)", ui_html)
            self.assertIn('tabHistory: "History"', ui_html)
            self.assertIn('tabHistory: "历史记录"', ui_html)
        finally:
            _hs_test.write(_hs_before)
            if hist_backup is None:
                HISTORY_FILE.unlink(missing_ok=True)
            else:
                HISTORY_FILE.write_bytes(hist_backup)

    def test_rotated_images_90_180_270_auto_orient_and_pinpoint_align(self) -> None:
        import io
        from PIL import Image, ImageDraw
        from gradeforge.extraction import UploadedDocument, extract_document
        from gradeforge.schemas import BreakdownItem, MarkingResult, PointDecision, RubricItem
        from gradeforge.spatial_layout import _load_script_font, align_breakdown_to_spatial_pages, extract_spatial_pages

        # Build a realistic portrait student exam script image (900 x 1260)
        canvas = Image.new("RGB", (900, 1260), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        font = _load_script_font(26, mono=False)
        draw.text((70, 110), "1 (a) State the condition for equilibrium of forces.", fill=(0, 0, 0), font=font)
        draw.text((70, 148), "Write your answer clearly below. [1]", fill=(0, 0, 0), font=font)
        # Student answer 1(a) starts at y = 210 / 1260 = 0.167
        draw.text((90, 210), "Resultant force is zero so velocity stays constant.", fill=(15, 15, 15), font=font)

        # Contextual sub-question '(b)' WITHOUT repeating '1'!
        draw.text((70, 460), "(b) A trolley of mass 2 kg moves at 4 m/s.", fill=(0, 0, 0), font=font)
        draw.text((70, 498), "Calculate the momentum of the trolley. [2]", fill=(0, 0, 0), font=font)
        # Student answer 1(b) starts at y = 565 / 1260 = 0.448
        draw.text((90, 565), "Momentum p = 2 x 4 = 8 kg m/s", fill=(15, 15, 15), font=font)

        for rot_deg in (90, 180, 270, 97):
            rotated_im = canvas.rotate(rot_deg, expand=True, fillcolor=(255, 255, 255))
            buf = io.BytesIO()
            rotated_im.save(buf, format="PNG")
            upload = UploadedDocument(
                role="student_paper",
                file_name=f"rotated_{rot_deg}.png",
                content_type="image/png",
                data=buf.getvalue(),
            )

            doc = extract_document(upload)
            self.assertIn("zero", doc.text.lower(), f"Failed OCR on {rot_deg}° rotated image: {doc.text!r}")
            self.assertIn("momentum", doc.text.lower(), f"Failed OCR on {rot_deg}° rotated image: {doc.text!r}")

            sp_pages = extract_spatial_pages([upload])
            self.assertEqual(len(sp_pages), 1)
            # Auto-oriented back to portrait!
            self.assertLess(sp_pages[0]["width"], sp_pages[0]["height"], f"Expected portrait restoration for {rot_deg}°")

            mr = MarkingResult(
                totalAwarded=3.0,
                maxMarks=3.0,
                rubric=[
                    RubricItem(questionNumber="1(a)", maxQuestionMarks=1.0, criteria="Resultant force is zero"),
                    RubricItem(questionNumber="1(b)", maxQuestionMarks=2.0, criteria="p = mv = 8 kg m/s"),
                ],
                breakdown=[
                    BreakdownItem(
                        questionNumber="1(a)",
                        marks=1.0,
                        maxQuestionMarks=1.0,
                        reasoning="Correct.",
                        pointLedger=[
                            PointDecision(
                                pointId="P1",
                                markCode="B1",
                                requirement="Resultant force is zero",
                                maxMarks=1.0,
                                awardedMarks=1.0,
                                status="awarded",
                                verbatimQuote="Resultant force is zero",
                            )
                        ],
                    ),
                    BreakdownItem(
                        questionNumber="1(b)",
                        marks=2.0,
                        maxQuestionMarks=2.0,
                        reasoning="Correct momentum.",
                        pointLedger=[
                            PointDecision(
                                pointId="P1",
                                markCode="M1",
                                requirement="2 x 4",
                                maxMarks=1.0,
                                awardedMarks=1.0,
                                status="awarded",
                                verbatimQuote="2 x 4 = 8",
                            )
                        ],
                    ),
                ],
                overallFeedback="Good",
                engine="test",
            )
            align_breakdown_to_spatial_pages(mr, sp_pages, exam_board="cambridge_cie")

            q1a, q1b = mr.breakdown[0], mr.breakdown[1]
            # Anchor lands right on student's answer (~0.167), NOT up on printed question stem (~0.087)!
            self.assertGreater(q1a.anchorY, 0.135, f"1(a) anchor too high on {rot_deg}°: {q1a.anchorY}")
            self.assertLess(q1a.anchorY, 0.24, f"1(a) anchor too low on {rot_deg}°: {q1a.anchorY}")
            # Contextual '(b)' resolved to '1(b)' and anchored right on student's answer (~0.448), below '[2]'!
            self.assertGreater(q1b.anchorY, 0.41, f"1(b) anchor too high on {rot_deg}°: {q1b.anchorY}")
            self.assertLess(q1b.anchorY, 0.52, f"1(b) anchor too low on {rot_deg}°: {q1b.anchorY}")
            self.assertTrue(len(q1a.creditHighlights) >= 1)
            self.assertTrue(len(q1b.creditHighlights) >= 1)

    def test_rotated_pdf_pages_and_contextual_subquestions_align_accurately(self) -> None:
        import pymupdf as fitz
        from gradeforge.extraction import UploadedDocument, extract_document
        from gradeforge.schemas import BreakdownItem, MarkingResult, PointDecision, RubricItem
        from gradeforge.spatial_layout import align_breakdown_to_spatial_pages, extract_spatial_pages

        for rot_meta in (90, 180, 270):
            pdf = fitz.open()
            page = pdf.new_page(width=595, height=842)
            # Standalone '1' in left margin + contextual '(a)(i)', '(ii)', '(b)' and multi-line '[marks]' prompts
            page.insert_text((42, 90), "1", fontsize=13)
            page.insert_text((66, 90), "(a) (i) Define gravitational field strength", fontsize=12)
            page.insert_text((66, 108), "at a point in a gravitational field. [1]", fontsize=12)
            # Answer 1(a)(i) at y = 138 / 842 = 0.164
            page.insert_text((76, 138), "Force per unit mass acting on a small test mass.", fontsize=12)

            page.insert_text((66, 260), "(ii) State the SI unit of field strength. [1]", fontsize=12)
            # Answer 1(a)(ii) at y = 290 / 842 = 0.344
            page.insert_text((76, 290), "N kg^-1", fontsize=12)

            page.insert_text((66, 430), "(b) Calculate the weight of a 5.0 kg mass", fontsize=12)
            page.insert_text((66, 448), "where g = 9.8 N kg^-1. [2]", fontsize=12)
            # Answer 1(b) at y = 482 / 842 = 0.572
            page.insert_text((76, 482), "W = mg = 5.0 x 9.8 = 49 N", fontsize=12)

            page.set_rotation(rot_meta)
            pdf_bytes = pdf.tobytes()
            pdf.close()

            up = UploadedDocument(
                role="student_paper",
                file_name=f"exam_rot_{rot_meta}.pdf",
                content_type="application/pdf",
                data=pdf_bytes,
            )
            extracted = extract_document(up)
            self.assertIn("Force per unit mass", extracted.text)
            self.assertIn("49 N", extracted.text)

            sp = extract_spatial_pages([up])
            self.assertEqual(len(sp), 1)
            self.assertLess(sp[0]["width"], sp[0]["height"], f"PDF rot={rot_meta} was not restored to upright portrait")

            mr = MarkingResult(
                totalAwarded=4.0,
                maxMarks=4.0,
                rubric=[
                    RubricItem(questionNumber="1(a)(i)", maxQuestionMarks=1.0, criteria="Force per unit mass"),
                    RubricItem(questionNumber="1(a)(ii)", maxQuestionMarks=1.0, criteria="N kg^-1"),
                    RubricItem(questionNumber="1(b)", maxQuestionMarks=2.0, criteria="49 N"),
                ],
                breakdown=[
                    BreakdownItem(
                        questionNumber="1(a)(i)",
                        marks=1.0,
                        maxQuestionMarks=1.0,
                        reasoning="OK",
                        pointLedger=[
                            PointDecision(
                                pointId="P1",
                                markCode="B1",
                                requirement="Force per unit mass",
                                maxMarks=1.0,
                                awardedMarks=1.0,
                                status="awarded",
                                verbatimQuote="Force per unit mass",
                            )
                        ],
                    ),
                    BreakdownItem(
                        questionNumber="1(a)(ii)",
                        marks=1.0,
                        maxQuestionMarks=1.0,
                        reasoning="OK",
                        pointLedger=[
                            PointDecision(
                                pointId="P1",
                                markCode="B1",
                                requirement="N kg^-1",
                                maxMarks=1.0,
                                awardedMarks=1.0,
                                status="awarded",
                                verbatimQuote="N kg^-1",
                            )
                        ],
                    ),
                    BreakdownItem(
                        questionNumber="1(b)",
                        marks=2.0,
                        maxQuestionMarks=2.0,
                        reasoning="OK",
                        pointLedger=[
                            PointDecision(
                                pointId="P1",
                                markCode="A1",
                                requirement="49 N",
                                maxMarks=2.0,
                                awardedMarks=2.0,
                                status="awarded",
                                verbatimQuote="49 N",
                            )
                        ],
                    ),
                ],
                overallFeedback="Great",
                engine="test",
            )
            align_breakdown_to_spatial_pages(mr, sp, exam_board="cambridge_cie")

            b_ai, b_aii, b_b = mr.breakdown
            self.assertAlmostEqual(b_ai.anchorY, 138 / 842, delta=0.035)
            self.assertAlmostEqual(b_aii.anchorY, 290 / 842, delta=0.035)
            self.assertAlmostEqual(b_b.anchorY, 482 / 842, delta=0.035)
            # Highlight box for '49 N' is on the right half of 'W = mg = 5.0 x 9.8 = 49 N', not x=0!
            box_49 = b_b.creditHighlights[0].boxes[0]
            self.assertGreater(box_49.x, 0.25)
            self.assertAlmostEqual(box_49.y, 482 / 842, delta=0.03)

        # Also verify a pure raster-scanned sideways (270° rotated) PDF page (no embedded text layer, rotation=0)
        import io
        from PIL import Image, ImageDraw
        from gradeforge.spatial_layout import _load_script_font

        scan_im = Image.new("RGB", (900, 1260), (255, 255, 255))
        sdraw = ImageDraw.Draw(scan_im)
        sfont = _load_script_font(26, mono=False)
        sdraw.text((70, 120), "1 (a) Define acceleration. [1]", fill=(0, 0, 0), font=sfont)
        sdraw.text((90, 190), "Rate of change of velocity with time.", fill=(10, 10, 10), font=sfont)
        sdraw.text((70, 440), "(b) State the SI unit of acceleration. [1]", fill=(0, 0, 0), font=sfont)
        sdraw.text((90, 510), "Unit is m s^-2", fill=(10, 10, 10), font=sfont)
        sideways_scan = scan_im.rotate(270, expand=True)
        img_buf = io.BytesIO()
        sideways_scan.save(img_buf, format="PNG")

        scan_pdf = fitz.open()
        spage = scan_pdf.new_page(width=sideways_scan.width, height=sideways_scan.height)
        spage.insert_image(spage.rect, stream=img_buf.getvalue())
        scan_pdf_bytes = scan_pdf.tobytes()
        scan_pdf.close()

        scan_up = UploadedDocument(
            role="student_paper",
            file_name="scanned_sideways.pdf",
            content_type="application/pdf",
            data=scan_pdf_bytes,
        )
        scan_doc = extract_document(scan_up)
        self.assertIn("velocity", scan_doc.text.lower())
        scan_sp = extract_spatial_pages([scan_up])
        self.assertEqual(len(scan_sp), 1)
        self.assertLess(scan_sp[0]["width"], scan_sp[0]["height"], "Scanned sideways PDF was not restored upright")

    def test_two_page_booklet_spread_splitting_and_out_of_order_page_sorting(self) -> None:
        import io
        from PIL import Image, ImageDraw
        from gradeforge.extraction import UploadedDocument, extract_many
        from gradeforge.rubric import map_student_answers_by_question, parse_rubric
        from gradeforge.spatial_layout import _load_script_font, extract_spatial_pages
        from gradeforge.workflow import sync_student_docs_from_spatial_pages

        font = _load_script_font(24, mono=False)

        # Build a 2-page open booklet spread (1800 x 1260): Left = Page 6 (Q2a, Q2b), Right = Page 7 (Q2c(i), Q2c(ii))
        spread = Image.new("RGB", (1800, 1260), (255, 255, 255))
        sdraw = ImageDraw.Draw(spread)
        # Left booklet page (x = 70..810)
        sdraw.text((420, 42), "6", fill=(0, 0, 0), font=font)
        sdraw.text((70, 110), "2 A horse riding school uses a database to store bookings.", fill=(0, 0, 0), font=font)
        sdraw.text((70, 165), "(a) Define the term primary key.", fill=(0, 0, 0), font=font)
        sdraw.text((85, 220), "A unique identifier for each record in a table.", fill=(15, 15, 15), font=font)
        sdraw.text((760, 265), ".. [2]", fill=(0, 0, 0), font=font)
        sdraw.text((70, 360), "(b) Explain why referential integrity is important in a database.", fill=(0, 0, 0), font=font)
        sdraw.text((85, 420), "So data stays consistent and no orphan foreign keys exist.", fill=(15, 15, 15), font=font)
        sdraw.text((760, 475), ".. [3]", fill=(0, 0, 0), font=font)

        # Right booklet page (x = 970..1720)
        sdraw.text((1350, 42), "7", fill=(0, 0, 0), font=font)
        sdraw.text((970, 110), "(c) The database has table HORSE(HorseID, Name, HorseLevel).", fill=(0, 0, 0), font=font)
        sdraw.text((970, 170), "(i) State one validation check on HorseLevel.", fill=(0, 0, 0), font=font)
        sdraw.text((985, 225), "Lookup existence check against allowed levels.", fill=(15, 15, 15), font=font)
        sdraw.text((1660, 270), ".. [1]", fill=(0, 0, 0), font=font)
        sdraw.text((970, 370), "(ii) Write an SQL query to select all horse names.", fill=(0, 0, 0), font=font)
        sdraw.text((985, 425), "SELECT Name FROM HORSE;", fill=(15, 15, 15), font=font)

        # Rotate the 2-page spread 90° sideways (simulating a vertical phone photo of an open booklet)
        sideways_spread = spread.rotate(90, expand=True)
        b_spread = io.BytesIO()
        sideways_spread.save(b_spread, format="JPEG", quality=92)

        # Separate portrait photo for Page 2 (Q1a, Q1b) uploaded AFTER Page 6/7 (scrambled WeChat hash order!)
        p2 = Image.new("RGB", (900, 1260), (255, 255, 255))
        p2draw = ImageDraw.Draw(p2)
        p2draw.text((430, 42), "2", fill=(0, 0, 0), font=font)
        p2draw.text((70, 110), "1 A company uses a local area network.", fill=(0, 0, 0), font=font)
        p2draw.text((70, 165), "(a) Give two benefits of a LAN.", fill=(0, 0, 0), font=font)
        p2draw.text((85, 220), "1. Share files across computers", fill=(15, 15, 15), font=font)
        p2draw.text((85, 260), "2. Share peripheral printers", fill=(15, 15, 15), font=font)
        p2draw.text((70, 360), "(b) State the number of values in 8 bits.", fill=(0, 0, 0), font=font)
        p2draw.text((85, 420), "256 .. [1]", fill=(15, 15, 15), font=font)
        b_p2 = io.BytesIO()
        p2.save(b_p2, format="JPEG", quality=92)

        uploads = [
            UploadedDocument("student_paper", "4b656c_hash.jpg", "image/jpeg", b_spread.getvalue()),
            UploadedDocument("student_paper", "d2efdd_hash.jpg", "image/jpeg", b_p2.getvalue()),
        ]
        student_docs = extract_many(uploads)
        sp_pages = extract_spatial_pages(uploads)
        # 1 portrait photo + 1 split 2-page spread = 3 upright portrait spatial pages!
        self.assertEqual(len(sp_pages), 3)
        for pg in sp_pages:
            self.assertLess(pg["width"], pg["height"])
        # Auto-sorted so d2efdd_hash.jpg (Page 2, Q1) comes BEFORE 4b656c_hash.jpg (Page 6 & 7, Q2)!
        self.assertEqual(sp_pages[0]["fileName"], "d2efdd_hash.jpg")
        self.assertEqual(sp_pages[1]["fileName"], "4b656c_hash.jpg")
        self.assertEqual(sp_pages[2]["fileName"], "4b656c_hash.jpg")

        sync_student_docs_from_spatial_pages(student_docs, sp_pages)
        self.assertEqual(student_docs[0].fileName, "d2efdd_hash.jpg")

        ms = """Question | Answer | Marks
1(a) | 1 mark each to max 2: share files; share peripherals | 2
1(b) | 256 | 1
2(a) | 1 mark each to max 2: unique identifier for record | 2
2(b) | 1 mark each to max 3: data stays consistent; no orphan foreign keys | 3
2(c)(i) | lookup existence check | 1
2(c)(ii) | SELECT Name FROM HORSE | 2
"""
        rubric = parse_rubric(ms, 11.0)
        self.assertEqual([r.maxQuestionMarks for r in rubric], [2.0, 1.0, 2.0, 3.0, 1.0, 2.0])
        combined_text = "\n\n".join(d.text for d in student_docs)
        mapped = map_student_answers_by_question(combined_text, rubric)
        self.assertIn("shareperipheral", mapped["1(A)"][0].lower().replace(" ", ""))
        self.assertIn("256", mapped["1(B)"][0])
        self.assertIn("uniqueidentifier", mapped["2(A)"][0].lower().replace(" ", ""))
        self.assertIn("consistent", mapped["2(B)"][0].lower())
        self.assertIn("existence", mapped["2(C)(I)"][0].lower())
        self.assertIn("SELECT", mapped["2(C)(II)"][0].upper())

    def test_tabular_mark_scheme_truth_table_guard_and_ai_omitted_subpart_retry(self) -> None:
        import json
        from gradeforge.extraction import UploadedDocument, extract_document
        from gradeforge.generative_ai import grade_with_gpt_precision
        from gradeforge.rubric import grade_with_rules, parse_rubric
        from gradeforge.schemas import PrecisionOptions

        ms_text = """Question | Answer | Marks
2(a) | 1 mark each to max 4: Data dictionary; Logical schema | 4
2(b) | 1 mark each to max 3: Referential integrity keeps data consistent; prevents orphan records | 3
6(b) | 1 mark for first 4 rows; 1 mark for last 4 rows | 2
P | Q | R | Z
0 | 0 | 0 | 0
1 | 0 | 0 | 1
1 | 1 | 1 | 1
"""
        rubric = parse_rubric(ms_text, 9.0)
        self.assertEqual([r.questionNumber for r in rubric], ["2(A)", "2(B)", "6(B)"])
        self.assertEqual([r.maxQuestionMarks for r in rubric], [4.0, 3.0, 2.0])

        script_doc = extract_document(
            UploadedDocument(
                "student_paper",
                "script.txt",
                "text/plain",
                (
                    "2(a) Data dictionary stores metadata and Logical schema models the database.\n"
                    "2(b) Referential integrity keeps data consistent and prevents orphan records.\n"
                    "6(b) 0 0 0 0 / 1 0 0 1 / 1 1 1 1\n"
                ).encode("utf-8"),
            )
        )
        ms_doc = extract_document(UploadedDocument("mark_scheme", "ms.txt", "text/plain", ms_text.encode("utf-8")))

        calls: list[str] = []

        def fake_caller(prompt: str, system_prompt: str = "", **kwargs: object) -> tuple[str, dict]:
            calls.append(prompt)
            if len(calls) == 1:
                # Simulate Gemini dropping 2(B) in Pass 1 Call 1!
                return (
                    json.dumps(
                        {
                            "breakdown": [
                                {
                                    "questionNumber": "2(A)",
                                    "marks": 2.0,
                                    "confidence": 0.92,
                                    "pointLedger": [
                                        {
                                            "pointId": "P1",
                                            "markCode": "B1",
                                            "requirement": "Data dictionary",
                                            "status": "awarded",
                                            "awardedMarks": 2.0,
                                            "maxMarks": 4.0,
                                            "verbatimQuote": "Data dictionary stores metadata",
                                            "rationale": "Valid",
                                        }
                                    ],
                                    "reasoning": "Awarded 2 marks.",
                                    "evidence": ["Data dictionary stores metadata"],
                                    "missingPoints": [],
                                    "studentComment": "Good.",
                                },
                                {
                                    "questionNumber": "6(B)",
                                    "marks": 2.0,
                                    "confidence": 0.92,
                                    "pointLedger": [
                                        {
                                            "pointId": "P1",
                                            "markCode": "B1",
                                            "requirement": "Truth table rows",
                                            "status": "awarded",
                                            "awardedMarks": 2.0,
                                            "maxMarks": 2.0,
                                            "verbatimQuote": "1 0 0 1",
                                            "rationale": "Correct",
                                        }
                                    ],
                                    "reasoning": "Correct truth table.",
                                    "evidence": ["1 0 0 1"],
                                    "missingPoints": [],
                                    "studentComment": "Correct.",
                                },
                            ],
                            "overallFeedback": "Batch 1",
                        }
                    ),
                    {"provider": "gemini", "model": "gemini-3.5-flash-lite", "usage": {"inputTokens": 200, "outputTokens": 120}},
                )
            # Call 2: automatic retry specifically for omitted 2(B)!
            return (
                json.dumps(
                    {
                        "breakdown": [
                            {
                                "questionNumber": "2(B)",
                                "marks": 3.0,
                                "confidence": 0.95,
                                "pointLedger": [
                                    {
                                        "pointId": "P1",
                                        "markCode": "B1",
                                        "requirement": "Referential integrity keeps data consistent",
                                        "status": "awarded",
                                        "awardedMarks": 3.0,
                                        "maxMarks": 3.0,
                                        "verbatimQuote": "keeps data consistent and prevents orphan records",
                                        "rationale": "Full marks",
                                    }
                                ],
                                "reasoning": "Full marks on 2(B).",
                                "evidence": ["keeps data consistent and prevents orphan records"],
                                "missingPoints": [],
                                "studentComment": "Well explained.",
                            }
                        ],
                        "overallFeedback": "Retry 2B",
                    }
                ),
                {"provider": "gemini", "model": "gemini-3.5-flash-lite", "usage": {"inputTokens": 120, "outputTokens": 80}},
            )

        verifier = grade_with_rules(
            student_documents=[script_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=9.0,
        )
        res = grade_with_gpt_precision(
            student_documents=[script_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=9.0,
            expected_total_score=None,
            subject="Computer Science",
            heuristics=[],
            provider={"provider": "gemini", "model": "gemini-3.5-flash-lite", "apiKey": "test-key"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(enableDoublePassModeration=False),
            verifier_result=verifier,
            base_warnings=[],
            api_caller=fake_caller,
        )
        self.assertGreaterEqual(len(calls), 2, "Expected automatic AI retry for omitted Q2(B)")
        by_q = {b.questionNumber: b for b in res.breakdown}
        self.assertEqual(by_q["2(B)"].marks, 3.0)
        self.assertNotIn("deterministic rubric fallback", by_q["2(B)"].reasoning.lower())

    def test_anti_implication_anti_double_counting_and_symbol_bullet_accuracy(self) -> None:
        from gradeforge.precision import (
            decompose_rubric_item,
            finalize_question_breakdown_item,
            infer_effective_mark_granularity,
        )
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import PrecisionOptions

        ms_text = """PMT
PUBLISHED
Marks awarded are always whole marks (not half marks, or other fractions).
Question | Answer | Marks
1(c) | 1 mark each to max 2 \uf0b7 Each computer directly connected only to the server \uf0b7 all components correctly labelled (1 Server and 4 Computers) | 2
1(e) | 1 mark each \uf0b7 The server performs minimal / some processing for the client \uf0b7 The clients also do most of their own processing // work independently (of the server) | 2
6(b) | 1 mark for first 4 rows 1 mark for last 4 rows | 2
P | Q | R | Working space | Z
0 | 0 | 0 | 0
1 | 1 | 1 | 1
"""
        raw_rubric = parse_rubric(ms_text, 6.0)
        rubric = [decompose_rubric_item(r, question_stem="Describe what is meant by a thick-client model.") for r in raw_rubric]
        by_q = {r.questionNumber: r for r in rubric}

        # 1. Whole-mark granularity inferred automatically from 'Marks awarded are always whole marks'
        eff_gran = infer_effective_mark_granularity(PrecisionOptions(), ms_text, rubric)
        self.assertEqual(eff_gran, 1.0)
        prec = PrecisionOptions(markGranularity=eff_gran)

        # 2. Symbol-font bullets (\uf0b7) decompose 1(E) into 2 distinct 1m points, and 6(B) into 2 clean 1m points (not 12 binary rows!)
        self.assertEqual(len(by_q["1(E)"].atomicPoints), 2)
        self.assertEqual(by_q["1(C)"].maxSelectablePoints, 2)
        self.assertEqual(len(by_q["6(B)"].atomicPoints), 2)

        # 3. Exact user screenshot case on Q1(E): student ONLY describes client execution, never mentions server.
        # Even if the LLM attempts to award 2/2 by 'implication' and quotes the same sentence twice, post-validation revokes P2 -> 1/2!
        student_q1e = "A thick client is a client where the program is runned on the user's device."
        ctx_1e = {
            "rubricItem": by_q["1(E)"],
            "questionNumber": "1(E)",
            "studentAnswerEvidence": student_q1e,
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        overgenerous_llm_row = {
            "questionNumber": "1(E)",
            "marks": 2.0,
            "confidence": 0.81,
            "pointLedger": [
                {
                    "pointId": "P2",
                    "markCode": "B1",
                    "requirement": "Clients do most of their own processing // work independently (of the server)",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "where the program is runned on the user's device",
                    "rationale": "Student correctly notes that programs run locally on the user's device.",
                },
                {
                    "pointId": "P1",
                    "markCode": "B1",
                    "requirement": "The server performs minimal / some processing for the client",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "A thick client is where the program is runned on the user's device",
                    "rationale": "Implies independent client-side execution characteristic of thick clients.",
                },
            ],
            "reasoning": "Accurate description.",
        }
        fixed_1e, warnings_1e = finalize_question_breakdown_item(
            raw_row=overgenerous_llm_row,
            context=ctx_1e,
            full_student_text=student_q1e,
            precision=prec,
        )
        self.assertEqual(fixed_1e.marks, 1.0, f"Expected 1/2 on Q1(E) when server is unmentioned, got {fixed_1e.marks}")
        p1_ledger = next(p for p in fixed_1e.pointLedger if p.pointId == "P1")
        self.assertEqual(p1_ledger.awardedMarks, 0.0)
        self.assertEqual(p1_ledger.status, "not_awarded")
        self.assertTrue(any("revoked" in w.lower() for w in warnings_1e))

        # 4. Also verify mandatory 'server' entity check even WITHOUT the word 'Implies' in rationale (e.g. Q1(C) Switch vs Server)
        student_q1c = "Computer - Switch - Computer"
        ctx_1c = {
            "rubricItem": by_q["1(C)"],
            "questionNumber": "1(C)",
            "studentAnswerEvidence": student_q1c,
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        wrong_component_row = {
            "questionNumber": "1(C)",
            "marks": 1.0,
            "confidence": 0.80,
            "pointLedger": [
                {
                    "pointId": "P1",
                    "markCode": "B1",
                    "requirement": by_q["1(C)"].atomicPoints[0].requirement,
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "Computer - Switch - Computer",
                    "rationale": "Connected to central switch.",
                }
            ],
        }
        fixed_1c, _ = finalize_question_breakdown_item(
            raw_row=wrong_component_row,
            context=ctx_1c,
            full_student_text=student_q1c,
            precision=prec,
        )
        self.assertEqual(fixed_1c.marks, 0.0, "Switch must not earn the 'connected only to the server' mark")

    def test_printed_questions_above_answers_not_mistaken_for_student_answers(self) -> None:
        from gradeforge.precision import (
            build_precision_question_contexts,
            decompose_rubric_item,
            finalize_question_breakdown_item,
        )
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import PrecisionOptions

        # Mark scheme with Edexcel 'Way 2' duplicate sub-part + Cambridge SQL & Logic questions
        ms_text = """Question | Answer | Marks
1(a) | Integrating factor p(x) = cos^3 x derived via exp(-3 int tan x dx) | 2
2(c)(iii) | 1 mark each: SUM should be COUNT; StudentID needs table prefix | 4
4(b) | M1: substitute u = x^2 ; A1: x = 3 | 4
4(b) | Way 2: M1: factorise directly ; A1: x = 3 | 4
6(a) | 1 mark for correct XOR and AND gates ; 1 mark for correct NOT and NOR gates | 2
"""
        raw_rubric = parse_rubric(ms_text, 12.0)
        # Verify duplicate '4(b) Way 2' merged into a single '4(B)' item!
        self.assertEqual([r.questionNumber for r in raw_rubric], ["1(A)", "2(C)(III)", "4(B)", "6(A)"])
        self.assertEqual(raw_rubric[2].maxQuestionMarks, 4.0)
        rubric = [decompose_rubric_item(r) for r in raw_rubric]

        # Student script where:
        # - 1(a) has ONLY the printed 'Show that ... p(x) = cos^3 x (2)' prompt above a blank space!
        # - 2(c)(iii) has 7 lines of printed setup + buggy SQL ABOVE 'Identify and correct each error.', and 2 student lines BELOW!
        # - 4(b) has printed 'Determine the positive root.' above student working 'u = x^2 => x = 3'
        # - 6(a) has ONLY printed 'Draw the logic circuit for this logic expression:\nZ = (R XOR S) AND (NOT T NOR P)' above a blank box!
        student_script = """1
(a) Show that an integrating factor for this differential equation is given by
p(x) = cos^3 x
(2)

2 (c) (iii) The following SQL script should return the number of riders:
SELECT SUM(STUDENT.RiderLevel) AS NumberOfRiders
FROM STUDENT, LESSON
WHERE StudentID = StudentID
AND STUDENT.RiderLevel = Beginner;
There are four errors in the script.
Identify and correct each error.
1. SUM need to be changed to Count
2. The two StudentIDs need table names

4 (b) Determine the positive root of the equation.
(4)
Let u = x^2 so x = 3

6 (a) Draw the logic circuit for this logic expression:
Z = (R XOR S) AND (NOT T NOR P)
"""
        ctxs = build_precision_question_contexts(
            rubric=rubric,
            student_text=student_script,
            marker_specs_text="",
            manual_context="",
            subject="Mathematics & CS",
            memory_rows=[],
        )
        ctx_map = {c["questionNumber"]: c for c in ctxs}

        # 1(A) & 6(A) have NO student answer written below the printed question -> studentAnswerEvidence MUST be empty!
        self.assertEqual(ctx_map["1(A)"]["studentAnswerEvidence"], "")
        self.assertIn("cos^3 x", ctx_map["1(A)"]["detectedQuestionStem"])
        self.assertEqual(ctx_map["6(A)"]["studentAnswerEvidence"], "")
        self.assertIn("R XOR S", ctx_map["6(A)"]["detectedQuestionStem"])

        # 2(C)(III) strips all 7 printed SQL setup lines above 'Identify and correct each error.' and keeps ONLY student lines below!
        ev_2ciii = ctx_map["2(C)(III)"]["studentAnswerEvidence"]
        self.assertNotIn("NumberOfRiders", ev_2ciii)
        self.assertIn("SUM need to be changed to Count", ev_2ciii)

        # Even if an LLM quotes a phrase from the printed SQL question stem above the answer, deterministic guard revokes it!
        bogus_stem_quote_row = {
            "questionNumber": "2(C)(III)",
            "marks": 2.0,
            "confidence": 0.85,
            "pointLedger": [
                {
                    "pointId": "P1",
                    "markCode": "B1",
                    "requirement": "SUM should be COUNT",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "SUM need to be changed to Count",
                    "rationale": "Valid correction.",
                },
                {
                    "pointId": "P2",
                    "markCode": "B1",
                    "requirement": "Beginner needs quotes",
                    "status": "awarded",
                    "awardedMarks": 1.0,
                    "maxMarks": 1.0,
                    "verbatimQuote": "AND STUDENT.RiderLevel = Beginner",
                    "rationale": "Quoted from script.",
                },
            ],
        }
        fixed_row, w_list = finalize_question_breakdown_item(
            raw_row=bogus_stem_quote_row,
            context=ctx_map["2(C)(III)"],
            full_student_text=ev_2ciii,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(fixed_row.marks, 1.0, "Printed-question stem quote must be revoked!")
        self.assertTrue(any("printed question prompt" in w.lower() for w in w_list))

    def test_edexcel_math_mark_scheme_parsing_and_dm1_a1ft_guards(self) -> None:
        from gradeforge.precision import (
            decompose_rubric_item,
            enrich_rubric_for_precision,
            finalize_question_breakdown_item,
        )
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import PrecisionOptions

        edexcel_ms = """
--- PDF PAGE 4 TEXT ---
General Instructions for Marking
To earn the M mark, the equation
(i) should have the correct number of terms
(ii) each term needs to be dimensionally correct
--- PDF PAGE 7 TEXT ---
Question | Scheme | Marks
1(a) | dy/dx - 3y tan x = sec^2 x
IF = exp(int -3 tan x dx) = ... | M1
= exp(3 ln cos x) = cos^3 x * | A1*
(2)
Alt (a) | d/dx(y cos^3 x) = cos^3 x dy/dx - 3y sin x cos^2 x | M1
= cos^3 x(dy/dx - 3y tan x) hence IF | A1*
(2)
(b) | y cos^3 x = int sec^2 x cos^3 x dx | M1
y cos^3 x = sin x + c | A1
4 cos^3(pi/4) = sin(pi/4) + c => c = sqrt(2)/2 => y = (sin x + sqrt(2)/2)/cos^3 x | M1 A1
(4)
(6 marks)
Notes:
(a) M1: Attempts integrating factor directly.
(b) M1: Multiplies through by IF and integrates.
Question | Scheme | Marks
2(a) | 2x/(x^2+1) = 1/(x+4) => 2x(x+4) = x^2 + 1 | M1
x^2 + 8x - 1 = 0 => x = (-8 +- sqrt(68))/2 | dM1
x = -4 +- sqrt(17) | A1
(3)
3(b) | (y) = 1/2 + 3(x-2) + (9/8)/2 (x-2)^2 + (435/64)/3! (x-2)^3 | M1
y = 1/2 + 3(x-2) + 9/16 (x-2)^2 + 145/128 (x-2)^3 | A1
(2)
(8 marks)
Notes:
(b) A1: Must be y = ... so f(x) = ... is A0
Question | Scheme | Marks
7(a)(i)+(ii) | cos 5theta + i sin 5theta = (cos theta + i sin theta)^5 | M1
= c^5 + 5c^4 s i - 10c^3 s^2 - 10c^2 s^3 i + 5c s^4 + s^5 i | M1
sin 5theta = 5 cos^4 theta sin theta - 10 cos^2 theta sin^3 theta + sin^5 theta * | A1*
cos 5theta = cos^5 theta - 10 cos^3 theta sin^2 theta + 5 cos theta sin^4 theta | A1
(4)
"""
        parsed = enrich_rubric_for_precision(parse_rubric(edexcel_ms, 15.0))
        self.assertEqual([r.questionNumber for r in parsed], ["1(A)", "1(B)", "2(A)", "3(B)", "7(A)"])
        self.assertEqual([r.maxQuestionMarks for r in parsed], [2.0, 4.0, 3.0, 2.0, 4.0])
        self.assertEqual([len(r.atomicPoints) for r in parsed], [2, 4, 3, 2, 4])
        self.assertIn("Must be y = ... so f(x) = ... is A0", parsed[3].criteria)

        # Verify dM1 dependency guard: if M1=0, dependent dM1 and A1 must both be withheld!
        item_2a = decompose_rubric_item(parsed[2])
        ctx_2a = {
            "rubricItem": item_2a,
            "questionNumber": "2(A)",
            "studentAnswerEvidence": "x = -4 +- sqrt(17)",
            "detectedQuestionStem": "",
        }
        bad_dm_row = {
            "questionNumber": "2(A)",
            "marks": 2.0,
            "confidence": 0.85,
            "pointLedger": [
                {"pointId": "M1", "markCode": "M1", "requirement": "Set equal", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": ""},
                {"pointId": "DM1", "markCode": "DM1", "requirement": "Solve quadratic", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "x = -4 +- sqrt(17)"},
                {"pointId": "A1", "markCode": "A1", "requirement": "Exact roots", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "x = -4 +- sqrt(17)"},
            ],
        }
        fixed_2a, warns_2a = finalize_question_breakdown_item(
            raw_row=bad_dm_row,
            context=ctx_2a,
            full_student_text="x = -4 +- sqrt(17)",
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(fixed_2a.marks, 0.0)
        self.assertTrue(any("dependent method mark" in w.lower() for w in warns_2a))

    def test_multimodal_handwriting_math_ocr_two_column_boxes_and_bare_stub_zero(self) -> None:
        from PIL import Image
        import io
        from gradeforge.generative_ai import grade_with_gpt_precision
        from gradeforge.precision import enrich_rubric_for_precision
        from gradeforge.rubric import grade_with_rules, parse_rubric
        from gradeforge.schemas import ExtractedDocument, PrecisionOptions
        from gradeforge.spatial_layout import align_breakdown_to_spatial_pages
        from gradeforge.workflow import build_multimodal_pages_meta, sync_handwriting_segments_to_spatial_pages

        scheme_txt = """
Question | Scheme | Marks
4(a) | (r+4)/(r(r+1)(r+2)) = A/r + B/(r+1) + C/(r+2) | B1
r+4 = A(r+1)(r+2) + Br(r+2) + Cr(r+1) => A=2, B=-3, C=1 | M1 A1 A1
(4)
(b) | S_n = sum (2/r - 3/(r+1) + 1/(r+2)) = 3/2 - 2/(n+1) + 1/(n+2) | M1 A1 A1
= n(3n+7)/(2(n+1)(n+2)) | M1 A1
(5)
8(c) | Determine image region R in w-plane: pi/3 < arg w < 5pi/6 | M1 M1 A1 M1 A1*
(5)
"""
        rubric = enrich_rubric_for_precision(parse_rubric(scheme_txt, 14.0))
        ms_doc = ExtractedDocument(role="mark_scheme", fileName="ms.txt", text=scheme_txt, wordCount=60)
        # Simulated noisy embedded PDF OCR text where 4(a) & 4(b) were printed at top and student wrote 2 columns below
        noisy_student_txt = (
            "--- PDF PAGE 12 TEXT ---\n"
            "4. (a) Express (r+4)/(r(r+1)(r+2)) in partial fractions. (4)\n"
            "(b) Hence show that sum = n(3n+7)/(2(n+1)(n+2)) (5)\n"
            "2A = 4 @舞と S_n = 3/2\n"
            "--- PDF PAGE 29 TEXT ---\n"
            "Question 8 continued\nCcr \"\n"
        )
        st_doc = ExtractedDocument(role="student_paper", fileName="script.pdf", text=noisy_student_txt, wordCount=30)

        img_buf = io.BytesIO()
        Image.new("RGB", (900, 1260), (250, 250, 248)).save(img_buf, format="PNG")
        png_bytes = img_buf.getvalue()

        spatial_pages = [
            {
                "pageNumber": 1,
                "sourcePage": 1,
                "fileName": "script.pdf",
                "width": 900,
                "height": 1260,
                "imageUrl": "/api/page-assets/s1/page_1.jpg",
                "pngBytes": png_bytes,
                "isCoverPage": True,
                "isBlankContinuation": False,
                "hasHandwritingOverlay": False,
                "lines": [],
            },
            {
                "pageNumber": 12,
                "sourcePage": 12,
                "fileName": "script.pdf",
                "width": 900,
                "height": 1260,
                "imageUrl": "/api/page-assets/s1/page_12.jpg",
                "pngBytes": png_bytes,
                "isCoverPage": False,
                "isBlankContinuation": False,
                "hasHandwritingOverlay": True,
                "explicitMainQuestion": 4,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.26,
                "lines": [
                    {"page": 12, "text": "4. (a) Express in partial fractions. (4)", "x": 0.08, "y": 0.10, "w": 0.80, "h": 0.03, "pageTopPrintedCutoffY": 0.26, "words": []},
                    {"page": 12, "text": "(b) Hence show that sum = ... (5)", "x": 0.08, "y": 0.18, "w": 0.80, "h": 0.05, "pageTopPrintedCutoffY": 0.26, "words": []},
                ],
            },
            {
                "pageNumber": 13,
                "sourcePage": 13,
                "fileName": "script.pdf",
                "width": 900,
                "height": 1260,
                "imageUrl": "/api/page-assets/s1/page_13.jpg",
                "pngBytes": png_bytes,
                "isCoverPage": False,
                "isBlankContinuation": True,
                "hasHandwritingOverlay": False,
                "continuedQuestion": 4,
                "topPrintedCutoffY": 0.082,
                "lines": [],
            },
            {
                "pageNumber": 28,
                "sourcePage": 28,
                "fileName": "script.pdf",
                "width": 900,
                "height": 1260,
                "imageUrl": "/api/page-assets/s1/page_28.jpg",
                "pngBytes": png_bytes,
                "isCoverPage": False,
                "isBlankContinuation": False,
                "hasHandwritingOverlay": True,
                "explicitMainQuestion": 8,
                "continuedQuestion": None,
                "topPrintedCutoffY": 0.50,
                "lines": [
                    {"page": 28, "text": "8. (c) Determine the image region R. (5)", "x": 0.08, "y": 0.42, "w": 0.80, "h": 0.04, "pageTopPrintedCutoffY": 0.50, "words": []},
                ],
            },
        ]

        pages_meta = build_multimodal_pages_meta(spatial_pages)
        # Cover page (1) and blank continuation (13) must be filtered out, leaving only active pages [12, 28]!
        self.assertEqual([m["pageNumber"] for m in pages_meta], [12, 28])

        def _fake_multimodal_api(prompt: str, **kwargs):
            if "forensic STEM & Mathematics Exam Script Transcriber" in prompt:
                return (
                    json.dumps(
                        {
                            "segments": [
                                {
                                    "page": 12,
                                    "questionNumber": "4(a)",
                                    "column": "left",
                                    "isBlank": False,
                                    "box_2d": [290, 50, 840, 480],
                                    "transcription": "(r+4)/(r(r+1)(r+2)) = A/r + B/(r+1) + C/(r+2)\nA=2, B=-3, C=1\n= 2/r - 3/(r+1) + 1/(r+2)",
                                },
                                {
                                    "page": 12,
                                    "questionNumber": "4(b)",
                                    "column": "right",
                                    "isBlank": False,
                                    "box_2d": [290, 515, 890, 950],
                                    "transcription": "S_n = 3/2 - 2/(n+1) + 1/(n+2)\n= (3n^2 + 7n)/(2(n+1)(n+2))\n= n(3n+7)/(2(n+1)(n+2))",
                                },
                                {
                                    "page": 28,
                                    "questionNumber": "8(c)",
                                    "column": "full",
                                    "isBlank": False,
                                    "box_2d": [540, 60, 580, 140],
                                    "transcription": "(c):",
                                },
                            ]
                        }
                    ),
                    {"provider": "gemini", "model": "gemini-3.5-flash-lite", "usage": {"inputTokens": 400, "outputTokens": 120}},
                )
            # Grading call for Q4(A), Q4(B), Q8(C)
            return (
                json.dumps(
                    {
                        "breakdown": [
                            {
                                "questionNumber": "4(A)",
                                "marks": 4.0,
                                "confidence": 0.96,
                                "pointLedger": [
                                    {"pointId": "B1", "markCode": "B1", "requirement": "PF form", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "A/r + B/(r+1) + C/(r+2)"},
                                    {"pointId": "M1", "markCode": "M1", "requirement": "Method", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "A=2, B=-3, C=1"},
                                    {"pointId": "P3", "markCode": "A1", "requirement": "Two coeffs", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "A=2, B=-3, C=1"},
                                    {"pointId": "P4", "markCode": "A1", "requirement": "Full PF", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "2/r - 3/(r+1) + 1/(r+2)"},
                                ],
                                "reasoning": "Full marks for 4(a) partial fractions.",
                            },
                            {
                                "questionNumber": "4(B)",
                                "marks": 5.0,
                                "confidence": 0.96,
                                "pointLedger": [
                                    {"pointId": "M1", "markCode": "M1", "requirement": "Differences", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "S_n = 3/2 - 2/(n+1) + 1/(n+2)"},
                                    {"pointId": "P2", "markCode": "A1", "requirement": "Cancel", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3/2 - 2/(n+1) + 1/(n+2)"},
                                    {"pointId": "P3", "markCode": "A1", "requirement": "Remaining", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "3/2 - 2/(n+1) + 1/(n+2)"},
                                    {"pointId": "P4", "markCode": "M1", "requirement": "Common denom", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "(3n^2 + 7n)/(2(n+1)(n+2))"},
                                    {"pointId": "P5", "markCode": "A1", "requirement": "Final", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "n(3n+7)/(2(n+1)(n+2))"},
                                ],
                                "reasoning": "Full marks for 4(b) telescoping sum.",
                            },
                            {
                                "questionNumber": "8(C)",
                                "marks": 2.0,
                                "confidence": 0.50,
                                "pointLedger": [
                                    {"pointId": "M1", "markCode": "M1", "requirement": "Arg", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "(c):"},
                                ],
                                "reasoning": "Stub label.",
                            },
                        ],
                        "overallFeedback": "Solid partial fractions.",
                    }
                ),
                {"provider": "gemini", "model": "gemini-3.5-flash-lite", "usage": {"inputTokens": 500, "outputTokens": 200}},
            )

        verifier = grade_with_rules(
            student_documents=[st_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=14.0,
        )
        res = grade_with_gpt_precision(
            student_documents=[st_doc],
            mark_scheme_document=ms_doc,
            student_page_images=[m["pngBytes"] for m in pages_meta],
            student_pages_meta=pages_meta,
            precomputed_rubric=rubric,
            max_marks=14.0,
            expected_total_score=None,
            subject="Further Mathematics",
            heuristics=[],
            provider={"provider": "gemini", "model": "gemini-3.5-flash-lite", "wireApi": "chat_completions"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(
                enableDoublePassModeration=False,
                markGranularity=1.0,
                onDeviceOnlyOcr=False,
                sendImagesToCloudAi=True,
            ),
            verifier_result=verifier,
            base_warnings=[],
            api_caller=_fake_multimodal_api,
        )
        sync_handwriting_segments_to_spatial_pages(pages_meta, spatial_pages)
        align_breakdown_to_spatial_pages(res, spatial_pages, exam_board="edexcel_aqa", subject="Further Mathematics")

        by_q = {b.questionNumber: b for b in res.breakdown}
        self.assertEqual(by_q["4(A)"].marks, 4.0)
        self.assertEqual(by_q["4(B)"].marks, 5.0)
        # Bare '(c):' stub MUST be treated as blank and clamped to 0.0!
        self.assertEqual(by_q["8(C)"].marks, 0.0)
        self.assertEqual(by_q["8(C)"].answerSegments, [], "Blank 8(C) must NOT highlight printed prompt above!")

        # Verify 2-column side-by-side spatial bounding boxes on Page 12!
        seg_4a = by_q["4(A)"].answerSegments[0]
        seg_4b = by_q["4(B)"].answerSegments[0]
        self.assertEqual(seg_4a.page, 12)
        self.assertEqual(seg_4b.page, 12)
        self.assertGreater(seg_4a.y, 0.26, "4(A) box must sit below printed question header!")
        self.assertLessEqual(seg_4a.x + seg_4a.w, 0.52, "4(A) must stay inside the LEFT column!")
        self.assertGreaterEqual(seg_4b.x, 0.49, "4(B) must stay inside the RIGHT column!")

    def test_level_of_response_humanities_economics_essays_and_ao_rubrics(self) -> None:
        from gradeforge.precision import enrich_rubric_for_precision, finalize_question_breakdown_item
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import PrecisionOptions

        essay_ms = """
Question 1: Assess the extent to which higher interest rates can reduce inflation.
Level 1 (1-3 marks): Basic definitions of interest rates or inflation (AO1).
Level 2 (4-6 marks): Application to the case data with partial explanation.
Level 3 (7-9 marks): Clear analytical chains of reasoning for both sides.
Level 4 (10-12 marks): Sustained evaluation with two-sided analysis and justified conclusion.
AO1: 2 marks
AO2: 2 marks
AO3: 4 marks
AO4: 4 marks

Question 2: To what extent was the Treaty of Versailles fair?
Band 1 (1-3 marks): General assertions with limited factual support.
Band 2 (4-7 marks): Explains reasons with historical examples.
Band 3 (8-10 marks): Balanced analytical judgement supported by precise evidence.
"""
        parsed = enrich_rubric_for_precision(parse_rubric(essay_ms, 22.0))
        self.assertEqual([r.questionNumber for r in parsed], ["1", "2"])
        self.assertEqual([r.maxQuestionMarks for r in parsed], [12.0, 10.0])

        # Q1 decomposes into explicit AO1..AO4 components summing to 12 marks (not 4 additive Level bands!)
        self.assertEqual([p.pointId for p in parsed[0].atomicPoints], ["AO1", "AO2", "AO3", "AO4"])
        self.assertEqual([p.maxMarks for p in parsed[0].atomicPoints], [2.0, 2.0, 4.0, 4.0])
        self.assertIn("Level-of-Response", parsed[0].selectionRule)

        # Q2 has no AO split -> single holistic LOR point (maxMarks=10.0) so Levels are never summed additively
        self.assertEqual(len(parsed[1].atomicPoints), 1)
        self.assertEqual(parsed[1].atomicPoints[0].pointId, "LOR")
        self.assertEqual(parsed[1].atomicPoints[0].maxMarks, 10.0)

        # Verify a single analytical sentence citing case data can earn both AO2 and AO3 without double-count revocation!
        student_essay = (
            "Inflation is a sustained rise in the general price level. "
            "Raising interest rates from 2% to 5% increases mortgage borrowing costs, reducing household consumption and shifting AD left. "
            "However, if inflation is cost-push due to imported oil prices, monetary tightening may cause recession with limited disinflation."
        )
        ctx_q1 = {
            "rubricItem": parsed[0],
            "questionNumber": "1",
            "studentAnswerEvidence": student_essay,
            "detectedQuestionStem": "",
        }
        shared_quote = "Raising interest rates from 2% to 5% increases mortgage borrowing costs, reducing household consumption"
        raw_lor_row = {
            "questionNumber": "1",
            "marks": 11.0,
            "confidence": 0.91,
            "pointLedger": [
                {"pointId": "AO1", "markCode": "AO1", "requirement": "AO1", "status": "awarded", "awardedMarks": 2.0, "maxMarks": 2.0, "verbatimQuote": "Inflation is a sustained rise in the general price level"},
                {"pointId": "AO2", "markCode": "AO2", "requirement": "AO2", "status": "awarded", "awardedMarks": 2.0, "maxMarks": 2.0, "verbatimQuote": shared_quote},
                {"pointId": "AO3", "markCode": "AO3", "requirement": "AO3", "status": "awarded", "awardedMarks": 4.0, "maxMarks": 4.0, "verbatimQuote": shared_quote},
                {"pointId": "AO4", "markCode": "AO4", "requirement": "AO4", "status": "partial", "awardedMarks": 3.0, "maxMarks": 4.0, "verbatimQuote": "if inflation is cost-push due to imported oil prices, monetary tightening may cause recession"},
            ],
        }
        final_q1, warns_q1 = finalize_question_breakdown_item(
            raw_row=raw_lor_row,
            context=ctx_q1,
            full_student_text=student_essay,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(final_q1.marks, 11.0)
        self.assertEqual(warns_q1, [])

    def test_inline_mcq_keys_and_single_letter_unit_disambiguation(self) -> None:
        from gradeforge.math_units import evaluate_numeric_and_unit_signals
        from gradeforge.precision import enrich_rubric_for_precision
        from gradeforge.rubric import parse_rubric

        mcq_and_sci_ms = """
1. A   2. C   3. D   4. B
5: Current = 2.5 A ; Enthalpy change = -57.3 kJ mol^-1 ; Concentration = 0.20 mol dm^-3 ; Cell diameter = 15 µm [4 marks]
"""
        parsed = enrich_rubric_for_precision(parse_rubric(mcq_and_sci_ms, 8.0))
        self.assertEqual([r.questionNumber for r in parsed], ["1", "2", "3", "4", "5"])
        self.assertEqual([r.maxQuestionMarks for r in parsed], [1.0, 1.0, 1.0, 1.0, 4.0])

        # MCQ items 'Correct option A' and 'Correct option C' must NEVER mis-extract 'A' or 'C' as Amperes/Coulombs!
        for mcq_item in parsed[:4]:
            self.assertEqual(mcq_item.requiredUnits, [])

        # Question 5 must extract all real Physics/Chemistry/Biology units because '2.5 A' has a numeric prefix!
        self.assertIn("A", parsed[4].requiredUnits)
        self.assertIn("kJ mol^-1", parsed[4].requiredUnits)
        self.assertIn("mol dm^-3", parsed[4].requiredUnits)
        self.assertIn("µm", parsed[4].requiredUnits)

        # Verify dimensional equivalence across Chemistry & Physics units (2500 mA == 2.5 A, 0.20 mol/L == 0.20 mol dm^-3)
        sig = evaluate_numeric_and_unit_signals(
            parsed[4].criteria,
            "I = 2500 mA, delta H = -57.3 kJ/mol, c = 0.20 mol/L, d = 0.015 mm",
            required_units=parsed[4].requiredUnits,
            required_numbers=parsed[4].requiredNumbers,
        )
        self.assertEqual(sig["missingRequiredUnits"], [])
        self.assertGreaterEqual(len(sig["dimensionallyEquivalentMatches"]), 2)

    def test_cross_subject_handwriting_diagrams_matching_and_essay_spatial_blocks(self) -> None:
        from gradeforge.handwriting_ocr import should_run_multimodal_handwriting_ocr
        from gradeforge.precision import enrich_rubric_for_precision, finalize_question_breakdown_item
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import PrecisionOptions
        from gradeforge.spatial_layout import _build_answer_segments

        bio_cs_ms = """
1(a): Draw lines to match each assembler action to its pass: generates object code -> second ; adds labels to symbol table -> first [2 marks]
1(b): Mitosis produces genetically identical diploid cells [1] ; Meiosis produces genetically diverse haploid gametes [1] [2 marks]
"""
        rubric = enrich_rubric_for_precision(parse_rubric(bio_cs_ms, 4.0))
        fake_pages_meta = [{"pageNumber": 1, "hasHandwritingOverlay": True, "isCoverPage": False, "isBlankContinuation": False}]

        # Multimodal Vision OCR activates even on non-math Biology/CS/Humanities handwritten pages when mapped_count is 100%!
        self.assertTrue(
            should_run_multimodal_handwriting_ocr(
                pages_meta=fake_pages_meta,
                rubric=rubric,
                raw_student_text="1(a) Action Pass 1(b) Mitosis...",
                scheme_text=bio_cs_ms,
                mapped_count=2,
                is_text_only_provider=False,
            )
        )

        # Biology contrasting guard: student ONLY describes mitosis -> over-generous LLM award for 'meiosis' point is revoked!
        bio_ans = "Mitosis produces two genetically identical diploid daughter cells for growth."
        ctx_bio = {
            "rubricItem": rubric[1],
            "questionNumber": "1(B)",
            "studentAnswerEvidence": bio_ans,
            "detectedQuestionStem": "",
            "hasMultimodalPageImage": True,
        }
        over_generous_bio = {
            "questionNumber": "1(B)",
            "marks": 2.0,
            "confidence": 0.88,
            "pointLedger": [
                {"pointId": "P1", "markCode": "B1", "requirement": rubric[1].atomicPoints[0].requirement, "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "Mitosis produces two genetically identical diploid daughter cells"},
                {"pointId": "P2", "markCode": "B1", "requirement": rubric[1].atomicPoints[1].requirement, "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "Mitosis produces two genetically identical diploid daughter cells"},
            ],
        }
        fixed_bio, warns_bio = finalize_question_breakdown_item(
            raw_row=over_generous_bio,
            context=ctx_bio,
            full_student_text=bio_ans,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(fixed_bio.marks, 1.0, "Missing 'meiosis' contrasting entity must be revoked!")
        self.assertTrue(any("meiosis" in w.lower() for w in warns_bio))

        # Verify chemistry antonym collision guard ('exothermic' never fuzzy-matches 'endothermic', while true OCR typo 'meoisis' is forgiven!)
        from gradeforge.precision import _missing_mandatory_contrasting_entity
        self.assertEqual(_missing_mandatory_contrasting_entity("Endothermic reaction absorbs heat energy", "It is an exothermic process"), "endothermic")
        self.assertIsNone(_missing_mandatory_contrasting_entity("Meiosis produces haploid gametes", "Meoisis produces four cells"))

        # Spatial segmentation: extended 12-line essay stays grouped in clean paragraph blocks, and left->right column jump splits cleanly!
        essay_lines = [
            {"page": 1, "column": "left", "text": f"Sentence {i} of left column.", "x": 0.06, "y": 0.20 + i * 0.035, "w": 0.40, "h": 0.028}
            for i in range(6)
        ] + [
            {"page": 1, "column": "right", "text": f"Sentence {j} of right column.", "x": 0.52, "y": 0.20 + j * 0.035, "w": 0.40, "h": 0.028}
            for j in range(6)
        ]
        segs = _build_answer_segments(essay_lines, credits=[], question_status="green")
        self.assertEqual(len(segs), 2, "12-line 2-column essay must group into 2 clean column blocks (left & right), never merge across columns or chop into 12 boxes!")
        self.assertLessEqual(segs[0].x + segs[0].w, 0.48)
        self.assertGreaterEqual(segs[1].x, 0.50)

    def test_positional_empty_cells_in_docx_and_pdf_tables_and_embedded_trace_table_rubrics(self) -> None:
        import io
        import zipfile
        import pymupdf as fitz
        from gradeforge.extraction import UploadedDocument, extract_document
        from gradeforge.precision import enrich_rubric_for_precision
        from gradeforge.rubric import parse_rubric

        # 1. DOCX table with interior blank cell preserves column alignment
        rows = [
            ["Pass", "Count", "Output"],
            ["1", "0", ""],
            ["2", "1", "Done"],
        ]
        tr_xml = "".join(
            "<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in r) + "</w:tr>"
            for r in rows
        )
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:tbl>{tr_xml}</w:tbl></w:body></w:document>"
        )
        docx_buf = io.BytesIO()
        with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", doc_xml)
        docx_doc = extract_document(
            UploadedDocument("student_paper", "trace.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", docx_buf.getvalue())
        )
        table_lines = [ln for ln in docx_doc.text.splitlines() if "|" in ln]
        self.assertEqual(len(table_lines), 3)
        self.assertTrue(all(ln.count("|") == 2 for ln in table_lines))
        row1_cells = [c.strip() for c in table_lines[1].split("|")]
        self.assertEqual(row1_cells, ["1", "0", ""])

        # 2. Digital PDF table with bordered grid & empty interior cell preserves all 3 columns
        pdf_doc_w = fitz.open()
        pg = pdf_doc_w.new_page(width=595, height=842)
        xs = [60, 180, 300, 420]
        ys = [120, 155, 190, 225]
        for x in xs:
            pg.draw_line((x, ys[0]), (x, ys[-1]), width=1)
        for y in ys:
            pg.draw_line((xs[0], y), (xs[-1], y), width=1)
        grid_text = [
            ["Pass", "Count", "Output"],
            ["1", "", "Init"],
            ["2", "5", "End"],
        ]
        for r_i, row_vals in enumerate(grid_text):
            for c_i, val in enumerate(row_vals):
                if val:
                    pg.insert_text((xs[c_i] + 8, ys[r_i] + 22), val, fontsize=11)
        pdf_ext = extract_document(UploadedDocument("student_paper", "table.pdf", "application/pdf", pdf_doc_w.tobytes()))
        pdf_doc_w.close()
        pdf_tbl_lines = [ln for ln in pdf_ext.text.splitlines() if "|" in ln]
        self.assertEqual(len(pdf_tbl_lines), 3)
        row1_pdf = [c.strip() for c in pdf_tbl_lines[1].split("|")]
        self.assertEqual(row1_pdf, ["1", "", "Init"], "Empty middle cell must NOT shift 'Init' leftward into Count column!")

        # 3. Embedded Trace Table & Diagram Labels A:/B:/C: in Mark Scheme never spawn phantom questions or clobber 3(B)
        ms_text = """Question | Answer | Marks
2(a) | Trace table showing loop values | 4
Pass | Count | X | Output
1 | 0 | 5 | "Start"
2 | 1 | 5 | 5
3 | 2 | 5 | 10
3(a) | Diagram labels for heart chambers and vessels | 3
A: Pulmonary artery [1]
B: Aorta [1]
C: Left ventricle [1]
3(b) | Explain why the left ventricle wall is thicker than the right ventricle [2 marks]
"""
        rubric = enrich_rubric_for_precision(parse_rubric(ms_text, 9.0))
        self.assertEqual([r.questionNumber for r in rubric], ["2(A)", "3(A)", "3(B)"])
        self.assertEqual([r.maxQuestionMarks for r in rubric], [4.0, 3.0, 2.0])
        self.assertIn("[table-row: 2 | 1 | 5 | 5]", rubric[0].criteria)
        self.assertEqual(len(rubric[1].atomicPoints), 3)

    def test_pdf_vector_flowchart_shape_and_arrow_extraction(self) -> None:
        import pymupdf as fitz
        from gradeforge.extraction import UploadedDocument, _page_has_embedded_graphics, extract_document

        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((55, 65), "1(a) Study the flowchart below and trace its output. [3]", fontsize=12)

        # Oval/Terminator ("Start")
        page.draw_oval(fitz.Rect(230, 120, 360, 165))
        page.insert_text((280, 147), "Start", fontsize=11)

        # Connector Start -> Input + arrowhead
        page.draw_line((295, 165), (295, 200), width=1.2)
        sh_a1 = page.new_shape()
        sh_a1.draw_polyline([(290, 193), (300, 193), (295, 200), (290, 193)])
        sh_a1.finish(fill=(0, 0, 0), closePath=True)
        sh_a1.commit()

        # Parallelogram/IO ("INPUT X")
        sh_io = page.new_shape()
        sh_io.draw_polyline([(235, 202), (375, 202), (355, 248), (215, 248), (235, 202)])
        sh_io.finish(closePath=True)
        sh_io.commit()
        page.insert_text((268, 229), "INPUT X", fontsize=11)

        # Connector IO -> Diamond
        page.draw_line((295, 248), (295, 285), width=1.2)
        sh_a2 = page.new_shape()
        sh_a2.draw_polyline([(290, 278), (300, 278), (295, 285), (290, 278)])
        sh_a2.finish(fill=(0, 0, 0), closePath=True)
        sh_a2.commit()

        # Diamond/Decision ("X > 10?")
        sh_dia = page.new_shape()
        sh_dia.draw_polyline([(295, 286), (365, 326), (295, 366), (225, 326), (295, 286)])
        sh_dia.finish(closePath=True)
        sh_dia.commit()
        page.insert_text((273, 330), "X > 10?", fontsize=10)

        # Connector Diamond -> Process with "Yes" label
        page.draw_line((295, 366), (295, 412), width=1.2)
        sh_a3 = page.new_shape()
        sh_a3.draw_polyline([(290, 405), (300, 405), (295, 412), (290, 405)])
        sh_a3.finish(fill=(0, 0, 0), closePath=True)
        sh_a3.commit()
        page.insert_text((302, 392), "Yes", fontsize=10)

        # Rectangle/Process ("Y = X * 2")
        page.draw_rect(fitz.Rect(225, 414, 365, 458))
        page.insert_text((265, 440), "Y = X * 2", fontsize=11)

        pdf_bytes = doc.tobytes()
        with fitz.open(stream=pdf_bytes, filetype="pdf") as check_doc:
            self.assertTrue(_page_has_embedded_graphics(check_doc[0]))
        doc.close()

        extracted = extract_document(UploadedDocument("student_paper", "flowchart.pdf", "application/pdf", pdf_bytes))
        self.assertIn("[Flowchart / Diagram Structure]", extracted.text)
        self.assertIn("Oval/Terminator", extracted.text)
        self.assertIn("Parallelogram/IO", extracted.text)
        self.assertIn("Diamond/Decision", extracted.text)
        self.assertIn("Rectangle/Process", extracted.text)
        self.assertIn("--(Yes)-->", extracted.text)

    def test_multimodal_flowchart_chart_table_ocr_grounding_and_graphic_spatial_badges(self) -> None:
        from gradeforge.generative_ai import _build_subject_grading_guidance
        from gradeforge.handwriting_ocr import (
            infer_graphic_type_from_transcription,
            should_run_multimodal_handwriting_ocr,
            synthesize_spatial_lines_from_segments,
        )
        from gradeforge.precision import (
            compute_deterministic_precheck,
            enrich_rubric_for_precision,
            finalize_question_breakdown_item,
        )
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import MarkingResult, PrecisionOptions
        from gradeforge.spatial_layout import align_breakdown_to_spatial_pages

        # 1. should_run_multimodal_handwriting_ocr activates on embedded visual graphic pages too
        rubric = enrich_rubric_for_precision(
            parse_rubric("1(a): Draw a flowchart to double X if X > 10 [3 marks]\n1(b): Plot a velocity-time graph [2 marks]", 5.0)
        )
        self.assertTrue(
            should_run_multimodal_handwriting_ocr(
                pages_meta=[{"pageNumber": 1, "hasHandwritingOverlay": False, "hasVisualGraphics": True}],
                rubric=rubric,
                raw_student_text="1(a) Complete flowchart",
                scheme_text="flowchart",
                mapped_count=1,
            )
        )
        self.assertEqual(infer_graphic_type_from_transcription('[Flowchart]: N1[Oval: "Start"] -> N2[Diamond: "X > 10?"]'), "flowchart")
        self.assertEqual(infer_graphic_type_from_transcription("[Table] Headers: P | Q || Row 1: 0 | 1"), "table")
        self.assertEqual(infer_graphic_type_from_transcription('[Chart/Graph]: type=line, axes=(x="t/s", y="v/m s^-1")'), "chart")
        self.assertEqual(infer_graphic_type_from_transcription("[Logic Circuit]: AND(A, B) -> NOT -> X"), "diagram")

        # 2. Deterministic precheck + visual quote grounding + Chief Examiner guidance
        flow_ans = '[Flowchart]: N1[Oval: "Start"] -> N2[Parallelogram: "INPUT X"] -> N3[Diamond: "X > 10?"] ; N3 --(Yes)--> N4[Rectangle: "Y <- X * 2"]'
        sigs = compute_deterministic_precheck(item=rubric[0], student_answer=flow_ans)
        self.assertIn("Flowchart", sigs.get("studentGraphicsFound", []))
        self.assertEqual(sigs["studentFlowchartSignals"]["arrowCount"], 3)
        self.assertTrue(sigs["studentFlowchartSignals"]["hasDecisionBranchLabels"])

        ctx = {
            "rubricItem": rubric[0],
            "questionNumber": "1(A)",
            "questionStem": rubric[0].questionStem,
            "criteria": rubric[0].criteria,
            "selectionRule": rubric[0].selectionRule,
            "studentAnswerEvidence": flow_ans,
            "detectedQuestionStem": "",
            "hasMultimodalPageImage": True,
        }
        guidance = "\n".join(_build_subject_grading_guidance("Computer Science", [ctx]))
        self.assertIn("FLOWCHARTS & PROCESS DIAGRAMS", guidance)
        self.assertIn("CHARTS & PLOTTED GRAPHS", "\n".join(_build_subject_grading_guidance("Physics", [{"questionStem": "", "criteria": "Plot best fit scatter chart", "selectionRule": "", "studentAnswerEvidence": "[Chart/Graph]: ..."}])))

        row_flow, warns_flow = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1(A)",
                "marks": 3.0,
                "confidence": 0.92,
                "pointLedger": [
                    {"pointId": "P1", "markCode": "B1", "requirement": "Start oval and Input parallelogram", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": 'Oval Start -> Parallelogram INPUT X'},
                    {"pointId": "P2", "markCode": "M1", "requirement": "Decision diamond with Yes branch", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": 'Diamond X > 10 Yes branch'},
                    {"pointId": "P3", "markCode": "A1", "requirement": "Correct doubling process", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": 'Rectangle Y <- X * 2'},
                ],
            },
            context=ctx,
            full_student_text=flow_ans,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(row_flow.marks, 3.0)
        self.assertTrue(all(pt.quoteVerified for pt in row_flow.pointLedger))

        # 3. Spatial segmentation keeps cohesive flowchart graphic box + anchors staggered non-overlapping CreditHighlight badges inside graphicBox
        syn_lines = synthesize_spatial_lines_from_segments(
            1,
            [
                {
                    "page": 1,
                    "questionNumber": "1(A)",
                    "column": "full",
                    "graphicType": "flowchart",
                    "normBox": (0.12, 0.25, 0.70, 0.36),
                    "transcription": '[Flowchart]: N1[Oval: "Start"]\nN2[Diamond: "Decision"] ; Yes -> N3[Rectangle: "Process"]',
                }
            ],
        )
        self.assertEqual(len(syn_lines), 2)
        self.assertEqual(syn_lines[0]["graphicType"], "flowchart")

        fake_result = MarkingResult(
            totalAwarded=3.0,
            maxMarks=3.0,
            breakdown=[row_flow],
            overallFeedback="Good flowchart.",
            engine="api",
            rubric=[rubric[0]],
        )
        # Clear verbatimQuote tokens to exercise graphicBox fallback badge staggering inside aligned spatial region
        for pt in fake_result.breakdown[0].pointLedger:
            pt.verbatimQuote = "visual-only diagram feature"
        spatial_pages = [
            {
                "pageNumber": 1,
                "sourcePage": 1,
                "fileName": "flow.png",
                "imageUrl": "data:image/png;base64,AAAA",
                "width": 1000,
                "height": 1400,
                "lines": [],
                "handwritingSegments": [
                    {
                        "page": 1,
                        "questionNumber": "1(A)",
                        "column": "full",
                        "graphicType": "flowchart",
                        "normBox": (0.12, 0.25, 0.70, 0.36),
                        "transcription": '[Flowchart]: Box 1\nBox 2\nBox 3',
                    }
                ],
            }
        ]
        align_breakdown_to_spatial_pages(fake_result, spatial_pages, subject="Computer Science")
        segs = fake_result.breakdown[0].answerSegments
        self.assertEqual(len(segs), 1, "Multi-line graphic region must stay ONE unified AnswerSegment enclosing graphicBox!")
        self.assertAlmostEqual(segs[0].y, 0.246, delta=0.01)
        self.assertEqual(len(segs[0].earnedCodes), 3)
        # Every CreditHighlight falls inside the unified graphicBox without stacking on identical y
        ys_badges = [ch.boxes[0].y for ch in fake_result.breakdown[0].creditHighlights]
        self.assertEqual(len(set(ys_badges)), 3)

    def test_on_device_neural_ensemble_ocr_domain_vocab_and_rapidocr_fusion(self) -> None:
        from PIL import Image, ImageDraw, ImageFont
        from gradeforge.ocr_enhance import (
            extract_domain_ocr_vocabulary,
            fuse_ocr_observation_boxes,
            get_active_ocr_vocabulary,
            rapidocr_available,
            reconstruct_layout_from_boxes,
            run_on_device_ensemble_ocr,
            set_active_ocr_vocabulary,
        )

        self.assertTrue(rapidocr_available(), "RapidOCR PP-OCRv4 ONNX engine must be bundled and available on-device!")
        ms_sample = (
            "1(a) Referential integrity prevents orphan foreign keys.\n"
            "2(a) Developer interface creates tables, forms and reports; Data dictionary stores metadata.\n"
        )
        vocab = extract_domain_ocr_vocabulary(ms_sample)
        self.assertTrue(any("referential" in w.lower() or "developer" in w.lower() for w in vocab))
        set_active_ocr_vocabulary(vocab)
        self.assertEqual(get_active_ocr_vocabulary(), vocab)

        # Render crisp synthetic page with multi-line technical text and run real on-device ensemble
        canvas = Image.new("RGB", (900, 380), (252, 252, 250))
        draw = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 28)
        except Exception:
            font = ImageFont.load_default()
        draw.text((40, 45), "Developer interface creates forms", fill=(15, 15, 20), font=font)
        draw.text((40, 120), "Referential integrity keeps data consistent", fill=(15, 15, 20), font=font)
        draw.text((40, 210), "SELECT Name FROM Horse WHERE Level = Intermediate", fill=(15, 15, 20), font=font)
        fused = run_on_device_ensemble_ocr(canvas, include_words=True)
        txt, conf, _wc = reconstruct_layout_from_boxes(fused)
        self.assertIn("Developer", txt)
        self.assertIn("Referential", txt)
        self.assertGreater(conf, 75.0)

        # Deterministic spatial fusion check: RapidOCR rescues missed line & upgrades low-conf garbled Vision line
        vision_boxes = [
            {"text": "thirk dlent rurs local", "confidence": 51.0, "x": 0.08, "top": 0.20, "w": 0.55, "h": 0.04},
            {"text": "Data dictionary stores metadata", "confidence": 96.0, "x": 0.08, "top": 0.35, "w": 0.55, "h": 0.04},
        ]
        rapid_boxes = [
            {"text": "thick client runs locally", "confidence": 89.0, "x": 0.08, "top": 0.20, "w": 0.55, "h": 0.04},
            {"text": "Logical schema independent of DBMS", "confidence": 91.0, "x": 0.08, "top": 0.55, "w": 0.62, "h": 0.04},
        ]
        merged = fuse_ocr_observation_boxes(vision_boxes, rapid_boxes, include_words=True)
        merged_txt = "\n".join(m["text"] for m in merged)
        self.assertIn("thick client runs locally", merged_txt)
        self.assertIn("Data dictionary stores metadata", merged_txt)
        self.assertIn("Logical schema independent of DBMS", merged_txt)

    def test_multimodal_ocr_json_salvage_and_zero_loss_on_device_fallback(self) -> None:
        from gradeforge.handwriting_ocr import _parse_or_salvage_ocr_segments
        from gradeforge.precision import (
            build_precision_question_contexts,
            enrich_rubric_for_precision,
            finalize_question_breakdown_item,
        )
        from gradeforge.rubric import parse_rubric
        from gradeforge.schemas import PrecisionOptions

        # 1. Trailing 'Extra data' + unescaped interior SQL quotes salvage
        bad_extra = '{"segments": [{"page": 1, "questionNumber": "1(A)", "isBlank": false, "box_2d": [100, 50, 300, 900], "transcription": "LAN connects computers"}]} extra trailing commentary {}'
        segs1, err1 = _parse_or_salvage_ocr_segments(bad_extra, json.loads)
        self.assertFalse(err1)
        self.assertEqual(len(segs1), 1)
        self.assertEqual(segs1[0]["questionNumber"], "1(A)")

        bad_sql_quotes = '{\n  "segments": [\n    {\n      "page": 5,\n      "questionNumber": "2(C)(II)",\n      "column": "full",\n      "isBlank": false,\n      "box_2d": [200, 60, 450, 880],\n      "transcription": "WHERE Level = "Beginner""\n    }\n  ]\n}'
        segs2, err2 = _parse_or_salvage_ocr_segments(bad_sql_quotes, json.loads)
        self.assertFalse(err2)
        self.assertEqual(len(segs2), 1)
        self.assertIn("Beginner", segs2[0]["transcription"])

        # 2. Zero blank-response wipeout: Vision OCR only covered Q1(A), so Q2(A) keeps full On-Device OCR!
        rubric = enrich_rubric_for_precision(
            parse_rubric("1(a) Share hardware [2]\n2(a) Logical schema models database [2]\n3(a) Match labels [2]", 6.0)
        )
        full_ondevice = (
            "1(a) Share printers and files.\n"
            "2(a) Logical schema is independent of the DBMS.\n"
        )
        ctxs = build_precision_question_contexts(
            rubric=rubric,
            student_text=full_ondevice,
            marker_specs_text="",
            manual_context="",
            subject="Computer Science",
            memory_rows=[],
            vision_mapped_answers={"1(A)": ("Transfer data across network", "multimodal-handwriting-ocr")},
            vision_authoritative=False,
            has_multimodal_images=True,
        )
        self.assertIn("Transfer data across network", ctxs[0]["studentAnswerEvidence"])
        self.assertIn("On-Device OCR", ctxs[0]["studentAnswerEvidence"])
        self.assertIn("Logical schema is independent", ctxs[1]["studentAnswerEvidence"])

        # 3. Image-grounded non-stem quotes survive when mapped_evidence_text was empty, while stem echo stays 0!
        row_img, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)",
                "marks": 2.0,
                "confidence": 0.90,
                "pointLedger": [
                    {"pointId": "P1", "markCode": "B1", "requirement": "Correct matching line", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "Symbol table arrow points to Pass 1 box"},
                    {"pointId": "P2", "markCode": "B1", "requirement": "Second matching line", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "Object code arrow points to Pass 2 box"},
                ],
            },
            context=ctxs[2],
            full_student_text=full_ondevice,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(row_img.marks, 2.0)

        ctx_stem_echo = dict(ctxs[2])
        ctx_stem_echo["detectedQuestionStem"] = "Match each assembler action to pass one or pass two"
        row_echo, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)",
                "marks": 1.0,
                "pointLedger": [
                    {"pointId": "P1", "markCode": "B1", "requirement": "Match", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "Match each assembler action to pass one"},
                ],
            },
            context=ctx_stem_echo,
            full_student_text=full_ondevice,
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(row_echo.marks, 0.0, "Echoing printed question stem from image must STILL award 0 marks!")

    def test_garbled_empty_paren_roman_heading_and_photo_margin_page_sorting(self) -> None:
        from gradeforge.rubric import map_student_answers_and_stems_by_question, parse_rubric
        from gradeforge.spatial_layout import _infer_page_exam_signals, _order_image_spatial_pages_by_exam_sequence

        ms = "7(a)(i) Program library [2]\n7(a)(ii) Dynamic link library benefits [4]\n7(b) Interpreter justification [3]"
        rubric = parse_rubric(ms, 9.0)
        script = (
            "7 A developer writes code.\n"
            "(a)(i) Define the term program library.\n"
            "Pre-written subroutines ready to call.\n"
            "（） Explain two benefits of creating a Dynamic Link Library (DLL).\n"
            "Reduces executable file size and allows shared updates.\n"
            "(b) Justify interpreter choice.\n"
            "Errors shown line by line.\n"
        )
        mapped, _ = map_student_answers_and_stems_by_question(script, rubric)
        self.assertIn("7(A)(I)", mapped)
        self.assertIn("7(A)(II)", mapped)
        self.assertIn("Reduces executable file size", mapped["7(A)(II)"][0])
        self.assertIn("7(B)", mapped)

        # Top-margin printed page number '3' at y=0.13, x=0.07 above Q(d) at y=0.16 sorts before page 5!
        pg5 = {
            "pageNumber": 1,
            "fileName": "img_b.jpg",
            "lines": [
                {"text": "5", "x": 0.07, "y": 0.13, "w": 0.02, "h": 0.02},
                {"text": "2 A horse riding school.", "x": 0.07, "y": 0.17, "w": 0.45, "h": 0.03},
                {"text": "Database question.", "x": 0.07, "y": 0.22, "w": 0.40, "h": 0.03},
            ],
        }
        pg3 = {
            "pageNumber": 2,
            "fileName": "img_a.jpg",
            "lines": [
                {"text": "3", "x": 0.07, "y": 0.13, "w": 0.02, "h": 0.02},
                {"text": "(d) Describe Ethernet.", "x": 0.07, "y": 0.16, "w": 0.42, "h": 0.03},
                {"text": "Ethernet uses twisted pair cables.", "x": 0.07, "y": 0.22, "w": 0.50, "h": 0.03},
            ],
        }
        self.assertEqual(_infer_page_exam_signals(pg3["lines"])[0], 3)
        ordered = _order_image_spatial_pages_by_exam_sequence([pg5, pg3])
        self.assertEqual([p["fileName"] for p in ordered], ["img_a.jpg", "img_b.jpg"])

    def test_workflow_image_student_paper_avoids_duplicate_ocr_pass(self) -> None:
        import io
        from PIL import Image, ImageDraw
        from gradeforge.extraction import UploadedDocument
        from gradeforge.schemas import PrecisionOptions
        from gradeforge.spatial_layout import _load_script_font
        from gradeforge.workflow import run_marking_workflow

        img = Image.new("RGB", (720, 420), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        font = _load_script_font(22)
        draw.text((60, 70), "1(a) TCP ensures reliable packet delivery.", fill=(20, 25, 35), font=font)
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        ms_text = "1(a) Reliable packet delivery via acknowledgement and retransmission. [1]"
        fake_ai_reply = json.dumps(
            {
                "breakdown": [
                    {
                        "questionNumber": "1(A)",
                        "marks": 1.0,
                        "confidence": 0.94,
                        "pointLedger": [
                            {
                                "pointId": "B1",
                                "markCode": "B1",
                                "requirement": "Reliable packet delivery",
                                "status": "awarded",
                                "awardedMarks": 1.0,
                                "maxMarks": 1.0,
                                "verbatimQuote": "TCP ensures reliable packet delivery",
                            }
                        ],
                        "reasoning": "Awarded **B1**.",
                    }
                ],
                "overallFeedback": "Correct answer.",
            }
        )

        with (
            fake_provider_keys(deepseek="sk-ds-unit-test-not-a-real-key", kimi="sk-ms-unit-test-not-a-real-key"),
            patch("gradeforge.extraction._ocr_pil_image", side_effect=AssertionError("Duplicate student image OCR must not run in extract_many")),
            patch("gradeforge.ai.call_api_chat", return_value=(fake_ai_reply, {"provider": "gemini", "model": "gemini-3.5-flash-lite", "usage": {}})),
        ):
            out = run_marking_workflow(
                uploads=[
                    UploadedDocument(role="student_paper", file_name="page1.png", content_type="image/png", data=buf.getvalue()),
                    UploadedDocument(role="mark_scheme", file_name="scheme.txt", content_type="text/plain", data=ms_text.encode("utf-8")),
                ],
                subject="Computer Science",
                max_marks=1.0,
                precision_options=PrecisionOptions(enableDoublePassModeration=False, multimodalPageGrading=False),
                save_history=False,
            )

        self.assertEqual(out.result.totalAwarded, 1.0)
        self.assertEqual(len(out.result.scriptPages), 1)
        student_docs = [d for d in out.extracted_documents if d.role == "student_paper"]
        self.assertEqual(len(student_docs), 1)
        self.assertEqual(student_docs[0].fileName, "page1.png")
        self.assertEqual(student_docs[0].pageCount, 1)
        self.assertIn("tcp", student_docs[0].text.lower())

    def test_edexcel_top_grouped_booklet_and_explicit_main_lock_no_cross_question_hijack(self) -> None:
        from gradeforge.rubric import map_student_answers_and_stems_by_question
        from gradeforge.schemas import RubricItem

        rubric = [
            RubricItem(questionNumber="1(A)", criteria="IF = exp(int -3 tan x dx) = cos^3 x", maxQuestionMarks=2.0),
            RubricItem(questionNumber="1(B)", criteria="particular solution y cos^3 x = sin x + c, y = 4 at x = pi/4", maxQuestionMarks=4.0),
            RubricItem(questionNumber="2(A)", criteria="solve 2x/(x+1) = 1/(x+4) giving x^2 + 8x - 1 = 0", maxQuestionMarks=3.0),
            RubricItem(questionNumber="2(B)", criteria="values of x for 2x/(x+1) < 1/(x+4)", maxQuestionMarks=2.0),
            RubricItem(questionNumber="3(A)", criteria="find d2y/dx2 at x = 2", maxQuestionMarks=6.0),
            RubricItem(questionNumber="3(B)", criteria="Taylor series expansion about x = 2", maxQuestionMarks=2.0),
            RubricItem(questionNumber="6(B)", criteria="particular solution of the differential equation 4 d2y/dx2 - 4 dy/dx + 37y = 6e^(5x)", maxQuestionMarks=5.0),
        ]
        # Notice:
        # 1) Q1(b) asks 'particular solution of the differential equation' (matching Q6(B) words!) -> MUST stay in 1(B)!
        # 2) Bare page footer '6' before Total for Question 2 and '7' after Total for Question 2 must NOT hijack main=6 or main=7!
        # 3) Missing '3.' before '(a) determine the value of d2y/dx2' must advance sequentially from completed Q2 -> 3(A)!
        script = (
            "1.\n"
            "(a) Show that an integrating factor for this differential equation is given by\n"
            "mu(x) = cos^3 x\n"
            "(2)\n"
            "Given that y = 4 when x = pi/4\n"
            "(b) determine the particular solution of the differential equation.\n"
            "(4)\n"
            "I = e^∫ -3 tan x dx = cos^3 x\n"
            "y cos^3 x = sin x + c\n"
            "Question 1 continued\n"
            "(Total for Question 1 is 6 marks)\n"
            "3\n"
            "2. (a) Use algebra to determine the exact x coordinates of the intersection.\n"
            "(3)\n"
            "(b) determine the values of x for which the inequality holds.\n"
            "(2)\n"
            "2x(x+4) = x+1 => 2x^2 + 7x - 1 = 0\n"
            "Question 2 continued\n"
            "6\n"
            "(Total for Question 2 is 7 marks)\n"
            "7\n"
            "(a) determine the value of d^2y/dx^2 at x = 2\n"
            "(6)\n"
            "(b) Hence determine the series expansion for y about x = 2.\n"
            "(2)\n"
            "d^2y/dx^2 = 17/2 and series y = 2 + 3(x-2) + 17/4 (x-2)^2\n"
        )
        mapped, _ = map_student_answers_and_stems_by_question(script, rubric)
        self.assertIn("1(B)", mapped)
        self.assertIn("y cos^3 x = sin x + c", mapped["1(B)"][0])
        self.assertNotIn("6(B)", mapped, "1(b) differential equation must NEVER jump across to 6(B)!")
        self.assertIn("2(A)", mapped)
        self.assertIn("2x(x+4)", mapped["2(A)"][0])
        self.assertIn("2(B)", mapped)
        self.assertIn("2x(x+4)", mapped["2(B)"][0])
        self.assertIn("3(A)", mapped)
        self.assertIn("17/2", mapped["3(A)"][0])
        self.assertIn("3(B)", mapped)
        self.assertIn("17/2", mapped["3(B)"][0])

    def test_holistic_answer_router_evicts_q2_from_q1_and_routes_to_true_question(self) -> None:
        from gradeforge.answer_router import (
            apply_deterministic_cross_question_routing,
            collect_student_segments,
            route_and_verify_student_answers_with_ai,
        )
        from gradeforge.generative_ai import parse_json_object
        from gradeforge.schemas import RubricItem

        rubric = [
            RubricItem(questionNumber="1(A)", criteria="State two benefits of a LAN computer network", maxQuestionMarks=2.0),
            RubricItem(questionNumber="1(D)", questionStem="Describe what is meant by Ethernet.", criteria="CSMA/CD wired LAN protocol frames twisted pair cables coaxial", maxQuestionMarks=3.0),
            RubricItem(questionNumber="2(A)", questionStem="SQL query on Horse table", criteria="SELECT Name FROM Horse WHERE HorseLevel = 'Intermediate' OR HorseLevel = 'Beginner'", maxQuestionMarks=4.0),
            RubricItem(questionNumber="5(D)(I)", questionStem="Operating system management tasks", criteria="Process scheduling memory management interrupt handling secondary storage", maxQuestionMarks=5.0),
        ]

        # 1. Deterministic cross-question eviction & re-attribution: Q2 SQL stuck under Q1(A), Ethernet stuck under Q5(D)(I)
        misplaced_map = {
            "1(A)": ("SELECT Name FROM Horse WHERE HorseLevel = 'Intermediate' OR HorseLevel = 'Beginner'", "question-heading"),
            "5(D)(I)": ("Ethernet is a CSMA/CD wired LAN protocol using twisted pair cables and frames.", "question-heading"),
        }
        segs = collect_student_segments(misplaced_map, "", {}, [])
        routed_det, det_events = apply_deterministic_cross_question_routing(misplaced_map, segs, rubric)
        self.assertGreaterEqual(len(det_events), 2)
        self.assertNotIn("1(A)", routed_det, "Misplaced Q2 SQL must be evicted from 1(A)!")
        self.assertIn("2(A)", routed_det)
        self.assertIn("SELECT Name FROM Horse", routed_det["2(A)"][0])
        self.assertNotIn("5(D)(I)", routed_det, "Misplaced Q1(D) Ethernet answer must be evicted from 5(D)(I)!")
        self.assertIn("1(D)", routed_det)
        self.assertIn("Ethernet", routed_det["1(D)"][0])

        # 2. Holistic AI router cleanly re-routes ambiguous segments based on full question/answer context
        ambiguous_map = {
            "1(A)": ("It avoids orphan records and enforces foreign key consistency across tables.", "question-heading"),
        }
        rubric_db = [
            RubricItem(questionNumber="1(A)", questionStem="Benefit of a LAN", criteria="Share files peripherals internet access", maxQuestionMarks=2.0),
            RubricItem(questionNumber="2(B)", questionStem="Referential integrity", criteria="Consistent foreign key avoids orphan records data integrity", maxQuestionMarks=3.0),
        ]
        ai_router_json = json.dumps(
            {
                "segments": [
                    {
                        "segmentId": "S1",
                        "isPrintedPromptOnly": False,
                        "trueQuestions": ["2(B)"],
                        "reason": "Talks about orphan records and foreign keys, which belongs to 2(B) referential integrity, not 1(A) LAN.",
                    }
                ]
            }
        )
        rebuilt, _pages, tel = route_and_verify_student_answers_with_ai(
            rubric=rubric_db,
            mapped_answers=ambiguous_map,
            raw_student_text="It avoids orphan records and enforces foreign key consistency across tables.",
            detected_stems={},
            pages_meta=[],
            subject="Computer Science",
            api_caller=lambda *a, **kw: (ai_router_json, {"usage": {"inputTokens": 120, "outputTokens": 45}}),
            parse_json_fn=parse_json_object,
        )
        self.assertTrue(tel["invoked"])
        self.assertNotIn("1(A)", rebuilt)
        self.assertIn("2(B)", rebuilt)
        self.assertIn("orphan records", rebuilt["2(B)"][0])

    def test_trig_and_calculus_derivations_not_falsely_revoked_as_printed_stem_echo(self) -> None:
        from gradeforge.precision import _is_printed_stem_echo, finalize_question_breakdown_item
        from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem

        stem = "7.(a) Use De Moivre's theorem to show that sin 5theta = 5 cos^4 theta sin theta - 10 cos^2 theta sin^3 theta + sin^5 theta"
        derivation_quote = "(cos theta + i sin theta)^5 = cos 5theta + i sin 5theta"
        literal_stem_quote = "sin 5theta = 5 cos^4 theta sin theta - 10 cos^2 theta sin^3 theta + sin^5 theta"

        self.assertFalse(_is_printed_stem_echo(derivation_quote, stem))
        self.assertTrue(_is_printed_stem_echo(literal_stem_quote, stem))

        item = RubricItem(
            questionNumber="7(A)",
            questionStem=stem,
            criteria="M1: (cos theta + i sin theta)^5 = cos 5theta + i sin 5theta; A1*: binomial expansion",
            maxQuestionMarks=2.0,
            atomicPoints=[
                AtomicMarkPoint(pointId="M1", markCode="M1", requirement="De Moivre setup", maxMarks=1.0),
                AtomicMarkPoint(pointId="A1*", markCode="A1*", requirement="Binomial expansion", maxMarks=1.0),
            ],
        )
        ctx = {
            "rubricItem": item,
            "questionNumber": "7(A)",
            "maxQuestionMarks": 2.0,
            "detectedQuestionStem": stem,
            "studentAnswerEvidence": "",
            "hasMultimodalPageImage": True,
            "explicitlyBlankQuestion": False,
        }
        valid_row, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "7(A)",
                "marks": 2.0,
                "pointLedger": [
                    {"pointId": "M1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": derivation_quote},
                    {"pointId": "A1*", "markCode": "A1*", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "cos^5 theta + 5i cos^4 theta sin theta - 10 cos^3 theta sin^2 theta"},
                ],
            },
            context=ctx,
            full_student_text="",
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(valid_row.marks, 2.0, "Genuine student De Moivre derivation must NOT be falsely revoked by stem tokens!")

        echo_row, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "7(A)",
                "marks": 1.0,
                "pointLedger": [
                    {"pointId": "M1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": literal_stem_quote},
                ],
            },
            context=ctx,
            full_student_text="",
            precision=PrecisionOptions(markGranularity=1.0),
        )
        self.assertEqual(echo_row.marks, 0.0, "Literal printed question stem echo must STILL be revoked to 0!")

    def test_deepseek_reasoning_budget_and_bulletproof_json_parser_salvage(self) -> None:
        from gradeforge.api_config import call_api_chat, save_api_config
        from gradeforge.config import API_CONFIG_FILE
        from gradeforge.generative_ai import grade_with_gpt_precision, parse_json_object
        from gradeforge.rubric import grade_with_rules
        from gradeforge.schemas import ExtractedDocument, PrecisionOptions

        # 1. Resilient JSON parsing across thinking tags, LaTeX backslashes, trailing commas, multi-object streams, and truncated arrays
        think_and_latex = (
            "<think>Let's check {Q3(A), 3(B)} carefully: student wrote \\sin \\theta.</think>\n"
            '{"breakdown": [{"questionNumber": "3(A)", "marks": 2.0, "pointLedger": ['
            '{"pointId": "B1", "awardedMarks": 2.0, "maxMarks": 2.0, "verbatimQuote": "\\sin \\theta + \\sqrt{3}", "status": "awarded"},],}],}'
        )
        p1 = parse_json_object(think_and_latex)
        self.assertEqual(len(p1["breakdown"]), 1)
        self.assertEqual(p1["breakdown"][0]["questionNumber"], "3(A)")
        self.assertIn("sqrt", p1["breakdown"][0]["pointLedger"][0]["verbatimQuote"])

        # Stray { brace in prose before the real JSON + two concatenated objects ('Extra data' bug)
        concatenated = (
            "Analysis {3(A)}: good work\n"
            '{"questionNumber": "3(A)", "marks": 3.0, "confidence": 0.92}\n'
            '{"questionNumber": "3(B)", "marks": 2.0, "confidence": 0.90}'
        )
        p2 = parse_json_object(concatenated)
        self.assertEqual([row["questionNumber"] for row in p2["breakdown"]], ["3(A)", "3(B)"])

        # Truncated breakdown array cut off mid-second-item
        truncated_json = (
            '{"breakdown": ['
            '{"questionNumber": "3(A)", "marks": 3.0, "pointLedger": []},'
            '{"questionNumber": "3(B)", "marks": 2.0, "reasoning": "cut off mid sen'
        )
        p3 = parse_json_object(truncated_json)
        self.assertEqual([row["questionNumber"] for row in p3["breakdown"]], ["3(A)"])

        # 2. _call_deepseek enforces >= 6144 headroom for JSON and retries at 8192 instead of returning prose reasoning_content
        backup = API_CONFIG_FILE.read_bytes() if API_CONFIG_FILE.exists() else None
        try:
            save_api_config(
                {
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                    "apiKey": "sk-unit-deepseek-headroom-test",
                    "enableProviderFailover": False,
                }
            )
            exhausted_resp = MagicMock()
            exhausted_resp.status_code = 200
            exhausted_resp.headers = {"Content-Type": "application/json"}
            exhausted_resp.json.return_value = {
                "choices": [{"message": {"content": "", "reasoning_content": "Thinking about {Q3(A)} in prose..."}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 1700, "total_tokens": 1800},
            }
            recovered_resp = MagicMock()
            recovered_resp.status_code = 200
            recovered_resp.headers = {"Content-Type": "application/json"}
            recovered_resp.json.return_value = {
                "choices": [{"message": {"content": '{"breakdown": [{"questionNumber": "3(A)", "marks": 3.0}]}', "reasoning_content": "Concise check"}}],
                "usage": {"prompt_tokens": 110, "completion_tokens": 120, "total_tokens": 230},
            }
            with patch("gradeforge.api_config._post_json", side_effect=[exhausted_resp, recovered_resp]) as post_mock:
                txt, meta = call_api_chat(
                    "Grade Q3(A), Q3(B)",
                    system_prompt="Return JSON only.",
                    max_tokens=1700,
                    expect_json=True,
                )
            self.assertIn('"breakdown"', txt)
            self.assertEqual(post_mock.call_count, 2)
            self.assertGreaterEqual(post_mock.call_args_list[0].kwargs["payload"]["max_tokens"], 6144)
            self.assertGreaterEqual(post_mock.call_args_list[1].kwargs["payload"]["max_tokens"], 16384)
            self.assertEqual(meta["usage"]["totalTokens"], 2030)
        finally:
            if backup is None:
                API_CONFIG_FILE.unlink(missing_ok=True)
            else:
                API_CONFIG_FILE.write_bytes(backup)

        # 3. Multi-question Pass-1 batch failure automatically splits into 1-question recovery calls without aborting
        student = ExtractedDocument(
            role="student_paper",
            fileName="ds_split.txt",
            contentType="text/plain",
            text="Q3(a) First pass generates symbol table and second pass creates object code.\nQ3(b) Direct addressing holds the address of the operand.",
            charCount=140,
            wordCount=23,
        )
        scheme = ExtractedDocument(
            role="mark_scheme",
            fileName="ms_split.txt",
            contentType="text/plain",
            text="3(a) Symbol table and object code [3]\n3(b) Direct addressing holds address of data [3]",
            charCount=90,
            wordCount=16,
        )
        verifier_res = grade_with_rules(
            student_documents=[student],
            mark_scheme_document=scheme,
            marker_specs_document=None,
            max_marks=6.0,
            subject="Computer Science",
        )

        # Actually invoke grade_with_gpt_precision with our simulated batch-fail + 1-question recovery caller
        batch_call_state = {"multi_failed": 0}

        def _precise_caller(prompt: str, **kwargs: object) -> tuple[str, dict[str, Any]]:
            sys_p = str(kwargs.get("system_prompt") or "")
            if "Holistic" in prompt or "which exam question" in sys_p:
                return json.dumps({"segments": []}), {"provider": "deepseek", "model": "deepseek-flash"}
            if "Score Q3(A) strictly" in sys_p:
                return json.dumps(
                    {
                        "breakdown": [
                            {
                                "questionNumber": "3(A)",
                                "marks": 3.0,
                                "confidence": 0.93,
                                "pointLedger": [{"pointId": "P1", "requirement": "Symbol table", "status": "awarded", "awardedMarks": 3.0, "maxMarks": 3.0, "verbatimQuote": "Symbol table"}],
                                "reasoning": "Scored 3(A).",
                            }
                        ]
                    }
                ), {"provider": "deepseek", "model": "deepseek-flash"}
            if "Score Q3(B) strictly" in sys_p:
                return json.dumps(
                    {
                        "breakdown": [
                            {
                                "questionNumber": "3(B)",
                                "marks": 3.0,
                                "confidence": 0.92,
                                "pointLedger": [{"pointId": "P1", "requirement": "Direct addressing", "status": "awarded", "awardedMarks": 3.0, "maxMarks": 3.0, "verbatimQuote": "Direct addressing"}],
                                "reasoning": "Scored 3(B).",
                            }
                        ]
                    }
                ), {"provider": "deepseek", "model": "deepseek-flash"}
            batch_call_state["multi_failed"] += 1
            return "Thinking {non-json prose that fails at char 10", {"provider": "deepseek", "model": "deepseek-flash"}

        res_split = grade_with_gpt_precision(
            student_documents=[student],
            mark_scheme_document=scheme,
            max_marks=6.0,
            expected_total_score=None,
            subject="Computer Science",
            heuristics=[],
            provider={"provider": "deepseek", "model": "deepseek-flash"},
            manual_context="",
            report_language="en",
            precision_options=PrecisionOptions(enableDoublePassModeration=False, multimodalPageGrading=False),
            verifier_result=verifier_res,
            base_warnings=[],
            api_caller=_precise_caller,
        )
        self.assertGreaterEqual(batch_call_state["multi_failed"], 1)
        self.assertEqual(res_split.totalAwarded, 6.0)
        self.assertEqual([row.questionNumber for row in res_split.breakdown], ["3(A)", "3(B)"])


if __name__ == "__main__":
    unittest.main()

    def test_v510_deepseek_v41_flash_default_and_multimodal_images(self) -> None:
        from gradeforge.api_config import DEFAULT_CONFIG, _call_deepseek, is_deepseek_vision_model

        self.assertEqual(DEFAULT_CONFIG["provider"], "deepseek")
        self.assertEqual(DEFAULT_CONFIG["model"], "deepseek-flash")
        self.assertEqual(DEFAULT_CONFIG["baseUrl"], "https://api.deepseek.com/v1")
        self.assertTrue(is_deepseek_vision_model("deepseek-flash"))
        self.assertTrue(is_deepseek_vision_model("deepseek-v4.1-flash"))
        self.assertFalse(is_deepseek_vision_model("deepseek-v4-pro"))

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.headers = {"Content-Type": "application/json"}
        ok_resp.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"score": 4}'}}],
            "usage": {"prompt_tokens": 180, "completion_tokens": 22, "total_tokens": 202},
        }
        fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        with patch("gradeforge.api_config._post_json", return_value=ok_resp) as post_mock:
            content, usage, used_model = _call_deepseek(
                base_url="https://api.deepseek.com/v1",
                api_key="sk-unit-test",
                model="deepseek-v4.1-flash",
                system_prompt="Chief Examiner",
                prompt="Grade cropped math zone",
                temperature=0.0,
                max_tokens=1200,
                timeout=60,
                expect_json=True,
                reasoning_effort="high",
                images=[fake_png],
                allow_model_cascade=False,
            )
            self.assertEqual(content, '{"score": 4}')
            self.assertEqual(used_model, "deepseek-flash")
            self.assertEqual(usage["totalTokens"], 202)
            sent_payload = post_mock.call_args.kwargs["payload"]
            self.assertEqual(sent_payload["model"], "deepseek-flash")
            self.assertEqual(sent_payload["reasoning_effort"], "high")
            user_parts = sent_payload["messages"][1]["content"]
            self.assertIsInstance(user_parts, list)
            self.assertEqual(user_parts[1]["type"], "image_url")
            self.assertTrue(user_parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
