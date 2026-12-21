from __future__ import annotations

import unittest

from gradeforge.batch import compute_batch_summary
from gradeforge.schemas import BatchStudentItem, BreakdownItem, MarkingResult, PointDecision
from gradeforge.server import add_review, get_reviews, update_review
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

