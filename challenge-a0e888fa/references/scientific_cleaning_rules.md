# Scientific Data Cleaning Rules & Full-Disk Verification Standards (`v3.0`)

---

## 1. Published Aggregate Tables Discipline (Organizer Revision 2)

Published aggregate tables report summary strata (regions, cohorts, material formulations, time periods, plus `Total`/`Subtotal` rows), **not** IID raw experimental replicates.

1. Never fill missing (`-999`, `NA`, blank) or invalid cells using column mean, median, mode, regression, or unrequested formulas.
2. Never infer population variance or confidence intervals by taking unweighted `std()` across stratum rows.
3. Never backfill missing cells across duplicate rows unless `merge_complementary_duplicates: true` is explicitly authorized.
4. Never assume extensive physical units (`g`, `kg`, `m3`) imply non-overlapping additive strata; automatic `Total` summation runs only when `aggregation_rule: "sum"` is declared (or an explicit `summary_checks` entry is supplied).

---

## 2. Seven-State Cell Taxonomy & Four-Way Zero Accounting

| Engine State | Raw Examples | `cleaned_data.csv` Value | Companion `__status` | Quantitative Counted? | Notes |
| --- | --- | --- | --- | --- | --- |
| `valid` | `12.40`, `273.15 K` (-> `0.00 °C`), `0.004` (-> `0.00`), `0 °C` (-> `32.00 °F`) | Formatted 50-digit `Decimal` or cleaned text | `valid` | Yes (numeric metrics) | Tracks `exact_affine_zero_count`, `rounded_to_zero_count`, and `source_zero_shifted_nonzero_count` separately. |
| `true_zero` | `0`, `0.0`, `0.00 mg/L` | `0` / `0.00` | `true_zero` | Yes (numeric metrics) | Anchored strictly to the original parsed literal **before** any optional IEEE-754 float-artifact repair. |
| `not_detected` | `ND`, `N.D.`, `Not Detected`, `未检出` | `""` (`"ND"` if `preserve_token`) | `not_detected` | No | Never counted in `quantitative_numeric_count`. |
| `below_detection_limit` | `<0.05`, `< 50.0 μg/L`, `<= LOQ`, `< 0 mg/L` | `""` (`"<0.05"` if `preserve_token`) | `below_detection_limit` | No | Preserves token, operator, `bound_status` (`resolved_numeric` / `resolved_from_dictionary` / `unresolved_symbolic`), and exact `0` bounds. |
| `above_quantification_limit` | `>100`, `> ULOQ`, `>= 500 mg/L` | `""` (`">ULOQ"` if `preserve_token`) | `above_quantification_limit` | No | Right-censored observation above calibration range. |
| `missing_entry` | `-999`, `NA`, `null`, `—`, blank | `""` | `missing_entry` | No | Declared categorical `allowed_values` (e.g. `"NA"`) and PK columns are protected from numeric missing sentinels. |
| `invalid_fault` | `ERR#`, `\ufffd`, uncached XLSX `=B2*2`, `1 × 10^⁻`, `bad-id` in integer PK, `<14.2 mg/kg` in `mg/L`, `03/04/2024` | `""` | `invalid_fault` | No | Corrupted bytes, uncached formula, malformed exponent, typed-PK parse fault, or QC-nulled fault. |

---

## 3. Immutable Source Units, 50-Digit `Decimal` Context & Component-Scoped Subtotals

1. **Immutable Source Units & 3-Event Ledger**:
   - Inline and helper units are checked for physical 1:1 equivalence (`are_units_dimensionally_equivalent_1to1`) without folding in custom calibrations.
   - `conversion_ledger.json` logs `unit_normalization_1to1` (`12.5 μg/mL` + helper `mg/L` -> `12.50 mg/L`, keeping `raw_unit == "μg/mL"`), `dimensional_unit_conversion` (`32 °F -> 0.00 °C` with rational `scale_rational: "5/9"`, `offset_rational: "-160/9"`), and `custom_same_unit_calibration` (`mg/L -> mg/L`) as distinct events under a single 50-digit `Decimal` context (`WORKING_DECIMAL_PREC = 50`).
2. **Component-Scoped Subtotal Evaluation**:
   - Resolves each `summary_checks` entry to its target summary row and typed `component_keys` **before** checking component conflicts, so an unrelated conflict on stratum `C` never blocks an `A+B` subtotal.
   - Evaluates local table subtotals against pre-consolidation table snapshots (`per_table_pre_dedup_rows`).
   - Uses source reporting precision for default rounding tolerance, and disables the nonnegative partial-sum lower-bound shortcut whenever `flag_retain` retains negative values or bound violations on the column.

---

## 4. Full-Disk Verification Scope (`verify_published_artifacts_on_disk`)

`data_toolkit.py clean` (before atomic generation commit) and `data_toolkit.py reconcile` re-read published files from disk and check:

1. Row fate partition: `raw_data_rows_total == published_output_rows + dropped_exact_duplicates + dropped_near_duplicates + dropped_conflict_resolved_duplicates + separated_summary_rows + excluded_qc_rows`, and `published_output_rows == analytical_detail_rows + retained_flagged_summary_rows`.
2. `table_coverage.json` per-table `published_output_rows` and `analytical_detail_rows` sums match `quality_report.json`, and its SHA-256 matches `evidence_digests["table_coverage_sha256"]`.
3. Every `cell_provenance_ledger.jsonl` entry `raw_value` matches `raw_snapshot.jsonl` for that `(record_id, column)`.
4. Every cell, `<col>__status`, `<col>__censor_limit`, `<col>__dispersion`, `__censor_meta_json__`, and `__dispersions_json__` in `cleaned_data.csv` / `cleaned_data_annotated.csv` matches `raw_snapshot.jsonl` + `cell_provenance_ledger.jsonl` and `annotated_records_sha256`.
5. Per-column 7-state partition, null/non-null count, quantitative numeric count (excluding PK and `companion_unit_column` helpers), and 3-term zero parity (`true_zero + exact_affine_zero_count + rounded_to_zero_count`).
6. `conversion_ledger.json`, `duplicate_resolution.json`, `qc_findings.json`, and `applied_cleaning_spec.json` counts and exact SHA-256 digests match `quality_report.json`.
7. All 10 Row Accounting rows and all 14 Field Inventory columns in `quality_report.md` match `quality_report.json` cell-by-cell.
8. All raw input files match their `input_manifest.json` SHA-256 hashes (`inputs_unmodified == True`).
