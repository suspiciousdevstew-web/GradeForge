# GradeForge - local paper marking assistant.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import gradeforge
from gradeforge.auto_scheme import SynthesizedSchemeOutput
from gradeforge.batch import compute_batch_summary, run_batch_marking
from gradeforge.extraction import UploadedDocument
from gradeforge.schemas import BatchStudentItem, BreakdownItem, MarkingResult, RubricItem
from gradeforge.server import add_review, delete_review, get_reviews
from gradeforge.storage import history_store, review_store


ROOT = Path(__file__).resolve().parents[1]


def _make_fake_synth(label: str, total: float = 4.0) -> SynthesizedSchemeOutput:
    rubric = [
        RubricItem(
            questionNumber="1",
            maxQuestionMarks=total,
            criteria=f"Correct solution for {label}",
        )
    ]
    ms_doc = UploadedDocument(
        role="mark_scheme",
        file_name=f"{label}_ms.txt",
        content_type="text/plain",
        data=f"Q1 ({int(total)} marks): {label}".encode("utf-8"),
    )
    from gradeforge.schemas import ExtractedDocument

    ext_doc = ExtractedDocument(
        role="mark_scheme",
        fileName=ms_doc.file_name,
        contentType="text/plain",
        text=ms_doc.data.decode("utf-8"),
        charCount=len(ms_doc.data),
        wordCount=4,
        pageCount=1,
    )
    return SynthesizedSchemeOutput(
        mark_scheme_document=ext_doc,
        rubric=rubric,
        resolved_max_marks=total,
        mark_scheme_source="autonomous_ai",
        total_marks_source="declared_paper_total",
        warnings=[],
    )


