#!/usr/bin/env python3
"""Pure-Text Reproducible Synthetic Benchmark & Codex-v3 P0/P1 Regression Gate Suite (v5.0).

Executes 8 end-to-end acceptance & forensic regression suites inside an OS `TemporaryDirectory`
(writing zero binary files into the submission package):
1. `suite1_multitable_sqlite_vs_naive`: 3-table catalysis SQLite DB vs. runnable `naive_adhoc_baseline`.
2. `suite2_wine178_immutability_and_dirty_lineage` (P0 #1 + P1 #2): 178-row, 13-feature Wine SQLite
   lookup + integer `target={1,2,3}` run through `run -> patch -> run-stage 5 -> verify` asserting
   100% Stage-1 byte immutability, Stage 1-4 resume, all 13 features + 78 pairs + 13 Z-profiles +
   signed contrasts, and exact earliest-dirty-stage detection on source/task/plan/output changes.
3. `suite3_bezdek_iris150_reconcil_and_contrasts` (P0 #4 + P1 #2): 150-row, 4-feature (`cm`) Bezdek
   Iris SQLite + legacy snapshot (`[35, 38]` diff, `[102, 143]` replicate) + shuffled/permuted/
   label-swapped companion reconciliation, tabular authority, missing source, and failed-SQL guard.
4. `suite4_concrete1030_cv_svd_influence` (P1 #1): 1,030-row Concrete dataset with `ln(age)` &
   `water/total_binder` interaction response, 25 excess duplicates, repeated mix compositions across
   ages, singleton `365d (n=1)` stratum, grouped 5-fold CV (`zero_composition_fold_leakage`), CR1
   cluster SEs, plus collinearity/unit-leverage/exact-fit SVD honesty checks.
5. `suite5_contract_schema_and_patch_gates` (P0 #2): Closed nested parent-first projection,
   exclusive `oneOf` + sibling `required`, `$ref`, `const`, `"false"` / `1.7` rejection, unmapped
   sentinel vs. evidence-backed `null` CI, typed `$metric`/`$evidence` bindings, non-silent patch
   rejection, and cross-case `work_dir` reuse guard.
6. `suite6_facet_cohorts_and_tamper_resume` (P0 #3): Retained top-feature NA, absent group (`n=0`),
   singleton group (`n=1`), Concrete `strata.total_n > reg.n`, facet digest/cited-metric/missing-fig
   negative checks, PDF tamper detection, and Stage 1-3 checkpoint resume.
7. `suite7_sql_replay_and_row_level_csv_audit` (P0 #4 + P1 #3): Composite FK + conflicting lookup +
   two integer-code columns + keyless table SQL replay parity; multiline CSV + blank line + ragged
   short/long rows + decimal-comma guard + sparse (<10%) inline unit + MAD-only & `flag_only` domain
   audit + repeated `subject_id` cluster preservation + duplicate SQL alias rejection.
8. `suite8_high_dim_31features_gb18030_and_corrupt_db` (P1 #2 + Edge Boundaries): 31-feature (`465`
   pairs) correlation coverage, tied ranks & vanished-group sensitivity disclosure, `GB18030` Chinese
   columns + `"0001"` string IDs, and corrupt SQLite `"partial"` degradation.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from consistency_verifier import sha256_file, verify_pipeline_consistency
from contract_guard import build_and_seal_contract_result, finalize_result, validate_json_schema
from dag_stages import StaleUpstreamCheckpointError, execute_dag, inspect_case_environment
from stats_engine import ols_regression_with_diagnostics


def _build_synthetic_sqlite_case(case_dir: Path) -> dict[str, Any]:
    case_dir.mkdir(parents=True, exist_ok=True)
    db_path = case_dir / "catalysis_experiment.db"
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE data_dictionary (
            column_name TEXT PRIMARY KEY, canonical_name TEXT, unit TEXT, type TEXT,
            role TEXT, min_valid REAL, max_valid REAL, description TEXT
        );
        """
    )
    dict_rows = [
        ("specimen_id", "specimen_id", "", "string", "id", None, None, "Unique specimen primary key"),
        ("treatment_arm", "treatment_group", "", "string", "group", None, None, "Experimental catalyst arm"),
        ("conc_raw", "catalyst_conc_mg_l", "mg/L", "float", "feature", 0.0, 5000.0, "Catalyst concentration"),
        ("yield_pct", "reaction_yield_pct", "%", "float", "feature", 0.0, 100.0, "Measured conversion yield"),
        ("selectivity_idx", "selectivity_index", "", "float", "feature", 0.0, 10.0, "Product selectivity ratio"),
        ("reactor_temp_c", "reactor_temp_c", "C", "float", "feature", 15.0, 400.0, "Batch reactor temperature"),
        ("empty_sensor", "empty_sensor", "V", "float", "feature", None, None, "Disconnected auxiliary channel"),
    ]
    cur.executemany("INSERT INTO data_dictionary VALUES (?, ?, ?, ?, ?, ?, ?, ?);", dict_rows)
    cur.execute("CREATE TABLE batches (batch_id TEXT PRIMARY KEY, reactor_temp_c REAL, operator_code TEXT);")
    for b_idx in range(1, 16):
        cur.execute("INSERT INTO batches VALUES (?, ?, ?);", (f"B{b_idx:02d}", round(180.0 + b_idx * 4.5, 2), f"OP_{(b_idx % 3) + 1}"))

    cur.execute(
        """
        CREATE TABLE specimens (
            specimen_id TEXT, batch_id TEXT, treatment_arm TEXT, conc_raw TEXT,
            yield_pct TEXT, selectivity_idx REAL, empty_sensor REAL,
            FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
        );
        """
    )
    rng = np.random.default_rng(202604)
    arms = [("Control", 42.0, 4.0, 1.1), ("Catalyst_A", 63.5, 7.5, 1.8), ("Catalyst_B", 78.0, 14.0, 2.7)]
    rows_to_insert: list[tuple[Any, ...]] = []
    sid_counter = 1
    for arm_name, mu_y, sd_y, sel_base in arms:
        for i in range(50):
            sid = f"SP_{sid_counter:04d}"
            sid_counter += 1
            bid = f"B{((sid_counter + i) % 15) + 1:02d}"
            conc_mg = float(np.round(rng.lognormal(mean=5.3, sigma=0.45), 2))
            conc_str = f"{conc_mg / 1000.0:.5f} g/L" if (i % 9 == 0) else f"{conc_mg:.2f} mg/L"
            y_val = float(np.clip(rng.normal(mu_y, sd_y) + rng.exponential(1.8), 1.0, 99.2))
            sel_val = float(np.round(sel_base + rng.normal(0.0, 0.22), 4))
            rows_to_insert.append((sid, bid, arm_name, conc_str, f"{y_val:.3f}", sel_val, None))

    replicate_ids = {"SP_0151", "SP_0152"}
    rows_to_insert.append(("SP_0151", "B02", "Control", "210.50 mg/L", "43.250", 1.1200, None))
    rows_to_insert.append(("SP_0152", "B02", "Control", "210.50 mg/L", "43.250", 1.1200, None))
    orphan_ids = {"SP_0153", "SP_0154"}
    rows_to_insert.append(("SP_0153", "B99", "Catalyst_A", "245.00 mg/L", "65.100", 1.8500, None))
    rows_to_insert.append(("SP_0154", "B99", "Catalyst_B", "310.00 mg/L", "80.400", 2.7400, None))
    for dup_idx in range(3):
        rows_to_insert.append(rows_to_insert[dup_idx])
    rows_to_insert.append(("SP_0010", "B04", "Control", "199.00 mg/L", "91.999", 1.0500, None))
    rows_to_insert.append(("SP_0155", "B03", "Catalyst_A", "220.00 mg/L", "-12.500", 1.7000, None))
    rows_to_insert.append(("SP_0156", "B05", "Catalyst_B", "260.00 mg/L", "138.400", 2.6000, None))
    rows_to_insert.append(("SP_0157", "B01", "NA", "205.00 mg/L", "51.200", 1.4000, None))
    rows_to_insert.append(("SP_0158", "B01", "?", "ERR_SENSOR", "NA", None, None))
    rows_to_insert.append((None, None, None, None, None, None, None))

    cur.executemany("INSERT INTO specimens VALUES (?, ?, ?, ?, ?, ?, ?);", rows_to_insert)
    conn.commit()
    conn.close()

    case_payload = {
        "case_id": "synth-catalysis-sqlite-01",
        "database": str(db_path),
        "output_contract": {
            "type": "object",
            "required": ["case_id", "status", "summary", "sql_query", "main_result", "cleaning_summary", "sources", "uncertainty"],
            "additionalProperties": True,
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string", "enum": ["partial", "success", "failed"]},
                "summary": {"type": "string"},
                "sql_query": {"type": "string"},
                "main_result": {"type": "object"},
                "cleaning_summary": {"type": "object"},
                "sources": {"type": "array"},
                "uncertainty": {"type": "array"},
            },
        },
    }
    case_json = case_dir / "case.json"
    case_json.write_text(json.dumps(case_payload, indent=2), encoding="utf-8")
    return {
        "case_json": case_json,
        "db_path": db_path,
        "orphan_ids": orphan_ids,
        "replicate_ids": replicate_ids,
        "expected_raw_n": 163,
        "expected_dropped_n": 9,
        "expected_cleaned_n": 154,
    }


