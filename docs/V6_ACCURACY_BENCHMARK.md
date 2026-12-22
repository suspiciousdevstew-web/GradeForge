# GradeForge `v6.0.0` — 43-Paper Accuracy Experiment & Architecture Report

> **All candidate identifiers in this public benchmark report are anonymized (`Candidate A`–`Candidate Q`).** Raw student scripts and teacher-marked answer sheets are never committed to this repository.

## 1. Executive Summary

GradeForge `v6.0.0` was engineered directly from empirical error analysis across a **43-script real-world exam benchmark** (**3,861 total marks**, **17 unique official Mark Scheme PDFs**, **15 exam series & compiled custom homework assignments**, and **17 distinct student handwritings**) evaluated blindly against a calibrated **Gemini Pro (Neon)** examiner reference (`mean |Gemini − Human GT| = 2.50 marks` across 4 chief-examiner/teacher-graded anchors).

Every single release gate passed with **0 / 43 runtime errors** and **0 / 43 Mark Scheme max-mark parse mismatches (`17 / 17` exact)**:

| Metric | `v5.6.0` Baseline | `v6.0.0-r1` (`low`) | **`v6.0.0` Final (`medium` + `auto_uncertain`)** | Gain vs `v5.6.0` |
| --- | ---: | ---: | ---: | ---: |
| **Papers Completed (`0` errors)** | `24` | `43 / 43` | **`43 / 43`** | Full corpus |
| **Mark Scheme `maxMarks` Parse Errors** | `8 / 24` | `0 / 43` | **`0 / 43` (`17 / 17` exact)** | Eliminated |
| **24-Paper Apples-to-Apples (All 24)** | `74.21%` | `90.42%` | **`92.53%`** | **`+18.32 pp`** |
| **24-Paper Compiled Custom HW (8)** | `51.14%` | `89.11%` | **`93.04%`** | **`+41.90 pp`** |
| **24-Paper Official Single-Series (16)** | `90.63%` | `91.35%` | **`92.16%`** | **`+1.53 pp`** |
| **24-Paper Official Sub-Q Mark-Pt Acc** | `81.26%` | `83.24%` | **`82.97%`** | **`+1.71 pp`** |
| **Full 43-Paper Combined (`3,861` marks)** | — | `87.85%` (`MAE 10.91m`) | **`91.69%` (`MAE 7.47m`)** | **`+3.84 pp` vs r1** |
| **Full 43-Paper Official (22, `692` sub-Qs)** | — | `90.92%` (`MAE 6.32m`) | **`93.27%` (`MAE 4.68m`)** | **`+2.35 pp` vs r1** |
| **Full 43-Paper Custom HW (21, `2,331`m)** | — | `85.84%` (`MAE 15.71m`) | **`90.65%` (`MAE 10.38m`)** | **`+4.81 pp` vs r1** |
| **Exact Matches Within `±3` Marks (43)** | — | `10 / 43` | **`20 / 43` (`5` exact `+0`)** | **2× improvement** |

Sub-question fidelity across all **692 official sub-questions** (`22` single-series papers):
- **Exact sub-question match**: **`76.3%`** (`v6.0.0-r1`: `72.3%`)
- **Within `±1` mark**: **`92.1%`** (`v6.0.0-r1`: `91.6%`)
- **Sub-question Mark-Point Accuracy**: **`83.99%`** (`v6.0.0-r1`: `82.55%`)
- **Pearson correlation `r`**: **`0.7845`**

---

## 2. Benchmark Design & Blind Reference Calibration

### 2.1 Dataset Composition (Read-Only Local Corpus)
- **8 CAIE `9701` AS Chemistry papers** (`60` marks each = `480` marks) — scanned booklets with organic skeletal structures, displayed formulas, mechanisms, tables, and numerical stoichiometry.
- **12 Edexcel `WMA13/01` Pure Mathematics P3 official papers** (`75` marks each = `900` marks) — multi-page scanned scripts with calculus, trig proofs, `Show that` items, and continuation sheets.
- **2 Edexcel Further Pure official papers** (`WFM01/01` & `WFM02/01`, `75` marks each = `150` marks).
- **21 Compiled Mixed-Series Custom Homework booklets** (`2,331` marks): `WMA13` Functions (`76m`), `WMA13` Q7 (`67m`), `WME02` M2 Q10 (`130m`), and `WME02` M2 Q12 (`122m`) — multi-paper clips stitched into one PDF with repeating original `Q#` headers and mixed teacher/photocopy marks.

