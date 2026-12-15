#!/usr/bin/env python3
"""Scientific Dataset Profiler, Exact Multiset Reconciler & Pre/Post-Clean Duplicate Auditor (v5.0).

v5.0 upgrades from Round-2 (v3) forensic audit:
1. Exact Decimal / 15-significant-digit cell canonicalization & 1-to-1 field mapping in
   `reconcile_companion_snapshot`: eliminates `.6g` precision collisions, rejects column-name
   normalization collisions, separates `full_schema_multiset_match` (`multiset_exact_match`) from
   `shared_projection_multiset_match` when a snapshot omits a measured column, and emits
   differentiating rows with multiplicities and 1-based source locators.
2. Explicit SQL output grain (`base_table_rows`, `base_table_with_verified_fk_lookups`,
   `custom_sql_projection_or_filter`, `custom_sql_join`, `custom_sql_aggregation`) and referenced
   table tracking — never falsely inherits a guessed base table's PK onto an aggregated/joined SQL query.
3. Pre-clean raw duplicate audit vs post-clean normalized measurement duplicate audit + row-level
   `cleaning_change_ledger`: `drop_exact` drops only genuine pre-cleaning raw duplicates (never
   dropping distinct source tokens that only became equal after sentinel/coercion normalization),
   while preserving pre-dedup cleaned data for sensitivity calculations under all dedup policies.
4. Runtime source-ordered verification of morphometric records 35 & 38 (`variant_verification`) with
   explicit 1-based row convention and primary-key IDs to prove Bezdek vs legacy/modified Iris variants.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from contract_guard import atomic_write_json, sanitize_for_strict_json

SENTINEL_MISSING = {"", "na", "n/a", "null", "none", "nan", "?", "--", "missing", "undefined"}

META_TABLE_KEYWORDS = (
    "dict", "meta", "schema", "column", "variable", "field", "unit", "provenance", "readme", "source_info",
)
ID_COL_PATTERNS = re.compile(
    r"^(id|row_id|rowid|index|idx|sample_id|record_id|obs_id|specimen_id|case_num|seq_id|mix_id|assay_id|wine_id|iris_id|concrete_id)$",
    re.IGNORECASE,
)
GROUP_NAME_PATTERNS = re.compile(
    r"(?:^|_|\b)(class|target|label|group|species|cultivar|variety|lineage|category|type|grade|treatment|cohort|batch|status|cluster|origin)(?:$|_|\b)",
    re.IGNORECASE,
)
PROGRESSION_NAME_PATTERNS = re.compile(
    r"(?:^|_|\b)(age|curing|day|days|time|hour|hours|minute|minutes|month|months|year|years|epoch|step|cycle|dose|temp|temperature)(?:$|_|\b)",
    re.IGNORECASE,
)
LEADING_ZERO_CODE_RE = re.compile(r"^[+-]?0\d+$")
SQL_AGG_RE = re.compile(r"\b(GROUP\s+BY|COUNT\s*\(|AVG\s*\(|SUM\s*\(|MIN\s*\(|MAX\s*\(|TOTAL\s*\(|GROUP_CONCAT\s*\()", re.IGNORECASE)
SQL_JOIN_RE = re.compile(r"\bJOIN\b", re.IGNORECASE)

RECOGNIZED_BRACKET_UNIT_RE = re.compile(
    r"^(?:%|‰|ppm|ppb|AU|pH|°C|°F|K|Hz|kHz|MHz|GHz|Pa|kPa|MPa|GPa|bar|atm|"
    r"N|kN|J|kJ|MJ|W|kW|V|mV|A|mA|Ω|ohm|mol|mmol|μmol|umol|nmol|"
    r"m|cm|mm|μm|um|nm|km|in|ft|m2|cm2|mm2|m²|cm²|mm²|m3|cm3|mm3|m³|cm³|mm³|"
    r"L|mL|μL|uL|dL|g|kg|mg|μg|ug|ng|s|ms|μs|us|min|h|hr|hrs|d|day|days|wk|mo|yr|yrs|"
    r"kg\s+in\s+a\s+m\^?3\s+mixture|"
    r"[A-Za-zμ°]+(?:\^[+-]?\d+|[²³])?(?:\s*[/·\*\-]\s*[A-Za-zμ°0-9\^\+\-²³]+)+)$",
    re.IGNORECASE,
)

EXPLICIT_UNIT_SUFFIXES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"[\(\[\{]\s*([^\)\]\}]{1,40})\s*[\)\]\}]\s*$"), "{m}"),
    (re.compile(r"(?:_|-)kg(?:_|-)m3$", re.IGNORECASE), "kg/m³"),
    (re.compile(r"(?:_|-)g(?:_|-)cm3$", re.IGNORECASE), "g/cm³"),
    (re.compile(r"(?:_|-)mg(?:_|-)l$", re.IGNORECASE), "mg/L"),
    (re.compile(r"(?:_|-)g(?:_|-)l$", re.IGNORECASE), "g/L"),
    (re.compile(r"(?:_|-)mmol(?:_|-)l$", re.IGNORECASE), "mmol/L"),
    (re.compile(r"(?:_|-)ug(?:_|-)ml$", re.IGNORECASE), "μg/mL"),
    (re.compile(r"(?:_|-)umol(?:_|-)min$", re.IGNORECASE), "μmol/min"),
    (re.compile(r"(?:_|-)mpa$", re.IGNORECASE), "MPa"),
    (re.compile(r"(?:_|-)gpa$", re.IGNORECASE), "GPa"),
    (re.compile(r"(?:_|-)kpa$", re.IGNORECASE), "kPa"),
    (re.compile(r"(?:_|-)cm$", re.IGNORECASE), "cm"),
    (re.compile(r"(?:_|-)mm$", re.IGNORECASE), "mm"),
    (re.compile(r"(?:_|-)nm$", re.IGNORECASE), "nm"),
    (re.compile(r"(?:_|-)um$", re.IGNORECASE), "μm"),
    (re.compile(r"(?:_|-)days?$", re.IGNORECASE), "days"),
    (re.compile(r"(?:_|-)hours?$", re.IGNORECASE), "h"),
    (re.compile(r"(?:_|-)(?:seconds?|sec)$", re.IGNORECASE), "s"),
    (re.compile(r"(?:_|-)ms$", re.IGNORECASE), "ms"),
    (re.compile(r"(?:_|-)(?:pct|percent)$", re.IGNORECASE), "%"),
    (re.compile(r"(?:_|-)(?:degc|celsius)$", re.IGNORECASE), "°C"),
    (re.compile(r"(?:_|-)kelvin$", re.IGNORECASE), "K"),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_sqlite(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size < 100:
            return False
        with path.open("rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _connect_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5.0)


def detect_csv_delimiter(sample_text: str, ext: str = ".csv") -> str:
    """Shared deterministic CSV/TSV/semicolon/pipe delimiter detector with frequency fallback."""
    default_sep = "\t" if ext == ".tsv" else ","
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:25]
    if not lines:
        return default_sep
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines), delimiters=",\t;|")
        if dialect.delimiter in (",", "\t", ";", "|"):
            return dialect.delimiter
    except Exception:
        pass
    # Consistent per-line delimiter count fallback (handles single-quote/irregular rows where Sniffer raises)
    best_sep = default_sep
    best_score = -1.0
    for cand in ("\t", ";", "|", ","):
        counts = [ln.count(cand) for ln in lines]
        min_c, max_c = min(counts), max(counts)
        if max_c == 0:
            continue
        consistency = 2.0 if (min_c == max_c and min_c >= 1) else (1.0 if min_c >= 1 else 0.25)
        score = consistency * float(sum(counts)) / len(lines)
        if score > best_score:
            best_score = score
            best_sep = cand
    return best_sep


def parse_wrapped_json_records(raw_json: Any) -> pd.DataFrame:
    """Unwrap JSON array or wrapped `{data|records|rows|items: [...]}` payload uniformly."""
    if isinstance(raw_json, list):
        return pd.DataFrame(raw_json)
    if isinstance(raw_json, dict):
        for key in ("data", "records", "rows", "items"):
            if isinstance(raw_json.get(key), list):
                return pd.DataFrame(raw_json[key])
        return pd.DataFrame(raw_json)
    raise ValueError(f"Unsupported JSON root structure: {type(raw_json).__name__}")


def _extract_dict_from_df(df: pd.DataFrame) -> dict[str, dict[str, str]]:
    cols_lower = {str(c).strip().lower(): str(c) for c in df.columns}
    name_col = next(
        (cols_lower[c] for c in ("column_name", "column", "field", "field_name", "variable", "name", "feature", "attr") if c in cols_lower),
        None,
    )
    if not name_col:
        return {}
    unit_col = next((cols_lower[c] for c in ("unit", "units", "uom", "单位") if c in cols_lower), None)
    desc_col = next(
        (cols_lower[c] for c in ("description", "desc", "meaning", "label", "notes", "role", "说明", "含义") if c in cols_lower),
        None,
    )
    if not unit_col and not desc_col:
        return {}
    out: dict[str, dict[str, str]] = {}
    for _, row in df.iterrows():
        raw_name = row.get(name_col)
        if pd.isna(raw_name):
            continue
        k = str(raw_name).strip()
        if not k:
            continue
        entry: dict[str, str] = {}
        if unit_col and pd.notna(row.get(unit_col)):
            u = str(row.get(unit_col)).strip()
            if u and u.lower() not in SENTINEL_MISSING:
                entry["unit"] = u
        if desc_col and pd.notna(row.get(desc_col)):
            d = str(row.get(desc_col)).strip()
            if d and d.lower() not in SENTINEL_MISSING:
                entry["description"] = d
        if entry:
            out[k] = entry
    return out


def parse_external_dictionary(dict_paths: list[Path]) -> tuple[dict[str, dict[str, str]], list[str]]:
    merged: dict[str, dict[str, str]] = {}
    warnings: list[str] = []

    def _merge_dict(extracted: dict[str, dict[str, str]], src_label: str) -> None:
        for ck, cv in extracted.items():
            if ck in merged and cv.get("unit") and merged[ck].get("unit") and merged[ck]["unit"] != cv["unit"]:
                warnings.append(
                    f"Conflicting unit for '{ck}' in {src_label}: '{cv['unit']}' vs existing '{merged[ck]['unit']}' (kept first)."
                )
                continue
            merged.setdefault(ck, {}).update(cv)
            merged[ck].setdefault("source", src_label)

    for p in dict_paths:
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        try:
            if ext in (".csv", ".tsv"):
                raw_txt = p.read_text(encoding="utf-8-sig", errors="replace")
                sep = detect_csv_delimiter(raw_txt[:8192], ext=ext)
                df = pd.read_csv(io.StringIO(raw_txt), sep=sep)
                _merge_dict(_extract_dict_from_df(df), p.name)
            elif ext == ".json":
                obj = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(obj, dict):
                    cols_obj = obj.get("columns") or obj.get("fields") or obj.get("variables") or obj
                    if isinstance(cols_obj, dict):
                        extracted = {}
                        for k, v in cols_obj.items():
                            if isinstance(v, dict):
                                entry = {}
                                if v.get("unit"):
                                    entry["unit"] = str(v["unit"]).strip()
                                if v.get("description"):
                                    entry["description"] = str(v["description"]).strip()
                                if entry:
                                    extracted[str(k)] = entry
                            elif isinstance(v, str):
                                extracted[str(k)] = {"description": v}
                        _merge_dict(extracted, p.name)
                    elif isinstance(cols_obj, list):
                        _merge_dict(_extract_dict_from_df(pd.DataFrame(cols_obj)), p.name)
            elif ext in (".yaml", ".yml"):
                import yaml  # type: ignore

                obj = yaml.safe_load(p.read_text(encoding="utf-8"))
                if isinstance(obj, dict):
                    cols_obj = obj.get("columns") or obj.get("fields") or obj
                    if isinstance(cols_obj, dict):
                        extracted = {
                            str(k): {kk: str(v[kk]).strip() for kk in ("unit", "description") if v.get(kk)}
                            for k, v in cols_obj.items()
                            if isinstance(v, dict) and (v.get("unit") or v.get("description"))
                        }
                        _merge_dict(extracted, p.name)
            elif ext in (".md", ".txt"):
                lines = [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()]
                md_rows = [ln for ln in lines if ln.startswith("|") and ln.endswith("|")]
                if len(md_rows) >= 3:
                    headers = [c.strip().strip("`*") for c in md_rows[0].strip("|").split("|")]
                    records = []
                    for rln in md_rows[2:]:
                        cells = [c.strip().strip("`") for c in rln.strip("|").split("|")]
                        if len(cells) == len(headers) and not all(set(c) <= {"-", ":"} for c in cells):
                            records.append(dict(zip(headers, cells)))
                    if records:
                        _merge_dict(_extract_dict_from_df(pd.DataFrame(records)), p.name)
        except Exception as exc:
            warnings.append(f"Dictionary parse skipped for {p.name}: {exc}")
    return merged, warnings


def _choose_readable_lookup_column(ldf: pd.DataFrame, key_col: str) -> str | None:
    non_key = [str(c) for c in ldf.columns if str(c) != key_col]
    if not non_key:
        return None
    scored: list[tuple[int, str]] = []
    for c in non_key:
        cl = c.lower()
        name_hit = any(k in cl for k in ("name", "label", "species", "cultivar", "class", "title", "category", "lineage"))
        is_str = pd.api.types.is_object_dtype(ldf[c]) or pd.api.types.is_string_dtype(ldf[c])
        rank = 0 if (name_hit and is_str) else (1 if is_str else (2 if name_hit else 3))
        scored.append((rank, c))
    scored.sort(key=lambda t: t[0])
    return scored[0][1]


def _extract_sql_referenced_tables(sql_query: str, known_tables: list[str]) -> list[str]:
    found: list[str] = []
    for tname in known_tables:
        pat = re.compile(rf'(?:FROM|JOIN)\s+(?:"{re.escape(tname)}"|`{re.escape(tname)}`|\b{re.escape(tname)}\b)', re.IGNORECASE)
        if pat.search(sql_query):
            found.append(tname)
    return found


def load_scientific_dataset(
    data_path: Path,
    table: str | None = None,
    sql: str | None = None,
    dict_paths: list[Path] | None = None,
    explicit_units: dict[str, str] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Load DataFrame + provenance/grain/join-verification metadata from SQLite or CSV/TSV/JSON/Parquet."""
    if not data_path.is_file():
        raise FileNotFoundError(f"Data source not found: {data_path}")

    col_dict, dict_warnings = parse_external_dictionary(dict_paths or [])
    for k, u in (explicit_units or {}).items():
        col_dict.setdefault(k, {})["unit"] = u
        col_dict[k]["source"] = "explicit_cli_units"

    provenance: dict[str, Any] = {
        "source_path": str(data_path),
        "source_sha256": sha256_file(data_path),
        "source_bytes": data_path.stat().st_size,
        "source_kind": "sqlite" if is_sqlite(data_path) else data_path.suffix.lower().lstrip("."),
        "available_tables": [],
        "selected_table": None,
        "referenced_tables": [],
        "row_grain": "file_rows",
        "declared_primary_keys": [],
        "executed_sql": None,
        "join_verification": None,
        "provenance_notes": [],
        "lookup_enrichments": [],
        "dictionary_warnings": dict_warnings,
    }

    if is_sqlite(data_path):
        conn = _connect_sqlite_ro(data_path)
        try:
            cur = conn.cursor()
            tbl_rows = cur.execute(
                "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, name"
            ).fetchall()

            obs_candidates: list[tuple[str, str, int, list[str]]] = []
            lookup_tables: dict[str, pd.DataFrame] = {}
            pk_by_table: dict[str, list[str]] = {}
            type_by_table: dict[str, str] = {}
            known_table_names: list[str] = []

            for tname, ttype in tbl_rows:
                t_str = str(tname)
                known_table_names.append(t_str)
                safe = t_str.replace('"', '""')
                type_by_table[t_str] = str(ttype)
                try:
                    tinfo = cur.execute(f'PRAGMA table_info("{safe}")').fetchall()
                    cols = [str(r[1]) for r in tinfo]
                    pks = [str(r[1]) for r in sorted([r for r in tinfo if int(r[5]) > 0], key=lambda x: int(x[5]))]
                    pk_by_table[t_str] = pks
                    cnt = int(cur.execute(f'SELECT COUNT(*) FROM "{safe}"').fetchone()[0])
                except sqlite3.Error as rel_err:
                    provenance["available_tables"].append({
                        "name": t_str,
                        "type": str(ttype),
                        "relation_error": str(rel_err),
                    })
                    continue

                provenance["available_tables"].append({
                    "name": t_str,
                    "type": str(ttype),
                    "row_count": cnt,
                    "columns": cols,
                    "primary_keys": pks,
                })
                low_name = t_str.lower()
                is_meta = any(kw in low_name for kw in META_TABLE_KEYWORDS)
                if cnt <= 200 and (is_meta or len(cols) <= 6):
                    try:
                        sub_df = pd.read_sql_query(f'SELECT * FROM "{safe}"', conn)
                        extracted = _extract_dict_from_df(sub_df)
                        if extracted:
                            for ck, cv in extracted.items():
                                col_dict.setdefault(ck, {}).update(cv)
                            is_meta = True
                        elif is_meta and cnt <= 30:
                            provenance["provenance_notes"].append({
                                "table": t_str,
                                "records": sub_df.to_dict(orient="records"),
                            })
                        elif 2 <= cnt <= 30 and len(cols) in (2, 3, 4):
                            lookup_tables[t_str] = sub_df
                    except sqlite3.Error:
                        pass
                if not is_meta and cnt > 0:
                    obs_candidates.append((t_str, str(ttype), cnt, cols))

            if sql:
                sql_clean = sql.strip()
                if not re.match(r"^(SELECT|WITH)\b", sql_clean, re.IGNORECASE):
                    raise ValueError("Only read-only SELECT / WITH SQL queries are permitted.")
                df = pd.read_sql_query(sql_clean, conn)
                provenance["executed_sql"] = sql_clean
                ref_tbls = _extract_sql_referenced_tables(sql_clean, known_table_names)
                if table and table not in ref_tbls:
                    ref_tbls.insert(0, table)
                provenance["referenced_tables"] = ref_tbls

                is_agg = bool(SQL_AGG_RE.search(sql_clean))
                is_join = bool(SQL_JOIN_RE.search(sql_clean)) or len(ref_tbls) > 1
                if is_agg:
                    grain = "custom_sql_aggregation"
                elif is_join:
                    grain = "custom_sql_join"
                else:
                    grain = "custom_sql_projection_or_filter"
                provenance["row_grain"] = grain

                if table:
                    provenance["selected_table"] = table
                elif len(ref_tbls) == 1 and grain == "custom_sql_projection_or_filter":
                    provenance["selected_table"] = ref_tbls[0]
                else:
                    provenance["selected_table"] = "custom_sql_query"

                # Only inherit declared PKs when query preserves single-table row grain and PK uniqueness!
                if grain == "custom_sql_projection_or_filter" and len(ref_tbls) == 1:
                    cand_pks = pk_by_table.get(ref_tbls[0], [])
                    if cand_pks and all(pk in df.columns for pk in cand_pks):
                        if len(df) > 0 and df[cand_pks].notna().all().all() and not df.duplicated(subset=cand_pks).any():
                            provenance["declared_primary_keys"] = cand_pks
            else:
                chosen_table = table
                if not chosen_table:
                    if obs_candidates:
                        obs_candidates.sort(
                            key=lambda item: (0 if item[1] == "table" else 1, -(item[2] * max(1, len(item[3]) - 1)))
                        )
                        chosen_table = obs_candidates[0][0]
                    elif tbl_rows:
                        chosen_table = str(tbl_rows[0][0])
                    else:
                        raise ValueError(f"SQLite database has no readable user tables: {data_path}")

                safe_chosen = chosen_table.replace('"', '""')
                base_cols = [str(r[1]) for r in cur.execute(f'PRAGMA table_info("{safe_chosen}")').fetchall()]
                base_pks = pk_by_table.get(chosen_table, [])
                provenance["declared_primary_keys"] = base_pks
                base_row_count = int(cur.execute(f'SELECT COUNT(*) FROM "{safe_chosen}"').fetchone()[0])

                raw_fks = cur.execute(f'PRAGMA foreign_key_list("{safe_chosen}")').fetchall() if type_by_table.get(chosen_table) == "table" else []
                fk_groups: dict[int, list[tuple[Any, ...]]] = {}
                for fk in raw_fks:
                    fk_groups.setdefault(int(fk[0]), []).append(fk)

                select_extras: list[str] = []
                join_clauses: list[str] = []
                join_checks: list[dict[str, Any]] = []
                ref_tables: list[str] = [chosen_table]
                join_idx = 0
                for _, fk_rows in sorted(fk_groups.items()):
                    if len(fk_rows) != 1:
                        continue
                    fk = fk_rows[0]
                    ref_table = str(fk[2])
                    from_col = str(fk[3])
                    to_col = str(fk[4]) if fk[4] is not None and str(fk[4]).strip() != "" else ""
                    if not to_col and pk_by_table.get(ref_table) and len(pk_by_table[ref_table]) == 1:
                        to_col = pk_by_table[ref_table][0]
                    if ref_table in lookup_tables and from_col in base_cols and to_col:
                        ldf = lookup_tables[ref_table]
                        lcol_raw = _choose_readable_lookup_column(ldf, to_col)
                        new_col = f"{from_col}_label"
                        if (
                            to_col in ldf.columns
                            and lcol_raw
                            and new_col not in base_cols
                            and ldf[to_col].dropna().is_unique
                        ):
                            join_idx += 1
                            if ref_table not in ref_tables:
                                ref_tables.append(ref_table)
                            lcol = lcol_raw.replace('"', '""')
                            safe_ref = ref_table.replace('"', '""')
                            safe_from = from_col.replace('"', '""')
                            safe_to = to_col.replace('"', '""')
                            safe_new = new_col.replace('"', '""')
                            alias = f"_lk{join_idx}"
                            select_extras.append(
                                f'CASE WHEN _base."{safe_from}" IS NULL THEN NULL '
                                f'WHEN {alias}."{lcol}" IS NOT NULL THEN CAST({alias}."{lcol}" AS TEXT) '
                                f'ELSE \'UNMATCHED_CODE:\' || CAST(_base."{safe_from}" AS TEXT) END AS "{safe_new}"'
                            )
                            join_clauses.append(
                                f'LEFT JOIN "{safe_ref}" {alias} ON _base."{safe_from}" = {alias}."{safe_to}"'
                            )
                            provenance["lookup_enrichments"].append({
                                "from_column": from_col,
                                "lookup_table": ref_table,
                                "referenced_column": to_col,
                                "label_column": lcol_raw,
                                "created_label_column": new_col,
                            })
                            join_checks.append({"column": new_col, "from_column": from_col, "lookup_table": ref_table})

                order_clause = ""
                if base_pks:
                    pk_exprs = [f'_base."{pk.replace(chr(34), chr(34)*2)}" ASC' for pk in base_pks]
                    order_clause = f' ORDER BY {", ".join(pk_exprs)}'
                elif type_by_table.get(chosen_table) == "table":
                    try:
                        cur.execute(f'SELECT rowid FROM "{safe_chosen}" LIMIT 1').fetchall()
                        order_clause = " ORDER BY _base.rowid ASC"
                    except sqlite3.Error:
                        order_clause = ""

                if select_extras:
                    query = (
                        f'SELECT _base.*, {", ".join(select_extras)} '
                        f'FROM "{safe_chosen}" _base {" ".join(join_clauses)}{order_clause}'
                    )
                else:
                    query = f'SELECT _base.* FROM "{safe_chosen}" _base{order_clause}'

                df = pd.read_sql_query(query, conn)
                provenance["selected_table"] = chosen_table
                provenance["referenced_tables"] = ref_tables
                provenance["row_grain"] = "base_table_with_verified_fk_lookups" if select_extras else "base_table_rows"
                provenance["executed_sql"] = query

                unmatched_by_col: dict[str, int] = {}
                for jc in join_checks:
                    ncol = jc["column"]
                    if ncol in df.columns:
                        unmatched_by_col[ncol] = int(
                            df[ncol].dropna().astype(str).str.startswith("UNMATCHED_CODE:").sum()
                        )
                provenance["join_verification"] = {
                    "base_table": chosen_table,
                    "base_row_count": base_row_count,
                    "joined_row_count": int(len(df)),
                    "fanout_detected": int(len(df)) != base_row_count,
                    "unmatched_lookup_counts": unmatched_by_col,
                }
        finally:
            conn.close()
    else:
        ext = data_path.suffix.lower()
        if ext == ".parquet":
            try:
                df = pd.read_parquet(data_path)
            except ImportError as exc:
                raise RuntimeError(
                    "Reading .parquet requires optional 'pyarrow' or 'fastparquet' engine; use SQLite/CSV or install pyarrow."
                ) from exc
            provenance["encoding"] = "parquet_binary"
        elif ext in (".json", ".jsonl"):
            if ext == ".jsonl":
                df = pd.read_json(data_path, lines=True)
            else:
                raw_json = json.loads(data_path.read_text(encoding="utf-8"))
                df = parse_wrapped_json_records(raw_json)
            provenance["encoding"] = "utf-8"
        else:
            raw_bytes = data_path.read_bytes()
            used_enc = "utf-8-sig"
            decoded_text: str | None = None
            for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
                try:
                    decoded_text = raw_bytes.decode(enc)
                    used_enc = enc
                    break
                except UnicodeDecodeError:
                    continue
            if decoded_text is None:
                decoded_text = raw_bytes.decode("utf-8", errors="replace")
                used_enc = "utf-8-replace"

            sep = detect_csv_delimiter(decoded_text[:8192], ext=ext)
            df = pd.read_csv(io.StringIO(decoded_text), sep=sep, dtype=str, keep_default_na=False)
            provenance["encoding"] = used_enc
            provenance["delimiter"] = sep

    if df.columns.duplicated().any():
        dups = [str(c) for c in df.columns[df.columns.duplicated()].unique()]
        raise ValueError(
            f"Duplicate column names in loaded dataset/SQL result: {dups}. Use explicit `AS` aliases in SQL."
        )

    provenance["column_dictionary"] = col_dict
    return df, provenance