class TestV611BatchAndReviewUI(unittest.TestCase):
    def test_heterogeneous_autonomous_batch_synthesizes_per_paper_scheme(self) -> None:
        paper_a = UploadedDocument(
            role="student_paper",
            file_name="WFM01_01_2023_May_Jun_Candidate_One.txt",
            content_type="text/plain",
            data=(
                b"Pearson Edexcel WFM01/01 May-Jun 2023\n"
                b"1. Find the roots of the complex quadratic equation using Argand diagrams. [4]\n"
                b"2. Evaluate the matrix determinant and inverse transformation. [4]\n"
            ),
        )
        paper_b = UploadedDocument(
            role="student_paper",
            file_name="WMA13_01_2024_Oct_Candidate_Two.txt",
            content_type="text/plain",
            data=(
                b"Pearson Edexcel WMA13/01 Oct 2024\n"
                b"1. Prove the trigonometric identity involving secant and tangent. [4]\n"
                b"2. Differentiate the composite exponential logarithm function. [4]\n"
            ),
        )
        synth_calls: list[str] = []
        graded_rubrics: list[str] = []

        def fake_synth(**kwargs):
            txt = " ".join(d.text for d in (kwargs.get("student_documents") or []))
            tag = "WFM01" if "Argand" in txt else "WMA13"
            synth_calls.append(tag)
            return _make_fake_synth(tag, total=4.0)

        def fake_grade(**kwargs):
            rubric = kwargs["precomputed_rubric"]
            crit = rubric[0].criteria
            graded_rubrics.append(crit)
            return MarkingResult(
                subject="Mathematics",
                totalAwarded=3.0 if "WFM01" in crit else 4.0,
                maxMarks=4.0,
                overallFeedback="OK",
                studentSummary="OK",
                engine="mock",
                breakdown=[
                    BreakdownItem(
                        questionNumber="1",
                        marks=3.0 if "WFM01" in crit else 4.0,
                        maxQuestionMarks=4.0,
                        reasoning="Scored against own rubric",
                        scannedAnswer="answer",
                    )
                ],
                rubric=rubric,
            )

        with (
            patch("gradeforge.batch.synthesize_autonomous_mark_scheme", side_effect=fake_synth),
            patch("gradeforge.batch.grade_submission", side_effect=fake_grade),
            patch("gradeforge.batch.align_result_to_script"),
            patch("gradeforge.batch.refresh_marking_confidence"),
        ):
            res = run_batch_marking(
                student_uploads=[paper_a, paper_b],
                mark_scheme_uploads=None,
                subject="Mathematics",
                paper_title="Mixed Batch",
                max_marks=75.0,
                max_marks_auto=True,
                model="vsapi:gpt-6.1-terra",
                save_history=False,
            )

        self.assertEqual(len(synth_calls), 2)
        self.assertCountEqual(synth_calls, ["WFM01", "WMA13"])
        self.assertEqual(res.summary.completedCount, 2)
        self.assertTrue(any("WFM01" in c for c in graded_rubrics))
        self.assertTrue(any("WMA13" in c for c in graded_rubrics))

    def test_homogeneous_autonomous_batch_reuses_single_scheme(self) -> None:
        stem = (
            "Pearson Edexcel WMA13/01 May-Jun 2024\n"
            "1. Differentiate the composite exponential logarithm function with chain rule. [4]\n"
            "2. Prove the trigonometric identity involving secant tangent identities cleanly. [4]\n"
        )
        one = UploadedDocument("student_paper", "Candidate_One.txt", "text/plain", (stem + "x = 2").encode("utf-8"))
        two = UploadedDocument("student_paper", "Candidate_Two.txt", "text/plain", (stem + "x = 3").encode("utf-8"))
        synth_calls = 0

        def fake_synth(**kwargs):
            nonlocal synth_calls
            synth_calls += 1
            return _make_fake_synth("SHARED_WMA13", total=4.0)

        def fake_grade(**kwargs):
            return MarkingResult(
                subject="Mathematics",
                totalAwarded=4.0,
                maxMarks=4.0,
                overallFeedback="OK",
                studentSummary="OK",
                engine="mock",
                breakdown=[
                    BreakdownItem(questionNumber="1", marks=4.0, maxQuestionMarks=4.0, reasoning="OK", scannedAnswer="x=2")
                ],
                rubric=kwargs["precomputed_rubric"],
            )

        with (
            patch("gradeforge.batch.synthesize_autonomous_mark_scheme", side_effect=fake_synth),
            patch("gradeforge.batch.grade_submission", side_effect=fake_grade),
            patch("gradeforge.batch.align_result_to_script"),
            patch("gradeforge.batch.refresh_marking_confidence"),
        ):
            res = run_batch_marking(
                student_uploads=[one, two],
                mark_scheme_uploads=None,
                subject="Mathematics",
                max_marks=4.0,
                max_marks_auto=True,
                model="vsapi:gpt-6.1-terra",
                save_history=False,
            )

        self.assertEqual(synth_calls, 1)
        self.assertEqual(res.summary.completedCount, 2)

    def test_heterogeneous_batch_summary_percentages_bounded(self) -> None:
        r1 = MarkingResult(
            subject="Mathematics",
            totalAwarded=3.0,
            maxMarks=4.0,
            overallFeedback="",
            studentSummary="",
            engine="mock",
            breakdown=[BreakdownItem(questionNumber="1", marks=3.0, maxQuestionMarks=4.0, reasoning="", scannedAnswer="")],
        )
        r2 = MarkingResult(
            subject="Mathematics",
            totalAwarded=8.0,
            maxMarks=10.0,
            overallFeedback="",
            studentSummary="",
            engine="mock",
            breakdown=[BreakdownItem(questionNumber="1", marks=8.0, maxQuestionMarks=10.0, reasoning="", scannedAnswer="")],
        )
        summary = compute_batch_summary(
            [
                BatchStudentItem(studentId="s1", studentName="Candidate One", totalAwarded=3.0, maxMarks=4.0, percentage=75.0, status="completed", result=r1),
                BatchStudentItem(studentId="s2", studentName="Candidate Two", totalAwarded=8.0, maxMarks=10.0, percentage=80.0, status="completed", result=r2),
            ],
            max_marks=4.0,
        )
        self.assertEqual(summary.meanPercentage, 77.5)
        self.assertLessEqual(summary.questionStats[0].averagePercentage, 100.0)
        self.assertEqual(summary.questionStats[0].averagePercentage, 77.5)

    def test_v611_ui_invariants_and_review_toggle_api(self) -> None:
        self.assertEqual(gradeforge.__version__, "6.2.1")
        index_html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        jobs_js = (ROOT / "ui" / "js" / "jobs_and_settings.js").read_text(encoding="utf-8")
        wb_js = (ROOT / "ui" / "js" / "workbench_renderer.js").read_text(encoding="utf-8")
        hist_js = (ROOT / "ui" / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")

        self.assertIn('<option value="medium" selected data-i18n="effortMedium">medium</option>', index_html)
        self.assertIn('id="reviewScrollFab"', index_html)
        self.assertIn('id="scrollReviewTopBtn"', index_html)
        self.assertIn('id="scrollReviewBottomBtn"', index_html)
        self.assertIn('id="batchUploadPanel"', index_html)
        self.assertIn('id="batchQuestionPaper"', index_html)
        self.assertIn('id="resetBatchFormBtn"', index_html)

        self.assertIn('microModerationMode: "auto_uncertain"', jobs_js)
        self.assertIn('id="closeBatchResultBtn"', jobs_js)
        self.assertIn('id="newBatchSessionBtn"', jobs_js)
        self.assertIn("state.activeHistoryId = histId", jobs_js)
        self.assertIn("window.resetBatchSession = resetBatchSession", hist_js)

        self.assertIn('id="openReviewQueueBtn"', wb_js)
        self.assertIn('id="backToBatchBtn"', wb_js)
        self.assertIn("buildSaveReviewBtnHtml(qKey, \"\", { compact: true })", wb_js)
        self.assertIn("buildSaveReviewBtnHtml(qKey, \"\", { compact: false })", wb_js)
        self.assertIn("buildSaveReviewBtnHtml(qKey, String(pt.pointId || \"\"), { compact: true })", wb_js)
        self.assertNotIn('(st !== "awarded" && st !== "ecf_awarded")', wb_js)
        self.assertIn("function findOpenReviewItem(", hist_js)
        self.assertIn("function syncSavedReviewButtonsDom(", hist_js)

        entry = history_store.prepend(
            {"studentName": "Candidate One", "paperTitle": "Review Toggle Test", "subject": "Mathematics", "awardedMarks": 3, "maxMarks": 4},
            prefix="history",
        )
        hid = entry["id"]
        created_q = add_review({"historyId": hid, "questionNumber": "2", "pointId": "", "markCode": "3/4", "reason": "Check step"})
        self.assertEqual(created_q["pointId"], "")
        self.assertTrue(any(r["id"] == created_q["id"] for r in get_reviews("open")))
        self.assertTrue(delete_review(created_q["id"])["deleted"])
        self.assertFalse(any(r["id"] == created_q["id"] for r in review_store.read()))


if __name__ == "__main__":
    unittest.main()
