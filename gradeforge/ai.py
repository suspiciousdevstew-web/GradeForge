# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

from . import __version__
from .api_config import (
    API_CONFIG_FILE,
    call_api_chat,
    load_api_config,
    masked_api_config,
    resolve_provider_profile,
)
from .local_vlm import is_local_vlm_profile_ready, resolve_llama_server_binary
from .generative_ai import (
    grade_with_gpt_precision,
    payload_to_breakdown as _payload_to_breakdown,
    reconcile_with_verifier as _reconcile_with_verifier,
)
from .narrative import (
    build_marker_engine_report_narrative,
    generate_report_narrative as _generate_report_narrative_impl,
    looks_unusable_report_text as _looks_unusable_report_text,
    populate_student_feedback,
    resolve_report_language as _resolve_report_language,
)
from .precision import coerce_precision_options
from .rubric import grade_with_rules
from .schemas import ExtractedDocument, MarkingResult, PrecisionOptions
from .utils import env_flag

__all__ = [
    "_payload_to_breakdown",
    "_reconcile_with_verifier",
    "build_marker_engine_report_narrative",
    "call_api_chat",
    "choose_provider",
    "configured_ai_status",
    "generate_report_narrative",
    "grade_submission",
]


def grade_submission(
    *,
    student_documents: list[ExtractedDocument],
    mark_scheme_document: ExtractedDocument,
    marker_specs_document: Optional[ExtractedDocument] = None,
    question_paper_document: Optional[ExtractedDocument] = None,
    student_page_images: Optional[list[bytes]] = None,
    student_pages_meta: Optional[list[dict[str, Any]]] = None,
    precomputed_rubric: Optional[list[Any]] = None,
    max_marks: float,
    expected_total_score: Optional[float] = None,
    subject: str = "General",
    heuristics: Iterable[dict] = (),
    preferred_model: str = "api",
    manual_context: str = "",
    report_language: str = "auto",
    precision_options: Optional[PrecisionOptions | dict[str, Any]] = None,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> MarkingResult:
    """Mark a submission with the selected AI provider (examiner pass + Senior Moderator verification)."""
    all_docs = [
        *student_documents,
        mark_scheme_document,
        *([question_paper_document] if question_paper_document else []),
        *([marker_specs_document] if marker_specs_document else []),
    ]
    warnings = _document_warnings(all_docs)

    norm_pref = str(preferred_model or "").strip().lower()
    is_pure_on_device_mode = norm_pref in {"on_device", "rules", "local_ocr"} or norm_pref.startswith("on_device:")

    # Run deterministic lexical/rubric + v4.6.0 pure on-device scientific visual scanner
    verifier_result = grade_with_rules(
        student_documents=student_documents,
        mark_scheme_document=mark_scheme_document,
        marker_specs_document=marker_specs_document,
        max_marks=max_marks,
        expected_total_score=expected_total_score,
        subject=subject,
        heuristics=heuristics,
        engine_name="on-device-visual-ocr-v4.6.0" if is_pure_on_device_mode else "deterministic-rubric-precheck-v4.6",
        extra_warnings=warnings,
        manual_context=manual_context,
        spatial_pages=student_pages_meta,
        precomputed_rubric=precomputed_rubric,
    )

    language = _resolve_report_language(
        report_language,
        subject=subject,
        manual_context=manual_context,
        result=verifier_result,
    )

    if is_pure_on_device_mode:
        verifier_result.audit["reportLanguage"] = language
        verifier_result.audit["markingAuthority"] = "on_device:chem-visual-ocr-v4.6"
        verifier_result.audit["reportWriter"] = "chief-examiner-on-device"
        populate_student_feedback(verifier_result, language=language)
        verifier_result.reportNarrative = build_marker_engine_report_narrative(
            result=verifier_result,
            subject=subject,
            manual_context=manual_context,
            report_language=language,
        )
        return verifier_result
    precision = coerce_precision_options(precision_options)
    provider = choose_provider(preferred_model, reasoning_override=precision.reasoningEffort)
    if provider.get("provider") == "gemini" and precision.reasoningEffort != provider.get("reasoningEffort"):
        precision = precision.model_copy(update={"reasoningEffort": provider["reasoningEffort"]})

    if provider["model"] == "missing-api-key":
        raise RuntimeError(
            f"API key is not configured for {provider.get('provider', 'api')}. Open the API Config tab (or edit {API_CONFIG_FILE}) to set your key."
        )

    config_override = provider.get("configOverride")
    if isinstance(config_override, dict):
        def _bound_api_caller(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
            if "config_override" not in kwargs:
                kwargs["config_override"] = config_override
            return call_api_chat(*args, **kwargs)
        caller_fn: Callable[..., tuple[str, dict[str, Any]]] = _bound_api_caller
    else:
        caller_fn = call_api_chat

    result = grade_with_gpt_precision(
        student_documents=student_documents,
        mark_scheme_document=mark_scheme_document,
        marker_specs_document=marker_specs_document,
        question_paper_document=question_paper_document,
        student_page_images=student_page_images,
        student_pages_meta=student_pages_meta,
        precomputed_rubric=precomputed_rubric,
        max_marks=max_marks,
        expected_total_score=expected_total_score,
        subject=subject,
        heuristics=heuristics,
        provider=provider,
        manual_context=manual_context,
        report_language=language,
        precision_options=precision,
        verifier_result=verifier_result,
        base_warnings=warnings,
        api_caller=caller_fn,
        progress_callback=progress_callback,
    )

    result.audit["reportLanguage"] = language
    populate_student_feedback(result, language=language)

    fallback_narrative = build_marker_engine_report_narrative(
        result=result,
        subject=subject,
        manual_context=manual_context,
        report_language=language,
    )
    used_authority = str(result.audit.get("markingAuthority") or "")
    is_gemini_used = used_authority.startswith("gemini:") or provider.get("provider") == "gemini"
    is_deepseek_used = used_authority.startswith("deepseek:") or provider.get("provider") == "deepseek"
    is_local_vlm_used = used_authority.startswith("local_vlm:") or provider.get("provider") == "local_vlm"
    on_dev_token_saver = bool((result.audit or {}).get("onDeviceOnlyOcr"))
    if (
        not env_flag("GRADEFORGE_AI_REPORT_WRITER", default=True)
        or (is_gemini_used and not env_flag("GRADEFORGE_GEMINI_AI_NARRATIVE", default=False))
        or (is_deepseek_used and not env_flag("GRADEFORGE_DEEPSEEK_AI_NARRATIVE", default=False))
        or (is_local_vlm_used and not env_flag("GRADEFORGE_LOCAL_VLM_AI_NARRATIVE", default=False))
    ):
        result.reportNarrative = fallback_narrative
        result.audit["reportWriter"] = (
            "chief-examiner-hybrid"
            if is_local_vlm_used
            else ("chief-examiner-token-saver" if (is_gemini_used or is_deepseek_used or on_dev_token_saver) else "chief-examiner-template")
        )
        return result

    try:
        generated = generate_report_narrative(
            result=result,
            subject=subject,
            provider=provider,
            manual_context=manual_context,
            report_language=language,
        )
        if _looks_unusable_report_text(generated):
            raise RuntimeError("API returned unusable report prose.")
        result.reportNarrative = generated
        result.audit["reportWriter"] = f"{provider['provider']}:{provider['model']}"
    except Exception as exc:
        result.reportNarrative = fallback_narrative
        result.audit["reportWriter"] = "chief-examiner-template"
        result.audit["reportWriterIssue"] = str(exc)
    return result


def generate_report_narrative(
    *,
    result: MarkingResult,
    subject: str,
    provider: dict[str, Any],
    manual_context: str = "",
    report_language: str = "auto",
) -> str:
    config_override = provider.get("configOverride")
    if isinstance(config_override, dict):
        def _bound_caller(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
            if "config_override" not in kwargs:
                kwargs["config_override"] = config_override
            return call_api_chat(*args, **kwargs)
        caller_fn: Callable[..., tuple[str, dict[str, Any]]] = _bound_caller
    else:
        caller_fn = call_api_chat

    return _generate_report_narrative_impl(
        result=result,
        subject=subject,
        provider=provider,
        manual_context=manual_context,
        report_language=report_language,
        api_caller=caller_fn,
    )


def choose_provider(preferred_model: str = "api", *, reasoning_override: Optional[str] = None) -> dict[str, Any]:
    api_cfg = load_api_config()
    choice = str(preferred_model or "").strip()
    if ":" in choice:
        prov_id, mod_id = [part.strip() for part in choice.split(":", 1)]
        resolved = resolve_provider_profile(prov_id, mod_id or None)
        if resolved["provider"] == "gemini":
            if not reasoning_override or reasoning_override == "xhigh":
                effort = str(resolved.get("reasoningEffort") or "medium")
            else:
                effort = str(reasoning_override)
        else:
            effort = str(reasoning_override or resolved.get("reasoningEffort") or "xhigh")

        if resolved["provider"] == "local_vlm":
            return {
                "id": "local-vlm",
                "model": resolved["model"],
                "provider": "local_vlm",
                "baseUrl": "http://127.0.0.1",
                "wireApi": "chat_completions",
                "reasoningEffort": "high",
                "localVlmReady": bool(resolved.get("localVlmReady")),
                "configOverride": {
                    "provider": "local_vlm",
                    "model": resolved["model"],
                },
            }

        if not resolved.get("apiKey"):
            return {
                "id": "external-api",
                "model": "missing-api-key",
                "provider": resolved["provider"],
                "wireApi": resolved["wireApi"],
                "reasoningEffort": effort,
            }
        return {
            "id": "external-api",
            "model": resolved["model"],
            "provider": resolved["provider"],
            "baseUrl": resolved["baseUrl"],
            "wireApi": resolved["wireApi"],
            "reasoningEffort": effort,
            "configOverride": {
                "provider": resolved["provider"],
                "model": resolved["model"],
                "baseUrl": resolved["baseUrl"],
                "wireApi": resolved["wireApi"],
                "apiKey": resolved["apiKey"],
                "source": resolved["source"],
            },
        }

    cfg_prov = str(api_cfg.get("provider") or "local_vlm").strip().lower()
    if cfg_prov == "local_vlm":
        cfg_mod = str(api_cfg.get("model") or "qwen3-vl-2b").strip()
        return {
            "id": "local-vlm",
            "model": cfg_mod,
            "provider": "local_vlm",
            "baseUrl": "http://127.0.0.1",
            "wireApi": "chat_completions",
            "reasoningEffort": "high",
            "localVlmReady": bool(is_local_vlm_profile_ready(cfg_mod) and resolve_llama_server_binary() is not None),
        }

    cfg_effort = str(api_cfg.get("reasoningEffort") or ("medium" if cfg_prov == "gemini" else "xhigh"))
    if cfg_prov == "gemini" and (not reasoning_override or reasoning_override == "xhigh"):
        effort = cfg_effort
    else:
        effort = reasoning_override or cfg_effort
    if not api_cfg.get("apiKey"):
        return {
            "id": "external-api",
            "model": "missing-api-key",
            "provider": cfg_prov,
            "wireApi": str(api_cfg.get("wireApi") or "responses"),
            "reasoningEffort": effort,
        }
    return {
        "id": "external-api",
        "model": str(api_cfg["model"]),
        "provider": cfg_prov,
        "baseUrl": str(api_cfg["baseUrl"]),
        "wireApi": str(api_cfg.get("wireApi") or "responses"),
        "reasoningEffort": effort,
    }


def configured_ai_status() -> dict[str, Any]:
    api_masked = masked_api_config()
    if api_masked["provider"] == "local_vlm":
        ready_lbl = "ready" if api_masked.get("localVlmReady") else "weights-required"
        authority = f"local_vlm:{api_masked['model']} ({ready_lbl})"
    else:
        authority = (
            f"{api_masked['provider']}:{api_masked['model']} ({api_masked['reasoningEffort']})"
            if api_masked["apiKeySet"]
            else "api-key-required"
        )
    return {
        "markingAuthority": authority,
        "reportWriter": authority,
        "localAiRemoved": True,
        "localVlmReady": bool(api_masked.get("localVlmReady")),
        "hybridEngineVersion": __version__,
        "apiConfig": api_masked,
    }


def _document_warnings(documents: Iterable[ExtractedDocument]) -> list[str]:
    warnings = []
    for doc in documents:
        for warning in doc.warnings:
            warnings.append(f"{doc.fileName}: {warning}")
    return warnings
