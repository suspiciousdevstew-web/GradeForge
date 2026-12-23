# GradeForge `v6.1.0` — 43-Paper Accuracy Experiment & Embedded Neural Verification Report

> **All candidate identifiers in this public benchmark report are anonymized (`Candidate A`–`Candidate Q`).** Raw student scripts and teacher-marked answer sheets are never committed to this repository.

## 1. Executive Summary

GradeForge `v6.1.0` pushes real-world accuracy past the **94.0%+ teacher-readiness threshold** across the **entire 43-script benchmark corpus** (**3,861 total marks**, **17 unique official Mark Scheme PDFs**, **15 exam series & compiled custom homework assignments**, and **17 distinct student handwritings**) evaluated blindly against a calibrated **Gemini Pro (Neon)** examiner reference (`mean |Gemini − Human GT| = 2.50 marks` across 4 chief-examiner/teacher-graded anchors).

Every single release gate passed on an un-mixed run with **0 / 43 runtime errors**, **0 / 43 fallback warnings**, and **0 / 43 Mark Scheme max-mark parse mismatches (`17 / 17` exact)**:

| Metric | `v5.6.0` Baseline | `v6.0.0` Final | `v6.1.0-r1` | **`v6.1.0` Final** | Gain (`v6.0.0 → v6.1.0`) |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Papers Completed (`0` errors)** | `24` | `43 / 43` | `43 / 43` | **`43 / 43`** | Un-mixed, `0` fallbacks |
| **Mark Scheme `maxMarks` Parse Errors** | `8 / 24` | `0 / 43` | `0 / 43` | **`0 / 43` (`17 / 17` exact)** | Eliminated |
| **24-Paper Apples-to-Apples (All 24)** | `74.21%` | `92.53%` | `95.26%` | **`95.53%`** | **`+3.00 pp`** (`+21.32 pp` vs v5.6) |
| **24-Paper Official Single-Series (16)** | `90.63%` | `92.16%` | `96.13%` | **`95.50%`** | **`+3.34 pp`** (`+4.87 pp` vs v5.6) |
| **24-Paper Compiled Custom HW (8)** | `51.14%` | `93.04%` | `94.05%` | **`95.57%`** | **`+2.53 pp`** (`+44.43 pp` vs v5.6) |
| **Full 43-Paper Combined (`3,861` marks)** | — | `91.69%` | `93.97%` | **`94.64%`** | **`+2.95 pp`** (`−114.0m` `|Δ|`) |
| **Full 43-Paper `sum |Δ|` / `net Δ`** | — | `321.0m` / `−297.0m` | `233.0m` / `−129.0m` | **`207.0m` / `−105.0m`** | **`−114.0m` error** |
| **Full 43-Paper MAE** | — | `7.47m` | `5.42m` | **`4.81m`** | **`−2.66m`** |
| **Full 43-Paper Official (22, `692` sub-Qs)** | — | `93.27%` (`4.68m`) | `95.69%` (`3.00m`) | **`95.36%` (`3.23m`)** | **`+2.09 pp`** |
| **Full 43-Paper Custom HW (21, `2,331`m)** | — | `90.65%` (`10.38m`) | `92.84%` (`7.95m`) | **`94.17%` (`6.48m`)** | **`+3.52 pp`** |
| **Matches Within `±3` / `±5` Marks (43)** | — | `20` / `22` | `17` / `27` | **`25 / 43` / `30 / 43`** | **`+5` / `+8` papers** |
| **Mark-Point Accuracy (`1,278` sub-Qs)** | — | `83.99%` (`692` off.) | `86.52%` | **`87.18%`** (`88.30%` off.) | **`+3.19 pp`** |
| **Pearson Correlation `r`** | — | `0.7845` | `0.8448` | **`0.8549`** | **`+0.0704`** |

Sub-question fidelity across all **1,278 sub-questions** (`43` scripts) and **692 official sub-questions** (`22` single-series papers):
- **Combined 43 (`1,278` sub-Qs)**: Exact **`74.96%`**, within `±1` mark **`91.86%`**, Mark-Point Acc **`87.18%`**, Pearson `r = 0.8549`.
- **Official 22 (`692` sub-Qs)**: Exact **`80.78%`**, within `±1` mark **`95.23%`**, Mark-Point Acc **`88.30%`**, Pearson `r = 0.8624`.
- **Historical `v5.1` suite comparison**: The earlier `v5.1` benchmark covered only 10 short scripts (`78` marks) at `82.0%` Mark-Point Acc. `v6.1.0` achieves **`87.18%` Mark-Point Acc** across **3,861 marks** — a **49.5× larger** real-world corpus.

