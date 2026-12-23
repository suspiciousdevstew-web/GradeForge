# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import math
import mimetypes
import os
import re
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from .config import ROOT_DIR
from .extraction import UploadedDocument
from .precision import normalize_question_key
from .schemas import ExtractedDocument, PrecisionOptions
from .telemetry import summarize_provider_metrics
from .workflow import run_marking_workflow

SUPPORTED_BENCHMARK_OCR_MODES = (
    "on_device_hybrid_vlm",
    "on_device_ensemble_cv",
    "ocr_text_only",
    "cloud_multimodal",
    "hybrid_multimodal",
)


@contextmanager
def _scoped_ocr_mode_env(ocr_mode: str) -> Iterator[None]:
    """Temporarily toggle GRADEFORGE_DISABLE_LOCAL_OCR_VLM for ablation modes (`on_device_ensemble_cv` / `ocr_text_only`)."""
    prev = os.environ.get("GRADEFORGE_DISABLE_LOCAL_OCR_VLM")
    disable_vlm = ocr_mode in {"on_device_ensemble_cv", "ocr_text_only"}
    try:
        if disable_vlm:
            os.environ["GRADEFORGE_DISABLE_LOCAL_OCR_VLM"] = "1"
        elif prev is None:
            os.environ.pop("GRADEFORGE_DISABLE_LOCAL_OCR_VLM", None)
        yield
    finally:
        if prev is None:
            os.environ.pop("GRADEFORGE_DISABLE_LOCAL_OCR_VLM", None)
        else:
            os.environ["GRADEFORGE_DISABLE_LOCAL_OCR_VLM"] = prev


@dataclass
class BenchmarkSetup:
    """Defines a concrete Model + On-Device/Cloud OCR pipeline configuration to evaluate."""

    name: str
    model: str
    ocr_mode: str = "cloud_multimodal"
    enable_double_pass: bool = False
    enable_local_graph_cv: bool = True
    enable_sympy_verification: bool = True
    strictness: str = "strict_exam_board"
    reasoning_effort: str = "high"

    def to_precision_options(self, exam_board: str = "auto") -> PrecisionOptions:
        is_text_only = self.ocr_mode == "ocr_text_only"
        is_cloud_img = self.ocr_mode in {"cloud_multimodal", "hybrid_multimodal"}
        use_graph_cv = False if is_text_only else self.enable_local_graph_cv
        return PrecisionOptions(
            reasoningEffort=self.reasoning_effort,  # type: ignore[arg-type]
            examBoard=exam_board or "auto",  # type: ignore[arg-type]
            strictness=self.strictness,  # type: ignore[arg-type]
            enableDoublePassModeration=self.enable_double_pass,
            multimodalPageGrading=not is_text_only,
            onDeviceOnlyOcr=not is_cloud_img,
            sendImagesToCloudAi=is_cloud_img,
            enableLocalGraphCv=use_graph_cv,
            enableSympyVerification=self.enable_sympy_verification,
        )


@dataclass
class QuestionScoreDelta:
    script_id: str
    question: str
    max_marks: float
    ground_truth: float
    predicted: float
    delta: float
    abs_error: float
    exact_match: bool
    within_one_mark: bool


@dataclass
class SetupBenchmarkSummary:
    setup_name: str
    model: str
    ocr_mode: str
    scripts_evaluated: int
    questions_evaluated: int
    total_max_marks: float
    total_ground_truth: float
    total_predicted: float
    total_score_delta: float
    exact_question_match_rate: float
    within_one_mark_rate: float
    question_mae: float
    question_rmse: float
    signed_bias_per_question: float
    mark_point_accuracy: float
    wall_time_seconds: float
    avg_seconds_per_script: float
    estimated_cost_usd: float
    cloud_input_tokens: int = 0
    cloud_output_tokens: int = 0
    cloud_total_tokens: int = 0
    cloud_images_sent: int = 0
    per_question: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def canonical_q_key(raw_q: str) -> str:
    norm = normalize_question_key(str(raw_q or ""))
    if norm:
        return norm
    return re.sub(r"[^a-z0-9]+", "", str(raw_q or "").lower())


