# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Provider presets, model catalog suggestions, Codex CLI profile loader, environment key
discovery, and validation/clamping helpers extracted from `api_config.py`.
"""

from __future__ import annotations

import ipaddress
import json
import os
import sys
import tomllib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None  # type: ignore[assignment]

from .local_vlm import LOCAL_VLM_PROFILES

KEEP_SECRET_SENTINEL = "__KEEP__"
CLEAR_SECRET_SENTINEL = "__CLEAR__"

REASONING_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max", "ultra")
WIRE_API_MODES = ("responses", "chat_completions")

DEFAULT_DEEPSEEK_MODEL_ID = "deepseek-flash"
DEFAULT_KIMI_MODEL_ID = "kimi-k3"
HYBRID_DEFAULT_MIGRATION_TAG = "5.1.0"

# HTTP / transport failures that justify switching to a backup provider (auth / validation errors do not).
_FAILOVER_ERROR_TOKENS = ("HTTP 402", "HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "API request failed")

_INSUFFICIENT_TOKEN_PHRASES: tuple[str, ...] = (
    "http 402",
    "http 429",
    "insufficient balance",
    "insufficient_balance",
    "insufficient_quota",
    "insufficient quota",
    "quota exceeded",
    "resource_exhausted",
    "insufficient tokens",
    "insufficient credit",
    "credit balance",
    "out of credits",
    "out of tokens",
    "token quota",
    "arrears",
    "payment required",
    "billing hard limit",
    "exceeded your current quota",
    "is suspended",
)


def is_deepseek_vision_model(model: str) -> bool:
    """Return True when a DeepSeek model supports native multimodal image input (e.g. DeepSeek-V4.1-Flash / deepseek-flash)."""
    low = str(model or "").strip().lower()
    if not low:
        return False
    if low in {"deepseek-v4-pro", "deepseek-reasoner"} or "v4-pro" in low or "reasoner" in low:
        return False
    return (
        low in {"deepseek-flash", "deepseek-v4.1-flash", "deepseek-v4-flash", "deepseek-chat"}
        or "flash" in low
        or "vl" in low
    )


def is_insufficient_tokens_or_quota_error(exc_or_msg: Any) -> bool:
    """Return True when a cloud API error indicates insufficient tokens, balance, credits, or quota."""
    low = str(exc_or_msg or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _INSUFFICIENT_TOKEN_PHRASES)


def mask_api_key(key: str) -> str:
    cleaned = str(key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}...{cleaned[-4:]}"


PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "local_vlm": {
        "label": "v4.9 Offline Hybrid 3A Engine (Apple Silicon On-Device VLM + OpenCV CV + SymPy)",
        "baseUrl": "http://127.0.0.1",
        "model": "qwen3-vl-2b",
        "wireApi": "chat_completions",
        "reasoningEffort": "high",
    },
    "vsapi": {
        "label": "ChatGPT-compatible · CC Switch / Responses API",
        "baseUrl": "https://api.openai.com/v1",
        "model": "gpt-6.1-terra",
        "wireApi": "responses",
        "reasoningEffort": "high",
    },
    "openai": {
        "label": "OpenAI (Official API)",
        "baseUrl": "https://api.openai.com/v1",
        "model": "gpt-6.1-sol",
        "wireApi": "responses",
        "reasoningEffort": "xhigh",
    },
    "gemini": {
        "label": "Google Gemini Free-Tier (3.8 Flash / 4 Hydrogen)",
        "baseUrl": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-3.8-flash",
        "wireApi": "chat_completions",
        "reasoningEffort": "medium",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "baseUrl": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-4-20250514",
        "wireApi": "chat_completions",
        "reasoningEffort": "high",
    },
    "deepseek": {
        "label": "Hybrid Vision + DeepSeek (Default · Official API · V4.1 Flash Multimodal)",
        "baseUrl": "https://api.deepseek.com/v1",
        "model": DEFAULT_DEEPSEEK_MODEL_ID,
        "wireApi": "chat_completions",
        "reasoningEffort": "high",
    },
    "kimi": {
        "label": "Hybrid Vision + Moonshot Kimi (K3 / K3.1 Pro Multimodal)",
        "baseUrl": "https://api.moonshot.cn/v1",
        "model": DEFAULT_KIMI_MODEL_ID,
        "wireApi": "chat_completions",
        "reasoningEffort": "high",
    },
    "openai-compatible": {
        "label": "OpenAI-Compatible / Custom",
        "baseUrl": "https://api.openai.com/v1",
        "model": "gpt-4o",
        "wireApi": "chat_completions",
        "reasoningEffort": "high",
    },
}

VSAPI_MODEL_SUGGESTIONS: tuple[dict[str, Any], ...] = tuple(
    {"id": model_id, "label": f"GPT · {model_id} (Responses API)"}
    for model_id in (
        "gpt-5.3-codex-spark",
        "gpt-5.4",
        "gpt-5.4-mini",
        "gpt-5.6",
        "gpt-5.6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-6-astra",
        "gpt-6-luna",
        "gpt-6-sol",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.3-astra",
    )
)

GEMINI_MODEL_SUGGESTIONS: tuple[dict[str, Any], ...] = (
    {"id": "gemini-3.8-flash", "label": "Hybrid Vision + Gemini 3.8 Flash (Free-Tier Token Saver)", "contextWindow": 1048576},
    {"id": "gemini-3.6-flash", "label": "Hybrid Vision + Gemini 3.6 Flash (High-Precision Reasoning)", "contextWindow": 1048576},
    {"id": "gemini-3.5-flash", "label": "Hybrid Vision + Gemini 3.5 Flash (Full Reasoning · High Availability)", "contextWindow": 1048576},
    {"id": "gemini-3.5-flash-lite", "label": "Hybrid Vision + Gemini 3.5 Flash-Lite (Fast · High Availability)", "contextWindow": 1048576},
    {"id": "gemini-4-hydrogen", "label": "Hybrid Vision + Gemini 4 Hydrogen (Flagship Reasoning)", "contextWindow": 1048576},
    {"id": "gemini-3.7-flash", "label": "Hybrid Vision + Gemini 3.7 Flash", "contextWindow": 1048576},
    {"id": "gemma-4-26b-a4b-it", "label": "Hybrid Vision + Gemma 4 26B MoE (Fast Open-Weights Bucket)", "contextWindow": 262144},
    {"id": "gemma-4-31b-it", "label": "Hybrid Vision + Gemma 4 31B IT (Open-Weights Quota Bucket)", "contextWindow": 262144},
    {"id": "gemini-4-neon", "label": "Hybrid Vision + Gemini 4 Neon (High Capability)", "contextWindow": 1048576},
    {"id": "gemini-4-carbon", "label": "Hybrid Vision + Gemini 4 Carbon (Balanced)", "contextWindow": 1048576},
    {"id": "gemini-3.1-flash-lite", "label": "Hybrid Vision + Gemini 3.1 Flash-Lite (Emergency Fallback Only)", "contextWindow": 1048576},
)

DEEPSEEK_MODEL_SUGGESTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "deepseek-flash",
        "label": "Hybrid Vision + DeepSeek V4.1 Flash (Default · 1M Context · Multimodal Reasoning)",
        "contextWindow": 1048576,
        "supportsVision": True,
    },
    {
        "id": "deepseek-v4-pro",
        "label": "Hybrid Vision + DeepSeek V4 Pro (1M Context · Flagship Reasoning)",
        "contextWindow": 1048576,
        "supportsVision": False,
    },
    {
        "id": "deepseek-reasoner",
        "label": "Hybrid Vision + DeepSeek Reasoner (R1 Alias → V4 Pro)",
        "contextWindow": 131072,
        "supportsVision": False,
    },
    {
        "id": "deepseek-chat",
        "label": "Hybrid Vision + DeepSeek Chat (V3 Alias → V4.1 Flash)",
        "contextWindow": 131072,
        "supportsVision": True,
    },
)

KIMI_MODEL_SUGGESTIONS: tuple[dict[str, Any], ...] = (
    {"id": "kimi-k3", "label": "Hybrid Vision + Kimi K3 (1M Context · Multimodal Reasoning)", "contextWindow": 1048576},
    {"id": "kimi-k3.1-pro", "label": "Hybrid Vision + Kimi K3.1 Pro (1M Context · Flagship Multimodal Reasoning)", "contextWindow": 1048576},
    {"id": "kimi-k3.1-pro-highspeed", "label": "Hybrid Vision + Kimi K3.1 Pro Highspeed (1M Context · Fast Multimodal)", "contextWindow": 1048576},
    {"id": "kimi-k2.7-code", "label": "Hybrid Vision + Kimi K2.7 Code (256k Context · STEM & Code Multimodal)", "contextWindow": 262144},
    {"id": "kimi-k2.7-code-highspeed", "label": "Hybrid Vision + Kimi K2.7 Code Highspeed (256k Context · Fast STEM)", "contextWindow": 262144},
    {"id": "kimi-k2.6", "label": "Hybrid Vision + Kimi K2.6 (256k Context · Balanced Multimodal)", "contextWindow": 262144},
)

LOCAL_VLM_MODEL_SUGGESTIONS: tuple[dict[str, Any], ...] = tuple(
    {
        "id": prof.id,
        "label": prof.display_name,
        "contextWindow": 4096,
        "ramBadge": prof.ram_badge,
        "peakRamGb": prof.peak_ram_gb,
    }
    for prof in LOCAL_VLM_PROFILES.values()
)

DEFAULT_CONFIG: dict[str, Any] = {
    "provider": "deepseek",
    "useCodexAuth": False,
    "enableProviderFailover": True,
    "apiKey": "",
    "providerKeys": {},
    "baseUrl": "https://api.deepseek.com/v1",
    "wireApi": "chat_completions",
    "model": DEFAULT_DEEPSEEK_MODEL_ID,
    "reasoningEffort": "high",
    "disableResponseStorage": True,
    "temperature": 0.0,
    "timeoutSeconds": 180,
    "enableVisionOcr": True,
    "onboardingCompleted": False,
    "hybridDefaultVersion": HYBRID_DEFAULT_MIGRATION_TAG,
}


def _codex_auth_path() -> Path:
    override = os.environ.get("CODEX_AUTH_FILE", "").strip()
    return Path(override).expanduser() if override else (Path.home() / ".codex" / "auth.json")


def _codex_config_path() -> Path:
    override = os.environ.get("CODEX_CONFIG_TOML", "").strip()
    return Path(override).expanduser() if override else (Path.home() / ".codex" / "config.toml")


def _is_unit_test_process() -> bool:
    """True ONLY when the Python process was launched as a unit-test runner (never merely because scipy/numpy imported unittest)."""
    if "_pytest" in sys.modules:
        return True
    main_mod = sys.modules.get("__main__")
    main_pkg = str(getattr(main_mod, "__package__", "") or "").lower()
    main_file = str(getattr(main_mod, "__file__", "") or "").replace("\\", "/").lower()
    if main_pkg == "unittest" or "/unittest/" in main_file or Path(main_file).name.startswith("test_"):
        return True
    for arg in sys.argv[:3]:
        norm = str(arg or "").replace("\\", "/").lower()
        name = Path(norm).name
        if name in {"unittest", "pytest"} or name.startswith("test_") or "/unittest/" in norm:
            return True
    return False


def _ignore_external_keys() -> bool:
    """True when ``GRADEFORGE_IGNORE_BUNDLED_KEYS`` asks us to ignore keys outside the active DATA_DIR."""
    return _shareable_build() or _parse_bool(os.environ.get("GRADEFORGE_IGNORE_BUNDLED_KEYS"), default=False)


def _shareable_build() -> bool:
    return os.environ.get("GRADEFORGE_SHAREABLE_BUILD", "").strip().lower() in {"1", "true", "yes", "on"}


def load_codex_runtime_profile() -> dict[str, Any]:
    """Read live credentials and provider settings from ~/.codex/auth.json and ~/.codex/config.toml."""
    auth_file = _codex_auth_path()
    cfg_file = _codex_config_path()
    profile: dict[str, Any] = {
        "apiKey": "",
        "source": "",
        "provider": "vsapi",
        "baseUrl": "https://api.openai.com/v1",
        "wireApi": "responses",
        "model": PROVIDER_PRESETS["vsapi"]["model"],
        "reasoningEffort": PROVIDER_PRESETS["vsapi"]["reasoningEffort"],
        "disableResponseStorage": True,
        "authPath": str(auth_file),
        "configTomlPath": str(cfg_file),
    }
    if _shareable_build() or _parse_bool(os.environ.get("GRADEFORGE_DISABLE_CODEX_AUTH"), default=False):
        return profile

    if auth_file.exists():
        try:
            data = json.loads(auth_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
                key = (
                    str(data.get("OPENAI_API_KEY") or "").strip()
                    or str(data.get("api_key") or "").strip()
                    or str(data.get("apiKey") or "").strip()
                    or str(tokens.get("access_token") or "").strip()
                    or str(data.get("access_token") or "").strip()
                )
                if key:
                    profile["apiKey"] = key
                    profile["source"] = str(auth_file)
        except Exception:
            pass

    if cfg_file.exists():
        raw_toml = ""
        try:
            raw_toml = cfg_file.read_text(encoding="utf-8", errors="ignore")
            parsed = tomllib.loads(raw_toml)
        except Exception:
            parsed = {}

        if isinstance(parsed, dict) and parsed:
            toml_model = str(parsed.get("model") or "").strip()
            if toml_model:
                profile["model"] = toml_model
            toml_effort = str(parsed.get("model_reasoning_effort") or "").strip().lower()
            if toml_effort in REASONING_EFFORT_LEVELS:
                profile["reasoningEffort"] = toml_effort
            if "disable_response_storage" in parsed:
                profile["disableResponseStorage"] = bool(parsed["disable_response_storage"])
            provider_name = str(parsed.get("model_provider") or "vsapi").strip() or "vsapi"
            providers_tbl = parsed.get("model_providers")
            if isinstance(providers_tbl, dict):
                prov_cfg = providers_tbl.get(provider_name) or providers_tbl.get("vsapi") or {}
                if isinstance(prov_cfg, dict):
                    b_url = str(prov_cfg.get("base_url") or "").strip()
                    if b_url.startswith(("http://", "https://")):
                        profile["baseUrl"] = b_url.rstrip("/")
                    w_api = str(prov_cfg.get("wire_api") or "").strip().lower()
                    if w_api in WIRE_API_MODES:
                        profile["wireApi"] = w_api
        elif raw_toml:
            for line in raw_toml.splitlines():
                stripped = line.strip()
                if stripped.startswith("base_url") and "=" in stripped:
                    candidate = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    if candidate.startswith(("http://", "https://")):
                        profile["baseUrl"] = candidate.rstrip("/")
                elif stripped.startswith("wire_api") and "=" in stripped:
                    w_val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    if w_val in WIRE_API_MODES:
                        profile["wireApi"] = w_val
                elif stripped.startswith(("model ", "model=")):
                    m_val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    if m_val:
                        profile["model"] = m_val

    if not profile["apiKey"] and not _ignore_external_keys() and "api.openai.com" in str(profile.get("baseUrl") or "").lower():
        home_env = Path.home() / ".env"
        if home_env.exists():
            try:
                for line in home_env.read_text(encoding="utf-8").splitlines():
                    stripped = line.strip()
                    if stripped.startswith("OPENAI_API_KEY="):
                        val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            profile["apiKey"] = val
                            profile["source"] = str(home_env)
                            break
            except Exception:
                pass

    return profile


def _detect_env_key_for_provider(provider: str) -> str:
    if _shareable_build():
        return ""
    if provider == "kimi":
        return (
            os.environ.get("KIMI_API_KEY", "").strip()
            or os.environ.get("MOONSHOT_API_KEY", "").strip()
        )
    env_by_provider = {
        "vsapi": "OPENAI_API_KEY",
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
    }
    env_name = env_by_provider.get(provider, "")
    return os.environ.get(env_name, "").strip() if env_name else ""


def _sanitize_provider_keys(raw_map: Any) -> dict[str, str]:
    if not isinstance(raw_map, dict):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in raw_map.items():
        prov = str(k or "").strip().lower()
        val = str(v or "").strip()
        if prov and val and val not in {KEEP_SECRET_SENTINEL, CLEAR_SECRET_SENTINEL}:
            cleaned[prov] = val
    return cleaned


def _detect_env_key() -> tuple[str, str]:
    if _shareable_build():
        return "", ""
    mapping = (
        ("DEEPSEEK_API_KEY", "deepseek"),
        ("OPENAI_API_KEY", "vsapi"),
        ("GEMINI_API_KEY", "gemini"),
        ("KIMI_API_KEY", "kimi"),
        ("MOONSHOT_API_KEY", "kimi"),
        ("ANTHROPIC_API_KEY", "anthropic"),
    )
    for env_name, provider in mapping:
        value = os.environ.get(env_name, "").strip()
        if value:
            return provider, value
    return "", ""


def _parse_bool(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _validate_http_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("API Base URL must start with http:// or https:// and include a host.")
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise ValueError("Use a base URL without credentials, query parameters or fragments. Enter the key in the API Key field.")


def _sanitize_vsapi_profile(value: Any) -> dict[str, str]:
    """Keep only non-secret, validated Responses gateway settings."""
    if not isinstance(value, dict):
        return {}
    profile: dict[str, str] = {}
    base_url = str(value.get("baseUrl") or "").strip().rstrip("/")
    if base_url:
        try:
            _validate_http_url(base_url)
        except ValueError:
            base_url = ""
        if base_url:
            profile["baseUrl"] = base_url
    wire_api = str(value.get("wireApi") or "").strip().lower()
    if wire_api in WIRE_API_MODES:
        profile["wireApi"] = wire_api
    model = str(value.get("model") or "").strip()
    if model and len(model) <= 200 and not any(ord(char) < 32 for char in model):
        profile["model"] = model
    effort = str(value.get("reasoningEffort") or "").strip().lower()
    if effort in REASONING_EFFORT_LEVELS:
        profile["reasoningEffort"] = effort
    provider_name = str(value.get("providerName") or "").strip()
    if provider_name and len(provider_name) <= 120 and not any(ord(char) < 32 for char in provider_name):
        profile["providerName"] = provider_name
    return profile


def provider_settings(data: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Collect only reusable connection fields. Credentials stay in the provider keyring."""
    stored = data.get("providerSettings")
    settings: dict[str, dict[str, str]] = {}
    for name in PROVIDER_PRESETS:
        if name in {"vsapi", "local_vlm"}:
            continue
        row = data if name == data.get("provider") else (stored.get(name) if isinstance(stored, dict) else None)
        profile = _sanitize_vsapi_profile(row)
        profile.pop("providerName", None)
        if profile:
            settings[name] = profile
    return settings


