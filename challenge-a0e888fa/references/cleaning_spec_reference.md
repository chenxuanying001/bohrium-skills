# Declarative Cleaning Spec, Overlay & Data Dictionary Reference (`v3.0`)

This reference documents the declarative JSON/YAML schemas consumed by `scripts/data_toolkit.py preflight` and `scripts/data_toolkit.py clean` (`cleaning_spec.json` and compact `cleaning_overlay.json`), along with a reusable **Scientific Data Dictionary & Cleaning Workorder Template**.

---

## 1. Compact `cleaning_overlay.json` Schema (Recommended for Agent Reviews)

`data_toolkit.py run` writes `/app/work/cleaning_spec.draft.json` plus an editable `/app/work/cleaning_overlay.json` that is preserved across `run` retries (unless `--overwrite-spec` is passed). Place confirmed table roles, joins, and policy/field overrides in `cleaning_overlay.json`:

```json
{
  "include_table_ids": ["north__archive__obs", "south__archive__obs"],
  "table_operations": {
    "north__archive__obs": "append",
    "south__archive__obs": "append",
    "station_reference": "join_right",
    "aux_store__station_meta": "query_only"
  },
  "joins": [
    {
      "left_table": "*",
      "right_table": "station_reference",
      "on": ["station_id"],
      "how": "left",
      "cardinality": "many_to_one",
      "unmatched_policy": "null_fill"
    }
  ],
  "settings": {
    "output_csv_name": "cleaned_data.csv",
    "primary_key": ["sample_id", "batch_id"],
    "normalize_pk_case": "upper",
    "merge_complementary_duplicates": false,
    "dedup_strategy": "source_priority_then_completeness",
    "conflict_policy": "flag_retain_both",
    "summary_row_policy": "separate",
    "qc_violation_policy": "flag_retain",
    "render_stratum_plot": false
  },
  "columns": {
    "no3_mg_l": {
      "target_unit": "mg/L",
      "mw_g_per_mol": 62.0049,
      "mw_unit": "g/mol",
      "min_value": 0,
      "min_inclusive": true
    }
  }
}
```

---

## 2. Complete `cleaning_spec.json` Schema (`spec_version: "3.0"`)

```json
{
  "spec_version": "3.0",
  "organizer_mode": "published_aggregate_table_no_imputation",
  "allow_imputation": false,
  "output_csv_name": "cleaned_data.csv",
  "include_table_ids": [],
  "table_operations": {},
  "joins": [],
  "file_overrides": {
    "legacy_europe.csv": { "encoding": "cp1252", "delimiter": ";" }
  },
  "drop_columns": [],
  "primary_key": ["sample_id", "batch_id"],
  "normalize_pk_case": "upper",
  "normalize_pk_delimiters": true,
  "allow_full_row_dedup_without_pk": false,
  "dedup_strategy": "source_priority_then_completeness",
  "source_priority": ["table_a_published", "table_b_supplement"],
  "merge_complementary_duplicates": false,
  "dedup_numeric_rel_tolerance": "1e-6",
  "dedup_numeric_abs_tolerance": "0",
  "conflict_policy": "flag_retain_both",
  "summary_row_policy": "separate",
  "summary_checks": [
    {
      "rule_id": "sub_north_mass",
      "table_id": "table_a_published",
      "summary_label": "Subtotal_North",
      "column": "mass_g",
      "aggregation": "sum",
      "component_keys": [["S-01", "B1"], ["S-02", "B1"]],
      "tolerance": "0.05"
    }
  ],
  "censor_policy": "null_with_companion_flags",
  "emit_companion_status_columns": true,
  "emit_companion_status_columns_in_main_csv": false,
  "qc_violation_policy": "flag_retain",
  "unit_source_precedence": "strict",
  "allow_aqueous_ppm": false,
  "repair_float_artifacts": false,
  "render_stratum_plot": false,
  "plot_spec": { "column": "no3_mg_l", "title": "Published Nitrate Strata" },
  "contract_exports": {
    "cleaning_log": "cleaning_log.json",
    "quarantined_rows": "quarantined_rows_export.json",
    "reconciliation_report": "reconciliation_report.json"
  },
  "number_locale": "auto",
  "date_order_preference": null,
  "target_timezone": "UTC",
  "missing_tokens": ["-999", "-9999", "NA", "N/A", "null", "—"],
  "custom_unit_conversions": [
    {
      "from_unit": "mg N/L",
      "to_unit": "mg/L",
      "scale": "4.4268",
      "offset": "0",
      "column": "no3_mg_l",
      "rule_id": "no3_n_to_no3_mass"
    }
  ],
  "cross_column_rules": [
    {
      "rule_id": "dp_le_tp",
      "type": "lte",
      "left": "dissolved_p_mg_l",
      "right": "total_p_mg_l",
      "tolerance": "0.001",
      "action": "flag_retain"
    },
    {
      "rule_id": "texture_sum_100",
      "type": "sum_equals",
      "components": ["sand_pct", "silt_pct", "clay_pct"],
      "target": 100,
      "tolerance": "0.1",
      "action": "flag_retain"
    }
  ],
  "columns": {
    "sample_id": { "type": "string", "is_primary_key": true, "aliases": ["SampleID", "样品编号"] },
    "batch_id": { "type": "string", "is_primary_key": true, "aliases": ["Batch", "批次"] },
    "no3_mg_l": {
      "type": "numeric",
      "source_unit": null,
      "target_unit": "mg/L",
      "unit_column": null,
      "decimal_places": 2,
      "mw_g_per_mol": 62.0049,
      "mw_unit": "g/mol",
      "ppm_basis": "aqueous",
      "aggregation_rule": "none",
      "min_value": 0.0,
      "min_inclusive": true,
      "max_value": "10 g/L",
      "max_inclusive": true,
      "lod": "0.01",
      "lod_unit": "mg/L",
      "loq": "0.05",
      "loq_unit": "mg/L",
      "number_locale": "auto",
      "allowed_values": [],
      "aliases": ["NO3_conc", "NO3 (mg/L)", "硝酸盐"]
    }
  }
}
```

---

## 3. Table Operation, Join & Policy Reference

| Setting | Allowed Values & Default | Scientific Behavior |
| --- | --- | --- |
| `table_operations` | `"append"` (default for selected analytical tables), `"join_right"`, `"reference_only"`, `"query_only"`, `"exclude"` | Every discovered table is accounted for in `table_coverage.json`; partial invalid IDs (`["valid", "bad"]`) or ambiguous short aliases fail preflight rather than dropping tables silently. |
| `joins` | `cardinality`: `"many_to_one"` (default), `"one_to_one"`, `"one_to_many"`; `how`: `"left"` / `"inner"`; `unmatched_policy`: `"null_fill"` / `"flag_retain"` / `"drop_left"` / `"error"` | Enriches analytical rows by typed join key; cardinality violations abort staging and report both conflicting source locators while preserving any prior published generation. |
| `dedup_strategy` | `"source_priority_then_completeness"` (default), `"most_complete_first"`, `"highest_precision_first"` | Ranks duplicate observations using original source reporting precision (not zero-padded display width) and records one-sided `± dispersion` donor provenance when `merge_complementary_duplicates: true`. |
| `summary_row_policy` | `"separate"` (default), `"keep_flagged"`, `"exclude"` | Evaluates component-scoped `summary_checks` and `aggregation_rule: "sum"` `Total` rows; under `"keep_flagged"`, `quality_report.json` tracks `published_output_rows` separately from `analytical_detail_rows`. |
