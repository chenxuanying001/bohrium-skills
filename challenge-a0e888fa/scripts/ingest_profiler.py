#!/usr/bin/env python3
"""Read-Only Multi-Format Scientific Data Ingestor, Unified Table Inventory & Workorder Compiler (v3.0).

Aligned with Organizer Concrete Cleaning Revision 2 & Round-3 Audit Hardening:
- Never modifies or overwrites source files (records & re-verifies SHA-256 hashes).
- Preserves ONE unified inventory of parsed tables across CSV/TSV/TXT/MD/HTML/JSON/JSONL/YAML/XLSX/SQLite,
  keyed by source-relative path + sheet/table identity with unambiguous legacy alias resolution.
- Emits suggested table roles (`analytical_measurement`, `candidate_lookup_dimension`, `rule_dictionary`,
  `rule_unit_conversions`, `rule_workorder_kv`) with explicit `role_reasons` — never silently dropping
  measurement sheets inside `metadata.xlsx` or long-format `metric, unit, value` observation tables.
- Format-fidelity loaders:
  * CSV/TSV/TXT/MD: prefers `\t` for `.tsv`, fixes width from header row, pads trailing short blanks,
    quarantines extra-column ragged records with physical line span, extracts all TXT Markdown tables,
    and routes prose-only `.txt` to workorder parsing instead of 1-column data tables.
  * XLSX: inspects both formula and cached-value workbooks to distinguish uncached formulas from blanks
    and preserve fixed display decimals (`0.00` -> `1.20`) alongside raw stored metadata.
  * JSON/JSONL: distinguishes missing object keys from explicit `null` and quarantines non-list grid rows.
  * SQLite: uses `PRAGMA table_xinfo` + explicit quoted column projection and unshadowed rowid/PK locators.
- Slot-aware case path discovery (zero false-positive missing-file errors on descriptor metadata) and
  full-fidelity workorder/dictionary rule compilation with per-instruction resolution tracking.
"""
from __future__ import annotations

import csv
import hashlib
import html.parser
import io
import json
import re
import sqlite3
import urllib.parse
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

# Common single-byte Latin-1 scientific symbols often injected into otherwise UTF-8 lab exports
LATIN1_SCI_BYTES: dict[int, str] = {
    0xB0: "°",
    0xB1: "±",
    0xB2: "²",
    0xB3: "³",
    0xB5: "µ",
    0xB7: "·",
    0xD7: "×",
    0xF7: "÷",
}

# Known UTF-8 -> CP1252/Latin-1 double-encoded mojibake sequences in scientific tables
MOJIBAKE_DIRECT_MAP: tuple[tuple[str, str], ...] = (
    ("Î¼", "μ"),
    ("Âµ", "µ"),
    ("Â±", "±"),
    ("Â°C", "°C"),
    ("Â°", "°"),
    ("Ã—", "×"),
    ("Ã·", "÷"),
    ("âˆ’", "−"),
    ("â€“", "–"),
    ("â€”", "—"),
    ("â‰¤", "≤"),
    ("â‰¥", "≥"),
    ("â‰ˆ", "≈"),
    ("â„ƒ", "℃"),
    ("â€°", "‰"),
    ("Î±", "α"),
    ("Î²", "β"),
    ("Î³", "γ"),
    ("Î´", "δ"),
    ("Î”", "Δ"),
    ("Î©", "Ω"),
    ("Â²", "²"),
    ("Â³", "³"),
    ("Â·", "·"),
)

INVISIBLE_CHARS_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060\u00ad]")
SPECIAL_SPACES_RE = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f\u3000]")

FULLWIDTH_TRANSLATION = str.maketrans(
    {
        "０": "0",
        "１": "1",
        "２": "2",
        "３": "3",
        "４": "4",
        "５": "5",
        "６": "6",
        "７": "7",
        "８": "8",
        "９": "9",
        "．": ".",
        "，": ",",
        "；": ";",
        "：": ":",
        "＋": "+",
        "－": "-",
        "％": "%",
        "（": "(",
        "）": ")",
        "［": "[",
        "］": "]",
        "＜": "<",
        "＞": ">",
        "＝": "=",
        "／": "/",
    }
)

DEFAULT_MISSING_TOKENS: set[str] = {
    "",
    "na",
    "n/a",
    "#n/a",
    "#na",
    "null",
    "none",
    "nan",
    "nil",
    "missing",
    "not available",
    "unavailable",
    "—",
    "–",
    "--",
    "---",
    "-999",
    "-999.0",
    "-999.00",
    "-9999",
    "-9999.0",
    "-99999",
    "缺失",
    "无数据",
    "未录入",
}

IDENTIFIER_MISSING_TOKENS: set[str] = {
    "",
    "n/a",
    "#n/a",
    "#na",
    "null",
    "none",
    "nan",
    "missing",
    "not available",
    "—",
    "--",
    "---",
    "缺失",
    "无数据",
    "未录入",
}

DEFAULT_NOT_DETECTED_TOKENS: set[str] = {
    "nd",
    "n.d.",
    "n.d",
    "not detected",
    "undetected",
    "non-detect",
    "non-detected",
    "未检出",
    "未检测",
    "未测出",
}

DEFAULT_BDL_SYMBOLIC_MAP: dict[str, str] = {
    "bdl": "<",
    "blq": "<",
    "bql": "<",
    "<lod": "<",
    "<loq": "<",
    "<dl": "<",
    "<ql": "<",
    "<=lod": "<=",
    "<=loq": "<=",
    "≤lod": "<=",
    "≤loq": "<=",
    "below detection limit": "<",
    "below limit of detection": "<",
    "below quantification limit": "<",
    "低于检出限": "<",
    "低于定量限": "<",
}

DEFAULT_AQL_SYMBOLIC_MAP: dict[str, str] = {
    "aql": ">",
    ">uloq": ">",
    ">loq": ">",
    ">dl": ">",
    ">ql": ">",
    ">=uloq": ">=",
    ">=loq": ">=",
    "≥uloq": ">=",
    "≥loq": ">=",
    "above quantification limit": ">",
    "above upper limit of quantification": ">",
    "高于定量限": ">",
    "超定量上限": ">",
}

SUMMARY_ROW_KEYWORDS: set[str] = {
    "total",
    "totals",
    "subtotal",
    "sub-total",
    "grand total",
    "overall",
    "sum",
    "all samples",
    "all groups",
    "合计",
    "总计",
    "小计",
    "汇总",
    "总和",
}

POSITIVE_UNIT_TOKEN_RE = re.compile(
    r"^(?:%|‰|ppm|ppb|wt%|mg/L|μg/mL|µg/mL|ug/mL|μg/L|µg/L|ug/L|ng/L|ng/mL|g/L|kg/m3|g/m3|g/cm3|"
    r"mol/L|mmol/L|μmol/L|µmol/L|umol/L|nmol/L|M|mM|uM|μM|mg/kg|μg/g|µg/g|ug/g|g/kg|ng/g|g/mol|kg/mol|mg/mol|Da|"
    r"K|°C|℃|°F|Pa|hPa|kPa|MPa|GPa|bar|mbar|atm|mmHg|Torr|psi|kg|g|mg|μg|µg|ug|ng|"
    r"m3|m³|L|dL|mL|μL|µL|cm3|cm³|km|m|cm|mm|μm|µm|nm|d|h|hr|min|s|ms|J|kJ|MJ|mJ|cal|kcal|"
    r"mg\s*L(?:-1|\^-1|⁻¹)|mg·L(?:-1|⁻¹)|μg\s*L(?:-1|⁻¹)|mmol\s*L(?:-1|⁻¹)|mg\s*kg(?:-1|⁻¹))$",
    re.IGNORECASE,
)

UNIT_TAIL_PATTERN = r"[A-Za-zμµ°℃%/0-9·\-^⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹\s]*?"
NUM_LEXEME_PART = r"[+-]?(?:\d[\d.,]*|\.\d+)(?:[eE][+-]?\d+)?"
UNSIGNED_NUM_LEXEME_PART = r"(?:\d[\d.,]*|\.\d+)(?:[eE][+-]?\d+)?"

CENSOR_BOUND_RE = re.compile(
    rf"^\s*(<=|>=|<|>|≤|≥)\s*({NUM_LEXEME_PART})\s*({UNIT_TAIL_PATTERN})\s*$"
)
UNCERTAINTY_NUM_RE = re.compile(
    rf"^\s*({NUM_LEXEME_PART})\s*(?:±|\+/-|\+-)\s*({UNSIGNED_NUM_LEXEME_PART})\s*({UNIT_TAIL_PATTERN})\s*$"
)
# Require at least one superscript digit after optional superscript sign so '1 × 10^⁻' never produces '1e-'!
SCI_X10_RE = re.compile(
    rf"^\s*([+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+))\s*[×xX\*]\s*10\s*(?:\^\s*([+-]?\d+)|([⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))\s*({UNIT_TAIL_PATTERN})\s*$"
)
EMBEDDED_UNIT_NUM_RE = re.compile(
    rf"^\s*({NUM_LEXEME_PART})\s*"
    r"([%‰]|(?:[A-Za-zμµ°℃][A-Za-z0-9μµ°℃²³⁻⁺⁰¹⁴⁵⁶⁷⁸⁹]*(?:(?:/|\s+|\s*·\s*)[A-Za-z0-9μµ°℃²³⁻⁺⁰¹⁴⁵⁶⁷⁸⁹\-^]+|\s*\^[+-]?\d+)*))\s*$"
)
UNICODE_SPACE_GROUP_RE = re.compile(r"(?<=\d)[\u00a0\u202f\u2009](?=\d{3}(?!\d))")
SUPERSCRIPT_DIGIT_MAP = str.maketrans(
    {"⁻": "-", "⁺": "+", "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9"}
)

BOOL_TRUE_STRINGS = {"true", "1", "yes", "y", "on", "是", "启用", "允许", "真"}
BOOL_FALSE_STRINGS = {"false", "0", "no", "n", "off", "否", "禁用", "禁止", "假"}
BOOL_EMPTY_STRINGS = {"", "-", "—", "–", "na", "n/a", "null", "none", "无"}

WORKORDER_BOOL_DEFAULTS: dict[str, bool] = {
    "normalize_pk_delimiters": True,
    "merge_complementary_duplicates": False,
    "allow_full_row_dedup_without_pk": False,
    "emit_companion_status_columns": True,
    "emit_companion_status_columns_in_main_csv": False,
    "allow_aqueous_ppm": False,
    "repair_float_artifacts": False,
    "render_stratum_plot": False,
}


def parse_bool_strict(val: Any, default: bool = False) -> tuple[bool, str | None]:
    """Strictly parse boolean token, preserving `default` on blank/null and returning an error on invalid tokens."""
    if val is None:
        return default, None
    if isinstance(val, bool):
        return val, None
    if isinstance(val, int):
        if val in (0, 1):
            return bool(val), None
        return default, f"invalid_boolean_integer:{val!r}"
    if isinstance(val, float):
        if val in (0.0, 1.0):
            return val == 1.0, None
        return default, f"invalid_boolean_float:{val!r}"
    if isinstance(val, str):
        s = val.strip().lower()
        if s in BOOL_EMPTY_STRINGS:
            return default, None
        if s in BOOL_TRUE_STRINGS:
            return True, None
        if s in BOOL_FALSE_STRINGS:
            return False, None
        return default, f"invalid_boolean_token:{val!r}"
    return default, f"invalid_boolean_type:{type(val).__name__}"


def parse_bool_token(val: Any, default: bool = False) -> bool:
    """Explicitly parse booleans from JSON/YAML/CSV/Markdown strings without `bool('false') == True` bug."""
    parsed, _ = parse_bool_strict(val, default=default)
    return parsed


def _split_delimited_list_preserving_parens_with_diag(raw_str: str) -> tuple[list[str], list[str]]:
    """Split delimited list strings on `|`, `;`, `、`, newline, or commas OUTSIDE `(...)`/`[...]`.

    - Never splits on `/` (preserving unit-bearing headers like `Cu (mg/L)`).
    - Never enters quote mode on intra-word apostrophes like `O'Brien, Cu (mg/L)`.
    - Emits explicit diagnostics on unmatched opening quotes or unbalanced brackets/parentheses.
    """
    out: list[str] = []
    diags: list[str] = []
    buf: list[str] = []
    stack: list[str] = []
    in_quote: str | None = None
    n = len(raw_str)

    for idx, ch in enumerate(raw_str):
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
            continue

        if ch in ('"', "'"):
            at_token_start = not "".join(buf).strip()
            if at_token_start:
                has_closing = raw_str.find(ch, idx + 1) != -1
                if has_closing:
                    in_quote = ch
                    continue
                diags.append(f"unmatched_quote:{ch} at pos {idx}")
            buf.append(ch)
            continue

        if ch in ("(", "["):
            stack.append(")" if ch == "(" else "]")
            buf.append(ch)
            continue

        if ch in (")", "]"):
            if stack and stack[-1] == ch:
                stack.pop()
            else:
                diags.append(f"unbalanced_closing_bracket:{ch} at pos {idx}")
            buf.append(ch)
            continue

        if not stack and ch in ("|", ";", "、", "\n", ","):
            tok = "".join(buf).strip()
            if tok:
                out.append(tok)
            buf = []
        else:
            buf.append(ch)

    if stack:
        diags.append(f"unclosed_brackets_remaining:{''.join(stack)}")

    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out, diags


def _split_delimited_list_preserving_parens(raw_str: str) -> list[str]:
    out, _ = _split_delimited_list_preserving_parens_with_diag(raw_str)
    return out


def parse_list_tokens_with_diag(raw_val: Any) -> tuple[list[str], list[str]]:
    if raw_val is None:
        return [], []
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if not s or s.lower() in {"-", "—", "–", "none", "null"}:
            return [], []
        if s.startswith("[") and s.endswith("]"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()], []
            except Exception:
                pass
        return _split_delimited_list_preserving_parens_with_diag(s)
    if isinstance(raw_val, (list, tuple, set)):
        return [str(x).strip() for x in raw_val if x is not None and str(x).strip()], []
    return ([str(raw_val).strip()], []) if str(raw_val).strip() else ([], [])


def parse_list_tokens(raw_val: Any) -> list[str]:
    """Convert list/tuple/set or delimited string into list of string tokens without splitting strings into chars."""
    tokens, _ = parse_list_tokens_with_diag(raw_val)
    return tokens


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def repair_mojibake_string(text: str) -> tuple[str, list[str]]:
    """Deterministically repair reversible UTF-8-via-Latin1/CP1252 mojibake without false positives."""
    if not text:
        return text, []
    repairs: list[str] = []
    cur = text

    if any("\u0080" <= ch <= "\u00ff" for ch in cur):
        for enc in ("cp1252", "latin-1"):
            try:
                raw_b = cur.encode(enc)
                cand = raw_b.decode("utf-8")
                if cand != cur and "\ufffd" not in cand:
                    orig_noise = sum(1 for c in cur if "\u00c0" <= c <= "\u00ff")
                    cand_noise = sum(1 for c in cand if "\u00c0" <= c <= "\u00ff")
                    has_good = any(
                        ("\u4e00" <= c <= "\u9fff") or (c in "μµ±°×÷−–—≤≥≈℃‰αβγδΔΩ²³·")
                        for c in cand
                    )
                    if has_good and cand_noise < orig_noise:
                        repairs.append(f"utf8_from_{enc}")
                        cur = cand
                        break
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue

    for bad, good in MOJIBAKE_DIRECT_MAP:
        if bad in cur:
            cur = cur.replace(bad, good)
            repairs.append(f"token:{bad}->{good}")

    return cur, repairs


def _try_hybrid_utf8_sci_bytes(raw: bytes) -> str | None:
    """Handle files that are valid UTF-8 except for isolated single-byte Latin-1 scientific symbols."""
    out_parts: list[str] = []
    i = 0
    n = len(raw)
    sci_hits = 0
    while i < n:
        b = raw[i]
        if b < 0x80:
            out_parts.append(chr(b))
            i += 1
            continue
        decoded_char: str | None = None
        for width in (2, 3, 4):
            if i + width <= n:
                try:
                    ch = raw[i : i + width].decode("utf-8")
                    if len(ch) == 1:
                        decoded_char = ch
                        i += width
                        break
                except UnicodeDecodeError:
                    continue
        if decoded_char is not None:
            out_parts.append(decoded_char)
        elif b in LATIN1_SCI_BYTES:
            out_parts.append(LATIN1_SCI_BYTES[b])
            sci_hits += 1
            i += 1
        else:
            return None
    return "".join(out_parts) if sci_hits > 0 else None


def decode_bytes_with_provenance(raw: bytes, explicit_encoding: str | None = None) -> dict[str, Any]:
    """Decode raw file bytes honoring explicit encoding first, then BOM, UTF-8, hybrid sci-bytes, GB18030, CP1252."""
    faults: list[str] = []
    if explicit_encoding:
        text = raw.decode(explicit_encoding, errors="replace")
        rep = text.count("\ufffd")
        if rep > 0:
            faults.append(f"explicit_{explicit_encoding}_replacements_x{rep}")
        return {"text": text, "encoding": explicit_encoding, "faults": faults, "unrecoverable_replacements": rep}

    if raw.startswith(b"\xef\xbb\xbf"):
        faults.append("utf8_bom_present")
        try:
            text = raw.decode("utf-8-sig")
            return {"text": text, "encoding": "utf-8-sig", "faults": faults, "unrecoverable_replacements": 0}
        except UnicodeDecodeError:
            pass
    if raw.startswith(b"\xff\xfe"):
        faults.append("utf16_le_bom")
        text = raw.decode("utf-16-le", errors="replace")
        rep = text.count("\ufffd")
        return {"text": text, "encoding": "utf-16-le", "faults": faults, "unrecoverable_replacements": rep}
    if raw.startswith(b"\xfe\xff"):
        faults.append("utf16_be_bom")
        text = raw.decode("utf-16-be", errors="replace")
        rep = text.count("\ufffd")
        return {"text": text, "encoding": "utf-16-be", "faults": faults, "unrecoverable_replacements": rep}

    try:
        text = raw.decode("utf-8")
        rep = text.count("\ufffd")
        if rep > 0:
            faults.append(f"embedded_replacement_char_x{rep}")
        return {"text": text, "encoding": "utf-8", "faults": faults, "unrecoverable_replacements": rep}
    except UnicodeDecodeError:
        pass

    hybrid = _try_hybrid_utf8_sci_bytes(raw)
    if hybrid is not None:
        faults.append("hybrid_utf8_with_latin1_scientific_bytes")
        return {"text": hybrid, "encoding": "utf-8+latin1-sci", "faults": faults, "unrecoverable_replacements": 0}

    try:
        gb_text = raw.decode("gb18030")
        pua_count = sum(1 for c in gb_text if "\ue000" <= c <= "\uf8ff")
        cjk_count = sum(1 for c in gb_text if "\u4e00" <= c <= "\u9fff")
        if pua_count == 0 and cjk_count > 0:
            faults.append("non_utf8_gb18030_encoded")
            return {"text": gb_text, "encoding": "gb18030", "faults": faults, "unrecoverable_replacements": 0}
    except UnicodeDecodeError:
        pass

    for enc in ("cp1252", "big5", "gb18030", "latin-1"):
        try:
            t = raw.decode(enc)
            if any(ord(c) < 32 and c not in "\r\n\t" for c in t):
                continue
            faults.append(f"non_utf8_{enc}_encoded")
            return {"text": t, "encoding": enc, "faults": faults, "unrecoverable_replacements": 0}
        except UnicodeDecodeError:
            continue

    fallback = raw.decode("utf-8", errors="replace")
    rep = fallback.count("\ufffd")
    faults.append(f"unrecoverable_decode_errors_x{rep}")
    return {"text": fallback, "encoding": "utf-8-replace", "faults": faults, "unrecoverable_replacements": rep}


