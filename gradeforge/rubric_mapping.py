# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Optional
from .schemas import RubricItem
from .rubric_patterns import (
    BOILERPLATE_LINE_PATTERNS,
    QUESTION_COMMAND_RE,
    _MAIN_ARTICLE_FALSE_SUB_RE,
    _MAIN_ONLY_HEADING_RE,
    _OCR_ALPHA_A_CONFUSION_RE,
    _OCR_ROMAN_CONFUSION_RE,
    _PURE_DOTS_AND_MARK_RE,
    _REL_ALPHA_SUB_RE,
    _REL_ROMAN_SUB_RE,
    _is_boilerplate_line,
    _is_extraction_heading,
    _is_likely_printed_question_line,
    is_printed_stem_mark_terminator,
    question_heading_regex,
    strip_exam_cover_page_blocks,
    strip_trailing_mark_bracket,
    tokenize,
)


def split_question_hierarchy(q_num: str) -> tuple[str, str, str]:
    """Decompose '1(a)(ii)' or '2b' into (main='1', alpha='a', roman='ii') lowercased."""
    tokens = [t.lower() for t in re.findall(r"[0-9]+|[a-z]+", str(q_num or "").lower())]
    if not tokens:
        return "", "", ""
    main = tokens[0] if tokens[0].isdigit() else ""
    alpha = ""
    roman = ""
    rest = tokens[1:] if main else tokens
    if rest:
        if rest[0] in {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii"} and len(rest) == 1:
            alpha = rest[0]
        else:
            alpha = rest[0]
            if len(rest) >= 2:
                roman = rest[1]
    return main, alpha, roman


def _normalize_ocr_roman_token(raw_tok: str, current_main: str, current_alpha: str, norm_to_canonical: dict[str, str], seen_norms: set[str]) -> str:
    """Resolve OCR confusions like '(1)' -> 'i', '(II)'/'(11)' -> 'ii', and '(Ii)' after 'ii' -> 'iii'."""
    t = raw_tok.strip()
    prefix = f"{current_main}{current_alpha}"
    if len(t) == 1:
        return "i"
    if len(t) == 2:
        # If '(ii)' was already seen and '(iii)' exists in rubric, '(Ii)'/'(li)' is a 3-stroke '(iii)' OCR merge!
        if f"{prefix}ii" in seen_norms and f"{prefix}iii" in norm_to_canonical and f"{prefix}iii" not in seen_norms:
            if any(c in t for c in "Il1") and t.lower() != "ii":
                return "iii"
            if f"{prefix}ii" in seen_norms and t in {"Ii", "iI", "1i", "i1", "li", "il"}:
                return "iii"
        return "ii"
    return "iii"


def _disambiguate_main_question_via_rubric(
    sub_suffix: str,
    window_text: str,
    *,
    main_groups: set[str],
    norm_to_canonical: dict[str, str],
    rubric_token_map: Optional[dict[str, set[str]]],
    current_main: str,
    seen_norms: set[str],
    main_is_explicit: bool = False,
    completed_mains: Optional[set[str]] = None,
) -> str:
    """
    Choose the best main question number M for a relative sub-heading (e.g. '(a)', '(c)', '(d)', '(iii)')
    by combining active cur_main continuity with rubric keyword overlap when pages are cropped or out of order.
    """
    cur_completed = bool(completed_mains and current_main in completed_mains)
    # When current_main was set by an explicit page/banner main-question header ('Question M' / 'Question M continued'),
    # a relative single-letter sub-heading MUST NEVER jump backwards/forwards to a different main question
    # (e.g., cursive 'b)' misread as 'D)' on 'Question 8 continued' must stay in Q8, never hijack Q6(d)).
    if main_is_explicit and current_main and not cur_completed:
        return current_main

    candidates = [
        m
        for m in sorted(main_groups, key=lambda x: int(x) if x.isdigit() else 999)
        if f"{m}{sub_suffix}" in norm_to_canonical or f"{m}{sub_suffix}i" in norm_to_canonical
    ]
    if not candidates:
        return current_main
    if len(candidates) == 1 and (not current_main or candidates[0] == current_main or f"{current_main}{sub_suffix}" not in norm_to_canonical):
        return candidates[0]

    cur_target = f"{current_main}{sub_suffix}" if f"{current_main}{sub_suffix}" in norm_to_canonical else f"{current_main}{sub_suffix}i"
    # Never let shared math/prose keywords hijack an explicitly scoped question (e.g. '1.' -> '(b)' jumping to '6(b)',
    # or '(a)... (b)...' jumping across questions) when current_main still expects this unseen sub-part!
    if (
        current_main in candidates
        and not cur_completed
        and cur_target in norm_to_canonical
        and cur_target not in seen_norms
        and (main_is_explicit or not sub_suffix.startswith("a"))
    ):
        return current_main

    if not rubric_token_map or not window_text.strip():
        if current_main in candidates and not cur_completed and f"{current_main}{sub_suffix}" not in seen_norms:
            return current_main
        for c in candidates:
            if f"{c}{sub_suffix}" not in seen_norms and f"{c}{sub_suffix}i" not in seen_norms:
                return c
        return current_main or candidates[0]

    win_tokens = set(tokenize(window_text))
    # Only match distinctive multi-digit / decimal numbers (>=2 digits, excluding common mark counts 1..9)
    win_nums = {
        n for n in re.findall(r"\b\d+(?:\.\d+)?\b", window_text)
        if len(n.replace(".", "")) >= 2 and n not in {"10", "12", "2023", "2024", "2025", "2026"}
    }
    best_m = current_main if current_main in candidates else candidates[0]
    best_score = -999.0
    next_seq_main = str(int(current_main) + 1) if current_main.isdigit() else ""

    for m in candidates:
        target_k = f"{m}{sub_suffix}" if f"{m}{sub_suffix}" in norm_to_canonical else f"{m}{sub_suffix}i"
        r_toks = rubric_token_map.get(target_k, set())
        group_toks = set()
        for nk, tset in rubric_token_map.items():
            if nk.startswith(m) and (len(nk) == len(m) or not nk[len(m)].isdigit()):
                group_toks |= tset
        direct_hits = len(win_tokens & r_toks)
        group_hits = len(win_tokens & group_toks)
        num_hits = len(win_nums & group_toks)
        score = direct_hits * 2.4 + min(4, group_hits) * 0.45 + num_hits * 1.8
        if m == current_main:
            if cur_completed:
                score -= 5.0
            elif target_k not in seen_norms:
                score += 3.2
            else:
                score -= 3.5
        elif target_k in seen_norms:
            score -= 3.5
        elif m == next_seq_main and sub_suffix.startswith("a") and (cur_completed or f"{current_main}a" in seen_norms):
            # Natural exam progression: when QN finished and margin 'N+1' was cropped before '(a)', strongly prefer N+1!
            score += 6.0 if cur_completed else 3.0
        if score > best_score:
            best_score = score
            best_m = m

    # Switch away from valid unseen current_main only when another main question has strong lexical evidence
    if (
        current_main in candidates
        and not cur_completed
        and cur_target not in seen_norms
        and best_m != current_main
        and best_score < 5.0
    ):
        return current_main
    return best_m


_AUTHORITATIVE_BANNER_Q_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"第\s*([1-9][0-9]?)\s*(?:[题盟问]|[Il1rBn]?t?[eéè]m)", re.IGNORECASE),
    re.compile(r"(?:^|\b|[\s#*·]|(?<=[\u4e00-\u9fff0-9]))(?:[Il1rBn]?t?[eéè]m|nem)\s*([1-9][0-9]?)\b.*(?:edexcel|cambridge|caie|ial|wma|wfm|wme|wdm|may|june|jan|oct|nov|[·.]\s*Q\s*\d)", re.IGNORECASE),
    re.compile(r"^\s*([1-9][0-9]?)\s+(?:edexcel|cambridge|caie|ial|aqa|ocr|wma|wfm|wme|wdm|wst|970\d)", re.IGNORECASE),
    re.compile(r"^\s*(?:MP\s*([1-9][0-9]?)\b.*(?:\b[Il1rBn]?t?[eéè]m\b|[·.]\s*Q\b)|question\s+([1-9][0-9]?)\s*$)", re.IGNORECASE),
    re.compile(r"[·.]\s*Q\s*([1-9][0-9]?)\b"),
)


_SCORE_OR_PAGE_FRACTION_PREFIX_RE = re.compile(
    r"^\s*\d{1,2}\s*(?:分|/\s*\d{1,2}\b|(?:\d\s+)?(?:mar[a-z]{1,4}s?|pts?|points?)\b)",
    re.IGNORECASE,
)


