# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import json
import re
import time
from typing import Any, Callable, Optional

from PIL import Image, ImageFilter, ImageOps

from .logging_utils import log
from .rubric import (
    _BARE_QUESTION_LABEL_ONLY_RE,
    _cn_numeral_to_str,
    _is_likely_printed_question_line,
    is_holistic_criterion_rubric,
    split_question_hierarchy,
    strip_crossed_out_text_markup,
)
from .schemas import RubricItem
from .utils import emit_progress, env_int

_STEM_AND_VISUAL_SIGNAL_RE = re.compile(
    r"(?i)(?:\b(?:dy/dx|d2y|d3y|sin|cos|tan|sec|cosec|cot|sinh|cosh|arcsin|arccos|arctan|"
    r"ln|exp|lim|sqrt|integral|differenti|partial\s+fractions?|de\s+moivre|series|taylor|maclaurin|"
    r"polar|complex|locus|arg|mod|eigen|matrix|matrices|vector|binomial|induction|inequalit|"
    r"diagram|sketch|graph|chart|flowchart|flow\s+chart|bar\s+chart|pie\s+chart|histogram|scatter|"
    r"line\s+of\s+best\s+fit|box\s+plot|venn|tree\s+diagram|state\s+transition|entity[\s\-]*relationship|"
    r"erd|ledger|t[\s\-]*account|circuit|logic\s+gate|topology|draw\s+one|draw\s+a\s+line|"
    r"complete\s+the\s+table|truth\s+table|trace\s+table|structural\s+formula|mechanism|punnett|"
    r"supply\s+and\s+demand|essay)\b|"
    r"[∫∑√≡⇒⇌±≠≤≥θπλΔΩµ])"
)


def infer_graphic_type_from_transcription(text: str, explicit_type: str = "") -> str:
    """Normalize explicit Vision `graphicType` or infer graphic family from structured bracket tags."""
    exp = re.sub(r"[^a-z]+", "", (explicit_type or "").strip().lower())
    alias_map = {
        "flowchart": "flowchart",
        "flow": "flowchart",
        "table": "table",
        "chart": "chart",
        "graph": "chart",
        "diagram": "diagram",
        "logiccircuit": "diagram",
        "circuit": "diagram",
        "tree": "diagram",
        "venn": "diagram",
        "erd": "diagram",
        "state": "diagram",
        "structure": "diagram",
        "mechanism": "diagram",
        "matching": "matching",
        "matchinglines": "matching",
        "selection": "selection",
        "selected": "selection",
        "mcq": "selection",
        "none": "none",
    }
    if exp in alias_map and alias_map[exp] != "none":
        return alias_map[exp]

    s = text or ""
    if re.search(r"(?i)\[Flowchart(?:\s*/\s*Diagram\s+Structure)?\]", s):
        return "flowchart"
    if re.search(r"(?i)\[(?:Table|Table\s+Cell)\]", s):
        return "table"
    if re.search(r"(?i)\[(?:Chart/Graph|Chart|Graph)\]", s):
        return "chart"
    if re.search(r"(?i)\[(?:Matching\s+Lines|Matching)\]", s):
        return "matching"
    if re.search(r"(?i)\[Selected\]", s):
        return "selection"
    if re.search(
        r"(?i)\[(?:Logic\s+Circuit|Tree/Venn\s+Diagram|State/ERD\s+Diagram|Structure/Mechanism|Labeled\s+Diagram|Diagram(?:/Table)?)\]",
        s,
    ):
        return "diagram"
    return "none"


def _subject_ocr_guidance(subject: str, scheme_text: str) -> str:
    """Return subject-tailored visual & handwriting transcription rules across all academic disciplines."""
    blob = f"{subject or ''}\n{(scheme_text or '')[:3500]}".lower()
    rules: list[str] = []

    if any(k in blob for k in ("math", "calculus", "algebra", "dy/dx", "sin", "cos", "tan", "arctan", "arg", "integral", "matrix")):
        rules.append(
            "- MATHEMATICS & COMPOUND FRACTIONS: Transcribe all 2D fractions, integrals, limits, matrices, vectors, surds, and exponents "
            "in clear LaTeX/ASCII math without fixing student slips. CRITICAL FOR COMPOUND ('FRACTION-OVER-FRACTION') EXPRESSIONS: "
            "Whenever a tall parenthesized fraction has a fraction in its numerator and/or denominator (3 stacked horizontal fraction bars, e.g. `(58/13)` over `(4/13)`), "
            "ALWAYS transcribe full nested braces `\\frac{\\frac{a}{b}}{\\frac{c}{d}}` (or `((a/b)/(c/d))`) — NEVER drop inner numerators/denominators or collapse to `(- |`! "
            "Transcribe inverse trig superscripts `tan^-1(...)`, `sin^-1(...)`, `cos^-1(...)` accurately (never as `tan'`). "
            "SAME-LINE PARTIAL CROSS-OUTS: When a line has a crossed-out rough start on the left AND clean uncrossed writing to its right "
            "(e.g. `<s>g(1/2)=...</s> g(1/2) = 15/4`), or an inline scratched-out digit/symbol inside an active equation "
            "(e.g. `([blot] 200 + 1/7 * 750 * 9.8 [blot]) V = 20000`), omit ONLY the struck-through blot and preserve the uncrossed equation, "
            "parentheses `(`, `)`, and adjacent variables (`V`, `x`, `t`) verbatim."
        )
    if any(k in blob for k in ("physic", "circuit", "force", "velocity", "momentum", "ohm", "volt", "wavelength")):
        rules.append(
            "- PHYSICS: Preserve exact SI units/prefixes (`mA`, `kΩ`, `m s^-1`), powers of 10, vector signs, and sig-figs. "
            "For hand-drawn circuits, ray diagrams, force arrows, or graphs, describe `[Diagram]: ...` with exact component symbols, series/parallel wiring, arrow origins/directions, and axis labels/intercepts."
        )
    if any(k in blob for k in ("chem", "mol", "enthalpy", "organic", "alkene", "ester", "hydrolysis", "isomer", "polymer", "ion", "titration", "oxidation")):
        rules.append(
            "- CHEMISTRY & ORGANIC SKELETAL / MECHANISM GRAPHICS: Preserve subscripts, superscript ionic charges (`Mg^2+`, `SO4^2-`), state symbols `(s),(l),(g),(aq)`, "
            "reversible arrows `⇌` vs `->`, and explicit `+`/`-` signs on `ΔH` / oxidation states. "
            "FOR HAND-DRAWN SKELETAL & DISPLAYED ORGANIC STRUCTURES (`[Structure/Mechanism]: ...`): "
            "Count every line endpoint and every angle bend/vertex (not occupied by an explicit heteroatom `O`, `N`, `Cl`, `Br`) as a carbon atom! "
            "Trace terminal alkyl chains carefully from heteroatoms: e.g., an ester oxygen `—O—` followed by an upward stroke to a bend/peak vertex (`CH2`) AND a second downward or steeply-angled stroke near the margin to a free line end (`CH3`) has 2 carbon vertices = ETHYL (`-CH2CH3`), whereas a single straight unbent stroke from `—O` to a free end has 1 carbon = METHYL (`-CH3`). "
            "Always write BOTH the exact condensed structural formula (e.g. `CH3CH2OCOCH2COOCH2CH3`) AND explicit functional-group connectivity (e.g. `two ester links -COO-, central -CH2- bridge, two terminal ethyl -CH2CH3 groups`), plus any `δ+`/`δ-` dipoles, lone pairs `:`, intermediate `+`/`-` charges, polymer continuation bonds, and exact curly-arrow tail -> head endpoints."
        )
    if any(k in blob for k in ("bio", "cell", "enzyme", "osmosis", "dna", "gene", "allele", "respiration", "photosynth")):
        rules.append(
            "- BIOLOGY: Transcribe biological terms faithfully; for labeled diagrams, Punnett squares, genetic pedigrees, or graphs, "
            "record `[Diagram/Table]: ...` showing exact label lines, genotypes/phenotypes, and plotted curves."
        )
    if any(k in blob for k in ("computer", "9618", "0478", "sql", "select ", "binary", "logic", "algorithm", "pseudocode", "assembler")):
        rules.append(
            "- COMPUTER SCIENCE: Preserve exact code/pseudocode indentation, operators (`<-`, `=`, `<>`), and exact SQL syntax/quotes/typos literally (NEVER add missing column names or quotes!). "
            "For logic gate circuits, identify each gate shape (`AND`, `OR`, `NOT`, `NAND`, `NOR`, `XOR`) and wire connections in `[Logic Circuit]: ...`. "
            "For network topologies or state diagrams, describe nodes, labels (`Switch` vs `Server`), and links in `[Diagram]: ...`."
        )
    if any(k in blob for k in ("econ", "business", "market", "inflation", "elasticity", "gdp", "supply", "demand", "geograph")):
        rules.append(
            "- ECONOMICS / BUSINESS / GEOGRAPHY: Transcribe cursive analytical & evaluative paragraphs faithfully. "
            "For supply/demand, AD/AS, cost/revenue, or geographic graphs, record `[Graph]: axes=(..., ...), curves=(...), shift=(e.g. D1->D2 right), equilibria=((P1,Q1)->(P2,Q2)), shadedArea=(...)`."
        )
    if any(k in blob for k in ("histor", "english", "literat", "essay", "humanit", "psychol", "sociol", "chinese", "language", "语文", "作文")):
        rules.append(
            "- ESSAYS / HUMANITIES / LANGUAGES: Transcribe multi-paragraph cursive essays, Chinese/bilingual characters, quotations, "
            "and margin/caret (`^` / `*`) insertions in intended reading order WITHOUT correcting grammar, spelling, or phrasing."
        )

    if not rules:
        rules.append(
            "- ALL-DISCIPLINE FIDELITY: Transcribe prose, technical terms, formulas, code, tables, and hand-drawn diagrams/graphs "
            "faithfully without correcting student errors or inventing unstated steps."
        )
    return "\n".join(rules)


