# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional
from .narrative import language_instructions
from .precision import (
    EXAM_BOARD_GUIDANCE,
    detect_subject_grading_regime,
    finalize_question_breakdown_item,
    normalize_question_key,
    verifier_row,
)
from .schemas import BreakdownItem, MarkingResult, PrecisionOptions
from .utils import truncate_middle
from .gen_reorg_and_batches import (
    _compress_image_for_gemini,
    _select_images_for_batch,
)
from .gen_json_repair import (
    _invoke_json_with_repair,
)


STRICTNESS_INSTRUCTIONS: dict[str, str] = {
    "strict_exam_board": (
        "OFFICIAL EXAM-BOARD POSITIVE-MARKING STANDARD (EDEXCEL / CAIE): Enforce Reject/Do-not-accept terms, "
        "exact required scientific/CS technical keywords (in Biology, Chemistry, CS theory), 'Show that'/'Prove'/CSO/"
        "'show all stages' gates, and command-word depth strictly. HOWEVER, apply genuine positive marking on "
        "Mathematics/Mechanics/Physics calculations: (1) credit ANY mathematically valid alternative method (e.g. "
        "SUVAT kinematics instead of Work-Energy, vector vs Cartesian, alternative trig identities) for full equivalent "
        "M + A marks unless the question stem explicitly mandates a specific method; (2) on non-proof calculations that "
        "do NOT explicitly require 'show all stages'/'detailed reasoning'/'calculator solutions not acceptable', an exact "
        "correct final answer supported by at least one valid concise equation/step (or on a short 1-2 mark calculation) "
        "IMPLIES the preceding routine M1 mark(s); HOWEVER, a completely bald bare number with ZERO working or equations on "
        "a multi-stage >= 3-mark M1...dM1 A1 calculation scores 0; (3) apply ISW (ignore "
        "subsequent harmless rewriting once the correct answer is reached) and condone missing optional parenthesized units."
    ),
    "standard_balanced": (
        "BALANCED ACADEMIC STANDARD: Require clear evidence for every atomic mark point, while crediting unambiguous "
        "technical synonyms / OWTTE (or words to that effect) and clear mathematical equivalents."
    ),
    "generous_formative": (
        "FORMATIVE DIAGNOSTIC STANDARD: Award partial credit (0.5) where genuine conceptual progress is evident, "
        "while still listing exact exam-board gaps in missingPoints and studentComment."
    ),
}


def _build_subject_grading_guidance(subject: str, question_contexts: list[dict[str, Any]]) -> list[str]:
    """Infer discipline-specific and graphic/table/flowchart Chief-Examiner marking policies across all subjects."""
    criteria_blob = "\n".join(
        f"{c.get('questionStem', '')}\n{c.get('criteria', '')}\n{c.get('selectionRule', '')}\n{c.get('studentAnswerEvidence', '')}"
        for c in question_contexts
    )
    blob = f"{subject or ''}\n{criteria_blob}".lower()
    regime = detect_subject_grading_regime(subject, criteria_blob)
    bullets: list[str] = []

    if regime == "math_equivalence":
        bullets.append(
            "MATHEMATICS FLEXIBLE REPRESENTATION EQUIVALENCE (CRITICAL): NEVER hunt for rigid literal string formatting against shorthand mark-scheme targets! "
            "Credit ANY mathematically equivalent or clearly corresponding representation unless the mark scheme explicitly rejects that form (`not (7, 0)`, `must be an equation`, `cao` exact form): "
            "e.g., writing a coordinate point `A(0, 7)` or `(0, 7)` when the scheme writes `7` or `y = 7` for a y-coordinate/y-intercept; writing `B(9/k, -2)`, `(9/k, 0)`, or `x = 9/k` when the scheme writes `9/k`; "
            "writing improper fractions vs decimals (`k > 18/5` or `18/5 < k` when the scheme writes `k > 3.6`); unordered roots (`x = 5, 2` vs `{2, 5}`); column vectors vs `i, j, k`; and algebraically equivalent expressions. "
            "On multi-target items (such as two B1 answers `7` and `9/k`), ALWAYS award partial credit (`1/2`) when one target is answered in any valid form even if the other target is missing!"
        )
    elif regime == "strict_science_keywords":
        bullets.append(
            "STRICT SCIENCE & CS TECHNICAL KEYWORD GATE (CRITICAL): In Biology, Chemistry, Physics definitions/explanations, and Computer Science theory, "
            "marks are awarded STRICTLY on required scientific and technical keywords! Even when a student's everyday description is conceptually right, "
            "if they omit the required technical term(s) from the mark scheme (e.g., omitting `'active site'`, `'enzyme-substrate complex'`, `'water potential'`, `'osmosis'`, `'partially permeable'`, `'activation energy'`, `'electronegativity'`, `'hydrogen bonding'`, `'coherent'`, `'path difference'`, `'encapsulation'`, `'virtual memory'`), "
            "you MUST award `0` for that mark point unless an explicit `OR` / `accept` / `owtte` / `'idea of'` branch permits non-technical wording."
        )

    if any(k in blob for k in ("level-of-response", "level 1", "level 2", "level 3", "band 1", "band 2", "ao1", "ao2", "ao3", "一类卷")):
        bullets.append(
            "LEVEL-OF-RESPONSE (LoR) / ESSAY & HUMANITIES RUBRICS: Levels/Bands are mutually exclusive vertical tiers, NEVER additive points! "
            "Determine the single best-fit Level band first from argument depth, textual/historical/case evidence, and two-sided evaluation, then fine-tune the numerical score within that band."
        )
    if any(k in blob for k in ("physic", "circuit", "force", "velocity", "momentum", "ohm", "volt", "wavelength", "m/s", "m s^-1")):
        bullets.append(
            "PHYSICS & ENGINEERING: Credit formula/principle (C1/M1) -> substitution -> final value with SI unit (A1). "
            "Accept dimensionally equivalent unit prefixes (e.g. 300 mA == 0.3 A) unless a specific unit is demanded; power-of-10 prefix errors lose A1 while keeping M1. Check force/ray/circuit diagram arrows and polarity."
        )
    if any(k in blob for k in ("chem", "mol", "enthalpy", "organic", "alkene", "ester", "hydrolysis", "isomer", "polymer", "ion", "titration", "oxidation", "(aq)")):
        bullets.append(
            "CHEMISTRY & ORGANIC SKELETAL / MECHANISM GRAPHICS: Verify balanced stoichiometry, state symbols (s)/(l)/(g)/(aq) when required, exact ionic charges (e.g. Mg^2+, SO4^2-), "
            "mandatory +/- sign on enthalpy ΔH, reversible arrows (⇌) where required, structural vs molecular formula distinction, and curly-arrow start/end accuracy (arrow tail at lone pair or covalent bond, head at electrophilic atom/bond). "
            "FOR HAND-DRAWN SKELETAL & DISPLAYED STRUCTURES: When a comparison card is attached with an `OFFICIAL MARK SCHEME TARGET DIAGRAM` (top navy panel) and `STUDENT HANDWRITTEN / DRAWN ANSWER` (bottom emerald panel), compare topological connectivity directly (NEVER credit the top reference panel if the bottom student panel is blank). "
            "SKELETAL ESTER OXYGEN (`-O-`) & ALKYL CONNECTIVITY (CRITICAL): In skeletal formulas, EVERY ester linkage `-C(=O)-O-C-` MUST explicitly include a closed in-chain `'O'` atom covalently bonded on BOTH sides (`C(=O)—O` and `O—C`). If a `C=O` carbonyl leads into bent/hooked skeletal lines without a closed in-chain `'O'` letter, that linkage is a KETONE (NOT an ester link—withhold the ester-link mark!). Also check unbroken covalent attachment (a floating `/\\` disconnected by a gap from `'O'` or an extra terminal bend/3-carbon propyl chain fails `rest of structure correct`). Count connected skeletal carbon vertices accurately: `—O` attached to 1 intermediate vertex (`CH2`) + 1 terminal end (`CH3`) = ETHYL (`-CH2CH3`), whereas a single unbent line from `—O` to a free end = METHYL (`-CH3`)."
        )
    if any(k in blob for k in ("bio", "cell", "enzyme", "active site", "osmosis", "water potential", "atp", "allele", "mitosis")):
        bullets.append(
            "BIOLOGY: Enforce exact biological terminology (e.g. 'active site' not 'enzyme surface', 'water potential' where required, 'releases energy / synthesizes ATP' rather than 'produces/creates energy') and verify diagram label lines."
        )
    if any(k in blob for k in ("computer", "sql", "select ", "binary", "two's complement", "logic", "gate", "pseudocode", "assembler", "lan")):
        bullets.append(
            "COMPUTER SCIENCE: Credit logically valid pseudocode/algorithms with minor syntax flexibility, EXCEPT enforce strict syntax on SQL (`WHERE col = 'A' OR col = 'B'`), Boolean algebra, Regex, and binary/hex representation. "
            "Verify logic gate shapes/bubbles, trace-table rows, and contrasting components (`Server` vs `Client` vs `Switch`, `RAM` vs `ROM`, `Compiler` vs `Interpreter`)."
        )
    if any(k in blob for k in ("econ", "business", "inflation", "elasticity", "supply", "demand", "fiscal", "monetary", "gdp")):
        bullets.append(
            "ECONOMICS / BUSINESS / GEOGRAPHY: Require complete analytical chains (`Cause -> Mechanism -> Outcome`), explicit case-study/data application (AO2) when data is given, "
            "two-sided evaluation + justified judgement (AO4) on Evaluate/Assess items, and verify graph axis labels, shift direction, and equilibria."
        )
    if any(k in blob for k in ("flowchart", "flow chart", "[flowchart]", "oval", "parallelogram", "diamond", "->")):
        bullets.append(
            "FLOWCHARTS & PROCESS DIAGRAMS: Check standard symbol shapes where required (`Oval` = Start/Stop, `Parallelogram` = Input/Output, `Rectangle` = Process, `Diamond` = Decision), "
            "trace every `->` arrow from Start to Stop with test values, require explicit `Yes`/`No` (`True`/`False`) labels on BOTH exits of every decision diamond (withhold decision/branch mark if unlabeled or swapped), check loop-back arrow destinations, and apply ECF on downstream boxes where permitted."
        )
    if any(k in blob for k in ("table", "[table]", "trace", "truth table", "ledger", "debit", "credit", "[table-row:")):
        bullets.append(
            "TABLES, TRACE TABLES, TRUTH TABLES & LEDGERS: Grade cell-by-cell and column-by-column preserving empty cells (`∅`), never credit pre-printed header/example rows, "
            "and verify variable initialization, iteration order, and consistent column follow-through (ECF) when one early trace/ledger error propagates accurately."
        )
    if any(k in blob for k in ("graph", "chart", "plot", "sketch", "histogram", "scatter", "bar chart", "pie chart", "best fit", "[chart/graph]")):
        bullets.append(
            "CHARTS & PLOTTED GRAPHS: Check axis labels + units + linear uniform scales, plotted coordinates/bar heights/pie sector angles against data, "
            "smooth curve vs ruled line of best fit vs contiguous histogram bars (frequency density) vs gapped bar chart, and curve shifts/equilibria."
        )
    if any(k in blob for k in ("diagram", "circuit", "gate", "tree", "venn", "state", "erd", "punnett", "label a:", "[logic circuit]")):
        bullets.append(
            "STRUCTURED DIAGRAMS: Verify exact label-line pointer targets, logic gate shapes/bubbles, probability tree branch sums & path products, "
            "Venn set intersections/complements, and ERD (`1:1`/`1:M`/`M:N`) or state-transition arrows."
        )
    bullets.append(
        "MCQs, MATCHING LINES & VISUAL TRANSCRIPTIONS: Credit `[Selected]`, `[Matching Lines]`, `[Table]`, `[Flowchart]`, `[Chart/Graph]`, and `[Diagram]` evidence transcribed from the script or seen directly on attached page images. "
        "If a student ticks/selects MORE options than requested (e.g. two boxes on 'Tick ONE box' or an extra wrong matching line), withhold the affected mark per the exam-board extra-response rule."
    )
    return bullets


