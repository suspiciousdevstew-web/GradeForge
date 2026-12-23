# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Layer 3: Deterministic SymPy Mathematical Oracle & Chief-Examiner Rubric Gates.

1) `verify_mathematical_equivalence`: parses normalized student & mark-scheme math
   (implicit multiplication `3n^2 -> 3*n**2`, LaTeX `\\frac`, `\\sqrt`, `\\pi`, `\\ln`,
   complex `i`, tuples `(-8/3, -24)`, sets `{7, 9}`, and `sp.Matrix` + inverses), checks
   exact symbolic equivalence within `150 ms`, and falls back to `5` deterministic
   complex/real sample points in `[1.7, 4.3]` (`tol = 1e-5`).
2) `enforce_show_working_gate`: enforces `"must show all stages of your working"` /
   `"Solutions relying entirely on calculator technology are not acceptable"`.
3) `enforce_show_that_conclusion_gate`: enforces explicit minimal conclusion on 1–2 mark
   `"Show that"` items using Edexcel's double-jeopardy rule (at most once per parent Q).
4) `enforce_cso_proof_gate`: detects false intermediate algebraic/divisibility claims on
   induction & `A1*` / `A1 cso` proof marks and withholds the final `A1 cso` mark.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

import sympy as sp
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

from .schemas import PointDecision


_SYMPY_TRANSFORMATIONS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,
)

_MONTE_CARLO_SAMPLE_POINTS: tuple[float, ...] = (1.73, 2.19, 2.81, 3.47, 4.13)

_SAFE_SYMPY_LOCALS: dict[str, Any] = {
    "pi": sp.pi,
    "π": sp.pi,
    "e": sp.E,
    "E": sp.E,
    "i": sp.I,
    "I": sp.I,
    "ln": sp.log,
    "log": sp.log,
    "sqrt": sp.sqrt,
    "sin": sp.sin,
    "cos": sp.cos,
    "tan": sp.tan,
    "sec": sp.sec,
    "csc": sp.csc,
    "cosec": sp.csc,
    "cot": sp.cot,
    "asin": sp.asin,
    "arcsin": sp.asin,
    "acos": sp.acos,
    "arccos": sp.acos,
    "atan": sp.atan,
    "arctan": sp.atan,
    "sinh": sp.sinh,
    "cosh": sp.cosh,
    "tanh": sp.tanh,
    "abs": sp.Abs,
    "Abs": sp.Abs,
    "theta": sp.Symbol("theta"),
    "x": sp.Symbol("x"),
    "y": sp.Symbol("y"),
    "z": sp.Symbol("z"),
    "t": sp.Symbol("t"),
    "k": sp.Symbol("k"),
    "n": sp.Symbol("n"),
    "m": sp.Symbol("m"),
    "a": sp.Symbol("a"),
    "b": sp.Symbol("b"),
    "c": sp.Symbol("c"),
    "r": sp.Symbol("r"),
}

_SAFE_SYMPY_GLOBALS: dict[str, Any] = {
    "__builtins__": {},
    "Symbol": sp.Symbol,
    "Integer": sp.Integer,
    "Float": sp.Float,
    "Rational": sp.Rational,
    "Function": sp.Function,
    "Add": sp.Add,
    "Mul": sp.Mul,
    "Pow": sp.Pow,
    "Tuple": sp.Tuple,
    "Matrix": sp.Matrix,
    "FiniteSet": sp.FiniteSet,
    "exp": sp.exp,
    "log": sp.log,
    "sqrt": sp.sqrt,
    "sin": sp.sin,
    "cos": sp.cos,
    "tan": sp.tan,
    "sec": sp.sec,
    "csc": sp.csc,
    "cot": sp.cot,
    "asin": sp.asin,
    "acos": sp.acos,
    "atan": sp.atan,
    "sinh": sp.sinh,
    "cosh": sp.cosh,
    "tanh": sp.tanh,
    "Abs": sp.Abs,
    "pi": sp.pi,
    "E": sp.E,
    "I": sp.I,
    "oo": sp.oo,
    "zoo": sp.zoo,
    "nan": sp.nan,
}


@dataclass
class SympyEquivalenceResult:
    parsed_ok: bool
    equivalent: Optional[bool]
    method: str  # "exact_symbolic" | "monte_carlo" | "tuple" | "set" | "matrix" | "unparsed"
    student_normalized: str = ""
    target_normalized: str = ""
    difference_summary: str = ""


def _replace_latex_command_args(s: str, cmd: str, num_args: int, formatter: Any) -> str:
    r"""Recursively expand `\frac{a}{b}`, `\sqrt{a}`, `\sqrt[n]{a}` cleanly even with nested braces."""
    token = f"\\{cmd}"
    out = s
    while token in out:
        idx = out.find(token)
        pos = idx + len(token)
        # Optional [...] argument (for \sqrt[n]{x})
        opt_arg: Optional[str] = None
        while pos < len(out) and out[pos].isspace():
            pos += 1
        if cmd == "sqrt" and pos < len(out) and out[pos] == "[":
            end_b = out.find("]", pos + 1)
            if end_b != -1:
                opt_arg = out[pos + 1 : end_b]
                pos = end_b + 1
        args: list[str] = []
        ok = True
        for _ in range(num_args):
            while pos < len(out) and out[pos].isspace():
                pos += 1
            if pos >= len(out) or out[pos] != "{":
                ok = False
                break
            depth = 0
            start_a = pos + 1
            while pos < len(out):
                if out[pos] == "{":
                    depth += 1
                elif out[pos] == "}":
                    depth -= 1
                    if depth == 0:
                        args.append(out[start_a:pos])
                        pos += 1
                        break
                pos += 1
            else:
                ok = False
                break
        if not ok or len(args) != num_args:
            break
        replacement = formatter(*args, opt_arg) if cmd == "sqrt" else formatter(*args)
        out = out[:idx] + replacement + out[pos:]
    return out


