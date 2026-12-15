#!/usr/bin/env python3
"""Unified CLI Toolkit for Task-Bound Scientific Statistical Analysis & Evidence Delivery (v4.0).

Key v4.0 upgrades:
1. Strict separation of `numeric_inventory`, `response_col`, `predictor_cols`, and `group_col`
   (eliminating the Concrete bug where `--features [8 predictors]` filtered `compressive_strength`
   out before outcome binding), with explicit `task_mode` (`grouped_features` vs `continuous_response`),
   negation-aware regression detection (`"do not run regression"` respected), explicit `null` role
   clearing, strict plan/column validation, and scientific `task_completion` gating.
2. Strict explicit `--data`, `--table`, and `--sql` pinning (never silently falling through on typos
   or same-basename collisions) while keeping flat mirrors in `comparison_only_ids` for exact
   row/label/unit mirror verification.
3. Concrete `ln(age)` curvature companion, Grouped 5-Fold CV by 7-ingredient formulation key,
   supported `7 -> 28 day` age contrast, and Liang-Zeger CR1 cluster-robust slope/contrast intervals
   alongside row-level HC3 reference.
4. Pre-plot statistical & contract checkpointing, built-in `finalize_result` on `run`, versioned
   `executed_plan.json` replay support (with toolkit & input SHA-256 verification), lightweight
   zero-bulk-load `preflight` & `profile-db`, CSV contrast/diagnostic exports, and evidence-first
   Markdown reports with navigable relative PNG/SVG/CSV links.
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
import os
import platform
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd
import scipy

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from assumption_and_stats import (  # noqa: E402
    adjust_pvalues,
    analyze_bivariate_association,
    analyze_contingency_table,
    compare_independent_groups,
    compare_paired_columns,
    compute_descriptive_stats,
    extract_frozen_assoc_procedure,
    extract_frozen_group_procedure,
    fit_age_curvature_companion,
    fit_ols_regression_with_diagnostics,
    generate_diagnostic_plots,
    refresh_interpretation_after_adjustment,
    summarize_multiplicity_family,
    synthesize_dataset_findings,
)
from contract_guard import (  # noqa: E402
    append_contract_list_item,
    atomic_write_json,
    can_write_key,
    choose_status,
    discover_case_inputs,
    dumps_strict_json,
    file_sha256_prefix,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    is_sqlite_file,
    project_analysis_to_contract,
    sanitize_for_json,
    save_answer_provenance,
    utc_now_iso,
    validate_against_contract,
)
from data_loader import (  # noqa: E402
    GROUP_NAME_HINTS,
    STRONG_CULTIVAR_SPECIES_NAMES,
    canonicalize_column_stem,
    clean_and_profile_dataset,
    connect_sqlite_readonly,
    ensure_readonly_sql,
    introspect_sqlite_database,
    load_tabular_file,
    make_stable_dataset_id,
    merge_scoped_dictionaries,
    parse_dictionary_from_metadata_files,
    reconcile_and_select_authoritative_datasets,
)

OUTCOME_NAME_PRIORITY = (
    "compressive_strength",
    "concrete_compressive_strength",
    "strength_mpa",
    "strength",
    "outcome",
    "response",
    "yield",
    "efficacy",
    "endpoint",
    "score",
    "target",
)

PLAN_KEY_ALIASES: dict[str, str] = {
    "data_path": "data_path",
    "data": "data_path",
    "database": "data_path",
    "sqlite_path": "data_path",
    "dataset": "data_path",
    "table_name": "table_name",
    "table": "table_name",
    "sql_query": "sql_query",
    "sql": "sql_query",
    "query": "sql_query",
    "obs_key": "obs_key",
    "primary_key": "obs_key",
    "group_col": "group_col",
    "group_by": "group_col",
    "group": "group_col",
    "target_col": "target_col",
    "target": "target_col",
    "outcome": "target_col",
    "response": "target_col",
    "regression_target": "regression_target",
    "feature_cols": "feature_cols",
    "features": "feature_cols",
    "predictors": "feature_cols",
    "dedup_policy": "dedup_policy",
    "estimand_policy": "estimand_policy",
    "task_mode": "task_mode",
    "analyze_all_discovered": "analyze_all_discovered",
    "analyze_all": "analyze_all_discovered",
    "task_mentions_regression": "task_mentions_regression",
    "task_prohibits_regression": "task_prohibits_regression",
    "resolved_data_path": "resolved_data_path",
}

VALID_DEDUP_POLICIES = {"auto", "full_row", "value_only", "id_only", "none"}
VALID_ESTIMAND_POLICIES = {"assumption_gated", "mean_primary", "rank_primary"}
VALID_TASK_MODES = {None, "auto", "grouped_features", "continuous_response", "paired_comparison", "contingency_only", "exploratory"}

NEGATED_REGRESSION_PATTERNS = [
    re.compile(
        r"\b(?:do\s+not|don't|never|no|without|skip|avoid|forbid|prohibit)\s+"
        r"(?:[a-z_-]+\s+){0,4}?(?:regression|regressions|ols)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:不做|无需|不要|禁止|避免)[^。；\n]{0,16}(?:回归|OLS)", re.IGNORECASE),
]
POSITIVE_REGRESSION_PATTERNS = [
    re.compile(r"\b(?:regression|ols|multivariable\s+linear|linear\s+model)\b", re.IGNORECASE),
    re.compile(r"(?:多元线性回归|线性回归|回归模型|回归分析)"),
]


class PlanValidationError(ValueError):
    """Raised when `--plan` or explicit CLI role/source bindings are invalid or contradictory."""


def collect_environment_manifest(seed: int = 42) -> dict[str, Any]:
    return {
        "timestamp_utc": utc_now_iso(),
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "random_seed": seed,
        "toolkit_sha256_16": file_sha256_prefix(Path(__file__).resolve()),
        "packages": {
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "pandas": pd.__version__,
            "matplotlib": matplotlib.__version__,
            "sqlite3": sqlite3.sqlite_version,
        },
    }


def _detect_task_regression_intent(task_md: str) -> tuple[bool, bool]:
    """Return (task_mentions_regression, task_prohibits_regression) with negation stripping."""
    if not task_md:
        return False, False
    prohibits = any(p.search(task_md) for p in NEGATED_REGRESSION_PATTERNS)
    scrubbed = task_md
    for pat in NEGATED_REGRESSION_PATTERNS:
        scrubbed = pat.sub(" ", scrubbed)
    mentions_pos = any(p.search(scrubbed) for p in POSITIVE_REGRESSION_PATTERNS)
    if prohibits and not mentions_pos:
        return False, True
    return mentions_pos, prohibits


def _parse_cli_nullable_str(val: str | None) -> tuple[bool, str | None]:
    """Distinguish omitted CLI flag (`None`) from explicit role-clearing `'null'`/`'none'`/`''`."""
    if val is None:
        return False, None
    s = val.strip()
    if s.lower() in {"", "null", "none"}:
        return True, None
    return True, s


def _resolve_case_relative_data_path(
    raw_data_path: str,
    case_path: Path | None,
    extra_roots: list[Path] | None = None,
) -> str:
    p = Path(raw_data_path)
    if p.is_absolute():
        if not p.is_file():
            raise PlanValidationError(f"Explicitly requested data_path does not exist: {raw_data_path}")
        return str(p.resolve())

    search_dirs: list[Path] = []
    if case_path and case_path.is_file():
        search_dirs.append(case_path.resolve().parent)
    for er in extra_roots or []:
        if er.exists():
            search_dirs.append(er.resolve() if er.is_dir() else er.resolve().parent)
    for std in (Path.cwd(), Path("/input"), Path("/app/environment")):
        if std.is_dir() and std.resolve() not in search_dirs:
            search_dirs.append(std.resolve())

    matches: list[Path] = []
    for sdir in search_dirs:
        cand = (sdir / p).resolve()
        if cand.is_file() and cand not in matches:
            matches.append(cand)
    if not matches:
        raise PlanValidationError(
            f"Explicitly requested data_path {raw_data_path!r} not found relative to case/input directories {[str(d) for d in search_dirs]}."
        )
    return str(matches[0])


def _apply_validated_plan_dict(plan: dict[str, Any], raw_dict: dict[str, Any], source_name: str, strict_keys: bool) -> None:
    for raw_k, raw_v in raw_dict.items():
        if raw_k.startswith("_"):
            continue
        if raw_k not in PLAN_KEY_ALIASES:
            if strict_keys:
                raise PlanValidationError(
                    f"Unknown key {raw_k!r} in {source_name}; allowed keys: {sorted(PLAN_KEY_ALIASES.keys())}"
                )
            continue
        dst_k = PLAN_KEY_ALIASES[raw_k]

        # Explicit null in plan/CLI clears inherited role!
        if raw_v is None:
            if dst_k == "dedup_policy":
                plan[dst_k] = "auto"
            elif dst_k == "estimand_policy":
                plan[dst_k] = "assumption_gated"
            elif dst_k == "analyze_all_discovered":
                plan[dst_k] = False
            else:
                plan[dst_k] = None
                if dst_k == "data_path":
                    plan["resolved_data_path"] = None
            continue

        if dst_k in {"data_path", "resolved_data_path", "table_name", "sql_query", "obs_key", "group_col", "target_col", "regression_target"}:
            if not isinstance(raw_v, str):
                raise PlanValidationError(f"Key {raw_k!r} in {source_name} must be string or null, got {type(raw_v).__name__}")
            s_v = raw_v.strip()
            plan[dst_k] = s_v if s_v else None
            if dst_k == "data_path" and not s_v:
                plan["resolved_data_path"] = None
        elif dst_k == "feature_cols":
            if not isinstance(raw_v, list) or not all(isinstance(x, str) and x.strip() for x in raw_v):
                raise PlanValidationError(f"Key {raw_k!r} in {source_name} must be a list of non-empty column name strings or null.")
            cleaned_f = [x.strip() for x in raw_v]
            if len(set(cleaned_f)) != len(cleaned_f):
                dups = sorted({x for x in cleaned_f if cleaned_f.count(x) > 1})
                raise PlanValidationError(f"Duplicate column name(s) in {raw_k!r} ({source_name}): {dups}")
            plan["feature_cols"] = cleaned_f
        elif dst_k == "dedup_policy":
            if not isinstance(raw_v, str) or raw_v.strip() not in VALID_DEDUP_POLICIES:
                raise PlanValidationError(f"Invalid dedup_policy {raw_v!r} in {source_name}; expected {sorted(VALID_DEDUP_POLICIES)}")
            plan["dedup_policy"] = raw_v.strip()
        elif dst_k == "estimand_policy":
            if not isinstance(raw_v, str) or raw_v.strip() not in VALID_ESTIMAND_POLICIES:
                raise PlanValidationError(f"Invalid estimand_policy {raw_v!r} in {source_name}; expected {sorted(VALID_ESTIMAND_POLICIES)}")
            plan["estimand_policy"] = raw_v.strip()
        elif dst_k == "task_mode":
            if not isinstance(raw_v, str) or raw_v.strip() not in {m for m in VALID_TASK_MODES if m is not None}:
                raise PlanValidationError(f"Invalid task_mode {raw_v!r} in {source_name}")
            plan["task_mode"] = None if raw_v.strip() == "auto" else raw_v.strip()
        elif dst_k in {"analyze_all_discovered", "task_mentions_regression", "task_prohibits_regression"}:
            if not isinstance(raw_v, bool):
                raise PlanValidationError(f"Key {raw_k!r} in {source_name} must be boolean, got {type(raw_v).__name__}")
            plan[dst_k] = raw_v


def resolve_execution_plan(
    spec: dict[str, Any],
    case_path: Path | None = None,
    extra_roots: list[Path] | None = None,
    plan_path: Path | None = None,
    cli_overrides: dict[str, tuple[bool, Any]] | None = None,
) -> dict[str, Any]:
    """Validate & bind instructions from `case.json`, `task.md`, `--plan` (including `executed_plan.json`), and CLI."""
    plan: dict[str, Any] = {
        "data_path": None,
        "resolved_data_path": None,
        "table_name": None,
        "sql_query": None,
        "obs_key": None,
        "group_col": None,
        "target_col": None,
        "regression_target": None,
        "feature_cols": None,
        "dedup_policy": "auto",
        "estimand_policy": "assumption_gated",
        "task_mode": None,
        "analyze_all_discovered": False,
        "task_mentions_regression": False,
        "task_prohibits_regression": False,
    }

    # 1. Extract optional structured hints from `case.json` (non-strict key set because case.json has contract keys)
    cdata = spec.get("case_data", {}) or {}
    case_role_subset = {
        k: cdata[k]
        for k in (
            "data_path", "database", "sqlite_path", "dataset",
            "table", "table_name", "sql", "query",
            "obs_key", "primary_key", "group_col", "group_by",
            "target_col", "outcome", "response", "regression_target",
            "features", "predictors", "dedup_policy", "estimand_policy", "task_mode",
        )
        if k in cdata and cdata[k] is not None
    }
    _apply_validated_plan_dict(plan, case_role_subset, "case.json", strict_keys=False)

    # 2. Parse task.md with negation awareness!
    task_md = spec.get("task_md") or ""
    mentions_reg, prohibits_reg = _detect_task_regression_intent(task_md)
    plan["task_mentions_regression"] = mentions_reg
    plan["task_prohibits_regression"] = prohibits_reg
    tlow = task_md.lower()
    if any(p in tlow for p in ("mean comparison", "compare group means", "welch anova", "均值比较", "比较各组均值")) and "rank" not in tlow:
        # Keep assumption_gated unless task explicitly demands mean-primary; record hint
        plan.setdefault("_task_mentions_means", True)

    # 3. Validate supplied `--plan` file strictly (supports both flat user plans AND `executed_plan.json` envelopes!)
    if plan_path is not None:
        if not plan_path.is_file():
            raise PlanValidationError(f"Supplied --plan file not found: {plan_path}")
        try:
            loaded_raw = json.loads(plan_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise PlanValidationError(f"Malformed JSON in --plan file {plan_path}: {exc}") from exc
        if not isinstance(loaded_raw, dict):
            raise PlanValidationError(f"Root of --plan file {plan_path} must be a JSON object, got {type(loaded_raw).__name__}")

        # Unwrap versioned `executed_plan.json` envelope seamlessly for deterministic replay!
        if "resolved_plan" in loaded_raw and isinstance(loaded_raw["resolved_plan"], dict):
            inner_plan = {k: v for k, v in loaded_raw["resolved_plan"].items() if not k.startswith("_")}
            _apply_validated_plan_dict(plan, inner_plan, f"{plan_path.name}::resolved_plan", strict_keys=True)
            plan["_replayed_from_executed_plan"] = True
            plan["_recorded_input_fingerprints"] = loaded_raw.get("input_fingerprints")
            plan["_recorded_toolkit_sha256_16"] = loaded_raw.get("toolkit_sha256_16")
        else:
            _apply_validated_plan_dict(plan, loaded_raw, str(plan_path), strict_keys=True)

    # 4. Apply CLI overrides (preserving explicit `null` clearing vs omitted flags!)
    if cli_overrides:
        explicit_cli_dict: dict[str, Any] = {}
        for k, (was_provided, val) in cli_overrides.items():
            if was_provided:
                explicit_cli_dict[k] = val
        if explicit_cli_dict:
            _apply_validated_plan_dict(plan, explicit_cli_dict, "CLI flags", strict_keys=True)

    # 5. Resolve case-relative `data_path` cleanly and fail immediately if nonexistent
    if plan.get("data_path"):
        plan["resolved_data_path"] = _resolve_case_relative_data_path(
            str(plan["data_path"]), case_path=case_path, extra_roots=extra_roots
        )
    else:
        plan["resolved_data_path"] = None

    return plan


def _bind_outcome_column(
    full_numeric_inventory: list[str],
    explicit_target: str | None,
    task_md: str = "",
) -> tuple[str | None, str]:
    """Bind continuous outcome column against FULL numeric inventory (never narrowed by predictor lists!)."""
    if explicit_target is not None:
        if explicit_target in full_numeric_inventory:
            return explicit_target, "explicit_target_bound"
        return None, f"explicit_target_unavailable:{explicit_target}"

    for hint in OUTCOME_NAME_PRIORITY:
        exact_hits = [col for col in full_numeric_inventory if canonicalize_column_stem(col) == hint or col.lower() == hint]
        if len(exact_hits) == 1:
            return exact_hits[0], f"semantic_outcome_exact:{hint}"
        sub_hits = [col for col in full_numeric_inventory if hint in col.lower()]
        if len(sub_hits) == 1:
            return sub_hits[0], f"semantic_outcome_match:{hint}"

    # Check if task.md explicitly labels an outcome/response/target column
    tlow = (task_md or "").lower()
    mentioned = [col for col in full_numeric_inventory if len(col) >= 4 and re.search(rf"(?<![a-z0-9_]){re.escape(col.lower())}(?![a-z0-9_])", tlow)]
    if len(mentioned) == 1:
        return mentioned[0], "unambiguous_task_mentioned_outcome"

    if len(full_numeric_inventory) >= 2:
        return full_numeric_inventory[-1], "fallback_last_numeric_column_undeclared_target"
    return None, "unavailable"


def _select_primary_group_column(cat_cols: list[str], col_profiles: list[dict[str, Any]], task_md: str = "") -> list[str]:
    """Pick the authoritative grouping column rather than running omnibus families over every joined metadata column."""
    if len(cat_cols) <= 1:
        return cat_cols
    tlow = (task_md or "").lower()
    cp_map = {cp["column"]: cp for cp in col_profiles}

    def _g_rank(c: str) -> tuple[int, int, int, int]:
        cl = c.strip().lower()
        stem = canonicalize_column_stem(c)
        is_strong = int(cl in STRONG_CULTIVAR_SPECIES_NAMES or stem in {"cultivar", "species"})
        in_task = int(len(cl) >= 3 and bool(re.search(rf"(?<![a-z0-9_]){re.escape(cl)}(?![a-z0-9_])", tlow)))
        is_hint = int(cl in GROUP_NAME_HINTS or stem in GROUP_NAME_HINTS)
        n_valid = int(cp_map.get(c, {}).get("n_valid", 0))
        return (is_strong, in_task, is_hint, n_valid)

    ranked = sorted(cat_cols, key=_g_rank, reverse=True)
    return [ranked[0]]


def analyze_cleaned_dataset(
    prof: dict[str, Any],
    figures_dir: Path | None,
    seed: int = 42,
    task_md: str = "",
    explicit_group_col: str | None = None,
    explicit_target_col: str | None = None,
    explicit_features: list[str] | None = None,
    explicit_paired: tuple[str, str] | None = None,
    explicit_reg_target: str | None = None,
    explicit_predictors: list[str] | None = None,
    explicit_contingency: tuple[str, str] | None = None,
    explicit_task_mode: str | None = None,
    estimand_policy: str = "assumption_gated",
    task_mentions_regression: bool = False,
    task_prohibits_regression: bool = False,
    render_plots: bool = True,
) -> dict[str, Any]:
    """Run task-bound statistical suite with strict separation of inventory, response, predictors & group roles."""
    df = prof["clean_dataframe"]
    ds_id = prof["dataset_id"]
    row_locator_map = prof.get("row_locator_map") or []
    cp_by_name = {cp["column"]: cp for cp in prof["column_profiles"]}
    parent_to_norm = {
        cp["parent_column"]: cp["column"]
        for cp in prof["column_profiles"]
        if cp.get("parent_column")
    }
    unit_map = {cp["column"]: cp.get("unit") for cp in prof["column_profiles"]}
    detected_family = (prof.get("variant_verification") or {}).get("detected_family")

    # Full numeric inventories — NEVER overwritten by predictor lists!
    numeric_inventory = [
        cp["column"]
        for cp in prof["column_profiles"]
        if cp["scale"] in {"continuous_numeric", "ordinal_or_discrete_numeric"} and cp["n_valid"] >= 1
    ]
    inferential_numeric_inventory = [
        cp["column"]
        for cp in prof["column_profiles"]
        if cp["scale"] in {"continuous_numeric", "ordinal_or_discrete_numeric"} and cp["n_valid"] >= 3
    ]
    cat_inventory = [
        cp["column"]
        for cp in prof["column_profiles"]
        if cp["scale"] in {"binary_categorical", "multi_categorical"} and 2 <= cp["n_unique"] <= 15
    ]

    binding_errors: list[str] = []
    column_resolutions: dict[str, str] = {}

    def _resolve_col(raw_name: str, role_name: str, require_numeric: bool = False, require_group: bool = False) -> str | None:
        resolved = raw_name
        if raw_name not in df.columns:
            if raw_name in parent_to_norm:
                resolved = parent_to_norm[raw_name]
                column_resolutions[raw_name] = resolved
            else:
                ci_hits = [c for c in df.columns if c.lower() == raw_name.lower() or canonicalize_column_stem(c) == canonicalize_column_stem(raw_name)]
                if len(ci_hits) == 1:
                    resolved = ci_hits[0]
                    column_resolutions[raw_name] = resolved
                else:
                    binding_errors.append(
                        f"Invalid {role_name} {raw_name!r}: column does not exist in `{prof['table_name']}` (available: {list(df.columns)})."
                    )
                    return None
        elif raw_name in parent_to_norm:
            resolved = parent_to_norm[raw_name]
            column_resolutions[raw_name] = resolved

        cp = cp_by_name.get(resolved, {})
        sc = cp.get("scale")
        if sc == "quarantined_incompatible_units":
            binding_errors.append(f"Requested {role_name} {raw_name!r} is quarantined due to incompatible mixed physical units.")
            return None
        if sc == "all_missing" or cp.get("n_valid", 0) == 0:
            binding_errors.append(f"Requested {role_name} {raw_name!r} contains 0 valid observations.")
            return None
        if require_numeric:
            if resolved not in inferential_numeric_inventory:
                binding_errors.append(
                    f"Requested numeric {role_name} {raw_name!r} (resolved={resolved!r}, scale={sc!r}, n_valid={cp.get('n_valid')}) "
                    "is not an inferential numeric column with >=3 valid observations."
                )
                return None
        if require_group:
            n_lv = int(df[resolved].dropna().nunique())
            if n_lv < 2 or n_lv > 25:
                binding_errors.append(
                    f"Requested grouping column {raw_name!r} (resolved={resolved!r}) has {n_lv} distinct non-null levels (expected 2..25)."
                )
                return None
        return resolved

    bound_group_col = _resolve_col(explicit_group_col, "group_col", require_group=True) if explicit_group_col else None
    raw_resp_req = explicit_reg_target if explicit_reg_target is not None else (
        explicit_target_col if (explicit_target_col and not explicit_group_col) else None
    )
    bound_response_col = _resolve_col(raw_resp_req, "target_col", require_numeric=True) if raw_resp_req else None

    bound_single_group_target: str | None = None
    if explicit_group_col and explicit_target_col:
        if explicit_features:
            non_target_feats = [f for f in explicit_features if f != explicit_target_col]
            if non_target_feats:
                binding_errors.append(
                    f"Conflicting role bindings: group_col={explicit_group_col!r}, target_col={explicit_target_col!r}, "
                    f"and multi-column feature_cols={explicit_features!r}. Omit target_col for multi-feature group comparisons "
                    "or omit group_col for continuous-response regression."
                )
        bound_single_group_target = _resolve_col(explicit_target_col, "target_col", require_numeric=True)

    raw_feat_list = explicit_predictors if explicit_predictors is not None else explicit_features
    resolved_requested_features: list[str] | None = None
    if raw_feat_list is not None:
        if len(raw_feat_list) == 0:
            binding_errors.append("Requested feature_cols / predictors list cannot be empty.")
        else:
            if len(set(raw_feat_list)) != len(raw_feat_list):
                dups = sorted({x for x in raw_feat_list if raw_feat_list.count(x) > 1})
                binding_errors.append(f"Duplicate column names in requested features/predictors: {dups}")
            acc_f: list[str] = []
            for f_raw in raw_feat_list:
                rf = _resolve_col(f_raw, "feature/predictor", require_numeric=True)
                if rf and rf not in acc_f:
                    acc_f.append(rf)
            resolved_requested_features = acc_f

    if bound_group_col and bound_single_group_target and bound_group_col == bound_single_group_target:
        binding_errors.append(f"Conflicting bindings: group_col and target_col both resolved to {bound_group_col!r}.")

    if binding_errors:
        raise PlanValidationError("; ".join(binding_errors))

    # Determine explicit `task_mode` and expected analysis inventory BEFORE computing!
    if explicit_task_mode:
        task_mode = explicit_task_mode
    elif explicit_paired:
        task_mode = "paired_comparison"
    elif explicit_contingency and not bound_group_col and not bound_response_col:
        task_mode = "contingency_only"
    elif bound_group_col is not None:
        task_mode = "grouped_features"
    elif bound_response_col is not None or explicit_reg_target is not None:
        task_mode = "continuous_response"
    elif detected_family in {"UCI_Iris_150", "UCI_Wine_178"} or (
        bool(cat_inventory) and not task_mentions_regression and detected_family != "UCI_Concrete_1030"
    ):
        task_mode = "grouped_features"
    elif detected_family == "UCI_Concrete_1030" or task_mentions_regression or (not cat_inventory and len(inferential_numeric_inventory) >= 2):
        task_mode = "continuous_response"
    else:
        task_mode = "exploratory"

    response_binding_reason = "not_applicable"
    planned_group_cols: list[str] = []
    planned_group_features: list[str] = []
    planned_predictors: list[str] = []
    run_regression_flag = False

    if task_mode == "grouped_features":
        planned_group_cols = [bound_group_col] if bound_group_col else _select_primary_group_column(cat_inventory, prof["column_profiles"], task_md=task_md)
        if not planned_group_cols:
            raise PlanValidationError("Task mode 'grouped_features' requires at least one valid categorical grouping column.")
        g_main = planned_group_cols[0]
        if bound_single_group_target:
            planned_group_features = [bound_single_group_target]
        elif resolved_requested_features is not None:
            planned_group_features = [c for c in resolved_requested_features if c != g_main]
        else:
            planned_group_features = [c for c in inferential_numeric_inventory if c != g_main]
        if not planned_group_features:
            raise PlanValidationError(f"No valid numeric feature columns available to compare across group {g_main!r}.")
        run_regression_flag = False

    elif task_mode == "continuous_response":
        if bound_response_col is not None:
            response_binding_reason = "explicit_target_bound"
        else:
            # Never fall back to last numeric column if a target was explicitly requested (already caught above);
            # for undeclared response, bind against FULL inferential_numeric_inventory!
            bound_response_col, response_binding_reason = _bind_outcome_column(
                inferential_numeric_inventory, None, task_md=task_md
            )
            if not bound_response_col:
                raise PlanValidationError("Could not bind a valid numeric response column for continuous_response analysis.")
        if resolved_requested_features is not None:
            planned_predictors = [c for c in resolved_requested_features if c != bound_response_col]
        else:
            planned_predictors = [c for c in inferential_numeric_inventory if c != bound_response_col]
        if not planned_predictors:
            raise PlanValidationError(
                f"Continuous-response analysis for target {bound_response_col!r} requires at least 1 distinct numeric predictor."
            )
        run_regression_flag = not task_prohibits_regression

    resolved_bindings = {
        "task_mode": task_mode,
        "estimand_policy": estimand_policy,
        "group_columns": planned_group_cols,
        "group_features": planned_group_features,
        "response_column": bound_response_col,
        "response_binding_reason": response_binding_reason,
        "predictor_columns": planned_predictors,
        "regression_scheduled": run_regression_flag,
        "column_resolutions": column_resolutions,
    }

    # 1. Complete Descriptive Statistics across full numeric inventory (including response + all predictors/features!)
    descriptives: dict[str, Any] = {}
    full_outlier_ledger: dict[str, list[dict[str, Any]]] = {}
    for ncol in numeric_inventory:
        d_rec = compute_descriptive_stats(
            df[ncol],
            unit=unit_map.get(ncol),
            seed=seed,
            include_all_outliers=True,
            row_locator_map=row_locator_map,
        )
        if isinstance(d_rec.get("outliers"), dict) and "all_flagged_rows" in d_rec["outliers"]:
            full_outlier_ledger[ncol] = d_rec["outliers"].pop("all_flagged_rows")
        descriptives[ncol] = d_rec

    # 2. Group Comparisons (k=2 and k>=3) + Uniform Omnibus Holm/BH + Global Cross-Feature Contrast Holm/BH
    group_tests: list[dict[str, Any]] = []
    if task_mode in {"grouped_features", "exploratory"}:
        g_loop = planned_group_cols if task_mode == "grouped_features" else _select_primary_group_column(cat_inventory, prof["column_profiles"], task_md=task_md)
        for gcol in g_loop:
            if gcol not in df.columns:
                continue
            targets_for_g = (
                planned_group_features
                if task_mode == "grouped_features"
                else [c for c in (resolved_requested_features or inferential_numeric_inventory) if c != gcol]
            )
            family_indices: list[int] = []
            family_raw_ps: list[float | None] = []
            for tcol in targets_for_g:
                res = compare_independent_groups(
                    df,
                    group_col=gcol,
                    target_col=tcol,
                    unit=unit_map.get(tcol),
                    estimand_policy=estimand_policy,
                    include_posthoc=True,
                    row_locator_map=row_locator_map,
                    seed=seed,
                )
                idx = len(group_tests)
                group_tests.append(res)
                family_indices.append(idx)
                family_raw_ps.append(res.get("p_value") if res.get("status") == "ok" else None)

            mult_g = summarize_multiplicity_family(family_raw_ps)
            for pos, g_idx in enumerate(family_indices):
                group_tests[g_idx]["multiplicity_family_name"] = f"omnibus_features_by_{gcol}"
                group_tests[g_idx]["planned_family_size_m"] = mult_g["planned_family_size_m"]
                group_tests[g_idx]["testable_family_size_m"] = mult_g["testable_family_size_m"]
                group_tests[g_idx]["untestable_excluded_count"] = mult_g["untestable_excluded_count"]
                group_tests[g_idx]["missing_test_handling"] = mult_g["missing_test_handling"]
                group_tests[g_idx]["primary_multiplicity_correction"] = (
                    "Benjamini-Hochberg_FDR" if mult_g["planned_family_size_m"] > 1 else "singleton_family_unadjusted"
                )
                group_tests[g_idx]["family_p_holm"] = mult_g["holm"][pos]
                group_tests[g_idx]["family_p_bh_fdr"] = mult_g["bh_fdr"][pos]
                group_tests[g_idx]["adjusted_p_value"] = mult_g["bh_fdr"][pos] if mult_g["planned_family_size_m"] > 1 else None
                if mult_g["planned_family_size_m"] > 1:
                    refresh_interpretation_after_adjustment(group_tests[g_idx])

            all_contrast_refs: list[dict[str, Any]] = []
            all_contrast_raw_ps: list[float | None] = []
            for g_idx in family_indices:
                for ph in group_tests[g_idx].get("posthoc_pairwise", []) or []:
                    all_contrast_refs.append(ph)
                    all_contrast_raw_ps.append(ph.get("p_raw_selected"))
            if len(all_contrast_refs) > 3:
                mult_glob = summarize_multiplicity_family(all_contrast_raw_ps)
                for c_pos, ph_ref in enumerate(all_contrast_refs):
                    ph_ref["global_contrast_planned_m"] = mult_glob["planned_family_size_m"]
                    ph_ref["global_contrast_family_m"] = mult_glob["testable_family_size_m"]
                    ph_ref["p_holm_all_contrasts"] = mult_glob["holm"][c_pos]
                    ph_ref["p_bh_all_contrasts"] = mult_glob["bh_fdr"][c_pos]

    # 3. Paired Comparison
    paired_tests: list[dict[str, Any]] = []
    if explicit_paired:
        pa = _resolve_col(explicit_paired[0], "paired[0]", require_numeric=True)
        pb = _resolve_col(explicit_paired[1], "paired[1]", require_numeric=True)
        if not pa or not pb:
            raise PlanValidationError("; ".join(binding_errors))
        paired_tests.append(compare_paired_columns(df, pa, pb, unit=unit_map.get(pa), seed=seed))

    # 4. Continuous Bivariate Associations & Multivariable QR-OLS (+ Cluster CR1 + ln(Age) Curvature Companion!)
    associations: list[dict[str, Any]] = []
    regression_result: dict[str, Any] | None = None

    if task_mode == "continuous_response" and bound_response_col:
        assoc_pairs = [(x, bound_response_col) for x in planned_predictors]
        force_spearman_family = (detected_family == "UCI_Concrete_1030") or any(
            not descriptives.get(x, {}).get("normality", {}).get("normality_not_rejected", True)
            for x in planned_predictors
        )
    elif task_mode == "exploratory" and len(inferential_numeric_inventory) >= 2 and len(inferential_numeric_inventory) <= 6:
        assoc_pairs = list(itertools.combinations(inferential_numeric_inventory, 2))
        force_spearman_family = False
    else:
        assoc_pairs = []
        force_spearman_family = False

    if assoc_pairs:
        raw_assoc_ps: list[float | None] = []
        assoc_indices: list[int] = []
        for xcol, ycol in assoc_pairs:
            ares = analyze_bivariate_association(
                df,
                x_col=xcol,
                y_col=ycol,
                x_unit=unit_map.get(xcol),
                y_unit=unit_map.get(ycol),
                prefer_spearman=force_spearman_family,
                seed=seed,
            )
            pos_a = len(associations)
            associations.append(ares)
            assoc_indices.append(pos_a)
            p_for_fam = (
                ares["spearman"]["p_value"]
                if (ares.get("status") == "ok" and force_spearman_family)
                else (ares.get("p_value") if ares.get("status") == "ok" else None)
            )
            raw_assoc_ps.append(p_for_fam)

        mult_a = summarize_multiplicity_family(raw_assoc_ps)
        fam_label = (
            f"spearman_response_vs_{len(assoc_pairs)}_predictors"
            if force_spearman_family
            else f"pairwise_associations_m{len(assoc_pairs)}"
        )
        for k_i, pos_a in enumerate(assoc_indices):
            associations[pos_a]["multiplicity_family_name"] = fam_label
            associations[pos_a]["planned_family_size_m"] = mult_a["planned_family_size_m"]
            associations[pos_a]["testable_family_size_m"] = mult_a["testable_family_size_m"]
            associations[pos_a]["untestable_excluded_count"] = mult_a["untestable_excluded_count"]
            associations[pos_a]["family_p_holm"] = mult_a["holm"][k_i]
            associations[pos_a]["family_p_bh_fdr"] = mult_a["bh_fdr"][k_i]
            associations[pos_a]["adjusted_p_value"] = mult_a["bh_fdr"][k_i] if mult_a["planned_family_size_m"] > 1 else None
            if mult_a["planned_family_size_m"] > 1:
                refresh_interpretation_after_adjustment(associations[pos_a])

    if run_regression_flag and bound_response_col and planned_predictors:
        # Identify positive curing-age column and 7-ingredient formulation cluster keys if present!
        age_candidates = [
            c for c in planned_predictors if canonicalize_column_stem(c) in {"age", "curing_age", "age_day"}
        ]
        age_col_bound = age_candidates[0] if len(age_candidates) == 1 else None
        ingredient_cols = [c for c in planned_predictors if c != age_col_bound] if age_col_bound else []

        cluster_series: pd.Series | None = None
        cluster_name: str | None = None
        if age_col_bound and len(ingredient_cols) >= 2:
            ing_df = df[ingredient_cols].apply(pd.to_numeric, errors="coerce").round(4)
            key_tuples = pd.Series(list(ing_df.itertuples(index=False, name=None)), index=df.index)
            n_uniq_ing = int(key_tuples.nunique())
            # Use formulation-cluster CR1 covariance whenever shared formulations repeat across ages/specimens!
            if 5 <= n_uniq_ing < int(0.95 * len(df)):
                cluster_series = key_tuples
                cluster_name = f"ingredient_formulation({len(ingredient_cols)}_components)"

        regression_result = fit_ols_regression_with_diagnostics(
            df,
            target_col=bound_response_col,
            predictor_cols=planned_predictors,
            target_unit=unit_map.get(bound_response_col),
            unit_map=unit_map,
            cluster_ids=cluster_series,
            cluster_key_name=cluster_name,
            row_locator_map=row_locator_map,
            seed=seed,
        )
        if regression_result:
            regression_result["target_binding_source"] = response_binding_reason
            if age_col_bound and regression_result.get("status") == "ok" and regression_result.get("design") == "multiple_linear_regression":
                curv_companion = fit_age_curvature_companion(
                    df=df,
                    raw_ols=regression_result,
                    age_col=age_col_bound,
                    ingredient_cols=ingredient_cols,
                    cluster_ids=cluster_series,
                    cluster_key_name=cluster_name,
                    unit_map=unit_map,
                    row_locator_map=row_locator_map,
                    seed=seed,
                )
                if curv_companion.get("status") == "ok":
                    regression_result["age_curvature_companion"] = curv_companion

    # 5. Categorical Contingency Analysis (only when explicitly requested or non-metadata exploratory)
    contingency_tests: list[dict[str, Any]] = []
    if explicit_contingency:
        ca = _resolve_col(explicit_contingency[0], "contingency[0]", require_group=True)
        cb = _resolve_col(explicit_contingency[1], "contingency[1]", require_group=True)
        if not ca or not cb:
            raise PlanValidationError("; ".join(binding_errors))
        contingency_tests.append(analyze_contingency_table(df, ca, cb, seed=seed))
    elif task_mode == "exploratory" and len(cat_inventory) >= 2:
        alias_lin = prof.get("alias_lineage") or {}
        non_meta_cats = [c for c in cat_inventory if c.lower() not in alias_lin]
        for ca, cb in list(itertools.combinations(non_meta_cats[:3], 2)):
            cres = analyze_contingency_table(df, ca, cb, seed=seed)
            if cres.get("status") == "ok":
                contingency_tests.append(cres)

    # 6. Frozen-Procedure Replicate, Formulation-Cluster & Conflict Sensitivity Analysis
    dedup_sensitivity: dict[str, Any] | None = None
    dup_info = prof["duplicate_audit"]
    meas_sig_cols = [c for c in dup_info.get("measurement_signature_columns", []) if c in df.columns]
    n_retained_ties = int(dup_info.get("retained_distinct_or_unkeyed_identical_measurements", 0))
    conflict_idxs = list(dup_info.get("conflicting_same_id_row_indices", []))
    c_grain = dup_info.get("concrete_grain_audit")

    if n_retained_ties > 0 or conflict_idxs or c_grain:
        alt_frames: list[tuple[str, pd.DataFrame, str]] = []
        if n_retained_ties > 0 and meas_sig_cols:
            alt_frames.append(
                (
                    "unique_measurement_records",
                    df.drop_duplicates(subset=meas_sig_cols, keep="first").reset_index(drop=True),
                    "deduplicating_excess_identical_full_measurement_rows",
                )
            )
        if conflict_idxs:
            valid_c = [i for i in conflict_idxs if i in df.index]
            if valid_c:
                alt_frames.append(
                    (
                        "conflicting_ids_excluded",
                        df.drop(index=valid_c).reset_index(drop=True),
                        "excluding_conflicting_same_key_observations",
                    )
                )
        if c_grain and regression_result and regression_result.get("status") == "ok":
            preds_c = regression_result["predictors"]
            tcol_c = regression_result["target_col"]
            if all(c in df.columns for c in preds_c + [tcol_c]) and c_grain.get("same_formulation_age_replicate_rows", 0) > 0:
                df_cluster_mean = df.groupby(preds_c, as_index=False, dropna=False)[tcol_c].mean()
                alt_frames.append(
                    (
                        "formulation_age_cluster_means",
                        df_cluster_mean,
                        "reweighting_observations_to_equal_formulation_age_cell_means_changes_R2_estimand",
                    )
                )

        checks_cmp: list[dict[str, Any]] = []
        invariance_flags: list[bool] = []

        for alt_name, df_alt, change_driver in alt_frames:
            # Frozen-procedure group comparisons (`include_posthoc=False` avoids 39x redundant pairwise bootstraps!)
            ok_gt_list = [g for g in group_tests if g.get("status") == "ok"]
            if ok_gt_list and all(g["group_col"] in df_alt.columns for g in ok_gt_list):
                alt_frozen_ps: list[float | None] = []
                alt_frozen_tuples: list[tuple[float | None, float | None, list[float | None]]] = []
                for gt in ok_gt_list:
                    gt_d = compare_independent_groups(
                        df_alt,
                        gt["group_col"],
                        gt["target_col"],
                        unit=gt.get("unit"),
                        estimand_policy=estimand_policy,
                        include_posthoc=False,
                        seed=seed,
                        run_sensitivity=False,
                    )
                    fp, feff, fci = extract_frozen_group_procedure(gt_d, gt["test_name"], gt["effect_size_name"])
                    alt_frozen_tuples.append((fp, feff, fci))
                    alt_frozen_ps.append(fp)

                alt_bh = adjust_pvalues(alt_frozen_ps, method="bh") if len(ok_gt_list) > 1 else alt_frozen_ps

                for idx_g, (gt, (fp, alt_eff, alt_ci)) in enumerate(zip(ok_gt_list, alt_frozen_tuples)):
                    p_base_ref = gt.get("adjusted_p_value") if gt.get("adjusted_p_value") is not None else gt.get("p_value")
                    p_alt_ref = alt_bh[idx_g] if len(ok_gt_list) > 1 else fp
                    if p_base_ref is not None and p_alt_ref is not None:
                        same_sig: bool | None = (p_base_ref < 0.05) == (p_alt_ref < 0.05)
                        invariance_flags.append(bool(same_sig))
                    else:
                        same_sig = None
                    checks_cmp.append(
                        {
                            "alternate_grain": alt_name,
                            "change_driver": change_driver,
                            "n_baseline": int(len(df)),
                            "n_alternate": int(len(df_alt)),
                            "analysis_type": "group_comparison",
                            "procedure_frozen": gt["test_name"],
                            "test": f"{gt['target_col']} by {gt['group_col']}",
                            "estimand": gt["effect_size_name"],
                            "effect_baseline": gt["effect_size_value"],
                            "effect_alternate": alt_eff,
                            "effect_delta": round(float(alt_eff) - float(gt["effect_size_value"]), 6)
                            if (alt_eff is not None and gt["effect_size_value"] is not None)
                            else None,
                            "ci_95_baseline": gt["ci_95"],
                            "ci_95_alternate": alt_ci,
                            "p_eval_baseline": p_base_ref,
                            "p_eval_alternate": p_alt_ref,
                            "decision_invariant_0_05": same_sig,
                        }
                    )

            # Frozen-procedure bivariate associations (never compares Pearson baseline to Spearman alternate!)
            ok_as_list = [a for a in associations if a.get("status") == "ok"]
            if ok_as_list and all(a["x_col"] in df_alt.columns and a["y_col"] in df_alt.columns for a in ok_as_list):
                alt_sp_ps: list[float | None] = []
                alt_as_tuples: list[tuple[float | None, float | None, list[float | None]]] = []
                for asc in ok_as_list:
                    as_d = analyze_bivariate_association(
                        df_alt,
                        asc["x_col"],
                        asc["y_col"],
                        asc.get("x_unit"),
                        asc.get("y_unit"),
                        prefer_spearman=(asc["effect_size_name"] == "Spearman rho"),
                        compute_bootstrap=True,
                        seed=seed,
                        run_sensitivity=False,
                    )
                    ap, aeff, aci = extract_frozen_assoc_procedure(as_d, asc["effect_size_name"])
                    alt_as_tuples.append((ap, aeff, aci))
                    alt_sp_ps.append(ap)

                alt_as_bh = adjust_pvalues(alt_sp_ps, method="bh") if len(ok_as_list) > 1 else alt_sp_ps
                for idx_a, (asc, (ap, aeff, aci)) in enumerate(zip(ok_as_list, alt_as_tuples)):
                    p_b = asc.get("adjusted_p_value") if asc.get("adjusted_p_value") is not None else asc.get("p_value")
                    p_a = alt_as_bh[idx_a] if len(ok_as_list) > 1 else ap
                    if p_b is not None and p_a is not None:
                        same_sig = (p_b < 0.05) == (p_a < 0.05)
                        invariance_flags.append(bool(same_sig))
                    else:
                        same_sig = None
                    checks_cmp.append(
                        {
                            "alternate_grain": alt_name,
                            "change_driver": change_driver,
                            "n_baseline": int(len(df)),
                            "n_alternate": int(len(df_alt)),
                            "analysis_type": "bivariate_association",
                            "procedure_frozen": asc["test_name"],
                            "test": f"{asc['x_col']} vs {asc['y_col']}",
                            "estimand": asc["effect_size_name"],
                            "effect_baseline": asc["effect_size_value"],
                            "effect_alternate": aeff,
                            "effect_delta": round(float(aeff) - float(asc["effect_size_value"]), 6)
                            if (aeff is not None and asc["effect_size_value"] is not None)
                            else None,
                            "ci_95_baseline": asc["ci_95"],
                            "ci_95_alternate": aci,
                            "p_eval_baseline": p_b,
                            "p_eval_alternate": p_a,
                            "decision_invariant_0_05": same_sig,
                        }
                    )

            # OLS multiple regression under alternate grain (separating weighting vs cluster-inference changes!)
            if regression_result and regression_result.get("status") == "ok":
                if all(c in df_alt.columns for c in [regression_result["target_col"]] + regression_result["predictors"]):
                    reg_d = fit_ols_regression_with_diagnostics(
                        df_alt,
                        regression_result["target_col"],
                        regression_result["predictors"],
                        target_unit=regression_result.get("target_unit"),
                        unit_map=unit_map,
                        boot_draws_override=180,
                        seed=seed,
                    )
                    reg_d.pop("_fitted_values", None)
                    reg_d.pop("_residuals", None)
                    reg_d.pop("_complete_case_indices", None)
                    if reg_d.get("status") == "ok":
                        pb = regression_result.get("p_value")
                        pa = reg_d.get("p_value")
                        if pb is not None and pa is not None:
                            same_reg_sig: bool | None = (pb < 0.05) == (pa < 0.05)
                            invariance_flags.append(bool(same_reg_sig))
                        else:
                            same_reg_sig = None
                        base_coefs = {c["term"]: c for c in regression_result.get("coefficients", []) if c["term"] != "(Intercept)"}
                        alt_coefs = {c["term"]: c for c in reg_d.get("coefficients", []) if c["term"] != "(Intercept)"}
                        slope_shifts = {
                            k: {
                                "estimate_delta": round(float(alt_coefs[k]["estimate"]) - float(base_coefs[k]["estimate"]), 6),
                                "ci_95_baseline_hc3": base_coefs[k].get("ci_95"),
                                "ci_95_baseline_cluster_cr1": base_coefs[k].get("ci_95_cluster_cr1"),
                                "ci_95_alternate_grain": alt_coefs[k].get("ci_95"),
                            }
                            for k in base_coefs
                            if k in alt_coefs
                        }
                        checks_cmp.append(
                            {
                                "alternate_grain": alt_name,
                                "change_driver": change_driver,
                                "n_baseline": int(len(df)),
                                "n_alternate": int(len(df_alt)),
                                "analysis_type": "multiple_regression",
                                "procedure_frozen": "QR-OLS Multiple Linear Regression",
                                "test": f"OLS {regression_result['target_col']}",
                                "estimand": "Adjusted R^2 (note: cluster-mean collapse changes observation weights)",
                                "effect_baseline": regression_result["adj_r_squared"],
                                "effect_alternate": reg_d["adj_r_squared"],
                                "effect_delta": round(float(reg_d["adj_r_squared"]) - float(regression_result["adj_r_squared"]), 6),
                                "ci_95_baseline": regression_result.get("ci_95"),
                                "ci_95_alternate": reg_d.get("ci_95"),
                                "p_eval_baseline": pb,
                                "p_eval_alternate": pa,
                                "slope_and_ci_deltas": slope_shifts,
                                "decision_invariant_0_05": same_reg_sig,
                            }
                        )

        dedup_sensitivity = {
            "n_retained": int(len(df)),
            "n_value_deduplicated": int(alt_frames[0][1].shape[0]) if alt_frames else int(len(df)),
            "alternate_grains_evaluated": [name for name, _, _ in alt_frames],
            "inference_vs_weighting_note": (
                "Cluster-robust CR1 intervals in `multiple_regression.cluster_inference` quantify shared-formulation "
                "dependence at fixed N observation weights, whereas `formulation_age_cluster_means` reweights multi-specimen "
                "formulations equally."
            ),
            "all_primary_conclusions_invariant": all(invariance_flags) if invariance_flags else None,
            "comparisons": checks_cmp,
        }

    # 7. Scientific Task-Completion Gate (descriptives/plots alone CANNOT stand in for failed requested inference!)
    missing_requested: list[str] = []
    if task_mode == "grouped_features":
        ok_g_cnt = sum(1 for g in group_tests if g.get("status") == "ok")
        if ok_g_cnt < len(planned_group_features):
            missing_requested.append(f"group_comparisons_ok={ok_g_cnt}/{len(planned_group_features)}")
    elif task_mode == "continuous_response":
        ok_a_cnt = sum(1 for a in associations if a.get("status") == "ok" and a.get("y_col") == bound_response_col)
        if ok_a_cnt < len(planned_predictors):
            missing_requested.append(f"response_associations_ok={ok_a_cnt}/{len(planned_predictors)}")
        if run_regression_flag:
            if not regression_result or regression_result.get("status") != "ok":
                missing_requested.append(f"multiple_regression_failed:{(regression_result or {}).get('status', 'not_run')}")
            elif len(regression_result.get("predictors", [])) < len(planned_predictors):
                # Allow documented constant-predictor drop only if explicitly logged, otherwise flag
                if not regression_result.get("dropped_constant_predictors"):
                    missing_requested.append(
                        f"regression_slopes={len(regression_result.get('predictors', []))}/{len(planned_predictors)}"
                    )
    elif task_mode == "paired_comparison":
        if not paired_tests or paired_tests[0].get("status") != "ok":
            missing_requested.append("paired_comparison_failed")
    elif task_mode == "contingency_only":
        if not contingency_tests or contingency_tests[0].get("status") != "ok":
            missing_requested.append("contingency_analysis_failed")

    ds_task_completion = {
        "complete": len(missing_requested) == 0,
        "task_mode": task_mode,
        "missing_or_failed_analyses": missing_requested,
    }

    charts: list[dict[str, Any]] = []
    if render_plots and figures_dir is not None:
        charts = generate_diagnostic_plots(
            df=df,
            dataset_id=ds_id,
            group_tests=group_tests,
            associations=associations,
            regression_res=regression_result,
            numeric_cols=inferential_numeric_inventory,
            unit_map=unit_map,
            figures_dir=figures_dir,
            seed=seed,
        )
        strip_temporary_plot_arrays(regression_result)

    result_bundle: dict[str, Any] = {
        "dataset_id": ds_id,
        "is_authoritative_primary": bool(prof.get("is_authoritative_primary", True)),
        "task_mode": task_mode,
        "resolved_bindings": resolved_bindings,
        "dataset_task_completion": ds_task_completion,
        "source_type": prof["source_type"],
        "source_path": prof["source_path"],
        "table_name": prof["table_name"],
        "sql_query": prof.get("sql_query"),
        "raw_shape": prof["raw_shape"],
        "clean_shape": prof["clean_shape"],
        "complete_case_rows": prof["complete_case_rows"],
        "variant_verification": prof.get("variant_verification"),
        "duplicate_audit": prof["duplicate_audit"],
        "duplicate_sensitivity": dedup_sensitivity,
        "column_profiles": prof["column_profiles"],
        "cleaning_rules_applied": prof["cleaning_rules_applied"],
        "anomalies": prof["anomalies"],
        "needs_human_confirmation": prof["needs_human_confirmation"],
        "descriptive_statistics": descriptives,
        "group_comparisons": group_tests,
        "paired_comparisons": paired_tests,
        "bivariate_associations": associations,
        "multiple_regression": regression_result,
        "contingency_analyses": contingency_tests,
        "chart_selection_rationale": charts,
        "_full_outlier_ledger": full_outlier_ledger,
        "_inferential_numeric_inventory": inferential_numeric_inventory,
        "_unit_map": unit_map,
    }
    result_bundle["case_synthesis"] = synthesize_dataset_findings(result_bundle)
    return result_bundle


def strip_temporary_plot_arrays(regression_result: dict[str, Any] | None) -> None:
    if not isinstance(regression_result, dict):
        return
    regression_result.pop("_fitted_values", None)
    regression_result.pop("_residuals", None)
    regression_result.pop("_complete_case_indices", None)
    curv = regression_result.get("age_curvature_companion")
    if isinstance(curv, dict):
        curv.pop("_age_values", None)
        curv.pop("_y_values", None)
        curv.pop("_log_fitted", None)
        curv.pop("_log_residuals", None)


def export_tabular_contrast_and_diagnostic_tables(dsa: dict[str, Any], dirs: list[Path]) -> dict[str, str]:
    """Export machine-readable CSV tables for omnibus tests, all pairwise contrasts, and OLS coefficients."""
    ds_id = dsa["dataset_id"]
    exported: dict[str, str] = {}

    ok_gtests = [g for g in dsa.get("group_comparisons", []) if g.get("status") == "ok"]
    if ok_gtests:
        omnibus_rows = []
        pairwise_rows = []
        for gt in ok_gtests:
            omnibus_rows.append(
                {
                    "dataset_id": ds_id,
                    "group_col": gt["group_col"],
                    "target_col": gt["target_col"],
                    "unit": gt.get("unit"),
                    "levene_median_p": gt["assumption_checks"].get("levene_median_p"),
                    "all_groups_normality_not_rejected": gt["assumption_checks"].get("all_groups_normality_not_rejected"),
                    "test_name": gt["test_name"],
                    "statistic": gt["statistic"],
                    "df": json.dumps(gt["df"]),
                    "p_raw": gt["p_value"],
                    "family_p_holm": gt.get("family_p_holm"),
                    "family_p_bh_fdr": gt.get("family_p_bh_fdr"),
                    "effect_size_name": gt["effect_size_name"],
                    "effect_size_value": gt["effect_size_value"],
                    "ci_95_low": gt["ci_95"][0] if gt.get("ci_95") else None,
                    "ci_95_high": gt["ci_95"][1] if gt.get("ci_95") else None,
                }
            )
            for ph in gt.get("posthoc_pairwise") or []:
                pairwise_rows.append(
                    {
                        "dataset_id": ds_id,
                        "group_col": gt["group_col"],
                        "target_col": gt["target_col"],
                        "unit": gt.get("unit"),
                        "group_a": ph["group_a"],
                        "group_b": ph["group_b"],
                        "n_a": ph["n_a"],
                        "n_b": ph["n_b"],
                        "primary_posthoc_method": ph["primary_posthoc_method"],
                        "selected_test_statistic_name": ph.get("selected_test_statistic_name"),
                        "selected_test_statistic": ph.get("selected_test_statistic"),
                        "selected_df": ph.get("selected_df"),
                        "mean_diff": ph["mean_diff"],
                        "mean_diff_marginal_ci_95_low": ph["mean_diff_marginal_ci_95"][0],
                        "mean_diff_marginal_ci_95_high": ph["mean_diff_marginal_ci_95"][1],
                        "hedges_g": ph["hedges_g"],
                        "hedges_g_marginal_ci_95_low": ph["hedges_g_marginal_ci_95"][0],
                        "hedges_g_marginal_ci_95_high": ph["hedges_g_marginal_ci_95"][1],
                        "hodges_lehmann_median_diff": ph["hodges_lehmann_median_diff"],
                        "hodges_lehmann_marginal_ci_95_low": ph["hodges_lehmann_marginal_ci_95"][0],
                        "hodges_lehmann_marginal_ci_95_high": ph["hodges_lehmann_marginal_ci_95"][1],
                        "rank_biserial_r": ph["rank_biserial_r"],
                        "rank_biserial_marginal_ci_95_low": ph["rank_biserial_marginal_ci_95"][0],
                        "rank_biserial_marginal_ci_95_high": ph["rank_biserial_marginal_ci_95"][1],
                        "rank_biserial_ci_boundary_degenerate": ph.get("rank_biserial_ci_boundary_degenerate"),
                        "p_raw_selected": ph["p_raw_selected"],
                        "p_holm_within_feature": ph["p_holm"],
                        "p_bh_fdr_within_feature": ph["p_bh_fdr"],
                        "global_contrast_family_m": ph.get("global_contrast_family_m"),
                        "p_holm_all_contrasts": ph.get("p_holm_all_contrasts"),
                        "p_bh_all_contrasts": ph.get("p_bh_all_contrasts"),
                    }
                )
        om_name = f"omnibus_diagnostics_{ds_id}.csv"
        for d in dirs:
            pd.DataFrame(omnibus_rows).to_csv(d / om_name, index=False, encoding="utf-8")
        exported["omnibus_csv"] = om_name

        if pairwise_rows:
            pw_name = f"pairwise_contrasts_{ds_id}.csv"
            for d in dirs:
                pd.DataFrame(pairwise_rows).to_csv(d / pw_name, index=False, encoding="utf-8")
            exported["pairwise_csv"] = pw_name

    reg = dsa.get("multiple_regression")
    if isinstance(reg, dict) and reg.get("status") == "ok" and reg.get("coefficients"):
        rc_name = f"regression_coefficients_{ds_id}.csv"
        for d in dirs:
            pd.DataFrame(reg["coefficients"]).to_csv(d / rc_name, index=False, encoding="utf-8")
        exported["regression_csv"] = rc_name

    return exported


def build_evidence_ledger(
    env_manifest: dict[str, Any],
    sqlite_profiles: list[dict[str, Any]],
    dataset_analyses: list[dict[str, Any]],
    mirror_reconciliations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build fine-grained, collision-free JSONL evidence ledger covering omnibus, pairwise, slopes & diagnostics."""
    ledger: list[dict[str, Any]] = [
        {
            "evidence_id": "ev_env_001",
            "category": "runtime_environment",
            "summary": f"Python {env_manifest['python_version']}, SciPy {env_manifest['packages']['scipy']}, seed={env_manifest['random_seed']}",
            "payload": env_manifest,
        }
    ]
    if mirror_reconciliations:
        ledger.append(
            {
                "evidence_id": "ev_reconcile_01",
                "category": "mirror_reconciliation",
                "reconciliations": mirror_reconciliations,
            }
        )
    for idx_db, dbp in enumerate(sqlite_profiles, start=1):
        ledger.append(
            {
                "evidence_id": f"ev_db_{idx_db:02d}",
                "category": "sqlite_database_schema",
                "source_path": dbp["db_path"],
                "status": dbp["status"],
                "table_errors": dbp.get("table_errors", []),
                "join_grain_diagnostics": dbp.get("join_grain_diagnostics", []),
                "tables": [
                    {
                        "name": t["name"],
                        "row_count": t["row_count"],
                        "role": t["role"],
                        "pk_columns": t.get("pk_columns", []),
                        "foreign_keys": t.get("foreign_keys", []),
                        "columns": [c["name"] for c in t["columns"]],
                    }
                    for t in dbp.get("tables", [])
                ],
                "sql_queries_executed": dbp.get("sql_queries_executed", []),
            }
        )

    for idx_ds, dsa in enumerate(dataset_analyses, start=1):
        ds_id = dsa["dataset_id"]
        ledger.append(
            {
                "evidence_id": f"ev_ds{idx_ds}_hygiene",
                "category": "data_hygiene_and_duplicates",
                "dataset_id": ds_id,
                "source_path": dsa["source_path"],
                "table_name": dsa["table_name"],
                "sql_query": dsa.get("sql_query"),
                "raw_shape": dsa["raw_shape"],
                "clean_shape": dsa["clean_shape"],
                "variant_verification": dsa.get("variant_verification"),
                "duplicate_audit": dsa["duplicate_audit"],
                "anomalies_count": len(dsa["anomalies"]),
            }
        )
        ledger.append(
            {
                "evidence_id": f"ev_ds{idx_ds}_descriptives",
                "category": "descriptive_statistics",
                "dataset_id": ds_id,
                "variables": list(dsa["descriptive_statistics"].keys()),
            }
        )
        for idx_gt, gt in enumerate(dsa["group_comparisons"], start=1):
            if gt.get("status") == "ok":
                ledger.append(
                    {
                        "evidence_id": f"ev_ds{idx_ds}_gtest_{idx_gt:02d}",
                        "category": "group_hypothesis_test",
                        "dataset_id": ds_id,
                        "group_col": gt["group_col"],
                        "target_col": gt["target_col"],
                        "test_name": gt["test_name"],
                        "levene_p": gt["assumption_checks"].get("levene_median_p"),
                        "statistic": gt["statistic"],
                        "df": gt["df"],
                        "p_value": gt["p_value"],
                        "family_p_holm": gt.get("family_p_holm"),
                        "adjusted_p_value": gt.get("adjusted_p_value"),
                        "effect_size_name": gt["effect_size_name"],
                        "effect_size_value": gt["effect_size_value"],
                        "ci_95": gt["ci_95"],
                    }
                )
                for idx_ph, ph in enumerate(gt.get("posthoc_pairwise", []) or [], start=1):
                    ledger.append(
                        {
                            "evidence_id": f"ev_ds{idx_ds}_gtest_{idx_gt:02d}_pair_{idx_ph:02d}",
                            "category": "pairwise_posthoc_contrast",
                            "dataset_id": ds_id,
                            "target_col": gt["target_col"],
                            "pair": f"{ph['group_a']} vs {ph['group_b']}",
                            "primary_posthoc_method": ph["primary_posthoc_method"],
                            "selected_test_statistic": ph.get("selected_test_statistic"),
                            "selected_df": ph.get("selected_df"),
                            "mean_diff": ph["mean_diff"],
                            "mean_diff_marginal_ci_95": ph["mean_diff_marginal_ci_95"],
                            "hedges_g": ph["hedges_g"],
                            "hedges_g_marginal_ci_95": ph["hedges_g_marginal_ci_95"],
                            "hodges_lehmann_median_diff": ph["hodges_lehmann_median_diff"],
                            "hodges_lehmann_marginal_ci_95": ph["hodges_lehmann_marginal_ci_95"],
                            "rank_biserial_r": ph["rank_biserial_r"],
                            "rank_biserial_marginal_ci_95": ph["rank_biserial_marginal_ci_95"],
                            "p_holm": ph["p_holm"],
                            "p_bh_fdr": ph["p_bh_fdr"],
                            "p_holm_all_contrasts": ph.get("p_holm_all_contrasts"),
                            "p_bh_all_contrasts": ph.get("p_bh_all_contrasts"),
                        }
                    )
        for idx_pt, pt in enumerate(dsa["paired_comparisons"], start=1):
            if pt.get("status") == "ok":
                ledger.append(
                    {
                        "evidence_id": f"ev_ds{idx_ds}_paired_{idx_pt:02d}",
                        "category": "paired_hypothesis_test",
                        "dataset_id": ds_id,
                        "columns": pt["columns"],
                        "test_name": pt["test_name"],
                        "p_value": pt["p_value"],
                        "effect_size_name": pt["effect_size_name"],
                        "effect_size_value": pt["effect_size_value"],
                        "ci_95": pt["ci_95"],
                    }
                )
        for idx_as, asc in enumerate(dsa["bivariate_associations"], start=1):
            if asc.get("status") == "ok":
                ledger.append(
                    {
                        "evidence_id": f"ev_ds{idx_ds}_assoc_{idx_as:02d}",
                        "category": "bivariate_association",
                        "dataset_id": ds_id,
                        "x_col": asc["x_col"],
                        "y_col": asc["y_col"],
                        "test_name": asc["test_name"],
                        "effect_size_value": asc["effect_size_value"],
                        "p_value": asc["p_value"],
                        "family_p_holm": asc.get("family_p_holm"),
                        "adjusted_p_value": asc.get("adjusted_p_value"),
                        "ci_95": asc["ci_95"],
                    }
                )
        if dsa.get("multiple_regression") and dsa["multiple_regression"].get("status") == "ok":
            reg = dsa["multiple_regression"]
            ledger.append(
                {
                    "evidence_id": f"ev_ds{idx_ds}_ols_01",
                    "category": "multiple_linear_regression",
                    "dataset_id": ds_id,
                    "target_col": reg["target_col"],
                    "r_squared": reg["r_squared"],
                    "adj_r_squared": reg["adj_r_squared"],
                    "ci_95": reg.get("ci_95"),
                    "f_statistic": reg.get("f_statistic"),
                    "p_value": reg.get("p_value"),
                    "max_vif": reg.get("assumption_checks", {}).get("max_vif"),
                    "se_inference_type": reg["se_inference_type"],
                    "cluster_inference": reg.get("cluster_inference"),
                    "age_curvature_summary": (
                        {
                            "raw_age_adj_r2": reg["age_curvature_companion"]["raw_age_adj_r2"],
                            "log_age_adj_r2": reg["age_curvature_companion"]["log_age_adj_r2"],
                            "grouped_cv_rmse_raw_age": reg["age_curvature_companion"]["grouped_cv_rmse_raw_age"],
                            "grouped_cv_rmse_log_age": reg["age_curvature_companion"]["grouped_cv_rmse_log_age"],
                            "supported_age_contrast": reg["age_curvature_companion"]["supported_age_contrast"],
                        }
                        if isinstance(reg.get("age_curvature_companion"), dict)
                        else None
                    ),
                    "coefficients": reg.get("coefficients", []),
                }
            )
        for idx_ct, ct in enumerate(dsa["contingency_analyses"], start=1):
            if ct.get("status") == "ok":
                ledger.append(
                    {
                        "evidence_id": f"ev_ds{idx_ds}_cont_{idx_ct:02d}",
                        "category": "contingency_analysis",
                        "dataset_id": ds_id,
                        "row_col": ct["row_col"],
                        "col_col": ct["col_col"],
                        "test_name": ct["test_name"],
                        "p_value": ct["p_value"],
                        "effect_size_value": ct["effect_size_value"],
                        "ci_95": ct["ci_95"],
                    }
                )
        for idx_fg, ch in enumerate(dsa["chart_selection_rationale"], start=1):
            if ch.get("figure_path"):
                ledger.append(
                    {
                        "evidence_id": f"ev_ds{idx_ds}_fig_{idx_fg:02d}",
                        "category": "diagnostic_figure",
                        "dataset_id": ds_id,
                        "chart_type": ch["chart_type"],
                        "figure_path": ch["figure_path"],
                        "vector_figure_path": ch.get("vector_figure_path"),
                    }
                )
    return ledger


