from __future__ import annotations

import io
import pymupdf
from PIL import Image, ImageDraw

import gradeforge
from gradeforge.extraction import (
    UploadedDocument,
    extract_pdf_freehand_ink_boxes_norm,
    is_exam_reference_or_blank_filler_text,
    mask_native_pdf_text_for_student_ink_rgb,
)
from gradeforge.generative_ai import build_local_vlm_lean_grading_prompt, grade_with_gpt_precision
from gradeforge.local_vlm import resize_image_bytes_for_vlm
from gradeforge.ocr_enhance import detect_strikethrough_slash_zones
from gradeforge.precision import enrich_rubric_for_precision
from gradeforge.rubric import parse_rubric
from gradeforge.schemas import ExtractedDocument, MarkingResult, PrecisionOptions
from gradeforge.spatial_layout import crop_question_zone_images, extract_spatial_pages


def test_v44_version_and_reference_blank_filler_detection() -> None:
    assert gradeforge.__version__ == "5.2.0"
    assert is_exam_reference_or_blank_filler_text("BLANK PAGE")
    assert is_exam_reference_or_blank_filler_text(
        "Important values, constants and standards\nmolar gas constant R = 8.31 J K^-1 mol^-1"
    )
    assert is_exam_reference_or_blank_filler_text(
        "The Periodic Table of Elements\nGroup 1 2 13 14 15 16 17 18\nlanthanoids actinoids"
    )
    assert not is_exam_reference_or_blank_filler_text(
        "1 (a) Use the Periodic Table to deduce the electronic configuration of Fe2+. [1]"
    )


def test_v44_dual_plane_vector_ink_excludes_red_teacher_strokes() -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((290, 42), "2", fontsize=10)
    page.insert_text((50, 110), "1 (a) Complete Table 1.1 for PCl3 and PCl5. [2]", fontsize=12)
    page.insert_text((50, 260), "(b) State the formula of the white solid. ........................ [1]", fontsize=12)

    # Blue student stylus stroke inside 1(a)
    shape_blue = page.new_shape()
    shape_blue.draw_polyline([(140, 155), (146, 161), (152, 165), (160, 154), (168, 148), (176, 158), (182, 162)])
    shape_blue.finish(color=(0.05, 0.18, 0.85), width=2.0)
    shape_blue.commit()
    for dx in (0, 22, 44):
        s2 = page.new_shape()
        s2.draw_polyline([(145 + dx, 175), (148 + dx, 180), (152 + dx, 184), (156 + dx, 179), (160 + dx, 173), (164 + dx, 177)])
        s2.finish(color=(0.1, 0.1, 0.15), width=1.8)
        s2.commit()

    # Red teacher tick/annotation inside 1(b) — MUST be ignored so 1(b) remains 0-ink blank!
    shape_red = page.new_shape()
    shape_red.draw_polyline([(280, 255), (286, 262), (292, 268), (304, 252), (315, 241), (325, 232)])
    shape_red.finish(color=(0.88, 0.08, 0.08), width=2.4)
    shape_red.commit()

    boxes = extract_pdf_freehand_ink_boxes_norm(page, exclude_red_examiner=True)
    assert len(boxes) == 4
    assert all(b[3] < 0.25 for b in boxes)

    pdf_bytes = doc.tobytes()
    doc.close()

    rubric = enrich_rubric_for_precision(
        parse_rubric("1(a): +3 and +5 [2]\n1(b): P4O10 [1]", 3.0)
    )
    upload = UploadedDocument(
        file_name="dual_plane_sample.pdf",
        content_type="application/pdf",
        data=pdf_bytes,
        role="student_paper",
    )
    sp = extract_spatial_pages([upload])
    assert len(sp) == 1
    assert sp[0]["topPrintedCutoffY"] == 0.0
    assert sp[0]["vectorInkAuthoritative"] is True

    crops = crop_question_zone_images(sp, rubric)
    assert crops["1a"]["hasStudentInk"] is True
    assert crops["1b"]["hasStudentInk"] is False

    # Masking native printed text preserves student ink plane
    pix_img = Image.open(io.BytesIO(sp[0]["pngBytes"])).convert("RGB")
    masked = mask_native_pdf_text_for_student_ink_rgb(pix_img, sp[0]["nativePdfLines"], boxes)
    assert masked.size == pix_img.size