def _strip_mark_scheme_role_and_notes(raw: str) -> str:
    """Strip rubric role prefixes and trailing examiner commentary ('or eg ...', 'but not ...', 'Condone ...')."""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(
        r"^(?:\[[A-Za-z0-9*_]+\]\s*|(?:(?:d{1,2}M|M|A|B|R|E|C|SC)[1-9](?:ft|F|cao|cso|oe|\*)?)\s*[:\-]\s*"
        r"|(?:Method(?:/working)?|Accuracy(?:\s+target\s*\d+)?|Accurate\s+result)\s+for:\s*)",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(
        r"(?i)\s+(?:or\s+e\.?g\.?|but\s+not|condone|do\s+not\s+(?:accept|allow)|reject|accept|allow)\b.*$",
        "",
        s,
    ).strip(" ;,.")
    return s


def _strip_leading_assignment(raw: str) -> str:
    txt = _strip_mark_scheme_role_and_notes(raw)
    # Strip leading sub-question labels, 'both' quantifier, or conclusion markers ('a) ', '(i) ', '∴ ', 'therefore ')
    txt = re.sub(
        r"^(?:(?:\([a-hivx1-4]{1,4}\)|[a-h]\))\s*)*(?:∴|\b(?:therefore|hence|thus|so|both)\b)?\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    # Strip named geometric point label before a coordinate tuple: 'A(0, 7)', 'A (0, 7)', 'B => (9/k, -2)', 'P = (-2, 10)'
    m_pt = re.match(
        r"^[A-Z]\s*(?:[:=]|=>|->|⇒|→)?\s*(\(\s*[^(),]+\s*,\s*[^()]+\))\s*$",
        txt,
    )
    if m_pt:
        return m_pt.group(1).strip()
    # Strip LHS assignment prefixes ('x = ', 'f^{-1}(x) = ', 'f'(x) = ', 'dy/dx = ', '(a =) ', '(k =) ', 'T_2 = ', 'θ_1 = ')
    m = re.match(
        r"^(?:\(?\s*(?:[a-zA-Zθ]|\\theta)(?:_[0-9a-zA-Z]+|\{[0-9a-zA-Z]+\})?(?:\s*(?:\^\s*\{?[-−]?1\}?|[-−]1|⁻¹|'))?(?:\s*\([a-zA-Z0-9,\s]*\))?\s*[:=]\s*\)?|\\(?:d|t)?frac\s*\{\s*d[a-zA-Z]\s*\}\s*\{\s*d[a-zA-Z]\s*\}\s*[:=]|d[a-zA-Z]\s*/\s*d[a-zA-Z]\s*[:=]|(?:ans(?:wer)?|locus|min(?:imum)?|max(?:imum)?|vertex|roots?|gradient)\s*[:=])\s*(.+)$",
        txt,
        re.IGNORECASE,
    )
    if m:
        rhs = m.group(1).strip()
        if "=" not in rhs and not any(op in rhs for op in ("<", ">")):
            return rhs
    return txt


_SYMBOL_PUA_DICT: dict[str, str] = {
    **{chr(0xF000 + c): chr(c) for c in range(0x20, 0x41)},
    **{chr(0xF000 + c): chr(c) for c in range(0x5B, 0x60)},
    **{chr(0xF000 + c): chr(c) for c in range(0x61, 0x7F)},
    "\uf03c": "<",
    "\uf03e": ">",
    "\uf05c": " ",
    "\uf061": " alpha ",
    "\uf062": " beta ",
    "\uf067": " gamma ",
    "\uf06c": " lam ",
    "\uf06d": " mu ",
    "\uf070": " pi ",
    "\uf071": " theta ",
    "\uf07b": "{",
    "\uf07d": "}",
    "\uf0a2": "'",
    "\uf0a3": "<=",
    "\uf0a5": " oo ",
    "\uf0b1": "+-",
    "\uf0b2": "**2",
    "\uf0b3": ">=",
    "\uf0b4": "*",
    "\uf0b8": "/",
    "\uf0b9": "!=",
    "\uf0ba": "=",
    "\uf0bb": "=",
    "\uf0d6": "sqrt",
    "\uf0de": "=>",
    "\uf0e6": "(",
    "\uf0e7": "",
    "\uf0e8": ")",
    "\uf0f6": ")",
    "\uf0f7": "",
    "\uf0f8": ")",
    "\uf0fc": " ",
}
_SYMBOL_PUA_MAP = str.maketrans(_SYMBOL_PUA_DICT)

_INVERSE_TRIG_RE = re.compile(
    r"\\?(sin|cos|tan|sec|csc|cosec|cot)\s*(?:\^\s*\{\s*[-−]\s*1\s*\}|\^\s*[-−]\s*1|⁻¹)\b"
    r"|\\?(sin|cos|tan|sec|csc|cosec|cot)\s*(?:\^\s*\{\s*[-−]\s*1\s*\}|\^\s*[-−]\s*1|⁻¹)(?=\s*[\(\[\d\\a-zA-Z])",
    re.IGNORECASE,
)


def _replace_inverse_trig(match: re.Match[str]) -> str:
    fn = (match.group(1) or match.group(2) or "").lower()
    mapping = {
        "sin": " arcsin ",
        "cos": " arccos ",
        "tan": " arctan ",
        "sec": " arcsec ",
        "csc": " arccsc ",
        "cosec": " arccsc ",
        "cot": " arccot ",
    }
    return mapping.get(fn, match.group(0))


_TRAILING_SI_UNIT_RE = re.compile(
    r"(?<=\d)\s*\(?\s*(?:"
    r"m\s*s\s*(?:\^\s*\{?\s*[-−]?\s*[12]\s*\}?|[-−][12]|⁻¹|⁻²)"
    r"|m\s*/\s*s(?:\s*\^?\s*2)?"
    r"|cm\s*/\s*s|km\s*/\s*h"
    r"|seconds?|secs?|minutes?|mins?|hours?|hrs?|years?|yrs?"
    r"|metres?|meters?|cm|mm|km|kg|hz|khz|mhz|ghz|pa|kpa|mol|deg(?:rees?)?|rad(?:ians?)?"
    r")\s*\)?(?=\s*$|[;,)])",
    re.IGNORECASE,
)


def _preprocess_latex_to_sympy_str(raw: str, *, strip_assignment: bool = True) -> str:
    s = str(raw or "").translate(_SYMBOL_PUA_MAP).strip()
    if not s:
        return ""
    s = s.replace("≤", "<=").replace("≥", ">=").replace("≠", "!=").replace("⇒", "=>")
    s = s.replace("$$", " ").replace("$", " ")
    s = s.replace("\\(", " ").replace("\\)", " ").replace("\\[", " ").replace("\\]", " ")
    s = re.sub(r"\\(?:left|right|displaystyle|big|Big|bigg|Bigg)\b", "", s)
    s = re.sub(r"\\(?:leq|le)\b", "<=", s)
    s = re.sub(r"\\(?:geq|ge)\b", ">=", s)
    s = re.sub(r"\\neq\b", "!=", s)
    s = s.replace("\\pm", "±").replace("+-", "±")
    # Strip trailing decimal ellipses (e.g. '1.5019...' -> '1.5019') so SymPy parses rounded constants cleanly
    s = re.sub(r"(\d\.\d+)\s*(?:\.\.\.|…)+", r"\1", s)
    s = re.sub(
        r"\\text\s*\{([^}]*)\}",
        lambda m: ""
        if re.fullmatch(
            r"(?:cao|oe|cso|awrt|ft|isw|or|and|j|kj|mj|w|kw|n|kn|m|cm|mm|km|s|ms|kg|g|hz|khz|mhz|ghz|pa|kpa|v|kv|a|ma|mol|k|deg|rad|seconds?|ms-1)",
            m.group(1).strip().lower(),
        )
        else f" {m.group(1)} ",
        s,
    )
    s = re.sub(r"\\(?:mathrm|mathbf|mathit)\s*\{([^}]*)\}", r"\1", s)
    # Strip trailing SI units immediately following numeric literals (e.g. '11.89 m s^{-1}', '11.9 (ms-1)', '9.7293 (seconds)')
    s = _TRAILING_SI_UNIT_RE.sub("", s)
    s = re.sub(r"(?i)\b(?:cao|oe|cso|awrt|or\s+equiv(?:alent)?|rad(?:ians?)?)\b", "", s)
    s = s.replace("−", "-").replace("–", "-").replace("×", "*").replace("·", "*").replace("÷", "/")
    s = s.replace("\\times", "*").replace("\\cdot", "*").replace("\\div", "/")
    # Normalize inverse trig (tan^-1, \tan^{-1}, tan⁻¹ -> arctan) BEFORE generic '^' exponent conversion
    s = _INVERSE_TRIG_RE.sub(_replace_inverse_trig, s)
    s = s.replace("\\pi", " pi ").replace("π", " pi ").replace("\\theta", " theta ").replace("θ", " theta ")
    s = s.replace("\\ln", " ln ").replace("\\log", " log ")
    for fn in ("arcsin", "arccos", "arctan", "sinh", "cosh", "tanh", "sin", "cos", "tan", "sec", "csc", "cosec", "cot"):
        s = re.sub(rf"\\{fn}\b", f" {fn} ", s)
    s = re.sub(r"\bcosec\b", "csc", s, flags=re.IGNORECASE)
    for fc in ("dfrac", "tfrac", "cfrac", "frac"):
        s = _replace_latex_command_args(s, fc, 2, lambda a, b: f"(({a})/({b}))")
    s = _replace_latex_command_args(
        s,
        "sqrt",
        1,
        lambda a, n=None: f"(({a})**(1/({n})))" if n else f"sqrt({a})",
    )
    s = re.sub(r"√\s*(\d+(?:\.\d+)?|[a-zA-Z])", r"sqrt(\1)", s)
    s = s.replace("√", "sqrt")
    s = _strip_leading_assignment(s) if strip_assignment else _strip_mark_scheme_role_and_notes(s)
    # Convert trig powers like 'csc^2 2 theta' or 'sin^2 x' -> '(csc(2*theta))**(2)'
    s = re.sub(
        r"\b(sin|cos|tan|sec|csc|cot)\s*(?:\^\s*\{?([0-9]+)\}?|\*\*\s*([0-9]+))\s*(\([^()]+\)|[0-9]+\s*(?:theta|[a-zA-Z])\b|(?:theta|[a-zA-Z])\b)",
        lambda m: f"({m.group(1)}({m.group(4).strip()}))**({m.group(2) or m.group(3)})",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\b(sin|cos|tan|sec|csc|cot)\s+([0-9]+\s*(?:theta|[a-zA-Z])\b|(?:theta|[a-zA-Z])\b)",
        r"\1(\2)",
        s,
        flags=re.IGNORECASE,
    )
    # Turn e^{5x} -> E**(5x) cleanly and a^{-1} -> a**(-1)
    s = re.sub(r"\^\s*\{([^{}]+)\}", r"**(\1)", s)
    s = s.replace("^", "**")
    s = re.sub(r"\be\s*\*\*\s*(\([^()]+\)|[-+]?\d+(?:\.\d+)?\s*\*?\s*[a-zA-Z]?|[a-zA-Z])", r"exp(\1)", s)
    s = s.replace("\\{", "{").replace("\\}", "}")
    s = re.sub(r"\s+", " ", s).strip()
    return s



def _split_top_level_commas(s: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(s):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(s[start:idx].strip())
            start = idx + 1
    tail = s[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_latex_or_list_matrix(raw: str) -> Optional[sp.Matrix]:
    s = str(raw or "").strip()
    m = re.search(
        r"\\begin\{(?:p|b|v|small)?matrix\}(.*?)\\end\{(?:p|b|v|small)?matrix\}\s*(?:(?:\^|\*\*)\s*\{?\s*(-?\d+)\s*\}?)?",
        s,
        re.DOTALL,
    )
    if m:
        try:
            body = m.group(1).strip()
            inv_pow = m.group(2)
            rows_raw = [r.strip() for r in re.split(r"\\\\", body) if r.strip()]
            rows: list[list[Any]] = []
            for r in rows_raw:
                cells = [parse_math_expression(c.strip()) for c in r.split("&")]
                if not cells or any(not isinstance(c, sp.Expr) for c in cells):
                    return None
                rows.append(cells)
            if rows and len({len(row) for row in rows}) == 1:
                mat = sp.Matrix(rows)
                if inv_pow is not None:
                    p = int(inv_pow)
                    return mat**p
                return mat
            return None
        except Exception:
            return None

    # Python nested list form [[2, 1], [5, 3]]^-1
    m2 = re.match(r"^\s*(\[\[.*\]\])\s*(?:(?:\^|\*\*)\s*\{?\s*(-?\d+)\s*\}?)?$", s)
    if m2:
        try:
            inner = m2.group(1)
            inv_pow = m2.group(2)
            # Parse rows [[a,b],[c,d]]
            inner_body = inner[1:-1].strip()
            row_strs = re.findall(r"\[([^\[\]]+)\]", inner_body)
            rows = []
            for rs in row_strs:
                cells = [parse_math_expression(c.strip()) for c in rs.split(",")]
                if not cells or any(not isinstance(c, sp.Expr) for c in cells):
                    return None
                rows.append(cells)
            if rows and len({len(row) for row in rows}) == 1:
                mat = sp.Matrix(rows)
                if inv_pow is not None:
                    return mat ** int(inv_pow)
                return mat
            return None
        except Exception:
            return None
    return None


@dataclass
class CanonicalInequalitySet:
    """Conjunction of canonical inequalities `(diff_expr, is_strict, isolated_var)` meaning `diff_expr > 0` or `>= 0`."""
    clauses: list[tuple[sp.Expr, bool, Optional[sp.Symbol]]]

    def __str__(self) -> str:
        parts = []
        for diff_e, strict_b, _iso in self.clauses:
            op = ">" if strict_b else ">="
            parts.append(f"({diff_e} {op} 0)")
        return " and ".join(parts)


_INEQ_TOKEN_SPLIT_RE = re.compile(r"(<=|>=|<|>)")
_PROSE_WRAPPER_LEAD_RE = re.compile(r"(?i)^\s*(?:(?:gives?|obtains?|states?|finds?|reaches?|deduces?|writes?|shows?|accepts?|allows?|condones?|evaluates?\s+to|simplifies?\s+to|rearranges?\s+to|solves?\s+to|leads?\s+to|hence|therefore|thus|so|range|domain|values?|answer|result|roots?)\b[\s:,\-]*)+")
_PROSE_WRAPPER_TAIL_RE = re.compile(r"(?i)[\s,;\.]*(?:\b(?:o\.?e\.?|cao|cso|isw|only)\b[\s,;\.]*)+$")
_KNOWN_MATH_ALPHA_WORDS = frozenset({"sin","cos","tan","sec","csc","cosec","cot","arcsin","arccos","arctan","sinh","cosh","tanh","asinh","acosh","atanh","sqrt","root","log","ln","exp","abs","min","max","mod","arg","theta","alpha","beta","gamma","delta","lambda","omega","sigma","floor","ceil","sign","pi"})


def strip_math_prose_wrapper(raw: str) -> str:
    """Strip leading/trailing examiner prose verbs and tags ('Gives 7/k < x < 11/k oe' -> '7/k < x < 11/k')."""
    s, prev = str(raw or "").strip(), None
    while s and s != prev:
        prev, s = s, _PROSE_WRAPPER_TAIL_RE.sub("", _PROSE_WRAPPER_LEAD_RE.sub("", s)).strip()
    return s.strip(" ;:.")


def _has_unknown_prose_word(expr_str: str) -> bool:
    return any(w.lower() not in _KNOWN_MATH_ALPHA_WORDS for w in re.findall(r"[A-Za-z]{4,}", expr_str or ""))


def _parse_inequality_expression(pre: str) -> Optional[CanonicalInequalitySet]:
    pre = strip_math_prose_wrapper(pre)
    if not any(op in pre for op in ("<", ">")) or "=>" in pre or "->" in pre:
        return None
    # Support conjunctions like 'x > 7/k and x < 11/k' or 'x > 7/k , x < 11/k' as well as chained '7/k < x < 11/k'
    conj_raw = [c.strip() for c in re.split(r"\s+(?:and|&)\s+|\s*,\s*", pre, flags=re.IGNORECASE) if c.strip()]
    if not conj_raw:
        return None
    clauses: list[tuple[sp.Expr, bool, Optional[sp.Symbol]]] = []
    for seg in conj_raw:
        toks = [t.strip() for t in _INEQ_TOKEN_SPLIT_RE.split(seg) if t.strip()]
        if len(toks) < 3 or len(toks) % 2 == 0:
            return None
        exprs: list[sp.Expr] = []
        ops: list[str] = []
        for idx, tk in enumerate(toks):
            if idx % 2 == 1:
                if tk not in {"<", "<=", ">", ">="}:
                    return None
                ops.append(tk)
            else:
                if _has_unknown_prose_word(tk):
                    return None
                e_obj = parse_math_expression(tk)
                if not isinstance(e_obj, sp.Expr):
                    return None
                exprs.append(e_obj)
        if any(not isinstance(ex, sp.Expr) for ex in exprs):
            return None
        for left_e, op, right_e in zip(exprs, ops, exprs[1:]):
            iso_sym: Optional[sp.Symbol] = None
            r_free = getattr(right_e, "free_symbols", set()) or set()
            l_free = getattr(left_e, "free_symbols", set()) or set()
            if isinstance(left_e, sp.Symbol) and left_e not in r_free:
                iso_sym = left_e
            elif isinstance(right_e, sp.Symbol) and right_e not in l_free:
                iso_sym = right_e
            if op == ">":
                clauses.append((left_e - right_e, True, iso_sym))
            elif op == ">=":
                clauses.append((left_e - right_e, False, iso_sym))
            elif op == "<":
                clauses.append((right_e - left_e, True, iso_sym))
            elif op == "<=":
                clauses.append((right_e - left_e, False, iso_sym))
    return CanonicalInequalitySet(clauses=clauses) if clauses else None


def parse_math_expression(raw: str) -> Optional[Any]:
    """
    Parse a scalar expression, complex value, coordinate tuple `(-8/3, -24)` / `A(0, 7)`,
    inequality `k > 18/5` / `7/k < x < 11/k`, solution set `{7, 9}`, or matrix into SymPy.
    """
    txt = str(raw or "").strip()
    if not txt or len(txt) > 600:
        return None

    mat = _parse_latex_or_list_matrix(txt)
    if mat is not None:
        return mat

    # Multi-line ('1\n2', 'x = 1\nx = 2') or conjunctive ('both 1 and 2', '1 and 2', 'x = 1 and 2') value sets
    raw_nb = re.sub(r"(?i)^\s*(?:(?:\([a-hivx1-4]{1,4}\)|[a-h]\))\s*)*both\s+", "", txt).strip()
    if ("\n" in raw_nb or re.search(r"(?i)\s+and\s+", raw_nb)) and "\\begin{" not in raw_nb and not any(op in raw_nb for op in ("<", ">", "≤", "≥")):
        segs = [sg.strip(" ;,.") for sg in re.split(r"(?i)(?:\n+|\s+and\s+)", raw_nb) if sg.strip(" ;,.")]
        if 2 <= len(segs) <= 6:
            var_seen: set[str] = set()
            rhs_list: list[str] = []
            ok_multi = True
            for sg in segs:
                if "=" in sg:
                    m_sv = re.match(r"^\s*([a-zA-Zθ]|\\theta)(?:_[0-9a-zA-Z]+|\{[0-9a-zA-Z]+\})?\s*=\s*([^=]+)$", sg)
                    if not m_sv:
                        ok_multi = False
                        break
                    var_seen.add(m_sv.group(1).lstrip("\\").lower())
                    rhs_list.append(m_sv.group(2).strip())
                else:
                    rhs_list.append(sg)
            if ok_multi and len(var_seen) <= 1:
                parsed_elems = [parse_math_expression(r_s) for r_s in rhs_list]
                if all(isinstance(pe, (sp.Expr, sp.Tuple)) for pe in parsed_elems):
                    return sp.FiniteSet(*parsed_elems)
        if "\n" in txt:
            return None

    pre = _preprocess_latex_to_sympy_str(txt)
    if not pre:
        return None

    # Inequalities & chained inequalities ('k > 18/5', '7/k < x < 11/k')
    if any(op in pre for op in ("<", ">")) and "=>" not in pre and "->" not in pre:
        ineq_obj = _parse_inequality_expression(pre)
        if ineq_obj is not None:
            return ineq_obj

    # Expand plus-minus '±' expressions (e.g. '(1 ± sqrt(33))/8') into a 2-branch FiniteSet
    if "±" in pre and pre.count("±") == 1:
        p_plus = parse_math_expression(pre.replace("±", " + "))
        p_minus = parse_math_expression(pre.replace("±", " - "))
        if p_plus is not None and p_minus is not None and isinstance(p_plus, sp.Expr) and isinstance(p_minus, sp.Expr):
            return sp.FiniteSet(p_plus, p_minus)
        return None

    # Normalize implicit algebraic equations 'LHS = RHS' (also unwrapping reversed '7 = y' single-variable assignments)
    if "=" in pre and pre.count("=") == 1 and not any(op in pre for op in ("<=", ">=", "!=")):
        lhs_s, rhs_s = [p.strip() for p in pre.split("=", 1)]
        if lhs_s and rhs_s:
            lhs_e = parse_math_expression(lhs_s)
            rhs_e = parse_math_expression(rhs_s)
            if isinstance(lhs_e, sp.Expr) and isinstance(rhs_e, sp.Expr):
                if isinstance(rhs_e, sp.Symbol) and rhs_e not in lhs_e.free_symbols:
                    return lhs_e
                return lhs_e - rhs_e
        return None

    # Set literal {7, 9} or set-builder {w : pi/3 < arg w < 5*pi/6}
    if pre.startswith("{") and pre.endswith("}"):
        inner = pre[1:-1].strip()
        m_sb = re.match(r"^[A-Za-zθ\\][A-Za-z0-9_]*\s*[:|]\s*(.+)$", inner)
        if m_sb:
            return parse_math_expression(m_sb.group(1).strip())
        items = [parse_math_expression(p) for p in _split_top_level_commas(inner)]
        if items and all(isinstance(it, (sp.Expr, sp.Tuple)) for it in items):
            try:
                return sp.FiniteSet(*items)
            except Exception:
                return None
        return None

    # Coordinate tuple (-8/3, -24) (distinguishing from single wrapped parenthesized expr)
    if pre.startswith("(") and pre.endswith(")"):
        depth = 0
        outer_covers_all = True
        for idx, ch in enumerate(pre):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(pre) - 1:
                    outer_covers_all = False
                    break
        if outer_covers_all:
            parts = _split_top_level_commas(pre[1:-1])
            if len(parts) >= 2:
                elems = [parse_math_expression(p) for p in parts]
                if all(isinstance(e, (sp.Expr, sp.Tuple)) for e in elems):
                    try:
                        return sp.Tuple(*elems)
                    except Exception:
                        return None

    # Top-level unparenthesized comma list -> Tuple (e.g. "x = 7, 9" or "2, 4")
    top_parts = _split_top_level_commas(pre)
    if len(top_parts) >= 2:
        elems = [parse_math_expression(p) for p in top_parts]
        if all(isinstance(e, (sp.Expr, sp.Tuple)) for e in elems):
            try:
                return sp.Tuple(*elems)
            except Exception:
                return None

    if len(pre) > 320 or "__" in pre:
        return None
    try:
        val = parse_expr(
            pre,
            local_dict=_SAFE_SYMPY_LOCALS,
            global_dict=_SAFE_SYMPY_GLOBALS,
            transformations=_SYMPY_TRANSFORMATIONS,
            evaluate=True,
        )
        if isinstance(val, list) and val:
            if all(isinstance(r, list) and r and all(isinstance(c, sp.Expr) for c in r) for r in val):
                return sp.Matrix(val)
            if all(isinstance(c, sp.Expr) for c in val):
                return sp.Tuple(*val)
            return None
        if isinstance(val, tuple) and val and all(isinstance(c, sp.Expr) for c in val):
            return sp.Tuple(*val)
        if isinstance(val, sp.FunctionClass) or callable(val):
            return None
        return val if isinstance(val, (sp.Expr, sp.MatrixBase, sp.FiniteSet, sp.Tuple, CanonicalInequalitySet)) else None
    except Exception:
        return None


def _numeric_monte_carlo_equivalent(
    s_expr: sp.Expr,
    t_expr: sp.Expr,
    *,
    tol: float = 1e-5,
) -> Optional[bool]:
    if not (isinstance(s_expr, sp.Expr) and isinstance(t_expr, sp.Expr)):
        return None
    try:
        free_syms = sorted(list(((getattr(s_expr, 'free_symbols', set()) or set()) | (getattr(t_expr, 'free_symbols', set()) or set()))), key=lambda sym: sym.name)
        has_explicit_i = bool(s_expr.has(sp.I) or t_expr.has(sp.I))
    except Exception:
        return None

    def _eval_at_points(points: tuple[float, ...], allow_complex_shift: bool) -> Optional[bool]:
        valid = 0
        for base_pt in points:
            subs_map = {sym: sp.Float(base_pt + 0.041 * j) for j, sym in enumerate(free_syms)}
            shifts = (0.0, 0.17j) if allow_complex_shift else (0.0,)
            for shift in shifts:
                try:
                    cur_subs = {sym: (complex(val) + shift) for sym, val in subs_map.items()} if shift else subs_map
                    sv = complex(s_expr.evalf(subs=cur_subs))
                    tv = complex(t_expr.evalf(subs=cur_subs))
                    if not (math.isfinite(sv.real) and math.isfinite(sv.imag) and math.isfinite(tv.real) and math.isfinite(tv.imag)):
                        continue
                    # Skip complex branch cuts on real-valued expressions when searching real domain
                    if not has_explicit_i and not allow_complex_shift and (abs(sv.imag) > 1e-7 or abs(tv.imag) > 1e-7):
                        break
                    valid += 1
                    scale = max(1.0, abs(tv))
                    if abs(sv - tv) > tol * scale:
                        return False
                    break
                except Exception:
                    continue
        return True if valid >= 4 else None

    # First check unit real interior (0, 1) cleanly handles ln((1+x)/(1-x)), arcsin, etc. without branch cut jumps
    if not has_explicit_i:
        unit_res = _eval_at_points((0.19, 0.31, 0.47, 0.63, 0.83), allow_complex_shift=False)
        if unit_res is not None:
            return unit_res

    res = _eval_at_points(_MONTE_CARLO_SAMPLE_POINTS, allow_complex_shift=True)
    return res


_PURE_DECIMAL_LITERAL_RE = re.compile(
    r"^\s*[-+]?(\d+)\.(\d+)(?:\s*(?:\.\.\.|…)+)?\s*$"
)


def _check_decimal_rounding_equivalence(
    student_raw: str,
    target_raw: str,
    s_obj: Any,
    t_obj: Any,
) -> Optional[str]:
    """
    Accept standard exam decimal rounding (half-ULP at d >= 2 decimal places and >= 3 sig figs,
    e.g. student '1.502' vs exact 'arctan((58/13)/(4/13)) = 1.501939...' or rubric '1.5019...').
    Never relaxes exact fraction comparisons like '-3/8' vs '-8/3'.
    """
    try:
        if getattr(s_obj, "free_symbols", None) or getattr(t_obj, "free_symbols", None):
            return None
        raw_t_full = str(target_raw or "").strip()
        target_is_awrt = bool(re.search(r"(?i)\bawrt\b", raw_t_full))
        s_clean = _TRAILING_SI_UNIT_RE.sub("", _strip_leading_assignment(str(student_raw or "").strip())).strip()
        t_clean = re.sub(r"(?i)\bawrt\b", "", _TRAILING_SI_UNIT_RE.sub("", _strip_leading_assignment(raw_t_full))).strip()
        m_s = _PURE_DECIMAL_LITERAL_RE.match(s_clean)
        m_t = _PURE_DECIMAL_LITERAL_RE.match(t_clean)
        target_has_ellipsis = bool(re.search(r"(?:\.\.\.|…)", t_clean))

        if not m_s and not target_has_ellipsis and not target_is_awrt:
            return None

        sc = complex(sp.N(s_obj, 20))
        tc = complex(sp.N(t_obj, 20))
        if abs(sc.imag) > 1e-9 or abs(tc.imag) > 1e-9:
            return None
        sv, tv = sc.real, tc.real
        if not (math.isfinite(sv) and math.isfinite(tv)):
            return None

        half_ulp = 0.0
        if m_s:
            int_part, frac_part = m_s.group(1), m_s.group(2)
            sig_digits = len((int_part.lstrip("0") + frac_part).lstrip("0"))
            dec_places = len(frac_part)
            if dec_places >= 2 and sig_digits >= 3:
                # Only allow rounding when target is non-decimal symbolic OR higher-precision / ellipsis decimal
                if not m_t or target_has_ellipsis or len(m_t.group(2)) > dec_places:
                    half_ulp = max(half_ulp, 0.55 * (10.0 ** (-dec_places)))
        if target_has_ellipsis and m_t:
            t_dec = len(m_t.group(2))
            if t_dec >= 2:
                half_ulp = max(half_ulp, 0.55 * (10.0 ** (-t_dec)))
        if target_is_awrt:
            if m_t:
                t_dec = len(m_t.group(2))
                half_ulp = max(half_ulp, 0.55 * (10.0 ** (-t_dec)))
            elif re.fullmatch(r"[-+]?\d+", t_clean):
                # Integer awrt target (e.g. 'awrt 17' or 'awrt 1200' to 3 s.f.)
                trailing_z = len(t_clean) - len(t_clean.rstrip("0"))
                ulp_pow = max(0, trailing_z - 1) if len(t_clean.lstrip("-+")) >= 4 and trailing_z >= 2 else 0
                half_ulp = max(half_ulp, 0.55 * (10.0 ** ulp_pow))

        if half_ulp > 0.0 and abs(sv - tv) <= half_ulp:
            return f"Rounded decimal equivalence verified ({sv} ≈ {tv:.6g}, tol={half_ulp:.2g})."
    except Exception:
        return None
    return None


def _extract_explicit_condoned_and_rejected_math(blob: str) -> tuple[list[str], list[str]]:
    """Extract explicitly condoned/accepted vs rejected math forms ('Condone (0, 7) but not (7, 0)')."""
    condoned: list[str] = []
    rejected: list[str] = []
    if not blob:
        return condoned, rejected
    for m_c in re.finditer(r"(?i)\b(?:condone|accept|allow)\s*[:\-]?\s*(\(\s*[^()]+,[^()]+\)|[0-9a-zA-Z/+\-*=<>().\\]+)", blob):
        val = m_c.group(1).strip(" .,;:")
        if val:
            condoned.append(val)
    for m_r in re.finditer(r"(?i)\b(?:but\s+not|do\s+not\s+(?:accept|allow)|reject|not)\s*[:\-]?\s*(\(\s*[^()]+,[^()]+\)|[-+]?\d+(?:/\d+|\.\d+)?)", blob):
        val = m_r.group(1).strip(" .,;:")
        if val:
            rejected.append(val)
    return condoned, rejected


def _detect_coordinate_axis_preference(target_raw: str, context_hint: str) -> str:
    """Return 'y', 'x', or '' depending on whether target/context asks for a y-coordinate/intercept or x-coordinate/intercept."""
    t_clean = str(target_raw or "").strip()
    if re.match(r"^\(?\s*y\s*=", t_clean, re.IGNORECASE):
        return "y"
    if re.match(r"^\(?\s*x\s*=", t_clean, re.IGNORECASE):
        return "x"
    ctx = f"{target_raw} {context_hint}".lower()
    has_y = bool(re.search(r"\by[\s\-]*(?:coordinate|intercept|value|axis)\b", ctx))
    has_x = bool(re.search(r"\bx[\s\-]*(?:coordinate|intercept|value|axis)\b", ctx))
    if has_y and not has_x:
        return "y"
    if has_x and not has_y:
        return "x"
    return ""


def _compare_canonical_inequalities(
    s_ineq: CanonicalInequalitySet,
    t_ineq: CanonicalInequalitySet,
    *,
    timeout_ms: int = 150,
    tol: float = 1e-5,
) -> SympyEquivalenceResult:
    if len(s_ineq.clauses) != len(t_ineq.clauses):
        return SympyEquivalenceResult(
            parsed_ok=True,
            equivalent=False,
            method="inequality",
            student_normalized=str(s_ineq),
            target_normalized=str(t_ineq),
            difference_summary=f"Inequality clause count mismatch ({len(s_ineq.clauses)} vs {len(t_ineq.clauses)}).",
        )
    rem_t = list(t_ineq.clauses)
    for s_diff, s_strict, s_iso in s_ineq.clauses:
        matched_i: Optional[int] = None
        for idx_t, (t_diff, t_strict, t_iso) in enumerate(rem_t):
            if s_strict != t_strict:
                continue
            # If target isolates a variable (e.g. 'k > 3.6'), require student to also isolate that variable ('k > 18/5' or '18/5 < k')
            if t_iso is not None and s_iso != t_iso:
                continue
            try:
                direct_diff = sp.together(sp.cancel(s_diff - t_diff))
                if direct_diff == 0 or sp.simplify(direct_diff) == 0:
                    matched_i = idx_t
                    break
                if t_diff != 0:
                    ratio = sp.cancel(sp.together(s_diff) / sp.together(t_diff))
                    if ratio.is_number and ratio.is_real and float(sp.N(ratio)) > 0:
                        if t_iso is None or abs(float(sp.N(ratio)) - 1.0) <= tol:
                            matched_i = idx_t
                            break
            except Exception:
                continue
        if matched_i is None:
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="inequality",
                student_normalized=str(s_ineq),
                target_normalized=str(t_ineq),
                difference_summary=f"Inequality mismatch: {s_ineq} vs {t_ineq}.",
            )
        rem_t.pop(matched_i)
    return SympyEquivalenceResult(
        parsed_ok=True,
        equivalent=True,
        method="inequality",
        student_normalized=str(s_ineq),
        target_normalized=str(t_ineq),
        difference_summary="Relational inequality equivalence verified.",
    )


def _parse_full_equation_residual(raw: str) -> Optional[sp.Expr]:
    """Parse an algebraic/parametric equation `LHS = RHS` into `LHS - RHS` while preserving single-variable LHS."""
    s = str(raw or "").strip()
    if "=" not in s or "=>" in s or "->" in s or any(op in s for op in ("<=", ">=", "!=")):
        return None
    parts = s.split("=")
    if len(parts) != 2:
        return None
    lhs_raw = re.sub(
        r"^(?:\[[A-Za-z0-9*_]+\]\s*|(?:(?:\([a-hivx1-4]{1,4}\)|[a-h]\))\s*)+|(?:∴|\b(?:therefore|hence|thus|so)\b)\s*)",
        "",
        parts[0].strip(),
        flags=re.IGNORECASE,
    ).strip()
    rhs_raw = _strip_mark_scheme_role_and_notes(parts[1].strip())
    if not lhs_raw or not rhs_raw:
        return None
    lhs_pre = _preprocess_latex_to_sympy_str(lhs_raw, strip_assignment=False)
    rhs_pre = _preprocess_latex_to_sympy_str(rhs_raw, strip_assignment=False)
    if not lhs_pre or not rhs_pre:
        return None
    lhs_e = parse_math_expression(lhs_pre)
    rhs_e = parse_math_expression(rhs_pre)
    if not (isinstance(lhs_e, sp.Expr) and isinstance(rhs_e, sp.Expr)):
        return None
    residual = lhs_e - rhs_e
    return residual if getattr(residual, "free_symbols", None) else None


def _check_multi_variable_equation_equivalence(
    student_raw: str,
    target_raw: str,
    *,
    allow_representation_equivalence: bool,
    context_hint: str,
) -> Optional[SympyEquivalenceResult]:
    """
    Compare full equations (`LHS = RHS`) preserving both sides, accepting:
    1) Non-zero constant scaling/rearrangement (`2y - 8x = -45` <-> `8x - 2y - 45 = 0`, `v = -u/sqrt(3)` <-> `u + sqrt(3)v = 0`).
    2) Non-zero 2D parameter scaling on Cartesian curves/lines in `(x, y)` or `(u, v)` (`ty - t^3 x = 3 - 3t^4` <-> `y - t^2 x = 3/t - 3t^3`).
    """
    s_eq = _parse_full_equation_residual(student_raw)
    t_eq = _parse_full_equation_residual(target_raw)
    if s_eq is None or t_eq is None:
        return None
    s_free = getattr(s_eq, "free_symbols", set()) or set()
    t_free = getattr(t_eq, "free_symbols", set()) or set()
    if not s_free or s_free != t_free or t_eq == 0:
        return None
    ctx_low = f"{target_raw} {context_hint}".lower()
    if re.search(r"\bin\s+the\s+form\s+y\s*=\s*m\s*x\s*\+\s*c\b", ctx_low):
        if not re.match(r"^\s*y\s*=", str(student_raw or "").strip(), re.IGNORECASE):
            return None
    try:
        eq_ratio = sp.cancel(sp.together(s_eq) / sp.together(t_eq))
        if not eq_ratio.is_number:
            eq_ratio = sp.radsimp(eq_ratio)
    except Exception:
        return None
    if eq_ratio == 0:
        return None
    if eq_ratio.is_number:
        return SympyEquivalenceResult(
            parsed_ok=True,
            equivalent=True,
            method="equation_equivalence",
            student_normalized=str(s_eq),
            target_normalized=str(t_eq),
            difference_summary=f"Equivalent equation verified (scalar factor {eq_ratio}).",
        )
    if allow_representation_equivalence:
        free_names = {sym.name for sym in s_free}
        coord_pair = {"x", "y"} if {"x", "y"} <= free_names else ({"u", "v"} if {"u", "v"} <= free_names else set())
        if coord_pair:
            param_syms = {sym for sym in s_free if sym.name not in coord_pair}
            r_free = getattr(eq_ratio, "free_symbols", set()) or set()
            if param_syms and r_free and r_free <= param_syms:
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=True,
                    method="parametric_equation_equivalence",
                    student_normalized=str(s_eq),
                    target_normalized=str(t_eq),
                    difference_summary=f"Equivalent 2D parametric equation verified (parameter factor {eq_ratio}).",
                )
    return None


def verify_mathematical_equivalence(
    student_raw: str,
    target_raw: str,
    *,
    timeout_ms: int = 150,
    tol: float = 1e-5,
    allow_decimal_rounding: bool = True,
    allow_representation_equivalence: bool = True,
    context_hint: str = "",
) -> SympyEquivalenceResult:
    """
    Deterministically compare student & mark-scheme mathematical expressions using SymPy
    exact simplification within `timeout_ms`, half-ULP decimal rounding, relational inequality
    canonicalization, coordinate-point/intercept/equation representation equivalence, and 5-point Monte-Carlo fallback.
    """
    try:
        return _verify_mathematical_equivalence_inner(
            student_raw,
            target_raw,
            timeout_ms=timeout_ms,
            tol=tol,
            allow_decimal_rounding=allow_decimal_rounding,
            allow_representation_equivalence=allow_representation_equivalence,
            context_hint=context_hint,
        )
    except Exception:
        return SympyEquivalenceResult(
            parsed_ok=False,
            equivalent=None,
            method="unparsed",
            student_normalized=str(student_raw or ""),
            target_normalized=str(target_raw or ""),
            difference_summary="Could not evaluate expression safely with SymPy.",
        )


def _verify_mathematical_equivalence_inner(
    student_raw: str,
    target_raw: str,
    *,
    timeout_ms: int = 150,
    tol: float = 1e-5,
    allow_decimal_rounding: bool = True,
    allow_representation_equivalence: bool = True,
    context_hint: str = "",
) -> SympyEquivalenceResult:
    condoned_forms, rejected_forms = _extract_explicit_condoned_and_rejected_math(f"{target_raw} {context_hint}")
    s_norm = _preprocess_latex_to_sympy_str(student_raw)
    t_norm = _preprocess_latex_to_sympy_str(target_raw)
    s_obj = parse_math_expression(student_raw)
    t_obj = parse_math_expression(target_raw)
    if s_obj is None or t_obj is None:
        return SympyEquivalenceResult(
            parsed_ok=False,
            equivalent=None,
            method="unparsed",
            student_normalized=s_norm,
            target_normalized=t_norm,
            difference_summary="Could not parse expression with SymPy.",
        )

    # 0. Check explicit mark-scheme rejected forms first (e.g. 'but not (7, 0)', 'but not (-2, 9/k)')
    if rejected_forms:
        for rej_f in rejected_forms:
            r_obj = parse_math_expression(rej_f)
            if r_obj is not None and type(r_obj) is type(s_obj):
                chk_rej = verify_mathematical_equivalence(
                    student_raw,
                    rej_f,
                    timeout_ms=timeout_ms,
                    tol=tol,
                    allow_decimal_rounding=False,
                    allow_representation_equivalence=False,
                )
                if chk_rej.equivalent is True:
                    return SympyEquivalenceResult(
                        parsed_ok=True,
                        equivalent=False,
                        method="explicit_rejection",
                        student_normalized=str(s_obj),
                        target_normalized=str(t_obj),
                        difference_summary=f"Matches explicitly rejected mark-scheme form '{rej_f}'.",
                    )

    # Check explicitly condoned forms (e.g. 'Condone (0, 7)', 'Condone (9/k, -2)')
    if allow_representation_equivalence and condoned_forms:
        for cond_f in condoned_forms:
            c_obj = parse_math_expression(cond_f)
            if c_obj is not None and type(c_obj) is type(s_obj):
                if isinstance(t_obj, sp.Expr) and isinstance(c_obj, sp.Tuple):
                    has_matching_coord = any(
                        verify_mathematical_equivalence(
                            str(elem),
                            target_raw,
                            timeout_ms=timeout_ms,
                            tol=tol,
                            allow_decimal_rounding=allow_decimal_rounding,
                            allow_representation_equivalence=False,
                        ).equivalent
                        is True
                        for elem in c_obj
                    )
                    if not has_matching_coord:
                        continue
                chk_cond = verify_mathematical_equivalence(
                    student_raw,
                    cond_f,
                    timeout_ms=timeout_ms,
                    tol=tol,
                    allow_decimal_rounding=allow_decimal_rounding,
                    allow_representation_equivalence=False,
                )
                if chk_cond.equivalent is True:
                    return SympyEquivalenceResult(
                        parsed_ok=True,
                        equivalent=True,
                        method="condoned_representation",
                        student_normalized=str(s_obj),
                        target_normalized=str(t_obj),
                        difference_summary=f"Matches condoned/accepted representation '{cond_f}'.",
                    )

    # 0b. Relational Inequalities ('k > 18/5' <-> 'k > 3.6', '7/k < x < 11/k')
    if isinstance(s_obj, CanonicalInequalitySet) or isinstance(t_obj, CanonicalInequalitySet):
        if not (isinstance(s_obj, CanonicalInequalitySet) and isinstance(t_obj, CanonicalInequalitySet)):
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="inequality",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary="Inequality vs non-inequality mismatch.",
            )
        return _compare_canonical_inequalities(s_obj, t_obj, timeout_ms=timeout_ms, tol=tol)

    # 1. Matrices (including 1D column/row vector <-> coordinate Tuple equivalence when permitted)
    if isinstance(s_obj, sp.MatrixBase) or isinstance(t_obj, sp.MatrixBase):
        if allow_representation_equivalence and (
            (isinstance(s_obj, sp.MatrixBase) and isinstance(t_obj, sp.Tuple) and 1 in s_obj.shape and len(s_obj) == len(t_obj))
            or (isinstance(t_obj, sp.MatrixBase) and isinstance(s_obj, sp.Tuple) and 1 in t_obj.shape and len(t_obj) == len(s_obj))
        ):
            s_seq = list(s_obj)
            t_seq = list(t_obj)
            if all(
                verify_mathematical_equivalence(str(a), str(b), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding).equivalent is True
                for a, b in zip(s_seq, t_seq)
            ):
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=True,
                    method="vector_representation",
                    student_normalized=str(s_obj),
                    target_normalized=str(t_obj),
                    difference_summary="Vector matrix and tuple components match.",
                )
        if not (isinstance(s_obj, sp.MatrixBase) and isinstance(t_obj, sp.MatrixBase)):
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="matrix",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary="Matrix vs non-matrix structural mismatch.",
            )
        if s_obj.shape != t_obj.shape:
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="matrix",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary=f"Matrix shape mismatch: {s_obj.shape} vs {t_obj.shape}.",
            )
        for r in range(s_obj.rows):
            for c in range(s_obj.cols):
                sub = verify_mathematical_equivalence(str(s_obj[r, c]), str(t_obj[r, c]), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding)
                if sub.equivalent is False:
                    return SympyEquivalenceResult(
                        parsed_ok=True,
                        equivalent=False,
                        method="matrix",
                        student_normalized=str(s_obj),
                        target_normalized=str(t_obj),
                        difference_summary=f"Matrix entry ({r+1},{c+1}) mismatch: {s_obj[r,c]} != {t_obj[r,c]}.",
                    )
        return SympyEquivalenceResult(
            parsed_ok=True,
            equivalent=True,
            method="matrix",
            student_normalized=str(s_obj),
            target_normalized=str(t_obj),
            difference_summary="All matrix entries symbolically equivalent.",
        )

    # 2. Unordered Sets {7, 9} (also accepting unparenthesized comma solution lists 'x = 7, 9' <-> '{7, 9}')
    if isinstance(s_obj, sp.FiniteSet) or isinstance(t_obj, sp.FiniteSet):
        if allow_representation_equivalence and (
            (isinstance(s_obj, sp.Tuple) and isinstance(t_obj, sp.FiniteSet) and not str(student_raw or "").strip().startswith("("))
            or (isinstance(t_obj, sp.Tuple) and isinstance(s_obj, sp.FiniteSet) and not str(target_raw or "").strip().startswith("("))
        ):
            s_obj = sp.FiniteSet(*s_obj) if isinstance(s_obj, sp.Tuple) else s_obj
            t_obj = sp.FiniteSet(*t_obj) if isinstance(t_obj, sp.Tuple) else t_obj
        if not (isinstance(s_obj, sp.FiniteSet) and isinstance(t_obj, sp.FiniteSet)):
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="set",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary="Solution set type mismatch.",
            )
        s_items = list(s_obj)
        t_items = list(t_obj)
        if len(s_items) != len(t_items):
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="set",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary=f"Set cardinality mismatch: {len(s_items)} vs {len(t_items)}.",
            )
        remaining = list(t_items)
        for si in s_items:
            matched_idx = None
            for idx, ti in enumerate(remaining):
                if verify_mathematical_equivalence(str(si), str(ti), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding).equivalent is True:
                    matched_idx = idx
                    break
            if matched_idx is None:
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=False,
                    method="set",
                    student_normalized=str(s_obj),
                    target_normalized=str(t_obj),
                    difference_summary=f"Set element '{si}' missing in target set {t_obj}.",
                )
            remaining.pop(matched_idx)
        return SympyEquivalenceResult(
            parsed_ok=True,
            equivalent=True,
            method="set",
            student_normalized=str(s_obj),
            target_normalized=str(t_obj),
            difference_summary="Solution sets match.",
        )

    # 3. Ordered Coordinate Tuples (-8/3, -24) AND Flexible Point / Intercept / Scalar Equivalence ('A(0, 7)' <-> '7' / 'y = 7')
    if isinstance(s_obj, sp.Tuple) or isinstance(t_obj, sp.Tuple):
        if not (isinstance(s_obj, sp.Tuple) and isinstance(t_obj, sp.Tuple)):
            forbids_coords = bool(
                re.search(
                    r"(?i)\b(?:do\s+not\s+(?:accept|allow)\s+coordinates?|reject\s+coordinates?|must\s+be\s+an?\s+equation)\b",
                    f"{target_raw} {context_hint}",
                )
            )
            if allow_representation_equivalence and not forbids_coords:
                axis_pref = _detect_coordinate_axis_preference(target_raw, context_hint)
                # Student wrote a 2D point 'A(0, 7)' / '(0, 7)' / 'B(9/k, -2)' for a scalar/equation target '7' / 'y = 7' / '9/k'
                if isinstance(s_obj, sp.Tuple) and len(s_obj) == 2 and isinstance(t_obj, sp.Expr):
                    sx, sy = s_obj[0], s_obj[1]
                    x_is_zero = verify_mathematical_equivalence(str(sx), "0", timeout_ms=60, allow_representation_equivalence=False).equivalent is True
                    y_is_zero = verify_mathematical_equivalence(str(sy), "0", timeout_ms=60, allow_representation_equivalence=False).equivalent is True
                    x_matches = verify_mathematical_equivalence(str(sx), str(t_obj), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding, allow_representation_equivalence=False).equivalent is True
                    y_matches = verify_mathematical_equivalence(str(sy), str(t_obj), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding, allow_representation_equivalence=False).equivalent is True
                    if axis_pref == "y" and y_matches and (x_is_zero or not x_matches):
                        return SympyEquivalenceResult(
                            parsed_ok=True,
                            equivalent=True,
                            method="coordinate_representation",
                            student_normalized=str(s_obj),
                            target_normalized=str(t_obj),
                            difference_summary=f"Point {s_obj} represents y-coordinate/intercept {t_obj}.",
                        )
                    if axis_pref == "x" and x_matches and (y_is_zero or not y_matches):
                        return SympyEquivalenceResult(
                            parsed_ok=True,
                            equivalent=True,
                            method="coordinate_representation",
                            student_normalized=str(s_obj),
                            target_normalized=str(t_obj),
                            difference_summary=f"Point {s_obj} represents x-coordinate/intercept {t_obj}.",
                        )
                    if not axis_pref and ((x_is_zero and y_matches) or (y_is_zero and x_matches)):
                        return SympyEquivalenceResult(
                            parsed_ok=True,
                            equivalent=True,
                            method="coordinate_representation",
                            student_normalized=str(s_obj),
                            target_normalized=str(t_obj),
                            difference_summary=f"Intercept point {s_obj} equivalent to {t_obj}.",
                        )
                # Reverse direction ONLY when target is an axis intercept tuple '(0, 7)' / '(5, 0)' and student explicitly wrote 'y = 7' / 'x = 5'
                elif isinstance(t_obj, sp.Tuple) and len(t_obj) == 2 and isinstance(s_obj, sp.Expr):
                    s_trim = str(student_raw or "").strip()
                    tx, ty = t_obj[0], t_obj[1]
                    tx_zero = verify_mathematical_equivalence(str(tx), "0", timeout_ms=60, allow_representation_equivalence=False).equivalent is True
                    ty_zero = verify_mathematical_equivalence(str(ty), "0", timeout_ms=60, allow_representation_equivalence=False).equivalent is True
                    if tx_zero and re.match(r"^\(?\s*y\s*=", s_trim, re.IGNORECASE):
                        if verify_mathematical_equivalence(str(s_obj), str(ty), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding, allow_representation_equivalence=False).equivalent is True:
                            return SympyEquivalenceResult(
                                parsed_ok=True,
                                equivalent=True,
                                method="coordinate_representation",
                                student_normalized=str(s_obj),
                                target_normalized=str(t_obj),
                                difference_summary=f"Axis intercept assignment '{s_trim}' matches {t_obj}.",
                            )
                    if ty_zero and re.match(r"^\(?\s*x\s*=", s_trim, re.IGNORECASE):
                        if verify_mathematical_equivalence(str(s_obj), str(tx), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding, allow_representation_equivalence=False).equivalent is True:
                            return SympyEquivalenceResult(
                                parsed_ok=True,
                                equivalent=True,
                                method="coordinate_representation",
                                student_normalized=str(s_obj),
                                target_normalized=str(t_obj),
                                difference_summary=f"Axis intercept assignment '{s_trim}' matches {t_obj}.",
                            )
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="tuple",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary="Tuple vs scalar mismatch.",
            )
        if len(s_obj) != len(t_obj):
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=False,
                method="tuple",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary=f"Tuple length mismatch: {len(s_obj)} vs {len(t_obj)}.",
            )
        for idx, (se, te) in enumerate(zip(s_obj, t_obj), start=1):
            sub = verify_mathematical_equivalence(str(se), str(te), timeout_ms=timeout_ms, tol=tol, allow_decimal_rounding=allow_decimal_rounding)
            if sub.equivalent is False:
                # If both sides were unparenthesized solution lists ('x = 9, 7' vs '7, 9'), check unordered match
                s_unparen = not str(student_raw or "").strip().startswith("(") and not re.match(r"^[A-Z]\s*(?:[:=]|=>|->)?\s*\(", str(student_raw or "").strip())
                t_unparen = not str(target_raw or "").strip().startswith("(") and not re.match(r"^[A-Z]\s*(?:[:=]|=>|->)?\s*\(", str(target_raw or "").strip())
                if allow_representation_equivalence and s_unparen and t_unparen:
                    set_chk = verify_mathematical_equivalence(
                        "{" + ", ".join(str(x) for x in s_obj) + "}",
                        "{" + ", ".join(str(x) for x in t_obj) + "}",
                        timeout_ms=timeout_ms,
                        tol=tol,
                        allow_decimal_rounding=allow_decimal_rounding,
                        allow_representation_equivalence=False,
                    )
                    if set_chk.equivalent is True:
                        return SympyEquivalenceResult(
                            parsed_ok=True,
                            equivalent=True,
                            method="unordered_list",
                            student_normalized=str(s_obj),
                            target_normalized=str(t_obj),
                            difference_summary="Unordered solution list matches target values.",
                        )
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=False,
                    method="tuple",
                    student_normalized=str(s_obj),
                    target_normalized=str(t_obj),
                    difference_summary=f"Coordinate #{idx} mismatch: {se} != {te}.",
                )
        return SympyEquivalenceResult(
            parsed_ok=True,
            equivalent=True,
            method="tuple",
            student_normalized=str(s_obj),
            target_normalized=str(t_obj),
            difference_summary="All tuple coordinates match.",
        )

    # 4. Free-Symbol Parity Guard: never declare a student algebraic expression in x/t/theta 'non-equivalent'
    #    against a constant scalar fragment ('18', '-1', '10', '1/2') extracted from a formula!
    s_free = getattr(s_obj, "free_symbols", set()) or set()
    t_free = getattr(t_obj, "free_symbols", set()) or set()
    if s_free and not t_free:
        return SympyEquivalenceResult(
            parsed_ok=True,
            equivalent=None,
            method="symbol_arity_mismatch",
            student_normalized=str(s_obj),
            target_normalized=str(t_obj),
            difference_summary="Student expression contains free variables while candidate target is a constant fragment.",
        )

    # 5. Scalar / Algebraic Expression: exact symbolic within 150 ms budget, half-ULP decimal rounding, then 5-point Monte-Carlo
    t_start = time.perf_counter()
    try:
        diff = s_obj - t_obj
        if diff == 0 or sp.together(sp.cancel(diff)) == 0:
            return SympyEquivalenceResult(
                parsed_ok=True,
                equivalent=True,
                method="exact_symbolic",
                student_normalized=str(s_obj),
                target_normalized=str(t_obj),
                difference_summary="Exact symbolic equivalence verified.",
            )
        if allow_decimal_rounding:
            round_msg = _check_decimal_rounding_equivalence(student_raw, target_raw, s_obj, t_obj)
            if round_msg:
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=True,
                    method="exact_symbolic",
                    student_normalized=str(s_obj),
                    target_normalized=str(t_obj),
                    difference_summary=round_msg,
                )
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        # Multi-variable & parametric algebraic equation equivalence ('2y - 8x = -45' <-> '8x - 2y - 45 = 0',
        # 'v = -u/sqrt(3)' <-> 'u + sqrt(3)v = 0', 'ty - t^3 x = 3 - 3t^4' <-> 'y - t^2 x = 3/t - 3t^3')
        eq_full_res = _check_multi_variable_equation_equivalence(
            student_raw,
            target_raw,
            allow_representation_equivalence=allow_representation_equivalence,
            context_hint=context_hint,
        )
        if eq_full_res is not None:
            return eq_full_res
        mc = _numeric_monte_carlo_equivalent(s_obj, t_obj, tol=tol)
        if mc is not None:
            mc_msg = "Verified across 5 complex/real Monte-Carlo points." if mc else f"Numeric mismatch detected between {s_obj} and {t_obj}."
            return SympyEquivalenceResult(parsed_ok=True, equivalent=mc, method="monte_carlo", student_normalized=str(s_obj), target_normalized=str(t_obj), difference_summary=mc_msg)
        ops = sp.count_ops(diff)
        if elapsed_ms < timeout_ms * 0.65 and ops <= 20 and not diff.has(sp.TrigonometricFunction):
            simp = sp.simplify(diff)
            if simp == 0:
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=True,
                    method="exact_symbolic",
                    student_normalized=str(s_obj),
                    target_normalized=str(t_obj),
                    difference_summary="Symbolic simplify verified equality.",
                )
            if simp.is_number:
                return SympyEquivalenceResult(
                    parsed_ok=True,
                    equivalent=False,
                    method="exact_symbolic",
                    student_normalized=str(s_obj),
                    target_normalized=str(t_obj),
                    difference_summary=f"Symbolic difference != 0 ({s_obj} vs {t_obj}).",
                )
    except Exception:
        pass

    return SympyEquivalenceResult(
        parsed_ok=True,
        equivalent=None,
        method="monte_carlo",
        student_normalized=str(s_obj),
        target_normalized=str(t_obj),
        difference_summary="Equivalence inconclusive.",
    )


