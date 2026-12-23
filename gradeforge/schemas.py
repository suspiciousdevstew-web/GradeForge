# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class ExtractedDocument(BaseModel):
    role: str
    fileName: str
    contentType: str = "application/octet-stream"
    text: str = ""
    warnings: list[str] = Field(default_factory=list)
    pageCount: Optional[int] = None
    charCount: int = 0
    wordCount: int = 0
    referenceGraphics: dict[str, str] = Field(default_factory=dict)


class AtomicMarkPoint(BaseModel):
    pointId: str
    markCode: str = ""
    markType: Literal["M", "A", "B", "LOR"] = "B"
    requirement: str
    examinerNote: str = ""
    maxMarks: float = 1.0
    acceptedEquivalents: list[str] = Field(default_factory=list)
    requiredNumbers: list[str] = Field(default_factory=list)
    requiredUnits: list[str] = Field(default_factory=list)


class SpatialBox(BaseModel):
    page: int = 1
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0


class AnswerSegment(BaseModel):
    segmentIndex: int = 1
    page: int = 1
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    text: str = ""
    statusColor: Literal["green", "yellow", "red"] = "green"
    earnedCodes: list[str] = Field(default_factory=list)


class CreditHighlight(BaseModel):
    pointId: str = ""
    markCode: str = ""
    awardedMarks: float = 0.0
    maxMarks: float = 1.0
    status: str = "awarded"
    quote: str = ""
    requirement: str = ""
    boxes: list[SpatialBox] = Field(default_factory=list)


class UncertainSpan(BaseModel):
    box: SpatialBox
    rawText: str = ""
    estimatedText: str = ""
    candidates: list[str] = Field(default_factory=list)
    reason: str = ""


class ScriptPageView(BaseModel):
    pageNumber: int
    sourcePage: int = 1
    fileName: str = ""
    width: int = 960
    height: int = 1356
    imageUrl: str = ""
    isCoverPage: bool = False
    isBlankContinuation: bool = False
    isScanned: bool = False


class PointDecision(BaseModel):
    pointId: str
    markCode: str = ""
    markType: Literal["M", "A", "B", "LOR"] = "B"
    requirement: str
    status: Literal["awarded", "partial", "not_awarded", "rejected", "ecf_awarded"] = "not_awarded"
    awardedMarks: float = 0.0
    maxMarks: float = 1.0
    verbatimQuote: str = ""
    evidenceChannel: Literal["working", "final_answer", "prose", "diagram", "table_cell", "none"] = "prose"
    quoteVerified: bool = False
    quoteSpan: Optional[list[int]] = None
    highlightBoxes: list[SpatialBox] = Field(default_factory=list)
    dependencyNote: str = ""
    rationale: str = ""


class PrecisionOptions(BaseModel):
    reasoningEffort: Literal["low", "medium", "high", "xhigh", "max", "ultra"] = "medium"
    examBoard: str = "auto"
    strictness: Literal["strict_exam_board", "standard_balanced", "generous_formative"] = "strict_exam_board"
    enableDoublePassModeration: bool = False
    enforceUnitsAndSigFigs: bool = True
    allowErrorCarriedForward: bool = True
    penalizeContradictions: bool = True
    enforceCommandWords: bool = True
    markGranularity: float = 0.5
    numericTolerancePercent: float = 1.0
    multimodalPageGrading: bool = True
    onDeviceOnlyOcr: bool = False
    sendImagesToCloudAi: bool = True
    fallbackToOnDeviceWhenTokensInsufficient: bool = True
    examinerInstructions: str = ""
    hybridEscalationMode: Literal["offline_only", "deepseek_text_escalation"] = "offline_only"
    enableHybridLocalVisuals: bool = True
    enableLocalGraphCv: bool = True
    enableSympyVerification: bool = True
    enableTargetedHighDpiRecrop: bool = True
    microModerationMode: Literal["off", "auto_uncertain", "full"] = "auto_uncertain"


class RubricItem(BaseModel):
    questionNumber: str
    paperCode: str = ""
    maxQuestionMarks: float
    criteria: str
    keywords: list[str] = Field(default_factory=list)
    rejectedTerms: list[str] = Field(default_factory=list)
    markCodes: list[str] = Field(default_factory=list)
    ignoredPoints: list[str] = Field(default_factory=list)
    acceptedVariants: list[str] = Field(default_factory=list)
    requiredUnits: list[str] = Field(default_factory=list)
    requiredNumbers: list[str] = Field(default_factory=list)
    commandWord: str = ""
    questionStem: str = ""
    selectionRule: str = ""
    maxSelectablePoints: Optional[int] = None
    sigFigRequirement: str = ""
    referenceImageBase64: str = ""
    scoringMeta: dict[str, Any] = Field(default_factory=dict)
    atomicPoints: list[AtomicMarkPoint] = Field(default_factory=list)


