// GradeForge v6.2.1 — Client-Side Algorithmic History Search Engine (BM25F + Fuzzy + Synonyms)

const GF_HISTORY_FIELD_WEIGHTS = {
  paperCode: 4.2,
  studentName: 3.8,
  paperTitle: 2.8,
  examBoard: 2.4,
  subject: 2.2,
  examSession: 2.0,
  sourceFileNames: 1.8,
  uploadedDate: 1.6,
  overallFeedback: 0.9
};

const GF_HISTORY_SYNONYM_GROUPS = [
  ["edexcel", "pearson", "ial", "爱德思"],
  ["caie", "cambridge", "cie", "剑桥"],
  ["ap", "college board", "collegeboard"],
  ["ib", "baccalaureate"],
  ["wma11", "p1", "pure 1"],
  ["wma12", "p2", "pure 2"],
  ["wma13", "p3", "pure 3"],
  ["wma14", "p4", "pure 4"],
  ["wme01", "m1", "mechanics 1"],
  ["wme02", "m2", "mechanics 2", "mechanics"],
  ["wfm01", "f1", "fp1", "further pure 1"],
  ["wfm02", "f2", "fp2", "further pure 2"],
  ["wst01", "s1", "statistics 1", "statistics", "stats"],
  ["wst02", "s2", "statistics 2"],
  ["wdm01", "wdm11", "d1", "decision 1", "decision"],
  ["9701", "chem", "chemistry", "化学"],
  ["9618", "cs", "computer science", "computing", "计算机"],
  ["9709", "math", "maths", "mathematics", "数学"],
  ["9231", "further maths", "further mathematics", "进阶数学"],
  ["9702", "phys", "physics", "物理"],
  ["9700", "bio", "biology", "生物"],
  ["9708", "econ", "economics", "经济"]
];

const GF_HISTORY_SYNONYM_MAP = (() => {
  const m = new Map();
  for (const grp of GF_HISTORY_SYNONYM_GROUPS) {
    for (const term of grp) {
      if (!m.has(term)) m.set(term, new Set());
      const bucket = m.get(term);
      for (const peer of grp) bucket.add(peer);
    }
  }
  return m;
})();

const GF_MONTH_NUM = {
  jan: "01", january: "01", "1月": "01",
  feb: "02", february: "02", "2月": "02",
  mar: "03", march: "03", "3月": "03",
  apr: "04", april: "04", "4月": "04",
  may: "05", "5月": "05",
  jun: "06", june: "06", "6月": "06",
  jul: "07", july: "07", "7月": "07",
  aug: "08", august: "08", "8月": "08",
  sep: "09", sept: "09", september: "09", "9月": "09",
  oct: "10", october: "10", "10月": "10",
  nov: "11", november: "11", "11月": "11",
  dec: "12", december: "12", "12月": "12"
};

function gfNormCode(str) {
  return String(str || "").toLowerCase().replace(/[^a-z0-9]/g, "");
}

function gfTokenizeHistory(str) {
  const matches = String(str || "").toLowerCase().match(/[a-z0-9\u4e00-\u9fff]+/g);
  return matches || [];
}

function gfExpandSynonyms(term) {
  const low = String(term || "").toLowerCase().trim();
  const out = new Set([low]);
  const hit = GF_HISTORY_SYNONYM_MAP.get(low);
  if (hit) hit.forEach((v) => out.add(v));
  return out;
}

function gfDamerauLevenshtein(a, b, maxDist = 2) {
  if (a === b) return 0;
  const la = a.length;
  const lb = b.length;
  if (Math.abs(la - lb) > maxDist) return maxDist + 1;
  if (la === 0) return lb;
  if (lb === 0) return la;
  let prevPrev = [];
  let prev = Array.from({ length: lb + 1 }, (_, i) => i);
  for (let i = 1; i <= la; i++) {
    const curr = [i];
    let rowMin = i;
    const ai = a[i - 1];
    for (let j = 1; j <= lb; j++) {
      const cost = ai === b[j - 1] ? 0 : 1;
      let best = Math.min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost);
      if (i > 1 && j > 1 && ai === b[j - 2] && a[i - 2] === b[j - 1]) {
        best = Math.min(best, prevPrev[j - 2] + 1);
      }
      curr.push(best);
      if (best < rowMin) rowMin = best;
    }
    if (rowMin > maxDist) return maxDist + 1;
    prevPrev = prev;
    prev = curr;
  }
  return prev[lb];
}

