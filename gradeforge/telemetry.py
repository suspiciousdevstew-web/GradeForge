# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .db import connect_db, get_db_lock, resolve_db_path, utc_now_iso


# Per-1M-token USD pricing table: (input_per_1m_usd, output_per_1m_usd)
MODEL_PRICING_PER_1M_USD: dict[str, tuple[float, float]] = {
    # Moonshot Kimi
    "kimi-k2.6": (0.95, 4.00),
    "kimi-k2.5": (0.60, 3.00),
    "kimi-k2": (0.60, 2.50),
    "kimi-k3": (3.00, 15.00),
    "kimi-k3.1-pro": (2.00, 10.00),
    "moonshot-v1-8k": (0.20, 2.00),
    "moonshot-v1-32k": (0.50, 2.50),
    "moonshot-v1-128k": (1.00, 5.00),
    # OpenAI / Codex
    "gpt-6.1-sol": (2.00, 8.00),
    "gpt-6.1-terra": (2.50, 10.00),
    "gpt-5.6-terra": (2.50, 10.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "o3-mini": (1.10, 4.40),
    # Google Gemini
    "gemini-3.8-flash": (0.15, 0.60),
    "gemini-3.8-pro": (1.25, 5.00),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 5.00),
    # DeepSeek (Official API: V4.1 Flash & V4 Pro)
    "deepseek-flash": (0.30, 1.20),
    "deepseek-v4.1-flash": (0.30, 1.20),
    "deepseek-v4-pro": (1.32, 3.96),
    "deepseek-reasoner": (0.55, 2.19),
    "deepseek-chat": (0.27, 1.10),
    # Anthropic Claude
    "claude-sonnet-4-20250514": (3.00, 15.00),
    "claude-3-7-sonnet-20250219": (3.00, 15.00),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
}

PROVIDER_DEFAULT_PRICING_PER_1M_USD: dict[str, tuple[float, float]] = {
    "local_vlm": (0.0, 0.0),
    "kimi": (0.95, 4.00),
    "gemini": (0.15, 0.60),
    "deepseek": (0.30, 1.20),
    "openai": (2.50, 10.00),
    "vsapi": (2.00, 8.00),
    "anthropic": (3.00, 15.00),
    "openai-compatible": (1.00, 4.00),
}


def extract_token_counts(usage: Optional[dict[str, Any]]) -> dict[str, int]:
    """Normalize heterogeneous provider usage payloads into prompt/completion/reasoning/total integers."""
    if not isinstance(usage, dict):
        return {"promptTokens": 0, "completionTokens": 0, "reasoningTokens": 0, "totalTokens": 0}

    prompt_tokens = int(
        usage.get("prompt_tokens")
        or usage.get("input_tokens")
        or usage.get("inputTokens")
        or usage.get("promptTokenCount")
        or usage.get("promptTokens")
        or 0
    )
    completion_tokens = int(
        usage.get("completion_tokens")
        or usage.get("output_tokens")
        or usage.get("outputTokens")
        or usage.get("candidatesTokenCount")
        or usage.get("completionTokens")
        or 0
    )
    reasoning_tokens = int(
        usage.get("reasoning_tokens")
        or usage.get("thoughtsTokenCount")
        or usage.get("reasoningTokens")
        or 0
    )
    if reasoning_tokens == 0:
        for details_key in ("completion_tokens_details", "output_tokens_details"):
            details = usage.get(details_key)
            if isinstance(details, dict) and details.get("reasoning_tokens"):
                reasoning_tokens = int(details["reasoning_tokens"])
                break

    total_tokens = int(
        usage.get("total_tokens")
        or usage.get("totalTokenCount")
        or usage.get("totalTokens")
        or (prompt_tokens + completion_tokens)
    )
    if total_tokens < prompt_tokens + completion_tokens:
        total_tokens = prompt_tokens + completion_tokens
    return {
        "promptTokens": max(0, prompt_tokens),
        "completionTokens": max(0, completion_tokens),
        "reasoningTokens": max(0, reasoning_tokens),
        "totalTokens": max(0, total_tokens),
    }


