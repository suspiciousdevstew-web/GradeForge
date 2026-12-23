# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Thread-safe Pillow image plugin preloader and resilient JPEG/PNG encoders.

Prevents `KeyError: 'JPEG'` / `KeyError: 'PNG'` caused by:
1. Lazy `PIL.Image.preinit()` / `init()` failing if the `.app` bundle on disk is replaced while a
   backend process is already running (`ModuleNotFoundError` is silently swallowed by Pillow, leaving
   `Image.SAVE` empty so `SAVE['JPEG']` raises `KeyError('JPEG')`).
2. Multi-threaded first-call races on Pillow's unlocked `_initialized` global across worker threads.
3. Non-RGB image modes (`RGBA`, `LA`, `P`, `CMYK`) passed to JPEG encoders.
4. Incomplete system Python Pillow builds missing `libjpeg` (transparently falls back to OpenCV `cv2.imencode`).
"""

from __future__ import annotations

import io
import threading
from typing import Optional

from PIL import Image

_INIT_LOCK = threading.Lock()
_PLUGINS_READY = False


def ensure_pil_plugins_loaded() -> None:
    """Eagerly load and register core Pillow format drivers in memory under a thread lock."""
    global _PLUGINS_READY
    if _PLUGINS_READY and "JPEG" in Image.SAVE and "PNG" in Image.SAVE:
        return
    with _INIT_LOCK:
        try:
            Image.preinit()
        except Exception:
            pass
        for plugin_mod in (
            "PIL.BmpImagePlugin",
            "PIL.GifImagePlugin",
            "PIL.JpegImagePlugin",
            "PIL.PngImagePlugin",
            "PIL.PpmImagePlugin",
            "PIL.TiffImagePlugin",
            "PIL.WebPImagePlugin",
            "PIL.PdfImagePlugin",
        ):
            try:
                __import__(plugin_mod)
            except Exception:
                pass
        if "JPEG" not in Image.SAVE or "PNG" not in Image.SAVE:
            try:
                Image.init()
            except Exception:
                pass
        _PLUGINS_READY = "JPEG" in Image.SAVE and "PNG" in Image.SAVE


def normalize_for_jpeg(img: Image.Image) -> Image.Image:
    """Convert any Pillow image mode (including RGBA/LA/P with transparency) to JPEG-safe RGB or L."""
    if img.mode in ("RGB", "L"):
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    return img.convert("RGB")


def encode_pil_jpeg(
    img: Image.Image,
    *,
    quality: int = 88,
    optimize: bool = False,
    subsampling: Optional[int] = None,
) -> bytes:
    """Encode a Pillow Image to JPEG bytes with automatic mode normalization and OpenCV fallback."""
    ensure_pil_plugins_loaded()
    safe_img = normalize_for_jpeg(img)
    q = max(10, min(100, int(quality)))

    if "JPEG" in Image.SAVE:
        buf = io.BytesIO()
        save_kwargs: dict[str, object] = {"format": "JPEG", "quality": q, "optimize": bool(optimize)}
        if subsampling is not None:
            save_kwargs["subsampling"] = int(subsampling)
        try:
            safe_img.save(buf, **save_kwargs)
            return buf.getvalue()
        except KeyError:
            pass

    # Fallback 1: OpenCV native libjpeg encoder (never depends on PIL.Image.SAVE)
    try:
        import cv2
        import numpy as np

        arr = np.asarray(safe_img)
        if arr.ndim == 3 and arr.shape[2] == 3:
            arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        ok, enc = cv2.imencode(".jpg", arr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        if ok:
            return enc.tobytes()
    except Exception:
        pass

    # Fallback 2: PyMuPDF Pixmap JPEG encoder
    try:
        import pymupdf as fitz

        rgb_only = safe_img if safe_img.mode == "RGB" else safe_img.convert("RGB")
        pix = fitz.Pixmap(fitz.csRGB, rgb_only.width, rgb_only.height, rgb_only.tobytes(), False)
        return pix.tobytes("jpeg", jpg_quality=q)
    except Exception as exc:
        raise RuntimeError(f"JPEG image encoding unavailable across Pillow, OpenCV, and PyMuPDF: {exc}") from exc


def encode_pil_png(img: Image.Image, *, compress_level: int = 1) -> bytes:
    """Encode a Pillow Image to PNG bytes with OpenCV SIMD acceleration and Pillow fallback."""
    ensure_pil_plugins_loaded()
    lvl = max(0, min(9, int(compress_level)))
    if img.mode in ("RGB", "RGBA", "L"):
        try:
            import cv2
            import numpy as np

            arr = np.asarray(img)
            if arr.ndim == 3 and arr.shape[2] == 3:
                arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
            elif arr.ndim == 3 and arr.shape[2] == 4:
                arr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGRA)
            ok, enc = cv2.imencode(".png", arr, [int(cv2.IMWRITE_PNG_COMPRESSION), lvl])
            if ok:
                return enc.tobytes()
        except Exception:
            pass

    safe_img = img if img.mode in ("RGB", "RGBA", "L", "LA", "P", "1") else img.convert("RGB")
    if "PNG" in Image.SAVE:
        buf = io.BytesIO()
        try:
            safe_img.save(buf, format="PNG", compress_level=lvl)
            return buf.getvalue()
        except KeyError:
            pass

    try:
        import cv2
        import numpy as np

        rgb = img if img.mode in ("RGB", "RGBA", "L") else img.convert("RGB")
        arr = np.asarray(rgb)
        if arr.ndim == 3 and arr.shape[2] == 3:
            arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        elif arr.ndim == 3 and arr.shape[2] == 4:
            arr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGRA)
        ok, enc = cv2.imencode(".png", arr, [int(cv2.IMWRITE_PNG_COMPRESSION), lvl])
        if ok:
            return enc.tobytes()
    except Exception as exc:
        raise RuntimeError(f"PNG image encoding unavailable across Pillow and OpenCV: {exc}") from exc
    raise RuntimeError("PNG image encoding failed.")


# Preload core Pillow drivers immediately when gradeforge.image_io is imported
ensure_pil_plugins_loaded()
