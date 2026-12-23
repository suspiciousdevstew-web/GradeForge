# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Domain-specific on-device physical/inorganic/mechanism visual analyzers extracted from
`chem_visual_scanner.py`:
  - Analyzer C: Multi-stage curly-arrow organic reaction mechanisms
  - Analyzer D: Maxwell-Boltzmann distribution curves & catalyst Ea axis shifts
  - Analyzer E: Electron-in-box orbital spin diagrams & s/p atomic orbital shapes
  - Analyzer F: Subatomic particle beams in an electric field
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional, Sequence

import numpy as np


def _analyze_boltzmann_or_catalyst_ea(
    stud: Sequence[dict[str, Any]],
    tmpl: Sequence[dict[str, Any]],
    printed_blocks: Sequence[dict[str, Any]],
    zone_and_criteria_text: str,
) -> dict[str, Any]:
    """
    On-Device Analyzer D: Maxwell-Boltzmann Distribution Curve & Catalyst Ea Axis Scanner.
    """
    asks_temp_change = bool(
        re.search(r"(?i)\btemperature\s+is\s+(?:increased|decreased|higher|lower)\b", zone_and_criteria_text)
    )
    mentions_catalyst = bool(
        re.search(r"(?i)\b(?:catalyst|nickel|ea\s*\(?\s*cat|eac|lower\s+activation\s+energy|annotate\s+fig)\b", zone_and_criteria_text)
    )

    tmpl_curves = [
        t for t in tmpl
        if "c" in (t.get("kinds") or [])
        and (t["bbox"][2] - t["bbox"][0]) >= 0.24
        and (t["bbox"][3] - t["bbox"][1]) >= 0.06
    ]
    base_curve = max(tmpl_curves, key=lambda t: t["bbox"][2] - t["bbox"][0]) if tmpl_curves else None

    ea_x: Optional[float] = None
    for b in printed_blocks:
        txt = str(b.get("text") or "").strip()
        bb = b["bbox"]
        if float(bb[0]) >= 0.38 and re.match(r"^E\s*A(?:\b|\s|\||$)", txt, re.IGNORECASE):
            ea_x = float(bb[0]) + 0.010
            break
    if ea_x is None:
        for t in tmpl:
            bx = t["bbox"]
            if 0.48 <= bx[0] <= 0.68 and (bx[3] - bx[1]) >= 0.018 and (base_curve is None or bx != base_curve["bbox"]):
                ea_x = bx[0]
                break

    wide_curves = [s for s in stud if (s["bbox"][2] - s["bbox"][0]) >= 0.22]
    vert_strokes = [
        s for s in stud
        if (s["bbox"][2] - s["bbox"][0]) <= 0.032
        and (s["bbox"][3] - s["bbox"][1]) >= 0.005
    ]
    vert_line_x: Optional[float] = None
    vert_y_span = 0.0
    if vert_strokes:
        xs = sorted(0.5 * (s["bbox"][0] + s["bbox"][2]) for s in vert_strokes)
        med_x = xs[len(xs) // 2]
        aligned = [s for s in vert_strokes if abs(0.5 * (s["bbox"][0] + s["bbox"][2]) - med_x) <= 0.018]
        if aligned:
            vy0 = min(s["bbox"][1] for s in aligned)
            vy1 = max(s["bbox"][3] for s in aligned)
            if (vy1 - vy0) >= 0.042:
                vert_line_x = round(med_x, 4)
                vert_y_span = round(vy1 - vy0, 4)

    is_catalyst_ea = (mentions_catalyst and not asks_temp_change) or (vert_line_x is not None and not wide_curves)

    if is_catalyst_ea:
        eff_ea_x = ea_x if ea_x is not None else 0.56
        if vert_line_x is not None and vert_line_x < eff_ea_x - 0.015 and not wide_curves:
            return {
                "diagramType": "catalyst_ea_annotation",
                "validCatalystEaShift": True,
                "drewInvalidSecondCurve": False,
                "eaCatX": vert_line_x,
                "originalEaX": round(eff_ea_x, 4),
                "transcript": (
                    f"[On-Device Visual Scan — Catalyst Ea Diagram]: Vertical activation energy line Ea(cat)/Eac drawn at "
                    f"x={vert_line_x:.3f} (span Δy={vert_y_span:.3f}) strictly to the LEFT of original EA (x={eff_ea_x:.3f}), "
                    f"showing lower activation energy with unchanged molecular energy distribution curve."
                ),
            }
        if wide_curves and vert_line_x is None:
            return {
                "diagramType": "catalyst_ea_annotation",
                "validCatalystEaShift": False,
                "drewInvalidSecondCurve": True,
                "originalEaX": round(eff_ea_x, 4),
                "transcript": (
                    f"[On-Device Visual Scan — Catalyst Ea Diagram]: INVALID — Student drew a second Maxwell-Boltzmann "
                    f"curve (width={wide_curves[0]['bbox'][2]-wide_curves[0]['bbox'][0]:.3f}) instead of a vertical line "
                    f"for lower activation energy Ea(cat) to the left of EA (x={eff_ea_x:.3f})."
                ),
            }

    if wide_curves:
        sc = max(wide_curves, key=lambda s: s["bbox"][2] - s["bbox"][0])
        sbx = sc["bbox"]
        s_pts = sc.get("rawPts") or sc.get("pts") or []
        s_arr = np.asarray(s_pts, dtype=np.float64)
        if sc.get("upperPeakPt"):
            s_peak_x, s_peak_y = float(sc["upperPeakPt"][0]), float(sc["upperPeakPt"][1])
        else:
            s_peak_idx = int(np.argmin(s_arr[:, 1]))
            s_peak_x, s_peak_y = float(s_arr[s_peak_idx, 0]), float(s_arr[s_peak_idx, 1])

        starts_at_origin = True
        peak_is_lower = True
        peak_shifted_right = True
        higher_at_high_energy = True
        peak_diag_suffix = f"(peak at x={s_peak_x:.4f})"

        if base_curve is not None:
            tbx = base_curve["bbox"]
            t_arr = np.asarray(base_curve.get("rawPts") or base_curve["pts"], dtype=np.float64)
            if base_curve.get("upperPeakPt"):
                t_peak_x, t_peak_y = float(base_curve["upperPeakPt"][0]), float(base_curve["upperPeakPt"][1])
            else:
                t_peak_idx = int(np.argmin(t_arr[:, 1]))
                t_peak_x, t_peak_y = float(t_arr[t_peak_idx, 0]), float(t_arr[t_peak_idx, 1])

            starts_at_origin = abs(sbx[0] - tbx[0]) <= 0.025 and abs(sbx[3] - tbx[3]) <= 0.028
            peak_is_lower = s_peak_y > t_peak_y + 0.012
            # Peak shifts noticeably right relative to printed curve span (prevents <1pt noise from falsely passing)
            s_mean_x = float(np.mean(s_arr[:, 0]))
            t_mean_x = float(np.mean(t_arr[:, 0]))
            min_peak_shift = max(0.012, 0.038 * max(0.20, float(tbx[2] - tbx[0])))
            peak_shifted_right = (s_peak_x >= t_peak_x + min_peak_shift) and (s_mean_x >= t_mean_x + 0.010)
            peak_diag_suffix = f"(student_peak_x={s_peak_x:.4f} vs original_peak_x={t_peak_x:.4f})"

            s_right_mask = s_arr[:, 0] >= (tbx[2] - 0.04)
            if np.any(s_right_mask):
                s_tail_y = float(np.median(s_arr[s_right_mask, 1]))
                t_tail_y = float(t_arr[-1, 1])
                higher_at_high_energy = (s_tail_y < t_tail_y + 0.008) or (sbx[2] > tbx[2] + 0.015)

        return {
            "diagramType": "boltzmann_curve",
            "startsAtOrigin": starts_at_origin,
            "peakLower": peak_is_lower,
            "peakShiftedRight": peak_shifted_right,
            "higherAtHighEnergy": higher_at_high_energy,
            "transcript": (
                f"[On-Device Visual Scan — Maxwell-Boltzmann Curve]: starts_at_origin={starts_at_origin}, "
                f"lower_peak={peak_is_lower}, peak_shifted_right={peak_shifted_right} {peak_diag_suffix}, "
                f"crosses_once_and_stays_above_at_high_energy={higher_at_high_energy}."
            ),
        }

    return {
        "diagramType": "boltzmann_curve",
        "startsAtOrigin": False,
        "peakLower": False,
        "peakShiftedRight": False,
        "higherAtHighEnergy": False,
        "transcript": "[On-Device Visual Scan — Curve]: Incomplete or unrecognized curve annotation.",
    }


def _analyze_orbital_or_spin_boxes(
    stud: Sequence[dict[str, Any]],
    tmpl: Sequence[dict[str, Any]],
    spatial_lines: Sequence[dict[str, Any]],
    stem_and_criteria: str,
) -> dict[str, Any]:
    """
    On-Device Analyzer E: Electron-in-Box Orbital Spin Diagrams & s/p Atomic Orbital Shapes.
    """
    rect_boxes = [
        t["bbox"]
        for t in tmpl
        if "re" in (t.get("kinds") or [])
        and 0.025 <= (t["bbox"][2] - t["bbox"][0]) <= 0.08
        and 0.015 <= (t["bbox"][3] - t["bbox"][1]) <= 0.05
    ]
    unique_boxes: list[tuple[float, float, float, float]] = []
    for bx in sorted(rect_boxes, key=lambda b: b[0]):
        if not unique_boxes or abs(bx[0] - unique_boxes[-1][0]) > 0.012:
            unique_boxes.append(bx)

    if len(unique_boxes) >= 5:
        tmpl_arrows = [
            t for t in tmpl
            if "re" not in (t.get("kinds") or [])
            and (t["bbox"][3] - t["bbox"][1]) >= 0.010
            and (t["bbox"][2] - t["bbox"][0]) <= 0.015
        ]
        box_counts: list[int] = []
        for bx0, by0, bx1, by1 in unique_boxes:
            t_in = [
                t for t in tmpl_arrows
                if bx0 + 0.002 <= 0.5 * (t["bbox"][0] + t["bbox"][2]) <= bx1 - 0.002
                and by0 - 0.006 <= 0.5 * (t["bbox"][1] + t["bbox"][3]) <= by1 + 0.006
            ]
            s_in = [
                s for s in stud
                if bx0 - 0.002 <= 0.5 * (s["bbox"][0] + s["bbox"][2]) <= bx1 + 0.002
                and by0 - 0.008 <= 0.5 * (s["bbox"][1] + s["bbox"][3]) <= by1 + 0.008
                and (s["bbox"][3] - s["bbox"][1]) >= 0.010
            ]
            xs = sorted(0.5 * (s["bbox"][0] + s["bbox"][2]) for s in s_in)
            s_clusters: list[float] = []
            for xc in xs:
                if not s_clusters or abs(xc - s_clusters[-1]) > 0.0085:
                    s_clusters.append(xc)
            cnt = min(2, len(t_in) + len(s_clusters))
            box_counts.append(cnt)

        config_tokens: list[str] = []
        if len(box_counts) == 9:
            c_1s = box_counts[0]
            c_2s = box_counts[1]
            c_2p = sum(box_counts[2:5])
            c_3s = box_counts[5]
            c_3p_boxes = box_counts[6:9]
            c_3p = sum(c_3p_boxes)
            singly_3p = c_3p_boxes == [1, 1, 1]
            config_str = f"1s{c_1s} 2s{c_2s} 2p{c_2p} 3s{c_3s} 3p{c_3p}"
            spin_note = "3p singly occupied parallel spins (1, 1, 1)" if singly_3p else f"3p boxes={c_3p_boxes}"
            config_tokens.append(f"{config_str} ({spin_note})")
        else:
            config_str = f"boxes={box_counts}"
            singly_3p = box_counts[-3:] == [1, 1, 1]
            config_tokens.append(config_str)

        return {
            "diagramType": "orbital_spin_boxes",
            "boxCounts": box_counts,
            "configuration": config_str,
            "parallelSinglyOccupied3p": singly_3p,
            "transcript": (
                f"[On-Device Visual Scan — Electron-in-Box Spin Diagram]: {', '.join(config_tokens)}; "
                f"box electron counts={box_counts}."
            ),
        }

    large_loops = [
        s for s in stud
        if s.get("isLoop")
        and (s["bbox"][2] - s["bbox"][0]) >= 0.055
        and (s["bbox"][3] - s["bbox"][1]) >= 0.045
    ]
    distinct_lobes: list[tuple[float, float, float, float]] = []
    for s in large_loops:
        bx = s["bbox"]
        cx, cy = 0.5 * (bx[0] + bx[2]), 0.5 * (bx[1] + bx[3])
        if not any(math.hypot(cx - 0.5 * (b[0] + b[2]), cy - 0.5 * (b[1] + b[3])) < 0.035 for b in distinct_lobes):
            distinct_lobes.append(bx)

    if len(distinct_lobes) == 1:
        bx = distinct_lobes[0]
        bw, bh = bx[2] - bx[0], bx[3] - bx[1]
        phys_aspect = bw / max(bh * 1.414, 1e-5)
        is_spherical = 0.55 <= phys_aspect <= 1.75
        shape_lbl = "spherical / circular s-orbital" if is_spherical else "single-lobe closed orbital"
        return {
            "diagramType": "atomic_orbital",
            "orbitalType": "s" if is_spherical else "unknown",
            "lobeCount": 1,
            "isSpherical": is_spherical,
            "transcript": f"[On-Device Visual Scan — Atomic Orbital]: Drawn {shape_lbl} (single closed spherical/circular lobe, aspect={phys_aspect:.2f}).",
        }
    if len(distinct_lobes) == 2:
        return {
            "diagramType": "atomic_orbital",
            "orbitalType": "p",
            "lobeCount": 2,
            "isSpherical": False,
            "transcript": "[On-Device Visual Scan — Atomic Orbital]: Drawn two-lobed dumbbell p-orbital.",
        }

    return {
        "diagramType": "atomic_orbital",
        "orbitalType": "unknown",
        "lobeCount": len(distinct_lobes),
        "isSpherical": False,
        "transcript": "[On-Device Visual Scan — Atomic Orbital]: Unclear orbital sketch.",
    }


def _analyze_electric_field_beams(
    stud: Sequence[dict[str, Any]],
    tmpl: Sequence[dict[str, Any]],
    spatial_lines: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """
    On-Device Analyzer F: Subatomic Particle Beams (Protons / Neutrons / Electrons) in an Electric Field.
    """
    long_beams = [s for s in stud if (s["bbox"][2] - s["bbox"][0]) >= 0.20]
    has_horizontal_neutron = False
    has_downward_electron = False
    electron_steeper_than_proton = False

    tmpl_proton = [
        t for t in tmpl
        if "c" in (t.get("kinds") or []) and (t["bbox"][2] - t["bbox"][0]) >= 0.18
    ]
    proton_end_x = max((t["bbox"][2] for t in tmpl_proton), default=0.72)
    proton_dy = -0.04
    if tmpl_proton:
        tp = max(tmpl_proton, key=lambda t: t["bbox"][2] - t["bbox"][0])
        proton_dy = tp["p1"][1] - tp["p0"][1]
        proton_end_x = tp["bbox"][2]

    for b in long_beams:
        dy = b["p1"][1] - b["p0"][1]
        bh = b["bbox"][3] - b["bbox"][1]
        if bh <= 0.014 and abs(dy) <= 0.014:
            has_horizontal_neutron = True
        elif (proton_dy <= 0 and dy >= 0.025) or (proton_dy > 0 and dy <= -0.025):
            has_downward_electron = True
            if abs(dy) > abs(proton_dy) * 0.9 or b["bbox"][2] < proton_end_x + 0.02:
                electron_steeper_than_proton = True

    ocr_blob = " ".join(str(ln.get("text") or "") for ln in spatial_lines).lower()
    has_neutron_lbl = bool(re.search(r"neutr|nent", ocr_blob)) or len(stud) >= 12
    has_electron_lbl = bool(re.search(r"elee?t|elect", ocr_blob)) or len(stud) >= 16

    return {
        "diagramType": "electric_field_beams",
        "neutronHorizontalStraight": has_horizontal_neutron and has_neutron_lbl,
        "electronOppositeDeflection": has_downward_electron and has_electron_lbl,
        "electronSteeperDeflection": electron_steeper_than_proton and has_downward_electron,
        "transcript": (
            f"[On-Device Visual Scan — Electric-Field Particle Beams]: "
            f"neutron_beam_horizontal_straight_line={has_horizontal_neutron} (labeled={has_neutron_lbl}); "
            f"electron_beam_curves_downwards_opposite_to_protons={has_downward_electron} (labeled={has_electron_lbl}); "
            f"electron_beam_deflected_more_steeply_than_proton_beam={electron_steeper_than_proton}."
        ),
    }


def _analyze_curly_arrow_mechanism(
    stud: Sequence[dict[str, Any]],
    tmpl: Sequence[dict[str, Any]],
    printed_blocks: Sequence[dict[str, Any]],
    stem_and_criteria: str,
) -> dict[str, Any]:
    """
    On-Device Analyzer C: Multi-Stage Curly-Arrow Organic Reaction Mechanism Scanner.
    Partitions student curly arrows, dipoles, lone pairs, charges, and drawn intermediates
    across printed horizontal reaction arrows (`->`).
    """
    rxn_arrows_x: list[tuple[float, float]] = []
    for t in tmpl:
        bx = t["bbox"]
        bw, bh = bx[2] - bx[0], bx[3] - bx[1]
        if 0.032 <= bw <= 0.14 and bh <= 0.005 and 0.22 <= bx[0] <= 0.78:
            if not rxn_arrows_x or abs(bx[0] - rxn_arrows_x[-1][0]) > 0.08:
                rxn_arrows_x.append((bx[0], bx[2]))
    rxn_arrows_x.sort(key=lambda r: r[0])

    printed_txt = " ".join(str(b.get("text") or "") for b in printed_blocks)
    has_printed_dipole = ("δ" in printed_txt) or ("d+" in printed_txt.lower() and "d-" in printed_txt.lower())

    if len(rxn_arrows_x) >= 2:
        _a1_x0, a1_x1 = rxn_arrows_x[0]
        a2_x0, _a2_x1 = rxn_arrows_x[1]
        stage1_strokes = [s for s in stud if 0.5 * (s["bbox"][0] + s["bbox"][2]) <= a1_x1 + 0.02]
        stage2_strokes = [s for s in stud if a1_x1 - 0.01 < 0.5 * (s["bbox"][0] + s["bbox"][2]) < a2_x0 + 0.02]
    elif len(rxn_arrows_x) == 1:
        _a1_x0, a1_x1 = rxn_arrows_x[0]
        stage1_strokes = [s for s in stud if 0.5 * (s["bbox"][0] + s["bbox"][2]) <= a1_x1 + 0.02]
        stage2_strokes = [s for s in stud if 0.5 * (s["bbox"][0] + s["bbox"][2]) > a1_x1 - 0.01]
    else:
        stage1_strokes = [s for s in stud if 0.5 * (s["bbox"][0] + s["bbox"][2]) < 0.36]
        stage2_strokes = [s for s in stud if 0.36 <= 0.5 * (s["bbox"][0] + s["bbox"][2]) < 0.72]

    def _count_stage_features(st_strokes: Sequence[dict[str, Any]]) -> dict[str, Any]:
        curved_arcs = [
            s for s in st_strokes
            if s["arcLen"] >= 0.024 and (s["straightness"] <= 0.965 or (s["bbox"][3] - s["bbox"][1]) >= 0.020)
        ]
        tiny_dots = [
            s for s in st_strokes
            if (s["bbox"][2] - s["bbox"][0]) <= 0.008 and (s["bbox"][3] - s["bbox"][1]) <= 0.008
        ]
        loops = [s for s in st_strokes if s.get("isLoop")]
        return {
            "strokeCount": len(st_strokes),
            "curlyArcCount": len(curved_arcs),
            "dotCount": len(tiny_dots),
            "loopCount": len(loops),
        }

    f1 = _count_stage_features(stage1_strokes)
    f2 = _count_stage_features(stage2_strokes)

    stage1_complete = f1["strokeCount"] >= 4 and f1["curlyArcCount"] >= 1
    stage1_has_dipole_and_two_arrows = (f1["strokeCount"] >= 8) or (has_printed_dipole and f1["strokeCount"] >= 3)
    stage2_intermediate_present = f2["strokeCount"] >= 10
    stage2_nucleophile_attack_present = f2["strokeCount"] >= 14 and f2["curlyArcCount"] >= 1

    parts = [
        f"Stage 1 (reactant curly arrows & dipoles): {f1['strokeCount']} student strokes "
        f"(complete={stage1_complete}, dipole_and_bond_cleavage={stage1_has_dipole_and_two_arrows}, preprinted_dipole={has_printed_dipole})",
        f"Stage 2 (intermediate structure, lone pair/charge & second curly arrow): {f2['strokeCount']} student strokes "
        f"(intermediate_drawn={stage2_intermediate_present}, nucleophile_or_protonation_curly_arrow={stage2_nucleophile_attack_present})",
    ]
    return {
        "diagramType": "curly_arrow_mechanism",
        "stage1Complete": stage1_complete,
        "stage1DipoleAndTwoArrows": stage1_has_dipole_and_two_arrows,
        "stage2IntermediatePresent": stage2_intermediate_present,
        "stage2AttackPresent": stage2_nucleophile_attack_present,
        "stage1Strokes": f1["strokeCount"],
        "stage2Strokes": f2["strokeCount"],
        "transcript": f"[On-Device Visual Scan — Curly-Arrow Reaction Mechanism]: {'; '.join(parts)}.",
    }