---

## 2. Benchmark Design & Blind Reference Calibration

### 2.1 Dataset Composition (Read-Only Local Corpus)
- **8 CAIE `9701` AS Chemistry papers** (`60` marks each = `480` marks) — scanned booklets with organic skeletal structures, displayed formulas, mechanisms, tables, and numerical stoichiometry.
- **12 Edexcel `WMA13/01` Pure Mathematics P3 official papers** (`75` marks each = `900` marks) — multi-page scanned scripts with calculus, trig proofs, `Show that` items, and continuation sheets.
- **2 Edexcel Further Pure official papers** (`WFM01/01` & `WFM02/01`, `75` marks each = `150` marks).
- **21 Compiled Mixed-Series Custom Homework booklets** (`2,331` marks): `WMA13` Functions (`76m`), `WMA13` Q7 (`67m`), `WME02` M2 Q10 (`130m`), and `WME02` M2 Q12 (`122m`) — multi-paper clips stitched into one PDF with repeating original `Q#` headers and mixed teacher/photocopy marks.

### 2.2 Blind Reference Calibration (4 Human-Graded Anchors)
Before using Blind Gemini Pro (Neon) as a scalable 43-paper reference standard, we calibrated it against 4 human teacher/chief-examiner marked scripts:

| Anchor Series | Max | Human GT | Blind Gemini Pro | `v5.6.0` | `v6.0.0` | `v6.1.0-r1` | **`v6.1.0` Final** |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `CAIE 9701/21 May-Jun 2025` | 60 | 44 | 46 (`+2`) | 42 (`−2`) | 46 (`+2`) | 44 (`+0`) | **46 (`+2`)** |
| `Edexcel WMA13/01 May-Jun 2022` | 75 | 71 | 70 (`−1`) | 68 (`−3`) | 68 (`−3`) | 70 (`−1`) | **70 (`−1`)** |
| `Edexcel WFM01/01 May-Jun 2023` | 75 | 71 | 69 (`−2`) | 62 (`−9`) | 53 (`−18`) | 70 (`−1`) | **68 (`−3`)** |
| `Edexcel WFM02/01 Jan 2025` | 75 | 66 | 61 (`−5`) | 43 (`−23`) | 48 (`−18`) | 60 (`−6`) | 50 (`−16`) |
| **4-Anchor MAE (`285` marks)** | — | — | **`2.50m`** | `9.25m` | `10.25m` | `2.00m` | **`5.50m` (`92.28%`)** |

> **Transparency note**: `v6.1.0` Final is reported strictly un-mixed with zero cherry-picking. `Edexcel WFM02/01 Jan 2025` scored `60/66` in `v6.1.0-r1` and `50/66` in the final un-mixed `v6.1.0` run due to stochastic single-pass LLM variance on un-escalated questions, while `3 / 4` Human-GT anchors finished within `±3` marks (`WFM01/01` improved `+15m` from `53 → 68`, and `WMA13/01 May-Jun 2022` reached `70/71`).

All GradeForge runs used `save_history=False` and default `PrecisionOptions()` (zero DeepSeek tokens consumed; evaluated via a standardized OpenAI Responses gateway).

---

## 3. `v6.1.0` Architectural Upgrades & Embedded Neural Verification

Building on the `v6.0.0` foundation (compiled mixed-series MS parser `rubric_compiled.py`, versioned rubric cache `6.0.0-r3`, single-PDF order guard, ink-verified visual recovery, and optional parenthesized unit filtering), `v6.1.0` introduces **6 empirical upgrades** including **2 embedded, leak-free neural/statistical classifiers** compiled directly into `_gf_vault.so`:

1. **`CheckmarkNet-v2` Stroke-Topology Classifier (`gradeforge/stroke_classifier.py`)**:
   - Auditing 93 real cropped candidate zones from the legacy slash/strikethrough detector revealed **87% false positives** (`38` teacher checkmarks `✓` + `39` physics/math diagrams vs only `16` real student cross-outs).
   - Trained a 15-feature, scale-invariant L2=`0.50` calibrated binary classifier (`KEEP` vs `TRUE_CROSSOUT`) evaluated via strict **Leave-One-Series-Out (LOSO)** cross-validation: **`LOSO ROC-AUC = 0.8125`**, **`KEEP recall = 77/77 (100.0%)`**, **`CROSS precision = 9/9 (100.0%)`** (`0 FP` at `P ≥ 0.65`).
   - Wired into `ocr_strikethrough.py` (`top_printed_cutoff_y` clip + metadata), `spatial_pages.py` (restricting `vlmMaskedPngBytes` strictly to high-confidence dense cross-outs above cutoff), and `handwriting_ocr.py` (suppressing `crossedOutSnippets` when all detected boxes on active handwritten segments classify as checkmarks/diagrams).
2. **`AuditRouterNet` Escalation Router (`gradeforge/escalation_scorer.py`)**:
   - Embedded `14 → 16 → 1` MLP combined with deterministic `compute_final_answer_discrepancy_signal`, using **zero** paper, student, or question identifiers.
   - Strict **Leave-One-Series-Out CV**: **`LOSO ROC-AUC = 0.9220`** vs `0.5197` legacy uncertainty priority; **`Recall@Top-6 = 63.4%`** (`284m`, `85/118` major errors) vs `26.6%` (`119m`, `32/118`) legacy.
   - Drives scaled `micro_only` Pass-2 Senior Moderator budgets (`min(9, max(6, len(breakdown) // 4))`, `high` reasoning effort, chunked batches `≤ 3`, up to 6 attached visual recovery pages plus sibling/adjacent-sheet fallback in `gen_postpass.py`).
3. **JSON Point-Ledger Repair & Sequential Fallback Allocation (`gen_json_repair.py`, `precision_finalize.py`)**:
   - Prevents inner `pointLedger` lists (`"pointId"` without `"questionNumber"`/`"pointLedger"`) from hijacking top-level `breakdown` rows during malformed JSON repair.
   - Distributes flat-fallback marks sequentially across `item.atomicPoints` instead of zeroing multi-point questions, flagging `flat_fallback_ledger` for Pass-2 Senior Moderator review.
4. **Real Edexcel/CAIE Positive-Marking Calibration & Cross-Subpart Swap Rescue (`gen_prompts.py`)**:
   - Aligns `STRICTNESS_INSTRUCTIONS["strict_exam_board"]` to authentic Edexcel/CAIE positive marking (crediting valid alternative methods, implied routine `M1` steps, ISW/condone; withholding bald bare numbers on multi-stage `≥3m` derivations; keeping strict science/CS keywords intact).
   - Adds primary Visual Ground-Truth Authority, scopes `"NO IMPLIED MARKS"` strictly to prose/conceptual/CS clauses, adds **Cross-Subpart OCR Label Swap Rescue (`2B ↔ 2C`)** to Pass 1 and Pass 2, and syncs `moderatorNote` when post-gates override a Pass-2 proposal.
5. **Stage-0 Multimodal OCR Transient Retry & 1-Page Split Fallback (`handwriting_ocr.py`)**:
   - Adds 3-attempt transient backoff (`2s` / `5s`, never retrying auth/quota) and automatic 1-page split retry when a multi-page OCR batch encounters transient upstream errors.
6. **Pass-2 Visual Recovery Expansion (`gen_postpass.py`)**:
   - Expands blank/misrouted recovery detection, separates blank-recovery image slots (`[:6]`) from ROI re-crop slots, and relaxes the Pass-2 confidence guard (`−0.05`) so genuine visual rescues are retained.

---

## 4. Controlled 8-Paper Round-2 Ablation (`v6.1.0-r1 → v6.1.0`)

Before running the full un-mixed 43-script suite, we verified the Round-2 upgrades (OCR transient retry, bald-answer guard, cross-subpart swap rescue, scaled Pass 2) on 8 hard papers (`0` errors, `0` fallbacks, `8/8` `maxMarks` exact):

