# GradeForge architecture

## Request flow (single paper)

```mermaid
flowchart TD
    UI["ui/index.html (web UI)"] -->|POST /api/mark-paper| SRV["server.py (FastAPI, background job)"]
    SRV --> WF["workflow.run_marking_workflow"]
    WF --> EXT["extraction.extract_many: mark scheme, question paper, specs"]
    WF --> SCRIPT["workflow.extract_student_script"]
    SCRIPT --> SPATIAL["spatial_layout.extract_spatial_pages: render, deskew, OCR, cover / crossed-out / printed-line layers"]
    WF --> GRADE["ai.grade_submission -> generative_ai.grade_with_gpt_precision"]
    GRADE --> RUBRIC["rubric + precision + mark_budget: atomic mark points"]
    GRADE --> ROUTE["answer_router + handwriting_ocr: map answers to questions"]
    GRADE --> LLM["api_config.call_api_chat or local_vlm: examiner pass + moderator"]
    GRADE --> DET["symbolic_verifier, graph_cv, math_units, chem_*: deterministic checks"]
    GRADE --> NARR["narrative: student summary + teacher report"]
    WF --> ALIGN["workflow.align_result_to_script: answer boxes and earned-mark highlights"]
    WF --> HIST["storage.history_store (SQLite data/gradeforge.db)"]
    HIST --> REVIEW["storage.review_store (saved review queue)"]
    SRV -->|GET /api/mark-paper/status| UI
    UI -->|POST /api/export-report| REP["reports.py: PDF / DOCX / HTML"]
```

Class batches (`batch.run_batch_marking`) parse the shared mark scheme **once**, then run the same
`extract_student_script → grade_submission → align_result_to_script → refresh_marking_confidence →
build_history_payload` stages per student (optionally in parallel threads). Batch and single-paper marking share
these stage functions in `workflow.py`, so OCR, cover-page, crossed-out and template-alignment behaviour is identical.
The batch summary also aggregates question averages and the most frequently missed atomic marking points from each
student's `pointLedger`. The UI presents these as a collapsed Class insights section, while CSV export remains the
full-fidelity option for downstream analysis.

## Modules by layer

| Layer | Modules |
| --- | --- |
| Entry points | `run.py`, `server.py` (HTTP API + static UI) |
| Orchestration | `workflow.py` (single paper, shared stages), `batch.py` (class batches, CSV / ZIP export), `samples.py` |
| Document input | `extraction.py` + `extraction_pdf_math.py` (PDF 2D vinculum math / vector diagrams / DOCX / image / text), `ocr_enhance.py` + `ocr_apple_vision.py` + `ocr_strikethrough.py` + `stroke_classifier.py` (`CheckmarkNet-v2` 15-feature calibrated stroke-topology classifier preventing teacher checkmark/diagram false-positive masking), `spatial_layout.py` + `spatial_pages.py` + `spatial_page_signals.py` + `spatial_*.py` (footer-first page order, single-PDF non-decreasing `Q#` safety guard, 1-to-1 monotonic sandwich inference for skewed worksheets, OCR layers, answer zones), `handwriting_ocr.py` (multimodal handwriting transcription with transient retry, 1-page split fallback, and `CheckmarkNet-v2` `crossedOutBoxes` suppression), `on_device_hybrid_ocr.py` |
| Mark scheme | `rubric.py` + `rubric_compiled.py` (compiled mixed-series item-ordered MS parser with `orig_q` bleed filtering, stacked subpart splitting, trailing-total guards & provenance) + `rubric_mapping.py` (`.Q#` source-paper banner hijack protection) + `rubric_cache.py` (`COMPILER_SCHEMA_VERSION = "6.0.0-r3"` content-SHA256 SQLite cache) + `rubric_*.py`, `precision.py` + `precision_rubric.py` (optional parenthesized unit filtering, metadata preservation, balanced atomic points) + `precision_gates.py` (math/vector double-count & multi-peak IR exemptions) + `precision_finalize.py` (ink-verified blank-drop recovery flagging), `mark_budget.py` (compiled-MS sum protection, mark caps / alternatives / roman sub-parts) |
| Grading | `ai.py` (provider selection facade), `generative_ai.py` + `gen_orchestrator.py` + `gen_retry.py` (transient jittered backoff, omitted Pass-1 row retry, ink/continuation flag propagation) + `gen_json_repair.py` (inner `pointLedger` hijack protection) + `escalation_scorer.py` (`AuditRouterNet` `14→16→1` MLP escalation router & deterministic final-answer discrepancy signal) + `gen_postpass.py` (scaled Pass-2 Senior Moderator budgets, High-DPI visual blank recovery up to 6 pages, sibling/adjacent sheet fallback) + `gen_prompts.py` (real Edexcel/CAIE positive marking, visual ground-truth authority, Cross-Subpart OCR Label Swap Rescue `2B↔2C`, default `reasoningEffort="medium"` + `microModerationMode="auto_uncertain"`) + `gen_*.py`, `answer_router.py` (answer → question routing) |
| Deterministic checks | `symbolic_verifier.py` (SymPy), `math_units.py` (numbers, units, sig figs, ECF, `check_numeric_bound_contradiction()`), `graph_cv.py` (OpenCV curves / matching lines), `chem_graphics.py`, `chem_visual_scanner.py` + `chem_analyzers.py` + `chem_rubric_scorer.py` |
| AI transport | `api_config.py` + `api_catalog.py` + `api_providers.py` (Keychain-backed provider config, wire adapters, HTTP retry & failover), `local_vlm.py` (llama-server lifecycle + GGUF models) |
| Output | `narrative.py` (feedback prose), `reports.py` + `reports_common.py` + `reports_html.py` + `reports_pdf.py` + `reports_docx.py` (PDF / DOCX / HTML export facades & builders) |
| Memory & storage | `db.py` (SQLite schema, persisted job states), `storage.py` (SQLite-backed history / rules / feedback collections with legacy JSON auto-migration), `telemetry.py` (provider latency / token / cost metrics), `heuristics.py` (extract rules), `rag.py` (retrieve rules) |
| Shared | `config.py` (paths / env), `schemas.py` (pydantic models), `utils.py`, `logging_utils.py`, `updates.py`, `auth.py` + `keychain.py` (access token / secrets) |
| Historical Archive | `docs/LEGACY_HISTORY.md` — Documents retired legacy Tkinter UI, standalone `vlm_pipeline.py`, and pre-v5.0 monoliths. |

