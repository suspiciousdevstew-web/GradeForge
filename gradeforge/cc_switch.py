from __future__ import annotations

import json
import os
import sqlite3
import tomllib
from pathlib import Path
from urllib.parse import quote
from typing import Any

from .api_catalog import PROVIDER_PRESETS, REASONING_EFFORT_LEVELS, WIRE_API_MODES


def load_active_cc_switch_profile() -> dict[str, Any]:
    """Read the active CC Switch Codex profile without exposing its credential."""
    path = Path(os.environ.get("CC_SWITCH_DB_PATH", "~/.cc-switch/cc-switch.db")).expanduser()
    if not path.is_file():
        raise ValueError("The CC Switch database was not found.")

    uri = f"file:{quote(str(path), safe='/')}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=2) as conn:
            row = conn.execute(
                "SELECT settings_config FROM providers WHERE app_type = ? AND is_current = 1 ORDER BY sort_index LIMIT 1",
                ("codex",),
            ).fetchone()
            provider_name = ""
            try:
                name_row = conn.execute(
                    "SELECT name FROM providers WHERE app_type = ? AND is_current = 1 ORDER BY sort_index LIMIT 1",
                    ("codex",),
                ).fetchone()
                provider_name = str(name_row[0] or "").strip() if name_row else ""
            except sqlite3.Error:
                # Older test fixtures and CC Switch schemas may not have the display-name column.
                pass
    except sqlite3.Error as exc:
        raise ValueError("The active CC Switch provider could not be read.") from exc
    if not row:
        raise ValueError("No active CC Switch Codex provider was found.")

    try:
        settings = json.loads(str(row[0]))
    except (TypeError, ValueError) as exc:
        raise ValueError("The active CC Switch provider settings are invalid.") from exc
    if not isinstance(settings, dict):
        raise ValueError("The active CC Switch provider settings are invalid.")

    auth = settings.get("auth") if isinstance(settings.get("auth"), dict) else {}
    api_key = str(auth.get("OPENAI_API_KEY") or auth.get("api_key") or "").strip()
    raw_config = str(settings.get("config") or "")
    try:
        config = tomllib.loads(raw_config) if raw_config.strip() else {}
    except tomllib.TOMLDecodeError:
        config = {}

    model_provider = str(config.get("model_provider") or "custom").strip()
    providers = config.get("model_providers") if isinstance(config.get("model_providers"), dict) else {}
    selected = providers.get(model_provider) if isinstance(providers.get(model_provider), dict) else {}
    base_url = str(selected.get("base_url") or "").strip().rstrip("/")
    wire_api = str(selected.get("wire_api") or "responses").strip().lower()
    model = str(config.get("model") or "").strip()
    effort = str(config.get("model_reasoning_effort") or "").strip().lower()
    selected_name = str(selected.get("name") or "").strip()
    provider_name = provider_name or selected_name or "CC Switch"

    if not api_key:
        raise ValueError("The active CC Switch provider has no API credential.")
    if not base_url.startswith(("http://", "https://")):
        raise ValueError("The active CC Switch provider has no valid API endpoint.")
    if wire_api not in WIRE_API_MODES:
        wire_api = "responses"

    return {
        "apiKey": api_key,
        "baseUrl": base_url,
        "wireApi": wire_api,
        "model": model,
        "reasoningEffort": effort,
        "providerName": provider_name,
        "disableResponseStorage": True,
    }


def sync_cc_switch_config_to_gradeforge(*, model: str | None = None, reasoning_effort: str | None = None) -> dict[str, Any]:
    """Copy the active CC Switch profile into GradeForge's secure provider storage."""
    from .api_config import load_codex_runtime_profile, save_api_config

    profile = load_active_cc_switch_profile()
    codex_profile = load_codex_runtime_profile()
    chosen_model = str(model or profile.get("model") or PROVIDER_PRESETS["vsapi"]["model"]).strip()
    raw_effort = str(reasoning_effort or profile.get("reasoningEffort") or codex_profile.get("reasoningEffort") or "high").strip().lower()
    chosen_effort = raw_effort if raw_effort in REASONING_EFFORT_LEVELS else "high"
    return save_api_config(
        {
            "provider": "vsapi",
            "useCodexAuth": False,
            "apiKey": profile["apiKey"],
            "baseUrl": profile["baseUrl"],
            "wireApi": profile["wireApi"],
            "model": chosen_model,
            "reasoningEffort": chosen_effort,
            "vsapiProfile": {
                "baseUrl": profile["baseUrl"],
                "wireApi": profile["wireApi"],
                "model": chosen_model,
                "reasoningEffort": chosen_effort,
                "providerName": profile.get("providerName") or "CC Switch",
            },
            "disableResponseStorage": True,
            "enableVisionOcr": True,
            "onboardingCompleted": True,
        }
    )