def prepare_page_image_for_vision_ocr(img_bytes: bytes, *, max_side: int = 1920, quality: int = 88) -> bytes:
    """
    Prepare a crisp, illumination-balanced RGB JPEG for multimodal handwriting, diagram & math OCR.
    Preserves RGB pen contrast against grey ruled lines while keeping superscripts/diagrams sharp.
    """
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            rgb = ImageOps.exif_transpose(im)
            if rgb.mode in ("RGBA", "LA") or (rgb.mode == "P" and "transparency" in rgb.info):
                rgba = rgb.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(bg, rgba).convert("RGB")
            elif rgb.mode != "RGB":
                rgb = rgb.convert("RGB")

            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            w, h = rgb.size
            longest = max(w, h)
            if longest > max_side:
                scale = float(max_side) / float(longest)
                rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), resampling)
            elif longest < 1050:
                scale = 1050.0 / max(1.0, float(longest))
                rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), resampling)

            enhanced = ImageOps.autocontrast(rgb, cutoff=0.35).filter(
                ImageFilter.UnsharpMask(radius=1.1, percent=105, threshold=2)
            )
            from .image_io import encode_pil_jpeg
            return encode_pil_jpeg(enhanced, quality=quality, optimize=True)
    except Exception:
        return img_bytes


_PUNCTUATED_QUESTION_STUB_RE = re.compile(
    r"^\s*(?:"
    r"q(?:uestion)?\.?\s*[1-9][0-9]?(?:\s*\([a-z0-9ivx]+\)|\s*[a-h](?![a-z]))*\s*[:.)\-]?"
    r"|(?:[1-9][0-9]?\s*)?(?:[\(\[][a-hivx1-9]{1,4}[\)\]]\s*)+[:.\-]?"
    r"|[1-9][0-9]?\s+[a-h]\s*[:.)\-]"
    r"|[a-hivx]{1,4}\s*[\)\]:.]"
    r"|[1-9][0-9]?\s*[\):.]"
    r")\s*$",
    re.IGNORECASE,
)


def is_effectively_blank_handwriting(text: str) -> bool:
    """
    Return True if a transcription is empty, only contains a bare sub-question label like '(c):',
    or only contains standalone uncertainty question marks ('?', '??', 'Answer: ?').
    Never treats bare unpunctuated numbers ('1', '2', '1\\n2') or MCQ letters ('A'..'D') as blank.
    """
    s = (text or "").strip()
    if not s:
        return True
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    if not lines:
        return True
    non_label_lines: list[str] = []
    for ln in lines:
        if _BARE_QUESTION_LABEL_ONLY_RE.match(ln) or _PUNCTUATED_QUESTION_STUB_RE.match(ln):
            continue
        core = re.sub(
            r"^\s*(?:(?:answer|working|ans|row\s*\d+)\s*[:.\-]?|[\(\[]?[a-hivx1-9]{1,4}[\)\]]\s*[:.\-]?)\s*",
            "",
            ln,
            flags=re.IGNORECASE,
        ).strip()
        if not core or re.fullmatch(r"[\?？\s.\-_…:;()\[\]]+", core):
            continue
        if core.lower() in {
            "blank",
            "empty",
            "none",
            "n/a",
            "no answer",
            "unanswered",
            "[blank]",
            "no lines drawn",
            "not attempted",
            "?",
            "??",
            "???",
        }:
            continue
        non_label_lines.append(core)
    if not non_label_lines:
        return True
    joined = " ".join(non_label_lines)
    return not bool(re.search(r"[A-Za-z0-9\u4e00-\u9fff√∫∑πθ✓✔✗✘]", joined))


def should_run_multimodal_handwriting_ocr(
    *,
    pages_meta: list[dict[str, Any]],
    rubric: list[RubricItem],
    raw_student_text: str,
    scheme_text: str,
    mapped_count: int,
    is_text_only_provider: bool = False,
) -> bool:
    """
    Decide whether to run batched Multimodal Vision Script & Graphic OCR before precision grading.
    Skips pure digital text/DOCX/typed prose PDFs (`hasHandwritingOverlay == False` and `hasVisualGraphics == False`);
    activates across ALL subjects whenever handwritten/scanned/stylus OR embedded flowchart/chart/diagram pages exist.
    """
    if is_text_only_provider or not pages_meta:
        return False
    visual_or_ink_pages = [
        m
        for m in pages_meta
        if (m.get("hasHandwritingOverlay") or m.get("hasVisualGraphics"))
        and not m.get("isCoverPage")
        and not m.get("isBlankContinuation")
    ]
    if not visual_or_ink_pages:
        return False
    return True


def _resolve_rubric_question_label(
    raw_q: str,
    *,
    norm_to_canonical: dict[str, str],
    page_main_hint: Optional[int] = None,
) -> str:
    """Normalize a Vision-transcribed sub-question label (e.g. 'Q1', 'Problem 2(a)', '第17题(1)', '1.1', '(b)') to an exact rubric questionNumber."""
    s = str(raw_q or "").strip()
    if not s:
        return ""
    s_norm_p = s.replace("（", "(").replace("）", ")")
    m_cn_q = re.match(r"^\s*第\s*([0-9一二三四五六七八九十]+)\s*[题问部分节]\s*(.*)$", s_norm_p)
    if m_cn_q:
        s_norm_p = f"{_cn_numeral_to_str(m_cn_q.group(1))}{m_cn_q.group(2)}"
    s_clean = (
        re.sub(
            r"^\s*(?:question|ques|q|problem|prob|exercise|ex|task|item|part|section)\.?\s*(?=\d|\(|[A-H]\b)",
            "",
            s_norm_p,
            flags=re.IGNORECASE,
        ).strip()
        or s_norm_p
    )
    m_dot = re.fullmatch(r"([1-9][0-9]?)\.([1-9][0-9]?)", s_clean)
    if m_dot:
        s_clean = f"{m_dot.group(1)}({m_dot.group(2)})"

    # Direct match (preserving CJK and alphanumeric tokens)
    for candidate_str in (s, s_norm_p, s_clean):
        norm = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", candidate_str.lower())
        if norm and norm in norm_to_canonical:
            return norm_to_canonical[norm]

    # Roll up sub-roman parts like '7(a)(i)' or '7(a)(ii)' into '7(A)' when rubric marks 7(a)(i)+(ii) together
    m_main, m_alpha, m_rom = split_question_hierarchy(s_clean)
    if m_main and m_alpha and m_rom:
        parent_key = f"{m_main}{m_alpha}"
        if parent_key in norm_to_canonical:
            return norm_to_canonical[parent_key]

    # Roll up spurious sub-letter like '1(a)' into single-part main question '1' when no 1(a)/1(b) exists
    if m_main and m_alpha and not m_rom:
        if f"{m_main}{m_alpha}" not in norm_to_canonical:
            rom_outer_hits = [
                f"{m_main}{r}{m_alpha}"
                for r in ("i", "ii", "iii", "iv")
                if f"{m_main}{r}{m_alpha}" in norm_to_canonical
            ]
            if len(rom_outer_hits) == 1:
                return norm_to_canonical[rom_outer_hits[0]]
            if m_main in norm_to_canonical and not any(k in norm_to_canonical for k in (f"{m_main}a", f"{m_main}b", f"{m_main}c")):
                return norm_to_canonical[m_main]

    # Resolve relative '(a)', '(b)', '(1)', '(2)', '(i)', '(ii)' using page's main question hint
    m_num_sub = re.fullmatch(r"\(?([1-9])\)?", s_clean)
    if m_num_sub and page_main_hint is not None:
        trial_num = f"{page_main_hint}{m_num_sub.group(1)}"
        if trial_num in norm_to_canonical:
            return norm_to_canonical[trial_num]
    if not m_main and page_main_hint is not None:
        if m_alpha and m_rom:
            for trial in (f"{page_main_hint}{m_alpha}{m_rom}", f"{page_main_hint}{m_alpha}"):
                if trial in norm_to_canonical:
                    return norm_to_canonical[trial]
        elif m_alpha:
            for trial in (f"{page_main_hint}{m_alpha}", f"{page_main_hint}{m_alpha}i"):
                if trial in norm_to_canonical:
                    return norm_to_canonical[trial]
            rom_outer_hits = [
                f"{page_main_hint}{r}{m_alpha}"
                for r in ("i", "ii", "iii", "iv")
                if f"{page_main_hint}{r}{m_alpha}" in norm_to_canonical
            ]
            if len(rom_outer_hits) == 1:
                return norm_to_canonical[rom_outer_hits[0]]
    return s_clean.upper()