# ==============================================================================
# Examiner Rubric Gates
# ==============================================================================

_SHOW_ALL_WORKING_RE = re.compile(
    r"(?i)(?:must\s+show\s+all\s+stages\s+of\s+your\s+working|"
    r"solutions\s+relying(?:\s+entirely)?\s+on\s+calculator\s+technology\s+are\s+not\s+acceptable|"
    r"without\s+using\s+a\s+calculator|use\s+algebra\s+to\s+find|algebraic\s+method\s+must\s+be\s+shown)"
)

_FINAL_ASSIGNMENT_ONLY_RE = re.compile(
    r"^\s*(?:[a-zA-Z]\s*=\s*[-+]?[\d./\\a-zA-Zsqrt()+*\s]+|\([^)]+\)|\{[^}]+\}|so\s+[a-zA-Z]\s*=.*|hence\s+[a-zA-Z]\s*=.*)\s*$",
    re.IGNORECASE,
)

_INTERMEDIATE_WORK_OP_RE = re.compile(
    r"(?i)(?:\b(?:substitut|sub\b|eliminat|multiply|times|add|subtract|divide|factor|completing\s+the\s+square|"
    r"quadratic\s+formula|discriminant)\b|"
    r"[=<>]\s*[-+]?\d*\.?\d*\s*[a-zA-Z]\s*[+\-]\s*\d+|"
    r"\d+\s*[a-zA-Z]\s*=\s*[-+]?\d+\s*(?:=>|->|$)|"
    r"\\frac\s*\{[^}]+\}\s*\{[^}]+\}|"
    r"\(\s*[^()]+\s*\)\s*(?:\^2|\*\*2|\*))"
)


