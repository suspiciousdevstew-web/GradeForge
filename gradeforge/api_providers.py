# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Provider wire-protocol adapters (`/v1/responses`, OpenAI-compatible `/v1/chat/completions`,
Official DeepSeek V4.1 Flash/Pro, Moonshot Kimi, Google Gemini/Gemma, and Anthropic Claude)
extracted from `api_config.py`.

All HTTP requests dynamically resolve `gradeforge.api_config._post_json` so test patches on
`gradeforge.api_config._post_json` intercept every wire call reliably.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from threading import BoundedSemaphore, Lock
from typing import Any, Optional
from urllib.parse import urlparse

import requests

from .api_catalog import DEFAULT_DEEPSEEK_MODEL_ID, is_deepseek_vision_model

_GEMINI_RATE_LOCK = Lock()
_LAST_GEMINI_CALL_TS = 0.0
_GEMINI_COOLDOWN_UNTIL: dict[str, float] = {}

_INLINE_CLOSED_THINK_RE = re.compile(
    r"<(?:think|reasoning|thought)\b[^>]*>.*?</(?:think|reasoning|thought)>",
    re.IGNORECASE | re.DOTALL,
)
_INLINE_OPEN_THINK_RE = re.compile(r"<(?:think|reasoning|thought)\b[^>]*>", re.IGNORECASE)

# Bound concurrent Moonshot Kimi requests so full-paper multi-worker runs never trigger TLS resets or 180s queue stalls
_MOONSHOT_SEMAPHORE = BoundedSemaphore(max(1, min(4, int(os.environ.get("GRADEFORGE_KIMI_CONCURRENCY", "2")))))


def _get_post_json_and_live_flag() -> tuple[Any, bool]:
    from . import api_config as _ac

    post_fn = _ac._post_json
    is_live = getattr(post_fn, "__module__", "") == _ac.__name__
    return post_fn, is_live


def _has_unclosed_think_tag(text: str) -> bool:
    raw = str(text or "")
    without_closed = _INLINE_CLOSED_THINK_RE.sub("", raw)
    return bool(_INLINE_OPEN_THINK_RE.search(without_closed))


def _strip_closed_think_tags(text: str) -> str:
    return _INLINE_CLOSED_THINK_RE.sub("", str(text or "")).strip()


def _resolve_v1_endpoint(base_url: str, suffix: str) -> str:
    clean = str(base_url or "").strip().rstrip("/")
    clean_suffix = suffix.lstrip("/")
    if clean.endswith(f"/{clean_suffix}"):
        return clean
    return f"{clean}/{clean_suffix}"


def _extract_responses_output_text(resp_data: dict[str, Any]) -> str:
    chunks: list[str] = []
    for item in resp_data.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") in {"output_text", "text"} and part.get("text"):
                    chunks.append(str(part["text"]))
    if chunks:
        return "\n".join(chunks)
    if isinstance(resp_data.get("output_text"), str):
        return resp_data["output_text"]
    if "choices" in resp_data:
        msg = (resp_data.get("choices") or [{}])[0].get("message") or {}
        return str(msg.get("content") or "")
    return ""


def _normalize_usage(raw_usage: Any) -> dict[str, int]:
    if not isinstance(raw_usage, dict):
        return {}
    in_tok = int(raw_usage.get("input_tokens", raw_usage.get("prompt_tokens", 0)) or 0)
    out_tok = int(raw_usage.get("output_tokens", raw_usage.get("completion_tokens", 0)) or 0)
    details = raw_usage.get("output_tokens_details") or raw_usage.get("completion_tokens_details") or {}
    reas_tok = int(raw_usage.get("reasoning_output_tokens", details.get("reasoning_tokens", 0)) or 0)
    tot_tok = int(raw_usage.get("total_tokens", in_tok + out_tok) or 0)
    return {
        "inputTokens": in_tok,
        "outputTokens": out_tok,
        "reasoningTokens": reas_tok,
        "totalTokens": tot_tok,
    }


def _short_json(data: Any, limit: int = 300) -> str:
    try:
        text = json.dumps(data, ensure_ascii=False, default=str)
    except Exception:
        text = str(data)
    if len(text) > limit:
        return text[:limit] + "…"
    return text


_CP1252_EXT_TO_BYTE: dict[str, int] = {
    "\u20ac": 0x80,  # €
    "\u201a": 0x82,  # ‚
    "\u0192": 0x83,  # ƒ
    "\u201e": 0x84,  # „
    "\u2026": 0x85,  # …
    "\u2020": 0x86,  # †
    "\u2021": 0x87,  # ‡
    "\u02c6": 0x88,  # ˆ
    "\u2030": 0x89,  # ‰
    "\u0160": 0x8A,  # Š
    "\u2039": 0x8B,  # ‹
    "\u0152": 0x8C,  # Œ
    "\u017d": 0x8E,  # Ž
    "\u2018": 0x91,  # ‘
    "\u2019": 0x92,  # ’
    "\u201c": 0x93,  # “
    "\u201d": 0x94,  # ”
    "\u2022": 0x95,  # •
    "\u2013": 0x96,  # –
    "\u2014": 0x97,  # —
    "\u02dc": 0x98,  # ˜
    "\u2122": 0x99,  # ™
    "\u0161": 0x9A,  # š
    "\u203a": 0x9B,  # ›
    "\u0153": 0x9C,  # œ
    "\u017e": 0x9E,  # ž
    "\u0178": 0x9F,  # Ÿ
}


