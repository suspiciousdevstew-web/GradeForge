# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import re
from typing import Any, Optional
from .handwriting_ocr import (
    prepare_page_image_for_vision_ocr,
)
from .precision import (
    normalize_question_key,
)
from .rubric import (
    split_question_hierarchy,
)
from .schemas import RubricItem


def _extract_active_page_student_lines(
    pg_meta: dict[str, Any],
    *,
    target_main: str = "",
    crossed_out_snippets: Optional[list[str]] = None,
) -> list[str]:
    """Extract clean, un-crossed-out student working lines from a single spatial/router page metadata dict."""
    from .handwriting_ocr import is_effectively_blank_handwriting
    from .rubric import (
        _is_likely_printed_question_line,
        _is_slice_boilerplate_line,
        strip_crossed_out_text_markup,
    )

    crossed_norm = [
        re.sub(r"\s+", " ", s).strip().lower()
        for s in (crossed_out_snippets or [])
        if len(str(s or "").strip()) >= 4
    ]

    def _is_crossed_line(s_ln: str) -> bool:
        low = re.sub(r"\s+", " ", s_ln).strip().lower()
        if not low:
            return True
        return any(( low == cx or (len(low) >= 6 and low in cx) ) for cx in crossed_norm)

    out_lns: list[str] = []
    # 1. Prefer Stage-0 VLM handwritingSegments on this page matching target_main when available
    hw_segs = pg_meta.get("handwritingSegments")
    if isinstance(hw_segs, list) and hw_segs:
        for seg in hw_segs:
            if not isinstance(seg, dict):
                continue
            sq = str(seg.get("questionNumber") or "").strip()
            sq_main = split_question_hierarchy(sq)[0]
            if target_main and sq_main and sq_main != target_main:
                continue
            tr_clean, _ = strip_crossed_out_text_markup(str(seg.get("transcription") or ""))
            if tr_clean and not is_effectively_blank_handwriting(tr_clean):
                lbl_prefix = f"[{sq}] " if sq else ""
                for r_ln in tr_clean.splitlines():
                    s_r = r_ln.strip()
                    if s_r and not _is_crossed_line(s_r):
                        out_lns.append(f"{lbl_prefix}{s_r}" if lbl_prefix else s_r)
                        lbl_prefix = ""
        if out_lns:
            return out_lns

    # 2. Fallback to on-device student-layer spatial OCR lines below topPrintedCutoffY
    cut_y = float(pg_meta.get("topPrintedCutoffY") or 0.0)
    raw_lns = pg_meta.get("lines")
    if isinstance(raw_lns, list) and raw_lns:
        for ln_obj in raw_lns:
            if not isinstance(ln_obj, dict):
                continue
            if ln_obj.get("isCrossedOut") or ln_obj.get("isPrintedQuestion"):
                continue
            layer = str(ln_obj.get("ocrLayer") or "")
            if layer in {"printed_question", "margin_boilerplate", "crossed_out"}:
                continue
            llm_q_ln = str(ln_obj.get("llmQuestionNumber") or "").strip()
            if target_main and llm_q_ln:
                llm_main_ln = split_question_hierarchy(llm_q_ln)[0]
                if llm_main_ln and llm_main_ln != target_main:
                    continue
            ly = float(ln_obj.get("y", 0.5))
            lh = float(ln_obj.get("h", 0.018))
            if cut_y > 0.05 and (ly + 0.5 * lh) <= (cut_y + 0.004):
                continue
            txt, _ = strip_crossed_out_text_markup(str(ln_obj.get("text") or "").strip())
            if not txt or _is_slice_boilerplate_line(txt) or _is_likely_printed_question_line(txt):
                continue
            if not _is_crossed_line(txt):
                out_lns.append(txt)
        if out_lns:
            return out_lns

    # 3. Last-resort fallback to router pageText
    p_txt = str(pg_meta.get("pageText") or "").strip()
    if p_txt:
        for r_ln in p_txt.splitlines():
            txt, _ = strip_crossed_out_text_markup(r_ln.strip())
            if txt and not _is_slice_boilerplate_line(txt) and not _is_likely_printed_question_line(txt) and not _is_crossed_line(txt):
                out_lns.append(txt)
    return out_lns


