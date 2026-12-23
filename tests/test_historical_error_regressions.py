# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import unittest
from pathlib import Path

from tests import PAPER_FIXTURES

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]


class HistoricalAndDatasetRegressionTests(unittest.TestCase):
    def test_official_booklet_isolation_and_cmyk_cad_stroke_filter(self) -> None:
        import pymupdf as fitz

        from gradeforge.extraction import (
            UploadedDocument,
            extract_document,
            extract_pdf_freehand_ink_boxes_norm,
            is_official_exam_booklet_text,
        )

        # 1. Plain Modality-3 typed student essay is NEVER classified as an official booklet
        essay_doc = fitz.open()
        for idx in range(2):
            pg = essay_doc.new_page(width=595, height=842)
            pg.insert_text((72, 90), f"1(a) Memory Address Register stores the address on page {idx + 1}.", fontsize=12)
        essay_bytes = essay_doc.tobytes()
        essay_doc.close()
        extracted_essay = extract_document(
            UploadedDocument(role="student_paper", file_name="typed_essay.pdf", content_type="application/pdf", data=essay_bytes)
        )
        self.assertIn("Memory Address Register", extracted_essay.text)
        self.assertFalse(is_official_exam_booklet_text("1(a) Memory Address Register holds the address."))

        # 2. Blank official booklet with Pearson InDesign CMYK Rich Black (#231F20 -> 0.1367, 0.1220, 0.1253) CAD
        # must report 0 freehand strokes and emit 0 printed prompt leakage into student_paper text
        blank_doc = fitz.open()
        for idx, body_txt in enumerate(
            [
                "DO NOT WRITE IN THIS AREA\nTurn over\n*P66304A*\nPearson Edexcel International A Level\nCandidate surname",
                "1. Solve 2x + 3 = 11.\nDO NOT WRITE IN THIS AREA\nTurn over\n(Total for Question 1 is 3 marks)",
            ],
            start=1,
        ):
            pg = blank_doc.new_page(width=595, height=842)
            pg.insert_text((72, 90), body_txt, fontsize=11)
            if idx == 2:
                sh = pg.new_shape()
                sh.draw_line((120, 260), (260, 340))
                sh.draw_line((260, 340), (340, 260))
                sh.finish(color=(0.1367, 0.1220, 0.1253), width=1.5)
                sh.draw_line((120, 420), (300, 480))
                sh.draw_line((300, 480), (420, 420))
                sh.finish(color=(0.6553, 0.6636, 0.6735), width=1.2)
                sh.commit()
        fh_blank = extract_pdf_freehand_ink_boxes_norm(blank_doc[1])
        self.assertEqual(fh_blank, [])

        # GoodNotes #1E1B1B (0.1176, 0.1059, 0.1059) student stylus curve IS preserved even for 1 concise stroke
        sh_stu = blank_doc[1].new_shape()
        sh_stu.draw_bezier((140, 520), (155, 515), (170, 540), (185, 545))
        sh_stu.finish(color=(0.1176, 0.1059, 0.1059), width=2.2)
        sh_stu.commit()
        fh_stu = extract_pdf_freehand_ink_boxes_norm(blank_doc[1])
        self.assertEqual(len(fh_stu), 1)
        blank_only_bytes = blank_doc.tobytes()
        blank_doc.close()

        # Verify pure 0-ink blank booklet extraction drops printed prompt text
        zero_doc = fitz.open()
        for body_txt in (
            "DO NOT WRITE IN THIS AREA\nTurn over\n*P66304A*\nCandidate surname\nCentre Number",
            "1. Calculate the shortest path.\n(3)\nDO NOT WRITE IN THIS AREA\nTurn over\n(Total for Question 1 is 3 marks)",
        ):
            pg = zero_doc.new_page(width=595, height=842)
            pg.insert_text((72, 90), body_txt, fontsize=11)
        zero_bytes = zero_doc.tobytes()
        zero_doc.close()
        self.assertTrue(bool(blank_only_bytes))
        extracted_blank = extract_document(
            UploadedDocument(role="student_paper", file_name="blank_qp.pdf", content_type="application/pdf", data=zero_bytes)
        )
        self.assertEqual(extracted_blank.text.strip(), "")

    def test_equation_heading_guard_scanned_prompt_cutoff_and_redistribution(self) -> None:
        from gradeforge.rubric import parse_rubric
        from gradeforge.rubric_mapping import map_student_answers_and_stems_by_question
        from gradeforge.rubric_patterns import _is_boilerplate_line, question_heading_regex

        # Digit-leading equation '1 = S In (I + 40-091)' must NOT match Question 1
        self.assertIsNone(question_heading_regex("1").match("1 = S In (I + 40-091)"))
        self.assertTrue(_is_boilerplate_line("A2 Mathematics · Classwork"))
        self.assertTrue(_is_boilerplate_line("20250099 Willian | W7MQ-TR2BP9 | 1!/!1"))
        self.assertTrue(_is_boilerplate_line("http://britishstudentroom.wordpress.com/"))

        ms_text = "\n".join(
            [
                "Question | Scheme | Marks",
                "1 | M1 factorise ; A1 x = 2 | 2",
                "8(a) | B1 H = 52 bpm | 1",
                "8(b) | M1 rearrange ; A1 t = 1.54 | 2",
                "10(a) | M1 chain rule ; A1 dy/dx | 2",
                "10(b) | B1 exact minimum | 1",
            ]
        )
        rubric = parse_rubric(ms_text, 8.0)

        # Ancy Q8 scan: '1 = S In (...)' inside 8(d) + 'as. plug in t=0' -> stays inside Q8, 52 goes to 8(A), Q1 is empty!
        ancy_scan = "\n".join(
            [
                "A2 Mathematics · Homework | .Q8",
                "8. A scientist models heart rate H by",
                "t = 5 ln(1 + 4e^-0.9t)",
                "(a) Find H at t = 0 [1]",
                "1 = S In (I + 40-091)",
                "(b) Find t when H = 40 [2]",
                "as. plug in t=0, H = 32 + 40 - 20 = 52 b.p.m.",
                "b) t = 1.54",
            ]
        )
        mapped_ancy, _ = map_student_answers_and_stems_by_question(ancy_scan, rubric, strip_prompts=True)
        self.assertNotIn("1", mapped_ancy)
        self.assertIn("52", mapped_ancy.get("8(A)", ("", ""))[0])
        self.assertIn("1.54", mapped_ancy.get("8(B)", ("", ""))[0])

        # William Q10 unattempted worksheet with sandwiched parametric equation & detached 'dx'
        william_q10 = "\n".join(
            [
                "A2 Mathematics · Classwork | .Q10",
                "10. A curve C has parametric equations",
                "x = 4 cos(t + pi/6), y = 2 sin t",
                "(a) Find dy | [2]",
                "dx",
                "x = 4 cos(t + pi/6)",
                "(b) Find the point with minimum y-coordinate. [1]",
                "20250099 Willian | W7MQ-TR2BP9 | 1!/!1",
            ]
        )
        mapped_wil, _ = map_student_answers_and_stems_by_question(william_q10, rubric, strip_prompts=True)
        self.assertEqual(mapped_wil.get("10(A)", ("", ""))[0], "")
        self.assertEqual(mapped_wil.get("10(B)", ("", ""))[0], "")

    def test_reference_blank_copyright_and_portrait_spread_guards(self) -> None:
        from gradeforge.extraction import is_exam_reference_or_blank_filler_text
        from gradeforge.ocr_enhance import _score_vision_orientation, orient_and_split_spread_rgb
        from gradeforge.spatial_page_signals import _detect_page_booklet_metadata

        self.assertTrue(
            is_exam_reference_or_blank_filler_text(
                "PMT\nList of data, formulae and relationships\nAcceleration of free fall g = 9.81 m s^-2"
            )
        )
        self.assertTrue(
            is_exam_reference_or_blank_filler_text(
                "To avoid the issue of disclosure of answer-related information to candidates, all copyright acknowledgements..."
            )
        )
        self.assertTrue(
            is_exam_reference_or_blank_filler_text(
                "DO NOT WRITE IN THIS MARGIN\nMARGIN\nBLANK PAGE\n* 0 0 0 0 8 0 0 0 0 5 *\n9701/23/O/N/24"
            )
        )
        self.assertTrue(
            is_exam_reference_or_blank_filler_text(
                "DO NOT WRITE IN THIS MARGIN\nAdditional Page\nIf you use the following page to complete the answer..."
            )
        )
        # Additional Page WITH actual student chemistry work must NEVER be skipped
        self.assertFalse(
            is_exam_reference_or_blank_filler_text(
                "Additional Page\nIf you use the following page to complete the answer...\nQ4(b) n(HCl) = 0.025 mol"
            )
        )

        # Rotated 'DO NOT WRITE IN THIS MARGIN' stamps are ignored by orientation scorer
        sc, wd, _cf, _ur = _score_vision_orientation(
            [
                {"text": "DO NOT WRITE IN THIS MARGIN", "x": 0.02, "w": 0.03, "h": 0.40, "confidence": 99.0},
                {"text": "MARGIN", "x": 0.94, "w": 0.03, "h": 0.25, "confidence": 99.0},
            ],
            img_w=1000,
            img_h=1400,
        )
        self.assertEqual((sc, wd), (0.0, 0))

        # Portrait page with allow_spread_split=False never splits into 2 halves
        portrait = Image.new("RGB", (600, 900), (255, 255, 255))
        dr = ImageDraw.Draw(portrait)
        dr.text((60, 120), "Additional Page", fill=(20, 20, 20))
        parts = orient_and_split_spread_rgb(portrait, lock_upright=True, allow_spread_split=False)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0][4], "")

        # Raster/zero-ink printed question page is NOT marked isBlankContinuation
        q_lines = [
            {"text": "4(d)(i) Explain this observation. [2]", "x": 0.08, "y": 0.16, "w": 0.55, "h": 0.02},
            {"text": "[2]", "x": 0.86, "y": 0.24, "w": 0.04, "h": 0.02},
        ]
        meta_q = _detect_page_booklet_metadata(
            q_lines,
            native_lines=q_lines,
            plain_text="4(d)(i) Explain this observation. [2]\n[2]",
            freehand_boxes=[],
            is_born_digital_pdf=True,
        )
        self.assertFalse(meta_q["isBlankContinuation"])
        self.assertTrue(meta_q["isZeroInkQuestionPage"])

        # Born-digital 'Question 3 continued' page WITH vector stylus strokes MUST stay non-blank,
        # whereas without vector strokes it IS classified as isBlankContinuation.
        cont_lines = [
            {"text": "Question 3 continued", "x": 0.35, "y": 0.06, "w": 0.30, "h": 0.02},
            {"text": "(Total for Question 3 is 9 marks)", "x": 0.45, "y": 0.88, "w": 0.40, "h": 0.02},
        ]
        cont_text = "Question 3 continued\n(Total for Question 3 is 9 marks)"
        meta_cont_ink = _detect_page_booklet_metadata(
            cont_lines,
            native_lines=cont_lines,
            plain_text=cont_text,
            freehand_boxes=[(0.18, 0.25, 0.42, 0.30)],
            is_born_digital_pdf=True,
        )
        self.assertFalse(meta_cont_ink["isBlankContinuation"])
        meta_cont_empty = _detect_page_booklet_metadata(
            cont_lines,
            native_lines=cont_lines,
            plain_text=cont_text,
            freehand_boxes=[],
            is_born_digital_pdf=True,
        )
        self.assertTrue(meta_cont_empty["isBlankContinuation"])

        # Continuation-page ordering: 'Question 2 continued' with ink must stay BEFORE blank
        # 'Question 2 continued' pages rather than being pushed to the end.
        from gradeforge.spatial_page_signals import _order_image_spatial_pages_by_exam_sequence

        ordered_cont = _order_image_spatial_pages_by_exam_sequence(
            [
                {"pageNumber": 1, "sourcePage": 4, "explicitMainQuestion": 2, "continuedQuestion": None, "lines": [{"text": "Question 2"}]},
                {"pageNumber": 2, "sourcePage": 5, "explicitMainQuestion": None, "continuedQuestion": 2, "lines": [{"text": "Question 2 continued"}]},
                {"pageNumber": 3, "sourcePage": 6, "explicitMainQuestion": 2, "continuedQuestion": 2, "lines": [{"text": "Question 2 continued"}]},
                {"pageNumber": 4, "sourcePage": 7, "explicitMainQuestion": 2, "continuedQuestion": 2, "lines": [{"text": "Question 2 continued"}]},
            ]
        )
        self.assertEqual([p["sourcePage"] for p in ordered_cont], [4, 5, 6, 7])

    def test_rubric_asterisk_and_duplicate_roman_repair_and_budget(self) -> None:
        from gradeforge.mark_budget import extract_declared_paper_max_marks, resolve_and_audit_rubric_mark_budget
        from gradeforge.rubric import parse_rubric

        wph_like_ms = "\n".join(
            [
                "| Question | Answer | Mark |",
                "1 | B1 correct | 1",
                "2 | M2 method ; A3 exact | 5",
                "14* | Indicative content: IC1 ; IC2 ; Max 6 | 6",
                "| | Total for question 14 | 6",
                "TOTAL FOR PAPER = 12 MARKS",
            ]
        )
        self.assertEqual(extract_declared_paper_max_marks(mark_scheme_text=wph_like_ms), 12.0)
        self.assertEqual(
            extract_declared_paper_max_marks(
                spatial_pages=[{"isCoverPage": True, "nativePdfLines": [{"text": "• The total mark for this paper is 90."}]}]
            ),
            90.0,
        )
        rub_wph = parse_rubric(wph_like_ms, 100.0)
        rub_wph, rmax_wph, _ = resolve_and_audit_rubric_mark_budget(
            rub_wph, requested_max_marks=100.0, mark_scheme_text=wph_like_ms
        )
        self.assertEqual(rmax_wph, 12.0)
        self.assertIn("14", {r.questionNumber for r in rub_wph})

        caie_typo_ms = "\n".join(
            [
                "Maximum Mark | 60",
                "Question | Answer | Marks",
                "4(a)(i) | step one | 1",
                "4(a)(ii) | step two | 1",
                "4(a)(ii) | typo third step worth 2 | 2",
                "4(a)(iv) | step four | 2",
            ]
        )
        self.assertEqual(extract_declared_paper_max_marks(mark_scheme_text=caie_typo_ms), 60.0)
        rub_typo = parse_rubric(caie_typo_ms, 100.0)
        qnums = [r.questionNumber for r in rub_typo]
        self.assertEqual(qnums, ["4(A)(I)", "4(A)(II)", "4(A)(III)", "4(A)(IV)"])
        self.assertEqual(rub_typo[2].maxQuestionMarks, 2.0)

    def test_applecn_ui_design_methodology_and_preserved_hooks(self) -> None:
        index_html = (REPO_ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        base_css = (REPO_ROOT / "ui" / "styles" / "base.css").read_text(encoding="utf-8")
        wb_css = (REPO_ROOT / "ui" / "styles" / "workbench.css").read_text(encoding="utf-8")
        i18n_js = (REPO_ROOT / "ui" / "js" / "i18n_and_state.js").read_text(encoding="utf-8")

        self.assertIn('data-platform="macos"', index_html)
        self.assertIn("v6.1.1", index_html)
        self.assertIn('id="topMoreMenuBtn"', index_html)
        self.assertIn("applyApplePlatformAttribute", i18n_js)
        self.assertIn("document.hidden", i18n_js)

        for token in (
            "--grouped-background-1",
            "--separator",
            "--corner-2xl",
            "--material-glass-blur",
            "--elevation-segment",
            "--elevation-thumb",
            "--system-blue",
            "--spring-snappy",
            "--spring-smooth",
            ".apple-inset-list",
            ".top-more-popover",
            "@media (prefers-reduced-transparency: reduce)",
            "@media (prefers-contrast: more)",
            "@media (prefers-reduced-motion: reduce)",
            ".top-tab-glider",
            "gfScanSweep",
        ):
            self.assertIn(token, base_css)
        self.assertIn("gfConnectorFlow", wb_css)
        self.assertIn("var(--corner-2xl)", wb_css)

    def test_uppercase_visual_zone_slicing_and_boltzmann_peak_shift_and_gates(self) -> None:
        from gradeforge.chem_analyzers import _analyze_boltzmann_or_catalyst_ea
        from gradeforge.chem_visual_scanner import (
            _split_question_parts,
            extract_page_dual_plane_polylines,
            locate_exact_subquestion_band,
            scan_scientific_graphic_zone_on_device,
        )
        from gradeforge.precision_finalize import finalize_question_breakdown_item
        from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem

        self.assertEqual(_split_question_parts("3(A)(I)"), ("3", "a", "i"))
        self.assertEqual(_split_question_parts("3(A)(IV)"), ("3", "a", "iv"))

        synth_blocks = [
            {"bbox": (0.16, 0.14, 0.78, 0.16), "text": "Fig. 3.1 shows the distribution of energies."},
            {"bbox": (0.47, 0.40, 0.53, 0.41), "text": "Fig. 3.1"},
            {"bbox": (0.16, 0.43, 0.88, 0.45), "text": "(i) Sketch on Fig. 3.1 the shape of the curve."},
            {"bbox": (0.16, 0.48, 0.78, 0.50), "text": "(ii) Explain why increasing the temperature increases rate."},
            {"bbox": (0.15, 0.66, 0.87, 0.68), "text": "(iv) Annotate Fig. 3.2 to show the effect of adding nickel."},
        ]
        b_i = locate_exact_subquestion_band("3(A)(I)", synth_blocks, [])
        b_iv = locate_exact_subquestion_band("3(A)(IV)", synth_blocks, [])
        self.assertLess(b_i[0], 0.10)
        self.assertLess(b_i[1], 0.50)
        self.assertGreater(b_iv[0], 0.60)

        # Sub-pixel noise (0.404 vs 0.398) does NOT pass peakShiftedRight; true shift (0.440) DOES
        tmpl_curve = {
            "bbox": (0.319, 0.205, 0.709, 0.350),
            "kinds": ["c"],
            "pts": [[0.319, 0.350], [0.398, 0.205], [0.550, 0.300], [0.709, 0.348]],
            "upperPeakPt": (0.398, 0.205),
        }
        stud_unshifted = [
            {
                "bbox": (0.321, 0.270, 0.793, 0.351),
                "pts": [[0.321, 0.351], [0.404, 0.270], [0.590, 0.308], [0.793, 0.340]],
                "upperPeakPt": (0.404, 0.270),
            }
        ]
        scan_unshifted = _analyze_boltzmann_or_catalyst_ea(
            stud_unshifted, [tmpl_curve], [], "temperature is increased"
        )
        self.assertTrue(scan_unshifted["peakLower"])
        self.assertFalse(scan_unshifted["peakShiftedRight"])

        stud_shifted = [
            {
                "bbox": (0.321, 0.270, 0.793, 0.351),
                "pts": [[0.321, 0.351], [0.440, 0.270], [0.600, 0.308], [0.793, 0.340]],
                "upperPeakPt": (0.440, 0.270),
            }
        ]
        scan_shifted = _analyze_boltzmann_or_catalyst_ea(
            stud_shifted, [tmpl_curve], [], "temperature is increased"
        )
        self.assertTrue(scan_shifted["peakShiftedRight"])

        # Deterministic gate caps 3/4 Boltzmann features at 1/2 & revokes invalid 2nd curve on catalyst Ea
        r_3ai = RubricItem(
            questionNumber="3(A)(I)",
            maxQuestionMarks=2.0,
            commandWord="Diagram / Table",
            criteria="B1: two features ; B2: all four features",
            atomicPoints=[
                AtomicMarkPoint(pointId="B1", markCode="B1", requirement="At least 2 of 4 features", maxMarks=1.0),
                AtomicMarkPoint(pointId="B2", markCode="B1", requirement="All 4 features including peak shifted right", maxMarks=1.0),
            ],
        )
        row_3ai, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)(I)",
                "marks": 2.0,
                "pointLedger": [
                    {"pointId": "B1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "[Diagram] lower curve"},
                    {"pointId": "B2", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "[Diagram] shifted right"},
                ],
            },
            context={
                "subject": "Chemistry",
                "rubricItem": r_3ai,
                "studentAnswerEvidence": "[Diagram] curve on Fig 3.1",
                "hasMultimodalPageImage": True,
                "vectorInkAuthoritative": True,
                "onDeviceVisualScanData": scan_unshifted,
            },
            full_student_text="",
            precision=PrecisionOptions(),
        )
        self.assertEqual(row_3ai.marks, 1.0)

        r_3aiv = RubricItem(
            questionNumber="3(A)(IV)",
            maxQuestionMarks=1.0,
            commandWord="Diagram / Table",
            criteria="B1: vertical line Ea(cat) left of EA",
            atomicPoints=[AtomicMarkPoint(pointId="B1", markCode="B1", requirement="Ea(cat) left of EA", maxMarks=1.0)],
        )
        row_3aiv, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "3(A)(IV)",
                "marks": 1.0,
                "pointLedger": [{"pointId": "B1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "[Diagram] curve"}],
            },
            context={
                "subject": "Chemistry",
                "rubricItem": r_3aiv,
                "studentAnswerEvidence": "[Diagram] second curve",
                "hasMultimodalPageImage": True,
                "vectorInkAuthoritative": True,
                "onDeviceVisualScanData": {"diagramType": "catalyst_ea_annotation", "drewInvalidSecondCurve": True, "validCatalystEaShift": False},
            },
            full_student_text="",
            precision=PrecisionOptions(),
        )
        self.assertEqual(row_3aiv.marks, 0.0)

        # Real dataset script Page 6 verification when mounted
        chem_pdf = PAPER_FIXTURES / "GradeForge Dataset/CAIE_Chemistry_9701/2025_May-Jun_9701_21/Students/Alex/9701_s25_qp_21_Alex_Script.pdf"
        if chem_pdf.exists():
            import pymupdf as fitz

            doc = fitz.open(str(chem_pdf))
            planes = extract_page_dual_plane_polylines(doc[5])
            doc.close()
            planes["lines"] = []
            sc_i = scan_scientific_graphic_zone_on_device(
                question_number="3(A)(I)",
                question_stem="(i) Sketch on Fig. 3.1 when temperature is increased.",
                criteria="peak lower, peak shifted right, starts at origin",
                spatial_page=planes,
            )
            self.assertEqual(sc_i["diagramType"], "boltzmann_curve")
            self.assertFalse(sc_i["peakShiftedRight"])

    def test_multivar_equation_equivalence_and_science_precision_gates(self) -> None:
        from gradeforge.precision_finalize import finalize_question_breakdown_item
        from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem
        from gradeforge.symbolic_verifier import verify_mathematical_equivalence

        self.assertTrue(verify_mathematical_equivalence("2y - 8x = -45", "8x - 2y - 45 = 0").equivalent)
        self.assertTrue(verify_mathematical_equivalence("v = -1/sqrt(3) u", "u + sqrt(3) v = 0").equivalent)
        self.assertTrue(verify_mathematical_equivalence("ty - t^3 x = 3 - 3t^4", "y - t^2 x = 3/t - 3t^3").equivalent)
        self.assertFalse(verify_mathematical_equivalence("x(x - 2) = 0", "x - 2 = 0").equivalent)

        prec = PrecisionOptions()
        science_cases = [
            ("2(E)", "same, no change / not affected owtte", "almost the same", "is not affected"),
            ("3(A)(II)", "greater proportion of molecules have energy >= EA owtte", "the molecules have greater energy than EA", "greater proportion of molecules have energy >= EA"),
            ("5(C)(II)", "C is not as strong an acid as B owtte", "B is stronger than C.", "B is a stronger acid than C."),
            ("5(D)(I)", "NaOH(aq) AND heat", "step 1 add NaOH, heat", "step 1 add NaOH(aq), heat"),
        ]
        for qn, req_s, bad_ev, good_ev in science_cases:
            r_it = RubricItem(
                questionNumber=qn,
                maxQuestionMarks=1.0,
                commandWord="Explain",
                criteria=f"B1: {req_s}",
                atomicPoints=[AtomicMarkPoint(pointId="P1", markCode="B1", requirement=req_s, maxMarks=1.0)],
            )
            bad_row, _ = finalize_question_breakdown_item(
                raw_row={
                    "questionNumber": qn,
                    "marks": 1.0,
                    "pointLedger": [{"pointId": "P1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": bad_ev}],
                },
                context={"subject": "Chemistry", "rubricItem": r_it, "studentAnswerEvidence": bad_ev},
                full_student_text=bad_ev,
                precision=prec,
            )
            self.assertEqual(bad_row.marks, 0.0, f"{qn} should revoke {bad_ev!r}")
            good_row, _ = finalize_question_breakdown_item(
                raw_row={
                    "questionNumber": qn,
                    "marks": 1.0,
                    "pointLedger": [{"pointId": "P1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": good_ev}],
                },
                context={"subject": "Chemistry", "rubricItem": r_it, "studentAnswerEvidence": good_ev},
                full_student_text=good_ev,
                precision=prec,
            )
            self.assertEqual(good_row.marks, 1.0, f"{qn} should accept {good_ev!r}")

    def test_stem_symbolic_multimodal_gates_and_subpart_isolation(self) -> None:
        from gradeforge.precision_finalize import finalize_question_breakdown_item
        from gradeforge.schemas import AtomicMarkPoint, PrecisionOptions, RubricItem

        prec = PrecisionOptions(markGranularity=1.0, strictness="strict_exam_board")

        # 1. Miscopied +2/29 e^(5x) vs +2/39 e^(5x) on WFM02 Q6(B)
        r_6b = RubricItem(
            questionNumber="6(B)",
            maxQuestionMarks=2.0,
            commandWord="Calculate / Derive",
            criteria="M1: finds B=-1/13 ; A1: y = e^(x/2)(-2/39 cos 3x - 1/13 sin 3x) + 2/39 e^(5x)",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="M1", markType="M", requirement="Solves B = -1/13", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="A1", markType="A", requirement="y = e^(x/2)(-2/39 cos 3x - 1/13 sin 3x) + 2/39 e^(5x)", maxMarks=1.0),
            ],
        )
        row_6b, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "6(B)",
                "marks": 2.0,
                "studentTranscription": "B = -1/13\ny = e^(x/2)(-2/39 cos 3x - 1/13 sin 3x) + 2/29 e^(5x)",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "B = -1/13"},
                    {"pointId": "P2", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "y = e^(x/2)(-2/39 cos 3x - 1/13 sin 3x) + 2/29 e^(5x)"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_6b, "studentAnswerEvidence": "B=-1/13", "hasMultimodalPageImage": True},
            full_student_text="y = ...",
            precision=prec,
        )
        self.assertEqual(row_6b.marks, 1.0)

        # 2. Sign-change endpoint arithmetic slip f(2) = 2*sqrt(2) vs 2*sqrt(2) - 1 on WFM01 Q7(A)
        r_7a = RubricItem(
            questionNumber="7(A)",
            maxQuestionMarks=2.0,
            commandWord="Calculate / Derive",
            questionStem="Show that f(x) = 0 has a root in the interval [1, 2].",
            criteria="M1: evaluates f(1) = -1 ; A1: f(2) = 2sqrt(2) - 1 and sign change",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="M1", markType="M", requirement="Evaluates f(1) = -1", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="A1", markType="A", requirement="f(2) = 2*sqrt(2) - 1 and change of sign", maxMarks=1.0),
            ],
        )
        row_7a, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "7(A)",
                "marks": 2.0,
                "studentTranscription": "f(1) = -1, f(2) = 2*sqrt(2) > 0, sign change so root in [1,2]",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "f(1) = -1"},
                    {"pointId": "P2", "markCode": "A1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "f(2) = 2*sqrt(2) > 0, sign change"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_7a, "studentAnswerEvidence": "f(1)=-1, f(2)=2sqrt(2)", "hasMultimodalPageImage": True},
            full_student_text="",
            precision=prec,
        )
        self.assertEqual(row_7a.marks, 1.0)

        # 3. Clean-VLM 'Show all stages' skipped limit substitution & 'Show that' missing conclusion
        r_5b = RubricItem(
            questionNumber="5(B)",
            maxQuestionMarks=2.0,
            questionStem="In this question you must show all stages of your working.",
            criteria="M1: integrates ; dM1: substitutes limits 0 and 2pi/3 ; Examiner note: Must see evidence of substitution.",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="M1", markType="M", requirement="Integrates", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="dM1", markType="M", requirement="Substitutes limits", maxMarks=1.0),
            ],
        )
        row_5b, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "5(B)",
                "marks": 2.0,
                "studentTranscription": r"\left[ 2\theta - 4\sqrt{3}\ln|\cos(\theta/2)| \right]_{0}^{\frac{2\pi}{3}} = 2\sqrt{3}\ln 2 + \frac{2}{3}\pi",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "2theta"},
                    {"pointId": "P2", "markCode": "dM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "2sqrt(3)ln 2"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_5b, "studentAnswerEvidence": "area", "hasMultimodalPageImage": True},
            full_student_text="",
            precision=prec,
        )
        self.assertEqual(row_5b.marks, 1.0)

        # Positive control: explicit upper - lower numeric substitution retains full marks
        row_5b_ok, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "5(B)",
                "marks": 2.0,
                "studentTranscription": r"\left[ 2\theta - 4\sqrt{3}\ln|\cos(\theta/2)| \right]_{0}^{\frac{2\pi}{3}} = \left(\frac{4\pi}{3} - 4\sqrt{3}\ln(\frac{1}{2})\right) - (0 - 0) = 2\sqrt{3}\ln 2 + \frac{2}{3}\pi",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "2theta"},
                    {"pointId": "P2", "markCode": "dM1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "ln(1/2)"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_5b, "studentAnswerEvidence": "area", "hasMultimodalPageImage": True},
            full_student_text="",
            precision=prec,
        )
        self.assertEqual(row_5b_ok.marks, 2.0)

        # Clean-VLM proof cso gate: false divisibility claim '4^k = 18m - 6k + 10 is divisible by 18' revokes A1*
        r_9 = RubricItem(
            questionNumber="9",
            maxQuestionMarks=2.0,
            questionStem="Prove by induction that 4^n + 6n - 10 is divisible by 18.",
            criteria="M1: induction step ; A1*: conclusion cso",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="M1", markType="M", requirement="Assumes n=k and expands f(k+1)", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="A1*", markType="A", requirement="Concludes true for all n >= 2 (cso)", maxMarks=1.0),
            ],
        )
        row_9, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "9",
                "marks": 2.0,
                "studentTranscription": "4^k + 6k - 10 = 18m\n4^k = 18m - 6k + 10 is divisible by 18\nf(k+1) = 18(4m - k + 2)\ntherefore true for all n >= 2",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "M1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "f(k+1) = 18(4m - k + 2)"},
                    {"pointId": "P2", "markCode": "A1*", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "therefore true for all n >= 2"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_9, "studentAnswerEvidence": "induction", "hasMultimodalPageImage": True},
            full_student_text="",
            precision=prec,
        )
        self.assertEqual(row_9.marks, 1.0)

        r_8a = RubricItem(
            questionNumber="8(A)",
            maxQuestionMarks=1.0,
            questionStem="(a) Show that Q lies on the parabola.",
            criteria="B1*: y^2=16/p^2 and 8x=16/p^2 with minimal conclusion",
            atomicPoints=[AtomicMarkPoint(pointId="P1", markCode="B1*", markType="B", requirement="Verifies and concludes", maxMarks=1.0)],
        )
        row_8a, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "8(A)",
                "marks": 1.0,
                "studentTranscription": "y^2 = (-4/p)^2 = 16/p^2, 8x = 8(2/p^2) = 16/p^2",
                "pointLedger": [{"pointId": "P1", "markCode": "B1*", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "y^2 = 16/p^2, 8x = 16/p^2"}],
            },
            context={"subject": "Mathematics", "rubricItem": r_8a, "studentAnswerEvidence": "y^2=16/p^2", "hasMultimodalPageImage": True},
            full_student_text="",
            precision=prec,
        )
        self.assertEqual(row_8a.marks, 0.0)

        # 4. Compact ledger eff_mtype cascade (M1 -> M0 -> A1 with omitted markCode) & sibling subpart guard (5A vs 5C)
        r_8b = RubricItem(
            questionNumber="8(B)",
            maxQuestionMarks=3.0,
            criteria="M1: sub |z|=2 ; M1: squares moduli ; A1: v = sqrt(3) u",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="M1", markType="M", requirement="Substitutes |z|=2", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="M1", markType="M", requirement="Squares moduli", maxMarks=1.0),
                AtomicMarkPoint(pointId="P3", markCode="A1", markType="A", requirement="v = sqrt(3) u", maxMarks=1.0),
            ],
        )
        row_8b, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "8(B)",
                "marks": 2.0,
                "pointLedger": [
                    {"pointId": "P1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "|z|=2"},
                    {"pointId": "P2", "status": "not_awarded", "awardedMarks": 0.0, "maxMarks": 1.0, "verbatimQuote": ""},
                    {"pointId": "P3", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "v = sqrt(3) u"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_8b, "studentAnswerEvidence": "|z|=2\nv = sqrt(3) u", "hasMultimodalPageImage": True},
            full_student_text="",
            precision=prec,
        )
        self.assertEqual(row_8b.marks, 1.0)

        r_5a = RubricItem(
            questionNumber="5(A)",
            maxQuestionMarks=2.0,
            criteria="B1: 7 ; B1: 9/k",
            atomicPoints=[
                AtomicMarkPoint(pointId="P1", markCode="B1", markType="B", requirement="y-coordinate 7", maxMarks=1.0),
                AtomicMarkPoint(pointId="P2", markCode="B1", markType="B", requirement="x-coordinate 9/k", maxMarks=1.0),
            ],
        )
        shared_5_ev = "a) y = 9 - 2 = 7, A(0, 7)\nc) B = (9/k, -2), 3k - 18 > -2k"
        row_5a, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "5(A)",
                "marks": 2.0,
                "studentTranscription": "A(0, 7)",
                "pointLedger": [
                    {"pointId": "P1", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "A(0, 7)"},
                    {"pointId": "P2", "markCode": "B1", "status": "awarded", "awardedMarks": 1.0, "maxMarks": 1.0, "verbatimQuote": "B = (9/k, -2)"},
                ],
            },
            context={"subject": "Mathematics", "rubricItem": r_5a, "studentAnswerEvidence": shared_5_ev, "hasMultimodalPageImage": True},
            full_student_text=shared_5_ev,
            precision=prec,
        )
        self.assertEqual(row_5a.marks, 1.0)


if __name__ == "__main__":
    unittest.main()