def _vsapi_profile_for_save(
    current: Any,
    incoming: Any,
    existing: dict[str, Any],
    *,
    existing_provider: str,
    provider: str,
    provider_changed: bool,
    base_url: str,
    wire_api: str,
    model: str,
    reasoning_effort: str,
) -> dict[str, str]:
    profile = _sanitize_vsapi_profile(current)
    if isinstance(incoming, dict):
        profile.update(_sanitize_vsapi_profile(incoming))
    if existing_provider == "vsapi" and provider_changed:
        profile = _sanitize_vsapi_profile({
            **profile,
            "baseUrl": existing.get("baseUrl"), "wireApi": existing.get("wireApi") or "responses",
            "model": existing.get("model"), "reasoningEffort": existing.get("reasoningEffort") or "high",
        })
    return _sanitize_vsapi_profile({
        **profile,
        **({"baseUrl": base_url, "wireApi": wire_api, "model": model, "reasoningEffort": reasoning_effort} if provider == "vsapi" else {}),
    })


def _clamp_float(value: Any, *, minimum: float, maximum: float, default: float) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, numeric))


def _clamp_int(value: Any, *, minimum: int, maximum: int, default: int) -> int:
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, numeric))


_CA_ENV_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")
_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _require_key_for_new_endpoint(fields: dict[str, Any], saved_key: str) -> None:
    candidate = str(fields.get("apiKey") or "").strip()
    if candidate in {"", KEEP_SECRET_SENTINEL, CLEAR_SECRET_SENTINEL, mask_api_key(saved_key)}:
        raise ValueError("Enter the API key for the new endpoint before testing or saving it.")


