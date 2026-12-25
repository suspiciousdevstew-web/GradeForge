// GradeForge v7.0.0 — Classic Jobs, Polling, API Settings, Batch, Rules & Native Export

    function collectPrecisionOptions({ forBatch = false } = {}) {
      const activeFmt = (forBatch && $("#batchWorkFormatSelect") && $("#batchWorkFormatSelect").value)
        || ($("#workFormatSelect") && $("#workFormatSelect").value)
        || ($("#precExamBoard") && $("#precExamBoard").value)
        || "auto";
      const extraNotes = ($("#manualFeedbackInput") && $("#manualFeedbackInput").value)
        || ($("#precInstructions") && $("#precInstructions").value)
        || "";
      const onDevOnly = $("#precOnDeviceOnlyOcr") ? Boolean($("#precOnDeviceOnlyOcr").checked) : false;
      return {
        reasoningEffort: ($("#precReasoningEffort") && $("#precReasoningEffort").value) || "medium",
        microModerationMode: "auto_uncertain",
        examBoard: activeFmt,
        strictness: ($("#precStrictness") && $("#precStrictness").value) || "strict_exam_board",
        markGranularity: Number(($("#precGranularity") && $("#precGranularity").value) || 0.5),
        numericTolerancePercent: Number(($("#precTolerance") && $("#precTolerance").value) || 1.0),
        enableDoublePassModeration: $("#precDoublePass") ? $("#precDoublePass").checked : false,
        enforceUnitsAndSigFigs: $("#precUnits") ? $("#precUnits").checked : true,
        allowErrorCarriedForward: $("#precEcf") ? $("#precEcf").checked : true,
        penalizeContradictions: $("#precContradictions") ? $("#precContradictions").checked : true,
        enforceCommandWords: $("#precCommandWords") ? $("#precCommandWords").checked : true,
        multimodalPageGrading: $("#precMultimodal") ? $("#precMultimodal").checked : true,
        onDeviceOnlyOcr: onDevOnly,
        sendImagesToCloudAi: !onDevOnly,
        hybridEscalationMode: ($("#precHybridEscalation") && $("#precHybridEscalation").value) || "offline_only",
        enableHybridLocalVisuals: true,
        enableLocalGraphCv: true,
        enableSympyVerification: true,
        examinerInstructions: extraNotes
      };
    }

    async function applySavedApiConfigState(cfg) {
      state.apiConfig = cfg;
      renderApiConfigForm(cfg);
      await refreshModels();
      if (typeof populateModelSelects === "function" && cfg && cfg.provider && cfg.model) {
        populateModelSelects(`${cfg.provider}:${cfg.model}`);
      }
      renderApiModeHint();
      renderStatus();
    }

    async function syncCcSwitchConfig() {
      const cfg = await api("/api/api-config/sync-cc-switch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({})
      });
      await applySavedApiConfigState(cfg);
      showToast(`Synced ${cfg.model}`);
    }

    async function runSelectedSample(overrideId = null) {
      const sampleId = overrideId || ($("#sampleSelector") && $("#sampleSelector").value) || (state.samples[0] && state.samples[0].id);
      if (!sampleId) return;
      const btn = $("#runSampleButton");
      if (btn) btn.disabled = true;
      const spec = resolveChosenModelSpec($("#modelInput"), $("#customModelInput"));
      if (!spec.hasKey) {
        if (btn) btn.disabled = false;
        showToast(t("apiMissingHint"));
        return;
      }
      const sampleMeta = state.samples.find((s) => s.id === sampleId);
      const samplePaperTitle = (sampleMeta && sampleMeta.paperTitle) || "Sample Assessment";
      const isBatchSample = Boolean(sampleMeta && sampleMeta.mode === "batch");

      activateTab(isBatchSample ? "batch" : "mark");
      startJobProgress({
        kind: isBatchSample ? "batch" : "single",
        stage: t("processing"),
        pct: 14,
        ceiling: 90,
        title: isBatchSample ? samplePaperTitle : `Alex Rivera — ${samplePaperTitle}`
      });
      try {
        const data = await api(`/api/samples/${encodeURIComponent(sampleId)}/run`, {
          method: "POST",
          timeoutMs: 0,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            model: spec.modelParam,
            studentName: "Alex Rivera",
            paperTitle: samplePaperTitle,
            saveHistory: true,
            precisionOptions: collectPrecisionOptions()
          })
        });
        await Promise.all([refreshHistory(), refreshStatus()]);
        await finishJobProgress();
        if (data.mode === "batch" && data.batch) {
          state.batchResult = data.batch;
          renderBatchResult(data.batch);
        } else if (data.result) {
          const histId = (data.result.audit && data.result.audit.historyId) || null;
          state.currentSession = {
            result: data.result,
            studentName: "Alex Rivera",
            paperTitle: samplePaperTitle,
            subject: data.result.subject || "General",
            historyId: histId
          };
          state.previousSession = null;
          state.viewMode = "current";
          state.result = data.result;
          state.activeHistoryId = histId;
          state.selectedQuestion = "ALL";
          state.selectedDocIndex = 0;
          state.expandedQuestions = new Set();
          state.summaryExpanded = false;
          state.pendingInitialWorkbenchAlign = true;
          state.userScrolledWorkbench = false;
          if ($("#paperTitleInput")) $("#paperTitleInput").value = samplePaperTitle;
          if ($("#studentNameInput")) $("#studentNameInput").value = "Alex Rivera";
          if (!state.prefs || state.prefs.autoCollapseSidebar !== false) {
            setUploadPaneCollapsed(true, { animate: true });
          }
          renderResult(data.result, { animateEntrance: true });
          renderPersistentSessionBar();
        }
      } catch (err) {
        stopJobProgress();
        presentError(err);
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function downloadSelectedSample() {
      const sel = $("#sampleSelector");
      const sampleId = sel && sel.value;
      if (!sampleId) return;
      try {
        const resp = await fetch(`/api/samples/${encodeURIComponent(sampleId)}/download`, {
          credentials: "same-origin",
          headers: authHeaders()
        });
        if (resp.status === 401) openAuthTokenModal();
        if (!resp.ok) {
          const err = await readJsonResponse(resp);
          throw new Error(err.detail || t("reportExportFailed"));
        }
        await triggerBlobDownload(await resp.blob(), `${sampleId}.zip`);
      } catch (error) {
        showToast(error.message || String(error));
      }
    }

    async function checkUpdates() {
      const out = $("#updateStatusOutput");
      if (out) out.textContent = t("loading");
      const info = await api("/api/update-check");
      const txt = info.message || `v${info.currentVersion}`;
      if (out) out.textContent = txt;
      showToast(txt);
    }

    async function refreshStatus() {
      try {
        state.status = await api("/api/status");
        if (state.status && state.status.ai && state.status.ai.apiConfig) {
          state.apiConfig = state.status.ai.apiConfig;
          renderApiModeHint();
        }
        renderStatus();
      } catch (_error) {
        const strip = $("#statusStrip");
        if (strip) strip.innerHTML = `<span>${t("backendOffline")}</span>`;
      }
    }

    async function refreshApiConfig({ skipModels = false } = {}) {
      const cfg = await api("/api/api-config");
      state.apiConfig = cfg;
      renderApiConfigForm(cfg);
      renderApiModeHint();
      renderStatus();
      if (!skipModels) refreshModels().catch(() => {});
    }

    async function refreshHistory() {
      let rows;
      try {
        rows = await api("/api/history?summary=1");
      } catch (_err) {
        rows = await api("/api/history");
      }
      if (!Array.isArray(rows)) rows = [];
      state.history = rows.map((r) => {
        const cached = r && r.id ? state.historyCache.get(r.id) : null;
        const awarded = Number(r.awardedMarks ?? r.totalAwarded ?? (cached ? (cached.awardedMarks ?? cached.totalAwarded) : 0) ?? 0);
        if (cached) {
          return Object.assign({}, cached, {
            studentName: r.studentName ?? cached.studentName,
            paperTitle: r.paperTitle ?? cached.paperTitle,
            subject: r.subject ?? cached.subject,
            awardedMarks: awarded,
            totalAwarded: awarded,
            maxMarks: r.maxMarks ?? cached.maxMarks,
            breakdown: Array.isArray(r.breakdown) ? r.breakdown : cached.breakdown
          });
        }
        return Object.assign({}, r, { awardedMarks: awarded, totalAwarded: awarded });
      });
      renderHistory();
    }

    async function refreshHeuristics() {
      try {
        state.heuristics = await api("/api/heuristics");
        renderHeuristics();
      } catch (_err) { /* optional */ }
    }

    async function refreshFeedback() {
      try {
        state.feedback = await api("/api/feedback");
        renderFeedback();
      } catch (_err) { /* optional */ }
    }

    async function refreshReviews() {
      try {
        state.reviews = await api("/api/reviews");
        if (typeof renderReviews === "function") renderReviews();
      } catch (_err) { /* optional */ }
    }

    async function refreshLogs() {
      const el = $("#logOutput");
      if (!el) return;
      try {
        const response = await fetch("/api/logs", {
          credentials: "same-origin",
          headers: authHeaders()
        });
        if (response.status === 401) {
          openAuthTokenModal();
          return;
        }
        el.textContent = await response.text();
        if (typeof ScrollDockController !== "undefined") {
          ScrollDockController.invalidate();
          ScrollDockController.syncListeners();
        }
      } catch (error) {
        el.textContent = String(error.message || error);
      }
    }

    async function startMarking(event) {
      event.preventDefault();
      const form = event.currentTarget;
      const button = $("#markButton");
      const formData = new FormData(form);
      const spec = resolveChosenModelSpec($("#modelInput"), $("#customModelInput"));
      if (!spec.modelName) {
        showToast(t("selectEngineToast"));
        return;
      }
      if (!String(formData.get("maxMarks") || "").trim()) {
        formData.set("maxMarks", "auto");
      }
      formData.set("model", spec.modelParam);
      formData.set("precisionOptions", JSON.stringify(collectPrecisionOptions()));
      const studentFiles = $("#studentPaper").files;
      if (!studentFiles.length) {
        showToast(t("requiredFiles"));
        return;
      }
      if (!spec.hasKey) {
        showToast(t("apiMissingHint"));
        return;
      }

      if (button) button.disabled = true;
      const submittedStudent = ($("#studentNameInput") && $("#studentNameInput").value) || "Student";
      const submittedPaper = ($("#paperTitleInput") && $("#paperTitleInput").value) || "Assessment";
      const submittedSubject = ($("#subjectInput") && $("#subjectInput").value) || "General";
      state.previousSession = null;
      state.viewMode = "current";
      state.currentSession = null;
      state.result = null;
      state.activeHistoryId = null;
      state.selectedQuestion = "ALL";
      state.selectedDocIndex = 0;
      renderResult(null);

      startJobProgress({
        kind: "single",
        stage: t("uploading"),
        pct: 6,
        ceiling: 24,
        title: `${submittedStudent} — ${submittedPaper}`
      });

      try {
        const response = await fetch("/api/mark-paper", {
          method: "POST",
          credentials: "same-origin",
          headers: authHeaders(),
          body: formData
        });
        if (response.status === 401) openAuthTokenModal();
        const data = await readJsonResponse(response);
        await pollJob(data.jobId, { studentName: submittedStudent, paperTitle: submittedPaper, subject: submittedSubject });
      } catch (error) {
        stopJobProgress();
        presentError(error, { retry: () => { const f = $("#markForm"); if (f && f.requestSubmit) f.requestSubmit(); } });
      } finally {
        if (button) button.disabled = false;
      }
    }

    async function pollJob(jobId, meta = {}) {
      let lastPct = 12;
      let job;
      try {
        job = await pollJobUntilDone(jobId, "polling", (j, flag) => {
          if (flag && flag.reconnecting) {
            updateJobProgress({ kind: "single", stage: errCopy("reconnecting"), pct: lastPct });
          } else if (j) {
            lastPct = Number(j.progress || 12);
            updateJobProgress({ kind: "single", stage: j.stage || j.status, pct: lastPct });
          }
        });
      } catch (e) {
        stopJobProgress();
        throw e;
      }
      const histId = (job.result && job.result.audit && job.result.audit.historyId) || null;
      state.currentSession = {
        result: job.result,
        studentName: meta.studentName || job.studentName || "Student",
        paperTitle: meta.paperTitle || job.paperTitle || "Assessment",
        subject: meta.subject || (job.result && job.result.subject) || "General",
        historyId: histId
      };
      await Promise.all([refreshHistory(), refreshStatus()]);
      await finishJobProgress();
      if (state.viewMode === "current") {
        state.result = job.result;
        state.activeHistoryId = histId;
        state.expandedQuestions = new Set();
        state.summaryExpanded = false;
        state.pendingInitialWorkbenchAlign = true;
        state.userScrolledWorkbench = false;
        if (!state.prefs || state.prefs.autoCollapseSidebar !== false) {
          setUploadPaneCollapsed(true, { animate: true });
        }
        renderResult(job.result, { animateEntrance: true });
      } else {
        showToast(t("markingCompleteBgToast"));
      }
      renderPersistentSessionBar();
      return job.result;
    }

    async function startBatchMarking(event) {
      event.preventDefault();
      const form = event.currentTarget;
      const btn = $("#batchMarkButton");
      if (!$("#batchStudentPapers").files.length) {
        showToast(t("requiredFiles"));
        return;
      }
      const batchSpec = resolveChosenModelSpec($("#batchModelInput"), $("#batchCustomModelInput"));
      if (!batchSpec.hasKey) {
        showToast(t("apiMissingHint"));
        return;
      }
      if (btn) btn.disabled = true;
      startJobProgress({ kind: "batch", stage: t("uploading"), pct: 6, ceiling: 20, title: "Class Batch" });
      try {
        const formData = new FormData(form);
        if (!String(formData.get("maxMarks") || "").trim()) {
          formData.set("maxMarks", "auto");
        }
        formData.set("model", batchSpec.modelParam);
        formData.set("precisionOptions", JSON.stringify(collectPrecisionOptions({ forBatch: true })));
        const resp = await fetch("/api/batch-mark", {
          method: "POST",
          credentials: "same-origin",
          headers: authHeaders(),
          body: formData
        });
        if (resp.status === 401) openAuthTokenModal();
        const data = await readJsonResponse(resp);
        await pollBatchJob(data.jobId);
      } catch (error) {
        stopJobProgress();
        presentError(error, { retry: () => { if (form && form.requestSubmit) form.requestSubmit(); } });
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function pollBatchJob(jobId) {
      let lastPct = 12;
      let job;
      try {
        job = await pollJobUntilDone(jobId, "batchPolling", (j, flag) => {
          if (flag && flag.reconnecting) {
            updateJobProgress({ kind: "batch", stage: errCopy("reconnecting"), pct: lastPct });
          } else if (j) {
            lastPct = Number(j.progress || 12);
            updateJobProgress({ kind: "batch", stage: j.stage || j.status, pct: lastPct });
          }
        });
      } catch (e) {
        stopJobProgress();
        throw e;
      }
      await finishJobProgress();
      state.batchResult = job.batch;
      if (!state.prefs || state.prefs.autoCollapseSidebar !== false) {
        setBatchUploadCollapsed(true);
      }
      renderBatchResult(job.batch);
      await refreshHistory();
      await refreshStatus();
      renderPersistentSessionBar();
      return job.batch;
    }

    function setBatchUploadCollapsed(collapsed) {
      state.batchUploadCollapsed = Boolean(collapsed);
      const uploadPanel = $("#batchUploadPanel");
      if (uploadPanel) uploadPanel.hidden = state.batchUploadCollapsed;
      const toggleBtn = $("#toggleBatchUploadBtn");
      if (toggleBtn) {
        toggleBtn.classList.toggle("is-switched-on", !state.batchUploadCollapsed);
        toggleBtn.setAttribute("aria-pressed", String(!state.batchUploadCollapsed));
        toggleBtn.textContent = state.batchUploadCollapsed ? t("showBatchUpload") : t("hideBatchUpload");
      }
      if (typeof ScrollDockController !== "undefined") {
        ScrollDockController.invalidate();
        ScrollDockController.syncListeners();
      }
    }

    function ensureBatchPanelDelegation(panel) {
      if (!panel || panel.dataset.delegatedBound === "1") return;
      panel.dataset.delegatedBound = "1";
      panel.addEventListener("click", (e) => {
        const target = e.target instanceof Element ? e.target : null;
        if (!target) return;
        if (target.closest("#toggleBatchUploadBtn")) {
          setBatchUploadCollapsed(!state.batchUploadCollapsed);
          if (!state.batchUploadCollapsed) window.scrollTo({ top: 0, behavior: "smooth" });
          return;
        }
        if (target.closest("#newBatchSessionBtn")) {
          if (typeof window.resetBatchSession === "function") window.resetBatchSession({ keepUploadOpen: true });
          return;
        }
        if (target.closest("#closeBatchResultBtn")) {
          state.batchResult = null;
          setBatchUploadCollapsed(false);
          renderBatchResult(null);
          renderPersistentSessionBar();
          window.scrollTo({ top: 0, behavior: "smooth" });
          return;
        }
        const csvBtn = target.closest("#batchExportCsvBtn");
        if (csvBtn && state.batchResult) {
          exportBatchBundle(state.batchResult, "csv", csvBtn);
          return;
        }
        const zipBtn = target.closest("#batchExportZipBtn");
        if (zipBtn && state.batchResult) {
          exportBatchBundle(state.batchResult, "zip", zipBtn);
          return;
        }
        const openBtn = target.closest("[data-open-batch-idx]");
        if (openBtn && state.batchResult) {
          const students = Array.isArray(state.batchResult.students) ? state.batchResult.students : [];
          const item = students[Number(openBtn.dataset.openBatchIdx)];
          if (!item || !item.result) return;
          const histId = (item.result.audit && item.result.audit.historyId) || null;
          const studentLabel = item.studentName || "Student";
          const paperLabel = state.batchResult.paperTitle || "Batch Assessment";
          state.currentSession = {
            result: item.result,
            studentName: studentLabel,
            paperTitle: paperLabel,
            subject: item.result.subject || state.batchResult.subject || "General",
            historyId: histId
          };
          state.previousSession = null;
          state.viewMode = "current";
          state.result = item.result;
          state.activeHistoryId = histId;
          state.selectedQuestion = "ALL";
          state.selectedDocIndex = 0;
          state.expandedQuestions = new Set();
          state.summaryExpanded = false;
          state.pendingInitialWorkbenchAlign = true;
          state.userScrolledWorkbench = false;
          if ($("#studentNameInput")) $("#studentNameInput").value = studentLabel;
          if ($("#paperTitleInput")) $("#paperTitleInput").value = paperLabel;
          setUploadPaneCollapsed(true);
          activateTab("mark");
          renderResult(state.result, { animateEntrance: true });
          renderPersistentSessionBar();
          window.scrollTo({ top: 0, behavior: "smooth" });
        }
      });
    }

    function renderBatchResult(batch) {
      const panel = $("#batchResultPanel");
      if (!panel) return;
      ensureBatchPanelDelegation(panel);
      if (!batch) {
        panel.innerHTML = `
          <div class="panel markings-dock" data-scroll-dock>
            <div class="panel-body">
              <div class="markings-scroll-pane" data-scroll-inner>
                <div class="empty">
                  ${SVG.emptyBatch}
                  <div class="empty-title">${t("batchReadyTitle")}</div>
                  <div class="empty-sub">${t("batchReadySub")}</div>
                </div>
              </div>
            </div>
          </div>
        `;
        return;
      }
      const sum = batch.summary || {};
      const students = Array.isArray(batch.students) ? batch.students : [];
      const rowsHtml = students.map((st, idx) => {
        const stCol = computeStatusColor(st.totalAwarded, st.maxMarks);
        return `
          <tr class="batch-student-row">
            <td><strong>${escapeHtml(st.studentName || `Student ${idx + 1}`)}</strong><div class="small muted">${escapeHtml((st.fileNames || []).join(", "))}</div></td>
            <td class="mono strong">${number(st.totalAwarded)} / ${number(st.maxMarks)} (${Math.round(st.percentage || 0)}%)</td>
            <td><span class="status-chip st-${stCol}">${escapeHtml(st.gradeBand || "-")}</span></td>
            <td>${st.result ? `<button class="secondary" type="button" data-open-batch-idx="${idx}">${escapeHtml(t("inspectPaperBtn"))}</button>` : `<span class="small muted">${escapeHtml(st.error || t("error"))}</span>`}</td>
          </tr>
        `;
      }).join("");

      panel.innerHTML = `
        <div class="panel markings-dock" data-scroll-dock>
          <div class="panel-header">
            <div>
              <h2 class="panel-title">${escapeHtml(batch.paperTitle || t("classSummary"))}</h2>
              <div class="small muted">${escapeHtml(translateSubject(batch.subject || "General"))} · ${students.length} ${escapeHtml(t("scriptsCountUnit"))}</div>
            </div>
            <div class="actions">
              <button class="secondary ${!state.batchUploadCollapsed ? "is-switched-on" : ""}" type="button" id="toggleBatchUploadBtn" aria-pressed="${!state.batchUploadCollapsed ? "true" : "false"}" style="min-height:30px;padding:0 11px;font-size:12px;">${escapeHtml(state.batchUploadCollapsed ? t("showBatchUpload") : t("hideBatchUpload"))}</button>
              <button class="secondary" type="button" id="newBatchSessionBtn" style="min-height:30px;padding:0 11px;font-size:12px;">${escapeHtml(t("newBatchBtn"))}</button>
              <button class="secondary" type="button" id="batchExportCsvBtn" style="min-height:30px;padding:0 11px;font-size:12px;">${escapeHtml(t("exportCsv"))}</button>
              <button class="secondary" type="button" id="batchExportZipBtn" style="min-height:30px;padding:0 11px;font-size:12px;">${escapeHtml(t("exportAllZip"))}</button>
              <button class="apple-close-circle" type="button" id="closeBatchResultBtn" title="${escapeHtml(t("closeBatchAria"))}" aria-label="${escapeHtml(t("closeBatchAria"))}">${SVG.xmark}</button>
            </div>
          </div>
          <div class="panel-body">
            <div class="kpi-grid">
              <div class="kpi-card"><div class="micro-label">${t("studentsCount")}</div><div class="kpi-val">${Number(sum.completedCount || 0)}/${Number(sum.studentCount || 0)}</div></div>
              <div class="kpi-card"><div class="micro-label">${t("classMean")}</div><div class="kpi-val">${number(sum.meanMarks)} / ${number(sum.maxMarks)}</div></div>
              <div class="kpi-card"><div class="micro-label">${t("classMedian")}</div><div class="kpi-val">${number(sum.medianMarks)}</div></div>
              <div class="kpi-card"><div class="micro-label">${t("passRate")}</div><div class="kpi-val">${Math.round(sum.passRate || 0)}%</div></div>
            </div>
            <details class="adv-details batch-insights-details">
              <summary>${escapeHtml(t("classInsights"))}</summary>
              <div class="small muted" style="margin:4px 0 10px;">${escapeHtml(t("classInsightsSub"))}</div>
              ${renderBatchInsights(sum)}
            </details>
            <div class="markings-scroll-pane qa-table-wrap" data-scroll-inner>
              <table class="qa-explain-table">
                <thead><tr><th>${escapeHtml(t("studentCol"))}</th><th>${escapeHtml(t("scoreLabel"))}</th><th>${escapeHtml(t("gradeCol"))}</th><th>${escapeHtml(t("actionCol"))}</th></tr></thead>
                <tbody>${rowsHtml}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;

      if (typeof ScrollDockController !== "undefined") {
        ScrollDockController.invalidate();
        ScrollDockController.syncListeners();
      }
    }

    function renderBatchInsights(summary) {
      const qStats = Array.isArray(summary && summary.questionStats) ? summary.questionStats : [];
      const pointStats = Array.isArray(summary && summary.pointStats) ? summary.pointStats : [];
      if (!qStats.length && !pointStats.length) return `<div class="empty" style="min-height:80px;padding:10px 4px;"><div class="empty-sub">${escapeHtml(t("noClassInsights"))}</div></div>`;
      const qRows = qStats.slice().sort((a, b) => Number(a.averagePercentage || 0) - Number(b.averagePercentage || 0)).slice(0, 8).map((item) => `
        <div class="review-insight-row"><span class="strong">Q${escapeHtml(item.questionNumber)}</span><span class="mono">${Math.round(Number(item.averagePercentage || 0))}%</span><span class="small muted">${Number(item.zeroMarksCount || 0)} zero · ${Number(item.fullMarksCount || 0)} full</span></div>`).join("");
      const pRows = pointStats.slice(0, 5).map((item) => {
        const label = item.markCode || item.pointId || "P";
        const req = String(item.requirement || "").slice(0, 120);
        return `<div class="review-insight-row"><span class="badge-mini mono">Q${escapeHtml(item.questionNumber)} · ${escapeHtml(label)}</span><span class="small" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(req)}</span><span class="small muted">${Number(item.missedCount || 0)} ${escapeHtml(t("missedBy"))}</span></div>`;
      }).join("");
      return `<div class="batch-insights-grid"><div><div class="micro-label" style="margin-bottom:6px;">${escapeHtml(t("itemAnalysis"))}</div>${qRows}</div><div><div class="micro-label" style="margin-bottom:6px;">${escapeHtml(t("missingPrefix"))}</div>${pRows || `<div class="small muted">${escapeHtml(t("noClassInsights"))}</div>`}</div></div>`;
    }

    async function exportBatchBundle(batch, kind = "csv", btn = null) {
      if (!batch) return;
      if (btn) btn.disabled = true;
      const isZip = kind === "zip";
      const endpoint = isZip ? "/api/batch-export/zip" : "/api/batch-export/csv";
      const fallbackName = isZip ? "GradeForge_Class_Reports.zip" : "GradeForge_Class_Summary.csv";
      const langEl = $("#batchLanguageInput") || $("#batchReportLanguageInput");
      const reportLanguage = (langEl && langEl.value) || state.language || "auto";
      try {
        const resp = await fetch(endpoint, {
          method: "POST",
          credentials: "same-origin",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify(isZip ? { batch, format: "both", reportLanguage } : { batch })
        });
        if (resp.status === 401) openAuthTokenModal();
        if (!resp.ok) {
          await readJsonResponse(resp);
        }
        const filename = parseDispositionFilename(resp, fallbackName);
        await triggerBlobDownload(await resp.blob(), filename);
      } catch (error) {
        showToast(error.message || String(error));
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function learnHeuristics(event) {
      event.preventDefault();
      const input = $("#teacherPaper");
      if (!input || !input.files || !input.files.length) {
        showToast(t("teacherFilesRequired"));
        return;
      }
      const btn = $("#learnButton");
      if (btn) btn.disabled = true;
      try {
        const fd = new FormData(event.currentTarget);
        const resp = await fetch("/api/extract-heuristics", {
          method: "POST",
          credentials: "same-origin",
          headers: authHeaders(),
          body: fd
        });
        if (resp.status === 401) openAuthTokenModal();
        const data = await readJsonResponse(resp);
        await refreshHeuristics();
        const savedList = data.heuristics || data.added || [];
        showToast(`${savedList.length} ${t("rulesSaved")}`);
      } catch (error) {
        showToast(error.message || String(error));
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function saveManualHeuristic(event) {
      event.preventDefault();
      const fd = new FormData(event.currentTarget);
      const payload = Object.fromEntries(fd.entries());
      await api("/api/heuristics", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      event.currentTarget.reset();
      await refreshHeuristics();
      showToast(t("ruleSaved"));
    }

    async function clearHistory() {
      await api("/api/history", { method: "DELETE" });
      if (state.historyCache) state.historyCache.clear();
      state.activeHistoryId = null;
      state._lastHistoryDomSig = "";
      state._lastReviewsDomSig = "";
      await Promise.all([refreshHistory(), refreshReviews(), refreshStatus()]);
    }

    async function clearHeuristics() {
      await api("/api/heuristics", { method: "DELETE" });
      await refreshHeuristics();
    }

    async function deleteFeedback(id) {
      await api(`/api/feedback/${encodeURIComponent(id)}`, { method: "DELETE" });
      await refreshFeedback();
    }

    async function clearFeedback() {
      await api("/api/feedback", { method: "DELETE" });
      await refreshFeedback();
    }

    async function deleteHeuristic(id) {
      await api(`/api/heuristics/${encodeURIComponent(id)}`, { method: "DELETE" });
      await refreshHeuristics();
    }

    async function deleteHistoryItem(id) {
      await api(`/api/history/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (state.historyCache) state.historyCache.delete(id);
      if (state.activeHistoryId === id) state.activeHistoryId = null;
      state._lastHistoryDomSig = "";
      state._lastReviewsDomSig = "";
      await Promise.all([refreshHistory(), refreshReviews(), refreshStatus()]);
    }

    function shortModelBadge(modelId) {
      const m = String(modelId || "");
      const map = {
        "qwen3-vl-2b": "Offline Qwen3-VL 2B",
        "glm-ocr-0.9b": "Offline GLM-OCR 0.9B",
        "qwen3-vl-4b": "Offline Qwen3-VL 4B",
        "chem-visual-ocr-v4.6": "On-Device Scanner v4.6",
        "gemini-3.8-flash": "Hybrid + Gemini 3.8 Flash",
        "gemini-4-hydrogen": "Hybrid + Gemini 4 Hydrogen",
        "gemini-4-neon": "Hybrid + Gemini 4 Neon",
        "gemini-4-carbon": "Hybrid + Gemini 4 Carbon",
        "gemini-3.7-flash": "Hybrid + Gemini 3.7 Flash",
        "gemini-3.5-flash": "Hybrid + Gemini 3.5 Flash",
        "gemini-3.5-flash-lite": "Hybrid + Gemini 3.5 Lite",
        "gemini-3.1-flash-lite": "Hybrid + Gemini 3.1 Lite",
        "gemini-3.6-flash": "Hybrid + Gemini 3.6 Flash",
        "gemma-4-31b-it": "Hybrid + Gemma 4 31B",
        "gemma-4-26b-a4b-it": "Hybrid + Gemma 4 26B",
        "kimi-k3.1-pro": "Hybrid + Kimi K3.1 Pro",
        "kimi-k3.1-pro-highspeed": "Hybrid + Kimi K3.1 HS",
        "kimi-k3": "Hybrid + Kimi K3",
        "kimi-k2.7-code": "Hybrid + Kimi K2.7 Code",
        "kimi-k2.7-code-highspeed": "Hybrid + Kimi K2.7 Code HS",
        "kimi-k2.6": "Hybrid + Kimi K2.6",
        "deepseek-flash": "Hybrid + DeepSeek 4.1 Flash",
        "deepseek-v4.1-flash": "Hybrid + DeepSeek 4.1 Flash",
        "deepseek-v4-pro": "Hybrid + DeepSeek V4 Pro",
        "deepseek-reasoner": "Hybrid + DeepSeek R1",
        "deepseek-chat": "Hybrid + DeepSeek Chat",
        "gpt-5.3-codex-spark": "GPT-5.3 Codex Spark",
        "gpt-5.4": "GPT-5.4",
        "gpt-5.4-mini": "GPT-5.4 Mini",
        "gpt-5.6": "GPT-5.6",
        "gpt-5.6-luna": "GPT-5.6 Luna",
        "gpt-5.6-sol": "GPT-5.6 Sol",
        "gpt-5.6-terra": "GPT-5.6 Terra",
        "gpt-6-astra": "GPT-6 Astra",
        "gpt-6-luna": "GPT-6 Luna",
        "gpt-6-sol": "GPT-6 Sol",
        "gpt-6.1-sol": "GPT-6.1 Sol",
        "gpt-6.1-terra": "GPT-6.1 Terra",
        "gpt-6.2-astra": "GPT-6.2 Astra",
        "gpt-6.2-sol": "GPT-6.2 Sol",
        "gpt-6.3-astra": "GPT-6.3 Astra",
      };
      const baseLabel = map[m] || m || t("engineLabel");
      if (state.language !== "zh") return baseLabel;
      return baseLabel
        .replace(/^Offline\s+/, "离线 · ")
        .replace(/^On-Device Scanner/, "纯本地扫描引擎")
        .replace(/^Hybrid \+\s+/, "混合视觉 · ");
    }

    function renderStatus() {
      const status = state.status;
      if (!status) return;
      const cfg = state.apiConfig || (status.ai && status.ai.apiConfig) || {};
      if (state.models && state.models.length) {
        populateModelSelects();
      } else if ($("#topModelSelect") && cfg.provider && cfg.model) {
        const id = `${cfg.provider}:${cfg.model}`;
        if (Array.from($("#topModelSelect").options).some((o) => o.value === id)) {
          $("#topModelSelect").value = id;
        }
      }
      updateTopModelDot();

      const diag = $("#diagnosticsGrid");
      if (diag) {
        const counts = status.counts || {};
        const rr = status.runtimeReadiness || {};
        const ocr = status.ocr || {};
        const ocrEngines = [
          (rr.appleVision && rr.appleVision.available) || ocr.appleVisionAvailable ? "Vision" : "",
          rr.rapidOcrOnnx && rr.rapidOcrOnnx.available ? "RapidOCR" : "",
          (rr.tesseractOcr && rr.tesseractOcr.available) || ocr.tesseractAvailable ? "Tesseract" : ""
        ].filter(Boolean).join(" · ") || "Unavailable";
        const mathReady = Boolean(rr.pdfAndMathEngines && rr.pdfAndMathEngines.sympyAvailable && rr.pdfAndMathEngines.pymupdfAvailable);
        const sysHealthy = Boolean(rr.sslCaBundle && rr.sslCaBundle.ok && rr.databaseHealth && rr.databaseHealth.ok);
        const diagSig = `${state.language}|${status.version || "7.0.0"}|${cfg.provider || "deepseek"}:${cfg.model || "deepseek-flash"}|${Number(counts.history || 0)}|${Number(counts.heuristics || 0)}|${ocrEngines}|${mathReady}|${sysHealthy}`;
        if (state._lastDiagSig !== diagSig || diag.childElementCount === 0) {
          state._lastDiagSig = diagSig;
          diag.innerHTML = `
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagVersion"))}</div><div class="kpi-val">${escapeHtml(status.version || "7.0.0")}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagActiveEngine"))}</div><div class="strong" style="margin-top:4px;">${escapeHtml(`${cfg.provider || "deepseek"}:${cfg.model || "deepseek-flash"}`)}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagSavedHistory"))}</div><div class="kpi-val">${Number(counts.history || 0)}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagStoredRules"))}</div><div class="kpi-val">${Number(counts.heuristics || 0)}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagOcrEngines"))}</div><div class="strong" style="margin-top:4px;font-size:12.5px;">${escapeHtml(ocrEngines)}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagMathPdf"))}</div><div class="strong" style="margin-top:4px;color:${mathReady ? "var(--green)" : "var(--amber)"};font-size:12.5px;">${escapeHtml(mathReady ? t("diagReady") : t("diagCheck"))}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("diagTlsDb"))}</div><div class="strong" style="margin-top:4px;color:${sysHealthy ? "var(--green)" : "var(--amber)"};font-size:12.5px;">${escapeHtml(sysHealthy ? t("diagHealthy") : t("diagCheck"))}</div></div>
          `;
        }
      }
    }

    function updateModelSuggestions(provider) {
      const listEl = $("#apiModelSuggestions");
      const cfg = state.apiConfig || {};
      if (!listEl) return;
      const items = provider === "local_vlm"
        ? (cfg.localModelSuggestions || [])
        : (provider === "gemini"
            ? (cfg.geminiModelSuggestions || [])
            : (provider === "kimi"
                ? (cfg.kimiModelSuggestions || [])
                : (provider === "deepseek" ? (cfg.deepseekModelSuggestions || []) : (cfg.modelSuggestions || []))));
      listEl.replaceChildren();
      if (items.length) {
        listEl.innerHTML = items
          .map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.label || item.id)}</option>`)
          .join("");
      }
    }

    function resetApiKeyField() {
      const input = $("#apiKeyInput");
      input.value = "";
      input.type = "password";
      $("#toggleApiKeyButton").textContent = t("show");
      $("#apiTestOutput").textContent = "";
    }

    function updateProviderFields(provider, model) {
      resetApiKeyField();
      const cfg = state.apiConfig || {};
      const offline = provider === "local_vlm";
      const saved = (provider === cfg.provider && cfg.apiKeyMasked)
        || cfg.providerKeysMasked?.[provider] || (provider === "vsapi" && cfg.codexKeyMasked);
      $("#apiKeyInput").placeholder = saved || "sk-...";
      $("#apiKeyInput").disabled = offline;
      $("#apiKeyRow").hidden = offline;
      $("#clearApiKeyButton").hidden = offline || !saved;
      $("#syncCcSwitchConfigButton").hidden = provider !== "vsapi";
      const ready = offline ? Boolean(cfg.localModels?.models?.some(m => m.id === model && m.ready)) : Boolean(saved);
      const badge = offline ? (ready ? t("onDeviceReady") : t("downloadNeeded")) : (ready ? t("keyStored") : t("apiKeyReqBadge"));
      $("#apiConfigBadge").innerHTML = `<span class="dot ${ready ? "ok" : "warn"}"></span>${escapeHtml(badge)}`;
      updateModelSuggestions(provider);
    }

    function applyProviderPreset(provider) {
      const preset = state.apiConfig?.presets?.[provider];
      if (!preset) {
        resetApiKeyField();
        return;
      }
      $("#apiBaseUrlInput").value = preset.baseUrl;
      $("#apiModelInput").value = preset.model;
      $("#apiWireInput").value = preset.wireApi;
      $("#apiReasoningEffortInput").value = preset.reasoningEffort;
      if (provider === "vsapi" || provider === "openai-compatible") $("#apiConnectionDetails").open = true;
      updateProviderFields(provider, preset.model);
    }

    function renderApiConfigForm(cfg) {
      if (!cfg) return;
      const customVsapiLabel = String(cfg.vsapiProviderName || (cfg.presets && cfg.presets.vsapi && cfg.presets.vsapi.label) || "").trim();
      const option = $('#apiProviderInput option[value="vsapi"]');
      if (option && customVsapiLabel) option.textContent = customVsapiLabel;
      if ($("#apiProviderInput")) $("#apiProviderInput").value = cfg.provider || "deepseek";
      updateProviderFields(cfg.provider || "deepseek", cfg.model);
      if ($("#apiBaseUrlInput")) $("#apiBaseUrlInput").value = cfg.baseUrl || "";
      if ($("#apiModelInput")) $("#apiModelInput").value = cfg.model || "deepseek-flash";
      if ($("#apiWireInput")) $("#apiWireInput").value = cfg.wireApi || "chat_completions";
      if ($("#apiReasoningEffortInput")) $("#apiReasoningEffortInput").value = cfg.reasoningEffort || "high";
      if ($("#apiTemperatureInput")) $("#apiTemperatureInput").value = cfg.temperature ?? 0.0;
      if ($("#apiTimeoutInput")) $("#apiTimeoutInput").value = cfg.timeoutSeconds ?? 180;
      if ($("#enableVisionOcrInput")) $("#enableVisionOcrInput").checked = Boolean(cfg.enableVisionOcr);
      if ($("#apiConfigPathLabel")) $("#apiConfigPathLabel").textContent = cfg.configPath || "";
      if ($("#rawApiConfigInput") && cfg.rawConfigMasked) $("#rawApiConfigInput").value = cfg.rawConfigMasked;
    }

    async function refreshLocalModels() {
      const data = await api("/api/local-models");
      renderLocalModelsPanel(data);
      return data;
    }

    async function seedLocalModels() {
      const data = await api("/api/local-models/seed", { method: "POST" });
      renderLocalModelsPanel(data);
      await refreshModels();
      showToast(t("localCacheRefreshed"));
    }

    async function unloadLocalModels() {
      const data = await api("/api/local-models/stop", { method: "POST" });
      renderLocalModelsPanel(data);
      showToast(t("localMemoryReleased"));
    }

    function renderLocalModelsPanel(localState) {
      const grid = $("#localVlmModelsGrid");
      if (!grid || !localState) return;
      state._lastLocalModels = localState;
      const rt = localState.runtime || {};
      const subEl = $("#localVlmRuntimeSubtitle");
      if (subEl) {
        subEl.textContent = rt.running
          ? (state.language === "zh"
            ? `Mac 本地运行中：${rt.activeProfile}（约 ${rt.estimatedRamGb} GB 内存）`
            : `Active on Mac: ${rt.activeProfile} (~${rt.estimatedRamGb} GB memory)`)
          : t("localEngineSubtitle");
      }
      if ($("#localVlmPathSummary") && localState.modelsDir) {
        $("#localVlmPathSummary").textContent = `${t("modelsDirPrefix")} ${localState.modelsDir}`;
      }
      const models = Array.isArray(localState.models) ? localState.models : [];
      grid.innerHTML = models.map((m) => {
        const sizeGb = ((m.totalBytes || m.approxTotalBytes || 0) / (1024 ** 3)).toFixed(2);
        const stBadge = m.ready
          ? (m.loaded ? t("localActive") : t("localReady"))
          : (m.status === "downloading" ? `${t("localDownloadingPct")} ${m.progressPct || 0}%` : t("localNotInstalled"));
        const actBtn = m.ready
          ? `<button class="secondary" type="button" data-use-local-vlm="${escapeHtml(m.choiceId)}" style="min-height:28px;padding:0 10px;font-size:12px;">${escapeHtml(t("useEngineBtn"))}</button>`
          : `<button class="primary" type="button" data-dl-local-vlm="${escapeHtml(m.id)}" style="min-height:28px;padding:0 10px;font-size:12px;">${escapeHtml(t("downloadShort"))} (${sizeGb} GB)</button>`;
        return `
          <div class="v4-model-tile">
            <div class="actions" style="justify-content:space-between;">
              <strong style="font-size:13px;">${escapeHtml(shortModelBadge(m.id))}</strong>
              <span class="badge-mini ${m.ready ? "badge-sympy" : "dashed"}">${escapeHtml(stBadge)}</span>
            </div>
            <div class="muted small">${escapeHtml(m.roleNote || "")}</div>
            <div class="actions" style="justify-content:space-between;margin-top:4px;">
              <span class="badge-mini">${escapeHtml(m.ramBadge || "")}</span>
              ${actBtn}
            </div>
          </div>
        `;
      }).join("");

      grid.querySelectorAll("[data-use-local-vlm]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api("/api/models/select", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ model: btn.dataset.useLocalVlm })
          });
          await Promise.all([refreshModels(), refreshApiConfig(), refreshStatus()]);
          showToast(`Selected ${shortModelBadge(btn.dataset.useLocalVlm.split(":")[1] || btn.dataset.useLocalVlm)}`);
        });
      });
      grid.querySelectorAll("[data-dl-local-vlm]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const mid = btn.dataset.dlLocalVlm;
          const st = await api("/api/local-models/download", {
            method: "POST",
            timeoutMs: 0,
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ modelId: mid, blocking: false })
          });
          renderLocalModelsPanel(st);
          showToast(`Downloading ${shortModelBadge(mid)}…`);
          const pollId = setInterval(async () => {
            try {
              const cur = await refreshLocalModels();
              const item = (cur.models || []).find((x) => x.id === mid);
              if (!item || item.ready || item.status === "error") {
                clearInterval(pollId);
                await Promise.all([refreshModels(), refreshStatus()]);
              }
            } catch (_e) {
              clearInterval(pollId);
            }
          }, 1500);
        });
      });
    }

    function renderApiModeHint() {
      const node = $("#apiModeHint");
      if (!node) return;
      const spec = resolveChosenModelSpec($("#modelInput") || $("#topModelSelect"), $("#customModelInput"));
      node.textContent = spec.hasKey ? t("apiConfiguredHint") : t("apiMissingHint");
    }

    const pendingNativeSaves = new Map();
    window.__onGradeForgeNativeSave = function (payload) {
      const info = payload || {};
      const reqId = String(info.requestId || "");
      const resolver = reqId ? pendingNativeSaves.get(reqId) : null;
      if (resolver) {
        pendingNativeSaves.delete(reqId);
        resolver(info);
      }
      if (info.cancelled) return;
      if (info.ok) {
        showToast(info.message || "File saved.");
      } else if (info.message) {
        showToast(info.message);
      }
    };

    function parseDispositionFilename(response, fallbackName) {
      const disp = response && response.headers ? (response.headers.get("Content-Disposition") || "") : "";
      const match = disp.match(/filename\*?=(?:UTF-8''|")?([^";\r\n]+)/i);
      if (match && match[1]) {
        try {
          return decodeURIComponent(match[1].replace(/^"+|"+$/g, "").trim()) || fallbackName;
        } catch (_e) {
          return match[1].replace(/^"+|"+$/g, "").trim() || fallbackName;
        }
      }
      return fallbackName;
    }

    function blobToBase64(blob) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onloadend = () => {
          const res = String(reader.result || "");
          const commaIdx = res.indexOf(",");
          resolve(commaIdx >= 0 ? res.slice(commaIdx + 1) : res);
        };
        reader.onerror = () => reject(new Error("Could not read file blob for export."));
        reader.readAsDataURL(blob);
      });
    }

    async function downloadReport(format = "docx", customPayload = null) {
      const targetResult = (customPayload && customPayload.result) || state.result;
      if (!targetResult) return;
      const fmt = format === "pdf" ? "pdf" : (format === "html" ? "html" : "docx");
      const pdfFormat = (customPayload && customPayload.pdfFormat) || "annotated";
      const studentName = (customPayload && customPayload.studentName) || ($("#studentNameInput") && $("#studentNameInput").value) || "Student";
      const paperTitle = (customPayload && customPayload.paperTitle) || ($("#paperTitleInput") && $("#paperTitleInput").value) || targetResult.subject || "Assessment";
      const reportLanguage = ($("#reportLanguageInput") && $("#reportLanguageInput").value) || state.language || "en";
      const btnId = fmt === "pdf" ? (pdfFormat === "official_transcript" ? "#exportTranscriptPdfButton" : "#exportPdfButton") : (fmt === "html" ? "#exportHtmlButton" : "#exportButton");
      const btn = !(customPayload && customPayload.result) ? $(btnId) : null;
      if (btn) btn.disabled = true;
      try {
        const response = await fetch("/api/export-report", {
          method: "POST",
          credentials: "same-origin",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({
            result: targetResult,
            format: fmt,
            pdfFormat,
            studentName,
            paperTitle,
            reportLanguage
          })
        });
        if (response.status === 401) openAuthTokenModal();
        if (!response.ok) {
          const data = await readJsonResponse(response);
          throw new Error(data.detail || data.error || t("reportExportFailed"));
        }
        const fallbackName = `Marked_${String(studentName).replace(/[^A-Za-z0-9._-]+/g, "_")}_${String(paperTitle).replace(/[^A-Za-z0-9._-]+/g, "_")}.${fmt}`
          .replace(/_+/g, "_");
        const filename = parseDispositionFilename(response, fallbackName);
        const blob = await response.blob();
        await triggerBlobDownload(blob, filename);
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function triggerBlobDownload(blob, filename) {
      const safeName = String(filename || "Marked_Report.pdf").trim() || "Marked_Report.pdf";
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.gradeforgeSaveFile) {
        const base64 = await blobToBase64(blob);
        const requestId = `save_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
        await new Promise((resolve) => {
          pendingNativeSaves.set(requestId, resolve);
          window.webkit.messageHandlers.gradeforgeSaveFile.postMessage({
            filename: safeName,
            base64,
            requestId
          });
          setTimeout(() => {
            if (pendingNativeSaves.has(requestId)) {
              pendingNativeSaves.delete(requestId);
              resolve({ ok: true });
            }
          }, 120000);
        });
        return;
      }

      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.style.display = "none";
      anchor.href = url;
      anchor.download = safeName;
      anchor.rel = "noopener";
      document.body.appendChild(anchor);
      anchor.click();
      setTimeout(() => {
        if (anchor.parentNode) anchor.parentNode.removeChild(anchor);
      }, 350);
      setTimeout(() => {
        URL.revokeObjectURL(url);
      }, 25000);
      showToast(`Exported ${safeName}`);
    }

    async function saveApiConfigForm(event) {
      event.preventDefault();
      const payload = Object.fromEntries(new FormData(event.currentTarget).entries());
      payload.enableVisionOcr = $("#enableVisionOcrInput") ? $("#enableVisionOcrInput").checked : true;
      const cfg = await api("/api/api-config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      await applySavedApiConfigState(cfg);
      showToast(t("apiKeySaved"));
    }

    async function saveRawApiConfigForm(event) {
      event.preventDefault();
      const raw = ($("#rawApiConfigInput") && $("#rawApiConfigInput").value) || "";
      const cfg = await api("/api/api-config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rawConfig: raw })
      });
      await applySavedApiConfigState(cfg);
      showToast(t("apiKeySaved"));
    }

    async function clearSavedApiKey() {
      const cfg = await api("/api/api-config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clearApiKey: true, provider: $("#apiProviderInput").value })
      });
      await applySavedApiConfigState(cfg);
      showToast(t("apiKeyCleared"));
    }

    async function runApiTest() {
      const out = $("#apiTestOutput");
      const btn = $("#testApiConfigButton");
      if (btn) btn.disabled = true;
      if (out) out.textContent = t("apiTesting");
      try {
        const res = await api("/api/api-config/test", {
          method: "POST",
          timeoutMs: 180000,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            provider: $("#apiProviderInput").value,
            baseUrl: $("#apiBaseUrlInput").value,
            wireApi: $("#apiWireInput") ? $("#apiWireInput").value : "chat_completions",
            reasoningEffort: $("#apiReasoningEffortInput") ? $("#apiReasoningEffortInput").value : "high",
            model: $("#apiModelInput").value,
            apiKey: $("#apiKeyInput").value,
            timeoutSeconds: Number(($("#apiTimeoutInput") && $("#apiTimeoutInput").value) || 180)
          })
        });
        if (out) out.textContent = `${t("apiTestOk")} (${res.elapsedSeconds}s)`;
        showToast(t("apiTestOk"));
      } catch (error) {
        if (out) out.textContent = error.message || String(error);
        showToast(error.message || String(error));
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    function computeModelShortLabel() {
      const chosen = ($("#modelInput") && $("#modelInput").value) || "api";
      if (chosen.includes(":")) return shortModelBadge(chosen.split(":")[1]);
      return shortModelBadge((state.apiConfig && state.apiConfig.model) || "Engine");
    }

    function cleanStageMessage(raw) {
      let s = String(raw || "").trim();
      if (!s) return t("processing");
      s = s.replace(/^[A-Za-z0-9_-]+\s*\([^)]*\)\s*(?:\[[^\]]*\]\s*)?:\s*/i, "");
      s = s.replace(/\(\s*(\d+\s*\/\s*\d+)\s*,\s*~?\d+\s*tokens?\s*\)/gi, "($1)");
      s = s.replace(/\(\s*~?\d+\s*tokens?\s*\)/gi, "");
      s = s.replace(/(grading|completed\s+pass\s+1)\s+Q([A-Za-z0-9(),\s-]+?)(?=\s*\(|\.\.\.|\.$|$)/i, (_m, verb, qList) => {
        const parts = qList.split(",").map((x) => x.trim()).filter(Boolean);
        const cleanVerb = verb.toLowerCase().startsWith("completed") ? "Scored" : "Grading";
        if (parts.length > 3) {
          const first = parts[0].replace(/^Q/i, "");
          const last = parts[parts.length - 1].replace(/^Q/i, "");
          return `${cleanVerb} Q${first}–Q${last}`;
        }
        return `${cleanVerb} Q${parts.join(", ")}`;
      });
      s = s.replace(/^Pass\s+1\s+Examiner\s+/i, "Pass 1 · ");
      s = s.replace(/^Pass\s+2\s+Senior\s+Moderator\s+/i, "Pass 2 Moderator · ");
      s = s.replace(/\s+/g, " ").trim();
      if (state.language === "zh") {
        s = s
          .replace(/^Complete$/i, t("completeStage"))
          .replace(/^Resuming…?$/i, t("resumingStage"))
          .replace(/Separating printed questions from student answers/gi, "正在分离印刷题干与手写作答")
          .replace(/Verifying answer belonging across all questions/gi, "正在校验各题作答归属")
          .replace(/Extracting documents?/gi, "正在提取文档内容")
          .replace(/Pass 1 · Grading\s+/gi, "一审阅卷 · 正在批改 ")
          .replace(/Pass 1 · Scored\s+/gi, "一审阅卷 · 已完成 ")
          .replace(/Pass 2 Moderator ·\s*/gi, "二审复核 · ")
          .replace(/\b(\d+)\s+page\(s\)/gi, "$1 页")
          .replace(/\b(\d+)\s+segments?\b/gi, "$1 个作答片段");
      }
      return s;
    }

    function applyProgressDom() {
      const js = state.jobStatus;
      const pctInt = Math.max(0, Math.min(100, Math.round(js.displayPct || 0)));
      const scaleVal = Math.max(0.02, pctInt / 100).toFixed(3);
      const friendlyStage = cleanStageMessage(js.stage);
      const isSwinging = pctInt <= 12;

      if (js.kind === "single") {
        const panel = $("#jobPanel");
        if (panel) {
          setSmoothBannerVisible(panel, Boolean(js.active && state.viewMode === "current"));
          if ($("#jobStage")) $("#jobStage").textContent = friendlyStage;
          if ($("#jobModelBadge")) $("#jobModelBadge").textContent = js.modelBadge || computeModelShortLabel();
          if ($("#jobPctLabel")) $("#jobPctLabel").textContent = `${pctInt}%`;
          if ($("#jobProgressFill")) $("#jobProgressFill").style.setProperty("--prog", scaleVal);
          if ($("#jobProgressTrack")) {
            $("#jobProgressTrack").classList.toggle("is-swinging", isSwinging);
            $("#jobProgressTrack").setAttribute("aria-valuenow", String(pctInt));
          }
        }
      } else {
        const bPanel = $("#batchJobPanel");
        if (bPanel) {
          setSmoothBannerVisible(bPanel, Boolean(js.active));
          if ($("#batchJobStage")) $("#batchJobStage").textContent = friendlyStage;
          if ($("#batchJobPctLabel")) $("#batchJobPctLabel").textContent = `${pctInt}%`;
          if ($("#batchProgressFill")) $("#batchProgressFill").style.setProperty("--prog", scaleVal);
          if ($("#batchProgressTrack")) $("#batchProgressTrack").classList.toggle("is-swinging", isSwinging);
        }
      }

      const barPctEl = $("#persistentJobPct");
      const barFillEl = $("#persistentJobFill");
      const barStageEl = $("#persistentJobStage");
      if (barPctEl) barPctEl.textContent = `${pctInt}%`;
      if (barFillEl) barFillEl.style.setProperty("--prog", scaleVal);
      if (barStageEl) barStageEl.textContent = friendlyStage;
    }

    function startJobProgress({ kind = "single", stage = "", pct = 6, ceiling = 25, title = "" } = {}) {
      const js = state.jobStatus;
      if (js.glideTimer) clearInterval(js.glideTimer);
      js.active = true;
      js.kind = kind;
      js.stage = stage || t("processing");
      js.targetPct = pct;
      js.displayPct = pct;
      js.ceilingPct = Math.max(pct + 8, ceiling);
      js.title = title || "";
      js.modelBadge = computeModelShortLabel();
      applyProgressDom();
      renderPersistentSessionBar();

      js.glideTimer = setInterval(() => {
        if (!js.active) return;
        if (js.displayPct < js.targetPct) {
          js.displayPct = Math.min(js.targetPct, js.displayPct + Math.max(1.2, (js.targetPct - js.displayPct) * 0.35));
          applyProgressDom();
        } else if (js.displayPct < js.ceilingPct && js.displayPct < 95) {
          const remaining = js.ceilingPct - js.displayPct;
          js.displayPct = Math.min(95, js.displayPct + Math.max(0.28, remaining * 0.045));
          applyProgressDom();
        }
      }, 220);
    }

    function updateJobProgress({ kind = "single", stage = "", pct = 15 } = {}) {
      const js = state.jobStatus;
      if (!js.active) {
        startJobProgress({ kind, stage, pct });
        return;
      }
      js.kind = kind;
      if (stage) js.stage = stage;
      const nextTarget = Math.max(js.targetPct, Math.min(98, Number(pct || 0)));
      js.targetPct = nextTarget;
      if (js.displayPct < nextTarget) {
        js.displayPct = Math.max(js.displayPct, nextTarget - 4);
      }
      js.ceilingPct = Math.min(95, Math.max(js.ceilingPct, nextTarget + 22));
      applyProgressDom();
      renderPersistentSessionBar();
    }

    async function finishJobProgress() {
      const js = state.jobStatus;
      if (js.glideTimer) {
        clearInterval(js.glideTimer);
        js.glideTimer = null;
      }
      js.targetPct = 100;
      js.displayPct = 100;
      js.stage = t("completeStage");
      applyProgressDom();
      await new Promise((r) => setTimeout(r, 150));
      stopJobProgress();
    }

    function stopJobProgress() {
      const js = state.jobStatus;
      if (js.glideTimer) {
        clearInterval(js.glideTimer);
        js.glideTimer = null;
      }
      js.active = false;
      js.targetPct = 0;
      js.displayPct = 0;
      if ($("#jobPanel")) setSmoothBannerVisible($("#jobPanel"), false);
      if ($("#batchJobPanel")) setSmoothBannerVisible($("#batchJobPanel"), false);
      renderPersistentSessionBar();
    }

    function renderProgress(stage, pct = 12) {
      updateJobProgress({ kind: "single", stage, pct });
    }

    function returnToCurrentSession() {
      state.previousSession = null;
      state.viewMode = "current";
      if (state.currentSession && state.currentSession.result) {
        const cs = state.currentSession;
        state.result = cs.result;
        state.activeHistoryId = cs.historyId || null;
        if ($("#studentNameInput") && cs.studentName) $("#studentNameInput").value = cs.studentName;
        if ($("#paperTitleInput") && cs.paperTitle) $("#paperTitleInput").value = cs.paperTitle;
        state.selectedQuestion = "ALL";
        state.expandedQuestions = new Set();
        state.summaryExpanded = false;
        setUploadPaneCollapsed(true);
        activateTab("mark");
        renderResult(state.result);
      } else {
        activateTab("mark");
      }
      applyProgressDom();
      renderPersistentSessionBar();
      renderHistory();
    }

    function closePreviousMarkingWindow() {
      state.previousSession = null;
      state.viewMode = "current";
      if (state.currentSession && state.currentSession.result) {
        returnToCurrentSession();
        return;
      }
      state.result = null;
      state.activeHistoryId = null;
      setUploadPaneCollapsed(false);
      applyProgressDom();
      renderPersistentSessionBar();
      renderHistory();
      renderResult(null);
    }

    function closeCurrentMarkingWindow() {
      if (state.viewMode === "previous") {
        closePreviousMarkingWindow();
        return;
      }
      state.currentSession = null;
      state.result = null;
      state.activeHistoryId = null;
      setUploadPaneCollapsed(false);
      renderPersistentSessionBar();
      renderHistory();
      renderResult(null);
    }

    function renderPersistentSessionBar() {
      const bar = $("#persistentSessionBar");
      if (!bar) return;
      const js = state.jobStatus;

      const jobAwayFromMainView = js.active && (
        (js.kind === "single" && (state.activeTab !== "mark" || state.viewMode === "previous"))
        || (js.kind === "batch" && state.activeTab !== "batch")
      );
      if (jobAwayFromMainView) {
        const isBatchJob = js.kind === "batch";
        const pctInt = Math.max(0, Math.min(100, Math.round(js.displayPct || 0)));
        const scaleVal = Math.max(0.02, pctInt / 100).toFixed(3);
        const titleLbl = js.title || (isBatchJob ? "Class Batch" : "Current Marking Session");
        const barKey = `${state.language}|${js.kind}|${titleLbl}|${js.modelBadge || ""}`;
        setSmoothBannerVisible(bar, true);
        if (bar.dataset.barMode === "job" && bar.dataset.barKey === barKey) {
          const barStageEl = $("#persistentJobStage");
          const barPctEl = $("#persistentJobPct");
          const barFillEl = $("#persistentJobFill");
          if (barStageEl) barStageEl.textContent = cleanStageMessage(js.stage);
          if (barPctEl) barPctEl.textContent = `${pctInt}%`;
          if (barFillEl) barFillEl.style.setProperty("--prog", scaleVal);
          return;
        }
        bar.dataset.barMode = "job";
        bar.dataset.barKey = barKey;
        bar.innerHTML = `
          <div class="persistent-session-left">
            <span class="live-pulse-dot" aria-hidden="true"></span>
            <div class="persistent-session-text">
              <div class="strong" style="font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
                ${escapeHtml(t("markingInProgressPrefix"))} ${escapeHtml(titleLbl)}
              </div>
              <div class="muted" style="font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" id="persistentJobStage">${escapeHtml(cleanStageMessage(js.stage))}</div>
            </div>
          </div>
          <div class="persistent-session-progress">
            <div class="actions" style="justify-content:space-between;font-size:11.5px;">
              <span class="muted">${escapeHtml(js.modelBadge || "")}</span>
              <span class="strong" id="persistentJobPct">${pctInt}%</span>
            </div>
            <div class="progress-line">
              <div class="progress-fill" id="persistentJobFill" style="--prog: ${scaleVal};"></div>
            </div>
          </div>
          <div class="actions">
            <button class="primary" type="button" id="persistentGoLiveBtn" style="min-height:32px;padding:0 13px;font-size:12px;">
              ${escapeHtml(isBatchJob ? t("returnToBatchBtn") : t("showLiveMarkingBtn"))}
            </button>
          </div>
        `;
        const btn = $("#persistentGoLiveBtn");
        if (btn) btn.addEventListener("click", () => { if (isBatchJob) activateTab("batch"); else returnToCurrentSession(); });
        return;
      }

      const hasCurrentAway = Boolean(
        state.currentSession &&
        state.currentSession.result &&
        (state.activeTab !== "mark" || state.viewMode === "previous")
      );
      if (hasCurrentAway) {
        const cs = state.currentSession;
        const r = cs.result;
        const maxM = Math.max(0.5, Number(r.maxMarks || 100));
        const pct = Math.round((Number(r.totalAwarded || 0) / maxM) * 100);
        const stCol = computeStatusColor(r.totalAwarded, r.maxMarks);
        const barKey = `${state.language}|${cs.historyId || ""}|${cs.studentName || ""}|${cs.paperTitle || ""}|${r.totalAwarded}/${r.maxMarks}`;
        setSmoothBannerVisible(bar, true);
        if (bar.dataset.barMode === "session" && bar.dataset.barKey === barKey) {
          return;
        }
        bar.dataset.barMode = "session";
        bar.dataset.barKey = barKey;
        bar.innerHTML = `
          <div class="persistent-session-left">
            <span class="dot ok" aria-hidden="true"></span>
            <div class="persistent-session-text">
              <div class="strong" style="font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
                ${escapeHtml(t("activeSessionPrefix"))} ${escapeHtml(`${cs.studentName || t("studentCol")} — ${cs.paperTitle || t("markedPaperFallback")}`)}
              </div>
              <div class="muted" style="font-size:12px;">${escapeHtml(t("keptOpenBackground"))}</div>
            </div>
          </div>
          <div class="actions">
            <span class="status-chip st-${stCol}">${number(r.totalAwarded)} / ${number(r.maxMarks)} (${pct}%)</span>
            <button class="primary" type="button" id="persistentRestoreCurrentBtn" style="min-height:32px;padding:0 13px;font-size:12px;">
              ${escapeHtml(t("returnToPaperBtn"))}
            </button>
            <button class="apple-close-circle" type="button" id="persistentDismissCurrentBtn" title="${escapeHtml(t("dismissTitle"))}" aria-label="${escapeHtml(t("dismissTitle"))}">${SVG.xmark}</button>
          </div>
        `;
        const restoreBtn = $("#persistentRestoreCurrentBtn");
        if (restoreBtn) restoreBtn.addEventListener("click", () => returnToCurrentSession());
        const dismissBtn = $("#persistentDismissCurrentBtn");
        if (dismissBtn) {
          dismissBtn.addEventListener("click", () => {
            state.currentSession = null;
            renderPersistentSessionBar();
          });
        }
        return;
      }

      bar.dataset.barMode = "";
      bar.dataset.barKey = "";
      setSmoothBannerVisible(bar, false);
      if (bar.hidden) bar.innerHTML = "";
    }
