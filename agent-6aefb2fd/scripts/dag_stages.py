#!/usr/bin/env python3
"""Stateful 5-Stage Checkpointed Scientific Data Analysis DAG Engine (v5.0).

v5.0 architecture addressing Codex v3 P0 & P1 audit:
1. Strictly Immutable Stage 1 (`run_stage1_ingest_align`):
   - Stage 2 NEVER modifies `stage1_field_alignment.json`; cleaned dtype overrides live in
     `stage2_cleaning_ledger.json` and are consumed by `stats_engine.read_cleaned_analytical_table`.
   - Exact SQLite replay parity: executes the exact `effective_analytical_sql` emitted as provenance
     (with validated FK / stem-matched lookup joins, actual table-alias ownership, SQL-side duplicate
     lookup subquery when needed, and deterministic `ORDER BY`) and verifies replay parity.
   - Explicit source authority (`preferred_authority: tabular|sqlite`), missing-source errors, and
     non-fallthrough on failed required SQL queries.
   - Streamed physical-line CSV/TSV/DATA parser preserving multiline quoted fields, blank physical
     records, ragged row diagnostics, locale-safe decimals (`"1,5"` never becomes `15`), and
     prevalence-independent per-token inline unit conversion.
   - Dictionary-bound companion snapshot reconciliation verifying schema coverage, column order,
     exact vs. tolerant numeric values, categorical class labels, multiset parity, and uncapped
     `reconciliation_discrepancies.json` sidecar locators.
2. Multi-Grain Stage 2 (`run_stage2_clean_audit`):
   - Separates observation `id_columns`, `cluster_columns`, `replicate_signature_columns`, and
     `predictor_signature_columns`; exports uncapped `duplicate_clusters_full.json`; logs `flag_only`
     domain violations and `MAD > 3.5`-only tails in `flagged_or_dropped_rows.csv`.
3. Delegated Stage 3 (`stats_engine.py`) & Stage 4 (`plot_engine.py`) with per-facet cohort descriptors.
4. Unified Stage 5 (`run_stage5_report_verify`) & Full-Lineage `execute_dag`:
   - Exports all provenance files under `/app/output/` (`aligned_raw_snapshot.csv`,
     `sql_execution_log.json`, `effective_analysis_plan.json`, `reconciliation_discrepancies.json`,
     `duplicate_clusters_full.json`, `claim_manifest.json`), seals `result.json` via
     `build_and_seal_contract_result`, and enforces `can_resume` across every predecessor on
     `run-stage` with earliest-dirty-stage recovery commands.
"""
from __future__ import annotations

import collections
import csv
import hashlib
import importlib.metadata
import io
import json
import math
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import numpy as np
import pandas as pd

from consistency_verifier import sha256_file, verify_pipeline_consistency
from contract_guard import (
    atomic_write_json,
    build_and_seal_contract_result,
    escape_json_pointer_token,
    init_checkpoint,
    inspect_case_contract,
    load_resources_manifest,
    sanitize_json_value,
    utc_now_iso,
)
from stats_engine import (
    clean_group_label_str,
    format_num,
    format_pval,
    read_cleaned_analytical_table,
    read_typed_stage_csv,
    run_stage3_stats_infer,
    safe_metric_token,
)


def run_stage4_visualize(work_dir: Path, output_dir: Path, plan: dict[str, Any]) -> dict[str, Any]:
    from plot_engine import run_stage4_visualize as _impl

    return _impl(work_dir, output_dir, plan)

DEFAULT_MISSING_SENTINELS = {
    "",
    "na",
    "n/a",
    "null",
    "none",
    "nan",
    "?",
    "--",
    "-",
    "missing",
    "undefined",
}

FORBIDDEN_SQL_TOKENS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)

INLINE_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z%µμ°][A-Za-z%/^0-9µμ°]*)\s*$"
)

US_THOUSANDS_WITH_DECIMAL_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+\.\d+(?:[eE][+-]?\d+)?$")
EU_THOUSANDS_WITH_COMMA_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d+(?:[eE][+-]?\d+)?$")
SIMPLE_COMMA_DECIMAL_RE = re.compile(r"^[+-]?\d+,\d+(?:[eE][+-]?\d+)?$")

COMMON_UNIT_FACTORS: dict[tuple[str, str], float] = {
    ("g/l", "mg/l"): 1000.0,
    ("mg/l", "g/l"): 0.001,
    ("ug/l", "mg/l"): 0.001,
    ("µg/l", "mg/l"): 0.001,
    ("μg/l", "mg/l"): 0.001,
    ("mm", "cm"): 0.1,
    ("cm", "mm"): 10.0,
    ("m", "cm"): 100.0,
    ("cm", "m"): 0.01,
    ("kpa", "mpa"): 0.001,
    ("mpa", "kpa"): 1000.0,
    ("gpa", "mpa"): 1000.0,
    ("mpa", "gpa"): 0.001,
    ("g", "kg"): 0.001,
    ("kg", "g"): 1000.0,
    ("%", "fraction"): 0.01,
    ("fraction", "%"): 100.0,
}


class StaleUpstreamCheckpointError(RuntimeError):
    """Raised when `run-stage` encounters an invalidated or stale upstream stage checkpoint."""

    def __init__(self, target_stage: int, earliest_dirty_stage: int, dirty_stage_name: str, reason: str, resume_command: str) -> None:
        super().__init__(
            f"Cannot run-stage {target_stage}: earliest dirty upstream stage is {earliest_dirty_stage} ({dirty_stage_name}) "
            f"due to {reason}. Run: {resume_command}"
        )
        self.target_stage = target_stage
        self.earliest_dirty_stage = earliest_dirty_stage
        self.dirty_stage_name = dirty_stage_name
        self.reason = reason
        self.resume_command = resume_command


def sha256_json(obj: Any) -> str:
    raw = json.dumps(sanitize_json_value(obj), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def try_parse_locale_float(val: str, decimal_locale: str = "dot") -> tuple[float | None, str | None]:
    """Parse numeric token safely without turning decimal-comma `'1,5'` into `15.0`."""
    s = val.strip()
    if not s:
        return None, "empty"
    loc = decimal_locale.lower()
    if loc == "comma":
        if EU_THOUSANDS_WITH_COMMA_RE.match(s):
            norm = s.replace(".", "").replace(",", ".")
            f = float(norm)
            return (f, "eu_thousands_dot_decimal_comma") if math.isfinite(f) else (None, "non_finite")
        if SIMPLE_COMMA_DECIMAL_RE.match(s):
            f = float(s.replace(",", "."))
            return (f, "decimal_comma") if math.isfinite(f) else (None, "non_finite")
        if "," not in s:
            try:
                f = float(s)
                return (f, None) if math.isfinite(f) else (None, "non_finite")
            except ValueError:
                return None, "unparseable"
        return None, "invalid_comma_number"

    # Default "dot" locale: NEVER blindly strip commas!
    if "," not in s:
        try:
            f = float(s)
            return (f, None) if math.isfinite(f) else (None, "non_finite")
        except ValueError:
            return None, "unparseable"
    if US_THOUSANDS_WITH_DECIMAL_RE.match(s):
        f = float(s.replace(",", ""))
        return (f, "us_thousands_comma") if math.isfinite(f) else (None, "non_finite")
    if SIMPLE_COMMA_DECIMAL_RE.match(s):
        return None, "ambiguous_decimal_comma_in_dot_locale"
    return None, "ambiguous_comma_grouped_token"


class CheckpointStore:
    STAGE_FILES = {
        1: "stage_1_ingest_align.json",
        2: "stage_2_clean_audit.json",
        3: "stage_3_stats_infer.json",
        4: "stage_4_visualize.json",
        5: "stage_5_report_verify.json",
    }

    def __init__(self, work_dir: Path) -> None:
        self.ckpt_dir = work_dir / "checkpoints"
        self.ckpt_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, stage_id: int) -> Path:
        return self.ckpt_dir / self.STAGE_FILES[stage_id]

    def invalidate_from(self, start_stage_id: int) -> None:
        for sid in range(start_stage_id, 6):
            p = self.path_for(sid)
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass

    def validate_existing(self, stage_id: int) -> tuple[bool, dict[str, Any], str]:
        p = self.path_for(stage_id)
        if not p.is_file():
            return False, {}, "checkpoint_missing"
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return False, {}, "checkpoint_corrupt_json"
        if not isinstance(doc, dict) or doc.get("status") not in ("completed", "completed_with_warnings"):
            return False, {}, f"checkpoint_status_{doc.get('status') if isinstance(doc, dict) else 'invalid'}"
        hashes = doc.get("artifact_hashes", {})
        if not isinstance(hashes, dict) or not hashes:
            return False, {}, "empty_artifact_hashes"
        for ap_str, exp_hash in hashes.items():
            ap = Path(ap_str)
            if not ap.is_file():
                return False, {}, f"missing_artifact:{ap.name}"
            if sha256_file(ap) != exp_hash:
                return False, {}, f"artifact_sha256_mismatch:{ap.name}"
        if doc.get("output_sha256") != sha256_json(hashes):
            return False, {}, "output_sha256_digest_mismatch"
        return True, doc, "ok"

    def can_resume(
        self, stage_id: int, config_sha: str, upstream_sha: str, expected_case_id: Any = None
    ) -> tuple[bool, dict[str, Any], str]:
        ok, doc, reason = self.validate_existing(stage_id)
        if not ok:
            return False, {}, reason
        if expected_case_id is not None and doc.get("case_id") is not None and doc.get("case_id") != expected_case_id:
            return False, {}, f"case_id_changed({doc.get('case_id')}->{expected_case_id})"
        if doc.get("upstream_sha256") != upstream_sha:
            return False, {}, "upstream_inputs_or_predecessor_changed"
        if doc.get("config_sha256") != config_sha:
            return False, {}, "stage_plan_or_output_config_changed"
        return True, doc, "ok"

    def save(
        self,
        stage_id: int,
        stage_name: str,
        case_id: Any,
        status: str,
        started_at: str,
        config_sha: str,
        upstream_sha: str,
        artifacts: list[Path],
        summary: dict[str, Any],
    ) -> dict[str, Any]:
        artifact_hashes: dict[str, str] = {}
        for ap in artifacts:
            if ap.is_file():
                artifact_hashes[str(ap.resolve())] = sha256_file(ap)
        combined_out = sha256_json(artifact_hashes)
        doc = {
            "stage_id": stage_id,
            "stage_name": stage_name,
            "case_id": case_id,
            "status": status,
            "started_at": started_at,
            "completed_at": utc_now_iso(),
            "config_sha256": config_sha,
            "upstream_sha256": upstream_sha,
            "output_sha256": combined_out,
            "artifact_hashes": artifact_hashes,
            "summary": sanitize_json_value(summary),
        }
        atomic_write_json(self.path_for(stage_id), doc)
        return doc


# ---------------------------------------------------------------------------
# Stage 1: Data Ingestion, Exact SQLite Replay Parity & Companion Reconciliation
# ---------------------------------------------------------------------------


