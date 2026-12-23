// GradeForge v6.2.0 — Classic Spatial Paper & Markings Renderer, Confidence Canton & 2-Column Table

    const DARK_SCAN_TEST_KEY = "gradeforgeDarkScanReverseTest";

    function isDarkScanReverseEnabled() {
      try {
        const val = localStorage.getItem(DARK_SCAN_TEST_KEY);
        return val !== "0" && val !== "false";
      } catch (_e) {
        return true;
      }
    }

    function darkScanCopy(key) {
      const zh = state && state.language === "zh";
      const map = zh
        ? {
            btn: "深色卷面 (测试)",
            tip: "测试：深色模式下反转扫描试卷与批改标记颜色",
            pref: "深色模式反转扫描卷颜色（测试）"
          }
        : {
            btn: "Dark Scan (Test)",
            tip: "Test: Color-reverse scanned paper & markings in Dark Mode",
            pref: "Color-Reverse Scans in Dark Mode (Test)"
          };
      return map[key] || "";
    }

    function _isTypedTextFileName(name) {
      return /\.(?:txt|md|markdown|tex|csv|json|docx?|rtf|html?)$/i.test(String(name || "").trim());
    }

    function isScannedScriptResult(result) {
      const pages = Array.isArray(result && result.scriptPages) ? result.scriptPages : [];
      if (!pages.length) return false;
      if (pages.some((p) => typeof (p && p.isScanned) === "boolean")) {
        return pages.some((p) => Boolean(p && p.isScanned));
      }
      const docs = (Array.isArray(result && result.extractedDocuments) ? result.extractedDocuments : [])
        .filter((d) => d && d.role === "student_paper");
      const names = [
        ...pages.map((p) => p && p.fileName).filter(Boolean),
        ...docs.map((d) => d && d.fileName).filter(Boolean)
      ];
      const hasMediaExt = (n) => /\.(?:pdf|png|jpe?g|webp|bmp|tiff?|heic|heif)$/i.test(String(n || "").trim());
      const hasMediaDoc = docs.some((d) => {
        const ct = String(d.contentType || "").toLowerCase();
        return ct.startsWith("image/") || ct === "application/pdf";
      });
      if ((hasMediaDoc || names.some(hasMediaExt)) && !(names.length > 0 && names.every(_isTypedTextFileName))) {
        return true;
      }
      return false;
    }

    function isScannedScriptPage(pg, scriptIsScanned) {
      if (typeof (pg && pg.isScanned) === "boolean") {
        return Boolean(pg.isScanned || scriptIsScanned);
      }
      if (pg && pg.fileName && _isTypedTextFileName(pg.fileName)) {
        return false;
      }
      return Boolean(scriptIsScanned);
    }

    function syncDarkScanControlsDom() {
      const enabled = isDarkScanReverseEnabled();
      const prefEl = $("#prefDarkScanReverse");
      if (prefEl) prefEl.checked = enabled;
      const prefLabel = $("#prefDarkScanReverseLabel");
      if (prefLabel) prefLabel.textContent = darkScanCopy("pref");
      const btn = $("#toggleDarkScanReverseBtn");
      if (btn) {
        btn.classList.toggle("is-switched-on", enabled);
        btn.setAttribute("aria-pressed", String(enabled));
        btn.textContent = darkScanCopy("btn");
        btn.title = darkScanCopy("tip");
      }
    }

    function setDarkScanReverseEnabled(enabled) {
      try {
        localStorage.setItem(DARK_SCAN_TEST_KEY, enabled ? "1" : "0");
      } catch (_e) {}
      const wb = $("#spatialWorkbench");
      if (wb) {
        const hasScanned = wb.dataset.hasScanned === "1";
        wb.classList.toggle("is-dark-scan-reversed", Boolean(enabled && hasScanned));
      }
      syncDarkScanControlsDom();
    }

    function bindDarkScanTestControls() {
      const prefEl = $("#prefDarkScanReverse");
      if (prefEl && !prefEl.dataset.boundDarkScan) {
        prefEl.dataset.boundDarkScan = "1";
        prefEl.addEventListener("change", () => setDarkScanReverseEnabled(Boolean(prefEl.checked)));
      }
      const resetBtn = $("#prefResetBtn");
      if (resetBtn && !resetBtn.dataset.boundDarkScan) {
        resetBtn.dataset.boundDarkScan = "1";
        resetBtn.addEventListener("click", () => setDarkScanReverseEnabled(true));
      }
      const prefLang = $("#prefLanguageSelect");
      if (prefLang && !prefLang.dataset.boundDarkScan) {
        prefLang.dataset.boundDarkScan = "1";
        prefLang.addEventListener("change", () => setTimeout(syncDarkScanControlsDom, 0));
      }
      const langBtn = $("#langSwitchButton");
      if (langBtn && !langBtn.dataset.boundDarkScan) {
        langBtn.dataset.boundDarkScan = "1";
        langBtn.addEventListener("click", () => setTimeout(syncDarkScanControlsDom, 0));
      }
      syncDarkScanControlsDom();
    }

    if (typeof document !== "undefined") {
      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bindDarkScanTestControls, { once: true });
      } else {
        bindDarkScanTestControls();
      }
    }

    function _updateScoreOverrideInPlace(panelRoot, idx, item) {
      if (!panelRoot || !state.result || !item) return;
      const result = state.result;
      const maxM = Math.max(0.5, Number(result.maxMarks || 1));
      const pct = Math.round((Number(result.totalAwarded || 0) / maxM) * 1000) / 10;
      const band = gradeBand(pct);
      const qKey = String(item.questionNumber);
      const stColor = item.statusColor || "red";
      const stCls = `st-${stColor}`;
      const scoreFrac = `${number(item.marks)}/${number(item.maxQuestionMarks)}`;

      const numEl = panelRoot.querySelector(".score-val-num");
      if (numEl) numEl.textContent = number(result.totalAwarded);
      const pctEl = panelRoot.querySelector(".ring-pct");
      if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
      const arc = panelRoot.querySelector(".ring-arc");
      if (arc) {
        const r = 28;
        const circ = 2 * Math.PI * r;
        const clamped = Math.max(0, Math.min(100, pct));
        const offset = (circ * (1 - clamped / 100)).toFixed(2);
        arc.dataset.targetOffset = offset;
        arc.style.strokeDashoffset = offset;
      }
      const gradeBadge = panelRoot.querySelector(".grade-badge");
      if (gradeBadge) {
        gradeBadge.textContent = state.language === "zh" ? `等级 ${band}` : `Grade ${band}`;
      }

      const escQ = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(qKey) : qKey;
      panelRoot.querySelectorAll(`[data-q-jump="${escQ}"]`).forEach((pill) => {
        const dot = pill.querySelector(".q-pill-dot");
        if (dot) dot.className = `q-pill-dot ${stCls}`;
        const sc = pill.querySelector(".q-pill-score");
        if (sc) sc.textContent = scoreFrac;
      });
      panelRoot.querySelectorAll(`.scheme-anchor-card[data-q-key="${escQ}"]`).forEach((card) => {
        card.classList.remove("st-green", "st-yellow", "st-red");
        card.classList.add(stCls);
        card.dataset.stColor = stColor;
        const chip = card.querySelector(".micro-bar-right .status-chip");
        if (chip) {
          chip.className = `status-chip ${stCls}`;
          chip.textContent = scoreFrac;
        }
      });
      panelRoot.querySelectorAll(`.q-region-overlay[data-q-key="${escQ}"]`).forEach((ov) => {
        ov.classList.remove("st-green", "st-yellow", "st-red");
        ov.classList.add(stCls);
      });
      panelRoot.querySelectorAll(`[data-override-idx="${idx}"]`).forEach((inp) => {
        if (String(inp.value) !== String(item.marks)) inp.value = String(item.marks);
      });
      const tableRow = panelRoot.querySelector(`#markingLedgerTbody tr[data-q-key="${escQ}"]`);
      if (tableRow) {
        const tChip = tableRow.querySelector(".status-chip");
        if (tChip) {
          tChip.className = `status-chip ${stCls}`;
          tChip.textContent = `${t("scoreLabel")}: ${number(item.marks)} / ${number(item.maxQuestionMarks)}`;
        }
      }
      if (typeof updateSpatialConnectorStatusColor === "function") {
        updateSpatialConnectorStatusColor(qKey, stColor);
      }
    }

    function ensureResultPanelDelegation(panelRoot) {
      if (!panelRoot || panelRoot.dataset.delegatedBound === "1") return;
      panelRoot.dataset.delegatedBound = "1";
      let lastHoveredConnKey = "";

      const setHoveredConnector = (qKey, on) => {
        const connMap = state._connMap;
        if (!(connMap instanceof Map) || !qKey) return;
        const entry = connMap.get(qKey);
        if (!entry) return;
        entry.path.classList.toggle("is-hovered", on);
        entry.dot.classList.toggle("is-hovered", on);
      };

      panelRoot.addEventListener("mouseover", (e) => {
        const tEl = e.target instanceof Element ? e.target : null;
        const hit = tEl ? tEl.closest(".q-region-overlay, .scheme-anchor-card") : null;
        const nextKey = hit ? String(hit.dataset.qKey || "") : "";
        if (nextKey === lastHoveredConnKey) return;
        if (lastHoveredConnKey) setHoveredConnector(lastHoveredConnKey, false);
        lastHoveredConnKey = nextKey;
        if (nextKey) setHoveredConnector(nextKey, true);
      });

      panelRoot.addEventListener("mouseleave", () => {
        if (lastHoveredConnKey) {
          setHoveredConnector(lastHoveredConnKey, false);
          lastHoveredConnKey = "";
        }
      });

      panelRoot.addEventListener("click", (e) => {
        const target = e.target instanceof Element ? e.target : null;
        if (!target) return;

        // Idle view actions
        if (target.closest("#viewAllHistoryFromRightBtn")) {
          activateTab("history");
          return;
        }
        const recentEl = target.closest("[data-recent-open-id]");
        if (recentEl) {
          openHistoryEntry(recentEl.dataset.recentOpenId);
          return;
        }

        // Top action bar
        if (target.closest("#backToBatchBtn")) {
          activateTab("batch");
          return;
        }
        if (target.closest("#openReviewQueueBtn")) {
          activateTab("history");
          requestAnimationFrame(() => {
            const qPanel = $("#reviewQueuePanel");
            if (qPanel) qPanel.scrollIntoView({ behavior: "smooth", block: "start" });
          });
          return;
        }
        if (target.closest("#exportButton")) {
          downloadReport("docx").catch((error) => showToast(error.message));
          return;
        }
        if (target.closest("#exportPdfButton")) {
          downloadReport("pdf").catch((error) => showToast(error.message));
          return;
        }
        if (target.closest("#exportTranscriptPdfButton")) {
          downloadReport("pdf", { pdfFormat: "official_transcript" }).catch((error) => showToast(error.message));
          return;
        }
        if (target.closest("#exportHtmlButton")) {
          downloadReport("html").catch((error) => showToast(error.message));
          return;
        }
        const toggleUpBtn = target.closest("#toggleUploadPaneBtn");
        if (toggleUpBtn) {
          setUploadPaneCollapsed(!state.uploadCollapsed, { animate: true });
          toggleUpBtn.textContent = state.uploadCollapsed ? t("showUploadPane") : t("hideUploadPane");
          if (!state.uploadCollapsed) window.scrollTo({ top: 0, behavior: "smooth" });
          return;
        }
        if (target.closest("#closeMarkingWindowBtn")) {
          const isPrevView = state.viewMode === "previous" && Boolean(state.previousSession);
          if (isPrevView) closePreviousMarkingWindow();
          else closeCurrentMarkingWindow();
          return;
        }
        const toggleNotesBtn = target.closest("#toggleReviewNotesBtn");
        if (toggleNotesBtn) {
          const cantonEl = $("#markingConfidenceCanton");
          const isCurrentlyVisible = Boolean(cantonEl && !cantonEl.hidden);
          state.cantonExpanded = !isCurrentlyVisible;
          state.cantonDismissed = !state.cantonExpanded;
          if (cantonEl) cantonEl.hidden = !state.cantonExpanded;
          toggleNotesBtn.setAttribute("aria-expanded", String(state.cantonExpanded));
          if (typeof ScrollDockController !== "undefined") {
            ScrollDockController.invalidate();
            ScrollDockController.syncListeners();
          }
          return;
        }
        if (target.closest("#dismissCantonBtn")) {
          state.cantonExpanded = false;
          state.cantonDismissed = true;
          const cantonEl = $("#markingConfidenceCanton");
          if (cantonEl) cantonEl.hidden = true;
          const notesBtn = $("#toggleReviewNotesBtn");
          if (notesBtn) notesBtn.setAttribute("aria-expanded", "false");
          if (typeof ScrollDockController !== "undefined") {
            ScrollDockController.invalidate();
            ScrollDockController.syncListeners();
          }
          return;
        }

        // Spatial toolbar actions
        const toggleLayoutBtn = target.closest("#toggleLayoutModeBtn");
        if (toggleLayoutBtn) {
          state.resultsStackedMode = !state.resultsStackedMode;
          const sc = $("#spatialSchemesCol");
          if (sc) sc.classList.toggle("is-stacked-mode", state.resultsStackedMode);
          toggleLayoutBtn.classList.toggle("is-switched-on", state.resultsStackedMode);
          toggleLayoutBtn.setAttribute("aria-pressed", String(state.resultsStackedMode));
          toggleLayoutBtn.textContent = state.resultsStackedMode ? t("spatialAlignmentMode") : t("stackedCardsMode");
          const bd = Array.isArray(state.result && state.result.breakdown) ? state.result.breakdown : [];
          if (state.resultsStackedMode && state.expandedQuestions.size === 0 && bd.length > 0) {
            bd.forEach((r) => {
              const qk = String(r.questionNumber);
              state.expandedQuestions.add(qk);
              if (typeof state._hydrateCardDrawer === "function") state._hydrateCardDrawer(qk);
            });
            panelRoot.querySelectorAll(".scheme-anchor-card").forEach((card) => {
              card.classList.add("is-expanded");
              card.querySelectorAll("[data-expand-q]").forEach((b) => {
                b.setAttribute("aria-expanded", "true");
                b.textContent = t("collapse");
              });
            });
            if (typeof state._syncExpandAllLabel === "function") state._syncExpandAllLabel();
          }
          layoutSpatialWorkbench(true);
          if (typeof ScrollDockController !== "undefined") {
            ScrollDockController.invalidate();
            ScrollDockController.syncListeners();
          }
          return;
        }
        const toggleOvBtn = target.closest("#toggleOverlaysBtn");
        if (toggleOvBtn) {
          state.overlaysVisible = !state.overlaysVisible;
          const wb = $("#spatialWorkbench");
          if (wb) wb.classList.toggle("hide-overlays", !state.overlaysVisible);
          toggleOvBtn.classList.toggle("is-switched-on", state.overlaysVisible);
          toggleOvBtn.setAttribute("aria-pressed", String(state.overlaysVisible));
          toggleOvBtn.textContent = state.overlaysVisible ? t("hideHighlights") : t("showHighlights");
          return;
        }
        if (target.closest("#toggleDarkScanReverseBtn")) {
          setDarkScanReverseEnabled(!isDarkScanReverseEnabled());
          return;
        }
        const toggleSumBtn = target.closest("#toggleSummaryBtn");
        if (toggleSumBtn) {
          const bar = $("#topSummaryBar");
          state.summaryExpanded = !state.summaryExpanded;
          if (bar) bar.classList.toggle("is-expanded", state.summaryExpanded);
          toggleSumBtn.textContent = state.summaryExpanded ? t("lessUp") : t("moreDown");
          if (typeof ScrollDockController !== "undefined") {
            ScrollDockController.invalidate();
            ScrollDockController.syncListeners();
          }
          return;
        }
        if (target.closest("#toggleExpandAllBtn")) {
          const bd = Array.isArray(state.result && state.result.breakdown) ? state.result.breakdown : [];
          const allOpen = bd.length > 0 && state.expandedQuestions.size >= bd.length;
          bd.forEach((r) => {
            const qk = String(r.questionNumber);
            if (allOpen) {
              state.expandedQuestions.delete(qk);
            } else {
              state.expandedQuestions.add(qk);
              if (typeof state._hydrateCardDrawer === "function") state._hydrateCardDrawer(qk);
            }
          });
          panelRoot.querySelectorAll(".scheme-anchor-card").forEach((card) => {
            const open = state.expandedQuestions.has(card.dataset.qKey);
            card.classList.toggle("is-expanded", open);
            card.querySelectorAll("[data-expand-q]").forEach((b) => {
              b.setAttribute("aria-expanded", open ? "true" : "false");
              b.textContent = open ? t("collapse") : t("expand");
            });
          });
          if (typeof state._syncExpandAllLabel === "function") state._syncExpandAllLabel();
          layoutSpatialWorkbench(true);
          return;
        }

        // Save for review button
        const saveReviewBtn = target.closest("[data-save-review]");
        if (saveReviewBtn) {
          e.stopPropagation();
          if (typeof saveReviewItem === "function") {
            saveReviewItem(saveReviewBtn.dataset.reviewQ, saveReviewBtn.dataset.reviewPoint).catch((error) => showToast(error.message || String(error)));
          }
          return;
        }

        // Card expand / collapse buttons
        const expandBtn = target.closest("[data-expand-q]");
        if (expandBtn) {
          e.stopPropagation();
          const qk = expandBtn.dataset.expandQ;
          if (typeof state._setCardExpandedState === "function") {
            state._setCardExpandedState(qk, !state.expandedQuestions.has(qk));
          }
          return;
        }

        // Card header toggle bar
        const barEl = target.closest("[data-bar-toggle-q]");
        if (barEl) {
          const qk = barEl.dataset.barToggleQ;
          state.selectedQuestion = qk;
          if (typeof state._setCardExpandedState === "function") {
            state._setCardExpandedState(qk, !state.expandedQuestions.has(qk));
          }
          focusQuestionInWorkbench(qk, { scroll: false });
          return;
        }

        // Question jump pills
        const jumpBtn = target.closest("[data-q-jump]");
        if (jumpBtn) {
          state.selectedQuestion = jumpBtn.dataset.qJump;
          focusQuestionInWorkbench(state.selectedQuestion, { scroll: true });
          return;
        }

        // Clickable point ledger row
        const ptRow = target.closest(".clickable-pt");
        if (ptRow) {
          e.stopPropagation();
          const qk = ptRow.dataset.ptJumpQ;
          const pid = ptRow.dataset.ptJumpId;
          state.selectedQuestion = qk;
          focusQuestionInWorkbench(qk, { scroll: true, pointId: pid });
          return;
        }

        // Credit highlight box on script
        const cBox = target.closest(".credit-box-overlay");
        if (cBox) {
          e.stopPropagation();
          const qk = cBox.dataset.qKey;
          const pid = cBox.dataset.ptId;
          state.selectedQuestion = qk;
          focusQuestionInWorkbench(qk, { scroll: false, pointId: pid });
          return;
        }

        // Region overlay or card body focus
        const focusEl = target.closest(".q-region-overlay, .scheme-anchor-card");
        if (focusEl && target.tagName !== "INPUT") {
          state.selectedQuestion = focusEl.dataset.qKey;
          focusQuestionInWorkbench(focusEl.dataset.qKey, { scroll: focusEl.classList.contains("q-region-overlay") });
        }
      });

      panelRoot.addEventListener("change", (e) => {
        const target = e.target instanceof Element ? e.target : null;
        if (!target) return;
        if (target.id === "toggleTableFlaggedOnly") {
          state.tableFlaggedOnly = Boolean(target.checked);
          const tbody = $("#markingLedgerTbody");
          if (tbody && typeof state._buildLedgerTableRowsHtml === "function") {
            tbody.innerHTML = state._buildLedgerTableRowsHtml();
          }
          return;
        }
        if (target.matches("[data-override-idx]")) {
          if (!state.result || !Array.isArray(state.result.breakdown)) return;
          const idx = Number(target.dataset.overrideIdx);
          const item = state.result.breakdown[idx];
          if (!item) return;
          const clamped = Math.max(0, Math.min(Number(item.maxQuestionMarks), Math.round(Number(target.value || 0) * 2) / 2));
          item.marks = clamped;
          item.statusColor = computeStatusColor(clamped, item.maxQuestionMarks);
          item.reviewFlag = false;
          item.confidence = 1.0;
          const sum = state.result.breakdown.reduce((acc, r) => acc + Number(r.marks || 0), 0);
          state.result.totalAwarded = Math.min(Number(state.result.maxMarks), Math.round(sum * 2) / 2);
          _updateScoreOverrideInPlace(panelRoot, idx, item);
          syncActiveHistoryOverride().catch(() => {});
        }
      });
    }

    function renderResult(result, { animateEntrance = true } = {}) {
      if (state.layoutRafId) {
        cancelAnimationFrame(state.layoutRafId);
        state.layoutRafId = 0;
      }
      state._lastSpatialSig = "";
      if (state._alignTimer) {
        clearTimeout(state._alignTimer);
        state._alignTimer = null;
      }
      if (state.spatialObserver) {
        state.spatialObserver.disconnect();
        state.spatialObserver = null;
      }
      if (state._connMap instanceof Map) state._connMap.clear();
      state._focusedConnKey = "";

      const panelRoot = $("#resultPanel");
      if (!panelRoot) return;
      ensureResultPanelDelegation(panelRoot);
      panelRoot.classList.toggle("is-static-update", !animateEntrance);

      if (!result) {
        const recentRows = (Array.isArray(state.history) ? state.history : []).slice(0, 6);
        state._lastRecentIdleSig = `${state.language}|${recentRows.map((r) => `${r.id}:${r.awardedMarks}/${r.maxMarks}`).join(",")}`;
        const recentListHtml = recentRows.length
          ? recentRows.map((row, idx) => {
              const pctVal = Math.round((Number(row.awardedMarks || 0) / Math.max(0.5, Number(row.maxMarks || 100))) * 100);
              const titleTxt = typeof formatHistoryTitle === "function"
                ? formatHistoryTitle(row)
                : (row.paperTitle || row.studentName || row.subject || t("markedPaperFallback"));
              const dateTxt = typeof formatCleanHistoryDate === "function"
                ? formatCleanHistoryDate(row.createdAt)
                : (row.createdAt || t("recentlyMarked"));
              const subjTxt = typeof translateSubject === "function"
                ? translateSubject(row.subject || "General")
                : (row.subject || t("subjGeneral"));
              return `
                <article class="recent-marking-item" style="--stagger-i:${Math.min(idx, 8)};" data-recent-open-id="${escapeHtml(row.id || String(idx))}">
                  <div class="dz-title-group" style="flex:1 1 auto;">
                    <span class="recent-doc-icon" aria-hidden="true">${SVG.docSheet}</span>
                    <div style="min-width:0;flex:1 1 auto;">
                      <div class="strong" style="font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(titleTxt)}</div>
                      <div class="small muted" style="margin-top:2px;">${escapeHtml(subjTxt)} · ${escapeHtml(dateTxt)}</div>
                    </div>
                  </div>
                  <div class="actions" style="gap:8px;flex:0 0 auto;">
                    <span class="recent-marking-score">${number(row.awardedMarks)} / ${number(row.maxMarks)} (${pctVal}%)</span>
                    <span class="muted" aria-hidden="true">${SVG.arrowRight}</span>
                  </div>
                </article>
              `;
            }).join("")
          : `<div class="empty" style="min-height:130px;padding:18px 12px;">${SVG.emptyHistory}<div class="empty-sub">${escapeHtml(t("noHistory"))}</div></div>`;

        panelRoot.innerHTML = `
          <div class="stack-lg">
            <div class="panel">
              <div class="ready-eval-card">
                ${SVG.emptyMark}
                <div class="empty-title">${t("readyTitle")}</div>
                <div class="empty-sub">${t("readySub")}</div>
              </div>
            </div>

            <div class="panel" id="workbenchRecentMarkingsPanel">
              <div class="panel-header">
                <div class="dz-title-group">
                  ${SVG.history}
                  <h3 class="panel-title">${t("recentMarkings")}</h3>
                </div>
                <button class="ghost" type="button" id="viewAllHistoryFromRightBtn">${t("viewAllHistory")}</button>
              </div>
              <div class="recent-markings-list">${recentListHtml}</div>
            </div>
          </div>
        `;
        if (typeof ScrollDockController !== "undefined") {
          ScrollDockController.invalidate();
          ScrollDockController.syncListeners();
        }
        if (typeof syncReviewScrollFabVisibility === "function") {
          syncReviewScrollFabVisibility();
        }
        return;
      }
      state._lastRecentIdleSig = "";

      const breakdown = Array.isArray(result.breakdown) ? result.breakdown : [];
      const scriptPages = Array.isArray(result.scriptPages) ? result.scriptPages : [];
      const hasSpatialPages = scriptPages.length > 0;
      const maxM = Math.max(0.5, Number(result.maxMarks || 1));
      const pct = Math.round((Number(result.totalAwarded || 0) / maxM) * 1000) / 10;
      const band = gradeBand(pct);

      const rubricMap = {};
      (result.rubric || []).forEach((r) => { rubricMap[String(r.questionNumber)] = r; });

      breakdown.forEach((row) => {
        row.statusColor = computeStatusColor(row.marks, row.maxQuestionMarks);
      });

      const resultAnimSig = `${Number(result.totalAwarded || 0)}|${maxM}|${breakdown.length}|${scriptPages.length}|${state.activeHistoryId || ""}`;
      const shouldAnimateHero = Boolean(animateEntrance && state._lastAnimatedResultSig !== resultAnimSig);
      state._lastAnimatedResultSig = resultAnimSig;
      if (shouldAnimateHero) {
        state.cantonExpanded = false;
        state.cantonDismissed = false;
      }

      const overallConfPct = Math.round(Math.max(0, Math.min(1, Number(result.overallConfidence ?? 0.9))) * 100);
      const confLevel = result.confidenceLevel || (overallConfPct >= 85 ? "high" : (overallConfPct >= 70 ? "moderate" : "low"));
      const needsHumanRev = Boolean(result.definitelyNeedsHumanRevision || result.needsReview);
      const revWarnings = Array.isArray(result.humanRevisionWarnings) ? result.humanRevisionWarnings : [];
      const extraWarnings = Array.isArray(result.warnings) ? result.warnings : [];
      const allNotes = [...revWarnings, ...extraWarnings].filter(Boolean);
      const hasNotes = allNotes.length > 0 || needsHumanRev;
      const showCanton = hasNotes && !state.cantonDismissed && Boolean(state.cantonExpanded || (state.prefs && state.prefs.showReviewNotes));

      const cantonHtml = `
        <div class="confidence-canton conf-${escapeHtml(confLevel)}" id="markingConfidenceCanton" ${showCanton ? "" : "hidden"}>
          <div style="flex:1 1 320px;min-width:0;">
            <div class="confidence-canton-title">
              <span class="dot ${needsHumanRev ? "warn" : (confLevel === "high" ? "ok" : "warn")}"></span>
              <span>${escapeHtml(needsHumanRev ? t("reviewRequired") : t("validated"))}</span>
              <span class="badge-mini mono">${overallConfPct}${t("confSuffix")}</span>
            </div>
            ${allNotes.length ? `
              <ul class="confidence-warnings-list">
                ${allNotes.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}
              </ul>
            ` : `<div class="small muted" style="margin-top:3px;">${escapeHtml(result.overallFeedback || "")}</div>`}
          </div>
          <button type="button" class="apple-close-circle sm" id="dismissCantonBtn" title="${escapeHtml(t("closeAria"))}" aria-label="${escapeHtml(t("closeAria"))}">${SVG.xmark}</button>
        </div>
      `;

      const activeQ = state.selectedQuestion || "ALL";
      const qJumpPills = [
        `<button type="button" class="q-pill ${activeQ === "ALL" ? "active" : ""}" data-q-jump="ALL"><span class="q-pill-q">${escapeHtml(t("allQuestions"))}</span></button>`,
        ...breakdown.map((row) => {
          const sc = escapeHtml(row.statusColor || "red");
          return `<button type="button" class="q-pill ${activeQ === String(row.questionNumber) ? "active" : ""}" data-q-jump="${escapeHtml(String(row.questionNumber))}">` +
                 `<span class="q-pill-dot st-${sc}" aria-hidden="true"></span>` +
                 `<span class="q-pill-q">Q${escapeHtml(row.questionNumber)}</span>` +
                 `<span class="q-pill-score">${number(row.marks)}/${number(row.maxQuestionMarks)}</span></button>`;
        })
      ].join("");

      const expandedSet = state.expandedQuestions instanceof Set ? state.expandedQuestions : new Set();
      const useStackedCards = Boolean(!hasSpatialPages || state.resultsStackedMode);
      if (useStackedCards && expandedSet.size === 0 && breakdown.length > 0) {
        breakdown.forEach((r) => expandedSet.add(String(r.questionNumber)));
      }

      const rowDetailsCache = new Map();
      const getRowDetails = (row) => {
        const qKey = String(row.questionNumber);
        if (rowDetailsCache.has(qKey)) return rowDetailsCache.get(qKey);
        const rItem = rubricMap[qKey];
        const ledger = row.pointLedger || [];
        const qConfPct = Math.round(Math.max(0, Math.min(1, Number(row.confidence ?? 0.9))) * 100);

        const ledgerRows = ledger.map((pt) => {
          const st = pt.status || "not_awarded";
          const cls = (st === "awarded" || st === "ecf_awarded") ? "pt-ok" : (st === "partial" ? "pt-part" : "pt-miss");
          const icon = (st === "awarded" || st === "ecf_awarded") ? SVG.ptOk : (st === "partial" ? SVG.ptPart : SVG.ptMiss);
          const codeBadge = `<span class="mark-code-pill">${escapeHtml(pt.markCode || pt.pointId || "P")}</span>`;
          const hasBox = Array.isArray(pt.highlightBoxes) && pt.highlightBoxes.length > 0;
          const quoteHtml = pt.verbatimQuote
            ? `<div class="muted small" style="margin-top:3px;">“${escapeHtml(pt.verbatimQuote)}”${hasBox ? ` · <u>${escapeHtml(t("highlightedOnScript"))}</u>` : ""}</div>`
            : "";
          const reviewButton = buildSaveReviewBtnHtml(qKey, String(pt.pointId || ""), { compact: true });
          return `
            <div class="pt-row ${cls} clickable-pt" data-pt-jump-q="${escapeHtml(qKey)}" data-pt-jump-id="${escapeHtml(String(pt.pointId || ""))}">
              <div class="pt-head">
                <span class="pt-id">
                  <span style="margin-top:2px;">${icon}</span>
                  ${codeBadge}
                  <span class="rich-md">${formatRichText(pt.requirement || "", { inline: true })}</span>
                </span>
                <span class="actions" style="gap:6px;align-items:center;">${reviewButton}<span class="mono strong" style="white-space:nowrap;">${number(pt.awardedMarks)}/${number(pt.maxMarks)}</span></span>
              </div>
              ${quoteHtml}
              ${pt.rationale ? `<div class="muted small rich-md" style="margin-top:3px;">${formatRichText(pt.rationale, { inline: true })}</div>` : ""}
              ${(pt.dependencyNote && st !== "awarded" && st !== "ecf_awarded" && !String(pt.rationale || "").includes(String(pt.dependencyNote).slice(0, 24))) ? `<div class="muted small rich-md" style="margin-top:3px;">${formatRichText(pt.dependencyNote, { inline: true })}</div>` : ""}
            </div>
          `;
        }).join("");

        const rawSchemeText = rItem && rItem.criteria ? rItem.criteria : "";
        const fallbackSchemeHtml = (!ledgerRows && rawSchemeText)
          ? `<div class="rich-md">${formatRichText(rawSchemeText)}</div>`
          : "";

        const metaBadges = [`<span class="badge-mini mono">${qConfPct}${t("confSuffix")}</span>`];
        const vBadges = Array.isArray(row.verificationBadges) ? row.verificationBadges : [];
        if (row.sympyVerified || vBadges.some((b) => String(b).toLowerCase().includes("sympy"))) {
          metaBadges.push(`<span class="badge-mini badge-sympy">${escapeHtml(t("sympyVerifiedBadge"))}</span>`);
        }
        if (row.graphCvVerified || vBadges.some((b) => String(b).toLowerCase().includes("opencv") || String(b).toLowerCase().includes("graph"))) {
          metaBadges.push(`<span class="badge-mini badge-opencv">${escapeHtml(t("opencvVerifiedBadge"))}</span>`);
        }
        if (row.ecfApplied) metaBadges.push(`<span class="badge-mini dashed">${escapeHtml(t("ecfCreditedBadge"))}</span>`);
        if (row.reviewFlag || row.contradictionDetected) metaBadges.push(`<span class="badge-mini dashed">${escapeHtml(t("reviewFlaggedBadge"))}</span>`);

        const missingHtml = (Array.isArray(row.missingPoints) && row.missingPoints.length && row.marks < row.maxQuestionMarks)
          ? `<div class="small muted rich-md"><strong>${escapeHtml(t("missingForFullMarks"))}</strong> ${formatRichText(row.missingPoints.join(" · "), { inline: true })}</div>`
          : "";

        const explanationCellHtml = buildQuestionExplanationCellHtml(row, rItem, ledgerRows, fallbackSchemeHtml, missingHtml, metaBadges);
        const built = { qKey, rItem, ledger, qConfPct, explanationCellHtml };
        rowDetailsCache.set(qKey, built);
        return built;
      };

      const buildCardDrawerInnerHtml = (row, realIdx) => {
        const { qKey, qConfPct, explanationCellHtml } = getRowDetails(row);
        return `
          <div class="qa-score-bar">
            <div class="qa-score-title">
              <span>${escapeHtml(t("scoreLabel"))}</span>
              <input class="override-input" type="number" min="0" max="${Number(row.maxQuestionMarks)}" step="0.5" value="${Number(row.marks)}" data-override-idx="${realIdx}" title="${t("overrideScore")}">
              <span>/ ${number(row.maxQuestionMarks)}</span>
              <span class="badge-mini mono">${qConfPct}${t("confSuffix")}</span>
            </div>
            <div class="actions" style="gap:6px;">
              ${buildSaveReviewBtnHtml(qKey, "", { compact: false })}
              <button type="button" class="q-expand-btn" data-expand-q="${escapeHtml(qKey)}">${escapeHtml(t("collapse"))}</button>
            </div>
          </div>
          ${explanationCellHtml}
        `;
      };

      const schemeCardsHtml = breakdown.map((row, realIdx) => {
        const qKey = String(row.questionNumber);
        const rItem = rubricMap[qKey];
        const ledger = row.pointLedger || [];
        const isExpanded = expandedSet.has(qKey);
        const stColor = row.statusColor || "red";
        const stCls = `st-${stColor}`;

        const microCodesHtml = ledger.slice(0, 4).map((pt) => {
          const st = pt.status || "not_awarded";
          const mCls = (st === "awarded" || st === "ecf_awarded") ? "mc-ok" : (st === "partial" ? "mc-part" : "mc-miss");
          const sym = (st === "awarded" || st === "ecf_awarded") ? "✓" : (st === "partial" ? "◐" : "✕");
          const code = pt.markCode || pt.pointId || "P";
          return `<span class="micro-code-tag ${mCls}">${sym}${escapeHtml(code)}</span>`;
        }).join("");

        const shortDigest = buildShortExplanation(row, rItem);
        const expandBtnLabel = isExpanded ? t("collapse") : t("expand");
        const drawerInnerHtml = isExpanded ? buildCardDrawerInnerHtml(row, realIdx) : "";

        return `
          <article class="scheme-anchor-card ${stCls} ${isExpanded ? "is-expanded" : ""}" style="--stagger-i:${Math.min(realIdx, 10)};" data-q-key="${escapeHtml(qKey)}" data-st-color="${stColor}"
                   data-anchor-page="${Number(row.anchorPage || 1)}" data-anchor-y="${Number(row.anchorY || 0)}">
            <div class="micro-card-bar" data-bar-toggle-q="${escapeHtml(qKey)}">
              <div class="micro-bar-left">
                <span class="micro-q-num">Q${escapeHtml(qKey)}</span>
                ${microCodesHtml ? `<span class="micro-codes-inline">${microCodesHtml}</span>` : ""}
                <span class="micro-digest" title="${escapeHtml(shortDigest)}">${escapeHtml(shortDigest)}</span>
              </div>
              <div class="micro-bar-right">
                <span class="status-chip ${stCls}">${number(row.marks)}/${number(row.maxQuestionMarks)}</span>
                ${buildSaveReviewBtnHtml(qKey, "", { compact: true })}
                <button type="button" class="q-expand-btn" data-expand-q="${escapeHtml(qKey)}" aria-expanded="${isExpanded ? "true" : "false"}">${expandBtnLabel}</button>
              </div>
            </div>

            <div class="card-drawer-body">
              <div class="card-drawer-inner" data-lazy-drawer-q="${escapeHtml(qKey)}"${isExpanded ? ' data-hydrated="1"' : ""}>${drawerInnerHtml}</div>
            </div>
          </article>
        `;
      }).join("");

      let workbenchSectionHtml = "";
      const hasScannedPages = hasSpatialPages && isScannedScriptResult(result);
      const darkScanActive = hasScannedPages && isDarkScanReverseEnabled();
      if (hasSpatialPages) {
        const pagesHtml = scriptPages.map((pg) => {
          const pNum = Number(pg.pageNumber || 1);
          const regionHtml = [];
          const creditHtml = [];
          const uncertainHtml = [];

          breakdown.forEach((row) => {
            const qKey = String(row.questionNumber);
            const rawSegments = (Array.isArray(row.answerSegments) && row.answerSegments.length)
              ? row.answerSegments
              : (row.questionRegions || []).map((rg, idx) => ({ ...rg, segmentIndex: idx + 1, statusColor: row.statusColor || "red", earnedCodes: [] }));
            const segments = rawSegments.filter((sg) => Number(sg.page) === pNum);
            segments.forEach((sg, sgIdx) => {
              const segColor = sg.statusColor || row.statusColor || "red";
              const stCls = `st-${segColor}`;
              const left = (Number(sg.x || 0) * 100).toFixed(2);
              const top = (Number(sg.y || 0) * 100).toFixed(2);
              const width = (Number(sg.w || 0.8) * 100).toFixed(2);
              const height = (Number(sg.h || 0.03) * 100).toFixed(2);
              const tag = sgIdx === 0 ? `<span class="q-region-tag">Q${escapeHtml(qKey)}</span>` : "";
              regionHtml.push(
                `<div class="q-region-overlay ${stCls}" data-q-key="${escapeHtml(qKey)}" ` +
                `style="left:${left}%;top:${top}%;width:${width}%;height:${height}%;">${tag}</div>`
              );
            });

            const ledgerById = {};
            (row.pointLedger || []).forEach((pt) => {
              if (pt && pt.pointId) ledgerById[String(pt.pointId)] = pt;
            });

            (row.creditHighlights || []).forEach((ch) => {
              const boxes = (ch.boxes || []).filter((b) => Number(b.page) === pNum);
              const ptDetail = ledgerById[String(ch.pointId || "")] || {};
              const codeLabel = ch.markCode || ptDetail.markCode || `+${number(ch.awardedMarks)}`;
              const isPart = ch.status === "partial";
              boxes.forEach((b) => {
                const left = (Number(b.x || 0) * 100).toFixed(2);
                const top = (Number(b.y || 0) * 100).toFixed(2);
                const width = (Number(b.w || 0.1) * 100).toFixed(2);
                const height = (Number(b.h || 0.022) * 100).toFixed(2);
                creditHtml.push(
                  `<div class="credit-box-overlay ${isPart ? "is-partial" : ""}" ` +
                  `data-q-key="${escapeHtml(qKey)}" data-pt-id="${escapeHtml(String(ch.pointId || ""))}" ` +
                  `style="left:${left}%;top:${top}%;width:${width}%;height:${height}%;">` +
                  `<span class="credit-stamp">${escapeHtml(String(codeLabel))}</span></div>`
                );
              });
            });

            (row.uncertainSpans || []).forEach((sp) => {
              const b = sp && sp.box ? sp.box : null;
              if (!b || Number(b.page) !== pNum) return;
              const left = (Number(b.x || 0) * 100).toFixed(2);
              const top = (Math.min(0.992, Number(b.y || 0) + Number(b.h || 0.020) - 0.002) * 100).toFixed(2);
              const width = (Math.max(0.016, Number(b.w || 0.04)) * 100).toFixed(2);
              let tip = (sp && sp.reason) || t("unsureFallbackTip");
              if (state.language === "zh" && sp) {
                const cands = Array.isArray(sp.candidates) && sp.candidates.length ? sp.candidates.join(" / ") : "";
                if (cands && sp.estimatedText && sp.estimatedText !== sp.rawText) {
                  tip = `字迹存疑：介于 ${cands} 之间（推测为 ${sp.estimatedText}）`;
                } else if (cands) {
                  tip = `手写字迹识别存疑（可能为 ${cands}）`;
                } else {
                  tip = t("unsureFallbackTip");
                }
              }
              uncertainHtml.push(
                `<div class="uncertain-squiggle-overlay" data-q-key="${escapeHtml(qKey)}" ` +
                `title="${escapeHtml(tip)}" style="left:${left}%;top:${top}%;width:${width}%;"></div>`
              );
            });
          });

          const pgW = Math.max(100, Number(pg.width || 960));
          const pgH = Math.max(120, Number(pg.height || 1356));
          const isCover = Boolean(pg.isCoverPage || (pNum === 1 && regionHtml.length === 0 && creditHtml.length === 0 && scriptPages.length > 1));
          const pageTag = isCover ? t("coverPage") : (state.language === "zh" ? `第 ${pNum} 页` : `P${pNum}`);
          return `
            <div class="script-page-card ${isScannedScriptPage(pg, hasScannedPages) ? "is-scanned-page" : ""}" data-page-num="${pNum}">
              <span class="script-page-badge">${escapeHtml(pg.fileName || t("scriptShort"))} · ${escapeHtml(pageTag)}</span>
              <img class="script-page-img" src="${escapeHtml(pg.imageUrl)}" width="${pgW}" height="${pgH}" style="aspect-ratio:${pgW} / ${pgH};" alt="Page ${pNum}" loading="${pNum <= 2 ? "eager" : "lazy"}" decoding="async">
              <div class="page-overlays-layer">
                ${regionHtml.join("")}
                ${creditHtml.join("")}
                ${uncertainHtml.join("")}
              </div>
            </div>
          `;
        }).join("");

        workbenchSectionHtml = `
          <div class="spatial-workbench markings-dock ${darkScanActive ? "is-dark-scan-reversed" : ""} ${state.overlaysVisible ? "" : "hide-overlays"} ${state.prefs && !state.prefs.showUncertainSquiggles ? "hide-uncertain" : ""}" id="spatialWorkbench" data-has-scanned="${hasScannedPages ? "1" : "0"}" data-scroll-dock>
            <div class="spatial-toolbar">
              <div class="legend-group">
                <span class="legend-item"><span class="legend-swatch sw-green"></span>${escapeHtml(t("legendGreen"))}</span>
                <span class="legend-item"><span class="legend-swatch sw-yellow"></span>${escapeHtml(t("legendYellow"))}</span>
                <span class="legend-item"><span class="legend-swatch sw-red"></span>${escapeHtml(t("legendRed"))}</span>
                <span class="legend-item"><span class="legend-underline"></span>${escapeHtml(t("legendCredited"))}</span>
                <span class="legend-item"><span class="legend-squiggly"></span>${escapeHtml(t("legendUnsure"))}</span>
              </div>
              <div class="actions">
                ${hasScannedPages ? `<button class="secondary dark-scan-test-btn ${darkScanActive ? "is-switched-on" : ""}" type="button" id="toggleDarkScanReverseBtn" aria-pressed="${darkScanActive ? "true" : "false"}" title="${escapeHtml(darkScanCopy("tip"))}" style="min-height:28px;padding:0 10px;font-size:12px;">${escapeHtml(darkScanCopy("btn"))}</button>` : ""}
                <button class="secondary ${state.resultsStackedMode ? "is-switched-on" : ""}" type="button" id="toggleLayoutModeBtn" aria-pressed="${state.resultsStackedMode ? "true" : "false"}" style="min-height:28px;padding:0 10px;font-size:12px;">
                  ${escapeHtml(state.resultsStackedMode ? t("spatialAlignmentMode") : t("stackedCardsMode"))}
                </button>
                <button class="secondary ${state.overlaysVisible ? "is-switched-on" : ""}" type="button" id="toggleOverlaysBtn" aria-pressed="${state.overlaysVisible ? "true" : "false"}" style="min-height:28px;padding:0 10px;font-size:12px;">
                  ${escapeHtml(state.overlaysVisible ? t("hideHighlights") : t("showHighlights"))}
                </button>
                <button class="secondary ${expandedSet.size >= breakdown.length && breakdown.length > 0 ? "is-switched-on" : ""}" type="button" id="toggleExpandAllBtn" aria-pressed="${expandedSet.size >= breakdown.length && breakdown.length > 0 ? "true" : "false"}" style="min-height:28px;padding:0 10px;font-size:12px;">
                  ${escapeHtml(expandedSet.size >= breakdown.length && breakdown.length > 0 ? t("collapseAll") : t("expandAll"))}
                </button>
              </div>
            </div>

            <div class="q-pills ${state.prefs && state.prefs.singleRowPills ? "is-single-row" : ""}">${qJumpPills}</div>

            <div class="spatial-viewport" id="spatialViewport" data-scroll-inner>
              <div class="spatial-stage" id="spatialStage">
                <svg class="spatial-connector-svg" id="spatialConnectorSvg" aria-hidden="true"></svg>
                <div class="spatial-pages-col" id="spatialPagesCol">${pagesHtml}</div>
                <div class="spatial-schemes-col ${useStackedCards ? "is-stacked-mode" : ""}" id="spatialSchemesCol">${schemeCardsHtml}</div>
              </div>
            </div>
          </div>
        `;
      } else {
        workbenchSectionHtml = `
          <div class="panel markings-dock" data-scroll-dock>
            <div class="panel-header">
              <div class="q-pills ${state.prefs && state.prefs.singleRowPills ? "is-single-row" : ""}">${qJumpPills}</div>
              <button class="secondary ${expandedSet.size >= breakdown.length && breakdown.length > 0 ? "is-switched-on" : ""}" type="button" id="toggleExpandAllBtn" aria-pressed="${expandedSet.size >= breakdown.length && breakdown.length > 0 ? "true" : "false"}" style="min-height:28px;padding:0 10px;font-size:12px;">
                ${escapeHtml(expandedSet.size >= breakdown.length && breakdown.length > 0 ? t("collapseAll") : t("expandAll"))}
              </button>
            </div>
            <div class="panel-body">
              <div class="spatial-schemes-col is-stacked-mode" id="spatialSchemesCol" data-scroll-inner>${schemeCardsHtml}</div>
            </div>
          </div>
        `;
      }

      // Classic Two-Column Question-by-Question Marking Table ("Original scanned answers:" | "The marking explanations:")
      const buildLedgerTableRowsHtml = () => {
        const visibleTableRows = breakdown
          .map((row, idx) => ({ row, idx }))
          .filter(({ row }) => !state.tableFlaggedOnly || row.reviewFlag || row.contradictionDetected || Number(row.confidence ?? 1) < 0.78);

        return visibleTableRows.map(({ row, idx }) => {
          const { qKey, explanationCellHtml } = getRowDetails(row);
          const stCls = `st-${row.statusColor || "red"}`;
          const ansText = extractScannedAnswerText(row);
          const quoteTerms = (row.pointLedger || []).map((p) => p && p.verbatimQuote).filter(Boolean);
          return `
            <tr data-q-key="${escapeHtml(qKey)}">
              <td>
                <div class="actions" style="justify-content:space-between;">
                  <strong style="font-family:var(--font-serif);font-size:18px;">Q${escapeHtml(qKey)}</strong>
                  <span class="status-chip ${stCls}">${escapeHtml(t("scoreLabel"))}: ${number(row.marks)} / ${number(row.maxQuestionMarks)}</span>
                </div>
                <div class="scanned-ans-pre">${ansText ? highlightEvidenceInText(ansText, quoteTerms) : `<span class="muted">${escapeHtml(t("noWrittenAnswer"))}</span>`}</div>
              </td>
              <td>
                <div class="qa-score-bar" style="margin-bottom:8px;">
                  <div class="qa-score-title">
                    <span>${escapeHtml(t("adjustScore"))}</span>
                    <input class="override-input" type="number" min="0" max="${Number(row.maxQuestionMarks)}" step="0.5" value="${Number(row.marks)}" data-override-idx="${idx}" title="${t("overrideScore")}">
                    <span>/ ${number(row.maxQuestionMarks)}</span>
                  </div>
                  ${buildSaveReviewBtnHtml(qKey, "", { compact: false })}
                </div>
                ${explanationCellHtml}
              </td>
            </tr>
          `;
        }).join("") || `<tr><td colspan="2" class="muted">${escapeHtml(t("noFlaggedQuestions"))}</td></tr>`;
      };

      const tableRowsHtml = buildLedgerTableRowsHtml();

      const tableSectionHtml = `
        <div class="panel">
          <div class="panel-header">
            <h3 class="panel-title">${escapeHtml(t("markingLedgerTitle"))}</h3>
            <div class="actions">
              <label class="check-item tint-switch">
                <input type="checkbox" id="toggleTableFlaggedOnly" ${state.tableFlaggedOnly ? "checked" : ""}>
                <span>${escapeHtml(t("flaggedOnlyFilter"))}</span>
              </label>
            </div>
          </div>
          <div class="panel-body">
            <div class="qa-table-wrap">
              <table class="qa-explain-table">
                <thead>
                  <tr>
                    <th>${escapeHtml(t("tableColScanned"))}</th>
                    <th>${escapeHtml(t("tableColExplanation"))}</th>
                  </tr>
                </thead>
                <tbody id="markingLedgerTbody">
                  ${tableRowsHtml}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      `;

      const isPrevView = state.viewMode === "previous" && Boolean(state.previousSession);

      const summaryFeedbackHtml = result.studentSummary ? `
        <div class="summary-compact-bar ${state.summaryExpanded ? "is-expanded" : ""}" id="topSummaryBar">
          <div class="summary-text-body rich-md" style="flex:1 1 auto;min-width:0;">${formatRichText(result.studentSummary)}</div>
          <button type="button" class="q-expand-btn" id="toggleSummaryBtn">${escapeHtml(state.summaryExpanded ? t("lessUp") : t("moreDown"))}</button>
        </div>
      ` : "";

      const notesToggleChipHtml = hasNotes ? `
        <button type="button" class="badge-mini canton-toggle-pill" id="toggleReviewNotesBtn" aria-expanded="${showCanton ? "true" : "false"}">
          <span class="dot warn" style="width:5.5px;height:5.5px;"></span>
          <span>${allNotes.length === 1 ? escapeHtml(t("noteChipSingle")) : `${allNotes.length || 1} ${escapeHtml(t("notesChipSuffix"))}`}</span>
        </button>
      ` : "";

      panelRoot.innerHTML = `
        <div class="stack-lg">
          <div class="results-top-bar">
            <div class="score-hero">
              ${scoreRingSvg(pct, { animateFromZero: shouldAnimateHero })}
              <div>
                <div class="score"><span class="score-val-num">${shouldAnimateHero ? "0" : number(result.totalAwarded)}</span><small>/ ${number(result.maxMarks)}</small></div>
                <div class="actions" style="gap:7px;margin-top:5px;">
                  <span class="grade-badge">${escapeHtml(state.language === "zh" ? `等级 ${band}` : `Grade ${band}`)}</span>
                  ${isPrevView ? `<span class="badge-mini">${escapeHtml(t("historySessionBadge"))}</span>` : ""}
                  ${String(result.audit?.markSchemeSource || "").startsWith("autonomous") ? `<span class="badge-mini">${escapeHtml(t("aiMarkSchemeBadge"))}</span>` : ""}
                  <span class="badge-mini mono">${overallConfPct}${t("confSuffix")}</span>
                  ${notesToggleChipHtml}
                </div>
              </div>
            </div>

            <div class="actions">
              ${state.batchResult ? `<button class="secondary" type="button" id="backToBatchBtn">${escapeHtml(t("backToBatchBtn"))}</button>` : ""}
              <button class="secondary review-queue-pill" type="button" id="openReviewQueueBtn">
                <span class="sf-icon sf-book sf-13" aria-hidden="true"></span>
                <span>${escapeHtml(t("openSavedReviewsBtn"))}</span>
                ${(() => { const cnt = (Array.isArray(state.reviews) ? state.reviews : []).filter((r) => String(r.status || "open") === "open").length; return cnt > 0 ? `<span class="review-queue-count">${cnt}</span>` : ""; })()}
              </button>
              <button class="secondary ${!state.uploadCollapsed ? "is-switched-on" : ""}" type="button" id="toggleUploadPaneBtn" aria-pressed="${!state.uploadCollapsed ? "true" : "false"}">${escapeHtml(state.uploadCollapsed ? t("showUploadPane") : t("hideUploadPane"))}</button>
              <button class="primary" type="button" id="exportPdfButton">${SVG.download}<span>${escapeHtml(t("exportPdf"))}</span></button>
              <button class="secondary" type="button" id="exportTranscriptPdfButton">${SVG.download}<span>${escapeHtml(t("exportTranscriptPdf") || "Transcript PDF")}</span></button>
              <button class="secondary" type="button" id="exportButton">${SVG.download}<span>${escapeHtml(t("exportWord"))}</span></button>
              <button class="secondary" type="button" id="exportHtmlButton">${SVG.download}<span>${escapeHtml(t("exportHtml"))}</span></button>
              <button class="apple-close-circle" type="button" id="closeMarkingWindowBtn" title="${escapeHtml(t("closeAria"))}" aria-label="${escapeHtml(t("closeAria"))}">${SVG.xmark}</button>
            </div>
          </div>
          ${cantonHtml}
          ${summaryFeedbackHtml}
          ${workbenchSectionHtml}
          ${tableSectionHtml}
        </div>
      `;

      if (shouldAnimateHero && typeof animateScoreHero === "function") {
        animateScoreHero(panelRoot, Number(result.totalAwarded || 0), maxM, pct);
      }

      syncDarkScanControlsDom();

      const hydrateCardDrawer = (qk) => {
        const keyStr = String(qk || "");
        const escQ = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(keyStr) : keyStr;
        const innerEl = panelRoot.querySelector(`[data-lazy-drawer-q="${escQ}"]`);
        if (!innerEl || innerEl.dataset.hydrated === "1") return;
        const realIdx = breakdown.findIndex((r) => String(r.questionNumber) === keyStr);
        if (realIdx < 0) return;
        innerEl.innerHTML = buildCardDrawerInnerHtml(breakdown[realIdx], realIdx);
        innerEl.dataset.hydrated = "1";
      };

      const syncExpandAllLabel = () => {
        const allBtn = $("#toggleExpandAllBtn");
        if (!allBtn) return;
        const allOpen = breakdown.length > 0 && state.expandedQuestions.size >= breakdown.length;
        allBtn.classList.toggle("is-switched-on", allOpen);
        allBtn.setAttribute("aria-pressed", String(allOpen));
        allBtn.textContent = allOpen ? t("collapseAll") : t("expandAll");
      };

      const setCardExpandedState = (qk, willExpand) => {
        const keyStr = String(qk || "");
        if (willExpand) {
          state.expandedQuestions.add(keyStr);
          hydrateCardDrawer(keyStr);
        } else {
          state.expandedQuestions.delete(keyStr);
        }
        const escQ = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(keyStr) : keyStr;
        const card = panelRoot.querySelector(`.scheme-anchor-card[data-q-key="${escQ}"]`);
        if (card) {
          card.classList.toggle("is-expanded", willExpand);
          card.querySelectorAll("[data-expand-q]").forEach((b) => {
            b.setAttribute("aria-expanded", willExpand ? "true" : "false");
            b.textContent = willExpand ? t("collapse") : t("expand");
          });
        }
        syncExpandAllLabel();
        layoutSpatialWorkbench(true);
      };

      state._hydrateCardDrawer = hydrateCardDrawer;
      state._syncExpandAllLabel = syncExpandAllLabel;
      state._setCardExpandedState = setCardExpandedState;
      state._buildLedgerTableRowsHtml = buildLedgerTableRowsHtml;

      const vpScrollEl = $("#spatialViewport");
      if (vpScrollEl && hasSpatialPages) {
        const markUserScrolled = () => {
          state.userScrolledWorkbench = true;
          state.pendingInitialWorkbenchAlign = false;
        };
        vpScrollEl.addEventListener("wheel", markUserScrolled, { passive: true });
        vpScrollEl.addEventListener("pointerdown", markUserScrolled, { passive: true });
      }

      if (hasSpatialPages) {
        const imgs = Array.from(panelRoot.querySelectorAll(".script-page-img"));
        imgs.forEach((img) => {
          img.addEventListener("error", () => {
            if (img.dataset.errHandled) return;
            img.dataset.errHandled = "1";
            const fallback = document.createElement("div");
            fallback.className = "empty";
            fallback.style.minHeight = "200px";
            fallback.innerHTML = `<div class="empty-sub">${escapeHtml(t("pageImageUnavailable"))} (${escapeHtml(img.getAttribute("alt") || t("scriptShort"))})</div>`;
            img.replaceWith(fallback);
            scheduleSpatialLayout(true);
          }, { once: true });
          if (!img.complete) {
            img.addEventListener("load", () => scheduleSpatialLayout(true), { once: true });
          }
        });
        scheduleSpatialLayout(true);
        if (state.pendingInitialWorkbenchAlign) {
          state._alignTimer = setTimeout(() => {
            scheduleSpatialLayout(true);
            state.pendingInitialWorkbenchAlign = false;
            state._alignTimer = null;
          }, 190);
        }
        if (typeof ResizeObserver !== "undefined") {
          const stageEl = $("#spatialStage");
          if (stageEl) {
            const pagesEl = $("#spatialPagesCol");
            let lastStageW = stageEl.offsetWidth || 0;
            let lastPagesH = pagesEl ? (pagesEl.offsetHeight || 0) : 0;
            state.spatialObserver = new ResizeObserver(() => {
              const curW = stageEl.offsetWidth || 0;
              const curPagesH = pagesEl ? (pagesEl.offsetHeight || 0) : 0;
              if (curW === lastStageW && curPagesH === lastPagesH) return;
              lastStageW = curW;
              lastPagesH = curPagesH;
              scheduleSpatialLayout(true);
            });
            state.spatialObserver.observe(stageEl);
            if (pagesEl) state.spatialObserver.observe(pagesEl);
          }
        }
        if (activeQ && activeQ !== "ALL") {
          setTimeout(() => focusQuestionInWorkbench(activeQ, { scroll: false }), 60);
        }
      }
      if (typeof ScrollDockController !== "undefined") {
        ScrollDockController.invalidate();
        ScrollDockController.syncListeners();
      }
      if (typeof syncReviewScrollFabVisibility === "function") {
        syncReviewScrollFabVisibility();
      }
    }

    function buildSaveReviewBtnHtml(qKey, pointId = "", { compact = false } = {}) {
      const saved = Boolean(typeof findOpenReviewItem === "function" && findOpenReviewItem(qKey, pointId));
      const iconCls = saved ? "sf-check-circle" : "sf-book";
      const label = compact
        ? (saved ? t("savedReviewShort") : t("saveReviewShort"))
        : (saved ? t("savedForReview") : t("saveForReview"));
      const tip = saved ? t("savedForReview") : t("saveForReview");
      return `<button type="button" class="q-expand-btn review-save-btn${compact ? " is-compact" : ""}${saved ? " is-saved" : ""}" data-save-review="1" data-review-q="${escapeHtml(qKey)}" data-review-point="${escapeHtml(pointId)}" aria-pressed="${saved ? "true" : "false"}" title="${escapeHtml(tip)}"><span class="sf-icon ${iconCls} sf-11" aria-hidden="true"></span><span>${escapeHtml(label)}</span></button>`;
    }

    let _reviewScrollFabBound = false;
    let _reviewScrollFabRaf = 0;

    function updateReviewScrollFabEdges() {
      const fab = $("#reviewScrollFab");
      if (!fab || fab.hidden) return;
      const topBtn = $("#scrollReviewTopBtn");
      const botBtn = $("#scrollReviewBottomBtn");
      const inner = document.querySelector("#view-mark [data-scroll-inner]");
      const winY = window.scrollY || 0;
      const winMax = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      const inY = inner ? (inner.scrollTop || 0) : 0;
      const inMax = inner ? Math.max(0, inner.scrollHeight - inner.clientHeight) : 0;
      const atTop = winY <= 4 && inY <= 4;
      const atBottom = (winMax <= 4 || winY >= winMax - 4) && (inMax <= 4 || inY >= inMax - 4);
      if (topBtn) topBtn.classList.toggle("is-at-edge", atTop);
      if (botBtn) botBtn.classList.toggle("is-at-edge", atBottom);
    }

    function scheduleReviewScrollFabEdges() {
      if (_reviewScrollFabRaf) return;
      _reviewScrollFabRaf = requestAnimationFrame(() => {
        _reviewScrollFabRaf = 0;
        updateReviewScrollFabEdges();
      });
    }

    function bindReviewScrollFabOnce() {
      if (_reviewScrollFabBound) return;
      const fab = $("#reviewScrollFab");
      if (!fab) return;
      _reviewScrollFabBound = true;
      const scrollBoth = (toBottom) => {
        const behavior = (state.prefs && state.prefs.reduceMotion) ? "auto" : "smooth";
        state.userScrolledWorkbench = true;
        state.pendingInitialWorkbenchAlign = false;
        const inner = document.querySelector("#view-mark [data-scroll-inner]");
        if (inner) {
          inner.scrollTo({ top: toBottom ? inner.scrollHeight : 0, behavior });
        }
        const winTarget = toBottom ? Math.max(0, document.documentElement.scrollHeight - window.innerHeight) : 0;
        window.scrollTo({ top: winTarget, behavior });
        setTimeout(scheduleReviewScrollFabEdges, 220);
      };
      const topBtn = $("#scrollReviewTopBtn");
      const botBtn = $("#scrollReviewBottomBtn");
      if (topBtn) topBtn.addEventListener("click", () => scrollBoth(false));
      if (botBtn) botBtn.addEventListener("click", () => scrollBoth(true));
      window.addEventListener("scroll", scheduleReviewScrollFabEdges, { passive: true });
      window.addEventListener("resize", scheduleReviewScrollFabEdges, { passive: true });
    }

    function syncReviewScrollFabVisibility() {
      const fab = $("#reviewScrollFab");
      if (!fab) return;
      bindReviewScrollFabOnce();
      const shouldShow = state.activeTab === "mark" && Boolean(state.result);
      fab.hidden = !shouldShow;
      if (shouldShow) {
        const inner = document.querySelector("#view-mark [data-scroll-inner]");
        if (inner && inner.dataset.fabScrollBound !== "1") {
          inner.dataset.fabScrollBound = "1";
          inner.addEventListener("scroll", scheduleReviewScrollFabEdges, { passive: true });
        }
        scheduleReviewScrollFabEdges();
      }
    }
