# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Regression tests for GradeForge v7.0.0 (Final Release) accuracy, diagnostics & resilience."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from gradeforge import __version__, db, server
from gradeforge.gen_postpass import (
    _collect_recovery_pages_for_question,
    _is_blank_or_misrouted_recovery_candidate,
    annotate_contexts_with_checkmark_signals,
)
from gradeforge.gen_prompts import build_precision_grading_prompt
from gradeforge.schemas import BreakdownItem, PrecisionOptions


def _asgi_get(path: str) -> tuple[int, bytes]:
    async def _run() -> tuple[int, bytes]:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1:8765")],
            "client": ("127.0.0.1", 52100),
            "server": ("127.0.0.1", 8765),
        }
        status = 500
        chunks: list[bytes] = []

        async def receive() -> dict:
            return {"type": "http.disconnect"}

        async def send(msg: dict) -> None:
            nonlocal status
            if msg["type"] == "http.response.start":
                status = int(msg["status"])
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        await server.app(scope, receive, send)
        return status, b"".join(chunks)

    return asyncio.run(_run())


def _tiny_png_bytes() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class V70FinalReleaseTests(unittest.TestCase):
    def test_version_is_700(self) -> None:
        self.assertEqual(__version__, "7.0.0")

    def test_expanded_recovery_candidate_matching(self) -> None:
        ctx_ink = {"deterministicSignals": {"vectorZeroStudentInk": False}}
        ctx_zero = {"deterministicSignals": {"vectorZeroStudentInk": True}}
        phrases = [
            "No answer to 5(D) is visible; the shown work answers 5(C).",
            "The visible work belongs to 2B; no distance calculation is shown for 2D.",
            "All visible 8(A) calculations and the final value are crossed out.",
            "All energy working is crossed out; remaining value incorrect.",
            "No working or answer for Q6(C) is visible.",
            "No Q3(B) working is present; nearby equations answer Q3(A).",
            "0/6: Missing [M1] not seen in the script.",
        ]
        for msg in phrases:
            row = BreakdownItem(questionNumber="5(D)", marks=0.0, maxQuestionMarks=4.0, reasoning=msg)
            self.assertTrue(_is_blank_or_misrouted_recovery_candidate(row, ctx_ink), f"Should trigger on: {msg}")
            self.assertFalse(_is_blank_or_misrouted_recovery_candidate(row, ctx_zero), "Zero-ink guard must block recovery")

        partial_row = BreakdownItem(
            questionNumber="7(A)",
            marks=1.0,
            maxQuestionMarks=4.0,
            reasoning="M1 awarded; rest of derivative working is struck through.",
        )
        self.assertFalse(_is_blank_or_misrouted_recovery_candidate(partial_row, ctx_ink, has_multipage_candidates=False))
        self.assertTrue(_is_blank_or_misrouted_recovery_candidate(partial_row, ctx_ink, has_multipage_candidates=True))

    def test_collect_recovery_pages_matches_compiled_item_and_owner(self) -> None:
        png = _tiny_png_bytes()
        pages_meta = [
            {"globalIndex": 1, "pageNumber": 1, "pngBytes": png, "pageText": "Item 01 Functions basics"},
            {"globalIndex": 2, "pageNumber": 2, "pngBytes": png, "pageText": "Item 08 Logarithms\n8(a) ..."},
            {"globalIndex": 3, "pageNumber": 3, "pngBytes": png, "pageText": "Continuation of working"},
            {"globalIndex": 4, "pageNumber": 4, "pngBytes": png, "pageText": "Item 09 Trig"},
        ]
        ctx = {"questionNumber": "8(C)", "mainQuestionGroup": "8", "maxQuestionMarks": 3.0}
        imgs = _collect_recovery_pages_for_question(
            ctx,
            pages_meta=pages_meta,
            routed_pages_by_q={},
            zone_crops_by_q={},
            question_contexts=[ctx],
            max_pages=3,
        )
        self.assertGreaterEqual(len(imgs), 2)

    def test_checkmark_attestation_propagates_into_compact_prompt(self) -> None:
        ctx = {
            "questionNumber": "8(A)",
            "mainQuestionGroup": "8",
            "maxQuestionMarks": 6.0,
            "commandWord": "Find",
            "questionStem": "Find F.",
            "criteria": "B1 B1 B1 M1 A1 A1",
            "selectionRule": "",
            "atomicPoints": [{"pointId": "P1", "markCode": "M1", "maxMarks": 1.0, "requirement": "Work-energy eq"}],
            "acceptedVariants": [],
            "ignoredPoints": [],
            "rejectedTerms": [],
            "markCodes": ["M1"],
            "requiredUnits": [],
            "requiredNumbers": [],
            "studentAnswerEvidence": "1/2 m v^2 - 1/2 m u^2 = mgh + 6F",
            "answerSource": "ocr",
            "crossedOutSnippets": [],
            "deterministicSignals": {},
            "retrievedRules": [],
        }
        pages_meta = [
            {"globalIndex": 5, "pageNumber": 5, "teacherCheckmarkBoxes": [(0.15, 0.25, 0.55, 0.65)]},
        ]
        n_hit = annotate_contexts_with_checkmark_signals(
            [ctx],
            pages_meta=pages_meta,
            routed_pages_by_q={"8(A)": [5]},
            zone_crops_by_q={"8(A)": {"page": 5, "y_start": 0.20, "y_end": 0.70}},
        )
        self.assertEqual(n_hit, 1)
        self.assertIn("teacherCheckmarksDetected", ctx["deterministicSignals"])

        prompt = build_precision_grading_prompt(
            subject="Mechanics",
            max_marks=6.0,
            question_paper_text="",
            marker_specs_text="",
            manual_context="",
            report_language="en",
            precision=PrecisionOptions(reasoningEffort="medium"),
            question_contexts=[ctx],
            prior_subparts=[],
            has_attached_images=True,
            compact_mode=True,
        )
        self.assertIn("teacherCheckmarksDetected", prompt)
        self.assertIn("TEACHER CHECKMARKS", prompt)
        self.assertIn("Must include m", prompt)

    def test_sqlite_corrupt_db_self_heals(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_db = Path(td) / "gradeforge.db"
            bad_db.write_bytes(b"NOT A VALID SQLITE FILE HEADER AT ALL" * 10)
            conn = db.connect_db(bad_db)
            try:
                chk = conn.execute("PRAGMA quick_check;").fetchone()[0]
                self.assertEqual(str(chk).lower(), "ok")
            finally:
                conn.close()
            backups = list(Path(td).glob("gradeforge.db.corrupt.*"))
            self.assertEqual(len(backups), 1)

    def test_diagnostics_self_test_and_status_readiness(self) -> None:
        code_st, body_st = _asgi_get("/api/status")
        self.assertEqual(code_st, 200)
        st = json.loads(body_st.decode("utf-8"))
        self.assertEqual(st["version"], "7.0.0")
        self.assertIn("runtimeReadiness", st)

        code_dt, body_dt = _asgi_get("/api/diagnostics/self-test")
        self.assertEqual(code_dt, 200)
        dt = json.loads(body_dt.decode("utf-8"))
        for key in (
            "readyOutOfTheBox",
            "appleVision",
            "rapidOcrOnnx",
            "tesseractOcr",
            "pdfAndMathEngines",
            "neuralClassifiers",
            "localVlmRuntime",
            "sslCaBundle",
            "databaseHealth",
        ):
            self.assertIn(key, dt)
        self.assertTrue(dt["pdfAndMathEngines"]["sympyProbeOk"])
        self.assertTrue(dt["sslCaBundle"]["ok"])
        self.assertTrue(dt["databaseHealth"]["ok"])
        self.assertTrue(dt["neuralClassifiers"]["checkmarkNetV3"])
        self.assertTrue(dt["neuralClassifiers"]["auditRouterNetV2"])
