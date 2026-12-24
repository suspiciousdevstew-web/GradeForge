# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from typing import Any, Literal, Optional
import sympy as sp
from .mark_budget import (
    extract_inline_and_conjuncts,
    extract_inline_or_equivalents,
)
from .rubric import (
    tokenize,
)
from .schemas import (
    AtomicMarkPoint,
    PointDecision,
    PrecisionOptions,
    RubricItem,
)
from .symbolic_verifier import (
    _SHOW_ALL_WORKING_RE,
    parse_math_expression,
    strip_math_prose_wrapper,
)
from .precision_rubric import (
    NUMBER_TOKEN_RE,
)
from .precision_context import (
    _normalize_math_compact,
)
from .precision_prose import (
    clean_scanned_answer_for_display,
)


_IMPLICATION_RATIONALE_RE = re.compile(
    r"(?i)^\s*implies\b|\bis\s+implied\b|\bimplied\s+by\b|\bimplicitly\s+(?:states|covers|implies|shows)\b|\bby\s+implication\b"
)


_CONTRASTING_ENTITY_SYNONYMS: dict[str, set[str]] = {
    "server": {"server", "servers", "host", "hosts", "central", "mainframe", "backend"},
    "compiler": {"compiler", "compilers", "compiled", "executable"},
    "interpreter": {"interpreter", "interpreters", "interpreted"},
    "foreign": {"foreign"},
    "ram": {"ram", "volatile"},
    "rom": {"rom", "nonvolatile", "firmware", "bootstrap", "bios"},
    "mitosis": {"mitosis", "mitotic", "diploid", "identical"},
    "meiosis": {"meiosis", "meiotic", "haploid", "gamete", "gametes"},
    "xylem": {"xylem", "transpiration", "lignin", "vessels"},
    "phloem": {"phloem", "translocation", "sieve", "sucrose"},
    "endothermic": {"endothermic", "absorbs", "absorbed", "taken"},
    "exothermic": {"exothermic", "releases", "released", "given"},
    "alkane": {"alkane", "alkanes", "saturated"},
    "alkene": {"alkene", "alkenes", "unsaturated"},
    "aerobic": {"aerobic"},
    "anaerobic": {"anaerobic", "fermentation", "lactate", "lactic"},
    "anode": {"anode", "anodes"},
    "cathode": {"cathode", "cathodes"},
}


_CONTRASTING_ENTITY_ANTONYMS: dict[str, set[str]] = {
    "server": {"client", "clients", "switch", "router"},
    "compiler": {"interpreter", "interpreters", "interpreted", "assembler"},
    "interpreter": {"compiler", "compilers", "compiled", "assembler"},
    "foreign": {"primary", "candidate"},
    "ram": {"rom", "nonvolatile", "firmware"},
    "rom": {"ram", "volatile"},
    "mitosis": {"meiosis", "meiotic", "haploid", "gamete", "gametes"},
    "meiosis": {"mitosis", "mitotic", "diploid"},
    "xylem": {"phloem", "translocation", "sieve"},
    "phloem": {"xylem", "transpiration", "lignin"},
    "endothermic": {"exothermic", "releases", "released"},
    "exothermic": {"endothermic", "absorbs", "absorbed"},
    "alkane": {"alkene", "alkenes", "alkyne", "alkynes", "unsaturated"},
    "alkene": {"alkane", "alkanes", "alkyne", "alkynes", "saturated"},
    "aerobic": {"anaerobic", "fermentation"},
    "anaerobic": {"aerobic"},
    "anode": {"cathode", "cathodes"},
    "cathode": {"anode", "anodes"},
}


def _missing_mandatory_contrasting_entity(requirement: str, student_evidence: str) -> Optional[str]:
    """
    If EVERY acceptable '//' branch of a mark-point requirement explicitly requires a contrasting technical
    entity (such as 'server' rather than 'client', or 'meiosis' rather than 'mitosis'), verify that the
    student's answer actually mentions it (allowing true OCR typos while blocking opposite-term collisions).
    """
    req_text = (requirement or "").strip()
    ev_text = (student_evidence or "").strip()
    if not req_text or not ev_text:
        return None

    branches = [b.strip().lower() for b in re.split(r"//|\(accept:|\bor\b", req_text, flags=re.IGNORECASE) if b.strip()]
    if not branches:
        branches = [req_text.lower()]

    ev_words = re.findall(r"[a-z0-9]+", ev_text.lower())
    ev_word_set = set(ev_words)

    for entity, valid_forms in _CONTRASTING_ENTITY_SYNONYMS.items():
        # Require that EVERY alternative branch in the mark-point requirement explicitly demands this entity
        # (ignoring parenthetical qualifiers like '(of the server)'!)
        branches_no_parens = [re.sub(r"\([^)]*\)", " ", b) for b in branches]
        if all(re.search(rf"\b{re.escape(entity)}s?\b", b) for b in branches_no_parens):
            antonyms = _CONTRASTING_ENTITY_ANTONYMS.get(entity, set())
            found = False
            for vf in valid_forms:
                if vf in ev_word_set:
                    found = True
                    break
                if len(vf) >= 5:
                    for ew in ev_words:
                        if len(ew) < 4 or ew in antonyms:
                            continue
                        vf_sim = SequenceMatcher(None, vf, ew).ratio()
                        if vf_sim >= 0.78:
                            ant_sim = max((SequenceMatcher(None, ant, ew).ratio() for ant in antonyms), default=0.0)
                            if vf_sim > ant_sim:
                                found = True
                                break
                    if found:
                        break
            if not found:
                return entity
    return None


def _enforce_anti_implication_and_double_counting(
    ledger: list[PointDecision],
    *,
    student_evidence: str,
    question_stem: str,
    strictness: str,
    q_num: str,
    warnings: list[str],
) -> None:
    """
    Deterministically revoke over-generous LLM awards caused by:
    1. Awarding an independent mark point purely 'by implication' from a converse point.
    2. Awarding a point that requires a specific contrasting entity (e.g. 'server') when absent from student answer.
    3. Double-counting the exact same single student clause across two separate 1-mark B points.
    """
    if strictness == "generous_formative" or not ledger:
        return

    stem_toks = set(tokenize(question_stem or ""))

    for pt in ledger:
        if pt.awardedMarks <= 0:
            continue
        # 1. Implication revocation
        if _IMPLICATION_RATIONALE_RE.search(pt.rationale or ""):
            pt.awardedMarks = 0.0
            pt.status = "not_awarded"
            pt.rationale = f"{pt.rationale} [Revoked: exam-board marking requires explicit statement, not implication.]".strip()
            warnings.append(f"Q{q_num} [{pt.pointId}]: revoked implied mark award.")
            continue

        # 2. Mandatory contrasting-entity check (e.g. 'server' in Q1(e) / Q1(c))
        missing_ent = _missing_mandatory_contrasting_entity(pt.requirement, student_evidence)
        if missing_ent:
            pt.awardedMarks = 0.0
            pt.status = "not_awarded"
            pt.rationale = (
                f"{pt.rationale} [Revoked: mark point explicitly requires '{missing_ent}', which is not present in the student's response.]"
            ).strip()
            warnings.append(f"Q{q_num} [{pt.pointId}]: revoked mark missing required concept '{missing_ent}'.")

    # 3. Anti-double-counting: enforce single-clause deduplication ONLY across independent B-marks (skip math derivations)!
    _q_blob = f"{question_stem}\n{student_evidence}\n" + "\n".join(f"{p.requirement} {p.verbatimQuote}" for p in ledger)
    is_math_derivation = bool(re.search(r"(?i)(?:\\frac|\\int|\\sqrt|[∫√²³]|\bd[yvrsx]/d[tx]\b|\b(?:dv/dt|dr/dt|dy/dx|suvat|kinematics|acceleration|velocity|displacement|integrate|differentiate|vector|M1|DM1|A1)\b|\d[ij]\s*[+−\-])", _q_blob))
    awarded_b_pts = [] if is_math_derivation else [pt for pt in ledger if pt.awardedMarks > 0 and pt.maxMarks <= 1.0 and pt.verbatimQuote and pt.markType == "B" and not (pt.markCode or "").upper().startswith(("M", "DM", "DDM", "A", "LOR"))]
    if len(awarded_b_pts) >= 2:
        for i in range(len(awarded_b_pts)):
            pt_i = awarded_b_pts[i]
            if pt_i.awardedMarks <= 0:
                continue
            toks_i = [t for t in tokenize(pt_i.verbatimQuote) if t not in stem_toks] or tokenize(pt_i.verbatimQuote)
            if not toks_i:
                continue
            for j in range(i + 1, len(awarded_b_pts)):
                pt_j = awarded_b_pts[j]
                if pt_j.awardedMarks <= 0 or pt_i.pointId == pt_j.pointId:
                    continue
                toks_j = [t for t in tokenize(pt_j.verbatimQuote) if t not in stem_toks] or tokenize(pt_j.verbatimQuote)
                if not toks_j:
                    continue
                set_i, set_j = set(toks_i), set(toks_j)
                smaller = min(len(set_i), len(set_j))
                overlap_ratio = len(set_i & set_j) / max(1, smaller)
                combined_q = pt_i.verbatimQuote if len(pt_i.verbatimQuote) >= len(pt_j.verbatimQuote) else pt_j.verbatimQuote
                has_two_clauses = bool(re.search(r"\b(?:and|also|while|whereas|but)\b|[,;.]\s*\S|\([^()]+,[^()]+\)|=.*=|[<>≤≥][^<>≤≥\n]{1,24}[<>≤≥]|±", combined_q, re.IGNORECASE))
                if overlap_ratio >= 0.85 and not has_two_clauses and len(re.findall(r"[=+\-−*/^∫√²³<>≤≥≠±]", combined_q)) < 3:
                    # v6.0.0 multi-peak / multi-fact guard: never revoke distinct chemistry peaks (e.g. IR O-H vs C=O) quoted concisely on one line
                    _wavenum_ranges = re.findall(r"\b\d{3,4}\s*[-–—]\s*\d{3,4}\b", combined_q)
                    _func_groups = re.findall(r"(?i)\b(?:o\s*[-–]\s*h|c\s*=\s*o|c\s*[-–]\s*o|n\s*[-–]\s*h|c\s*=\s*c|c\s*≡\s*n|ester|hydroxyl?|alcohol|carbonyl|carboxylic|amine|amide|ketone|aldehyde)\b", combined_q)
                    _req_i_nums = set(re.findall(r"\b\d{3,4}\b", pt_i.requirement or ""))
                    _req_j_nums = set(re.findall(r"\b\d{3,4}\b", pt_j.requirement or ""))
                    if len(_wavenum_ranges) >= 2 or len({g.lower().replace(" ", "") for g in _func_groups}) >= 2 or (
                        _req_i_nums and _req_j_nums and _req_i_nums.isdisjoint(_req_j_nums)
                    ):
                        continue
                    # Keep whichever point's requirement has stronger token overlap with the shared quote
                    req_i_ov = len(set(tokenize(pt_i.requirement)) & set_i)
                    req_j_ov = len(set(tokenize(pt_j.requirement)) & set_j)
                    loser = pt_j if req_i_ov >= req_j_ov else pt_i
                    loser.awardedMarks = 0.0
                    loser.status = "not_awarded"
                    loser.rationale = (
                        f"{loser.rationale} [Revoked: single-clause statement already credited under another mark point; cannot double-count.]"
                    ).strip()
                    warnings.append(f"Q{q_num} [{loser.pointId}]: revoked duplicate single-clause double-count.")


