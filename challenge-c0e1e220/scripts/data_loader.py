#!/usr/bin/env python3
"""Scientific Data Loader, Read-Only SQLite Introspector, Mirror Verifier & Grain Auditor (v4.0).

Key v4.0 upgrades:
1. Canonical source-identity & lineage-scoped data dictionaries (`src::<canonical_path>::tbl::...`)
   preserving full conflict history across rows/files and blocking conversions on unresolved unit conflicts.
2. Lexer-safe `ensure_readonly_sql` respecting single-quoted literals, double-quoted identifiers,
   backticks, brackets, and SQL comments without rejecting `;` or `--` inside string literals.
3. Full-DB SQLite FK grain audit using SQLite's native `=` affinity/collation semantics before any
   row cap, explicit logging of unresolvable/failed FKs, and strict preservation of original group
   codes (retiring surrogate FK integers ONLY when a complete, non-null, non-numeric 1-to-1 text label
   bijection exists on a non-cultivar/species key).
4. Shared raw-to-clean row locator coordinate system (`row_locator_map`: `clean_row_index` <->
   `raw_row_index`, `raw_row_number`, `obs_key`) linking duplicate drops and outlier ledgers.
5. Exact canonical column mapping + duplicate-preserving multiset/keyed row comparison
   (`compare_candidate_relations`) checking numeric values, SI units, group labels, and missingness
   patterns (catching same-mean permuted labels while reconciling reordered/aliased true mirrors).
6. Named-column & source-locator attribution/variant verification for Bezdek Iris (rows 35/38 +
   Virginica tie keys, never upgrading attribution from task prose), Wine (bound cultivar 1=59,
   2=71, 3=48), and Concrete (7-ingredient formulations, 8-predictor age clusters, and 25 excess
   identical full-value records).
"""
from __future__ import annotations

from collections import Counter
import csv
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

STRING_NA_SENTINELS = {
    "",
    "na",
    "n/a",
    "null",
    "none",
    "nan",
    "nil",
    "missing",
    "?",
    ".",
    "--",
    "—",
    "undefined",
}

SUSPICIOUS_NUMERIC_SENTINELS = {-999.0, -9999.0, -99999.0, 9999.0, 99999.0}

GROUP_NAME_HINTS = {
    "group",
    "groups",
    "class",
    "classes",
    "species",
    "cultivar",
    "cultivar_class",
    "cultivar_id",
    "variety",
    "treatment",
    "arm",
    "cohort",
    "cohort_name",
    "category",
    "condition",
    "label",
    "target",
    "type",
    "subtype",
    "diagnosis",
    "gender",
    "sex",
    "batch",
    "site",
}

STRONG_CULTIVAR_SPECIES_NAMES = {
    "cultivar",
    "cultivar_class",
    "cultivar_id",
    "wine_class",
    "species",
    "iris_species",
    "variety",
}

EXACT_ID_DECLARED_ROLES = {
    "id",
    "identifier",
    "primary_key",
    "pk",
    "observation_id",
    "observation_key",
    "record_id",
    "sample_id",
    "key",
}

ID_NAME_HINTS = {
    "id",
    "rowid",
    "row_id",
    "record_id",
    "sample_id",
    "specimen_id",
    "subject_id",
    "patient_id",
    "obs_id",
    "item_id",
    "flower_id",
    "wine_id",
    "mixture_id",
    "mix_id",
    "index",
}

DICT_TABLE_HINTS = {
    "dictionary",
    "data_dictionary",
    "datadict",
    "dict",
    "metadata",
    "meta",
    "variables",
    "variable_info",
    "field_info",
    "fields",
    "columns",
    "units",
    "schema_doc",
    "provenance",
    "sources",
    "attribution",
}

SI_UNIT_FAMILIES: dict[str, tuple[str, float, str]] = {
    "kg": ("mass", 1e3, "g"),
    "g": ("mass", 1.0, "g"),
    "mg": ("mass", 1e-3, "g"),
    "ug": ("mass", 1e-6, "g"),
    "μg": ("mass", 1e-6, "g"),
    "µg": ("mass", 1e-6, "g"),
    "mcg": ("mass", 1e-6, "g"),
    "ng": ("mass", 1e-9, "g"),
    "g/l": ("mass_conc", 1.0, "g/L"),
    "mg/l": ("mass_conc", 1e-3, "g/L"),
    "ug/l": ("mass_conc", 1e-6, "g/L"),
    "μg/l": ("mass_conc", 1e-6, "g/L"),
    "µg/l": ("mass_conc", 1e-6, "g/L"),
    "mg/dl": ("mass_conc", 1e-2, "g/L"),
    "kg/m^3": ("density_conc", 1.0, "kg/m^3"),
    "kg/m3": ("density_conc", 1.0, "kg/m^3"),
    "g/cm^3": ("density_conc", 1e3, "kg/m^3"),
    "g/cm3": ("density_conc", 1e3, "kg/m^3"),
    "m": ("length", 1.0, "m"),
    "cm": ("length", 1e-2, "m"),
    "mm": ("length", 1e-3, "m"),
    "um": ("length", 1e-6, "m"),
    "μm": ("length", 1e-6, "m"),
    "l": ("volume", 1.0, "L"),
    "ml": ("volume", 1e-3, "L"),
    "ul": ("volume", 1e-6, "L"),
    "μl": ("volume", 1e-6, "L"),
    "gpa": ("pressure", 1e3, "MPa"),
    "mpa": ("pressure", 1.0, "MPa"),
    "kpa": ("pressure", 1e-3, "MPa"),
    "day": ("duration_days", 1.0, "days"),
    "days": ("duration_days", 1.0, "days"),
    "d": ("duration_days", 1.0, "days"),
}

STRICT_PLAIN_NUM_RE = re.compile(
    r"^[+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"
)
EMBEDDED_VAL_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-zμµ%°/^\d\-]+)\s*$"
)
ISO_DATE_LIKE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?")

HEADER_UNIT_PATTERNS = [
    re.compile(r"\(([^()]{1,24})\)\s*$"),
    re.compile(r"\[([^\[\]]{1,24})\]\s*$"),
    re.compile(r"_(kg_m3|mpa|cm|mm|mg_l|ug_l|g_l|mg|ug|g|kg|days|day|pct|percent)$", re.IGNORECASE),
]

CANONICAL_COL_ALIASES: dict[str, str] = {
    "cultivar_class": "cultivar",
    "cultivar_id": "cultivar",
    "wine_class": "cultivar",
    "iris_species": "species",
    "variety": "species",
    "od280_od315_of_diluted_wines": "od280_od315",
    "od280_od315_diluted_wines": "od280_od315",
    "alcalinity_ash": "alcalinity_of_ash",
    "nonflavanoid_phenol": "nonflavanoid_phenols",
    "concrete_compressive_strength": "compressive_strength",
    "strength": "compressive_strength",
    "slag": "blast_furnace_slag",
    "superplast": "superplasticizer",
    "coarse_agg": "coarse_aggregate",
    "fine_agg": "fine_aggregate",
}

FORBIDDEN_TOP_SQL_VERBS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "REPLACE",
    "DROP",
    "ALTER",
    "CREATE",
    "ATTACH",
    "DETACH",
    "VACUUM",
    "REINDEX",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "RELEASE",
}

ALLOWED_READONLY_PRAGMAS = {
    "table_info",
    "table_xinfo",
    "foreign_key_list",
    "index_list",
    "index_info",
    "database_list",
    "query_only",
}


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def canonical_source_key(path_or_label: str | Path | None) -> str:
    """Return canonical directory-preserving source identity to prevent basename collisions."""
    if not path_or_label:
        return "unknown_source"
    s = str(path_or_label).strip()
    if "::" in s:
        left, right = s.split("::", 1)
        p_left = Path(left)
        norm_left = p_left.resolve().as_posix().lower() if p_left.exists() else p_left.as_posix().lower()
        return f"{norm_left}::{right.strip().lower()}"
    p = Path(s)
    try:
        if p.exists() or p.is_absolute():
            return p.resolve().as_posix().lower()
    except OSError:
        pass
    return p.as_posix().lower()


def canonical_source_dir_key(path_or_label: str | Path | None) -> str:
    if not path_or_label:
        return ""
    s = str(path_or_label).split("::", 1)[0].strip()
    p = Path(s)
    try:
        if p.exists() or p.is_absolute():
            return p.resolve().parent.as_posix().lower()
    except OSError:
        pass
    return p.parent.as_posix().lower()


def canonicalize_column_stem(col_name: str) -> str:
    """Normalize column header to canonical semantic stem (stripping unit suffixes & known aliases)."""
    s = col_name.strip()
    s = re.sub(r"\s*\([^()]{1,24}\)\s*$", "", s)
    s = re.sub(r"\s*\[[^\[\]]{1,24}\]\s*$", "", s)
    s = re.sub(r"[^A-Za-z0-9]+", "_", s.lower()).strip("_")
    s = re.sub(r"_(kg_m3|mpa|cm|mm|mg_l|ug_l|g_l|mg|ug|g|kg|days|day|pct|percent)$", "", s)
    return CANONICAL_COL_ALIASES.get(s, s)


def _sqlite_readonly_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    dbname: str | None,
    source: str | None,
) -> int:
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        if arg1 and arg1.lower() in ALLOWED_READONLY_PRAGMAS and arg2 is None:
            return sqlite3.SQLITE_OK
        if arg1 and arg1.lower() in {"table_info", "table_xinfo", "foreign_key_list", "index_list", "index_info"}:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def connect_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite database in strict URI read-only mode with C-level authorizer."""
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database file not found: {db_path}")
    resolved = db_path.resolve()
    uri = resolved.as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.set_authorizer(_sqlite_readonly_authorizer)
    return conn


def _lex_sql_statements(sql: str) -> list[list[str]]:
    """Tokenize top-level SQL statements while respecting quoted literals, identifiers, and comments."""
    n = len(sql)
    i = 0
    statements: list[list[str]] = []
    cur_tokens: list[str] = []
    cur_word: list[str] = []

    def _flush_word() -> None:
        if cur_word:
            cur_tokens.append("".join(cur_word))
            cur_word.clear()

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        # Line comment outside quotes
        if ch == "-" and nxt == "-":
            _flush_word()
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue

        # Block comment outside quotes
        if ch == "/" and nxt == "*":
            _flush_word()
            end_c = sql.find("*/", i + 2)
            if end_c == -1:
                raise ValueError("Unclosed SQL block comment '/* ... */'.")
            i = end_c + 2
            continue

        # Single-quoted string literal ('...' with '' escape)
        if ch == "'":
            _flush_word()
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise ValueError("Unclosed single-quoted SQL string literal.")
            cur_tokens.append("'LITERAL'")
            continue

        # Double-quoted identifier ("..." with "" escape)
        if ch == '"':
            _flush_word()
            i += 1
            closed = False
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise ValueError('Unclosed double-quoted SQL identifier.')
            cur_tokens.append('"IDENT"')
            continue

        # Backtick-quoted identifier (`...` with `` escape)
        if ch == "`":
            _flush_word()
            i += 1
            closed = False
            while i < n:
                if sql[i] == "`":
                    if i + 1 < n and sql[i + 1] == "`":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise ValueError("Unclosed backtick-quoted SQL identifier.")
            cur_tokens.append('"IDENT"')
            continue

        # Bracket-quoted identifier ([...])
        if ch == "[":
            _flush_word()
            end_b = sql.find("]", i + 1)
            if end_b == -1:
                raise ValueError("Unclosed bracket-quoted SQL identifier '[...]'.")
            i = end_b + 1
            cur_tokens.append('"IDENT"')
            continue

        # Top-level statement separator
        if ch == ";":
            _flush_word()
            if cur_tokens:
                statements.append(cur_tokens)
                cur_tokens = []
            i += 1
            continue

        if ch.isalnum() or ch == "_":
            cur_word.append(ch)
        else:
            _flush_word()
        i += 1

    _flush_word()
    if cur_tokens:
        statements.append(cur_tokens)
    return statements


def ensure_readonly_sql(sql: str) -> str:
    """Validate single-statement read-only SQL without breaking on `;` or `--` inside quoted strings."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Empty SQL query.")
    statements = _lex_sql_statements(sql)
    if not statements:
        raise ValueError("Empty SQL query (comments/whitespace only).")
    if len(statements) > 1:
        raise PermissionError("Only a single read-only SQL statement may be executed per query call.")
    tokens_upper = [t.upper() for t in statements[0] if not t.startswith(("'", '"'))]
    if not tokens_upper:
        raise ValueError("Malformed SQL statement without command verb.")
    first_tok = tokens_upper[0]
    if first_tok not in {"SELECT", "WITH", "PRAGMA", "EXPLAIN"}:
        raise PermissionError(f"Write/DDL SQL statements are forbidden in read-only analysis: {first_tok}")
    forbidden_hits = [t for t in tokens_upper if t in FORBIDDEN_TOP_SQL_VERBS]
    if forbidden_hits:
        raise PermissionError(f"Write/DDL SQL verb(s) {forbidden_hits} are forbidden in read-only analysis.")
    return sql.strip()


def make_stable_dataset_id(source_path: Path, sub_name: str | None = None) -> str:
    h = hashlib.sha1(str(source_path.resolve()).encode("utf-8")).hexdigest()[:6]
    base = re.sub(r"[^A-Za-z0-9_]+", "_", source_path.stem).strip("_") or "dataset"
    if sub_name:
        sub_clean = re.sub(r"[^A-Za-z0-9_]+", "_", sub_name).strip("_")
        return f"{base}__{sub_clean}_{h}"
    return f"{base}_{h}"


def _merge_dict_entry(existing: dict[str, Any] | None, incoming: dict[str, Any], is_bare_key: bool = False) -> dict[str, Any]:
    """Non-destructively merge two dictionary entries while preserving full unit/scale conflict history."""
    if existing is None:
        out = dict(incoming)
        u = out.get("unit")
        sc = out.get("declared_scale")
        src = out.get("dictionary_source")
        out["units_seen"] = list(out.get("units_seen") or ([u] if u else []))
        out["scales_seen"] = list(out.get("scales_seen") or ([sc] if sc else []))
        out["sources_seen"] = list(out.get("sources_seen") or ([src] if src else []))
        if len(out["units_seen"]) > 1:
            out["unit_conflict"] = list(out["units_seen"])
            out["unresolved_unit_conflict"] = True
            out["unit"] = None
        return out

    out = dict(existing)
    units_seen = list(out.get("units_seen") or ([out["unit"]] if out.get("unit") else []))
    for u_cand in incoming.get("units_seen") or ([incoming["unit"]] if incoming.get("unit") else []):
        if u_cand and u_cand not in units_seen:
            units_seen.append(u_cand)
    out["units_seen"] = units_seen

    scales_seen = list(out.get("scales_seen") or ([out["declared_scale"]] if out.get("declared_scale") else []))
    for sc_cand in incoming.get("scales_seen") or ([incoming["declared_scale"]] if incoming.get("declared_scale") else []):
        if sc_cand and sc_cand not in scales_seen:
            scales_seen.append(sc_cand)
    out["scales_seen"] = scales_seen

    sources_seen = list(out.get("sources_seen") or ([out["dictionary_source"]] if out.get("dictionary_source") else []))
    for src_cand in incoming.get("sources_seen") or ([incoming["dictionary_source"]] if incoming.get("dictionary_source") else []):
        if src_cand and src_cand not in sources_seen:
            sources_seen.append(src_cand)
    out["sources_seen"] = sources_seen

    if len(units_seen) > 1 or out.get("unresolved_unit_conflict") or incoming.get("unresolved_unit_conflict"):
        out["unit_conflict"] = units_seen
        out["unresolved_unit_conflict"] = True
        out["unit"] = None
        if is_bare_key and len(sources_seen) > 1:
            out["ambiguous_unscoped_fallback"] = True
    elif len(units_seen) == 1:
        out["unit"] = units_seen[0]
        if not out.get("dictionary_source"):
            out["dictionary_source"] = incoming.get("dictionary_source")

    if len(scales_seen) > 1:
        out["scale_conflict"] = scales_seen
        out["declared_scale"] = None
    elif len(scales_seen) == 1 and not out.get("declared_scale"):
        out["declared_scale"] = scales_seen[0]

    if not out.get("description") and incoming.get("description"):
        out["description"] = incoming["description"]

    if is_bare_key and len(sources_seen) > 1 and (out.get("unresolved_unit_conflict") or len(scales_seen) > 1):
        out["ambiguous_unscoped_fallback"] = True
    return out