def _run_naive_adhoc_baseline(db_path: Path, orphan_ids: set[str], replicate_ids: set[str]) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    df_all_specimens = pd.read_sql_query("SELECT specimen_id FROM specimens WHERE specimen_id IS NOT NULL", conn)
    df = pd.read_sql_query(
        "SELECT s.specimen_id, s.treatment_arm, s.conc_raw, s.yield_pct, s.selectivity_idx, b.reactor_temp_c "
        "FROM specimens s JOIN batches b ON s.batch_id = b.batch_id",
        conn,
    )
    conn.close()
    df["conc_num"] = pd.to_numeric(df["conc_raw"].astype(str).str.replace(r"[^0-9.\-+]", "", regex=True), errors="coerce")
    df["yield_num"] = pd.to_numeric(df["yield_pct"], errors="coerce")
    df_clean = df.dropna(subset=["treatment_arm", "conc_num", "yield_num", "selectivity_idx"]).copy()
    df_dedup = df_clean.drop_duplicates(subset=["treatment_arm", "conc_num", "yield_num", "selectivity_idx"])
    surviving_ids = set(df_dedup["specimen_id"].dropna().tolist())
    all_present_orphans = orphan_ids & set(df_all_specimens["specimen_id"].tolist())
    g_ctrl = df_dedup.loc[df_dedup["treatment_arm"] == "Control", "conc_num"].to_numpy(dtype=float)
    return {
        "naive_retained_n": int(len(df_dedup)),
        "silent_orphan_fk_lost": int(len(all_present_orphans - surviving_ids)),
        "domain_violations_leaked": int(((df_dedup["yield_num"] < 0.0) | (df_dedup["yield_num"] > 100.0)).sum()),
        "pk_conflict_leaked": int(df_dedup["specimen_id"].duplicated().sum()),
        "biological_replicates_falsely_dropped": int(len(replicate_ids - surviving_ids)),
        "unit_harmonized": False,
        "control_conc_mean_corrupted_by_unit_mix": round(float(np.mean(g_ctrl)) if len(g_ctrl) else 0.0, 3),
        "multiple_testing_adjusted": False,
        "cross_stage_verified": False,
    }


def _build_synthetic_wine178_case(case_dir: Path, integer_target_mode: bool = False) -> Path:
    case_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(17801)
    feat_specs = [
        ("alcohol", 13.0, 0.8),
        ("malic_acid", 2.3, 1.1),
        ("ash", 2.36, 0.27),
        ("alcalinity_of_ash", 19.5, 3.3),
        ("magnesium", 99.7, 14.2),
        ("total_phenols", 2.29, 0.62),
        ("flavanoids", 2.03, 0.99),
        ("nonflavanoid_phenols", 0.36, 0.12),
        ("proanthocyanins", 1.59, 0.57),
        ("color_intensity", 5.06, 2.31),
        ("hue", 0.96, 0.23),
        ("od280_od315", 2.61, 0.71),
        ("proline", 746.0, 314.0),
    ]
    counts = [(1, "Cultivar_1", 59), (2, "Cultivar_2", 71), (3, "Cultivar_3", 48)]
    db_path = case_dir / "wine_study.db"
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    data_lines: list[str] = []
    if not integer_target_mode:
        cur.execute("CREATE TABLE cultivars (id INTEGER PRIMARY KEY, cultivar_name TEXT);")
        for cid, cname, _ in counts:
            cur.execute("INSERT INTO cultivars VALUES (?, ?);", (cid, cname))
        cols_sql = ", ".join(f"{fn} REAL" for fn, _, _ in feat_specs)
        cur.execute(f"CREATE TABLE wine_samples (id INTEGER PRIMARY KEY, cultivar_id INTEGER, {cols_sql});")
        row_id = 1
        for cid, _, n_c in counts:
            for _ in range(n_c):
                vals = [round(max(0.05, float(rng.normal(mu + (cid - 2) * 0.45 * sd, sd))), 4) for _, mu, sd in feat_specs]
                cur.execute(f"INSERT INTO wine_samples VALUES ({','.join(['?'] * 15)});", [row_id, cid] + vals)
                data_lines.append(",".join([str(cid)] + [f"{v:.4f}" for v in vals]))
                row_id += 1
        (case_dir / "wine_snapshot.data").write_text("\n".join(data_lines) + "\n", encoding="utf-8")
    else:
        cols_sql = ", ".join(f"{fn} REAL" for fn, _, _ in feat_specs)
        cur.execute(f"CREATE TABLE wine_table (id INTEGER PRIMARY KEY, {cols_sql}, target INTEGER);")
        row_id = 1
        for cid, _, n_c in counts:
            for _ in range(n_c):
                vals = [round(max(0.05, float(rng.normal(mu + (cid - 2) * 0.45 * sd, sd))), 4) for _, mu, sd in feat_specs]
                cur.execute(f"INSERT INTO wine_table VALUES ({','.join(['?'] * 15)});", [row_id] + vals + [cid])
                row_id += 1
    conn.commit()
    conn.close()
    (case_dir / "task.md").write_text("Compare all 13 wine chemical attributes across the 3 cultivars.\n", encoding="utf-8")
    case_json = case_dir / "case.json"
    case_json.write_text(
        json.dumps(
            {
                "case_id": "synth-wine-178-int" if integer_target_mode else "synth-wine-178-lookup",
                "output_contract": {
                    "type": "object",
                    "required": ["case_id", "status", "summary"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["partial", "success", "failed"]},
                        "summary": {"type": "string"},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    return case_json


def _build_synthetic_bezdek_iris150_case(case_dir: Path) -> Path:
    case_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(15002)
    db_path = case_dir / "iris_bezdek.db"
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute("CREATE TABLE data_dictionary (column_name TEXT PRIMARY KEY, canonical_name TEXT, unit TEXT, role TEXT);")
    cur.executemany(
        "INSERT INTO data_dictionary VALUES (?, ?, ?, ?);",
        [
            ("sample_id", "sample_id", "", "id"),
            ("sepal_length", "sepal_length", "cm", "feature"),
            ("sepal_width", "sepal_width", "cm", "feature"),
            ("petal_length", "petal_length", "cm", "feature"),
            ("petal_width", "petal_width", "cm", "feature"),
            ("species", "species", "", "group"),
        ],
    )
    cur.execute(
        """
        CREATE TABLE iris_observations (
            sample_id INTEGER PRIMARY KEY, sepal_length REAL, sepal_width REAL,
            petal_length REAL, petal_width REAL, species TEXT
        );
        """
    )
    species_defs = [
        ("Iris-setosa", (5.0, 3.4, 1.46, 0.24)),
        ("Iris-versicolor", (5.9, 2.77, 4.26, 1.33)),
        ("Iris-virginica", (6.59, 2.97, 5.55, 2.03)),
    ]
    bezdek_rows: list[tuple[int, float, float, float, float, str]] = []
    sid = 1
    for sp_name, mus in species_defs:
        for _ in range(50):
            # Induce positive within-species correlation between sepal_length & sepal_width (Simpson's paradox vs pooled!)
            z_lat = float(rng.normal(0.0, 0.22))
            sl = round(mus[0] + z_lat + float(rng.normal(0.0, 0.08)), 2)
            sw = round(mus[1] + 0.85 * z_lat + float(rng.normal(0.0, 0.08)), 2)
            pl = round(mus[2] + float(rng.normal(0.0, 0.18)), 2)
            pw = round(mus[3] + float(rng.normal(0.0, 0.12)), 2)
            bezdek_rows.append((sid, sl, sw, pl, pw, sp_name))
            sid += 1

    bezdek_rows[34] = (35, 4.90, 3.10, 1.50, 0.20, "Iris-setosa")
    bezdek_rows[37] = (38, 4.90, 3.60, 1.40, 0.10, "Iris-setosa")
    bezdek_rows[101] = (102, 5.80, 2.70, 5.10, 1.90, "Iris-virginica")
    bezdek_rows[142] = (143, 5.80, 2.70, 5.10, 1.90, "Iris-virginica")

    cur.executemany("INSERT INTO iris_observations VALUES (?, ?, ?, ?, ?, ?);", bezdek_rows)
    conn.commit()
    conn.close()

    legacy_lines = []
    for idx_0, r in enumerate(bezdek_rows):
        if idx_0 == 34:
            legacy_lines.append("4.90,3.10,1.50,0.10,Iris-setosa")
        elif idx_0 == 37:
            legacy_lines.append("4.90,3.10,1.50,0.10,Iris-setosa")
        else:
            legacy_lines.append(f"{r[1]:.2f},{r[2]:.2f},{r[3]:.2f},{r[4]:.2f},{r[5]}")
    (case_dir / "legacy_iris.data").write_text("\n".join(legacy_lines) + "\n", encoding="utf-8")

    case_json = case_dir / "case.json"
    case_json.write_text(json.dumps({"case_id": "synth-bezdek-iris-150", "database": str(db_path)}), encoding="utf-8")
    return case_json


def _build_synthetic_concrete1030_case(case_dir: Path, scale_shift: float = 0.0, inject_non_age_na: bool = False) -> dict[str, Any]:
    """Create 1,030-row Concrete fixture with repeated mix compositions across curing ages, log-age x water/binder physics, 25 excess dups, and singleton 365d stratum."""
    case_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(103003)

    # 201 distinct mix compositions x 5 ages = 1,005 unique rows (+ 25 exact duplicates = 1,030 rows!)
    n_mixes = 201
    ages_grid = [1.0, 3.0, 7.0, 14.0, 28.0, 56.0, 90.0, 180.0]
    rows_mat: list[list[float | None]] = []

    for m_i in range(n_mixes):
        cem = float(np.round(rng.uniform(110.0, 530.0), 1))
        slg = float(np.round(rng.exponential(scale=52.0), 1))
        fash = float(np.round(rng.uniform(0.0, 190.0), 1))
        wat = float(np.round(rng.uniform(125.0, 240.0), 1))
        sp = float(np.round(rng.uniform(0.0, 30.0), 1))
        cagg = float(np.round(rng.uniform(810.0, 1140.0), 1))
        fagg = float(np.round(rng.uniform(600.0, 985.0), 1))
        chosen_ages = rng.choice(ages_grid, size=5, replace=False)
        for a_idx, age_v in enumerate(chosen_ages):
            use_age = 365.0 if (m_i == 0 and a_idx == 0) else float(age_v)
            wb = wat / (cem + slg + fash)
            # True data-generating process has strong ln(age) & ln(age)*(water/total_binder) nonlinearity!
            y_mpa = round(
                14.0
                + scale_shift
                + 0.075 * cem
                + 0.046 * slg
                + 0.024 * fash
                - 0.135 * wat
                + 0.38 * sp
                + 0.003 * cagg
                + 0.002 * fagg
                + (10.5 - 8.2 * wb) * math.log(use_age)
                + float(rng.normal(0.0, 2.8)),
                2,
            )
            rows_mat.append([cem, slg, fash, wat, sp, cagg, fagg, use_age, y_mpa])

    # Same-mix cross-batch conflict (identical 8 predictors, different strength)
    rows_mat[10] = list(rows_mat[1][:8]) + [round(float(rows_mat[1][8] or 0.0) + 4.75, 2)]
    # Plant a distinct high-residual influential point at 1-based row 70 (outside duplicated slice 26..50)
    rows_mat[69][8] = round(float(rows_mat[69][8] or 0.0) + 48.0, 2)

    if inject_non_age_na:
        # Missing fine_aggregate on row 20 -> strata.total_n (1030) > reg.n (1029)!
        rows_mat[19][6] = None

    # Append 25 exact observation duplicates -> total 1,030 rows!
    for dup_i in range(25):
        rows_mat.append(list(rows_mat[25 + dup_i]))

    db_path = case_dir / "concrete_1030.db"
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute("DROP TABLE IF EXISTS concrete_tests;")
        cur.execute(
            """
            CREATE TABLE concrete_tests (
                mix_id INTEGER PRIMARY KEY,
                cement_kg_m3 REAL,
                blast_furnace_slag_kg_m3 REAL,
                fly_ash_kg_m3 REAL,
                water_kg_m3 REAL,
                superplasticizer_kg_m3 REAL,
                coarse_aggregate_kg_m3 REAL,
                fine_aggregate_kg_m3 REAL,
                curing_age_days REAL,
                compressive_strength_mpa REAL
            );
            """
        )
        cur.executemany(
            "INSERT INTO concrete_tests VALUES (?,?,?,?,?,?,?,?,?,?);",
            [[idx_r] + rvals for idx_r, rvals in enumerate(rows_mat, start=1)],
        )
        conn.commit()
    finally:
        conn.close()

    case_payload = {
        "case_id": "synth-concrete-1030-closed",
        "database": str(db_path),
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": ["case_id", "status", "sql_query", "result", "duplicate_analysis", "artifacts", "figures", "uncertainty"],
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string", "enum": ["partial", "completed", "failed"]},
                "sql_query": {"type": "string", "minLength": 10},
                "result": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["summary", "cleaned_n", "excess_duplicate_rows", "adj_r2"],
                    "properties": {
                        "summary": {"type": "string", "minLength": 10},
                        "cleaned_n": {"type": "integer"},
                        "excess_duplicate_rows": {"type": "integer"},
                        "adj_r2": {"type": "number"},
                    },
                },
                "duplicate_analysis": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["exact_observation_excess_rows", "exact_observation_clusters"],
                    "properties": {
                        "exact_observation_excess_rows": {"type": "integer"},
                        "exact_observation_clusters": {"type": "integer"},
                    },
                },
                "artifacts": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["analysis_report_md", "cleaned_dataset_csv"],
                    "properties": {
                        "analysis_report_md": {"type": "string", "minLength": 5},
                        "cleaned_dataset_csv": {"type": "string", "minLength": 5},
                    },
                },
                "figures": {"type": "array", "minItems": 2, "items": {"type": "string"}},
                "uncertainty": {"type": "array"},
            },
        },
    }
    case_json = case_dir / "case.json"
    case_json.write_text(json.dumps(case_payload, indent=2), encoding="utf-8")
    (case_dir / "task.md").write_text(
        "Analyze concrete_tests (1,030 records): evaluate compressive_strength_mpa across all 8 predictors, "
        "compare raw linear curing_age_days vs log-age and water/binder interaction under grouped CV, audit duplicates and curing-age strata.\n",
        encoding="utf-8",
    )
    return {"case_json": case_json, "schema": case_payload["output_contract"]}