def enforce_show_working_gate(
    ledger: list[PointDecision],
    *,
    student_evidence: str,
    question_stem: str,
    rubric_criteria: str,
    q_num: str,
    warnings: list[str],
) -> Optional[str]:
    """
    Examiner Gate 1 — Mandatory Show-Working / Non-Calculator Gate:
    If the paper/rubric specifies `"must show all stages of your working"` or
    `"Solutions relying entirely on calculator technology are not acceptable"`,
    and the student writes ONLY initial equation setup + bare final answer values
    with ZERO intermediate algebraic elimination/substitution steps, force 0 marks!
    """
    if not ledger or not _SHOW_ALL_WORKING_RE.search(f"{question_stem}\n{rubric_criteria}"):
        return None
    if sum(pt.awardedMarks for pt in ledger) <= 0:
        return None

    # Split evidence into atomic chunks (newlines, semicolons, arrows)
    raw_chunks = [c.strip() for c in re.split(r"[\n;]|=>|->", student_evidence or "") if c.strip()]
    if not raw_chunks:
        return None

    stem_compact = {
        re.sub(r"\s+", "", ln).lower()
        for ln in (question_stem or "").splitlines()
        if ln.strip()
    }
    stem_full_compact = re.sub(r"\s+", "", (question_stem or "").lower())

    intermediate_ops = 0
    for ch in raw_chunks:
        ch_comp = re.sub(r"\s+", "", ch).lower()
        if ch_comp in stem_compact or (len(ch_comp) >= 6 and ch_comp in stem_full_compact):
            continue
        # Detect variable solve jumps like "12a - 5b = 4, 5a + 12b = 58"
        if re.fullmatch(r"(?:\d+\s*[a-zA-Z]\s*[+\-]\s*\d+\s*[a-zA-Z]\s*=\s*[-+]?\d+[,\s]*)+", ch.strip()):
            # Simultaneous setup equation directly echoed or restated without scaled coefficient/elimination line
            continue
        # Bare final values: "a = 2, b = 4" or "a = 2" / "b = 4"
        sub_assigns = [s.strip() for s in ch.split(",") if s.strip()]
        if all(
            re.match(r"^(?:therefore|hence|so|thus|ans(?:wer)?)?\s*[a-zA-Z]\s*=\s*[-+]?[\d./]+$", sa, re.I)
            for sa in sub_assigns
        ):
            continue
        # Count explicit intermediate working (e.g. scaled equations like 144a - 60b = 48, 169a = 338, substitutions, factors)
        has_calc_op = bool(
            _INTERMEDIATE_WORK_OP_RE.search(ch)
            or re.search(r"(?:[+\-*/]|\^|\*\*|=)", ch) and not _FINAL_ASSIGNMENT_ONLY_RE.match(ch)
        )
        # Single reduced equation like "169a = 338" IS intermediate working!
        if re.match(r"^\s*\d+\s*[a-zA-Z]\s*=\s*[-+]?\d+(?:/\d+)?\s*$", ch):
            has_calc_op = True
        if has_calc_op:
            intermediate_ops += 1

    if intermediate_ops == 0:
        for pt in ledger:
            if pt.awardedMarks > 0:
                pt.awardedMarks = 0.0
                pt.status = "not_awarded"
                pt.dependencyNote = (
                    "Withheld under mandatory 'show all stages of working / non-calculator' rule: "
                    "only setup/final values stated without intermediate algebraic working."
                )
                pt.rationale = f"{pt.rationale} [Revoked: {pt.dependencyNote}]".strip()
        msg = f"Q{q_num}: enforced mandatory show-working gate (0 marks for calculator-style final jump)."
        warnings.append(msg)
        return msg
    return None