function gfTrigramJaccard(a, b) {
  const ca = gfNormCode(a);
  const cb = gfNormCode(b);
  if (!ca || !cb) return 0;
  const ta = new Set();
  const tb = new Set();
  if (ca.length < 3) ta.add(ca);
  else for (let i = 0; i <= ca.length - 3; i++) ta.add(ca.slice(i, i + 3));
  if (cb.length < 3) tb.add(cb);
  else for (let i = 0; i <= cb.length - 3; i++) tb.add(cb.slice(i, i + 3));
  let inter = 0;
  ta.forEach((g) => { if (tb.has(g)) inter++; });
  if (!inter) return 0;
  return inter / (ta.size + tb.size - inter);
}

function gfIsSubsequence(needle, haystack) {
  if (!needle || needle.length < 2 || needle.length > haystack.length) return false;
  let j = 0;
  for (let i = 0; i < haystack.length && j < needle.length; i++) {
    if (haystack[i] === needle[j]) j++;
  }
  return j === needle.length;
}

function gfGradeBandForPct(pct) {
  if (pct >= 90) return "A*";
  if (pct >= 80) return "A";
  if (pct >= 70) return "B";
  if (pct >= 60) return "C";
  if (pct >= 50) return "D";
  if (pct >= 40) return "E";
  return "U";
}

function gfRowMetaFields(row) {
  const audit = row && typeof row.audit === "object" ? row.audit : {};
  const uploadedIso = String(row.uploadedAt || audit.uploadedAt || row.createdAt || "").trim();
  const uploadedDate = String(row.uploadedDate || audit.uploadedDate || uploadedIso.slice(0, 10) || "").slice(0, 10);
  const files = row.sourceFileNames || audit.sourceFileNames || [];
  return {
    paperCode: String(row.paperCode || audit.paperCode || "").trim(),
    studentName: String(row.studentName || "").trim(),
    paperTitle: String(row.paperTitle || "").trim(),
    examBoard: String(row.examBoard || audit.examBoard || "").trim(),
    subject: String(row.subject || "General").trim(),
    examSession: String(row.examSession || audit.examSession || "").trim(),
    sourceFileNames: Array.isArray(files) ? files.join(" ") : String(files || ""),
    uploadedDate,
    overallFeedback: `${row.overallFeedback || ""} ${row.studentSummary || ""}`.trim()
  };
}

