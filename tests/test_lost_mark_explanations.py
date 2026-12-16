from __future__ import annotations

import unittest

from gradeforge.narrative import build_question_student_comment
from gradeforge.precision import finalize_question_breakdown_item, short_loss_reason
from gradeforge.schemas import AtomicMarkPoint, BreakdownItem, PointDecision, PrecisionOptions, RubricItem


def _ctx(item: RubricItem, qn: str, evidence: str) -> dict:
    return {
        "subject": "Mathematics",
        "rubricItem": item,
        "questionNumber": qn,
        "studentAnswerEvidence": evidence,
        "answerSource": "question-heading",
        "hasMultimodalPageImage": True,
        "explicitlyBlankQuestion": False,
        "crossedOutSnippets": [],
        "deterministicSignals": {},
        "retrievedRules": [],
    }


def _entry(pid: str, code: str, awarded: float, quote: str, rationale: str) -> dict:
    return {
        "pointId": pid,
        "markCode": code,
        "status": "awarded" if awarded > 0 else "not_awarded",
        "awardedMarks": awarded,
        "maxMarks": 1.0,
        "verbatimQuote": quote,
        "rationale": rationale,
    }


class LostMarkExplanationTests(unittest.TestCase):
    def test_missing_ledger_points_are_backfilled_with_reasons(self) -> None:
        item = RubricItem(
            questionNumber="5(B)",
            maxQuestionMarks=4.0,
            criteria="M1 ; DM1 ; A1 ; A1",
            questionStem="Solve the equation.",
            markCodes=["M1", "DM1", "A1", "A1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="M1", markCode="M1", markType="M", requirement="Use identity", maxMarks=1.0),
                AtomicMarkPoint(pointId="DM1", markCode="DM1", markType="M", requirement="Solve quadratic in cos", maxMarks=1.0),
                AtomicMarkPoint(pointId="A1", markCode="A1", markType="A", requirement="sin theta = 0 roots", maxMarks=1.0),
                AtomicMarkPoint(pointId="P4", markCode="A1", markType="A", requirement="All four roots", maxMarks=1.0),
            ],
        )
        ev = "6 sin t - 8 sin^3 t = 10 sin t cos t\n4cos^2 t - 5 cos t - 1 = 0"
        res, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "5(B)",
                "marks": 2.0,
                "confidence": 0.9,
                "studentTranscription": ev,
                "reasoning": "2/4.",
                "studentComment": "2/4.",
                "pointLedger": [
                    _entry("P1", "M1", 1.0, "6 sin t - 8 sin^3 t = 10 sin t cos t", "Uses identity"),
                    _entry("P2", "DM1", 1.0, "4cos^2 t - 5 cos t - 1 = 0", "Forms quadratic"),
                ],
            },
            context=_ctx(item, "5(B)", ev),
            full_student_text=ev,
            precision=PrecisionOptions(strictness="strict_exam_board"),
        )
        self.assertEqual(len(res.pointLedger), 4)
        self.assertEqual(res.marks, 2.0)
        lost = [p for p in res.pointLedger if p.awardedMarks <= 0]
        self.assertEqual(len(lost), 2)
        for p in lost:
            self.assertTrue(p.rationale.strip())
        self.assertIn("[A1]", res.reasoning)
        self.assertTrue(res.missingPoints)
        self.assertNotEqual(res.reasoning.strip(), "2/4.")

    def test_revoked_points_explain_the_real_reason(self) -> None:
        item = RubricItem(
            questionNumber="1",
            maxQuestionMarks=3.0,
            criteria="M1 ; DM1 ; A1",
            questionStem="Solve for 0 <= t < 360. Solutions based entirely on calculator technology are not acceptable. You must show all stages of your working.",
            markCodes=["M1", "DM1", "A1"],
            atomicPoints=[
                AtomicMarkPoint(pointId="M1", markCode="M1", markType="M", requirement="3tan^2θ+7secθ-3=0 => 3(sec^2θ-1)+7secθ-3=0", maxMarks=1.0),
                AtomicMarkPoint(pointId="DM1", markCode="DM1", markType="M", requirement="(3secθ-2)(secθ+3)=0=>secθ=...=>cosθ=", maxMarks=1.0),
                AtomicMarkPoint(pointId="A1", markCode="A1", markType="A", requirement="109.5", maxMarks=1.0),
            ],
        )
        ev = "3(sec^2θ - 1) + 7secθ - 3 = 0\nsecθ = 2/3, -3\nθ = 109.5°"
        res, _ = finalize_question_breakdown_item(
            raw_row={
                "questionNumber": "1",
                "marks": 3.0,
                "confidence": 0.9,
                "studentTranscription": ev,
                "pointLedger": [
                    _entry("M1", "M1", 1.0, "3(sec^2θ - 1) + 7secθ - 3 = 0", "Correct identity"),
                    _entry("DM1", "DM1", 1.0, "secθ = 2/3, -3", "Correct sec values obtained"),
                    _entry("A1", "A1", 1.0, "θ = 109.5°", "Correct first angle"),
                ],
            },
            context=_ctx(item, "1", ev),
            full_student_text=ev,
            precision=PrecisionOptions(strictness="strict_exam_board"),
        )
        by = {p.pointId: p for p in res.pointLedger}
        self.assertEqual(by["DM1"].awardedMarks, 0.0)
        self.assertNotIn("Correct sec values", by["DM1"].rationale)
        self.assertRegex(by["DM1"].rationale.lower(), r"calculator|reciprocal|working")
        self.assertRegex(by["A1"].rationale.lower(), r"prerequisite|method")
        self.assertNotIn("…", res.reasoning)

    def test_short_loss_reason_patterns(self) -> None:
        def pt(note: str = "", rat: str = "") -> PointDecision:
            return PointDecision(pointId="A1", markCode="A1", requirement="REQ", dependencyNote=note, rationale=rat)

        self.assertIn("method mark", short_loss_reason(pt("Withheld A-mark because prerequisite method mark (M) for this stage was not earned.")))
        self.assertIn("intermediate", short_loss_reason(pt("Examiner note requires at least one intermediate algebraic line before the given 'Show that' equation.")))
        self.assertIn("match", short_loss_reason(pt(rat="x [Revoked: Coordinate #2 mismatch: -13/2 != 7.]")))
        self.assertEqual(short_loss_reason(pt()), "not seen in the script")
        self.assertEqual(short_loss_reason(pt(), language="zh"), "答卷中未见")
        self.assertNotIn("…", short_loss_reason(pt(rat="Some long descriptive reason that goes on and on about the student missing the final step " * 3)))

    def test_student_comment_says_why_marks_were_lost(self) -> None:
        pt = PointDecision(
            pointId="A1*",
            markCode="A1*",
            requirement="16y+5x=106",
            status="not_awarded",
            awardedMarks=0.0,
            maxMarks=1.0,
            dependencyNote="Examiner note requires at least one intermediate algebraic line before the given 'Show that' equation.",
        )
        row = BreakdownItem(
            questionNumber="9(B)",
            marks=2.0,
            maxQuestionMarks=3.0,
            reasoning="x",
            missingPoints=["[A1*] 16y-96=-5x+10 => 16y+5x=106"],
            pointLedger=[pt],
        )
        txt = build_question_student_comment(row, language="en")
        self.assertIn("Lost", txt)
        self.assertIn("intermediate", txt)
        self.assertLessEqual(len(txt.split()), 16)


if __name__ == "__main__":
    unittest.main()