def _char_to_byte(ch: str) -> Optional[int]:
    code = ord(ch)
    if code <= 0xFF:
        return code
    return _CP1252_EXT_TO_BYTE.get(ch)


def repair_utf8_mojibake(text: str) -> str:
    """Surgically repair UTF-8 byte sequences misdecoded as ISO-8859-1 / Windows-1252 (e.g. â\x88\x92Ï\x80/2 → −π/2)."""
    if not text or text.isascii():
        return text
    out: list[str] = []
    n = len(text)
    i = 0
    changed = False
    while i < n:
        b0 = _char_to_byte(text[i])
        seq_len = 0
        if b0 is not None:
            if 0xC2 <= b0 <= 0xDF:
                seq_len = 2
            elif 0xE0 <= b0 <= 0xEF:
                seq_len = 3
            elif 0xF0 <= b0 <= 0xF4:
                seq_len = 4
        if seq_len and i + seq_len <= n:
            raw_bytes: list[int] = [b0]  # type: ignore[list-item]
            ok = True
            for j in range(1, seq_len):
                bj = _char_to_byte(text[i + j])
                if bj is None or not (0x80 <= bj <= 0xBF):
                    ok = False
                    break
                raw_bytes.append(bj)
            if ok:
                try:
                    decoded = bytes(raw_bytes).decode("utf-8")
                except UnicodeDecodeError:
                    decoded = ""
                if len(decoded) == 1 and ord(decoded) >= 0x20:
                    out.append(decoded)
                    i += seq_len
                    changed = True
                    continue
        out.append(text[i])
        i += 1
    return "".join(out) if changed else text


def _ensure_utf8_response(response: Any) -> None:
    if hasattr(response, "encoding"):
        enc = str(getattr(response, "encoding", None) or "").strip().lower()
        if not enc or enc in {"iso-8859-1", "latin-1", "latin1", "cp1252", "windows-1252", "ascii"}:
            try:
                response.encoding = "utf-8"
            except Exception:
                pass


def _decode_api_response(response: requests.Response, *, source: str = "", url: str = "") -> dict[str, Any]:
    _ensure_utf8_response(response)
    if response.status_code >= 400:
        detail = ""
        try:
            err_json = response.json()
            if isinstance(err_json, dict):
                err_obj = err_json.get("error")
                if isinstance(err_obj, dict):
                    detail = str(err_obj.get("message") or err_obj)
                else:
                    detail = str(err_obj or err_json)
        except Exception:
            detail = response.text[:300]
        clean_detail = detail.strip() or "request failed"
        host = (urlparse(url).netloc or url or "API gateway") if url else "API gateway"
        src_hint = f" (key from {source})" if source else ""
        if response.status_code in {401, 403}:
            raise RuntimeError(f"API returned HTTP {response.status_code}: authentication rejected{src_hint} — {clean_detail}")
        if response.status_code == 402:
            raise RuntimeError(
                f"API returned HTTP 402: {clean_detail} — API key authenticated on {host}, but account balance is insufficient."
            )
        if response.status_code == 429:
            raise RuntimeError(f"API returned HTTP 429: {clean_detail} — rate limit reached on {host}.")
        if response.status_code in {502, 503, 504}:
            creds_note = f"credentials from {source} were accepted, but " if source else ""
            raise RuntimeError(
                f"API returned HTTP {response.status_code}: {clean_detail} — {creds_note}upstream gateway ({host}) is temporarily unavailable."
            )
        raise RuntimeError(f"API returned HTTP {response.status_code}: {clean_detail}")
    try:
        raw_content = getattr(response, "content", None)
        if isinstance(raw_content, (bytes, bytearray)) and raw_content:
            data = json.loads(raw_content.decode("utf-8"))
        else:
            data = response.json()
    except ValueError as exc:
        raise RuntimeError("API returned non-JSON response.") from exc
    if not isinstance(data, dict):
        raise RuntimeError("API response was not a JSON object.")
    return data


