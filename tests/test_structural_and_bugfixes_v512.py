# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import asyncio
import io
import json
import math
import shutil
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from gradeforge import api_config, config, db, server, storage, telemetry, workflow
from gradeforge.batch import _unpack_student_zip
from gradeforge.utils import approx_tokens

REPO_ROOT = Path(__file__).resolve().parents[1]


def _asgi_multipart_or_json(
    method: str,
    path: str,
    *,
    body: bytes = b"",
    content_type: str = "application/json",
    query_string: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    async def _call() -> tuple[int, dict[str, str], bytes]:
        headers = [(b"host", b"127.0.0.1:8765")]
        if body:
            headers.append((b"content-type", content_type.encode("latin-1")))
            headers.append((b"content-length", str(len(body)).encode("ascii")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query_string,
            "headers": headers,
            "client": ("127.0.0.1", 52100),
            "server": ("127.0.0.1", 8765),
        }
        sent = False
        status_code = 500
        resp_headers: dict[str, str] = {}
        chunks: list[bytes] = []

        async def receive() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(msg: dict) -> None:
            nonlocal status_code, resp_headers
            if msg["type"] == "http.response.start":
                status_code = int(msg["status"])
                resp_headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in (msg.get("headers") or [])
                }
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        await server.app(scope, receive, send)
        return status_code, resp_headers, b"".join(chunks)

    return asyncio.run(_call())


def _build_multipart_body(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, str, bytes]],
) -> tuple[str, bytes]:
    boundary = "----GradeForgeTestBoundary9f8e7d6c"
    buf = bytearray()
    for name, val in fields:
        buf.extend(f"--{boundary}\r\n".encode())
        buf.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        buf.extend(val.encode("utf-8"))
        buf.extend(b"\r\n")
    for field_name, filename, mime, payload in files:
        buf.extend(f"--{boundary}\r\n".encode())
        buf.extend(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode()
        )
        buf.extend(f"Content-Type: {mime}\r\n\r\n".encode())
        buf.extend(payload)
        buf.extend(b"\r\n")
    buf.extend(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", bytes(buf)


class StructuralAndBugfixRegressionTests(unittest.TestCase):
    def test_decomposed_monolith_line_budgets(self) -> None:
        pkg_dir = REPO_ROOT / "gradeforge"
        self.assertLessEqual(len((pkg_dir / "reports.py").read_text(encoding="utf-8").splitlines()), 250)
        for mod_name in (
            "reports_common.py",
            "reports_html.py",
            "reports_pdf.py",
            "reports_docx.py",
            "api_catalog.py",
            "api_providers.py",
            "extraction.py",
            "extraction_pdf_math.py",
            "ocr_enhance.py",
            "ocr_apple_vision.py",
            "ocr_strikethrough.py",
            "chem_visual_scanner.py",
            "chem_analyzers.py",
            "chem_rubric_scorer.py",
            "gen_orchestrator.py",
        ):
            lines = len((pkg_dir / mod_name).read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(lines, 1600, f"{mod_name} exceeded 1,600 lines ({lines})")

        for py_file in sorted(pkg_dir.glob("*.py")):
            lines = len(py_file.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(lines, 1815, f"{py_file.name} exceeded 1,815-line package cap ({lines})")

    def test_blank_max_marks_and_teacher_paper_for_marking_succeed(self) -> None:
        captured: dict = {}

        def _fake_run_marking(uploads, subject, max_marks, *args, **kwargs):
            captured["max_marks"] = max_marks
            captured["teacher_uploads"] = kwargs.get("teacher_uploads") or []
            from gradeforge.schemas import MarkingResult

            return MarkingResult(
                totalAwarded=8.0,
                maxMarks=max_marks,
                breakdown=[],
                overallFeedback="OK",
                engine="deepseek-deepseek-flash-precision-v3",
            )

        ctype, body = _build_multipart_body(
            fields=[
                ("subject", "Physics"),
                ("studentName", "Lin"),
                ("paperTitle", "Unit 1"),
                ("maxMarks", ""),
            ],
            files=[
                ("studentPaper", "student.txt", "text/plain", b"1(a) F = ma = 12 N"),
                ("markScheme", "scheme.txt", "text/plain", b"1(a) 12 N [2]"),
                ("teacherPaperForMarking", "teacher_ref.txt", "text/plain", b"1(a) Deduct 1 mark if missing unit N."),
            ],
        )
        with patch.object(server, "_run_marking", side_effect=_fake_run_marking):
            status, _hdrs, raw = _asgi_multipart_or_json("POST", "/api/mark-paper-sync", body=body, content_type=ctype)
        self.assertEqual(status, 200, raw.decode("utf-8", errors="replace"))
        self.assertEqual(captured["max_marks"], 100.0)
        self.assertEqual(len(captured["teacher_uploads"]), 1)
        self.assertEqual(captured["teacher_uploads"][0].file_name, "teacher_ref.txt")

    def test_learn_heuristics_alias_returns_added_and_heuristics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_db = Path(tmp) / "heur.db"
            temp_heur = storage.SqliteListStore("heuristics", db_path=tmp_db)
            ctype, body = _build_multipart_body(
                fields=[("subject", "Chemistry")],
                files=[
                    (
                        "teacherPaper",
                        "marked.txt",
                        "text/plain",
                        b"Q1: Student lost 1 mark because state symbols (aq) and (s) were omitted.",
                    )
                ],
            )
            with patch.object(server, "heuristics_store", temp_heur):
                status, _hdrs, raw = _asgi_multipart_or_json(
                    "POST", "/api/learn-heuristics", body=body, content_type=ctype
                )
            self.assertEqual(status, 200, raw.decode("utf-8", errors="replace"))
            payload = json.loads(raw.decode("utf-8"))
            self.assertIn("heuristics", payload)
            self.assertIn("added", payload)
            self.assertEqual(len(payload["heuristics"]), len(payload["added"]))

    def test_history_override_recomputes_confidence_and_clears_human_revision_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_db = Path(tmp) / "hist.db"
            temp_hist = storage.SqliteListStore("history", db_path=tmp_db)
            created = temp_hist.prepend(
                {
                    "studentName": "Maya",
                    "paperTitle": "Mechanics",
                    "subject": "Mathematics",
                    "awardedMarks": 2.0,
                    "totalAwarded": 2.0,
                    "maxMarks": 4.0,
                    "engine": "deepseek-deepseek-flash-precision-v3",
                    "overallConfidence": 0.62,
                    "confidenceLevel": "low",
                    "definitelyNeedsHumanRevision": True,
                    "needsReview": True,
                    "humanRevisionWarnings": ["Q1 (2/4, 62% confidence): low marking confidence (62%)"],
                    "warnings": [],
                    "breakdown": [
                        {
                            "questionNumber": "1",
                            "marks": 2.0,
                            "maxQuestionMarks": 4.0,
                            "confidence": 0.62,
                            "reviewFlag": True,
                            "reviewReasons": ["low marking confidence (62%)"],
                        }
                    ],
                },
                prefix="history",
            )
            hid = created["id"]
            override_body = json.dumps(
                {
                    "awardedMarks": 3.5,
                    "maxMarks": 4.0,
                    "breakdown": [
                        {
                            "questionNumber": "1",
                            "marks": 3.5,
                            "maxQuestionMarks": 4.0,
                            "confidence": 0.62,
                            "reviewFlag": True,
                            "teacherOverride": True,
                        }
                    ],
                }
            ).encode("utf-8")
            with patch.object(server, "history_store", temp_hist):
                status, _hdrs, raw = _asgi_multipart_or_json(
                    "PUT", f"/api/history/{hid}", body=override_body, content_type="application/json"
                )
            self.assertEqual(status, 200, raw.decode("utf-8", errors="replace"))
            updated = json.loads(raw.decode("utf-8"))
            self.assertFalse(updated["definitelyNeedsHumanRevision"])
            self.assertFalse(updated["needsReview"])
            self.assertGreaterEqual(updated["overallConfidence"], 0.95)
            summaries = temp_hist.read_summaries()
            self.assertFalse(summaries[0]["definitelyNeedsHumanRevision"])

    def test_anthropic_call_records_token_usage_and_cost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "api_config.json"
            db_path = tmp_path / "metrics.db"
            fake_resp = MagicMock()
            fake_resp.status_code = 200
            fake_resp.json.return_value = {
                "content": [{"type": "text", "text": "OK"}],
                "usage": {"input_tokens": 1200, "output_tokens": 300},
            }
            with (
                patch("gradeforge.api_config.API_CONFIG_FILE", cfg_path),
                patch.object(config, "DB_FILE", db_path),
                patch.dict("os.environ", {"GRADEFORGE_IGNORE_BUNDLED_KEYS": "1"}, clear=False),
                patch("gradeforge.api_config._post_json", return_value=fake_resp),
            ):
                db.ensure_database(db_path)
                api_config.save_api_config(
                    {
                        "provider": "anthropic",
                        "model": "claude-sonnet-4-20250514",
                        "baseUrl": "https://api.anthropic.com/v1",
                        "apiKey": "sk-ant-test-1234567890",
                    }
                )
                reply, meta = api_config.call_api_chat(
                    "Grade Q1",
                    system_prompt="Chief Examiner",
                    max_tokens=256,
                )
                self.assertEqual(reply, "OK")
                self.assertEqual(meta["usage"]["inputTokens"], 1200)
                self.assertEqual(meta["usage"]["outputTokens"], 300)
                self.assertGreater(meta["estimatedCostUsd"], 0.0)
                summary = telemetry.summarize_provider_metrics(db_path=db_path)
                self.assertEqual(summary["totals"]["totalTokens"], 1500)

    def test_save_raw_api_config_empty_key_does_not_wipe_other_provider_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "api_config.json"
            with (
                patch("gradeforge.api_config.API_CONFIG_FILE", cfg_path),
                patch.dict("os.environ", {"GRADEFORGE_IGNORE_BUNDLED_KEYS": "1"}, clear=False),
            ):
                api_config.save_api_config(
                    {
                        "provider": "local_vlm",
                        "model": "qwen3-vl-2b",
                        "providerKeys": {"deepseek": "sk-ds-vault-99998888"},
                    }
                )
                masked_before = api_config.masked_api_config()
                self.assertTrue(masked_before["deepseekKeySet"])
                raw_obj = json.loads(masked_before["rawConfigMasked"])
                self.assertEqual(raw_obj["apiKey"], "")
                raw_obj["temperature"] = 0.2
                after_raw = api_config.save_raw_api_config(json.dumps(raw_obj))
                self.assertTrue(after_raw["deepseekKeySet"])
                loaded = api_config.load_api_config()
                self.assertEqual(loaded["providerKeys"].get("deepseek"), "sk-ds-vault-99998888")

    def test_unpack_student_zip_rejects_oversized_zip_member(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Alice/paper.txt", b"A" * (2 * 1024 * 1024))
        with patch("gradeforge.batch.MAX_UPLOAD_MB", 1):
            with self.assertRaises(ValueError):
                _unpack_student_zip(buf.getvalue())

    def test_prune_old_page_assets_protects_active_history_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            assets_dir = tmp_root / "page_assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            hist_db = tmp_root / "hist.db"
            temp_hist = storage.SqliteListStore("history", db_path=hist_db)

            d_protected = assets_dir / "pages_saved01"
            d_old_unreferenced = assets_dir / "pages_orphan02"
            d_newest = assets_dir / "pages_recent03"
            for idx, d in enumerate((d_protected, d_old_unreferenced, d_newest)):
                d.mkdir()
                (d / "page_1.png").write_bytes(b"PNG")
                ts = time.time() - (300 - idx * 100)
                import os

                os.utime(d, (ts, ts))

            temp_hist.prepend(
                {
                    "studentName": "Protected Student",
                    "scriptPages": [{"pageNumber": 1, "imageUrl": "/api/page-assets/pages_saved01/page_1.png"}],
                },
                prefix="history",
            )
            with (
                patch.object(workflow, "PAGE_ASSETS_DIR", assets_dir),
                patch.object(workflow, "history_store", temp_hist),
            ):
                workflow._prune_old_page_assets(max_sessions=2)

            self.assertTrue(d_protected.exists(), "Active history page-asset session must not be pruned")
            self.assertTrue(d_newest.exists())
            self.assertFalse(d_old_unreferenced.exists(), "Unreferenced oldest session should be pruned")

    def test_approx_tokens_matches_reference_formula(self) -> None:
        samples = [
            "",
            "   ",
            "Calculate the derivative of f(x) = 3x^2 + 2x - 5.",
            "第1题：求函数 f(x) = sin(2x) + π/4 的最小正周期与单调区间。",
            "2Na + 2H₂O → 2NaOH + H₂↑ ; ΔH = −368 kJ·mol⁻¹",
        ]
        for s in samples:
            norm = s.strip()
            expected = (
                0
                if not norm
                else max(
                    1,
                    math.ceil(
                        sum(1 for c in norm if ord(c) < 128) / 4
                        + (len(norm) - sum(1 for c in norm if ord(c) < 128)) / 1.8
                    ),
                )
            )
            self.assertEqual(approx_tokens(s), expected)

    def test_frontend_reasoning_selector_and_evidence_highlighter_invariants(self) -> None:
        jobs_js = (REPO_ROOT / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        # Extract renderApiConfigForm body and ensure #precReasoningEffort is never overwritten by cfg.reasoningEffort
        start = jobs_js.index("function renderApiConfigForm(cfg)")
        end = jobs_js.index("async function refreshLocalModels()", start)
        self.assertNotIn("#precReasoningEffort", jobs_js[start:end])

        hist_js = (REPO_ROOT / "ui" / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")
        node_script = (
            f"{hist_js}\n"
            'const out = highlightEvidenceInText(\'Student wrote class="A" & mark=5\', ["class", "mark", "ev-hit"]);\n'
            'const errMsg = formatApiErrorDetail([{loc: ["body", "maxMarks"], msg: "Input should be a valid number"}], "HTTP 422");\n'
            "console.log(JSON.stringify({ out, errMsg }));\n"
        )
        completed = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
        parsed = json.loads(completed.stdout.strip())
        self.assertEqual(
            parsed["out"],
            'Student wrote <mark class="ev-hit">class</mark>=&quot;A&quot; &amp; <mark class="ev-hit">mark</mark>=5',
        )
        self.assertEqual(parsed["errMsg"], "maxMarks: Input should be a valid number")

    def test_precision_options_single_pass_hybrid_defaults(self) -> None:
        from gradeforge.schemas import PrecisionOptions

        opts = PrecisionOptions()
        self.assertEqual(opts.reasoningEffort, "medium")
        self.assertEqual(opts.microModerationMode, "auto_uncertain")
        self.assertFalse(opts.enableDoublePassModeration)
        self.assertTrue(opts.multimodalPageGrading)
        self.assertTrue(opts.sendImagesToCloudAi)
        self.assertFalse(opts.onDeviceOnlyOcr)

    def test_orchestrator_inferred_page_locks_and_dedup_failover_warnings(self) -> None:
        from gradeforge.generative_ai import grade_with_gpt_precision
        from gradeforge.precision import decompose_rubric_item
        from gradeforge.rubric import grade_with_rules
        from gradeforge.schemas import ExtractedDocument, PrecisionOptions, RubricItem

        st_text = "Q1: Log model N = ab^t\n\n2(a): sec(theta) = 5"
        ms_text = "Q1: Log model N = ab^t. 2 marks\nQ2(a): Trigonometric identities sec(theta) = 5. 2 marks"
        st_doc = ExtractedDocument(role="student_paper", fileName="script.pdf", text=st_text)
        ms_doc = ExtractedDocument(role="mark_scheme", fileName="ms.pdf", text=ms_text)
        r1 = decompose_rubric_item(RubricItem(questionNumber="1", maxQuestionMarks=2.0, criteria="M1 log model, A1 constants", questionStem="Use logarithmic model subscribers N = ab^t."))
        r2 = decompose_rubric_item(RubricItem(questionNumber="2(a)", maxQuestionMarks=2.0, criteria="M1 trigonometric identities differentiate, A1 sec(theta) = 5", questionStem="(a) Differentiate sin(theta) and use trigonometric identities to find sec(theta). [2]"))
        verifier = grade_with_rules(student_documents=[st_doc], mark_scheme_document=ms_doc, marker_specs_document=None, max_marks=4.0)

        pages_meta = [
            {"pageNumber": 1, "globalIndex": 1, "fileName": "p1", "pngBytes": b"\x89PNG\r\n\x1a\n", "explicitMainQuestion": 1, "pageText": "Question 1\nUse logarithmic model subscribers N = ab^t"},
            {
                "pageNumber": 2,
                "globalIndex": 2,
                "fileName": "p2",
                "pngBytes": b"\x89PNG\r\n\x1a\n",
                "lines": [{"text": "(a) Differentiate sin(theta) and use trigonometric identities to find sec(theta) [2]", "x": 0.1, "y": 0.12, "w": 0.7, "h": 0.04, "isPrintedPrompt": True}],
                "pageText": "(a) Differentiate sin(theta) and use trigonometric identities to find sec(theta) [2]\nsec(theta) = 5",
            },
        ]

        def _fake_caller(_prompt: str, **_kw: object) -> tuple[str, dict]:
            return (
                json.dumps(
                    {
                        "breakdown": [
                            {"questionNumber": "1", "marks": 2.0, "confidence": 0.95, "pointLedger": [{"pointId": "P1", "awardedMarks": 2.0, "maxMarks": 2.0, "status": "awarded", "verbatimQuote": "N = ab^t"}]},
                            {"questionNumber": "2(a)", "marks": 2.0, "confidence": 0.95, "pointLedger": [{"pointId": "P1", "awardedMarks": 2.0, "maxMarks": 2.0, "status": "awarded", "verbatimQuote": "sec(theta) = 5"}]},
                        ]
                    }
                ),
                {"provider": "gemini", "model": "gemini-3.8-flash", "failoverFrom": "deepseek:deepseek-flash", "usage": {"inputTokens": 100, "outputTokens": 50}},
            )

        with patch("gradeforge.gen_orchestrator.route_and_verify_student_answers_with_ai", side_effect=AssertionError("Router should be skipped when inferredMainQuestion locks all pages")):
            res = grade_with_gpt_precision(
                student_documents=[st_doc],
                mark_scheme_document=ms_doc,
                student_pages_meta=pages_meta,
                precomputed_rubric=[r1, r2],
                max_marks=4.0,
                expected_total_score=None,
                subject="Mathematics",
                heuristics=[],
                provider={"provider": "deepseek", "model": "deepseek-flash", "wireApi": "chat_completions"},
                manual_context="",
                report_language="en",
                precision_options=PrecisionOptions(),
                verifier_result=verifier,
                base_warnings=[],
                api_caller=_fake_caller,
            )
        self.assertTrue(res.audit["answerRouting"]["deterministicPageLocksUsed"])
        failover_warns = [w for w in res.warnings if "deepseek:deepseek-flash" in w]
        self.assertEqual(len(failover_warns), 1, f"Expected single deduplicated failover warning, got: {res.warnings}")

    def test_sympy_safety_matrices_and_multiroot_cso_gate(self) -> None:
        from gradeforge.schemas import PointDecision
        from gradeforge.symbolic_verifier import (
            enforce_cso_proof_gate,
            parse_math_expression,
            verify_mathematical_equivalence,
        )

        # Ragged & singular LaTeX matrices + builtin token safety
        for bad_expr in (
            r"\begin{pmatrix} 10 & 31 & 11 \\ a-4 & 4a-10 \end{pmatrix}",
            r"\begin{pmatrix} 2 & 4 \\ 1 & 2 \end{pmatrix}^{-1}",
            "format",
            "list",
            "__import__('os')",
        ):
            eq_res = verify_mathematical_equivalence(bad_expr, "x + 1")
            self.assertIn(eq_res.equivalent, (None, False))

        self.assertIsNone(parse_math_expression("__import__('os')"))
        self.assertTrue(verify_mathematical_equivalence("2*(x+1)", "2x+2").equivalent)

        # Multi-root equations on one line must NOT trigger false cso revocation
        ledger_ok = [
            PointDecision(pointId="A1", markCode="A1*", markType="A", requirement="theta values", status="awarded", awardedMarks=1.0, maxMarks=1.0, verbatimQuote="0.101, 1.47")
        ]
        note_ok = enforce_cso_proof_gate(
            ledger_ok,
            student_evidence="$\\csc 2\\theta = 5$ $\\csc 2\\theta = -2/3$\ncsc 2θ = 5, csc 2θ = -2/3",
            question_stem="Solve the equation, showing all working.",
            rubric_criteria="A1* cso final values",
            q_num="7(B)",
            warnings=[],
        )
        self.assertIsNone(note_ok)
        self.assertEqual(ledger_ok[0].awardedMarks, 1.0)

        # Genuine false chained equality MUST still revoke A1* cso
        ledger_bad = [
            PointDecision(pointId="A1", markCode="A1*", markType="A", requirement="cso", status="awarded", awardedMarks=1.0, maxMarks=1.0)
        ]
        note_bad = enforce_cso_proof_gate(
            ledger_bad,
            student_evidence="2x + 1 = 2x + 5 = 7",
            question_stem="Prove the identity.",
            rubric_criteria="A1 cso",
            q_num="9",
            warnings=[],
        )
        self.assertIsNotNone(note_bad)
        self.assertEqual(ledger_bad[0].awardedMarks, 0.0)

    def test_json_repair_handles_unescaped_inner_quotes_and_missing_commas(self) -> None:
        from gradeforge.gen_json_repair import parse_json_object

        broken = (
            '{\n'
            '  "breakdown": [\n'
            '    {\n'
            '      "questionNumber": "3(B)"\n'
            '      "marks": 2\n'
            '      "reasoning": "Student stated "dynamic" equilibrium correctly",\n'
            '      "verbatimQuote": "rate equals "forward" reaction"\n'
            '      "confidence": 0.95\n'
            '    }\n'
            '  ]\n'
            '}'
        )
        parsed = parse_json_object(broken)
        self.assertEqual(len(parsed["breakdown"]), 1)
        row = parsed["breakdown"][0]
        self.assertEqual(row["questionNumber"], "3(B)")
        self.assertEqual(row["marks"], 2)
        self.assertIn('"dynamic"', row["reasoning"])
        self.assertEqual(row["confidence"], 0.95)

    def test_benign_pipeline_warnings_do_not_trigger_human_revision(self) -> None:
        from gradeforge.precision_finalize import evaluate_marking_confidence_and_revision
        from gradeforge.schemas import BreakdownItem

        bd = [
            BreakdownItem(questionNumber="1(a)", marks=3.0, maxQuestionMarks=3.0, confidence=0.96, reviewFlag=False, reasoning="Full marks."),
        ]
        benign_summary = evaluate_marking_confidence_and_revision(
            breakdown=bd,
            warnings=[
                "page1.jpg: Split two-page open booklet spread into Left & Right pages for full-resolution OCR.",
                "page1.jpg: OCR selected a 90 degree rotation for the clearest reading order.",
                "Selected model kimi:kimi-k2.6 was temporarily busy/unavailable; completed via gemini:gemini-3.5-flash-lite.",
                "Q1(a): aligned question score (3/3) with atomic point-ledger sum (3).",
                "Report-writing AI failed; marker-engine report text was used instead: HTTP 429",
            ],
            engine="deepseek-deepseek-flash-precision-v3",
        )
        self.assertFalse(benign_summary["definitelyNeedsHumanRevision"])
        self.assertEqual(benign_summary["humanRevisionWarnings"], [])

        actionable_summary = evaluate_marking_confidence_and_revision(
            breakdown=bd,
            warnings=["Q1(b): 2 quoted snippet(s) could not be verified verbatim against OCR text."],
            engine="deepseek-deepseek-flash-precision-v3",
        )
        self.assertTrue(actionable_summary["definitelyNeedsHumanRevision"])

    def test_deepseek_circuit_breaker_and_mtmd_cli_context(self) -> None:
        from gradeforge.local_vlm import LocalVLMRuntimeManager

        with api_config._KIMI_STATE_LOCK:
            prev_until = api_config._DEEPSEEK_SUSPENDED_UNTIL
            prev_reason = api_config._DEEPSEEK_SUSPENDED_REASON
        try:
            with api_config._KIMI_STATE_LOCK:
                api_config._DEEPSEEK_SUSPENDED_UNTIL = time.monotonic() + 300.0
                api_config._DEEPSEEK_SUSPENDED_REASON = "HTTP 402: Insufficient Balance"

            orig_post = api_config._post_json
            with (
                patch.object(api_config, "_post_json", side_effect=AssertionError("Suspended deepseek must not be posted")) as p_mock,
                patch("gradeforge.api_config.resolve_provider_profile", return_value={"provider": "deepseek", "model": "deepseek-flash", "apiKey": "sk-test", "baseUrl": "https://api.deepseek.com/v1"}),
            ):
                p_mock.__module__ = api_config.__name__
                fo = api_config._attempt_provider_failover(
                    ("deepseek",),
                    system_prompt="s",
                    prompt="p",
                    temperature=0.0,
                    max_tokens=100,
                    timeout=30,
                    expect_json=False,
                    images=None,
                    fallback_source="test",
                )
            self.assertIsNone(fo)
            self.assertIsNotNone(orig_post)
        finally:
            with api_config._KIMI_STATE_LOCK:
                api_config._DEEPSEEK_SUSPENDED_UNTIL = prev_until
                api_config._DEEPSEEK_SUSPENDED_REASON = prev_reason

        mgr = LocalVLMRuntimeManager()
        observed_cmds: list[list[str]] = []

        def _fake_run(cmd: list[str], **_kw: object) -> MagicMock:
            observed_cmds.append(list(cmd))
            m = MagicMock()
            m.returncode = 0
            m.stdout = '{"breakdown": []}'
            m.stderr = ""
            return m

        with (
            patch("gradeforge.local_vlm.resolve_llama_mtmd_cli_binary", return_value=Path("/opt/homebrew/bin/llama-mtmd-cli")),
            patch("gradeforge.local_vlm.seed_existing_local_models", return_value=[]),
            patch("gradeforge.local_vlm.get_profile_paths", return_value=(Path("/tmp/m.gguf"), Path("/tmp/mm.gguf"))),
            patch("gradeforge.local_vlm.resize_image_bytes_for_vlm", return_value=b"\xff\xd8\xff\xe0"),
            patch("gradeforge.local_vlm.subprocess.run", side_effect=_fake_run),
        ):
            mgr._chat_via_mtmd_cli(
                profile_id="qwen3-vl-2b",
                user_prompt="grade",
                system_prompt="json",
                images=[b"img"],
                max_tokens=900,
                expect_json=True,
                temperature=0.0,
                timeout_seconds=45,
                models_dir=None,
            )
        self.assertEqual(len(observed_cmds), 1)
        cmd = observed_cmds[0]
        self.assertIn("-c", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], "8192")
        self.assertIn("--image-max-tokens", cmd)
        self.assertEqual(cmd[cmd.index("--image-max-tokens") + 1], "1024")

    def test_spatial_layout_ui_strips_legacy_ocr_headers(self) -> None:
        sl_js = (REPO_ROOT / "ui" / "js" / "spatial_layout_ui.js").read_text(encoding="utf-8")
        node_script = (
            f"{sl_js}\n"
            'const out = extractScannedAnswerText({ scannedAnswer: "a) dy/dx = 18(3x-2)^5\\n[On-Device OCR]: [Shared Question 1 Working Zone — grade ONLY lines belonging to 1(a)]\\nextra line" });\n'
            'const out2 = extractScannedAnswerText({ scannedAnswer: "[Shared Question 2 Working Zone]: x = 7\\uf02b" });\n'
            "console.log(JSON.stringify({ out, out2 }));\n"
        )
        completed = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
        parsed = json.loads(completed.stdout.strip())
        self.assertEqual(parsed["out"], "a) dy/dx = 18(3x-2)^5")
        self.assertEqual(parsed["out2"], "x = 7")

    def test_rubric_inline_or_routes_and_single_letter_a1_preserve_full_budget(self) -> None:
        from gradeforge.precision import decompose_rubric_item
        from gradeforge.schemas import RubricItem

        # WFM02 Q1(B) shape: inline `; OR ;` equivalents inside A1 must NOT split M1+A1(2) off as Alt route
        item_wfm02 = RubricItem(
            questionNumber="1(B)",
            maxQuestionMarks=4.0,
            criteria=(
                "M1: int y cos^3 x dx\n"
                "A1: y cos^3 x = sin x (+c) o.e. ; OR ; y = sin x sec^3 x + c sec^3 x ; OR ; y = tan x sec^2 x + c sec^3 x\n"
                "M1+A1: => c = sqrt(2)/2 => y = tan x sec^2 x + (sqrt(2)/2) sec^3 x"
            ),
        )
        dec_wfm02 = decompose_rubric_item(item_wfm02)
        self.assertEqual(len(dec_wfm02.atomicPoints), 4)
        self.assertAlmostEqual(sum(pt.maxMarks for pt in dec_wfm02.atomicPoints), 4.0)

        # WFM01 Q8(C) 8-mark shape: M1 A1 M1+A1 M1 A1 DM1 A1 with inline '; or ;' alternatives
        item_wfm01 = RubricItem(
            questionNumber="8(C)",
            maxQuestionMarks=8.0,
            criteria=(
                "M1: 2y dy/dx = 8 => dy/dx = 8/(2y) ; or dx/dt = 2at, dy/dt = 2a\n"
                "A1: mT at P = 1/p ; or mT at Q = -p\n"
                "M1+A1: Eqn of tgt at P: y - 4p = (1/p)(x - 2p^2) ; or Eqn at Q\n"
                "M1: (1/p)(x - 2p^2) + 4p = -p(x - 2/p^2) - 4/p => x = ...\n"
                "A1: x = -2\n"
                "DM1: y = (1/p)(-2) + 2p\n"
                "A1: y = 2p - 2/p"
            ),
        )
        dec_wfm01 = decompose_rubric_item(item_wfm01)
        self.assertEqual(len(dec_wfm01.atomicPoints), 8)
        self.assertAlmostEqual(sum(pt.maxMarks for pt in dec_wfm01.atomicPoints), 8.0)

        # WMA13 Q5(B) & Q6(C) single-letter algebraic A1FT / A1 retention
        item_wma_ft = RubricItem(
            questionNumber="5(B)",
            maxQuestionMarks=3.0,
            criteria="B1: x = 0\nM1: 1 - ln(x^2 + k) = 0 => x^2 = e - k\nA1FT: x= ± ; e−k",
        )
        dec_wma_ft = decompose_rubric_item(item_wma_ft)
        self.assertAlmostEqual(sum(pt.maxMarks for pt in dec_wma_ft.atomicPoints), 3.0)
        self.assertTrue(any("A1" in (pt.markCode or "").upper() for pt in dec_wma_ft.atomicPoints))

        item_wma_short = RubricItem(
            questionNumber="6(C)",
            maxQuestionMarks=3.0,
            criteria="M1: (x^2 + 5)^2 + 5 = 126 => x^2 + 5 = 121\nDM1: x^2 = 6 => x = +- sqrt(6)\nA1: =>x= ±",
        )
        dec_wma_short = decompose_rubric_item(item_wma_short)
        self.assertAlmostEqual(sum(pt.maxMarks for pt in dec_wma_short.atomicPoints), 3.0)

    def test_rubric_parser_caie_multiline_marks_and_dotted_subparts(self) -> None:
        from gradeforge.mark_budget import reconcile_roman_subpart_mark_hierarchy
        from gradeforge.rubric import parse_rubric

        # 1) CAIE 1000/25.0 non-boilerplate + multi-row '| ... | 1' accumulation + orphan 1(c) non-folding
        caie_ms = "\n".join(
            [
                "Maximum Mark: 10",
                "Question | Answer | Marks",
                "1(a) | 1s2 2s2 2p6 | 1",
                "1(c) | mass of an atom of an isotope | 1",
                "| compared to 1/12 mass of C-12 atom | 1",
                "1(c)(ii) | 1000 / 25.0 * 0.00329 = 0.132 | 1",
                "| M2 second step | 1",
                "3(a)(ii) | M1 I2 in 25.0 cm3 0.00658 / 2 ; M2 0.00329 * 1000 / 25.0 | 2",
                "4(a)(i) | * step1 ; * step2 ; * step3 | 1",
                "| | 1",
                "| | 1",
            ]
        )
        parsed = parse_rubric(caie_ms, 10.0)
        by_q = {it.questionNumber: it for it in parsed}
        self.assertIn("1(C)", by_q)
        self.assertIn("1(C)(II)", by_q)
        self.assertIn("3(A)(II)", by_q)
        self.assertEqual(by_q["1(C)"].maxQuestionMarks, 2.0)
        self.assertEqual(by_q["1(C)(II)"].maxQuestionMarks, 2.0)
        self.assertEqual(by_q["4(A)(I)"].maxQuestionMarks, 3.0)
        # Ensure empty-answer continuation row did not leak literal '1' into 4(a)(i) criteria
        self.assertNotIn("\n1", by_q["4(A)(I)"].criteria)
        reconciled = reconcile_roman_subpart_mark_hierarchy(parsed, declared_paper_max=10.0)
        self.assertAlmostEqual(sum(x.maxQuestionMarks for x in reconciled), 10.0)

        # 2) Edexcel WDM01 shape: dotted '2.(a)(i)', unspaced 'M1 A1 A1(3)', and 'B1 ; B1dep (2)'
        wdm_ms = "\n".join(
            [
                "Question ; Number | Scheme | Marks",
                "2.(a)(i) | Compare first and second values | M1 ; A1",
                "(a)(ii) | List length 1 or no swaps pass | B1 B1 (4)",
                "(b) | Max 3 passes | B1 ; B1dep (2)",
                "(d) | Bin 1: 3.2 0.7 | M1 A1 A1(3)",
            ]
        )
        wdm_parsed = parse_rubric(wdm_ms, 9.0)
        wdm_q = {it.questionNumber: it for it in wdm_parsed}
        self.assertIn("2(A)(I)", wdm_q)
        self.assertIn("2(A)(II)", wdm_q)
        self.assertEqual(wdm_q["2(B)"].maxQuestionMarks, 2.0)
        self.assertEqual(wdm_q["2(D)"].maxQuestionMarks, 3.0)

    def test_report_html_unwraps_revoked_and_preserves_png_export_contracts(self) -> None:
        from PIL import Image

        from gradeforge.config import PAGE_ASSETS_DIR
        from gradeforge.reports import build_docx_report, build_report_html

        session_dir = PAGE_ASSETS_DIR / "test_v512_report_revoked"
        session_dir.mkdir(parents=True, exist_ok=True)
        try:
            img = Image.new("RGB", (900, 1200), (255, 255, 255))
            img.save(session_dir / "page_1.png", format="PNG")
            res = {
                "subject": "Mathematics",
                "totalAwarded": 1.0,
                "maxMarks": 2.0,
                "overallConfidence": 0.9,
                "scriptPages": [
                    {
                        "pageNumber": 1,
                        "fileName": "script.pdf",
                        "width": 900,
                        "height": 1200,
                        "imageUrl": "/api/page-assets/test_v512_report_revoked/page_1.png",
                    }
                ],
                "breakdown": [
                    {
                        "questionNumber": "1",
                        "marks": 1.0,
                        "maxQuestionMarks": 2.0,
                        "confidence": 0.9,
                        "scannedAnswer": "x = 2",
                        "reasoning": "Missing y = 3.",
                        "anchorPage": 1,
                        "anchorY": 0.3,
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "B1", "requirement": "x = 2", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {
                                "pointId": "P2",
                                "markCode": "A1",
                                "requirement": "y = 3",
                                "maxMarks": 1.0,
                                "awardedMarks": 0.0,
                                "status": "not_awarded",
                                "rationale": "Wrong sign [Revoked: SymPy difference != 0]",
                            },
                        ],
                    }
                ],
            }
            html_out = build_report_html(res, student_name="Alex", paper_title="Test", report_language="en")
            self.assertNotIn("[Revoked:", html_out)
            self.assertIn("SymPy difference != 0", html_out)
            self.assertIn("data:image/png;base64,", html_out)

            docx_bytes = build_docx_report(res, student_name="Alex", paper_title="Test", report_language="en")
            with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
                self.assertIn("word/media/script_page_1.png", zf.namelist())
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                self.assertNotIn("[Revoked:", doc_xml)
        finally:
            shutil.rmtree(session_dir, ignore_errors=True)

    def test_batch_csv_sanitizes_formula_injection_but_keeps_numeric_negatives(self) -> None:
        from gradeforge.batch import build_batch_csv

        csv_bytes = build_batch_csv(
            {
                "paperTitle": "Algebra Test",
                "summary": {
                    "completedCount": 1,
                    "meanMarks": -2.5,
                    "maxMarks": 10,
                    "meanPercentage": 25.0,
                    "questionStats": [{"questionNumber": "1", "maxQuestionMarks": 10, "meanMarks": -2.5}],
                },
                "students": [
                    {
                        "studentId": "s1",
                        "studentName": "=CMD|' /C calc'!A0",
                        "fileNames": ["+evil.pdf"],
                        "status": "completed",
                        "totalAwarded": -2.5,
                        "maxMarks": 10,
                        "percentage": 25.0,
                        "gradeBand": "@Band",
                        "needsReview": False,
                        "result": {
                            "studentSummary": "-check formula",
                            "breakdown": [{"questionNumber": "1", "marks": -2.5}],
                        },
                    }
                ],
            }
        )
        txt = csv_bytes.decode("utf-8-sig")
        self.assertIn("'=CMD|' /C calc'!A0", txt)
        self.assertIn("'+evil.pdf", txt)
        self.assertIn("'@Band", txt)
        self.assertIn("'-check formula", txt)
        self.assertIn(",-2.5,", txt)

    def test_ui_i18n_zh_key_parity_and_batch_language_selector(self) -> None:
        i18n_js = (REPO_ROOT / "ui" / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        node_script = (
            "const localStorage = { removeItem() {}, setItem() {}, getItem() { return null; } };\n"
            "const window = { localStorage };\n"
            "const document = { documentElement: { setAttribute() {} }, addEventListener() {} };\n"
            f"{i18n_js}\n"
            "const enKeys = Object.keys(I18N.en).sort();\n"
            "const zhKeys = new Set(Object.keys(I18N.zh));\n"
            "const missing = enKeys.filter((k) => !zhKeys.has(k));\n"
            "console.log(JSON.stringify({ enCount: enKeys.length, missing }));\n"
        )
        completed = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
        parsed = json.loads(completed.stdout.strip())
        self.assertGreater(parsed["enCount"], 50)
        self.assertEqual(parsed["missing"], [])

        jobs_js = (REPO_ROOT / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        index_html = (REPO_ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="batchLanguageInput"', index_html)
        self.assertIn("#batchLanguageInput", jobs_js)

    def test_cjk_vocab_extraction_and_standalone_cjk_ocr_preservation(self) -> None:
        from gradeforge.ocr_enhance import extract_domain_ocr_vocabulary
        from gradeforge.ocr_strikethrough import (
            needs_cjk_vision_retry,
            observation_has_authentic_chinese,
            sanitize_bogus_kana_in_math_ocr,
        )

        scheme = (REPO_ROOT / "samples" / "zh_physics_single" / "zh_physics_scheme.txt").read_text(encoding="utf-8")
        vocab = extract_domain_ocr_vocabulary(scheme)
        self.assertTrue(any("动能定理" in t for t in vocab), f"Missing 动能定理 in {vocab}")
        self.assertTrue(any("机械能" in t for t in vocab), f"Missing 机械能 in {vocab}")
        self.assertNotIn("评分标准", vocab)

        self.assertTrue(observation_has_authentic_chinese("Q1(a)动能定理指出物体所受合外力做功", 88.0))
        self.assertFalse(observation_has_authentic_chinese("3x + カ = 7", 62.0))
        self.assertTrue(needs_cjk_vision_retry([{"text": "Q1(a) źЛAE¼AШФ¼PîA9ЛЬ", "confidence": 82.0}]))
        preserved = sanitize_bogus_kana_in_math_ocr("动能定理指出合外力做功等于动能变化量", allow_cjk=True)
        self.assertIn("动能定理", preserved)

    def test_shadow_immune_skew_and_illumination_flattening(self) -> None:
        import numpy as np
        from PIL import Image, ImageDraw

        from gradeforge.ocr_enhance import estimate_skew_angle
        from gradeforge.ocr_strikethrough import normalize_illumination_and_faint_ink_rgb

        # Clean white page triggers fast identity bypass
        clean_rgb = Image.new("RGB", (320, 240), (255, 255, 255))
        dr_clean = ImageDraw.Draw(clean_rgb)
        dr_clean.text((24, 40), "1(a) Memory Address Register", fill=(15, 15, 15))
        self.assertIs(normalize_illumination_and_faint_ink_rgb(clean_rgb), clean_rgb)

        # Degraded page: faint pencil, blue notebook rules, heavy corner shadow, and -3.5 deg skew
        deg = Image.new("RGB", (900, 620), (248, 249, 252))
        dr = ImageDraw.Draw(deg)
        for ry in range(60, 560, 42):
            dr.line([(40, ry), (860, ry)], fill=(175, 200, 234), width=2)
        for ry in range(66, 540, 42):
            dr.rectangle([(90, ry), (760, ry + 8)], fill=(116, 118, 124))
        arr = np.asarray(deg, dtype=np.float32)
        gx = np.linspace(1.0, 0.40, 900, dtype=np.float32)[None, :]
        gy = np.linspace(0.98, 0.55, 620, dtype=np.float32)[:, None]
        shadowed = Image.fromarray(np.clip(arr * (gx * gy)[:, :, None], 0, 255).astype(np.uint8), mode="RGB")
        tilted = shadowed.rotate(-3.5, resample=Image.BICUBIC, expand=False, fillcolor=(235, 235, 238))

        skew_est = estimate_skew_angle(tilted, max_angle=6.0)
        self.assertAlmostEqual(skew_est, 3.5, delta=0.9)

        flat = normalize_illumination_and_faint_ink_rgb(tilted)
        flat_arr = np.asarray(flat.convert("L"), dtype=np.float32)
        tl_med = float(np.percentile(flat_arr[:120, :160], 85))
        br_med = float(np.percentile(flat_arr[-120:, -160:], 85))
        self.assertLess(abs(tl_med - br_med), 20.0)

    def test_row_clustering_horizontal_overlap_and_handwritten_line_normalizer(self) -> None:
        from gradeforge.ocr_enhance import reconstruct_layout_from_boxes
        from gradeforge.ocr_strikethrough import normalize_handwritten_ocr_line
        from gradeforge.spatial_ocr_lines import _cluster_vision_observations_to_lines

        # Stacked full-width lines within 0.45 * median_h must never interleave into one line
        stacked_obs = [
            {"text": "Memory holds the address", "x": 0.10, "top": 0.200, "w": 0.48, "h": 0.036, "confidence": 92.0},
            {"text": "1(a)(ii) The MDR holds data", "x": 0.10, "top": 0.220, "w": 0.50, "h": 0.036, "confidence": 92.0},
        ]
        layout_txt, _, _ = reconstruct_layout_from_boxes(stacked_obs)
        self.assertEqual(layout_txt.splitlines(), ["Memory holds the address", "1(a)(ii) The MDR holds data"])
        clustered = _cluster_vision_observations_to_lines(
            [{**o, "y": o["top"]} for o in stacked_obs],
            page_num=1,
        )
        self.assertEqual([ln["text"] for ln in clustered], ["Memory holds the address", "1(a)(ii) The MDR holds data"])

        vocab = ["MAR", "MDR", "CPU"]
        self.assertEqual(normalize_handwritten_ocr_line("fla)li) .M.A.R holds it", custom_words=vocab), "1(a)(i) MAR holds it")
        self.assertEqual(normalize_handwritten_ocr_line("lalii) The MOR holds data", custom_words=vocab), "1(a)(ii) The MDR holds data")
        self.assertEqual(normalize_handwritten_ocr_line("(Ib) OS handles keepıng", custom_words=vocab), "1(b) OS handles keeping")
        self.assertEqual(normalize_handwritten_ocr_line("2la) Primary key", custom_words=vocab), "2(a) Primary key")
        self.assertEqual(normalize_handwritten_ocr_line("1(a)(1) Exact match", custom_words=vocab), "1(a)(i) Exact match")
        self.assertEqual(normalize_handwritten_ocr_line("2(6) Foreign key", custom_words=vocab), "2(b) Foreign key")
        self.assertEqual(normalize_handwritten_ocr_line("4n + 6л - 10", custom_words=vocab), "4n + 6n - 10")

    def test_simplistic_kinetic_ui_hooks_and_reduced_motion(self) -> None:
        base_css = (REPO_ROOT / "ui" / "styles" / "base.css").read_text(encoding="utf-8")
        wb_css = (REPO_ROOT / "ui" / "styles" / "workbench.css").read_text(encoding="utf-8")
        i18n_js = (REPO_ROOT / "ui" / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        spatial_js = (REPO_ROOT / "ui" / "js" / "spatial_layout_ui.js").read_text(encoding="utf-8")

        self.assertIn(".top-tab-glider", base_css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", base_css)
        self.assertIn("gfScanSweep", base_css)
        self.assertIn("gfConnectorFlow", wb_css)
        self.assertIn("document.hidden", i18n_js)
        self.assertIn("animateScoreHero", spatial_js)


if __name__ == "__main__":
    unittest.main()
