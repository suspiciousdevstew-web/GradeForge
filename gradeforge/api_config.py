# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import json
import os
import random
import time
import uuid
from pathlib import Path
from threading import Lock
from typing import Any, Optional

import requests

from .errors import redact_secrets

from .api_catalog import (
    _FAILOVER_ERROR_TOKENS,
    _INSUFFICIENT_TOKEN_PHRASES,
    CLEAR_SECRET_SENTINEL,
    DEEPSEEK_MODEL_SUGGESTIONS,
    DEFAULT_CONFIG,
    DEFAULT_DEEPSEEK_MODEL_ID,
    DEFAULT_KIMI_MODEL_ID,
    GEMINI_MODEL_SUGGESTIONS,
    HYBRID_DEFAULT_MIGRATION_TAG,
    KEEP_SECRET_SENTINEL,
    KIMI_MODEL_SUGGESTIONS,
    LOCAL_VLM_MODEL_SUGGESTIONS,
    PROVIDER_PRESETS,
    REASONING_EFFORT_LEVELS,
    VSAPI_MODEL_SUGGESTIONS,
    WIRE_API_MODES,
    _clamp_float,
    _clamp_int,
    _codex_auth_path,
    _codex_config_path,
    _default_ca_bundle,
    _detect_env_key,
    _detect_env_key_for_provider,
    _ignore_external_keys,
    _is_unit_test_process,
    _parse_bool,
    _parse_retry_after,
    _require_key_for_new_endpoint,
    _sanitize_provider_keys,
    _sanitize_tls_and_proxy_env,
    _sanitize_vsapi_profile,
    _shareable_build,
    _should_bypass_env_proxy,
    _vsapi_profile_for_save,
    _validate_http_url,
    is_deepseek_vision_model,
    is_insufficient_tokens_or_quota_error,
    load_codex_runtime_profile,
    mask_api_key,
    provider_settings,
)
from .api_providers import (
    _GEMINI_COOLDOWN_UNTIL,
    _GEMINI_RATE_LOCK,
    _MOONSHOT_SEMAPHORE,
    _call_anthropic,
    _call_deepseek,
    _call_gemini,
    _call_kimi,
    _call_openai_compatible,
    _call_responses_api,
    _decode_api_response,
    _extract_responses_output_text,
    _has_unclosed_think_tag,
    _kimi_post_with_concurrency_guard,
    _normalize_usage,
    _pace_gemini_request,
    _resolve_v1_endpoint,
    _strip_closed_think_tags,
)
from .config import API_CONFIG_FILE, ROOT_DIR, ensure_data_files, load_local_env
from .cc_switch import sync_cc_switch_config_to_gradeforge
from .keychain import (
    backend_name as keychain_backend_name,
    delete_secret,
    get_secret,
    load_provider_keys_map,
    save_provider_keys_map,
    set_secret,
)
from .local_vlm import (
    DEFAULT_LOCAL_VLM_PROFILE_ID,
    LOCAL_VLM_MANAGER,
    LOCAL_VLM_PROFILES,
    get_local_models_status,
    is_local_vlm_profile_ready,
    resolve_llama_server_binary,
)
from .model_discovery import fetch_vsapi_model_suggestions

_API_CONFIG_LOCK = Lock()
_KIMI_STATE_LOCK = Lock()
_KIMI_SUSPENDED_UNTIL: float = 0.0
_KIMI_SUSPENDED_REASON: str = ""
_DEEPSEEK_SUSPENDED_UNTIL: float = 0.0
_DEEPSEEK_SUSPENDED_REASON: str = ""


def _is_primary_user_api_config_path(cfg_path: Path) -> bool:
    try:
        rp = cfg_path.expanduser().resolve()
        app_sup = (Path.home() / "Library" / "Application Support" / "GradeForge" / "data" / "api_config.json").resolve()
        share_sup = (Path.home() / "Library" / "Application Support" / "GradeForgeApp" / "data" / "api_config.json").resolve()
        repo_cfg = (ROOT_DIR / "data" / "api_config.json").resolve()
        return rp in {app_sup, share_sup, repo_cfg}
    except Exception:
        return False


def ensure_api_config_file() -> Path:
    """Create or upgrade data/api_config.json initialized to v5.1.0 Always-On Hybrid Vision + DeepSeek V4.1 Flash by default."""
    ensure_data_files()
    with _API_CONFIG_LOCK:
        if not API_CONFIG_FILE.exists():
            seed = dict(DEFAULT_CONFIG)
            if not _ignore_external_keys() and not _is_unit_test_process():
                env_ds_key = _detect_env_key_for_provider("deepseek")
                if env_ds_key:
                    seed["providerKeys"] = {"deepseek": env_ds_key}
            if _shareable_build():
                # A restored Keychain can outlive the preferences file. Never delete it on first launch.
                _write_raw_disk_only(seed)
            else:
                _write_json_unlocked(seed)
        elif _is_primary_user_api_config_path(API_CONFIG_FILE):
            existing = _read_json_unlocked()
            if existing and existing.get("hybridDefaultVersion") != HYBRID_DEFAULT_MIGRATION_TAG:
                p_keys = _sanitize_provider_keys(existing.get("providerKeys"))
                old_prov = str(existing.get("provider") or "").strip().lower()
                old_key = str(existing.get("apiKey") or "").strip()
                if old_prov and old_prov != "local_vlm" and old_key and old_prov not in p_keys:
                    p_keys[old_prov] = old_key
                if not _ignore_external_keys() and not _is_unit_test_process():
                    env_ds_key = _detect_env_key_for_provider("deepseek")
                    if env_ds_key:
                        p_keys["deepseek"] = env_ds_key
                migrated = {
                    **DEFAULT_CONFIG,
                    **existing,
                    "provider": "deepseek",
                    "useCodexAuth": False,
                    "apiKey": "",
                    "providerKeys": p_keys,
                    "baseUrl": "https://api.deepseek.com/v1",
                    "wireApi": "chat_completions",
                    "model": DEFAULT_DEEPSEEK_MODEL_ID,
                    "reasoningEffort": "high",
                    "hybridDefaultVersion": HYBRID_DEFAULT_MIGRATION_TAG,
                }
                migrated.pop("providerProfiles", None)
                migrated.pop("ccSwitchVaultRevision", None)
                _write_json_unlocked(migrated)
    return API_CONFIG_FILE


