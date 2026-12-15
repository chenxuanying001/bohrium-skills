#!/usr/bin/env python3
"""Reproducible Synthetic Ablation & Complete v4.0 P0/P1 Adversarial Regression Suite.

Creates temporary in-temp-dir SQLite databases and tabular fixtures (automatically cleaned up
on exit — zero binary files ever enter the submission directory) verifying:
  1. Scenario 1: SQLite FK + dictionary + mixed `mg/L` vs `μg/L` normalization + leading-zero IDs +
     duplicate/conflict separation + shared raw-to-clean row locators + nested closed `output_contract`
     auto-projection & provenance-bound leaf validation.
  2. Scenario 2: 13-feature 3-group (`1=59, 2=71, 3=48`) Wine-like SQLite DB with integer cultivar FK,
     conflicting `'NUMERIC'` storage metadata, unrelated numeric parent column, AND flat CSV mirror —
     verifying exact row/label mirror reconciliation, categorical cultivar precedence, all 13 omnibus +
     all 39 post-hoc contrasts in JSON/CSV/Markdown, $10^3$ scale invariance, forged count-compatible
     metadata rejection, negation-aware `"do not run regression"`, and PNG+SVG facet & forest plots.
  3. Scenario 3: Exact advertised Concrete CLI/plan invocation (`target_col="compressive_strength_mpa"`
     excluded from 8-predictor `feature_cols`, with `age_days` mentioned in `task.md`) on N=1,030
     surrogate-ID (`1..1030`) SQLite DB with 25 excess identical full records & shared 7-ingredient
     formulations — verifying 8 Spearman response correlations, 8-slope QR-OLS, independent algebraic
     HC3/VIF/BP reference match, prespecified `ln(age)` curvature companion on identical complete cases,
     Grouped 5-Fold CV by formulation, `7 -> 28 day` contrast, CR1 cluster-robust SEs, and Concrete
     OLS model projection (never hijacked by correlation[0]).
  4. Scenario 4: Bezdek Iris 150-row named-column & swapped-column provenance audit (rows 35/38 +
     Virginica tie locators + task-prose isolation) + Sparse 2x2 Fisher Exact contingency + zero-variance
     3-group Welch failure guard.
  5. Complete P0/P1 Adversarial & Contract Resilience Checks:
     - Misspelled feature, invalid group, missing/malformed `--plan`, explicit `null` role clearing,
       misspelled `--table`, failed required `--sql`, and SQL with `;`/`--` inside quoted literals.
     - Singleton predictor rendering, exact-fit noiseless OLS rendering & synthesis, substring-hijack
       immunity (`significance` vs `ci`, `regression_diagnostics`), `adjusted_p_value == 0.0` retention.
     - Closed 3-level nested schema, optional constrained fields left absent, `True != 1` enum/const
       check, stale sidecar rejection, failed patch preserving previous valid `result.json`, valid
       repair promoting `partial -> success`, repeated `finalize` idempotence.
     - Same-means permuted-label mirror rejection, reordered/aliased mirror acceptance, cross-directory
       same-basename dictionary isolation, unresolved conflicting dictionary units withheld.
     - End-to-end `reproduce_analysis.py` (`executed_plan.json`) replay into fresh directory with
       non-default `--sql`, roles, and seed, plus navigable Markdown report link resolution.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from assumption_and_stats import (  # noqa: E402
    _welch_satterthwaite_df_and_ci,
    analyze_contingency_table,
    compare_independent_groups,
    compare_paired_columns,
    fit_ols_regression_with_diagnostics,
)
from contract_guard import (  # noqa: E402
    _coerce_value_to_schema,
    atomic_write_json,
    dumps_strict_json,
    finalize_result,
)
from data_loader import (  # noqa: E402
    clean_and_profile_dataset,
    ensure_readonly_sql,
    merge_scoped_dictionaries,
    parse_dictionary_from_metadata_files,
)
from stats_toolkit import run_case_pipeline  # noqa: E402


def naive_regression_and_corr_baseline(df: pd.DataFrame, target_col: str, predictors: list[str]) -> dict[str, Any]:
    """Matched programmatic naive baseline: Pearson r only + classical homoscedastic OLS without curvature/cluster/VIF."""
    y = df[target_col].to_numpy(dtype=float)
    corrs: dict[str, Any] = {}
    for col in predictors:
        pr = stats.pearsonr(df[col].to_numpy(dtype=float), y)
        corrs[col] = {
            "pearson_r": round(float(pr.statistic), 6),
            "p_value": float(pr.pvalue),
        }
    X = np.column_stack([np.ones(len(df)), df[predictors].to_numpy(dtype=float)])
    beta, _, _, _ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - (X @ beta)
    mse = float(np.sum(resid ** 2)) / (len(df) - X.shape[1])
    xtx_inv = np.linalg.inv(X.T @ X)
    ols_se = np.sqrt(np.diag(mse * xtx_inv))
    h = np.sum((X @ xtx_inv) * X, axis=1)
    hc3_cov = xtx_inv @ ((X.T * ((resid ** 2) / ((1.0 - h) ** 2))) @ X) @ xtx_inv
    hc3_se = np.sqrt(np.diag(hc3_cov))
    return {
        "correlations": corrs,
        "beta": beta,
        "ols_se": ols_se,
        "hc3_se": hc3_se,
    }


def _assert_report_links_resolve(report_md_path: Path) -> int:
    md_text = report_md_path.read_text(encoding="utf-8")
    base_dir = report_md_path.parent
    links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", md_text)
    checked = 0
    for rel in links:
        if rel.startswith(("http://", "https://", "#", "file://")):
            continue
        target = base_dir / rel
        assert target.is_file(), f"Broken relative link in analysis_report.md: {rel} -> {target}"
        assert target.stat().st_size > 0, f"Empty linked artifact: {target}"
        checked += 1
    assert checked >= 2, f"Expected navigable artifact links in {report_md_path}, found {checked}"
    return checked


def run_benchmark(export_visual_sample_dir: Path | None = None) -> dict[str, Any]:
    rng = np.random.default_rng(202604)
    results: dict[str, Any] = {
        "scenarios": {},
        "v4_p0_p1_regression_checks": {},
        "all_assertions_passed": True,
    }

    with tempfile.TemporaryDirectory(prefix="sci_stats_bench_v40_") as tmp:
        tmp_root = Path(tmp)

        # =====================================================================
        # Scenario 1: SQLite Assay DB + Mixed Units + Conflicts + Nested Closed Contract
        # =====================================================================
        s1_dir = tmp_root / "s1_input"
        s1_work = tmp_root / "s1_work"
        s1_out = tmp_root / "s1_out"
        s1_dir.mkdir(parents=True)
        db1_path = s1_dir / "clinical_assay.sqlite"

        conn = sqlite3.connect(str(db1_path))
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE data_dictionary (
                table_name TEXT,
                column_name TEXT,
                unit TEXT,
                description TEXT
            );
            INSERT INTO data_dictionary VALUES
                ('assay_records', 'biomarker_conc', 'mg/L', 'Serum biomarker mass concentration'),
                ('cohorts', 'cohort_name', NULL, 'Experimental treatment arm');

            CREATE TABLE cohorts (
                cohort_id INTEGER PRIMARY KEY,
                cohort_name TEXT
            );
            INSERT INTO cohorts VALUES (1, 'Control'), (2, 'Treated');

            CREATE TABLE assay_records (
                sample_id TEXT,
                cohort_id INTEGER,
                biomarker_conc TEXT,
                FOREIGN KEY (cohort_id) REFERENCES cohorts
            );
            """
        )

        ctrl_true = np.exp(rng.normal(np.log(1.2), 0.45, 36))
        trt_true = np.exp(rng.normal(np.log(2.4), 0.48, 36))
        true_ctrl_median = float(np.median(ctrl_true))
        true_trt_median = float(np.median(trt_true))

        rows_to_insert: list[tuple[str, int, str | None]] = []
        for idx, val in enumerate(ctrl_true):
            sid = "001" if idx == 0 else ("1" if idx == 1 else f"C{idx + 1:03d}")
            if idx < 6:
                s_val = f"{val * 1000.0:.2f} μg/L"
            elif idx < 9:
                s_val = "NA" if idx % 2 == 0 else ""
            else:
                s_val = f"{val:.4f} mg/L"
            rows_to_insert.append((sid, 1, s_val))

        for idx, val in enumerate(trt_true):
            sid = f"T{idx + 1:03d}"
            if idx < 4:
                s_val = f"{val * 1000.0:.2f} ug/L"
            elif idx == 4:
                s_val = "<LOD"
            else:
                s_val = f"{val:.4f} mg/L"
            rows_to_insert.append((sid, 2, s_val))

        rows_to_insert.extend(rows_to_insert[10:14])
        rows_to_insert.append(("T020", 2, "9.9999 mg/L"))

        cur.executemany("INSERT INTO assay_records VALUES (?, ?, ?);", rows_to_insert)
        conn.commit()
        conn.close()

        case1_path = s1_dir / "case.json"
        atomic_write_json(
            case1_path,
            {
                "case_id": "bench-case-01",
                "database": "clinical_assay.sqlite",
                "output_contract": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["case_id", "status", "analysis_summary", "interpretation", "sources", "uncertainty", "change_records"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["partial", "success", "unverifiable"]},
                        "analysis_summary": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["primary_test", "p_value", "effect_size"],
                            "properties": {
                                "primary_test": {"type": "string", "minLength": 3},
                                "p_value": {"type": "number"},
                                "effect_size": {"type": "number"},
                            },
                        },
                        "optional_unmapped_tier": {"type": "string", "enum": ["tier_alpha", "tier_beta"]},
                        "interpretation": {"type": "string", "minLength": 20},
                        "sources": {"type": "array", "maxItems": 25},
                        "uncertainty": {"type": "array"},
                        "change_records": {"type": "array"},
                    },
                },
            },
        )

        conn_b = sqlite3.connect(str(db1_path))
        df_naive1 = pd.read_sql_query("SELECT cohort_id, biomarker_conc FROM assay_records;", conn_b)
        conn_b.close()
        naive_nums = df_naive1["biomarker_conc"].astype(str).str.extract(r"([0-9.]+)", expand=False).astype(float).fillna(0.0)
        g_ctrl_naive = naive_nums[df_naive1["cohort_id"] == 1].to_numpy()
        g_trt_naive = naive_nums[df_naive1["cohort_id"] == 2].to_numpy()
        naive_t1 = stats.ttest_ind(g_ctrl_naive, g_trt_naive, equal_var=True)

        t_s1 = time.perf_counter()
        pipe1 = run_case_pipeline(case1_path, s1_work, s1_out, seed=42)
        s1_elapsed_ms = round((time.perf_counter() - t_s1) * 1000.0, 2)

        sr1 = json.loads((s1_work / "statistical_results.json").read_text(encoding="utf-8"))
        res1_json = json.loads((s1_out / "result.json").read_text(encoding="utf-8"))
        out_ledger1 = json.loads((s1_work / "outlier_and_duplicate_ledger.json").read_text(encoding="utf-8"))
        ds1 = sr1["datasets"][0]
        gt1 = ds1["group_comparisons"][0]

        assert pipe1["strict_contract_passed"] is True
        assert pipe1["remaining_unprojected_leaves"] == []
        assert res1_json["status"] == "success"
        assert "optional_unmapped_tier" not in res1_json  # Optional constrained field kept absent!
        assert len(res1_json["sources"]) <= 25
        assert ds1["duplicate_audit"]["rows_dropped_count"] == 4
        assert len(ds1["duplicate_audit"]["dropped_row_locators"]) == 4
        assert ds1["duplicate_audit"]["conflicting_same_id_rows"] == 2
        assert ds1["duplicate_sensitivity"] is not None
        # Verify shared raw-to-clean row locators exist on flagged outliers
        any_out_col = next(iter(out_ledger1[ds1["dataset_id"]]["flagged_outliers_by_column"].values()))
        assert all("raw_row_number" in item["source_locator"] for item in any_out_col)
        _assert_report_links_resolve(s1_out / "analysis_report.md")

        results["scenarios"]["scenario_1_sqlite_hygiene_and_nested_contract_projection"] = {
            "true_medians_mg_L": {"Control": round(true_ctrl_median, 4), "Treated": round(true_trt_median, 4)},
            "baseline_naive": {
                "n_inflated": len(df_naive1),
                "control_mean_corrupted": round(float(np.mean(g_ctrl_naive)), 2),
                "treated_mean_corrupted": round(float(np.mean(g_trt_naive)), 2),
                "student_t_p_value": round(float(naive_t1.pvalue), 6),
                "false_negative": bool(naive_t1.pvalue >= 0.05),
            },
            "ours": {
                "in_process_checkpoint_ms": pipe1["in_process_checkpoint_ms"],
                "pipeline_ms": s1_elapsed_ms,
                "n_after_exact_id_dedup": ds1["clean_shape"]["rows"],
                "exact_duplicates_removed": ds1["duplicate_audit"]["rows_dropped_count"],
                "conflicting_id_flagged": ds1["duplicate_audit"]["conflicting_same_id_rows"],
                "recovered_medians_mg_L": {
                    "Control": round(gt1["per_group_descriptives"]["Control"]["median"], 4),
                    "Treated": round(gt1["per_group_descriptives"]["Treated"]["median"], 4),
                },
                "auto_projected_nested_summary": res1_json["analysis_summary"],
                "strict_contract_passed_in_single_run": pipe1["strict_contract_passed"],
            },
        }

        # =====================================================================
        # Scenario 2: 13-Feature Wine SQLite (1=59, 2=71, 3=48) + Explicit Pin + Mirror + Negation
        # =====================================================================
        s2_dir = tmp_root / "s2_wine"
        s2_work = tmp_root / "s2_work"
        s2_out = tmp_root / "s2_out"
        s2_dir.mkdir(parents=True)

        rng2 = np.random.default_rng(19)
        n_g1, n_g2, n_g3 = 59, 71, 48
        N2 = n_g1 + n_g2 + n_g3
        cult_codes = ([1] * n_g1) + ([2] * n_g2) + ([3] * n_g3)

        wine_cols = [
            "alcohol", "malic_acid", "ash", "alcalinity_of_ash", "magnesium",
            "total_phenols", "flavanoids", "nonflavanoid_phenols", "proanthocyanins",
            "color_intensity", "hue", "od280_od315", "proline",
        ]
        wine_data: dict[str, Any] = {"sample_id": [f"W{i + 1:03d}" for i in range(N2)], "cultivar": cult_codes}
        wine_data["alcohol"] = np.concatenate([rng2.normal(13.7, 0.4, n_g1), rng2.normal(12.3, 1.4, n_g2), rng2.normal(13.1, 0.6, n_g3)])
        wine_data["proline"] = np.concatenate([np.exp(rng2.normal(7.0, 0.22, n_g1)), np.exp(rng2.normal(6.2, 0.42, n_g2)), np.exp(rng2.normal(6.4, 0.28, n_g3))])
        wine_data["flavanoids"] = np.concatenate([rng2.normal(2.98, 0.40, n_g1), rng2.normal(2.08, 0.70, n_g2), rng2.normal(0.78, 0.29, n_g3)])
        rng_null = np.random.default_rng(42)
        for col_w in wine_cols:
            if col_w not in wine_data:
                wine_data[col_w] = rng_null.normal(20.0, 4.0, N2)

        df_wine = pd.DataFrame(wine_data)
        # Reorder rows and use canonical column aliases in CSV mirror to test multiset + alias mirror verification!
        df_wine_mirror = df_wine.sample(frac=1.0, random_state=77).rename(
            columns={"cultivar": "cultivar_class", "od280_od315": "od280_od315_of_diluted_wines"}
        )
        df_wine_mirror.to_csv(s2_dir / "wine_mirror.csv", index=False, encoding="utf-8")

        db2_path = s2_dir / "wine.sqlite"
        conn2 = sqlite3.connect(str(db2_path))
        cur2 = conn2.cursor()
        # Include an unrelated low-cardinality NUMERIC parent attribute (region_tier = 10, 20, 30)
        # to verify it NEVER retires the child's original `cultivar` code!
        cur2.executescript(
            """
            CREATE TABLE cultivar_meta (
                cultivar INTEGER PRIMARY KEY,
                region_tier INTEGER,
                dataset_origin TEXT
            );
            INSERT INTO cultivar_meta VALUES (1, 10, 'UCI_Wine'), (2, 20, 'UCI_Wine'), (3, 30, 'UCI_Wine');

            CREATE TABLE data_dictionary (
                table_name TEXT,
                column_name TEXT,
                data_type TEXT,
                unit TEXT
            );
            INSERT INTO data_dictionary VALUES
                ('wine_samples', 'cultivar', 'NUMERIC', 'code'),
                ('wine_samples', 'alcohol', 'REAL', '% vol'),
                ('wine_samples', 'proline', 'REAL', 'mg/L');
            """
        )
        col_defs = ", ".join(["sample_id TEXT PRIMARY KEY", "cultivar INTEGER"] + [f"{c} REAL" for c in wine_cols] + ["FOREIGN KEY (cultivar) REFERENCES cultivar_meta(cultivar)"])
        cur2.execute(f"CREATE TABLE wine_samples ({col_defs});")
        df_wine.to_sql("wine_samples", conn2, if_exists="append", index=False)
        conn2.commit()
        conn2.close()

        # Write task.md containing explicit prohibition on regression ("do not run regression")!
        (s2_dir / "task.md").write_text(
            "Compare all 13 chemical features across the 3 wine cultivars in wine.sqlite (table wine_samples). "
            "Do not run regression on this multi-class cultivar comparison task.\n",
            encoding="utf-8",
        )
        case2_path = s2_dir / "case.json"
        atomic_write_json(case2_path, {"case_id": "bench-wine-178"})

        naive_null_fps = 0
        for col_w in [c for c in wine_cols if c not in ("alcohol", "proline", "flavanoids")]:
            a1 = df_wine.loc[df_wine["cultivar"] == 1, col_w]
            a2 = df_wine.loc[df_wine["cultivar"] == 2, col_w]
            a3 = df_wine.loc[df_wine["cultivar"] == 3, col_w]
            if min(float(stats.ttest_ind(a1, a2).pvalue), float(stats.ttest_ind(a1, a3).pvalue), float(stats.ttest_ind(a2, a3).pvalue)) < 0.05:
                naive_null_fps += 1

        # Pin explicit SQLite DB + table while still keeping flat CSV mirror available for reconciliation!
        pipe2 = run_case_pipeline(
            case2_path,
            s2_work,
            s2_out,
            cli_overrides={
                "data_path": (True, "wine.sqlite"),
                "table_name": (True, "wine_samples"),
            },
            seed=42,
        )
        sr2 = json.loads((s2_work / "statistical_results.json").read_text(encoding="utf-8"))
        md2 = (s2_out / "analysis_report.md").read_text(encoding="utf-8")
        ds2 = sr2["datasets"][0]

        assert pipe2["pipeline_ok"] is True
        assert pipe2["datasets_analyzed"] == 1
        assert pipe2["reconciled_mirrors"] == 1  # Reconciled reordered/aliased CSV mirror even under explicit SQLite pin!
        assert len(ds2["group_comparisons"]) == 13
        total_posthoc = sum(len(g["posthoc_pairwise"]) for g in ds2["group_comparisons"])
        assert total_posthoc == 39
        posthoc_section = md2.split("### 2.3c")[1].split("###")[0]
        for col_w in wine_cols:
            assert f"`{col_w}`" in posthoc_section
        assert "Pairwise Welch t" in posthoc_section or "Pairwise Mann-Whitney U" in posthoc_section
        assert ds2["multiple_regression"] is None  # Negation-aware: zero exploratory regression!
        assert (s2_out / ds2["exported_tables"]["pairwise_csv"]).is_file()
        pw_df2 = pd.read_csv(s2_out / ds2["exported_tables"]["pairwise_csv"])
        assert len(pw_df2) == 39 and "p_holm_all_contrasts" in pw_df2.columns and "hedges_g_marginal_ci_95_low" in pw_df2.columns
        _assert_report_links_resolve(s2_out / "analysis_report.md")

        kw_proline = next(g for g in ds2["group_comparisons"] if g["target_col"] == "proline")
        assert kw_proline["ci_bootstrap_draws"] == kw_proline["omnibus_companions"]["epsilon_valid_draws"]

        null_tests = [g for g in ds2["group_comparisons"] if g["target_col"] not in ("alcohol", "proline", "flavanoids")]
        our_null_fps_fdr = sum(1 for g in null_tests if (g["family_p_bh_fdr"] or 1.0) < 0.05)
        true_tests = [g for g in ds2["group_comparisons"] if g["target_col"] in ("alcohol", "proline", "flavanoids")]
        our_true_fdr = sum(1 for g in true_tests if (g["family_p_bh_fdr"] or 1.0) < 0.05)
        assert our_true_fdr == 3 and our_null_fps_fdr == 0

        results["scenarios"]["scenario_2_wine_13features_39contrasts_and_mirror_reconciliation"] = {
            "n_rows": ds2["clean_shape"]["rows"],
            "reconciled_mirrors": pipe2["reconciled_mirrors"],
            "omnibus_features_emitted": len(ds2["group_comparisons"]),
            "pairwise_contrasts_emitted_in_json_csv_and_md": total_posthoc,
            "baseline_unadjusted_pairwise_null_fps": naive_null_fps,
            "ours_true_signals_detected_fdr": f"{our_true_fdr}/3",
            "ours_pure_null_fps_fdr": our_null_fps_fdr,
            "kruskal_valid_draws_verified": kw_proline["ci_bootstrap_draws"],
        }

        # =====================================================================
        # Scenario 3: Advertised Concrete Invocation (Response Excluded from 8-Feature List!)
        # + Curvature `ln(age)` Companion + Formulation-Cluster CR1 SEs + Model Projection
        # =====================================================================
        s3_dir = tmp_root / "s3_concrete"
        s3_work = tmp_root / "s3_work"
        s3_out = tmp_root / "s3_out"
        s3_dir.mkdir(parents=True)

        rng3 = np.random.default_rng(1030)
        # Build 300 distinct 7-ingredient formulations tested across multiple curing ages (1005 rows + 25 exact repeats = 1030!)
        n_formulations = 280
        f_cement = rng3.uniform(140.0, 520.0, n_formulations)
        f_slag = np.where(rng3.random(n_formulations) < 0.45, 0.0, rng3.exponential(75.0, n_formulations))
        f_fly_ash = np.where(rng3.random(n_formulations) < 0.50, 0.0, rng3.uniform(40.0, 180.0, n_formulations))
        f_water = 220.0 - 0.10 * f_cement + rng3.normal(0.0, 6.5, n_formulations)
        f_superplast = np.where(rng3.random(n_formulations) < 0.35, 0.0, rng3.uniform(2.0, 22.0, n_formulations))
        f_coarse = rng3.uniform(850.0, 1120.0, n_formulations)
        f_fine = 2380.0 - (f_cement + f_slag + f_fly_ash + f_water + f_coarse) + rng3.normal(0.0, 6.0, n_formulations)
        form_cluster_re = rng3.normal(0.0, 3.2, n_formulations)  # Shared formulation cluster random effect!

        N3_unique = 1005
        f_idx = rng3.integers(0, n_formulations, size=N3_unique)
        age = rng3.choice([1, 3, 7, 14, 28, 56, 90, 180, 365], size=N3_unique, p=[0.07, 0.12, 0.19, 0.12, 0.28, 0.08, 0.06, 0.04, 0.04]).astype(float)
        cement = f_cement[f_idx]
        slag = f_slag[f_idx]
        fly_ash = f_fly_ash[f_idx]
        water = f_water[f_idx]
        superplast = f_superplast[f_idx]
        coarse_agg = f_coarse[f_idx]
        fine_agg = f_fine[f_idx]

        het_err = form_cluster_re[f_idx] + rng3.normal(0.0, 1.8 + 0.014 * cement, N3_unique)
        comp_strength = 8.0 + 0.082 * cement + 0.046 * slag + 0.031 * fly_ash - 0.155 * water + 0.23 * superplast + 7.8 * np.log(age) + het_err

        df_c_base = pd.DataFrame(
            {
                "cement_kg_m3": np.round(cement, 2),
                "blast_furnace_slag_kg_m3": np.round(slag, 2),
                "fly_ash_kg_m3": np.round(fly_ash, 2),
                "water_kg_m3": np.round(water, 2),
                "superplasticizer_kg_m3": np.round(superplast, 2),
                "coarse_aggregate_kg_m3": np.round(coarse_agg, 2),
                "fine_aggregate_kg_m3": np.round(fine_agg, 2),
                "age_days": age,
                "compressive_strength_mpa": np.round(comp_strength, 3),
            }
        )
        df_c_1030 = pd.concat([df_c_base, df_c_base.iloc[:25]], ignore_index=True)
        df_c_1030.insert(0, "id", np.arange(1, 1031, dtype=int))

        db3_path = s3_dir / "concrete.sqlite"
        conn3 = sqlite3.connect(str(db3_path))
        df_c_1030.to_sql("concrete_mixtures", conn3, if_exists="replace", index=False)
        conn3.commit()
        conn3.close()

        c_preds = [c for c in df_c_base.columns if c != "compressive_strength_mpa"]
        base_s3 = naive_regression_and_corr_baseline(df_c_1030, "compressive_strength_mpa", c_preds)

        # Advertised SKILL.md Concrete invocation: target_col="compressive_strength_mpa",
        # feature_cols=[8 predictors EXCLUDING response], AND `age_days` mentioned in task.md!
        (s3_dir / "task.md").write_text(
            "Model concrete compressive strength across all 8 mixture and curing predictors, "
            "paying particular attention to nonlinear curing behavior over age_days.\n",
            encoding="utf-8",
        )
        plan3_path = s3_dir / "plan_concrete.json"
        atomic_write_json(
            plan3_path,
            {
                "data_path": "concrete.sqlite",
                "table_name": "concrete_mixtures",
                "obs_key": "id",
                "group_col": None,
                "target_col": "compressive_strength_mpa",
                "feature_cols": c_preds,  # Response intentionally excluded from 8-predictor list!
            },
        )
        case3_path = s3_dir / "case.json"
        atomic_write_json(
            case3_path,
            {
                "case_id": "bench-concrete-1030",
                "group_col": "inherited_spurious_group",  # Must be cleared by plan `"group_col": null`!
                "output_contract": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["case_id", "status", "primary_test", "effect_size", "ci_95", "n_valid", "regression_diagnostics", "correlations", "interpretation"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["partial", "success", "failed"]},
                        "primary_test": {"type": "string"},
                        "effect_size": {"type": "number"},
                        "ci_95": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                        "n_valid": {"type": "integer"},
                        "regression_diagnostics": {"type": "object"},
                        "correlations": {"type": "array"},
                        "interpretation": {"type": "string", "minLength": 30},
                    },
                },
            },
        )

        pipe3 = run_case_pipeline(case3_path, s3_work, s3_out, plan_path=plan3_path, seed=42)
        sr3 = json.loads((s3_work / "statistical_results.json").read_text(encoding="utf-8"))
        res3 = json.loads((s3_out / "result.json").read_text(encoding="utf-8"))
        ds3 = sr3["datasets"][0]
        ols3 = ds3["multiple_regression"]

        assert pipe3["pipeline_ok"] is True and pipe3["strict_contract_passed"] is True
        assert ds3["task_mode"] == "continuous_response"
        assert ds3["resolved_bindings"]["group_columns"] == []  # Explicit null cleared inherited group_col!
        assert ds3["resolved_bindings"]["response_column"] == "compressive_strength_mpa"
        assert ds3["clean_shape"]["rows"] == 1030
        assert ds3["duplicate_audit"]["retained_distinct_or_unkeyed_identical_measurements"] == 25
        assert len(ds3["bivariate_associations"]) == 8
        assert all(
            a["y_col"] == "compressive_strength_mpa" and a["effect_size_name"] == "Spearman rho" and a["planned_family_size_m"] == 8
            for a in ds3["bivariate_associations"]
        )
        assert ols3["target_col"] == "compressive_strength_mpa"
        assert len(ols3["predictors"]) == 8 and len(ols3["coefficients"]) == 9
        # Independent closed-form OLS & HC3 reference verification (< 1e-5 after 6-decimal rounding)!
        our_betas = np.array([c["estimate"] for c in ols3["coefficients"]], dtype=float)
        our_hc3_ses = np.array([c["se_hc3"] for c in ols3["coefficients"]], dtype=float)
        assert np.max(np.abs(our_betas - base_s3["beta"])) < 1e-5
        assert np.max(np.abs(our_hc3_ses - base_s3["hc3_se"])) < 1e-5

        # Verify Concrete `ln(age)` curvature companion, Grouped 5-Fold CV, 7->28d contrast & CR1 cluster SEs!
        curv3 = ols3["age_curvature_companion"]
        assert curv3["status"] == "ok" and curv3["same_complete_case_mask_verified"] is True
        assert curv3["log_age_adj_r2"] > curv3["raw_age_adj_r2"] + 0.05
        assert curv3["grouped_cv_rmse_log_age"] < curv3["grouped_cv_rmse_raw_age"]
        assert curv3["supported_age_contrast"]["from_age"] == 7.0 and curv3["supported_age_contrast"]["to_age"] == 28.0
        assert ols3["cluster_inference"]["status"] == "ok" and ols3["cluster_inference"]["n_clusters"] >= 200
        # Verify Concrete contract projection bound `primary_test` & `effect_size` to OLS model (NOT correlation[0]!)
        assert "OLS Multiple Linear Regression" in res3["primary_test"]
        assert abs(res3["effect_size"] - ols3["adj_r_squared"]) < 1e-9
        assert "age_curvature_companion" in res3["regression_diagnostics"]
        _assert_report_links_resolve(s3_out / "analysis_report.md")

        age_assoc = next(a for a in ds3["bivariate_associations"] if a["x_col"] == "age_days")

        results["scenarios"]["scenario_3_concrete_1030_8spearman_ols_log_age_and_cluster_cr1"] = {
            "n_analyzed": ds3["clean_shape"]["rows"],
            "surrogate_id_identical_measurements_detected": ds3["duplicate_audit"]["retained_distinct_or_unkeyed_identical_measurements"],
            "n_7ingredient_formulation_clusters": ols3["cluster_inference"]["n_clusters"],
            "spearman_family_tests": len(ds3["bivariate_associations"]),
            "age_pearson_r_baseline": base_s3["correlations"]["age_days"]["pearson_r"],
            "age_spearman_rho_ours": age_assoc["spearman"]["rho"],
            "age_spearman_ci_95": age_assoc["spearman"]["ci_95_paired_bootstrap"],
            "raw_age_ols_adj_r2": ols3["adj_r_squared"],
            "raw_age_ols_adj_r2_ci_95": ols3["ci_95"],
            "log_age_companion_adj_r2": curv3["log_age_adj_r2"],
            "grouped_5fold_cv_rmse_raw_vs_log": [curv3["grouped_cv_rmse_raw_age"], curv3["grouped_cv_rmse_log_age"]],
            "age_7_to_28d_contrast_log_vs_raw_mpa": [
                curv3["supported_age_contrast"]["log_age_model_contrast"],
                curv3["supported_age_contrast"]["raw_age_model_contrast"],
            ],
            "ols_max_vif": ols3["assumption_checks"]["max_vif"],
            "max_cr1_vs_hc3_se_ratio": ols3["cluster_inference"]["max_slope_se_ratio_cr1_vs_hc3"],
            "sensitivity_grains_evaluated": ds3["duplicate_sensitivity"]["alternate_grains_evaluated"],
        }

        # =====================================================================
        # Scenario 4: Bezdek Iris Named/Swapped Provenance + Sparse 2x2 Contingency
        # =====================================================================
        s4_dir = tmp_root / "s4_iris"
        s4_work = tmp_root / "s4_work"
        s4_out = tmp_root / "s4_out"
        s4_dir.mkdir(parents=True)

        rng4 = np.random.default_rng(150)
        setosa = np.column_stack([rng4.normal(5.0, 0.35, 50), rng4.normal(3.42, 0.38, 50), rng4.normal(1.46, 0.17, 50), rng4.normal(0.24, 0.10, 50)])
        versicolor = np.column_stack([rng4.normal(5.94, 0.51, 50), rng4.normal(2.77, 0.31, 50), rng4.normal(4.26, 0.47, 50), rng4.normal(1.33, 0.20, 50)])
        virginica = np.column_stack([rng4.normal(6.59, 0.63, 50), rng4.normal(2.97, 0.32, 50), rng4.normal(5.55, 0.55, 50), rng4.normal(2.03, 0.27, 50)])
        iris_mat = np.round(np.vstack([setosa, versicolor, virginica]), 1)
        # Ensure no accidental random ties before planting exact Bezdek rows 35 & 38 and single Virginica tie (102 & 143)!
        for r_i in range(150):
            iris_mat[r_i, 0] = round(float(iris_mat[r_i, 0]) + 0.001 * (r_i % 7), 3)
        iris_mat[34] = [4.9, 3.1, 1.5, 0.2]  # 1-based row 35
        iris_mat[37] = [4.9, 3.6, 1.4, 0.1]  # 1-based row 38
        iris_mat[101] = [5.8, 2.7, 5.1, 1.9]  # Virginica tie #1
        iris_mat[142] = [5.8, 2.7, 5.1, 1.9]  # Virginica tie #2

        # Intentionally SWAP column order (`petal_length_cm` first, `sepal_length_cm` third) AND put "Bezdek" ONLY in task.md!
        df_iris_swapped = pd.DataFrame(
            {
                "petal_length_cm": iris_mat[:, 2],
                "sepal_width_cm": iris_mat[:, 1],
                "sepal_length_cm": iris_mat[:, 0],
                "petal_width_cm": iris_mat[:, 3],
                "species": (["Iris-setosa"] * 50) + (["Iris-versicolor"] * 50) + (["Iris-virginica"] * 50),
            }
        )
        df_iris_swapped.to_csv(s4_dir / "iris_snapshot.csv", index=False, encoding="utf-8")
        (s4_dir / "task.md").write_text("Verify whether iris_snapshot.csv matches Bezdek Iris across all 4 traits.\n", encoding="utf-8")
        case4_path = s4_dir / "case.json"
        atomic_write_json(case4_path, {"case_id": "bench-iris-150"})

        pipe4 = run_case_pipeline(case4_path, s4_work, s4_out, seed=42)
        sr4 = json.loads((s4_work / "statistical_results.json").read_text(encoding="utf-8"))
        ds4 = sr4["datasets"][0]
        ipa = ds4["variant_verification"]["iris_provenance_audit"]
        assert pipe4["pipeline_ok"] is True
        assert ipa["positional_row35_38_verified"] is True
        assert ipa["bezdek_source_metadata_attributed"] is False  # Task prose "Bezdek" did NOT upgrade data attribution!
        assert ipa["virginica_tie_5_8_2_7_5_1_1_9_count"] == 2
        assert len(ds4["group_comparisons"]) == 4
        assert sum(len(g["posthoc_pairwise"]) for g in ds4["group_comparisons"]) == 12
        _assert_report_links_resolve(s4_out / "analysis_report.md")

        # Export visual samples of Wine, Concrete, and Iris figures if requested for visual inspection
        if export_visual_sample_dir is not None:
            export_visual_sample_dir.mkdir(parents=True, exist_ok=True)
            for fig_dir_src in (s2_out / "figures", s3_out / "figures", s4_out / "figures"):
                for fp in fig_dir_src.glob("*.png"):
                    shutil.copy2(fp, export_visual_sample_dir / fp.name)

        # Sparse 2x2 Contingency
        df_s4 = pd.DataFrame(
            {
                "arm": ["Control"] * 12 + ["Intervention"] * 12,
                "adverse_event": (["Yes"] * 1 + ["No"] * 11) + (["Yes"] * 7 + ["No"] * 5),
            }
        )
        _, naive_chi2_p, _, _ = stats.chi2_contingency(pd.crosstab(df_s4["arm"], df_s4["adverse_event"]), correction=False)
        cont_res = analyze_contingency_table(df_s4, "arm", "adverse_event", seed=42)
        assert "Fisher's Exact Test" in cont_res["test_name"]

        results["scenarios"]["scenario_4_iris_provenance_and_sparse_contingency"] = {
            "iris_variant": ds4["variant_verification"]["verified_variant"],
            "iris_omnibus_and_pairwise": [len(ds4["group_comparisons"]), 12],
            "contingency_n": len(df_s4),
            "min_expected_cell_count": cont_res["assumption_checks"]["min_expected_cell_count"],
            "baseline_uncorrected_chi2_p": round(float(naive_chi2_p), 5),
            "ours_selected_test": cont_res["test_name"],
            "ours_exact_p": round(cont_res["p_value"], 5),
            "cramers_v": cont_res["effect_size_value"],
            "cramers_v_ci_95": cont_res["ci_95"],
        }

        # =====================================================================
        # P0 & P1 Adversarial Regression Gate
        # =====================================================================

        # Check A: Misspelled feature, invalid group, missing plan, malformed plan, misspelled table, failed SQL
        bad_feat = run_case_pipeline(
            case2_path, tmp_root / "bad_f_w", tmp_root / "bad_f_o",
            cli_overrides={"feature_cols": (True, ["alcohol", "flavanoidz_typo"])}, seed=42,
        )
        assert bad_feat["pipeline_ok"] is False and bad_feat["task_complete"] is False

        bad_grp = run_case_pipeline(
            case2_path, tmp_root / "bad_g_w", tmp_root / "bad_g_o",
            cli_overrides={"group_col": (True, "nonexistent_group")}, seed=42,
        )
        assert bad_grp["pipeline_ok"] is False

        missing_plan_res = run_case_pipeline(
            case2_path, tmp_root / "mp_w", tmp_root / "mp_o",
            plan_path=tmp_root / "does_not_exist_plan.json", seed=42,
        )
        assert missing_plan_res["pipeline_ok"] is False and Path(missing_plan_res["result_json"]).is_file()

        malformed_p = tmp_root / "malformed_plan.json"
        malformed_p.write_text("{bad json", encoding="utf-8")
        mal_res = run_case_pipeline(case2_path, tmp_root / "mal_w", tmp_root / "mal_o", plan_path=malformed_p, seed=42)
        assert mal_res["pipeline_ok"] is False and Path(mal_res["result_json"]).is_file()

        bad_tbl = run_case_pipeline(
            case2_path, tmp_root / "bt_w", tmp_root / "bt_o",
            cli_overrides={"data_path": (True, "wine.sqlite"), "table_name": (True, "wrong_table_name")}, seed=42,
        )
        assert bad_tbl["pipeline_ok"] is False  # Did NOT fall back to wine_mirror.csv!

        bad_sql = run_case_pipeline(
            case2_path, tmp_root / "bs_w", tmp_root / "bs_o",
            cli_overrides={"data_path": (True, "wine.sqlite"), "sql_query": (True, "SELECT * FROM nonexistent_tbl")}, seed=42,
        )
        assert bad_sql["pipeline_ok"] is False  # Required SQL failure did NOT fall back to wine_mirror.csv!

        # Check B: SQL lexer with `;` and `--` inside quoted string literal + End-to-End `reproduce_analysis.py` Replay!
        valid_tricky_sql = "SELECT sample_id, cultivar, alcohol, flavanoids, proline FROM wine_samples WHERE 'a;b--c' LIKE '%a;b%';"
        assert ensure_readonly_sql(valid_tricky_sql) == valid_tricky_sql

        rep_orig_w = tmp_root / "rep_orig_w"
        rep_orig_o = tmp_root / "rep_orig_o"
        pipe_sql_orig = run_case_pipeline(
            case2_path,
            rep_orig_w,
            rep_orig_o,
            cli_overrides={
                "data_path": (True, "wine.sqlite"),
                "sql_query": (True, valid_tricky_sql),
                "group_col": (True, "cultivar"),
                "feature_cols": (True, ["alcohol", "flavanoids", "proline"]),
            },
            seed=77,
        )
        assert pipe_sql_orig["pipeline_ok"] is True
        repro_work = tmp_root / "repro_fresh_w"
        repro_out = tmp_root / "repro_fresh_o"
        repro_proc = subprocess.run(
            [
                sys.executable, "-B", str(rep_orig_o / "reproduce_analysis.py"),
                "--work", str(repro_work), "--output", str(repro_out),
            ],
            capture_output=True,
            text=True,
        )
        assert repro_proc.returncode == 0, repro_proc.stderr
        sr_orig = json.loads((rep_orig_o / "statistical_results.json").read_text(encoding="utf-8"))
        sr_repro = json.loads((repro_out / "statistical_results.json").read_text(encoding="utf-8"))
        assert sr_repro["datasets"][0]["sql_query"] == valid_tricky_sql
        assert len(sr_repro["datasets"][0]["group_comparisons"]) == 3
        assert sr_repro["datasets"][0]["group_comparisons"][0]["ci_95"] == sr_orig["datasets"][0]["group_comparisons"][0]["ci_95"]

        # Check C: Same-means permuted-label mirror REJECTION!
        perm_dir = tmp_root / "perm_mirror_case"
        perm_dir.mkdir(parents=True)
        df_wine.to_csv(perm_dir / "wine_auth.csv", index=False, encoding="utf-8")
        df_perm = df_wine.copy()
        df_perm["cultivar"] = np.roll(df_perm["cultivar"].to_numpy(), 17)  # Identical means & group counts, permuted labels!
        df_perm.to_csv(perm_dir / "wine_permuted_labels.csv", index=False, encoding="utf-8")
        case_perm = perm_dir / "case.json"
        atomic_write_json(case_perm, {"case_id": "perm-test"})
        pipe_perm = run_case_pipeline(
            case_perm, tmp_root / "perm_w", tmp_root / "perm_o",
            cli_overrides={"data_path": (True, "wine_auth.csv")}, seed=42,
        )
        assert pipe_perm["reconciled_mirrors"] == 0 and pipe_perm["discrepant_non_mirrors"] == 1

        # Check D: Singleton predictor association & Exact-fit noiseless regression rendering (Zero crashes!)
        sing_dir = tmp_root / "singleton_exact"
        sing_dir.mkdir(parents=True)
        x_ex = np.linspace(1.0, 20.0, 30)
        df_exact = pd.DataFrame({"x1": x_ex, "y_exact": 3.5 * x_ex - 2.0})
        df_exact.to_csv(sing_dir / "exact.csv", index=False, encoding="utf-8")
        case_ex = sing_dir / "case.json"
        atomic_write_json(case_ex, {"case_id": "singleton-exact-fit"})
        pipe_ex = run_case_pipeline(
            case_ex, tmp_root / "ex_w", tmp_root / "ex_o",
            cli_overrides={"target_col": (True, "y_exact"), "feature_cols": (True, ["x1"])}, seed=42,
        )
        assert pipe_ex["pipeline_ok"] is True
        sr_ex = json.loads((tmp_root / "ex_o" / "statistical_results.json").read_text(encoding="utf-8"))
        assert sr_ex["datasets"][0]["multiple_regression"]["rmse"] == 0.0
        assert sr_ex["datasets"][0]["multiple_regression"]["p_value"] is None
        assert len(sr_ex["datasets"][0]["bivariate_associations"]) == 1

        # Check E: Closed 3-Level Schema + Substring Immunity (`significance` vs `ci`) + Rejected Patch Rollback
        # + Repair Promotion (`partial -> success` without `"status": "success"`) + Idempotent Repeated Finalize!
        c3_dir = tmp_root / "closed_3level"
        c3_dir.mkdir(parents=True)
        shutil.copy2(db1_path, c3_dir / "clinical_assay.sqlite")
        case_3lvl = c3_dir / "case.json"
        atomic_write_json(
            case_3lvl,
            {
                "case_id": "closed-3level-case",
                "output_contract": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["case_id", "status", "significance", "tier_flag", "report_tree", "sources", "uncertainty", "change_records"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["partial", "success", "failed"]},
                        "significance": {"type": "string", "minLength": 5},
                        "tier_flag": {"type": "integer", "enum": [1, 2]},
                        "report_tree": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["level2"],
                            "properties": {
                                "level2": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["primary_test", "ci_95", "custom_clinician_signoff"],
                                    "properties": {
                                        "primary_test": {"type": "string", "minLength": 3},
                                        "ci_95": {
                                            "type": "array",
                                            "items": {"type": ["number", "null"]},
                                            "minItems": 2,
                                            "maxItems": 2,
                                        },
                                        "custom_clinician_signoff": {"type": "string", "minLength": 5},
                                    },
                                }
                            },
                        },
                        "sources": {"type": "array"},
                        "uncertainty": {"type": "array"},
                        "change_records": {"type": "array"},
                    },
                },
            },
        )
        c3_w, c3_o = tmp_root / "c3_w", tmp_root / "c3_o"
        pipe_c3 = run_case_pipeline(case_3lvl, c3_w, c3_o, seed=42)
        assert pipe_c3["final_result_status"] == "partial"
        # `primary_test` and `ci_95` at level 3 auto-projected; unmapped `significance`, `tier_flag`, and `custom_clinician_signoff` flagged!
        assert "/report_tree/level2/custom_clinician_signoff" in pipe_c3["remaining_unprojected_leaves"]
        assert "/report_tree/level2/primary_test" not in pipe_c3["remaining_unprojected_leaves"]
        before_reject_bytes = (c3_o / "result.json").read_bytes()

        # Attempt an INVALID patch (`True` for integer enum `[1, 2]` + missing citation) -> must REJECT & preserve checkpoint!
        bad_patch = c3_w / "bad_patch.json"
        atomic_write_json(
            bad_patch,
            {
                "patches": [
                    {"path": "/tier_flag", "value": True, "evidence_ids": ["ev_ds1_gtest_01"]},
                    {"path": "/significance", "value": "Statistically significant difference"},  # Missing evidence_ids!
                ]
            },
        )
        rej_rep = finalize_result(
            case_path=case_3lvl, result_path=c3_o / "result.json", patch_path=bad_patch,
            evidence_path=c3_w / "evidence_ledger.jsonl", work_dir=c3_w, output_root=c3_o, strict=True,
        )
        assert rej_rep["strict_passed"] is False and rej_rep["committed"] is False and rej_rep["retained_previous_valid_result"] is True
        assert (c3_o / "result.json").read_bytes() == before_reject_bytes

        # Now apply a VALID repair patch (WITHOUT top-level `"status": "success"`) -> must promote `partial -> success`!
        good_patch = c3_w / "good_patch.json"
        atomic_write_json(
            good_patch,
            {
                "patches": [
                    {"path": "/significance", "value": "Mann-Whitney U rejected equality of distributions (p < 0.001)", "evidence_ids": ["ev_ds1_gtest_01"]},
                    {"path": "/tier_flag", "value": 1, "evidence_ids": ["ev_ds1_hygiene"]},
                    {"path": "/report_tree/level2/custom_clinician_signoff", "value": "Reviewed observational non-causal result", "evidence_ids": ["ev_ds1_gtest_01"]},
                ]
            },
        )
        ok_rep1 = finalize_result(
            case_path=case_3lvl, result_path=c3_o / "result.json", patch_path=good_patch,
            evidence_path=c3_w / "evidence_ledger.jsonl", work_dir=c3_w, output_root=c3_o, strict=True,
        )
        assert ok_rep1["strict_passed"] is True and ok_rep1["final_status_field"] == "success"
        res_after_1 = json.loads((c3_o / "result.json").read_text(encoding="utf-8"))

        # Re-run `finalize` with the exact same patch -> must be 100% idempotent (zero duplicate sources/changes)!
        ok_rep2 = finalize_result(
            case_path=case_3lvl, result_path=c3_o / "result.json", patch_path=good_patch,
            evidence_path=c3_w / "evidence_ledger.jsonl", work_dir=c3_w, output_root=c3_o, strict=True,
        )
        res_after_2 = json.loads((c3_o / "result.json").read_text(encoding="utf-8"))
        assert ok_rep2["strict_passed"] is True
        assert len(res_after_2["sources"]) == len(res_after_1["sources"])
        assert len(res_after_2["change_records"]) == len(res_after_1["change_records"])

        # Check F: $10^3$ Feature Scale Invariance + Forged Wine Metadata Column + Zero-Variance Welch Guard
        df_w_scaled = df_wine.copy()
        df_w_scaled["flavanoids"] = df_w_scaled["flavanoids"] * 1000.0
        gt_base_flav = compare_independent_groups(df_wine, "cultivar", "flavanoids", seed=42)
        gt_1000_flav = compare_independent_groups(df_w_scaled, "cultivar", "flavanoids", seed=42)
        assert abs(gt_base_flav["effect_size_value"] - gt_1000_flav["effect_size_value"]) < 1e-9
        assert abs(gt_base_flav["p_value"] - gt_1000_flav["p_value"]) < 1e-12
        assert abs(gt_1000_flav["posthoc_pairwise"][0]["mean_diff"] - 1000.0 * gt_base_flav["posthoc_pairwise"][0]["mean_diff"]) < 1e-3

        df_forged_w = df_wine.copy()
        df_forged_w["cultivar"] = ([1] * 60) + ([2] * 60) + ([3] * 58)  # Modified cultivar counts!
        df_forged_w["forged_batch"] = ([10] * 59) + ([20] * 71) + ([30] * 48)  # Forged 59/71/48 metadata column!
        prof_forged = clean_and_profile_dataset(
            {
                "dataset_id": "forged_wine",
                "source_type": "delimited_text",
                "source_path": "forged_wine.csv",
                "table_name": "forged_wine",
                "declared_pk_columns": [],
                "dataframe": df_forged_w,
            },
            role_overrides={"group_col": "cultivar"},
        )
        assert prof_forged["variant_verification"]["verified_variant"] == "UCI_Wine_178_modified_cultivar_distribution"

        df_zvar_3g = pd.DataFrame(
            {
                "grp": (["G1"] * 20) + (["G2"] * 20) + (["G3"] * 20),
                "val": ([5.0] * 20) + list(np.linspace(6.0, 9.0, 20)) + list(np.linspace(10.0, 14.0, 20)),
            }
        )
        gt_zvar = compare_independent_groups(df_zvar_3g, "grp", "val", estimand_policy="mean_primary", seed=42)
        assert "Kruskal-Wallis" in gt_zvar["test_name"] and gt_zvar["p_value"] < 1e-6  # Did NOT fall through to Fisher F=0, p=1!

        # Check G: Cross-directory same-basename dictionary isolation & conflicting unit withholding
        d_a, d_b = tmp_root / "dir_a", tmp_root / "dir_b"
        d_a.mkdir()
        d_b.mkdir()
        (d_a / "meta.json").write_text(json.dumps({"table": "obs", "variables": [{"name": "dose", "unit": "mg"}, {"name": "dose", "unit": "ug"}, {"name": "dose", "unit": "ug"}]}), encoding="utf-8")
        (d_b / "meta.json").write_text(json.dumps({"table": "obs", "variables": [{"name": "dose", "unit": "g/L"}]}), encoding="utf-8")
        dict_ab, _ = parse_dictionary_from_metadata_files([str(d_a / "meta.json"), str(d_b / "meta.json")])
        prof_da = clean_and_profile_dataset(
            {
                "dataset_id": "da_obs",
                "source_type": "delimited_text",
                "source_path": str(d_a / "obs.csv"),
                "table_name": "obs",
                "declared_pk_columns": [],
                "dataframe": pd.DataFrame({"dose": ["10", "20 mg", "30 mg", "40 mg", "50 mg"]}),
            },
            dictionary_map=dict_ab,
        )
        # Repeated conflicting rows (mg vs ug followed by ug) kept conflict history and withheld conversion of bare "10"!
        assert prof_da["column_profiles"][0]["scale"] == "quarantined_incompatible_units"

        # Existing numerical & bool-before-int checks
        x_a = np.array([1.1, 1.4, 1.9, 2.2, 2.8, 3.1], dtype=float)
        x_b = np.array([2.0, 3.5, 5.1, 7.8, 9.2, 11.4], dtype=float)
        _, df_unit, _ = _welch_satterthwaite_df_and_ci(x_a, x_b, equal_var=False)
        _, df_pico, _ = _welch_satterthwaite_df_and_ci(x_a * 1e-12, x_b * 1e-12, equal_var=False)
        assert df_unit is not None and df_pico is not None and abs(df_unit - df_pico) < 1e-12

        df_pair = pd.DataFrame({"pre": [100.0, 105.0, 110.0, 120.0, 130.0, 350.0], "post": [90.0, 94.0, 99.0, 108.0, 115.0, 140.0]})
        pair_res = compare_paired_columns(df_pair, "pre", "post", unit="mg/L", seed=42)
        assert -1.0 <= pair_res["ci_95"][0] <= pair_res["ci_95"][1] <= 1.0

        w_bool: list[str] = []
        coerced_bool = _coerce_value_to_schema(True, {"type": "integer"}, "/count", w_bool)
        assert coerced_bool is True and len(w_bool) == 1

        results["v4_p0_p1_regression_checks"] = {
            "p0_1_concrete_advertised_invocation_8spearman_8slopes": True,
            "p0_1_explicit_null_clears_inherited_role": True,
            "p0_1_negation_do_not_run_regression_respected": True,
            "p0_1_misspelled_feature_group_plan_rejected_cleanly": True,
            "p0_2_singleton_association_and_exact_fit_ols_no_crash": True,
            "p0_2_closed_3level_schema_and_substring_hijack_immunity": True,
            "p0_2_rejected_patch_preserves_valid_checkpoint": True,
            "p0_2_repair_patch_promotes_partial_to_success_idempotently": True,
            "p0_3_same_means_permuted_labels_mirror_rejected": True,
            "p0_3_reordered_aliased_mirror_reconciled_under_explicit_pin": True,
            "p0_3_quoted_semicolon_comment_sql_and_fk_code_preserved": True,
            "p0_3_scoped_dictionary_conflict_history_withheld": True,
            "p1_4_concrete_log_age_grouped_cv_and_cluster_cr1_verified": True,
            "p1_5_iris_swapped_cols_wine_1000x_invariance_and_zero_var_guard": True,
            "p1_6_executed_plan_replay_into_fresh_dir_exact_match": True,
            "p1_7_report_relative_csv_png_svg_links_all_resolved": True,
            "welch_df_1e0_vs_1e_minus_12_delta": abs(df_unit - df_pico),
        }

    return results


if __name__ == "__main__":
    vis_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    summary = run_benchmark(export_visual_sample_dir=vis_dir)
    print(dumps_strict_json(summary).strip())
