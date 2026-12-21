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
        self.assertEqual(gradeforge.__version__, "5.5.6")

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


if __name__ == "__main__":
    unittest.main()