function parseHistorySearchQuery(rawQuery, nowDate = new Date()) {
  const raw = String(rawQuery || "").trim();
  const phrases = [];
  let rem = raw.replace(/"([^"]+)"/g, (_m, ph) => {
    const clean = String(ph || "").trim().toLowerCase();
    if (clean) phrases.push(clean);
    return " ";
  });

  const pad2 = (n) => String(n).padStart(2, "0");
  const isoDay = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  const datePrefixes = [];
  let dateRange = null;

  if (/\bthis\s+week\b/i.test(rem)) {
    const dayOffset = (nowDate.getDay() + 6) % 7;
    const start = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate() - dayOffset);
    dateRange = [isoDay(start), isoDay(nowDate)];
    rem = rem.replace(/\bthis\s+week\b/gi, " ");
  } else if (/\blast\s+week\b/i.test(rem)) {
    const dayOffset = (nowDate.getDay() + 6) % 7 + 7;
    const start = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate() - dayOffset);
    const end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 6);
    dateRange = [isoDay(start), isoDay(end)];
    rem = rem.replace(/\blast\s+week\b/gi, " ");
  } else if (/\bthis\s+month\b/i.test(rem)) {
    datePrefixes.push(isoDay(nowDate).slice(0, 7));
    rem = rem.replace(/\bthis\s+month\b/gi, " ");
  }

  const boards = [];
  const codes = [];
  const subjects = [];
  const grades = [];
  const scoreFilters = [];
  const terms = [];
  let needsReviewOnly = false;

  for (const tok of rem.split(/\s+/)) {
    const low = tok.toLowerCase().trim();
    if (!low) continue;
    if (low === "needs-review" || low === "needsreview" || low === "flagged" || low === "is:review" || low === "is:flagged") {
      needsReviewOnly = true;
      continue;
    }
    if (low === "today") {
      datePrefixes.push(isoDay(nowDate));
      continue;
    }
    if (low === "yesterday") {
      const y = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate() - 1);
      datePrefixes.push(isoDay(y));
      continue;
    }
    const mScore = low.match(/^(?:score|pct|percent)?(>=|<=|>|<)(\d+(?:\.\d+)?)%?$/i);
    if (mScore) {
      scoreFilters.push([mScore[1], Number(mScore[2])]);
      continue;
    }
    const mKv = tok.match(/^(board|exam|code|paper|subject|subj|grade|date|is):(.+)$/i);
    if (mKv) {
      const k = mKv[1].toLowerCase();
      const v = mKv[2].trim().toLowerCase();
      if (k === "board" || k === "exam") boards.push(v);
      else if (k === "code" || k === "paper") codes.push(v);
      else if (k === "subject" || k === "subj") subjects.push(v);
      else if (k === "grade") grades.push(v.toUpperCase());
      else if (k === "date") datePrefixes.push(v);
      else if (k === "is" && (v === "review" || v === "flagged" || v === "needs-review")) needsReviewOnly = true;
      continue;
    }
    if (/^\d{4}-\d{2}(-\d{2})?$/.test(low)) {
      datePrefixes.push(low);
      continue;
    }
    if (GF_MONTH_NUM[low]) {
      terms.push(low);
      continue;
    }
    terms.push(low);
  }
  return { phrases, terms, boards, codes, subjects, grades, scoreFilters, datePrefixes, dateRange, needsReviewOnly };
}

