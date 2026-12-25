# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Unit & integration tests for GradeForge v6.2.0:
- Smart deterministic + AI paper metadata extraction
- Algorithmic BM25F + fuzzy + synonym history search (Python & JS)
- Official Landscape A4 & Portrait A4 Transcript PDF formats
- User-first README structure, open-source attributions, and version 6.2.0
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unicodedata
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz
from PIL import Image, ImageDraw

import gradeforge
from gradeforge.config import PAGE_ASSETS_DIR, ROOT_DIR
from gradeforge.history_search import parse_history_query, search_history_records
from gradeforge.paper_metadata import (
    extract_paper_metadata_deterministic,
    extract_paper_metadata_with_ai,
    resolve_paper_metadata,
)
from gradeforge.reports import build_pdf_report
from gradeforge.server import export_report, get_history
from gradeforge.storage import SUMMARY_SCHEMA_VERSION, SqliteListStore, history_store, summarize_history_record


def _make_cover_png(label: str) -> bytes:
    img = Image.new("RGB", (900, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([36, 36, 864, 1164], outline=(180, 190, 205), width=2)
    draw.text((64, 64), label, fill=(20, 25, 35))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestV620MetadataSearchAndOfficialPdf(unittest.TestCase):
    def test_version_and_user_first_readme_attributions(self) -> None:
        self.assertEqual(gradeforge.__version__, "7.0.0")
        readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        idx_dl = readme.find("## Download for macOS")
        idx_qs = readme.find("## Quick Start")
        idx_oss = readme.find("## Open-Source Models, Libraries & References")
        idx_dev = readme.find("## For Developers")
        self.assertGreater(idx_dl, 0)
        self.assertGreater(idx_qs, idx_dl)
        self.assertGreater(idx_oss, idx_qs)
        self.assertGreater(idx_dev, idx_oss)
        for ref in ("Qwen3-VL", "PyMuPDF", "SymPy", "FastAPI", "KaTeX", "PolyForm Noncommercial License 1.0.0"):
            self.assertIn(ref, readme)

    def test_metadata_extraction_edexcel_caie_custom_hw_and_cover_page(self) -> None:
        # 1. Edexcel official paper with regional variant 01A & student name in filename
        meta_ed = extract_paper_metadata_deterministic(
            student_file_names=["WMA13_01A_2026_Jan_Jordan_Lee_Script.pdf"],
            mark_scheme_file_names=["WMA13_01A_2026_Jan_MS.pdf"],
            uploaded_at="2026-12-23T08:15:00+00:00",
        )
        self.assertEqual(meta_ed["paperCode"], "WMA13/01A")
        self.assertEqual(meta_ed["examBoard"], "Pearson Edexcel")
        self.assertEqual(meta_ed["subject"], "Mathematics")
        self.assertEqual(meta_ed["examSession"], "January 2026")
        self.assertEqual(meta_ed["studentName"], "Jordan Lee")
        self.assertEqual(meta_ed["uploadedDate"], "2026-12-23")

        # 2. Edexcel S1, D1, M2, F1 unit codes + Custom HW date extraction
        for fname, exp_code, exp_subj in (
            ("WST01_Custom_HW_2026-12-16_S1_Random_Variables_Maya_Script.pdf", "WST01/01", "Mathematics"),
            ("WDM01_01_2020_Oct_QP.pdf", "WDM01/01", "Mathematics"),
            ("WME02_01_2024_May-Jun_MS.pdf", "WME02/01", "Mathematics"),
            ("WFM01_01_2023_May-Jun_MS.pdf", "WFM01/01", "Further Mathematics"),
        ):
            m = extract_paper_metadata_deterministic(student_file_names=[fname])
            self.assertEqual(m["paperCode"], exp_code, fname)
            self.assertEqual(m["examBoard"], "Pearson Edexcel", fname)
            self.assertEqual(m["subject"], exp_subj, fname)
        hw_meta = extract_paper_metadata_deterministic(
            student_file_names=["WST01_Custom_HW_2026-12-16_S1_Random_Variables_Maya_Script.pdf"]
        )
        self.assertEqual(hw_meta["examSession"], "2026-12-16")
        self.assertEqual(hw_meta["studentName"], "Maya")

        # 3. Cambridge CAIE filename format (`9618_s23_ms_12.pdf`, `9701_w24_ms_23.pdf`)
        meta_cs = extract_paper_metadata_deterministic(
            student_file_names=["9618_s23_qp_12_Sam_Patel_Script.pdf"],
            mark_scheme_file_names=["9618_s23_ms_12.pdf"],
        )
        self.assertEqual(meta_cs["paperCode"], "9618/12")
        self.assertEqual(meta_cs["examBoard"], "Cambridge CAIE")
        self.assertEqual(meta_cs["subject"], "Computer Science")
        self.assertEqual(meta_cs["examSession"], "May/June 2023")
        self.assertEqual(meta_cs["studentName"], "Sam Patel")

        meta_chem = extract_paper_metadata_deterministic(
            mark_scheme_file_names=["9701_w24_ms_23.pdf"],
            student_file_names=["9701_w24_qp_23_Candidate_Script.pdf"],
        )
        self.assertEqual(meta_chem["paperCode"], "9701/23")
        self.assertEqual(meta_chem["examBoard"], "Cambridge CAIE")
        self.assertEqual(meta_chem["subject"], "Chemistry")
        self.assertEqual(meta_chem["examSession"], "Oct/Nov 2024")

        # 4. Scanned Page 1 cover sheet extraction when filename is generic
        meta_cov = extract_paper_metadata_deterministic(
            student_file_names=["Scanned_Document.pdf"],
            spatial_pages=[
                {
                    "pageNumber": 1,
                    "isCoverPage": True,
                    "lines": [
                        {"text": "Pearson Edexcel International Advanced Level"},
                        {"text": "Surname"},
                        {"text": "Rivera"},
                        {"text": "Other names"},
                        {"text": "Alex"},
                        {"text": "Paper reference WME02/01"},
                        {"text": "October 2024"},
                    ],
                }
            ],
        )
        self.assertEqual(meta_cov["studentName"], "Alex Rivera")
        self.assertEqual(meta_cov["paperCode"], "WME02/01")
        self.assertEqual(meta_cov["examBoard"], "Pearson Edexcel")
        self.assertEqual(meta_cov["examSession"], "October 2024")

        # 5. Explicit user-provided values are preserved
        meta_user = extract_paper_metadata_deterministic(
            student_file_names=["WMA13_01_2025_Jan_Jordan_Script.pdf"],
            user_student_name="Custom Name",
            user_paper_title="Midterm Mock A",
            user_subject="Physics",
        )
        self.assertEqual(meta_user["studentName"], "Custom Name")
        self.assertEqual(meta_user["paperTitle"], "Midterm Mock A")
        self.assertEqual(meta_user["subject"], "Physics")
        self.assertEqual(meta_user["paperCode"], "WMA13/01")

    def test_ai_metadata_refinement_and_fallback(self) -> None:
        base = extract_paper_metadata_deterministic(student_file_names=["scan01.pdf"])
        self.assertEqual(base["studentName"], "Student")
        self.assertEqual(base["paperCode"], "")

        fake_reply = json.dumps(
            {
                "studentName": "Devon Brooks",
                "paperCode": "9702/22",
                "examBoard": "Cambridge CAIE",
                "subject": "Physics",
                "examSession": "May/June 2025",
                "paperTitle": "9702/22 Physics Structured",
            }
        )
        with patch("gradeforge.api_config.call_api_chat", return_value=(fake_reply, {})):
            refined = extract_paper_metadata_with_ai(
                base,
                student_file_names=["scan01.pdf"],
                cover_text="Candidate handwritten sheet",
                force_ai=True,
            )
        self.assertEqual(refined["studentName"], "Devon Brooks")
        self.assertEqual(refined["paperCode"], "9702/22")
        self.assertEqual(refined["examBoard"], "Cambridge CAIE")
        self.assertEqual(refined["subject"], "Physics")
        self.assertEqual(refined["metadataSource"], "ai_refined")

        # Malformed JSON falls back cleanly without raising
        with patch("gradeforge.api_config.call_api_chat", return_value=("not-json {{{", {})):
            fb = extract_paper_metadata_with_ai(base, student_file_names=["scan01.pdf"], force_ai=True)
        self.assertEqual(fb["studentName"], "Student")

        # resolve_paper_metadata with allow_ai=False skips LLM completely
        with patch("gradeforge.api_config.call_api_chat") as mock_chat:
            det_only = resolve_paper_metadata(student_file_names=["WMA13_01_2025_Jan_Jordan_Script.pdf"], allow_ai=False)
        mock_chat.assert_not_called()
        self.assertEqual(det_only["paperCode"], "WMA13/01")

    def test_sqlite_summary_schema_v2_auto_upgrade(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gf_v620_db_") as tmp:
            db_path = Path(tmp) / "gradeforge.db"
            store = SqliteListStore("history", db_path=db_path)
            legacy_row = {
                "id": "history_leg1",
                "createdAt": "2026-12-20T10:00:00+00:00",
                "studentName": "Jordan Lee",
                "paperTitle": "WMA13_01_2025_May-Jun Assessment",
                "subject": "Mathematics",
                "awardedMarks": 63.0,
                "maxMarks": 75.0,
                "extractedDocuments": [
                    {"role": "mark_scheme", "fileName": "WMA13_01_2025_May-Jun_MS.pdf"},
                    {"role": "student_paper", "fileName": "WMA13_01_2025_May-Jun_Jordan_Lee_Script.pdf"},
                ],
            }
            stub = summarize_history_record(legacy_row)
            self.assertEqual(stub["summarySchemaVersion"], SUMMARY_SCHEMA_VERSION)
            self.assertEqual(stub["paperCode"], "WMA13/01")
            self.assertEqual(stub["examBoard"], "Pearson Edexcel")
            self.assertEqual(stub["uploadedDate"], "2026-12-20")

            # Simulate an old v1 summary_json lacking summarySchemaVersion: 2
            from gradeforge.db import connect_db

            conn = connect_db(db_path)
            conn.execute(
                """
                INSERT INTO collection_items (collection, id, sort_order, created_at, updated_at, payload_json, summary_json)
                VALUES ('history', 'history_leg1', 0, '2026-12-20T10:00:00+00:00', NULL, ?, ?)
                """,
                (
                    json.dumps(legacy_row),
                    json.dumps({"id": "history_leg1", "studentName": "Jordan Lee", "isSummaryStub": True}),
                ),
            )
            conn.commit()
            conn.close()

            upgraded = store.read_summaries()
            self.assertEqual(len(upgraded), 1)
            self.assertEqual(upgraded[0]["summarySchemaVersion"], SUMMARY_SCHEMA_VERSION)
            self.assertEqual(upgraded[0]["paperCode"], "WMA13/01")
            self.assertEqual(upgraded[0]["examBoard"], "Pearson Edexcel")

    def test_algorithmic_history_search_backend_api_and_js_parity(self) -> None:
        now_dt = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        rows = [
            {
                "id": "h1",
                "studentName": "Jordan Lee",
                "paperTitle": "WMA13/01 · Pure Mathematics P3",
                "paperCode": "WMA13/01",
                "examBoard": "Pearson Edexcel",
                "examSession": "May/June 2025",
                "subject": "Mathematics",
                "awardedMarks": 64,
                "maxMarks": 75,
                "uploadedDate": "2026-12-23",
                "uploadedAt": "2026-12-23T09:00:00+00:00",
                "needsReview": False,
                "overallFeedback": "Strong calculus differentiation.",
            },
            {
                "id": "h2",
                "studentName": "Sam Patel",
                "paperTitle": "9618/12 · Computer Science Paper 1",
                "paperCode": "9618/12",
                "examBoard": "Cambridge CAIE",
                "examSession": "May/June 2023",
                "subject": "Computer Science",
                "awardedMarks": 42,
                "maxMarks": 75,
                "uploadedDate": "2026-12-10",
                "uploadedAt": "2026-12-10T09:00:00+00:00",
                "needsReview": True,
                "overallFeedback": "Needs review on logic gates and mentions WMA13 in passing.",
            },
            {
                "id": "h3",
                "studentName": "Maya Chen",
                "paperTitle": "9701/23 · Chemistry Structured",
                "paperCode": "9701/23",
                "examBoard": "Cambridge CAIE",
                "examSession": "Oct/Nov 2024",
                "subject": "Chemistry",
                "awardedMarks": 54,
                "maxMarks": 60,
                "uploadedDate": "2026-12-22",
                "uploadedAt": "2026-12-22T09:00:00+00:00",
                "needsReview": False,
                "overallFeedback": "Excellent enthalpy cycle reasoning.",
            },
        ]

        # Normalized code search outranks feedback-only mention
        res_code = search_history_records(rows, query="wma1301", now=now_dt)
        self.assertGreaterEqual(len(res_code), 1)
        self.assertEqual(res_code[0]["id"], "h1")

        # Typo tolerance (Damerau-Levenshtein)
        res_typo = search_history_records(rows, query="chemisty", now=now_dt)
        self.assertEqual([r["id"] for r in res_typo], ["h3"])
        res_trans = search_history_records(rows, query="wma31", now=now_dt)
        self.assertEqual(res_trans[0]["id"], "h1")

        # Synonym expansion (bilingual + exam board aliases)
        self.assertEqual([r["id"] for r in search_history_records(rows, query="pearson p3", now=now_dt)], ["h1"])
        self.assertEqual([r["id"] for r in search_history_records(rows, query="cambridge cs", now=now_dt)], ["h2"])
        self.assertEqual([r["id"] for r in search_history_records(rows, query="化学", now=now_dt)], ["h3"])

        # Structured filters + natural dates
        parsed = parse_history_query('board:caie score>=80 "enthalpy cycle" today', now=now_dt)
        self.assertEqual(parsed["boards"], ["caie"])
        self.assertEqual(parsed["scoreFilters"], [(">=", 80.0)])
        self.assertEqual(parsed["phrases"], ["enthalpy cycle"])
        self.assertEqual(parsed["datePrefixes"], ["2026-12-23"])

        self.assertEqual([r["id"] for r in search_history_records(rows, query="board:caie score>=80", now=now_dt)], ["h3"])
        self.assertEqual([r["id"] for r in search_history_records(rows, query="needs-review", now=now_dt)], ["h2"])
        self.assertEqual([r["id"] for r in search_history_records(rows, query="today", now=now_dt)], ["h1"])
        self.assertEqual([r["id"] for r in search_history_records(rows, query="yesterday", now=now_dt)], ["h3"])
        self.assertEqual([r["id"] for r in search_history_records(rows, sort_by="score_desc", now=now_dt)], ["h3", "h1", "h2"])

        # Server /api/history query integration
        prev_hist = history_store.read()
        try:
            history_store.write(rows)
            api_hits = get_history(summary=True, q="pearson p3", examBoard="Edexcel", sort="score_desc")
            self.assertEqual([r["id"] for r in api_hits], ["h1"])
        finally:
            history_store.write(prev_hist)

        # Client-side JS parity check via Node
        js_path = ROOT_DIR / "ui" / "js" / "history_search.js"
        node_script = f"""
        const fs = require('fs');
        const vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(js_path))}, 'utf8');
        const ctx = {{ window: {{}}, document: {{ readyState: 'complete', getElementById: () => null }}, console }};
        vm.runInNewContext(src, ctx);
        const rows = {json.dumps(rows)};
        const api = ctx.window.GradeForgeHistorySearch;
        const rCode = api.searchHistoryRows(rows, {{ query: 'wma1301', now: new Date('2026-12-23T12:00:00Z') }});
        const rTypo = api.searchHistoryRows(rows, {{ query: 'chemisty', now: new Date('2026-12-23T12:00:00Z') }});
        const rSyn = api.searchHistoryRows(rows, {{ query: 'cambridge cs', now: new Date('2026-12-23T12:00:00Z') }});
        const rRev = api.searchHistoryRows(rows, {{ query: 'needs-review', now: new Date('2026-12-23T12:00:00Z') }});
        const hl = api.highlightHistoryText('WMA13/01 Pure Mathematics', ['WMA13']);
        console.log(JSON.stringify({{
          code: rCode[0] && rCode[0].row.id,
          typo: rTypo[0] && rTypo[0].row.id,
          syn: rSyn[0] && rSyn[0].row.id,
          rev: rRev[0] && rRev[0].row.id,
          hl
        }}));
        """
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out["code"], "h1")
        self.assertEqual(out["typo"], "h3")
        self.assertEqual(out["syn"], "h2")
        self.assertEqual(out["rev"], "h2")
        self.assertIn('<mark class="history-hit">WMA13</mark>', out["hl"])

    def test_official_annotated_and_portrait_transcript_pdfs(self) -> None:
        session_dir = PAGE_ASSETS_DIR / "test_v620_pdf_session"
        session_dir.mkdir(parents=True, exist_ok=True)
        try:
            (session_dir / "page_1.png").write_bytes(_make_cover_png("Edexcel WMA13/01 Cover"))
            (session_dir / "page_2.png").write_bytes(_make_cover_png("Question 1 Solution"))

            sample_result = {
                "subject": "Mathematics",
                "paperCode": "WMA13/01",
                "examBoard": "Pearson Edexcel",
                "examSession": "May/June 2025",
                "uploadedAt": "2026-12-23T08:00:00+00:00",
                "uploadedDate": "2026-12-23",
                "totalAwarded": 7.0,
                "maxMarks": 8.0,
                "overallConfidence": 0.93,
                "confidenceLevel": "high",
                "overallFeedback": "Accurate chain rule and log simplification.",
                "studentSummary": "Double-check final inequality boundary.",
                "engine": "deepseek:deepseek-flash",
                "scriptPages": [
                    {
                        "pageNumber": 1,
                        "fileName": "WMA13_01_2025_May-Jun_Jordan_Script.pdf",
                        "isCoverPage": True,
                        "imageUrl": "/api/page-assets/test_v620_pdf_session/page_1.png",
                    },
                    {
                        "pageNumber": 2,
                        "fileName": "WMA13_01_2025_May-Jun_Jordan_Script.pdf",
                        "isCoverPage": False,
                        "imageUrl": "/api/page-assets/test_v620_pdf_session/page_2.png",
                    },
                ],
                "breakdown": [
                    {
                        "questionNumber": "1(A)",
                        "marks": 4.0,
                        "maxQuestionMarks": 4.0,
                        "confidence": 0.96,
                        "reasoning": "Full marks for exact derivative.",
                        "anchorPage": 2,
                        "anchorY": 0.28,
                        "pointLedger": [
                            {"pointId": "P1", "markCode": "M1", "requirement": "Chain rule", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded"},
                            {"pointId": "P2", "markCode": "A1", "requirement": "Correct expression", "maxMarks": 3.0, "awardedMarks": 3.0, "status": "awarded"},
                        ],
                    },
                    {
                        "questionNumber": "1(B)",
                        "marks": 3.0,
                        "maxQuestionMarks": 4.0,
                        "confidence": 0.90,
                        "reasoning": "Minor boundary slip.",
                        "missingPoints": ["Strict inequality x > -1"],
                        "anchorPage": 2,
                        "anchorY": 0.56,
                        "pointLedger": [
                            {"pointId": "P3", "markCode": "M1", "requirement": "Finds critical value", "maxMarks": 2.0, "awardedMarks": 2.0, "status": "awarded"},
                            {"pointId": "P4", "markCode": "A1", "requirement": "States x > -1", "maxMarks": 2.0, "awardedMarks": 1.0, "status": "partial"},
                        ],
                    },
                ],
            }

            # 1. Landscape A4 Annotated Official PDF
            ann_bytes = build_pdf_report(
                sample_result,
                student_name="Jordan Lee",
                paper_title="Pure Mathematics P3",
                report_language="en",
            )
            with fitz.open(stream=ann_bytes, filetype="pdf") as doc:
                self.assertGreater(doc[0].rect.width, doc[0].rect.height)
                p1_txt = unicodedata.normalize("NFKC", doc[0].get_text("text"))
                all_txt = unicodedata.normalize("NFKC", "\n".join(p.get_text("text") for p in doc))
                meta = dict(doc.metadata or {})
            self.assertIn("Pearson Edexcel", all_txt)
            self.assertIn("WMA13/01", all_txt)
            self.assertIn("2026-12-23", all_txt)
            self.assertIn("Page 1 of", p1_txt)
            self.assertIn("excluded from marking", p1_txt.lower())
            self.assertNotIn("\u2588", all_txt)
            self.assertNotIn("\u2591", all_txt)
            self.assertIn("WMA13/01", meta.get("title", ""))
            self.assertEqual(meta.get("author"), "GradeForge AI Paper Marking Workbench")
            self.assertIn("Pearson Edexcel", meta.get("subject", ""))

            # 2. Portrait A4 Official Transcript PDF
            tr_bytes = build_pdf_report(
                sample_result,
                student_name="Jordan Lee",
                paper_title="Pure Mathematics P3",
                report_language="en",
                pdf_format="official_transcript",
            )
            with fitz.open(stream=tr_bytes, filetype="pdf") as tr_doc:
                self.assertGreater(tr_doc[0].rect.height, tr_doc[0].rect.width)
                for i, page in enumerate(tr_doc):
                    self.assertGreater(len(page.get_text("text").strip()), 40, f"Transcript page {i + 1} blank!")
                tr_txt = unicodedata.normalize("NFKC", "\n".join(p.get_text("text") for p in tr_doc))
            self.assertIn("Official Examination Transcript", tr_txt)
            self.assertIn("Pearson Edexcel", tr_txt)
            self.assertIn("WMA13/01", tr_txt)
            self.assertIn("Jordan Lee", tr_txt)
            self.assertIn("7 / 8", tr_txt)
            self.assertIn("Page 1 of", tr_txt)
            self.assertIn("Examiner / Teacher Sign-Off", tr_txt)

            # 3. Server /api/export-report supports pdfFormat="official_transcript"
            resp = export_report(
                {
                    "result": sample_result,
                    "format": "pdf",
                    "pdfFormat": "official_transcript",
                    "studentName": "Jordan Lee",
                    "paperTitle": "Pure Mathematics P3",
                }
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.media_type, "application/pdf")
            self.assertIn("Transcript", resp.headers.get("Content-Disposition", ""))
        finally:
            shutil.rmtree(session_dir, ignore_errors=True)

    def test_v621_minor_fixes_export_filename_delegation_and_cache(self) -> None:
        from gradeforge.reports_common import safe_export_filename

        fname = safe_export_filename("Jordan Lee", "WMA13/01 · Pure Maths", "pdf")
        self.assertEqual(fname, "GradeForge_Jordan_Lee_WMA13_01_Pure_Maths.pdf")
        self.assertNotIn("__", fname)

        hist_js = (ROOT_DIR / "ui" / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")
        self.assertIn("function ensureHistoryListDelegation(", hist_js)
        self.assertIn("state.historyCache.get(wantedId)", hist_js)
        self.assertIn("await api(`/api/history/${encodeURIComponent(wantedId)}`)", hist_js)

        jobs_js = (ROOT_DIR / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        self.assertIn("state.historyCache.clear()", jobs_js)
        self.assertIn("state.historyCache.delete(id)", jobs_js)

        search_js = (ROOT_DIR / "ui" / "js" / "history_search.js").read_text(encoding="utf-8")
        self.assertIn('addEventListener("search"', search_js)


if __name__ == "__main__":
    unittest.main()
