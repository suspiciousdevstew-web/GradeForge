# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Optional


_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")

# Unit table: unit_symbol -> (dimension, multiplier_to_canonical_base, canonical_unit)
UNIT_TABLE: dict[str, tuple[str, float, str]] = {
    # Length & Microscopy (Biology/Physics)
    "nm": ("length", 1e-9, "m"),
    "µm": ("length", 1e-6, "m"),
    "um": ("length", 1e-6, "m"),
    "mm": ("length", 1e-3, "m"),
    "cm": ("length", 1e-2, "m"),
    "m": ("length", 1.0, "m"),
    "km": ("length", 1e3, "m"),
    # Mass
    "mg": ("mass", 1e-6, "kg"),
    "g": ("mass", 1e-3, "kg"),
    "kg": ("mass", 1.0, "kg"),
    # Time
    "ms": ("time", 1e-3, "s"),
    "s": ("time", 1.0, "s"),
    "min": ("time", 60.0, "s"),
    "hr": ("time", 3600.0, "s"),
    # Electric current
    "uA": ("current", 1e-6, "A"),
    "µA": ("current", 1e-6, "A"),
    "mA": ("current", 1e-3, "A"),
    "A": ("current", 1.0, "A"),
    "kA": ("current", 1e3, "A"),
    # Voltage
    "mV": ("voltage", 1e-3, "V"),
    "V": ("voltage", 1.0, "V"),
    "kV": ("voltage", 1e3, "V"),
    # Resistance
    "Ω": ("resistance", 1.0, "Ω"),
    "ohm": ("resistance", 1.0, "Ω"),
    "kΩ": ("resistance", 1e3, "Ω"),
    "kohm": ("resistance", 1e3, "Ω"),
    "MΩ": ("resistance", 1e6, "Ω"),
    # Energy
    "mJ": ("energy", 1e-3, "J"),
    "J": ("energy", 1.0, "J"),
    "kJ": ("energy", 1e3, "J"),
    "MJ": ("energy", 1e6, "J"),
    "eV": ("energy", 1.602176634e-19, "J"),
    "kWh": ("energy", 3.6e6, "J"),
    # Power
    "mW": ("power", 1e-3, "W"),
    "W": ("power", 1.0, "W"),
    "kW": ("power", 1e3, "W"),
    "MW": ("power", 1e6, "W"),
    # Frequency
    "Hz": ("frequency", 1.0, "Hz"),
    "kHz": ("frequency", 1e3, "Hz"),
    "MHz": ("frequency", 1e6, "Hz"),
    "GHz": ("frequency", 1e9, "Hz"),
    # Pressure
    "Pa": ("pressure", 1.0, "Pa"),
    "kPa": ("pressure", 1e3, "Pa"),
    "MPa": ("pressure", 1e6, "Pa"),
    "atm": ("pressure", 101325.0, "Pa"),
    # Force / Torque
    "N": ("force", 1.0, "N"),
    "kN": ("force", 1e3, "N"),
    "Nm": ("torque", 1.0, "Nm"),
    # Volume
    "mm^3": ("volume", 1e-9, "m^3"),
    "mm3": ("volume", 1e-9, "m^3"),
    "mL": ("volume", 1e-6, "m^3"),
    "cm^3": ("volume", 1e-6, "m^3"),
    "cm3": ("volume", 1e-6, "m^3"),
    "L": ("volume", 1e-3, "m^3"),
    "dm^3": ("volume", 1e-3, "m^3"),
    "dm3": ("volume", 1e-3, "m^3"),
    "m^3": ("volume", 1.0, "m^3"),
    "m3": ("volume", 1.0, "m^3"),
    # Amount / Concentration / Molar Chemistry
    "mmol": ("amount", 1e-3, "mol"),
    "mol": ("amount", 1.0, "mol"),
    "mol/L": ("concentration", 1.0, "mol/L"),
    "mol/dm^3": ("concentration", 1.0, "mol/L"),
    "mol/dm3": ("concentration", 1.0, "mol/L"),
    "mol dm^-3": ("concentration", 1.0, "mol/L"),
    "mol dm-3": ("concentration", 1.0, "mol/L"),
    "g/dm^3": ("mass_concentration", 1.0, "g/L"),
    "g dm^-3": ("mass_concentration", 1.0, "g/L"),
    "g/mol": ("molar_mass", 1.0, "g/mol"),
    "g mol^-1": ("molar_mass", 1.0, "g/mol"),
    "kJ/mol": ("molar_energy", 1e3, "J/mol"),
    "kJ mol^-1": ("molar_energy", 1e3, "J/mol"),
    "J mol^-1 K^-1": ("molar_heat_capacity", 1.0, "J/(mol K)"),
    "ppm": ("ppm", 1e-6, "ratio"),
    # Kinematics & Momentum / Spring Constant
    "m/s": ("speed", 1.0, "m/s"),
    "m s^-1": ("speed", 1.0, "m/s"),
    "km/h": ("speed", 1.0 / 3.6, "m/s"),
    "km/hr": ("speed", 1.0 / 3.6, "m/s"),
    "m/s^2": ("acceleration", 1.0, "m/s^2"),
    "m/s2": ("acceleration", 1.0, "m/s^2"),
    "m s^-2": ("acceleration", 1.0, "m/s^2"),
    "N s": ("momentum", 1.0, "kg m/s"),
    "kg m/s": ("momentum", 1.0, "kg m/s"),
    "kg m s^-1": ("momentum", 1.0, "kg m/s"),
    "N/m": ("stiffness", 1.0, "N/m"),
    "N m^-1": ("stiffness", 1.0, "N/m"),
    # Electromagnetism & Nuclear Physics
    "C": ("charge", 1.0, "C"),
    "mC": ("charge", 1e-3, "C"),
    "µC": ("charge", 1e-6, "C"),
    "uC": ("charge", 1e-6, "C"),
    "F": ("capacitance", 1.0, "F"),
    "µF": ("capacitance", 1e-6, "F"),
    "uF": ("capacitance", 1e-6, "F"),
    "nF": ("capacitance", 1e-9, "F"),
    "pF": ("capacitance", 1e-12, "F"),
    "T": ("magnetic_flux_density", 1.0, "T"),
    "mT": ("magnetic_flux_density", 1e-3, "T"),
    "Wb": ("magnetic_flux", 1.0, "Wb"),
    "Bq": ("activity", 1.0, "Bq"),
    "kBq": ("activity", 1e3, "Bq"),
    "MBq": ("activity", 1e6, "Bq"),
    "rad/s": ("angular_speed", 1.0, "rad/s"),
    "rad s^-1": ("angular_speed", 1.0, "rad/s"),
    "bpm": ("rate_per_min", 1.0 / 60.0, "Hz"),
    # Computing storage & bandwidth (decimal vs binary)
    "B": ("data_bytes", 1.0, "B"),
    "kB": ("data_bytes", 1e3, "B"),
    "KB": ("data_bytes", 1e3, "B"),
    "MB": ("data_bytes", 1e6, "B"),
    "GB": ("data_bytes", 1e9, "B"),
    "TB": ("data_bytes", 1e12, "B"),
    "KiB": ("data_bytes", 1024.0, "B"),
    "MiB": ("data_bytes", float(1024**2), "B"),
    "GiB": ("data_bytes", float(1024**3), "B"),
    "bps": ("bitrate", 1.0, "bps"),
    "kbps": ("bitrate", 1e3, "bps"),
    "Mbps": ("bitrate", 1e6, "bps"),
    "Gbps": ("bitrate", 1e9, "bps"),
    # Dimensionless / Temperature / Angle
    "%": ("percent", 0.01, "ratio"),
    "°C": ("celsius", 1.0, "°C"),
    "K": ("kelvin", 1.0, "K"),
    "rad": ("angle", 1.0, "rad"),
    "°": ("angle", math.pi / 180.0, "rad"),
}