def render_markdown_report(
    case_id: Any,
    env_manifest: dict[str, Any],
    sqlite_profiles: list[dict[str, Any]],
    dataset_analyses: list[dict[str, Any]],
    mirror_reconciliations: list[dict[str, Any]] | None = None,
    ingestion_failures: list[dict[str, Any]] | None = None,
) -> str:
    """Render evidence-first, un-truncated Markdown report with navigable CSV/PNG/SVG links."""
    lines: list[str] = [
        f"# Scientific Statistical Analysis & Evidence Report (`case_id`: `{case_id}`)",
        "",
        "## 1. Executive Answer, Authoritative Sample & Headline Findings",
    ]

    if not dataset_analyses:
        lines.append("- **Pipeline Status**: No authoritative datasets completed statistical analysis.")
    for idx_d, dsa in enumerate(dataset_analyses, start=1):
        role_lbl = "Authoritative Primary Relation" if dsa.get("is_authoritative_primary", idx_d == 1) else "Secondary Analyzed Relation"
        rb = dsa.get("resolved_bindings") or {}
        csv_links: list[str] = []
        if dsa.get("cleaned_csv_name"):
            csv_links.append(f"[Cleaned Data CSV]({dsa['cleaned_csv_name']})")
        for lbl_c, key_c in (("Omnibus Table CSV", "omnibus_csv"), ("Complete Pairwise Contrasts CSV", "pairwise_csv"), ("OLS Coefficients CSV", "regression_csv")):
            if (dsa.get("exported_tables") or {}).get(key_c):
                fname_c = dsa["exported_tables"][key_c]
                csv_links.append(f"[{lbl_c}]({fname_c})")
        fig_links = [
            f"[{Path(ch['figure_path']).stem} (PNG)]({ch.get('relative_png') or ('figures/' + Path(ch['figure_path']).name)})"
            + (f" / [(SVG)]({ch['relative_svg']})" if ch.get("relative_svg") else "")
            for ch in dsa.get("chart_selection_rationale", [])
            if ch.get("figure_path")
        ]
        lines.extend(
            [
                f"### 1.{idx_d} {role_lbl}: `{dsa['table_name']}` (`{dsa['dataset_id']}`)",
                f"- **Direct Scientific Synthesis**: {dsa.get('case_synthesis', '')}",
                f"- **Authoritative Physical Source**: `{dsa['source_path']}` (`{dsa['source_type']}`) | **Task Mode**: `{dsa.get('task_mode')}`",
                f"- **Executed SQL**: `{dsa['sql_query'] or 'Direct tabular file read'}`",
                f"- **Resolved Variable Bindings**: `group={rb.get('group_columns')}`, `response={rb.get('response_column')}`, "
                f"`features/predictors={rb.get('group_features') or rb.get('predictor_columns')}`",
                f"- **Sample & Denominators**: Raw `{dsa['raw_shape']['rows']} x {dsa['raw_shape']['columns']}` -> "
                f"Cleaned `{dsa['clean_shape']['rows']} x {dsa['clean_shape']['columns']}` "
                f"(Complete-case rows across active columns: `{dsa['complete_case_rows']}`)",
            ]
        )
        if csv_links:
            lines.append(f"- **Editable Machine-Readable Tables**: {' | '.join(csv_links)}")
        if fig_links:
            lines.append(f"- **Diagnostic Figures (PNG Preview + Editable Vector SVG)**: {' | '.join(fig_links)}")
        lines.append("")

    if mirror_reconciliations:
        lines.append("### 1a. Mirror Verification & Discrepancy Audit")
        for mr in mirror_reconciliations:
            role_tag = "Authoritative Primary" if mr.get("is_primary_task_relation", True) else "Secondary Relation"
            if mr.get("reconciled_mirrors"):
                m_names = ", ".join(
                    f"`{Path(m['source_path']).name}::{m['table_name']}` ({m['comparison_mode']})"
                    for m in mr["reconciled_mirrors"]
                )
                lines.append(
                    f"- **{role_tag}**: `{Path(mr['authoritative_source']).name}::{mr['authoritative_table']}` "
                    f"(`N={mr['verified_rows']}`, `{mr['verified_numeric_feature_count']}` numeric features) — "
                    f"0 row/label/unit mismatches against verified mirror(s): {m_names}"
                )
            for dm in mr.get("discrepant_non_mirrors", []):
                lines.append(
                    f"- **Rejected Discrepant Candidate** against `{mr['authoritative_table']}`: "
                    f"`{Path(dm['source_path']).name}::{dm['table_name']}` (`reason={dm['reason']}`, "
                    f"`mismatch_rows={dm['mismatch_row_count']}`)"
                )
        lines.append("")

    if ingestion_failures:
        lines.append("### 1b. Ingestion / Binding / Query Errors")
        for fail in ingestion_failures:
            lines.append(f"- **`{fail.get('status')}`**: `{fail.get('db_path') or fail.get('file_path') or fail.get('source_path') or 'pipeline'}` — {fail.get('error')}")
        lines.append("")

    for dsa in dataset_analyses:
        lines.extend(
            [
                f"## 2. Detailed Statistical Audit: `{dsa['dataset_id']}` (`{dsa['table_name']}`)",
                f"- **Duplicate & Replicate Grain Audit**: `{json.dumps(dsa['duplicate_audit'], ensure_ascii=False)}`",
                "",
                "### 2.1 Variable Dictionary, Units, Missingness & Scale",
                "| Variable | Scale | Unit (Source) | Valid N | Missing (%) | Zeros | Raw -> Clean Dtype |",
                "| --- | --- | --- | ---: | ---: | ---: | --- |",
            ]
        )
        for cp in dsa["column_profiles"]:
            u_str = f"{cp['unit']} ({cp['unit_source']})" if cp["unit"] else "**UNDOCUMENTED**"
            lines.append(
                f"| `{cp['column']}` | `{cp['scale']}` | {u_str} | {cp['n_valid']} | "
                f"{cp['n_missing']} ({cp['missing_pct']:.2f}%) | {cp['n_zeros']} | `{cp['raw_dtype']}` -> `{cp['clean_dtype']}` |"
            )
        lines.append("")

        if dsa["descriptive_statistics"]:
            lines.extend(
                [
                    "### 2.2 Overall Descriptive Statistics, Normality & Outliers",
                    "| Variable (Unit) | Valid / Excl N | Mean ± SD (95% CI) | Median [IQR] (Q1, Q3) | Skew / Kurt | Shapiro p | Mild / Extreme IQR Outliers |",
                    "| --- | ---: | --- | --- | --- | ---: | ---: |",
                ]
            )
            for col, ds in dsa["descriptive_statistics"].items():
                if ds.get("status") != "ok":
                    continue
                nm = ds["normality"]
                ot = ds["outliers"]
                sw_p = f"{nm['shapiro_p']:.3g}" if nm["shapiro_p"] is not None else "N/A"
                u_tag = f" ({ds['unit']})" if ds["unit"] else ""
                sd_s = f"{ds['sd']:.4g}" if ds["sd"] is not None else "N/A"
                mci_s = (
                    f"({ds['mean_ci_95'][0]:.4g}, {ds['mean_ci_95'][1]:.4g})"
                    if ds["mean_ci_95"][0] is not None
                    else "(N/A)"
                )
                lines.append(
                    f"| `{col}`{u_tag} | {ds['n_valid']} / {ds['n_missing']} | {ds['mean']:.4g} ± {sd_s} {mci_s} | "
                    f"{ds['median']:.4g} [{ds['iqr']:.4g}] ({ds['q25']:.4g}, {ds['q75']:.4g}) | "
                    f"{nm['skewness']} / {nm['excess_kurtosis']} | {sw_p} | "
                    f"{ot.get('iqr_mild_only_count', 0)} / {ot['iqr_extreme_count']} |"
                )
            lines.append("")

        all_gtests = dsa["group_comparisons"]
        ok_gtests = [g for g in all_gtests if g.get("status") == "ok"]
        failed_gtests = [g for g in all_gtests if g.get("status") != "ok"]

        if ok_gtests or failed_gtests:
            if ok_gtests:
                lines.extend(
                    [
                        "### 2.3a Per-Group Descriptives & Within-Group Shapiro-Wilk Normality",
                        "| Target (Unit) | Group (n) | Mean ± SD (95% CI) | Median (Q1, Q3) | Skew | Shapiro W (p) |",
                        "| --- | --- | --- | --- | ---: | --- |",
                    ]
                )
                for gt in ok_gtests:
                    u_tag = f" ({gt['unit']})" if gt.get("unit") else ""
                    for gl in gt["groups"]:
                        pds = gt["per_group_descriptives"][gl]
                        pnm = pds["normality"]
                        sw_s = f"{pnm['shapiro_stat']} ({pnm['shapiro_p']:.3g})" if pnm["shapiro_p"] is not None else "N/A"
                        mci_g = f"({pds['mean_ci_95'][0]:.4g}, {pds['mean_ci_95'][1]:.4g})" if pds["mean_ci_95"][0] is not None else "(N/A)"
                        sd_g = f"{pds['sd']:.4g}" if pds["sd"] is not None else "N/A"
                        lines.append(
                            f"| `{gt['target_col']}`{u_tag} | `{gl}` ({pds['n_valid']}) | {pds['mean']:.4g} ± {sd_g} {mci_g} | "
                            f"{pds['median']:.4g} ({pds['q25']:.4g}, {pds['q75']:.4g}) | {pnm['skewness']} | {sw_s} |"
                        )
                lines.append("")

            lines.extend(
                [
                    "### 2.3b Assumption-Gated Group Omnibus Inference, Effect Sizes & Multiplicity Control",
                    "| Target by Group | Levene p | Selected Method & Rationale | Stat (df) | Raw p | Family Holm p | Family BH-FDR p | Effect Size (95% CI) |",
                    "| --- | ---: | --- | --- | ---: | ---: | ---: | --- |",
                ]
            )
            for gt in ok_gtests:
                lv_p = gt["assumption_checks"].get("levene_median_p")
                lv_s = f"{lv_p:.3g}" if lv_p is not None else "N/A"
                hm_v = gt.get("family_p_holm")
                bh_v = gt.get("adjusted_p_value") if gt.get("adjusted_p_value") is not None else gt.get("family_p_bh_fdr")
                hm_s = f"{hm_v:.4g}" if hm_v is not None else "-"
                bh_s = f"{bh_v:.4g}" if bh_v is not None else "-"
                pv_s = f"{gt['p_value']:.4g}" if gt.get("p_value") is not None else "unavailable"
                lines.append(
                    f"| `{gt['target_col']}` by `{gt['group_col']}` | {lv_s} | **{gt['test_name']}** ({gt['why_selected']}) | "
                    f"{gt['statistic']:.4g} (`{gt['df']}`) | {pv_s} | {hm_s} | {bh_s} | "
                    f"`{gt['effect_size_name']}` = **{gt['effect_size_value']}** (`{gt['ci_95']}`) |"
                )
            for fg in failed_gtests:
                lines.append(f"| `{fg.get('target_col')}` by `{fg.get('group_col')}` | - | **UNAVAILABLE (`{fg.get('status')}`)** | - | - | - | - | {fg.get('detail', '')} |")
            lines.append("")

            # Complete Post-Hoc Pairwise Contrasts WITH Method, Stat, df, Hedges' g CI, Rank-Biserial CI & Global Adjustments!
            multi_gtests = [g for g in ok_gtests if g.get("posthoc_pairwise")]
            if multi_gtests:
                lines.extend(
                    [
                        "### 2.3c Complete Post-Hoc Pairwise Contrasts (Method, Stat/df, Marginal 95% CIs, Within-Feature & Global Holm/BH)",
                        "| Target (Unit) | Pair (n_a, n_b) | Method & Stat (df) | Mean Diff (Marginal 95% CI) | Hedges' g (Marginal 95% CI) | Hodges-Lehmann (Marginal 95% CI) | Rank-Biserial r (95% CI) | Raw p | Within-Feat Holm / BH | Global Holm / BH |",
                        "| --- | --- | --- | --- | --- | --- | --- | ---: | --- | --- |",
                    ]
                )
                for gt in multi_gtests:
                    u_tag = f" ({gt['unit']})" if gt.get("unit") else ""
                    for ph in gt["posthoc_pairwise"]:
                        rp = f"{ph['p_raw_selected']:.4g}" if ph.get("p_raw_selected") is not None else "N/A"
                        hp = f"{ph['p_holm']:.4g}" if ph.get("p_holm") is not None else "N/A"
                        bp = f"{ph['p_bh_fdr']:.4g}" if ph.get("p_bh_fdr") is not None else "N/A"
                        ghp = f"{ph['p_holm_all_contrasts']:.4g}" if ph.get("p_holm_all_contrasts") is not None else "-"
                        gbp = f"{ph['p_bh_all_contrasts']:.4g}" if ph.get("p_bh_all_contrasts") is not None else "-"
                        st_name = ph.get("selected_test_statistic_name") or "stat"
                        st_val = ph.get("selected_test_statistic")
                        st_s = f"{st_val:.4g}" if isinstance(st_val, (int, float)) else str(st_val)
                        df_s = f"df={ph['selected_df']}" if ph.get("selected_df") is not None else "rank"
                        b_flag = " *" if ph.get("rank_biserial_ci_boundary_degenerate") else ""
                        lines.append(
                            f"| `{gt['target_col']}`{u_tag} | `{ph['group_a']}` vs `{ph['group_b']}` ({ph['n_a']},{ph['n_b']}) | "
                            f"{ph['primary_posthoc_method']} (`{st_name}={st_s}`, `{df_s}`) | "
                            f"{ph['mean_diff']:.4g} (`{ph['mean_diff_marginal_ci_95']}`) | "
                            f"{ph['hedges_g']} (`{ph.get('hedges_g_marginal_ci_95')}`) | "
                            f"{ph['hodges_lehmann_median_diff']:.4g} (`{ph['hodges_lehmann_marginal_ci_95']}`) | "
                            f"{ph['rank_biserial_r']} (`{ph['rank_biserial_marginal_ci_95']}`){b_flag} | "
                            f"{rp} | {hp} / {bp} | {ghp} / {gbp} |"
                        )
                lines.append("")

        ok_paired = [p for p in dsa["paired_comparisons"] if p.get("status") == "ok"]
        if ok_paired:
            lines.extend(
                [
                    "### 2.3d Paired / Repeated-Condition Comparisons",
                    "| Pair | N Pairs | Selected Method | Stat (df) | p-value | Effect Size (95% CI) | Mean Diff / Median Diff |",
                    "| --- | ---: | --- | --- | ---: | --- | --- |",
                ]
            )
            for pt in ok_paired:
                lines.append(
                    f"| `{pt['columns'][0]}` vs `{pt['columns'][1]}` | {pt['n_complete_pairs']} | **{pt['test_name']}** | "
                    f"{pt['statistic']} (`{pt['df']}`) | {pt['p_value']:.4g} | "
                    f"`{pt['effect_size_name']}`={pt['effect_size_value']} (`{pt['ci_95']}`) | "
                    f"{pt.get('mean_difference')} / {pt.get('median_difference')} |"
                )
            lines.append("")

        ok_assocs = [a for a in dsa["bivariate_associations"] if a.get("status") == "ok"]
        if ok_assocs:
            lines.extend(
                [
                    "### 2.4 Bivariate Associations (Spearman Rank rho + Paired Bootstrap CIs vs Linear Pearson r)",
                    "| X (Unit) vs Y (Unit) | N | Primary Selected | Spearman rho (Bootstrap 95% CI) | Pearson r (Fisher-z 95% CI) | Raw p | Family Holm / BH-FDR p |",
                    "| --- | ---: | --- | --- | --- | ---: | --- |",
                ]
            )
            for asc in ok_assocs:
                hm_v = asc.get("family_p_holm")
                bh_v = asc.get("adjusted_p_value") if asc.get("adjusted_p_value") is not None else asc.get("family_p_bh_fdr")
                hm_s = f"{hm_v:.4g}" if hm_v is not None else "-"
                bh_s = f"{bh_v:.4g}" if bh_v is not None else "-"
                xu = f" ({asc['x_unit']})" if asc.get("x_unit") else ""
                yu = f" ({asc['y_unit']})" if asc.get("y_unit") else ""
                lines.append(
                    f"| `{asc['x_col']}`{xu} vs `{asc['y_col']}`{yu} | {asc['n_valid']} | **{asc['test_name']}** | "
                    f"{asc['spearman']['rho']:.4f} (`{asc['spearman']['ci_95_paired_bootstrap']}`) | "
                    f"{asc['pearson']['r']:.4f} (`{asc['pearson']['ci_95_fisher_z']}`) | "
                    f"{asc['p_value']:.4g} | {hm_s} / {bh_s} |"
                )
            lines.append("")

        reg = dsa.get("multiple_regression")
        if reg and reg.get("status") == "ok" and "assumption_checks" in reg:
            ac = reg["assumption_checks"]
            inf_d = reg.get("influence_diagnostics") or {}
            cl_inf = reg.get("cluster_inference")
            f_disp = f"{reg['f_statistic']:.3f}" if reg.get("f_statistic") is not None else f"UNAVAILABLE ({reg.get('robust_hc3_wald_status')})"
            p_disp = f"{reg['p_value']:.4g}" if reg.get("p_value") is not None else "UNAVAILABLE"
            cf_disp = f"{reg['classical_ols_f_statistic']:.3f}" if reg.get("classical_ols_f_statistic") is not None else "UNAVAILABLE"
            cp_disp = f"{reg['classical_ols_f_p_value']:.4g}" if reg.get("classical_ols_f_p_value") is not None else "UNAVAILABLE"
            bp_disp = f"{ac['koenker_breusch_pagan_p']:.4g}" if ac.get("koenker_breusch_pagan_p") is not None else "N/A"
            lines.extend(
                [
                    f"### 2.5 Multivariable QR-OLS Regression (`{reg['target_col']}`, `{reg['se_inference_type']}`)",
                    f"- **In-Sample Fit (`N={reg['n_valid']}`)**: `R^2 = {reg['r_squared']:.4f}`, `Adjusted R^2 = {reg['adj_r_squared']:.4f}` (`95% CI = {reg['ci_95']}`), "
                    f"Primary Model `F({reg['df_model']}, {reg['df_residual']}) = {f_disp}`, `p = {p_disp}` "
                    f"(Classical Homoscedastic `F = {cf_disp}`, `p = {cp_disp}`), `RMSE = {reg.get('rmse', 0.0):.4g}`",
                    f"- **Residual, Leverage & Collinearity Diagnostics**: Koenker Breusch-Pagan `p = {bp_disp}`, "
                    f"Residual Shapiro `p = {ac['residual_normality_diagnostic']['shapiro_p']}`, Max `VIF = {ac['max_vif']}`, "
                    f"Max Leverage `h_ii = {inf_d.get('max_leverage_h_ii')}` (`>2k/n`: `{inf_d.get('high_leverage_count_gt_2k_over_n')}`), "
                    f"Max Cook's `D = {inf_d.get('max_cooks_d')}` (`>4/n`: `{inf_d.get('influential_cooks_gt_4_over_n_count')}`)",
                ]
            )
            if cl_inf:
                lines.append(
                    f"- **Cluster-Robust Dependence Audit (`{cl_inf['cluster_estimator']}`)**: "
                    f"`G = {cl_inf['n_clusters']}` `{cl_inf['cluster_key_name']}` clusters (`df = {cl_inf['df_cluster']}`, "
                    f"max cluster size = `{cl_inf['max_cluster_size']}`, max CR1/HC3 SE ratio = `{cl_inf['max_slope_se_ratio_cr1_vs_hc3']}x`)"
                )
            lines.extend(
                [
                    "",
                    "| Term | Slope Unit | Estimate | Row SE (95% CI) | Cluster CR1 SE (95% CI) | Row Raw p | Holm / BH p | Std Beta | VIF |",
                    "| --- | --- | ---: | --- | --- | ---: | --- | ---: | ---: |",
                ]
            )
            for c in reg["coefficients"]:
                hm_c = f"{c['p_holm']:.4g}" if c.get("p_holm") is not None else "-"
                bh_c = f"{c['p_bh_fdr']:.4g}" if c.get("p_bh_fdr") is not None else "-"
                ps = f"{c['p_value']:.4g}" if c.get("p_value") is not None else "-"
                cl_str = (
                    f"{c['se_cluster_cr1']:.4g} (`{c['ci_95_cluster_cr1']}`)"
                    if c.get("se_cluster_cr1") is not None
                    else "-"
                )
                lines.append(
                    f"| `{c['term']}` | `{c.get('unit', '-')}` | {c['estimate']:.5g} | "
                    f"{c['se']:.4g} (`{c['ci_95']}`) | {cl_str} | "
                    f"{ps} | {hm_c} / {bh_c} | {c.get('standardized_beta_dimensionless')} | {c.get('vif') or '-'} |"
                )
            lines.append("")

            curv = reg.get("age_curvature_companion")
            if isinstance(curv, dict) and curv.get("status") == "ok":
                ac_c = curv["supported_age_contrast"]
                lines.extend(
                    [
                        f"#### 2.5a Prespecified `ln({curv['age_col']})` Curvature Companion & Grouped Formulation CV (`N={curv['n_complete_shared']}`)",
                        f"- **Linear Age Formula**: `{curv['raw_age_formula']}` -> In-sample `Adj R^2 = {curv['raw_age_adj_r2']:.4f}`, `RMSE = {curv['raw_age_rmse']:.4g}`, "
                        f"Grouped {curv['grouped_cv_n_folds']}-Fold CV (`{curv['grouped_cv_n_formulation_groups']}` formulation groups) `RMSE = {curv['grouped_cv_rmse_raw_age']:.4g}` (`CV R^2 = {curv['grouped_cv_r2_raw_age']:.4f}`)",
                        f"- **Log-Age Companion Formula**: `{curv['log_age_formula']}` -> In-sample `Adj R^2 = {curv['log_age_adj_r2']:.4f}` (`delta = {curv['delta_adj_r2']:+.4f}`), `RMSE = {curv['log_age_rmse']:.4g}`, "
                        f"Grouped {curv['grouped_cv_n_folds']}-Fold CV `RMSE = {curv['grouped_cv_rmse_log_age']:.4g}` (`CV R^2 = {curv['grouped_cv_r2_log_age']:.4f}`)",
                        f"- **Supported `{ac_c['from_age']} -> {ac_c['to_age']}` {ac_c['age_unit']} Contrast** (observed support `{ac_c['observed_age_support']}`): "
                        f"Log-age model `{ac_c['log_age_model_contrast']:+}` `{ac_c['target_unit'] or ''}` (HC3 95% CI `{ac_c['log_age_contrast_ci_95_hc3']}`, Cluster-CR1 95% CI `{ac_c['log_age_contrast_ci_95_cluster_cr1']}`) "
                        f"vs Linear raw-age `{ac_c['raw_age_model_contrast']:+}` `{ac_c['target_unit'] or ''}` (HC3 95% CI `{ac_c['raw_age_contrast_ci_95_hc3']}`, Cluster-CR1 95% CI `{ac_c['raw_age_contrast_ci_95_cluster_cr1']}`)",
                        f"- {curv['shape_limit']} Fold sizes, cluster overlap and held-out errors are recorded in `out_of_fold_audit`.",
                        "",
                    ]
                )

            for lim in reg.get("limitations", []):
                lines.append(f"- *Model & Support Caveat*: {lim}")
            lines.append("")

        ok_cont = [c for c in dsa["contingency_analyses"] if c.get("status") == "ok"]
        if ok_cont:
            lines.extend(
                [
                    "### 2.5b Categorical Contingency Analyses",
                    "| Row x Col | Shape (N) | Min Expected | Selected Method | p-value | Cramér's V (95% CI) |",
                    "| --- | --- | ---: | --- | ---: | --- |",
                ]
            )
            for ct in ok_cont:
                lines.append(
                    f"| `{ct['row_col']}` x `{ct['col_col']}` | {ct['shape']} ({ct['n_valid']}) | "
                    f"{ct['assumption_checks']['min_expected_cell_count']} | **{ct['test_name']}** | "
                    f"{ct['p_value']:.4g} | {ct['effect_size_value']} (`{ct['ci_95']}`) |"
                )
            lines.append("")

        if dsa.get("duplicate_sensitivity"):
            dsens = dsa["duplicate_sensitivity"]
            lines.extend(
                [
                    "### 2.5c Frozen-Procedure Replicate, Formulation-Cluster & Conflict Sensitivity",
                    f"- **Evaluated Alternate Grains**: `{dsens['alternate_grains_evaluated']}` | "
                    f"`all_primary_conclusions_invariant = {dsens['all_primary_conclusions_invariant']}`",
                    f"- **Inference vs Weighting Distinction**: {dsens.get('inference_vs_weighting_note', '')}",
                    "| Alternate Grain (N_base -> N_alt) | Driver | Frozen Procedure & Target | Estimand | Baseline Effect (95% CI) | Alternate Effect (95% CI) | Delta | Decision Invariant |",
                    "| --- | --- | --- | --- | --- | --- | ---: | --- |",
                ]
            )
            for cmp_r in dsens.get("comparisons", []):
                lines.append(
                    f"| `{cmp_r['alternate_grain']}` ({cmp_r['n_baseline']}->{cmp_r['n_alternate']}) | `{cmp_r.get('change_driver', '-')}` | "
                    f"`{cmp_r.get('procedure_frozen', '')}`: `{cmp_r['test']}` | `{cmp_r['estimand']}` | "
                    f"{cmp_r['effect_baseline']} (`{cmp_r.get('ci_95_baseline')}`) | "
                    f"{cmp_r['effect_alternate']} (`{cmp_r.get('ci_95_alternate')}`) | {cmp_r['effect_delta']} | `{cmp_r['decision_invariant_0_05']}` |"
                )
            lines.append("")

        if dsa["chart_selection_rationale"]:
            lines.append("### 2.6 Diagnostic Figures (Navigable PNG Previews + Editable Vector SVGs)")
            for ch in dsa["chart_selection_rationale"]:
                if ch.get("figure_path"):
                    rel_png = ch.get("relative_png") or f"figures/{Path(ch['figure_path']).name}"
                    rel_svg = ch.get("relative_svg")
                    svg_part = f" | [Editable Vector SVG]({rel_svg})" if rel_svg else ""
                    lines.append(
                        f"- **[{Path(rel_png).name}]({rel_png})**{svg_part} ({ch['chart_type']}): {ch['why_selected']} "
                        f"*({ch['rejected_alternatives']})*"
                    )
                elif ch.get("error"):
                    lines.append(f"- **[PLOT_ERROR] `{ch.get('chart_type')}`**: `{ch['error']}`")
            lines.append("")

        if dsa["anomalies"] or dsa["needs_human_confirmation"]:
            lines.append("### 2.7 Data Anomalies, Uncertainties & Human Confirmation Queue")
            for an in dsa["anomalies"]:
                lines.append(f"- **[{an['severity'].upper()}] `{an['type']}`**: {an['detail']}")
            for nc in dsa["needs_human_confirmation"]:
                lines.append(f"- **[NEEDS_CONFIRMATION] `{nc['column']}` (`{nc['issue']}`)**: {nc['question']}")
            lines.append("")

    # Section 3: Technical Appendix (SQLite Schema & Runtime Manifest)
    lines.append("## 3. Technical Appendix: SQLite Schema Audit & Runtime Reproducibility")
    if sqlite_profiles:
        for dbp in sqlite_profiles:
            lines.append(f"### 3.1 Database: `{dbp['db_name']}` (`status={dbp['status']}`)")
            if dbp.get("error"):
                lines.append(f"- **Connection/Query Error**: `{dbp['error']}`")
                continue
            for te in dbp.get("table_errors", []):
                lines.append(f"- **Object Warning (`{te['object_name']}`)**: `{te['error']}`")
            for jg in dbp.get("join_grain_diagnostics", []):
                lines.append(
                    f"- **FK Grain (`{jg['child_table']}` -> `{jg['parent_table']}`)**: "
                    f"`accepted={jg.get('join_accepted')}`, `pairs={jg.get('fk_pairs')}`, `child_rows={jg.get('child_rows')}`, "
                    f"`parent_unique={jg.get('parent_key_unique')}`, `null_fk={jg.get('child_null_fk_rows')}`, "
                    f"`unmatched_nonnull_fk={jg.get('child_unmatched_nonnull_fk_rows')}`, "
                    f"`max_child_per_key={jg.get('max_child_rows_per_key')}`"
                )
            lines.append("| Object | Type | Role | Row Count | Primary Keys | Foreign Keys | Columns (Declared Type) |")
            lines.append("| --- | --- | --- | ---: | --- | --- | --- |")
            for t in dbp["tables"]:
                pks = ", ".join(t.get("pk_columns", [])) or "-"
                fks = ", ".join(f"{fk['from_col']}->{fk['ref_table']}.{fk['to_col'] or 'PK'}" for fk in t.get("foreign_keys", [])) or "-"
                cols_s = ", ".join(f"`{c['name']}` ({c['declared_type'] or 'ANY'})" for c in t["columns"])
                lines.append(f"| `{t['name']}` | {t['object_type']} | {t['role']} | {t['row_count']} | {pks} | {fks} | {cols_s} |")
            lines.append("")

    lines.extend(
        [
            "### 3.2 Runtime Environment & Deterministic Replay",
            f"- **Python**: `{env_manifest['python_version']}` | **NumPy**: `{env_manifest['packages']['numpy']}` | "
            f"**SciPy**: `{env_manifest['packages']['scipy']}` | **Pandas**: `{env_manifest['packages']['pandas']}` | "
            f"**Matplotlib**: `{env_manifest['packages']['matplotlib']}` | **SQLite**: `{env_manifest['packages']['sqlite3']}` | "
            f"**Fixed Seed**: `{env_manifest['random_seed']}` | **Toolkit SHA-256**: `{env_manifest.get('toolkit_sha256_16')}`",
            "- **Replay Command**: `python3 -B reproduce_analysis.py` (verifies input & toolkit SHA-256 hashes and replays `executed_plan.json` into `./repro_verify_output` without clobbering `result.json`).",
            "",
        ]
    )
    return "\n".join(lines)


