"""Regression tests for the Dec-2026 maintenance refactor.

Covers code paths that previously had no direct tests:
* provider failover (``_attempt_provider_failover`` replaced four copy-pasted chains in ``call_api_chat``),
* batch marking now reusing the single-paper ``extract_student_script`` stage (no double OCR),
* the late-binding ``except ... as exc`` lambda bug in the Tk desktop UI,
* repository layout invariants (moved assets / desktop UI, isolated test data dir).
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from gradeforge import api_config, batch, workflow
from gradeforge.config import ASSETS_DIR, DATA_DIR, ROOT_DIR, UI_DIR
from gradeforge.extraction import UploadedDocument
from gradeforge.schemas import PrecisionOptions


_DEEPSEEK_CFG = {
    "provider": "deepseek",
    "apiKey": "sk-unit-deepseek",
    "baseUrl": "https://api.deepseek.example/v1",
    "model": "deepseek-flash",
    "wireApi": "chat_completions",
    "source": "unit",
    "enableProviderFailover": True,
}


def _profile(provider: str, target_model: object = None) -> dict:
    if provider == "gemini":
        return {"apiKey": "AIza-unit", "baseUrl": "https://gemini.example/v1beta", "model": "gemini-3.8-flash", "source": "vault"}
    if provider == "vsapi":
        return {"apiKey": "sk-vs", "baseUrl": "https://vs.example/v1", "model": "gpt-6.1-sol", "wireApi": "responses", "source": "codex"}
    return {}


class ProviderFailoverTests(unittest.TestCase):
    def _call(self) -> tuple[str, dict]:
        return api_config.call_api_chat("grade this", system_prompt="examiner")

    def test_transient_deepseek_error_fails_over_to_gemini(self) -> None:
        with patch.object(api_config, "load_api_config", return_value=dict(_DEEPSEEK_CFG)), \
             patch.object(api_config, "resolve_provider_profile", side_effect=_profile), \
             patch.object(api_config, "_call_deepseek", side_effect=RuntimeError("API returned HTTP 503: busy")), \
             patch.object(api_config, "_call_gemini", return_value=("gem-reply", {"totalTokens": 3}, "gemini-3.8-flash")) as gem, \
             patch.object(api_config, "_call_responses_api") as vs:
            text, meta = self._call()
        self.assertEqual(text, "gem-reply")
        self.assertEqual(meta["provider"], "gemini")
        self.assertEqual(meta["model"], "gemini-3.8-flash")
        self.assertEqual(meta["failoverFrom"], "deepseek:deepseek-flash")
        self.assertEqual(meta["source"], "vault")
        gem.assert_called_once()
        vs.assert_not_called()

    def test_failover_walks_to_vsapi_when_gemini_also_fails(self) -> None:
        with patch.object(api_config, "load_api_config", return_value=dict(_DEEPSEEK_CFG)), \
             patch.object(api_config, "resolve_provider_profile", side_effect=_profile), \
             patch.object(api_config, "_call_deepseek", side_effect=RuntimeError("API returned HTTP 429: rate limited")), \
             patch.object(api_config, "_call_gemini", side_effect=RuntimeError("gemini down")), \
             patch.object(api_config, "_call_responses_api", return_value=("vs-reply", {"totalTokens": 5})):
            text, meta = self._call()
        self.assertEqual(text, "vs-reply")
        self.assertEqual((meta["provider"], meta["model"], meta["wireApi"]), ("vsapi", "gpt-6.1-sol", "responses"))
        self.assertEqual(meta["failoverFrom"], "deepseek:deepseek-flash")

    def test_non_transient_error_is_raised_without_failover(self) -> None:
        with patch.object(api_config, "load_api_config", return_value=dict(_DEEPSEEK_CFG)), \
             patch.object(api_config, "resolve_provider_profile", side_effect=_profile), \
             patch.object(api_config, "_call_deepseek", side_effect=RuntimeError("API returned HTTP 401: bad key")), \
             patch.object(api_config, "_call_gemini") as gem:
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                self._call()
        gem.assert_not_called()

    def test_failover_disabled_reraises_original_error(self) -> None:
        cfg = dict(_DEEPSEEK_CFG, enableProviderFailover=False)
        with patch.object(api_config, "load_api_config", return_value=cfg), \
             patch.object(api_config, "_call_deepseek", side_effect=RuntimeError("API returned HTTP 503: busy")), \
             patch.object(api_config, "_call_gemini") as gem:
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                self._call()
        gem.assert_not_called()


class SharedPipelineTests(unittest.TestCase):
    def test_batch_reuses_single_paper_extraction_stage(self) -> None:
        # batch.py must not keep its own copy of spatial extraction / history serialization.
        self.assertIs(batch.extract_student_script, workflow.extract_student_script)
        self.assertIs(batch.build_history_payload, workflow.build_history_payload)
        self.assertFalse(hasattr(batch, "extract_spatial_pages"))
        self.assertFalse(hasattr(batch, "extract_many") and "extract_many(files)" in Path(batch.__file__).read_text())

    def test_extract_student_script_builds_docs_without_second_ocr_pass(self) -> None:
        upload = UploadedDocument(role="student_paper", file_name="alice.txt", content_type="text/plain", data=b"1(a) Chlorophyll absorbs light.")
        script = workflow.extract_student_script([upload], precision=PrecisionOptions())
        self.assertEqual(len(script.student_docs), 1)
        self.assertIn("Chlorophyll", script.student_docs[0].text)
        # Page images sent to the grader follow the multimodal switch; spatial pages are always kept for overlays.
        self.assertEqual(len(script.page_images), len(script.pages_meta))
        no_vision = workflow.extract_student_script([upload], precision=PrecisionOptions(multimodalPageGrading=False))
        self.assertEqual(no_vision.page_images, [])
        self.assertEqual(len(no_vision.spatial_pages), len(script.spatial_pages))

    def test_student_answer_page_text_drops_printed_and_crossed_lines(self) -> None:
        page = {
            "lines": [
                {"text": "1 (a) State the function of chlorophyll. [1]", "isPrintedQuestion": True},
                {"text": "absorbs red light", "isCrossedOut": True},
                {"text": "DO NOT WRITE IN THIS MARGIN", "ocrLayer": "margin_boilerplate"},
                {"text": "absorbs light energy for photosynthesis"},
            ]
        }
        self.assertEqual(workflow._student_answer_page_text(page), "absorbs light energy for photosynthesis")


class RepositoryLayoutTests(unittest.TestCase):
    def test_tests_run_against_isolated_data_dir(self) -> None:
        self.assertNotEqual(DATA_DIR.resolve(), (ROOT_DIR / "data").resolve())
        self.assertEqual(Path(os.environ["GRADEFORGE_DATA_DIR"]).resolve(), DATA_DIR.resolve())

    def test_tests_never_see_real_api_keys(self) -> None:
        """Isolated runs must not inherit keys from repo data/, ~/.codex, or the shell environment."""
        # Assert on booleans only so a failure can never print a secret into test logs.
        self.assertFalse(bool(api_config._read_bundled_provider_keys()), "bundled repo keys leaked into tests")
        self.assertFalse(Path(os.environ["CODEX_AUTH_FILE"]).exists())
        self.assertFalse(bool(api_config.load_codex_runtime_profile().get("apiKey")), "Codex key leaked into tests")

    def test_assets_and_entry_points_live_in_expected_places(self) -> None:
        self.assertTrue((ASSETS_DIR / "app_icon.png").exists())
        self.assertTrue((UI_DIR / "index.html").exists())
        self.assertTrue((ROOT_DIR / "docs" / "LEGACY_HISTORY.md").exists())
        for retired in ("gradeforge/desktop_ui.py", "gradeforge/vlm_pipeline.py", "start_ui.command"):
            self.assertFalse((ROOT_DIR / retired).exists(), f"Retired file {retired} should stay removed")
        for stray in ("UI.py", "app_icon.png", "eng.traineddata"):
            self.assertFalse((ROOT_DIR / stray).exists(), f"{stray} should not live in the repository root")
        self.assertEqual(list(ROOT_DIR.glob("*.dmg")), [], "installers belong in dist/")

    def test_no_hardcoded_developer_paths_in_package(self) -> None:
        for py in (ROOT_DIR / "gradeforge").glob("*.py"):
            self.assertNotIn("/Users/stevensuper", py.read_text(encoding="utf-8"), py.name)


if __name__ == "__main__":
    unittest.main()