_SHOW_THAT_RE = re.compile(r"(?i)\bshow\s+that\b")
_CONCLUSION_MARKER_RE = re.compile(
    r"(?i)(?:\b(?:therefore|hence|thus|so\b.*(?:lies|root|factor|divisible|equal|perpendicular|parallel|stationary|required)|"
    r"as\s+required|q\.?e\.?d\.?|shown|which\s+satisfies|lies\s+on|is\s+a\s+root|is\s+a\s+factor|proven|lhs\s*=\s*rhs)\b|∴)"
)
_VERBAL_CONCLUSION_PROOF_CUE_RE = re.compile(
    r"(?i)\b(?:root|lies\s+(?:between|in|on)|interval|change\s+of\s+sign|sign\s+change|divisible|factor|multiple|"
    r"perpendicular|parallel|collinear|stationary|turning\s+point|minimum|maximum|induction|contradiction|"
    r"true\s+for|tangent|normal|increasing|decreasing|concave|convex)\b"
)
_RUBRIC_EXPLICIT_CONCLUSION_DEMAND_RE = re.compile(
    r"(?i)\b(?:conclusion|concluding\s+statement|minimal\s+conclusion|as\s+required|q\.?e\.?d\.?|change\s+of\s+sign|must\s+state)\b"
)
_FOREIGN_BANNER_Q_IN_STEM_RE = re.compile(
    r"(?:(?:[·.]|\b)Q\s*([1-9][0-9]?)\b|(?:[Il1rB]?tem|nem)\s*([1-9][0-9]?)\b|第\s*([1-9][0-9]?)\s*[题盟问]|\[Question\s+([1-9][0-9]?)\s+Context\])",
    re.IGNORECASE,
)


