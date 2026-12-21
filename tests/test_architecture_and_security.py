from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import asyncio

from gradeforge.api_config import load_api_config, save_api_config
from gradeforge.auth import get_or_create_server_token
from gradeforge.benchmark import BenchmarkSetup, load_benchmark_suite, run_accuracy_benchmark
from gradeforge.config import ROOT_DIR, UI_DIR
from gradeforge.db import get_job_state, recover_interrupted_jobs_on_startup, save_job_state
from gradeforge.logging_utils import read_log_tail, rotate_logs_if_needed
from gradeforge.server import app
from gradeforge.storage import SqliteListStore
from gradeforge.telemetry import record_provider_call_metric, summarize_provider_metrics


class ArchitectureSecurityPersistenceTests(unittest.TestCase):
    def test_monoliths_split_into_small_focused_modules(self) -> None:
        facade_limits = {
            "rubric.py": 300,
            "spatial_layout.py": 200,
            "precision.py": 250,
            "generative_ai.py": 150,
        }
        for fname, limit in facade_limits.items():
            lines = (ROOT_DIR / "gradeforge" / fname).read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(lines), limit, f"{fname} should be a compact facade <= {limit} lines")

        expected_submodules = [
            "rubric_patterns.py",
            "rubric_mapping.py",
            "rubric_parser.py",
            "rubric_rules_scorer.py",
            "spatial_ocr_lines.py",
            "spatial_page_signals.py",
            "spatial_pages.py",
            "spatial_zones.py",
            "spatial_alignment.py",
            "precision_rubric.py",
            "precision_context.py",
            "precision_prose.py",
            "precision_gates.py",
            "precision_finalize.py",
            "gen_json_repair.py",
            "gen_reorg_and_batches.py",
            "gen_prompts.py",
            "gen_orchestrator.py",
        ]
        for sub in expected_submodules:
            p = ROOT_DIR / "gradeforge" / sub
            self.assertTrue(p.exists(), f"Missing split submodule {sub}")
            self.assertLessEqual(len(p.read_text(encoding="utf-8").splitlines()), 1600, f"{sub} exceeds 1600 lines")

        ui_index_lines = (UI_DIR / "index.html").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(ui_index_lines), 1100)
        for asset in (
            UI_DIR / "styles" / "base.css",
            UI_DIR / "styles" / "workbench.css",
            UI_DIR / "js" / "i18n_and_state.js",
            UI_DIR / "js" / "jobs_and_settings.js",
            UI_DIR / "js" / "spatial_layout_ui.js",
            UI_DIR / "js" / "workbench_renderer.js",
            UI_DIR / "js" / "history_metrics_auth.js",
        ):
            self.assertTrue(asset.exists(), f"Missing extracted UI asset {asset}")
            self.assertLessEqual(len(asset.read_text(encoding="utf-8").splitlines()), 1500)

    def test_legacy_third_party_ip_removed_and_keys_scrubbed_from_json(self) -> None:
        banned_ip = ".".join(("47", "96", "114", "112"))
        for folder in (ROOT_DIR / "gradeforge", UI_DIR):
            for p in folder.rglob("*"):
                if p.is_file() and p.suffix in {".py", ".html", ".css", ".js"}:
                    self.assertNotIn(banned_ip, p.read_text(encoding="utf-8"), f"Found legacy IP in {p}")

        with tempfile.TemporaryDirectory(prefix="gf_kc_") as tmp:
            cfg_path = Path(tmp) / "api_config.json"
            with patch("gradeforge.api_config.API_CONFIG_FILE", cfg_path):
                save_api_config(
                    {
                        "provider": "kimi",
                        "baseUrl": "https://api.moonshot.cn/v1",
                        "model": "kimi-k2.6",
                        "apiKey": "sk-secret-keychain-only-9999",
                        "providerKeys": {"gemini": "AIza-secret-gemini-8888"},
                    }
                )
                raw_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(raw_disk["apiKey"], "")
                self.assertEqual(raw_disk["providerKeys"], {})

                loaded = load_api_config()
                self.assertEqual(loaded["apiKey"], "sk-secret-keychain-only-9999")
                self.assertEqual(loaded["providerKeys"]["gemini"], "AIza-secret-gemini-8888")

    def test_sqlite_history_migration_and_persistent_job_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gf_db_") as tmp:
            tmp_dir = Path(tmp)
            legacy_json = tmp_dir / "history.json"
            db_path = tmp_dir / "gradeforge.db"
            legacy_json.write_text(
                json.dumps(
                    [
                        {"id": "history_old1", "studentName": "Alice", "awardedMarks": 72, "maxMarks": 75},
                        {"id": "history_old2", "studentName": "Bob", "awardedMarks": 64, "maxMarks": 75},
                    ]
                ),
                encoding="utf-8",
            )
            store = SqliteListStore("history", legacy_json_path=legacy_json, db_path=db_path)
            rows = store.read()
            self.assertEqual([r["id"] for r in rows], ["history_old1", "history_old2"])
            self.assertEqual(json.loads(legacy_json.read_text(encoding="utf-8")), [])

            store.prepend({"id": "history_new", "studentName": "Charlie", "awardedMarks": 75, "maxMarks": 75}, prefix="history")
            self.assertEqual(store.count(), 3)
            self.assertEqual(store.get("history_old1")["studentName"], "Alice")

            # Persistent jobs survive restart and in-flight jobs transition to interrupted
            save_job_state("job_running_1", {"status": "processing", "progress": 48, "stage": "Pass 1 grading"}, db_path=db_path)
            save_job_state("job_done_1", {"status": "completed", "progress": 100, "stage": "Completed."}, db_path=db_path)
            recovered = recover_interrupted_jobs_on_startup(db_path=db_path)
            self.assertEqual(recovered, 1)
            self.assertEqual(get_job_state("job_running_1", db_path=db_path)["status"], "interrupted")
            self.assertEqual(get_job_state("job_done_1", db_path=db_path)["status"], "completed")

    def test_log_rotation_and_provider_cost_speed_telemetry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gf_log_tel_") as tmp:
            tmp_dir = Path(tmp)
            log_path = tmp_dir / "gradeforge.log"
            log_path.write_text("A" * 12000 + "\nTAIL_MARKER_OK\n", encoding="utf-8")
            rotated = rotate_logs_if_needed(log_path, max_bytes=4096, backup_count=2)
            self.assertTrue(rotated)
            self.assertTrue((tmp_dir / "gradeforge.log.1").exists())
            self.assertIn("TAIL_MARKER_OK", read_log_tail(max_chars=500, log_path=log_path))

            db_path = tmp_dir / "metrics.db"
            record_provider_call_metric(
                provider="kimi",
                model="kimi-k2.6",
                latency_ms=800.0,
                status="ok",
                usage={"prompt_tokens": 2000, "completion_tokens": 500, "total_tokens": 2500},
                db_path=db_path,
            )
            record_provider_call_metric(
                provider="kimi",
                model="kimi-k2.6",
                latency_ms=400.0,
                status="error",
                error_message="HTTP 429 rate limit",
                db_path=db_path,
            )
            summary = summarize_provider_metrics(db_path=db_path)
            self.assertEqual(summary["totals"]["calls"], 2)
            self.assertEqual(summary["totals"]["errorCalls"], 1)
            # 2000 * $0.95/1M + 500 * $4.00/1M = $0.0019 + $0.0020 = $0.0039
            self.assertAlmostEqual(summary["totals"]["totalCostUsd"], 0.0039, places=6)
            self.assertEqual(summary["models"][0]["outputTokensPerSec"], 625.0)

    @staticmethod
    def _asgi_call(method: str, path: str, headers: dict[str, str] | None = None, json_body: dict | None = None) -> tuple[int, dict[str, str], bytes]:
        raw_body = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        hdr_list = [(b"host", b"127.0.0.1:8765")]
        if json_body is not None:
            hdr_list.append((b"content-type", b"application/json"))
        for k, v in (headers or {}).items():
            hdr_list.append((k.lower().encode("latin-1"), v.encode("latin-1")))

        async def _run():
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method.upper(),
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": b"",
                "headers": hdr_list,
                "client": ("127.0.0.1", 54321),
                "server": ("127.0.0.1", 8765),
            }
            sent = False
            status_code = 500
            resp_headers: dict[str, str] = {}
            chunks: list[bytes] = []

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw_body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message):
                nonlocal status_code
                if message["type"] == "http.response.start":
                    status_code = int(message["status"])
                    for hk, hv in message.get("headers") or []:
                        resp_headers[hk.decode("latin-1").lower()] = hv.decode("latin-1")
                elif message["type"] == "http.response.body":
                    chunks.append(message.get("body", b""))

            await app(scope, receive, send)
            return status_code, resp_headers, b"".join(chunks)

        return asyncio.run(_run())

    def test_nonlocal_http_authentication_gate_and_vlm_endpoint(self) -> None:
        # Local loopback works unauthenticated by default
        code, _, _ = self._asgi_call("GET", "/api/status")
        self.assertEqual(code, 200)

        # Non-local forwarded request is rejected without token
        code_remote, _, _ = self._asgi_call("GET", "/api/status", headers={"X-Forwarded-For": "203.0.113.25"})
        self.assertEqual(code_remote, 401)

        token = get_or_create_server_token()
        code_authed, _, _ = self._asgi_call(
            "GET",
            "/api/status",
            headers={"X-Forwarded-For": "203.0.113.25", "Authorization": f"Bearer {token}"},
        )
        self.assertEqual(code_authed, 200)

        # Cookie login flow under GRADEFORGE_REQUIRE_AUTH=1
        with patch.dict(os.environ, {"GRADEFORGE_REQUIRE_AUTH": "1"}):
            self.assertEqual(self._asgi_call("GET", "/api/metrics")[0], 401)
            login_code, login_hdrs, _ = self._asgi_call("POST", "/api/auth/login", json_body={"token": token})
            self.assertEqual(login_code, 200)
            cookie_pair = login_hdrs.get("set-cookie", "").split(";", 1)[0]
            self.assertTrue(cookie_pair.startswith("gf_session="))
            self.assertEqual(self._asgi_call("GET", "/api/metrics", headers={"Cookie": cookie_pair})[0], 200)

        # Verify retired legacy files are removed and documented in docs/LEGACY_HISTORY.md
        legacy_doc = (ROOT_DIR / "docs" / "LEGACY_HISTORY.md").read_text(encoding="utf-8")
        self.assertIn("desktop_ui.py", legacy_doc)
        self.assertIn("vlm_pipeline.py", legacy_doc)
        self.assertFalse((ROOT_DIR / "gradeforge" / "vlm_pipeline.py").exists())
        self.assertFalse((ROOT_DIR / "gradeforge" / "desktop_ui.py").exists())
        self.assertFalse((ROOT_DIR / "start_ui.command").exists())

    def test_accuracy_benchmark_harness_scores_per_question_marks(self) -> None:
        manifest_path = ROOT_DIR / "benchmarks" / "ground_truth_suite.json"
        suite = load_benchmark_suite(manifest_path)
        self.assertEqual(len(suite["scripts"]), 10)

        def fake_workflow(**kwargs):
            title = kwargs.get("paper_title", "")
            if "Q3" in title:
                bd = [
                    SimpleNamespace(questionNumber="3(a)", marks=4.0, maxQuestionMarks=4.0),
                    SimpleNamespace(questionNumber="3(b)", marks=3.0, maxQuestionMarks=3.0),
                ]
                tot = 7.0
            else:
                bd = [SimpleNamespace(questionNumber="1", marks=3.0, maxQuestionMarks=4.0)]
                tot = 3.0
            return SimpleNamespace(result=SimpleNamespace(breakdown=bd, totalAwarded=tot))

        report = run_accuracy_benchmark(
            manifest_path=manifest_path,
            setups=[BenchmarkSetup(name="Mock Hybrid K2.6", model="kimi:kimi-k2.6", ocr_mode="hybrid_multimodal")],
            limit_scripts=2,
            workflow_runner=fake_workflow,
        )
        s0 = report["setups"][0]
        # T01 Q1: 3/4 vs GT 3/4 (exact); T02 Q3(a): 4/4 vs GT 4/4 (exact); T02 Q3(b): 3/3 vs GT 2/3 (+1 delta)
        self.assertEqual(s0["questions_evaluated"], 3)
        self.assertAlmostEqual(s0["exact_question_match_rate"], 2 / 3, places=3)
        self.assertEqual(s0["within_one_mark_rate"], 1.0)
        self.assertAlmostEqual(s0["question_mae"], 1 / 3, places=3)

    def test_apple_sf_symbol_assets_replace_inline_svg_icons(self) -> None:
        import re
        from PIL import Image

        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<svg", index_html.lower())

        base_css = (UI_DIR / "styles" / "base.css").read_text(encoding="utf-8")
        refs = set(re.findall(r"/assets/sf/([A-Za-z0-9._-]+\.png)", index_html + "\n" + base_css))
        self.assertGreaterEqual(len(refs), 28)

        sf_dir = UI_DIR / "assets" / "sf"
        for filename in sorted(refs):
            asset = sf_dir / filename
            self.assertTrue(asset.exists(), f"Missing Apple SF Symbol asset: {asset}")
            self.assertGreater(asset.stat().st_size, 100, f"Empty Apple SF Symbol asset: {asset}")
            with Image.open(asset) as img:
                rgba = img.convert("RGBA")
                alpha_hist = rgba.getchannel("A").histogram()
                non_transparent = sum(alpha_hist[1:])
                self.assertGreater(non_transparent, 50, f"Blank alpha channel in {asset}")

    def test_apple_dark_mode_and_progressive_disclosure(self) -> None:
        base_css = (UI_DIR / "styles" / "base.css").read_text(encoding="utf-8")
        wb_css = (UI_DIR / "styles" / "workbench.css").read_text(encoding="utf-8")
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        i18n_js = (UI_DIR / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        swift_src = (ROOT_DIR / "packaging" / "macos" / "GradeForgeApp.swift").read_text(encoding="utf-8")

        self.assertIn('[data-theme="dark"]', base_css)
        self.assertIn("color-scheme: dark;", base_css)
        self.assertIn('[data-theme="dark"] .script-page-card', wb_css)
        self.assertIn('id="themeToggle"', index_html)
        theme_line = next(line for line in index_html.splitlines() if 'id="themeToggle"' in line)
        self.assertNotIn("hidden", theme_line)

        pop_start = index_html.index('id="topMorePopover"')
        pop_end = index_html.index("</nav>", pop_start)
        self.assertNotIn('data-tab="api"', index_html[pop_start:pop_end])
        self.assertIn('id="moreOpenSettingsBtn"', index_html[pop_start:pop_end])
        self.assertIn("data-i18n=\"paperOptionsSummary\"", index_html)
        self.assertIn("data-i18n=\"advancedCalibrationSummary\"", index_html)
        self.assertGreaterEqual(index_html.count('<details class="adv-details"'), 8)

        self.assertIn("gradeforgeSetTheme", i18n_js)
        self.assertIn("gradeforgeSetTheme", swift_src)
        self.assertIn("prefers-color-scheme: dark", i18n_js)

    def test_minimal_centered_navigation_without_brand_and_full_zh_i18n(self) -> None:
        import subprocess

        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        base_css = (UI_DIR / "styles" / "base.css").read_text(encoding="utf-8")
        swift_src = (ROOT_DIR / "packaging" / "macos" / "GradeForgeApp.swift").read_text(encoding="utf-8")
        i18n_js = (UI_DIR / "js" / "i18n_and_state.js").read_text(encoding="utf-8")

        # Brand lockup removed from HTML splash, HTML header, and Swift pre-WebKit splash
        self.assertNotIn('<div class="brand"', index_html)
        self.assertNotIn("boot-splash-title", index_html)
        self.assertNotIn("boot-logo-svg", index_html)
        self.assertNotIn("<h1>GradeForge</h1>", swift_src)
        self.assertIn('class="topbar-left-spacer"', index_html)

        # True geometric horizontal centering of top navigation choices
        self.assertIn("grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);", base_css)
        self.assertIn("justify-self: center;", base_css)

        # Native Chinese CJK typography and comprehensive declarative wiring
        self.assertIn('html[lang^="zh"]', base_css)
        self.assertGreaterEqual(index_html.count("data-i18n="), 95)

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
        self.assertGreaterEqual(parsed["enCount"], 180)
        self.assertEqual(parsed["missing"], [])

    def test_section_navigation_uses_navigation_semantics_and_current_page_state(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        i18n_js = (UI_DIR / "js" / "i18n_and_state.js").read_text(encoding="utf-8")

        self.assertIn('<nav class="top-tabs" data-i18n-aria-label="navSectionsAria"', index_html)
        self.assertNotIn('role="tablist"', index_html)
        self.assertIn('id="prefOpenApiEngineBtn" aria-controls="view-api"', index_html)
        for section in ("mark", "batch", "history", "api", "heuristics", "feedback", "logs"):
            self.assertIn(f'aria-controls="view-{section}"', index_html)
        self.assertIn('data-tab="mark" type="button" aria-current="page" aria-controls="view-mark"', index_html)
        self.assertIn('button.setAttribute("aria-current", "page")', i18n_js)
        self.assertIn('button.removeAttribute("aria-current")', i18n_js)

    def test_subtle_question_pills_and_apple_menu_settings_accent_colors(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        base_css = (UI_DIR / "styles" / "base.css").read_text(encoding="utf-8")
        wb_css = (UI_DIR / "styles" / "workbench.css").read_text(encoding="utf-8")
        i18n_js = (UI_DIR / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        wb_js = (UI_DIR / "js" / "workbench_renderer.js").read_text(encoding="utf-8")
        swift_src = (ROOT_DIR / "packaging" / "macos" / "GradeForgeApp.swift").read_text(encoding="utf-8")

        self.assertTrue((UI_DIR / "assets" / "sf" / "gearshape.png").exists())
        for hook in ('id="openSettingsBtn"', 'id="moreOpenSettingsBtn"', 'id="appleSettingsModal"', 'id="prefAccentSwatches"'):
            self.assertIn(hook, index_html)

        for accent in ("blue", "purple", "pink", "red", "orange", "amber", "green", "graphite"):
            self.assertIn(f'html[data-accent="{accent}"]', base_css)
            self.assertIn(f'html[data-theme="dark"][data-accent="{accent}"]', base_css)

        self.assertIn(".q-pill-dot", base_css)
        self.assertIn("q-pill-dot", wb_js)
        self.assertIn("q-pill-score", wb_js)
        self.assertIn(".settings-modal-card", wb_css)
        self.assertIn("openAppleSettingsModal", i18n_js)
        self.assertIn("openAppleSettingsModal", swift_src)

    def test_apple_hig_colors_flat_controls_circle_close_and_live_settings(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        base_css = (UI_DIR / "styles" / "base.css").read_text(encoding="utf-8")
        wb_css = (UI_DIR / "styles" / "workbench.css").read_text(encoding="utf-8")
        wb_js = (UI_DIR / "js" / "workbench_renderer.js").read_text(encoding="utf-8")
        jobs_js = (UI_DIR / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        i18n_js = (UI_DIR / "js" / "i18n_and_state.js").read_text(encoding="utf-8")

        self.assertTrue((UI_DIR / "assets" / "sf" / "xmark.png").exists())
        self.assertIn(".sf-xmark", base_css)

        for hex_col in ("#007aff", "#af52de", "#ff2d55", "#ff3b30", "#ff9500", "#ffcc00", "#34c759", "#8e8e93"):
            self.assertIn(hex_col, base_css)
            self.assertIn(hex_col, index_html)

        for legacy_hex in ("#15803d", "#b45309", "#b91c1c", "#8e44ad", "#e0246a", "#f2f4f8"):
            self.assertNotIn(legacy_hex, base_css)
            self.assertNotIn(legacy_hex, wb_css)

        self.assertIn(".apple-close-circle", base_css)
        self.assertIn('class="apple-close-circle" id="closeSettingsModalButton"', index_html)
        self.assertIn('class="apple-close-circle" id="closeOnboardingBtn"', index_html)
        self.assertIn('class="apple-close-circle" type="button" id="closeMarkingWindowBtn"', wb_js)
        self.assertIn('class="apple-close-circle" type="button" id="persistentDismissCurrentBtn"', jobs_js)
        self.assertNotIn("closePreviousSessionBtn", wb_js)
        self.assertNotIn("prevSessionBannerHtml", wb_js)

        self.assertIn('id="markingConfidenceCanton" ${showCanton ? "" : "hidden"}', wb_js)
        self.assertNotIn("result.engine", wb_js)
        self.assertNotIn(".confidence-canton.needs-revision", wb_css)
        self.assertIn("showReviewNotes: false", i18n_js)
        self.assertIn('id="prefShowReviewNotes"', index_html)

        self.assertGreaterEqual((base_css + wb_css).count("var(--ui-scale"), 25)
        self.assertIn("--glass-saturate", base_css)
        self.assertIn("--ov-fill-alpha", wb_css)

    def test_apple_onboarding_tutorial_keychain_isolation_and_sealed_vault(self) -> None:
        import subprocess
        import sys
        from gradeforge.keychain import active_keychain_service, get_secret, set_secret

        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        hist_js = (UI_DIR / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")
        i18n_js = (UI_DIR / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        swift_src = (ROOT_DIR / "packaging" / "macos" / "GradeForgeApp.swift").read_text(encoding="utf-8")

        for marker in ('id="appleOnboardingModal"', 'id="prefOpenTutorialBtn"', 'id="onboardingStepMount"'):
            self.assertIn(marker, index_html)
        for fn in ("openAppleOnboardingModal", "maybeShowStartupOnboarding", "bindAppleOnboarding"):
            self.assertIn(fn, hist_js)
        self.assertIn("maybeShowStartupOnboarding", i18n_js)
        self.assertNotIn("openAppleOnboardingModal", swift_src)
        self.assertNotIn("showApiTab", swift_src)
        self.assertIn("openAppSettings", swift_src)
        self.assertNotIn("moreOpenTutorialBtn", index_html + hist_js)
        self.assertNotIn('id="apiKeyModal"', index_html)
        self.assertNotIn('data-tab="api"', index_html)
        jobs_js = (UI_DIR / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        self.assertNotIn("openApiKeyModal", jobs_js + i18n_js)
        self.assertNotIn('activateTab("api")', jobs_js + hist_js)
        self.assertEqual(i18n_js.count('activateTab("api")'), 1)
        self.assertIn('$("#prefOpenTutorialBtn")', hist_js)
        self.assertIn('value="openai-compatible"', index_html)
        self.assertIn("GRADEFORGE_VAULT_SESSION_TOKEN", swift_src)
        self.assertIn("GRADEFORGE_SHAREABLE_BUILD", swift_src)

        with patch.dict(os.environ, {"GRADEFORGE_KEYCHAIN_SERVICE": "app.gradeforge.test.isolated"}):
            self.assertEqual(active_keychain_service(), "app.gradeforge.test.isolated")
            set_secret("unit_iso_acct", "sk-test-iso-secret", ephemeral=True)
            self.assertEqual(get_secret("unit_iso_acct", ephemeral=True), "sk-test-iso-secret")

        # Verify sealed WebView middleware blocks external requests and sets session cookie via ?gf_seal=
        with patch.dict(os.environ, {"GRADEFORGE_VAULT_SESSION_TOKEN": "unit-seal-secret-123"}):
            c_unsealed, _, _ = self._asgi_call("GET", "/api/status")
            self.assertEqual(c_unsealed, 403)
            c_hdr, _, _ = self._asgi_call("GET", "/api/status", headers={"X-GradeForge-Seal": "unit-seal-secret-123"})
            self.assertEqual(c_hdr, 200)

        # Verify vault_compiler strips docstrings, encrypts bytes, and boots modules cleanly
        import ast
        import importlib.util

        vc_spec = importlib.util.spec_from_file_location("gf_vault_compiler", ROOT_DIR / "packaging" / "vault_compiler.py")
        self.assertIsNotNone(vc_spec)
        self.assertIsNotNone(vc_spec.loader)
        vc_mod = importlib.util.module_from_spec(vc_spec)
        vc_spec.loader.exec_module(vc_mod)

        sample_ast = ast.parse('"""Secret module doc"""\nfrom __future__ import annotations\ndef f():\n    """Secret fn doc"""\n    return 42\n')
        stripped = vc_mod._DocstringStripper().visit(sample_ast)
        dumped = ast.unparse(ast.fix_missing_locations(stripped))
        self.assertNotIn("Secret module doc", dumped)
        self.assertNotIn("Secret fn doc", dumped)
        self.assertTrue(dumped.lstrip().startswith("from __future__ import annotations"))
        # Verify real tiny Mach-O vault compilation and in-memory execution in isolated subprocess
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pkg = td_path / "gradeforge"
            pkg.mkdir()
            (pkg / "__init__.py").write_text('"""pkg doc"""\nVAL = "OK_VAULT"\n', encoding="utf-8")
            (td_path / "run.py").write_text('def main():\n    return "MAIN_OK"\n', encoding="utf-8")
            ui_sub = td_path / "ui" / "js"
            ui_sub.mkdir(parents=True)
            (td_path / "ui" / "index.html").write_text("<!-- secret comment --><html><body>HI_VAULT</body></html>", encoding="utf-8")
            (ui_sub / "a.js").write_text("console.log('VAULT_JS_OK');", encoding="utf-8")
            payload = td_path / "out_payload"
            bdir = td_path / "bld"

            so_path = vc_mod.compile_encrypted_vault(td_path, payload, bdir)
            self.assertTrue(so_path.exists())
            raw_so = so_path.read_bytes()
            self.assertNotIn(b"HI_VAULT", raw_so)
            self.assertNotIn(b"VAULT_JS_OK", raw_so)
            self.assertNotIn(b"pkg doc", raw_so)

            probe = (
                "import sys; sys.path.insert(0, '.'); import _gf_vault; _gf_vault.install_finder(); "
                "import gradeforge; "
                "assert gradeforge.VAL == 'OK_VAULT' and gradeforge.__doc__ is None; "
                "html, mime = _gf_vault.get_ui_asset('index.html'); "
                "assert b'HI_VAULT' in html and b'secret comment' not in html and 'text/html' in mime; "
                "print('MINI_VAULT_OK')"
            )
            res = subprocess.run([sys.executable, "-B", "-c", probe], cwd=payload, capture_output=True, text=True, check=True)
            self.assertIn("MINI_VAULT_OK", res.stdout)

    def test_shareable_persistent_keychain_and_single_shot_onboarding(self) -> None:
        from gradeforge import api_config

        share_cfg = Path.home() / "Library" / "Application Support" / "GradeForgeApp" / "data" / "api_config.json"
        with (
            patch.object(api_config, "API_CONFIG_FILE", share_cfg),
            patch.object(api_config, "_is_unit_test_process", return_value=False),
            patch.dict(
                os.environ,
                {
                    "GRADEFORGE_SHAREABLE_BUILD": "1",
                    "GRADEFORGE_IGNORE_BUNDLED_KEYS": "1",
                    "GRADEFORGE_KEYCHAIN_BACKEND": "",
                },
                clear=False,
            ),
        ):
            self.assertEqual(api_config._secret_scope_and_mode(), ("primary", False))

        with tempfile.TemporaryDirectory(prefix="gf_onboard_") as tmp:
            cfg_path = Path(tmp) / "api_config.json"
            with patch.object(api_config, "API_CONFIG_FILE", cfg_path):
                masked_init = api_config.masked_api_config()
                self.assertFalse(masked_init["onboardingCompleted"])

                masked_seen = save_api_config({"onboardingCompleted": True})
                self.assertTrue(masked_seen["onboardingCompleted"])
                raw_seen = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertTrue(raw_seen["onboardingCompleted"])

                # Saving an API key once persists it across reloads and locks onboardingCompleted=True
                cfg_path.unlink()
                masked_saved = save_api_config(
                    {
                        "provider": "deepseek",
                        "baseUrl": "https://api.deepseek.com/v1",
                        "model": "deepseek-flash",
                        "apiKey": "sk-persist-once-9876",
                    }
                )
                self.assertTrue(masked_saved["apiKeySet"])
                self.assertTrue(masked_saved["onboardingCompleted"])
                reloaded = load_api_config()
                self.assertEqual(reloaded["apiKey"], "sk-persist-once-9876")
                self.assertTrue(reloaded["onboardingCompleted"])

                # Reopening after dismissal without entering a key must stay one-shot (onboardingCompleted stays True)
                masked_after = save_api_config({"clearApiKey": True, "onboardingCompleted": True})
                self.assertTrue(masked_after["onboardingCompleted"])

        hist_js = (ROOT_DIR / "ui" / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")
        jobs_js = (ROOT_DIR / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        self.assertIn("/api/api-config/claim-onboarding", hist_js)
        self.assertIn("applySavedApiConfigState", jobs_js)


if __name__ == "__main__":
    unittest.main()