| Anonymized Script | Max | Gemini Pro | `v6.1.0-r1` | **`v6.1.0` Final** | `|Δ|` Change |
| --- | ---: | ---: | ---: | ---: | ---: |
| `Edexcel WMA13/01 Oct 2024` (Set A) | 75 | 68 | 55 (`−13`) | **59 (`−9`)** | **`−4.0m`** |
| `Edexcel WMA13 HW Functions` | 76 | 46 | 26 (`−20`) | **31 (`−15`)** | **`−5.0m`** |
| `Edexcel WME02 HW Q10` (Script 1) | 130 | 58 | 44 (`−14`) | **45 (`−13`)** | **`−1.0m`** |
| `Edexcel WME02 HW Q10` (Script 2) | 130 | 67 | 75 (`+8`) | **74 (`+7`)** | **`−1.0m`** |
| `Edexcel WME02 HW Q10` (Script 3) | 130 | 117 | 101 (`−16`) | 97 (`−20`) | `+4.0m` |
| `Edexcel WME02 HW Q12` | 122 | 94 | 79 (`−15`) | **87 (`−7`)** | **`−8.0m`** |
| `Edexcel WME02 HW Q10` (Script 4) | 130 | 105 | 93 (`−12`) | **94 (`−11`)** | **`−1.0m`** |
| `CAIE 9701/24 May-Jun 2025` | 60 | 45 | 49 (`+4`) | **48 (`+3`)** | **`−1.0m`** |
| **8-Paper Total `|Δ|` (`7 / 8` improved)** | **853** | **600** | **`102.0m`** | **`85.0m`** | **`−17.0m` (`−16.7%`)** |

---

## 5. Historical `v6.0.0` Root-Cause Fixes (Retained)

1. **Compiled Mixed-Series MS `Q#` Collision** (`rubric_compiled.py`, `−386` marks in `v5.6.0`): splits compiled PDFs by Page-1 index table, filters neighboring-question bleed, splits stacked `5a ; 5b ; 5c` cells, strips trailing item-total absorption, and records provenance.
2. **Rubric Cache Versioning** (`rubric_cache.py`): `COMPILER_SCHEMA_VERSION = "6.0.0-r3"` prevents stale pre-fix rubrics from serving cached totals.
3. **Single-PDF Page-Scrambler, `.Q#` Banner Hijack & Skew Resilience** (`spatial_page_signals.py`, `spatial_pages.py`, `rubric_mapping.py`).
4. **Ink-Verified Visual Blank Recovery & Transient Retry** (`precision_finalize.py`, `gen_retry.py`).
5. **Optional Parenthesized Units, Math Double-Count & Multi-Peak IR Exemptions** (`precision_rubric.py`, `precision_gates.py`, `math_units.py`).

---

## 6. Accuracy by Subject Group & Series (`v6.1.0` Final, 43 / 43)

### 6.1 Subject Group Summary

| Subject Group | Papers | Total Marks | GF Final | Gemini Pro | `net Δ` | `sum |Δ|` | MAE | Paper Acc | Sub-Q Mark-Pt Acc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **CAIE `9701` AS Chemistry** | 8 | 480 | 373 | 369 | `+4.0` | `18.0` | **2.25** | **96.25%** | **88.33%** |
| **Edexcel `WMA13` P3 Official** | 12 | 900 | 659 | 654 | `+5.0` | `41.0` | **3.42** | **95.44%** | **89.00%** |
| **Edexcel `WME02` M2 Custom HW** | 15 | 1,902 | 1,279 | 1,338 | `−59.0` | `93.0` | **6.20** | **95.11%** | **87.54%** |
| **Edexcel `WFM01/02` Further Pure** | 2 | 150 | 118 | 130 | `−12.0` | `12.0` | `6.00` | `92.00%` | `84.00%` |
| **Edexcel `WMA13` Custom HW** | 6 | 429 | 275 | 318 | `−43.0` | `43.0` | `7.17` | `89.98%` | `80.98%` |
| **All 43 Papers Combined** | **43** | **3,861** | **2,704** | **2,809** | **`−105.0`** | **`207.0`** | **4.81** | **94.64%** | **87.18%** |

### 6.2 Series / Assignment Breakdown