def _extract_own_subquestion_stem_for_gate(question_stem: str, q_num: str) -> str:
    """
    Isolate ONLY `q_num`'s own sub-part prompt (stripping `[Question M Context]:` shared preambles,
    rejecting any leaked foreign main-question stem, and excluding sibling `(a)`/`(b)` prompts).
    """
    raw = (question_stem or "").strip()
    if not raw:
        return ""
    m_q = re.match(r"^\s*([1-9][0-9]?)(?:\s*\(?([a-h])\)?)?", str(q_num or "").strip(), re.IGNORECASE)
    target_main = m_q.group(1) if m_q else ""
    target_alpha = (m_q.group(2) or "").lower() if m_q else ""

    if target_main:
        for fm in _FOREIGN_BANNER_Q_IN_STEM_RE.finditer(raw):
            found_m = next((g for g in fm.groups() if g), "")
            if found_m and found_m != target_main:
                return ""

    kept_lines: list[str] = []
    sub_hdr_re = re.compile(r"^\s*\(([a-h])\)\s*", re.IGNORECASE)
    active_alpha = ""
    saw_target_alpha = False
    for ln in raw.splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^\[Question\s+\d+\s+Context\]\s*:", s, re.IGNORECASE):
            continue
        m_sub = sub_hdr_re.match(s)
        if m_sub:
            active_alpha = m_sub.group(1).lower()
            if target_alpha and active_alpha == target_alpha:
                saw_target_alpha = True
        if target_alpha:
            if active_alpha and active_alpha != target_alpha:
                continue
            if saw_target_alpha or not active_alpha:
                kept_lines.append(s)
        else:
            kept_lines.append(s)
    if target_alpha and saw_target_alpha:
        # Keep only lines from `(target_alpha)` onward when explicit sub-part headers exist
        trimmed: list[str] = []
        started = False
        for s in kept_lines:
            m_sub = sub_hdr_re.match(s)
            if m_sub and m_sub.group(1).lower() == target_alpha:
                started = True
            if started:
                trimmed.append(s)
        if trimmed:
            return "\n".join(trimmed).strip()
    return "\n".join(kept_lines).strip()