def resolve_pricing_per_1m_usd(provider: str, model: str) -> tuple[float, float]:
    prov = str(provider or "").strip().lower()
    mod = str(model or "").strip().lower()
    if prov == "local_vlm" or mod.startswith(("qwen", "local", "mlx")):
        return (0.0, 0.0)
    if mod in MODEL_PRICING_PER_1M_USD:
        return MODEL_PRICING_PER_1M_USD[mod]
    for prefix, rates in MODEL_PRICING_PER_1M_USD.items():
        if mod.startswith(prefix):
            return rates
    return PROVIDER_DEFAULT_PRICING_PER_1M_USD.get(prov, (1.00, 4.00))


def estimate_call_cost_usd(
    *,
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    reasoning_tokens: int = 0,
) -> float:
    in_rate, out_rate = resolve_pricing_per_1m_usd(provider, model)
    billed_out = max(int(completion_tokens), int(reasoning_tokens))
    cost = (max(0, int(prompt_tokens)) / 1_000_000.0) * in_rate + (max(0, billed_out) / 1_000_000.0) * out_rate
    return round(cost, 8)


def record_provider_call_metric(
    *,
    provider: str,
    model: str,
    latency_ms: float,
    status: str = "ok",
    wire_api: str = "",
    usage: Optional[dict[str, Any]] = None,
    failover_from: str = "",
    error_message: str = "",
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Persist a single LLM/VLM API call telemetry row into SQLite."""
    tok = extract_token_counts(usage)
    est_cost = (
        estimate_call_cost_usd(
            provider=provider,
            model=model,
            prompt_tokens=tok["promptTokens"],
            completion_tokens=tok["completionTokens"],
            reasoning_tokens=tok["reasoningTokens"],
        )
        if status == "ok"
        else 0.0
    )
    now = utc_now_iso()
    clean_prov = str(provider or "unknown").strip().lower() or "unknown"
    clean_mod = str(model or "unknown").strip() or "unknown"
    clean_lat = round(max(0.0, float(latency_ms)), 2)

    resolved = resolve_db_path(db_path)
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            conn.execute(
                """
                INSERT INTO provider_metrics (
                    created_at, provider, model, wire_api, status, latency_ms,
                    prompt_tokens, completion_tokens, reasoning_tokens, total_tokens,
                    estimated_cost_usd, failover_from, error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    clean_prov,
                    clean_mod,
                    str(wire_api or ""),
                    str(status or "ok"),
                    clean_lat,
                    tok["promptTokens"],
                    tok["completionTokens"],
                    tok["reasoningTokens"],
                    tok["totalTokens"],
                    est_cost,
                    str(failover_from or ""),
                    str(error_message or "")[:500],
                ),
            )
            conn.commit()
        finally:
            conn.close()

    return {
        "createdAt": now,
        "provider": clean_prov,
        "model": clean_mod,
        "status": status,
        "latencyMs": clean_lat,
        **tok,
        "estimatedCostUsd": est_cost,
    }


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 2)


