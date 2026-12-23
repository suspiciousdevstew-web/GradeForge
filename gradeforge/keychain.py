# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from threading import RLock
from typing import Optional


KEYCHAIN_SERVICE = "com.gradeforge.secrets"
_SECURITY_BIN = Path("/usr/bin/security")
_LOCK = RLock()
_CACHE: dict[tuple[str, str], Optional[str]] = {}
_MEMORY_STORE: dict[tuple[str, str], str] = {}


def active_keychain_service() -> str:
    return os.environ.get("GRADEFORGE_KEYCHAIN_SERVICE", "").strip() or KEYCHAIN_SERVICE


def is_macos_keychain_available() -> bool:
    backend = os.environ.get("GRADEFORGE_KEYCHAIN_BACKEND", "").strip().lower()
    if backend == "memory":
        return False
    return sys.platform == "darwin" and _SECURITY_BIN.exists()


def backend_name(*, ephemeral: bool = False) -> str:
    if ephemeral or not is_macos_keychain_available():
        return "memory-keyring"
    return "macos-keychain"


def get_secret(
    account: str,
    *,
    service: Optional[str] = None,
    ephemeral: bool = False,
) -> str:
    """Retrieve a secret string from macOS Keychain (or isolated memory keyring in tests/CI)."""
    eff_service = service or active_keychain_service()
    key = (eff_service, account)
    with _LOCK:
        if ephemeral or not is_macos_keychain_available():
            return _MEMORY_STORE.get(key, "")
        if key in _CACHE:
            return _CACHE[key] or ""

        proc = subprocess.run(
            [str(_SECURITY_BIN), "find-generic-password", "-a", account, "-s", eff_service, "-w"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            _CACHE[key] = ""
            return ""
        secret = proc.stdout.rstrip("\r\n")
        _CACHE[key] = secret
        return secret


def set_secret(
    account: str,
    secret: str,
    *,
    service: Optional[str] = None,
    ephemeral: bool = False,
) -> bool:
    """Store or update a secret in macOS Keychain (`security add-generic-password -U`)."""
    clean = str(secret or "").strip()
    if not clean:
        return delete_secret(account, service=service, ephemeral=ephemeral)

    eff_service = service or active_keychain_service()
    key = (eff_service, account)
    with _LOCK:
        if ephemeral or not is_macos_keychain_available():
            _MEMORY_STORE[key] = clean
            return True

        proc = subprocess.run(
            [
                str(_SECURITY_BIN),
                "add-generic-password",
                "-U",
                "-a",
                account,
                "-s",
                eff_service,
                "-w",
                clean,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            _CACHE[key] = clean
            return True
        # Fallback to memory cache if Keychain is locked in a headless session
        _MEMORY_STORE[key] = clean
        _CACHE[key] = clean
        return False


def delete_secret(
    account: str,
    *,
    service: Optional[str] = None,
    ephemeral: bool = False,
) -> bool:
    eff_service = service or active_keychain_service()
    key = (eff_service, account)
    with _LOCK:
        if ephemeral or not is_macos_keychain_available():
            return _MEMORY_STORE.pop(key, None) is not None

        _CACHE.pop(key, None)
        _MEMORY_STORE.pop(key, None)
        proc = subprocess.run(
            [str(_SECURITY_BIN), "delete-generic-password", "-a", account, "-s", eff_service],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0


def load_provider_keys_map(*, scope: str = "primary", ephemeral: bool = False) -> dict[str, str]:
    raw = get_secret(f"{scope}:provider_keys", ephemeral=ephemeral)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        str(k).strip().lower(): str(v).strip()
        for k, v in parsed.items()
        if str(k).strip() and str(v or "").strip()
    }


def save_provider_keys_map(
    provider_keys: dict[str, str],
    *,
    scope: str = "primary",
    ephemeral: bool = False,
) -> bool:
    clean_map = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (provider_keys or {}).items()
        if str(k).strip() and str(v or "").strip()
    }
    account = f"{scope}:provider_keys"
    if not clean_map:
        return delete_secret(account, ephemeral=ephemeral)
    return set_secret(account, json.dumps(clean_map, sort_keys=True), ephemeral=ephemeral)


def clear_ephemeral_secrets(scope_prefix: Optional[str] = None) -> None:
    with _LOCK:
        if scope_prefix is None:
            _MEMORY_STORE.clear()
            return
        to_remove = [k for k in _MEMORY_STORE if k[1].startswith(scope_prefix)]
        for k in to_remove:
            _MEMORY_STORE.pop(k, None)
