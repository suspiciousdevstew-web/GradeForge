# GradeForge — AI Paper Marking Workbench

[![CI](https://github.com/suspiciousdevstew-web/GradeForge/actions/workflows/ci.yml/badge.svg)](https://github.com/suspiciousdevstew-web/GradeForge/actions/workflows/ci.yml)
[![Release v6.1.1](https://img.shields.io/badge/release-v6.1.1-007AFF.svg)](https://github.com/suspiciousdevstew-web/GradeForge/releases/tag/v6.1.1)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm_Noncommercial_1.0.0-blue.svg)](./LICENSE)

## Download macOS App

- **Direct sealed macOS installer (`.dmg`, Apple Silicon / arm64)**: [`GradeForge-6.1.1.dmg`](https://github.com/suspiciousdevstew-web/GradeForge/releases/download/v6.1.1/GradeForge-6.1.1.dmg). See the GitHub release for the verified SHA-256 digest.
- **macOS compatibility**: built and smoke-tested on Apple Silicon with macOS 27.0. Intel Macs are not supported by this DMG. This build has an ad-hoc signature and is not notarized, so macOS may show a first-launch warning.
- **All Releases**: [github.com/suspiciousdevstew-web/GradeForge/releases](https://github.com/suspiciousdevstew-web/GradeForge/releases)
- **Version Release Notes & Download Issues**: [Release Issues (`v3.2.0` → `v6.1.1`)](https://github.com/suspiciousdevstew-web/GradeForge/issues?q=label%3Arelease)

GradeForge marks scanned or typed student exam scripts against an uploaded mark scheme — or **autonomously synthesizes an exam-board atomic mark scheme (`M1` / `dM1` / `A1` / `B1`)** when the Mark Scheme is omitted, guided by official Edexcel/CAIE/AP/IB rules and optional uploaded Marker Guidelines PDFs. It OCRs handwritten and printed pages on-device, grades each point with your chosen AI provider plus deterministic checks (SymPy maths equivalence, OpenCV graph checks, examiner gates), and presents an Apple HIG spatial side-by-side review workbench with semantic Apple annotations, light/dark appearance with dark-mode scanned script smart-invert, dynamic macOS accents, live text size & vibrance controls, bilingual **English / 简体中文** UI, and one-click PDF / Word / HTML export.

## What's New in `v6.1.1` — Multi-Paper Autonomous Batch Marking, Teacher Review Bookmarks & Quick Scroll

- **Smart Multi-Paper Batch Marking**: When no Mark Scheme or Blank Question Paper is uploaded, `run_batch_marking()` now pre-extracts each script once (parallelized), fingerprints printed paper codes/years/sessions/stems, clusters distinct exams, and synthesizes one autonomous mark scheme per distinct assessment — while homogeneous class batches still share a single rubric. Adds `Total Marks` & optional `Blank Question Paper` inputs, safer serial concurrency for `gemini`/`vsapi` gateways, mixed-`maxMarks`-safe class summary math, and aligns the UI default reasoning effort to **`medium`** (`microModerationMode="auto_uncertain"`).
- **Close / New Batch Workflow**: Auto-collapses the batch upload panel on completion, adds **Show/Hide Upload**, **New Batch**, **Reset**, and circular **Close (`×`)** controls on Batch results, **← Batch Results** when inspecting a student paper (with full `activeHistoryId` session hydration), and live background batch progress in the persistent session bar.
- **Restored Teacher "Save for Review" Controls**: Supports both question-level and point-level bookmark toggling (`POST` / `DELETE /api/reviews`) with in-place UI updates across every collapsed/expanded question card header, card drawer, Marking Ledger row, and **all** atomic mark-point rows, plus a **Saved Review** count pill in the review toolbar and auto-scroll-to-question when reopening saved items.
- **Floating Review Scroll Controls**: Adds a bottom-right **Scroll to Top / Bottom** pill (`#reviewScrollFab`) on the Review page synchronized across both `#spatialViewport` and `window` (compositor-clean, zero `backdrop-filter`, dark-mode ready, print-hidden).
- **UI & Engine Refinements**: Event delegation + DOM signature caching on batch results and saved review queues, `content-visibility: auto` on batch table rows, and rAF-coalesced passive scroll edge dimming.

## Included from `v6.1.0` — 94.64% 43-Paper Accuracy & Embedded Neural Verification

Verified across **all 43 / 43 real scanned exam & custom homework scripts** (`3,861` marks, `17` unique official Mark Scheme PDFs, `17` distinct student handwritings) against the calibrated Blind Gemini Pro reference (`mean |Gemini − Human GT| = 2.50m`), with **`0 / 43` errors**, **`0 / 43` fallback warnings**, and **`0 / 43` max-mark parse mismatches**:

- **Full 43 / 43 corpus (`v6.0.0 → v6.1.0`)**: **`91.69% → 94.64%`** (**`+2.95 pp`**, `sum |Δ|: 321.0m → 207.0m`, `MAE: 7.47m → 4.81m`, `±3: 20 → 25/43`, `±5: 22 → 30/43`, `Mark-Pt Acc: 87.18%`, `Pearson r = 0.8549`).
- **Official 22 & Custom HW 21**: Official single-series reached **`95.36%`** (`MAE 3.23m`, `CAIE 9701: 96.25%`, `WMA13 P3: 95.44%`); compiled mixed-series homework reached **`94.17%`** (`MAE 6.48m`, `WME02 M2: 95.11%`).
- **24-paper apples-to-apples (`v5.6.0 → v6.0.0 → v6.1.0`)**: **`74.21% → 92.53% → 95.53%`** (`Official 16: 95.50%`, `Custom HW 8: 95.57%`).
- **Embedded Neural Verification & Reliability**:
  - **`CheckmarkNet-v2`** (`stroke_classifier.py`): 15-feature L2=0.50 calibrated stroke-topology classifier (`LOSO ROC-AUC = 0.8125`, `100.0%` checkmark/diagram preservation, `0 FP` at `P ≥ 0.65`) eliminating legacy strikethrough false positives.
  - **`AuditRouterNet`** (`escalation_scorer.py`): `14 → 16 → 1` MLP escalation router (`LOSO ROC-AUC = 0.9220` vs `0.5197` legacy, `Recall@Top-6 = 63.4%` vs `26.6%`) powering scaled Pass-2 Senior Moderator budgets (`high` effort, `≤3` items/batch, up to 6 visual recovery pages).
  - **Positive-marking calibration, JSON repair & OCR resilience**: real Edexcel/CAIE positive-marking & Cross-Subpart OCR Label Swap Rescue (`2B ↔ 2C`), inner `pointLedger` JSON repair & sequential flat-fallback allocation, and Stage-0 OCR 3-attempt transient retry + 1-page split recovery.
- **License**: fully aligned to the **PolyForm Noncommercial License 1.0.0** (`PolyForm-Noncommercial-1.0.0`, [LICENSE](./LICENSE)).

See the complete anonymized methodology, neural cross-validation metrics, 8-paper ablation, and 43-paper tables in [**`docs/V6_ACCURACY_BENCHMARK.md`**](docs/V6_ACCURACY_BENCHMARK.md).

## Included from `v6.0.1` — 60/120 FPS Smooth UI & Compositor Overhaul

- **Native WebKit threaded scrolling**: overhauled `ScrollDockController` with dynamic non-passive `wheel`/`touchmove` listener binding (`syncListeners()`), event-driven layout caching, zero `getComputedStyle` wheel walks, single read/write scroll updates, and native interior pass-through.
- **GPU compositor overhaul**: removed redundant `backdrop-filter` layers (`.persistent-session-bar`, `.modal-backdrop`, `.toast`, `.spatial-toolbar`, closed popover), `mix-blend-mode: multiply` readbacks, 150+ permanent `will-change` CALayers, and post-boot splash SVG/blur layers; added gap-bounded incremental SVG connector reuse (`_connMap`), GPU-cached dark-scan filters, and `content-visibility: auto` on ledger/history rows.
- **Zero-reflow-loop interactions**: instant-layout GPU card glide with lazy collapsed drawers, single-pass memoized KaTeX/Markdown rendering (`_richTextCache`), event delegation on `#resultPanel`, in-place toggles/score overrides, and signature-guarded status/history/model updates plus `vendor/` asset caching.
- **Accuracy & license refinements**: added calibrated monochrome checkmark vs strikethrough classification (`CheckmarkNet-v2`, `stroke_classifier.py`), risk-aware escalation routing (`AuditRouterNet`, `escalation_scorer.py`), and aligned repository headers under `PolyForm-Noncommercial-1.0.0`.

## What's New in `v6.0.0` — 43-Paper Accuracy Benchmark & Architecture

Tested across **43 real scanned exam & custom homework scripts** (`3,861` marks, `17` unique official Mark Scheme PDFs, `17` distinct student handwritings) against a calibrated Blind Gemini Pro benchmark (`mean |Gemini − Human GT| = 2.50m`):

- **24-paper apples-to-apples (`v5.6.0 → v6.0.0`)**: **`74.21% → 92.53%`** (**`+18.32 pp`**); compiled mixed-series homework leaped **`51.14% → 93.04%`** (**`+41.90 pp`**); official single-series reached **`92.16%`** (`CAIE 9701` Chemistry: **`96.88%`**, `MAE 1.88m`).
- **Full 43 / 43 corpus**: **`91.69%`** overall paper accuracy (**`0 / 43`** runtime errors, **`0 / 43`** max-mark parse mismatches, **`17 / 17`** unique MS PDFs exact, **`20 / 43`** scripts within `±3` marks, **`76.3%`** exact sub-question match across `692` official sub-questions).
- **Key upgrades**: dedicated compiled mixed-series MS parser (`rubric_compiled.py`) with stacked-row/trailing-total splitting; versioned rubric cache (`6.0.0-r3`); single-PDF order guard, `.Q#` banner hijack fix & skewed-page 1-to-1 sandwich inference; ink-verified visual blank recovery; monochrome teacher checkmark (`✓`) vs strikethrough separation; optional parenthesized Edexcel unit filtering; math/vector double-count exemption; SymPy numeric-bound sanity checks; transient backoff & omitted-row retry (`gen_retry.py`); and A/B-validated defaults (`reasoningEffort="medium"`, `microModerationMode="auto_uncertain"`).

See the full anonymized experiment write-up, root-cause taxonomy, and 43-paper tables in [**`docs/V6_ACCURACY_BENCHMARK.md`**](docs/V6_ACCURACY_BENCHMARK.md).

## First-Launch Welcome & API Setup Guide

When opening the desktop app for the first time, a built-in 3-step Apple setup assistant guides you through:

1. **Privacy & Hybrid Vision Overview** — handwriting, formulas, graphs, and organic structures are processed locally on your Mac.
2. **Connect Your AI Engine** — choose DeepSeek, Google Gemini, Moonshot Kimi, OpenAI, Anthropic Claude (keys are stored in your local macOS Keychain, never bundled), or **Offline Apple Silicon VLM**.
3. **3-Step Marking Walkthrough** — attach a Student Paper and optional Mark Scheme / Question Paper / Marker Guidelines PDF (or open a sample paper), click **Start Marking**, review semantic highlights, and export PDF/DOCX reports.

## Local Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
make run            # → http://127.0.0.1:3000   (or double-click start_gradeforge.command)
```

| Command        | What it does                                                         |
| -------------- | -------------------------------------------------------------------- |
| `make run`     | Start the web UI                                                     |
| `make test`    | Run the test suite against an isolated temp data directory          |
| `make lint`    | Ruff correctness checks (`pip install -r requirements-dev.txt`)      |
| `make app`     | Build `build/macos/GradeForge.app`                                   |
| `make pkg`     | Build the app + versioned `.pkg` into `dist/` and install it         |

## Building a Sealed Shareable macOS DMG

To distribute GradeForge to testers **without exposing source code or developer API configurations**, build a sealed native bundle:

```bash
.venv/bin/python3 packaging/build_macos_app.py \
  --shareable \
  --create-dmg \
  --dmg-output ~/Desktop/GradeForge.dmg
```

Shareable builds:
- Strip developer API keys, `.env*`, and `data/` configs and isolate tester Keychain credentials under `app.gradeforge.workbench.secrets` (`~/Library/Application Support/GradeForgeApp`).
- Compile Python & first-party UI source into an encrypted ChaCha20 Mach-O extension (`_gf_vault.so`), disable WebKit Inspector & OpenAPI docs, and enforce an ephemeral per-launch WebView session seal.

## Supported AI Providers

Configured locally from the first-launch assistant or the **API & Engine** view: DeepSeek, Google Gemini, Moonshot Kimi, OpenAI, Anthropic Claude, an OpenAI *Responses* gateway (`vsapi`), any OpenAI-compatible endpoint, and offline **on-device VLMs** (`llama-server`). For a CC Switch Responses gateway, choose **ChatGPT via CC Switch**, then use **Sync CC Switch** to copy its active endpoint and credential into GradeForge's secure local storage. Available models are discovered from that endpoint's `/models` route and cached locally. See `.env.example` for optional environment overrides.

## Repository Layout

```
gradeforge/          Python package (FastAPI backend, marking pipeline, reports)
ui/                  Modular Apple HIG web workbench (index.html, SF Symbols, KaTeX)
tests/               unittest suite (runs against an isolated temp GRADEFORGE_DATA_DIR)
samples/             Built-in demo papers
assets/              App icon + bundled Tesseract English model
packaging/           macOS app builder, encrypted vault compiler, & Swift WKWebView shell
benchmarks/          Ground-truth exam suite & results
experiments/         Benchmark notes & scripts for the local hybrid engine
docs/                Architecture & legacy history notes
run.py               Entry point (web UI by default, --status, --no-browser, --require-auth)
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how a paper flows through the pipeline.

## License

Copyright (C) 2026 Kairui Su (苏恺瑞). Licensed under the **PolyForm Noncommercial License 1.0.0** (`PolyForm-Noncommercial-1.0.0`, [LICENSE](./LICENSE)).
