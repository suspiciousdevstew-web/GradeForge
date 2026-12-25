/* Authentic v4.0.0-v5.0.0 Light Theme Lock */
(function enforceClassicLightTheme() {
  try {
    ["gf_theme", "gradeforge_theme", "theme", "ui2_theme"].forEach(function (k) {
      window.localStorage.removeItem(k);
    });
    window.localStorage.setItem("gf_theme", "light");
  } catch (_e) {}
  if (document && document.documentElement) {
    document.documentElement.setAttribute("data-theme", "light");
  }
})();
// GradeForge v7.0.0 — Classic Workbench State, Bilingual i18n, Theme & Dropzone Bindings
    const state = {
      result: null,
      currentSession: null,
      previousSession: null,
      viewMode: "current",
      activeTab: "mark",
      batchResult: null,
      batchUploadCollapsed: false,
      selectedQuestion: "ALL",
      selectedDocIndex: 0,
      docViewRendered: true,
      uploadCollapsed: false,
      overlaysVisible: true,
      resultsStackedMode: false,
      expandedQuestions: new Set(),
      summaryExpanded: false,
      tableFlaggedOnly: false,
      spatialObserver: null,
      layoutRafId: 0,
      _lastSpatialSig: "",
      _alignTimer: null,
      pendingInitialWorkbenchAlign: false,
      userScrolledWorkbench: false,
      toastTimer: null,
      activeHistoryId: null,
      historyQuery: "",
      historySubject: "ALL",
      historyBoard: "ALL",
      historySort: "relevance",
      historyReviewOnly: false,
      historyCache: new Map(),
      _lastHistoryDomSig: "",
      hoverHideTimer: null,
      jobStatus: {
        active: false,
        kind: "single",
        stage: "",
        targetPct: 0,
        displayPct: 0,
        ceilingPct: 18,
        title: "",
        modelBadge: "",
        glideTimer: null
      },
      samples: [],
      history: [],
      heuristics: [],
      feedback: [],
      reviews: [],
      status: null,
      models: [],
      apiConfig: null,
      polling: null,
      batchPolling: null,
      language: "en",
      theme: "light",
      prefs: {
        themeMode: "auto",
        accent: "blue",
        uiScale: "default",
        highlightIntensity: "balanced",
        singleRowPills: false,
        showUncertainSquiggles: true,
        showReviewNotes: false,
        autoCollapseSidebar: true,
        reduceMotion: false
      },
      cantonExpanded: false,
      cantonDismissed: false
    };
    const SVG = {
      sun: `<span class="sf-icon sf-sun sf-15" aria-hidden="true"></span>`,
      moon: `<span class="sf-icon sf-moon sf-15" aria-hidden="true"></span>`,
      download: `<span class="sf-icon sf-download sf-14" aria-hidden="true"></span>`,
      chev: `<span class="sf-icon sf-chevron-down sf-13 chev" aria-hidden="true"></span>`,
      xmark: `<span class="sf-icon sf-xmark sf-11" aria-hidden="true"></span>`,
      ptOk: `<span class="sf-icon sf-check-circle sf-14" style="color:var(--green);" aria-hidden="true"></span>`,
      ptPart: `<span class="sf-icon sf-minus-circle sf-14" style="color:var(--amber);" aria-hidden="true"></span>`,
      ptMiss: `<span class="sf-icon sf-xmark-circle sf-14" style="color:var(--red);" aria-hidden="true"></span>`,
      docSheet: `<span class="sf-icon sf-doc-text" aria-hidden="true"></span>`,
      arrowRight: `<span class="sf-icon sf-chevron-right sf-14" aria-hidden="true"></span>`,
      history: `<span class="sf-icon sf-history sf-17" aria-hidden="true"></span>`,
      emptyMark: `<span class="sf-icon sf-doc-search empty-illustration" aria-hidden="true"></span>`,
      emptyBatch: `<span class="sf-icon sf-stack empty-illustration" aria-hidden="true"></span>`,
      emptyHistory: `<span class="sf-icon sf-history empty-illustration" aria-hidden="true"></span>`,
      emptyRules: `<span class="sf-icon sf-book empty-illustration" aria-hidden="true"></span>`,
      emptyFeedback: `<span class="sf-icon sf-bubble-check empty-illustration" aria-hidden="true"></span>`
    };
    const I18N = {
      en: {
        bootInitializing: "Loading", navSectionsAria: "GradeForge Sections", moreSections: "More",
        quickEngineAria: "Quick Marking Engine", toggleAppearanceAria: "Toggle Appearance", switchToLight: "Switch to Light Mode",
        switchToDark: "Switch to Dark Mode", switchLangTitle: "Switch Language (中文 / EN)",
        tabMark: "Workbench", tabBatch: "Batch", tabHistory: "History", tabHeuristics: "Rules", tabFeedback: "Feedback", tabLogs: "System",
        workbenchUploadTitle: "Marking Details", hidePanelUp: "Hide ▴", requiredShort: "Required", optional: "Optional",
        studentPaper: "Student Paper", studentPaperHint: "PDF, images, Word, or text", markScheme: "Mark Scheme", markSchemeHint: "PDF, images, Word, or text",
        readyShort: "Ready", studentName: "Student", paperTitle: "Assessment", paperTitlePlaceholder: "e.g. Edexcel P3", paperDetailsAria: "Paper Details",
        subject: "Subject", subjGeneral: "General", subjMath: "Mathematics", subjFurtherMath: "Further Mathematics", subjSciences: "Sciences", subjChemistry: "Chemistry", subjPhysics: "Physics", subjBiology: "Biology", subjCS: "Computer Science",
        subjLang: "Languages", subjHumanities: "Humanities", subjArts: "Arts", allSubjects: "All Subjects", allBoards: "All Boards", sortRelevance: "Best Match", sortNewest: "Newest", sortOldest: "Oldest", sortHighScore: "Highest Score", sortLowScore: "Lowest Score", needsReviewChip: "Needs Review", resetFiltersBtn: "Reset", uploadedLabel: "Uploaded", showingResultsCount: "Showing {n} of {total} papers",
        examFormatLabel: "Exam Format", fmtAuto: "Auto Detect", fmtAutoShort: "Auto", fmtEdexcel: "Edexcel / AQA / OCR",
        fmtEdexcelLong: "Pearson Edexcel / AQA / OCR", fmtCaie: "Cambridge CAIE", fmtIb: "IB Diploma", fmtAp: "AP / College Board",
        fmtCoursework: "General / Coursework", fmtCourseworkLong: "General Homework / Coursework", autoPlaceholder: "Auto", maxMarks: "Total Marks",
        strictnessLabel: "Strictness", strictBoard: "Strict Exam Board", strictBalanced: "Standard Balanced", strictFormative: "Generous Formative",
        engineLabel: "Engine", customModelOpt: "Custom model ID…", customModelPlaceholder: "provider:model-id",
        manualContext: "Additional Marking Instructions", manualNotesPlaceholder: "Optional examiner notes…",
        sampleScriptAria: "Sample script", runSampleShort: "Sample", downloadSampleZipTitle: "Download sample ZIP", startMarking: "Start Marking",
        paperOptionsSummary: "Paper Details & Options", advancedCalibrationSummary: "Reference Files & Calibration",
        blankQuestionPaper: "Blank Question Paper", markerGuidelines: "Marker Guidelines", markerGuidelinesHint: "Optional · Edexcel / AP / CAIE guidance PDF",
        teacherRefScript: "Teacher Reference Script", optDoublePass: "Pass 2 Senior Moderator", optEcf: "Error Carried Forward (ECF)",
        optUnits: "Units & Significant Figures", engineOcrRulesSummary: "Engine & OCR Rules",
        reasoningEffortLabel: "Reasoning Effort", effortXhigh: "xhigh (Chief)", effortXhighShort: "xhigh", effortHigh: "high",
        effortMedium: "medium", effortLow: "low (Fast)", effortLowShort: "low", granularityLabel: "Granularity",
        granHalf: "0.5 mark", granOne: "1.0 mark", reportLangLabel: "Report Language", targetScoreLabel: "Target Score",
        optMultimodal: "Multimodal Page & Zone Vision", optContradictions: "Penalize Contradictions",
        optCommandWords: "Enforce Command Words", optOnDeviceOcr: "On-Device Text-Only OCR", preparingPaper: "Preparing paper…",
        batchPanelTitle: "Class Batch Marking", batchScriptsTitle: "Student Scripts / ZIP", batchScriptsHint: "PDF, images, Word/text, or class ZIP",
        batchSchemeHint: "PDF, images, Word, or text", runBatchBtn: "Run Batch Marking", batchOptionsSummary: "Batch Options & Guidelines",
        assessmentTitle: "Assessment Title", assessmentPlaceholder: "Class Assessment", workFormatLabel: "Work Format",
        markingEngineLabel: "Marking Engine", runningBatchStage: "Running batch…", historySearchPlaceholder: "Search name, code, board, date…",
        refreshBtn: "Refresh", clearAllBtn: "Clear All", apiPanelTitle: "AI Provider & API Configuration", checkingBadge: "Checking…",
        providerLabel: "Provider", provDeepseek: "Official DeepSeek API (Default · V4.1 Flash)",
        provKimi: "Moonshot Kimi (K3 / K3.1 Pro Multimodal)", provGemini: "Google Gemini (3.8 Flash / 4 Hydrogen)",
        provCodex: "ChatGPT via CC Switch (Responses API)", provOpenai: "OpenAI Official", provAnthropic: "Anthropic Claude",
        provLocalVlm: "v4.0 Local-First Hybrid Engine (Offline VLM)", modalProvDeepseek: "Official DeepSeek API",
        modalProvKimi: "Moonshot Kimi", modalProvGemini: "Google Gemini", modalProvCodex: "ChatGPT via CC Switch",
        modalProvLocalVlm: "Offline Apple Silicon VLM", apiKeyLabel: "API Key", modelLabel: "Model",
        connAdvancedSummary: "Connection, Vision & Advanced Protocol", endpointLabel: "Endpoint",
        enableVisionOcrLabel: "Enable Multimodal Vision OCR & Local Hybrid Layer", wireFormatLabel: "Wire Format",
        defaultReasoningLabel: "Default Reasoning", temperatureLabel: "Temperature", timeoutLabel: "Timeout (s)", syncCcSwitchBtn: "Sync CC Switch",
        offlineModelsSummary: "Offline On-Device Models (Apple Silicon)",
        localEngineTitle: "v4.0 Local-First Hybrid Engine (Apple Silicon VLM + OpenCV + SymPy)",
        localEngineSubtitle: "100% offline Apple Silicon GGUF models for local grading or automatic quota fallback.",
        refreshLocalCacheBtn: "Refresh Local Cache", unloadMemoryBtn: "Unload Memory",
        storedRulesTitle: "Stored Marking Rules", clearRulesBtn: "Clear Rules", addExtractRulesSummary: "Add or Extract Marking Rules",
        learnRulesTitle: "Learn Rules from Teacher-Marked Script", teacherMarkedPaper: "Teacher-Marked Paper",
        learnRulesHint: "Upload an exemplar marked paper to extract reusable marking rules.", paperCodeOptional: "Paper Code (Optional)",
        paperCodePlaceholder: "e.g. WFM02/01", extractRulesBtn: "Extract Marking Rules", addCustomRuleTitle: "Add Custom Marking Rule",
        questionTypeLabel: "Question Type / ID", questionTypePlaceholder: "e.g. Calculus / Q4", ruleContentLabel: "Rule",
        ruleContentPlaceholder: "Describe the marking rule to remember across papers…", saveRuleBtn: "Save Rule",
        feedbackPanelTitle: "Examiner Calibration Feedback", clearFeedbackBtn: "Clear Feedback",
        diagnosticsTitle: "System Diagnostics & Updates", checkUpdatesBtn: "Check Updates", refreshStatusBtn: "Refresh Status",
        engineLogsTitle: "Engine Logs", refreshLogsBtn: "Refresh Logs", rawJsonSummary: "Advanced Configuration JSON",
        rawJsonTitle: "Raw API Configuration JSON", reloadJsonBtn: "Reload JSON", applyJsonBtn: "Apply Raw JSON",
        closeAria: "Close", keyStored: "Key saved", enterKeyHint: "Enter a key or choose Set Up Later.",
        authModalTitleTxt: "Workspace Access Token", accessTokenLabel: "Access Token", unlockBtn: "Unlock", unlockedWorkspace: "Unlocked workspace.",
        readyTitle: "Ready to evaluate",
        readySub: "Add a student paper to begin. A mark scheme is optional.",
        recentMarkings: "Recent markings", viewAllHistory: "View all →", runSampleEmpty: "Run Sample →",
        batchReadyTitle: "Batch workspace", batchReadySub: "Drop student scripts or a class ZIP archive above to mark an entire class.",
        exportCsv: "CSV", exportAllZip: "All Reports ZIP", classSummary: "Class Summary", studentsCount: "Students",
        classMean: "Mean", classMedian: "Median", passRate: "Pass Rate", hardestQ: "Hardest / Easiest", itemAnalysis: "Item Performance",
        classInsights: "Class insights", classInsightsSub: "Question and marking-point patterns from completed scripts.",
        noClassInsights: "Not enough completed scripts for class insights.", missedBy: "missed by", attempts: "attempts",
        saveForReview: "Save for review", savedForReview: "Saved for review", saveReviewShort: "Review", savedReviewShort: "Saved",
        removedFromReview: "Removed from saved review", reviewNeedsSavedHistory: "Save this session to History first to bookmark items for review.",
        openSavedReviewsBtn: "Saved Review", scrollToTop: "Scroll to Top", scrollToBottom: "Scroll to Bottom",
        newBatchBtn: "New Batch", resetBatchBtn: "Reset", closeBatchAria: "Close batch results",
        showBatchUpload: "Show Upload", hideBatchUpload: "Hide Upload", backToBatchBtn: "← Batch Results", returnToBatchBtn: "View Batch",
        reviewQueue: "Saved review", reviewQueueSub: "Return to questions you want to revisit.",
        reviewOpen: "To review", reviewReviewed: "Reviewed", reviewDismissed: "Dismissed", markReviewed: "Mark reviewed", reopenReview: "Reopen", dismissReview: "Dismiss", clearReviewsBtn: "Clear All", reviewsCleared: "Saved reviews cleared.", deleteReviewAria: "Delete saved review",
        noSavedReviews: "Nothing saved for review yet.", openSavedPaper: "Open paper →", reviewPoint: "Marking point", reviewQuestion: "Question",
        openReport: "Inspect", inspectPaperBtn: "Inspect Paper →", scriptsCountUnit: "scripts", studentCol: "Student", gradeCol: "Grade",
        actionCol: "Action", history: "Marking History", viewMarking: "Open", clear: "Reset",
        officialFormatReminder: "Compatible with all exam boards, homework, essays, labs, and custom rubrics. Uploading official exam-board paper and mark-scheme format is recommended whenever available for peak precision.",
        saveApiConfig: "Save Settings", testApiConnection: "Test Connection", clearApiKey: "Clear Key", show: "Show", hide: "Hide", cancel: "Cancel",
        apiKeySaved: "API settings saved.", apiKeyCleared: "API key cleared.", apiTesting: "Testing connection…", apiTestOk: "Connected",
        apiConfiguredHint: "Engine ready · Hybrid Local Vision + Multimodal Cloud AI", apiMissingHint: "Add a key in Settings › API Keys & Models to use this provider.",
        textOnlyVisionWarning: "Note: DeepSeek V4 Pro / Reasoner uses Hybrid Vision OCR + auxiliary VLM transcription for handwritten scans. Select DeepSeek V4.1 Flash or Kimi K3 for direct native multimodal image grading.",
        selectEngineToast: "Please select a marking engine.", removeFileAria: "Remove file", loading: "Loading…", backendOffline: "Offline",
        requiredFiles: "Please attach a Student Paper to begin marking.", teacherFilesRequired: "Attach a teacher-marked file.",
        uploading: "Uploading documents…", processing: "Marking paper…", completeStage: "Complete", resumingStage: "Resuming…",
        markingFailed: "Marking failed.", markingCompleteBgToast: "Marking complete — click Return to Paper to view results.",
        rulesSaved: "rule(s) saved.", ruleSaved: "Rule saved.", exportWord: "DOCX", exportPdf: "PDF", exportTranscriptPdf: "Transcript PDF", exportHtml: "HTML",
        reviewRequired: "Review Notes", validated: "High Confidence", confSuffix: "% conf",
        notesChipSuffix: "notes", noteChipSingle: "1 note", prefShowReviewNotes: "Show Review Notes",
        overrideScore: "Override question score", question: "Question", marks: "Marks", scoreLabel: "Score", adjustScore: "Adjust Score",
        error: "Error", noHistory: "No marked papers yet.", noMatchingPapers: "No matching papers found.",
        noStoredRules: "No custom marking rules stored yet.", noFeedback: "No calibration feedback recorded yet.", delete: "Delete",
        reportExportFailed: "Report export failed.", allQuestions: "All Questions", highlightedOnScript: "Highlighted on script",
        sympyVerifiedBadge: "[SymPy Verified]", opencvVerifiedBadge: "[OpenCV Graph CV]", ecfCreditedBadge: "ECF Credited",
        reviewFlaggedBadge: "Review Flagged", missingForFullMarks: "Missing for full marks:", missingPrefix: "Missing:",
        clickToExpandFeedback: "Click to expand feedback", collapse: "Collapse", expand: "Expand",
        collapseAll: "Collapse All", expandAll: "Expand All", scriptShort: "Script", coverPage: "Cover",
        legendGreen: "Mostly Correct", legendYellow: "Partially Correct", legendRed: "Needs Attention",
        legendCredited: "Credited Line", legendUnsure: "Unsure Reading", unsureFallbackTip: "Unsure handwritten reading",
        spatialAlignmentMode: "Spatial Alignment", stackedCardsMode: "Stacked Cards",
        hideHighlights: "Hide Highlights", showHighlights: "Show Highlights", markingLedgerTitle: "Question-by-Question Marking Ledger",
        flaggedOnlyFilter: "Flagged / Low-Confidence Only", tableColScanned: "Original scanned answers:",
        tableColExplanation: "The marking explanations:", noWrittenAnswer: "[No written answer detected]",
        noFlaggedQuestions: "No flagged questions in this filter.", historySessionBadge: "History Session", aiMarkSchemeBadge: "AI Mark Scheme",
        backToActiveSession: "← Active Session", closeHistorySession: "Close History ×", lessUp: "Less ▴", moreDown: "More ▾",
        showUploadPane: "Upload / New Paper", hideUploadPane: "Hide Upload Form", closeShort: "Close ×",
        pageImageUnavailable: "Page image unavailable", activeSessionPrefix: "Active Session:", keptOpenBackground: "Kept open in background",
        returnToPaperBtn: "Return to Paper →", dismissTitle: "Dismiss", markingInProgressPrefix: "Marking in progress:",
        showLiveMarkingBtn: "Show Live Marking →", savedPapersKpi: "Saved Papers", averageScoreKpi: "Average Score",
        recentlyMarked: "Recently marked", markedPaperFallback: "Marked Paper", ruleBadge: "Rule", feedbackBadge: "Feedback",
        diagVersion: "Version", diagActiveEngine: "Active Engine", diagSavedHistory: "Saved History", diagStoredRules: "Stored Rules",
        diagOcrEngines: "Bundled OCR", diagMathPdf: "SymPy + PyMuPDF", diagTlsDb: "TLS + SQLite WAL", diagReady: "Ready Offline", diagHealthy: "Healthy", diagCheck: "Check",
        notReqOfflineVlm: "Not required for Offline VLM", onDeviceReady: "On-Device Ready", downloadNeeded: "Download Needed",
        apiKeyReqBadge: "API Key Required", localActive: "Active", localReady: "Ready", localNotInstalled: "Not Installed",
        localDownloadingPct: "Downloading", useEngineBtn: "Use Engine", downloadShort: "Download",
        localCacheRefreshed: "Refreshed local model cache.", localMemoryReleased: "Released local model memory.", modelsDirPrefix: "Models directory:",
        settingsTitle: "Settings…", settingsShortAria: "Settings", settingsModalTitle: "Settings",
        prefSecAppearance: "Appearance & Accent", prefAppearanceLabel: "Appearance",
        themeAuto: "Auto", themeLight: "Light", themeDark: "Dark", prefAccentLabel: "Accent Color",
        accentBlue: "Blue", accentPurple: "Purple", accentPink: "Pink", accentRed: "Red",
        accentOrange: "Orange", accentAmber: "Amber", accentGreen: "Green", accentGraphite: "Graphite",
        prefScaleLabel: "Text Size", scaleCompact: "Compact", scaleDefault: "Default", scaleLarge: "Large",
        prefSecWorkbench: "Workbench & Marking Display", prefHighlightLabel: "Vibrance",
        hlSubtle: "Subtle", hlBalanced: "Balanced", hlVivid: "Vivid",
        prefSingleRowPills: "Single-Row Question Bar", prefShowSquiggles: "Unsure Reading Underlines",
        prefAutoCollapse: "Auto-Hide Sidebar After Marking", prefReduceMotion: "Reduce Motion",
        prefSecGeneral: "Language & Engine", prefLanguageLabel: "Language",
        prefApiEngineRow: "API Keys & Models…", prefResetBtn: "Reset Appearance",
        doneBtn: "Done", prefsResetToast: "Restored default settings.",
        prefWelcomeGuideRow: "API Setup Guide…", provCustom: "Custom OpenAI-compatible provider",
        obStep1Title: "Welcome to GradeForge", obStep1Sub: "Choose where your papers are marked.",
        obFeat1Title: "On-Device Hybrid Vision", obFeat1Desc: "Handwriting, maths, graphs, and chemical structures are scanned locally on your Mac.",
        obFeat2Title: "Your Own AI Key or 100% Offline", obFeat2Desc: "Cloud providers receive paper content for marking. Choose an offline model to keep it on this Mac.",
        obFeat3Title: "Spatial Paper & Line Review", obFeat3Desc: "Every mark links to the student's exact line with one-click PDF & Word export.",
        obContinueBtn: "Continue", obBackBtn: "Back",
        obStep2Title: "Connect Your AI Engine", obStep2Sub: "Enter your own key or choose an offline model. For a custom endpoint or CC Switch, choose Set Up Later and open Settings › API Keys & Models.",
        obSkipSetupBtn: "Set Up Later", obSaveContinueBtn: "Save & Continue", obEngineReadyBadge: "Already configured",
        obHintDeepseek: "Create a key at platform.deepseek.com → API Keys, then paste it above.",
        obHintGemini: "Free-tier keys available at aistudio.google.com → Get API key.",
        obHintKimi: "Create a key at platform.moonshot.cn → API Key Management.",
        obHintOpenai: "Create a key at platform.openai.com → API Keys.",
        obHintAnthropic: "Create a key at console.anthropic.com → API Keys.",
        obHintLocal: "Runs 100% offline on Apple Silicon — no API key needed. Download models in Settings › API Keys & Models.",
        obStep3Title: "Mark Your First Paper", obStep3Sub: "Everything happens in one clean two-column workbench.",
        obHow1Title: "1. Drop Student Paper & Mark Scheme", obHow1Desc: "Drop a student paper on the left. Add a mark scheme if you have one.",
        obHow2Title: "2. Click Start Marking", obHow2Desc: "GradeForge aligns answers across pages and grades atomic M1 / A1 / B1 points.",
        obHow3Title: "3. Inspect Highlights & Export", obHow3Desc: "Click any question card to jump to the script, adjust scores, and export PDF/DOCX.",
        obTrySampleBtn: "Open Sample", obGetStartedBtn: "Get Started"
      },
      zh: {
        bootInitializing: "加载中", navSectionsAria: "功能导航", moreSections: "更多",
        quickEngineAria: "快捷切换阅卷引擎", toggleAppearanceAria: "切换深浅外观", switchToLight: "切换至浅色模式",
        switchToDark: "切换至深色模式", switchLangTitle: "切换语言 (中文 / EN)",
        tabMark: "阅卷工作台", tabBatch: "批量批改", tabHistory: "历史记录", tabHeuristics: "规则记忆", tabFeedback: "校准反馈", tabLogs: "系统诊断",
        workbenchUploadTitle: "阅卷信息与输入", hidePanelUp: "收起 ▴", requiredShort: "必填", optional: "可选",
        studentPaper: "学生答卷", studentPaperHint: "支持 PDF、图片、Word 或文本", markScheme: "评分标准 (Mark Scheme)", markSchemeHint: "支持 PDF、图片、Word 或文本",
        readyShort: "已就绪", studentName: "学生姓名", paperTitle: "试卷名称", paperTitlePlaceholder: "例如：Edexcel P3", paperDetailsAria: "试卷信息",
        subject: "学科", subjGeneral: "通用", subjMath: "数学", subjFurtherMath: "进阶数学", subjSciences: "理科综合", subjChemistry: "化学", subjPhysics: "物理", subjBiology: "生物", subjCS: "计算机科学",
        subjLang: "语言文学", subjHumanities: "人文社科", subjArts: "艺术设计", allSubjects: "全部学科", allBoards: "全部考局", sortRelevance: "最相关", sortNewest: "最新上传", sortOldest: "最早上传", sortHighScore: "分数从高到低", sortLowScore: "分数从低到高", needsReviewChip: "需复核", resetFiltersBtn: "重置", uploadedLabel: "上传于", showingResultsCount: "共 {total} 份，显示 {n} 份",
        examFormatLabel: "试卷格式", fmtAuto: "自动识别", fmtAutoShort: "自动", fmtEdexcel: "Edexcel / AQA / OCR",
        fmtEdexcelLong: "Pearson Edexcel / AQA / OCR", fmtCaie: "剑桥 CAIE", fmtIb: "IB 国际文凭", fmtAp: "AP / College Board",
        fmtCoursework: "常规作业 / 课程报告", fmtCourseworkLong: "常规作业 / 课程报告", autoPlaceholder: "自动", maxMarks: "卷面总分",
        strictnessLabel: "严格度", strictBoard: "考局严格标准", strictBalanced: "均衡标准", strictFormative: "宽松过程评价",
        engineLabel: "阅卷引擎", customModelOpt: "自定义模型 ID…", customModelPlaceholder: "服务商:模型ID",
        manualContext: "补充阅卷说明", manualNotesPlaceholder: "可选阅卷备注或给分偏好…",
        sampleScriptAria: "示例试卷", runSampleShort: "示例", downloadSampleZipTitle: "下载示例压缩包 ZIP", startMarking: "开始批改",
        paperOptionsSummary: "试卷信息与选项", advancedCalibrationSummary: "参考文件与评分校准",
        blankQuestionPaper: "空白原卷", markerGuidelines: "阅卷细则", markerGuidelinesHint: "可选 · 可上传 Edexcel / AP / CAIE 官方阅卷指南 PDF",
        teacherRefScript: "教师标准样卷", optDoublePass: "二审高级复核 (Pass 2)", optEcf: "允许连带给分 (ECF)",
        optUnits: "单位与有效数字检查", engineOcrRulesSummary: "引擎与 OCR 规则",
        reasoningEffortLabel: "推理深度", effortXhigh: "极高 (首席阅卷)", effortXhighShort: "极高", effortHigh: "高",
        effortMedium: "中", effortLow: "低 (快速)", effortLowShort: "低", granularityLabel: "最小分值粒度",
        granHalf: "0.5 分", granOne: "1.0 分", reportLangLabel: "报告输出语言", targetScoreLabel: "参考目标总分",
        optMultimodal: "多模态页面与分区域视觉理解", optContradictions: "矛盾作答扣分机制",
        optCommandWords: "严格校验指令词 (Command Words)", optOnDeviceOcr: "仅使用本地纯文本 OCR", preparingPaper: "正在准备试卷…",
        batchPanelTitle: "班级批量批改", batchScriptsTitle: "学生答卷 / ZIP", batchScriptsHint: "PDF、图片、Word/文本或班级 ZIP",
        batchSchemeHint: "支持 PDF、图片、Word 或文本", runBatchBtn: "开始批量批改", batchOptionsSummary: "批量选项与阅卷细则",
        assessmentTitle: "测试 / 作业名称", assessmentPlaceholder: "班级测验", workFormatLabel: "作答格式",
        markingEngineLabel: "阅卷引擎", runningBatchStage: "正在批量批改…", historySearchPlaceholder: "搜索姓名、代码、考局或日期…",
        refreshBtn: "刷新", clearAllBtn: "清空全部", apiPanelTitle: "AI 服务商与 API 配置", checkingBadge: "检测中…",
        providerLabel: "服务商", provDeepseek: "DeepSeek 官方接口 (默认 · V4.1 Flash)",
        provKimi: "月之暗面 Kimi (K3 / K3.1 Pro 多模态)", provGemini: "Google Gemini (3.8 Flash / 4 Hydrogen)",
        provCodex: "ChatGPT（CC Switch · Responses API）", provOpenai: "OpenAI 官方接口", provAnthropic: "Anthropic Claude",
        provLocalVlm: "v4.0 本地混合视觉引擎 (离线 VLM)", modalProvDeepseek: "DeepSeek 官方接口",
        modalProvKimi: "月之暗面 Kimi", modalProvGemini: "Google Gemini", modalProvCodex: "ChatGPT（CC Switch）",
        modalProvLocalVlm: "Apple Silicon 离线视觉模型", apiKeyLabel: "API 密钥", modelLabel: "模型名称",
        connAdvancedSummary: "接口地址、视觉开关与高级协议", endpointLabel: "接口地址",
        enableVisionOcrLabel: "启用多模态视觉 OCR 与本地混合分层", wireFormatLabel: "协议格式",
        defaultReasoningLabel: "默认推理深度", temperatureLabel: "采样温度", timeoutLabel: "超时时间 (秒)", syncCcSwitchBtn: "同步 CC Switch",
        offlineModelsSummary: "本地离线模型管理 (Apple Silicon)",
        localEngineTitle: "v4.0 本地优先混合引擎 (Apple Silicon VLM + OpenCV + SymPy)",
        localEngineSubtitle: "100% 本地离线 GGUF 视觉模型，支持完全断网阅卷或云端额度兜底。",
        refreshLocalCacheBtn: "刷新本地缓存", unloadMemoryBtn: "释放显存/内存",
        storedRulesTitle: "已保存的阅卷规则", clearRulesBtn: "清空规则", addExtractRulesSummary: "添加或从样卷提取阅卷规则",
        learnRulesTitle: "从教师已批改样卷学习规则", teacherMarkedPaper: "教师已批改样卷",
        learnRulesHint: "上传教师手工批改样卷，自动提炼可复用的阅卷偏好与细节规则。", paperCodeOptional: "试卷编号 (可选)",
        paperCodePlaceholder: "例如：WFM02/01", extractRulesBtn: "提取阅卷规则", addCustomRuleTitle: "手动添加自定义规则",
        questionTypeLabel: "题型 / 题号", questionTypePlaceholder: "例如：微积分 / Q4", ruleContentLabel: "规则内容",
        ruleContentPlaceholder: "描述希望系统在后续阅卷中记住的给分原则…", saveRuleBtn: "保存规则",
        feedbackPanelTitle: "阅卷校准反馈记录", clearFeedbackBtn: "清空反馈",
        diagnosticsTitle: "系统诊断与版本更新", checkUpdatesBtn: "检查更新", refreshStatusBtn: "刷新状态",
        engineLogsTitle: "引擎运行日志", refreshLogsBtn: "刷新日志", rawJsonSummary: "高级 JSON 配置",
        rawJsonTitle: "原始 API 配置 JSON", reloadJsonBtn: "重新加载 JSON", applyJsonBtn: "应用原始 JSON",
        closeAria: "关闭", keyStored: "密钥已保存", enterKeyHint: "请输入密钥或选择「稍后设置」。",
        authModalTitleTxt: "工作区访问令牌", accessTokenLabel: "访问令牌", unlockBtn: "解锁", unlockedWorkspace: "工作区已解锁。",
        readyTitle: "准备评估",
        readySub: "上传学生答卷即可开始。评分标准为可选。",
        recentMarkings: "近期批改记录", viewAllHistory: "查看全部 →", runSampleEmpty: "运行示例 →",
        batchReadyTitle: "班级批量批改", batchReadySub: "在上方拖入多份学生答卷或班级 ZIP 压缩包即可一键批量批改。",
        exportCsv: "导出 CSV", exportAllZip: "全部报告 ZIP", classSummary: "班级统计概览", studentsCount: "学生人数",
        classMean: "平均分", classMedian: "中位数", passRate: "及格率", hardestQ: "最难题 / 最易题", itemAnalysis: "逐题得分分析",
        classInsights: "班级分析", classInsightsSub: "基于已完成答卷的逐题与采分点表现。", noClassInsights: "已完成答卷不足，暂时无法生成班级分析。", missedBy: "人失分", attempts: "份答卷",
        saveForReview: "保存待复习", savedForReview: "已保存待复习", saveReviewShort: "待复核", savedReviewShort: "已收藏",
        removedFromReview: "已从待复核移除", reviewNeedsSavedHistory: "请先将本次批改保存至历史记录后再添加待复核。",
        openSavedReviewsBtn: "待复核队列", scrollToTop: "回到顶部", scrollToBottom: "直达底部",
        newBatchBtn: "新建批量", resetBatchBtn: "重置", closeBatchAria: "关闭批量结果",
        showBatchUpload: "展开上传", hideBatchUpload: "收起上传", backToBatchBtn: "← 返回批量", returnToBatchBtn: "查看批量",
        reviewQueue: "待复习", reviewQueueSub: "返回需要再次查看的题目。", reviewOpen: "待复习", reviewReviewed: "已复习", reviewDismissed: "已忽略", markReviewed: "标记为已复习", reopenReview: "重新打开", dismissReview: "忽略", clearReviewsBtn: "清空全部", reviewsCleared: "已清空待复习列表。", deleteReviewAria: "删除此待复习项",
        noSavedReviews: "还没有保存待复习内容。", openSavedPaper: "打开试卷 →", reviewPoint: "采分点", reviewQuestion: "题目",
        openReport: "查看详情", inspectPaperBtn: "查看答卷 →", scriptsCountUnit: "份答卷", studentCol: "学生", gradeCol: "等级",
        actionCol: "操作", history: "历史批改记录", viewMarking: "打开", clear: "重置",
        officialFormatReminder: "兼容所有考试局标准卷、日常作业、论文与实验报告；若有官方标准试卷与评分标准格式，推荐优先上传以获得最高采分点精度。",
        saveApiConfig: "保存设置", testApiConnection: "测试连接", clearApiKey: "清除密钥", show: "显示", hide: "隐藏", cancel: "取消",
        apiKeySaved: "API 设置已保存。", apiKeyCleared: "API 密钥已清除。", apiTesting: "正在测试连接…", apiTestOk: "连接正常",
        apiConfiguredHint: "引擎就绪 · 本地混合视觉 + 多模态云端阅卷", apiMissingHint: "请在「设置 › API 密钥与模型」中添加该服务商的密钥。",
        textOnlyVisionWarning: "提示：DeepSeek V4 Pro / Reasoner 使用本地视觉 OCR + 辅助模型转录手写扫描件；若需原生端到端多模态识图阅卷，请选择 DeepSeek 4.1 Flash 或 Kimi K3。",
        selectEngineToast: "请先选择阅卷引擎。", removeFileAria: "移除文件", loading: "加载中…", backendOffline: "后端离线",
        requiredFiles: "请先上传学生答卷以开始批改。", teacherFilesRequired: "请上传教师批改样卷。",
        uploading: "正在上传文件…", processing: "正在高精度阅卷…", completeStage: "批改完成", resumingStage: "正在恢复任务…",
        markingFailed: "批改失败。", markingCompleteBgToast: "批改已完成 — 点击「返回当前试卷」查看结果。",
        rulesSaved: "条规则已保存。", ruleSaved: "规则已保存。", exportWord: "DOCX", exportPdf: "PDF", exportTranscriptPdf: "成绩单 PDF", exportHtml: "HTML",
        reviewRequired: "建议人工复核", validated: "高置信度评定", confSuffix: "% 置信度",
        overrideScore: "手动调整本题得分", question: "题号", marks: "得分", scoreLabel: "得分", adjustScore: "调分",
        error: "错误", noHistory: "暂无历史批改记录。", noMatchingPapers: "未找到匹配的试卷记录。",
        noStoredRules: "暂无自定义阅卷规则。", noFeedback: "暂无校准反馈记录。", delete: "删除",
        reportExportFailed: "报告导出失败。", allQuestions: "全部题目", highlightedOnScript: "已在答卷高亮定位",
        sympyVerifiedBadge: "[SymPy 符号验算]", opencvVerifiedBadge: "[OpenCV 图像验算]", ecfCreditedBadge: "已予连带给分 (ECF)",
        reviewFlaggedBadge: "建议复核", missingForFullMarks: "扣分 / 缺失采分点：", missingPrefix: "缺失：",
        clickToExpandFeedback: "点击展开详细点评", collapse: "收起", expand: "展开",
        collapseAll: "全部收起", expandAll: "全部展开", scriptShort: "答卷", coverPage: "封面",
        legendGreen: "基本正确", legendYellow: "部分得分", legendRed: "需重点关注",
        legendCredited: "得分依据划线", legendUnsure: "字迹存疑", unsureFallbackTip: "手写字迹识别存疑",
        spatialAlignmentMode: "原卷对齐视图", stackedCardsMode: "堆叠卡片视图",
        hideHighlights: "隐藏标注", showHighlights: "显示标注", markingLedgerTitle: "逐题评分明细表",
        flaggedOnlyFilter: "仅显示存疑 / 低置信度题目", tableColScanned: "识别的学生作答：",
        tableColExplanation: "评分说明与采分点解析：", noWrittenAnswer: "[未检测到手写作答]",
        noFlaggedQuestions: "当前筛选条件下没有存疑题目。", historySessionBadge: "历史记录回看", aiMarkSchemeBadge: "AI 自动推导评分标准",
        backToActiveSession: "← 返回当前会话", closeHistorySession: "关闭历史回看 ×", lessUp: "收起 ▴", moreDown: "展开 ▾",
        showUploadPane: "上传 / 新建批改", hideUploadPane: "收起上传栏", closeShort: "关闭 ×",
        pageImageUnavailable: "页面图像暂不可用", activeSessionPrefix: "当前会话：", keptOpenBackground: "已在后台保留结果",
        returnToPaperBtn: "返回当前试卷 →", dismissTitle: "关闭", markingInProgressPrefix: "正在批改：",
        showLiveMarkingBtn: "查看实时进度 →", savedPapersKpi: "已批改试卷", averageScoreKpi: "平均得分率",
        recentlyMarked: "最近批改", markedPaperFallback: "已批改试卷", ruleBadge: "规则", feedbackBadge: "反馈",
        diagVersion: "软件版本", diagActiveEngine: "当前引擎", diagSavedHistory: "历史记录数", diagStoredRules: "规则条数",
        diagOcrEngines: "内置 OCR 引擎", diagMathPdf: "SymPy + PyMuPDF", diagTlsDb: "TLS 证书与数据库", diagReady: "离线已就绪", diagHealthy: "正常", diagCheck: "待检查",
        notReqOfflineVlm: "本地离线模型无需填写密钥", onDeviceReady: "本地已就绪", downloadNeeded: "需先下载",
        apiKeyReqBadge: "需配置 API 密钥", localActive: "运行中", localReady: "已就绪", localNotInstalled: "未安装",
        localDownloadingPct: "正在下载", useEngineBtn: "使用此引擎", downloadShort: "下载",
        localCacheRefreshed: "已刷新本地模型缓存。", localMemoryReleased: "已释放本地模型内存。", modelsDirPrefix: "模型目录：",
        settingsTitle: "偏好设置…", settingsShortAria: "偏好设置", settingsModalTitle: "偏好设置",
        prefSecAppearance: "外观与强调色", prefAppearanceLabel: "外观模式",
        themeAuto: "自动", themeLight: "浅色", themeDark: "深色", prefAccentLabel: "主题强调色",
        accentBlue: "蓝色", accentPurple: "紫色", accentPink: "粉色", accentRed: "红色",
        accentOrange: "橙色", accentAmber: "琥珀色", accentGreen: "绿色", accentGraphite: "石墨灰",
        prefScaleLabel: "字号与界面大小", scaleCompact: "紧凑", scaleDefault: "标准", scaleLarge: "较大",
        prefSecWorkbench: "阅卷与卷面显示", prefHighlightLabel: "色彩鲜明度",
        hlSubtle: "柔和", hlBalanced: "均衡", hlVivid: "鲜明",
        prefSingleRowPills: "单行滚动题号栏", prefShowSquiggles: "显示字迹存疑波浪线",
        prefShowReviewNotes: "默认展开复核提示", notesChipSuffix: "条提示", noteChipSingle: "1 条提示",
        reviewRequired: "复核提示", validated: "高置信度",
        prefAutoCollapse: "批改后自动收起上传栏", prefReduceMotion: "减弱动态效果",
        prefSecGeneral: "语言与引擎", prefLanguageLabel: "界面语言",
        prefApiEngineRow: "API 密钥与模型…", prefResetBtn: "恢复默认设置",
        doneBtn: "完成", prefsResetToast: "已恢复默认外观与设置。",
        prefWelcomeGuideRow: "API 配置指南…", provCustom: "自定义 OpenAI 兼容服务商",
        obStep1Title: "欢迎使用 GradeForge", obStep1Sub: "选择在本机或云端批改试卷。",
        obFeat1Title: "本地混合视觉识别", obFeat1Desc: "手写作答、数学公式、函数图像与化学结构均在 Mac 本地完成识别。",
        obFeat2Title: "自有 API 密钥或纯离线运行", obFeat2Desc: "云端服务商会收到用于批改的试卷内容。选择离线模型可让试卷内容留在本机。",
        obFeat3Title: "原卷空间对齐批注", obFeat3Desc: "每个采分点精准对应学生手写行，支持一键导出 PDF 与 Word 报告。",
        obContinueBtn: "继续", obBackBtn: "上一步",
        obStep2Title: "配置 AI 阅卷引擎", obStep2Sub: "输入自己的密钥或选择离线模型。如需自定义接口或同步 CC Switch，请选择「稍后设置」，再打开「设置 › API 密钥与模型」。",
        obSkipSetupBtn: "稍后设置", obSaveContinueBtn: "保存并继续", obEngineReadyBadge: "引擎已就绪",
        obHintDeepseek: "前往 platform.deepseek.com → API Keys 创建密钥并粘贴在上方。",
        obHintGemini: "可前往 aistudio.google.com → Get API key 免费获取密钥。",
        obHintKimi: "前往 platform.moonshot.cn → API Key 管理创建密钥。",
        obHintOpenai: "前往 platform.openai.com → API Keys 创建密钥。",
        obHintAnthropic: "前往 console.anthropic.com → API Keys 创建密钥。",
        obHintLocal: "在 Apple Silicon 本地纯离线运行，无需密钥（可在“设置 › API 密钥与模型”中下载模型）。",
        obStep3Title: "三步开始智能阅卷", obStep3Sub: "所有操作均在简洁的双栏工作台中完成。",
        obHow1Title: "1. 拖入学生答卷与评分标准", obHow1Desc: "将学生答卷拖到左侧。如有评分标准，也可一并添加。",
        obHow2Title: "2. 点击“开始批改”", obHow2Desc: "自动跨页归并作答，并按 M1 / A1 / B1 采分点逐项批改。",
        obHow3Title: "3. 点击核对高亮并导出", obHow3Desc: "点击题目卡片定位原卷高亮行，可随时微调分数并导出报告。",
        obTrySampleBtn: "体验示例试卷", obGetStartedBtn: "开始使用"
      }
    };
    const $ = (selector) => document.querySelector(selector);
    const $$ = (selector) => Array.from(document.querySelectorAll(selector));
    function applyApplePlatformAttribute() {
      const ua = String(navigator.userAgent || "");
      const isIos = /iPad|iPhone|iPod/i.test(ua) || (ua.includes("Macintosh") && Number(navigator.maxTouchPoints || 0) > 1);
      const isMac = /Macintosh|Mac OS X/i.test(ua) && !isIos;
      document.documentElement.dataset.platform = isIos ? "ios" : (isMac ? "macos" : "web");
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.gradeforgeSaveFile) {
        document.documentElement.setAttribute("data-native-macos-window", "true");
      }
    }
    function bindNativeWindowTitlebarDrag() {
      const topbar = $(".topbar");
      if (!topbar) return;
      const interactiveSel = "button, select, input, textarea, a, label, .top-tabs, .top-model-pill, #topMoreWrap";
      topbar.addEventListener("mousedown", (e) => {
        if (e.button !== 0 || e.target.closest(interactiveSel)) return;
        const handler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.gradeforgeWindowDrag;
        if (handler) handler.postMessage({});
      });
      topbar.addEventListener("dblclick", (e) => {
        if (e.target.closest(interactiveSel)) return;
        const handler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.gradeforgeWindowZoom;
        if (handler) handler.postMessage({});
      });
    }
    document.addEventListener("DOMContentLoaded", () => {
      applyApplePlatformAttribute();
      bindNativeWindowTitlebarDrag();
      setupTopbarHeightObserver();
      ScrollDockController.init();
      bindTheme();
      bindLanguage();
      bindAppleSettings();
      if (typeof bindAppleOnboarding === "function") bindAppleOnboarding();
      applyLanguage();
      bindTabs();
      bindUploadCollapse();
      bindSmoothAppleDisclosures();
      bindFilesAndDropzones();
      bindForms();
      renderResult(null);
      renderBatchResult(null);
      let bootDone = false;
      const revealWorkspace = () => {
        if (bootDone) return;
        bootDone = true;
        const sp = $("#appBootSplash");
        if (sp) { sp.classList.add("is-ready"); setTimeout(() => { if (sp.isConnected) { sp.hidden = true; sp.remove(); } }, 520); }
        document.body.classList.remove("is-booting");
        document.body.classList.add("is-boot-revealing");
        setTimeout(() => document.body.classList.remove("is-boot-revealing"), 620);
      };
      const splashFallback = setTimeout(revealWorkspace, 4800);
      checkAuthAndRecoverJobs().then(() => refreshAll()).catch(() => {}).finally(() => {
        clearTimeout(splashFallback);
        if (typeof window.__gfFinishBootSplash === "function") window.__gfFinishBootSplash(revealWorkspace);
        else requestAnimationFrame(revealWorkspace);
      });
      setInterval(() => {
        if (!document.hidden) refreshStatus().catch(() => {});
      }, 30000);
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refreshStatus().catch(() => {});
      });
    });
    const DEFAULT_USER_PREFS = Object.freeze({
      themeMode: "auto",
      accent: "blue",
      uiScale: "default",
      highlightIntensity: "balanced",
      singleRowPills: false,
      showUncertainSquiggles: true,
      showReviewNotes: false,
      autoCollapseSidebar: true,
      reduceMotion: false
    });
    function loadUserPrefs() {
      let stored = {};
      try {
        stored = JSON.parse(localStorage.getItem("gradeforgeUserPrefs") || "{}");
      } catch (_e) {
        stored = {};
      }
      const next = Object.assign({}, DEFAULT_USER_PREFS, stored && typeof stored === "object" ? stored : {});
      if (!["auto", "light", "dark"].includes(next.themeMode)) {
        const legacy = localStorage.getItem("gradeforgeClassicTheme");
        next.themeMode = (legacy === "dark" || legacy === "light") ? legacy : "auto";
      }
      state.prefs = next;
      return next;
    }
    function saveUserPrefs() {
      try {
        localStorage.setItem("gradeforgeUserPrefs", JSON.stringify(state.prefs));
      } catch (_e) {}
    }
    function applyUserPrefs() {
      const p = state.prefs || DEFAULT_USER_PREFS;
      const root = document && document.documentElement;
      if (root && typeof root.setAttribute === "function") {
        root.setAttribute("data-accent", p.accent || "blue");
        root.setAttribute("data-ui-scale", p.uiScale || "default");
        root.setAttribute("data-highlight-intensity", p.highlightIntensity || "balanced");
        if (p.reduceMotion) root.setAttribute("data-reduce-motion", "true");
        else if (typeof root.removeAttribute === "function") root.removeAttribute("data-reduce-motion");
      }
      try { window.webkit?.messageHandlers?.gradeforgeSetTheme?.postMessage({ theme: state.theme || "light", themeMode: p.themeMode || "auto", accent: p.accent || "blue", vibrance: p.highlightIntensity || "balanced" }); } catch (_err) {}
      const wb = $("#spatialWorkbench");
      if (wb) wb.classList.toggle("hide-uncertain", !p.showUncertainSquiggles);
      $$(".q-pills").forEach((el) => el.classList.toggle("is-single-row", Boolean(p.singleRowPills)));
      syncSettingsControlsDom();
      if (typeof updateTopTabGlider === "function") {
        requestAnimationFrame(updateTopTabGlider);
      }
      if (state.result && typeof scheduleSpatialLayout === "function") {
        scheduleSpatialLayout(true);
      }
    }

    function syncSettingsControlsDom() {
      const p = state.prefs || DEFAULT_USER_PREFS;
      $$("[data-pref-theme]").forEach((btn) => btn.classList.toggle("active", btn.dataset.prefTheme === (p.themeMode || "auto")));
      $$("[data-pref-accent]").forEach((btn) => btn.classList.toggle("active", btn.dataset.prefAccent === (p.accent || "blue")));
      $$("[data-pref-scale]").forEach((btn) => btn.classList.toggle("active", btn.dataset.prefScale === (p.uiScale || "default")));
      if ($("#prefHighlightSelect")) $("#prefHighlightSelect").value = p.highlightIntensity || "balanced";
      if ($("#prefSingleRowPills")) $("#prefSingleRowPills").checked = Boolean(p.singleRowPills);
      if ($("#prefShowSquiggles")) $("#prefShowSquiggles").checked = p.showUncertainSquiggles !== false;
      if ($("#prefShowReviewNotes")) $("#prefShowReviewNotes").checked = Boolean(p.showReviewNotes);
      if ($("#prefAutoCollapse")) $("#prefAutoCollapse").checked = p.autoCollapseSidebar !== false;
      if ($("#prefReduceMotion")) $("#prefReduceMotion").checked = Boolean(p.reduceMotion);
      if ($("#prefLanguageSelect")) $("#prefLanguageSelect").value = state.language || "en";
    }

    function switchUiLanguage(nextLang) {
      state.language = nextLang === "zh" ? "zh" : "en";
      localStorage.setItem("gradeforgeLanguage", state.language);
      if ($("#reportLanguageInput")) $("#reportLanguageInput").value = state.language;
      if ($("#batchLanguageInput")) $("#batchLanguageInput").value = state.language;
      applyLanguage();
      if (typeof renderResult === "function") renderResult(state.result, { animateEntrance: false });
      if (state.batchResult && typeof renderBatchResult === "function") renderBatchResult(state.batchResult);
      else if (typeof renderBatchResult === "function") renderBatchResult(null);
      if (typeof renderHistory === "function") renderHistory();
      if (typeof renderHeuristics === "function") renderHeuristics();
      if (typeof renderFeedback === "function") renderFeedback();
    }

    function openAppleSettingsModal() {
      if (typeof setMorePopoverOpen === "function") setMorePopoverOpen(false);
      syncSettingsControlsDom();
      const modal = $("#appleSettingsModal");
      if (modal) setAppleModalOpen(modal, true);
    }

    function closeAppleSettingsModal() {
      const modal = $("#appleSettingsModal");
      if (modal) setAppleModalOpen(modal, false);
    }

    window.openAppleSettingsModal = openAppleSettingsModal;

    function bindAppleSettings() {
      applyUserPrefs();
      const openBtn = $("#openSettingsBtn");
      if (openBtn) openBtn.addEventListener("click", openAppleSettingsModal);
      const moreBtn = $("#moreOpenSettingsBtn");
      if (moreBtn) moreBtn.addEventListener("click", openAppleSettingsModal);
      const closeBtn = $("#closeSettingsModalButton");
      if (closeBtn) closeBtn.addEventListener("click", closeAppleSettingsModal);
      const doneBtn = $("#closeSettingsDoneBtn");
      if (doneBtn) doneBtn.addEventListener("click", closeAppleSettingsModal);

      const modal = $("#appleSettingsModal");
      if (modal) {
        modal.addEventListener("click", (e) => {
          if (e.target === modal) closeAppleSettingsModal();
        });
      }
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && modal && !modal.hidden) closeAppleSettingsModal();
      });

      $$("[data-pref-theme]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const mode = btn.dataset.prefTheme || "auto";
          state.prefs.themeMode = mode;
          if (mode === "dark" || mode === "light") {
            localStorage.setItem("gradeforgeClassicTheme", mode);
            state.theme = mode;
          } else {
            localStorage.removeItem("gradeforgeClassicTheme");
            const mql = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
            state.theme = mql && mql.matches ? "dark" : "light";
          }
          saveUserPrefs();
          applyTheme();
          syncSettingsControlsDom();
        });
      });

      $$("[data-pref-accent]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.prefs.accent = btn.dataset.prefAccent || "blue";
          saveUserPrefs();
          applyUserPrefs();
        });
      });

      $$("[data-pref-scale]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.prefs.uiScale = btn.dataset.prefScale || "default";
          saveUserPrefs();
          applyUserPrefs();
        });
      });

      const hlSel = $("#prefHighlightSelect");
      if (hlSel) {
        hlSel.addEventListener("change", () => {
          state.prefs.highlightIntensity = hlSel.value || "balanced";
          saveUserPrefs();
          applyUserPrefs();
        });
      }
      [
        ["#prefSingleRowPills", "singleRowPills"],
        ["#prefShowSquiggles", "showUncertainSquiggles"],
        ["#prefShowReviewNotes", "showReviewNotes"],
        ["#prefAutoCollapse", "autoCollapseSidebar"],
        ["#prefReduceMotion", "reduceMotion"]
      ].forEach(([sel, key]) => {
        const el = $(sel);
        if (el) {
          el.addEventListener("change", () => {
            state.prefs[key] = Boolean(el.checked);
            if (key === "showReviewNotes") {
              state.cantonDismissed = false;
              state.cantonExpanded = Boolean(el.checked);
            }
            saveUserPrefs();
            applyUserPrefs();
            if (key === "showReviewNotes" && state.result && typeof renderResult === "function") {
              renderResult(state.result, { animateEntrance: false });
            }
          });
        }
      });

      const prefLang = $("#prefLanguageSelect");
      if (prefLang) {
        prefLang.addEventListener("change", () => switchUiLanguage(prefLang.value));
      }

      const apiRow = $("#prefOpenApiEngineBtn");
      if (apiRow) {
        apiRow.addEventListener("click", () => {
          closeAppleSettingsModal();
          activateTab("api");
        });
      }

      const resetBtn = $("#prefResetBtn");
      if (resetBtn) {
        resetBtn.addEventListener("click", () => {
          state.prefs = Object.assign({}, DEFAULT_USER_PREFS);
          localStorage.removeItem("gradeforgeClassicTheme");
          saveUserPrefs();
          const mql = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
          state.theme = mql && mql.matches ? "dark" : "light";
          applyTheme();
          applyUserPrefs();
          showToast(t("prefsResetToast"));
        });
      }
    }

    function bindTheme() {
      loadUserPrefs();
      const saved = localStorage.getItem("gradeforgeClassicTheme");
      const mql = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
      if (state.prefs.themeMode === "dark" || state.prefs.themeMode === "light") {
        state.theme = state.prefs.themeMode;
      } else if (saved === "dark" || saved === "light") {
        state.theme = saved;
        state.prefs.themeMode = saved;
      } else {
        state.theme = mql && mql.matches ? "dark" : "light";
      }
      applyTheme();
      if (mql && typeof mql.addEventListener === "function") {
        mql.addEventListener("change", (e) => {
          if (state.prefs.themeMode === "auto") {
            state.theme = e.matches ? "dark" : "light";
            applyTheme();
          }
        });
      }
      const toggleBtn = $("#themeToggle");
      if (toggleBtn) {
        toggleBtn.addEventListener("click", () => {
          state.theme = state.theme === "dark" ? "light" : "dark";
          state.prefs.themeMode = state.theme;
          localStorage.setItem("gradeforgeClassicTheme", state.theme);
          saveUserPrefs();
          applyTheme();
          syncSettingsControlsDom();
        });
      }
    }

    function applyTheme() {
      document.documentElement.setAttribute("data-theme", state.theme);
      const toggleBtn = $("#themeToggle");
      if (toggleBtn) {
        const isDark = state.theme === "dark";
        const label = isDark ? t("switchToLight") : t("switchToDark");
        toggleBtn.innerHTML = isDark ? SVG.sun : SVG.moon;
        toggleBtn.setAttribute("title", label);
        toggleBtn.setAttribute("aria-label", label);
      }
      try {
        const p = state.prefs || DEFAULT_USER_PREFS;
        window.webkit?.messageHandlers?.gradeforgeSetTheme?.postMessage({ theme: state.theme, themeMode: p.themeMode || "auto", accent: p.accent || "blue", vibrance: p.highlightIntensity || "balanced" });
      } catch (_err) {}
    }

    function translateSubject(subject) {
      const s = String(subject || "General").trim();
      const map = {
        General: "subjGeneral",
        Mathematics: "subjMath", "Further Mathematics": "subjFurtherMath",
        Sciences: "subjSciences", Chemistry: "subjChemistry", Physics: "subjPhysics", Biology: "subjBiology",
        "Computer Science": "subjCS",
        Languages: "subjLang",
        Humanities: "subjHumanities",
        Arts: "subjArts"
      };
      return map[s] ? t(map[s]) : (s || t("subjGeneral"));
    }

    function translateModelGroup(groupName) {
      if (state.language !== "zh") return groupName;
      const g = String(groupName || "");
      const map = {
        "Available Models": "可用模型",
        "Cloud Multimodal & Reasoning": "云端多模态与推理模型",
        "Offline On-Device VLM": "本地离线视觉模型",
        "On-Device Vision": "纯本地视觉引擎",
        DeepSeek: "DeepSeek",
        Kimi: "月之暗面 Kimi",
        Gemini: "Google Gemini",
        "ChatGPT-compatible · CC Switch / Responses API": "ChatGPT · CC Switch / Responses API",
        "Offline Apple Silicon": "Apple Silicon 本地离线"
      };
      return map[g] || g;
    }

    function bindLanguage() {
      const saved = localStorage.getItem("gradeforgeLanguage");
      if (saved === "zh" || saved === "en") {
        state.language = saved;
      } else {
        const navLang = (typeof navigator !== "undefined" && navigator.language) ? String(navigator.language).toLowerCase() : "";
        state.language = navLang.startsWith("zh") ? "zh" : "en";
      }
      if ($("#reportLanguageInput")) $("#reportLanguageInput").value = state.language;
      if ($("#batchLanguageInput")) $("#batchLanguageInput").value = state.language;
      const langBtn = $("#langToggle");
      if (langBtn) {
        langBtn.addEventListener("click", () => {
          switchUiLanguage(state.language === "zh" ? "en" : "zh");
        });
      }
    }

    function applyLanguage() {
      document.documentElement.lang = state.language === "zh" ? "zh-CN" : "en";
      document.title = "GradeForge";
      const langBtn = $("#langToggle");
      if (langBtn) {
        langBtn.textContent = state.language === "zh" ? "EN" : "中文";
      }
      $$("[data-i18n]").forEach((node) => {
        node.textContent = t(node.dataset.i18n);
      });
      $$("[data-i18n-placeholder]").forEach((node) => {
        node.setAttribute("placeholder", t(node.dataset.i18nPlaceholder));
      });
      $$("[data-i18n-title]").forEach((node) => {
        node.setAttribute("title", t(node.dataset.i18nTitle));
      });
      $$("[data-i18n-aria-label]").forEach((node) => {
        node.setAttribute("aria-label", t(node.dataset.i18nAriaLabel));
      });
      const toggleKeyBtn = $("#toggleApiKeyButton");
      const keyInp = $("#apiKeyInput");
      if (toggleKeyBtn && keyInp) {
        toggleKeyBtn.textContent = keyInp.type === "text" ? t("hide") : t("show");
      }
      const colBtn = $("#collapseUploadBodyBtn");
      if (colBtn) colBtn.textContent = t("hidePanelUp");
      const upToggle = $("#toggleUploadPaneBtn");
      if (upToggle) upToggle.textContent = state.uploadCollapsed ? t("showUploadPane") : t("hideUploadPane");
      if (typeof syncSettingsControlsDom === "function") syncSettingsControlsDom();
      applyTheme();
      updateDropzoneStates();
      if (typeof updateTextOnlyVisionWarning === "function") updateTextOnlyVisionWarning();
      if (Array.isArray(state.models) && state.models.length) populateModelSelects();
      if (typeof renderApiModeHint === "function") renderApiModeHint();
      if (typeof renderStatus === "function") renderStatus();
      if (state.apiConfig && typeof renderApiConfigForm === "function") renderApiConfigForm(state.apiConfig);
      if (state._lastLocalModels && typeof renderLocalModelsPanel === "function") renderLocalModelsPanel(state._lastLocalModels);
      if (typeof renderPersistentSessionBar === "function") renderPersistentSessionBar();
      if (typeof applyProgressDom === "function") applyProgressDom();
      if (typeof updateTopTabGlider === "function") {
        requestAnimationFrame(updateTopTabGlider);
      }
    }

    function t(key) {
      const dict = I18N[state.language] || I18N.en;
      return dict[key] || I18N.en[key] || key;
    }

    function setAppleModalOpen(modalEl, isOpen) {
      if (!modalEl) return;
      const rm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const syncDock = () => { if (typeof ScrollDockController !== "undefined") ScrollDockController.syncListeners(); };
      clearTimeout(modalEl._gfModalTimer);
      if (isOpen) {
        modalEl.hidden = false;
        if (rm) modalEl.classList.add("is-open");
        else { modalEl.classList.remove("is-open"); requestAnimationFrame(() => modalEl.classList.add("is-open")); }
        syncDock();
      } else {
        modalEl.classList.remove("is-open");
        if (rm) { modalEl.hidden = true; syncDock(); }
        else modalEl._gfModalTimer = setTimeout(() => { if (!modalEl.classList.contains("is-open")) modalEl.hidden = true; syncDock(); }, 190);
      }
    }

    function setSmoothBannerVisible(el, visible, { instant = false } = {}) {
      if (!el) return;
      const rm = instant || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
      clearTimeout(el._gfBannerTimer);
      if (visible) {
        const wasHidden = el.hidden || el.classList.contains("is-exiting-bar");
        el.classList.remove("is-exiting-bar");
        el.hidden = false;
        if (wasHidden && !rm) {
          el.classList.add("is-entering-bar");
          requestAnimationFrame(() => el.classList.remove("is-entering-bar"));
        } else {
          el.classList.remove("is-entering-bar");
        }
      } else {
        el.classList.remove("is-entering-bar");
        if (el.hidden) return;
        if (rm) {
          el.classList.remove("is-exiting-bar");
          el.hidden = true;
        } else {
          el.classList.add("is-exiting-bar");
          el._gfBannerTimer = setTimeout(() => {
            if (el.classList.contains("is-exiting-bar")) {
              el.hidden = true;
              el.classList.remove("is-exiting-bar");
            }
          }, 190);
        }
      }
    }

    function setUploadPaneCollapsed(collapsed, { animate = false } = {}) {
      const prev = state.uploadCollapsed;
      const next = Boolean(collapsed);
      const split = $("#workbenchSplit");
      const btn = $("#collapseUploadBodyBtn");
      const toggleUpBtn = $("#toggleUploadPaneBtn");
      const body = $("#uploadPaneBody");
      const rm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const shouldAnimate = Boolean(animate && !rm && prev !== next && split);

      state.uploadCollapsed = next;
      if (body) body.hidden = false;
      if (btn) {
        btn.hidden = !state.result;
        btn.textContent = t("hidePanelUp");
      }
      if (toggleUpBtn) {
        toggleUpBtn.classList.toggle("is-switched-on", !state.uploadCollapsed);
        toggleUpBtn.setAttribute("aria-pressed", String(!state.uploadCollapsed));
        toggleUpBtn.textContent = state.uploadCollapsed ? t("showUploadPane") : t("hideUploadPane");
      }
      if (split) {
        if (!shouldAnimate) {
          split.classList.add("no-split-anim");
          split.classList.toggle("is-collapsed", state.uploadCollapsed);
          void split.offsetWidth;
          split.classList.remove("no-split-anim");
        } else {
          split.classList.toggle("is-collapsed", state.uploadCollapsed);
        }
      }
      if (state.result && typeof scheduleSpatialLayout === "function") scheduleSpatialLayout(true);
      if (typeof ScrollDockController !== "undefined") { ScrollDockController.invalidate(); ScrollDockController.syncListeners(); }
    }

    function bindSmoothAppleDisclosures() {
      $$("details.adv-details").forEach((det) => {
        const summary = det.querySelector(":scope > summary");
        if (!summary) return;
        det.classList.toggle("is-open", det.open);
        summary.addEventListener("click", (e) => {
          const rm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
          if (rm || typeof det.animate !== "function") return;
          e.preventDefault();
          if (det._gfAnim) {
            det._gfAnim.cancel();
            det._gfAnim = null;
          }
          const cs = getComputedStyle(det);
          const collapsedH = Math.ceil(summary.getBoundingClientRect().height + parseFloat(cs.paddingTop || "0") + parseFloat(cs.paddingBottom || "0"));
          const startCurH = Math.ceil(det.getBoundingClientRect().height);
          const shouldOpen = !det.open || det.classList.contains("is-closing");
          const innerStack = summary.nextElementSibling;
          if (shouldOpen) {
            const fromH = det.open ? startCurH : collapsedH;
            det.open = true;
            det.classList.remove("is-closing");
            det.classList.add("is-open");
            det.style.height = "auto";
            const targetH = Math.ceil(det.getBoundingClientRect().height);
            det.style.height = `${fromH}px`;
            const anim = det.animate(
              [{ height: `${fromH}px` }, { height: `${targetH}px` }],
              { duration: 220, easing: "cubic-bezier(0.32, 0.72, 0, 1)" }
            );
            if (innerStack && typeof innerStack.animate === "function") {
              innerStack.animate([{ opacity: 0.4 }, { opacity: 1 }], { duration: 180, easing: "cubic-bezier(0.04, 0.04, 0.12, 0.96)" });
            }
            det._gfAnim = anim;
            anim.onfinish = () => {
              det.style.height = ""; det._gfAnim = null;
              if (typeof ScrollDockController !== "undefined") { ScrollDockController.invalidate(); ScrollDockController.syncListeners(); }
            };
          } else {
            const startH = startCurH;
            det.classList.add("is-closing");
            det.classList.remove("is-open");
            const anim = det.animate(
              [{ height: `${startH}px` }, { height: `${collapsedH}px` }],
              { duration: 200, easing: "cubic-bezier(0.32, 0.72, 0, 1)" }
            );
            if (innerStack && typeof innerStack.animate === "function") {
              innerStack.animate([{ opacity: 1 }, { opacity: 0.35 }], { duration: 150, easing: "cubic-bezier(0.04, 0.04, 0.12, 0.96)" });
            }
            det._gfAnim = anim;
            anim.onfinish = () => {
              det.open = false; det.classList.remove("is-closing"); det.style.height = ""; det._gfAnim = null;
              if (typeof ScrollDockController !== "undefined") { ScrollDockController.invalidate(); ScrollDockController.syncListeners(); }
            };
          }
        });
      });
    }

    function bindUploadCollapse() {
      const btn = $("#collapseUploadBodyBtn");
      if (btn) {
        btn.addEventListener("click", () => setUploadPaneCollapsed(!state.uploadCollapsed, { animate: true }));
      }
    }

    function setMorePopoverOpen(isOpen) {
      const btn = $("#topMoreMenuBtn");
      const pop = $("#topMorePopover");
      if (!btn || !pop) return;
      const rm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      clearTimeout(pop._gfCloseTimer);
      btn.setAttribute("aria-expanded", String(Boolean(isOpen)));
      if (isOpen) {
        pop.hidden = false;
        if (rm) pop.classList.add("is-open");
        else requestAnimationFrame(() => pop.classList.add("is-open"));
      } else {
        pop.classList.remove("is-open");
        if (rm) pop.hidden = true;
        else pop._gfCloseTimer = setTimeout(() => { if (!pop.classList.contains("is-open")) pop.hidden = true; }, 170);
      }
    }

    function updateTopTabGlider() {
      const nav = $(".top-tabs");
      if (!nav) return;
      let glider = nav.querySelector(".top-tab-glider");
      if (!glider) {
        glider = document.createElement("span");
        glider.className = "top-tab-glider";
        glider.setAttribute("aria-hidden", "true");
        nav.prepend(glider);
      }
      const activeBtn = nav.querySelector(":scope > .tab.active") || nav.querySelector(".tab-more-trigger.is-secondary-active");
      if (!activeBtn || activeBtn.offsetWidth <= 0) {
        nav.classList.remove("has-glider");
        return;
      }
      nav.classList.add("has-glider");
      const wrap = activeBtn.closest("#topMoreWrap");
      const leftPx = wrap ? wrap.offsetLeft + activeBtn.offsetLeft : activeBtn.offsetLeft;
      const topPx = wrap ? wrap.offsetTop + activeBtn.offsetTop : activeBtn.offsetTop;
      glider.style.width = `${activeBtn.offsetWidth}px`;
      glider.style.height = `${activeBtn.offsetHeight}px`;
      glider.style.transform = `translate3d(${leftPx}px, ${topPx}px, 0)`;
    }

    function bindTabs() {
      $$("[data-tab]").forEach((button) => {
        button.addEventListener("click", () => {
          setMorePopoverOpen(false);
          activateTab(button.dataset.tab);
        });
      });
      const moreBtn = $("#topMoreMenuBtn");
      const morePop = $("#topMorePopover");
      if (moreBtn && morePop) {
        moreBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          setMorePopoverOpen(!morePop.classList.contains("is-open"));
        });
        document.addEventListener("click", (e) => {
          if (morePop.classList.contains("is-open") && !e.target.closest("#topMoreWrap")) {
            setMorePopoverOpen(false);
          }
        });
        document.addEventListener("keydown", (e) => {
          if (e.key === "Escape" && morePop.classList.contains("is-open")) {
            setMorePopoverOpen(false);
          }
        });
      }
      window.addEventListener("resize", () => requestAnimationFrame(updateTopTabGlider));
      requestAnimationFrame(updateTopTabGlider);
    }

    function activateTab(tabName) {
      const targetView = $(`#view-${tabName}`);
      if (!targetView) return;
      const alreadyActive = state.activeTab === tabName && targetView.classList.contains("active");
      setMorePopoverOpen(false);
      $$('[data-tab][aria-controls]').forEach((button) => button.dataset.tab === tabName ? button.setAttribute("aria-current", "page") : button.removeAttribute("aria-current"));
      if (!alreadyActive) {
        if (state.activeTab === "api") resetApiKeyField();
        $$(".tab").forEach((tab) => tab.classList.remove("active"));
        $$(".view").forEach((view) => view.classList.remove("active"));
        const targetButton = $(`.tab[data-tab="${tabName}"]`);
        if (targetButton) targetButton.classList.add("active");
        const moreBtn = $("#topMoreMenuBtn");
        if (moreBtn) {
          moreBtn.classList.toggle("is-secondary-active", ["heuristics", "feedback", "logs"].includes(tabName));
        }
        const tabOrder = ["mark", "batch", "history", "api", "heuristics", "feedback", "logs"];
        targetView.style.setProperty("--view-shift-x", tabOrder.indexOf(tabName) >= tabOrder.indexOf(state.activeTab) ? "10px" : "-10px");
        targetView.classList.add("active");
        state.activeTab = tabName;
        document.body.setAttribute("data-active-tab", tabName);
        requestAnimationFrame(updateTopTabGlider);
        ScrollDockController.resetForActiveView();
        renderPersistentSessionBar();
      }

      if (tabName === "mark" && state.result) {
        scheduleSpatialLayout(true);
      }
      if (typeof syncReviewScrollFabVisibility === "function") {
        syncReviewScrollFabVisibility();
      }
      if (tabName === "history") {
        renderHistory();
        refreshHistory().catch(() => {});
        refreshReviews().catch(() => {});
      }
      if (tabName === "api") {
        refreshApiConfig().catch((error) => showToast(error.message || String(error)));
        refreshLocalModels().catch(() => {});
      }
      if (tabName === "logs") {
        refreshStatus().catch(() => {});
        refreshLogs().catch(() => {});
      }
    }

    const FILE_MAPPINGS = [
      ["studentPaper", "studentPaperList", "tileStudentPaper", "studentPaperBadge", true],
      ["markScheme", "markSchemeList", "tileMarkScheme", "markSchemeBadge", false],
      ["questionPaper", "questionPaperList", null, "questionPaperBadge", false],
      ["markerSpecs", "markerSpecsList", null, "markerSpecsBadge", false],
      ["teacherPaperForMarking", "teacherPaperForMarkingList", null, "teacherPaperForMarkingBadge", false],
      ["batchStudentPapers", "batchStudentPapersList", "tileBatchStudents", "batchStudentPapersBadge", true],
      ["batchMarkScheme", "batchMarkSchemeList", "tileBatchScheme", "batchMarkSchemeBadge", false],
      ["batchQuestionPaper", "batchQuestionPaperList", null, "batchQuestionPaperBadge", false],
      ["batchMarkerSpecs", "batchMarkerSpecsList", null, "batchMarkerSpecsBadge", false],
      ["teacherPaper", "teacherPaperList", null, "teacherPaperBadge", true]
    ];

    function bindFilesAndDropzones() {
      FILE_MAPPINGS.forEach(([inputId]) => {
        const input = $(`#${inputId}`);
        const list = $(`#${inputId}List`);
        if (!input || !list) return;
        input.addEventListener("change", () => {
          renderFileList(input, list);
          updateDropzoneStates();
          updateTextOnlyVisionWarning();
          const zone = input.closest("[data-dropzone]");
          if (zone) {
            zone.classList.add("is-just-dropped");
            setTimeout(() => zone.classList.remove("is-just-dropped"), 380);
          }
        });
      });

      $$("[data-dropzone]").forEach((zone) => {
        const inputId = zone.dataset.dropzone;
        const input = $(`#${inputId}`);
        const list = $(`#${inputId}List`);
        if (!input || !list) return;
        ["dragenter", "dragover"].forEach((evt) => {
          zone.addEventListener(evt, (e) => {
            e.preventDefault();
            zone.classList.add("dragover");
          });
        });
        ["dragleave", "drop"].forEach((evt) => {
          zone.addEventListener(evt, (e) => {
            e.preventDefault();
            zone.classList.remove("dragover");
          });
        });
        zone.addEventListener("drop", (e) => {
          const dropped = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
          if (!dropped.length) return;
          const dt = new DataTransfer();
          Array.from(input.files || []).forEach((f) => dt.items.add(f));
          dropped.forEach((f) => dt.items.add(f));
          input.files = dt.files;
          renderFileList(input, list);
          updateDropzoneStates();
          updateTextOnlyVisionWarning();
          zone.classList.add("is-just-dropped");
          setTimeout(() => zone.classList.remove("is-just-dropped"), 380);
        });
      });
    }

    function updateDropzoneStates() {
      FILE_MAPPINGS.forEach(([inputId, _listId, tileId, badgeId, isReq]) => {
        const input = $(`#${inputId}`);
        const count = input && input.files ? input.files.length : 0;
        const tile = tileId ? $(`#${tileId}`) : null;
        const badge = badgeId ? $(`#${badgeId}`) : null;
        if (tile) tile.classList.toggle("has-files", count > 0);
        if (badge) {
          badge.textContent = count > 0
            ? (state.language === "zh" ? `${count} 个文件` : `${count} file${count > 1 ? "s" : ""}`)
            : t(isReq ? "requiredShort" : "optional");
        }
      });
    }

    function renderFileList(input, target) {
      const files = Array.from(input.files || []);
      target.innerHTML = files.map((file, idx) => {
        const kb = Math.max(1, Math.round(file.size / 1024));
        return `<span class="file-chip"><span>${escapeHtml(file.name)} (${kb} KB)</span><button type="button" data-remove-idx="${idx}" aria-label="${escapeHtml(t("removeFileAria"))}">×</button></span>`;
      }).join("");
      target.querySelectorAll("[data-remove-idx]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          const removeIdx = Number(btn.dataset.removeIdx);
          const dt = new DataTransfer();
          files.forEach((f, i) => { if (i !== removeIdx) dt.items.add(f); });
          input.files = dt.files;
          renderFileList(input, target);
          updateDropzoneStates();
        });
      });
    }

    function bindForms() {
      if ($("#markForm")) $("#markForm").addEventListener("submit", startMarking);
      if ($("#batchForm")) $("#batchForm").addEventListener("submit", startBatchMarking);
      if ($("#learnForm")) $("#learnForm").addEventListener("submit", (event) => learnHeuristics(event).catch((error) => showToast(error.message || String(error))));
      if ($("#manualHeuristicForm")) {
        $("#manualHeuristicForm").addEventListener("submit", (event) => saveManualHeuristic(event).catch((error) => showToast(error.message || String(error))));
      }
      if ($("#clearHistoryButton")) {
        $("#clearHistoryButton").addEventListener("click", () => clearHistory().catch((error) => showToast(error.message || String(error))));
      }
      if ($("#refreshHistoryButton")) {
        $("#refreshHistoryButton").addEventListener("click", () => {
          state._lastHistoryDomSig = "";
          refreshHistory().catch((error) => showToast(error.message || String(error)));
        });
      }
      if ($("#historySearchInput")) {
        $("#historySearchInput").addEventListener("input", (e) => {
          state.historyQuery = e.target.value || "";
          clearTimeout(state._historySearchTimer);
          state._historySearchTimer = setTimeout(renderHistory, 120);
        });
      }
      if ($("#historySubjectFilter")) {
        $("#historySubjectFilter").addEventListener("change", (e) => {
          state.historySubject = e.target.value || "ALL";
          renderHistory();
        });
      }
      if ($("#clearHeuristicsButton")) $("#clearHeuristicsButton").addEventListener("click", () => clearHeuristics().catch((error) => showToast(error.message || String(error))));
      if ($("#clearFeedbackButton")) $("#clearFeedbackButton").addEventListener("click", () => clearFeedback().catch((error) => showToast(error.message || String(error))));
      if ($("#refreshLogsButton")) $("#refreshLogsButton").addEventListener("click", refreshLogs);
      if ($("#refreshDiagnosticsButton")) $("#refreshDiagnosticsButton").addEventListener("click", () => refreshStatus().catch((error) => showToast(error.message || String(error))));
      if ($("#checkUpdatesButton")) $("#checkUpdatesButton").addEventListener("click", () => checkUpdates().catch((error) => showToast(error.message || String(error))));
      if ($("#runSampleButton")) $("#runSampleButton").addEventListener("click", () => runSelectedSample().catch((error) => showToast(error.message || String(error))));
      if ($("#downloadSampleButton")) $("#downloadSampleButton").addEventListener("click", () => downloadSelectedSample());
      if ($("#syncCcSwitchConfigButton")) $("#syncCcSwitchConfigButton").addEventListener("click", () => syncCcSwitchConfig().catch((error) => showToast(error.message || String(error))));
      if ($("#apiProviderInput")) {
        $("#apiProviderInput").addEventListener("change", () => applyProviderPreset($("#apiProviderInput").value));
      }
      if ($("#toggleApiKeyButton")) {
        $("#toggleApiKeyButton").addEventListener("click", () => {
          const input = $("#apiKeyInput");
          if (!input) return;
          const showing = input.type === "text";
          input.type = showing ? "password" : "text";
          $("#toggleApiKeyButton").textContent = showing ? t("show") : t("hide");
        });
      }
      if ($("#apiConfigForm")) $("#apiConfigForm").addEventListener("submit", (event) => saveApiConfigForm(event).catch((error) => showToast(error.message || String(error))));
      if ($("#rawApiConfigForm")) $("#rawApiConfigForm").addEventListener("submit", (event) => saveRawApiConfigForm(event).catch((error) => showToast(error.message || String(error))));
      if ($("#reloadApiConfigButton")) $("#reloadApiConfigButton").addEventListener("click", () => refreshApiConfig().catch((error) => showToast(error.message || String(error))));
      if ($("#testApiConfigButton")) $("#testApiConfigButton").addEventListener("click", () => runApiTest().catch((error) => showToast(error.message || String(error))));
      if ($("#clearApiKeyButton")) $("#clearApiKeyButton").addEventListener("click", () => clearSavedApiKey().catch((error) => showToast(error.message || String(error))));
      ["#topModelSelect", "#modelInput", "#batchModelInput"].forEach((selId) => {
        const node = $(selId);
        if (node) {
          node.addEventListener("change", () => {
            onModelSelectChanged(selId).catch((err) => showToast(err.message || String(err)));
            updateTextOnlyVisionWarning();
          });
        }
      });
      if ($("#seedLocalModelsBtn")) {
        $("#seedLocalModelsBtn").addEventListener("click", () => seedLocalModels().catch((err) => showToast(err.message || String(err))));
      }
      if ($("#unloadLocalModelsBtn")) {
        $("#unloadLocalModelsBtn").addEventListener("click", () => unloadLocalModels().catch((err) => showToast(err.message || String(err))));
      }
      if ($("#resetBatchFormBtn")) {
        $("#resetBatchFormBtn").addEventListener("click", () => {
          if (typeof window.resetBatchSession === "function") window.resetBatchSession({ keepUploadOpen: true });
        });
      }
    }

    window.resetMarkSession = function () {
      if (state.activeTab === "batch" && typeof window.resetBatchSession === "function") {
        window.resetBatchSession({ keepUploadOpen: true });
        return;
      }
      const form = $("#markForm");
      if (form) form.reset();
      $$(".file-list").forEach((node) => { node.textContent = ""; });
      state.currentSession = null;
      state.previousSession = null;
      state.viewMode = "current";
      state.result = null;
      state.activeHistoryId = null;
      setUploadPaneCollapsed(false);
      updateDropzoneStates();
      renderPersistentSessionBar();
      renderResult(null);
      populateModelSelects();
    };

    async function refreshAll() {
      await Promise.all([refreshStatus(), refreshModels(), refreshApiConfig({ skipModels: true }).then(maybeShowStartupOnboarding), refreshSamples(), refreshHistory()]);
      const deferSecondary = () => { refreshReviews().catch(() => {}); refreshHeuristics().catch(() => {}); refreshFeedback().catch(() => {}); refreshLogs().catch(() => {}); };
      if (typeof requestIdleCallback === "function") requestIdleCallback(deferSecondary, { timeout: 600 });
      else setTimeout(deferSecondary, 250);
    }

    function providerHasConfiguredKey(prov) {
      const cfg = state.apiConfig || (state.status && state.status.ai && state.status.ai.apiConfig) || {};
      const p = String(prov || "").toLowerCase();
      if (p === "local_vlm" || p === "on_device") return true;
      if (p === "gemini") return Boolean(cfg.geminiKeySet || (cfg.provider === "gemini" && cfg.apiKeySet));
      if (p === "kimi") return Boolean(cfg.kimiKeySet || (cfg.provider === "kimi" && cfg.apiKeySet));
      if (p === "deepseek") return Boolean(cfg.deepseekKeySet || (cfg.provider === "deepseek" && cfg.apiKeySet));
      if (p === "vsapi") return Boolean(cfg.codexKeySet || (cfg.provider === "vsapi" && cfg.apiKeySet));
      if (p === cfg.provider) return Boolean(cfg.apiKeySet);
      return Boolean(cfg.providerKeysMasked && cfg.providerKeysMasked[p]);
    }

    function updateTextOnlyVisionWarning() {
      const banner = $("#textOnlyVisionWarningBanner");
      if (!banner) return;
      const spec = resolveChosenModelSpec($("#modelInput"), $("#customModelInput"));
      const isTextOnlyDs = spec.provider === "deepseek" && (spec.modelName.includes("pro") || spec.modelName.includes("reasoner"));
      if (isTextOnlyDs) {
        banner.hidden = false;
        banner.textContent = t("textOnlyVisionWarning");
      } else {
        banner.hidden = true;
        banner.textContent = "";
      }
    }

    function resolveChosenModelSpec(selectEl, customEl) {
      const cfg = state.apiConfig || (state.status && state.status.ai && state.status.ai.apiConfig) || {};
      const rawVal = (selectEl && selectEl.value) || "";
      let chosen = rawVal;
      if (rawVal === "__custom__") {
        chosen = (customEl && customEl.value.trim()) || "";
      }
      if (!chosen || chosen === "api") {
        const prov = cfg.provider || "deepseek";
        const mod = cfg.model || "deepseek-flash";
        return { modelParam: `${prov}:${mod}`, provider: prov, modelName: mod, hasKey: providerHasConfiguredKey(prov) };
      }
      let prov = cfg.provider || "deepseek";
      let mod = chosen;
      if (chosen.includes(":")) {
        const idx = chosen.indexOf(":");
        prov = chosen.slice(0, idx).trim().toLowerCase();
        mod = chosen.slice(idx + 1).trim();
      } else {
        const low = mod.toLowerCase();
        if (low === "qwen3-vl-2b" || low === "glm-ocr-0.9b" || low === "qwen3-vl-4b") prov = "local_vlm";
        else if (low.startsWith("gemini-") || low.startsWith("gemma-")) prov = "gemini";
        else if (low.startsWith("gpt-") || low.startsWith("codex-")) prov = "vsapi";
        else if (low.startsWith("claude-")) prov = "anthropic";
        else if (low.startsWith("deepseek-")) prov = "deepseek";
        else if (low.startsWith("kimi-") || low.startsWith("moonshot-")) prov = "kimi";
      }
      return {
        modelParam: `${prov}:${mod}`,
        provider: prov,
        modelName: mod,
        hasKey: providerHasConfiguredKey(prov),
      };
    }

    function populateModelSelects(preferredId = null) {
      const list = Array.isArray(state.models) ? state.models : [];
      if (!list.length) return;
      const cfg = state.apiConfig || (state.status && state.status.ai && state.status.ai.apiConfig) || {};
      const activeId = preferredId || (list.find((m) => m.active) || {}).id || (cfg.provider && cfg.model ? `${cfg.provider}:${cfg.model}` : list[0].id);

      const modelsSig = `${state.language}|${list.map((m) => `${m.id}:${m.configured ? 1 : 0}:${m.displayName || ""}`).join(",")}`;
      const targets = [
        { sel: $("#topModelSelect"), custom: null, includeCustom: false, compact: true },
        { sel: $("#modelInput"), custom: $("#customModelInput"), includeCustom: true, compact: false },
        { sel: $("#batchModelInput"), custom: $("#batchCustomModelInput"), includeCustom: true, compact: false },
      ];
      const allPopulated = targets.every((tCfg) => !tCfg.sel || tCfg.sel.options.length > 0);
      if (state._lastModelsDomSig === modelsSig && allPopulated) {
        for (const tCfg of targets) {
          const sel = tCfg.sel;
          if (!sel) continue;
          const curVal = sel.value;
          const keepCustom = tCfg.includeCustom && curVal === "__custom__";
          if (!keepCustom) {
            const targetId = list.some((m) => m.id === activeId) ? activeId : (list.some((m) => m.id === curVal) ? curVal : list[0].id);
            if (sel.value !== targetId) sel.value = targetId;
            if (tCfg.custom) tCfg.custom.hidden = true;
          }
        }
        updateTopModelDot();
        return;
      }
      state._lastModelsDomSig = modelsSig;

      const groups = [];
      const byGroup = new Map();
      for (const m of list) {
        const g = m.group || "Available Models";
        if (!byGroup.has(g)) {
          byGroup.set(g, []);
          groups.push(g);
        }
        byGroup.get(g).push(m);
      }

      const buildOptionsHtml = (includeCustom, compactNames) => {
        let html = groups.map((g) => {
          const opts = byGroup.get(g).map((m) => {
            const text = compactNames ? shortModelBadge(m.model || m.id) : (m.displayName || m.id);
            const suffix = (!compactNames && !m.configured)
              ? (state.language === "zh"
                ? (m.provider === "local_vlm" ? " (需下载)" : " (需密钥)")
                : (m.provider === "local_vlm" ? " (download needed)" : " (key needed)"))
              : "";
            return `<option value="${escapeHtml(m.id)}">${escapeHtml(text + suffix)}</option>`;
          }).join("");
          return `<optgroup label="${escapeHtml(translateModelGroup(g))}">${opts}</optgroup>`;
        }).join("");
        if (includeCustom) {
          html += `<option value="__custom__">${escapeHtml(t("customModelOpt"))}</option>`;
        }
        return html;
      };

      for (const tCfg of targets) {
        const sel = tCfg.sel;
        if (!sel) continue;
        const curVal = sel.value;
        const keepCustom = tCfg.includeCustom && curVal === "__custom__";
        sel.innerHTML = buildOptionsHtml(tCfg.includeCustom, tCfg.compact);
        if (keepCustom) {
          sel.value = "__custom__";
          if (tCfg.custom) tCfg.custom.hidden = false;
        } else {
          const targetId = list.some((m) => m.id === activeId) ? activeId : (list.some((m) => m.id === curVal) ? curVal : list[0].id);
          sel.value = targetId;
          if (tCfg.custom) tCfg.custom.hidden = true;
        }
      }
      updateTopModelDot();
    }

    function updateTopModelDot() {
      const dot = $("#statusModelDot");
      if (!dot) return;
      const spec = resolveChosenModelSpec($("#modelInput") || $("#topModelSelect"), $("#customModelInput"));
      dot.className = `dot ${spec.hasKey ? "ok" : "warn"}`;
    }

    async function onModelSelectChanged(sourceSelector) {
      const sel = $(sourceSelector);
      if (!sel) return;
      const customEl = sourceSelector === "#batchModelInput" ? $("#batchCustomModelInput") : $("#customModelInput");
      if (sel.value === "__custom__") {
        if (customEl) {
          customEl.hidden = false;
          customEl.focus();
        }
        return;
      }
      if ($("#customModelInput") && sourceSelector === "#modelInput") $("#customModelInput").hidden = true;
      if ($("#batchCustomModelInput") && sourceSelector === "#batchModelInput") $("#batchCustomModelInput").hidden = true;

      const chosenId = sel.value;
      ["#topModelSelect", "#modelInput", "#batchModelInput"].forEach((id) => {
        const el = $(id);
        if (el && id !== sourceSelector && Array.from(el.options).some((o) => o.value === chosenId)) {
          el.value = chosenId;
        }
      });
      updateTopModelDot();

      const cfg = await api("/api/models/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: chosenId })
      });
      state.apiConfig = cfg;
      renderApiConfigForm(cfg);
      renderApiModeHint();
      renderStatus();
      await refreshModels();
      showToast(state.language === "zh" ? `已切换至 ${shortModelBadge(cfg.model)}` : `Selected ${shortModelBadge(cfg.model)}`);
    }

    async function refreshModels() {
      try {
        const list = await api("/api/models");
        if (!Array.isArray(list) || !list.length) return;
        state.models = list;
        populateModelSelects();
      } catch (_err) {
        // Keep fallback options if /api/models unavailable
      }
    }

    async function refreshSamples() {
      try {
        state.samples = await api("/api/samples");
        const sel = $("#sampleSelector");
        if (sel) {
          sel.innerHTML = state.samples.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.title)}</option>`).join("");
        }
      } catch (_err) {
        // Ignore if samples endpoint unavailable
      }
    }
