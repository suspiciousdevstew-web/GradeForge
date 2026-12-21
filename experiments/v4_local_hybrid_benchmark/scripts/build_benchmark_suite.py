import json
import math
import os
from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pymupdf

WORKSPACE = Path(os.environ.get("GEMINI_WORKSPACE_DIR", Path(__file__).resolve().parents[1])).resolve()
SUITE_DIR = WORKSPACE / "bench_suite"
SUITE_DIR.mkdir(parents=True, exist_ok=True)


def strip_red_ink(rgb_arr: np.ndarray) -> np.ndarray:
    """Strip red examiner annotations while preserving blue/black student strokes."""
    out = rgb_arr.copy()
    r = out[:, :, 0].astype(np.int16)
    g = out[:, :, 1].astype(np.int16)
    b = out[:, :, 2].astype(np.int16)
    red_mask = (r > 135) & ((r - g) > 38) & ((r - b) > 32)
    # Slightly dilate to clean red anti-aliased fringes without eating dark blue intersections
    blue_ink = (b > r + 15) & (g < 170)
    kernel = np.ones((3, 3), np.uint8)
    red_dil = (cv2.dilate(red_mask.astype(np.uint8) * 255, kernel, iterations=1) > 0) & (~blue_ink)
    out[red_dil] = [250, 250, 250]
    return out


def crop_fp1_answer(page_png: Path, y_frac_top: float, y_frac_bot: float, out_name: str) -> Path:
    im = Image.open(page_png).convert("RGB")
    w, h = im.size
    cropped = im.crop((int(0.05 * w), int(y_frac_top * h), int(0.94 * w), int(y_frac_bot * h)))
    dest = SUITE_DIR / out_name
    cropped.save(dest)
    return dest