def _normalize_box_2d(
    raw_box: Any,
    *,
    top_printed_cutoff_y: float = 0.0,
    column_hint: str = "",
) -> tuple[float, float, float, float]:
    """
    Convert Gemini/Vision '[ymin, xmin, ymax, xmax]' (0..1000 scale, or 0..1 floats) into
    normalized (x, y, w, h), clamping top-grouped header bleed while preserving interleaved answer boxes.
    """
    default_y = max(0.08, top_printed_cutoff_y + 0.012) if top_printed_cutoff_y > 0 else 0.12
    default_x = 0.50 if column_hint == "right" else 0.05
    default_w = 0.45 if column_hint in {"left", "right"} else 0.88
    default_h = max(0.10, min(0.55, 0.90 - default_y))

    if not isinstance(raw_box, (list, tuple)) or len(raw_box) < 4:
        return (round(default_x, 5), round(default_y, 5), round(default_w, 5), round(default_h, 5))

    try:
        vals = [float(v) for v in raw_box[:4]]
    except (TypeError, ValueError):
        return (round(default_x, 5), round(default_y, 5), round(default_w, 5), round(default_h, 5))

    # Detect 0..1000 scale vs 0..1 scale
    scale = 1000.0 if max(abs(v) for v in vals) > 1.5 else 1.0
    ymin, xmin, ymax, xmax = [max(0.0, min(1.0, v / scale)) for v in vals]
    if ymax < ymin:
        ymin, ymax = ymax, ymin
    if xmax < xmin:
        xmin, xmax = xmax, xmax

    # Clamp ymin below top-grouped printed header ONLY for full-width/left-aligned boxes bleeding into the
    # printed prompt (never clamp right-margin student work written beside figures or printed sub-parts!).
    if xmin < 0.44 and top_printed_cutoff_y > 0.05 and ymin < top_printed_cutoff_y - 0.01 and ymax > top_printed_cutoff_y + 0.025:
        ymin = min(max(ymin, top_printed_cutoff_y + 0.006), 0.90)
        if ymax <= ymin + 0.025:
            ymax = min(0.95, ymin + 0.18)

    if column_hint == "left" and xmax > 0.58 and xmin < 0.25:
        xmax = min(xmax, 0.52)
    elif column_hint == "right" and xmin < 0.40 and xmax > 0.72:
        xmin = max(xmin, 0.47)

    w = max(0.08, min(1.0 - xmin, xmax - xmin))
    h = max(0.025, min(1.0 - ymin, ymax - ymin))
    return (round(xmin, 5), round(ymin, 5), round(w, 5), round(h, 5))