### 2.2 Blind Reference Calibration (4 Human-Graded Anchors)
Before trusting Blind Gemini Pro (Neon) as a scalable 43-paper benchmark standard, we calibrated it against 4 human teacher/chief-examiner marked scripts:

| Anchor Series | Max | Human GT | Blind Gemini Pro | `|Gemini − GT|` | `v5.6.0` | `v6.0.0` Final |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `CAIE 9701/21 May-Jun 2025` | 60 | 44 | 46 | `2.0` | 42 (`−2.0`) | **46 (`+2.0`)** |
| `Edexcel WMA13/01 May-Jun 2022` | 75 | 71 | 70 | `1.0` | 68 (`−3.0`) | **68 (`−3.0`)** |
| `Edexcel WFM01/01 May-Jun 2023` | 75 | 71 | 69 | `2.0` | 62 (`−9.0`) | 53 (`−18.0`) |
| `Edexcel WFM02/01 Jan 2025` | 75 | 66 | 61 | `5.0` | 43 (`−23.0`) | **48 (`−18.0`)** |

Mean blind reference error across the 4 anchors was **`2.50` marks** (`96.5%` agreement vs human examiners), confirming its suitability as an unbiased comparative reference across all 43 scripts. All GradeForge runs used `save_history=False` and default `PrecisionOptions()` (zero DeepSeek tokens consumed; evaluated via a standardized OpenAI Responses gateway).

---

## 3. Root-Cause Findings That Drove `v6.0.0`

Iterative experimentation across `v5.6.0` → `v6.0.0-r1` → Round-2 A/B ablation isolated **9 concrete failure mechanisms**:

1. **Compiled Mixed-Series Mark Scheme `Q#` Collision (`C1`, `−386` marks in `v5.6.0`)**:
   - Compiled homework Mark Scheme PDFs bundle questions from multiple past papers (e.g., two different `Q8`s or `Q10`s). The legacy parser collided on duplicate original `Q#` keys, parsed only ~45–55% of marks (`60/122`, `55/67`), and caused `Custom HW 8` accuracy to collapse to **`51.14%`**.
   - **Additional edge cases discovered during `v6.0.0` audits**: stacked Edexcel pipe-table cells (`5a ; 5b ; 5c | ... | M1 ; A1 (2) ...`), split subpart prefixes (`4 ; (a)` / `4 ; (b)`), and final subparts absorbing the trailing item total (`10(B)=10` on a `10m` item; `10(D)=14` on a `14m` item).
2. **Stale SQLite Rubric Cache Schema (`COMPILER_SCHEMA_VERSION`)**:
   - Cached rubrics compiled under `"5.5.2-r1"` continued serving broken pre-fix totals even after parser upgrades until `COMPILER_SCHEMA_VERSION` was bumped through `"6.0.0-r3"` and stale rows were invalidated.
3. **Single-PDF Page-Scrambler Bug (`spatial_page_signals.py`)**:
   - OCR misread top math fractions (`21/7`) and question badges (`9`) as printed page numbers, reordering `Q9` between `Q8` and `Q8(b..e)` inside already-ordered single PDFs — orphaning multi-page answers across an entire exam series.
4. **Compiled-HW Source-Paper `.Q#` Banner Hijack (`rubric_mapping.py`)**:
   - When OCR read `9 EdexcelIALWME02M2October2024.Q1 | 10 marks`, the bare `[·.]\s*Q\s*(\d+)` regex matched `.Q1`, misrouting Item 9's entire page (`9(A/B/C)`) to Item 1 (`0/10` marks lost on one paper).