def summarize_provider_metrics(
    *,
    days: Optional[int] = None,
    limit_recent: int = 30,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Aggregate cost, latency, token throughput, and reliability by provider and model."""
    resolved = resolve_db_path(db_path)
    params: list[Any] = []
    where_clause = ""
    if days is not None and int(days) > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat(timespec="seconds")
        where_clause = "WHERE created_at >= ?"
        params.append(cutoff)

    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            rows = conn.execute(
                f"""
                SELECT created_at, provider, model, wire_api, status, latency_ms,
                       prompt_tokens, completion_tokens, reasoning_tokens, total_tokens,
                       estimated_cost_usd, failover_from, error_message
                FROM provider_metrics
                {where_clause}
                ORDER BY id DESC
                """,
                tuple(params),
            ).fetchall()
        finally:
            conn.close()

    by_provider: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    total_calls = 0
    total_errors = 0
    total_cost = 0.0
    total_tokens = 0
    all_ok_latencies: list[float] = []

    def _init_bucket(label_fields: dict[str, str]) -> dict[str, Any]:
        return {
            **label_fields,
            "calls": 0,
            "okCalls": 0,
            "errorCalls": 0,
            "promptTokens": 0,
            "completionTokens": 0,
            "reasoningTokens": 0,
            "totalTokens": 0,
            "totalCostUsd": 0.0,
            "_latencies": [],
            "_okElapsedSec": 0.0,
        }

    for r in rows:
        prov = str(r["provider"])
        mod = str(r["model"])
        mod_key = f"{prov}:{mod}"
        status = str(r["status"])
        lat_ms = float(r["latency_ms"] or 0.0)
        p_tok = int(r["prompt_tokens"] or 0)
        c_tok = int(r["completion_tokens"] or 0)
        r_tok = int(r["reasoning_tokens"] or 0)
        t_tok = int(r["total_tokens"] or 0)
        cost = float(r["estimated_cost_usd"] or 0.0)

        total_calls += 1
        total_tokens += t_tok
        total_cost += cost
        if status != "ok":
            total_errors += 1
        else:
            all_ok_latencies.append(lat_ms)

        for bucket_map, key, labels in (
            (by_provider, prov, {"provider": prov}),
            (by_model, mod_key, {"provider": prov, "model": mod}),
        ):
            b = bucket_map.setdefault(key, _init_bucket(labels))
            b["calls"] += 1
            if status == "ok":
                b["okCalls"] += 1
                b["_latencies"].append(lat_ms)
                b["_okElapsedSec"] += lat_ms / 1000.0
            else:
                b["errorCalls"] += 1
            b["promptTokens"] += p_tok
            b["completionTokens"] += c_tok
            b["reasoningTokens"] += r_tok
            b["totalTokens"] += t_tok
            b["totalCostUsd"] += cost

    def _finalize(bucket_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        finalized: list[dict[str, Any]] = []
        for b in bucket_map.values():
            lats = sorted(b.pop("_latencies"))
            elapsed_sec = float(b.pop("_okElapsedSec"))
            calls = int(b["calls"])
            ok_calls = int(b["okCalls"])
            avg_lat = round(sum(lats) / len(lats), 2) if lats else 0.0
            tok_per_sec = round(b["completionTokens"] / elapsed_sec, 2) if elapsed_sec > 0 else 0.0
            avg_cost = round(b["totalCostUsd"] / ok_calls, 6) if ok_calls > 0 else 0.0
            b["totalCostUsd"] = round(b["totalCostUsd"], 6)
            b["avgCostPerCallUsd"] = avg_cost
            b["avgLatencyMs"] = avg_lat
            b["p50LatencyMs"] = _percentile(lats, 50.0)
            b["p95LatencyMs"] = _percentile(lats, 95.0)
            b["outputTokensPerSec"] = tok_per_sec
            b["errorRate"] = round(b["errorCalls"] / calls, 4) if calls > 0 else 0.0
            finalized.append(b)
        finalized.sort(key=lambda x: (-x["calls"], x.get("provider", "")))
        return finalized

    recent = [
        {
            "createdAt": str(r["created_at"]),
            "provider": str(r["provider"]),
            "model": str(r["model"]),
            "wireApi": str(r["wire_api"]),
            "status": str(r["status"]),
            "latencyMs": round(float(r["latency_ms"] or 0.0), 2),
            "promptTokens": int(r["prompt_tokens"] or 0),
            "completionTokens": int(r["completion_tokens"] or 0),
            "reasoningTokens": int(r["reasoning_tokens"] or 0),
            "totalTokens": int(r["total_tokens"] or 0),
            "estimatedCostUsd": round(float(r["estimated_cost_usd"] or 0.0), 6),
            "failoverFrom": str(r["failover_from"] or ""),
            "errorMessage": str(r["error_message"] or ""),
        }
        for r in rows[: max(0, int(limit_recent))]
    ]
    sorted_all_lats = sorted(all_ok_latencies)
    return {
        "totals": {
            "calls": total_calls,
            "okCalls": total_calls - total_errors,
            "errorCalls": total_errors,
            "totalTokens": total_tokens,
            "totalCostUsd": round(total_cost, 6),
            "avgLatencyMs": round(sum(sorted_all_lats) / len(sorted_all_lats), 2) if sorted_all_lats else 0.0,
            "p95LatencyMs": _percentile(sorted_all_lats, 95.0),
        },
        "providers": _finalize(by_provider),
        "models": _finalize(by_model),
        "recentCalls": recent,
    }


def clear_provider_metrics(*, db_path: Optional[Path] = None) -> int:
    resolved = resolve_db_path(db_path)
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            cur = conn.execute("DELETE FROM provider_metrics")
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()