_UNIT_KEYS_SORTED = sorted(UNIT_TABLE.keys(), key=len, reverse=True)
_UNIT_ALT = "|".join(re.escape(u) for u in _UNIT_KEYS_SORTED)

# Matches numbers including scientific notation (2.4 x 10^3, 2.4e-3) and fractions (3/4), plus optional unit
_QUANTITY_RE = re.compile(
    rf"(?<![A-Za-z0-9_])"
    rf"(?P<num>(?:[-+]?\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?)"
    rf"(?:\s*(?:[x×*]\s*10\^?\s*[-+]?\d+|[eE][-+]?\d+)|/\d+(?:\.\d+)?)?)"
    rf"(?:\s*(?P<unit>{_UNIT_ALT})(?![A-Za-z]))?"
)

_SF_RE = re.compile(r"(?i)\b([1-6])\s*(?:s\.?\s*f\.?|sig(?:nificant)?\.?\s*fig(?:ure)?s?)\b|([1-6])\s*位有效数字")
_DP_RE = re.compile(r"(?i)\b([0-6])\s*(?:d\.?\s*p\.?|decimal\s+places?)\b|保留\s*([0-6])\s*位小数")


@dataclass(frozen=True)
class ParsedQuantity:
    raw: str
    value: float
    unit: str
    dimension: str
    canonical_value: float
    canonical_unit: str
    sig_figs: int
    decimal_places: Optional[int]