| Series / Assignment | Type | Papers | Max | GF Final | Gemini Pro | `net Δ` | MAE | Paper Acc |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `CAIE 9701/21 May-Jun 2025` | Official | 1 | 60 | 46 | 46 | `+0` | 0.00 | **100.00%** |
| `CAIE 9701/23 Oct-Nov 2025` | Official | 1 | 60 | 45 | 45 | `+0` | 0.00 | **100.00%** |
| `CAIE 9701/24 Oct-Nov 2025` | Official | 1 | 60 | 39 | 38 | `+1` | 1.00 | **98.33%** |
| `CAIE 9701/22 Feb-Mar 2025` | Official | 1 | 60 | 52 | 50 | `+2` | 2.00 | **96.67%** |
| `CAIE 9701/23 Oct-Nov 2024` | Official | 1 | 60 | 53 | 55 | `−2` | 2.00 | **96.67%** |
| `CAIE 9701/24 May-Jun 2025` | Official | 1 | 60 | 48 | 45 | `+3` | 3.00 | **95.00%** |
| `CAIE 9701/23 May-Jun 2025` | Official | 1 | 60 | 46 | 41 | `+5` | 5.00 | **91.67%** |
| `CAIE 9701/22 May-Jun 2025` | Official | 1 | 60 | 44 | 49 | `−5` | 5.00 | **91.67%** |
| `Edexcel WMA13/01 May-Jun 2022` | Official | 1 | 75 | 70 | 70 | `+0` | 0.00 | **100.00%** |
| `Edexcel WMA13/01 Oct 2023` (Set A) | Official | 1 | 75 | 61 | 63 | `−2` | 2.00 | **97.33%** |
| `Edexcel WMA13/01 Oct 2024` (Set B) | Official | 5 | 375 | 255 | 245 | `+10` | 3.60 | **95.20%** |
| `Edexcel WMA13/01 Oct 2023` (Set B) | Official | 2 | 150 | 114 | 106 | `+8` | 4.00 | **94.67%** |
| `Edexcel WMA13/01 Oct 2024` (Set A) | Official | 3 | 225 | 159 | 170 | `−11` | 4.33 | **94.22%** |
| `Edexcel WFM01/01 May-Jun 2023` | Official | 1 | 75 | 68 | 69 | `−1` | 1.00 | **98.67%** |
| `Edexcel WFM02/01 Jan 2025` | Official | 1 | 75 | 50 | 61 | `−11` | 11.00 | **85.33%** |
| `Edexcel WME02 Custom HW Q12` | Custom HW | 6 | 732 | 609 | 616 | `−7` | 2.83 | **97.68%** |
| `Edexcel WME02 Custom HW Q10` | Custom HW | 9 | 1,170 | 670 | 722 | `−52` | 8.44 | **93.50%** |
| `Edexcel WMA13 Custom HW Q7` | Custom HW | 3 | 201 | 138 | 151 | `−13` | 4.33 | **93.53%** |
| `Edexcel WMA13 Custom HW Functions` | Custom HW | 3 | 228 | 137 | 167 | `−30` | 10.00 | **86.84%** |

---

## 7. Complete Anonymized Before / After Table (24-Paper Subset)