def build_local_vlm_lean_grading_prompt(
    *,
    subject: str,
    report_language: str,
    precision: PrecisionOptions,
    question_contexts: list[dict[str, Any]],
    prior_subparts: list[dict[str, Any]],
    has_attached_images: bool = False,
) -> str:
    """
    Offline Hybrid 3A Chief-Examiner prompt engineered specifically for on-device Qwen3-VL-2B/4B
    with crisp cropped sub-question images + OpenCV/Topology signals:
    - Enforces Exp_3A visual purity (omits raw noisy OCR text hints when visual crops are attached).
    - Emits clean visual `studentTranscription` for the workbench `.qa-scanned-box`.
    - Uses intelligent LLM examiner reasoning (flexible mathematical equivalence vs. strict science keywords)
      rather than rigid literal string matching.
    """
    items_spec = []
    for ctx in question_contexts:
        det = ctx.get("deterministicSignals") or {}
        s_meta = ctx.get("scoringMeta") or {}
        conj_map = s_meta.get("conjunctsByPoint") if isinstance(s_meta, dict) else None
        atomic_out: list[dict[str, Any]] = []
        for pt in (ctx.get("atomicPoints") or []):
            pt_d: dict[str, Any] = {
                "pointId": pt["pointId"],
                "markCode": pt.get("markCode", ""),
                "maxMarks": pt["maxMarks"],
                "requirement": str(pt["requirement"])[:200],
            }
            if pt.get("acceptedEquivalents"):
                pt_d["acceptedEquivalents"] = [str(x)[:95] for x in pt["acceptedEquivalents"][:5]]
            if pt.get("examinerNote") and re.search(
                r"(?i)\b(?:intermediate|calculator|unacceptable|do\s+not|reject|must|scores|without\s+sight)\b",
                str(pt["examinerNote"]),
            ):
                pt_d["examinerNote"] = str(pt["examinerNote"])[:240]
            if isinstance(conj_map, dict) and conj_map.get(pt["pointId"]):
                pt_d["requiredConjunctsAND"] = [str(x)[:95] for x in conj_map[pt["pointId"]][:4]]
            atomic_out.append(pt_d)
        entry: dict[str, Any] = {
            "questionNumber": ctx["questionNumber"],
            "maxQuestionMarks": ctx["maxQuestionMarks"],
            "atomicMarkPoints": atomic_out,
        }
        if isinstance(s_meta, dict) and s_meta.get("alternativeRoutes"):
            entry["alternativeRoutesOR"] = [str(r)[:180] for r in s_meta["alternativeRoutes"][:3]]
        if ctx.get("maxSelectablePoints"):
            entry["maxSelectablePoints"] = ctx["maxSelectablePoints"]
            entry["selectionRule"] = str(ctx.get("selectionRule") or "")[:180]
        if ctx.get("markTogetherSiblings"):
            entry["markTogetherWith"] = ctx["markTogetherSiblings"]
        if ctx.get("questionStem"):
            entry["questionStem"] = str(ctx["questionStem"])[:220]
        if ctx.get("rejectedTerms"):
            entry["rejectedTerms"] = list(ctx["rejectedTerms"])[:6]
        # Exp_3A Rule: only include text ocrHint when no visual image crop is attached!
        if not has_attached_images and str(ctx.get("studentAnswerEvidence") or "").strip():
            entry["ocrHint"] = str(ctx["studentAnswerEvidence"])[:360]
        if det.get("openCvGraphAnalysis"):
            entry["graphCv"] = det["openCvGraphAnalysis"]
        if det.get("onDeviceVisualScan"):
            entry["onDeviceVisualScan"] = str(det["onDeviceVisualScan"])[:260]
        if det.get("vectorStructureTopology"):
            entry["vectorStructureTopology"] = str(det["vectorStructureTopology"])[:240]
        if det.get("vectorZeroStudentInk"):
            entry["isBlankZone"] = True
        items_spec.append(entry)

    has_opt_pool = any(bool(c.get("maxSelectablePoints")) for c in question_contexts)
    opt_pool_note = (
        "\n- OPTIONAL CANDIDATE POOLS (OPT1..OPTN / maxSelectablePoints): These are alternative acceptable points that COULD earn 1 mark each, strictly capped at maxQuestionMarks total. Award 1 mark per distinct matched option up to maxQuestionMarks; unchosen options are NOT missing errors."
        if has_opt_pool
        else ""
    )
    lang_note = (
        "Write rationale/reasoning/studentComment in concise Simplified Chinese."
        if report_language == "zh"
        else "Write rationale (<=10 words), reasoning (<=20 words), and studentComment (<=16 words) in concise English."
    )
    ecf_note = f"\nPrior sub-part context (for ECF if FT allowed): {json.dumps(prior_subparts, ensure_ascii=False)}" if prior_subparts else ""
    target_qs_str = ", ".join(str(c["questionNumber"]) for c in question_contexts)
    img_rule = (
        f"- VISUAL (`{target_qs_str}` ONLY): Read ONLY handwritten ink/drawings for `{target_qs_str}` from the attached image(s) into `studentTranscription` (skip other sub-parts, printed prompts/'Show that' targets, and crossed-out `[X]` work; if blank/`isBlankZone=true`, award `0`)."
        if has_attached_images
        else "- Grade from `ocrHint` against `atomicMarkPoints`; award `0` if blank."
    )
    lean_blob = "\n".join(f"{c.get('questionStem', '')}\n{c.get('criteria', '')}" for c in question_contexts)
    lean_regime = detect_subject_grading_regime(subject, lean_blob)
    regime_rule = (
        "- MATH EQUIVALENCE (NOT LITERAL MATCH): Reason like a human examiner—credit ANY mathematically equivalent representation unless `rejectedTerms` forbids it (e.g. `A(0, 7)`/`(0, 7)` for `7`/`y=7`; `B(9/k, -2)` for `9/k`; `k > 18/5` for `k > 3.6`; equivalent derivatives/identities). Never require raw LaTeX tokens (`frac`). Award partial credit (`1/2`, `M1 A0`) when one target/method holds.\n"
        if lean_regime == "math_equivalence"
        else (
            "- STRICT SCIENCE/CS KEYWORDS: Award `0` on Biology/Chemistry/Physics/CS prose points if required technical terms (e.g. `'active site'`, `'enzyme-substrate complex'`, `'water potential'`, `'activation energy'`) are omitted without an explicit `OR`/`owtte` branch.\n"
            if lean_regime == "strict_science_keywords"
            else ""
        )
    )
    first_ctx = question_contexts[0]
    all_pids = [str(pt["pointId"]) for pt in (first_ctx.get("atomicPoints") or [])] or ["P1"]
    pids_str = ", ".join(all_pids)
    n_pts = len(all_pids)
    sample_p2 = (
        f',{{"pointId":"{all_pids[1]}","markCode":"{first_ctx["atomicPoints"][1].get("markCode", "A1")}","status":"not_awarded",'
        f'"awardedMarks":0.0,"maxMarks":{float(first_ctx["atomicPoints"][1]["maxMarks"]):g},"verbatimQuote":"","rationale":"short reason"}}'
        if len(first_ctx.get("atomicPoints") or []) >= 2
        else ""
    )
    sample_p1_code = (first_ctx.get("atomicPoints") or [{}])[0].get("markCode", "M1") or "M1"
    sample_p1_max = float((first_ctx.get("atomicPoints") or [{"maxMarks": 1.0}])[0].get("maxMarks", 1.0))
    return (
        f"/no_think\n"
        f"Official {subject} Chief Examiner ({precision.markGranularity:g}-mark steps).\n"
        f"{img_rule}{opt_pool_note}\n"
        f"{regime_rule}"
        f"- Score EVERY atomic mark point [{pids_str}] ({n_pts} total) inside `pointLedger`: set `awardedMarks` = `maxMarks` when `status` is `\"awarded\"`, or `0.0` when `\"not_awarded\"`, and set `marks` = sum of `awardedMarks` (0 to {first_ctx['maxQuestionMarks']:g}).\n"
        f"- `OR`/`/`/`acceptedEquivalents` = ANY ONE branch earns credit; `AND` / `both X and Y` = ALL clauses required. MULTI-LINE COMBINED ANSWERS: Read all lines of a student's answer together as ONE combined response—if a mark requires multiple values (e.g. `both 1 and 2`) and the student writes `1` on one line and `2` on the next line (with or without `and`/commas), combine them and award FULL marks (never score each line alone as half-correct `0` marks or a contradiction!).\n"
        f"- Put clean student work in `studentTranscription` and exact quotes in `verbatimQuote`. {lang_note}{ecf_note}\n\n"
        f"Rubric:\n{json.dumps(items_spec, ensure_ascii=False)}\n\n"
        f"Return ONE JSON object for `{first_ctx['questionNumber']}` (`pointLedger` MUST include all {n_pts} points [{pids_str}]):\n"
        f'{{"breakdown":[{{"questionNumber":"{first_ctx["questionNumber"]}","marks":{sample_p1_max:g},"confidence":0.93,'
        f'"studentTranscription":"clean student work",'
        f'"evidence":["quote"],"pointLedger":[{{"pointId":"{all_pids[0]}","markCode":"{sample_p1_code}","status":"awarded",'
        f'"awardedMarks":{sample_p1_max:g},"maxMarks":{sample_p1_max:g},"verbatimQuote":"student ink","rationale":"short reason"}}{sample_p2}],'
        f'"reasoning":"credited/missed points","missingPoints":[],"studentComment":"short fix or Full marks."}}]}}'
    )


