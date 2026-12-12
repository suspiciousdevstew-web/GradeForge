# GradeForge v4.0.0 — Comprehensive Engineering Specification for Antigravity
## 1) 3-Layer Local-First Hybrid Vision, Graph-Calculus & Symbolic Math Architecture
## 2) Universal Bidirectional Scroll-Docking & Markings Handoff Across All App Views

You are upgrading **GradeForge** (`/Users/stevensuper/Desktop/Grade-forge--ai-paper-marking-tool-main`) from `v3.6.0` to **`v4.0.0`**. Reference the empirical benchmark data, prototype code (`experiments/v4_local_hybrid_benchmark/scripts/run_exp2_algorithms.py`), and pre-downloaded GGUF weights (`models/{qwen3_vl_2b,glm_ocr,qwen3_vl_4b}`) already saved in this repository.

## Section 0: Hard Invariants & Non-Regression Rules

1. **Zero Bytecode Pollution (`-B` / `PYTHONDONTWRITEBYTECODE=1`)**: Always run `.venv/bin/python -B` and preserve `PYTHONDONTWRITEBYTECODE=1` in `packaging/macos/GradeForgeApp.swift` and all scripts so `.pyc` files never invalidate `/Applications/GradeForge.app` under `/usr/bin/codesign --verify --deep --strict`.
2. **Preserve Existing v3.2–v3.6 Capabilities**:
   - Preserve the 6-layer exam cover/instruction page exclusion (`is_exam_cover_or_instruction_page_text`, `strip_exam_cover_page_blocks`) and multi-line tabular mark-scheme parser (`_split_pipe_table_cells` in `gradeforge/rubric.py`).
   - Preserve the `v3.6.0` side-by-side Landscape A4 PDF, DOCX, and HTML report exports (`gradeforge/reports.py`), enriching right-hand explanation cards with `[SymPy Verified]` and `[OpenCV Graph Verified]` badges.
   - Keep existing cloud providers (`gemini`, `openai`, `vsapi`, `anthropic`, `deepseek`, `openai-compatible`) selectable in Settings, while making the **v4.0 Local-First Hybrid Engine (`local_vlm`)** the flagship default architecture.
3. **Architecture Guardrails Proven in `EXPERIMENT_REPORT.md`**:
   - Do **NOT** use `Pix2Tex` / `RapidLaTeX-OCR` on student handwriting (`26.9%` accuracy).
   - Do **NOT** inject noisy raw `RapidOCR`/`Tesseract` heuristic scores into the VLM prompt (proven in `Exp_3A` to bias multi-step math scores downward). Instead, let `Qwen3-VL-2B` read handwriting directly, use **`OpenCV CV-C`** deterministically for curves/lines, and apply **`SymPy` + Examiner Working/Conclusion/`cso` Gates as post-VLM verifiers** (`96.15%` accuracy, `3.12 GB` RAM).
4. **Preserve Historical Installers in `dist/`**: Keep `GradeForge-3.1.0.dmg` and `GradeForge-3.2.0.pkg` through `GradeForge-3.6.0.pkg` untouched in `dist/` while generating `dist/GradeForge-4.0.0.pkg` and `dist/GradeForge.pkg`.

## Section 1: Dependencies (`requirements.txt` & `.venv`)

Add to `requirements.txt` and install into `.venv`:
- `sympy>=1.13,<2.0`
- `scipy>=1.13,<2.0`
- `scikit-image>=0.24,<1.0`

## Section 2: Layer 1 — Deterministic OpenCV Graph, Curve & 2D-Line Engine (`gradeforge/graph_cv.py` [NEW])

Port and generalize the validated `CV-C` algorithms from `experiments/v4_local_hybrid_benchmark/scripts/run_exp2_algorithms.py` into `gradeforge/graph_cv.py`:

1. **Ink & Printed-Grid Separation (`isolate_student_graphic_ink`)**:
   - Strip red examiner annotations (`R > 135`, `R - G > 38`, `R - B > 32`, dilated `3x3`, protecting dark blue intersections `B > R + 15` and `G < 170`).
   - Suppress horizontal printed ruled lines (`ocr_enhance.suppress_ruled_lines`) and subtract aligned blank-QP template pixels via homography (`spatial_layout.align_page_to_blank_template_homography` / `isolate_handwritten_ink_image`) while preserving colored pen ink (`channel_spread >= 28`).
2. **2D Bipartite Matching & Crossing-Line Tracer (`trace_bipartite_matching_lines`)**:
   - Thin strokes via **Zhang-Suen `1 px` morphological skeletonization** (`skimage.morphology.skeletonize`) and trace from left anchor boxes `L_i` to right boxes `R_j` (`dx = 3 px`) using **exponentially smoothed tangent velocity (`vel_y = 0.75 * vel_y + 0.25 * new_vel`, window `<= 18 px`)** so shallow X-crossings never swap endpoints.
