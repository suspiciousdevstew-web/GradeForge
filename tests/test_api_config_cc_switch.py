from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gradeforge import api_config
from gradeforge.cc_switch import load_active_cc_switch_profile, sync_cc_switch_config_to_gradeforge
from gradeforge import model_discovery


class CcSwitchApiConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        with model_discovery._CACHE_LOCK:
            model_discovery._CACHE.clear()
            model_discovery._FAILURES.clear()

    def tearDown(self) -> None:
        with model_discovery._CACHE_LOCK:
            model_discovery._CACHE.clear()
            model_discovery._FAILURES.clear()

    def test_saved_vsapi_key_takes_precedence_over_codex_environment_key(self) -> None:
        file_data = {
            "provider": "vsapi",
            "useCodexAuth": False,
            "apiKey": "",
            "providerKeys": {"vsapi": "cc-switch-test-key"},
            "baseUrl": "http://127.0.0.1:8317/v1",
            "wireApi": "responses",
            "model": "gpt-6.3-astra",
            "reasoningEffort": "high",
            "secretBackend": "macos-keychain",
        }
        codex_profile = {
            "apiKey": "stale-codex-env-test-key",
            "source": "/tmp/stale.env",
            "baseUrl": "http://127.0.0.1:8317/v1",
            "wireApi": "responses",
            "model": "gpt-6.1-terra",
            "reasoningEffort": "high",
            "disableResponseStorage": True,
        }
        with (
            patch.object(api_config, "load_local_env"),
            patch.object(api_config, "ensure_api_config_file"),
            patch.object(api_config, "_read_json_unlocked", return_value=file_data),
            patch.object(api_config, "_read_bundled_provider_keys", return_value={}),
            patch.object(api_config, "load_codex_runtime_profile", return_value=codex_profile),
            patch.object(api_config, "_detect_env_key", return_value=("", "")),
            patch.object(api_config, "_detect_env_key_for_provider", return_value=""),
            patch.dict(os.environ, {"GRADEFORGE_API_PROVIDER": "", "GRADEFORGE_API_KEY": "", "OPENAI_API_KEY": ""}),
        ):
            loaded = api_config.load_api_config()
            self.assertFalse(loaded["useCodexAuth"])
            self.assertEqual(loaded["apiKey"], "cc-switch-test-key")
            self.assertIn("macos-keychain", loaded["source"])

    def test_inactive_vsapi_profile_prefers_saved_provider_key(self) -> None:
        active_cfg = {
            "provider": "deepseek",
            "model": "deepseek-flash",
            "apiKey": "deepseek-test-key",
            "providerKeys": {"vsapi": "cc-switch-test-key"},
            "baseUrl": "https://api.deepseek.com/v1",
            "wireApi": "chat_completions",
            "reasoningEffort": "high",
        }
        codex_profile = {
            "apiKey": "stale-codex-env-test-key",
            "source": "/tmp/stale.env",
            "baseUrl": "http://127.0.0.1:8317/v1",
            "wireApi": "responses",
            "model": "gpt-6.3-astra",
            "reasoningEffort": "high",
        }
        with (
            patch.object(api_config, "load_api_config", return_value=active_cfg),
            patch.object(api_config, "load_codex_runtime_profile", return_value=codex_profile),
            patch.dict(os.environ, {"OPENAI_API_KEY": "other-env-test-key"}),
        ):
            profile = api_config.resolve_provider_profile("vsapi")
        self.assertEqual(profile["apiKey"], "cc-switch-test-key")
        self.assertEqual(profile["source"], "macos-keychain (vsapi)")

    def test_inactive_vsapi_uses_saved_endpoint_after_switching_providers(self) -> None:
        active_cfg = {
            "provider": "deepseek",
            "model": "deepseek-flash",
            "apiKey": "deepseek-test-key",
            "providerKeys": {"vsapi": "cc-switch-test-key"},
            "vsapiProfile": {
                "baseUrl": "http://127.0.0.1:8317/v1",
                "wireApi": "responses",
                "model": "gpt-6.3-astra",
                "reasoningEffort": "high",
            },
            "baseUrl": "https://api.deepseek.com/v1",
            "wireApi": "chat_completions",
            "reasoningEffort": "high",
        }
        with (
            patch.object(api_config, "load_api_config", return_value=active_cfg),
            patch.object(
                api_config,
                "load_codex_runtime_profile",
                return_value={
                    "apiKey": "stale-codex-env-test-key",
                    "source": "/tmp/stale.env",
                    "baseUrl": "https://stale.example/v1",
                    "wireApi": "responses",
                    "model": "gpt-6.1-terra",
                    "reasoningEffort": "low",
                },
            ),
        ):
            profile = api_config.resolve_provider_profile("vsapi", "gpt-5.4-mini")

        self.assertEqual(profile["apiKey"], "cc-switch-test-key")
        self.assertEqual(profile["baseUrl"], "http://127.0.0.1:8317/v1")
        self.assertEqual(profile["wireApi"], "responses")
        self.assertEqual(profile["model"], "gpt-5.4-mini")
        self.assertEqual(profile["reasoningEffort"], "high")

    def test_responses_gateway_model_discovery_returns_all_available_ids(self) -> None:
        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict[str, object]:
                return {"data": [{"id": "gpt-6.3-astra"}, {"id": "gpt-5.4-mini"}, {"id": "gpt-new-preview"}]}

        class FakeSession:
            trust_env = True
            closed = False

            def get(self, url: str, **kwargs: object) -> FakeResponse:
                self.url = url
                self.kwargs = kwargs
                return FakeResponse()

            def close(self) -> None:
                self.closed = True

        session = FakeSession()
        with (
            patch.object(
                api_config,
                "resolve_provider_profile",
                return_value={"apiKey": "model-discovery-test-key", "baseUrl": "http://127.0.0.1:8317/v1"},
            ),
            patch.object(model_discovery.requests, "Session", return_value=session),
        ):
            models = model_discovery.fetch_vsapi_model_suggestions(
                {"apiKey": "model-discovery-test-key", "baseUrl": "http://127.0.0.1:8317/v1"},
                api_config.VSAPI_MODEL_SUGGESTIONS,
            )

        self.assertEqual([item["id"] for item in models], ["gpt-6.3-astra", "gpt-5.4-mini", "gpt-new-preview"])
        self.assertTrue(session.closed)
        self.assertNotIn("model-discovery-test-key", str(models))

    def test_unavailable_gateway_uses_failure_cache_instead_of_repeating_requests(self) -> None:
        class FakeResponse:
            def raise_for_status(self) -> None:
                raise RuntimeError("gateway unavailable")

        class FakeSession:
            trust_env = True
            requests_made = 0

            def get(self, url: str, **kwargs: object) -> FakeResponse:
                self.requests_made += 1
                return FakeResponse()

            def close(self) -> None:
                return None

        session = FakeSession()
        profile = {"apiKey": "unavailable-test-key", "baseUrl": "http://127.0.0.1:8317/v1"}
        fallback = ({"id": "gpt-fallback", "label": "Fallback model"},)
        with patch.object(model_discovery.requests, "Session", return_value=session):
            first = model_discovery.fetch_vsapi_model_suggestions(profile, fallback)
            second = model_discovery.fetch_vsapi_model_suggestions(profile, fallback)

        self.assertEqual(first, list(fallback))
        self.assertEqual(second, list(fallback))
        self.assertEqual(session.requests_made, 1)

    def test_cc_switch_profile_reads_active_endpoint_and_secret_from_read_only_database(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "cc-switch.db"
            settings = {
                "auth": {"OPENAI_API_KEY": "cc-switch-test-key"},
                "config": (
                    'model_provider = "custom"\n'
                    "[model_providers.custom]\n"
                    'base_url = "http://127.0.0.1:8317/v1"\n'
                    'wire_api = "responses"\n'
                ),
            }
            with sqlite3.connect(database) as conn:
                conn.execute(
                    "CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT, is_current BOOLEAN, sort_index INTEGER)"
                )
                conn.execute(
                    "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?)",
                    ("default", "codex", "Example Gateway", json.dumps(settings), 1, 0),
                )
            with patch.dict(os.environ, {"CC_SWITCH_DB_PATH": str(database)}):
                profile = load_active_cc_switch_profile()

        self.assertEqual(profile["apiKey"], "cc-switch-test-key")
        self.assertEqual(profile["baseUrl"], "http://127.0.0.1:8317/v1")
        self.assertEqual(profile["wireApi"], "responses")
        self.assertEqual(profile["providerName"], "Example Gateway")

    def test_explicit_provider_key_selection_does_not_switch_to_codex_auth(self) -> None:
        written: dict[str, object] = {}

        def capture_write(payload: dict[str, object]) -> None:
            written.update(payload)

        existing = {
            "provider": "vsapi",
            "useCodexAuth": True,
            "apiKey": "",
            "providerKeys": {},
            "baseUrl": "http://127.0.0.1:8317/v1",
            "wireApi": "responses",
            "model": "gpt-6.3-astra",
            "reasoningEffort": "high",
        }
        with (
            patch.object(api_config, "ensure_api_config_file"),
            patch.object(api_config, "_read_json_unlocked", return_value=existing),
            patch.object(api_config, "_read_bundled_provider_keys", return_value={}),
            patch.object(api_config, "_write_json_unlocked", side_effect=capture_write),
            patch.object(api_config, "load_codex_runtime_profile", return_value={"apiKey": "same-key"}),
            patch.object(api_config, "masked_api_config", return_value={}),
            patch.dict(os.environ, {"OPENAI_API_KEY": "", "GRADEFORGE_API_KEY": ""}),
        ):
            api_config.save_api_config(
                {
                    "provider": "vsapi",
                    "useCodexAuth": False,
                    "apiKey": "same-key",
                    "baseUrl": "http://127.0.0.1:8317/v1",
                    "wireApi": "responses",
                    "model": "gpt-6.3-astra",
                    "reasoningEffort": "high",
                    "providerName": "Example Gateway",
                }
            )

        self.assertFalse(written["useCodexAuth"])
        self.assertEqual(written["apiKey"], "same-key")
        self.assertEqual(written["vsapiProfile"]["baseUrl"], "http://127.0.0.1:8317/v1")

    def test_cc_switch_sync_saves_endpoint_and_key_as_responses_profile(self) -> None:
        saved: dict[str, object] = {}

        def capture_save(payload: dict[str, object]) -> dict[str, object]:
            saved.update(payload)
            return {"provider": payload["provider"], "apiKeySet": True}

        with (
            patch(
                "gradeforge.cc_switch.load_active_cc_switch_profile",
                return_value={
                    "apiKey": "cc-switch-test-key",
                    "baseUrl": "http://127.0.0.1:8317/v1",
                    "wireApi": "responses",
                    "model": "gpt-6.3-astra",
                    "reasoningEffort": "high",
                    "providerName": "Example Gateway",
                },
            ),
            patch.object(api_config, "load_codex_runtime_profile", return_value={}),
            patch.object(api_config, "save_api_config", side_effect=capture_save),
        ):
            result = sync_cc_switch_config_to_gradeforge()

        self.assertEqual(result["provider"], "vsapi")
        self.assertEqual(saved["apiKey"], "cc-switch-test-key")
        self.assertFalse(saved["useCodexAuth"])
        self.assertEqual(saved["vsapiProfile"]["baseUrl"], "http://127.0.0.1:8317/v1")
        self.assertEqual(saved["vsapiProfile"]["wireApi"], "responses")
        self.assertEqual(saved["vsapiProfile"]["providerName"], "Example Gateway")

    def test_cc_switch_without_explicit_model_uses_cost_saving_terra_default(self) -> None:
        saved: dict[str, object] = {}

        def capture_save(payload: dict[str, object]) -> dict[str, object]:
            saved.update(payload)
            return payload

        with (
            patch(
                "gradeforge.cc_switch.load_active_cc_switch_profile",
                return_value={
                    "apiKey": "cc-switch-test-key",
                    "baseUrl": "http://127.0.0.1:8317/v1",
                    "wireApi": "responses",
                    "reasoningEffort": "high",
                    "providerName": "Example Gateway",
                },
            ),
            patch.object(api_config, "load_codex_runtime_profile", return_value={"model": "gpt-6.1-sol"}),
            patch.object(api_config, "save_api_config", side_effect=capture_save),
        ):
            sync_cc_switch_config_to_gradeforge()

        self.assertEqual(saved["model"], "gpt-6.1-terra")
        self.assertEqual(saved["vsapiProfile"]["model"], "gpt-6.1-terra")

    def test_selecting_another_responses_model_keeps_cc_switch_auth(self) -> None:
        active_cfg = {
            "provider": "vsapi",
            "useCodexAuth": False,
            "providerKeys": {"vsapi": "cc-switch-test-key"},
            "model": "gpt-6.3-astra",
            "reasoningEffort": "high",
        }
        saved: dict[str, object] = {}

        def capture_save(payload: dict[str, object]) -> dict[str, object]:
            saved.update(payload)
            return payload

        with (
            patch.object(api_config, "load_api_config", return_value=active_cfg),
            patch.object(api_config, "load_codex_runtime_profile", return_value={"apiKey": "stale-codex-env-test-key"}),
            patch.object(
                api_config,
                "resolve_provider_profile",
                return_value={
                    "baseUrl": "http://127.0.0.1:8317/v1",
                    "wireApi": "responses",
                    "reasoningEffort": "high",
                    "apiKey": "cc-switch-test-key",
                },
            ),
            patch.object(api_config, "save_api_config", side_effect=capture_save),
        ):
            api_config.select_active_model("vsapi:gpt-6.2-astra")

        self.assertFalse(saved["useCodexAuth"])
        self.assertEqual(saved["model"], "gpt-6.2-astra")


if __name__ == "__main__":
    unittest.main()