def load_benchmark_suite(manifest_path: Path) -> dict[str, Any]:
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        scripts = []
        base_dir = Path(manifest_path).resolve().parent.parent
        for item in raw:
            img_rel = str(item.get("image") or "")
            img_path = (base_dir / img_rel) if not Path(img_rel).is_absolute() else Path(img_rel)
            max_m = float(item.get("max_marks") or 1.0)
            gt_m = float(item.get("ground_truth_marks") or 0.0)
            scripts.append(
                {
                    "id": str(item.get("id") or img_path.stem),
                    "title": str(item.get("title") or item.get("id") or "Script"),
                    "subject": "Mathematics",
                    "examBoard": "edexcel_aqa",
                    "studentFiles": [str(img_path)],
                    "questionPaperText": str(item.get("question_prompt") or ""),
                    "markSchemeText": str(item.get("mark_scheme") or ""),
                    "maxMarks": max_m,
                    "groundTruthTotal": gt_m,
                    "groundTruthQuestions": {"1": {"awarded": gt_m, "max": max_m}},
                }
            )
        return {"suiteName": "Legacy Adapted Suite", "scripts": scripts}
    if not isinstance(raw, dict) or not isinstance(raw.get("scripts"), list):
        raise ValueError(f"Benchmark manifest {manifest_path} must contain a top-level 'scripts' list.")
    return raw


def _resolve_script_path(path_str: str, manifest_dir: Path) -> Path:
    cand = Path(path_str)
    if cand.is_absolute() and cand.exists():
        return cand
    for base in (manifest_dir, ROOT_DIR):
        resolved = (base / path_str).resolve()
        if resolved.exists():
            return resolved
    raise FileNotFoundError(f"Benchmark input file not found: {path_str}")


def build_uploads_for_benchmark_script(script: dict[str, Any], manifest_dir: Path) -> list[UploadedDocument]:
    uploads: list[UploadedDocument] = []
    for f_str in script.get("studentFiles") or []:
        fp = _resolve_script_path(str(f_str), manifest_dir)
        mime, _ = mimetypes.guess_type(fp.name)
        uploads.append(
            UploadedDocument(
                role="student_paper",
                file_name=fp.name,
                content_type=mime or "application/octet-stream",
                data=fp.read_bytes(),
            )
        )

    for f_str in script.get("markSchemeFiles") or []:
        fp = _resolve_script_path(str(f_str), manifest_dir)
        mime, _ = mimetypes.guess_type(fp.name)
        uploads.append(
            UploadedDocument(
                role="mark_scheme",
                file_name=fp.name,
                content_type=mime or "application/octet-stream",
                data=fp.read_bytes(),
            )
        )
    ms_text = str(script.get("markSchemeText") or "").strip()
    if ms_text and not script.get("markSchemeFiles"):
        uploads.append(
            UploadedDocument(
                role="mark_scheme",
                file_name=f"{script.get('id', 'rubric')}_ms.txt",
                content_type="text/plain",
                data=ms_text.encode("utf-8"),
            )
        )

    for f_str in script.get("questionPaperFiles") or []:
        fp = _resolve_script_path(str(f_str), manifest_dir)
        mime, _ = mimetypes.guess_type(fp.name)
        uploads.append(
            UploadedDocument(
                role="question_paper",
                file_name=fp.name,
                content_type=mime or "application/octet-stream",
                data=fp.read_bytes(),
            )
        )
    qp_text = str(script.get("questionPaperText") or "").strip()
    if qp_text and not script.get("questionPaperFiles"):
        uploads.append(
            UploadedDocument(
                role="question_paper",
                file_name=f"{script.get('id', 'qp')}_qp.txt",
                content_type="text/plain",
                data=qp_text.encode("utf-8"),
            )
        )
    return uploads


def align_predicted_marks_to_ground_truth(
    breakdown: list[Any],
    gt_questions: dict[str, dict[str, float]],
    total_awarded: float,
) -> list[tuple[str, float, float, float]]:
    """
    Match predicted per-question breakdown rows to human ground-truth question keys.
    Returns list of (question_label, max_marks, ground_truth_marks, predicted_marks).
    """
    pred_by_norm: dict[str, float] = {}
    for row in breakdown or []:
        q_raw = getattr(row, "questionNumber", None) if not isinstance(row, dict) else row.get("questionNumber")
        m_val = getattr(row, "marks", 0.0) if not isinstance(row, dict) else row.get("marks", 0.0)
        key = canonical_q_key(str(q_raw or ""))
        if key:
            pred_by_norm[key] = pred_by_norm.get(key, 0.0) + float(m_val or 0.0)

    if len(gt_questions) == 1:
        only_q, meta = next(iter(gt_questions.items()))
        gt_val = float(meta.get("awarded", 0.0))
        max_val = float(meta.get("max", 1.0))
        only_norm = canonical_q_key(only_q)
        pred_val = pred_by_norm.get(only_norm, float(total_awarded))
        return [(only_q, max_val, gt_val, pred_val)]

    aligned: list[tuple[str, float, float, float]] = []
    for q_label, meta in gt_questions.items():
        gt_val = float(meta.get("awarded", 0.0))
        max_val = float(meta.get("max", 1.0))
        q_norm = canonical_q_key(q_label)
        if q_norm in pred_by_norm:
            pred_val = pred_by_norm[q_norm]
        else:
            sub_tail = re.sub(r"^\d+", "", q_norm)
            matches = [v for k, v in pred_by_norm.items() if sub_tail and (k == sub_tail or k.endswith(sub_tail))]
            pred_val = matches[0] if len(matches) == 1 else 0.0
        aligned.append((q_label, max_val, gt_val, pred_val))
    return aligned


