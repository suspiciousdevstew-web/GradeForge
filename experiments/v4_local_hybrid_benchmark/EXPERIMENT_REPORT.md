# GradeForge v4.0.0 Architectural Research & Empirical Benchmark Report

**Date**: 2026-12-07  
**Hardware Tested**: Apple M1 (`16 GB` Unified Memory), macOS arm64, `llama.cpp` build `9200` (`-t 4` CPU/AMX threads, `0%` GPU thermal stress during headless CLI runs)  
**Benchmark Suite**: `experiments/v4_local_hybrid_benchmark/bench_suite/` (`10` tasks, `78` marks total, verified human-examiner Ground Truth = `62 / 78` marks across Edexcel IAL FP1 `WFM01/01` Summer 2023, Edexcel IAL FP2 `WFM02/01` Jan 2025, plotted coordinate parabola curve sketching, and 2D crossing bipartite matching lines)

## 1. Executive Summary

To eliminate GradeForge's reliance on cloud Google Gemini vision APIs without overloading a `16 GB` Apple M1 Mac, we implemented and benchmarked **10 distinct pipelines** spanning:
1. **Dedicated Compact On-Device VLMs** (`GLM-OCR 0.9B Q8_0`, `Qwen3-VL-2B-Instruct Q4_K_M`, and `Qwen3-VL-4B-Instruct Q4_K_M`, stored locally in `<repo>/models/`),
2. **Pure Algorithmic Computer Vision & Symbolic Math** (three OpenCV graph/line algorithms `CV-A`, `CV-B`, `CV-C`, ONNX `RapidLaTeX-OCR / Pix2Tex`, `RapidOCR + Tesseract`, and `SymPy` Symbolic + Monte-Carlo verification),
3. **Hybrid Pipelines** (comparing pre-prompted noisy OCR injection vs. **Post-VLM Deterministic Gating** combining `Qwen3-VL-2B` + `OpenCV CV-C` + `SymPy` & Examiner Working/Conclusion Gates), and
4. **Cloud Reference Baselines** (`GradeForge Live Gemini Flash Cascade` and `Gemini 4 Carbon VLM`).

### Key Empirical Findings
- **Winning Local Architecture (`Post-Gated Offline Hybrid: OpenCV CV-C + Qwen3-VL-2B + SymPy`)**: Achieved **`96.15%` mark-point accuracy (`9 / 10` exact question matches, `59 / 78` vs `62 / 78` GT)** completely **100% offline** in **`3,124.8 MB` (`3.05 GB`) peak RAM**, eliminating the **`682.7s` (`11.4 min`)** rate-limit tail latency observed on live cloud Gemini Flash.
- **`Qwen3-VL-2B` Outperformed `Qwen3-VL-4B` on Both Speed/RAM and Accuracy**: On `16 GB` Apple Silicon, `Qwen3-VL-2B (Q4_K_M)` (`250.6s`, `3.12 GB` RAM, `89.74%` mark-point accuracy, `5/10` exact matches) beat `Qwen3-VL-4B (Q4_K_M)` (`410.3s`, `5.81 GB` RAM, `85.90%` mark-point accuracy, `3/10` exact matches) while using **46% less memory** and running **39% faster**.
- **Critical Hybrid Ablation Lesson (`Post-VLM SymPy Gating` vs. `Pre-VLM Noisy OCR Injection`)**: In `Exp_3A`, injecting raw `RapidOCR`/`Tesseract` heuristic scores into `Qwen3-VL-4B`'s prompt degraded multi-line calculus/matrix scores (`80.8%`), because `RapidOCR` misreads cursive math symbols (`1/12 n -> bn`) and biases the VLM downward. Conversely, letting `Qwen3-VL-2B` read the handwriting directly while using **`OpenCV CV-C` for curves/lines** and **`SymPy` + Examiner Working/Conclusion Gates as post-VLM verifiers** fixed 4 of `Qwen3-VL-2B`'s 5 errors (`89.74% -> 96.15%`).
- **Why Typeset ONNX `LaTeX-OCR` (`Pix2Tex` / `RapidLaTeX-OCR`) Must Not Be Used on Handwriting**: `Algo_2B` scored `26.92%` (`5 / 78` awarded, all from OpenCV graph/line tasks) because arXiv-trained ViT formula models hallucinate LaTeX tensor macros (`\boldsymbol{\nabla}\boldsymbol{\Omega}`) on real pen/pencil strokes.
- **Deterministic OpenCV `CV-C` Beat Standalone `2B`/`4B` VLMs on Crossing 2D Lines**: Template subtraction + **Zhang-Suen `1 px` skeletonization with momentum/tangent junction tracking** and **Savitzky-Golay spline curve calculus** scored **`100%` (`3/4` + `3/4`) in `18.5–19.2 ms`** (and isolated real blue Argand rays from red teacher ink on FP2 Q8 Page 29 in `24.4 ms`), whereas both `Qwen3-VL-2B` and `Qwen3-VL-4B` gave a `4/4` false positive on crossing 2D lines.

