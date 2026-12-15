"""Helpers for tests that need a provider to look "configured" without touching real credentials."""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Iterator


@contextmanager
def fake_provider_keys(**keys: str) -> Iterator[None]:
    """Temporarily store dummy ``providerKeys`` in the (temporary, test-only) ``api_config.json``.

    Keys are fake strings, so any accidental un-mocked network call fails with an auth error instead of billing
    a real account. The previous file contents are restored on exit.
    """
    from gradeforge.api_config import API_CONFIG_FILE, ensure_api_config_file

    ensure_api_config_file()
    original = API_CONFIG_FILE.read_text(encoding="utf-8")
    try:
        data = json.loads(original)
        vault = dict(data.get("providerKeys") or {})
        vault.update(keys)
        data["providerKeys"] = vault
        API_CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        yield
    finally:
        API_CONFIG_FILE.write_text(original, encoding="utf-8")