def synthesize_spatial_lines_from_segments(
    page_num: int,
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Convert structured multimodal handwriting/diagram segments (including 2-column left/right boxes)
    into coordinate-accurate line & word dictionaries for pinpoint UI highlighting.
    """
    out_lines: list[dict[str, Any]] = []
    for seg in segments:
        q_num = str(seg.get("questionNumber") or "").strip()
        text = str(seg.get("transcription") or "").strip()
        if not q_num or not text or is_effectively_blank_handwriting(text):
            continue
        bx, by, bw, bh = seg.get("normBox") or (0.06, 0.25, 0.86, 0.45)
        raw_rows = [r.strip() for r in text.splitlines() if r.strip()]
        if not raw_rows:
            continue
        n_rows = len(raw_rows)
        step_h = bh / float(max(1, n_rows))
        line_h = max(0.012, min(0.042, step_h * 0.86))

        for r_idx, row_txt in enumerate(raw_rows):
            ly = min(0.975, by + r_idx * step_h)
            tokens = [t for t in row_txt.split() if t]
            words: list[dict[str, Any]] = []
            total_chars = max(1, sum(len(t) for t in tokens) + max(0, len(tokens) - 1))
            cursor = 0
            for tok in tokens:
                f0 = cursor / float(total_chars)
                f1 = (cursor + len(tok)) / float(total_chars)
                wx = max(0.0, min(0.985, bx + f0 * bw))
                ww = max(0.006, min(1.0 - wx, (f1 - f0) * bw))
                words.append(
                    {
                        "text": tok,
                        "x": round(wx, 5),
                        "y": round(ly, 5),
                        "w": round(ww, 5),
                        "h": round(line_h, 5),
                    }
                )
                cursor += len(tok) + 1
            g_type = infer_graphic_type_from_transcription(text, str(seg.get("graphicType") or ""))
            line_dict: dict[str, Any] = {
                "page": page_num,
                "questionHint": q_num,
                "column": str(seg.get("column") or ""),
                "text": row_txt,
                "x": round(bx, 5),
                "y": round(ly, 5),
                "w": round(bw, 5),
                "h": round(line_h, 5),
                "words": words,
                "fromVisionHandwriting": True,
            }
            if g_type != "none":
                line_dict["graphicType"] = g_type
                line_dict["graphicBox"] = (
                    round(bx, 5),
                    round(by, 5),
                    round(bw, 5),
                    round(bh, 5),
                )
            out_lines.append(line_dict)
    return out_lines


def _parse_or_salvage_ocr_segments(
    raw_reply: str,
    parse_json_fn: Callable[[str], dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """
    Parse Multimodal OCR segments robustly, recovering valid segments from:
    1) Standard strict JSON
    2) Multiple concatenated JSON objects / trailing 'Extra data' / raw LaTeX backslashes
    3) Truncated or unescaped-quote object fragments containing 'questionNumber' & 'transcription'.
    Returns `(segments_list, had_unrecovered_parse_error)`.
    """
    text = (raw_reply or "").strip()
    if not text:
        return [], True

    # 1. Fast path: caller's strict JSON parser
    try:
        parsed = parse_json_fn(text)
        if isinstance(parsed, dict):
            raw_segs = parsed.get("segments")
            if isinstance(raw_segs, list):
                return [s for s in raw_segs if isinstance(s, dict)], False
            if "breakdown" in parsed or "moderated" in parsed:
                # Unit-test mock returned grading JSON directly -> not an OCR parse error
                return [], False
    except Exception:
        pass

    # Strip markdown code fences if present
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text, flags=re.IGNORECASE).strip()
    escaped_latex = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", cleaned)

    # 2. Multi-object / trailing-'Extra data' recovery via JSONDecoder.raw_decode
    recovered: list[dict[str, Any]] = []
    decoder = json.JSONDecoder()
    for candidate_blob in (cleaned, escaped_latex):
        pos = 0
        while pos < len(candidate_blob):
            nxt_obj = candidate_blob.find("{", pos)
            nxt_arr = candidate_blob.find("[", pos)
            starts = [x for x in (nxt_obj, nxt_arr) if x >= 0]
            if not starts:
                break
            start_idx = min(starts)
            try:
                obj, end_idx = decoder.raw_decode(candidate_blob, start_idx)
            except Exception:
                pos = start_idx + 1
                continue
            pos = max(start_idx + 1, end_idx)
            if isinstance(obj, dict):
                if isinstance(obj.get("segments"), list):
                    for item in obj["segments"]:
                        if isinstance(item, dict):
                            recovered.append(item)
                elif "questionNumber" in obj and ("transcription" in obj or "isBlank" in obj):
                    recovered.append(obj)
            elif isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict) and ("questionNumber" in item or "transcription" in item):
                        recovered.append(item)
        if recovered:
            return recovered, False

    # 3. Last-resort regex segment salvage (handles truncated tail or unescaped quotes inside SQL/prose)
    q_matches = list(re.finditer(r'"questionNumber"\s*:\s*"([^"\n]{1,24})"', escaped_latex))
    for i, qm in enumerate(q_matches):
        seg_start = max(0, escaped_latex.rfind("{", 0, qm.start()))
        seg_end = q_matches[i + 1].start() if i + 1 < len(q_matches) else len(escaped_latex)
        chunk = escaped_latex[seg_start:seg_end]

        is_blank_m = re.search(r'"isBlank"\s*:\s*(true|false)', chunk, re.I)
        is_blank_val = bool(is_blank_m and is_blank_m.group(1).lower() == "true")

        page_m = re.search(r'"page"\s*:\s*(\d+)', chunk)
        page_val = int(page_m.group(1)) if page_m else None

        col_m = re.search(r'"column"\s*:\s*"(left|right|full)"', chunk, re.I)
        col_val = col_m.group(1).lower() if col_m else "full"

        gtype_m = re.search(r'"graphicType"\s*:\s*"([a-z]+)"', chunk, re.I)
        gtype_val = gtype_m.group(1).lower() if gtype_m else "none"

        box_m = re.search(r'"box_2d"\s*:\s*\[\s*([0-9.,\s]+)\]', chunk)
        box_val = None
        if box_m:
            nums = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", box_m.group(1))[:4]]
            if len(nums) == 4:
                box_val = nums

        tr_m = re.search(
            r'"transcription"\s*:\s*"(.*?)"(?=\s*[,}]\s*(?:"(?:page|questionNumber|column|graphicType|isBlank|box_2d|crossedOutText|crossedOutBoxes)"|$|\n\s*\}))',
            chunk,
            re.DOTALL,
        )
        if tr_m is None:
            tr_m = re.search(r'"transcription"\s*:\s*"(.*)', chunk, re.DOTALL)
        tr_text = ""
        if tr_m:
            raw_t = tr_m.group(1).rstrip('",} \r\n\t')
            tr_text = raw_t.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\").strip()

        ct_list: list[str] = []
        ct_m = re.search(r'"crossedOutText"\s*:\s*\[([^\]]*)\]', chunk, re.DOTALL)
        if ct_m:
            for item_m in re.finditer(r'"((?:\\.|[^"\\])*)"', ct_m.group(1)):
                val = item_m.group(1).replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\").strip()
                if val:
                    ct_list.append(val)

        if tr_text or is_blank_val or ct_list:
            seg_obj: dict[str, Any] = {
                "questionNumber": qm.group(1),
                "column": col_val,
                "graphicType": gtype_val,
                "isBlank": is_blank_val,
                "crossedOutText": ct_list,
                "transcription": tr_text,
            }
            if page_val is not None:
                seg_obj["page"] = page_val
            if box_val is not None:
                seg_obj["box_2d"] = box_val
            recovered.append(seg_obj)

    if recovered:
        return recovered, False
    return [], True


def _group_ink_pages_by_main_question(
    ink_pages: list[dict[str, Any]],
    batch_size: int,
) -> list[list[dict[str, Any]]]:
    """
    Group active ink pages into Stage 0 VLM batches WITHOUT splitting a multi-page question
    across two separate calls (e.g. when an odd number of 1-page questions precedes a 2-page
    question, keep `[Page 8 (Q6 p1), Page 9 (Q6 cont)]` together in the same VLM batch).
    """
    if not ink_pages:
        return []
    from .spatial_page_signals import page_starts_new_unnumbered_question

    max_unit_pages = max(batch_size + 2, 4)
    units: list[list[dict[str, Any]]] = []
    running_owner: Optional[str] = None
    cur_unit: list[dict[str, Any]] = []
    cur_owner: Optional[str] = None

    for pg in ink_pages:
        explicit_m = pg.get("explicitMainQuestion")
        cont_m = pg.get("continuedQuestion")
        inf_m = pg.get("inferredMainQuestion")
        inf_c = pg.get("inferredContinuationQuestion")
        raw_owner = (
            explicit_m
            if explicit_m is not None
            else (cont_m if cont_m is not None else (inf_m if inf_m is not None else inf_c))
        )
        starts_new_unnumbered = (
            explicit_m is None and cont_m is None and page_starts_new_unnumbered_question(pg)
        )
        # Only a true unheaded continuation sheet (NOT a new unnumbered question page!) inherits running_owner
        if raw_owner is None and running_owner is not None and not pg.get("isCoverPage") and not starts_new_unnumbered:
            eff_owner: Optional[str] = running_owner
        elif raw_owner is not None:
            eff_owner = str(raw_owner)
            running_owner = eff_owner
        else:
            eff_owner = None
            if starts_new_unnumbered:
                running_owner = None

        starts_new_explicit = (
            cur_unit
            and (
                (explicit_m is not None and cur_owner is not None and str(explicit_m) != cur_owner)
                or (inf_m is not None and cur_owner is not None and str(inf_m) != cur_owner)
                or (starts_new_unnumbered and inf_m is None)
            )
        )
        same_multi_page_owner = (
            bool(cur_unit)
            and eff_owner is not None
            and cur_owner == eff_owner
            and not starts_new_explicit
            and len(cur_unit) < max_unit_pages
        )
        if same_multi_page_owner:
            cur_unit.append(pg)
        else:
            if cur_unit:
                units.append(cur_unit)
            cur_unit = [pg]
            cur_owner = eff_owner
    if cur_unit:
        units.append(cur_unit)

    batches: list[list[dict[str, Any]]] = []
    cur_batch: list[dict[str, Any]] = []
    for unit in units:
        if len(unit) > batch_size:
            if cur_batch:
                batches.append(cur_batch)
                cur_batch = []
            batches.append(unit)
        elif len(cur_batch) + len(unit) <= batch_size:
            cur_batch.extend(unit)
        else:
            if cur_batch:
                batches.append(cur_batch)
            cur_batch = list(unit)
    if cur_batch:
        batches.append(cur_batch)
    return batches


def _page_has_explicit_active_subpart_ink(target_meta: dict[str, Any], canon_q: str) -> bool:
    """Return True if spatial lines on `target_meta` show active un-crossed-out ink explicitly labeled for `canon_q`."""
    _m, a_tok, r_tok = split_question_hierarchy(canon_q)
    sub_tok = (r_tok or a_tok or "").strip().lower()
    if not sub_tok:
        return False
    label_re = re.compile(
        rf"^\s*(?:[.·•]\s*)?(?:\(\s*{re.escape(sub_tok)}\s*\)|{re.escape(sub_tok)}\s*\))"
        r"(?:\s+|[:.\-=]|(?=[0-9A-Za-z]))",
        re.IGNORECASE,
    )
    cutoff_y = max(0.05, float(target_meta.get("topPrintedCutoffY") or 0.0) - 0.01)
    for ln in target_meta.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        if ln.get("isPrintedQuestion") or ln.get("isCrossedOut"):
            continue
        layer = str(ln.get("ocrLayer") or "").strip().lower()
        if layer in {"printed_question", "margin_boilerplate", "crossed_out"}:
            continue
        if float(ln.get("y") or 0.0) < cutoff_y:
            continue
        txt = str(ln.get("text") or "").strip()
        if not txt or not label_re.match(txt):
            continue
        if _is_likely_printed_question_line(txt) or is_effectively_blank_handwriting(txt):
            continue
        return True
    return False


def _split_dense_batches(
    batches: list[list[dict[str, Any]]],
    subparts_by_main: dict[str, list[str]],
) -> list[list[dict[str, Any]]]:
    """Keep dense (>= 3 rubric sub-parts) or diagram/graphic pages out of mixed multi-question batches, while preserving same-question continuations."""
    out: list[list[dict[str, Any]]] = []
    for batch in batches:
        if len(batch) <= 1:
            out.append(batch)
            continue
        owners = {
            owner
            for m in batch
            if (
                owner := str(
                    m.get("explicitMainQuestion")
                    or m.get("continuedQuestion")
                    or m.get("inferredMainQuestion")
                    or m.get("inferredContinuationQuestion")
                    or ""
                )
            )
        }
        if len(owners) <= 1:
            out.append(batch)
            continue
        is_dense = any(
            bool(m.get("hasVisualGraphics"))
            or len(
                subparts_by_main.get(
                    str(
                        m.get("explicitMainQuestion")
                        or m.get("continuedQuestion")
                        or m.get("inferredMainQuestion")
                        or m.get("inferredContinuationQuestion")
                        or ""
                    ),
                    [],
                )
            )
            >= 3
            for m in batch
        )
        if is_dense:
            for m in batch:
                out.append([m])
        else:
            out.append(batch)
    return out


_OCR_TRANSIENT_TOKENS: tuple[str, ...] = (
    "timeout", "timed out", "502", "503", "504", "429", "unavailable",
    "http2", "http/2", "stream", "connection", "reset", "rate limit", "server_error",
)
_OCR_FATAL_TOKENS: tuple[str, ...] = (
    "api key is not configured", "http 401", "http 403", "insufficient balance", "insufficient_quota",
)


def _call_ocr_with_transient_retry(
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    prompt: str,
    images_bytes: list[bytes],
    parse_json_fn: Callable[[str], dict[str, Any]],
    *,
    max_attempts: int = 3,
) -> tuple[list[dict[str, Any]], bool, dict[str, int]]:
    """Call Stage-0 Multimodal OCR with transient-error backoff (never retries auth/quota errors)."""
    last_exc: Optional[Exception] = None
    agg_usage = {"inputTokens": 0, "outputTokens": 0, "reasoningTokens": 0}
    for attempt in range(1, max(1, max_attempts) + 1):
        try:
            try:
                raw_reply, meta = api_caller(
                    prompt,
                    system_prompt=(
                        "You are GradeForge's Multimodal All-Subject Script, Diagram & Math OCR engine. "
                        "Transcribe only student handwriting and drawn work accurately without fixing student mistakes. Return strictly valid JSON only."
                    ),
                    max_tokens=8192,
                    expect_json=True,
                    reasoning_effort_override="low",
                    images=images_bytes,
                )
            except TypeError:
                raw_reply, meta = api_caller(
                    prompt,
                    system_prompt="Return strictly valid JSON only.",
                    max_tokens=8192,
                    expect_json=True,
                )
            u = (meta or {}).get("usage") or {}
            for uk in agg_usage:
                agg_usage[uk] += int(u.get(uk, 0) or 0)
            segs, p_failed = _parse_or_salvage_ocr_segments(raw_reply, parse_json_fn)
            if p_failed and attempt < max_attempts and not str(raw_reply or "").strip():
                time.sleep(2.0 if attempt == 1 else 5.0)
                continue
            return segs, p_failed, agg_usage
        except Exception as exc:
            last_exc = exc
            low = str(exc).lower()
            is_fatal = any(tok in low for tok in _OCR_FATAL_TOKENS)
            is_transient = any(tok in low for tok in _OCR_TRANSIENT_TOKENS)
            if is_fatal or not is_transient or attempt >= max_attempts:
                raise
            time.sleep(2.0 if attempt == 1 else 5.0)
    if last_exc is not None:
        raise last_exc
    return [], True, agg_usage


def transcribe_handwritten_pages_multimodal(
    *,
    pages_meta: list[dict[str, Any]],
    rubric: list[RubricItem],
    subject: str,
    effort: str,
    api_caller: Callable[..., tuple[str, dict[str, Any]]],
    parse_json_fn: Callable[[str], dict[str, Any]],
    progress_callback: Optional[Callable[[str], None]] = None,
    label: str = "Multimodal Vision OCR",
    scheme_text: str = "",
) -> tuple[dict[str, tuple[str, str]], dict[str, Any]]:
    """
    Run batched Multimodal Vision Handwriting, Diagram, Table & Math Transcription over ONLY active ink pages.
    Populates `page["handwritingSegments"]` with per-subquestion transcriptions + 2D bounding boxes
    and returns `(mapped_answers_by_question, ocr_telemetry)`.
    """
    ink_pages = [
        m
        for m in pages_meta
        if (m.get("hasHandwritingOverlay") or m.get("hasVisualGraphics"))
        and not m.get("isCoverPage")
        and not m.get("isBlankContinuation")
        and m.get("pngBytes")
    ]
    if not ink_pages or not rubric:
        return {}, {
            "invoked": False,
            "pagesTranscribed": 0,
            "calls": 0,
            "failedBatches": 0,
            "explicitlyBlankQuestions": [],
            "crossedOutByQuestion": {},
            "transcribedPages": [],
        }

    from .spatial_page_signals import infer_unnumbered_page_main_questions, page_starts_new_unnumbered_question

    holistic_mode = is_holistic_criterion_rubric(rubric)
    if not holistic_mode:
        infer_unnumbered_page_main_questions(pages_meta, rubric)
    norm_to_canonical = {
        re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", r.questionNumber.lower()): r.questionNumber
        for r in rubric
        if re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", r.questionNumber.lower())
    }
    subparts_by_main: dict[str, list[str]] = {}
    rubric_topic_hints: list[str] = []
    rubric_pages_by_main: dict[str, set[int]] = {}
    rubric_mains_by_page_idx: dict[int, set[str]] = {}
    for r in rubric:
        m_grp = split_question_hierarchy(r.questionNumber)[0]
        if m_grp:
            subparts_by_main.setdefault(m_grp, []).append(r.questionNumber)
            for p_idx in ((r.scoringMeta or {}).get("pageIdxs") or []):
                if isinstance(p_idx, int) and p_idx >= 0:
                    rubric_pages_by_main.setdefault(m_grp, set()).add(p_idx)
                    rubric_mains_by_page_idx.setdefault(p_idx, set()).add(m_grp)
        topic_snip = re.sub(r"\s+", " ", f"{r.questionStem or ''} | {r.criteria or ''}").strip()[:110]
        rubric_topic_hints.append(f"- Q{r.questionNumber} ({r.maxQuestionMarks:g}m): {topic_snip}")
    valid_q_list = ["HOLISTIC"] if holistic_mode else [r.questionNumber for r in rubric]
    combined_scheme_hint = scheme_text or "\n".join(r.criteria[:250] for r in rubric[:16])
    domain_ocr_rules = _subject_ocr_guidance(subject, combined_scheme_hint)

    batch_size = max(1, min(3, env_int("GRADEFORGE_VISION_OCR_BATCH_PAGES", 2)))
    batches = _split_dense_batches(_group_ink_pages_by_main_question(ink_pages, batch_size), subparts_by_main)

    per_question_chunks: dict[str, list[str]] = {}
    explicitly_blank_questions: list[str] = []
    crossed_out_by_question: dict[str, list[str]] = {}
    transcribed_page_numbers: set[int] = set()
    total_in = 0
    total_out = 0
    total_reas = 0
    total_elapsed = 0.0
    calls_made = 0
    failed_batches = 0

    for b_idx, batch in enumerate(batches, start=1):
        page_nums = [int(m.get("pageNumber") or (idx + 1)) for idx, m in enumerate(batch)]
        emit_progress(
            progress_callback,
            f"{label}: Reading handwriting, diagrams & layout on page(s) {', '.join(map(str, page_nums))} ({b_idx}/{len(batches)})...",
        )

        from .ocr_enhance import crop_upscaled_compound_fraction_png

        images_bytes = [prepare_page_image_for_vision_ocr(m["pngBytes"]) for m in batch]
        page_descriptors: list[str] = []
        relevant_mains: set[str] = set()
        batch_carry_main: Optional[int] = None
        batch_has_unnumbered_page = False
        for img_idx, m in enumerate(batch, start=1):
            pno = int(m.get("pageNumber") or img_idx)
            main_q = m.get("explicitMainQuestion")
            if main_q is not None and subparts_by_main and str(int(main_q)) not in subparts_by_main:
                p_mains = sorted(rubric_mains_by_page_idx.get(int(m.get("pageNumber") or img_idx) - 1, set()), key=lambda x: int(x) if x.isdigit() else 999)
                main_q = int(p_mains[-1]) if p_mains and p_mains[-1].isdigit() else None
            cont_q = m.get("continuedQuestion")
            inf_main = m.get("inferredMainQuestion")
            inf_cont = m.get("inferredContinuationQuestion")
            starts_new_unnum = (main_q is None and cont_q is None and page_starts_new_unnumbered_question(m))
            if main_q is None and cont_q is None:
                batch_has_unnumbered_page = True
                if inf_cont is not None:
                    cont_q = inf_cont
                elif not starts_new_unnum and inf_main is None and batch_carry_main is not None:
                    cont_q = batch_carry_main
                elif starts_new_unnum:
                    batch_carry_main = int(inf_main) if inf_main is not None else None
            cut_y = float(m.get("topPrintedCutoffY") or 0.0)
            q_hint = main_q if main_q is not None else (cont_q if cont_q is not None else inf_main)
            if q_hint is not None:
                relevant_mains.add(str(q_hint))
                try:
                    batch_carry_main = int(q_hint)
                except (TypeError, ValueError):
                    pass
            desc = f"Image {img_idx} -> Page {pno}"
            if cont_q is not None:
                sub_hint_list = subparts_by_main.get(str(cont_q), [])
                sub_hint_str = f"; check for remaining sub-parts {', '.join(sub_hint_list)}" if sub_hint_list else ""
                desc += (
                    f" ('Question {cont_q} continued' / overflow continuation sheet — may have NO printed question header; "
                    f"map relative labels like b), c), d) to Question {cont_q}{sub_hint_str}; "
                    f"student writing starts below y={int(cut_y * 1000)}/1000)"
                )
            elif main_q is not None and cut_y > 0.05:
                sub_hint_list = subparts_by_main.get(str(main_q), [])
                sub_hint_str = f"; expected sub-parts: {', '.join(sub_hint_list)}" if sub_hint_list else ""
                desc += (
                    f" (Question {main_q}{sub_hint_str}; typeset printed prompts occupy the top/left area down to y≈{int(cut_y * 1000)}/1000 "
                    f"— DO NOT transcribe typeset printed question text, but DO transcribe all freehand student handwriting both below "
                    f"y={int(cut_y * 1000)}/1000 AND written in open right-hand margins / beside figures or printed sub-parts above y={int(cut_y * 1000)}/1000!)"
                )
            elif main_q is not None:
                sub_hint_list = subparts_by_main.get(str(main_q), [])
                sub_hint_str = f"; expected sub-parts: {', '.join(sub_hint_list)}" if sub_hint_list else ""
                desc += f" (Starts at Question {main_q}{sub_hint_str}; check full page for interleaved sub-parts)"
            elif inf_main is not None:
                cut_note = f"; printed stem occupies y=0..{int(cut_y * 1000)}/1000" if cut_y > 0.05 else ""
                desc += f" (Unnumbered homework/exam problem matching Question {inf_main} by topic{cut_note} — verify printed stem/equations against the rubric topics below and map sub-parts (a),(b),(c)... to the exact matching Question ID!)"
            elif starts_new_unnum:
                desc += " (Unnumbered new question page — match the printed stem/equations on this page to the exact rubric Question ID below; do NOT carry over an earlier page's question number!)"
            if m.get("crossedOutBoxes"):
                desc += f" [NOTE: Pale veiled X-masked boxes on Page {pno} are CROSSED-OUT rough work — completely IGNORE them!]"
            page_descriptors.append(desc)

        # Attach high-res 2.6x close-up crops for any detected 4-tier compound ("fraction-over-fraction") math zones
        from .chem_graphics import prepare_high_clarity_graphic_crop

        for m in batch:
            pno = int(m.get("pageNumber") or 1)
            raw_src = m.get("rawPngBytes") or m.get("pngBytes") or b""
            for roi in (m.get("compoundFractionRois") or [])[:2]:
                zoom_png = crop_upscaled_compound_fraction_png(raw_src, roi)
                if zoom_png:
                    images_bytes.append(zoom_png)
                    y_permil = int(round(float(roi.get("majorBarY", roi.get("y", 0.5))) * 1000))
                    page_descriptors.append(
                        f"Image {len(images_bytes)} -> High-Resolution 2.6x Close-Up of Stacked Compound Fraction on Page {pno} "
                        f"(around y={y_permil}/1000): read all 4 stacked numerator/denominator tiers carefully as `\\frac{{\\frac{{a}}{{b}}}}{{\\frac{{c}}{{d}}}}` and check for `tan^-1`!"
                    )
            for gz in (m.get("graphicZoneZooms") or [])[:2]:
                gz_bytes = gz.get("pngBytes")
                if gz_bytes:
                    crisp_gz = prepare_high_clarity_graphic_crop(gz_bytes)
                    images_bytes.append(crisp_gz)
                    q_lbl = str(gz.get("questionNumber") or "")
                    topo_hint = f" [{gz['topologySummary']}]" if gz.get("topologySummary") else ""
                    page_descriptors.append(
                        f"Image {len(images_bytes)} -> High-Clarity Close-Up of Student Drawn Structure/Diagram for Q{q_lbl} on Page {pno}{topo_hint}: "
                        f"trace every skeletal vertex/bend, double bond `C=O`, heteroatom loop `O`, curly arrow, dipole, or plotted curve carefully!"
                    )

        priority_qs = [
            r.questionNumber
            for r in rubric
            if split_question_hierarchy(r.questionNumber)[0] in relevant_mains
        ] or valid_q_list
        rubric_topic_section = (
            "\nRubric Question Topics (use to identify unnumbered homework questions where only `(a)`, `(b)`, `(c)` are printed):\n"
            + "\n".join(rubric_topic_hints[:32])
            if (batch_has_unnumbered_page and not holistic_mode)
            else ""
        )

        holistic_note = (
            "\nHOLISTIC SUBMISSION MODE: This work is graded across holistic/analytic rubric criteria rather than separate numbered sub-questions. "
            "Transcribe ALL active un-crossed-out student writing across the page in natural reading order under `\"questionNumber\": \"HOLISTIC\"`.\n"
            if holistic_mode
            else ""
        )
        prompt = f"""
