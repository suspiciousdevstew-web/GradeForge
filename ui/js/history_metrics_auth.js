// GradeForge v5.2.1 — Classic History, Rules, Feedback & Auth Recovery

    function highlightEvidenceInText(rawText, terms) {
      const source = String(rawText || "");
      if (!source) return "";
      const seen = new Set();
      const validTerms = (terms || [])
        .map((s) => String(s).split("~")[0].trim())
        .filter((s) => {
          if (s.length < 3) return false;
          const key = s.toLowerCase();
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        })
        .sort((a, b) => b.length - a.length)
        .slice(0, 8);
      if (!validTerms.length) return escapeHtml(source);
      const pattern = validTerms.map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
      if (!pattern) return escapeHtml(source);
      const re = new RegExp(pattern, "gi");
      let out = "";
      let lastIndex = 0;
      let match;
      while ((match = re.exec(source)) !== null) {
        const hit = match[0];
        if (!hit) {
          re.lastIndex += 1;
          continue;
        }
        out += escapeHtml(source.slice(lastIndex, match.index));
        out += `<mark class="ev-hit">${escapeHtml(hit)}</mark>`;
        lastIndex = match.index + hit.length;
      }
      out += escapeHtml(source.slice(lastIndex));
      return out;
    }

    function renderError(message) {
      if ($("#jobPanel")) $("#jobPanel").hidden = true;
      showToast(message || t("error"));
    }

    function formatHistoryTitle(row) {
      const student = String(row.studentName || "").trim();
      const paper = String(row.paperTitle || "").trim();
      if (student && paper && student !== "Student" && paper !== "Assessment") {
        return `${student} — ${paper}`;
      }
      if (paper && paper !== "Assessment") {
        return student && student !== "Student" ? `${student} — ${paper}` : paper;
      }
      if (student && student !== "Student") {
        return `${student} — ${translateSubject(row.subject || "General")}`;
      }
      return paper || student || translateSubject(row.subject || "General") || t("markedPaperFallback");
    }

    function formatCleanHistoryDate(isoStr) {
      const raw = String(isoStr || "").trim();
      if (!raw) return t("recentlyMarked");
      const parsed = new Date(raw);
      if (Number.isNaN(parsed.getTime())) {
        return raw.slice(0, 16).replace("T", " ");
      }
      return parsed.toLocaleString(state.language === "zh" ? "zh-CN" : "en-US", {
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit"
      });
    }

    async function syncActiveHistoryOverride() {
      if (!state.result) return;
      const hid = state.activeHistoryId || (state.result.audit && state.result.audit.historyId);
      if (!hid) return;
      const prevNeedsRev = Boolean(state.result.definitelyNeedsHumanRevision);
      const updated = await api(`/api/history/${encodeURIComponent(hid)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          studentName: ($("#studentNameInput") && $("#studentNameInput").value) || "Student",
          paperTitle: ($("#paperTitleInput") && $("#paperTitleInput").value) || "Assessment",
          awardedMarks: state.result.totalAwarded,
          maxMarks: state.result.maxMarks,
          breakdown: state.result.breakdown || []
        })
      });
      if (updated && typeof updated === "object") {
        if (updated.id) state.historyCache.set(updated.id, updated);
        if (updated.overallConfidence !== undefined) state.result.overallConfidence = updated.overallConfidence;
        if (updated.confidenceLevel) state.result.confidenceLevel = updated.confidenceLevel;
        if (updated.definitelyNeedsHumanRevision !== undefined) {
          state.result.definitelyNeedsHumanRevision = Boolean(updated.definitelyNeedsHumanRevision);
          state.result.needsReview = Boolean(updated.needsReview ?? updated.definitelyNeedsHumanRevision);
        }
        if (Array.isArray(updated.humanRevisionWarnings)) {
          state.result.humanRevisionWarnings = updated.humanRevisionWarnings;
        }
      }
      await refreshHistory();
      if (Boolean(state.result.definitelyNeedsHumanRevision) !== prevNeedsRev && typeof renderResult === "function") {
        renderResult(state.result);
      }
    }

    async function openHistoryEntry(idOrIndex) {
      let item = null;
      if (typeof idOrIndex === "string" && idOrIndex.trim() && !/^\d+$/.test(idOrIndex.trim())) {
        item = (state.history || []).find((r) => r.id === idOrIndex.trim()) || null;
      } else {
        item = (state.history || [])[Number(idOrIndex)] || null;
      }
      if (!item) return;

      let fullItem = item;
      if (item.id && (item.isSummaryStub || !Array.isArray(item.breakdown))) {
        try {
          if (state.historyCache.has(item.id)) {
            fullItem = state.historyCache.get(item.id);
          } else {
            fullItem = await api(`/api/history/${encodeURIComponent(item.id)}`);
            if (fullItem && fullItem.id) {
              state.historyCache.set(fullItem.id, fullItem);
            }
          }
        } catch (err) {
          showToast((err && err.message) || String(err));
          return;
        }
      }

      const auditObj = Object.assign(
        { reportLanguage: state.language || "en" },
        fullItem.audit || {}
      );
      if (fullItem.id) auditObj.historyId = fullItem.id;
      const totalAwardedNum = Number(fullItem.awardedMarks ?? fullItem.totalAwarded ?? 0);
      const maxMarksNum = Number(fullItem.maxMarks || 100);
      const restoredResult = {
        subject: fullItem.subject || "General",
        totalAwarded: totalAwardedNum,
        maxMarks: maxMarksNum,
        overallConfidence: fullItem.overallConfidence ?? 0.9,
        confidenceLevel: fullItem.confidenceLevel || "high",
        definitelyNeedsHumanRevision: Boolean(fullItem.definitelyNeedsHumanRevision ?? fullItem.needsReview),
        humanRevisionWarnings: fullItem.humanRevisionWarnings || [],
        needsReview: Boolean(fullItem.needsReview),
        breakdown: fullItem.breakdown || [],
        rubric: fullItem.rubric || [],
        overallFeedback: fullItem.overallFeedback || "",
        studentSummary: fullItem.studentSummary || "",
        engine: fullItem.engine || "history",
        warnings: fullItem.warnings || [],
        scriptPages: fullItem.scriptPages || [],
        extractedDocuments: fullItem.extractedDocuments || [],
        retrievedMemory: fullItem.retrievedMemory || [],
        reportNarrative: fullItem.reportNarrative || "",
        audit: auditObj
      };

      state.previousSession = {
        result: restoredResult,
        studentName: fullItem.studentName || "Student",
        paperTitle: fullItem.paperTitle || fullItem.subject || "Assessment",
        subject: fullItem.subject || "General",
        historyId: fullItem.id || null,
        createdAt: formatCleanHistoryDate(fullItem.createdAt)
      };
      state.viewMode = "previous";
      state.activeHistoryId = fullItem.id || null;
      if ($("#studentNameInput")) $("#studentNameInput").value = fullItem.studentName || "Student";
      if ($("#paperTitleInput")) $("#paperTitleInput").value = fullItem.paperTitle || fullItem.subject || "Assessment";
      if ($("#subjectInput") && fullItem.subject && Array.from($("#subjectInput").options).some((o) => o.value === fullItem.subject)) {
        $("#subjectInput").value = fullItem.subject;
      }
      state.selectedQuestion = "ALL";
      state.selectedDocIndex = 0;
      state.expandedQuestions = new Set();
      state.summaryExpanded = false;
      setUploadPaneCollapsed(true, { animate: state.activeTab === "mark" });
      state.pendingInitialWorkbenchAlign = true;
      state.userScrolledWorkbench = false;
      state.result = restoredResult;

      activateTab("mark");
      window.scrollTo(0, 0);
      applyProgressDom();
      renderPersistentSessionBar();
      renderHistory();
      renderResult(state.result);
    }

    function renderHistory() {
      const list = $("#historyList");
      const statsGrid = $("#historyStatsGrid");
      const badge = $("#historyCountBadge");
      const rows = Array.isArray(state.history) ? state.history : [];
      const totalCount = rows.length;
      if (badge) {
        badge.hidden = totalCount === 0;
        badge.textContent = String(totalCount);
      }
      if (!state.result && !state.jobStatus.active && typeof renderResult === "function") {
        renderResult(null);
      }
      if (statsGrid) {
        if (!totalCount) {
          statsGrid.innerHTML = "";
          statsGrid.hidden = true;
        } else {
          const pcts = rows.map((r) => (Number(r.awardedMarks || 0) / Math.max(0.5, Number(r.maxMarks || 100))) * 100);
          const avgPct = Math.round(pcts.reduce((a, b) => a + b, 0) / pcts.length);
          statsGrid.hidden = false;
          statsGrid.innerHTML = `
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("savedPapersKpi"))}</div><div class="kpi-val">${totalCount}</div></div>
            <div class="kpi-card"><div class="micro-label">${escapeHtml(t("averageScoreKpi"))}</div><div class="kpi-val">${avgPct}%</div></div>
          `;
        }
      }
      if (!list) return;

      if (!totalCount) {
        list.innerHTML = `<div class="empty">${SVG.emptyHistory}<div class="empty-sub">${escapeHtml(t("noHistory"))}</div></div>`;
        return;
      }

      const query = String(state.historyQuery || "").trim().toLowerCase();
      const subjFilter = String(state.historySubject || "ALL");
      const filtered = rows
        .map((row, index) => ({ row, index }))
        .filter(({ row }) => {
          if (subjFilter !== "ALL" && String(row.subject || "General") !== subjFilter) return false;
          if (!query) return true;
          const hay = [row.studentName, row.paperTitle, row.subject, row.engine, row.createdAt]
            .map((x) => String(x || "").toLowerCase())
            .join(" ");
          return hay.includes(query);
        });

      if (!filtered.length) {
        list.innerHTML = `<div class="empty">${SVG.emptyHistory}<div class="empty-sub">${escapeHtml(t("noMatchingPapers"))}</div></div>`;
        return;
      }

      list.innerHTML = filtered.map(({ row, index }, pos) => {
        const stCol = computeStatusColor(row.awardedMarks, row.maxMarks);
        const pct = Math.round((Number(row.awardedMarks || 0) / Math.max(0.5, Number(row.maxMarks || 100))) * 100);
        const isCurrent = Boolean(state.activeHistoryId && row.id === state.activeHistoryId);
        return `
          <article class="history-row-card ${isCurrent ? "is-active-history" : ""}" style="--stagger-i:${Math.min(pos, 10)};" data-history-index="${index}" data-history-id="${escapeHtml(row.id || "")}">
            <div class="dz-title-group" style="flex:1 1 auto;">
              <span class="recent-doc-icon" aria-hidden="true">${SVG.docSheet}</span>
              <div style="min-width:0;flex:1 1 auto;">
                <div class="strong" style="font-size:14px;">${escapeHtml(formatHistoryTitle(row))}</div>
                <div class="small muted" style="margin-top:2px;">
                  ${escapeHtml(translateSubject(row.subject || "General"))} · ${escapeHtml(formatCleanHistoryDate(row.createdAt))}
                  ${row.engine ? ` · <span class="mono">${escapeHtml(row.engine)}</span>` : ""}
                </div>
              </div>
            </div>
            <div class="actions">
              <span class="status-chip st-${stCol}">${number(row.awardedMarks)} / ${number(row.maxMarks)} (${pct}%)</span>
              <button class="secondary" type="button" data-open-history="${escapeHtml(row.id || String(index))}" style="min-height:28px;padding:0 10px;font-size:12px;">${t("viewMarking")}</button>
              ${row.id ? `<button class="danger" type="button" data-delete-history="${escapeHtml(row.id)}" style="min-height:28px;padding:0 9px;font-size:12px;">×</button>` : ""}
            </div>
          </article>
        `;
      }).join("");

      list.querySelectorAll("[data-delete-history]").forEach((button) => {
        button.addEventListener("click", (event) => {
          event.stopPropagation();
          if (state.activeHistoryId === button.dataset.deleteHistory) {
            state.activeHistoryId = null;
          }
          deleteHistoryItem(button.dataset.deleteHistory).catch((error) => showToast(error.message || String(error)));
        });
      });

      list.querySelectorAll("[data-history-index]").forEach((rowEl) => {
        rowEl.addEventListener("click", () => {
          openHistoryEntry(rowEl.dataset.historyId || Number(rowEl.dataset.historyIndex));
        });
      });
    }

    function renderHeuristics() {
      const list = $("#heuristicsList");
      if (!list) return;
      const rows = Array.isArray(state.heuristics) ? state.heuristics : [];
      if (!rows.length) {
        list.innerHTML = `<div class="empty">${SVG.emptyRules}<div class="empty-sub">${escapeHtml(t("noStoredRules"))}</div></div>`;
        return;
      }
      list.innerHTML = rows.map((h) => `
        <div class="history-row-card" style="cursor:default;">
          <div style="min-width:0;flex:1 1 auto;">
            <div class="actions" style="gap:6px;">
              <span class="badge-mini solid">${escapeHtml(translateSubject(h.subject || "General"))}</span>
              <span class="badge-mini">${escapeHtml(h.questionType || t("ruleBadge"))}</span>
              ${h.paperCode ? `<span class="badge-mini mono">${escapeHtml(h.paperCode)}</span>` : ""}
            </div>
            <div style="margin-top:6px;">${escapeHtml(h.rule || "")}</div>
          </div>
          ${h.id ? `<button class="danger" type="button" data-del-heur="${escapeHtml(h.id)}" style="min-height:28px;padding:0 9px;">×</button>` : ""}
        </div>
      `).join("");
      list.querySelectorAll("[data-del-heur]").forEach((btn) => {
        btn.addEventListener("click", () => deleteHeuristic(btn.dataset.delHeur).catch((e) => showToast(e.message || String(e))));
      });
    }

    function renderFeedback() {
      const list = $("#feedbackList");
      if (!list) return;
      const rows = Array.isArray(state.feedback) ? state.feedback : [];
      if (!rows.length) {
        list.innerHTML = `<div class="empty">${SVG.emptyFeedback}<div class="empty-sub">${escapeHtml(t("noFeedback"))}</div></div>`;
        return;
      }
      list.innerHTML = rows.map((f) => `
        <div class="history-row-card" style="cursor:default;">
          <div style="min-width:0;flex:1 1 auto;">
            <div class="strong">${escapeHtml(f.paperTitle || translateSubject(f.subject || "General") || t("feedbackBadge"))}</div>
            <div class="small muted">${escapeHtml(f.notes || f.comment || JSON.stringify(f))}</div>
          </div>
          ${f.id ? `<button class="danger" type="button" data-del-fb="${escapeHtml(f.id)}" style="min-height:28px;padding:0 9px;">×</button>` : ""}
        </div>
      `).join("");
      list.querySelectorAll("[data-del-fb]").forEach((btn) => {
        btn.addEventListener("click", () => deleteFeedback(btn.dataset.delFb).catch((e) => showToast(e.message || String(e))));
      });
    }

    function getStoredAuthToken() {
      return sessionStorage.getItem("gradeforgeAuthToken") || "";
    }

    function authHeaders(extra = {}) {
      const tok = getStoredAuthToken();
      return tok ? Object.assign({}, extra, { "X-GradeForge-Token": tok }) : Object.assign({}, extra);
    }

    async function api(path, options = {}) {
      const opts = Object.assign({ credentials: "same-origin" }, options);
      opts.headers = authHeaders(options.headers || {});
      const response = await fetch(path, opts);
      if (response.status === 401 && path !== "/api/auth/login") {
        openAuthTokenModal();
      }
      return readJsonResponse(response);
    }

    function formatApiErrorDetail(detail, fallback) {
      if (!detail) return fallback;
      if (typeof detail === "string") return detail;
      if (Array.isArray(detail)) {
        const parts = detail.map((item) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "";
            const msg = item.msg || JSON.stringify(item);
            return loc ? `${loc}: ${msg}` : msg;
          }
          return String(item);
        }).filter(Boolean);
        return parts.join("; ") || fallback;
      }
      if (typeof detail === "object") {
        return detail.message || detail.detail || JSON.stringify(detail);
      }
      return String(detail);
    }

    async function readJsonResponse(response) {
      const text = await response.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch (_error) { data = { detail: text }; }
      if (!response.ok) {
        throw new Error(formatApiErrorDetail(data.detail || data.error, `HTTP ${response.status}`));
      }
      return data;
    }

    function openAuthTokenModal() {
      const modal = $("#authTokenModal");
      if (!modal) return;
      setAppleModalOpen(modal, true);
      const inp = $("#authTokenInput");
      if (inp) setTimeout(() => inp.focus(), 40);
    }

    function closeAuthTokenModal() {
      const modal = $("#authTokenModal");
      if (modal) setAppleModalOpen(modal, false);
    }

    async function submitAuthTokenLogin(event) {
      event.preventDefault();
      const inp = $("#authTokenInput");
      const token = (inp && inp.value || "").trim();
      if (!token) return;
      await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token })
      });
      sessionStorage.setItem("gradeforgeAuthToken", token);
      closeAuthTokenModal();
      showToast(t("unlockedWorkspace"));
      await refreshAll();
    }

    async function checkAuthAndRecoverJobs() {
      const authForm = $("#authTokenModalForm");
      if (authForm && !authForm.dataset.bound) {
        authForm.dataset.bound = "1";
        authForm.addEventListener("submit", (e) => submitAuthTokenLogin(e).catch((err) => showToast(err.message || String(err))));
        const cancelBtn = $("#cancelAuthModalButton");
        if (cancelBtn) cancelBtn.addEventListener("click", closeAuthTokenModal);
      }
      try {
        const auth = await api("/api/auth/status");
        state.authStatus = auth;
        if (auth.authRequired && !auth.authenticated) {
          openAuthTokenModal();
          return;
        }
        const jobs = await api("/api/jobs?limit=5");
        if (Array.isArray(jobs)) {
          const activeJob = jobs.find((j) => j.status === "processing" || j.status === "queued");
          if (activeJob && activeJob.id) {
            if (activeJob.jobType === "batch_mark") {
              startJobProgress({ kind: "batch", stage: activeJob.stage || t("resumingStage"), pct: activeJob.progress || 15, title: activeJob.paperTitle || t("tabBatch") });
              pollBatchJob(activeJob.id).catch(() => {});
            } else {
              startJobProgress({ kind: "single", stage: activeJob.stage || t("resumingStage"), pct: activeJob.progress || 15, title: `${activeJob.studentName || t("studentCol")} — ${activeJob.paperTitle || t("markedPaperFallback")}` });
              pollJob(activeJob.id, activeJob).catch(() => {});
            }
          }
        }
      } catch (_err) {
        // Ignore startup check failure if offline
      }
    }

    function showToast(message) {
      const toast = $("#toast");
      if (!toast) return;
      toast.textContent = message;
      toast.classList.add("show");
      clearTimeout(state.toastTimer);
      state.toastTimer = setTimeout(() => toast.classList.remove("show"), 3200);
    }

    function escapeHtml(value) {
      return String(value ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
    }

    function number(value) {
      const parsed = Number(value ?? 0);
      return Number.isInteger(parsed) ? String(parsed) : parsed.toFixed(2).replace(/\.00$/, "").replace(/(\.\d)0$/, "$1");
    }

    const OB_PROVIDER_DEFAULTS = {
      deepseek: { baseUrl: "https://api.deepseek.com/v1", model: "deepseek-flash", wireApi: "chat_completions", hintKey: "obHintDeepseek" },
      gemini: { baseUrl: "https://generativelanguage.googleapis.com/v1beta", model: "gemini-3.8-flash", wireApi: "chat_completions", hintKey: "obHintGemini" },
      kimi: { baseUrl: "https://api.moonshot.cn/v1", model: "kimi-k3", wireApi: "chat_completions", hintKey: "obHintKimi" },
      openai: { baseUrl: "https://api.openai.com/v1", model: "gpt-6.1-sol", wireApi: "responses", hintKey: "obHintOpenai" },
      anthropic: { baseUrl: "https://api.anthropic.com/v1", model: "claude-sonnet-4-20250514", wireApi: "chat_completions", hintKey: "obHintAnthropic" },
      local_vlm: { baseUrl: "http://127.0.0.1", model: "qwen3-vl-2b", wireApi: "chat_completions", hintKey: "obHintLocal" }
    };

    const obState = { step: 1, provider: "deepseek" };

    function hasAnyConfiguredApiEngine() {
      const cfg = state.apiConfig || (state.status && state.status.ai && state.status.ai.apiConfig) || {};
      if (cfg.apiKeySet || cfg.deepseekKeySet || cfg.geminiKeySet || cfg.kimiKeySet || cfg.codexKeySet || cfg.localVlmReady) {
        return true;
      }
      const pkm = cfg.providerKeysMasked || {};
      return Object.keys(pkm).some((k) => Boolean(pkm[k]));
    }

    function openAppleOnboardingModal(forceStep1 = false) {
      if (typeof setMorePopoverOpen === "function") setMorePopoverOpen(false);
      if (typeof closeAppleSettingsModal === "function") closeAppleSettingsModal();
      if (forceStep1) obState.step = 1;
      const cfg = state.apiConfig || {};
      if (cfg.provider && OB_PROVIDER_DEFAULTS[cfg.provider]) obState.provider = cfg.provider;
      renderOnboardingStep();
      const modal = $("#appleOnboardingModal");
      if (modal) setAppleModalOpen(modal, true);
    }

    function persistOnboardingCompleted() {
      try {
        localStorage.setItem("gradeforgeOnboardingDone", "1");
        sessionStorage.setItem("gradeforgeOnboardingDismissed", "1");
      } catch (_e) {}
      if (state.apiConfig) state.apiConfig.onboardingCompleted = true;
      api("/api/api-config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ onboardingCompleted: true })
      }).catch(() => {});
    }

    function closeAppleOnboardingModal(markDone = true) {
      if (markDone) {
        persistOnboardingCompleted();
      }
      const modal = $("#appleOnboardingModal");
      if (modal) setAppleModalOpen(modal, false);
    }

    function maybeShowStartupOnboarding() {
      const authModal = $("#authTokenModal");
      if (authModal && !authModal.hidden) return;
      const cfg = state.apiConfig || (state.status && state.status.ai && state.status.ai.apiConfig) || {};
      let localDone = false;
      try {
        localDone = localStorage.getItem("gradeforgeOnboardingDone") === "1";
      } catch (_e) {}
      const configured = hasAnyConfiguredApiEngine();
      if (Boolean(cfg.onboardingCompleted) || localDone || configured) {
        try {
          localStorage.setItem("gradeforgeOnboardingDone", "1");
        } catch (_e) {}
        if (!cfg.onboardingCompleted) persistOnboardingCompleted();
        return;
      }
      persistOnboardingCompleted();
      obState.step = 1;
      openAppleOnboardingModal(false);
    }

    function renderOnboardingDots() {
      return `<div class="ob-dots" aria-hidden="true">${[1, 2, 3].map((n) => `<span class="ob-dot ${obState.step === n ? "active" : ""}"></span>`).join("")}</div>`;
    }

    function renderOnboardingStep() {
      const mount = $("#onboardingStepMount");
      if (!mount) return;
      const langBtn = $("#obLangSwitchBtn");
      if (langBtn) langBtn.textContent = state.language === "zh" ? "EN" : "中文";

      if (obState.step === 1) {
        mount.innerHTML = `
          <div class="ob-body">
            <img class="ob-app-icon" src="/assets/sf/brand-mark.png" alt="GradeForge">
            <h2 class="ob-title" id="obModalTitle">${escapeHtml(t("obStep1Title"))}</h2>
            <p class="ob-sub">${escapeHtml(t("obStep1Sub"))}</p>
            <div class="ob-features">
              <div class="ob-feat">
                <span class="ob-feat-badge"><span class="sf-icon sf-shield-check sf-19" aria-hidden="true"></span></span>
                <div><div class="ob-feat-title">${escapeHtml(t("obFeat1Title"))}</div><div class="ob-feat-desc">${escapeHtml(t("obFeat1Desc"))}</div></div>
              </div>
              <div class="ob-feat">
                <span class="ob-feat-badge"><span class="sf-icon sf-cpu sf-19" aria-hidden="true"></span></span>
                <div><div class="ob-feat-title">${escapeHtml(t("obFeat2Title"))}</div><div class="ob-feat-desc">${escapeHtml(t("obFeat2Desc"))}</div></div>
              </div>
              <div class="ob-feat">
                <span class="ob-feat-badge"><span class="sf-icon sf-checklist sf-19" aria-hidden="true"></span></span>
                <div><div class="ob-feat-title">${escapeHtml(t("obFeat3Title"))}</div><div class="ob-feat-desc">${escapeHtml(t("obFeat3Desc"))}</div></div>
              </div>
            </div>
            ${renderOnboardingDots()}
            <div class="ob-footer ob-footer-center">
              <button type="button" class="primary" id="obNext1Btn" style="min-width:190px;">${escapeHtml(t("obContinueBtn"))}</button>
            </div>
          </div>`;
        $("#obNext1Btn")?.addEventListener("click", () => { obState.step = 2; renderOnboardingStep(); });
        return;
      }

      if (obState.step === 2) {
        const prov = OB_PROVIDER_DEFAULTS[obState.provider] ? obState.provider : "deepseek";
        const isLocal = prov === "local_vlm";
        const ready = hasAnyConfiguredApiEngine();
        const hint = t(OB_PROVIDER_DEFAULTS[prov].hintKey);
        mount.innerHTML = `
          <form class="ob-body" id="obApiSetupForm">
            <h2 class="ob-title" id="obModalTitle">${escapeHtml(t("obStep2Title"))}</h2>
            <p class="ob-sub">${escapeHtml(t("obStep2Sub"))}</p>
            ${ready ? `<div class="ob-status-pill"><span class="dot ok"></span><span>${escapeHtml(t("obEngineReadyBadge"))}</span></div>` : ""}
            <div class="apple-inset-list ob-form-list">
              <label class="apple-list-row">
                <span class="apple-row-label">${escapeHtml(t("providerLabel"))}</span>
                <select id="obProviderSelect">
                  <option value="deepseek"${prov === "deepseek" ? " selected" : ""}>${escapeHtml(t("modalProvDeepseek"))}</option>
                  <option value="gemini"${prov === "gemini" ? " selected" : ""}>${escapeHtml(t("modalProvGemini"))}</option>
                  <option value="kimi"${prov === "kimi" ? " selected" : ""}>${escapeHtml(t("modalProvKimi"))}</option>
                  <option value="openai"${prov === "openai" ? " selected" : ""}>${escapeHtml(t("provOpenai"))}</option>
                  <option value="anthropic"${prov === "anthropic" ? " selected" : ""}>${escapeHtml(t("provAnthropic"))}</option>
                  <option value="local_vlm"${prov === "local_vlm" ? " selected" : ""}>${escapeHtml(t("modalProvLocalVlm"))}</option>
                </select>
              </label>
              <div class="apple-list-row" id="obKeyRow" ${isLocal ? "hidden" : ""}>
                <span class="apple-row-label">${escapeHtml(t("apiKeyLabel"))}</span>
                <input id="obApiKeyInput" type="password" placeholder="sk-..." autocomplete="off">
                <button type="button" class="ghost" id="obToggleKeyBtn" style="min-height:26px;padding:0 6px;flex:0 0 auto;">${escapeHtml(t("show"))}</button>
              </div>
            </div>
            <p class="ob-hint">${escapeHtml(hint)}</p>
            ${renderOnboardingDots()}
            <div class="ob-footer">
              <button type="button" class="ghost" id="obBack2Btn">${escapeHtml(t("obBackBtn"))}</button>
              <div class="actions">
                <button type="button" class="secondary" id="obSkip2Btn">${escapeHtml(t("obSkipSetupBtn"))}</button>
                <button type="submit" class="primary" id="obSave2Btn" style="min-height:36px;padding:0 18px;">${escapeHtml(t("obSaveContinueBtn"))}</button>
              </div>
            </div>
          </form>`;
        $("#obBack2Btn")?.addEventListener("click", () => { obState.step = 1; renderOnboardingStep(); });
        $("#obSkip2Btn")?.addEventListener("click", () => { obState.step = 3; renderOnboardingStep(); });
        $("#obProviderSelect")?.addEventListener("change", (e) => {
          obState.provider = e.target.value || "deepseek";
          renderOnboardingStep();
        });
        $("#obToggleKeyBtn")?.addEventListener("click", () => {
          const inp = $("#obApiKeyInput");
          if (!inp) return;
          const showing = inp.type === "text";
          inp.type = showing ? "password" : "text";
          $("#obToggleKeyBtn").textContent = showing ? t("show") : t("hide");
        });
        $("#obApiSetupForm")?.addEventListener("submit", async (e) => {
          e.preventDefault();
          const chosen = ($("#obProviderSelect")?.value || "deepseek").trim();
          const keyVal = ($("#obApiKeyInput")?.value || "").trim();
          if (chosen !== "local_vlm" && !keyVal) {
            if (hasAnyConfiguredApiEngine()) { obState.step = 3; renderOnboardingStep(); return; }
            $("#obApiKeyInput")?.focus();
            showToast(t("apiMissingHint"));
            return;
          }
          const presets = (state.apiConfig && state.apiConfig.presets) || {};
          const pDef = presets[chosen] || OB_PROVIDER_DEFAULTS[chosen] || OB_PROVIDER_DEFAULTS.deepseek;
          try {
            const cfg = await api("/api/api-config", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                provider: chosen,
                baseUrl: pDef.baseUrl,
                model: pDef.model,
                wireApi: pDef.wireApi || "chat_completions",
                apiKey: chosen === "local_vlm" ? "" : keyVal
              })
            });
            state.apiConfig = cfg;
            try { localStorage.setItem("gradeforgeOnboardingDone", "1"); } catch (_e) {}
            if (typeof renderApiConfigForm === "function") renderApiConfigForm(cfg);
            if (typeof refreshModels === "function") await refreshModels().catch(() => {});
            if (typeof populateModelSelects === "function" && cfg && cfg.provider && cfg.model) {
              populateModelSelects(`${cfg.provider}:${cfg.model}`);
            }
            if (typeof renderApiModeHint === "function") renderApiModeHint();
            if (typeof renderStatus === "function") renderStatus();
            showToast(t("apiKeySaved"));
            obState.step = 3;
            renderOnboardingStep();
          } catch (err) {
            showToast(err.message || String(err));
          }
        });
        return;
      }

      mount.innerHTML = `
        <div class="ob-body">
          <h2 class="ob-title" id="obModalTitle">${escapeHtml(t("obStep3Title"))}</h2>
          <p class="ob-sub">${escapeHtml(t("obStep3Sub"))}</p>
          <div class="ob-features">
            <div class="ob-feat">
              <span class="ob-feat-badge"><span class="sf-icon sf-doc-upload sf-19" aria-hidden="true"></span></span>
              <div><div class="ob-feat-title">${escapeHtml(t("obHow1Title"))}</div><div class="ob-feat-desc">${escapeHtml(t("obHow1Desc"))}</div></div>
            </div>
            <div class="ob-feat">
              <span class="ob-feat-badge"><span class="sf-icon sf-play sf-19" aria-hidden="true"></span></span>
              <div><div class="ob-feat-title">${escapeHtml(t("obHow2Title"))}</div><div class="ob-feat-desc">${escapeHtml(t("obHow2Desc"))}</div></div>
            </div>
            <div class="ob-feat">
              <span class="ob-feat-badge"><span class="sf-icon sf-download sf-19" aria-hidden="true"></span></span>
              <div><div class="ob-feat-title">${escapeHtml(t("obHow3Title"))}</div><div class="ob-feat-desc">${escapeHtml(t("obHow3Desc"))}</div></div>
            </div>
          </div>
          ${renderOnboardingDots()}
          <div class="ob-footer">
            <button type="button" class="ghost" id="obBack3Btn">${escapeHtml(t("obBackBtn"))}</button>
            <div class="actions">
              <button type="button" class="secondary" id="obSampleBtn">${escapeHtml(t("obTrySampleBtn"))}</button>
              <button type="button" class="primary" id="obDoneBtn" style="min-height:36px;padding:0 18px;">${escapeHtml(t("obGetStartedBtn"))}</button>
            </div>
          </div>
        </div>`;
      $("#obBack3Btn")?.addEventListener("click", () => { obState.step = 2; renderOnboardingStep(); });
      $("#obDoneBtn")?.addEventListener("click", () => closeAppleOnboardingModal(true));
      $("#obSampleBtn")?.addEventListener("click", () => {
        closeAppleOnboardingModal(true);
        if (typeof activateTab === "function") activateTab("mark");
        const det = $("#runSampleButton")?.closest("details");
        if (det && !det.open) det.open = true;
        if (hasAnyConfiguredApiEngine()) $("#runSampleButton")?.click();
        else showToast(t("apiMissingHint"));
      });
    }

    function bindAppleOnboarding() {
      $("#closeOnboardingBtn")?.addEventListener("click", () => closeAppleOnboardingModal(true));
      $("#moreOpenTutorialBtn")?.addEventListener("click", () => openAppleOnboardingModal(true));
      $("#prefOpenTutorialBtn")?.addEventListener("click", () => openAppleOnboardingModal(true));
      $("#obLangSwitchBtn")?.addEventListener("click", () => {
        if (typeof switchUiLanguage === "function") switchUiLanguage(state.language === "zh" ? "en" : "zh");
        renderOnboardingStep();
      });
      const modal = $("#appleOnboardingModal");
      if (modal) {
        modal.addEventListener("click", (e) => {
          if (e.target === modal) closeAppleOnboardingModal(true);
        });
      }
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && modal && !modal.hidden) closeAppleOnboardingModal(true);
      });
    }

    if (typeof window !== "undefined") {
      window.openAppleOnboardingModal = openAppleOnboardingModal;
      window.closeAppleOnboardingModal = closeAppleOnboardingModal;
      window.persistOnboardingCompleted = persistOnboardingCompleted;
      window.maybeShowStartupOnboarding = maybeShowStartupOnboarding;
      window.bindAppleOnboarding = bindAppleOnboarding;
    }