def _call_responses_api(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    reasoning_effort: str,
    disable_response_storage: bool,
    max_tokens: int,
    timeout: int,
    images: Optional[list[bytes]] = None,
    provider: str = "vsapi",
    source: str = "",
    max_attempts: int = 3,
) -> tuple[str, dict[str, Any]]:
    """Call OpenAI / Codex VS API /v1/responses endpoint with Codex CLI wire format & SSE/JSON support."""
    post_fn, _ = _get_post_json_and_live_flag()
    endpoint = _resolve_v1_endpoint(base_url, "responses")
    user_content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
    for img_bytes in images or []:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        mime = "image/jpeg" if img_bytes[:3] == b"\xff\xd8\xff" else "image/png"
        user_content.append({"type": "input_image", "image_url": f"data:{mime};base64,{b64}"})

    input_items: list[dict[str, Any]] = []
    if system_prompt.strip():
        input_items.append(
            {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": system_prompt}],
            }
        )
    input_items.append({"type": "message", "role": "user", "content": user_content})

    body: dict[str, Any] = {
        "model": model,
        "input": input_items,
        "reasoning": {"effort": reasoning_effort},
        "store": not disable_response_storage,
        "stream": True,
    }
    if provider != "vsapi" and max_tokens > 0:
        effort_multiplier = {"low": 1, "medium": 2, "high": 3, "xhigh": 5, "max": 6, "ultra": 8}.get(reasoning_effort, 4)
        body["max_output_tokens"] = max(max_tokens * effort_multiplier, 4096)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    if provider == "vsapi":
        headers["User-Agent"] = "codex_exec/0.171.0 (Mac OS; arm64)"
        headers["Originator"] = "codex_exec"

    response = post_fn(
        endpoint,
        headers=headers,
        payload=body,
        timeout=timeout,
        stream=True,
        max_attempts=max_attempts,
    )
    if response.status_code == 400:
        err_low = (response.text or "").lower()
        retried_strip = False
        for field in ("max_output_tokens", "store", "reasoning"):
            if field in err_low and field in body:
                body.pop(field, None)
                retried_strip = True
        if retried_strip:
            response.close()
            response = post_fn(
                endpoint,
                headers=headers,
                payload=body,
                timeout=timeout,
                stream=True,
                max_attempts=1,
            )

    if response.status_code >= 400:
        _decode_api_response(response, source=source, url=endpoint)

    _ensure_utf8_response(response)
    ctype = (response.headers.get("Content-Type") or "").lower()
    if "text/event-stream" in ctype:
        delta_chunks: list[str] = []
        done_chunks: list[str] = []
        completed_obj: Optional[dict[str, Any]] = None
        for raw_line in response.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            if isinstance(raw_line, (bytes, bytearray)):
                line_text = raw_line.decode("utf-8", errors="replace")
            else:
                line_text = repair_utf8_mojibake(str(raw_line))
            line = line_text.strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                evt = json.loads(data_str)
            except ValueError:
                continue
            etype = evt.get("type", "")
            if etype == "response.output_text.delta" and evt.get("delta"):
                delta_chunks.append(str(evt["delta"]))
            elif etype == "response.output_text.done" and evt.get("text"):
                done_chunks.append(str(evt["text"]))
            elif etype == "response.content_part.done":
                part = evt.get("part") or {}
                if isinstance(part, dict) and part.get("type") in {"output_text", "text"} and part.get("text"):
                    done_chunks.append(str(part["text"]))
            elif etype in {"response.completed", "response.done"} and isinstance(evt.get("response"), dict):
                completed_obj = evt["response"]
            elif etype in ("error", "response.failed"):
                err_detail = evt.get("error") or evt.get("response", {}).get("error") or evt
                raise RuntimeError(f"Responses API stream failed: {err_detail}")

        text = ""
        usage: dict[str, Any] = {}
        if completed_obj:
            text = _extract_responses_output_text(completed_obj)
            usage = _normalize_usage(completed_obj.get("usage"))
        if not text and delta_chunks:
            text = "".join(delta_chunks)
        if not text and done_chunks:
            text = "\n".join(done_chunks)
        return repair_utf8_mojibake(text).strip(), usage

    data = _decode_api_response(response, source=source, url=endpoint)
    return repair_utf8_mojibake(_extract_responses_output_text(data)).strip(), _normalize_usage(data.get("usage"))


def _call_openai_compatible(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    expect_json: bool,
    images: Optional[list[bytes]] = None,
) -> tuple[str, dict[str, int]]:
    post_fn, _ = _get_post_json_and_live_flag()
    endpoint = _resolve_v1_endpoint(base_url, "chat/completions")
    if images:
        user_content: Any = [{"type": "text", "text": prompt}]
        for img_bytes in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            mime = "image/jpeg" if img_bytes[:3] == b"\xff\xd8\xff" else "image/png"
            user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    else:
        user_content = prompt

    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if expect_json and not images:
        body["response_format"] = {"type": "json_object"}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    response = post_fn(endpoint, headers=headers, payload=body, timeout=timeout)
    if response.status_code == 400 and expect_json and "response_format" in response.text.lower():
        body.pop("response_format", None)
        response = post_fn(endpoint, headers=headers, payload=body, timeout=timeout)

    _ensure_utf8_response(response)
    data = _decode_api_response(response, url=endpoint)
    try:
        choice_0 = data["choices"][0]
        msg_obj = choice_0["message"]
        content = msg_obj.get("content")
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected OpenAI-compatible response shape: {_short_json(data)}") from exc
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    raw_str = repair_utf8_mojibake(str(content or "")).strip()
    if _has_unclosed_think_tag(raw_str):
        raw_str = ""
    else:
        raw_str = _strip_closed_think_tags(raw_str)
    return raw_str, _normalize_usage(data.get("usage"))