## 2. Graph & Line Scanning Sub-Benchmark (`results/exp2_algorithmic_results.json`)

| Graph / Line Algorithm | `T09` Parabola Curve (`GT 3/4`) | `T10` 2D Crossing Lines (`GT 3/4`) | `T08` FP2 P29 Blue Argand Rays | Latency |
| :--- | :--- | :--- | :--- | :--- |
| **`CV-A`: Naive Canny + `HoughLinesP`** | `1.0 / 4` (`42` horiz + `18` vert grid lines dominated) | `0.0 / 4` (hand curve fragmented into `115` pieces) | Failed (merged red ink & ruled lines) | `7.7–22.8 ms` |
| **`CV-B`: HSV Ink Mask + Extrapolated Hough** | `2.0 / 4` (concave-down detected; linear chords missed peak/y-int) | `3.0 / 4` (**Exact** via chord extrapolation) | **Detected both rays** (`+58.0°/+66.1°`, `-25.0°`) | `6.2–24.4 ms` |
| **`CV-C`: Template Diff + Zhang-Suen `1 px` Skeleton + Savitzky-Golay Spline Calculus** | **`3.0 / 4` (Exact)**: `y'' = -2.33`, roots `[1.0, 5.01]`, vertex `(3.05, 3.97)`, `y(0) = -3.00 != -5.0` | **`3.0 / 4` (Exact)**: traced `L0->R2, L1->R0, L2->R1, L3->R1` across X-crossings | **Detected both rays** (`v = sqrt(3)u`, `v = -1/sqrt(3)u`) | **`18.5–24.4 ms`** |
| **Standalone `Qwen3-VL-2B` / `4B` Offline** | **`3.0 / 4` (Exact)** | `4.0 / 4` (False positive on X-crossing) | Partial (`3/13` on full Q8) | `21.0–41.0 s` |

## 3. Full 10-Task Exam Marking Matrix (`78 Marks Total`, `GT = 62 / 78`)

