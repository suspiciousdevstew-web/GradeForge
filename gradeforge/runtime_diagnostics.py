# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Bundled runtime health & out-of-the-box offline engine diagnostics."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .api_catalog import _default_ca_bundle
from .config import DATA_DIR, DB_FILE
from .db import connect_db
from .extraction import (
    apple_vision_available,
    pymupdf_available,
    tesseract_available,
    tesseract_binary_path,
    tesseract_tessdata_path,
    tesseract_version,
)
from .local_vlm import resolve_llama_server_binary


def _make_probe_image():
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (320, 72), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((16, 24), "2x + 10 = 0", fill=(0, 0, 0))
    return img


def _list_tesseract_languages() -> list[str]:
    binary = tesseract_binary_path()
    if not binary:
        return []
    env = dict(os.environ)
    tessdata = tesseract_tessdata_path()
    if tessdata:
        env["TESSDATA_PREFIX"] = tessdata
    try:
        res = subprocess.run([binary, "--list-langs"], env=env, capture_output=True, text=True, timeout=8)
        if res.returncode != 0:
            return []
        langs: list[str] = []
        for raw in (res.stdout or "").splitlines():
            line = raw.strip()
            if not line or line.lower().startswith("list of available"):
                continue
            langs.append(line)
        return sorted(set(langs))
    except Exception:
        return []


def _check_rapidocr(*, run_probe: bool) -> dict[str, Any]:
    info: dict[str, Any] = {"available": False, "onnxModels": [], "probeOk": False}
    try:
        import rapidocr_onnxruntime

        pkg_dir = Path(rapidocr_onnxruntime.__file__).resolve().parent
        models = sorted(p.name for p in (pkg_dir / "models").glob("*.onnx")) if (pkg_dir / "models").is_dir() else []
        info["onnxModels"] = models
        info["available"] = len(models) >= 3
        if run_probe and info["available"]:
            import numpy as np

            from rapidocr_onnxruntime import RapidOCR

            eng = RapidOCR()
            res, _ = eng(np.asarray(_make_probe_image()))
            info["probeOk"] = bool(res)
            info["probeSample"] = " ".join(str(row[1]) for row in (res or [])[:3])[:80]
    except Exception as exc:
        info["error"] = str(exc)[:180]
    return info


def _check_tesseract(*, run_probe: bool) -> dict[str, Any]:
    avail = tesseract_available()
    langs = _list_tesseract_languages() if avail else []
    info: dict[str, Any] = {
        "available": avail,
        "version": tesseract_version(),
        "binary": tesseract_binary_path(),
        "tessdataPath": tesseract_tessdata_path(),
        "languages": langs,
        "probeOk": False,
    }
    if run_probe and avail:
        try:
            binary = tesseract_binary_path()
            tessdata = tesseract_tessdata_path()
            env = dict(os.environ)
            if tessdata:
                env["TESSDATA_PREFIX"] = tessdata
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                img_path = Path(tf.name)
            try:
                _make_probe_image().save(img_path, format="PNG")
                res = subprocess.run(
                    [str(binary), str(img_path), "stdout", "--psm", "6"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=12,
                )
                txt = (res.stdout or "").strip()
                info["probeOk"] = (res.returncode == 0) and bool(txt)
                info["probeSample"] = txt[:80]
                if res.returncode != 0 and res.stderr:
                    info["error"] = res.stderr.strip()[:180]
            finally:
                img_path.unlink(missing_ok=True)
        except Exception as exc:
            info["error"] = str(exc)[:180]
    return info


def _check_pdf_and_math(*, run_probe: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "pymupdfAvailable": pymupdf_available(),
        "opencvAvailable": False,
        "sympyAvailable": False,
        "sympyProbeOk": False,
    }
    try:
        import cv2  # noqa: F401

        out["opencvAvailable"] = True
    except Exception:
        pass
    try:
        import sympy as sp

        out["sympyAvailable"] = True
        if run_probe:
            x = sp.Symbol("x")
            out["sympyProbeOk"] = bool(sp.simplify((x**2 - 1) / (x - 1) - (x + 1)) == 0)
    except Exception:
        pass
    return out


def _check_classifiers() -> dict[str, Any]:
    out: dict[str, Any] = {"checkmarkNetV3": False, "auditRouterNetV2": False}
    try:
        from . import stroke_classifier

        out["checkmarkNetV3"] = bool(getattr(stroke_classifier, "_W", None))
    except Exception:
        pass
    try:
        from . import escalation_scorer

        out["auditRouterNetV2"] = bool(getattr(escalation_scorer, "_ROUTER_W", None) or getattr(escalation_scorer, "_W", None))
    except Exception:
        pass
    return out


def _check_local_vlm() -> dict[str, Any]:
    llama_bin = resolve_llama_server_binary()
    metal_plugin = bool(llama_bin and (llama_bin.parent / "libggml-metal.so").is_file())
    return {
        "llamaServerAvailable": bool(llama_bin),
        "binary": str(llama_bin) if llama_bin else "",
        "metalBackendBundled": metal_plugin,
    }


def _check_ssl() -> dict[str, Any]:
    try:
        ca = _default_ca_bundle()
    except Exception:
        ca = None
    ca_path = Path(ca) if isinstance(ca, str) and ca else None
    ok = bool(ca_path and ca_path.is_file())
    return {"ok": ok, "path": str(ca_path) if ca_path else ""}


def _check_database() -> dict[str, Any]:
    writable = False
    quick_check = ""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe_file = DATA_DIR / ".gf_rw_probe"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        writable = True
    except OSError:
        writable = False
    try:
        conn = connect_db(DB_FILE)
        try:
            row = conn.execute("PRAGMA quick_check;").fetchone()
            quick_check = str(row[0]) if row else ""
        finally:
            conn.close()
    except Exception as exc:
        quick_check = f"error: {exc}"[:160]
    return {"ok": writable and quick_check.lower() == "ok", "writable": writable, "quickCheck": quick_check}


def collect_runtime_diagnostics(*, run_ocr_probe: bool = False) -> dict[str, Any]:
    """Return readiness status for all bundled offline OCR, PDF, math, TLS, and DB subsystems."""
    vision_avail = apple_vision_available()
    rapid = _check_rapidocr(run_probe=run_ocr_probe)
    tess = _check_tesseract(run_probe=run_ocr_probe)
    pdf_math = _check_pdf_and_math(run_probe=run_ocr_probe)
    clfs = _check_classifiers()
    vlm = _check_local_vlm()
    ssl_info = _check_ssl()
    db_info = _check_database()

    core_ready = bool(
        (vision_avail or rapid["available"] or tess["available"])
        and pdf_math["pymupdfAvailable"]
        and pdf_math["opencvAvailable"]
        and pdf_math["sympyAvailable"]
        and ssl_info["ok"]
        and db_info["ok"]
    )
    if run_ocr_probe:
        core_ready = core_ready and (rapid["probeOk"] or tess["probeOk"]) and pdf_math["sympyProbeOk"]

    return {
        "readyOutOfTheBox": core_ready,
        "appleVision": {"available": vision_avail},
        "rapidOcrOnnx": rapid,
        "tesseractOcr": tess,
        "pdfAndMathEngines": pdf_math,
        "neuralClassifiers": clfs,
        "localVlmRuntime": vlm,
        "sslCaBundle": ssl_info,
        "databaseHealth": db_info,
    }