def reorganize_multipage_answers_before_grading(
    *,
    rubric: list[RubricItem],
    mapped_answers: Optional[dict[str, tuple[str, str]]],
    pages_meta: Optional[list[dict[str, Any]]],
    routed_pages_by_q: Optional[dict[str, list[int]]] = None,
    explicit_blanks: Optional[list[str]] = None,
    crossed_out_by_question: Optional[dict[str, list[str]]] = None,
) -> tuple[Optional[dict[str, tuple[str, str]]], dict[str, list[int]], list[str], dict[str, Any]]:
    """
    Pre-AI Canonical Multi-Page Answer Reorganizer:
    1) Orders active script pages in canonical exam page order and binds all continuation pages
       (including unheaded homework/notebook overflow sheets) to their owning main question.
    2) Ensures `routed_pages_by_q` attaches ALL active pages of a multi-page main question (`[P8, P9]` for Q6,
       `[P11, P12]` for Q8, `[P13, P14]` for Q9) to every sub-part of that question.
    3) Stitches multi-page continuation answers into any unmapped/blank-flagged trailing sub-parts (`6(B), 6(C), 6(D)`)
       and clears premature Page-1-only blank flags before sending contexts to the AI grader.
    4) Rebuilds `mapped_answers` in strict canonical rubric order (`1(A) .. 9(B)`).
    """
    from .handwriting_ocr import is_effectively_blank_handwriting
    from .rubric import is_holistic_criterion_rubric, lookup_mapped_answer

    routed_out: dict[str, list[int]] = {
        k: list(v) for k, v in (routed_pages_by_q or {}).items()
    }
    blanks_out = list(explicit_blanks or [])
    if not rubric or is_holistic_criterion_rubric(rubric):
        return mapped_answers, routed_out, blanks_out, {"invoked": False, "multiPageMainQuestions": []}

    from .spatial_page_signals import infer_unnumbered_page_main_questions, page_starts_new_unnumbered_question

    active_pages = sorted(
        [
            p
            for p in (pages_meta or [])
            if isinstance(p, dict)
            and not p.get("isCoverPage")
            and not p.get("isBlankContinuation")
        ],
        key=lambda p: int(p.get("globalIndex") or p.get("pageNumber") or 0),
    )
    infer_unnumbered_page_main_questions(active_pages, rubric)
    pages_by_main: dict[str, list[dict[str, Any]]] = {}
    running_mq = ""
    for pg in active_pages:
        exp_m = pg.get("explicitMainQuestion")
        cnt_m = pg.get("continuedQuestion")
        inf_m = pg.get("inferredMainQuestion")
        inf_c = pg.get("inferredContinuationQuestion")
        if exp_m is not None:
            running_mq = str(int(exp_m))
            mq = running_mq
        elif cnt_m is not None:
            running_mq = str(int(cnt_m))
            mq = running_mq
        elif inf_m is not None:
            running_mq = str(int(inf_m))
            mq = running_mq
        elif inf_c is not None:
            running_mq = str(int(inf_c))
            mq = running_mq
        elif page_starts_new_unnumbered_question(pg):
            # Brand-new unnumbered question page: NEVER treat as overflow continuation of running_mq!
            running_mq = ""
            mq = ""
        else:
            mq = running_mq
        if mq:
            pages_by_main.setdefault(mq, []).append(pg)
        for tq in pg.get("transcribedQuestions") or []:
            tq_m = split_question_hierarchy(str(tq))[0]
            if tq_m and pg not in pages_by_main.get(tq_m, []):
                pages_by_main.setdefault(tq_m, []).append(pg)

    base_mapped = dict(mapped_answers or {})
    reorg_mapped: dict[str, tuple[str, str]] = {}
    multi_page_mains_with_ink: list[str] = []
    stitched_subquestions: list[str] = []
    cleared_false_blanks: list[str] = []

    # Precompute active student working per multi-page main question
    cont_working_by_main: dict[str, str] = {}
    full_multipage_working_by_main: dict[str, str] = {}
    page_nums_by_main: dict[str, list[int]] = {}
    for mq, mq_pages in pages_by_main.items():
        p_nums = [
            int(p.get("globalIndex") or p.get("pageNumber") or 0)
            for p in mq_pages
            if int(p.get("globalIndex") or p.get("pageNumber") or 0) > 0
        ]
        p_nums = list(dict.fromkeys(p_nums))
        page_nums_by_main[mq] = p_nums
        if len(mq_pages) < 2:
            continue
        mq_crossed: list[str] = []
        for q_cx, cx_list in (crossed_out_by_question or {}).items():
            if split_question_hierarchy(q_cx)[0] == mq:
                mq_crossed.extend(cx_list or [])
        cont_chunks: list[str] = []
        all_chunks: list[str] = []
        for idx_mp, pg_m in enumerate(mq_pages):
            pno_m = int(pg_m.get("globalIndex") or pg_m.get("pageNumber") or (idx_mp + 1))
            p_lns = _extract_active_page_student_lines(
                pg_m,
                target_main=mq,
                crossed_out_snippets=mq_crossed,
            )
            if p_lns:
                block_str = f"[Page {pno_m}]:\n" + "\n".join(p_lns)
                all_chunks.append(block_str)
                if idx_mp >= 1:
                    cont_chunks.append(block_str)
        cont_joined = "\n\n".join(cont_chunks).strip()
        if cont_joined and not is_effectively_blank_handwriting(cont_joined):
            multi_page_mains_with_ink.append(mq)
            cont_working_by_main[mq] = cont_joined
            full_multipage_working_by_main[mq] = "\n\n".join(all_chunks).strip()

    blank_norm_remove: set[str] = set()
    for r in rubric:
        q_num = r.questionNumber
        q_norm = normalize_question_key(q_num)
        mq, alpha_sub, _rom_sub = split_question_hierarchy(q_num)
        mq_pnums = page_nums_by_main.get(mq, [])
        if mq_pnums:
            merged_p = list(dict.fromkeys([*(routed_out.get(q_num) or []), *mq_pnums]))
            merged_p.sort()
            routed_out[q_num] = merged_p

        existing_ans, existing_src = lookup_mapped_answer(base_mapped, q_num)
        existing_clean = (existing_ans or "").strip()
        has_valid_existing = bool(existing_clean and not is_effectively_blank_handwriting(existing_clean))

        if mq in cont_working_by_main:
            # Multi-page question with verified active student writing on continuation sheet(s):
            # never allow a Page-1-only blank flag to suppress sub-parts answered on Page 2+!
            if q_num in blanks_out or any(normalize_question_key(b) == q_norm for b in blanks_out):
                blank_norm_remove.add(q_norm)
                cleared_false_blanks.append(q_num)
            p_str = ", ".join(str(p) for p in mq_pnums)
            if not has_valid_existing:
                donor_blob = (
                    cont_working_by_main[mq]
                    if (alpha_sub and alpha_sub != "a")
                    else full_multipage_working_by_main.get(mq, cont_working_by_main[mq])
                )
                stitched_hdr = (
                    f"[Reorganized Multi-Page Question {mq} Working (Pages {p_str}) — "
                    f"grade ONLY steps/statements answering Q{q_num}; ignore work belonging to sibling parts of Q{mq}]:"
                )
                reorg_mapped[q_num] = (
                    f"{stitched_hdr}\n{donor_blob[:3400]}".strip(),
                    "multipage-continuation-reorganized",
                )
                stitched_subquestions.append(q_num)
                continue
            elif existing_src != "multimodal-handwriting-ocr":
                # If on-device OCR trapped a sub-part on only one page of a multi-page question
                # (e.g. 6(D) holding only Page 8 lines without Page 9's continuation working),
                # append the missing page(s) of Question mq so no continuation work is hidden!
                full_mq_blob = full_multipage_working_by_main.get(mq, cont_working_by_main[mq])
                cont_probe_lines = [
                    ln.strip()
                    for ln in cont_working_by_main[mq].splitlines()
                    if len(ln.strip()) >= 5 and not ln.strip().startswith("[Page ")
                ]
                missing_cont = bool(
                    cont_probe_lines
                    and sum(1 for cl in cont_probe_lines if cl in existing_clean) < max(1, len(cont_probe_lines) // 2)
                )
                full_probe_lines = [
                    ln.strip()
                    for ln in full_mq_blob.splitlines()
                    if len(ln.strip()) >= 5 and not ln.strip().startswith("[Page ")
                ]
                missing_primary = bool(
                    len(existing_clean) < 40
                    and full_probe_lines
                    and sum(1 for fl in full_probe_lines if fl in existing_clean) < max(1, len(full_probe_lines) // 3)
                )
                if (alpha_sub and alpha_sub != "a" and missing_cont) or missing_primary:
                    supp_blob = cont_working_by_main[mq] if (alpha_sub and alpha_sub != "a" and not missing_primary) else full_mq_blob
                    stitched_hdr = (
                        f"[Reorganized Multi-Page Question {mq} Working (Pages {p_str}) — "
                        f"grade ONLY steps/statements answering Q{q_num}; ignore work belonging to sibling parts of Q{mq}]:"
                    )
                    reorg_mapped[q_num] = (
                        f"{stitched_hdr}\n{existing_clean}\n\n{supp_blob[:2800]}".strip(),
                        "multipage-continuation-reorganized",
                    )
                    stitched_subquestions.append(q_num)
                    continue

        if has_valid_existing:
            reorg_mapped[q_num] = (existing_clean, existing_src or "question-heading")

    if blank_norm_remove:
        blanks_out = [
            b for b in blanks_out if normalize_question_key(b) not in blank_norm_remove
        ]

    final_mapped = reorg_mapped if (mapped_answers is not None or reorg_mapped) else None
    telemetry = {
        "invoked": True,
        "canonicalRubricOrderApplied": True,
        "multiPageMainQuestions": sorted(multi_page_mains_with_ink, key=lambda x: int(x) if x.isdigit() else 999),
        "stitchedSubQuestions": stitched_subquestions,
        "clearedPrematureBlanks": cleared_false_blanks,
        "pagesByMainQuestion": {
            k: v for k, v in sorted(page_nums_by_main.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999)
        },
    }
    return final_mapped, routed_out, blanks_out, telemetry


def _group_contexts_into_batches(
    contexts: list[dict[str, Any]],
    *,
    batch_size: int,
    single_item_batches: bool = False,
    single_main_question_batches: bool = False,
) -> list[list[dict[str, Any]]]:
    """Group sub-questions for grading; isolate 1 sub-question per call on local VLM or 1 main question per call on Hybrid Vision + Cloud LLMs."""
    if single_item_batches:
        return [[ctx] for ctx in contexts]

    groups: list[list[dict[str, Any]]] = []
    for ctx in contexts:
        grp_id = str(ctx.get("mainQuestionGroup") or ctx.get("questionNumber") or "")
        if groups and str(groups[-1][0].get("mainQuestionGroup") or "") == grp_id:
            groups[-1].append(ctx)
        else:
            groups.append([ctx])

    def _chunk_large_main_group(grp_items: list[dict[str, Any]], cap: int) -> list[list[dict[str, Any]]]:
        if len(grp_items) <= cap:
            return [grp_items]
        alpha_blocks: list[list[dict[str, Any]]] = []
        for c_it in grp_items:
            _mq, a_sub, _rom = split_question_hierarchy(str(c_it.get("questionNumber") or ""))
            a_key = a_sub or str(c_it.get("questionNumber") or "")
            if alpha_blocks and (
                split_question_hierarchy(str(alpha_blocks[-1][0].get("questionNumber") or ""))[1]
                or str(alpha_blocks[-1][0].get("questionNumber") or "")
            ) == a_key and len(alpha_blocks[-1]) < cap:
                alpha_blocks[-1].append(c_it)
            else:
                alpha_blocks.append([c_it])
        chunks: list[list[dict[str, Any]]] = []
        cur_c: list[dict[str, Any]] = []
        for blk in alpha_blocks:
            if cur_c and len(cur_c) + len(blk) > cap:
                chunks.append(cur_c)
                cur_c = []
            cur_c.extend(blk)
            if len(cur_c) >= cap:
                chunks.append(cur_c)
                cur_c = []
        if cur_c:
            chunks.append(cur_c)
        return chunks

    if single_main_question_batches:
        out_main_batches: list[list[dict[str, Any]]] = []
        for grp in groups:
            out_main_batches.extend(_chunk_large_main_group(grp, max(2, min(6, max(5, batch_size)))))
        return out_main_batches

    max_grp_cap = max(5, batch_size)
    normalized_groups: list[list[dict[str, Any]]] = []
    for grp in groups:
        normalized_groups.extend(_chunk_large_main_group(grp, max_grp_cap))

    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for grp in normalized_groups:
        if current and len(current) + len(grp) > max_grp_cap:
            batches.append(current)
            current = []
        current.extend(grp)
        if len(current) >= max_grp_cap:
            batches.append(current)
            current = []
    if current:
        batches.append(current)
    return batches


def _is_targeted_high_dpi_roi_jpeg(img_bytes: bytes) -> bool:
    return bool(img_bytes[:2] == b"\xff\xd8" and b"GF_HDROI" in img_bytes[:96])


def needs_proactive_high_dpi_crop(ctx: dict[str, Any]) -> bool:
    """Detect dense 2D math/matrix/cursive-handwriting items where 960px compression risks digit or root slips."""
    signals = ctx.get("deterministicSignals") or {}
    if signals.get("answerIsBlank") or signals.get("vectorZeroStudentInk"):
        return False
    if signals.get("crossPartMathConsistency"):
        return True
    blob = f"{ctx.get('questionStem') or ''}\n{ctx.get('criteria') or ''}"
    if re.search(
        r"(?i)\b(?:matrix|matrices|det\s*\(?[A-Z]|adjugate|adjoint|inverse\s+of\s+[A-Z])\b|\[\[|\\begin\{[pbv]?matrix\}",
        blob,
    ):
        return True
    # Cursive scanned/raster STEM worksheets >= 2 marks benefit from crisp 1650px High-DPI crops in Pass 1
    if (
        ctx.get("hasMultimodalPageImage")
        and not signals.get("vectorInkAuthoritative")
        and float(ctx.get("maxQuestionMarks") or 0.0) >= 2.0
    ):
        return True
    q_low = str(ctx.get("questionNumber") or "").lower()
    is_trailing_sub = bool(re.search(r"\([c-f]\)|\((?:iii|iv|v)\)$", q_low))
    return bool(is_trailing_sub and ctx.get("hasActiveContinuationPage"))


def prepare_high_dpi_roi_crop(
    raw_png_bytes: bytes,
    *,
    y_band: Optional[tuple[float, float]] = None,
    max_side: int = 1800,
    quality: int = 84,
) -> bytes:
    """Encode a targeted question ROI at up to 1800px with high-detail JPEG subsampling and GF_HDROI marker."""
    if not raw_png_bytes:
        return raw_png_bytes
    try:
        from PIL import Image, ImageFilter, ImageOps

        with Image.open(io.BytesIO(raw_png_bytes)) as img:
            im = ImageOps.exif_transpose(img).convert("L")
            w, h = im.size
            if y_band is not None:
                y0 = max(0.0, float(y_band[0]) - 0.04)
                y1 = min(1.0, float(y_band[1]) + 0.04)
                if y1 - y0 >= 0.06:
                    im = im.crop((0, int(round(y0 * h)), w, int(round(y1 * h))))
                    w, h = im.size
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            longest = max(w, h)
            if longest > max_side:
                scale = float(max_side) / float(longest)
                im = im.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), resampling)
            im = ImageOps.autocontrast(im, cutoff=0.3).filter(
                ImageFilter.UnsharpMask(radius=0.9, percent=95, threshold=2)
            )
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True, comment=b"GF_HDROI_1800")
            return buf.getvalue()
    except Exception:
        return raw_png_bytes