## Data & configuration

* `GRADEFORGE_DATA_DIR` (default `./data`, or `~/Library/Application Support/GradeForge/data` in the macOS app)
  holds `gradeforge.db` (SQLite: history, rules, teacher feedback, job states, provider metrics — override the path
  with `GRADEFORGE_DB_FILE`), `api_config.json` (provider settings — `chmod 600`; keys live in the macOS Keychain),
  `gradeforge.log` and `page_assets/` (rendered page PNGs referenced by history entries). Legacy `history.json`,
  `heuristics.json` and `feedback.json` files are migrated into SQLite once on first access.
* Retention: 300 history entries, 500 rules, 500 feedback rows (`storage.HISTORY_LIMIT` etc.); saved review items are
  kept in the same SQLite database and are intentionally separate from teacher calibration feedback. They link to a
  history ID and question/point ID, and support `open`, `reviewed`, and `dismissed` states. Page-asset sessions are
  pruned to `workflow.PAGE_ASSET_SESSION_LIMIT` (history limit + headroom) so saved History entries keep their page images.
* `GRADEFORGE_MODELS_DIR` holds on-device GGUF weights (kept outside the app bundle so its signature stays valid).
* The test package sets both variables to a temp directory before importing `gradeforge`, so tests never touch
  real user data. Run tests with `make test` (`python -m unittest discover -s tests -t .`).

### Responses gateway and CC Switch

`vsapi` is the OpenAI Responses API transport used by ChatGPT-compatible gateways. In the macOS app,
**Sync CC Switch** reads the current Codex provider from CC Switch's SQLite database in read-only mode. It copies
the endpoint, wire format, model, reasoning setting, and API credential into GradeForge. Provider credentials are
stored through the platform secret backend, which is macOS Keychain in the installed app. The sync response is the
normal masked API configuration and never includes the credential.
The CC Switch display name, such as `Example Gateway`, is retained as non-secret metadata so the API selector continues to
identify the user's custom provider.

For `vsapi` requests, a saved GradeForge provider credential takes precedence over legacy Codex CLI or environment
credentials. This prevents an unrelated stale `~/.env`, `OPENAI_API_KEY`, or Codex profile value from shadowing the
credential explicitly saved for the gateway. Legacy Codex credential discovery remains a fallback for existing
configurations that have not saved a provider credential.

Model choices are fetched from `<configured endpoint>/models` using the provider credential. Results are cached for
five minutes, with the last successful response retained for up to one hour during temporary gateway failures. A
curated built-in list remains available when the gateway cannot be reached or has no saved key. Newly returned model
IDs are selectable without a release, so the list follows the configured gateway's current catalog.

## Provider failover

`api_config.call_api_chat` calls the configured provider. When it fails, it hands off to
`_attempt_provider_failover`, which tries backup providers that have a stored key and records `failoverFrom` in the
call metadata:

| Primary | Fails over when | Backups (in order) |
| --- | --- | --- |
| `deepseek`, `kimi` | HTTP 402 / 429 / 5xx, network failure (Kimi also: balance suspended) | Gemini → `vsapi` |
| `gemini` | any error | `vsapi` |
| `vsapi` | HTTP 502 / 503 / 504, network failure (after trying an alternate model) | Gemini |

Other errors (e.g. HTTP 401 bad key) are raised immediately. Set `enableProviderFailover: false` in
`api_config.json` to disable failover.
