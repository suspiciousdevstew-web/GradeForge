# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Centralized secret redaction, exception classification, and structured error payloads."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any, Optional

import requests


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{12,}"), "[redacted]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "[redacted]"),
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._\-~+/=]{12,}"), r"\1 [redacted]"),
    (
        re.compile(
            r"""(?i)((?:api[_-]?key|x-api-key|x-goog-api-key|access[_-]?token|authorization)["']?\s*[:=]\s*["']?)[A-Za-z0-9._\-~+/=]{12,}"""
        ),
        r"\1[redacted]",
    ),
    (re.compile(r"""([?&](?:key|api_key|token)=)[^&\s"']{8,}"""), r"\1[redacted]"),
    (re.compile(r"\bgf_[A-Za-z0-9_\-]{16,}"), "[redacted]"),
)

_UNREADABLE_DOC_RE = re.compile(
    r"password-protected|encrypted|unsupported file|could not (?:read|open|extract)|no readable text|is empty"
)

_COPY: dict[str, tuple[str, str]] = {
    "api_auth": (
        "API Key Not Accepted",
        "Open Settings › API Keys & Models and re-enter the key for this provider.",
    ),
    "api_quota": (
        "Provider Balance Exhausted",
        "Top up the provider account, or switch to another engine in the model menu.",
    ),
    "api_rate_limit": (
        "Provider Is Busy",
        "Too many requests in a short time. Wait a moment, then try again.",
    ),
    "api_unavailable": (
        "Provider Temporarily Unavailable",
        "The AI service didn't respond correctly. Try again in a minute.",
    ),
    "api_timeout": (
        "Request Timed Out",
        "The AI service took too long to answer. Try again, or choose a faster model.",
    ),
    "network": (
        "No Connection to the AI Service",
        "Check your internet connection or proxy settings, then try again.",
    ),
    "api_not_configured": (
        "API Not Set Up",
        "Add an API key in Settings › API Keys & Models before marking.",
    ),
    "api_bad_response": (
        "Unexpected Response",
        "The AI returned an incomplete answer. Trying again usually fixes this.",
    ),
    "document_unreadable": (
        "Couldn't Read a Document",
        "Make sure the file isn't password-protected or damaged, then upload it again.",
    ),
    "invalid_input": (
        "Check Your Inputs",
        "One of the fields or files needs attention.",
    ),
    "out_of_memory": (
        "Not Enough Memory",
        "Close other apps or mark fewer pages at once, then try again.",
    ),
    "internal": (
        "Something Went Wrong",
        "Copy the details and check Settings › Engine Logs.",
    ),
}


class GradeForgeError(RuntimeError):
    """Domain error carrying a stable classification code, user hint, and retryability."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "internal",
        hint: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.retryable = retryable


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    title: str
    hint: str
    retryable: bool


def redact_secrets(text: Any) -> str:
    """Replace embedded API keys, bearer tokens, and URL credentials with [redacted]."""
    out = "" if text is None else (text if isinstance(text, str) else str(text))
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def format_exception_message(exc: BaseException) -> str:
    """Return a readable error summary preserving type context for compact exceptions."""
    msg = str(exc).strip()
    cls_name = type(exc).__name__
    if not msg:
        return cls_name
    if isinstance(exc, KeyError) or (len(msg) <= 24 and not any(c.isspace() for c in msg)):
        return f"{cls_name}: {msg}"
    return msg


def classify_exception(exc: BaseException) -> ErrorInfo:
    """Map an exception into a structured, user-actionable ErrorInfo descriptor."""
    if isinstance(exc, GradeForgeError):
        default_title, default_hint = _COPY.get(exc.code, _COPY["internal"])
        return ErrorInfo(
            code=exc.code,
            title=default_title,
            hint=exc.hint or default_hint,
            retryable=bool(exc.retryable),
        )
    if isinstance(exc, MemoryError):
        title, hint = _COPY["out_of_memory"]
        return ErrorInfo(code="out_of_memory", title=title, hint=hint, retryable=False)

    msg = format_exception_message(exc).lower()
    if any(tok in msg for tok in ("http 401", "http 403", "authentication rejected", "invalid api key", "incorrect api key", "invalid_api_key")):
        code, retryable = "api_auth", False
    elif any(tok in msg for tok in ("http 402", "insufficient balance", "insufficient_quota", "exceeded your current quota", "is suspended")):
        code, retryable = "api_quota", False
    elif any(tok in msg for tok in ("http 429", "rate limit", "too many requests")):
        code, retryable = "api_rate_limit", True
    elif isinstance(exc, (requests.exceptions.Timeout, TimeoutError)) or "timeout" in msg or "timed out" in msg:
        code, retryable = "api_timeout", True
    elif any(tok in msg for tok in ("http 500", "http 502", "http 503", "http 504", "temporarily unavailable", "upstream gateway")):
        code, retryable = "api_unavailable", True
    elif isinstance(exc, requests.exceptions.ConnectionError) or any(
        tok in msg for tok in ("api request failed", "connectionerror", "name or service not known", "nodename nor servname", "ssl", "proxyerror")
    ):
        code, retryable = "network", True
    elif any(tok in msg for tok in ("api key required", "no api key", "api key is missing", "not configured")):
        code, retryable = "api_not_configured", False
    elif any(tok in msg for tok in ("non-json", "response shape", "token limit", "empty content", "unclosed <think>")):
        code, retryable = "api_bad_response", True
    elif _UNREADABLE_DOC_RE.search(msg):
        code, retryable = "document_unreadable", False
    elif isinstance(exc, ValueError):
        code, retryable = "invalid_input", False
    else:
        code, retryable = "internal", False

    title, hint = _COPY[code]
    return ErrorInfo(code=code, title=title, hint=hint, retryable=retryable)


def new_error_id() -> str:
    """Return a short support reference identifier such as GF-A1B2C3."""
    return "GF-" + secrets.token_hex(3).upper()


def build_error_payload(exc: BaseException, *, error_id: Optional[str] = None) -> dict[str, Any]:
    """Build a sanitized, UI-ready error payload for API responses and job state."""
    info = classify_exception(exc)
    clean_msg = redact_secrets(format_exception_message(exc))
    if len(clean_msg) > 600:
        clean_msg = clean_msg[:600] + "…"
    return {
        "error": clean_msg,
        "errorCode": info.code,
        "errorTitle": info.title,
        "errorHint": info.hint,
        "retryable": info.retryable,
        "errorId": error_id or new_error_id(),
    }
