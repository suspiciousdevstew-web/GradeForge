# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from typing import Any, Literal, Optional
from .mark_budget import (
    compile_budget_aligned_atomic_points,
    extract_inline_or_equivalents,
    resolve_and_audit_rubric_mark_budget,
    split_top_level_alternative_routes,
)
from .math_units import parse_sig_fig_requirement
from .rag import extract_paper_code
from .rubric import (
    lookup_mapped_answer,
    map_student_answers_by_question,
    sanitize_question_stem_for_item,
    tokenize,
)
from .schemas import (
    AtomicMarkPoint,
    BreakdownItem,
    ExtractedDocument,
    MarkingResult,
    PrecisionOptions,
    RubricItem,
)
from .utils import round_half


COMMAND_WORD_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(?i)\b(?:evaluate|assess|to\s+what\s+extent|critically\s+analy[sz]e|discuss|justify|comment\s+on)\b|评价|评析|论证|论述", "Evaluate / Justify"),
    (r"(?i)\b(?:compare\s+and\s+contrast|compare|contrast|distinguish|differentiate)\b|比较|对比|区分", "Compare / Contrast"),
    (r"(?i)\b(?:analy[sz]e|examine)\b|分析", "Analyse / Examine"),
    (r"(?i)\b(?:explain\s+why|explain\s+how|explain|account\s+for|suggest\s+why)\b|解释|说明原因|阐述", "Explain"),
    (r"(?i)\b(?:calculate|compute|determine|find\s+the\s+value|solve|derive|prove|show\s+that|convert)\b|计算|求解|推导|证明", "Calculate / Derive"),
    (r"(?i)\b(?:draw|sketch|plot|label|annotate|construct|complete\s+the\s+(?:flowchart|flow\s+chart|table|diagram|chart|graph|truth\s+table|grid|tree|venn)|fill\s+in\s+the\s+(?:table|boxes|blanks|flowchart)|flowchart|flow\s+chart|trace\s+table|bar\s+chart|pie\s+chart|histogram|scatter|tree\s+diagram|venn|match)\b|作图|画出|标注|填表|流程图|柱状图|折线图|表格", "Diagram / Table"),
    (r"(?i)\b(?:describe|outline|summarize|summarise)\b|简述|描述|概述", "Describe / Outline"),
    (r"(?i)\b(?:state|identify|name|list|give|define|write\s+down|select|tick|circle)\b|写出|指出|列举|定义|选择", "State / Define"),
)


UNIT_TOKEN_RE = re.compile(
    r"(?<!\w)(?:k?m/s(?:\^?2|²)?|m\s*s\^-[12]|kg\s*m/s|kg\s*m\s*s\^-1|N\s*s|N/m|N\s*m\^-1|"
    r"mol\s*dm\^-3|mol/dm\^?3|mol/L|g\s*dm\^-3|g/dm\^?3|g/mol|g\s*mol\^-1|kJ\s*mol\^-1|kJ/mol|J\s*mol\^-1\s*K\^-1|"
    r"kg/m\^?3|g/cm\^?3|cm\^?3|dm\^?3|mm\^?3|"
    r"kB|MB|GB|TB|KiB|MiB|GiB|bps|kbps|Mbps|Gbps|Hz|kHz|MHz|GHz|"
    r"mJ|J|kJ|MJ|eV|kWh|mW|W|kW|MW|mV|V|kV|µA|uA|mA|A|kA|Ω|ohm|kΩ|MΩ|"
    r"µC|uC|mC|C|pF|nF|µF|uF|F|mT|T|Wb|Bq|kBq|MBq|rad/s|rad\s*s\^-1|"
    r"Pa|kPa|MPa|atm|N|kN|Nm|°C|K|mol|mmol|ppm|bpm|µm|um|nm|mg|g|kg|mm|cm|m|km|mL|L|ms|s|min|hr|%|rad|°)(?!\w)"
)


_AMBIGUOUS_SINGLE_UNITS = {
    "A", "V", "W", "J", "N", "K", "L", "B", "C", "F", "T", "m", "s", "g", "min", "hr",
}


def _extract_required_units_safely(criteria: str) -> list[str]:
    """
    Extract required scientific units while requiring a numeric prefix for ambiguous single-letter
    symbols ('A', 'B', 'C', 'K', 'N', 'm', 's', 'g') so MCQ options ('Answer: A') or variables ('m', 'K')
    are never misflagged as missing physical units.
    """
    found: list[str] = []
    text = criteria or ""
    must_units = bool(re.search(r"(?i)\b(?:must\s+(?:include|state|give)\s+units?|units?\s+required|with\s+units?)\b", text))
    scan_text = (
        text
        if must_units
        else re.sub(
            r"\(\s*(?:m\s*s(?:\s*\^?\s*[-−]?\s*[12])?|m/s2?|m|cm|mm|km|s|kg|g|N|J|kJ|W|kW|rad|deg|°|Nm|Ns)\s*\)",
            " ",
            text,
            flags=re.IGNORECASE,
        )
    )
    for m in UNIT_TOKEN_RE.finditer(scan_text):
        u = m.group(0)
        if u in _AMBIGUOUS_SINGLE_UNITS:
            prefix = scan_text[max(0, m.start() - 8) : m.start()]
            if not re.search(r"\d\s*$", prefix):
                continue
        if u not in found:
            found.append(u)
    return found[:8]


NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![A-Za-z])")