def build_precision_grading_prompt(
    *,
    subject: str,
    max_marks: float,
    question_paper_text: str,
    marker_specs_text: str,
    manual_context: str,
    report_language: str,
    precision: PrecisionOptions,
    question_contexts: list[dict[str, Any]],
    prior_subparts: list[dict[str, Any]],
    has_attached_images: bool = False,
    compact_mode: bool = False,
    paper_question_topics: Optional[list[dict[str, str]]] = None,
) -> str:
    lang_rules = language_instructions(report_language)
    board_rules = EXAM_BOARD_GUIDANCE.get(precision.examBoard, EXAM_BOARD_GUIDANCE["auto"])
    strictness_rules = STRICTNESS_INSTRUCTIONS.get(precision.strictness, STRICTNESS_INSTRUCTIONS["strict_exam_board"])

    policy_bullets = [
        f"Exam Board Protocol: {board_rules}",
        f"Strictness Profile: {strictness_rules}",
        f"Mark Granularity: round every point and question mark to multiples of {precision.markGranularity:g}.",
        f"Numeric Rounding Tolerance: accept numeric values within ±{precision.numericTolerancePercent:g}% of mark-scheme value unless mark code is CAO (Correct Answer Only).",
    ]
    if precision.enforceCommandWords:
        policy_bullets.append(
            "Command-Word Enforcement: For 'Explain', require an explicit causal mechanism/reason ('because/therefore/so that'), not just a bare statement. "
            "For 'Calculate/Derive', check formula/substitution for M-marks and final value for A-marks. For 'Evaluate/Compare', require comparative/two-sided points."
        )
    if precision.enforceUnitsAndSigFigs:
        policy_bullets.append(
            "Units & Significant Figures: Verify physical/computing units on final numerical answers and report status in unitAndSigFigCheck. "
            "In Edexcel/CAIE mark schemes, units enclosed in parentheses such as (m), (ms⁻¹), (ms⁻²) are OPTIONAL—NEVER withhold an A1 mark solely for omitting a parenthesized unit unless the scheme explicitly mandates units."
        )
    if precision.allowErrorCarriedForward:
        policy_bullets.append(
            "Error Carried Forward (ECF): Use priorSubpartsContext when a later sub-question substitutes an earlier sub-question's student result; "
            "credit valid method marks (status='ecf_awarded', ecfApplied=true) while withholding CAO-only marks."
        )
    if precision.penalizeContradictions:
        policy_bullets.append(
            "Contradictions & Reject Directives: If the student states a term in rejectedTerms OR contradicts a correct statement with an incompatible wrong statement ('list rule'), "
            "set contradictionDetected=true and withhold/deduct the affected mark point."
        )
    if has_attached_images:
        policy_bullets.append(
            "ATTACHED SCRIPT IMAGES ARE PRIMARY GROUND TRUTH OVER `studentAnswerEvidence`: `studentAnswerEvidence` is an automated pre-OCR helper that frequently misreads handwritten digits, minus signs, exponents, and fractions (e.g. `3.78` vs `2.78`, `10.3947` vs `13.8474`, `× 2` vs `× 1/2`, `a+10-b` vs `a+10+b`, `2t^(-1/2)i` vs `2t i`). ALWAYS verify every handwritten digit, sign, exponent, fraction, and equation directly from the attached page image(s), write the visually verified work in `studentTranscription`, and NEVER deduct marks for an OCR typo when the student's actual handwriting on the image is correct! Cross-check tables, matching lines, tick-boxes, diagrams, graphs, and continuation columns directly on the page images."
        )
    policy_bullets.append(
        "Multi-Column & Crossed-Out Isolation: Students often write in two side-by-side columns or continue beneath a crossed-out attempt. "
        "A cross/X over a left column NEVER invalidates uncrossed work written to the right or below it. If a sub-part's result (e.g. partial fractions) appears cleanly inside the next sub-part's working, credit it where earned."
    )
    policy_bullets.append(
        "Teacher Checkmarks (✓) on B&W Scans Are NOT Cross-Outs: In monochrome/grayscale scanned scripts, a large sweeping V-shaped tick/checkmark (✓) drawn diagonally over a solution is a teacher's grading mark, NEVER a student cancellation — ALWAYS credit the student's underlying uncrossed working normally."
    )
    policy_bullets.append(
        "Anti-Hallucination & Algebraic Jump Check: Verify EVERY step against the actual student handwriting—NEVER silently fix wrong exponents/powers/signs to match a 'Show that' target (e.g. 3x vs 3x^2, + vs ×). Check MS special-case (SC) rules when a student jumps over an invalid step."
    )
    policy_bullets.append(
        "Implied-Method & No-Working-Required Policy: Unless the question stem or Mark Scheme explicitly says 'show your working', 'solutions relying entirely on calculator technology are not acceptable', 'must show all stages', 'Show that', or 'Prove', "
        "a correct final numerical answer (e.g. 0.086%, 0.132 mol) or correct answer following a valid equation setup earns full implied method + accuracy marks. On Edexcel 'awrt' targets, accept more accurate decimals that round correctly to the target."
    )
    policy_bullets.extend(_build_subject_grading_guidance(subject, question_contexts))

    def _question_entry(ctx: dict[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "questionNumber": ctx["questionNumber"],
            "maxQuestionMarks": ctx["maxQuestionMarks"],
            "commandWord": ctx["commandWord"],
            "questionStem": ctx["questionStem"],
            "markSchemeCriteria": ctx["criteria"],
            "selectionRule": ctx["selectionRule"],
            "atomicMarkPoints": ctx["atomicPoints"],
            "acceptedVariants": ctx["acceptedVariants"],
            "ignoredPoints": ctx["ignoredPoints"],
            "rejectedTerms": ctx["rejectedTerms"],
            "markCodes": ctx["markCodes"],
            "requiredUnits": ctx["requiredUnits"],
            "requiredNumbers": ctx["requiredNumbers"],
            "studentAnswerEvidence": ctx["studentAnswerEvidence"],
            "answerMappingSource": ctx["answerSource"],
            "crossedOutWorkIgnored": ctx.get("crossedOutSnippets") or [],
            "deterministicPrecheckSignals": ctx["deterministicSignals"],
            "retrievedTeacherRules": [
                {
                    "questionType": r.get("questionType", "General"),
                    "rule": r.get("rule", ""),
                    "source": r.get("source", ""),
                }
                for r in ctx.get("retrievedRules", [])
            ],
        }
        s_meta = ctx.get("scoringMeta") or {}
        if isinstance(s_meta, dict):
            if s_meta.get("alternativeRoutes"):
                entry["alternativeRoutesOR"] = s_meta["alternativeRoutes"]
            if s_meta.get("conjunctsByPoint"):
                entry["requiredConjunctsAND"] = s_meta["conjunctsByPoint"]
        if ctx.get("maxSelectablePoints"):
            entry["maxSelectablePoints"] = ctx["maxSelectablePoints"]
        if ctx.get("markTogetherSiblings"):
            entry["markTogetherWith"] = ctx["markTogetherSiblings"]
        if compact_mode:
            # 1. Deduplicate repeated examinerNote across atomicMarkPoints & strip empty fields while keeping full rubric criteria!
            shared_notes: list[str] = []
            lean_pts: list[dict[str, Any]] = []
            for pt in (ctx.get("atomicPoints") or []):
                if not isinstance(pt, dict):
                    continue
                p_lean: dict[str, Any] = {
                    "pointId": pt.get("pointId", "P1"),
                    "maxMarks": pt.get("maxMarks", 1.0),
                    "requirement": truncate_middle(str(pt.get("requirement") or ""), 240),
                }
                if pt.get("markCode"):
                    p_lean["markCode"] = pt["markCode"]
                if pt.get("acceptedEquivalents"):
                    p_lean["acceptedEquivalents"] = [str(x)[:110] for x in pt["acceptedEquivalents"][:4]]
                en = str(pt.get("examinerNote") or "").strip()
                if en and en not in shared_notes:
                    shared_notes.append(truncate_middle(en, 240))
                lean_pts.append(p_lean)
            if lean_pts:
                entry["atomicMarkPoints"] = lean_pts
                # Omit redundant raw markSchemeCriteria when multi-point atomicMarkPoints already encodes every criterion
                if len(lean_pts) >= 2:
                    entry.pop("markSchemeCriteria", None)
                elif len(str(entry.get("markSchemeCriteria") or "")) > 280:
                    entry["markSchemeCriteria"] = truncate_middle(str(entry["markSchemeCriteria"]), 280)
            if shared_notes:
                entry["examinerNote"] = truncate_middle(" ; ".join(shared_notes), 280)
            if entry.get("alternativeRoutesOR"):
                entry["alternativeRoutesOR"] = [truncate_middle(str(x), 180) for x in entry["alternativeRoutesOR"][:2]]
            if entry.get("studentAnswerEvidence") and len(str(entry["studentAnswerEvidence"])) > 2400:
                entry["studentAnswerEvidence"] = truncate_middle(str(entry["studentAnswerEvidence"]), 2400)
            if entry.get("questionStem"):
                entry["questionStem"] = truncate_middle(str(entry["questionStem"]), 240)
            # 2. Keep only active non-empty deterministic signals
            det_raw = dict(entry.get("deterministicPrecheckSignals") or {})
            keep_det_keys = {
                "answerIsBlank", "vectorZeroStudentInk", "openCvGraphAnalysis",
                "onDeviceVisualScan", "vectorStructureTopology", "officialMarkSchemeDiagramAttached",
                "potentialRejectedTermsPresent", "crossPartMathConsistency", "missingRequiredUnits", "teacherCheckmarksDetected",
            }
            lean_det = {k: v for k, v in det_raw.items() if k in keep_det_keys and v not in (False, None, "", [], {})}
            if lean_det:
                entry["deterministicPrecheckSignals"] = lean_det
            else:
                entry.pop("deterministicPrecheckSignals", None)
            entry.pop("answerMappingSource", None)
            for opt_key in (
                "questionStem",
                "selectionRule",
                "acceptedVariants",
                "ignoredPoints",
                "rejectedTerms",
                "markCodes",
                "requiredUnits",
                "requiredNumbers",
                "crossedOutWorkIgnored",
                "retrievedTeacherRules",
            ):
                if opt_key == "selectionRule" and ctx.get("maxSelectablePoints"):
                    continue
                if opt_key in {"rejectedTerms", "requiredUnits"} and entry.get(opt_key):
                    continue
                if not entry.get(opt_key) or opt_key in {"acceptedVariants", "markCodes", "requiredNumbers"}:
                    entry.pop(opt_key, None)
        return entry

    q_entries = [_question_entry(ctx) for ctx in question_contexts]
    if compact_mode:
        seen_shared_ev: dict[str, str] = {}
        for qe in q_entries:
            qe.pop("commandWord", None)
            st_raw = str(qe.get("questionStem") or "")
            if st_raw:
                # Keep stem in compact_mode when it defines 'Show that' / 'Hence' / rounding / stage constraints or context
                if re.search(
                    r"(?i)\b(?:show\s+that|prove|hence|all\s+stages|1\s*d\.?p|2\s*d\.?p|3\s*s\.?f|significant|decimal|exact|empirical|skeletal|displayed|boltzmann|sketch|draw)\b",
                    st_raw,
                ) or len(qe.get("atomicMarkPoints") or []) <= 1:
                    qe["questionStem"] = truncate_middle(st_raw, 200)
                else:
                    qe.pop("questionStem", None)
            ev_s = str(qe.get("studentAnswerEvidence") or "").strip()
            if has_attached_images and ev_s:
                # Exp_3A Visual Purity + Token Discipline: when crisp script images are attached, keep deterministic CV/topology
                # lines plus a short <=360-char layout anchor so garbled 1D math OCR never overrides visual reading or bloats tokens!
                cv_keep = [
                    ln.strip()
                    for ln in ev_s.splitlines()
                    if any(tag in ln for tag in ("[Chart/Graph]", "[Matching Lines]", "[Diagram]", "Curve CV", "Argand Ray"))
                ]
                non_cv = "\n".join(
                    ln for ln in ev_s.splitlines()
                    if not any(tag in ln for tag in ("[Chart/Graph]", "[Matching Lines]", "[Diagram]", "Curve CV", "Argand Ray"))
                ).strip()
                short_hint = truncate_middle(non_cv, 340) if len(non_cv) > 340 else non_cv
                qe["studentAnswerEvidence"] = "\n".join([*cv_keep, short_hint]).strip()
                continue
            # Deduplicate ONLY truly identical shared-page blocks across sibling sub-questions in text-only mode
            is_shared_block = ev_s.startswith(("[Shared", "[Reorganized Multi-Page"))
            norm_full = re.sub(r"Q[0-9A-Za-z()]+", "Q", re.sub(r"\s+", " ", ev_s)) if (is_shared_block and len(ev_s) >= 260) else ""
            if norm_full:
                if norm_full in seen_shared_ev:
                    ref_q = seen_shared_ev[norm_full]
                    qe["studentAnswerEvidence"] = (
                        f"[Identical shared multi-part working shown in Q{ref_q} above — credit ONLY steps answering Q{qe['questionNumber']}]"
                    )
                    continue
                seen_shared_ev[norm_full] = str(qe["questionNumber"])
            max_ev_len = 2200 if is_shared_block else 1400
            if len(ev_s) > max_ev_len:
                qe["studentAnswerEvidence"] = truncate_middle(ev_s, max_ev_len)
    payload: dict[str, Any] = {
        "paperMaxMarks": max_marks,
        "questionsInPaperOrder": q_entries,
    }
    if paper_question_topics and not compact_mode:
        payload["paperQuestionTopics"] = paper_question_topics
    if prior_subparts or not compact_mode:
        payload["priorSubpartsContext"] = prior_subparts

    specs = truncate_middle(marker_specs_text.strip() or "None", 800 if compact_mode else 1400)
    examiner_extra = "\n".join(p for p in [manual_context.strip(), precision.examinerInstructions.strip()] if p) or "None"
    qp_excerpt = truncate_middle(question_paper_text.strip(), 700 if compact_mode else 1200) if question_paper_text.strip() else "Included per questionStem where available"
    serialized_payload = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if compact_mode
        else json.dumps(payload, ensure_ascii=False, indent=2)
    )

    if compact_mode:
        q_labels_csv = ", ".join(f'"{c["questionNumber"]}"' for c in question_contexts)
        regime_blob = "\n".join(f"{c.get('questionStem','')}\n{c.get('criteria','')}" for c in question_contexts)
        regime = detect_subject_grading_regime(subject, regime_blob)
        regime_line = (
            "- MATH EQUIVALENCE & STAGE DISCIPLINE: Credit any mathematically equivalent form unless rejected (e.g. A(0,7) for 7/y=7; (sin x+c)/cos^3 x <-> tan x sec^2 x+c sec^3 x; k>18/5 for k>3.6). Credit valid compact algebra combining routine intermediate steps (and share working across parts marked together in `markTogetherWith`), while strictly enforcing sub-part boundaries on separate parts, M->dM->A dependency, sign-change endpoint values (e.g. f(2)=2sqrt(2) vs 2sqrt(2)-1), 'show all stages' explicit limit substitution, 'Show that'/B1* explicit conclusion, and exact copied coefficients/factors."
            if regime == "math_equivalence"
            else "- STRICT SCIENCE/CS KEYWORDS & STRUCTURES: Require exact mark-scheme technical terms ('stronger' alone omits 'acid'; state symbols (aq)/(s) like NaOH(aq) vs NaOH when required; exact invariance vs hedged 'almost the same'; 'greater proportion of molecules >= EA'; empirical vs molecular C3H4O3 vs C6H6O6; exact requested d.p./s.f.). On Boltzmann curves, verify ALL 4 criteria including a distinct rightward peak shift. On skeletal structures, EVERY ester link -C(=O)-O-C- MUST have a closed in-chain 'O' letter covalently attached on both sides (without a closed 'O' it is a ketone!) and exact alkyl carbon vertices."
        )
        vis_line = (
            "- VISUAL SCRIPT IMAGES ARE AUTHORITATIVE (IGNORE GARBLED 1D OCR): `studentAnswerEvidence` is only a rough 1D OCR hint that often mangles math symbols/fractions—read ALL handwritten equations, constants (e.g. √2/2 vs 1/2), intervals, matrices, sketches, and structures directly from the attached script image(s)! Before awarding marks to any sub-part (especially trailing parts like `(c)` or `(iii)`), verify on the script image that the student actually wrote working for THAT sub-part; if unattempted on the page, award `0`.\n"
            if has_attached_images
            else ""
        )
        extra_line = f"\nExaminer Notes: {examiner_extra}" if examiner_extra != "None" else ""
        return (
            f"Official {subject} Chief Examiner (strictness={precision.strictness}, step={precision.markGranularity:g}). {lang_rules}\n"
            f"Output EXACTLY {len(question_contexts)} breakdown items for [{q_labels_csv}] (never merge or omit sub-questions).\n"
            f"Rules:\n"
            f"{vis_line}"
            f"{regime_line}\n"
            f"- Score EVERY pointId in atomicMarkPoints inside pointLedger; marks = capped sum(awardedMarks) in [0, maxQuestionMarks].\n"
            f"- OR / `/` / acceptedEquivalents = ANY ONE valid branch earns full point; uppercase AND / `both X and Y` / requiredConjunctsAND = ALL clauses required; OPT pools / maxSelectablePoints = award 1 per distinct matched option capped at maxQuestionMarks.\n"
            f"- MULTI-LINE COMBINED ANSWERS (CRITICAL): Always evaluate ALL lines of a student's response for a question together as ONE combined answer! If a mark point requires multiple values/items (e.g. 'both 1 and 2', '1, 2', or two roots) and the student writes '1' on one line and '2' on the next line without 'and' or commas, combine them ({{1, 2}}) and award FULL marks—NEVER treat each line separately as half-correct (0 marks) and NEVER penalize distinct required values on separate lines as a contradiction!\n"
            f"- Ignore printed question prompts/'Show that' targets and genuinely crossed-out work; on `[Shared ...]` or `[Reorganized ...]` transcripts score ONLY work belonging to that sub-question (if unattempted, award 0).\n"
            f"- TEACHER CHECKMARKS (✓) VS CROSS-OUTS: On B&W/grayscale scans, large sweeping diagonal V/tick strokes (✓) drawn over equations are teacher grading checkmarks, NEVER student cancellations — credit the underlying equations unless densely scribbled out or horizontally struck through line-by-line.\n"
            f"- PROJECTILE SYMMETRY & EXPLICIT MS VARIABLE MANDATES: Credit valid alternative physics/mechanics methods including apex-time doubling by symmetry (t_apex = u_y/g => T_flight = 2u_y/g) on symmetric projectile landings; HOWEVER, when examinerNote/atomicMarkPoints explicitly mandates keeping a variable/term (e.g. 'Must include m' in a work-energy equation or 'all terms required' including friction work), withhold M1 and dependent A-marks if that required variable/term is omitted.\n"
            f"- CROSS-SUBPART OCR LABEL SWAP RESCUE: Within a single main question (e.g. `2(A), 2(B), 2(C)` on the same page), if pre-OCR placed `(b)`'s working under `2(C)` and `(c)`'s working under `2(B)`, verify directly from the attached page image and credit each solution under the sub-question it genuinely solves (NEVER score both 0 solely because of an OCR label swap!).{extra_line}\n\n"
            f"Input:\n{serialized_payload}\n\n"
            f"Return valid JSON ONLY:\n"
            f'{{"breakdown":[{{"questionNumber":"exact ID","marks":0.0,"confidence":0.93,"studentTranscription":"clean visual transcript of student answer",'
            f'"pointLedger":[{{"pointId":"exact pointId","status":"awarded|partial|not_awarded|ecf_awarded","awardedMarks":0.0,"verbatimQuote":"short quote","rationale":"<=8 words"}}],'
            f'"reasoning":"<=16 words","studentComment":"<=12 words or Full marks."}}]}}'
        )

    return f"""
You are GradeForge's Chief Examiner marking a {subject} assessment with extreme precision.

Mandatory Precision Policies:
{chr(10).join(f"- {b}" for b in policy_bullets)}
- Output EXACTLY {len(question_contexts)} objects in "breakdown" using these exact "questionNumber" labels: [{", ".join(f'"{c["questionNumber"]}"' for c in question_contexts)}]. NEVER merge sub-questions (e.g. 2(A) and 2(B)) into a single parent question ("2") and NEVER skip any questionNumber.
- Score every atomic mark point in atomicMarkPoints individually inside pointLedger, then set marks equal to the capped sum of pointLedger (never below 0 or above maxQuestionMarks).
- MARK-SCHEME LOGICAL OPERATORS (`OR` / `/` / `owtte` / `ALT` vs `AND`): Interpret mark-scheme boolean operators with exact examiner semantics:
  * Inline `OR`, spaced `/`, `//`, `owtte`, `oe`, `allow`, `accept`, and `acceptedEquivalents` inside a mark point are MUTUALLY ACCEPTABLE EQUIVALENTS: matching ANY ONE valid branch awards full marks for that point! NEVER require both sides of an `OR` / `/` synonym pair, and NEVER list unchosen `OR` branches in `missingPoints` once that point is earned.
  * Block-level `OR` / `Alternative method` / `Way 2` / `alternativeRoutesOR` define complete alternative solution routes: score the student along whichever valid route gives higher credit (`max(route_marks)`, NEVER summing two alternative routes and NEVER penalizing the student for not showing the unused route).
  * Explicit uppercase `AND` / `both X and Y` / `requiredConjunctsAND` within a single mark point is CONJUNCTIVE: ALL required clauses must be present in the student's work to earn that mark.
  * MULTI-LINE COMBINED ANSWERS (CRITICAL): Students frequently write multiple required values, roots, coordinates, or points on separate consecutive lines (e.g. writing `1` on one line and `2` on the next line when the scheme requires `both 1 and 2` or `1, 2`, without writing `'and'` or commas). ALWAYS read ALL lines of the student's response for that question TOGETHER as ONE combined answer: combine `1` + `2` across lines and award FULL marks (`verbatimQuote: "1, 2"`). NEVER evaluate each line in isolation as "half correct" (`0` marks), and NEVER flag distinct required values written on separate lines as a contradiction or list-rule violation!
- MARK BUDGET & OPTIONAL CANDIDATE POOLS ('OPT1..OPTN' / 'Any K from N' / '1 mark each to max K'): When atomicMarkPoints lists N > maxQuestionMarks candidate options (OPT1, OPT2, ...) or maxSelectablePoints is set, those are alternative acceptable points that COULD earn 1 mark each—NOT N mandatory points! Evaluate each option against the student's answer, award 1 mark per distinct valid option matched, and cap the question's marks strictly at maxQuestionMarks. Once maxQuestionMarks is reached, unchosen optional candidates are NOT missing points.
- ANSWER BELONGING & CROSS-QUESTION GUARD: Before awarding ANY mark for question Q, verify whether the student text actually answers Q's topic/equation vs belonging to a different question in `paperQuestionTopics` or a sibling sub-part!
  * NEVER award marks to Q1 using an answer that clearly belongs to Q2 (or another main question). If the text under Q actually answers a different question and Q itself has no valid work on the script/page, award 0 to Q and explain the misrouting cleanly.
  * When `studentAnswerEvidence` begins with `[Shared Question M Working Zone]` or `[Shared/Routed Student Working Zone]`, examine ALL of the student's working in that zone, credit ONLY the steps/lines that genuinely address question Q, and ignore steps belonging to sibling sub-parts (neither penalize sibling steps as contradictions nor award sibling marks to Q).
  * CROSS-SUBPART OCR LABEL SWAP RESCUE: Within a single main question (e.g. `2(A), 2(B), 2(C)` on the same page), if pre-OCR accidentally placed `(b)`'s working under `2(C)` and `(c)`'s working under `2(B)`, ALWAYS verify from the attached page image and credit each student solution under the sub-question it genuinely solves — NEVER score both `0` solely because of an OCR label swap!
- PRINTED QUESTION ABOVE VS STUDENT ANSWER BELOW: On exam booklets and attached page images, the original question prompt, given data/code/SQL/logic expressions, and 'Show that...' target formulas are printed in uniform typeset font ABOVE the answer space, while the student's answer is written BELOW them (including in 2-column side-by-side layouts or 'Question N continued' pages). NEVER mistake or quote the printed question prompt, given expressions, or 'Show that' target equation as the student's answer! If no student work is written below the printed question (or only a bare label like '(c):' is written), award 0 marks.
- CROSSED-OUT & STRUCK-THROUGH WORK EXCLUSION: Strictly SKIP and IGNORE any student text, equations, numbers, diagrams, table cells, tick-boxes, or matching lines that are crossed out, struck through (horizontal lines through text/equations, diagonal '/' or 'X' slashes, dense scribbles, or '~~...~~'), or listed in crossedOutWorkIgnored — EVEN IF NO REPLACEMENT WAS WRITTEN! NEVER verify, quote, or credit crossed-out work for any M/A/B mark, and NEVER trigger contradictionDetected from crossed-out rough attempts. If all work for a question is crossed out, treat it as blank and award 0 marks.
- MATHEMATICS & STEM MARK-CODE DISCIPLINE (M1 / dM1 / A1 / A1* / A1ft / B1):
  1) M1 (Method): Award for a valid mathematical method/setup (even if a minor arithmetic or copying slip occurs later), and honor `examinerNote` / `Alternative method:` rules on `atomicMarkPoints` (e.g. `Alt: establishes 3/2 or algebraic terms implies M1A1` on telescoping partial-fraction sums).
  2) dM1 / ddM1 (Dependent Method): Award ONLY if the prerequisite M1 mark(s) in that part were earned.
  3) Stage-Local A1 (Accuracy) & Zero Auto-Completion: NEVER award M0 A1 or M1 M0 A1—each A-mark requires the immediately preceding M-mark of its own `(M+, A+)` stage to be earned! NEVER auto-complete omitted variables/factors on a final solution line (e.g. writing `+ 2/39` instead of `+ (2/39)e^(5x)` in `y = CF + PI` loses the final A1 mark!).
  4) Compact Valid Algebra vs Mandatory Stage Gates: Credit valid compact intermediate algebra when routine arithmetic/simplification is combined and honor `'Mark parts (a) and (b) together'` (`markTogetherWith` sibling cross-crediting); however, strictly enforce `A1*` / `cso`, `'show all stages of your working'`, and `'must see evidence of substitution'` (jumping directly from `[F(x)]_a^b` to the final simplified answer without showing substituted numeric limits loses the substitution/final mark).
  5) A1ft / B1ft, Cross-Part Consistency & Self-Corrected Lines: Credit follow-through ('ft') marks where specified, consult `crossPartMathConsistency` signals in `deterministicPrecheckSignals` to guard against cursive digit OCR slips (`435` vs `405`, or right-margin 3-d.p. digits), and if a candidate rewrites/corrects a smudged sign on the next line or sibling part, mark their final replacement working.
- NO IMPLIED MARKS (PROSE / CONCEPTUAL / CS CLAUSES ONLY): For separate prose/conceptual/CS clauses, NEVER award an independent mark point because another statement "implies" its converse! For example, if one mark point requires describing what the SERVER does (e.g. "server performs minimal processing") and another requires what the CLIENT does ("client runs programs locally"), describing ONLY the client scores 0 for the server point unless the server is explicitly addressed. (By contrast, in Mathematics/Mechanics/Physics calculations that do NOT mandate 'show all stages'/'Show that'/'Prove', an exact correct final answer DOES imply routine M1 method mark(s).)
- NO DOUBLE-COUNTING: NEVER reuse the exact same single student clause/phrase to award two separate B-mark points. Each credited point must come from its own distinct valid idea, and if a student gives only 2 valid points on a "1 mark each to max 3" question, award at most 2/3 (never 3/3).
- EXACT TERMINOLOGY & CODE SYNTAX: Do not credit wrong technical components (e.g. "Switch" is NOT accepted when the question/scheme specifies "Server") or invalid code/SQL syntax (e.g. `WHERE Field = 'A' OR 'B'` omitting `Field =` after `OR` earns 0 for the OR condition; when markGranularity is 1, award strictly whole marks 0 or 1, never 0.5).
- Every awarded or partial point MUST include an exact short verbatimQuote copied from studentAnswerEvidence (or transcribed from the attached script page image for diagrams/handwriting). Never quote printed mark-scheme reference rows as student work.
- Ignore clauses in ignoredPoints (neither award nor deduct for them).
- CONCISE EXPLANATION POLICY (MANDATORY — NO WALLS OF TEXT):
  * `pointLedger[].rationale`: MAX 10-12 words (<= 22 Chinese chars), telegraphic phrase only (e.g. "Valid chain rule", "Sign error on -3t^4", "Missing unit N").
  * `reasoning`: MAX 25 words (<= 48 Chinese chars), 1-2 short sentences. State ONLY credited/missed point IDs and the exact error — NEVER restate the question stem or copy long rubric paragraphs.
  * `studentComment`: MAX 20 words (<= 40 Chinese chars), 1 short actionable sentence on how to fix lost marks (or simply "Full marks." / "满分。" when full marks are earned).

Language Rules:
{lang_rules}

Question Paper Context:
{qp_excerpt}

Official Marker Specifications:
{specs}

Examiner Calibration Instructions:
{examiner_extra}

Structured Grading Input:
{serialized_payload}

Return JSON ONLY matching this exact schema:
{{
  "breakdown": [
    {{
      "questionNumber": "exact questionNumber from input",
      "marks": 0.0,
      "confidence": 0.92,
      "studentTranscription": "clean verbatim transcription of the student's handwritten/typed answer for this question (correcting any raw OCR typos from the attached script image, or empty if blank)",
      "commandWordCheck": "short phrase (<= 8 words)",
      "unitAndSigFigCheck": "OK | Missing unit (...) | Sig-fig issue | Not applicable",
      "contradictionDetected": false,
      "contradictionNote": "",
      "ecfApplied": false,
      "ecfNote": "",
      "pointLedger": [
        {{
          "pointId": "P1",
          "markCode": "M1/A1/B1 or empty",
          "requirement": "atomic criterion",
          "status": "awarded | partial | not_awarded | rejected | ecf_awarded",
          "awardedMarks": 0.0,
          "maxMarks": 1.0,
          "verbatimQuote": "exact short quote from studentAnswerEvidence or empty",
          "rationale": "<= 12 words telegraphic justification"
        }}
      ],
      "reasoning": "<= 25 words (1-2 short sentences) referencing credited/missed points",
      "evidence": ["exact short quote(s) from studentAnswerEvidence"],
      "missingPoints": ["short missed point phrase (<= 10 words each), if marks < maxQuestionMarks"],
      "studentComment": "<= 20 words (1 short actionable fix sentence, or 'Full marks.')"
    }}
  ],
  "overallFeedback": "one short summary sentence (<= 18 words)"
}}
""".strip()