def merge_scoped_dictionaries(*dict_maps: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Merge dictionary maps preserving canonical source/directory/table scope & full conflict history."""
    merged: dict[str, dict[str, Any]] = {}
    for dmap in dict_maps:
        if not dmap:
            continue
        for k, entry in dmap.items():
            is_bare = k.startswith("col::") or "::" not in k
            merged[k] = _merge_dict_entry(merged.get(k), entry, is_bare_key=is_bare)
    return merged


def _is_dict_like_table(table_name: str, col_names: list[str], row_count: int) -> bool:
    tlow = table_name.lower()
    clow = {c.lower() for c in col_names}
    if any(tlow == h or tlow.endswith(f"_{h}") or tlow.startswith(f"{h}_") for h in DICT_TABLE_HINTS):
        return True
    if row_count <= 300 and len(clow & {"column_name", "field_name", "variable", "var_name", "field"}) >= 1 and len(
        clow & {"unit", "units", "description", "meaning", "data_type", "scale"}
    ) >= 1:
        return True
    return False


def _extract_dictionary_entries(
    df_dict: pd.DataFrame,
    source_label: str,
    source_path: str | Path,
) -> dict[str, dict[str, Any]]:
    """Extract dictionary metadata keyed by canonical `src::...::tbl::...::col::...` and conflict-safe keys."""
    mapping: dict[str, dict[str, Any]] = {}
    cols_low = {str(c).lower(): c for c in df_dict.columns}
    name_col = next(
        (cols_low[k] for k in ("column_name", "field_name", "variable", "var_name", "field", "name", "column") if k in cols_low),
        None,
    )
    if not name_col:
        return mapping
    tbl_col = next((cols_low[k] for k in ("table_name", "table", "dataset", "entity") if k in cols_low), None)
    unit_col = next((cols_low[k] for k in ("unit", "units", "uom", "measurement_unit") if k in cols_low), None)
    desc_col = next(
        (cols_low[k] for k in ("description", "meaning", "label", "definition", "notes", "note") if k in cols_low),
        None,
    )
    scale_col = next((cols_low[k] for k in ("scale", "type", "data_type", "role", "measurement_scale") if k in cols_low), None)

    src_key = canonical_source_key(source_path)
    dir_key = canonical_source_dir_key(source_path)

    for _, row in df_dict.iterrows():
        raw_name = row.get(name_col)
        if pd.isna(raw_name) or not str(raw_name).strip():
            continue
        col_key = str(raw_name).strip().lower()
        unit_val = str(row.get(unit_col)).strip() if (unit_col and pd.notna(row.get(unit_col))) else None
        if unit_val and unit_val.lower() in STRING_NA_SENTINELS:
            unit_val = None
        desc_val = str(row.get(desc_col)).strip() if (desc_col and pd.notna(row.get(desc_col))) else None
        if desc_val and desc_val.lower() in STRING_NA_SENTINELS:
            desc_val = None
        scale_val = str(row.get(scale_col)).strip() if (scale_col and pd.notna(row.get(scale_col))) else None
        if scale_val and scale_val.lower() in STRING_NA_SENTINELS:
            scale_val = None

        entry = {
            "canonical_name": str(raw_name).strip(),
            "unit": unit_val,
            "description": desc_val,
            "declared_scale": scale_val,
            "dictionary_source": source_label,
        }
        k_src_col = f"src::{src_key}::col::{col_key}"
        mapping[k_src_col] = _merge_dict_entry(mapping.get(k_src_col), entry, is_bare_key=False)

        if tbl_col and pd.notna(row.get(tbl_col)) and str(row.get(tbl_col)).strip():
            t_low = Path(str(row.get(tbl_col)).strip()).stem.lower()
            for kt in (
                f"src::{src_key}::tbl::{t_low}::col::{col_key}",
                f"dir::{dir_key}::tbl::{t_low}::col::{col_key}",
            ):
                mapping[kt] = _merge_dict_entry(mapping.get(kt), entry, is_bare_key=False)

        for kb in (f"col::{col_key}", col_key):
            mapping[kb] = _merge_dict_entry(mapping.get(kb), entry, is_bare_key=True)
    return mapping


def introspect_sqlite_database(
    db_path: Path,
    max_rows_per_table: int = 200_000,
    metadata_only: bool = False,
) -> dict[str, Any]:
    """Introspect SQLite schema, audit full-DB FK join grain under SQLite semantics, and load relations."""
    result: dict[str, Any] = {
        "db_path": str(db_path),
        "db_name": db_path.name,
        "status": "ok",
        "error": None,
        "table_errors": [],
        "join_grain_diagnostics": [],
        "tables": [],
        "dictionary_map": {},
        "provenance_records": [],
        "sql_queries_executed": [],
        "loaded_datasets": [],
    }
    try:
        conn = connect_sqlite_readonly(db_path)
    except Exception as exc:
        result["status"] = "connection_failed"
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    try:
        cur = conn.cursor()
        master_sql = (
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT GLOB 'sqlite_*' ORDER BY type, name;"
        )
        result["sql_queries_executed"].append({"purpose": "list_objects", "sql": master_sql})
        objects = cur.execute(master_sql).fetchall()

        raw_tables: dict[str, pd.DataFrame] = {}
        table_metas: dict[str, dict[str, Any]] = {}

        for obj_type, obj_name, ddl in objects:
            q_name = _quote_ident(obj_name)
            try:
                cnt_sql = f"SELECT COUNT(*) FROM {q_name};"
                result["sql_queries_executed"].append({"purpose": f"count:{obj_name}", "sql": cnt_sql})
                row_count = int(cur.execute(cnt_sql).fetchone()[0])

                pragma_ti = f"PRAGMA table_info({q_name});"
                result["sql_queries_executed"].append({"purpose": f"schema:{obj_name}", "sql": pragma_ti})
                cols_info = cur.execute(pragma_ti).fetchall()
                columns_meta = [
                    {
                        "cid": int(c[0]),
                        "name": str(c[1]),
                        "declared_type": str(c[2] or ""),
                        "notnull": bool(c[3]),
                        "default_value": c[4],
                        "pk_ordinal": int(c[5]),
                        "is_primary_key": int(c[5]) > 0,
                    }
                    for c in cols_info
                ]

                foreign_keys: list[dict[str, Any]] = []
                if obj_type == "table":
                    pragma_fk = f"PRAGMA foreign_key_list({q_name});"
                    result["sql_queries_executed"].append({"purpose": f"fk:{obj_name}", "sql": pragma_fk})
                    fks_raw = cur.execute(pragma_fk).fetchall()
                    foreign_keys = [
                        {
                            "id": int(fk[0]),
                            "seq": int(fk[1]),
                            "ref_table": str(fk[2]),
                            "from_col": str(fk[3]),
                            "to_col": str(fk[4]) if fk[4] is not None else None,
                        }
                        for fk in fks_raw
                    ]

                col_names = [c["name"] for c in columns_meta]
                is_dict = _is_dict_like_table(obj_name, col_names, row_count)
                truncated = row_count > max_rows_per_table
                pk_cols_ordered = [
                    c["name"] for c in sorted(columns_meta, key=lambda x: x["pk_ordinal"]) if c["is_primary_key"]
                ]

                order_clause = (
                    f" ORDER BY {', '.join(_quote_ident(c) for c in pk_cols_ordered)}"
                    if pk_cols_ordered
                    else (f" ORDER BY rowid" if (truncated and obj_type == "table") else "")
                )

                if metadata_only and not is_dict:
                    sample_sql = f"SELECT * FROM {q_name}{order_clause} LIMIT 3;"
                    result["sql_queries_executed"].append({"purpose": f"sample:{obj_name}", "sql": sample_sql})
                    df_sample = pd.read_sql_query(sample_sql, conn)
                    loaded_rows_n = int(len(df_sample))
                    sample_rows = df_sample.to_dict(orient="records")
                    select_sql = sample_sql
                else:
                    limit_sql = f" LIMIT {max_rows_per_table}" if truncated else ""
                    select_sql = f"SELECT * FROM {q_name}{order_clause}{limit_sql};"
                    result["sql_queries_executed"].append({"purpose": f"read:{obj_name}", "sql": select_sql})
                    df_tbl = pd.read_sql_query(select_sql, conn)
                    raw_tables[obj_name] = df_tbl
                    loaded_rows_n = int(len(df_tbl))
                    sample_rows = df_tbl.head(3).to_dict(orient="records")

                tmeta = {
                    "object_type": obj_type,
                    "name": obj_name,
                    "ddl": ddl,
                    "row_count": row_count,
                    "truncated": truncated,
                    "loaded_rows": loaded_rows_n,
                    "executed_sql": select_sql,
                    "columns": columns_meta,
                    "pk_columns": pk_cols_ordered,
                    "foreign_keys": foreign_keys,
                    "role": "dictionary_or_metadata" if is_dict else "data_table",
                    "sample_rows": sample_rows,
                }
                result["tables"].append(tmeta)
                table_metas[obj_name] = tmeta

                if is_dict and obj_name in raw_tables:
                    extracted = _extract_dictionary_entries(
                        raw_tables[obj_name], f"{db_path.name}::{obj_name}", db_path
                    )
                    if extracted:
                        result["dictionary_map"] = merge_scoped_dictionaries(result["dictionary_map"], extracted)
                    else:
                        result["provenance_records"].append(
                            {"table": obj_name, "rows": raw_tables[obj_name].head(50).to_dict(orient="records")}
                        )
            except Exception as obj_exc:
                result["table_errors"].append(
                    {"object_name": obj_name, "object_type": obj_type, "error": f"{type(obj_exc).__name__}: {obj_exc}"}
                )

        if result["table_errors"] and not table_metas:
            result["status"] = "query_failed"
            result["error"] = "; ".join(e["error"] for e in result["table_errors"])
            return result

        joined_children: set[str] = set()
        successfully_joined_lookups: set[str] = set()

        for tname, tmeta in table_metas.items():
            if tmeta["role"] != "data_table" or tmeta["object_type"] != "table" or tmeta["row_count"] == 0:
                continue
            fks_by_id: dict[int, list[dict[str, Any]]] = {}
            for fk in tmeta["foreign_keys"]:
                fks_by_id.setdefault(fk["id"], []).append(fk)

            valid_fk_groups: list[tuple[str, list[tuple[str, str]], dict[str, Any]]] = []
            child_col_names = {c["name"] for c in tmeta["columns"]}

            for fk_id in sorted(fks_by_id.keys()):
                comps = sorted(fks_by_id[fk_id], key=lambda x: x["seq"])
                rtable = comps[0]["ref_table"]
                if rtable == tname:
                    diag = {
                        "child_table": tname,
                        "parent_table": rtable,
                        "fk_pairs": [(c["from_col"], c["to_col"]) for c in comps],
                        "join_accepted": False,
                        "skip_reason": "self_referential_foreign_key",
                    }
                    result["join_grain_diagnostics"].append(diag)
                    continue
                if rtable not in table_metas:
                    msg = f"Referenced parent table '{rtable}' declared in FK on '{tname}' does not exist."
                    result["join_grain_diagnostics"].append(
                        {
                            "child_table": tname,
                            "parent_table": rtable,
                            "fk_pairs": [(c["from_col"], c["to_col"]) for c in comps],
                            "join_accepted": False,
                            "skip_reason": "missing_parent_table",
                            "error": msg,
                        }
                    )
                    result["table_errors"].append({"object_name": tname, "object_type": "fk_unresolved_parent", "error": msg})
                    continue

                rmeta = table_metas[rtable]
                parent_pks = rmeta["pk_columns"]
                parent_col_names = {c["name"] for c in rmeta["columns"]}
                col_pairs: list[tuple[str, str]] = []
                unresolvable_reason: str | None = None
                for pos_c, comp in enumerate(comps):
                    fc = comp["from_col"]
                    to_c = comp["to_col"]
                    if not to_c:
                        if pos_c < len(parent_pks):
                            to_c = parent_pks[pos_c]
                        else:
                            unresolvable_reason = f"Implicit parent PK missing at position {pos_c} on '{rtable}'."
                            break
                    if fc not in child_col_names or to_c not in parent_col_names:
                        unresolvable_reason = f"FK column pair ({fc} -> {rtable}.{to_c}) missing from table schema."
                        break
                    col_pairs.append((fc, to_c))

                if unresolvable_reason:
                    result["join_grain_diagnostics"].append(
                        {
                            "child_table": tname,
                            "parent_table": rtable,
                            "fk_pairs": col_pairs,
                            "join_accepted": False,
                            "skip_reason": "unresolvable_fk_columns",
                            "error": unresolvable_reason,
                        }
                    )
                    result["table_errors"].append(
                        {"object_name": tname, "object_type": "fk_unresolved_columns", "error": unresolvable_reason}
                    )
                    continue

                # Full-DB SQLite grain audit using SQLite's exact affinity & collation!
                q_child = _quote_ident(tname)
                q_parent = _quote_ident(rtable)
                p_nonnull_cond = " AND ".join(f"{_quote_ident(tc)} IS NOT NULL" for _, tc in col_pairs)
                p_group_cols = ", ".join(_quote_ident(tc) for _, tc in col_pairs)
                dup_sql = (
                    f"SELECT COUNT(*) FROM (SELECT 1 FROM {q_parent} "
                    f"WHERE {p_nonnull_cond} GROUP BY {p_group_cols} HAVING COUNT(*) > 1);"
                )
                parent_dup_groups = int(cur.execute(dup_sql).fetchone()[0])
                parent_unique = parent_dup_groups == 0

                c_any_null_cond = " OR ".join(f"{_quote_ident(fc)} IS NULL" for fc, _ in col_pairs)
                c_all_nonnull_cond = " AND ".join(f"c.{_quote_ident(fc)} IS NOT NULL" for fc, _ in col_pairs)
                c_all_nonnull_plain = " AND ".join(f"{_quote_ident(fc)} IS NOT NULL" for fc, _ in col_pairs)
                c_group_cols = ", ".join(_quote_ident(fc) for fc, _ in col_pairs)
                on_cond_audit = " AND ".join(
                    f"c.{_quote_ident(fc)} = p.{_quote_ident(tc)}" for fc, tc in col_pairs
                )

                child_null_fk = int(cur.execute(f"SELECT COUNT(*) FROM {q_child} WHERE {c_any_null_cond};").fetchone()[0])
                unmatched_sql = (
                    f"SELECT COUNT(*) FROM {q_child} c LEFT JOIN {q_parent} p ON ({on_cond_audit}) "
                    f"WHERE ({c_all_nonnull_cond}) AND p.{_quote_ident(col_pairs[0][1])} IS NULL;"
                )
                unmatched_nonnull = int(cur.execute(unmatched_sql).fetchone()[0])

                mult_sql = (
                    f"SELECT COUNT(*), COALESCE(MAX(cnt), 0) FROM "
                    f"(SELECT COUNT(*) AS cnt FROM {q_child} WHERE {c_all_nonnull_plain} GROUP BY {c_group_cols});"
                )
                distinct_child_keys, max_child_per_key = cur.execute(mult_sql).fetchone()

                full_join_cnt_sql = f"SELECT COUNT(*) FROM {q_child} c LEFT JOIN {q_parent} p ON ({on_cond_audit});"
                full_joined_rows = int(cur.execute(full_join_cnt_sql).fetchone()[0])
                no_fanout_full_db = full_joined_rows == tmeta["row_count"]

                join_ok = parent_unique and no_fanout_full_db
                grain_diag: dict[str, Any] = {
                    "child_table": tname,
                    "parent_table": rtable,
                    "fk_pairs": col_pairs,
                    "child_rows": int(tmeta["row_count"]),
                    "parent_rows": int(rmeta["row_count"]),
                    "full_joined_rows": full_joined_rows,
                    "parent_key_unique": parent_unique,
                    "no_fanout_verified_full_db": no_fanout_full_db,
                    "child_distinct_nonnull_keys": int(distinct_child_keys or 0),
                    "child_null_fk_rows": child_null_fk,
                    "child_unmatched_nonnull_fk_rows": unmatched_nonnull,
                    "max_child_rows_per_key": int(max_child_per_key or 0),
                    "join_accepted": join_ok,
                    "code_to_label_mappings": {},
                }
                result["join_grain_diagnostics"].append(grain_diag)

                if not join_ok:
                    result["table_errors"].append(
                        {
                            "object_name": tname,
                            "object_type": "fk_join_skipped_fanout_risk",
                            "error": (
                                f"Skipped auto-join {tname}->{rtable}: parent_key_unique={parent_unique}, "
                                f"full_joined_rows={full_joined_rows} vs child_rows={tmeta['row_count']}."
                            ),
                        }
                    )
                    continue
                if not metadata_only:
                    valid_fk_groups.append((rtable, col_pairs, grain_diag))

            if valid_fk_groups and not metadata_only:
                try:
                    base_alias = "t0"
                    base_col_names = [c["name"] for c in tmeta["columns"]]
                    select_parts = [
                        f"{base_alias}.{_quote_ident(c_name)} AS {_quote_ident(c_name)}" for c_name in base_col_names
                    ]
                    existing_names = {c_name.lower() for c_name in base_col_names}
                    join_clauses: list[str] = []
                    fk_replaced_cols: list[str] = []
                    alias_lineage: dict[str, str] = {}
                    code_to_label_mappings: dict[str, dict[str, Any]] = {}
                    join_warnings: list[dict[str, Any]] = []

                    for idx_g, (rtable, col_pairs, g_diag) in enumerate(valid_fk_groups, start=1):
                        ralias = f"r{idx_g}"
                        rmeta = table_metas[rtable]
                        on_preds = " AND ".join(
                            f"{base_alias}.{_quote_ident(fc)} = {ralias}.{_quote_ident(tc)}" for fc, tc in col_pairs
                        )
                        join_clauses.append(f"LEFT JOIN {_quote_ident(rtable)} {ralias} ON {on_preds}")
                        if g_diag["child_unmatched_nonnull_fk_rows"] > 0:
                            join_warnings.append(
                                {
                                    "type": "unmatched_foreign_key_rows",
                                    "severity": "high",
                                    "detail": (
                                        f"LEFT JOIN {tname}->{rtable} had {g_diag['child_unmatched_nonnull_fk_rows']} "
                                        "non-null child FK rows without a matching parent key."
                                    ),
                                }
                            )

                        to_set = {tc for _, tc in col_pairs}
                        verified_bijection_label_col: str | None = None
                        child_fk_card = g_diag["child_distinct_nonnull_keys"]

                        for rc in rmeta["columns"]:
                            if rc["name"] in to_set:
                                continue
                            cand_alias = rc["name"]
                            if cand_alias.lower() in existing_names:
                                cand_alias = f"{rtable}_{rc['name']}"
                            suffix_i = 2
                            while cand_alias.lower() in existing_names:
                                cand_alias = f"{rtable}_{rc['name']}_{suffix_i}"
                                suffix_i += 1
                            existing_names.add(cand_alias.lower())
                            alias_lineage[cand_alias.lower()] = f"{rtable.lower()}::{rc['name'].lower()}"
                            select_parts.append(f"{ralias}.{_quote_ident(rc['name'])} AS {_quote_ident(cand_alias)}")

                            # Verify complete, non-null, non-numeric 1-to-1 text label mapping on full matched keys!
                            if (
                                len(col_pairs) == 1
                                and 2 <= child_fk_card <= 20
                                and g_diag["child_null_fk_rows"] == 0
                                and g_diag["child_unmatched_nonnull_fk_rows"] == 0
                                and verified_bijection_label_col is None
                            ):
                                fc_single, tc_single = col_pairs[0]
                                map_sql = (
                                    f"SELECT DISTINCT c.{_quote_ident(fc_single)}, p.{_quote_ident(rc['name'])} "
                                    f"FROM {_quote_ident(tname)} c JOIN {_quote_ident(rtable)} p "
                                    f"ON c.{_quote_ident(fc_single)} = p.{_quote_ident(tc_single)};"
                                )
                                pairs_rows = cur.execute(map_sql).fetchall()
                                codes_set = {r[0] for r in pairs_rows if r[0] is not None}
                                labels_list = [r[1] for r in pairs_rows]
                                non_empty_labels = [
                                    str(v).strip()
                                    for v in labels_list
                                    if v is not None and str(v).strip() and str(v).strip().lower() not in STRING_NA_SENTINELS
                                ]
                                all_text_non_numeric = bool(non_empty_labels) and all(
                                    not _token_looks_strict_numeric(lbl) for lbl in non_empty_labels
                                )
                                if (
                                    len(pairs_rows) == child_fk_card
                                    and len(codes_set) == child_fk_card
                                    and len(non_empty_labels) == child_fk_card
                                    and len(set(non_empty_labels)) == child_fk_card
                                    and all_text_non_numeric
                                ):
                                    verified_bijection_label_col = cand_alias
                                    mapping_dict = {str(r[0]): str(r[1]).strip() for r in pairs_rows}
                                    code_to_label_mappings[fc_single] = {
                                        "label_column": cand_alias,
                                        "parent_table": rtable,
                                        "mapping": mapping_dict,
                                    }
                                    g_diag["code_to_label_mappings"][fc_single] = code_to_label_mappings[fc_single]

                        # Preserve original cultivar/species codes; only retire non-cultivar surrogate FK codes
                        # when a complete 1-to-1 text label bijection was verified!
                        if (
                            len(col_pairs) == 1
                            and verified_bijection_label_col is not None
                            and col_pairs[0][0].strip().lower() not in STRONG_CULTIVAR_SPECIES_NAMES
                        ):
                            fk_replaced_cols.append(col_pairs[0][0])

                    full_check_cnt = int(
                        cur.execute(
                            f"SELECT COUNT(*) FROM {_quote_ident(tname)} {base_alias} {' '.join(join_clauses)};"
                        ).fetchone()[0]
                    )
                    if full_check_cnt != tmeta["row_count"]:
                        result["table_errors"].append(
                            {
                                "object_name": tname,
                                "object_type": "fk_multi_join_fanout_blocked",
                                "error": f"Combined FK join row count {full_check_cnt} != child row count {tmeta['row_count']}.",
                            }
                        )
                    else:
                        order_c = (
                            f" ORDER BY {', '.join(f'{base_alias}.{_quote_ident(c)}' for c in tmeta['pk_columns'])}"
                            if tmeta["pk_columns"]
                            else (f" ORDER BY {base_alias}.rowid" if tmeta["truncated"] else "")
                        )
                        limit_tail = f"{order_c} LIMIT {max_rows_per_table}" if tmeta["truncated"] else order_c
                        join_sql = (
                            f"SELECT {', '.join(select_parts)} FROM {_quote_ident(tname)} {base_alias} "
                            f"{' '.join(join_clauses)}{limit_tail};"
                        )
                        result["sql_queries_executed"].append({"purpose": f"fk_join:{tname}", "sql": join_sql})
                        df_joined = pd.read_sql_query(join_sql, conn)

                        for rtable, _, _ in valid_fk_groups:
                            if table_metas[rtable]["row_count"] <= 20 and table_metas[rtable]["row_count"] < tmeta["row_count"]:
                                successfully_joined_lookups.add(rtable)
                        result["loaded_datasets"].append(
                            {
                                "dataset_id": make_stable_dataset_id(db_path, f"{tname}_joined"),
                                "source_type": "sqlite_fk_join",
                                "source_path": str(db_path),
                                "source_stem": db_path.stem,
                                "table_name": tname,
                                "base_table_columns": base_col_names,
                                "sql_query": join_sql,
                                "truncated": tmeta["truncated"],
                                "total_table_rows": tmeta["row_count"],
                                "declared_pk_columns": tmeta["pk_columns"],
                                "fk_surrogate_columns": fk_replaced_cols,
                                "code_to_label_mappings": code_to_label_mappings,
                                "alias_lineage": alias_lineage,
                                "join_warnings": join_warnings,
                                "provenance_records": result["provenance_records"],
                                "dataframe": df_joined,
                            }
                        )
                        joined_children.add(tname)
                except Exception as j_exc:
                    result["table_errors"].append(
                        {"object_name": tname, "object_type": "fk_join_failed", "error": f"{type(j_exc).__name__}: {j_exc}"}
                    )

        if not metadata_only:
            for tname, tmeta in table_metas.items():
                if tmeta["role"] != "data_table" or tmeta["row_count"] == 0:
                    continue
                if tname in joined_children or tname in successfully_joined_lookups:
                    continue
                if tname not in raw_tables:
                    continue
                result["loaded_datasets"].append(
                    {
                        "dataset_id": make_stable_dataset_id(db_path, tname),
                        "source_type": f"sqlite_{tmeta['object_type']}",
                        "source_path": str(db_path),
                        "source_stem": db_path.stem,
                        "table_name": tname,
                        "base_table_columns": [c["name"] for c in tmeta["columns"]],
                        "sql_query": tmeta["executed_sql"],
                        "truncated": tmeta["truncated"],
                        "total_table_rows": tmeta["row_count"],
                        "declared_pk_columns": tmeta["pk_columns"],
                        "fk_surrogate_columns": [],
                        "code_to_label_mappings": {},
                        "alias_lineage": {},
                        "join_warnings": [],
                        "provenance_records": result["provenance_records"],
                        "dataframe": raw_tables[tname],
                    }
                )
    except Exception as exc:
        result["status"] = "query_failed"
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()

    return result


def _token_looks_strict_numeric(tok: str) -> bool:
    s = tok.strip().strip('"').strip("'")
    if not s or not STRICT_PLAIN_NUM_RE.match(s):
        return False
    try:
        return math.isfinite(float(s.replace(",", "")))
    except ValueError:
        return False


def _detect_headerless_and_delimiter(path: Path) -> tuple[str, bool, str, bool]:
    with path.open("rb") as fh:
        raw = fh.read(32768)

    encoding = "utf-8-sig"
    try:
        sample = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        encoding = "latin-1"
        sample = raw.decode("latin-1", errors="replace")

    raw_lines = sample.splitlines()
    if len(raw) == 32768 and len(raw_lines) > 1:
        raw_lines = raw_lines[:-1]

    has_hash_comments = any(ln.lstrip().startswith("#") for ln in raw_lines[:15])
    lines = [ln for ln in raw_lines if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return encoding, True, ",", has_hash_comments

    ext = path.suffix.lower()
    if ext in {".tsv", ".tab"}:
        delim = "\t"
    else:
        try:
            dialect = csv.Sniffer().sniff("\n".join(lines[:10]), delimiters=",\t;|")
            delim = dialect.delimiter
        except Exception:
            delim = "\t" if ("\t" in lines[0] and "," not in lines[0]) else ","

    first_tokens = next(csv.reader([lines[0]], delimiter=delim))
    non_empty = [t.strip() for t in first_tokens if t.strip()]
    if not non_empty:
        return encoding, True, delim, has_hash_comments

    num_count = sum(1 for t in non_empty if _token_looks_strict_numeric(t))
    later_tokens: set[str] = set()
    for ln in lines[1:15]:
        for t in next(csv.reader([ln], delimiter=delim)):
            if t.strip():
                later_tokens.add(t.strip())
    repeated_in_body = sum(1 for t in non_empty if t in later_tokens)

    if (num_count / len(non_empty)) >= 0.5:
        has_header = False
    elif ext == ".data" and repeated_in_body >= max(1, len(non_empty) // 2):
        has_header = False
    else:
        has_header = True
    return encoding, has_header, delim, has_hash_comments


def _infer_headerless_column_names(df: pd.DataFrame) -> list[str]:
    nrows, ncols = df.shape
    if ncols == 5 and nrows in (149, 150):
        last_vals = {str(x).strip().lower() for x in df.iloc[:, 4].dropna().unique()}
        if any("setosa" in v or "versicolor" in v or "virginica" in v for v in last_vals):
            return ["sepal_length_cm", "sepal_width_cm", "petal_length_cm", "petal_width_cm", "species"]
    if ncols == 14 and nrows in (177, 178):
        first_vals = set(pd.to_numeric(df.iloc[:, 0], errors="coerce").dropna().unique().tolist())
        if first_vals == {1.0, 2.0, 3.0}:
            return [
                "cultivar_class",
                "alcohol",
                "malic_acid",
                "ash",
                "alcalinity_of_ash",
                "magnesium",
                "total_phenols",
                "flavanoids",
                "nonflavanoid_phenols",
                "proanthocyanins",
                "color_intensity",
                "hue",
                "od280_od315_of_diluted_wines",
                "proline",
            ]
    return [f"col_{i + 1}" for i in range(ncols)]


def _ensure_unique_str_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    seen: dict[str, int] = {}
    new_cols: list[str] = []
    renamed: list[str] = []
    for idx, c in enumerate(df.columns):
        base = str(c).strip() or f"unnamed_col_{idx + 1}"
        if base in seen:
            seen[base] += 1
            unique_c = f"{base}__dup{seen[base]}"
            renamed.append(unique_c)
            new_cols.append(unique_c)
        else:
            seen[base] = 1
            new_cols.append(base)
    out = df.copy()
    out.columns = new_cols
    return out, renamed


def load_tabular_file(file_path: Path, max_rows: int | None = None) -> list[dict[str, Any]]:
    ext = file_path.suffix.lower()
    datasets: list[dict[str, Any]] = []

    if ext in {".xlsx", ".xls"}:
        xl = pd.ExcelFile(file_path)
        for sheet in xl.sheet_names:
            df = xl.parse(sheet, dtype=object, nrows=max_rows)
            if not df.empty:
                df, _ = _ensure_unique_str_columns(df)
                datasets.append(
                    {
                        "dataset_id": make_stable_dataset_id(file_path, sheet),
                        "source_type": "excel_sheet",
                        "source_path": str(file_path),
                        "source_stem": file_path.stem,
                        "table_name": sheet,
                        "sql_query": None,
                        "declared_pk_columns": [],
                        "dataframe": df,
                    }
                )
        return datasets

    if ext == ".parquet":
        df = pd.read_parquet(file_path)
        if max_rows is not None:
            df = df.head(max_rows)
        df, _ = _ensure_unique_str_columns(df)
        return [
            {
                "dataset_id": make_stable_dataset_id(file_path),
                "source_type": "parquet",
                "source_path": str(file_path),
                "source_stem": file_path.stem,
                "table_name": file_path.name,
                "sql_query": None,
                "declared_pk_columns": [],
                "dataframe": df,
            }
        ]

    if ext in {".json", ".jsonl"}:
        if ext == ".jsonl":
            lines = [ln for ln in file_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            if max_rows is not None:
                lines = lines[:max_rows]
            rows = [json.loads(ln) for ln in lines]
            df = pd.DataFrame(rows)
        else:
            raw = json.loads(file_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, list):
                df = pd.DataFrame(raw[:max_rows] if max_rows is not None else raw)
            elif isinstance(raw, dict):
                arr_key = next((k for k in ("data", "rows", "records") if isinstance(raw.get(k), list)), None)
                if not arr_key:
                    return []
                arr = raw[arr_key]
                df = pd.DataFrame(arr[:max_rows] if max_rows is not None else arr)
            else:
                return []
        for col in df.columns:
            if df[col].map(lambda v: isinstance(v, (dict, list))).any():
                df[col] = df[col].map(
                    lambda v: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else v
                )
        df, _ = _ensure_unique_str_columns(df)
        return [
            {
                "dataset_id": make_stable_dataset_id(file_path),
                "source_type": "json_records",
                "source_path": str(file_path),
                "source_stem": file_path.stem,
                "table_name": file_path.name,
                "sql_query": None,
                "declared_pk_columns": [],
                "dataframe": df,
            }
        ]

    encoding, has_header, delim, has_hash_comments = _detect_headerless_and_delimiter(file_path)
    df = pd.read_csv(
        file_path,
        sep=delim,
        header=0 if has_header else None,
        encoding=encoding,
        dtype=object,
        keep_default_na=False,
        skip_blank_lines=True,
        comment="#" if has_hash_comments else None,
        nrows=max_rows,
    )
    if not has_header:
        df.columns = _infer_headerless_column_names(df)
    df, _ = _ensure_unique_str_columns(df)

    return [
        {
            "dataset_id": make_stable_dataset_id(file_path),
            "source_type": "delimited_text_headerless" if not has_header else "delimited_text",
            "source_path": str(file_path),
            "source_stem": file_path.stem,
            "table_name": file_path.name,
            "sql_query": None,
            "declared_pk_columns": [],
            "dataframe": df,
        }
    ]


def parse_dictionary_from_metadata_files(metadata_paths: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Extract canonically scoped variable dictionaries & source provenance from metadata files (excluding task.md)."""
    combined: dict[str, dict[str, Any]] = {}
    provenance_snippets: list[str] = []
    md_table_row_re = re.compile(r"^\s*\|\s*`?([A-Za-z0-9_.\- ()/]+?)`?\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|")

    for mp in metadata_paths:
        p = Path(mp)
        if not p.is_file():
            continue
        # Never treat task.md prompt prose as data-source provenance or dictionary metadata!
        if p.name.lower() == "task.md":
            continue
        ext = p.suffix.lower()
        txt = p.read_text(encoding="utf-8", errors="replace")
        provenance_snippets.append(f"[{p.name}] {txt[:2000]}")
        src_key = canonical_source_key(p)
        dir_key = canonical_source_dir_key(p)

        if ext == ".json":
            try:
                obj = json.loads(txt)
                if isinstance(obj, dict):
                    vars_node = obj.get("variables") or obj.get("columns") or obj.get("fields") or obj.get("data_dictionary")
                    if isinstance(vars_node, list):
                        combined = merge_scoped_dictionaries(
                            combined, _extract_dictionary_entries(pd.DataFrame(vars_node), p.name, p)
                        )
                    elif isinstance(vars_node, dict):
                        local_m: dict[str, dict[str, Any]] = {}
                        target_tbl = str(obj.get("table") or obj.get("dataset") or "").strip().lower()
                        for col_k, info in vars_node.items():
                            if isinstance(info, dict):
                                entry = {
                                    "canonical_name": col_k,
                                    "unit": info.get("unit") or info.get("units"),
                                    "description": info.get("description") or info.get("meaning"),
                                    "declared_scale": info.get("type") or info.get("scale") or info.get("role"),
                                    "dictionary_source": p.name,
                                }
                                ck = col_k.strip().lower()
                                local_m[f"src::{src_key}::col::{ck}"] = _merge_dict_entry(
                                    local_m.get(f"src::{src_key}::col::{ck}"), entry
                                )
                                if target_tbl:
                                    kt = f"dir::{dir_key}::tbl::{Path(target_tbl).stem}::col::{ck}"
                                    local_m[kt] = _merge_dict_entry(local_m.get(kt), entry)
                                for kb in (f"col::{ck}", ck):
                                    local_m[kb] = _merge_dict_entry(local_m.get(kb), entry, is_bare_key=True)
                        combined = merge_scoped_dictionaries(combined, local_m)
            except Exception:
                pass
        elif ext in {".yaml", ".yml"}:
            try:
                import yaml  # type: ignore

                obj = yaml.safe_load(txt)
                if isinstance(obj, dict):
                    vars_node = obj.get("variables") or obj.get("columns") or obj.get("fields")
                    if isinstance(vars_node, list):
                        combined = merge_scoped_dictionaries(
                            combined, _extract_dictionary_entries(pd.DataFrame(vars_node), p.name, p)
                        )
            except Exception:
                pass
        elif ext in {".md", ".txt", ".names"}:
            local_md: dict[str, dict[str, Any]] = {}
            for line in txt.splitlines():
                m = md_table_row_re.match(line)
                if m:
                    c1, c2, c3 = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
                    if c1.lower() in {"field", "column", "variable", "name", "---", "-"} or set(c1) <= {"-", ":"}:
                        continue
                    cand_unit = c2 if len(c2) <= 16 and any(u in c2.lower() for u in ("g", "m", "l", "pa", "%", "day", "cm", "mol")) else (
                        c3 if len(c3) <= 16 and any(u in c3.lower() for u in ("g", "m", "l", "pa", "%", "day", "cm", "mol")) else None
                    )
                    if cand_unit:
                        ck = c1.lower()
                        entry = {
                            "canonical_name": c1,
                            "unit": cand_unit,
                            "description": c3 if cand_unit == c2 else c2,
                            "declared_scale": None,
                            "dictionary_source": p.name,
                        }
                        local_md[f"src::{src_key}::col::{ck}"] = _merge_dict_entry(
                            local_md.get(f"src::{src_key}::col::{ck}"), entry
                        )
                        for kb in (f"col::{ck}", ck):
                            local_md[kb] = _merge_dict_entry(local_md.get(kb), entry, is_bare_key=True)
            combined = merge_scoped_dictionaries(combined, local_md)
    return combined, provenance_snippets


def bind_case_dictionary(case_path, datasets, existing):
    """Use a structured case dictionary without treating task prose as observations.
    Restrict case declarations to one matching relation. Never apply a table's unit
    to every same-named column or prefer it silently to a conflicting data dictionary.
    """
    obj = json.loads(Path(case_path).read_text(encoding="utf-8-sig"))
    doc = obj.get("data_dictionary") if isinstance(obj,dict) else None
    if not isinstance(doc,(list,dict)):
        return existing
    scope = doc if isinstance(doc,dict) else {}
    node = next((scope[k] for k in ("fields","columns","variables")
                 if isinstance(scope.get(k),(list,dict))),doc)
    if isinstance(node,dict):
        node = [dict(item,column_name=name) for name,item in node.items() if isinstance(item,dict)]
    mapping = dict(existing)
    relations={(str(d.get("source_path","")),str(d.get("table_name",""))) for d in datasets}
    for row in node:
        if not isinstance(row,dict):
            continue
        col=next((row[n].strip() for n in ("column_name","field_name","column","field","name","variable")
                  if isinstance(row.get(n),str) and row[n].strip()),None)
        if not col:
            continue
        table=row.get("table_name") or row.get("table") or scope.get("table_name") or scope.get("table")
        source=row.get("file") or row.get("source_file") or scope.get("file") or scope.get("source_file")
        if not source and len(relations)>1 and isinstance(obj.get("dataset"),str) and Path(obj["dataset"]).suffix:
            source=obj["dataset"]
        hits=[(p,t) for p,t in relations if (not table or str(table).casefold()==t.casefold())
              and (not source or Path(str(source)).name.casefold()==Path(p).name.casefold())]
        if len(hits)!=1:
            continue
        p,t=hits[0]
        one=dict(row,column_name=col,table_name=t)
        parsed=_extract_dictionary_entries(pd.DataFrame([one]),"case.json#/data_dictionary",p)
        key=f"src::{canonical_source_key(p)}::tbl::{Path(t).stem.lower()}::col::{col.lower()}"
        entry=parsed.get(key) or parsed.get("col::"+col.lower())
        if entry:
            prior=_lookup_column_dict(col,p,t,{},mapping)
            mapping[key]=_merge_dict_entry(prior or None,entry)
    return mapping


def _lookup_column_dict(
    col_name: str,
    source_path: str | Path,
    table_name: str,
    alias_lineage: dict[str, str],
    dict_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Resolve column metadata by canonical source identity + column lineage, blocking unresolved unit conflicts."""
    clow = col_name.strip().lower()
    src_key = canonical_source_key(source_path)
    dir_key = canonical_source_dir_key(source_path)
    tlow = Path(table_name).stem.lower()

    lineage_target = alias_lineage.get(clow, "")
    lin_tbl, lin_col = ("", "")
    if "::" in lineage_target:
        lin_tbl, lin_col = lineage_target.split("::", 1)

    candidate_keys = [
        f"src::{src_key}::tbl::{tlow}::col::{clow}",
        f"src::{src_key}::tbl::{lin_tbl}::col::{lin_col}" if lin_col else "",
        f"dir::{dir_key}::tbl::{tlow}::col::{clow}" if dir_key else "",
        f"dir::{dir_key}::tbl::{lin_tbl}::col::{lin_col}" if (dir_key and lin_col) else "",
        f"src::{src_key}::col::{clow}",
        f"src::{src_key}::col::{lin_col}" if lin_col else "",
    ]
    for ck in candidate_keys:
        if ck and ck in dict_map:
            hit = dict(dict_map[ck])
            if hit.get("unresolved_unit_conflict") or hit.get("unit_conflict"):
                hit["unit"] = None
            return hit

    fallback = dict_map.get(f"col::{clow}") or dict_map.get(clow) or {}
    if fallback.get("unresolved_unit_conflict") or fallback.get("unit_conflict") or fallback.get("ambiguous_unscoped_fallback"):
        return {
            "unit": None,
            "unit_conflict": fallback.get("unit_conflict"),
            "unresolved_unit_conflict": True,
            "description": fallback.get("description"),
            "declared_scale": None if fallback.get("scale_conflict") else fallback.get("declared_scale"),
            "dictionary_source": "ambiguous_or_conflicting_metadata",
        }
    return dict(fallback)


def _infer_unit_from_colname(col_name: str) -> str | None:
    for pat in HEADER_UNIT_PATTERNS:
        m = pat.search(col_name.strip())
        if m:
            raw_u = m.group(1).strip()
            norm_map = {
                "kg_m3": "kg/m^3",
                "mg_l": "mg/L",
                "ug_l": "μg/L",
                "g_l": "g/L",
                "mpa": "MPa",
                "pct": "%",
                "percent": "%",
                "day": "days",
            }
            return norm_map.get(raw_u.lower(), raw_u)
    return None


def _find_iris_columns(df: pd.DataFrame) -> dict[str, str] | None:
    """Bind the 4 Iris morphological traits explicitly by semantic column names (never blind positional order)."""
    mapping: dict[str, str] = {}
    for col in df.columns:
        st = canonicalize_column_stem(col)
        if ("sepal" in st and ("len" in st or st.endswith("_l"))) and "sepal_length" not in mapping:
            mapping["sepal_length"] = col
        elif ("sepal" in st and ("wid" in st or st.endswith("_w"))) and "sepal_width" not in mapping:
            mapping["sepal_width"] = col
        elif ("petal" in st and ("len" in st or st.endswith("_l"))) and "petal_length" not in mapping:
            mapping["petal_length"] = col
        elif ("petal" in st and ("wid" in st or st.endswith("_w"))) and "petal_width" not in mapping:
            mapping["petal_width"] = col
    if len(mapping) == 4 and all(pd.api.types.is_numeric_dtype(df[c]) for c in mapping.values()):
        return mapping
    return None


def _verify_dataset_attribution_and_variant(
    df: pd.DataFrame,
    measurement_cols: list[str],
    source_path: str,
    provenance_texts: list[str],
    row_locator_map: list[dict[str, Any]],
    bound_group_col: str | None = None,
    bound_target_col: str | None = None,
) -> dict[str, Any]:
    """Verify Bezdek Iris (named cols + rows 35/38 + Virginica tie), Wine (bound cultivar), and Concrete grain."""
    nr = len(df)
    cols_low = " ".join(c.lower() for c in df.columns)
    # Only data-source paths, DB provenance tables, and non-task metadata files count toward source attribution!
    prov_blob = (source_path + " " + " ".join(provenance_texts)).lower()
    info: dict[str, Any] = {"detected_family": None, "verified_variant": None, "notes": [],
        "verification_scope":"Structure, group counts or named spot checks only. No byte identity with an external source is implied."}

    # 1. UCI Iris (150 rows: bind named columns, check rows 35/38 locators, species counts, and Virginica tie!)
    iris_map = _find_iris_columns(df) if nr == 150 else None
    if nr == 150 and (iris_map is not None or ("sepal" in cols_low or "petal" in cols_low)):
        info["detected_family"] = "UCI_Iris_150"
        bezdek_source_attributed = "bezdek" in prov_blob
        if iris_map is None:
            info["verified_variant"] = "UCI_Iris_150_unverified_column_mapping"
            info["notes"].append("Could not establish 1-to-1 named mapping for all 4 Iris traits.")
            return info

        ordered_cols = [
            iris_map["sepal_length"],
            iris_map["sepal_width"],
            iris_map["petal_length"],
            iris_map["petal_width"],
        ]
        sp_col = bound_group_col if (bound_group_col and bound_group_col in df.columns) else next(
            (c for c in df.columns if canonicalize_column_stem(c) in {"species", "class", "variety", "label"}),
            None,
        )
        mat = np.round(df[ordered_cols].to_numpy(dtype=float), 4)
        vec35 = np.array([4.9, 3.1, 1.5, 0.2])
        vec38 = np.array([4.9, 3.6, 1.4, 0.1])
        vec_virg_tie = np.array([5.8, 2.7, 5.1, 1.9])

        hits35 = [int(i) for i in np.where(np.all(np.isclose(mat, vec35, atol=1e-4), axis=1))[0]]
        hits38 = [int(i) for i in np.where(np.all(np.isclose(mat, vec38, atol=1e-4), axis=1))[0]]
        hits_tie = [int(i) for i in np.where(np.all(np.isclose(mat, vec_virg_tie, atol=1e-4), axis=1))[0]]

        def _is_setosa(idx_i: int) -> bool:
            if not sp_col:
                return True
            return "setosa" in str(df[sp_col].iloc[idx_i]).lower() or str(df[sp_col].iloc[idx_i]).strip() in {"0", "1"}

        def _is_virginica(idx_i: int) -> bool:
            if not sp_col:
                return True
            return "virginica" in str(df[sp_col].iloc[idx_i]).lower() or str(df[sp_col].iloc[idx_i]).strip() in {"2", "3"}

        setosa_35_ok = any(_is_setosa(i) for i in hits35)
        setosa_38_ok = any(_is_setosa(i) for i in hits38)
        positional_35_ok = any(row_locator_map[i]["raw_row_number"] == 35 and _is_setosa(i) for i in hits35 if i < len(row_locator_map))
        positional_38_ok = any(row_locator_map[i]["raw_row_number"] == 38 and _is_setosa(i) for i in hits38 if i < len(row_locator_map))
        virginica_tie_locators = [
            row_locator_map[i] for i in hits_tie if i < len(row_locator_map) and _is_virginica(i)
        ]

        species_counts = df[sp_col].dropna().astype(str).value_counts().to_dict() if sp_col else {}
        balanced_50 = sorted(species_counts.values()) == [50, 50, 50] if species_counts else False
        n_val_dups = int(df.duplicated(subset=ordered_cols + ([sp_col] if sp_col else []), keep="first").sum())

        info["iris_provenance_audit"] = {
            "bound_feature_order": ordered_cols,
            "species_column": sp_col,
            "species_counts": species_counts,
            "balanced_50_per_species": balanced_50,
            "bezdek_source_metadata_attributed": bezdek_source_attributed,
            "value_concordance_vec35_4_9_3_1_1_5_0_2": setosa_35_ok,
            "value_concordance_vec38_4_9_3_6_1_4_0_1": setosa_38_ok,
            "positional_row35_38_verified": bool(positional_35_ok and positional_38_ok),
            "virginica_tie_5_8_2_7_5_1_1_9_count": len(virginica_tie_locators),
            "virginica_tie_locators": virginica_tie_locators,
            "total_exact_feature_species_ties": n_val_dups,
        }

        if setosa_35_ok and setosa_38_ok and balanced_50 and len(virginica_tie_locators) == 2 and n_val_dups == 1:
            if positional_35_ok and positional_38_ok:
                info["verified_variant"] = (
                    "UCI_Iris_150_Bezdek_source_declared_spot_checks_match"
                    if bezdek_source_attributed
                    else "UCI_Iris_150_Bezdek_rows35_38_match"
                )
            else:
                info["verified_variant"] = "UCI_Iris_150_Bezdek_value_concordant_reordered"
            info["notes"].append(
                f"Verified named Bezdek Iris vectors (positional_rows_35_38={positional_35_ok and positional_38_ok}, "
                f"source_attributed={bezdek_source_attributed}) and single Virginica tie pair ({len(virginica_tie_locators)} rows)."
            )
        else:
            info["verified_variant"] = "UCI_Iris_150_non_bezdek_or_modified"
        return info

    # 2. UCI Wine (178 rows, verify counts specifically on the bound cultivar column!)
    if nr == 178 and ("proline" in cols_low or "flavanoids" in cols_low or "malic" in cols_low):
        info["detected_family"] = "UCI_Wine_178"
        cult_col = bound_group_col if (bound_group_col and bound_group_col in df.columns) else next(
            (
                c
                for c in df.columns
                if c.strip().lower() in STRONG_CULTIVAR_SPECIES_NAMES
                or canonicalize_column_stem(c) in {"cultivar", "class"}
            ),
            None,
        )
        if cult_col and cult_col in df.columns:
            vc_raw = df[cult_col].dropna()
            vc_str = {str(k).strip(): int(v) for k, v in vc_raw.astype(str).value_counts().to_dict().items()}
            # Normalize numeric-like keys ("1.0" -> "1") for exact integer mapping verification
            norm_vc: dict[str, int] = {}
            for k, v in vc_str.items():
                try:
                    fk = float(k)
                    nk = str(int(fk)) if fk.is_integer() else k
                except ValueError:
                    nk = k
                norm_vc[nk] = norm_vc.get(nk, 0) + v

            exact_123 = norm_vc == {"1": 59, "2": 71, "3": 48}
            sorted_ok = sorted(norm_vc.values()) == [48, 59, 71]
            chem_cols = [
                c for c in measurement_cols if c != cult_col and pd.api.types.is_numeric_dtype(df[c])
            ]
            info["wine_cultivar_audit"] = {
                "bound_cultivar_column": cult_col,
                "cultivar_counts": norm_vc,
                "exact_integer_1_59_2_71_3_48": exact_123,
                "chemical_feature_count": len(chem_cols),
            }
            if exact_123 or (sorted_ok and not set(norm_vc.keys()) <= {"1", "2", "3"}):
                info["verified_variant"] = (
                    "UCI_Wine_178_3cultivars_1_59_2_71_3_48_counts_match"
                    if exact_123
                    else "UCI_Wine_178_3cultivars_labeled_59_71_48_counts_match"
                )
                info["cultivar_counts"] = norm_vc
            else:
                info["verified_variant"] = "UCI_Wine_178_modified_cultivar_distribution"
        else:
            info["verified_variant"] = "UCI_Wine_178_unbound_cultivar_column"
        return info

    # 3. UCI Concrete (1,030 rows: separate 7-ingredient formulations, 8-predictor age clusters, and exact ties!)
    if nr == 1030 and ("cement" in cols_low or "slag" in cols_low or "strength" in cols_low):
        info["detected_family"] = "UCI_Concrete_1030"
        info["verified_variant"] = "UCI_Concrete_1030_schema_compatible"
        if bound_target_col and bound_target_col in df.columns:
            strength_cols = [bound_target_col]
        else:
            strength_cols = [c for c in measurement_cols if "strength" in c.lower()]
        pred_cols = [c for c in measurement_cols if c not in strength_cols and pd.api.types.is_numeric_dtype(df[c])]
        age_cols = [c for c in pred_cols if canonicalize_column_stem(c) in {"age", "curing_age", "age_day"}]
        ingredient_cols = [c for c in pred_cols if c not in age_cols]

        if strength_cols and len(pred_cols) >= 7:
            full_cols = pred_cols + strength_cols
            n_unique_full = int(len(df.drop_duplicates(subset=full_cols)))
            n_unique_form_age = int(len(df.drop_duplicates(subset=pred_cols)))
            form_age_sizes = df.groupby(pred_cols, dropna=False).size()
            n_unique_ing = int(len(df.drop_duplicates(subset=ingredient_cols))) if ingredient_cols else n_unique_form_age
            ing_sizes = df.groupby(ingredient_cols, dropna=False).size() if ingredient_cols else form_age_sizes

            info["concrete_grain_audit"] = {
                "n_total_records": nr,
                "response_column": strength_cols[0],
                "age_column": age_cols[0] if age_cols else None,
                "ingredient_columns": ingredient_cols,
                "predictor_columns": pred_cols,
                "n_unique_7ingredient_formulations": n_unique_ing,
                "multi_observation_7ingredient_clusters": int((ing_sizes > 1).sum()),
                "max_7ingredient_cluster_size": int(ing_sizes.max()) if len(ing_sizes) else 1,
                "n_unique_predictor_age_formulations": n_unique_form_age,
                "singleton_predictor_age_cells": int((form_age_sizes == 1).sum()),
                "multi_specimen_predictor_age_clusters": int((form_age_sizes > 1).sum()),
                "max_predictor_age_cluster_size": int(form_age_sizes.max()) if len(form_age_sizes) else 1,
                "same_formulation_age_replicate_rows": nr - n_unique_form_age,
                "n_unique_full_records_including_strength": n_unique_full,
                "exact_full_measurement_repeats": nr - n_unique_full,
                "exact_ties_provenance_classification": "excess_identical_full_records_source_evidence_required_to_distinguish_repeat_specimens_vs_duplicate_exports",
            }
        return info

    return info


def _series_looks_datetime(s_nonnull: pd.Series) -> bool:
    head = s_nonnull.astype(str).str.strip().head(50)
    if len(head) == 0:
        return False
    if head.map(lambda x: bool(ISO_DATE_LIKE_RE.match(x))).mean() >= 0.85:
        return True
    if head.map(lambda x: len(x) >= 8 and ("-" in x or "/" in x) and any(ch.isdigit() for ch in x)).mean() < 0.85:
        return False
    try:
        parsed = pd.to_datetime(head, errors="coerce", format="mixed")
    except TypeError:
        parsed = pd.to_datetime(head, errors="coerce")
    return float(parsed.notna().mean()) >= 0.90


def clean_and_profile_dataset(
    dataset_rec: dict[str, Any],
    dictionary_map: dict[str, dict[str, Any]] | None = None,
    dedup_policy: str = "auto",
    role_overrides: dict[str, Any] | None = None,
    provenance_texts: list[str] | None = None,
) -> dict[str, Any]:
    """Clean, coerce, audit units/missingness/duplicates/scales & preserve shared raw-to-clean row locators."""
    dict_map = dictionary_map or {}
    roles = role_overrides or {}
    prov_texts = list(provenance_texts or [])
    for pr in dataset_rec.get("provenance_records", []) or []:
        prov_texts.append(json.dumps(pr, ensure_ascii=False))

    raw_df, dup_col_renames = _ensure_unique_str_columns(dataset_rec["dataframe"].reset_index(drop=True))
    raw_n, raw_ncols = raw_df.shape
    table_name = str(dataset_rec.get("table_name", ""))
    source_path = str(dataset_rec.get("source_path", "data"))
    source_stem = str(dataset_rec.get("source_stem") or Path(source_path).stem)
    alias_lineage = dataset_rec.get("alias_lineage", {}) or {}

    explicit_obs_key = roles.get("obs_key")
    explicit_group_col = roles.get("group_col")
    explicit_target_col = roles.get("target_col")
    explicit_features = set(roles.get("feature_cols") or [])

    cleaning_rules_applied: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = list(dataset_rec.get("join_warnings", []) or [])
    needs_confirmation: list[dict[str, Any]] = []
    column_profiles: list[dict[str, Any]] = []

    raw_exact_full_row_dups = int(raw_df.duplicated(keep="first").sum())

    if dataset_rec.get("truncated"):
        anomalies.append(
            {
                "type": "table_row_cap_truncated",
                "severity": "critical",
                "loaded_rows": raw_n,
                "total_table_rows": dataset_rec.get("total_table_rows"),
                "detail": f"Table '{table_name}' exceeded row cap; loaded {raw_n} of {dataset_rec.get('total_table_rows')} rows.",
            }
        )

    if dup_col_renames:
        anomalies.append(
            {
                "type": "duplicate_column_headers_disambiguated",
                "severity": "medium",
                "renamed_columns": dup_col_renames,
                "detail": f"Disambiguated duplicate column headers: {dup_col_renames}.",
            }
        )

    work_df = raw_df.copy()
    unit_cols = [c for c in work_df.columns if c.strip().lower() in {"unit", "units", "uom", "measurement_unit"}]
    fk_surrogates = set(dataset_rec.get("fk_surrogate_columns", []) or [])
    if explicit_group_col and explicit_group_col in fk_surrogates:
        fk_surrogates.discard(explicit_group_col)

    # Step 1: Identify Primary Key / Identifier columns BEFORE numeric coercion
    declared_pks = [c for c in dataset_rec.get("declared_pk_columns", []) if c in work_df.columns]
    inferred_id_cols: list[str] = []
    if explicit_obs_key and explicit_obs_key in work_df.columns:
        inferred_id_cols.append(explicit_obs_key)
    else:
        for pk_c in declared_pks:
            if pk_c != explicit_group_col and pk_c.strip().lower() not in STRONG_CULTIVAR_SPECIES_NAMES:
                inferred_id_cols.append(pk_c)

    for col in work_df.columns:
        if col in inferred_id_cols or col in fk_surrogates or col == explicit_group_col or col == explicit_target_col or col in explicit_features:
            continue
        clow = col.strip().lower()
        if clow in STRONG_CULTIVAR_SPECIES_NAMES:
            continue
        d_info = _lookup_column_dict(col, source_path, table_name, alias_lineage, dict_map)
        decl_role = str(d_info.get("declared_scale") or "").strip().lower()
        if decl_role in EXACT_ID_DECLARED_ROLES:
            inferred_id_cols.append(col)
            continue
        if clow in ID_NAME_HINTS or (clow.endswith("_id") and clow not in GROUP_NAME_HINTS):
            non_null = work_df[col].replace(list(STRING_NA_SENTINELS), np.nan).dropna()
            if len(non_null) > 0 and non_null.nunique() >= int(0.85 * len(non_null)) and non_null.nunique() > 10:
                inferred_id_cols.append(col)
                if not declared_pks:
                    break

    # Build immutable raw source locators BEFORE any deduplication or reset_index!
    def _build_obs_key_str(df_src: pd.DataFrame, r_idx: int) -> str | None:
        if not inferred_id_cols:
            return None
        vals = [df_src[c].iloc[r_idx] for c in inferred_id_cols]
        if all(pd.isna(v) for v in vals):
            return None
        return "|".join("" if pd.isna(v) else str(v).strip() for v in vals)

    raw_locators_all: list[dict[str, Any]] = [
        {
            "raw_row_index": r_i,
            "raw_row_number": r_i + 1,
            "obs_key": _build_obs_key_str(raw_df, r_i),
        }
        for r_i in range(raw_n)
    ]

    protected_non_numeric_cols = set(inferred_id_cols) | set(unit_cols) | fk_surrogates

    # Step 2: Sentinel missing normalization, non-finite quarantine, string-numeric coercion & embedded unit audit
    embedded_units_found: dict[str, str] = {}
    quarantined_unit_cols: set[str] = set()
    superseded_mixed_cols: set[str] = set()
    derived_col_parent: dict[str, str] = {}

    for col in list(work_df.columns):
        s_raw = work_df[col]
        d_info = _lookup_column_dict(col, source_path, table_name, alias_lineage, dict_map)
        # Never use an unresolved conflicting dictionary unit to convert bare numbers!
        has_dict_unit_conflict = bool(d_info.get("unresolved_unit_conflict") or d_info.get("unit_conflict"))
        declared_default_unit = None if has_dict_unit_conflict else (d_info.get("unit") or _infer_unit_from_colname(col))

        if pd.api.types.is_numeric_dtype(s_raw) and not pd.api.types.is_bool_dtype(s_raw):
            arr_f = pd.to_numeric(s_raw, errors="coerce").to_numpy(dtype=float)
            inf_mask = np.isinf(arr_f)
            if np.any(inf_mask):
                inf_idxs = [int(i) for i in np.where(inf_mask)[0].tolist()]
                s_fixed = pd.to_numeric(s_raw, errors="coerce").astype("float64")
                s_fixed.iloc[inf_idxs] = np.nan
                work_df[col] = s_fixed
                anomalies.append(
                    {
                        "type": "non_finite_numeric_quarantined",
                        "severity": "high",
                        "column": col,
                        "count": len(inf_idxs),
                        "row_indices": inf_idxs,
                        "raw_locators": [raw_locators_all[i] for i in inf_idxs[:25]],
                        "detail": f"Quarantined {len(inf_idxs)} non-finite (+/-inf) values in '{col}' to NA.",
                    }
                )
            continue

        if pd.api.types.is_object_dtype(s_raw) or pd.api.types.is_string_dtype(s_raw):
            sentinel_tokens_found: dict[str, int] = {}
            cleaned_vals: list[Any] = []
            for val in s_raw.tolist():
                if val is None or (isinstance(val, float) and np.isnan(val)) or pd.isna(val):
                    cleaned_vals.append(np.nan)
                    continue
                sval = str(val).strip()
                if sval.lower() in STRING_NA_SENTINELS:
                    key_tok = sval or "<empty_string>"
                    sentinel_tokens_found[key_tok] = sentinel_tokens_found.get(key_tok, 0) + 1
                    cleaned_vals.append(np.nan)
                else:
                    cleaned_vals.append(sval)

            s_clean_str = pd.Series(cleaned_vals, index=work_df.index, dtype=object)
            if sentinel_tokens_found:
                cleaning_rules_applied.append(
                    {
                        "column": col,
                        "rule": "normalize_string_missing_sentinels",
                        "sentinels_converted_to_na": sentinel_tokens_found,
                        "zero_preserved_as_numeric": True,
                    }
                )

            if col in protected_non_numeric_cols:
                work_df[col] = s_clean_str
                continue

            non_na = s_clean_str.dropna()
            if len(non_na) == 0:
                work_df[col] = s_clean_str
                continue

            parsed_rows: list[tuple[int, float | None, str | None, str]] = []
            ok_count = 0
            non_finite_tokens: list[dict[str, Any]] = []

            for idx_pos, item in non_na.items():
                pos_i = int(idx_pos)
                s_item = str(item).strip()
                if STRICT_PLAIN_NUM_RE.match(s_item):
                    fval = float(s_item.replace(",", ""))
                    if math.isfinite(fval):
                        parsed_rows.append((pos_i, fval, None, s_item))
                        ok_count += 1
                    else:
                        non_finite_tokens.append({**raw_locators_all[pos_i], "raw_value": s_item})
                        parsed_rows.append((pos_i, None, None, s_item))
                    continue

                m_emb = EMBEDDED_VAL_UNIT_RE.match(s_item)
                if m_emb:
                    fval = float(m_emb.group(1).replace(",", ""))
                    u_tok = m_emb.group(2).strip()
                    if math.isfinite(fval):
                        parsed_rows.append((pos_i, fval, u_tok, s_item))
                        ok_count += 1
                    else:
                        non_finite_tokens.append({**raw_locators_all[pos_i], "raw_value": s_item})
                        parsed_rows.append((pos_i, None, None, s_item))
                    continue

                if s_item.lower() in {"inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
                    non_finite_tokens.append({**raw_locators_all[pos_i], "raw_value": s_item})
                parsed_rows.append((pos_i, None, None, s_item))

            if non_finite_tokens:
                anomalies.append(
                    {
                        "type": "non_finite_string_tokens_quarantined",
                        "severity": "high",
                        "column": col,
                        "count": len(non_finite_tokens),
                        "examples": non_finite_tokens[:20],
                        "detail": f"Quarantined {len(non_finite_tokens)} non-finite/overflow numeric tokens in '{col}' to NA.",
                    }
                )

            if (ok_count / len(non_na)) >= 0.80:
                num_series = pd.Series(np.nan, index=work_df.index, dtype="float64")
                unparseable_tokens: list[dict[str, Any]] = []
                unit_buckets: dict[str, list[int]] = {}
                bare_indices: list[int] = []

                for pos_i, fval, u_tok, raw_tok in parsed_rows:
                    if fval is None:
                        unparseable_tokens.append({**raw_locators_all[pos_i], "raw_value": raw_tok})
                    else:
                        num_series.iloc[pos_i] = fval
                        if u_tok is not None:
                            unit_buckets.setdefault(u_tok, []).append(pos_i)
                        else:
                            bare_indices.append(pos_i)

                if unit_buckets and bare_indices:
                    if declared_default_unit:
                        unit_buckets.setdefault(declared_default_unit, []).extend(bare_indices)
                    else:
                        quarantined_unit_cols.add(col)
                        reason_note = (
                            f"conflicting dictionary units {d_info.get('unit_conflict')}"
                            if has_dict_unit_conflict
                            else "no unambiguous dictionary default"
                        )
                        anomalies.append(
                            {
                                "type": "mixed_tagged_and_untagged_units_quarantined",
                                "severity": "critical",
                                "column": col,
                                "tagged_units": {k: len(v) for k, v in unit_buckets.items()},
                                "bare_row_count": len(bare_indices),
                                "detail": (
                                    f"Column '{col}' mixes unit-tagged rows {list(unit_buckets.keys())} with "
                                    f"{len(bare_indices)} unitless rows ({reason_note}); quarantined from inference."
                                ),
                            }
                        )
                        needs_confirmation.append(
                            {
                                "column": col,
                                "issue": "ambiguous_bare_values_with_embedded_units",
                                "question": f"Confirm unit of {len(bare_indices)} bare numeric values in '{col}' alongside {list(unit_buckets.keys())}.",
                            }
                        )

                if col not in quarantined_unit_cols:
                    if len(unit_buckets) == 1:
                        only_u = next(iter(unit_buckets.keys()))
                        embedded_units_found[col] = only_u
                        cleaning_rules_applied.append(
                            {
                                "column": col,
                                "rule": "strip_consistent_embedded_unit",
                                "unit": only_u,
                                "rows_converted": len(unit_buckets[only_u]),
                            }
                        )
                    elif len(unit_buckets) > 1:
                        u_lows = {u: SI_UNIT_FAMILIES.get(u.lower()) for u in unit_buckets}
                        families = {info[0] for info in u_lows.values() if info is not None}
                        if all(v is not None for v in u_lows.values()) and len(families) == 1:
                            if declared_default_unit and SI_UNIT_FAMILIES.get(declared_default_unit.lower(), (None,))[0] in families:
                                target_u = declared_default_unit
                            else:
                                target_u = max(unit_buckets.items(), key=lambda kv: len(kv[1]))[0]
                            target_factor = SI_UNIT_FAMILIES[target_u.lower()][1]
                            conversions_logged: dict[str, Any] = {}
                            for u_tok, r_indices in unit_buckets.items():
                                src_factor = SI_UNIT_FAMILIES[u_tok.lower()][1]
                                mult = src_factor / target_factor
                                if abs(mult - 1.0) > 1e-12:
                                    num_series.iloc[r_indices] = num_series.iloc[r_indices] * mult
                                conversions_logged[u_tok] = {
                                    "row_count": len(r_indices),
                                    "multiplier_to_target": mult,
                                    "target_unit": target_u,
                                }
                            embedded_units_found[col] = target_u
                            anomalies.append(
                                {
                                    "type": "mixed_embedded_units_normalized",
                                    "severity": "high",
                                    "column": col,
                                    "target_unit": target_u,
                                    "conversions": conversions_logged,
                                    "detail": f"Column '{col}' mixed compatible SI units {list(unit_buckets.keys())}; normalized to '{target_u}'.",
                                }
                            )
                            cleaning_rules_applied.append(
                                {
                                    "column": col,
                                    "rule": "normalize_mixed_si_units",
                                    "target_unit": target_u,
                                    "conversions": conversions_logged,
                                }
                            )
                        else:
                            quarantined_unit_cols.add(col)
                            work_df[col] = s_clean_str
                            anomalies.append(
                                {
                                    "type": "incompatible_mixed_embedded_units_quarantined",
                                    "severity": "critical",
                                    "column": col,
                                    "units_detected": {k: len(v) for k, v in unit_buckets.items()},
                                    "detail": f"Column '{col}' mixes incompatible units {list(unit_buckets.keys())}; preserved raw text and quarantined from pooled numeric inference.",
                                }
                            )
                            needs_confirmation.append(
                                {
                                    "column": col,
                                    "issue": "incompatible_mixed_units",
                                    "question": f"Confirm conversion/stratification for '{col}' across incompatible units {list(unit_buckets.keys())}.",
                                }
                            )
                            continue

                if col in quarantined_unit_cols:
                    work_df[col] = s_clean_str
                    continue

                if unparseable_tokens:
                    anomalies.append(
                        {
                            "type": "non_numeric_tokens_in_numeric_column",
                            "severity": "medium",
                            "column": col,
                            "count": len(unparseable_tokens),
                            "examples": unparseable_tokens[:25],
                            "detail": f"Coerced {ok_count} numeric strings in '{col}'; {len(unparseable_tokens)} non-numeric tokens (e.g. LOD/text) set to NA.",
                        }
                    )
                cleaning_rules_applied.append(
                    {
                        "column": col,
                        "rule": "coerce_string_to_float64",
                        "coerced_count": ok_count,
                        "unparseable_to_na_count": len(unparseable_tokens),
                    }
                )
                work_df[col] = num_series
            else:
                work_df[col] = s_clean_str

    # Step 2b: Dedicated companion `unit` column resolution
    for ucol in unit_cols:
        u_series = work_df[ucol].dropna().astype(str).str.strip()
        distinct_units = u_series.value_counts().to_dict()
        num_target_cols = [
            c
            for c in work_df.columns
            if pd.api.types.is_numeric_dtype(work_df[c])
            and not pd.api.types.is_bool_dtype(work_df[c])
            and c not in protected_non_numeric_cols
            and c.lower() not in GROUP_NAME_HINTS
            and c not in derived_col_parent
        ]
        if len(distinct_units) == 1 and len(num_target_cols) == 1:
            only_u = next(iter(distinct_units.keys()))
            mcol = num_target_cols[0]
            if work_df[ucol].isna().any():
                anomalies.append(
                    {
                        "type": "missing_unit_tags_in_companion_column",
                        "severity": "medium",
                        "unit_column": ucol,
                        "measurement_column": mcol,
                        "missing_unit_rows": int(work_df[ucol].isna().sum()),
                        "detail": f"Companion unit column '{ucol}' has {int(work_df[ucol].isna().sum())} missing unit tags alongside '{only_u}'.",
                    }
                )
            embedded_units_found.setdefault(mcol, only_u)
        elif len(distinct_units) > 1:
            param_cols = [
                c
                for c in work_df.columns
                if c.lower() in {"analyte", "parameter", "metric", "biomarker", "variable", "test_name"}
            ]
            anomalies.append(
                {
                    "type": "mixed_unit_column_detected",
                    "severity": "critical",
                    "unit_column": ucol,
                    "unit_counts": distinct_units,
                    "detail": f"Unit column '{ucol}' contains multiple units {distinct_units}; raw measurement column must not be pooled without normalization/stratification.",
                }
            )
            if not param_cols and len(num_target_cols) == 1:
                mcol = num_target_cols[0]
                u_info = {u: SI_UNIT_FAMILIES.get(u.lower()) for u in distinct_units}
                fams = {v[0] for v in u_info.values() if v is not None}
                if all(v is not None for v in u_info.values()) and len(fams) == 1:
                    target_u = max(distinct_units.items(), key=lambda kv: kv[1])[0]
                    target_factor = SI_UNIT_FAMILIES[target_u.lower()][1]
                    safe_u = re.sub(r"[^A-Za-z0-9]+", "_", target_u).strip("_")
                    norm_col = f"{mcol}_normalized_{safe_u}"
                    norm_vals = pd.Series(np.nan, index=work_df.index, dtype="float64")
                    raw_m = pd.to_numeric(work_df[mcol], errors="coerce")
                    u_clean = work_df[ucol].where(work_df[ucol].notna(), None)
                    for u_str in distinct_units:
                        mult = SI_UNIT_FAMILIES[u_str.lower()][1] / target_factor
                        mask = u_clean.map(lambda v, target=u_str: str(v).strip() == target if v is not None else False)
                        norm_vals.loc[mask] = raw_m.loc[mask] * mult
                    work_df[norm_col] = norm_vals
                    embedded_units_found[norm_col] = target_u
                    derived_col_parent[norm_col] = mcol
                    superseded_mixed_cols.add(mcol)
                    cleaning_rules_applied.append(
                        {
                            "column": mcol,
                            "new_column": norm_col,
                            "rule": "create_si_normalized_measurement_column",
                            "unit_column": ucol,
                            "target_unit": target_u,
                            "unit_counts": distinct_units,
                            "untagged_rows_set_to_na": int(work_df[ucol].isna().sum()),
                        }
                    )
                else:
                    quarantined_unit_cols.add(mcol)
                    needs_confirmation.append(
                        {
                            "column": mcol,
                            "issue": "incompatible_mixed_companion_units",
                            "question": f"Column '{mcol}' mixes incompatible units {distinct_units} in '{ucol}'; quarantined from pooled inference.",
                        }
                    )
            else:
                for mcol in num_target_cols:
                    quarantined_unit_cols.add(mcol)
                needs_confirmation.append(
                    {
                        "column": ucol,
                        "issue": "ambiguous_multi_analyte_or_multi_column_units",
                        "question": f"Table mixes units {distinct_units} in '{ucol}'. Stratify by analyte or confirm unit mapping before pooling.",
                    }
                )

    # Step 3: Explicit Measurement Signature, Shared Raw-to-Clean Row Locators & 3-Tier Duplicate Audit
    orig_cols_in_work = [c for c in raw_df.columns if c in work_df.columns]
    measurement_sig_cols = [
        c
        for c in work_df.columns
        if c not in inferred_id_cols
        and c not in fk_surrogates
        and c not in unit_cols
        and c not in superseded_mixed_cols
    ]

    full_coerced_dup_mask = work_df[orig_cols_in_work].duplicated(keep="first")
    full_coerced_dup_raw_indices = [int(i) for i in work_df.index[full_coerced_dup_mask].tolist()]

    exact_id_dup_raw_indices: list[int] = []
    if inferred_id_cols:
        valid_key_mask = work_df[inferred_id_cols].notna().all(axis=1)
        keyed_sub = work_df.loc[valid_key_mask]
        id_dup_all_mask = keyed_sub.duplicated(subset=inferred_id_cols, keep=False)
        if id_dup_all_mask.any():
            exact_id_dup_mask = keyed_sub.duplicated(subset=inferred_id_cols + measurement_sig_cols, keep="first")
            exact_id_dup_raw_indices = [int(i) for i in keyed_sub.index[exact_id_dup_mask].tolist()]

    dropped_raw_indices: list[int] = []
    dedup_action = "none"
    if dedup_policy == "full_row":
        dropped_raw_indices = full_coerced_dup_raw_indices
        if dropped_raw_indices:
            dedup_action = "dropped_exact_full_row_duplicates"
    elif dedup_policy == "value_only":
        val_mask_all = (
            work_df.duplicated(subset=measurement_sig_cols, keep="first")
            if measurement_sig_cols
            else pd.Series(False, index=work_df.index)
        )
        dropped_raw_indices = [int(i) for i in work_df.index[val_mask_all].tolist()]
        if dropped_raw_indices:
            dedup_action = "dropped_all_measurement_identical_rows"
    elif dedup_policy == "id_only":
        dropped_raw_indices = exact_id_dup_raw_indices
        if dropped_raw_indices:
            dedup_action = "dropped_same_key_exact_repeats"
    elif dedup_policy == "auto":
        if exact_id_dup_raw_indices:
            dropped_raw_indices = exact_id_dup_raw_indices
            dedup_action = "dropped_verified_same_key_exact_repeats"

    dropped_set = set(dropped_raw_indices)
    retained_raw_indices = [r_i for r_i in range(raw_n) if r_i not in dropped_set]
    if dropped_raw_indices:
        work_df = work_df.drop(index=dropped_raw_indices).reset_index(drop=True)

    # Shared raw-to-clean row locator map (1-to-1 with clean_dataframe index 0..clean_n-1)!
    row_locator_map: list[dict[str, Any]] = [
        {
            "clean_row_index": clean_i,
            **raw_locators_all[orig_i],
        }
        for clean_i, orig_i in enumerate(retained_raw_indices)
    ]
    dropped_row_locators: list[dict[str, Any]] = [raw_locators_all[orig_i] for orig_i in dropped_raw_indices]

    retained_meas_dup_mask = (
        work_df.duplicated(subset=measurement_sig_cols, keep="first")
        if measurement_sig_cols
        else pd.Series(False, index=work_df.index)
    )
    retained_meas_dup_indices = [int(i) for i in work_df.index[retained_meas_dup_mask].tolist()]
    retained_meas_dup_locators = [row_locator_map[i] for i in retained_meas_dup_indices]

    retained_conflicting_indices: list[int] = []
    if inferred_id_cols:
        v_mask = work_df[inferred_id_cols].notna().all(axis=1)
        k_sub = work_df.loc[v_mask]
        c_mask = k_sub.duplicated(subset=inferred_id_cols, keep=False)
        if c_mask.any():
            for _, grp in k_sub.loc[c_mask].groupby(inferred_id_cols, dropna=True):
                if len(grp.drop_duplicates(subset=measurement_sig_cols)) > 1:
                    retained_conflicting_indices.extend(int(i) for i in grp.index.tolist())
    retained_conflicting_locators = [row_locator_map[i] for i in retained_conflicting_indices]

    variant_info = _verify_dataset_attribution_and_variant(
        work_df,
        measurement_sig_cols,
        source_path,
        prov_texts,
        row_locator_map=row_locator_map,
        bound_group_col=explicit_group_col,
        bound_target_col=explicit_target_col,
    )
    if dedup_action == "none" and retained_meas_dup_indices:
        dedup_action = (
            "retained_distinct_or_unkeyed_measurement_ties_for_sensitivity"
            + (f" ({variant_info['verified_variant']})" if variant_info.get("verified_variant") else "")
        )

    if dropped_raw_indices:
        cleaning_rules_applied.append(
            {
                "rule": "deduplicate_records",
                "policy": dedup_policy,
                "action": dedup_action,
                "n_before": raw_n,
                "n_dropped": len(dropped_raw_indices),
                "n_after": int(len(work_df)),
                "dropped_raw_row_indices": dropped_raw_indices,
                "dropped_row_locators": dropped_row_locators,
            }
        )
        anomalies.append(
            {
                "type": "duplicate_records_removed",
                "severity": "medium",
                "n_dropped": len(dropped_raw_indices),
                "dropped_row_indices_sample": dropped_raw_indices[:25],
                "dropped_row_locators_sample": dropped_row_locators[:25],
                "detail": f"Removed {len(dropped_raw_indices)} verified exact duplicate records ({raw_n} -> {len(work_df)}).",
            }
        )

    if retained_conflicting_indices:
        anomalies.append(
            {
                "type": "conflicting_primary_key_duplicates",
                "severity": "critical",
                "id_columns": inferred_id_cols,
                "affected_row_count": len(retained_conflicting_indices),
                "clean_row_indices": retained_conflicting_indices,
                "row_locators": retained_conflicting_locators,
                "detail": (
                    f"Found {len(retained_conflicting_indices)} rows sharing identical ID {inferred_id_cols} "
                    "with conflicting values; retained in main table, flagged for manual resolution, and evaluated in conflict-excluded sensitivity."
                ),
            }
        )
        needs_confirmation.append(
            {
                "column": ",".join(inferred_id_cols),
                "issue": "conflicting_same_id_rows",
                "question": f"Rows {retained_conflicting_locators[:10]} share ID {inferred_id_cols} but have different measurements. Confirm whether longitudinal repeats or entry errors.",
            }
        )

    if retained_meas_dup_indices:
        anomalies.append(
            {
                "type": "measurement_identical_observations_retained_for_sensitivity",
                "severity": "info",
                "count": len(retained_meas_dup_indices),
                "verified_variant": variant_info.get("verified_variant"),
                "row_locators_sample": retained_meas_dup_locators[:25],
                "detail": (
                    f"Retained {len(retained_meas_dup_indices)} excess identical measurement rows "
                    f"({'distinct observation IDs' if inferred_id_cols else 'unkeyed table'}) "
                    "and scheduled full vs measurement-deduplicated sensitivity comparison."
                ),
            }
        )

    duplicate_audit = {
        "id_columns_used": inferred_id_cols,
        "measurement_signature_columns": measurement_sig_cols,
        "verified_dataset_variant": variant_info.get("verified_variant"),
        "concrete_grain_audit": variant_info.get("concrete_grain_audit"),
        "raw_exact_full_row_duplicates_pre_coercion": raw_exact_full_row_dups,
        "coerced_exact_full_row_duplicates": len(full_coerced_dup_raw_indices),
        "exact_id_and_row_duplicates": len(exact_id_dup_raw_indices),
        "conflicting_same_id_rows": len(retained_conflicting_indices),
        "conflicting_same_id_row_indices": retained_conflicting_indices,
        "conflicting_same_id_row_locators": retained_conflicting_locators,
        "retained_distinct_or_unkeyed_identical_measurements": len(retained_meas_dup_indices),
        "retained_identical_measurement_row_indices": retained_meas_dup_indices,
        "retained_identical_measurement_row_locators": retained_meas_dup_locators,
        "value_identical_non_id_rows_raw": len(retained_meas_dup_indices),
        "dedup_policy": dedup_policy,
        "dedup_action_taken": dedup_action,
        "rows_dropped_count": len(dropped_raw_indices),
        "dropped_row_indices": dropped_raw_indices,
        "dropped_row_locators": dropped_row_locators,
        "n_raw": raw_n,
        "n_clean": int(len(work_df)),
    }

    # Step 4: Classify measurement scale with explicit Task/Cultivar precedence over storage metadata
    clean_n = len(work_df)
    verified_fk_label_cols = {
        str(info["label_column"]).lower()
        for info in (dataset_rec.get("code_to_label_mappings") or {}).values()
        if isinstance(info, dict) and info.get("label_column")
    }
    for col in work_df.columns:
        s = work_df[col]
        clow = col.strip().lower()
        n_missing = int(s.isna().sum())
        n_valid = int(clean_n - n_missing)
        miss_pct = round((n_missing / clean_n * 100.0), 4) if clean_n > 0 else 0.0
        n_unique = int(s.dropna().nunique())

        dict_entry = _lookup_column_dict(col, source_path, table_name, alias_lineage, dict_map)
        has_u_conflict = bool(dict_entry.get("unresolved_unit_conflict") or dict_entry.get("unit_conflict"))
        if has_u_conflict:
            needs_confirmation.append(
                {
                    "column": col,
                    "issue": "conflicting_dictionary_units",
                    "question": f"Data dictionary lists conflicting units {dict_entry.get('unit_conflict')} for '{col}'; metadata unit withheld.",
                }
            )
            anomalies.append(
                {
                    "type": "conflicting_dictionary_units_withheld",
                    "severity": "high",
                    "column": col,
                    "conflicting_units": dict_entry.get("unit_conflict"),
                    "detail": f"Conflicting dictionary units {dict_entry.get('unit_conflict')} for '{col}'; treated as unresolved.",
                }
            )

        dict_unit_safe = None if has_u_conflict else dict_entry.get("unit")
        unit = embedded_units_found.get(col) or dict_unit_safe or (None if has_u_conflict else _infer_unit_from_colname(col))
        unit_source = (
            "embedded_or_unit_col"
            if col in embedded_units_found
            else (
                "conflicting_metadata_withheld"
                if has_u_conflict
                else ("data_dictionary" if dict_unit_safe else ("column_header" if unit else "unspecified"))
            )
        )

        raw_dtype_str = str(raw_df[col].dtype) if col in raw_df.columns else f"derived_from:{derived_col_parent.get(col, 'unit_norm')}"
        decl_scale = str(dict_entry.get("declared_scale") or "").strip().lower()

        is_num = pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)
        is_bool = pd.api.types.is_bool_dtype(s)

        is_strong_group_name = (col == explicit_group_col) or (
            clow in STRONG_CULTIVAR_SPECIES_NAMES and 2 <= n_unique <= 15 and col != explicit_target_col and col not in explicit_features
        )

        if col in superseded_mixed_cols:
            scale = "raw_mixed_unit_superseded"
        elif col in quarantined_unit_cols:
            scale = "quarantined_incompatible_units"
        elif n_valid == 0:
            scale = "all_missing"
        elif col in inferred_id_cols:
            scale = "identifier"
        elif is_strong_group_name and n_unique >= 2:
            scale = "binary_categorical" if n_unique == 2 else "multi_categorical"
        elif col in fk_surrogates:
            scale = "foreign_key_code"
        elif col in unit_cols:
            scale = "unit_metadata"
        elif (
            clow in alias_lineage
            and clow not in verified_fk_label_cols
            and n_unique <= 25
            and col != explicit_group_col
            and col != explicit_target_col
            and col not in explicit_features
        ):
            scale = "joined_lookup_metadata"
        elif n_unique == 1:
            scale = "constant"
            anomalies.append(
                {
                    "type": "zero_variance_constant_column",
                    "severity": "medium",
                    "column": col,
                    "constant_value": str(s.dropna().iloc[0]),
                    "detail": f"Column '{col}' has zero variance (single constant value across {n_valid} valid rows).",
                }
            )
        elif col == explicit_target_col and is_num:
            scale = "continuous_numeric"
        elif col in explicit_features and is_num:
            scale = "continuous_numeric"
        elif decl_scale in {"categorical", "nominal", "group", "factor"}:
            scale = "binary_categorical" if n_unique == 2 else "multi_categorical"
        elif clow in GROUP_NAME_HINTS and 2 <= n_unique <= 20:
            scale = "binary_categorical" if n_unique == 2 else "multi_categorical"
        elif decl_scale in {"continuous", "ratio", "interval"} and is_num:
            scale = "continuous_numeric"
        elif not is_num and not is_bool and _series_looks_datetime(s.dropna()):
            scale = "datetime"
        elif is_bool or (not is_num and n_unique == 2):
            scale = "binary_categorical"
        elif is_num and n_unique == 2:
            vals_set = set(s.dropna().unique().tolist())
            if vals_set <= {0, 1, 0.0, 1.0, 1, 2, 1.0, 2.0} and not unit:
                scale = "binary_categorical"
            else:
                scale = "continuous_numeric"
        elif not is_num:
            if 3 <= n_unique <= min(25, max(10, clean_n // 2)):
                scale = "multi_categorical"
            else:
                scale = "text_or_high_cardinality"
        else:
            s_nonnull = pd.to_numeric(s.dropna(), errors="coerce")
            all_int_like = bool(np.all(np.isclose(s_nonnull % 1, 0)))
            min_group_count = int(s_nonnull.value_counts().min()) if n_unique <= 15 else 0
            if (
                all_int_like
                and 3 <= n_unique <= 6
                and min_group_count >= 5
                and set(s_nonnull.astype(int).unique().tolist()) in ({0, 1, 2}, {1, 2, 3}, {1, 2, 3, 4}, {0, 1, 2, 3})
                and (not unit or clow in GROUP_NAME_HINTS)
            ):
                scale = "multi_categorical"
                needs_confirmation.append(
                    {
                        "column": col,
                        "issue": "integer_coded_group_inferred",
                        "question": f"Integer-coded column '{col}' (levels {sorted(s_nonnull.astype(int).unique().tolist())}) was classified as a categorical grouping factor; confirm if ordinal/numeric instead.",
                    }
                )
            elif all_int_like and n_unique <= 15:
                scale = "ordinal_or_discrete_numeric"
            else:
                scale = "continuous_numeric"

        if scale in {"binary_categorical", "multi_categorical"}:
            unit = None
            unit_source = "categorical_factor"

        if miss_pct > 0 and scale not in {"raw_mixed_unit_superseded"}:
            sev = "high" if miss_pct >= 20.0 else ("medium" if miss_pct >= 5.0 else "low")
            anomalies.append(
                {
                    "type": "missing_values_present",
                    "severity": sev,
                    "column": col,
                    "n_missing": n_missing,
                    "missing_pct": miss_pct,
                    "n_valid": n_valid,
                    "detail": f"Column '{col}' has {n_missing}/{clean_n} ({miss_pct:.2f}%) missing values (excluded per-analysis, never imputed as 0).",
                }
            )
            if miss_pct >= 20.0:
                needs_confirmation.append(
                    {
                        "column": col,
                        "issue": "high_missing_rate",
                        "question": f"Column '{col}' is missing {miss_pct:.1f}% of observations. Confirm whether missingness is MCAR/MAR or limit-of-detection censoring.",
                    }
                )

        if scale in {"continuous_numeric", "ordinal_or_discrete_numeric"}:
            s_num = pd.to_numeric(s.dropna(), errors="coerce")
            susp_hits = s_num[s_num.isin(SUSPICIOUS_NUMERIC_SENTINELS)]
            if len(susp_hits) > 0:
                anomalies.append(
                    {
                        "type": "suspicious_numeric_sentinel_values",
                        "severity": "high",
                        "column": col,
                        "values": {str(k): int(v) for k, v in susp_hits.value_counts().to_dict().items()},
                        "detail": f"Column '{col}' contains values matching common missingness codes ({list(susp_hits.unique())}); verify against data dictionary.",
                    }
                )
                needs_confirmation.append(
                    {
                        "column": col,
                        "issue": "possible_numeric_missing_code",
                        "question": f"Verify whether {list(susp_hits.unique())} in '{col}' represent missing-value sentinel codes or true measurements.",
                    }
                )
            if not unit:
                needs_confirmation.append(
                    {
                        "column": col,
                        "issue": "unspecified_physical_unit",
                        "question": f"Physical measurement unit for '{col}' is not explicitly declared in schema/headers; confirm unit before external reporting.",
                    }
                )

        col_prof: dict[str, Any] = {
            "column": col,
            "canonical_stem": canonicalize_column_stem(col),
            "parent_column": derived_col_parent.get(col),
            "raw_dtype": raw_dtype_str,
            "clean_dtype": str(s.dtype),
            "scale": scale,
            "unit": unit,
            "unit_source": unit_source,
            "description": dict_entry.get("description"),
            "n_total": clean_n,
            "n_valid": n_valid,
            "n_missing": n_missing,
            "missing_pct": miss_pct,
            "n_unique": n_unique,
            "n_zeros": int((pd.to_numeric(s, errors="coerce") == 0).sum()) if is_num else 0,
        }
        if scale in {"binary_categorical", "multi_categorical"}:
            vc = s.dropna().astype(str).value_counts()
            col_prof["category_counts"] = {str(k): int(v) for k, v in vc.items()}
            if len(vc) >= 2:
                col_prof["max_to_min_group_ratio"] = round(float(vc.iloc[0] / max(1, vc.iloc[-1])), 3)
        column_profiles.append(col_prof)

    active_cols = [c for c in work_df.columns if c not in superseded_mixed_cols]
    complete_case_n = int(work_df[active_cols].dropna().shape[0]) if active_cols else 0

    return {
        "dataset_id": dataset_rec["dataset_id"],
        "source_type": dataset_rec["source_type"],
        "source_path": source_path,
        "source_stem": source_stem,
        "table_name": table_name,
        "base_table_columns": dataset_rec.get("base_table_columns"),
        "code_to_label_mappings": dataset_rec.get("code_to_label_mappings", {}),
        "alias_lineage": alias_lineage,
        "sql_query": dataset_rec.get("sql_query"),
        "raw_shape": {"rows": raw_n, "columns": raw_ncols},
        "clean_shape": {"rows": int(work_df.shape[0]), "columns": int(work_df.shape[1])},
        "complete_case_rows": complete_case_n,
        "variant_verification": variant_info,
        "duplicate_audit": duplicate_audit,
        "row_locator_map": row_locator_map,
        "column_profiles": column_profiles,
        "cleaning_rules_applied": cleaning_rules_applied,
        "anomalies": anomalies,
        "needs_human_confirmation": needs_confirmation,
        "raw_dataframe": raw_df,
        "clean_dataframe": work_df,
    }


def _analytical_column_map(prof: dict[str, Any]) -> list[dict[str, Any]]:
    """Return analytical columns (numeric + categorical group) excluding pure joined metadata extras."""
    alias_lin = prof.get("alias_lineage") or {}
    code_maps = prof.get("code_to_label_mappings") or {}
    primary_label_cols = {info["label_column"].lower() for info in code_maps.values() if isinstance(info, dict) and info.get("label_column")}

    cols: list[dict[str, Any]] = []
    for cp in prof["column_profiles"]:
        sc = cp["scale"]
        cname = cp["column"]
        if sc not in {"continuous_numeric", "ordinal_or_discrete_numeric", "binary_categorical", "multi_categorical"}:
            continue
        # Ignore extra joined parent metadata attributes that aren't verified group label columns
        if cname.lower() in alias_lin and cname.lower() not in primary_label_cols:
            continue
        cols.append(cp)
    return cols


def _normalize_group_token(v: Any, code_mapping: dict[str, str] | None = None) -> Any:
    if v is None or (isinstance(v, float) and np.isnan(v)) or pd.isna(v):
        return ("__MISSING__",)
    s = str(v).strip()
    try:
        fv = float(s)
        if math.isfinite(fv) and fv.is_integer():
            s = str(int(fv))
    except ValueError:
        pass
    if code_mapping and s in code_mapping:
        return ("__CAT__", code_mapping[s])
    return ("__CAT__", s)


def _quantize_numeric_token(v: Any, scale_mult: float = 1.0) -> Any:
    if v is None or (isinstance(v, float) and np.isnan(v)) or pd.isna(v):
        return ("__MISSING__",)
    fv = float(v) * scale_mult
    if not math.isfinite(fv):
        return ("__MISSING__",)
    q = round(fv, 5)
    if q == 0.0:
        q = 0.0
    return ("__NUM__", q)


def compare_candidate_relations(auth_prof: dict[str, Any], cand_prof: dict[str, Any]) -> dict[str, Any]:
    """Verify mirror equivalence via explicit 1-to-1 column mapping + duplicate-preserving row comparison."""
    df_a = auth_prof["clean_dataframe"]
    df_b = cand_prof["clean_dataframe"]
    n_a, n_b = len(df_a), len(df_b)
    if n_a != n_b or n_a == 0:
        return {"schema_compatible": False, "is_mirror": False, "reason": "row_count_mismatch", "n_auth": n_a, "n_cand": n_b}

    cols_a = _analytical_column_map(auth_prof)
    cols_b = _analytical_column_map(cand_prof)
    if len(cols_a) != len(cols_b) or not cols_a:
        return {
            "schema_compatible": False,
            "is_mirror": False,
            "reason": "analytical_column_count_mismatch",
            "cols_auth": [c["column"] for c in cols_a],
            "cols_cand": [c["column"] for c in cols_b],
        }

    # Build 1-to-1 canonical column mapping (exact lowercase -> canonical stem -> FK code/label bridge)
    code_maps_a = auth_prof.get("code_to_label_mappings") or {}
    code_maps_b = cand_prof.get("code_to_label_mappings") or {}
    label_to_code_a = {
        info["label_column"].lower(): (fk_col, info["mapping"])
        for fk_col, info in code_maps_a.items()
        if isinstance(info, dict) and info.get("label_column") and isinstance(info.get("mapping"), dict)
    }
    label_to_code_b = {
        info["label_column"].lower(): (fk_col, info["mapping"])
        for fk_col, info in code_maps_b.items()
        if isinstance(info, dict) and info.get("label_column") and isinstance(info.get("mapping"), dict)
    }

    unmatched_b = {cp["column"]: cp for cp in cols_b}
    col_pairs: list[tuple[dict[str, Any], dict[str, Any], float, dict[str, str] | None, dict[str, str] | None]] = []

    for cpa in cols_a:
        ca = cpa["column"]
        ca_low = ca.lower()
        ca_stem = cpa.get("canonical_stem") or canonicalize_column_stem(ca)
        matched_cpb: dict[str, Any] | None = None
        map_a_dict: dict[str, str] | None = None
        map_b_dict: dict[str, str] | None = None

        # 1. Exact lowercase name
        for cb_name, cpb in unmatched_b.items():
            if cb_name.lower() == ca_low:
                matched_cpb = cpb
                break
        # 2. Canonical stem match
        if matched_cpb is None:
            stem_hits = [
                cpb for cpb in unmatched_b.values() if (cpb.get("canonical_stem") or canonicalize_column_stem(cpb["column"])) == ca_stem
            ]
            if len(stem_hits) == 1:
                matched_cpb = stem_hits[0]
        # 3. Verified SQLite FK code <-> label bijection bridge
        if matched_cpb is None and ca_low in label_to_code_a:
            fk_orig, fk_map = label_to_code_a[ca_low]
            fk_stem = canonicalize_column_stem(fk_orig)
            for cb_name, cpb in unmatched_b.items():
                if cb_name.lower() == fk_orig.lower() or canonicalize_column_stem(cb_name) == fk_stem:
                    matched_cpb = cpb
                    map_b_dict = fk_map
                    break
        if matched_cpb is None:
            for cb_name, cpb in unmatched_b.items():
                if cb_name.lower() in label_to_code_b:
                    fk_orig, fk_map = label_to_code_b[cb_name.lower()]
                    if ca_low == fk_orig.lower() or ca_stem == canonicalize_column_stem(fk_orig):
                        matched_cpb = cpb
                        map_a_dict = fk_map
                        break

        if matched_cpb is None:
            return {
                "schema_compatible": False,
                "is_mirror": False,
                "reason": f"unmapped_column:{ca}",
            }

        # Check scale & unit compatibility
        is_num_a = cpa["scale"] in {"continuous_numeric", "ordinal_or_discrete_numeric"}
        is_num_b = matched_cpb["scale"] in {"continuous_numeric", "ordinal_or_discrete_numeric"}
        if is_num_a != is_num_b:
            return {
                "schema_compatible": False,
                "is_mirror": False,
                "reason": f"scale_class_mismatch:{ca}_vs_{matched_cpb['column']}",
            }

        mult_b_to_a = 1.0
        ua, ub = cpa.get("unit"), matched_cpb.get("unit")
        if is_num_a and ua and ub and ua.strip().lower() != ub.strip().lower():
            fa = SI_UNIT_FAMILIES.get(ua.strip().lower())
            fb = SI_UNIT_FAMILIES.get(ub.strip().lower())
            if fa is None or fb is None or fa[0] != fb[0]:
                return {
                    "schema_compatible": True,
                    "is_mirror": False,
                    "reason": f"incompatible_units:{ca}({ua})_vs_{matched_cpb['column']}({ub})",
                    "mismatch_row_count": n_a,
                }
            mult_b_to_a = fb[1] / fa[1]

        unmatched_b.pop(matched_cpb["column"])
        col_pairs.append((cpa, matched_cpb, mult_b_to_a, map_a_dict, map_b_dict))

    # Check if both tables share an explicit natural string/composite observation key (non-surrogate 1..N)
    ids_a = auth_prof["duplicate_audit"].get("id_columns_used") or []
    ids_b = cand_prof["duplicate_audit"].get("id_columns_used") or []
    shared_natural_key: tuple[str, str] | None = None
    if len(ids_a) == 1 and len(ids_b) == 1 and canonicalize_column_stem(ids_a[0]) == canonicalize_column_stem(ids_b[0]):
        sa_num = pd.to_numeric(df_a[ids_a[0]], errors="coerce")
        sb_num = pd.to_numeric(df_b[ids_b[0]], errors="coerce")
        is_surrogate_1_to_n = (
            sa_num.notna().all()
            and sb_num.notna().all()
            and set(sa_num.astype(int).tolist()) == set(range(1, n_a + 1))
            and set(sb_num.astype(int).tolist()) == set(range(1, n_b + 1))
        )
        if not is_surrogate_1_to_n:
            shared_natural_key = (ids_a[0], ids_b[0])

    def _build_tuples(df_target: pd.DataFrame, side: str) -> list[tuple[Any, ...]]:
        col_tokens: list[list[Any]] = []
        if shared_natural_key is not None:
            kcol = shared_natural_key[0] if side == "a" else shared_natural_key[1]
            col_tokens.append([("__ID__", "" if pd.isna(v) else str(v).strip()) for v in df_target[kcol].tolist()])
        for cpa, cpb, mult_ba, map_a, map_b in col_pairs:
            cname = cpa["column"] if side == "a" else cpb["column"]
            is_num = cpa["scale"] in {"continuous_numeric", "ordinal_or_discrete_numeric"}
            vals = df_target[cname].tolist()
            if is_num:
                s_nums = pd.to_numeric(df_target[cname], errors="coerce").tolist()
                mult = 1.0 if side == "a" else mult_ba
                col_tokens.append([_quantize_numeric_token(v, mult) for v in s_nums])
            else:
                cmap = map_a if side == "a" else map_b
                col_tokens.append([_normalize_group_token(v, cmap) for v in vals])
        return list(zip(*col_tokens))

    tuples_a = _build_tuples(df_a, "a")
    tuples_b = _build_tuples(df_b, "b")

    positional_mismatches = [i for i in range(n_a) if tuples_a[i] != tuples_b[i]]
    if not positional_mismatches:
        return {
            "schema_compatible": True,
            "is_mirror": True,
            "comparison_mode": "exact_in_order_row_and_label_match",
            "reordered_rows": False,
            "mismatch_row_count": 0,
            "mismatch_locators": [],
            "column_mapping": {cpa["column"]: cpb["column"] for cpa, cpb, _, _, _ in col_pairs},
        }

    # Check duplicate-preserving multiset match (reordered rows of identical observations + labels + missingness)
    counter_a = Counter(tuples_a)
    counter_b = Counter(tuples_b)
    if counter_a == counter_b:
        return {
            "schema_compatible": True,
            "is_mirror": True,
            "comparison_mode": "exact_multiset_duplicate_and_label_preserving_match",
            "reordered_rows": True,
            "mismatch_row_count": 0,
            "mismatch_locators": [],
            "column_mapping": {cpa["column"]: cpb["column"] for cpa, cpb, _, _, _ in col_pairs},
        }

    diff_a_minus_b = counter_a - counter_b
    mismatch_total = int(sum(diff_a_minus_b.values()))
    loc_a = auth_prof.get("row_locator_map") or []
    loc_b = cand_prof.get("row_locator_map") or []
    mismatch_examples: list[dict[str, Any]] = []
    for pos_i in positional_mismatches[:15]:
        mismatch_examples.append(
            {
                "clean_row_index": pos_i,
                "auth_locator": loc_a[pos_i] if pos_i < len(loc_a) else {"clean_row_index": pos_i},
                "cand_locator": loc_b[pos_i] if pos_i < len(loc_b) else {"clean_row_index": pos_i},
            }
        )

    return {
        "schema_compatible": True,
        "is_mirror": False,
        "reason": "row_values_or_labels_differ",
        "mismatch_row_count": mismatch_total,
        "positional_mismatch_rows": len(positional_mismatches),
        "mismatch_locators": mismatch_examples,
        "column_mapping": {cpa["column"]: cpb["column"] for cpa, cpb, _, _, _ in col_pairs},
    }


def _exact_task_mention(text_low: str, token: str) -> bool:
    t = token.strip().lower()
    if len(t) < 3 or not text_low:
        return False
    return bool(re.search(rf"(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])", text_low))


def reconcile_and_select_authoritative_datasets(
    cleaned_profiles: list[dict[str, Any]],
    task_md: str = "",
    preferred_data: str | None = None,
    preferred_table: str | None = None,
    comparison_only_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select authoritative primary dataset(s) and verify mirrors via exact row/label/unit comparison."""
    comp_only = comparison_only_ids or set()
    if not cleaned_profiles:
        return [], []

    task_low = (task_md or "").lower()
    pref_real: str | None = None
    if preferred_data:
        p_pref = Path(preferred_data)
        pref_real = str(p_pref.resolve()) if p_pref.exists() else preferred_data

    def _authority_score(p: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
        is_eligible = int(p["dataset_id"] not in comp_only)
        p_real = str(Path(p["source_path"]).resolve()) if Path(p["source_path"]).exists() else p["source_path"]
        tname = p["table_name"].lower()
        fname = Path(p["source_path"]).name.lower()

        explicit_path_hit = 0
        if pref_real:
            if p_real == pref_real:
                explicit_path_hit = 8
            elif Path(pref_real).name.lower() == fname and not Path(preferred_data or "").is_absolute():
                explicit_path_hit = 4

        explicit_tbl_hit = 4 if (preferred_table and (tname == preferred_table.lower() or f"{tname}_joined" == preferred_table.lower())) else 0
        task_hit = int(_exact_task_mention(task_low, fname) or _exact_task_mention(task_low, tname))
        is_sql = 2 if p["source_type"] == "sqlite_task_sql" else (1 if p["source_type"].startswith("sqlite") else 0)
        unit_cov = sum(1 for cp in p["column_profiles"] if cp.get("unit"))
        return (is_eligible, explicit_path_hit + explicit_tbl_hit, task_hit, is_sql, unit_cov, p["clean_shape"]["rows"] * max(1, p["clean_shape"]["columns"]))

    ranked = sorted(cleaned_profiles, key=_authority_score, reverse=True)
    consumed_ids: set[str] = set()
    selected: list[dict[str, Any]] = []
    reconciliations: list[dict[str, Any]] = []

    for idx_i, auth in enumerate(ranked):
        if auth["dataset_id"] in consumed_ids:
            continue
        if auth["dataset_id"] in comp_only:
            continue

        consumed_ids.add(auth["dataset_id"])
        verified_mirrors: list[dict[str, Any]] = []
        discrepant_candidates: list[dict[str, Any]] = []

        for cand in ranked[idx_i + 1 :]:
            if cand["dataset_id"] in consumed_ids:
                continue
            # Do not collapse two distinct tables inside the exact same SQLite database unless one is a custom SQL extract!
            same_db = (
                auth["source_type"].startswith("sqlite")
                and cand["source_type"].startswith("sqlite")
                and canonical_source_key(auth["source_path"]) == canonical_source_key(cand["source_path"])
                and auth["source_type"] != "sqlite_task_sql"
                and cand["source_type"] != "sqlite_task_sql"
            )
            if same_db:
                continue

            cmp_res = compare_candidate_relations(auth, cand)
            if cmp_res.get("is_mirror"):
                consumed_ids.add(cand["dataset_id"])
                col_map = cmp_res["column_mapping"]
                cand_cp_by_name = {cp["column"]: cp for cp in cand["column_profiles"]}
                # Borrow missing units ONLY across verified 0-mismatch mapped column pairs!
                for acp in auth["column_profiles"]:
                    mapped_b_name = col_map.get(acp["column"])
                    if mapped_b_name and not acp.get("unit") and acp.get("unit_source") != "conflicting_metadata_withheld":
                        bcp = cand_cp_by_name.get(mapped_b_name)
                        if bcp and bcp.get("unit"):
                            acp["unit"] = bcp["unit"]
                            acp["unit_source"] = f"verified_mirror:{Path(cand['source_path']).name}"
                            auth["needs_human_confirmation"] = [
                                nc
                                for nc in auth["needs_human_confirmation"]
                                if not (nc.get("column") == acp["column"] and nc.get("issue") == "unspecified_physical_unit")
                            ]
                verified_mirrors.append(
                    {
                        "dataset_id": cand["dataset_id"],
                        "source_path": cand["source_path"],
                        "table_name": cand["table_name"],
                        "comparison_mode": cmp_res["comparison_mode"],
                        "reordered_rows": cmp_res["reordered_rows"],
                        "column_mapping": col_map,
                    }
                )
            elif cmp_res.get("schema_compatible"):
                discrepant_candidates.append(
                    {
                        "dataset_id": cand["dataset_id"],
                        "source_path": cand["source_path"],
                        "table_name": cand["table_name"],
                        "reason": cmp_res.get("reason"),
                        "mismatch_row_count": cmp_res.get("mismatch_row_count"),
                        "mismatch_locators": cmp_res.get("mismatch_locators", []),
                    }
                )
                auth["anomalies"].append(
                    {
                        "type": "mirror_candidate_discrepancy_detected",
                        "severity": "high",
                        "candidate_source": cand["source_path"],
                        "candidate_table": cand["table_name"],
                        "mismatch_row_count": cmp_res.get("mismatch_row_count"),
                        "mismatch_locators_sample": cmp_res.get("mismatch_locators", [])[:10],
                        "detail": (
                            f"Schema-compatible candidate '{Path(cand['source_path']).name}::{cand['table_name']}' "
                            f"differed on {cmp_res.get('mismatch_row_count')} rows/labels ({cmp_res.get('reason')}); NOT collapsed as mirror."
                        ),
                    }
                )

        if verified_mirrors or discrepant_candidates:
            num_count = sum(
                1 for cp in auth["column_profiles"] if cp["scale"] in {"continuous_numeric", "ordinal_or_discrete_numeric"}
            )
            reconciliations.append(
                {
                    "authoritative_dataset_id": auth["dataset_id"],
                    "authoritative_source": auth["source_path"],
                    "authoritative_table": auth["table_name"],
                    "is_primary_task_relation": len(selected) == 0,
                    "reconciled_mirrors": verified_mirrors,
                    "discrepant_non_mirrors": discrepant_candidates,
                    "verified_rows": auth["clean_shape"]["rows"],
                    "verified_numeric_feature_count": num_count,
                    "exact_row_and_label_match": bool(verified_mirrors and not discrepant_candidates),
                }
            )
        selected.append(auth)

    for idx_s, p in enumerate(selected):
        p["is_authoritative_primary"] = idx_s == 0

    return selected, reconciliations
