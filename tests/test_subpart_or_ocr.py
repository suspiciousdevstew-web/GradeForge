# GradeForge v7.0.0 regression test suite:
# 1. Sub-part (a)(i) / (a)(ii) duplicated parent total-mark conservation & cover-page preamble removal
# 2. Mark-scheme OR / '/' / owtte / block-level OR routes vs conjunctive AND operator semantics
# 3. On-device ROI-strip dual-engine OCR (Apple Vision + RapidOCR PP-OCRv4) & clean scannedAnswer display
# 4. Narrative scratchpad self-talk stripping & Kimi bounded concurrency / effort mapping

from __future__ import annotations

from PIL import Image, ImageDraw

from gradeforge import __version__
from gradeforge.api_config import _MOONSHOT_SEMAPHORE
from gradeforge.mark_budget import (
    compute_criteria_mark_code_budget,
    extract_inline_and_conjuncts,
    extract_inline_or_equivalents,
    is_exam_cover_preamble_rubric_item,
    reconcile_roman_subpart_mark_hierarchy,
    resolve_and_audit_rubric_mark_budget,
    split_top_level_alternative_routes,
)
from gradeforge.narrative import _SCRATCHPAD_MONOLOGUE_RE, clean_report_text, report_score_source_sentence
from gradeforge.ocr_enhance import run_on_device_ensemble_ocr
from gradeforge.precision import (
    clean_scanned_answer_for_display,
    decompose_rubric_item,
    finalize_question_breakdown_item,
)
from gradeforge.rubric import grade_with_rules, parse_rubric
from gradeforge.schemas import ExtractedDocument, MarkingResult, PrecisionOptions, RubricItem


def test_version_bumped_to_470() -> None:
    assert __version__ == "7.0.0"


def test_roman_subpart_duplicate_three_mark_parent_total_fixed() -> None:
    """
    When a mark scheme has merged/duplicated parent (a) total '3' on BOTH 1(a)(i) and 1(a)(ii)
    (previously producing 3 + 3 = 6 marks), v4.7.0 partitions the 3-mark parent budget into 1 + 2 = 3.
    """
    raw_items = [
        RubricItem(
            questionNumber="1(A)(I)",
            maxQuestionMarks=3.0,
            criteria="Define first ionisation energy: energy needed to remove 1 mole of electrons from 1 mole of gaseous atoms",
        ),
        RubricItem(
            questionNumber="1(A)(II)",
            maxQuestionMarks=3.0,
            criteria="M1: nuclear charge increases across period ; M2: same shielding OR electrons added to same shell",
        ),
    ]
    fixed, eff_max, audit = resolve_and_audit_rubric_mark_budget(
        raw_items,
        requested_max_marks=6.0,
    )
    marks_by_q = {it.questionNumber: it.maxQuestionMarks for it in fixed}
    assert marks_by_q["1(A)(I)"] == 1.0
    assert marks_by_q["1(A)(II)"] == 2.0
    assert sum(marks_by_q.values()) == 3.0
    assert eff_max == 3.0
    assert audit["adjustments"]


def test_alpha_parent_header_folded_into_roman_children() -> None:
    """
    When parse_rubric sees a parent header '1(a) [3]' followed by '1(a)(i)' and '1(a)(ii)' without explicit marks,
    v4.7.0 folds the parent 3-mark header and partitions 3 marks across (i) and (ii) instead of 3 + 1 + 1 = 5 or 3 + 3 = 6.
    """
    raw_items = [
        RubricItem(questionNumber="1(A)", maxQuestionMarks=3.0, criteria="Answer parts (i) and (ii)"),
        RubricItem(questionNumber="1(A)(I)", maxQuestionMarks=3.0, criteria="State reagent: NaOH(aq)"),
        RubricItem(
            questionNumber="1(A)(II)",
            maxQuestionMarks=3.0,
            criteria="Observation 1: white precipitate ; Observation 2: insoluble in excess",
        ),
    ]
    reconciled = reconcile_roman_subpart_mark_hierarchy(raw_items)
    assert [it.questionNumber for it in reconciled] == ["1(A)(I)", "1(A)(II)"]
    assert reconciled[0].maxQuestionMarks == 1.0
    assert reconciled[1].maxQuestionMarks == 2.0
    assert sum(it.maxQuestionMarks for it in reconciled) == 3.0