You are a forensic STEM & Mathematics Exam Script Transcriber (Universal Paper, Homework, Essay & Lab) inspecting {len(batch)} student page image(s) for {subject}.

Attached Images (in exact order):
{chr(10).join(f"- {d}" for d in page_descriptors)}

Expected Sub-Question IDs for these pages: {json.dumps(["HOLISTIC"] if holistic_mode else priority_qs)}
(Full paper rubric question IDs if needed: {json.dumps(valid_q_list)}){rubric_topic_section}{holistic_note}

CRITICAL TRANSCRIPTION RULES (ALL FORMATS & WORK TYPES — OFFICIAL EXAMS, HOMEWORK, NOTEBOOKS, TABLETS, ESSAYS, LABS, CODE):
1. STUDENT WORK ONLY — UNIVERSAL PAPER & NOTEBOOK ADAPTATION:
   - On official printed exam booklets (Edexcel, CAIE, AQA, OCR, IB, AP, Gaokao answer cards) or printed worksheets: ignore all typeset printed question stems, given data/code/SQL snippets, pre-printed table example cells, and 'Show that...' target formulas.
   - On plain/lined/grid notebook sheets or iPad tablet exports (GoodNotes/Notability) without printed stems: use the student's own handwritten headers (`1)`, `Problem 1`, `1.1`, `Ex 2`, `第17题`, `解：（1）`) to map each block to its matching rubric ID, and transcribe 100% of their active un-crossed-out derivation, prose, essay, or code!