def compute_question_metrics(
    setup: BenchmarkSetup,
    deltas: list[QuestionScoreDelta],
    scripts_evaluated: int,
    wall_time_seconds: float,
    estimated_cost_usd: float,
    *,
    cloud_input_tokens: int = 0,
    cloud_output_tokens: int = 0,
    cloud_total_tokens: int = 0,
    cloud_images_sent: int = 0,
    errors: Optional[list[str]] = None,
) -> SetupBenchmarkSummary:
    n_q = len(deltas)
    total_max = round(sum(d.max_marks for d in deltas), 2)
    total_gt = round(sum(d.ground_truth for d in deltas), 2)
    total_pred = round(sum(d.predicted for d in deltas), 2)
    total_delta = round(total_pred - total_gt, 2)

    if n_q > 0:
        exact_rate = round(sum(1 for d in deltas if d.exact_match) / n_q, 4)
        within_one_rate = round(sum(1 for d in deltas if d.within_one_mark) / n_q, 4)
        mae = round(sum(d.abs_error for d in deltas) / n_q, 4)
        rmse = round(math.sqrt(sum(d.delta ** 2 for d in deltas) / n_q), 4)
        bias = round(sum(d.delta for d in deltas) / n_q, 4)
    else:
        exact_rate = within_one_rate = mae = rmse = bias = 0.0

    sum_abs_err = sum(d.abs_error for d in deltas)
    mp_acc = round(max(0.0, 1.0 - (sum_abs_err / total_max)), 4) if total_max > 0 else 0.0
    avg_sec = round(wall_time_seconds / scripts_evaluated, 2) if scripts_evaluated > 0 else 0.0

    return SetupBenchmarkSummary(
        setup_name=setup.name,
        model=setup.model,
        ocr_mode=setup.ocr_mode,
        scripts_evaluated=scripts_evaluated,
        questions_evaluated=n_q,
        total_max_marks=total_max,
        total_ground_truth=total_gt,
        total_predicted=total_pred,
        total_score_delta=total_delta,
        exact_question_match_rate=exact_rate,
        within_one_mark_rate=within_one_rate,
        question_mae=mae,
        question_rmse=rmse,
        signed_bias_per_question=bias,
        mark_point_accuracy=mp_acc,
        wall_time_seconds=round(wall_time_seconds, 2),
        avg_seconds_per_script=avg_sec,
        estimated_cost_usd=round(max(0.0, estimated_cost_usd), 6),
        cloud_input_tokens=int(cloud_input_tokens),
        cloud_output_tokens=int(cloud_output_tokens),
        cloud_total_tokens=int(cloud_total_tokens),
        cloud_images_sent=int(cloud_images_sent),
        per_question=[asdict(d) for d in deltas],
        errors=list(errors or []),
    )