def test_cover_page_preamble_item_stripped_from_rubric() -> None:
    assert is_exam_cover_preamble_rubric_item(
        "Item 1",
        "It shows the basis on which Examiners were instructed to award marks. Generic Marking Principles...",
    )
    ms_text = (
        "Cambridge International AS & A Level\n"
        "Maximum Mark: 60\n"
        "It shows the basis on which Examiners were instructed to award marks.\n"
        "1(a)(i) Define electronegativity: power of an atom to attract electrons in a covalent bond [1]\n"
        "1(a)(ii) M1 nuclear charge increases ; M2 atomic radius decreases [2]\n"
    )
    parsed = parse_rubric(ms_text, 60.0)
    q_nums = [r.questionNumber for r in parsed]
    assert "Item 1" not in q_nums
    assert "1(A)(I)" in q_nums and "1(A)(II)" in q_nums


def test_block_or_routes_take_max_not_sum() -> None:
    """
    A 2-mark question offering two alternative solution routes ('M1: ... A1: ... ; OR ; M1: ... A1: ...')
    must have a 2-mark budget (max of routes), NEVER 4 marks (sum of routes).
    """
    criteria = (
        "M1: Differentiates implicitly to obtain 2y dy/dx = 4x\n"
        "A1: dy/dx = 2x/y\n"
        "OR\n"
        "M1: Rewrites y = (2x^2 + c)^(1/2) and applies chain rule\n"
        "A1: dy/dx = 2x / (2x^2 + c)^(1/2)"
    )
    routes = split_top_level_alternative_routes(criteria)
    assert len(routes) == 2
    budget, _is_seq = compute_criteria_mark_code_budget(criteria)
    assert budget == 2.0

    item = decompose_rubric_item(
        RubricItem(questionNumber="2(A)", maxQuestionMarks=2.0, criteria=criteria)
    )
    assert sum(p.maxMarks for p in item.atomicPoints) == 2.0
    assert len(item.atomicPoints) == 2
    assert (item.scoringMeta or {}).get("alternativeRoutes")


def test_inline_or_equivalents_and_missing_points_cleanup() -> None:
    eqs_or = extract_inline_or_equivalents("tri-iodomethane OR CHI3")
    assert "tri-iodomethane" in eqs_or and "CHI3" in eqs_or

    eqs_slash = extract_inline_or_equivalents("orange / red / yellow precipitate")
    assert "orange precipitate" in eqs_slash
    assert "yellow precipitate" in eqs_slash

    # Numeric fractions must NEVER split as slash synonyms
    assert extract_inline_or_equivalents("435/64") == []

    # Deterministic rule grader awards full marks when student matches ONE branch of 'X OR Y'
    rubric = [
        decompose_rubric_item(
            RubricItem(
                questionNumber="3(A)",
                maxQuestionMarks=1.0,
                criteria="yellow precipitate of tri-iodomethane OR CHI3",
            )
        )
    ]
    res = grade_with_rules(
        student_documents=[ExtractedDocument(role="student_paper", fileName="s.txt", text="3(a) Yellow precipitate of CHI3 formed.")],
        mark_scheme_document=ExtractedDocument(role="mark_scheme", fileName="ms.txt", text="3(a) yellow precipitate of tri-iodomethane OR CHI3 [1]"),
        marker_specs_document=None,
        max_marks=1.0,
        precomputed_rubric=rubric,
    )
    assert res.breakdown[0].marks == 1.0
    assert res.breakdown[0].missingPoints == []


def test_conjunctive_and_gate_revokes_half_answer_and_credits_complete_pair() -> None:
    conj = extract_inline_and_conjuncts("sodium – metallic AND sodium oxide – ionic")
    assert len(conj) == 2

    item = decompose_rubric_item(
        RubricItem(
            questionNumber="1(B)",
            maxQuestionMarks=1.0,
            criteria="sodium – metallic AND sodium oxide – ionic",
        )
    )
    precision = PrecisionOptions(strictness="strict_exam_board", markGranularity=1.0)

    # Half answer ('sodium is metallic' only, omitting 'ionic') must be revoked to 0/1
    half_ctx = {
        "rubricItem": item,
        "studentAnswerEvidence": "sodium has metallic bonding",
        "answerSource": "ocr",
        "hasMultimodalPageImage": False,
        "crossedOutSnippets": [],
        "deterministicSignals": {},
        "retrievedRules": [],
    }
    half_raw = {
        "questionNumber": "1(B)",
        "marks": 1.0,
        "confidence": 0.9,
        "pointLedger": [
            {
                "pointId": item.atomicPoints[0].pointId,
                "markCode": "",
                "status": "awarded",
                "awardedMarks": 1.0,
                "maxMarks": 1.0,
                "verbatimQuote": "sodium has metallic bonding",
                "rationale": "Stated metallic",
            }
        ],
    }
    bd_half, _ = finalize_question_breakdown_item(
        raw_row=half_raw,
        context=half_ctx,
        full_student_text="1(b) sodium has metallic bonding",
        precision=precision,
    )
    assert bd_half.marks == 0.0

    # Complete answer ('sodium is metallic and sodium oxide is ionic') earns 1/1
    full_ctx = {**half_ctx, "studentAnswerEvidence": "sodium is metallic and sodium oxide is ionic"}
    full_raw = {
        **half_raw,
        "pointLedger": [
            {
                **half_raw["pointLedger"][0],
                "verbatimQuote": "sodium is metallic and sodium oxide is ionic",
            }
        ],
    }
    bd_full, _ = finalize_question_breakdown_item(
        raw_row=full_raw,
        context=full_ctx,
        full_student_text="1(b) sodium is metallic and sodium oxide is ionic",
        precision=precision,
    )
    assert bd_full.marks == 1.0