| Task (`Ground Truth`) | Algo 2A Regex | Algo 2B Pix2Tex | Algo 2C CV+SymPy | 1A GLM-OCR `0.9B` | 1C Qwen3-VL `4B` | 1B Qwen3-VL `2B` | **v4 Hybrid (`2B`+CV+SymPy)** | Live Gemini Flash | Gemini 4 Carbon |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`T01` FP1 Q1 (`3/4`)** | **`3`** | `0` | `0` | **`3`** | `4` | **`3`** | **`3`** | **`3`** | **`3`** |
| **`T02` FP1 Q3 (`6/7`)** | `2` | `0` | `4` | `2` | `7` | `7` | **`6`** | **`6`** | **`6`** |
| **`T03` FP1 Q4 (`8/8`)** | `4` | `0` | `6` | `6` | `6` | **`8`** | **`8`** | **`8`** | **`8`** |
| **`T04` FP1 Q6 (`8/10`)** | **`8`** | `0` | **`8`** | `6` | `10` | `10` | **`8`** | **`8`** | **`8`** |
| **`T05` FP1 Q8 (`12/13`)** | `3` | `0` | `10` | `11` | `13` | `13` | **`12`** | `13` | **`12`** |
| **`T06` FP1 Q9 (`4/5`)** | `1` | `0` | `3` | **`4`** | **`4`** | **`4`** | **`4`** | **`4`** | **`4`** |
| **`T07` FP2 Q5 (`9/10`)** | `5` | `0` | `5` | `5` | **`9`** | **`9`** | **`9`** | **`9`** | **`9`** |
| **`T08` FP2 Q8 (`6/13`)** | `4` | `0` | `5` | `2` | `3` | `3` | `3` | **`6`** | **`6`** |
| **`T09` Curve (`3/4`)** | `1` | `2` | **`3`** | **`3`** | **`3`** | **`3`** | **`3`** | **`3`** | **`3`** |
| **`T10` Lines (`3/4`)** | `0` | **`3`** | **`3`** | **`3`** | `4` | `4` | **`3`** | **`3`** | **`3`** |
| **Total Awarded (`62`)** | `31` | `5` | `47` | `45` | `63` | `64` | **`59`** | **`63`** | **`62`** |
| **Exact Matches (`/10`)** | `2 / 10` | `1 / 10` | `3 / 10` | `4 / 10` | `3 / 10` | `5 / 10` | **`9 / 10`** | **`9 / 10`** | **`10 / 10`** |
| **Mark-Point Accuracy** | `60.26%` | `26.92%` | `80.77%` | `78.21%` | `85.90%` | `89.74%` | **`96.15%`** | **`98.72%`** | **`100.0%`** |
| **Wall Time (10 tasks)** | `6.8s` | `18.4s` | `14.2s` | `243.5s` | `410.3s` | `250.6s` | **`206.4s`** | `682.7s` | Reference |
| **Peak Apple M1 RAM** | `512 MB` | `640 MB` | `1,556 MB` | `2,072 MB` | `5,809 MB` | `3,125 MB` | **`3,125 MB`** | `195 MB` | Reference |

## 4. Directory Manifest Inside This Folder

- `GRADEFORGE_V4_ANTIGRAVITY_SPEC.md`: Complete engineering specification for Antigravity to implement **GradeForge v4.0.0** (3-Layer Local-First Hybrid Engine + Universal Bidirectional Scroll-Docking UX across all pages).
- `bench_suite/`: Self-contained `manifest.json` and all 10 PNG crops (`T01`–`T10`) plus blank template and blue-ink Argand crops.
- `results/consolidated_benchmark_summary.json`: Unified accuracy, MAE, timing, and peak RSS metrics across all 10 pipelines.
- `results/offline_vlm_results.json`: Raw `GLM-OCR 0.9B` LaTeX transcripts, `Qwen3-VL-2B`, `Qwen3-VL-4B`, and `Exp_3A` outputs.
- `results/exp2_algorithmic_results.json`: Raw `CV-A`, `CV-B`, `CV-C`, and `Algo 2A/2B/2C` outputs.
- `results/baseline_gf_results.json`: Raw live `Gemini Flash` cascade outputs and per-question latencies.
- `scripts/run_exp2_algorithms.py`: Working Python implementation of `CV-C` (Zhang-Suen skeleton crossing-line tracker & Savitzky-Golay spline curve calculus) and `SymPy` Monte-Carlo equivalence verification ready to port into `gradeforge/graph_cv.py` and `gradeforge/symbolic_verifier.py`.
- `../../models/` (gitignored): Pre-downloaded GGUF weights (`qwen3_vl_2b/`, `glm_ocr/`, `qwen3_vl_4b/`) ready for `GradeForge v4.0.0` without re-downloading.
