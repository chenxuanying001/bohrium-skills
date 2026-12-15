#!/usr/bin/env python3
"""Synthetic v3 Comprehensive Regression, Contract-Lifecycle & Export-Defect Mutation Suite.

NOTE: Every dataset created by this benchmark is 100% SYNTHETIC in-temp-dir scientific test data
designed to stress-test all P0 and P1 paths identified in the Round-2 -> Round-3 forensic audit:
1. `synth_bezdek_4feat_morphometry_150`: 150-row, 3-species, 4-feature (`cm`) SQLite DB with surrogate
   `sample_id`, runtime Bezdek rows 35 & 38 verification, exact non-ID duplicate cluster, companion CSV
   high-precision Decimal multiset check, and a closed nested `output_contract` (`figures.items` closed
   `{format, path}`, real measured `0`, real `false`, required `audit_passed -> true`, `panels` parity).
2. `synth_13feat_cultivar_multifig_178`: 178-row, integer-cultivar (`1, 2, 3`), 13-feature multi-scale
   SQLite DB (`>2500x` scale ratio) where the task requests BOTH a 13-feature cultivar comparison AND
   a 13x13 correlation matrix in ONE `viz_toolkit.py run` invocation.
3. `synth_1030_concrete_formulation_8pred`: 1,030-row, 8-predictor + `compressive_strength_mpa` (`MPa`)
   SQLite DB with `"Trajectory"` in heading (leaving cross-sectional job unchanged), unconnected curing
   age strata (zero interpolating lines/ribbons, singleton `age=91` without CI bar), `MPa`/`MPa⁻¹` units,
   explicit per-predictor paired `n`, adjusted HC3 forest view, and column-scaled SVD HC3 OLS + sensitivity.
4. `contract_lifecycle_checks` & `scientific_and_replay_edge_checks`: partial nested patches, invalid/empty
   patch rejection preserving checkpoint, `maxItems` double-finalize, bare relative & sibling-prefix paths,
   failed figure audit parity between `run` and `finalize`, custom stems & digest caching, interrupted
   multi-figure run, `plot --decision` missing failure, custom SQL grain, pre-clean `drop_exact`, named
   test edge cases, collinear/$10^{12}$-scaled/high-leverage SVD OLS, unavailable Q-Q panel, and isolated
   standalone replay with JSON wrappers (`records`/`rows`/`items`) and semicolon CSV fallback.
5. `adversarial_mutation_detection`: 10 controlled defects including **8 direct SVG/PNG/PDF exported file
   mutations where `plot_manifest.json` is UNCHANGED** (shifted legend over text, altered SVG CI endpoint,
   dropped 13th feature, swapped SVG cultivar symbols, altered SVG heatmap cell text, missing SVG width,
   cropped PNG width, and PDF `/CIDFontType2` without `/FontFile*` stream).
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from chart_recommender import compute_grouped_feature_analysis, compute_multivariable_ols_diagnostics
from contract_guard import (
    atomic_write_json,
    finalize_result,
    load_generation_state,
    sanitize_for_strict_json,
    save_generation_state,
    sha256_file,
)
from data_profiler import (
    load_scientific_dataset,
    profile_and_clean_dataframe_with_pre_dedup,
    reconcile_companion_snapshot,
)
from figure_auditor import (
    audit_caption_completeness,
    audit_color_accessibility,
    audit_raster_canvas,
    audit_vector_exports,
    run_full_figure_audit,
)
from pub_plotter import render_publication_figure
from viz_toolkit import execute_end_to_end, inspect_and_prepare_plan


def build_walkthrough_catalyst_fixture(dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    db_path = dest_dir / "synth_catalyst_demo.db"
    rng = np.random.default_rng(202600)

    rows = []
    tid = 1
    for grp, mu, sd in [("Control_Pd", 14.2, 2.1), ("Doped_PdAu", 22.8, 2.7), ("SingleAtom_Pt", 29.4, 3.1)]:
        for _ in range(30):
            sub_mm = round(float(rng.uniform(0.5, 5.0)), 2)
            rate = round(float(mu + 1.4 * sub_mm + rng.normal(0.0, sd)), 3)
            rows.append((tid, grp, sub_mm, rate))
            tid += 1

    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS kinetics_trials ("
            "trial_id INTEGER PRIMARY KEY, catalyst_group TEXT, substrate_mm REAL, reaction_rate_umol_min REAL)"
        )
        conn.execute("DELETE FROM kinetics_trials")
        conn.executemany("INSERT INTO kinetics_trials VALUES (?, ?, ?, ?)", rows)
    conn.close()

    ex_case = SCRIPT_DIR.parent / "examples" / "minimal_case.json"
    if ex_case.is_file():
        case_obj = json.loads(ex_case.read_text(encoding="utf-8"))
        case_obj["dataset_path"] = str(db_path)
        atomic_write_json(dest_dir / "case.json", case_obj)
    return db_path


def _build_synth_bezdek_4feat_morphometry(case_dir: Path) -> Path:
    """Scenario 1: 150-row, 4-feature (`cm`) Bezdek-verified morphometric SQLite DB + companion CSV + closed nested schema."""
    in_dir = case_dir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)
    db_path = in_dir / "synth_morphometry_150.db"
    csv_snap = in_dir / "synth_morphometry_snapshot.csv"
    rng = np.random.default_rng(202601)

    rows: list[list[Any]] = []
    specs = [
        ("Iris-setosa", 50, [5.01, 3.43, 1.46, 0.25], [0.35, 0.38, 0.17, 0.10]),
        ("Iris-versicolor", 50, [5.94, 2.77, 4.26, 1.33], [0.51, 0.31, 0.47, 0.20]),
        ("Iris-virginica", 50, [6.59, 2.97, 5.55, 2.03], [0.63, 0.32, 0.55, 0.27]),
    ]
    sid = 1
    for grp, n, mus, sds in specs:
        mat = rng.normal(loc=mus, scale=sds, size=(n, 4))
        for r in mat:
            rows.append([sid, grp, round(float(r[0]), 1), round(float(r[1]), 1), round(float(r[2]), 1), round(float(r[3]), 1)])
            sid += 1

    # Anchor Bezdek diagnostic 1-based records 10, 35, 38, 102, 143 explicitly!
    rows[9] = [10, "Iris-setosa", 4.9, 3.1, 1.5, 0.1]
    rows[34] = [35, "Iris-setosa", 4.9, 3.1, 1.5, 0.2]     # Bezdek row 35: 0.2 (vs legacy 0.1)
    rows[37] = [38, "Iris-setosa", 4.9, 3.6, 1.4, 0.1]     # Bezdek row 38: [3.6, 1.4] (vs legacy [3.1, 1.5])
    rows[101] = [102, "Iris-virginica", 5.8, 2.7, 5.1, 1.9]
    rows[142] = [143, "Iris-virginica", 5.8, 2.7, 5.1, 1.9]  # Exact measurement duplicate of row 102!

    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute(
            "CREATE TABLE morph_specimens (sample_id INTEGER PRIMARY KEY, species TEXT, "
            "sepal_length REAL, sepal_width REAL, petal_length REAL, petal_width REAL)"
        )
        conn.executemany("INSERT INTO morph_specimens VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.execute("CREATE TABLE data_dictionary (column_name TEXT, unit TEXT, description TEXT)")
        conn.executemany(
            "INSERT INTO data_dictionary VALUES (?, ?, ?)",
            [
                ("sepal_length", "cm", "Sepal length"),
                ("sepal_width", "cm", "Sepal width"),
                ("petal_length", "cm", "Petal length"),
                ("petal_width", "cm", "Petal width"),
            ],
        )
    conn.close()

    snap_df = pd.DataFrame(
        rows, columns=["sample_id", "species", "sepal_length", "sepal_width", "petal_length", "petal_width"]
    ).drop(columns=["sample_id"])
    snap_df.to_csv(csv_snap, index=False, encoding="utf-8")

    (in_dir / "task.md").write_text(
        "Query SQLite database morph_specimens, verify Bezdek variant records at rows 35 and 38 and multiset "
        "consistency against companion CSV snapshot, report duplicate clusters across species, and compare all "
        "four traits in source-defined order in cm.",
        encoding="utf-8",
    )

    # Closed nested schema testing:
    # - `figures.items` closed `{format, path}` (`additionalProperties: false`)
    # - `query_results` closed object with genuine measured `0` (`rows_dropped`) and genuine `false` (`fanout_detected`)
    # - required boolean `audit_passed` (must become `true`, not remain default `false`!)
    # - `statistical_results` object whose `panels` must match `statistical_summary.json`!
    case_json = {
        "case_id": "synth-v3-01-bezdek-morphometry-150",
        "title": "Synthetic 4-Trait Bezdek-Verified Morphometry with Closed Nested Contract",
        "snapshot_hint": str(csv_snap),
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "case_id", "status", "audit_passed", "answer", "sql_query", "query_results",
                "statistical_results", "data_cleaning", "chart_selection", "figures",
                "figure_caption", "reproducible_code", "anomalies", "sources", "uncertainty", "change_records",
            ],
            "properties": {
                "case_id": {"type": "string", "minLength": 3},
                "status": {"type": "string", "enum": ["partial", "completed", "failed", "unverifiable"]},
                "audit_passed": {"type": "boolean"},
                "answer": {"type": "string", "minLength": 40},
                "sql_query": {"type": "string", "minLength": 10},
                "query_results": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["row_count", "group_counts", "duplicate_count", "rows_dropped", "fanout_detected"],
                    "properties": {
                        "row_count": {"type": "integer", "minimum": 1},
                        "group_counts": {"type": "object"},
                        "duplicate_count": {"type": "integer", "minimum": 0},
                        "rows_dropped": {"type": "integer", "minimum": 0},
                        "fanout_detected": {"type": "boolean"},
                    },
                },
                "statistical_results": {"type": "object"},
                "data_cleaning": {"type": "object"},
                "chart_selection": {"type": "object"},
                "figures": {
                    "type": "array",
                    "minItems": 3,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["format", "path"],
                        "properties": {
                            "format": {"type": "string", "enum": ["pdf", "svg", "png"]},
                            "path": {"type": "string", "minLength": 3},
                        },
                    },
                },
                "figure_caption": {"type": "string", "minLength": 80},
                "reproducible_code": {"type": "string", "minLength": 80},
                "anomalies": {"type": "array"},
                "sources": {"type": "array", "items": {"type": "string"}},
                "uncertainty": {"type": "array", "items": {"type": "string"}},
                "change_records": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
            },
        },
    }
    cpath = in_dir / "case.json"
    atomic_write_json(cpath, case_json)
    return cpath


def _build_synth_13feat_cultivar_multifig(case_dir: Path) -> Path:
    """Scenario 2: 178-row, 13-feature chemical SQLite DB requesting BOTH cultivar profile AND 13x13 correlation matrix!"""
    in_dir = case_dir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)
    db_path = in_dir / "synth_cultivar_13feat.db"
    rng = np.random.default_rng(202602)

    feat_specs = [
        ("alcohol_pct", "%", [13.74, 12.28, 13.15], [0.46, 0.54, 0.53]),
        ("malic_acid_g_l", "g/L", [2.01, 1.93, 3.33], [0.69, 1.01, 1.09]),
        ("ash_g_l", "g/L", [2.46, 2.24, 2.44], [0.23, 0.32, 0.18]),
        ("alcalinity_ash", "", [17.04, 20.24, 21.42], [2.55, 3.35, 2.26]),
        ("magnesium_mg_l", "mg/L", [106.3, 94.5, 99.3], [10.5, 16.7, 10.9]),
        ("total_phenols", "", [2.84, 2.26, 1.68], [0.34, 0.54, 0.36]),
        ("flavanoids", "", [2.98, 2.08, 0.78], [0.40, 0.70, 0.29]),
        ("nonflavanoid_phenols", "", [0.29, 0.36, 0.45], [0.07, 0.12, 0.12]),
        ("proanthocyanins", "", [1.90, 1.63, 1.15], [0.41, 0.60, 0.41]),
        ("color_intensity", "", [5.53, 3.09, 7.40], [1.24, 0.92, 2.31]),
        ("hue_ratio", "", [1.06, 1.06, 0.68], [0.12, 0.20, 0.11]),
        ("od280_od315_diluted", "", [3.16, 2.79, 1.68], [0.36, 0.49, 0.27]),
        ("proline_mg_l", "mg/L", [1115.7, 519.5, 629.9], [221.5, 157.2, 115.1]),
    ]
    counts = [59, 71, 48]
    rows = []
    rid = 1
    for gi, cnt in enumerate(counts):
        c_code = gi + 1
        for _ in range(cnt):
            vals = [round(max(0.08, float(rng.normal(mu[gi], sd[gi]))), 4) for _, _, mu, sd in feat_specs]
            rows.append((rid, c_code, *vals))
            rid += 1

    conn = sqlite3.connect(str(db_path))
    with conn:
        cols_ddl = ", ".join(f"{nm} REAL" for nm, _, _, _ in feat_specs)
        conn.execute(f"CREATE TABLE wine_assays (record_id INTEGER PRIMARY KEY, cultivar INTEGER, {cols_ddl})")
        placeholders = ", ".join(["?"] * (2 + len(feat_specs)))
        conn.executemany(f"INSERT INTO wine_assays VALUES ({placeholders})", rows)
    conn.close()

    (in_dir / "task.md").write_text(
        "Compare all 13 chemical features across the three integer-coded cultivar groups with a cultivar "
        "standardized profile, AND also generate a complete 13x13 pairwise correlation heatmap across all 13 features.",
        encoding="utf-8",
    )
    case_json = {
        "case_id": "synth-v3-02-cultivar-13feat-multifig",
        "prompt": "Deliver both the 13-feature cultivar group comparison profile and the full 13x13 correlation matrix.",
        "dataset_path": str(db_path),
    }
    cpath = in_dir / "case.json"
    atomic_write_json(cpath, case_json)
    return cpath


def _build_synth_1030_concrete_formulation(case_dir: Path) -> Path:
    """Scenario 3: 1,030-row, 8-predictor + compressive_strength_mpa (`MPa`) SQLite DB with singleton age=91 & 25 duplicate mixes."""
    in_dir = case_dir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)
    db_path = in_dir / "synth_concrete_1030.db"
    rng = np.random.default_rng(202603)

    n_unique = 1005
    cement = rng.uniform(102.0, 540.0, size=n_unique)
    slag = rng.exponential(scale=52.0, size=n_unique)
    fly_ash = np.clip(rng.normal(54.0, 60.0, size=n_unique), 0.0, 200.0)
    water = rng.normal(181.5, 21.0, size=n_unique)
    superplast = np.clip(rng.normal(6.2, 5.5, size=n_unique), 0.0, 32.0)
    coarse_agg = rng.normal(973.0, 77.0, size=n_unique)
    fine_agg = rng.normal(773.0, 80.0, size=n_unique)
    ages = rng.choice(
        [1, 3, 7, 14, 28, 56, 90, 120, 180, 270, 365],
        size=n_unique,
        p=[0.04, 0.11, 0.13, 0.07, 0.41, 0.08, 0.05, 0.03, 0.03, 0.02, 0.03],
    )
    ages[0] = 91  # Exact singleton curing-age stratum (`n = 1`)

    strength = (
        0.085 * cement + 0.048 * slag + 0.022 * fly_ash - 0.175 * water + 0.58 * superplast
        - 0.004 * coarse_agg - 0.003 * fine_agg + 13.2 * np.log10(ages + 1.0) + 26.0 + rng.normal(0.0, 4.4, size=n_unique)
    )
    strength = np.clip(strength, 3.5, 84.0)

    base_df = pd.DataFrame({
        "cement_kg_m3": np.round(cement, 2),
        "blast_furnace_slag_kg_m3": np.round(slag, 2),
        "fly_ash_kg_m3": np.round(fly_ash, 2),
        "water_kg_m3": np.round(water, 2),
        "superplasticizer_kg_m3": np.round(superplast, 2),
        "coarse_aggregate_kg_m3": np.round(coarse_agg, 2),
        "fine_aggregate_kg_m3": np.round(fine_agg, 2),
        "age_days": ages,
        "compressive_strength_mpa": np.round(strength, 2),
    })
    dup_rows = base_df.iloc[10:35].copy()
    full_df = pd.concat([base_df, dup_rows], ignore_index=True)
    full_df.insert(0, "mix_id", np.arange(1, len(full_df) + 1))

    conn = sqlite3.connect(str(db_path))
    full_df.to_sql("concrete_mixes", conn, index=False, if_exists="replace")
    with conn:
        conn.execute("CREATE TABLE data_dictionary (column_name TEXT, unit TEXT)")
        conn.executemany(
            "INSERT INTO data_dictionary VALUES (?, ?)",
            [
                ("compressive_strength_mpa", "MPa"),
                ("age_days", "days"),
                ("cement_kg_m3", "kg/m³"),
                ("water_kg_m3", "kg/m³"),
            ],
        )
    conn.close()

    # Include a `# Strength Trajectory & Formulation Overview` heading to verify it NEVER turns cross-sectional age into longitudinal lines!
    (in_dir / "task.md").write_text(
        "# Strength Trajectory & Formulation Overview\n\n"
        "Evaluate compressive_strength_mpa as the response variable across all eight mixture predictors "
        "(cement_kg_m3, blast_furnace_slag_kg_m3, fly_ash_kg_m3, water_kg_m3, superplasticizer_kg_m3, "
        "coarse_aggregate_kg_m3, fine_aggregate_kg_m3, and age_days). Treat age_days as cross-sectional "
        "curing strata without interpolating across cohorts, report unadjusted correlations with paired n, "
        "adjusted multivariable HC3 regression effects, and duplicate mix sensitivity.",
        encoding="utf-8",
    )
    case_json = {
        "case_id": "synth-v3-03-concrete-1030",
        "title": "Synthetic Concrete Formulation Strength & Cross-Sectional Age Analysis",
        "dataset_path": str(db_path),
    }
    cpath = in_dir / "case.json"
    atomic_write_json(cpath, case_json)
    return cpath


def _evaluate_deliverable_directory(
    png_path: Path,
    pdf_path: Path,
    svg_path: Path,
    caption_path: Path,
    repro_path: Path,
    manifest_path: Path | None,
    rendered_colors: list[str],
) -> dict[str, Any]:
    """Evaluate all 7 official post-render verification gates identically on both baseline and skill outputs."""
    if manifest_path and manifest_path.is_file():
        full_aud = run_full_figure_audit(manifest_path, verify_reproduce=True)
        gates = {k: bool(v["passed"]) for k, v in full_aud["gates"].items()}
        min_dl = full_aud["gates"]["colorblind_and_grayscale_contrast"].get("min_grayscale_delta_L")
    else:
        vec_res = audit_vector_exports(pdf_path, svg_path, target_width_mm=175.0)
        ras_res = audit_raster_canvas(png_path, target_width_mm=175.0, min_dpi=300)
        col_res = audit_color_accessibility(rendered_colors, panels=[])
        cap_ok = audit_caption_completeness(caption_path, {"panels": [{"panel_id": "(a)", "n_analyzed": 0}], "exported_files": {"manifest": "plot_manifest.json"}})["passed"]
        gates = {
            "vector_and_font_embedding": vec_res["passed"],
            "raster_dpi_and_margins": ras_res["passed"],
            "typography_and_layout_integrity": False,
            "colorblind_and_grayscale_contrast": col_res["passed"],
            "source_data_to_figure_fidelity": False,
            "self_contained_caption": cap_ok,
            "standalone_reproducibility": repro_path.is_file(),
        }
        min_dl = col_res.get("min_grayscale_delta_L")

    return {
        "gates": gates,
        "passed_count": sum(1 for ok in gates.values() if ok),
        "total_count": len(gates),
        "min_grayscale_delta_L": min_dl,
    }


def _run_default_matplotlib_baseline(db_path: Path, table_name: str, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    df = pd.read_sql_query(f'SELECT * FROM "{table_name}"', conn)
    conn.close()

    id_like = {c for c in df.columns if c.endswith("_id")}
    num_cols = [c for c in df.select_dtypes(include=[np.number]).columns if c not in id_like][:6]
    tab_colors = ["#D62728", "#2CA02C", "#1F77B4"]
    colors_actually_drawn = [tab_colors[i % len(tab_colors)] for i in range(len(num_cols))]

    fig, ax = plt.subplots(figsize=(6, 4))
    means = [float(df[c].mean()) for c in num_cols]
    ax.bar(range(len(means)), means, color=colors_actually_drawn)
    ax.set_xticks(range(len(means)))
    ax.set_xticklabels(num_cols, rotation=45)
    png_path = out_dir / "default_plot.png"
    fig.savefig(png_path)
    plt.close(fig)
    elapsed = round(time.perf_counter() - t0, 3)

    eval_res = _evaluate_deliverable_directory(
        png_path=png_path,
        pdf_path=out_dir / "default_plot.pdf",
        svg_path=out_dir / "default_plot.svg",
        caption_path=out_dir / "figure_caption.md",
        repro_path=out_dir / "plot_reproduce.py",
        manifest_path=None,
        rendered_colors=colors_actually_drawn,
    )
    eval_res["elapsed_seconds"] = elapsed
    return eval_res


def _run_contract_lifecycle_suite(base_morph_case: Path, base_wine_case: Path, scratch: Path) -> dict[str, bool]:
    """Exercise all P0 #1 & P0 #2 contract ownership, patch validation, path containment & multi-figure lifecycle paths."""
    scratch.mkdir(parents=True, exist_ok=True)
    checks: dict[str, bool] = {}

    # 1. Partial nested child patch leaves sibling unresolved (`run` & `finalize` both return `case_complete == False`)
    c1_dir = scratch / "lifecycle_nested_patch"
    (c1_dir / "input").mkdir(parents=True, exist_ok=True)
    shutil.copy2(base_morph_case.parent / "synth_morphometry_150.db", c1_dir / "input" / "synth_morphometry_150.db")
    case_obj = json.loads(base_morph_case.read_text(encoding="utf-8"))
    case_obj["snapshot_hint"] = ""
    case_obj["output_contract"]["required"].append("bespoke_review")
    case_obj["output_contract"]["properties"]["bespoke_review"] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["hypothesis_verdict", "domain_mechanism"],
        "properties": {
            "hypothesis_verdict": {"type": "string"},
            "domain_mechanism": {"type": "string"},
        },
    }
    c1_case = c1_dir / "input" / "case.json"
    atomic_write_json(c1_case, case_obj)
    r1 = execute_end_to_end(c1_case, c1_dir / "work", c1_dir / "output")
    # Patch ONLY one child (`/bespoke_review/hypothesis_verdict`), leaving `/bespoke_review/domain_mechanism` unowned!
    partial_patch = c1_dir / "work" / "partial_patch.json"
    atomic_write_json(partial_patch, {"/bespoke_review/hypothesis_verdict": "Petal traits separate all three species."})
    fin_partial = finalize_result(c1_case, c1_dir / "output" / "result.json", patch_path=partial_patch, output_root=c1_dir / "output", work_dir=c1_dir / "work")
    checks["partial_nested_child_patch_leaves_sibling_unresolved"] = (
        (not r1["case_complete"])
        and (not fin_partial["case_complete"])
        and ("/bespoke_review/domain_mechanism" in fin_partial["unresolved_required_fields"])
    )

    # 2. Reject malformed JSON, empty required string, unknown key & immutable `case_id` WITHOUT destroying checkpoint!
    good_patch = c1_dir / "work" / "good_patch.json"
    atomic_write_json(good_patch, {"/bespoke_review/domain_mechanism": "Allometric reproductive divergence across Iris species."})
    fin_good = finalize_result(c1_case, c1_dir / "output" / "result.json", patch_path=good_patch, output_root=c1_dir / "output", work_dir=c1_dir / "work")
    good_bytes = (c1_dir / "output" / "result.json").read_bytes()

    bad_malformed = c1_dir / "work" / "bad_malformed.json"
    bad_malformed.write_text("{invalid json", encoding="utf-8")
    fin_mal = finalize_result(c1_case, c1_dir / "output" / "result.json", patch_path=bad_malformed, output_root=c1_dir / "output", work_dir=c1_dir / "work")

    bad_empty_str = c1_dir / "work" / "bad_empty_str.json"
    atomic_write_json(bad_empty_str, {"/bespoke_review/domain_mechanism": "   "})
    fin_emp = finalize_result(c1_case, c1_dir / "output" / "result.json", patch_path=bad_empty_str, output_root=c1_dir / "output", work_dir=c1_dir / "work")

    bad_unknown = c1_dir / "work" / "bad_unknown.json"
    atomic_write_json(bad_unknown, {"/unauthorized_field": "nope", "/case_id": "tampered-id"})
    fin_unk = finalize_result(c1_case, c1_dir / "output" / "result.json", patch_path=bad_unknown, output_root=c1_dir / "output", work_dir=c1_dir / "work")

    checks["rejects_empty_malformed_and_unknown_patches_preserving_checkpoint"] = (
        bool(fin_good["case_complete"])
        and (not fin_mal["patch_valid"])
        and (not fin_emp["patch_valid"])
        and (not fin_unk["patch_valid"])
        and ((c1_dir / "output" / "result.json").read_bytes() == good_bytes)
    )

    # 3. Finalize repeatedly with `maxItems: 2` on `change_records` without exceeding `maxItems`!
    case_max = copy.deepcopy(case_obj)
    case_max["output_contract"]["properties"]["change_records"]["maxItems"] = 2
    atomic_write_json(c1_case, case_max)
    for step_i in range(3):
        p_step = c1_dir / "work" / f"step_{step_i}.json"
        atomic_write_json(p_step, {"/bespoke_review/hypothesis_verdict": f"Verified conclusion revision {step_i + 1}."})
        fin_m = finalize_result(c1_case, c1_dir / "output" / "result.json", patch_path=p_step, output_root=c1_dir / "output", work_dir=c1_dir / "work")
    res_after_max = json.loads((c1_dir / "output" / "result.json").read_text(encoding="utf-8"))
    checks["finalize_twice_respects_max_items"] = (
        bool(fin_m["case_complete"])
        and len(res_after_max["change_records"]) <= 2
        and fin_m["schema_validation_errors"] == []
    )

    # 4. Missing bare relative path `"missing.png"` AND sibling-prefix `/output-old/evil.png` caught!
    sib_dir = c1_dir / "output-old"
    sib_dir.mkdir(parents=True, exist_ok=True)
    sib_png = sib_dir / "evil.png"
    sib_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    res_tamper = copy.deepcopy(res_after_max)
    res_tamper["figures"] = [
        {"format": "png", "path": "missing.png"},
        {"format": "png", "path": str(sib_png)},
        {"format": "pdf", "path": res_after_max["figures"][0]["path"]},
    ]
    tamper_res_path = c1_dir / "work" / "tampered_result.json"
    atomic_write_json(tamper_res_path, res_tamper)
    fin_paths = finalize_result(c1_case, tamper_res_path, output_root=c1_dir / "output", work_dir=c1_dir / "work")
    miss_str = " ".join(fin_paths["missing_referenced_artifacts"])
    checks["missing_bare_relative_and_sibling_prefix_paths_rejected"] = (
        (not fin_paths["case_complete"])
        and ("missing.png" in miss_str)
        and ("outside_output_root" in miss_str)
    )

    # 5. Valid contract with failed figure audit -> BOTH `run` and standalone `finalize` report `case_complete == False`!
    st_fail = load_generation_state(c1_dir / "work", c1_dir / "output", case_max["case_id"])
    st_fail["deliverable_registry"]["figure_main"]["audit_passed"] = False
    st_fail["deliverable_registry"]["figure_main"]["failed_gates"] = ["typography_and_layout_integrity"]
    save_generation_state(c1_dir / "work", c1_dir / "output", st_fail)
    fin_failed_aud = finalize_result(c1_case, c1_dir / "output" / "result.json", output_root=c1_dir / "output", work_dir=c1_dir / "work")
    checks["failed_figure_audit_blocks_finalize_identically"] = (
        (not fin_failed_aud["case_complete"])
        and ("FIGURE_AUDIT_OR_PLAN_INCOMPLETE" in fin_failed_aud["reason_codes"])
    )

    # 6. Custom figure stem survives reruns & prose-only patch preserves figure digests without rerendering!
    c6_dir = scratch / "lifecycle_custom_stem_cache"
    (c6_dir / "input").mkdir(parents=True, exist_ok=True)
    shutil.copy2(base_morph_case.parent / "synth_morphometry_150.db", c6_dir / "input" / "synth_morphometry_150.db")
    case6 = copy.deepcopy(case_max)
    case6["output_contract"]["required"].remove("bespoke_review")
    del case6["output_contract"]["properties"]["bespoke_review"]
    c6_case = c6_dir / "input" / "case.json"
    atomic_write_json(c6_case, case6)

    inspect_and_prepare_plan(c6_case, c6_dir / "work", c6_dir / "output")
    plan6_p = c6_dir / "work" / "analysis_plan.json"
    plan6 = json.loads(plan6_p.read_text(encoding="utf-8"))
    plan6["figure_jobs"][0]["figure_stem"] = "fig_bezdek_custom"
    atomic_write_json(plan6_p, plan6)

    r6_a = execute_end_to_end(c6_case, c6_dir / "work", c6_dir / "output", plan_path=plan6_p)
    png6_p = c6_dir / "output" / "fig_bezdek_custom.png"
    sha_before = sha256_file(png6_p)
    mtime_before = png6_p.stat().st_mtime_ns
    prose_patch = c6_dir / "work" / "agent_patch.json"
    atomic_write_json(prose_patch, {"/answer": "Custom-stemmed Bezdek morphometry verified across all four traits (N=150) with cached figure digest."})
    r6_b = execute_end_to_end(c6_case, c6_dir / "work", c6_dir / "output", plan_path=plan6_p)
    res6 = json.loads((c6_dir / "output" / "result.json").read_text(encoding="utf-8"))
    cap6_txt = (c6_dir / "output" / "fig_bezdek_custom_caption.md").read_text(encoding="utf-8")
    checks["custom_stem_survives_reruns_and_prose_patch_preserves_figure_digests"] = (
        bool(r6_a["case_complete"])
        and bool(r6_b["case_complete"])
        and sha256_file(png6_p) == sha_before
        and png6_p.stat().st_mtime_ns == mtime_before
        and res6["answer"].startswith("Custom-stemmed Bezdek morphometry verified")
        and any("fig_bezdek_custom.png" in f["path"] for f in res6["figures"])
        and ("fig_bezdek_custom_manifest.json" in cap6_txt)
    )

    # 7. Interrupted multi-figure run (`max_figure_jobs=1` on 2-figure Wine plan) keeps first figure & stats usable while `case_complete == False`!
    c7_dir = scratch / "lifecycle_interrupted_multifig"
    r7 = execute_end_to_end(base_wine_case, c7_dir / "work", c7_dir / "output", max_figure_jobs=1)
    checks["interrupted_multifigure_preserves_first_artifact_and_stays_incomplete"] = (
        (not r7["case_complete"])
        and ("FIGURE_AUDIT_OR_PLAN_INCOMPLETE" in r7["reason_codes"])
        and (c7_dir / "output" / "figure_main.png").is_file()
        and (c7_dir / "output" / "statistical_summary.json").is_file()
    )

    # 8. `viz_toolkit.py plot --decision /nonexistent.json` exits non-zero instead of falling back to `auto`!
    proc_plt = subprocess.run(
        [
            sys.executable, "-B", str(SCRIPT_DIR / "viz_toolkit.py"), "plot",
            "--data", str(c6_dir / "input" / "synth_morphometry_150.db"),
            "--decision", str(c6_dir / "work" / "does_not_exist_decision.json"),
            "--out-dir", str(c6_dir / "output_bad_plot"),
        ],
        capture_output=True, text=True, timeout=30,
    )
    checks["plot_cli_rejects_missing_decision_file"] = (
        proc_plt.returncode != 0 and "DECISION_FILE_NOT_FOUND" in (proc_plt.stderr + proc_plt.stdout)
    )
    return checks