def test_roi_strip_runs_dual_engine_ocr_and_clean_display() -> None:
    """
    Horizontal student handwriting ROI strips (height < 260 px, width >= 400 px) must NOT be misclassified
    as tiny icons — they must trigger on-device OCR cleanly.
    """
    strip = Image.new("RGB", (640, 110), "white")
    draw = ImageDraw.Draw(strip)
    draw.text((24, 36), "3200 - 3600 cm-1 O-H bond", fill="black")
    obs = run_on_device_ensemble_ocr(strip, upscale_small=True)
    assert len(obs) >= 1 and any(str(o.get("text", "")).strip() for o in obs)

    # Clean display strips fused '[On-Device OCR]:' debug tail, orphan 'a) fu)', and trailing CJK mojibake
    messy = "a) fu)\n2 - 3i | 國量口國\n[On-Device OCR]: a) fu) 2 - 31"
    cleaned = clean_scanned_answer_for_display(messy)
    assert "[On-Device OCR]" not in cleaned
    assert "國量口國" not in cleaned
    assert "a) fu)" not in cleaned
    assert "2 - 3i" in cleaned


def test_vlm_student_transcription_backfills_corrupted_ocr_display() -> None:
    item = decompose_rubric_item(
        RubricItem(
            questionNumber="4(C)",
            maxQuestionMarks=2.0,
            criteria="M1: broad absorption at 3200-3600 cm^-1 due to O-H ; M2: 1710-1750 cm^-1 due to C=O",
        )
    )
    ctx = {
        "rubricItem": item,
        "studentAnswerEvidence": "A bread absorption at sh00 1oo an due to the 60 bond",
        "answerSource": "ocr",
        "hasMultimodalPageImage": True,
        "crossedOutSnippets": [],
        "deterministicSignals": {},
        "retrievedRules": [],
    }
    raw_row = {
        "questionNumber": "4(C)",
        "marks": 2.0,
        "confidence": 0.94,
        "studentTranscription": "A broad absorption at 3200-3600 cm^-1 due to the O-H bond, and 1710-1750 cm^-1 due to C=O.",
        "pointLedger": [
            {
                "pointId": "M1",
                "markCode": "M1",
                "status": "awarded",
                "awardedMarks": 1.0,
                "maxMarks": 1.0,
                "verbatimQuote": "3200-3600 cm^-1 O-H",
                "rationale": "Valid O-H peak",
            },
            {
                "pointId": "M2",
                "markCode": "M2",
                "status": "awarded",
                "awardedMarks": 1.0,
                "maxMarks": 1.0,
                "verbatimQuote": "1710-1750 cm^-1 C=O",
                "rationale": "Valid C=O peak",
            },
        ],
    }
    bd, _ = finalize_question_breakdown_item(
        raw_row=raw_row,
        context=ctx,
        full_student_text=ctx["studentAnswerEvidence"],
        precision=PrecisionOptions(markGranularity=1.0),
    )
    assert "3200-3600" in bd.scannedAnswer
    assert "sh00" not in bd.scannedAnswer


def test_narrative_scratchpad_leak_and_provider_attribution() -> None:
    leaked = "include Q1(A) to Q7(D). Many questions. Need ensure no invented evidence and plain text only."
    assert _SCRATCHPAD_MONOLOGUE_RE.search(leaked)
    assert clean_report_text("<think>internal plan</think>\nOverall judgement\nClean summary.") == "Overall judgement\nClean summary."

    dummy = MarkingResult(
        totalAwarded=66.0,
        maxMarks=75.0,
        percentage=88.0,
        gradeBand="A*",
        overallFeedback="Solid work.",
        engine="precision-api",
        breakdown=[],
        rubric=[],
        extractedDocuments=[],
        audit={"markingAuthority": "kimi:kimi-k3", "reasoningEffort": "high"},
    )
    sent = report_score_source_sentence(dummy, "en")
    assert "kimi:kimi-k3" in sent
    assert "ChatGPT" not in sent
    assert _MOONSHOT_SEMAPHORE._initial_value >= 1