def normalize_math_text(text: str) -> str:
    s = (text or "").translate(_SUPERSCRIPT_MAP)
    s = s.replace("²", "^2").replace("³", "^3")
    s = re.sub(r"(\d)\s*[⋅·×]\s*10\s*\^?\s*([-+]?\d+)", r"\1*10^\2", s)
    s = re.sub(r"\bkm/h\b", "km/h", s)
    return s


def parse_number_token(raw_num: str) -> Optional[float]:
    s = re.sub(r"\s+", "", normalize_math_text(raw_num)).replace(",", "")
    if not s:
        return None
    sci_m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)[x*]?10\^?([-+]?\d+)", s, flags=re.IGNORECASE)
    if sci_m:
        try:
            return float(sci_m.group(1)) * (10.0 ** int(sci_m.group(2)))
        except (ValueError, OverflowError):
            return None
    frac_m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)", s)
    if frac_m:
        try:
            den = float(frac_m.group(2))
            return float(frac_m.group(1)) / den if abs(den) > 1e-12 else None
        except ValueError:
            return None
    try:
        val = float(s)
        return None if math.isnan(val) or math.isinf(val) else val
    except ValueError:
        return None


def count_sig_figs(raw_num: str) -> tuple[int, Optional[int]]:
    s = re.sub(r"\s+", "", normalize_math_text(raw_num)).replace(",", "")
    if "/" in s and not s.lower().startswith(("1e", "10")):
        return 2, None
    sci_split = re.split(r"[eE]|[x*]10\^?", s, maxsplit=1)
    mantissa = sci_split[0].lstrip("+-")
    is_sci = len(sci_split) > 1
    if "." in mantissa:
        int_part, frac_part = mantissa.split(".", 1)
        dp = None if is_sci else len(frac_part)
        digits = (int_part + frac_part).lstrip("0")
        sf = max(1, len(digits)) if digits else max(1, len(frac_part))
        return sf, dp
    stripped = mantissa.lstrip("0").rstrip("0")
    return max(1, len(stripped)) if mantissa else 1, (None if is_sci else 0)


def extract_scientific_quantities(text: str) -> list[ParsedQuantity]:
    norm = normalize_math_text(text)
    out: list[ParsedQuantity] = []
    for m in _QUANTITY_RE.finditer(norm):
        raw_num = m.group("num") or ""
        unit = (m.group("unit") or "").strip()
        val = parse_number_token(raw_num)
        if val is None:
            continue
        sf, dp = count_sig_figs(raw_num)
        dim, mult, canon_u = UNIT_TABLE.get(unit, ("dimensionless", 1.0, unit))
        out.append(
            ParsedQuantity(
                raw=m.group(0).strip(),
                value=val,
                unit=unit,
                dimension=dim,
                canonical_value=val * mult,
                canonical_unit=canon_u,
                sig_figs=sf,
                decimal_places=dp,
            )
        )
    return out