def _call_deepseek(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    expect_json: bool,
    reasoning_effort: str = "high",
    images: Optional[list[bytes]] = None,
    allow_model_cascade: bool = True,
) -> tuple[str, dict[str, int], str]:
    """Call Official DeepSeek API (/v1/chat/completions) supporting DeepSeek-V4.1-Flash multimodal vision & reasoning."""
    post_fn, _ = _get_post_json_and_live_flag()
    raw_model = model.strip() or DEFAULT_DEEPSEEK_MODEL_ID
    clean_model = {
        "deepseek-v4.1-flash": "deepseek-flash",
        "deepseek-v4-flash": "deepseek-flash",
    }.get(raw_model.lower(), raw_model)

    alias_map = {
        "deepseek-reasoner": "deepseek-v4-pro",
        "deepseek-chat": "deepseek-flash",
    }
    candidates = [clean_model]
    if clean_model in alias_map:
        candidates.append(alias_map[clean_model])
    if allow_model_cascade and not (images and is_deepseek_vision_model(clean_model)):
        fallback_order = (
            ("deepseek-v4-pro", "deepseek-flash")
            if clean_model in {"deepseek-v4-pro", "deepseek-reasoner"}
            else ("deepseek-flash", "deepseek-v4-pro")
        )
        for alt in fallback_order:
            if alt not in candidates:
                candidates.append(alt)

    ds_timeout = min(max(30, int(timeout)), 135 if (expect_json or images) else 90)
    capped_tokens = min(
        max(int(max_tokens) + 6144, 12288 if expect_json else 4096),
        16384,
    )
    ds_effort_map = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "max", "ultra": "max"}
    mapped_effort = ds_effort_map.get(str(reasoning_effort or "high").strip().lower(), "high")

    endpoint = _resolve_v1_endpoint(base_url or "https://api.deepseek.com/v1", "chat/completions")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_error: Optional[Exception] = None

    for idx, cand_model in enumerate(candidates):
        cand_imgs = images if (images and is_deepseek_vision_model(cand_model)) else None
        if cand_imgs:
            user_content: Any = [{"type": "text", "text": prompt}]
            for img_bytes in cand_imgs:
                b64 = base64.b64encode(img_bytes).decode("ascii")
                mime = "image/jpeg" if img_bytes[:3] == b"\xff\xd8\xff" else "image/png"
                user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        else:
            user_content = prompt

        body: dict[str, Any] = {
            "model": cand_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "max_tokens": capped_tokens,
        }
        if cand_model in {"deepseek-flash", "deepseek-v4-pro"}:
            body["reasoning_effort"] = mapped_effort
        if expect_json and not cand_imgs:
            body["response_format"] = {"type": "json_object"}

        try:
            response = post_fn(
                endpoint,
                headers=headers,
                payload=body,
                timeout=ds_timeout,
                max_attempts=1 if len(candidates) > 1 else 2,
            )
            if response.status_code in {400, 422} and cand_imgs:
                err_txt_low = (response.text or "").lower()
                if any(tok in err_txt_low for tok in ("image", "multimodal", "content", "vision", "array")):
                    response.close()
                    body["messages"][1]["content"] = prompt
                    user_content = prompt
                    cand_imgs = None
                    if expect_json:
                        body["response_format"] = {"type": "json_object"}
                    response = post_fn(endpoint, headers=headers, payload=body, timeout=ds_timeout, max_attempts=1)
            if response.status_code == 400 and "reasoning_effort" in (response.text or "").lower() and "reasoning_effort" in body:
                response.close()
                body.pop("reasoning_effort", None)
                response = post_fn(endpoint, headers=headers, payload=body, timeout=ds_timeout, max_attempts=1)
            if response.status_code == 400 and "max_tokens" in (response.text or "").lower() and body["max_tokens"] > 8192:
                response.close()
                body["max_tokens"] = 8192
                response = post_fn(endpoint, headers=headers, payload=body, timeout=ds_timeout, max_attempts=1)
            if response.status_code == 400 and expect_json and "response_format" in (response.text or "").lower():
                response.close()
                body.pop("response_format", None)
                response = post_fn(endpoint, headers=headers, payload=body, timeout=ds_timeout, max_attempts=1)

            if response.status_code in {404, 429, 500, 502, 503, 504} and idx + 1 < len(candidates):
                try:
                    _decode_api_response(response, source="deepseek", url=endpoint)
                except RuntimeError as exc:
                    last_error = exc
                finally:
                    response.close()
                continue

            data = _decode_api_response(response, source="deepseek", url=endpoint)
        except RuntimeError as exc:
            last_error = exc
            if idx + 1 < len(candidates) and any(
                code in str(exc) for code in ("HTTP 404", "HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "API request failed")
            ):
                continue
            raise

        try:
            choice_0 = data["choices"][0]
            msg_obj = choice_0["message"]
            content_val = msg_obj.get("content")
            if isinstance(content_val, list):
                raw_content = "".join(str(p.get("text") or "") for p in content_val if isinstance(p, dict)).strip()
            else:
                raw_content = str(content_val or "").strip()
            finish_reason = str(choice_0.get("finish_reason") or "").strip().lower()
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Unexpected DeepSeek response shape: {_short_json(data)}") from exc

        usage_out = _normalize_usage(data.get("usage"))
        needs_budget_retry = (
            not raw_content
            or _has_unclosed_think_tag(raw_content)
            or finish_reason == "length"
        )
        if needs_budget_retry:
            concise_hint = (
                "IMPORTANT: Keep internal reasoning concise (<250 words) and output the complete valid JSON object immediately."
                if expect_json
                else "IMPORTANT: Keep internal thinking minimal (<200 words) and emit the complete final answer without <think> scratchpad text."
            )
            retry_user: Any = (
                [{"type": "text", "text": f"{concise_hint}\n\n{prompt}"}, *user_content[1:]]
                if isinstance(user_content, list)
                else f"{concise_hint}\n\n{prompt}"
            )
            retry_body = {
                **body,
                "max_tokens": 16384,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": retry_user},
                ],
            }
            if "reasoning_effort" in retry_body:
                retry_body["reasoning_effort"] = "low"
            retry_resp = post_fn(endpoint, headers=headers, payload=retry_body, timeout=ds_timeout, max_attempts=1)
            if retry_resp.status_code == 400 and "reasoning_effort" in (retry_resp.text or "").lower():
                retry_resp.close()
                retry_body.pop("reasoning_effort", None)
                retry_resp = post_fn(endpoint, headers=headers, payload=retry_body, timeout=ds_timeout, max_attempts=1)
            if retry_resp.status_code == 400 and "max_tokens" in (retry_resp.text or "").lower():
                retry_resp.close()
                retry_body["max_tokens"] = 8192
                retry_resp = post_fn(endpoint, headers=headers, payload=retry_body, timeout=ds_timeout, max_attempts=1)
            if retry_resp.status_code == 400 and "response_format" in (retry_resp.text or "").lower():
                retry_resp.close()
                retry_body.pop("response_format", None)
                retry_resp = post_fn(endpoint, headers=headers, payload=retry_body, timeout=ds_timeout, max_attempts=1)
            retry_data = _decode_api_response(retry_resp, source="deepseek", url=endpoint)
            u2 = _normalize_usage(retry_data.get("usage"))
            usage_out = {
                k: int(usage_out.get(k, 0) or 0) + int(u2.get(k, 0) or 0)
                for k in ("inputTokens", "outputTokens", "reasoningTokens", "totalTokens")
            }
            retry_choice = (retry_data.get("choices") or [{}])[0]
            retry_msg = retry_choice.get("message") or {}
            retry_finish = str(retry_choice.get("finish_reason") or "").strip().lower()
            rc_val = retry_msg.get("content")
            raw_content = (
                "".join(str(p.get("text") or "") for p in rc_val if isinstance(p, dict)).strip()
                if isinstance(rc_val, list)
                else str(rc_val or "").strip()
            )
            if not raw_content or _has_unclosed_think_tag(raw_content) or (retry_finish == "length" and not expect_json):
                if idx + 1 < len(candidates):
                    last_error = RuntimeError(
                        f"DeepSeek {cand_model} hit token limit or unclosed <think> stream (finish_reason={retry_finish or finish_reason})."
                    )
                    continue
                raw_content = "" if _has_unclosed_think_tag(raw_content) else raw_content

        raw_content = repair_utf8_mojibake(_strip_closed_think_tags(raw_content))
        return raw_content, usage_out, cand_model

    if last_error is not None:
        raise last_error
    raise RuntimeError("DeepSeek request failed across all candidate models.")