def parse_locale_numeric_literal(num_token: str, number_locale: str = "auto") -> dict[str, Any]:
    """Unified locale-aware numeric literal tokenizer used across measurements, censor bounds, and dispersions."""
    s = num_token.strip()
    loc = (number_locale or "auto").lower()

    def _norm_leading_trailing_dot(ns: str) -> str:
        if ns.startswith("."):
            return "0" + ns
        if ns.startswith("-.") or ns.startswith("+."):
            return ns[0] + "0" + ns[1:]
        if re.match(r"^[+-]?\d+\.$", ns):
            return ns[:-1]
        return ns

    if loc == "eu":
        if re.match(r"^[+-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?(?:[eE][+-]?\d+)?$", s):
            norm = s.replace(".", "").replace(",", ".")
            return {
                "ok": True,
                "normalized": norm,
                "subkind": "eu_grouped_decimal",
                "ambiguous_comma": False,
                "has_eu_decimal_comma": "," in s,
                "faults": ["european_number_format"],
            }
        if re.match(r"^[+-]?(?:\d+,\d*|\d*,\d+)(?:[eE][+-]?\d+)?$", s) and any(c.isdigit() for c in s):
            norm = _norm_leading_trailing_dot(s.replace(",", "."))
            return {
                "ok": True,
                "normalized": norm,
                "subkind": "european_decimal_comma",
                "ambiguous_comma": False,
                "has_eu_decimal_comma": True,
                "faults": ["european_decimal_comma"],
            }
        if re.match(r"^[+-]?\d+(?:[eE][+-]?\d+)?$", s):
            return {"ok": True, "normalized": s, "subkind": "plain_number", "ambiguous_comma": False, "has_eu_decimal_comma": False, "faults": []}
        return {"ok": False}

    if loc == "standard":
        if re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", s):
            return {
                "ok": True,
                "normalized": _norm_leading_trailing_dot(s),
                "subkind": "plain_number",
                "ambiguous_comma": False,
                "has_eu_decimal_comma": False,
                "faults": [],
            }
        if re.match(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?\d+)?$", s):
            return {
                "ok": True,
                "normalized": s.replace(",", ""),
                "subkind": "thousand_separated",
                "ambiguous_comma": False,
                "has_eu_decimal_comma": False,
                "faults": ["thousand_separator_comma"],
            }
        return {"ok": False}

    if re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", s):
        return {
            "ok": True,
            "normalized": _norm_leading_trailing_dot(s),
            "subkind": "plain_number",
            "ambiguous_comma": False,
            "has_eu_decimal_comma": False,
            "faults": [],
        }

    if re.match(r"^[+-]?\d{1,3}(?:,\d{3})+\.\d+(?:[eE][+-]?\d+)?$", s) or re.match(r"^[+-]?\d{1,3}(?:,\d{3}){2,}$", s):
        return {
            "ok": True,
            "normalized": s.replace(",", ""),
            "subkind": "thousand_separated",
            "ambiguous_comma": False,
            "has_eu_decimal_comma": False,
            "faults": ["thousand_separator_comma"],
        }

    if re.match(r"^[+-]?\d{1,3},\d{3}$", s):
        if s.lstrip("+-").startswith("0,"):
            return {
                "ok": True,
                "normalized": s.replace(",", "."),
                "subkind": "european_decimal_comma",
                "ambiguous_comma": False,
                "has_eu_decimal_comma": True,
                "faults": ["european_decimal_comma"],
            }
        return {
            "ok": True,
            "normalized": s.replace(",", ""),
            "subkind": "thousand_separated",
            "ambiguous_comma": True,
            "has_eu_decimal_comma": False,
            "faults": ["thousand_separator_comma"],
        }

    if re.match(r"^[+-]?\d+,\d+(?:[eE][+-]?\d+)?$", s) and not re.match(r"^[+-]?\d{1,3},\d{3}$", s):
        return {
            "ok": True,
            "normalized": s.replace(",", "."),
            "subkind": "european_decimal_comma",
            "ambiguous_comma": False,
            "has_eu_decimal_comma": True,
            "faults": ["european_decimal_comma"],
        }

    return {"ok": False}


class _HTMLTableExtractor(html.parser.HTMLParser):
    """Minimal stdlib HTML table parser supporting colspan/rowspan."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._cur_rows: list[list[tuple[str, int, int]]] = []
        self._cur_row: list[tuple[str, int, int]] | None = None
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._colspan = 1
        self._rowspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        ad = {k.lower(): (v or "") for k, v in attrs}
        if t == "table":
            self._in_table = True
            self._cur_rows = []
        elif self._in_table and t == "tr":
            self._cur_row = []
        elif self._in_table and self._cur_row is not None and t in ("td", "th"):
            self._in_cell = True
            self._cell_buf = []
            self._colspan = max(1, int(ad.get("colspan") or "1")) if (ad.get("colspan") or "1").isdigit() else 1
            self._rowspan = max(1, int(ad.get("rowspan") or "1")) if (ad.get("rowspan") or "1").isdigit() else 1

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._cur_row is not None:
            self._cur_row.append(("".join(self._cell_buf).strip(), self._rowspan, self._colspan))
            self._in_cell = False
        elif t == "tr" and self._in_table and self._cur_row is not None:
            if self._cur_row:
                self._cur_rows.append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._in_table:
            self._in_table = False
            grid = self._expand_spans(self._cur_rows)
            if grid:
                self.tables.append(grid)

    @staticmethod
    def _expand_spans(rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
        if not rows:
            return []
        pending: dict[tuple[int, int], str] = {}
        out: list[list[str]] = []
        for r_idx, row in enumerate(rows):
            line: list[str] = []
            c_idx = 0
            for val, rs, cs in row:
                while (r_idx, c_idx) in pending:
                    line.append(pending.pop((r_idx, c_idx)))
                    c_idx += 1
                for dr in range(rs):
                    for dc in range(cs):
                        if dr == 0:
                            line.append(val)
                        else:
                            pending[(r_idx + dr, c_idx + dc)] = val
                c_idx += cs
            while (r_idx, c_idx) in pending:
                line.append(pending.pop((r_idx, c_idx)))
                c_idx += 1
            out.append(line)
        return out


def _split_markdown_pipe_row(line: str) -> list[str]:
    """Split a Markdown table row on unescaped `|` characters and unescape `\\|`."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    parts = re.split(r"(?<!\\)\|", s)
    return [p.strip().replace("\\|", "|") for p in parts]