def parse_sig_fig_requirement(text: str) -> dict[str, Optional[int]]:
    sf_req: Optional[int] = None
    dp_req: Optional[int] = None
    sf_m = _SF_RE.search(text or "")
    if sf_m:
        raw = sf_m.group(1) or sf_m.group(2)
        if raw:
            sf_req = int(raw)
    dp_m = _DP_RE.search(text or "")
    if dp_m:
        raw = dp_m.group(1) or dp_m.group(2)
        if raw:
            dp_req = int(raw)
    return {"sigFigs": sf_req, "decimalPlaces": dp_req}


def evaluate_numeric_and_unit_signals(
    criteria: str,
    student_answer: str,
    *,
    required_units: list[str],
    required_numbers: list[str],
    rel_tol: float = 0.015,
) -> dict[str, Any]:
    """Verify scientific numbers, unit conversions (300 mA == 0.3 A), 10^k slips, and sig-figs."""
    scheme_quants = extract_scientific_quantities(criteria)
    student_quants = extract_scientific_quantities(student_answer)
    student_lower = (student_answer or "").lower()

    matched_exact: list[str] = []
    equiv_matches: list[str] = []
    power_errors: list[str] = []
    satisfied_dimensions: set[str] = set()

    for sq in student_quants:
        if sq.dimension != "dimensionless":
            satisfied_dimensions.add(sq.dimension)

    for target_str in required_numbers:
        t_val = parse_number_token(target_str)
        if t_val is None:
            continue
        if any(_approx_equal(t_val, sq.value, rel_tol) for sq in student_quants):
            matched_exact.append(target_str)

    for rq in scheme_quants:
        if rq.dimension == "dimensionless":
            continue
        for sq in student_quants:
            if sq.dimension != rq.dimension:
                continue
            if _approx_equal(rq.canonical_value, sq.canonical_value, rel_tol):
                if rq.unit != sq.unit:
                    equiv_matches.append(f"{sq.raw} == {rq.raw}")
                if str(rq.value) not in matched_exact and _approx_equal(rq.canonical_value, sq.canonical_value, rel_tol):
                    matched_exact.append(f"{sq.raw}")
            elif sq.canonical_value != 0 and rq.canonical_value != 0:
                ratio = sq.canonical_value / rq.canonical_value
                for k in (-6, -3, -2, -1, 1, 2, 3, 6):
                    if abs(ratio - (10.0**k)) <= (10.0**k) * 0.02:
                        power_errors.append(f"{sq.raw} vs expected {rq.raw} (factor 10^{k} prefix/scaling mismatch)")
                        break

    missing_units: list[str] = []
    for u in required_units:
        dim = UNIT_TABLE.get(u, ("", 1.0, ""))[0]
        if u.lower() in student_lower:
            continue
        if dim and dim in satisfied_dimensions and equiv_matches:
            continue
        missing_units.append(u)

    sf_req = parse_sig_fig_requirement(criteria)
    sf_satisfied: Optional[bool] = None
    sf_note = ""
    if sf_req["sigFigs"] is not None or sf_req["decimalPlaces"] is not None:
        if student_quants:
            target_sf = sf_req["sigFigs"]
            target_dp = sf_req["decimalPlaces"]
            matches_sf = target_sf is None or any(sq.sig_figs == target_sf for sq in student_quants)
            matches_dp = target_dp is None or any(sq.decimal_places == target_dp for sq in student_quants)
            sf_satisfied = bool(matches_sf and matches_dp)
            req_parts = []
            if target_sf is not None:
                req_parts.append(f"{target_sf} s.f.")
            if target_dp is not None:
                req_parts.append(f"{target_dp} d.p.")
            sf_note = ", ".join(req_parts)

    return {
        "matchedExactNumbers": list(dict.fromkeys(matched_exact))[:8],
        "dimensionallyEquivalentMatches": list(dict.fromkeys(equiv_matches))[:6],
        "unitPowerErrors": list(dict.fromkeys(power_errors))[:4],
        "missingRequiredUnits": list(dict.fromkeys(missing_units))[:6],
        "sigFigRequirement": sf_note,
        "sigFigSatisfied": sf_satisfied,
        "studentQuantities": [
            {"raw": sq.raw, "value": sq.value, "unit": sq.unit or "", "sigFigs": sq.sig_figs, "decimalPlaces": sq.decimal_places}
            for sq in student_quants[:10]
        ],
    }