function searchHistoryRows(rows, options = {}) {
  const input = Array.isArray(rows) ? rows : [];
  if (!input.length) return [];
  const nowDate = options.now instanceof Date ? options.now : new Date();
  const parsed = parseHistorySearchQuery(options.query || "", nowDate);
  const subjFilter = String(options.subject || "ALL").trim().toLowerCase();
  const boardFilter = String(options.examBoard || "ALL").trim().toLowerCase();
  const sortBy = String(options.sortBy || "relevance").trim().toLowerCase();
  const reviewOnly = Boolean(options.needsReviewOnly || parsed.needsReviewOnly);

  const docs = [];
  const fieldLenSums = {};
  Object.keys(GF_HISTORY_FIELD_WEIGHTS).forEach((k) => { fieldLenSums[k] = 0; });
  const dfCounts = new Map();

  for (let index = 0; index < input.length; index++) {
    const row = input[index];
    if (!row || typeof row !== "object") continue;
    const fields = gfRowMetaFields(row);
    const awarded = Number(row.awardedMarks ?? row.totalAwarded ?? 0);
    const maxM = Math.max(0.5, Number(row.maxMarks || 100));
    const pct = (awarded / maxM) * 100;
    const grade = String(row.gradeBand || gfGradeBandForPct(pct)).toUpperCase();
    const isRev = Boolean(row.needsReview || row.definitelyNeedsHumanRevision);
    const audit = row.audit && typeof row.audit === "object" ? row.audit : {};
    const rawTs = Date.parse(row.uploadedAt || audit.uploadedAt || row.createdAt || "") || 0;

    if (subjFilter && subjFilter !== "all" && fields.subject.toLowerCase() !== subjFilter) continue;
    if (boardFilter && boardFilter !== "all") {
      const bLow = fields.examBoard.toLowerCase();
      const syns = Array.from(gfExpandSynonyms(boardFilter));
      if (!syns.some((s) => bLow.includes(s))) continue;
    }
    if (reviewOnly && !isRev) continue;
    if (parsed.boards.length && !parsed.boards.every((bf) => Array.from(gfExpandSynonyms(bf)).some((s) => fields.examBoard.toLowerCase().includes(s)))) continue;
    if (parsed.codes.length) {
      const codeHay = gfNormCode(`${fields.paperCode} ${fields.paperTitle} ${fields.sourceFileNames}`);
      if (!parsed.codes.every((cf) => codeHay.includes(gfNormCode(cf)))) continue;
    }
    if (parsed.subjects.length) {
      const sHay = `${fields.subject} ${fields.paperTitle}`.toLowerCase();
      if (!parsed.subjects.every((sf) => Array.from(gfExpandSynonyms(sf)).some((s) => sHay.includes(s)))) continue;
    }
    if (parsed.grades.length && !parsed.grades.includes(grade)) continue;
    if (parsed.scoreFilters.length && !parsed.scoreFilters.every(([op, val]) => (
      op === ">=" ? pct + 1e-6 >= val : (op === "<=" ? pct - 1e-6 <= val : (op === ">" ? pct > val : pct < val))
    ))) continue;
    if (parsed.datePrefixes.length) {
      const dHay = `${fields.uploadedDate} ${fields.examSession} ${row.createdAt || ""}`.toLowerCase();
      if (!parsed.datePrefixes.every((dp) => dHay.includes(dp))) continue;
    }
    if (parsed.dateRange && !(fields.uploadedDate && fields.uploadedDate >= parsed.dateRange[0] && fields.uploadedDate <= parsed.dateRange[1])) continue;

    const tokFields = {};
    const vocab = new Set();
    Object.keys(GF_HISTORY_FIELD_WEIGHTS).forEach((k) => {
      const toks = gfTokenizeHistory(fields[k]);
      tokFields[k] = toks;
      fieldLenSums[k] += toks.length;
      toks.forEach((t) => vocab.add(t));
    });
    vocab.forEach((t) => dfCounts.set(t, (dfCounts.get(t) || 0) + 1));
    docs.push({ row, index, fields, tokFields, pct, rawTs, grade });
  }

  const nDocs = docs.length;
  if (!nDocs) return [];
  const hasRankingQuery = parsed.terms.length > 0 || parsed.phrases.length > 0;
  const avgFlens = {};
  Object.keys(GF_HISTORY_FIELD_WEIGHTS).forEach((k) => { avgFlens[k] = Math.max(1, fieldLenSums[k] / nDocs); });
  const k1 = 1.2;
  const b = 0.55;
  const scored = [];

  for (const d of docs) {
    if (!hasRankingQuery) {
      scored.push({ row: d.row, index: d.index, score: 0, ts: d.rawTs, pct: d.pct, matchedFields: [], matchTerms: [] });
      continue;
    }
    let totalScore = 0;
    const matchedFields = [];
    const matchTerms = new Set();
    let termsHit = 0;
    const joinedAll = Object.values(d.fields).join(" ").toLowerCase();
    const normCodeHay = gfNormCode(d.fields.paperCode);
    const normTitleHay = gfNormCode(`${d.fields.paperTitle} ${d.fields.sourceFileNames}`);

    let phraseOk = true;
    for (const ph of parsed.phrases) {
      if (joinedAll.includes(ph)) {
        totalScore += 8.0;
        matchTerms.add(ph);
      } else {
        phraseOk = false;
      }
    }
    if (!phraseOk) continue;

    for (const qTerm of parsed.terms) {
      const qNorm = gfNormCode(qTerm);
      const syns = Array.from(gfExpandSynonyms(qTerm));
      const maxDist = qTerm.length < 4 ? 0 : (qTerm.length <= 6 ? 1 : 2);
      let bestTermScore = 0;

      if (qNorm.length >= 4 && (normCodeHay.includes(qNorm) || normTitleHay.includes(qNorm))) {
        const boost = normCodeHay.includes(qNorm) ? 9.0 : 5.0;
        bestTermScore = Math.max(bestTermScore, boost);
        matchTerms.add(qTerm);
        const tfName = normCodeHay.includes(qNorm) ? "paperCode" : "paperTitle";
        if (!matchedFields.includes(tfName)) matchedFields.push(tfName);
      }

      for (const [fname, weight] of Object.entries(GF_HISTORY_FIELD_WEIGHTS)) {
        const ftoks = d.tokFields[fname];
        if (!ftoks.length) continue;
        const fvalLow = d.fields[fname].toLowerCase();
        let tfExact = 0;
        let matchedHere = "";

        for (const syn of syns) {
          if (syn.includes(" ")) {
            if (fvalLow.includes(syn)) {
              tfExact += syn === qTerm ? 1.5 : 0.9;
              matchedHere = syn;
            }
          } else {
            let cnt = 0;
            for (const tok of ftoks) if (tok === syn) cnt++;
            if (cnt > 0) {
              tfExact += cnt * (syn === qTerm ? 1.0 : 0.85);
              matchedHere = syn;
            } else if (syn.length >= 2 && ftoks.some((tok) => tok.startsWith(syn))) {
              tfExact += syn === qTerm ? 0.75 : 0.6;
              matchedHere = syn;
            }
          }
        }

        if (tfExact === 0 && maxDist > 0) {
          let bestFuzzy = 0;
          for (const tok of ftoks) {
            if (tok.length < 3) continue;
            const dist = gfDamerauLevenshtein(qTerm, tok, maxDist);
            if (dist <= maxDist) {
              const sim = 1 - dist / Math.max(qTerm.length, tok.length);
              if (sim > bestFuzzy) { bestFuzzy = sim; matchedHere = tok; }
            } else if (qNorm.length >= 4) {
              const jacc = gfTrigramJaccard(qNorm, tok);
              if (jacc >= 0.45 && jacc * 0.75 > bestFuzzy) { bestFuzzy = jacc * 0.75; matchedHere = tok; }
            }
          }
          if (bestFuzzy > 0) tfExact = bestFuzzy * 0.72;
        } else if (tfExact === 0 && qNorm.length >= 3 && (fname === "paperCode" || fname === "studentName" || fname === "paperTitle")) {
          if (gfIsSubsequence(qNorm, gfNormCode(fvalLow))) {
            tfExact = 0.35;
            matchedHere = qTerm;
          }
        }

        if (tfExact > 0) {
          const df = dfCounts.get(qTerm) || 1;
          const idf = Math.log(1 + (nDocs - df + 0.5) / (df + 0.5));
          const bm25 = idf * (tfExact * (k1 + 1)) / (tfExact + k1 * (1 - b + b * (ftoks.length / avgFlens[fname])));
          bestTermScore = Math.max(bestTermScore, weight * bm25);
          if (!matchedFields.includes(fname)) matchedFields.push(fname);
          if (matchedHere) matchTerms.add(matchedHere);
        }
      }

      if (bestTermScore > 0) {
        totalScore += bestTermScore;
        termsHit += 1;
      }
    }

    if (termsHit === 0) continue;
    const reqHits = parsed.terms.length <= 2 ? parsed.terms.length : Math.max(2, parsed.terms.length - 1);
    if (termsHit < reqHits) continue;
    if (d.rawTs > 0) {
      const ageDays = Math.max(0, (nowDate.getTime() - d.rawTs) / 86400000);
      totalScore += 0.45 / (1 + Math.log1p(ageDays));
    }
    scored.push({
      row: d.row,
      index: d.index,
      score: totalScore,
      ts: d.rawTs,
      pct: d.pct,
      matchedFields: matchedFields.slice(0, 4),
      matchTerms: Array.from(matchTerms).sort((a, b) => b.length - a.length).slice(0, 8)
    });
  }

  if (sortBy === "newest") {
    scored.sort((a, b) => (b.ts - a.ts) || (b.score - a.score));
  } else if (sortBy === "oldest") {
    scored.sort((a, b) => (a.ts - b.ts) || (b.score - a.score));
  } else if (sortBy === "score_desc") {
    scored.sort((a, b) => (b.pct - a.pct) || (b.ts - a.ts));
  } else if (sortBy === "score_asc") {
    scored.sort((a, b) => (a.pct - b.pct) || (b.ts - a.ts));
  } else if (sortBy === "name_asc") {
    scored.sort((a, b) => String(a.row.studentName || "").localeCompare(String(b.row.studentName || "")) || (b.ts - a.ts));
  } else if (hasRankingQuery) {
    scored.sort((a, b) => (b.score - a.score) || (b.ts - a.ts));
  } else {
    scored.sort((a, b) => (b.ts - a.ts) || (a.index - b.index));
  }
  return scored;
}