from .math_units import check_numeric_bound_contradiction as check_numeric_bound_contradiction


def enforce_show_that_conclusion_gate(
    ledger: list[PointDecision],
    *,
    student_evidence: str,
    question_stem: str,
    max_q: float,
    q_num: str,
    rubric_criteria: str = "",
    parent_penalized_set: Optional[set[str]] = None,
    warnings: Optional[list[str]] = None,
) -> Optional[str]:
    """
    Examiner Gate 2 — 'Show That' Conclusion Gate with Edexcel Double-Jeopardy Rule:
    On 1–2 mark 'Show that' proof items requiring a verbal/property conclusion (root interval,
    sign change, divisibility, perpendicularity, stationary point, etc.), require an explicit minimal
    conclusion statement. On purely algebraic/calculus formula derivations ('Show that dy/dx = ...'),
    reaching an explicit equality chain `... = <target>` satisfies the conclusion unless the mark scheme
    explicitly demands a verbal concluding statement.
    Missing conclusions are penalized AT MOST ONCE per parent question number!
    """
    own_stem = _extract_own_subquestion_stem_for_gate(question_stem, q_num)
    if not ledger or max_q > 2.0 + 1e-6 or not _SHOW_THAT_RE.search(own_stem):
        return None
    if sum(pt.awardedMarks for pt in ledger) < max_q - 1e-6:
        return None

    ev_clean = (student_evidence or "").strip()
    if not ev_clean or _CONCLUSION_MARKER_RE.search(ev_clean):
        return None

    requires_verbal_statement = bool(
        _VERBAL_CONCLUSION_PROOF_CUE_RE.search(own_stem)
        or _RUBRIC_EXPLICIT_CONCLUSION_DEMAND_RE.search(rubric_criteria or "")
    )
    if not requires_verbal_statement and "=" in ev_clean:
        return None

    m_par = re.match(r"^(\d+)", str(q_num or "").strip())
    parent_q = m_par.group(1) if m_par else str(q_num or "").strip()
    penalized = parent_penalized_set if parent_penalized_set is not None else set()

    if parent_q in penalized:
        note = f"Q{q_num}: missing 'Show that' conclusion noted (double-jeopardy rule: already penalized once on Q{parent_q})."
        if warnings is not None:
            warnings.append(note)
        return note

    target_pt = next(
        (p for p in reversed(ledger) if p.awardedMarks >= 1.0 - 1e-6 and p.markType in {"A", "B"}),
        next((p for p in reversed(ledger) if p.awardedMarks > 0), None),
    )
    if target_pt is None:
        return None

    penalized.add(parent_q)
    target_pt.awardedMarks = 0.0
    target_pt.status = "not_awarded"
    target_pt.dependencyNote = "Withheld final mark on 'Show that' item: explicit minimal conclusion statement missing."
    target_pt.rationale = f"{target_pt.rationale} [Revoked: {target_pt.dependencyNote}]".strip()
    msg = f"Q{q_num} [{target_pt.pointId}]: enforced 'Show that' conclusion gate (withheld 1 mark)."
    if warnings is not None:
        warnings.append(msg)
    return msg