_OCR_ALPHA_B_CONFUSION_RE = re.compile(r"^\s*\(([q6])\)\s+([A-Za-z].{4,})$", re.IGNORECASE)


_WORKSHEET_BANNER_STRIP_RE = re.compile(
    r"^\s*(?:\[Question\s+\d+\s+Context\]\s*:\s*)?(?:MP\d+\s*(?:\d+\s*)?|第\s*\d+\s*[题盟问]?\s*|[*#·\s]+\d*\s*\d*\s*)?(?:[Il1rBn]?t?[eéè]m|nem)\s*\d+\b.*(?:Edexcel|Cambridge|IAL|WMA|WFM|WME|[·.]\s*Q\s*\d).*$",
    re.IGNORECASE,
)


def extract_authoritative_banner_main_q(line: str) -> Optional[str]:
    """Extract main question number M from worksheet/exam banners (e.g. '第1题Item 1 ... .Q1', 'MP7 2 Item 7 ... .Q7')."""
    s = str(line or "").strip()
    if not s or _SCORE_OR_PAGE_FRACTION_PREFIX_RE.match(s):
        return None
    for pat in _AUTHORITATIVE_BANNER_Q_PATTERNS:
        if pat.pattern == r"[·.]\s*Q\s*([1-9][0-9]?)\b" and re.search(
            r"(?i)(?:edexcel|cambridge|caie|ial|wma|wfm|wme|wdm|wst|20\d{2}|jan(?:uary)?|may|june?|oct(?:ober)?|nov(?:ember)?)",
            s,
        ):
            continue
        m = pat.search(s)
        if m:
            val = next((g for g in m.groups() if g), "")
            if val and val.isdigit() and 1 <= int(val) <= 35:
                return str(int(val))
    return None