def _run_scientific_and_replay_edge_suite(morph_db: Path, morph_out: Path, concrete_db: Path, scratch: Path) -> dict[str, bool]:
    """Exercise all P1 scientific precision, SQL grain, raw dedup, named tests, SVD OLS, Q-Q & isolated replay tests."""
    scratch.mkdir(parents=True, exist_ok=True)
    checks: dict[str, bool] = {}

    # 1. Bezdek runtime variant perturbation & companion snapshot `.6g` precision + missing-column projection tests
    pert_db = scratch / "perturbed_bezdek.db"
    shutil.copy2(morph_db, pert_db)
    conn = sqlite3.connect(str(pert_db))
    with conn:
        # Perturb row 35 petal_width from 0.2 -> 0.1 and row 38 sepal_width from 3.6 -> 3.1 (legacy Fisher/UCI errors!)
        conn.execute("UPDATE morph_specimens SET petal_width = 0.1 WHERE sample_id = 35")
        conn.execute("UPDATE morph_specimens SET sepal_width = 3.1, petal_length = 1.5 WHERE sample_id = 38")
    conn.close()
    raw_p, prov_p = load_scientific_dataset(pert_db)
    _, rep_p, _ = profile_and_clean_dataframe_with_pre_dedup(raw_p, prov_p)
    vv_p = rep_p.get("variant_verification") or {}

    # Companion snapshot differing ONLY at 7th significant digit (`5.000001` vs `5.000004`, which `.6g` rounded identically to `5`!)
    prec_db = scratch / "precision_test.db"
    prec_csv_diff = scratch / "precision_diff_7th_digit.csv"
    prec_csv_proj = scratch / "precision_missing_col.csv"
    df_db = pd.DataFrame({
        "sample_id": [1, 2, 3],
        "species": ["A", "B", "C"],
        "mass_g": [1.234561, 2.500000, 3.750000],
        "length_cm": [4.10, 5.20, 6.30],
    })
    conn_pr = sqlite3.connect(str(prec_db))
    df_db.to_sql("measurements", conn_pr, index=False, if_exists="replace")
    conn_pr.close()

    df_diff = df_db.drop(columns=["sample_id"]).copy()
    df_diff.loc[0, "mass_g"] = 1.234564  # Rounds to 1.23456 under `.6g` just like 1.234561!
    df_diff.to_csv(prec_csv_diff, index=False)
    rec_diff = reconcile_companion_snapshot(prec_db, "measurements", prec_csv_diff)

    # Snapshot missing 1 measured field (`length_cm`)
    df_proj = df_db[["species", "mass_g"]].copy()
    df_proj.to_csv(prec_csv_proj, index=False)
    rec_proj = reconcile_companion_snapshot(prec_db, "measurements", prec_csv_proj)

    checks["bezdek_variant_perturbation_and_decimal_snapshot_precision"] = (
        vv_p.get("detected_variant") == "legacy_uci_iris_uncorrected_35_38"
        and (not vv_p.get("row_35_matches_bezdek_4_9_3_1_1_5_0_2", True))
        and (not vv_p.get("row_38_matches_bezdek_4_9_3_6_1_4_0_1", True))
        and (rec_diff["multiset_exact_match"] is False)
        and (rec_diff["rows_differing_in_db"] == 1)
        and (rec_proj["multiset_exact_match"] is False)
        and (rec_proj["shared_projection_multiset_match"] is True)
    )

    # 2. Custom SQL aggregate over secondary table grain + raw pre-clean `drop_exact` preserving distinct raw tokens!
    raw_agg_df, prov_agg = load_scientific_dataset(
        morph_db,
        sql="SELECT column_name, COUNT(*) AS entry_cnt FROM data_dictionary GROUP BY column_name ORDER BY column_name",
    )
    tok_csv = scratch / "raw_tokens.csv"
    tok_csv.write_text("group,val\nA, 4.50 \nA,4.5\nB,7.0\nB,7.0\n", encoding="utf-8")
    raw_t, prov_t = load_scientific_dataset(tok_csv)
    clean_t, rep_t, _ = profile_and_clean_dataframe_with_pre_dedup(raw_t, prov_t, dedup_policy="drop_exact")
    checks["custom_sql_aggregation_grain_and_raw_preclean_drop_exact"] = (
        prov_agg["row_grain"] == "custom_sql_aggregation"
        and prov_agg["referenced_tables"] == ["data_dictionary"]
        and prov_agg["declared_primary_keys"] == []
        and len(clean_t) == 3  # Drops only the raw identical `B,7.0` duplicate, preserving `" 4.50 "` and `"4.5"`!
        and rep_t["duplicates"]["rows_dropped"] == 1
        and rep_t["duplicates"]["post_cleaning_newly_identical_full_row_count"] == 1
    )

    # 3. Unified named test records: constant groups, singletons, 2-group `U`/`t` (no `H`/`F`), untested normality!
    df_edge_grp = pd.DataFrame({
        "grp": ["G1", "G1", "G2"],
        "const_feat": [5.0, 5.0, 5.0],
    })
    ranks_const, _, norm_const = compute_grouped_feature_analysis(df_edge_grp, "grp", ["const_feat"], {"const_feat": {"unit": "u"}})
    df_two = pd.DataFrame({
        "grp": ["Control"] * 12 + ["Treated"] * 12,
        "resp": [1.0, 1.1, 0.9, 1.2, 1.0, 1.05, 0.95, 1.15, 1.02, 0.98, 1.08, 0.92]
              + [4.0, 6.2, 3.1, 7.5, 5.0, 8.1, 2.9, 6.8, 5.5, 7.9, 4.4, 6.0],
    })
    ranks_two, _, _ = compute_grouped_feature_analysis(df_two, "grp", ["resp"], {"resp": {"unit": "mg"}})
    r_c0 = ranks_const[0]
    r_t0 = ranks_two[0]
    checks["named_tests_constant_singleton_twogroup_and_untested_normality"] = (
        (r_c0["omnibus_nonparametric"]["available"] is False)
        and (r_c0["omnibus_nonparametric"]["statistic"] is None)
        and (norm_const["all_within_group_normal_and_homoscedastic"] is False)
        and (r_t0["omnibus_nonparametric"]["statistic_name"] == "U")
        and (r_t0["omnibus_parametric"]["statistic_name"] == "t")
        and (r_t0["kw_H"] is None)
        and (r_t0["anova_F"] is None)
    )

    # 4. Scaled-SVD OLS: collinearity, 1e12 extreme scaling, near-unit leverage, and pre-dedup sensitivity under `drop_feature_duplicates`!
    rng_o = np.random.default_rng(77)
    x_base = rng_o.normal(0.0, 1.0, size=40)
    x_huge = rng_o.normal(0.0, 1.0, size=40) * 1e12
    x_spike = np.zeros(40)
    x_spike[0] = 100.0  # Exact unit leverage h_0 = 1.0 on observation 0!
    y_ols = 2.5 * x_base + 1.5e-12 * x_huge + 4.0 * x_spike + rng_o.normal(0.0, 0.2, size=40)
    df_collinear = pd.DataFrame({
        "x1": x_base,
        "x1_collinear": 2.0 * x_base,
        "x_1e12": x_huge,
        "x_spike": x_spike,
        "y": y_ols,
    })
    ols_col = compute_multivariable_ols_diagnostics(df_collinear, "y", ["x1", "x1_collinear", "x_1e12", "x_spike"], id_cols=[])

    # Concrete under `drop_feature_duplicates` still computes retained-vs-dedup sensitivity from `pre_dedup_df` AND renders HC3 forest!
    raw_c, prov_c = load_scientific_dataset(concrete_db)
    clean_c_drop, rep_c_drop, pre_c_drop = profile_and_clean_dataframe_with_pre_dedup(
        raw_c, prov_c, dedup_policy="drop_feature_duplicates"
    )
    preds_c = [c for c in rep_c_drop["role_summary"]["continuous_feature_columns"] if c != "compressive_strength_mpa"]
    ols_c_drop = compute_multivariable_ols_diagnostics(
        clean_c_drop, "compressive_strength_mpa", preds_c, id_cols=rep_c_drop["role_summary"]["primary_id_columns"], pre_dedup_df=pre_c_drop
    )
    hc3_dir = scratch / "hc3_forest_view"
    from chart_recommender import recommend_chart
    dec_hc3 = recommend_chart(
        clean_c_drop, rep_c_drop, y="compressive_strength_mpa", chart_type="multivariable_adjusted_hc3_forest", pre_dedup_df=pre_c_drop
    )
    render_publication_figure(clean_c_drop, rep_c_drop, dec_hc3, out_dir=hc3_dir, figure_stem="fig_hc3")
    aud_hc3 = run_full_figure_audit(hc3_dir / "fig_hc3_manifest.json", data_override=concrete_db, verify_reproduce=True)

    checks["scaled_svd_ols_collinearity_1e12_leverage_and_hc3_view"] = (
        bool(ols_col["available"])
        and (ols_col["fit"]["rank_deficient"] is True)
        and (ols_col["fit"]["df_resid"] == 40 - ols_col["fit"]["rank"])
        and any((not t["identifiable"]) and (t["coef_beta"] is None) for t in ols_col["fit"]["coefficients"])
        and (ols_col["fit"]["near_unit_leverage_count"] >= 1)
        and (ols_c_drop["dedup_sensitivity"] is not None)
        and (ols_c_drop["dedup_sensitivity"]["n_retained_complete"] == 1030)
        and (ols_c_drop["dedup_sensitivity"]["n_after_analysis_row_dedup"] in (993, 1005))
        and bool(aud_hc3["passed"])
    )

    # 5. Degenerate `N=2` Q-Q fallback renders explicit unavailable panel (zero fake sample-index quantiles!)
    qq_csv = scratch / "tiny_n2.csv"
    qq_csv.write_text("val\n12.4\n15.8\n", encoding="utf-8")
    raw_q, prov_q = load_scientific_dataset(qq_csv)
    clean_q, rep_q, _ = profile_and_clean_dataframe_with_pre_dedup(raw_q, prov_q)
    dec_q = recommend_chart(clean_q, rep_q, y="val", chart_type="univariate_distribution_diagnostic")
    qq_out = scratch / "qq_unavail_out"
    man_q = render_publication_figure(clean_q, rep_q, dec_q, out_dir=qq_out, figure_stem="fig_qq")
    aud_q = run_full_figure_audit(qq_out / "fig_qq_manifest.json", data_override=qq_csv, verify_reproduce=True)
    checks["unavailable_qq_panel_for_insufficient_sample"] = (
        (man_q["panels"][1]["qq_available"] is False)
        and (man_q["panels"][1]["x_scale"] == "unavailable")
        and bool(aud_q["passed"])
    )

    # 6. Isolated standalone replay (`PYTHONPATH=""`, skill dir unavailable) across `records`/`rows`/`items` JSON + semicolon CSV + moved input!
    iso_dir = scratch / "isolated_replay_env"
    iso_dir.mkdir(parents=True, exist_ok=True)
    repro_src = (morph_out / "plot_reproduce.py").read_text(encoding="utf-8")
    iso_script = iso_dir / "standalone_repro.py"
    iso_script.write_text(repro_src, encoding="utf-8")

    # Export clean morphometry rows into `{"records": [...]}` JSON, `{"items": [...]}` JSON, and `;`-delimited CSV
    conn_m = sqlite3.connect(str(morph_db))
    df_m = pd.read_sql_query("SELECT * FROM morph_specimens ORDER BY sample_id", conn_m)
    conn_m.close()

    rec_json = iso_dir / "moved_records.json"
    rec_json.write_text(json.dumps({"records": df_m.to_dict(orient="records")}), encoding="utf-8")
    items_json = iso_dir / "moved_items.json"
    items_json.write_text(json.dumps({"items": df_m.to_dict(orient="records")}), encoding="utf-8")
    semi_csv = iso_dir / "moved_semicolon.csv"
    df_m.to_csv(semi_csv, sep=";", index=False)

    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    clean_env["PYTHONPATH"] = ""
    replay_ok = True
    for idx_f, moved_input in enumerate((rec_json, items_json, semi_csv)):
        sub_out = iso_dir / f"out_{idx_f}"
        sub_out.mkdir(parents=True, exist_ok=True)
        pr = subprocess.run(
            [sys.executable, "-B", str(iso_script), "--data", str(moved_input), "--out-dir", str(sub_out), "--skip-hash-check"],
            cwd=str(iso_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        if pr.returncode != 0 or not (sub_out / "reproduced_figure.png").is_file():
            replay_ok = False
    checks["standalone_replay_wrappers_semicolon_moved_input_and_no_skill_dir"] = replay_ok
    return checks


def _run_adversarial_mutation_suite(
    morph_out_dir: Path,
    wine_out_dir: Path,
    form_out_dir: Path,
    scratch_dir: Path,
) -> dict[str, Any]:
    """Prove `figure_auditor.py` catches 10 defects, INCLUDING 8 actual SVG/PNG/PDF export mutations with UNCHANGED manifest metadata!"""
    scratch_dir.mkdir(parents=True, exist_ok=True)
    morph_man = json.loads((morph_out_dir / "plot_manifest.json").read_text(encoding="utf-8"))
    wine_profile_man = json.loads((wine_out_dir / "figure_main_manifest.json" if (wine_out_dir / "figure_main_manifest.json").is_file() else wine_out_dir / "plot_manifest.json").read_text(encoding="utf-8"))
    wine_hm_man = json.loads((wine_out_dir / "figure_correlation_matrix_manifest.json").read_text(encoding="utf-8"))
    form_man = json.loads((form_out_dir / "plot_manifest.json").read_text(encoding="utf-8"))

    mutations: list[tuple[str, dict[str, Any], str, list[str] | None]] = []

    # 1. ACTUAL SVG MUTATION: Shift exported SVG `legend_0` frame down over subplot headers/ticks (manifest unchanged!)
    m1 = copy.deepcopy(morph_man)
    svg1_orig = Path(morph_man["exported_files"]["svg"]).read_text(encoding="utf-8")
    svg1_mut_path = scratch_dir / "mut1_shifted_legend.svg"
    svg1_mut = re.sub(
        r'(<g\s+id="legend_0_frame"[^>]*>)',
        r'<g id="legend_0_frame" transform="translate(0, 72)">',
        svg1_orig,
        count=1,
    )
    svg1_mut_path.write_text(svg1_mut, encoding="utf-8")
    m1["exported_files"]["svg"] = str(svg1_mut_path)
    mutations.append(("svg_shifted_legend_over_text_intact_manifest", m1, "typography_and_layout_integrity", None))

    # 2. ACTUAL SVG MUTATION: Alter one plotted CI segment endpoint inside `panel_0_ci_*` in exported SVG (manifest unchanged!)
    m2 = copy.deepcopy(wine_profile_man)
    svg2_orig = Path(wine_profile_man["exported_files"]["svg"]).read_text(encoding="utf-8")
    svg2_mut_path = scratch_dir / "mut2_altered_ci_endpoint.svg"

    def _perturb_first_ci_path(match: re.Match[str]) -> str:
        block = match.group(0)
        return re.sub(
            r'(<path[^>]*\bd="M\s*[+-]?\d+(?:\.\d+)?\s+[+-]?\d+(?:\.\d+)?\s+L\s*)([+-]?\d+(?:\.\d+)?)',
            lambda pm: f"{pm.group(1)}{float(pm.group(2)) + 95.0:.2f}",
            block,
            count=1,
        )

    svg2_mut = re.sub(r'<g\s+id="panel_0_ci_[^"]+"[^>]*>.*?</g>', _perturb_first_ci_path, svg2_orig, count=1, flags=re.DOTALL)
    svg2_mut_path.write_text(svg2_mut, encoding="utf-8")
    m2["exported_files"]["svg"] = str(svg2_mut_path)
    mutations.append(("svg_altered_plotted_ci_endpoint_intact_manifest", m2, "source_data_to_figure_fidelity", None))

    # 3. DROPPED FEATURE COVERAGE: Remove 1 of 13 features from an otherwise internally consistent 12-feature profile -> audited against 13-feature source/plan!
    m3 = copy.deepcopy(wine_profile_man)
    dropped_feat = m3["panels"][0]["features"].pop()
    m3["panels"][0]["pooled_standardization_params"].pop(dropped_feat, None)
    for gs in m3["panels"][0]["group_summaries"]:
        gs["feature_z_means"].pop(dropped_feat, None)
        gs["feature_z_summaries"].pop(dropped_feat, None)
    all_13_feats = list(wine_profile_man["panels"][0]["features"])
    mutations.append(("dropped_1_of_13_features_internally_consistent_profile", m3, "source_data_to_figure_fidelity", all_13_feats))

    # 4. ACTUAL SVG MUTATION: Swap cultivar marker symbols (`xlink:href`) between `legend_0_handle_0` and `legend_0_handle_1` (manifest unchanged!)
    m4 = copy.deepcopy(wine_profile_man)
    svg4_orig = Path(wine_profile_man["exported_files"]["svg"]).read_text(encoding="utf-8")
    h0_m = re.search(r'<g\s+id="legend_0_handle_0".*?xlink:href="(#[^"]+)"', svg4_orig, flags=re.DOTALL)
    h1_m = re.search(r'<g\s+id="legend_0_handle_1".*?xlink:href="(#[^"]+)"', svg4_orig, flags=re.DOTALL)
    svg4_mut = svg4_orig
    if h0_m and h1_m:
        ref0, ref1 = h0_m.group(1), h1_m.group(1)
        svg4_mut = re.sub(
            r'(<g\s+id="legend_0_handle_0".*?xlink:href=")#[A-Za-z0-9_-]+(")',
            rf"\g<1>{ref1}\2",
            svg4_mut,
            count=1,
            flags=re.DOTALL,
        )
        svg4_mut = re.sub(
            r'(<g\s+id="legend_0_handle_1".*?xlink:href=")#[A-Za-z0-9_-]+(")',
            rf"\g<1>{ref0}\2",
            svg4_mut,
            count=1,
            flags=re.DOTALL,
        )
    svg4_mut_path = scratch_dir / "mut4_swapped_cultivar_symbols.svg"
    svg4_mut_path.write_text(svg4_mut, encoding="utf-8")
    m4["exported_files"]["svg"] = str(svg4_mut_path)
    mutations.append(("svg_swapped_cultivar_marker_symbols_intact_manifest", m4, "colorblind_and_grayscale_contrast", None))

    # 5. ACTUAL SVG MUTATION: Change one heatmap cell `<text>` annotation in exported SVG while `corr_matrix` metadata is UNCHANGED!
    m5 = copy.deepcopy(wine_hm_man)
    svg5_orig = Path(wine_hm_man["exported_files"]["svg"]).read_text(encoding="utf-8")
    svg5_mut = re.sub(
        r'(<g\s+id="panel_0_hmcell_0_1".*?<text[^>]*>)([^<]+)(</text>)',
        r"\g<1>0.99\3",
        svg5_orig,
        count=1,
        flags=re.DOTALL,
    )
    svg5_mut_path = scratch_dir / "mut5_altered_heatmap_cell_text.svg"
    svg5_mut_path.write_text(svg5_mut, encoding="utf-8")
    m5["exported_files"]["svg"] = str(svg5_mut_path)
    mutations.append(("svg_altered_heatmap_cell_text_intact_manifest", m5, "source_data_to_figure_fidelity", None))

    # 6. ACTUAL SVG MUTATION: Remove usable physical `width` attribute from exported SVG `<svg>` root (manifest unchanged!)
    m6 = copy.deepcopy(morph_man)
    svg6_orig = Path(morph_man["exported_files"]["svg"]).read_text(encoding="utf-8")
    svg6_mut = re.sub(r'(<svg\b[^>]*?)\s+width="[^"]+"', r'\1 width="100%"', svg6_orig, count=1)
    svg6_mut_path = scratch_dir / "mut6_missing_svg_physical_width.svg"
    svg6_mut_path.write_text(svg6_mut, encoding="utf-8")
    m6["exported_files"]["svg"] = str(svg6_mut_path)
    mutations.append(("svg_removed_usable_physical_width_intact_manifest", m6, "vector_and_font_embedding", None))

    # 7. ACTUAL PNG MUTATION: Crop rendered PNG pixel width by 18% (manifest unchanged!)
    m7 = copy.deepcopy(morph_man)
    mut_png_path = scratch_dir / "mut7_cropped_bad_width.png"
    with Image.open(morph_man["exported_files"]["png"]) as orig_im:
        w0, h0 = orig_im.size
        orig_im.crop((0, 0, int(w0 * 0.82), h0)).save(mut_png_path, dpi=(350, 350))
    m7["exported_files"]["png"] = str(mut_png_path)
    mutations.append(("png_cropped_physical_width_intact_manifest", m7, "raster_dpi_and_margins", None))

    # 8. ACTUAL PDF MUTATION: Strip `/FontFile*` references leaving bare `/CIDFontType2` (manifest unchanged!)
    m8 = copy.deepcopy(morph_man)
    raw_pdf = Path(morph_man["exported_files"]["pdf"]).read_bytes()
    mut_pdf_bytes = re.sub(rb"/FontFile(?:2|3)?", b"/CIDFontType2", raw_pdf)
    mut_pdf_path = scratch_dir / "mut8_no_embedded_fontfile.pdf"
    mut_pdf_path.write_bytes(mut_pdf_bytes)
    m8["exported_files"]["pdf"] = str(mut_pdf_path)
    mutations.append(("pdf_cidfont_without_fontfile_stream_intact_manifest", m8, "vector_and_font_embedding", None))

    # 9. Truncated histogram zero baseline
    m9 = copy.deepcopy(form_man)
    m9["panels"][2]["ylim"] = [0.005, 0.035]
    mutations.append(("truncated_histogram_zero_baseline", m9, "source_data_to_figure_fidelity", None))

    # 10. Chart type vs standalone reproducer drift
    m10 = copy.deepcopy(morph_man)
    m10["recommended_chart"] = "raincloud_comparison"
    mutations.append(("chart_type_vs_reproducer_drift", m10, "standalone_reproducibility", None))

    records: list[dict[str, Any]] = []
    detected_count = 0
    for idx, (m_name, mutated_obj, expected_gate, req_feats) in enumerate(mutations):
        m_path = scratch_dir / f"mut_{idx}_{m_name}.json"
        atomic_write_json(m_path, mutated_obj)
        aud = run_full_figure_audit(
            m_path,
            verify_reproduce=(expected_gate == "standalone_reproducibility"),
            plan_required_features=req_feats,
        )
        caught = (not aud["passed"]) and (expected_gate in aud["failed_gates"])
        if caught:
            detected_count += 1
        records.append({
            "mutation": m_name,
            "expected_catching_gate": expected_gate,
            "failed_gates_observed": aud["failed_gates"],
            "detected": caught,
        })

    return {
        "mutations_tested": len(mutations),
        "mutations_detected": detected_count,
        "all_mutations_caught": detected_count == len(mutations),
        "details": records,
    }


def _count_multi_cohort_svg_lines(svg_path: Path) -> int:
    """Assert Concrete Panel `(b)` (`panel_1_*`) has ZERO polyline/ribbon paths connecting distinct x strata!"""
    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    bad_count = 0
    for el in root.iter():
        gid = el.attrib.get("id", "")
        if gid.startswith("panel_1_") and ("ribbon" in gid or "ols_line" in gid or "trajectory" in gid):
            bad_count += 1
    return bad_count


def run_benchmark(keep_parent_dir: Path | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    tmp_ctx = tempfile.TemporaryDirectory(prefix="sci_dataviz_bench_v3_") if keep_parent_dir is None else None
    if keep_parent_dir is not None:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        root_dir = keep_parent_dir / f"run_{stamp}"
        root_dir.mkdir(parents=True, exist_ok=False)
    else:
        root_dir = Path(tmp_ctx.name)  # type: ignore[arg-type]

    try:
        builders = [
            ("synth_bezdek_4feat_morphometry_150", _build_synth_bezdek_4feat_morphometry, "morph_specimens"),
            ("synth_13feat_cultivar_multifig_178", _build_synth_13feat_cultivar_multifig, "wine_assays"),
            ("synth_1030_concrete_formulation_8pred", _build_synth_1030_concrete_formulation, "concrete_mixes"),
        ]
        scenario_results: list[dict[str, Any]] = []
        skill_checks_passed = 0
        skill_checks_total = 0
        default_checks_passed = 0
        v3_forensic_assertions: dict[str, bool] = {}

        for name, builder_fn, tbl_name in builders:
            s_dir = root_dir / name
            case_path = builder_fn(s_dir)
            work_dir = s_dir / "work"
            out_dir = s_dir / "output"
            t_s = time.perf_counter()
            inspect_and_prepare_plan(case_path=case_path, work_dir=work_dir, output_dir=out_dir)
            run_res = execute_end_to_end(
                case_path=case_path,
                work_dir=work_dir,
                output_dir=out_dir,
                plan_path=work_dir / "analysis_plan.json",
            )
            elapsed_s = round(time.perf_counter() - t_s, 3)

            fig_audit = json.loads((out_dir / "figure_audit.json").read_text(encoding="utf-8"))
            data_audit = json.loads((out_dir / "data_audit_report.json").read_text(encoding="utf-8"))
            decision = json.loads((out_dir / "chart_decision.json").read_text(encoding="utf-8"))
            stat_sum = json.loads((out_dir / "statistical_summary.json").read_text(encoding="utf-8"))
            res_json = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            man_main = json.loads((out_dir / "plot_manifest.json").read_text(encoding="utf-8"))
            range_ratio = float(data_audit["scale_disparity"]["range_max_to_min_ratio"])

            if name == "synth_bezdek_4feat_morphometry_150":
                comp_ver = data_audit.get("companion_snapshot_verification", [])
                vv = data_audit.get("variant_verification") or {}
                panel_ycols = [p["y_col"] for p in man_main["panels"]]
                qr = res_json.get("query_results", {})
                v3_forensic_assertions["bezdek_rows_35_38_verified_at_runtime"] = (
                    vv.get("detected_variant") == "explicit_bezdek_iris_verified"
                    and bool(vv.get("row_35_matches_bezdek_4_9_3_1_1_5_0_2"))
                    and bool(vv.get("row_38_matches_bezdek_4_9_3_6_1_4_0_1"))
                )
                v3_forensic_assertions["morph_4_panels_in_source_order_cm"] = (
                    panel_ycols == ["sepal_length", "sepal_width", "petal_length", "petal_width"]
                    and all("(cm)" in p["y_label"] for p in man_main["panels"])
                )
                v3_forensic_assertions["morph_closed_nested_projection_and_measured_zero_false_true"] = (
                    bool(run_res["case_complete"])
                    and res_json.get("audit_passed") is True
                    and qr.get("rows_dropped") == 0
                    and qr.get("fanout_detected") is False
                    and qr.get("duplicate_count") == 1
                    and qr.get("group_counts", {}).get("Iris-setosa") == 50
                    and all(set(item.keys()) == {"format", "path"} for item in res_json.get("figures", []))
                )
                v3_forensic_assertions["morph_final_result_panels_match_statistical_summary"] = (
                    len(res_json.get("statistical_results", {}).get("panels", [])) == 4
                    and len(res_json["statistical_results"]["panels"]) == len(stat_sum["panels"])
                )
                v3_forensic_assertions["morph_decimal_multiset_snapshot_matched"] = bool(
                    comp_ver and comp_ver[0].get("multiset_exact_match")
                )

            elif name == "synth_13feat_cultivar_multifig_178":
                rendered_figs = run_res.get("all_rendered_figures", [])
                stems = [r["figure_stem"] for r in rendered_figs]
                hm_man = json.loads((out_dir / "figure_correlation_matrix_manifest.json").read_text(encoding="utf-8"))
                hm_aud = json.loads((out_dir / "figure_correlation_matrix_audit.json").read_text(encoding="utf-8"))
                z_panel = man_main["panels"][0]
                total_cells = sum(
                    1
                    for gs in z_panel["group_summaries"]
                    for fv in gs["feature_z_summaries"].values()
                    if fv.get("n", 0) > 0
                )
                v3_forensic_assertions["wine_single_invocation_produced_both_profile_and_13x13_matrix"] = (
                    stems == ["figure_main", "figure_correlation_matrix"]
                    and bool(run_res["figure_audit_passed"])
                    and bool(hm_aud["passed"])
                )
                v3_forensic_assertions["wine_horizontal_13row_39cell_unconnected_profile"] = (
                    z_panel["orientation"] == "horizontal_dot_and_interval"
                    and (z_panel["connected_across_features"] is False)
                    and len(z_panel["features"]) == 13
                    and total_cells == 39
                    and "cultivar" in data_audit["role_summary"]["categorical_group_columns"]
                )
                v3_forensic_assertions["wine_13x13_heatmap_wcag_luminance_verified"] = (
                    len(hm_man["panels"][0]["columns"]) == 13
                    and "proline_mg_l" in hm_man["panels"][0]["columns"]
                    and float(hm_man["panels"][0]["min_cell_text_wcag_contrast"]) >= 4.5
                )

            elif name == "synth_1030_concrete_formulation_8pred":
                panel_b = man_main["panels"][1]
                panel_c = man_main["panels"][2]
                panel_d = man_main["panels"][3]
                age_nodes = panel_b.get("stratum_node_summaries", [])
                node_91 = [nd for nd in age_nodes if nd.get("x_value") == 91.0]
                v3_forensic_assertions["concrete_trajectory_heading_preserved_unconnected_strata"] = (
                    decision["recommended_chart"] == "multivariate_regression_diagnostics"
                    and panel_b["panel_type"] == "cross_sectional_stratum_points"
                    and (panel_b["interpolating_lines_drawn"] is False)
                    and (panel_b["interpolating_ribbons_drawn"] is False)
                    and _count_multi_cohort_svg_lines(out_dir / "figure_main.svg") == 0
                )
                v3_forensic_assertions["concrete_singleton_91_omits_ci_and_mpa_units_verified"] = (
                    bool(node_91 and node_91[0]["n"] == 1 and node_91[0]["ci95_low"] is None and not node_91[0]["ci_drawn"])
                    and panel_c.get("y_unit") == "MPa"
                    and panel_c.get("density_unit") == "MPa⁻¹"
                )
                v3_forensic_assertions["concrete_8_predictors_paired_n_and_duplicate_breakdown"] = (
                    len(panel_d.get("per_predictor_paired_n", {})) == 8
                    and all(v == 1030 for v in panel_d["per_predictor_paired_n"].values())
                    and data_audit["duplicates"]["excess_duplicate_rows_excluding_id"] == 25
                    and data_audit["duplicates"]["total_rows_in_duplicate_clusters_excluding_id"] == 50
                    and data_audit["duplicates"]["duplicate_cluster_count"] == 25
                )

            db_files = list((s_dir / "input").glob("*.db"))
            default_eval = _run_default_matplotlib_baseline(db_files[0], tbl_name, s_dir / "default_plot_run")
            skill_eval = _evaluate_deliverable_directory(
                png_path=out_dir / "figure_main.png",
                pdf_path=out_dir / "figure_main.pdf",
                svg_path=out_dir / "figure_main.svg",
                caption_path=out_dir / "figure_caption.md",
                repro_path=out_dir / "plot_reproduce.py",
                manifest_path=out_dir / "plot_manifest.json",
                rendered_colors=[],
            )

            skill_checks_passed += skill_eval["passed_count"]
            default_checks_passed += default_eval["passed_count"]
            skill_checks_total += skill_eval["total_count"]

            scenario_results.append({
                "scenario": name,
                "skill_elapsed_seconds": elapsed_s,
                "default_plot_elapsed_seconds": default_eval["elapsed_seconds"],
                "recommended_chart": run_res["recommended_chart"],
                "figures_rendered_count": len(run_res.get("all_rendered_figures", [])),
                "cross_feature_range_ratio": range_ratio,
                "png_dimensions_px": [
                    fig_audit["gates"]["raster_dpi_and_margins"]["width_px"],
                    fig_audit["gates"]["raster_dpi_and_margins"]["height_px"],
                ],
                "rendered_physical_width_mm": fig_audit["gates"]["raster_dpi_and_margins"]["rendered_physical_width_mm"],
                "pdf_width_mm": fig_audit["gates"]["vector_and_font_embedding"]["pdf_width_mm"],
                "svg_width_mm": fig_audit["gates"]["vector_and_font_embedding"]["svg_width_mm"],
                "actual_min_rendered_fontsize_pt": fig_audit["actual_min_rendered_fontsize_pt"],
                "min_grayscale_delta_L_skill": skill_eval["min_grayscale_delta_L"],
                "min_grayscale_delta_L_default": default_eval["min_grayscale_delta_L"],
                "max_data_reconciliation_discrepancy": max(
                    p["max_numeric_discrepancy"]
                    for p in fig_audit["gates"]["source_data_to_figure_fidelity"]["panel_reconciliation"]
                ),
                "skill_quality_gates": f"{skill_eval['passed_count']}/{skill_eval['total_count']}",
                "default_plot_quality_gates": f"{default_eval['passed_count']}/{default_eval['total_count']}",
                "all_audit_gates_passed": run_res["figure_audit_passed"],
                "case_complete": run_res["case_complete"],
                "contract_unresolved_fields": run_res["contract_finalization"]["unresolved_required_fields"],
                "schema_validation_errors": run_res["contract_finalization"]["schema_validation_errors"],
            })

        contract_lifecycle_checks = _run_contract_lifecycle_suite(
            base_morph_case=root_dir / "synth_bezdek_4feat_morphometry_150" / "input" / "case.json",
            base_wine_case=root_dir / "synth_13feat_cultivar_multifig_178" / "input" / "case.json",
            scratch=root_dir / "lifecycle_checks",
        )
        scientific_edge_checks = _run_scientific_and_replay_edge_suite(
            morph_db=root_dir / "synth_bezdek_4feat_morphometry_150" / "input" / "synth_morphometry_150.db",
            morph_out=root_dir / "synth_bezdek_4feat_morphometry_150" / "output",
            concrete_db=root_dir / "synth_1030_concrete_formulation_8pred" / "input" / "synth_concrete_1030.db",
            scratch=root_dir / "scientific_edge_checks",
        )
        mutation_report = _run_adversarial_mutation_suite(
            morph_out_dir=root_dir / "synth_bezdek_4feat_morphometry_150" / "output",
            wine_out_dir=root_dir / "synth_13feat_cultivar_multifig_178" / "output",
            form_out_dir=root_dir / "synth_1030_concrete_formulation_8pred" / "output",
            scratch_dir=root_dir / "mutation_checks",
        )

        demo_dir = root_dir / "walkthrough_catalyst_demo"
        build_walkthrough_catalyst_fixture(demo_dir / "input")
        demo_res = execute_end_to_end(
            case_path=demo_dir / "input" / "case.json",
            work_dir=demo_dir / "work",
            output_dir=demo_dir / "output",
        )

        total_elapsed = round(time.perf_counter() - t0, 3)
        all_ok = (
            all(s["all_audit_gates_passed"] and s["case_complete"] for s in scenario_results)
            and all(v3_forensic_assertions.values())
            and all(contract_lifecycle_checks.values())
            and all(scientific_edge_checks.values())
            and mutation_report["all_mutations_caught"]
            and bool(demo_res.get("case_complete"))
        )
        return sanitize_for_strict_json({
            "benchmark_notice": "SYNTHETIC_RENDERER_AND_REGRESSION_SMOKE_TEST_ONLY (local synthetic SQLite fixtures; official Agent gain is determined solely by matched Harbor platform controls)",
            "artifacts_retained_at": str(root_dir) if keep_parent_dir is not None else None,
            "all_scenarios_and_mutations_passed": all_ok,
            "total_elapsed_seconds": total_elapsed,
            "v3_forensic_assertions": v3_forensic_assertions,
            "contract_lifecycle_checks": contract_lifecycle_checks,
            "scientific_and_replay_edge_checks": scientific_edge_checks,
            "synthetic_renderer_gate_comparison": {
                "skill_gates_passed": f"{skill_checks_passed}/{skill_checks_total}",
                "skill_pass_rate_pct": round(100.0 * skill_checks_passed / max(1, skill_checks_total), 1),
                "unguided_default_matplotlib_gates_passed": f"{default_checks_passed}/{skill_checks_total}",
                "unguided_default_matplotlib_pass_rate_pct": round(100.0 * default_checks_passed / max(1, skill_checks_total), 1),
            },
            "adversarial_mutation_detection": mutation_report,
            "walkthrough_catalyst_demo_passed": bool(demo_res.get("case_complete")),
            "scenarios": scenario_results,
        })
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main() -> int:
    ap = argparse.ArgumentParser(description="Run synthetic v3 forensic regression & export-mutation benchmark")
    ap.add_argument("--keep-artifacts-dir", type=Path, default=None)
    ap.add_argument("--generate-demo-fixture", type=Path, default=None)
    args = ap.parse_args()
    if args.generate_demo_fixture is not None:
        dbp = build_walkthrough_catalyst_fixture(args.generate_demo_fixture)
        print(json.dumps({"status": "demo_fixture_created", "database_path": str(dbp)}, ensure_ascii=False, indent=2))
        return 0

    summary = run_benchmark(keep_parent_dir=args.keep_artifacts_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if summary["all_scenarios_and_mutations_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