_CSO_OR_PROOF_RE = re.compile(r"(?i)(?:\bcso\b|A1\*|by\s+induction|prove\s+(?:by|that)|divisible\s+by)")
_DIVISIBLE_CLAIM_RE = re.compile(r"(?i)(.+?)\s+(?:is\s+)?(?:divisible\s+by|a\s+multiple\s+of)\s+(\d+)")


def enforce_cso_proof_gate(
    ledger: list[PointDecision],
    *,
    student_evidence: str,
    question_stem: str,
    rubric_criteria: str,
    q_num: str,
    warnings: Optional[list[str]] = None,
) -> Optional[str]:
    """
    Examiner Gate 3 — Proof `cso` (Correct Solution Only) Gate:
    Detects mathematically false intermediate claims (e.g. `4^k = 18m - 6k + 10 is divisible by 18`)
    on induction / proof items and withholds the final `A1*` / `A1 cso` conclusion mark.
    """
    if not ledger or not (student_evidence or "").strip():
        return None
    clean_crit = re.sub(r"\[Shared preamble:[\s\S]*?\]", "", rubric_criteria or "")
    is_induction_or_proof = bool(
        re.search(r"(?i)(?:by\s+induction|prove\s+(?:by|that)|divisible\s+by)", f"{question_stem}\n{clean_crit}")
    )
    has_cso = is_induction_or_proof or bool(re.search(r"(?i)(?:\bcso\b|A1\*)", clean_crit)) or any(
        "*" in str(pt.markCode or "") or "cso" in str(pt.markCode or "").lower() or "cso" in str(pt.requirement or "").lower()
        for pt in ledger
    )
    if not has_cso:
        return None

    false_claim_found: Optional[str] = None
    for raw_line in (student_evidence or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # 1) Check explicit false divisibility claims: "<expr1> (= <expr2>) is divisible by D"
        dm = _DIVISIBLE_CLAIM_RE.search(line)
        if dm:
            divisor = int(dm.group(2))
            if divisor >= 2:
                lhs_chunks = [c.strip() for c in dm.group(1).split("=") if c.strip()]
                for chunk in lhs_chunks:
                    expr = parse_math_expression(chunk)
                    if expr is None or not isinstance(expr, sp.Expr):
                        continue
                    free = list(expr.free_symbols)
                    if not free:
                        try:
                            if sp.Integer(expr) % divisor != 0:
                                false_claim_found = f"False divisibility statement: '{chunk}' is not divisible by {divisor}."
                                break
                        except Exception:
                            continue
                    else:
                        # Evaluate across concrete integer assignments (k, n, m)
                        div_hits = 0
                        trials = 0
                        for k_val, m_val in ((1, 1), (2, 1), (3, 2), (2, 2), (4, 3)):
                            subs = {}
                            for sym in free:
                                if sym.name in {"m", "M"}:
                                    subs[sym] = m_val
                                else:
                                    subs[sym] = k_val
                            try:
                                val = sp.simplify(expr.subs(subs))
                                if val.is_Integer:
                                    trials += 1
                                    if int(val) % divisor == 0:
                                        div_hits += 1
                            except Exception:
                                continue
                        if trials >= 3 and div_hits == 0:
                            false_claim_found = (
                                f"False intermediate claim '{chunk} is divisible by {divisor}' (cso violated)."
                            )
                            break
            if false_claim_found:
                break

        # 2) Check chained algebraic simplification equalities within each independent statement sub-clause: E1 = E2 = E3
        #    Split multi-equation lines (`$csc 2\theta = 5$ $csc 2\theta = -2/3$`, `;`, `or`, top-level `,`) BEFORE splitting on `=`.
        #    IMPORTANT: a 2-part equation 'LHS(x) = RHS(x)' on a non-induction question (e.g. '5a - 1 = (2a-1)(3+2a)'
        #    or '2sin x + cos x = -2') is a conditional equation being solved/stated, NOT a false algebraic identity!
        if (
            "=" in line
            and "=>" not in line
            and "->" not in line
            and not any(op in line for op in ("<=", ">=", "!="))
            and not re.search(r"(?i)\b(?:assume|let|suppose|if|solve|when)\b|f\s*\(\s*[kn]\s*\)\s*=", line)
        ):
            sep_norm = re.sub(r"\$\s*[,;|]?\s*\$|\\\)\s*[,;|]?\s*\\\(|\\\\", "\n", line)
            sub_clauses: list[str] = []
            for seg in re.split(r"(?i)\n|[;或且]|\s+\b(?:or|and)\b\s+", sep_norm):
                seg = seg.strip()
                if not seg:
                    continue
                sub_clauses.extend(p for p in _split_top_level_commas(seg) if p)
            min_chain = 2 if is_induction_or_proof else 3
            for sub_cl in sub_clauses:
                if "=" not in sub_cl:
                    continue
                eq_parts = [p.strip() for p in re.split(r"=", sub_cl) if p.strip()]
                if min_chain <= len(eq_parts) <= 5:
                    for p1, p2 in zip(eq_parts, eq_parts[1:]):
                        e1 = parse_math_expression(p1)
                        e2 = parse_math_expression(p2)
                        if isinstance(e1, sp.Expr) and isinstance(e2, sp.Expr) and e1.free_symbols == e2.free_symbols and e1.free_symbols:
                            eq_chk = verify_mathematical_equivalence(p1, p2, timeout_ms=80)
                            if eq_chk.equivalent is False:
                                false_claim_found = f"False intermediate equality '{p1} = {p2}' ({eq_chk.difference_summary})."
                                break
                if false_claim_found:
                    break
            if false_claim_found:
                break

    if not false_claim_found:
        return None

    cso_pt = next(
        (
            p
            for p in reversed(ledger)
            if p.awardedMarks > 0
            and (
                "cso" in str(p.markCode or "").lower()
                or "*" in str(p.markCode or "")
                or "cso" in str(p.requirement or "").lower()
                or re.search(r"(?i)\b(?:conclu|all\s+n|holds\s+for|induction\s+complet)\b", p.requirement or "")
            )
        ),
        next((p for p in reversed(ledger) if p.awardedMarks > 0 and p.markType in {"A", "B"}), None),
    )
    if cso_pt is not None:
        cso_pt.awardedMarks = 0.0
        cso_pt.status = "not_awarded"
        cso_pt.dependencyNote = f"Withheld A1 cso mark: {false_claim_found}"
        cso_pt.rationale = f"{cso_pt.rationale} [Revoked: {cso_pt.dependencyNote}]".strip()
        msg = f"Q{q_num} [{cso_pt.pointId}]: enforced proof cso gate ({false_claim_found})."
        if warnings is not None:
            warnings.append(msg)
        return msg
    return None