_STRICT_SCIENCE_SUBJECT_RE = re.compile(
    r"(?i)\b(?:bio(?:logy)?|chem(?:istry)?|phys(?:ics)?|science|comp(?:uter)?\s*sci(?:ence)?|computing|\bcs\b|"
    r"9700|9701|9702|9618|0610|0620|0625|0478|wbi\d{2}|wch\d{2}|wph\d{2})\b|生物|化学|物理|计算机|科学"
)


_MATH_SUBJECT_RE = re.compile(
    r"(?i)\b(?:math(?:ematics|s)?|further\s*math(?:ematics|s)?|pure\s*math(?:ematics|s)?|calculus|algebra|geometry|"
    r"trigonometry|mechanics|statistics|wma1\d|wfm0\d|wme0\d|wst0\d|9709|9231|0580|0606|9ma0|9fm0)\b|数学|高数|微积分"
)


_STRICT_SCIENCE_TECHNICAL_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Biology
    ("active site", (r"\bactive\s+sites?\b",)), ("enzyme-substrate complex", (r"\benzyme[\s\-]+substrate\s+complex(?:es)?\b", r"\bes\s+complex(?:es)?\b")),
    ("water potential", (r"\bwater\s+potential\b", r"\bpsi\b")), ("osmosis", (r"\bosmosis\b", r"\bosmotic\b")),
    ("partially permeable", (r"\b(?:partially|semi|selectively)[\s\-]+permeable\b",)), ("active transport", (r"\bactive\s+transport\b",)),
    ("concentration gradient", (r"\bconcentration\s+gradients?\b",)), ("denature", (r"\bdenatur(?:e|ed|es|ing|ation)\b",)),
    ("complementary", (r"\bcomplementary\b",)), ("phospholipid bilayer", (r"\bphospholipid\s+bilayers?\b",)),
    ("peptide bond", (r"\bpeptide\s+bonds?\b",)), ("glycosidic bond", (r"\bglycosidic\s+bonds?\b",)),
    ("mitosis", (r"\bmitosis\b", r"\bmitotic\b")), ("meiosis", (r"\bmeiosis\b", r"\bmeiotic\b")),
    ("allele", (r"\balleles?\b",)), ("transcription", (r"\btranscription\b",)), ("translation", (r"\btranslation\b",)),
    ("ribosome", (r"\bribosomes?\b",)), ("mitochondria", (r"\bmitochondri(?:a|on|al)\b",)), ("chloroplast", (r"\bchloroplasts?\b",)),
    ("natural selection", (r"\bnatural\s+selection\b",)), ("transpiration", (r"\btranspiration\b",)), ("translocation", (r"\btranslocation\b",)),
    ("homeostasis", (r"\bhomeostasis\b", r"\bhomeostatic\b")), ("negative feedback", (r"\bnegative\s+feedback\b",)),
    ("neurotransmitter", (r"\bneurotransmitters?\b", r"\bacetylcholine\b")), ("synapse", (r"\bsynap(?:se|ses|tic)\b",)),
    ("action potential", (r"\baction\s+potentials?\b",)), ("depolarisation", (r"\bdepolari[sz](?:ation|e|ed|es|ing)\b",)),
    ("phagocytosis", (r"\bphagocyt(?:osis|ic|es?)\b",)), ("antibody", (r"\bantibod(?:y|ies)\b",)), ("antigen", (r"\bantigens?\b",)),
    # Chemistry
    ("activation energy", (r"\bactivation\s+energ(?:y|ies)\b", r"\bE_?a\b")), ("electronegativity", (r"\belectronegativ(?:ity|e)\b",)),
    ("hydrogen bond", (r"\bhydrogen\s+bond(?:s|ing)?\b", r"\bh[\s\-]+bond(?:s|ing)?\b")), ("lone pair", (r"\blone\s+pairs?\b", r"\bnon[\s\-]+bonding\s+pairs?\b")),
    ("nucleophile", (r"\bnucleophil(?:e|es|ic)\b",)), ("electrophile", (r"\belectrophil(?:e|es|ic)\b",)),
    ("free radical", (r"\bfree[\s\-]+radicals?\b", r"\bradicals?\b")), ("homolytic", (r"\bhomolytic\b",)), ("heterolytic", (r"\bheterolytic\b",)),
    ("carbocation", (r"\bcarbocations?\b",)), ("dynamic equilibrium", (r"\bdynamic\s+equilibrium\b",)),
    ("delocalised", (r"\bdelocali[sz](?:ed|ation)\b",)), ("disproportionation", (r"\bdisproportionation\b",)),
    ("stereoisomer", (r"\bstereoisomers?(?:ism)?\b",)), ("enantiomer", (r"\benantiomers?\b", r"\boptical\s+isomers?\b")),
    ("chiral", (r"\bchiral(?:ity)?\b",)), ("precipitate", (r"\bprecipitat(?:e|es|ion)\b", r"\bppt\b")),
    # Physics
    ("electromotive force", (r"\belectromotive\s+force\b", r"\be\.?m\.?f\.?\b")), ("potential difference", (r"\bpotential\s+difference\b", r"\bp\.?d\.?\b")),
    ("internal resistance", (r"\binternal\s+resistance\b",)), ("superposition", (r"\bsuperposition\b",)),
    ("coherent", (r"\bcoheren(?:t|ce)\b",)), ("path difference", (r"\bpath\s+difference\b",)), ("phase difference", (r"\bphase\s+difference\b",)),
    ("diffraction", (r"\bdiffract(?:ion|ed|s)?\b",)), ("refraction", (r"\brefract(?:ion|ed|s)?\b",)),
    ("total internal reflection", (r"\btotal\s+internal\s+reflection\b", r"\bTIR\b")), ("critical angle", (r"\bcritical\s+angles?\b",)),
    ("work function", (r"\bwork\s+function\b",)), ("threshold frequency", (r"\bthreshold\s+frequenc(?:y|ies)\b",)),
    ("centripetal", (r"\bcentripetal\b",)), ("resonance", (r"\bresonan(?:ce|t)\b",)), ("magnetic flux", (r"\bmagnetic\s+flux\b",)),
    ("specific heat capacity", (r"\bspecific\s+heat\s+capacit(?:y|ies)\b",)), ("latent heat", (r"\blatent\s+heat\b",)),
    # Computer Science
    ("encapsulation", (r"\bencapsulat(?:ion|e|ed|es|ing)\b",)), ("polymorphism", (r"\bpolymorphi(?:sm|c)\b",)),
    ("inheritance", (r"\binherit(?:ance|s|ed|ing)?\b",)), ("abstraction", (r"\babstract(?:ion)?\b",)), ("recursion", (r"\brecursi(?:on|ve)\b",)),
    ("virtual memory", (r"\bvirtual\s+memory\b",)), ("packet switching", (r"\bpacket\s+switching\b",)), ("circuit switching", (r"\bcircuit\s+switching\b",)),
    ("primary key", (r"\bprimary\s+keys?\b",)), ("foreign key", (r"\bforeign\s+keys?\b",)),
    ("interrupt", (r"\binterrupts?\b", r"\bISR\b")), ("accumulator", (r"\baccumulators?\b", r"\bACC\b")), ("program counter", (r"\bprogram\s+counters?\b", r"\bPC\b")),
)


def detect_subject_grading_regime(subject: str, text_blob: str = "") -> Literal["math_equivalence", "strict_science_keywords", "balanced_general"]:
    """
    Classify the active grading regime:
    - 'math_equivalence': Pure/Applied Mathematics & Further Mathematics (flexible algebraic, coordinate-point,
      equation, fraction/decimal, and inequality representation equivalence).
    - 'strict_science_keywords': Biology, Chemistry, Physics theory/definitions, and Computer Science theory
      (strict technical keyword enforcement; right everyday description without required keywords scores 0).
    - 'balanced_general': Humanities, Economics, English, or general coursework.
    """
    subj = str(subject or "").strip()
    blob = f"{subj}\n{text_blob or ''}"
    if _STRICT_SCIENCE_SUBJECT_RE.search(subj):
        return "strict_science_keywords"
    if _MATH_SUBJECT_RE.search(subj):
        return "math_equivalence"
    has_sci_terms = any(re.search(pat, blob, re.IGNORECASE) for _lbl, pats in _STRICT_SCIENCE_TECHNICAL_TERMS for pat in pats)
    if _STRICT_SCIENCE_SUBJECT_RE.search(blob) or has_sci_terms:
        # Guard against pure mechanics math papers ('momentum'/'force' inside WMA/WFM/9709)
        if re.search(r"(?i)\b(?:wma1\d|wfm0\d|wme0\d|wst0\d|9709|9231|9ma0|pure\s+mathematics|further\s+mathematics)\b", blob):
            return "math_equivalence"
        return "strict_science_keywords"
    if _MATH_SUBJECT_RE.search(blob) or re.search(
        r"(?i)(?:\\frac|\\int|\\sqrt|dy/dx|f\s*'\s*\(x\)|cosec|arctan|argand|find,\s*in\s*terms\s*of\s*[a-z]|y[\s\-]*coordinate\s*of)",
        blob,
    ):
        return "math_equivalence"
    return "balanced_general"


_SCIENCE_REAGENT_FAMILIES: tuple[tuple[str, str], ...] = (
    ("NaOH", r"\b(?:naoh|sodium\s+hydroxide)\b"),
    ("KOH", r"\b(?:koh|potassium\s+hydroxide)\b"),
    ("Br2", r"\b(?:br2|br₂|bromine)\b"),
)