def _select_images_for_batch(
    *,
    batch: list[dict[str, Any]],
    raw_student_text: str,
    pages_meta: list[dict[str, Any]],
    call_index: int,
    total_batches: int,
    routed_pages_by_q: Optional[dict[str, list[int]]] = None,
    zone_crops_by_q: Optional[dict[str, dict[str, Any]]] = None,
    enable_high_dpi_roi: bool = True,
) -> tuple[list[bytes], list[int]]:
    """Route strictly isolated per-question zone crops (plus active same-question continuation pages) to each batch."""
    if not pages_meta:
        return [], []

    from .chem_graphics import prepare_high_clarity_graphic_crop

    def _render_ctx_crop(ctx_obj: dict[str, Any], zc_obj: dict[str, Any]) -> bytes:
        raw_c = zc_obj["cropPngBytes"]
        is_blank_z = bool((ctx_obj.get("deterministicSignals") or {}).get("answerIsBlank"))
        r_it = ctx_obj.get("rubricItem")
        ref_b64 = str(getattr(r_it, "referenceImageBase64", "") or "") if r_it is not None else ""
        if not is_blank_z and (zc_obj.get("isGraphicStructureQuestion") or ref_b64):
            return prepare_high_clarity_graphic_crop(
                raw_c,
                ms_reference_b64=ref_b64,
                question_label=str(ctx_obj.get("questionNumber") or ""),
            )
        if enable_high_dpi_roi and needs_proactive_high_dpi_crop(ctx_obj):
            hd_src = zc_obj.get("rawCropPngBytes") or zc_obj.get("cropBytes") or raw_c
            return prepare_high_dpi_roi_crop(hd_src, max_side=1800, quality=84)
        return raw_c

    # Stage 2 Strict Per-Part Isolation: when template-anchored sub-question crops exist for single-question or single-main-question batches,
    # send each sub-question's Hybrid Zone Crop AND any non-blank booklet continuation page locked to the same main question (e.g. 'Question 6 continued'),
    # deduplicating shared top-grouped workspace crops on the same page so continuation sheets are never crowded out!
    if zone_crops_by_q and len(batch) <= 8:
        max_crop_slots = min(8, max(4, len(batch) + 2))
        crop_imgs: list[bytes] = []
        crop_pages: list[int] = []
        covered_crop_pages: set[int] = set()
        seen_crop_blobs: set[int] = set()
        seen_shared_top_pages: set[tuple[int, str]] = set()
        # Process graphic/reference-diagram items first if slots are tight, or preserve rubric order while ensuring page coverage
        for ctx in batch:
            zc = zone_crops_by_q.get(normalize_question_key(ctx.get("questionNumber")))
            if zc and zc.get("cropPngBytes"):
                p_no = int(zc.get("page") or 1)
                main_grp = str(ctx.get("mainQuestionGroup") or "").strip()
                is_shared_top = bool(
                    zc.get("isSharedTopGroupedWorkspace")
                    or (not zc.get("hasDedicatedSlot") and float(zc.get("y_end", 0.0)) >= 0.88 and len(batch) >= 2 and main_grp)
                )
                shared_key = (p_no, main_grp)
                if not (is_shared_top and main_grp and shared_key in seen_shared_top_pages):
                    if is_shared_top and main_grp:
                        seen_shared_top_pages.add(shared_key)
                    rendered_c = _render_ctx_crop(ctx, zc)
                    blob_sig = hash(rendered_c[:512] + rendered_c[-512:] + str(len(rendered_c)).encode())
                    if blob_sig not in seen_crop_blobs and len(crop_imgs) < max_crop_slots:
                        seen_crop_blobs.add(blob_sig)
                        crop_imgs.append(rendered_c)
                        covered_crop_pages.add(p_no)
                    elif blob_sig in seen_crop_blobs:
                        covered_crop_pages.add(p_no)
                    if zc.get("isTallSplitCrop") and zc.get("continuationCropPngBytes") and len(crop_imgs) < max_crop_slots:
                        tall_b = zc["continuationCropPngBytes"]
                        tall_sig = hash(tall_b[:512] + tall_b[-512:] + str(len(tall_b)).encode())
                        if tall_sig not in seen_crop_blobs:
                            seen_crop_blobs.add(tall_sig)
                            crop_imgs.append(tall_b)
                else:
                    covered_crop_pages.add(p_no)
                if p_no not in crop_pages:
                    crop_pages.append(p_no)
                for cont_pno in zc.get("continuationPageNumbers") or []:
                    if int(cont_pno) > 0 and int(cont_pno) not in crop_pages:
                        crop_pages.append(int(cont_pno))
                if zc.get("continuationPagesPngBytes"):
                    for idx_cp, cont_b in enumerate(zc["continuationPagesPngBytes"]):
                        if len(crop_imgs) >= max_crop_slots:
                            break
                        cont_sig = hash(cont_b[:512] + cont_b[-512:] + str(len(cont_b)).encode())
                        if cont_sig not in seen_crop_blobs:
                            seen_crop_blobs.add(cont_sig)
                            crop_imgs.append(cont_b)
                        cp_nums = zc.get("continuationPageNumbers") or []
                        if idx_cp < len(cp_nums):
                            covered_crop_pages.add(int(cp_nums[idx_cp]))
                elif (not zc.get("isTallSplitCrop")) and zc.get("continuationCropPngBytes") and len(crop_imgs) < max_crop_slots:
                    cont_b = zc["continuationCropPngBytes"]
                    cont_sig = hash(cont_b[:512] + cont_b[-512:] + str(len(cont_b)).encode())
                    if cont_sig not in seen_crop_blobs:
                        seen_crop_blobs.add(cont_sig)
                        crop_imgs.append(cont_b)
                if main_grp and len(crop_imgs) < max_crop_slots:
                    for m_pg in pages_meta:
                        if m_pg.get("isBlankContinuation") or m_pg.get("isCoverPage") or not m_pg.get("pngBytes"):
                            continue
                        p_id = int(m_pg.get("globalIndex") or m_pg.get("pageNumber") or 0)
                        p_lock = str(m_pg.get("continuedQuestion") or m_pg.get("explicitMainQuestion") or m_pg.get("inferredMainQuestion") or m_pg.get("inferredContinuationQuestion") or "")
                        if p_lock == main_grp and p_id > 0 and p_id != p_no and p_id not in crop_pages:
                            cb = m_pg["pngBytes"]
                            cb_sig = hash(cb[:512] + cb[-512:] + str(len(cb)).encode())
                            if cb_sig not in seen_crop_blobs:
                                seen_crop_blobs.add(cb_sig)
                                crop_imgs.append(cb)
                            crop_pages.append(p_id)
                            covered_crop_pages.add(p_id)
                            if len(crop_imgs) >= max_crop_slots:
                                break
            elif not (ctx.get("deterministicSignals") or {}).get("answerIsBlank"):
                # Sub-question lacks an isolated zone crop (e.g. Roman numeral sub-part 4(ii)): attach its owning page!
                main_grp = str(ctx.get("mainQuestionGroup") or "").strip()
                routed_for_ctx = (routed_pages_by_q or {}).get(str(ctx.get("questionNumber") or "")) or []
                for m_pg in pages_meta:
                    if m_pg.get("isBlankContinuation") or m_pg.get("isCoverPage") or not m_pg.get("pngBytes"):
                        continue
                    p_id = int(m_pg.get("globalIndex") or m_pg.get("pageNumber") or 0)
                    p_lock = str(m_pg.get("explicitMainQuestion") or m_pg.get("continuedQuestion") or m_pg.get("inferredMainQuestion") or "")
                    if (p_id in routed_for_ctx) or (main_grp and p_lock == main_grp):
                        cb = m_pg["pngBytes"]
                        cb_sig = hash(cb[:512] + cb[-512:] + str(len(cb)).encode())
                        if cb_sig not in seen_crop_blobs and len(crop_imgs) < max_crop_slots:
                            seen_crop_blobs.add(cb_sig)
                            crop_imgs.append(cb)
                            covered_crop_pages.add(p_id)
                        elif cb_sig in seen_crop_blobs:
                            covered_crop_pages.add(p_id)
                        if p_id > 0 and p_id not in crop_pages:
                            crop_pages.append(p_id)
        # Ensure no page referenced in crop_pages was completely omitted due to slot cap
        for req_pno in crop_pages:
            if req_pno not in covered_crop_pages:
                pg_fb = next(
                    (
                        m_pg for m_pg in pages_meta
                        if int(m_pg.get("globalIndex") or m_pg.get("pageNumber") or 0) == req_pno and m_pg.get("pngBytes")
                    ),
                    None,
                )
                if pg_fb is not None:
                    fb_b = pg_fb["pngBytes"]
                    fb_sig = hash(fb_b[:512] + fb_b[-512:] + str(len(fb_b)).encode())
                    if fb_sig not in seen_crop_blobs:
                        seen_crop_blobs.add(fb_sig)
                        if len(crop_imgs) < max_crop_slots:
                            crop_imgs.append(fb_b)
                        elif crop_imgs:
                            crop_imgs[-1] = fb_b
                    covered_crop_pages.add(req_pno)
        if crop_imgs:
            return crop_imgs[:max_crop_slots], crop_pages

    matched_pages: list[int] = []
    if routed_pages_by_q:
        routed_by_norm = {normalize_question_key(k): v for k, v in routed_pages_by_q.items()}
        for ctx in batch:
            for pg_i in routed_by_norm.get(normalize_question_key(ctx.get("questionNumber")), []):
                if pg_i not in matched_pages:
                    matched_pages.append(pg_i)

    batch_q_norms = {normalize_question_key(c.get("questionNumber")) for c in batch}
    batch_mains = {str(c.get("mainQuestionGroup") or "").strip() for c in batch if str(c.get("mainQuestionGroup") or "").strip()}

    # 0. Exact match via Multimodal Vision OCR question segments or Exam Booklet Question/Continuation headers!
    for m in pages_meta:
        p_id = int(m.get("globalIndex") or m.get("pageNumber") or 1)
        t_qs = {normalize_question_key(q) for q in (m.get("transcribedQuestions") or [])}
        if t_qs and (t_qs & batch_q_norms):
            if p_id not in matched_pages:
                matched_pages.append(p_id)
            continue
        p_main = str(m.get("explicitMainQuestion") or "")
        p_cont = str(m.get("continuedQuestion") or "")
        if (p_main and p_main in batch_mains) or (p_cont and p_cont in batch_mains):
            if p_id not in matched_pages:
                matched_pages.append(p_id)

    # 1. Direct match against per-page spatial OCR text when available (works for both multi-photo uploads & PDFs!)
    pages_with_text = [m for m in pages_meta if str(m.get("pageText") or "").strip()]
    if not matched_pages and pages_with_text:
        for ctx in batch:
            snippet_lines = [
                ln.strip().lower()
                for ln in str(ctx.get("studentAnswerEvidence") or "").splitlines()
                if len(ln.strip()) >= 5
            ]
            best_pg: Optional[int] = None
            best_hits = 0
            for m in pages_with_text:
                p_low = str(m.get("pageText") or "").lower()
                hits = sum(1 for ln in snippet_lines[:5] if ln[:28] in p_low)
                if hits > best_hits:
                    best_hits = hits
                    best_pg = int(m.get("globalIndex") or m.get("pageNumber") or 1)
            if best_pg is not None and best_pg not in matched_pages:
                matched_pages.append(best_pg)

    # 2. Fallback to PDF page markers in raw_student_text
    page_markers = [(m.start(), int(m.group(1))) for m in re.finditer(r"---\s*PDF\s+PAGE\s+(\d+)\s+(?:TEXT|OCR)\s*---", raw_student_text)]
    if not matched_pages and page_markers:
        raw_lower = raw_student_text.lower()
        for ctx in batch:
            snippet = str(ctx.get("studentAnswerEvidence") or "").strip().splitlines()
            probe = next((ln.strip().lower()[:40] for ln in snippet if len(ln.strip()) >= 8), "")
            if not probe:
                continue
            pos = raw_lower.find(probe)
            if pos >= 0:
                pg = max((p for off, p in page_markers if off <= pos), default=page_markers[0][1])
                if pg not in matched_pages:
                    matched_pages.append(pg)

    from .ocr_enhance import crop_upscaled_compound_fraction_png

    chosen: list[dict[str, Any]] = []
    if matched_pages:
        by_num = {int(m.get("globalIndex") or m.get("pageNumber") or (idx + 1)): m for idx, m in enumerate(pages_meta)}
        for pg in matched_pages[:8]:
            if pg in by_num:
                chosen.append(by_num[pg])

    if not chosen:
        # Proportional slice fallback across batches when explicit page markers weren't matched
        n = len(pages_meta)
        start_i = min(n - 1, max(0, ((call_index - 1) * n) // max(1, total_batches)))
        chosen = pages_meta[start_i : start_i + 2]

    out_imgs: list[bytes] = [m["pngBytes"] for m in chosen]
    # Append high-clarity Official MS Target + Student Drawn Answer comparison cards for graphic sub-questions in multi-part batches!
    if zone_crops_by_q:
        for ctx in batch:
            if len(out_imgs) >= 8:
                break
            if (ctx.get("deterministicSignals") or {}).get("answerIsBlank"):
                continue
            zc = zone_crops_by_q.get(normalize_question_key(ctx.get("questionNumber")))
            r_it = ctx.get("rubricItem")
            ref_b64 = str(getattr(r_it, "referenceImageBase64", "") or "") if r_it is not None else ""
            if zc and zc.get("cropPngBytes") and (zc.get("isGraphicStructureQuestion") or ref_b64):
                out_imgs.append(_render_ctx_crop(ctx, zc))
    if len(batch) <= 2:
        for m in chosen:
            raw_src = m.get("rawPngBytes") or m.get("pngBytes") or b""
            for roi in (m.get("compoundFractionRois") or [])[:1]:
                if len(out_imgs) >= 6:
                    break
                zoom_png = crop_upscaled_compound_fraction_png(raw_src, roi)
                if zoom_png:
                    out_imgs.append(zoom_png)
    return out_imgs, [int(m.get("globalIndex", i + 1)) for i, m in enumerate(chosen)]


def _prepare_image_for_local_vlm(img_bytes: bytes) -> bytes:
    """Keep sub-question crops and continuation pages razor-sharp (max_side=1344, quality=86) for Qwen3-VL Metal inference."""
    if not img_bytes:
        return img_bytes
    return prepare_page_image_for_vision_ocr(img_bytes, max_side=1344, quality=86)


def _compress_exam_page_for_cloud_vision(img_bytes: bytes) -> bytes:
    """
    Token-optimized visual exam compressor for DeepSeek / Cloud Multimodal Pass 1:
    - Preserves pre-rendered RGB comparison cards (JPEG <= 520 KB, e.g. Official MS Target + Student Drawn Structure) resized to <=1024px.
    - Converts full A4 script PNGs into crisp, autocontrasted + unsharp-masked 960px grayscale JPEGs (quality=70, ~35–48 KB),
      cutting vision token usage by ~72% while keeping every exponent, stacked fraction, matrix entry, and diagram stroke sharp.
    """
    if not img_bytes:
        return img_bytes
    if _is_targeted_high_dpi_roi_jpeg(img_bytes):
        return img_bytes
    try:
        from PIL import Image, ImageFilter, ImageOps
        from .image_io import encode_pil_jpeg

        if img_bytes[:2] == b"\xff\xd8" and len(img_bytes) <= 520_000:
            with Image.open(io.BytesIO(img_bytes)) as jc:
                jw, jh = jc.size
                if max(jw, jh) <= 1344:
                    return img_bytes
                res_j = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
                sc_j = 1344.0 / float(max(jw, jh))
                rgb_j = jc.convert("RGB").resize((max(1, int(round(jw * sc_j))), max(1, int(round(jh * sc_j)))), res_j)
                return encode_pil_jpeg(rgb_j, quality=80, optimize=True)

        with Image.open(io.BytesIO(img_bytes)) as img:
            im = ImageOps.exif_transpose(img)
            gray = im.convert("L")
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            w, h = gray.size
            longest = max(w, h)
            if longest > 1344:
                scale = 1344.0 / float(longest)
                gray = gray.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), resampling)
            gray = ImageOps.autocontrast(gray, cutoff=0.4).filter(
                ImageFilter.UnsharpMask(radius=0.85, percent=90, threshold=2)
            )
            return encode_pil_jpeg(gray, quality=80, optimize=True)
    except Exception:
        return _compress_image_for_gemini(img_bytes, high_detail=False)


def _compress_image_for_gemini(img_bytes: bytes, *, high_detail: bool = False) -> bytes:
    """Downscale and JPEG-compress page images while keeping handwritten math & chemical structure cards razor-sharp."""
    if _is_targeted_high_dpi_roi_jpeg(img_bytes):
        return img_bytes
    if high_detail:
        if img_bytes[:2] == b"\xff\xd8" and len(img_bytes) <= 980_000:
            return img_bytes
        return prepare_page_image_for_vision_ocr(img_bytes, max_side=1620, quality=84)
    try:
        from PIL import Image

        with Image.open(io.BytesIO(img_bytes)) as img:
            gray = img.convert("L")
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            w, h = gray.size
            longest = max(w, h)
            if longest > 1280:
                scale = 1280.0 / longest
                gray = gray.resize((max(1, int(w * scale)), max(1, int(h * scale))), resampling)
            from .image_io import encode_pil_jpeg
            return encode_pil_jpeg(gray, quality=72, optimize=True)
    except Exception:
        return img_bytes
