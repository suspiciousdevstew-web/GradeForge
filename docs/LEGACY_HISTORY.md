# GradeForge Legacy Components & Historical Archive

This document records legacy subsystems and build archives retired during the **GradeForge v5.0.0** architectural cleanup so their design context remains documented without carrying dead code or multi-gigabyte binary bloat in the repository.

## 1. Legacy Tkinter Desktop UI (`gradeforge/desktop_ui.py` & `start_ui.command`)
- **Active Era**: `v1.0` – `v4.9.2` (`1,739` lines, `82.3 KB`, launched via `python run.py --desktop` or `start_ui.command`).
- **Original Purpose**: Provided an early standalone Python `tkinter` form for uploading student papers and mark schemes before the spatial side-by-side web workbench and native macOS `.app` bundle (`WKWebView` + FastAPI) existed.
- **Why Retired in v5.0.0**: Superseded by the FastAPI + modular web workbench (`ui/index.html`, `ui/styles/*.css`, `ui/js/*.js`) and native `/Applications/GradeForge.app`, which support interactive page overlays, KaTeX math rendering, persistent SQLite session bars, Keychain secret management, and provider cost/speed telemetry.

## 2. Experimental Standalone VLM Schema Pipeline (`gradeforge/vlm_pipeline.py`)
- **Active Era**: `v4.0` – `v4.9.2` (`856` lines).
- **Original Purpose**: Explored a two-stage Pydantic schema compiler (`compile_mark_scheme_pdf_via_vlm` and `grade_cropped_zone_via_vlm`) designed to compile Cambridge/Edexcel mark-scheme PDFs via VLM and grade single isolated crop images in a standalone loop.
- **Why Retired in v5.0.0**: Only unit tests imported it; in production it was superseded by GradeForge's unified **Always-On Local Hybrid Vision + LLM Reasoning** pipeline (`spatial_ocr_lines.py` / `spatial_pages.py` / `spatial_zones.py` + `graph_cv.py` + `chem_visual_scanner.py` + `gen_reorg_and_batches.py` multi-page answer reorganization + `gen_orchestrator.py` Pass 1 Examiner & Pass 2 Senior Moderator). Lightweight `VisualRubricTarget` data structures used by OpenCV graph checks now live directly in `gradeforge/graph_cv.py`.

## 3. Pre-v5.0 Monolithic Source Files (Split in v5.0.0)
- `gradeforge/rubric.py` (`4,155` lines) -> split into `rubric_patterns.py`, `rubric_mapping.py`, `rubric_parser.py`, `rubric_rules_scorer.py`, and facade `rubric.py`.
- `gradeforge/spatial_layout.py` (`4,415` lines) -> split into `spatial_ocr_lines.py`, `spatial_page_signals.py`, `spatial_pages.py`, `spatial_zones.py`, `spatial_alignment.py`, and facade `spatial_layout.py`.
- `gradeforge/precision.py` (`3,704` lines) -> split into `precision_rubric.py`, `precision_context.py`, `precision_prose.py`, `precision_gates.py`, `precision_finalize.py`, and facade `precision.py`.
- `gradeforge/generative_ai.py` (`3,042` lines) -> split into `gen_json_repair.py`, `gen_reorg_and_batches.py`, `gen_prompts.py`, `gen_orchestrator.py`, and facade `generative_ai.py`.
- `ui/index.html` (`7,715` lines) -> split into `ui/index.html` (`915` lines), `ui/styles/base.css`, `ui/styles/workbench.css`, and `ui/js/` (`i18n_and_state.js`, `jobs_and_settings.js`, `spatial_layout_ui.js`, `workbench_renderer.js`, `history_metrics_auth.js`).

## 4. Historical Installer Archives (`dist/GradeForge-3.1.0` .. `4.9.2` `.pkg` / `.dmg`)
- **Retired Artifacts**: `25` versioned `.pkg` and `.dmg` macOS installer archives (`v3.1.0` through `v4.9.2`, totaling `4.20 GB`) plus `build/` staging bundles (`0.53 GB`).
- **Why Retired in v5.0.0**: Reclaimed `4.73 GB` of disk space; `packaging/build_macos_app.py --install-applications` now installs directly to `/Applications/GradeForge.app` without generating redundant historical `.pkg` archives unless `--create-pkg` or `--create-dmg` is explicitly passed.
