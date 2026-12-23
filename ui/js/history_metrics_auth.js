// GradeForge v6.2.1 — Classic History, Rules, Feedback & Auth Recovery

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
      const isStringId = typeof idOrIndex === "string" && idOrIndex.trim() && !/^\d+$/.test(idOrIndex.trim());
      if (isStringId) {
        const wantedId = idOrIndex.trim();
        item = (state.history || []).find((r) => r.id === wantedId) || null;
        if (!item) {
          item = state.historyCache.get(wantedId) || null;
        }
        if (!item) {
          try {
            item = await api(`/api/history/${encodeURIComponent(wantedId)}`);
            if (item && item.id) state.historyCache.set(item.id, item);
          } catch (err) {
            showToast((err && err.message) || String(err));
            return;
          }
        }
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
      ["paperCode", "examBoard", "examSession", "uploadedAt", "uploadedDate"].forEach((k) => {
        if (fullItem[k] && !auditObj[k]) auditObj[k] = fullItem[k];
      });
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
      const recentSig = `${state.language}|${rows.slice(0, 6).map((r) => `${r.id}:${r.awardedMarks}/${r.maxMarks}`).join(",")}`;
      if (!state.result && !state.jobStatus.active && typeof renderResult === "function" && state._lastRecentIdleSig !== recentSig) {
        renderResult(null);
      }
      const boardFilter = String(state.historyBoard || "ALL");
      const sortBy = String(state.historySort || "relevance");
      const reviewOnly = Boolean(state.historyReviewOnly);
      const historyDomSig = `${state.language}|${state.activeHistoryId || ""}|${state.historyQuery || ""}|${state.historySubject || "ALL"}|${boardFilter}|${sortBy}|${reviewOnly ? "1" : "0"}|${rows.map((r) => `${r.id}:${r.awardedMarks}/${r.maxMarks}:${r.studentName || ""}:${r.paperTitle || ""}:${r.paperCode || ""}:${r.examBoard || ""}:${r.uploadedDate || ""}`).join(",")}`;
      if (list && state._lastHistoryDomSig === historyDomSig && list.childElementCount > 0) {
        return;
      }
      state._lastHistoryDomSig = historyDomSig;
      const hsApi = typeof window !== "undefined" ? window.GradeForgeHistorySearch : null;
      const facets = hsApi && hsApi.extractHistoryFacetOptions ? hsApi.extractHistoryFacetOptions(rows) : { boards: [], subjects: [], topCodes: [], reviewCount: 0 };

      const boardSel = $("#historyBoardFilter");
      if (boardSel) {
        const curBoard = String(state.historyBoard || "ALL");
        const nextOpts = [`<option value="ALL">${escapeHtml(t("allBoards") || "All Boards")}</option>`]
          .concat(facets.boards.map((b) => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`));
        const optSig = nextOpts.join("");
        if (boardSel.dataset.optSig !== optSig) {
          boardSel.innerHTML = optSig;
          boardSel.dataset.optSig = optSig;
        }
        boardSel.value = facets.boards.includes(curBoard) ? curBoard : "ALL";
      }
      const subjSel = $("#historySubjectFilter");
      if (subjSel && Array.isArray(facets.subjects) && facets.subjects.length) {
        const curSubj = String(state.historySubject || "ALL");
        const existingVals = new Set(Array.from(subjSel.options).map((o) => o.value));
        facets.subjects.forEach((s) => {
          if (s && !existingVals.has(s)) {
            const opt = document.createElement("option");
            opt.value = s;
            opt.textContent = translateSubject(s);
            subjSel.appendChild(opt);
            existingVals.add(s);
          }
        });
        subjSel.value = existingVals.has(curSubj) ? curSubj : "ALL";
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

      const chipsEl = $("#historyFilterChips");
      const query = String(state.historyQuery || "").trim();
      const subjFilter = String(state.historySubject || "ALL");
      const hasActiveFilter = Boolean(query || subjFilter !== "ALL" || boardFilter !== "ALL" || reviewOnly);

      if (chipsEl) {
        if (!totalCount) {
          chipsEl.hidden = true;
          chipsEl.innerHTML = "";
        } else {
          const chipBtns = [];
          if (facets.reviewCount > 0 || reviewOnly) {
            chipBtns.push(`<button type="button" class="history-chip ${reviewOnly ? "is-active" : ""}" data-hchip="review">${escapeHtml(t("needsReviewChip") || "Needs Review")} (${facets.reviewCount})</button>`);
          }
          facets.topCodes.forEach((code) => {
            const active = query.toLowerCase().includes(code.toLowerCase());
            chipBtns.push(`<button type="button" class="history-chip mono ${active ? "is-active" : ""}" data-hchip-code="${escapeHtml(code)}">${escapeHtml(code)}</button>`);
          });
          if (hasActiveFilter) {
            chipBtns.push(`<button type="button" class="history-chip is-reset" data-hchip="reset">${escapeHtml(t("resetFiltersBtn") || "Reset")}</button>`);
          }
          chipsEl.hidden = chipBtns.length === 0;
          chipsEl.innerHTML = chipBtns.join("");
          if (chipsEl.dataset.bound !== "1") {
            chipsEl.dataset.bound = "1";
            chipsEl.addEventListener("click", (ev) => {
              const btn = ev.target instanceof Element ? ev.target.closest("[data-hchip],[data-hchip-code]") : null;
              if (!btn) return;
              if (btn.dataset.hchip === "review") {
                state.historyReviewOnly = !state.historyReviewOnly;
              } else if (btn.dataset.hchip === "reset") {
                state.historyQuery = "";
                state.historySubject = "ALL";
                state.historyBoard = "ALL";
                state.historyReviewOnly = false;
                state.historySort = "relevance";
                if ($("#historySearchInput")) $("#historySearchInput").value = "";
                if ($("#historySubjectFilter")) $("#historySubjectFilter").value = "ALL";
                if ($("#historyBoardFilter")) $("#historyBoardFilter").value = "ALL";
                if ($("#historySortSelect")) $("#historySortSelect").value = "relevance";
              } else if (btn.dataset.hchipCode) {
                const code = btn.dataset.hchipCode;
                state.historyQuery = String(state.historyQuery || "").trim().toLowerCase() === code.toLowerCase() ? "" : code;
                if ($("#historySearchInput")) $("#historySearchInput").value = state.historyQuery;
              }
              renderHistory();
            });
          }
        }
      }

      if (!totalCount) {
        list.innerHTML = `<div class="empty">${SVG.emptyHistory}<div class="empty-sub">${escapeHtml(t("noHistory"))}</div></div>`;
        return;
      }

      const filtered = hsApi && hsApi.searchHistoryRows
        ? hsApi.searchHistoryRows(rows, { query, subject: subjFilter, examBoard: boardFilter, needsReviewOnly: reviewOnly, sortBy })
        : rows.map((row, index) => ({ row, index, matchTerms: [] })).filter(({ row }) => {
          if (subjFilter !== "ALL" && String(row.subject || "General") !== subjFilter) return false;
          if (!query) return true;
          const hay = [row.studentName, row.paperTitle, row.paperCode, row.examBoard, row.subject, row.engine, row.createdAt, row.uploadedDate].map((x) => String(x || "").toLowerCase()).join(" ");
          return hay.includes(query.toLowerCase());
        });

      if (!filtered.length) {
        list.innerHTML = `<div class="empty">${SVG.emptyHistory}<div class="empty-sub">${escapeHtml(t("noMatchingPapers"))}</div></div>`;
        return;
      }

      const hl = (txt, terms) => (hsApi && hsApi.highlightHistoryText ? hsApi.highlightHistoryText(txt, terms) : escapeHtml(txt));
      const countNoteHtml = hasActiveFilter
        ? `<div class="small muted history-result-count">${escapeHtml((t("showingResultsCount") || "Showing {n} of {total}").replace("{n}", String(filtered.length)).replace("{total}", String(totalCount)))}</div>`
        : "";
      list.innerHTML = countNoteHtml + filtered.map(({ row, index, matchTerms = [] }, pos) => {
        const stCol = computeStatusColor(row.awardedMarks, row.maxMarks);
        const pct = Math.round((Number(row.awardedMarks || 0) / Math.max(0.5, Number(row.maxMarks || 100))) * 100);
        const isCurrent = Boolean(state.activeHistoryId && row.id === state.activeHistoryId);
        const audit = row.audit && typeof row.audit === "object" ? row.audit : {};
        const paperCode = String(row.paperCode || audit.paperCode || "").trim();
        const examBoard = String(row.examBoard || audit.examBoard || "").trim();
        const examSession = String(row.examSession || audit.examSession || "").trim();
        const uploadedDate = String(row.uploadedDate || audit.uploadedDate || String(row.uploadedAt || audit.uploadedAt || row.createdAt || "").slice(0, 10)).trim();
        const pills = [];
        if (paperCode) pills.push(`<span class="history-code-pill mono">${hl(paperCode, matchTerms)}</span>`);
        if (examBoard) pills.push(`<span class="history-board-pill">${hl(examBoard, matchTerms)}</span>`);
        if (examSession) pills.push(`<span class="history-session-pill">${hl(examSession, matchTerms)}</span>`);
        if (row.needsReview || row.definitelyNeedsHumanRevision) {
          pills.push(`<span class="history-review-pill">${escapeHtml(t("needsReviewChip") || "Needs Review")}</span>`);
        }
        const dateLabel = uploadedDate
          ? `${escapeHtml(t("uploadedLabel") || "Uploaded")} ${escapeHtml(uploadedDate)}`
          : escapeHtml(formatCleanHistoryDate(row.createdAt));
        return `
          <article class="history-row-card ${isCurrent ? "is-active-history" : ""}" style="--stagger-i:${Math.min(pos, 10)};" data-history-index="${index}" data-history-id="${escapeHtml(row.id || "")}">
            <div class="dz-title-group" style="flex:1 1 auto;">
              <span class="recent-doc-icon" aria-hidden="true">${SVG.docSheet}</span>
              <div style="min-width:0;flex:1 1 auto;">
                <div class="strong" style="font-size:14px;">${hl(formatHistoryTitle(row), matchTerms)}</div>
                ${pills.length ? `<div class="history-meta-row">${pills.join("")}</div>` : ""}
                <div class="small muted history-date-meta" style="margin-top:3px;">
                  ${hl(translateSubject(row.subject || "General"), matchTerms)} · ${dateLabel}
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

      ensureHistoryListDelegation(list);
      if (typeof ScrollDockController !== "undefined") {
        ScrollDockController.invalidate();
        ScrollDockController.syncListeners();
      }
    }

    function ensureHistoryListDelegation(list) {
      if (!list || list.dataset.historyDelegated === "1") return;
      list.dataset.historyDelegated = "1";
      list.addEventListener("click", (event) => {
        const target = event.target instanceof Element ? event.target : null;
        if (!target) return;
        const delBtn = target.closest("[data-delete-history]");
        if (delBtn) {
          event.stopPropagation();
          const delId = delBtn.dataset.deleteHistory;
          if (state.activeHistoryId === delId) state.activeHistoryId = null;
          deleteHistoryItem(delId).catch((error) => showToast(error.message || String(error)));
          return;
        }
        const openBtn = target.closest("[data-open-history]");
        if (openBtn) {
          event.stopPropagation();
          openHistoryEntry(openBtn.dataset.openHistory);
          return;
        }
        const rowEl = target.closest("[data-history-index]");
        if (rowEl) {
          openHistoryEntry(rowEl.dataset.historyId || Number(rowEl.dataset.historyIndex));
        }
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
      if (typeof ScrollDockController !== "undefined") {
        ScrollDockController.invalidate();
        ScrollDockController.syncListeners();
      }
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
      if (typeof ScrollDockController !== "undefined") {
        ScrollDockController.invalidate();
        ScrollDockController.syncListeners();
      }
    }

    function reviewStatusLabel(status) {
      const key = String(status || "open").toLowerCase();
      return key === "reviewed" ? t("reviewReviewed") : (key === "dismissed" ? t("reviewDismissed") : t("reviewOpen"));
    }

    function resetBatchSession({ keepUploadOpen = true } = {}) {
      const form = $("#batchForm");
      if (form) form.reset();
      ["batchStudentPapersList", "batchMarkSchemeList", "batchQuestionPaperList", "batchMarkerSpecsList"].forEach((id) => {
        const node = document.getElementById(id);
        if (node) node.textContent = "";
      });
      state.batchResult = null;
      if (typeof setBatchUploadCollapsed === "function") {
        setBatchUploadCollapsed(!keepUploadOpen);
      } else {
        state.batchUploadCollapsed = !keepUploadOpen;
        const panel = $("#batchUploadPanel");
        if (panel) panel.hidden = !keepUploadOpen;
      }
      updateDropzoneStates();
      populateModelSelects();
      if (typeof renderBatchResult === "function") renderBatchResult(null);
      if (typeof renderPersistentSessionBar === "function") renderPersistentSessionBar();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
    if (typeof window !== "undefined") {
      window.resetBatchSession = resetBatchSession;
    }

    function ensureReviewQueueDelegation(panel) {
      if (!panel || panel.dataset.delegatedBound === "1") return;
      panel.dataset.delegatedBound = "1";
      panel.addEventListener("click", async (e) => {
        const target = e.target instanceof Element ? e.target : null;
        if (!target) return;
        const statusBtn = target.closest("[data-review-status]");
        if (statusBtn) {
          updateReviewStatus(statusBtn.dataset.reviewId, statusBtn.dataset.reviewStatus).catch((err) => showToast((err && err.message) || String(err)));
          return;
        }
        const delBtn = target.closest("[data-delete-review]");
        if (delBtn) {
          e.stopPropagation();
          deleteReviewItem(delBtn.dataset.deleteReview).catch((err) => showToast((err && err.message) || String(err)));
          return;
        }
        const clearBtn = target.closest("[data-clear-reviews]");
        if (clearBtn) {
          e.stopPropagation();
          const scope = clearBtn.dataset.clearReviews === "all" ? "" : (clearBtn.dataset.clearReviews || "");
          clearReviews(scope).catch((err) => showToast((err && err.message) || String(err)));
          return;
        }
        const openBtn = target.closest("[data-open-review]");
        if (openBtn) {
          const rows = Array.isArray(state.reviews) ? state.reviews : [];
          const row = rows.find((item) => item.id === openBtn.dataset.openReview);
          if (!row || !row.historyId) return;
          await openHistoryEntry(row.historyId);
          if (row.questionNumber) {
            const qKey = String(row.questionNumber);
            if (typeof state._setCardExpandedState === "function") {
              state._setCardExpandedState(qKey, true);
            }
            if (typeof focusQuestionInWorkbench === "function") {
              setTimeout(() => focusQuestionInWorkbench(qKey, { scroll: true, pointId: row.pointId || null }), 90);
            }
          }
        }
      });
    }

    function renderReviews() {
      const panel = $("#reviewQueuePanel");
      if (!panel) return;
      ensureReviewQueueDelegation(panel);
      const rows = Array.isArray(state.reviews) ? state.reviews : [];
      const activeRows = rows.filter((row) => String(row.status || "open") !== "dismissed");
      const openRows = activeRows.filter((row) => String(row.status || "open") === "open");
      const displayRows = openRows.length ? openRows : activeRows.slice(0, 6);
      const domSig = `${state.language}|${rows.length}|${activeRows.length}|${openRows.length}|${displayRows.map((r) => `${r.id}:${r.status || "open"}:${r.questionNumber}:${r.pointId || ""}`).join(",")}`;
      if (state._lastReviewsDomSig === domSig && panel.childElementCount > 0) {
        if (typeof syncSavedReviewButtonsDom === "function") syncSavedReviewButtonsDom();
        return;
      }
      state._lastReviewsDomSig = domSig;
      if (!displayRows.length) {
        panel.innerHTML = `<div class="empty" style="min-height:110px;padding:14px 8px;">${SVG.emptyHistory}<div class="empty-sub">${escapeHtml(t("noSavedReviews"))}</div></div>`;
        if (typeof syncSavedReviewButtonsDom === "function") syncSavedReviewButtonsDom();
        return;
      }
      panel.innerHTML = `
        <div class="panel-header" style="padding:0 0 9px;">
          <div><h3 class="panel-title">${escapeHtml(t("reviewQueue"))}</h3><div class="small muted">${escapeHtml(t("reviewQueueSub"))}</div></div>
          <div class="actions" style="gap:8px;">
            <span class="badge-mini">${openRows.length} ${escapeHtml(t("reviewOpen"))}</span>
            <button class="danger" type="button" data-clear-reviews="all" style="min-height:26px;padding:0 9px;font-size:11.5px;">${escapeHtml(t("clearReviewsBtn") || "Clear All")}</button>
          </div>
        </div>
        <div class="stack" style="gap:7px;">
          ${displayRows.map((row) => {
            const status = String(row.status || "open");
            const target = `${row.studentName || t("studentCol")} · ${row.paperTitle || t("markedPaperFallback")}`;
            const point = row.markCode || row.pointId || t("reviewQuestion");
            return `<article class="history-row-card" style="cursor:default;">
              <div style="min-width:0;flex:1 1 auto;">
                <div class="actions" style="gap:6px;"><span class="badge-mini mono">Q${escapeHtml(row.questionNumber || "?")}</span><span class="badge-mini">${escapeHtml(point)}</span><span class="badge-mini">${escapeHtml(reviewStatusLabel(status))}</span></div>
                <div class="strong" style="margin-top:5px;">${escapeHtml(target)}</div>
                <div class="small muted" style="margin-top:2px;">${escapeHtml(row.requirement || row.reason || "")}</div>
              </div>
              <div class="actions" style="flex:0 0 auto;">
                <button class="secondary" type="button" data-open-review="${escapeHtml(row.id || "")}" style="min-height:28px;padding:0 9px;font-size:12px;">${escapeHtml(t("openSavedPaper"))}</button>
                ${status === "open" ? `<button class="ghost" type="button" data-review-status="reviewed" data-review-id="${escapeHtml(row.id || "")}" style="min-height:28px;padding:0 8px;font-size:12px;">${escapeHtml(t("markReviewed"))}</button>` : `<button class="ghost" type="button" data-review-status="open" data-review-id="${escapeHtml(row.id || "")}" style="min-height:28px;padding:0 8px;font-size:12px;">${escapeHtml(t("reopenReview"))}</button>`}
                ${status === "open" ? `<button class="ghost" type="button" data-review-status="dismissed" data-review-id="${escapeHtml(row.id || "")}" style="min-height:28px;padding:0 8px;font-size:12px;">${escapeHtml(t("dismissReview"))}</button>` : ""}
                <button class="danger" type="button" data-delete-review="${escapeHtml(row.id || "")}" title="${escapeHtml(t("deleteReviewAria") || "Delete")}" aria-label="${escapeHtml(t("deleteReviewAria") || "Delete")}" style="min-height:28px;padding:0 9px;font-size:12px;">×</button>
              </div>
            </article>`;
          }).join("")}
        </div>`;
      if (typeof syncSavedReviewButtonsDom === "function") syncSavedReviewButtonsDom();
    }

    function findOpenReviewItem(questionNumber, pointId = "") {
      const historyId = state.activeHistoryId || (state.result && state.result.audit && state.result.audit.historyId) || "";
      const qStr = String(questionNumber || "");
      const ptStr = String(pointId || "");
      const rows = Array.isArray(state.reviews) ? state.reviews : [];
      return rows.find((row) => (
        String(row.status || "open") === "open"
        && (!historyId || row.historyId === historyId)
        && String(row.questionNumber || "") === qStr
        && String(row.pointId || "") === ptStr
      )) || null;
    }

    function syncSavedReviewButtonsDom() {
      const rows = Array.isArray(state.reviews) ? state.reviews : [];
      const openCount = rows.filter((r) => String(r.status || "open") === "open").length;
      const qBtn = $("#openReviewQueueBtn");
      if (qBtn) {
        const badge = qBtn.querySelector(".review-queue-count");
        if (openCount > 0) {
          if (badge) {
            badge.textContent = String(openCount);
          } else {
            const span = document.createElement("span");
            span.className = "review-queue-count";
            span.textContent = String(openCount);
            qBtn.appendChild(span);
          }
        } else if (badge) {
          badge.remove();
        }
      }
      $$("#resultPanel [data-save-review]").forEach((btn) => {
        const qKey = btn.dataset.reviewQ || "";
        const ptId = btn.dataset.reviewPoint || "";
        const isCompact = btn.classList.contains("is-compact");
        const saved = Boolean(findOpenReviewItem(qKey, ptId));
        btn.classList.toggle("is-saved", saved);
        btn.setAttribute("aria-pressed", saved ? "true" : "false");
        btn.setAttribute("title", saved ? t("savedForReview") : t("saveForReview"));
        const icon = btn.querySelector(".sf-icon");
        if (icon) {
          icon.classList.toggle("sf-check-circle", saved);
          icon.classList.toggle("sf-book", !saved);
        }
        const label = btn.querySelector("span:last-child");
        if (label && label !== icon) {
          label.textContent = isCompact
            ? (saved ? t("savedReviewShort") : t("saveReviewShort"))
            : (saved ? t("savedForReview") : t("saveForReview"));
        }
      });
    }

    async function updateReviewStatus(id, status) {
      if (!id) return;
      await api(`/api/reviews/${encodeURIComponent(id)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status })
      });
      state._lastReviewsDomSig = "";
      await Promise.all([refreshReviews(), refreshStatus()]);
      syncSavedReviewButtonsDom();
    }

    async function deleteReviewItem(id) {
      if (!id) return;
      await api(`/api/reviews/${encodeURIComponent(id)}`, { method: "DELETE" });
      state._lastReviewsDomSig = "";
      await Promise.all([refreshReviews(), refreshStatus()]);
      syncSavedReviewButtonsDom();
      showToast(t("removedFromReview"));
    }

    async function clearReviews(status = "") {
      const url = status ? `/api/reviews?status=${encodeURIComponent(status)}` : "/api/reviews";
      await api(url, { method: "DELETE" });
      state._lastReviewsDomSig = "";
      await Promise.all([refreshReviews(), refreshStatus()]);
      syncSavedReviewButtonsDom();
      showToast(t("reviewsCleared") || "Saved reviews cleared.");
    }

    async function saveReviewItem(questionNumber, pointId = "") {
      const historyId = state.activeHistoryId || (state.result && state.result.audit && state.result.audit.historyId);
      if (!historyId || !state.result) {
        showToast(t("reviewNeedsSavedHistory"));
        return;
      }
      const ptStr = String(pointId || "");
      const existing = findOpenReviewItem(questionNumber, ptStr);
      if (existing && existing.id) {
        await api(`/api/reviews/${encodeURIComponent(existing.id)}`, { method: "DELETE" });
        state._lastReviewsDomSig = "";
        await Promise.all([refreshReviews(), refreshStatus()]);
        syncSavedReviewButtonsDom();
        showToast(t("removedFromReview"));
        return;
      }
      const row = (state.result.breakdown || []).find((item) => String(item.questionNumber) === String(questionNumber));
      if (!row) return;
      let payload;
      if (ptStr) {
        const point = (row.pointLedger || []).find((item) => String(item.pointId || "") === ptStr);
        if (!point) return;
        payload = {
          historyId,
          questionNumber: row.questionNumber,
          pointId: point.pointId,
          markCode: point.markCode,
          requirement: point.requirement,
          reason: point.rationale || row.studentComment || row.reasoning,
          paperTitle: $("#paperTitleInput")?.value || state.previousSession?.paperTitle || state.currentSession?.paperTitle || "Assessment",
          studentName: $("#studentNameInput")?.value || state.previousSession?.studentName || state.currentSession?.studentName || "Student",
          subject: state.result.subject || "General"
        };
      } else {
        payload = {
          historyId,
          questionNumber: row.questionNumber,
          pointId: "",
          markCode: `${number(row.marks)}/${number(row.maxQuestionMarks)}`,
          requirement: (Array.isArray(row.missingPoints) && row.missingPoints[0]) || "",
          reason: row.studentComment || row.reasoning || "",
          paperTitle: $("#paperTitleInput")?.value || state.previousSession?.paperTitle || state.currentSession?.paperTitle || "Assessment",
          studentName: $("#studentNameInput")?.value || state.previousSession?.studentName || state.currentSession?.studentName || "Student",
          subject: state.result.subject || "General"
        };
      }
      await api("/api/reviews", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      state._lastReviewsDomSig = "";
      await Promise.all([refreshReviews(), refreshStatus()]);
      syncSavedReviewButtonsDom();
      showToast(t("savedForReview"));
    }

    function getStoredAuthToken() {
      return sessionStorage.getItem("gradeforgeAuthToken") || "";
    }

    function authHeaders(extra = {}) {
      const tok = getStoredAuthToken();
      return tok ? Object.assign({}, extra, { "X-GradeForge-Token": tok }) : Object.assign({}, extra);
    }

    const ERROR_COPY = {
      en: {
        api_auth: { title: "API Key Not Accepted", hint: "Open Settings › API Keys & Models and re-enter the key for this provider." },
        api_quota: { title: "Provider Balance Exhausted", hint: "Top up the provider account, or switch to another engine in the model menu." },
        api_rate_limit: { title: "Provider Is Busy", hint: "Too many requests in a short time. Wait a moment, then try again." },
        api_unavailable: { title: "Provider Temporarily Unavailable", hint: "The AI service didn't respond correctly. Try again in a minute." },
        api_timeout: { title: "Request Timed Out", hint: "The AI service took too long to answer. Try again, or choose a faster model." },
        network: { title: "No Connection to the AI Service", hint: "Check your internet connection or proxy settings, then try again." },
        api_not_configured: { title: "API Not Set Up", hint: "Add an API key in Settings › API Keys & Models before marking." },
        api_bad_response: { title: "Unexpected Response", hint: "The AI returned an incomplete answer. Trying again usually fixes this." },
        document_unreadable: { title: "Couldn't Read a Document", hint: "Make sure the file isn't password-protected or damaged, then upload it again." },
        invalid_input: { title: "Check Your Inputs", hint: "One of the fields or files needs attention." },
        out_of_memory: { title: "Not Enough Memory", hint: "Close other apps or mark fewer pages at once, then try again." },
        interrupted: { title: "Marking Was Interrupted", hint: "GradeForge restarted while this paper was being marked. Start marking again." },
        client_timeout: { title: "GradeForge Isn't Responding", hint: "The local engine took too long to reply. Try again in a moment." },
        internal: { title: "Something Went Wrong", hint: "Copy the details and check Settings › Engine Logs." },
        _ui: {
          copy: "Copy Details", ok: "OK", retry: "Try Again", copied: "Details copied", ref: "Reference",
          reconnecting: "Reconnecting to GradeForge…",
          requestTimeout: "GradeForge took too long to respond.",
          networkOffline: "Can't reach the GradeForge engine."
        }
      },
      zh: {
        api_auth: { title: "API 密钥未通过验证", hint: "请打开「设置 › API 密钥与模型」，重新输入该服务商的密钥。" },
        api_quota: { title: "服务商余额不足", hint: "请为服务商账户充值，或在模型菜单中切换其他引擎。" },
        api_rate_limit: { title: "服务商请求繁忙", hint: "短时间内请求过多，请稍候再试。" },
        api_unavailable: { title: "服务商暂时不可用", hint: "AI 服务暂未正常响应，请一分钟后重试。" },
        api_timeout: { title: "请求超时", hint: "AI 服务响应时间过长，请重试或选择更快的模型。" },
        network: { title: "无法连接 AI 服务", hint: "请检查网络连接或代理设置后重试。" },
        api_not_configured: { title: "尚未配置 API", hint: "开始批改前，请在「设置 › API 密钥与模型」中添加 API 密钥。" },
        api_bad_response: { title: "响应异常", hint: "AI 返回的内容不完整，重试通常即可解决。" },
        document_unreadable: { title: "无法读取文档", hint: "请确认文件未加密或损坏，然后重新上传。" },
        invalid_input: { title: "请检查输入", hint: "部分字段或文件需要修改。" },
        out_of_memory: { title: "内存不足", hint: "请关闭其他应用或减少单次批改的页数后重试。" },
        interrupted: { title: "批改已中断", hint: "批改过程中 GradeForge 已重启，请重新开始批改。" },
        client_timeout: { title: "GradeForge 未响应", hint: "本地引擎响应超时，请稍后重试。" },
        internal: { title: "出现了问题", hint: "请复制下方详情，并查看「设置 › 引擎日志」。" },
        _ui: {
          copy: "拷贝详情", ok: "好", retry: "重试", copied: "详情已拷贝", ref: "参考编号",
          reconnecting: "正在重新连接 GradeForge…",
          requestTimeout: "GradeForge 响应超时。",
          networkOffline: "无法连接 GradeForge 引擎。"
        }
      }
    };

    function errCopy(key) {
      const lang = state.language === "zh" ? ERROR_COPY.zh : ERROR_COPY.en;
      return (lang._ui && lang._ui[key]) || ERROR_COPY.en._ui[key] || "";
    }

    function errEntry(code) {
      const lang = state.language === "zh" ? ERROR_COPY.zh : ERROR_COPY.en;
      return lang[code] || lang.internal || ERROR_COPY.en.internal;
    }

    async function api(path, options = {}) {
      const timeoutMs = Object.prototype.hasOwnProperty.call(options, "timeoutMs") ? Number(options.timeoutMs) : 60000;
      const opts = Object.assign({ credentials: "same-origin" }, options);
      delete opts.timeoutMs;
      opts.headers = authHeaders(options.headers || {});
      let controller = null;
      let timerId = null;
      if (!opts.signal && timeoutMs > 0 && typeof AbortController !== "undefined") {
        controller = new AbortController();
        opts.signal = controller.signal;
        timerId = setTimeout(() => controller.abort(), timeoutMs);
      }
      let response;
      try {
        response = await fetch(path, opts);
      } catch (err) {
        const isAbort = Boolean(err && err.name === "AbortError");
        const wrapped = new Error(errCopy(isAbort ? "requestTimeout" : "networkOffline"));
        wrapped.code = isAbort ? "client_timeout" : "network";
        wrapped.transient = true;
        wrapped.retryable = true;
        throw wrapped;
      } finally {
        if (timerId) clearTimeout(timerId);
      }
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
        const err = new Error(formatApiErrorDetail(data.detail || data.error, `HTTP ${response.status}`));
        err.status = response.status;
        err.code = data.errorCode || "";
        err.errorId = data.errorId || "";
        err.hint = data.errorHint || "";
        err.retryable = Boolean(data.retryable);
        err.transient = [502, 503, 504].includes(response.status);
        throw err;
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
              pollBatchJob(activeJob.id).catch((e) => presentError(e));
            } else {
              startJobProgress({ kind: "single", stage: activeJob.stage || t("resumingStage"), pct: activeJob.progress || 15, title: `${activeJob.studentName || t("studentCol")} — ${activeJob.paperTitle || t("markedPaperFallback")}` });
              pollJob(activeJob.id, activeJob).catch((e) => presentError(e));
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
      const duration = Math.min(8000, Math.max(3200, 1800 + String(message || "").length * 45));
      state.toastTimer = setTimeout(() => toast.classList.remove("show"), duration);
    }

    let _activeErrorInfo = null;
    let _activeErrorRetry = null;

    function errorDetailsText(info) {
      const i = info || {};
      const ver = (state.status && state.status.version) || "";
      return [
        `GradeForge${ver ? ` ${ver}` : ""}`,
        `Reference: ${i.errorId || "none"}`,
        `Code: ${i.code || "internal"}`,
        `Message: ${i.message || ""}`,
        `Time: ${new Date().toISOString()}`
      ].join("\n");
    }

    async function copyTextToClipboard(text) {
      let copied = false;
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        try {
          await navigator.clipboard.writeText(text);
          copied = true;
        } catch (_e) {}
      }
      if (!copied && document.body) {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try { copied = document.execCommand("copy"); } catch (_e) {}
        document.body.removeChild(ta);
      }
      if (copied) showToast(errCopy("copied"));
    }

    function closeErrorSheet() {
      _activeErrorRetry = null;
      const modal = $("#errorSheetModal");
      if (modal) setAppleModalOpen(modal, false);
    }

    function showErrorSheet({ code = "", message = "", hint = "", errorId = "", retryable = false, onRetry = null } = {}) {
      const modal = $("#errorSheetModal");
      if (!modal) {
        showToast(message || t("error"));
        return;
      }
      const lang = state.language === "zh" ? ERROR_COPY.zh : ERROR_COPY.en;
      const entry = errEntry(code || "internal");
      const titleEl = $("#errorSheetTitle");
      const msgEl = $("#errorSheetMessage");
      const hintEl = $("#errorSheetHint");
      const refEl = $("#errorSheetRef");
      const okBtn = $("#errorSheetOkButton");
      const retryBtn = $("#errorSheetRetryButton");
      const copyBtn = $("#errorSheetCopyButton");
      if (titleEl) titleEl.textContent = entry.title;
      if (msgEl) msgEl.textContent = message || entry.title;
      if (hintEl) hintEl.textContent = (code && lang[code] ? entry.hint : (hint || entry.hint)) || "";
      if (refEl) {
        refEl.hidden = !errorId;
        refEl.textContent = errorId ? `${errCopy("ref")}: ${errorId}` : "";
      }
      if (okBtn) okBtn.textContent = errCopy("ok");
      if (retryBtn) retryBtn.textContent = errCopy("retry");
      if (copyBtn) copyBtn.textContent = errCopy("copy");
      const canRetry = Boolean(retryable && typeof onRetry === "function");
      _activeErrorInfo = { code: code || "internal", message: message || "", errorId: errorId || "" };
      _activeErrorRetry = canRetry ? onRetry : null;
      if (retryBtn) retryBtn.hidden = !canRetry;
      if (okBtn) {
        okBtn.classList.toggle("primary", !canRetry);
        okBtn.classList.toggle("secondary", canRetry);
      }
      if (!modal.dataset.bound) {
        modal.dataset.bound = "1";
        okBtn?.addEventListener("click", closeErrorSheet);
        retryBtn?.addEventListener("click", () => {
          const cb = _activeErrorRetry;
          closeErrorSheet();
          if (cb) cb();
        });
        copyBtn?.addEventListener("click", () => copyTextToClipboard(errorDetailsText(_activeErrorInfo)));
        modal.addEventListener("click", (e) => { if (e.target === modal) closeErrorSheet(); });
        document.addEventListener("keydown", (e) => {
          if (e.key === "Escape" && !modal.hidden) closeErrorSheet();
        });
      }
      setAppleModalOpen(modal, true);
      const focusTarget = canRetry ? retryBtn : okBtn;
      if (focusTarget) setTimeout(() => focusTarget.focus(), 40);
    }

    function jobError(job) {
      const j = job || {};
      const err = new Error(j.error || t("markingFailed"));
      err.code = j.errorCode || (j.status === "interrupted" ? "interrupted" : "");
      err.hint = j.errorHint || "";
      err.errorId = j.errorId || "";
      err.retryable = j.status === "interrupted" ? true : Boolean(j.retryable);
      return err;
    }

    function presentError(error, { retry } = {}) {
      if (!error || error.presented) return;
      error.presented = true;
      const message = (error && error.message) || String(error || t("error"));
      const code = (error && error.code) || "";
      const errorId = (error && error.errorId) || "";
      const hint = (error && error.hint) || "";
      const retryable = Boolean(error && error.retryable);
      if (code || errorId || message.length > 90) {
        showErrorSheet({ code, message, hint, errorId, retryable, onRetry: retry });
      } else {
        showToast(message);
      }
    }

    function pollJobUntilDone(jobId, timerKey, onProgress) {
      if (state[timerKey]) {
        clearTimeout(state[timerKey]);
        state[timerKey] = null;
      }
      const tokenKey = `${timerKey}Token`;
      const myToken = (Number(state[tokenKey]) || 0) + 1;
      state[tokenKey] = myToken;
      let failures = 0;

      return new Promise((resolve, reject) => {
        const schedule = (delayMs) => {
          if (state[tokenKey] !== myToken) return;
          state[timerKey] = setTimeout(tick, delayMs);
        };
        const tick = async () => {
          if (state[tokenKey] !== myToken) return;
          try {
            const job = await api(`/api/mark-paper/status/${encodeURIComponent(jobId)}`, { timeoutMs: 15000 });
            if (state[tokenKey] !== myToken) return;
            failures = 0;
            if (job.status === "completed") {
              state[timerKey] = null;
              resolve(job);
            } else if (job.status === "error" || job.status === "interrupted") {
              state[timerKey] = null;
              reject(jobError(job));
            } else {
              if (onProgress) onProgress(job, null);
              schedule(950);
            }
          } catch (err) {
            if (state[tokenKey] !== myToken) return;
            const isTransient = Boolean(
              err && (err.transient || err.code === "network" || err.code === "client_timeout" || Number(err.status || 0) >= 502)
            );
            if (isTransient && failures < 8) {
              failures += 1;
              if (onProgress) onProgress(null, { reconnecting: true, failures });
              schedule(Math.min(8000, 950 * (2 ** (failures - 1))));
              return;
            }
            state[timerKey] = null;
            reject(err);
          }
        };
        tick();
      });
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

    function openAppleOnboardingModal(step = 1) {
      setMorePopoverOpen(false);
      closeAppleSettingsModal();
      obState.step = step;
      const provider = state.apiConfig?.provider;
      obState.provider = OB_PROVIDER_DEFAULTS[provider] ? provider : "deepseek";
      renderOnboardingStep();
      setAppleModalOpen($("#appleOnboardingModal"), true);
    }

    function closeAppleOnboardingModal() {
      const key = $("#obApiKeyInput");
      if (key) key.value = "";
      setAppleModalOpen($("#appleOnboardingModal"), false);
    }

    async function maybeShowStartupOnboarding() {
      const cfg = state.apiConfig;
      if (!cfg || cfg.onboardingCompleted || hasAnyConfiguredApiEngine()) return;
      if ($("#authTokenModal")?.classList.contains("is-open")) return;
      // Claim on the backend before opening. The local server port can change between launches.
      const claim = await api("/api/api-config/claim-onboarding", { method: "POST" });
      cfg.onboardingCompleted = true;
      if (!claim.show || hasAnyConfiguredApiEngine()) return;
      if (state.activeTab !== "mark" || document.querySelector(".modal-backdrop.is-open")) return;
      openAppleOnboardingModal();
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
        const ready = isLocal ? Boolean(state.apiConfig?.localVlmReady) : providerHasConfiguredKey(prov);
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
            if (providerHasConfiguredKey(chosen)) { obState.step = 3; renderOnboardingStep(); return; }
            $("#obApiKeyInput")?.focus();
            showToast(t("enterKeyHint"));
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
                apiKey: chosen === "local_vlm" ? "" : keyVal,
                onboardingCompleted: true
              })
            });
            await applySavedApiConfigState(cfg);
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
      $("#obDoneBtn")?.addEventListener("click", () => closeAppleOnboardingModal());
      $("#obSampleBtn")?.addEventListener("click", () => {
        closeAppleOnboardingModal();
        if (typeof activateTab === "function") activateTab("mark");
        const det = $("#runSampleButton")?.closest("details");
        if (det && !det.open) det.open = true;
        if (hasAnyConfiguredApiEngine()) $("#runSampleButton")?.click();
        else showToast(t("apiMissingHint"));
      });
    }

    function bindAppleOnboarding() {
      $("#closeOnboardingBtn")?.addEventListener("click", closeAppleOnboardingModal);
      $("#prefOpenTutorialBtn")?.addEventListener("click", () => openAppleOnboardingModal(2));
      $("#obLangSwitchBtn")?.addEventListener("click", () => {
        if (typeof switchUiLanguage === "function") switchUiLanguage(state.language === "zh" ? "en" : "zh");
        renderOnboardingStep();
      });
      const modal = $("#appleOnboardingModal");
      if (modal) {
        modal.addEventListener("click", (e) => {
          if (e.target === modal) closeAppleOnboardingModal();
        });
      }
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && modal && !modal.hidden) closeAppleOnboardingModal();
      });
    }

    const _seenClientErrors = new Set();

    function reportClientError(message, source = "", stack = "") {
      const msg = String(message || "").trim().slice(0, 500);
      if (!msg || _seenClientErrors.has(msg) || _seenClientErrors.size >= 10) return;
      _seenClientErrors.add(msg);
      const version = (state.status && state.status.version) || "";
      fetch("/api/client-errors", {
        method: "POST",
        credentials: "same-origin",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          message: msg,
          source: String(source || "").slice(0, 200),
          stack: String(stack || "").slice(0, 2000),
          version: String(version || "").slice(0, 20)
        })
      }).catch(() => {});
    }

    if (typeof window !== "undefined") {
      window.addEventListener("error", (event) => {
        const src = event && event.filename ? `${event.filename}:${event.lineno || 0}` : "";
        const stack = event && event.error && event.error.stack ? event.error.stack : "";
        reportClientError((event && event.message) || "Script error", src, stack);
      });
      window.addEventListener("unhandledrejection", (event) => {
        const reason = event && event.reason;
        const msg = (reason && reason.message) || String(reason || "Unhandled promise rejection");
        const stack = (reason && reason.stack) || "";
        reportClientError(msg, "unhandledrejection", stack);
      });
      window.showErrorSheet = showErrorSheet;
      window.presentError = presentError;
    }
