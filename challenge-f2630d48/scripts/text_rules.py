#!/usr/bin/env python3
"""Scientific Text Rules, Strict Language Mode Resolver & Atomic Semantic Line-Wrapper.

Addresses G04 core rubric dimensions:
1. Exact text, digits, units, and scientific symbols (Greek, +/-, exponents, chemical formulas, SI spacing).
2. Strict language version enforcement (`en` | `zh` | `bilingual`) with explicit defense against the
   Chinese-prompt trap (task.md line 55: never convert an English-target figure to Chinese merely because
   the prompt/instructions are written in Chinese, and never drop scientific modifiers to shorten text).
3. Atomic scientific tokenization & balanced multi-line wrapping so numbers, units, formulas, and statistical
   expressions are never split across line breaks.
"""
from __future__ import annotations

import re
from typing import Any

# Canonical language aliases
_EN_ALIASES = {
    "en", "eng", "english", "en-us", "en-gb", "en_us", "en_gb",
    "english_only", "en_only", "keep_english", "pure_english",
    "英文", "英文版", "纯英文", "保持英文", "保留英文", "仅英文", "仅输出英文", "英文图稿",
}
_ZH_ALIASES = {
    "zh", "cn", "zh-cn", "zh_cn", "zh-hans", "chinese",
    "chinese_only", "zh_only", "pure_chinese", "simplified_chinese",
    "中文", "中文版", "纯中文", "简体中文", "仅中文", "仅输出中文", "中文图稿",
}
_BI_ALIASES = {
    "bilingual", "zh-en", "en-zh", "zh_en", "en_zh", "zh+en", "en+zh",
    "zh/en", "en/zh", "dual", "dual_language", "both",
    "中英双语", "双语", "双语版", "中英对照", "中英文", "中英并列", "中英双语版",
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")

# Negation clauses that MUST be masked before scanning prose instructions for target language
_NEGATION_PATTERNS = [
    re.compile(
        r"(?:不要|不得|切勿|禁止|不能|无需|不必|勿|并非|不是)"
        r"[^。；;！!\n]{0,26}?"
        r"(?:改成|改为|翻译成|翻译为|译成|译为|转成|转为|切换为|输出|生成|使用|变成)?"
        r"[^。；;！!\n]{0,12}?"
        r"(?:中文版?|英文版?|中英双语|双语版?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:do\s+not|don't|never|must\s+not|should\s+not|without|no\s+need\s+to)"
        r"[^.;!\n]{0,40}?"
        r"(?:translate|convert|switch|change|render|output|generate)?"
        r"[^.;!\n]{0,20}?"
        r"(?:chinese|english|bilingual)",
        re.IGNORECASE,
    ),
    # Meta-phrases discussing prompt language or input glossary rather than target figure language
    re.compile(r"(?:提示词|题目|说明|提问|指令|输入|提供|给定)[^。；;\n]{0,14}?(?:使用中文|中文提问|中英对照表|双语对照表)"),
]

# Explicit positive prose directives for output language mode
_PROSE_DIRECTIVES: list[tuple[str, re.Pattern[str]]] = [
    (
        "bilingual",
        re.compile(
            r"(?:输出|制作|生成|改为|排版为|排成|目标语言(?:版本)?[为是：:\s]*|语言版本[为是：:\s]*|需要|要求)"
            r"[^。；;\n]{0,14}?(?:中英双语|双语版|双语图稿?|中英并列|中英文双语)"
            r"|\b(?:bilingual\s+(?:version|figure|edition|layout|labels?)|output\s+(?:in\s+)?bilingual|render\s+bilingual)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "en",
        re.compile(
            r"(?:保持英文|保留英文|维持英文|保持原英文|仅输出英文|只输出英文|输出英文版|英文版图稿|保持为英文|"
            r"修正后仍为英文|语言版本[为是：:\s]*英文|目标语言(?:版本)?[为是：:\s]*英文)"
            r"|\b(?:keep\s+(?:the\s+figure\s+)?(?:in\s+)?english|remain\s+in\s+english|english[- ]only\s+(?:version|figure)|"
            r"output\s+(?:only\s+)?in\s+english|target\s+language\s*[:=]\s*english)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "zh",
        re.compile(
            r"(?:改为中文|改成中文|替换为中文|译为中文|翻译为中文|中文化|仅输出中文|只输出中文|输出中文版|纯中文版|"
            r"语言版本[为是：:\s]*中文|目标语言(?:版本)?[为是：:\s]*中文)"
            r"|\b(?:chinese[- ]only\s+(?:version|figure)|translate\s+(?:labels?\s+)?(?:into|to)\s+chinese|"
            r"output\s+(?:only\s+)?in\s+chinese|target\s+language\s*[:=]\s*chinese)\b",
            re.IGNORECASE,
        ),
    ),
]


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def has_latin_words(text: str) -> bool:
    return bool(_LATIN_WORD_RE.search(text or ""))


def _normalize_lang_token(val: Any) -> tuple[str | None, str | None]:
    """Return (canonical_mode, bilingual_order_hint) from an explicit language field value."""
    if not isinstance(val, str) or not val.strip():
        return None, None
    raw = val.strip()
    low = raw.lower().strip()
    order_hint: str | None = None
    if low in ("en-zh", "en_zh", "en+zh", "en/zh") or "英上中下" in raw or "英文在前" in raw or "english_first" in low:
        order_hint = "en_first"
    elif low in ("zh-en", "zh_en", "zh+en", "zh/en") or "中上英下" in raw or "中文在前" in raw or "chinese_first" in low:
        order_hint = "zh_first"

    if low in _EN_ALIASES or raw in _EN_ALIASES:
        return "en", order_hint
    if low in _ZH_ALIASES or raw in _ZH_ALIASES:
        return "zh", order_hint
    if low in _BI_ALIASES or raw in _BI_ALIASES:
        return "bilingual", order_hint

    # Substring match on short explicit field values (< 32 chars, not full prose paragraphs)
    if len(raw) <= 32 and not any(neg in low or neg in raw for neg in ("not ", "no ", "non-", "without", "非", "不", "勿", "无")):
        if any(k in low for k in ("bilingual", "zh-en", "en-zh", "dual")) or "双语" in raw:
            return "bilingual", order_hint
        if ("english" in low or "英文" in raw) and "双语" not in raw and "chinese" not in low and "中文" not in raw:
            return "en", order_hint
        if ("chinese" in low or "中文" in raw) and "双语" not in raw and "english" not in low and "英文" not in raw:
            return "zh", order_hint
    return None, order_hint


def resolve_language_mode(case_data: dict[str, Any], task_md: str = "") -> dict[str, Any]:
    """Strictly determine target figure language mode (`en`, `zh`, or `bilingual`).

    Guarantees immunity against the Chinese-prompt trap: Chinese instructions asking to fix
    typos/symbols on an English figure stay `"en"` unless Chinese/bilingual output is explicitly requested.
    """
    bilingual_order = "zh_first"
    bilingual_layout = "stacked"  # "stacked" (zh\nen) or "inline" (zh (en))

    # Check explicit bilingual formatting preferences
    for container in (case_data, case_data.get("typography", {}), case_data.get("style", {}), case_data.get("requirements", {}), case_data.get("config", {})):
        if isinstance(container, dict):
            bo = str(container.get("bilingual_order", container.get("lang_order", ""))).lower()
            if bo in ("en_first", "en-zh", "en_above_zh", "english_first"):
                bilingual_order = "en_first"
            elif bo in ("zh_first", "zh-en", "zh_above_en", "chinese_first"):
                bilingual_order = "zh_first"
            bl = str(container.get("bilingual_layout", container.get("bilingual_format", ""))).lower()
            if bl in ("inline", "same_line", "single_line"):
                bilingual_layout = "inline"

    # Priority 1: Explicit structured language fields in case.json
    lang_keys = (
        "language_mode", "target_language", "output_language", "language_version",
        "target_lang", "output_lang", "lang_mode", "figure_language", "version", "language",
    )
    search_dicts = [
        case_data,
        case_data.get("task", {}),
        case_data.get("requirements", {}),
        case_data.get("config", {}),
        case_data.get("typography", {}),
        case_data.get("style", {}),
    ]
    for d in search_dicts:
        if not isinstance(d, dict):
            continue
        for k in lang_keys:
            if k in d:
                mode, oh = _normalize_lang_token(d[k])
                if oh:
                    bilingual_order = oh
                if mode:
                    return {
                        "language_mode": mode,
                        "bilingual_order": bilingual_order,
                        "bilingual_layout": bilingual_layout,
                        "resolution_source": f"case_json.{k}",
                    }

    # Priority 2: Negation-masked prose directive scan across case prompt fields & task.md
    # Note: Scan case-specific instructions FIRST before generic challenge task.md boilerplate!
    prose_sources: list[tuple[str, str]] = []
    for pk in ("prompt", "instruction", "instructions", "task_description", "description", "goal", "requirement"):
        v = case_data.get(pk)
        if isinstance(v, str) and v.strip():
            prose_sources.append((f"case_json.{pk}", v))
    if task_md and task_md.strip():
        prose_sources.append(("task_md", task_md))

    for src_name, raw_prose in prose_sources:
        # Skip generic G04 challenge statement boilerplate lines that mention all three modes together
        cleaned = raw_prose
        cleaned = re.sub(r"语言版本（中文、英文或双语）", "", cleaned)
        cleaned = re.sub(r"中文/英文/中英双语排版要求会随案例变化", "", cleaned)
        cleaned = re.sub(r"不能仅因为任务提示词使用中文提问，就擅自把要求保持英文的图稿改成中文", "", cleaned)
        for neg in _NEGATION_PATTERNS:
            cleaned = neg.sub(" [MASKED_NEGATION] ", cleaned)

        if "英上中下" in cleaned or "英文在上" in cleaned or re.search(r"english\s+above\s+chinese", cleaned, re.I):
            bilingual_order = "en_first"

        for mode, pat in _PROSE_DIRECTIVES:
            if pat.search(cleaned):
                return {
                    "language_mode": mode,
                    "bilingual_order": bilingual_order,
                    "bilingual_layout": bilingual_layout,
                    "resolution_source": f"directive:{src_name}",
                }

    # Priority 3: Data-driven inference from authoritative replacement entries (NEVER from prompt language!)
    # Having both `zh` and `en` columns in a reference glossary/row does NOT request bilingual conversion by itself:
    # if no language switch directive was given, preserve the original figure's dominant label language!
    items = extract_raw_label_entries(case_data)
    has_explicit_zh_field = False
    has_explicit_en_field = False
    single_target_cjk = 0
    single_target_en_only = 0
    single_target_dual = 0
    orig_cjk_count = 0
    orig_en_count = 0

    for it in items:
        orig_v = str(it.get("original_text") or it.get("wrong_text") or it.get("source_text") or "")
        if has_cjk(orig_v):
            orig_cjk_count += 1
        elif has_latin_words(orig_v):
            orig_en_count += 1
        if isinstance(it.get("zh") or it.get("text_zh") or it.get("chinese"), str):
            has_explicit_zh_field = True
        if isinstance(it.get("en") or it.get("text_en") or it.get("english"), str):
            has_explicit_en_field = True
        direct = (
            it.get("replacement_text")
            or it.get("correct_text")
            or it.get("expected_text")
            or it.get("target_text")
            or it.get("new_text")
            or it.get("corrected_text")
        )
        if isinstance(direct, str) and direct.strip():
            c_zh = has_cjk(direct)
            c_en = has_latin_words(direct)
            if c_zh and c_en and "\n" in direct:
                single_target_dual += 1
            elif c_zh:
                single_target_cjk += 1
            else:
                single_target_en_only += 1

    if single_target_dual > 0 and single_target_dual >= max(single_target_cjk, single_target_en_only):
        inferred = "bilingual"
    elif single_target_en_only > 0 and single_target_cjk == 0 and not has_explicit_zh_field:
        inferred = "en"
    elif single_target_cjk > 0 and single_target_en_only == 0 and not has_explicit_en_field:
        inferred = "zh"
    elif has_explicit_zh_field and not has_explicit_en_field:
        inferred = "zh"
    elif has_explicit_en_field and not has_explicit_zh_field:
        inferred = "en"
    elif orig_cjk_count > orig_en_count:
        inferred = "zh"
    else:
        # Default safe invariant: preserve original English without unsolicited translation or bilingual expansion
        inferred = "en"

    return {
        "language_mode": inferred,
        "bilingual_order": bilingual_order,
        "bilingual_layout": bilingual_layout,
        "resolution_source": "replacement_payload_inference",
    }


def extract_raw_label_entries(case_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect target label dictionaries across flexible case.json structures."""
    for key in (
        "labels", "target_labels", "replacements", "corrections",
        "annotations", "items", "text_edits", "edits", "label_mappings",
    ):
        val = case_data.get(key)
        if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
            return list(val)
        if isinstance(val, dict):
            # Dict mapping original_text -> replacement_text or dict spec
            out: list[dict[str, Any]] = []
            for idx, (orig, target) in enumerate(val.items(), start=1):
                if isinstance(target, dict):
                    entry = {"id": f"L{idx:02d}", "original_text": str(orig)}
                    entry.update(target)
                    out.append(entry)
                else:
                    out.append({"id": f"L{idx:02d}", "original_text": str(orig), "replacement_text": str(target)})
            if out:
                return out
    return []


def classify_table_column(header: str) -> str | None:
    """Classify CSV/Markdown column header using strict token boundaries (never matching `'en'` inside `'replacement'`)."""
    h = header.strip().lower()
    if not h:
        return None
    tokens = set(re.split(r"[^a-z0-9\u4e00-\u9fff]+", h))
    if h in ("id", "label_id", "svg_id") or "编号" in h or ("id" in tokens and "width" not in tokens):
        return "id"
    if h in ("x0", "y0", "x1", "y1"):
        return h
    if any(t in tokens for t in ("orig", "original", "original_text", "wrong", "wrong_text", "source", "source_text", "before", "current", "raw")) or any(w in h for w in ("原图", "原文", "原标签", "错字", "错误", "修改前")):
        return "original_text"
    if any(t in tokens for t in ("en", "eng", "english", "text_en", "en_text", "correct_en")) or "英文" in h or h == "英":
        return "en"
    if any(t in tokens for t in ("zh", "cn", "chinese", "text_zh", "zh_text", "correct_zh")) or "中文" in h or h == "中":
        return "zh"
    if any(t in tokens for t in ("replace", "replacement", "replacement_text", "correct", "corrected", "correct_text", "corrected_text", "expected", "expected_text", "target", "target_text", "after", "new", "new_text")) or any(w in h for w in ("正确", "修正", "替换", "目标", "核定", "修改后")):
        return "replacement_text"
    if any(t in tokens for t in ("loc", "location", "location_hint", "pos", "position", "object")) or any(w in h for w in ("位置", "对象", "区域")):
        return "location_hint"
    return None


def _split_md_row(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", inner)]


def extract_glossary_map(case_data: dict[str, Any], task_md: str = "") -> list[dict[str, Any]]:
    """Extract bilingual glossary / correction table from case.json or Markdown tables in task.md."""
    entries: list[dict[str, Any]] = []
    for gk in ("glossary", "bilingual_glossary", "bilingual_table", "term_mapping", "terminology", "translation_table"):
        gval = case_data.get(gk)
        if isinstance(gval, list):
            for row in gval:
                if isinstance(row, dict):
                    entries.append(row)
        elif isinstance(gval, dict):
            for k, v in gval.items():
                if isinstance(v, dict):
                    d = {"source": str(k)}
                    d.update(v)
                    entries.append(d)
                elif isinstance(v, str):
                    entries.append({"source": str(k), "target": v})

    # Parse Markdown tables in task_md if they look like correction/glossary tables
    if task_md:
        lines = [ln.strip() for ln in task_md.splitlines()]
        i = 0
        while i < len(lines) - 2:
            if lines[i].startswith("|") and lines[i + 1].startswith("|") and "---" in lines[i + 1]:
                headers = _split_md_row(lines[i])
                if any(h.strip() in ("项目", "统一技术约定") for h in headers):
                    i += 2
                    continue
                mapped_cols = [classify_table_column(h) for h in headers]
                i += 2
                while i < len(lines) and lines[i].startswith("|"):
                    cells = _split_md_row(lines[i])
                    if len(cells) == len(headers):
                        row_dict: dict[str, str] = {}
                        for col_role, c in zip(mapped_cols, cells):
                            if col_role and c:
                                row_dict[col_role] = c
                        if len(row_dict) >= 2:
                            entries.append(row_dict)
                    i += 1
                continue
            i += 1
    return entries


_SUBSCRIPT_MAP = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
_SUPERSCRIPT_MAP = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")


def normalize_explicit_markup(text: str) -> str:
    """Clean control characters while converting only unambiguous TeX-like sub/superscript markup if requested."""
    s = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u200b", "").replace("\ufeff", "")
    return s


def format_markup_symbols(text: str) -> str:
    """Optional helper for raw markup strings like `10^{-6}` or `Fe_{2}O_{3}` when explicit markup mode is active."""
    s = normalize_explicit_markup(text)
    s = re.sub(r"\^\{([0-9+\-=()]+)\}", lambda m: m.group(1).translate(_SUPERSCRIPT_MAP), s)
    s = re.sub(r"_\{([0-9+\-=()]+)\}", lambda m: m.group(1).translate(_SUBSCRIPT_MAP), s)
    s = s.replace("+-", "±").replace("\\pm", "±").replace("\\Delta", "Δ").replace("\\mu", "μ").replace("\\times", "×")
    return s


def compose_expected_label_text(
    entry: dict[str, Any],
    glossary: list[dict[str, Any]],
    lang_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Resolve the authoritative target text for a single label without dropping any scientific modifiers."""
    mode = lang_cfg["language_mode"]
    order = lang_cfg.get("bilingual_order", "zh_first")
    layout = lang_cfg.get("bilingual_layout", "stacked")

    orig = str(
        entry.get("original_text")
        or entry.get("wrong_text")
        or entry.get("source_text")
        or entry.get("current_text")
        or entry.get("before")
        or ""
    ).strip()

    zh = entry.get("zh") or entry.get("text_zh") or entry.get("chinese") or entry.get("zh_text") or entry.get("correct_zh")
    en = entry.get("en") or entry.get("text_en") or entry.get("english") or entry.get("en_text") or entry.get("correct_en")
    direct = (
        entry.get("expected_text")
        or entry.get("replacement_text")
        or entry.get("correct_text")
        or entry.get("corrected_text")
        or entry.get("target_text")
        or entry.get("new_text")
        or entry.get("after")
    )

    # Match against glossary by stable ID first, then exact case-sensitive text, then normalized text
    entry_id = str(entry.get("id") or entry.get("label_id") or entry.get("svg_id") or "").strip()
    if glossary and (not zh or not en or not direct):
        matched_g: dict[str, Any] | None = None
        if entry_id:
            for g in glossary:
                gid = str(g.get("id") or g.get("label_id") or "").strip()
                if gid and gid == entry_id:
                    matched_g = g
                    break
        if matched_g is None and orig:
            ws_orig = " ".join(orig.split())
            for case_fold in (False, True):
                target_key = ws_orig.lower() if case_fold else ws_orig
                for g in glossary:
                    keys_to_try = [
                        g.get("original_text"), g.get("source"), g.get("wrong_text"),
                        g.get("en"), g.get("zh"), g.get("term"),
                    ]
                    if any(
                        isinstance(k, str) and ((" ".join(k.split()).lower() if case_fold else " ".join(k.split())) == target_key)
                        for k in keys_to_try if k
                    ):
                        matched_g = g
                        break
                if matched_g is not None:
                    break
        if matched_g is not None:
            zh = zh or matched_g.get("zh") or matched_g.get("chinese") or matched_g.get("text_zh")
            en = en or matched_g.get("en") or matched_g.get("english") or matched_g.get("text_en")
            direct = direct or matched_g.get("replacement_text") or matched_g.get("target") or matched_g.get("correct_text")

    zh_s = normalize_explicit_markup(str(zh).strip()) if isinstance(zh, str) and zh.strip() else ""
    en_s = normalize_explicit_markup(str(en).strip()) if isinstance(en, str) and en.strip() else ""
    direct_s = normalize_explicit_markup(str(direct).strip()) if isinstance(direct, str) and direct.strip() else ""

    if entry.get("normalize_markup") is True:
        zh_s = format_markup_symbols(zh_s) if zh_s else ""
        en_s = format_markup_symbols(en_s) if en_s else ""
        direct_s = format_markup_symbols(direct_s) if direct_s else ""

    primary_line = ""
    secondary_line = ""
    resolution_ok = True
    resolution_issue: str | None = None

    if mode == "en":
        if en_s:
            expected = en_s
        elif direct_s and not has_cjk(direct_s):
            expected = direct_s
        else:
            expected = direct_s or orig
            if has_cjk(expected) or not direct_s:
                resolution_ok = False
                resolution_issue = "missing_english_target_text"
        primary_line = expected
    elif mode == "zh":
        if zh_s:
            expected = zh_s
        elif direct_s and (has_cjk(direct_s) or not has_latin_words(direct_s)):
            expected = direct_s
        else:
            expected = direct_s or orig
            if has_latin_words(expected) and not has_cjk(expected):
                resolution_ok = False
                resolution_issue = "missing_chinese_target_text"
            elif not direct_s:
                resolution_ok = False
                resolution_issue = "missing_replacement_text"
        primary_line = expected
    else:  # bilingual
        if zh_s and en_s:
            first, second = (zh_s, en_s) if order == "zh_first" else (en_s, zh_s)
            if layout == "inline":
                expected = f"{first} ({second})"
                primary_line = expected
                secondary_line = ""
            else:
                expected = f"{first}\n{second}"
                primary_line, secondary_line = first, second
        elif direct_s:
            expected = direct_s
            if "\n" in direct_s and layout != "inline":
                parts = [p.strip() for p in direct_s.splitlines() if p.strip()]
                primary_line = parts[0] if parts else direct_s
                secondary_line = "\n".join(parts[1:]) if len(parts) > 1 else ""
            else:
                primary_line = direct_s
            if not (has_cjk(direct_s) and has_latin_words(direct_s)) and (has_cjk(direct_s) or has_latin_words(direct_s)):
                resolution_ok = False
                resolution_issue = "incomplete_bilingual_pair"
        elif zh_s or en_s:
            cand = zh_s or en_s
            expected = cand
            primary_line = cand
            # Pure numeric/symbol/formula tokens need no dual translation; prose words do
            if has_cjk(cand) or has_latin_words(cand):
                resolution_ok = False
                resolution_issue = "incomplete_bilingual_pair"
        else:
            expected = orig
            primary_line = expected
            resolution_ok = False
            resolution_issue = "missing_bilingual_target_text"

    return {
        "original_text": orig,
        "expected_text": expected,
        "primary_text": primary_line,
        "secondary_text": secondary_line,
        "zh_component": zh_s,
        "en_component": en_s,
        "language_mode": mode,
        "bilingual_layout": layout,
        "resolution_ok": resolution_ok,
        "resolution_issue": resolution_issue,
    }


def audit_scientific_accuracy(original_text: str, expected_text: str, actual_rendered_text: str) -> dict[str, Any]:
    """Verify exact text, numbers, units, and scientific symbols between expected and rendered strings."""
    def _canonical_join(s: str) -> str:
        # Collapse line-wrap breaks while keeping token boundaries intact
        lines = [ln.strip() for ln in s.replace("\r\n", "\n").split("\n") if ln.strip()]
        if not lines:
            return ""
        acc = lines[0]
        for nxt in lines[1:]:
            if acc and nxt and (
                (acc[-1].isascii() and acc[-1].isalnum() and nxt[0].isascii() and nxt[0].isalnum())
                or (acc[-1] in ",;:)" and nxt[0].isascii())
            ):
                acc += " " + nxt
            elif acc.endswith("-"):
                acc += nxt
            else:
                # Check if original expected had space or newline between these segments
                acc += " " + nxt
        return re.sub(r"\s+", " ", acc).strip()

    exp_flat_nospace = re.sub(r"\s+", "", expected_text)
    act_flat_nospace = re.sub(r"\s+", "", actual_rendered_text)

    # Check both non-whitespace character sequence AND intra-line unit/operator spacing preservation
    # (inserting a newline at an existing space or CJK break is legal; deleting a required space inside a line like `80 °C` -> `80°C` is NOT!)
    exp_space_norm = re.sub(r"\s+", " ", expected_text).strip()
    act_lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in actual_rendered_text.replace("\r\n", "\n").split("\n") if ln.strip()]
    spacing_ok = True
    pos_cursor = 0
    for ln in act_lines:
        # Every rendered line's internal spacing must appear verbatim as a contiguous substring of exp_space_norm
        idx_found = exp_space_norm.find(ln, pos_cursor)
        if idx_found == -1:
            spacing_ok = False
            break
        pos_cursor = idx_found + len(ln)

    exact_chars_match = (exp_flat_nospace == act_flat_nospace) and spacing_ok

    # Extract scientific symbols & numeric tokens to report explicitly
    sci_symbols_found = sorted(set(re.findall(r"[μΔαβγδλσωΩ±×÷≤≥≈≠°℃→⇌−₀-₉₊₋⁰-⁹⁺⁻]", actual_rendered_text)))
    numbers_expected = re.findall(r"[+-−]?\d+(?:\.\d+)?", expected_text)
    numbers_actual = re.findall(r"[+-−]?\d+(?:\.\d+)?", actual_rendered_text)
    numbers_match = (numbers_expected == numbers_actual)

    return {
        "exact_char_sequence_match": exact_chars_match,
        "numbers_match": numbers_match,
        "numbers_expected": numbers_expected,
        "numbers_actual": numbers_actual,
        "scientific_symbols_verified": sci_symbols_found,
        "modifiers_preserved": exact_chars_match and len(act_flat_nospace) >= len(exp_flat_nospace),
        "canonical_expected": _canonical_join(expected_text),
        "canonical_actual": _canonical_join(actual_rendered_text),
    }


# Compound SI unit expression (e.g. `mol·L⁻¹·s⁻¹`, `μmol/g/h`, `°C`, `kJ·mol⁻¹`, `wt%`)
_COMPOUND_UNIT_EXPR = (
    r"(?:%|‰|°C|℃|wt%|at%|mol%|"
    r"(?:[μmckndpMGT]?[A-Za-zΩ°]+(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)?)(?:[·/](?:[μmckndpMGT]?[A-Za-zΩ°]+(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)?))*)"
)

# Atomic scientific patterns that MUST NEVER be broken across lines
_ATOMIC_PATTERNS = [
    # Full thermodynamic/statistical equation or inequality with optional unit: `ΔG° = -24.5 ± 0.8 kJ·mol⁻¹`, `p < 0.01`
    re.compile(
        r"(?:[pPnNRr]|R²|k_eff|Δ[A-Za-z°₀-₉⁰-⁹]*)\s*[≤≥<>≈=]\s*"
        r"[+\-−]?\d+(?:\.\d+)?(?:\s*±\s*\d+(?:\.\d+)?)?"
        r"(?:\s*[×xX]\s*10(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+|\^\{?[+\-−]?\d+\}?))?"
        rf"(?:\s*{_COMPOUND_UNIT_EXPR})?"
    ),
    # Number +/- tolerance + optional scientific notation + compound SI unit
    re.compile(
        r"[+\-−]?\d+(?:\.\d+)?(?:\s*±\s*\d+(?:\.\d+)?)?"
        r"(?:\s*[×xX]\s*10(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+|\^\{?[+\-−]?\d+\}?))?"
        rf"(?:\s*{_COMPOUND_UNIT_EXPR})?"
    ),
    # Chemical formulas & scientific tokens with subscripts/superscripts
    re.compile(r"[A-Z][a-z]?(?:[₀-₉⁰-⁹⁺⁻]+|[A-Z][a-z]?[₀-₉⁰-⁹⁺⁻]*)+(?:/[A-Za-z0-9₀-₉⁰-⁹-]+)?"),
    # Short parenthetical units/conditions
    re.compile(r"\([^()\n]{1,18}\)|（[^（）\n]{1,12}）"),
    # Standard ASCII words / hyphenated compounds / units with inverse exponents
    re.compile(r"[A-Za-z0-9ΔμΩα-ωΑ-Ω°±×·/⁻⁺−₀-₉⁰-⁹_-]+"),
]

_CJK_CLOSING_PUNCT = set("，。、；：！？）》】」』”’%‰℃°)]},.;:!?")
_CJK_OPENING_PUNCT = set("（《【「『“‘([{")


def tokenize_scientific_line(line: str) -> list[str]:
    """Split a single line into atomic break-safe tokens while preserving 100% of characters."""
    if not line:
        return []
    tokens: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if line[i].isspace():
            j = i
            while j < n and line[j].isspace():
                j += 1
            tokens.append(" ")
            i = j
            continue

        best_end = -1
        for pat in _ATOMIC_PATTERNS:
            m = pat.match(line, i)
            if m and m.end() > i:
                if m.end() > best_end:
                    best_end = m.end()

        if best_end > i:
            tok = line[i:best_end]
            i = best_end
            # Attach trailing closing punctuation directly to token
            while i < n and line[i] in _CJK_CLOSING_PUNCT:
                tok += line[i]
                i += 1
            tokens.append(tok)
        else:
            # Single CJK character or symbol, attaching opening/closing kinsoku neighbors
            tok = line[i]
            i += 1
            while tok[-1] in _CJK_OPENING_PUNCT and i < n and not line[i].isspace():
                tok += line[i]
                i += 1
            while i < n and line[i] in _CJK_CLOSING_PUNCT:
                tok += line[i]
                i += 1
            tokens.append(tok)

    return tokens


def wrap_scientific_single_paragraph(
    text: str,
    max_width_px: float,
    measure_fn: Any,
    max_lines: int = 4,
) -> list[str]:
    """Wrap a paragraph into balanced lines <= max_width_px without splitting atomic scientific tokens."""
    text = text.strip()
    if not text:
        return []
    if measure_fn(text) <= max_width_px or max_lines <= 1:
        return [text]

    raw_tokens = tokenize_scientific_line(text)
    # Build (piece, needs_leading_space_if_not_first) items
    pieces: list[tuple[str, bool]] = []
    pending_space = False
    for tok in raw_tokens:
        if tok == " ":
            pending_space = True
        else:
            pieces.append((tok, pending_space))
            pending_space = False

    if len(pieces) <= 1:
        return [text]

    m = len(pieces)

    def _segment_str(start: int, end: int) -> str:
        buf = [pieces[start][0]]
        for idx in range(start + 1, end):
            buf.append((" " if pieces[idx][1] else "") + pieces[idx][0])
        return "".join(buf)

    # Dynamic programming for balanced line widths (minimizes max width overflow + line raggedness)
    INF = 1e18
    memo: dict[tuple[int, int], tuple[float, list[str]]] = {}

    def _solve(pos: int, lines_left: int) -> tuple[float, list[str]]:
        if pos >= m:
            return 0.0, []
        state = (pos, lines_left)
        if state in memo:
            return memo[state]
        if lines_left == 1:
            seg = _segment_str(pos, m)
            w = measure_fn(seg)
            overflow = max(0.0, w - max_width_px)
            cost = (overflow * 500.0) ** 2 + (max_width_px - min(w, max_width_px)) ** 2 * 0.15
            res = (cost, [seg])
            memo[state] = res
            return res

        best_cost = INF
        best_lines: list[str] = []
        for nxt in range(pos + 1, m + 1):
            seg = _segment_str(pos, nxt)
            w = measure_fn(seg)
            overflow = max(0.0, w - max_width_px)
            # Prune wildly overflowing prefixes once we already have at least 1 piece
            if nxt > pos + 1 and overflow > max_width_px * 0.35:
                break
            line_penalty = (overflow * 500.0) ** 2 + (max_width_px - min(w, max_width_px)) ** 2 + 120.0
            rem_cost, rem_lines = _solve(nxt, lines_left - 1)
            total = line_penalty + rem_cost
            if total < best_cost:
                best_cost = total
                best_lines = [seg] + rem_lines

        res = (best_cost, best_lines)
        memo[state] = res
        return res

    _, wrapped = _solve(0, max_lines)
    # Integrity assert: zero characters lost!
    if re.sub(r"\s+", "", "".join(wrapped)) != re.sub(r"\s+", "", text):
        return [text]
    return wrapped


def wrap_label_lines(
    composed: dict[str, Any],
    max_width_px: float,
    measure_primary_fn: Any,
    measure_secondary_fn: Any | None = None,
    max_lines_per_lang: int = 3,
) -> list[dict[str, Any]]:
    """Produce structured line specs `[{'text': str, 'role': 'primary'|'secondary'}]` for rendering."""
    measure_sec = measure_secondary_fn or measure_primary_fn
    out: list[dict[str, Any]] = []

    if composed["language_mode"] == "bilingual" and composed.get("secondary_text"):
        for raw_ln in composed["primary_text"].split("\n"):
            for wln in wrap_scientific_single_paragraph(raw_ln, max_width_px, measure_primary_fn, max_lines=max_lines_per_lang):
                out.append({"text": wln, "role": "primary"})
        for raw_ln in composed["secondary_text"].split("\n"):
            for wln in wrap_scientific_single_paragraph(raw_ln, max_width_px, measure_sec, max_lines=max_lines_per_lang):
                out.append({"text": wln, "role": "secondary"})
    else:
        for idx, raw_ln in enumerate(composed["expected_text"].split("\n")):
            role = "primary" if idx == 0 or composed["language_mode"] != "bilingual" else "secondary"
            m_fn = measure_primary_fn if role == "primary" else measure_sec
            for wln in wrap_scientific_single_paragraph(raw_ln, max_width_px, m_fn, max_lines=max_lines_per_lang + 1):
                out.append({"text": wln, "role": role})
    return out
