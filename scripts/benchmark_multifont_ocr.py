# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Zero-token stress benchmark testing GradeForge on-device OCR and rule/hybrid grading
across 15 diverse student fonts (print, mono, serif, handwriting, cursive, calligraphy, CJK)
under clean and degraded scan conditions (faint HB pencil, corner shadows, blue rules, -3.5 deg skew).
"""

from __future__ import annotations

import re
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gradeforge.ocr_enhance import extract_domain_ocr_vocabulary, run_apple_vision_ocr, set_active_ocr_vocabulary
from gradeforge.rubric import grade_with_rules
from gradeforge.schemas import ExtractedDocument

FONT_SPECS: list[tuple[str, str, int]] = [
    ("Helvetica", "/System/Library/Fonts/Helvetica.ttc", 34),
    ("Times", "/System/Library/Fonts/Supplemental/Times New Roman.ttf", 34),
    ("Menlo", "/System/Library/Fonts/Menlo.ttc", 28),
    ("BradleyHand", "/System/Library/Fonts/Supplemental/Bradley Hand Bold.ttf", 34),
    ("Chalkboard", "/System/Library/Fonts/Supplemental/Chalkboard.ttc", 32),
    ("Noteworthy", "/System/Library/Fonts/Noteworthy.ttc", 32),
    ("MarkerFelt", "/System/Library/Fonts/MarkerFelt.ttc", 33),
    ("SnellRoundhand", "/System/Library/Fonts/Supplemental/SnellRoundhand.ttc", 34),
    ("BrushScript", "/System/Library/Fonts/Supplemental/Brush Script.ttf", 36),
    ("AppleChancery", "/System/Library/Fonts/Supplemental/Apple Chancery.ttf", 34),
    ("ComicSans", "/System/Library/Fonts/Supplemental/Comic Sans MS.ttf", 32),
    ("Papyrus", "/System/Library/Fonts/Supplemental/Papyrus.ttc", 32),
    ("Trattatello", "/System/Library/Fonts/Supplemental/Trattatello.ttf", 34),
    ("Zapfino", "/System/Library/Fonts/Zapfino.ttf", 22),
]

CJK_FONT_PATH = "/System/Library/Fonts/Supplemental/Songti.ttc"


def _doc(name: str, text: str, role: str) -> ExtractedDocument:
    return ExtractedDocument(fileName=name, role=role, text=text, charCount=len(text), extractionMethod="text")


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _wrap_text_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_px: int) -> list[str]:
    out: list[str] = []
    is_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
    for raw_ln in text.splitlines():
        s = raw_ln.strip()
        if not s:
            continue
        if is_cjk:
            cur = ""
            for ch in s:
                if draw.textlength(cur + ch, font=font) > max_px and cur:
                    out.append(cur)
                    cur = ch
                else:
                    cur += ch
            if cur:
                out.append(cur)
        else:
            cur = ""
            for word in s.split(" "):
                cand = f"{cur} {word}".strip() if cur else word
                if draw.textlength(cand, font=font) > max_px and cur:
                    out.append(cur)
                    cur = word
                else:
                    cur = cand
            if cur:
                out.append(cur)
    return out


def render_script_page(text: str, font_path: str, font_size: int, *, degraded: bool = False) -> Image.Image:
    """Render an A4 portrait student script image, optionally applying shadow, pencil contrast, blue lines, and skew."""
    width, height = 1654, 2100
    bg = (248, 249, 252) if degraded else (255, 255, 255)
    im = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(im)
    line_step = 58
    if degraded:
        for ry in range(96, height - 80, line_step):
            draw.line([(60, ry), (width - 60, ry)], fill=(176, 200, 232), width=2)

    font = ImageFont.truetype(font_path, font_size)
    ink = (118, 120, 126) if degraded else (18, 18, 18)
    wrapped = _wrap_text_lines(draw, text, font, max_px=width - 190)
    yy = 92
    for ln in wrapped:
        if yy > height - 100:
            break
        draw.text((92, yy), ln, fill=ink, font=font)
        yy += line_step

    if degraded:
        arr = np.asarray(im, dtype=np.float32)
        h_px, w_px = arr.shape[:2]
        gx = np.linspace(1.0, 0.42, w_px, dtype=np.float32)[None, :]
        gy = np.linspace(0.98, 0.56, h_px, dtype=np.float32)[:, None]
        im = Image.fromarray(np.clip(arr * (gx * gy)[:, :, None], 0, 255).astype(np.uint8), mode="RGB")
        im = im.rotate(-3.5, resample=Image.BICUBIC, expand=False, fillcolor=(235, 235, 238))
    return im


def run_benchmark() -> int:
    """Run zero-token multi-font OCR & rule-grading benchmark across workspace samples."""
    cs_dir = ROOT / "samples" / "cs_9618_single"
    cs_ms = (cs_dir / "cs_9618_mark_scheme.txt").read_text(encoding="utf-8")
    cs_ans = (cs_dir / "students" / "Alex_Rivera_CS9618.txt").read_text(encoding="utf-8")
    gt_cs = grade_with_rules(
        student_documents=[_doc("gt.txt", cs_ans, "student_paper")],
        mark_scheme_document=_doc("ms.txt", cs_ms, "mark_scheme"),
        marker_specs_document=None,
        max_marks=10.0,
    )
    print(f"=== 1. CS 9618 14-FONT CLEAN + DEGRADED BENCHMARK (Ground Truth Rule Score = {gt_cs.totalAwarded}/{gt_cs.maxMarks}) ===")
    set_active_ocr_vocabulary(extract_domain_ocr_vocabulary(cs_ms))

    clean_sims: list[float] = []
    deg_sims: list[float] = []
    for name, fpath, fsize in FONT_SPECS:
        if not Path(fpath).exists():
            continue
        im_c = render_script_page(cs_ans, fpath, fsize, degraded=False)
        t0 = time.perf_counter()
        txt_c, _, _ = run_apple_vision_ocr(im_c)
        dt_c = (time.perf_counter() - t0) * 1000.0
        sim_c = SequenceMatcher(None, _norm_ws(cs_ans), _norm_ws(txt_c), autojunk=False).ratio()
        res_c = grade_with_rules(
            student_documents=[_doc("s.txt", txt_c, "student_paper")],
            mark_scheme_document=_doc("ms.txt", cs_ms, "mark_scheme"),
            marker_specs_document=None,
            max_marks=10.0,
        )
        clean_sims.append(sim_c)

        im_d = render_script_page(cs_ans, fpath, fsize, degraded=True)
        t0 = time.perf_counter()
        txt_d, _, _ = run_apple_vision_ocr(im_d)
        dt_d = (time.perf_counter() - t0) * 1000.0
        sim_d = SequenceMatcher(None, _norm_ws(cs_ans), _norm_ws(txt_d), autojunk=False).ratio()
        res_d = grade_with_rules(
            student_documents=[_doc("s.txt", txt_d, "student_paper")],
            mark_scheme_document=_doc("ms.txt", cs_ms, "mark_scheme"),
            marker_specs_document=None,
            max_marks=10.0,
        )
        deg_sims.append(sim_d)
        print(
            f"  {name:14s} | CLEAN {dt_c:5.0f}ms sim={sim_c:.3f} score={res_c.totalAwarded:4.1f}/{res_c.maxMarks:.1f}"
            f" | DEG {dt_d:5.0f}ms sim={sim_d:.3f} score={res_d.totalAwarded:4.1f}/{res_d.maxMarks:.1f}"
        )

    print(f"  Mean CLEAN sim: {sum(clean_sims) / max(1, len(clean_sims)):.3f} | Mean DEG sim: {sum(deg_sims) / max(1, len(deg_sims)):.3f}")

    # 2. CJK Physics Font Benchmark
    zh_dir = ROOT / "samples" / "zh_physics_single"
    zh_ms = (zh_dir / "zh_physics_scheme.txt").read_text(encoding="utf-8")
    zh_ans = (zh_dir / "students" / "Lin_Wei_Physics.txt").read_text(encoding="utf-8")
    if Path(CJK_FONT_PATH).exists():
        print("\n=== 2. CJK CHINESE PHYSICS BENCHMARK (Songti SC) ===")
        for use_vocab in (False, True):
            set_active_ocr_vocabulary(extract_domain_ocr_vocabulary(zh_ms) if use_vocab else [])
            for deg in (False, True):
                im_z = render_script_page(zh_ans, CJK_FONT_PATH, 34, degraded=deg)
                t0 = time.perf_counter()
                txt_z, _, _ = run_apple_vision_ocr(im_z)
                dt_z = (time.perf_counter() - t0) * 1000.0
                sim_z = SequenceMatcher(None, _norm_ws(zh_ans), _norm_ws(txt_z), autojunk=False).ratio()
                res_z = grade_with_rules(
                    student_documents=[_doc("zh.txt", txt_z, "student_paper")],
                    mark_scheme_document=_doc("ms.txt", zh_ms, "mark_scheme"),
                    marker_specs_document=None,
                    max_marks=10.0,
                )
                mode = "DEG  " if deg else "CLEAN"
                print(
                    f"  Songti_CJK vocab={str(use_vocab):5s} {mode} | {dt_z:5.0f}ms sim={sim_z:.3f} score={res_z.totalAwarded:4.1f}/{res_z.maxMarks:.1f}"
                )

    # 3. Biology Class Batch Handwriting Simulation
    bio_dir = ROOT / "samples" / "biology_class_batch"
    bio_ms = (bio_dir / "bio_unit4_scheme.txt").read_text(encoding="utf-8")
    bio_students = sorted((bio_dir / "students").glob("*.txt"))
    set_active_ocr_vocabulary(extract_domain_ocr_vocabulary(bio_ms))
    hw_fonts = [
        ("BradleyHand", "/System/Library/Fonts/Supplemental/Bradley Hand Bold.ttf", 34),
        ("Noteworthy", "/System/Library/Fonts/Noteworthy.ttc", 32),
        ("Chalkboard", "/System/Library/Fonts/Supplemental/Chalkboard.ttc", 32),
    ]
    print("\n=== 3. BIOLOGY CLASS BATCH HANDWRITING OCR BENCHMARK ===")
    for idx, st_file in enumerate(bio_students):
        st_txt = st_file.read_text(encoding="utf-8")
        fname, fpath, fsize = hw_fonts[idx % len(hw_fonts)]
        if not Path(fpath).exists():
            continue
        im_b = render_script_page(st_txt, fpath, fsize, degraded=True)
        t0 = time.perf_counter()
        ocr_b, _, _ = run_apple_vision_ocr(im_b)
        dt_b = (time.perf_counter() - t0) * 1000.0
        sim_b = SequenceMatcher(None, _norm_ws(st_txt), _norm_ws(ocr_b), autojunk=False).ratio()
        print(f"  {st_file.name:28s} ({fname:11s}, DEG): {dt_b:5.0f}ms sim={sim_b:.3f}")

    # 4. Real Handwritten Math & CS Bench Suite Speed + Health Check
    suite_dir = ROOT / "experiments" / "v4_local_hybrid_benchmark" / "bench_suite"
    set_active_ocr_vocabulary([])
    print("\n=== 4. REAL BENCH SUITE IMAGES OCR CHECK (13 IMAGES) ===")
    suite_times: list[float] = []
    suite_confs: list[float] = []
    for png in sorted(suite_dir.glob("*.png")):
        with Image.open(png) as im_p:
            t0 = time.perf_counter()
            _, conf_p, wc_p = run_apple_vision_ocr(im_p.convert("RGB"))
            dt_p = (time.perf_counter() - t0) * 1000.0
        suite_times.append(dt_p)
        suite_confs.append(conf_p)
        print(f"  {png.name:32s}: {dt_p:6.1f}ms conf={conf_p:5.1f} words={wc_p}")
    print(f"  Mean Bench Suite latency: {sum(suite_times) / max(1, len(suite_times)):.1f}ms | Mean conf: {sum(suite_confs) / max(1, len(suite_confs)):.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_benchmark())
