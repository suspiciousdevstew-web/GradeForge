# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
from typing import Any, Optional

from fastapi import Request

from .keychain import backend_name, get_secret, set_secret


AUTH_COOKIE_NAME = "gf_session"
AUTH_TOKEN_ACCOUNT = "server_auth_token"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _is_ephemeral_auth() -> bool:
    return os.environ.get("GRADEFORGE_KEYCHAIN_BACKEND", "").strip().lower() == "memory"


def get_or_create_server_token(*, ephemeral: Optional[bool] = None) -> str:
    """Load the server access token from env or macOS Keychain, creating one if absent."""
    env_tok = os.environ.get("GRADEFORGE_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    use_ephemeral = _is_ephemeral_auth() if ephemeral is None else bool(ephemeral)
    existing = get_secret(AUTH_TOKEN_ACCOUNT, ephemeral=use_ephemeral)
    if existing and len(existing) >= 24:
        return existing
    fresh = f"gf_tok_{secrets.token_urlsafe(32)}"
    set_secret(AUTH_TOKEN_ACCOUNT, fresh, ephemeral=use_ephemeral)
    return fresh


def rotate_server_token(*, ephemeral: Optional[bool] = None) -> str:
    use_ephemeral = _is_ephemeral_auth() if ephemeral is None else bool(ephemeral)
    fresh = f"gf_tok_{secrets.token_urlsafe(32)}"
    set_secret(AUTH_TOKEN_ACCOUNT, fresh, ephemeral=use_ephemeral)
    return fresh


def build_session_cookie_value(token: str) -> str:
    return hmac.new(token.encode("utf-8"), b"gradeforge-http-session-v1", hashlib.sha256).hexdigest()


def is_loopback_address(host_value: str) -> bool:
    raw = str(host_value or "").strip().lower()
    if not raw:
        return False
    if raw.startswith("[") and "]" in raw:
        raw = raw[1 : raw.index("]")]
    elif raw.count(":") == 1:
        raw = raw.split(":", 1)[0]
    if raw in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def is_Local_only_bind_host() -> bool:
    bind_host = os.environ.get("GRADEFORGE_BIND_HOST", "127.0.0.1").strip()
    return is_loopback_address(bind_host)


def is_auth_required_for_request(request: Request) -> bool:
    """
    Require token/cookie authentication whenever:
    1. GRADEFORGE_REQUIRE_AUTH is truthy, OR
    2. Server bind host is non-loopback (e.g. 0.0.0.0 / LAN IP), OR
    3. Client IP, Host header, or X-Forwarded-For indicates access beyond localhost.
    """
    force = os.environ.get("GRADEFORGE_REQUIRE_AUTH", "").strip().lower()
    if force in {"1", "true", "yes", "on"}:
        return True
    if not is_Local_only_bind_host():
        return True

    client_host = request.client.host if request.client and request.client.host else ""
    if client_host and not is_loopback_address(client_host):
        return True

    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        first_hop = xff.split(",", 1)[0].strip()
        if first_hop and not is_loopback_address(first_hop):
            return True

    host_hdr = request.headers.get("host", "").strip()
    if host_hdr and not is_loopback_address(host_hdr):
        return True

    return False


def extract_presented_token(request: Request) -> tuple[str, str]:
    """Return (credential_value, mode) where mode is 'token' or 'cookie' or ''."""
    auth_hdr = request.headers.get("authorization", "").strip()
    if auth_hdr.lower().startswith("bearer "):
        cand = auth_hdr[7:].strip()
        if cand:
            return cand, "token"

    x_tok = request.headers.get("x-gradeforge-token", "").strip()
    if x_tok:
        return x_tok, "token"

    q_tok = request.query_params.get("gf_token", "").strip()
    if q_tok:
        return q_tok, "token"

    cookie_val = request.cookies.get(AUTH_COOKIE_NAME, "").strip()
    if cookie_val:
        return cookie_val, "cookie"

    return "", ""


def verify_request_authenticated(request: Request) -> bool:
    expected = get_or_create_server_token()
    presented, mode = extract_presented_token(request)
    if not presented:
        return False
    if mode == "token":
        return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))
    if mode == "cookie":
        expected_cookie = build_session_cookie_value(expected)
        return hmac.compare_digest(presented.encode("utf-8"), expected_cookie.encode("utf-8"))
    return False


def verify_token_string(candidate: str) -> bool:
    clean = str(candidate or "").strip()
    if not clean:
        return False
    expected = get_or_create_server_token()
    return hmac.compare_digest(clean.encode("utf-8"), expected.encode("utf-8"))


def get_auth_status(request: Request) -> dict[str, Any]:
    required = is_auth_required_for_request(request)
    authenticated = verify_request_authenticated(request)
    client_host = request.client.host if request.client and request.client.host else ""
    is_local_client = (not client_host or is_loopback_address(client_host)) and not request.headers.get("x-forwarded-for")
    token = get_or_create_server_token()
    masked = f"{token[:10]}...{token[-4:]}" if len(token) > 16 else "***"
    return {
        "authRequired": required,
        "authenticated": authenticated or (not required),
        "tokenAuthenticated": authenticated,
        "bindHost": os.environ.get("GRADEFORGE_BIND_HOST", "127.0.0.1"),
        "secretBackend": backend_name(ephemeral=_is_ephemeral_auth()),
        "tokenPreview": masked,
        # Only reveal copyable token over direct local loopback when already permitted
        "localBootstrapToken": token if (is_local_client and (not required or authenticated)) else None,
    }