def _kimi_post_with_concurrency_guard(
    endpoint: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int,
    max_attempts: int = 3,
) -> requests.Response:
    post_fn, _ = _get_post_json_and_live_flag()
    with _MOONSHOT_SEMAPHORE:
        return post_fn(
            endpoint,
            headers=headers,
            payload=payload,
            timeout=timeout,
            max_attempts=max_attempts,
        )


def _call_kimi(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    expect_json: bool,
    reasoning_effort: str = "high",
    images: Optional[list[bytes]] = None,
    allow_model_cascade: bool = True,
) -> tuple[str, dict[str, int], str, str]:
    """Call Moonshot Kimi /v1/chat/completions (K3.1 Pro, K3, K2.7 Code, K2.6) with bounded concurrency, SSL retry & temperature=1 compliance."""
    clean_model = model.strip() or "kimi-k3.1-pro"
    candidates = [clean_model]
    if allow_model_cascade:
        for alt in ("kimi-k3", "kimi-k3.1-pro-highspeed", "kimi-k3.1-pro", "kimi-k2.7-code"):
            if alt not in candidates:
                candidates.append(alt)

    clean_base = (base_url or "https://api.moonshot.cn/v1").strip().rstrip("/")
    base_candidates = [clean_base]
    if "api.moonshot.cn" in clean_base:
        base_candidates.append(clean_base.replace("api.moonshot.cn", "api.moonshot.ai"))
    elif "api.moonshot.ai" in clean_base:
        base_candidates.append(clean_base.replace("api.moonshot.ai", "api.moonshot.cn"))

    if images:
        user_content: Any = [{"type": "text", "text": prompt}]
        for img_bytes in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            mime = "image/jpeg" if img_bytes[:3] == b"\xff\xd8\xff" else "image/png"
            user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    else:
        user_content = prompt

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    capped_tokens = min(
        max(int(max_tokens) + 4096, 8192 if expect_json else 4096),
        24576,
    )
    kimi_timeout = min(max(35, int(timeout)), 135 if (expect_json or images) else 85)
    kimi_effort_map = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "max", "ultra": "max"}
    mapped_effort = kimi_effort_map.get(reasoning_effort, "high")

    active_base = base_candidates[0]
    last_error: Optional[Exception] = None

    for idx, cand_model in enumerate(candidates):
        eff_temp = 1.0 if cand_model.startswith(("kimi-k3", "kimi-k2")) else float(temperature)
        body: dict[str, Any] = {
            "model": cand_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": eff_temp,
            "max_tokens": capped_tokens,
        }
        if cand_model.startswith("kimi-k3"):
            body["reasoning_effort"] = mapped_effort
        if expect_json and not images:
            body["response_format"] = {"type": "json_object"}

        endpoint = active_base if active_base.endswith("/chat/completions") else f"{active_base}/chat/completions"
        try:
            try:
                response = _kimi_post_with_concurrency_guard(
                    endpoint,
                    headers=headers,
                    payload=body,
                    timeout=kimi_timeout,
                    max_attempts=3 if idx == 0 else 2,
                )
            except RuntimeError as net_exc:
                if len(base_candidates) > 1 and "API request failed" in str(net_exc):
                    alt_base = base_candidates[1] if active_base == base_candidates[0] else base_candidates[0]
                    alt_ep = alt_base if alt_base.endswith("/chat/completions") else f"{alt_base}/chat/completions"
                    response = _kimi_post_with_concurrency_guard(
                        alt_ep,
                        headers=headers,
                        payload=body,
                        timeout=kimi_timeout,
                        max_attempts=2,
                    )
                    if response.status_code != 401:
                        active_base = alt_base
                        endpoint = alt_ep
                else:
                    raise

            if response.status_code == 401 and len(base_candidates) > 1 and active_base == base_candidates[0]:
                response.close()
                alt_base = base_candidates[1]
                alt_endpoint = alt_base if alt_base.endswith("/chat/completions") else f"{alt_base}/chat/completions"
                alt_resp = _kimi_post_with_concurrency_guard(alt_endpoint, headers=headers, payload=body, timeout=kimi_timeout, max_attempts=2)
                if alt_resp.status_code != 401:
                    active_base = alt_base
                    endpoint = alt_endpoint
                    response = alt_resp
                else:
                    response = alt_resp

            if response.status_code == 400:
                err_low = (response.text or "").lower()
                retried_400 = False
                if "temperature" in err_low and body.get("temperature") != 1.0:
                    body["temperature"] = 1.0
                    retried_400 = True
                if "reasoning_effort" in err_low and "reasoning_effort" in body:
                    body.pop("reasoning_effort", None)
                    retried_400 = True
                if "response_format" in err_low and "response_format" in body:
                    body.pop("response_format", None)
                    retried_400 = True
                if "max_tokens" in err_low and body["max_tokens"] > 8192:
                    body["max_tokens"] = 8192
                    retried_400 = True
                if retried_400:
                    response.close()
                    response = _kimi_post_with_concurrency_guard(endpoint, headers=headers, payload=body, timeout=kimi_timeout, max_attempts=2)

            if response.status_code in {404, 429, 500, 502, 503, 504} and idx + 1 < len(candidates):
                try:
                    _decode_api_response(response, source="kimi", url=endpoint)
                except RuntimeError as exc:
                    last_error = exc
                    if "insufficient balance" in str(exc).lower() or "is suspended" in str(exc).lower():
                        response.close()
                        raise
                finally:
                    response.close()
                continue

            data = _decode_api_response(response, source="kimi", url=endpoint)
        except RuntimeError as exc:
            last_error = exc
            if "insufficient balance" in str(exc).lower() or "is suspended" in str(exc).lower():
                raise
            if idx + 1 < len(candidates) and any(
                code in str(exc) for code in ("HTTP 404", "HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "API request failed")
            ):
                continue
            raise

        try:
            choice_0 = data["choices"][0]
            msg_obj = choice_0["message"]
            content_val = msg_obj.get("content")
            if isinstance(content_val, list):
                raw_content = "".join(str(part.get("text") or "") for part in content_val if isinstance(part, dict)).strip()
            else:
                raw_content = str(content_val or "").strip()
            finish_reason = str(choice_0.get("finish_reason") or "").strip().lower()
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Unexpected Kimi response shape: {_short_json(data)}") from exc

        usage_out = _normalize_usage(data.get("usage"))
        if not raw_content or _has_unclosed_think_tag(raw_content) or finish_reason == "length":
            concise_hint = (
                "IMPORTANT: Keep internal reasoning concise (<250 words) and output the complete valid JSON object immediately."
                if expect_json
                else "IMPORTANT: Keep internal thinking concise (<200 words) and output the complete final answer immediately."
            )
            if isinstance(user_content, list):
                retry_user: Any = [{"type": "text", "text": f"{concise_hint}\n\n{prompt}"}, *user_content[1:]]
            else:
                retry_user = f"{concise_hint}\n\n{prompt}"
            retry_body = {
                **body,
                "max_tokens": 24576,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": retry_user},
                ],
            }
            if "reasoning_effort" in retry_body:
                retry_body["reasoning_effort"] = "low"
            retry_resp = _kimi_post_with_concurrency_guard(endpoint, headers=headers, payload=retry_body, timeout=kimi_timeout, max_attempts=2)
            if retry_resp.status_code == 400 and "max_tokens" in (retry_resp.text or "").lower():
                retry_resp.close()
                retry_body["max_tokens"] = 12288
                retry_resp = _kimi_post_with_concurrency_guard(endpoint, headers=headers, payload=retry_body, timeout=kimi_timeout, max_attempts=2)
            retry_data = _decode_api_response(retry_resp, source="kimi", url=endpoint)
            u2 = _normalize_usage(retry_data.get("usage"))
            usage_out = {
                k: int(usage_out.get(k, 0) or 0) + int(u2.get(k, 0) or 0)
                for k in ("inputTokens", "outputTokens", "reasoningTokens", "totalTokens")
            }
            retry_choice = (retry_data.get("choices") or [{}])[0]
            retry_msg = retry_choice.get("message") or {}
            rc_val = retry_msg.get("content")
            raw_content = (
                "".join(str(p.get("text") or "") for p in rc_val if isinstance(p, dict)).strip()
                if isinstance(rc_val, list)
                else str(rc_val or "").strip()
            )
            if not raw_content or _has_unclosed_think_tag(raw_content):
                if idx + 1 < len(candidates):
                    last_error = RuntimeError(f"Kimi {cand_model} returned empty content after thinking budget retry.")
                    continue
                raw_content = "" if _has_unclosed_think_tag(raw_content) else raw_content

        raw_content = repair_utf8_mojibake(_strip_closed_think_tags(raw_content))
        return raw_content, usage_out, cand_model, active_base

    if last_error is not None:
        raise last_error
    raise RuntimeError("Kimi request failed across all candidate models.")