class BreakdownItem(BaseModel):
    questionNumber: str
    marks: float
    maxQuestionMarks: float
    reasoning: str
    scannedAnswer: str = ""
    confidence: float = 0.0
    evidence: list[str] = Field(default_factory=list)
    missingPoints: list[str] = Field(default_factory=list)
    studentComment: str = ""
    retrievedRules: list[dict[str, Any]] = Field(default_factory=list)
    pointLedger: list[PointDecision] = Field(default_factory=list)
    commandWordCheck: str = ""
    unitAndSigFigCheck: str = ""
    contradictionDetected: bool = False
    contradictionNote: str = ""
    ecfApplied: bool = False
    ecfNote: str = ""
    moderatorNote: str = ""
    reviewFlag: bool = False
    reviewReasons: list[str] = Field(default_factory=list)
    anchorPage: int = 1
    anchorY: float = 0.0

    @field_validator("anchorPage", mode="before")
    @classmethod
    def _coerce_anchor_page(cls, v: Any) -> int:
        return 1 if v is None else int(v)

    @field_validator("anchorY", mode="before")
    @classmethod
    def _coerce_anchor_y(cls, v: Any) -> float:
        return 0.0 if v is None else float(v)
    statusColor: Literal["green", "yellow", "red"] = "red"
    questionRegions: list[SpatialBox] = Field(default_factory=list)
    answerSegments: list[AnswerSegment] = Field(default_factory=list)
    creditHighlights: list[CreditHighlight] = Field(default_factory=list)
    uncertainSpans: list[UncertainSpan] = Field(default_factory=list)
    sympyVerified: bool = False
    sympyNote: str = ""
    graphCvVerified: bool = False
    graphCvNote: str = ""
    verificationBadges: list[str] = Field(default_factory=list)


class MarkingResult(BaseModel):
    totalAwarded: float
    maxMarks: float
    breakdown: list[BreakdownItem]
    overallFeedback: str
    engine: str
    overallConfidence: float = 0.0
    confidenceLevel: Literal["high", "moderate", "low"] = "high"
    definitelyNeedsHumanRevision: bool = False
    humanRevisionWarnings: list[str] = Field(default_factory=list)
    needsReview: bool = True
    warnings: list[str] = Field(default_factory=list)
    extractedDocuments: list[ExtractedDocument] = Field(default_factory=list)
    rubric: list[RubricItem] = Field(default_factory=list)
    retrievedMemory: list[dict[str, Any]] = Field(default_factory=list)
    reportNarrative: str = ""
    studentSummary: str = ""
    scriptPages: list[ScriptPageView] = Field(default_factory=list)
    audit: dict[str, Any] = Field(default_factory=dict)


class BatchStudentItem(BaseModel):
    studentId: str
    studentName: str
    fileNames: list[str] = Field(default_factory=list)
    totalAwarded: float = 0.0
    maxMarks: float = 0.0
    percentage: float = 0.0
    gradeBand: str = ""
    needsReview: bool = True
    status: Literal["completed", "error"] = "completed"
    error: str = ""
    result: Optional[MarkingResult] = None


class BatchQuestionStat(BaseModel):
    questionNumber: str
    maxQuestionMarks: float
    meanMarks: float
    averagePercentage: float
    fullMarksCount: int
    zeroMarksCount: int


class BatchPointStat(BaseModel):
    questionNumber: str
    pointId: str
    markCode: str = ""
    requirement: str = ""
    attempts: int = 0
    missedCount: int = 0
    averagePercentage: float = 0.0


class BatchMarkingSummary(BaseModel):
    studentCount: int = 0
    completedCount: int = 0
    errorCount: int = 0
    maxMarks: float = 0.0
    meanMarks: float = 0.0
    medianMarks: float = 0.0
    minMarks: float = 0.0
    maxAwarded: float = 0.0
    stdDevMarks: float = 0.0
    meanPercentage: float = 0.0
    passRate: float = 0.0
    hardestQuestion: str = ""
    easiestQuestion: str = ""
    questionStats: list[BatchQuestionStat] = Field(default_factory=list)
    pointStats: list[BatchPointStat] = Field(default_factory=list)


class BatchMarkingResult(BaseModel):
    batchId: str
    subject: str = "General"
    paperTitle: str = "Class Assessment"
    engine: str = ""
    summary: BatchMarkingSummary
    students: list[BatchStudentItem] = Field(default_factory=list)
    createdAt: str = ""


class MarkingJob(BaseModel):
    id: str
    status: Literal["processing", "completed", "error"]
    stage: str = ""
    result: Optional[MarkingResult] = None
    error: Optional[str] = None


class Heuristic(BaseModel):
    id: Optional[str] = None
    subject: str
    questionType: str
    paperCode: str = ""
    questionId: str = ""
    rule: str
    reasoning: str = ""
    source: Literal["teacher_marked_paper", "manual", "marker_specification", "teacher_feedback"] = "teacher_marked_paper"
    createdAt: Optional[str] = None


class HistoryEntry(BaseModel):
    id: Optional[str] = None
    subject: str = "General"
    awardedMarks: float
    maxMarks: float
    breakdown: list[BreakdownItem] = Field(default_factory=list)
    overallFeedback: str = ""
    status: Literal["completed", "error"] = "completed"
    engine: str = ""
    expectedScore: Optional[float] = None
    createdAt: Optional[str] = None