def _revoke_science_precision_mismatch(
    pt: PointDecision,
    *,
    branches: list[str],
    req_raw: str,
    note_raw: str,
    student_evidence: str,
    q_num: str,
    warnings: list[str],
) -> bool:
    """
    Enforce exact Chemistry/Science distinctions that `owtte` still requires:
    A) Comparative acidity/basicity (`'stronger'` alone omits `'acid/acidity'`).
    B) Mandatory aqueous reagent condition (`(aq)` / `'aqueous'` on NaOH / KOH / Br2).
    C) Exact invariance vs hedging (`'almost the same'` / `'nearly the same'` cannot earn `'no change / the same'`).
    D) Boltzmann particle-count quantifier (`'more / greater proportion of molecules'` vs `'molecules have greater energy'`).
    """
    if re.search(r"(?i)\bidea\s+of\b", f"{req_raw} {note_raw}"):
        return False
    student_blob = f"{student_evidence or ''}\n{pt.verbatimQuote or ''}".lower()
    q_only_low = (pt.verbatimQuote or "").lower()

    def _fail(dep_note: str, warn_tag: str) -> bool:
        pt.awardedMarks = 0.0
        pt.status = "not_awarded"
        pt.dependencyNote = dep_note
        pt.rationale = f"{pt.rationale} [Revoked: {dep_note}]".strip()
        warnings.append(f"Q{q_num} [{pt.pointId}]: {warn_tag}")
        return True

    # A. Comparative acidity/basicity property: 'stronger' alone omits 'acid/acidic/acidity'
    if all(
        re.search(r"\bacid(?:ic|ity)?\b", b, re.I)
        and re.search(r"\b(?:strong(?:er)?|weak(?:er)?|strength)\b", b, re.I)
        for b in branches
    ):
        has_strength_cmp = bool(re.search(r"\b(?:strong(?:er)?|weak(?:er)?|strength)\b", student_blob))
        has_acid_term = bool(re.search(r"\b(?:acid(?:ic|ity)?|pka|ka|ph|proton|h\+)\b", student_blob))
        if has_strength_cmp and not has_acid_term:
            return _fail(
                "Comparative statement must explicitly reference acid/acidity rather than bare 'stronger/weaker'.",
                "revoked comparative strength mark missing explicit 'acid/acidity'.",
            )

    # B. Mandatory aqueous state symbol '(aq)' / 'aqueous' on NaOH / KOH / Br2 reagent marks
    if not re.search(r"(?i)\b(?:ignore|condone)\s+(?:missing\s+)?state\s+symbols?\b", f"{req_raw} {note_raw}"):
        for r_label, r_pat in _SCIENCE_REAGENT_FAMILIES:
            if all(re.search(r_pat, b, re.I) and re.search(r"\(\s*aq\s*\)|\baqueous\b", b, re.I) for b in branches):
                if re.search(r_pat, student_blob, re.I):
                    has_aq = bool(re.search(r"(?:\(\s*aq\s*\)|\baqueous\b|\bdilute\b|\bin\s+water\b)", student_blob))
                    has_non_aq = bool(re.search(r"\b(?:ethanolic|alcoholic)\b", student_blob))
                    if not has_aq or has_non_aq:
                        return _fail(
                            f"Reagent '{r_label}' requires explicit aqueous condition '(aq)' or 'aqueous'.",
                            "revoked reagent mark missing required '(aq)' / aqueous condition.",
                        )

    # C. Exact invariance vs hedging ('almost the same' / 'nearly equal' cannot earn 'no change / the same')
    if all(
        re.search(r"\b(?:no\s+change|not\s+affected|unaffected|remain(?:s)?\s+the\s+same|stay(?:s)?\s+the\s+same|unchanged|identical|\bthe\s+same\b)\b", b, re.I)
        and not re.search(r"\b(?:similar|almost|nearly|approximately)\b", b, re.I)
        for b in branches
    ):
        hedge_target = q_only_low if q_only_low.strip() else student_blob
        if re.search(r"\b(?:almost|nearly|roughly|approximately)\s+the\s+same\b|\bvery\s+similar\b|\bslightly\s+different\b", hedge_target):
            return _fail(
                "Exact invariance required ('no change / the same'); hedged wording ('almost the same') is insufficient.",
                "revoked invariance mark due to hedged 'almost the same' wording.",
            )

    # D. Boltzmann collision theory particle-proportion quantifier ('greater proportion / more molecules' >= EA)
    if (
        all(
            re.search(r"\b(?:more|(?:greater|higher|larger|increased)\s+(?:proportion|fraction|percentage|number|share)\s+(?:of\s+)?)(?:molecules|particles)\b", b, re.I)
            and re.search(r"(?:\bactivation\s+energy\b|\bea\b|e\s*[≥>=])", b, re.I)
            for b in branches
        )
        and re.search(r"\b(?:molecules|particles)\b", student_blob)
    ):
        has_quantifier = bool(
            re.search(
                r"\b(?:more|(?:greater|higher|larger|increased)\s+(?:proportion|fraction|percentage|number|share)(?:\s+of)?)\b(?:\s+[a-z]+){0,3}\s+(?:molecules|particles)\b",
                student_blob,
            )
        )
        if not has_quantifier:
            return _fail(
                "Requires explicit particle quantifier ('more / greater proportion of molecules' with E >= Ea).",
                "revoked kinetics mark missing 'greater proportion / more molecules'.",
            )
    return False


def _enforce_strict_science_keyword_gates(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    atomic_by_id: dict[str, AtomicMarkPoint],
    student_evidence: str,
    strictness: str,
    q_num: str,
    warnings: list[str],
) -> None:
    """
    Strict Science & CS Technical Keyword Gate:
    When grading Biology, Chemistry, Physics, or Computer Science verbal prose criteria, even a conceptually
    sensible everyday explanation MUST score 0 for a mark point if EVERY acceptable `OR` / `/` / `accept` branch
    of that point demands specific scientific/technical keywords (without an `'idea of'` / `'owtte'` waiver)
    and the student omitted those keywords.
    """
    if strictness == "generous_formative" or not ledger:
        return
    if item.commandWord in {"Calculate / Derive", "Diagram / Table"}:
        return

    for pt in ledger:
        if pt.awardedMarks <= 0 or pt.markType in {"M", "A", "LOR"}:
            continue
        req_raw = str(pt.requirement or "").strip()
        if not req_raw:
            continue
        # Skip pure numeric/equation/MCQ option points
        if re.fullmatch(r"(?:correct\s+option\s+)?[A-F]|[-+]?\d+(?:\.\d+)?(?:\s*[A-Za-z%/^\-0-9]+)?", req_raw, re.I):
            continue
        ref_pt = atomic_by_id.get(pt.pointId.upper())
        note_raw = str(ref_pt.examinerNote if ref_pt else "")

        # Strip negative 'reject / do not accept / ignore' clauses before scanning required keywords
        pos_req = re.split(
            r"(?i)(?:;\s*|\.\s+|\b)(?:reject|do\s+not\s+(?:accept|allow|credit)|ignore|not\s+accept)\b",
            req_raw,
            maxsplit=1,
        )[0].strip()
        inl_ors = extract_inline_or_equivalents(pos_req)
        acc_eqs = [str(x).strip() for x in ((ref_pt.acceptedEquivalents if ref_pt else None) or []) if str(x).strip()]
        branches = list(dict.fromkeys([*(inl_ors if inl_ors else [pos_req]), *acc_eqs]))
        if not branches:
            continue

        if _revoke_science_precision_mismatch(
            pt,
            branches=branches,
            req_raw=req_raw,
            note_raw=note_raw,
            student_evidence=student_evidence,
            q_num=q_num,
            warnings=warnings,
        ):
            continue

        # Skip generic technical-term scan when the mark point explicitly permits everyday paraphrase ('owtte', 'idea of')
        if re.search(r"(?i)\b(?:owtte|or\s+words\s+to\s+that\s+effect|idea\s+of)\b", f"{req_raw} {note_raw}"):
            continue

        branch_req_terms: list[list[tuple[str, tuple[str, ...]]]] = []
        has_unconstrained_branch = False
        for br in branches:
            if re.search(r"(?i)\b(?:owtte|idea\s+of)\b", br):
                has_unconstrained_branch = True
                break
            br_non_paren = re.sub(r"\((?![^)]*<u>)[^)]{1,120}\)", " ", br)
            req_for_br: list[tuple[str, tuple[str, ...]]] = []
            for canonical_lbl, pat_tuple in _STRICT_SCIENCE_TECHNICAL_TERMS:
                if any(re.search(p, br_non_paren, re.IGNORECASE) for p in pat_tuple):
                    req_for_br.append((canonical_lbl, pat_tuple))
            # Also honor explicitly underlined or must-use technical terms ('<u>...</u>', 'must use term ...')
            for m_u in re.finditer(r"(?i)(?:<u>([^<]{3,40})</u>|\bmust\s+(?:use|state|mention|include)\s+(?:the\s+(?:term|word)s?\s+)?['\"]([^'\"]{3,40})['\"])", br):
                u_term = (m_u.group(1) or m_u.group(2) or "").strip().lower()
                if u_term and all(lbl != u_term for lbl, _ in req_for_br):
                    req_for_br.append((u_term, (rf"\b{re.escape(u_term)}s?\b",)))
            if not req_for_br:
                has_unconstrained_branch = True
                break
            branch_req_terms.append(req_for_br)

        if has_unconstrained_branch or not branch_req_terms:
            continue

        student_blob = f"{student_evidence or ''}\n{pt.verbatimQuote or ''}".lower()
        student_words = [w for w in re.findall(r"[a-z0-9-]+", student_blob) if len(w) >= 4]

        def _term_present(
            canonical_lbl: str,
            pats: tuple[str, ...],
            student_blob: str = student_blob,
            student_words: list[str] = student_words,
        ) -> bool:
            if any(re.search(p, student_blob, re.IGNORECASE) for p in pats):
                return True
            # Allow slight 1-char spelling typo ONLY on single >=7-char non-antonym scientific words
            if " " not in canonical_lbl and "-" not in canonical_lbl and len(canonical_lbl) >= 7:
                antonyms = _CONTRASTING_ENTITY_ANTONYMS.get(canonical_lbl, set())
                for sw in student_words:
                    if sw in antonyms or abs(len(sw) - len(canonical_lbl)) > 2:
                        continue
                    if SequenceMatcher(None, canonical_lbl, sw).ratio() >= 0.85:
                        return True
            return False

        any_branch_satisfied = any(
            all(_term_present(lbl, pats) for lbl, pats in br_terms)
            for br_terms in branch_req_terms
        )
        if not any_branch_satisfied:
            missing_kw_str = ", ".join(f"'{lbl}'" for lbl, _ in branch_req_terms[0][:3])
            pt.awardedMarks = 0.0
            pt.status = "not_awarded"
            pt.dependencyNote = f"Missing required scientific/technical keyword(s): {missing_kw_str}."
            pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
            warnings.append(f"Q{q_num} [{pt.pointId}]: strict science keyword gate revoked mark (missing {missing_kw_str}).")


def _extract_balanced_latex_fractions(text: str) -> list[str]:
    """Extract top-level and nested \\frac{...}{...} commands preserving full balanced braces."""
    out: list[str] = []
    for cmd in ("dfrac", "tfrac", "cfrac", "frac"):
        token = f"\\{cmd}"
        search_pos = 0
        while True:
            idx = text.find(token, search_pos)
            if idx == -1:
                break
            pos = idx + len(token)
            ok = True
            for _ in range(2):
                while pos < len(text) and text[pos].isspace():
                    pos += 1
                if pos >= len(text) or text[pos] != "{":
                    ok = False
                    break
                depth = 0
                while pos < len(text):
                    if text[pos] == "{":
                        depth += 1
                    elif text[pos] == "}":
                        depth -= 1
                        if depth == 0:
                            pos += 1
                            break
                    pos += 1
                else:
                    ok = False
                    break
            if ok:
                while pos < len(text) and text[pos] not in " \t\r\n,;|)}]":
                    pos += 1
                out.append(text[idx:pos].strip())
                search_pos = pos
            else:
                search_pos = idx + len(token)
    return out


_REJECTED_STUDENT_ROOT_RE = re.compile(
    r"(?i)(?:[,;，；\s]|\bor\b|或)*(?:[-+]?\d+(?:\.\d+|/\d+)?)\s*[（(]\s*(?:舍去?|不合题意|rej(?:ect(?:ed)?)?|n/?a)\s*[)）]"
    r"|[（(]\s*(?:舍去?|不合题意|rej(?:ect(?:ed)?)?)[^)）]{0,28}[)）]"
    r"|(?:舍去?|不合题意|reject(?:ed)?)\s*[:：]?\s*[-+]?\d+(?:\.\d+|/\d+)?"
)


_BARE_SINGLE_VAR_LHS_RE = re.compile(
    r"^(?:[a-zA-Zθ]|\\theta)(?:_[0-9a-zA-Z]+|\{[0-9a-zA-Z]+\})?(?:\s*(?:\^\s*\{?[-−]?1\}?|⁻¹|'))?(?:\s*\([a-zA-Z0-9,\s]*\))?$"
)


def _split_top_level_clauses_outside_parens(s: str) -> list[str]:
    """Split a student math line on `=>`, `->`, `⇒`, `;`, `\n`, or top-level `,` (never splitting inside `(0, 7)`)."""
    out: list[str] = []
    for seg in re.split(r"(?:=>|->|⇒|;|\n)", s):
        seg = seg.strip()
        if not seg:
            continue
        depth = 0
        start = 0
        for idx, ch in enumerate(seg):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                piece = seg[start:idx].strip()
                if piece:
                    out.append(piece)
                start = idx + 1
        tail = seg[start:].strip()
        if tail:
            out.append(tail)
    return out