def _is_sqlite_file(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        if path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            return True
        with path.open("rb") as fh:
            hdr = fh.read(16)
        return hdr == b"SQLite format 3\x00"
    except OSError:
        return False


def _safe_file_sha256(path: Path) -> str:
    try:
        main_h = sha256_file(path)
        wal_p = Path(str(path) + "-wal")
        if wal_p.is_file() and wal_p.stat().st_size > 0:
            return hashlib.sha256((main_h + ":" + sha256_file(wal_p)).encode("utf-8")).hexdigest()
        return main_h
    except OSError:
        return "unreadable"


def _read_text_with_encoding_fallback(path: Path) -> tuple[str, str, str | None]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            txt = raw.decode(enc)
            note = None if enc in ("utf-8-sig", "utf-8") else f"Decoded {path.name} using fallback encoding '{enc}'."
            return txt, enc, note
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace", f"Forced replacement decoding on {path.name}."


def _parse_uci_names_columns(names_text: str) -> list[str]:
    cols: list[str] = []
    in_attr = False
    for line in names_text.splitlines():
        s = line.strip()
        if re.search(r"attribute\s+information", s, re.IGNORECASE):
            in_attr = True
            continue
        if in_attr and re.match(
            r"^(?:\d+\.\s*)?(?:missing\s+attribute|class\s+distribution|summary\s+statistics|number\s+of)",
            s,
            re.IGNORECASE,
        ):
            break
        if in_attr:
            m = re.match(r"^(?:\d+[\.\)]\s*|\-\s*)([A-Za-z][A-Za-z0-9_\-\s/()]{1,64}?)(?:\s*[:\-\u2013]|$)", s)
            if m:
                cand = re.sub(r"[^A-Za-z0-9]+", "_", m.group(1).strip()).strip("_").lower()
                if cand and cand not in {"attributes", "attribute", "continuous", "note", "all"}:
                    cols.append(cand)
    return cols


def _looks_headerless(first_row: list[str], second_row: list[str] | None, decimal_locale: str = "dot") -> bool:
    if not first_row:
        return False
    num_count = sum(1 for cell in first_row if try_parse_locale_float(cell.strip(), decimal_locale)[0] is not None)
    if num_count >= max(1, math.ceil(len(first_row) * 0.5)):
        return True
    if second_row and len(first_row) == len(second_row):
        same_tokens = sum(1 for a, b in zip(first_row, second_row) if a.strip() == b.strip() and a.strip() != "")
        if same_tokens >= 1 and num_count >= 1:
            return True
    return False


def _discover_inputs(
    case_path: Path | None,
    case_data: dict[str, Any],
    plan: dict[str, Any],
    explicit_data_paths: list[Path],
) -> tuple[list[Path], bool, dict[str, Any], dict[str, Any], list[Path], list[Path], list[str]]:
    """Discover primary candidates, companion snapshots, sidecar dictionaries, AND missing explicit paths."""
    search_roots: list[Path] = []
    if case_path and case_path.is_file():
        search_roots.append(case_path.parent)
    if Path("/input").is_dir():
        search_roots.append(Path("/input"))
    res_manifest = load_resources_manifest(search_roots)

    missing_explicit: list[str] = []
    cli_or_plan_explicit: list[Path] = []
    for p in explicit_data_paths:
        if p.exists():
            cli_or_plan_explicit.append(p)
        else:
            missing_explicit.append(str(p))
    for src in plan.get("sources", []) if isinstance(plan.get("sources"), list) else []:
        sp = Path(str(src))
        if not sp.is_absolute() and case_path and case_path.is_file():
            sp = case_path.parent / sp
        if sp.exists():
            cli_or_plan_explicit.append(sp)
        else:
            missing_explicit.append(str(src))

    case_declared: list[Path] = []
    for key in ("data_path", "database", "sqlite_path", "db_path", "dataset_path", "csv_path", "table_path", "snapshot_path"):
        val = case_data.get(key)
        if isinstance(val, str) and val.strip():
            sp = Path(val)
            if not sp.is_absolute() and case_path and case_path.is_file():
                sp = case_path.parent / sp
            if sp.exists():
                case_declared.append(sp)
            else:
                missing_explicit.append(str(val))
    for list_key in ("data_paths", "datasets", "files", "inputs", "materials"):
        val = case_data.get(list_key)
        if isinstance(val, list):
            for item in val:
                raw_p = item.get("path") if isinstance(item, dict) else (item if isinstance(item, str) else None)
                if raw_p:
                    sp = Path(str(raw_p))
                    if not sp.is_absolute() and case_path and case_path.is_file():
                        sp = case_path.parent / sp
                    if sp.exists():
                        case_declared.append(sp)
                    else:
                        missing_explicit.append(str(raw_p))

    manifest_candidates: list[Path] = []
    for rp in res_manifest.get("resolved_paths", {}).values():
        sp = Path(str(rp))
        if sp.is_file():
            manifest_candidates.append(sp)

    ignored_names = {
        "case.json",
        "result.json",
        "agent_patch.json",
        "analysis_plan.json",
        "resources.yaml",
        "task.md",
        "skill.md",
        "submission.md",
        "readme.md",
    }
    data_exts = {".db", ".sqlite", ".sqlite3", ".csv", ".tsv", ".data", ".jsonl", ".json", ".txt"}

    dict_info: dict[str, Any] = {}
    if isinstance(case_data.get("data_dictionary"), dict):
        dict_info.update(json.loads(json.dumps(case_data["data_dictionary"])))
    elif isinstance(case_data.get("data_dictionary"), list):
        dict_info["fields"] = json.loads(json.dumps(case_data["data_dictionary"]))
    if isinstance(case_data.get("columns"), list):
        dict_info.setdefault("column_names", list(case_data["columns"]))

    scanned_candidates: list[Path] = []
    sidecar_files: list[Path] = []
    for root in search_roots:
        if not root.is_dir():
            continue
        for item in sorted(root.rglob("*")):
            if not item.is_file():
                continue
            lname = item.name.lower()
            if lname in ignored_names:
                continue
            if "dictionary" in lname or "schema" in lname or "codebook" in lname or item.suffix.lower() == ".names":
                sidecar_files.append(item)
                try:
                    txt, _, _ = _read_text_with_encoding_fallback(item)
                except OSError:
                    continue
                if item.suffix.lower() == ".json":
                    try:
                        parsed = json.loads(txt)
                        if isinstance(parsed, dict):
                            for k, v in parsed.items():
                                dict_info.setdefault(k, v)
                        elif isinstance(parsed, list):
                            dict_info.setdefault("fields", parsed)
                    except Exception:
                        pass
                elif item.suffix.lower() in {".yaml", ".yml"}:
                    try:
                        import yaml  # type: ignore

                        parsed = yaml.safe_load(txt)
                        if isinstance(parsed, dict):
                            for k, v in parsed.items():
                                dict_info.setdefault(k, v)
                    except Exception:
                        pass
                elif item.suffix.lower() == ".names":
                    cols = _parse_uci_names_columns(txt)
                    if cols:
                        dict_info.setdefault("names_parsed_columns", cols)
                    dict_info.setdefault("names_file", str(item))
                continue
            if item.suffix.lower() in data_exts or _is_sqlite_file(item):
                scanned_candidates.append(item)

    def _dedup_paths(pool: list[Path]) -> list[Path]:
        out_l: list[Path] = []
        seen_s: set[str] = set()
        for cp in pool:
            if cp.is_dir():
                for sub in sorted(cp.rglob("*")):
                    if sub.is_file() and (sub.suffix.lower() in data_exts or _is_sqlite_file(sub)):
                        rp = str(sub.resolve())
                        if rp not in seen_s and sub.name.lower() not in ignored_names:
                            seen_s.add(rp)
                            out_l.append(sub)
            elif cp.is_file():
                rp = str(cp.resolve())
                if rp not in seen_s and cp.name.lower() not in ignored_names:
                    seen_s.add(rp)
                    out_l.append(cp)
        return out_l

    all_discovered = _dedup_paths(cli_or_plan_explicit + case_declared + manifest_candidates + scanned_candidates)
    has_explicit_request = bool(explicit_data_paths or plan.get("sources"))
    if has_explicit_request:
        primary_pool = _dedup_paths(cli_or_plan_explicit)
        is_explicit = True
    elif case_declared:
        primary_pool = _dedup_paths(case_declared + all_discovered)
        is_explicit = False
    elif manifest_candidates:
        primary_pool = _dedup_paths(manifest_candidates + all_discovered)
        is_explicit = False
    else:
        primary_pool = all_discovered
        is_explicit = False

    return primary_pool, is_explicit, dict_info, res_manifest, sidecar_files, all_discovered, missing_explicit


def _quote_sql_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _resolve_logical_lookup_keys(
    available_left_cols: list[str],
    left_df_sample: pd.DataFrame,
    primary_pks: list[str],
    other_name: str,
    other_df: pd.DataFrame,
    other_pks: list[str],
) -> tuple[list[str], list[str], str]:
    """Safely resolve undeclared lookup joins WITHOUT matching unrelated integer-domain `*_id` or surrogate `id` columns."""
    surrogate_names = {"id", "row_id", "record_id", "rowid"}
    shared = [c for c in available_left_cols if c in other_df.columns]

    # 1. Exact shared non-surrogate composite/single PK (blocks generic `id == id` at ALL table sizes!)
    if other_pks and all(k in shared for k in other_pks):
        if not all(k.lower() in surrogate_names for k in other_pks):
            return list(other_pks), list(other_pks), "shared_non_surrogate_declared_pk"

    # 2. Semantic entity-stem match: `<entity>_id` / `<entity>_code` -> `lookup.<pk>`
    # REQUIRE explicit stem match with `other_name` so two unrelated integer-coded `*_id` columns NEVER cross-join on domain overlap!
    other_lower = other_name.lower()
    other_stem = re.sub(r"(?:ies)$", "y", other_lower)
    if other_stem == other_lower:
        other_stem = re.sub(r"(?:es|s)$", "", other_lower)
    other_stem = other_stem.strip("_")

    cand_rks = list(other_pks) if len(other_pks) == 1 else (
        [c for c in other_df.columns if c.lower() in {"id", f"{other_stem}_id", "code", f"{other_stem}_code"}][:1]
    )
    if len(cand_rks) == 1 and len(other_stem) >= 3:
        rk = cand_rks[0]
        rk_vals = {clean_group_label_str(v) for v in other_df[rk].dropna().tolist()}
        if rk_vals and other_df[rk].dropna().is_unique:
            stem_matches: list[str] = []
            for lk in available_left_cols:
                if lk in primary_pks and lk.lower() in surrogate_names:
                    continue
                lkl = lk.lower()
                has_stem = (
                    lkl == f"{other_stem}_id"
                    or lkl == f"{other_stem}_code"
                    or lkl == f"{other_stem}_key"
                    or lkl == other_stem
                    or (lkl.startswith(f"{other_stem}_") and (lkl.endswith("_id") or lkl.endswith("_code") or lkl.endswith("_key")))
                )
                if not has_stem:
                    continue
                lk_nonnull = left_df_sample[lk].dropna().map(clean_group_label_str)
                if len(lk_nonnull) == 0:
                    continue
                overlap_frac = float(lk_nonnull.isin(rk_vals).mean())
                if overlap_frac >= 0.5:
                    stem_matches.append(lk)
            if len(stem_matches) == 1:
                return [stem_matches[0]], [rk], "logical_entity_stem_lookup_match"
            if len(stem_matches) > 1:
                return [], [], f"ambiguous_multiple_stem_candidates:{stem_matches}"

    # 3. Exact shared non-surrogate `*_id` / `*_code` column name where right key is unique
    shared_non_surr = [
        sc
        for sc in shared
        if sc.lower() not in surrogate_names
        and (sc.lower().endswith("_id") or sc.lower().endswith("_code") or sc.lower().endswith("_key"))
        and other_df[sc].dropna().is_unique
    ]
    if len(shared_non_surr) == 1:
        return [shared_non_surr[0]], [shared_non_surr[0]], "shared_unique_entity_id_column"
    if len(shared_non_surr) > 1:
        return [], [], f"ambiguous_shared_id_columns:{shared_non_surr}"

    return [], [], "no_safe_join_key"


def _compute_df_content_sha256(df: pd.DataFrame) -> str:
    buf = io.StringIO()
    df.to_csv(buf, index=False, lineterminator="\n")
    return hashlib.sha256(buf.getvalue().encode("utf-8")).hexdigest()


def _ingest_sqlite_db(
    db_path: Path,
    plan: dict[str, Any],
    dict_info: dict[str, Any],
    sql_log: dict[str, Any],
    exceptions: list[dict[str, Any]],
) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    """Ingest SQLite database by executing the EXACT `effective_analytical_sql` emitted as provenance and verifying replay parity."""
    sql_log.setdefault("attempted_queries", [])
    sql_log.setdefault("executed_queries", [])
    db_record: dict[str, Any] = {
        "db_path": str(db_path),
        "sha256": _safe_file_sha256(db_path),
        "integrity_check": "unknown",
        "tables": [],
        "lookup_value_maps": {},
        "sqlite_pk_columns": [],
        "joined_fk_columns": [],
        "effective_analytical_sql": "",
        "sql_replay_verified": False,
        "replay_row_count": 0,
        "replay_sha256": "",
        "join_audit": {},
    }
    try:
        fsize = db_path.stat().st_size
    except OSError as exc:
        exceptions.append({"stage": "ingest_align", "code": "SQLITE_STAT_ERROR", "severity": "error", "detail": str(exc)})
        sql_log["databases"].append(db_record)
        return None, db_record

    if fsize == 0:
        exceptions.append({"stage": "ingest_align", "code": "SQLITE_EMPTY_FILE", "severity": "error", "detail": f"0-byte DB: {db_path.name}"})
        db_record["integrity_check"] = "empty_file"
        sql_log["databases"].append(db_record)
        return None, db_record

    conn: sqlite3.Connection | None = None
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        except Exception:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            conn.execute("PRAGMA query_only = ON;")

        cur = conn.cursor()
        sql_log["attempted_queries"].append({"db": db_path.name, "sql": "PRAGMA quick_check;"})
        qc = cur.execute("PRAGMA quick_check;").fetchall()
        sql_log["executed_queries"].append({"db": db_path.name, "sql": "PRAGMA quick_check;"})
        qc_status = qc[0][0] if qc and qc[0] else "unknown"
        db_record["integrity_check"] = str(qc_status)
        if str(qc_status).lower() != "ok":
            exceptions.append(
                {"stage": "ingest_align", "code": "SQLITE_INTEGRITY_FAILED", "severity": "error", "detail": f"quick_check={qc_status}"}
            )
            sql_log["databases"].append(db_record)
            return None, db_record

        tbl_rows = cur.execute(
            "SELECT name, type FROM sqlite_master "
            "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
            "ORDER BY CASE WHEN type='table' THEN 0 ELSE 1 END, name;"
        ).fetchall()

        if not tbl_rows:
            exceptions.append({"stage": "ingest_align", "code": "SQLITE_NO_USER_TABLES", "severity": "error", "detail": f"No tables in {db_path.name}"})
            sql_log["databases"].append(db_record)
            return pd.DataFrame(), db_record

        dict_table_names = {"data_dictionary", "field_dictionary", "metadata", "schema_info", "codebook", "column_metadata"}
        table_pks: dict[str, list[str]] = {}
        table_has_rowid: dict[str, bool] = {}
        table_col_types: dict[str, dict[str, str]] = {}
        raw_fk_rows_by_table: dict[str, list[tuple[Any, ...]]] = {}
        analytical_names: list[tuple[str, str]] = []

        for tname, ttype in tbl_rows:
            qt = _quote_sql_ident(tname)
            info_sql = f"PRAGMA table_info({qt});"
            sql_log["attempted_queries"].append({"db": db_path.name, "sql": info_sql})
            cols_info = cur.execute(info_sql).fetchall()
            sql_log["executed_queries"].append({"db": db_path.name, "sql": info_sql})
            col_meta = [
                {"cid": r[0], "name": r[1], "type": str(r[2] or ""), "notnull": bool(r[3]), "pk": int(r[5])}
                for r in cols_info
            ]
            pks = [c["name"] for c in sorted(col_meta, key=lambda x: x["pk"]) if c["pk"] > 0]
            table_pks[tname] = pks
            table_col_types[tname] = {str(c["name"]): str(c["type"]).upper() for c in col_meta}

            has_rid = False
            if ttype == "table":
                try:
                    cur.execute(f"SELECT rowid FROM {qt} LIMIT 1;").fetchall()
                    has_rid = True
                except sqlite3.Error:
                    has_rid = False
                fk_sql = f"PRAGMA foreign_key_list({qt});"
                sql_log["attempted_queries"].append({"db": db_path.name, "sql": fk_sql})
                raw_fk_rows_by_table[tname] = cur.execute(fk_sql).fetchall()
                sql_log["executed_queries"].append({"db": db_path.name, "sql": fk_sql})
            else:
                raw_fk_rows_by_table[tname] = []
            table_has_rowid[tname] = has_rid

            if tname.lower() in dict_table_names:
                sel_d = f"SELECT * FROM {qt};"
                sql_log["attempted_queries"].append({"db": db_path.name, "sql": sel_d})
                df_d = pd.read_sql_query(sel_d, conn)
                sql_log["executed_queries"].append({"db": db_path.name, "sql": sel_d})
                dict_info.setdefault("sqlite_dictionary_rows", df_d.to_dict(orient="records"))
                db_record["tables"].append({"name": tname, "type": ttype, "role": "dictionary", "row_count": int(len(df_d)), "columns": col_meta})
            else:
                analytical_names.append((tname, ttype))
                db_record["tables"].append({"name": tname, "type": ttype, "role": "analytical", "has_rowid": has_rid, "columns": col_meta, "foreign_keys": []})

        table_fks: dict[str, list[dict[str, Any]]] = {}
        for tname, fk_rows in raw_fk_rows_by_table.items():
            fk_groups_by_id: dict[int, list[tuple[int, str, str, str | None]]] = {}
            for fk in fk_rows:
                to_col_raw = None if fk[4] is None or str(fk[4]).strip() == "" else str(fk[4])
                fk_groups_by_id.setdefault(int(fk[0]), []).append((int(fk[1]), str(fk[2]), str(fk[3]), to_col_raw))
            fk_structured: list[dict[str, Any]] = []
            for _, seq_items in sorted(fk_groups_by_id.items()):
                seq_sorted = sorted(seq_items, key=lambda x: x[0])
                ref_tbl = seq_sorted[0][1]
                from_cols = [x[2] for x in seq_sorted]
                raw_to_cols = [x[3] for x in seq_sorted]
                if any(tc is None for tc in raw_to_cols):
                    ref_pks = table_pks.get(ref_tbl, [])
                    to_cols = ref_pks if len(ref_pks) == len(from_cols) else [tc or fc for tc, fc in zip(raw_to_cols, from_cols)]
                else:
                    to_cols = [str(tc) for tc in raw_to_cols]
                fk_structured.append({"ref_table": ref_tbl, "from_cols": from_cols, "to_cols": to_cols})
            table_fks[tname] = fk_structured
            for trec in db_record["tables"]:
                if trec["name"] == tname and trec.get("role") == "analytical":
                    trec["foreign_keys"] = fk_structured

        def _execute_and_verify_sql_parity(eff_sql: str, row_source: str) -> pd.DataFrame | None:
            sql_log["attempted_queries"].append({"db": db_path.name, "sql": eff_sql, "row_source": row_source})
            c1 = conn.cursor()
            rows1 = c1.execute(eff_sql).fetchall()
            col_names1 = [str(d[0]) for d in (c1.description or [])]
            if len(set(col_names1)) < len(col_names1):
                dup_names = [nm for nm, cnt in collections.Counter(col_names1).items() if cnt > 1]
                exceptions.append(
                    {
                        "stage": "ingest_align",
                        "code": "DUPLICATE_SQL_OUTPUT_COLUMNS",
                        "severity": "error",
                        "detail": f"SQL query produced ambiguous duplicate column names {dup_names}; disambiguate aliases with AS.",
                    }
                )
                return None
            sql_log["executed_queries"].append({"db": db_path.name, "sql": eff_sql, "row_source": row_source, "rows": len(rows1)})
            df1 = pd.DataFrame(rows1, columns=col_names1)

            # Second independent cursor execution proving deterministic replay parity!
            c2 = conn.cursor()
            rows2 = c2.execute(eff_sql).fetchall()
            col_names2 = [str(d[0]) for d in (c2.description or [])]
            df2 = pd.DataFrame(rows2, columns=col_names2)
            h1 = _compute_df_content_sha256(df1)
            h2 = _compute_df_content_sha256(df2)
            parity_ok = (col_names1 == col_names2) and (len(df1) == len(df2)) and (h1 == h2)
            db_record["effective_analytical_sql"] = eff_sql
            db_record["sql_replay_verified"] = parity_ok
            db_record["replay_row_count"] = int(len(df1))
            db_record["replay_sha256"] = h1
            sql_log["primary_analytical_sql"] = eff_sql
            if not parity_ok:
                exceptions.append(
                    {
                        "stage": "ingest_align",
                        "code": "SQL_REPLAY_NON_DETERMINISTIC",
                        "severity": "error",
                        "detail": "Replaying effective_analytical_sql produced non-identical row order or values.",
                    }
                )
            return df1

        custom_sql = str(plan.get("sql_query", "")).strip()
        if custom_sql:
            upper_sql = custom_sql.upper()
            if not (upper_sql.startswith("SELECT") or upper_sql.startswith("WITH")) or FORBIDDEN_SQL_TOKENS.search(custom_sql):
                sql_log["attempted_queries"].append({"db": db_path.name, "sql": custom_sql, "blocked": True})
                exceptions.append(
                    {"stage": "ingest_align", "code": "SQL_MUTATION_BLOCKED", "severity": "error", "detail": "Blocked non-SELECT sql_query."}
                )
                sql_log["databases"].append(db_record)
                return None, db_record
            try:
                df_custom = _execute_and_verify_sql_parity(custom_sql, "custom_plan_sql")
                db_record["join_audit"] = {"mode": "custom_plan_sql", "output_rows": int(len(df_custom)) if df_custom is not None else 0}
                sql_log["databases"].append(db_record)
                return df_custom, db_record
            except (sqlite3.Error, pd.errors.DatabaseError) as exc:
                exceptions.append(
                    {"stage": "ingest_align", "code": "CUSTOM_SQL_EXECUTION_FAILED", "severity": "error", "detail": f"{db_path.name}: {exc}"}
                )
                sql_log["databases"].append(db_record)
                return None, db_record

        table_dfs: dict[str, pd.DataFrame] = {}
        for tname, ttype in analytical_names:
            qt = _quote_sql_ident(tname)
            pks = table_pks.get(tname, [])
            if pks:
                ord_c = " ORDER BY " + ", ".join(_quote_sql_ident(k) for k in pks)
            elif table_has_rowid.get(tname):
                ord_c = " ORDER BY rowid"
            else:
                cols_t = list(table_col_types.get(tname, {}).keys())
                ord_c = (" ORDER BY " + ", ".join(_quote_sql_ident(c) for c in cols_t)) if cols_t else ""
            sel_sql = f"SELECT * FROM {qt}{ord_c};"
            try:
                sql_log["attempted_queries"].append({"db": db_path.name, "sql": sel_sql})
                df_t = pd.read_sql_query(sel_sql, conn)
                sql_log["executed_queries"].append({"db": db_path.name, "sql": sel_sql, "rows": int(len(df_t))})
                table_dfs[tname] = df_t
                for trec in db_record["tables"]:
                    if trec["name"] == tname:
                        trec["row_count"] = int(len(df_t))
            except (sqlite3.Error, pd.errors.DatabaseError) as exc:
                exceptions.append(
                    {
                        "stage": "ingest_align",
                        "code": "SQLITE_TABLE_OR_VIEW_READ_ERROR",
                        "severity": "warning" if ttype == "view" else "error",
                        "detail": f"Failed reading {ttype} '{tname}': {exc}",
                    }
                )

        if not table_dfs:
            sql_log["databases"].append(db_record)
            return pd.DataFrame(), db_record

        def _build_order_clause(tbl_name: str, alias_prefix: str = "") -> str:
            pfx = f"{alias_prefix}." if alias_prefix else ""
            pks_l = table_pks.get(tbl_name, [])
            if pks_l:
                return " ORDER BY " + ", ".join(f"{pfx}{_quote_sql_ident(k)}" for k in pks_l)
            if table_has_rowid.get(tbl_name):
                return f" ORDER BY {pfx}rowid"
            all_c = list(table_dfs[tbl_name].columns)
            if all_c:
                return " ORDER BY " + ", ".join(f"{pfx}{_quote_sql_ident(c)}" for c in all_c)
            return ""

        if len(table_dfs) == 1:
            only_name = next(iter(table_dfs.keys()))
            pks = table_pks.get(only_name, [])
            eff_sql = f"SELECT * FROM {_quote_sql_ident(only_name)}{_build_order_clause(only_name)};"
            df_single = _execute_and_verify_sql_parity(eff_sql, "single_table_select")
            db_record["sqlite_pk_columns"] = pks
            db_record["join_audit"] = {"mode": "single_table", "primary_table": only_name, "output_rows": int(len(df_single)) if df_single is not None else 0}
            sql_log["databases"].append(db_record)
            return df_single, db_record

        pref_primary = plan.get("primary_table")
        if isinstance(pref_primary, str) and pref_primary.strip():
            if pref_primary not in table_dfs:
                exceptions.append(
                    {
                        "stage": "ingest_align",
                        "code": "REQUESTED_PRIMARY_TABLE_MISSING",
                        "severity": "error",
                        "detail": f"Requested primary_table '{pref_primary}' not found in {list(table_dfs.keys())}.",
                    }
                )
                sql_log["databases"].append(db_record)
                return None, db_record
            primary_name = pref_primary
        else:
            type_map = {tn: tt for tn, tt in analytical_names}
            ranked = sorted(
                table_dfs.keys(),
                key=lambda tn: (
                    type_map.get(tn) == "table",
                    len(table_fks.get(tn, [])) > 0,
                    len(table_dfs[tn]),
                    len(table_dfs[tn].columns),
                ),
                reverse=True,
            )
            primary_name = ranked[0]

        primary_pks = table_pks.get(primary_name, [])
        db_record["sqlite_pk_columns"] = primary_pks
        working_sample = table_dfs[primary_name].copy()

        # Track exact SQL alias & source column ownership for every output column!
        col_owner: dict[str, tuple[str, str, str]] = {
            str(c): ("t0", str(c), primary_name) for c in working_sample.columns
        }
        sql_select_parts = [f"t0.{_quote_sql_ident(str(c))} AS {_quote_sql_ident(str(c))}" for c in working_sample.columns]
        sql_join_clauses: list[str] = []
        join_steps: list[dict[str, Any]] = []
        joined_fk_cols: list[str] = []
        join_alias_idx = 1

        # Topological pass: allow chained FK lookups if table B references table C after joining A -> B
        remaining_tables = [tn for tn in table_dfs if tn != primary_name]
        made_progress = True
        while remaining_tables and made_progress:
            made_progress = False
            for other_name in list(remaining_tables):
                other_df = table_dfs[other_name]
                if other_df.empty:
                    join_steps.append({"right_table": other_name, "joined": False, "reason": "empty_lookup_table", "right_rows": 0})
                    remaining_tables.remove(other_name)
                    continue

                left_keys: list[str] = []
                right_keys: list[str] = []
                match_mode = "declared_foreign_key"

                # Check declared FKs from any already-joined table!
                already_joined_tables = {owner_tbl for (_, _, owner_tbl) in col_owner.values()}
                for src_tbl in [primary_name] + sorted(already_joined_tables - {primary_name}):
                    for fk in table_fks.get(src_tbl, []):
                        if fk["ref_table"] == other_name:
                            # Map src_tbl's from_cols to their output column names in col_owner
                            mapped_lks: list[str] = []
                            for fc_raw in fk["from_cols"]:
                                found_out = next(
                                    (out_c for out_c, (_, raw_c, otbl) in col_owner.items() if otbl == src_tbl and raw_c == fc_raw),
                                    None,
                                )
                                if found_out:
                                    mapped_lks.append(found_out)
                            if len(mapped_lks) == len(fk["from_cols"]) and all(rc in other_df.columns for rc in fk["to_cols"]):
                                left_keys, right_keys = mapped_lks, list(fk["to_cols"])
                                break
                    if left_keys:
                        break

                if not left_keys:
                    left_keys, right_keys, match_mode = _resolve_logical_lookup_keys(
                        list(col_owner.keys()),
                        working_sample,
                        primary_pks,
                        other_name,
                        other_df,
                        table_pks.get(other_name, []),
                    )

                if not left_keys:
                    continue

                remaining_tables.remove(other_name)
                made_progress = True

                # Check right-side NULLs or duplicates so SQL subquery handles them identically to analytical grain!
                has_null_rk = bool(other_df[right_keys].isna().any().any())
                other_non_null = other_df.loc[other_df[right_keys].notna().all(axis=1)]
                has_dup_rk = bool(other_non_null.duplicated(subset=right_keys, keep=False).any())
                has_conflicting_dup_rk = False
                if has_dup_rk:
                    exact_dedup = other_non_null.drop_duplicates()
                    still_dup = exact_dedup.duplicated(subset=right_keys, keep="first")
                    has_conflicting_dup_rk = bool(still_dup.any())
                    if has_conflicting_dup_rk:
                        if bool(plan.get("strict_ambiguous_join", False)):
                            exceptions.append(
                                {
                                    "stage": "ingest_align",
                                    "code": "AMBIGUOUS_RIGHT_JOIN_SKIPPED",
                                    "severity": "error",
                                    "detail": f"Skipped join to '{other_name}' on {right_keys}: conflicting duplicate lookup keys under strict_ambiguous_join.",
                                }
                            )
                            join_steps.append({"right_table": other_name, "joined": False, "reason": "conflicting_duplicate_right_keys"})
                            continue
                        exceptions.append(
                            {
                                "stage": "ingest_align",
                                "code": "JOIN_RIGHT_KEY_VALUE_CONFLICT",
                                "severity": "warning",
                                "detail": f"Lookup '{other_name}' had {int(still_dup.sum())} conflicting duplicate key row(s) on {right_keys}; SQL subquery deterministically selects earliest row.",
                            }
                        )

                alias_t = f"t{join_alias_idx}"
                join_alias_idx += 1

                if has_null_rk or has_dup_rk:
                    part_cols = ", ".join(_quote_sql_ident(rk) for rk in right_keys)
                    where_nn = " AND ".join(f"{_quote_sql_ident(rk)} IS NOT NULL" for rk in right_keys)
                    ord_tie = "rowid" if table_has_rowid.get(other_name) else part_cols
                    right_source_sql = (
                        f"(SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY {part_cols} ORDER BY {ord_tie}) "
                        f"AS _dedup_rn FROM {_quote_sql_ident(other_name)} WHERE {where_nn}) WHERE _dedup_rn = 1)"
                    )
                else:
                    right_source_sql = _quote_sql_ident(other_name)

                # Build ON clause using ACTUAL owning alias of each left_key and safe type-affinity comparison if types mismatch!
                on_parts: list[str] = []
                for lk, rk in zip(left_keys, right_keys):
                    l_alias, l_raw_col, l_tbl = col_owner[lk]
                    l_sql_type = table_col_types.get(l_tbl, {}).get(l_raw_col, "")
                    r_sql_type = table_col_types.get(other_name, {}).get(rk, "")
                    type_mismatch = (
                        bool(l_sql_type and r_sql_type)
                        and (("CHAR" in l_sql_type or "TEXT" in l_sql_type) != ("CHAR" in r_sql_type or "TEXT" in r_sql_type))
                    )
                    if type_mismatch:
                        on_parts.append(
                            f"CAST({l_alias}.{_quote_sql_ident(l_raw_col)} AS TEXT) = CAST({alias_t}.{_quote_sql_ident(rk)} AS TEXT)"
                        )
                    else:
                        on_parts.append(f"{l_alias}.{_quote_sql_ident(l_raw_col)} = {alias_t}.{_quote_sql_ident(rk)}")

                sql_join_clauses.append(f"LEFT JOIN {right_source_sql} {alias_t} ON " + " AND ".join(on_parts))

                renamed_collisions: dict[str, str] = {}
                added_label_cols: list[str] = []
                for col in other_df.columns:
                    if col in right_keys:
                        continue
                    out_col_name = f"{other_name}__{col}" if col in col_owner else str(col)
                    if out_col_name != col:
                        renamed_collisions[str(col)] = out_col_name
                    col_owner[out_col_name] = (alias_t, str(col), other_name)
                    sql_select_parts.append(f"{alias_t}.{_quote_sql_ident(str(col))} AS {_quote_sql_ident(out_col_name)}")
                    added_label_cols.append(str(col))

                # Save lookup code -> label map for companion snapshot reconciliation (e.g. cultivar_id 1 -> Cultivar_1)!
                if len(right_keys) == 1 and len(added_label_cols) >= 1 and len(other_df) <= 50:
                    rk0 = right_keys[0]
                    lbl_col0 = added_label_cols[0]
                    code_map = {
                        clean_group_label_str(r[rk0]): clean_group_label_str(r[lbl_col0])
                        for _, r in other_non_null.drop_duplicates(subset=[rk0]).iterrows()
                        if pd.notna(r[lbl_col0])
                    }
                    if code_map:
                        db_record["lookup_value_maps"][renamed_collisions.get(lbl_col0, lbl_col0)] = code_map

                # Check orphan foreign keys accurately via SQLite!
                orphan_where = " AND ".join(
                    f"{col_owner[lk][0]}.{_quote_sql_ident(col_owner[lk][1])} IS NOT NULL" for lk in left_keys
                ) + f" AND {alias_t}.{_quote_sql_ident(right_keys[0])} IS NULL"
                orphan_sql = (
                    f"SELECT COUNT(*), COUNT(DISTINCT {col_owner[left_keys[0]][0]}.{_quote_sql_ident(col_owner[left_keys[0]][1])}) "
                    f"FROM {_quote_sql_ident(primary_name)} t0 " + " ".join(sql_join_clauses) + f" WHERE {orphan_where};"
                )
                unmatched_rows, unmatched_distinct = cur.execute(orphan_sql).fetchone()

                if len(other_df) < 0.5 * max(1, len(working_sample)):
                    for lk in left_keys:
                        if lk not in primary_pks and lk not in joined_fk_cols:
                            joined_fk_cols.append(lk)

                if int(unmatched_rows or 0) > 0:
                    exceptions.append(
                        {
                            "stage": "ingest_align",
                            "code": "FOREIGN_KEY_ORPHAN_RECORDS",
                            "severity": "warning",
                            "detail": (
                                f"LEFT JOIN '{left_keys}' -> '{other_name}.{right_keys}' retained "
                                f"{int(unmatched_rows)} unmatched row(s) ({int(unmatched_distinct)} distinct key(s)) with NULL lookup attributes."
                            ),
                        }
                    )

                # Refresh working_sample columns from a fast LIMIT preview so chained joins see newly added columns
                preview_sql = f"SELECT {', '.join(sql_select_parts)} FROM {_quote_sql_ident(primary_name)} t0 " + " ".join(sql_join_clauses) + " LIMIT 200;"
                working_sample = pd.read_sql_query(preview_sql, conn)

                join_steps.append(
                    {
                        "right_table": other_name,
                        "joined": True,
                        "match_mode": match_mode,
                        "join_type": "LEFT JOIN (SQL-executed & replayed)",
                        "left_keys": left_keys,
                        "right_keys": right_keys,
                        "dedup_subquery_used": bool(has_null_rk or has_dup_rk),
                        "unmatched_left_keys": int(unmatched_distinct or 0),
                        "unmatched_left_rows": int(unmatched_rows or 0),
                        "renamed_collisions": renamed_collisions,
                    }
                )

        for unjoined_tbl in remaining_tables:
            other_df_u = table_dfs[unjoined_tbl]
            _, _, reason_u = _resolve_logical_lookup_keys(
                list(col_owner.keys()), working_sample, primary_pks, unjoined_tbl, other_df_u, table_pks.get(unjoined_tbl, [])
            )
            is_ambig = reason_u.startswith("ambiguous_")
            exceptions.append(
                {
                    "stage": "ingest_align",
                    "code": "AMBIGUOUS_LOOKUP_JOIN_SKIPPED" if is_ambig else "UNJOINED_AUXILIARY_TABLE",
                    "severity": "warning" if is_ambig else "info",
                    "detail": f"Table '{unjoined_tbl}' ({len(other_df_u)} rows) was not joined to '{primary_name}' ({reason_u}).",
                }
            )
            join_steps.append({"right_table": unjoined_tbl, "joined": False, "reason": reason_u, "right_rows": int(len(other_df_u))})

        ord_sql = _build_order_clause(primary_name, alias_prefix="t0")
        eff_sql = (
            f"SELECT {', '.join(sql_select_parts)} FROM {_quote_sql_ident(primary_name)} t0 "
            + (" ".join(sql_join_clauses) + " " if sql_join_clauses else "")
            + ord_sql.strip()
            + ";"
        )
        eff_sql = re.sub(r"\s+;", ";", eff_sql.strip())

        df_joined = _execute_and_verify_sql_parity(eff_sql, "relational_left_join")
        if df_joined is not None and len(df_joined) != len(table_dfs[primary_name]):
            raise RuntimeError(
                f"LEFT JOIN row-grain invariant violated on SQL execution: {len(table_dfs[primary_name])} -> {len(df_joined)}"
            )

        db_record["joined_fk_columns"] = joined_fk_cols
        db_record["join_audit"] = {
            "mode": "relational_left_join" if sql_join_clauses else "single_primary_with_unjoined_aux",
            "primary_table": primary_name,
            "steps": join_steps,
            "output_rows": int(len(df_joined)) if df_joined is not None else 0,
        }
        sql_log["databases"].append(db_record)
        return df_joined, db_record

    except (sqlite3.Error, pd.errors.DatabaseError, OSError) as exc:
        exceptions.append(
            {"stage": "ingest_align", "code": "SQLITE_EXECUTION_ERROR", "severity": "error", "detail": f"SQLite error on {db_path.name}: {exc}"}
        )
        db_record["integrity_check"] = f"error: {exc}"
        sql_log["databases"].append(db_record)
        return None, db_record
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


class _PhysicalLineStream:
    """Line-iterator wrapper over `io.StringIO` tracking 1-based physical line numbers across multiline CSV records."""

    def __init__(self, text: str) -> None:
        self._sio = io.StringIO(text, newline="")
        self.phys_line = 0
        self.last_record_start_line = 1

    def __iter__(self) -> "_PhysicalLineStream":
        return self

    def __next__(self) -> str:
        line = self._sio.readline()
        if line == "":
            raise StopIteration
        self.phys_line += 1
        return line


def _ingest_tabular_file(
    file_path: Path,
    plan: dict[str, Any],
    dict_info: dict[str, Any],
    encoding_notes: list[str],
    exceptions: list[dict[str, Any]],
    record_audit: bool = True,
) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    """Stream-parse CSV/TSV/DATA/JSON/JSONL preserving physical source line locators, multiline fields & ragged diagnostics."""
    tab_meta: dict[str, Any] = {
        "path": str(file_path),
        "headerless": False,
        "delimiter": ",",
        "blank_physical_lines_1based": [],
        "ragged_short_rows": [],
        "ragged_long_rows": [],
    }
    try:
        fsize = file_path.stat().st_size
    except OSError as exc:
        if record_audit:
            exceptions.append({"stage": "ingest_align", "code": "FILE_READ_ERROR", "severity": "error", "detail": str(exc)})
        return None, tab_meta

    if fsize == 0:
        if record_audit:
            exceptions.append({"stage": "ingest_align", "code": "EMPTY_TABULAR_FILE", "severity": "error", "detail": f"0-byte file: {file_path.name}"})
        return pd.DataFrame(), tab_meta

    txt, enc_used, note = _read_text_with_encoding_fallback(file_path)
    tab_meta["encoding"] = enc_used
    if note and record_audit:
        encoding_notes.append(note)
        exceptions.append({"stage": "ingest_align", "code": "NON_UTF8_ENCODING_FALLBACK", "severity": "info", "detail": note})

    ext = file_path.suffix.lower()
    if ext == ".json":
        try:
            obj = json.loads(txt)
            if isinstance(obj, list):
                df_j = pd.DataFrame(obj)
                df_j["_source_line_1based"] = np.arange(1, len(df_j) + 1, dtype=int)
                return df_j, tab_meta
            if isinstance(obj, dict):
                for k in ("data", "rows", "records", "items"):
                    if isinstance(obj.get(k), list):
                        df_j = pd.DataFrame(obj[k])
                        df_j["_source_line_1based"] = np.arange(1, len(df_j) + 1, dtype=int)
                        return df_j, tab_meta
        except Exception as exc:
            if record_audit:
                exceptions.append({"stage": "ingest_align", "code": "JSON_PARSE_ERROR", "severity": "error", "detail": f"{file_path.name}: {exc}"})
            return None, tab_meta
        return None, tab_meta

    if ext == ".jsonl":
        rows: list[dict[str, Any]] = []
        line_locs: list[int] = []
        for idx, line in enumerate(txt.splitlines(), start=1):
            s = line.strip()
            if not s:
                tab_meta["blank_physical_lines_1based"].append(idx)
                continue
            try:
                rec = json.loads(s)
                rows.append(rec if isinstance(rec, dict) else {"value": rec})
                line_locs.append(idx)
            except Exception as exc:
                if record_audit:
                    exceptions.append(
                        {
                            "stage": "ingest_align",
                            "code": "JSONL_MALFORMED_RECORD",
                            "severity": "warning",
                            "detail": f"{file_path.name} line {idx} malformed JSON preserved as empty anomaly row: {exc}",
                        }
                    )
                rows.append({})
                line_locs.append(idx)
        df_jl = pd.DataFrame(rows)
        if len(df_jl) > 0:
            df_jl["_source_line_1based"] = line_locs
        return df_jl, tab_meta

    non_blank_sample = [ln for ln in txt.splitlines() if ln.strip()][:15]
    if not non_blank_sample:
        if record_audit:
            exceptions.append({"stage": "ingest_align", "code": "BLANK_TABULAR_FILE", "severity": "error", "detail": f"No rows in {file_path.name}"})
        return pd.DataFrame(), tab_meta

    delim = str(plan.get("delimiter") or ("\t" if ext == ".tsv" else ","))
    if "delimiter" not in plan:
        sample = "\n".join(non_blank_sample)
        try:
            sniffed = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            delim = sniffed.delimiter
        except Exception:
            if "\t" in non_blank_sample[0] and "," not in non_blank_sample[0]:
                delim = "\t"
            elif ";" in non_blank_sample[0] and "," not in non_blank_sample[0]:
                delim = ";"
    tab_meta["delimiter"] = delim

    # Stream-parse entire text without pre-splitting lines so quoted multiline fields & physical line numbers stay exact!
    stream = _PhysicalLineStream(txt)
    reader = csv.reader(stream, delimiter=delim)
    raw_records: list[tuple[int, int, list[str]]] = []
    while True:
        start_ln = stream.phys_line + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        end_ln = stream.phys_line
        raw_records.append((start_ln, end_ln, row))

    if not raw_records:
        return pd.DataFrame(), tab_meta

    # Skip leading blank lines before the header/first record while logging their physical line numbers
    first_nonempty_idx = 0
    while first_nonempty_idx < len(raw_records) and (
        len(raw_records[first_nonempty_idx][2]) == 0
        or all(c.strip() == "" for c in raw_records[first_nonempty_idx][2])
    ):
        tab_meta["blank_physical_lines_1based"].append(raw_records[first_nonempty_idx][0])
        first_nonempty_idx += 1

    if first_nonempty_idx >= len(raw_records):
        return pd.DataFrame(), tab_meta

    active_records = raw_records[first_nonempty_idx:]
    first_row = active_records[0][2]
    second_row = next((r[2] for r in active_records[1:] if len(r[2]) > 0 and any(c.strip() for c in r[2])), None)

    dec_loc = str(plan.get("decimal_locale") or dict_info.get("decimal_locale") or "dot")
    force_header = plan.get("has_header")
    headerless = (not force_header) if isinstance(force_header, bool) else (ext == ".data" or _looks_headerless(first_row, second_row, dec_loc))
    tab_meta["headerless"] = headerless

    if headerless:
        expected_ncols = len(first_row)
        data_records = active_records
        col_names: list[str] = []
        dict_field_names = [
            str(f.get("canonical_name") or f.get("column_name") or f.get("name") or f.get("field") or "").strip()
            for f in dict_info.get("fields", [])
            if isinstance(f, dict) and (f.get("canonical_name") or f.get("column_name") or f.get("name") or f.get("field"))
        ]
        dict_non_id_names = [
            str(f.get("canonical_name") or f.get("column_name") or f.get("name") or f.get("field") or "").strip()
            for f in dict_info.get("fields", [])
            if isinstance(f, dict)
            and str(f.get("role") or "").lower() not in {"id", "identifier", "primary_key"}
            and str(f.get("column_name") or f.get("name") or "").lower() not in {"id", "sample_id", "row_id", "mix_id"}
        ]
        names_cols = dict_info.get("names_parsed_columns")
        adjusted_names_cols: list[str] | None = None
        if isinstance(names_cols, list):
            if len(names_cols) == expected_ncols:
                adjusted_names_cols = [str(c) for c in names_cols]
            elif len(names_cols) == expected_ncols - 1 and len(data_records) >= 4:
                col0_vals = {r[2][0].strip() for r in data_records if len(r[2]) > 0 and r[2][0].strip()}
                if 2 <= len(col0_vals) <= 10 and all(v.isdigit() for v in col0_vals):
                    adjusted_names_cols = ["class_group"] + [str(c) for c in names_cols]
                else:
                    adjusted_names_cols = [str(c) for c in names_cols] + ["class_group"]

        for candidate_cols in (
            plan.get("column_names"),
            dict_info.get("column_names"),
            dict_field_names,
            dict_non_id_names,
            adjusted_names_cols,
        ):
            if isinstance(candidate_cols, list) and len(candidate_cols) == expected_ncols:
                col_names = [str(c).strip() for c in candidate_cols]
                break
        if not col_names:
            col_names = [f"col_{i + 1:02d}" for i in range(expected_ncols)]
    else:
        raw_hdr = [c.strip() or f"unnamed_{i + 1}" for i, c in enumerate(first_row)]
        expected_ncols = len(raw_hdr)
        used_hdr: set[str] = set()
        col_names = []
        dup_hdrs: list[str] = []
        for h in raw_hdr:
            cand_h = h
            dup_i = 2
            while cand_h in used_hdr:
                cand_h = f"{h}__dup{dup_i}"
                dup_i += 1
            if cand_h != h:
                dup_hdrs.append(h)
            used_hdr.add(cand_h)
            col_names.append(cand_h)
        if dup_hdrs and record_audit:
            exceptions.append(
                {
                    "stage": "ingest_align",
                    "code": "DUPLICATE_HEADER_COLUMN_DISAMBIGUATED",
                    "severity": "warning",
                    "detail": f"{file_path.name} contained duplicate header column(s) {dup_hdrs}; disambiguated with __dup suffix.",
                }
            )
        data_records = active_records[1:]

    norm_rows: list[list[Any]] = []
    start_lines: list[int] = []
    end_lines: list[int] = []

    for s_ln, e_ln, r_cells in data_records:
        if len(r_cells) == 0:
            # Blank physical line inside data body -> preserve as all-empty row so Step 2.1 drops it with exact line locator!
            tab_meta["blank_physical_lines_1based"].append(s_ln)
            norm_rows.append([""] * expected_ncols)
            start_lines.append(s_ln)
            end_lines.append(e_ln)
            continue
        if len(r_cells) < expected_ncols:
            tab_meta["ragged_short_rows"].append({"source_line_1based": s_ln, "actual_cols": len(r_cells), "expected_cols": expected_ncols})
            norm_rows.append(list(r_cells) + [""] * (expected_ncols - len(r_cells)))
        elif len(r_cells) > expected_ncols:
            extra_vals = r_cells[expected_ncols:]
            tab_meta["ragged_long_rows"].append(
                {"source_line_1based": s_ln, "actual_cols": len(r_cells), "expected_cols": expected_ncols, "quarantined_extra_fields": extra_vals}
            )
            # Keep declared schema width (never let a stray comma widen the whole table!)
            norm_rows.append(list(r_cells[:expected_ncols]))
        else:
            norm_rows.append(list(r_cells))
        start_lines.append(s_ln)
        end_lines.append(e_ln)

    if record_audit and (tab_meta["ragged_short_rows"] or tab_meta["ragged_long_rows"]):
        exceptions.append(
            {
                "stage": "ingest_align",
                "code": "RAGGED_TABULAR_ROWS_DETECTED",
                "severity": "warning",
                "detail": (
                    f"{file_path.name}: {len(tab_meta['ragged_short_rows'])} short row(s) padded, "
                    f"{len(tab_meta['ragged_long_rows'])} extra-wide row(s) quarantined at declared width={expected_ncols}."
                ),
            }
        )

    df_out = pd.DataFrame(norm_rows, columns=col_names)
    df_out["_source_line_1based"] = start_lines
    df_out["_source_end_line_1based"] = end_lines
    return df_out, tab_meta


def _clean_meta_str(entry: dict[str, Any], *keys: str) -> str:
    """Return the first non-null/non-NaN non-empty string across fallback keys (`unit` -> `target_unit`, `type` -> `dtype`)."""
    for k in keys:
        v = entry.get(k)
        if v is not None and not (isinstance(v, float) and math.isnan(v)) and not pd.isna(v):
            s = str(v).strip()
            if s:
                return s
    return ""


def _extract_field_specs(
    dict_info: dict[str, Any], plan: dict[str, Any], exceptions: list[dict[str, Any]] | None = None
) -> dict[str, dict[str, Any]]:
    specs: dict[str, dict[str, Any]] = {}
    raw_entries: list[dict[str, Any]] = []
    for list_k in ("fields", "sqlite_dictionary_rows"):
        val = dict_info.get(list_k)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    raw_entries.append(item)
    if isinstance(dict_info.get("columns"), dict):
        for k, v in dict_info["columns"].items():
            if isinstance(v, dict):
                entry = dict(v)
                entry.setdefault("name", k)
                raw_entries.append(entry)

    for entry in raw_entries:
        cname = _clean_meta_str(entry, "canonical_name", "field", "column_name", "name")
        if not cname:
            continue
        aliases = [cname]
        for alias_k in ("raw_name", "column_name", "field", "name", "source_column", "raw_column"):
            avs = _clean_meta_str(entry, alias_k)
            if avs and avs not in aliases:
                aliases.append(avs)
        if isinstance(entry.get("aliases"), list):
            aliases.extend(str(a).strip() for a in entry["aliases"] if str(a).strip())
        elif isinstance(entry.get("alias"), str) and entry.get("alias"):
            aliases.extend(x.strip() for x in str(entry["alias"]).split(",") if x.strip())

        raw_min = entry.get("min_valid") if entry.get("min_valid") is not None and not pd.isna(entry.get("min_valid")) else entry.get("min")
        raw_max = entry.get("max_valid") if entry.get("max_valid") is not None and not pd.isna(entry.get("max_valid")) else entry.get("max")
        min_v: float | None = None
        max_v: float | None = None
        try:
            if raw_min is not None and not pd.isna(raw_min) and str(raw_min).strip() != "":
                min_v = float(raw_min)
        except ValueError:
            if exceptions is not None:
                exceptions.append({"stage": "ingest_align", "code": "INVALID_DICTIONARY_BOUND", "severity": "warning", "detail": f"Invalid min_valid={raw_min!r} on {cname}"})
        try:
            if raw_max is not None and not pd.isna(raw_max) and str(raw_max).strip() != "":
                max_v = float(raw_max)
        except ValueError:
            if exceptions is not None:
                exceptions.append({"stage": "ingest_align", "code": "INVALID_DICTIONARY_BOUND", "severity": "warning", "detail": f"Invalid max_valid={raw_max!r} on {cname}"})

        val_labels = entry.get("value_labels") or entry.get("code_map")
        clean_vmap = {clean_group_label_str(k): clean_group_label_str(v) for k, v in val_labels.items()} if isinstance(val_labels, dict) else {}

        spec_obj = {
            "canonical_name": cname,
            "aliases": aliases,
            "unit": _clean_meta_str(entry, "unit", "target_unit"),
            "expected_type": _clean_meta_str(entry, "type", "dtype").lower(),
            "role": _clean_meta_str(entry, "role").lower(),
            "min_valid": min_v,
            "max_valid": max_v,
            "value_labels": clean_vmap,
            "missing_codes": next((entry[k] for k in ("missing_codes","missing_values","missing_sentinels") if entry.get(k) is not None), []),
            "description": _clean_meta_str(entry, "description"),
        }
        for al in aliases:
            specs[al.lower()] = spec_obj

    if isinstance(plan.get("column_aliases"), dict):
        seen_plan_targets: dict[str, str] = {}
        for raw_col, canon_col in plan["column_aliases"].items():
            raw_s = str(raw_col).strip()
            canon_s = str(canon_col).strip()
            if canon_s in seen_plan_targets and seen_plan_targets[canon_s] != raw_s:
                if exceptions is not None:
                    exceptions.append(
                        {
                            "stage": "ingest_align",
                            "code": "AMBIGUOUS_COLUMN_ALIAS_CONFLICT",
                            "severity": "error",
                            "detail": f"analysis_plan.column_aliases maps both '{seen_plan_targets[canon_s]}' and '{raw_s}' to '{canon_s}'.",
                        }
                    )
                continue
            seen_plan_targets[canon_s] = raw_s
            existing = dict(specs.get(canon_s.lower(), {}))
            specs[raw_s.lower()] = {
                "canonical_name": canon_s,
                "aliases": [raw_s, canon_s],
                "unit": existing.get("unit", ""),
                "expected_type": existing.get("expected_type", ""),
                "role": existing.get("role", ""),
                "min_valid": existing.get("min_valid"),
                "max_valid": existing.get("max_valid"),
                "value_labels": existing.get("value_labels", {}),
                "description": existing.get("description") or "Mapped via analysis_plan.column_aliases",
            }
    return specs


def _align_and_convert_columns(
    df_in: pd.DataFrame,
    field_specs: dict[str, dict[str, Any]],
    plan: dict[str, Any],
    dict_info: dict[str, Any],
    sqlite_pks: list[str],
    joined_fks: list[str],
    exceptions: list[dict[str, Any]],
    record_exceptions: bool = True,
) -> tuple[pd.DataFrame, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[str], list[str]]:
    """Align column names, parse locale-safe numbers, and harmonize per-token inline units & plan unit factors."""
    extra_sentinels = {str(s).strip().lower() for s in plan.get("missing_sentinels", []) if isinstance(s, (str, int, float))}
    base_sentinels = DEFAULT_MISSING_SENTINELS | extra_sentinels
    codes_by_field = plan.get("missing_by_column", {})
    if not isinstance(codes_by_field, dict):
        raise ValueError("missing_by_column must map canonical column names to lists of missing codes.")
    dec_loc = str(plan.get("decimal_locale") or dict_info.get("decimal_locale") or "dot")
    plan_unit_map = plan.get("unit_conversions", {}) if isinstance(plan.get("unit_conversions"), dict) else {}

    internal_cols = [c for c in df_in.columns if str(c).startswith("_source_")]
    raw_data_cols = [c for c in df_in.columns if not str(c).startswith("_source_")]

    df_aligned = df_in[raw_data_cols].copy()
    source_lines = (
        df_in["_source_line_1based"].tolist()
        if "_source_line_1based" in df_in.columns
        else list(range(1, len(df_in) + 1))
    )

    rename_map: dict[str, str] = {}
    used_canon: set[str] = set()
    for raw_col in raw_data_cols:
        clean_col = re.sub(r"\s+", " ", str(raw_col).strip())
        fspec = field_specs.get(clean_col.lower())
        base_target = fspec["canonical_name"] if fspec else clean_col
        target_name = base_target
        dup_idx = 2
        while target_name in used_canon:
            target_name = f"{base_target}__dup{dup_idx}"
            dup_idx += 1
        if target_name != base_target and record_exceptions:
            exceptions.append(
                {
                    "stage": "ingest_align",
                    "code": "AMBIGUOUS_COLUMN_ALIAS_CONFLICT",
                    "severity": "error" if fspec else "warning",
                    "detail": f"Raw column '{raw_col}' collided on canonical name '{base_target}'; disambiguated to '{target_name}'.",
                }
            )
        used_canon.add(target_name)
        rename_map[raw_col] = target_name

    df_aligned.columns = [rename_map[rc] for rc in raw_data_cols]
    aligned_sqlite_pks = [rename_map.get(k, k) for k in sqlite_pks]
    aligned_joined_fks = [rename_map.get(k, k) for k in joined_fks]

    field_mappings: list[dict[str, Any]] = []
    unit_conversions: list[dict[str, Any]] = []
    token_conversion_audit: list[dict[str, Any]] = []

    for raw_col, canon_col in zip(raw_data_cols, df_aligned.columns):
        s = df_aligned[canon_col]
        fspec = field_specs.get(str(raw_col).strip().lower()) or field_specs.get(canon_col.lower()) or {}
        declared_unit = str(fspec.get("unit") or "")
        expected_type = str(fspec.get("expected_type") or "")
        role_hint = str(fspec.get("role") or "")
        ucfg = plan_unit_map.get(canon_col) if isinstance(plan_unit_map.get(canon_col), dict) else None
        plan_from_u = str(ucfg.get("from_unit", "")).strip().lower() if ucfg else ""
        plan_to_u = str(ucfg.get("to_unit", declared_unit)).strip() if ucfg else ""
        plan_factor: float | None = None
        plan_offset = 0.0
        if ucfg is not None:
            try:
                plan_factor = float(ucfg.get("factor", 1.0))
                plan_offset = float(ucfg.get("offset", 0.0))
                if not math.isfinite(plan_factor) or plan_factor == 0.0 or not math.isfinite(plan_offset):
                    raise ValueError(f"factor={plan_factor}, offset={plan_offset}")
            except Exception as exc:
                if record_exceptions:
                    exceptions.append(
                        {
                            "stage": "ingest_align",
                            "code": "INVALID_PLAN_UNIT_CONVERSION",
                            "severity": "error",
                            "detail": f"Invalid unit_conversions on '{canon_col}': {exc}",
                        }
                    )
                plan_factor = None

        # A missing code in one assay can be a legitimate value in another.
        codes = codes_by_field.get(canon_col, fspec.get("missing_codes", []))
        if not isinstance(codes, (list,tuple)):
            codes = [codes]
        sentinels = base_sentinels | {str(x).strip().lower() for x in codes if x is not None}
        sentinel_na_count = 0
        if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            numeric_codes = []
            for v in sentinels:
                try:
                    if math.isfinite(float(v)):
                        numeric_codes.append(float(v))
                except (TypeError,ValueError):
                    continue
            hits = s.isin(numeric_codes)
            if hits.any():
                sentinel_na_count = int(hits.sum())
                df_aligned[canon_col] = s = s.mask(hits)

        coerced_error_count = 0
        coerced_samples: list[dict[str, Any]] = []
        inline_converted_count = 0
        decimal_comma_quarantined = 0

        if pd.api.types.is_string_dtype(s) or pd.api.types.is_object_dtype(s):
            cleaned_vals: list[Any] = []
            non_null_strs: list[str] = []
            for v in s.tolist():
                if v is None or (isinstance(v, float) and math.isnan(v)) or pd.isna(v):
                    cleaned_vals.append(np.nan)
                else:
                    sv = str(v).strip()
                    if sv.lower() in sentinels:
                        sentinel_na_count += 1
                        cleaned_vals.append(np.nan)
                    else:
                        cleaned_vals.append(sv)
                        non_null_strs.append(sv)

            # Inspect each non-null string for plain numeric OR inline-unit numeric WITHOUT any 30% prevalence cliff!
            parsed_probe = [try_parse_locale_float(x, dec_loc) for x in non_null_strs]
            unit_probe: list[tuple[float, str] | None] = []
            for x, (pf, _) in zip(non_null_strs, parsed_probe):
                if pf is not None:
                    unit_probe.append(None)
                else:
                    m = INLINE_UNIT_RE.match(x)
                    if m:
                        num_u, _ = try_parse_locale_float(m.group(1), dec_loc)
                        unit_probe.append((num_u, m.group(2).lower()) if num_u is not None else None)
                    else:
                        unit_probe.append(None)

            explicit_unit_n = sum(1 for up in unit_probe if up is not None)
            numeric_or_unit_n = sum(1 for (pf, _), up in zip(parsed_probe, unit_probe) if pf is not None or up is not None)
            has_leading_zero_id = any(len(sv) > 1 and sv.startswith("0") and sv.isdigit() for sv in non_null_strs[:50])

            is_id_or_group = role_hint in {"id", "identifier", "primary_key", "group", "category", "class"} or (
                has_leading_zero_id and expected_type not in {"float", "double", "real", "numeric", "number", "int", "integer"}
            )
            should_be_numeric = (not is_id_or_group) and (
                expected_type in {"float", "double", "real", "numeric", "number", "int", "integer"}
                or (len(non_null_strs) > 0 and (numeric_or_unit_n / len(non_null_strs)) >= 0.70)
            )

            if should_be_numeric:
                observed_units = [up[1] for up in unit_probe if up is not None]
                target_u_eff = (
                    plan_to_u.lower()
                    if plan_to_u
                    else (declared_unit.lower() if declared_unit else (collections.Counter(observed_units).most_common(1)[0][0] if observed_units else ""))
                )
                default_plain_unit = plan_from_u if plan_from_u else (declared_unit.lower() if declared_unit else target_u_eff)

                conv_vals: list[float] = []
                incompatible_units: set[str] = set()

                for idx_r, cv in enumerate(cleaned_vals):
                    src_ln = int(source_lines[idx_r]) if idx_r < len(source_lines) else (idx_r + 1)
                    if isinstance(cv, float) and math.isnan(cv):
                        conv_vals.append(np.nan)
                        continue
                    sv = str(cv)
                    pf, p_reason = try_parse_locale_float(sv, dec_loc)
                    if pf is not None:
                        out_num = pf
                        if plan_factor is not None:
                            out_num = pf * plan_factor + plan_offset
                            token_conversion_audit.append(
                                {
                                    "column": canon_col,
                                    "row_index_0based": idx_r,
                                    "source_line_1based": src_ln,
                                    "raw_token": sv,
                                    "converted_value": out_num,
                                    "from_unit": default_plain_unit,
                                    "to_unit": plan_to_u or declared_unit,
                                    "reason": "plan_unit_factor_on_plain_number",
                                }
                            )
                        conv_vals.append(out_num)
                        continue

                    m = INLINE_UNIT_RE.match(sv) if explicit_unit_n > 0 else None
                    if m:
                        num_u, u_parse_reason = try_parse_locale_float(m.group(1), dec_loc)
                        u_from = m.group(2).lower()
                        if num_u is not None:
                            if not target_u_eff or u_from == target_u_eff:
                                conv_vals.append(num_u)
                                token_conversion_audit.append(
                                    {
                                        "column": canon_col,
                                        "row_index_0based": idx_r,
                                        "source_line_1based": src_ln,
                                        "raw_token": sv,
                                        "converted_value": num_u,
                                        "from_unit": u_from,
                                        "to_unit": target_u_eff or u_from,
                                        "reason": "inline_unit_already_in_target_unit",
                                    }
                                )
                                continue
                            if plan_factor is not None and plan_from_u and u_from == plan_from_u:
                                out_u = num_u * plan_factor + plan_offset
                                inline_converted_count += 1
                                conv_vals.append(out_u)
                                token_conversion_audit.append(
                                    {
                                        "column": canon_col,
                                        "row_index_0based": idx_r,
                                        "source_line_1based": src_ln,
                                        "raw_token": sv,
                                        "converted_value": out_u,
                                        "from_unit": u_from,
                                        "to_unit": target_u_eff,
                                        "reason": "inline_unit_converted_via_plan_factor",
                                    }
                                )
                                continue
                            if (u_from, target_u_eff) in COMMON_UNIT_FACTORS:
                                out_u = num_u * COMMON_UNIT_FACTORS[(u_from, target_u_eff)]
                                inline_converted_count += 1
                                conv_vals.append(out_u)
                                token_conversion_audit.append(
                                    {
                                        "column": canon_col,
                                        "row_index_0based": idx_r,
                                        "source_line_1based": src_ln,
                                        "raw_token": sv,
                                        "converted_value": out_u,
                                        "from_unit": u_from,
                                        "to_unit": target_u_eff,
                                        "reason": "inline_unit_harmonization",
                                    }
                                )
                                continue
                            incompatible_units.add(u_from)
                            coerced_error_count += 1
                            coerced_samples.append({"row_index": idx_r, "source_line_1based": src_ln, "raw_value": sv, "reason": f"incompatible_unit:{u_from}->{target_u_eff}"})
                            conv_vals.append(np.nan)
                            continue
                        p_reason = u_parse_reason

                    if p_reason == "ambiguous_decimal_comma_in_dot_locale":
                        decimal_comma_quarantined += 1
                    coerced_error_count += 1
                    if len(coerced_samples) < 15:
                        coerced_samples.append({"row_index": idx_r, "source_line_1based": src_ln, "raw_value": sv, "reason": p_reason or "non_numeric_token"})
                    conv_vals.append(np.nan)

                df_aligned[canon_col] = pd.Series(conv_vals, index=df_aligned.index, dtype="float64")
                if plan_to_u:
                    declared_unit = plan_to_u
                elif not declared_unit and target_u_eff:
                    declared_unit = target_u_eff

                if incompatible_units and record_exceptions:
                    exceptions.append(
                        {
                            "stage": "ingest_align",
                            "code": "INCOMPATIBLE_INLINE_UNIT_QUARANTINED",
                            "severity": "warning",
                            "detail": f"Column '{canon_col}' target '{declared_unit}' quarantined unsupported inline units {sorted(incompatible_units)}.",
                        }
                    )
                if decimal_comma_quarantined > 0 and record_exceptions:
                    exceptions.append(
                        {
                            "stage": "ingest_align",
                            "code": "AMBIGUOUS_DECIMAL_COMMA_TOKEN",
                            "severity": "warning",
                            "detail": f"Column '{canon_col}' had {decimal_comma_quarantined} comma-decimal token(s) under decimal_locale='dot'; set decimal_locale='comma' in analysis_plan.json if European decimals are intended.",
                        }
                    )
                if inline_converted_count > 0:
                    unit_conversions.append(
                        {"column": canon_col, "mode": "per_token_inline_unit_harmonization", "target_unit": declared_unit, "rows_converted": inline_converted_count}
                    )
                if plan_factor is not None:
                    unit_conversions.append(
                        {"column": canon_col, "mode": "explicit_plan_factor", "from_unit": plan_from_u, "to_unit": declared_unit, "factor": plan_factor, "offset": plan_offset}
                    )
            else:
                df_aligned[canon_col] = pd.Series(cleaned_vals, index=df_aligned.index, dtype="object")
        elif pd.api.types.is_numeric_dtype(s) and plan_factor is not None:
            df_aligned[canon_col] = df_aligned[canon_col].astype("float64") * plan_factor + plan_offset
            declared_unit = plan_to_u or declared_unit
            unit_conversions.append(
                {"column": canon_col, "mode": "explicit_plan_factor", "from_unit": plan_from_u, "to_unit": declared_unit, "factor": plan_factor, "offset": plan_offset}
            )

        if coerced_error_count > 0 and record_exceptions:
            exceptions.append(
                {
                    "stage": "ingest_align",
                    "code": "TYPE_COERCION_TO_NAN",
                    "severity": "warning",
                    "detail": f"Column '{canon_col}' had {coerced_error_count} non-numeric/incompatible token(s) coerced to NaN: {coerced_samples[:5]}",
                }
            )

        field_mappings.append(
            {
                "raw_name": str(raw_col),
                "canonical_name": canon_col,
                "metric_token": safe_metric_token(canon_col),
                "inferred_dtype": str(df_aligned[canon_col].dtype),
                "unit": declared_unit,
                "role_hint": role_hint,
                "is_sqlite_pk": canon_col in aligned_sqlite_pks,
                "is_joined_fk": canon_col in aligned_joined_fks,
                "min_valid": fspec.get("min_valid"),
                "max_valid": fspec.get("max_valid"),
                "sentinel_missing_converted": sentinel_na_count,
                "type_coercion_errors": coerced_error_count,
                "coerced_samples": coerced_samples,
                "non_null_count": int(df_aligned[canon_col].notna().sum()),
                "null_count": int(df_aligned[canon_col].isna().sum()),
            }
        )

    for ic in internal_cols:
        df_aligned[ic] = df_in[ic].values

    return df_aligned, field_mappings, unit_conversions, token_conversion_audit, aligned_sqlite_pks, aligned_joined_fks


def _reconcile_companion_snapshot(
    df_primary_aligned: pd.DataFrame,
    primary_source: dict[str, Any],
    companion_path: Path,
    companion_kind: str,
    df_comp_raw: pd.DataFrame,
    field_specs: dict[str, dict[str, Any]],
    plan: dict[str, Any],
    dict_info: dict[str, Any],
    sqlite_pks: list[str],
    joined_fks: list[str],
    lookup_value_maps: dict[str, dict[str, str]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Dictionary-bound companion reconciliation checking schema coverage, column order, numeric exact/tolerant parity, and categorical labels!"""
    comp_aligned, _, _, _, _, _ = _align_and_convert_columns(
        df_comp_raw, field_specs, plan, dict_info, [], [], [], record_exceptions=False
    )

    surrogate_exclusions = set(sqlite_pks) | set(joined_fks) | {"id", "row_id", "sample_id", "specimen_id", "mix_id", "_source_file"}
    p_data_cols = [c for c in df_primary_aligned.columns if not str(c).startswith("_source_") and c not in surrogate_exclusions]
    c_data_cols = [c for c in comp_aligned.columns if not str(c).startswith("_source_") and c not in surrogate_exclusions]

    # Map headerless generic `class_group` / `col_XX` in companion to primary's categorical/numeric columns when widths match!
    if set(p_data_cols) != set(c_data_cols) and len(p_data_cols) == len(c_data_cols):
        has_generic_c = any(c.startswith("col_") or c == "class_group" for c in c_data_cols)
        if has_generic_c:
            p_num = [c for c in p_data_cols if pd.api.types.is_numeric_dtype(df_primary_aligned[c]) and not (_is_consecutive_class_code(df_primary_aligned[c]) and c.lower() in {"target", "class", "cultivar"})]
            p_cat = [c for c in p_data_cols if c not in p_num]
            c_num = [c for c in c_data_cols if pd.api.types.is_numeric_dtype(comp_aligned[c]) and not (_is_consecutive_class_code(comp_aligned[c]) and c in {"class_group", "col_01", f"col_{len(c_data_cols):02d}"})]
            c_cat = [c for c in c_data_cols if c not in c_num]
            if len(p_num) == len(c_num) and len(p_cat) == len(c_cat):
                remap = dict(zip(c_num, p_num))
                remap.update(dict(zip(c_cat, p_cat)))
                comp_aligned = comp_aligned.rename(columns=remap)
                c_data_cols = [remap.get(c, c) for c in c_data_cols]

    matched_cols = [c for c in p_data_cols if c in c_data_cols]
    primary_only_cols = [c for c in p_data_cols if c not in c_data_cols]
    companion_only_cols = [c for c in c_data_cols if c not in p_data_cols]
    column_order_identical = [c for c in p_data_cols if c in matched_cols] == [c for c in c_data_cols if c in matched_cols] and len(matched_cols) > 0

    matched_num_cols: list[str] = []
    matched_cat_cols: list[str] = []
    for c in matched_cols:
        p_is_num = pd.api.types.is_numeric_dtype(df_primary_aligned[c])
        c_is_num = pd.api.types.is_numeric_dtype(comp_aligned[c])
        is_int_cls = (
            (p_is_num and _is_consecutive_class_code(df_primary_aligned[c]) and c.lower() in {"class", "cultivar", "target", "class_group"})
            or (not p_is_num)
            or (not c_is_num)
        )
        if p_is_num and c_is_num and not is_int_cls:
            matched_num_cols.append(c)
        else:
            matched_cat_cols.append(c)

    def _normalize_cat_series(df_src: pd.DataFrame, col_c: str) -> list[str]:
        code_map = dict(field_specs.get(col_c.lower(), {}).get("value_labels", {}))
        if col_c in lookup_value_maps:
            code_map.update(lookup_value_maps[col_c])
        out_s: list[str] = []
        for v in df_src[col_c].tolist():
            if v is None or pd.isna(v):
                out_s.append("<NA>")
            else:
                sv = clean_group_label_str(v)
                out_s.append(code_map.get(sv, sv))
        return out_s

    p_mat = df_primary_aligned[matched_num_cols].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float) if matched_num_cols else np.zeros((len(df_primary_aligned), 0), dtype=float)
    c_mat = comp_aligned[matched_num_cols].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float) if matched_num_cols else np.zeros((len(comp_aligned), 0), dtype=float)
    p_cats = {c: _normalize_cat_series(df_primary_aligned, c) for c in matched_cat_cols}
    c_cats = {c: _normalize_cat_series(comp_aligned, c) for c in matched_cat_cols}

    row_count_equal = len(df_primary_aligned) == len(comp_aligned)

    # Build 4-decimal tolerant & 12-decimal exact multiset keys INCLUDING categorical labels!
    def _build_record_sigs(mat: np.ndarray, cats: dict[str, list[str]], n_rows: int, decimals: int) -> list[tuple[Any, ...]]:
        sigs: list[tuple[Any, ...]] = []
        cat_keys = sorted(cats.keys())
        for i in range(n_rows):
            num_part = tuple(None if not math.isfinite(float(v)) else round(float(v), decimals) for v in mat[i]) if mat.shape[1] > 0 else ()
            cat_part = tuple(cats[ck][i] for ck in cat_keys)
            sigs.append((num_part, cat_part))
        return sigs

    p_sigs_4 = _build_record_sigs(p_mat, p_cats, len(df_primary_aligned), 4)
    c_sigs_4 = _build_record_sigs(c_mat, c_cats, len(comp_aligned), 4)
    p_sigs_12 = _build_record_sigs(p_mat, p_cats, len(df_primary_aligned), 12)
    c_sigs_12 = _build_record_sigs(c_mat, c_cats, len(comp_aligned), 12)

    cnt_p4, cnt_c4 = collections.Counter(p_sigs_4), collections.Counter(c_sigs_4)
    cnt_p12, cnt_c12 = collections.Counter(p_sigs_12), collections.Counter(c_sigs_12)
    tolerant_multiset_match = (cnt_p4 == cnt_c4) and len(matched_cols) > 0
    exact_multiset_match = (cnt_p12 == cnt_c12) and len(matched_cols) > 0

    # Numeric-only multiset check (kept alongside full record parity so label swaps are clearly distinguished!)
    p_num_sigs4 = [s[0] for s in p_sigs_4]
    c_num_sigs4 = [s[0] for s in c_sigs_4]
    numeric_only_multiset_4dp = collections.Counter(p_num_sigs4) == collections.Counter(c_num_sigs4) and len(matched_num_cols) > 0

    cat_multiset_match = collections.Counter(s[1] for s in p_sigs_4) == collections.Counter(s[1] for s in c_sigs_4)

    unmatched_p_n = int(sum((cnt_p4 - cnt_c4).values()))
    unmatched_c_n = int(sum((cnt_c4 - cnt_p4).values()))

    p_pk_cols = [k for k in sqlite_pks if k in df_primary_aligned.columns]
    c_lines = comp_aligned["_source_line_1based"].tolist() if "_source_line_1based" in comp_aligned.columns else list(range(1, len(comp_aligned) + 1))

    full_discrepancies: list[dict[str, Any]] = []
    discrepancy_rows_1based: list[int] = []
    max_abs_diff: float | None = None
    exact_positional_match = False
    tolerant_positional_match = False
    categorical_positional_match = True
    label_mismatch_rows_n = 0

    if row_count_equal and len(df_primary_aligned) > 0 and len(matched_cols) > 0:
        if matched_num_cols:
            diffs = np.abs(np.nan_to_num(p_mat, nan=0.0) - np.nan_to_num(c_mat, nan=0.0))
            nan_mismatch = np.isnan(p_mat) != np.isnan(c_mat)
            row_max_diff = np.max(diffs, axis=1)
            max_abs_diff = float(np.max(row_max_diff))
        else:
            diffs = np.zeros((len(df_primary_aligned), 0), dtype=float)
            nan_mismatch = np.zeros((len(df_primary_aligned), 0), dtype=bool)
            row_max_diff = np.zeros(len(df_primary_aligned), dtype=float)
            max_abs_diff = 0.0

        # Distinguish pure row shuffling (`tolerant_multiset_match == True`) from true row discrepancies!
        order_only_shuffled = bool(tolerant_multiset_match and (p_sigs_4 != c_sigs_4))

        if not order_only_shuffled:
            for i in range(len(df_primary_aligned)):
                cat_diffs_i = {
                    ck: {"primary": p_cats[ck][i], "companion": c_cats[ck][i]}
                    for ck in matched_cat_cols
                    if p_cats[ck][i] != c_cats[ck][i]
                }
                if cat_diffs_i:
                    categorical_positional_match = False
                    label_mismatch_rows_n += 1
                num_tol_bad = bool(row_max_diff[i] > 1e-4 or (matched_num_cols and np.any(nan_mismatch[i])))
                num_exact_bad = bool(row_max_diff[i] > 1e-12 or (matched_num_cols and np.any(nan_mismatch[i])))
                if num_tol_bad or cat_diffs_i or num_exact_bad:
                    num_col_diffs = {
                        matched_num_cols[j]: {
                            "primary": None if np.isnan(p_mat[i, j]) else float(p_mat[i, j]),
                            "companion": None if np.isnan(c_mat[i, j]) else float(c_mat[i, j]),
                            "abs_diff": float(diffs[i, j]),
                        }
                        for j in range(len(matched_num_cols))
                        if diffs[i, j] > 1e-12 or nan_mismatch[i, j]
                    }
                    pk_tuple = {k: sanitize_json_value(df_primary_aligned.iloc[i][k]) for k in p_pk_cols} if p_pk_cols else None
                    severity_kind = (
                        "categorical_label_mismatch"
                        if cat_diffs_i and not num_tol_bad
                        else ("sub_tolerance_precision_diff" if (not num_tol_bad and not cat_diffs_i) else "value_or_label_discrepancy")
                    )
                    if num_tol_bad or cat_diffs_i:
                        discrepancy_rows_1based.append(int(i + 1))
                    full_discrepancies.append(
                        {
                            "row_number_1based": int(i + 1),
                            "primary_sqlite_pk": pk_tuple,
                            "companion_source_line_1based": int(c_lines[i]),
                            "kind": severity_kind,
                            "numeric_differences": num_col_diffs,
                            "categorical_differences": cat_diffs_i,
                        }
                    )

        exact_positional_match = (
            not order_only_shuffled
            and categorical_positional_match
            and (max_abs_diff is not None and max_abs_diff <= 1e-12)
            and not bool(np.any(nan_mismatch))
        )
        tolerant_positional_match = (
            not order_only_shuffled
            and categorical_positional_match
            and (max_abs_diff is not None and max_abs_diff <= 1e-4)
            and not bool(np.any(nan_mismatch))
        )

    # When rows are shuffled OR row counts differ (e.g. an extra duplicate or altered row in a shuffled companion),
    # locate unmatched multiset vectors in BOTH sources with exact primary PK & companion line locators!
    if not tolerant_multiset_match and (not row_count_equal or (p_sigs_4 != c_sigs_4 and len(full_discrepancies) > unmatched_p_n + unmatched_c_n)):
        # Re-identify specific multiset excess records in primary and companion so shuffled differences are cleanly isolated!
        full_discrepancies = []
        discrepancy_rows_1based = []
        rem_p_excess = cnt_p4 - cnt_c4
        rem_c_excess = cnt_c4 - cnt_p4
        for i_p, sig_p in enumerate(p_sigs_4):
            if rem_p_excess[sig_p] > 0:
                rem_p_excess[sig_p] -= 1
                discrepancy_rows_1based.append(int(i_p + 1))
                pk_t = {k: sanitize_json_value(df_primary_aligned.iloc[i_p][k]) for k in p_pk_cols} if p_pk_cols else None
                full_discrepancies.append(
                    {
                        "source": "primary_unmatched_in_companion",
                        "primary_row_1based": int(i_p + 1),
                        "primary_sqlite_pk": pk_t,
                        "record_signature_4dp": sanitize_json_value({"numeric": sig_p[0], "categorical": sig_p[1]}),
                    }
                )
        for i_c, sig_c in enumerate(c_sigs_4):
            if rem_c_excess[sig_c] > 0:
                rem_c_excess[sig_c] -= 1
                full_discrepancies.append(
                    {
                        "source": "companion_unmatched_in_primary",
                        "companion_row_1based": int(i_c + 1),
                        "companion_source_line_1based": int(c_lines[i_c]),
                        "record_signature_4dp": sanitize_json_value({"numeric": sig_c[0], "categorical": sig_c[1]}),
                    }
                )
        categorical_positional_match = cat_multiset_match

    p_dup_excess = int(len(p_sigs_4) - len(set(p_sigs_4))) if p_sigs_4 else 0
    c_dup_excess = int(len(c_sigs_4) - len(set(c_sigs_4))) if c_sigs_4 else 0

    summary_doc = {
        "companion_present": True,
        "primary_source": primary_source.get("path"),
        "primary_kind": primary_source.get("kind"),
        "companion_source": str(companion_path),
        "companion_kind": companion_kind,
        "companion_sha256": _safe_file_sha256(companion_path),
        "primary_rows": int(len(df_primary_aligned)),
        "companion_rows": int(len(comp_aligned)),
        "row_count_equal": row_count_equal,
        "schema_coverage": {
            "matched_canonical_columns": matched_cols,
            "matched_numeric_columns": matched_num_cols,
            "matched_categorical_columns": matched_cat_cols,
            "primary_only_columns": primary_only_cols,
            "companion_only_columns": companion_only_cols,
            "column_order_identical": column_order_identical,
        },
        "compared_numeric_width": len(matched_num_cols),
        "primary_numeric_columns": matched_num_cols,
        "companion_numeric_columns": matched_num_cols,
        "exact_value_parity": bool(exact_multiset_match and row_count_equal),
        "tolerant_4dp_value_parity": bool(tolerant_multiset_match and row_count_equal),
        "exact_positional_parity": exact_positional_match,
        "tolerant_positional_parity": tolerant_positional_match,
        "order_only_row_permutation": bool(tolerant_multiset_match and row_count_equal and (p_sigs_4 != c_sigs_4)),
        "categorical_label_parity": bool(cat_multiset_match and (categorical_positional_match or tolerant_multiset_match)),
        "categorical_label_mismatch_rows_n": label_mismatch_rows_n,
        "full_record_multiset_exact_match": exact_multiset_match,
        "full_record_multiset_tolerant_4dp_match": tolerant_multiset_match,
        "numeric_only_multiset_4dp_match": numeric_only_multiset_4dp,
        # `numeric_multiset_exact_match` requires BOTH numeric & categorical multiset parity so label swaps NEVER pass!
        "numeric_multiset_exact_match": bool(tolerant_multiset_match and row_count_equal),
        "unmatched_primary_vectors_n": unmatched_p_n,
        "unmatched_companion_vectors_n": unmatched_c_n,
        "max_abs_rowwise_numeric_diff": max_abs_diff,
        "total_discrepancy_records": len(full_discrepancies),
        "discrepancy_rows_1based": discrepancy_rows_1based,
        "discrepancies_sidecar": "reconciliation_discrepancies.json",
        "primary_numeric_duplicate_excess_rows": p_dup_excess,
        "companion_numeric_duplicate_excess_rows": c_dup_excess,
    }
    return summary_doc, full_discrepancies


def run_stage1_ingest_align(
    case_path: Path | None,
    work_dir: Path,
    plan: dict[str, Any],
    explicit_data_paths: list[Path],
) -> dict[str, Any]:
    s1_dir = work_dir / "stage1"
    s1_dir.mkdir(parents=True, exist_ok=True)

    spec = inspect_case_contract(case_path)
    case_data = spec["case_data"]
    inputs, is_explicit, dict_info, res_manifest, _, all_discovered, missing_explicit = _discover_inputs(
        case_path, case_data, plan, explicit_data_paths
    )

    sql_log: dict[str, Any] = {
        "databases": [],
        "attempted_queries": [],
        "executed_queries": [],
        "primary_analytical_sql": "",
    }
    encoding_notes: list[str] = []
    exceptions: list[dict[str, Any]] = []
    sources_loaded: list[dict[str, Any]] = []
    tabular_parse_audits: list[dict[str, Any]] = []
    inspected_candidates = [str(p) for p in all_discovered]

    if missing_explicit:
        exceptions.append(
            {
                "stage": "ingest_align",
                "code": "MISSING_REQUESTED_DATA_SOURCE",
                "severity": "error",
                "detail": f"Explicitly requested data source path(s) do not exist: {missing_explicit}",
            }
        )

    df_raw: pd.DataFrame | None = None
    sqlite_pks: list[str] = []
    joined_fks: list[str] = []
    lookup_value_maps: dict[str, dict[str, str]] = {}
    blocking_primary_failure = bool(missing_explicit and is_explicit and not inputs)

    pref_auth = str(plan.get("preferred_authority", "sqlite")).strip().lower()
    if pref_auth not in {"sqlite", "tabular", ""}:
        exceptions.append(
            {
                "stage": "ingest_align",
                "code": "INVALID_PREFERRED_AUTHORITY",
                "severity": "error",
                "detail": f"Unsupported preferred_authority={pref_auth!r}; expected 'sqlite' or 'tabular'.",
            }
        )
        pref_auth = "sqlite"

    sqlite_candidates = [p for p in inputs if _is_sqlite_file(p)]
    tabular_candidates = [p for p in inputs if not _is_sqlite_file(p)]
    all_sqlite_discovered = [p for p in all_discovered if _is_sqlite_file(p)]
    all_tabular_discovered = [p for p in all_discovered if not _is_sqlite_file(p)]

    custom_sql_requested = bool(str(plan.get("sql_query", "")).strip())

    def _load_primary_sqlite(cands: list[Path]) -> None:
        nonlocal df_raw, sqlite_pks, joined_fks, lookup_value_maps, sources_loaded, blocking_primary_failure
        for cand_p in cands:
            df_db, db_rec = _ingest_sqlite_db(cand_p, plan, dict_info, sql_log, exceptions)
            if df_db is None:
                # Required SQL or corrupted explicit SQLite DB failed -> NEVER silently fall through to a CSV!
                blocking_primary_failure = True
                return
            if not df_db.empty or df_raw is None:
                df_raw = df_db
                sqlite_pks = list(db_rec.get("sqlite_pk_columns", []))
                joined_fks = list(db_rec.get("joined_fk_columns", []))
                lookup_value_maps = dict(db_rec.get("lookup_value_maps", {}))
                sources_loaded = [
                    {
                        "path": str(cand_p),
                        "kind": "sqlite",
                        "sha256": db_rec.get("sha256"),
                        "rows": int(len(df_db)),
                    }
                ]
                if not df_db.empty:
                    return

    def _load_primary_tabular(cands: list[Path]) -> None:
        nonlocal df_raw, sources_loaded, blocking_primary_failure
        allow_multi_concat = bool(plan.get("concatenate_sources", False))
        loaded_tabs: list[tuple[Path, pd.DataFrame]] = []
        for tf in cands:
            df_t, t_aud = _ingest_tabular_file(tf, plan, dict_info, encoding_notes, exceptions, record_audit=True)
            tabular_parse_audits.append(t_aud)
            if df_t is not None:
                loaded_tabs.append((tf, df_t))
                if not is_explicit and not allow_multi_concat and not df_t.empty:
                    break
            elif is_explicit:
                blocking_primary_failure = True
                return
        if len(loaded_tabs) == 1:
            tf_p, d_only = loaded_tabs[0]
            df_raw = d_only
            sources_loaded = [{"path": str(tf_p), "kind": "tabular", "sha256": _safe_file_sha256(tf_p), "rows": int(len(d_only))}]
        elif len(loaded_tabs) > 1:
            first_cols = [c for c in loaded_tabs[0][1].columns if not str(c).startswith("_source_")]
            if allow_multi_concat and all([c for c in d.columns if not str(c).startswith("_source_")] == first_cols for _, d in loaded_tabs):
                parts = []
                sources_loaded = []
                for tf_p, d in loaded_tabs:
                    dc = d.copy()
                    dc["_source_file"] = tf_p.name
                    parts.append(dc)
                    sources_loaded.append({"path": str(tf_p), "kind": "tabular", "sha256": _safe_file_sha256(tf_p), "rows": int(len(d))})
                df_raw = pd.concat(parts, ignore_index=True)
            else:
                base_p, base_df = loaded_tabs[0]
                df_raw = base_df.copy()
                sources_loaded = [{"path": str(base_p), "kind": "tabular", "sha256": _safe_file_sha256(base_p), "rows": int(len(base_df))}]
                exceptions.append(
                    {
                        "stage": "ingest_align",
                        "code": "MULTIPLE_TABULAR_SOURCES_UNJOINED",
                        "severity": "info",
                        "detail": f"Selected '{base_p.name}'; skipped unrequested concatenation of {[p.name for p, _ in loaded_tabs[1:]]}.",
                    }
                )

    if not blocking_primary_failure:
        if pref_auth == "tabular" and not custom_sql_requested:
            if tabular_candidates:
                _load_primary_tabular(tabular_candidates)
            elif not is_explicit and sqlite_candidates:
                _load_primary_sqlite(sqlite_candidates)
        else:
            if sqlite_candidates:
                _load_primary_sqlite(sqlite_candidates)
            elif custom_sql_requested:
                exceptions.append(
                    {
                        "stage": "ingest_align",
                        "code": "SQL_QUERY_WITHOUT_SQLITE_SOURCE",
                        "severity": "error",
                        "detail": "analysis_plan specified sql_query, but no SQLite database was found.",
                    }
                )
                blocking_primary_failure = True
            if df_raw is None and not blocking_primary_failure and tabular_candidates:
                _load_primary_tabular(tabular_candidates)

    if df_raw is None:
        if not blocking_primary_failure:
            exceptions.append(
                {"stage": "ingest_align", "code": "NO_VALID_DATA_SOURCE", "severity": "error", "detail": "No readable SQLite or tabular dataset ingested."}
            )
        df_raw = pd.DataFrame()

    untouched_csv = s1_dir / "raw_ingested_untouched.csv"
    df_raw[[c for c in df_raw.columns if not str(c).startswith("_source_")]].to_csv(untouched_csv, index=False, encoding="utf-8")

    field_specs = _extract_field_specs(dict_info, plan, exceptions=exceptions)
    df_aligned, field_mappings, unit_conversions, token_conversion_audit, aligned_sqlite_pks, aligned_joined_fks = _align_and_convert_columns(
        df_raw, field_specs, plan, dict_info, sqlite_pks, joined_fks, exceptions, record_exceptions=True
    )

    # Companion Snapshot Reconciliation (works in BOTH directions: SQLite authority vs CSV/.data companion, OR tabular authority vs SQLite companion!)
    reconciliation_doc: dict[str, Any] = {"companion_present": False}
    full_discrepancies: list[dict[str, Any]] = []
    explicit_companion = plan.get("companion_source")
    comp_path_override = Path(str(explicit_companion)) if isinstance(explicit_companion, str) and explicit_companion.strip() else None
    if comp_path_override and not comp_path_override.is_absolute() and case_path and case_path.is_file():
        comp_path_override = case_path.parent / comp_path_override

    if sources_loaded and not df_aligned.empty and not blocking_primary_failure:
        prim_path_resolved = str(Path(sources_loaded[0]["path"]).resolve())
        if sources_loaded[0]["kind"] == "sqlite":
            comp_pool = [comp_path_override] if (comp_path_override and comp_path_override.is_file()) else [
                p for p in all_tabular_discovered if str(p.resolve()) != prim_path_resolved
            ]
            for comp_cand in comp_pool:
                df_comp, _ = _ingest_tabular_file(comp_cand, {}, dict_info, [], [], record_audit=False)
                if df_comp is not None and not df_comp.empty:
                    reconciliation_doc, full_discrepancies = _reconcile_companion_snapshot(
                        df_aligned, sources_loaded[0], comp_cand, "tabular_snapshot", df_comp,
                        field_specs, plan, dict_info, aligned_sqlite_pks, aligned_joined_fks, lookup_value_maps
                    )
                    sources_loaded.append(
                        {
                            "path": str(comp_cand),
                            "kind": "companion_snapshot_reconciled",
                            "sha256": reconciliation_doc["companion_sha256"],
                            "rows": int(len(df_comp)),
                        }
                    )
                    break
        elif sources_loaded[0]["kind"] == "tabular":
            comp_pool_db = [comp_path_override] if (comp_path_override and comp_path_override.is_file() and _is_sqlite_file(comp_path_override)) else [
                p for p in all_sqlite_discovered if str(p.resolve()) != prim_path_resolved
            ]
            for comp_db in comp_pool_db:
                tmp_sql_l: dict[str, Any] = {"databases": [], "attempted_queries": [], "executed_queries": []}
                df_comp_db, db_c_rec = _ingest_sqlite_db(comp_db, {}, dict_info, tmp_sql_l, [])
                if df_comp_db is not None and not df_comp_db.empty:
                    reconciliation_doc, full_discrepancies = _reconcile_companion_snapshot(
                        df_aligned, sources_loaded[0], comp_db, "sqlite_companion", df_comp_db,
                        field_specs, plan, dict_info,
                        [str(k) for k in db_c_rec.get("sqlite_pk_columns", [])],
                        [str(k) for k in db_c_rec.get("joined_fk_columns", [])],
                        dict(db_c_rec.get("lookup_value_maps", {})),
                    )
                    sources_loaded.append(
                        {
                            "path": str(comp_db),
                            "kind": "companion_sqlite_reconciled",
                            "sha256": reconciliation_doc["companion_sha256"],
                            "rows": int(len(df_comp_db)),
                        }
                    )
                    break

        if reconciliation_doc.get("companion_present") and (
            not reconciliation_doc.get("numeric_multiset_exact_match", True)
            or not reconciliation_doc.get("categorical_label_parity", True)
        ):
            exceptions.append(
                {
                    "stage": "ingest_align",
                    "code": "COMPANION_SNAPSHOT_DISCREPANCY",
                    "severity": "warning",
                    "detail": (
                        f"Primary authority vs companion '{Path(str(reconciliation_doc['companion_source'])).name}' differed: "
                        f"total_discrepancy_records={reconciliation_doc.get('total_discrepancy_records')}, "
                        f"categorical_label_parity={reconciliation_doc.get('categorical_label_parity')}, "
                        f"discrepancy_rows_1based_preview={reconciliation_doc.get('discrepancy_rows_1based', [])[:15]}."
                    ),
                }
            )

    snapshot_csv = s1_dir / "aligned_raw_snapshot.csv"
    df_aligned.to_csv(snapshot_csv, index=False, encoding="utf-8")

    reconcil_path = s1_dir / "source_reconciliation.json"
    reconcil_sidecar_path = s1_dir / "reconciliation_discrepancies.json"
    atomic_write_json(reconcil_path, sanitize_json_value(reconciliation_doc))
    atomic_write_json(
        reconcil_sidecar_path,
        sanitize_json_value(
            {
                "case_id": spec["case_id"],
                "companion_present": reconciliation_doc.get("companion_present", False),
                "total_discrepancies": len(full_discrepancies),
                "discrepancies": full_discrepancies,
            }
        ),
    )

    data_only_cols = [c for c in df_aligned.columns if not str(c).startswith("_source_")]
    alignment_doc = {
        "stage": "ingest_align",
        "timestamp": utc_now_iso(),
        "raw_row_count": int(len(df_aligned)),
        "raw_col_count": len(data_only_cols),
        "preferred_authority": pref_auth or "sqlite",
        "explicit_source_selection": is_explicit,
        "missing_requested_sources": missing_explicit,
        "inspected_candidates": inspected_candidates,
        "sources_loaded": sources_loaded,
        "sqlite_pk_columns": aligned_sqlite_pks,
        "joined_fk_columns": aligned_joined_fks,
        "source_reconciliation": reconciliation_doc,
        "tabular_parse_audits": tabular_parse_audits,
        "resources_manifest_present": bool(res_manifest.get("present")),
        "resources_manifest_parse_error": res_manifest.get("parse_error"),
        "data_dictionary_detected": bool(dict_info),
        "field_mappings": field_mappings,
        "unit_conversions": unit_conversions,
        "token_conversion_count": len(token_conversion_audit),
        "token_conversion_samples": token_conversion_audit[:50],
        "encoding_notes": encoding_notes,
        "exceptions": exceptions,
    }
    alignment_path = s1_dir / "stage1_field_alignment.json"
    sql_log_path = s1_dir / "sql_execution_log.json"
    atomic_write_json(alignment_path, sanitize_json_value(alignment_doc))
    atomic_write_json(sql_log_path, sanitize_json_value(sql_log))

    return {
        "artifacts": [untouched_csv, snapshot_csv, reconcil_path, reconcil_sidecar_path, alignment_path, sql_log_path],
        "summary": {
            "raw_row_count": int(len(df_aligned)),
            "raw_col_count": len(data_only_cols),
            "sources_count": len(sources_loaded),
            "companion_reconciled": bool(reconciliation_doc.get("companion_present")),
            "exceptions_count": len(exceptions),
        },
    }


# ---------------------------------------------------------------------------
# Stage 2: Strictly Immutable Stage-1 Boundary, Multi-Grain Replicates & Cleaning
# ---------------------------------------------------------------------------


def _is_consecutive_class_code(s: pd.Series) -> bool:
    valid = pd.to_numeric(s, errors="coerce").dropna()
    if len(valid) < 6:
        return False
    arr = valid.to_numpy(dtype=float)
    if not np.all(np.floor(arr) == arr):
        return False
    ints = sorted({int(x) for x in arr})
    k = len(ints)
    if not (2 <= k <= 10):
        return False
    if ints not in (list(range(0, k)), list(range(1, k + 1))):
        return False
    counts = pd.Series(arr.astype(int)).value_counts()
    return bool(int(counts.min()) >= 3)


def _infer_column_roles(
    df: pd.DataFrame,
    field_mappings: list[dict[str, Any]],
    plan: dict[str, Any],
    case_data: dict[str, Any],
    task_md: str = "",
) -> dict[str, Any]:
    cols = [c for c in df.columns if not str(c).startswith("_")]
    hint_map = {m["canonical_name"]: str(m.get("role_hint", "")).lower() for m in field_mappings}
    unit_map = {m["canonical_name"]: str(m.get("unit", "")).strip().lower() for m in field_mappings}
    sqlite_pks = [m["canonical_name"] for m in field_mappings if m.get("is_sqlite_pk") and m["canonical_name"] in cols]
    joined_fks = [m["canonical_name"] for m in field_mappings if m.get("is_joined_fk") and m["canonical_name"] in cols]

    cluster_cols: list[str] = [c for c in plan.get("cluster_columns", []) if c in cols]
    id_cols: list[str] = [c for c in plan.get("id_columns", []) if c in cols and c not in cluster_cols]

    if "cluster_columns" not in plan:
        cluster_cols.extend(c for c in cols if c not in id_cols and hint_map.get(c) in {"cluster","subject","batch","donor"})
    if "id_columns" not in plan:
        for c in cols:
            if c in cluster_cols:
                continue
            cl = c.lower()
            hint = hint_map.get(c, "")
            if hint in {"cluster", "subject", "batch", "donor"}:
                if c not in cluster_cols:
                    cluster_cols.append(c)
                continue
            if hint in {"id", "identifier", "primary_key"}:
                id_cols.append(c)
            elif c in sqlite_pks and (
                cl in {"id", "sample_id", "record_id", "row_id", "specimen_id", "mix_id", "wine_id", "iris_id", "obs_id"}
                or cl.endswith("_id")
            ):
                id_cols.append(c)
            elif cl in {"id", "sample_id", "record_id", "row_id", "specimen_id", "mix_id", "wine_id", "iris_id", "obs_id"}:
                if len(df) > 0 and df[c].nunique(dropna=True) >= 0.85 * max(1, int(df[c].notna().sum())):
                    id_cols.append(c)
            elif cl in {"subject_id", "patient_id", "participant_id", "donor_id", "animal_id", "plot_id", "batch_id"}:
                # Repeated subject/cluster identifier denotes dependence cluster, NOT a unique observation PK!
                nn_cnt = int(df[c].notna().sum())
                nunq_c = int(df[c].nunique(dropna=True))
                if nn_cnt > 0 and nunq_c < 0.85 * nn_cnt:
                    if c not in cluster_cols:
                        cluster_cols.append(c)
                elif nn_cnt > 0:
                    id_cols.append(c)

    aux_meta_cols = [
        c
        for c in cols
        if hint_map.get(c) in {"metadata", "auxiliary", "note", "operator", "timestamp"}
        or c.lower() in {"operator_code", "notes", "comment", "timestamp", "recorded_at"}
    ]
    excluded_fk_cols = [c for c in joined_fks if c not in id_cols and c not in cluster_cols and c in cols]
    forced_task_type = str(plan.get("task_type", "")).strip().lower()

    group_col: str | None = plan.get("group_column") if plan.get("group_column") in cols else None
    target_col: str | None = plan.get("target_column") if plan.get("target_column") in cols else None

    if forced_task_type != "descriptive":
        for key in ("group_column", "group_by", "class_column"):
            if not group_col and forced_task_type != "regression" and isinstance(case_data.get(key), str) and case_data[key] in cols:
                group_col = case_data[key]
        for key in ("target_column", "response_column", "outcome", "target"):
            if not target_col and isinstance(case_data.get(key), str) and case_data[key] in cols:
                cand_t = case_data[key]
                if (
                    forced_task_type != "regression"
                    and _is_consecutive_class_code(df[cand_t])
                    and not unit_map.get(cand_t)
                ):
                    if not group_col:
                        group_col = cand_t
                elif forced_task_type != "grouped":
                    target_col = cand_t

    non_feature_structural = set(id_cols) | set(cluster_cols) | set(excluded_fk_cols) | set(aux_meta_cols)

    if not group_col and forced_task_type not in {"regression", "descriptive"}:
        for c in cols:
            if c in non_feature_structural:
                continue
            if hint_map.get(c) in {"group", "class", "category", "treatment", "species", "cultivar"}:
                group_col = c
                break

    if not group_col and not target_col and len(df) >= 4 and forced_task_type not in {"regression", "descriptive"}:
        cat_candidates: list[tuple[int, str]] = []
        class_code_names = {
            "class", "cultivar", "species", "group", "category", "variety", "treatment",
            "cohort", "label", "target", "y", "class_id", "cultivar_id", "species_id",
            "class_group", "col_01",
        }
        for c in cols:
            if c in non_feature_structural:
                continue
            nunq = int(df[c].nunique(dropna=True))
            is_str_or_cat = not pd.api.types.is_numeric_dtype(df[c])
            cl = c.lower()
            if any(ak in cl for ak in ("age", "day", "hour", "time", "temp")):
                continue
            name_cue = any(
                kw in cl
                for kw in ("group", "class", "species", "cultivar", "variety", "type", "category", "treatment", "cohort", "label")
            )
            is_int_class = (cl in class_code_names) and _is_consecutive_class_code(df[c]) and not unit_map.get(c)
            if 2 <= nunq <= min(12, max(2, len(df) // 2)):
                if is_str_or_cat or name_cue or is_int_class:
                    score = (25 if is_str_or_cat else 0) + (20 if name_cue else 0) + (18 if is_int_class else 0) - nunq
                    cat_candidates.append((score, c))
        if cat_candidates:
            cat_candidates.sort(reverse=True)
            group_col = cat_candidates[0][1]
            if target_col == group_col:
                target_col = None
        elif not target_col and len(cols) >= 3:
            non_id = [c for c in cols if c not in non_feature_structural]
            if non_id:
                for edge_c in (non_id[0], non_id[-1]):
                    if _is_consecutive_class_code(df[edge_c]) and not unit_map.get(edge_c):
                        group_col = edge_c
                        break

    stage2_eligible_cols = [c for c in cols if c not in non_feature_structural and c != group_col]
    numeric_cols = [
        c
        for c in stage2_eligible_cols
        if pd.api.types.is_numeric_dtype(df[c]) or int(df[c].notna().sum()) == 0
    ]

    if not target_col and forced_task_type not in {"grouped", "descriptive"}:
        scored_targets: list[tuple[int, str]] = []
        task_lower = (task_md or "").lower()
        for c in numeric_cols:
            if int(df[c].notna().sum()) == 0:
                continue
            cl = c.lower()
            if any(ak in cl for ak in ("age", "cement", "slag", "ash", "water", "plasticizer", "aggregate")) and "strength" not in cl:
                continue
            sc = 0
            if hint_map.get(c) in {"target", "outcome", "response", "dependent"}:
                sc += 100
            if "compressive_strength" in cl or "csmpa" in cl:
                sc += 90
            elif "strength" in cl:
                sc += 80
            elif any(kw in cl for kw in ("yield", "outcome", "response")):
                sc += 65
            elif any(kw in cl for kw in ("target", "score", "price")):
                sc += 50
            if sc > 0 and cl in task_lower:
                sc += 10
            if sc > 0:
                scored_targets.append((sc, c))
        if scored_targets and (not group_col or forced_task_type == "regression"):
            scored_targets.sort(reverse=True)
            target_col = scored_targets[0][1]
        elif not group_col and len([c for c in numeric_cols if int(df[c].notna().sum()) > 0]) >= 2:
            valid_num_c = [c for c in numeric_cols if int(df[c].notna().sum()) > 0]
            target_col = valid_num_c[-1]

    if forced_task_type == "grouped" and not plan.get("target_column"):
        target_col = None
    elif forced_task_type == "regression" and not plan.get("group_column"):
        group_col = None
    elif forced_task_type == "descriptive":
        group_col = None
        target_col = None

    strata_col: str | None = plan.get("strata_column") if plan.get("strata_column") in numeric_cols else None
    if not strata_col and target_col:
        for c in numeric_cols:
            if c == target_col or int(df[c].notna().sum()) == 0:
                continue
            cl = c.lower()
            nunq = int(df[c].nunique(dropna=True))
            if any(ak in cl for ak in ("age", "curing", "days", "day")) and 3 <= nunq <= 30:
                strata_col = c
                break

    # Explicit 4-grain signatures: replicate signature excludes IDs, FKs, cluster IDs, and auxiliary metadata!
    explicit_rep_sig = [c for c in plan.get("replicate_signature_columns", []) if c in cols]
    if explicit_rep_sig:
        rep_sig_cols = explicit_rep_sig
    else:
        rep_sig_cols = [c for c in cols if c not in non_feature_structural and int(df[c].notna().sum()) > 0]

    explicit_pred_sig = [c for c in plan.get("predictor_signature_columns", []) if c in cols]
    if explicit_pred_sig:
        pred_sig_cols = explicit_pred_sig
    else:
        pred_sig_cols = [c for c in rep_sig_cols if c != group_col and c != target_col]

    return {
        "task_type": forced_task_type or ("grouped" if group_col else ("regression" if target_col else "descriptive")),
        "id_columns": id_cols,
        "cluster_columns": cluster_cols,
        "auxiliary_metadata_columns": aux_meta_cols,
        "excluded_fk_columns": excluded_fk_cols,
        "group_column": group_col,
        "target_column": target_col,
        "strata_column": strata_col,
        "numeric_features": numeric_cols,
        "stage2_eligible_columns": stage2_eligible_cols,
        "replicate_signature_columns": rep_sig_cols,
        "predictor_signature_columns": pred_sig_cols,
    }


def _col_dist_snapshot(s: pd.Series) -> dict[str, Any]:
    valid = pd.to_numeric(s, errors="coerce").dropna()
    valid = valid[np.isfinite(valid)]
    if len(valid) == 0:
        return {"n": 0, "missing_n": int(s.isna().sum()), "mean": None, "sd": None, "median": None, "iqr": None}
    q25, q75 = np.percentile(valid.to_numpy(dtype=float), [25, 75])
    return {
        "n": int(len(valid)),
        "missing_n": int(s.isna().sum()),
        "mean": float(valid.mean()),
        "sd": float(valid.std(ddof=1)) if len(valid) > 1 else 0.0,
        "median": float(valid.median()),
        "iqr": float(q75 - q25),
    }


def _compute_duplicate_grain_analysis(
    df: pd.DataFrame,
    roles: dict[str, Any],
    all_null_cols: list[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute UNCAPPED full-observation duplicate clusters & same-predictor conflicts (returning summary + full sidecar)."""
    id_cols = roles.get("id_columns", [])
    cluster_cols = roles.get("cluster_columns", [])
    excl_fks = roles.get("excluded_fk_columns", [])
    aux_cols = roles.get("auxiliary_metadata_columns", [])
    group_col = roles.get("group_column")
    target_col = roles.get("target_column")

    obs_cols = [c for c in roles.get("replicate_signature_columns", []) if c in df.columns and c not in all_null_cols]
    pred_only_cols = [c for c in roles.get("predictor_signature_columns", []) if c in df.columns and c not in all_null_cols]
    outcome_col = group_col or target_col

    all_clusters: list[dict[str, Any]] = []
    affected_groups: dict[str, int] = {}
    excess_obs_rows = 0
    member_obs_rows = 0

    if obs_cols and len(df) > 0:
        dup_all_mask = df.duplicated(subset=obs_cols, keep=False)
        if bool(dup_all_mask.any()):
            dup_sub = df.loc[dup_all_mask].copy()
            for cid_idx, (_, grp_df) in enumerate(dup_sub.groupby(obs_cols, dropna=False, sort=False), start=1):
                if len(grp_df) < 2:
                    continue
                mult = int(len(grp_df))
                exc = mult - 1
                excess_obs_rows += exc
                member_obs_rows += mult
                rows_0 = [int(x) for x in grp_df["_orig_row_index"].tolist()]
                rows_1 = [x + 1 for x in rows_0]
                src_lns = (
                    [int(x) for x in grp_df["_source_line_1based"].tolist()]
                    if "_source_line_1based" in grp_df.columns
                    else rows_1
                )
                rec_ids = (
                    [str(grp_df.iloc[i][id_cols[0]]) for i in range(mult)]
                    if id_cols and id_cols[0] in grp_df.columns
                    else []
                )
                out_val = str(grp_df.iloc[0][outcome_col]) if outcome_col and outcome_col in grp_df.columns else None
                if group_col and group_col in grp_df.columns:
                    gv = str(grp_df.iloc[0][group_col])
                    affected_groups[gv] = affected_groups.get(gv, 0) + exc
                all_clusters.append(
                    {
                        "cluster_id": f"dup_cluster_{cid_idx:03d}",
                        "multiplicity": mult,
                        "excess_rows": exc,
                        "row_numbers_1based": rows_1,
                        "source_lines_1based": src_lns,
                        "orig_row_indices_0based": rows_0,
                        "record_ids": rec_ids,
                        "outcome_or_group": out_val,
                    }
                )

    all_pred_conflicts: list[dict[str, Any]] = []
    same_pred_conflict_rows = 0
    if pred_only_cols and outcome_col and outcome_col in df.columns and len(df) > 0:
        pred_dup_mask = df.duplicated(subset=pred_only_cols, keep=False)
        if bool(pred_dup_mask.any()):
            psub = df.loc[pred_dup_mask]
            for _, pgrp in psub.groupby(pred_only_cols, dropna=False, sort=False):
                if len(pgrp) >= 2 and int(pgrp[outcome_col].nunique(dropna=False)) > 1:
                    same_pred_conflict_rows += int(len(pgrp))
                    all_pred_conflicts.append(
                        {
                            "row_numbers_1based": [int(x) + 1 for x in pgrp["_orig_row_index"].tolist()],
                            "source_lines_1based": (
                                [int(x) for x in pgrp["_source_line_1based"].tolist()]
                                if "_source_line_1based" in pgrp.columns
                                else [int(x) + 1 for x in pgrp["_orig_row_index"].tolist()]
                            ),
                            "record_ids": (
                                [str(v) for v in pgrp[id_cols[0]].tolist()]
                                if id_cols and id_cols[0] in pgrp.columns
                                else []
                            ),
                            "distinct_outcomes": [sanitize_json_value(v) for v in pgrp[outcome_col].tolist()],
                        }
                    )

    summary = {
        "signature_columns_used": obs_cols,
        "predictor_signature_columns": pred_only_cols,
        "surrogate_id_columns_excluded": id_cols,
        "dependence_cluster_columns_excluded": cluster_cols,
        "lookup_fk_columns_excluded": excl_fks,
        "auxiliary_metadata_columns_excluded": aux_cols,
        "first_row_convention": "1-based index into Stage 1 ingested table (row_number_1based = orig_row_index_0based + 1)",
        "exact_observation_clusters": len(all_clusters),
        "exact_observation_member_rows": member_obs_rows,
        "exact_observation_excess_rows": excess_obs_rows,
        "affected_group_excess_counts": affected_groups,
        "clusters_preview_truncated": len(all_clusters) > 60,
        "clusters": all_clusters[:60],
        "full_membership_sidecar": "duplicate_clusters_full.json",
        "same_predictor_outcome_disagreements": {
            "predictor_columns": pred_only_cols,
            "outcome_column": outcome_col,
            "conflict_clusters": len(all_pred_conflicts),
            "conflict_member_rows": same_pred_conflict_rows,
            "samples_preview_truncated": len(all_pred_conflicts) > 25,
            "samples": all_pred_conflicts[:25],
        },
    }
    full_sidecar = {
        "signature_columns_used": obs_cols,
        "predictor_signature_columns": pred_only_cols,
        "exact_observation_clusters_count": len(all_clusters),
        "exact_observation_excess_rows": excess_obs_rows,
        "exact_observation_clusters": all_clusters,
        "same_predictor_conflict_clusters_count": len(all_pred_conflicts),
        "same_predictor_conflicts": all_pred_conflicts,
    }
    return summary, full_sidecar


def run_stage2_clean_audit(
    case_path: Path | None,
    work_dir: Path,
    plan: dict[str, Any],
) -> dict[str, Any]:
    s1_dir = work_dir / "stage1"
    s2_dir = work_dir / "stage2"
    s2_dir.mkdir(parents=True, exist_ok=True)

    # STRICT IMMUTABILITY: read Stage 1 metadata & CSV, NEVER write back into s1_dir!
    s1_meta = json.loads((s1_dir / "stage1_field_alignment.json").read_text(encoding="utf-8"))
    df = read_typed_stage_csv(s1_dir / "aligned_raw_snapshot.csv", s1_meta.get("field_mappings", []))

    spec = inspect_case_contract(case_path)
    roles = _infer_column_roles(df, s1_meta.get("field_mappings", []), plan, spec["case_data"], task_md=spec.get("task_md", ""))

    # Persist cleaned dtype overrides in Stage 2 ledger instead of mutating Stage 1!
    cleaned_dtype_overrides: dict[str, str] = {}
    for idc in roles.get("id_columns", []) + roles.get("cluster_columns", []):
        if idc in df.columns:
            cleaned_dtype_overrides[idc] = "string"
    gcol = roles.get("group_column")
    if gcol and gcol in df.columns:
        df[gcol] = df[gcol].map(lambda v: np.nan if pd.isna(v) else clean_group_label_str(v))
        cleaned_dtype_overrides[gcol] = "categorical"
    for nc in roles.get("numeric_features", []):
        if nc in df.columns:
            cleaned_dtype_overrides[nc] = "float64"

    raw_n = int(len(df))
    df = df.copy()
    df["_orig_row_index"] = np.arange(raw_n, dtype=int)
    if "_source_line_1based" not in df.columns:
        df["_source_line_1based"] = np.arange(1, raw_n + 1, dtype=int)

    before_dists = {c: _col_dist_snapshot(df[c]) for c in roles["numeric_features"] if c in df.columns}

    steps: list[dict[str, Any]] = []
    dropped_audit_dfs: list[pd.DataFrame] = []
    retained_flag_reasons: dict[int, list[str]] = collections.defaultdict(list)
    retained_flag_cells: dict[int, list[str]] = collections.defaultdict(list)
    exceptions: list[dict[str, Any]] = []

    data_cols = [c for c in df.columns if not str(c).startswith("_")]
    all_null_cols = [c for c in data_cols if len(df) > 0 and int(df[c].notna().sum()) == 0]
    if all_null_cols:
        exceptions.append(
            {
                "stage": "clean_audit",
                "code": "ALL_NULL_COLUMNS_DETECTED",
                "severity": "warning",
                "detail": f"Column(s) contain 100% missing values and will be excluded from inferential math: {all_null_cols}",
            }
        )

    domain_bounds: dict[str, dict[str, Any]] = {}
    for fmap in s1_meta.get("field_mappings", []):
        cn = fmap["canonical_name"]
        if fmap.get("min_valid") is not None or fmap.get("max_valid") is not None:
            domain_bounds[cn] = {"min": fmap.get("min_valid"), "max": fmap.get("max_valid")}
    if isinstance(plan.get("domain_bounds"), dict):
        for cn, bspec in plan["domain_bounds"].items():
            if isinstance(bspec, dict):
                domain_bounds[cn] = {"min": bspec.get("min"), "max": bspec.get("max")}

    # Step 1: Drop completely empty analytical rows
    n0 = int(len(df))
    if data_cols and n0 > 0:
        empty_mask = df[data_cols].isna().all(axis=1)
        if bool(empty_mask.any()):
            dropped_df = df.loc[empty_mask].copy()
            dropped_df["_audit_action"] = "dropped"
            dropped_df["_audit_reason"] = "completely_empty_row"
            dropped_df["_flagged_columns"] = ""
            dropped_audit_dfs.append(dropped_df)
            df = df.loc[~empty_mask].copy()
    n1 = int(len(df))
    steps.append(
        {"step_id": "2.1_empty_rows", "rule": "Drop rows where 100% of data columns are NULL/NaN.", "before_n": n0, "dropped_n": n0 - n1, "after_n": n1}
    )

    # Step 2: Observation Primary-Key duplicate audit (cluster_columns are excluded from PK dedup!)
    id_cols = roles["id_columns"]
    n_before_pk = int(len(df))
    pk_conflicts_n = 0
    if id_cols and n_before_pk > 0:
        valid_pk_mask = df[id_cols].notna().all(axis=1)
        dup_pk_all = valid_pk_mask & df.duplicated(subset=id_cols, keep=False)
        if bool(dup_pk_all.any()):
            exact_dup_mask = valid_pk_mask & df.duplicated(subset=data_cols, keep="first")
            if bool(exact_dup_mask.any()):
                d_exact = df.loc[exact_dup_mask].copy()
                d_exact["_audit_action"] = "dropped"
                d_exact["_audit_reason"] = "duplicate_primary_key_exact"
                d_exact["_flagged_columns"] = ",".join(id_cols)
                dropped_audit_dfs.append(d_exact)
                df = df.loc[~exact_dup_mask].copy()

            rem_valid_pk = df[id_cols].notna().all(axis=1)
            if bool((rem_valid_pk & df.duplicated(subset=id_cols, keep=False)).any()):
                dom_ok = pd.Series(True, index=df.index)
                for cn, bspec in domain_bounds.items():
                    if cn in df.columns and pd.api.types.is_numeric_dtype(df[cn]):
                        if bspec.get("min") is not None:
                            dom_ok = dom_ok & (~(df[cn].notna() & (df[cn] < float(bspec["min"]))))
                        if bspec.get("max") is not None:
                            dom_ok = dom_ok & (~(df[cn].notna() & (df[cn] > float(bspec["max"]))))
                df["_pk_rank_valid"] = dom_ok.astype(int)
                df["_pk_rank_nonnull"] = df[data_cols].notna().sum(axis=1)
                df = df.sort_values(
                    by=["_pk_rank_valid", "_pk_rank_nonnull", "_orig_row_index"],
                    ascending=[False, False, True],
                    kind="mergesort",
                )
                rem_valid_pk = df[id_cols].notna().all(axis=1)
                conflict_dup_mask = rem_valid_pk & df.duplicated(subset=id_cols, keep="first")
                pk_conflicts_n = int(conflict_dup_mask.sum())
                d_conf = df.loc[conflict_dup_mask].drop(columns=["_pk_rank_valid", "_pk_rank_nonnull"]).copy()
                d_conf["_audit_action"] = "dropped"
                d_conf["_audit_reason"] = "duplicate_primary_key_value_conflict"
                d_conf["_flagged_columns"] = ",".join(id_cols)
                dropped_audit_dfs.append(d_conf)
                df = df.loc[~conflict_dup_mask].drop(columns=["_pk_rank_valid", "_pk_rank_nonnull"]).sort_values(
                    by="_orig_row_index", kind="mergesort"
                )
                exceptions.append(
                    {
                        "stage": "clean_audit",
                        "code": "PRIMARY_KEY_VALUE_CONFLICT",
                        "severity": "warning",
                        "detail": f"Detected {pk_conflicts_n} conflicting duplicate PK record(s) on {id_cols}; retained highest-validity earliest record.",
                    }
                )
    n_after_pk = int(len(df))
    steps.append(
        {
            "step_id": "2.2_primary_key_dedup",
            "rule": f"Deduplicate observation primary key columns {id_cols or 'none'} (preserving cluster columns {roles['cluster_columns'] or 'none'}).",
            "before_n": n_before_pk,
            "dropped_n": n_before_pk - n_after_pk,
            "after_n": n_after_pk,
            "pk_conflicts_n": pk_conflicts_n,
        }
    )

    # Step 3: Full-observation replicate & predictor-conflict grain audit (excluding surrogate IDs, cluster IDs, FKs & metadata!)
    dup_grain, dup_full_sidecar = _compute_duplicate_grain_analysis(df, roles, all_null_cols)
    feature_check_cols = dup_grain["signature_columns_used"]
    dedup_policy = str(plan.get("dedup_policy", "retain_replicates_and_flag"))
    n_before_feat = int(len(df))
    flagged_feature_dups_n = 0
    if feature_check_cols and n_before_feat > 0:
        feat_dup_mask = df.duplicated(subset=feature_check_cols, keep="first")
        flagged_feature_dups_n = int(feat_dup_mask.sum())
        df["_is_feature_duplicate"] = feat_dup_mask.astype(bool)
        if flagged_feature_dups_n > 0:
            if dedup_policy == "drop_exact_feature_duplicates":
                d_fdup = df.loc[feat_dup_mask].copy()
                d_fdup["_audit_action"] = "dropped"
                d_fdup["_audit_reason"] = "exact_feature_duplicate_dropped_per_policy"
                d_fdup["_flagged_columns"] = ",".join(feature_check_cols)
                dropped_audit_dfs.append(d_fdup)
                df = df.loc[~feat_dup_mask].copy()
            else:
                for orig_i in df.loc[feat_dup_mask, "_orig_row_index"].tolist():
                    retained_flag_reasons[int(orig_i)].append("feature_identical_replicate")
                exceptions.append(
                    {
                        "stage": "clean_audit",
                        "code": "FEATURE_IDENTICAL_REPLICATES_RETAINED",
                        "severity": "info",
                        "detail": (
                            f"Retained {flagged_feature_dups_n} excess feature-identical row(s) across "
                            f"{dup_grain['exact_observation_clusters']} cluster(s) ({dup_grain['exact_observation_member_rows']} member rows; "
                            f"policy='{dedup_policy}'). Full sensitivity audit scheduled in Stage 3."
                        ),
                    }
                )
    else:
        df["_is_feature_duplicate"] = False
    n_after_feat = int(len(df))
    steps.append(
        {
            "step_id": "2.3_feature_replicate_policy",
            "rule": (
                f"Feature-identical observation policy: {dedup_policy} "
                f"(clusters={dup_grain['exact_observation_clusters']}, excess_rows={flagged_feature_dups_n})."
            ),
            "before_n": n_before_feat,
            "dropped_n": n_before_feat - n_after_feat,
            "after_n": n_after_feat,
            "flagged_replicates_n": flagged_feature_dups_n,
        }
    )

    # Step 4: Hard physical / domain-bound validation (recording BOTH `drop` and `flag_only` in flagged_or_dropped_rows.csv!)
    domain_policy = str(plan.get("domain_violation_policy", "drop"))
    n_before_dom = int(len(df))
    dom_violations_detail: list[dict[str, Any]] = []
    df["_has_domain_violation"] = False
    if domain_bounds and n_before_dom > 0:
        bad_dom_mask = pd.Series(False, index=df.index)
        per_row_dom_cols: dict[int, list[str]] = collections.defaultdict(list)
        for cn, bspec in domain_bounds.items():
            if cn not in df.columns or not pd.api.types.is_numeric_dtype(df[cn]):
                continue
            col_s = df[cn]
            c_bad = pd.Series(False, index=df.index)
            if bspec.get("min") is not None:
                c_bad = c_bad | (col_s.notna() & (col_s < float(bspec["min"])))
            if bspec.get("max") is not None:
                c_bad = c_bad | (col_s.notna() & (col_s > float(bspec["max"])))
            if bool(c_bad.any()):
                dom_violations_detail.append({"column": cn, "bounds": bspec, "violating_rows": int(c_bad.sum())})
                bad_dom_mask = bad_dom_mask | c_bad
                for orig_i in df.loc[c_bad, "_orig_row_index"].tolist():
                    per_row_dom_cols[int(orig_i)].append(cn)

        if bool(bad_dom_mask.any()):
            exceptions.append(
                {
                    "stage": "clean_audit",
                    "code": "DOMAIN_BOUND_VIOLATION",
                    "severity": "warning",
                    "detail": f"Domain-bound violations detected (policy='{domain_policy}'): {dom_violations_detail}",
                }
            )
            if domain_policy == "drop":
                d_dom = df.loc[bad_dom_mask].copy()
                d_dom["_audit_action"] = "dropped"
                d_dom["_audit_reason"] = "domain_bound_violation"
                d_dom["_flagged_columns"] = d_dom["_orig_row_index"].map(lambda oi: ",".join(per_row_dom_cols.get(int(oi), [])))
                dropped_audit_dfs.append(d_dom)
                df = df.loc[~bad_dom_mask].copy()
            else:
                df.loc[bad_dom_mask, "_has_domain_violation"] = True
                for orig_i in df.loc[bad_dom_mask, "_orig_row_index"].tolist():
                    oi = int(orig_i)
                    retained_flag_reasons[oi].append("domain_bound_violation_flag_only")
                    retained_flag_cells[oi].extend(per_row_dom_cols.get(oi, []))

    n_after_dom = int(len(df))
    steps.append(
        {
            "step_id": "2.4_domain_bounds",
            "rule": f"Validate declared domain bounds (policy='{domain_policy}', columns_checked={len(domain_bounds)}).",
            "before_n": n_before_dom,
            "dropped_n": n_before_dom - n_after_dom,
            "after_n": n_after_dom,
            "violations": dom_violations_detail,
        }
    )

    # Step 5: Missing value policy
    missing_policy = str(plan.get("missing_policy", "drop_required_and_excessive"))
    max_missing_frac = float(plan.get("max_row_missing_fraction", 0.5))
    n_before_miss = int(len(df))
    imputed_cells: dict[str, int] = {}

    if n_before_miss > 0:
        req_cols: list[str] = []
        declared_required = plan.get("required_columns", [])
        if not isinstance(declared_required, list) or any(c not in data_cols for c in declared_required):
            raise ValueError(f"required_columns must list existing canonical columns. Available: {data_cols}")
        req_cols.extend(declared_required)
        if roles["group_column"] and roles["group_column"] in df.columns:
            req_cols.append(roles["group_column"])
        if roles["target_column"] and roles["target_column"] in df.columns:
            req_cols.append(roles["target_column"])

        active_non_null_cols = [
            c
            for c in data_cols
            if c not in all_null_cols
            and c not in id_cols
            and c not in roles.get("cluster_columns", [])
            and c not in roles.get("excluded_fk_columns", [])
        ]
        check_cols_any = list(dict.fromkeys(req_cols + active_non_null_cols))

        if missing_policy == "drop_any_missing" and check_cols_any:
            drop_m = df[check_cols_any].isna().any(axis=1)
        else:
            drop_m = pd.Series(False, index=df.index)
            if req_cols:
                drop_m = drop_m | df[req_cols].isna().any(axis=1)
            if active_non_null_cols:
                row_miss_frac = df[active_non_null_cols].isna().mean(axis=1)
                drop_m = drop_m | (row_miss_frac > max_missing_frac)

        if bool(drop_m.any()):
            d_miss = df.loc[drop_m].copy()
            d_miss["_audit_action"] = "dropped"
            d_miss["_audit_reason"] = f"missing_value_policy_{missing_policy}"
            d_miss["_flagged_columns"] = d_miss[check_cols_any].apply(
                lambda r: ",".join([col_k for col_k in check_cols_any if pd.isna(r[col_k])]), axis=1
            )
            dropped_audit_dfs.append(d_miss)
            df = df.loc[~drop_m].copy()
            exceptions.append(
                {
                    "stage": "clean_audit",
                    "code": "MISSING_ROWS_DROPPED",
                    "severity": "info",
                    "detail": f"Dropped {int(drop_m.sum())} row(s) under missing_policy='{missing_policy}'.",
                }
            )

        if missing_policy == "median_impute_with_flag" and len(df) > 0:
            for nc in roles["numeric_features"]:
                if nc in df.columns and nc not in all_null_cols:
                    na_m = df[nc].isna()
                    cnt = int(na_m.sum())
                    valid_donors = pd.to_numeric(df[nc], errors="coerce").dropna()
                    if cnt > 0 and len(valid_donors) > 0:
                        med = float(valid_donors.median())
                        if math.isfinite(med):
                            df[f"_imputed_{nc}"] = na_m.astype(bool)
                            for orig_i in df.loc[na_m, "_orig_row_index"].tolist():
                                retained_flag_reasons[int(orig_i)].append("median_imputed")
                                retained_flag_cells[int(orig_i)].append(nc)
                            df.loc[na_m, nc] = med
                            imputed_cells[nc] = cnt

    n_after_miss = int(len(df))
    steps.append(
        {
            "step_id": "2.5_missing_value_handling",
            "rule": f"Missing policy='{missing_policy}' (max_row_missing_fraction={max_missing_frac}, required_columns={plan.get('required_columns', [])}).",
            "before_n": n_before_miss,
            "dropped_n": n_before_miss - n_after_miss,
            "after_n": n_after_miss,
            "imputed_cells": imputed_cells,
        }
    )

    # Step 6: Statistical outlier detection (recording BOTH 1.5xIQR AND MAD>3.5-only flags in flagged_or_dropped_rows.csv!)
    outlier_policy = str(plan.get("outlier_policy", "flag_and_retain"))
    n_before_out = int(len(df))
    outlier_summary: dict[str, Any] = {}
    any_iqr_outlier = pd.Series(False, index=df.index)
    any_mad_outlier = pd.Series(False, index=df.index)
    per_row_iqr_cols: dict[int, list[str]] = collections.defaultdict(list)
    per_row_mad_cols: dict[int, list[str]] = collections.defaultdict(list)

    for nc in roles["numeric_features"]:
        if nc not in df.columns or nc in all_null_cols:
            continue
        s_num = pd.to_numeric(df[nc], errors="coerce")
        valid = s_num.dropna()
        valid = valid[np.isfinite(valid)]
        if len(valid) < 4:
            outlier_summary[nc] = {"iqr_outlier_n": 0, "post_clean_iqr_outlier_n": 0, "mad_outlier_n": 0, "note": "n<4"}
            continue
        arr = valid.to_numpy(dtype=float)
        q25, q75 = np.percentile(arr, [25, 75])
        iqr = float(q75 - q25)
        low_fence = float(q25 - 1.5 * iqr)
        high_fence = float(q75 + 1.5 * iqr)
        iqr_mask = s_num.notna() & ((s_num < low_fence) | (s_num > high_fence)) if iqr > 0 else pd.Series(False, index=df.index)

        med = float(np.median(arr))
        mad = float(np.median(np.abs(arr - med)))
        if mad > 0:
            mod_z = (s_num - med).abs() / (1.4826 * mad)
            mad_mask = s_num.notna() & (mod_z > 3.5)
        else:
            mad_mask = pd.Series(False, index=df.index)

        for orig_i in df.loc[iqr_mask, "_orig_row_index"].tolist():
            per_row_iqr_cols[int(orig_i)].append(nc)
        for orig_i in df.loc[mad_mask, "_orig_row_index"].tolist():
            per_row_mad_cols[int(orig_i)].append(nc)

        any_iqr_outlier = any_iqr_outlier | iqr_mask
        any_mad_outlier = any_mad_outlier | mad_mask
        outlier_summary[nc] = {
            "iqr_low_fence": low_fence,
            "iqr_high_fence": high_fence,
            "iqr_zero_spread": iqr == 0.0,
            "iqr_outlier_n": int(iqr_mask.sum()),
            "post_clean_iqr_outlier_n": 0 if outlier_policy == "drop_iqr" else int(iqr_mask.sum()),
            "mad_outlier_n": int(mad_mask.sum()),
        }

    df["_has_iqr_outlier"] = any_iqr_outlier.astype(bool)
    df["_has_mad_outlier"] = any_mad_outlier.astype(bool)
    flagged_iqr_rows_n = int(any_iqr_outlier.sum())
    flagged_mad_rows_n = int(any_mad_outlier.sum())

    if flagged_iqr_rows_n > 0 and outlier_policy == "drop_iqr":
        d_out = df.loc[any_iqr_outlier].copy()
        d_out["_audit_action"] = "dropped"
        d_out["_audit_reason"] = "tukey_1.5_iqr_outlier_dropped"
        d_out["_flagged_columns"] = d_out["_orig_row_index"].map(lambda oi: ",".join(per_row_iqr_cols.get(int(oi), [])))
        dropped_audit_dfs.append(d_out)
        df = df.loc[~any_iqr_outlier].copy()
        df["_has_iqr_outlier"] = False
    else:
        for orig_i in df.loc[any_iqr_outlier, "_orig_row_index"].tolist():
            oi = int(orig_i)
            retained_flag_reasons[oi].append("tukey_1.5_iqr_statistical_tail")
            retained_flag_cells[oi].extend(per_row_iqr_cols.get(oi, []))

    # Record MAD > 3.5 flags on surviving rows (including MAD-only points where IQR was wide!)
    surviving_mad_mask = df["_has_mad_outlier"].astype(bool)
    for orig_i in df.loc[surviving_mad_mask, "_orig_row_index"].tolist():
        oi = int(orig_i)
        retained_flag_reasons[oi].append("robust_mad_gt_3.5_statistical_tail")
        retained_flag_cells[oi].extend(per_row_mad_cols.get(oi, []))

    n_after_out = int(len(df))
    steps.append(
        {
            "step_id": "2.6_outlier_audit",
            "rule": f"Tukey 1.5xIQR & MAD>3.5 outlier detection (policy='{outlier_policy}', iqr_rows={flagged_iqr_rows_n}, mad_rows={flagged_mad_rows_n}).",
            "before_n": n_before_out,
            "dropped_n": n_before_out - n_after_out,
            "after_n": n_after_out,
            "flagged_iqr_rows_n": flagged_iqr_rows_n,
            "flagged_mad_rows_n": flagged_mad_rows_n,
        }
    )

    cleaned_n = int(len(df))
    total_dropped = raw_n - cleaned_n

    # Also compute analytical-cohort duplicate summary after all cleaning drops
    post_clean_dup_grain, post_clean_dup_full = _compute_duplicate_grain_analysis(df, roles, all_null_cols)
    dup_grain["post_clean_analytical_cohort_clusters"] = post_clean_dup_grain["exact_observation_clusters"]
    dup_grain["post_clean_analytical_cohort_excess_rows"] = post_clean_dup_grain["exact_observation_excess_rows"]
    dup_full_sidecar["post_clean_analytical_cohort"] = post_clean_dup_full

    after_dists = {c: _col_dist_snapshot(df[c]) for c in roles["numeric_features"] if c in df.columns}
    dist_shifts: dict[str, Any] = {}
    for c in before_dists:
        b, a = before_dists[c], after_dists[c]
        mean_delta = (a["mean"] - b["mean"]) if (a["mean"] is not None and b["mean"] is not None) else None
        med_delta = (a["median"] - b["median"]) if (a["median"] is not None and b["median"] is not None) else None
        dist_shifts[c] = {"before": b, "after": a, "mean_delta": mean_delta, "median_delta": med_delta}

    cleaned_csv = s2_dir / "cleaned_data.csv"
    df.to_csv(cleaned_csv, index=False, encoding="utf-8")

    # Assemble consolidated `flagged_or_dropped_rows.csv` covering ALL dropped rows AND ALL retained flagged rows!
    audit_frames: list[pd.DataFrame] = list(dropped_audit_dfs)
    surviving_flagged_ois = sorted(set(retained_flag_reasons.keys()) & set(int(x) for x in df["_orig_row_index"].tolist()))
    if surviving_flagged_ois:
        f_sub = df.loc[df["_orig_row_index"].isin(surviving_flagged_ois)].copy()
        f_sub["_audit_action"] = "retained_flagged"
        f_sub["_audit_reason"] = f_sub["_orig_row_index"].map(
            lambda oi: ";".join(dict.fromkeys(retained_flag_reasons[int(oi)]))
        )
        f_sub["_flagged_columns"] = f_sub["_orig_row_index"].map(
            lambda oi: ",".join(dict.fromkeys(retained_flag_cells.get(int(oi), [])))
        )
        audit_frames.append(f_sub)

    audit_csv = s2_dir / "flagged_or_dropped_rows.csv"
    if audit_frames:
        all_aud = pd.concat(audit_frames, ignore_index=True).sort_values(by="_orig_row_index", kind="mergesort")
        all_aud.to_csv(audit_csv, index=False, encoding="utf-8")
    else:
        pd.DataFrame(columns=list(df.columns) + ["_audit_action", "_audit_reason", "_flagged_columns"]).to_csv(
            audit_csv, index=False, encoding="utf-8"
        )

    dup_full_path = s2_dir / "duplicate_clusters_full.json"
    atomic_write_json(dup_full_path, sanitize_json_value(dup_full_sidecar))

    ledger_doc = {
        "stage": "clean_audit",
        "timestamp": utc_now_iso(),
        "roles_inferred": roles,
        "cleaned_dtype_overrides": cleaned_dtype_overrides,
        "all_null_columns": all_null_cols,
        "raw_row_count": raw_n,
        "total_dropped_n": total_dropped,
        "cleaned_row_count": cleaned_n,
        "steps": steps,
        "duplicate_grain_analysis": dup_grain,
        "outlier_summary": outlier_summary,
        "distribution_shifts": dist_shifts,
        "exceptions": exceptions,
    }
    ledger_path = s2_dir / "stage2_cleaning_ledger.json"
    atomic_write_json(ledger_path, sanitize_json_value(ledger_doc))

    return {
        "artifacts": [cleaned_csv, audit_csv, dup_full_path, ledger_path],
        "summary": {
            "raw_row_count": raw_n,
            "total_dropped_n": total_dropped,
            "cleaned_row_count": cleaned_n,
            "exact_observation_duplicate_clusters": dup_grain["exact_observation_clusters"],
            "flagged_replicates_n": flagged_feature_dups_n,
            "flagged_iqr_rows_n": flagged_iqr_rows_n,
            "flagged_mad_rows_n": flagged_mad_rows_n,
        },
    }


# ---------------------------------------------------------------------------
# Stage 5: Single-Source Report Backfill, Provenance Export & Unified Sealing
# ---------------------------------------------------------------------------


def run_stage5_report_verify(
    case_path: Path | None,
    work_dir: Path,
    output_dir: Path,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    spec = inspect_case_contract(case_path)

    s1_meta = json.loads((work_dir / "stage1" / "stage1_field_alignment.json").read_text(encoding="utf-8"))
    s1_sql = json.loads((work_dir / "stage1" / "sql_execution_log.json").read_text(encoding="utf-8"))
    s2_meta = json.loads((work_dir / "stage2" / "stage2_cleaning_ledger.json").read_text(encoding="utf-8"))
    s3_meta = json.loads((work_dir / "stage3" / "stage3_stats_results.json").read_text(encoding="utf-8"))
    cm_doc = json.loads((work_dir / "stage3" / "canonical_metrics.json").read_text(encoding="utf-8"))
    s4_meta = json.loads((work_dir / "stage4" / "plot_manifest.json").read_text(encoding="utf-8"))

    metrics = cm_doc.get("metrics", {})

    def m(mid: str) -> str:
        entry = metrics.get(mid)
        if not isinstance(entry, dict):
            raise KeyError(f"Attempted to backfill unregistered canonical metric_id: '{mid}'")
        return f"<!--m:{mid}-->{entry['formatted']}<!--/m-->"

    # Export ALL provenance & analytical artifacts under `/app/output/` (zero stranded work-only files!)
    out_raw_csv = output_dir / "aligned_raw_snapshot.csv"
    out_sql_json = output_dir / "sql_execution_log.json"
    out_clean_csv = output_dir / "cleaned_dataset.csv"
    out_flagged_csv = output_dir / "flagged_or_dropped_rows.csv"
    out_dup_full_json = output_dir / "duplicate_clusters_full.json"
    out_cm_json = output_dir / "canonical_metrics.json"
    out_reconcil_json = output_dir / "source_reconciliation.json"
    out_reconcil_disc_json = output_dir / "reconciliation_discrepancies.json"
    out_eff_plan_json = output_dir / "effective_analysis_plan.json"

    shutil.copyfile(work_dir / "stage1" / "aligned_raw_snapshot.csv", out_raw_csv)
    shutil.copyfile(work_dir / "stage1" / "sql_execution_log.json", out_sql_json)
    shutil.copyfile(work_dir / "stage2" / "cleaned_data.csv", out_clean_csv)
    shutil.copyfile(work_dir / "stage2" / "flagged_or_dropped_rows.csv", out_flagged_csv)
    shutil.copyfile(work_dir / "stage3" / "canonical_metrics.json", out_cm_json)

    if (work_dir / "stage2" / "duplicate_clusters_full.json").is_file():
        shutil.copyfile(work_dir / "stage2" / "duplicate_clusters_full.json", out_dup_full_json)
    else:
        atomic_write_json(out_dup_full_json, {"exact_observation_clusters": []})

    if (work_dir / "stage1" / "source_reconciliation.json").is_file():
        shutil.copyfile(work_dir / "stage1" / "source_reconciliation.json", out_reconcil_json)
    else:
        atomic_write_json(out_reconcil_json, {"companion_present": False})

    if (work_dir / "stage1" / "reconciliation_discrepancies.json").is_file():
        shutil.copyfile(work_dir / "stage1" / "reconciliation_discrepancies.json", out_reconcil_disc_json)
    else:
        atomic_write_json(out_reconcil_disc_json, {"companion_present": False, "total_discrepancies": 0, "discrepancies": []})

    atomic_write_json(
        out_eff_plan_json,
        sanitize_json_value(
            {
                "case_id": spec["case_id"],
                "requested_plan": plan or {},
                "resolved_roles": s3_meta.get("roles", {}),
                "cleaned_dtype_overrides": s2_meta.get("cleaned_dtype_overrides", {}),
                "cohort_descriptors": s3_meta.get("cohort_descriptors", {}),
            }
        ),
    )

    all_exceptions: list[dict[str, Any]] = []
    for doc in (s1_meta, s2_meta, s3_meta, s4_meta):
        for ex in doc.get("exceptions", []):
            if isinstance(ex, dict):
                all_exceptions.append(ex)

    has_error_exception = any(str(ex.get("severity", "")).lower() == "error" for ex in all_exceptions)
    group_comps = s3_meta.get("group_comparisons", [])
    ols_res = s3_meta.get("ols_regression")
    age_strata = s3_meta.get("age_strata_summary")
    z_prof_doc = s3_meta.get("standardized_profiles")
    wg_corrs = s3_meta.get("within_group_correlations")
    dup_grain = s2_meta.get("duplicate_grain_analysis", {})
    reconcil_doc = s1_meta.get("source_reconciliation", {"companion_present": False})
    primary_sql = str(s1_sql.get("primary_analytical_sql", "")).strip()
    cleaned_n = int(s2_meta["cleaned_row_count"])
    descriptives = s3_meta.get("descriptives", {})

    # Build structured Claim Manifest binding headline claims to exact metric IDs & pipeline_ledger JSON Pointers!
    claims_list: list[dict[str, Any]] = [
        {"claim_id": "row_raw_n", "metric_id": "row.raw_n", "evidence_pointer": "/stage2_cleaning_ledger/raw_row_count", "require_in_report": True},
        {"claim_id": "row_dropped_n", "metric_id": "row.dropped_n", "evidence_pointer": "/stage2_cleaning_ledger/total_dropped_n", "require_in_report": True},
        {"claim_id": "row_cleaned_n", "metric_id": "row.cleaned_n", "evidence_pointer": "/stage2_cleaning_ledger/cleaned_row_count", "require_in_report": True},
    ]

    if cleaned_n == 0 or not descriptives:
        exec_summary_plain = (
            f"Case '{spec['case_id']}' encountered blocking data limits: raw_n={s2_meta['raw_row_count']}, "
            f"cleaned_n={cleaned_n}, analyzable_numeric_features={len(descriptives)}. See anomaly disclosure."
        )
        exec_summary_md = (
            f"Case `{spec['case_id']}` ingested {m('row.raw_n')} raw row(s); after explicit cleaning rules, "
            f"{m('row.cleaned_n')} row(s) remained ({m('row.dropped_n')} dropped) with `{len(descriptives)}` "
            f"analyzable non-constant numeric feature(s). Inferential claims were safely withheld."
        )
    elif group_comps:
        top = group_comps[0]
        tf = top["feature"]
        ftok = top["metric_token"]
        sig_count = sum(1 for x in group_comps if x["adj_p_bh"] < 0.05)
        claims_list.extend(
            [
                {"claim_id": "top_group_valid_n", "metric_id": f"infer.{ftok}.valid_n", "evidence_pointer": "/stage3_statistics/group_comparisons/0/valid_n", "require_in_report": True},
                {"claim_id": "top_group_adj_p_bh", "metric_id": f"infer.{ftok}.adj_p_bh", "evidence_pointer": "/stage3_statistics/group_comparisons/0/adj_p_bh", "require_in_report": True},
                {"claim_id": "top_group_effect_size", "metric_id": f"infer.{ftok}.effect_size", "evidence_pointer": "/stage3_statistics/group_comparisons/0/effect_size", "require_in_report": True},
            ]
        )
        exec_summary_plain = (
            f"Analyzed {cleaned_n} cleaned records (from {s2_meta['raw_row_count']} raw; {s2_meta['total_dropped_n']} dropped; "
            f"{dup_grain.get('exact_observation_excess_rows', 0)} excess feature-identical replicate rows across "
            f"{dup_grain.get('exact_observation_clusters', 0)} cluster(s)) across '{top['group_column']}' ({top['k_groups']} groups: "
            f"{s3_meta.get('group_counts', {})}). For {tf}, the test uses N={top['valid_n']} "
            f"({top['included_group_counts']}); {cleaned_n-int(top['valid_n'])} retained rows are outside this test. {sig_count}/{len(group_comps)} features showed statistically significant group differences "
            f"(BH-FDR < 0.05); the smallest BH-adjusted p occurred on '{tf}' ({top['selected_test']} {top['stat_name']}={format_num(top['statistic'])}, "
            f"BH-p={format_pval(top['adj_p_bh'])}, {top['effect_size_name']}={format_num(top['effect_size'])})."
        )
        exec_summary_md = (
            f"From {m('row.raw_n')} raw ingested records, explicit rule-audited cleaning dropped {m('row.dropped_n')} "
            f"record(s) and retained {m('row.cleaned_n')} analytical records ({m('row.feature_replicate_excess_n')} excess "
            f"feature-identical replicate row(s) across {m('row.feature_replicate_clusters_n')} cluster(s)) across "
            f"`{top['group_column']}` ({top['k_groups']} groups). Across all **{len(group_comps)}** numeric feature(s), "
            f"**{sig_count}** remained significant after Benjamini-Hochberg FDR adjustment (`alpha=0.05`). The smallest "
            f"BH-adjusted $p$-value occurred on **`{tf}`** ({top['selected_test']}, `{top['stat_name']}` = {m(f'infer.{ftok}.stat')}, "
            f"BH-adjusted $p$ = {m(f'infer.{ftok}.adj_p_bh')}, `{top['effect_size_name']}` = {m(f'infer.{ftok}.effect_size')}, "
            f"$N$ = {m(f'infer.{ftok}.valid_n')})."
        )
    elif ols_res:
        tcol = ols_res["target"]
        claims_list.extend(
            [
                {"claim_id": "ols_complete_case_n", "metric_id": "reg.n", "evidence_pointer": "/stage3_statistics/ols_regression/n", "require_in_report": True},
                {"claim_id": "ols_r2", "metric_id": "reg.r2", "evidence_pointer": "/stage3_statistics/ols_regression/r2", "require_in_report": True},
                {"claim_id": "ols_in_sample_rmse", "metric_id": "reg.rmse", "evidence_pointer": "/stage3_statistics/ols_regression/in_sample_rmse", "require_in_report": True},
            ]
        )
        f_txt_plain = (
            f"classical F={format_num(ols_res['classical_f_stat'])} (p={format_pval(ols_res['classical_f_pval'])})"
            if ols_res.get("classical_f_stat") is not None
            else f"inference unavailable ({ols_res.get('inference_unavailable_reason')})"
        )
        f_txt_md = (
            f"classical omnibus $F$ = {m('reg.f_stat')} ($p$ = {m('reg.f_pval')})"
            if "reg.f_stat" in metrics
            else f"omnibus $F$ unavailable (`{ols_res.get('inference_unavailable_reason')}`)"
        )
        adj_r2_md = f", Adjusted $R^2$ = {m('reg.adj_r2')}" if "reg.adj_r2" in metrics else ""
        exec_summary_plain = (
            f"Analyzed {cleaned_n} cleaned records (from {s2_meta['raw_row_count']} raw; {s2_meta['total_dropped_n']} dropped; "
            f"{dup_grain.get('exact_observation_excess_rows', 0)} excess exact duplicate rows). Multivariable OLS regression for "
            f"'{tcol}' ({len(ols_res['predictors'])} predictors, complete-case N={ols_res['n']}) achieved R²={format_num(ols_res['r2'])}, "
            f"Adjusted R²={format_num(ols_res.get('adj_r2'))}, In-Sample RMSE={format_num(ols_res['in_sample_rmse'])}, {f_txt_plain}."
        )
        exec_summary_md = (
            f"From {m('row.raw_n')} raw ingested records, explicit rule-audited cleaning dropped {m('row.dropped_n')} "
            f"record(s) and retained {m('row.cleaned_n')} analytical records ({m('row.feature_replicate_excess_n')} excess "
            f"exact duplicate row(s) across {m('row.feature_replicate_clusters_n')} cluster(s)). Multivariable OLS regression "
            f"predicting **`{tcol}`** across all **{len(ols_res['predictors'])}** numeric predictor(s) (complete-case $N$ = {m('reg.n')}) achieved "
            f"$R^2$ = {m('reg.r2')}{adj_r2_md}, In-Sample RMSE = {m('reg.rmse')}, "
            f"{f_txt_md} (SE mode: `{ols_res['se_type_primary']}`)."
        )
    else:
        exec_summary_plain = (
            f"Completed descriptive and data-quality audit on {cleaned_n} cleaned records "
            f"(from {s2_meta['raw_row_count']} raw; {s2_meta['total_dropped_n']} dropped)."
        )
        exec_summary_md = (
            f"Completed audited ingestion and descriptive profiling on {m('row.cleaned_n')} cleaned records "
            f"(ingested {m('row.raw_n')} raw records; dropped {m('row.dropped_n')} via explicit cleaning rules)."
        )

    lines: list[str] = [
        f"# Scientific Multi-Step Data Analysis Report (`{spec['case_id']}`)",
        "",
        "## 1. Executive Summary & Evidence Index",
        "",
        exec_summary_md,
        "",
        "- **Exported Reproducible Deliverables (Relative Paths)**:",
        "  - Raw Aligned Snapshot: `[aligned_raw_snapshot.csv](aligned_raw_snapshot.csv)` | SQL Replay Log: `[sql_execution_log.json](sql_execution_log.json)`",
        "  - Cleaned Analytical Table: `[cleaned_dataset.csv](cleaned_dataset.csv)` | Row Audit: `[flagged_or_dropped_rows.csv](flagged_or_dropped_rows.csv)`",
        "  - Reconciliation & Discrepancies: `[source_reconciliation.json](source_reconciliation.json)` / `[reconciliation_discrepancies.json](reconciliation_discrepancies.json)`",
        "  - Full Duplicate Clusters: `[duplicate_clusters_full.json](duplicate_clusters_full.json)` | Canonical Metrics: `[canonical_metrics.json](canonical_metrics.json)`",
        "  - Claim Manifest: `[claim_manifest.json](claim_manifest.json)` | Full Ledger: `[pipeline_ledger.json](pipeline_ledger.json)`",
    ]
    if spec.get("task_md"):
        task_first_line = next((ln.strip() for ln in str(spec["task_md"]).splitlines() if ln.strip()), "")
        if task_first_line:
            lines.append(f"- **Task Context Inspected**: `{task_first_line[:140]}` (`len={len(spec['task_md'])}` chars)")

    lines.extend(
        [
            "",
            "## 2. Data Ingestion, SQL Replay Parity & Companion Reconciliation (Stage 1)",
            "",
            f"- **Authority & Ingested Sources**: `preferred_authority = {s1_meta.get('preferred_authority', 'sqlite')}`, "
            f"`{len(s1_meta.get('sources_loaded', []))}` source record(s); Raw Rows = {m('row.raw_n')}, Columns = `{s1_meta.get('raw_col_count', 0)}`.",
        ]
    )
    for src in s1_meta.get("sources_loaded", []):
        lines.append(f"  - `{Path(src['path']).name}` (`{src['kind']}`, rows=`{src['rows']}`, SHA-256=`{str(src.get('sha256', ''))[:16]}...`)")

    if reconcil_doc.get("companion_present"):
        lines.append(
            f"- **Primary vs. Companion Snapshot Reconciliation**: `row_count_equal = {reconcil_doc.get('row_count_equal')}` "
            f"(`{reconcil_doc.get('primary_rows')}` vs `{reconcil_doc.get('companion_rows')}`), "
            f"`exact_value_parity = {reconcil_doc.get('exact_value_parity')}`, "
            f"`tolerant_4dp_value_parity = {reconcil_doc.get('tolerant_4dp_value_parity')}`, "
            f"`categorical_label_parity = {reconcil_doc.get('categorical_label_parity')}`, "
            f"`column_order_identical = {reconcil_doc.get('schema_coverage', {}).get('column_order_identical')}`, "
            f"`total_discrepancy_records = {reconcil_doc.get('total_discrepancy_records')}` "
            f"(preview 1-based rows: `{reconcil_doc.get('discrepancy_rows_1based', [])[:15]}`; full list in `reconciliation_discrepancies.json`)."
        )

    if s1_sql.get("databases"):
        lines.append("- **SQLite Introspection & Exact SQL Replay Audit**:")
        if primary_sql:
            lines.append(f"  - **Effective Analytical SQL**: `{primary_sql}`")
        for dbi in s1_sql["databases"]:
            lines.append(
                f"  - DB `{Path(dbi['db_path']).name}`: `PRAGMA quick_check = {dbi['integrity_check']}`, "
                f"`sql_replay_verified = {dbi.get('sql_replay_verified')}`, `replay_rows = {dbi.get('replay_row_count')}`, "
                f"`join_mode = {dbi.get('join_audit', {}).get('mode', 'none')}`, "
                f"`sqlite_pks = {dbi.get('sqlite_pk_columns', [])}`, `joined_fks = {dbi.get('joined_fk_columns', [])}`."
            )

    lines.extend(
        [
            "",
            "| Raw Field | Canonical Field | Stage-1 Type | Unit | Non-Null | Sentinel->NaN | Type Coercion Errors |",
            "|---|---|---|---|---:|---:|---:|",
        ]
    )
    for fm_item in s1_meta.get("field_mappings", []):
        lines.append(
            f"| `{fm_item['raw_name']}` | `{fm_item['canonical_name']}` | `{fm_item['inferred_dtype']}` | "
            f"`{fm_item.get('unit') or 'unspecified'}` | {fm_item['non_null_count']} | "
            f"{fm_item['sentinel_missing_converted']} | {fm_item['type_coercion_errors']} |"
        )

    if s1_meta.get("unit_conversions"):
        lines.append("")
        lines.append("- **Unit Conversions Applied**: `" + json.dumps(s1_meta["unit_conversions"], ensure_ascii=False) + "`")

    lines.extend(
        [
            "",
            "## 3. Cleaning Rules, Multi-Grain Duplicates & Row-Accounting Waterfall (Stage 2)",
            "",
            f"Exact row conservation: Raw $N$ ({m('row.raw_n')}) $-$ Total Dropped ({m('row.dropped_n')}) $=$ Cleaned $N$ ({m('row.cleaned_n')}).",
            "",
            "| Step ID | Explicit Rule & Policy | Dropped Rows | Remaining Rows |",
            "|---|---|---:|---:|",
        ]
    )
    for st in s2_meta.get("steps", []):
        sid = st["step_id"]
        lines.append(f"| `{sid}` | {st['rule']} | {m(f'clean.{sid}.dropped_n')} | {m(f'clean.{sid}.after_n')} |")

    lines.extend(
        [
            "",
            "### 3.1 Multi-Grain Duplicate & Dependence Summary",
            f"- **Exact Observation Replicate Clusters** (signature `{dup_grain.get('signature_columns_used', [])}`, excluding PKs `{dup_grain.get('surrogate_id_columns_excluded', [])}` & clusters `{dup_grain.get('dependence_cluster_columns_excluded', [])}`): "
            f"{m('row.feature_replicate_clusters_n')} cluster(s), {m('row.feature_replicate_member_n')} member row(s), "
            f"{m('row.feature_replicate_excess_n')} excess duplicate row(s).",
            f"- **Same-Predictor / Discrepant-Outcome Clusters**: {m('row.same_predictor_conflict_clusters_n')} cluster(s).",
        ]
    )
    if dup_grain.get("clusters"):
        sample_cl = dup_grain["clusters"][:8]
        trunc_note = " (preview of full list in `duplicate_clusters_full.json`)" if len(dup_grain["clusters"]) > 8 or dup_grain.get("clusters_preview_truncated") else ""
        lines.append(f"- **Duplicate Cluster Locators (showing `{len(sample_cl)}`){trunc_note}**: `" + json.dumps(sample_cl, ensure_ascii=False) + "`")

    lines.extend(
        [
            "",
            "## 4. Descriptive, Inferential & Model-Comparison Evidence (Stage 3)",
            "",
            "### 4.1 Descriptive Summary (Cleaned Analytical Cohort)",
            "",
            "| Variable | Unit | Valid N | Mean | SD | Median | IQR | Shapiro-Wilk p |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for col, d in descriptives.items():
        ctok = d["metric_token"]
        lines.append(
            f"| `{col}` | `{d.get('unit') or 'unspecified'}` | {m(f'desc.{ctok}.n')} | {m(f'desc.{ctok}.mean')} | "
            f"{m(f'desc.{ctok}.sd')} | {m(f'desc.{ctok}.median')} | {m(f'desc.{ctok}.iqr')} | {format_pval(d.get('shapiro_p'))} |"
        )

    if group_comps:
        lines.extend(["", "### Feature-specific denominators", "",
                      "Retained rows and tested rows can differ. Counts below exclude records outside each feature's test cohort.",
                      "", "| Feature | Tested groups and counts | Retained outside test |", "|---|---|---:|"])
        for gc in group_comps:
            counts_txt = ", ".join(f"{g}: {n}" for g,n in gc["included_group_counts"].items()).replace("|", "&#124;")
            lines.append(f"| {gc['feature']} | {counts_txt} | {cleaned_n-int(gc['valid_n'])} |")
        lines.extend(
            [
                "",
                f"### 4.2 Omnibus Group Comparisons by `{group_comps[0]['group_column']}` (All {len(group_comps)} Features; Ordered by Smallest BH-FDR p)",
                "",
                "| Feature | Unit | Valid N | Levene p | Selected Method | Statistic | Raw p | BH-FDR p | Holm p | Effect Estimate |",
                "|---|---|---:|---:|---|---:|---:|---:|---:|---:|",
            ]
        )
        for gc in group_comps:
            fc = gc["feature"]
            ftok = gc["metric_token"]
            lines.append(
                f"| `{fc}` | `{gc.get('unit') or 'unspecified'}` | {m(f'infer.{ftok}.valid_n')} | {format_pval(gc.get('levene_p'))} | "
                f"{gc['selected_test']} | `{gc['stat_name']}`={m(f'infer.{ftok}.stat')} | "
                f"{m(f'infer.{ftok}.raw_p')} | {m(f'infer.{ftok}.adj_p_bh')} | {m(f'infer.{ftok}.adj_p_holm')} | "
                f"`{gc['effect_size_name']}`={m(f'infer.{ftok}.effect_size')} |"
            )

        # Compact Pairwise Post-Hoc & Raw-Unit Contrasts Table (top features / all when <= 6 features)
        pw_show_feats = group_comps if len(group_comps) <= 6 else group_comps[:5]
        lines.extend(
            [
                "",
                f"### 4.2b Pairwise Post-Hoc Contrasts & Signed Effects (Showing Top {len(pw_show_feats)} of {len(group_comps)} Features; All Contrasts in `pipeline_ledger.json`)",
                "",
                "| Feature | Contrast (A vs B) | Post-Hoc Method | Raw Mean Diff (95% CI) | Hodges-Lehmann Shift | Hedges' g | Signed r_rb | Adjusted p |",
                "|---|---|---|---:|---:|---:|---:|---:|",
            ]
        )
        for gc in pw_show_feats:
            fc = gc["feature"]
            ftok = gc["metric_token"]
            for pw in gc.get("pairwise_posthoc", []):
                ga_tok = safe_metric_token(pw["group_a"])
                gb_tok = safe_metric_token(pw["group_b"])
                pwtok = f"{ga_tok}__vs__{gb_tok}"
                mci = pw.get("mean_diff_ci95") or [None, None]
                lines.append(
                    f"| `{fc}` | `{pw['pair']}` (`{pw['n_a']}` vs `{pw['n_b']}`) | {pw['primary_posthoc_method']} | "
                    f"{m(f'pw.{ftok}.{pwtok}.mean_diff')} [{format_num(mci[0])}, {format_num(mci[1])}] | "
                    f"{format_num(pw.get('hodges_lehmann_median_diff'))} | {m(f'pw.{ftok}.{pwtok}.hedges_g')} | "
                    f"{m(f'pw.{ftok}.{pwtok}.rank_biserial_r')} | {m(f'pw.{ftok}.{pwtok}.adj_p')} |"
                )

        if z_prof_doc and z_prof_doc.get("features"):
            g_sorted = sorted(list(s3_meta.get("group_counts", {}).keys()))
            hdr_g = " | ".join(f"`{g}` Z-Mean (Raw Mean±SD)" for g in g_sorted)
            sep_g = "|".join("---:" for _ in g_sorted)
            lines.extend(
                [
                    "",
                    f"### 4.2c Pooled Z-Score Standardized & Raw Group Profiles (All {len(z_prof_doc['features'])} Features)",
                    "",
                    f"| Feature | Pooled N | Pooled Mean±SD | {hdr_g} |",
                    f"|---|---:|---:|{sep_g}|",
                ]
            )
            for fc, zinfo in z_prof_doc["features"].items():
                ctok = descriptives[fc]["metric_token"]
                row_cells = [
                    f"| `{fc}` | {m(f'zprof.{ctok}.pooled_n')} | {format_num(zinfo['pooled_mean'], 3)} ± {format_num(zinfo['pooled_sd'], 3)}"
                ]
                for g in g_sorted:
                    gtok = safe_metric_token(g)
                    g_entry = zinfo.get("groups", {}).get(g)
                    if isinstance(g_entry, dict) and int(g_entry.get("n", 0)) > 0:
                        sd_part = m(f"desc.{ctok}.group.{gtok}.sd") if f"desc.{ctok}.group.{gtok}.sd" in metrics else "NA(n=1)"
                        row_cells.append(
                            f"{m(f'zprof.{ctok}.group.{gtok}.z_mean')} ({m(f'desc.{ctok}.group.{gtok}.mean')}±{sd_part})"
                        )
                    else:
                        row_cells.append("absent (n=0)")
                lines.append(" | ".join(row_cells) + " |")

    if ols_res:
        bp_line = (
            f", Koenker-BP Heteroskedasticity LM = {m('reg.bp_lm_stat')} ($p$ = {m('reg.bp_lm_pval')})"
            if "reg.bp_lm_stat" in metrics
            else ""
        )
        sw_line = (
            f", Residual Shapiro-Wilk $W$ = {m('reg.resid_shapiro_w')} ($p$ = {m('reg.resid_shapiro_p')})"
            if "reg.resid_shapiro_w" in metrics
            else ""
        )
        adj_r2_line = f", Adjusted $R^2$ = {m('reg.adj_r2')}" if "reg.adj_r2" in metrics else ""
        f_line = (
            f", Classical Omnibus $F$ = {m('reg.f_stat')} ($p$ = {m('reg.f_pval')})"
            if "reg.f_stat" in metrics
            else f", Omnibus $F$ = `NA ({ols_res.get('inference_unavailable_reason')})`"
        )
        cooks_line = (
            f", Max Cook's $D$ = {m('reg.max_cooks_d')} ({m('reg.influential_cooks_n')} row(s) $> 4/N$)"
            if "reg.max_cooks_d" in metrics
            else ""
        )
        lines.extend(
            [
                "",
                f"### 4.3 Multivariable OLS Regression (`{ols_res['target']}`, SE Mode: `{ols_res['se_type_primary']}`)",
                "",
                f"- Complete-case $N$ = {m('reg.n')}, $R^2$ = {m('reg.r2')}{adj_r2_line}, "
                f"In-Sample RMSE = {m('reg.rmse')}, In-Sample MAE = {m('reg.mae')}{f_line}"
                f"{bp_line}{sw_line}{cooks_line}, `rank = {ols_res['rank']}`, `rank_deficient = {ols_res['rank_deficient']}`.",
            ]
        )
        if ols_res.get("hc3_unavailable_reason"):
            lines.append(f"- **HC3 Availability Note**: `{ols_res['hc3_unavailable_reason']}`.")
        lines.extend(
            [
                "",
                "| Term | Identifiable | Estimate | Primary SE | HC3 SE | t | p | 95% CI | Std. Beta | VIF |",
                "|---|---|---:|---:|---:|---:|---:|---|---:|---:|",
            ]
        )
        for cf in ols_res["coefficients"]:
            ci_txt = f"[{format_num(cf['ci95_low'])}, {format_num(cf['ci95_high'])}]" if cf.get("ci95_low") is not None else "NA"
            if cf["term"] == "(Intercept)":
                lines.append(
                    f"| `(Intercept)` | `{cf['identifiable']}` | {format_num(cf['estimate'])} | {format_num(cf['se_primary'])} | "
                    f"{format_num(cf['se_hc3'])} | {format_num(cf['t_stat'], 3)} | {format_pval(cf['p_val'])} | "
                    f"{ci_txt} | - | - |"
                )
            else:
                ptok = cf["metric_token"]
                est_cell = m(f"reg.coef.{ptok}.estimate") if f"reg.coef.{ptok}.estimate" in metrics else "NA (aliased)"
                se_p_cell = m(f"reg.coef.{ptok}.se_primary") if f"reg.coef.{ptok}.se_primary" in metrics else "NA"
                se_h_cell = m(f"reg.coef.{ptok}.se_hc3") if f"reg.coef.{ptok}.se_hc3" in metrics else "NA"
                p_cell = m(f"reg.coef.{ptok}.p_val") if f"reg.coef.{ptok}.p_val" in metrics else "NA"
                sb_cell = m(f"reg.coef.{ptok}.std_beta") if f"reg.coef.{ptok}.std_beta" in metrics else "-"
                vif_cell = m(f"reg.coef.{ptok}.vif") if f"reg.coef.{ptok}.vif" in metrics else "-"
                lines.append(
                    f"| `{cf['term']}` | `{cf['identifiable']}` | {est_cell} | {se_p_cell} | {se_h_cell} | "
                    f"{format_num(cf['t_stat'], 3)} | {p_cell} | {ci_txt} | {sb_cell} | {vif_cell} |"
                )

        # Concrete / Progression Model Comparison Table (Grouped CV)
        mc_doc = ols_res.get("model_comparison")
        if isinstance(mc_doc, dict) and mc_doc.get("models"):
            lines.extend(
                [
                    "",
                    f"### 4.3b Composition-Grouped {mc_doc['cv_folds']}-Fold Cross-Validation Model Comparison",
                    "",
                    f"- **Grouping & Selection Rule**: `{mc_doc['cv_grouping']}`; rule=`{mc_doc['selection_rule']}`, selected=`{mc_doc['selected_best_cv_model']}`.",
                    f"- **Scope Boundary**: `{mc_doc['interpretation_scope_note']}`",
                ]
            )
            if mc_doc.get("water_binder_ratio_audit"):
                wba = mc_doc["water_binder_ratio_audit"]
                lines.append(
                    f"- **Water/Cement vs. Water/Total-Binder Definition**: `{wba['water_cement_ratio_definition']}` "
                    f"(zero-denom rows=`{wba['water_cement_undefined_zero_denom_rows']}`) vs. "
                    f"`{wba['water_total_binder_ratio_definition']}` (zero-denom rows=`{wba['water_total_binder_undefined_zero_denom_rows']}`)."
                )
            lines.extend(
                [
                    "",
                    "| Candidate Specification | N | Rank | In-Sample Adj. R² | Held-Out Grouped-CV RMSE | Held-Out Grouped-CV MAE |",
                    "|---|---:|---:|---:|---:|---:|",
                ]
            )
            for m_it in mc_doc["models"]:
                mtok = safe_metric_token(m_it["model_id"])
                ar2_cell = m(f"cv.{mtok}.in_sample_adj_r2") if f"cv.{mtok}.in_sample_adj_r2" in metrics else "NA"
                lines.append(
                    f"| `{m_it['model_id']}` ({m_it['description']}) | `{m_it['n']}` | `{m_it['rank']}` | "
                    f"{ar2_cell} | {m(f'cv.{mtok}.held_out_rmse')} | {m(f'cv.{mtok}.held_out_mae')} |"
                )

        top_inf_obs = ols_res.get("influence_diagnostics", {}).get("top_influential_observations", [])[:5]
        if top_inf_obs:
            lines.extend(
                [
                    "",
                    "### 4.3c Top Influential Observations (Leverage, Studentized Residual & Cook's Distance)",
                    "",
                    "- Top 5 by Cook's $D$: `" + json.dumps(top_inf_obs, ensure_ascii=False) + "`",
                ]
            )

    if age_strata and age_strata.get("levels"):
        scol = age_strata["strata_column"]
        lines.extend(
            [
                "",
                f"### 4.3d Cross-Sectional `{age_strata['target_column']}` Breakdown by `{scol}` (Pairwise $N$ = {m('strata.total_n')}; Unadjusted Cross-Sectional Strata)",
                "",
                "| Stratum | N | Mean | SD | 95% CI | Median | IQR | Singleton Node |",
                "|---|---:|---:|---:|---|---:|---:|---|",
            ]
        )
        for lv in age_strata["levels"]:
            ltok = safe_metric_token(lv["stratum"])
            ci_str = f"[{format_num(lv['ci95_low'])}, {format_num(lv['ci95_high'])}]" if not lv["singleton_node"] else "NA (n=1)"
            lines.append(
                f"| `{lv['stratum']}` | {m(f'strata.{ltok}.n')} | {m(f'strata.{ltok}.mean')} | "
                f"{format_num(lv['sd'])} | {ci_str} | {m(f'strata.{ltok}.median')} | {format_num(lv['iqr'])} | `{lv['singleton_node']}` |"
            )

    if s3_meta.get("correlations"):
        all_corrs = s3_meta["correlations"]
        # Show all 78 Wine pairs / all Concrete pairs directly when <= 80 pairs!
        show_corrs = all_corrs if len(all_corrs) <= 80 else all_corrs[:40]
        lines.extend(
            [
                "",
                f"### 4.4 Unadjusted Bivariate Associations (Showing {len(show_corrs)} of {len(all_corrs)} Pairs; Full Matrix in `pipeline_ledger.json`)",
                "",
                "| Pair | Pairwise N | Primary Method | Primary Coef | Pearson r (95% Fisher-z CI) | Spearman rho (95% Bootstrap CI) | BH-FDR p | Holm p |",
                "|---|---:|---|---:|---:|---:|---:|---:|",
            ]
        )
        for cr in show_corrs:
            ptok = cr["pair_token"]
            pci = cr.get("pearson_ci95") or [None, None]
            sci = cr.get("spearman_ci95") or [None, None]
            sci_txt = f"[{format_num(sci[0], 3)}, {format_num(sci[1], 3)}]" if sci[0] is not None else "NA"
            lines.append(
                f"| `{cr['var_x']}` vs `{cr['var_y']}` | {m(f'corr.{ptok}.n')} | `{cr['primary_method']}` | "
                f"{m(f'corr.{ptok}.r')} | {m(f'corr.{ptok}.pearson_r')} [{format_num(pci[0], 3)}, {format_num(pci[1], 3)}] | "
                f"{m(f'corr.{ptok}.spearman_rho')} {sci_txt} | "
                f"{m(f'corr.{ptok}.adj_p_bh')} | {m(f'corr.{ptok}.adj_p_holm')} |"
            )

        if wg_corrs and wg_corrs.get("simpson_sign_reversals_count", 0) > 0:
            lines.append("")
            lines.append(
                f"- **Pooled vs. Within-`{wg_corrs['group_column']}` Sign Reversals (Simpson's Paradox Check)**: "
                f"`{wg_corrs['simpson_sign_reversals_count']}` pair(s) reversed correlation sign within groups: `"
                + json.dumps(wg_corrs["simpson_sign_reversals"][:5], ensure_ascii=False)
                + "`"
            )

    if s3_meta.get("sensitivity_checks"):
        lines.extend(
            [
                "",
                "### 4.5 Exact-Cohort Replicate, Outlier & Cluster-Dependence Sensitivity Summary",
                "",
            ]
        )
        for skey, sval in s3_meta["sensitivity_checks"].items():
            if isinstance(sval, dict) and "per_feature" in sval:
                lines.append(
                    f"- **`{skey}`**: comparable=`{sval.get('features_comparable')}/{sval.get('features_total')}`, "
                    f"`all_bh_fdr_decisions_unchanged = {sval.get('all_bh_fdr_decisions_unchanged')}`, "
                    f"`all_raw_p_decisions_unchanged = {sval.get('all_raw_p_decisions_unchanged')}`."
                )
            elif isinstance(sval, dict) and "per_predictor" in sval:
                lines.append(
                    f"- **`{skey}`**: `all_predictor_signs_unchanged = {sval.get('all_predictor_signs_unchanged')}`, "
                    f"`all_predictor_significance_unchanged = {sval.get('all_predictor_significance_unchanged')}`, "
                    f"`all_significance_preserved_under_clustering = {sval.get('all_significance_preserved_under_clustering')}`."
                )
                lines.extend(
                    [
                        "",
                        "| Predictor | Reference / Primary | Sensitivity / Clustered | Sign / Significance Preserved |",
                        "|---|---:|---:|---|",
                    ]
                )
                for pp in sval["per_predictor"]:
                    if "orig_estimate" in pp:
                        lines.append(
                            f"| `{pp['term']}` | `{format_num(pp['orig_estimate'])}` | `{format_num(pp['subset_estimate'])}` | "
                            f"`sign={pp['sign_unchanged']}, sig={pp['significance_unchanged_at_0_05']}, ci_overlap={pp['ci95_overlaps_reference']}` |"
                        )
                    else:
                        lines.append(
                            f"| `{pp['term']}` | `HC3 SE={format_num(pp.get('se_hc3_or_primary'))} (p={format_pval(pp.get('hc3_p_val'))})` | "
                            f"`CR1 SE={format_num(pp.get('se_cr1_cluster'))} (p={format_pval(pp.get('cluster_p_val'))})` | "
                            f"`sig_preserved={pp.get('significance_preserved_under_clustering')}` |"
                        )

    lines.extend(["", "## 5. Visualizations & Per-Facet Cohort Deliverables (Stage 4)", ""])
    if s4_meta.get("figures"):
        for fg in s4_meta["figures"]:
            png_rel = f"figures/{Path(fg['png_path']).name}"
            pdf_rel = f"figures/{Path(fg['pdf_path']).name}"
            svg_rel = f"figures/{Path(fg['svg_path']).name}"
            lines.extend(
                [
                    f"### `{fg['figure_id']}`",
                    f"- **Relative Deliverable Paths**: `[{png_rel}]({png_rel})` (300 DPI PNG), `[{pdf_rel}]({pdf_rel})` (Vector PDF), `[{svg_rel}]({svg_rel})` (Vector SVG)",
                    f"- **Primary Cohort & Facets Verified**: `{fg.get('cohort_id')} -> {fg['cohort_metric_id']} = {fg['plotted_n']}` (`{len(fg.get('facets', []))}` facet descriptor(s) verified)",
                    f"- **Error & Dispersion Representation**: {fg['error_bar_type']}",
                    f"- **Caption**: {fg['caption']}",
                    "",
                ]
            )
    else:
        lines.append(f"- Visualization skipped honestly: `{s4_meta.get('skipped_reason', 'no_plottable_data')}`.")

    lines.extend(["", "## 6. Anomaly, Exception & Uncertainty Disclosure", ""])
    if all_exceptions:
        for ex in all_exceptions:
            lines.append(f"- **[{ex.get('severity', 'info').upper()}] `{ex.get('code')}`** (`{ex.get('stage')}`): {ex.get('detail')}")
    else:
        lines.append("- Zero silent anomalies, schema errors, or type coercion losses occurred across Stages 1-4.")

    if s3_meta.get("skipped_columns"):
        lines.append("- **Skipped Columns (Non-crash Guard)**: `" + json.dumps(s3_meta["skipped_columns"], ensure_ascii=False) + "`")

    report_path = output_dir / "analysis_report.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    claim_manifest_path = output_dir / "claim_manifest.json"
    atomic_write_json(
        claim_manifest_path,
        sanitize_json_value({"case_id": spec["case_id"], "generated_at": utc_now_iso(), "claims": claims_list}),
    )

    runtime_env = {
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": importlib.metadata.version("scipy"),
        "matplotlib": importlib.metadata.version("matplotlib"),
    }

    # Write initial pipeline_ledger.json before verification so claim_manifest evidence_pointers resolve against it!
    pipeline_ledger_path = output_dir / "pipeline_ledger.json"
    ledger_bundle = {
        "case_id": spec["case_id"],
        "generated_at": utc_now_iso(),
        "effective_plan": plan or {},
        "environment_versions": runtime_env,
        "stage1_field_alignment": s1_meta,
        "stage1_sql_log": s1_sql,
        "stage2_cleaning_ledger": s2_meta,
        "stage3_statistics": s3_meta,
        "stage4_plots": s4_meta,
    }
    atomic_write_json(pipeline_ledger_path, sanitize_json_value(ledger_bundle))

    # Determine execution_status strictly from Stages 1-4 scientific execution (NEVER inspecting an old result.json!)
    has_blocking_error = bool(cleaned_n == 0 or len(descriptives) == 0 or has_error_exception)
    execution_status = "partial" if has_blocking_error else "success"

    query_results_summary = {
        "effective_analytical_sql": primary_sql,
        "sql_replay_verified": bool(s1_sql["databases"][0].get("sql_replay_verified")) if s1_sql.get("databases") else None,
        "databases": s1_sql.get("databases", []),
        "executed_queries_count": len(s1_sql.get("executed_queries", [])),
        "ingested_raw_rows": int(s1_meta.get("raw_row_count", 0)),
        "ingested_columns": [fm_i["canonical_name"] for fm_i in s1_meta.get("field_mappings", [])],
    }

    verif_path = output_dir / "verification_audit.json"
    contract_bundle = {
        "case_id": spec["case_id"],
        "status": execution_status,
        "has_blocking_error": has_blocking_error,
        "executive_summary": exec_summary_plain,
        "sql_query": primary_sql,
        "query_results": query_results_summary,
        "source_reconciliation": reconcil_doc,
        "duplicate_analysis": dup_grain,
        "standardized_profiles": z_prof_doc or {},
        "age_strata": age_strata or {},
        "group_comparisons": group_comps,
        "test_cohorts": {gc["feature"]: {"valid_n": gc["valid_n"],"groups": gc["included_group_counts"],
                       "retained_outside_test":cleaned_n-int(gc["valid_n"])} for gc in group_comps},
        "correlations": s3_meta.get("correlations", []),
        "within_group_correlations": wg_corrs or {},
        "ols_regression": ols_res or {},
        "sensitivity_checks": s3_meta.get("sensitivity_checks", {}),
        "main_result": {
            "summary": exec_summary_plain,
            "sql_query": primary_sql,
            "row_accounting": {
                "raw_n": int(s2_meta["raw_row_count"]),
                "dropped_n": int(s2_meta["total_dropped_n"]),
                "cleaned_n": cleaned_n,
                "exact_observation_duplicate_clusters": dup_grain.get("exact_observation_clusters", 0),
                "exact_observation_excess_duplicate_rows": dup_grain.get("exact_observation_excess_rows", 0),
            },
            "source_reconciliation": reconcil_doc,
            "top_group_comparison": group_comps[0] if group_comps else None,
            "all_group_comparisons_count": len(group_comps),
            "ols_regression_summary": (
                {
                    "target": ols_res["target"],
                    "predictors_count": len(ols_res["predictors"]),
                    "n": ols_res["n"],
                    "r2": ols_res["r2"],
                    "adj_r2": ols_res.get("adj_r2"),
                    "rmse": ols_res["in_sample_rmse"],
                    "in_sample_rmse": ols_res["in_sample_rmse"],
                    "f_stat": ols_res.get("classical_f_stat"),
                    "f_pval": ols_res.get("classical_f_pval"),
                    "bp_lm_stat": ols_res.get("bp_heteroskedasticity_lm"),
                    "bp_lm_pval": ols_res.get("bp_heteroskedasticity_p"),
                    "residual_shapiro_w": ols_res.get("residual_shapiro_w"),
                    "residual_shapiro_p": ols_res.get("residual_shapiro_p"),
                    "model_comparison": ols_res.get("model_comparison"),
                }
                if ols_res
                else None
            ),
        },
        "analysis_results": {
            "cleaned_dataset_path": str(out_clean_csv),
            "aligned_raw_snapshot_path": str(out_raw_csv),
            "sql_execution_log_path": str(out_sql_json),
            "report_path": str(report_path),
            "sql_query": primary_sql,
            "source_reconciliation": reconcil_doc,
            "duplicate_grain_analysis": dup_grain,
            "descriptives": descriptives,
            "standardized_profiles": z_prof_doc,
            "group_comparisons": group_comps,
            "correlations": s3_meta.get("correlations", []),
            "within_group_correlations": wg_corrs,
            "ols_regression": ols_res,
            "age_strata_summary": age_strata,
            "sensitivity_checks": s3_meta.get("sensitivity_checks", {}),
            "figures": s4_meta.get("figures", []),
        },
        "statistical_summary": {
            "analyzed_row_count": cleaned_n,
            "group_counts": s3_meta.get("group_counts", {}),
            "descriptives": descriptives,
            "standardized_profiles": z_prof_doc,
            "group_comparisons": group_comps,
            "correlations": s3_meta.get("correlations", []),
            "within_group_correlations": wg_corrs,
            "ols_regression": ols_res,
            "age_strata_summary": age_strata,
            "sensitivity_checks": s3_meta.get("sensitivity_checks", {}),
        },
        "cleaning_summary": {
            "raw_row_count": int(s2_meta["raw_row_count"]),
            "total_dropped_n": int(s2_meta["total_dropped_n"]),
            "cleaned_row_count": cleaned_n,
            "steps": s2_meta.get("steps", []),
            "duplicate_grain_analysis": dup_grain,
            "outlier_summary": s2_meta.get("outlier_summary", {}),
        },
        "field_alignment_summary": {
            "sources_loaded": s1_meta.get("sources_loaded", []),
            "source_reconciliation": reconcil_doc,
            "field_mappings": s1_meta.get("field_mappings", []),
            "unit_conversions": s1_meta.get("unit_conversions", []),
        },
        "quality_evidence": {
            "aligned_raw_snapshot_csv": str(out_raw_csv),
            "sql_execution_log_json": str(out_sql_json),
            "effective_analysis_plan_json": str(out_eff_plan_json),
            "cleaned_dataset_csv": str(out_clean_csv),
            "flagged_or_dropped_rows_csv": str(out_flagged_csv),
            "duplicate_clusters_full_json": str(out_dup_full_json),
            "source_reconciliation_json": str(out_reconcil_json),
            "reconciliation_discrepancies_json": str(out_reconcil_disc_json),
            "canonical_metrics_json": str(out_cm_json),
            "claim_manifest_json": str(claim_manifest_path),
            "pipeline_ledger_json": str(pipeline_ledger_path),
            "verification_audit_json": str(verif_path),
            "effective_plan": plan or {},
            "environment_versions": runtime_env,
        },
        "anomaly_report": {
            "exception_count": len(all_exceptions),
            "exceptions": all_exceptions,
            "skipped_columns": s3_meta.get("skipped_columns", []),
        },
        "anomaly_list": all_exceptions,
        "figures": s4_meta.get("figures", []),
        "artifacts": {
            "analysis_report_md": str(report_path),
            "aligned_raw_snapshot_csv": str(out_raw_csv),
            "sql_execution_log_json": str(out_sql_json),
            "effective_analysis_plan_json": str(out_eff_plan_json),
            "cleaned_dataset_csv": str(out_clean_csv),
            "flagged_or_dropped_rows_csv": str(out_flagged_csv),
            "duplicate_clusters_full_json": str(out_dup_full_json),
            "source_reconciliation_json": str(out_reconcil_json),
            "reconciliation_discrepancies_json": str(out_reconcil_disc_json),
            "canonical_metrics_json": str(out_cm_json),
            "claim_manifest_json": str(claim_manifest_path),
            "pipeline_ledger_json": str(pipeline_ledger_path),
            "verification_audit_json": str(verif_path),
            "figures_png": [fg["png_path"] for fg in s4_meta.get("figures", [])],
            "figures_pdf": [fg["pdf_path"] for fg in s4_meta.get("figures", []) if fg.get("pdf_path")],
            "figures_svg": [fg["svg_path"] for fg in s4_meta.get("figures", [])],
        },
        "report_path": str(report_path),
        "sources": [
            {"path": src["path"], "kind": src["kind"], "sha256": src.get("sha256"), "rows": src.get("rows")}
            for src in s1_meta.get("sources_loaded", [])
        ],
        "uncertainty": all_exceptions,
        "change_records": [
            {
                "timestamp": utc_now_iso(),
                "stage": "stage5_report_verify",
                "detail": f"Completed 5-stage pipeline (raw_n={s2_meta['raw_row_count']}, cleaned_n={cleaned_n}, execution_status={execution_status}).",
            }
        ],
    }

    result_path = output_dir / "result.json"
    patch_p = work_dir / "agent_patch.json"
    seal_report = build_and_seal_contract_result(
        case_path=case_path,
        result_path=result_path,
        bundle=contract_bundle,
        patch_path=patch_p if patch_p.is_file() else None,
        canonical_metrics_path=out_cm_json,
        extra_evidence_docs=[ledger_bundle],
    )

    seal_meta_save = {k: v for k, v in seal_report.items() if k != "payload"}
    atomic_write_json(work_dir / "stage5_seal_report.json", sanitize_json_value(seal_meta_save))

    verification = verify_pipeline_consistency(work_dir, output_dir, require_stage5_checkpoint=False, case_path=case_path)

    # If evidence_integrity failed unexpectedly while result.json was optimistically marked success, downgrade result.json honestly!
    if not verification["dimensions"]["evidence_integrity"] and execution_status == "success":
        contract_bundle["status"] = "partial"
        contract_bundle["has_blocking_error"] = True
        contract_bundle["uncertainty"] = list(all_exceptions) + [
            {
                "stage": "report_verify",
                "code": "CROSS_STAGE_VERIFICATION_FAILED",
                "severity": "error",
                "detail": f"Verifier reported errors: {verification['errors'][:3]}",
            }
        ]
        seal_report = build_and_seal_contract_result(
            case_path=case_path,
            result_path=result_path,
            bundle=contract_bundle,
            patch_path=patch_p if patch_p.is_file() else None,
            canonical_metrics_path=out_cm_json,
            extra_evidence_docs=[ledger_bundle],
        )
        seal_meta_save = {k: v for k, v in seal_report.items() if k != "payload"}
        atomic_write_json(work_dir / "stage5_seal_report.json", sanitize_json_value(seal_meta_save))
        verification = verify_pipeline_consistency(work_dir, output_dir, require_stage5_checkpoint=False, case_path=case_path)

    verification["patch_disposition"] = seal_report["patch_disposition"]
    verification["provenance_warnings"] = seal_report["provenance_warnings"]
    verification["unresolved_required_diagnostics"] = seal_report["unresolved_required_diagnostics"]
    atomic_write_json(verif_path, sanitize_json_value(verification))

    ledger_bundle["verification"] = verification
    ledger_bundle["patch_disposition"] = seal_report["patch_disposition"]
    atomic_write_json(pipeline_ledger_path, sanitize_json_value(ledger_bundle))

    return {
        "artifacts": [
            report_path,
            out_raw_csv,
            out_sql_json,
            out_eff_plan_json,
            out_clean_csv,
            out_flagged_csv,
            out_dup_full_json,
            out_reconcil_json,
            out_reconcil_disc_json,
            out_cm_json,
            claim_manifest_path,
            pipeline_ledger_path,
            verif_path,
            result_path,
        ],
        "summary": {
            "verification_passed": verification["passed"],
            "complete_and_verified": verification["complete_and_verified"],
            "dimensions": verification["dimensions"],
            "tokens_verified": verification["checks"].get("metric_backfill_identity", {}).get("tokens_checked", 0),
            "claims_verified": verification["checks"].get("metric_backfill_identity", {}).get("claims_verified", 0),
            "unresolved_required_fields": seal_report["unresolved_required_fields"],
            "patch_disposition": seal_report["patch_disposition"],
        },
        "seal_report": seal_meta_save,
    }


# ---------------------------------------------------------------------------
# Fast Lightweight Case Inspector & Full-Lineage Checkpointed DAG Runner
# ---------------------------------------------------------------------------


def _save_resolved_invocation(
    work_dir: Path,
    case_id: Any,
    case_path: Path | None,
    output_dir: Path | None,
    plan_path: Path | None,
    explicit_data_paths: list[Path],
) -> None:
    inv = {
        "case_id": case_id,
        "case_path": str(case_path.resolve()) if (case_path and case_path.is_file()) else None,
        "output_dir": str(output_dir.resolve()) if output_dir else None,
        "plan_path": str(plan_path.resolve()) if (plan_path and plan_path.is_file()) else None,
        "explicit_data_paths": [str(p.resolve()) if p.exists() else str(p) for p in explicit_data_paths],
        "saved_at": utc_now_iso(),
    }
    atomic_write_json(work_dir / "resolved_invocation.json", sanitize_json_value(inv))


def _load_persisted_invocation(work_dir: Path, current_case_id: Any) -> dict[str, Any]:
    p = work_dir / "resolved_invocation.json"
    if not p.is_file():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("case_id") == current_case_id:
            return doc
    except Exception:
        pass
    return {}


def inspect_case_environment(
    case_path: Path | None,
    work_dir: Path,
    plan_path: Path | None = None,
    explicit_data_paths: list[Path] | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Fast lightweight case, contract, and SQLite/CSV schema inspector emitting required_answer_inventory & plan_proposal."""
    work_dir.mkdir(parents=True, exist_ok=True)
    spec = inspect_case_contract(case_path)
    plan: dict[str, Any] = {}
    default_plan_p = plan_path or (work_dir / "analysis_plan.json")
    if default_plan_p and default_plan_p.is_file():
        try:
            lp = json.loads(default_plan_p.read_text(encoding="utf-8"))
            if isinstance(lp, dict):
                plan = lp
        except Exception:
            pass

    data_paths = list(explicit_data_paths or [])
    _save_resolved_invocation(work_dir, spec["case_id"], case_path, output_dir, default_plan_p if default_plan_p.is_file() else plan_path, data_paths)

    primary_pool, is_explicit, dict_info, res_manifest, sidecars, all_discovered, missing_explicit = _discover_inputs(
        case_path, spec["case_data"], plan, data_paths
    )
    fspecs = _extract_field_specs(dict_info, plan)

    sqlite_previews: list[dict[str, Any]] = []
    tabular_previews: list[dict[str, Any]] = []
    source_ambiguities: list[str] = []

    if missing_explicit:
        source_ambiguities.append(f"missing_requested_sources:{missing_explicit}")

    for p in all_discovered:
        if _is_sqlite_file(p):
            conn: sqlite3.Connection | None = None
            try:
                uri = p.resolve().as_uri() + "?mode=ro"
                try:
                    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
                except Exception:
                    conn = sqlite3.connect(str(p), timeout=3.0)
                cur = conn.cursor()
                tbls = cur.execute(
                    "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name;"
                ).fetchall()
                tbl_summaries: list[dict[str, Any]] = []
                best_tbl_name: str | None = None
                best_rows = -1
                for tn, tt in tbls:
                    qt = _quote_sql_ident(tn)
                    cinfo = cur.execute(f"PRAGMA table_info({qt});").fetchall()
                    cnt = int(cur.execute(f"SELECT COUNT(*) FROM {qt};").fetchone()[0])
                    fks = cur.execute(f"PRAGMA foreign_key_list({qt});").fetchall() if tt == "table" else []
                    tbl_summaries.append(
                        {
                            "name": tn,
                            "type": tt,
                            "row_count": cnt,
                            "columns": [{"name": r[1], "type": r[2], "pk": int(r[5])} for r in cinfo],
                            "foreign_keys_count": len(fks),
                        }
                    )
                    if tn.lower() not in {"data_dictionary", "field_dictionary", "metadata", "schema_info", "codebook"} and cnt > best_rows:
                        best_rows = cnt
                        best_tbl_name = tn

                # Sample at most 200 rows from primary table to propose column roles rapidly
                proposed_roles: dict[str, Any] = {}
                if best_tbl_name and best_rows > 0:
                    sample_df = pd.read_sql_query(f"SELECT * FROM {_quote_sql_ident(best_tbl_name)} LIMIT 200;", conn)
                    fmaps = [
                        {
                            "canonical_name": fspecs.get(str(c).lower(), {}).get("canonical_name", str(c)),
                            "role_hint": fspecs.get(str(c).lower(), {}).get("role", ""),
                            "unit": fspecs.get(str(c).lower(), {}).get("unit", ""),
                            "is_sqlite_pk": False,
                            "is_joined_fk": False,
                        }
                        for c in sample_df.columns
                    ]
                    sample_df.columns = [fm_i["canonical_name"] for fm_i in fmaps]
                    proposed_roles = _infer_column_roles(sample_df, fmaps, plan, spec["case_data"], task_md=spec.get("task_md", ""))

                sqlite_previews.append(
                    {
                        "path": str(p),
                        "tables": tbl_summaries,
                        "joined_rows": max(0, best_rows),
                        "proposed_primary_table": best_tbl_name,
                        "proposed_roles": proposed_roles,
                    }
                )
            except Exception as exc:
                sqlite_previews.append({"path": str(p), "error": str(exc), "tables": [], "joined_rows": 0})
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        else:
            sz = p.stat().st_size if p.is_file() else 0
            # Match the execution parser and dictionary, even for TSV, JSONL and aliased columns.
            preview = {"path": str(p), "bytes": sz, "first_row_preview": []}
            if sz <= 4 * 1024 * 1024:
                notes, findings = [], []
                try:
                    raw, meta = _ingest_tabular_file(p, plan, dict_info, notes, findings)
                    if raw is not None and not raw.empty:
                        preview.update(first_row_preview=[str(c) for c in raw.columns if not str(c).startswith("_source_")][:20],
                                       delimiter=meta.get("delimiter"), rows=len(raw))
                        sample, fields, *_ = _align_and_convert_columns(raw.head(200), fspecs, plan, dict_info, [], [], findings)
                        preview["proposed_roles"] = _infer_column_roles(sample, fields, plan, spec["case_data"], task_md=spec.get("task_md",""))
                        preview["alias_map"] = {m["raw_name"]:m["canonical_name"] for m in fields}
                        preview["sample_rows"] = len(sample)
                    preview["preview_warnings"] = [item.get("code") for item in findings[:10]]
                except Exception as exc:
                    preview["preview_error"] = str(exc)
                    source_ambiguities.append(f"preview_unavailable:{p.name}")
            else:
                with p.open("rb") as fh:
                    head = fh.read(4096).decode("utf-8-sig", errors="replace")
                preview["first_row_preview"] = head.splitlines()[:1]
                preview["preview_note"] = "Header only above 4 MiB. Confirm roles explicitly."
            tabular_previews.append(preview)

    if len(sqlite_previews) > 1:
        source_ambiguities.append("multiple_sqlite_databases_discovered_specify_sources_in_plan")
    if len(tabular_previews) > 1 and not sqlite_previews:
        source_ambiguities.append("multiple_tabular_files_discovered_specify_sources_or_concatenate_sources_in_plan")
    if sqlite_previews and tabular_previews:
        source_ambiguities.append("dual_sqlite_and_tabular_present_default_authority_is_sqlite_with_companion_reconciliation")

    # Build compact required_answer_inventory from normalized output_contract
    req_inventory: list[dict[str, Any]] = []
    prop_schemas = spec.get("property_schemas", {})
    for rk in spec.get("required_keys", []):
        ps = prop_schemas.get(rk, {})
        entry_inv: dict[str, Any] = {
            "pointer": f"/{escape_json_pointer_token(str(rk))}",
            "type": ps.get("type", "any") if isinstance(ps, dict) else "any",
        }
        if isinstance(ps, dict):
            if "enum" in ps:
                entry_inv["enum"] = ps["enum"]
            if isinstance(ps.get("properties"), dict):
                entry_inv["required_subkeys"] = ps.get("required", [])
                entry_inv["closed_object"] = ps.get("additionalProperties") is False
        req_inventory.append(entry_inv)

    prefer = plan.get("preferred_authority", "sqlite" if sqlite_previews else "tabular")
    active = tabular_previews if prefer == "tabular" else sqlite_previews
    chosen = [pr for pr in active if pr["path"] in {str(q) for q in primary_pool}]
    active = chosen or active
    prop_roles_top = active[0].get("proposed_roles",{}) if len(active)==1 else {}
    plan_proposal = {
        "preferred_authority": prefer,
        "primary_table": plan.get("primary_table") or (active[0].get("proposed_primary_table") if len(active)==1 else None),
        "task_type": prop_roles_top.get("task_type"),
        "id_columns": prop_roles_top.get("id_columns", []),
        "cluster_columns": prop_roles_top.get("cluster_columns", []),
        "group_column": prop_roles_top.get("group_column"),
        "target_column": prop_roles_top.get("target_column"),
        "strata_column": prop_roles_top.get("strata_column"),
    }

    report = {
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "allows_extra_top_keys": spec["allows_extra_top_keys"],
        "required_contract_keys": spec["required_keys"],
        "declared_contract_properties": list(spec["initial_fields"].keys()),
        "required_answer_inventory": req_inventory,
        "task_md_full_length": len(spec.get("task_md", "")),
        "task_md": spec.get("task_md", ""),
        "resources_manifest_present": res_manifest.get("present", False),
        "explicit_source_mode": is_explicit,
        "missing_requested_sources": missing_explicit,
        "source_ambiguities": source_ambiguities,
        "primary_candidates": [str(p) for p in primary_pool],
        "sidecar_dictionaries": [str(p) for p in sidecars],
        "sqlite_databases": sqlite_previews,
        "tabular_snapshots": tabular_previews,
        "plan_proposal": plan_proposal,
    }
    out_p = work_dir / "case_inspection.json"
    atomic_write_json(out_p, sanitize_json_value(report))
    return report


def _compute_inputs_fingerprint(
    case_path: Path | None,
    spec: dict[str, Any],
    plan: dict[str, Any],
    data_paths: list[Path],
) -> str:
    """Content-addressed input + full engine fingerprint covering guard, verifier, stats, plot, and DAG scripts."""
    _, _, _, res_manifest, sidecars, all_discovered, missing_explicit = _discover_inputs(
        case_path, spec["case_data"], plan, data_paths
    )
    scripts_root = Path(__file__).resolve().parent
    file_hashes: dict[str, str] = {}
    for eng_name in ("dag_stages.py", "stats_engine.py", "plot_engine.py", "contract_guard.py", "consistency_verifier.py"):
        ep = scripts_root / eng_name
        if ep.is_file():
            file_hashes[f"engine:{eng_name}"] = _safe_file_sha256(ep)
    if case_path and case_path.is_file():
        file_hashes["case_json"] = _safe_file_sha256(case_path)
    if spec.get("task_md_path") and Path(spec["task_md_path"]).is_file():
        file_hashes["task_md"] = _safe_file_sha256(Path(spec["task_md_path"]))
    if res_manifest.get("present") and res_manifest.get("manifest_path"):
        file_hashes["resources_yaml"] = str(res_manifest.get("sha256", ""))
    for p in all_discovered:
        file_hashes[f"input:{p.resolve()}"] = _safe_file_sha256(p)
    for sc in sidecars:
        file_hashes[f"sidecar:{sc.resolve()}"] = _safe_file_sha256(sc)
    return sha256_json(
        {
            "case_id": spec["case_id"],
            "explicit_paths": [str(p) for p in data_paths],
            "missing_explicit": missing_explicit,
            "files": file_hashes,
        }
    )


STAGE_PLAN_KEYS: dict[int, tuple[str, ...]] = {
    1: (
        "sources",
        "companion_source",
        "preferred_authority",
        "concatenate_sources",
        "sql_query",
        "primary_table",
        "strict_ambiguous_join",
        "has_header",
        "delimiter",
        "decimal_locale",
        "column_names",
        "column_aliases",
        "missing_sentinels",
        "missing_by_column",
        "unit_conversions",
    ),
    2: (
        "task_type",
        "id_columns",
        "cluster_columns",
        "replicate_signature_columns",
        "predictor_signature_columns",
        "group_column",
        "target_column",
        "strata_column",
        "dedup_policy",
        "domain_bounds",
        "domain_violation_policy",
        "missing_policy",
        "max_row_missing_fraction",
        "required_columns",
        "outlier_policy",
    ),
    3: (
        "task_type",
        "group_column",
        "target_column",
        "strata_column",
        "posthoc_method",
        "correlation_method",
        "full_correlation_matrix",
        "max_correlation_features",
    ),
    4: ("primary_plot_feature",),
    5: (),
}


def execute_dag(
    case_path: Path | None,
    work_dir: Path,
    output_dir: Path,
    plan_path: Path | None = None,
    explicit_data_paths: list[Path] | None = None,
    resume: bool = True,
    only_stage: int | None = None,
    from_stage: int = 1,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Reuse persisted invocation on `only_stage` (e.g., `run-stage --stage 5` or standalone `finalize`) if flags omitted!
    pre_spec = inspect_case_contract(case_path)
    persisted = _load_persisted_invocation(work_dir, pre_spec["case_id"])
    if case_path is None and persisted.get("case_path") and Path(persisted["case_path"]).is_file():
        case_path = Path(persisted["case_path"])
        pre_spec = inspect_case_contract(case_path)

    spec = pre_spec
    result_path = output_dir / "result.json"
    if not result_path.is_file():
        init_checkpoint(spec, result_path, note="DAG execution started; initial checkpoint created.")

    eff_plan_p = plan_path
    if eff_plan_p is None:
        if (work_dir / "analysis_plan.json").is_file():
            eff_plan_p = work_dir / "analysis_plan.json"
        elif persisted.get("plan_path") and Path(persisted["plan_path"]).is_file():
            eff_plan_p = Path(persisted["plan_path"])

    plan: dict[str, Any] = {}
    if plan_path is not None and not plan_path.is_file():
        raise ValueError(f"Explicit plan missing: {plan_path}. No rules applied.")
    if eff_plan_p and eff_plan_p.is_file():
        try:
            loaded_p = json.loads(eff_plan_p.read_text(encoding="utf-8"))
            if isinstance(loaded_p, dict):
                plan = loaded_p
            else:
                raise ValueError("analysis_plan must be a JSON object")
        except Exception as exc:
            raise ValueError(f"Failed to parse analysis_plan.json at {eff_plan_p}: {exc}") from exc

    data_paths = list(explicit_data_paths or [])
    if not data_paths and persisted.get("explicit_data_paths"):
        data_paths = [Path(p) for p in persisted["explicit_data_paths"]]

    if only_stage is None:
        _save_resolved_invocation(work_dir, spec["case_id"], case_path, output_dir, eff_plan_p, data_paths)

    ckpts = CheckpointStore(work_dir)
    stage_records: list[dict[str, Any]] = []
    stage_defs = [
        (1, "ingest_align"),
        (2, "clean_audit"),
        (3, "stats_infer"),
        (4, "visualize"),
        (5, "report_verify"),
    ]

    upstream_sha = _compute_inputs_fingerprint(case_path, spec, plan, data_paths)
    patch_p = work_dir / "agent_patch.json"
    patch_sha = _safe_file_sha256(patch_p) if patch_p.is_file() else "none"
    last_seal_report: dict[str, Any] = {}

    def _config_sha_for_stage(sid: int) -> str:
        scoped_plan = {k: plan[k] for k in STAGE_PLAN_KEYS[sid] if k in plan}
        cfg_slice = {
            "stage": sid,
            "scoped_plan": scoped_plan,
            "output_dir": str(output_dir.resolve()) if sid >= 4 else "",
            "patch_sha": patch_sha if sid == 5 else "",
            "full_effective_plan_sha": sha256_json(plan) if sid == 5 else "",
        }
        return sha256_json(cfg_slice)

    for st_id, st_name in stage_defs:
        config_sha = _config_sha_for_stage(st_id)

        if only_stage is not None and st_id != only_stage:
            if st_id < only_stage:
                # FULL-LINEAGE PREDECESSOR CHECK: checks current input fingerprint, scoped plan, output_dir & artifact hashes!
                pred_ok, pred_doc, pred_reason = ckpts.can_resume(
                    st_id, config_sha, upstream_sha, expected_case_id=spec["case_id"]
                )
                if not pred_ok:
                    case_arg = f' --case "{case_path}"' if case_path else ""
                    plan_arg = f' --plan "{eff_plan_p}"' if eff_plan_p else ""
                    dp_args = "".join(f' --data-path "{dp}"' for dp in data_paths)
                    res_cmd = (
                        f'python3 scripts/pipeline_toolkit.py run --from-stage {st_id}'
                        f'{case_arg} --work "{work_dir}" --output "{output_dir}"{plan_arg}{dp_args}'
                    )
                    raise StaleUpstreamCheckpointError(
                        target_stage=only_stage,
                        earliest_dirty_stage=st_id,
                        dirty_stage_name=st_name,
                        reason=pred_reason,
                        resume_command=res_cmd,
                    )
                upstream_sha = str(pred_doc["output_sha256"])
            continue

        allow_ckpt_skip = resume and only_stage is None and (from_stage <= 1 or st_id < from_stage or resume)
        if only_stage is None and resume and st_id >= from_stage and from_stage > 1:
            # Explicit --from-stage N forces recomputation from N onward while allowing < N to resume
            allow_ckpt_skip = False

        if allow_ckpt_skip:
            can_res, cached_doc, _ = ckpts.can_resume(st_id, config_sha, upstream_sha, expected_case_id=spec["case_id"])
            if can_res:
                upstream_sha = str(cached_doc.get("output_sha256", upstream_sha))
                stage_records.append(
                    {
                        "stage_id": st_id,
                        "stage_name": st_name,
                        "resumed_from_checkpoint": True,
                        "summary": cached_doc.get("summary", {}),
                    }
                )
                continue

        ckpts.invalidate_from(st_id + 1)
        if only_stage is not None and only_stage < 5:
            va_file = output_dir / "verification_audit.json"
            if va_file.is_file():
                va_file.unlink()

        started_at = utc_now_iso()
        if st_id == 1:
            out = run_stage1_ingest_align(case_path, work_dir, plan, data_paths)
        elif st_id == 2:
            out = run_stage2_clean_audit(case_path, work_dir, plan)
        elif st_id == 3:
            out = run_stage3_stats_infer(case_path, work_dir, plan)
        elif st_id == 4:
            out = run_stage4_visualize(work_dir, output_dir, plan)
        else:
            out = run_stage5_report_verify(case_path, work_dir, output_dir, plan=plan)
            last_seal_report = out.get("seal_report", {})

        saved_ckpt = ckpts.save(
            stage_id=st_id,
            stage_name=st_name,
            case_id=spec["case_id"],
            status="completed",
            started_at=started_at,
            config_sha=config_sha,
            upstream_sha=upstream_sha,
            artifacts=out["artifacts"],
            summary=out["summary"],
        )
        upstream_sha = str(saved_ckpt["output_sha256"])
        stage_records.append(
            {
                "stage_id": st_id,
                "stage_name": st_name,
                "resumed_from_checkpoint": False,
                "summary": out["summary"],
            }
        )

    final_verif: dict[str, Any] = {}
    verif_file = output_dir / "verification_audit.json"
    if verif_file.is_file() and (only_stage is None or only_stage == 5):
        final_verif = json.loads(verif_file.read_text(encoding="utf-8"))
    if not last_seal_report and (work_dir / "stage5_seal_report.json").is_file():
        try:
            last_seal_report = json.loads((work_dir / "stage5_seal_report.json").read_text(encoding="utf-8"))
        except Exception:
            pass

    dims = final_verif.get("dimensions", {})
    return {
        "case_id": spec["case_id"],
        "stages": stage_records,
        "verification_passed": final_verif.get("passed", False) if (only_stage is None or only_stage == 5) else None,
        "complete_and_verified": final_verif.get("complete_and_verified", False) if (only_stage is None or only_stage == 5) else None,
        "execution_status": dims.get("execution_status"),
        "contract_validity": dims.get("contract_validity"),
        "required_answer_coverage": dims.get("required_answer_coverage"),
        "evidence_integrity": dims.get("evidence_integrity"),
        "unresolved_required_pointers": last_seal_report.get("unresolved_required_fields", []),
        "patch_disposition": last_seal_report.get("patch_disposition", {}),
        "seal_report": last_seal_report,
        "result_json": str(result_path),
        "report_md": str(output_dir / "analysis_report.md"),
    }