def build_ecf_numeric_bindings(
    *,
    question_number: str,
    scheme_numbers: list[str],
    student_answer: str,
) -> Optional[dict[str, Any]]:
    """Capture student-vs-scheme final value ratios for downstream Error Carried Forward checks."""
    if not scheme_numbers:
        return None
    target_val = parse_number_token(scheme_numbers[-1])
    if target_val is None or abs(target_val) < 1e-12:
        return None
    student_quants = extract_scientific_quantities(student_answer)
    if not student_quants:
        return None
    last_sq = student_quants[-1]
    if _approx_equal(target_val, last_sq.value, 0.02):
        return None
    return {
        "sourceQuestion": question_number,
        "schemeExpected": target_val,
        "studentComputed": last_sq.value,
        "studentRaw": last_sq.raw,
        "ratioToScheme": round(last_sq.value / target_val, 4),
    }


def _approx_equal(left: float, right: float, rel_tol: float) -> bool:
    return abs(left - right) <= max(1e-9, abs(left) * rel_tol, abs(right) * rel_tol)


_FRACTION_TOKEN_RE = re.compile(
    r"(?:\\frac\s*\{\s*([-+]?\d+)\s*\}\s*\{\s*(\d+)\s*\}|(?<![A-Za-z0-9.])([-+]?\d+)\s*/\s*(\d+)(?![A-Za-z0-9.]))"
)


