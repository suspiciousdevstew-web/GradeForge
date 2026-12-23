# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Zero-dependency in-process macOS Vision.framework OCR bridge via `libobjc.A.dylib`
and thread-local active domain OCR vocabulary (`ContextVar`).
"""

from __future__ import annotations

import ctypes
import platform
import re
import sys
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, ClassVar, Optional

_ACTIVE_OCR_VOCAB: ContextVar[tuple[str, ...]] = ContextVar("gradeforge_active_ocr_vocab", default=())


def set_active_ocr_vocabulary(words: Optional[list[str]]) -> None:
    """Store current exam/rubric domain vocabulary for on-device neural OCR `customWords` boosting."""
    cleaned = tuple(dict.fromkeys(str(w).strip() for w in (words or []) if str(w).strip()))[:240]
    _ACTIVE_OCR_VOCAB.set(cleaned)


def get_active_ocr_vocabulary() -> list[str]:
    return list(_ACTIVE_OCR_VOCAB.get())


class _CGPoint(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("w", ctypes.c_double),
        ("h", ctypes.c_double),
    ]


class _NSRange(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [("location", ctypes.c_ulong), ("length", ctypes.c_ulong)]


class _MacVisionRuntime:
    """Zero-dependency in-process macOS Vision.framework bridge via libobjc.A.dylib."""

    def __init__(self) -> None:
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Vision.framework/Vision")

        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]

        self.objc = objc
        self._xpc_blocked = False
        self.sel_fn = objc.sel_registerName
        self.cls_fn = objc.objc_getClass
        self.pool_push = objc.objc_autoreleasePoolPush
        self.pool_pop = objc.objc_autoreleasePoolPop

        self.msg0 = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg1_p = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg1_c = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)(("objc_msgSend", objc))
        self.msg_bytes = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong)(("objc_msgSend", objc))
        self.msg_void = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_set_bool = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)(("objc_msgSend", objc))
        self.msg_set_int = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(("objc_msgSend", objc))
        self.init_data = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_perform = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(("objc_msgSend", objc))
        self.msg_count = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_idx = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(("objc_msgSend", objc))
        self.msg_utf8 = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_float = ctypes.CFUNCTYPE(ctypes.c_float, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_set_float = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_float)(("objc_msgSend", objc))
        self.msg_point = ctypes.CFUNCTYPE(_CGPoint, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_responds = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))

        self.is_x86_64 = platform.machine() == "x86_64"
        if self.is_x86_64:
            self.msg_rect_stret = ctypes.CFUNCTYPE(None, ctypes.POINTER(_CGRect), ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend_stret", objc))
        else:
            self.msg_rect = ctypes.CFUNCTYPE(_CGRect, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        self.msg_box_range = ctypes.CFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            _NSRange,
            ctypes.POINTER(ctypes.c_void_p),
        )(("objc_msgSend", objc))

        if not (self.cls_fn(b"VNRecognizeTextRequest") and self.cls_fn(b"VNImageRequestHandler")):
            raise RuntimeError("Vision Objective-C classes unavailable")

        self.s_alloc = self.sel_fn(b"alloc")
        self.s_init = self.sel_fn(b"init")
        self.s_release = self.sel_fn(b"release")
        self.s_str_utf8 = self.sel_fn(b"stringWithUTF8String:")
        self.s_data_bytes = self.sel_fn(b"dataWithBytes:length:")
        self.s_array = self.sel_fn(b"array")
        self.s_add = self.sel_fn(b"addObject:")
        self.s_array_obj = self.sel_fn(b"arrayWithObject:")
        self.s_dict = self.sel_fn(b"dictionary")
        self.s_set_level = self.sel_fn(b"setRecognitionLevel:")
        self.s_set_cpu = self.sel_fn(b"setUsesCPUOnly:")
        self.s_set_corr = self.sel_fn(b"setUsesLanguageCorrection:")
        self.s_set_langs = self.sel_fn(b"setRecognitionLanguages:")
        self.s_set_rev = self.sel_fn(b"setRevision:")
        self.s_set_auto_lang = self.sel_fn(b"setAutomaticallyDetectsLanguage:")
        self.s_set_min_h = self.sel_fn(b"setMinimumTextHeight:")
        self.s_set_custom = self.sel_fn(b"setCustomWords:")
        self.s_responds = self.sel_fn(b"respondsToSelector:")
        self.s_init_data = self.sel_fn(b"initWithData:options:")
        self.s_perform = self.sel_fn(b"performRequests:error:")
        self.s_results = self.sel_fn(b"results")
        self.s_count = self.sel_fn(b"count")
        self.s_obj_at = self.sel_fn(b"objectAtIndex:")
        self.s_top_cand = self.sel_fn(b"topCandidates:")
        self.s_string = self.sel_fn(b"string")
        self.s_utf8 = self.sel_fn(b"UTF8String")
        self.s_conf = self.sel_fn(b"confidence")
        self.s_bbox = self.sel_fn(b"boundingBox")
        self.s_top_left = self.sel_fn(b"topLeft")
        self.s_top_right = self.sel_fn(b"topRight")
        self.s_bbox_range = self.sel_fn(b"boundingBoxForRange:error:")

        self.c_NSString = self.cls_fn(b"NSString")
        self.c_NSData = self.cls_fn(b"NSData")
        self.c_NSArray = self.cls_fn(b"NSArray")
        self.c_NSMutableArray = self.cls_fn(b"NSMutableArray")
        self.c_NSDictionary = self.cls_fn(b"NSDictionary")
        self.c_VNReq = self.cls_fn(b"VNRecognizeTextRequest")
        self.c_VNHandler = self.cls_fn(b"VNImageRequestHandler")

        probe_req = self.msg0(self.msg0(self.c_VNReq, self.s_alloc), self.s_init)
        try:
            self._has_rev = bool(self.msg_responds(probe_req, self.s_responds, self.s_set_rev))
            self._has_auto_lang = bool(self.msg_responds(probe_req, self.s_responds, self.s_set_auto_lang))
            self._has_min_h = bool(self.msg_responds(probe_req, self.s_responds, self.s_set_min_h))
            self._has_custom_words = bool(self.msg_responds(probe_req, self.s_responds, self.s_set_custom))
        finally:
            self.msg_void(probe_req, self.s_release)

    def _get_rect(self, obj: int) -> _CGRect:
        if self.is_x86_64:
            rect = _CGRect()
            self.msg_rect_stret(ctypes.byref(rect), obj, self.s_bbox)
            return rect
        return self.msg_rect(obj, self.s_bbox)

    def recognize_png(
        self,
        png_bytes: bytes,
        *,
        include_words: bool = True,
        fast: bool = False,
        use_language_correction: bool = False,
        custom_words: Optional[list[str]] = None,
        english_only: bool = False,
    ) -> list[dict[str, Any]]:
        if self._xpc_blocked:
            return []
        pool = self.pool_push()
        req = None
        handler = None
        try:
            ns_data = self.msg_bytes(self.c_NSData, self.s_data_bytes, png_bytes, len(png_bytes))
            req = self.msg0(self.msg0(self.c_VNReq, self.s_alloc), self.s_init)
            if self._has_rev:
                self.msg_set_int(req, self.s_set_rev, 3)
            self.msg_set_int(req, self.s_set_level, 1 if fast else 0)  # 0 = Accurate, 1 = Fast
            # Enable Apple Neural Engine (ANE) + GPU acceleration instead of CPU-only
            self.msg_set_bool(req, self.s_set_cpu, False)
            # Literal STEM character mode on English/math papers: disable prose dictionary spell-correction
            # and disable cross-script auto-detection so handwritten symbols never mutate into Devanagari or typos.
            eff_corr = bool(use_language_correction and not fast and not english_only)
            self.msg_set_bool(req, self.s_set_corr, eff_corr)
            if self._has_auto_lang:
                self.msg_set_bool(req, self.s_set_auto_lang, bool(not fast and not english_only))
            if self._has_min_h and not fast:
                self.msg_set_float(req, self.s_set_min_h, 0.0)

            langs = self.msg0(self.c_NSMutableArray, self.s_array)
            lang_tags = (b"en-US",) if english_only else (b"zh-Hans", b"zh-Hant", b"en-US")
            for lg in lang_tags:
                self.msg1_p(langs, self.s_add, self.msg1_c(self.c_NSString, self.s_str_utf8, lg))
            self.msg1_p(req, self.s_set_langs, langs)

            eff_vocab = custom_words if custom_words is not None else get_active_ocr_vocabulary()
            if self._has_custom_words and eff_vocab and not fast:
                cwords = self.msg0(self.c_NSMutableArray, self.s_array)
                for w_str in eff_vocab[:240]:
                    raw_w = str(w_str).strip()
                    if raw_w:
                        self.msg1_p(cwords, self.s_add, self.msg1_c(self.c_NSString, self.s_str_utf8, raw_w.encode("utf-8")))
                self.msg1_p(req, self.s_set_custom, cwords)

            empty_dict = self.msg0(self.c_NSDictionary, self.s_dict)
            handler = self.init_data(self.msg0(self.c_VNHandler, self.s_alloc), self.s_init_data, ns_data, empty_dict)
            req_arr = self.msg1_p(self.c_NSArray, self.s_array_obj, req)
            err = ctypes.c_void_p(0)
            ok = self.msg_perform(handler, self.s_perform, req_arr, ctypes.byref(err))
            if not ok:
                self._xpc_blocked = True
                return []

            results = self.msg0(req, self.s_results)
            n = self.msg_count(results, self.s_count) if results else 0
            vocab_low = {str(v).lower() for v in eff_vocab}
            lines: list[dict[str, Any]] = []
            for i in range(n):
                obs = self.msg_idx(results, self.s_obj_at, i)
                cands = self.msg_idx(obs, self.s_top_cand, 3)
                if not cands:
                    continue
                n_cands = self.msg_count(cands, self.s_count)
                if n_cands == 0:
                    continue

                cand_list: list[tuple[Any, str, float]] = []
                for c_idx in range(min(3, int(n_cands))):
                    c_obj = self.msg_idx(cands, self.s_obj_at, c_idx)
                    raw_utf8 = self.msg_utf8(self.msg0(c_obj, self.s_string), self.s_utf8)
                    c_txt = raw_utf8.decode("utf-8", errors="replace").strip() if raw_utf8 else ""
                    if c_txt:
                        c_conf = float(self.msg_float(c_obj, self.s_conf)) * 100.0
                        cand_list.append((c_obj, c_txt, c_conf))
                if not cand_list:
                    continue

                cand, text, conf = cand_list[0]
                alt_text = ""
                if len(cand_list) >= 2:
                    c1_obj, c1_txt, c1_conf = cand_list[1]
                    # Preserve literal digits/code/math operators or domain terms if candidate 1 stayed faithful
                    c0_stem = bool(re.search(r"[0-9=<>+\-*/^_{}()\[\]]", text))
                    c1_stem = bool(re.search(r"[0-9=<>+\-*/^_{}()\[\]]", c1_txt))
                    c1_vocab_hit = c1_txt.lower() in vocab_low
                    c0_vocab_hit = text.lower() in vocab_low
                    if c1_conf >= conf - 8.0 and ((c1_stem and not c0_stem) or (c1_vocab_hit and not c0_vocab_hit)):
                        alt_text = text
                        cand, text, conf = c1_obj, c1_txt, c1_conf
                    elif c1_txt != text:
                        alt_text = c1_txt
                alt_candidates = [
                    (c_txt, round(c_conf, 1))
                    for _c_obj, c_txt, c_conf in cand_list
                    if c_txt != text
                ][:2]
                rect = self._get_rect(obs)
                top = max(0.0, min(1.0, 1.0 - float(rect.y) - float(rect.h)))
                tl = self.msg_point(obs, self.s_top_left)
                tr = self.msg_point(obs, self.s_top_right)
                qdx = float(tr.x) - float(tl.x)
                qdy = (1.0 - float(tr.y)) - (1.0 - float(tl.y))

                word_boxes: list[dict[str, Any]] = []
                if include_words:
                    # Query Vision's exact per-token neural bounding box via UTF-16 NSRange
                    for m in re.finditer(r"\S+", text):
                        tok_str = m.group(0)
                        u16_loc = len(text[: m.start()].encode("utf-16-le")) // 2
                        u16_len = len(tok_str.encode("utf-16-le")) // 2
                        if u16_len <= 0:
                            continue
                        w_err = ctypes.c_void_p(0)
                        box_obs = self.msg_box_range(cand, self.s_bbox_range, _NSRange(u16_loc, u16_len), ctypes.byref(w_err))
                        if box_obs:
                            wr = self._get_rect(box_obs)
                            wx = max(0.0, min(1.0, float(wr.x)))
                            wy = max(0.0, min(1.0, 1.0 - float(wr.y) - float(wr.h)))
                            ww = max(0.003, min(1.0 - wx, float(wr.w)))
                            wh = max(0.006, min(1.0 - wy, float(wr.h)))
                            word_boxes.append(
                                {
                                    "text": tok_str,
                                    "x": round(wx, 5),
                                    "y": round(wy, 5),
                                    "w": round(ww, 5),
                                    "h": round(wh, 5),
                                }
                            )

                entry: dict[str, Any] = {
                    "text": text,
                    "confidence": conf,
                    "x": float(rect.x),
                    "top": top,
                    "w": float(rect.w),
                    "h": float(rect.h),
                    "qdx": qdx,
                    "qdy": qdy,
                    "source": "apple_vision",
                }
                if alt_text:
                    entry["altText"] = alt_text
                if alt_candidates:
                    entry["altCandidates"] = alt_candidates
                if word_boxes:
                    entry["words"] = word_boxes
                lines.append(entry)
            return lines
        finally:
            if handler:
                self.msg_void(handler, self.s_release)
            if req:
                self.msg_void(req, self.s_release)
            self.pool_pop(pool)


@lru_cache(maxsize=1)
def _vision_runtime() -> Optional[_MacVisionRuntime]:
    if sys.platform != "darwin":
        return None
    try:
        return _MacVisionRuntime()
    except Exception:
        return None


def apple_vision_available() -> bool:
    return _vision_runtime() is not None