def run_accuracy_benchmark(
    manifest_path: Path,
    setups: list[BenchmarkSetup],
    *,
    script_ids: Optional[set[str]] = None,
    limit_scripts: Optional[int] = None,
    workflow_runner: Callable[..., Any] = run_marking_workflow,
    progress_fn: Optional[Callable[[str], None]] = None,
    checkpoint_fn: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Run one or more Model/OCR setups against human-marked ground-truth scripts and score per-question accuracy & tokens."""
    manifest_file = Path(manifest_path).resolve()
    manifest_label = str(manifest_file.relative_to(ROOT_DIR)) if manifest_file.is_relative_to(ROOT_DIR) else manifest_file.name
    suite = load_benchmark_suite(manifest_file)
    scripts = list(suite.get("scripts") or [])
    if script_ids:
        scripts = [s for s in scripts if str(s.get("id")) in script_ids]
    if limit_scripts is not None and int(limit_scripts) > 0:
        scripts = scripts[: int(limit_scripts)]

    summaries: list[SetupBenchmarkSummary] = []
    from .local_vlm import LOCAL_VLM_MANAGER

    def _emit_checkpoint(active_partial: Optional[SetupBenchmarkSummary] = None) -> None:
        if checkpoint_fn is None:
            return
        cur_list = [asdict(s) for s in summaries]
        if active_partial is not None:
            cur_list.append(asdict(active_partial))
        checkpoint_fn(
            {
                "suiteName": str(suite.get("suiteName") or manifest_file.name),
                "manifestPath": manifest_label,
                "scriptCount": len(scripts),
                "setups": cur_list,
            }
        )

    try:
        for setup in setups:
            before_cost = float(summarize_provider_metrics(limit_recent=0)["totals"]["totalCostUsd"])
            t0 = time.perf_counter()
            deltas: list[QuestionScoreDelta] = []
            errors: list[str] = []
            evaluated = 0
            sum_in_tokens = 0
            sum_out_tokens = 0
            sum_tot_tokens = 0
            sum_cloud_imgs = 0
            is_offline_grader = str(setup.model or "").lower().startswith(("local_vlm:", "on_device:"))

            with _scoped_ocr_mode_env(setup.ocr_mode):
                for idx, script in enumerate(scripts, 1):
                    sid = str(script.get("id") or f"S{idx:02d}")
                    if progress_fn:
                        progress_fn(f"[{setup.name}] ({idx}/{len(scripts)}) Marking {sid} ({setup.model}, {setup.ocr_mode})...")
                    try:
                        uploads = build_uploads_for_benchmark_script(script, manifest_file.parent)
                        max_marks = float(script.get("maxMarks") or 100.0)
                        prec = setup.to_precision_options(str(script.get("examBoard") or "auto"))
                        out = workflow_runner(
                            uploads=uploads,
                            max_marks=max_marks,
                            expected_total_score=None,
                            subject=str(script.get("subject") or "Mathematics"),
                            student_name="Benchmark",
                            paper_title=str(script.get("title") or sid),
                            model=setup.model,
                            precision_options=prec,
                            save_history=False,
                        )
                        result = out.result
                        evaluated += 1
                        audit = dict(getattr(result, "audit", None) or {})
                        tok = dict(audit.get("tokenUsage") or {})
                        if not is_offline_grader:
                            in_t = int(tok.get("inputTokens", 0) or 0)
                            out_t = int(tok.get("outputTokens", 0) or 0)
                            tot_t = int(tok.get("totalTokens", in_t + out_t) or 0)
                            sum_in_tokens += in_t
                            sum_out_tokens += out_t
                            sum_tot_tokens += tot_t
                            sum_cloud_imgs += int(audit.get("cloudImagesSent", audit.get("multimodalPagesSent", 0)) or 0)

                        gt_q_raw = script.get("groundTruthQuestions") or {
                            "1": {"awarded": float(script.get("groundTruthTotal") or 0.0), "max": max_marks}
                        }
                        gt_q = {
                            str(k): (v if isinstance(v, dict) else {"awarded": float(v), "max": max_marks})
                            for k, v in gt_q_raw.items()
                        }
                        aligned = align_predicted_marks_to_ground_truth(
                            list(result.breakdown or []),
                            gt_q,
                            float(result.totalAwarded or 0.0),
                        )
                        for q_lbl, q_max, q_gt, q_pred in aligned:
                            diff = round(float(q_pred) - float(q_gt), 4)
                            abs_err = round(abs(diff), 4)
                            deltas.append(
                                QuestionScoreDelta(
                                    script_id=sid,
                                    question=q_lbl,
                                    max_marks=q_max,
                                    ground_truth=q_gt,
                                    predicted=round(float(q_pred), 2),
                                    delta=diff,
                                    abs_error=abs_err,
                                    exact_match=abs_err < 1e-4,
                                    within_one_mark=abs_err <= 1.0001,
                                )
                            )
                    except Exception as exc:
                        errors.append(f"{sid}: {exc}")

                    part_cost = 0.0 if is_offline_grader else max(0.0, float(summarize_provider_metrics(limit_recent=0)["totals"]["totalCostUsd"]) - before_cost)
                    _emit_checkpoint(
                        compute_question_metrics(
                            setup=setup,
                            deltas=deltas,
                            scripts_evaluated=evaluated,
                            wall_time_seconds=time.perf_counter() - t0,
                            estimated_cost_usd=part_cost,
                            cloud_input_tokens=sum_in_tokens,
                            cloud_output_tokens=sum_out_tokens,
                            cloud_total_tokens=sum_tot_tokens,
                            cloud_images_sent=sum_cloud_imgs,
                            errors=errors,
                        )
                    )

            elapsed = time.perf_counter() - t0
            after_cost = float(summarize_provider_metrics(limit_recent=0)["totals"]["totalCostUsd"])
            summaries.append(
                compute_question_metrics(
                    setup=setup,
                    deltas=deltas,
                    scripts_evaluated=evaluated,
                    wall_time_seconds=elapsed,
                    estimated_cost_usd=0.0 if is_offline_grader else max(0.0, after_cost - before_cost),
                    cloud_input_tokens=sum_in_tokens,
                    cloud_output_tokens=sum_out_tokens,
                    cloud_total_tokens=sum_tot_tokens,
                    cloud_images_sent=sum_cloud_imgs,
                    errors=errors,
                )
            )
            _emit_checkpoint()
    finally:
        LOCAL_VLM_MANAGER.stop()

    return {
        "suiteName": str(suite.get("suiteName") or manifest_file.name),
        "manifestPath": manifest_label,
        "scriptCount": len(scripts),
        "setups": [asdict(s) for s in summaries],
    }


def format_benchmark_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        f"# Accuracy & Token-Savings Benchmark: {report.get('suiteName', 'Ground Truth Suite')}",
        "",
        "| Setup | Model | OCR Mode | Q Exact % | Within ±1m | Q MAE | Mark-Pt Acc | Total (Pred / GT / Max) | Cloud In Tok | Cloud Imgs | Time (s) | Cost (USD) |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in report.get("setups") or []:
        lines.append(
            f"| {s['setup_name']} | `{s['model']}` | `{s['ocr_mode']}` | "
            f"{s['exact_question_match_rate'] * 100:.1f}% | {s['within_one_mark_rate'] * 100:.1f}% | "
            f"{s['question_mae']:.2f} | {s['mark_point_accuracy'] * 100:.1f}% | "
            f"{s['total_predicted']:g} / {s['total_ground_truth']:g} / {s['total_max_marks']:g} | "
            f"{int(s.get('cloud_input_tokens', 0)):,} | {int(s.get('cloud_images_sent', 0))} | "
            f"{s['wall_time_seconds']:.1f}s | ${s['estimated_cost_usd']:.4f} |"
        )
    for s in report.get("setups") or []:
        lines.extend(
            [
                "",
                f"## Per-Question Breakdown — {s['setup_name']} (`{s['model']}` · `{s['ocr_mode']}`)",
                "",
                "| Script | Question | Ground Truth | Predicted | Delta | Exact |",
                "| :--- | :--- | ---: | ---: | ---: | :---: |",
            ]
        )
        for q in s.get("per_question") or []:
            sign = "+" if q["delta"] > 0 else ""
            lines.append(
                f"| `{q['script_id']}` | `Q{q['question']}` | {q['ground_truth']:g}/{q['max_marks']:g} | "
                f"{q['predicted']:g}/{q['max_marks']:g} | {sign}{q['delta']:g} | {'YES' if q['exact_match'] else 'NO'} |"
            )
        if s.get("errors"):
            lines.append("")
            lines.append("Errors: " + "; ".join(s["errors"]))
    return "\n".join(lines) + "\n"


_DEFAULT_HEURISTIC_REPLAY_CASES: tuple[dict[str, Any], ...] = (
    {
        "id": "R01_FP1_Q1",
        "subject": "Mathematics",
        "paperCode": "WFM01/01",
        "maxMarks": 4.0,
        "groundTruth": 4.0,
        "markScheme": "1. B1: (1/4)n^2(n+1)^2 + (1/3)n(n+1)(2n+1) ; M1: (1/12)n(n+1) ; dM1: 3n^2+6n+4n+4 ; A1: (1/12)n(n+1)(3n^2+11n+4)",
        "studentText": "1. (1/4)n^2(n+1)^2 + (1/3)n(n+1)(2n+1) = (1/12)n(n+1)(3n^2+3n+4n+2) ... (1/12)n(n+1)(3n^2+11n+4)",
    },
    {
        "id": "R02_CHEM_9701_1A",
        "subject": "Chemistry",
        "paperCode": "9701/21",
        "maxMarks": 2.0,
        "groundTruth": 2.0,
        "markScheme": "1(a) [2 marks]\nB1: sodium metallic bonding AND sodium oxide ionic bonding ; B1: delocalised electrons can move to carry charge",
        "studentText": "1(a) Bonding in sodium is metallic bonding and in sodium oxide is ionic bonding. Sodium has delocalised electrons free to move and carry charge.",
    },
    {
        "id": "R03_CS_9618_1",
        "subject": "Computer Science",
        "paperCode": "9618/11",
        "maxMarks": 2.0,
        "groundTruth": 2.0,
        "markScheme": "1. B1: Tokenises source code and strips comments ; B1: Symbol table lookup",
        "studentText": "1. Lexical analysis tokenises source code, removes comments, and performs symbol table lookup.",
    },
    {
        "id": "R04_FP1_Q6C_BLANK_STEPS",
        "subject": "Mathematics",
        "paperCode": "WFM01/01",
        "maxMarks": 2.0,
        "groundTruth": 0.0,
        "markScheme": "6(c) [2 marks]\nM1: sets up 12a-5b=4 AND 5a+12b=58 and elimination step ; A1: a=2, b=4",
        "studentText": "6(c) [no working shown]",
    },
)


def evaluate_heuristic_replay_impact(
    candidate_rule: dict[str, Any],
    baseline_cases: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    Replay a candidate teacher heuristic rule offline against ground-truth cases (`0` API tokens).
    Rejects any rule that decreases exact-match count or increases mean absolute error.
    """
    from .rubric import grade_with_rules
    from .rubric_cache import clear_compiled_rubric_cache

    cases = list(baseline_cases) if baseline_cases else list(_DEFAULT_HEURISTIC_REPLAY_CASES)
    if not cases:
        return {"accepted": True, "exactMatchDelta": 0, "maeDelta": 0.0, "regressions": []}

    base_exact = 0
    cand_exact = 0
    base_err_sum = 0.0
    cand_err_sum = 0.0
    regressions: list[str] = []

    clear_compiled_rubric_cache()
    for c in cases:
        max_m = float(c.get("maxMarks") or 1.0)
        gt = float(c.get("groundTruth") or 0.0)
        subj = str(c.get("subject") or "General")
        st_doc = ExtractedDocument(role="student_paper", fileName=f"{c['id']}_s.txt", text=str(c.get("studentText") or ""))
        ms_doc = ExtractedDocument(role="mark_scheme", fileName=f"{c['id']}_ms.txt", text=str(c.get("markScheme") or ""))

        res_base = grade_with_rules(
            student_documents=[st_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=max_m,
            subject=subj,
            heuristics=[],
            enable_rubric_cache=False,
        )
        res_cand = grade_with_rules(
            student_documents=[st_doc],
            mark_scheme_document=ms_doc,
            marker_specs_document=None,
            max_marks=max_m,
            subject=subj,
            heuristics=[candidate_rule],
            enable_rubric_cache=False,
        )
        eb = abs(float(res_base.totalAwarded) - gt)
        ec = abs(float(res_cand.totalAwarded) - gt)
        base_err_sum += eb
        cand_err_sum += ec
        if eb < 1e-4:
            base_exact += 1
        if ec < 1e-4:
            cand_exact += 1
        if ec > eb + 1e-4:
            regressions.append(f"{c['id']}: err {eb:g} -> {ec:g} (pred {res_base.totalAwarded:g} -> {res_cand.totalAwarded:g}, gt {gt:g})")

    exact_delta = cand_exact - base_exact
    mae_delta = (cand_err_sum - base_err_sum) / max(1, len(cases))
    accepted = (exact_delta >= 0) and (mae_delta <= 1e-6) and (not regressions)
    return {
        "accepted": accepted,
        "exactMatchDelta": exact_delta,
        "maeDelta": round(mae_delta, 4),
        "regressions": regressions,
    }


def prune_regressing_heuristics(
    rows: list[dict[str, Any]],
    baseline_cases: Optional[list[dict[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter out stored heuristic rules that degrade offline replay accuracy on ground-truth fixtures."""
    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for row in rows:
        impact = evaluate_heuristic_replay_impact(row, baseline_cases=baseline_cases)
        if impact["accepted"]:
            kept.append(row)
        else:
            rejected.append({**row, "replayValidation": impact})
    return kept, rejected