def sanitize_question_stem_for_item(stem: str, question_number: str) -> str:
    """
    Guarantee that `questionStem` for `question_number` NEVER contains a foreign main question's
    printed stem (e.g. Q7's 'Show that' stem leaking onto Q1(a)), strips noisy worksheet school/item
    banners, and removes trailing sibling sub-part prompts (e.g. '(b) Hence solve...' from '7(A)').
    """
    raw = str(stem or "").strip()
    if not raw:
        return ""
    target_main, target_alpha, _target_rom = split_question_hierarchy(question_number)
    eff_target_alpha = (
        _target_rom
        if target_alpha in {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii"} and _target_rom in {"a", "b", "c", "d", "e", "f", "g", "h"}
        else target_alpha
    )
    kept: list[str] = []
    sub_hdr_re = re.compile(r"^\s*\(([a-hq6])\)\s*\S", re.IGNORECASE)
    seen_sub_alphas: set[str] = set()
    skipping_foreign_sibling = False

    for raw_ln in raw.splitlines():
        s = raw_ln.strip()
        if not s:
            continue
        m_ctx = re.match(r"^\[Question\s+([1-9][0-9]?)\s+Context\]\s*:\s*(.*)$", s, re.IGNORECASE)
        if m_ctx:
            ctx_m = str(int(m_ctx.group(1)))
            if target_main and ctx_m != target_main:
                return ""
            tail_ctx = m_ctx.group(2).strip()
            banner_in_tail = extract_authoritative_banner_main_q(tail_ctx)
            if target_main and banner_in_tail and banner_in_tail != target_main:
                return ""
            if _WORKSHEET_BANNER_STRIP_RE.match(tail_ctx) or not tail_ctx:
                continue
            s = f"[Question {ctx_m} Context]: {tail_ctx}"

        banner_m = extract_authoritative_banner_main_q(s)
        if target_main and banner_m and banner_m != target_main:
            if not kept:
                return ""
            break
        m_lead_num = re.match(r"^([1-9][0-9]?)\s+(?:In\s+this\s+question|The\s+(?:curve|function|line|point|number|sprinter)|Figure\s+\d|Given\s+that)", s)
        if target_main and m_lead_num and str(int(m_lead_num.group(1))) != target_main:
            if not kept:
                return ""
            break

        if _WORKSHEET_BANNER_STRIP_RE.match(s) or any(bp.search(s) for bp in BOILERPLATE_LINE_PATTERNS):
            continue

        m_sub = sub_hdr_re.match(s)
        if m_sub and target_alpha:
            found_a = m_sub.group(1).lower()
            if found_a in {"q", "6"}:
                if "a" in seen_sub_alphas and "b" not in seen_sub_alphas:
                    found_a = "b"
                else:
                    found_a = ""
            elif found_a == "a" and "a" in seen_sub_alphas and "b" not in seen_sub_alphas and _is_likely_printed_question_line(s):
                found_a = "b"
            if found_a:
                seen_sub_alphas.add(found_a)
                if found_a == eff_target_alpha:
                    skipping_foreign_sibling = False
                else:
                    skipping_foreign_sibling = True
                    continue
            elif skipping_foreign_sibling:
                continue
        elif skipping_foreign_sibling:
            continue

        kept.append(s)

    return "\n".join(kept).strip()


def match_contextual_question_heading(
    line_text: str,
    *,
    explicit_patterns: list[tuple[str, str, re.Pattern[str]]],
    norm_to_canonical: dict[str, str],
    main_groups: set[str],
    current_main: str,
    current_alpha: str,
    allow_relative: bool = True,
    seen_norms: Optional[set[str]] = None,
    window_text: str = "",
    rubric_token_map: Optional[dict[str, set[str]]] = None,
    main_is_explicit: bool = False,
    completed_mains: Optional[set[str]] = None,
) -> tuple[Optional[str], str, str]:
    """
    Match a line against full question headings first (e.g. '1(a)(i)', '2(b)'), then contextual
    exam sub-headings like standalone '1' followed by '(a)', '(ii)', '(b)', with OCR-typo tolerance
    and optional rubric-guided disambiguation when main question numbers are cropped or out of order.
    """
    txt = str(line_text or "").strip()
    if not txt:
        return None, current_main, current_alpha
    if _SCORE_OR_PAGE_FRACTION_PREFIX_RE.match(txt):
        return None, current_main, current_alpha
    seen = seen_norms if seen_norms is not None else set()

    # 0. Authoritative worksheet / exam banner switch (e.g. '第1题Item 1 ... .Q1', 'MP7 2 Item 7 ... .Q7')
    banner_main = extract_authoritative_banner_main_q(txt)
    if banner_main and banner_main in main_groups:
        if banner_main in norm_to_canonical:
            return banner_main, banner_main, ""
        return None, banner_main, ""

    # Guard against OCR merging main number + article 'A' (e.g. '7A software developer...' != sub-part 7a)
    m_false_sub = _MAIN_ARTICLE_FALSE_SUB_RE.match(txt)
    false_sub_norm = f"{m_false_sub.group(1)}a" if m_false_sub else ""

    # 1. Full explicit heading match (prefer highest specificity e.g. 1(a)(i) > 1(a) > 1)
    explicit_q_pref = bool(
        re.match(r"^\s*(?:q(?:uestion)?\.?\s*(?=[1-9(])|(?:problem|prob|exercise|ex|task|item)\b|第)", txt, re.IGNORECASE)
    )
    rem_after_num = re.sub(r"^\s*\(?\s*\d+\s*\)?\s*[:.)\-|]?\s*", "", txt, count=1).strip()
    starts_with_math_op = bool(re.match(r"^(?:[=+*/÷×<>≤≥≈≠≡^]|[-−]\s+(?=[0-9a-z(\[]))", rem_after_num))
    best_norm: Optional[str] = None
    best_spec = -1
    for norm_k, _raw_q, pat in explicit_patterns:
        if false_sub_norm and norm_k == false_sub_norm:
            continue
        if norm_k.isdigit() and not explicit_q_pref:
            if starts_with_math_op:
                continue
            if (
                main_is_explicit
                and current_main
                and current_main.isdigit()
                and int(norm_k) < int(current_main)
                and not _is_likely_printed_question_line(txt)
                and not re.match(r"^\s*[1-9][0-9]?\s*[.)]\s*(?:\([a-h]\)|[A-Za-z]{3,})", txt)
            ):
                continue
        if pat.match(txt):
            spec = len(norm_k)
            if spec > best_spec:
                best_spec = spec
                best_norm = norm_k
    if best_norm is not None:
        m_num, a_part, _r_part = split_question_hierarchy(norm_to_canonical.get(best_norm, best_norm))
        return best_norm, (m_num or current_main), (a_part or ("" if m_num != current_main else current_alpha))

    if not allow_relative:
        return None, current_main, current_alpha

    # 2. Standalone main question header (e.g. '1', '2 A horse...', '7A software...', '1 (a) ...')
    # Guard against student numbered list bullets ('1. Transfer data... \n 2. Communicate...') inside an unfinished question!
    m_main = _MAIN_ONLY_HEADING_RE.match(txt)
    if m_main:
        cand_main = m_main.group(1)
        first_next = next((ln_w.strip() for ln_w in (window_text or "").splitlines() if ln_w.strip()), "")
        is_bare_page_num = bool(
            re.fullmatch(r"\s*[1-9][0-9]?\s*", txt)
            and first_next
            and re.match(r"^\s*[1-9][0-9]?\s+(?:[A-Z](?:[a-z]+|\s+[A-Za-z])|\([a-h]\))", first_next)
            and not _REL_ALPHA_SUB_RE.match(first_next)
            and not _REL_ROMAN_SUB_RE.match(first_next)
        )
        is_explicit_printed_main = bool(
            re.match(r"^\s*[1-9][0-9]?\s+(?:[A-Z](?:[a-z]+|\s+[A-Za-z])|\([a-h]\))", txt)
            or _is_likely_printed_question_line(txt)
        )
        if is_bare_page_num or (
            not explicit_q_pref
            and (
                starts_with_math_op
                or (
                    main_is_explicit
                    and current_main
                    and current_main.isdigit()
                    and cand_main.isdigit()
                    and int(cand_main) < int(current_main)
                    and not is_explicit_printed_main
                )
            )
        ):
            cand_main = ""
        is_dotted_bullet = bool(re.match(r"^\s*[1-9][0-9]?\.\s+[A-Za-z]", txt))
        cur_has_unseen_subparts = bool(
            current_main
            and any(
                nk.startswith(current_main)
                and nk != current_main
                and (len(nk) == len(current_main) or not nk[len(current_main)].isdigit())
                and nk not in seen
                for nk in norm_to_canonical
            )
        )
        lookahead_has_sub_a = bool(re.search(r"(?m)^\s*(?:\([a9@]\)|a\)|[1-9][0-9]?\s*\(a\))", window_text or "", re.I))
        is_student_numbered_point = (
            cand_main != current_main
            and cur_has_unseen_subparts
            and f"{cand_main}a" in norm_to_canonical
            and not lookahead_has_sub_a
            and (is_dotted_bullet or not re.match(r"^\s*q(?:uestion)?\b", txt, re.I))
        )
        if cand_main in main_groups and not is_student_numbered_point:
            current_main = cand_main
            current_alpha = ""
            remainder = re.sub(r"^\s*(?:q(?:uestion)?\.?\s*)?[1-9][0-9]?\s*[:.)\-|]?\s*", "", txt, count=1)
            if remainder and not m_false_sub:
                m_sub_inline = _REL_ALPHA_SUB_RE.match(remainder)
                if m_sub_inline:
                    sub_a = (m_sub_inline.group(1) or m_sub_inline.group(2) or "").lower()
                    sub_r_raw = (m_sub_inline.group(3) or "")
                    sub_r = (
                        _normalize_ocr_roman_token(sub_r_raw, current_main, sub_a, norm_to_canonical, seen)
                        if sub_r_raw and not re.fullmatch(r"[ivx]+", sub_r_raw.lower())
                        else sub_r_raw.lower()
                    )
                    for trial in (
                        f"{current_main}{sub_a}{sub_r}" if sub_r else "",
                        f"{current_main}{sub_a}i",
                        f"{current_main}{sub_a}",
                    ):
                        if trial and trial in norm_to_canonical:
                            return trial, current_main, sub_a
            if current_main in norm_to_canonical:
                return current_main, current_main, ""
            return None, current_main, ""

    # 2b. Inline roman-outer + alpha sub-part, e.g. '(i) (a) Divide ...' -> '5ia'
    m_rom_alpha = re.match(
        r"^\s*(?:[.·•]\s*)?(?:\((i{1,3}|iv|v|vi{0,3})\)|(i{1,3}|iv|v|vi{0,3})\))\s*(?:\(([a-h])\)|([a-h])\))(?:\s+|[:.\-|]|$)",
        txt,
        re.IGNORECASE,
    )
    if m_rom_alpha and current_main:
        rom_o = (m_rom_alpha.group(1) or m_rom_alpha.group(2) or "").lower()
        sub_ao = (m_rom_alpha.group(3) or m_rom_alpha.group(4) or "").lower()
        trial_ra = f"{current_main}{rom_o}{sub_ao}"
        if trial_ra in norm_to_canonical:
            return trial_ra, current_main, rom_o

    # 3. Relative roman sub-part '(ii)', '(iii)' (plus OCR confusions '(1)', '(II)', '(Ii)', '（） Explain...')
    m_rom = _REL_ROMAN_SUB_RE.match(txt)
    ocr_rom_m = None if m_rom else _OCR_ROMAN_CONFUSION_RE.match(txt)
    m_empty_rom = (
        re.match(r"^\s*(?:[\(\uff08]\s*[\)\uff09]|[\)\uff09])\s+([A-Za-z].{8,})$", txt)
        if not m_rom and not ocr_rom_m
        else None
    )
    if m_empty_rom and current_main and f"{current_main}{current_alpha}i" in seen:
        rem_empty = m_empty_rom.group(1).strip()
        if QUESTION_COMMAND_RE.match(rem_empty):
            for cand_rom in ("ii", "iii", "iv", "v", "vi"):
                trial_k = f"{current_main}{current_alpha}{cand_rom}" if current_alpha else f"{current_main}{cand_rom}"
                if trial_k in norm_to_canonical and trial_k not in seen:
                    return trial_k, current_main, current_alpha
    if m_rom or ocr_rom_m:
        if m_rom:
            rom = (m_rom.group(1) or m_rom.group(2) or "").lower()
            # Stateful upgrade: if '(ii)' was already matched and OCR read '(iii)' as '(ii)'/'(Ii)'
            if (
                rom == "ii"
                and m_rom.group(1)
                and m_rom.group(1) != m_rom.group(1).lower()
                and current_main
                and f"{current_main}{current_alpha}ii" in seen
                and f"{current_main}{current_alpha}iii" in norm_to_canonical
                and f"{current_main}{current_alpha}iii" not in seen
            ):
                rom = "iii"
        else:
            rom = _normalize_ocr_roman_token(ocr_rom_m.group(1), current_main, current_alpha, norm_to_canonical, seen)  # type: ignore[union-attr]

        eff_main = current_main
        eff_alpha = current_alpha
        # If current_main+current_alpha doesn't have this roman part (e.g. out-of-order page starting with '(iii)'), disambiguate!
        if not eff_main or (
            f"{eff_main}{eff_alpha}{rom}" not in norm_to_canonical and f"{eff_main}{rom}" not in norm_to_canonical
        ):
            best_pair: Optional[tuple[str, str]] = None
            best_sc = -999.0
            w_toks = set(tokenize(window_text)) if window_text else set()
            for nk in norm_to_canonical:
                mn, al, rm = split_question_hierarchy(norm_to_canonical[nk])
                if rm == rom and mn in main_groups:
                    sc = len(w_toks & (rubric_token_map.get(nk, set()) if rubric_token_map else set())) * 2.5
                    if nk not in seen:
                        sc += 1.5
                    if sc > best_sc:
                        best_sc = sc
                        best_pair = (mn, al)
            if best_pair is not None:
                eff_main, eff_alpha = best_pair

        if eff_main:
            trials = []
            if eff_alpha and eff_alpha not in {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii"}:
                trials.append(f"{eff_main}{eff_alpha}{rom}")
            trials.append(f"{eff_main}{rom}")
            for trial in trials:
                if trial in norm_to_canonical:
                    ret_alpha = rom if trial == f"{eff_main}{rom}" else eff_alpha
                    return trial, eff_main, ret_alpha
            if f"{eff_main}{rom}a" in norm_to_canonical:
                return f"{eff_main}{rom}a", eff_main, rom

    # 4. Relative alpha sub-part '(a)', '(b)', 'b)' (plus OCR '(9)' -> '(a)', '(q)' -> '(b)', and duplicate printed '(a)' -> '(b)')
    m_alpha = _REL_ALPHA_SUB_RE.match(txt)
    ocr_a_m = None if m_alpha else _OCR_ALPHA_A_CONFUSION_RE.match(txt)
    ocr_b_m = (
        _OCR_ALPHA_B_CONFUSION_RE.match(txt)
        if (not m_alpha and not ocr_a_m and current_main and f"{current_main}a" in seen and f"{current_main}b" in norm_to_canonical and f"{current_main}b" not in seen)
        else None
    )
    if m_alpha or (ocr_a_m and current_main and f"{current_main}a" in norm_to_canonical and f"{current_main}a" not in seen) or ocr_b_m:
        if ocr_b_m:
            sub_a = "b"
            sub_r = ""
            raw_alpha_char = "b"
        elif m_alpha:
            raw_alpha_char = m_alpha.group(1) or m_alpha.group(2) or ""
            sub_a = raw_alpha_char.lower()
            sub_r_raw = m_alpha.group(3) or ""
            sub_r = (
                _normalize_ocr_roman_token(sub_r_raw, current_main, sub_a, norm_to_canonical, seen)
                if sub_r_raw and not re.fullmatch(r"[ivx]+", sub_r_raw.lower())
                else sub_r_raw.lower()
            )
            if (
                sub_a == "a"
                and not sub_r
                and main_is_explicit
                and current_main
                and f"{current_main}a" in seen
                and f"{current_main}b" in norm_to_canonical
                and f"{current_main}b" not in seen
                and txt.lstrip().startswith("(")
                and _is_likely_printed_question_line(txt)
            ):
                sub_a = "b"
        else:
            sub_a = "a"
            sub_r = ""
            raw_alpha_char = "a"

        eff_main = _disambiguate_main_question_via_rubric(
            f"{sub_a}{sub_r}" if sub_r else sub_a,
            window_text or txt,
            main_groups=main_groups,
            norm_to_canonical=norm_to_canonical,
            rubric_token_map=rubric_token_map,
            current_main=current_main,
            seen_norms=seen,
            main_is_explicit=main_is_explicit,
            completed_mains=completed_mains,
        )
        if eff_main:
            if current_alpha in {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii"}:
                rom_outer_trial = f"{eff_main}{current_alpha}{sub_a}"
                if rom_outer_trial in norm_to_canonical:
                    return rom_outer_trial, eff_main, current_alpha
            trials = []
            if sub_r:
                trials.append(f"{eff_main}{sub_a}{sub_r}")
            trials.extend([f"{eff_main}{sub_a}", f"{eff_main}{sub_a}i"])
            for trial in trials:
                if trial in norm_to_canonical:
                    return trial, eff_main, sub_a
            rom_outer_hits = [
                (r_tok, f"{eff_main}{r_tok}{sub_a}")
                for r_tok in ("i", "ii", "iii", "iv")
                if f"{eff_main}{r_tok}{sub_a}" in norm_to_canonical
            ]
            if len(rom_outer_hits) == 1:
                return rom_outer_hits[0][1], eff_main, rom_outer_hits[0][0]
            # Cursive handwriting OCR confusion within an active EXPLICIT main question (e.g. uppercase 'D)' -> 'b)' on Q8);
            # NEVER rewrite clean lowercase 'd)' / '(d)' into 'b' when another rubric question actually has part (d)!
            allow_d_to_b = bool(
                main_is_explicit
                and (raw_alpha_char == "D" or not any(f"{mg}d" in norm_to_canonical or f"{mg}di" in norm_to_canonical for mg in main_groups))
            )
            _ocr_sub_confusions: dict[str, tuple[str, ...]] = {
                "d": ("b", "c", "a") if allow_d_to_b else (),
                "p": ("b",),
                "q": ("b", "a"),
                "6": ("b",),
                "e": ("c",) if main_is_explicit else (),
                "g": ("c",),
                "o": ("a",),
                "9": ("a",),
            }
            for alt_a in _ocr_sub_confusions.get(sub_a, ()):
                for alt_trial in ([f"{eff_main}{alt_a}{sub_r}"] if sub_r else []) + [f"{eff_main}{alt_a}", f"{eff_main}{alt_a}i"]:
                    if alt_trial in norm_to_canonical and alt_trial not in seen:
                        return alt_trial, eff_main, alt_a

    return None, current_main, current_alpha


def _is_slice_boilerplate_line(line: str) -> bool:
    """Filter true exam headers/footers inside a mapped question slice WITHOUT deleting numeric student answers."""
    stripped = (line or "").strip()
    if not stripped:
        return True
    if _PURE_DOTS_AND_MARK_RE.match(stripped):
        return True
    if stripped.upper() == "BLANK PAGE":
        return True
    return any(pattern.search(stripped) for pattern in BOILERPLATE_LINE_PATTERNS)


_GIVEN_EXPRESSION_INTRO_RE = re.compile(
    r"(?i)(?:\b(?:given|modelled|modeled|defined)\s+by\s*:?$|\bmodels?\b[^\n.?]{1,35}\bby\s*:?$|\b(?:this|following|below|binary|parametric)\s+(?:expression|equation|formula|equations)s?\s*:?$|"
    r"\b(?:expression|equation|formula|inequality|identit(?:y|ies)|matrix|matrices|series|function|curve|number|code|script|statement)s?\s*:\s*$)"
)


_STUDENT_ANSWER_STARTER_RE = re.compile(
    r"^\s*(?:answer|working|ans|sol(?:ution)?|because|therefore|since|so\s+that)\b",
    re.IGNORECASE,
)


_BARE_QUESTION_LABEL_ONLY_RE = re.compile(
    r"^\s*(?:"
    r"q(?:uestion)?\.?\s*(?:[1-9][0-9]?(?:\s*\([a-z0-9ivx]+\)|\s*[a-h](?![a-z]))*|(?:\([a-z0-9ivx]+\)\s*)+)\s*[:.)\-]?"
    r"|[1-9][0-9]?(?:\s*\([a-z0-9ivx]+\)|\s*[a-h](?![a-z]))+\s*[:.)\-]?"
    r"|[1-9][0-9]?\s*[:.)]"
    r"|(?:\([a-z0-9ivx]+\)\s*)+[:.)\-]?"
    r"|[a-h]\)\s*[:.\-]?"
    r")\s*$",
    re.IGNORECASE,
)


_STANDALONE_PAREN_MARK_RE = re.compile(r"^\s*[\(\[]\s*(?:total\s*:?\s*)?[1-9][0-9]?(?:\.[05])?(?:\s*marks?)?\s*[\)\]]\s*$", re.IGNORECASE)


def _is_printed_preamble_lines(lines_seq: list[str]) -> bool:
    """Return True when every line in `lines_seq` is a printed prompt/equation preamble with zero student working."""
    body = [
        strip_trailing_mark_bracket(s.strip())
        for s in lines_seq
        if s.strip()
        and not s.startswith("__GF_")
        and not _is_slice_boilerplate_line(s.strip())
        and not _STANDALONE_PAREN_MARK_RE.match(s.strip())
    ]
    if not body:
        return True
    _exam_prose_lead_re = re.compile(
        r"^\s*[1-9][0-9]?\s*[.)]\s+(?:A\s+[a-z]{2,}|The\s+[a-z]{2,}|An\s+[a-z]{2,}|In\s+this|Given\s+that|Figure\s+\d|Table\s+\d|Use\s+)"
    )
    is_main_stem_lead = bool(_exam_prose_lead_re.match(body[0]) or _is_likely_printed_question_line(body[0]))
    non_stem = [
        b
        for idx_b, b in enumerate(body)
        if not _is_likely_printed_question_line(b)
        and not re.match(r"^\s*\([a-h]\)\s+[A-Za-z]{3,}", b)
        and not (idx_b == 0 and _exam_prose_lead_re.match(b))
        and not (
            is_main_stem_lead
            and 0 < idx_b <= 3
            and len(b) <= 68
            and not _STUDENT_ANSWER_STARTER_RE.match(b)
            and not re.match(r"^\s*(?:[a-h]\s*[):]|(?:a)s\.)", b, re.I)
            and ("=" in b or re.search(r"\b(?:where|models?|parametric|equation)\b", body[0], re.I))
        )
    ]
    return len(non_stem) == 0


def find_printed_question_header_cutoff(
    lines: list[str],
    *,
    qp_lines: Optional[list[str]] = None,
    protected_indices: Optional[set[int]] = None,
) -> int:
    """
    Given the lines of a single sub-question slice from top to bottom, return the 0-based index of the LAST
    line belonging to the printed question block at the top (or -1 if no printed question block is present).
    Everything at index <= cutoff is printed question context/prompt above the student's answer.
    """
    if not lines:
        return -1
    prot = protected_indices or set()
    qp_pool = qp_lines or []
    prompt_cut = -1
    scan_limit = min(16, len(lines))

    idx = 0
    while idx < scan_limit:
        if idx in prot:
            break
        raw_ln = (lines[idx] or "").strip()
        if not raw_ln:
            idx += 1
            continue
        # Hitting Cambridge's bottom-right dotted mark line ('.. [3]') means we already passed the answer area above it
        if _PURE_DOTS_AND_MARK_RE.match(raw_ln) and not _STANDALONE_PAREN_MARK_RE.match(raw_ln):
            break
        if _STUDENT_ANSWER_STARTER_RE.match(raw_ln):
            break
        if idx >= 1 and re.match(r"^\s*[1-4][.)]\s+\S", raw_ln):
            break

        core_ln = strip_trailing_mark_bracket(raw_ln)
        is_qp_match = False
        if qp_pool and len(core_ln) >= 12:
            norm_c = re.sub(r"\s+", " ", core_ln).lower()
            is_qp_match = any(SequenceMatcher(None, norm_c, qp).ratio() >= 0.86 for qp in qp_pool)

        is_cmd = bool(core_ln) and (
            _is_likely_printed_question_line(raw_ln)
            or (idx == 0 and bool(re.match(r"^\s*[1-9][0-9]?\s*[.)]\s+[A-Za-z].*\b(?:by|where|below|shown|diagram|figure)\s*:?$", core_ln, re.I)))
            or (core_ln.endswith("?") and len(re.findall(r"[A-Za-z]{2,}", core_ln)) >= 3)
            or is_qp_match
        )
        is_wrapped_mark_end = idx > 0 and prompt_cut >= 0 and is_printed_stem_mark_terminator(raw_ln)
        is_standalone_edexcel_mark = idx > 0 and prompt_cut >= idx - 2 and bool(_STANDALONE_PAREN_MARK_RE.match(raw_ln))
        is_sandwiched_printed_eq = bool(
            idx > 0
            and prompt_cut >= 0
            and not _STUDENT_ANSWER_STARTER_RE.match(raw_ln)
            and not re.match(r"^\s*(?:[a-h]\s*\)|[1-4][.)])", raw_ln, re.I)
            and ("=" in raw_ln or re.fullmatch(r"(?:d[xyztuv]|d\^?2\s*y|dx\^?2|dt)", raw_ln, re.I))
            and any(
                (j not in prot)
                and (
                    _is_likely_printed_question_line((lines[j] or "").strip())
                    or bool(re.match(r"^\s*\([a-h]\)\s*\S", (lines[j] or "").strip(), re.I))
                    or is_printed_stem_mark_terminator((lines[j] or "").strip())
                )
                for j in range(idx + 1, min(len(lines), idx + 4))
            )
        )

        if is_cmd or is_wrapped_mark_end or is_standalone_edexcel_mark or is_sandwiched_printed_eq:
            prompt_cut = idx
            # Consume trailing given equations / detached derivative tokens / standalone mark badges
            if core_ln and _GIVEN_EXPRESSION_INTRO_RE.search(core_ln) and (idx + 1) < len(lines) and (idx + 1) not in prot:
                nxt = (lines[idx + 1] or "").strip()
                if nxt and not _STUDENT_ANSWER_STARTER_RE.match(nxt) and not _PURE_DOTS_AND_MARK_RE.match(nxt):
                    prompt_cut = idx + 1
                    idx += 1
                    if (idx + 1) < len(lines) and (idx + 1) not in prot and _STANDALONE_PAREN_MARK_RE.match((lines[idx + 1] or "").strip()):
                        prompt_cut = idx + 1
                        idx += 1
            else:
                for _step in range(2):
                    if (idx + 1) >= len(lines) or (idx + 1) in prot:
                        break
                    nxt_t = (lines[idx + 1] or "").strip()
                    if _STANDALONE_PAREN_MARK_RE.match(nxt_t) or re.fullmatch(r"(?:d[xyztuv]|d\^?2\s*y|dx\^?2|dt)", nxt_t, re.I):
                        prompt_cut = idx + 1
                        idx += 1
                    else:
                        break
        idx += 1

    return prompt_cut


def map_student_answers_and_stems_by_question(
    student_text: str,
    rubric: list[RubricItem],
    *,
    question_paper_text: str = "",
    strip_prompts: bool = True,
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """
    Segment script by question headings and separate the top printed question block (above)
    from the student's written answer (below). Returns (mapped_answers, detected_question_stems).
    """
    student_text = strip_exam_cover_page_blocks(student_text)
    if not student_text.strip() or not rubric:
        return {}, {}

    _page_hdr_re = re.compile(r"^---\s*PDF\s+PAGE\s+(\d+)\s+(?:TEXT|OCR)\s*---", re.IGNORECASE)
    raw_lines: list[str] = []
    for raw in student_text.splitlines():
        s_raw = raw.strip()
        if not s_raw:
            continue
        m_pg_h = _page_hdr_re.match(s_raw)
        if m_pg_h:
            raw_lines.append(f"__GF_PAGE_BREAK__:{m_pg_h.group(1)}")
        elif not _is_extraction_heading(s_raw):
            raw_lines.append(s_raw)
    precleaned_lines: list[str] = []
    for ln in raw_lines:
        if ln.startswith("__GF_PAGE_BREAK__:"):
            precleaned_lines.append(ln)
            continue
        if ln.strip().upper() == "BLANK PAGE":
            continue
        m_end_q = re.search(r"(?i)\(\s*total\s+for\s+question\s+([1-9][0-9]?)\b", ln)
        if m_end_q:
            precleaned_lines.append(f"__GF_END_MAIN__:{m_end_q.group(1)}")
            continue
        m_cont_q = re.search(r"(?i)\bquestion\s+([1-9][0-9]?)\s+continued\b(.*)$", ln)
        if m_cont_q:
            precleaned_lines.append(f"__GF_CONT_MAIN__:{m_cont_q.group(1)}")
            tail = (m_cont_q.group(2) or "").strip(" .:+|•")
            if tail and not any(pattern.search(tail) for pattern in BOILERPLATE_LINE_PATTERNS):
                precleaned_lines.append(tail)
            continue
        banner_q_val = extract_authoritative_banner_main_q(ln)
        m_start_q = re.match(r"^\s*(?:question\s+([1-9][0-9]?)|第\s*([1-9][0-9]?)\s*题)\s*$", ln, re.IGNORECASE)
        if banner_q_val or m_start_q:
            qm_val = banner_q_val or (m_start_q.group(1) or m_start_q.group(2))  # type: ignore[union-attr]
            precleaned_lines.append(f"__GF_MAIN_START__:{qm_val}")
            continue
        if any(pattern.search(ln) for pattern in BOILERPLATE_LINE_PATTERNS):
            continue
        precleaned_lines.append(ln)
    if not precleaned_lines:
        return {}, {}

    explicit_patterns = [
        (re.sub(r"[^a-z0-9]+", "", item.questionNumber.lower()), item.questionNumber, question_heading_regex(item.questionNumber))
        for item in rubric
    ]
    norm_to_canonical = {norm_k: raw_q for norm_k, raw_q, _ in explicit_patterns}
    main_groups = {
        split_question_hierarchy(item.questionNumber)[0]
        for item in rubric
        if split_question_hierarchy(item.questionNumber)[0]
    }
    first_sub_by_main: dict[str, tuple[str, str]] = {}
    norms_by_main: dict[str, list[tuple[str, str]]] = {}
    rubric_token_map: dict[str, set[str]] = {}
    for item in rubric:
        nk = re.sub(r"[^a-z0-9]+", "", item.questionNumber.lower())
        m_grp = split_question_hierarchy(item.questionNumber)[0]
        if m_grp:
            if m_grp not in first_sub_by_main:
                first_sub_by_main[m_grp] = (nk, item.questionNumber)
            norms_by_main.setdefault(m_grp, []).append((nk, item.questionNumber))
        toks = set(tokenize(f"{item.criteria} {item.questionStem}"))
        toks |= set(re.findall(r"\b\d+(?:\.\d+)?\b", f"{item.criteria} {item.questionStem}"))
        rubric_token_map[nk] = toks

    def _slice_is_printed_stem_only(slice_lns: list[str]) -> bool:
        body = [
            strip_trailing_mark_bracket(s.strip())
            for s in slice_lns
            if s.strip()
            and not s.startswith("__GF_")
            and not _is_slice_boilerplate_line(s.strip())
            and not _STANDALONE_PAREN_MARK_RE.match(s.strip())
        ]
        if not body:
            return True
        if _is_stem_fragment_or_short("\n".join(body), ""):
            return True
        return _is_printed_preamble_lines(body)

    line_hits: list[tuple[int, str, bool]] = []  # (line_idx, q_canon, is_printed_candidate)
    seen_norms: set[str] = set()
    provisional_seed_norms: set[str] = set()
    last_hit_idx_by_norm: dict[str, int] = {}
    last_line_by_norm: dict[str, int] = {}
    completed_mains: set[str] = set()
    cur_main = ""
    cur_alpha = ""
    cur_main_explicit = False
    just_ended_or_cont = False
    prev_bullet_num: int = 0

    def _active_hit_main() -> str:
        if not line_hits or line_hits[-1][1] == "__WALL__":
            return ""
        return split_question_hierarchy(line_hits[-1][1])[0]

    def _push_hard_wall(at_idx: int) -> None:
        if line_hits and line_hits[-1][1] != "__WALL__":
            line_hits.append((at_idx, "__WALL__", False))

    def _seed_or_wall_main_boundary(m_target: str, at_idx: int) -> None:
        if not m_target:
            return
        if m_target not in first_sub_by_main:
            _push_hard_wall(at_idx)
            return
        if _active_hit_main() == m_target:
            return
        seen_in_m = [
            (nk_m, qc_m)
            for nk_m, qc_m in norms_by_main.get(m_target, [])
            if nk_m in seen_norms
        ]
        if not seen_in_m:
            f_nk, f_qc = first_sub_by_main[m_target]
            seen_norms.add(f_nk)
            provisional_seed_norms.add(f_nk)
            last_hit_idx_by_norm[f_nk] = len(line_hits)
            last_line_by_norm[f_nk] = at_idx
            line_hits.append((at_idx, f_qc, False))
        else:
            last_nk, last_qc = seen_in_m[-1]
            last_hit_idx_by_norm[last_nk] = len(line_hits)
            last_line_by_norm[last_nk] = at_idx
            line_hits.append((at_idx, last_qc, False))

    for line_idx, ln in enumerate(precleaned_lines):
        if ln.startswith("__GF_PAGE_BREAK__:"):
            # Reset page-level explicit lock across page boundaries unless the new page itself declares a main header
            cur_main_explicit = False
            prev_bullet_num = 0
            continue
        if ln.startswith("__GF_MAIN_START__:"):
            cur_main = ln.split(":", 1)[1].strip()
            cur_alpha = ""
            cur_main_explicit = True
            just_ended_or_cont = True
            prev_bullet_num = 0
            _seed_or_wall_main_boundary(cur_main, line_idx)
            continue
        if ln.startswith("__GF_CONT_MAIN__:"):
            cur_main = ln.split(":", 1)[1].strip()
            cur_alpha = ""
            cur_main_explicit = True
            just_ended_or_cont = True
            prev_bullet_num = 0
            _seed_or_wall_main_boundary(cur_main, line_idx)
            continue
        if ln.startswith("__GF_END_MAIN__:"):
            ended_m = ln.split(":", 1)[1].strip()
            completed_mains.add(ended_m)
            cur_main = ended_m
            cur_alpha = ""
            cur_main_explicit = False
            just_ended_or_cont = True
            prev_bullet_num = 0
            _push_hard_wall(line_idx)
            continue

        # Block bare printed page-footer numbers and multi-line bare numerical answers (e.g. '1' then '2')
        # from hijacking cur_main unless followed immediately by printed question prose or '(a)'
        if re.fullmatch(r"[1-9][0-9]?", ln) and cur_main:
            next_seq = str(int(cur_main) + 1) if cur_main.isdigit() else ""
            after_lns = [
                x.strip()
                for x in precleaned_lines[line_idx + 1 : min(len(precleaned_lines), line_idx + 4)]
                if not x.startswith("__GF_") and x.strip()
            ]
            followed_by_printed_q = any(
                _is_likely_printed_question_line(a)
                or bool(re.match(r"^\s*(?:\([a-h]\)|[A-Z][a-z]{2,}\s+[a-z])", a))
                for a in after_lns[:2]
            )
            if just_ended_or_cont or (cur_main.isdigit() and (ln != next_seq or not followed_by_printed_q)):
                just_ended_or_cont = False
                continue
        just_ended_or_cont = False

        lookahead = "\n".join(
            l_nxt
            for l_nxt in precleaned_lines[line_idx : min(len(precleaned_lines), line_idx + 6)]
            if not l_nxt.startswith("__GF_")
        )
        m_bnum = re.match(r"^\s*([1-9])(?:[.)]|\s+(?=[A-Z][a-z]))\s*", ln)
        if m_bnum and int(m_bnum.group(1)) == prev_bullet_num + 1 and prev_bullet_num >= 1:
            prev_bullet_num = int(m_bnum.group(1))
            continue
        if (
            m_bnum
            and int(m_bnum.group(1)) == 2
            and cur_main == "1"
            and "1a" in seen_norms
            and "1b" in norm_to_canonical
            and "1b" not in seen_norms
            and re.search(r"(?m)^\s*\(b\)", lookahead, re.I)
        ):
            prev_bullet_num = 2
            continue
        # Allow a handwritten answer heading ('a) 2-3i', 'b) ...') OR an explicit sub-part heading
        # after a provisional page-level main-question seed to reclaim its sub-question cleanly!
        effective_seen = set(seen_norms)
        is_hw_alpha_ln = bool(re.match(r"^\s*(?:[a-h]\s*[):]|\([a-h]\)\s*[-+0-9A-Za-z])", ln, re.I) and not _is_likely_printed_question_line(ln))
        if provisional_seed_norms:
            for sn in list(provisional_seed_norms & effective_seen):
                prev_pos = last_line_by_norm.get(sn)
                if prev_pos is not None:
                    hit_pos = last_hit_idx_by_norm.get(sn, -1)
                    next_pos = line_hits[hit_pos + 1][0] if 0 <= hit_pos + 1 < len(line_hits) else line_idx
                    if _slice_is_printed_stem_only(precleaned_lines[prev_pos:next_pos]):
                        effective_seen.discard(sn)
        if is_hw_alpha_ln and seen_norms:
            for sn in list(effective_seen):
                prev_pos = last_line_by_norm.get(sn)
                if prev_pos is not None:
                    # Find end of that previous sub-part slice
                    hit_pos = last_hit_idx_by_norm.get(sn, -1)
                    next_pos = line_hits[hit_pos + 1][0] if 0 <= hit_pos + 1 < len(line_hits) else line_idx
                    if _slice_is_printed_stem_only(precleaned_lines[prev_pos:next_pos]):
                        effective_seen.discard(sn)

        prev_m = cur_main
        matched_norm, new_main, new_alpha = match_contextual_question_heading(
            ln,
            explicit_patterns=explicit_patterns,
            norm_to_canonical=norm_to_canonical,
            main_groups=main_groups,
            current_main=cur_main,
            current_alpha=cur_alpha,
            allow_relative=True,
            seen_norms=effective_seen,
            window_text=lookahead,
            rubric_token_map=rubric_token_map,
            main_is_explicit=cur_main_explicit,
            completed_mains=completed_mains,
        )
        is_main_only_switch = bool(_MAIN_ONLY_HEADING_RE.match(ln) and new_main in main_groups and new_main != prev_m)
        if is_main_only_switch:
            cur_main_explicit = True
        elif matched_norm is not None:
            m_matched = split_question_hierarchy(norm_to_canonical.get(matched_norm, matched_norm))[0]
            if new_main and new_main != prev_m and re.match(rf"^\s*(?:q(?:uestion)?\.?\s*)?{re.escape(new_main)}\b", ln, re.I):
                cur_main_explicit = True
            elif not m_matched:
                cur_main_explicit = False
        cur_main, cur_alpha = new_main, new_alpha
        if matched_norm is not None:
            provisional_seed_norms.discard(matched_norm)
            # If this norm was previously hit ONLY as a printed stem slice, retire the earlier hit as stem-only
            if matched_norm in last_hit_idx_by_norm and matched_norm not in effective_seen:
                old_hit_i = last_hit_idx_by_norm[matched_norm]
                o_idx, o_q, _ = line_hits[old_hit_i]
                line_hits[old_hit_i] = (o_idx, o_q, True)
            seen_norms.add(matched_norm)
            prev_bullet_num = 0
            q_canon = norm_to_canonical[matched_norm]
            if not line_hits or line_hits[-1][1] != q_canon or matched_norm not in effective_seen:
                last_hit_idx_by_norm[matched_norm] = len(line_hits)
                last_line_by_norm[matched_norm] = line_idx
                line_hits.append((line_idx, q_canon, False))
        elif is_main_only_switch:
            prev_bullet_num = 0
        elif m_bnum and int(m_bnum.group(1)) == 1:
            prev_bullet_num = 1

    if not line_hits:
        return {}, {}

    qp_lines = [
        re.sub(r"\s+", " ", raw).strip().lower()
        for raw in (question_paper_text or "").splitlines()
        if len(raw.strip()) >= 12 and not _is_boilerplate_line(raw.strip())
    ] if strip_prompts else []

    raw_slices_by_q: dict[str, list[list[str]]] = {}
    pre_extracted_stems_by_q: dict[str, list[str]] = {}
    for index, (start_line, question_number, is_retired_stem_hit) in enumerate(line_hits):
        if question_number == "__WALL__":
            continue
        next_line = line_hits[index + 1][0] if index + 1 < len(line_hits) else len(precleaned_lines)
        chunk_lns = precleaned_lines[start_line:next_line]
        if is_retired_stem_hit:
            stem_txt = "\n".join(s for s in chunk_lns if s and not s.startswith("__GF_") and not _is_slice_boilerplate_line(s)).strip()
            if stem_txt:
                pre_extracted_stems_by_q.setdefault(question_number, []).append(stem_txt)
            continue
        raw_slices_by_q.setdefault(question_number, []).append(chunk_lns)

    _mark_sep_re = re.compile(r"(?:\[\s*\d+(?:\.\d+)?(?:\s*marks?)?\s*\]|\(\s*\d+\s*marks?\s*\))\s*$", re.I)
    for r_idx in range(len(rubric) - 1):
        q_curr = rubric[r_idx].questionNumber
        q_next = rubric[r_idx + 1].questionNumber
        if q_curr not in raw_slices_by_q or q_next in raw_slices_by_q:
            continue
        m_c, _a_c, _ = split_question_hierarchy(q_curr)
        m_n, _a_n, _ = split_question_hierarchy(q_next)
        if not m_c or m_c != m_n:
            continue
        last_slice = raw_slices_by_q[q_curr][-1]
        for s_i in range(1, len(last_slice) - 2):
            if _mark_sep_re.search(last_slice[s_i]):
                tail_lines = last_slice[s_i + 1 :]
                if any(len(strip_trailing_mark_bracket(tl)) >= 3 for tl in tail_lines):
                    raw_slices_by_q[q_curr][-1] = last_slice[: s_i + 1]
                    raw_slices_by_q[q_next] = [tail_lines]
                    break

    def _split_slice(slice_lines: list[str]) -> tuple[str, str]:
        work = [ln for ln in slice_lines if ln and not ln.startswith("__GF_")]
        if not strip_prompts:
            kept_raw = [ln for ln in work if ln and not _is_slice_boilerplate_line(ln)]
            return "\n".join(kept_raw).strip(), ""

        cut_idx = find_printed_question_header_cutoff(work, qp_lines=qp_lines)
        stem_part = "\n".join(work[: cut_idx + 1]).strip() if cut_idx >= 0 else ""
        rem = work[cut_idx + 1 :] if cut_idx >= 0 else work

        kept_lines: list[str] = []
        for idx_r, raw_ln in enumerate(rem):
            if not raw_ln or _is_slice_boilerplate_line(raw_ln):
                continue
            if _STANDALONE_PAREN_MARK_RE.match(raw_ln):
                continue
            if idx_r == 0 and cut_idx < 0 and _BARE_QUESTION_LABEL_ONLY_RE.match(raw_ln):
                continue
            line = strip_trailing_mark_bracket(raw_ln)
            if not line:
                continue
            if _is_likely_printed_question_line(line):
                stem_part = f"{stem_part}\n{line}".strip() if stem_part else line
                continue
            if qp_lines and len(line) >= 12:
                norm_line = re.sub(r"\s+", " ", line).lower()
                if any(SequenceMatcher(None, norm_line, qp).ratio() >= 0.88 for qp in qp_lines):
                    stem_part = f"{stem_part}\n{line}".strip() if stem_part else line
                    continue
            kept_lines.append(line)
        if kept_lines and _is_printed_preamble_lines(kept_lines):
            stem_part = "\n".join(p for p in [stem_part, *kept_lines] if p).strip()
            return "", stem_part
        return "\n".join(kept_lines).strip(), stem_part

    mapped: dict[str, list[str]] = {}
    stems: dict[str, list[str]] = {q_k: list(v_lns) for q_k, v_lns in pre_extracted_stems_by_q.items()}
    for question_number, slices in raw_slices_by_q.items():
        for sl in slices:
            ans_chunk, stem_chunk = _split_slice(sl)
            if stem_chunk:
                stems.setdefault(question_number, []).append(stem_chunk)
            if len(ans_chunk) >= 1:
                mapped.setdefault(question_number, []).append(ans_chunk)

    mapped_out = {
        question_number: (_join_limited_parts(parts, 3600), "question-heading")
        for question_number, parts in mapped.items()
    }
    has_dotted_interleaved_slots = bool(re.search(r"(?:\.{4,}|_{4,}|…{3,})", student_text))
    if strip_prompts and not has_dotted_interleaved_slots:
        _redistribute_top_grouped_booklet_answers(mapped_out, rubric)
    stems_out: dict[str, str] = {}
    for question_number, s_parts in stems.items():
        clean_st = sanitize_question_stem_for_item(_join_limited_parts(s_parts, 1200), question_number)
        if clean_st:
            stems_out[question_number] = clean_st
    return mapped_out, stems_out


_INLINE_ALPHA_SUB_MARKER_RE = re.compile(r"^\s*(?:\(([a-h])\)|([a-h])\s*[):]|(a)s\.)\s*(.*)$", re.IGNORECASE)


def _is_stem_fragment_or_short(text: str, stem_text: str = "") -> bool:
    """Return True ONLY when `text` is empty, pure mark/dot boilerplate, or a verbatim echo of `stem_text`."""
    s = (text or "").strip()
    if not s:
        return True
    if _PURE_DOTS_AND_MARK_RE.match(s) or _STANDALONE_PAREN_MARK_RE.match(s) or _BARE_QUESTION_LABEL_ONLY_RE.match(s):
        return True
    lns = [ln.strip() for ln in s.splitlines() if ln.strip()]
    if lns and stem_text:
        non_stem_chars = 0
        stem_low = re.sub(r"\s+", " ", stem_text).lower()
        for ln in lns:
            ln_low = re.sub(r"\s+", " ", strip_trailing_mark_bracket(ln)).lower()
            if not ln_low or ln_low in stem_low or _is_likely_printed_question_line(ln):
                continue
            non_stem_chars += len(ln)
        if _is_printed_preamble_lines(lns):
            return True
        if non_stem_chars == 0:
            return True
    return False


def _redistribute_top_grouped_booklet_answers(
    mapped_out: dict[str, tuple[str, str]],
    rubric: list[RubricItem],
) -> None:
    """
    Handle Edexcel top-grouped exam booklets (where a contiguous run of sub-question stems sits
    above a single bottom answer page with zero interleaved write-on space) WITHOUT ever overwriting
    or merging non-empty student sub-part answers (such as 'HDMI', '2^16', or short definitions).
    """
    rubric_by_q = {item.questionNumber: item for item in rubric}
    by_main: dict[str, list[str]] = {}
    for item in rubric:
        m_num, _a_p, _r_p = split_question_hierarchy(item.questionNumber)
        if m_num:
            by_main.setdefault(m_num, [])
            if item.questionNumber not in by_main[m_num]:
                by_main[m_num].append(item.questionNumber)

    def _apply_cluster_redistribution(main_q: str, cluster_qs: list[str], donor_qn: str, donor_txt: str) -> None:
        if len(cluster_qs) < 2:
            return
        alpha_to_qn: dict[str, str] = {}
        for cq in cluster_qs:
            _m, al, _rm = split_question_hierarchy(cq)
            if al and al not in alpha_to_qn:
                alpha_to_qn[al] = cq

        combined_zone = donor_txt.strip()

        # 1. Try clean inline handwritten sub-label split (e.g. '(a) ... (b) ...')
        inline_buckets: dict[str, list[str]] = {}
        cur_inline_q = ""
        for ln in combined_zone.splitlines():
            m_lbl = _INLINE_ALPHA_SUB_MARKER_RE.match(ln)
            if m_lbl:
                lbl_a = (m_lbl.group(1) or m_lbl.group(2) or m_lbl.group(3) or "").lower()
                if lbl_a in alpha_to_qn:
                    cur_inline_q = alpha_to_qn[lbl_a]
                    rest = (m_lbl.group(4) or "").strip()
                    inline_buckets.setdefault(cur_inline_q, [])
                    if rest:
                        inline_buckets[cur_inline_q].append(rest)
                    continue
            if cur_inline_q:
                inline_buckets.setdefault(cur_inline_q, []).append(ln)

        nonempty_inline = {q: "\n".join(lns).strip() for q, lns in inline_buckets.items() if "\n".join(lns).strip()}
        if len(nonempty_inline) >= 2 and len(nonempty_inline) == len(cluster_qs):
            for cq in cluster_qs:
                mapped_out[cq] = (nonempty_inline[cq][:3600], "question-heading")
            return

        # 2. Share unified working zone across cluster_qs (keeping clean inline splits for matched parts when all lines are accounted for)
        unassigned_exists = any(
            not _INLINE_ALPHA_SUB_MARKER_RE.match(ln)
            for ln in combined_zone.splitlines()
        ) and len(nonempty_inline) < len(cluster_qs)
        if len(nonempty_inline) >= 2 and not unassigned_exists:
            for cq in cluster_qs:
                if cq in nonempty_inline:
                    mapped_out[cq] = (nonempty_inline[cq][:3600], "question-heading")
                elif cq in inline_buckets and _is_stem_fragment_or_short((mapped_out.get(cq, ("", ""))[0] or ""), rubric_by_q[cq].questionStem if cq in rubric_by_q else ""):
                    mapped_out.pop(cq, None)
            return

        for cq in cluster_qs:
            if cq in nonempty_inline and len(nonempty_inline) >= 2 and cq != donor_qn:
                # Still provide full zone context if a sibling label was clipped so nothing is dropped
                pass
            existing = (mapped_out.get(cq, ("", ""))[0] or "").strip()
            if cq == donor_qn:
                src = donor_txt
            elif existing and not _is_stem_fragment_or_short(existing, rubric_by_q[cq].questionStem if cq in rubric_by_q else ""):
                src = existing
            else:
                src = f"{existing}\n{donor_txt}".strip() if (existing and len(existing) > 8 and existing not in donor_txt) else donor_txt
            header = (
                f"[Shared Question {main_q} Working Zone — grade ONLY steps/statements that answer Q{cq}; "
                f"ignore work belonging to sibling parts of Q{main_q}]:"
            )
            mapped_out[cq] = (f"{header}\n{src[:3300]}".strip(), "shared-main-question-zone")

    for main_q, sub_qs in by_main.items():
        if len(sub_qs) < 2:
            continue

        # Case A: Entire main question landed in a SINGLE multi-line sub-part (e.g. main-question page seed into 5(A),
        # or top-grouped stems leaving everything in 5(C)) while all sibling sub-parts are empty/stem-only.
        non_empty_subs: list[tuple[int, str, str]] = []
        for idx_s, qn_s in enumerate(sub_qs):
            t_s = (mapped_out.get(qn_s, ("", ""))[0] or "").strip()
            it_s = rubric_by_q.get(qn_s)
            if not _is_stem_fragment_or_short(t_s, it_s.questionStem if it_s else ""):
                non_empty_subs.append((idx_s, qn_s, t_s))
        if len(non_empty_subs) == 1:
            _only_idx, only_qn, only_txt = non_empty_subs[0]
            only_lines = [l for l in only_txt.splitlines() if l.strip()]
            if len(only_txt) >= 28 and len(only_lines) >= 2:
                _apply_cluster_redistribution(main_q, list(sub_qs), only_qn, only_txt)
                continue

        # Case B: Partition sub_qs into contiguous leading-empty -> donor clusters
        cluster_start = 0
        for idx, qn in enumerate(sub_qs):
            txt = (mapped_out.get(qn, ("", ""))[0] or "").strip()
            item = rubric_by_q.get(qn)
            stem_ref = item.questionStem if item else ""
            is_empty_or_stem = _is_stem_fragment_or_short(txt, stem_ref)
            if is_empty_or_stem:
                continue
            if len(txt) < 28:
                # Valid short answer (e.g. 'HDMI', '2^16', 'Interpreter') — keep strictly isolated!
                cluster_start = idx + 1
                continue

            cluster_qs = sub_qs[cluster_start : idx + 1]
            cluster_start = idx + 1
            if len(cluster_qs) >= 2:
                _apply_cluster_redistribution(main_q, cluster_qs, qn, txt)

        # Case C: Forward-share a multi-line donor into immediately following empty/unmapped sub-parts
        # (e.g. Q6(a) on Page 8 + Q6(b),(c),(d) on unheaded continuation Page 9 where cursive 'c)'/'d)' OCR'd as '(')
        idx_fwd = 0
        while idx_fwd < len(sub_qs) - 1:
            donor_q = sub_qs[idx_fwd]
            donor_raw = (mapped_out.get(donor_q, ("", ""))[0] or "").strip()
            donor_it = rubric_by_q.get(donor_q)
            if _is_stem_fragment_or_short(donor_raw, donor_it.questionStem if donor_it else ""):
                idx_fwd += 1
                continue
            donor_body_lines = [
                ln.strip()
                for ln in donor_raw.splitlines()
                if ln.strip() and not ln.strip().startswith("[Shared Question ")
            ]
            donor_body = "\n".join(donor_body_lines).strip()
            has_smudged_sub_marker = any(
                re.match(r"^\s*[\(\uff08][、.,\s]*[A-Za-z0-9\-+]", ln)
                for ln in donor_body_lines[1:]
            )
            if len(donor_body_lines) < 4 and len(donor_body) < 80 and not has_smudged_sub_marker:
                idx_fwd += 1
                continue
            trail_end = idx_fwd + 1
            while trail_end < len(sub_qs):
                tq = sub_qs[trail_end]
                t_txt = (mapped_out.get(tq, ("", ""))[0] or "").strip()
                t_it = rubric_by_q.get(tq)
                if _is_stem_fragment_or_short(t_txt, t_it.questionStem if t_it else ""):
                    trail_end += 1
                else:
                    break
            if trail_end > idx_fwd + 1:
                fwd_cluster = sub_qs[idx_fwd:trail_end]
                _apply_cluster_redistribution(main_q, fwd_cluster, donor_q, donor_body)
                idx_fwd = trail_end
            else:
                idx_fwd += 1


def map_student_answers_by_question(
    student_text: str,
    rubric: list[RubricItem],
    *,
    question_paper_text: str = "",
    strip_prompts: bool = True,
) -> dict[str, tuple[str, str]]:
    """Segment script by question headings and return only student answer slices below printed prompts."""
    mapped, _stems = map_student_answers_and_stems_by_question(
        student_text,
        rubric,
        question_paper_text=question_paper_text,
        strip_prompts=strip_prompts,
    )
    return mapped


def lookup_mapped_answer(
    mapped_answers: dict[str, tuple[str, str]],
    question_number: str,
) -> tuple[str, str]:
    if question_number in mapped_answers:
        return mapped_answers[question_number]
    norm_target = re.sub(r"[^a-z0-9]+", "", question_number.lower())
    for key, val in mapped_answers.items():
        if re.sub(r"[^a-z0-9]+", "", key.lower()) == norm_target:
            return val
    # Sub-question fallback: e.g., if rubric has "1(A)(I)" -> try "1(A)", then "1"
    sub_parent = re.match(r"^([0-9]+\([A-Z]\))", question_number.strip().upper())
    if sub_parent and sub_parent.group(1) in mapped_answers:
        return mapped_answers[sub_parent.group(1)]
    parent_match = re.match(r"^([0-9]+)", question_number.strip())
    if parent_match:
        parent = parent_match.group(1)
        if parent in mapped_answers:
            return mapped_answers[parent]
    return "", "unmapped"


def _join_limited_parts(parts: list[str], limit: int) -> str:
    joined: list[str] = []
    total = 0
    for part in parts:
        cleaned = part.strip()
        if not cleaned:
            continue
        if total + len(cleaned) > limit:
            remaining = max(0, limit - total)
            if remaining > 80:
                joined.append(cleaned[:remaining])
            break
        joined.append(cleaned)
        total += len(cleaned)
    return "\n\n".join(joined).strip()