3. **Coordinate Curve & Argand Ray Calculus (`analyze_plotted_curve`, `analyze_argand_or_polar_rays`)**:
   - Calibrate orthogonal axes via `cv2.HoughLinesP` + tick-label OCR (or template origin), isolate continuous curve strokes via `cv2.connectedComponentsWithStats`, smooth hand tremor with `scipy.signal.savgol_filter(y, window_length=21, polyorder=3)`, and compute `concavity` (median `y''`), `x_intercepts`, `y_intercept`, `turning_points`, and `ray_angles_deg`.
   - Extend `VisualRubricTarget` in `gradeforge/vlm_pipeline.py` with `"cartesian_curve"` and `"argand_locus"` target types and coordinate checkpoint fields.

## Section 3: Layer 2 — Managed On-Device Apple Silicon VLM Runtime (`gradeforge/local_vlm.py` [NEW])

1. **Compact STEM Model Profiles**:
   - `local_vlm:qwen3-vl-2b` (**Default** — `Qwen3VL-2B-Instruct-Q4_K_M.gguf` + `mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf`, `~3.1 GB` peak RAM, best accuracy-to-memory ratio on `16 GB` M1).
   - `local_vlm:glm-ocr-0.9b` (`GLM-OCR-Q8_0.gguf` + `mmproj-GLM-OCR-Q8_0.gguf`, `~2.0 GB` peak RAM, dedicated formula/table transcriber).
   - `local_vlm:qwen3-vl-4b` (`Qwen3VL-4B-Instruct-Q4_K_M.gguf` + `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf`, `~5.8 GB` peak RAM, optional).
2. **External Model Directory & Pre-Cached Seeding**:
   - Store weights outside `.app` in `~/Library/Application Support/GradeForge/models/` (`GRADEFORGE_MODELS_DIR`), falling back in dev mode to `<repo>/models/` where all three model pairs are **already downloaded and saved**!
   - Auto-seed `~/Library/Application Support/GradeForge/models/` by linking/copying from `/Users/stevensuper/Desktop/Grade-forge--ai-paper-marking-tool-main/models/{qwen3_vl_2b,glm_ocr,qwen3_vl_4b}` when present, and expose `GET/POST /api/local-models` with ModelScope OSS CDN primary + Hugging Face HTTP `Range:` fallback (`certifi.where()` TLS).
3. **Thermal-Safe `llama-server` Process Manager (`LocalVLMRuntimeManager`)**:
   - Spawn `llama-server` lazily on `127.0.0.1` with `-ngl 99 -t 4 -c 4096 -np 1 --no-warmup --log-disable` (automatic fallback to `--device none -ngl 0 --no-mmproj-offload -fit off -t 4` on Apple AMX if headless Metal init fails).
   - Auto-unload after `600s` idle, via `POST /api/local-models/stop`, and on FastAPI shutdown. Downscale crops to `max_side = 1024` (`JPEG quality=90`) and place `"awarded_marks"` first in JSON schemas.

## Section 4: Layer 3 — Post-VLM `SymPy` Verifier, Examiner Gates & Optional DeepSeek Escalation (`gradeforge/symbolic_verifier.py` [NEW])

1. **Post-VLM `SymPy` Symbolic + Monte-Carlo Equivalence Verifier (`verify_mathematical_equivalence`)**:
   - Verify `A1` final expressions/fractions/matrices extracted by the VLM via `sympy.simplify(a - b) == 0` plus a 5-point complex/real Monte-Carlo fallback (`[1.7, 4.3]`, `tol = 1e-5`), deterministically catching fraction inversions (`(-8/3, -24)` vs `(-3/8, -24)`) and definite-integral slips (`pi/6` vs `2*pi/3`).
2. **Three Post-VLM Examiner Gates**:
   - **Mandatory Show-Working Gate**: Enforce intermediate elimination/substitution/modulus-expansion working when instructions prohibit calculator-only solutions (`6(c)` `12a-5b=4, 5a+12b=58 => a=2, b=4` with zero working -> `0/2`).
   - **"Show That" Minimal Conclusion Gate**: Enforce explicit conclusion text on 1–2 mark `"Show that"` sub-questions (`8(a)`), with double-jeopardy protection across sibling sub-parts.
   - **Proof `cso` Gate**: Withhold final `A1* / A1 cso` marks when an intermediate proof line makes a mathematically false statement (`4^k = 18m - 6k + 10 is divisible by 18`).
3. **Optional Zero-Gemini Text Escalation (`hybridEscalationMode`)**:
   - Support `"offline_only"` (default `100%` local) and `"deepseek_text_escalation"` (sending pure text + local VLM LaTeX + `SymPy`/`OpenCV` diagnostics to `deepseek` only when `confidence < 0.78` or on `>= 5`-mark multi-step proofs like `FP2 Q8`).

