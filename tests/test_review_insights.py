from __future__ import annotations

import unittest

from gradeforge.batch import compute_batch_summary
from gradeforge.config import ROOT_DIR
from gradeforge.schemas import BatchStudentItem, BreakdownItem, MarkingResult, PointDecision
from gradeforge.server import add_review, clear_history, clear_reviews, delete_history_entry, delete_review, get_reviews, update_review
from gradeforge.storage import history_store, review_store


class ReviewAndInsightsTests(unittest.TestCase):
    def setUp(self) -> None:
        history_store.clear()
        review_store.clear()

    def tearDown(self) -> None:
        history_store.clear()
        review_store.clear()

    def _result(self, awarded: float) -> MarkingResult:
        point = PointDecision(
            pointId="P1", markCode="B1", requirement="Uses the correct method",
            status="not_awarded" if awarded == 0 else "awarded", awardedMarks=awarded, maxMarks=1,
        )
        row = BreakdownItem(
            questionNumber="1", marks=awarded, maxQuestionMarks=1,
            reasoning="Method check", pointLedger=[point],
        )
        return MarkingResult(totalAwarded=awarded, maxMarks=1, breakdown=[row], overallFeedback="", engine="test")

    def test_batch_summary_contains_point_miss_rates(self) -> None:
        students = [
            BatchStudentItem(studentId="1", studentName="A", totalAwarded=0, maxMarks=1, percentage=0, result=self._result(0)),
            BatchStudentItem(studentId="2", studentName="B", totalAwarded=1, maxMarks=1, percentage=100, result=self._result(1)),
        ]
        summary = compute_batch_summary(students, max_marks=1)
        self.assertEqual(len(summary.pointStats), 1)
        self.assertEqual(summary.pointStats[0].pointId, "P1")
        self.assertEqual(summary.pointStats[0].missedCount, 1)
        self.assertEqual(summary.pointStats[0].averagePercentage, 50.0)

    def test_review_lifecycle_is_idempotent_and_status_editable(self) -> None:
        saved = history_store.prepend({"subject": "Mathematics", "studentName": "A", "paperTitle": "Quiz", "awardedMarks": 0, "maxMarks": 1}, prefix="history")
        first = add_review({"historyId": saved["id"], "questionNumber": "1", "pointId": "P1", "markCode": "B1", "requirement": "Correct method"})
        second = add_review({"historyId": saved["id"], "questionNumber": "1", "pointId": "P1", "markCode": "B1", "requirement": "Correct method"})
        self.assertEqual(first["id"], second["id"])
        updated = update_review(first["id"], {"status": "reviewed"})
        self.assertEqual(updated["status"], "reviewed")
        self.assertEqual(len(get_reviews()), 1)

    def test_delete_clear_and_history_cascade_for_saved_reviews(self) -> None:
        h1 = history_store.prepend({"subject": "Mathematics", "studentName": "A", "paperTitle": "Paper 1", "awardedMarks": 1, "maxMarks": 2}, prefix="history")
        h2 = history_store.prepend({"subject": "Mathematics", "studentName": "B", "paperTitle": "Paper 2", "awardedMarks": 1, "maxMarks": 2}, prefix="history")

        r_open = add_review({"historyId": h1["id"], "questionNumber": "1", "pointId": "P1", "markCode": "M1"})
        r_rev = add_review({"historyId": h1["id"], "questionNumber": "2", "pointId": "P2", "markCode": "A1"})
        r_dis = add_review({"historyId": h1["id"], "questionNumber": "3", "pointId": "", "markCode": "1/2"})
        r_other = add_review({"historyId": h2["id"], "questionNumber": "1", "pointId": "", "markCode": "1/2"})
        update_review(r_rev["id"], {"status": "reviewed"})
        update_review(r_dis["id"], {"status": "dismissed"})

        # Single delete
        self.assertTrue(delete_review(r_rev["id"])["deleted"])
        self.assertEqual({r["id"] for r in get_reviews()}, {r_open["id"], r_dis["id"], r_other["id"]})

        # Clear closed removes dismissed/reviewed only, keeps open items
        res_closed = clear_reviews(status="closed")
        self.assertTrue(res_closed["cleared"])
        self.assertEqual(res_closed["deleted"], 1)
        self.assertEqual({r["id"] for r in get_reviews()}, {r_open["id"], r_other["id"]})

        # Deleting h1 removes h1's saved review without touching h2's review
        self.assertTrue(delete_history_entry(h1["id"])["deleted"])
        self.assertEqual([r["id"] for r in get_reviews()], [r_other["id"]])

        # Clear all saved reviews
        r_extra = add_review({"historyId": h2["id"], "questionNumber": "2", "pointId": "", "markCode": "0/1"})
        self.assertEqual(len(get_reviews()), 2)
        res_all = clear_reviews()
        self.assertTrue(res_all["cleared"])
        self.assertEqual(res_all["deleted"], 2)
        self.assertEqual(get_reviews(), [])

        # Clearing history also cascades to clear saved reviews
        add_review({"historyId": h2["id"], "questionNumber": "1", "pointId": "", "markCode": r_extra["markCode"]})
        self.assertEqual(len(get_reviews()), 1)
        self.assertTrue(clear_history()["cleared"])
        self.assertEqual(get_reviews(), [])

    def test_review_queue_ui_has_delete_clear_and_hides_dismissed(self) -> None:
        js_src = (ROOT_DIR / "ui" / "js" / "history_metrics_auth.js").read_text(encoding="utf-8")
        self.assertIn("data-delete-review=", js_src)
        self.assertIn('data-clear-reviews="all"', js_src)
        self.assertIn('String(row.status || "open") !== "dismissed"', js_src)
        self.assertIn("async function deleteReviewItem(", js_src)
        self.assertIn("async function clearReviews(", js_src)

