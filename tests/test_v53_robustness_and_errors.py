# GradeForge v5.3.0 regression & robustness test suite:
# structured error classification, secret redaction, resilient job polling,
# streaming upload limits, Retry-After backoff, and Apple alert sheet UI.

from __future__ import annotations

import asyncio
import io
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from fastapi import HTTPException
from starlette.datastructures import UploadFile
from starlette.requests import Request

import gradeforge
from gradeforge import api_config, server
from gradeforge.api_providers import _decode_api_response, _short_json
from gradeforge.db import delete_job_state
from gradeforge.errors import GradeForgeError, build_error_payload, classify_exception, redact_secrets
from gradeforge.extraction import UploadedDocument
from gradeforge.image_io import encode_pil_png
from gradeforge.logging_utils import log, read_log_tail
from gradeforge.schemas import PrecisionOptions, ScriptPageView
from gradeforge.spatial_pages import extract_spatial_pages

ROOT_DIR = Path(__file__).resolve().parent.parent


class _FakeResponse:
    def __init__(self, status_code: int, body: dict, text: str = "") -> None:
        self.status_code = status_code
        self._body = body
        self.text = text

    def json(self) -> dict:
        return self._body


class V53RobustnessAndErrorsTests(unittest.TestCase):
    def test_version_bumped_to_530(self) -> None:
        self.assertEqual(gradeforge.__version__, "6.0.0")

    def test_redact_secrets_masks_tokens_and_preserves_plain_text(self) -> None:
        sk_msg = "key sk-abcdefghijklmnopqrstuv"
        red_sk = redact_secrets(sk_msg)
        self.assertIn("[redacted]", red_sk)
        self.assertNotIn("sk-abcdefghijklmnopqrstuv", red_sk)

        aiza_secret = "AIza" + "A" * 30
        red_aiza = redact_secrets(f"failed with {aiza_secret}")
        self.assertIn("[redacted]", red_aiza)
        self.assertNotIn(aiza_secret, red_aiza)

        bearer = redact_secrets("Authorization: Bearer abcdefghijklmnop123")
        self.assertIn("Bearer [redacted]", bearer)
        self.assertNotIn("abcdefghijklmnop123", bearer)

        url_key = redact_secrets("https://x/v1?key=AIzaSyabcdefgh12345")
        self.assertIn("?key=[redacted]", url_key)
        self.assertNotIn("AIzaSyabcdefgh12345", url_key)

        gf_tok = "gf_" + "a" * 20
        red_gf = redact_secrets(f"bad token {gf_tok}")
        self.assertIn("[redacted]", red_gf)
        self.assertNotIn(gf_tok, red_gf)

        self.assertEqual(redact_secrets("Plain message 42"), "Plain message 42")

    def test_classify_exception_codes_and_retryability(self) -> None:
        self.assertEqual(classify_exception(RuntimeError("API returned HTTP 401: denied")).code, "api_auth")
        self.assertEqual(classify_exception(RuntimeError("API returned HTTP 402: insufficient balance")).code, "api_quota")

        rate = classify_exception(RuntimeError("API returned HTTP 429: rate limit"))
        self.assertEqual(rate.code, "api_rate_limit")
        self.assertTrue(rate.retryable)

        unavail = classify_exception(RuntimeError("API returned HTTP 503: upstream gateway"))
        self.assertEqual(unavail.code, "api_unavailable")
        self.assertTrue(unavail.retryable)

        to = classify_exception(requests.exceptions.ReadTimeout())
        self.assertEqual(to.code, "api_timeout")
        self.assertTrue(to.retryable)

        net = classify_exception(RuntimeError("API request failed (https://a.b): ConnectionError"))
        self.assertEqual(net.code, "network")
        self.assertTrue(net.retryable)

        self.assertEqual(classify_exception(ValueError("bad")).code, "invalid_input")
        self.assertEqual(classify_exception(KeyError("x")).code, "internal")
        self.assertEqual(classify_exception(GradeForgeError("x", code="document_unreadable")).code, "document_unreadable")

    def test_build_error_payload_and_legacy_formatter(self) -> None:
        self.assertEqual(server._format_job_error(KeyError("JPEG")), "KeyError: 'JPEG'")
        long_msg = "sk-abcdefghijklmnopqrstuv " + ("z" * 2000)
        payload = build_error_payload(RuntimeError(long_msg))
        self.assertEqual(
            set(payload.keys()),
            {"error", "errorCode", "errorTitle", "errorHint", "retryable", "errorId"},
        )
        self.assertRegex(payload["errorId"], r"^GF-[0-9A-F]{6}$")
        self.assertLessEqual(len(payload["error"]), 601)
        self.assertNotIn("sk-abcdefghijklmnopqrstuv", payload["error"])

    def test_marking_job_failure_records_structured_redacted_payload(self) -> None:
        job_id = server.new_id("job")
        try:
            with patch("gradeforge.server._run_marking", side_effect=RuntimeError("API returned HTTP 429: slow sk-abcdefghijklmnopqrstuv")):
                server._run_marking_job(
                    job_id,
                    [],
                    [],
                    "General",
                    "S",
                    "P",
                    10.0,
                    None,
                    "api",
                    "",
                    "auto",
                    PrecisionOptions(),
                )
            st = server.mark_status(job_id)
            self.assertEqual(st["status"], "error")
            self.assertEqual(st["errorCode"], "api_rate_limit")
            self.assertTrue(st["retryable"])
            self.assertRegex(st["errorId"], r"^GF-[0-9A-F]{6}$")
            self.assertNotIn("sk-abcdefghijklmnopqrstuv", st["error"])
        finally:
            with server.JOBS_LOCK:
                server.JOBS.pop(job_id, None)
            delete_job_state(job_id)

    def test_safe_progress_never_raises(self) -> None:
        cb = server._safe_progress("job_safe_prog")
        with patch("gradeforge.server._set_job", side_effect=OSError("disk full")):
            cb("Running pass")

    def test_global_exception_handler_returns_structured_500(self) -> None:
        self.assertIn(Exception, server.app.exception_handlers)
        req = Request({"type": "http", "method": "GET", "path": "/api/jobs", "headers": [], "query_string": b""})
        resp = asyncio.run(server._unhandled_exception_handler(req, RuntimeError("boom")))
        self.assertEqual(resp.status_code, 500)
        body = json.loads(resp.body)
        self.assertRegex(body["errorId"], r"^GF-[0-9A-F]{6}$")
        self.assertEqual(body["errorCode"], "internal")
        self.assertEqual(body["detail"], "RuntimeError: boom")

    def test_client_error_report_endpoint_logs_redacted_entry(self) -> None:
        res = server.client_error_report_endpoint({"message": "ui broke sk-abcdefghijklmnopqrstuv", "source": "x.js:1"})
        self.assertTrue(res["ok"])
        tail = read_log_tail()
        self.assertIn("[ui] ui broke", tail)
        self.assertNotIn("sk-abcdefghijklmnopqrstuv", tail)

    def test_read_upload_rejects_oversize_stream(self) -> None:
        upload = UploadFile(file=io.BytesIO(b"x" * (1024 * 1024 + 10)), filename="big.pdf")
        with patch("gradeforge.server.MAX_UPLOAD_MB", 1):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(server._read_upload(upload, "student_paper"))
        self.assertEqual(ctx.exception.status_code, 413)

    def test_retry_after_short_json_decode_429_and_never_throw_log(self) -> None:
        self.assertEqual(api_config._parse_retry_after("3"), 3.0)
        self.assertIsNone(api_config._parse_retry_after(Mock()))
        self.assertIsNone(api_config._parse_retry_after("abc"))
        self.assertEqual(api_config._parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 0.0)

        self.assertLessEqual(len(_short_json({"a": "x" * 5000})), 301)

        with self.assertRaises(RuntimeError) as ctx:
            _decode_api_response(_FakeResponse(429, {"error": {"message": "slow"}}), url="https://api.example.com/v1")
        self.assertIn("HTTP 429", str(ctx.exception))
        self.assertIn("rate limit", str(ctx.exception))

        with patch("gradeforge.logging_utils._get_rotating_handler", side_effect=OSError("ro fs")):
            log("x")

    def test_apple_error_sheet_and_resilient_ui_assets(self) -> None:
        index_html = (ROOT_DIR / "ui" / "index.html").read_text(encoding="utf-8")
        history_js = (ROOT_DIR / "ui" / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")
        jobs_js = (ROOT_DIR / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        base_css = (ROOT_DIR / "ui" / "styles" / "base.css").read_text(encoding="utf-8")

        self.assertIn('id="errorSheetModal"', index_html)
        self.assertIn('role="alertdialog"', index_html)
        self.assertNotIn("<svg", index_html.lower())

        self.assertIn("function showErrorSheet", history_js)
        self.assertIn("function pollJobUntilDone", history_js)
        self.assertIn("AbortController", history_js)
        self.assertIn("/api/client-errors", history_js)

        self.assertNotIn("setInterval(tick, 950)", jobs_js)
        self.assertIn(".error-sheet-card", base_css)
        self.assertIn(".sf-exclamation-triangle", base_css)
        self.assertTrue((ROOT_DIR / "ui" / "assets" / "sf" / "exclamation-triangle.png").exists())

    def test_dark_mode_scanned_paper_color_reversal_test_feature(self) -> None:
        from PIL import Image

        png_bytes = encode_pil_png(Image.new("RGB", (120, 160), (255, 255, 255)))
        png_doc = UploadedDocument(
            role="student_paper",
            file_name="scan.png",
            content_type="image/png",
            data=png_bytes,
        )
        txt_doc = UploadedDocument(
            role="student_paper",
            file_name="typed.txt",
            content_type="text/plain",
            data=b"1(a) x = 4\n",
        )
        png_pages = extract_spatial_pages([png_doc])
        txt_pages = extract_spatial_pages([txt_doc])
        self.assertTrue(png_pages)
        self.assertTrue(txt_pages)
        self.assertTrue(bool(png_pages[0].get("isScanned")))
        self.assertFalse(bool(txt_pages[0].get("isScanned")))

        self.assertTrue(ScriptPageView(pageNumber=1, isScanned=True).isScanned)
        self.assertFalse(ScriptPageView(pageNumber=1).isScanned)

        wb_css = (ROOT_DIR / "ui" / "styles" / "workbench.css").read_text(encoding="utf-8")
        wb_js = (ROOT_DIR / "ui" / "js" / "workbench_renderer.js").read_text(encoding="utf-8")
        self.assertIn(".is-dark-scan-reversed", wb_css)
        self.assertIn("hue-rotate(180deg)", wb_css)
        self.assertIn('[data-theme="dark"] .script-page-card', wb_css)
        self.assertNotIn("rgb(255 59 48", wb_css)
        self.assertNotIn("rgb(255 149 0", wb_css)
        self.assertNotIn("rgb(52 199 89", wb_css)
        self.assertIn("isScannedScriptResult", wb_js)
        self.assertIn("toggleDarkScanReverseBtn", wb_js)


class V559MojibakeAndOcrTests(unittest.TestCase):
    def test_repair_utf8_mojibake_mixed_string_and_sse_response(self) -> None:
        from gradeforge.api_providers import _call_responses_api, repair_utf8_mojibake

        broken = "al asymptotes y = \u00e2\u02c6\u2019\u00cf\u20ac/2 and y = \u00cf\u20ac/2, approached but not reached. \u00b7 Label asymptotes y = \u00c2\u00b1\u00cf\u20ac/2"
        fixed = repair_utf8_mojibake(broken)
        self.assertEqual(
            fixed,
            "al asymptotes y = \u2212\u03c0/2 and y = \u03c0/2, approached but not reached. \u00b7 Label asymptotes y = \u00b1\u03c0/2",
        )
        # Valid Unicode / CJK must pass through untouched
        self.assertEqual(repair_utf8_mojibake("数学公式 y = −π/2 ± θ²"), "数学公式 y = −π/2 ± θ²")

        # SSE stream where requests defaulted encoding to ISO-8859-1
        clean_delta = "y = −π/2 and y = ±π/2, θ = 143.1°"
        latin1_line = json.dumps({"type": "response.output_text.delta", "delta": clean_delta}, ensure_ascii=False).encode("utf-8").decode("latin-1")
        fake_resp = Mock()
        fake_resp.status_code = 200
        fake_resp.encoding = "ISO-8859-1"
        fake_resp.headers = {"Content-Type": "text/event-stream"}
        fake_resp.iter_lines.return_value = [f"data: {latin1_line}", "data: [DONE]"]

        with patch("gradeforge.api_config._post_json", return_value=fake_resp):
            text, _usage = _call_responses_api(
                base_url="http://127.0.0.1:8317/v1",
                api_key="sk-test",
                model="gpt-6.1-terra",
                system_prompt="s",
                prompt="p",
                reasoning_effort="low",
                disable_response_storage=True,
                max_tokens=128,
                timeout=10,
            )
        self.assertEqual(fake_resp.encoding, "utf-8")
        self.assertEqual(text, clean_delta)

    def test_custom_gateway_ignores_home_env_openai_key(self) -> None:
        import os
        import tempfile
        from gradeforge.api_catalog import load_codex_runtime_profile

        with tempfile.TemporaryDirectory(prefix="gf_env_iso_") as tmp:
            fake_home = Path(tmp) / "home"
            fake_home.mkdir()
            (fake_home / ".env").write_text("OPENAI_API_KEY=sk-stale-home-env-key\n", encoding="utf-8")
            auth_missing = Path(tmp) / "auth.json"
            toml_custom = Path(tmp) / "config_custom.toml"
            toml_custom.write_text(
                'model = "gpt-6.1-terra"\nmodel_provider = "vsapi"\n[model_providers.vsapi]\nbase_url = "http://127.0.0.1:8317/v1"\nwire_api = "responses"\n',
                encoding="utf-8",
            )
            toml_openai = Path(tmp) / "config_openai.toml"
            toml_openai.write_text(
                'model = "gpt-6.1-terra"\nmodel_provider = "vsapi"\n[model_providers.vsapi]\nbase_url = "https://api.openai.com/v1"\nwire_api = "responses"\n',
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "CODEX_AUTH_FILE": str(auth_missing),
                    "CODEX_CONFIG_TOML": str(toml_custom),
                    "GRADEFORGE_IGNORE_BUNDLED_KEYS": "0",
                },
            ), patch.object(Path, "home", return_value=fake_home):
                prof_custom = load_codex_runtime_profile()
                self.assertEqual(prof_custom["apiKey"], "")
                self.assertEqual(prof_custom["baseUrl"], "http://127.0.0.1:8317/v1")
            with patch.dict(
                os.environ,
                {
                    "CODEX_AUTH_FILE": str(auth_missing),
                    "CODEX_CONFIG_TOML": str(toml_openai),
                    "GRADEFORGE_IGNORE_BUNDLED_KEYS": "0",
                },
            ), patch.object(Path, "home", return_value=fake_home):
                prof_openai = load_codex_runtime_profile()
                self.assertEqual(prof_openai["apiKey"], "sk-stale-home-env-key")

    def test_auto_scheme_multibatch_vsapi_attaches_images_and_parses_roman_outer(self) -> None:
        from gradeforge.auto_scheme import synthesize_autonomous_mark_scheme
        from gradeforge.auto_scheme_parser import extract_paper_problem_context
        from gradeforge.schemas import ExtractedDocument

        # Build 10 questions across 2 pages (>8 sub-questions => multiple batches)
        spatial_pages = [
            {
                "pageNumber": 1,
                "explicitMainQuestion": 5,
                "lines": [
                    {"text": "5. Item 5 Edexcel WMA13 · Q5", "x": 0.08, "y": 0.06, "w": 0.55, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "9 分 marks", "x": 0.78, "y": 0.06, "w": 0.14, "h": 0.02, "isPrintedQuestion": False, "ocrLayer": "margin_boilerplate"},
                    {"text": "(i) (a) Divide x^2 - 3x + 6 by x + 2 [2]", "x": 0.08, "y": 0.12, "w": 0.80, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(b) Hence find integral [3]", "x": 0.10, "y": 0.18, "w": 0.78, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(ii) Using algebraic integration [5]", "x": 0.08, "y": 0.24, "w": 0.80, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                ],
            },
            {
                "pageNumber": 2,
                "explicitMainQuestion": 7,
                "lines": [
                    {"text": "7. Item 7 Edexcel WMA13 · Q7", "x": 0.08, "y": 0.06, "w": 0.55, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(a) Show that dy/dx = 2 sqrt(3) [4]", "x": 0.08, "y": 0.12, "w": 0.80, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(b)", "x": 0.105, "y": 0.429, "w": 0.04, "h": 0.02, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                    {"text": "dy/dx = 2 sqrt(3)", "x": 0.45, "y": 0.43, "w": 0.20, "h": 0.02, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                    {"text": "[4]", "x": 0.88, "y": 0.464, "w": 0.05, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "margin_boilerplate"},
                ],
            },
        ]
        doc = ExtractedDocument(fileName="paper.pdf", role="student_script", text="paper", pageCount=2, charCount=5, wordCount=1)
        ctx = extract_paper_problem_context(None, [doc], spatial_pages=spatial_pages)
        by_q = {q["questionNumber"]: q["printedMarks"] for q in ctx["parsedQuestions"]}
        self.assertEqual(by_q.get("5(I)(A)"), 2.0)
        self.assertEqual(by_q.get("5(I)(B)"), 3.0)
        self.assertEqual(by_q.get("5(II)"), 5.0)
        self.assertEqual(by_q.get("7(A)"), 4.0)
        self.assertEqual(by_q.get("7(B)"), 4.0)
        self.assertEqual(ctx["mainTotals"].get("5"), 9.0)

        # Verify multi-batch vsapi scheme synthesis attaches page images on EVERY batch
        from PIL import Image
        img_bytes = encode_pil_png(Image.new("RGB", (60, 80), (255, 255, 255)))
        multi_pages = [
            {
                "pageNumber": p_idx + 1,
                "explicitMainQuestion": p_idx + 1,
                "lines": [
                    {"text": f"{p_idx + 1}. Question {p_idx + 1}", "x": 0.08, "y": 0.06, "w": 0.5, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(a) Part a [2]", "x": 0.08, "y": 0.12, "w": 0.7, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(b) Part b [3]", "x": 0.08, "y": 0.18, "w": 0.7, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                    {"text": "(c) Part c [2]", "x": 0.08, "y": 0.24, "w": 0.7, "h": 0.02, "isPrintedQuestion": True, "ocrLayer": "printed_question"},
                ],
            }
            for p_idx in range(4)
        ]
        seen_image_counts: list[int] = []

        def _fake_api(prompt: str, **kwargs: object) -> tuple[str, dict]:
            imgs = kwargs.get("images") or []
            seen_image_counts.append(len(imgs))  # type: ignore[arg-type]
            return json.dumps({"examBoard": "Edexcel", "questions": []}), {}

        synthesize_autonomous_mark_scheme(
            question_paper_doc=None,
            student_documents=[doc],
            spatial_pages=multi_pages,
            page_images=[img_bytes] * 4,
            model="vsapi",
            provider_chooser=lambda _m: {"provider": "vsapi", "model": "gpt-6.1-terra", "mode": "api", "configured": True},
            api_caller=_fake_api,
        )
        self.assertGreaterEqual(len(seen_image_counts), 2)
        self.assertTrue(all(cnt > 0 for cnt in seen_image_counts), f"Expected images on every batch, got {seen_image_counts}")

    def test_dotted_subpart_heading_and_false_blank_guard(self) -> None:
        from PIL import Image
        from gradeforge.handwriting_ocr import transcribe_handwritten_pages_multimodal
        from gradeforge.rubric_mapping import match_contextual_question_heading
        from gradeforge.rubric_patterns import question_heading_regex
        from gradeforge.schemas import RubricItem

        norm_map = {"6a": "6(A)", "6b": "6(B)"}
        explicit = [(k, v, question_heading_regex(v)) for k, v in norm_map.items()]
        hit, cur_m, cur_a = match_contextual_question_heading(
            ".b) H_max = 13.5 + 1.6 = 15.1",
            explicit_patterns=explicit,
            norm_to_canonical=norm_map,
            main_groups={"6"},
            current_main="6",
            current_alpha="a",
            main_is_explicit=True,
        )
        self.assertEqual(hit, "6b")
        self.assertEqual(cur_m, "6")
        self.assertEqual(cur_a, "b")

        img_bytes = encode_pil_png(Image.new("RGB", (100, 140), (255, 255, 255)))
        pages_meta = [
            {
                "pageNumber": 6,
                "explicitMainQuestion": 6,
                "hasHandwritingOverlay": True,
                "topPrintedCutoffY": 0.65,
                "pngBytes": img_bytes,
                "lines": [
                    {"text": ".b) H_max = 13.5 + 1.6 = 15.1", "x": 0.08, "y": 0.79, "w": 0.4, "h": 0.02, "isPrintedQuestion": False, "ocrLayer": "student_answer"},
                ],
            }
        ]
        rubric = [
            RubricItem(questionNumber="6(A)", maxQuestionMarks=3.0, criteria="Part a"),
            RubricItem(questionNumber="6(B)", maxQuestionMarks=3.0, criteria="Part b"),
        ]

        def _fake_vlm(_prompt: str, **_kwargs: object) -> tuple[str, dict]:
            payload = {
                "segments": [
                    {"page": 6, "questionNumber": "6(A)", "isBlank": False, "transcription": "H = 13.5"},
                    {"page": 6, "questionNumber": "6(B)", "isBlank": True, "crossedOutText": [], "transcription": ""},
                ]
            }
            return json.dumps(payload), {}

        _mapped, tel = transcribe_handwritten_pages_multimodal(
            pages_meta=pages_meta,
            rubric=rubric,
            subject="Mathematics",
            effort="low",
            api_caller=_fake_vlm,
            parse_json_fn=json.loads,
        )
        self.assertNotIn("6(B)", tel.get("explicitlyBlankQuestions") or [])

    def test_sympy_trig_high_multiple_angle_does_not_hang(self) -> None:
        import time
        from gradeforge.symbolic_verifier import verify_mathematical_equivalence

        t0 = time.perf_counter()
        res = verify_mathematical_equivalence("12 - sqrt(109)*cos(30*t + 16.70)", "10*cos(theta) - 3*sin(theta)")
        elapsed = time.perf_counter() - t0
        self.assertIs(res.equivalent, False)
        self.assertLess(elapsed, 0.5)


if __name__ == "__main__":
    unittest.main()