def _moderation_uncertainty_priority(
    row: BreakdownItem,
    ctx: dict[str, Any],
    *,
    verifier_result: Optional[MarkingResult] = None,
    frugal_mode: bool = False,
    micro_only: bool = False,
) -> float:
    """Rank questions by uncertainty, SymPy final-answer discrepancy, and AuditRouterNet risk score."""
    sigs = ctx.get("deterministicSignals") or {}
    if sigs.get("answerIsBlank") or sigs.get("vectorZeroStudentInk"):
        return 0.0

    from .escalation_scorer import compute_final_answer_discrepancy_signal, predict_audit_risk_probability

    score = 0.0
    sympy_note_low = str(row.sympyNote or "").lower()
    rev_reasons_low = " ".join(str(r or "").lower() for r in (row.reviewReasons or []))
    if "flat_fallback_ledger" in rev_reasons_low:
        score += 6.0
    disc = compute_final_answer_discrepancy_signal(row, ctx)
    if disc.get("sympyFinalMatchLowScore"):
        score += 5.0
    if "diagnostic check:" in sympy_note_low:
        score += 4.0
    if row.confidence < 0.80 or "unverified" in rev_reasons_low:
        score += 3.5
    if row.contradictionDetected or row.ecfApplied or (sigs.get("crossPartMathConsistency") and row.marks < row.maxQuestionMarks):
        score += 3.0
    # Zero-on-inked protection & AuditRouterNet-v1 calibrated risk boost (LOSO ROC-AUC = 0.922!)
    risk_p = predict_audit_risk_probability(row, ctx)
    score += 4.5 * risk_p

    v_item = verifier_row(row.questionNumber, verifier_result) if verifier_result is not None else None
    large_delta = bool(
        v_item is not None
        and abs(row.marks - v_item.marks) >= max(2.0, row.maxQuestionMarks * 0.55)
        and not row.sympyVerified
    )
    if row.reviewFlag or large_delta:
        score += 2.2

    is_partial = 0.0 < row.marks < row.maxQuestionMarks
    if not micro_only and is_partial and row.maxQuestionMarks >= 2.0 and row.confidence < 0.90:
        score += 1.5
    elif not frugal_mode and not micro_only and (is_partial or row.maxQuestionMarks >= 2.0 or row.confidence < 0.88):
        score += 0.9
    return round(score, 3)