MARK_CODE_PREFIX_RE = re.compile(
    r"^\s*((?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)(?:\+(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)*)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)


_STEP_POINT_PREFIX_OR_SUFFIX_RE = re.compile(
    r"^\s*\[\+([0-9]+(?:\.[0-9]+)?)\s*(?:pt|pts|points?|marks?|分)\]\s*[:\-]?\s*(.+)$"
    r"|^(.+?)\s*\[\+([0-9]+(?:\.[0-9]+)?)\s*(?:pt|pts|points?|marks?|分)\]\s*$",
    re.IGNORECASE,
)


CHOICE_RULE_RE = re.compile(
    r"(?i)\b(?:any\s+(?P<word>one|two|three|four|five|\d+)(?:\s+(?:from|of)\s+\d+)?|"
    r"(?:each\s+)?to\s+max(?:imum)?\s+(?P<tomax>\d+)|"
    r"one\s+mark\s+each|1\s+mark\s+each|1\s+mark\s+per|up\s+to\s+(?P<upto>\d+))\b|任答|每点\s*1\s*分|各\s*1\s*分"
)


WORD_TO_INT = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


CAUSAL_CONNECTIVE_RE = re.compile(
    r"(?i)\b(?:because|therefore|thus|hence|so\s+that|due\s+to|as\s+a\s+result|leads\s+to|causes|allows|enables|prevents|since)\b|"
    r"因为|由于|因此|所以|从而|导致|使得|防止|以便"
)


EXAM_BOARD_GUIDANCE: dict[str, str] = {
    "auto": (
        "Universal Exam & Coursework Protocol (Edexcel, CAIE, AQA/OCR, IB, AP, Gaokao, University STEM, Essays, Labs & Custom Homework): "
        "adapt automatically to official mark-scheme codes (M1/A1/B1/R1/E1/CAO/ECF) OR custom teacher rubrics/point tables/worked solutions, "
        "require grounded student evidence, and keep explanations crisp."
    ),
    "cambridge_cie": (
        "Cambridge Assessment International Education (CIE / IGCSE / AS & A-Level) rules: "
        "enforce M (Method), A (Accuracy — dependent on M unless stated), B (Independent), OWTTE (accept equivalent wording with exact technical meaning), "
        "ISW (ignore subsequent working unless contradictory), and strict Reject / Ignore column directives."
    ),
    "edexcel_aqa": (
        "UK JCQ / Edexcel / AQA / OCR rules: apply M/dM/A/B/R/E mark codes, Indicative Content + List Rule, "
        "credit ECF on follow-through marks, and require correct units on final physics/chemistry calculations."
    ),
    "ib_diploma": (
        "IB Diploma Programme markband & analytic markscheme rules: distinguish command terms (State/Describe vs Explain/Evaluate), "
        "handle M1/(M1)/A1/(A1)/R1/AG codes, award ECF where working is clearly shown, and check 3 significant figures."
    ),
    "ap_college_board": (
        "AP / College Board FRQ & rubric scoring guidelines: score each part independently on task verbs (Identify, Describe, Explain, Justify, Calculate), "
        "answers need not be algebraic-simplified unless asked (3 decimal places for decimals), and carry values consistently across parts."
    ),
    "gaokao": (
        "中国中高考/日常作业阅卷规范：严格按采分点（公式分、步骤分、结果分、单位分）独立给分；推导题认可等价正确解法；专有名词错别字或自相矛盾表述严格扣分。"
    ),
    "university_stem": (
        "University STEM rubric standards: verify mathematical derivations step-by-step, check dimensional consistency and boundary conditions, "
        "credit valid alternative proofs/algorithms, and penalize algebraic sign/unit errors proportionally."
    ),
    "general_coursework": (
        "General Homework, Worksheet, Essay, Lab Report & Custom Rubric Protocol: "
        "adapt flexibly to teacher answer keys, analytic/percentage criteria, open-ended essays, lab analyses, and code submissions; "
        "credit valid equivalent reasoning or methods grounded in student work."
    ),
}


def coerce_precision_options(raw: Optional[PrecisionOptions | dict[str, Any]] = None) -> PrecisionOptions:
    if isinstance(raw, PrecisionOptions):
        return raw
    if isinstance(raw, dict):
        cleaned = dict(raw)
        if "markGranularity" in cleaned:
            try:
                g = float(cleaned["markGranularity"])
                cleaned["markGranularity"] = 1.0 if g >= 0.99 else 0.5
            except (TypeError, ValueError):
                cleaned.pop("markGranularity", None)
        if "numericTolerancePercent" in cleaned:
            try:
                cleaned["numericTolerancePercent"] = max(0.0, min(20.0, float(cleaned["numericTolerancePercent"])))
            except (TypeError, ValueError):
                cleaned.pop("numericTolerancePercent", None)
        try:
            return PrecisionOptions(**cleaned)
        except Exception as exc:
            # Drop only the invalid fields instead of discarding every user-supplied option.
            bad_fields: set[str] = set()
            errors_fn = getattr(exc, "errors", None)
            if callable(errors_fn):
                try:
                    for err in errors_fn():
                        loc = err.get("loc") or ()
                        if loc:
                            bad_fields.add(str(loc[0]))
                except Exception:
                    bad_fields = set()
            if bad_fields:
                try:
                    return PrecisionOptions(**{k: v for k, v in cleaned.items() if k not in bad_fields})
                except Exception:
                    pass
    return PrecisionOptions()


def enrich_rubric_for_precision(
    rubric: list[RubricItem],
    *,
    question_paper_text: str = "",
    mark_scheme_text: str = "",
    student_text: str = "",
    requested_max_marks: Optional[float] = None,
    spatial_pages: Optional[list[dict[str, Any]]] = None,
    reference_graphics: Optional[dict[str, str]] = None,
) -> list[RubricItem]:
    """Decompose each RubricItem into budget-verified atomic mark points, command words, units, numbers, and directives."""
    qp_map = (
        map_student_answers_by_question(question_paper_text, rubric, strip_prompts=False)
        if question_paper_text.strip()
        else {}
    )
    booklet_stems: dict[str, str] = {}
    if spatial_pages:
        try:
            from .spatial_layout import extract_booklet_question_stems

            booklet_stems = extract_booklet_question_stems(spatial_pages, rubric)
        except Exception:
            booklet_stems = {}

    ref_by_norm = {
        normalize_question_key(k): v
        for k, v in (reference_graphics or {}).items()
        if v
    }
    qp_paper_code = extract_paper_code(question_paper_text)
    enriched: list[RubricItem] = []
    for item in rubric:
        stem = ""
        if qp_map:
            stem, _ = lookup_mapped_answer(qp_map, item.questionNumber)
        nk = normalize_question_key(item.questionNumber)
        if not stem and booklet_stems:
            stem = booklet_stems.get(nk, "")
        elif stem and booklet_stems.get(nk) and "[Question " in booklet_stems[nk] and "Context]:" in booklet_stems[nk]:
            ctx_line = booklet_stems[nk].splitlines()[0]
            if ctx_line not in stem:
                stem = f"{ctx_line}\n{stem}".strip()
        stem = sanitize_question_stem_for_item(stem, item.questionNumber)
        ref_b64 = ref_by_norm.get(nk, "") or getattr(item, "referenceImageBase64", "")
        item_with_ref = item.model_copy(update={"referenceImageBase64": ref_b64}) if ref_b64 else item
        dec = decompose_rubric_item(item_with_ref, question_stem=stem, paper_code=qp_paper_code)
        if ref_b64 and "[Official Mark Scheme Target Diagram Attached]" not in dec.criteria:
            dec = dec.model_copy(
                update={
                    "criteria": f"{dec.criteria} ; [Official Mark Scheme Target Diagram Attached]".strip(" ;"),
                    "commandWord": "Diagram / Table" if dec.commandWord in {"", "General"} else dec.commandWord,
                }
            )
        enriched.append(dec)
    if (
        enriched
        and (
            requested_max_marks is not None
            or mark_scheme_text.strip()
            or question_paper_text.strip()
            or bool(spatial_pages)
        )
    ):
        eff_req = (
            float(requested_max_marks)
            if requested_max_marks is not None
            else sum(float(r.maxQuestionMarks) for r in enriched)
        )
        enriched, _eff_max, _audit = resolve_and_audit_rubric_mark_budget(
            enriched,
            requested_max_marks=eff_req,
            mark_scheme_text=mark_scheme_text,
            question_paper_text=question_paper_text,
            student_text=student_text,
            spatial_pages=spatial_pages,
        )
    return enriched


def _extract_scoring_meta(criteria: str, command_word: str, max_marks: float, existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    base_meta = dict(existing or {})
    if base_meta.get("mode"):
        return base_meta
    low = (criteria or "").lower()
    if _LOR_SCHEME_RE.search(criteria or ""):
        return {**base_meta, "mode": "level_of_response", "max_pairs": None, "allow_unambiguous_spelling": True}
    if "mark in pairs" in low or ("benefit" in low and "expansion" in low) or ("advantage" in low and "expansion" in low):
        m_pairs = re.search(r"(?i)\bmax(?:imum)?\s+([1-4])\s+(?:for\s+)?(?:benefits?|advantages?|pairs?)", criteria or "")
        max_pairs = int(m_pairs.group(1)) if m_pairs else max(1, int(max_marks // 2))
        return {
            **base_meta,
            "mode": "paired_benefit_expansion",
            "max_pairs": max_pairs,
            "allow_unambiguous_spelling": True,
        }
    if command_word == "Describe / Outline" or re.search(
        r"(?i)\b(?:1\s+mark\s+for\s+(?:name|check|type|term)\s*(?:,|and)\s*1\s+mark\s+for\s+description|for\s+description)\b",
        criteria or "",
    ):
        return {
            **base_meta,
            "mode": "entity_and_description",
            "max_pairs": None,
            "allow_unambiguous_spelling": True,
            "require_entity_and_mechanism": command_word == "Describe / Outline",
        }
    return {**base_meta, "mode": "independent_points", "max_pairs": None, "allow_unambiguous_spelling": True}


def decompose_rubric_item(item: RubricItem, *, question_stem: str = "", paper_code: str = "") -> RubricItem:
    question_stem = sanitize_question_stem_for_item(question_stem or item.questionStem, item.questionNumber)
    criteria = (item.criteria or "").strip()
    combined_prompt = f"{question_stem}\n{criteria}".strip()

    command_word = item.commandWord or _detect_command_word(combined_prompt)
    scoring_meta = _extract_scoring_meta(criteria, command_word, item.maxQuestionMarks, item.scoringMeta)
    eff_paper_code = item.paperCode or paper_code or extract_paper_code(criteria, question_stem)
    ignored = list(dict.fromkeys([*item.ignoredPoints, *_extract_clauses(criteria, r"(?i)\bignore\s*[:\-]?\s*([^.;|\n]{2,90})")]))
    accepted = list(
        dict.fromkeys(
            [
                *item.acceptedVariants,
                *_extract_clauses(criteria, r"(?i)(?:;\s*|\|\s*|\b)(?:accept|allow)\s*[:\-]?\s*([^.;|\n]{2,80})"),
            ]
        )
    )
    accepted = [a for a in accepted if a.lower() not in {"ecf", "ft", "owtte", "ora", "isw"}]

    positive_criteria = re.sub(
        r"(?i)(?:;\s*|\.\s+|\|\s*|\b)(?:ignore|do\s+not\s+(?:accept|allow|credit)|reject)\b[^.;|\n]*",
        " ",
        criteria,
    )
    req_units = _extract_required_units_safely(positive_criteria)
    req_numbers = [
        n
        for n in dict.fromkeys(NUMBER_TOKEN_RE.findall(positive_criteria))
        if n not in {"1", "2", "3"} or re.search(rf"\b{re.escape(n)}\s*(?:{UNIT_TOKEN_RE.pattern}|=)", positive_criteria)
    ][:8]

    selection_rule = _detect_selection_rule(criteria, item.maxQuestionMarks)
    max_selectable = _detect_max_selectable(criteria, item.maxQuestionMarks)
    sig_info = parse_sig_fig_requirement(combined_prompt)
    sig_parts = []
    if sig_info.get("sigFigs") is not None:
        sig_parts.append(f"{sig_info['sigFigs']} s.f.")
    if sig_info.get("decimalPlaces") is not None:
        sig_parts.append(f"{sig_info['decimalPlaces']} d.p.")
    sig_req_str = ", ".join(sig_parts)

    has_precompiled_custom = bool(item.atomicPoints and item.scoringMeta)
    atomic_points = (
        list(item.atomicPoints)
        if has_precompiled_custom
        else _build_atomic_mark_points(
            criteria=positive_criteria,
            max_marks=item.maxQuestionMarks,
            accepted_variants=accepted,
            command_word=command_word,
        )
    )

    decomposed = item.model_copy(
        update={
            "paperCode": eff_paper_code,
            "commandWord": command_word,
            "questionStem": question_stem.strip()[:800],
            "scoringMeta": scoring_meta,
            "ignoredPoints": ignored,
            "acceptedVariants": accepted,
            "requiredUnits": req_units,
            "requiredNumbers": req_numbers,
            "selectionRule": selection_rule,
            "maxSelectablePoints": max_selectable,
            "sigFigRequirement": sig_req_str,
            "atomicPoints": atomic_points,
        }
    )
    if not has_precompiled_custom:
        decomposed = compile_budget_aligned_atomic_points(decomposed, base_points=atomic_points)
    return decomposed


def _detect_command_word(text: str) -> str:
    for pattern, label in COMMAND_WORD_PATTERNS:
        if re.search(pattern, text or ""):
            return label
    return "General"


def _extract_clauses(text: str, pattern: str) -> list[str]:
    found: list[str] = []
    for m in re.finditer(pattern, text or ""):
        val = m.group(1).strip(" \"'.,:;-")
        if len(val) >= 2:
            found.append(val)
    return found


def _is_point_local_choice_phrase(criteria: str, max_marks: Optional[float]) -> bool:
    """Return True when 'any two / two of' sits inside one coded point of a multi-code rubric item (e.g. Q5(B) A1) rather than capping the whole question."""
    if not criteria or max_marks is None or max_marks < 2.0:
        return False
    primary_lns = [
        ln.strip()
        for ln in criteria.splitlines()
        if ln.strip() and not ln.strip().lower().startswith(("examiner note:", "alternative method:", "scoring note"))
    ]
    coded_lns = [ln for ln in primary_lns if MARK_CODE_PREFIX_RE.match(ln)]
    if len(coded_lns) >= 2:
        m = CHOICE_RULE_RE.search(criteria)
        if m:
            gd = m.groupdict()
            word = (gd.get("word") or gd.get("tomax") or gd.get("upto") or "").lower()
            val = WORD_TO_INT.get(word) if word in WORD_TO_INT else (int(word) if word.isdigit() else None)
            if val is not None and float(val) < float(max_marks) - 0.05:
                return True
    return False


def _detect_max_selectable(criteria: str, max_marks: Optional[float] = None) -> Optional[int]:
    if _is_point_local_choice_phrase(criteria, max_marks):
        return None
    m = CHOICE_RULE_RE.search(criteria or "")
    if not m:
        return None
    gd = m.groupdict()
    word = (gd.get("word") or gd.get("tomax") or gd.get("upto") or "").lower()
    if word in WORD_TO_INT:
        return WORD_TO_INT[word]
    if word.isdigit():
        return int(word)
    return None


_LOR_SCHEME_RE = re.compile(
    r"(?i)\b(?:level\s*[1-6]\s*[\(\[:\-]?\s*\d+\s*[–\-to]+\s*\d+|band\s*[1-6]\s*[\(\[:\-]?\s*\d+\s*[–\-to]+\s*\d+|markband\s*[1-6]|一类卷|二类卷)"
)


_AO_MARK_ALLOC_RE = re.compile(
    r"\b(AO[1-5])\s*(?:\([^)]{0,40}\))?\s*[\(\[:\-=]\s*([1-9][0-9]?)\s*(?:marks?|pts?)?",
    re.IGNORECASE,
)


def _detect_selection_rule(criteria: str, max_marks: float) -> str:
    if _LOR_SCHEME_RE.search(criteria or ""):
        return (
            f"Level-of-Response (LoR) Banded Rubric (0 to {max_marks:g} marks): "
            "bands are mutually exclusive — place response into the single best-fit Level first, then fine-tune the mark within that band (never sum multiple Levels)"
        )
    if _is_point_local_choice_phrase(criteria, max_marks):
        return f"Award up to {max_marks:g} mark(s) from all required criteria"
    m = CHOICE_RULE_RE.search(criteria or "")
    if not m:
        return f"Award up to {max_marks:g} mark(s) from all required criteria"
    gd = m.groupdict()
    word = (gd.get("word") or gd.get("tomax") or gd.get("upto") or "").lower()
    if word in WORD_TO_INT:
        return f"Any {WORD_TO_INT[word]} valid distinct point(s) (1 mark each, max {max_marks:g} marks)"
    if word.isdigit():
        return f"Any {int(word)} valid distinct point(s) (1 mark each, max {max_marks:g} marks)"
    return f"1 mark per valid distinct point up to {max_marks:g} marks"


def infer_effective_mark_granularity(
    precision: PrecisionOptions,
    mark_scheme_text: str = "",
    rubric: Optional[list[RubricItem]] = None,
) -> float:
    """
    Enforce whole-mark granularity (1.0, no 0.5 half-marks) when the mark scheme specifies
    'Marks awarded are always whole marks' or comes from an integer-mark exam board (CIE/Edexcel/AQA/IB/AP).
    """
    if precision.markGranularity >= 0.99:
        return 1.0
    ms_low = (mark_scheme_text or "").lower()
    if "always whole marks" in ms_low or "not half marks" in ms_low or "no half marks" in ms_low:
        return 1.0
    has_half_rubric_mark = any(abs((r.maxQuestionMarks * 2) % 2 - 1.0) < 0.05 for r in (rubric or []))
    if not has_half_rubric_mark:
        if precision.examBoard in {"cambridge_cie", "edexcel_aqa", "ib_diploma", "ap_college_board"}:
            return 1.0
        if any(sig in ms_low for sig in ("ucles", "cambridge international", "igcse", "edexcel", "aqa")):
            return 1.0
    return precision.markGranularity


_RUBRIC_META_INSTRUCTION_ONLY_RE = re.compile(
    r"(?i)^\s*(?:"
    r"allow\s+ecf|ecf|owtte|isw|cao|cso"
    r"|mark\s+in\s+pairs(?:\.?|\s+max\s*\d+.*)?"
    r"|for\s+each\s+bullet\s+point(?:\.?\s*mark\s+in\s+pairs.*)?"
    r"|(?:for\s+)?(?:corresponding\s+|matching\s+)?(?:description|explanation|benefit|expansion|advantage|disadvantage|reason|example)s?(?:\s+only|\s+examples?)?"
    r"|for\s+identification\s+of\s+(?:a\s+)?(?:suitable\s+)?[a-z][a-z\s/]{1,28}(?:\.?\s*examples?)?"
    r"|for\s+a\s+(?:benefit|advantage|similarity|difference|feature|description)\s+and\s+(?:for\s+)?a(?:n)?\s+(?:matching\s+|corresponding\s+)?(?:expansion|explanation|description|example)(?:\.?\s*examples?)?"
    r"|(?:1|one)\s+mark\s+for\s+(?:each\s+)?(?:benefit|advantage|point|name|identification|term|type|check|reason)(?:\s*(?:,|and|;)\s*(?:1|one)\s+mark\s+for\s+(?:each\s+)?(?:expansion|description|explanation|example))?"
    r"|for\s+(?:each\s+)?(?:benefit|advantage|name|term)(?:\s*(?:,|and|;)\s*(?:for\s+)?(?:expansion|description|explanation))?"
    r"|max(?:imum)?\s+\d+\s+(?:marks?\s+)?for\s+(?:benefits?|expansions?|descriptions?|names?|advantages?)(?:\s*(?:,|and|;)\s*max(?:imum)?\s+\d+\s+(?:marks?\s+)?for\s+(?:benefits?|expansions?|descriptions?))?"
    r"|(?:award|credit|give)\s+(?:up\s+to\s+)?\d*\s*(?:marks?\s+)?(?:each\s+)?(?:for\s*(?:any|each)?\s*:?)?"
    r")\s*$"
)


def _infer_point_mark_type(
    code: str,
    req: str,
    *,
    idx: int,
    total: int,
    command_word: str = "",
    saw_method: bool = False,
) -> Literal["M", "A", "B", "LOR"]:
    c_up = (code or "").strip().upper()
    if c_up == "LOR" or c_up.startswith("AO"):
        return "LOR"
    if c_up.startswith(("M", "DM", "DDM")):
        return "M"
    if c_up.startswith("A"):
        return "A"
    if c_up.startswith(("B", "SC", "C", "R")):
        return "B"

    req_low = (req or "").strip().lower()
    has_method_cue = bool(
        re.search(
            r"(?i)\b(?:working|method|formula|substitut|conversion|convert|divid|multipl|10\s*\*\s*256|16\^|2\^|step|showing)\b|[=×÷*/+]\s*\d",
            req or "",
        )
    )
    is_pure_final_val = bool(
        re.fullmatch(
            r"(?:answer\s*[:=]?\s*|final\s+answer\s*[:=]?\s*|cao\s*[:=]?\s*)?[-+]?[0-9A-Fa-f]+(?:\.[0-9]+)?(?:\s*[A-Za-z%/^0-9-]+)?",
            (req or "").strip(),
            re.I,
        )
        or re.search(r"(?i)\b(?:final\s+answer|correct\s+answer|cao)\b", req_low)
    )
    if total >= 2 and (command_word == "Calculate / Derive" or has_method_cue or saw_method):
        if has_method_cue and idx < total:
            return "M"
        if (saw_method and idx == total) or is_pure_final_val:
            return "A"
    return "B"


def _build_atomic_mark_points(
    *,
    criteria: str,
    max_marks: float,
    accepted_variants: list[str],
    command_word: str = "",
) -> list[AtomicMarkPoint]:
    # Handle Level-of-Response (LoR) / Banded Essay & Humanities / Economics rubrics cleanly
    if _LOR_SCHEME_RE.search(criteria or ""):
        ao_hits: list[tuple[str, float, str]] = []
        seen_aos: set[str] = set()
        for ln in (criteria or "").splitlines():
            for ao_m in _AO_MARK_ALLOC_RE.finditer(ln):
                ao_code = ao_m.group(1).upper()
                ao_pts = float(ao_m.group(2))
                if ao_code not in seen_aos and 0 < ao_pts <= max_marks:
                    seen_aos.add(ao_code)
                    ao_desc = re.sub(r"\s+", " ", ln).strip()[:160]
                    ao_hits.append((ao_code, ao_pts, ao_desc))
        ao_sum = sum(pts for _, pts, _ in ao_hits)
        if len(ao_hits) >= 2 and abs(ao_sum - max_marks) <= 1.0:
            return [
                AtomicMarkPoint(
                    pointId=ao_code,
                    markCode=ao_code,
                    requirement=f"{ao_code} ({ao_pts:g} marks): {ao_desc}",
                    maxMarks=ao_pts,
                )
                for ao_code, ao_pts, ao_desc in ao_hits
            ]
        return [
            AtomicMarkPoint(
                pointId="LOR",
                markCode="LOR",
                requirement=(
                    f"Holistic Level-of-Response (LoR) banded evaluation (0 to {max_marks:g} marks): "
                    "determine best-fit Level band from markSchemeCriteria and award exact mark within that band"
                ),
                maxMarks=max_marks,
                acceptedEquivalents=accepted_variants[:4],
            )
        ]

    # Separate 'Alternative method:', block-level 'OR' / 'Way 2', and 'Examiner note:' guidance lines so they don't double atomic point counts,
    # while attaching them directly onto AtomicMarkPoint.examinerNote / acceptedEquivalents so Alt/OR routes are never missed!
    aux_note_lines: list[str] = []
    primary_lines: list[str] = []
    for ln in (criteria or "").splitlines():
        if re.match(r"^\s*(?:alternative\s+method|alt(?:\s+\d+)?|examiner\s+notes?|scoring\s+notes?|general\s+scoring\s+notes?|notes?|\[shared\s+preamble)\b", ln, re.IGNORECASE):
            aux_note_lines.append(re.sub(r"\s+", " ", ln).strip())
        else:
            primary_lines.append(ln)
    joined_primary = "\n".join(primary_lines).strip() or (criteria or "")
    top_or_routes = split_top_level_alternative_routes(joined_primary)
    if len(top_or_routes) >= 2 and max_marks >= 2.0:
        from .mark_budget import _compute_single_route_mark_code_budget

        r0_budget, _ = _compute_single_route_mark_code_budget(top_or_routes[0], None)
        full_budget, _ = _compute_single_route_mark_code_budget(joined_primary, None)
        if 0 < r0_budget < max_marks - 0.05 and abs(full_budget - max_marks) <= 0.05:
            top_or_routes = [joined_primary]
    if len(top_or_routes) >= 2:
        base_criteria = top_or_routes[0]
        primary_lines = [ln for ln in base_criteria.splitlines() if ln.strip()]
        for extra_rt in top_or_routes[1:]:
            route_txt = re.sub(r"\s+", " ", extra_rt).strip()
            aux_note_lines.append(f"Alternative OR route: {route_txt}")
    else:
        base_criteria = joined_primary
    cleaned = re.sub(r"\s+", " ", base_criteria).strip()
    if not cleaned:
        return [
            AtomicMarkPoint(
                pointId="P1",
                requirement="Satisfy question mark-scheme requirement",
                maxMarks=max_marks,
            )
        ]

    # Strip compact table reference rows '[row: ...]', '[table-header: ...]', '[table-row: ...]' before atomic bullet splitting
    table_ref_rows = re.findall(r"\[(?:table-header|table-row|row):\s*[^\]]+\]", cleaned)
    cleaned_no_rows = re.sub(r"\s*\[(?:table-header|table-row|row):\s*[^\]]+\]", "", cleaned).strip()
    if cleaned_no_rows:
        cleaned = cleaned_no_rows

    # Fold "; Accept X" into preceding text so synonyms stay attached to their point
    cleaned = re.sub(r"(?i);\s*(?:accept|allow)\s*[:\-]?\s*([^;.\n]{1,50})", r" (accept: \1)", cleaned)
    cleaned = re.sub(r"(?i)(?:;\s*|\b)(?:deduct\s+if|penali[sz]e\s+if)\b[^.;\n]*", " ", cleaned)
    # Split '1 mark for X 1 mark for Y' or 'for first 4 rows for last 4 rows' (after MARK_RE stripped '1 mark')
    cleaned = re.sub(r"(?i)(?<!^)\s+\b(?:1\s+mark\s+)?for\s+(?=(?:the\s+)?(?:first|second|last|next|correct)\b)", " ; For ", cleaned)
    cleaned = re.sub(r"(?i)(?<!^)\s+\b1\s+mark\s+for\b", " ; For", cleaned)
    cleaned = re.sub(r"(?i)^\s*1\s+mark\s+for\b", "For", cleaned)
    cleaned = re.sub(r"(?i)\b(?:no\s+mark\s+for\s+choice\.?)\s*", " ", cleaned)
    cleaned = re.sub(r"(?i)\b(?:each\s+)?to\s+max(?:imum)?\s+\d+(?:\s+for\s+[a-z]+)?\b", " ", cleaned)
    cleaned = re.sub(r"(?i)(?:max|maximum)\s+\d+(?:\.[05])?\s*(?:marks?|pts?|points?)(?:\s+each)?\b|(?<!\+)\b\d+(?:\.[05])?\s*(?:marks?|pts?|points?)(?:\s+each)?\b", " ", cleaned)
    cleaned = re.sub(r"\[[0-9]+(?:\.[05])?\]", " ", cleaned)

    # Strip leading preamble like "Award one mark each for:" or "给分点："
    lead_match = re.search(
        r"(?i)(?:^\s*(?:[^;]{0,50}?\b)?(?:award|credit|give)\b(?:\s+one\s+mark\s+each)?(?:\s+for)?\s*[:\-]\s*|给分点[：:]\s*)(.+)",
        cleaned,
    )
    body = lead_match.group(1) if lead_match else cleaned

    # Ensure M1:, dM1:, A1*:, A1ft:, A1F:, A1cao:, B1:, R1:, E1:, [+1pt]: start fresh semicolon segments while keeping their tag
    body = re.sub(
        r"(?<!^)\s+\b((?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)(?:\+(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)*)\s*[:\-]\s*",
        r" ; \1: ",
        body,
        flags=re.IGNORECASE,
    )
    body = re.sub(
        r"(?<!^)\s+(\[\+[0-9]+(?:\.[0-9]+)?\s*(?:pt|pts|points?|marks?|分)\]\s*:)",
        r" ; \1 ",
        body,
        flags=re.IGNORECASE,
    )
    has_explicit_scheme_codes = bool(
        re.search(r"\b(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?\s*:|\[\+[0-9]+(?:\.[0-9]+)?\s*(?:pt|pts|points?|marks?|分)\]", body, re.IGNORECASE)
    )

    if max_marks >= 2.0 and len(re.findall(r"\b[A-Z][A-Za-z\- ]{2,28}:\s*[\uf0b7\u2022•]", body)) >= 2:
        body = re.sub(r"(?<!^)\s+(?=[A-Z][A-Za-z\- ]{2,28}:\s*[\uf0b7\u2022•])", " ; ", body)
        body = re.sub(r":\s*[\uf0b7\u2022•]\s*", ": ", body)

    if max_marks >= 2.0 and len(re.findall(r"(?:Label\s+[A-F]|Box\s+[1-9][0-9]?)\s*:", body)) >= 2:
        body = re.sub(r"(?<!^)\s+(?=(?:Label\s+[A-F]|Box\s+[1-9][0-9]?)\s*:)", " ; ", body)
        lbl_parts = [p.strip() for p in body.split(";") if re.match(r"^\s*(?:Label\s+[A-F]|Box\s+[1-9][0-9]?)\s*:", p.strip())]
        if len(lbl_parts) >= 2 and abs(len(lbl_parts) - max_marks) <= 0.05:
            body = " ; ".join(lbl_parts)

    line_joined_body = "\n".join(primary_lines) if has_explicit_scheme_codes and len(primary_lines) >= 2 else body
    if line_joined_body is not body:
        line_joined_body = re.sub(
            r"(?<!^)(?<![\n;])\s+\b((?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)(?:\+(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)*)\s*[:\-]\s*",
            r"\n\1: ",
            line_joined_body,
            flags=re.IGNORECASE,
        )

    raw_segments: list[tuple[str, str]] = []
    split_pat = r"(?:\n|•|\u2022|\u2023|\u25cf|\u25aa|\u25e6|\uf0b7|\uf0a7|\uf0d8)" if has_explicit_scheme_codes and len(primary_lines) >= 2 else r"(?:\n|;|；|•|\u2022|\u2023|\u25cf|\u25aa|\u25e6|\uf0b7|\uf0a7|\uf0d8)"
    for seg in re.split(split_pat, line_joined_body):
        seg = seg.strip(" .:-。")
        if not seg or seg.lower().startswith("[shared preamble:"):
            continue
        step_pt_m = _STEP_POINT_PREFIX_OR_SUFFIX_RE.match(seg)
        if step_pt_m:
            pts_str = step_pt_m.group(1) or step_pt_m.group(4) or "1"
            req_step = (step_pt_m.group(2) or step_pt_m.group(3) or "").strip(" .,:;-。")
            if req_step:
                raw_segments.append((f"+{pts_str}", req_step))
            continue
        code_match = MARK_CODE_PREFIX_RE.match(seg)
        if code_match:
            raw_code_group = code_match.group(1).upper()
            req = code_match.group(2).strip(" .,:;-")
            if req:
                sub_codes = [c.strip() for c in raw_code_group.split("+") if c.strip()]
                if len(sub_codes) >= 2:
                    for sc_idx, sc in enumerate(sub_codes, start=1):
                        role_hint = (
                            "Method for: "
                            if sc.endswith("M1") or sc.startswith(("M", "DM", "DDM"))
                            else ("Accuracy/result for: " if sc.startswith("A") else f"Part {sc_idx} of: ")
                        )
                        raw_segments.append((sc, f"{role_hint}{req}"))
                else:
                    raw_segments.append((sub_codes[0], req))
            continue

        # Only comma-split when no bullet/explicit scheme segments were present and criteria is a compact comma list
        if (
            not has_explicit_scheme_codes
            and max_marks >= 1.5
            and ("," in seg or "、" in seg)
            and not re.search(r"[\uf0b7\u2022•;//]", base_criteria or "")
        ):
            sub_parts = [p.strip(" .,:;-。，、") for p in re.split(r"\s*[,，、]\s*", seg) if len(tokenize(p)) >= 1]
            if len(sub_parts) >= 2:
                for sp in sub_parts:
                    raw_segments.append(("", sp))
                continue
        if not has_explicit_scheme_codes or not re.match(r"(?i)^mark\s+parts\b", seg):
            raw_segments.append(("", seg))

    # If a question has explicit coded rows (M1/A1/B1), drop uncoded given-equation echo headers (e.g. 'dy/dx - 3y tan x = sec^2 x')
    if any(c for c, _ in raw_segments) and any(not c for c, _ in raw_segments):
        coded_only = [(c, r) for c, r in raw_segments if c]
        coded_sum = sum(
            float(c[1:]) if c.startswith("+") else (float(m.group(1)) if (m := re.search(r"([1-9])", c)) else 1.0)
            for c, _ in coded_only
        )
        if coded_sum >= max_marks - 0.01:
            raw_segments = coded_only

    filtered: list[tuple[str, str]] = []
    for code, req in raw_segments:
        req_clean = re.sub(
            r"(?i)^\s*(?:any\s+(?:one|two|three|four|\d+)(?:\s+from\s+\d+)?(?!\s+of\b)|mark\s+in\s+pairs\s*[:;.\-]?|each|examples?)\s*[:\-]?\s*",
            "",
            req,
        ).strip(" .,:;-")
        req_clean = re.sub(r"(?i)\s*[.;]?\s*\bexamples?\s*$", "", req_clean).strip(" .,:;-")
        if not req_clean or _RUBRIC_META_INSTRUCTION_ONLY_RE.match(req_clean):
            continue
        if not code and re.match(
            r"(?i)^(?:for\s+description|for\s+benefit\s+and\s+expansion|benefit\s+and\s+expansion|mark\s+in\s+pairs)\b",
            req_clean,
        ) and len(tokenize(req_clean)) <= 4:
            continue
        if not code and len(tokenize(req_clean)) == 0 and not NUMBER_TOKEN_RE.search(req_clean) and not re.search(r"[A-Za-zα-ωπθ√∫∑±=<>≤≥]", req_clean):
            continue
        filtered.append((code, req_clean))

    if not filtered:
        filtered = [("", cleaned)]
    if table_ref_rows and filtered:
        ref_summary = " / ".join(
            re.sub(r"^(?:table-header|table-row|row):\s*", "", r.strip("[]"))
            for r in table_ref_rows[:10]
        )
        filtered[0] = (filtered[0][0], f"{filtered[0][1]} (Reference table: {ref_summary})")

    n_points = len(filtered)
    is_choice = bool(CHOICE_RULE_RE.search(criteria or ""))
    if is_choice or n_points >= int(max(1, round(max_marks))):
        per_point_marks = 1.0 if max_marks >= 1.0 else max_marks
    else:
        per_point_marks = max(0.5, round_half(max_marks / max(1, n_points)))

    points: list[AtomicMarkPoint] = []
    point_cap = max(12, int(round(max_marks)) + 2)
    capped_filtered = filtered[:point_cap]
    saw_m = False
    code_notes_map: dict[str, list[str]] = {}
    general_binding_notes: list[str] = []
    fallback_note_segs: list[str] = []
    for aux_ln in aux_note_lines:
        clean_aux = re.sub(r"^(?:Examiner\s+note|Scoring\s+note|Note)\s*:\s*", "", str(aux_ln or ""), flags=re.IGNORECASE).strip()
        if not clean_aux:
            continue
        m_code_note = re.match(
            r"^(?:b[1-9])?((?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|isw|dep|\*)?)\s*[:\-]\s*(.+)$",
            clean_aux,
            flags=re.IGNORECASE,
        )
        if m_code_note:
            c_key = m_code_note.group(1).upper()
            code_notes_map.setdefault(c_key, []).append(clean_aux)
            base_c = re.sub(r"(?:FT|F|CAO|CSO|OE|ISW|DEP)$", "", c_key)
            if base_c != c_key:
                code_notes_map.setdefault(base_c, []).append(clean_aux)
        elif re.search(
            r"(?i)\b(?:calculator\s+technology|intermediate\s+line|unacceptable\s+proof|without\s+(?:working|sight)|scores?\s+[mabd]|do\s+not\s+(?:accept|allow|award)|condone|must\s+(?:be|see|show|follow))\b",
            clean_aux,
        ):
            general_binding_notes.append(clean_aux)
        else:
            fallback_note_segs.append(clean_aux)

    joined_general_notes = " ; ".join(dict.fromkeys(general_binding_notes))
    joined_fallback_notes = " ; ".join(dict.fromkeys(fallback_note_segs))
    for idx, (code, req) in enumerate(capped_filtered, start=1):
        is_step_val_only = bool(code and code.startswith("+"))
        if is_step_val_only:
            code_val = float(code[1:])
            display_code = ""
        else:
            m_num = re.search(r"([1-9])", code or "")
            code_val = float(m_num.group(1)) if m_num else per_point_marks
            display_code = code
        pt_max = min(max_marks, code_val)
        m_type = _infer_point_mark_type(
            display_code,
            req,
            idx=idx,
            total=len(capped_filtered),
            command_word=command_word,
            saw_method=saw_m,
        )
        if m_type == "M":
            saw_m = True
        pt_note_parts: list[str] = []
        if display_code:
            d_up = display_code.upper()
            base_d = re.sub(r"(?:FT|F|CAO|CSO|OE|ISW|DEP)$", "", d_up)
            matched_c_notes = list(dict.fromkeys([*(code_notes_map.get(d_up) or []), *(code_notes_map.get(base_d) or [])]))
            if matched_c_notes:
                pt_note_parts.append(" ; ".join(matched_c_notes))
        if joined_general_notes:
            pt_note_parts.append(joined_general_notes)
        if not pt_note_parts and joined_fallback_notes and idx == len(capped_filtered):
            pt_note_parts.append(joined_fallback_notes)
        pt_note = " ; ".join(dict.fromkeys(pt_note_parts))[:520] if pt_note_parts else ""
        inline_eqs = extract_inline_or_equivalents(req)
        pt_eqs = list(dict.fromkeys([*inline_eqs, *(accepted_variants[:4] if idx == 1 else [])]))[:8]
        points.append(
            AtomicMarkPoint(
                pointId=display_code if display_code and all(p.pointId != display_code for p in points) else f"P{idx}",
                markCode=display_code,
                markType=m_type,
                requirement=req,
                examinerNote=pt_note,
                maxMarks=pt_max,
                acceptedEquivalents=pt_eqs,
                requiredNumbers=list(dict.fromkeys(NUMBER_TOKEN_RE.findall(req)))[:4],
                requiredUnits=list(dict.fromkeys(UNIT_TOKEN_RE.findall(req)))[:4],
            )
        )
    # GradeForge v6.0.0 Atomic-Point Sum Integrity Guard:
    # On non-choice items, never let under-parsed coded rows silently hard-cap score below max_marks (e.g. WFM02 Q5(A) 3/4).
    if not is_choice and points and max_marks >= 1.0:
        pts_sum = sum(float(p.maxMarks) for p in points)
        deficit = round_half(max_marks - pts_sum)
        if deficit >= 0.5:
            next_idx = len(points) + 1
            points.append(
                AtomicMarkPoint(
                    pointId=f"P{next_idx}",
                    markCode="",
                    markType="A" if saw_m else "B",
                    requirement=f"Additional required mark-scheme step/result ({deficit:g}m) from criteria: {cleaned[:180]}",
                    examinerNote="Auto-balanced to match declared question total (verify against official MS).",
                    maxMarks=deficit,
                    acceptedEquivalents=[],
                    requiredNumbers=[],
                    requiredUnits=[],
                )
            )
    return points


def combined_student_text(student_documents: list[ExtractedDocument]) -> str:
    return "\n\n".join(doc.text for doc in student_documents if doc.text.strip()).strip()


def normalize_question_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def verifier_row(question_number: str, verifier_result: MarkingResult) -> Optional[BreakdownItem]:
    key = normalize_question_key(question_number)
    for row in verifier_result.breakdown:
        if normalize_question_key(row.questionNumber) == key:
            return row
    return None


def clean_evidence(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(value or "")).strip(" -•\t\r\n\"'")
    return cleaned[:240]


def main_question_prefix(question_number: str) -> str:
    m = re.match(r"^(\d+)", str(question_number or "").strip())
    return m.group(1) if m else str(question_number or "").strip()