function highlightHistoryText(rawText, terms) {
  const source = String(rawText || "");
  if (!source) return "";
  const esc = typeof escapeHtml === "function"
    ? escapeHtml
    : (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const cleanTerms = (Array.isArray(terms) ? terms : [])
    .map((x) => String(x || "").trim())
    .filter((x) => x.length >= 2)
    .sort((a, b) => b.length - a.length)
    .slice(0, 8);
  if (!cleanTerms.length) return esc(source);
  const pattern = cleanTerms.map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const re = new RegExp(pattern, "gi");
  let out = "";
  let lastIdx = 0;
  let match;
  while ((match = re.exec(source)) !== null) {
    if (!match[0]) { re.lastIndex += 1; continue; }
    out += esc(source.slice(lastIdx, match.index));
    out += `<mark class="history-hit">${esc(match[0])}</mark>`;
    lastIdx = match.index + match[0].length;
  }
  out += esc(source.slice(lastIdx));
  return out;
}

function extractHistoryFacetOptions(rows) {
  const boards = new Set();
  const subjects = new Set();
  const codes = new Map();
  let reviewCount = 0;
  for (const row of (Array.isArray(rows) ? rows : [])) {
    if (!row || typeof row !== "object") continue;
    const f = gfRowMetaFields(row);
    if (f.examBoard) boards.add(f.examBoard);
    if (f.subject) subjects.add(f.subject);
    if (f.paperCode) codes.set(f.paperCode, (codes.get(f.paperCode) || 0) + 1);
    if (row.needsReview || row.definitelyNeedsHumanRevision) reviewCount++;
  }
  const topCodes = Array.from(codes.entries()).sort((a, b) => b[1] - a[1]).slice(0, 5).map(([c]) => c);
  return {
    boards: Array.from(boards).sort((a, b) => a.localeCompare(b)),
    subjects: Array.from(subjects).sort((a, b) => a.localeCompare(b)),
    topCodes,
    reviewCount
  };
}

function bindHistoryFilterControls() {
  if (typeof document === "undefined") return;
  const boardSel = document.getElementById("historyBoardFilter");
  if (boardSel && boardSel.dataset.gfBound !== "1") {
    boardSel.dataset.gfBound = "1";
    boardSel.addEventListener("change", (e) => {
      if (typeof state !== "undefined") state.historyBoard = e.target.value || "ALL";
      if (typeof renderHistory === "function") renderHistory();
    });
  }
  const sortSel = document.getElementById("historySortSelect");
  if (sortSel && sortSel.dataset.gfBound !== "1") {
    sortSel.dataset.gfBound = "1";
    sortSel.addEventListener("change", (e) => {
      if (typeof state !== "undefined") state.historySort = e.target.value || "relevance";
      if (typeof renderHistory === "function") renderHistory();
    });
  }
  const searchInp = document.getElementById("historySearchInput");
  if (searchInp && searchInp.dataset.gfSearchBound !== "1") {
    searchInp.dataset.gfSearchBound = "1";
    searchInp.addEventListener("search", (e) => {
      if (typeof state !== "undefined") state.historyQuery = e.target.value || "";
      if (typeof renderHistory === "function") renderHistory();
    });
  }
}

if (typeof window !== "undefined") {
  window.GradeForgeHistorySearch = {
    searchHistoryRows,
    parseHistorySearchQuery,
    highlightHistoryText,
    extractHistoryFacetOptions
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindHistoryFilterControls);
  } else {
    bindHistoryFilterControls();
  }
}