def _select_moderation_candidates(
    breakdown: list[BreakdownItem],
    contexts: list[dict[str, Any]],
    *,
    verifier_result: Optional[MarkingResult] = None,
    frugal_mode: bool = False,
    micro_only: bool = False,
) -> list[dict[str, Any]]:
    ctx_by_q = {normalize_question_key(c["questionNumber"]): c for c in contexts}
    scored: list[tuple[float, float, int, dict[str, Any]]] = []
    min_score = 2.6 if micro_only else (1.8 if frugal_mode else 0.9)
    for idx, row in enumerate(breakdown):
        ctx = ctx_by_q.get(normalize_question_key(row.questionNumber))
        if not ctx:
            continue
        prio = _moderation_uncertainty_priority(
            row,
            ctx,
            verifier_result=verifier_result,
            frugal_mode=frugal_mode,
            micro_only=micro_only,
        )
        if prio >= min_score:
            scored.append((prio, float(row.maxQuestionMarks or 0.0), idx, {"context": ctx, "pass1Row": row, "questionNumber": row.questionNumber, "priority": prio}))
    max_k = min(9, max(6, len(breakdown) // 4)) if micro_only else (6 if frugal_mode else 8)
    scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
    chosen = scored[:max_k]
    chosen.sort(key=lambda t: t[2])
    return [c[3] for c in chosen]


def _run_senior_moderator_pass(
    *,
    breakdown: list[BreakdownItem],
    candidates: list[dict[str, Any]],
    subject: str,
    report_language: str,
    precision: PrecisionOptions,
    full_student_text: str,
    verifier_result: MarkingResult,
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    pages_meta: Optional[list[dict[str, Any]]] = None,
    routed_pages_by_q: Optional[dict[str, list[int]]] = None,
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[list[BreakdownItem], dict[str, Any], list[str]]:
    def _mod_evidence_for_candidate(c: dict[str, Any]) -> str:
        ev = str(c["context"].get("studentAnswerEvidence") or "").strip()
        if c["context"].get("hasMultimodalPageImage"):
            pass1_quotes = [
                str(p.verbatimQuote or "").strip()
                for p in c["pass1Row"].pointLedger
                if p.awardedMarks > 0 and str(p.verbatimQuote or "").strip()
            ]
            if pass1_quotes:
                extra = "; ".join(pass1_quotes[:6])
                if extra not in ev:
                    ev = f"{ev}\n[Verified Multimodal Page Transcription from Pass 1]: {extra}".strip()
        return ev

    if len(candidates) > 5:
        upd_all = list(breakdown)
        adj_all: list[str] = []
        warns_all: list[str] = []
        usage_all: dict[str, int] = {}
        for i_c in range(0, len(candidates), 5):
            sub_c = candidates[i_c : i_c + 5]
            upd_all, sub_meta, sub_warns = _run_senior_moderator_pass(
                breakdown=upd_all,
                candidates=sub_c,
                subject=subject,
                report_language=report_language,
                precision=precision,
                full_student_text=full_student_text,
                verifier_result=verifier_result,
                api_caller=api_caller,
                pages_meta=pages_meta,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
            )
            adj_all.extend(sub_meta.get("adjustedQuestions") or [])
            warns_all.extend(sub_warns)
            u_sub = sub_meta.get("usage") or {}
            for uk in ("inputTokens", "outputTokens", "reasoningTokens", "totalTokens"):
                usage_all[uk] = int(usage_all.get(uk, 0)) + int(u_sub.get(uk, 0) or 0)
        return upd_all, {"usage": usage_all, "adjustedQuestions": list(dict.fromkeys(adj_all))}, warns_all

    mod_images: list[bytes] = []
    if pages_meta:
        from .gen_postpass import _locate_high_res_roi_for_question

        seen_img_digests: set[int] = set()
        for c in candidates:
            roi_im = _locate_high_res_roi_for_question(
                c["context"],
                pages_meta=pages_meta,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
                min_source_side=900,
            )
            if roi_im:
                dig = hash(roi_im[:512] + roi_im[-512:] + str(len(roi_im)).encode())
                if dig not in seen_img_digests:
                    seen_img_digests.add(dig)
                    mod_images.append(roi_im)
        if not mod_images:
            cand_ctxs = [c["context"] for c in candidates]
            sel_imgs, _ = _select_images_for_batch(
                batch=cand_ctxs,
                raw_student_text=full_student_text,
                pages_meta=pages_meta,
                call_index=1,
                total_batches=1,
                routed_pages_by_q=routed_pages_by_q,
                zone_crops_by_q=zone_crops_by_q,
                enable_high_dpi_roi=True,
            )
            max_mod_imgs = max(6, len(candidates))
            mod_images = [_compress_image_for_gemini(im, high_detail=True) for im in sel_imgs[:max_mod_imgs]]

    mod_input = [
        {
            "questionNumber": c["questionNumber"],
            "maxQuestionMarks": c["context"]["maxQuestionMarks"],
            "commandWord": c["context"]["commandWord"],
            "questionStem": c["context"].get("questionStem", ""),
            "markSchemeCriteria": c["context"]["criteria"],
            "selectionRule": c["context"]["selectionRule"],
            "rejectedTerms": c["context"]["rejectedTerms"],
            "requiredUnits": c["context"]["requiredUnits"],
            "studentAnswerEvidence": _mod_evidence_for_candidate(c),
            "deterministicPrecheckSignals": c["context"].get("deterministicSignals", {}),
            "crossedOutWorkIgnored": c["context"].get("crossedOutSnippets") or [],
            "examinerPass1Decision": {
                "marks": c["pass1Row"].marks,
                "pointLedger": [p.model_dump() for p in c["pass1Row"].pointLedger],
                "reasoning": c["pass1Row"].reasoning,
                "contradictionDetected": c["pass1Row"].contradictionDetected,
                "ecfApplied": c["pass1Row"].ecfApplied,
            },
        }
        for c in candidates
    ]

    mod_blob = "\n".join(f"{c['context'].get('questionStem', '')}\n{c['context'].get('criteria', '')}" for c in candidates)
    mod_regime = detect_subject_grading_regime(subject, mod_blob)
    mod_eq_rule = (
        "4. Mathematics Flexible Equivalence vs. Partial Credit: Did Pass 1 unfairly withhold a mark in Mathematics merely because the student wrote an equivalent mathematical representation (e.g., `A(0, 7)` or `(0, 7)` for `7` or `y = 7`, `B(9/k, -2)` for `9/k`, `k > 18/5` for `k > 3.6`, or algebraically equivalent forms) that is NOT explicitly rejected (`not (7, 0)`)? If so, AWARD that mark! On multi-target items, award partial credit (e.g. `1/2`) when one target is met."
        if mod_regime == "math_equivalence"
        else (
            "4. Strict Science & CS Keyword Gate: In Biology, Chemistry, Physics prose explanations, and Computer Science theory, did Pass 1 generously award a mark to an everyday description that OMITTED the required scientific/technical keyword(s) from the mark scheme (e.g., missing 'active site', 'water potential', 'osmosis', 'activation energy', 'electronegativity', 'coherent', 'encapsulation') without an explicit `OR` / `owtte` / `'idea of'` waiver? If so, REVOKE to 0 immediately!"
            if mod_regime == "strict_science_keywords"
            else "4. Missed Valid Equivalence: Did Pass 1 unfairly withhold a point when the student explicitly wrote an accepted technical equivalent?"
        )
    )
    prompt = f"""
You are GradeForge's Senior Chief Moderator auditing Pass 1 Examiner scores for {subject}.

Audit each question critically against these 7 strict exam-board checks:
1. Verbatim Grounding: Did Pass 1 award any point without explicit text in studentAnswerEvidence? Structured visual/tabular transcriptions (`[Table]`, `[Flowchart]`, `[Chart/Graph]`, `[Diagram]`, `[Logic Circuit]`, `[Matching Lines]`, `[Selected]`) and `[Verified Multimodal Page Transcription from Pass 1]` (or attached page images) count as valid grounded evidence; otherwise revoke ungrounded awards (and enforce required flowchart `Yes`/`No` labels and shapes).
2. Zero Implied Marks & Zero Double-Counting: Did Pass 1 award a mark point merely because another statement "implies" it (e.g. crediting a "server performs minimal processing" mark when the student ONLY mentioned the client), or cite the exact same single clause twice for two separate B-marks? If so, REVOKE the implied/duplicate mark immediately!
3. Exact Component, Syntax & Whole-Mark Rules: Did Pass 1 credit a wrong component (e.g. "Switch" instead of required "Server"), invalid SQL/code syntax (`WHERE col = 'A' OR 'B'` without repeating `col =`), or award 0.5 half-marks when markGranularity is {precision.markGranularity:g}? If so, revoke!
{mod_eq_rule}
5. Arithmetic & Selection Caps: Does sum(pointLedger) equal the exact count of distinct valid points (e.g. 2 valid points on '1 mark each to max 3' MUST be 2/3, never 3/3) and obey selectionRule?
6. Reject / Contradictions / Units / Command-Word Depth: Were rejectedTerms, self-contradictions, required units, causal 'Explain' depth, and ECF chains properly enforced?
7. Crossed-Out / Struck-Through Exclusion: Did Pass 1 credit, verify, or quote ANY genuinely crossed-out, struck-through, slashed, or scribbled-out student work (horizontal lines slicing through characters, dense scribbles, or an explicit `X` across a block) — even when no replacement was written? If so, REVOKE that mark immediately! Conversely, never penalize `contradictionDetected` solely because a crossed-out rough attempt differs from clean active work.
8. Direct Visual Re-Read Over Noisy OCR (RECOVERY CHECK): Inspect the attached high-DPI page image(s) directly — if Pass 1 deducted marks because Stage-0 OCR misread a digit, sign, exponent, or fraction (e.g. `3.78` vs `2.78`, `10.3947` vs `13.8474`, `× 2` vs `× 1/2`, `a+10-b` vs `a+10+b`, `2t^(-1/2)i` vs `2t i`) OR missed active student working in a second column or continuation page, RECOVER the earned marks immediately and record the exact visual transcription!
9. Monochrome Teacher Checkmark (`✓`) Protection (RECOVERY CHECK): If Pass 1 rejected a solution as "crossed out" solely because of a large sweeping B&W/grayscale teacher checkmark (`✓` — short left down-hook turning into a long upward-right diagonal stroke), OR ignored clean uncrossed work in the right column because the left column was scribbled out, RECOVER all earned marks for the uncrossed student working!
10. Valid Alternative Methods, Implied Method Marks & Bald-Answer Boundary (RECOVERY CHECK): On Mathematics/Mechanics/Physics questions that do NOT restrict the method, if Pass 1 rejected a valid alternative method (e.g. SUVAT kinematics instead of Work-Energy, vector vs Cartesian), AWARD full equivalent M + A marks! Unless the stem or Mark Scheme explicitly states "Show that", "Prove", "show all stages", "detailed reasoning", or "solutions relying entirely on calculator technology are not acceptable", an exact correct final answer supported by at least one valid concise equation/step (or on a short 1-2 mark calculation) implies routine M1 + A1 marks — HOWEVER, a completely bald bare number with ZERO working or equations on a multi-stage >= 3-mark M1...dM1 A1 calculation MUST score 0! (Keep strict science/CS keyword gating intact for Biology, Chemistry, and CS theory!)
11. Cross-Subpart OCR Label Swap Rescue (RECOVERY CHECK): Within a single main question (e.g. `2(A), 2(B), 2(C)` on the same page), if pre-OCR swapped sibling sub-part labels (placing `(b)`'s working under `2(C)` or vice versa), inspect the attached page image directly and credit each student solution under the sub-question it genuinely solves!

{language_instructions(report_language)}

Questions to moderate:
{json.dumps(mod_input, ensure_ascii=False, indent=2)}

Return JSON ONLY with this exact schema:
{{
  "moderated": [
    {{
      "questionNumber": "exact questionNumber",
      "action": "confirmed | adjusted",
      "marks": 0.0,
      "confidence": 0.94,
      "moderatorNote": "<= 16 words: Confirmed Pass 1... OR Adjusted X->Y because...",
      "pointLedger": [
        {{
          "pointId": "P1",
          "markCode": "",
          "requirement": "...",
          "status": "awarded | partial | not_awarded | rejected | ecf_awarded",
          "awardedMarks": 0.0,
          "maxMarks": 1.0,
          "verbatimQuote": "...",
          "rationale": "<= 12 words"
        }}
      ],
      "reasoning": "<= 25 words (1-2 short sentences)",
      "commandWordCheck": "<= 8 words",
      "unitAndSigFigCheck": "...",
      "contradictionDetected": false,
      "contradictionNote": "",
      "ecfApplied": false,
      "ecfNote": "",
      "evidence": ["..."],
      "missingPoints": ["<= 10 words each"],
      "studentComment": "<= 20 words (1 short fix sentence or 'Full marks.')"
    }}
  ]
}}
""".strip()

    mod_effort = "high" if str(precision.reasoningEffort or "").lower() in {"low", "medium"} else precision.reasoningEffort
    payload, _repaired, _chars, meta = _invoke_json_with_repair(
        prompt=prompt,
        system_prompt="You are a Senior Exam-Board Moderator. Verify Pass 1 point ledgers rigorously with balanced exam-board positive marking and direct visual verification, and output JSON only.",
        question_count=len(candidates),
        effort=mod_effort,
        images=mod_images or None,
        api_caller=api_caller,
    )

    mod_rows = payload.get("moderated")
    if not isinstance(mod_rows, list) or not mod_rows:
        return breakdown, {"usage": meta.get("usage", {}), "adjustedQuestions": []}, []

    by_q = {
        normalize_question_key(r.get("questionNumber")): r
        for r in mod_rows
        if isinstance(r, dict) and r.get("questionNumber") is not None
    }
    ctx_by_q = {normalize_question_key(c["questionNumber"]): c["context"] for c in candidates}

    updated_breakdown: list[BreakdownItem] = []
    adjusted_questions: list[str] = []
    warnings: list[str] = []

    for row in breakdown:
        q_key = normalize_question_key(row.questionNumber)
        mod_entry = by_q.get(q_key)
        ctx = ctx_by_q.get(q_key)
        if not mod_entry or not ctx:
            updated_breakdown.append(row)
            continue

        old_marks = row.marks
        ctx_mod = ctx
        try:
            mod_prop_m = float(mod_entry.get("marks")) if mod_entry.get("marks") is not None else old_marks
        except (TypeError, ValueError):
            mod_prop_m = old_marks
        mod_note_blob = f"{mod_entry.get('moderatorNote') or ''} {mod_entry.get('reasoning') or ''}"
        is_visual_recovery = bool(
            mod_prop_m > old_marks + 1e-6
            and (
                re.search(r"(?i)\b(?:uncrossed|checkmark|tick|sweeping|visual|direct\s+page|not\s+crossed|re-?read)\b", mod_note_blob)
                or (old_marks <= 1e-6 and "blank_after_filter_needs_visual_check" in (row.reviewReasons or []))
            )
        )
        if is_visual_recovery:
            active_quotes = [
                str(p.get("verbatimQuote") or "").strip()
                for p in (mod_entry.get("pointLedger") or [])
                if isinstance(p, dict) and float(p.get("awardedMarks") or 0.0) > 0 and str(p.get("verbatimQuote") or "").strip()
            ]
            if active_quotes:
                ctx_mod = dict(ctx)
                prev_ev = str(ctx_mod.get("studentAnswerEvidence") or "").strip()
                joined_aq = " ; ".join(active_quotes)
                ctx_mod["studentAnswerEvidence"] = f"{prev_ev}\n{joined_aq}".strip() if prev_ev else joined_aq
                ctx_mod["answerSource"] = "multimodal_moderator"
                old_xm = [str(s).strip() for s in (ctx_mod.get("crossedOutSnippets") or []) if str(s).strip()]
                if old_xm:
                    from .precision_context import verify_quote_grounding
                    from .precision_prose import line_matches_crossed_out

                    ctx_mod["crossedOutSnippets"] = [
                        xs
                        for xs in old_xm
                        if not any(verify_quote_grounding(xs, aq) or line_matches_crossed_out(aq, [xs]) for aq in active_quotes)
                    ]
        finalized, item_warns = finalize_question_breakdown_item(
            raw_row=mod_entry,
            context=ctx_mod,
            full_student_text=full_student_text,
            precision=precision,
            verifier_item=verifier_row(row.questionNumber, verifier_result),
        )
        warnings.extend(item_warns)
        mod_claimed_m = mod_entry.get("marks")
        try:
            gate_reverted_mod = mod_claimed_m is not None and abs(float(mod_claimed_m) - finalized.marks) > 1e-4
        except (TypeError, ValueError):
            gate_reverted_mod = False
        if gate_reverted_mod:
            finalized.moderatorNote = (
                f"Senior Moderator proposed {float(mod_claimed_m):g}, post-gate reconciled to {finalized.marks:g}/{finalized.maxQuestionMarks:g}."
            )
        elif not finalized.moderatorNote:
            finalized.moderatorNote = (
                f"Senior Moderator adjusted {old_marks:g} -> {finalized.marks:g}."
                if abs(finalized.marks - old_marks) > 1e-6
                else "Senior Moderator confirmed Pass 1 atomic ledger."
            )
        if abs(finalized.marks - old_marks) > 1e-6:
            adjusted_questions.append(row.questionNumber)
        updated_breakdown.append(finalized)

    return updated_breakdown, {"usage": meta.get("usage", {}), "adjustedQuestions": adjusted_questions}, warnings