5. **Skewed-Page Continuation Overwrite (`spatial_pages.py`)**:
   - A worksheet scanned at ~25° skew garbled its top prompt header, causing the monotonic sandwich guard to fall back to continuation carry-over (routing Page 5's `Q5A/5B/5C` onto `Q3` / `Q4`).
6. **Silent Blank-Drop Eviction & Recovery Re-Zeroing (`C2A`, `precision_finalize.py` + `gen_postpass.py`)**:
   - Inked pages whose OCR text became empty after prompt/boilerplate filtering were scored `0.0` with `confidence=0.95, reviewFlag=False` (preventing recovery). Even after triggering visual recovery, `finalize_question_breakdown_item()` re-zeroed the recovered answer because `ctx_prompt["studentAnswerEvidence"]` was still empty!
7. **Monochrome / B&W Teacher Checkmark (`✓`) vs Strikethrough Misread (`handwriting_ocr.py`, `gen_prompts.py`)**:
   - On black-and-white scans, large sweeping diagonal checkmarks (`✓`) drawn over correct solutions were misinterpreted as student strikethroughs and excluded from transcription.
8. **Optional Parenthesized Units & Math Double-Count Revocations (`precision_rubric.py`, `precision_gates.py`)**:
   - Edexcel optional parenthesized units like `(m)`, `(ms^-2)`, `(s)` were extracted as mandatory `requiredUnits`.
   - Prose single-clause anti-double-counting revoked legitimate multi-mark vector/calculus derivations (`M1 + A1` or `B1 + B1` quoted from one equation line).
9. **Pass-1 Reasoning Depth & Uncertainty-Gated Moderation**:
   - Running Pass 1 at `reasoningEffort="low"` with `microModerationMode="off"` left systematic under-scoring on hard handwritten mechanics/pure-maths scripts.

---

## 4. `v6.0.0` Architectural Solutions

1. **Compiled Item-Ordered MS Parser (`gradeforge/rubric_compiled.py`)**: Splits compiled PDFs by Page-1 index table, strictly filters neighboring-question bleed to `orig_q`, renumbers items sequentially (`1..N`), normalizes `4 ; (a)` prefixes, splits stacked `5a ; 5b ; 5c` pipe rows, strips trailing item-total absorption and `Way 2` duplication, reconciles Roman sub-parts, and records provenance (`compiledItemNumber`, `sourceOriginalQuestion`, `sourceSeries`).
2. **Rubric Cache Versioning & Compiled-Sum Protection (`rubric_cache.py`, `mark_budget.py`, `precision_rubric.py`)**: Bumps `COMPILER_SCHEMA_VERSION` to `"6.0.0-r3"`, preserves provenance metadata in `_extract_scoring_meta()`, protects sum-verified compiled MS items from noisy student-scan OCR brackets, lifts atomic-point caps (`max(12, max_marks + 2)`), balances point-sum deficits, and avoids misclassifying Edexcel coded math schemes into `optional_point_pool`.
3. **Page Order, Banner & Skew Resilience (`spatial_page_signals.py`, `spatial_pages.py`, `rubric_mapping.py`)**: Footer-first page-number extraction (`k / N`), single-PDF non-decreasing `Q#` safety guard, impossible/duplicate page rejection scoped to single-PDF uploads (preserving multi-file subset photo sorting), `.Q#` source-series banner protection, and 1-to-1 monotonic sandwich inference for skewed worksheets.
4. **Ink-Verified Visual Blank Recovery & Transient Retry (`gen_postpass.py`, `gen_retry.py`, `precision_finalize.py`)**: Flags inked blank-drops (`confidence=0.50`, `reviewFlag=True`, `blank_after_filter_needs_visual_check`), elevates `_recrop_priority` to `6.5` (`max_recrops=6`), attaches up to 2 crisp pages, feeds recovered `studentTranscription` back into `finalize_question_breakdown_item()` so it is never re-zeroed, adds 3-attempt jittered transient backoff, and retries silently omitted Pass-1 rows.
5. **Multimodal Fidelity & SymPy Sanity Checks (`handwriting_ocr.py`, `gen_prompts.py`, `precision_gates.py`, `math_units.py`)**: Distinguishes monochrome teacher checkmarks (`✓`) from student cancellations, strengthens multi-column strikethrough isolation and anti-autocorrect instructions, exempts parenthesized optional units unless units are explicitly mandated, exempts symbolic/Unicode math derivations from prose single-clause double-count revocations, protects multi-peak IR chemistry quotes, and adds `check_numeric_bound_contradiction()` (e.g. catching false claims like `"1.47 > pi/2"`).
6. **Evidence-Backed Default Reasoning Profile (`schemas.py`)**: Upgrades default `PrecisionOptions` to `reasoningEffort="medium"` and `microModerationMode="auto_uncertain"`.

---

## 5. Controlled 5-Paper A/B Ablation

Before running the final 43-paper verification, we isolated Round-2 deterministic fixes vs reasoning depth on the 5 largest-gap scripts from `v6.0.0-r1` (`478` marks total):

| Anonymized Script | Max | Gemini Pro | `r1-low` | `r2-low` | `r2-med + micro` | `Δ r1` | `Δ r2-low` | `Δ r2-med` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `WME02 HW Q12` (Candidate L) | 122 | 94 | 58.0 | 74.0 | **79.0** | `−36.0` | `−20.0` | **`−15.0`** |
| `WME02 HW Q10` (Candidate C) | 130 | 117 | 91.0 | 84.0 | **86.0** | `−26.0` | `−33.0` | `−31.0` |
| `WMA13 HW Functions` (Candidate B) | 76 | 69 | 43.0 | 43.0 | **49.0** | `−26.0` | `−26.0` | **`−20.0`** |
| `WMA13 2024 Oct` (Candidate B) | 75 | 56 | 35.0 | 35.0 | **41.0** | `−21.0` | `−21.0` | **`−15.0`** |
| `WFM02 Jan 2025` (Candidate B) | 75 | 61 | 44.0 | **53.0** | 50.0 | `−17.0` | **`−8.0`** | `−11.0` |
| **Total / Accuracy (`478` marks)** | **478** | **397** | **271.0 (`73.6%`)** | **289.0 (`77.4%`)** | **305.0 (`80.8%`)** | `−126` | `−108` | **`−92` (`−27%` MAE)** |

Deterministic fixes alone recovered **`+18.0` marks (`+3.8 pp`)** (e.g., Candidate L `Q9(A): 0 → 2`, `Q9(B): 0 → 4`, `WFM02 Q2(B): 0 → 2`, `WFM02 Q8(B): 0 → 2`). Upgrading to `medium + auto_uncertain` recovered **`+34.0` marks (`+7.1 pp`, MAE `25.2 → 18.4m`)** — and in the final 43-paper run actually finished **faster on average** (`986.9s` vs `1,061.8s` mean per paper).

---

## 6. Accuracy by Subject Group & Series (Final 43 / 43)

### 6.1 Subject Group Summary

| Subject Group | Papers | Total Marks | GF Final | Gemini Pro | `Δ` | MAE | Paper Acc | Sub-Q Mark-Pt Acc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **CAIE `9701` AS Chemistry** | 8 | 480 | 360 | 369 | `−9.0` | **1.88** | **96.88%** | **86.46%** |
| **Edexcel `WMA13` P3 Official** | 12 | 900 | 611 | 654 | `−43.0` | **4.92** | **93.44%** | **84.56%** |
| **Edexcel `WME02` M2 Custom HW** | 15 | 1,902 | 1,180 | 1,338 | `−158.0` | 10.53 | **91.69%** | — |
| **Edexcel `WMA13` Custom HW** | 6 | 429 | 260 | 318 | `−58.0` | 10.00 | **86.01%** | — |
| **Edexcel `WFM01/02` Further Pure** | 2 | 150 | 101 | 130 | `−29.0` | 14.50 | **80.67%** | `72.67%` |
| **All 43 Papers Combined** | **43** | **3,861** | **2,512** | **2,809** | **`−297.0`** | **7.47** | **91.69%** | **83.99%** (`692` sub-Qs) |

### 6.2 Series / Assignment Breakdown

| Series / Assignment | Type | Papers | Max | GF Final | Gemini Pro | `Δ` | MAE | Paper Acc |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `CAIE 9701/21 May-Jun 2025` | Official | 1 | 60 | 46 | 46 | `+0` | 0.00 | **100.00%** |
| `CAIE 9701/23 May-Jun 2025` | Official | 1 | 60 | 42 | 41 | `+1` | 1.00 | **98.33%** |
| `CAIE 9701/24 Oct-Nov 2025` | Official | 1 | 60 | 37 | 38 | `−1` | 1.00 | **98.33%** |
| `CAIE 9701/22 Feb-Mar 2025` | Official | 1 | 60 | 51 | 50 | `+1` | 1.00 | **98.33%** |
| `CAIE 9701/23 Oct-Nov 2025` | Official | 1 | 60 | 46 | 45 | `+1` | 1.00 | **98.33%** |
| `CAIE 9701/24 May-Jun 2025` | Official | 1 | 60 | 43 | 45 | `−2` | 2.00 | **96.67%** |
| `CAIE 9701/23 Oct-Nov 2024` | Official | 1 | 60 | 52 | 55 | `−3` | 3.00 | **95.00%** |
| `CAIE 9701/22 May-Jun 2025` | Official | 1 | 60 | 43 | 49 | `−6` | 6.00 | **90.00%** |
| `Edexcel WMA13/01 May-Jun 2022` | Official | 1 | 75 | 68 | 70 | `−2` | 2.00 | **97.33%** |
| `Edexcel WMA13/01 Oct 2023` (Set A) | Official | 1 | 75 | 60 | 63 | `−3` | 3.00 | **96.00%** |
| `Edexcel WMA13/01 Oct 2024` (Set A) | Official | 3 | 225 | 159 | 170 | `−11` | 3.67 | **95.11%** |
| `Edexcel WMA13/01 Oct 2024` (Set B) | Official | 5 | 375 | 230 | 245 | `−15` | 5.00 | **93.33%** |
| `Edexcel WMA13/01 Oct 2023` (Set B) | Official | 2 | 150 | 94 | 106 | `−12` | 9.00 | **88.00%** |
| `Edexcel WFM02/01 Jan 2025` | Official | 1 | 75 | 48 | 61 | `−13` | 13.00 | **82.67%** |
| `Edexcel WFM01/01 May-Jun 2023` | Official | 1 | 75 | 53 | 69 | `−16` | 16.00 | **78.67%** |
| `Edexcel WME02 Custom HW Q12` | Custom HW | 6 | 732 | 561 | 616 | `−55` | 9.17 | **92.49%** |
| `Edexcel WME02 Custom HW Q10` | Custom HW | 9 | 1,170 | 619 | 722 | `−103` | 11.44 | **91.20%** |
| `Edexcel WMA13 Custom HW Q7` | Custom HW | 3 | 201 | 130 | 151 | `−21` | 7.67 | **88.56%** |
| `Edexcel WMA13 Custom HW Functions` | Custom HW | 3 | 228 | 130 | 167 | `−37` | 12.33 | **83.77%** |

---

## 7. Complete Anonymized Before / After Table (24-Paper Subset)

| Series / Assignment | Candidate | Max | Gemini Pro | `v5.6.0` | `v6.0.0-r1` | **`v6.0.0` Final** | `Δ` vs Gem |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Edexcel WMA13 Custom HW Functions` | Candidate B | 76 | 69 | 18 (32.9%) | 43 (65.8%) | **48 (72.4%)** | `−21` |
| `Edexcel WMA13 Custom HW Functions` | Candidate O | 76 | 52 | 26 (65.8%) | 50 (97.4%) | **52 (100.0%)** | **`+0`** |
| `Edexcel WMA13 Custom HW Q7` | Candidate K | 67 | 44 | 14 (55.2%) | 35 (86.6%) | **32 (82.1%)** | `−12` |
| `Edexcel WMA13 Custom HW Q7` | Candidate O | 67 | 57 | 8 (26.9%) | 52 (92.5%) | **58 (98.5%)** | **`+1`** |
| `Edexcel WME02 Custom HW Q10` | Candidate A | 130 | 15 | 4 (91.5%) | 8 (94.6%) | **13 (98.5%)** | **`−2`** |
| `Edexcel WME02 Custom HW Q10` | Candidate H | 130 | 60 | 9 (60.8%) | 47 (90.0%) | **56 (96.9%)** | **`−4`** |
| `Edexcel WME02 Custom HW Q12` | Candidate C | 122 | 103 | 20 (32.0%) | 96 (94.3%) | **96 (94.3%)** | `−7` |
| `Edexcel WME02 Custom HW Q12` | Candidate M | 122 | 100 | 15 (30.3%) | 83 (86.1%) | **92 (93.4%)** | `−8` |
| `CAIE 9701/21 May-Jun 2025` | Candidate A | 60 | 46 | 42 (93.3%) | 43 (95.0%) | **46 (100.0%)** | **`+0`** |
| `CAIE 9701/22 Feb-Mar 2025` | Candidate A | 60 | 50 | 50 (100.0%) | 48 (96.7%) | **51 (98.3%)** | **`+1`** |
| `CAIE 9701/22 May-Jun 2025` | Candidate A | 60 | 49 | 48 (98.3%) | 44 (91.7%) | **43 (90.0%)** | `−6` |
| `CAIE 9701/23 Oct-Nov 2024` | Candidate A | 60 | 55 | 50 (91.7%) | 54 (98.3%) | **52 (95.0%)** | `−3` |
| `CAIE 9701/23 Oct-Nov 2025` | Candidate A | 60 | 45 | 42 (95.0%) | 40 (91.7%) | **46 (98.3%)** | **`+1`** |
| `CAIE 9701/24 May-Jun 2025` | Candidate A | 60 | 45 | 41 (93.3%) | 46 (98.3%) | **43 (96.7%)** | `−2` |
| `Edexcel WFM01/01 May-Jun 2023` | Candidate O | 75 | 69 | 62 (90.7%) | 60 (88.0%) | **53 (78.7%)** | `−16` |
| `Edexcel WFM02/01 Jan 2025` | Candidate B | 75 | 61 | 43 (76.0%) | 44 (77.3%) | **48 (82.7%)** | `−13` |
| `Edexcel WMA13/01 May-Jun 2022` | Candidate O | 75 | 70 | 68 (97.3%) | 69 (98.7%) | **68 (97.3%)** | `−2` |
| `Edexcel WMA13/01 Oct 2023` | Candidate K | 75 | 53 | 39 (81.3%) | 45 (89.3%) | **38 (80.0%)** | `−15` |
| `Edexcel WMA13/01 Oct 2023` | Candidate P | 75 | 53 | 48 (93.3%) | 45 (89.3%) | **56 (96.0%)** | **`+3`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate B | 75 | 56 | 40 (78.7%) | 35 (72.0%) | **41 (80.0%)** | `−15` |
| `Edexcel WMA13/01 Oct 2024` | Candidate D | 75 | 65 | 57 (89.3%) | 63 (97.3%) | **61 (94.7%)** | `−4` |
| `Edexcel WMA13/01 Oct 2024` | Candidate F | 75 | 41 | 37 (94.7%) | 46 (93.3%) | **44 (96.0%)** | **`+3`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate G | 75 | 45 | 37 (89.3%) | 47 (97.3%) | **47 (97.3%)** | **`+2`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate J | 75 | 38 | 33 (93.3%) | 32 (92.0%) | **37 (98.7%)** | **`−1`** |

---

## 8. Remaining Variance & Future Headroom

After eliminating Mark Scheme parsing errors (`0/43`), page-ordering/banner hijacks, blank-recovery re-zeroing, optional unit penalties, and math double-count revocations, the remaining `−6.91` marks/paper mean delta comes primarily from:
- **Strict exam-board vs holistic grader calibration** on multi-step Further Mathematics (`WFM01`/`WFM02`) and dense algebraic/mechanics follow-through chains (`ECF`), where GradeForge's conservative stage-local `M → dM → A` gates intentionally withhold dependent marks when an upstream method step is ambiguous or incomplete.
- **Dense cursive handwriting OCR** on low-contrast monochrome scans (where a single misread exponent or sign cascades across downstream `A` marks). Switching to higher reasoning effort (`high`/`xhigh`) or a frontier multimodal vision model further narrows this gap directly inside **API & Engine** settings.

All regression guards introduced for `v6.0.0` are covered in [`tests/test_v600_accuracy_architecture.py`](../tests/test_v600_accuracy_architecture.py).
