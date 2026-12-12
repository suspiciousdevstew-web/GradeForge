# GradeForge v4.0.0 — Local-First Hybrid VLM + CV/SymPy Experiment Archive

Saved progress archive for the **GradeForge v4.0.0** architectural benchmark on Apple M1 (`16 GB` unified memory, thermal-safe `-t 4`) and the master engineering specification for **Antigravity**.

## Directory Layout

- `EXPERIMENT_REPORT.md` — Full empirical comparison across 10 pipelines (`78` marks across Edexcel IAL FP1 `WFM01/01`, FP2 `WFM02/01`, 2D curve sketching, and crossing-line matching), including memory/latency profiling and post-VLM vs. pre-VLM ablation analysis.
- `GRADEFORGE_V4_ANTIGRAVITY_SPEC.md` — Master implementation specification for Antigravity to build **GradeForge v4.0.0** (3-Layer Local-First Hybrid Engine + Universal Bidirectional `ScrollDockController` UX across all views).
- `bench_suite/` — All 13 cropped benchmark PNG tasks (`T01`–`T10`, including blank template & Argand ray sub-crops) and normalized `manifest.json`.
- `results/`
  - `consolidated_benchmark_summary.json` — Clean machine-readable scoreboard across all 10 pipelines and the `CV-A` / `CV-B` / `CV-C` graph sub-benchmark.
  - `offline_vlm_results.json` — Per-task raw outputs, latencies, and scores for `GLM-OCR 0.9B`, `Qwen3-VL-2B (Q4_K_M)`, `Qwen3-VL-4B (Q4_K_M)`, and `Exp_3A`/`Exp_3B` hybrids.
  - `exp2_algorithmic_results.json` — Per-task outputs and millisecond timings for `CV-A`, `CV-B`, `CV-C`, and `Algo 2A`/`2B`/`2C`.
  - `baseline_gf_results.json` — Live GradeForge `v3.6.0` `gemini-3.8-flash` cascade baseline timings and scores.
- `scripts/`
  - `build_benchmark_suite.py` — Generates `bench_suite/` crops and synthetic curve/crossing-line ground-truth tasks.
  - `run_exp2_algorithms.py` — Reference implementations of `CV-A`, `CV-B`, `CV-C` (template subtraction + Zhang-Suen `1 px` skeleton tangent tracker + Savitzky-Golay spline calculus), and `SymPy` symbolic verification.
  - `fetch_vlm_weights.py` & `download_models.py` — ModelScope CDN GGUF fetchers for `GLM-OCR`, `Qwen3-VL-2B`, and `Qwen3-VL-4B`.
  - `setup_bench.py` — Isolated benchmark virtualenv bootstrapper.

## Pre-Downloaded Local GGUF Weights (Gitignored at `<repo>/models/`)

- `models/qwen3_vl_2b/` — `Qwen3VL-2B-Instruct-Q4_K_M.gguf` (`1,056.1 MB`) + `mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf` (`424.4 MB`) *(v4.0.0 Default)*
- `models/glm_ocr/` — `GLM-OCR-Q8_0.gguf` (`906.4 MB`) + `mmproj-GLM-OCR-Q8_0.gguf` (`462.0 MB`) *(Fast OCR Tier)*
- `models/qwen3_vl_4b/` — `Qwen3VL-4B-Instruct-Q4_K_M.gguf` (`2,381.6 MB`) + `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf` (`432.9 MB`) *(Heavy Local Tier)*
