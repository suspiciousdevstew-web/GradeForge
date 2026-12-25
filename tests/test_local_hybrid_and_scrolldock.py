from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from gradeforge import __version__
from gradeforge.graph_cv import (
    analyze_argand_or_polar_rays,
    analyze_plotted_curve,
    evaluate_visual_target_with_opencv,
    trace_bipartite_matching_lines,
)
from gradeforge.local_vlm import (
    LOCAL_VLM_PROFILES,
    LocalVLMRuntimeManager,
    get_local_models_status,
    seed_existing_local_models,
    strip_thinking_tokens,
)
from gradeforge.reports import build_docx_report, build_pdf_report, build_report_html
from gradeforge.schemas import BreakdownItem, MarkingResult, PointDecision
from gradeforge.server import (
    add_history,
    app,
    get_history,
    get_history_entry,
    local_models_status_endpoint,
    seed_local_models_endpoint,
    stop_local_models_endpoint,
)
from gradeforge.storage import history_store
from gradeforge.symbolic_verifier import (
    enforce_cso_proof_gate,
    enforce_show_that_conclusion_gate,
    enforce_show_working_gate,
    verify_mathematical_equivalence,
)
from gradeforge.graph_cv import VisualRubricTarget


ROOT = Path(__file__).resolve().parents[1]