def test_v44_strikethrough_ignores_horizontal_fraction_bars_and_underlines() -> None:
    img = Image.new("RGB", (900, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Draw clean horizontal fraction bars and table borders (must produce 0 false slash zones)
    draw.line([(120, 320), (420, 320)], fill=(20, 20, 20), width=3)
    draw.line([(120, 520), (620, 520)], fill=(20, 20, 20), width=2)
    zones = detect_strikethrough_slash_zones(img)
    assert zones == []


def test_v44_high_res_vlm_resize_and_lean_prompt_and_zero_ink_gate() -> None:
    tall = Image.new("RGB", (1800, 2400), (250, 250, 250))
    buf = io.BytesIO()
    tall.save(buf, format="PNG", compress_level=1)
    resized_bytes = resize_image_bytes_for_vlm(buf.getvalue())
    with Image.open(io.BytesIO(resized_bytes)) as out_im:
        assert max(out_im.size) == 1344

    prec = PrecisionOptions(enableDoublePassModeration=False)
    rubric = enrich_rubric_for_precision(
        parse_rubric("1(a): +3 and +5 [2]\n1(b): P4O10 [1]", 3.0)
    )
    prompt = build_local_vlm_lean_grading_prompt(
        subject="Chemistry",
        report_language="en",
        precision=prec,
        question_contexts=[
            {
                "questionNumber": "1(a)",
                "maxQuestionMarks": 2.0,
                "atomicPoints": [{"pointId": "P1", "markCode": "B2", "maxMarks": 2.0, "requirement": "+3 and +5"}],
                "rejectedTerms": ["mobile electrons"],
                "studentAnswerEvidence": "+3, +5",
                "deterministicSignals": {},
            }
        ],
        prior_subparts=[],
        has_attached_images=True,
    )
    assert prompt.startswith("/no_think")
    assert len(prompt) < 2200
    assert "mobile electrons" in prompt

    # Verify Deterministic Vector Zero-Ink Blank Gate clamps hallucinated VLM marks on a 0-ink slot to 0.0
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((290, 42), "2", fontsize=10)
    page.insert_text((50, 110), "1 (a) Complete Table 1.1 for PCl3 and PCl5. [2]", fontsize=12)
    page.insert_text((50, 290), "(b) State the formula of the white solid. ........................ [1]", fontsize=12)
    for dx in (0, 20, 40, 60):
        sb = page.new_shape()
        sb.draw_polyline([(140 + dx, 160), (144 + dx, 167), (148 + dx, 172), (152 + dx, 164), (156 + dx, 158), (160 + dx, 163)])
        sb.finish(color=(0.05, 0.2, 0.85), width=2.0)
        sb.commit()
    pdf_b = doc.tobytes()
    doc.close()

    sp = extract_spatial_pages(
        [UploadedDocument(file_name="t.pdf", content_type="application/pdf", data=pdf_b, role="student_paper")]
    )

    def fake_vlm_caller(prompt_str: str, **kwargs):
        # Intentionally hallucinate 1.0 mark on blank 1(b) to verify Vector Zero-Ink Blank Gate revokes it!
        return (
            '{"breakdown":['
            '{"questionNumber":"1(A)","marks":2.0,"confidence":0.95,"evidence":["+3 +5"],"pointLedger":[{"pointId":"P1","markCode":"B2","status":"awarded","awardedMarks":2.0,"maxMarks":2.0,"verbatimQuote":"+3 +5","rationale":"Correct"}],"reasoning":"Both correct.","missingPoints":[],"studentComment":"Full marks."},'
            '{"questionNumber":"1(B)","marks":1.0,"confidence":0.85,"evidence":["white solid"],"pointLedger":[{"pointId":"P1","markCode":"B1","status":"awarded","awardedMarks":1.0,"maxMarks":1.0,"verbatimQuote":"white solid","rationale":"Printed stem echo"}],"reasoning":"Hallucinated printed stem.","missingPoints":[],"studentComment":"Full marks."}'
            ']}',
            {"provider": "local_vlm", "model": "qwen3_vl_4b", "usage": {"inputTokens": 100, "outputTokens": 80}},
        )

    verifier_stub = MarkingResult(
        totalAwarded=0.0,
        maxMarks=3.0,
        breakdown=[],
        overallFeedback="",
        engine="deterministic",
        rubric=rubric,
    )
    res = grade_with_gpt_precision(
        student_documents=[ExtractedDocument(fileName="t.pdf", role="student_paper", text="+3 +5", sourceType="pdf")],
        mark_scheme_document=ExtractedDocument(fileName="ms.txt", role="mark_scheme", text="1(a): +3 and +5 [2]\n1(b): P4O10 [1]", sourceType="text"),
        student_pages_meta=sp,
        precomputed_rubric=rubric,
        max_marks=3.0,
        expected_total_score=None,
        subject="Chemistry",
        heuristics=[],
        provider={"provider": "local_vlm", "model": "qwen3_vl_4b"},
        manual_context="",
        report_language="en",
        precision_options=prec,
        verifier_result=verifier_stub,
        base_warnings=[],
        api_caller=fake_vlm_caller,
    )
    by_q = {r.questionNumber: r.marks for r in res.breakdown}
    assert by_q["1(A)"] == 2.0
    assert by_q["1(B)"] == 0.0
    assert res.totalAwarded == 2.0


def test_v44_smooth_cpu_roi_cropping_and_post_cropmark_ink() -> None:
    from unittest.mock import patch
    from gradeforge.ocr_enhance import _configure_smooth_cpu_threads, run_on_device_ensemble_ocr
    from gradeforge.spatial_layout import cluster_student_ink_band_rois, extract_template_question_zones

    intra, inter = _configure_smooth_cpu_threads()
    assert 2 <= intra <= 4
    assert inter == 1

    # 1. Verify RapidOCR base_observations are never re-executed a second time inside run_on_device_ensemble_ocr
    sample_rgb = Image.new("RGB", (600, 800), (255, 255, 255))
    fake_base = [{"text": "PCl5", "confidence": 61.0, "x": 0.2, "top": 0.3, "w": 0.1, "h": 0.03, "source": "rapidocr"}]
    with patch("gradeforge.ocr_enhance.run_tiled_apple_vision_ocr", return_value=fake_base), patch(
        "gradeforge.ocr_enhance.run_rapidocr_ocr"
    ) as mock_rapid:
        out_obs = run_on_device_ensemble_ocr(sample_rgb, base_observations=fake_base)
        mock_rapid.assert_not_called()
        assert len(out_obs) == 1 and out_obs[0]["text"] == "PCl5"

    # 2. Verify freehand ink clustering skips 70%+ empty white space
    rois = cluster_student_ink_band_rois(
        [(0.18, 0.21, 0.34, 0.24), (0.36, 0.215, 0.52, 0.245), (0.20, 0.68, 0.45, 0.72)]
    )
    assert len(rois) == 2
    assert sum((r[2] - r[0]) * (r[3] - r[1]) for r in rois) < 0.25

    # 3. Verify pre-crop-mark printed skeletal pentagons are excluded while post-crop-mark short student strokes are kept
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    pent = page.new_shape()
    pent.draw_polyline([(140, 280), (155, 268), (170, 280), (164, 298), (146, 298), (140, 280)])
    pent.finish(color=(0.13, 0.12, 0.12), width=1.0)
    pent.commit()
    for cx, cy in ((38, 35), (557, 35), (38, 807), (557, 807)):
        cm = page.new_shape()
        cm.draw_line((cx - 8, cy), (cx + 8, cy))
        cm.finish(color=(0.0, 0.0, 0.0), width=2.83)
        cm.commit()
    stu = page.new_shape()
    stu.draw_polyline([(220, 420), (228, 432), (236, 418)])
    stu.finish(color=(0.11, 0.10, 0.10), width=1.6)
    stu.commit()

    fh_boxes = extract_pdf_freehand_ink_boxes_norm(page, exclude_red_examiner=True)
    assert len(fh_boxes) == 1
    assert fh_boxes[0][1] > 0.48
    doc.close()

    # 4. Verify upward Table 3.1 inclusion above '(a)(i) Complete Table 3.1. [1]'
    rub = parse_rubric("3(a)(i): red-brown liquid [1]\n3(a)(ii): bond length increases [2]", 3.0)
    fake_pages = [
        {
            "pageNumber": 8,
            "nativePdfLines": [
                {"page": 8, "text": "3 Group 17 elements are halogens.", "x": 0.083, "y": 0.076, "w": 0.45, "h": 0.018},
                {"page": 8, "text": "Table 3.1", "x": 0.46, "y": 0.153, "w": 0.10, "h": 0.018},
                {"page": 8, "text": "property | chlorine | bromine", "x": 0.21, "y": 0.191, "w": 0.50, "h": 0.018},
                {"page": 8, "text": "(a) (i) Complete Table 3.1. [1]", "x": 0.121, "y": 0.335, "w": 0.78, "h": 0.018},
                {"page": 8, "text": "(ii) Explain the trend in bond strength. ........ [2]", "x": 0.156, "y": 0.366, "w": 0.75, "h": 0.09},
            ],
        }
    ]
    z_map = extract_template_question_zones(fake_pages, rub)
    assert "3ai" in z_map and "3aii" in z_map
    assert z_map["3ai"]["y_start"] <= 0.145


import unittest

class TestV44AlexprDualPlaneAndCroppedVlm(unittest.TestCase):
    def test_all_v44_subsystems(self) -> None:
        test_v44_version_and_reference_blank_filler_detection()
        test_v44_dual_plane_vector_ink_excludes_red_teacher_strokes()
        test_v44_strikethrough_ignores_horizontal_fraction_bars_and_underlines()
        test_v44_high_res_vlm_resize_and_lean_prompt_and_zero_ink_gate()
        test_v44_smooth_cpu_roi_cropping_and_post_cropmark_ink()