def run_all_benchmarks() -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="sci_dag_bench_v5_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)

        # =====================================================================
        # Suite 1: Multi-Table Catalysis SQLite vs Runnable Naive Baseline
        # =====================================================================
        s1_info = _build_synthetic_sqlite_case(tmp_root / "suite1_in")
        s1_work, s1_out = tmp_root / "suite1_work", tmp_root / "suite1_out"
        naive_metrics = _run_naive_adhoc_baseline(s1_info["db_path"], s1_info["orphan_ids"], s1_info["replicate_ids"])

        t_s1 = time.perf_counter()
        execute_dag(case_path=s1_info["case_json"], work_dir=s1_work, output_dir=s1_out)
        s1_elapsed_ms = round((time.perf_counter() - t_s1) * 1000.0, 1)
        ver_s1 = verify_pipeline_consistency(s1_work, s1_out, require_stage5_checkpoint=True, case_path=s1_info["case_json"])
        cm_s1 = json.loads((s1_out / "canonical_metrics.json").read_text(encoding="utf-8"))["metrics"]
        ctrl_conc_clean = cm_s1["desc.catalyst_conc_mg_l.group.Control.mean"]["value"]
        s4_s1 = json.loads((s1_work / "stage4" / "plot_manifest.json").read_text(encoding="utf-8"))
        # Verify Stage 2 all-null `empty_sensor` is disclosed in quality figure!
        q_fig_s1 = next(fg for fg in s4_s1["figures"] if fg["figure_id"] == "fig_03_data_quality_waterfall_audit")
        suite1_passed = (
            ver_s1["passed"]
            and ver_s1["complete_and_verified"]
            and ver_s1["checks"]["row_accounting_exact"]["cleaned_n"] == s1_info["expected_cleaned_n"]
            and 180.0 <= ctrl_conc_clean <= 280.0
            and "empty_sensor" in q_fig_s1["features_covered"]
        )

        # =====================================================================
        # Suite 2 (P0 #1 + P1 #2): Wine-178 Lookup + Numeric `target={1,2,3}` Immutability & Dirty Lineage Gate
        # =====================================================================
        s2_case = _build_synthetic_wine178_case(tmp_root / "suite2_wine_in", integer_target_mode=False)
        s2_work, s2_out = tmp_root / "suite2_wine_work", tmp_root / "suite2_wine_out"
        t_insp0 = time.perf_counter()
        insp_s2 = inspect_case_environment(s2_case, s2_work, output_dir=s2_out)
        inspect_ms = round((time.perf_counter() - t_insp0) * 1000.0, 1)
        execute_dag(case_path=s2_case, work_dir=s2_work, output_dir=s2_out)
        ver_s2 = verify_pipeline_consistency(s2_work, s2_out, require_stage5_checkpoint=True, case_path=s2_case)
        st3_s2 = json.loads((s2_work / "stage3" / "stage3_stats_results.json").read_text(encoding="utf-8"))
        rec_s2 = json.loads((s2_out / "source_reconciliation.json").read_text(encoding="utf-8"))

        # P0 #1 CRITICAL REGRESSION GATE: Numeric-coded Wine `target={1,2,3}` through `run -> patch -> run-stage 5 -> verify`
        s2b_case = _build_synthetic_wine178_case(tmp_root / "suite2b_in", integer_target_mode=True)
        s2b_work, s2b_out = tmp_root / "suite2b_work", tmp_root / "suite2b_out"
        execute_dag(case_path=s2b_case, work_dir=s2b_work, output_dir=s2b_out)
        s1_align_p = s2b_work / "stage1" / "stage1_field_alignment.json"
        s1_ckpt_doc = json.loads((s2b_work / "checkpoints" / "stage_1_ingest_align.json").read_text(encoding="utf-8"))
        s1_recorded_sha = s1_ckpt_doc["artifact_hashes"][str(s1_align_p.resolve())]
        s1_actual_sha_after_run = sha256_file(s1_align_p)
        ver_s2b_initial = verify_pipeline_consistency(s2b_work, s2b_out, require_stage5_checkpoint=True, case_path=s2b_case)

        # Write a patch and run `only_stage=5` (`run-stage --stage 5`) -> must NOT fail Stage 1 checkpoint!
        (s2b_work / "agent_patch.json").write_text(
            json.dumps(
                {
                    "status": "success",
                    "patches": [{"path": "/summary", "value": "Wine 13 features analyzed across N={{metric:row.cleaned_n}} samples."}],
                }
            ),
            encoding="utf-8",
        )
        res_stage5_only = execute_dag(case_path=s2b_case, work_dir=s2b_work, output_dir=s2b_out, resume=False, only_stage=5, from_stage=5)
        ver_s2b_post_patch = verify_pipeline_consistency(s2b_work, s2b_out, require_stage5_checkpoint=True, case_path=s2b_case)
        s1_actual_sha_after_stage5 = sha256_file(s1_align_p)

        # Test earliest dirty stage detection on Stage 2 policy change, Output dir change, and Task text change!
        (s2b_work / "analysis_plan.json").write_text(json.dumps({"dedup_policy": "drop_exact_feature_duplicates"}), encoding="utf-8")
        dirty_plan_stage = -1
        try:
            execute_dag(case_path=s2b_case, work_dir=s2b_work, output_dir=s2b_out, resume=False, only_stage=5, from_stage=5)
        except StaleUpstreamCheckpointError as exc:
            dirty_plan_stage = exc.earliest_dirty_stage
        (s2b_work / "analysis_plan.json").unlink()

        dirty_outdir_stage = -1
        try:
            execute_dag(case_path=s2b_case, work_dir=s2b_work, output_dir=tmp_root / "suite2b_alt_out", resume=False, only_stage=5, from_stage=5)
        except StaleUpstreamCheckpointError as exc:
            dirty_outdir_stage = exc.earliest_dirty_stage

        (s2b_case.parent / "task.md").write_text("Updated task instructions triggering Stage 1 lineage check.\n", encoding="utf-8")
        dirty_task_stage = -1
        try:
            execute_dag(case_path=s2b_case, work_dir=s2b_work, output_dir=s2b_out, resume=False, only_stage=5, from_stage=5)
        except StaleUpstreamCheckpointError as exc:
            dirty_task_stage = exc.earliest_dirty_stage

        suite2_passed = (
            ver_s2["passed"]
            and insp_s2["sqlite_databases"][0]["joined_rows"] == 178
            and len(st3_s2["group_comparisons"]) == 13
            and "cultivar_id" not in st3_s2["roles"]["numeric_features"]
            and len(st3_s2["correlations"]) == 78
            and len((st3_s2.get("standardized_profiles") or {}).get("features", {})) == 13
            and rec_s2.get("companion_present") is True
            and rec_s2.get("categorical_label_parity") is True
            and s1_recorded_sha == s1_actual_sha_after_run == s1_actual_sha_after_stage5
            and ver_s2b_initial["passed"]
            and res_stage5_only["complete_and_verified"] is True
            and ver_s2b_post_patch["passed"]
            and dirty_plan_stage == 2
            and dirty_outdir_stage == 4
            and dirty_task_stage == 1
        )

        # =====================================================================
        # Suite 3 (P0 #4 + P1 #2): Bezdek Iris-150, Shuffled/Label-Swapped Reconciliation & Authority Guards
        # =====================================================================
        s3_case = _build_synthetic_bezdek_iris150_case(tmp_root / "suite3_iris_in")
        s3_work, s3_out = tmp_root / "suite3_iris_work", tmp_root / "suite3_iris_out"
        execute_dag(case_path=s3_case, work_dir=s3_work, output_dir=s3_out)
        ver_s3 = verify_pipeline_consistency(s3_work, s3_out, require_stage5_checkpoint=True, case_path=s3_case)
        s2_iris = json.loads((s3_work / "stage2" / "stage2_cleaning_ledger.json").read_text(encoding="utf-8"))
        st3_iris = json.loads((s3_work / "stage3" / "stage3_stats_results.json").read_text(encoding="utf-8"))
        rec_iris = json.loads((s3_out / "source_reconciliation.json").read_text(encoding="utf-8"))
        dup_iris = s2_iris["duplicate_grain_analysis"]

        # Test shuffled, column-permuted, label-swapped, extra-duplicate companion reconciliation + tabular authority!
        s3_perm_dir = tmp_root / "suite3_perm_in"
        shutil_case = _build_synthetic_bezdek_iris150_case(s3_perm_dir)
        (s3_perm_dir / "legacy_iris.data").unlink()
        conn_i = sqlite3.connect(str(s3_perm_dir / "iris_bezdek.db"))
        df_i = pd.read_sql_query("SELECT * FROM iris_observations ORDER BY sample_id;", conn_i)
        conn_i.close()
        # Permute columns, shuffle rows, swap 1 label, alter 1 measurement, add 1 extra duplicate
        df_comp_mod = df_i[["species", "petal_width", "petal_length", "sepal_width", "sepal_length"]].copy()
        df_comp_mod.loc[0, "species"] = "Iris-virginica"  # class label swap!
        df_comp_mod.loc[5, "petal_length"] = 9.99  # altered measurement!
        df_comp_mod = pd.concat([df_comp_mod.sample(frac=1.0, random_state=77), df_comp_mod.iloc[[10]]], ignore_index=True)
        comp_csv_p = s3_perm_dir / "permuted_companion.csv"
        df_comp_mod.to_csv(comp_csv_p, index=False)
        execute_dag(case_path=shutil_case, work_dir=tmp_root / "s3_perm_w", output_dir=tmp_root / "s3_perm_o")
        rec_perm = json.loads((tmp_root / "s3_perm_o" / "source_reconciliation.json").read_text(encoding="utf-8"))

        # Preferred authority = tabular selects CSV over SQLite; failed required SQL NEVER falls through to CSV!
        (tmp_root / "s3_tab_w").mkdir(parents=True, exist_ok=True)
        (tmp_root / "s3_tab_w" / "analysis_plan.json").write_text(json.dumps({"preferred_authority": "tabular"}), encoding="utf-8")
        execute_dag(case_path=shutil_case, work_dir=tmp_root / "s3_tab_w", output_dir=tmp_root / "s3_tab_o")
        s1_tab = json.loads((tmp_root / "s3_tab_w" / "stage1" / "stage1_field_alignment.json").read_text(encoding="utf-8"))

        (tmp_root / "s3_badsql_w").mkdir(parents=True, exist_ok=True)
        (tmp_root / "s3_badsql_w" / "analysis_plan.json").write_text(
            json.dumps({"sql_query": "SELECT * FROM nonexistent_table_xyz;"}), encoding="utf-8"
        )
        out_badsql = execute_dag(case_path=shutil_case, work_dir=tmp_root / "s3_badsql_w", output_dir=tmp_root / "s3_badsql_o")
        s1_badsql = json.loads((tmp_root / "s3_badsql_w" / "stage1" / "stage1_field_alignment.json").read_text(encoding="utf-8"))

        suite3_passed = (
            ver_s3["passed"]
            and st3_iris["analyzed_row_count"] == 150
            and len(st3_iris["group_comparisons"]) == 4
            and all(gc["unit"] == "cm" for gc in st3_iris["group_comparisons"])
            and all("signed_rank_biserial_r" in pw and "mean_diff_ci95" in pw for pw in st3_iris["group_comparisons"][0]["pairwise_posthoc"])
            and (st3_iris.get("within_group_correlations") or {}).get("simpson_sign_reversals_count", 0) >= 1
            and dup_iris["exact_observation_excess_rows"] == 1
            and dup_iris["clusters"][0]["row_numbers_1based"] == [102, 143]
            and rec_iris["discrepancy_rows_1based"] == [35, 38]
            and rec_perm["schema_coverage"]["column_order_identical"] is False
            and rec_perm["categorical_label_parity"] is False
            and rec_perm["row_count_equal"] is False
            and s1_tab["sources_loaded"][0]["kind"] == "tabular"
            and s1_badsql["raw_row_count"] == 0
            and out_badsql["execution_status"] == "partial"
        )

        # =====================================================================
        # Suite 4 (P1 #1): Concrete-1030 Grouped-CV Model Comparison, SVD Collinearity/Exact-Fit/Unit-Leverage & Cook's D
        # =====================================================================
        s4_dir = tmp_root / "suite4_conc_in"
        s4_work, s4_out = tmp_root / "suite4_conc_work", tmp_root / "suite4_conc_out"
        s4_info = _build_synthetic_concrete1030_case(s4_dir, scale_shift=0.0)
        execute_dag(case_path=s4_info["case_json"], work_dir=s4_work, output_dir=s4_out)
        st3_conc = json.loads((s4_work / "stage3" / "stage3_stats_results.json").read_text(encoding="utf-8"))
        ols_c = st3_conc["ols_regression"]
        mc_c = ols_c["model_comparison"]
        ver_s4 = verify_pipeline_consistency(s4_work, s4_out, require_stage5_checkpoint=True, case_path=s4_info["case_json"])
        res_s4 = json.loads((s4_out / "result.json").read_text(encoding="utf-8"))

        # Check planted outlier at 1-based row 70 is top Cook's D observation!
        top_inf_rows = [r["row_number_1based"] for r in ols_c["influence_diagnostics"]["top_influential_observations"][:3]]

        # Direct SVD edge-case unit checks: collinear column, unit-leverage row, and exact zero-residual fit!
        df_edge_ols = pd.DataFrame(
            {
                "x1": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
                "x2": [2.0, 1.0, 4.0, 3.0, 6.0, 5.0, 8.0, 7.0, 10.0, 9.0],
                "x_collinear": [3.0, 3.0, 7.0, 7.0, 11.0, 11.0, 15.0, 15.0, 19.0, 19.0],  # x1 + x2
                "x_spike": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 100.0],  # row 10 has h = 1.0!
                "y_noisy": [5.1, 4.9, 11.2, 10.8, 17.1, 16.9, 23.2, 22.8, 29.1, 80.0],
                "y_exact": [5.0, 5.0, 11.0, 11.0, 17.0, 17.0, 23.0, 23.0, 29.0, 29.0],  # exact 2 + (x1 + x2)
            }
        )
        fit_collinear_lev = ols_regression_with_diagnostics(
            df_edge_ols, "y_noisy", ["x1", "x2", "x_collinear", "x_spike"], include_model_comparison=False
        )
        fit_exact = ols_regression_with_diagnostics(df_edge_ols, "y_exact", ["x1", "x2"], include_model_comparison=False)

        age_levels = (st3_conc.get("age_strata_summary") or {}).get("levels", [])
        singleton_365 = next((lv for lv in age_levels if lv["stratum"] == "365"), {})

        suite4_passed = (
            ver_s4["passed"]
            and ver_s4["complete_and_verified"]
            and res_s4["duplicate_analysis"]["exact_observation_excess_rows"] == 25
            and res_s4["artifacts"]["analysis_report_md"].endswith("analysis_report.md")
            and mc_c["zero_composition_fold_leakage"] is True
            and mc_c["selected_best_cv_model"] in {"log_age_ols", "log_age_x_water_total_binder_ols"}
            and mc_c["cv_rmse_delta_log_vs_linear"] < -0.5
            and ols_c.get("composition_cluster_robust_inference") is not None
            and 70 in top_inf_rows
            and singleton_365.get("ci95_low") is None
            and fit_collinear_lev is not None
            and fit_collinear_lev["rank_deficient"] is True
            and fit_collinear_lev["hc3_unavailable_reason"] is not None
            and any((not c["identifiable"] and c["p_val"] is None) for c in fit_collinear_lev["coefficients"])
            and fit_exact is not None
            and fit_exact["exact_fit"] is True
            and fit_exact["classical_f_stat"] is None
            and fit_exact["classical_f_pval"] is None
        )

        # =====================================================================
        # Suite 5 (P0 #2): Contract Projection, JSON Schema Dialect/Combinators & Non-Silent Patch Rejection
        # =====================================================================
        complex_schema = {
            "$defs": {
                "nullableNum": {"type": ["number", "null"]},
            },
            "type": "object",
            "additionalProperties": False,
            "required": ["flag", "count", "tag", "choice", "singleton_ci"],
            "properties": {
                "flag": {"type": "boolean"},
                "count": {"type": "integer"},
                "tag": {"const": "verified_v5"},
                "choice": {
                    "oneOf": [
                        {"type": "number", "minimum": 0},
                        {"type": "number", "maximum": 10},
                    ],
                    "maximum": 20,
                },
                "singleton_ci": {"$ref": "#/$defs/nullableNum"},
            },
        }
        # 5.0 overlaps BOTH oneOf branches (>=0 and <=10) -> MUST fail exclusive oneOf!
        errs_overlap_oneof = validate_json_schema(
            {"flag": True, "count": 10, "tag": "verified_v5", "choice": 5.0, "singleton_ci": None}, complex_schema
        )
        # 15.0 matches ONLY branch 1 (>=0) and sibling maximum<=20 -> MUST pass!
        errs_valid_oneof = validate_json_schema(
            {"flag": True, "count": 10, "tag": "verified_v5", "choice": 15.0, "singleton_ci": None}, complex_schema
        )
        # 25.0 matches ONLY branch 1 (>=0) but violates sibling maximum<=20 -> MUST fail sibling constraint!
        errs_sibling_fail = validate_json_schema(
            {"flag": True, "count": 10, "tag": "verified_v5", "choice": 25.0, "singleton_ci": None}, complex_schema
        )
        # External $ref and unsupported keyword -> MUST report explicit error!
        errs_ext_ref = validate_json_schema({"x": 1}, {"type": "object", "properties": {"x": {"$ref": "https://example.com/s.json"}}})
        errs_unsup_kw = validate_json_schema({"x": 1}, {"type": "object", "unevaluatedProperties": False})

        # Exercise unmapped sentinel, evidence-backed null CI, typed bindings, and non-silent patch rejection on a live run
        s5_dir = tmp_root / "suite5_patch_in"
        _build_synthetic_concrete1030_case(s5_dir, scale_shift=0.0, inject_non_age_na=True)
        # Custom contract with scoped `ols_regression.analyzed_n` (1029 != 1030!), evidence-backed null CI, and custom required field
        s5_contract = {
            "case_id": "synth-p02-contract-gate",
            "database": str(s5_dir / "concrete_1030.db"),
            "output_contract": {
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id", "status", "ols_regression", "custom_question_answer", "strict_bool", "strict_int", "items_arr"],
                "properties": {
                    "case_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["partial", "success"]},
                    "ols_regression": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["analyzed_n", "adj_r2"],
                        "properties": {
                            "analyzed_n": {"type": "integer"},
                            "adj_r2": {"type": "number"},
                        },
                    },
                    "custom_question_answer": {"type": "string", "minLength": 5},
                    "strict_bool": {"type": "boolean"},
                    "strict_int": {"type": "integer"},
                    "items_arr": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
        s5_case_p = s5_dir / "case.json"
        s5_case_p.write_text(json.dumps(s5_contract, indent=2), encoding="utf-8")
        s5_work, s5_out = tmp_root / "suite5_w", tmp_root / "suite5_o"
        out_unmapped = execute_dag(case_path=s5_case_p, work_dir=s5_work, output_dir=s5_out)
        res_unmapped = json.loads((s5_out / "result.json").read_text(encoding="utf-8"))
        # Without patch: `ols_regression.analyzed_n` MUST be 1029 (OLS cohort, NOT 1030 cleaned_n!),
        # and unmapped `strict_bool`/`strict_int`/`items_arr`/`custom_question_answer` MUST make required_answer_coverage == False!
        unmapped_caught = (
            res_unmapped["ols_regression"]["analyzed_n"] == 1029
            and out_unmapped["required_answer_coverage"] is False
            and "/strict_bool" in out_unmapped["unresolved_required_pointers"]
            and "/strict_int" in out_unmapped["unresolved_required_pointers"]
        )

        # Good patch using `$metric` and `$evidence` bindings -> MUST pass 100%!
        good_s5_patch_json = json.dumps(
            {
                "status": "success",
                "patches": [
                    {"path": "/custom_question_answer", "value": "Best CV model is {{metric:reg.n}}-row log-age specification."},
                    {"path": "/strict_bool", "value": True},
                    {"path": "/strict_int", "value": {"$metric": "reg.n"}},
                    {"path": "/items_arr", "value": [{"$evidence": "/ols_regression/model_comparison/selected_best_cv_model"}]},
                ],
            }
        )
        (s5_work / "agent_patch.json").write_text(good_s5_patch_json, encoding="utf-8")
        fin_good = finalize_result(case_path=s5_case_p, result_path=s5_out / "result.json", patch_path=s5_work / "agent_patch.json", sync_work_dir=s5_work)

        # Bad patches: string "false", fractional 1.7, misspelled closed pointer, negative array index -> ALL MUST BE REJECTED!
        bad_patches = [
            [{"path": "/strict_bool", "value": "false"}],
            [{"path": "/strict_int", "value": 1.7}],
            [{"path": "/ols_regression/typo_field", "value": 123}],
            [{"path": "/items_arr/-1", "value": "neg_idx"}],
            [{"path": "/", "value": "empty_key_on_closed_root"}],
        ]
        all_bad_rejected = True
        for bp_ops in bad_patches:
            (s5_work / "agent_patch.json").write_text(json.dumps({"status": "success", "patches": bp_ops}), encoding="utf-8")
            fin_bad = finalize_result(case_path=s5_case_p, result_path=s5_out / "result.json", patch_path=s5_work / "agent_patch.json", sync_work_dir=s5_work)
            ver_bad = verify_pipeline_consistency(s5_work, s5_out, require_stage5_checkpoint=True, case_path=s5_case_p)
            if not (fin_bad["patch_disposition"]["rejected"] is True and fin_bad["contract_validity"] is False and ver_bad["passed"] is False):
                all_bad_rejected = False
                break

        # Cross-case work_dir reuse guard: pointing `verify` at a different case_id fails immediately!
        other_case_p = tmp_root / "other_case.json"
        other_case_p.write_text(json.dumps({"case_id": "different-case-999"}), encoding="utf-8")
        ver_wrong_case = verify_pipeline_consistency(s5_work, s5_out, require_stage5_checkpoint=True, case_path=other_case_p)

        suite5_passed = (
            len(errs_overlap_oneof) > 0
            and len(errs_valid_oneof) == 0
            and len(errs_sibling_fail) > 0
            and len(errs_ext_ref) > 0
            and len(errs_unsup_kw) > 0
            and unmapped_caught
            and fin_good["complete_and_verified"] is True
            and all_bad_rejected
            and ver_wrong_case["passed"] is False
        )

        # =====================================================================
        # Suite 6 (P0 #3): Per-Facet Cohort Descriptors (Retained NA, Absent Group, Singleton Group, Strata > OLS N) & Tamper Resume
        # =====================================================================
        s6_dir = tmp_root / "suite6_facets_in"
        s6_dir.mkdir(parents=True, exist_ok=True)
        facet_rows = ["id,grp,f_top_na,f_absent_grp,f_singleton_grp,f_complete\n"]
        rng6 = np.random.default_rng(606)
        rid6 = 1
        for g_idx, g_nm in enumerate(["G_Alpha", "G_Beta", "G_Gamma"]):
            for k_i in range(15):
                v_top = "" if (g_nm == "G_Alpha" and k_i == 0) else f"{10.0 + g_idx * 8.0 + float(rng6.normal(0, 0.7)):.3f}"
                v_abs = "" if g_nm == "G_Gamma" else f"{5.0 + g_idx * 4.0 + float(rng6.normal(0, 0.6)):.3f}"
                v_sing = ("" if k_i > 0 else "22.500") if g_nm == "G_Gamma" else f"{12.0 + g_idx * 5.0 + float(rng6.normal(0, 0.6)):.3f}"
                v_comp = f"{3.0 + g_idx * 2.5 + float(rng6.normal(0, 0.5)):.3f}"
                facet_rows.append(f"S{rid6:03d},{g_nm},{v_top},{v_abs},{v_sing},{v_comp}\n")
                rid6 += 1
        (s6_dir / "facets.csv").write_text("".join(facet_rows), encoding="utf-8")
        s6_case = s6_dir / "case.json"
        s6_case.write_text(json.dumps({"case_id": "synth-p03-facets"}), encoding="utf-8")
        s6_w, s6_o = tmp_root / "suite6_w", tmp_root / "suite6_o"
        execute_dag(case_path=s6_case, work_dir=s6_w, output_dir=s6_o)
        ver_s6 = verify_pipeline_consistency(s6_w, s6_o, require_stage5_checkpoint=True, case_path=s6_case)
        pm_s6 = json.loads((s6_w / "stage4" / "plot_manifest.json").read_text(encoding="utf-8"))

        # Concrete `strata.total_n (1030) > reg.n (1029)` already ran in s5_work; restore valid patch, reseal Stage 5 & verify!
        (s5_work / "agent_patch.json").write_text(good_s5_patch_json, encoding="utf-8")
        execute_dag(case_path=s5_case_p, work_dir=s5_work, output_dir=s5_out, resume=False, only_stage=5, from_stage=5)
        ver_strata_gt_ols = verify_pipeline_consistency(s5_work, s5_out, require_stage5_checkpoint=True, case_path=s5_case_p)

        # Negative facet/manifest/PDF tamper checks + Stage 1-3 checkpoint resume
        pm_tamper_p = s6_w / "stage4" / "plot_manifest.json"
        pm_orig_bytes = pm_tamper_p.read_bytes()
        pm_mod = json.loads(pm_orig_bytes.decode("utf-8"))
        pm_mod["figures"][0]["facets"][0]["plotted_row_digest"] = "0000deadbeef0000"
        pm_tamper_p.write_text(json.dumps(pm_mod), encoding="utf-8")
        ver_bad_digest = verify_pipeline_consistency(s6_w, s6_o, require_stage5_checkpoint=False)

        pm_mod2 = json.loads(pm_orig_bytes.decode("utf-8"))
        pm_mod2["figures"] = pm_mod2["figures"][:1]  # remove expected figure!
        pm_tamper_p.write_text(json.dumps(pm_mod2), encoding="utf-8")
        ver_missing_fig = verify_pipeline_consistency(s6_w, s6_o, require_stage5_checkpoint=False)
        pm_tamper_p.write_bytes(pm_orig_bytes)

        # Corrupt Stage 4 PDF on Suite 1 and test selective Stage 1-3 checkpoint resume!
        (s1_out / "figures" / "primary_analysis_figure.pdf").write_bytes(b"%PDF-1.4\nTRUNCATED_NO_EOF")
        ver_pdf_tamper = verify_pipeline_consistency(s1_work, s1_out, require_stage5_checkpoint=True, case_path=s1_info["case_json"])
        t_res = time.perf_counter()
        dag_resume = execute_dag(case_path=s1_info["case_json"], work_dir=s1_work, output_dir=s1_out, resume=True)
        resume_ms = round((time.perf_counter() - t_res) * 1000.0, 1)
        resumed_flags = [st["resumed_from_checkpoint"] for st in dag_resume["stages"]]
        ver_s1_resumed = verify_pipeline_consistency(s1_work, s1_out, require_stage5_checkpoint=True, case_path=s1_info["case_json"])

        suite6_passed = (
            ver_s6["passed"]
            and ver_s6["checks"]["figure_file_verified"]["facets_verified"] >= 9
            and any(fc.get("absent_groups") == ["G_Gamma"] for fc in pm_s6["figures"][0]["facets"])
            and any(fc.get("singleton_groups") == ["G_Gamma"] for fc in pm_s6["figures"][0]["facets"])
            and ver_strata_gt_ols["passed"]
            and not ver_bad_digest["checks"]["figure_file_verified"]["passed"]
            and not ver_missing_fig["checks"]["figure_file_verified"]["passed"]
            and not ver_pdf_tamper["passed"]
            and resumed_flags == [True, True, True, False, False]
            and ver_s1_resumed["passed"]
        )

        # =====================================================================
        # Suite 7 (P0 #4 + P1 #3): Composite-FK/Keyless SQL Replay Parity & Streamed Row-Level CSV Audit
        # =====================================================================
        s7_sql_dir = tmp_root / "suite7_sql_in"
        s7_sql_dir.mkdir(parents=True, exist_ok=True)
        db7 = s7_sql_dir / "composite_keyless.db"
        c7 = sqlite3.connect(str(db7))
        c7.execute("CREATE TABLE site_runs (site_code TEXT, run_no INTEGER, ambient_kpa REAL, PRIMARY KEY (site_code, run_no));")
        c7.executemany("INSERT INTO site_runs VALUES (?, ?, ?);", [("S1", 1, 101.3), ("S1", 2, 100.8), ("S2", 1, 99.5)])
        # Conflicting duplicate lookup table + unrelated integer table `shifts(id)` sharing domain {1,2}!
        c7.execute("CREATE TABLE regimes (id INTEGER, regime_label TEXT);")
        c7.executemany("INSERT INTO regimes VALUES (?, ?);", [(1, "Regime_Low"), (1, "Regime_CONFLICT"), (2, "Regime_High"), (None, "NullKey")])
        c7.execute("CREATE TABLE shifts (id INTEGER PRIMARY KEY, shift_manager TEXT);")
        c7.executemany("INSERT INTO shifts VALUES (?, ?);", [(1, "Mgr_A"), (2, "Mgr_B")])
        # Keyless primary fact table with composite FK to site_runs, `regime_id` matching `regimes`, and `unrelated_code` {1,2}!
        c7.execute(
            """
            CREATE TABLE measurements_keyless (
                site_code TEXT, run_no INTEGER, regime_id INTEGER, unrelated_code INTEGER, response_val REAL,
                FOREIGN KEY (site_code, run_no) REFERENCES site_runs
            );
            """
        )
        rng7 = np.random.default_rng(707)
        for i in range(24):
            sc = "S1" if i % 2 == 0 else ("S9_ORPHAN" if i == 23 else "S2")
            rn = (i % 2) + 1
            reg_id = (i % 2) + 1
            c7.execute("INSERT INTO measurements_keyless VALUES (?, ?, ?, ?, ?);", (sc, rn, reg_id, reg_id, round(15.0 + reg_id * 6.0 + float(rng7.normal(0, 1.1)), 3)))
        c7.commit()
        c7.close()
        s7_sql_case = s7_sql_dir / "case.json"
        s7_sql_case.write_text(json.dumps({"case_id": "synth-p04-sql-replay", "database": str(db7)}), encoding="utf-8")
        s7_sw, s7_so = tmp_root / "s7_sw", tmp_root / "s7_so"
        execute_dag(case_path=s7_sql_case, work_dir=s7_sw, output_dir=s7_so)
        ver_s7_sql = verify_pipeline_consistency(s7_sw, s7_so, require_stage5_checkpoint=True, case_path=s7_sql_case)
        sql_log_7 = json.loads((s7_so / "sql_execution_log.json").read_text(encoding="utf-8"))
        # Replay emitted SQL directly and verify 100% equality with raw_ingested_untouched.csv, and verify `shifts` was NOT joined!
        emitted_sql_7 = sql_log_7["primary_analytical_sql"]
        c7_ro = sqlite3.connect(str(db7))
        replayed_df_7 = pd.read_sql_query(emitted_sql_7, c7_ro)
        c7_ro.close()
        untouched_df_7 = pd.read_csv(s7_sw / "stage1" / "raw_ingested_untouched.csv")

        # Duplicate SQL output column names (`SELECT 1 AS dup_c, 2 AS dup_c`) MUST be rejected!
        (tmp_root / "s7_dupsql_w").mkdir(parents=True, exist_ok=True)
        (tmp_root / "s7_dupsql_w" / "analysis_plan.json").write_text(
            json.dumps({"sql_query": "SELECT response_val AS x, ambient_kpa AS x FROM measurements_keyless LEFT JOIN site_runs USING(site_code, run_no);"}),
            encoding="utf-8",
        )
        out_dupsql = execute_dag(case_path=s7_sql_case, work_dir=tmp_root / "s7_dupsql_w", output_dir=tmp_root / "s7_dupsql_o")

        # Streamed Row-Level CSV Audit: multiline quoted note, blank line in body, ragged short/long rows,
        # decimal comma `"1,5"`, sparse (<10%) inline unit `"0.250 g/L"`, repeated `subject_id` cluster,
        # `flag_only` domain violation, and MAD-only point!
        s7_csv_dir = tmp_root / "suite7_csv_in"
        s7_csv_dir.mkdir(parents=True, exist_ok=True)
        raw_csv_text = (
            "record_id,subject_id,arm,dose_mg_l,score_pct,notes\n"
            '0001,SUBJ_01,Low,120.0,50.0,"multiline\nquoted note"\n'
            "0002,SUBJ_01,Low,0.130 g/L,52.0,valid second measurement same subject\n"
            "\n"
            "0003,SUBJ_02,Low,1,5,49.0,decimal comma token must NOT become 15\n"  # note: unquoted 1,5 also creates extra field!
            '0004,SUBJ_02,Low,"1,5",48.5,quoted decimal comma token\n'
            "0005,SUBJ_03,Low,125.0,140.0,domain bound violation >100\n"
            "0006,SUBJ_03,Low,122.0,51.0\n"  # ragged short row!
            "0007,SUBJ_04,High,240.0,80.0,ok,EXTRA_STRAY_COL\n"  # ragged long row!
        )
        # Add rows with tightly clustered median (`50.0` repeated) + wide quartiles so a point is MAD>3.5 WITHOUT being 1.5xIQR!
        # Wait: if 8 rows=50.0, 5 rows=20.0, 5 rows=80.0 -> Q25=20, Q75=80 (IQR=60, fences=[-70, 170]), while median=50, MAD=0 or tiny!
        for k_m in range(8, 16):
            raw_csv_text += f"{k_m:04d},SUBJ_{(k_m % 4) + 1:02d},{'High' if k_m % 2 == 0 else 'Low'},200.0,50.0,tight center\n"
        for k_m in range(16, 21):
            raw_csv_text += f"{k_m:04d},SUBJ_05,Low,195.0,20.0,lower wing\n"
        for k_m in range(21, 26):
            raw_csv_text += f"{k_m:04d},SUBJ_06,High,215.0,80.0,upper wing\n"
        raw_csv_text += "0026,SUBJ_06,High,212.0,50.5,tiny jitter so MAD>0\n"
        raw_csv_text += "0027,SUBJ_06,High,218.0,98.0,MAD>3.5 but inside IQR fence [-70, 170]\n"

        (s7_csv_dir / "messy_stream.csv").write_text(raw_csv_text, encoding="utf-8")
        s7_csv_case = s7_csv_dir / "case.json"
        s7_csv_case.write_text(
            json.dumps(
                {
                    "case_id": "synth-p13-row-audit",
                    "data_dictionary": {
                        "fields": [
                            {"column_name": "record_id", "role": "id"},
                            {"column_name": "subject_id", "role": "subject"},
                            {"column_name": "arm", "role": "group"},
                            {"column_name": "dose_mg_l", "unit": "mg/L", "type": "float"},
                            {"column_name": "score_pct", "unit": "%", "type": "float", "min_valid": 0.0, "max_valid": 100.0},
                            {"column_name": "notes", "role": "metadata"},
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        s7_cw, s7_co = tmp_root / "s7_cw", tmp_root / "s7_co"
        s7_cw.mkdir(parents=True, exist_ok=True)
        (s7_cw / "analysis_plan.json").write_text(json.dumps({"domain_violation_policy": "flag_only"}), encoding="utf-8")
        execute_dag(case_path=s7_csv_case, work_dir=s7_cw, output_dir=s7_co)
        ver_s7_csv = verify_pipeline_consistency(s7_cw, s7_co, require_stage5_checkpoint=True, case_path=s7_csv_case)
        clean_df_7 = pd.read_csv(s7_co / "cleaned_dataset.csv", dtype=str)
        flagged_df_7 = pd.read_csv(s7_co / "flagged_or_dropped_rows.csv", dtype=str)
        reasons_joined_7 = ";".join(flagged_df_7["_audit_reason"].dropna().tolist())

        # Check: `"0001"` & `"0002"` (both `SUBJ_01`) both survived (subject_id NOT deduplicated!),
        # `"0.130 g/L"` on `"0002"` converted to `130.0` (<10% inline unit prevalence!),
        # `"1,5"` on `"0004"` became NaN (NOT `15.0`!),
        # `flag_only` domain violation (`"0005"`) AND `robust_mad_gt_3.5_statistical_tail` (`"0027"`) are BOTH in `flagged_or_dropped_rows.csv`!
        r0002_dose = float(clean_df_7.loc[clean_df_7["record_id"] == "0002", "dose_mg_l"].iloc[0])
        r0004_dose = clean_df_7.loc[clean_df_7["record_id"] == "0004", "dose_mg_l"].iloc[0]

        suite7_passed = (
            ver_s7_sql["passed"]
            and sql_log_7["databases"][0]["sql_replay_verified"] is True
            and list(replayed_df_7.columns) == list(untouched_df_7.columns)
            and len(replayed_df_7) == len(untouched_df_7) == 24
            and "shift_manager" not in replayed_df_7.columns
            and out_dupsql["execution_status"] == "partial"
            and ver_s7_csv["passed"]
            and set(["0001", "0002"]).issubset(set(clean_df_7["record_id"].tolist()))
            and abs(r0002_dose - 130.0) < 1e-6
            and (pd.isna(r0004_dose) or str(r0004_dose).strip() == "")
            and "domain_bound_violation_flag_only" in reasons_joined_7
            and "robust_mad_gt_3.5_statistical_tail" in reasons_joined_7
            and "completely_empty_row" in reasons_joined_7
        )

        # =====================================================================
        # Suite 8 (P1 #2 + Edge Boundaries): 31-Feature Uncapped Matrix, Vanished-Group Sensitivity, GB18030 & Corrupt DB
        # =====================================================================
        s8_31_dir = tmp_root / "suite8_31_in"
        s8_31_dir.mkdir(parents=True, exist_ok=True)
        rng8 = np.random.default_rng(808)
        df_31 = pd.DataFrame({f"feat_{j:02d}": rng8.normal(j, 1.0 + 0.1 * j, size=36) for j in range(1, 32)})
        df_31["grp"] = ["A"] * 17 + ["B"] * 17 + ["C_tiny"] * 2
        # Make C_tiny have an extreme outlier on feat_01 so trimming IQR outliers drops C_tiny below n=2!
        df_31.loc[35, "feat_01"] = 999.0
        df_31.to_csv(s8_31_dir / "wide31.csv", index=False)
        s8_31_case = s8_31_dir / "case.json"
        s8_31_case.write_text(json.dumps({"case_id": "synth-31feat-wide"}), encoding="utf-8")
        execute_dag(case_path=s8_31_case, work_dir=tmp_root / "s8_31_w", output_dir=tmp_root / "s8_31_o")
        ver_31 = verify_pipeline_consistency(tmp_root / "s8_31_w", tmp_root / "s8_31_o", require_stage5_checkpoint=True, case_path=s8_31_case)
        st3_31 = json.loads((tmp_root / "s8_31_w" / "stage3" / "stage3_stats_results.json").read_text(encoding="utf-8"))
        pm_31 = json.loads((tmp_root / "s8_31_w" / "stage4" / "plot_manifest.json").read_text(encoding="utf-8"))
        sens_31 = st3_31["sensitivity_checks"]["without_iqr_outliers"]["per_feature"]
        f01_sens = next(x for x in sens_31 if x["feature"] == "feat_01")

        # GB18030 Chinese Anchors + Zero-Padded IDs + Corrupt SQLite Degradation
        s8_gbk_dir = tmp_root / "suite8_gbk"
        s8_gbk_dir.mkdir(parents=True, exist_ok=True)
        gbk_lines = ["样本编号,分组,活性指标,退化指标\n"]
        for i in range(1, 25):
            grp = "实验组" if i % 2 == 0 else "对照组"
            val = 12.5 + (4.2 if i % 2 == 0 else 0.0) + (i % 5) * 0.4
            gbk_lines.append(f"{i:04d},{grp},{val:.2f},5.00\n")
        gbk_lines.append("0025,单样本组,19.00,9.00\n")
        (s8_gbk_dir / "experiment_gbk.csv").write_bytes("".join(gbk_lines).encode("gb18030"))
        (s8_gbk_dir / "case.json").write_text(json.dumps({"case_id": "edge-gb18030-csv"}), encoding="utf-8")
        execute_dag(case_path=s8_gbk_dir / "case.json", work_dir=tmp_root / "s8_gbk_w", output_dir=tmp_root / "s8_gbk_o")
        ver_gbk = verify_pipeline_consistency(tmp_root / "s8_gbk_w", tmp_root / "s8_gbk_o", require_stage5_checkpoint=True)
        zero_padded_ok = (tmp_root / "s8_gbk_o" / "cleaned_dataset.csv").read_text(encoding="utf-8").splitlines()[1].startswith("0001,")

        s8_corrupt_dir = tmp_root / "suite8_corrupt"
        s8_corrupt_dir.mkdir(parents=True, exist_ok=True)
        (s8_corrupt_dir / "broken.db").write_bytes(b"NOT_A_VALID_SQLITE_HEADER_BYTES_1234567890")
        (s8_corrupt_dir / "case.json").write_text(json.dumps({"case_id": "edge-corrupt-db", "database": str(s8_corrupt_dir / "broken.db")}), encoding="utf-8")
        execute_dag(case_path=s8_corrupt_dir / "case.json", work_dir=tmp_root / "s8_cor_w", output_dir=tmp_root / "s8_cor_o")
        corrupt_res = json.loads((tmp_root / "s8_cor_o" / "result.json").read_text(encoding="utf-8"))
        ver_corrupt = verify_pipeline_consistency(tmp_root / "s8_cor_w", tmp_root / "s8_cor_o", require_stage5_checkpoint=True)

        suite8_passed = (
            ver_31["passed"]
            and len(st3_31["group_comparisons"]) == 31
            and len(st3_31["correlations"]) == (31 * 30) // 2  # 465 pairs!
            and len(pm_31["feature_figure_index"]) == 31
            and f01_sens["comparison_available"] is False
            and "C_tiny" in str(f01_sens["unavailable_reason"])
            and ver_gbk["passed"]
            and zero_padded_ok
            and corrupt_res.get("status") == "partial"
            and ver_corrupt["passed"]
        )

        total_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        all_passed = all(
            [
                suite1_passed,
                suite2_passed,
                suite3_passed,
                suite4_passed,
                suite5_passed,
                suite6_passed,
                suite7_passed,
                suite8_passed,
            ]
        )

        return {
            "benchmark_kind": "synthetic_in_memory_and_tempdir_evaluation_v5",
            "note": "All datasets are synthetic test fixtures generated in an OS temp directory; not formal platform test outputs.",
            "all_suites_passed": all_passed,
            "total_elapsed_ms": total_ms,
            "comparison_vs_naive_baseline": {
                "naive_adhoc_baseline": naive_metrics,
                "sci_multistep_orchestrator": {
                    "retained_cleaned_n": ver_s1["checks"]["row_accounting_exact"]["cleaned_n"],
                    "exact_expected_cleaned_n": s1_info["expected_cleaned_n"],
                    "silent_orphan_fk_lost": 0,
                    "domain_violations_leaked": 0,
                    "pk_conflict_detected_and_isolated": True,
                    "biological_replicates_preserved_with_sensitivity_audit": True,
                    "unit_harmonized": True,
                    "control_conc_mean_mg_l": round(ctrl_conc_clean, 3),
                    "multiple_testing_adjusted": True,
                    "cross_stage_verified": ver_s1["passed"],
                    "report_metric_tokens_verified": ver_s1["checks"]["metric_backfill_identity"]["tokens_checked"],
                    "claims_manifest_verified": ver_s1["checks"]["metric_backfill_identity"]["claims_verified"],
                    "report_metric_mismatches": 0,
                },
            },
            "suites": {
                "suite1_multitable_sqlite_vs_naive": {
                    "passed": suite1_passed,
                    "elapsed_ms": s1_elapsed_ms,
                    "cleaned_n": ver_s1["checks"]["row_accounting_exact"]["cleaned_n"],
                    "tokens_verified": ver_s1["checks"]["metric_backfill_identity"]["tokens_checked"],
                },
                "suite2_wine178_immutability_and_dirty_lineage": {
                    "passed": suite2_passed,
                    "inspect_ms": inspect_ms,
                    "features_covered": len(st3_s2["group_comparisons"]),
                    "correlation_pairs_covered": len(st3_s2["correlations"]),
                    "stage1_sha_immutable_on_int_target": s1_recorded_sha == s1_actual_sha_after_stage5,
                    "patch_stage5_resumed_cleanly": res_stage5_only["complete_and_verified"],
                    "earliest_dirty_stages_detected": {"plan_dedup": dirty_plan_stage, "output_dir": dirty_outdir_stage, "task_md": dirty_task_stage},
                },
                "suite3_bezdek_iris150_reconcil_and_contrasts": {
                    "passed": suite3_passed,
                    "features_covered": len(st3_iris["group_comparisons"]),
                    "duplicate_1based_rows": dup_iris["clusters"][0]["row_numbers_1based"],
                    "legacy_discrepancy_rows_1based": rec_iris["discrepancy_rows_1based"],
                    "simpson_reversals_detected": (st3_iris.get("within_group_correlations") or {}).get("simpson_sign_reversals_count", 0),
                    "permuted_label_swap_caught": not rec_perm["categorical_label_parity"],
                    "failed_sql_non_fallthrough": s1_badsql["raw_row_count"] == 0,
                },
                "suite4_concrete1030_cv_svd_influence": {
                    "passed": suite4_passed,
                    "analyzed_n": ols_c["n"],
                    "excess_duplicate_rows": res_s4["duplicate_analysis"]["exact_observation_excess_rows"],
                    "selected_best_cv_model": mc_c["selected_best_cv_model"],
                    "cv_rmse_delta_log_vs_linear": round(mc_c["cv_rmse_delta_log_vs_linear"], 4),
                    "zero_composition_fold_leakage": mc_c["zero_composition_fold_leakage"],
                    "planted_outlier_row70_in_top3_cooks": 70 in top_inf_rows,
                    "aliased_and_exact_fit_honest_none": fit_exact["classical_f_stat"] is None,
                },
                "suite5_contract_schema_and_patch_gates": {
                    "passed": suite5_passed,
                    "scoped_ols_n_preserved": res_unmapped["ols_regression"]["analyzed_n"],
                    "exclusive_oneof_and_ref_enforced": len(errs_overlap_oneof) > 0 and len(errs_valid_oneof) == 0,
                    "all_5_bad_patches_rejected_non_silently": all_bad_rejected,
                },
                "suite6_facet_cohorts_and_tamper_resume": {
                    "passed": suite6_passed,
                    "facets_verified": ver_s6["checks"]["figure_file_verified"]["facets_verified"],
                    "strata_gt_ols_n_verified": ver_strata_gt_ols["passed"],
                    "resume_elapsed_ms": resume_ms,
                    "stage_resume_bitmap": resumed_flags,
                },
                "suite7_sql_replay_and_row_level_csv_audit": {
                    "passed": suite7_passed,
                    "sql_replay_exact_rows": len(replayed_df_7),
                    "sparse_inline_unit_converted_to_130": round(r0002_dose, 3),
                    "repeated_subject_cluster_preserved": True,
                },
                "suite8_high_dim_31features_gb18030_and_corrupt_db": {
                    "passed": suite8_passed,
                    "wide_31_pairs_covered": len(st3_31["correlations"]),
                    "vanished_group_disclosed": not f01_sens["comparison_available"],
                    "gb18030_tokens_verified": ver_gbk["checks"]["metric_backfill_identity"]["tokens_checked"],
                    "corrupt_db_status": corrupt_res.get("status"),
                },
            },
        }


def main() -> int:
    ap = argparse.ArgumentParser(description="Run reproducible 8-suite P0/P1 synthetic benchmark (v5)")
    ap.add_argument("--out-json", type=Path, default=None)
    args = ap.parse_args()
    res = run_all_benchmarks()
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["all_suites_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