def _extract_rational_pairs(text: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    seen: set[tuple[int, int]] = set()
    for m in _FRACTION_TOKEN_RE.finditer(text or ""):
        n_str = m.group(1) if m.group(1) is not None else m.group(3)
        d_str = m.group(2) if m.group(2) is not None else m.group(4)
        if not n_str or not d_str:
            continue
        num, den = int(n_str), int(d_str)
        if den == 0:
            continue
        g = math.gcd(abs(num), abs(den))
        rn, rd = num // g, den // g
        if (rn, rd) not in seen:
            seen.add((rn, rd))
            out.append((rn, rd, f"{num}/{den}"))
    return out


def compute_cross_part_math_consistency_hints(
    question_entries: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """
    Detect cross-subpart mathematical consistency signals across sibling parts of the same main question:
    1) Taylor/Maclaurin series factorial linkage (`c_k * k! == f^(k)(a)`, e.g. Q3(b) `145/128 * 3! = 435/64`
       confirming cursive `435/64` in Q3(a) when single-page OCR misread `435` as `405`).
    2) Multi-root decimal margin-OCR near-miss alerts (1-digit cursive edge confusions like `8.464` -> `3.464`
       or `0.199` -> `0.191` when 3-d.p. roots sit against the right margin).
    """
    hints: dict[str, list[str]] = {}
    by_group: dict[str, list[dict[str, Any]]] = {}
    for entry in question_entries:
        grp = str(entry.get("mainQuestionGroup") or "").strip()
        if grp:
            by_group.setdefault(grp, []).append(entry)

    # 1. Sibling Taylor / derivative factorial consistency (k! * c_k == d^k y / dx^k)
    for _grp, siblings in by_group.items():
        if len(siblings) < 2:
            continue
        for i, earlier in enumerate(siblings):
            q_early = str(earlier.get("questionNumber") or "")
            early_crit_fracs = _extract_rational_pairs(str(earlier.get("criteria") or ""))
            early_ans = str(earlier.get("studentAnswerEvidence") or "")
            if not early_crit_fracs or not early_ans:
                continue
            early_ans_fracs = {(rn, rd) for rn, rd, _ in _extract_rational_pairs(early_ans)}
            for later in siblings[i + 1 :]:
                q_late = str(later.get("questionNumber") or "")
                late_ans = str(later.get("studentAnswerEvidence") or "")
                if not late_ans:
                    continue
                late_fracs = _extract_rational_pairs(late_ans)
                for cn, cd, c_raw in late_fracs:
                    for k_fac, fac_val in ((2, 2), (3, 6), (4, 24)):
                        pn = cn * fac_val
                        pd = cd
                        g = math.gcd(abs(pn), abs(pd))
                        rpn, rpd = pn // g, pd // g
                        for sn, sd, s_raw in early_crit_fracs:
                            if (rpn, rpd) == (sn, sd) and abs(sn) >= 10 and sd >= 4:
                                msg = (
                                    f"Cross-part Taylor/derivative check: sibling Q{q_late} explicitly uses ({c_raw}) * {k_fac}! = {rpn}/{rpd} (matching scheme {s_raw})"
                                )
                                if (sn, sd) not in early_ans_fracs:
                                    msg += " — check attached page image carefully for cursive digit OCR misread (e.g. '435' read as '405') before penalizing."
                                hints.setdefault(q_early, []).append(msg)

    # 2. Right-margin 1-digit decimal OCR near-miss alert on multi-root numeric questions (e.g. Q7(c))
    dec_re = re.compile(r"(?<![A-Za-z0-9])[-+]?\d+\.\d{2,5}(?![A-Za-z0-9])")
    for entry in question_entries:
        q_id = str(entry.get("questionNumber") or "")
        crit_decs = list(dict.fromkeys(dec_re.findall(str(entry.get("criteria") or ""))))
        ans_decs = list(dict.fromkeys(dec_re.findall(str(entry.get("studentAnswerEvidence") or ""))))
        if len(crit_decs) < 3 or len(ans_decs) < 3:
            continue
        exact_hits = [cd for cd in crit_decs if cd in ans_decs]
        near_misses: list[str] = []
        for cd in crit_decs:
            if cd in ans_decs:
                continue
            for ad in ans_decs:
                if ad in crit_decs or len(ad) != len(cd):
                    continue
                diffs = sum(1 for a_ch, c_ch in zip(ad, cd) if a_ch != c_ch)
                if diffs == 1:
                    near_misses.append(f"OCR '{ad}' vs scheme '{cd}'")
        if len(exact_hits) >= 2 and near_misses:
            hints.setdefault(q_id, []).append(
                f"Multi-root margin-digit OCR check: {len(exact_hits)}/{len(crit_decs)} exact 3-d.p. roots matched and 1-digit OCR near-miss(es) detected ({', '.join(near_misses[:4])}); verify handwritten digits on attached page image before deducting."
            )

    return hints


_BINDING_ASSIGN_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z](?:_[A-Za-z0-9]+)?)\s*=\s*"
    r"([^,;\n\r=]+?)(?=(?:\s*[,;\n\r]|\s+(?:and|or|so|where|hence)\b|$))",
    re.IGNORECASE,
)

_CONST_SYMBOL_NAMES = {"i", "e", "pi"}

_UNIT_OR_CODE_TOKEN_RE = re.compile(r"^(?:M|dM|ddM|A|B|P)\d+(?:ft|cso|cao|\*)?$", re.IGNORECASE)


def extract_subpart_algebraic_bindings(text: str) -> dict[str, str]:
    """
    Extract active variable/parameter assignments (e.g. 'k = 5', 'a = 1202.3', 'A = -2/39', 'y = 3x - 2')
    ignoring crossed-out ('~~...~~') segments, Euler/imaginary constants, and mark codes.
    """
    if not text:
        return {}
    cleaned_lines = [
        ln for ln in str(text).splitlines()
        if ln.strip() and not ("~~" in ln and ln.count("~~") >= 2)
    ]
    cleaned = "\n".join(cleaned_lines)
    bindings: dict[str, str] = {}
    for m in _BINDING_ASSIGN_RE.finditer(cleaned):
        var_name = m.group(1).strip()
        rhs = m.group(2).strip(" .:")
        if not var_name or not rhs or var_name.lower() in _CONST_SYMBOL_NAMES or _UNIT_OR_CODE_TOKEN_RE.match(var_name):
            continue
        if len(rhs) > 96 or re.search(r"(?i)\b(?:is|are|the|show|that|because|therefore)\b", rhs):
            continue
        # Ignore trivial test-point substitution inputs when later assignments exist (e.g. x=0, y=0)
        if var_name.lower() in {"x", "y", "n", "r"} and rhs in {"0", "1", "2"} and var_name in bindings:
            continue
        bindings[var_name] = rhs
    return bindings