def _extract_subpart_scoped_evidence(evidence_text: str, q_num: str) -> str:
    """
    When `evidence_text` is a `[Shared Question M Working Zone]` containing explicit sibling sub-part
    headings (`a) ...`, `b) ...`, `c) ...`), scope candidate lines for SymPy auto-promotion to `q_num`'s
    own sub-part (plus any unlabeled header lines) so `5(A)` never borrows `9/k` from `c)`.
    """
    raw = clean_scanned_answer_for_display(evidence_text)
    if not raw:
        return ""
    m_sub = re.search(r"\(([a-h])\)", str(q_num or ""), re.IGNORECASE)
    if not m_sub:
        return raw
    target_alpha = m_sub.group(1).lower()
    sub_hdr_re = re.compile(r"^\s*(?:\(([a-h])\)|([a-h])\s*[):])\s*(.*)$", re.IGNORECASE)
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    labeled_alphas = {
        (m.group(1) or m.group(2) or "").lower()
        for ln in lines
        for m in [sub_hdr_re.match(ln)]
        if m
    }
    if not labeled_alphas or (target_alpha not in labeled_alphas and len(labeled_alphas) == 1 and next(iter(labeled_alphas)) != target_alpha):
        # If ONLY a sibling sub-part is explicitly labeled (e.g. 'c) ...'), exclude lines under that sibling label!
        kept_unlabeled: list[str] = []
        cur_a = ""
        for ln in lines:
            m = sub_hdr_re.match(ln)
            if m:
                cur_a = (m.group(1) or m.group(2) or "").lower()
                continue
            if not cur_a:
                kept_unlabeled.append(ln)
        return "\n".join(kept_unlabeled).strip() if kept_unlabeled else ""
    if target_alpha not in labeled_alphas:
        return raw
    kept: list[str] = []
    cur_a = ""
    for ln in lines:
        m = sub_hdr_re.match(ln)
        if m:
            cur_a = (m.group(1) or m.group(2) or "").lower()
            if cur_a == target_alpha:
                kept.append(ln)
            continue
        if cur_a == target_alpha or not cur_a:
            kept.append(ln)
    return "\n".join(kept).strip()


def _extract_student_quote_math_candidates(quote_raw: str) -> list[str]:
    """Extract clean math expressions (including labeled tuples `A(0, 7)`, inequalities `k > 18/5`, equations, and scalars)."""
    s = str(quote_raw or "").strip()
    if not s:
        return []
    s = _REJECTED_STUDENT_ROOT_RE.sub(" ", s).strip()
    # Strip leading sub-question label 'd)', '(a)', '6(d):', '∴'
    s_clean = re.sub(r"^\s*(?:∴\s*)?(?:[1-9][0-9]?\s*)?(?:\([a-hivx]+\)|[a-h]\))\s*[:.\-]?\s*", "", s, flags=re.IGNORECASE).strip()
    s_clean = re.sub(r"^\s*(?:∴|hence|so|therefore)\s*", "", s_clean, flags=re.IGNORECASE).strip()
    cands: list[str] = []

    # 1. Named or unnamed coordinate tuples ('A(0, 7)', 'A (0, 7)', 'B => (9/k, -2)', '(0, 7)')
    for pt_m in re.finditer(r"(?:\b[A-Z]\s*(?:[:=]|=>|->|⇒)?\s*)?\(\s*[^(),]{1,36}\s*,\s*[^()]{1,36}\)", s_clean):
        pt_str = pt_m.group(0).strip()
        if parse_math_expression(pt_str) is not None:
            cands.append(pt_str)

    # 2. Check multi-root assignments like 'θ_1 = 0.101, θ_2 = 1.47' or 'x_1 = 1/5, x_2 = -2'
    root_vals = re.findall(
        r"(?:[a-zA-Zθ]|\\theta)(?:_[1-9]|\{[1-9]\})?\s*=\s*([-+]?\d+(?:\.\d+|/\d+)?)",
        s_clean,
    )
    if len(root_vals) >= 2:
        cands.append("{" + ", ".join(root_vals) + "}")
        cands.append(", ".join(root_vals))

    s_trimmed = s_clean.rstrip(".")
    # Preserve implicit '= 0' equations (e.g. '3cosec^2 2θ - 13cosec 2θ - 10 = 0', '3x - 54y + 53 = 0') intact!
    if "=" in s_trimmed and s_trimmed.count("=") == 1 and re.match(r".+\=\s*0$", s_trimmed):
        if parse_math_expression(s_trimmed) is not None:
            cands.append(s_trimmed)
        return list(dict.fromkeys(cands))

    # 2b. Combine trailing multi-line / 'and'-separated standalone values or same-variable roots (e.g. '1\n2', 'x = √6\nx = -√6')
    raw_val_lines = [
        re.sub(r"^\s*(?:∴|hence|so|therefore)\s*", "", ln, flags=re.IGNORECASE).strip(" ;,.")
        for ln in re.split(r"(?i)(?:\n+|\s+and\s+)", s_clean)
        if ln.strip(" ;,.")
    ]
    trail_vals: list[str] = []
    trail_vars: set[str] = set()
    for rvl in reversed(raw_val_lines):
        if any(op in rvl for op in ("<", ">", "≤", "≥", "=>", "->")):
            break
        if "=" in rvl:
            m_rv = re.match(r"^([a-zA-Zθ]|\\theta)(?:_[0-9a-zA-Z]+|\{[0-9a-zA-Z]+\})?\s*=\s*([^=]+)$", rvl)
            if not m_rv or m_rv.group(2).strip() == "0":
                break
            v_nm = m_rv.group(1).lstrip("\\").lower()
            if trail_vars and v_nm not in trail_vars:
                break
            rhs_v = m_rv.group(2).strip()
            if parse_math_expression(rhs_v) is None:
                break
            trail_vars.add(v_nm)
            trail_vals.append(rhs_v)
        elif not _BARE_SINGLE_VAR_LHS_RE.match(rvl) and isinstance(parse_math_expression(rvl), sp.Expr):
            trail_vals.append(rvl)
        else:
            break
    if 2 <= len(trail_vals) <= 6:
        ord_vals = list(reversed(trail_vals))
        cands.append("{" + ", ".join(ord_vals) + "}")

    # 3. Extract clause-by-clause expressions across `=>`, `->`, `;`, newlines, and top-level commas
    clauses = _split_top_level_clauses_outside_parens(s_clean)
    for cl in reversed(clauses):
        cl_trim = re.sub(r"^\s*(?:∴|hence|so|therefore)\s*", "", cl, flags=re.IGNORECASE).strip().rstrip(".")
        if not cl_trim:
            continue
        if any(op in cl_trim for op in ("<", ">", "≤", "≥")) and "=>" not in cl_trim and "->" not in cl_trim:
            ineq_cand = cl_trim
            if parse_math_expression(ineq_cand) is None:
                ineq_cand = re.sub(r"^[A-Za-z][A-Za-z0-9\s\^⁻\-']{1,24}:\s*", "", cl_trim).strip()
            if ineq_cand and parse_math_expression(ineq_cand) is not None:
                cands.append(ineq_cand)
                continue
        if "=" in cl_trim and not any(op in cl_trim for op in ("<=", ">=", "!=")):
            parts = [p.strip().rstrip(".") for p in cl_trim.split("=") if p.strip()]
            if len(parts) == 2:
                lhs_c, rhs_c = parts[0], parts[1]
                lhs_is_multi = not _BARE_SINGLE_VAR_LHS_RE.match(lhs_c)
                rhs_has_var = bool(re.search(r"[a-zA-Zθ]", re.sub(r"\\?(?:sin|cos|tan|csc|csc|sec|cot|arcsin|arccos|arctan|ln|log|sqrt|pi)\b", "", rhs_c, flags=re.I)))
                if (lhs_is_multi or rhs_has_var) and parse_math_expression(cl_trim) is not None:
                    cands.append(cl_trim)
            for idx_p, p in enumerate(reversed(parts)):
                is_first_lhs = (idx_p == len(parts) - 1 and len(parts) >= 2)
                if is_first_lhs and _BARE_SINGLE_VAR_LHS_RE.match(p):
                    continue
                if p == "0" and len(parts) >= 2 and any(ch.isalpha() for ch in parts[0]):
                    continue
                if parse_math_expression(p) is not None:
                    cands.append(p)
        elif parse_math_expression(cl_trim) is not None and not _BARE_SINGLE_VAR_LHS_RE.match(cl_trim):
            cands.append(cl_trim)

    if parse_math_expression(s_trimmed) is not None and not _BARE_SINGLE_VAR_LHS_RE.match(s_trimmed):
        cands.append(s_trimmed)
    return list(dict.fromkeys(cands))