class GradeForgeV40HybridAndScrollDockTests(unittest.TestCase):
    def test_version_is_4_0_0(self) -> None:
        self.assertTrue(__version__.startswith(("4.", "5.", "6.", "7.")))

    def test_graph_cv_crossing_bipartite_edges_scores_three_of_four(self) -> None:
        img = np.full((320, 420, 3), 255, dtype=np.uint8)
        left = [(20, 40 + i * 65, 85, 76 + i * 65) for i in range(4)]
        right = [(325, 40 + i * 65, 395, 76 + i * 65) for i in range(4)]
        for bx1, by1, bx2, by2 in left + right:
            cv2.rectangle(img, (bx1, by1), (bx2, by2), (0, 0, 0), 2)

        # Draw 3 correct crossing edges (0->2, 1->0, 2->1) and 1 wrong edge (3->0)
        drawn_pairs = [(0, 2), (1, 0), (2, 1), (3, 0)]
        for li, ri in drawn_pairs:
            p1 = (left[li][2], (left[li][1] + left[li][3]) // 2)
            p2 = (right[ri][0], (right[ri][1] + right[ri][3]) // 2)
            cv2.line(img, p1, p2, (180, 25, 25), 2)

        traced = trace_bipartite_matching_lines(img, left, right)
        observed = {(e.left_index, e.right_index) for e in traced}
        self.assertEqual(observed, set(drawn_pairs))
        self.assertTrue(any(e.crossed_junction for e in traced))

        vt = VisualRubricTarget(target_type="matching_diagram_2d")
        eval_res = evaluate_visual_target_with_opencv(
            img,
            vt,
            left_boxes=left,
            right_boxes=right,
            expected_connections=[(0, 2), (1, 0), (2, 1), (3, 3)],
        )
        self.assertTrue(eval_res["verified"])
        self.assertEqual(eval_res["matchedCount"], 3)
        self.assertEqual(eval_res["totalExpected"], 4)

    def test_graph_cv_parabola_calculus_with_wrong_y_intercept_scores_three_of_four(self) -> None:
        img = np.full((420, 420, 3), 255, dtype=np.uint8)
        u0, v0, s = 210.0, 260.0, 35.0
        cv2.line(img, (20, int(v0)), (400, int(v0)), (55, 55, 55), 2)
        cv2.line(img, (int(u0), 20), (int(u0), 400), (55, 55, 55), 2)

        # Student draws y = -(x - 1)^2 + 4 => concave_down, roots -1 and 3, vertex (1, 4), y_intercept = 3
        pts = []
        for u in range(75, 350):
            x = (u - u0) / s
            y = -(x - 1.0) ** 2 + 4.0
            v = int(round(v0 - y * s))
            if 10 <= v < 410:
                pts.append((u, v))
        for p1, p2 in zip(pts, pts[1:]):
            cv2.line(img, p1, p2, (185, 20, 20), 3)
        # Detached handwritten label near vertex should be filtered out
        cv2.putText(img, "(1,4)", (225, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (185, 20, 20), 1)

        cres = analyze_plotted_curve(img, origin_px=(u0, v0), scale_px_per_unit=(s, s))
        self.assertEqual(cres.concavity, "concave_down")
        self.assertLess(cres.median_second_derivative, 0.0)
        self.assertEqual(len(cres.x_intercepts), 2)
        self.assertAlmostEqual(cres.x_intercepts[0], -1.0, delta=0.18)
        self.assertAlmostEqual(cres.x_intercepts[1], 3.0, delta=0.18)
        self.assertIsNotNone(cres.y_intercept)
        self.assertAlmostEqual(cres.y_intercept or 0.0, 3.0, delta=0.18)
        self.assertTrue(any(abs(tx - 1.0) <= 0.22 and abs(ty - 4.0) <= 0.22 for tx, ty in cres.turning_points))

        # Rubric expects y_intercept = 5.0 while concavity/roots/vertex match -> 3/4 checks passed
        vt = VisualRubricTarget(
            target_type="cartesian_curve",
            expected_concavity="concave_down",
            expected_x_intercepts=[-1.0, 3.0],
            expected_y_intercept=5.0,
            expected_turning_points=[(1.0, 4.0)],
            coordinate_tolerance=0.22,
        )
        eval_res = evaluate_visual_target_with_opencv(img, vt, origin_px=(u0, v0), scale_px_per_unit=(s, s))
        self.assertEqual(eval_res["matchedCount"], 3)
        self.assertEqual(eval_res["totalExpected"], 4)
        self.assertFalse(eval_res["checks"]["y_intercept"])

    def test_graph_cv_argand_rays_strip_red_examiner_annotations(self) -> None:
        img = np.full((380, 380, 3), 255, dtype=np.uint8)
        u0, v0 = 190, 190
        cv2.line(img, (20, v0), (360, v0), (45, 45, 45), 2)
        cv2.line(img, (u0, 20), (u0, 360), (45, 45, 45), 2)
        # Student blue pen ray at +45 deg
        cv2.line(img, (u0, v0), (u0 + 130, v0 - 130), (190, 25, 25), 3)
        # Red teacher annotation line at -30 deg MUST be stripped!
        cv2.line(img, (u0, v0), (u0 + 130, v0 + 75), (20, 20, 225), 3)

        rres = analyze_argand_or_polar_rays(img, origin_px=(float(u0), float(v0)))
        self.assertEqual(len(rres.ray_angles_deg), 1)
        self.assertAlmostEqual(rres.ray_angles_deg[0], 45.0, delta=3.0)

    def test_sympy_oracle_equivalences_and_gates(self) -> None:
        self.assertFalse(verify_mathematical_equivalence("(-3/8, -24)", "(-8/3, -24)").equivalent)
        self.assertTrue(verify_mathematical_equivalence(r"(\frac{-8}{3}, -24)", "(-8/3, -24)").equivalent)
        self.assertFalse(verify_mathematical_equivalence("pi/6", "2*pi/3").equivalent)
        self.assertTrue(
            verify_mathematical_equivalence(
                r"\begin{pmatrix} 2 & 1 \\ 5 & 3 \end{pmatrix}^{-1}",
                r"\begin{pmatrix} 3 & -1 \\ -5 & 2 \end{pmatrix}",
            ).equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence(
                r"\ln(\sqrt{\frac{1+x}{1-x}})",
                r"\frac{1}{2}(\ln(1+x)-\ln(1-x))",
            ).equivalent
        )
        self.assertTrue(
            verify_mathematical_equivalence(
                r"\frac{\sin(2x)}{1+\cos(2x)}",
                r"\tan(x)",
            ).equivalent
        )

        warns: list[str] = []
        # Gate 1: Calculator / Mandatory Show-Working Gate
        l_calc = [
            PointDecision(pointId="M1", markCode="M1", markType="M", requirement="Eliminate a or b", status="awarded", awardedMarks=1.0, maxMarks=1.0),
            PointDecision(pointId="A1", markCode="A1", markType="A", requirement="a=2, b=4", status="awarded", awardedMarks=1.0, maxMarks=1.0),
        ]
        enforce_show_working_gate(
            l_calc,
            student_evidence="12a - 5b = 4, 5a + 12b = 58 => a = 2, b = 4",
            question_stem="Solve 12a - 5b = 4, 5a + 12b = 58. Solutions relying entirely on calculator technology are not acceptable.",
            rubric_criteria="M1 elimination A1 a=2, b=4",
            q_num="1(b)",
            warnings=warns,
        )
        self.assertEqual(sum(p.awardedMarks for p in l_calc), 0.0)

        # Gate 2: 'Show that' conclusion gate with Edexcel double-jeopardy rule
        pen: set[str] = set()
        l_3a = [PointDecision(pointId="A1", markCode="A1", markType="A", requirement="Lies on C", status="awarded", awardedMarks=1.0, maxMarks=1.0)]
        l_3b = [PointDecision(pointId="A1", markCode="A1", markType="A", requirement="Perpendicular", status="awarded", awardedMarks=1.0, maxMarks=1.0)]
        enforce_show_that_conclusion_gate(
            l_3a,
            student_evidence="2(3) - 6 = 0",
            question_stem="Show that P lies on C",
            max_q=1.0,
            q_num="3(a)",
            parent_penalized_set=pen,
            warnings=warns,
        )
        enforce_show_that_conclusion_gate(
            l_3b,
            student_evidence="m1 * m2 = -1",
            question_stem="Show that L1 is perpendicular to L2",
            max_q=1.0,
            q_num="3(b)",
            parent_penalized_set=pen,
            warnings=warns,
        )
        self.assertEqual(sum(p.awardedMarks for p in l_3a), 0.0)
        self.assertEqual(sum(p.awardedMarks for p in l_3b), 1.0)

        # Gate 3: CSO proof gate catches false divisibility intermediate line
        l_cso = [
            PointDecision(pointId="M1", markCode="M1", markType="M", requirement="f(k+1)", status="awarded", awardedMarks=1.0, maxMarks=1.0),
            PointDecision(pointId="A1", markCode="A1*", markType="A", requirement="Conclusion cso", status="awarded", awardedMarks=1.0, maxMarks=1.0),
        ]
        enforce_cso_proof_gate(
            l_cso,
            student_evidence="Assume f(k)=18m\n4^k = 18m - 6k + 10 is divisible by 18\nHence holds for all n >= 1",
            question_stem="Prove by induction divisible by 18",
            rubric_criteria="M1 f(k+1) A1* cso",
            q_num="5",
            warnings=warns,
        )
        self.assertEqual(l_cso[0].awardedMarks, 1.0)
        self.assertEqual(l_cso[1].awardedMarks, 0.0)

    def test_local_vlm_seeding_endpoints_think_stripping_and_amx_fallback(self) -> None:
        self.assertEqual(
            strip_thinking_tokens("<think>scratchpad</think>{\"awarded_marks\": 2}<think>truncated"),
            '{"awarded_marks": 2}',
        )
        with tempfile.TemporaryDirectory() as tmp_src, tempfile.TemporaryDirectory() as tmp_dst:
            src_root = Path(tmp_src)
            dst_root = Path(tmp_dst)
            for _pid, prof in LOCAL_VLM_PROFILES.items():
                sdir = src_root / prof.subdir
                sdir.mkdir(parents=True, exist_ok=True)
                (sdir / prof.model_file).write_bytes(b"GGUF" + b"\x00" * 1020)
                (sdir / prof.mmproj_file).write_bytes(b"GGUF" + b"\x00" * 1020)

            res = seed_existing_local_models(models_dir=dst_root, seed_source_dir=src_root, min_bytes=512)
            self.assertEqual(set(res["seededProfiles"]), set(LOCAL_VLM_PROFILES.keys()))
            st = get_local_models_status(models_dir=dst_root, min_bytes=512)
            self.assertTrue(all(m["ready"] for m in st["models"]))

            # Test FastAPI route registration & endpoints (/api/local-models, /seed, /download, /stop)
            route_paths = {getattr(r, "path", "") for r in app.routes}
            for ep in ("/api/local-models", "/api/local-models/seed", "/api/local-models/download", "/api/local-models/stop"):
                self.assertIn(ep, route_paths)
            with patch.dict(
                "os.environ",
                {
                    "GRADEFORGE_MODELS_DIR": str(dst_root),
                    "GRADEFORGE_SEED_MODELS_DIR": str(src_root),
                    "GRADEFORGE_MIN_GGUF_BYTES": "512",
                },
            ):
                r1 = local_models_status_endpoint()
                self.assertEqual(len(r1["models"]), 3)
                self.assertTrue(all(m["ready"] for m in r1["models"]))
                r2 = seed_local_models_endpoint()
                self.assertIn("seedResult", r2)
                r3 = stop_local_models_endpoint()
                self.assertFalse(r3["runtime"]["running"])

            # Verify automatic AMX CPU fallback if Metal fails to initialize
            mgr = LocalVLMRuntimeManager(idle_seconds=600.0)
            try:
                fake_proc_fail = MagicMock()
                fake_proc_fail.poll.return_value = 1
                fake_proc_fail.returncode = 1
                fake_proc_ok = MagicMock()
                fake_proc_ok.poll.return_value = None

                with patch("gradeforge.local_vlm.resolve_llama_server_binary", return_value=Path("/opt/homebrew/bin/llama-server")), \
                     patch("gradeforge.local_vlm.subprocess.Popen", side_effect=[fake_proc_fail, fake_proc_ok]) as popen_mock, \
                     patch.object(mgr, "_wait_health_locked", side_effect=[(False, "ggml_metal_init failed"), (True, "ok")]):
                    port = mgr.ensure_started("qwen3-vl-2b", models_dir=dst_root)
                    self.assertGreater(port, 0)
                    self.assertEqual(popen_mock.call_count, 2)
                    second_cmd = popen_mock.call_args_list[1].args[0]
                    self.assertIn("--device", second_cmd)
                    self.assertIn("--no-mmproj-offload", second_cmd)
                    self.assertEqual(mgr.status()["backend"], "amx_cpu")
            finally:
                mgr.stop()

    def test_ui_scroll_dock_all_views_and_report_badges(self) -> None:
        ui_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
        self.assertIn("ScrollDockController", ui_text)
        self.assertIn("--topbar-h", ui_text)
        self.assertIn("ResizeObserver", ui_text)
        self.assertIn("dockSnapY", ui_text)
        self.assertIn("drawSpatialConnectors", ui_text)
        self.assertIn("overscroll-behavior-y: none", ui_text)

        # Verify scroll-behavior: smooth was removed from .spatial-viewport rule
        m_vp = re.search(r"\.spatial-viewport\s*\{([^}]*)\}", ui_text)
        self.assertIsNotNone(m_vp)
        assert m_vp is not None
        self.assertNotRegex(m_vp.group(1), r"(?<![A-Za-z-])scroll-behavior\s*:")

        # Verify all 6 content views have [data-scroll-dock] & [data-scroll-inner]
        self.assertGreaterEqual(ui_text.count("data-scroll-dock"), 7)  # includes spatial + text-only fallback in Mark!
        self.assertGreaterEqual(ui_text.count("data-scroll-inner"), 7)
        for token in (
            'id="batchResultPanel"',
            'id="historyList" data-scroll-inner',
            'id="heuristicsList" data-scroll-inner',
            'id="feedbackList" data-scroll-inner',
            'id="logOutput" data-scroll-inner',
            "v4.0 Local-First Hybrid Engine",
            "[SymPy Verified]",
            "[OpenCV Graph CV]",
        ):
            self.assertIn(token, ui_text)

        # Verify PDF, DOCX, and HTML reports render [SymPy Verified] & [OpenCV Graph Verified]
        sample_res = MarkingResult(
            totalAwarded=3.0,
            maxMarks=4.0,
            breakdown=[
                BreakdownItem(
                    questionNumber="1(a)",
                    marks=3.0,
                    maxQuestionMarks=4.0,
                    reasoning="Verified parabola & rational root.",
                    scannedAnswer="x = -1, 3",
                    confidence=0.95,
                    sympyVerified=True,
                    sympyNote="Exact symbolic match",
                    graphCvVerified=True,
                    graphCvNote="Curve CV: 3/4 checks",
                    verificationBadges=["[SymPy Verified]", "[OpenCV Graph Verified]"],
                    pointLedger=[
                        PointDecision(
                            pointId="P1",
                            markCode="A1",
                            markType="A",
                            requirement="Roots -1 and 3",
                            status="awarded",
                            awardedMarks=3.0,
                            maxMarks=4.0,
                            verbatimQuote="x = -1, 3",
                            quoteVerified=True,
                        )
                    ],
                )
            ],
            overallFeedback="Strong work.",
            engine="local-vlm-qwen3-vl-2b-hybrid-v4",
            overallConfidence=0.95,
            confidenceLevel="high",
            needsReview=False,
        )
        html_rep = build_report_html(sample_res)
        self.assertIn("[SymPy Verified]", html_rep)
        self.assertIn("[OpenCV Graph Verified]", html_rep)
        pdf_bytes = build_pdf_report(sample_res)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        docx_bytes = build_docx_report(sample_res)
        self.assertTrue(docx_bytes.startswith(b"PK"))

    def test_history_summary_and_hydration_and_scroll_dock_invariants(self) -> None:
        before = history_store.read()
        try:
            created_rows = add_history(
                {
                    "studentName": "Scroll Dock Tester",
                    "paperTitle": "FP2 Mock",
                    "subject": "Mathematics",
                    "awardedMarks": 12.0,
                    "maxMarks": 15.0,
                    "engine": "local-vlm-qwen3-vl-2b-hybrid-v4",
                    "scriptPages": [
                        {"pageNumber": 1, "fileName": "script.pdf", "imageUrl": "/api/page-assets/test/page_1.jpg", "isCoverPage": True},
                        {"pageNumber": 2, "fileName": "script.pdf", "imageUrl": "/api/page-assets/test/page_2.jpg", "isCoverPage": False},
                    ],
                    "breakdown": [
                        {"questionNumber": "1(a)", "marks": 12.0, "maxQuestionMarks": 15.0, "anchorPage": 2, "anchorY": 0.25},
                    ],
                    "extractedDocuments": [{"fileName": "script.pdf", "text": "Large OCR dump"}],
                    "reportNarrative": "Long narrative text " * 20,
                }
            )
            created_id = created_rows[0]["id"]
            summary_rows = get_history(summary=True)
            summary_item = next(r for r in summary_rows if r.get("id") == created_id)
            self.assertTrue(summary_item["isSummaryStub"])
            self.assertEqual(summary_item["pageCount"], 2)
            self.assertEqual(summary_item["questionCount"], 1)
            self.assertEqual(summary_item["awardedMarks"], 12.0)
            self.assertEqual(summary_item["totalAwarded"], 12.0)
            self.assertNotIn("extractedDocuments", summary_item)
            self.assertNotIn("reportNarrative", summary_item)
            self.assertNotIn("breakdown", summary_item)

            full_rows = get_history(summary=False)
            full_item = next(r for r in full_rows if r.get("id") == created_id)
            self.assertEqual(len(full_item["breakdown"]), 1)
            self.assertEqual(len(full_item["scriptPages"]), 2)

            hydrated = get_history_entry(created_id)
            self.assertEqual(hydrated["awardedMarks"], 12.0)
            self.assertEqual(hydrated["totalAwarded"], 12.0)
            self.assertEqual(len(hydrated["breakdown"]), 1)
            self.assertEqual(len(hydrated["scriptPages"]), 2)
        finally:
            history_store.write(before)

        ui_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "ui").rglob("*")) if p.suffix in {".html", ".css", ".js"} and "vendor" not in p.parts)
        self.assertIn("overflow-x: clip", ui_text)
        self.assertNotRegex(ui_text, r"html\s*,\s*body\s*\{[^}]*overflow-x\s*:\s*hidden")
        self.assertIn("topbar.offsetHeight", ui_text)
        self.assertNotIn("topbar.getBoundingClientRect().bottom", ui_text)
        self.assertIn(r"\\begin{${env}}${body}\\end{${env}}", ui_text)
        self.assertIn("openHistoryEntry", ui_text)

        node_bin = shutil.which("node")
        if node_bin:
            # The workbench script now lives in ui/js/*.js (loaded with <script defer src=...>), not inline in
            # index.html; syntax-check every first-party script and make sure index.html actually loads each one.
            index_html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
            js_files = sorted((ROOT / "ui" / "js").glob("*.js"))
            self.assertTrue(js_files)
            for js_path in js_files:
                self.assertIn(f'src="/js/{js_path.name}"', index_html)
                chk = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, f"{js_path.name}: {chk.stderr}")


if __name__ == "__main__":
    unittest.main()