def _default_ca_bundle() -> bool | str:
    if certifi is not None:
        try:
            ca_path = certifi.where()
            if ca_path and Path(ca_path).is_file():
                return ca_path
        except Exception:
            pass
    return True


def _sanitize_tls_and_proxy_env() -> tuple[bool | str, bool]:
    """Scrub missing/dead TLS CA bundle env vars and dead ephemeral proxy vars; return (verify, had_dead_proxy_cert)."""
    had_dead_proxy_cert = False
    valid_custom_ca: Optional[str] = None

    for key in _CA_ENV_KEYS:
        raw_val = os.environ.get(key, "").strip()
        if not raw_val:
            continue
        if Path(raw_val).is_file():
            valid_custom_ca = raw_val
        else:
            if "proxy_cert_" in raw_val:
                had_dead_proxy_cert = True
            os.environ.pop(key, None)

    if had_dead_proxy_cert:
        for pkey in _PROXY_ENV_KEYS:
            pval = os.environ.get(pkey, "").strip().lower()
            if "127.0.0.1" in pval or "localhost" in pval:
                os.environ.pop(pkey, None)
        valid_custom_ca = None

    verify_target: bool | str = valid_custom_ca if valid_custom_ca else _default_ca_bundle()
    return verify_target, had_dead_proxy_cert


def _should_bypass_env_proxy(url: str) -> bool:
    """Bypass HTTP_PROXY for direct IPv4/IPv6 gateways and localhost."""
    host = (urlparse(url).hostname or "").strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _parse_retry_after(value: Any) -> Optional[float]:
    if not isinstance(value, (str, bytes, int, float)):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    try:
        raw = value.decode("latin-1").strip() if isinstance(value, bytes) else value.strip()
        if not raw:
            return None
        if raw.replace(".", "", 1).isdigit():
            return max(0.0, float(raw))
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None