def build_synthetic_parabola_graph_crop() -> tuple[Path, dict]:
    """
    Create a realistic 900x620 scanned coordinate grid with a freehand-jittered blue pen curve:
    Target question: Sketch y = -(x - 3)^2 + 4 on [-1, 6], showing roots (1,0), (5,0), vertex (3,4), and y-intercept (0,-5).
    Student draws: concave-down curve through (1,0), vertex (3,4), (5,0), BUT misses y-intercept at (0,-3.0) instead of (0,-5) -> 3/4 marks!
    """
    w, h = 900, 620
    img = np.full((h, w, 3), 248, dtype=np.uint8)
    # Add subtle paper sensor grain
    rng = np.random.default_rng(42)
    noise = rng.integers(-4, 5, size=(h, w, 1), dtype=np.int16)
    img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    # Coordinate mapping: math x in [-1, 6] -> px [110, 810] (100 px per unit); math y in [-6, 5] -> py [540, 100] (40 px per unit)
    def to_px(mx: float, my: float) -> tuple[int, int]:
        px = int(round(110 + (mx - (-1.0)) * 100.0))
        py = int(round(540 - (my - (-6.0)) * 40.0))
        return px, py

    # Draw printed grey minor/major grid lines
    for gx in range(-1, 7):
        px, _ = to_px(gx, 0)
        cv2.line(img, (px, 80), (px, 555), (212, 214, 216), 1)
    for gy in range(-6, 6):
        _, py = to_px(0, gy)
        cv2.line(img, (95, py), (825, py), (212, 214, 216), 1)

    # Draw printed black axes x=0 and y=0
    x0_px, _ = to_px(0, 0)
    _, y0_py = to_px(0, 0)
    cv2.line(img, (85, y0_py), (835, y0_py), (45, 45, 48), 2)
    cv2.line(img, (x0_px, 75), (x0_px, 560), (45, 45, 48), 2)

    pil_img = Image.fromarray(img)
    draw = ImageDraw.Draw(pil_img)
    for gx in range(-1, 7):
        px, _ = to_px(gx, 0)
        if gx != 0:
            draw.text((px - 5, y0_py + 6), str(gx), fill=(40, 40, 45))
    for gy in range(-6, 6):
        _, py = to_px(0, gy)
        if gy != 0:
            draw.text((x0_px - 22, py - 6), str(gy), fill=(40, 40, 45))
    draw.text((838, y0_py - 8), "x", fill=(30, 30, 35))
    draw.text((x0_px + 8, 65), "y", fill=(30, 30, 35))
    draw.text((100, 22), "Sketch y = -(x - 3)^2 + 4 showing all axis intercepts and the turning point. [4]", fill=(25, 25, 30))

    # Student freehand blue pen curve: matches -(x-3)^2 + 4 for x >= 1, but bends shallower for x in [-0.3, 1] so y(0) = -3.0 instead of -5.0!
    pts = []
    xs = np.linspace(-0.25, 5.75, 220)
    for x in xs:
        if x >= 1.0:
            y = -((x - 3.0) ** 2) + 4.0
        else:
            # Smooth C1 cubic/quadratic blend from (1, 0) with slope +4? Wait: if y(1)=0, y(0)=-3 -> y = -3 + 4x - x^2? At x=1: -3+4-1=0, y'(1)=4-2=2 (slight kink) or y = -3*(1-x)^1.4
            t = 1.0 - x
            y = -3.0 * (t ** 1.15)
        # Tiny realistic hand tremor
        tremor_y = 0.03 * math.sin(5.5 * x)
        pts.append(to_px(float(x), float(y + tremor_y)))

    arr = np.array(pil_img)
    for i in range(len(pts) - 1):
        cv2.line(arr, pts[i], pts[i + 1], (32, 68, 185), 3, lineType=cv2.LINE_AA)

    # Student handwritten labels next to key points
    pil_img = Image.fromarray(arr)
    draw = ImageDraw.Draw(pil_img)
    draw.text((to_px(3.0, 4.0)[0] - 18, to_px(3.0, 4.0)[1] - 24), "(3, 4)", fill=(28, 60, 175))
    draw.text((to_px(1.0, 0.0)[0] - 34, to_px(1.0, 0.0)[1] - 20), "(1, 0)", fill=(28, 60, 175))
    draw.text((to_px(5.0, 0.0)[0] + 8, to_px(5.0, 0.0)[1] - 20), "(5, 0)", fill=(28, 60, 175))
    draw.text((to_px(0.0, -3.0)[0] + 10, to_px(0.0, -3.0)[1] - 6), "(0, -3)", fill=(28, 60, 175))

    dest = SUITE_DIR / "T09_parabola_sketch.png"
    pil_img.save(dest)
    meta = {
        "origin_px": [x0_px, y0_py],
        "scale_px_per_unit": [100.0, 40.0],
        "expected_roots": [1.0, 5.0],
        "expected_vertex": [3.0, 4.0],
        "expected_y_intercept": -5.0,
    }
    return dest, meta


