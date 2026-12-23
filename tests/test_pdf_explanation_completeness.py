# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import io
import json
import shutil
import unicodedata
import unittest

from PIL import Image, ImageDraw

import gradeforge
from gradeforge.config import HISTORY_FILE, PAGE_ASSETS_DIR
from gradeforge.precision import finalize_question_breakdown_item
from gradeforge.reports import build_pdf_report
from gradeforge.schemas import AtomicMarkPoint, BreakdownItem, PrecisionOptions, RubricItem


def _make_blank_script_png(label: str) -> bytes:
    img = Image.new("RGB", (900, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([36, 36, 864, 1164], outline=(185, 195, 210), width=2)
    draw.text((64, 60), label, fill=(20, 25, 35))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class V310PdfExplanationCompletenessTests(unittest.TestCase):
    def test_version_is_3_10_0_or_later(self) -> None:
        parts = tuple(int(x) for x in gradeforge.__version__.split(".")[:3])
        self.assertGreaterEqual(parts, (3, 10, 0))

    def test_shared_page_3a_and_3b_fit_same_spread_with_clean_rationales_and_no_noise(self) -> None:
        import pymupdf as fitz

        session_dir = PAGE_ASSETS_DIR / "test_v310_shared_page_session"
        session_dir.mkdir(parents=True, exist_ok=True)
        try:
            for p_no, title in ((1, "Cover Sheet Instructions"), (2, "Page 2: Q3(a) & Q3(b)")):
                (session_dir / f"page_{p_no}.png").write_bytes(_make_blank_script_png(title))

            sample_result = {
                "subject": "Mathematics",
                "totalAwarded": 6.0,
                "maxMarks": 7.0,
                "overallConfidence": 0.96,
                "confidenceLevel": "high",
                "definitelyNeedsHumanRevision": True,
                "humanRevisionWarnings": [
                    "Q3(A)（得分 4/4，置信度 97%）：Large delta vs lexical pre-check (0/4)"
                ],
                "overallFeedback": "Q3 method marks solid across both parts.",
                "reportNarrative": (
                    "总体判断\n"
                    "Mathematics: 6/7.\n"
                    "Q3(A): 本题 4/4，完整完成求导、法线斜率与直线方程推导，过程严谨、符号清晰且无多余步骤，"
                    "全部四个采分点均有明确证据支持，包括 dy/dx = -9/x^2 与 ty - t^3x = 3 - 3t^4 的最终等价形式。"
                    "因此全部授予 B1/M1/M1/A1，无需额外人工复核或扣分调整。\n"
                    "Q3(B): " + ("详细说明过程步骤完整且方程建立准确，" * 16) + "理由：最终坐标符号与位置颠倒导致 A1 未授予。"
                ),
                "engine": "chatgpt-deepseek-reasoner-precision-v3",
                "scriptPages": [
                    {
                        "pageNumber": 1,
                        "fileName": "Scanned Document.pdf",
                        "isCoverPage": True,
                        "imageUrl": "/api/page-assets/test_v310_shared_page_session/page_1.png",
                    },
                    {
                        "pageNumber": 2,
                        "fileName": "Scanned Document.pdf",
                        "isCoverPage": False,
                        "imageUrl": "/api/page-assets/test_v310_shared_page_session/page_2.png",
                    },
                ],
                "breakdown": [
                    {
                        "questionNumber": "3(A)",
                        "marks": 4.0,
                        "maxQuestionMarks": 4.0,
                        "confidence": 0.97,
                        "reviewFlag": True,
                        "reviewReasons": ["Large delta vs lexical pre-check (0/4)"],
                        "scannedAnswer": "a) \\frac{dy}{dx} = -9x^{-2}\nm_N = t^2\nty - t^3x = 3 - 3t^4\n[On-Device OCR]: P 7 3 486A0 4 3 | 國量口國",
                        "reasoning": "B1、M1、M1、A1 四个采分点均有显式证据并全部命中，4/4 正确。",
                        "moderatorNote": "已确认 Pass 1 的评分记录：全部采分点准确，4/4 成立。",
                        "unitAndSigFigCheck": "本题无单位与有效数字要求。",
                        "anchorPage": 2,
                        "anchorY": 0.611,
                        "answerSegments": [
                            {"page": 2, "x": 0.16, "y": 0.58, "w": 0.34, "h": 0.22, "segmentIndex": 1, "statusColor": "green"}
                        ],
                        "pointLedger": [
                            {"pointId": "B1_deriv", "markCode": "B1", "requirement": "Correct derivative", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "\\frac{dy}{dx} = -9x^{-2}", "rationale": "由 y=9/x 求导得 -9x^-2，满足 B1。"},
                            {"pointId": "M1_grad", "markCode": "M1", "requirement": "Normal gradient", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "m_N = t^2", "rationale": "负倒数法正确求得法线斜率。"},
                            {"pointId": "M1_line", "markCode": "M1", "requirement": "Point-slope line", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "y - 3/t = t^2(x - 3t)", "rationale": "点斜式代入正确。"},
                            {"pointId": "A1_eq", "markCode": "A1", "requirement": "Final form", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "ty - t^3x = 3 - 3t^4", "rationale": "整理形式与标准答案一致。"},
                        ],
                    },
                    {
                        "questionNumber": "3(B)",
                        "marks": 2.0,
                        "maxQuestionMarks": 3.0,
                        "confidence": 0.95,
                        "reviewFlag": True,
                        "reviewReasons": ["Large delta vs lexical pre-check (0/3)"],
                        "scannedAnswer": "b) 8x^2 - 45x - 18 = 0\n(-8/3, -24)",
                        "reasoning": "M1 建立方程与 DM1 解二次方程均命中；A1 因最终坐标错误而不授予。",
                        "missingPoints": ["[A1] Correct coordinates (-3/8, -24) must be paired properly"],
                        "moderatorNote": "已确认 Pass 1 的评分记录：2/3 成立。",
                        "unitAndSigFigCheck": "本题无单位与有效数字要求。",
                        "anchorPage": 2,
                        "anchorY": 0.756,
                        "answerSegments": [
                            {"page": 2, "x": 0.50, "y": 0.56, "w": 0.34, "h": 0.24, "segmentIndex": 1, "statusColor": "yellow"}
                        ],
                        "pointLedger": [
                            {"pointId": "M1_quad", "markCode": "M1", "requirement": "Forms quadratic equation", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "8x^2 - 45x - 18 = 0", "rationale": "消元并整理得三项二次方程。"},
                            {"pointId": "DM1_solve", "markCode": "DM1", "requirement": "Solves quadratic for x", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "x = 6, x_2 = -3/8", "rationale": "解得两个正确根。"},
                            {"pointId": "A1_coord", "markCode": "A1", "requirement": "Correct coordinate (-3/8, -24)", "maxMarks": 1.0, "awardedMarks": 0.0, "status": "not_awarded", "verbatimQuote": "(-8/3, -24)", "rationale": "坐标写成了 (-8/3, -24) 而不是 (-3/8, -24)，A1 未授予。"},
                        ],
                    },
                ],
            }

            pdf_bytes = build_pdf_report(sample_result, student_name="Candidate A", paper_title="FP1", report_language="zh")
            with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
                page2_txt = unicodedata.normalize("NFKC", doc[1].get_text("text"))
                all_txt = unicodedata.normalize("NFKC", "\n".join(p.get_text("text") for p in doc))

            # Q3(A) and Q3(B) must be rendered together on Page 2 (single spread for script P2)
            self.assertIn("Q3(A)", page2_txt)
            self.assertIn("Q3(B)", page2_txt)
            # Per-point rationale MUST be rendered for both awarded and unmet criteria
            self.assertIn("负倒数法正确求得法线斜率", page2_txt)
            self.assertIn("坐标写成了 (-8/3, -24)", page2_txt)
            # Clean suppression of auxiliary OCR leaks, unit boilerplate, routine moderator echo, and bogus lexical-delta flags
            self.assertNotIn("486A0", all_txt)
            self.assertNotIn("國量口國", all_txt)
            self.assertNotIn("本题无单位与有效数字要求", all_txt)
            self.assertNotIn("Large delta vs lexical pre-check", all_txt)
            self.assertNotIn("已确认 Pass 1 的评分记录", page2_txt)
            # Teacher-Facing Examiner Report must retain trailing text past 340 chars
            self.assertIn("理由:最终坐标符号与位置颠倒导致 A1 未授予", all_txt)
        finally:
            shutil.rmtree(session_dir, ignore_errors=True)

    def test_ultra_tall_12_point_card_and_8_subquestions_never_drop_silently(self) -> None:
        import pymupdf as fitz

        session_dir = PAGE_ASSETS_DIR / "test_v310_dense_overflow_session"
        session_dir.mkdir(parents=True, exist_ok=True)
        try:
            (session_dir / "page_1.png").write_bytes(_make_blank_script_png("Dense Single Page"))
            sub_letters = ["A", "B", "C", "D", "E", "F", "G", "H"]
            breakdown = []
            for i, ch in enumerate(sub_letters):
                ledger = [
                    {
                        "pointId": f"P{k}",
                        "markCode": "M1" if k % 2 else "A1",
                        "requirement": f"Criterion {k} for Q3({ch}) requiring f(1) < 0 < f(2) and valid justification step",
                        "maxMarks": 1.0,
                        "awardedMarks": 1.0 if k % 3 != 0 else 0.0,
                        "status": "awarded" if k % 3 != 0 else "not_awarded",
                        "verbatimQuote": f"1.25 < x_{k} < 1.5",
                        "rationale": f"Detailed point explanation {ch}-R{k} verifying inequality f(1) < 0 < f(2).",
                    }
                    for k in range(1, 13 if i == 0 else 5)
                ]
                breakdown.append(
                    {
                        "questionNumber": f"3({ch})",
                        "marks": float(sum(p["awardedMarks"] for p in ledger)),
                        "maxQuestionMarks": float(len(ledger)),
                        "confidence": 0.94,
                        "scannedAnswer": f"({ch.lower()}) \\frac{{\\sqrt{{6}}}}{{2}} and f(1) < 0 < f(2)",
                        "reasoning": f"Comprehensive verification reasoning for Q3({ch}) including x < 0 and \\frac{{\\sqrt{{6}}}}{{2}} check.",
                        "anchorPage": 1,
                        "anchorY": 0.1 + i * 0.1,
                        "answerSegments": [
                            {"page": 1, "x": 0.12, "y": 0.1 + i * 0.09, "w": 0.72, "h": 0.07, "segmentIndex": 1, "statusColor": "green"}
                        ],
                        "pointLedger": ledger,
                    }
                )

            result = {
                "subject": "Further Mathematics",
                "totalAwarded": 25.0,
                "maxMarks": 40.0,
                "overallConfidence": 0.94,
                "scriptPages": [
                    {
                        "pageNumber": 1,
                        "fileName": "Dense.pdf",
                        "isCoverPage": False,
                        "imageUrl": "/api/page-assets/test_v310_dense_overflow_session/page_1.png",
                    }
                ],
                "breakdown": breakdown,
            }
            pdf_bytes = build_pdf_report(result, student_name="Candidate B", paper_title="Dense FP1", report_language="en")
            with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
                spread_texts = [
                    unicodedata.normalize("NFKC", p.get_text("text"))
                    for p in doc
                    if "Final Summary & Confidence" not in p.get_text("text")
                ]
            joined = "\n".join(spread_texts)
            for ch in sub_letters:
                self.assertIn(f"Q3({ch})", joined)
                self.assertIn(f"Comprehensive verification reasoning for Q3({ch})", joined)
            # Even P1..P12 of the 12-point Q3(A) card must all appear without silent spare < 0 clipping
            for k in range(1, 13):
                self.assertIn(f"A-R{k}", joined)
            self.assertIn("Same-Page Questions:", joined)
            self.assertIn("√6/2", joined)
        finally:
            shutil.rmtree(session_dir, ignore_errors=True)

    def test_precision_recognizes_chinese_code_rubric_without_lexical_delta_flag(self) -> None:
        item = RubricItem(
            questionNumber="3(A)",
            maxQuestionMarks=2.0,
            commandWord="General",
            criteria="求出导数 dy/dx 与法线方程",
            questionStem="Find dy/dx and normal gradient",
            markCodes=["B1", "M1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="B1", maxMarks=1.0, markCode="B1", requirement="求导 dy/dx=-9x^-2"),
                AtomicMarkPoint(pointId="M1", maxMarks=1.0, markCode="M1", requirement="法线梯度"),
            ],
        )
        raw_row = {
            "questionNumber": "3(A)",
            "marks": 2.0,
            "maxQuestionMarks": 2.0,
            "confidence": 0.96,
            "reasoning": "求导与法线梯度正确。",
            "pointLedger": [
                {"pointId": "B1", "markCode": "B1", "requirement": "求导", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "dy/dx = -9x^{-2}", "rationale": "正确"},
                {"pointId": "M1", "markCode": "M1", "requirement": "法线", "maxMarks": 1.0, "awardedMarks": 1.0, "status": "awarded", "verbatimQuote": "m_N = t^2", "rationale": "正确"},
            ],
        }
        ev = "a) dy/dx = -9x^{-2}, m_N = t^2"
        verifier_item = BreakdownItem(
            questionNumber="3(A)",
            marks=0.0,
            maxQuestionMarks=2.0,
            reasoning="lexical 0/2",
        )
        out_item, _warnings = finalize_question_breakdown_item(
            raw_row=raw_row,
            context={"rubricItem": item, "studentAnswerEvidence": ev},
            full_student_text=ev,
            precision=PrecisionOptions(),
            verifier_item=verifier_item,
        )
        self.assertFalse(any("Large delta" in r for r in out_item.reviewReasons))

    def test_live_history_pdfs_render_100_percent_of_questions_if_present(self) -> None:
        import pymupdf as fitz

        if not HISTORY_FILE.exists():
            return
        raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        entries = raw if isinstance(raw, list) else raw.get("items") or raw.get("history") or []
        if not entries:
            return
        entry = entries[0]
        res = entry.get("result") if isinstance(entry.get("result"), dict) else entry
        bd = res.get("breakdown") or []
        if not bd:
            return
        pdf_bytes = build_pdf_report(res, student_name="Student", paper_title="FP1")
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            spread_texts = [
                unicodedata.normalize("NFKC", p.get_text("text"))
                for p in doc
                if "终评总结 (" not in p.get_text("text") and "Final Summary & Confidence" not in p.get_text("text")
            ]
        joined = "\n".join(spread_texts)
        for row in bd:
            qn = str(row.get("questionNumber") or "").strip()
            if qn:
                self.assertIn(f"Q{qn}", joined)


if __name__ == "__main__":
    unittest.main()