def write_reproducibility_script(
    target_py: Path,
    case_path: Path | None,
    plan_path: Path,
    extra_roots: list[Path] | None,
    seed: int = 42,
) -> None:
    """Emit portable reproduction script verifying SHA-256 hashes & replaying `executed_plan.json`."""
    roots_repr = [str(Path(r).resolve()) for r in (extra_roots or [])]
    fallback_tk = str(Path(__file__).resolve())
    code = f'''#!/usr/bin/env python3
"""Portable deterministic reproduction script generated by sci-stats-assumption-interpreter (seed={seed}).

Verifies recorded input & toolkit SHA-256 fingerprints from `executed_plan.json` and replays the
exact bound SQL, source, and variable roles into `./repro_verify_work` and `./repro_verify_output`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

FALLBACK_TOOLKIT = Path({fallback_tk!r})
DEFAULT_CASE = Path({str(case_path.resolve()) if (case_path and case_path.exists()) else "/input/case.json"!r})
DEFAULT_PLAN = Path({str(plan_path.resolve())!r})
EXTRA_ROOTS = {roots_repr!r}
SEED = {seed}


def _sha256_16(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:16]


def _locate_toolkit(override: Path | None) -> Path:
    if override and override.is_file():
        return override
    env_tk = os.environ.get("SCI_STATS_TOOLKIT")
    if env_tk and Path(env_tk).is_file():
        return Path(env_tk)
    for cand in (
        Path("/skills/weekly-skill/scripts/stats_toolkit.py"),
        Path("/app/submission/scripts/stats_toolkit.py"),
        Path("scripts/stats_toolkit.py"),
        FALLBACK_TOOLKIT,
    ):
        if cand.is_file():
            return cand
    return FALLBACK_TOOLKIT


def _verify_plan_hashes(plan_file: Path, tk_path: Path) -> dict[str, object]:
    audit = {{"plan_found": plan_file.is_file(), "input_hash_mismatches": [], "toolkit_hash_matched": None}}
    if not plan_file.is_file():
        return audit
    obj = json.loads(plan_file.read_text(encoding="utf-8"))
    rec_tk = obj.get("toolkit_sha256_16")
    if rec_tk and tk_path.is_file():
        audit["toolkit_hash_matched"] = (_sha256_16(tk_path) == rec_tk)
    fps = obj.get("input_fingerprints") or {{}}
    for fpath_str, meta in fps.items():
        fp = Path(fpath_str)
        if not fp.is_file() or _sha256_16(fp) != meta.get("sha256_16"):
            audit["input_hash_mismatches"].append(fpath_str)
    return audit


def main() -> int:
    ap = argparse.ArgumentParser(description="Replay deterministic statistical analysis from executed_plan.json")
    ap.add_argument("--toolkit", type=Path, default=None)
    ap.add_argument("--case", type=Path, default=DEFAULT_CASE)
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--work", type=Path, default=Path("./repro_verify_work"))
    ap.add_argument("--output", type=Path, default=Path("./repro_verify_output"))
    ap.add_argument("--allow-input-drift", action="store_true")
    args = ap.parse_args()

    tk = _locate_toolkit(args.toolkit)
    hash_audit = _verify_plan_hashes(args.plan, tk)
    if hash_audit["input_hash_mismatches"] and not args.allow_input_drift:
        sys.stderr.write(f"Input SHA-256 drift detected on replay: {{hash_audit['input_hash_mismatches']}}\\n")
        return 3

    plan_seed = SEED
    if args.plan.is_file():
        try:
            p_obj = json.loads(args.plan.read_text(encoding="utf-8"))
            if isinstance(p_obj.get("seed"), int):
                plan_seed = p_obj["seed"]
        except Exception:
            pass

    cmd = [
        sys.executable,
        "-B",
        str(tk),
        "run",
        "--case", str(args.case),
        "--work", str(args.work),
        "--output", str(args.output),
        "--seed", str(plan_seed),
    ]
    if args.plan.is_file():
        cmd.extend(["--plan", str(args.plan)])
    for root in EXTRA_ROOTS:
        cmd.extend(["--input-dir", root])
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
'''
    target_py.parent.mkdir(parents=True, exist_ok=True)
    target_py.write_text(code, encoding="utf-8", newline="\n")


