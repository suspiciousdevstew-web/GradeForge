    function gradeBand(pct) {
      if (pct >= 85) return "A*";
      if (pct >= 75) return "A";
      if (pct >= 65) return "B";
      if (pct >= 55) return "C";
      if (pct >= 45) return "D";
      if (pct >= 35) return "E";
      return "U";
    }

    function scoreRingSvg(pct, { animateFromZero = false } = {}) {
      const r = 28;
      const circ = 2 * Math.PI * r;
      const clamped = Math.max(0, Math.min(100, pct));
      const offset = circ * (1 - clamped / 100);
      const initialOffset = animateFromZero ? circ : offset;
      return `
        <div class="ring-wrap" aria-hidden="true">
          <svg width="68" height="68" viewBox="0 0 68 68">
            <circle cx="34" cy="34" r="${r}" fill="none" stroke="var(--line)" stroke-width="3"/>
            <circle class="ring-arc" cx="34" cy="34" r="${r}" fill="none" stroke="var(--apple-blue)" stroke-width="3"
              stroke-dasharray="${circ.toFixed(2)}" stroke-dashoffset="${initialOffset.toFixed(2)}"
              data-target-offset="${offset.toFixed(2)}"
              stroke-linecap="round" transform="rotate(-90 34 34)"/>
          </svg>
          <div class="ring-pct">${animateFromZero ? "0" : Math.round(pct)}%</div>
        </div>
      `;
    }

    function animateScoreHero(panelRoot, targetAwarded, _maxMarks, targetPct) {
      if (!panelRoot) return;
      const arc = panelRoot.querySelector(".ring-arc");
      const pctEl = panelRoot.querySelector(".ring-pct");
      const numEl = panelRoot.querySelector(".score-val-num");
      const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reduceMotion) {
        if (arc && arc.dataset.targetOffset) arc.setAttribute("stroke-dashoffset", arc.dataset.targetOffset);
        if (pctEl) pctEl.textContent = `${Math.round(targetPct)}%`;
        if (numEl) numEl.textContent = number(targetAwarded);
        return;
      }
      requestAnimationFrame(() => {
        if (arc && arc.dataset.targetOffset) {
          arc.style.strokeDashoffset = arc.dataset.targetOffset;
        }
      });
      const dur = 380;
      const startTs = performance.now();
      const hasHalf = Math.abs(targetAwarded - Math.round(targetAwarded)) > 0.01;
      const stepFrame = (now) => {
        const t = Math.min(1, (now - startTs) / dur);
        const eased = 1 - Math.pow(1 - t, 3);
        if (pctEl) pctEl.textContent = `${Math.round(targetPct * eased)}%`;
        if (numEl) {
          const curVal = targetAwarded * eased;
          const snapped = t >= 1 ? targetAwarded : (hasHalf ? Math.round(curVal * 2) / 2 : Math.round(curVal));
          numEl.textContent = number(snapped);
        }
        if (t < 1) requestAnimationFrame(stepFrame);
      };
      requestAnimationFrame(stepFrame);
    }

    function computeStatusColor(marks, maxMarks) {
      const denom = Math.max(0.5, Number(maxMarks || 0));
      const r = Number(marks || 0) / denom;
      if (r >= 0.75) return "green";
      if (r >= 0.30) return "yellow";
      return "red";
    }

    function statusColorLabel(color) {
      if (color === "green") return t("legendGreen");
      if (color === "yellow") return t("legendYellow");
      return t("legendRed");
    }

    function extractScannedAnswerText(row) {
      if (!row) return "";
      const cleanSnippet = (val) => {
        let s = String(val || "");
        if (s.includes("\n[On-Device OCR]:")) {
          const headPart = s.split("\n[On-Device OCR]:", 1)[0].trim();
          if (headPart) s = headPart;
        }
        return s
          .replace(/^\s*\[(?:Reorganized\s+Multi-Page\s+Question[^\]]*|Shared\s+Question[^\]]*|Shared\/Routed\s+Student\s+Working\s+Zone[^\]]*|Verified\s+Multimodal\s+Page\s+Transcription[^\]]*|On-Device\s+OCR|UNVERIFIED_OCR|(?:SHARED_WORKING_ZONE|QUESTION_ZONE|PAGE\s+\d+)[^\]]*)\]\s*:?\s*/gim, "")
          .replace(/---\s*Page\s+\d+[^\n]*---/gi, "")
          .replace(/[\uE000-\uF8FF]/g, "")
          .replace(/\n{3,}/g, "\n\n")
          .trim();
      };
      const direct = cleanSnippet(row.scannedAnswer);
      if (direct) return direct;
      if (Array.isArray(row.answerSegments) && row.answerSegments.length) {
        const segTxt = row.answerSegments
          .map((sg) => cleanSnippet(sg && (sg.text || sg.snippet || "")))
          .filter(Boolean)
          .join("\n");
        if (segTxt) return segTxt;
      }
      const quotes = [];
      (row.pointLedger || []).forEach((pt) => {
        const q = cleanSnippet(pt && pt.verbatimQuote);
        if (q && !quotes.includes(q)) quotes.push(q);
      });
      if (quotes.length) return quotes.join("\n");
      if (Array.isArray(row.evidence) && row.evidence.length) {
        const ev = row.evidence.map((e) => cleanSnippet(e)).filter(Boolean);
        if (ev.length) return ev.join("\n");
      }
      return "";
    }

    function compactUiExplanationText(raw, maxChars = 190) {
      if (!raw) return "";
      let s = String(raw)
        .replace(/(\d+\.\d{3,4})\d{4,}/g, (_m, p1) => p1.replace(/0+$/, "").replace(/\.$/, ""))
        .replace(/\b(d?M|A|B|R|E)([1-9])\s+\[\1\2\]/gi, "[$1$2]")
        .replace(/Awarded\s+([0-9.]+\/[0-9.]+)\s+from\s+frozen\s+point\s+ledger\s*\(no\s+points\s+credited\)\.?/gi, "$1:")
        .replace(/Awarded\s+([0-9.]+\/[0-9.]+)\s+from\s+frozen\s+point\s+ledger\s*/gi, "$1 ")
        .replace(/SymPy\s+mismatch\s*:\s*Symbolic\s+difference\s*!=\s*0/gi, "value mismatch")
        .replace(/\.{2,}/g, ".")
        .replace(/\s+/g, " ")
        .trim();
      if (s.length <= maxChars) return s;
      const sents = s.split(/(?<=[.!?])\s+/).filter(Boolean);
      if (sents.length >= 2 && (sents[0].length + 1 + sents[1].length) <= maxChars) {
        return `${sents[0]} ${sents[1]}`;
      }
      if (sents[0] && sents[0].length <= maxChars) return sents[0];
      const cut = s.lastIndexOf(" ", maxChars - 4);
      return `${s.slice(0, cut >= 60 ? cut : maxChars - 2).trim()}…`;
    }

    function explanationsSignificantlyOverlap(a, b) {
      if (!a || !b) return true;
      const na = a.toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, "");
      const nb = b.toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, "");
      if (!na || !nb || na === nb || na.includes(nb) || nb.includes(na)) return true;
      const toksA = new Set(a.toLowerCase().match(/[a-z0-9]+|[\u4e00-\u9fff]/g) || []);
      const toksB = (b.toLowerCase().match(/[a-z0-9]+|[\u4e00-\u9fff]/g) || []);
      if (!toksB.length) return true;
      const shared = toksB.filter((tok) => toksA.has(tok)).length;
      return (shared / toksB.length) >= 0.6;
    }

    function buildQuestionExplanationCellHtml(row, rItem, ledgerRows, fallbackSchemeHtml, missingHtml, metaBadges) {
      const schemeRuleNote = rItem && rItem.selectionRule ? rItem.selectionRule : "";
      const isFullMarks = Number(row.marks || 0) >= Math.max(0.5, Number(row.maxQuestionMarks || 1)) - 1e-6;
      const primaryExplain = compactUiExplanationText(row.reasoning || row.studentComment || "", 210);
      const candSecondary = (row.studentComment && row.reasoning) ? compactUiExplanationText(row.studentComment, 140) : "";
      const secondaryComment = (!isFullMarks && candSecondary && !explanationsSignificantlyOverlap(primaryExplain, candSecondary))
        ? candSecondary
        : "";
      return `
        <div class="stack" style="gap:8px;">
          ${primaryExplain ? `<div class="rich-md">${formatRichText(primaryExplain)}</div>` : ""}
          ${secondaryComment ? `<div class="small rich-md" style="color:var(--ink-2);">${formatRichText(secondaryComment)}</div>` : ""}
          ${schemeRuleNote ? `<div class="small muted">${escapeHtml(schemeRuleNote)}</div>` : ""}
          ${ledgerRows ? `<div class="ledger-list">${ledgerRows}</div>` : fallbackSchemeHtml}
          ${missingHtml}
          ${metaBadges.length ? `<div class="actions" style="gap:6px;margin-top:2px;">${metaBadges.join("")}</div>` : ""}
        </div>
      `;
    }

    function buildShortExplanation(row, rItem = null) {
      let source = compactUiExplanationText(row.studentComment || row.reasoning || "", 90)
        .replace(/[*_`#]+/g, "")
        .replace(/^\d+(?:\.\d+)?\s*\/\s*\d+(?:\.\d+)?\s*[:.]?\s*/, "")
        .replace(/^(?:awarded|score|full\s+marks(?:\s*\([^)]*\))?|correct|partially\s+correct|incorrect)\s*[:\-–—.]?\s*/i, "")
        .replace(/\s+/g, " ")
        .trim();
      if (!source && Array.isArray(row.missingPoints) && row.missingPoints.length) {
        source = `${t("missingPrefix")} ${compactUiExplanationText(row.missingPoints[0], 46)}`;
      }
      if (!source && rItem && rItem.criteria) {
        source = compactUiExplanationText(rItem.criteria, 54);
      }
      if (!source) {
        return t("clickToExpandFeedback");
      }
      const firstClause = source.split(/(?<=[.;!?])\s+/)[0].trim();
      const concise = firstClause.length <= 54 ? firstClause : source;
      if (concise.length <= 50) return concise;
      const cutSpace = concise.lastIndexOf(" ", 47);
      return `${concise.slice(0, cutSpace >= 22 ? cutSpace : 46).trim()}…`;
    }

    function formatRichText(raw, { inline = false } = {}) {
      const input = String(raw == null ? "" : raw);
      if (!input.trim()) return "";

      const stash = [];
      const put = (html) => {
        const token = `@@GFRICH_${stash.length}@@`;
        stash.push(html);
        return token;
      };

      let working = input.replace(/```([\w+-]*)\n([\s\S]*?)```/g, (_m, lang, code) => {
        const cls = lang ? ` class="language-${escapeHtml(lang)}"` : "";
        return put(`<pre><code${cls}>${escapeHtml(code)}</code></pre>`);
      });
      working = working.replace(/`([^`\n]+)`/g, (_m, code) => put(`<code>${escapeHtml(code)}</code>`));

      const renderTeX = (tex, displayMode) => {
        const cleanTex = String(tex || "").trim();
        if (!cleanTex) return "";
        if (window.katex && typeof window.katex.renderToString === "function") {
          try {
            return window.katex.renderToString(cleanTex, {
              displayMode,
              throwOnError: false,
              strict: "ignore"
            });
          } catch (_err) {
            return `<code class="mono">${escapeHtml(cleanTex)}</code>`;
          }
        }
        return `<code class="mono">${escapeHtml(cleanTex)}</code>`;
      };

      working = working.replace(/\$\$([\s\S]+?)\$\$/g, (_m, expr) => put(renderTeX(expr, true)));
      working = working.replace(/\\\[([\s\S]+?)\\\]/g, (_m, expr) => put(renderTeX(expr, true)));
      working = working.replace(/\\\(([\s\S]+?)\\\)/g, (_m, expr) => put(renderTeX(expr, false)));
      working = working.replace(/(^|[^\\$])\$(?!\s)([^$\n]{1,220}?[^\s\\$])\$(?![0-9])/g, (_m, lead, expr) => {
        return `${lead}${put(renderTeX(expr, false))}`;
      });
      working = working.replace(/(^|[^\\$])\$([A-Za-z0-9])\$/g, (_m, lead, expr) => {
        return `${lead}${put(renderTeX(expr, false))}`;
      });

      const envRe = /\\begin\{(aligned|align\*?|array|pmatrix|bmatrix|vmatrix|Bmatrix|Vmatrix|matrix|cases|equation\*?|gather\*?|split)\}([\s\S]*?)(?:\\end\{\1\}|$)/g;
      working = working.replace(envRe, (full, env, body) => {
        if (full.includes("@@GFRICH_")) return full;
        const tex = `\\begin{${env}}${body}\\end{${env}}`;
        return put(renderTeX(tex, true));
      });

      const latexCmdRe = /\\(?:frac|dfrac|tfrac|sqrt|sum|int|oint|prod|lim|sin|cos|tan|sec|csc|cot|ln|log|pm|mp|times|cdot|leq|geq|neq|approx|infty|partial|Rightarrow|implies|alpha|beta|gamma|delta|theta|lambda|mu|pi|sigma|omega|Delta|Sigma|Omega|text|mathrm|mathbf|mathbb|overline|vec|hat|left|right|binom)(?![A-Za-z])/;
      const tryStrictTeX = (tex, displayMode = false) => {
        const cleanTex = String(tex || "").trim();
        if (!cleanTex || cleanTex.includes("@@GFRICH_")) return null;
        if (window.katex && typeof window.katex.renderToString === "function") {
          try {
            return window.katex.renderToString(cleanTex, {
              displayMode,
              throwOnError: true,
              strict: "ignore"
            });
          } catch (_err) {
            return null;
          }
        }
        return null;
      };
      const repairTruncatedTeX = (tex) => {
        let tx = String(tex || "").trim();
        if (!tx) return tx;
        tx = tx.replace(/(?<!\\)&/g, "\\&");
        tx = tx.replace(/(?:[+\-=,]\s*)*(?:\\[A-Za-z]*(?:\{[^{}]*)?|[\^_]\{?[^\s}]*)$/, "").trim();
        let depth = 0;
        for (let i = 0; i < tx.length; i++) {
          const ch = tx[i];
          if (ch === "\\" && i + 1 < tx.length) { i++; continue; }
          if (ch === "{") depth++;
          else if (ch === "}" && depth > 0) depth--;
        }
        if (depth > 0 && depth <= 4) tx += "}".repeat(depth);
        const leftCount = (tx.match(/\\left(?![A-Za-z])/g) || []).length;
        const rightCount = (tx.match(/\\right(?![A-Za-z])/g) || []).length;
        if (leftCount > rightCount && leftCount - rightCount <= 4) {
          tx += " \\right.".repeat(leftCount - rightCount);
        }
        return tx;
      };
      working = working.split("\n").map((line) => {
        if (!line || !latexCmdRe.test(line)) return line;
        const prefixMatch = line.match(/^(\s*(?:\([a-zA-Z0-9]{1,4}\)|[a-zA-Z0-9]{1,4}\))\s*:?\s*)([\s\S]*)$/);
        const lead = prefixMatch ? prefixMatch[1] : "";
        const rest = prefixMatch ? prefixMatch[2] : line;
        if (!rest || !latexCmdRe.test(rest)) return line;
        const nonText = rest.replace(/\\text\{[^{}]*\}/g, " ");
        const hasProseRun = /\b[A-Za-z]{3,}\s+[A-Za-z]{2,}\s+[A-Za-z]{2,}\b/.test(nonText.replace(/\\[A-Za-z]+/g, " "));
        if (!hasProseRun && !rest.includes("@@GFRICH_")) {
          const repaired = repairTruncatedTeX(rest);
          const renderedLine = tryStrictTeX(rest, false)
            || (repaired && tryStrictTeX(repaired, false))
            || renderTeX(repaired || rest, false);
          if (renderedLine) return `${lead}${put(renderedLine)}`;
        }
        const fragRe = /@@GFRICH_\d+@@|[A-Za-z0-9)]+\s*[\^_]\s*\{[^{}]*\\[A-Za-z]+[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|(?:[A-Za-z0-9_()[\]|+-]+\s*=\s*)?\\[A-Za-z]+(?:\s*\{[^{}]*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}[^{}]*)*\}|\s*[\^_](?:\{[^{}]*\}|[A-Za-z0-9])|\s*[+\-*/=<>]\s*[A-Za-z0-9\\{}^_().|]+)*/g;
        const nextRest = rest.replace(fragRe, (frag) => {
          if (frag.startsWith("@@GFRICH_")) return frag;
          const renderedFrag = tryStrictTeX(frag, false);
          return renderedFrag ? put(renderedFrag) : frag;
        });
        return `${lead}${nextRest}`;
      }).join("\n");

      let safe = escapeHtml(working);
      let rendered = safe;
      if (window.marked) {
        try {
          if (inline && typeof window.marked.parseInline === "function") {
            rendered = window.marked.parseInline(safe, { breaks: true, gfm: true });
          } else if (typeof window.marked.parse === "function") {
            rendered = window.marked.parse(safe, { breaks: true, gfm: true });
          }
        } catch (_err) {
          rendered = safe.replace(/\n/g, "<br>");
        }
      } else {
        rendered = safe.replace(/\n/g, "<br>");
      }

      return rendered.replace(/@@GFRICH_(\d+)@@/g, (_m, idx) => stash[Number(idx)] || "");
    }

    function setupTopbarHeightObserver() {
      const topbar = $(".topbar");
      if (!topbar) return;
      let lastTopbarH = 0;
      const updateVar = () => {
        const rawH = topbar.offsetHeight || topbar.getBoundingClientRect().height || 54;
        const h = Math.min(120, Math.max(40, Math.round(rawH)));
        if (h === lastTopbarH) return;
        lastTopbarH = h;
        document.documentElement.style.setProperty("--topbar-h", `${h}px`);
      };
      updateVar();
      if (typeof ResizeObserver !== "undefined") {
        const ro = new ResizeObserver(updateVar);
        ro.observe(topbar);
      } else {
        window.addEventListener("resize", updateVar);
      }
    }

    function drawSpatialConnectors(force = false) {
      layoutSpatialWorkbench(force);
    }

    const ScrollDockController = {
      _initialized: false,
      _touchY: null,
      _touchX: null,
      _ctxCache: undefined,
      _ctxRaf: 0,

      invalidate() {
        this._ctxCache = undefined;
      },

      resetForActiveView() {
        this._touchY = null;
        this._touchX = null;
        this.invalidate();
      },

      _resolveTargetDock() {
        if (this._ctxCache !== undefined) return this._ctxCache;
        const scheduleClear = () => {
          if (!this._ctxRaf && typeof requestAnimationFrame === "function") {
            this._ctxRaf = requestAnimationFrame(() => {
              this._ctxCache = undefined;
              this._ctxRaf = 0;
            });
          }
        };
        const activeView = document.querySelector("section.view.active");
        if (!activeView) {
          this._ctxCache = null;
          scheduleClear();
          return null;
        }
        const dockEl = activeView.querySelector("[data-scroll-dock]");
        if (!dockEl || dockEl.offsetParent === null) {
          this._ctxCache = null;
          scheduleClear();
          return null;
        }
        const inner = dockEl.querySelector("[data-scroll-inner]");
        if (!inner || inner.clientHeight <= 0 || inner.scrollHeight <= inner.clientHeight + 2) {
          this._ctxCache = null;
          scheduleClear();
          return null;
        }
        const topbar = document.querySelector(".topbar");
        const topbarH = topbar ? Math.max(0, Math.ceil(topbar.offsetHeight || 52)) : 52;
        const dockRect = dockEl.getBoundingClientRect();
        const dockDocTop = dockRect.top + window.scrollY;
        const maxWindowScrollY = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
        const dockSnapY = Math.max(0, Math.min(maxWindowScrollY, Math.round(dockDocTop - topbarH - 8)));
        const innerMax = Math.max(0, inner.scrollHeight - inner.clientHeight);
        const ctx = { activeView, dockEl, inner, dockSnapY, maxWindowScrollY, innerMax };
        this._ctxCache = ctx;
        scheduleClear();
        return ctx;
      },

      _shouldBypass(e, dockEl, inner, dx, dy) {
        if (e.ctrlKey || e.metaKey) return true;
        if (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 1.5) return true;
        const target = e.target instanceof Element ? e.target : null;
        if (!target) return false;
        let cur = target;
        while (cur && cur !== document.body) {
          if (cur !== inner && cur !== dockEl && cur.scrollHeight > cur.clientHeight + 2) {
            const ovY = window.getComputedStyle(cur).overflowY;
            const isFormInput = cur.matches("textarea, select, input, [contenteditable='true']");
            if (isFormInput || ovY === "auto" || ovY === "scroll") {
              if ((dy > 0 && cur.scrollTop < cur.scrollHeight - cur.clientHeight - 1) || (dy < 0 && cur.scrollTop > 1)) {
                return true;
              }
            }
          }
          cur = cur.parentElement;
        }
        return false;
      },

      _applyDelta(e, dy, dx = 0) {
        if (!Number.isFinite(dy) || Math.abs(dy) < 0.01) return false;
        const ctx = this._resolveTargetDock();
        if (!ctx) return false;
        const { dockEl, inner, dockSnapY, maxWindowScrollY, innerMax } = ctx;
        if (this._shouldBypass(e, dockEl, inner, dx, dy)) return false;

        const target = e.target instanceof Element ? e.target : null;
        const EPS = 2.5;
        let handled = false;
        const winY = window.scrollY;
        const inTop = inner.scrollTop;

        if (dy > 0) {
          let rem = dy;
          if (winY < dockSnapY - EPS && inTop < innerMax - 0.5) {
            e.preventDefault();
            handled = true;
            const stepWin = Math.min(rem, dockSnapY - winY);
            window.scrollTo(0, winY + stepWin);
            rem -= stepWin;
          }
          if (rem > 0 && Math.abs(window.scrollY - dockSnapY) <= EPS && inner.scrollTop < innerMax - 0.5) {
            if (!handled) e.preventDefault();
            handled = true;
            if (Math.abs(window.scrollY - dockSnapY) > 0.5) window.scrollTo(0, dockSnapY);
            const stepInner = Math.min(rem, innerMax - inner.scrollTop);
            inner.scrollTop += stepInner;
            rem -= stepInner;
          } else if (rem > 0 && window.scrollY > dockSnapY + EPS && target && inner.contains(target) && inner.scrollTop < innerMax - 0.5) {
            if (!handled) e.preventDefault();
            handled = true;
            const stepInner = Math.min(rem, innerMax - inner.scrollTop);
            inner.scrollTop += stepInner;
            rem -= stepInner;
          }
          if (rem > 0 && inner.scrollTop >= innerMax - 0.5 && window.scrollY < maxWindowScrollY - 0.5 && (handled || (target && dockEl.contains(target)))) {
            if (!handled) e.preventDefault();
            handled = true;
            window.scrollTo(0, Math.min(maxWindowScrollY, window.scrollY + rem));
          }
          return handled;
        }

        let rem = dy;
        if (winY > dockSnapY + EPS && inTop > 0.5) {
          e.preventDefault();
          handled = true;
          const stepWin = Math.max(rem, dockSnapY - winY);
          window.scrollTo(0, winY + stepWin);
          rem -= stepWin;
        }
        if (rem < 0 && Math.abs(window.scrollY - dockSnapY) <= EPS && inner.scrollTop > 0.5) {
          if (!handled) e.preventDefault();
          handled = true;
          if (Math.abs(window.scrollY - dockSnapY) > 0.5) window.scrollTo(0, dockSnapY);
          const stepInner = Math.max(rem, -inner.scrollTop);
          inner.scrollTop += stepInner;
          rem -= stepInner;
        } else if (rem < 0 && window.scrollY < dockSnapY - EPS && inner.scrollTop > 0.5 && ((target && inner.contains(target)) || window.scrollY <= EPS)) {
          if (!handled) e.preventDefault();
          handled = true;
          const stepInner = Math.max(rem, -inner.scrollTop);
          inner.scrollTop += stepInner;
          rem -= stepInner;
        }
        if (rem < 0 && inner.scrollTop <= 0.5 && window.scrollY > 0.5 && (handled || (target && dockEl.contains(target)))) {
          if (!handled) e.preventDefault();
          handled = true;
          window.scrollTo(0, Math.max(0, window.scrollY + rem));
        }
        return handled;
      },

      init() {
        if (this._initialized) return;
        this._initialized = true;
        window.addEventListener("wheel", (e) => {
          const dy = e.deltaMode === 1 ? e.deltaY * 18 : (e.deltaMode === 2 ? e.deltaY * window.innerHeight * 0.85 : e.deltaY);
          const dx = e.deltaMode === 1 ? e.deltaX * 18 : (e.deltaMode === 2 ? e.deltaX * window.innerHeight * 0.85 : e.deltaX);
          this._applyDelta(e, dy, dx);
        }, { passive: false });

        window.addEventListener("touchstart", (e) => {
          if (e.touches && e.touches.length === 1) {
            this._touchY = e.touches[0].clientY;
            this._touchX = e.touches[0].clientX;
          }
        }, { passive: true });

        window.addEventListener("touchmove", (e) => {
          if (this._touchY === null || !e.touches || e.touches.length !== 1) return;
          const cy = e.touches[0].clientY;
          const cx = e.touches[0].clientX;
          const dy = this._touchY - cy;
          const dx = (this._touchX ?? cx) - cx;
          this._touchY = cy;
          this._touchX = cx;
          this._applyDelta(e, dy, dx);
        }, { passive: false });

        window.addEventListener("keydown", (e) => {
          const target = e.target instanceof Element ? e.target : null;
          if (target && target.closest("input, textarea, select, button, [role='separator'], [contenteditable='true']")) return;
          let dy = 0;
          if (e.key === "ArrowDown") dy = 64;
          else if (e.key === "ArrowUp") dy = -64;
          else if (e.key === "PageDown") dy = Math.round(window.innerHeight * 0.8);
          else if (e.key === "PageUp") dy = -Math.round(window.innerHeight * 0.8);
          else if (e.key === " ") dy = (e.shiftKey ? -1 : 1) * Math.round(window.innerHeight * 0.78);
          if (dy !== 0) this._applyDelta(e, dy, 0);
        });
      }
    };

    function scheduleSpatialLayout(force = false) {
      if (force) state._lastSpatialSig = "";
      if (state.layoutRafId) return;
      state.layoutRafId = requestAnimationFrame(() => {
        state.layoutRafId = 0;
        layoutSpatialWorkbench(force);
      });
    }

    function layoutSpatialWorkbench(force = false) {
      const stage = $("#spatialStage");
      const pagesCol = $("#spatialPagesCol");
      const schemesCol = $("#spatialSchemesCol");
      const svg = $("#spatialConnectorSvg");
      const viewport = $("#spatialViewport");
      if (!stage || !pagesCol || !schemesCol) return;

      if (window.innerWidth <= 1060 || schemesCol.classList.contains("is-stacked-mode")) {
        stage.style.minHeight = "";
        schemesCol.style.minHeight = "";
        if (svg) svg.innerHTML = "";
        state._lastSpatialSig = "";
        return;
      }

      const cards = Array.from(schemesCol.querySelectorAll(".scheme-anchor-card"));
      const pageEls = Array.from(pagesCol.querySelectorAll(".script-page-card"));
      if (!cards.length || !pageEls.length) {
        if (svg) svg.innerHTML = "";
        return;
      }

      const pagesColW = pagesCol.offsetWidth;
      const pagesColH = pagesCol.offsetHeight;
      const stageW = stage.offsetWidth || 1200;
      const schemeLeftPx = schemesCol.offsetLeft;
      const sig = `${stageW}|${pagesColW}|${schemeLeftPx}|${pagesColH}|${cards.map((c) => `${c.dataset.qKey}:${c.offsetHeight}:${c.classList.contains("is-focused") ? 1 : 0}:${c.classList.contains("is-expanded") ? 1 : 0}`).join(",")}`;
      if (!force && sig === state._lastSpatialSig && svg && svg.childElementCount > 0) {
        return;
      }
      state._lastSpatialSig = sig;

      const pageMetrics = new Map();
      pageEls.forEach((pe) => {
        pageMetrics.set(Number(pe.dataset.pageNum || 1), {
          top: pe.offsetTop + (pe.clientTop || 0),
          height: Math.max(120, pe.clientHeight || pe.offsetHeight),
          right: pe.offsetLeft + pe.offsetWidth
        });
      });
      const fallbackPage = pageMetrics.values().next().value || null;

      const items = cards.map((card, domIdx) => {
        const pNum = Number(card.dataset.anchorPage || 1);
        const aY = Math.max(0, Math.min(0.97, Number(card.dataset.anchorY || 0)));
        const pm = pageMetrics.get(pNum) || fallbackPage;
        const height = card.offsetHeight || 42;
        let idealTop = 0;
        let anchorPxY = 18;
        let pageRightPx = pagesColW;
        if (pm) {
          anchorPxY = pm.top + aY * pm.height;
          idealTop = Math.max(0, anchorPxY - 8);
          pageRightPx = pm.right;
        }
        return { card, domIdx, pNum, aY, idealTop, anchorPxY, pageRightPx, height };
      });

      items.sort((a, b) => (a.idealTop - b.idealTop) || (a.domIdx - b.domIdx));

      let prevBottom = -8;
      const placed = [];
      for (const it of items) {
        const topPx = Math.round(Math.max(it.idealTop, prevBottom + 8));
        it.card.style.transform = `translate3d(0, ${topPx}px, 0)`;
        prevBottom = topPx + it.height;
        placed.push({ ...it, topPx });
      }

      const totalH = Math.max(pagesColH, prevBottom + 28);
      const nextMinH = `${totalH}px`;
      if (schemesCol.style.minHeight !== nextMinH) schemesCol.style.minHeight = nextMinH;
      if (stage.style.minHeight !== nextMinH) stage.style.minHeight = nextMinH;

      if (svg) {
        svg.setAttribute("viewBox", `0 0 ${stageW} ${totalH}`);
        const shouldTraceEnter = svg.childElementCount === 0;
        const strokeMap = {
          green: "var(--conn-green, rgb(120 120 128 / 0.30))",
          yellow: "var(--conn-yellow, rgb(120 120 128 / 0.24))",
          red: "var(--conn-red, rgb(120 120 128 / 0.18))"
        };
        const paths = placed.map((it, itIdx) => {
          const qKey = it.card.dataset.qKey || "";
          const stColor = it.card.dataset.stColor || "green";
          const isFocused = it.card.classList.contains("is-focused");
          const x1 = Math.max(0, it.pageRightPx - 2);
          const y1 = Math.round(it.anchorPxY + 10);
          const x2 = Math.max(x1 + 8, schemeLeftPx + 1);
          const y2 = Math.round(it.topPx + Math.min(20, it.height * 0.5));
          const midX = Math.round((x1 + x2) * 0.5);
          const stroke = isFocused ? "var(--apple-blue)" : (strokeMap[stColor] || "rgb(142 142 147 / 0.42)");
          const sw = isFocused ? "2.0" : "1.25";
          const dash = "";
          const pCls = `spatial-conn-path${isFocused ? " is-focused" : ""}${shouldTraceEnter && !isFocused ? " is-entering" : ""}`;
          return `<path class="${pCls}" pathLength="100" data-conn-q="${escapeHtml(qKey)}" d="M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}" fill="none" stroke="${stroke}" stroke-width="${sw}"${dash}/>` +
                 `<circle class="spatial-conn-dot" data-conn-q="${escapeHtml(qKey)}" cx="${x1}" cy="${y1}" r="${isFocused ? 3.5 : 2.5}" fill="${stroke}"/>`;
        }).join("");
        svg.innerHTML = paths;
      }

      if (state.pendingInitialWorkbenchAlign && !state.userScrolledWorkbench && viewport && placed.length > 0) {
        const firstItem = placed[0];
        if (pageEls.length > 1 && (firstItem.pNum > 1 || firstItem.topPx > viewport.clientHeight * 0.55)) {
          viewport.scrollTop = Math.max(0, firstItem.topPx - 22);
        }
        const targetPageEl = pageEls.find((pe) => Number(pe.dataset.pageNum || 1) === firstItem.pNum);
        const targetImg = targetPageEl ? targetPageEl.querySelector("img") : null;
        if (!targetImg || targetImg.complete) {
          state.pendingInitialWorkbenchAlign = false;
        }
      }
    }

    function focusQuestionInWorkbench(qNum, { scroll = true, pointId = null } = {}) {
      const stage = $("#spatialStage");
      const viewport = $("#spatialViewport");
      if (!stage) return;
      const targetKey = String(qNum || "");

      stage.querySelectorAll(".q-region-overlay, .scheme-anchor-card, .text-paper-q-block").forEach((el) => {
        el.classList.toggle("is-focused", el.dataset.qKey === targetKey);
      });
      let matchedSpot = null;
      stage.querySelectorAll(".credit-box-overlay").forEach((el) => {
        const matchPt = pointId
          ? (el.dataset.qKey === targetKey && el.dataset.ptId === String(pointId))
          : false;
        el.classList.toggle("pulse-spot", matchPt);
        if (matchPt && !matchedSpot) matchedSpot = el;
      });
      $$("#resultPanel [data-q-jump]").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.qJump === targetKey);
      });
      scheduleSpatialLayout();

      if (scroll && viewport && targetKey && targetKey !== "ALL") {
        const dockCtx = ScrollDockController._resolveTargetDock();
        if (dockCtx && dockCtx.activeView.id === "view-mark") {
          window.scrollTo({ top: dockCtx.dockSnapY, behavior: "smooth" });
        }
        let targetEl = matchedSpot;
        if (!targetEl) {
          targetEl = Array.from(stage.querySelectorAll(".scheme-anchor-card")).find((el) => el.dataset.qKey === targetKey)
            || Array.from(stage.querySelectorAll(".q-region-overlay")).find((el) => el.dataset.qKey === targetKey)
            || Array.from(stage.querySelectorAll(".text-paper-q-block")).find((el) => el.dataset.qKey === targetKey)
            || null;
        }
        if (targetEl) {
          const vpRect = viewport.getBoundingClientRect();
          const elRect = targetEl.getBoundingClientRect();
          const nextScroll = viewport.scrollTop + (elRect.top - vpRect.top) - 68;
          viewport.scrollTo({ top: Math.max(0, nextScroll), behavior: "smooth" });
        }
      }
    }