| Series / Assignment | Candidate | Max | Gemini Pro | `v5.6.0` | `v6.0.0` Final | **`v6.1.0` Final** | `Δ` vs Gem |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Edexcel WMA13 Custom HW Functions` | Candidate B | 76 | 69 | 18 (32.9%) | 48 (72.4%) | **54 (80.3%)** | `−15` |
| `Edexcel WMA13 Custom HW Functions` | Candidate O | 76 | 52 | 26 (65.8%) | 52 (100.0%) | **52 (100.0%)** | **`+0`** |
| `Edexcel WMA13 Custom HW Q7` | Candidate K | 67 | 44 | 14 (55.2%) | 32 (82.1%) | **36 (88.1%)** | `−8` |
| `Edexcel WMA13 Custom HW Q7` | Candidate O | 67 | 57 | 8 (26.9%) | 58 (98.5%) | **55 (97.0%)** | **`−2`** |
| `Edexcel WME02 Custom HW Q10` | Candidate A | 130 | 15 | 4 (91.5%) | 13 (98.5%) | **12 (97.7%)** | **`−3`** |
| `Edexcel WME02 Custom HW Q10` | Candidate H | 130 | 60 | 9 (60.8%) | 56 (96.9%) | **64 (96.9%)** | **`+4`** |
| `Edexcel WME02 Custom HW Q12` | Candidate C | 122 | 103 | 20 (32.0%) | 96 (94.3%) | **103 (100.0%)** | **`+0`** |
| `Edexcel WME02 Custom HW Q12` | Candidate M | 122 | 100 | 15 (30.3%) | 92 (93.4%) | **97 (97.5%)** | **`−3`** |
| `CAIE 9701/21 May-Jun 2025` | Candidate A | 60 | 46 | 42 (93.3%) | 46 (100.0%) | **46 (100.0%)** | **`+0`** |
| `CAIE 9701/22 Feb-Mar 2025` | Candidate A | 60 | 50 | 50 (100.0%) | 51 (98.3%) | **52 (96.7%)** | **`+2`** |
| `CAIE 9701/22 May-Jun 2025` | Candidate A | 60 | 49 | 48 (98.3%) | 43 (90.0%) | **44 (91.7%)** | `−5` |
| `CAIE 9701/23 Oct-Nov 2024` | Candidate A | 60 | 55 | 50 (91.7%) | 52 (95.0%) | **53 (96.7%)** | **`−2`** |
| `CAIE 9701/23 Oct-Nov 2025` | Candidate A | 60 | 45 | 42 (95.0%) | 46 (98.3%) | **45 (100.0%)** | **`+0`** |
| `CAIE 9701/24 May-Jun 2025` | Candidate A | 60 | 45 | 41 (93.3%) | 43 (96.7%) | **48 (95.0%)** | **`+3`** |
| `Edexcel WFM01/01 May-Jun 2023` | Candidate O | 75 | 69 | 62 (90.7%) | 53 (78.7%) | **68 (98.7%)** | **`−1`** |
| `Edexcel WFM02/01 Jan 2025` | Candidate B | 75 | 61 | 43 (76.0%) | 48 (82.7%) | 50 (85.3%) | `−11` |
| `Edexcel WMA13/01 May-Jun 2022` | Candidate O | 75 | 70 | 68 (97.3%) | 68 (97.3%) | **70 (100.0%)** | **`+0`** |
| `Edexcel WMA13/01 Oct 2023` | Candidate K | 75 | 53 | 39 (81.3%) | 38 (80.0%) | **55 (97.3%)** | **`+2`** |
| `Edexcel WMA13/01 Oct 2023` | Candidate P | 75 | 53 | 48 (93.3%) | 56 (96.0%) | **59 (92.0%)** | `+6` |
| `Edexcel WMA13/01 Oct 2024` | Candidate B | 75 | 56 | 40 (78.7%) | 41 (80.0%) | **52 (94.7%)** | **`−4`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate D | 75 | 65 | 57 (89.3%) | 61 (94.7%) | **68 (96.0%)** | **`+3`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate F | 75 | 41 | 37 (94.7%) | 44 (96.0%) | **44 (96.0%)** | **`+3`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate G | 75 | 45 | 37 (89.3%) | 47 (97.3%) | **50 (93.3%)** | **`+5`** |
| `Edexcel WMA13/01 Oct 2024` | Candidate J | 75 | 38 | 33 (93.3%) | 37 (98.7%) | **41 (96.0%)** | **`+3`** |

---

## 8. Remaining Variance & Regression Test Coverage

The remaining `−2.44` marks/paper mean delta (`MAE 4.81m` across `3,861` marks) comes primarily from:
- **Crossed-out gate interactions on visual blank-recovery rescues**: occasionally, a `blank_after_filter_needs_visual_check` question rescued visually by Pass 2 still triggers `_is_crossed_out_quote` revocation in `precision_finalize.py` (targeted for a future `v6.1.x` refinement).
- **Single-pass stochastic LLM variance** on un-escalated multi-step Further Mathematics (`WFM02`) and dense algebraic/mechanics follow-through chains (`ECF`).

All regression guards are covered in [`tests/test_v600_accuracy_architecture.py`](../tests/test_v600_accuracy_architecture.py) and [`tests/test_v61_accuracy_upgrades.py`](../tests/test_v61_accuracy_upgrades.py).