## Section 5: Universal Bidirectional Scroll-Docking & Markings Handoff (`ui/index.html`)

Implement a unified 60/120fps `ScrollDockController` across **every page in the app** (`#view-mark`, `#view-batch`, `#view-history`, `#view-heuristics`, `#view-feedback`, `#view-logs`) for **both downward and upward scrolling**:

1. **Unified `[data-scroll-dock]` & `[data-scroll-inner]` Targets on All Views**:
   - Dynamically track `.topbar` height via `ResizeObserver` in `--topbar-h` and constrain each `[data-scroll-dock]` (`max-height: calc(100vh - var(--topbar-h) - 20px)`) so when docked beneath `.topbar`, **the entire markings block is 100% shown on screen with zero top or bottom clipping**.
   - Tag `[data-scroll-dock]` + `[data-scroll-inner]` on:
     - `#view-mark`: `.q-pills` + `.spatial-col-headers` + `#spatialViewport` (including the non-spatial text-only fallback at `L5826–5829`!),
     - `#view-batch`: `#batchResultPanel` student markings table & item analysis,
     - `#view-history`: `.history-toolbar` + `#historyList`,
     - `#view-heuristics`: `#heuristicsList` panel,
     - `#view-feedback`: `#feedbackList` panel,
     - `#view-logs`: `#logOutput` panel.
   - Remove CSS `scroll-behavior: smooth` from `.spatial-viewport` (`L1351`) and `[data-scroll-inner]` so direct trackpad wheel deltas never stutter; set `overscroll-behavior-y: none;`.
2. **Exact 3-Phase Bidirectional Scroll State Machine (`dockSnapY = Math.round(dockDocTop - topbarBottom - 10)`)**:
   - **Scrolling DOWN (`dy > 0`)**:
     - *Above Dock (`window.scrollY < dockSnapY - 1.5` and `inner.scrollTop < innerMax - 1.5`)*: Intercept early inner wheel events (`e.preventDefault()`), advance `window` strictly up to `dockSnapY`, and carry leftover delta into the dock in the same frame.
     - *Docked (`Math.abs(window.scrollY - dockSnapY) <= 1.5` and `inner.scrollTop < innerMax - 1.5`)*: Lock `window` at `dockSnapY` regardless of horizontal pointer position and advance only `inner.scrollTop` up to `innerMax`.
     - *Past Markings (`inner.scrollTop >= innerMax - 1.5`)*: Release lock and advance `window` downward through the post-marking summaries and footer.
   - **Scrolling UP (`dy < 0`, Exact Mirror Symmetry)**:
     - *Below Dock (`window.scrollY > dockSnapY + 1.5` and `inner.scrollTop > 1.5`)*: Scroll `window` upward first until the markings dock snaps back into 100% full view at `dockSnapY`, carrying leftover negative delta into `inner`.
     - *Docked (`Math.abs(window.scrollY - dockSnapY) <= 1.5` and `inner.scrollTop > 1.5`)*: Hold `window` at `dockSnapY` and scroll only `inner.scrollTop` upward toward `0`.
     - *Above Markings (`inner.scrollTop <= 1.5`)*: Release lock and scroll `window` back up to the top KPI header and upload form.
   - Bypass interception when `inner` has no vertical overflow (`inner.scrollHeight <= inner.clientHeight + 2`), inside focused `textarea`/`select`/`input`, on horizontal swipes (`|deltaX| > |deltaY|`), or during `ctrlKey`/`metaKey` zoom. Keep `drawSpatialConnectors` synced via `requestAnimationFrame`.

## Section 6: Version `4.0.0`, Packaging & Strict Codesign Verification

1. Bump version to **`4.0.0`** in `gradeforge/__init__.py`, `packaging/macos/GradeForgeApp.swift`, and `ui/index.html`.
2. In `packaging/build_macos_app.py`, add `copy_llm_runtime()` (mirroring `copy_ocr_runtime()`) to bundle `llama-server` and its `.dylib` closure (`libllama*`, `libggml*`, `libmtmd*`) into `Contents/Resources/llm/{bin,lib}`, relink via `install_name_tool`, sign in `sign_nested_runtime_files()`, and pass `GRADEFORGE_LLAMA_SERVER_BINARY` and `GRADEFORGE_MODELS_DIR` from `GradeForgeApp.swift`.
3. Add `tests/test_v40_hybrid_and_scrolldock.py`, update version regexes in `tests/test_v34_confidence_and_table_ui.py`, and pass `.venv/bin/python -B -m unittest discover -s tests`.
4. Run `.venv/bin/python -B packaging/build_macos_app.py --create-pkg --install-applications`, confirm `dist/GradeForge-4.0.0.pkg` + `dist/GradeForge.pkg` coexist with preserved `3.1.0.dmg`–`3.6.0.pkg`, and verify `/usr/bin/codesign --verify --deep --strict /Applications/GradeForge.app` exits `0`.