2. STRICT CROSSED-OUT / STRUCK-THROUGH / SCRIBBLED-OUT EXCLUSION (NEVER TRANSCRIBE AS ANSWER):
   - Carefully inspect every line, equation, term, column, diagram node, table cell, tick-box, and matching line for student cancellation strokes:
     a) Single or multiple horizontal/slightly-tilted pen lines drawn THROUGH the middle of words, numbers, `=` signs, or equations (`~~Normal: -1/(9x^-2) = -1/9 x^2~~`). (Distinguish strikethroughs that slice across characters/operators from valid fraction bars between numerator & denominator, square-root radical bars `√`, and emphasis underlines below text!)
     b) Diagonal slashes (`/` or `\\`), large `X` crosses, or multi-line strokes cancelling an entire rough attempt, column, block, or diagram.
     c) Dense scribbles, zig-zags, or ink scratch-outs (`~~400~~`, `~~Compiler~~`, `~~So~~`).
     d) Cancelled rough attempts followed by redirection arrows (`↙`, `↓`, `->`) or a rewritten sub-question label (`a)`, `b)`) lower on the page or in another column.
   - CRITICAL B&W / MONOCHROME TEACHER CHECKMARK (`✓`) DISTINCTION: In monochrome, grayscale, or photocopied scans, teachers often draw a **large sweeping checkmark / tick (`✓` — a short downward hook on the left turning into a long upward-right diagonal stroke spanning multiple lines)** across a correct solution. NEVER classify a sweeping `✓` tick as a student strikethrough or cancellation! ALWAYS transcribe 100% of the student's active handwritten work underneath a teacher checkmark (`✓`), and NEVER list it in `"crossedOutText"` or omit it. Only exclude work when the student genuinely drew horizontal strikethrough line(s) slicing across characters/equations, dense scribbles/scratch-outs, or an explicit `X` across a block.
   - First list any readable cancelled/struck-through text in `"crossedOutText": ["..."]` (and optional bounding boxes in `"crossedOutBoxes": [[ymin, xmin, ymax, xmax]]`).
   - Then COMPLETELY OMIT 100% of crossed-out / struck-through / scribbled-out work from `"transcription"` — EVEN IF NO REPLACEMENT WAS WRITTEN!
   - If ALL student work for a sub-question is crossed out (leaving zero un-crossed-out work), set `"isBlank": true` and `"transcription": ""`.
   - Set `"box_2d"` to tightly enclose ONLY the active un-crossed-out student work (never spanning crossed-out blocks).
3. INTERLEAVED BOXES, TWO-COLUMN WORK, CONTINUATION PAGES & MESSY LABELS:
   - Handle both interleaved write-on booklets (where student answers appear on dotted/ruled lines directly under each printed `(a)`, `(b)`, `(i)`, `(ii)`) AND top-grouped booklets (where `(a)`, `(b)`, `(c)` are written below, sometimes side-by-side in LEFT and RIGHT columns or across `'Question N continued'` pages).
   - Decode messy cursive labels (`ca:`/`(a)`, `cb:`/`db:`/`(b)`, `cc:`/`(c)`, `(1)`/`(li)`/`(Ili)` for `(i)`/`(ii)`/`(iii)`).
   - Inspect the ENTIRE height and both columns of every page so NO answered sub-question is merged into an earlier sub-question! NEVER merge `(b)` or `(c)` into `(a)`; only combine `(a)(i)`+`(a)(ii)` into `"7(A)"` when `"7(A)"` is the exact rubric ID. Include un-cancelled margin/caret (`^` / `*`) insertions in intended reading order.
