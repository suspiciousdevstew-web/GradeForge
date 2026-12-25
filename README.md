# GradeForge — AI Paper Marking Workbench

[![CI](https://github.com/suspiciousdevstew-web/GradeForge/actions/workflows/ci.yml/badge.svg)](https://github.com/suspiciousdevstew-web/GradeForge/actions/workflows/ci.yml)
[![Release v7.0.0](https://img.shields.io/badge/release-v7.0.0_(Final)-007AFF.svg)](https://github.com/suspiciousdevstew-web/GradeForge/releases/tag/v7.0.0)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm_Noncommercial_1.0.0-blue.svg)](./LICENSE)

**Mark scanned or typed exam papers in minutes — with official exam-board precision, smart history search, and publication-grade PDF reports.**

GradeForge is a macOS desktop workbench built for teachers, tutors, and educators. Drop in a student paper and an optional mark scheme (or let GradeForge synthesize an atomic `M1` / `dM1` / `A1` / `B1` mark scheme automatically). GradeForge reads handwritten and printed pages on-device, verifies math and diagrams deterministically, explains every awarded and lost mark side-by-side, and exports clean official PDF transcripts and annotated scripts.

> **Project Status — Final Release (`v7.0.0`):** `v7.0.0` is the final release of GradeForge, concluding active feature development of this project. The repository and pre-packaged self-contained macOS `.dmg` installer remain available as a complete, standalone release.

## Download for macOS

- **Direct installer (`.dmg`, Apple Silicon / arm64)**: [`GradeForge-7.0.0.dmg`](https://github.com/suspiciousdevstew-web/GradeForge/releases/download/v7.0.0/GradeForge-7.0.0.dmg) *(see the release page for the verified SHA-256 checksum)*
- **All Releases**: [github.com/suspiciousdevstew-web/GradeForge/releases](https://github.com/suspiciousdevstew-web/GradeForge/releases)
- **Download & Release Notes Issues**: [Release Issues (`v3.2.0` → `v7.0.0`)](https://github.com/suspiciousdevstew-web/GradeForge/issues?q=label%3Arelease)
- **Compatibility**: Apple Silicon Macs (`arm64`, built and smoke-tested on macOS 27.0). Intel Macs are not supported by this DMG. Because this build is ad-hoc signed and not notarized, macOS may show a first-launch confirmation — right-click `GradeForge.app` → **Open** (or allow it in **System Settings → Privacy & Security**).

## Quick Start (3 Steps)

1. **Install & Open**: Drag `GradeForge.app` from `GradeForge-7.0.0.dmg` into **Applications** and open it. **Zero extra setup required** — all on-device OCR engines (`Apple Vision`, `RapidOCR PP-OCRv4 ONNX`, `Tesseract` with `eng` / `chi_sim` / `osd`), `PyMuPDF`, `OpenCV`, `SymPy`, TLS certificates, offline KaTeX UI, and the `llama-server` Metal runtime are packed directly inside `GradeForge.app` so you can start using it immediately after download.
2. **Connect Your AI Engine**: On first launch, the built-in 3-step setup guide helps you choose a provider (DeepSeek, Google Gemini, Moonshot Kimi, OpenAI, Anthropic Claude, ChatGPT via CC Switch, or **Offline Apple Silicon VLM**). Your API keys stay strictly inside your local macOS Keychain.
3. **Mark, Review & Export**: Upload a Student Paper and an optional Mark Scheme, Blank Question Paper, or Marker Guidelines PDF, click **Start Marking**, inspect highlighted feedback side-by-side, bookmark questions for review, and export an **Annotated PDF**, **Official Transcript PDF**, **DOCX**, or **HTML** report.

## Key Features

- **Smart Paper Metadata Extraction (`v6.2.0`)**: Automatically reads **Paper Code**, **Student Name**, **Exam Board**, **Subject**, **Exam Session**, and **Upload Date** from scanned cover sheets (`Surname` / `Other names`, headers, candidate boxes) and filenames of both the student paper and mark scheme — with optional lightweight AI refinement when cover text is unclear.
- **Smart Algorithmic History Search (`v6.2.0`)**: Instantly locate past scripts with weighted **BM25F** relevance ranking, **Damerau-Levenshtein** typo tolerance (`chemisty`, `wma31`), domain synonym expansion (`pearson p3` ↔ `Edexcel WMA13/01`, `cambridge cs` ↔ `CAIE 9618/12`, bilingual `化学` ↔ `Chemistry`), natural date tokens (`today`, `yesterday`, `this week`, `2025-05`), and structured filters (`board:edexcel`, `code:WMA13`, `grade:A`, `score>=80`, `needs-review`).
- **Official PDF & Portrait Transcript Reports (`v6.2.0`)**: Choose between two institutional formats:
  - **Annotated Script PDF (Landscape A4)**: Highlighted scanned pages side-by-side with Bezier connector curves, an enriched **Page 1 Official Examination Dossier**, crisp vector attainment bars, running masthead, `Page X of Y` running footers, and a unique document verification reference ID.
  - **Official Transcript PDF (Portrait A4)**: A formal exam-board Statement of Marks with Candidate & Paper Code grid, Mark-Type (`M` / `A` / `B`) attainment bars, paginated Question Ledger, Lost-Mark Recovery Plan, Examiner Narrative, and Moderation Sign-Off block.
- **Autonomous Mark Scheme Synthesis**: When no Mark Scheme is provided, GradeForge infers question structure, mark budgets, and atomic criteria (`M1` / `dM1` / `A1` / `B1`), guided by Edexcel, CAIE, AP, and IB rules and optional Marker Guidelines PDFs.
- **Multi-Paper Batch Marking**: Upload a whole class (or mixed-paper ZIP archive). GradeForge automatically clusters distinct exams, generates one rubric per paper, grades every student, and exports a class summary CSV + ZIP of individual reports.
- **Teacher Review Queue & Apple-Style Workbench**: Bookmark questions or individual mark points for follow-up (`Save for Review`), toggle Light / Dark appearance with **smart-invert scanned scripts** in dark mode, customize macOS accent colors / interface size / highlight intensity, navigate long papers with the floating Top/Bottom scroll control, and switch seamlessly between **English** and **简体中文**.

## Supported Exam Boards & AI Providers

- **Exam Boards & Formats**: Pearson Edexcel (IAL / GCE / IGCSE — `WMA`, `WME`, `WFM`, `WST`, `WDM`, `WCH`, `WPH`, `WBI`, `9MA0`, `9FM0`), Cambridge International (CAIE — `9701`, `9618`, `9709`, `9231`, `9700`, `9702`, `9708`, IGCSE), College Board AP, IB, AQA, OCR, and custom homeworks / essays / labs.
- **AI Providers**: DeepSeek (V4.1 Flash / Pro), Google Gemini, Moonshot Kimi, OpenAI, Anthropic Claude, ChatGPT via CC Switch (`vsapi`), any OpenAI-compatible endpoint, and **100% offline Apple Silicon VLMs** (`llama-server`). Models are discovered dynamically from each provider's `/models` route.

## Privacy & Local-First Processing

- **On-Device Vision & Verification**: Handwriting/printed OCR, page layout analysis, stroke/checkmark classification, graph inspection, and SymPy symbolic math checks run locally on your Mac.
- **Zero Bundled Secrets**: Shareable DMG builds strip all developer configs and `.env*` files. API credentials are stored solely in your local macOS Keychain (`app.gradeforge.workbench.secrets`) and are never logged or committed.
- **Sealed Desktop Bundle**: Official macOS builds compile first-party code and UI assets into an encrypted native extension (`_gf_vault.so`) with WebKit Inspector and OpenAPI docs disabled.

## What's New in `v7.0.0` (Final Release)

- **95.71% 52-Paper Real-World Accuracy (`97.63%` on Unseen Holdout)**: Evaluated across **52 real scanned scripts** (`4,663` total marks, `1,540` sub-questions, `21` unique mark schemes, `0` runtime errors, `0` max-mark mismatches), improving from `95.09%` (`v6.3.0`) to **95.71%** (`MAE = 3.85m`, `sum|Δ| = 200m`, `±3 = 35/52`, `±5 = 43/52`, `Mark-Pt Acc = 88.73%`, `Exact Sub-Q = 76.23%`, `Within ±1 = 93.12%`, `r = 0.8840`). `Official 26` reached **96.07%** (`MAE = 2.77m`), `Custom HW 26` reached **95.48%** (`MAE = 4.92m`), and the `9`-paper unseen holdout reached **97.63%** (`MAE = 2.11m`, `Mark-Pt Acc = 92.46%`).
- **`CheckmarkNet-v3` Prompt Attestation & Expanded Full-Page Visual Recovery**: Propagates on-device teacher-checkmark (`✓`) verification directly into grading prompts (`teacherCheckmarksDetected`), enforces explicit mark-scheme variable requirements (`Must include m`) alongside valid projectile apex-symmetry equivalence, and expands `1800px` full-page recovery across sibling-misrouted crops, compiled `Item` headers, and multi-page replacements (with downward-regression guards).
- **100% Out-of-the-Box Self-Contained macOS `.dmg` Bundle**: Packs `Apple Vision`, `RapidOCR PP-OCRv4` ONNX weights, `Tesseract` + `eng` / `chi_sim` / `osd` language models, standalone Python runtime, `PyMuPDF`, `OpenCV`, `SymPy`, version-agnostic `certifi` TLS CA bundle, offline `KaTeX`, and `llama-server` Metal plugins directly into `GradeForge.app` — verified by a clean-Mac hermetic build gate with no Homebrew or system dependencies.
- **Self-Healing SQLite WAL & Live Runtime Self-Diagnostics (`/api/diagnostics/self-test`)**: Automatic corrupt-database quarantine and fresh recovery on startup, `llama-server` bundle-local plugin discovery, and instant offline engine readiness cards in **System & Logs**.

<details>
<summary><strong>Previous Release Highlights (<code>v6.0.0</code> → <code>v6.3.0</code>)</strong></summary>

- **`v6.3.0`**: **95.09%** 52-paper accuracy (`97.51%` on 9-paper unseen holdout), `21 / 21` exact mark-scheme alignment with Pearson ASCII-cipher math-font visual decoding (`2.2x` Visual Math OCR + 2D stacked fractions), `CheckmarkNet-v3` (`LOSO ROC-AUC = 0.9016`), `AuditRouterNet-v2` (`LOSO ROC-AUC = 0.9359`), and un-truncated `1800px` Senior Moderator sub-batches.

- **`v6.2.1`**: Saved Reviews Clear/Delete fixes (`DELETE /api/reviews`, per-item `×` delete & `Clear All` controls, immediate dismissal handling, History cascade cleanup), stale cache cleanup, direct `/api/history/{id}` fallback from Saved Reviews, dynamic subject filters, delegated list clicks, native search-clear handling, and single-underscore export filenames.

- **`v6.2.0`**: Smart paper metadata extraction (`paper_metadata.py`), weighted BM25F/fuzzy/synonym algorithmic History search (`history_search.py` & `ui/js/history_search.js`), official Landscape A4 dossier + Portrait A4 **Transcript PDF** reports with `Page X of Y` footers and verification Ref IDs, and user-first `README.md` with open-source attributions.

- **`v6.1.1`**: Heterogeneous multi-paper autonomous batch marking (per-cluster rubric synthesis + `Total Marks` / `Blank Question Paper` inputs + Close/New Batch UI + `← Batch Results`), restored question & point-level **Save for Review** bookmark toggles, and floating bottom-right Review scroll controls.
- **`v6.1.0`**: Verified **94.64%** paper-level accuracy across all **43 / 43 real scanned scripts** (`3,861` marks, `0` errors, `0` fallbacks, `Official 22: 95.36%`, `Custom HW 21: 94.17%`), `CheckmarkNet-v2` stroke classifier (`LOSO ROC-AUC = 0.8125`), `AuditRouterNet` escalation router (`LOSO ROC-AUC = 0.9220`), and `PolyForm-Noncommercial-1.0.0` license alignment.
- **`v6.0.1`**: 60/120 FPS compositor overhaul with native WebKit threaded scrolling, removal of redundant `backdrop-filter` layers, memoized KaTeX/Markdown rendering, and incremental SVG connector reuse.
- **`v6.0.0`**: Dedicated compiled mixed-series MS parser (`rubric_compiled.py`), versioned rubric cache (`6.0.0-r3`), single-PDF order guard, ink-verified visual blank recovery, and A/B-validated defaults (`reasoningEffort="medium"`, `microModerationMode="auto_uncertain"`). See [`docs/V6_ACCURACY_BENCHMARK.md`](docs/V6_ACCURACY_BENCHMARK.md) for full tables.

</details>

## Open-Source Models, Libraries & References

GradeForge builds on and cites the following open-source models, libraries, frameworks, and public assessment standards:

| Category | Project / Reference | License / Role in GradeForge |
| :--- | :--- | :--- |
| **Open-Source VLMs & Inference** | [Qwen3-VL](https://github.com/QwenLM/Qwen3-VL) (Alibaba Qwen Team) | Apache-2.0 — optional offline multimodal vision-language grading model |
| **Open-Source OCR Models** | [GLM-OCR](https://github.com/zai-org/GLM-OCR) (Z.ai), [PaddleOCR / RapidOCR](https://github.com/RapidAI/RapidOCR) (ONNX), [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) | MIT / Apache-2.0 — on-device printed & handwritten text recognition |
| **Local Runtime** | [llama.cpp](https://github.com/ggml-org/llama.cpp) | MIT — Apple Silicon Metal GGUF inference server (`llama-server`) |
| **Document & PDF Engine** | [PyMuPDF (`fitz`)](https://github.com/pymupdf/PyMuPDF), [Pillow](https://python-pillow.org/), [python-docx](https://github.com/python-openxml/python-docx) | AGPL/Commercial / HPND / MIT — PDF extraction, rendering, official PDF & Word exports |
| **Math, Science & Vision** | [SymPy](https://www.sympy.org/), [SciPy](https://scipy.org/), [OpenCV](https://opencv.org/), [scikit-image](https://scikit-image.org/), [NetworkX](https://networkx.org/) | BSD / Apache-2.0 — symbolic algebra equivalence, graph CV, image enhancement & layout |
| **Backend & Validation** | [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), [Pydantic](https://docs.pydantic.dev/) | MIT — local workbench HTTP API, async job handling & typed schemas |
| **Frontend Rendering** | [KaTeX](https://katex.org/), [Marked.js](https://marked.js.org/) | MIT — fast offline math typesetting & Markdown rendering |
| **Design & Platform References** | [Apple Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/), Apple SF Symbols, Apple Vision Framework, [`STiXzoOR/applecn`](https://github.com/STiXzoOR/applecn) | macOS visual language, native OCR APIs, and icon/surface aesthetics |
| **Assessment & Retrieval Standards** | Pearson Edexcel IAL / GCE, Cambridge International (CAIE), College Board AP & IB public marking conventions; Okapi BM25F & Damerau-Levenshtein retrieval | Public mark-type taxonomy (`M`, `dM`, `A`, `B`, `ECF`), institutional transcript formatting & fuzzy search ranking |

---

## For Developers

### Local Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
make run            # → http://127.0.0.1:3000   (or double-click start_gradeforge.command)
```

| Command | Description |
| :--- | :--- |
| `make run` | Start the FastAPI backend & local web workbench |
| `make test` | Run the full `unittest` suite against an isolated temporary `GRADEFORGE_DATA_DIR` |
| `make lint` | Ruff correctness checks (`pip install -r requirements-dev.txt`) |
| `make app` | Build `build/macos/GradeForge.app` |
| `make pkg` | Build the app + versioned `.pkg` into `dist/` and install it |

### Building a Sealed Shareable macOS DMG

To package GradeForge for testers without exposing source code or developer API configurations:

```bash
.venv/bin/python3 packaging/build_macos_app.py \
  --shareable \
  --create-dmg \
  --install-applications \
  --dmg-output ~/Desktop/GradeForge.dmg
```

Shareable builds strip `.env*` / `data/` configs, isolate tester Keychain entries under `app.gradeforge.workbench.secrets` (`~/Library/Application Support/GradeForgeApp`), compile Python & first-party UI source into a ChaCha20-encrypted Mach-O extension (`_gf_vault.so`), disable WebKit Inspector & OpenAPI docs, and enforce an ephemeral per-launch WebView session seal.

### Accuracy Benchmarks & Architecture

- **Architecture overview**: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- **Full 52-paper accuracy benchmark & neural verification methodology (`v6.1.0` → `v7.0.0`)**: [`docs/V6_ACCURACY_BENCHMARK.md`](docs/V6_ACCURACY_BENCHMARK.md) — **95.71%** paper-level accuracy across **52 papers (`4,663m`)** and **97.63%** on the **9-paper unseen holdout (`802m`)**, `21 / 21` exact mark-scheme alignment, `CheckmarkNet-v3` prompt attestation, and `AuditRouterNet-v2`.
- **Environment overrides**: see `.env.example`.

### Repository Layout

```text
gradeforge/          Python package (FastAPI backend, metadata extraction, BM25F search, marking pipeline, reports)
ui/                  Modular Apple HIG web workbench (index.html, JS modules, SF Symbols, KaTeX)
tests/               unittest suite (runs against an isolated temp GRADEFORGE_DATA_DIR)
samples/             Built-in demo papers
assets/              App icon & bundled Tesseract models (eng / chi_sim / osd)
packaging/           macOS app builder, encrypted vault compiler & Swift WKWebView shell
benchmarks/          Ground-truth exam suite & results
experiments/         Benchmark notes & scripts for the local hybrid engine
docs/                Architecture & benchmark reports
run.py               Entry point (web UI by default, --status, --no-browser, --require-auth)
```

### License

Copyright (C) 2026 Kairui Su (苏恺瑞). Licensed under the **PolyForm Noncommercial License 1.0.0** (`PolyForm-Noncommercial-1.0.0`, [LICENSE](./LICENSE)).
