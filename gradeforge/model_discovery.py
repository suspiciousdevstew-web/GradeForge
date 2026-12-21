from __future__ import annotations

import hashlib
import ipaddress
import time
from threading import Lock
from typing import Any
from urllib.parse import urlparse

import requests

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None


_CACHE_LOCK = Lock()
_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_FAILURES: dict[str, float] = {}
_FAILURE_TTL_SECONDS = 30


def _should_bypass_proxy(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _remember_failure(cache_key: str, failed_until: float) -> None:
    with _CACHE_LOCK:
        _FAILURES[cache_key] = failed_until
        if len(_FAILURES) > 8:
            oldest_key = min(_FAILURES, key=_FAILURES.get)
            _FAILURES.pop(oldest_key, None)


def fetch_vsapi_model_suggestions(profile: dict[str, Any], fallback: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    """Discover the models available from a Responses API endpoint with a safe fallback."""
    default_models = [dict(item) for item in fallback]
    api_key = str(profile.get("apiKey") or "").strip()
    base_url = str(profile.get("baseUrl") or "").strip().rstrip("/")
    if not api_key or not base_url:
        return default_models

    cache_key = f"{base_url}:{hashlib.sha256(api_key.encode('utf-8')).hexdigest()}"
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached and now - cached[0] < 300:
            return [dict(item) for item in cached[1]]
        if _FAILURES.get(cache_key, 0) > now:
            if cached and now - cached[0] < 3600:
                return [dict(item) for item in cached[1]]
            return default_models

    endpoint = base_url if base_url.endswith("/models") else f"{base_url}/models"
    session = requests.Session()
    session.trust_env = not _should_bypass_proxy(endpoint)
    try:
        verify: bool | str = certifi.where() if certifi is not None else True
        response = session.get(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=(2, 4),
            verify=verify,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        _remember_failure(cache_key, now + _FAILURE_TTL_SECONDS)
        if cached and now - cached[0] < 3600:
            return [dict(item) for item in cached[1]]
        return default_models
    finally:
        session.close()

    entries = payload.get("data", []) if isinstance(payload, dict) else payload if isinstance(payload, list) else []
    known = {str(item.get("id") or ""): item for item in default_models}
    suggestions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        model_id = entry if isinstance(entry, str) else (entry.get("id") if isinstance(entry, dict) else "")
        model_id = str(model_id or "").strip()
        if not model_id or len(model_id) > 200 or any(ord(char) < 32 for char in model_id) or model_id in seen:
            continue
        seen.add(model_id)
        item = dict(known.get(model_id) or {"id": model_id, "label": f"GPT · {model_id} (Responses API)"})
        item["id"] = model_id
        suggestions.append(item)

    if not suggestions:
        _remember_failure(cache_key, now + _FAILURE_TTL_SECONDS)
        return [dict(item) for item in cached[1]] if cached and now - cached[0] < 3600 else default_models

    with _CACHE_LOCK:
        _FAILURES.pop(cache_key, None)
        if len(_CACHE) >= 8:
            oldest_key = min(_CACHE, key=lambda key: _CACHE[key][0])
            _CACHE.pop(oldest_key, None)
        _CACHE[cache_key] = (now, suggestions)
    return [dict(item) for item in suggestions]