def verify_symbolic_follow_through(
    *,
    student_candidates: list[str],
    target_candidates: list[str],
    upstream_student_bindings: dict[str, str],
    upstream_scheme_bindings: dict[str, str],
    allow_decimal_rounding: bool = True,
) -> Optional[tuple[str, str, str]]:
    """
    Verify Error-Carried-Forward (FT) by substituting upstream student parameter/expression values
    into a downstream target formula/coordinate/equation with SymPy and comparing to student work.
    """
    if not student_candidates or not target_candidates or not upstream_student_bindings:
        return None
    import sympy as sp
    from .symbolic_verifier import parse_math_expression, verify_mathematical_equivalence

    deviating_subs: dict[sp.Symbol, Any] = {}
    substituted_notes: list[str] = []
    for sym_name, stu_rhs in upstream_student_bindings.items():
        if _UNIT_OR_CODE_TOKEN_RE.match(sym_name):
            continue
        sch_rhs = upstream_scheme_bindings.get(sym_name)
        if sch_rhs:
            eq_chk = verify_mathematical_equivalence(
                stu_rhs, sch_rhs, allow_decimal_rounding=True, allow_representation_equivalence=True
            )
            if eq_chk.equivalent is True:
                continue
        stu_obj = parse_math_expression(stu_rhs)
        if stu_obj is None or not isinstance(stu_obj, sp.Basic):
            continue
        if stu_obj == 0 and len(upstream_student_bindings) == 1:
            # Guard against degenerate zero annihilating an entire multiplicative product
            continue
        deviating_subs[sp.Symbol(sym_name)] = stu_obj
        substituted_notes.append(f"{sym_name}={stu_rhs}")

    if not deviating_subs:
        return None

    for tgt_raw in target_candidates:
        t_obj = parse_math_expression(tgt_raw)
        if t_obj is None or not hasattr(t_obj, "free_symbols") or not hasattr(t_obj, "subs"):
            continue
        shared = set(getattr(t_obj, "free_symbols", set())) & set(deviating_subs.keys())
        if not shared:
            continue
        active_subs = {s: deviating_subs[s] for s in shared}
        try:
            ft_target_obj = t_obj.subs(active_subs)
            ft_target_str = str(ft_target_obj)
        except Exception:
            continue
        for stu_cand in student_candidates:
            eq_ft = verify_mathematical_equivalence(
                stu_cand,
                ft_target_str,
                allow_decimal_rounding=allow_decimal_rounding,
                allow_representation_equivalence=True,
            )
            if eq_ft.equivalent is True:
                note = f"Symbolic FT verified via {', '.join(sorted(substituted_notes))}: {stu_cand} matches {ft_target_str}."
                return stu_cand, tgt_raw, note
    return None


def check_numeric_bound_contradiction(reasoning: str) -> Optional[str]:
    """
    Detect mathematically false LLM inequality claims inside grading rationales
    (e.g. '1.47 exceeds pi/2', '2.1 > 3*pi/4') using deterministic SymPy evaluation.
    Returns a warning string if a contradiction is confirmed, else None.
    """
    if not reasoning:
        return None
    import sympy as sp

    pat = re.compile(
        r"(?i)(-?\d+(?:\.\d+)?)\s*(?:exceeds?|is\s+greater\s+than|is\s+above|>\s*)\s*"
        r"((?:\d+\s*\*?\s*)?(?:pi|π)(?:\s*/\s*\d+)?|-?\d+(?:\.\d+)?)"
    )
    for m in pat.finditer(reasoning):
        lhs_s, rhs_s = m.group(1), m.group(2).replace("π", "pi")
        try:
            lhs = float(sp.N(sp.sympify(lhs_s), 15))
            rhs = float(sp.N(sp.sympify(rhs_s), 15))
            if lhs < rhs - 1e-6:
                return f"SymPy bound check contradicted claim '{m.group(0)}' ({lhs:.5g} < {rhs:.5g})."
        except Exception:
            continue
    return None