def _extract_target_math_candidates(
    requirement: str,
    accepted_equivalents: Optional[list[str]] = None,
    *,
    include_promotion_targets: bool = False,
) -> list[str]:
    """Extract clean symbolic math target candidates (tuples, matrices, sets, ± surds, nested fractions; plus atomic constants/inequalities for upward equivalence promotion)."""
    cands: list[str] = []
    req = str(requirement or "").strip()
    if not req:
        return cands

    # Strip negative/distractor guidance tails ("Note: tan 58/4 = -2.634", "Ignore (6, 3/2)", "Reject ...", "but not ...")
    req_clean = re.split(
        r"(?i)(?:;\s*|\b)(?:note\s*:|followed\s+by\b|but\s+not\b|reject\b|do\s+not\s+accept\b|no\s+marks?\s+if\b|ignore\b|withhold\b)",
        req,
        maxsplit=1,
    )[0]
    # Unwrap Edexcel '{= 1.5019... or 86.05...}' brace annotations so they are not mistaken for set literals
    req_clean = re.sub(r"\{\s*=\s*([^{}]+)\}", r" \1 ", req_clean)
    # Remove meta tokens ('2sf', '3dp', '(2)', 'M1', 'A1', 'B1', '(ms-1)', '(seconds)') so unit/meta digits never pollute targets
    req_clean = re.sub(r"(?i)\(\s*(?:m\s*s\s*[-−^]?\s*1|seconds?|secs?|mins?|hrs?|rad(?:ians?)?)\s*\)", " ", req_clean)
    req_clean = re.sub(r"(?i)\b\d+\s*(?:s\.?f\.?|d\.?p\.?|marks?|sig\s*figs?)\b", " ", req_clean)
    req_clean = re.sub(r"(?i)\b[d]{0,2}[MAB][0-9](?:ft|\*|cao|cso)?\b", " ", req_clean)

    if include_promotion_targets:
        # 00. Direct role-stripped atomic math target ('7', '9/k', '\frac{9}{k}', '(k =) 3.6', 'k > 3.6', 'y = 7')
        core_target = re.sub(
            r"^(?:\[[A-Za-z0-9*_]+\]\s*|(?:Method(?:/working)?|Accuracy(?:\s+target\s*\d+)?|Accurate\s+result)\s+for:\s*)",
            "",
            req_clean.strip(),
            flags=re.IGNORECASE,
        ).strip(" ;:.")
        core_target = re.sub(r"(?i)\s+(?:or\s+e\.?g\.?|condone|accept|allow)\b.*$", "", core_target).strip(" ;:.")
        core_target = strip_math_prose_wrapper(re.sub(r"[\(\[\{]+\s*$", "", core_target).strip(" ;:."))
        if core_target and not re.search(r"(?i)\b(?:attempt|substitut|eliminat|differenti|integrat|correct|valid|method|working|form)\b", core_target):
            if parse_math_expression(core_target) is not None and not _BARE_SINGLE_VAR_LHS_RE.match(core_target):
                cands.append(core_target)

        # 0a. Relational inequalities ('k > 3.6', '7/k < x < 11/k')
        for ineq_m in re.finditer(
            r"([0-9a-zA-Zθ\\()+\-−*/.\s]{1,36}(?:<=|>=|≤|≥|<|>)[0-9a-zA-Zθ\\()+\-−*/.\s]{1,36}(?:(?:<=|>=|≤|≥|<|>)[0-9a-zA-Zθ\\()+\-−*/.\s]{1,36})?)",
            core_target or req_clean,
        ):
            iq_s = strip_math_prose_wrapper(ineq_m.group(1).strip(" ;,:"))
            if parse_math_expression(iq_s) is not None:
                cands.append(iq_s)

    consumed_spans: list[tuple[int, int]] = []

    # 0. Implicit '= 0' or multi-variable algebraic equations (e.g. '3x - 54y + 53 = 0', 'ty - t^3 x = 3 - 3t^4', 'v = -1/sqrt(3) u')
    for eq0_m in re.finditer(r"([0-9a-zA-Zθ\\()+\-−*/^\s]{4,64}=\s*0)(?![.\d])", req_clean):
        eq0_s = eq0_m.group(1).strip(" ;,:")
        if any(ch.isalpha() for ch in eq0_s) and parse_math_expression(eq0_s) is not None:
            cands.append(eq0_s)
            consumed_spans.append((eq0_m.start(), eq0_m.end()))
    for eq_gen_m in re.finditer(
        r"((?:[0-9a-zA-Zθ\\()+\-−*/^\s]{2,42})\s*=\s*(?:[0-9a-zA-Zθ\\()+\-−*/^\s]{2,42}))(?=$|[.;,\n]|(?:\s+(?:for|where|or|with)\b))",
        req_clean,
    ):
        eq_gen_s = eq_gen_m.group(1).strip(" ;,:")
        distinct_vars = set(re.findall(r"[xyztuvk]", eq_gen_s.lower()))
        if len(distinct_vars) >= 2 and parse_math_expression(eq_gen_s) is not None and eq_gen_s not in cands:
            cands.append(eq_gen_s)
            consumed_spans.append((eq_gen_m.start(), eq_gen_m.end()))

    # 1. Matrices in LaTeX
    for mm_m in re.finditer(r"\\begin\{(?:p|b|v|small)?matrix\}.*?\\end\{(?:p|b|v|small)?matrix\}", req_clean, flags=re.DOTALL):
        cands.append(mm_m.group(0).strip())
        consumed_spans.append((mm_m.start(), mm_m.end()))
    # 2. Sets {7, 9} and conjunctive multi-value targets ('both 1 and 2', '1 and 2', 'x = 1 and x = 2')
    for sm_m in re.finditer(r"\{[^{}=]{1,40},[^{}=]{1,40}\}", req_clean):
        cands.append(sm_m.group(0).strip())
        consumed_spans.append((sm_m.start(), sm_m.end()))
    if re.search(r"(?i)\band\b", req_clean):
        conj_core = re.sub(r"^(?:\[[A-Za-z0-9*_]+\]\s*|(?:Method(?:/working)?|Accuracy(?:\s+target\s*\d+)?|Accurate\s+result)\s+for:\s*)", "", req_clean.strip(), flags=re.I).strip(" ;:.")
        p_conj = parse_math_expression(conj_core)
        if isinstance(p_conj, sp.FiniteSet) and len(p_conj) >= 2:
            cands.append(conj_core)
    # 3. Coordinate tuples (-8/3, -24)
    for tm_m in re.finditer(r"\([^()]{1,40},[^()]{1,40}\)", req_clean):
        tm = tm_m.group(0)
        if any(ch.isdigit() for ch in tm) and not re.search(r"(?i)\bawrt\b", tm):
            cands.append(tm.strip())
            consumed_spans.append((tm_m.start(), tm_m.end()))
    # 3b. Plus-minus quadratic roots e.g. '(1 ± √33)/8' or '1 ± 33 / 8'
    for pm_m in re.finditer(
        r"\(?\s*[-+]?\d+\s*(?:±|\\pm)\s*(?:\\sqrt\{[^}]+\}|√\s*\d+|\d+\s*√\s*\d+)\s*\)?\s*(?:/\s*\d+)?",
        req_clean,
    ):
        pm_s = pm_m.group(0).strip()
        if parse_math_expression(pm_s) is not None:
            cands.append(pm_s)
            consumed_spans.append((pm_m.start(), pm_m.end()))
    # 4. Inverse-trig / trig / log / surd function calls (including compound-fraction arguments)
    for fm_m in re.finditer(
        r"(?:\\?(?:arctan|arcsin|arccos|ln|log|sqrt)|\\?(?:tan|sin|cos)\s*(?:\^\s*\{?-1\}?|⁻¹))\s*\([^()]*(?:\([^()]*(?:\([^()]*\)[^()]*)*\)[^()]*)*\)",
        req_clean,
        flags=re.IGNORECASE,
    ):
        fm = fm_m.group(0)
        if any(ch.isdigit() for ch in fm):
            cands.append(fm.strip())
            consumed_spans.append((fm_m.start(), fm_m.end()))
    # 5. Balanced-brace fractions (including nested \frac{\frac{58}{13}}{\frac{4}{13}})
    for bfrac in _extract_balanced_latex_fractions(req_clean):
        cands.append(bfrac)
        b_idx = req_clean.find(bfrac)
        if b_idx >= 0:
            consumed_spans.append((b_idx, b_idx + len(bfrac)))

    # 5b. Explicit 'awrt <number>' targets (preserving 'awrt ' so SymPy rounding verifier uses target ULP!)
    for aw_m in re.finditer(r"(?i)\bawrt\s+[-+]?\d+(?:\.\d+)?", req_clean):
        cands.append(aw_m.group(0).strip())
        consumed_spans.append((aw_m.start(), aw_m.end()))

    # Mask out composite structures AND algebraic exponents/subscripts ('f^{-1}', '(3x-2)^5', '(4x+9)^{1/2}', 'e^{t-10}')
    # so exponent/coefficient fragments inside algebraic formulas are NEVER emitted as standalone scalar targets!
    scalar_scan = list(req_clean)
    for exp_m in re.finditer(
        r"(?:\^\s*(?:\{[^{}]+\}|[-+]?\d+(?:/\d+)?)|\bf\s*[-−]1\s*\(|\be\s*\(?\s*[a-zA-Z]\s*[-+−]\s*\d+\s*\)?|\b\d+\s*(?:cosec|csc|sin|cos|tan|sec|cot|[a-zA-Z]\s*(?:\^|\()))",
        req_clean,
        flags=re.IGNORECASE,
    ):
        consumed_spans.append((exp_m.start(), exp_m.end()))
    for s0, s1 in consumed_spans:
        for k_i in range(max(0, s0), min(len(scalar_scan), s1)):
            scalar_scan[k_i] = " "
    req_scalars_only = "".join(scalar_scan)

    # 6. Full numbers, decimals ('1.502', '1.5019...'), fractions ('-8/3'), and pi multiples ('2\pi/3')
    has_algebraic_vars = bool(re.search(r"\b(?:[xyztk]|theta)\b|\([0-9]*[xyztk]", req_clean))
    if not has_algebraic_vars:
        for em in re.findall(
            r"(?<![.\w\\])[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?(?:\s*(?:\.\.\.|…))?(?:\s*(?:\\?pi|π))?(?:\s*/\s*\d+(?:\.\d+)?)?(?![.\w])",
            req_scalars_only,
        ):
            tok = em.strip()
            if tok and (len(tok) >= (1 if include_promotion_targets else 2) or "." in tok or "/" in tok):
                cands.append(tok)
    for acc in accepted_equivalents or []:
        if acc and len(str(acc).strip()) <= 120:
            if parse_math_expression(str(acc).strip()) is not None:
                cands.append(str(acc).strip())
    return list(dict.fromkeys(cands))[:8]


_DESCRIBE_ACTION_OR_MECHANISM_RE = re.compile(
    r"(?i)\b(?:check(?:s|ing)?|verif(?:y|ies|ying)|validat(?:e|es|ing)|ensur(?:e|es|ing)|test(?:s|ing)?|"
    r"stop(?:s|ping)?|paus(?:e|es|ing)|halt(?:s|ing)?|execute(?:s|d)?|run(?:s|ning)?|inspect(?:s|ing)?|"
    r"step(?:s|ping)?|compar(?:e|es|ing)|store(?:s|d)?|hold(?:s|ing)?|transmit(?:s|ting)?|send(?:s|ing)?|"
    r"receiv(?:e|es|ing)|calculat(?:e|es|ing)|detect(?:s|ing)?|prevent(?:s|ing)?|allow(?:s|ing)?|"
    r"convert(?:s|ing)?|translat(?:e|es|ing)|load(?:s|ed|ing)?|link(?:s|ed|ing)?|contain(?:s|ing)?|"
    r"whether|when|before|after|between|within|into|each|every|line\s+by\s+line)\b|[=<>+\-*/]"
)