def claim_startup_onboarding() -> bool:
    """Mark the guide as seen once, across tabs and desktop restarts, without rewriting secrets."""
    config = load_api_config()
    if config["onboardingCompleted"]:
        return False
    with _API_CONFIG_LOCK:
        # Recheck inside the write lock in case another window or a settings save won the race.
        # Use the disk representation here, never the merged (Keychain-backed) dictionary.
        raw = json.loads(API_CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("onboardingCompleted"):
            return False
        raw["onboardingCompleted"] = True
        _write_raw_disk_only(raw)
        return True


def sync_codex_config_to_gradeforge(
    *,
    model: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
) -> dict[str, Any]:
    """Bind GradeForge directly to live ~/.codex/auth.json & ~/.codex/config.toml (without freezing secrets)."""
    ensure_data_files()
    prof = load_codex_runtime_profile()
    chosen_model = str(model or prof.get("model") or PROVIDER_PRESETS["vsapi"]["model"]).strip()
    raw_effort = str(reasoning_effort or prof.get("reasoningEffort") or "xhigh").strip().lower()
    chosen_effort = raw_effort if raw_effort in REASONING_EFFORT_LEVELS else "xhigh"

    with _API_CONFIG_LOCK:
        existing = _read_json_unlocked()
        preserved_keys = _sanitize_provider_keys(existing.get("providerKeys"))
        payload = {
            "provider": "vsapi",
            "useCodexAuth": True,
            "enableProviderFailover": bool(existing.get("enableProviderFailover", True)),
            "apiKey": "",
            "providerKeys": preserved_keys,
            "baseUrl": str(prof.get("baseUrl") or "https://api.openai.com/v1"),
            "wireApi": str(prof.get("wireApi") or "responses"),
            "model": chosen_model,
            "reasoningEffort": chosen_effort,
            "disableResponseStorage": bool(prof.get("disableResponseStorage", True)),
            "temperature": 0.0,
            "timeoutSeconds": 180,
            "enableVisionOcr": True,
            "onboardingCompleted": True,
            "hybridDefaultVersion": HYBRID_DEFAULT_MIGRATION_TAG,
        }
        _write_json_unlocked(payload)
    return masked_api_config()


def load_api_config() -> dict[str, Any]:
    """Load effective API configuration, dynamically reading ~/.codex/auth.json & ~/.codex/config.toml."""
    load_local_env()
    ensure_api_config_file()

    with _API_CONFIG_LOCK:
        file_data = _read_json_unlocked()

    prof = load_codex_runtime_profile()
    raw_provider = str(file_data.get("provider") or "").strip().lower()
    env_provider = os.environ.get("GRADEFORGE_API_PROVIDER", "").strip().lower()
    detected_env_provider, detected_env_key = _detect_env_key()
    provider = raw_provider or env_provider or detected_env_provider or DEFAULT_CONFIG["provider"]
    if provider not in PROVIDER_PRESETS:
        provider = "openai-compatible"
    preset = PROVIDER_PRESETS[provider]

    explicitly_cleared = bool(file_data.get("apiKeyCleared"))
    file_key = str(file_data.get("apiKey") or "").strip()
    bundled_seed_keys = _read_bundled_provider_keys()
    provider_keys = {**bundled_seed_keys, **_sanitize_provider_keys(file_data.get("providerKeys"))}
    vsapi_profile = _sanitize_vsapi_profile(file_data.get("vsapiProfile"))
    cleared_providers = {str(p or "").strip().lower() for p in (file_data.get("clearedProviders") or [])}
    for cp in cleared_providers:
        provider_keys.pop(cp, None)

    provider_env_key = _detect_env_key_for_provider(provider)
    env_key = (
        ("" if _shareable_build() else os.environ.get("GRADEFORGE_API_KEY", "").strip())
        or provider_env_key
        or (detected_env_key if detected_env_provider == provider or not raw_provider else "")
    )
    codex_key = "" if explicitly_cleared else str(prof.get("apiKey") or "").strip()
    vault_key = provider_keys.get(provider, "")
    raw_use_codex = file_data.get("useCodexAuth")
    use_codex_auth = (
        not explicitly_cleared
        and provider in {"vsapi", "openai", "openai-compatible"}
        and bool(codex_key)
        and not (raw_use_codex is False and bool(file_key or vault_key))
        and (bool(raw_use_codex) or (not file_key and not vault_key) or file_key == codex_key)
    )

    if provider == "local_vlm":
        base_url = "http://127.0.0.1"
        wire_api = "chat_completions"
        source = "on-device llama-server"
        api_key = ""
    elif explicitly_cleared:
        api_key = ""
        source = "unset"
    elif use_codex_auth:
        api_key = codex_key
        source = str(prof.get("source") or str(_codex_auth_path()))
    elif file_key:
        api_key = file_key
        source = str(file_data.get("secretBackend") or "macos-keychain")
    elif vault_key:
        api_key = vault_key
        source = f"{file_data.get('secretBackend') or 'macos-keychain'} ({provider})"
    elif env_key:
        api_key = env_key
        source = "env"
        if provider != "local_vlm":
            provider_keys.setdefault(provider, env_key)
    else:
        api_key = ""
        source = "unset"

    file_base_url = str(file_data.get("baseUrl") or "").strip()
    env_base_url = os.environ.get("GRADEFORGE_API_BASE_URL", "").strip()
    codex_base_url = str(prof.get("baseUrl") or "").strip() if provider == "vsapi" else ""
    base_url = file_base_url or env_base_url or codex_base_url or preset["baseUrl"]

    file_model = str(file_data.get("model") or "").strip()
    env_model = os.environ.get("GRADEFORGE_API_MODEL", "").strip()
    codex_model = str(prof.get("model") or "").strip() if provider == "vsapi" else ""
    model = file_model or env_model or codex_model or preset["model"]
    if provider == "deepseek" and model.lower() in {"deepseek-v4.1-flash", "deepseek-v4-flash"}:
        model = DEFAULT_DEEPSEEK_MODEL_ID

    file_wire = str(file_data.get("wireApi") or "").strip().lower()
    wire_api_raw = str(
        file_wire
        or os.environ.get("GRADEFORGE_API_WIRE", "")
        or (prof.get("wireApi") if provider == "vsapi" else "")
        or preset.get("wireApi", "responses" if provider == "vsapi" else "chat_completions")
    ).strip().lower()
    wire_api = wire_api_raw if wire_api_raw in WIRE_API_MODES else ("responses" if provider == "vsapi" else "chat_completions")

    effort_raw = str(
        file_data.get("reasoningEffort")
        or os.environ.get("GRADEFORGE_REASONING_EFFORT", "")
        or (prof.get("reasoningEffort") if provider == "vsapi" else "")
        or preset.get("reasoningEffort", "xhigh")
    ).strip().lower()
    reasoning_effort = effort_raw if effort_raw in REASONING_EFFORT_LEVELS else "xhigh"

    disable_storage = bool(file_data.get("disableResponseStorage", prof.get("disableResponseStorage", True)))
    enable_failover = _parse_bool(file_data.get("enableProviderFailover"), default=True)

    temperature = _clamp_float(
        file_data.get("temperature", os.environ.get("GRADEFORGE_API_TEMPERATURE", DEFAULT_CONFIG["temperature"])),
        minimum=0.0,
        maximum=2.0,
        default=0.0,
    )
    timeout_seconds = _clamp_int(
        file_data.get("timeoutSeconds", os.environ.get("GRADEFORGE_API_TIMEOUT", DEFAULT_CONFIG["timeoutSeconds"])),
        minimum=5,
        maximum=600,
        default=180,
    )

    enable_vision_ocr = bool(
        file_data.get(
            "enableVisionOcr",
            os.environ.get("GRADEFORGE_VISION_OCR", "1").strip().lower() in {"1", "true", "yes", "on"},
        )
    )

    local_vlm_ready = bool(
        provider == "local_vlm"
        and is_local_vlm_profile_ready(model)
        and resolve_llama_server_binary() is not None
    )
    onboarding_completed = (
        bool(file_data.get("onboardingCompleted"))
        or bool(api_key)
        or bool(provider_keys)
        or bool(use_codex_auth)
        or local_vlm_ready
    )

    return {
        "provider": provider,
        "useCodexAuth": use_codex_auth,
        "enableProviderFailover": enable_failover,
        "codexAuthPath": str(prof.get("authPath") or _codex_auth_path()),
        "apiKey": api_key,
        "providerKeys": provider_keys,
        "providerSettings": provider_settings(file_data),
        "vsapiProfile": vsapi_profile,
        "baseUrl": base_url.rstrip("/"),
        "wireApi": wire_api,
        "model": model,
        "reasoningEffort": reasoning_effort,
        "disableResponseStorage": disable_storage,
        "temperature": temperature,
        "timeoutSeconds": timeout_seconds,
        "enableVisionOcr": enable_vision_ocr,
        "onboardingCompleted": onboarding_completed,
        "source": source,
        "localVlmReady": local_vlm_ready,
    }

def resolve_provider_profile(target_provider: str, target_model: Optional[str] = None) -> dict[str, Any]:
    """Resolve endpoint, credentials, and wire settings for any configured provider ('deepseek', 'kimi', 'gemini', 'vsapi', etc.)."""
    cfg = load_api_config()
    prov = (target_provider or "").strip().lower()
    if ":" in prov and target_model is None:
        p_head, p_tail = prov.split(":", 1)
        if p_head in PROVIDER_PRESETS:
            prov = p_head
            target_model = p_tail
    if prov not in PROVIDER_PRESETS:
        prov = "openai-compatible"
    preset = PROVIDER_PRESETS[prov]
    provider_keys = dict(cfg.get("providerKeys") or {})
    prof = load_codex_runtime_profile()

    if prov == "local_vlm":
        mod = str(target_model or (cfg.get("model") if cfg["provider"] == "local_vlm" else "") or DEFAULT_LOCAL_VLM_PROFILE_ID).strip()
        ready = is_local_vlm_profile_ready(mod) and resolve_llama_server_binary() is not None
        return {
            "provider": "local_vlm",
            "model": mod,
            "baseUrl": "http://127.0.0.1",
            "wireApi": "chat_completions",
            "apiKey": "local-on-device" if ready else "",
            "localVlmReady": ready,
            "source": "on-device llama-server",
            "reasoningEffort": "high",
        }
    if prov == cfg["provider"]:
        api_key = str(cfg.get("apiKey") or "").strip()
        source = str(cfg.get("source") or "unset")
        base_url = str(cfg.get("baseUrl") or preset["baseUrl"]).strip()
        wire_api = str(cfg.get("wireApi") or preset["wireApi"]).strip().lower()
        model = str(target_model or cfg.get("model") or preset["model"]).strip()
        effort = str(cfg.get("reasoningEffort") or preset["reasoningEffort"]).strip().lower()
    elif prov == "vsapi":
        codex_key = str(prof.get("apiKey") or "").strip()
        vault_key = str(provider_keys.get("vsapi") or "").strip()
        env_key = _detect_env_key_for_provider("vsapi")
        api_key = vault_key or codex_key or env_key
        source = (
            "macos-keychain (vsapi)"
            if vault_key
            else (str(prof.get("source") or str(_codex_auth_path())) if codex_key else ("env" if env_key else "unset"))
        )
        saved_profile = _sanitize_vsapi_profile(cfg.get("vsapiProfile"))
        base_url = str(saved_profile.get("baseUrl") or prof.get("baseUrl") or preset["baseUrl"]).strip()
        wire_api = str(saved_profile.get("wireApi") or prof.get("wireApi") or preset["wireApi"]).strip().lower()
        model = str(target_model or saved_profile.get("model") or prof.get("model") or preset["model"]).strip()
        effort = str(saved_profile.get("reasoningEffort") or prof.get("reasoningEffort") or preset["reasoningEffort"]).strip().lower()
    else:
        preset = {**preset, **(cfg.get("providerSettings") or {}).get(prov, {})}
        vault_key = str(provider_keys.get(prov) or "").strip()
        env_key = _detect_env_key_for_provider(prov)
        api_key = vault_key or env_key
        source = f"macos-keychain ({prov})" if vault_key else ("env" if env_key else "unset")
        base_url = str(preset["baseUrl"]).strip()
        wire_api = str(preset["wireApi"]).strip().lower()
        model = str(target_model or preset["model"]).strip()
        effort = str(preset["reasoningEffort"]).strip().lower()

    if prov == "deepseek" and model.lower() in {"deepseek-v4.1-flash", "deepseek-v4-flash"}:
        model = DEFAULT_DEEPSEEK_MODEL_ID

    return {
        "provider": prov,
        "model": model,
        "baseUrl": base_url.rstrip("/"),
        "wireApi": wire_api if wire_api in WIRE_API_MODES else preset["wireApi"],
        "apiKey": api_key,
        "source": source,
        "reasoningEffort": effort,
    }

def list_selectable_marking_models() -> list[dict[str, Any]]:
    """Return grouped selectable marking models across DeepSeek (Default), Kimi, Gemini Free Tier, Codex VS API, and Local VLM."""
    cfg = load_api_config()
    ds_ready = bool(resolve_provider_profile("deepseek").get("apiKey"))
    kimi_ready = bool(resolve_provider_profile("kimi").get("apiKey"))
    gem_ready = bool(resolve_provider_profile("gemini").get("apiKey"))
    codex_ready = bool(resolve_provider_profile("vsapi").get("apiKey"))
    active_provider = cfg["provider"]
    active_model = cfg["model"]
    provider_keys = dict(cfg.get("providerKeys") or {})

    choices: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(
        prov: str,
        mod: str,
        label: str,
        group: str,
        configured: bool,
        *,
        description: str = "",
        context_window: Optional[int] = None,
        ram_badge: str = "",
    ) -> None:
        cid = f"{prov}:{mod}"
        if cid in seen_ids:
            return
        seen_ids.add(cid)
        row_obj: dict[str, Any] = {
            "id": cid,
            "provider": prov,
            "model": mod,
            "displayName": label,
            "group": group,
            "configured": bool(configured),
            "active": (prov == active_provider and mod == active_model),
            "description": description or label,
            "contextWindow": context_window,
        }
        if ram_badge:
            row_obj["ramBadge"] = ram_badge
        choices.append(row_obj)

    ds_ids = {item["id"] for item in DEEPSEEK_MODEL_SUGGESTIONS}
    kimi_ids = {item["id"] for item in KIMI_MODEL_SUGGESTIONS}
    gem_ids = {item["id"] for item in GEMINI_MODEL_SUGGESTIONS}
    vsapi_model_suggestions = fetch_vsapi_model_suggestions(resolve_provider_profile("vsapi"), VSAPI_MODEL_SUGGESTIONS)
    vs_ids = {item["id"] for item in vsapi_model_suggestions}

    ds_group = "Hybrid Vision + DeepSeek · Official API (Default)"
    if active_provider == "deepseek" and active_model and active_model not in ds_ids:
        _add("deepseek", active_model, f"Hybrid Vision + {active_model} (Custom DeepSeek)", ds_group, ds_ready)
    for item in DEEPSEEK_MODEL_SUGGESTIONS:
        _add("deepseek", item["id"], item["label"], ds_group, ds_ready, context_window=item.get("contextWindow"))

    kimi_group = "Hybrid Vision + Moonshot Kimi"
    if active_provider == "kimi" and active_model and active_model not in kimi_ids:
        _add("kimi", active_model, f"Hybrid Vision + {active_model} (Custom Kimi)", kimi_group, kimi_ready)
    for item in KIMI_MODEL_SUGGESTIONS:
        _add("kimi", item["id"], item["label"], kimi_group, kimi_ready, context_window=item.get("contextWindow"))

    if active_provider == "gemini" and active_model and active_model not in gem_ids:
        _add("gemini", active_model, f"Hybrid Vision + {active_model} (Custom Gemini)", "Hybrid Vision + Google Gemini · Free Tier", gem_ready)
    for item in GEMINI_MODEL_SUGGESTIONS:
        _add("gemini", item["id"], item["label"], "Hybrid Vision + Google Gemini · Free Tier", gem_ready, context_window=item.get("contextWindow"))

    if active_provider == "vsapi" and active_model and active_model not in vs_ids:
        _add("vsapi", active_model, f"GPT · {active_model} (Custom Responses API)", "ChatGPT-compatible · CC Switch / Responses API", codex_ready)

    llama_avail = resolve_llama_server_binary() is not None
    for item in LOCAL_VLM_MODEL_SUGGESTIONS:
        loc_ready = llama_avail and is_local_vlm_profile_ready(item["id"])
        _add(
            "local_vlm",
            item["id"],
            item["label"],
            "v4.0 Local-First Hybrid Engine · 100% Offline Apple Silicon VLM",
            loc_ready,
            context_window=item.get("contextWindow"),
            ram_badge=str(item.get("ramBadge") or ""),
        )
    _add(
        "on_device",
        "chem-visual-ocr-v4.6",
        "Pure On-Device Visual Scanner + OCR v4.6 (Zero Cloud API · Instant)",
        "v4.6 Pure On-Device Visual & Chemistry Scanner · Zero Cloud API",
        True,
        description="100% offline dual-plane vector/OpenCV 2D molecular graph, isomer, mechanism, Boltzmann & OCR engine (0 cloud calls)",
        ram_badge="CPU <50MB",
    )

    vsapi_group = str((cfg.get("vsapiProfile") or {}).get("providerName") or "").strip()
    vsapi_group = f"{vsapi_group} · CC Switch / Responses API" if vsapi_group else "ChatGPT-compatible · CC Switch / Responses API"
    for item in vsapi_model_suggestions:
        _add("vsapi", item["id"], item["label"], vsapi_group, codex_ready, context_window=item.get("contextWindow"))

    for prov in ("openai", "anthropic", "openai-compatible"):
        preset = {**PROVIDER_PRESETS[prov], **(cfg.get("providerSettings") or {}).get(prov, {})}
        has_prov_key = bool(provider_keys.get(prov)) or bool(_detect_env_key_for_provider(prov)) or (
            prov == active_provider and bool(cfg.get("apiKey"))
        )
        if prov == active_provider or has_prov_key:
            mod = active_model if prov == active_provider else preset["model"]
            _add(prov, mod, f"{preset['label']} · {mod}", "Other Configured Providers", has_prov_key)

    return choices


def select_active_model(choice_id: str) -> dict[str, Any]:
    """Persist the user's selected marking model ('provider:model' or bare model)."""
    raw = str(choice_id or "").strip()
    if not raw or raw == "api":
        return masked_api_config()

    cfg = load_api_config()
    known_providers = set(PROVIDER_PRESETS.keys()) | {"on_device"}
    if ":" in raw and raw.split(":", 1)[0].strip().lower() in known_providers:
        prov, mod = [part.strip() for part in raw.split(":", 1)]
        prov = prov.lower()
    else:
        mod = raw
        low = mod.lower()
        if low in LOCAL_VLM_PROFILES:
            prov = "local_vlm"
        elif low.startswith(("gemini-", "gemma-")):
            prov = "gemini"
        elif low.startswith("deepseek"):
            prov = "deepseek"
        elif low.startswith(("gpt-", "codex-", "o1", "o3", "o4")):
            prov = "vsapi"
        elif low.startswith("claude-"):
            prov = "anthropic"
        elif low.startswith(("kimi-", "moonshot-")):
            prov = "kimi"
        else:
            prov = cfg["provider"]

    if not mod:
        raise ValueError("Model ID cannot be empty.")
    if prov == "on_device":
        return masked_api_config()
    if prov not in PROVIDER_PRESETS:
        prov = "openai-compatible"
    if prov == "deepseek" and mod.lower() in {"deepseek-v4.1-flash", "deepseek-v4-flash"}:
        mod = DEFAULT_DEEPSEEK_MODEL_ID

    preset = PROVIDER_PRESETS[prov]
    resolved = resolve_provider_profile(prov, mod)
    payload: dict[str, Any] = {
        "provider": prov,
        "model": mod,
        "baseUrl": resolved.get("baseUrl") or preset["baseUrl"],
        "wireApi": resolved.get("wireApi") or preset["wireApi"],
        "reasoningEffort": resolved.get("reasoningEffort") or preset["reasoningEffort"],
    }
    if prov == "vsapi":
        codex_prof = load_codex_runtime_profile()
        payload["useCodexAuth"] = (
            bool(cfg.get("useCodexAuth"))
            if cfg["provider"] == "vsapi"
            else bool(codex_prof.get("apiKey") and not (cfg.get("providerKeys") or {}).get("vsapi"))
        )
        payload["reasoningEffort"] = resolved.get("reasoningEffort") or "xhigh"
    return save_api_config(payload)


def masked_api_config() -> dict[str, Any]:
    """Return API configuration safe to send to UIs without exposing raw secrets."""
    cfg = load_api_config()
    api_key = cfg["apiKey"]
    masked = mask_api_key(api_key)
    provider_keys_masked = {
        k: mask_api_key(v)
        for k, v in (cfg.get("providerKeys") or {}).items()
        if str(v or "").strip()
    }
    gemini_prof = resolve_provider_profile("gemini")
    kimi_prof = resolve_provider_profile("kimi")
    deepseek_prof = resolve_provider_profile("deepseek")
    vsapi_prof = resolve_provider_profile("vsapi")
    presets = {
        key: {**value, **(cfg.get("providerSettings") or {}).get(key, {})}
        for key, value in PROVIDER_PRESETS.items()
    }
    if vsapi_prof.get("apiKey") or cfg.get("vsapiProfile") or cfg["provider"] == "vsapi":
        presets["vsapi"].update(
            {
                "baseUrl": vsapi_prof["baseUrl"],
                "wireApi": vsapi_prof["wireApi"],
                "model": cfg["model"] if cfg["provider"] == "vsapi" else vsapi_prof["model"],
                "reasoningEffort": vsapi_prof["reasoningEffort"],
            }
        )
    vsapi_provider_name = str((cfg.get("vsapiProfile") or {}).get("providerName") or "").strip()
    if vsapi_provider_name:
        presets["vsapi"]["label"] = f"{vsapi_provider_name} · CC Switch / Responses API"
    file_preview = {
        "provider": cfg["provider"],
        "useCodexAuth": cfg["useCodexAuth"],
        "enableProviderFailover": cfg["enableProviderFailover"],
        "apiKey": masked if api_key else "",
        "providerKeys": provider_keys_masked,
        "vsapiProfile": dict(cfg.get("vsapiProfile") or {}),
        "baseUrl": cfg["baseUrl"],
        "wireApi": cfg["wireApi"],
        "model": cfg["model"],
        "reasoningEffort": cfg["reasoningEffort"],
        "disableResponseStorage": cfg["disableResponseStorage"],
        "temperature": cfg["temperature"],
        "timeoutSeconds": cfg["timeoutSeconds"],
        "enableVisionOcr": cfg["enableVisionOcr"],
        "onboardingCompleted": bool(cfg.get("onboardingCompleted")),
    }
    return {
        "provider": cfg["provider"],
        "useCodexAuth": cfg["useCodexAuth"],
        "enableProviderFailover": cfg["enableProviderFailover"],
        "codexAuthPath": cfg["codexAuthPath"],
        "apiKeySet": bool(api_key),
        "localVlmReady": bool(cfg.get("localVlmReady")),
        "onboardingCompleted": bool(cfg.get("onboardingCompleted")),
        "apiKeyMasked": masked,
        "providerKeysMasked": provider_keys_masked,
        "vsapiProviderName": vsapi_provider_name,
        "geminiKeySet": bool(gemini_prof.get("apiKey")),
        "geminiKeyMasked": mask_api_key(str(gemini_prof.get("apiKey") or "")),
        "kimiKeySet": bool(kimi_prof.get("apiKey")),
        "kimiKeyMasked": mask_api_key(str(kimi_prof.get("apiKey") or "")),
        "deepseekKeySet": bool(deepseek_prof.get("apiKey")),
        "deepseekKeyMasked": mask_api_key(str(deepseek_prof.get("apiKey") or "")),
        "codexKeySet": bool(vsapi_prof.get("apiKey")),
        "codexKeyMasked": mask_api_key(str(vsapi_prof.get("apiKey") or "")),
        "baseUrl": cfg["baseUrl"],
        "wireApi": cfg["wireApi"],
        "model": cfg["model"],
        "reasoningEffort": cfg["reasoningEffort"],
        "disableResponseStorage": cfg["disableResponseStorage"],
        "temperature": cfg["temperature"],
        "timeoutSeconds": cfg["timeoutSeconds"],
        "enableVisionOcr": cfg["enableVisionOcr"],
        "source": cfg["source"],
        "secretBackend": keychain_backend_name(ephemeral=_secret_scope_and_mode()[1]),
        "configPath": str(API_CONFIG_FILE),
        "envFilePath": str(ROOT_DIR / ".env.local"),
        "presets": presets,
        "wireApiModes": list(WIRE_API_MODES),
        "localModelSuggestions": list(LOCAL_VLM_MODEL_SUGGESTIONS),
        "modelSuggestions": fetch_vsapi_model_suggestions(resolve_provider_profile("vsapi"), VSAPI_MODEL_SUGGESTIONS),
        "geminiModelSuggestions": list(GEMINI_MODEL_SUGGESTIONS),
        "kimiModelSuggestions": list(KIMI_MODEL_SUGGESTIONS),
        "deepseekModelSuggestions": list(DEEPSEEK_MODEL_SUGGESTIONS),
        "reasoningEffortLevels": list(REASONING_EFFORT_LEVELS),
        "localModels": get_local_models_status(),
        "rawConfigMasked": json.dumps(file_preview, indent=2, ensure_ascii=False) + "\n",
    }


def save_api_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Update and persist API config fields to data/api_config.json & macOS Keychain."""
    if not isinstance(payload, dict):
        raise ValueError("API configuration payload must be a JSON object.")

    if payload.get("syncFromCodex"):
        raw_model = str(payload.get("model") or "").strip() or None
        raw_effort = str(payload.get("reasoningEffort") or "").strip().lower() or None
        return sync_codex_config_to_gradeforge(
            model=raw_model,
            reasoning_effort=raw_effort,
        )

    raw_text = payload.get("rawConfig")
    if isinstance(raw_text, str):
        return save_raw_api_config(raw_text)

    ensure_api_config_file()
    codex_key = str(load_codex_runtime_profile().get("apiKey") or "").strip()
    with _API_CONFIG_LOCK:
        existing = _read_json_unlocked()
        existing_provider = str(existing.get("provider") or "").strip().lower()
        provider = str(payload.get("provider") or existing.get("provider") or DEFAULT_CONFIG["provider"]).strip().lower()
        if payload.get("clearApiKey") and provider != existing_provider:
            if provider not in PROVIDER_PRESETS or provider == "local_vlm":
                raise ValueError("Select a cloud provider before clearing its key.")
            # The dropdown may differ from the active grading provider. Keep the latter selected.
            payload = {"providerKeys": {provider: CLEAR_SECRET_SENTINEL}}
            provider = existing_provider
        if provider not in PROVIDER_PRESETS:
            provider = "openai-compatible"
        settings = provider_settings(existing)
        saved = _sanitize_vsapi_profile(existing.get("vsapiProfile")) if provider == "vsapi" else settings.get(provider, {})
        preset = {**PROVIDER_PRESETS[provider], **saved}
        provider_changed = (
            "provider" in payload
            and str(payload.get("provider") or "").strip().lower() != str(existing.get("provider") or "").strip().lower()
        )

        provider_keys = {**_read_bundled_provider_keys(), **_sanitize_provider_keys(existing.get("providerKeys"))}
        if isinstance(payload.get("providerKeys"), dict):
            for pk, pv in payload["providerKeys"].items():
                norm_pk = str(pk or "").strip().lower()
                if not norm_pk:
                    continue
                val = str(pv or "").strip()
                if val == CLEAR_SECRET_SENTINEL:
                    provider_keys.pop(norm_pk, None)
                elif val and val != KEEP_SECRET_SENTINEL and val != mask_api_key(provider_keys.get(norm_pk, "")):
                    provider_keys[norm_pk] = val

        clear_key = bool(payload.get("clearApiKey"))
        incoming_key = payload.get("apiKey")
        existing_key = str(existing.get("apiKey") or "").strip()
        explicitly_cleared = not provider_changed and bool(existing.get("apiKeyCleared"))
        use_codex_auth = bool(existing.get("useCodexAuth", (not existing_key) and provider == "vsapi"))
        use_provider_key = "useCodexAuth" in payload and not _parse_bool(payload.get("useCodexAuth"), default=use_codex_auth)
        if "useCodexAuth" in payload:
            use_codex_auth = _parse_bool(payload.get("useCodexAuth"), default=use_codex_auth)

        if clear_key:
            api_key = ""
            explicitly_cleared = True
            use_codex_auth = False
            provider_keys.pop(provider, None)
        elif incoming_key is None:
            api_key = "" if provider_changed else existing_key
            if provider_changed:
                explicitly_cleared = False
        else:
            candidate_key = str(incoming_key).strip()
            effective_masked = mask_api_key(codex_key) if (use_codex_auth and codex_key) else ""
            vault_masked = mask_api_key(provider_keys.get(provider, "")) if provider_keys.get(provider) else ""
            if (
                not candidate_key
                or candidate_key == KEEP_SECRET_SENTINEL
                or (existing_key and candidate_key == mask_api_key(existing_key))
                or (effective_masked and candidate_key == effective_masked)
                or (vault_masked and candidate_key == vault_masked)
            ):
                api_key = "" if provider_changed else existing_key
            elif not use_provider_key and codex_key and candidate_key == codex_key and provider in {"vsapi", "openai", "openai-compatible"}:
                api_key = ""
                explicitly_cleared = False
                use_codex_auth = True
            else:
                api_key = candidate_key
                explicitly_cleared = False
                use_codex_auth = False
                provider_keys[provider] = candidate_key

        if provider_changed and provider == "vsapi" and not api_key and not clear_key:
            use_codex_auth = bool(codex_key and not provider_keys.get(provider) and not use_provider_key)
            explicitly_cleared = False
        elif provider not in {"vsapi", "openai", "openai-compatible"}:
            use_codex_auth = False
            if provider != "vsapi" and not api_key and provider_keys.get(provider):
                explicitly_cleared = False

        if not use_codex_auth and not api_key and not explicitly_cleared and provider in provider_keys:
            api_key = ""

        base_url = (
            str(payload.get("baseUrl") or "").strip()
            or (preset["baseUrl"] if provider_changed else str(existing.get("baseUrl") or "").strip())
            or preset["baseUrl"]
        )
        _validate_http_url(base_url)
        previous_url = (existing.get("baseUrl") if not provider_changed else None) or preset["baseUrl"]
        if provider_keys.get(provider) and base_url.rstrip("/") != str(previous_url).rstrip("/"):
            _require_key_for_new_endpoint(payload, str(provider_keys[provider]))

        model = (
            str(payload.get("model") or "").strip()
            or (preset["model"] if provider_changed else str(existing.get("model") or "").strip())
            or preset["model"]
        )
        if provider == "deepseek" and model.lower() in {"deepseek-v4.1-flash", "deepseek-v4-flash"}:
            model = DEFAULT_DEEPSEEK_MODEL_ID

        wire_api_in = str(
            payload.get("wireApi")
            or (preset.get("wireApi") if provider_changed else existing.get("wireApi"))
            or preset.get("wireApi", "responses" if provider == "vsapi" else "chat_completions")
        ).strip().lower()
        wire_api = wire_api_in if wire_api_in in WIRE_API_MODES else "chat_completions"

        effort_in = str(
            payload.get("reasoningEffort")
            or (preset.get("reasoningEffort") if provider_changed else existing.get("reasoningEffort"))
            or preset.get("reasoningEffort", "xhigh")
        ).strip().lower()
        reasoning_effort = effort_in if effort_in in REASONING_EFFORT_LEVELS else "xhigh"

        vsapi_profile = _vsapi_profile_for_save(
            existing.get("vsapiProfile"), payload.get("vsapiProfile"), existing,
            existing_provider=existing_provider, provider=provider, provider_changed=provider_changed,
            base_url=base_url, wire_api=wire_api, model=model, reasoning_effort=reasoning_effort,
        )

        raw_disable_store = payload.get("disableResponseStorage", existing.get("disableResponseStorage", True))
        disable_storage = _parse_bool(raw_disable_store, default=True)
        enable_failover = _parse_bool(
            payload.get("enableProviderFailover", existing.get("enableProviderFailover", True)),
            default=True,
        )

        temperature = _clamp_float(
            payload.get("temperature", existing.get("temperature", DEFAULT_CONFIG["temperature"])),
            minimum=0.0,
            maximum=2.0,
            default=0.0,
        )
        timeout_seconds = _clamp_int(
            payload.get("timeoutSeconds", existing.get("timeoutSeconds", DEFAULT_CONFIG["timeoutSeconds"])),
            minimum=5,
            maximum=600,
            default=180,
        )

        raw_vision = payload.get("enableVisionOcr", existing.get("enableVisionOcr", True))
        enable_vision_ocr = _parse_bool(raw_vision, default=True)
        has_saved_engine = bool(api_key or provider_keys or use_codex_auth or provider == "local_vlm")
        onboarding_completed = (
            bool(existing.get("onboardingCompleted") or existing_key or existing.get("providerKeys"))
            or has_saved_engine
            or _parse_bool(payload.get("onboardingCompleted"), default=False)
        )

        next_data: dict[str, Any] = {
            "provider": provider,
            "useCodexAuth": use_codex_auth,
            "enableProviderFailover": enable_failover,
            "apiKey": "" if use_codex_auth else api_key,
            "providerKeys": provider_keys,
            "providerSettings": {name: row for name, row in settings.items() if name != provider},
            "vsapiProfile": vsapi_profile,
            "baseUrl": base_url.rstrip("/"),
            "wireApi": wire_api,
            "model": model,
            "reasoningEffort": reasoning_effort,
            "disableResponseStorage": disable_storage,
            "temperature": temperature,
            "timeoutSeconds": timeout_seconds,
            "enableVisionOcr": enable_vision_ocr,
            "onboardingCompleted": onboarding_completed,
            "hybridDefaultVersion": HYBRID_DEFAULT_MIGRATION_TAG,
        }
        if explicitly_cleared:
            next_data["apiKeyCleared"] = True
        _write_json_unlocked(next_data)

    global _KIMI_SUSPENDED_UNTIL, _KIMI_SUSPENDED_REASON, _DEEPSEEK_SUSPENDED_UNTIL, _DEEPSEEK_SUSPENDED_REASON
    with _KIMI_STATE_LOCK:
        _KIMI_SUSPENDED_UNTIL = 0.0
        _KIMI_SUSPENDED_REASON = ""
        _DEEPSEEK_SUSPENDED_UNTIL = 0.0
        _DEEPSEEK_SUSPENDED_REASON = ""

    return masked_api_config()

def save_raw_api_config(raw_text: str) -> dict[str, Any]:
    """Parse, validate, and persist raw JSON edited by the user for data/api_config.json."""
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in API config file: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("API config JSON must be a top-level object.")

    ensure_api_config_file()
    with _API_CONFIG_LOCK:
        existing = _read_json_unlocked()
        existing_key = str(existing.get("apiKey") or "").strip()

    cfg_now = load_api_config()
    effective_masked = mask_api_key(cfg_now.get("apiKey", ""))
    incoming_key = str(parsed.get("apiKey") or "").strip()
    if (
        incoming_key == KEEP_SECRET_SENTINEL
        or (existing_key and incoming_key == mask_api_key(existing_key))
        or (effective_masked and incoming_key == effective_masked)
    ):
        parsed["apiKey"] = KEEP_SECRET_SENTINEL
    elif incoming_key == "" and "apiKey" in parsed and not _parse_bool(parsed.get("useCodexAuth"), default=False):
        if existing_key or effective_masked:
            parsed["clearApiKey"] = True

    return save_api_config(parsed)


def _attempt_provider_failover(
    targets: tuple[str, ...],
    *,
    system_prompt: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    expect_json: bool,
    images: Optional[list[bytes]],
    fallback_source: str,
    provider_keys: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Try each backup provider in order and return the first successful reply."""
    is_live_http = getattr(_post_json, "__module__", "") == __name__
    for target in targets:
        if is_live_http and target in {"deepseek", "kimi"}:
            with _KIMI_STATE_LOCK:
                if target == "deepseek" and _DEEPSEEK_SUSPENDED_UNTIL > time.monotonic():
                    continue
                if target == "kimi" and _KIMI_SUSPENDED_UNTIL > time.monotonic():
                    continue
        prof = dict(resolve_provider_profile(target))
        override_key = str((provider_keys or {}).get(target) or "").strip()
        if override_key:
            prof["apiKey"] = override_key
        if not prof.get("apiKey"):
            continue
        try:
            if target == "deepseek":
                text, usage, ds_model = _call_deepseek(
                    base_url=str(prof["baseUrl"]),
                    api_key=str(prof["apiKey"]),
                    model=str(prof["model"]),
                    system_prompt=system_prompt,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    expect_json=expect_json,
                    reasoning_effort="high",
                    images=images,
                    allow_model_cascade=True,
                )
                return {
                    "text": text,
                    "usage": usage,
                    "provider": "deepseek",
                    "model": ds_model,
                    "wireApi": "chat_completions",
                    "baseUrl": str(prof["baseUrl"]),
                    "source": str(prof.get("source") or fallback_source),
                }
            if target == "gemini":
                text, usage, gem_model = _call_gemini(
                    base_url=str(prof["baseUrl"]),
                    api_key=str(prof["apiKey"]),
                    model=str(prof["model"]),
                    system_prompt=system_prompt,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    expect_json=expect_json,
                    reasoning_effort="medium",
                    images=images,
                    allow_model_cascade=True,
                )
                return {
                    "text": text,
                    "usage": usage,
                    "provider": "gemini",
                    "model": gem_model,
                    "wireApi": "gemini",
                    "baseUrl": str(prof["baseUrl"]),
                    "source": str(prof.get("source") or fallback_source),
                }
            if target == "vsapi":
                text, usage = _call_responses_api(
                    base_url=str(prof["baseUrl"]),
                    api_key=str(prof["apiKey"]),
                    model=str(prof["model"]),
                    system_prompt=system_prompt,
                    prompt=prompt,
                    reasoning_effort=str(prof.get("reasoningEffort") or "high"),
                    disable_response_storage=True,
                    max_tokens=max_tokens,
                    timeout=min(timeout, 60),
                    images=images,
                    provider="vsapi",
                    source=str(prof.get("source") or ""),
                    max_attempts=1,
                )
                return {
                    "text": text,
                    "usage": usage,
                    "provider": "vsapi",
                    "model": str(prof["model"]),
                    "wireApi": str(prof["wireApi"]),
                    "baseUrl": str(prof["baseUrl"]),
                    "source": str(prof.get("source") or fallback_source),
                }
        except Exception:
            continue
    return None


def call_api_chat(
    prompt: str,
    *,
    system_prompt: str,
    max_tokens: int = 2400,
    expect_json: bool = False,
    reasoning_effort_override: Optional[str] = None,
    images: Optional[list[bytes]] = None,
    config_override: Optional[dict[str, Any]] = None,
) -> tuple[str, dict[str, Any]]:
    """Send a grading or moderation request to DeepSeek, Moonshot Kimi, Gemini, or ChatGPT / Codex."""
    cfg = dict(load_api_config())
    if config_override:
        override_prov = str(config_override.get("provider") or "").strip().lower()
        if override_prov and override_prov != str(cfg.get("provider") or "").strip().lower():
            resolved_prof = resolve_provider_profile(
                override_prov,
                str(config_override.get("model") or "").strip() or None,
            )
            cfg.update(resolved_prof)
        incoming = {
            k: v
            for k, v in config_override.items()
            if v not in (None, "", KEEP_SECRET_SENTINEL)
        }
        if "apiKey" in incoming and str(incoming["apiKey"]) == mask_api_key(str(cfg.get("apiKey") or "")):
            incoming.pop("apiKey", None)
        cfg.update(incoming)

    from .telemetry import record_provider_call_metric

    provider = str(cfg.get("provider") or "local_vlm").strip().lower()
    if provider == "local_vlm":
        local_model = str(cfg.get("model") or DEFAULT_LOCAL_VLM_PROFILE_ID).strip()
        temperature = float(cfg.get("temperature", 0.0))
        timeout = int(cfg.get("timeoutSeconds", 180))
        local_started = time.perf_counter()
        try:
            local_text, local_meta = LOCAL_VLM_MANAGER.chat(
                profile_id=local_model,
                prompt=prompt,
                system_prompt=system_prompt,
                images=images,
                max_tokens=max_tokens,
                expect_json=expect_json,
                temperature=temperature,
                timeout_seconds=timeout,
            )
            rec = record_provider_call_metric(
                provider="local_vlm",
                model=local_model,
                wire_api="chat_completions",
                status="ok",
                latency_ms=(time.perf_counter() - local_started) * 1000.0,
                usage=local_meta.get("usage") if isinstance(local_meta, dict) else None,
            )
            if isinstance(local_meta, dict):
                local_meta.setdefault("estimatedCostUsd", rec["estimatedCostUsd"])
            return local_text, local_meta
        except Exception as exc:
            record_provider_call_metric(
                provider="local_vlm",
                model=local_model,
                wire_api="chat_completions",
                status="error",
                latency_ms=(time.perf_counter() - local_started) * 1000.0,
                error_message=str(exc),
            )
            raise

    api_key = str(cfg.get("apiKey") or "").strip()
    if not api_key:
        raise RuntimeError(
            f"API key is not configured. Open the API Config tab (or edit {API_CONFIG_FILE}) to set your ChatGPT / API key."
        )

    base_url = str(cfg.get("baseUrl") or "").strip().rstrip("/")
    wire_api = str(cfg.get("wireApi") or ("responses" if provider == "vsapi" else "chat_completions")).strip().lower()
    model = str(cfg.get("model") or DEFAULT_DEEPSEEK_MODEL_ID).strip()
    source = str(cfg.get("source") or "config").strip()
    effort = (reasoning_effort_override or str(cfg.get("reasoningEffort") or "xhigh")).strip().lower()
    if effort not in REASONING_EFFORT_LEVELS:
        effort = "xhigh"
    disable_storage = bool(cfg.get("disableResponseStorage", True))
    temperature = float(cfg.get("temperature", 0.0))
    timeout = int(cfg.get("timeoutSeconds", 180))
    _validate_http_url(base_url)

    started = time.perf_counter()
    usage: dict[str, Any] = {}
    failover_from: str = ""
    allow_failover = bool(cfg.get("enableProviderFailover", True)) and not bool(
        config_override and config_override.get("disableFailover")
    )

    try:
        if provider == "gemini":
            try:
                text, usage, model = _call_gemini(
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    system_prompt=system_prompt,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    expect_json=expect_json,
                    reasoning_effort=effort,
                    images=images,
                    allow_model_cascade=not bool(config_override and config_override.get("disableModelCascade")),
                )
            except RuntimeError:
                fo = (
                    _attempt_provider_failover(
                        ("vsapi", "deepseek"),
                        system_prompt=system_prompt,
                        prompt=prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=timeout,
                        expect_json=expect_json,
                        images=images,
                        fallback_source=source,
                        provider_keys=cfg.get("providerKeys"),
                    )
                    if allow_failover
                    else None
                )
                if fo is None:
                    raise
                failover_from = f"gemini:{model}"
                text, usage = fo["text"], fo["usage"]
                provider, model, wire_api = fo["provider"], fo["model"], fo["wireApi"]
                base_url, source = fo["baseUrl"], fo["source"]
        elif provider == "deepseek":
            global _DEEPSEEK_SUSPENDED_UNTIL, _DEEPSEEK_SUSPENDED_REASON
            is_live_http_ds = getattr(_post_json, "__module__", "") == __name__
            try:
                if is_live_http_ds and allow_failover:
                    with _KIMI_STATE_LOCK:
                        ds_susp_until = _DEEPSEEK_SUSPENDED_UNTIL
                        ds_susp_reason = _DEEPSEEK_SUSPENDED_REASON
                    if ds_susp_until > time.monotonic():
                        raise RuntimeError(ds_susp_reason or "API returned HTTP 402: DeepSeek account insufficient balance")
                text, usage, model = _call_deepseek(
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    system_prompt=system_prompt,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    expect_json=expect_json,
                    reasoning_effort=effort,
                    images=images,
                    allow_model_cascade=not bool(config_override and config_override.get("disableModelCascade")),
                )
                if is_live_http_ds:
                    with _KIMI_STATE_LOCK:
                        _DEEPSEEK_SUSPENDED_UNTIL = 0.0
                        _DEEPSEEK_SUSPENDED_REASON = ""
            except RuntimeError as ds_exc:
                err_msg = str(ds_exc)
                err_low = err_msg.lower()
                if is_live_http_ds and ("insufficient balance" in err_low or "is suspended" in err_low or "http 402" in err_low):
                    with _KIMI_STATE_LOCK:
                        _DEEPSEEK_SUSPENDED_UNTIL = time.monotonic() + 300.0
                        _DEEPSEEK_SUSPENDED_REASON = err_msg
                can_failover_err = (
                    any(tok in err_msg for tok in _FAILOVER_ERROR_TOKENS)
                    or "insufficient balance" in err_low
                    or "is suspended" in err_low
                )
                fo = (
                    _attempt_provider_failover(
                        ("gemini", "vsapi"),
                        system_prompt=system_prompt,
                        prompt=prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=timeout,
                        expect_json=expect_json,
                        images=images,
                        fallback_source=source,
                        provider_keys=cfg.get("providerKeys"),
                    )
                    if allow_failover and can_failover_err
                    else None
                )
                if fo is None:
                    raise
                failover_from = f"deepseek:{model}"
                text, usage = fo["text"], fo["usage"]
                provider, model, wire_api = fo["provider"], fo["model"], fo["wireApi"]
                base_url, source = fo["baseUrl"], fo["source"]
        elif provider == "kimi":
            global _KIMI_SUSPENDED_UNTIL, _KIMI_SUSPENDED_REASON
            is_live_http_kimi = getattr(_post_json, "__module__", "") == __name__
            try:
                if is_live_http_kimi and allow_failover:
                    with _KIMI_STATE_LOCK:
                        susp_until = _KIMI_SUSPENDED_UNTIL
                        susp_reason = _KIMI_SUSPENDED_REASON
                    if susp_until > time.monotonic():
                        raise RuntimeError(susp_reason or "API returned HTTP 429: Kimi account insufficient balance")
                text, usage, model, base_url = _call_kimi(
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    system_prompt=system_prompt,
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    expect_json=expect_json,
                    reasoning_effort=effort,
                    images=images,
                    allow_model_cascade=not bool(config_override and config_override.get("disableModelCascade")),
                )
                if is_live_http_kimi:
                    with _KIMI_STATE_LOCK:
                        _KIMI_SUSPENDED_UNTIL = 0.0
                        _KIMI_SUSPENDED_REASON = ""
            except RuntimeError as kimi_exc:
                err_msg = str(kimi_exc)
                err_low = err_msg.lower()
                if is_live_http_kimi and ("insufficient balance" in err_low or "is suspended" in err_low or "http 402" in err_low):
                    with _KIMI_STATE_LOCK:
                        _KIMI_SUSPENDED_UNTIL = time.monotonic() + 300.0
                        _KIMI_SUSPENDED_REASON = err_msg
                can_failover_err = (
                    any(tok in err_msg for tok in _FAILOVER_ERROR_TOKENS)
                    or "insufficient balance" in err_low
                    or "is suspended" in err_low
                )
                fo = (
                    _attempt_provider_failover(
                        ("deepseek", "gemini", "vsapi"),
                        system_prompt=system_prompt,
                        prompt=prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=timeout,
                        expect_json=expect_json,
                        images=images,
                        fallback_source=source,
                        provider_keys=cfg.get("providerKeys"),
                    )
                    if allow_failover and can_failover_err
                    else None
                )
                if fo is None:
                    raise
                failover_from = f"kimi:{model}"
                text, usage = fo["text"], fo["usage"]
                provider, model, wire_api = fo["provider"], fo["model"], fo["wireApi"]
                base_url, source = fo["baseUrl"], fo["source"]
        elif provider == "anthropic":
            text, usage = _call_anthropic(
                base_url=base_url,
                api_key=api_key,
                model=model,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                images=images,
            )
        elif wire_api == "responses" or base_url.endswith("/responses"):
            try:
                text, usage = _call_responses_api(
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    system_prompt=system_prompt,
                    prompt=prompt,
                    reasoning_effort=effort,
                    disable_response_storage=disable_storage,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    images=images,
                    provider=provider,
                    source=source,
                    max_attempts=2 if provider == "vsapi" else 3,
                )
            except RuntimeError as primary_exc:
                err_msg = str(primary_exc)
                should_try_fallback = (
                    provider == "vsapi"
                    and not (config_override and config_override.get("model"))
                    and any(code in err_msg for code in ("HTTP 400", "HTTP 404", "HTTP 502", "HTTP 503", "HTTP 504"))
                )
                succeeded = False
                if should_try_fallback:
                    prof_model = str(load_codex_runtime_profile().get("model") or "").strip()
                    fallback_candidates: list[str] = []
                    for cand in (prof_model, "gpt-6.1-sol", "gpt-5.6-terra"):
                        if cand and cand != model and cand not in fallback_candidates:
                            fallback_candidates.append(cand)
                    for alt_model in fallback_candidates[:1]:
                        try:
                            text, usage = _call_responses_api(
                                base_url=base_url,
                                api_key=api_key,
                                model=alt_model,
                                system_prompt=system_prompt,
                                prompt=prompt,
                                reasoning_effort=effort,
                                disable_response_storage=disable_storage,
                                max_tokens=max_tokens,
                                timeout=timeout,
                                images=images,
                                provider=provider,
                                source=source,
                                max_attempts=1,
                            )
                            model = alt_model
                            succeeded = True
                            break
                        except Exception:
                            continue
                if not succeeded:
                    explicit_unbacked_override = bool(
                        config_override and config_override.get("apiKey") and not (cfg.get("providerKeys") or {}).get("gemini")
                    )
                    is_gateway_outage = any(tok in err_msg for tok in ("HTTP 502", "HTTP 503", "HTTP 504", "API request failed"))
                    fo = (
                        _attempt_provider_failover(
                            ("gemini", "deepseek"),
                            system_prompt=system_prompt,
                            prompt=prompt,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            timeout=timeout,
                            expect_json=expect_json,
                            images=images,
                            fallback_source=source,
                            provider_keys=cfg.get("providerKeys"),
                        )
                        if allow_failover and is_gateway_outage and not explicit_unbacked_override
                        else None
                    )
                    if fo is None:
                        raise primary_exc
                    failover_from = f"{provider}:{model}"
                    text, usage = fo["text"], fo["usage"]
                    provider, model, wire_api = fo["provider"], fo["model"], fo["wireApi"]
                    base_url, source = fo["baseUrl"], fo["source"]
        else:
            text, usage = _call_openai_compatible(
                base_url=base_url,
                api_key=api_key,
                model=model,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                expect_json=expect_json,
                images=images,
            )
    except Exception as call_exc:
        try:
            record_provider_call_metric(
                provider=provider,
                model=model,
                wire_api=wire_api,
                status="error",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error_message=str(call_exc),
            )
        except Exception:
            pass
        raise

    elapsed_s = time.perf_counter() - started
    elapsed = round(elapsed_s, 2)
    est_cost = 0.0
    try:
        metric_row = record_provider_call_metric(
            provider=provider,
            model=model,
            wire_api=wire_api,
            status="ok",
            latency_ms=elapsed_s * 1000.0,
            usage=usage,
            failover_from=failover_from,
        )
        est_cost = float(metric_row.get("estimatedCostUsd", 0.0))
    except Exception:
        pass
    meta_out: dict[str, Any] = {
        "provider": provider,
        "wireApi": wire_api,
        "model": model,
        "reasoningEffort": effort,
        "baseUrl": base_url,
        "source": source,
        "elapsedSeconds": elapsed,
        "estimatedCostUsd": est_cost,
        "usage": usage,
    }
    if failover_from:
        meta_out["failoverFrom"] = failover_from
    return text, meta_out


def test_api_connection(override: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Run a minimal connectivity and auth check against the configured endpoint."""
    if override and override.get("baseUrl"):
        url = str(override["baseUrl"]).rstrip("/")
        _validate_http_url(url)
        provider = str(override.get("provider") or load_api_config()["provider"])
        profile = resolve_provider_profile(provider)
        if provider != "local_vlm" and profile.get("apiKey") and url != profile["baseUrl"].rstrip("/"):
            _require_key_for_new_endpoint(override, profile["apiKey"])
    # A connection test must only report the result for the provider under test.
    override = {**(override or {}), "enableProviderFailover": False}
    text, meta = call_api_chat(
        "Reply with the single word OK.",
        system_prompt="You are a connectivity test. Reply briefly with OK.",
        max_tokens=64,
        expect_json=False,
        reasoning_effort_override="low",
        config_override=override,
    )
    return {
        "ok": True,
        "reply": text[:160],
        **meta,
    }


def call_vision_ocr(png_bytes: bytes) -> str:
    """Transcribe a handwritten, mathematical, or shadowed exam page 100% on-device (Offline VLM + Multi-OCR Ensemble)."""
    cfg = load_api_config()
    if not cfg.get("enableVisionOcr", True):
        return ""
    from .on_device_hybrid_ocr import transcribe_image_on_device_hybrid

    text, _meta = transcribe_image_on_device_hybrid(png_bytes)
    return text.strip()


def _post_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int,
    stream: bool = False,
    max_attempts: int = 3,
) -> requests.Response:
    attempts = max(1, int(max_attempts))
    verify_target, had_dead_proxy_cert = _sanitize_tls_and_proxy_env()
    bypass_proxy = had_dead_proxy_cert or _should_bypass_env_proxy(url)
    default_ca = _default_ca_bundle()
    req_timeout: Any = (min(10, max(4, int(timeout))), int(timeout))
    last_exc: Optional[Exception] = None

    for attempt in range(1, attempts + 1):
        try:
            if bypass_proxy:
                with requests.Session() as session:
                    session.trust_env = False
                    resp = session.post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                        stream=stream,
                        verify=default_ca,
                    )
            else:
                try:
                    resp = requests.post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                        stream=stream,
                        verify=verify_target,
                    )
                except (
                    requests.exceptions.ProxyError,
                    requests.exceptions.SSLError,
                    requests.exceptions.ConnectionError,
                    OSError,
                ):
                    bypass_proxy = True
                    with requests.Session() as session:
                        session.trust_env = False
                        resp = session.post(
                            url,
                            headers=headers,
                            json=payload,
                            timeout=req_timeout,
                            stream=stream,
                            verify=default_ca,
                        )
            if resp.status_code in {429, 502, 503, 504} and attempt < attempts:
                body_low = (resp.text or "").lower() if resp.status_code == 429 else ""
                if "insufficient balance" not in body_low and "is suspended" not in body_low:
                    delay = 1.1 * attempt
                    headers_obj = getattr(resp, "headers", None)
                    ra = _parse_retry_after(headers_obj.get("Retry-After") if hasattr(headers_obj, "get") else None)
                    if ra is not None:
                        delay = max(delay, min(ra, 8.0))
                    resp.close()
                    time.sleep(delay + random.uniform(0, 0.25))
                    continue
            if hasattr(resp, "encoding"):
                resp_enc = str(getattr(resp, "encoding", None) or "").strip().lower()
                if not resp_enc or resp_enc in {"iso-8859-1", "latin-1", "latin1"}:
                    try:
                        resp.encoding = "utf-8"
                    except Exception:
                        pass
            return resp
        except (requests.RequestException, OSError) as exc:
            last_exc = exc
            bypass_proxy = True
            if attempt < attempts:
                time.sleep(1.1 * attempt)
                continue
            raise RuntimeError(redact_secrets(f"API request failed ({url}): {exc.__class__.__name__}")) from exc
    raise RuntimeError(redact_secrets(f"API request failed ({url}): {last_exc}"))


def _read_bundled_provider_keys() -> dict[str, str]:
    """Read default providerKeys from primary macOS Keychain (and local .env.local env vars) when DATA_DIR differs."""
    is_shareable = os.environ.get("GRADEFORGE_SHAREABLE_BUILD", "").strip().lower() in {"1", "true", "yes", "on"}
    if is_shareable or _ignore_external_keys() or _is_unit_test_process():
        return {}
    kc_keys = load_provider_keys_map(scope="primary", ephemeral=False)
    env_ds = _detect_env_key_for_provider("deepseek")
    if env_ds and kc_keys.get("deepseek") != env_ds:
        kc_keys = {**kc_keys, "deepseek": env_ds}
        save_provider_keys_map(kc_keys, scope="primary", ephemeral=False)
    if kc_keys:
        return kc_keys
    bundled_path = ROOT_DIR / "data" / "api_config.json"
    try:
        if not bundled_path.exists() or bundled_path.resolve() == API_CONFIG_FILE.resolve():
            return {}
        data = json.loads(bundled_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return _sanitize_provider_keys(data.get("providerKeys"))
    except Exception:
        return {}
    return {}


def _secret_scope_and_mode() -> tuple[str, bool]:
    is_ephemeral = (
        _is_unit_test_process()
        or not _is_primary_user_api_config_path(API_CONFIG_FILE)
        or os.environ.get("GRADEFORGE_KEYCHAIN_BACKEND", "").strip().lower() == "memory"
    )
    if not is_ephemeral:
        return "primary", False
    digest = hashlib.sha1(str(API_CONFIG_FILE).encode("utf-8")).hexdigest()[:12]
    return f"ephem:{digest}", True


def _read_json_unlocked() -> dict[str, Any]:
    try:
        raw_data = json.loads(API_CONFIG_FILE.read_text(encoding="utf-8"))
        data = dict(raw_data) if isinstance(raw_data, dict) else {}
    except Exception:
        return {}

    scope, is_ephemeral = _secret_scope_and_mode()
    disk_key = str(data.get("apiKey") or "").strip()
    disk_pkeys = _sanitize_provider_keys(data.get("providerKeys"))
    needs_disk_scrub = False

    rev = str(data.get("keychainRevision") or "").strip()
    eff_scope = f"{scope}:{rev}" if (is_ephemeral and rev) else scope

    if is_ephemeral and not rev:
        kc_key = ""
        kc_pkeys: dict[str, str] = {}
    else:
        kc_key = get_secret(f"{eff_scope}:active_api_key", ephemeral=is_ephemeral)
        kc_pkeys = load_provider_keys_map(scope=eff_scope, ephemeral=is_ephemeral)

    if not is_ephemeral and (disk_key or disk_pkeys):
        merged_mig_pkeys = {**kc_pkeys, **disk_pkeys}
        prov = str(data.get("provider") or "").strip().lower()
        if disk_key and prov and prov != "local_vlm" and prov not in merged_mig_pkeys:
            merged_mig_pkeys[prov] = disk_key
        ok_active = set_secret(f"{scope}:active_api_key", disk_key, ephemeral=False) if disk_key else True
        ok_map = save_provider_keys_map(merged_mig_pkeys, scope=scope, ephemeral=False) if merged_mig_pkeys else True
        if ok_active and ok_map:
            if disk_key:
                kc_key = disk_key
            if merged_mig_pkeys:
                kc_pkeys = merged_mig_pkeys
            needs_disk_scrub = True

    if not is_ephemeral and not _ignore_external_keys():
        env_ds = _detect_env_key_for_provider("deepseek")
        if env_ds and kc_pkeys.get("deepseek") != env_ds and not data.get("apiKeyCleared"):
            kc_pkeys = {**kc_pkeys, "deepseek": env_ds}
            save_provider_keys_map(kc_pkeys, scope=scope, ephemeral=False)

    if needs_disk_scrub:
        scrubbed = {
            **data,
            "apiKey": "",
            "providerKeys": {},
            "secretBackend": keychain_backend_name(ephemeral=False),
        }
        scrubbed.pop("providerProfiles", None)
        scrubbed.pop("ccSwitchVaultRevision", None)
        _write_raw_disk_only(scrubbed)

    data["apiKey"] = disk_key or kc_key
    data["providerKeys"] = {**kc_pkeys, **disk_pkeys}
    data["secretBackend"] = keychain_backend_name(ephemeral=is_ephemeral)
    return data


def _write_raw_disk_only(disk_payload: dict[str, Any]) -> None:
    API_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = API_CONFIG_FILE.with_name(f"{API_CONFIG_FILE.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(json.dumps(disk_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp_path.replace(API_CONFIG_FILE)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    try:
        os.chmod(API_CONFIG_FILE, 0o600)
    except OSError:
        pass


def _write_json_unlocked(payload: dict[str, Any]) -> None:
    scope, is_ephemeral = _secret_scope_and_mode()
    active_key = str(payload.get("apiKey") or "").strip()
    p_keys = _sanitize_provider_keys(payload.get("providerKeys"))

    rev = uuid.uuid4().hex[:12] if is_ephemeral else ""
    eff_scope = f"{scope}:{rev}" if is_ephemeral else scope

    ok_active = set_secret(f"{eff_scope}:active_api_key", active_key, ephemeral=is_ephemeral) if active_key else True
    if not active_key:
        delete_secret(f"{eff_scope}:active_api_key", ephemeral=is_ephemeral)
    ok_map = save_provider_keys_map(p_keys, scope=eff_scope, ephemeral=is_ephemeral) if p_keys else True
    if not p_keys:
        save_provider_keys_map({}, scope=eff_scope, ephemeral=is_ephemeral)

    keep_disk_fallback = (not is_ephemeral) and not (ok_active and ok_map)
    if keep_disk_fallback and _shareable_build():
        raise ValueError("Could not save credentials in macOS Keychain. Unlock Keychain and try again.")
    clean_payload = {k: v for k, v in payload.items() if k not in {"providerProfiles", "ccSwitchVaultRevision"}}
    disk_payload = {
        **clean_payload,
        "apiKey": active_key if keep_disk_fallback else "",
        "providerKeys": p_keys if keep_disk_fallback else {},
        "secretBackend": "json-fallback" if keep_disk_fallback else keychain_backend_name(ephemeral=is_ephemeral),
    }
    if is_ephemeral:
        disk_payload["keychainRevision"] = rev
    else:
        disk_payload.pop("keychainRevision", None)
    _write_raw_disk_only(disk_payload)


__all__ = [
    "API_CONFIG_FILE", "CLEAR_SECRET_SENTINEL", "DEEPSEEK_MODEL_SUGGESTIONS", "DEFAULT_CONFIG",
    "DEFAULT_DEEPSEEK_MODEL_ID", "DEFAULT_KIMI_MODEL_ID", "GEMINI_MODEL_SUGGESTIONS", "HYBRID_DEFAULT_MIGRATION_TAG",
    "KEEP_SECRET_SENTINEL", "KIMI_MODEL_SUGGESTIONS", "LOCAL_VLM_MODEL_SUGGESTIONS", "PROVIDER_PRESETS",
    "REASONING_EFFORT_LEVELS", "VSAPI_MODEL_SUGGESTIONS", "WIRE_API_MODES",
    "_FAILOVER_ERROR_TOKENS", "_GEMINI_COOLDOWN_UNTIL", "_GEMINI_RATE_LOCK", "_INSUFFICIENT_TOKEN_PHRASES",
    "_MOONSHOT_SEMAPHORE", "_attempt_provider_failover", "_call_anthropic", "_call_deepseek",
    "_call_gemini", "_call_kimi", "_call_openai_compatible", "_call_responses_api",
    "_clamp_float", "_clamp_int", "_codex_auth_path", "_codex_config_path",
    "_decode_api_response", "_default_ca_bundle", "_detect_env_key", "_detect_env_key_for_provider",
    "_extract_responses_output_text", "_has_unclosed_think_tag", "_ignore_external_keys", "_is_primary_user_api_config_path",
    "_is_unit_test_process", "_kimi_post_with_concurrency_guard", "_normalize_usage", "_pace_gemini_request",
    "_parse_bool", "_parse_retry_after", "_post_json", "_read_bundled_provider_keys",
    "_read_json_unlocked", "_require_key_for_new_endpoint", "_resolve_v1_endpoint", "_sanitize_provider_keys",
    "_sanitize_tls_and_proxy_env", "_secret_scope_and_mode", "_should_bypass_env_proxy", "_strip_closed_think_tags",
    "_validate_http_url", "_write_json_unlocked", "_write_raw_disk_only",
    "call_api_chat", "call_vision_ocr", "ensure_api_config_file", "is_deepseek_vision_model",
    "is_insufficient_tokens_or_quota_error", "list_selectable_marking_models", "load_api_config", "load_codex_runtime_profile",
    "mask_api_key", "masked_api_config", "resolve_provider_profile", "save_api_config",
    "save_raw_api_config", "select_active_model", "sync_cc_switch_config_to_gradeforge", "sync_codex_config_to_gradeforge",
    "test_api_connection",
]