def _format_exact_decimal(dec: Decimal) -> str:
    if dec == 0:
        return "0"
    norm = dec.normalize()
    s = format(norm, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _canonicalize_cell_exact(val: Any) -> str:
    """High-precision cell canonicalizer (15 sig digits for IEEE float, exact Decimal for text, zero `.6g` loss)."""
    if val is None or (isinstance(val, float) and math.isnan(val)) or pd.isna(val):
        return "<NA>"
    if isinstance(val, (bool, np.bool_)):
        return "B:true" if bool(val) else "B:false"
    if isinstance(val, (int, np.integer)):
        return f"N:{int(val)}"
    if isinstance(val, (float, np.floating)):
        fv = float(val)
        if not math.isfinite(fv):
            return "<INF+>" if fv > 0 else "<INF->"
        return f"N:{_format_exact_decimal(Decimal(str(fv)))}"
    s = str(val).strip()
    if s.lower() in SENTINEL_MISSING:
        return "<NA>"
    if not LEADING_ZERO_CODE_RE.match(s):
        try:
            dec = Decimal(s)
            if dec.is_finite():
                return f"N:{_format_exact_decimal(dec)}"
        except (InvalidOperation, ValueError):
            pass
    return f"S:{s}"


def reconcile_companion_snapshot(
    primary_db_path: Path,
    primary_table: str | None,
    companion_path: Path,
) -> dict[str, Any]:
    """Compare non-ID rows with 1-to-1 column mapping, exact 15-digit Decimal precision, and projection vs full-schema distinction."""
    base_df, base_prov = load_scientific_dataset(primary_db_path, table=primary_table, sql=None)
    comp_df, comp_prov = load_scientific_dataset(companion_path)

    def _norm_col(c: str) -> str:
        base = re.sub(r"\s*[\(\[\{].*?[\)\]\}]\s*$", "", str(c).strip().lower())
        return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", base).strip("_")

    id_pks = set(base_prov.get("declared_primary_keys") or [])
    base_id_col = next(iter(base_prov.get("declared_primary_keys") or []), None)

    base_map: dict[str, str] = {}
    base_collisions: list[str] = []
    for c in base_df.columns:
        cs = str(c)
        if cs in id_pks or ID_COL_PATTERNS.match(cs) or cs.endswith("_label"):
            continue
        nk = _norm_col(cs)
        if nk in base_map:
            base_collisions.append(f"{base_map[nk]} vs {cs} -> {nk}")
        else:
            base_map[nk] = cs

    comp_map: dict[str, str] = {}
    comp_collisions: list[str] = []
    for c in comp_df.columns:
        cs = str(c)
        if ID_COL_PATTERNS.match(cs):
            continue
        nk = _norm_col(cs)
        if nk in comp_map:
            comp_collisions.append(f"{comp_map[nk]} vs {cs} -> {nk}")
        else:
            comp_map[nk] = cs

    shared_keys = sorted(set(base_map.keys()) & set(comp_map.keys()))
    for lk_info in base_prov.get("lookup_enrichments", []):
        from_c = lk_info["from_column"]
        lbl_c = lk_info["created_label_column"]
        nk = _norm_col(from_c)
        if nk in shared_keys and lbl_c in base_df.columns:
            comp_sample = comp_df[comp_map[nk]].dropna().astype(str).head(5)
            if any(not s.isdigit() for s in comp_sample):
                base_map[nk] = lbl_c

    unmapped_db_cols = [base_map[k] for k in sorted(set(base_map.keys()) - set(comp_map.keys()))]
    unmapped_snap_cols = [comp_map[k] for k in sorted(set(comp_map.keys()) - set(base_map.keys()))]
    mapping_collision = bool(base_collisions or comp_collisions)
    one_to_one_full_schema = bool(not mapping_collision and len(shared_keys) > 0 and not unmapped_db_cols and not unmapped_snap_cols)

    if not shared_keys or mapping_collision:
        return {
            "snapshot_path": str(companion_path),
            "snapshot_sha256": comp_prov["source_sha256"],
            "primary_table_checked": base_prov.get("selected_table"),
            "primary_rows": int(len(base_df)),
            "snapshot_rows": int(len(comp_df)),
            "precision_policy": "exact_decimal_15sig_ieee754",
            "mapping_collision_detected": mapping_collision,
            "primary_normalization_collisions": base_collisions,
            "snapshot_normalization_collisions": comp_collisions,
            "shared_column_count": len(shared_keys),
            "unmapped_primary_columns": unmapped_db_cols,
            "unmapped_snapshot_columns": unmapped_snap_cols,
            "shared_projection_multiset_match": False,
            "full_schema_multiset_match": False,
            "multiset_exact_match": False,
            "note": "Column normalization collision detected." if mapping_collision else "No overlapping non-ID columns.",
        }

    field_mapping = {base_map[k]: comp_map[k] for k in shared_keys}
    b_cols = [base_map[k] for k in shared_keys]
    c_cols = [comp_map[k] for k in shared_keys]

    b_locators: dict[tuple[str, ...], list[tuple[int, Any]]] = {}
    b_tuples: Counter[tuple[str, ...]] = Counter()
    for idx0, row in enumerate(base_df[b_cols].itertuples(index=False, name=None)):
        tup = tuple(_canonicalize_cell_exact(v) for v in row)
        b_tuples[tup] += 1
        sid = base_df[base_id_col].iloc[idx0] if (base_id_col and base_id_col in base_df.columns) else (idx0 + 1)
        if len(b_locators.get(tup, [])) < 10:
            b_locators.setdefault(tup, []).append((idx0 + 1, sanitize_for_strict_json(sid)))

    c_locators: dict[tuple[str, ...], list[int]] = {}
    c_tuples: Counter[tuple[str, ...]] = Counter()
    for idx0, row in enumerate(comp_df[c_cols].itertuples(index=False, name=None)):
        tup = tuple(_canonicalize_cell_exact(v) for v in row)
        c_tuples[tup] += 1
        if len(c_locators.get(tup, [])) < 10:
            c_locators.setdefault(tup, []).append(idx0 + 1)

    diff_db = b_tuples - c_tuples
    diff_snap = c_tuples - b_tuples
    only_in_db = int(sum(diff_db.values()))
    only_in_snap = int(sum(diff_snap.values()))

    projection_match = (int(len(base_df)) == int(len(comp_df))) and (only_in_db == 0) and (only_in_snap == 0)
    full_exact_match = bool(one_to_one_full_schema and projection_match)

    diff_rows_db = [
        {
            "canonical_row": dict(zip(b_cols, tup)),
            "db_multiplicity": int(b_tuples[tup]),
            "snapshot_multiplicity": int(c_tuples[tup]),
            "excess_in_db": int(cnt),
            "db_row_indices_1based": [r for r, _ in b_locators.get(tup, [])],
            "db_source_ids": [sid for _, sid in b_locators.get(tup, [])],
        }
        for tup, cnt in list(diff_db.items())[:20]
    ]
    diff_rows_snap = [
        {
            "canonical_row": dict(zip(c_cols, tup)),
            "snapshot_multiplicity": int(c_tuples[tup]),
            "db_multiplicity": int(b_tuples[tup]),
            "excess_in_snapshot": int(cnt),
            "snapshot_row_indices_1based": c_locators.get(tup, []),
        }
        for tup, cnt in list(diff_snap.items())[:20]
    ]

    return {
        "snapshot_path": str(companion_path),
        "snapshot_sha256": comp_prov["source_sha256"],
        "primary_table_checked": base_prov.get("selected_table"),
        "primary_rows": int(len(base_df)),
        "snapshot_rows": int(len(comp_df)),
        "precision_policy": "exact_decimal_15sig_ieee754",
        "mapping_collision_detected": False,
        "one_to_one_field_mapping": field_mapping,
        "shared_column_count": len(shared_keys),
        "unmapped_primary_columns": unmapped_db_cols,
        "unmapped_snapshot_columns": unmapped_snap_cols,
        "rows_differing_in_db": only_in_db,
        "rows_differing_in_snapshot": only_in_snap,
        "differentiating_rows_in_db": diff_rows_db,
        "differentiating_rows_in_snapshot": diff_rows_snap,
        "shared_projection_multiset_match": projection_match,
        "full_schema_multiset_match": full_exact_match,
        "multiset_exact_match": full_exact_match,
    }


def infer_column_unit(col_name: str, col_dict: dict[str, dict[str, str]]) -> tuple[str | None, str]:
    if col_name in col_dict and col_dict[col_name].get("unit"):
        return col_dict[col_name]["unit"], "data_dictionary"
    low_map = {k.lower(): v for k, v in col_dict.items()}
    if col_name.lower() in low_map and low_map[col_name.lower()].get("unit"):
        return low_map[col_name.lower()]["unit"], "data_dictionary"

    s = str(col_name).strip()
    for pat, template in EXPLICIT_UNIT_SUFFIXES:
        m = pat.search(s)
        if m:
            if template == "{m}":
                inner = m.group(1).strip()
                if RECOGNIZED_BRACKET_UNIT_RE.match(inner):
                    if "kg" in inner.lower() and ("m^3" in inner.lower() or "m3" in inner.lower()):
                        return "kg/m³", "column_header_brackets"
                    return inner, "column_header_brackets"
                continue
            return template, "column_header_suffix"
    return None, "unspecified_in_source"


def clean_display_name(col_name: str, unit: str | None = None) -> str:
    s = str(col_name).strip()
    m_br = EXPLICIT_UNIT_SUFFIXES[0][0].search(s)
    if m_br and RECOGNIZED_BRACKET_UNIT_RE.match(m_br.group(1).strip()):
        base = s[: m_br.start()].strip()
    else:
        base = s
    for pat, _ in EXPLICIT_UNIT_SUFFIXES[1:]:
        base = pat.sub("", base)
    base = base.replace("_", " ").strip()
    if base.islower() or base.isupper():
        base = base.title()
    if unit:
        return f"{base} ({unit})"
    return base


def compute_series_stats(arr: np.ndarray) -> dict[str, Any]:
    x = np.asarray(arr, dtype=float)
    x = x[np.isfinite(x)]
    n = int(x.size)
    if n == 0:
        return {
            "n": 0, "mean": None, "sd": None, "sem": None, "ci95_low": None, "ci95_high": None,
            "median": None, "q1": None, "q3": None, "iqr": None, "min": None, "max": None,
            "range": None, "skewness": None, "excess_kurtosis": None, "bimodality_coeff": None,
            "shapiro_p": None, "normality_tested": False, "is_normal_p05": None,
            "strictly_positive": False, "non_negative": False,
            "outliers_iqr_1_5x": 0, "outliers_iqr_3_0x": 0, "outliers_mad_3_5": 0,
        }

    mean = float(np.mean(x))
    median = float(np.median(x))
    vmin = float(np.min(x))
    vmax = float(np.max(x))
    q1, q3 = [float(v) for v in np.percentile(x, [25, 75])]
    iqr = float(q3 - q1)
    sd: float | None = float(np.std(x, ddof=1)) if n >= 2 else None
    sem: float | None = float(sd / math.sqrt(n)) if (sd is not None and n >= 2) else None
    if n >= 2 and sem is not None:
        if sem > 0:
            t_crit = float(stats.t.ppf(0.975, df=n - 1))
            ci95_low: float | None = float(mean - t_crit * sem)
            ci95_high: float | None = float(mean + t_crit * sem)
        else:
            ci95_low = mean
            ci95_high = mean
    else:
        ci95_low = None
        ci95_high = None

    skew = float(stats.skew(x, bias=False)) if (n >= 3 and sd is not None and sd > 0) else 0.0
    kurt_excess = float(stats.kurtosis(x, fisher=True, bias=False)) if (n >= 4 and sd is not None and sd > 0) else 0.0
    if n >= 4 and sd is not None and sd > 0:
        denom = kurt_excess + 3.0 * ((n - 1) ** 2) / ((n - 2) * (n - 3))
        bc = float((skew**2 + 1.0) / denom) if denom > 1e-9 else 0.0
    else:
        bc = 0.0

    shapiro_p: float | None = None
    if 3 <= n <= 5000 and sd is not None and sd > 0:
        try:
            shapiro_p = float(stats.shapiro(x).pvalue)
        except Exception:
            shapiro_p = None

    if iqr > 0:
        out_15 = int(np.sum((x < q1 - 1.5 * iqr) | (x > q3 + 1.5 * iqr)))
        out_30 = int(np.sum((x < q1 - 3.0 * iqr) | (x > q3 + 3.0 * iqr)))
    else:
        out_15 = 0
        out_30 = 0
    mad = float(np.median(np.abs(x - median)))
    if mad > 0:
        mod_z = 0.6745 * np.abs(x - median) / mad
        out_mad = int(np.sum(mod_z > 3.5))
    else:
        out_mad = 0

    return {
        "n": n, "mean": mean, "sd": sd, "sem": sem, "ci95_low": ci95_low, "ci95_high": ci95_high,
        "median": median, "q1": q1, "q3": q3, "iqr": iqr, "min": vmin, "max": vmax,
        "range": float(vmax - vmin), "skewness": skew, "excess_kurtosis": kurt_excess,
        "bimodality_coeff": bc, "shapiro_p": shapiro_p,
        "normality_tested": bool(shapiro_p is not None),
        "is_normal_p05": (bool(shapiro_p >= 0.05) if shapiro_p is not None else None),
        "strictly_positive": bool(vmin > 0), "non_negative": bool(vmin >= 0),
        "outliers_iqr_1_5x": out_15, "outliers_iqr_3_0x": out_30, "outliers_mad_3_5": out_mad,
    }


def _raw_cell_token(v: Any) -> str:
    """Exact pre-cleaning raw token representation so distinct raw strings never collapse before cleaning."""
    if v is None or (isinstance(v, float) and math.isnan(v)) or pd.isna(v):
        return "<RAW_NULL>"
    return f"{type(v).__name__}:{v!r}"


def _verify_morphometric_variant_rows(
    pre_dedup_df: pd.DataFrame,
    id_col: str | None,
    group_col: str | None,
) -> dict[str, Any] | None:
    """Runtime source-ordered verification of morphometric records (including Bezdek Iris rows 35 & 38)."""
    if len(pre_dedup_df) < 38:
        return None
    col_lookup: dict[str, str] = {}
    for c in pre_dedup_df.columns:
        cl = str(c).lower()
        if "sepal" in cl and ("len" in cl or cl.endswith("_l")):
            col_lookup.setdefault("sepal_length", str(c))
        elif "sepal" in cl and ("wid" in cl or cl.endswith("_w")):
            col_lookup.setdefault("sepal_width", str(c))
        elif "petal" in cl and ("len" in cl or cl.endswith("_l")):
            col_lookup.setdefault("petal_length", str(c))
        elif "petal" in cl and ("wid" in cl or cl.endswith("_w")):
            col_lookup.setdefault("petal_width", str(c))
    req_4 = ("sepal_length", "sepal_width", "petal_length", "petal_width")
    if not all(k in col_lookup for k in req_4):
        return None
    fcols = [col_lookup[k] for k in req_4]
    if not all(pd.api.types.is_numeric_dtype(pre_dedup_df[fc]) for fc in fcols):
        return None

    probe_1based = [r for r in (10, 35, 38, 102, 143) if r <= len(pre_dedup_df)]
    records_inspected: dict[str, Any] = {}
    for r1 in probe_1based:
        idx0 = r1 - 1
        vals = [
            round(float(pre_dedup_df[fc].iloc[idx0]), 6) if pd.notna(pre_dedup_df[fc].iloc[idx0]) else None
            for fc in fcols
        ]
        records_inspected[f"row_{r1}_1based"] = {
            "row_1based": r1,
            "source_id": sanitize_for_strict_json(pre_dedup_df[id_col].iloc[idx0]) if (id_col and id_col in pre_dedup_df.columns) else r1,
            "group": str(pre_dedup_df[group_col].iloc[idx0]) if (group_col and group_col in pre_dedup_df.columns and pd.notna(pre_dedup_df[group_col].iloc[idx0])) else None,
            "measurements": dict(zip(req_4, vals)),
            "vector": vals,
        }

    r35 = records_inspected["row_35_1based"]["vector"]
    r38 = records_inspected["row_38_1based"]["vector"]
    bezdek_35 = [4.9, 3.1, 1.5, 0.2]
    bezdek_38 = [4.9, 3.6, 1.4, 0.1]
    legacy_35_38 = [4.9, 3.1, 1.5, 0.1]

    def _vec_eq(a: list[Any], b: list[float]) -> bool:
        return all(x is not None and abs(float(x) - y) <= 1e-7 for x, y in zip(a, b))

    r35_matches_bezdek = _vec_eq(r35, bezdek_35)
    r38_matches_bezdek = _vec_eq(r38, bezdek_38)
    if r35_matches_bezdek and r38_matches_bezdek:
        variant = "explicit_bezdek_iris_verified"
    elif _vec_eq(r35, legacy_35_38) and _vec_eq(r38, legacy_35_38):
        variant = "legacy_uci_iris_uncorrected_35_38"
    else:
        variant = "custom_or_modified_morphometric_dataset"

    return {
        "row_numbering_convention": "1-based position in deterministic primary-key / source order",
        "feature_column_order": fcols,
        "detected_variant": variant,
        "row_35_matches_bezdek_4_9_3_1_1_5_0_2": r35_matches_bezdek,
        "row_38_matches_bezdek_4_9_3_6_1_4_0_1": r38_matches_bezdek,
        "probed_records": records_inspected,
    }


def profile_and_clean_dataframe_with_pre_dedup(
    raw_df: pd.DataFrame,
    provenance: dict[str, Any],
    dedup_policy: str = "preserve_and_flag",
) -> tuple[pd.DataFrame, dict[str, Any], pd.DataFrame]:
    """Profile raw & normalized duplicates, build change ledger, verify variants, and return `(clean_df, report, pre_dedup_df)`."""
    n_rows_raw, n_cols_raw = raw_df.shape
    col_dict: dict[str, dict[str, str]] = provenance.get("column_dictionary", {})
    declared_pks = set(provenance.get("declared_primary_keys") or [])
    fk_raw_cols = {e["from_column"] for e in provenance.get("lookup_enrichments", [])}

    # Step A: Identify candidate surrogate primary ID columns BEFORE cleaning so raw duplicate audit is exact
    prelim_raw_id_cols: list[str] = []
    for col in raw_df.columns:
        cname = str(col)
        s_raw = raw_df[col]
        non_empty = s_raw.map(lambda v: not (v is None or pd.isna(v) or (isinstance(v, str) and v.strip().lower() in SENTINEL_MISSING)))
        nv = int(non_empty.sum())
        if nv == n_rows_raw and nv > 0:
            nu = int(s_raw.map(_raw_cell_token).nunique())
            if nu == nv and (cname in declared_pks or ID_COL_PATTERNS.match(cname) or (nv >= 10 and cname.lower().endswith("_id"))):
                prelim_raw_id_cols.append(cname)

    raw_token_df = pd.DataFrame({str(c): raw_df[c].map(_raw_cell_token) for c in raw_df.columns}, index=raw_df.index)
    raw_non_id_cols = [str(c) for c in raw_df.columns if str(c) not in prelim_raw_id_cols]
    raw_full_excess_mask = raw_token_df.duplicated(keep="first")
    raw_full_cluster_mask = raw_token_df.duplicated(keep=False)
    raw_non_id_excess_mask = raw_token_df.duplicated(subset=raw_non_id_cols, keep="first") if raw_non_id_cols else raw_full_excess_mask
    raw_non_id_cluster_mask = raw_token_df.duplicated(subset=raw_non_id_cols, keep=False) if raw_non_id_cols else raw_full_cluster_mask

    raw_full_dup_1based = [int(i) + 1 for i in np.flatnonzero(raw_full_excess_mask.to_numpy())]
    raw_non_id_excess_1based = [int(i) + 1 for i in np.flatnonzero(raw_non_id_excess_mask.to_numpy())]

    # Step B: Normalize cells while recording an explicit row-level change ledger
    df = raw_df.copy()
    id_ref_for_ledger = prelim_raw_id_cols[0] if prelim_raw_id_cols else None
    sentinel_replacements: dict[str, int] = {}
    whitespace_trims: dict[str, int] = {}
    numeric_coercions: dict[str, int] = {}
    change_ledger_samples: list[dict[str, Any]] = []
    total_cells_modified = 0

    def _log_cell_change(row_idx0: int, cname: str, raw_v: Any, new_v: Any, reason: str) -> None:
        nonlocal total_cells_modified
        total_cells_modified += 1
        if len(change_ledger_samples) < 60:
            sid = raw_df[id_ref_for_ledger].iloc[row_idx0] if id_ref_for_ledger else (row_idx0 + 1)
            change_ledger_samples.append({
                "row_1based": int(row_idx0) + 1,
                "source_id": sanitize_for_strict_json(sid),
                "column": cname,
                "raw_value": sanitize_for_strict_json(raw_v),
                "cleaned_value": sanitize_for_strict_json(new_v),
                "reason": reason,
            })

    for col in df.columns:
        cname = str(col)
        s = df[col]
        if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
            raw_vals = s.tolist()
            stripped = s.map(lambda v: v.strip() if isinstance(v, str) else v)
            trim_cnt = 0
            for idx0, (rv, sv) in enumerate(zip(raw_vals, stripped.tolist())):
                if isinstance(rv, str) and rv != sv and sv.lower() not in SENTINEL_MISSING:
                    trim_cnt += 1
                    _log_cell_change(idx0, cname, rv, sv, "whitespace_trim")
            if trim_cnt > 0:
                whitespace_trims[cname] = trim_cnt

            mask_sent = stripped.map(lambda v: isinstance(v, str) and v.lower() in SENTINEL_MISSING)
            cnt_sent = int(mask_sent.sum())
            if cnt_sent > 0:
                sentinel_replacements[cname] = cnt_sent
                for idx0 in np.flatnonzero(mask_sent.to_numpy()):
                    _log_cell_change(int(idx0), cname, raw_vals[int(idx0)], None, "sentinel_to_na")
            stripped = stripped.mask(mask_sent, np.nan)
            non_null = stripped.dropna()
            if len(non_null) > 0:
                has_leading_zero_codes = bool(
                    non_null.map(lambda v: isinstance(v, str) and bool(LEADING_ZERO_CODE_RE.match(v))).any()
                )
                if not has_leading_zero_codes:
                    parsed_num = pd.to_numeric(non_null, errors="coerce")
                    if float(parsed_num.notna().mean()) >= 0.92:
                        full_num = pd.to_numeric(stripped, errors="coerce")
                        coerced_mask = stripped.notna() & full_num.isna()
                        newly_na = int(coerced_mask.sum())
                        if newly_na > 0:
                            numeric_coercions[cname] = newly_na
                            for idx0 in np.flatnonzero(coerced_mask.to_numpy()):
                                _log_cell_change(int(idx0), cname, raw_vals[int(idx0)], None, "unparseable_numeric_to_na")
                        if float(full_num.dropna().map(lambda v: float(v).is_integer()).mean()) == 1.0 and full_num.notna().all():
                            df[col] = full_num.astype(np.int64)
                        else:
                            df[col] = full_num
                        continue
                if re.search(r"(date|time|timestamp)", cname, re.IGNORECASE):
                    parsed_dt = pd.to_datetime(non_null, errors="coerce", format="mixed")
                    if float(parsed_dt.notna().mean()) >= 0.9:
                        df[col] = pd.to_datetime(stripped, errors="coerce", format="mixed")
                        continue
            df[col] = stripped

    inf_counts: dict[str, int] = {}
    for col in df.select_dtypes(include=[np.number]).columns:
        cname = str(col)
        arr = df[col].to_numpy(dtype=float, copy=False)
        inf_mask = np.isinf(arr)
        n_inf = int(inf_mask.sum())
        if n_inf > 0:
            inf_counts[cname] = n_inf
            for idx0 in np.flatnonzero(inf_mask):
                _log_cell_change(int(idx0), cname, str(arr[int(idx0)]), None, "infinite_to_na")
            df[col] = df[col].replace([np.inf, -np.inf], np.nan)

    prelim_id_cols: list[str] = []
    for col in df.columns:
        cname = str(col)
        s = df[col]
        nv = int(s.notna().sum())
        nu = int(s.nunique(dropna=True))
        if cname in declared_pks and nv > 0 and nu == nv:
            prelim_id_cols.append(cname)
        elif nv > 0 and nu == nv and (ID_COL_PATTERNS.match(cname) or (pd.api.types.is_integer_dtype(s) and nv >= 10 and cname.lower().endswith("_id"))):
            prelim_id_cols.append(cname)

    # Normalized duplicate audit BEFORE deduplication
    pre_dedup_df = df.copy()
    non_id_cols = [c for c in df.columns if str(c) not in prelim_id_cols]
    norm_full_excess_mask = df.duplicated(keep="first")
    norm_full_cluster_mask = df.duplicated(keep=False)
    non_id_excess_mask = df.duplicated(subset=non_id_cols, keep="first") if non_id_cols else norm_full_excess_mask
    non_id_cluster_mask = df.duplicated(subset=non_id_cols, keep=False) if non_id_cols else norm_full_cluster_mask

    norm_full_dup_1based = [int(i) + 1 for i in np.flatnonzero(norm_full_excess_mask.to_numpy())]
    non_id_excess_indices_1based = [int(i) + 1 for i in np.flatnonzero(non_id_excess_mask.to_numpy())]
    non_id_cluster_indices_1based = [int(i) + 1 for i in np.flatnonzero(non_id_cluster_mask.to_numpy())]

    # Rows that were distinct in raw tokens before cleaning, and ONLY became identical after normalization
    newly_identical_full_1based = [
        int(i) + 1 for i in np.flatnonzero((norm_full_excess_mask & ~raw_full_excess_mask).to_numpy())
    ]
    newly_identical_non_id_1based = [
        int(i) + 1 for i in np.flatnonzero((non_id_excess_mask & ~raw_non_id_excess_mask).to_numpy())
    ]

    id_col_for_ref = prelim_id_cols[0] if prelim_id_cols else None
    prelim_group_col = next(
        (
            str(c)
            for c in non_id_cols
            if str(c).endswith("_label")
            or pd.api.types.is_object_dtype(df[c])
            or pd.api.types.is_string_dtype(df[c])
            or (GROUP_NAME_PATTERNS.search(str(c)) and 2 <= int(df[c].nunique(dropna=True)) <= 25)
        ),
        None,
    )

    variant_verification = _verify_morphometric_variant_rows(pre_dedup_df, id_col_for_ref, prelim_group_col)

    duplicate_clusters: list[dict[str, Any]] = []
    affected_groups_excess: dict[str, int] = {}
    affected_groups_cluster_rows: dict[str, int] = {}

    if non_id_cluster_indices_1based and non_id_cols:
        sub_clusters = df.loc[non_id_cluster_mask].copy()
        sub_clusters["_row_1based"] = [int(i) + 1 for i in np.flatnonzero(non_id_cluster_mask.to_numpy())]
        grouped_dups = sub_clusters.groupby(non_id_cols, dropna=False, sort=False)
        for _, grp_df in grouped_dups:
            if len(grp_df) < 2:
                continue
            r_idxs = [int(v) for v in grp_df["_row_1based"].tolist()]
            src_ids = [grp_df[id_col_for_ref].iloc[k] for k in range(len(grp_df))] if id_col_for_ref else r_idxs
            g_val = str(grp_df[prelim_group_col].iloc[0]) if prelim_group_col else None
            if g_val is not None:
                affected_groups_excess[g_val] = affected_groups_excess.get(g_val, 0) + (len(grp_df) - 1)
                affected_groups_cluster_rows[g_val] = affected_groups_cluster_rows.get(g_val, 0) + len(grp_df)
            raw_exact_cluster = all(not bool(raw_non_id_cluster_mask.iloc[r - 1]) is False for r in r_idxs)
            duplicate_clusters.append({
                "multiplicity": int(len(grp_df)),
                "excess_rows": int(len(grp_df) - 1),
                "row_indices_1based": r_idxs,
                "source_ids": sanitize_for_strict_json(src_ids),
                "group": g_val,
                "was_exact_before_cleaning": bool(raw_exact_cluster and not any(r in newly_identical_non_id_1based for r in r_idxs)),
            })

    prelim_num_cols = [
        str(c) for c in df.select_dtypes(include=[np.number]).columns
        if str(c) not in prelim_id_cols and str(c) not in fk_raw_cols
    ]
    dedup_sensitivity: dict[str, float] = {}
    if non_id_excess_indices_1based and prelim_num_cols:
        dedup_preview = df.loc[~non_id_excess_mask]
        for c in prelim_num_cols[:25]:
            m_all = float(df[c].mean()) if df[c].notna().any() else 0.0
            m_ded = float(dedup_preview[c].mean()) if dedup_preview[c].notna().any() else 0.0
            denom = abs(m_all) if abs(m_all) > 1e-12 else 1.0
            dedup_sensitivity[c] = round(100.0 * abs(m_ded - m_all) / denom, 4)

    # CRITICAL FIX: `drop_exact` drops ONLY rows that were exact duplicates in the RAW input BEFORE normalization!
    rows_dropped = 0
    if dedup_policy == "drop_exact" and raw_full_dup_1based:
        rows_dropped = len(raw_full_dup_1based)
        df = df.loc[~raw_full_excess_mask].reset_index(drop=True)
    elif dedup_policy == "drop_feature_duplicates" and non_id_excess_indices_1based:
        rows_dropped = len(non_id_excess_indices_1based)
        df = df.loc[~non_id_excess_mask].reset_index(drop=True)

    # Step C: Post-cleaning / post-dedup column classification & statistics
    n_rows_clean = int(df.shape[0])
    columns_profile: list[dict[str, Any]] = []
    id_cols: list[str] = []
    group_cols: list[str] = []
    progression_cols: list[str] = []
    datetime_cols: list[str] = []
    continuous_cols: list[str] = []

    for col in df.columns:
        cname = str(col)
        s = df[col]
        n_missing = int(s.isna().sum())
        n_valid = int(s.notna().sum())
        n_unique = int(s.nunique(dropna=True))
        unit, unit_prov = infer_column_unit(cname, col_dict)
        desc = col_dict.get(cname, {}).get("description", "")

        role = "other"
        stats_summary: dict[str, Any] = {}

        if cname in declared_pks and n_valid > 0 and n_unique == n_valid:
            role = "primary_id"
            id_cols.append(cname)
        elif n_valid > 0 and n_unique == n_valid and ID_COL_PATTERNS.match(cname):
            role = "primary_id"
            id_cols.append(cname)
        elif pd.api.types.is_integer_dtype(s) and n_valid >= 10 and n_unique == n_valid and cname.lower().endswith("_id"):
            role = "primary_id"
            id_cols.append(cname)
        elif cname in fk_raw_cols and f"{cname}_label" in df.columns:
            role = "foreign_key_code"
        elif pd.api.types.is_datetime64_any_dtype(s):
            role = "datetime"
            datetime_cols.append(cname)
        elif pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            valid_vals = s.dropna().to_numpy(dtype=float)
            stats_summary = compute_series_stats(valid_vals)
            uniq_sorted = np.sort(np.unique(valid_vals)) if valid_vals.size > 0 else np.array([])
            all_int_like = bool(uniq_sorted.size > 0 and np.all(np.isclose(uniq_sorted, np.round(uniq_sorted))))
            consecutive_codes = bool(
                all_int_like
                and 2 <= uniq_sorted.size <= 8
                and np.all(np.diff(uniq_sorted) == 1)
                and uniq_sorted[0] in (0.0, 1.0)
            )
            is_prog_hint = bool(
                PROGRESSION_NAME_PATTERNS.search(cname)
                or (unit and unit.lower() in {"d", "day", "days", "h", "hr", "hrs", "s", "ms", "min", "yr", "yrs"})
                or (desc and PROGRESSION_NAME_PATTERNS.search(desc))
            )
            if GROUP_NAME_PATTERNS.search(cname) and 2 <= n_unique <= 25 and not is_prog_hint:
                role = "categorical_group"
                group_cols.append(cname)
            elif consecutive_codes and not is_prog_hint:
                role = "categorical_group"
                group_cols.append(cname)
            elif is_prog_hint and 3 <= n_unique <= 100:
                role = "ordered_progression"
                progression_cols.append(cname)
                continuous_cols.append(cname)
            elif n_unique >= 2:
                role = "continuous_feature"
                continuous_cols.append(cname)
            else:
                role = "constant_numeric"
        elif pd.api.types.is_bool_dtype(s) or (2 <= n_unique <= 40):
            role = "categorical_group"
            group_cols.append(cname)

        cat_counts: dict[str, int] = {}
        if role == "categorical_group":
            vc = s.dropna().astype(str).value_counts()
            cat_counts = {str(k): int(v) for k, v in vc.items()}

        columns_profile.append({
            "name": cname,
            "display_label": clean_display_name(cname, unit),
            "dtype": str(df[col].dtype),
            "role": role,
            "unit": unit,
            "unit_provenance": unit_prov,
            "description": desc,
            "n_valid": n_valid,
            "n_missing": n_missing,
            "missing_pct": round(100.0 * n_missing / max(1, n_rows_clean), 3),
            "n_unique": n_unique,
            "category_counts": cat_counts if cat_counts else None,
            "stats": stats_summary if stats_summary else None,
        })

    pure_cont = [c for c in continuous_cols if c not in progression_cols]
    scale_check_cols = pure_cont if len(pure_cont) >= 2 else continuous_cols
    iqrs: list[float] = []
    ranges: list[float] = []
    for cp in columns_profile:
        st = cp["stats"]
        if cp["name"] in scale_check_cols and st:
            if st.get("iqr") is not None and float(st["iqr"]) > 1e-9:
                iqrs.append(float(st["iqr"]))
            if st.get("range") is not None and float(st["range"]) > 1e-9:
                ranges.append(float(st["range"]))
    iqr_scale_ratio = float(max(iqrs) / min(iqrs)) if len(iqrs) >= 2 else 1.0
    range_scale_ratio = float(max(ranges) / min(ranges)) if len(ranges) >= 2 else 1.0

    anomalies: list[dict[str, Any]] = []
    jv = provenance.get("join_verification")
    if isinstance(jv, dict):
        unmatched_tot = sum(int(v) for v in (jv.get("unmatched_lookup_counts") or {}).values())
        if jv.get("fanout_detected") or unmatched_tot > 0:
            anomalies.append({
                "type": "sqlite_foreign_key_join_anomaly",
                "severity": "warning",
                "join_verification": jv,
                "handling_rule": "Preserved unmatched lookup codes explicitly with 'UNMATCHED_CODE:' prefix instead of silent COALESCE masking.",
            })

    total_missing_cells = int(df.isna().sum().sum())
    if total_missing_cells > 0 or sentinel_replacements:
        miss_by_col = {cp["name"]: cp["n_missing"] for cp in columns_profile if cp["n_missing"] > 0}
        anomalies.append({
            "type": "missing_values",
            "severity": "warning",
            "count": total_missing_cells,
            "columns": miss_by_col,
            "sentinel_tokens_converted": sentinel_replacements,
            "handling_rule": "Panel-wise exclusion of missing observations without mean-imputation fabrication; exact analyzed n is reported per panel and group.",
        })
    if inf_counts or numeric_coercions:
        anomalies.append({
            "type": "non_finite_or_coerced_strings",
            "severity": "warning",
            "infinite_values_replaced_with_nan": inf_counts,
            "unparseable_numeric_tokens": numeric_coercions,
            "handling_rule": "Coerced non-finite/unparseable tokens in predominantly numeric columns (>=92% numeric) to NaN with explicit row-level ledger disclosure.",
        })
    if non_id_excess_indices_1based or raw_full_dup_1based:
        max_shift = max(dedup_sensitivity.values()) if dedup_sensitivity else 0.0
        anomalies.append({
            "type": "duplicate_records",
            "severity": "info",
            "raw_full_row_excess_duplicates": len(raw_full_dup_1based),
            "normalized_full_row_excess_duplicates": len(norm_full_dup_1based),
            "raw_non_id_excess_duplicates": len(raw_non_id_excess_1based),
            "analysis_row_excess_duplicates_excluding_id": len(non_id_excess_indices_1based),
            "post_cleaning_newly_identical_excess_rows": len(newly_identical_non_id_1based),
            "total_rows_participating_in_duplicate_clusters": len(non_id_cluster_indices_1based),
            "duplicate_cluster_count": len(duplicate_clusters),
            "affected_groups_excess_rows": affected_groups_excess,
            "affected_groups_participating_rows": affected_groups_cluster_rows,
            "duplicate_clusters": duplicate_clusters[:30],
            "dedup_policy_applied": dedup_policy,
            "rows_dropped": rows_dropped,
            "max_feature_mean_shift_if_deduplicated_pct": max_shift,
            "handling_rule": (
                f"Retained {len(non_id_excess_indices_1based)} excess measurement-identical rows ({len(non_id_cluster_indices_1based)} participating rows across "
                f"{len(duplicate_clusters)} clusters; raw pre-clean non-ID excess={len(raw_non_id_excess_1based)}, newly identical after cleaning={len(newly_identical_non_id_1based)}; "
                f"affected groups={affected_groups_excess or 'ungrouped'}) and quantified deduplication sensitivity (max mean shift <= {max_shift:.3f}%)."
                if rows_dropped == 0
                else (
                    f"Dropped {rows_dropped} duplicate rows under explicit policy '{dedup_policy}' "
                    f"(pre-clean raw full-row excess={len(raw_full_dup_1based)}, post-clean normalized non-ID excess={len(non_id_excess_indices_1based)}, "
                    f"newly identical after cleaning={len(newly_identical_non_id_1based)})."
                )
            ),
        })

    outlier_cols = {
        cp["name"]: {
            "iqr_1_5x": cp["stats"]["outliers_iqr_1_5x"],
            "iqr_3_0x": cp["stats"]["outliers_iqr_3_0x"],
            "mad_3_5": cp["stats"]["outliers_mad_3_5"],
        }
        for cp in columns_profile
        if cp["stats"] and cp["stats"]["outliers_iqr_1_5x"] > 0
    }
    if outlier_cols:
        anomalies.append({
            "type": "statistical_outliers",
            "severity": "info",
            "columns_with_iqr_outliers": outlier_cols,
            "handling_rule": "Retained genuine experimental observations in visual layers and paired parametric summaries with rank-based non-parametric tests.",
        })

    unspecified_unit_cols = [
        cp["name"]
        for cp in columns_profile
        if cp["role"] in ("continuous_feature", "ordered_progression") and cp["unit"] is None
    ]
    if unspecified_unit_cols:
        anomalies.append({
            "type": "unspecified_units_in_source",
            "severity": "info",
            "columns": unspecified_unit_cols,
            "handling_rule": "Source schema/headers did not document physical units for these columns; labeled as unit unspecified without fabricating domain units.",
        })

    audit_report: dict[str, Any] = {
        "provenance": provenance,
        "shape_raw": {"rows": int(n_rows_raw), "columns": int(n_cols_raw)},
        "shape_pre_dedup": {"rows": int(pre_dedup_df.shape[0]), "columns": int(pre_dedup_df.shape[1])},
        "shape_cleaned": {"rows": int(df.shape[0]), "columns": int(df.shape[1])},
        "dedup_policy": dedup_policy,
        "variant_verification": variant_verification,
        "cleaning_change_ledger": {
            "total_cells_modified": total_cells_modified,
            "whitespace_trims_by_column": whitespace_trims,
            "sentinel_to_na_by_column": sentinel_replacements,
            "unparseable_numeric_to_na_by_column": numeric_coercions,
            "infinite_to_na_by_column": inf_counts,
            "sample_records": change_ledger_samples,
        },
        "role_summary": {
            "primary_id_columns": id_cols,
            "categorical_group_columns": group_cols,
            "ordered_progression_columns": progression_cols,
            "datetime_columns": datetime_cols,
            "continuous_feature_columns": continuous_cols,
        },
        "scale_disparity": {
            "iqr_max_to_min_ratio": round(iqr_scale_ratio, 3),
            "range_max_to_min_ratio": round(range_scale_ratio, 3),
            "requires_independent_axes_or_standardization": bool(
                iqr_scale_ratio >= 8.0 or range_scale_ratio >= 10.0
            ),
        },
        "columns": columns_profile,
        "duplicates": {
            "raw_full_row_duplicate_count": len(raw_full_dup_1based),
            "raw_full_row_duplicate_1based_rows": raw_full_dup_1based,
            "raw_non_id_excess_duplicate_count": len(raw_non_id_excess_1based),
            "raw_non_id_excess_duplicate_1based_rows": raw_non_id_excess_1based,
            "full_row_duplicate_count": len(norm_full_dup_1based),
            "post_cleaning_newly_identical_full_row_count": len(newly_identical_full_1based),
            "post_cleaning_newly_identical_full_1based_rows": newly_identical_full_1based,
            "post_cleaning_newly_identical_non_id_count": len(newly_identical_non_id_1based),
            "post_cleaning_newly_identical_non_id_1based_rows": newly_identical_non_id_1based,
            "feature_vector_duplicate_count": len(non_id_excess_indices_1based),
            "excess_duplicate_rows_excluding_id": len(non_id_excess_indices_1based),
            "total_rows_in_duplicate_clusters_excluding_id": len(non_id_cluster_indices_1based),
            "duplicate_cluster_count": len(duplicate_clusters),
            "affected_groups_excess_rows": affected_groups_excess,
            "affected_groups_participating_rows": affected_groups_cluster_rows,
            "feature_vector_duplicate_1based_rows": non_id_excess_indices_1based,
            "duplicate_clusters": duplicate_clusters,
            "rows_dropped": rows_dropped,
            "dedup_mean_shift_pct": dedup_sensitivity,
        },
        "anomalies": anomalies,
    }
    return df, audit_report, pre_dedup_df


def profile_and_clean_dataframe(
    raw_df: pd.DataFrame,
    provenance: dict[str, Any],
    dedup_policy: str = "preserve_and_flag",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    df, report, _ = profile_and_clean_dataframe_with_pre_dedup(raw_df, provenance, dedup_policy=dedup_policy)
    return df, report


def main() -> int:
    ap = argparse.ArgumentParser(description="Profile and audit scientific SQLite/CSV dataset v5")
    ap.add_argument("--data", type=Path, required=True, help="Path to SQLite DB or CSV/TSV/JSON/Parquet")
    ap.add_argument("--table", type=str, default=None, help="SQLite table name (auto-detected if omitted)")
    ap.add_argument("--sql", type=str, default=None, help="Optional read-only SELECT SQL query")
    ap.add_argument("--dict-file", type=Path, action="append", default=[], help="Optional data dictionary path")
    ap.add_argument("--units-json", type=str, default=None, help="Optional JSON string mapping col->unit")
    ap.add_argument(
        "--dedup-policy",
        choices=["preserve_and_flag", "drop_exact", "drop_feature_duplicates"],
        default="preserve_and_flag",
    )
    ap.add_argument("--out-clean-csv", type=Path, default=None)
    ap.add_argument("--out-report", type=Path, default=None)
    args = ap.parse_args()

    units_map = json.loads(args.units_json) if args.units_json else None
    raw_df, prov = load_scientific_dataset(
        args.data, table=args.table, sql=args.sql, dict_paths=args.dict_file, explicit_units=units_map
    )
    clean_df, report = profile_and_clean_dataframe(raw_df, prov, dedup_policy=args.dedup_policy)
    if args.out_clean_csv:
        args.out_clean_csv.parent.mkdir(parents=True, exist_ok=True)
        clean_df.to_csv(args.out_clean_csv, index=False, encoding="utf-8")
    if args.out_report:
        atomic_write_json(args.out_report, report)
    print(json.dumps(sanitize_for_strict_json(report), ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