def _enforce_command_word_and_pairing_gates(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    student_evidence: str,
    question_stem: str,
    precision: PrecisionOptions,
    q_num: str,
    warnings: list[str],
) -> str:
    """
    Enforce deterministic command-word and `scoringMeta` gates:
    1) `Describe` gate (`Q2(c)(i)`, `Q7(c)`): require BOTH named entity/concept AND concrete mechanism/context,
       revoking bare 1–3 word noun labels (`'Existence check'`) or vague stem echoes (`'at a point'`) on description criteria.
    2) `paired_benefit_expansion` gate (`Q7(a)(ii)`): enforce `max_pairs` cap and require a credited benefit for paired expansion.
    """
    if not ledger or precision.strictness == "generous_formative":
        return ""
    notes: list[str] = []
    meta = dict(item.scoringMeta or {})
    stem_toks = set(tokenize(question_stem or ""))

    if precision.enforceCommandWords and precision.strictness == "strict_exam_board" and item.commandWord == "Describe / Outline":
        full_ev_words = re.findall(r"[A-Za-z0-9']+", student_evidence or "")
        full_non_stem_toks = [t for t in tokenize(student_evidence or "") if t not in stem_toks]
        has_mechanism_in_answer = bool(_DESCRIBE_ACTION_OR_MECHANISM_RE.search(student_evidence or "")) and len(full_ev_words) >= 4

        for pt in ledger:
            if pt.awardedMarks <= 0 or pt.markType in {"M", "A", "LOR"}:
                continue
            req_low = (pt.requirement or "").lower()
            # Pure name/identification mark inside a 2-mark 'name + description' rubric can credit the named check,
            # whereas description/mechanism criteria (or 1-mark Describe items) MUST describe how/what it does!
            is_pure_name_pt = (
                len(ledger) >= 2
                and bool(re.search(r"\b(?:name|identify|type\s+of|validation\s+check)\b", req_low))
                and not bool(_DESCRIBE_ACTION_OR_MECHANISM_RE.search(req_low))
            )
            if is_pure_name_pt:
                continue

            q_str = (pt.verbatimQuote or student_evidence or "").strip()
            q_words = re.findall(r"[A-Za-z0-9']+", q_str)
            q_non_stem = [t for t in tokenize(q_str) if t not in stem_toks]
            quote_has_mech = len(q_words) >= 4 and bool(_DESCRIBE_ACTION_OR_MECHANISM_RE.search(q_str))

            is_bare_label = len(q_words) <= 3 and not has_mechanism_in_answer
            is_vague_echo = len(q_non_stem) <= 1 and len(full_non_stem_toks) <= 1 and not quote_has_mech
            if is_bare_label or is_vague_echo:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = "Command-word 'Describe' requires both entity and mechanism/context (bare label or vague echo insufficient)."
                pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                warnings.append(f"Q{q_num} [{pt.pointId}]: revoked 'Describe' mark for bare label / vague echo.")
                if "Describe gate: revoked bare label/vague echo" not in notes:
                    notes.append("Describe gate: revoked bare label/vague echo")

    if meta.get("mode") == "paired_benefit_expansion":
        max_pairs = int(meta.get("max_pairs") or max(1, int(item.maxQuestionMarks // 2)))
        pair_groups: dict[str, dict[str, PointDecision]] = {}
        for pt in ledger:
            m_pair = re.match(r"^(PAIR_?\d+)_(BENEFIT|EXPANSION)$", (pt.pointId or "").upper())
            if m_pair:
                pair_groups.setdefault(m_pair.group(1), {})[m_pair.group(2)] = pt
        if pair_groups:
            credited_pairs = 0
            for p_key, roles in pair_groups.items():
                ben_pt = roles.get("BENEFIT")
                exp_pt = roles.get("EXPANSION")
                if ben_pt and ben_pt.awardedMarks > 0:
                    credited_pairs += 1
                    if credited_pairs > max_pairs:
                        ben_pt.awardedMarks = 0.0
                        ben_pt.status = "not_awarded"
                        ben_pt.dependencyNote = f"Exceeded max_pairs={max_pairs}."
                        if exp_pt and exp_pt.awardedMarks > 0:
                            exp_pt.awardedMarks = 0.0
                            exp_pt.status = "not_awarded"
                            exp_pt.dependencyNote = f"Exceeded max_pairs={max_pairs}."
                elif exp_pt and exp_pt.awardedMarks > 0:
                    exp_pt.awardedMarks = 0.0
                    exp_pt.status = "not_awarded"
                    exp_pt.dependencyNote = "Paired expansion cannot be awarded without its corresponding benefit."
                    exp_pt.rationale = f"{exp_pt.rationale} [Revoked: {exp_pt.dependencyNote}]".strip()
                    warnings.append(f"Q{q_num} [{exp_pt.pointId}]: revoked unpaired expansion mark in {p_key}.")
                    notes.append("Paired benefit-expansion gate enforced")

    return "; ".join(dict.fromkeys(notes))


_REQ_EXP_COEFF_RE = re.compile(
    r"(?<!\w)([1-9]\d*\s*/\s*[1-9]\d*|\\frac\s*\{\s*[1-9]\d*\s*\}\s*\{\s*[1-9]\d*\s*\})"
    r"\s*(?:\\cdot\s*|\*\s*)?(?:\\mathrm\{e\}|\\text\{e\}|e)\s*\^\s*[\{\(]?\s*([-+]?\d*(?:\s*/\s*\d+)?\s*[a-zA-Z])",
    re.IGNORECASE,
)


_DEFINITE_BRACKET_RE = re.compile(
    r"(?:\\right\s*)?[\]|]\s*(?:_\s*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|[0-9\\pi/\-]+)\s*\^\s*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|[0-9\\pi/a-zA-Z+\-]+)|\^\s*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|[0-9\\pi/a-zA-Z+\-]+)\s*_\s*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|[0-9\\pi/\-]+))"
)


_EXPLICIT_SUBSTITUTED_EVAL_RE = re.compile(
    r"(?i)(?:\b(?:sin|cos|tan|sec|csc|cot|ln|log)\s*(?:\\left)?\(?\s*\|?\s*(?:\\frac\{\d*\\?pi\}|\d*\s*(?:\\?pi|π)\s*/\s*\d+|0\b|1\b|1/2|0\.5|\|\s*75|\|\s*12))"
    r"|(?:\-\s*(?:\\left)?[\(\[].*(?:0|\\ln\s*1))"
    r"|(?:\([^()]{3,60}\)\s*[−\-]\s*\([^()]{1,60}\))"
)


_ENDPOINT_EVAL_TARGET_RE = re.compile(
    r"(?i)(?<![A-Za-z'])\b([fghp])\s*\(\s*([-+]?\d+(?:\.\d+|/\d+)?)\s*\)\s*=\s*([^,;\n=<>\u2248]+?)(?=(?:\s*[,;\n]|$|\s+\b(?:and|so|with|or)\b|\s*\((?:awrt|3\s*s\.?f|[12]\s*d\.?p)|[<>≈]))"
)


def _eval_real_math_scalar(raw_expr: str) -> Optional[float]:
    parsed = parse_math_expression(str(raw_expr or "").strip())
    if parsed is None or getattr(parsed, "free_symbols", None):
        return None
    try:
        c_val = complex(sp.N(parsed, 15))
        if abs(c_val.imag) <= 1e-7 and math.isfinite(c_val.real):
            return float(c_val.real)
    except Exception:
        return None
    return None


def _enforce_symbolic_math_accuracy_guards(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    student_evidence: str,
    question_stem: str,
    precision: PrecisionOptions,
    q_num: str,
    warnings: list[str],
    has_mm_page: bool = False,
    vlm_student_tx: str = "",
) -> None:
    """
    Deterministic STEM / Further Mathematics Chief-Examiner post-checks:
    1) Final-Solution Exponential Factor & Coefficient Guard (`Q6(a)`, `Q6(b)`): revokes when an A-mark omits `e^(kx)`
       on `y = CF + PI` or miscopies the rational coefficient `<p'/q'> e^(kx)` (e.g. `2/29` instead of `2/39`).
    2) `'Show all stages of your working'` Unshown Limit Substitution Guard (`Q5(b)`): when the paper/scheme
       explicitly demands showing all stages + evidence of limit substitution on definite integration, withhold
       1 mark on pure-text OR authoritative non-truncated VLM scripts if limit substitution is skipped.
    3) Sign-Change Endpoint Evaluation Guard (`Q7(a)`): revokes an A/B endpoint-accuracy mark when every stated
       evaluation of `f(c)` mismatches the scheme numerical value outside tolerance (e.g. `f(2) = 2*sqrt(2)` vs `2*sqrt(2) - 1`).
    """
    if not ledger or precision.strictness == "generous_formative":
        return

    tx_is_authoritative = bool(
        vlm_student_tx
        and len(vlm_student_tx.strip()) >= 12
        and "..." not in vlm_student_tx
        and "…" not in vlm_student_tx
    )
    ev_lines = [ln.strip() for ln in (student_evidence or "").splitlines() if ln.strip()]
    tx_lines = [ln.strip() for ln in (vlm_student_tx or "").splitlines() if ln.strip()]
    sol_lines = [
        ln
        for ln in [*tx_lines, *ev_lines]
        if re.search(r"(?i)(?:\by\s*=|\bcf\s*\+\s*pi\b|\bf\s*\(\s*x\s*\)\s*=)", ln)
    ]

    # 1. Missing exponential factor OR miscopied coefficient on final y = CF + PI solution line (e.g. '+ 2/39' or '+ 2/29 e^(5x)')
    for pt in ledger:
        if pt.awardedMarks <= 0 or pt.markType not in {"A", "B"}:
            continue
        is_ft_pt = "ft" in (pt.markCode or "").lower()
        req_m = _REQ_EXP_COEFF_RE.search(pt.requirement or "")
        if not req_m:
            continue
        raw_frac_norm = _normalize_math_compact(req_m.group(1))
        exp_var_norm = _normalize_math_compact(req_m.group(2))
        expected_attached = f"{raw_frac_norm}e^{exp_var_norm}"
        probe_pool = [pt.verbatimQuote] if pt.verbatimQuote and ("=" in pt.verbatimQuote or "+" in pt.verbatimQuote) else []
        if not has_mm_page or tx_is_authoritative:
            probe_pool.extend(sol_lines)
        if not probe_pool:
            continue
        omitted_on_sol_line = False
        wrong_coeff_seen: Optional[str] = None
        attached_found = False
        exp_tail_pat = re.compile(rf"([1-9]\d*/[1-9]\d*)e\^?[\{{\(]?{re.escape(exp_var_norm)}[\}}\)]?", re.I)
        for pln in probe_pool:
            comp_p = _normalize_math_compact(pln)
            if expected_attached in comp_p:
                attached_found = True
                break
            if re.search(rf"[+=\-]{re.escape(raw_frac_norm)}(?:$|[+\-;])", comp_p):
                omitted_on_sol_line = True
            if not is_ft_pt:
                for cm in exp_tail_pat.finditer(comp_p):
                    if cm.group(1) != raw_frac_norm and re.search(r"(?:^|\by=|pi=)", comp_p, re.I):
                        wrong_coeff_seen = cm.group(1)
        if not attached_found and (omitted_on_sol_line or (wrong_coeff_seen and not is_ft_pt)):
            pt.awardedMarks = 0.0
            pt.status = "not_awarded"
            pt.dependencyNote = (
                f"Final solution wrote bare '{raw_frac_norm}' and omitted required factor 'e^({exp_var_norm})'."
                if omitted_on_sol_line
                else f"Final solution miscopied coefficient as '{wrong_coeff_seen} e^({exp_var_norm})' instead of '{raw_frac_norm} e^({exp_var_norm})'."
            )
            pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
            warnings.append(
                f"Q{q_num} [{pt.pointId}]: revoked A-mark for omitted exponential factor e^({exp_var_norm})."
                if omitted_on_sol_line
                else f"Q{q_num} [{pt.pointId}]: revoked A-mark for miscopied final coefficient {wrong_coeff_seen} vs {raw_frac_norm}."
            )

    # 2. 'Show all stages of your working' unshown definite-integral limit substitution guard
    combined_rules_low = f"{question_stem}\n{item.criteria}".lower()
    demands_all_stages = "show all stages" in combined_rules_low and (
        "evidence of substitution" in combined_rules_low
        or "must see" in combined_rules_low
        or "substitut" in combined_rules_low
    )
    ev_for_stages = (
        vlm_student_tx
        if (has_mm_page and tx_is_authoritative)
        else (student_evidence if not has_mm_page else "")
    )
    if demands_all_stages and ev_for_stages and sum(pt.awardedMarks for pt in ledger) >= item.maxQuestionMarks - 1e-6:
        br_m = _DEFINITE_BRACKET_RE.search(ev_for_stages)
        if br_m:
            tail_after_bracket = ev_for_stages[br_m.end() :]
            if tail_after_bracket.strip() and not _EXPLICIT_SUBSTITUTED_EVAL_RE.search(tail_after_bracket):
                target_pt = next(
                    (p for p in reversed(ledger) if p.awardedMarks > 0 and p.maxMarks <= 1.0),
                    None,
                )
                if target_pt is not None:
                    target_pt.awardedMarks = 0.0
                    target_pt.status = "not_awarded"
                    target_pt.dependencyNote = (
                        "Question requires showing all stages of working; explicit limit substitution was skipped between [...]_a^b and the final answer."
                    )
                    target_pt.rationale = f"{target_pt.rationale} [Revoked: {target_pt.dependencyNote}]".strip()
                    warnings.append(
                        f"Q{q_num} [{target_pt.pointId}]: withheld 1 mark for skipped limit-substitution step under 'show all stages of working'."
                    )

    # 3. Sign-change endpoint evaluation accuracy guard (e.g. f(2) = 2*sqrt(2) instead of 2*sqrt(2) - 1)
    if re.search(r"(?i)\b(?:change\s+of\s+sign|sign\s+change|root\b.*\b(?:interval|between)|lies\s+(?:between|in))\b", f"{question_stem}\n{item.criteria}"):
        ev_search_blob = "\n".join(p for p in (vlm_student_tx, student_evidence) if p)
        for pt in ledger:
            if pt.awardedMarks <= 0 or pt.markType not in {"A", "B"} or "ft" in (pt.markCode or "").lower():
                continue
            target_evals = _ENDPOINT_EVAL_TARGET_RE.findall(pt.requirement or "")
            if not target_evals:
                continue
            pt_ev_blob = f"{pt.verbatimQuote or ''}\n{ev_search_blob}".strip()
            mismatch_msg: Optional[str] = None
            for fn_n, arg_s, tgt_rhs in target_evals:
                t_val = _eval_real_math_scalar(tgt_rhs)
                if t_val is None:
                    continue
                stu_vals: list[tuple[str, float]] = []
                pat_stu = re.compile(rf"(?i)(?<![A-Za-z'])\b{re.escape(fn_n)}\s*\(\s*{re.escape(arg_s)}\s*\)\s*=\s*([^\n;]+)")
                for sm in pat_stu.finditer(pt_ev_blob):
                    rhs_chain = re.split(r"(?:[<>≤≥]|=>|->|\b(?:and|while|as|so|where)\b|,(?!\d{3}))", sm.group(1), maxsplit=1, flags=re.I)[0]
                    eq_segs = [seg.strip() for seg in rhs_chain.split("=") if seg.strip()]
                    if eq_segs:
                        s_val = _eval_real_math_scalar(eq_segs[-1])
                        if s_val is not None:
                            stu_vals.append((eq_segs[-1], s_val))
                if stu_vals and not any(abs(sv - t_val) <= max(0.06, 0.05 * max(1.0, abs(t_val))) for _raw, sv in stu_vals):
                    mismatch_msg = f"{fn_n}({arg_s}) evaluated to '{stu_vals[-1][0]}' ({stu_vals[-1][1]:.3g}) instead of '{tgt_rhs.strip()}' ({t_val:.3g})."
                    break
            if mismatch_msg:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = mismatch_msg
                pt.rationale = f"{pt.rationale} [Revoked: {mismatch_msg}]".strip()
                warnings.append(f"Q{q_num} [{pt.pointId}]: revoked endpoint accuracy mark ({mismatch_msg}).")

    atomic_by_id = {ap.pointId.upper(): ap for ap in (item.atomicPoints or [])}
    ledger_quotes_tx = "\n".join(
        p.verbatimQuote.strip()
        for p in ledger
        if p.awardedMarks > 0
        and p.verbatimQuote
        and "..." not in p.verbatimQuote
        and "…" not in p.verbatimQuote
    )
    stage_ev_raw = ev_for_stages or (
        ledger_quotes_tx if (has_mm_page and len(ledger) >= 2 and len(ledger_quotes_tx) >= 10) else ""
    )
    scoped_stage_ev = (
        (_extract_subpart_scoped_evidence(stage_ev_raw, q_num) or stage_ev_raw).strip()
        if stage_ev_raw
        else ""
    )

    # 4. Reciprocal-Trig Calculator-Jump Guard under 'Show all stages of your working'
    #    (e.g. solving 3sec^2θ + 7secθ - 6 = 0 -> secθ = 2/3, -3 directly to θ = 109.5°, 250.5° without writing cosθ = -1/3)
    recip_to_prim = {"sec": "cos", "cosec": "sin", "csc": "sin", "cot": "tan"}
    if scoped_stage_ev:
        trig_blob = f"{scoped_stage_ev}\n{ledger_quotes_tx}"
        for idx_pt, pt in enumerate(ledger):
            if pt.awardedMarks <= 0:
                continue
            mc_up = str(pt.markCode or "").upper()
            if pt.markType != "M" and not mc_up.startswith(("M", "DM", "DDM")):
                continue
            ref_pt = atomic_by_id.get(pt.pointId.upper()) or (
                item.atomicPoints[idx_pt] if idx_pt < len(item.atomicPoints) else None
            )
            stage_rules_blob = f"{question_stem}\n{item.criteria}\n{ref_pt.examinerNote if ref_pt else ''}"
            if not (
                _SHOW_ALL_WORKING_RE.search(stage_rules_blob)
                or re.search(
                    r"(?i)solutions\s+(?:based|relying)(?:\s+entirely)?\s+on\s+calculator\s+technology\s+are\s+not\s+acceptable",
                    stage_rules_blob,
                )
            ):
                continue
            rm = re.search(
                r"(?i)(?<![A-Za-z])(sec|cosec|csc|cot)(?![A-Za-z])[^;\n]*(?:=>|->|→)[^;\n]*(?<![A-Za-z])(cos|sin|tan)(?![A-Za-z])",
                pt.requirement or "",
            )
            if not rm:
                continue
            recip_fn = rm.group(1).lower()
            prim_fn = rm.group(2).lower()
            if recip_to_prim.get(recip_fn) != prim_fn:
                continue
            has_recip = bool(re.search(rf"(?i)(?<![A-Za-z]){recip_fn}(?![A-Za-z])", trig_blob))
            has_numeric_angle = bool(re.search(r"(?:\d+\.\d+|\b\d{2,3}\s*(?:°|deg))", trig_blob, flags=re.IGNORECASE))
            has_prim = bool(
                re.search(rf"(?i)(?<![A-Za-z])(?:arc)?{prim_fn}(?![A-Za-z])", trig_blob)
                or re.search(rf"(?i)(?:1\s*/\s*|\\frac\{{\s*1\s*\}}\{{\s*){prim_fn}(?![A-Za-z])", trig_blob)
            )
            if has_recip and has_numeric_angle and not has_prim:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = (
                    f"Question forbids calculator-only solutions / requires showing all working stages; "
                    f"reciprocal '{recip_fn}' jumped straight to numerical angle(s) without converting to '{prim_fn}'."
                )
                pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                warnings.append(
                    f"Q{q_num} [{pt.pointId}]: revoked M/dM mark for skipping {recip_fn} -> {prim_fn} conversion under 'show all stages'."
                )

    # 5. A1* 'Show that' Mandatory Intermediate Algebraic Line Guard
    #    (e.g. jumping directly from y - 6 = -5/16(x - 2) to printed target 16y + 5x = 106 when examiner note requires an intermediate line)
    if scoped_stage_ev or ledger_quotes_tx:
        clauses_src = f"{scoped_stage_ev}\n{ledger_quotes_tx}"
        raw_eq_clauses = [
            c.strip()
            for c in re.split(r"(?:\n|;|,|=>|->|→|∴|\btherefore\b|\bso\b)", clauses_src, flags=re.IGNORECASE)
            if "=" in c
        ]
        point_slope_re = re.compile(
            r"(?i)(?<![A-Za-z])y\s*[+\-−]\s*\d+(?:\.\d+)?\s*=\s*[+\-−]?\s*"
            r"(?:\d+\s*/\s*\d+|\\frac\s*\{\s*\d+\s*\}\s*\{\s*\d+\s*\})"
            r"\s*(?:\\left)?\(\s*x\s*[+\-−]\s*\d+(?:\.\d+)?\s*(?:\\right)?\)"
        )
        deriv_or_fn_re = re.compile(r"(?i)(?:[fghp]\s*['′]|\bd[xy]\s*/\s*d[xy]\b|[fgh]\s*\(\s*x\s*\))")
        c_solve_re = re.compile(r"(?i)(?<![A-Za-z])c\s*=\s*[+\-−]?\s*(?:\d+(?:\.\d+)?(?:\s*/\s*\d+)?|\\frac\s*\{)")
        for idx_pt, pt in enumerate(ledger):
            if pt.awardedMarks <= 0:
                continue
            if "*" not in (pt.markCode or "") and "*" not in (pt.requirement or ""):
                continue
            ref_pt = atomic_by_id.get(pt.pointId.upper()) or (
                item.atomicPoints[idx_pt] if idx_pt < len(item.atomicPoints) else None
            )
            note_blob = f"{(ref_pt.examinerNote if ref_pt else '')}\n{pt.requirement}\n{item.criteria}"
            if not re.search(
                r"(?i)\b(?:at\s+least\s+one\s+(?:correct\s+)?intermediate\s+(?:line|step)|without\s+huge\s+jumps)\b",
                note_blob,
            ):
                continue
            req_segs = [s.strip() for s in re.split(r"(?:=>|->|→)", pt.requirement or "") if s.strip()]
            if not req_segs:
                continue
            target_seg = req_segs[-1].replace("*", "").strip()
            target_seg = re.sub(r"(?i)^(?:achieves|obtains|gives|shows)\s+", "", target_seg).strip()
            target_seg = re.split(r"(?i)\b(?:o\.?e\.?|note\s*:)", target_seg)[0].strip()
            if "=" not in target_seg or not (
                re.search(r"(?<![A-Za-z])x(?![A-Za-z])", target_seg, re.I)
                and re.search(r"(?<![A-Za-z])y(?![A-Za-z])", target_seg, re.I)
            ):
                continue

            def _compact_eq(raw_s: str) -> str:
                s0 = str(raw_s or "").replace("−", "-").replace("$", "")
                s0 = re.sub(r"\\(?:left|right|quad|qquad|,|;|:)\b", "", s0)
                return re.sub(r"\s+", "", s0).lower()

            target_comp = _compact_eq(target_seg)
            target_forms: set[str] = set()
            if target_comp.count("=") == 1:
                t_lhs, t_rhs = target_comp.split("=", 1)
                lhs_alts = {t_lhs}
                if "+" in t_lhs and not re.search(r"[()\-]", t_lhs):
                    lhs_terms = [t for t in t_lhs.split("+") if t]
                    if len(lhs_terms) == 2:
                        lhs_alts.add(f"{lhs_terms[1]}+{lhs_terms[0]}")
                for la in lhs_alts:
                    target_forms.add(f"{la}={t_rhs}")
                    target_forms.add(f"{t_rhs}={la}")

            has_point_slope = False
            has_printed_target = False
            has_intermediate_line = False
            for cl in raw_eq_clauses:
                c_comp = _compact_eq(cl)
                if point_slope_re.search(cl):
                    has_point_slope = True
                    continue
                if target_forms and (c_comp in target_forms or any(tf in c_comp for tf in target_forms)):
                    has_printed_target = True
                    continue
                if deriv_or_fn_re.search(cl):
                    continue
                has_x = bool(re.search(r"(?<![A-Za-z])x(?![A-Za-z])", cl, re.I))
                has_y = bool(re.search(r"(?<![A-Za-z])y(?![A-Za-z])", cl, re.I))
                if (has_x and has_y) or c_solve_re.search(cl):
                    has_intermediate_line = True
                    break

            if has_point_slope and has_printed_target and not has_intermediate_line:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = (
                    "Examiner note requires at least one intermediate algebraic line before the given 'Show that' equation."
                )
                pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                warnings.append(
                    f"Q{q_num} [{pt.pointId}]: revoked A1* mark for missing mandatory intermediate algebraic line."
                )


def _enforce_conjunctive_and_gates(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    student_evidence: str,
    strictness: str,
    has_mm_page: bool,
    q_num: str,
    warnings: list[str],
) -> None:
    """
    Enforce explicit conjunctive `AND` clauses inside a single atomic mark point
    (e.g. `sodium – metallic AND sodium oxide – ionic` [1], `NaOH(aq) AND heat`),
    requiring every conjunct to have grounded evidence rather than awarding full marks for half an `AND` pair.
    """
    if strictness == "generous_formative" or not ledger or item.commandWord == "Diagram / Table":
        return
    meta_conj = (item.scoringMeta or {}).get("conjunctsByPoint")
    if not isinstance(meta_conj, dict):
        meta_conj = {}

    ev_pool = (student_evidence or "").strip()
    if not ev_pool:
        return
    ev_words = re.findall(r"[a-z0-9+]+", ev_pool.lower())
    ev_toks = set(tokenize(ev_pool)) | set(ev_words)

    _CONJ_SYNONYM_MAP: dict[str, set[str]] = {
        "na": {"sodium", "na"}, "sodium": {"sodium", "na"},
        "p": {"phosphorus", "phosphorous", "p"}, "phosphorus": {"phosphorus", "phosphorous", "p"},
        "k": {"potassium", "k"}, "potassium": {"potassium", "k"},
        "mg": {"magnesium", "mg"}, "magnesium": {"magnesium", "mg"},
        "ca": {"calcium", "ca"}, "calcium": {"calcium", "ca"},
        "cl": {"chlorine", "chloride", "cl"}, "chlorine": {"chlorine", "cl"},
        "fe": {"iron", "fe"}, "iron": {"iron", "fe"},
        "cu": {"copper", "cu"}, "al": {"aluminium", "aluminum", "al"},
        "valence": {"valence", "outer", "outermost"}, "outer": {"outer", "outermost", "valence"},
        "electrons": {"electrons", "electron", "e-"}, "electron": {"electron", "electrons", "e-"},
    }
    _CONJ_FILLER = {"only", "also", "both", "each", "just", "very", "have", "has", "had", "with", "from", "into", "that", "this", "their", "there", "when", "then"}

    for pt in ledger:
        if pt.awardedMarks <= 0 or pt.markType in {"M", "A", "LOR"}:
            continue
        if has_mm_page and pt.verbatimQuote and len(pt.verbatimQuote.strip()) >= 3:
            continue
        conj_list = meta_conj.get(pt.pointId) or extract_inline_and_conjuncts(pt.requirement)
        if not conj_list or len(conj_list) < 2:
            continue
        combined_ev = f"{ev_pool}\n{pt.verbatimQuote or ''}".lower()
        combined_words = list(dict.fromkeys([*ev_words, *re.findall(r"[a-z0-9+]+", (pt.verbatimQuote or "").lower())]))
        combined_toks = ev_toks | set(tokenize(pt.verbatimQuote or "")) | set(combined_words)
        clean_conjs = [re.sub(r"\([^)]{1,60}\)", " ", c) for c in conj_list]
        conj_tok_sets = [{t for t in tokenize(c) if len(t) >= 2 and t not in _CONJ_FILLER} for c in clean_conjs]
        shared_across_conjuncts: set[str] = set()
        for i_c in range(len(conj_tok_sets)):
            for j_c in range(i_c + 1, len(conj_tok_sets)):
                shared_across_conjuncts |= (conj_tok_sets[i_c] & conj_tok_sets[j_c])

        missing_conj: Optional[str] = None
        for conj in clean_conjs:
            sub_alts = extract_inline_or_equivalents(conj) or [conj]
            conj_ok = False
            for alt_c in sub_alts:
                raw_c_toks = [t for t in tokenize(alt_c) if len(t) >= 1 and t not in _CONJ_FILLER and not t.isdigit()]
                distinctive_toks = [t for t in raw_c_toks if len(t) >= 2 and t not in shared_across_conjuncts] or [t for t in raw_c_toks if len(t) >= 2 or t in _CONJ_SYNONYM_MAP]
                c_nums = NUMBER_TOKEN_RE.findall(alt_c)
                if not distinctive_toks and not c_nums:
                    conj_ok = True
                    break
                matched_cnt = 0
                for ct in distinctive_toks:
                    syns = _CONJ_SYNONYM_MAP.get(ct, {ct})
                    if any((sy in combined_toks or re.search(rf"\b{re.escape(sy)}\b", combined_ev)) for sy in syns):
                        matched_cnt += 1
                    elif len(ct) >= 5 and any(
                        SequenceMatcher(None, ct, cw).ratio() >= 0.78
                        for cw in combined_words
                        if abs(len(cw) - len(ct)) <= 2
                    ):
                        matched_cnt += 1
                req_tok_hits = len(distinctive_toks) if len(distinctive_toks) <= 2 else max(1, math.ceil(len(distinctive_toks) * 0.55))
                nums_ok = (
                    all(bool(re.search(rf"(?<![0-9.]){re.escape(cn)}(?![0-9.])", combined_ev)) for cn in c_nums)
                    if c_nums
                    else True
                )
                if (not distinctive_toks and nums_ok) or (distinctive_toks and matched_cnt >= req_tok_hits and nums_ok):
                    conj_ok = True
                    break
            if not conj_ok:
                missing_conj = conj
                break
        if missing_conj:
            pt.awardedMarks = 0.0
            pt.status = "not_awarded"
            pt.dependencyNote = f"Mark point requires ALL 'AND' clauses; missing '{missing_conj[:56]}'."
            pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
            warnings.append(f"Q{q_num} [{pt.pointId}]: revoked incomplete 'AND' mark (missing '{missing_conj[:48]}').")


def _enforce_boltzmann_and_catalyst_visual_gates(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    scan_data: Optional[dict[str, Any]],
    vector_authoritative: bool,
    strictness: str,
    q_num: str,
    warnings: list[str],
) -> None:
    """
    Deterministic Maxwell-Boltzmann Curve & Catalyst Ea Axis Gate:
    When authoritative vector ink on a Boltzmann/Catalyst plot verifies missing curve properties
    (e.g. peak not shifted right) or an invalid second curve in place of an Ea(cat) line, cap/revoke unearned marks.
    """
    if strictness == "generous_formative" or not ledger or not vector_authoritative or not isinstance(scan_data, dict):
        return
    if scan_data.get("isBlank"):
        return
    dtype = str(scan_data.get("diagramType") or "")
    if dtype == "catalyst_ea_annotation":
        if scan_data.get("drewInvalidSecondCurve") and not scan_data.get("validCatalystEaShift"):
            for pt in ledger:
                if pt.awardedMarks > 0:
                    pt.awardedMarks = 0.0
                    pt.status = "not_awarded"
                    pt.dependencyNote = "Student drew a second curve instead of an Ea(cat) vertical annotation left of EA."
                    pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                    warnings.append(f"Q{q_num} [{pt.pointId}]: revoked catalyst Ea mark (second curve instead of vertical annotation).")
        return

    if dtype == "boltzmann_curve" and float(item.maxQuestionMarks or 0.0) <= 2.0 + 1e-6:
        n_ok = sum(
            bool(scan_data.get(k))
            for k in ("startsAtOrigin", "peakLower", "peakShiftedRight", "higherAtHighEnergy")
        )
        if n_ok < 2:
            for pt in ledger:
                if pt.awardedMarks > 0:
                    pt.awardedMarks = 0.0
                    pt.status = "not_awarded"
                    pt.dependencyNote = f"On-device curve scan verified only {n_ok}/4 required Boltzmann features."
                    pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                    warnings.append(f"Q{q_num} [{pt.pointId}]: revoked Boltzmann mark (only {n_ok}/4 features verified).")
        elif n_ok < 4 and sum(pt.awardedMarks for pt in ledger) > 1.0 + 1e-6:
            # 2 or 3 of 4 features verified -> cap at 1/2 by revoking the 'all 4' / peak-shift mark
            target_pt = next(
                (p for p in reversed(ledger) if p.awardedMarks > 0 and re.search(r"(?i)\b(?:all\s*4|four|right|shift)\b", p.requirement or "")),
                next((p for p in reversed(ledger) if p.awardedMarks > 0), None),
            )
            if target_pt is not None:
                missing_feats = [
                    lbl
                    for key, lbl in (
                        ("startsAtOrigin", "starts at origin"),
                        ("peakLower", "lower peak"),
                        ("peakShiftedRight", "peak shifted right"),
                        ("higherAtHighEnergy", "stays higher at high E"),
                    )
                    if not scan_data.get(key)
                ]
                why_m = ", ".join(missing_feats) or f"{n_ok}/4 features"
                target_pt.awardedMarks = 0.0
                target_pt.status = "not_awarded"
                target_pt.dependencyNote = f"Boltzmann curve satisfied {n_ok}/4 criteria (missed: {why_m})."
                target_pt.rationale = f"{target_pt.rationale} [Revoked: {target_pt.dependencyNote}]".strip()
                warnings.append(f"Q{q_num} [{target_pt.pointId}]: capped Boltzmann curve at 1/2 (missed: {why_m}).")


def _enforce_skeletal_ester_structure_gates(
    ledger: list[PointDecision],
    *,
    item: RubricItem,
    scan_data: Optional[dict[str, Any]],
    vector_authoritative: bool,
    strictness: str,
    q_num: str,
    warnings: list[str],
) -> None:
    """
    Deterministic Skeletal Ester Oxygen (`-O-`) & Covalent Connectivity Gate:
    When authoritative vector strokes on an organic skeletal ester/diester drawing show fewer closed in-chain
    `-O-` oxygens paired 1-to-1 with `C=O` groups than required (e.g. an omitted/unclosed `'O'` turning an ester
    linkage into a ketone) or disconnected/wrong-length terminal alkyl fragments, revoke unearned M1/M2 awards.
    """
    if strictness == "generous_formative" or not ledger or not vector_authoritative or not isinstance(scan_data, dict):
        return
    if str(scan_data.get("diagramType") or "") != "organic_structure" or scan_data.get("isBlank"):
        return

    crit_low = f"{item.questionStem or ''}\n{item.criteria or ''}".lower()
    if "ester" not in crit_low:
        return

    req_ester_links = 2 if re.search(r"\b(?:two|2|both|di)\s*ester", crit_low) else 1
    paired_closed_ox = int(scan_data.get("pairedClosedEsterOxCount", scan_data.get("esterLinkCount", 0)) or 0)
    connected_links = int(scan_data.get("esterLinkCount", 0) or 0)
    has_gap = bool(scan_data.get("hasDisconnectedAlkylGap", False))
    formula_low = str(scan_data.get("formula") or "").lower()
    term_alkyls = list(scan_data.get("terminalAlkyls") or [])
    wants_diethyl_propanedioate = bool("2ch3ch2oh" in crit_low or "diethyl propanedioate" in crit_low or "hoocch2cooh" in crit_low)

    for pt in ledger:
        if pt.awardedMarks <= 0:
            continue
        p_req_low = str(pt.requirement or "").lower()
        if "ester link" in p_req_low:
            pt_req_links = 2 if re.search(r"\b(?:two|2|both)\s+ester\s+links?\b", p_req_low) else req_ester_links
            if paired_closed_ox < pt_req_links:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = (
                    f"Skeletal structure requires {pt_req_links} closed in-chain ester '-O-' oxygen(s) paired with C=O "
                    f"(found only {paired_closed_ox}; unclosed/missing '-O-' forms a ketone)."
                )
                pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                warnings.append(f"Q{q_num} [{pt.pointId}]: revoked ester-link mark (only {paired_closed_ox}/{pt_req_links} closed in-chain '-O-' oxygens).")
        elif re.search(r"\b(?:rest\s+of\s+structure|structure\s+correct|complete\s+structure|correct\s+skeletal)\b", p_req_low):
            bad_diethyl = wants_diethyl_propanedioate and (
                term_alkyls != ["ethyl", "ethyl"] and "diethyl propanedioate" not in formula_low
            )
            if paired_closed_ox < req_ester_links or connected_links < req_ester_links or has_gap or bad_diethyl:
                reasons: list[str] = []
                if paired_closed_ox < req_ester_links:
                    reasons.append(f"missing closed ester '-O-' oxygen ({paired_closed_ox}/{req_ester_links})")
                if has_gap or connected_links < paired_closed_ox:
                    reasons.append("disconnected alkyl-to-oxygen covalent gap")
                if bad_diethyl:
                    reasons.append("incorrect terminal alkyl chain connectivity/carbon count")
                why_s = "; ".join(reasons) or "incomplete skeletal connectivity"
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = f"Rest of skeletal structure not fully correct ({why_s})."
                pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
                warnings.append(f"Q{q_num} [{pt.pointId}]: revoked rest-of-structure mark ({why_s}).")