def extract_markdown_tables(md_text: str) -> list[dict[str, Any]]:
    """Extract all GFM pipe tables from Markdown text with physical line numbers and nearest heading."""
    lines = md_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tables: list[dict[str, Any]] = []
    current_heading = ""
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("#"):
            current_heading = s.lstrip("#").strip()
            i += 1
            continue
        if "|" in s and i + 1 < len(lines):
            sep = lines[i + 1].strip()
            if re.match(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$", sep):
                header_line = i + 1
                h_cells = _split_markdown_pipe_row(s)
                i += 2
                data_rows: list[list[str]] = []
                line_nums: list[int] = []
                while i < len(lines):
                    rs = lines[i].strip()
                    if not rs or "|" not in rs:
                        break
                    if re.match(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$", rs):
                        i += 1
                        continue
                    data_rows.append(_split_markdown_pipe_row(rs))
                    line_nums.append(i + 1)
                    i += 1
                tables.append(
                    {
                        "title": current_heading,
                        "headers": h_cells,
                        "rows": data_rows,
                        "line_numbers": [header_line] + line_nums,
                    }
                )
                continue
        i += 1
    return tables


def _detect_delimiter_and_grid(
    text: str,
    preferred_delimiter: str | None = None,
    file_ext: str = "",
) -> tuple[str, list[list[str]], list[int], list[tuple[int, int]], list[str], list[str]]:
    """Parse delimited or whitespace-aligned text table, preserving exact 1-based physical line spans."""
    norm_text = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = norm_text.split("\n")
    preamble: list[str] = []
    faults: list[str] = []

    start_idx = 0
    while start_idx < len(raw_lines):
        s = raw_lines[start_idx].strip()
        if not s:
            start_idx += 1
            continue
        if s.startswith("#") or s.startswith("//"):
            preamble.append(s)
            start_idx += 1
            continue
        break

    active_lines = raw_lines[start_idx:]
    while active_lines and not active_lines[-1].strip():
        active_lines.pop()

    if not active_lines:
        return ",", [], [], [], preamble, ["empty_table_file"]

    if preferred_delimiter:
        best_delim = preferred_delimiter
    elif file_ext == ".tsv" and any("\t" in ln for ln in active_lines[:20]):
        best_delim = "\t"
    else:
        sample_chunk = "\n".join(active_lines[:40])
        best_delim = ","
        best_score = (-1, -1, -1.0, -1)
        cand_order = ("\t", ",", ";", "|")
        for cand in cand_order:
            try:
                parsed = [r for r in csv.reader(io.StringIO(sample_chunk), delimiter=cand, quotechar='"') if any(c.strip() for c in r)]
            except csv.Error:
                continue
            if not parsed:
                continue
            widths = [len(r) for r in parsed]
            if max(widths) <= 1:
                continue
            header_w = widths[0]
            mode_w = max(set(widths), key=widths.count)
            header_matches_body = 1 if (header_w > 1 and header_w == mode_w) else 0
            consistency = widths.count(mode_w) / len(widths)
            delim_pref = 4 if (cand == "\t" and file_ext == ".tsv") else (3 if cand == "\t" else (2 if cand == "," else (1 if cand == ";" else 0)))
            score = (
                header_matches_body,
                1 if consistency >= 0.85 else 0,
                round(consistency, 4),
                delim_pref if consistency == 1.0 else mode_w,
            )
            if score > best_score:
                best_score = score
                best_delim = cand

        if best_score[0] < 0:
            ws_rows: list[list[str]] = []
            ws_lines: list[int] = []
            ws_spans: list[tuple[int, int]] = []
            for offset, ln in enumerate(active_lines):
                if ln.strip():
                    ws_rows.append(re.split(r"\s{2,}", ln.strip()))
                    ln_1 = start_idx + offset + 1
                    ws_lines.append(ln_1)
                    ws_spans.append((ln_1, ln_1))
            ws_widths = [len(r) for r in ws_rows]
            if ws_widths and max(ws_widths) > 1:
                mode_w = max(set(ws_widths), key=ws_widths.count)
                if ws_widths.count(mode_w) / len(ws_widths) >= 0.75:
                    return "whitespace_2plus", ws_rows, ws_lines, ws_spans, preamble, ["whitespace_aligned_table"]

    rows: list[list[str]] = []
    phys_lines: list[int] = []
    phys_spans: list[tuple[int, int]] = []
    reader = csv.reader(io.StringIO("\n".join(active_lines)), delimiter=best_delim, quotechar='"')
    prev_line_num = 0
    for rec in reader:
        rec_start_line = start_idx + prev_line_num + 1
        rec_end_line = start_idx + reader.line_num
        prev_line_num = reader.line_num
        rows.append(rec)
        phys_lines.append(rec_start_line)
        phys_spans.append((rec_start_line, max(rec_start_line, rec_end_line)))
    return best_delim, rows, phys_lines, phys_spans, preamble, faults


def _is_unit_second_header_row(headers: list[str], row: list[str]) -> bool:
    """Detect 2-row unit subheaders ONLY when positive unit tokens exist (never false-triggers on all-NA rows!)."""
    if not row or len(row) != len(headers):
        return False
    non_empty = [c.strip() for c in row if c.strip()]
    if not non_empty:
        return False

    positive_units = 0
    bracketed_units = 0
    neutral_placeholders = 0
    disqualifying_data = 0

    first_low = row[0].strip().lower() if row else ""
    explicit_unit_label = first_low in {"unit", "units", "单位", "量纲"}
    first_hdr_is_id = bool(headers and re.search(r"(?:id|code|sample|name|编号|样品|名称)", headers[0], re.IGNORECASE))

    for col_idx, c in enumerate(row):
        if not c.strip():
            continue
        repaired_c, _ = repair_mojibake_string(c)
        clean_c = INVISIBLE_CHARS_RE.sub("", repaired_c).strip()
        low_c = clean_c.lower()
        is_brack = (clean_c.startswith("[") and clean_c.endswith("]")) or (clean_c.startswith("(") and clean_c.endswith(")"))
        unwrapped = clean_c[1:-1].strip() if is_brack else clean_c

        if col_idx == 0 and first_hdr_is_id and not is_brack and len(clean_c) == 1 and clean_c.isalpha():
            disqualifying_data += 1
            continue

        if low_c in {"unit", "units", "单位", "量纲", "dimensionless", "无量纲"}:
            positive_units += 1
        elif POSITIVE_UNIT_TOKEN_RE.match(unwrapped):
            positive_units += 1
            if is_brack:
                bracketed_units += 1
        elif low_c in {"-", "—", "–", "id", "text", "date", "code"}:
            neutral_placeholders += 1
        else:
            if low_c in {"na", "n/a"} and explicit_unit_label:
                neutral_placeholders += 1
            else:
                disqualifying_data += 1

    if disqualifying_data > 0 or positive_units == 0:
        return False
    if explicit_unit_label and positive_units >= 2:
        return True
    if bracketed_units == 0 and positive_units < 2:
        return False
    return ((positive_units + neutral_placeholders) == len(non_empty)) and (positive_units / len(non_empty) >= 0.4)


def _normalize_grid_to_table(
    table_id: str,
    source_path: str,
    grid: list[list[str]],
    encoding: str,
    delimiter: str,
    faults: list[str],
    preamble: list[str] | None = None,
    physical_lines: list[int] | None = None,
    physical_spans: list[tuple[int, int]] | None = None,
    rejected_malformed_rows: int = 0,
    initial_rejected_records: list[dict[str, Any]] | None = None,
    raw_lines_lookup: list[str] | None = None,
    xlsx_cell_meta: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Normalize a 2D string grid into headers, header_units, data rows, and strict width/quarantine accounting."""
    raw_grid_rows = len(grid)
    line_map = physical_lines if (physical_lines and len(physical_lines) == len(grid)) else list(range(1, len(grid) + 1))
    span_map = (
        physical_spans
        if (physical_spans and len(physical_spans) == len(grid))
        else [(ln, ln) for ln in line_map]
    )
    rejected_records: list[dict[str, Any]] = list(initial_rejected_records or [])

    if not grid:
        return {
            "table_id": table_id,
            "source_path": source_path,
            "encoding": encoding,
            "delimiter": delimiter,
            "headers": [],
            "raw_headers": [],
            "header_units": {},
            "rows": [],
            "raw_total_grid_rows": 0,
            "header_rows_consumed": 0,
            "raw_data_rows_count": 0,
            "dropped_empty_rows": 0,
            "dropped_repeated_header_rows": 0,
            "rejected_malformed_rows": rejected_malformed_rows,
            "rejected_records": rejected_records,
            "short_rows_padded": 0,
            "short_row_policy": "pad_trailing_empty",
            "unit_subheader_rows": 0,
            "faults": faults + ["empty_table"],
            "preamble": preamble or [],
        }

    h_idx = 0
    dropped_empty = 0
    while h_idx < len(grid) and not any(str(c).strip() for c in grid[h_idx]):
        dropped_empty += 1
        h_idx += 1

    if h_idx >= len(grid):
        return {
            "table_id": table_id,
            "source_path": source_path,
            "encoding": encoding,
            "delimiter": delimiter,
            "headers": [],
            "raw_headers": [],
            "header_units": {},
            "rows": [],
            "raw_total_grid_rows": raw_grid_rows,
            "header_rows_consumed": 0,
            "raw_data_rows_count": 0,
            "dropped_empty_rows": dropped_empty,
            "dropped_repeated_header_rows": 0,
            "rejected_malformed_rows": rejected_malformed_rows,
            "rejected_records": rejected_records,
            "short_rows_padded": 0,
            "short_row_policy": "pad_trailing_empty",
            "unit_subheader_rows": 0,
            "faults": faults + ["all_rows_blank"],
            "preamble": preamble or [],
        }

    raw_headers = [str(c) for c in grid[h_idx]]
    # Fix table width strictly from the declared header row (trimming only trailing blank header columns that are blank everywhere)
    header_width = len(raw_headers)
    while header_width > 0 and not raw_headers[header_width - 1].strip():
        col_has_any = any(
            (header_width - 1 < len(r)) and str(r[header_width - 1]).strip() != ""
            for r in grid[h_idx + 1 :]
        )
        if not col_has_any:
            header_width -= 1
            faults.append("trailing_empty_column_trimmed")
        else:
            break

    clean_headers: list[str] = []
    header_units: dict[str, str] = {}
    seen_names: set[str] = set()
    for c_i in range(header_width):
        rh = raw_headers[c_i] if c_i < len(raw_headers) else ""
        repaired_h, h_repairs = repair_mojibake_string(rh)
        if h_repairs:
            faults.append(f"header_mojibake:{rh}->{repaired_h}")
        repaired_h = INVISIBLE_CHARS_RE.sub("", repaired_h)
        repaired_h = SPECIAL_SPACES_RE.sub(" ", repaired_h).translate(FULLWIDTH_TRANSLATION).strip()
        # Header aliases stay intact; normalize only an explicit bracketed unit.
        repaired_h = re.sub(r"([\[(])([^()\[\]]+)([\])])$", lambda h: h[1]+normalize_unit_glyphs(h[2])+h[3], repaired_h)
        m_u = re.match(r"^(.*?)\s*[\[\(]([A-Za-zμµ°℃%/0-9·\-^⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹\s]+)[\]\)]\s*$", repaired_h)
        base_name = repaired_h or f"unnamed_col_{c_i + 1}"
        inline_unit: str | None = None
        if m_u and m_u.group(1).strip() and POSITIVE_UNIT_TOKEN_RE.match(m_u.group(2).strip()):
            inline_unit = m_u.group(2).strip()
        if base_name in seen_names:
            dup_idx = 2
            while f"{base_name}__dup{dup_idx}" in seen_names:
                dup_idx += 1
            base_name = f"{base_name}__dup{dup_idx}"
            faults.append(f"duplicate_column_header:{base_name}")
        seen_names.add(base_name)
        clean_headers.append(base_name)
        if inline_unit:
            header_units[base_name] = inline_unit

    body_start = h_idx + 1
    unit_subheader_rows = 0
    if body_start < len(grid):
        r_sub = grid[body_start]
        non_empty_overflow = len(r_sub) > header_width and any(str(x).strip() for x in r_sub[header_width:])
        if not non_empty_overflow:
            cand_unit_row = [str(r_sub[i]) if i < len(r_sub) else "" for i in range(header_width)]
            if _is_unit_second_header_row(clean_headers, cand_unit_row):
                unit_subheader_rows = 1
                faults.append("two_row_unit_subheader_detected")
                for col_name, raw_u in zip(clean_headers, cand_unit_row):
                    ru, _ = repair_mojibake_string(raw_u)
                    ru = INVISIBLE_CHARS_RE.sub("", ru).strip().strip("[]()")
                    if ru and ru.lower() not in {"-", "—", "–", "unit", "units", "na", "n/a", "id", "text", "date", "code", "单位", "量纲", "无量纲", "dimensionless"}:
                        header_units.setdefault(col_name, ru)
                body_start += 1

    norm_header_sig = [re.sub(r"\s+", " ", h.lower().strip()) for h in clean_headers]
    rows_out: list[dict[str, Any]] = []
    dropped_repeated_headers = 0
    short_rows_padded = 0

    for g_idx in range(body_start, len(grid)):
        r = grid[g_idx]
        phys_ln = line_map[g_idx]
        span_s, span_e = span_map[g_idx]
        if not any(str(cell).strip() for cell in r):
            dropped_empty += 1
            continue

        # Quarantine unrecoverable ragged extra-column records instead of widening with unnamed_col_*
        if len(r) > header_width and any(str(x).strip() for x in r[header_width:]):
            rejected_malformed_rows += 1
            faults.append(f"quarantined_ragged_extra_columns_line_{phys_ln}")
            if raw_lines_lookup and 1 <= span_s <= len(raw_lines_lookup):
                raw_text = "\n".join(raw_lines_lookup[span_s - 1 : min(len(raw_lines_lookup), span_e)])
            else:
                sep_s = "," if len(delimiter) > 2 else delimiter
                raw_text = sep_s.join(str(x) for x in r)
            rejected_records.append(
                {
                    "table_id": table_id,
                    "source_file": source_path,
                    "source_row": phys_ln,
                    "physical_line_span": [span_s, span_e],
                    "reason": "ragged_extra_columns",
                    "expected_columns": header_width,
                    "actual_columns": len(r),
                    "parsed_tokens": [str(x) for x in r],
                    "raw_excerpt": raw_text[:600],
                }
            )
            continue

        if len(r) < header_width:
            short_rows_padded += 1
            faults.append("short_row_padded_trailing_blanks")

        padded = [str(r[i]) if i < len(r) else "" for i in range(header_width)]
        row_sig = [
            re.sub(r"\s+", " ", repair_mojibake_string(INVISIBLE_CHARS_RE.sub("", c))[0].lower().strip())
            for c in padded
        ]
        if row_sig == norm_header_sig:
            dropped_repeated_headers += 1
            faults.append(f"repeated_header_line_{phys_ln}")
            continue

        row_rec: dict[str, Any] = {
            "__source_row__": phys_ln,
            "__source_span__": [span_s, span_e],
            "__logical_index__": len(rows_out) + 1,
            "cells": dict(zip(clean_headers, padded)),
        }
        if xlsx_cell_meta is not None:
            row_xmeta: dict[str, Any] = {}
            uncached_f_cols: dict[str, str] = {}
            for c_i, cname in enumerate(clean_headers):
                cm = xlsx_cell_meta.get((g_idx + 1, c_i + 1))
                if cm:
                    row_xmeta[cname] = cm
                    if cm.get("uncached_formula"):
                        uncached_f_cols[cname] = str(cm["formula"])
            if row_xmeta:
                row_rec["__xlsx_cell_meta__"] = row_xmeta
            if uncached_f_cols:
                row_rec["__uncached_formula_cols__"] = uncached_f_cols
        rows_out.append(row_rec)

    return {
        "table_id": table_id,
        "source_path": source_path,
        "encoding": encoding,
        "delimiter": delimiter,
        "headers": clean_headers,
        "raw_headers": raw_headers[:header_width],
        "header_units": header_units,
        "rows": rows_out,
        "raw_total_grid_rows": raw_grid_rows,
        "header_rows_consumed": 1 + unit_subheader_rows,
        "raw_data_rows_count": len(rows_out),
        "dropped_empty_rows": dropped_empty,
        "dropped_repeated_header_rows": dropped_repeated_headers,
        "rejected_malformed_rows": rejected_malformed_rows,
        "rejected_records": rejected_records,
        "short_rows_padded": short_rows_padded,
        "short_row_policy": "pad_trailing_empty",
        "unit_subheader_rows": unit_subheader_rows,
        "faults": sorted(set(faults)),
        "preamble": preamble or [],
    }


def _json_scalar_to_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _format_xlsx_numeric_with_format(val: Any, number_format: str) -> str:
    """Preserve explicit fixed decimal places from Excel `number_format` (e.g. `1.2` + `0.00` -> `1.20`)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "" if val is None else str(val)
    raw_s = str(val)
    if not number_format or number_format.lower() == "general":
        return raw_s
    primary_fmt = number_format.split(";", 1)[0]
    if "e+" in primary_fmt.lower() or "e-" in primary_fmt.lower() or "%" in primary_fmt:
        return raw_s
    m_dec = re.search(r"0\.(0+)(?:[^0#]|$)", primary_fmt)
    if not m_dec:
        return raw_s
    fmt_places = len(m_dec.group(1))
    try:
        with localcontext() as ctx:
            ctx.prec = 50
            d = Decimal(raw_s)
            if not d.is_finite():
                return raw_s
            norm_s = f"{d:f}"
            cur_places = len(norm_s.split(".", 1)[1].rstrip("0")) if "." in norm_s else 0
            if cur_places <= fmt_places:
                q = Decimal(10) ** (-fmt_places)
                return str(d.quantize(q))
    except InvalidOperation:
        pass
    return raw_s


def load_tabular_source(
    path: Path,
    explicit_encoding: str | None = None,
    preferred_delimiter: str | None = None,
) -> list[dict[str, Any]]:
    """Load one or more tables from CSV/TSV/TXT/MD/HTML/JSON/JSONL/YAML/XLSX/SQLite."""
    ext = path.suffix.lower()
    src = str(path)

    if ext in {".db", ".sqlite", ".sqlite3"}:
        out_tables: list[dict[str, Any]] = []
        escaped_posix = urllib.parse.quote(path.resolve().as_posix(), safe="/:")
        uri = f"file:{escaped_posix}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
            tnames = [r[0] for r in cur.fetchall()]
            for tname in tnames:
                q_name = '"' + tname.replace('"', '""') + '"'
                pragma_cols: list[dict[str, Any]] = []
                try:
                    cur.execute(f"PRAGMA table_xinfo({q_name})")
                    xinfo = cur.fetchall()
                    for c in xinfo:
                        hidden_flag = int(c[6]) if len(c) > 6 else 0
                        # hidden == 1 means internal hidden column; 0 = normal, 2 = virtual generated, 3 = stored generated
                        if hidden_flag == 1:
                            continue
                        pragma_cols.append(
                            {
                                "cid": int(c[0]),
                                "name": str(c[1]),
                                "type": str(c[2] or ""),
                                "notnull": bool(c[3]),
                                "dflt_value": c[4],
                                "pk_index": int(c[5]),
                                "hidden": hidden_flag,
                                "is_generated": hidden_flag in (2, 3),
                            }
                        )
                except sqlite3.OperationalError:
                    cur.execute(f"PRAGMA table_info({q_name})")
                    for c in cur.fetchall():
                        pragma_cols.append(
                            {
                                "cid": int(c[0]),
                                "name": str(c[1]),
                                "type": str(c[2] or ""),
                                "notnull": bool(c[3]),
                                "dflt_value": c[4],
                                "pk_index": int(c[5]),
                                "hidden": 0,
                                "is_generated": False,
                            }
                        )

                fk_list: list[dict[str, Any]] = []
                try:
                    cur.execute(f"PRAGMA foreign_key_list({q_name})")
                    for fk in cur.fetchall():
                        fk_list.append(
                            {
                                "id": int(fk[0]),
                                "seq": int(fk[1]),
                                "ref_table": str(fk[2]),
                                "from_col": str(fk[3]),
                                "to_col": str(fk[4]),
                            }
                        )
                except sqlite3.OperationalError:
                    pass

                headers = [c["name"] for c in pragma_cols]
                low_headers = {h.lower() for h in headers}
                pk_cols = [c["name"] for c in sorted([c for c in pragma_cols if c["pk_index"] > 0], key=lambda x: x["pk_index"])]
                quoted_proj = ", ".join('"' + h.replace('"', '""') + '"' for h in headers)

                # Choose an unshadowed SQLite rowid alias ONLY if user columns do not shadow it
                rowid_alias_kw = next((kw for kw in ("rowid", "_rowid_", "oid") if kw not in low_headers), None)
                has_unshadowed_rowid = False
                fetched: list[tuple[Any, ...]] = []
                if headers:
                    if rowid_alias_kw is not None:
                        try:
                            cur.execute(f"SELECT {rowid_alias_kw}, {quoted_proj} FROM {q_name} ORDER BY {rowid_alias_kw}")
                            fetched = cur.fetchall()
                            has_unshadowed_rowid = True
                        except sqlite3.OperationalError:
                            has_unshadowed_rowid = False
                    if not has_unshadowed_rowid:
                        order_clause = (
                            " ORDER BY " + ", ".join('"' + pk.replace('"', '""') + '"' for pk in pk_cols)
                            if pk_cols
                            else " ORDER BY 1"
                        )
                        cur.execute(f"SELECT {quoted_proj} FROM {q_name}{order_clause}")
                        fetched = cur.fetchall()

                rows_out = []
                for idx, r in enumerate(fetched, start=1):
                    if has_unshadowed_rowid:
                        rid_val = r[0]
                        vals = r[1:]
                        loc_kind = f"sqlite_{rowid_alias_kw}"
                    else:
                        rid_val = idx
                        vals = r
                        loc_kind = "declared_pk_order" if pk_cols else "projection_ordinal"
                    cells = {
                        h: ("" if v is None else (v.decode("utf-8", errors="replace") if isinstance(v, bytes) else str(v)))
                        for h, v in zip(headers, vals)
                    }
                    null_cols = [h for h, v in zip(headers, vals) if v is None]
                    pk_locator = {pk: cells.get(pk) for pk in pk_cols} if pk_cols else None
                    rows_out.append(
                        {
                            "__source_row__": int(rid_val) if isinstance(rid_val, int) else idx,
                            "__logical_index__": idx,
                            "__locator_kind__": loc_kind,
                            "__pk_locator__": pk_locator,
                            "cells": cells,
                            "__sql_null_cols__": null_cols,
                        }
                    )
                out_tables.append(
                    {
                        "table_id": f"{path.stem}__{tname}",
                        "sheet_or_table_name": tname,
                        "sqlite_table": tname,
                        "sqlite_declared_pk": pk_cols,
                        "sqlite_column_types": {c["name"]: c["type"] for c in pragma_cols},
                        "sqlite_pragma_table_info": pragma_cols,
                        "sqlite_foreign_keys": fk_list,
                        "source_path": src,
                        "encoding": "sqlite-utf8",
                        "delimiter": "sqlite",
                        "headers": headers,
                        "raw_headers": headers,
                        "header_units": {},
                        "rows": rows_out,
                        "raw_total_grid_rows": len(rows_out) + 1,
                        "header_rows_consumed": 1,
                        "raw_data_rows_count": len(rows_out),
                        "dropped_empty_rows": 0,
                        "dropped_repeated_header_rows": 0,
                        "rejected_malformed_rows": 0,
                        "rejected_records": [],
                        "unit_subheader_rows": 0,
                        "faults": ["sqlite_rowid_shadowed_or_without_rowid"] if (not has_unshadowed_rowid and headers) else [],
                        "preamble": [],
                    }
                )
        finally:
            conn.close()
        return out_tables

    if ext in {".xlsx", ".xlsm"}:
        import openpyxl  # type: ignore

        wb_f = openpyxl.load_workbook(path, data_only=False)
        wb_v = openpyxl.load_workbook(path, data_only=True)
        out_tables = []
        try:
            for sheet_name in wb_f.sheetnames:
                ws_f = wb_f[sheet_name]
                ws_v = wb_v[sheet_name]
                grid_map: dict[tuple[int, int], str] = {}
                cell_meta_map: dict[tuple[int, int], dict[str, Any]] = {}
                max_r = max(ws_f.max_row or 0, ws_v.max_row or 0)
                max_c = max(ws_f.max_column or 0, ws_v.max_column or 0)
                faults: list[str] = []

                for r_i in range(1, max_r + 1):
                    for c_i in range(1, max_c + 1):
                        cf = ws_f.cell(r_i, c_i)
                        cv = ws_v.cell(r_i, c_i)
                        raw_f_val = cf.value
                        cached_val = cv.value
                        num_fmt = str(cf.number_format or "")
                        is_formula = isinstance(raw_f_val, str) and raw_f_val.startswith("=")
                        if is_formula:
                            if cached_val is None:
                                faults.append(f"xlsx_uncached_formula_R{r_i}C{c_i}")
                                grid_map[(r_i, c_i)] = f"\ufffdUNCACHED_FORMULA:{raw_f_val}"
                                cell_meta_map[(r_i, c_i)] = {
                                    "formula": raw_f_val,
                                    "cached_value": None,
                                    "uncached_formula": True,
                                    "number_format": num_fmt,
                                }
                            else:
                                fmt_str = _format_xlsx_numeric_with_format(cached_val, num_fmt)
                                grid_map[(r_i, c_i)] = fmt_str
                                cell_meta_map[(r_i, c_i)] = {
                                    "formula": raw_f_val,
                                    "cached_value": str(cached_val),
                                    "formatted_value": fmt_str,
                                    "uncached_formula": False,
                                    "number_format": num_fmt,
                                }
                        else:
                            val_use = cached_val if cached_val is not None else raw_f_val
                            fmt_str = _format_xlsx_numeric_with_format(val_use, num_fmt)
                            grid_map[(r_i, c_i)] = fmt_str
                            if val_use is not None and (fmt_str != str(val_use) or (num_fmt and num_fmt.lower() != "general")):
                                cell_meta_map[(r_i, c_i)] = {
                                    "raw_stored_value": str(val_use),
                                    "formatted_value": fmt_str,
                                    "uncached_formula": False,
                                    "number_format": num_fmt,
                                }

                for mrange in ws_f.merged_cells.ranges:
                    top_val = grid_map.get((mrange.min_row, mrange.min_col), "")
                    faults.append(f"xlsx_merged_range:{mrange}")
                    for r_i in range(mrange.min_row, mrange.max_row + 1):
                        for c_i in range(mrange.min_col, mrange.max_col + 1):
                            if r_i == mrange.min_row:
                                grid_map[(r_i, c_i)] = top_val

                grid = [[grid_map.get((r_i, c_i), "") for c_i in range(1, max_c + 1)] for r_i in range(1, max_r + 1)]
                tbl_norm = _normalize_grid_to_table(
                    table_id=f"{path.stem}__{sheet_name}",
                    source_path=src,
                    grid=grid,
                    encoding="xlsx-openxml",
                    delimiter="xlsx",
                    faults=faults,
                    xlsx_cell_meta=cell_meta_map,
                )
                tbl_norm["sheet_or_table_name"] = sheet_name
                out_tables.append(tbl_norm)
        finally:
            wb_f.close()
            wb_v.close()
        return out_tables

    raw_bytes = path.read_bytes()
    dec = decode_bytes_with_provenance(raw_bytes, explicit_encoding=explicit_encoding)
    text = dec["text"]
    encoding = dec["encoding"]
    faults = list(dec["faults"])

    if ext in {".jsonl", ".ndjson"}:
        valid_records: list[tuple[int, dict[str, Any]]] = []
        rejected = 0
        rejected_records: list[dict[str, Any]] = []
        for line_no, ln in enumerate(text.splitlines(), start=1):
            if not ln.strip():
                continue
            try:
                parsed_rec = json.loads(ln, parse_float=str, parse_int=str)
                if isinstance(parsed_rec, dict):
                    valid_records.append((line_no, parsed_rec))
                else:
                    rejected += 1
                    faults.append(f"jsonl_non_object_line_{line_no}")
                    rejected_records.append(
                        {"table_id": path.stem, "source_file": src, "source_row": line_no, "reason": "jsonl_non_object", "raw_excerpt": ln[:400]}
                    )
            except Exception as exc:
                rejected += 1
                faults.append(f"jsonl_parse_error_line_{line_no}")
                rejected_records.append(
                    {"table_id": path.stem, "source_file": src, "source_row": line_no, "reason": f"jsonl_parse_error:{exc}", "raw_excerpt": ln[:400]}
                )
        headers = list(dict.fromkeys(k for _, rec in valid_records for k in rec.keys()))
        rows_out = []
        for idx, (line_no, rec) in enumerate(valid_records, start=1):
            explicit_null_cols = [k for k in headers if (k in rec and rec[k] is None)]
            missing_key_cols = [k for k in headers if k not in rec]
            cells = {k: _json_scalar_to_str(rec.get(k)) for k in headers}
            rows_out.append(
                {
                    "__source_row__": line_no,
                    "__logical_index__": idx,
                    "cells": cells,
                    "__sql_null_cols__": explicit_null_cols,
                    "__missing_key_cols__": missing_key_cols,
                }
            )
        return [
            {
                "table_id": path.stem,
                "source_path": src,
                "encoding": encoding,
                "delimiter": "jsonl",
                "headers": headers,
                "raw_headers": headers,
                "header_units": {},
                "rows": rows_out,
                "raw_total_grid_rows": len(rows_out) + rejected,
                "header_rows_consumed": 0,
                "raw_data_rows_count": len(rows_out),
                "dropped_empty_rows": 0,
                "dropped_repeated_header_rows": 0,
                "rejected_malformed_rows": rejected,
                "rejected_records": rejected_records,
                "unit_subheader_rows": 0,
                "faults": sorted(set(faults)),
                "preamble": [],
            }
        ]

    if ext == ".json":
        obj = json.loads(text, parse_float=str, parse_int=str)
        raw_record_container: list[Any] | None = None
        if isinstance(obj, list) and obj and any(isinstance(x, dict) for x in obj) and not any(
            isinstance(x, dict) and ("field" in x or "target_unit" in x or "from_unit" in x) for x in obj
        ):
            raw_record_container = obj
        elif isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj):
            raw_record_container = obj
        elif isinstance(obj, dict):
            for key in ("records", "rows", "data", "items"):
                cand_l = obj.get(key)
                if key == "rows" and isinstance(obj.get("columns"), list):
                    continue
                if isinstance(cand_l, list) and cand_l and any(isinstance(x, dict) for x in cand_l):
                    raw_record_container = cand_l
                    break
            if raw_record_container is None and isinstance(obj.get("columns"), list) and isinstance(obj.get("rows"), list):
                cols = [str(c) for c in obj["columns"]]
                grid_rows: list[list[str]] = [cols]
                phys_lns: list[int] = [0]
                rej_grid: list[dict[str, Any]] = []
                for idx_r, r in enumerate(obj["rows"], start=1):
                    if isinstance(r, list):
                        grid_rows.append([_json_scalar_to_str(v) for v in r])
                        phys_lns.append(idx_r)
                    else:
                        faults.append(f"json_grid_non_list_row_{idx_r}")
                        rej_grid.append(
                            {
                                "table_id": path.stem,
                                "source_file": src,
                                "source_row": idx_r,
                                "reason": "json_grid_non_list_row",
                                "raw_excerpt": json.dumps(r, ensure_ascii=False)[:400],
                            }
                        )
                return [
                    _normalize_grid_to_table(
                        path.stem,
                        src,
                        grid_rows,
                        encoding,
                        "json_grid",
                        faults,
                        physical_lines=phys_lns,
                        rejected_malformed_rows=len(rej_grid),
                        initial_rejected_records=rej_grid,
                    )
                ]
        if raw_record_container is not None:
            valid_json_recs: list[tuple[int, dict[str, Any]]] = []
            rej_json_recs: list[dict[str, Any]] = []
            for idx, item in enumerate(raw_record_container, start=1):
                if isinstance(item, dict):
                    valid_json_recs.append((idx, item))
                else:
                    faults.append(f"json_non_object_record_{idx}")
                    rej_json_recs.append(
                        {
                            "table_id": path.stem,
                            "source_file": src,
                            "source_row": idx,
                            "reason": "json_non_object_record",
                            "raw_excerpt": json.dumps(item, ensure_ascii=False)[:400],
                        }
                    )
            headers = list(dict.fromkeys(k for _, rec in valid_json_recs for k in rec.keys()))
            rows_out = []
            for log_i, (src_idx, rec) in enumerate(valid_json_recs, start=1):
                explicit_null_cols = [k for k in headers if (k in rec and rec[k] is None)]
                missing_key_cols = [k for k in headers if k not in rec]
                cells = {k: _json_scalar_to_str(rec.get(k)) for k in headers}
                rows_out.append(
                    {
                        "__source_row__": src_idx,
                        "__logical_index__": log_i,
                        "cells": cells,
                        "__sql_null_cols__": explicit_null_cols,
                        "__missing_key_cols__": missing_key_cols,
                    }
                )
            return [
                {
                    "table_id": path.stem,
                    "source_path": src,
                    "encoding": encoding,
                    "delimiter": "json",
                    "headers": headers,
                    "raw_headers": headers,
                    "header_units": {},
                    "rows": rows_out,
                    "raw_total_grid_rows": len(rows_out) + len(rej_json_recs),
                    "header_rows_consumed": 0,
                    "raw_data_rows_count": len(rows_out),
                    "dropped_empty_rows": 0,
                    "dropped_repeated_header_rows": 0,
                    "rejected_malformed_rows": len(rej_json_recs),
                    "rejected_records": rej_json_recs,
                    "unit_subheader_rows": 0,
                    "faults": sorted(set(faults)),
                    "preamble": [],
                }
            ]
        return []

    if ext in {".yaml", ".yml"}:
        import yaml  # type: ignore

        y_obj = yaml.safe_load(text)
        if isinstance(y_obj, list) and y_obj and all(isinstance(x, dict) for x in y_obj):
            headers = list(dict.fromkeys(str(k) for rec in y_obj for k in rec.keys()))
            low_h = {h.lower() for h in headers}
            if not (_is_dictionary_headers(low_h) or _is_unit_conversion_headers(low_h) or _is_workorder_kv_headers(low_h)):
                rows_out = []
                for idx, rec in enumerate(y_obj, start=1):
                    explicit_null_cols = [k for k in headers if (k in rec and rec[k] is None)]
                    missing_key_cols = [k for k in headers if k not in rec]
                    cells = {k: _json_scalar_to_str(rec.get(k)) for k in headers}
                    rows_out.append(
                        {
                            "__source_row__": idx,
                            "__logical_index__": idx,
                            "cells": cells,
                            "__sql_null_cols__": explicit_null_cols,
                            "__missing_key_cols__": missing_key_cols,
                        }
                    )
                return [
                    {
                        "table_id": path.stem,
                        "source_path": src,
                        "encoding": encoding,
                        "delimiter": "yaml",
                        "headers": headers,
                        "raw_headers": headers,
                        "header_units": {},
                        "rows": rows_out,
                        "raw_total_grid_rows": len(rows_out),
                        "header_rows_consumed": 0,
                        "raw_data_rows_count": len(rows_out),
                        "dropped_empty_rows": 0,
                        "dropped_repeated_header_rows": 0,
                        "rejected_malformed_rows": 0,
                        "rejected_records": [],
                        "unit_subheader_rows": 0,
                        "faults": faults,
                        "preamble": [],
                    }
                ]
        return []

    if ext in {".html", ".htm"}:
        hp = _HTMLTableExtractor()
        hp.feed(text)
        out_html = []
        for idx, g in enumerate(hp.tables):
            ht = _normalize_grid_to_table(f"{path.stem}__t{idx + 1}", src, g, encoding, "html_table", list(faults))
            ht["sheet_or_table_name"] = f"t{idx + 1}"
            out_html.append(ht)
        return out_html

    norm_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if ext in {".md", ".txt"}:
        md_tables = extract_markdown_tables(text)
        if md_tables:
            out_md = []
            for idx, t in enumerate(md_tables):
                mt_norm = _normalize_grid_to_table(
                    f"{path.stem}__md{idx + 1}",
                    src,
                    [t["headers"]] + t["rows"],
                    encoding,
                    "markdown_pipe",
                    list(faults),
                    preamble=[t["title"]] if t.get("title") else [],
                    physical_lines=t.get("line_numbers"),
                    raw_lines_lookup=norm_lines,
                )
                mt_norm["sheet_or_table_name"] = f"md{idx + 1}"
                out_md.append(mt_norm)
            return out_md
        if ext == ".md":
            return []

    delim, grid, phys_lines, phys_spans, preamble, d_faults = _detect_delimiter_and_grid(
        text,
        preferred_delimiter=preferred_delimiter,
        file_ext=ext,
    )
    tbl_single = _normalize_grid_to_table(
        path.stem,
        src,
        grid,
        encoding,
        delim,
        faults + d_faults,
        preamble=preamble,
        physical_lines=phys_lines,
        physical_spans=phys_spans,
        raw_lines_lookup=norm_lines,
    )
    # Never load pure prose .txt files (<= 1 column without explicit delimiter override) as single-column data tables!
    if ext == ".txt" and preferred_delimiter is None and len(tbl_single.get("headers", [])) <= 1:
        return []
    return [tbl_single]


def _infer_symbolic_limit_kind(sym_key: str) -> str:
    if "uloq" in sym_key or "aql" in sym_key or "上限" in sym_key:
        return "uloq"
    if "loq" in sym_key or "blq" in sym_key or "bql" in sym_key or "ql" in sym_key or "定量限" in sym_key:
        return "loq"
    if "lod" in sym_key or "bdl" in sym_key or "dl" in sym_key or "检出限" in sym_key:
        return "lod"
    return "generic"


# Only normalize compatibility characters in measurement suffixes and explicit
# unit fields. Broad NFKC across a cell would flatten superscript exponents or IDs.
_UNIT_GLYPHS = str.maketrans({
    **{chr(i): chr(i - 0xfee0) for i in (*range(0xff21,0xff3b), *range(0xff41,0xff5b))},
    "℉": "°F", "℃": "°C", "㎎": "mg", "㎍": "μg", "㎖": "mL", "㎏": "kg",
    "㎜":"mm", "㎝":"cm", "㎥":"m3", "㎤":"cm3", "ℓ":"L", "K":"K",
    "／":"/", "⁄":"/", "∕":"/", "∙":"·", "⋅":"·", "−":"-", "％":"%",
})
def normalize_unit_glyphs(text: str) -> str:
    value=text.translate(_UNIT_GLYPHS)
    return re.sub(r"\s*([/·])\s*", r"\1", value).strip()


def _numeric_code(value: str) -> Decimal | None:
    """Return the exact finite decimal value of a simple numeric code."""
    text = str(value).strip().translate(FULLWIDTH_TRANSLATION).replace("−", "-")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
        return None
    try:
        code = Decimal(text)
        return code if code.is_finite() else None
    except InvalidOperation:
        return None


_DEFAULT_DECIMAL_MISSING = frozenset(
    code for token in DEFAULT_MISSING_TOKENS if (code := _numeric_code(token)) is not None
)


def classify_cell_token(
    raw_val: str,
    is_explicit_null: bool = False,
    is_missing_key: bool = False,
    extra_missing_tokens: set[str] | None = None,
    is_identifier: bool = False,
    allow_censor_tokens: bool = True,
    disable_negative_sentinels: bool = False,
    number_locale: str = "auto",
    allowed_values: set[str] | None = None,
    extra_invalid_tokens: set[str] | None = None,
    extra_nd_tokens: set[str] | None = None,
    numeric_codes: bool = True,
) -> dict[str, Any]:
    """Keep exact vocabulary matches first. Compare only unambiguous scalar measurements."""
    info = _classify_lexical_token(
        raw_val, is_explicit_null, is_missing_key, extra_missing_tokens, is_identifier,
        allow_censor_tokens, disable_negative_sentinels, number_locale, allowed_values,
        extra_invalid_tokens, extra_nd_tokens,
    )
    if (not numeric_codes or is_identifier or info["category"] not in ("valid_numeric", "true_zero")
            or info.get("ambiguous_comma") or "dispersion_str" in info):
        return info
    value = _numeric_code(info.get("primary_str", ""))
    if value is None:
        return info

    # Test before unit conversion and rounding. No float tolerance or interval substitutions.
    def matches(tokens):
        return any(_numeric_code(t) == value for t in (tokens or ()))

    if matches(extra_invalid_tokens):
        kind = "invalid_fault"
    elif ((not disable_negative_sentinels and value in _DEFAULT_DECIMAL_MISSING)
          or matches(t for t in (extra_missing_tokens or ())
                     if not (disable_negative_sentinels and str(t).startswith("-999")))):
        kind = "missing_entry"
    elif allow_censor_tokens and matches(extra_nd_tokens):
        kind = "not_detected"
    else:
        return info
    return {"category": kind, "subkind": "numeric_equivalent_code",
            "faults": [*info.get("faults", []), "numeric_code_equivalence:" + kind],
            "raw_token": raw_val, "clean_preview": None}


def _classify_lexical_token(
    raw_val: str,
    is_explicit_null: bool = False,
    is_missing_key: bool = False,
    extra_missing_tokens: set[str] | None = None,
    is_identifier: bool = False,
    allow_censor_tokens: bool = True,
    disable_negative_sentinels: bool = False,
    number_locale: str = "auto",
    allowed_values: set[str] | None = None,
    extra_invalid_tokens: set[str] | None = None,
    extra_nd_tokens: set[str] | None = None,
) -> dict[str, Any]:
    """Classify a raw string cell into the 7-state scientific sentinel & format taxonomy."""
    if is_missing_key:
        return {"category": "missing_entry", "subkind": "missing_json_key", "clean_preview": None, "faults": []}
    if is_explicit_null:
        return {"category": "missing_entry", "subkind": "sql_or_json_null", "clean_preview": None, "faults": []}

    faults: list[str] = []
    if raw_val.startswith("\ufffdUNCACHED_FORMULA:"):
        formula_expr = raw_val.split(":", 1)[1]
        return {
            "category": "invalid_fault",
            "subkind": "uncached_xlsx_formula",
            "raw_token": formula_expr,
            "faults": ["uncached_xlsx_formula"],
        }
    if "\ufffd" in raw_val:
        faults.append("unrecoverable_replacement_char")

    repaired, moj_repairs = repair_mojibake_string(raw_val)
    if moj_repairs:
        faults.extend([f"mojibake:{r}" for r in moj_repairs])
    if INVISIBLE_CHARS_RE.search(repaired):
        faults.append("invisible_control_or_bom_char")
        repaired = INVISIBLE_CHARS_RE.sub("", repaired)
    if not is_identifier and UNICODE_SPACE_GROUP_RE.search(repaired):
        repaired = UNICODE_SPACE_GROUP_RE.sub("", repaired)
        faults.append("unicode_space_thousand_grouping")
    if SPECIAL_SPACES_RE.search(repaired):
        faults.append("non_breaking_or_ideographic_space")
        repaired = SPECIAL_SPACES_RE.sub(" ", repaired)

    fw_norm = repaired.translate(FULLWIDTH_TRANSLATION)
    if fw_norm != repaired:
        faults.append("fullwidth_ascii_char")
        repaired = fw_norm

    if "−" in repaired:
        repaired = repaired.replace("−", "-")
        faults.append("unicode_minus_u2212")

    if not is_identifier:
        suffix = re.search(r"(?<=\d)(\s*)([°℉℃㎎㎍㎖㎏㎜㎝㎥㎤ℓKμµA-Za-zＡ-Ｚａ-ｚ][^,;]*)$",repaired)
        if suffix:
            raw_suffix=suffix.group(2)
            normalized=normalize_unit_glyphs(raw_suffix)
            if normalized != raw_suffix.strip() and any(ord(c)>127 for c in raw_suffix):
                repaired=repaired[:suffix.start(2)]+normalized
                faults.append("unit_compatibility_glyphs")

    stripped = repaired.strip()
    if stripped != repaired and stripped != "":
        faults.append("surrounding_whitespace")

    if stripped == "":
        return {"category": "missing_entry", "subkind": "blank_whitespace", "clean_preview": None, "faults": faults}

    if "\ufffd" in stripped:
        return {"category": "invalid_fault", "subkind": "corrupted_encoding_char", "raw_token": stripped, "faults": faults}

    low = stripped.lower()
    allowed_low = {str(v).strip().lower() for v in (allowed_values or set()) if str(v).strip()}
    if allowed_low and low in allowed_low:
        return {"category": "text_or_identifier", "subkind": "allowed_categorical", "clean_text": stripped, "faults": faults}

    if extra_invalid_tokens and low in {t.lower() for t in extra_invalid_tokens}:
        return {"category": "invalid_fault", "subkind": "declared_invalid_token", "raw_token": stripped, "faults": faults}

    base_vocab = IDENTIFIER_MISSING_TOKENS if is_identifier else DEFAULT_MISSING_TOKENS
    missing_vocab = base_vocab | {t.lower() for t in (extra_missing_tokens or set())}
    if disable_negative_sentinels:
        missing_vocab = {t for t in missing_vocab if not t.startswith("-999")}

    if low in missing_vocab or (low == "-" and not is_identifier):
        return {
            "category": "missing_entry",
            "subkind": "sentinel_token",
            "raw_token": stripped,
            "clean_preview": None,
            "faults": faults,
        }

    if not is_identifier and allow_censor_tokens:
        nd_vocab = DEFAULT_NOT_DETECTED_TOKENS | {t.lower() for t in (extra_nd_tokens or set())}
        if low in nd_vocab:
            return {
                "category": "not_detected",
                "subkind": "nd_token",
                "raw_token": stripped,
                "clean_preview": None,
                "faults": faults,
            }

        compact_sym = re.sub(r"^([<>≤≥]=?)\s+", r"\1", re.sub(r"\s+", " ", low))
        if compact_sym in DEFAULT_BDL_SYMBOLIC_MAP:
            return {
                "category": "below_detection_limit",
                "subkind": "symbolic_lod",
                "symbolic_kind": _infer_symbolic_limit_kind(compact_sym),
                "operator": DEFAULT_BDL_SYMBOLIC_MAP[compact_sym],
                "bound": None,
                "unit": None,
                "raw_token": stripped,
                "faults": faults,
            }

        if compact_sym in DEFAULT_AQL_SYMBOLIC_MAP:
            return {
                "category": "above_quantification_limit",
                "subkind": "symbolic_uloq",
                "symbolic_kind": _infer_symbolic_limit_kind(compact_sym),
                "operator": DEFAULT_AQL_SYMBOLIC_MAP[compact_sym],
                "bound": None,
                "unit": None,
                "raw_token": stripped,
                "faults": faults,
            }

        m_censor = CENSOR_BOUND_RE.match(stripped)
        if m_censor:
            op, num_s, unit_s = m_censor.group(1), m_censor.group(2), m_censor.group(3).strip()
            num_parsed = parse_locale_numeric_literal(num_s, number_locale=number_locale)
            if num_parsed["ok"]:
                cat = "below_detection_limit" if op in ("<", "<=", "≤") else "above_quantification_limit"
                return {
                    "category": cat,
                    "subkind": "numeric_censor_bound",
                    "operator": "<=" if op == "≤" else (">=" if op == "≥" else op),
                    "bound": num_parsed["normalized"],
                    "ambiguous_comma": num_parsed["ambiguous_comma"],
                    "has_eu_decimal_comma": num_parsed["has_eu_decimal_comma"],
                    "unit": unit_s or None,
                    "raw_token": stripped,
                    "faults": faults + num_parsed["faults"],
                }

    m_unc = UNCERTAINTY_NUM_RE.match(stripped)
    if m_unc and not is_identifier:
        p_parsed = parse_locale_numeric_literal(m_unc.group(1), number_locale=number_locale)
        d_parsed = parse_locale_numeric_literal(m_unc.group(2), number_locale=number_locale)
        if p_parsed["ok"] and d_parsed["ok"]:
            return {
                "category": "valid_numeric",
                "subkind": "mean_plus_minus_dispersion",
                "primary_str": p_parsed["normalized"],
                "dispersion_str": d_parsed["normalized"],
                "ambiguous_comma": p_parsed["ambiguous_comma"] or d_parsed["ambiguous_comma"],
                "has_eu_decimal_comma": p_parsed["has_eu_decimal_comma"] or d_parsed["has_eu_decimal_comma"],
                "unit": m_unc.group(3).strip() or None,
                "faults": faults + p_parsed["faults"] + [f for f in d_parsed["faults"] if f not in p_parsed["faults"]],
            }

    m_sci = SCI_X10_RE.match(stripped)
    if m_sci and not is_identifier:
        mant_parsed = parse_locale_numeric_literal(m_sci.group(1), number_locale=number_locale)
        if mant_parsed["ok"]:
            exp_str = m_sci.group(2) if m_sci.group(2) is not None else m_sci.group(3).translate(SUPERSCRIPT_DIGIT_MAP)
            return {
                "category": "valid_numeric",
                "subkind": "scientific_x10",
                "primary_str": f"{mant_parsed['normalized']}e{exp_str}",
                "ambiguous_comma": mant_parsed["ambiguous_comma"],
                "has_eu_decimal_comma": mant_parsed["has_eu_decimal_comma"],
                "unit": m_sci.group(4).strip() or None,
                "faults": faults + mant_parsed["faults"] + ["x10_scientific_notation"],
            }

    if not is_identifier:
        plain_parsed = parse_locale_numeric_literal(stripped, number_locale=number_locale)
        if plain_parsed["ok"]:
            clean_n = plain_parsed["normalized"]
            is_zero = bool(re.match(r"^[+-]?0+(?:\.0+)?(?:[eE][+-]?\d+)?$", clean_n))
            return {
                "category": "true_zero" if is_zero else "valid_numeric",
                "subkind": plain_parsed["subkind"],
                "primary_str": clean_n,
                "ambiguous_comma": plain_parsed["ambiguous_comma"],
                "has_eu_decimal_comma": plain_parsed["has_eu_decimal_comma"],
                "unit": None,
                "faults": faults + plain_parsed["faults"],
            }

        m_emb = EMBEDDED_UNIT_NUM_RE.match(stripped)
        if m_emb:
            emb_parsed = parse_locale_numeric_literal(m_emb.group(1), number_locale=number_locale)
            if emb_parsed["ok"]:
                clean_n = emb_parsed["normalized"]
                if clean_n.lower() in missing_vocab:
                    return {
                        "category": "missing_entry",
                        "subkind": "sentinel_with_embedded_unit",
                        "raw_token": stripped,
                        "clean_preview": None,
                        "faults": faults + ["embedded_unit_on_missing_sentinel"],
                    }
                is_zero = bool(re.match(r"^[+-]?0+(?:\.0+)?(?:[eE][+-]?\d+)?$", clean_n))
                return {
                    "category": "true_zero" if is_zero else "valid_numeric",
                    "subkind": "embedded_unit_number",
                    "primary_str": clean_n,
                    "ambiguous_comma": emb_parsed["ambiguous_comma"],
                    "has_eu_decimal_comma": emb_parsed["has_eu_decimal_comma"],
                    "unit": m_emb.group(2).strip(),
                    "faults": faults + emb_parsed["faults"] + ["embedded_unit_in_numeric_cell"],
                }

    if re.match(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T\s]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$", stripped):
        return {"category": "date_or_timestamp", "subkind": "ymd_date", "raw_token": stripped, "faults": faults}
    if re.match(r"^\d{1,2}[/-]\d{1,2}[/-]\d{4}$", stripped):
        p1, p2, _ = re.split(r"[/-]", stripped)
        amb = int(p1) <= 12 and int(p2) <= 12 and int(p1) != int(p2)
        return {
            "category": "date_or_timestamp",
            "subkind": "ambiguous_dmy_mdy" if amb else "unambiguous_dmy_mdy",
            "raw_token": stripped,
            "faults": faults + (["ambiguous_date_order"] if amb else []),
        }

    return {"category": "text_or_identifier", "subkind": "string", "clean_text": stripped, "faults": faults}


def profile_table(table: dict[str, Any]) -> dict[str, Any]:
    """Profile every column of a loaded table for types, sentinels, comma conventions, units, and faults."""
    headers = table.get("headers", [])
    rows = table.get("rows", [])
    col_profiles: dict[str, Any] = {}

    for col in headers:
        counts: dict[str, int] = {
            "valid_numeric": 0,
            "true_zero": 0,
            "not_detected": 0,
            "below_detection_limit": 0,
            "above_quantification_limit": 0,
            "missing_entry": 0,
            "invalid_fault": 0,
            "date_or_timestamp": 0,
            "text_or_identifier": 0,
        }
        units_seen: dict[str, int] = {}
        fault_counts: dict[str, int] = {}
        subkinds: dict[str, int] = {}
        ambiguous_comma_cells = 0
        sample_non_missing: list[str] = []
        unique_non_missing: set[str] = set()

        for row in rows:
            raw_v = row["cells"].get(col, "")
            is_null = col in row.get("__sql_null_cols__", [])
            is_miss_k = col in row.get("__missing_key_cols__", [])
            info = classify_cell_token(raw_v, is_explicit_null=is_null, is_missing_key=is_miss_k)
            cat = info["category"]
            counts[cat] = counts.get(cat, 0) + 1
            sk = info.get("subkind", "")
            if sk:
                subkinds[sk] = subkinds.get(sk, 0) + 1
            if info.get("ambiguous_comma"):
                ambiguous_comma_cells += 1
            u = info.get("unit")
            if u:
                units_seen[u] = units_seen.get(u, 0) + 1
            for flt in info.get("faults", []):
                fault_counts[flt] = fault_counts.get(flt, 0) + 1
            if cat != "missing_entry":
                s_trim = raw_v.strip()
                unique_non_missing.add(s_trim)
                if len(sample_non_missing) < 6 and s_trim not in sample_non_missing:
                    sample_non_missing.append(s_trim)

        non_missing = len(rows) - counts["missing_entry"]
        num_like = (
            counts["valid_numeric"]
            + counts["true_zero"]
            + counts["not_detected"]
            + counts["below_detection_limit"]
            + counts["above_quantification_limit"]
        )
        if non_missing == 0:
            inferred_role = "all_missing"
        elif num_like / non_missing >= 0.7:
            inferred_role = "numeric_metric"
        elif counts["date_or_timestamp"] / non_missing >= 0.7:
            inferred_role = "date_or_timestamp"
        elif len(unique_non_missing) == non_missing and counts["missing_entry"] == 0:
            inferred_role = "candidate_key_or_text"
        else:
            inferred_role = "categorical_or_text"

        if col in table.get("header_units", {}):
            hu = table["header_units"][col]
            units_seen.setdefault(hu, 0)

        col_profiles[col] = {
            "inferred_role": inferred_role,
            "header_unit": table.get("header_units", {}).get(col),
            "total_rows": len(rows),
            "counts": counts,
            "subkinds": subkinds,
            "ambiguous_comma_cells": ambiguous_comma_cells,
            "has_european_comma_cells": subkinds.get("european_decimal_comma", 0) > 0,
            "embedded_units_seen": units_seen,
            "fault_counts": fault_counts,
            "distinct_non_missing": len(unique_non_missing),
            "samples": sample_non_missing,
        }

    summary_row_candidates: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        for col in headers[:3]:
            val_norm = INVISIBLE_CHARS_RE.sub("", row["cells"].get(col, "")).strip().lower()
            if val_norm in SUMMARY_ROW_KEYWORDS:
                summary_row_candidates.append(
                    {"row_index": idx, "source_row": row["__source_row__"], "column": col, "label": row["cells"][col].strip()}
                )
                break

    out_prof: dict[str, Any] = {
        "table_id": table["table_id"],
        "display_id": table.get("display_id", table["table_id"]),
        "legacy_aliases": table.get("legacy_aliases", []),
        "source_path": table["source_path"],
        "relative_source_path": table.get("relative_source_path", Path(table["source_path"]).name),
        "sheet_or_table_name": table.get("sheet_or_table_name"),
        "suggested_role": table.get("suggested_role", "analytical_measurement"),
        "role_reasons": table.get("role_reasons", []),
        "encoding": table["encoding"],
        "delimiter": table["delimiter"],
        "row_count": len(rows),
        "raw_total_grid_rows": table.get("raw_total_grid_rows", len(rows)),
        "header_rows_consumed": table.get("header_rows_consumed", 1),
        "dropped_empty_rows": table.get("dropped_empty_rows", 0),
        "dropped_repeated_header_rows": table.get("dropped_repeated_header_rows", 0),
        "rejected_malformed_rows": table.get("rejected_malformed_rows", 0),
        "short_rows_padded": table.get("short_rows_padded", 0),
        "short_row_policy": table.get("short_row_policy", "pad_trailing_empty"),
        "column_count": len(headers),
        "headers": headers,
        "header_units": table.get("header_units", {}),
        "table_faults": table.get("faults", []),
        "summary_row_candidates": summary_row_candidates,
        "columns": col_profiles,
    }
    if "sqlite_table" in table:
        out_prof["sqlite_schema"] = {
            "table_name": table.get("sqlite_table"),
            "declared_primary_key": table.get("sqlite_declared_pk", []),
            "column_types": table.get("sqlite_column_types", {}),
            "pragma_table_info": table.get("sqlite_pragma_table_info", []),
            "foreign_keys": table.get("sqlite_foreign_keys", []),
        }
    if table.get("rejected_records"):
        out_prof["rejected_records"] = table["rejected_records"]
    return out_prof


def _classify_input_file_role(path: Path) -> str:
    """Classify file container role — container formats (.xlsx/.sqlite/.md/.html) ALWAYS expose all inner tables!"""
    low = path.name.lower()
    ext = path.suffix.lower()
    if low == "case.json":
        return "harbor_case_contract"
    if low == "task.md":
        return "task_instruction"
    if ext == ".pdf":
        return "reference_pdf"
    if ext in {".db", ".sqlite", ".sqlite3"}:
        return "sqlite_database"
    if ext in {".xlsx", ".xlsm"}:
        return "spreadsheet_workbook"
    if any(k in low for k in ("dict", "schema", "codebook", "字典", "字段")):
        return "data_dictionary"
    if any(k in low for k in ("workorder", "work_order", "instruction", "cleaning_rule", "qc_rule", "rules", "工单", "规则")):
        return "cleaning_workorder_or_rules"
    if ext in {".csv", ".tsv", ".txt", ".dat", ".jsonl", ".ndjson", ".html", ".htm"}:
        return "data_table"
    if ext in {".json", ".yaml", ".yml", ".md"}:
        return "structured_doc_or_table"
    return "other"


def _parse_numeric_with_optional_unit(raw: Any, number_locale: str = "auto") -> tuple[str, str | None]:
    """Parse finite numeric literal (with optional trailing unit) without concatenating unit digits."""
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Non-numeric value: {raw!r}")
    if isinstance(raw, (int, float)):
        with localcontext() as ctx:
            ctx.prec = 50
            d = Decimal(str(raw))
            if not d.is_finite():
                raise ValueError(f"Non-finite numeric value: {raw!r}")
            return str(raw), None
    repaired, _ = repair_mojibake_string(str(raw))
    s = INVISIBLE_CHARS_RE.sub("", repaired)
    if UNICODE_SPACE_GROUP_RE.search(s):
        s = UNICODE_SPACE_GROUP_RE.sub("", s)
    s = SPECIAL_SPACES_RE.sub(" ", s).translate(FULLWIDTH_TRANSLATION).replace("−", "-").strip()
    if not s:
        raise ValueError("empty numeric token")
    with localcontext() as ctx:
        ctx.prec = 50
        p_plain = parse_locale_numeric_literal(s, number_locale=number_locale)
        if p_plain["ok"]:
            d = Decimal(p_plain["normalized"])
            if not d.is_finite():
                raise ValueError(f"Non-finite numeric token: {s!r}")
            return p_plain["normalized"], None
        m_c = CENSOR_BOUND_RE.match(s)
        if m_c:
            p_c = parse_locale_numeric_literal(m_c.group(2), number_locale=number_locale)
            if p_c["ok"] and Decimal(p_c["normalized"]).is_finite():
                return p_c["normalized"], (m_c.group(3).strip() or None)
        m_e = EMBEDDED_UNIT_NUM_RE.match(s)
        if m_e:
            p_e = parse_locale_numeric_literal(m_e.group(1), number_locale=number_locale)
            if p_e["ok"] and Decimal(p_e["normalized"]).is_finite():
                return p_e["normalized"], (m_e.group(2).strip() or None)
        m_s = SCI_X10_RE.match(s)
        if m_s:
            p_m = parse_locale_numeric_literal(m_s.group(1), number_locale=number_locale)
            if p_m["ok"]:
                exp_s = m_s.group(2) if m_s.group(2) is not None else m_s.group(3).translate(SUPERSCRIPT_DIGIT_MAP)
                comb = f"{p_m['normalized']}e{exp_s}"
                if Decimal(comb).is_finite():
                    return comb, (m_s.group(4).strip() or None)
    raise ValueError(f"Unparseable numeric token: {raw!r}")


def Decimal_safe_str(raw: Any, number_locale: str = "auto") -> str:
    val_s, _ = _parse_numeric_with_optional_unit(raw, number_locale=number_locale)
    return val_s


def _is_dictionary_headers(low_hdrs: set[str]) -> bool:
    """Strictly distinguish field-schema Data Dictionaries from long-format `metric, unit, value` measurement tables!"""
    has_name = bool(
        low_hdrs & {"field", "column", "col_name", "field_name", "column_name", "字段", "列名", "字段名", "变量名"}
    )
    has_ambiguous_name = bool(low_hdrs & {"name", "metric", "metric_id", "metric_code", "variable", "指标", "指标编码"})
    strong_schema_meta = {
        "type", "dtype", "data_type", "target_unit", "standard_unit", "source_unit",
        "description", "min", "max", "min_value", "max_value", "range", "valid_range",
        "min_inclusive", "max_inclusive", "lod", "loq", "uloq", "aliases", "is_primary_key",
        "qc_violation_policy", "censor_policy", "decimal_places",
        "类型", "数据类型", "目标单位", "标准单位", "说明", "取值范围", "物理范围", "下限", "上限", "检出限", "定量限", "别名",
    }
    observation_fact_cols = {
        "value", "values", "result", "results", "measurement", "observed", "reading", "concentration",
        "amount", "sample_id", "station_id", "site_id", "subject_id", "record_id", "batch_id", "date", "timestamp",
        "数值", "结果", "测量值", "观测值", "样品编号", "站点编号",
    }
    has_strong_meta = bool(low_hdrs & strong_schema_meta)
    has_obs_cols = bool(low_hdrs & observation_fact_cols)

    # Long-format observation tables (e.g. `metric, unit, value` or `sample_id, metric, unit, result`) are DATA, not dictionaries!
    if has_obs_cols and not has_strong_meta:
        return False
    if has_name and (has_strong_meta or (("unit" in low_hdrs or "单位" in low_hdrs) and not has_obs_cols)):
        return True
    if has_ambiguous_name and has_strong_meta:
        return True
    return False


def _is_unit_conversion_headers(low_hdrs: set[str]) -> bool:
    return bool(
        (low_hdrs & {"from", "from_unit", "source_unit", "raw_unit", "原单位", "源单位"})
        and (low_hdrs & {"to", "to_unit", "target_unit", "目标单位"})
        and (low_hdrs & {"factor", "scale", "multiplier", "offset", "系数", "换算系数", "倍率"})
    )


def _is_workorder_kv_headers(low_hdrs: set[str]) -> bool:
    return bool(
        (low_hdrs & {"rule", "key", "parameter", "setting", "option", "item", "规则", "参数", "配置", "配置项", "项目"})
        and (low_hdrs & {"value", "action", "policy", "setting_value", "取值", "策略", "处置", "值"})
        and not _is_dictionary_headers(low_hdrs)
    )


def _try_parse_structured_value(raw_v: Any) -> tuple[bool, Any]:
    """Parse JSON or YAML structured literal from Markdown/KV string values."""
    if not isinstance(raw_v, str):
        return True, raw_v
    s = raw_v.strip()
    if not s:
        return False, raw_v
    try:
        return True, json.loads(s)
    except Exception:
        try:
            import yaml  # type: ignore

            parsed = yaml.safe_load(s)
            if isinstance(parsed, (dict, list)):
                return True, parsed
        except Exception:
            pass
    return False, raw_v


def parse_dictionary_and_workorder_docs(
    doc_paths: list[Path],
    case_data: dict[str, Any] | None = None,
    extra_rule_tables: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract dictionary field definitions, per-metric rules, workorder settings & per-instruction resolution records."""
    extracted_fields: dict[str, dict[str, Any]] = {}
    metric_sources: dict[str, list[str]] = {}
    workorder_rules: dict[str, Any] = {}
    raw_excerpts: list[dict[str, str]] = []
    parse_diagnostics: list[dict[str, Any]] = []
    unconsumed_instructions: list[dict[str, Any]] = []
    instruction_resolutions: list[dict[str, Any]] = []
    active_rule_locators: dict[str, int] = {}

    WORKORDER_BOOL_KEYS = set(WORKORDER_BOOL_DEFAULTS.keys())
    WORKORDER_LIST_KEYS = {
        "primary_key",
        "source_priority",
        "missing_tokens",
        "include_table_ids",
        "drop_columns",
    }
    WORKORDER_COMPLEX_LIST_OF_DICTS_KEYS = {
        "summary_checks",
        "cross_column_rules",
        "joins",
    }
    WORKORDER_COMPLEX_DICT_KEYS = {
        "summary_row_selectors",
        "file_overrides",
        "table_roles",
        "table_operations",
        "plot_spec",
        "contract_exports",
    }
    WORKORDER_KEY_ALIASES = {
        "primary_keys": "primary_key",
        "pk": "primary_key",
        "主键": "primary_key",
        "output_file": "output_csv_name",
        "target_csv": "output_csv_name",
        "cleaned_csv_name": "output_csv_name",
        "duplicate_policy": "conflict_policy",
        "dedup_policy": "dedup_strategy",
        "unit_precedence": "unit_source_precedence",
        "table_joins": "joins",
        "visual_evidence": "plot_spec",
    }
    WORKORDER_TOP_KEYS = (
        "primary_key",
        "normalize_pk_case",
        "normalize_pk_delimiters",
        "dedup_strategy",
        "source_priority",
        "merge_complementary_duplicates",
        "dedup_numeric_rel_tolerance",
        "dedup_numeric_abs_tolerance",
        "allow_full_row_dedup_without_pk",
        "conflict_policy",
        "summary_row_policy",
        "summary_row_selectors",
        "summary_checks",
        "censor_policy",
        "emit_companion_status_columns",
        "emit_companion_status_columns_in_main_csv",
        "qc_violation_policy",
        "allow_aqueous_ppm",
        "repair_float_artifacts",
        "render_stratum_plot",
        "plot_spec",
        "contract_exports",
        "number_locale",
        "date_order_preference",
        "target_timezone",
        "missing_tokens",
        "unit_source_precedence",
        "unit_conversions",
        "custom_unit_conversions",
        "cross_column_rules",
        "output_csv_name",
        "include_table_ids",
        "table_roles",
        "table_operations",
        "joins",
        "drop_columns",
        "file_overrides",
    )

    def _record_resolution(
        locator: str,
        target: str,
        normalized_value: Any,
        disposition: str,
        detail: str = "",
    ) -> None:
        if disposition == "applied":
            prev_idx = active_rule_locators.get(target)
            if prev_idx is not None and 0 <= prev_idx < len(instruction_resolutions):
                prev = instruction_resolutions[prev_idx]
                if prev["disposition"] == "applied" and prev["normalized_value"] != normalized_value:
                    prev["disposition"] = "superseded"
                    prev["superseded_by"] = locator
            active_rule_locators[target] = len(instruction_resolutions)
        instruction_resolutions.append(
            {
                "locator": locator,
                "target": target,
                "normalized_value": normalized_value,
                "disposition": disposition,
                "detail": detail,
            }
        )

    def _normalize_unit_conversions_obj(raw_uc: Any, locator: str) -> list[dict[str, Any]]:
        if isinstance(raw_uc, str):
            ok_p, parsed_p = _try_parse_structured_value(raw_uc)
            if not ok_p or not isinstance(parsed_p, (list, dict)):
                parse_diagnostics.append(
                    {"path": locator, "severity": "fatal", "issue": f"Malformed unit_conversions value: {raw_uc!r}"}
                )
                return []
            raw_uc = parsed_p
        out_uc: list[dict[str, Any]] = []
        if isinstance(raw_uc, list):
            for idx_u, item in enumerate(raw_uc):
                if isinstance(item, dict):
                    out_uc.append(dict(item))
                else:
                    parse_diagnostics.append(
                        {"path": locator, "severity": "fatal", "issue": f"unit_conversions[{idx_u}] must be an object, got {item!r}"}
                    )
        elif isinstance(raw_uc, dict):
            for k_u, v_u in raw_uc.items():
                if isinstance(v_u, dict):
                    rec_u = dict(v_u)
                    if "->" in str(k_u):
                        a, b = str(k_u).split("->", 1)
                        rec_u.setdefault("from", a.strip())
                        rec_u.setdefault("to", b.strip())
                    else:
                        rec_u.setdefault("from", str(k_u).strip())
                    out_uc.append(rec_u)
                elif "->" in str(k_u):
                    a, b = str(k_u).split("->", 1)
                    out_uc.append({"from": a.strip(), "to": b.strip(), "factor": v_u})
                else:
                    parse_diagnostics.append(
                        {"path": locator, "severity": "fatal", "issue": f"Unrecognized unit_conversions entry {k_u!r}: {v_u!r}"}
                    )
        else:
            parse_diagnostics.append(
                {"path": locator, "severity": "fatal", "issue": f"unit_conversions must be list or object, got {type(raw_uc).__name__}"}
            )
        return out_uc

    def _set_workorder_key(raw_k: str, raw_v: Any, locator: str) -> bool:
        norm_k = re.sub(r"[\s\-]+", "_", raw_k.strip().lower())
        norm_k = WORKORDER_KEY_ALIASES.get(norm_k, norm_k)
        if norm_k in ("allow_imputation", "impute_missing", "imputation_policy"):
            b_val, b_err = parse_bool_strict(raw_v, default=False)
            is_imp = b_val or str(raw_v).strip().lower() in {"mean", "median", "mode", "interpolate", "knn"}
            if is_imp or b_err:
                msg = f"Rejected unauthorized imputation setting {raw_k}={raw_v!r} per Organizer Revision 2."
                parse_diagnostics.append({"path": locator, "severity": "fatal", "issue": msg})
                _record_resolution(locator, f"workorder.{norm_k}", False, "blocked", msg)
            else:
                _record_resolution(locator, f"workorder.{norm_k}", False, "applied", "Imputation explicitly disabled.")
            return True

        if norm_k not in WORKORDER_TOP_KEYS or raw_v is None:
            return False

        if norm_k in ("unit_conversions", "custom_unit_conversions"):
            parsed_uc = _normalize_unit_conversions_obj(raw_v, locator)
            workorder_rules.setdefault("custom_unit_conversions", []).extend(parsed_uc)
            _record_resolution(locator, "workorder.custom_unit_conversions", parsed_uc, "applied")
            return True

        if norm_k in WORKORDER_BOOL_KEYS:
            default_b = WORKORDER_BOOL_DEFAULTS.get(norm_k, False)
            b_val, b_err = parse_bool_strict(raw_v, default=default_b)
            if b_err:
                parse_diagnostics.append(
                    {"path": locator, "severity": "fatal", "issue": f"Invalid boolean for '{norm_k}': {raw_v!r} ({b_err})"}
                )
                _record_resolution(locator, f"workorder.{norm_k}", raw_v, "blocked", b_err)
                return True
            workorder_rules[norm_k] = b_val
            _record_resolution(locator, f"workorder.{norm_k}", b_val, "applied")
            return True

        if norm_k in WORKORDER_COMPLEX_LIST_OF_DICTS_KEYS:
            ok_c, val_c = _try_parse_structured_value(raw_v)
            if not ok_c or not isinstance(val_c, list) or not all(isinstance(x, dict) for x in val_c):
                msg = f"Expected JSON/YAML list of objects for '{norm_k}', got {raw_v!r}"
                parse_diagnostics.append({"path": locator, "severity": "fatal", "issue": msg})
                _record_resolution(locator, f"workorder.{norm_k}", raw_v, "blocked", msg)
                return True
            workorder_rules[norm_k] = val_c
            _record_resolution(locator, f"workorder.{norm_k}", val_c, "applied")
            return True

        if norm_k in WORKORDER_COMPLEX_DICT_KEYS:
            ok_c, val_c = _try_parse_structured_value(raw_v)
            if not ok_c or not isinstance(val_c, dict):
                msg = f"Expected JSON/YAML object for '{norm_k}', got {raw_v!r}"
                parse_diagnostics.append({"path": locator, "severity": "fatal", "issue": msg})
                _record_resolution(locator, f"workorder.{norm_k}", raw_v, "blocked", msg)
                return True
            workorder_rules[norm_k] = val_c
            _record_resolution(locator, f"workorder.{norm_k}", val_c, "applied")
            return True

        if norm_k == "primary_key":
            if isinstance(raw_v, list):
                pk_out = [str(x).strip() for x in raw_v if str(x).strip()]
            elif isinstance(raw_v, str) and raw_v.strip().lower() in {"[]", "none", "null", "false", "disabled", "无"}:
                pk_out = []
            else:
                pk_out, l_diags = parse_list_tokens_with_diag(raw_v)
                for ld in l_diags:
                    parse_diagnostics.append({"path": locator, "severity": "fatal", "issue": f"primary_key list syntax error: {ld}"})
            workorder_rules["primary_key"] = pk_out
            _record_resolution(locator, "workorder.primary_key", pk_out, "applied")
            return True

        if norm_k in WORKORDER_LIST_KEYS:
            lst_out, l_diags = parse_list_tokens_with_diag(raw_v)
            for ld in l_diags:
                parse_diagnostics.append({"path": locator, "severity": "fatal", "issue": f"{norm_k} list syntax error: {ld}"})
            workorder_rules[norm_k] = lst_out
            _record_resolution(locator, f"workorder.{norm_k}", lst_out, "applied")
            return True

        workorder_rules[norm_k] = raw_v
        _record_resolution(locator, f"workorder.{norm_k}", raw_v, "applied")
        return True

    def _ingest_field_entry(raw_entry: dict[str, Any], locator: str = "rules") -> None:
        entry = {str(k).strip(): v for k, v in raw_entry.items() if k is not None}
        low_to_orig = {k.lower(): k for k in entry}
        NONE_PLACEHOLDERS = {"-", "—", "–", "none", "na", "n/a", "null", "无"}

        def _get_any(*cands: str) -> Any:
            for c in cands:
                orig_k = low_to_orig.get(c.lower())
                if orig_k is not None:
                    val = entry[orig_k]
                    if val is not None and str(val).strip() != "":
                        return val
            return None

        def _is_meaningful(val: Any) -> bool:
            return val is not None and str(val).strip() != "" and str(val).strip().lower() not in NONE_PLACEHOLDERS

        metric_name = _get_any("metric_id", "metric_code", "metric", "指标编码", "指标")
        fname_val = _get_any("field", "column", "col_name", "field_name", "column_name", "字段", "列名", "字段名")
        if fname_val is None and (metric_name is not None or ".metrics." in locator or ".metrics[" in locator):
            fname_val = metric_name if metric_name is not None else _get_any("name", "variable", "变量名")
            if fname_val is not None:
                metric_sources.setdefault(str(fname_val).strip(), []).append(locator)
        if fname_val is None:
            fname_val = _get_any("name", "variable", "变量名")
        if fname_val is None:
            return
        fname = str(fname_val).strip()
        rec = extracted_fields.setdefault(fname, {"name": fname})

        raw_a = _get_any("aliases", "source_columns", "raw_names", "abbr", "别名", "原始列名", "缩写")
        if raw_a is not None:
            alist, a_diags = parse_list_tokens_with_diag(raw_a)
            for ad in a_diags:
                parse_diagnostics.append(
                    {"path": locator, "field": fname, "severity": "fatal", "issue": f"Malformed aliases list {raw_a!r}: {ad}"}
                )
            rec["aliases"] = list(dict.fromkeys(rec.get("aliases", []) + [str(x) for x in alist if str(x)]))

        t_val = _get_any("type", "dtype", "data_type", "类型", "数据类型")
        if _is_meaningful(t_val):
            new_t = str(t_val).strip().lower()
            if "type" in rec and rec["type"] != new_t:
                parse_diagnostics.append(
                    {"path": locator, "field": fname, "severity": "fatal", "issue": f"Conflicting type '{rec['type']}' vs '{new_t}'"}
                )
            rec["type"] = new_t

        loc_val = _get_any("number_locale", "locale", "numeric_locale", "数字格式")
        if _is_meaningful(loc_val):
            nl = str(loc_val).strip().lower()
            if nl not in ("auto", "standard", "eu"):
                parse_diagnostics.append(
                    {"path": locator, "field": fname, "severity": "fatal", "issue": f"Invalid field number_locale '{nl}' (expected auto|standard|eu)"}
                )
            else:
                rec["number_locale"] = nl

        field_locale = str(rec.get("number_locale") or "auto")

        su_val = _get_any("source_unit", "raw_unit", "input_unit", "default_source_unit", "原始单位", "源单位")
        if _is_meaningful(su_val):
            s_u = str(su_val).strip()
            if s_u.lower() not in {"dimensionless", "无量纲"}:
                rec["source_unit"] = s_u

        tu_val = _get_any("target_unit", "standard_unit", "canonical_unit", "目标单位", "标准单位")
        if tu_val is None:
            tu_val = _get_any("unit", "单位")
        if _is_meaningful(tu_val):
            uval = str(tu_val).strip()
            if uval.lower() not in {"dimensionless", "无量纲"}:
                if "target_unit" in rec and rec["target_unit"] != uval:
                    parse_diagnostics.append(
                        {"path": locator, "field": fname, "severity": "fatal", "issue": f"Conflicting target_unit '{rec['target_unit']}' vs '{uval}'"}
                    )
                rec["target_unit"] = uval

        uc_val = _get_any("unit_column", "unit_col", "单位列")
        if _is_meaningful(uc_val):
            rec["unit_column"] = str(uc_val).strip()

        up_val = _get_any("unit_source_precedence", "unit_precedence", "authoritative_unit_source", "单位优先级")
        if _is_meaningful(up_val):
            rec["unit_source_precedence"] = str(up_val).strip().lower()

        dp_val = _get_any("decimal_places", "decimals", "小数位")
        if _is_meaningful(dp_val):
            dp_s = str(dp_val).strip()
            if dp_s.lstrip("+").isdigit():
                rec["decimal_places"] = int(dp_s)
            else:
                parse_diagnostics.append(
                    {"path": locator, "field": fname, "severity": "fatal", "issue": f"Invalid non-integer decimal_places: {dp_val!r}"}
                )
        elif _is_meaningful(_get_any("precision", "精度")):
            p_raw = str(_get_any("precision", "精度")).strip()
            if p_raw.isdigit():
                rec.setdefault("decimal_places", int(p_raw))

        min_raw = _get_any("min", "min_value", "lower_bound", "physical_min", "下限", "最小值")
        if _is_meaningful(min_raw):
            try:
                ms, mu = _parse_numeric_with_optional_unit(min_raw, number_locale=field_locale)
                rec["min_value"] = ms
                if mu:
                    rec["min_unit"] = mu
            except ValueError:
                parse_diagnostics.append({"path": locator, "field": fname, "severity": "fatal", "issue": f"Non-numeric min_value: {min_raw!r}"})

        exp_min_u = _get_any("min_unit", "min_value_unit", "lower_bound_unit")
        if _is_meaningful(exp_min_u):
            rec["min_unit"] = str(exp_min_u).strip()

        max_raw = _get_any("max", "max_value", "upper_bound", "physical_max", "上限", "最大值")
        if _is_meaningful(max_raw):
            try:
                xs, xu = _parse_numeric_with_optional_unit(max_raw, number_locale=field_locale)
                rec["max_value"] = xs
                if xu:
                    rec["max_unit"] = xu
            except ValueError:
                parse_diagnostics.append({"path": locator, "field": fname, "severity": "fatal", "issue": f"Non-numeric max_value: {max_raw!r}"})

        exp_max_u = _get_any("max_unit", "max_value_unit", "upper_bound_unit")
        if _is_meaningful(exp_max_u):
            rec["max_unit"] = str(exp_max_u).strip()

        for inc_key in ("min_inclusive", "max_inclusive"):
            orig_ik = low_to_orig.get(inc_key)
            if orig_ik is not None and _is_meaningful(entry[orig_ik]):
                b_inc, err_inc = parse_bool_strict(entry[orig_ik], default=True)
                if err_inc:
                    parse_diagnostics.append(
                        {"path": locator, "field": fname, "severity": "fatal", "issue": f"Invalid boolean for {inc_key}: {entry[orig_ik]!r}"}
                    )
                else:
                    rec[inc_key] = b_inc

        rng_val = _get_any("range", "valid_range", "取值范围", "物理范围")
        if isinstance(rng_val, (list, tuple)) and len(rng_val) == 2:
            if rng_val[0] is not None:
                ms, mu = _parse_numeric_with_optional_unit(rng_val[0], number_locale=field_locale)
                rec.setdefault("min_value", ms)
                if mu:
                    rec.setdefault("min_unit", mu)
            if rng_val[1] is not None:
                xs, xu = _parse_numeric_with_optional_unit(rng_val[1], number_locale=field_locale)
                rec.setdefault("max_value", xs)
                if xu:
                    rec.setdefault("max_unit", xu)
        elif isinstance(rng_val, str) and _is_meaningful(rng_val):
            rs = rng_val.strip()
            m_rng = re.match(
                rf"^\s*([\[\(])?\s*({NUM_LEXEME_PART})\s*(?:,|~|–|—|\.\.|to|(?<=\d)\s*-\s*(?=[+-]?\d|\.\d))\s*({NUM_LEXEME_PART})\s*([\]\)])?\s*$",
                rs,
                re.IGNORECASE,
            )
            if m_rng:
                try:
                    rec.setdefault("min_value", Decimal_safe_str(m_rng.group(2), number_locale=field_locale))
                    rec.setdefault("max_value", Decimal_safe_str(m_rng.group(3), number_locale=field_locale))
                    if m_rng.group(1) == "(":
                        rec.setdefault("min_inclusive", False)
                    if m_rng.group(4) == ")":
                        rec.setdefault("max_inclusive", False)
                except ValueError:
                    parse_diagnostics.append({"path": locator, "field": fname, "severity": "fatal", "issue": f"Malformed range endpoints: {rs!r}"})
            else:
                m_cmp = re.match(rf"^\s*(>=|<=|>|<|≥|≤)\s*({NUM_LEXEME_PART})\s*({UNIT_TAIL_PATTERN})\s*$", rs)
                if m_cmp:
                    op_r = m_cmp.group(1)
                    b_r = Decimal_safe_str(m_cmp.group(2), number_locale=field_locale)
                    u_r = m_cmp.group(3).strip() or None
                    if op_r in (">=", "≥", ">"):
                        rec.setdefault("min_value", b_r)
                        if u_r:
                            rec.setdefault("min_unit", u_r)
                        if op_r == ">":
                            rec.setdefault("min_inclusive", False)
                    else:
                        rec.setdefault("max_value", b_r)
                        if u_r:
                            rec.setdefault("max_unit", u_r)
                        if op_r == "<":
                            rec.setdefault("max_inclusive", False)

        mw_raw = _get_any("mw_g_per_mol", "mw", "molecular_weight", "molar_mass", "分子量")
        if _is_meaningful(mw_raw):
            try:
                mws, mwu = _parse_numeric_with_optional_unit(mw_raw, number_locale=field_locale)
                rec["mw_g_per_mol"] = mws
                if mwu:
                    rec["mw_unit"] = mwu
            except ValueError:
                parse_diagnostics.append({"path": locator, "field": fname, "severity": "fatal", "issue": f"Non-numeric mw_g_per_mol: {mw_raw!r}"})

        exp_mw_u = _get_any("mw_unit", "molecular_weight_unit", "molar_mass_unit")
        if _is_meaningful(exp_mw_u):
            rec["mw_unit"] = str(exp_mw_u).strip()

        for lim_field, cands in (
            ("lod", ("lod", "detection_limit", "检出限")),
            ("loq", ("loq", "quantification_limit", "定量限")),
            ("uloq", ("uloq", "upper_quantification_limit", "定量上限")),
        ):
            lraw = _get_any(*cands)
            if _is_meaningful(lraw):
                try:
                    ls, lu = _parse_numeric_with_optional_unit(lraw, number_locale=field_locale)
                    rec[lim_field] = ls
                    if lu:
                        rec[f"{lim_field}_unit"] = lu
                except ValueError as exc:
                    parse_diagnostics.append({"path": locator, "field": fname, "severity": "fatal", "issue": f"Malformed {lim_field}={lraw!r}: {exc}"})
            exp_lu = _get_any(f"{lim_field}_unit", f"{lim_field}单位")
            if _is_meaningful(exp_lu):
                rec[f"{lim_field}_unit"] = str(exp_lu).strip()

        qc_val = _get_any("qc_violation_policy", "qc_policy", "outlier_policy", "异常处置")
        if _is_meaningful(qc_val):
            rec["qc_violation_policy"] = str(qc_val).strip()

        cp_val = _get_any("censor_policy", "检出限处置")
        if _is_meaningful(cp_val):
            rec["censor_policy"] = str(cp_val).strip()

        av_val = _get_any("allowed_values", "enum", "允许值")
        if _is_meaningful(av_val):
            av_list, av_d = parse_list_tokens_with_diag(av_val)
            for d_msg in av_d:
                parse_diagnostics.append({"path": locator, "field": fname, "severity": "fatal", "issue": f"allowed_values syntax: {d_msg}"})
            rec["allowed_values"] = av_list

        ag_val = _get_any("aggregation_rule", "agg_rule", "summary_agg", "汇总方式")
        if _is_meaningful(ag_val):
            rec["aggregation_rule"] = str(ag_val).strip().lower()

        pb_val = _get_any("ppm_basis", "ratio_basis")
        if _is_meaningful(pb_val):
            rec["ppm_basis"] = str(pb_val).strip().lower()

        mt_val = _get_any("missing_tokens", "缺失标记")
        if mt_val is not None:
            rec["missing_tokens"] = parse_list_tokens(mt_val)
        it_val = _get_any("invalid_tokens", "无效标记")
        if it_val is not None:
            rec["invalid_tokens"] = parse_list_tokens(it_val)
        ndt_val = _get_any("not_detected_tokens", "nd_tokens", "未检出标记")
        if ndt_val is not None:
            rec["not_detected_tokens"] = parse_list_tokens(ndt_val)

        dns_key = low_to_orig.get("disable_negative_sentinels")
        if dns_key is not None and _is_meaningful(entry[dns_key]):
            b_dns, err_dns = parse_bool_strict(entry[dns_key], default=False)
            if err_dns:
                parse_diagnostics.append(
                    {"path": locator, "field": fname, "severity": "fatal", "issue": f"Invalid disable_negative_sentinels: {entry[dns_key]!r}"}
                )
            else:
                rec["disable_negative_sentinels"] = b_dns

        val_pk = _get_any("primary_key", "is_primary_key", "pk", "主键", "是否主键")
        if _is_meaningful(val_pk):
            if str(val_pk).strip().lower() in {"pk", "主键"}:
                rec["is_primary_key"] = True
            else:
                b_pk, err_pk = parse_bool_strict(val_pk, default=False)
                if err_pk:
                    parse_diagnostics.append(
                        {"path": locator, "field": fname, "severity": "fatal", "issue": f"Invalid is_primary_key: {val_pk!r}"}
                    )
                else:
                    rec["is_primary_key"] = b_pk

        _record_resolution(locator, f"field.{fname}", dict(rec), "applied")

    def _ingest_rule_table_rows(headers: list[str], rows: list[dict[str, str]], locator: str) -> bool:
        low_hdrs = {str(h).strip().lower() for h in headers if str(h).strip()}
        if _is_dictionary_headers(low_hdrs):
            for idx_r, r in enumerate(rows, start=1):
                _ingest_field_entry(r, locator=f"{locator}#row{idx_r}")
            return True
        if _is_unit_conversion_headers(low_hdrs):
            for idx_r, r in enumerate(rows, start=1):
                low_r = {k.strip().lower(): v for k, v in r.items() if k}
                u_from = low_r.get("from") or low_r.get("from_unit") or low_r.get("source_unit") or low_r.get("raw_unit") or low_r.get("原单位") or low_r.get("源单位")
                u_to = low_r.get("to") or low_r.get("to_unit") or low_r.get("target_unit") or low_r.get("目标单位")
                fac = low_r.get("factor") or low_r.get("scale") or low_r.get("multiplier") or low_r.get("系数") or low_r.get("换算系数") or low_r.get("倍率") or "1"
                off = low_r.get("offset") or low_r.get("偏移") or "0"
                scope_col = low_r.get("column") or low_r.get("field") or low_r.get("metric") or low_r.get("variable") or low_r.get("列名") or low_r.get("指标") or low_r.get("字段")
                rule_id_val = low_r.get("rule_id") or low_r.get("id") or low_r.get("规则编号")
                if u_from and u_to:
                    conv_rec: dict[str, Any] = {
                        "from": str(u_from).strip(),
                        "to": str(u_to).strip(),
                        "factor": str(fac).strip(),
                        "offset": str(off).strip(),
                    }
                    if scope_col and str(scope_col).strip().lower() not in {"", "-", "—", "*", "all", "none", "na"}:
                        conv_rec["column"] = str(scope_col).strip()
                    if rule_id_val and str(rule_id_val).strip().lower() not in {"", "-", "—", "none", "na"}:
                        conv_rec["rule_id"] = str(rule_id_val).strip()
                    workorder_rules.setdefault("custom_unit_conversions", []).append(conv_rec)
                    _record_resolution(f"{locator}#row{idx_r}", "workorder.custom_unit_conversions", conv_rec, "applied")
            return True
        if _is_workorder_kv_headers(low_hdrs):
            k_col = next(h for h in headers if h.strip().lower() in {"rule", "key", "parameter", "setting", "option", "item", "规则", "参数", "配置", "配置项", "项目"})
            v_col = next(h for h in headers if h.strip().lower() in {"value", "action", "policy", "setting_value", "取值", "策略", "处置", "值"})
            for idx_r, r in enumerate(rows, start=1):
                rk, rv = str(r.get(k_col, "")).strip(), str(r.get(v_col, "")).strip()
                row_loc = f"{locator}#row{idx_r}"
                if rk and not _set_workorder_key(rk, rv, row_loc):
                    unconsumed_instructions.append({"locator": row_loc, "heading": "workorder_kv_table", "text": f"{rk}: {rv}"})
                    _record_resolution(row_loc, f"unrecognized.{rk}", rv, "needs_mapping", "Unrecognized KV workorder rule.")
            return True
        return False

    CASE_METADATA_IGNORE_KEYS = {
        "case_id", "id", "title", "name", "description", "prompt", "instructions",
        "output_contract", "schema", "json_schema", "output_schema", "result_schema",
        "resources", "inputs", "input_files", "data_files", "files", "datasets", "tables",
        "workorder_path", "dictionary_path", "db_path", "sqlite_path", "database",
    }

    def _ingest_structured_obj(obj: Any, source_label: str) -> None:
        if isinstance(obj, list):
            if obj and all(isinstance(x, dict) for x in obj):
                sample_keys = {str(k).lower() for item in obj for k in item.keys()}
                if _is_unit_conversion_headers(sample_keys):
                    parsed_ucs = _normalize_unit_conversions_obj(obj, source_label)
                    workorder_rules.setdefault("custom_unit_conversions", []).extend(parsed_ucs)
                    _record_resolution(source_label, "workorder.custom_unit_conversions", parsed_ucs, "applied")
                elif _is_dictionary_headers(sample_keys) or (
                    (sample_keys & {"field", "column", "col_name", "字段", "列名"})
                    and not (sample_keys & {"value", "result", "sample_id", "station_id"})
                ):
                    for idx_i, item in enumerate(obj, start=1):
                        _ingest_field_entry(item, locator=f"{source_label}[{idx_i}]")
                else:
                    txt_u = json.dumps(obj, ensure_ascii=False)
                    unconsumed_instructions.append({"locator": source_label, "heading": "unrecognized_record_list", "text": txt_u})
                    _record_resolution(source_label, "unrecognized.record_list", obj, "needs_mapping")
        elif isinstance(obj, dict):
            container_keys = {"fields", "columns", "dictionary", "data_dictionary", "metrics", "variables"}
            nested_wo_keys = {"workorder", "cleaning_workorder", "cleaning_rules", "qc_rules", "rules"}
            for k in container_keys:
                sub = obj.get(k)
                if isinstance(sub, list):
                    for idx_i, item in enumerate(sub, start=1):
                        if isinstance(item, dict):
                            _ingest_field_entry(item, locator=f"{source_label}.{k}[{idx_i}]")
                elif isinstance(sub, dict):
                    if k in ("dictionary", "data_dictionary") and any(nk in sub for nk in ("fields", "columns", "metrics", "variables")):
                        _ingest_structured_obj(sub, f"{source_label}.{k}")
                    else:
                        for fn, fspec in sub.items():
                            if isinstance(fspec, dict):
                                merged = dict(fspec)
                                merged.setdefault("name", fn)
                                _ingest_field_entry(merged, locator=f"{source_label}.{k}.{fn}")
            for nested_wo in nested_wo_keys:
                sub_wo = obj.get(nested_wo)
                if isinstance(sub_wo, dict):
                    _ingest_structured_obj(sub_wo, f"{source_label}.{nested_wo}")
                elif isinstance(sub_wo, list):
                    _ingest_structured_obj(sub_wo, f"{source_label}.{nested_wo}")
            for rk, rv in obj.items():
                if rk in container_keys or rk in nested_wo_keys:
                    continue
                if source_label == "case.json" and rk in CASE_METADATA_IGNORE_KEYS:
                    continue
                item_loc = f"{source_label}.{rk}"
                if not _set_workorder_key(str(rk), rv, item_loc):
                    val_repr = json.dumps(rv, ensure_ascii=False) if isinstance(rv, (dict, list)) else str(rv)
                    unconsumed_instructions.append(
                        {"locator": item_loc, "heading": "unrecognized_structured_key", "key": str(rk), "text": f"{rk}: {val_repr}"}
                    )
                    _record_resolution(item_loc, f"unrecognized.{rk}", rv, "needs_mapping", "Unrecognized structured workorder key.")

    def _parse_prose_and_markdown_doc(txt: str, source_path: Path) -> None:
        norm_lines = txt.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        consumed_lines: set[int] = set()

        # 1. Extract fenced JSON/YAML structured blocks
        i = 0
        while i < len(norm_lines):
            m_fence = re.match(r"^\s*```(json|yaml|yml)\s*$", norm_lines[i], re.IGNORECASE)
            if m_fence:
                lang = m_fence.group(1).lower()
                start_ln = i + 1
                end_idx = i + 1
                block_buf: list[str] = []
                while end_idx < len(norm_lines) and not re.match(r"^\s*```\s*$", norm_lines[end_idx]):
                    block_buf.append(norm_lines[end_idx])
                    end_idx += 1
                close_ln = min(len(norm_lines), end_idx + 1)
                for ln_no in range(start_ln, close_ln + 1):
                    consumed_lines.add(ln_no)
                raw_block = "\n".join(block_buf)
                loc = f"{source_path.name}:L{start_ln}-L{close_ln}"
                try:
                    if lang == "json":
                        _ingest_structured_obj(json.loads(raw_block), loc)
                    else:
                        import yaml  # type: ignore

                        _ingest_structured_obj(yaml.safe_load(raw_block), loc)
                except Exception as exc:
                    parse_diagnostics.append({"path": str(source_path), "severity": "fatal", "issue": f"fenced_{lang}_error({loc}):{exc}"})
                i = end_idx + 1
                continue
            i += 1

        # 2. Extract GFM pipe tables — consume ONLY `min(lnums)..max(lnums)` inclusive (NEVER `max(lnums) + 1`!)
        for mt in extract_markdown_tables(txt):
            hdrs = mt["headers"]
            lnums = mt.get("line_numbers") or []
            loc = f"{source_path.name}:L{min(lnums)}-L{max(lnums)}" if lnums else source_path.name
            dict_rows = [dict(zip(hdrs, r)) for r in mt["rows"] if len(r) == len(hdrs)]
            if _ingest_rule_table_rows(hdrs, dict_rows, loc) and lnums:
                for ln_no in range(min(lnums), max(lnums) + 1):
                    consumed_lines.add(ln_no)

        # 3. Parse explicit Key: Value lines and preserve ALL remaining prose instructions (including task.md & >1500 chars!)
        cur_heading = ""
        chunk_lines: list[tuple[int, str]] = []

        def _flush_chunk() -> None:
            nonlocal chunk_lines
            if not chunk_lines:
                return
            s_ln, e_ln = chunk_lines[0][0], chunk_lines[-1][0]
            joined = "\n".join(t for _, t in chunk_lines).strip()
            if joined:
                loc_c = f"{source_path.name}:L{s_ln}-L{e_ln}"
                unconsumed_instructions.append(
                    {
                        "path": str(source_path),
                        "locator": loc_c,
                        "heading": cur_heading,
                        "text": joined,
                    }
                )
                _record_resolution(loc_c, "prose_instruction", joined, "needs_mapping", f"Heading: {cur_heading or '(root)'}")
            chunk_lines = []

        for idx_0, line in enumerate(norm_lines):
            ln_no = idx_0 + 1
            if ln_no in consumed_lines:
                _flush_chunk()
                continue
            s = line.strip()
            if not s:
                _flush_chunk()
                continue
            if s.startswith("#"):
                _flush_chunk()
                cur_heading = s.lstrip("#").strip()
                continue
            m_kv = re.match(r"^(?:[-*]\s*)?`?([A-Za-z_][A-Za-z0-9_\s\-]{1,45}|[\u4e00-\u9fff]{2,10})`?\s*[:：=]\s*(.+)$", s)
            if m_kv:
                val_candidate = m_kv.group(2).strip()
                if val_candidate.startswith("`") and val_candidate.endswith("`") and len(val_candidate) >= 2:
                    val_candidate = val_candidate[1:-1].strip()
                if _set_workorder_key(m_kv.group(1), val_candidate, f"{source_path.name}:L{ln_no}"):
                    _flush_chunk()
                    continue
            chunk_lines.append((ln_no, s))
        _flush_chunk()

    if isinstance(case_data, dict):
        _ingest_structured_obj(case_data, "case.json")

    seen_doc_paths: set[str] = set()
    for p in doc_paths:
        if not p.is_file():
            continue
        rp = str(p.resolve())
        if rp in seen_doc_paths:
            continue
        seen_doc_paths.add(rp)
        ext = p.suffix.lower()
        if ext in {".xlsx", ".xlsm", ".db", ".sqlite", ".sqlite3"}:
            continue

        try:
            dec = decode_bytes_with_provenance(p.read_bytes())
        except OSError as exc:
            parse_diagnostics.append({"path": str(p), "severity": "fatal", "issue": f"read_error:{exc}"})
            continue
        txt = dec["text"]
        raw_excerpts.append({"path": str(p), "encoding": dec["encoding"], "preview": txt[:4000]})
        if ext == ".json":
            try:
                _ingest_structured_obj(json.loads(txt), p.name)
            except Exception as exc:
                parse_diagnostics.append({"path": str(p), "severity": "fatal", "issue": f"malformed_json:{exc}"})
        elif ext in {".yaml", ".yml"}:
            try:
                import yaml  # type: ignore

                _ingest_structured_obj(yaml.safe_load(txt), p.name)
            except ImportError:
                parse_diagnostics.append({"path": str(p), "severity": "fatal", "issue": "pyyaml_not_installed_for_yaml_rules"})
            except Exception as exc:
                parse_diagnostics.append({"path": str(p), "severity": "fatal", "issue": f"malformed_yaml:{exc}"})
        elif ext in {".csv", ".tsv"}:
            try:
                for tbl in load_tabular_source(p):
                    if tbl.get("rejected_malformed_rows", 0) > 0:
                        parse_diagnostics.append(
                            {
                                "path": str(p),
                                "severity": "fatal",
                                "issue": f"Rule table '{p.name}' contains {tbl['rejected_malformed_rows']} ragged/malformed rows.",
                            }
                        )
                    row_dicts = [r["cells"] for r in tbl.get("rows", [])]
                    if not _ingest_rule_table_rows(tbl.get("headers", []), row_dicts, p.name):
                        for idx_r, r in enumerate(row_dicts, start=1):
                            _ingest_field_entry(r, locator=f"{p.name}#row{idx_r}")
            except Exception as exc:
                parse_diagnostics.append({"path": str(p), "severity": "fatal", "issue": f"csv_dictionary_parse_error:{exc}"})
        elif ext in {".md", ".txt"}:
            _parse_prose_and_markdown_doc(txt, p)

    for rtbl in extra_rule_tables or []:
        loc = f"{Path(rtbl.get('source_path', 'table')).name}#{rtbl.get('table_id', '')}"
        if rtbl.get("rejected_malformed_rows", 0) > 0:
            parse_diagnostics.append(
                {
                    "path": str(rtbl.get("source_path", loc)),
                    "severity": "fatal",
                    "issue": f"Rule sheet/table '{loc}' contains {rtbl['rejected_malformed_rows']} ragged/malformed rows.",
                }
            )
        row_dicts = [r["cells"] for r in rtbl.get("rows", [])]
        _ingest_rule_table_rows(rtbl.get("headers", []), row_dicts, loc)

    return {
        "fields": extracted_fields,
        "metric_sources": metric_sources,
        "workorder_rules": workorder_rules,
        "instruction_resolutions": instruction_resolutions,
        "unconsumed_workorder_instructions": unconsumed_instructions,
        "rule_parse_diagnostics": parse_diagnostics,
        "document_excerpts": raw_excerpts,
    }


def extract_pdf_overview(pdf_path: Path) -> dict[str, Any]:
    """Extract text & detected tables from reference PDF if present in case materials."""
    pages_out: list[dict[str, Any]] = []
    tables_out: list[dict[str, Any]] = []
    backend = "none"
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        doc = fitz.open(pdf_path)
        backend = "pymupdf"
        for idx, page in enumerate(doc):
            pages_out.append({"page": idx + 1, "text": page.get_text("text")[:6000]})
            if hasattr(page, "find_tables"):
                try:
                    tf = page.find_tables()
                    for t_i, tbl in enumerate(getattr(tf, "tables", []) or []):
                        extracted = tbl.extract()
                        if extracted:
                            tables_out.append(
                                {
                                    "page": idx + 1,
                                    "table_index": t_i + 1,
                                    "rows": [[("" if c is None else str(c).strip()) for c in r] for r in extracted],
                                }
                            )
                except Exception:
                    pass
        doc.close()
    except Exception:
        try:
            import pdfplumber  # type: ignore

            with pdfplumber.open(pdf_path) as pdf:
                backend = "pdfplumber"
                for idx, page in enumerate(pdf.pages):
                    pages_out.append({"page": idx + 1, "text": (page.extract_text() or "")[:6000]})
                    try:
                        for t_i, extracted in enumerate(page.extract_tables() or []):
                            if extracted:
                                tables_out.append(
                                    {
                                        "page": idx + 1,
                                        "table_index": t_i + 1,
                                        "rows": [[("" if c is None else str(c).strip()) for c in r] for r in extracted],
                                    }
                                )
                    except Exception:
                        pass
        except Exception as exc:
            return {"path": str(pdf_path), "backend": backend, "error": str(exc), "pages": [], "tables": []}
    return {
        "path": str(pdf_path),
        "backend": backend,
        "page_count": len(pages_out),
        "table_count": len(tables_out),
        "pages": pages_out,
        "tables": tables_out,
    }


def _compute_canonical_table_ids(
    tables: list[dict[str, Any]],
    base_dir: Path,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Assign collision-free canonical table IDs from source-relative path + sheet/table identity.

    Returns `(alias_to_canonical_id, ambiguous_alias_to_candidates)`.
    """
    base_res = base_dir.resolve() if base_dir.exists() else None
    used_canon: set[str] = set()
    alias_claims: dict[str, list[str]] = {}

    for t in tables:
        sp = Path(t["source_path"])
        try:
            sp_res = sp.resolve()
            rel_p = sp_res.relative_to(base_res) if (base_res and (base_res in sp_res.parents or sp_res.parent == base_res)) else Path(sp.name)
        except Exception:
            rel_p = Path(sp.name)

        rel_posix = rel_p.as_posix()
        t["relative_source_path"] = rel_posix
        no_ext = rel_p.with_suffix("").as_posix()
        path_slug = re.sub(r"[^A-Za-z0-9_]+", "__", no_ext.replace("/", "__").replace("\\", "__")).strip("_") or "table"
        sheet_part = t.get("sheet_or_table_name")
        if sheet_part:
            sheet_slug = re.sub(r"[^A-Za-z0-9_]+", "_", str(sheet_part)).strip("_") or "sheet"
            canon_cand = f"{path_slug}__{sheet_slug}"
        else:
            canon_cand = path_slug

        final_tid = canon_cand
        dup_i = 2
        while final_tid in used_canon:
            final_tid = f"{canon_cand}__{dup_i}"
            dup_i += 1
        used_canon.add(final_tid)

        old_raw_tid = str(t.get("table_id") or "")
        t["table_id"] = final_tid
        t["display_id"] = f"{rel_posix}#{sheet_part}" if sheet_part else rel_posix

        cand_aliases = [
            final_tid,
            t["display_id"],
            rel_posix,
            sp.name,
            sp.stem,
            old_raw_tid,
        ]
        if sheet_part:
            cand_aliases.extend([str(sheet_part), f"{sp.stem}__{sheet_part}", f"{sp.name}#{sheet_part}"])

        dedup_aliases: list[str] = []
        for al in cand_aliases:
            al_s = str(al).strip()
            if al_s and al_s not in dedup_aliases:
                dedup_aliases.append(al_s)
                alias_claims.setdefault(al_s, []).append(final_tid)
                alias_claims.setdefault(al_s.lower(), []).append(final_tid)
        t["candidate_aliases"] = dedup_aliases

    alias_to_canon: dict[str, str] = {}
    ambiguous_aliases: dict[str, list[str]] = {}
    for al_k, claimants in alias_claims.items():
        uniq_c = list(dict.fromkeys(claimants))
        if len(uniq_c) == 1:
            alias_to_canon[al_k] = uniq_c[0]
        else:
            ambiguous_aliases[al_k] = uniq_c

    for t in tables:
        t["legacy_aliases"] = [a for a in t.get("candidate_aliases", []) if a != t["table_id"] and alias_to_canon.get(a) == t["table_id"]]
    return alias_to_canon, ambiguous_aliases


def _suggest_table_role_and_reasons(
    tbl: dict[str, Any],
    all_tables: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    """Suggest a table role with human-readable reasons (NEVER auto-dropping non-rule tables!)."""
    low_hdrs = {str(h).strip().lower() for h in tbl.get("headers", []) if str(h).strip()}
    if _is_dictionary_headers(low_hdrs):
        return "rule_dictionary", ["headers_match_field_schema_dictionary"]
    if _is_unit_conversion_headers(low_hdrs):
        return "rule_unit_conversions", ["headers_match_unit_conversion_ledger"]
    if _is_workorder_kv_headers(low_hdrs):
        return "rule_workorder_kv", ["headers_match_workorder_key_value_table"]

    reasons: list[str] = []
    tid_low = str(tbl.get("table_id") or "").lower()
    sheet_low = str(tbl.get("sheet_or_table_name") or "").lower()
    src_path = str(tbl.get("source_path") or "")

    # Database-qualified foreign-key target check (only within the SAME SQLite file!)
    same_db_fk_sources: list[str] = []
    sq_tname = str(tbl.get("sqlite_table") or "")
    if sq_tname:
        for ot in all_tables:
            if ot.get("table_id") != tbl.get("table_id") and ot.get("source_path") == src_path:
                for fk in ot.get("sqlite_foreign_keys") or []:
                    if str(fk.get("ref_table") or "").lower() == sq_tname.lower():
                        same_db_fk_sources.append(f"{ot['table_id']}.{fk.get('from_col')}->{sq_tname}.{fk.get('to_col')}")
    if same_db_fk_sources:
        reasons.append(f"referenced_by_same_db_foreign_key:{','.join(same_db_fk_sources)}")

    if re.search(
        r"(?:^|_)(?:lookup|codebook|units_ref|unit_map|station_meta|site_meta|station_reference|reference)(?:$|_)",
        sheet_low or tid_low,
    ):
        reasons.append("table_name_suggests_reference_or_dimension")

    if reasons:
        reasons.append("retained_in_inventory_pending_workorder_operation")
        return "candidate_lookup_dimension", reasons

    return "analytical_measurement", ["tabular_observation_or_aggregate_strata"]


def discover_and_profile_inputs(
    case_path: Path | None,
    explicit_inputs: list[Path] | None = None,
    resolved_resources: dict[str, str] | None = None,
    runtime_file_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Discover all input artifacts read-only, build unified table inventory & SHA-256 manifest, and compile rules."""
    candidates: list[Path] = []
    optional_paths: set[str] = set()
    seen_resolved: set[str] = set()
    ingest_errors: list[dict[str, Any]] = []
    descriptor_overrides: dict[str, dict[str, Any]] = {}

    def _register_override(key_name: str, ov: dict[str, Any]) -> None:
        if not key_name or not ov:
            return
        clean_ov = {k: v for k, v in ov.items() if v is not None and str(v).strip() != ""}
        if clean_ov:
            descriptor_overrides.setdefault(key_name.lower(), {}).update(clean_ov)
            descriptor_overrides.setdefault(Path(key_name).name.lower(), {}).update(clean_ov)
            descriptor_overrides.setdefault(Path(key_name).stem.lower(), {}).update(clean_ov)

    def _add_candidate(p: Path, is_explicit: bool = False, is_optional: bool = False) -> None:
        try:
            exists = p.exists()
        except OSError as exc:
            ingest_errors.append(
                {"path": str(p), "severity": "warning" if is_optional else "fatal", "error": f"stat_error:{exc}"}
            )
            return
        if not exists:
            if is_explicit:
                ingest_errors.append(
                    {
                        "path": str(p),
                        "severity": "warning" if is_optional else "fatal",
                        "error": "declared_case_input_not_found" if not is_optional else "optional_input_not_found",
                    }
                )
            return
        if p.is_file():
            rp = str(p.resolve())
            if is_optional:
                optional_paths.add(rp)
            if rp not in seen_resolved:
                seen_resolved.add(rp)
                candidates.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                try:
                    if child.is_file():
                        rp = str(child.resolve())
                        if rp not in seen_resolved:
                            seen_resolved.add(rp)
                            candidates.append(child)
                except OSError as exc:
                    ingest_errors.append({"path": str(child), "severity": "fatal", "error": f"dir_scan_error:{exc}"})

    case_data: dict[str, Any] = {}
    base_dir = Path("/input")
    if case_path and case_path.is_file():
        base_dir = case_path.parent
        _add_candidate(case_path)
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                case_data = loaded
            else:
                ingest_errors.append(
                    {"path": str(case_path), "severity": "fatal", "error": f"case_json_root_must_be_object:{type(loaded).__name__}"}
                )
        except Exception as exc:
            ingest_errors.append({"path": str(case_path), "severity": "fatal", "error": f"case_json_parse_error:{exc}"})

    SKIP_CONTRACT_KEYS = {
        "output_contract", "schema", "json_schema", "output_schema", "result_schema",
        "prompt", "description", "instructions", "case_id", "id", "title",
        "workorder_rules", "cleaning_rules", "qc_rules", "rules", "fields", "columns", "metrics", "variables",
        "summary_checks", "cross_column_rules", "unit_conversions", "custom_unit_conversions",
    }
    PATH_STRING_KEYS = {
        "path", "file", "filepath", "file_path", "source_path", "input_path",
        "workorder_path", "dictionary_path", "db_path", "sqlite_path", "csv_path", "table_path", "reference_path",
    }
    INPUT_COLLECTION_KEYS = {"inputs", "input_files", "data_files", "files", "datasets", "tables"}
    HYBRID_DOC_OR_PATH_KEYS = {"workorder", "cleaning_workorder", "dictionary", "data_dictionary", "database"}
    KNOWN_INPUT_EXTS = {
        ".csv", ".tsv", ".txt", ".dat", ".md", ".json", ".jsonl", ".ndjson",
        ".yaml", ".yml", ".xlsx", ".xlsm", ".db", ".sqlite", ".sqlite3", ".pdf", ".html", ".htm",
    }

    def _resolve_and_add_path_string(raw_s: str, is_declared: bool, is_optional: bool = False) -> None:
        s = raw_s.strip()
        if not s or len(s) >= 260 or "\n" in s or "://" in s or s in (".", "./", "/"):
            return
        if s.startswith("/app/output") or s.startswith("output/"):
            return
        looks_like_file = ("/" in s or "\\" in s or Path(s).suffix.lower() in KNOWN_INPUT_EXTS)
        if not is_declared and not looks_like_file:
            return
        cp = Path(s) if Path(s).is_absolute() else (base_dir / s)
        _add_candidate(cp, is_explicit=is_declared, is_optional=is_optional)

    def _extract_from_descriptor_dict(desc: dict[str, Any]) -> None:
        low_d = {str(k).strip().lower(): v for k, v in desc.items()}
        is_opt = parse_bool_token(low_d.get("optional"), False) or (str(low_d.get("required", "true")).lower() == "false")
        ov_meta: dict[str, Any] = {}
        for mk in ("encoding", "delimiter", "format", "role", "sheet", "number_locale"):
            if low_d.get(mk) is not None:
                ov_meta[mk] = low_d[mk]
        for pk in PATH_STRING_KEYS:
            pv = low_d.get(pk)
            if isinstance(pv, str) and pv.strip():
                _register_override(pv.strip(), ov_meta)
                _resolve_and_add_path_string(pv, is_declared=True, is_optional=is_opt)

    def _walk_json_for_paths(node: Any) -> None:
        """Slot-aware path walker: extracts ONLY genuine path slots, NEVER descriptor metadata or inline rule objects!"""
        if isinstance(node, dict):
            for k, v in node.items():
                kl = str(k).strip().lower()
                if kl in SKIP_CONTRACT_KEYS:
                    continue
                if kl in PATH_STRING_KEYS:
                    is_opt_key = "optional" in kl or "reference" in kl
                    if isinstance(v, str):
                        _resolve_and_add_path_string(v, is_declared=True, is_optional=is_opt_key)
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, str):
                                _resolve_and_add_path_string(item, is_declared=True, is_optional=is_opt_key)
                elif kl in HYBRID_DOC_OR_PATH_KEYS:
                    # Only a string value under `dictionary` / `workorder` is a file path; dicts/lists are inline structured rules!
                    if isinstance(v, str):
                        _resolve_and_add_path_string(v, is_declared=True)
                elif kl in INPUT_COLLECTION_KEYS:
                    if isinstance(v, str):
                        _resolve_and_add_path_string(v, is_declared=True)
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, str):
                                _resolve_and_add_path_string(item, is_declared=True)
                            elif isinstance(item, dict):
                                _extract_from_descriptor_dict(item)
                    elif isinstance(v, dict):
                        if any(str(sk).strip().lower() in PATH_STRING_KEYS for sk in v.keys()):
                            _extract_from_descriptor_dict(v)
                        else:
                            for sub_v in v.values():
                                if isinstance(sub_v, str):
                                    _resolve_and_add_path_string(sub_v, is_declared=True)
                                elif isinstance(sub_v, dict):
                                    _extract_from_descriptor_dict(sub_v)
                else:
                    if isinstance(v, (dict, list)):
                        _walk_json_for_paths(v)
                    elif isinstance(v, str):
                        _resolve_and_add_path_string(v, is_declared=False)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk_json_for_paths(item)

    _walk_json_for_paths(case_data)
    for rname, rpath in (resolved_resources or {}).items():
        _add_candidate(Path(rpath), is_explicit=True)
    for ep in explicit_inputs or []:
        _add_candidate(ep, is_explicit=True)
    if not explicit_inputs and base_dir.is_dir():
        _add_candidate(base_dir)

    # First-pass text rule scan so `file_overrides` from workorder/case/runtime spec apply BEFORE table loading!
    prelim_docs = [
        fp for fp in candidates
        if _classify_input_file_role(fp) in ("data_dictionary", "cleaning_workorder_or_rules", "task_instruction")
        and fp.suffix.lower() not in {".xlsx", ".xlsm", ".db", ".sqlite", ".sqlite3"}
    ]
    prelim_parsed = parse_dictionary_and_workorder_docs(prelim_docs, case_data=case_data)
    file_overrides: dict[str, dict[str, Any]] = dict(descriptor_overrides)
    for ov_source in (prelim_parsed.get("workorder_rules", {}).get("file_overrides"), runtime_file_overrides):
        if isinstance(ov_source, dict):
            for fk, fv in ov_source.items():
                if isinstance(fv, dict):
                    _register_override(str(fk), fv)
    file_overrides = dict(descriptor_overrides)

    manifest_entries: list[dict[str, Any]] = []
    doc_candidates: list[Path] = list(prelim_docs)
    all_parsed_tables: list[dict[str, Any]] = []
    pdf_overviews: list[dict[str, Any]] = []

    for fpath in candidates:
        role = _classify_input_file_role(fpath)
        rp_str = str(fpath.resolve())
        is_opt_file = (rp_str in optional_paths) or (role == "reference_pdf")
        try:
            fbytes = fpath.stat().st_size
            fhash = sha256_file(fpath)
        except OSError as exc:
            ingest_errors.append(
                {"path": str(fpath), "severity": "warning" if is_opt_file else "fatal", "error": f"unreadable_input_file:{exc}"}
            )
            continue

        entry: dict[str, Any] = {
            "name": fpath.name,
            "path": rp_str,
            "bytes": fbytes,
            "sha256": fhash,
            "role": role,
            "optional": is_opt_file,
        }
        f_ov = (
            file_overrides.get(rp_str.lower())
            or file_overrides.get(fpath.name.lower())
            or file_overrides.get(fpath.stem.lower())
            or {}
        )
        exp_enc = str(f_ov["encoding"]) if f_ov.get("encoding") else None
        pref_delim = str(f_ov["delimiter"]) if f_ov.get("delimiter") else None
        if pref_delim == "\\t":
            pref_delim = "\t"

        if role in ("data_dictionary", "cleaning_workorder_or_rules", "task_instruction"):
            try:
                dec = decode_bytes_with_provenance(fpath.read_bytes(), explicit_encoding=exp_enc)
                entry["encoding"] = dec["encoding"]
                if fpath.suffix.lower() in {".csv", ".tsv", ".md", ".txt"}:
                    try:
                        for rt in load_tabular_source(fpath, explicit_encoding=exp_enc, preferred_delimiter=pref_delim):
                            all_parsed_tables.append(rt)
                    except Exception:
                        pass
            except OSError as exc:
                ingest_errors.append({"path": str(fpath), "severity": "fatal", "error": str(exc)})
        elif role == "reference_pdf":
            pdf_ov = extract_pdf_overview(fpath)
            pdf_overviews.append(pdf_ov)
            entry["encoding"] = "binary-pdf"
            if pdf_ov.get("error"):
                ingest_errors.append(
                    {
                        "path": str(fpath),
                        "severity": "warning" if is_opt_file else "fatal",
                        "error": f"optional_pdf_parse_warning:{pdf_ov['error']}",
                    }
                )
        elif role in ("data_table", "sqlite_database", "spreadsheet_workbook", "structured_doc_or_table"):
            try:
                tbls = load_tabular_source(fpath, explicit_encoding=exp_enc, preferred_delimiter=pref_delim)
                if tbls:
                    entry["encoding"] = tbls[0].get("encoding", "utf-8")
                    all_parsed_tables.extend(tbls)
                    if fpath.suffix.lower() in {".md", ".txt"}:
                        # Markdown and hybrid TXT files may contain BOTH tables AND prose workorder directives!
                        doc_candidates.append(fpath)
                else:
                    if fpath.name.lower() != "case.json":
                        doc_candidates.append(fpath)
                    dec = decode_bytes_with_provenance(fpath.read_bytes(), explicit_encoding=exp_enc)
                    entry["encoding"] = dec["encoding"]
            except Exception as exc:
                if fpath.suffix.lower() in {".yaml", ".yml", ".json", ".md", ".txt"} and role == "structured_doc_or_table":
                    doc_candidates.append(fpath)
                else:
                    ingest_errors.append(
                        {"path": str(fpath), "severity": "warning" if is_opt_file else "fatal", "error": str(exc)}
                    )
        manifest_entries.append(entry)

    # Assign stable source-relative canonical IDs across ALL parsed tables (rule + lookup + analytical)
    alias_to_canon_tid, ambiguous_tid_aliases = _compute_canonical_table_ids(all_parsed_tables, base_dir)

    extra_rule_tables: list[dict[str, Any]] = []
    loaded_tables: list[dict[str, Any]] = []
    table_inventory: list[dict[str, Any]] = []

    doc_resolved_set = {str(p.resolve()) for p in prelim_docs if p.exists()}

    for tbl in all_parsed_tables:
        s_role, s_reasons = _suggest_table_role_and_reasons(tbl, all_parsed_tables)
        src_res = str(Path(tbl["source_path"]).resolve()) if Path(tbl["source_path"]).exists() else tbl["source_path"]
        is_from_dedicated_rule_file = src_res in doc_resolved_set
        if is_from_dedicated_rule_file and not s_role.startswith("rule_"):
            s_role = "rule_document_table"
            s_reasons = ["embedded_inside_dedicated_workorder_or_task_document"]
        tbl["suggested_role"] = s_role
        tbl["role_reasons"] = s_reasons

        if s_role.startswith("rule_"):
            if not is_from_dedicated_rule_file:
                extra_rule_tables.append(tbl)
        elif not tbl.get("rows") and Path(tbl["source_path"]).suffix.lower() in {".txt", ".md"}:
            doc_candidates.append(Path(tbl["source_path"]))
        else:
            loaded_tables.append(tbl)

        table_inventory.append(
            {
                "table_id": tbl["table_id"],
                "display_id": tbl.get("display_id", tbl["table_id"]),
                "legacy_aliases": tbl.get("legacy_aliases", []),
                "source_path": tbl["source_path"],
                "relative_source_path": tbl.get("relative_source_path"),
                "sheet_or_table_name": tbl.get("sheet_or_table_name"),
                "suggested_role": s_role,
                "role_reasons": s_reasons,
                "row_count": len(tbl.get("rows", [])),
                "rejected_malformed_rows": tbl.get("rejected_malformed_rows", 0),
                "headers": tbl.get("headers", []),
                "included_in_loaded_tables": not s_role.startswith("rule_") and bool(
                    tbl.get("rows") or Path(tbl["source_path"]).suffix.lower() not in {".txt", ".md"}
                ),
            }
        )

    table_profiles = [profile_table(t) for t in loaded_tables]

    # Single authoritative rule pass across all discovered doc_candidates + container rule sheets
    parsed_docs = parse_dictionary_and_workorder_docs(
        doc_candidates,
        case_data=case_data,
        extra_rule_tables=extra_rule_tables,
    )
    for diag in parsed_docs.get("rule_parse_diagnostics", []):
        ingest_errors.append(
            {
                "path": str(diag.get("path", diag.get("field", "rules"))),
                "severity": str(diag.get("severity", "fatal")),
                "error": str(diag.get("issue", "rule_parse_issue")),
            }
        )

    # Compute input + override fingerprint for safe validated ingest reuse
    fp_hasher = hashlib.sha256()
    for me in sorted(manifest_entries, key=lambda x: x["path"]):
        fp_hasher.update(f"{me['path']}:{me['sha256']}\n".encode("utf-8"))
    fp_hasher.update(json.dumps(file_overrides, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    ingest_fingerprint = fp_hasher.hexdigest()

    quarantined_rows: list[dict[str, Any]] = []
    for t in loaded_tables:
        for rr in t.get("rejected_records", []):
            rec_q = dict(rr)
            rec_q["table_id"] = t["table_id"]
            quarantined_rows.append(rec_q)

    return {
        "ingest_fingerprint": ingest_fingerprint,
        "applied_file_overrides": file_overrides,
        "input_manifest": {
            "total_files": len(manifest_entries),
            "inputs": manifest_entries,
        },
        "table_inventory": table_inventory,
        "table_id_alias_map": alias_to_canon_tid,
        "ambiguous_table_id_aliases": ambiguous_tid_aliases,
        "quarantined_rows": quarantined_rows,
        "dictionary_and_workorder": parsed_docs,
        "loaded_tables": loaded_tables,
        "table_profiles": table_profiles,
        "pdf_overviews": pdf_overviews,
        "ingest_errors": ingest_errors,
    }


def resolve_table_id_reference(
    raw_ref: str,
    ingest_bundle: dict[str, Any],
) -> tuple[bool, str | None, str | None]:
    """Resolve a table ID or legacy alias against the unified inventory, catching collisions & typos."""
    ref_s = str(raw_ref or "").strip()
    if not ref_s:
        return False, None, "empty_table_id_reference"
    loaded_ids = {t["table_id"] for t in ingest_bundle.get("loaded_tables", [])}
    inv_by_id = {t["table_id"]: t for t in ingest_bundle.get("table_inventory", [])}
    if ref_s in loaded_ids:
        return True, ref_s, None
    amb_map: dict[str, list[str]] = ingest_bundle.get("ambiguous_table_id_aliases", {})
    if ref_s in amb_map or ref_s.lower() in amb_map:
        cands = amb_map.get(ref_s) or amb_map.get(ref_s.lower()) or []
        return False, None, f"Ambiguous table reference '{ref_s}' matches multiple tables {cands}; specify canonical table_id."
    alias_map: dict[str, str] = ingest_bundle.get("table_id_alias_map", {})
    resolved = alias_map.get(ref_s) or alias_map.get(ref_s.lower())
    if resolved:
        if resolved not in loaded_ids:
            inv_entry = inv_by_id.get(resolved, {})
            return (
                False,
                None,
                f"Table '{ref_s}' resolved to '{resolved}' which has role='{inv_entry.get('suggested_role')}' and is not an analytical data table.",
            )
        return True, resolved, None
    avail = sorted(loaded_ids)
    return False, None, f"Unknown table_id '{ref_s}' (discovered analytical tables: {avail})"


def verify_input_immutability(input_manifest: dict[str, Any]) -> dict[str, Any]:
    """Re-compute SHA-256 hashes of all raw input files to guarantee zero source mutation."""
    violations: list[dict[str, str]] = []
    checked = 0
    for item in input_manifest.get("inputs", []):
        p = Path(str(item.get("path", "")))
        if not p.is_file():
            violations.append({"path": str(p), "reason": "input_file_deleted_or_missing"})
            continue
        cur_hash = sha256_file(p)
        checked += 1
        if cur_hash != item.get("sha256"):
            violations.append(
                {
                    "path": str(p),
                    "reason": "sha256_mismatch",
                    "expected": str(item.get("sha256")),
                    "actual": cur_hash,
                }
            )
    return {"inputs_unmodified": len(violations) == 0, "files_checked": checked, "violations": violations}
