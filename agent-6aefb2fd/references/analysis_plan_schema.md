# `analysis_plan.json` Configuration Reference

When a scientific case specifies custom SQL joins, source authority, explicit column roles, locale/unit rules, post-hoc families, or non-default cleaning policies in `task.md` or `case.json`, write `/app/work/analysis_plan.json` and run `pipeline_toolkit.py run --plan /app/work/analysis_plan.json`.

Full-lineage SHA-256 checkpoint verification (`can_resume`) hashes each stage's relevant plan keys, input digests, engine code digest, and upstream stage manifest SHA. Modifying a Stage 4 option (such as `primary_plot_feature`) reuses verified Stages 1–3, while modifying a Stage 2 policy automatically invalidates Stages 2–5 and prevents stale `run-stage` execution (exit code `3` with exact `--from-stage` command).

---

## Complete JSON Schema & Field Reference

```json
{
  "sources": ["/input/experiment.db", "/input/experiment_snapshot.csv"],
  "preferred_authority": "sqlite",
  "companion_source": "/input/experiment_snapshot.csv",
  "primary_table": "specimens",
  "sql_query": "SELECT s.*, b.reactor_temp_c FROM specimens s LEFT JOIN batches b ON s.batch_id = b.batch_id ORDER BY s.specimen_id ASC",
  "task_type": "grouped",
  "has_header": true,
  "decimal_locale": "dot",
  "column_names": ["col_a", "col_b", "target_y"],
  "column_aliases": {
    "raw_conc": "catalyst_conc_mg_l",
    "Class": "cultivar_group"
  },
  "missing_sentinels": ["NA", "N/A", "?", "-9999", "missing"],
  "unit_conversions": {
    "pressure_mpa": {
      "from_unit": "kPa",
      "to_unit": "MPa",
      "factor": 0.001,
      "offset": 0.0
    }
  },
  "id_columns": ["specimen_id"],
  "cluster_columns": ["batch_id"],
  "replicate_signature_columns": ["cultivar_group", "catalyst_conc_mg_l", "reactor_temp_c"],
  "predictor_signature_columns": ["catalyst_conc_mg_l", "reactor_temp_c"],
  "group_column": "cultivar_group",
  "target_column": "compressive_strength_mpa",
  "strata_column": "curing_age_days",
  "dedup_policy": "retain_replicates_and_flag",
  "domain_bounds": {
    "reaction_yield_pct": {"min": 0.0, "max": 100.0},
    "curing_age_days": {"min": 0.0, "max": null}
  },
  "domain_violation_policy": "drop",
  "missing_policy": "drop_required_and_excessive",
  "max_row_missing_fraction": 0.5,
  "outlier_policy": "flag_and_retain",
  "posthoc_method": "auto",
  "correlation_method": "auto",
  "full_correlation_matrix": false,
  "max_correlation_features": 60,
  "primary_plot_feature": "catalyst_conc_mg_l"
}
```

---

## Key Options & Scientific Behavior

| Option | Allowed Values | Default & Scientific Behavior |
|---|---|---|
| `preferred_authority` | `"sqlite"`, `"tabular"` | `"sqlite"`: Uses the SQLite database as primary analytical source and reconciles any companion CSV/`.data` file against it. `"tabular"`: Uses the tabular CSV/`.data` file as primary authority and reconciles SQLite tables as companion sources. |
| `sql_query` | Read-only `SELECT ...` / `WITH ...` | Optional. Executed directly via double-cursor replay parity (`_execute_and_verify_sql_parity`). Mutating tokens (`INSERT/UPDATE/DELETE/DROP/ALTER/ATTACH/PRAGMA ...=`), multi-statement queries, duplicate output column names, or SQL errors never fall through silently to another table. |
| `task_type` | `"grouped"`, `"regression"`, `"descriptive"` | Auto-inferred if omitted. `"grouped"` forces $k$-group inference (`target_column` cleared unless explicitly set); `"regression"` forces continuous outcome correlation + OLS + strata (`group_column` cleared unless explicitly set); `"descriptive"` runs pure univariate/correlation profiling. |
| `decimal_locale` | `"dot"`, `"comma"` | `"dot"` (default): Quarantines ambiguous `"1,5"` tokens as `LOCALE_AMBIGUOUS_DECIMAL_COMMA` instead of concatenating digits into `15`! Set `"comma"` only for European decimal-comma files (`1,5 -> 1.5`). |
| `id_columns` / `cluster_columns` | List of canonical column names | `id_columns` represent row-unique primary keys (deduplicated in Step 2.2 with `PRIMARY_KEY_VALUE_CONFLICT` audit). `cluster_columns` represent non-unique repeated-measures/subject/batch keys retained across rows and passed into cluster-bootstrap Spearman CIs. |
| `replicate_signature_columns` / `predictor_signature_columns` | List of canonical column names | Override the default full-observation replicate grain (all non-ID/non-FK analytical columns) or predictor-only outcome-conflict grain (all predictors excluding `target_column`). |
| `dedup_policy` | `"retain_replicates_and_flag"`, `"drop_exact_feature_duplicates"` | `"retain_replicates_and_flag"`: Retains distinct-ID or keyless feature-identical rows as experimental replicates, exports uncapped clusters to `duplicate_clusters_full.json`, and runs a Stage 3 deduplicated sensitivity check. |
| `domain_violation_policy` | `"drop"`, `"flag_only"` | `"drop"` removes physically impossible values violating `domain_bounds`; `"flag_only"` retains them with `_has_domain_violation = True`. Both policies record every violating row in `flagged_or_dropped_rows.csv`. |
| `missing_policy` | `"drop_required_and_excessive"`, `"drop_any_missing"`, `"median_impute_with_flag"` | `"drop_required_and_excessive"`: Drops rows missing required `group_column`/`target_column` or `> max_row_missing_fraction` of features; sporadic feature NAs use exact per-facet complete-case cohorts (`cohort_descriptors`). |
| `outlier_policy` | `"flag_and_retain"`, `"drop_iqr"` | `"flag_and_retain"`: Flags Tukey `1.5×IQR` (`_has_iqr_outlier`) and `MAD > 3.5` (`_has_mad_outlier`) observations in `flagged_or_dropped_rows.csv` and runs an IQR-trimmed sensitivity check in Stage 3. |
| `posthoc_method` | `"auto"`, `"holm"`, `"tukey_kramer"`, `"games_howell"`, `"dunn_holm"` | `"auto"` aligns pairwise post-hoc with the selected omnibus test: **Tukey–Kramer** for homoskedastic One-way ANOVA, **Games–Howell** for Welch heteroskedastic ANOVA, and **tie-corrected Dunn + Holm** for Kruskal-Wallis (always alongside raw-unit mean/Hodges–Lehmann contrasts and Holm $p$-values). |
| `correlation_method` | `"auto"`, `"pearson"`, `"spearman"` | `"auto"` selects `Pearson_r` when both variables pass Shapiro-Wilk ($p \ge 0.05$) and `Spearman_rho` otherwise, reporting both with Fisher-$z$ and seeded-bootstrap 95% CIs. |

### Column-specific missingness

Use `{"missing_by_column":{"rate":[-999]}, "required_columns":["rate"]}` for an endpoint with a known missing code and a mandated complete-case rule. Use canonical names. The field-level list overrides dictionary missing_codes for that field. Global missing_sentinels still apply everywhere. Empty id_columns disables primary-key guessing. Confirm the cleaning ledger and compare valid N with retained N for each endpoint.