def _pace_gemini_request(min_interval: float = 1.15) -> None:
    """Pace free-tier Gemini calls to avoid burst 429 RPM errors when calling live APIs."""
    global _LAST_GEMINI_CALL_TS
    _, is_live_http = _get_post_json_and_live_flag()
    if not is_live_http:
        return
    with _GEMINI_RATE_LOCK:
        now = time.monotonic()
        wait = (_LAST_GEMINI_CALL_TS + min_interval) - now
        if wait > 0:
            time.sleep(wait)
        _LAST_GEMINI_CALL_TS = time.monotonic()


def _call_gemini(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    expect_json: bool,
    reasoning_effort: str = "medium",
    images: Optional[list[bytes]] = None,
    allow_model_cascade: bool = True,
) -> tuple[str, dict[str, int], str]:
    post_fn, is_live_http = _get_post_json_and_live_flag()
    clean_model = model.removeprefix("models/")
    candidates = [clean_model]
    if allow_model_cascade:
        for alt in (
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
            "gemma-4-26b-a4b-it",
            "gemini-3.5-flash-lite",
            "gemini-4-hydrogen",
            "gemma-4-31b-it",
            "gemini-3.1-flash-lite",
        ):
            if alt != clean_model and alt not in candidates:
                candidates.append(alt)
        if is_live_http and len(candidates) > 1:
            now_mono = time.monotonic()
            with _GEMINI_RATE_LOCK:
                ready = [m for m in candidates if _GEMINI_COOLDOWN_UNTIL.get(m, 0.0) <= now_mono]
                cooling = [m for m in candidates if _GEMINI_COOLDOWN_UNTIL.get(m, 0.0) > now_mono]
            if ready:
                candidates = ready + cooling

    user_parts: list[dict[str, Any]] = [{"text": prompt}]
    for img_bytes in images or []:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        mime = "image/jpeg" if img_bytes[:3] == b"\xff\xd8\xff" else "image/png"
        user_parts.append({"inlineData": {"mimeType": mime, "data": b64}})

    last_error: Optional[Exception] = None
    base_timeout = max(10, int(timeout))

    for idx, cand_model in enumerate(candidates):
        has_more_fallbacks = idx + 1 < len(candidates)
        if max_tokens <= 256 and has_more_fallbacks:
            per_model_timeout = min(base_timeout, 9)
        elif has_more_fallbacks:
            per_model_timeout = min(base_timeout, 36 if images else 18)
        else:
            per_model_timeout = min(base_timeout, 60 if images else 40)
        endpoint = f"{base_url}/models/{cand_model}:generateContent"
        is_gemma = cand_model.startswith("gemma-")
        is_lite = "-lite" in cand_model
        if is_gemma:
            cand_thinking_budget = 0
        elif is_lite:
            cand_thinking_budget = {"low": 0, "medium": 256, "high": 512, "xhigh": 768, "max": 768, "ultra": 1024}.get(
                reasoning_effort, 256
            )
        else:
            cand_thinking_budget = {"low": 0, "medium": 1024, "high": 2048, "xhigh": 3072, "max": 4096, "ultra": 4096}.get(
                reasoning_effort, 1024
            )
        min_out_floor = 2048 if (is_lite or is_gemma) else 4096
        generation_config: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max(max_tokens + max(cand_thinking_budget, 0) + (512 if is_lite else 1024), min_out_floor),
        }
        if cand_thinking_budget > 0 and not is_gemma:
            generation_config["thinkingConfig"] = {"thinkingBudget": cand_thinking_budget}
        if expect_json and not is_gemma:
            generation_config["responseMimeType"] = "application/json"

        if is_gemma and system_prompt.strip():
            merged_parts: list[dict[str, Any]] = [
                {"text": f"{system_prompt.strip()}\n\n{prompt}"},
                *user_parts[1:],
            ]
            body: dict[str, Any] = {
                "contents": [{"role": "user", "parts": merged_parts}],
                "generationConfig": generation_config,
            }
        else:
            body = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": user_parts}],
                "generationConfig": generation_config,
            }

        _pace_gemini_request()
        model_attempts = 2 if (len(candidates) == 1 and idx == 0 and is_live_http) else 1
        req_headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        try:
            response = post_fn(
                endpoint,
                headers=req_headers,
                payload=body,
                timeout=per_model_timeout,
                max_attempts=model_attempts,
            )
            if response.status_code == 400 and "thinkingConfig" in generation_config:
                response.close()
                generation_config.pop("thinkingConfig", None)
                response = post_fn(
                    endpoint,
                    headers=req_headers,
                    payload=body,
                    timeout=per_model_timeout,
                    max_attempts=1,
                )
            if response.status_code == 400 and (
                "responseMimeType" in generation_config or "systemInstruction" in body
            ):
                response.close()
                generation_config.pop("responseMimeType", None)
                if "systemInstruction" in body:
                    body.pop("systemInstruction", None)
                    body["contents"] = [
                        {
                            "role": "user",
                            "parts": [{"text": f"{system_prompt.strip()}\n\n{prompt}"}, *user_parts[1:]],
                        }
                    ]
                response = post_fn(
                    endpoint,
                    headers=req_headers,
                    payload=body,
                    timeout=per_model_timeout,
                    max_attempts=1,
                )

            if response.status_code in {400, 404, 408, 429, 500, 502, 503, 504} and idx + 1 < len(candidates):
                if is_live_http and response.status_code in {404, 408, 429, 502, 503, 504}:
                    cooldown_s = 180.0 if response.status_code == 404 else 45.0
                    with _GEMINI_RATE_LOCK:
                        _GEMINI_COOLDOWN_UNTIL[cand_model] = time.monotonic() + cooldown_s
                try:
                    _decode_api_response(response, source="gemini", url=endpoint)
                except RuntimeError as exc:
                    last_error = exc
                finally:
                    response.close()
                continue

            data = _decode_api_response(response, source="gemini", url=endpoint)
            if is_live_http:
                with _GEMINI_RATE_LOCK:
                    _GEMINI_COOLDOWN_UNTIL.pop(cand_model, None)
        except RuntimeError as exc:
            last_error = exc
            if is_live_http and any(
                code in str(exc) for code in ("HTTP 404", "HTTP 408", "HTTP 429", "HTTP 502", "HTTP 503", "HTTP 504", "API request failed")
            ):
                cooldown_s = 180.0 if "HTTP 404" in str(exc) else 45.0
                with _GEMINI_RATE_LOCK:
                    _GEMINI_COOLDOWN_UNTIL[cand_model] = time.monotonic() + cooldown_s
            if idx + 1 < len(candidates) and any(
                code in str(exc)
                for code in (
                    "HTTP 400",
                    "HTTP 404",
                    "HTTP 408",
                    "HTTP 429",
                    "HTTP 500",
                    "HTTP 502",
                    "HTTP 503",
                    "HTTP 504",
                    "API request failed",
                )
            ):
                continue
            raise

        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(
                str(part.get("text") or "")
                for part in parts
                if isinstance(part, dict) and not part.get("thought")
            )
            text = "" if _has_unclosed_think_tag(text) else _strip_closed_think_tags(text)
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Unexpected Gemini response shape: {_short_json(data)}") from exc

        um = data.get("usageMetadata") or {}
        in_tok = int(um.get("promptTokenCount", 0) or 0)
        out_tok = int(um.get("candidatesTokenCount", 0) or 0)
        reas_tok = int(um.get("thoughtsTokenCount", 0) or 0)
        tot_tok = int(um.get("totalTokenCount", in_tok + out_tok + reas_tok) or 0)
        usage = {
            "inputTokens": in_tok,
            "outputTokens": out_tok,
            "reasoningTokens": reas_tok,
            "totalTokens": tot_tok,
        }
        return text.strip(), usage, cand_model

    if last_error is not None:
        raise last_error
    raise RuntimeError("Gemini request failed across all fallback models.")


def _call_anthropic(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    images: Optional[list[bytes]] = None,
) -> tuple[str, dict[str, int]]:
    post_fn, _ = _get_post_json_and_live_flag()
    endpoint = _resolve_v1_endpoint(base_url, "messages")
    content: Any
    if images:
        content = []
        for img_bytes in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            mime = "image/jpeg" if img_bytes[:3] == b"\xff\xd8\xff" else "image/png"
            content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}})
        content.append({"type": "text", "text": prompt})
    else:
        content = prompt

    body = {
        "model": model,
        "system": system_prompt,
        "messages": [{"role": "user", "content": content}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    response = post_fn(
        endpoint,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        payload=body,
        timeout=timeout,
    )
    data = _decode_api_response(response, url=endpoint)
    try:
        blocks = data["content"]
        text = "".join(str(block.get("text") or "") for block in blocks if isinstance(block, dict))
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected Anthropic response shape: {_short_json(data)}") from exc
    return text.strip(), _normalize_usage(data.get("usage"))
