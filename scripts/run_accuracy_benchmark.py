#!/usr/bin/env python3
# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from gradeforge.benchmark import (
    SUPPORTED_BENCHMARK_OCR_MODES,
    BenchmarkSetup,
    format_benchmark_markdown_report,
    run_accuracy_benchmark,
)
from gradeforge.extraction import UploadedDocument, combine_documents, extract_document
from gradeforge.rubric import parse_rubric

_OCR_SHORT_LABELS = {
    "on_device_hybrid_vlm": "OnDeviceHybridVLM",
    "hybrid_multimodal": "OnDeviceHybridVLM",
    "on_device_ensemble_cv": "OnDeviceMultiOCR+CV",
    "ocr_text_only": "1DTextOCR",
    "cloud_multimodal": "CloudImages",
}


def _build_entry_template(student_pdf: Path, ms_pdf: Path, max_marks: float) -> dict:
    ms_doc = extract_document(
        UploadedDocument(
            role="mark_scheme",
            file_name=ms_pdf.name,
            content_type="application/pdf" if ms_pdf.suffix.lower() == ".pdf" else "text/plain",
            data=ms_pdf.read_bytes(),
        )
    )
    combined = combine_documents([ms_doc], "mark_scheme", "Mark Scheme")
    rubric = parse_rubric(combined.text if combined else ms_doc.text, max_marks=max_marks)
    gt_questions = {
        item.questionNumber: {"awarded": 0.0, "max": float(item.maxQuestionMarks)}
        for item in rubric
    }
    return {
        "id": student_pdf.stem.upper().replace(" ", "_"),
        "title": student_pdf.stem,
        "subject": "Mathematics",
        "examBoard": "auto",
        "studentFiles": [str(student_pdf)],
        "markSchemeFiles": [str(ms_pdf)],
        "maxMarks": max_marks,
        "groundTruthTotal": 0.0,
        "groundTruthQuestions": gt_questions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run GradeForge per-question marking accuracy & token-savings benchmark across Model × On-Device/Cloud OCR setups."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=ROOT_DIR / "benchmarks" / "ground_truth_suite.json",
        help="Path to human-marked ground-truth benchmark manifest JSON.",
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=["deepseek:deepseek-flash"],
        help="Model identifiers to benchmark (e.g. deepseek:deepseek-flash local_vlm:qwen3-vl-2b).",
    )
    parser.add_argument(
        "--ocr-modes",
        nargs="+",
        default=["on_device_hybrid_vlm"],
        choices=list(SUPPORTED_BENCHMARK_OCR_MODES),
        help="OCR/Vision pipeline modes to evaluate for each model.",
    )
    parser.add_argument("--double-pass", action="store_true", help="Enable Senior Moderator Pass 2 during benchmark.")
    parser.add_argument("--scripts", nargs="*", default=None, help="Optional subset of script IDs to evaluate.")
    parser.add_argument("--limit", type=int, default=None, help="Optional max number of scripts to run.")
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT_DIR / "benchmarks" / "results" / "latest_benchmark.json",
        help="Output JSON report path (a matching .md summary is also written alongside).",
    )
    parser.add_argument(
        "--init-entry",
        nargs=2,
        metavar=("STUDENT_FILE", "MARK_SCHEME_FILE"),
        help="Parse a mark scheme and print a ready-to-fill per-question ground-truth JSON entry for a script you marked.",
    )
    parser.add_argument("--max-marks", type=float, default=100.0, help="Total marks when using --init-entry.")
    args = parser.parse_args()

    if args.init_entry:
        s_path = Path(args.init_entry[0]).expanduser().resolve()
        m_path = Path(args.init_entry[1]).expanduser().resolve()
        tpl = _build_entry_template(s_path, m_path, args.max_marks)
        print(json.dumps(tpl, indent=2, ensure_ascii=False))
        return 0

    setups: list[BenchmarkSetup] = []
    for mod in args.models:
        for ocr_mode in args.ocr_modes:
            short_ocr = _OCR_SHORT_LABELS.get(ocr_mode, ocr_mode)
            mod_tag = mod.split(":", 1)[-1]
            pass_tag = "+Mod2" if args.double_pass else ""
            setups.append(
                BenchmarkSetup(
                    name=f"{mod_tag} ({short_ocr}{pass_tag})",
                    model=mod,
                    ocr_mode=ocr_mode,
                    enable_double_pass=args.double_pass,
                )
            )

    out_json = args.out.expanduser().resolve()
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md = out_json.with_suffix(".md")

    def _save_ckpt(rep: dict) -> None:
        out_json.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        out_md.write_text(format_benchmark_markdown_report(rep), encoding="utf-8")

    report = run_accuracy_benchmark(
        manifest_path=args.manifest,
        setups=setups,
        script_ids=set(args.scripts) if args.scripts else None,
        limit_scripts=args.limit,
        progress_fn=lambda msg: print(msg, flush=True),
        checkpoint_fn=_save_ckpt,
    )
    _save_ckpt(report)
    md_text = format_benchmark_markdown_report(report)

    print("\n" + md_text)
    print(f"Saved JSON benchmark report -> {out_json}")
    print(f"Saved Markdown benchmark table -> {out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