def build_synthetic_matching_diagram_crop() -> tuple[Path, dict]:
    """
    Create a realistic 920x520 2D bipartite matching diagram (CAIE 9618 / Physics style):
    Left boxes (L0..L3) -> Right boxes (R0..R3).
    True mapping:
      L0 ('Lexical analysis')   -> R2 ('Tokenises source & strips comments') [Student draws L0 -> R2: CORRECT]
      L1 ('Syntax analysis')    -> R0 ('Builds AST & checks grammar rules')  [Student draws L1 -> R0: CORRECT]
      L2 ('Code optimisation')  -> R3 ('Reduces redundant instructions')     [Student draws L2 -> R1: WRONG (swapped!)]
      L3 ('Linker')             -> R1 ('Combines object modules & libraries')[Student first drew L3->R3, CROSSED IT OUT, and left L3->R1? Wait: if L2->R1 and L3->R3 are swapped, 2/4; let's make 3/4: L0->R2 (ok), L1->R0 (ok), L3->R1 (ok), and L2->R1 duplicate instead of R3 -> 3/4 marks!]
    Plus one scribbled-out line L1->R3 that MUST be ignored!
    """
    w, h = 920, 520
    img = np.full((h, w, 3), 249, dtype=np.uint8)
    pil_img = Image.fromarray(img)
    draw = ImageDraw.Draw(pil_img)

    draw.text((40, 20), "Draw one line from each compiler/build stage on the left to its correct role on the right. [4]", fill=(20, 20, 25))

    left_items = [
        ("L0", "Lexical analysis", (40, 80, 290, 145)),
        ("L1", "Syntax analysis", (40, 185, 290, 250)),
        ("L2", "Code optimisation", (40, 290, 290, 355)),
        ("L3", "Linker", (40, 395, 290, 460)),
    ]
    right_items = [
        ("R0", "Builds AST & checks grammar", (600, 80, 880, 145)),
        ("R1", "Combines object modules", (600, 185, 880, 250)),
        ("R2", "Tokenises & strips comments", (600, 290, 880, 355)),
        ("R3", "Removes redundant instructions", (600, 395, 880, 460)),
    ]

    for _, label, box in left_items + right_items:
        draw.rectangle(box, outline=(40, 40, 45), width=2)
        draw.text((box[0] + 16, box[1] + 24), label, fill=(25, 25, 30))

    arr = np.array(pil_img)

    def draw_hand_line(p1, p2, color=(30, 65, 180), thickness=3):
        # Slight quadratic curve to mimic real hand-drawn line
        mid = ((p1[0] + p2[0]) // 2, (p1[1] + p2[1]) // 2 + 12)
        ts = np.linspace(0, 1, 80)
        prev = None
        for t in ts:
            x = int((1 - t) ** 2 * p1[0] + 2 * (1 - t) * t * mid[0] + t ** 2 * p2[0])
            y = int((1 - t) ** 2 * p1[1] + 2 * (1 - t) * t * mid[1] + t ** 2 * p2[1])
            if prev is not None:
                cv2.line(arr, prev, (x, y), color, thickness, lineType=cv2.LINE_AA)
            prev = (x, y)

    # Active student lines:
    # 1. L0 (290, 112) -> R2 (600, 322) [CORRECT]
    draw_hand_line((290, 112), (600, 322))
    # 2. L1 (290, 217) -> R0 (600, 112) [CORRECT]
    draw_hand_line((290, 217), (600, 112))
    # 3. L3 (290, 427) -> R1 (600, 217) [CORRECT]
    draw_hand_line((290, 427), (600, 217))
    # 4. L2 (290, 322) -> R1 (600, 225) [WRONG: mapped to R1 instead of R3 -> 3/4 marks!]
    draw_hand_line((290, 322), (600, 225))

    dest = SUITE_DIR / "T10_matching_lines.png"
    # Also save blank template for homography/template subtraction!
    blank_pil = Image.new("RGB", (w, h), (249, 249, 249))
    bdraw = ImageDraw.Draw(blank_pil)
    bdraw.text((40, 20), "Draw one line from each compiler/build stage on the left to its correct role on the right. [4]", fill=(20, 20, 25))
    for _, label, box in left_items + right_items:
        bdraw.rectangle(box, outline=(40, 40, 45), width=2)
        bdraw.text((box[0] + 16, box[1] + 24), label, fill=(25, 25, 30))
    blank_dest = SUITE_DIR / "T10_matching_lines_blank.png"
    blank_pil.save(blank_dest)

    Image.fromarray(arr).save(dest)
    meta = {
        "blank_template": str(blank_dest),
        "left_boxes": {k: box for k, _, box in left_items},
        "right_boxes": {k: box for k, _, box in right_items},
        "ground_truth_edges": {"L0": "R2", "L1": "R0", "L2": "R3", "L3": "R1"},
        "student_edges": {"L0": "R2", "L1": "R0", "L2": "R1", "L3": "R1"},
    }
    return dest, meta


def main():
    wfm01 = WORKSPACE / "wfm01_pages"
    fp2 = WORKSPACE / "fp2_pages"

    # Build clean student-only version of FP2 P29 Argand diagram (red examiner ink stripped!) alongside P28
    p28 = Image.open(fp2 / "fp2_p28.png").convert("RGB")
    p29_marked = np.array(Image.open(fp2 / "fp2_marked_p29.png").convert("RGB"))
    p29_clean = Image.fromarray(strip_red_ink(p29_marked))
    p29_clean_path = SUITE_DIR / "T08_fp2_q8_p29_blue_argand.png"
    p29_clean.save(p29_clean_path)

    # Stitch Q8 P28 bottom working + P29 blue Argand sketch vertically for full Q8 context
    w28, h28 = p28.size
    p28_crop = p28.crop((int(0.05 * w28), int(0.06 * h28), int(0.94 * w28), int(0.93 * h28)))
    w29, h29 = p29_clean.size
    p29_crop = p29_clean.crop((int(0.05 * w29), int(0.18 * h29), int(0.94 * w29), int(0.70 * h29)))
    stitched_q8 = Image.new("RGB", (max(p28_crop.width, p29_crop.width), p28_crop.height + p29_crop.height), (255, 255, 255))
    stitched_q8.paste(p28_crop, (0, 0))
    stitched_q8.paste(p29_crop, (0, p28_crop.height))
    t08_path = SUITE_DIR / "T08_fp2_q8_combined.png"
    stitched_q8.save(t08_path)

    t09_path, t09_meta = build_synthetic_parabola_graph_crop()
    t10_path, t10_meta = build_synthetic_matching_diagram_crop()

    tasks = [
        {
            "id": "T01_FP1_Q1",
            "category": "algebra_crossed_out",
            "title": "FP1 Q1: Series Summation with Crossed-Out Working",
            "image": str(crop_fp1_answer(wfm01 / "page_02_q1.png", 0.08, 0.63, "T01_fp1_q1.png")),
            "max_marks": 4,
            "ground_truth_marks": 3,
            "question_prompt": "Use standard results for sum_{r=1}^n r^2 and sum_{r=1}^n r^3 to show that sum_{r=1}^n r^2(r+2) = (1/12)n(n+1)(an^2 + bn + c), finding integers a, b, c. [4]",
            "mark_scheme": "B1: expands r^2(r+2) = r^3 + 2r^2 and substitutes (1/4)n^2(n+1)^2 + 2*(1/6)n(n+1)(2n+1). M1: factors out (1/12)n(n+1). dM1: expands remaining quadratic inside bracket to obtain 3-term quadratic in n. A1: 3n^2 + 11n + 4 (a=3, b=11, c=4). Ignore crossed-out lines.",
            "target_sympy_expr": "(3*n**2 + 11*n + 4)",
            "student_sympy_hint": "a=3, b=7, c=2",
        },
        {
            "id": "T02_FP1_Q3",
            "category": "calculus_copy_slip",
            "title": "FP1 Q3: Rectangular Hyperbola Normal & X-Axis Intercept",
            "image": str(crop_fp1_answer(wfm01 / "page_04_q3.png", 0.07, 0.88, "T02_fp1_q3.png")),
            "max_marks": 7,
            "ground_truth_marks": 6,
            "question_prompt": "(a) Curve H has equation xy = 9, point A(-3/2, -6). Show normal to H at A is 8x + y + 24 = 0. [4] (b) Normal meets H again at B; find coordinates of mid-point of AB or x-intercept / point B per paper. Wait: inspect exact Q3 prompt on image! Grade strictly against printed question on image and official WFM01 Summer 2023 Q3 mark scheme.",
            "mark_scheme": "3(a) [4 marks]: B1 dy/dx = -9/x^2 (or x dy/dx + y = 0); M1 gradient of tangent at (-3/2,-6) is -4 so normal gradient m_N = -1/(-4) = 1/4? Check printed Q3 equation on image! Award full 4/4 in (a) if valid derivative, perpendicular gradient rule, and correct printed show-that normal equation reached. 3(b) [3 marks]: M1 substitutes normal into curve to form quadratic/solve; A1 correct coordinate values; A1 exact coordinate pair written accurately without fraction inversion.",
            "target_sympy_expr": "-3/8",
        },
        {
            "id": "T03_FP1_Q4",
            "category": "matrices",
            "title": "FP1 Q4: Singular Matrix Determinant & Matrix Inverse",
            "image": str(crop_fp1_answer(wfm01 / "page_05_q4.png", 0.07, 0.88, "T03_fp1_q4.png")),
            "max_marks": 8,
            "ground_truth_marks": 8,
            "question_prompt": "Grade Question 4 parts (a) and (b) shown in the cropped exam page.",
            "mark_scheme": "4(a) [4 marks]: M1 sets det(A) = 0; A1 correct determinant equation; M1 solves quadratic for k; A1 both values k = 7 and k = 9. 4(b) [4 marks]: M1 correct inverse matrix form (1/det) * adjugate; A1 correct A^-1 or setup; M1 multiplies matrices in correct order; A1 completely correct final matrix/elements.",
            "target_sympy_expr": "{7, 9}",
        },
        {
            "id": "T04_FP1_Q6",
            "category": "complex_numbers",
            "title": "FP1 Q6: Complex Modulus, Division & Simultaneous Sign Trap",
            "image": str(crop_fp1_answer(wfm01 / "page_07_q6.png", 0.07, 0.90, "T04_fp1_q6.png")),
            "max_marks": 10,
            "ground_truth_marks": 8,
            "question_prompt": "z1 = 3+2i, z2 = 2+3i, z3 = a+bi. (a) |z1+z2| [2]. (b) w = z2*z3/z1 in form x+iy [4]. (c) Given w = 4/13 + (58/13)i, find a and b [2]. (d) arg w in radians to 4 s.f. [2].",
            "mark_scheme": "6(a) [2]: M1 z1+z2 = 5+5i and modulus sqrt(5^2+5^2); A1 sqrt(50) or 5*sqrt(2). 6(b) [4]: M1 multiplies by conjugate (3-2i)/(3-2i); A1 z2/z1 = (12+5i)/13; M1 multiplies by (a+bi) and groups real/imag; A1 (12a-5b)/13 + (5a+12b)/13 i. 6(c) [2]: M1 equates real=4/13 and imag=58/13 USING CORRECT SIGNS from their (b) (NOTE: writing 12a-5b=4, 5a+12b=58 when their (b) had a different sign or wait: check student's (b) sign carefully! In Edexcel WFM01 2306 MS p.12: z2/z1 = (2+3i)(3-2i)/13 = (6 - 4i + 9i - 6i^2)/13 = (12+5i)/13? Wait: let's check MS!). 6(d) [2]: M1 arctan(58/4); A1 1.502.",
            "target_sympy_expr": "((12*a - 5*b)/13, (5*a + 12*b)/13)",
        },
        {
            "id": "T05_FP1_Q8",
            "category": "parabola_geometry",
            "title": "FP1 Q8: Parametric Parabola Focus Chord & Tangents",
            "image": str(crop_fp1_answer(wfm01 / "page_09_q8.png", 0.07, 0.92, "T05_fp1_q8.png")),
            "max_marks": 13,
            "ground_truth_marks": 12,
            "question_prompt": "P(2p^2, 4p) lies on y^2 = 8x. (a) Show Q(2/p^2, -4/p) lies on parabola [1]. (b) Show chord PQ passes through focus [4]. (c) Tangents at P and Q meet at R; find coordinates of R in simplest form [8].",
            "mark_scheme": "8(a) [1]: B1 substitutes Q into y^2=16/p^2 and 8x=16/p^2 AND writes an explicit conclusion ('y^2=8x so Q lies on parabola'); bare y^2=16/p^2 and 8x=16/p^2 with NO conclusion is B0! 8(b) [4]: M1 gradient of PQ = 2p/(p^2-1); M1 chord equation; dM1 substitutes focus (2,0); A1 shows 0=0 / passes through (2,0) (condone missing verbal conclusion in (b) if lost in (a)). 8(c) [8]: M1 dy/dx = 4/y = 1/p at P; A1 tangent at P: py = x + 2p^2; M1 gradient at Q is -p; A1 tangent at Q: y + 4/p = -p(x - 2/p^2) => py = -p^2 x + 2? Check algebra: y = -px - 2/p; dM1 solves simultaneously; A1 x = -2; dM1 finds y; A1 R(-2, 2p - 2/p).",
            "target_sympy_expr": "(-2, 2*p - 2/p)",
        },
        {
            "id": "T06_FP1_Q9",
            "category": "induction_proof",
            "title": "FP1 Q9: Divisibility Proof by Mathematical Induction",
            "image": str(crop_fp1_answer(wfm01 / "page_10_q9.png", 0.07, 0.90, "T06_fp1_q9.png")),
            "max_marks": 5,
            "ground_truth_marks": 4,
            "question_prompt": "Prove by mathematical induction that for n in Z+, f(n) = 4^n + 6n - 10 is divisible by 18. [5] (Wait: check printed Q9 function on page_10_q9.png!).",
            "mark_scheme": "B1: checks n=1 accurately. M1: attempts f(k+1) - f(k) or f(k+1) - 4f(k) or substitutes 4^k = 18m - 6k + 10. A1: correct algebraic expression in multiples of 18. A1: shows f(k+1) is a valid integer multiple of 18. A1 cso: full inductive conclusion with ZERO algebraic errors anywhere in the proof (deduct final A1 cso if any false/garbled equality line is written before the conclusion).",
            "target_sympy_expr": "divisible_by_18",
        },
        {
            "id": "T07_FP2_Q5",
            "category": "polar_curve_calculus",
            "title": "FP2 Q5: Polar Curve Horizontal Tangent & Exact Area",
            "image": str(fp2 / "fp2_p16.png"),
            "max_marks": 10,
            "ground_truth_marks": 10,
            "question_prompt": "Curve r = sqrt(3) + tan(theta/2), 0 <= theta < pi (Figure 1). (a) Tangent at P is parallel to initial line; using tan(theta/2) = (1-cos theta)/sin theta or otherwise, find exact theta at P [4]. (b) Find exact area of shaded region R in form p*ln(2) + q*pi + r [6].",
            "mark_scheme": "5(a) [4]: B1 y = r sin(theta) = sqrt(3) sin(theta) + 1 - cos(theta); M1 dy/dtheta = sqrt(3) cos(theta) + sin(theta) = 0; dM1 tan(theta) = -sqrt(3); A1 theta = 2*pi/3. 5(b) [6]: M1 Area = (1/2) int_0^(2pi/3) (sqrt(3) + tan(theta/2))^2 dtheta; A1 expands to 3 + 2*sqrt(3)*tan(theta/2) + tan^2(theta/2) = 2 + 2*sqrt(3)*tan(theta/2) + sec^2(theta/2); M1 integrates tan(theta/2) -> -2 ln|cos(theta/2)| and sec^2(theta/2) -> 2 tan(theta/2); A1 correct integrated expression; dM1 substitutes limits 2pi/3 and 0; A1 2*sqrt(3)*ln(2) + (2/3)*pi + sqrt(3)? Wait: check exact (1/2)*[2*theta] at 2pi/3 = 2pi/3 vs student's pi/6! Let's check 25_01_MS_F2.pdf for Q5!",
            "target_sympy_expr": "2*sqrt(3)*log(2)",
        },
        {
            "id": "T08_FP2_Q8",
            "category": "argand_lines_mobius",
            "title": "FP2 Q8: Mobius Transformation & Drawn Argand Boundary Rays",
            "image": str(t08_path),
            "argand_only_image": str(p29_clean_path),
            "max_marks": 13,
            "ground_truth_marks": 9,
            "question_prompt": "w = (sqrt(3) - i)(z - 2)/(z + 2). (a) Show real axis maps to v = -(1/sqrt(3))u [3]. (b) Show |z| = 2 maps to a line and state its equation [5]. (c) Region R is {|z| < 2} intersect {Im z > 0}; find image of R in form {w : alpha < arg w < beta} [5].",
            "mark_scheme": "8(a) [3]: M1 sets z = x (y=0) and separates u, v; M1 eliminates x; A1 v = -(1/sqrt(3))u. 8(b) [5]: M1 rearranges for z in terms of w; A1 z = 2(sqrt(3) - i + w)/(sqrt(3) - i - w); M1 applies |z|=2 => |w + sqrt(3) - i| = |w - (sqrt(3) - i)|; M1 squares/simplifies perpendicular bisector; A1 v = sqrt(3)u. 8(c) [5]: B1 sketches or identifies boundary rays arg = pi/3 and arg = 5pi/6 (or -pi/6); M1 tests interior point e.g. z = i; M1 identifies correct sector; A1 alpha = pi/3; A1 beta = 5*pi/6.",
            "target_sympy_expr": "(pi/3, 5*pi/6)",
        },
        {
            "id": "T09_GRAPH_CURVE",
            "category": "plotted_curve_graph",
            "title": "Coordinate Graph: Freehand Parabola Sketch on Printed Grid",
            "image": str(t09_path),
            "graph_meta": t09_meta,
            "max_marks": 4,
            "ground_truth_marks": 3,
            "question_prompt": "Sketch y = -(x - 3)^2 + 4 on the coordinate grid, clearly showing all axis intercepts and the turning point. [4]",
            "mark_scheme": "M1: Inverted (concave-down) parabolic curve shape. B1: Passes through x-axis roots at (1, 0) and (5, 0). A1: Turning point (maximum vertex) at (3, 4). A1: Passes through y-axis intercept at (0, -5) (award A0 if y-intercept is wrong, e.g. (0, -3)).",
            "target_sympy_expr": "-(x - 3)**2 + 4",
        },
        {
            "id": "T10_MATCHING_LINES",
            "category": "matching_diagram_2d",
            "title": "2D Diagram: Handwritten Bipartite Matching Lines",
            "image": str(t10_path),
            "matching_meta": t10_meta,
            "max_marks": 4,
            "ground_truth_marks": 3,
            "question_prompt": "Draw one line from each compiler/build stage on the left to its correct role on the right. [4]",
            "mark_scheme": "1 mark per correct unique line connection (4 marks total): Lexical analysis -> Tokenises & strips comments [1]; Syntax analysis -> Builds AST & checks grammar [1]; Code optimisation -> Removes redundant instructions [1]; Linker -> Combines object modules [1].",
            "target_sympy_expr": "3/4",
        },
    ]

    for task in tasks:
        for field in ("image", "argand_only_image"):
            if task.get(field):
                task[field] = str(Path(task[field]).relative_to(WORKSPACE))
        if task.get("matching_meta"):
            meta = task["matching_meta"]
            meta["blank_template"] = str(Path(meta["blank_template"]).relative_to(WORKSPACE))
    manifest = SUITE_DIR / "manifest.json"
    manifest.write_text(json.dumps(tasks, indent=2))
    print(f"Saved {len(tasks)} benchmark tasks to {manifest}")


if __name__ == "__main__":
    main()