def run_preflight_inspection(
    case_path: Path | None,
    extra_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Compact <150ms schema & header-only preflight inspection (zero bulk table loading!)."""
    t0 = time.perf_counter()
    spec = inspect_case_contract(case_path, include_task_md=True)
    discovered = discover_case_inputs(case_path, extra_roots=extra_roots)

    sqlite_summaries: list[dict[str, Any]] = []
    for db_str in discovered["sqlite_files"]:
        db_prof = introspect_sqlite_database(Path(db_str), metadata_only=True)
        sqlite_summaries.append(
            {
                "db_path": db_str,
                "status": db_prof["status"],
                "tables": [
                    {
                        "name": t["name"],
                        "role": t["role"],
                        "row_count": t["row_count"],
                        "pk_columns": t["pk_columns"],
                        "columns": [c["name"] for c in t["columns"]],
                    }
                    for t in db_prof.get("tables", [])
                ],
                "join_grain_diagnostics": db_prof.get("join_grain_diagnostics", []),
            }
        )

    tabular_summaries: list[dict[str, Any]] = []
    for tab_str in discovered["tabular_files"]:
        try:
            ds_head = load_tabular_file(Path(tab_str), max_rows=5)
            for d in ds_head:
                tabular_summaries.append(
                    {
                        "file_path": tab_str,
                        "table_name": d["table_name"],
                        "columns": list(d["dataframe"].columns),
                    }
                )
        except Exception as exc:
            tabular_summaries.append({"file_path": tab_str, "error": f"{type(exc).__name__}: {exc}"})

    mentions_reg, prohibits_reg = _detect_task_regression_intent(spec.get("task_md", ""))
    return {
        "status": "ok",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "required_contract_leaves": sorted(spec["required_leaf_pointers"].keys()),
        "task_mentions_regression": mentions_reg,
        "task_prohibits_regression": prohibits_reg,
        "sqlite_candidates": sqlite_summaries,
        "tabular_candidates": tabular_summaries,
        "metadata_files": discovered["metadata_files"],
    }


def run_case_pipeline(
    case_path: Path | None,
    work_dir: Path,
    output_dir: Path,
    extra_roots: list[Path] | None = None,
    plan_path: Path | None = None,
    cli_overrides: dict[str, tuple[bool, Any]] | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Execute checkpoint -> strict binding -> mirror verification -> stats -> pre-plot commit -> plots -> finalize."""
    t0 = time.perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / "result.json"

    # Stage 1: Immediate partial checkpoint (<30ms) BEFORE plan parsing so errors never leave missing result.json!
    spec = inspect_case_contract(case_path, include_task_md=True)
    checkpoint_payload = init_checkpoint(spec, result_path, preserve_existing_valid=False, work_dir=work_dir)
    t_ckpt = time.perf_counter()
    checkpoint_ms = round((t_ckpt - t0) * 1000.0, 2)

    env_manifest = collect_environment_manifest(seed=seed)
    atomic_write_json(work_dir / "environment_manifest.json", env_manifest)
    atomic_write_json(output_dir / "environment_manifest.json", env_manifest)

    db_failures: list[dict[str, Any]] = []
    try:
        plan = resolve_execution_plan(
            spec,
            case_path=case_path,
            extra_roots=extra_roots,
            plan_path=plan_path,
            cli_overrides=cli_overrides,
        )
    except PlanValidationError as plan_exc:
        err_rec = {"status": "invalid_execution_plan", "error": str(plan_exc)}
        db_failures.append(err_rec)
        fail_sr = {
            "case_id": spec["case_id"],
            "task_completion": {"complete": False, "reason": "invalid_execution_plan", "error": str(plan_exc)},
            "ingestion_failures": db_failures,
            "datasets": [],
        }
        atomic_write_json(work_dir / "statistical_results.json", fail_sr)
        atomic_write_json(output_dir / "statistical_results.json", fail_sr)
        append_contract_list_item(checkpoint_payload, "uncertainty", {"type": "invalid_execution_plan", "detail": str(plan_exc)}, spec)
        atomic_write_json(result_path, checkpoint_payload)
        fin_rep = finalize_result(case_path=case_path, result_path=result_path, work_dir=work_dir, output_root=output_dir, strict=False)
        return {
            "status": "pipeline_failed_invalid_plan",
            "pipeline_ok": False,
            "task_complete": False,
            "schema_valid": fin_rep["schema_valid"],
            "case_id": spec["case_id"],
            "errors": [str(plan_exc)],
            "result_json": str(result_path),
        }

    dedup_policy = str(plan.get("dedup_policy") or "auto")
    estimand_policy = str(plan.get("estimand_policy") or "assumption_gated")

    # Stage 2: Auto-discover & fingerprint inputs while keeping comparison mirrors available!
    discovered = discover_case_inputs(case_path, extra_roots=extra_roots)
    pinned_data_real: str | None = plan.get("resolved_data_path")
    if pinned_data_real:
        dp = Path(pinned_data_real)
        if is_sqlite_file(dp) and pinned_data_real not in discovered["sqlite_files"]:
            discovered["sqlite_files"].insert(0, pinned_data_real)
        elif not is_sqlite_file(dp) and pinned_data_real not in discovered["tabular_files"]:
            discovered["tabular_files"].insert(0, pinned_data_real)
        if pinned_data_real not in discovered["file_fingerprints"]:
            discovered["file_fingerprints"][pinned_data_real] = {
                "name": dp.name,
                "discovery_origin": "explicit_plan_data_path",
                "bytes": int(dp.stat().st_size),
                "sha256_16": file_sha256_prefix(dp),
            }
    atomic_write_json(work_dir / "discovered_inputs.json", discovered)

    # IMPORTANT: Never include task.md prose in data-source provenance_texts!
    scoped_dict, prov_texts = parse_dictionary_from_metadata_files(discovered["metadata_files"])

    sqlite_profiles: list[dict[str, Any]] = []
    raw_datasets: list[dict[str, Any]] = []
    pinned_candidate_ids: set[str] = set()
    has_explicit_pin = bool(pinned_data_real or plan.get("table_name") or plan.get("sql_query"))

    # Validate explicit `--sql` database binding upfront (never blindly run SQL against every discovered DB!)
    sql_target_db: str | None = None
    if plan.get("sql_query"):
        if pinned_data_real:
            if not is_sqlite_file(Path(pinned_data_real)):
                db_failures.append({"source_path": pinned_data_real, "status": "invalid_sql_target", "error": "--sql requires a SQLite database in --data."})
            else:
                sql_target_db = pinned_data_real
        elif len(discovered["sqlite_files"]) == 1:
            sql_target_db = discovered["sqlite_files"][0]
        elif len(discovered["sqlite_files"]) == 0:
            db_failures.append({"status": "missing_sql_database", "error": "Explicit --sql query supplied, but 0 SQLite databases were discovered."})
        else:
            db_failures.append(
                {
                    "status": "ambiguous_sql_target_database",
                    "error": f"Explicit --sql query requires --data when multiple SQLite databases exist: {discovered['sqlite_files']}",
                }
            )

    for db_str in discovered["sqlite_files"]:
        db_p = Path(db_str)
        db_real = str(db_p.resolve())
        is_pinned_db = (pinned_data_real is not None and db_real == pinned_data_real)
        # Skip unrelated SQLite databases unless needed; only introspect pinned DB (or all DBs when unpinned)
        if pinned_data_real is not None and not is_pinned_db:
            continue

        db_prof = introspect_sqlite_database(db_p)
        scoped_dict = merge_scoped_dictionaries(scoped_dict, db_prof.get("dictionary_map", {}))
        loaded = db_prof.pop("loaded_datasets", [])
        sqlite_profiles.append(db_prof)
        if db_prof["status"] != "ok":
            db_failures.append({"db_path": db_str, "status": db_prof["status"], "error": db_prof["error"]})

        if plan.get("sql_query") and sql_target_db == db_real:
            try:
                sql_q = ensure_readonly_sql(str(plan["sql_query"]))
                conn = connect_sqlite_readonly(db_p)
                try:
                    df_custom = pd.read_sql_query(sql_q, conn)
                finally:
                    conn.close()
                db_prof["sql_queries_executed"].append({"purpose": "plan_bound_sql", "sql": sql_q})
                sql_ds_id = make_stable_dataset_id(db_p, "plan_sql")
                raw_datasets.insert(
                    0,
                    {
                        "dataset_id": sql_ds_id,
                        "source_type": "sqlite_task_sql",
                        "source_path": db_real,
                        "source_stem": db_p.stem,
                        "table_name": plan.get("table_name") or "task_sql_extract",
                        "sql_query": sql_q,
                        "declared_pk_columns": [plan["obs_key"]] if plan.get("obs_key") else [],
                        "provenance_records": db_prof.get("provenance_records", []),
                        "dataframe": df_custom,
                    },
                )
                pinned_candidate_ids.add(sql_ds_id)
            except Exception as sql_exc:
                db_failures.append({"db_path": db_real, "status": "required_sql_failed", "error": f"{type(sql_exc).__name__}: {sql_exc}"})
        elif not plan.get("sql_query"):
            for ld in loaded:
                ld["source_path"] = db_real
                t_req = plan.get("table_name")
                t_matches = (t_req is None) or (ld["table_name"] == t_req or f"{ld['table_name']}_joined" == t_req)
                if (pinned_data_real is None or is_pinned_db) and t_matches:
                    if has_explicit_pin:
                        pinned_candidate_ids.add(ld["dataset_id"])
                raw_datasets.append(ld)

    # Always load flat tabular files too so mirrors can be reconciled against an explicitly pinned SQLite table!
    for tab_str in discovered["tabular_files"]:
        tab_real = str(Path(tab_str).resolve())
        is_pinned_tab = (pinned_data_real is not None and tab_real == pinned_data_real)
        try:
            loaded_tabs = load_tabular_file(Path(tab_real))
            for lt in loaded_tabs:
                lt["source_path"] = tab_real
                t_req = plan.get("table_name")
                t_matches = (t_req is None) or (lt["table_name"] == t_req or Path(lt["table_name"]).stem == t_req)
                if is_pinned_tab and t_matches and not plan.get("sql_query"):
                    pinned_candidate_ids.add(lt["dataset_id"])
                elif pinned_data_real is None and t_req is not None and t_matches and not plan.get("sql_query"):
                    pinned_candidate_ids.add(lt["dataset_id"])
                raw_datasets.append(lt)
        except Exception as exc:
            if is_pinned_tab:
                db_failures.append({"file_path": tab_real, "status": "explicit_tabular_load_failed", "error": f"{type(exc).__name__}: {exc}"})
            else:
                # Non-fatal warning on unrelated unpinned candidate file
                db_failures.append({"file_path": tab_real, "status": "unpinned_candidate_load_warning", "non_fatal": True, "error": f"{type(exc).__name__}: {exc}"})

    t_load = time.perf_counter()

    # Enforce strict failure when an explicit `--data`, `--table`, or `--sql` pin matched nothing or failed!
    fatal_pin_failure = False
    if has_explicit_pin and not pinned_candidate_ids:
        fatal_pin_failure = True
        avail_tables = [f"{Path(d['source_path']).name}::{d['table_name']}" for d in raw_datasets]
        if not any(f.get("status") in {"required_sql_failed", "ambiguous_sql_target_database", "missing_sql_database", "invalid_sql_target", "explicit_tabular_load_failed"} for f in db_failures):
            db_failures.append(
                {
                    "status": "explicit_relation_not_found",
                    "error": (
                        f"Explicit source/table binding (data={plan.get('data_path')!r}, table={plan.get('table_name')!r}) "
                        f"did not match any loaded relation; available: {avail_tables}"
                    ),
                }
            )

    # Stage 3: Clean & profile candidates, then reconcile mirrors & select authoritative dataset(s)
    role_overrides = {
        "obs_key": plan.get("obs_key"),
        "group_col": plan.get("group_col"),
        "target_col": plan.get("regression_target") or plan.get("target_col"),
        "feature_cols": plan.get("feature_cols"),
    }

    cleaned_candidates: list[dict[str, Any]] = []
    comparison_only_ids: set[str] = set()
    used_ds_ids: set[str] = set()

    if not fatal_pin_failure:
        for ds_rec in raw_datasets:
            orig_id = ds_rec["dataset_id"]
            is_pinned_cand = orig_id in pinned_candidate_ids
            uid = orig_id
            seq = 2
            while uid in used_ds_ids:
                uid = f"{orig_id}_{seq}"
                seq += 1
            used_ds_ids.add(uid)
            ds_rec["dataset_id"] = uid
            if has_explicit_pin and not is_pinned_cand:
                comparison_only_ids.add(uid)

            try:
                prof = clean_and_profile_dataset(
                    ds_rec,
                    dictionary_map=scoped_dict,
                    dedup_policy=dedup_policy,
                    role_overrides=role_overrides if (not has_explicit_pin or is_pinned_cand) else {},
                    provenance_texts=prov_texts,
                )
                cleaned_candidates.append(prof)
            except Exception as ds_exc:
                db_failures.append(
                    {
                        "dataset_id": uid,
                        "source_path": ds_rec.get("source_path"),
                        "non_fatal": has_explicit_pin and not is_pinned_cand,
                        "status": "dataset_clean_failed",
                        "error": f"{type(ds_exc).__name__}: {ds_exc}",
                    }
                )

    selected_profiles, mirror_reconciliations = reconcile_and_select_authoritative_datasets(
        cleaned_candidates,
        task_md=spec.get("task_md", ""),
        preferred_data=pinned_data_real or plan.get("data_path"),
        preferred_table=plan.get("table_name"),
        comparison_only_ids=comparison_only_ids,
    )
    if not plan.get("analyze_all_discovered") and len(selected_profiles) > 1:
        if has_explicit_pin:
            selected_profiles = selected_profiles[:1]
        else:
            tlow = (spec.get("task_md") or "").lower()
            kept: list[dict[str, Any]] = []
            for idx_p, sp in enumerate(selected_profiles):
                t_stem = sp["table_name"].lower()
                if idx_p == 0 or (len(t_stem) >= 4 and re.search(rf"(?<![a-z0-9_]){re.escape(t_stem)}(?![a-z0-9_])", tlow)):
                    kept.append(sp)
            selected_profiles = kept

    t_reconcile = time.perf_counter()

    # Stage 4a: Compute All Statistical Analyses FIRST (before plotting!) so evidence checkpoints early!
    figures_dir = output_dir / "figures"
    work_figures_dir = work_dir / "figures"
    dataset_analyses: list[dict[str, Any]] = []
    selected_df_by_id: dict[str, pd.DataFrame] = {}
    all_cleaning_rules: dict[str, Any] = {}
    outlier_dup_ledger: dict[str, Any] = {}
    row_locator_bundle: dict[str, Any] = {}
    plot_errors: list[dict[str, Any]] = []

    for prof in selected_profiles:
        try:
            clean_csv_name = f"cleaned_{prof['dataset_id']}.csv"
            clean_csv_path = output_dir / clean_csv_name
            prof["clean_dataframe"].to_csv(clean_csv_path, index=False, encoding="utf-8")
            if work_dir.resolve() != output_dir.resolve():
                prof["clean_dataframe"].to_csv(work_dir / clean_csv_name, index=False, encoding="utf-8")

            row_locator_bundle[prof["dataset_id"]] = prof.get("row_locator_map", [])
            all_cleaning_rules[prof["dataset_id"]] = {
                "cleaned_csv_path": str(clean_csv_path),
                "raw_shape": prof["raw_shape"],
                "clean_shape": prof["clean_shape"],
                "duplicate_audit": prof["duplicate_audit"],
                "rules_applied": prof["cleaning_rules_applied"],
            }

            analysis = analyze_cleaned_dataset(
                prof,
                figures_dir=None,
                seed=seed,
                task_md=spec.get("task_md", ""),
                explicit_group_col=plan.get("group_col"),
                explicit_target_col=plan.get("target_col"),
                explicit_features=plan.get("feature_cols"),
                explicit_reg_target=plan.get("regression_target"),
                explicit_task_mode=plan.get("task_mode"),
                estimand_policy=estimand_policy,
                task_mentions_regression=bool(plan.get("task_mentions_regression")),
                task_prohibits_regression=bool(plan.get("task_prohibits_regression")),
                render_plots=False,
            )
            full_out_rows = analysis.pop("_full_outlier_ledger", {})
            outlier_dup_ledger[prof["dataset_id"]] = {
                "source_path": prof["source_path"],
                "table_name": prof["table_name"],
                "duplicate_audit": prof["duplicate_audit"],
                "flagged_outliers_by_column": full_out_rows,
            }
            analysis["cleaned_csv_path"] = str(clean_csv_path)
            analysis["cleaned_csv_name"] = clean_csv_name
            analysis["exported_tables"] = export_tabular_contrast_and_diagnostic_tables(analysis, [work_dir, output_dir])
            selected_df_by_id[prof["dataset_id"]] = prof["clean_dataframe"]
            dataset_analyses.append(analysis)
        except Exception as an_exc:
            db_failures.append(
                {
                    "dataset_id": prof.get("dataset_id"),
                    "source_path": prof.get("source_path"),
                    "status": "dataset_analysis_failed",
                    "error": f"{type(an_exc).__name__}: {an_exc}",
                }
            )

    t_stats = time.perf_counter()

    fatal_failures = [f for f in db_failures if not f.get("non_fatal")]
    all_ds_complete = bool(dataset_analyses) and all(
        d.get("dataset_task_completion", {}).get("complete", False) for d in dataset_analyses
    )
    task_complete = bool(all_ds_complete and not fatal_failures and not fatal_pin_failure)
    task_completion_record = {
        "complete": task_complete,
        "datasets_analyzed": len(dataset_analyses),
        "fatal_ingestion_or_binding_failures": len(fatal_failures),
        "per_dataset": {d["dataset_id"]: d.get("dataset_task_completion") for d in dataset_analyses},
    }

    public_plan = {k: v for k, v in plan.items() if not k.startswith("_")}
    executed_plan_record = {
        "executed_plan_version": "4.0",
        "case_id": spec["case_id"],
        "toolkit_sha256_16": env_manifest["toolkit_sha256_16"],
        "resolved_plan": public_plan,
        "resolved_dataset_bindings": {d["dataset_id"]: d.get("resolved_bindings") for d in dataset_analyses},
        "input_fingerprints": discovered.get("file_fingerprints", {}),
        "mirror_reconciliation": mirror_reconciliations,
        "authoritative_datasets_analyzed": [d["dataset_id"] for d in dataset_analyses],
        "seed": seed,
    }

    for fname, obj in (
        ("executed_plan.json", executed_plan_record),
        ("cleaning_rules.json", all_cleaning_rules),
        ("outlier_and_duplicate_ledger.json", outlier_dup_ledger),
        ("row_locator_map.json", row_locator_bundle),
    ):
        atomic_write_json(work_dir / fname, obj)
        atomic_write_json(output_dir / fname, obj)

    # Pre-plot statistical & contract checkpoint (protects computed answers even if plotting is interrupted!)
    pre_plot_ledger = build_evidence_ledger(env_manifest, sqlite_profiles, dataset_analyses, mirror_reconciliations)
    for l_path in (work_dir / "evidence_ledger.jsonl", output_dir / "evidence_ledger.jsonl"):
        with l_path.open("w", encoding="utf-8", newline="\n") as fh:
            for entry in pre_plot_ledger:
                fh.write(json.dumps(sanitize_for_json(entry), ensure_ascii=False, allow_nan=False) + "\n")

    pre_plot_payload = copy.deepcopy(checkpoint_payload)
    pre_plot_results_stub = {
        "case_id": spec["case_id"],
        "task_completion": task_completion_record,
        "executed_plan": executed_plan_record,
        "environment": env_manifest,
        "mirror_reconciliation": mirror_reconciliations,
        "sqlite_databases": sqlite_profiles,
        "datasets": [
            {k: v for k, v in d.items() if not k.startswith("_") and k != "multiple_regression"}
            | (
                {"multiple_regression": {rk: rv for rk, rv in d["multiple_regression"].items() if not rk.startswith("_")}}
                if isinstance(d.get("multiple_regression"), dict)
                else {"multiple_regression": None}
            )
            for d in dataset_analyses
        ],
    }
    atomic_write_json(work_dir / "statistical_results.json", pre_plot_results_stub)
    pre_prov, _ = project_analysis_to_contract(pre_plot_payload, spec, pre_plot_results_stub, "", pre_plot_ledger)
    atomic_write_json(result_path, sanitize_for_json(pre_plot_payload))
    save_answer_provenance(pre_prov, spec["case_id"], work_dir, result_path, run_id="pre_plot_stats_checkpoint")

    # Stage 4b: Render Diagnostic Figures (Dual PNG + SVG) & Clean Temporary Plot Arrays
    for dsa in dataset_analyses:
        num_inv = dsa.pop("_inferential_numeric_inventory", [])
        umap_ds = dsa.pop("_unit_map", {})
        df_plot = selected_df_by_id.get(dsa["dataset_id"])
        if df_plot is not None:
            charts = generate_diagnostic_plots(
                df=df_plot,
                dataset_id=dsa["dataset_id"],
                group_tests=dsa["group_comparisons"],
                associations=dsa["bivariate_associations"],
                regression_res=dsa["multiple_regression"],
                numeric_cols=num_inv,
                unit_map=umap_ds,
                figures_dir=figures_dir,
                seed=seed,
            )
            dsa["chart_selection_rationale"] = charts
            for ch in charts:
                if ch.get("error"):
                    plot_errors.append({"dataset_id": dsa["dataset_id"], **ch})
        strip_temporary_plot_arrays(dsa.get("multiple_regression"))

    if figures_dir.is_dir() and figures_dir.resolve() != work_figures_dir.resolve():
        work_figures_dir.mkdir(parents=True, exist_ok=True)
        for img in figures_dir.glob("*"):
            if img.is_file() and img.suffix.lower() in {".png", ".svg"}:
                shutil.copy2(img, work_figures_dir / img.name)

    t_plots = time.perf_counter()

    t_low_fig = (spec.get("task_md") or "").lower()
    req_fig_in_contract = any(
        any(tok in k.lower() for tok in ("figure", "chart", "plot", "visual"))
        for k in spec.get("required_keys", [])
    )
    req_fig_in_task = any(w in t_low_fig for w in ("figure", "plot", "chart", "visualiz", "图", "可视化"))
    rendered_fig_count = sum(
        1 for d in dataset_analyses for ch in d.get("chart_selection_rationale", []) if ch.get("figure_path")
    )
    if (req_fig_in_contract or req_fig_in_task) and dataset_analyses and rendered_fig_count == 0 and plot_errors:
        task_complete = False
        task_completion_record["complete"] = False
        task_completion_record["missing_required_figures"] = True

    write_reproducibility_script(work_dir / "reproduce_analysis.py", case_path, work_dir / "executed_plan.json", extra_roots, seed=seed)
    write_reproducibility_script(output_dir / "reproduce_analysis.py", case_path, output_dir / "executed_plan.json", extra_roots, seed=seed)

    evidence_ledger = build_evidence_ledger(env_manifest, sqlite_profiles, dataset_analyses, mirror_reconciliations)
    for l_path in (work_dir / "evidence_ledger.jsonl", output_dir / "evidence_ledger.jsonl"):
        with l_path.open("w", encoding="utf-8", newline="\n") as fh:
            for entry in evidence_ledger:
                fh.write(json.dumps(sanitize_for_json(entry), ensure_ascii=False, allow_nan=False) + "\n")

    report_md = render_markdown_report(
        spec["case_id"], env_manifest, sqlite_profiles, dataset_analyses, mirror_reconciliations, db_failures
    )
    (work_dir / "analysis_report.md").write_text(report_md, encoding="utf-8", newline="\n")
    (output_dir / "analysis_report.md").write_text(report_md, encoding="utf-8", newline="\n")

    # Stage 5: Evidence-Bound Contract Projection & Built-In Finalization
    prelim_results = {
        "case_id": spec["case_id"],
        "task_completion": task_completion_record,
        "executed_plan": executed_plan_record,
        "environment": env_manifest,
        "discovered_inputs": discovered,
        "mirror_reconciliation": mirror_reconciliations,
        "ingestion_failures": db_failures,
        "plot_errors": plot_errors,
        "sqlite_databases": sqlite_profiles,
        "datasets": dataset_analyses,
    }
    prov_map, proj_warnings = project_analysis_to_contract(
        checkpoint_payload, spec, prelim_results, report_md, evidence_ledger
    )

    if can_write_key("sources", spec) and isinstance(checkpoint_payload.get("sources"), list):
        checkpoint_payload["sources"] = []
        primary_evs = [e for e in evidence_ledger if e.get("category") != "pairwise_posthoc_contrast"]
        pairwise_evs = [e for e in evidence_ledger if e.get("category") == "pairwise_posthoc_contrast"]
        for ev_item in primary_evs + pairwise_evs:
            append_contract_list_item(checkpoint_payload, "sources", ev_item, spec, deduplicate=True)

    if can_write_key("uncertainty", spec) and isinstance(checkpoint_payload.get("uncertainty"), list):
        checkpoint_payload["uncertainty"] = []
        for pw in proj_warnings:
            append_contract_list_item(checkpoint_payload, "uncertainty", {"type": "projection_coverage_warning", "detail": pw}, spec)
        for fail in db_failures + plot_errors:
            append_contract_list_item(checkpoint_payload, "uncertainty", {"detail": str(fail), **fail}, spec)
        for dsa in dataset_analyses:
            for an in dsa["anomalies"]:
                append_contract_list_item(checkpoint_payload, "uncertainty", {"dataset_id": dsa["dataset_id"], **an}, spec)
            for nc in dsa["needs_human_confirmation"]:
                append_contract_list_item(
                    checkpoint_payload,
                    "uncertainty",
                    {"dataset_id": dsa["dataset_id"], "type": "needs_human_confirmation", "detail": nc["question"], **nc},
                    spec,
                )
        if not dataset_analyses and not db_failures:
            append_contract_list_item(
                checkpoint_payload,
                "uncertainty",
                {"type": "no_datasets_discovered", "detail": "No SQLite or tabular data files were found under /input."},
                spec,
            )

    if spec["contract_kind"] == "unspecified" and spec["allows_extra_top_keys"]:
        checkpoint_payload["environment"] = env_manifest
        checkpoint_payload["executed_plan"] = executed_plan_record
        checkpoint_payload["task_completion"] = task_completion_record
        checkpoint_payload["mirror_reconciliation"] = mirror_reconciliations
        checkpoint_payload["sqlite_databases"] = sqlite_profiles
        checkpoint_payload["datasets_analyzed"] = [
            {
                "dataset_id": d["dataset_id"],
                "task_mode": d["task_mode"],
                "resolved_bindings": d["resolved_bindings"],
                "case_synthesis": d["case_synthesis"],
                "cleaned_csv_path": d["cleaned_csv_path"],
                "exported_tables": d.get("exported_tables"),
                "clean_shape": d["clean_shape"],
                "variant_verification": d["variant_verification"],
                "duplicate_audit": d["duplicate_audit"],
                "duplicate_sensitivity": d["duplicate_sensitivity"],
                "descriptive_statistics": d["descriptive_statistics"],
                "group_comparisons": d["group_comparisons"],
                "paired_comparisons": d["paired_comparisons"],
                "bivariate_associations": d["bivariate_associations"],
                "multiple_regression": d["multiple_regression"],
                "contingency_analyses": d["contingency_analyses"],
                "chart_selection_rationale": d["chart_selection_rationale"],
            }
            for d in dataset_analyses
        ]

    t_end_pre_commit = time.perf_counter()
    stage_timings_ms = {
        "in_process_checkpoint_ms": checkpoint_ms,
        "discovery_and_load_ms": round((t_load - t_ckpt) * 1000.0, 2),
        "cleaning_and_mirror_reconcile_ms": round((t_reconcile - t_load) * 1000.0, 2),
        "statistical_inference_ms": round((t_stats - t_reconcile) * 1000.0, 2),
        "diagnostic_plotting_ms": round((t_plots - t_stats) * 1000.0, 2),
        "report_and_projection_ms": round((t_end_pre_commit - t_plots) * 1000.0, 2),
    }

    full_results = {
        "case_id": spec["case_id"],
        "in_process_checkpoint_ms": checkpoint_ms,
        "stage_timings_ms": stage_timings_ms,
        "total_elapsed_ms": round((t_end_pre_commit - t0) * 1000.0, 2),
        "task_completion": task_completion_record,
        **prelim_results,
    }
    atomic_write_json(work_dir / "statistical_results.json", full_results)
    atomic_write_json(output_dir / "statistical_results.json", full_results)

    append_contract_list_item(
        checkpoint_payload,
        "change_records",
        {
            "timestamp": utc_now_iso(),
            "stage": "automated_statistical_pipeline_and_projection_complete",
            "detail": (
                f"Analyzed {len(dataset_analyses)} authoritative dataset(s) (task_complete={task_complete}, "
                f"reconciled_mirrors={len(mirror_reconciliations)}, projected_pointers={len(prov_map)})."
            ),
        },
        spec,
        deduplicate=True,
    )

    atomic_write_json(result_path, sanitize_for_json(checkpoint_payload))
    save_answer_provenance(prov_map, spec["case_id"], work_dir, result_path)

    # Built-in finalization (automatically applies `/app/work/agent_patch.json` if present and computes true status!)
    auto_patch = work_dir / "agent_patch.json"
    fin_report = finalize_result(
        case_path=case_path,
        result_path=result_path,
        patch_path=auto_patch if auto_patch.is_file() else None,
        evidence_path=work_dir / "evidence_ledger.jsonl",
        work_dir=work_dir,
        output_root=output_dir,
        strict=False,
    )

    total_wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    full_results["stage_timings_ms"]["final_commit_ms"] = round((time.perf_counter() - t_end_pre_commit) * 1000.0, 2)
    full_results["total_elapsed_ms"] = total_wall_ms
    atomic_write_json(work_dir / "statistical_results.json", full_results)
    atomic_write_json(output_dir / "statistical_results.json", full_results)

    return {
        "status": "pipeline_complete" if task_complete else "pipeline_incomplete_or_failed",
        "pipeline_ok": task_complete,
        "task_complete": task_complete,
        "schema_valid": fin_report["schema_valid"],
        "strict_contract_passed": fin_report["strict_passed"],
        "final_result_status": fin_report["final_status_field"],
        "case_id": spec["case_id"],
        "in_process_checkpoint_ms": checkpoint_ms,
        "total_elapsed_ms": total_wall_ms,
        "stage_timings_ms": full_results["stage_timings_ms"],
        "resolved_bindings": {d["dataset_id"]: d.get("resolved_bindings") for d in dataset_analyses},
        "sqlite_db_count": len(sqlite_profiles),
        "datasets_analyzed": len(dataset_analyses),
        "reconciled_mirrors": sum(len(m.get("reconciled_mirrors", [])) for m in mirror_reconciliations),
        "discrepant_non_mirrors": sum(len(m.get("discrepant_non_mirrors", [])) for m in mirror_reconciliations),
        "ingestion_failures": len(fatal_failures),
        "plot_errors": len(plot_errors),
        "projected_contract_leaves": sorted(prov_map.keys()),
        "remaining_unprojected_leaves": fin_report["unresolved_required_fields"],
        "schema_validation_errors": fin_report["validation_errors"],
        "projection_warnings": proj_warnings,
        "evidence_count": len(evidence_ledger),
        "work_report": str(work_dir / "analysis_report.md"),
        "work_json": str(work_dir / "statistical_results.json"),
        "result_json": str(result_path),
    }


def _validate_explicit_columns(df: pd.DataFrame, requested: list[tuple[str, str]]) -> list[str]:
    errors: list[str] = []
    cols = set(df.columns)
    for flag_name, col_name in requested:
        if col_name not in cols:
            errors.append(f"Flag {flag_name} requested unknown column {col_name!r}; available columns: {list(df.columns)}")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description="Task-bound scientific statistics & SQLite toolkit v4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="1-command Harbor pipeline: checkpoint, reconcile, analyze, plot & finalize")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--plan", type=Path, default=None, help="Optional JSON task binding plan or executed_plan.json")
    p_run.add_argument("--data", type=str, default=None, help="Authoritative SQLite or tabular file path ('null' clears)")
    p_run.add_argument("--table", type=str, default=None, help="Authoritative table name ('null' clears)")
    p_run.add_argument("--sql", type=str, default=None, help="Read-only SQL query defining analysis grain ('null' clears)")
    p_run.add_argument("--obs-key", type=str, default=None, help="Observation primary-key column ('null' clears)")
    p_run.add_argument("--group-col", type=str, default=None, help="Explicit categorical group column ('null' clears)")
    p_run.add_argument("--target-col", type=str, default=None, help="Explicit continuous outcome/target column ('null' clears)")
    p_run.add_argument("--features", type=str, default=None, help="Comma-separated feature/predictor columns ('null' clears)")
    p_run.add_argument("--task-mode", choices=["auto", "grouped_features", "continuous_response", "exploratory"], default=None)
    p_run.add_argument("--estimand-policy", choices=["assumption_gated", "mean_primary", "rank_primary"], default=None)
    p_run.add_argument("--input-dir", type=Path, action="append", default=[])
    p_run.add_argument("--dedup-policy", choices=["auto", "full_row", "value_only", "id_only", "none"], default=None)
    p_run.add_argument("--analyze-all", action="store_true", help="Analyze all non-mirror tables instead of primary only")
    p_run.add_argument("--seed", type=int, default=42)

    p_pre = sub.add_parser("preflight", help="Fast <150ms schema & header preflight without bulk data loading")
    p_pre.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_pre.add_argument("--input-dir", type=Path, action="append", default=[])

    p_db = sub.add_parser("profile-db", help="Introspect a SQLite database schema and join grain (zero bulk load)")
    p_db.add_argument("--db", type=Path, required=True)

    p_sql = sub.add_parser("query-sql", help="Execute a read-only SQL query and optionally analyze output")
    p_sql.add_argument("--db", type=Path, required=True)
    p_sql.add_argument("--sql", type=str, required=True)
    p_sql.add_argument("--out", type=Path, default=None)
    p_sql.add_argument("--analyze", action="store_true")
    p_sql.add_argument("--group-col", type=str, default=None)
    p_sql.add_argument("--target-col", type=str, default=None)
    p_sql.add_argument("--features", type=str, default=None)
    p_sql.add_argument("--dedup-policy", choices=["auto", "full_row", "value_only", "id_only", "none"], default="auto")
    p_sql.add_argument("--seed", type=int, default=42)

    p_an = sub.add_parser("analyze", help="Run targeted hypothesis tests on a file or SQLite table")
    p_an.add_argument("--input", type=Path, required=True)
    p_an.add_argument("--table", type=str, default=None)
    p_an.add_argument("--out", type=Path, required=True)
    p_an.add_argument("--group-col", type=str, default=None)
    p_an.add_argument("--target-col", type=str, default=None)
    p_an.add_argument("--paired", type=str, default=None)
    p_an.add_argument("--regression-target", type=str, default=None)
    p_an.add_argument("--predictors", type=str, default=None)
    p_an.add_argument("--contingency", type=str, default=None)
    p_an.add_argument("--estimand-policy", choices=["assumption_gated", "mean_primary", "rank_primary"], default="assumption_gated")
    p_an.add_argument("--dedup-policy", choices=["auto", "full_row", "value_only", "id_only", "none"], default="auto")
    p_an.add_argument("--seed", type=int, default=42)

    sub.add_parser("self-check", help="Verify scientific Python environment and statistical primitives")

    args = ap.parse_args()

    if args.cmd == "run":
        feat_provided = args.features is not None
        if feat_provided and args.features.strip().lower() in {"", "null", "none"}:
            feat_val: list[str] | None = None
        elif feat_provided:
            feat_val = [x.strip() for x in args.features.split(",") if x.strip()]
        else:
            feat_val = None

        cli_ov: dict[str, tuple[bool, Any]] = {
            "data_path": _parse_cli_nullable_str(args.data),
            "table_name": _parse_cli_nullable_str(args.table),
            "sql_query": _parse_cli_nullable_str(args.sql),
            "obs_key": _parse_cli_nullable_str(args.obs_key),
            "group_col": _parse_cli_nullable_str(args.group_col),
            "target_col": _parse_cli_nullable_str(args.target_col),
            "feature_cols": (feat_provided, feat_val),
            "task_mode": (args.task_mode is not None, args.task_mode),
            "estimand_policy": (args.estimand_policy is not None, args.estimand_policy),
            "dedup_policy": (args.dedup_policy is not None, args.dedup_policy),
            "analyze_all_discovered": (bool(args.analyze_all), True),
        }
        summary = run_case_pipeline(
            case_path=args.case if args.case.exists() else None,
            work_dir=args.work,
            output_dir=args.output,
            extra_roots=args.input_dir,
            plan_path=args.plan,
            cli_overrides=cli_ov,
            seed=args.seed,
        )
        print(dumps_strict_json(summary).strip())
        return 0 if summary["pipeline_ok"] else 2

    if args.cmd == "preflight":
        info = run_preflight_inspection(args.case if args.case.exists() else None, extra_roots=args.input_dir)
        print(dumps_strict_json(info).strip())
        return 0

    if args.cmd == "profile-db":
        prof = introspect_sqlite_database(args.db, metadata_only=True)
        prof.pop("loaded_datasets", None)
        print(dumps_strict_json(prof).strip())
        return 0 if prof["status"] == "ok" else 1

    if args.cmd == "query-sql":
        try:
            sql_clean = ensure_readonly_sql(args.sql)
            conn = connect_sqlite_readonly(args.db)
            try:
                df = pd.read_sql_query(sql_clean, conn)
            finally:
                conn.close()
        except Exception as exc:
            print(dumps_strict_json({"status": "query_failed", "db": str(args.db), "error": f"{type(exc).__name__}: {exc}"}).strip())
            return 2

        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            df.to_csv(args.out / "query_result.csv", index=False, encoding="utf-8")

        if args.analyze:
            feats_q = [x.strip() for x in args.features.split(",") if x.strip()] if args.features else None
            out_dir = args.out or Path("./sql_analysis_out")
            out_dir.mkdir(parents=True, exist_ok=True)
            db_meta = introspect_sqlite_database(args.db, metadata_only=True)
            dict_map = db_meta.get("dictionary_map", {})
            rec = {
                "dataset_id": make_stable_dataset_id(args.db, "custom_sql"),
                "source_type": "sqlite_custom_query",
                "source_path": str(args.db),
                "source_stem": args.db.stem,
                "table_name": "custom_sql",
                "sql_query": sql_clean,
                "declared_pk_columns": [],
                "dataframe": df,
            }
            try:
                cprof = clean_and_profile_dataset(
                    rec,
                    dictionary_map=dict_map,
                    dedup_policy=args.dedup_policy,
                    role_overrides={"group_col": args.group_col, "target_col": args.target_col, "feature_cols": feats_q},
                )
                res = analyze_cleaned_dataset(
                    cprof,
                    figures_dir=out_dir / "figures",
                    seed=args.seed,
                    explicit_group_col=args.group_col,
                    explicit_target_col=args.target_col,
                    explicit_features=feats_q,
                )
            except PlanValidationError as p_exc:
                print(dumps_strict_json({"status": "invalid_request", "error": str(p_exc)}).strip())
                return 2
            res.pop("_full_outlier_ledger", None)
            res.pop("_inferential_numeric_inventory", None)
            res.pop("_unit_map", None)
            atomic_write_json(out_dir / "query_analysis.json", res)
            print(dumps_strict_json({"status": "ok", "rows": len(df), "analysis_json": str(out_dir / "query_analysis.json")}).strip())
        else:
            print(dumps_strict_json({"status": "ok", "rows": len(df), "columns": list(df.columns), "head": df.head(20).to_dict(orient="records")}).strip())
        return 0

    if args.cmd == "analyze":
        if not args.input.is_file():
            print(dumps_strict_json({"status": "dataset_not_found", "error": f"Input file not found: {args.input}"}).strip())
            return 2

        paired_t: tuple[str, str] | None = None
        if args.paired is not None:
            parts = [x.strip() for x in args.paired.split(",") if x.strip()]
            if len(parts) != 2:
                print(dumps_strict_json({"status": "invalid_request", "error": f"--paired requires 'colA,colB', got {args.paired!r}"}).strip())
                return 2
            paired_t = (parts[0], parts[1])

        cont_t: tuple[str, str] | None = None
        if args.contingency is not None:
            parts = [x.strip() for x in args.contingency.split(",") if x.strip()]
            if len(parts) != 2:
                print(dumps_strict_json({"status": "invalid_request", "error": f"--contingency requires 'rowCol,colCol', got {args.contingency!r}"}).strip())
                return 2
            cont_t = (parts[0], parts[1])

        preds_l = [x.strip() for x in args.predictors.split(",") if x.strip()] if args.predictors else None
        if args.predictors is not None and not preds_l:
            print(dumps_strict_json({"status": "invalid_request", "error": "--predictors cannot be empty"}).strip())
            return 2

        dict_map = {}
        if is_sqlite_file(args.input):
            dbp = introspect_sqlite_database(args.input)
            if dbp["status"] != "ok":
                print(dumps_strict_json({"status": dbp["status"], "error": dbp["error"]}).strip())
                return 2
            dict_map = dbp.get("dictionary_map", {})
            ds_list = dbp.get("loaded_datasets", [])
            if args.table:
                exact_matches = [
                    d
                    for d in ds_list
                    if d["table_name"] == args.table
                    or (args.table.endswith("_joined") and d["source_type"] == "sqlite_fk_join" and f"{d['table_name']}_joined" == args.table)
                ]
                if not exact_matches:
                    avail = [d["table_name"] for d in ds_list]
                    print(dumps_strict_json({"status": "dataset_not_found", "error": f"Table {args.table!r} not found; available: {avail}"}).strip())
                    return 2
                ds_list = exact_matches
        else:
            ds_list = load_tabular_file(args.input)

        if not ds_list:
            print(dumps_strict_json({"status": "dataset_not_found", "error": f"No analytical tables loaded from {args.input}"}).strip())
            return 2

        args.out.mkdir(parents=True, exist_ok=True)
        outputs = []
        for rec in ds_list:
            cprof = clean_and_profile_dataset(
                rec,
                dictionary_map=dict_map,
                dedup_policy=args.dedup_policy,
                role_overrides={
                    "group_col": args.group_col,
                    "target_col": args.regression_target or args.target_col,
                    "feature_cols": preds_l,
                },
            )
            df_c = cprof["clean_dataframe"]
            df_c.to_csv(args.out / f"cleaned_{cprof['dataset_id']}.csv", index=False, encoding="utf-8")
            try:
                ans = analyze_cleaned_dataset(
                    cprof,
                    figures_dir=args.out / "figures",
                    seed=args.seed,
                    explicit_group_col=args.group_col,
                    explicit_target_col=args.target_col,
                    explicit_paired=paired_t,
                    explicit_reg_target=args.regression_target,
                    explicit_predictors=preds_l,
                    explicit_contingency=cont_t,
                    estimand_policy=args.estimand_policy,
                )
            except PlanValidationError as p_exc:
                print(dumps_strict_json({"status": "invalid_request", "dataset_id": cprof["dataset_id"], "error": str(p_exc)}).strip())
                return 2
            ans.pop("_full_outlier_ledger", None)
            ans.pop("_inferential_numeric_inventory", None)
            ans.pop("_unit_map", None)
            ans["exported_tables"] = export_tabular_contrast_and_diagnostic_tables(ans, [args.out])
            outputs.append(ans)

        atomic_write_json(args.out / "analysis_output.json", {"datasets": outputs})
        md = render_markdown_report("standalone-analyze", collect_environment_manifest(args.seed), [], outputs)
        (args.out / "analysis_report.md").write_text(md, encoding="utf-8", newline="\n")
        print(dumps_strict_json({"status": "ok", "datasets": len(outputs), "output_json": str(args.out / "analysis_output.json")}).strip())
        return 0

    if args.cmd == "self-check":
        env = collect_environment_manifest()
        rng = np.random.default_rng(42)
        df_demo = pd.DataFrame(
            {
                "group": ["A"] * 25 + ["B"] * 25,
                "metric_mg": np.concatenate([rng.normal(10.0, 1.5, 25), rng.normal(12.2, 3.8, 25)]),
            }
        )
        gt = compare_independent_groups(df_demo, "group", "metric_mg", unit="mg")
        print(
            dumps_strict_json(
                {
                    "status": "ok",
                    "environment": env,
                    "smoke_test_selected": gt["test_name"],
                    "smoke_test_p": gt["p_value"],
                    "smoke_effect_size": {gt["effect_size_name"]: gt["effect_size_value"], "ci_95": gt["ci_95"]},
                }
            ).strip()
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