4. GRAPHICS, TABLES, FLOWCHARTS, CHARTS & DIAGRAMS:
   - TABLES (Fill-in, Truth, Trace, Data/Tally Tables, Accounting Ledgers, Punnett Squares): Output `[Table] Headers: Col1 | Col2 | ... || Row 1: val1 | val2 | ∅ || ...` preserving exact column alignment (`∅` for cells left blank or crossed out). For partially pre-printed tables, distinguish student-entered cells (`[Table Cell] (Row, Col) = value`) from pre-printed example rows!
   - FLOWCHARTS & PROCESS FLOWS: Output `[Flowchart]: N1[Oval: "Start"] -> N2[Parallelogram: "INPUT X"] -> N3[Diamond: "X > 0?"] ; N3 --(Yes)--> N4[Rectangle: "Count <- Count + 1"] -> N2 ; N3 --(No)--> N5[Oval: "Stop"]`. Record exact box shapes (`Oval`, `Parallelogram`, `Rectangle`, `Diamond`, `Subroutine`), exact un-crossed-out student text inside boxes (including filled `A`/`B`/`1`/`2` boxes), exact arrow directions (`->` vs undirected `--`), and explicit `Yes`/`No`/`True`/`False` branch labels (or note `[unlabeled branch]`).
   - CHARTS & PLOTTED GRAPHS (Line/Curve Graphs, Bar Charts, Histograms, Pie Charts, Scatter Plots, Best-Fit Lines, Box Plots, Supply/Demand & Kinematics Graphs): Output `[Chart/Graph]: type=<line|curve|bar|histogram|scatter|pie|box-plot|econ-shift>, axes=(x="<label+unit, scale>", y="<label+unit, scale>"), points/bars=[...], curve/trend="<smooth curve / ruled best-fit / shifts / equilibria / shaded area>"`.
   - STRUCTURED DIAGRAMS: Describe `[Logic Circuit]` (exact gate shapes `AND`/`OR`/`NOT`/`NAND`/`NOR`/`XOR`, inversion bubbles & wire connections), `[Tree/Venn Diagram]` (branches/probabilities/regions), `[State/ERD Diagram]` (transitions/crow's-foot cardinality `1:1`/`1:M`), `[Structure/Mechanism]` (displayed/skeletal bonds & curly-arrow endpoints), and `[Labeled Diagram]` (`[Label Line] <Letter/Pointer> -> <Target feature touched>: "<Student label>"`).
   - MATCHING LINES & TICK-BOXES: Output `[Matching Lines]: "<Left Item>" -> "<Right Item>"` (ignore crossed-out lines; note extra active lines from one item; if NO active lines drawn, `"isBlank": true`). For tick-boxes/circled MCQs, output `[Selected]: "<Option>"` (omit crossed-out ticks/circles).
5. ZERO AUTO-CORRECTION, RIGHT-MARGIN DIGIT FIDELITY & EXAMINER RED-INK EXCLUSION:
   - NEVER fix arithmetic errors, wrong units, invalid code/SQL syntax, missing flowchart arrows/labels, or omitted algebraic/exponential factors! For example, if a student writes `+ 2/39` at the end of `y = CF + PI` without writing `e^(5x)`, transcribe `+ 2/39` literally—NEVER auto-complete `e^(5x)`. If a student writes `3x(4x+7)^(1/2)` instead of `3x^2(4x+7)^(1/2)`, or `x(4x+7)^(3/2)` instead of `x^3(4x+7)^(1/2)`, or `10^(0.35t)+10^2` instead of `×`, or `(1/20, -61/8)` instead of `(2, 7)`, transcribe the EXACT wrong symbols verbatim!
   - MULTI-COLUMN STRIKETHROUGH ISOLATION: A cross/X or slash over a LEFT column NEVER invalidates uncrossed working written in the RIGHT column or underneath it—always transcribe ALL uncrossed columns and bottom margins verbatim!
   - Read every digit of multi-decimal roots and fractions all the way to the right-hand margin (`0.199`, `1.082`, `8.464`, `435/64` vs `405/64`), and capture both columns of side-by-side 2-column working (`Q4(b)`, `Q5(b)`) completely (omitting any crossed-out column).
   - Ignore any teacher/examiner grading marks—whether red-pen OR monochrome/grayscale (`✓` sweeping ticks spanning multiple lines, `✗`, circled errors, marginal deductions `-1`, `-2`, `-5`, `<- 2`, cover total `66`, or margin annotations)—if present, and transcribe 100% of the candidate's own active ink underneath them!
   - If a sub-question answer space is empty (or only has a bare label like `(c):`, `?`, or crossed-out ink), set `"isBlank": true` and `"transcription": ""`.
6. SUBJECT-SPECIFIC GUIDANCE:
{domain_ocr_rules}
7. 2D BOUNDING BOX (`box_2d`) & GRAPHIC TYPE:
   - Provide `"box_2d": [ymin, xmin, ymax, xmax]` as integers from 0 to 1000 tightly enclosing ONLY that sub-question's active un-crossed-out handwritten text/graphic/table/flowchart/chart on that page (for drawn chemical structures/diagrams, enclose the ENTIRE drawn molecule from leftmost terminal bond to rightmost terminal bond and topmost `=O`/peak to bottommost atom!), strictly excluding the printed question prompt AND crossed-out blocks.
   - Provide `"graphicType": "none | table | flowchart | chart | diagram | matching | selection"` (`"diagram"` for chemical structures/mechanisms).

Return valid JSON ONLY matching this exact schema (properly escaping any inner double quotes `"` with `\\"`):
{{
  "segments": [
    {{
      "page": {page_nums[0]},
      "questionNumber": "{priority_qs[0] if priority_qs else '1(A)'}",
      "column": "full | left | right",
      "graphicType": "none | table | flowchart | chart | diagram | matching | selection",
      "isBlank": false,
      "box_2d": [360, 50, 620, 920],
      "crossedOutText": ["optional exact crossed-out / struck-through text ignored below"],
      "crossedOutBoxes": [[365, 55, 420, 480]],
      "transcription": "exact ACTIVE un-crossed-out student handwritten prose, math, code, [Table], [Flowchart], [Chart/Graph], or [Diagram] description"
    }}
  ]
}}
""".strip()

        started = time.perf_counter()
        raw_segs: list[dict[str, Any]] = []
        parse_failed = False
        try:
            raw_segs, parse_failed, u_tot = _call_ocr_with_transient_retry(
                api_caller, prompt, images_bytes, parse_json_fn, max_attempts=3
            )
            total_elapsed += time.perf_counter() - started
            calls_made += 1
            total_in += u_tot["inputTokens"]
            total_out += u_tot["outputTokens"]
            total_reas += u_tot["reasoningTokens"]
        except Exception as exc:
            total_elapsed += time.perf_counter() - started
            if len(batch) >= 2 and not any(t in str(exc).lower() for t in _OCR_FATAL_TOKENS):
                log(f"Multimodal handwriting OCR batch {b_idx} hit error ({exc}); splitting into 1-page retries...", "WARNING")
                split_ok_any = False
                for sp_i, sp_m in enumerate(batch):
                    sp_no = int(sp_m.get("pageNumber") or page_nums[sp_i])
                    sp_img = [images_bytes[sp_i]] if sp_i < len(images_bytes) else []
                    if not sp_img:
                        continue
                    sp_prompt = f"{prompt}\n\nRETRY NOTE: Transcribe ONLY Page {sp_no} from the single attached image and return valid JSON."
                    try:
                        sp_segs, sp_fail, sp_u = _call_ocr_with_transient_retry(
                            api_caller, sp_prompt, sp_img, parse_json_fn, max_attempts=2
                        )
                        calls_made += 1
                        total_in += sp_u["inputTokens"]
                        total_out += sp_u["outputTokens"]
                        total_reas += sp_u["reasoningTokens"]
                        if not sp_fail:
                            split_ok_any = True
                            for s_obj in sp_segs:
                                if isinstance(s_obj, dict):
                                    s_obj["page"] = sp_no
                            raw_segs.extend(sp_segs)
                            transcribed_page_numbers.add(sp_no)
                    except Exception as sp_exc:
                        log(f"Multimodal handwriting OCR 1-page retry p{sp_no} skipped: {sp_exc}", "WARNING")
                if not split_ok_any:
                    failed_batches += 1
                    continue
                parse_failed = False
            else:
                failed_batches += 1
                log(f"Multimodal handwriting OCR batch {b_idx} skipped after error: {exc}", "WARNING")
                continue

        if parse_failed:
            failed_batches += 1
            log(f"Multimodal handwriting OCR batch {b_idx} JSON could not be salvaged.", "WARNING")
            continue
        for pn in page_nums:
            if pn > 0:
                transcribed_page_numbers.add(int(pn))
        if not raw_segs:
            continue

        by_pnum = {int(m.get("pageNumber") or 0): m for m in batch}
        running_seg_main_hint: Optional[int] = None
        prev_seg_page: Optional[int] = None
        for seg in raw_segs:
            if not isinstance(seg, dict):
                continue
            raw_p = seg.get("page")
            try:
                p_int = int(raw_p)
            except (TypeError, ValueError):
                p_int = page_nums[0]
            if p_int not in by_pnum:
                if 1 <= p_int <= len(batch):
                    p_int = int(batch[p_int - 1].get("pageNumber") or page_nums[0])
                else:
                    p_int = page_nums[0]

            target_meta = by_pnum.get(p_int, batch[0])
            exp_q_meta = target_meta.get("explicitMainQuestion")
            if exp_q_meta is not None and subparts_by_main and str(int(exp_q_meta)) not in subparts_by_main:
                p_mains_m = sorted(rubric_mains_by_page_idx.get(p_int - 1, set()), key=lambda x: int(x) if x.isdigit() else 999)
                exp_q_meta = int(p_mains_m[-1]) if p_mains_m and p_mains_m[-1].isdigit() else None
            p_hint = (
                exp_q_meta
                or target_meta.get("continuedQuestion")
                or target_meta.get("inferredMainQuestion")
                or target_meta.get("inferredContinuationQuestion")
            )
            if prev_seg_page is not None and p_int != prev_seg_page and p_hint is None and page_starts_new_unnumbered_question(target_meta):
                running_seg_main_hint = None
            prev_seg_page = p_int
            eff_p_hint: Optional[int] = None
            if p_hint is not None:
                try:
                    eff_p_hint = int(p_hint)
                    running_seg_main_hint = eff_p_hint
                except (TypeError, ValueError):
                    eff_p_hint = running_seg_main_hint
            else:
                eff_p_hint = running_seg_main_hint
            canon_q = (
                "HOLISTIC"
                if holistic_mode
                else _resolve_rubric_question_label(
                    str(seg.get("questionNumber") or ""),
                    norm_to_canonical=norm_to_canonical,
                    page_main_hint=eff_p_hint,
                )
            )
            if not canon_q:
                if holistic_mode:
                    canon_q = "HOLISTIC"
                else:
                    continue
            resolved_main_tok = split_question_hierarchy(canon_q)[0]
            if resolved_main_tok and resolved_main_tok.isdigit():
                running_seg_main_hint = int(resolved_main_tok)

            raw_trans = str(seg.get("transcription") or "").strip()
            trans, inline_crossed = strip_crossed_out_text_markup(raw_trans)
            raw_ct = seg.get("crossedOutText")
            if isinstance(raw_ct, str):
                ct_items = [raw_ct] if raw_ct.strip() else []
            elif isinstance(raw_ct, (list, tuple)):
                ct_items = [str(x).strip() for x in raw_ct if str(x).strip()]
            else:
                ct_items = []
            seg_crossed = list(dict.fromkeys([*ct_items, *inline_crossed]))
            raw_cboxes = seg.get("crossedOutBoxes")
            saw_valid_cbox = False
            kept_true_cboxes = 0
            if isinstance(raw_cboxes, (list, tuple)):
                _chk_rgb = None
                _png_raw = target_meta.get("rawPngBytes") or target_meta.get("pngBytes")
                if _png_raw:
                    try:
                        from PIL import Image as _PILImg
                        with _PILImg.open(io.BytesIO(_png_raw)) as _im_c:
                            _chk_rgb = _im_c.convert("RGB")
                    except Exception:
                        _chk_rgb = None
                for cb in raw_cboxes:
                    if isinstance(cb, (list, tuple)) and len(cb) >= 4:
                        saw_valid_cbox = True
                        norm_cb = _normalize_box_2d(
                            cb,
                            top_printed_cutoff_y=float(target_meta.get("topPrintedCutoffY") or 0.0),
                        )
                        if _chk_rgb is not None:
                            from .stroke_classifier import classify_stroke_zone

                            z_xyxy = (norm_cb[0], norm_cb[1], min(1.0, norm_cb[0] + norm_cb[2]), min(1.0, norm_cb[1] + norm_cb[3]))
                            sc_res = classify_stroke_zone(_chk_rgb, z_xyxy, top_printed_cutoff_y=float(target_meta.get("topPrintedCutoffY") or 0.0))
                            if sc_res.get("label") != "true_student_crossout":
                                target_meta.setdefault("teacherCheckmarkBoxes", []).append(z_xyxy)
                                continue
                        kept_true_cboxes += 1
                        target_meta.setdefault("crossedOutBoxes", []).append(norm_cb)

            # Never let a Stage-0 VLM hallucinated cross-out over a teacher checkmark (✓) or diagram poison crossedOutSnippets!
            # Only suppress when active student text was transcribed AND every valid box was classified as checkmark/diagram (never on blank wholly-crossed-out blocks).
            if (
                saw_valid_cbox
                and kept_true_cboxes == 0
                and not bool(seg.get("isBlank"))
                and not is_effectively_blank_handwriting(trans)
            ):
                seg_crossed = []

            if seg_crossed:
                existing_meta_x = target_meta.setdefault("crossedOutSnippets", [])
                for sx in seg_crossed:
                    if sx not in existing_meta_x:
                        existing_meta_x.append(sx)
                q_x_list = crossed_out_by_question.setdefault(canon_q, [])
                for sx in seg_crossed:
                    if sx not in q_x_list:
                        q_x_list.append(sx)

            if bool(seg.get("isBlank")) or is_effectively_blank_handwriting(trans):
                # v6.0.0: never flag a sub-question explicitly blank if its main question spans multiple pages or has an unheaded inked continuation sheet
                main_tok_bl = split_question_hierarchy(canon_q)[0]
                has_multipage_same_main = sum(
                    1
                    for _bm in ink_pages
                    if str(_bm.get("explicitMainQuestion") or _bm.get("continuedQuestion") or _bm.get("inferredMainQuestion") or _bm.get("inferredContinuationQuestion") or "") == main_tok_bl
                ) >= 2 if main_tok_bl else False
                has_active_ink = (
                    has_multipage_same_main
                    or (
                        not seg_crossed
                        and canon_q not in crossed_out_by_question
                        and not target_meta.get("crossedOutBoxes")
                        and _page_has_explicit_active_subpart_ink(target_meta, canon_q)
                    )
                )
                if not has_active_ink and canon_q not in explicitly_blank_questions:
                    explicitly_blank_questions.append(canon_q)
                continue

            col_hint = str(seg.get("column") or "").strip().lower()
            g_type = infer_graphic_type_from_transcription(trans, str(seg.get("graphicType") or ""))
            norm_box = _normalize_box_2d(
                seg.get("box_2d"),
                top_printed_cutoff_y=float(target_meta.get("topPrintedCutoffY") or 0.0),
                column_hint=col_hint if col_hint in {"left", "right"} else "",
            )
            seg_record = {
                "page": p_int,
                "questionNumber": canon_q,
                "column": col_hint or "full",
                "graphicType": g_type,
                "normBox": norm_box,
                "transcription": trans,
            }
            if seg_crossed:
                seg_record["crossedOutText"] = seg_crossed
            target_meta.setdefault("handwritingSegments", []).append(seg_record)
            target_meta.setdefault("transcribedQuestions", [])
            if canon_q not in target_meta["transcribedQuestions"]:
                target_meta["transcribedQuestions"].append(canon_q)
            per_question_chunks.setdefault(canon_q, []).append(trans)

    if holistic_mode and per_question_chunks:
        full_holistic_blob = "\n\n".join(
            "\n".join(chunks).strip()
            for chunks in per_question_chunks.values()
            if "\n".join(chunks).strip()
        ).strip()[:5200]
        mapped_out = (
            {r.questionNumber: (full_holistic_blob, "holistic-full-submission") for r in rubric}
            if full_holistic_blob
            else {}
        )
        explicitly_blank_questions = [] if full_holistic_blob else [r.questionNumber for r in rubric]
    else:
        mapped_out = {
            q_key: ("\n".join(chunks).strip()[:4200], "multimodal-handwriting-ocr")
            for q_key, chunks in per_question_chunks.items()
            if "\n".join(chunks).strip()
        }
        mapped_norm_keys = {
            re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", qk.lower())
            for qk in mapped_out
        }
        explicitly_blank_questions = [
            q
            for q in explicitly_blank_questions
            if q not in mapped_out
            and re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", q.lower()) not in mapped_norm_keys
        ]
    telemetry = {
        "invoked": calls_made > 0 and (bool(mapped_out) or bool(explicitly_blank_questions) or bool(crossed_out_by_question)),
        "pagesTranscribed": len(ink_pages),
        "transcribedPages": sorted(transcribed_page_numbers),
        "questionsTranscribed": list(mapped_out.keys()),
        "explicitlyBlankQuestions": explicitly_blank_questions,
        "crossedOutByQuestion": crossed_out_by_question,
        "failedBatches": failed_batches,
        "calls": calls_made,
        "elapsedSeconds": round(total_elapsed, 2),
        "usage": {
            "inputTokens": total_in,
            "outputTokens": total_out,
            "reasoningTokens": total_reas,
        },
    }
    if mapped_out:
        log(
            f"Multimodal handwriting OCR transcribed {len(mapped_out)} sub-question(s) across {len(ink_pages)} ink page(s) "
            f"({failed_batches} failed batch(es)) in {total_elapsed:.1f}s."
        )
    return mapped_out, telemetry
